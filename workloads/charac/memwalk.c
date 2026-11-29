/* memwalk - a memory-hierarchy walker used to characterise what each hardware
 * performance counter actually observes on a given machine.
 *
 * The question it answers: the base paper names counters like "cache-references"
 * and "cache-misses" and treats them as last-level-cache events. On a different
 * microarchitecture those generic names map to different hardware events, and the
 * only way to know which cache level they see is to drive known working-set sizes
 * through them and watch where the readings move.
 *
 * Three access patterns, each with a deliberately different cache signature:
 *
 *   chase   Pointer chase over a randomly permuted cycle through the buffer. Each
 *           load depends on the previous one, so accesses are serialised and the
 *           hardware prefetcher cannot hide them. This is the interpretable mode:
 *           one demand miss per step once the working set exceeds a cache level.
 *
 *   seq     Strided sequential walk. The prefetcher will pull lines ahead of the
 *           walk, so this mode is included mainly to show how much prefetching
 *           distorts counter readings. Not used for the headline conclusions.
 *
 *   control A register-only loop touching no memory. Establishes the floor: what
 *           the counters read when no cache activity is being generated at all.
 *
 * The buffer holds one index per cache line, so a working set of N bytes produces
 * N/64 distinct lines. Size the working set to sit inside L1, inside L2, inside
 * L3, and beyond L3 to separate the levels.
 *
 * Build:  make -C workloads/charac
 * Usage:  ./memwalk --kb 256 --mode chase [--passes 1] [--seed 12345]
 *
 * Prints one line of results to stdout and a checksum, so a caller can confirm the
 * walk actually ran rather than being optimised away.
 */

/* clock_gettime and aligned_alloc are POSIX/C11, hidden by -std=c11 alone. */
#define _POSIX_C_SOURCE 200809L

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define CACHE_LINE 64

static double now_seconds(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static void die(const char *msg) {
    fprintf(stderr, "memwalk: %s\n", msg);
    exit(2);
}

/* Build a single random cycle over n lines, then write the successor index into
 * the first 8 bytes of each line. Following that chain from line 0 visits every
 * line exactly once before returning to the start. */
static void build_cycle(unsigned char *buf, size_t n, unsigned int seed) {
    size_t *perm = malloc(n * sizeof(size_t));
    if (!perm) die("out of memory building permutation");

    for (size_t i = 0; i < n; i++) perm[i] = i;

    /* Fisher-Yates with a small xorshift PRNG, so the permutation is
     * reproducible from the seed on any libc. */
    uint64_t s = seed ? seed : 1u;
    for (size_t i = n - 1; i > 0; i--) {
        s ^= s << 13; s ^= s >> 7; s ^= s << 17;
        size_t j = (size_t)(s % (i + 1));
        size_t t = perm[i]; perm[i] = perm[j]; perm[j] = t;
    }

    for (size_t i = 0; i < n; i++) {
        size_t cur = perm[i];
        size_t nxt = perm[(i + 1) % n];
        memcpy(buf + cur * CACHE_LINE, &nxt, sizeof(size_t));
    }
    free(perm);
    /* perm is a cycle, so line 0 already holds the successor of whichever line
     * precedes it in the permutation. Do NOT zero line 0 here: that would point
     * the chain at itself and every traversal would stay resident in L1. */
}

int main(int argc, char **argv) {
    long kb = 256;
    long passes = 1;
    const char *mode = "chase";
    unsigned int seed = 12345;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--kb") && i + 1 < argc) kb = atol(argv[++i]);
        else if (!strcmp(argv[i], "--passes") && i + 1 < argc) passes = atol(argv[++i]);
        else if (!strcmp(argv[i], "--mode") && i + 1 < argc) mode = argv[++i];
        else if (!strcmp(argv[i], "--seed") && i + 1 < argc) seed = (unsigned)atol(argv[++i]);
        else if (!strcmp(argv[i], "--help")) {
            printf("usage: %s --kb N [--mode chase|seq|control] [--passes N] [--seed N]\n", argv[0]);
            return 0;
        } else {
            fprintf(stderr, "memwalk: unknown argument %s\n", argv[i]);
            return 2;
        }
    }
    if (kb <= 0 || passes <= 0) die("--kb and --passes must be positive");

    const size_t bytes = (size_t)kb * 1024;
    const size_t n = bytes / CACHE_LINE; /* one chain node per cache line */
    if (n < 2) die("working set too small");

    unsigned char *buf = aligned_alloc(CACHE_LINE, n * CACHE_LINE);
    if (!buf) die("out of memory allocating working set");

    volatile uint64_t sink = 0;
    double t0 = now_seconds();

    if (!strcmp(mode, "control")) {
        /* No memory traffic: a dependent register chain only. */
        uint64_t a = 1;
        for (long p = 0; p < passes; p++)
            for (size_t i = 0; i < n; i++) { a = a * 6364136223846793005ULL + 1; }
        sink = a;
    } else if (!strcmp(mode, "seq")) {
        for (long p = 0; p < passes; p++)
            for (size_t i = 0; i < n; i++) sink += buf[i * CACHE_LINE];
    } else if (!strcmp(mode, "chase")) {
        build_cycle(buf, n, seed);
        /* One full traversal as warm-up; the timed run follows the same chain. */
        size_t idx = 0;
        for (size_t i = 0; i < n; i++) memcpy(&idx, buf + idx * CACHE_LINE, sizeof(size_t));
        for (long p = 0; p < passes; p++) {
            size_t cur = idx;
            for (size_t i = 0; i < n; i++) {
                size_t nxt;
                memcpy(&nxt, buf + cur * CACHE_LINE, sizeof(size_t));
                cur = nxt;
            }
            idx = cur;
        }
        sink = idx;
    } else {
        die("--mode must be chase, seq or control");
    }

    double t1 = now_seconds();
    double secs = t1 - t0;
    double accesses = (double)n * (double)passes;

    printf("mode=%s kb=%ld lines=%zu accesses=%.0f seconds=%.6f ns_per_access=%.2f checksum=%llu\n",
           mode, kb, n, accesses, secs, accesses > 0 ? (secs * 1e9) / accesses : 0.0,
           (unsigned long long)sink);

    free(buf);
    return 0;
}
