#!/usr/bin/env python3
"""Inspect a collected raw dataset before windowing or training.

    process/dataset_stats.py                 # the standard-tools 60 s matrix
    process/dataset_stats.py --duration any  # every standard-tools session
    process/dataset_stats.py --counter-stats # also read traces for per-class means

Reports, for the sessions it selects: how many, the VNA/VA x NL/FL cell counts,
sample counts and status, and (with --counter-stats) the mean of each counter per
class, so the attack signal can be sanity-checked across the whole matrix rather
than one validation pair. Selection defaults to the standard path (external
perfcollect) at 60 s, so earlier 10 s validation runs and the old self-sampling
pilot are excluded and reported separately.

Reads only; writes nothing. Run with system python3 (needs numpy).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from trace_io import read_trace  # noqa: E402

RAW = REPO_ROOT / "data" / "raw"


def load_sessions() -> list[dict]:
    out = []
    for f in sorted(RAW.glob("*/session.json")):
        try:
            d = json.loads(f.read_text())
            d["_dir"] = f.parent
            out.append(d)
        except (OSError, json.JSONDecodeError):
            pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--collection", default="external_perfcollect_on_victim_pid",
                    help="match session collection field; 'any' for all")
    ap.add_argument("--duration", default="60",
                    help="match duration_s; 'any' for all")
    ap.add_argument("--counter-stats", action="store_true",
                    help="read traces and print per-class counter means (slower)")
    args = ap.parse_args()

    sessions = load_sessions()
    if not sessions:
        print(f"no sessions under {RAW}"); return 1

    def matches(d):
        if args.collection != "any" and d.get("collection") != args.collection:
            return False
        if args.duration != "any" and float(d.get("duration_s", -1)) != float(args.duration):
            return False
        return True

    sel = [d for d in sessions if matches(d)]
    excl = [d for d in sessions if d not in sel]

    print("=" * 78)
    print(f"SELECTED: collection={args.collection}  duration={args.duration}")
    print("=" * 78)
    print(f"sessions selected: {len(sel)}   (excluded: {len(excl)})")

    cells = Counter((d.get("load_condition", "?"), d["session_type"]) for d in sel)
    print("\ncell counts (condition x class):")
    for (cond, typ), n in sorted(cells.items()):
        print(f"  {cond:3} {typ:7}: {n}")

    status = Counter(d.get("status") for d in sel)
    samp = [int(d.get("samples") or 0) for d in sel]
    seeds = [d.get("seed") for d in sel]
    print(f"\nstatus: {dict(status)}")
    if samp:
        print(f"samples/session: min {min(samp):,}  max {max(samp):,}")
    dups = [s for s, c in Counter(seeds).items() if c > 1]
    print(f"unique seeds: {len(set(seeds))}/{len(seeds)}" + (f"  DUPLICATE seeds: {dups}" if dups else ""))

    if excl:
        ex = Counter((d.get("collection", "?"), d.get("duration_s", "?")) for d in excl)
        print("\nexcluded (not in this selection):")
        for (coll, dur), n in sorted(ex.items(), key=lambda x: str(x[0])):
            print(f"  {n:3}  collection={coll}  duration={dur}")

    if args.counter_stats:
        print("\n" + "-" * 78)
        print("per-class counter means (reading traces — this is the attack sanity check)")
        print("-" * 78)
        sums = defaultdict(lambda: defaultdict(float))  # class -> event -> sum(mean)
        counts = Counter()
        events_ref = None
        for d in sel:
            tr = read_trace(d["_dir"] / "counters.bin")
            events_ref = tr.events
            cls = d["session_type"]
            counts[cls] += 1
            for ev in tr.events:
                sums[cls][ev] += float(np.mean(tr.column(ev)))
        if "benign" in counts and "attack" in counts:
            print(f"{'counter':<24}{'benign mean':>14}{'attack mean':>14}{'ratio':>9}")
            print(f"{'-'*24}{'-'*14}{'-'*14}{'-'*9}")
            for ev in events_ref:
                b = sums['benign'][ev] / counts['benign']
                a = sums['attack'][ev] / counts['attack']
                r = (a / b) if b else float('inf')
                print(f"{ev:<24}{b:>14.2f}{a:>14.2f}{r:>8.1f}x")
            print(f"\n(averaged over {counts['benign']} benign and {counts['attack']} attack sessions)")
        else:
            print(f"need both classes; have {dict(counts)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
