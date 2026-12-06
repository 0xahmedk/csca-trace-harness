#!/usr/bin/env python3
"""Resolve the portable feature spec against a host profile.

    orchestrator/resolve.py [--profile profiles/<host>.yaml]

Reads features/desired.yaml (machine-independent) and a host profile produced by
probe.py (machine-specific), then decides for every feature which concrete counter
name it resolves to on this machine -- or records that it cannot be resolved here.

Writes profiles/<host>.resolved.yaml, which is what the collector consumes. That
file is the complete answer to "what will be recorded, and why that and not
something else", so it is written next to the profile rather than printed and lost.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from csca_common import REPO_ROOT, Logger  # noqa: E402

RESOLVED = "resolved"
NOT_ON_PMU = "not_on_pmu"
NO_CANDIDATE = "no_candidate"
STARVED = "starved"


def load_profile(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(
            f"no profile at {path}\nRun orchestrator/probe.py first."
        )
    return yaml.safe_load(path.read_text())


def resolve_feature(feature: dict, profile: dict) -> dict:
    """Pick the first candidate that this host's PMU actually has."""
    availability = profile["perf"]["event_availability"]
    full_time = set(profile["perf"]["pmu_capacity"]["events_with_full_counter_time"])

    for cand in feature.get("candidates", []):
        event = cand["event"]
        if availability.get(event) == "supported":
            status = RESOLVED if event in full_time else STARVED
            return {
                "id": feature["id"],
                "rank": feature["rank"],
                "base_paper_name": feature["base_paper_name"],
                "event": event,
                "via_vendor": cand.get("vendor", "any"),
                "status": status,
                "counter_time": "exact" if event in full_time else "does not fit alongside higher ranks",
                "level": feature.get("level"),
                "level_verified": feature.get("level_verified", False),
                "notes": feature.get("notes", "").strip(),
            }

    # Nothing resolved. Distinguish "the PMU lacks the counter" from "we never
    # proposed a counter for this machine", because they call for different work.
    named = [c["event"] for c in feature.get("candidates", [])]
    status = NOT_ON_PMU if named else NO_CANDIDATE
    return {
        "id": feature["id"],
        "rank": feature["rank"],
        "base_paper_name": feature["base_paper_name"],
        "event": None,
        "via_vendor": None,
        "status": status,
        "counter_time": None,
        "level": feature.get("level"),
        "level_verified": feature.get("level_verified", False),
        "candidates_tried": named,
        "notes": feature.get("notes", "").strip(),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default=None)
    ap.add_argument("--features", default=str(REPO_ROOT / "features" / "desired.yaml"))
    args = ap.parse_args()

    log = Logger("resolve", "phase1")
    rc = 0

    try:
        spec = yaml.safe_load(Path(args.features).read_text())
        feats = spec["features"]

        if args.profile:
            prof_path = Path(args.profile)
        else:
            found = sorted((REPO_ROOT / "profiles").glob("*.yaml"))
            found = [p for p in found if not p.name.endswith(".resolved.yaml")]
            if not found:
                raise SystemExit("no profile found; run orchestrator/probe.py first")
            prof_path = found[-1]

        profile = load_profile(prof_path)
        log.h("Inputs")
        log.kv("feature spec", args.features)
        log.kv("host profile", prof_path)
        log.kv("host", profile["hostname"])
        cap = profile["perf"]["pmu_capacity"]
        log.kv("simultaneous exact counters", cap["simultaneous_exact"])

        # A profile with no usable counters is what probe.py produces when it runs
        # without permission to read the PMU. Resolving it would silently yield an
        # empty feature set and report success, which looks identical to "this
        # machine supports nothing" -- a very different and much worse conclusion.
        if not cap.get("simultaneous_exact"):
            log.result("FAIL",
                       "host profile records no usable counters. probe.py could not "
                       "read the PMU, most likely because counter access is blocked.")
            log.kv("perf_event_paranoid",
                   profile.get("sysctl", {}).get("perf_event_paranoid"))
            log.kv("next step",
                   "run scripts/verify_env.sh, fix what it reports, then re-run "
                   "orchestrator/probe.py before resolving")
            rc = 1
            return rc

        results = [resolve_feature(f, profile) for f in feats]

        log.h("Resolution (feature spec -> this machine)")
        log.out(f"  {'rk':>2}  {'feature':<24} {'base paper name':<22} "
                f"{'resolved as':<24} status")
        log.out(f"  {'-'*2}  {'-'*24} {'-'*22} {'-'*24} {'-'*18}")
        for r in results:
            log.out(f"  {r['rank']:>2}  {r['id']:<24} {r['base_paper_name']:<22} "
                    f"{(r['event'] or '-'):<24} {r['status']}")

        ok = [r for r in results if r["status"] == RESOLVED]
        starved = [r for r in results if r["status"] == STARVED]
        gone = [r for r in results if r["status"] in (NOT_ON_PMU, NO_CANDIDATE)]

        log.h("Summary")
        log.kv("resolved with exact counts", f"{len(ok)}/{len(results)}")
        if starved:
            log.kv("resolved but do not fit in the group", ", ".join(r["event"] for r in starved))
        if gone:
            log.kv("unavailable on this host", ", ".join(r["base_paper_name"] for r in gone))

        # The v1 feature set: rank-ordered features that get full counter time,
        # capped at what the PMU can carry at once.
        v1 = ok[: cap["simultaneous_exact"]]
        log.h("v1 feature set (fits the PMU with no scaling)")
        for r in v1:
            log.out(f"    rank {r['rank']:>2}  {r['event']}")
        log.kv("count", f"{len(v1)} of a capacity of {cap['simultaneous_exact']}")

        if len(ok) > cap["simultaneous_exact"]:
            log.result("WARN",
                       f"{len(ok)} features resolve but only {cap['simultaneous_exact']} "
                       "can be recorded at once; the rest need a separate pass")
        if gone:
            log.result("WARN",
                       f"{len(gone)} base-paper counters have no equivalent on this PMU")

        unverified = [r for r in v1 if not r["level_verified"]]
        if unverified:
            log.result("WARN",
                       f"{len(unverified)} of the v1 features are not empirically "
                       "confirmed to measure the cache level the base paper intends")

        out = {
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "generated_by": "orchestrator/resolve.py",
            "hostname": profile["hostname"],
            "host_profile": str(prof_path),
            "feature_spec": args.features,
            "pmu_capacity": cap,
            "results": results,
            "v1_feature_set": [r["event"] for r in v1],
            "unresolved": [{"id": r["id"], "base_paper_name": r["base_paper_name"],
                            "status": r["status"]} for r in gone],
        }
        res_path = prof_path.with_suffix(".resolved.yaml")
        res_path.write_text(yaml.safe_dump(out, sort_keys=False, default_flow_style=False))
        log.h("Written")
        log.kv("resolved", res_path)
        log.result("PASS", "resolution complete")

    finally:
        log.footer(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
