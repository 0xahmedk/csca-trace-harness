/* fr_attacker - a Flush+Reload attack against selfsample's shared table.
 *
 * Deliberately self-contained rather than using an external toolkit: the harness
 * must run on any machine with nothing but a compiler, and the attack has to be
 * inspectable and modifiable to add Prime+Probe or Flush+Flush later.
 *
 * One round:
 *   1. clflush every line of the shared table, evicting it from all cache levels.
 *   2. wait for the victim to run.
 *   3. time a reload of each line. The one the victim touched is back in cache and
 *      reloads fast; the rest miss and are slow. The fastest line is the guess.
 *
 * The attacker reports how often the guess matches the victim's actual byte. That
 * number is the point of this program: an attack that does not actually work
 * produces a dataset of benign traces wearing attack labels, which is worse than
 * no dataset at all. Run this before trusting any attack recording.
 *
 * Build:  make -C workloads/attack
 * Usage:  ./fr_attacker [--shm PATH] [--duration S] [--reloads N] [--print-every N]
 */

#define _GNU_SOURCE

#include <emmintrin.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "../common/csca_shm.h"

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int s) { (void)s; g_stop = 1; }

static inline uint64_t rdtscp(void) {
    uint32_t lo, hi;
    __asm__ __volatile__("rdtscp" : "=a"(lo), "=d"(hi) :: "rcx");
    return ((uint64_t)hi << 32) | lo;
}

static inline void barrier(void) { __asm__ __volatile__("mfence" ::: "memory"); }

/* Time one dependent load. The leading lfence stops the load from being issued
 * early; rdtscp alone is not a serialising instruction, and without this the
 * measured interval reflects the pipe rather than the memory access. */
static inline uint64_t timed_read(volatile uint8_t *p) {
    _mm_lfence();
    uint64_t a = rdtscp();
    _mm_lfence();
    (void)*(volatile uint8_t *)p;
    _mm_lfence();
    uint64_t b = rdtscp();
    return b - a;
}

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

