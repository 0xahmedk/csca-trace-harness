# Collection protocol

The rules a recording session follows. The collector, the orchestrator, and the
windowing step all implement this document; if any of them disagrees with it, the
document is right and the code is wrong.

This is the spec for **how traces are captured**. For what the counters mean on a
given machine, see [`FEATURE_AVAILABILITY.md`](FEATURE_AVAILABILITY.md).

---

## 1. Roles and placement

Three processes, and one of them is being observed.

| Role | Placement | Behaviour |
|---|---|---|
| **Victim** | cpu 2 | Repeatedly accesses a table through a shared library, so its cache lines are addressable by another process |
| **Attacker** | cpu 4 | Flush+Reload against the victim's lines. Absent in benign sessions |
| **Collector** | watches cpu 2 | Reads the counter group on the victim's core every 50 µs |

Three placement rules, all mandatory:

1. **Victim and attacker share an LLC group.** On this host the LLC is partitioned
   (`0-5` and `6-11`), and processes in different groups contend for different
   caches — so co-locating them is what makes the attack observable at all. Which
   CPUs share an LLC group comes from the host profile, never from an assumption.
2. **The victim's SMT sibling is left idle.** A busy sibling competes for L1/L2 and
   injects unrelated cache traffic into the same core's counters.
3. **The victim samples itself.** See below.

### Why the victim samples itself

An external collector at a 50 µs interval cannot measure this machine without
corrupting the measurement. Measured in `docs/MEASUREMENT_PERTURBATION.md`:

| capture path | `branch-misses` vs reference |
|---|---|
| external collector, reading the core remotely | **4×** |
| external collector, pinned to the core it measures | **29×** |

Remote reads send one IPI per sample into the core under study (~11,000/second
measured). Pinning locally removes the IPIs and replaces them with 20,000
preemptions per second plus the collector's own instructions in the count.

Since `branch-misses` is one of the six v1 counters, an external collector at this
rate measures itself rather than the victim. So the monitored process reads its own
counter group in-line: per-process events, enabled before the mmap, read through
the perf mmap page. This removes the IPI, the second process, and the preemption.

The cost is a scope limit that must be stated wherever results are reported: **the
features describe what a process can see about itself**, not what a hypervisor
observes from outside. For a dataset whose purpose is comparing representations over
the same traces, that is an acceptable trade; it is not acceptable to describe the
result as a deployment-ready monitor without saying so.

The external `perfcollect` tool stays in the repo as a validation and low-rate
reference instrument — it is how the self-sampling path's own overhead gets
measured, by the same method.

## 2. Session types

Recordings come in three kinds. The first two are the base paper's conditions; the
third is the realistic case.

| Type | Victim | Attacker | Purpose |
|---|---|---|---|
| `benign` | running | absent | False-alarm measurement (VNA) |
| `attack` | running | running throughout | Detection-rate measurement (VA) |
| `interleaved` | running | episodes, seeded | Both, under realistic boundary conditions |

### Why `interleaved` exists and cannot be synthesised

It is tempting to record `benign` and `attack` separately and mix them afterwards.
That produces a **synthetic** mixture and is not equivalent to a real one: the
cache state at an attack boundary is already disturbed by the attack, and the
victim's footprint differs while under attack. Windows either side of a synthetic
join have no real boundary behaviour, and FAR — the primary metric of this thesis —
is decided almost entirely at those boundaries. The interleaved condition is
therefore **recorded natively**, never assembled.

## 3. Timeline of a session

```
0.0 s    victim started, pinned
0.5 s    collector opens the counter group on the victim's core
2.0 s    warm-up marker — every sample before this is discarded
5.0 s    episode 0 begins (attacker starts)
8.0 s    episode 0 ends
15.0 s   episode 1 begins
...
58.0 s   recording stops, collector closes the group
60.0 s   session directory sealed
```

The first 2 s are discarded because the counters, the caches, and the frequency
policy have not settled. Discarding them is not optional: warm-up transients are a
systematic difference between the start of every recording and the rest of it.

Episode start and end offsets are **randomised within constraints** and derived from
the session seed, so that attack timing cannot correlate with anything else and any
session can be re-derived exactly.

## 4. Labelling

