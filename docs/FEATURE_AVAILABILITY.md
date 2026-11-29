# Hardware performance counter availability and semantics on AMD Zen 2

## A measurement study of the feature set used by Ghabbara & Trifa (ICIW 2025)

Measured 2026-10-14 on `applivity-HP-Laptop-15-ef2xxx`, AMD Ryzen 5 5500U (Zen 2,
"Lucienne"), Ubuntu 24.04, kernel 6.8.0-85.

Reproduce with `orchestrator/probe.py`, `orchestrator/resolve.py`, and
`orchestrator/charac.py`. Raw output is under `data/interim/charac/`; run logs under
`logs/`.

---

## 1. Summary

Ghabbara and Trifa build a cache side-channel detector on 14 hardware performance
counters collected through `perf`, six of which are last-level-cache events by name
and by their stated meaning. That work was done on an 11th-generation Intel Core
i5-1135G7. The literature reviewed for this thesis contains no report of the same
feature set being collected or characterised on AMD hardware.

We measured it on a Zen 2 part. Three findings:

1. **Three of the fourteen counters do not exist on this microarchitecture.**
   `LLC-misses`, `LLC-loads`, and `LLC-store-misses` have no equivalent here.
   Zen 2 exposes no L3 uncore PMU and `perf`'s cache event class contains no LLC
   entries. This is not a configuration problem; the events are absent.

2. **Only six counters can be recorded simultaneously.** The part has six
   programmable performance counters and, unlike Intel, no fixed-function counters.
   Requesting more does not produce scaled estimates — the extra counters return no
   data at all.

3. **The two surviving counters that the base paper treats as last-level-cache
   observables do not measure last-level-cache behaviour on this part.**
   `cache-references` responds at the L1/L2 boundary and `cache-misses` responds at
   the L2/L3 boundary. **No counter available on this machine responds at the L3
   boundary**, so LLC miss behaviour is not observable here at all.

Finding 3 is the significant one. It means a detector built on the base paper's
feature set, ported unchanged to this hardware, would be measuring a different
cache level from the one the method assumes.

---

## 2. Method

### 2.1 Characterising by response boundaries

A counter is attributed to a cache level by driving working sets of known size
through it and finding where the reading steps up. A counter that steps when the
working set crosses out of L1 counts L1 events. A counter that does not step until
the working set crosses out of L3 counts last-level-cache events. The step location,
not the absolute magnitude, carries the attribution.

### 2.2 Workload

`workloads/charac/memwalk.c` performs a **pointer chase** over a randomly permuted
cycle through a buffer, with one chain node per 64-byte cache line. Each load's
address depends on the value of the previous load, so accesses are serialised and
the hardware prefetcher cannot hide them. One traversal of N lines produces N
demand accesses, each of which is a genuine cache lookup.

A register-only mode with no memory traffic serves as a control.

### 2.3 Working-set sizes

Sizes were chosen from a measured latency curve so that each sits well inside one
cache level and clear of the next. Measured single-access latency at each size:

| Working set | ns/access | Level it resides in |
|---|---|---|
| 8-32 KB | 1.26-1.40 | L1d (32 KB) |
| 64-256 KB | 2.87-3.47 | L2 (512 KB) |
| 512 KB-2 MB | 5.64-14.85 | L2/L3 transition, then L3 |
| 4 MB | 38.02 | upper edge of L3 (4 MB per LLC group) |
| 16-64 MB | 97-116 | DRAM |

The steps in the latency curve fall at 32 KB, 512 KB, and 4 MB — matching the
part's documented L1d, L2, and L3 capacities. This confirms the workload actually
resides in the levels intended, which is what licenses the counter attribution in
§3.

### 2.4 Procedure

Counters are read with `perf stat -x,` over a pinned workload (`taskset` to one CPU).
The machine has six programmable counters, so the events are read in two passes:
six core/cache counters together, then the L1 and TLB counters. Cross-pass
comparison is legitimate **for this experiment and only this experiment**, because
the workload is deterministic and repeatable: repeated executions of the same
pointer chase are directly comparable. It would not be legitimate for per-sample
trace features, where two passes are different executions that cannot be aligned
sample-by-sample.

All figures below are counts normalised per memory access, averaged over at least
six million accesses per point.

---

## 3. Results

### 3.1 Per-access counter rates by working set

Normalised counts per memory access. A bold entry marks the first material jump.

| counter | ≤32K (L1) | 48K | 256K (L2) | 512K | 2M (L3) | 4M | 32M (DRAM) |
|---|---|---|---|---|---|---|---|
| `cache-references` | 0.044 | **1.403** | 2.459 | 2.535 | 2.177 | 2.244 | 4.094 |
| `cache-misses` | 0.014 | 0.013 | 0.016 | **0.312** | 1.064 | 1.116 | 1.529 |
| `L1-dcache-load-misses` | 0.010 | **1.069** | 1.586 | 1.501 | 1.240 | 1.189 | 1.526 |
| `cpu-cycles` | 5.8 | 10.5 | 14.3 | 24.3 | 44.9 | 130.3 | 467.1 |
| `instructions` | 5.19 | - | 5.22 | - | 5.55 | - | 10.71 |
| `branches` | 1.04 | - | 1.05 | - | 1.11 | - | 2.10 |

### 3.2 Step locations

