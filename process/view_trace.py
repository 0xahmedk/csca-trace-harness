#!/usr/bin/env python3
"""Look inside a collected trace.

    process/inspect.py data/raw/<session_id>
    process/inspect.py data/raw/<session_id>/counters.bin --head 20
    process/inspect.py --all --summary
    process/inspect.py data/raw/<session_id> --csv /tmp/trace.csv

The .bin files are fixed-width binary with no column names on purpose: a trace
read with the wrong column order would produce plausible, wrong features, so the
binary is unusable without the .json header beside it. That makes it safe and makes
it opaque. This is the thing that reads it back for you.

Accepts either a session directory or the counters.bin inside it.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trace_io import TraceError, read_trace

REPO_ROOT = Path(__file__).resolve().parent.parent
RAW = REPO_ROOT / "data" / "raw"


def resolve(target: Path) -> tuple[Path, Path | None]:
    """Accept a session directory or a trace file; return (trace, session_json)."""
    if not target.exists():
        raise SystemExit(f"no such session or trace file: {target}")
    if target.is_dir():
        trace = target / "counters.bin"
        side = target / "session.json"
        if not trace.exists():
            raise SystemExit(f"no counters.bin in {target}")
        return trace, (side if side.exists() else None)
    return target, (target.parent / "session.json"
                    if (target.parent / "session.json").exists() else None)


def show_overview(trace: Path, side: Path | None) -> dict | None:
    try:
        tr = read_trace(trace)
    except TraceError as e:
        print(f"  {trace}: {e}")
        return None

    session = json.loads(side.read_text()) if side else None
    h = tr.header

    print(f"\n{'='*76}")
    print(f"{session['session_id'] if session else trace.name}")
    print(f"{'='*76}")
    print(f"  file          {trace}  ({trace.stat().st_size/1e6:.1f} MB)")
    if session:
        print(f"  session type  {session['session_type']}"
              + (f"   attack hit rate {session['attack_hit_rate_pct']}%"
                 if session.get("attack_hit_rate_pct") is not None else ""))
        print(f"  placement     victim cpu {session.get('victim_cpu')}"
              + (f", attacker cpu {session['attacker_cpu']}"
                 if session.get("attacker_cpu") is not None else ""))
        print(f"  status        {session.get('status')}")
    print(f"  producer      {h.get('producer')}"
          + (f"  (sampling: {h['sampling']})" if h.get("sampling") else ""))
    print(f"  clock         {h.get('clock')}   interval {h.get('interval_us')} us   "
          f"kernel excluded: {h.get('exclude_kernel')}")
    print(f"  samples       {tr.n_samples:,}")

    iv = np.asarray(tr.intervals_ns(), dtype=np.float64) / 1000.0  # us
    if iv.size:
        print(f"  interval us   mean {iv.mean():.3f}  median {np.median(iv):.3f}  "
              f"p99 {np.percentile(iv, 99):.3f}  max {iv.max():.2f}")

    en = np.asarray(tr.enabled, dtype=np.float64)
    run = np.asarray(tr.running, dtype=np.float64)
    if en.size and en.sum():
        print(f"  availability  {100*run.sum()/en.sum():.2f}% of the requested counter time")

    if session and session.get("episodes"):
        print(f"  episodes      {len(session['episodes'])}")
        t0 = tr.t_ns[0]
        for e in session["episodes"]:
            # int() on both sides: t_ns is uint64, and an episode start equal to
            # the header t_start sits one sample-interval before the first sample,
            # which would underflow an unsigned subtraction.
            print(f"    #{e['index']}  +{(int(e['start_ns'])-int(t0))/1e9:.2f}s .. "
                  f"+{(int(e['end_ns'])-int(t0))/1e9:.2f}s  {e.get('attack')}"
                  + (f"  hit {e['hit_rate_pct']}%" if e.get("hit_rate_pct") is not None else ""))

    print(f"\n  {'counter':<22} {'total':>16} {'mean':>10} {'median':>9} {'p99':>10} {'max':>12}")
    print(f"  {'-'*22} {'-'*16} {'-'*10} {'-'*9} {'-'*10} {'-'*12}")
    stats = {}
    for ev in tr.events:
        c = np.asarray(tr.column(ev), dtype=np.float64)
        stats[ev] = c
        print(f"  {ev:<22} {int(c.sum()):>16,} {c.mean():>10.2f} "
              f"{np.median(c):>9.0f} {np.percentile(c, 99):>10.0f} {c.max():>12.0f}")
    return {"trace": tr, "session": session, "stats": stats}


def show_head(trace: Path, n: int) -> None:
    tr = read_trace(trace)
    t0 = tr.t_ns[0]
    iv = tr.intervals_ns()
    print(f"\n  first {n} samples (counters are deltas since the previous sample)")
    print(f"  {'#':>6} {'t+ms':>10} {'gap_us':>9}  " +
          "  ".join(f"{e[:14]:>14}" for e in tr.events))
    for i in range(min(n, tr.n_samples)):
        gap = (iv[i-1] / 1000.0) if i else 0.0
        vals = "  ".join(f"{int(tr.values[i][j]):>14,}" for j in range(tr.n_events))
        print(f"  {i:>6} {(tr.t_ns[i]-t0)/1e6:>10.3f} {gap:>9.2f}  {vals}")


def show_windows(trace: Path, window: int, stride: int, n: int = 12) -> None:
    """Summarise as the model will see it: fixed-length windows of raw counts."""
    tr = read_trace(trace)
    cols = np.stack([np.asarray(tr.column(e), dtype=np.float64) for e in tr.events], axis=1)
    starts = range(0, max(1, tr.n_samples - window + 1), stride)
    print(f"\n  windows of {window} samples / stride {stride} — first {n}")
    print(f"  {'start':>8} {'t+ms':>10}  " + "  ".join(f"{e[:12]:>12}" for e in tr.events))
    for k, s in enumerate(starts):
        if k >= n:
            break
        w = cols[s:s+window]
        print(f"  {s:>8} {(tr.t_ns[s]-tr.t_ns[0])/1e6:>10.3f}  " +
              "  ".join(f"{w[:, j].sum():>12,.0f}" for j in range(tr.n_events)))


def write_csv(trace: Path, out: Path, limit: int | None) -> None:
    tr = read_trace(trace)
    t0 = tr.t_ns[0]
    iv = tr.intervals_ns()
    n = tr.n_samples if not limit else min(limit, tr.n_samples)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["sample", "t_ns", "t_ms", "gap_us"] + tr.events)
        for i in range(n):
            gap = float(iv[i-1]) / 1000.0 if i else 0.0
            w.writerow([i, int(tr.t_ns[i]), f"{(tr.t_ns[i]-t0)/1e6:.4f}", f"{gap:.3f}"]
                       + [int(tr.values[i][j]) for j in range(tr.n_events)])
    print(f"wrote {n:,} rows to {out}")
    print("  columns: sample, absolute timestamp, ms since start, gap since previous "
          "sample, then one column per counter (per-sample deltas)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", nargs="?", help="session directory or counters.bin")
    ap.add_argument("--all", action="store_true", help="every session under data/raw")
    ap.add_argument("--summary", action="store_true", help="overview only (default)")
    ap.add_argument("--head", type=int, metavar="N", help="print the first N samples")
    ap.add_argument("--windows", action="store_true", help="show windowed sums")
    ap.add_argument("--window", type=int, default=50)
    ap.add_argument("--stride", type=int, default=25)
    ap.add_argument("--csv", metavar="FILE", help="export samples to CSV")
    ap.add_argument("--limit", type=int, help="row limit for --csv")
    args = ap.parse_args()

    targets: list[Path] = []
    if args.all:
        # data/ is gitignored, so a fresh checkout has no recordings yet.
        if not RAW.is_dir():
            print(f"no recordings yet: {RAW} does not exist")
            print("  collect some with: python3 orchestrator/collect.py "
                  "--benign 1 --attack 1 --duration 60")
            return 1
        targets = sorted(p for p in RAW.iterdir()
                         if p.is_dir() and (p / "counters.bin").exists())
        if not targets:
            print(f"no sessions under {RAW}")
            return 1
    elif args.target:
        targets = [Path(args.target)]
    else:
        ap.print_help()
        return 2

    for t in targets:
        trace, side = resolve(t)
        show_overview(trace, side)
        if args.head:
            show_head(trace, args.head)
        if args.windows:
            show_windows(trace, args.window, args.stride)
        if args.csv:
            out = Path(args.csv)
            if len(targets) > 1:
                out = out.with_name(f"{out.stem}_{trace.parent.name}{out.suffix}")
            write_csv(trace, out, args.limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
