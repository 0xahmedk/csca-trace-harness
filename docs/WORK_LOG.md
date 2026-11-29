# Work log — 14 October 2026

A plain-language record of one session's work: what we set out to do, what we found,
what we decided, and where it leaves the thesis. Written to be read by someone who
was not in the room.

Everything marked *measured* was observed on the machine. Nothing here is estimated
unless it says so.

---

## The starting point

Thesis 1 commits to reproducing a published cache side-channel detector
(Ghabbara & Trifa, ICIW 2025) and improving on it. That paper's method needs two
things from the hardware:

- **14 hardware performance counters**, collected through `perf` at a
  **50 microsecond** sampling interval. A performance counter is a small register
  inside the CPU that silently counts low-level events — cache misses, instructions
  executed, and so on.
- **Cache side-channel attacks** to generate the "under attack" data, and normal
  programs to generate the "benign" data.

The published work was done on an **Intel Core i5-1135G7**. Our machine is an
**AMD Ryzen 5 5500U**. That difference turned out to be the whole story.

---

## 1. The machine is not the machine the paper used

*Measured.*

- AMD Ryzen 5 5500U ("Zen 2"), 6 cores, Ubuntu 24.04.
- **The last-level cache is split in two**: two groups of 4 MB each, shared by three
  cores apiece (cores 0–5 and cores 6–11). Intel's part has one shared 8 MB cache.
  **Consequence:** an attacker and a victim must be placed on the same side of the
  split, or they contend for different caches and the attack cannot work at all.

## 2. The measurement tool was broken and pretending not to be

*Measured.*

`perf` appeared to be installed. It was not usable: Ubuntu's `perf` is a wrapper
that refuses to run when the tools package and the running kernel are different
versions (ours were 6.8.0-147 and 6.8.0-85). It also **exits successfully even when
a counter does not exist**, which fooled an early version of our own check.

Two lessons we now enforce in code: never trust that a tool exists, run it; and
never trust an exit code where the tool reports failures in its output.

## 3. Only 6 of the 14 counters can be used

*Measured.*

This became the central technical finding.

| What | How many | Why |
|---|---|---|
| Run normally | **6** | The chip has exactly six counter registers |
| Exist but get zero time | 5 | Same limit — requesting more does not give partial data, it gives **none** |
| Do not exist at all | **3** | `LLC-misses`, `LLC-loads`, `LLC-store-misses` — AMD has no last-level-cache counters |

The six that work are, by coincidence, **the six highest-ranked counters in the
published paper's own feature ranking**. Their authors selected 14 candidates and
had to cut down to 4 to fit Intel's registers. Our chip holds six, and their top
six fit exactly.

Two of the "missing" five are worth noting: one is the same counter as another
listed under a different name, so the paper's list of 14 describes fewer than 14
distinct things.

## 4. The two most important counters do not measure what the paper assumes

*Measured — this is the most significant result.*

The published method's two highest-ranked features are `cache-references` and
`cache-misses`, treated as last-level-cache events. We tested this by running
deliberately-sized workloads (each fitting neatly inside one cache level) and
watching where each counter's reading jumps:

| Counter | Where it jumps | What it really measures here |
|---|---|---|
| `cache-references` | at the **L1** boundary (32 KB) | L1 misses — **not** last-level cache |
| `cache-misses` | at the **L2** boundary (512 KB) | L2 misses — **not** last-level cache |
| *(nothing)* | at the L3 boundary | **last-level-cache misses are not observable at all** |

The experiment carried its own controls, which behaved correctly: instruction and
branch counts stayed flat across all workload sizes (they should not care about
caches), and CPU cycle counts matched the independently measured memory latency.
So the attribution is not a guess.

**The finding is not that the published paper is wrong.** On Intel those names do
resolve to last-level-cache events. The finding is that **the names are not
portable** — the same names mean different things on different hardware, and a
reproduction that copies the feature list without checking would silently measure
the wrong thing.

## 5. The measuring instrument was corrupting the measurement

*Measured.*

While checking the collector against `perf stat`, we found the counts disagreed.
Investigating produced a second significant result.

Reading another core's counters **interrupts that core** — once per reading,
thousands of times a second. Moving the collector onto the core it measures removes
the interrupts but replaces them with 20,000 preemptions per second plus the
collector's own activity.

Effect on `branch-misses`, one of the six counters:

| How we collected | `branch-misses` vs truth |
|---|---|
| Outside the core, reading in | **4× too high** |
| On the core being measured | **29× too high** |

So an external collector at this sampling rate spends its time measuring itself.
The fix is that **the monitored program reads its own counters**, which costs
neither interrupts nor preemptions. We implemented this and it works (sampling
accuracy confirmed: 50.06 µs mean interval, jitter recorded per sample).

This is the same failure mode a 2022 paper (Cook et al.) warns about: a machine
learning model latching onto interrupt timing instead of cache behaviour. We would
have been injecting that pattern deliberately, once every 50 µs — a perfect,
perfectly useless signal for a model to find.

**One caveat this creates**, which must be stated wherever results are reported: our
counters now describe **what a program can see about itself**, not what a cloud
provider would see watching a tenant from outside.