| counter | steps at | cache level it observes |
|---|---|---|
| `L1-dcache-load-misses` | 32 KB → 48 KB | L1 missed / L2 accessed |
| `cache-references` | 32 KB → 48 KB | L1 missed / L2 accessed |
| `cache-misses` | 256 KB → 512 KB | L2 missed / L3 accessed |
| `cpu-cycles` | 4 MB → 6 MB | latency progression, not a count |
| *(nothing)* | 4 MB boundary | **L3 misses unobservable** |

### 3.3 Why these attributions are trustworthy

The experiment contains its own controls, and they behave correctly:

- **`instructions` and `branches` are flat** across every working set until the
  reach of the working set forces extra page-table activity at 32 MB. A core
  counter must not care about the memory hierarchy, and these do not.
- **`L1-dcache-load-misses` steps exactly at the L1 boundary**, which is where a
  counter with that name must step. Its step coincides with the step in
  `cache-references`, which is the evidence for attributing both to the L1/L2
  boundary.
- **`cpu-cycles` grows monotonically with the measured single-access latency** and
  is consistent with it: 130 cycles per access at 4 MB against 38 ns measured
  latency implies roughly 3.4 GHz, and the figures at 512 KB and 2 MB imply a
  similar clock. The counter and the wall-clock measurement independently agree.

An attribution resting on step location would be weak on its own. It is not on its
own here, because the counters whose behaviour is independently known land exactly
where they should.

---

## 4. What each counter measures on Zen 2

| base paper feature | rank | resolves to | what it actually observes here |
|---|---|---|---|
| `cache-references` | 1 | `cache-references` | L1 data misses / L2 accesses — **not** LLC references |
| `cache-misses` | 2 | `cache-misses` | L2 misses / L3 accesses — **not** LLC misses |
| `CPU-cycles` | 3 | `cpu-cycles` | core cycles, as named |
| `instructions` | 4 | `instructions` | retired instructions, as named |
| `branches` | 5 | `branches` | retired branches, as named |
| `branch-misses` | 6 | `branch-misses` | mispredicted branches, as named |
| `L1-dcache-load-misses` | 7 | same | L1 data misses, as named |
| `L1-icache-load-misses` | 8 | same | L1 instruction misses, as named |
| `LLC-misses` | 9 | — | **unavailable** |
| `iTLB-load-misses` | 10 | same | iTLB misses, as named |
| `LLC-store-misses` | 11 | — | **unavailable** |
| `LLC-loads` | 12 | — | **unavailable** |
| `dTLB-load-misses` | 13 | same | dTLB misses, as named |
| `branch-instructions` | 14 | same | duplicate of rank 5 |

Two further observations about the published list. `branches` (rank 5) and
`branch-instructions` (rank 14) are the same architectural event under two names.
On Intel, `cache-references`/`LLC-loads` and `cache-misses`/`LLC-misses` are
likewise near-duplicates. Taken literally, the list names fewer than fourteen
distinct quantities — which bears on the paper's argument about reducing fourteen
candidates to fit four hardware registers.

---

## 5. Implications

**For the base paper's result.** Its detector consumes `cache-references` and
`cache-misses` as its two highest-ranked features and describes them as
last-level-cache observables. On the Intel part used, that description is correct:
`cache-references` and `cache-misses` resolve there to LLC events. The finding here
is not that the paper is wrong, but that **its feature names are not portable**. On
a different vendor the same names resolve to different hardware events at different
cache levels, and a reproduction that copies the feature list without
characterising it would silently measure something else.

**For a detector on this hardware.** This machine can observe L1, L2, and TLB
behaviour, and L3 *access* volume, but not L3 *miss* behaviour. A Flush+Reload
attack's distinguishing signature is contention for shared last-level-cache lines.
On this part that contention would be visible only indirectly, as an increase in
L2-to-L3 traffic; the LLC miss rate that the base paper's method leans on is not
measurable at all.

**For this thesis.** The dataset planned for this study is specified against the
base paper's counter set. On this machine that set is not available as specified,
so no result computed here can be reported as a reproduction of the base protocol.
The correct use of this machine is as a smoke test of the collection harness, with
the substantive dataset recorded on Intel hardware where the intended events exist.
This is recorded in the deviations log rather than worked around.

---

## 6. Limitations

- **One machine, one microarchitecture.** These are properties of this Zen 2 part.
  They are expected but not demonstrated to hold across Zen generations.
- **Attribution is by response boundary, not by vendor documentation.** We show
  which cache level each counter responds to. We have not confirmed from AMD
  documentation which hardware event backs each encoding
  (`cache-references` = `cpu/event=0x60,umask=0xff`, `cache-misses` =
  `cpu/event=0x64,umask=0x09`). The behaviour is established; the internal cause is
  not.
- **Access pattern.** The pointer chase produces one demand miss per step. A
  streaming or prefetch-friendly workload would exercise the prefetchers and could
  produce different counter behaviour, which is why a `seq` mode exists in the
  workload but is not used for these conclusions.
- **No simultaneous read of all eleven counters.** Six at a time is a hardware
  limit, so the L1 and TLB counters were measured in a separate pass from the core
  counters. See §2.4 for why this is sound here.

---

## 7. Reproduction

```bash
make -C workloads/charac
python3 orchestrator/probe.py
python3 orchestrator/resolve.py
python3 orchestrator/charac.py
```

`charac.py` writes `counters.csv` and `summary.md` under
`data/interim/charac/<timestamp>/`, and a full log under `logs/charac/`.
