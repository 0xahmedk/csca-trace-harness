/* Prime+Probe attacker for the standard-tools collection path.
 *
 * A thin driver around Mastik's L1 Prime+Probe primitive (mastik/l1.h): it primes
 * the L1 cache and repeatedly probes every set, continuously, for the session
 * duration. That is the attacker footprint a co-located AES victim is monitored
 * under in a VA (victim-under-attack) session; the attack itself is Mastik's, not
 * ours, exactly as the victim's AES is MiBench's.
 *
 * Unlike Mastik's L1-capture demo, which probes a fixed sample count and exits
 * (and waits 3 s first), this probes in batches until --duration elapses or a
 * signal arrives, so the orchestrator gets a clean, continuously-attacking
 * process whose start and stop bound the attack episode.
 *
 * We do not recover the key here. For a detection dataset the attacker only has
 * to generate a real P+P footprint concurrent with the victim; its effect is
 * confirmed from the victim's recorded counters, not from a key guess.
 *
 * Build: make -C workloads standard   (links libmastik from third_party)
 */

#define _GNU_SOURCE
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <mastik/l1.h>
#include <mastik/util.h>

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int s) { (void)s; g_stop = 1; }

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + ts.tv_nsec;
}

int main(int argc, char **argv) {
    double duration = 60.0;
    int batch = 20000;   /* probe records per Mastik call before re-checking time */

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--duration") && i + 1 < argc) duration = atof(argv[++i]);
        else if (!strcmp(argv[i], "--batch") && i + 1 < argc) batch = atoi(argv[++i]);
        else if (!strcmp(argv[i], "-h") || !strcmp(argv[i], "--help")) {
            printf("usage: %s [--duration S] [--batch N]\n", argv[0]);
            return 0;
        } else { fprintf(stderr, "unknown option: %s\n", argv[i]); return 2; }
    }
    if (batch < 1) batch = 1;

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    l1pp_t l1 = l1_prepare(NULL);
    if (l1 == NULL) { fprintf(stderr, "pp_attacker: l1_prepare failed\n"); return 1; }
    int nsets = l1_getmonitoredset(l1, NULL, 0);
    if (nsets <= 0) { fprintf(stderr, "pp_attacker: no monitored sets\n"); return 1; }

    uint16_t *res = calloc((size_t)batch * nsets, sizeof(uint16_t));
    if (!res) { fprintf(stderr, "pp_attacker: out of memory\n"); return 1; }
    /* Touch the result buffer so it is resident before timing begins. */
    for (size_t i = 0; i < (size_t)batch * nsets; i += 4096 / sizeof(uint16_t)) res[i] = 1;

    const uint64_t t_end = now_ns() + (uint64_t)(duration * 1e9);
    unsigned long long rounds = 0;
    while (!g_stop && now_ns() < t_end) {
        l1_repeatedprobe(l1, batch, res, 0);   /* prime + probe every set, batch times */
        rounds++;
    }
    printf("pp_attacker: L1 prime+probe, %llu batches x %d records over %d sets, ~%.1fs\n",
           rounds, batch, nsets, duration);
    return 0;
}
