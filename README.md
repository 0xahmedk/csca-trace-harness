# CSCA Counter-Trace Collection

Collection harness for the hardware-performance-counter dataset used in the Thesis 1 study:
detecting cache side-channel attacks from counter traces, comparing a Temporal Graph Network
against reproduced Random Forest / XGBoost and hybrid deep-learning baselines.

> **Picking this up?** Read [`docs/SESSION_HANDOFF.md`](docs/SESSION_HANDOFF.md) first.
> It records where the work stands, what has already been tried and failed, and the
> immediate next steps. Then [`docs/WORK_LOG.md`](docs/WORK_LOG.md) for the full story.

Plan and rationale: [`../COLLECTION_PLAN.md`](../COLLECTION_PLAN.md).

## Design in one paragraph

Machine-specific facts live in a generated profile, never in code. The collector asks the CPU what
it supports and maps a portable feature specification onto this host's PMU. The same scripts are
intended to run unchanged on a second, different microarchitecture. Multiplexing distortion and
sampling jitter are recorded as data, not silently corrected, so every recording carries its own
measurement-quality evidence.

Licence: not yet chosen — nothing here is intended for release until that is settled.

## Build

```bash
make            # collector + workloads + characterisation workload
make check      # read-only readiness check; exits 0 if the machine can collect
```

Requires Linux x86-64, `gcc`, `make`, and Python 3 with `numpy` and `PyYAML`.
Nothing here needs network access to build or run.

## Phase 0 — prepare the machine

Collection needs `perf` and two sysctl settings, all of which require root. Run this yourself; it is
idempotent and re-verifies at the end:

```bash
sudo scripts/setup_privileged.sh
```

Add `--persist` to survive reboots, or `--dry-run` to see the changes first.

Then, before **every** collection session (a reboot silently restores the defaults):

```bash
scripts/verify_env.sh
```

Exit 0 means the machine is ready. Anything else prints the exact command to fix it.

### What setup changes

| Setting | To | Why |
|---|---|---|
| `kernel.perf_event_paranoid` | `-1` | Counters are unreadable at the default of 4 |
| `kernel.nmi_watchdog` | `0` | The watchdog holds a performance counter and injects NMIs |
| `scaling_governor` (all CPUs) | `performance` | Keeps clock frequency from wandering mid-recording |
| `energy_performance_preference` | `performance` | Same, for the amd-pstate-epp driver |

All four are reversible; remove `/etc/sysctl.d/99-csca-collection.conf` to undo the persistent ones.

## Layout

```
scripts/      environment setup and verification
  lib/        shared helpers (logging, perf resolution)
bin/          `perf` shim that works despite the Ubuntu dispatcher bug
collector/    perf_event_open sampling program (the 50 us reader)
orchestrator/ host probe, event resolution, run matrix, manifest
features/     portable feature spec (machine-independent)
profiles/     generated per-host capability profiles
workloads/    victim, benign, and attack programs
process/      windowing, labelling, splitting
data/         raw recordings and windowed intermediates
logs/         one log per script run, per phase
docs/         protocol, hardware notes, dataset card, deviations
tests/
```

## Logging

Every script writes to your terminal **and** to `logs/<phase>/<timestamp>_<name>_<pid>.log`.
Each log starts with a header (phase, host, kernel, user, working directory, exact
command, git commit) and ends with the exit code, so a log read months later still
says what was run and whether it worked. `logs/<phase>/latest.log` always points at
the most recent run of that phase.

```
logs/phase0/2026-10-14T12-37-41_verify_env_4.log
logs/phase0/latest.log -> 2026-10-14T12-37-41_verify_env_4.log
```

Nothing under `logs/` is committed; it is per-machine and per-session.

## Trace sizes

Recordings are fixed-width binary, so sizes are exact rather than approximate. Each
sample is `8 B timestamp + 8 B per counter + 8 B time_enabled + 8 B time_running`.
At the 50 µs protocol interval that is 20 000 samples per second:

| Counters | Bytes/sample | Per second | 5 s | 10 s | 30 s | 60 s |
|---|---|---|---|---|---|---|
| **6** (recommended v1) | 72 | 1.44 MB | **7 MB** | 14 MB | 43 MB | 86 MB |
| 11 | 112 | 2.24 MB | 11 MB | 22 MB | 67 MB | 134 MB |

A first smoke matrix of four 5-second recordings at 6 counters is about **29 MB**.
Compression has not been measured yet, so no savings are assumed.

