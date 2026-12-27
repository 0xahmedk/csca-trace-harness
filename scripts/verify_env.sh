#!/usr/bin/env bash
# Read-only environment verification for CSCA counter-trace collection.
#
# Changes nothing on the system. Safe to run at any time, by any user.
# Exit 0 = the machine can collect. Exit 1 = it cannot; ACTION lines say why.
#
# Usage: scripts/verify_env.sh [--quiet]
#
# Output goes to the terminal and to logs/phase0/<timestamp>_verify_env.log.

set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$HERE/lib/log.sh"
source "$HERE/lib/perf.sh"

CSCA_INVOCATION="$0 $*"
log_init "verify_env" "phase0"

QUIET=0
[[ "${1:-}" == "--quiet" ]] && QUIET=1

PASS=0; FAIL=0; WARN=0
ACTIONS=()

pass() { PASS=$((PASS+1)); printf '  [PASS] %s\n' "$*"; }
fail() { FAIL=$((FAIL+1)); printf '  [FAIL] %s\n' "$*"; }
warn() { WARN=$((WARN+1)); printf '  [WARN] %s\n' "$*"; }
note() { [[ $QUIET -eq 0 ]] && printf '         %s\n' "$*"; return 0; }
act()  { ACTIONS+=("$*"); }
head_() { printf '\n%s\n' "$*"; }

printf 'CSCA collection environment verification\n'
printf 'host=%s  date=%s\n' "$(hostname)" "$(date -Is)"

# ---------------------------------------------------------------- host
head_ 'Host'
if command -v lscpu >/dev/null 2>&1; then
  VENDOR=$(lscpu | awk -F: '/Vendor ID/{gsub(/^ +/,"",$2);print $2}')
  MODEL=$(lscpu | awk -F: '/Model name/{gsub(/^ +/,"",$2);print $2}')
  CORES=$(lscpu | awk -F: '/^Core\(s\) per socket/{gsub(/ /,"",$2);print $2}')
  THREADS=$(lscpu | awk -F: '/^CPU\(s\)/{gsub(/ /,"",$2);print $2;exit}')
  note "cpu=${MODEL:-?}  vendor=${VENDOR:-?}  cores=${CORES:-?}  threads=${THREADS:-?}"
else
  warn 'lscpu not available; cannot report CPU identity'
fi
note "kernel=$(uname -r)  arch=$(uname -m)"

if [[ -r /proc/sys/kernel/perf_event_paranoid ]]; then
  PARANOID=$(cat /proc/sys/kernel/perf_event_paranoid)
  case "$PARANOID" in
    -1|0) pass "perf_event_paranoid=$PARANOID (counters readable)" ;;
    1)    warn 'perf_event_paranoid=1 (kernel-level counting restricted)'
          act 'Run: sudo sysctl -w kernel.perf_event_paranoid=0' ;;
    *)    fail "perf_event_paranoid=$PARANOID (blocks counter access)"
          act 'Run: sudo sysctl -w kernel.perf_event_paranoid=-1' ;;
  esac
else
  fail '/proc/sys/kernel/perf_event_paranoid unreadable'
fi

if [[ -r /proc/sys/kernel/nmi_watchdog ]]; then
  NMI=$(cat /proc/sys/kernel/nmi_watchdog)
  if [[ "$NMI" == "0" ]]; then
    pass 'nmi_watchdog=0 (no watchdog stealing a PMU counter)'
  else
    warn "nmi_watchdog=$NMI (watchdog consumes a performance counter)"
    act 'Run: sudo sysctl -w kernel.nmi_watchdog=0'
  fi
fi

# ---------------------------------------------------------------- toolchain
head_ 'Toolchain'
for t in gcc make; do
  if command -v "$t" >/dev/null 2>&1; then
    pass "$t: $(command -v "$t")"
  else
    fail "$t not found"
    act 'Install: sudo apt install -y build-essential'
  fi
done
if command -v python3 >/dev/null 2>&1; then
  pass "python3: $(python3 --version 2>&1) at $(command -v python3)"
else
  fail 'python3 not found'
fi

