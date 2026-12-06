/* Prefetch-resistance sweep. Standalone characterisation: no victim, no attack,
 * no shared memory. It allocates its own buffer and asks one question per
 * configuration -- after flushing every probe line and touching exactly ONE,
 * how many lines read back as fast as the touched one?
 *
 * That number is the Flush+Reload floor: if many lines tie, a hardware
 * prefetcher refilled them between the flush and the reload, and argmin cannot
 * isolate the touched line. The goal is a (stride, layout, order) that drives
 * "tied at floor" to ~1 WITHOUT disabling prefetchers in the MSR (impossible
 * here: Secure Boot locks MSR writes).
 *
 * Configurations swept:
 *   stride   : bytes between consecutive probe lines in the contiguous layout
 *   layout   : contig (fixed stride) vs scatter (one line per page, shuffled
 *              page order so there is no constant stride to detect)
 *   order    : address order vs shuffled reload order
 *
 * Build: make -C workloads/charac prefetch_probe
 */

#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <x86intrin.h>

#define LINES 256
#define PAGE  4096

static inline uint64_t rdtscp(void){unsigned l,h;__asm__ __volatile__("rdtscp":"=a"(l),"=d"(h)::"rcx");return((uint64_t)h<<32)|l;}
static inline void barrier(void){__asm__ __volatile__("mfence":::"memory");}
static inline uint64_t tread(volatile uint8_t*p){_mm_lfence();uint64_t a=rdtscp();_mm_lfence();(void)*p;_mm_lfence();uint64_t b=rdtscp();_mm_lfence();return b-a;}

static void shuffle(int *a, int n, unsigned s){
    for(int i=n-1;i>0;i--){ s^=s<<13; s^=s>>17; s^=s<<5; int j=(int)(s%(unsigned)(i+1)); int t=a[i];a[i]=a[j];a[j]=t; }
}

/* One configuration: returns mean tied-at-floor and mean rank of touched line. */
static void run_cfg(const char *name, uint8_t *buf, size_t stride,
                    int scatter, int shuffled, int rounds)
{
    /* offset[i] = byte offset of probe line i in buf */
    static size_t off[LINES];
    if (scatter) {
        /* one line per page, pages visited in a shuffled order so the stride
         * between consecutive probe indices is not constant */
        int pg[LINES]; for (int i=0;i<LINES;i++) pg[i]=i;
        shuffle(pg, LINES, 0xC0FFEEu);
        for (int i=0;i<LINES;i++) off[i] = (size_t)pg[i]*PAGE;
    } else {
        for (int i=0;i<LINES;i++) off[i] = (size_t)i*stride;
    }

    int order[LINES]; for(int i=0;i<LINES;i++) order[i]=i;
    if (shuffled) shuffle(order, LINES, 12345u);

    const int secret = 42;
    long tie_sum=0, rank_sum=0, hit=0;
    static uint64_t lat[LINES];

    for (int r=0;r<rounds;r++){
        for (int i=0;i<LINES;i++) _mm_clflush(&buf[off[i]]);
        barrier();
        (void)*(volatile uint8_t*)&buf[off[secret]];   /* touch one line */
        barrier();

        uint64_t rmin=~0ULL;
        for (int k=0;k<LINES;k++){ int i=order[k]; uint64_t d=tread(&buf[off[i]]); lat[i]=d; if(d<rmin)rmin=d; }

        long tie=0,faster=0;
        for (int i=0;i<LINES;i++){ if(lat[i]<=rmin+2) tie++; if(i!=secret && lat[i]<lat[secret]) faster++; }
        tie_sum+=tie; rank_sum+=faster; if(faster==0) hit++;
    }
    printf("  %-22s tied@floor=%5.1f   touched-rank=%5.1f   argmin-hit=%4.1f%%\n",
           name, (double)tie_sum/rounds, (double)rank_sum/rounds, 100.0*hit/rounds);
}

int main(int argc, char **argv){
    int rounds = (argc>1)?atoi(argv[1]):5000;
    /* Buffer big enough for the largest layout: scatter uses 256 pages. */
    size_t bytes = (size_t)LINES*PAGE;
    uint8_t *buf = mmap(NULL, bytes, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANONYMOUS, -1, 0);
    if (buf==MAP_FAILED){ perror("mmap"); return 1; }
    memset(buf, 1, bytes);   /* fault every page in */

    printf("prefetch_probe: %d rounds, touched line reliably cached; lower tied@floor is better\n", rounds);
    printf("secret line's own latency is the floor; tied@floor=1 means clean separation\n\n");

    printf("contiguous layout, address-order reload:\n");
    run_cfg("stride=512",  buf, 512,  0, 0, rounds);
    run_cfg("stride=1024", buf, 1024, 0, 0, rounds);
    run_cfg("stride=2048", buf, 2048, 0, 0, rounds);
    run_cfg("stride=4096", buf, 4096, 0, 0, rounds);

    printf("\ncontiguous layout, shuffled reload (as fr_attacker does):\n");
    run_cfg("stride=512",  buf, 512,  0, 1, rounds);
    run_cfg("stride=4096", buf, 4096, 0, 1, rounds);

    printf("\nscatter layout (1 line/page, shuffled pages):\n");
    run_cfg("address-order", buf, 0, 1, 0, rounds);
    run_cfg("shuffled",      buf, 0, 1, 1, rounds);

    munmap(buf, bytes);
    return 0;
}
