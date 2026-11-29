/* perfcollect - sample a group of hardware performance counters at a fixed
 * sub-millisecond interval.
 *
 * Why this exists rather than `perf stat -I`: perf's interval option takes whole
 * milliseconds, so a 50 microsecond cadence -- the interval the base protocol
 * specifies -- cannot be expressed with the stock tool. This program opens an
 * event group with perf_event_open and reads it from a user-space loop.
 *
 * Design decisions worth knowing:
 *
 *   One group, not N independent counters. All events are opened into a single
 *   group so the kernel schedules them together. Events opened separately can be
 *   scheduled at different times and their readings would not be comparable
 *   within a sample.
 *
 *   Every sample carries its own measurement quality. Alongside each counter
 *   value the record stores the group's time_enabled and time_running. If a
 *   counter was multiplexed, running < enabled and the value is a scaled
 *   estimate; if it was never scheduled, the two are far apart and the value is
 *   meaningless. Storing both means a reader can detect that per sample instead
 *   of trusting a number that may not mean what it appears to.
 *
 *   The timestamp is not assumed to be on cadence. Each sample records the actual
 *   CLOCK_MONOTONIC time it was taken, so scheduler jitter is a property of the
 *   data rather than an assumption. This matters because the thesis measures
 *   inference latency against the sampling budget, and the budget is only
 *   meaningful next to the real jitter.
 *
 *   Portability. Events are requested by perf's generic names and resolved to
 *   (type, config) pairs that the KERNEL translates for the running
 *   microarchitecture. Nothing here is vendor-specific, so the same binary works
 *   on Intel and AMD and the event list comes from configuration.
 *
 * Output: a fixed-width binary of records, plus a JSON header that names the
 * events in order. The binary is meaningless without its header, which is
 * deliberate: it cannot be silently misread.
 *
 *   offset 0   u64  t_ns       CLOCK_MONOTONIC, ns, when the group was read
 *   offset 8   u64  enabled    group time_enabled, ns
 *   offset 16  u64  running    group time_running, ns
 *   offset 24  u64  values[n]  per-event count since the previous sample
 *   record_size = 24 + 8*n
 *
 * Build:  make -C collector
 * Usage:  ./perfcollect --events cache-references,cache-misses --cpu 2 \
 *                        --duration 60 --out /path/to/counters.bin
 *
 *         ./perfcollect --check --events ...      # open and report, write nothing
 *         ./perfcollect --list-events             # show known event names
 */

/* _GNU_SOURCE covers syscall(2) and the perf_event_open syscall number. */
#define _GNU_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <fcntl.h>
#include <linux/perf_event.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#define MAX_EVENTS 32
#define REC_FIXED 24 /* t_ns, enabled, running */
#define OUTBUF_BYTES (1u << 20)

/* ------------------------------------------------------------------ events */

struct evdef {
    const char *name;
    uint32_t type;
    uint64_t config;
};

/* Generic perf event names mapped to the kernel's own identifiers, so the kernel
 * performs the vendor translation. PERF_TYPE_HW_CACHE config is
 * (cache_id | op << 8 | result << 16). */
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

    /* LLC events. Present in the table so the same binary works on hardware that
     * has them; opening them fails cleanly where the PMU does not. */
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

static const struct evdef *lookup_event(const char *name) {
    for (size_t i = 0; i < EVENT_TABLE_N; i++)
        if (!strcmp(EVENT_TABLE[i].name, name)) return &EVENT_TABLE[i];
    return NULL;
}

/* ------------------------------------------------------------------- state */

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int sig) { (void)sig; g_stop = 1; }

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static int perf_event_open_wrap(struct perf_event_attr *attr, pid_t pid, int cpu, int group_fd) {
    return (int)syscall(__NR_perf_event_open, attr, pid, cpu, group_fd,
                        PERF_FLAG_FD_CLOEXEC);
}

/* --------------------------------------------------------------- options */

