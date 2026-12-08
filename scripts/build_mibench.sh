#!/usr/bin/env bash
# Build the MiBench benchmarks used as diverse benign workloads (RO2).
#
#   scripts/build_mibench.sh
#
# Tries each benchmark in turn, keeps going past failures, and ends with a table
# of which run binaries exist. MiBench is 2000s-era C, so some builds fail on a
# modern gcc; each failure is shown in the log so it can be fixed individually.
# Output is logged to logs/runs/.

set -uo pipefail
REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$REPO_DIR/scripts/lib/log.sh"
CSCA_INVOCATION="$0"
log_init "build_mibench" "runs"

MB="$REPO_DIR/third_party/mibench"
# Old C: tolerate implicit declarations / int conversions and common symbols.
export CFLAGS="-O2 -fcommon -std=gnu89 -Wno-implicit-function-declaration -Wno-implicit-int -Wno-incompatible-pointer-types -Wno-int-conversion"

step() {  # name dir command...
  local name="$1" dir="$2"; shift 2
  echo; echo "==================== $name ($dir) ===================="
  if [[ ! -d "$MB/$dir" ]]; then echo "missing dir"; return; fi
  ( cd "$MB/$dir" && "$@" ) 2>&1 | tail -15
  echo "[$name] exit ${PIPESTATUS[0]}"
}

# Leniency passed through CC, NOT CFLAGS: overriding CFLAGS on the make command
# line replaces each Makefile's own flags, which dropped gsm's -I include path and
# typeset's -DHYPH_DIR/-DMAPS_DIR defines in the first run.
CCL="gcc -std=gnu89 -fcommon -Wno-implicit-function-declaration -Wno-implicit-int -Wno-incompatible-pointer-types -Wno-int-conversion"

# plain Makefiles (these built fine with the CFLAGS override; make is a no-op now)
step sha       security/sha       make CFLAGS="$CFLAGS"
step blowfish  security/blowfish  make CFLAGS="$CFLAGS"
# CRC32's Makefile hardcodes `gcc` with no flag variables, so compile it directly.
step CRC32     telecomm/CRC32     $CCL -static -O3 -o crc crc_32.c
step FFT       telecomm/FFT       make CFLAGS="$CFLAGS"
step gsm       telecomm/gsm       make CC="$CCL"
step adpcm     telecomm/adpcm/src make CFLAGS="$CFLAGS"
# autoconf-era consumer benchmarks
step jpeg      consumer/jpeg/jpeg-6a   bash -c "./configure >/dev/null && make CFLAGS=\"$CFLAGS\""
# lame 3.70 trips glibc's _FORTIFY_SOURCE buffer check (on by default in Ubuntu's
# gcc) and aborts; build it without fortification, as MiBench originally ran it.
# `make clean` forces a rebuild of objects compiled with the old flags.
step lame      consumer/lame/lame3.70  bash -c "make clean >/dev/null; make CC=\"$CCL -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=0\""
step mad       consumer/mad/mad-0.14.2b bash -c "./configure --disable-shared >/dev/null && make CFLAGS=\"$CFLAGS\""
# tiff: configure output is shown (not discarded) so its failure reason is visible.
# Optional — jpeg/lame/mad already cover the cache-heavy media workloads.
step tiff      consumer/tiff-v3.5.4    bash -c "./configure --noninteractive 2>&1 | tail -20; make CC=\"$CCL\""
step typeset   consumer/typeset/lout-3.24 make CC="$CCL"

echo; echo "==================== RESULT: run binaries ===================="
for b in security/sha/sha security/blowfish/bf security/rijndael/rijndael \
         telecomm/CRC32/crc telecomm/FFT/fft telecomm/gsm/bin/toast \
         telecomm/adpcm/bin/rawcaudio consumer/jpeg/jpeg-6a/cjpeg \
         consumer/jpeg/jpeg-6a/djpeg consumer/lame/lame3.70/lame \
         consumer/mad/mad-0.14.2b/madplay consumer/tiff-v3.5.4/tools/tiff2rgba \
         consumer/typeset/lout-3.24/lout; do
  if [[ -x "$MB/$b" ]]; then echo "  OK   $b"; else echo "  --   $b"; fi
done
