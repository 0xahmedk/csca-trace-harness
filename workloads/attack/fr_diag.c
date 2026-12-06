/* Flush+Reload diagnostic. Not an attack tool: it attaches to the victim's
 * shared table, flushes every line, touches ONE line itself (like --selftest),
 * and reports the full reload-latency distribution instead of a single guess.
 *
 * It answers why a self-test hit rate is low:
 *   - "rank of the touched line" shows whether the touched line is actually the
 *     fastest. If it is usually rank 0, the primitive works and only the
 *     decision rule is wrong.
 *   - "lines tied at the floor" shows prefetch: when many lines read as fast as
 *     the touched one, argmin cannot separate them.
 *   - "latency by offset from the touched line" exposes adjacent-line / stream
 *     prefetch: if offsets +1, -1, +2 ... read fast, a prefetcher is pulling
 *     neighbours in and the stride is too small.
 *   - the threshold sweep shows whether ANY fixed cycle threshold separates the
 *     touched line from the rest, and at what false-positive cost.
 *
 * Build: make -C workloads/attack fr_diag
 * Needs the victim's shared region to exist (run via scripts/attack_selftest.sh
 * style, or start selfsample --no-work first).
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <x86intrin.h>

#include "../common/csca_shm.h"

static inline uint64_t rdtscp(void) {
    unsigned lo, hi;
    __asm__ __volatile__("rdtscp" : "=a"(lo), "=d"(hi) :: "rcx");
    return ((uint64_t)hi << 32) | lo;
}
static inline void barrier(void) { __asm__ __volatile__("mfence" ::: "memory"); }

static inline uint64_t timed_read(volatile uint8_t *p) {
    _mm_lfence();
    uint64_t a = rdtscp();
    _mm_lfence();
    (void)*p;
    _mm_lfence();
    uint64_t b = rdtscp();
    _mm_lfence();
    return b - a;
}

int main(int argc, char **argv) {
    const char *shm_path = CSCA_SHM_PATH;
    long rounds = 20000;
    long wait_iter = 0;      /* selftest default: no wait, we touch it ourselves */
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--shm") && i + 1 < argc) shm_path = argv[++i];
        else if (!strcmp(argv[i], "--rounds") && i + 1 < argc) rounds = atol(argv[++i]);
        else if (!strcmp(argv[i], "--wait") && i + 1 < argc) wait_iter = atol(argv[++i]);
        else { fprintf(stderr, "usage: %s [--shm P] [--rounds N] [--wait ITERS]\n", argv[0]); return 2; }
    }

    int fd = open(shm_path, O_RDWR);
    if (fd < 0) { fprintf(stderr, "fr_diag: cannot open %s: %s\n  start the victim first\n",
                          shm_path, strerror(errno)); return 1; }
    struct csca_shm *shm = mmap(NULL, sizeof *shm, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (shm == MAP_FAILED) { perror("mmap"); return 1; }
    if (shm->magic != CSCA_SHM_MAGIC) { fprintf(stderr, "fr_diag: not a CSCA region\n"); return 1; }
    for (int i = 0; i < 200 && !shm->ready; i++) { struct timespec t = {0, 10000000L}; nanosleep(&t, NULL); }
    if (!shm->ready) { fprintf(stderr, "fr_diag: victim never ready\n"); return 1; }

    const uint32_t secret = shm->secret;
    volatile uint8_t *tbl = shm->table;
    printf("fr_diag: secret=%u stride=%d lines=%d rounds=%ld wait=%ld\n",
           secret, CSCA_STRIDE, CSCA_TABLE_LINES, rounds, wait_iter);

    /* Histogram buckets (cycles), coarse. */
    const int NB = 12;
    const uint64_t edges[] = {30,40,50,60,70,80,100,150,200,300,500,1000};
    long hist[12] = {0};

    /* Mean latency by signed offset from the secret, to expose neighbour prefetch. */
    const int OFF = 8;                 /* track -8..+8 */
    double off_sum[2*8+1] = {0}; long off_n[2*8+1] = {0};

    long secret_rank_sum = 0;          /* 0 == fastest */
    long secret_is_min = 0;            /* argmin == secret */
    long tie_at_floor_sum = 0;         /* how many lines share the per-round min */
    double secret_lat_sum = 0, other_lat_sum = 0; long other_n = 0;

    static uint64_t lat[CSCA_TABLE_LINES];

    for (long r = 0; r < rounds; r++) {
        for (int i = 0; i < CSCA_TABLE_LINES; i++)
            _mm_clflush((const void *)&tbl[i * CSCA_STRIDE]);
        barrier();

        for (volatile long s = 0; s < wait_iter; s++) { }
        (void)*(volatile uint8_t *)&tbl[secret * CSCA_STRIDE];   /* touch our own line */
        barrier();

        uint64_t rmin = ~0ULL;
        for (int i = 0; i < CSCA_TABLE_LINES; i++) {
            uint64_t d = timed_read(&tbl[i * CSCA_STRIDE]);
            lat[i] = d;
            if (d < rmin) rmin = d;
        }

        /* per-round stats */
        long faster = 0, tie = 0;
        for (int i = 0; i < CSCA_TABLE_LINES; i++) {
            uint64_t d = lat[i];
            if (i != (int)secret && d < lat[secret]) faster++;
            if (d <= rmin + 2) tie++;                 /* within 2 cycles of floor */
            /* histogram */
            for (int b = 0; b < NB; b++) if (d < edges[b]) { hist[b]++; break; }
            /* offset table */
            int off = i - (int)secret;
            if (off >= -OFF && off <= OFF) { off_sum[off+OFF] += (double)d; off_n[off+OFF]++; }
            if (i != (int)secret) { other_lat_sum += (double)d; other_n++; }
        }
        secret_rank_sum += faster;
        if (faster == 0) secret_is_min++;
        tie_at_floor_sum += tie;
        secret_lat_sum += (double)lat[secret];
    }

    printf("\n== touched-line recovery ==\n");
    printf("argmin == touched line : %ld / %ld  (%.1f%%)\n",
           secret_is_min, rounds, 100.0 * secret_is_min / rounds);
    printf("mean rank of touched   : %.2f  (0 = fastest of 256)\n",
           (double)secret_rank_sum / rounds);
    printf("mean lines tied at floor: %.2f\n", (double)tie_at_floor_sum / rounds);
    printf("mean latency touched    : %.1f cycles\n", secret_lat_sum / rounds);
    printf("mean latency others     : %.1f cycles\n", other_lat_sum / other_n);

    printf("\n== latency histogram (all lines, all rounds) ==\n");
    long tot = 0; for (int b = 0; b < NB; b++) tot += hist[b];
    uint64_t lo = 0;
    for (int b = 0; b < NB; b++) {
        printf("  <%4llu cyc : %8ld  (%.1f%%)\n",
               (unsigned long long)edges[b], hist[b], 100.0 * hist[b] / tot);
        lo = edges[b];
    }
    (void)lo;

    printf("\n== mean latency by offset from touched line ==\n");
    for (int o = -OFF; o <= OFF; o++) {
        long n = off_n[o+OFF];
        if (!n) continue;
        printf("  %+3d : %6.1f cyc%s\n", o, off_sum[o+OFF] / n, o == 0 ? "   <- touched" : "");
    }

    printf("\n== threshold sweep (hit = latency < T) ==\n");
    printf("   T   touched-hit%%   mean false lines/round\n");
    for (int ti = 0; ti < NB; ti++) {
        uint64_t T = edges[ti];
        /* recompute cheaply from stored sums is not possible; re-run a light pass */
        long shit = 0; double fsum = 0;
        for (long r = 0; r < 1000 && r < rounds; r++) {
            for (int i = 0; i < CSCA_TABLE_LINES; i++)
                _mm_clflush((const void *)&tbl[i * CSCA_STRIDE]);
            barrier();
            (void)*(volatile uint8_t *)&tbl[secret * CSCA_STRIDE];
            barrier();
            long fcnt = 0; uint64_t sl = 0;
            for (int i = 0; i < CSCA_TABLE_LINES; i++) {
                uint64_t d = timed_read(&tbl[i * CSCA_STRIDE]);
                if (i == (int)secret) sl = d;
                else if (d < T) fcnt++;
            }
            if (sl < T) shit++;
            fsum += (double)fcnt;
        }
        long R = (rounds < 1000) ? rounds : 1000;
        printf("  %4llu   %6.1f%%        %.2f\n",
               (unsigned long long)T, 100.0 * shit / R, fsum / R);
    }

    munmap(shm, sizeof *shm); close(fd);
    return 0;
}
