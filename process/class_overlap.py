#!/usr/bin/env python3
"""How separable are the classes, counter by counter? Run before training.

    process/class_overlap.py data/interim/<windowed dir>

For every counter, each window is reduced to its mean, giving one number per
window. The script prints that number's distribution per class (percentiles),
then the best possible SINGLE-THRESHOLD detector on that counter alone
("alarm if counter > t"), with its accuracy, detection rate and FAR.

Why: if one counter with one threshold already scores ~100%, the task is
trivial and any classifier will look perfect. If the best single threshold
leaves real misses and false alarms, the classifier has work to do, and the
FAR it reaches is meaningful.

Note this is an in-sample diagnostic (the threshold is fitted on the same
windows it is scored on), so it is an upper bound for that counter, not a result.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    files = sorted(Path(sys.argv[1]).glob("*.npz"))
    if not files:
        print(f"no .npz files in {sys.argv[1]}")
        return 1

    Xs, ys = [], []
    events = None
    for f in files:
        d = np.load(f, allow_pickle=False)
        Xs.append(d["X"].mean(axis=1))        # (n_windows, n_events) window means
        ys.append(d["y"])
        events = [str(e) for e in d["events"]]
    X = np.concatenate(Xs)
    y = np.concatenate(ys)
    # Derived rates: misses per 1000 instructions (MPKI) and miss ratio. Raw counts
    # scale with how busy the core is and which program runs; rates normalise that
    # away, and show whether an attack makes *any* program miss abnormally often.
    def col(name):
        return X[:, events.index(name)] if name in events else None
    ins = col("instructions")
    extra = []
    if ins is not None:
        for name in ("L1-dcache-load-misses", "LLC-misses", "cache-misses"):
            c = col(name)
            if c is not None:
                extra.append((f"{name.split('-load')[0]}/kinstr",
                              1000 * c / np.maximum(ins, 1)))
    cm, cr = col("cache-misses"), col("cache-references")
    if cm is not None and cr is not None:
        extra.append(("cache-miss-ratio", cm / np.maximum(cr, 1)))
    if extra:
        X = np.column_stack([X] + [v for _, v in extra])
        events = events + [n for n, _ in extra]

    ben, atk = X[y == 0], X[y == 1]
    print(f"{len(files)} sessions: {len(ben)} benign windows, {len(atk)} attack windows\n")

    pct = [10, 50, 90, 99]
    print("PER-WINDOW MEAN, BY CLASS (percentiles)")
    hdr = "  ".join(f"p{p:<3}" .rjust(9) for p in pct)
    print(f"{'counter':<22} {'class':<7} {hdr}")
    for i, ev in enumerate(events):
        for name, A in (("benign", ben), ("attack", atk)):
            vals = "  ".join(f"{v:9.1f}" for v in np.percentile(A[:, i], pct))
            print(f"{ev if name == 'benign' else '':<22} {name:<7} {vals}")

    print("\nBEST SINGLE THRESHOLD PER COUNTER  (alarm if window mean > t)")
    print(f"{'counter':<22} {'threshold':>10} {'accuracy':>9} {'detect':>8} {'FAR':>7}")
    rows = []
    for i, ev in enumerate(events):
        v = X[:, i]
        cands = np.unique(np.percentile(v, np.linspace(0, 100, 401)))
        best = None
        for t in cands:
            pred = v > t
            # both directions: some counters drop under attack
            for p, sign in ((pred, ">"), (~pred, "<=")):
                acc = (p == (y == 1)).mean()
                if best is None or acc > best[0]:
                    tp = (p & (y == 1)).sum(); fp = (p & (y == 0)).sum()
                    best = (acc, t, sign, tp / max(1, (y == 1).sum()),
                            fp / max(1, (y == 0).sum()))
        rows.append((ev, *best))
    for ev, acc, t, sign, det, far in sorted(rows, key=lambda r: -r[1]):
        print(f"{ev:<22} {sign:>2}{t:>8.1f} {acc*100:>8.1f}% {det*100:>7.1f}% {far*100:>6.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
