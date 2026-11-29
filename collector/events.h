/* Shared counter-name table.
 *
 * Names are perf's generic ones, mapped to the kernel's own (type, config)
 * identifiers so the KERNEL performs the vendor translation. Nothing here is
 * microarchitecture-specific, which is what lets the same binaries run on Intel
 * and AMD with the counter list supplied by configuration.
 *
 * The mapping is verified against `perf stat` by tests/validate_collector.sh:
 * the instruction-to-branch ratio of a deterministic workload must agree, since
 * a wrong (type, config) pair would silently record a different hardware event
 * under the right name.
 *
 * PERF_TYPE_HW_CACHE config is (cache_id | op << 8 | result << 16).
 */

#ifndef CSCA_EVENTS_H
#define CSCA_EVENTS_H

#include <linux/perf_event.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define MAX_EVENTS 32

struct evdef {
    const char *name;
    uint32_t type;
    uint64_t config;
};

#define HWC(c, op, res) ((uint64_t)(c) | ((uint64_t)(op) << 8) | ((uint64_t)(res) << 16))

static const struct evdef EVENT_TABLE[] = {
    {"cpu-cycles",              PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES},
    {"cycles",                  PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES},
    {"instructions",            PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS},
    {"cache-references",        PERF_TYPE_HARDWARE, PERF_COUNT_HW_CACHE_REFERENCES},
    {"cache-misses",            PERF_TYPE_HARDWARE, PERF_COUNT_HW_CACHE_MISSES},
    {"branches",                PERF_TYPE_HARDWARE, PERF_COUNT_HW_BRANCH_INSTRUCTIONS},
    {"branch-instructions",     PERF_TYPE_HARDWARE, PERF_COUNT_HW_BRANCH_INSTRUCTIONS},
    {"branch-misses",           PERF_TYPE_HARDWARE, PERF_COUNT_HW_BRANCH_MISSES},
    {"bus-cycles",              PERF_TYPE_HARDWARE, PERF_COUNT_HW_BUS_CYCLES},
    {"ref-cycles",              PERF_TYPE_HARDWARE, PERF_COUNT_HW_REF_CPU_CYCLES},

    {"L1-dcache-loads",         PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_L1D, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_ACCESS)},
    {"L1-dcache-load-misses",   PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_L1D, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_MISS)},
    {"L1-dcache-stores",        PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_L1D, PERF_COUNT_HW_CACHE_OP_WRITE, PERF_COUNT_HW_CACHE_RESULT_ACCESS)},
    {"L1-dcache-store-misses",  PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_L1D, PERF_COUNT_HW_CACHE_OP_WRITE, PERF_COUNT_HW_CACHE_RESULT_MISS)},
    {"L1-icache-loads",         PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_L1I, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_ACCESS)},
    {"L1-icache-load-misses",   PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_L1I, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_MISS)},

    /* LLC events: present so the same binary works on hardware that has them.
     * Where the PMU lacks them, opening fails cleanly -- see
     * docs/FEATURE_AVAILABILITY.md. */
    {"LLC-loads",               PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_LL, PERF_COUNT_HW_CACHE_OP_READ,  PERF_COUNT_HW_CACHE_RESULT_ACCESS)},
    {"LLC-load-misses",         PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_LL, PERF_COUNT_HW_CACHE_OP_READ,  PERF_COUNT_HW_CACHE_RESULT_MISS)},
    {"LLC-stores",              PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_LL, PERF_COUNT_HW_CACHE_OP_WRITE, PERF_COUNT_HW_CACHE_RESULT_ACCESS)},
    {"LLC-store-misses",        PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_LL, PERF_COUNT_HW_CACHE_OP_WRITE, PERF_COUNT_HW_CACHE_RESULT_MISS)},
    {"LLC-misses",              PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_LL, PERF_COUNT_HW_CACHE_OP_READ,  PERF_COUNT_HW_CACHE_RESULT_MISS)},

    {"dTLB-loads",              PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_DTLB, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_ACCESS)},
    {"dTLB-load-misses",        PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_DTLB, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_MISS)},
    {"iTLB-loads",              PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_ITLB, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_ACCESS)},
    {"iTLB-load-misses",        PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_ITLB, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_MISS)},

    {"branch-loads",            PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_BPU, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_ACCESS)},
    {"branch-load-misses",      PERF_TYPE_HW_CACHE, HWC(PERF_COUNT_HW_CACHE_BPU, PERF_COUNT_HW_CACHE_OP_READ, PERF_COUNT_HW_CACHE_RESULT_MISS)},
};

static const size_t EVENT_TABLE_N = sizeof(EVENT_TABLE) / sizeof(EVENT_TABLE[0]);

static inline const struct evdef *lookup_event(const char *name) {
    for (size_t i = 0; i < EVENT_TABLE_N; i++)
        if (!strcmp(EVENT_TABLE[i].name, name)) return &EVENT_TABLE[i];
    return NULL;
}

/* Build a perf_event_attr for a named counter, or NULL if the name is unknown. */
static inline const struct evdef *fill_attr(const char *name, struct perf_event_attr *a) {
    const struct evdef *d = lookup_event(name);
    if (!d) return NULL;
    memset(a, 0, sizeof *a);
    a->type = d->type;
    a->config = d->config;
    a->size = sizeof *a;
    a->disabled = 1;
    a->read_format = PERF_FORMAT_GROUP
                   | PERF_FORMAT_TOTAL_TIME_ENABLED
                   | PERF_FORMAT_TOTAL_TIME_RUNNING;
    return d;
}

#endif /* CSCA_EVENTS_H */
