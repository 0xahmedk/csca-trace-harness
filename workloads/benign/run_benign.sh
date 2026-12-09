#!/usr/bin/env bash
# Diverse benign workload for VNA (no-attack) sessions.
#
#   workloads/benign/run_benign.sh --duration S [--mibench DIR]
#
# Cycles, round-robin, through the MiBench benchmarks that built, running each
# one's own standard runme_large.sh invocation, until --duration elapses. The
# result is a benign trace whose cache behaviour is varied and sometimes heavy
# (jpeg/lame/mad media codecs, FFT, hashing, compression) rather than the flat
# signature of a single AES loop — the realistic benign class RO2 calls for, and
# the source of genuine false alarms for the detector.
#
# The caller pins this to the victim core (taskset) and monitors that core, so
# whichever benchmark is running is what the counters see. Benchmark outputs are
# written inside third_party (gitignored) and ignored.

set -uo pipefail
REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
MB="$REPO_DIR/third_party/mibench"
DURATION=60
INSTANCE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --duration) DURATION="$2"; shift 2 ;;
    --mibench) MB="$2"; shift 2 ;;
    --instance) INSTANCE="$2"; shift 2 ;;
    -h|--help) sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

# Benchmarks to cycle: directory + run script. Only those whose binary built are
# kept, so a missing one (e.g. tiff) is skipped rather than aborting the cycle.
CANDIDATES=(
  "security/sha:sha"
  "security/blowfish:bf"
  "security/rijndael:rijndael"
  "telecomm/CRC32:crc"
  "telecomm/FFT:fft"
  "telecomm/adpcm:bin/rawcaudio"
  "telecomm/gsm:bin/toast"
  "consumer/jpeg:jpeg-6a/cjpeg"
  "consumer/lame:lame3.70/lame"
  "consumer/mad:mad-0.14.2b/madplay"
  # consumer/typeset (lout) dropped: MiBench's large.lout fails on its own
  # include macros (`@TOI unknown`); it is text layout, not a cache-heavy workload.
)
# Benchmarks that exit non-zero on success (blowfish's bf.c ends with exit(1)).
EXIT1_OK=" security/blowfish "
RUN=()
for c in "${CANDIDATES[@]}"; do
  dir="${c%%:*}"; bin="${c##*:}"
  [[ -x "$MB/$dir/$bin" && -f "$MB/$dir/runme_large.sh" ]] && RUN+=("$dir")
done
if [[ ${#RUN[@]} -eq 0 ]]; then
  echo "run_benign: no MiBench benchmarks built; run scripts/build_mibench.sh" >&2
  exit 1
fi

# --instance NAME: run from a private copy of the benchmarks, so two cyclers at
# once (e.g. victim core + its SMT sibling) never overwrite each other's output
# files. The copy is made once and reused; same layout, so CRC32's
# ../adpcm/data input still resolves.
if [[ -n "$INSTANCE" ]]; then
  INST="$REPO_DIR/third_party/mibench_inst/$INSTANCE"
  if [[ ! -f "$INST/.ready" ]]; then
    for dir in "${RUN[@]}"; do
      mkdir -p "$INST/$(dirname "$dir")"
      cp -a "$MB/$dir" "$INST/$dir"
    done
    touch "$INST/.ready"
  fi
  MB="$INST"
fi

# The orchestrator passes a float (e.g. 23.0); bash arithmetic is integer-only,
# so round up to whole seconds (the collector, not this loop, sets the window).
DURATION=$(awk -v d="$DURATION" 'BEGIN { n = int(d); if (n < d) n++; print n }')

end=$(( $(date +%s) + DURATION ))
i=0; passes=0; fails=0; failed=()
summary() {
  echo "run_benign: $i benchmark runs ($passes full passes), $fails failed"
  [[ ${#failed[@]} -gt 0 ]] && echo "run_benign: failing benchmarks: ${failed[*]}"
}
# The orchestrator stops the cycler with SIGTERM at session end; report first.
trap 'summary; exit 0' TERM INT
echo "run_benign: cycling ${#RUN[@]} benchmarks for ${DURATION}s: ${RUN[*]}"
while [[ $(date +%s) -lt $end ]]; do
  dir="${RUN[$(( i % ${#RUN[@]} ))]}"
  # Several runme_large.sh scripts call their binary by bare name (`sha ...`, not
  # `./sha ...`), as MiBench expected the benchmark dir on PATH; provide that.
  err=$( cd "$MB/$dir" && PATH="$MB/$dir:$PATH" bash runme_large.sh 2>&1 >/dev/null ); rc=$?
  [[ $rc -eq 1 && "$EXIT1_OK" == *" $dir "* ]] && rc=0
  if [[ $rc -ne 0 ]]; then
    fails=$((fails+1))
    if [[ " ${failed[*]} " != *" $dir "* ]]; then
      failed+=("$dir")
      echo "run_benign: $dir failed: $(printf '%s' "$err" | tail -3 | tr '\n' ' ')"
    fi
  fi
  i=$((i+1)); [[ $(( i % ${#RUN[@]} )) -eq 0 ]] && passes=$((passes+1))
done
summary
exit 0
