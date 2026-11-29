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

/* Distance between entries. Deliberately larger than a cache line: with 64-byte
 * spacing, reloading entry k pulls entry k+1 in by adjacent-line prefetch, so
 * several entries read as fast as the victim's and the timing stops identifying
 * it. Measured: at 64-byte spacing the true entry and an unrelated neighbour both
 * read at 42 cycles, and the attack degenerates to a coin flip. 512 bytes puts
 * eight lines between entries, well outside the prefetcher's reach. */
#define CSCA_STRIDE      512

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
