/* selfsample - the monitored workload, which reads its own counters.
 *
 * Why the victim samples itself rather than being watched from outside: at a
 * 50 us interval an external collector corrupts what it measures. Reading a core
 * from elsewhere sends an IPI into that core on every sample; pinning the
 * collector to the core replaces that with 20,000 preemptions per second plus the
 * collector's own instructions. Measured on this machine, `branch-misses` came out
 * 4x the reference value in the first case and 29x in the second -- and
 * `branch-misses` is one of the six counters being recorded. See
 * docs/MEASUREMENT_PERTURBATION.md.
 *
 * Reading your own process's counter group costs neither. The event is
 * process-scoped and owned by this process, so the kernel reads it locally with no
 * IPI, and there is no second process to preempt anything. Kernel accounting is
 * excluded by default, so the read syscall itself does not land in the numbers.
 *
 * The cost is a scope limit that must be stated wherever results are used: these
 * features describe what a process can observe about itself, not what a hypervisor
 * sees from outside.
 *
 * Workload: repeated access to one line of a shared lookup table, indexed by a
 * byte. That is the access pattern Flush+Reload observes, and putting the table in
 * shared memory is what lets an attacker map and flush it.
 *
 * Build:  make -C workloads/victim
 * Usage:  ./selfsample --out trace.bin --duration 60 \
 *                      --events cache-references,cache-misses,... \
 *                      [--interval-us 50] [--secret 42] [--no-work]
 *
 * Writes trace.bin (fixed-width records) and trace.bin.json (header naming the
 * counters in column order). Record layout is identical to collector/perfcollect.c
 * so one reader serves both; see process/trace_io.py.
 */

#define _GNU_SOURCE

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include "../../collector/events.h"
#include "../common/csca_shm.h"

#define REC_FIXED 24
#define OUTBUF_BYTES (1u << 20)

/* Lookups between clock checks. One lookup is a single cache-line read, so this
 * trades sampling precision against the cost of reading the clock: too small and
 * clock_gettime dominates the measurement, too large and samples land late. */
#define WORK_CHUNK 256

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int s) { (void)s; g_stop = 1; }

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static void die(const char *msg) {
    fprintf(stderr, "selfsample: %s: %s\n", msg, strerror(errno));
    exit(1);
}

