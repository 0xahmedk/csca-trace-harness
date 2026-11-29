# Session handoff — start here

Written 2026-11-29, covering work done from 2026-10-14/15 onward.
**If you are picking this up fresh, read this file first, then `WORK_LOG.md`.**

---

## 1. What this project is

A portable harness that collects hardware-performance-counter (HPC) traces of cache
side-channel attacks, for an MS thesis on reducing false alarms in real-time CSCA
detection using a Temporal Graph Network.

It exists because the base paper (Ghabbara & Trifa, ICIW 2025) specifies a protocol
in enough detail to reproduce: 14 counters, 50 microsecond sampling, idle and
loaded conditions, Flush+Reload attacks against MiBench benign workloads.

**The goal is not to reproduce that paper on this machine.** The goal is a harness
portable enough to run on any x86-64 Linux host, so the substantive dataset can be
collected on Intel hardware where the paper's counters actually exist.

## 2. Where the work stands

| Phase | Status |
|---|---|
| 0 — environment setup | **done** |
| 1 — counter availability + semantics | **done**, significant findings |
| 2 — external collector | **done**, and found to be the wrong primary approach |
| 3 — victim + attacker + collection | **done** |
| 4 — windowing and labelling | **done** |
| 5 — full matrix | not started |
| 6 — packaging / release | not started |

Two 60-second traces exist (one benign, one attack, 86 MB each, verified 97 % attack
hit rate), but see §6: that dataset is **not yet usable** and was deliberately left
at two sessions rather than scaled up.

## 3. Findings that change what the thesis can claim

Full detail in `FEATURE_AVAILABILITY.md`, `MEASUREMENT_PERTURBATION.md` and
`ATTACK_PRIMITIVE.md`. Summary:

1. **3 of the base paper's 14 counters do not exist on AMD Zen 2** — `LLC-misses`,
   `LLC-loads`, `LLC-store-misses`. No L3 uncore PMU is exposed.
2. **Only 6 counters can be recorded at once.** Zen 2 has six programmable counters
   and no fixed-function counters. Requesting more returns *no data*, not scaled
   data. The six that fit are the base paper's own top six ranked features.
3. **`cache-references` and `cache-misses` are not LLC counters on AMD.** Measured
   by step location: they respond at the L1/L2 and L2/L3 boundaries respectively.
   Nothing on this machine responds at the L3 boundary. The names are not portable
   across vendors.
4. **An external collector corrupts the measurement.** Remote reads inject one IPI
   per sample (~11,000/s). Pinning locally replaces that with 20,000 preemptions/s.
   Measured effect on `branch-misses`: **4× remote, 29× pinned**. Hence the victim
   samples itself.
5. **Flush+Reload needed two prefetcher fixes** to work at all: 512-byte entry
   spacing (defeats adjacent-line prefetch) and a shuffled reload order (defeats the
   streamer). Went from 0.1 % to 97 % hit rate.

## 4. Decisions, and why

| Decision | Reason |
|---|---|
| Portability over literal reproduction | Same scripts must run on Intel later |
| Flush+Reload only for v1 | Prime+Probe needs LLC counters, which AMD lacks |
| Victim samples itself; external collector demoted to a validation tool | Measured 4×–29× perturbation (§3.4) |
| Attack failures discard the session | A benign trace wearing an attack label is worse than none |
| Splits by session, never by window | Overlapping windows leak across a random split |
| **Never run collection automatically** — hand the command to Ahmed | He wants to control when the machine is occupied |
| Mastik + MiBench/PARSEC to replace custom binaries | Reproducibility; see §6 |
| Deployment scope stated as "what a process sees about itself" | Consequence of self-sampling; must not be described as hypervisor-grade monitoring |

## 5. What is built

```
collector/perfcollect.c     external sampler, perf_event_open at a configurable
                            interval. Now a validation/reference tool, not the
                            primary capture path.
workloads/victim/selfsample.c   the monitored workload; reads its own counters
workloads/attack/fr_attacker.c  Flush+Reload; --selftest verifies the primitive
workloads/charac/memwalk.c      pointer chase at a settable working-set size
orchestrator/probe.py       host profile        -> profiles/<host>.yaml
orchestrator/resolve.py     feature spec -> host -> profiles/<host>.resolved.yaml
orchestrator/charac.py      counter semantics   -> data/interim/charac/
orchestrator/collect.py     sessions            -> data/raw/<session_id>/
process/view_trace.py       read traces back
process/window.py           window + label      -> data/interim/windowed/
tests/validate_collector.sh proves the event table matches perf stat
```

