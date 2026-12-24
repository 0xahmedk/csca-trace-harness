#!/usr/bin/env python3
"""Reproduce the classical baseline: Random Forest and XGBoost on counter windows.

    baseline/train_baseline.py --all            # window -> features -> train -> report
    baseline/train_baseline.py --features data/interim/features/<ts>/features.npz

This is the Thesis 1 baseline. It trains the two classifiers the base paper uses
(Ghabbara & Trifa, ICIW 2025: Random Forest + XGBoost, reported 96% accuracy at
11% false-alarm rate) on per-window counter statistics, and reports accuracy and
false-alarm rate next to those published numbers.

Two rules from docs/PROTOCOL.md are enforced here because they decide whether the
numbers mean anything:

  - The split is made by SESSION, never by window (§6). Consecutive windows
    overlap and share cache state, so a window-level split leaks near-duplicate
    windows across train and test and inflates every metric.
  - FAR is the primary metric and is the false-positive rate on benign windows
    (§7), not one minus accuracy.

With too few sessions to split by session, it refuses to report a real number and
falls back to a clearly-labelled plumbing check, so a dry run can never be
mistaken for a result.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# scikit-learn and XGBoost live in the repo's .venv, not the system Python. If
# started with an interpreter that lacks them, restart under .venv right away
# instead of failing after the dataset has been loaded.
_VENV = REPO_ROOT / ".venv"
if (__name__ == "__main__"
        and any(importlib.util.find_spec(m) is None for m in ("sklearn", "xgboost"))
        and (_VENV / "bin" / "python").exists()
        and Path(sys.prefix).resolve() != _VENV.resolve()):
    _py = str(_VENV / "bin" / "python")
    print(f"note: restarting under {_py}", file=sys.stderr, flush=True)
    os.execv(_py, [_py, *sys.argv])

import numpy as np  # noqa: E402

sys.path.insert(0, str(REPO_ROOT / "process"))
import features as featmod  # noqa: E402

# Published reference, for side-by-side reporting only (never used in training).
PAPER = {"name": "Ghabbara & Trifa 2025", "accuracy": 0.96, "far": 0.11}

# Minimum sessions per class to attempt a real session-level split.
MIN_SESSIONS_PER_CLASS = 3


def load_features(args) -> dict:
    if args.features:
        d = np.load(args.features, allow_pickle=True)
        return {k: d[k] for k in d.files}
    paths = sorted(Path(args.windowed_dir).glob("*.npz"))
    return featmod.build_features(paths)


def session_table(sids: np.ndarray, stypes: np.ndarray):
    """One row per session: its id and its type (benign/attack)."""
    seen = {}
    for sid, st in zip(sids, stypes):
        seen.setdefault(str(sid), str(st))
    return seen


def split_sessions(seen: dict, seed: int, frac=(0.70, 0.15, 0.15)):
    """Assign whole sessions to train/val/test, stratified by session type.

    Each type is shuffled independently and sliced by the fractions, so both
    classes appear in every split as far as the counts allow.
    """
    rng = np.random.default_rng(seed)
    train, val, test = set(), set(), set()
    by_type: dict[str, list[str]] = {}
    for sid, st in seen.items():
        by_type.setdefault(st, []).append(sid)
    for st, ids in by_type.items():
        ids = list(ids)
        rng.shuffle(ids)
        n = len(ids)
        n_tr = max(1, round(n * frac[0]))
        n_va = 0 if n - n_tr < 2 else max(1, round(n * frac[1]))
        train.update(ids[:n_tr])
        val.update(ids[n_tr:n_tr + n_va])
        test.update(ids[n_tr + n_va:])
    return train, val, test


def metrics(y_true: np.ndarray, y_pred: np.ndarray, y_score: np.ndarray) -> dict:
    from sklearn.metrics import accuracy_score, precision_score, recall_score, f1_score, roc_auc_score
    tp = int(((y_pred == 1) & (y_true == 1)).sum())
    tn = int(((y_pred == 0) & (y_true == 0)).sum())
    fp = int(((y_pred == 1) & (y_true == 0)).sum())
    fn = int(((y_pred == 0) & (y_true == 1)).sum())
    far = fp / (fp + tn) if (fp + tn) else float("nan")   # false-positive rate on benign
    out = {
        "accuracy": accuracy_score(y_true, y_pred),
        "far": far,
        "detection_rate": recall_score(y_true, y_pred, zero_division=0),  # recall on attack
        "precision": precision_score(y_true, y_pred, zero_division=0),
        "f1": f1_score(y_true, y_pred, zero_division=0),
        "tp": tp, "tn": tn, "fp": fp, "fn": fn,
    }
    try:
        out["auc"] = roc_auc_score(y_true, y_score) if len(set(y_true)) > 1 else float("nan")
    except ValueError:
        out["auc"] = float("nan")
    return out


# Compute options, set from the command line in main().
#   n_jobs       CPU threads for the RF (and XGBoost on CPU); -1 = all cores
#   device       XGBoost device: "cpu" or "cuda" (sklearn's RF is CPU-only)
#   train_stride keep every k-th TRAINING window. Windows overlap by half
#                (window 50, stride 25), so neighbours are near-duplicates and
#                thinning them loses little; test windows are never thinned.
OPTS = {"n_jobs": -1, "device": "cpu", "train_stride": 1}


def fit_models(Xtr, ytr, seed):
    from sklearn.ensemble import RandomForestClassifier
    from xgboost import XGBClassifier
    k = OPTS["train_stride"]
    if k > 1:
        Xtr, ytr = Xtr[::k], ytr[::k]
    models = {}
    rf = RandomForestClassifier(n_estimators=300, n_jobs=OPTS["n_jobs"], random_state=seed,
                                class_weight="balanced")
    rf.fit(Xtr, ytr)
    models["RandomForest"] = rf
    # scale_pos_weight balances the classes the way class_weight does for the RF.
    spw = max(1.0, (ytr == 0).sum() / max(1, (ytr == 1).sum()))
    xgb = XGBClassifier(n_estimators=400, max_depth=6, learning_rate=0.1,
                        subsample=0.9, colsample_bytree=0.9, n_jobs=OPTS["n_jobs"],
                        device=OPTS["device"], tree_method="hist",
                        random_state=seed, eval_metric="logloss",
                        scale_pos_weight=spw)
    xgb.fit(Xtr, ytr)
    models["XGBoost"] = xgb
    return models


def report_block(title, model, X, y):
    pred = model.predict(X)
    score = model.predict_proba(X)[:, 1]
    m = metrics(y, pred, score)
    print(f"  {title:28} acc={m['accuracy']*100:5.1f}%  FAR={m['far']*100:5.1f}%  "
          f"det={m['detection_rate']*100:5.1f}%  F1={m['f1']*100:5.1f}%  AUC={m['auc']:.3f}  "
          f"[tp{m['tp']} fp{m['fp']} tn{m['tn']} fn{m['fn']}]")
    return m


def session_folds(seen: dict, k: int, seed: int) -> list[set]:
    """Assign whole sessions to k folds, stratified by session type (each type
    shuffled and dealt round-robin), so every fold holds both classes."""
    rng = np.random.default_rng(seed)
    folds = [set() for _ in range(k)]
    by_type: dict[str, list[str]] = {}
    for sid, st in seen.items():
        by_type.setdefault(st, []).append(sid)
    for ids in by_type.values():
        ids = list(ids)
        rng.shuffle(ids)
        for i, sid in enumerate(ids):
            folds[i % k].add(sid)
    return folds


def cross_validate(X, y, sids, seen, k, seed) -> int:
    """Session-level k-fold: train on k-1 folds, test on the held-out fold, so
    every session is tested exactly once. Reports each fold, the mean +- std
    across folds, and the pooled confusion matrix over all held-out windows."""
    per_type = {}
    for st in seen.values():
        per_type[st] = per_type.get(st, 0) + 1
    if min(per_type.values()) < k:
        print(f"\nNeed >= {k} sessions per class for {k}-fold CV; have {per_type}")
        return 1
    folds = session_folds(seen, k, seed)
    print(f"\nsession-level {k}-fold cross-validation (seed {seed}); "
          f"each session is tested exactly once")

    fold_metrics: dict[str, list[dict]] = {}
    pooled: dict[str, dict] = {}
    per_session: list[dict] = []
    for f, test in enumerate(folds):
        mte = np.isin(sids, list(test))
        mtr = ~mte
        print(f"\nfold {f+1}/{k}: test {len(test)} sessions, {int(mte.sum()):,} windows "
              f"(benign {int((y[mte]==0).sum()):,}, attack {int((y[mte]==1).sum()):,})")
        models = fit_models(X[mtr], y[mtr], seed)
        # Per-session errors (RF), to see WHICH held-out sessions cause false
        # alarms or misses, rather than only the fold average.
        rf_pred = models["RandomForest"].predict(X[mte])
        s_te, y_te = sids[mte], y[mte]
        for sid in sorted(test):
            ms = s_te == sid
            yb, pb = y_te[ms], rf_pred[ms]
            nb, na = int((yb == 0).sum()), int((yb == 1).sum())
            per_session.append({
                "sid": sid, "fold": f + 1, "type": seen[sid],
                "cond": "FL" if "_FL_" in sid else ("NL" if "_NL_" in sid else "?"),
                "far": ((pb[yb == 0] == 1).sum() / nb) if nb else float("nan"),
                "miss": ((pb[yb == 1] == 0).sum() / na) if na else float("nan"),
            })
        for name, mdl in models.items():
            m = report_block(name, mdl, X[mte], y[mte])
            fold_metrics.setdefault(name, []).append(m)
            p = pooled.setdefault(name, {"tp": 0, "tn": 0, "fp": 0, "fn": 0})
            for c in p:
                p[c] += m[c]

    print("\n" + "-" * 78)
    print("PER-SESSION ERRORS (Random Forest, each session when held out)")
    print("  FAR  = false alarms on that session's benign windows")
    print("  miss = undetected attack windows (attack sessions only)")
    print("-" * 78)
    print(f"  {'session':<42} {'fold':>4} {'cond':>4} {'FAR':>7} {'miss':>7}")
    for r in sorted(per_session, key=lambda r: (r["type"], r["cond"], -np.nan_to_num(r["far"]))):
        miss = f"{r['miss']*100:6.1f}%" if r["miss"] == r["miss"] else "     - "
        print(f"  {r['sid']:<42} {r['fold']:>4} {r['cond']:>4} {r['far']*100:6.1f}% {miss}")
    for cond in ("NL", "FL"):
        b = [r["far"] for r in per_session if r["cond"] == cond and r["type"] == "benign"]
        a = [r["miss"] for r in per_session if r["cond"] == cond and r["type"] == "attack"]
        if b or a:
            print(f"  {cond}: benign-session FAR mean {np.mean(b)*100:.1f}%  "
                  f"attack-session miss mean {np.mean(a)*100:.1f}%")

    print("\n" + "=" * 78)
    print(f"CROSS-VALIDATED RESULT ({k} folds)  vs  {PAPER['name']}: "
          f"acc {PAPER['accuracy']*100:.1f}%  FAR {PAPER['far']*100:.1f}%")
    print("=" * 78)
    for name, ms in fold_metrics.items():
        def ms_(key):
            v = np.array([m[key] for m in ms]) * 100
            return f"{v.mean():5.1f} +- {v.std():4.1f}%  (range {v.min():.1f}-{v.max():.1f})"
        p = pooled[name]
        acc = (p["tp"] + p["tn"]) / sum(p.values())
        far = p["fp"] / max(1, p["fp"] + p["tn"])
        det = p["tp"] / max(1, p["tp"] + p["fn"])
        print(f"\n{name}:")
        print(f"  accuracy  per-fold {ms_('accuracy')}")
        print(f"  FAR       per-fold {ms_('far')}")
        print(f"  detection per-fold {ms_('detection_rate')}")
        print(f"  pooled    acc={acc*100:5.1f}%  FAR={far*100:5.2f}%  det={det*100:5.1f}%  "
              f"[tp{p['tp']} fp{p['fp']} tn{p['tn']} fn{p['fn']}]")
    print("\nnote: FAR is the false-positive rate on benign windows (PROTOCOL §7).")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--features", help="features.npz from process/features.py")
    ap.add_argument("--windowed-dir", default=str(featmod.WINDOWED))
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--seed", type=int, default=12345)
    ap.add_argument("--strict", action="store_true",
                    help="refuse to run at all without enough sessions to split")
    ap.add_argument("--folds", type=int, default=0,
                    help="session-level k-fold CV (every session tested once); "
                         "0 = single 70/15/15 split")
    ap.add_argument("--n-jobs", type=int, default=-1,
                    help="CPU threads (default all); e.g. 8 to run cooler")
    ap.add_argument("--device", default="cpu", choices=["cpu", "cuda"],
                    help="XGBoost on the NVIDIA GPU with cuda (RF stays on CPU)")
    ap.add_argument("--train-stride", type=int, default=1,
                    help="keep every k-th training window (test is never thinned)")
    args = ap.parse_args()
    OPTS.update(n_jobs=args.n_jobs, device=args.device,
                train_stride=max(1, args.train_stride))

    data = load_features(args)
    X, y = data["X"].astype(np.float32), data["y"].astype(int)
    sids, stypes = data["session_ids"].astype(str), data["session_types"].astype(str)
    feat_names = [str(f) for f in data["feature_names"]]

    seen = session_table(sids, stypes)
    per_class = {}
    for st in seen.values():
        per_class[st] = per_class.get(st, 0) + 1

    print("=" * 78)
    print("Classical baseline  —  Random Forest / XGBoost")
    print("=" * 78)
    print(f"windows {len(y):,}   features {X.shape[1]}   "
          f"sessions {len(seen)} ({', '.join(f'{k}:{v}' for k,v in per_class.items())})")
    print(f"class balance: benign {int((y==0).sum()):,}  attack {int((y==1).sum()):,}")

    enough = all(c >= MIN_SESSIONS_PER_CLASS for c in per_class.values()) and len(per_class) >= 2
    if not enough:
        msg = (f"\nNeed >= {MIN_SESSIONS_PER_CLASS} sessions of each type for an honest "
               "session-level split; have " + ", ".join(f"{k}:{v}" for k,v in per_class.items()))
        if args.strict:
            print(msg + "\nRefusing (--strict)."); return 1
        print(msg)
        print(">>> PLUMBING CHECK ONLY — stratified WINDOW split, NOT a valid result <<<")
        from sklearn.model_selection import train_test_split
        Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.3,
                                              random_state=args.seed, stratify=y)
        models = fit_models(Xtr, ytr, args.seed)
        print("\n[dry-run metrics — invalid split, proves the code runs]")
        for name, mdl in models.items():
            report_block(name + " (test)", mdl, Xte, yte)
        return 0

    if args.folds:
        return cross_validate(X, y, sids, seen, args.folds, args.seed)

    train, val, test = split_sessions(seen, args.seed)
    def mask(ss): return np.isin(sids, list(ss))
    mtr, mva, mte = mask(train), mask(val), mask(test)
    print(f"\nsession split (seed {args.seed}):")
    for nm, ss, mk in (("train", train, mtr), ("val", val, mva), ("test", test, mte)):
        print(f"  {nm:5}: {len(ss)} sessions, {int(mk.sum()):,} windows "
              f"(benign {int((y[mk]==0).sum()):,}, attack {int((y[mk]==1).sum()):,})")

    models = fit_models(X[mtr], y[mtr], args.seed)

    print(f"\n{'':30}{'accuracy / FAR vs ' + PAPER['name']}")
    print(f"  {'paper (reference)':28} acc={PAPER['accuracy']*100:5.1f}%  FAR={PAPER['far']*100:5.1f}%")
    results = {}
    for name, mdl in models.items():
        print(f"\n{name}:")
        if mva.any():
            report_block("validation", mdl, X[mva], y[mva])
        results[name] = report_block("test", mdl, X[mte], y[mte])

    print("\nnote: FAR is the false-positive rate on benign windows (PROTOCOL §7).")
    print("Interleaved sessions, when collected, are a separate held-out test set.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
