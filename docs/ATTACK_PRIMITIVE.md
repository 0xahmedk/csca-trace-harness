# Getting Flush+Reload to work on Zen 2

Notes from building `workloads/attack/fr_attacker.c`, 2026-10-14.

The attack had to be made to work before any trace could be called an attack trace.
An attack that silently does nothing produces a benign recording wearing attack
labels, which is worse than no dataset, so the attacker measures and reports its
own hit rate and the orchestrator discards sessions where it did not clearly work.

Chance is 1/256 = 0.39 %. Every number below is a measured hit rate.

---

## Building it wrong, three times

| Version | Hit rate | What was wrong |
|---|---|---|
| v1, 64-byte entry spacing, address-order reload | **0.1 %** | Below chance — the signal was being masked, see below |
| v2, shuffled reload order | **0.0 %** | Shuffle alone did not fix it |
| v3, 512-byte entry spacing | **98.5 %** | Works |
| v3, confirmed against the victim on a co-located core | **77–97 %** | Real attack |

## Why it failed, and the two prefetchers responsible

The primitive itself was never broken. Instrumenting a single flush/reload cycle
showed it working correctly:

```
warm line 42                     =  42 cycles
line 42 immediately after flush  = 273 cycles     <- eviction works
line 42 immediately after touch  =  63 cycles     <- reload works
```

The separation is unambiguous. What broke it was that **other entries read just as
fast as the victim's**:

```
reload loop: min = 42 cycles (line 11), the touched line 42 = 63 cycles
```

Two separate prefetchers, two separate fixes:

**1. Adjacent-line prefetch.** With entries 64 bytes apart, reloading entry *k*
pulls entry *k+1* into cache with it. Several entries then read at cache speed and
the minimum stops identifying anything. Fixed by moving entries **512 bytes apart**
— eight cache lines, well beyond the prefetcher's reach.

**2. The streamer.** Reloading in address order lets the hardware streamer fetch
lines ahead of the walk, so a flushed line appears cached by the time it is timed.
Fixed by reloading in a **fixed pseudo-random permutation**, which also keeps a
session re-derivable from its seed.

Both fixes were necessary. Shuffling alone did nothing (v2) because the
adjacent-line effect operates on consecutive entries regardless of the order they
are visited in.

## Timing must be fenced

`rdtscp` is not a serialising instruction. The measured interval must be fenced on
both sides or it reflects the pipeline rather than the memory access:

```c
_mm_lfence(); uint64_t a = rdtscp(); _mm_lfence();
(void)*(volatile uint8_t *)p;
_mm_lfence(); uint64_t b = rdtscp();
```

## The post-flush delay

The victim must get a chance to touch its line after the eviction, so the attacker
waits before reloading. Measured hit rate against the wait:

| wait (loop iterations) | hit rate |
|---|---|
| 2 000 | **98.5 %** |
| 20 000 | 96.2 % |
| 60 000 | 94.4 % |

Longer is worse. A longer wait means more of the probe array is disturbed by
unrelated activity before it is timed, so more entries look fast. 2 000 iterations
(~1 µs) is the best of the three tested and is what ships.

## What this means for the dataset

- The attack is real: **97 % hit rate** in the collected 60-second session, against
  a 0.39 % chance baseline. The victim's cache line is genuinely being observed.
- The hit rate is recorded in every session sidecar, so a reader can see how well
  the attack worked rather than taking the label on trust.
- **These attack parameters are a property of this machine.** Entry spacing,
  flush behaviour, and prefetcher reach differ across microarchitectures, and the
  Intel re-run must re-establish them rather than inherit them. The `--selftest`
  mode exists for exactly that: it verifies the primitive on new hardware in
  seconds, without a victim.
- Mastik was not used, and not because of availability. A self-contained primitive
  keeps the harness buildable anywhere with nothing but a compiler, and it had to
  be tunable to this machine's prefetchers — which a black-box toolkit would not
  have allowed.