int main(int argc, char **argv) {
    const char *events_csv = "cache-references,cache-misses,cpu-cycles,instructions,branches,branch-misses";
    const char *out = NULL;
    const char *shm_path = CSCA_SHM_PATH;
    double duration = 60.0;
    long interval_us = 50;
    unsigned secret = 42;
    int no_work = 0;
    int exclude_kernel = 1;

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
#define NEXT() (i + 1 < argc ? argv[++i] : (fprintf(stderr, "missing value for %s\n", a), exit(2), ""))
        if (!strcmp(a, "--events")) events_csv = NEXT();
        else if (!strcmp(a, "--out")) out = NEXT();
        else if (!strcmp(a, "--duration")) duration = atof(NEXT());
        else if (!strcmp(a, "--interval-us")) interval_us = atol(NEXT());
        else if (!strcmp(a, "--secret")) secret = (unsigned)atoi(NEXT());
        else if (!strcmp(a, "--shm")) shm_path = NEXT();
        else if (!strcmp(a, "--no-work")) no_work = 1;
        else if (!strcmp(a, "--include-kernel")) exclude_kernel = 0;
        else if (!strcmp(a, "-h") || !strcmp(a, "--help")) {
            printf("usage: %s --out FILE [--duration S] [--events LIST]\n"
                   "          [--interval-us N] [--secret N] [--shm PATH]\n"
                   "          [--no-work] [--include-kernel]\n", argv[0]);
            return 0;
        }
        else { fprintf(stderr, "unknown option: %s\n", a); return 2; }
#undef NEXT
    }
    if (!out) { fprintf(stderr, "selfsample: --out is required\n"); return 2; }
    if (interval_us <= 0) { fprintf(stderr, "selfsample: bad --interval-us\n"); return 2; }

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    /* ---------------------------------------------------------- shared table */
    size_t shm_sz = sizeof(struct csca_shm);
    int sfd = open(shm_path, O_RDWR | O_CREAT, 0600);
    if (sfd < 0) die("cannot open shared region");
    if (ftruncate(sfd, (off_t)shm_sz) < 0) die("cannot size shared region");
    struct csca_shm *shm = mmap(NULL, shm_sz, PROT_READ | PROT_WRITE, MAP_SHARED, sfd, 0);
    if (shm == MAP_FAILED) die("cannot map shared region");

    if (shm->magic != CSCA_SHM_MAGIC) {
        memset(shm, 0, shm_sz);
        shm->magic = CSCA_SHM_MAGIC;
    }
    for (int i = 0; i < CSCA_TABLE_LINES; i++)
        shm->table[i * CSCA_STRIDE] = (uint8_t)i;
    shm->secret = secret;
    shm->stop = 0;
    shm->victim_pid = (uint32_t)getpid();
    shm->victim_start_ns = now_ns();
    __sync_synchronize();
    shm->ready = 1;

    /* ------------------------------------------------------------ counters */
    struct perf_event_attr attrs[MAX_EVENTS];
    const char *names[MAX_EVENTS];
    size_t n = 0;
    char buf[1024];
    snprintf(buf, sizeof buf, "%s", events_csv);
    for (char *tok = strtok(buf, ","); tok && n < MAX_EVENTS; tok = strtok(NULL, ",")) {
        while (*tok == ' ') tok++;
        const struct evdef *d = fill_attr(tok, &attrs[n]);
        if (!d) { fprintf(stderr, "selfsample: unknown counter '%s'\n", tok); return 2; }
        attrs[n].exclude_kernel = exclude_kernel;
        attrs[n].exclude_hv = 1;
        names[n] = d->name;
        n++;
    }
    if (n == 0) { fprintf(stderr, "selfsample: no counters\n"); return 2; }

    /* pid 0 = this process, cpu -1 = wherever it runs. A process-scoped event is
     * what makes the read local and the rdpmc index meaningful. */
    int fds[MAX_EVENTS];
    for (size_t i = 0; i < n; i++) {
        fds[i] = (int)syscall(__NR_perf_event_open, &attrs[i], 0, -1,
                              i == 0 ? -1 : fds[0], PERF_FLAG_FD_CLOEXEC);
        if (fds[i] < 0) {
            fprintf(stderr, "selfsample: cannot open '%s': %s\n", names[i], strerror(errno));
            if (errno == EACCES || errno == EPERM)
                fprintf(stderr, "  hint: run scripts/setup_privileged.sh\n");
            else if (errno == ENOENT || errno == EOPNOTSUPP)
                fprintf(stderr, "  hint: this PMU does not implement '%s'\n", names[i]);
            return 1;
        }
    }

    const size_t rb_sz = 8 * (3 + n);
    uint64_t *rb = calloc(1, rb_sz);
    uint64_t prev[MAX_EVENTS];
    memset(prev, 0, sizeof prev);
    if (!rb) die("out of memory");

    if (ioctl(fds[0], PERF_EVENT_IOC_RESET, PERF_IOC_FLAG_GROUP) < 0) die("reset failed");
    if (ioctl(fds[0], PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP) < 0) die("enable failed");

    FILE *fp = fopen(out, "wb");
    if (!fp) die("cannot open output");
    static char outbuf[OUTBUF_BYTES];
    setvbuf(fp, outbuf, _IOFBF, sizeof outbuf);

    const uint64_t interval_ns = (uint64_t)interval_us * 1000ULL;
    const uint64_t duration_ns = (uint64_t)(duration * 1e9);
    const uint64_t t0 = now_ns();
    uint64_t next_sample = t0 + interval_ns;
    unsigned long long samples = 0;
    volatile uint8_t sink = 0;
    int rc = 0;

    printf("selfsample: pid %d, %zu counters, interval %ld us, duration %.1f s\n",
           (int)getpid(), n, interval_us, duration);
    printf("selfsample: workload %s, secret %u, shm %s\n",
           no_work ? "DISABLED (--no-work)" : "table lookup", secret, shm_path);
    fflush(stdout);

    for (;;) {
        if (g_stop || shm->stop) break;

        /* Work, in chunks small enough that samples land close to on time. */
        if (!no_work) {
            volatile uint8_t *tbl = shm->table;
            unsigned idx = secret * CSCA_STRIDE;
            uint8_t acc = sink;
            for (int k = 0; k < WORK_CHUNK; k++) acc = (uint8_t)(acc + tbl[idx]);
            sink = acc;
        } else {
            for (int k = 0; k < WORK_CHUNK; k++) sink = (uint8_t)(sink + 1);
        }

        uint64_t t = now_ns();
        if (t < next_sample) {
            if (t - t0 >= duration_ns) break;
            continue;
        }

        ssize_t got = read(fds[0], rb, rb_sz);
        if (got < 0) {
            if (errno == EINTR) continue;
            fprintf(stderr, "selfsample: read failed: %s\n", strerror(errno));
            rc = 1;
            break;
        }
        uint64_t nr = rb[0];
        if (nr != n) {
            fprintf(stderr, "selfsample: expected %zu counters, got %llu\n",
                    n, (unsigned long long)nr);
            rc = 1;
            break;
        }

        uint64_t rec[3 + MAX_EVENTS];
        rec[0] = t;
        rec[1] = rb[1];
        rec[2] = rb[2];
        for (size_t i = 0; i < n; i++) {
            uint64_t v = rb[3 + i];
            rec[3 + i] = v - prev[i];
            prev[i] = v;
        }
        if (fwrite(rec, 8, 3 + n, fp) != 3 + n) {
            fprintf(stderr, "selfsample: write failed: %s\n", strerror(errno));
            rc = 1;
            break;
        }
        samples++;

        next_sample += interval_ns;
        /* If we fell behind by more than a whole interval -- a scheduler hiccup,
         * or the work chunk overrunning -- resynchronise instead of racing to
         * catch up, which would emit a burst of back-to-back samples. */
        if (t > next_sample) next_sample = t + interval_ns;

        if (t - t0 >= duration_ns) break;
    }

    const uint64_t t_end = now_ns();
    ioctl(fds[0], PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP);
    fflush(fp);
    fclose(fp);
    for (size_t i = 0; i < n; i++) close(fds[i]);

    shm->ready = 0;
    munmap(shm, shm_sz);
    close(sfd);

    const size_t record_size = REC_FIXED + 8 * n;
    char hpath[1200];
    snprintf(hpath, sizeof hpath, "%s.json", out);
    FILE *hf = fopen(hpath, "w");
    if (!hf) { fprintf(stderr, "selfsample: cannot write header\n"); return 1; }
    fprintf(hf,
        "{\n  \"schema_version\": 1,\n"
        "  \"producer\": \"workloads/victim/selfsample.c\",\n"
        "  \"sampling\": \"self\",\n"
        "  \"n_events\": %zu,\n  \"events\": [", n);
    for (size_t i = 0; i < n; i++) fprintf(hf, "%s\"%s\"", i ? ", " : "", names[i]);
    fprintf(hf,
        "],\n  \"interval_us\": %ld,\n  \"record_size\": %zu,\n"
        "  \"record_layout\": \"u64 t_ns, u64 time_enabled_ns, u64 time_running_ns, u64 values[n_events]\",\n"
        "  \"endianness\": \"little\",\n  \"samples\": %llu,\n"
        "  \"attach\": {\"pid\": %d, \"cpu\": -1},\n"
        "  \"exclude_kernel\": %d,\n  \"exclude_hv\": 1,\n"
        "  \"secret\": %u,\n  \"shm_path\": \"%s\",\n"
        "  \"t_start_ns\": %llu,\n  \"t_end_ns\": %llu,\n"
        "  \"clock\": \"CLOCK_MONOTONIC\",\n  \"complete\": %s\n}\n",
        interval_us, record_size, samples, (int)getpid(), exclude_kernel,
        secret, shm_path, (unsigned long long)t0, (unsigned long long)t_end,
        (rc == 0 && !g_stop) ? "true" : "false");
    fclose(hf);

    printf("selfsample: wrote %llu samples (%zu B each) to %s\n", samples, record_size, out);
    printf("selfsample: header %s\n", hpath);
    return rc;
}