## 6. The honest open problem — read before scaling collection

The two collected sessions show **almost no class separation**:

```
counter            benign   attack   ratio
cache-references    31.3     28.7    0.92x
cache-misses         4.7      3.9    0.83x
cpu-cycles        193594   192931    1.00x
instructions      353180   356069    1.01x
branches           86272    86978    1.01x
branch-misses        313      316    1.01x
```

**Do not treat this as a hardware conclusion yet.** Two reasons:

- The comparison is of **means**, and the benign distribution is heavily skewed
  (`cache-references`: mean 31, median 9, max 2608). Means are the wrong statistic.
  Per-window and per-sample distribution comparison **has not been done**.
- The victim is likely **too busy to notice**: it re-reads one line in a tight loop
  (~3M accesses/s) while the attacker interferes ~22k times/s, so roughly 1 in
  20,000 victim accesses follows a flush. A realistic victim touches memory far
  less often. This is a tunable in **our code**, not a property of the chip.

So the immediate next experiments are:

1. **Distribution and per-window separability** on the existing traces (analysis
   only, no collection).
2. **Dilution sweep** — vary victim touch rate relative to attacker flush rate and
   see whether signal appears.

Only after those should anyone conclude the L1/L2 dataset is or is not viable.

## 7. Next steps, in order

1. Distribution/separability analysis on the two existing traces.
2. Dilution sweep (slow the victim; add a knob to `selfsample`).
3. **Migrate to the Intel bare-metal machine** and re-run `probe.py` → `resolve.py`
   → `--selftest`. All three are designed to run unchanged; if any needs editing,
   the abstraction is wrong and should be fixed.
4. Replace synthetic workloads with **Mastik** (attacks) and **MiBench / PARSEC**
   (benign). The thesis commits to these; the custom binaries are scaffolding.
5. Then scale the full matrix.

## 8. Things already tried that failed — do not repeat

- **`command -v perf` succeeding means nothing.** Ubuntu's `/usr/bin/perf` is a
  dispatcher that exits 2 when kernel and tools versions differ. Run it.
- **`perf stat` exits 0 for `<not supported>` events.** Parse output, never exit codes.
- **Do not read counters from another core** at high rate (IPI storm, §3.4).
- **Do not expect more than 6 simultaneous counters**; extras silently return nothing.
- **Do not reload probe lines in address order** (streamer hides the signal).
- **Do not place probe entries 64 bytes apart** (adjacent-line prefetch creates ties).
- **Naming a script `inspect.py` breaks numpy/dataclasses** (shadows stdlib).
- **`time.clock_gettime()` returns seconds**, not the documented-style nanoseconds;
  a unit mix-up here silently labelled an entire attack recording as benign.

## 9. Environment on a new machine

Requirements: Linux x86-64, kernel headers (`linux/perf_event.h`), gcc, make,
python3 with numpy and PyYAML. No network needed to build or run — Mastik and the
benchmark suites are the only optional downloads.

```bash
sudo scripts/setup_privileged.sh     # perf, sysctl, governor; needs root
scripts/verify_env.sh                # must exit 0
make -C collector && make -C workloads && make -C workloads/charac
python3 orchestrator/probe.py
python3 orchestrator/resolve.py
```

`profiles/*.yaml` is **generated per machine and not committed**. Regenerate it on
the new host — it records the LLC grouping, which determines core placement and is
different on Intel.

## 10. Related thesis context

The papers and thesis documents are in `../knowledgebase/`, which must not be
published — see its README for which files and why. `../docs/REFERENCES.md` is the
derived literature index and is safe to publish.

- The base paper's venue is CORE **C**. The field's framing papers are stronger:
  Kosasih et al. SoK (AsiaCCS, A), Cook et al. (ISCA, A*), Zhao et al. (ASPLOS, A*),
  FRIME (IEEE TIFS, A).
- **Moon & Joshi (2026), J. Cyber Security Technology** — the peer-reviewed
  successor to the arXiv paper already used as the deep-learning baseline. It
  reports **0.86 % FPR** in binary mode (with "realistic production priors") but
  only **78 % multi-class accuracy**. This moves the thesis's M1 target: beating
  the base paper's 11 % FAR is no longer a contribution; attack-type
  discrimination is the live opening.
- An OpenAI security post (2026-10-23) reported agents using cache-timing
  (evict + time reload, i.e. Flush+Reload) across microVM isolation boundaries.
  Motivation only, not methodology — and Ahmed decided **not** to cite it in the
  thesis, only to raise it with his supervisor.
