#!/usr/bin/env python3
"""Characterise what each hardware performance counter actually observes.

    orchestrator/charac.py [--cpu N] [--target-accesses N]

Drives known working-set sizes through the counters and records where each
reading steps up. A counter that steps at the L1 boundary counts L1 events; one
that steps only past the L3 boundary counts last-level-cache events. This is how
we establish, rather than assume, what a generically named counter means on a
given microarchitecture.

Why this is needed: the base paper's counters are named for Intel events
("LLC-loads", "cache-misses") and its analysis treats them as last-level-cache
observables. On another vendor those names resolve to different hardware events
with different meanings, and the literature reviewed for this thesis contains no
report of what they observe on AMD parts.

Outputs, under data/interim/charac/<timestamp>/:
    counters.csv    one row per (workload, event)
    summary.md      the derived table, for pasting into a findings document

This is a CHARACTERISATION run, not dataset collection: it takes seconds per
point, writes no trace files, and exists to justify the feature set.
"""

from __future__ import annotations

import argparse
import csv
import math
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from csca_common import REPO_ROOT, Logger, find_perf  # noqa: E402

def cache_sizes_kb(cpu: int) -> dict[str, int]:
    """{'L1d', 'L2', 'L3'} sizes in KB for one CPU, from sysfs.

    The L3 figure is the slice this CPU's LLC group can use, which is what a
    working set pinned here competes for.
    """
    out: dict[str, int] = {}
    for idx in sorted(Path(f"/sys/devices/system/cpu/cpu{cpu}/cache").glob("index*")):
        level = (idx / "level").read_text().strip()
        ctype = (idx / "type").read_text().strip()
        size = (idx / "size").read_text().strip()
        kb = int(size.rstrip("KMG")) * {"K": 1, "M": 1024, "G": 1024 * 1024}[size[-1]]
        if level == "1" and ctype == "Data":
            out["L1d"] = kb
        elif level in ("2", "3") and ctype == "Unified":
            out[f"L{level}"] = kb
    missing = {"L1d", "L2", "L3"} - out.keys()
    if missing:
        raise SystemExit(f"cpu{cpu}: no sysfs size for {', '.join(sorted(missing))}")
    return out


