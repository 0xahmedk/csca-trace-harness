#!/usr/bin/env bash
# Resolve a perf binary that ACTUALLY RUNS. SOURCE this file; do not execute it.
#
#   source ".../lib/perf.sh"
#   PERF=$(csca_find_perf) || { echo "no working perf"; exit 1; }
#
# Why this exists: on Ubuntu, /usr/bin/perf is a dispatcher script that looks for
# /usr/lib/linux-tools/<running-kernel>/perf. When the installed linux-tools
# package is built for a different kernel than the one you booted -- the normal
# result of a kernel upgrade that has not been rebooted into -- the dispatcher
# exits 2 and prints "WARNING: perf not found for kernel <ver>".
#
# That means `command -v perf` succeeding proves nothing. The only valid test is
# running it. The versioned binaries under /usr/lib/linux-tools-<ver>/perf are
# normally fine on a nearby kernel, because perf's userspace is built to
# tolerate a range of kernel versions.

# Print the path to a working perf binary. Returns non-zero if none is usable.
csca_find_perf() {
  local c

  # 1. Explicit override always wins.
  if [[ -n "${CSCA_PERF:-}" ]]; then
    if csca_perf_works "$CSCA_PERF"; then
      printf '%s' "$CSCA_PERF"; return 0
    fi
    printf 'csca_find_perf: CSCA_PERF=%s is not a working perf\n' "$CSCA_PERF" >&2
    return 1
  fi

  # 2. Whatever `perf` resolves to on PATH, if it actually runs.
  c=$(command -v perf 2>/dev/null) || true
  if [[ -n "$c" ]] && csca_perf_works "$c"; then
    printf '%s' "$c"; return 0
  fi

  # 3. Versioned binaries, newest first -- the usual working case.
  local candidates
  candidates=$(ls -1d /usr/lib/linux-tools-*/perf 2>/dev/null | sort -Vr)
  local f
  for f in $candidates; do
    if csca_perf_works "$f"; then
      printf '%s' "$f"; return 0
    fi
  done

  return 1
}

# True if $1 is an executable perf that reports a version and exits 0.
# Stderr is suppressed so the dispatcher's WARNING does not leak into reports.
csca_perf_works() {
  local p="$1"
  [[ -x "$p" ]] || return 1
  "$p" --version >/dev/null 2>&1
}

# Print a human-readable diagnosis of why perf is unavailable, for log output.
csca_perf_diagnose() {
  local c
  c=$(command -v perf 2>/dev/null) || true
  if [[ -n "$c" ]]; then
    printf 'perf on PATH (%s) does not run. Its output:\n' "$c"
    "$c" --version 2>&1 | sed 's/^/    /'
  else
    printf 'no perf on PATH.\n'
  fi
  printf '  running kernel  : %s\n' "$(uname -r)"
  printf '  versioned binaries found:\n'
  ls -1d /usr/lib/linux-tools-*/perf 2>/dev/null | sed 's/^/    /' || printf '    (none)\n'
  printf '  installed tools :\n'
  dpkg -l 2>/dev/null | awk '/linux-tools/{printf "    %s %s\n", $2, $3}'
}
