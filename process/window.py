#!/usr/bin/env python3
"""Cut sessions into labelled windows.

    process/window.py --all
    process/window.py --session data/raw/<id> [--window 50] [--stride 25]

Implements the labelling rules in docs/PROTOCOL.md:

  attack   the window lies entirely inside an episode, shrunk by the guard band
  benign   the window lies entirely inside a benign interval
  other    discarded, never guessed

Guard bands exist because episode boundaries are genuinely ambiguous: when the
attacker starts the cache is already being disturbed, and when it stops its
footprint lingers. Those windows belong to neither class.

Splits are made by SESSION, never by window. Consecutive windows overlap and share
cache state, so a random window-level split would put near-duplicate windows in
both training and test sets and inflate every metric that follows.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trace_io import read_trace

REPO_ROOT = Path(__file__).resolve().parent.parent
RAW = REPO_ROOT / "data" / "raw"
OUT = REPO_ROOT / "data" / "interim" / "windowed"

ATTACK, BENIGN = 1, 0


def label_windows(t_ns: list[int], session: dict, window: int, stride: int,
                  guard_ns: int, warmup_ns: int) -> tuple[list[int], list[int], dict]:
    """Return (window start indices, labels, counts).

    Only windows whose samples are all inside a single well-defined interval are
    kept. Everything else is dropped rather than assigned to the nearer class.
    """
    n = len(t_ns)
    episodes = [(e["start_ns"], e["end_ns"]) for e in session.get("episodes", [])]
    t0 = t_ns[0]

    starts, labels = [], []
    counts = {"attack": 0, "benign": 0, "guard": 0, "warmup": 0}

    for s in range(0, n - window + 1, stride):
        e = s + window - 1
        ws, we = t_ns[s], t_ns[e]

        if ws - t0 < warmup_ns:
            counts["warmup"] += 1
            continue

        # Inside an episode's guarded core -> attack.
        in_attack = any(ws >= a + guard_ns and we <= b - guard_ns for a, b in episodes)
        if in_attack:
            starts.append(s); labels.append(ATTACK); counts["attack"] += 1
            continue

        # Overlapping an episode or its guard band -> ambiguous, drop.
        if any(we >= a - guard_ns and ws <= b + guard_ns for a, b in episodes):
            counts["guard"] += 1
            continue

        starts.append(s); labels.append(BENIGN); counts["benign"] += 1

    return starts, labels, counts


def is_standard_60s(session_dir: Path) -> bool:
    """True for a standard-tools (external perfcollect) 60 s session — the P+P/F+R
    matrix — excluding the 10 s validation runs and the old self-sampling pilot."""
    sc = session_dir / "session.json"
    if not sc.exists():
        return False
    try:
        d = json.loads(sc.read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return (d.get("collection") == "external_perfcollect_on_victim_pid"
            and float(d.get("duration_s", -1)) == 60.0)


def window_session(session_dir: Path, window: int = 50, stride: int = 25,
                   guard_ms: float = 100.0, warmup_s: float = 2.0,
                   out_dir: Path = OUT, rate: bool = False) -> dict | None:
    trace_path = session_dir / "counters.bin"
    sidecar_path = session_dir / "session.json"
    if not trace_path.exists() or not sidecar_path.exists():
        print(f"  skip {session_dir.name}: missing trace or sidecar")
        return None

    session = json.loads(sidecar_path.read_text())
    tr = read_trace(trace_path)
    if tr.n_samples < window:
        print(f"  skip {session_dir.name}: only {tr.n_samples} samples")
        return None

    starts, labels, counts = label_windows(
        tr.t_ns, session, window, stride,
        int(guard_ms * 1e6), int(warmup_s * 1e9))

    if not starts:
        print(f"  skip {session_dir.name}: no windows survived labelling {counts}")
        return None

    cols = np.array([tr.column(ev) for ev in tr.events], dtype=np.int64).T  # (n, n_events)
    if rate:
        # Each value is a delta since the previous sample, so a late sample holds
        # proportionally more of every count and looks like a burst. Scale each
        # sample to counts per NOMINAL interval. dt is floored at half the nominal
        # so an early sample right after a late one is not blown up.
        nominal_ns = float(tr.header.get("interval_us", 50)) * 1000.0
        t = np.asarray(tr.t_ns, dtype=np.int64)
        dt = np.empty(len(t), dtype=np.float64)
        dt[0] = nominal_ns
        dt[1:] = t[1:] - t[:-1]
        dt = np.maximum(dt, nominal_ns / 2)
        cols = cols.astype(np.float64) * (nominal_ns / dt)[:, None]
    idx = np.array(starts)[:, None] + np.arange(window)[None, :]
    X = cols[idx].astype(np.float32)          # (n_windows, window, n_events)
    y = np.array(labels, dtype=np.int8)

    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{session_dir.name}.npz"
    np.savez_compressed(
        out_path, X=X, y=y,
        events=np.array(tr.events), window=window, stride=stride,
        session_id=session_dir.name,
        session_type=session["session_type"],
        guard_ms=guard_ms, warmup_s=warmup_s, rate=rate,
    )

    return {
        "session_id": session_dir.name, "type": session["session_type"],
        "path": out_path, "X": X, "y": y, "events": tr.events,
        "counts": counts, "hit_rate": session.get("attack_hit_rate_pct"),
        "availability": tr.availability(), "intervals_ns": tr.intervals_ns(),
    }


def summarise(results: list[dict]) -> None:
    print()
    print("=" * 78)
    print("WINDOWED DATASET")
    print("=" * 78)
    for r in results:
        c = r["counts"]
        print(f"\n{r['session_id']}  ({r['type']})")
        print(f"  windows: attack {c['attack']}, benign {c['benign']}, "
              f"dropped guard {c['guard']}, dropped warm-up {c['warmup']}")
        iv = r["intervals_ns"]
        print(f"  sampling: mean {np.mean(iv)/1000:.2f} us, "
              f"p99 {np.percentile(iv, 99)/1000:.2f} us")
        worst = min(r["availability"].values())
        print(f"  counter availability (worst): {worst*100:.1f}%")
        if r["hit_rate"] is not None:
            print(f"  attack hit rate: {r['hit_rate']}%")

    # Does the data actually separate the classes? If not, nothing downstream
    # matters, so this is worth seeing before any model is trained.
    print()
    print("-" * 78)
    print("CLASS SEPARATION (mean counter value per window)")
    print("-" * 78)
    by_type = {"benign": [], "attack": []}
    for r in results:
        if r["type"] in by_type and len(r["y"]):
            by_type[r["type"]].append(r)

    if len(by_type["benign"]) and len(by_type["attack"]):
        events = by_type["benign"][0]["events"]
        ben = np.concatenate([r["X"] for r in by_type["benign"]]) \
            if by_type["benign"] else None
        atk = np.concatenate([r["X"] for r in by_type["attack"]]) \
            if by_type["attack"] else None
        print(f"{'counter':<22} {'benign mean':>16} {'attack mean':>16} {'ratio':>9}")
        print(f"{'-'*22} {'-'*16} {'-'*16} {'-'*9}")
        for i, ev in enumerate(events):
            mb = float(ben[:, :, i].mean())
            ma = float(atk[:, :, i].mean())
            ratio = (ma / mb) if mb else float("inf")
            print(f"{ev:<22} {mb:>16,.1f} {ma:>16,.1f} {ratio:>9.2f}x")
    else:
        print("  need at least one benign and one attack session to compare")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", action="append", default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--standard", action="store_true",
                    help="only standard-tools 60 s sessions (the matrix)")
    ap.add_argument("--name-contains", default=None,
                    help="only sessions whose id contains this (e.g. _fr_ or _pp_)")
    ap.add_argument("--co-tenant", default=None, choices=["none", "mibench"],
                    help="only sessions with this co_tenant setting (absent = none)")
    ap.add_argument("--sibling-tenant", default=None, choices=["none", "mibench"],
                    help="only sessions with this sibling_tenant setting (absent = none)")
    ap.add_argument("--out", default=str(OUT), help="output dir for .npz")
    ap.add_argument("--rate", action="store_true",
                    help="scale each sample to counts per nominal interval, so late "
                         "samples (sampling jitter) don't look like activity bursts")
    ap.add_argument("--window", type=int, default=50)
    ap.add_argument("--stride", type=int, default=25)
    ap.add_argument("--guard-ms", type=float, default=100.0)
    ap.add_argument("--warmup-s", type=float, default=2.0)
    args = ap.parse_args()

    dirs = [Path(s) for s in args.session]
    if args.all or not dirs:
        # data/ is gitignored, so a fresh checkout has no recordings yet.
        if not RAW.is_dir():
            print(f"no recordings yet: {RAW} does not exist")
            return 1
        dirs = sorted(p for p in RAW.iterdir()
                      if p.is_dir() and (p / "counters.bin").exists())
        if args.standard:
            dirs = [d for d in dirs if is_standard_60s(d)]
    if args.name_contains:
        dirs = [d for d in dirs if args.name_contains in d.name]
    def field_of(d: Path, key: str) -> str:
        try:
            return json.loads((d / "session.json").read_text()).get(key) or "none"
        except (OSError, json.JSONDecodeError):
            return "none"
    if args.co_tenant:
        dirs = [d for d in dirs if field_of(d, "co_tenant") == args.co_tenant]
    if args.sibling_tenant:
        dirs = [d for d in dirs if field_of(d, "sibling_tenant") == args.sibling_tenant]
    if not dirs:
        print("no sessions found under data/raw/")
        return 1

    results = []
    for d in dirs:
        r = window_session(d, args.window, args.stride, args.guard_ms, args.warmup_s,
                           out_dir=Path(args.out), rate=args.rate)
        if r:
            results.append(r)

    if not results:
        print("nothing windowed")
        return 1

    summarise(results)
    print(f"\nwrote {len(results)} file(s) to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