def workloads_for(sizes: dict[str, int]) -> list[tuple[str, int, str]]:
    """Working sets placed between this host's cache levels.

    Each sits well inside one level and well clear of the next, so the step
    between two adjacent workloads is unambiguous. Derived rather than fixed
    because the levels differ by vendor: on Zen 2 this gives 16K/256K/1448K/32M
    (the sizes the AMD study used, bar L3), on Tiger Lake 24K/640K/5608K/192M.
    The L3 point is the geometric mean of L2 and L3, the furthest point from
    both boundaries on a log scale; the DRAM point is 8x L3 so a non-inclusive
    L3 plus L2 cannot hold any meaningful part of it.
    """
    l1, l2, l3 = sizes["L1d"], sizes["L2"], sizes["L3"]
    return [
        # name,      kb,                      expected residence
        ("control",  l1 // 2,                 "no memory traffic"),
        ("l1",       l1 // 2,                 f"L1d ({l1}K)"),
        ("l2",       l2 // 2,                 f"L2 ({l2}K)"),
        ("l3",       int(math.sqrt(l2 * l3)), f"L3 ({l3}K)"),
        ("dram",     l3 * 8,                  "beyond L3"),
    ]


# Split across two passes so each fits the smallest PMU this has run on (Zen 2,
# six counters, no fixed ones). Cross-pass comparison is legitimate HERE and only
# here: the workloads are deterministic and repeatable, so repeated executions
# are directly comparable. It would NOT be legitimate for per-sample trace
# features, where the two passes are different executions that cannot be aligned
# sample-by-sample. LLC-* report "no data" where the PMU lacks them (Zen 2); on
# Intel they compete for two offcore-response MSRs, so at most two go together.
GROUPS = {
    "primary": ["cache-references", "cache-misses", "cpu-cycles",
                "instructions", "branches", "branch-misses"],
    "extras": ["L1-dcache-load-misses", "L1-icache-load-misses",
               "iTLB-load-misses", "dTLB-load-misses",
               "LLC-loads", "LLC-misses"],
}

WORKLOAD_BIN = REPO_ROOT / "workloads" / "charac" / "memwalk"


def parse_perf_csv(text: str) -> dict[str, dict]:
    """Parse `perf stat -x,` output into {event: {value, pct}}.

    Columns are: value, unit, event, time_enabled_ns, percent, extra...
    Lines that are not event rows (the workload's own stdout) are skipped, and
    the event field is what identifies a real row.
    """
    known = {e for g in GROUPS.values() for e in g}
    out: dict[str, dict] = {}
    for line in text.splitlines():
        parts = line.split(",")
        if len(parts) < 5:
            continue
        event = parts[2].strip()
        if event not in known:
            continue
        raw = parts[0].strip()
        try:
            value = float(raw)
        except ValueError:
            value = None  # "<not supported>" / "<not counted>"
        try:
            pct = float(parts[4])
        except ValueError:
            pct = None
        out[event] = {"value": value, "pct": pct, "raw": raw}
    return out


def run_point(perf: str, cpu: int, kb: int, group: list[str],
              passes: int, mode: str = "chase") -> tuple[dict, str]:
    cmd = [perf, "stat", "-x,", "-e", ",".join(group), "--",
           "taskset", "-c", str(cpu),
           str(WORKLOAD_BIN), "--kb", str(kb), "--mode", mode, "--passes", str(passes)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    return parse_perf_csv(r.stdout + r.stderr), r.stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cpu", type=int, default=2,
                    help="CPU to pin the workload to (default 2)")
    ap.add_argument("--target-accesses", type=int, default=20_000_000)
    args = ap.parse_args()

    log = Logger("charac", "charac")
    rc = 0
    try:
        perf = find_perf()
        if not perf:
            log.result("FAIL", "no working perf binary")
            return 1

        if not WORKLOAD_BIN.exists():
            log.result("FAIL", f"{WORKLOAD_BIN} not built; run: make -C workloads/charac")
            return 1

        log.h("Setup")
        log.kv("perf", perf)
        log.kv("pinned cpu", args.cpu)
        log.kv("target accesses/point", f"{args.target_accesses:,}")
        log.kv("workload", str(WORKLOAD_BIN))
        sizes = cache_sizes_kb(args.cpu)
        log.kv("caches (KB)", "  ".join(f"{k}={v}" for k, v in sizes.items()))
        workloads = workloads_for(sizes)

        rows: list[dict] = []

        for name, kb, residence in workloads:
            lines = kb * 1024 // 64
            passes = max(1, args.target_accesses // lines)
            mode = "control" if name == "control" else "chase"
            log.h(f"Workload {name}  ({kb} KB, expect {residence})")
            log.kv("lines", f"{lines}   passes {passes}   mode {mode}")

            for gname, group in GROUPS.items():
                counts, stdout = run_point(perf, args.cpu, kb, group, passes, mode)
                # The workload reports its own access count; use it rather than
                # assuming, so a failed run cannot be silently normalised.
                accesses = 0
                for line in stdout.splitlines():
                    if line.startswith("mode="):
                        for tok in line.split():
                            if tok.startswith("accesses="):
                                accesses = int(float(tok.split("=")[1]))
                log.kv(f"[{gname}] accesses", accesses)

                for event in group:
                    info = counts.get(event, {})
                    value = info.get("value")
                    pct = info.get("pct")
                    per_acc = (value / accesses) if (value is not None and accesses) else None
                    rows.append({
                        "workload": name, "kb": kb, "residence": residence,
                        "group": gname, "event": event,
                        "value": value, "pct": pct, "accesses": accesses,
                        "per_access": per_acc,
                    })
                    if value is None:
                        log.kv(f"  {event}", "no data")
                    else:
                        log.kv(f"  {event}", f"{value:,.0f}  ({per_acc:.4f}/access)")

        outdir = REPO_ROOT / "data" / "interim" / "charac" / \
            datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
        outdir.mkdir(parents=True, exist_ok=True)

        with (outdir / "counters.csv").open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

        # ---- derived view: per-access rate of each counter by working set ----
        names = [w[0] for w in workloads]
        by_event: dict[str, dict[str, float | None]] = {}
        for r in rows:
            by_event.setdefault(r["event"], {})[r["workload"]] = r["per_access"]

        md = ["| counter | " + " | ".join(names) + " | step at |",
              "|---|" + "---|" * (len(names) + 1)]
        for event, per in by_event.items():
            vals = [per.get(n) for n in names]
            # Where does the reading first jump materially? That is the cache
            # level the counter can actually see.
            step = "-"
            numeric = [(n, v) for n, v in zip(names, vals) if v is not None and v > 0]
            # Doubling alone is not a step: 0.0003 -> 0.0011 per access doubles
            # and is noise. A real boundary adds a material count per access.
            for (n0, v0), (n1, v1) in zip(numeric, numeric[1:]):
                if v1 > max(v0, 1e-12) * 2.0 and v1 - v0 >= 0.1:
                    step = f"{n0} -> {n1}"
                    break
            cells = ["n/a" if v is None else f"{v:.4f}" for v in vals]
            md.append(f"| `{event}` | " + " | ".join(cells) + f" | {step} |")

        (outdir / "summary.md").write_text("\n".join(md) + "\n")

        log.h("Per-access rates by working set")
        for line in md:
            log.out("  " + line)

        log.h("Written")
        log.kv("counters.csv", outdir / "counters.csv")
        log.kv("summary.md", outdir / "summary.md")
        log.result("PASS", "characterisation complete")

    finally:
        log.footer(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