Labels come from **process identity and recorded timestamps**. They are never
inferred from the signal, and never assigned by inspecting counter values.

Every session writes a sidecar next to its counters:

```json
{ "session_id": "2026-10-15T09-12-00_interleaved_s03",
  "session_type": "interleaved",
  "duration_s": 60, "victim_cpu": 2, "attacker_cpu": 4, "seed": 12345,
  "warmup_until_ns": 2000000000,
  "episodes": [
    {"index": 0, "start_ns": 5012000000, "end_ns": 8031000000,
     "attack": "flush_reload", "started_by_pid": 41233}
  ] }
```

Timestamps are `CLOCK_MONOTONIC` nanoseconds, the same clock the collector stamps
each sample with. Using one clock everywhere is what makes the join exact.

### Guard bands

Episode boundaries are genuinely ambiguous. When the attacker starts the cache is
already being disturbed; when it stops its footprint lingers. Windows that straddle
a boundary belong to neither class.

A **guard band of 100 ms** is removed on both sides of every episode. The band is
part of the protocol and is recorded with the dataset, so a reader can widen or
narrow it and recompute.

### The labelling rule

For each window, let `[s, e]` be its sample span.

- `attack` — `[s, e]` lies entirely within `[start + guard, end - guard]` of some
  episode.
- `benign` — `[s, e]` lies entirely within a benign interval, where a benign interval
  is any span after warm-up not covered by an episode's guarded interval.
- otherwise — **discarded**, never guessed.

## 5. Windowing

| Parameter | Default | Notes |
|---|---|---|
| Window length | 50 samples | 2.5 ms at 50 µs |
| Stride | 25 samples | 50 % overlap |
| Warm-up | first 2 s | discarded before windowing |

Window length and stride are part of the protocol, recorded with the dataset, and
fixed before any model is trained.

## 6. Splitting

**Splits are made by session, never by window.**

Consecutive windows overlap and share cache state, so a random window-level split
puts near-duplicate windows in both training and test sets and inflates every metric
that follows. This is the single most important safeguard in the evaluation.

| Split | Sessions |
|---|---|
| train | 70 % |
| validation | 15 % |
| test | 15 % |

The **interleaved** sessions are held out as an additional, separate test set. They
answer a different question — performance under realistic conditions — and must not
be blended into the headline result.

## 7. Class balance

`benign` and `attack` sessions are balanced by construction. `interleaved` sessions
are not, and should not be: with 3-6 episodes of ~3 s in 60 s, roughly 15-30 % of
windows are attacks, which is closer to a realistic base rate.

Consequences, both of which must be reported rather than smoothed over:

- Class balance is reported **per session type**, never blended across types.
- FAR is the primary metric and is computed on benign windows, of which interleaved
  sessions provide many. Detection rate is computed on fewer positive windows there,
  and its confidence interval is correspondingly wider.

## 8. Reproducibility

Every session records, and the dataset ships with:

- the host profile (`profiles/<host>.yaml`) that generated its core assignment
- the resolved feature set (`profiles/<host>.resolved.yaml`)
- the session seed and the derived episode schedule
- the exact command lines for victim, attacker, and collector
- the environment snapshot taken before and after the session
- `sha256` of every artefact

A session with a missing sidecar, a missing seed, or an unresolvable command line is
**not** part of the dataset. An unlabelled recording cannot be repaired later, and a
recording that cannot be re-derived is not evidence.

## 9. Order of operations for a session

1. Verify the environment (`scripts/verify_env.sh`); abort if not ready.
2. Resolve placement from the host profile.
3. Start the victim, pinned; confirm it is running.
4. Start the collector, pinned to so the reading is stable, sampling the victim's core.
5. Wait out the warm-up period.
6. Run the attack schedule (none, continuous, or seeded episodes) per the session type.
7. Stop the collector; stop the victim.
8. Take the closing environment snapshot.
9. Write the sidecar, checksums, and command lines into the session directory.
10. Mark the session complete. An incomplete session is deleted, not kept.

## 10. Not covered here

The Prime+Probe and Flush+Flush schedules, and the isolation/ablation experiment set.
The attacker side is behind a runner interface so those plug in without the
collector changing; see `COLLECTION_PLAN.md` §10.
