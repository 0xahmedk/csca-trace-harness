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

while [[ $# -gt 0 ]]; do
  case "$1" in
    --duration) DURATION="$2"; shift 2 ;;
    --mibench) MB="$2"; shift 2 ;;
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
  "consumer/typeset:lout-3.24/lout"
)
RUN=()
for c in "${CANDIDATES[@]}"; do
  dir="${c%%:*}"; bin="${c##*:}"
  [[ -x "$MB/$dir/$bin" && -f "$MB/$dir/runme_large.sh" ]] && RUN+=("$dir")
done
if [[ ${#RUN[@]} -eq 0 ]]; then
  echo "run_benign: no MiBench benchmarks built; run scripts/build_mibench.sh" >&2
  exit 1
fi

end=$(( $(date +%s) + DURATION ))
i=0; passes=0
echo "run_benign: cycling ${#RUN[@]} benchmarks for ${DURATION}s: ${RUN[*]}"
while [[ $(date +%s) -lt $end ]]; do
  dir="${RUN[$(( i % ${#RUN[@]} ))]}"
  ( cd "$MB/$dir" && bash runme_large.sh ) >/dev/null 2>&1 || true
  i=$((i+1)); [[ $(( i % ${#RUN[@]} )) -eq 0 ]] && passes=$((passes+1))
done
echo "run_benign: $i benchmark runs ($passes full passes) over ${DURATION}s"
