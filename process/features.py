#!/usr/bin/env python3
"""Turn labelled windows into per-window feature vectors.

    process/features.py --all
    process/features.py --windowed-dir data/interim/windowed --out data/interim/features

Input is the .npz files written by process/window.py, each holding X of shape
(n_windows, window_len, n_counters), a label y per window, and the session id and
counter names. For each window this computes summary statistics per counter —
mean, std, min, max — and concatenates them into one feature vector.

This is the classical-baseline feature representation: a window becomes a fixed
vector of counter statistics, which is what a Random Forest / XGBoost consumes.
The temporal model planned for Thesis 2 will instead consume the raw
(window_len, n_counters) sequence, so the windows themselves are kept upstream and
only summarised here.

The session id is carried through every window, because the split that follows is
made by session, never by window (docs/PROTOCOL.md §6).
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
WINDOWED = REPO_ROOT / "data" / "interim" / "windowed"

# The per-counter summary statistics. Order is fixed so feature columns are stable
# across runs and machines; a model trained on one ordering must not be scored on
# another.
STATS = ("mean", "std", "min", "max")


def _stat_block(x: np.ndarray) -> np.ndarray:
    """(n, win, c) -> (n, c*len(STATS)), stats varying fastest within each counter."""
    parts = [x.mean(axis=1), x.std(axis=1), x.min(axis=1), x.max(axis=1)]  # each (n, c)
    # Interleave so columns read counter0:{mean,std,min,max}, counter1:{...}, ...
    return np.stack(parts, axis=2).reshape(x.shape[0], -1)


def feature_names(events: list[str]) -> list[str]:
    return [f"{e}:{s}" for e in events for s in STATS]


def build_features(paths: list[Path]) -> dict:
    """Load windowed sessions and return the pooled feature table.

    Returns X (n, n_features) float32, y (n,) int8, session_ids (n,) str,
    session_types (n,) str, and the feature-name list. Every session must share
    the same counter set and order, or the feature columns would not line up.
    """
    if not paths:
        raise SystemExit("no windowed .npz files found; run process/window.py first")

    Xs, ys, sids, stypes = [], [], [], []
    events_ref = None
    for p in sorted(paths):
        d = np.load(p, allow_pickle=True)
        events = [str(e) for e in d["events"]]
        if events_ref is None:
            events_ref = events
        elif events != events_ref:
            raise SystemExit(
                f"{p.name} has a different counter set than {paths[0].name}:\n"
                f"  {events}\n  vs {events_ref}\n"
                "Feature columns would not align; re-window a consistent set."
            )
        X = d["X"].astype(np.float32)
        if X.shape[0] == 0:
            continue
        Xs.append(_stat_block(X))
        ys.append(d["y"].astype(np.int8))
        sid = str(d["session_id"])
        n = X.shape[0]
        sids.append(np.full(n, sid, dtype=object))
        stypes.append(np.full(n, str(d["session_type"]), dtype=object))

    if not Xs:
        raise SystemExit("every windowed session was empty after labelling")

    return {
        "X": np.concatenate(Xs, axis=0),
        "y": np.concatenate(ys, axis=0),
        "session_ids": np.concatenate(sids, axis=0),
        "session_types": np.concatenate(stypes, axis=0),
        "feature_names": feature_names(events_ref),
        "events": events_ref,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--windowed-dir", default=str(WINDOWED))
    ap.add_argument("--all", action="store_true",
                    help="use every .npz under --windowed-dir (the default anyway)")
    ap.add_argument("--out", default=str(REPO_ROOT / "data" / "interim" / "features"))
    args = ap.parse_args()

    paths = sorted(Path(args.windowed_dir).glob("*.npz"))
    data = build_features(paths)

    outdir = Path(args.out) / datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    outdir.mkdir(parents=True, exist_ok=True)
    np.savez(outdir / "features.npz",
             X=data["X"], y=data["y"],
             session_ids=data["session_ids"].astype(str),
             session_types=data["session_types"].astype(str),
             feature_names=np.array(data["feature_names"]),
             events=np.array(data["events"]))

    n = data["X"].shape[0]
    sids = set(data["session_ids"])
    print(f"sessions   : {len(sids)}  ({len(paths)} windowed files)")
    print(f"windows    : {n:,}")
    print(f"features   : {data['X'].shape[1]}  ({len(STATS)} stats x {len(data['events'])} counters)")
    pos = int((data['y'] == 1).sum())
    print(f"class split: benign {n - pos:,}  attack {pos:,}")
    print(f"written    : {outdir / 'features.npz'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
