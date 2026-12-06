#!/usr/bin/env bash
# Read or set the Intel hardware-prefetcher control MSR (0x1A4) on chosen CPUs.
#
#   scripts/prefetch_ctl.sh --read  --cpus 2,4         # show state, change nothing
#   scripts/prefetch_ctl.sh --disable --cpus 4         # turn all 4 prefetchers OFF
#   scripts/prefetch_ctl.sh --enable  --cpus 4         # restore (all ON)
#
# MSR 0x1A4 bits (1 = DISABLED):
#   bit0 L2 hardware prefetcher   bit1 L2 adjacent-line
#   bit2 DCU (L1) prefetcher      bit3 DCU IP prefetcher
# So 0x0 = everything on (reset default), 0xF = everything off.
#
# Needs root (reads/writes /dev/cpu/N/msr). Per logical CPU. Resets on reboot.
# Output is logged to logs/tests/. This changes the measurement environment, so
# the value used must be recorded with any session it applies to.

set -uo pipefail
REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$REPO_DIR/scripts/lib/log.sh"

MODE=""; CPUS=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --read) MODE="read"; shift ;;
    --disable) MODE="disable"; shift ;;
    --enable) MODE="enable"; shift ;;
    --cpus) CPUS="$2"; shift 2 ;;
    -h|--help) sed -n '2,16p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
[[ -n "$MODE" && -n "$CPUS" ]] || { echo "need a mode and --cpus; see --help" >&2; exit 2; }

CSCA_INVOCATION="$0 --$MODE --cpus $CPUS"
log_init "prefetch_ctl" "tests"
RC=0
trap '_csca_log_exit $RC' EXIT

if [[ $EUID -ne 0 ]]; then
  echo "must run as root (reads/writes MSR). Re-run with: sudo $0 --$MODE --cpus $CPUS" >&2
  RC=1; exit 1
fi
command -v rdmsr >/dev/null || { echo "rdmsr not found (install msr-tools)" >&2; RC=1; exit 1; }
modprobe msr 2>/dev/null || true

# The msr module gates writes behind allow_writes, which defaults to off on
# recent kernels: rdmsr works but wrmsr fails with EPERM. Open it for writes.
AW=/sys/module/msr/parameters/allow_writes
if [[ "$MODE" != "read" && -e "$AW" ]]; then
  cur=$(cat "$AW" 2>/dev/null || echo "?")
  if [[ "$cur" != "on" ]]; then
    echo "msr allow_writes=$cur -> on (kernel write gate)"
    echo on > "$AW" 2>/dev/null || echo "  WARNING: could not set $AW"
  fi
fi

decode() {   # $1 = hex value without 0x
  local v=$((16#$1))
  printf 'L2-hw=%s L2-adj=%s DCU=%s DCU-IP=%s' \
    $(( v&1 ? 0:1 )) $(( v&2 ? 0:1 )) $(( v&4 ? 0:1 )) $(( v&8 ? 0:1 ))
  # prints 1 for ON, 0 for OFF, per prefetcher
}

TARGET=""
case "$MODE" in
  disable) TARGET=0xf ;;
  enable)  TARGET=0x0 ;;
esac

IFS=',' read -ra LIST <<< "$CPUS"
for c in "${LIST[@]}"; do
  dev="/dev/cpu/$c/msr"
  [[ -e "$dev" ]] || { echo "cpu $c: no $dev (msr module?)"; RC=1; continue; }
  before=$(rdmsr -p "$c" 0x1a4 2>&1) || { echo "cpu $c: rdmsr failed: $before"; RC=1; continue; }
  if [[ "$MODE" == "read" ]]; then
    echo "cpu $c: 0x1a4 = 0x$before   prefetchers ON? [$(decode "$before")]"
    continue
  fi
  if ! werr=$(wrmsr -p "$c" 0x1a4 "$TARGET" 2>&1); then
    echo "cpu $c: wrmsr failed: ${werr:-unknown error}"; RC=1; continue
  fi
  after=$(rdmsr -p "$c" 0x1a4)
  echo "cpu $c: 0x$before -> 0x$after   prefetchers ON? [$(decode "$after")]"
done
exit $RC
