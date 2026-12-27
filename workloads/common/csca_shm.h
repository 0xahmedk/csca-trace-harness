/* Shared region between the victim and the attacker.
 *
 * Flush+Reload needs memory both processes can address, so the victim's lookup
 * table lives in a shared mapping that the attacker also maps. The header sits in
 * the first cache line; the table starts on the second, so every table entry
 * occupies exactly one cache line and can be flushed or reloaded individually.
 */

#ifndef CSCA_SHM_H
#define CSCA_SHM_H

#include <stdint.h>

#define CSCA_SHM_MAGIC   0x43534341u  /* "CSCA" */
#define CSCA_LINE        64
#define CSCA_TABLE_LINES 256          /* one entry per possible byte value */

/* Distance between entries: one 4 KB page. Entries must clear the hardware
 * prefetchers, and how far that reaches is microarchitecture-specific.
 *
 * On AMD Zen 2, 512 bytes (eight lines) sufficed: at 64-byte spacing an entry
 * and its neighbour both read ~42 cycles and the attack was a coin flip; 512
 * bytes separated them.
 *
 * On Intel Tiger Lake the L2 streamer reaches much further. Measured with
 * workloads/charac/prefetch_probe (flush all, touch one, count lines tied at the
 * reload floor), at a contiguous stride:
 *     512 B -> ~2 lines tied but the touched line is only rank ~2 (prefetched
 *              lines read FASTER than the genuinely-cached one): argmin ~6%
 *    4096 B -> 1 line tied, touched line rank 0: argmin ~100%
 * One entry per page gives the streamer no run of lines to lock onto. Secure
 * Boot locks the prefetch-control MSR (0x1A4) on the target host, so defeating
 * the prefetcher in the layout is the only portable option. A page stride also
 * maps every entry to the same cache set; Flush+Reload flushes and times each
 * line individually, so co-residence is not required and the measured floor is
 * clean. If a future host shows set-conflict noise, prefetch_probe's "scatter"
 * layout (one line per page, shuffled page order) is the drop-in alternative. */
#define CSCA_STRIDE      4096

/* A filesystem path, not an shm_open(3) name: open() needs a real path, and both
 * sides must agree on it. Placing it in /dev/shm keeps it off disk. */
#define CSCA_SHM_PATH    "/dev/shm/csca_victim"

struct csca_shm {
    uint32_t magic;
    volatile uint32_t ready;      /* victim: 1 once the table is populated */
    volatile uint32_t stop;       /* anyone: ask the other side to stop */
    uint32_t secret;              /* the byte the victim is using */
    uint64_t victim_start_ns;     /* CLOCK_MONOTONIC when the victim began */
    uint32_t victim_pid;
    uint32_t reserved;
    uint8_t  _pad[CSCA_LINE - 32];
    /* Must land on a cache-line boundary: the whole point is one entry per line. */
    volatile uint8_t table[CSCA_TABLE_LINES * CSCA_STRIDE] __attribute__((aligned(CSCA_LINE)));
};

_Static_assert(sizeof(struct csca_shm) >= CSCA_LINE + CSCA_TABLE_LINES * CSCA_STRIDE,
               "shared region too small for the table");

#endif /* CSCA_SHM_H */
