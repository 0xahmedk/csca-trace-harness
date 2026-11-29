#!/usr/bin/env bash
# Shared logging helper. SOURCE this file; do not execute it.
#
#   source "$(dirname "${BASH_SOURCE[0]}")/lib/log.sh"
#   CSCA_INVOCATION="$0 $*"
#   log_init "probe" "phase1"
#   ... script body ...
#
# Everything the script writes to stdout or stderr is shown in the terminal AND
# appended to logs/<phase>/<timestamp>_<name>_<pid>.log. A header records who
# ran it, from where, on which host and kernel, and with which arguments; a
# footer records when it ended and its exit code.
#
# logs/<phase>/latest.log always points at the most recent run of that phase.
#
# Override the location with CSCA_LOG_ROOT=/some/dir.

# Resolve the repo root from this file's location, so logging works no matter
# which directory the caller was invoked from.
_csca_log_root() {
  if [[ -n "${CSCA_LOG_ROOT:-}" ]]; then
    printf '%s' "$CSCA_LOG_ROOT"
    return
  fi
  local here
  here=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
  printf '%s/logs' "$here"
}

log_init() {
  local name="${1:-run}" phase="${2:-general}"

  CSCA_LOG_DIR="$(_csca_log_root)/$phase"
  mkdir -p "$CSCA_LOG_DIR" || { echo "cannot create log dir $CSCA_LOG_DIR" >&2; return 1; }

  CSCA_LOG_FILE="$CSCA_LOG_DIR/$(date +%Y-%m-%dT%H-%M-%S)_${name}_$$.log"
  export CSCA_LOG_FILE CSCA_LOG_DIR

  # Mirror stdout+stderr to the terminal and the file for the rest of the script.
  exec > >(tee -a "$CSCA_LOG_FILE") 2>&1

  ln -sfn "$(basename "$CSCA_LOG_FILE")" "$CSCA_LOG_DIR/latest.log" 2>/dev/null || true

  _csca_log_header "$name" "$phase"
  trap '_csca_log_exit $?' EXIT
}

_csca_log_header() {
  local name="$1" phase="$2"
  printf '===== csca: %s =====\n' "$name"
  printf 'phase      : %s\n' "$phase"
  printf 'started    : %s\n' "$(date -Is)"
  printf 'host       : %s\n' "$(hostname)"
  printf 'user       : %s\n' "$(id -un)"
  printf 'cwd        : %s\n' "$PWD"
  printf 'kernel     : %s\n' "$(uname -r)"
  printf 'command    : %s\n' "${CSCA_INVOCATION:-$name}"
  if git -C "$(dirname "$CSCA_LOG_DIR")" rev-parse --short HEAD >/dev/null 2>&1; then
    printf 'git commit : %s\n' "$(git -C "$(dirname "$CSCA_LOG_DIR")" rev-parse --short HEAD)"
  fi
  printf 'log file   : %s\n' "$CSCA_LOG_FILE"
  printf '========================\n\n'
}

_csca_log_exit() {
  local rc="${1:-0}"
  printf '\n========================\n'
  printf 'ended      : %s\n' "$(date -Is)"
  printf 'exit code  : %s\n' "$rc"
  printf 'log saved  : %s\n' "$CSCA_LOG_FILE"
  printf '========================\n'
  # Give the tee subprocess a moment to drain before the shell exits, otherwise
  # the final lines can be lost from the file.
  sleep 0.1
}

# Log an arbitrary note from inside a script.
log_note() { printf '[log] %s\n' "$*"; }

# Log the resolved perf binary, once it is known.
log_perf() {
  printf '[log] perf binary : %s\n' "${PERF:-unresolved}"
  [[ -n "${PERF:-}" ]] && printf '[log] perf version: %s\n' "$("$PERF" --version 2>&1 | head -1)"
}