# ---------------------------------------------------------------- perf
head_ 'perf'
# On Ubuntu the presence of /usr/bin/perf proves nothing: it is a dispatcher
# that exits 2 when linux-tools is built for a different kernel than the one
# booted. The only valid test is executing it.
PERF=""
if PERF=$(csca_find_perf); then
  export PERF
  pass "perf runs: $("$PERF" --version 2>&1 | head -1)  ($PERF)"
  [[ "$PERF" != "/usr/bin/perf" ]] && note "resolved past the /usr/bin/perf dispatcher"

  # perf stat prints its report to stderr by design, so stderr content alone
  # means nothing here -- the exit code is the test.
  STAT_OUT=$("$PERF" stat -e cycles -- sleep 0.05 2>&1)
  if [[ $? -eq 0 ]]; then
    pass 'perf can open hardware counters as the current user'
  elif grep -qiE 'permission|denied|paranoid' <<<"$STAT_OUT"; then
    fail "perf is blocked from opening counters: $(tr '\n' ' ' <<<"$STAT_OUT" | cut -c1-140)"
    act 'Run: sudo sysctl -w kernel.perf_event_paranoid=-1'
  else
    warn "perf could not run a basic count: $(tr '\n' ' ' <<<"$STAT_OUT" | cut -c1-140)"
  fi

  # Per-event availability. This is the early form of the Phase 1 resolution
  # step: the base paper's counter names are Intel's, and this PMU is AMD's, so
  # some simply do not exist here. Better to learn that now than mid-collection.
  CANDIDATES=(cache-references cache-misses cycles instructions branches
              branch-misses L1-dcache-load-misses L1-icache-load-misses
              LLC-misses iTLB-load-misses LLC-store-misses LLC-loads
              dTLB-load-misses branch-instructions)
  AVAIL=(); UNSUPPORTED=()

  # perf stat exits 0 even when an event does not exist on the PMU -- it prints
  # "<not supported>". So the exit code is useless here and the output must be
  # parsed instead.
  for e in "${CANDIDATES[@]}"; do
    EOUT=$("$PERF" stat -e "$e" -- sleep 0.02 2>&1)
    if grep -q '<not supported>' <<<"$EOUT"; then
      UNSUPPORTED+=("$e")
    else
      AVAIL+=("$e")
    fi
  done
  note "counter names this PMU supports: ${#AVAIL[@]}/${#CANDIDATES[@]}"
  if [[ ${#UNSUPPORTED[@]} -gt 0 ]]; then
    warn "not present on this PMU: ${UNSUPPORTED[*]}"
    act "Phase 1: substitute AMD-native equivalents for ${#UNSUPPORTED[@]} counters"
  fi

  if [[ ${#AVAIL[@]} -gt 0 ]]; then
    # Group probe. The percentage perf appends is time_running/time_enabled:
    # 100% means the counter ran continuously, a partial value means its reading
    # is a scaled estimate, and 0.00% means it never ran at all. This measures
    # how many events the PMU can actually carry at once.
    MUX_LIST=$(IFS=,; echo "${AVAIL[*]}")
    MUX_OUT=$("$PERF" stat -e "$MUX_LIST" -- sleep 0.3 2>&1)
    FULL=0; PARTIAL=0; STARVED=0; MISSING=0
    for e in "${AVAIL[@]}"; do
      LINE=$(grep -F -- "$e" <<<"$MUX_OUT" | head -1)
      # No line at all means perf produced no reading for this event. Counting
      # it as nothing would let a blocked or unparsable run pass as "no
      # multiplexing", so it is tallied and fails the check below.
      if [[ -z "$LINE" ]] || ! grep -qE '^[[:space:]]*([0-9][0-9,.]*|<not counted>)' <<<"$LINE"; then
        MISSING=$((MISSING+1)); note "  ${e}: no reading in perf output"
        continue
      fi
      if grep -q '<not counted>' <<<"$LINE"; then
        STARVED=$((STARVED+1)); note "  ${e}: 0% — never scheduled onto a counter"
      elif [[ "$LINE" =~ \(([0-9]+\.[0-9]+)%\) ]]; then
        p="${BASH_REMATCH[1]}"
        if awk -v v="$p" 'BEGIN{exit !(v < 99.5)}'; then
          PARTIAL=$((PARTIAL+1)); note "  ${e}: ${p}% — scaled estimate"
        else
          FULL=$((FULL+1)); note "  ${e}: 100%"
        fi
      else
        FULL=$((FULL+1)); note "  ${e}: 100%"
      fi
    done
    printf '         => %d exact, %d scaled, %d starved, %d no reading (of %d requested)\n' \
           "$FULL" "$PARTIAL" "$STARVED" "$MISSING" "${#AVAIL[@]}"
    if [[ $MISSING -gt 0 ]]; then
      fail "${MISSING} counters produced no reading when requested together"
    elif [[ $STARVED -gt 0 ]]; then
      warn "${STARVED} counters get zero counter time when all are requested together"
      act "Phase 1/2: select a subset that fits the PMU's counters exactly"
    elif [[ $PARTIAL -gt 0 ]]; then
      warn "${PARTIAL} counters are multiplexed and report scaled estimates"
      act 'Phase 2: quantify the scaling error before trusting these readings'
    else
      pass "all ${#AVAIL[@]} counters ran unscheduled-free — no multiplexing"
    fi
  fi
else
  fail 'no working perf binary found'
  csca_perf_diagnose | while IFS= read -r l; do note "$l"; done
  act 'Run: sudo scripts/setup_privileged.sh'
fi

# ---------------------------------------------------------------- frequency
head_ 'Frequency control'
GOVS=$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_available_governors 2>/dev/null)
CURGOV=$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null)
DRIVER=$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_driver 2>/dev/null || echo unknown)
note "driver=${DRIVER:-?}  governor=${CURGOV:-?}  available=${GOVS:-?}"

if [[ "$CURGOV" == "performance" ]]; then
  pass 'governor is performance'
else
  warn "governor is '${CURGOV:-unknown}', not performance (counter/clock coupling may vary)"
  act 'Run: sudo scripts/setup_privileged.sh'
fi

EPP_FILE=/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference
if [[ -r "$EPP_FILE" ]]; then
  note "energy_performance_preference=$(cat "$EPP_FILE")"
fi

BOOST=''
for b in /sys/devices/system/cpu/cpufreq/boost /sys/devices/system/cpu/amd_pstate/boost; do
  [[ -r "$b" ]] && BOOST="$b=$(cat "$b")"
done
if [[ -n "$BOOST" ]]; then
  note "boost: $BOOST"
else
  warn 'no boost knob exposed (amd-pstate-epp limits turbo by capping max freq)'
  act 'Phase 2: decide whether to cap scaling_max_freq once clock jitter is measured'
fi

# ---------------------------------------------------------------- topology
head_ 'Cache topology (placement constraints)'
if [[ -d /sys/devices/system/cpu/cpu0/cache ]]; then
  for i in 0 1 2 3; do
    D=/sys/devices/system/cpu/cpu0/cache/index$i
    [[ -d "$D" ]] || continue
    note "index$i: level=$(cat $D/level) type=$(cat $D/type) size=$(cat $D/size) shared=$(cat $D/shared_cpu_list)"
  done
  if [[ -n "$(cat /sys/devices/system/cpu/cpu0/cache/index3/shared_cpu_list 2>/dev/null)" ]]; then
    DISTINCT=$(for c in /sys/devices/system/cpu/cpu*/cache/index3/shared_cpu_list; do
                 cat "$c" 2>/dev/null
               done | sort -u | wc -l | tr -d ' ')
    if [[ "${DISTINCT:-0}" -gt 1 ]]; then
      note "LLC is partitioned into $DISTINCT groups — last-level cache is NOT unified:"
      while IFS= read -r g; do note "  llc-group: $g"; done < <(
        for c in /sys/devices/system/cpu/cpu*/cache/index3/shared_cpu_list; do
          cat "$c" 2>/dev/null
        done | sort -u
      )
      warn 'victim and attacker must be pinned into the SAME LLC group or LLC contention is impossible'
      act 'Apply the same-LLC-group placement rule in the run matrix'
    else
      pass 'LLC appears unified across all CPUs'
    fi
  fi
else
  warn 'sysfs cache topology unavailable'
fi
note "cpu0 SMT siblings: $(cat /sys/devices/system/cpu/cpu0/topology/thread_siblings_list 2>/dev/null)"

# ---------------------------------------------------------------- resources
head_ 'Resources'
DFREE=$(df -BG --output=avail "$HERE" 2>/dev/null | tail -1 | tr -dc '0-9')
note "free disk: ${DFREE:-?} GB   RAM: $(free -h 2>/dev/null | awk '/^Mem:/{print $2}')"
if [[ -n "$DFREE" && "$DFREE" -lt 100 ]]; then
  warn "only ${DFREE} GB free; a full repeat matrix may not fit"
  act 'Reduce recording duration or repeats before scaling the matrix'
else
  pass 'disk headroom looks adequate for the planned matrix'
fi

PWR=$(for p in /sys/class/power_supply/*/type; do
        d=$(dirname "$p")
        [[ "$(cat "$p" 2>/dev/null)" == Mains ]] && cat "$d/online" 2>/dev/null
      done | head -1)
case "$PWR" in
  1) pass 'on mains power (stable clocks, no battery-throttle drift)' ;;
  0) warn 'on battery — thermal and power policy will drift during long collection'
     act 'Collect on mains power' ;;
  *) note 'power source indeterminate' ;;
esac

# ---------------------------------------------------------------- result
head_ 'Result'
printf '  %d passed, %d warnings, %d failures\n' "$PASS" "$WARN" "$FAIL"
if [[ ${#ACTIONS[@]} -gt 0 ]]; then
  printf '\n  Next actions:\n'
  for a in "${ACTIONS[@]}"; do printf '    - %s\n' "$a"; done
fi

if [[ $FAIL -gt 0 ]]; then
  printf '\n  ENVIRONMENT NOT READY for collection.\n'
  exit 1
fi
printf '\n  ENVIRONMENT READY%s\n' "$([[ $WARN -gt 0 ]] && echo ' (with warnings)')"
exit 0