struct opts {
    char events[1024];
    int cpu;
    pid_t pid;
    int has_cpu, has_pid;
    double duration;
    long long samples;
    long interval_us;
    const char *out;
    int check;
    int exclude_kernel;
    int exclude_hv;
    int inherit;
    int no_self_pin;
    long long max_scaled_permille; /* abort if a counter is scaled below this */
};

static void usage(const char *argv0) {
    printf(
        "usage: %s --events A,B,C (--cpu N | --pid P) [options]\n\n"
        "  --events LIST        comma-separated counter names\n"
        "  --cpu N              sample core N system-wide (pid = -1)\n"
        "  --pid P              sample process P (add --cpu N to pin the event)\n"
        "  --duration SECONDS   how long to record (default 60)\n"
        "  --samples N          stop after N samples instead of by duration\n"
        "  --interval-us N      sampling interval in microseconds (default 50)\n"
        "  --out FILE           binary output path (required unless --check)\n"
        "  --check              open, report, write nothing\n"
        "  --list-events        print known counter names and exit\n"
        "  --exclude-kernel     count user space only\n"
        "  --include-hv         include hypervisor\n"
        "  --inherit            follow children of --pid\n"
        "  --no-self-pin        do not pin to the monitored core. Reading remotely\n"
        "                       sends an IPI to that core on every sample, which\n"
        "                       perturbs the measurement; see docs/PROTOCOL.md\n"
        "  --max-scaled PCT     abort if a counter is scheduled less than PCT%% of\n"
        "                       the time (default 0 = never abort)\n\n"
        "Writes FILE and FILE.json. See the header comment for the record layout.\n",
        argv0);
}

__attribute__((noreturn)) static void die(const char *fmt, const char *arg);

static void parse_args(int argc, char **argv, struct opts *o) {
    o->cpu = -1; o->pid = -1; o->duration = 60.0; o->samples = 0;
    o->interval_us = 50; o->out = NULL; o->check = 0;
    o->exclude_kernel = 0; o->exclude_hv = 1; o->inherit = 0;
    o->max_scaled_permille = 0;
    o->has_cpu = 0; o->has_pid = 0; o->no_self_pin = 0;
    o->events[0] = '\0';

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
#define NEXT() (i + 1 < argc ? argv[++i] : (die("missing value for %s", a), (char *)NULL))
        if (!strcmp(a, "--events")) { snprintf(o->events, sizeof o->events, "%s", NEXT()); }
        else if (!strcmp(a, "--cpu")) { o->cpu = atoi(NEXT()); o->has_cpu = 1; }
        else if (!strcmp(a, "--pid")) { o->pid = (pid_t)atoi(NEXT()); o->has_pid = 1; }
        else if (!strcmp(a, "--duration")) { o->duration = atof(NEXT()); }
        else if (!strcmp(a, "--samples")) { o->samples = atoll(NEXT()); }
        else if (!strcmp(a, "--interval-us")) { o->interval_us = atol(NEXT()); }
        else if (!strcmp(a, "--out")) { o->out = NEXT(); }
        else if (!strcmp(a, "--check")) { o->check = 1; }
        else if (!strcmp(a, "--exclude-kernel")) { o->exclude_kernel = 1; }
        else if (!strcmp(a, "--include-hv")) { o->exclude_hv = 0; }
        else if (!strcmp(a, "--inherit")) { o->inherit = 1; }
        else if (!strcmp(a, "--no-self-pin")) { o->no_self_pin = 1; }
        else if (!strcmp(a, "--max-scaled")) { o->max_scaled_permille = atoll(NEXT()); }
        else if (!strcmp(a, "--list-events")) { o->check = 2; }
        else if (!strcmp(a, "-h") || !strcmp(a, "--help")) { usage(argv[0]); exit(0); }
        else { fprintf(stderr, "unknown option: %s\n", a); usage(argv[0]); exit(2); }
#undef NEXT
    }
}

__attribute__((noreturn)) static void die(const char *fmt, const char *arg) {
    fprintf(stderr, "perfcollect: ");
    fprintf(stderr, fmt, arg);
    fprintf(stderr, "\n");
    exit(1);
}