## `perf` on this machine

Ubuntu's `/usr/bin/perf` is a dispatcher that exits 2 when `linux-tools` is built for
a different kernel than the one booted — which is the case here (kernel `6.8.0-85`,
tools `6.8.0-147`). `command -v perf` therefore proves nothing; only running it does.
`scripts/lib/perf.sh` resolves a binary that actually works. For interactive use:

```bash
export PATH="/home/applivity/ahmedk/msai/midterm/csca-dataset/bin:$PATH"
```

## Tools so far

| Command | Phase | What it does |
|---|---|---|
| `scripts/setup_privileged.sh` | 0 | Root setup: perf, sysctl, governor. Run by you. |
| `scripts/verify_env.sh` | 0 | Read-only readiness check. Exit 0 = can collect. |
| `orchestrator/probe.py` | 1 | Measures this host → `profiles/<host>.yaml` |
| `orchestrator/resolve.py` | 1 | Maps the feature spec onto this host → `profiles/<host>.resolved.yaml` |
| `orchestrator/charac.py` | 1 | Characterises what each counter observes → `data/interim/charac/` |
| `workloads/victim/selfsample` | 3 | The monitored workload; samples its own counters |
| `workloads/attack/fr_attacker` | 3 | Flush+Reload attacker, reports its own hit rate |
| `orchestrator/collect.py` | 3 | Runs sessions → `data/raw/<session_id>/` |
| `process/view_trace.py` | — | Reads a trace back: overview, raw samples, CSV |
| `process/window.py` | 4 | Windows + labels sessions → `data/interim/windowed/` |
| `tests/validate_collector.sh` | — | Proves the collector counts what `perf stat` counts |

## Collecting traces

```bash
make -C collector && make -C workloads && make -C workloads/charac
scripts/verify_env.sh                          # must exit 0 first

python3 orchestrator/collect.py --benign 1 --attack 1 --duration 60
python3 process/window.py --all
```

60 seconds at a 50 µs interval is **86.4 MB** per recording. One benign plus one
attack session is ~173 MB.

Each session lands in `data/raw/<session_id>/` holding the trace, its header, the
exact commands, a session sidecar with the episode schedule and core placement, and
checksums. The attacker reports its own hit rate; a session whose attack did not
clearly work is **discarded**, because a benign recording wearing attack labels is
worse than no recording.

Before any collection run, confirm the attack primitive works — this is the check
that the whole dataset depends on:

```bash
rm -f /dev/shm/csca_victim
taskset -c 2 workloads/victim/selfsample --out /tmp/v.bin --duration 8 &
sleep 1
taskset -c 4 workloads/attack/fr_attacker --duration 5 --selftest   # expect ~100%
```

## Inspecting traces

The `.bin` files are fixed-width binary with no column names inside, deliberately:
a trace read with the wrong column order would yield plausible, wrong features. The
`.json` beside each one names the counters and is readable as-is. To read a trace
back in a usable form:

```bash
python3 process/view_trace.py --all
```

```bash
python3 process/view_trace.py data/raw/<session_id> --head 20
```

```bash
python3 process/view_trace.py data/raw/<session_id> --csv /tmp/trace.csv --limit 2000
```

The CSV has one row per sample: absolute timestamp, milliseconds since the start,
the gap since the previous sample, then one column per counter. Counter values are
**per-sample deltas**, not running totals — the collector resets between reads so
every row is that interval's activity.

`--windows` shows the same data summed into the windows the model will see.

## Current status

Phases 0-4 complete on AMD Zen 2. **See
[`docs/SESSION_HANDOFF.md`](docs/SESSION_HANDOFF.md) for the authoritative status**,
including the open measurement question and what not to retry.

Headline results so far:

- Three of the base paper's fourteen counters (`LLC-misses`, `LLC-loads`,
  `LLC-store-misses`) do not exist on Zen 2, and only six of the remaining eleven
  can be recorded simultaneously.
- `cache-references` and `cache-misses` are **not** last-level-cache counters on
  this part — they respond at the L1/L2 and L2/L3 boundaries. No available counter
  responds at the L3 boundary at all.
- An external collector at 50 µs corrupts what it measures (4×–29× on
  `branch-misses`), so the victim samples itself.

**Consequence for the study:** this machine validates the harness and establishes
the counter-portability findings. The substantive dataset needs Intel hardware,
where the events the base paper names actually exist.

