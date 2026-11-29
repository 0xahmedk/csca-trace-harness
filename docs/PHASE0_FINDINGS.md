# Phase 0 Findings — what the collection host actually permits

Recorded 2026-10-14 on `applivity-HP-Laptop-15-ef2xxx`.
Reproduce with `scripts/verify_env.sh`; the run log is under `logs/phase0/`.

These are measured results from the machine, not assumptions carried over from the
base paper. Where a number comes from a command, the command is named.

## Host

| | |
|---|---|
| CPU | AMD Ryzen 5 5500U with Radeon Graphics (Zen 2 "Lucienne") |
| Topology | 6 cores / 12 threads, SMT on (cpu0 siblings `0-1`) |
| Caches | L1d 32K, L1i 32K, L2 512K per core; **L3 4096K shared by cpus `0-5`, second 4096K shared by `6-11`** |
| Kernel | 6.8.0-85-generic, Ubuntu 24.04.5 LTS |
| RAM / disk | 30 GiB / 547 GB free |
| Power | mains |

The L3 is **not** a unified last-level cache. There are two independent 4 MB groups of
three physical cores each. This is a protocol constraint: a Flush+Reload attacker on one
group cannot contend for the other group's cache, so victim and attacker must be pinned
into the same group. The base paper never states this because its Intel part has one LLC.

## Finding 1 — `perf` on PATH does not work, and its exit code lies about events

Ubuntu's `/usr/bin/perf` is a dispatcher script that looks for
`/usr/lib/linux-tools/<running-kernel>/perf`. This host boots `6.8.0-85` while the
installed tools package is `6.8.0-147`, so the dispatcher exits 2:

```
WARNING: perf not found for kernel 6.8.0-85
```

`linux-tools-6.8.0-85-generic` is no longer in the archive (`apt-cache policy` reports
`Candidate: (none)`), so the fix is not to install the matching package. The versioned
binary `/usr/lib/linux-tools-6.8.0-147/perf` runs correctly on the older kernel
(`perf version 6.8.12`) and is what `scripts/lib/perf.sh` resolves to.

Two consequences worth keeping:

- **`command -v perf` succeeding proves nothing.** Only executing it does. An earlier
  version of the verifier reported `perf` as present when it was broken.
- **`perf stat` exits 0 even for events that do not exist on the PMU.** It prints
  `<not supported>` and returns success. Availability can only be determined by parsing
  the output, never by the exit code. This also invalidated a first attempt at the
  per-event probe below.

## Finding 2 — 11 of the base paper's 14 counters exist here; 3 do not

Determined by running `perf stat -e <event>` per event and parsing the output.

**Not present on this PMU:**

| Counter | Base-paper rank |
|---|---|
| `LLC-misses` | 9 |
| `LLC-loads` | 12 |
| `LLC-store-misses` | 11 |

These are three of the four cache-related high-rank features, and all three are
last-level-cache events. Zen 2 does expose L3 accounting, but through a separate uncore
PMU with different names and different access semantics — mapping them is a Phase 1 task
and may not be possible per-process at all.

The remaining 11 names open successfully.

## Finding 3 — exactly 6 counters can be measured at once

Requesting all 11 working counters in one `perf stat` group produces:

```
cache-references: 100%        L1-dcache-load-misses: 0% — never scheduled
cache-misses:     100%        L1-icache-load-misses: 0%
cycles:           100%        iTLB-load-misses:      0%
instructions:     100%        dTLB-load-misses:      0%
branches:         100%        branch-instructions:   0%
branch-misses:    100%
=> 6 exact, 0 scaled, 5 starved (of 11 requested)
```

**6 exact, 5 starved to zero.** Nothing is partially scaled — the PMU either runs a
counter continuously or never schedules it. Zen 2 has six programmable performance
counters and, unlike Intel, no separate fixed-function counters, so six is the hard
ceiling on simultaneous events.

This settles the multiplexing question the plan flagged as the main methodological risk.
Multiplexing is not merely an error source to quantify — at more than six events the
extra counters return **no data at all**, not scaled data. Any design that assumes 14
simultaneous counters is not merely noisy, it is empty.

### A useful coincidence

The six counters that fit are exactly the base paper's six highest-ranked features:

| Base-paper rank | Counter | Runs at |
|---|---|---|
| 1 | cache-references | 100% |
| 2 | cache-misses | 100% |
| 3 | CPU-cycles | 100% |
| 4 | instructions | 100% |
| 5 | branches | 100% |
| 6 | branch-misses | 100% |

Ghabbara & Trifa ranked these features by greedy forward selection and Pearson
correlation, then had to reduce to fit four hardware registers. On this machine the
top six of their own ranking fit exactly, with no multiplexing and no scaling. That is a
defensible v1 feature set: it is their ranking, measured exactly, and it needs no
interpolation.

## Consequences for the design

1. **v1 collects six counters in one group**, giving exact unscaled counts. The natural
   choice is the base paper's top-six ranking above.
2. A wider feature set requires **multiple passes** with different event groups. That
   breaks time alignment between counters in different passes, because each pass is a
   separate recording of a separate execution. If a wider set is wanted, it must be a
   separate dataset variant with the alignment caveat documented, not silently merged
   into one feature matrix.
3. The three LLC counters need either an AMD-native substitution (Phase 1) or an
   explicit "not available on this microarchitecture" record in the dataset card.
4. `perf stat`'s scaling percentage is still worth recording per sample: it is how we
   would detect the problem if a future machine behaves in the partially-scaled way
   rather than the starved way this one does.

## Still unresolved

- **Frequency control.** `amd-pstate-epp` exposes no `boost` knob, so turbo cannot be
  switched off directly; it can only be limited by capping `scaling_max_freq`. The
  governor and EPP are both set to `performance`. Whether a cap is needed is a Phase 2
  decision, taken once clock jitter has been measured rather than assumed.
- **AMD-native L3 counter names** for the three missing LLC events. Phase 1.