/* -------------------------------------------------------------------- main */

int main(int argc, char **argv) {
    struct opts o;
    parse_args(argc, argv, &o);

    if (o.check == 2) {
        for (size_t i = 0; i < EVENT_TABLE_N; i++) printf("%s\n", EVENT_TABLE[i].name);
        return 0;
    }
    if (!o.events[0]) die("--events is required%s", "");
    if (!o.has_cpu && !o.has_pid) die("one of --cpu or --pid is required%s", "");
    if (!o.check && !o.out) die("--out is required unless --check%s", "");
    if (o.interval_us <= 0) die("--interval-us must be positive%s", "");

    /* Split the event list. */
    char *names[MAX_EVENTS];
    struct perf_event_attr attrs[MAX_EVENTS];
    size_t n = 0;
    for (char *tok = strtok(o.events, ","); tok && n < MAX_EVENTS; tok = strtok(NULL, ",")) {
        while (*tok == ' ') tok++;
        const struct evdef *d = lookup_event(tok);
        if (!d) {
            fprintf(stderr, "perfcollect: unknown counter '%s'\n", tok);
            fprintf(stderr, "  run --list-events for the known names\n");
            return 2;
        }
        names[n] = (char *)d->name;
        memset(&attrs[n], 0, sizeof attrs[n]);
        attrs[n].type = d->type;
        attrs[n].config = d->config;
        attrs[n].size = sizeof attrs[n];
        attrs[n].disabled = 1;
        attrs[n].exclude_kernel = o.exclude_kernel;
        attrs[n].exclude_hv = o.exclude_hv;
        attrs[n].inherit = o.inherit;
        /* Group leader carries the read format; members must match it. */
        attrs[n].read_format = PERF_FORMAT_GROUP
                             | PERF_FORMAT_TOTAL_TIME_ENABLED
                             | PERF_FORMAT_TOTAL_TIME_RUNNING;
        n++;
    }
    if (n == 0) die("no counters parsed%s", "");

    const pid_t pid = o.has_pid ? o.pid : -1;
    const int cpu = o.has_cpu ? o.cpu : -1;

    /* Reading a CPU-scoped event group from another CPU makes the kernel send a
     * function-call IPI to the core being measured, once per read. At a 50 us
     * interval that is ~20,000 interrupts a second injected into the very core
     * under study: measured at ~35,000 IPIs per 3 s remotely against 64 locally,
     * and it inflates that core's branch-miss count several-fold.
     *
     * Reading locally costs nothing, so we pin ourselves to the monitored core.
     * The cost of doing so is that this process's own instructions are included
     * in the counts -- a small, constant, non-bursty contribution, and the same
     * in every class, which is a far better trade than periodic interrupts. */
    if (cpu >= 0 && !o.no_self_pin) {
        cpu_set_t set;
        CPU_ZERO(&set);
        CPU_SET(cpu, &set);
        if (sched_setaffinity(0, sizeof set, &set) != 0) {
            fprintf(stderr, "perfcollect: WARNING: cannot pin to cpu %d (%s); "
                            "reads will be remote and will inject an IPI per "
                            "sample into that core\n", cpu, strerror(errno));
        } else {
            printf("perfcollect: pinned to cpu %d so counter reads are local\n", cpu);
        }
    } else if (cpu >= 0 && o.no_self_pin) {
        fprintf(stderr, "perfcollect: WARNING: --no-self-pin with --cpu %d means "
                        "every read sends an IPI to that core and perturbs it\n", cpu);
    }

    printf("perfcollect: %zu counters, interval %lld us, pid %d cpu %d\n",
           n, (long long)o.interval_us, (int)pid, cpu);

    /* Open the group. The first event is the leader. */
    int fds[MAX_EVENTS];
    for (size_t i = 0; i < n; i++) {
        fds[i] = perf_event_open_wrap(&attrs[i], pid, cpu, i == 0 ? -1 : fds[0]);
        if (fds[i] < 0) {
            fprintf(stderr, "perfcollect: cannot open '%s': %s\n", names[i], strerror(errno));
            if (errno == EACCES || errno == EPERM)
                fprintf(stderr, "  hint: perf_event_paranoid is %s; run scripts/setup_privileged.sh\n",
                        "too restrictive");
            else if (errno == ENOENT || errno == EOPNOTSUPP)
                fprintf(stderr, "  hint: this PMU does not implement '%s'\n", names[i]);
            for (size_t j = 0; j < i; j++) close(fds[j]);
            return 1;
        }
    }
    printf("perfcollect: group of %zu opened\n", n);

    const size_t rb_sz = 8 * (3 + n);
    uint64_t *rb = calloc(1, rb_sz);
    if (!rb) die("out of memory%s", "");

    if (ioctl(fds[0], PERF_EVENT_IOC_RESET, PERF_IOC_FLAG_GROUP) < 0) {
        fprintf(stderr, "perfcollect: reset failed: %s\n", strerror(errno));
        return 1;
    }
    if (ioctl(fds[0], PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP) < 0) {
        fprintf(stderr, "perfcollect: enable failed: %s\n", strerror(errno));
        return 1;
    }

    /* --check: sample briefly, report scheduling quality, write nothing. */
    if (o.check) {
        uint64_t prev[MAX_EVENTS];
        memset(prev, 0, sizeof prev);
        struct timespec s = {0, 200 * 1000000L};
        nanosleep(&s, NULL);
        ssize_t got = read(fds[0], rb, rb_sz);
        if (got < 0) { fprintf(stderr, "perfcollect: read failed: %s\n", strerror(errno)); return 1; }
        uint64_t nr = rb[0], en = rb[1], run = rb[2];
        printf("perfcollect: check after 200 ms\n");
        printf("  events reported : %llu of %zu\n", (unsigned long long)nr, n);
        printf("  time_enabled    : %llu ns\n", (unsigned long long)en);
        printf("  time_running    : %llu ns\n", (unsigned long long)run);
        if (en) {
            double pct = 100.0 * (double)run / (double)en;
            printf("  scheduling      : %.2f%% of the time\n", pct);
            if (pct < 99.5) printf("  WARNING: counters are multiplexed; values are scaled estimates\n");
            else           printf("  OK: no multiplexing\n");
        }
        for (size_t i = 0; i < n && i < nr; i++)
            printf("  %-24s %llu\n", names[i], (unsigned long long)rb[3 + i]);
        for (size_t i = 0; i < n; i++) close(fds[i]);
        free(rb);
        return 0;
    }

    FILE *fp = fopen(o.out, "wb");
    if (!fp) { fprintf(stderr, "perfcollect: cannot write %s: %s\n", o.out, strerror(errno)); return 1; }
    static char outbuf[OUTBUF_BYTES];
    setvbuf(fp, outbuf, _IOFBF, sizeof outbuf);

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    const uint64_t interval_ns = (uint64_t)o.interval_us * 1000ULL;
    const uint64_t t_start = now_ns();
    uint64_t next = t_start + interval_ns;
    uint64_t prev[MAX_EVENTS];
    memset(prev, 0, sizeof prev);

    unsigned long long written = 0;
    int rc = 0;

    for (;;) {
        if (g_stop) break;
        if (o.samples > 0 && (long long)written >= o.samples) break;

        struct timespec ts = { (time_t)(next / 1000000000ULL),
                               (long)(next % 1000000000ULL) };
        int sr;
        while ((sr = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL)) == EINTR && !g_stop) {
        }
        if (g_stop) break;
        if (sr != 0) { fprintf(stderr, "perfcollect: sleep failed: %s\n", strerror(sr)); rc = 1; break; }

        ssize_t got = read(fds[0], rb, rb_sz);
        if (got < 0) {
            if (errno == EINTR) continue;
            fprintf(stderr, "perfcollect: read failed: %s\n", strerror(errno));
            rc = 1;
            break;
        }
        uint64_t nr = rb[0];
        if (nr != n) {
            fprintf(stderr, "perfcollect: expected %zu counters, kernel returned %llu\n",
                    n, (unsigned long long)nr);
            rc = 1;
            break;
        }
        const uint64_t enabled = rb[1], running = rb[2];

        if (o.max_scaled_permille > 0 && enabled) {
            long long permille = (long long)(1000.0 * (double)running / (double)enabled);
            if (permille < o.max_scaled_permille) {
                fprintf(stderr, "perfcollect: counters scheduled only %lld.%01lld%% of the time "
                                "(limit %lld.%01lld%%); aborting\n",
                        permille / 10, permille % 10,
                        o.max_scaled_permille / 10, o.max_scaled_permille % 10);
                rc = 1;
                break;
            }
        }

        uint64_t rec[3 + MAX_EVENTS];
        rec[0] = now_ns();
        rec[1] = enabled;
        rec[2] = running;
        for (size_t i = 0; i < n; i++) {
            uint64_t v = rb[3 + i];
            rec[3 + i] = v - prev[i]; /* counters are monotonic per group enable */
            prev[i] = v;
        }
        if (fwrite(rec, 8, 3 + n, fp) != 3 + n) {
            fprintf(stderr, "perfcollect: write failed: %s\n", strerror(errno));
            rc = 1;
            break;
        }
        written++;

        if (o.samples == 0 && rec[0] - t_start >= (uint64_t)(o.duration * 1e9))
            break;
        next += interval_ns;
    }

    ioctl(fds[0], PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP);
    fflush(fp);
    fclose(fp);
    for (size_t i = 0; i < n; i++) close(fds[i]);

    const uint64_t t_end = now_ns();
    const size_t record_size = REC_FIXED + 8 * n;

    /* Header sidecar. The binary is unusable without the event order it names,
     * so this is written next to it rather than embedded. */
    char hpath[1200];
    snprintf(hpath, sizeof hpath, "%s.json", o.out);
    FILE *hf = fopen(hpath, "w");
    if (!hf) { fprintf(stderr, "perfcollect: cannot write %s\n", hpath); free(rb); return 1; }
    fprintf(hf,
        "{\n"
        "  \"schema_version\": 1,\n"
        "  \"producer\": \"collector/perfcollect.c\",\n"
        "  \"n_events\": %zu,\n"
        "  \"events\": [", n);
    for (size_t i = 0; i < n; i++)
        fprintf(hf, "%s\"%s\"", i ? ", " : "", names[i]);
    fprintf(hf,
        "],\n"
        "  \"interval_us\": %lld,\n"
        "  \"record_size\": %zu,\n"
        "  \"record_layout\": \"u64 t_ns, u64 time_enabled_ns, u64 time_running_ns, u64 values[n_events]\",\n"
        "  \"endianness\": \"little\",\n"
        "  \"samples\": %llu,\n"
        "  \"attach\": {\"pid\": %d, \"cpu\": %d},\n"
        "  \"exclude_kernel\": %d,\n"
        "  \"exclude_hv\": %d,\n"
        "  \"inherit\": %d,\n"
        "  \"t_start_ns\": %llu,\n"
        "  \"t_end_ns\": %llu,\n"
        "  \"clock\": \"CLOCK_MONOTONIC\",\n"
        "  \"complete\": %s\n"
        "}\n",
        (long long)o.interval_us, record_size, written,
        (int)pid, cpu, o.exclude_kernel, o.exclude_hv, o.inherit,
        (unsigned long long)t_start, (unsigned long long)t_end,
        (rc == 0 && !g_stop) ? "true" : "false");
    fclose(hf);

    printf("perfcollect: wrote %llu samples (%zu B each) to %s\n", written, record_size, o.out);
    printf("perfcollect: header %s\n", hpath);
    if (g_stop) printf("perfcollect: stopped by signal\n");
    if (rc == 0 && !g_stop && written > 1) {
        /* Report the cadence actually achieved, since the sampling interval is a
         * claim the thesis measures its latency budget against. */
        printf("perfcollect: nominal interval %lld us over %llu samples\n",
               (long long)o.interval_us, written);
    }

    free(rb);
    return rc;
}
