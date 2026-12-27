#!/usr/bin/env bash
# Validate that perfcollect counts what perf stat counts.
#
# The collector resolves counter names through its own table of (type, config)
# pairs and lets the kernel translate them for the running microarchitecture. If
# any of those pairs were wrong, the collector would happily record a different
# hardware event under the right name -- a plausible, wrong feature, which is the
# worst failure this project could have.
#
# So: run the same deterministic workload twice, measure it once with perf stat
# and once with perfcollect, and require the totals to agree.
#
# Usage: tests/validate_collector.sh [--cpu N] [--passes N] [--events a,b,...]

set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
source "$REPO/scripts/lib/log.sh"
source "$REPO/scripts/lib/perf.sh"

CSCA_INVOCATION="$0 $*"
log_init "validate_collector" "tests"

CPU=2
PASSES=300000
KB=256
TOLERANCE=5   # percent

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cpu) CPU="$2"; shift 2 ;;
    --passes) PASSES="$2"; shift 2 ;;
    --events) EVENTS="$2"; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

# Validate the set this host will actually record. The six-counter fallback is
# the Zen 2 set, used only when resolve.py has not run here.
if [[ -z "${EVENTS:-}" ]]; then
  EVENTS=$(python3 - "$REPO/profiles/$(hostname).resolved.yaml" <<'PY' 2>/dev/null
import sys, yaml
print(",".join(yaml.safe_load(open(sys.argv[1]))["v1_feature_set"]))
PY
  ) || EVENTS=""
  [[ -n "$EVENTS" ]] || EVENTS="cache-references,cache-misses,cpu-cycles,instructions,branches,branch-misses"
fi
WL="$REPO/workloads/charac/memwalk"
COLL="$REPO/collector/perfcollect"
OUT=$(mktemp -d "${TMPDIR:-/tmp}/csca-validate.XXXXXX")

cleanup() { rm -rf "$OUT"; }
trap cleanup EXIT

for f in "$WL" "$COLL"; do
  [[ -x "$f" ]] || { echo "missing $f; build first (make -C collector; make -C workloads/charac)" >&2; exit 1; }
done

PERF=$(csca_find_perf) || { echo "no working perf" >&2; exit 1; }

WORKLOAD=("$WL" --kb "$KB" --mode chase --passes "$PASSES")
echo "perf     : $PERF"
echo "workload : ${WORKLOAD[*]}  (pinned to cpu $CPU)"
echo "events   : $EVENTS"
echo

# ---------------------------------------------------------------- reference
echo "== A. perf stat, system-wide on cpu $CPU =="
"$PERF" stat -C "$CPU" -x, -e "$EVENTS" -- taskset -c "$CPU" "${WORKLOAD[@]}" \
  > "$OUT/stat.txt" 2>&1
grep -E "^[0-9]" "$OUT/stat.txt" | head -20

# ---------------------------------------------------------------- collector
echo
echo "== B. perfcollect, system-wide on cpu $CPU =="
taskset -c "$CPU" "${WORKLOAD[@]}" > "$OUT/wl.txt" 2>&1 &
WL_PID=$!
sleep 0.3   # let the workload reach steady state before sampling
"$COLL" --cpu "$CPU" --events "$EVENTS" --interval-us 50 \
        --duration 4 --out "$OUT/trace.bin" || true
wait "$WL_PID" 2>/dev/null || true

# ---------------------------------------------------------------- compare
echo
echo "== Comparison =="
CSCA_REPO="$REPO" python3 - "$OUT/stat.txt" "$OUT/trace.bin" "$EVENTS" "$TOLERANCE" <<'PY'
import os, sys
sys.path.insert(0, os.path.join(os.environ["CSCA_REPO"], "process"))
from trace_io import read_trace

stat_path, bin_path, events_csv, tol = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])

# perf stat -x, rows: value,unit,event,time_enabled,percent,...
ref = {}
for line in open(stat_path):
    p = line.split(",")
    if len(p) >= 3 and p[2].strip():
        try:
            ref[p[2].strip()] = int(p[0].strip())
        except ValueError:
            pass

tr = read_trace(bin_path)
tot = tr.totals()

iv = tr.intervals_ns()
mean_us = (sum(iv) / len(iv) / 1000) if len(iv) else 0.0
print(f"trace: {tr.n_samples} samples, {tr.n_events} events, {mean_us:.1f} us mean interval")
print()
print(f"{'counter':<20} {'perf stat':>16} {'perfcollect':>16} {'delta':>9}  verdict")
print(f"{'-'*20} {'-'*16} {'-'*16} {'-'*9}  {'-'*8}")

fails = 0
for ev in events_csv.split(","):
    a = ref.get(ev)
    b = tot.get(ev)
    if a is None or b is None:
        print(f"{ev:<20} {str(a):>16} {str(b):>16} {'':>9}  SKIP")
        continue
    if a == 0:
        print(f"{ev:<20} {a:>16} {b:>16} {'':>9}  SKIP (zero reference)")
        continue
    d = 100.0 * (b - a) / a
    ok = abs(d) <= tol
    if not ok:
        fails += 1
    print(f"{ev:<20} {a:>16,} {b:>16,} {d:>8.2f}%  {'ok' if ok else 'MISMATCH'}")

avail = tr.availability()
worst = min(avail.values()) if avail else 0.0
print()
print(f"worst counter availability: {worst*100:.2f}%")
if worst < 0.995:
    print("  counters were multiplexed; totals are scaled estimates, not counts")
    print("  comparison is unreliable at this event count")
print()
sys.exit(1 if fails else 0)
PY
RC=$?

echo
if [[ $RC -eq 0 ]]; then
  echo "VALIDATION PASSED: perfcollect agrees with perf stat within ${TOLERANCE}%"
else
  echo "VALIDATION FAILED: see MISMATCH rows above."
  echo "The collector's event table may map a name to the wrong hardware event."
fi
exit $RC
