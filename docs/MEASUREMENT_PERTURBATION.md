# The collector perturbs the thing it measures

## Measured on AMD Ryzen 5 5500U (Zen 2), 2026-10-14

This is a negative result about the measurement apparatus itself. It was found by
validating the collector against `perf stat`, and it changes how traces must be
captured. Reproduce with `tests/validate_collector.sh` and the interrupt deltas in
`logs/`.

---

## 1. The collector was wrong, and the test caught it

`perfcollect` resolves counter names through its own table of
`(type, config)` pairs and lets the kernel translate them for the running
microarchitecture. A wrong pair would silently record a different hardware event
under the right name — a plausible, wrong feature, which is the worst failure this
project could have. So `tests/validate_collector.sh` runs one deterministic
workload twice, once under `perf stat` and once under `perfcollect`, and compares.

**The event mapping is correct.** The instruction-to-branch ratio is a pure property
of the code, independent of speed or cache behaviour, and it agreed:

| | instructions/branch |
|---|---|
| `perf stat` (reference) | 5.000 |
| `perfcollect`, collector off-core | 4.979 |
| `perfcollect`, collector on core 8 | 4.975 |
| `perfcollect`, collector on core 4 | 4.974 |

Agreement within 0.5 %. The counters mean what they are named.

**But other counters did not agree**, and chasing that produced the real finding.

## 2. First, the workload's own noise floor

Three identical runs of the same deterministic workload under `perf stat`:

| counter | run 1 | run 2 | run 3 | spread |
|---|---|---|---|---|
| `instructions` | 6,187,515,287 | 6,190,820,965 | 6,187,445,499 | **±0.03 %** |
| `branches` | 1,237,465,311 | 1,238,127,013 | 1,237,454,253 | **±0.03 %** |
| `cache-references` | 2,962,533,015 | 3,008,581,274 | 2,877,271,011 | ±2.3 % |
| `cpu-cycles` | 16,796,527,136 | 18,138,004,204 | 16,659,107,897 | ±4.4 % |
| `branch-misses` | 1,433,069 | 1,529,853 | 1,429,767 | ±3.5 % |
| `cache-misses` | 11,733,742 | **70,624,945** | 7,142,475 | **10×** |

Two things follow.

`instructions` and `branches` are deterministic to 0.03 %, which makes them a
reliable yardstick — so a 5 % deviation in them is signal, not noise. That is how
the mapping check above became conclusive.

`cache-misses` varies by a factor of ten between identical runs. It is a rare event
(0.2–2 % of references) and is extremely sensitive to where the workload's pages
happen to land. **Any single recording of `cache-misses` on this machine is
essentially unreproducible**, which is a property of the counter, not of the
collector, and it constrains what can be claimed from it.

## 3. Remote reads inject interrupts into the measured core

Reading a CPU-scoped event group from a different CPU makes the kernel send a
function-call IPI to the core being measured. Interrupt counters confirm it — a 3 s
run at 50 µs on cpu 6, with the collector elsewhere:

| IRQ type on cpu 6 | delta over 3 s |
|---|---|
| `CAL` (function-call IPIs) | **33,883** |
| `LOC` (local timer) | 3,450 |
| `RES` (rescheduling) | 0 |

Roughly one IPI per read, ~11,000 per second. Not timers, not scheduling — the
reads themselves.

Reading **locally** costs nothing:

| configuration (3 s, 50 µs, cpu 6) | `CAL` on cpu 6 |
|---|---|
| collector on cpu 8, reading cpu 6 | **35,531** |
| collector on cpu 6, reading cpu 6 | **64** |
| collector on cpu 8, reading cpu 6, at 1000 µs | 3,375 |

So the collector was changed to pin itself to the monitored core by default, with
`--no-self-pin` to opt out.

## 4. But pinning to the core is worse

With the collector on the measured core, the IPIs vanish and are replaced by
something larger. Same workload, same 4 s window, measuring cpu 2:

| | `branch-misses` | vs reference |
|---|---|---|
| `perf stat` reference (whole workload) | 1,613,513 | 1× |
| `perfcollect`, collector off-core | 6,610,513 | **4×** |
| `perfcollect`, collector self-pinned to cpu 2 | 47,084,074 | **29×** |

A second process on the core preempts the workload 20,000 times a second. Every
preemption destroys the branch predictor state and perturbs the caches.

**Both configurations corrupt the data, in different ways.** Off-core injects a
steady stream of interrupt-driven mispredictions; on-core injects scheduler-driven
ones plus the collector's own instructions, which show up in the count (the
instructions/branch ratio drifted from 5.000 to 4.893).

This is not a small effect. `branch-misses` is one of the six counters in the v1
feature set, and in the on-core configuration the artifact is **29 times larger
than the signal**. The feature would be measuring the collector.

## 5. This is the failure mode the field already warns about

Cook et al., *There's Always a Bigger Fish* (ISCA 2022), showed that machine-learning
detectors on performance counters can learn interrupt timing rather than cache
behaviour, because the counters cannot distinguish them. Here the effect is worse
than incidental: **the measurement apparatus deliberately injects a periodic
interrupt signature at exactly the sampling interval the features are built on.** A
temporal model given these traces would have a perfect, perfectly useless, periodic
feature available to it.

The literature reviewed for this thesis reports no such control. Every study in the
survey collects counters at a fixed interval and reports neither the IPI cost of
doing so nor the artifact's size.

## 6. Userspace `rdpmc` works, but only for the owning process

The way out is to stop crossing a process or CPU boundary to read the counters.
`rdpmc` lets userspace read a counter with no syscall at all. It is available here:

```
cap_user_rdpmc = 1
index          = 1
pmc_width      = 48
rdpmc delta    = 6014271   (verified against a known-length loop)
```

Two conditions, both verified:

- The event must be **enabled before the mmap**, or the kernel never assigns a
  counter and `index` stays 0.
- The index is only assigned to an event the calling process **owns** — a
  system-wide event has no single index to hand out.

So the clean design is not an external collector at all: **the monitored process
samples itself**, reading its own counter group in-line. That removes the IPI, the
second process, the preemption, and the scheduler involvement in one step.

## 7. What this changes

- `perfcollect` remains correct and useful, but it is now a **validation and
  low-rate reference tool**, not the primary capture path at 50 µs.
- The primary capture path becomes self-sampling inside the workload under study.
  That is a Phase 3 workload requirement, not a Phase 2 collector one.
- The artifact must be **measured and reported for whatever path is used**, not
  argued away. `tests/validate_collector.sh` already establishes the method: run a
  deterministic workload with and without the apparatus and report the difference.
- Any future claim about `cache-misses` must contend with its 10× run-to-run
  variance on this part.

## 8. Limitations

- Measured on one machine, one kernel, one microarchitecture.
- The IPI attribution is from `/proc/interrupts` deltas; the kernel path that
  issues the IPI was not read directly.
- The self-sampling design is proposed here and verified only as a primitive
  (`rdpmc` reads correctly). Its own overhead has **not** yet been measured and must
  be before it is relied on — by the same method used here.
