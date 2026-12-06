#!/usr/bin/env bash
# Run any command with its output mirrored to a log file, so a run can be
# reviewed afterwards without copying it out of the terminal.
#
#   scripts/run_logged.sh NAME -- COMMAND [ARGS...]
#
# Output goes to the terminal AND logs/runs/<timestamp>_NAME_<pid>.log, with the
# standard header (host, kernel, git commit, full command line) and footer (exit
# code). logs/runs/latest.log always points at the most recent run. The
# command's exit code is passed through.

set -uo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$REPO_DIR/scripts/lib/log.sh"

if [[ $# -lt 3 || "$2" != "--" ]]; then
  sed -n '2,11p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
  exit 2
fi
NAME="$1"; shift 2

CSCA_INVOCATION="$(printf '%q ' "$@")"
log_init "$NAME" "runs"

"$@"
exit $?