int main(int argc, char **argv) {
    const char *shm_path = CSCA_SHM_PATH;
    double duration = 60.0;
    int print_every = 0;
    long reloads = 1;
    int selftest = 0;

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
#define NEXT() (i + 1 < argc ? argv[++i] : (fprintf(stderr, "missing value for %s\n", a), exit(2), ""))
        if (!strcmp(a, "--shm")) shm_path = NEXT();
        else if (!strcmp(a, "--duration")) duration = atof(NEXT());
        else if (!strcmp(a, "--reloads")) reloads = atol(NEXT());
        else if (!strcmp(a, "--print-every")) print_every = atoi(NEXT());
        else if (!strcmp(a, "--selftest")) selftest = 1;
        else if (!strcmp(a, "-h") || !strcmp(a, "--help")) {
            printf("usage: %s [--shm PATH] [--duration S] [--reloads N] [--print-every N]\n",
                   argv[0]);
            return 0;
        }
        else { fprintf(stderr, "unknown option: %s\n", a); return 2; }
#undef NEXT
    }
    if (reloads < 1) reloads = 1;

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    int fd = open(shm_path, O_RDWR);
    if (fd < 0) {
        fprintf(stderr, "fr_attacker: cannot open %s: %s\n", shm_path, strerror(errno));
        fprintf(stderr, "  start the victim first; it creates the shared region\n");
        return 1;
    }
    size_t sz = sizeof(struct csca_shm);
    struct csca_shm *shm = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (shm == MAP_FAILED) {
        fprintf(stderr, "fr_attacker: mmap failed: %s\n", strerror(errno));
        return 1;
    }
    if (shm->magic != CSCA_SHM_MAGIC) {
        fprintf(stderr, "fr_attacker: %s is not a CSCA shared region\n", shm_path);
        return 1;
    }

    /* Wait for the victim to publish its table. */
    for (int i = 0; i < 200 && !shm->ready && !g_stop; i++) {
        struct timespec ts = {0, 10 * 1000 * 1000L};
        nanosleep(&ts, NULL);
    }
    if (!shm->ready) {
        fprintf(stderr, "fr_attacker: victim never became ready\n");
        return 1;
    }

    const uint32_t secret = shm->secret;
    printf("fr_attacker: attached, victim pid %u, secret %u\n", shm->victim_pid, secret);
    fflush(stdout);

    volatile uint8_t *tbl = shm->table;

    /* Fixed shuffle of the reload order, seeded so a session can be re-derived. */
    int order[CSCA_TABLE_LINES];
    for (int i = 0; i < CSCA_TABLE_LINES; i++) order[i] = i;
    {
        unsigned s = 12345u;
        for (int i = CSCA_TABLE_LINES - 1; i > 0; i--) {
            s ^= s << 13; s ^= s >> 17; s ^= s << 5;
            int j = (int)(s % (unsigned)(i + 1));
            int t = order[i]; order[i] = order[j]; order[j] = t;
        }
    }

    unsigned long rounds = 0, correct = 0;
    uint64_t sum_best = 0, sum_worst = 0;
    const double t_end = now_s() + duration;

    while (!g_stop && !shm->stop && now_s() < t_end) {
        for (long r = 0; r < reloads; r++) {
            /* 1. evict every line */
            for (int i = 0; i < CSCA_TABLE_LINES; i++)
                _mm_clflush((const void *)&tbl[i * CSCA_STRIDE]);
            barrier();

            /* 2. let the victim run and touch its line */
            if (selftest) {
                /* Diagnostic: touch the target line ourselves. If the timing
                 * primitive works at all, this must be recovered ~100% of the
                 * time. A failure here means the primitive is broken; a success
                 * here alongside a failing real attack means the victim's line is
                 * not visible to this core. */
                (void)*(volatile uint8_t *)&tbl[secret * CSCA_STRIDE];
            } else {
                for (volatile int spin = 0; spin < 2000; spin++) { }
            }

            /* 3. time a reload of every line; the fastest is the victim's.
             *
             * The order MUST be shuffled. Reloading in address order lets the
             * hardware streamer prefetch the lines ahead of the walk, so every
             * line appears cached and the timing carries no information -- the
             * attack silently degrades to a coin flip. A fixed permutation
             * defeats that while staying reproducible. */
            uint64_t best = ~0ULL, worst = 0;
            int guess = -1;
            for (int k = 0; k < CSCA_TABLE_LINES; k++) {
                int i = order[k];
                uint64_t d = timed_read(&tbl[i * CSCA_STRIDE]);
                if (d < best) { best = d; guess = i; }
                if (d > worst) worst = d;
            }
            rounds++;
            if ((uint32_t)guess == secret) correct++;
            sum_best += best;
            sum_worst += worst;
        }
        if (print_every && rounds % (unsigned)print_every == 0)
            printf("fr_attacker: %lu rounds, hit rate %.1f%%\n",
                   rounds, 100.0 * (double)correct / (double)rounds);
    }

    const double acc = rounds ? 100.0 * (double)correct / (double)rounds : 0.0;
    printf("fr_attacker: %lu rounds, best guess matched the secret %lu times (%.1f%%)\n",
           rounds, correct, acc);
    if (rounds) {
        printf("fr_attacker: mean reload latency, fastest line %.1f cycles, "
               "slowest %.1f cycles\n",
               (double)sum_best / (double)rounds, (double)sum_worst / (double)rounds);
    }
    /* A working attack separates the reloaded line from the flushed ones. If these
     * are the same number, the attack did not work and the trace must not be
     * labelled as an attack. */
    if (rounds && acc > 90.0) {
        printf("fr_attacker: ATTACK WORKS (separation is clear)\n");
        munmap(shm, sz); close(fd);
        return 0;
    }
    printf("fr_attacker: ATTACK DID NOT WORK CLEARLY -- do not trust these traces\n");
    munmap(shm, sz); close(fd);
    return 3;
}
