#!/usr/bin/env bash
# Phase 0 setup: make this machine ready to collect hardware performance counters.
#
# MUST BE RUN BY YOU, WITH ROOT. It cannot run from inside the agent sandbox,
# which has no root and no network.
#
#   sudo scripts/setup_privileged.sh              # apply for this session
#   sudo scripts/setup_privileged.sh --persist    # also survive reboots
#   sudo scripts/setup_privileged.sh --dry-run    # show what would change
#
# Idempotent: safe to re-run. Ends by running verify_env.sh as your user.

set -uo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$REPO_DIR/scripts/lib/log.sh"
source "$REPO_DIR/scripts/lib/perf.sh"

TARGET_USER="${SUDO_USER:-$(logname 2>/dev/null || echo "${USER}")}"
PERSIST=0
DRY=0

for a in "$@"; do
  case "$a" in
    --persist) PERSIST=1 ;;
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

if [[ $EUID -ne 0 ]]; then
  echo "This script must run as root. Re-run with: sudo $0 $*" >&2
  exit 1
fi

CSCA_INVOCATION="$0 $*"
log_init "setup_privileged" "phase0"

say() { printf '\n== %s\n' "$*"; }
do_() { if [[ $DRY -eq 1 ]]; then printf '   [dry-run] %s\n' "$*"; else printf '   %s\n' "$*"; eval "$@"; fi; }

printf 'CSCA Phase 0 setup\n  repo=%s\n  user=%s\n  persist=%s  dry-run=%s\n' \
       "$REPO_DIR" "$TARGET_USER" "$PERSIST" "$DRY"

# ---------------------------------------------------------------- perf
say 'Installing perf'
do_ 'apt-get update -qq'
if dpkg -l 2>/dev/null | grep -q '^ii  linux-tools-common'; then
  echo '   linux-tools-common already installed'
else
  do_ 'DEBIAN_FRONTEND=noninteractive apt-get install -y linux-tools-common'
fi

# linux-tools-generic tracks the newest HWE kernel, NOT the kernel you booted.
# On Ubuntu that mismatch leaves /usr/bin/perf exiting 2 with
# "WARNING: perf not found for kernel <ver>". Installing the exact package for
# the running kernel is the correct fix, but it is often unavailable once the
# archive has moved on -- so fall back to the versioned binary, which works.
RUNNING_KERNEL=$(uname -r)
if apt-cache policy "linux-tools-$RUNNING_KERNEL" 2>/dev/null | grep -q 'Candidate: (none)'; then
  echo "   linux-tools-$RUNNING_KERNEL is not in the archive for this release"
  echo '   installing linux-tools-generic; the versioned perf binary will be used'
  do_ 'DEBIAN_FRONTEND=noninteractive apt-get install -y linux-tools-generic'
else
  do_ "DEBIAN_FRONTEND=noninteractive apt-get install -y linux-tools-$RUNNING_KERNEL"
  do_ 'DEBIAN_FRONTEND=noninteractive apt-get install -y linux-tools-generic'
fi

say 'Resolving a working perf binary'
if PERF=$(csca_find_perf); then
  echo "   working perf: $PERF"
  echo "   version     : $("$PERF" --version 2>&1 | head -1)"
  if [[ "$PERF" != "/usr/bin/perf" ]]; then
    cat <<EOF
   NOTE: /usr/bin/perf itself is broken by the kernel/tools version mismatch.
         Two ways to get a working 'perf' in your shell:

           export PATH="$REPO_DIR/bin:\$PATH"      # per shell, via the repo shim
           sudo ln -sf "$PERF" /usr/local/bin/perf  # system-wide (your call)

         The repo's own scripts resolve it automatically either way.
EOF
  fi
else
  echo '   ERROR: no working perf binary after install.'
  csca_perf_diagnose | sed 's/^/   /'
fi

# ---------------------------------------------------------------- kernel knobs
say 'Kernel counter permissions'

# perf_event_paranoid: -1 lets TARGET_USER read counters without root. This is a
# real relaxation of a security boundary; it is scoped to a research machine.
do_ 'sysctl -w kernel.perf_event_paranoid=-1'

