#!/usr/bin/env bash
# Diagnose a failing Flush+Reload self-test. Starts an idle victim (--no-work) so
# the shared table exists, then runs fr_diag, which touches its own line and
# reports the full reload-latency distribution. Read-only on the dataset: writes
# no traces. Output is logged to logs/tests/.
#
#   scripts/attack_diag.sh [--victim-cpu N] [--attacker-cpu N] [--rounds N]

set -uo pipefail
REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$REPO_DIR/scripts/lib/log.sh"

VICTIM_CPU=2
ATTACKER_CPU=4
ROUNDS=20000
while [[ $# -gt 0 ]]; do
  case "$1" in
    --victim-cpu) VICTIM_CPU="$2"; shift 2 ;;
    --attacker-cpu) ATTACKER_CPU="$2"; shift 2 ;;
    --rounds) ROUNDS="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

CSCA_INVOCATION="$0 --victim-cpu $VICTIM_CPU --attacker-cpu $ATTACKER_CPU --rounds $ROUNDS"
log_init "attack_diag" "tests"

VICTIM="$REPO_DIR/workloads/victim/selfsample"
DIAG="$REPO_DIR/workloads/attack/fr_diag"
[[ -x "$VICTIM" ]] || { echo "missing $VICTIM; run make" >&2; exit 1; }
[[ -x "$DIAG" ]] || { echo "missing $DIAG; run: make -C workloads diag" >&2; exit 1; }

OUT=$(mktemp -d "${TMPDIR:-/tmp}/csca-diag.XXXXXX")
VPID=""
cleanup() { [[ -n "$VPID" ]] && kill "$VPID" 2>/dev/null; wait 2>/dev/null; rm -rf "$OUT"; }
trap 'cleanup; _csca_log_exit $RC' EXIT
RC=1

echo "victim cpu $VICTIM_CPU (--no-work), diag cpu $ATTACKER_CPU, $ROUNDS rounds"
echo
taskset -c "$VICTIM_CPU" "$VICTIM" --no-work --events instructions \
  --duration 120 --out "$OUT/victim.bin" >/dev/null 2>&1 &
VPID=$!
sleep 0.3

taskset -c "$ATTACKER_CPU" "$DIAG" --rounds "$ROUNDS"
RC=$?
exit $RC
