#!/usr/bin/env bash
# Verify the Flush+Reload primitive on this machine, before any attack session.
#
#   scripts/attack_selftest.sh [--victim-cpu N] [--attacker-cpu N] [--duration S]
#
# The attacker needs the victim's shared table to exist, so a victim is started
# with its workload disabled (--no-work): it publishes the table and never
# touches it. The attacker then touches the target line itself (--selftest), so
# a hit rate near 100% means the flush and timing primitive work here, with no
# dependence on the victim. Chance is 1/256 = 0.39%.
#
# Output is logged to logs/tests/. Exit code is the attacker's: 0 = works,
# 3 = did not separate the line clearly.

set -uo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$REPO_DIR/scripts/lib/log.sh"

VICTIM_CPU=2
ATTACKER_CPU=4
DURATION=5

while [[ $# -gt 0 ]]; do
  case "$1" in
    --victim-cpu) VICTIM_CPU="$2"; shift 2 ;;
    --attacker-cpu) ATTACKER_CPU="$2"; shift 2 ;;
    --duration) DURATION="$2"; shift 2 ;;
    -h|--help) sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

CSCA_INVOCATION="$0 --victim-cpu $VICTIM_CPU --attacker-cpu $ATTACKER_CPU --duration $DURATION"
log_init "attack_selftest" "tests"

VICTIM="$REPO_DIR/workloads/victim/selfsample"
ATTACKER="$REPO_DIR/workloads/attack/fr_attacker"
for f in "$VICTIM" "$ATTACKER"; do
  [[ -x "$f" ]] || { echo "missing $f; run make" >&2; exit 1; }
done

OUT=$(mktemp -d "${TMPDIR:-/tmp}/csca-selftest.XXXXXX")
VPID=""
cleanup() { [[ -n "$VPID" ]] && kill "$VPID" 2>/dev/null; wait 2>/dev/null; rm -rf "$OUT"; }
trap 'cleanup; _csca_log_exit $RC' EXIT
RC=1

echo "victim cpu $VICTIM_CPU (--no-work), attacker cpu $ATTACKER_CPU, ${DURATION}s"
echo

# The victim outlives the attacker by a margin, then is stopped explicitly.
taskset -c "$VICTIM_CPU" "$VICTIM" --no-work --events instructions \
  --duration "$((DURATION + 10))" --out "$OUT/victim.bin" &
VPID=$!

taskset -c "$ATTACKER_CPU" "$ATTACKER" --selftest --duration "$DURATION"
RC=$?

echo
case $RC in
  0) echo "SELFTEST PASSED: the primitive separates the touched line on this machine" ;;
  3) echo "SELFTEST FAILED: no clear separation; tune spacing/order before any attack session" ;;
  *) echo "SELFTEST ERROR: attacker exited $RC" ;;
esac
exit $RC