# nmi_watchdog occupies a performance counter and injects periodic NMIs, which
# both steals a PMC from our event group and perturbs the measurement.
do_ 'sysctl -w kernel.nmi_watchdog=0'

if [[ $PERSIST -eq 1 ]]; then
  say 'Persisting sysctl settings'
  do_ 'install -d /etc/sysctl.d'
  if [[ $DRY -eq 1 ]]; then
    echo '   [dry-run] would write /etc/sysctl.d/99-csca-collection.conf'
  else
    cat > /etc/sysctl.d/99-csca-collection.conf <<'EOF'
# CSCA counter-trace collection (Phase 0). Remove this file to revert.
kernel.perf_event_paranoid = -1
kernel.nmi_watchdog = 0
EOF
    echo '   wrote /etc/sysctl.d/99-csca-collection.conf'
    do_ 'sysctl --system >/dev/null'
  fi
fi

# ---------------------------------------------------------------- frequency
say 'Locking frequency'
NCORES=$(nproc)
if [[ -d /sys/devices/system/cpu/cpu0/cpufreq ]]; then
  GOVS=$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_available_governors 2>/dev/null)
  if grep -qw performance <<<"$GOVS"; then
    for i in $(seq 0 $((NCORES-1))); do
      do_ "echo performance > /sys/devices/system/cpu/cpu$i/cpufreq/scaling_governor"
    done
  else
    echo "   WARNING: 'performance' governor unavailable (have: $GOVS)"
  fi

  EPP_AVAIL=$(cat /sys/devices/system/cpu/cpu0/cpufreq/energy_performance_available_preferences 2>/dev/null || true)
  if grep -qw performance <<<"$EPP_AVAIL"; then
    for i in $(seq 0 $((NCORES-1))); do
      do_ "echo performance > /sys/devices/system/cpu/cpu$i/cpufreq/energy_performance_preference"
    done
  fi

  # Report the frequency knobs that exist. Nothing is written to
  # scaling_max_freq: capping it changes performance characteristics and should
  # be a deliberate choice made once Phase 2 has measured clock jitter.
  echo '   frequency knobs found:'
  for k in scaling_max_freq cpuinfo_max_freq amd_pstate_max_freq scaling_min_freq; do
    [[ -r "/sys/devices/system/cpu/cpu0/cpufreq/$k" ]] && \
      echo "     $k = $(cat "/sys/devices/system/cpu/cpu0/cpufreq/$k")"
  done
  for b in /sys/devices/system/cpu/cpufreq/boost /sys/devices/system/cpu/amd_pstate/boost; do
    [[ -e "$b" ]] && echo "     $b = $(cat "$b" 2>/dev/null)"
  done
  echo '   NOTE: with no boost knob on amd-pstate-epp, turbo can only be limited'
  echo '         by capping scaling_max_freq. Left uncapped: decide after Phase 2.'
fi

# ---------------------------------------------------------------- verify
say 'Re-verifying as the target user'
if [[ $DRY -eq 1 ]]; then
  echo "   [dry-run] would run: sudo -u $TARGET_USER $REPO_DIR/scripts/verify_env.sh"
else
  chmod +x "$REPO_DIR"/scripts/*.sh "$REPO_DIR"/bin/perf 2>/dev/null || true
  if [[ -n "$TARGET_USER" && "$TARGET_USER" != "root" ]]; then
    sudo -u "$TARGET_USER" "$REPO_DIR/scripts/verify_env.sh" || true
  else
    "$REPO_DIR/scripts/verify_env.sh" || true
  fi
fi

# This script runs as root, so its own log is root-owned; hand it back to you.
if [[ $DRY -eq 0 && -n "$TARGET_USER" && "$TARGET_USER" != "root" ]]; then
  chown "$TARGET_USER" "$CSCA_LOG_FILE" 2>/dev/null || true
  chown -R "$TARGET_USER" "$REPO_DIR/logs" 2>/dev/null || true
fi

cat <<EOF

== Reminder
These settings apply to this boot only unless --persist was used. Re-run
scripts/verify_env.sh before every collection session: a reboot silently
restores perf_event_paranoid=4 and nmi_watchdog=1.

Logs from this run: $CSCA_LOG_FILE
EOF
