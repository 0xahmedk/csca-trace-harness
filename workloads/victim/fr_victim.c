/* Flush+Reload victim for the standard-tools collection path.
 *
 * Identical in spirit to aes_victim, but its AES comes from a shared library
 * (libaes_fr.so, built from Mastik's aes_core.c) whose T-tables are `const` and
 * therefore live in the library's read-only .rodata. Because both this victim and
 * the attacker map the same library file, those table pages are the SAME physical
 * pages — which is what makes cross-process, cross-core Flush+Reload possible: the
 * attacker flushes a table line from the shared cache, and this victim's next
 * encryption misses on it. (MiBench's AES builds its tables at runtime into
 * per-process .bss, which is not shared, so it cannot be a Flush+Reload target.)
 *
 * --sleep-us / --batch throttle intensity exactly as in aes_victim.
 *
 * Build: make -C workloads standard   (links libaes_fr.so)
 */

#define _GNU_SOURCE
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "aes.h"   /* Mastik aes_core API: AES_set_encrypt_key(), AES_encrypt() */

#define BLK 16

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int s) { (void)s; g_stop = 1; }

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + ts.tv_nsec;
}

int main(int argc, char **argv) {
    double duration = 60.0;
    long sleep_us = 0;
    long batch = 4096;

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

    static const unsigned char key[BLK] = {
        0x2b,0x7e,0x15,0x16,0x28,0xae,0xd2,0xa6,
        0xab,0xf7,0x15,0x88,0x09,0xcf,0x4f,0x3c
    };
    AES_KEY ek;
    /* aes_core.c exports the private_ setter; the public AES_set_encrypt_key
     * wrapper lives in a Mastik file we do not compile into the .so. */
    private_AES_set_encrypt_key(key, 128, &ek);

    unsigned char in[BLK], out[BLK];
    for (int i = 0; i < BLK; i++) in[i] = (unsigned char)(i * 7 + 1);

    const uint64_t t_end = now_ns() + (uint64_t)(duration * 1e9);
    unsigned long long total = 0;
    uint64_t ctr = 0;

    while (!g_stop) {
        for (long b = 0; b < batch; b++) {
            memcpy(in, &ctr, sizeof ctr);
            ctr++;
            AES_encrypt(in, out, &ek);
            in[0] ^= out[0];
            total++;
        }
        if (now_ns() >= t_end) break;
        if (sleep_us > 0) usleep((useconds_t)sleep_us);
    }

    volatile unsigned char sink = 0;
    for (int i = 0; i < BLK; i++) sink ^= out[i];
    printf("fr_victim: %llu encryptions in %.1fs (sleep_us=%ld batch=%ld) sink=%u\n",
           total, duration, sleep_us, batch, (unsigned)sink);
    return 0;
}
