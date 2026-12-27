/* AES victim for the standard-tools collection path.
 *
 * The victim's job is to run real, table-based AES encryptions continuously so
 * that a co-located Prime+Probe / Flush+Reload attacker (Mastik) has something to
 * observe, and so that perfcollect can record the victim's hardware counters. The
 * cryptography is MiBench's own Rijndael (security/rijndael/aes.c) — a T-table
 * implementation, which is what makes AES attackable through the cache; modern
 * AES-NI has no table lookups and would leak nothing. Using MiBench's AES keeps
 * the victim a standard, citable workload rather than a bespoke one.
 *
 * Intensity is tunable. A victim that encrypts in a tight loop touches the tables
 * millions of times a second and is trivially separable from benign; a realistic
 * victim encrypts far less often. --sleep-us and --batch set how many blocks are
 * encrypted between pauses, so the same binary covers the busy and diluted cases.
 *
 * Build: make -C workloads aes_victim   (needs MiBench's rijndael aes.c/aes.h)
 * Stops on its own after --duration seconds, or on SIGINT/SIGTERM.
 */

#define _GNU_SOURCE
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "aes.h"   /* MiBench Rijndael: set_key(), encrypt(), type aes */

#define BLK 16

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int s) { (void)s; g_stop = 1; }

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + ts.tv_nsec;
}

int main(int argc, char **argv) {
    double duration = 60.0;     /* seconds */
    long sleep_us = 0;          /* pause between batches; 0 = tight loop */
    long batch = 4096;          /* encryptions per batch before a pause */

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--duration") && i + 1 < argc) duration = atof(argv[++i]);
        else if (!strcmp(argv[i], "--sleep-us") && i + 1 < argc) sleep_us = atol(argv[++i]);
        else if (!strcmp(argv[i], "--batch") && i + 1 < argc) batch = atol(argv[++i]);
        else if (!strcmp(argv[i], "-h") || !strcmp(argv[i], "--help")) {
            printf("usage: %s [--duration S] [--sleep-us US] [--batch N]\n", argv[0]);
            return 0;
        } else { fprintf(stderr, "unknown option: %s\n", argv[i]); return 2; }
    }
    if (batch < 1) batch = 1;

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    /* Fixed AES-128 key. A real secret would be unknown to the attacker; for a
     * detection dataset the key value is irrelevant — only that the table-based
     * encryption runs and leaves a cache footprint. */
    static const byte key[BLK] = {
        0x2b,0x7e,0x15,0x16,0x28,0xae,0xd2,0xa6,
        0xab,0xf7,0x15,0x88,0x09,0xcf,0x4f,0x3c
    };
    aes ctx[1];
    set_key(key, BLK, enc, ctx);

    byte in[BLK], out[BLK];
    for (int i = 0; i < BLK; i++) in[i] = (byte)(i * 7 + 1);

    const uint64_t t_end = now_ns() + (uint64_t)(duration * 1e9);
    unsigned long long total = 0;
    uint64_t ctr = 0;

    while (!g_stop) {
        for (long b = 0; b < batch; b++) {
            /* Vary the plaintext so table indices change across encryptions,
             * as a real stream of distinct blocks would. */
            memcpy(in, &ctr, sizeof ctr);
            ctr++;
            encrypt(in, out, ctx);
            /* Feed ciphertext back so the compiler cannot elide the work. */
            in[0] ^= out[0];
            total++;
        }
        if (now_ns() >= t_end) break;
        if (sleep_us > 0) usleep((useconds_t)sleep_us);
    }

    /* Keep `out` live past the loop. */
    volatile byte sink = 0;
    for (int i = 0; i < BLK; i++) sink ^= out[i];
    printf("aes_victim: %llu encryptions in %.1fs (sleep_us=%ld batch=%ld) sink=%u\n",
           total, duration, sleep_us, batch, (unsigned)sink);
    return 0;
}