## 6. Getting the attack to actually work

*Measured.*

Flush+Reload is the attack v1 uses. Our first implementation achieved a **0.1 %**
success rate — below the 0.4 % you would get by guessing. Debugging found two
hardware prefetchers (circuits that fetch memory ahead of time) hiding the signal:

1. Reading one memory location pulled its **neighbour** in, so unrelated locations
   looked just as fast as the victim's. Fixed by spacing the probed locations far
   apart.
2. Reading locations in order let the prefetcher fetch **ahead of the read**.
   Fixed by reading them in a scrambled order.

Both fixes were needed. The result is a verified attack: **97 % success** against a
0.4 % baseline. The attack reports its own success rate in every recording, and
recordings where it failed are **discarded automatically** — a benign recording
wearing an attack label is worse than no recording.

## 7. Two bugs that would have quietly ruined the dataset

*Both caught and fixed.*

- The session recorder wrote attack timestamps in **seconds** where everything else
  used **nanoseconds**, so no timestamps overlapped and an entire attack recording
  was labelled as benign. A guard now checks the overlap and refuses the session.
- The trace reader needed its companion header file; without it the binary is
  unreadable. That is deliberate — a trace read with the wrong column order would
  produce plausible, wrong results, the most dangerous kind of error.

## 8. What we have now

*Measured.*

Two 60-second recordings, **86 MB each**, one benign and one under attack, from a
controlled setup with a verified attack. Sampling is accurate and all counters ran
without interference. Windowing works: ~46,000 windows per class.

**But the two classes look nearly identical**, on average:

| Counter | Benign | Under attack | Ratio |
|---|---|---|---|
| cache-references | 31.3 | 28.7 | 0.92× |
| cache-misses | 4.7 | 3.9 | 0.83× |
| cpu-cycles | 193,594 | 192,931 | 1.00× |
| instructions | 353,180 | 356,069 | 1.01× |
| branches | 86,272 | 86,978 | 1.01× |
| branch-misses | 313 | 316 | 1.01× |

A verified, working attack leaves almost no trace in the six counters we can read.

---

## What this means

**For the missing last-level-cache counters.** It depends on the attack:

- **Flush+Reload is still observable in principle.** It evicts from *every* cache
  level including L1, and L1 misses are exactly what `cache-references` measures. So
  losing the last-level-cache counters does not by itself lose this attack.
- **Prime+Probe is not.** Cross-machine Prime+Probe works *only* by contending for
  the last-level cache; the victim's L1 and L2 look normal by design. On this
  machine, that attack is undetectable in principle.

That is a real hole. The published work's contribution is a *single* detector for
four attack types; on AMD only part of that is achievable.

**For the flat class separation.** We should not conclude the hardware is at fault
yet, because our current evidence is thin — one short run per class, compared by
average. There is a likely explanation that is our own design mistake: our victim
hammers its memory location **~3 million times a second**, while the attacker only
interferes **~22,000 times a second**. So roughly **1 in 20,000 victim accesses** is
affected. A realistic victim (an encryption routine) touches its data far less
often. **Our victim may simply be too busy to notice it is being attacked.**

We have not yet tested whether a different ratio reveals the signal.

**For the thesis.** The research question is whether a better *representation* of
counter data lowers the false alarm rate. A weak, hard-to-detect signal is not the
failure case for that question — it is precisely the hard case the work exists for.
A representation that helps when the signal is obvious proves little. What would
break the work is *no* signal at all, which is not yet established.

---

## Decisions made

| Decision | Reason |
|---|---|
| Prioritise **portability over literal reproduction** | The same scripts must run on the Intel machine later |
| **Flush+Reload only** for v1; Prime+Probe config-ready but not built | Prime+Probe is Intel-tuned and needs the missing counters |
| **The victim samples itself** rather than an external collector | Measured: external collection corrupts the data (4×–29×) |
| Attack failures **discard the session** | A mislabelled recording is worse than a missing one |
| **Never run collection unattended** | Collection takes minutes and occupies the machine; it is launched by hand |
| Defer isolation/ablation experiments to a later version | Not needed to establish the main result |
| Write our own attack rather than use the published toolkit | Not yet settled — see below |

---

## Open items

1. **The attack toolkit.** The thesis document states the attacks use **Mastik**, the
   published toolkit. We wrote our own because it had to be tuned to this machine's
   prefetchers and because the environment had no internet access. Either add Mastik
   as a comparison and show the two agree, or record the deviation. **Preferred: add
   it and compare** — that turns a weakness into a validation result.
2. **The dilution sweep.** Test whether varying the victim's access rate relative to
   the attacker's reveals the signal. This decides whether the current dataset is
   usable or whether the hardware argument stands.
3. **Per-window separability.** The comparison above uses averages. A bursty attack
   may separate in *variance* even where averages match — and that is exactly the
   structure a temporal model would exploit. Not yet computed.
4. **Last-level-cache counters.** Not available on this machine. The substantive
   dataset requires the Intel machine. Recorded as a deviation, not worked around.
