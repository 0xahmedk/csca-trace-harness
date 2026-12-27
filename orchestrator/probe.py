#!/usr/bin/env python3
"""Generate a capability profile for the machine we are collecting on.

    orchestrator/probe.py [--out profiles/]

The profile is DATA, not documentation: it is written to profiles/<host>.yaml and
consumed by resolve.py and the run matrix. It is regenerated, never hand-edited.

Everything here is measured on the live machine. Nothing is assumed from the
microarchitecture's marketing name, because the interesting facts (how many
counters can run at once, which events exist) vary between parts that share a
name.
"""

from __future__ import annotations

import argparse
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from csca_common import (  # noqa: E402
    REPO_ROOT, Logger, find_perf, llc_groups, perf_version, probe_event,
    fit_group, probe_group, read_int, read_text, sh,
)

# Ordered by the base paper's ranking; used to measure how many counters the PMU
# can carry at once. This is a fixed probe list, deliberately not the resolved
# feature set, so the profile stays comparable across machines.
CAPACITY_PROBE = [
    "cache-references", "cache-misses", "cpu-cycles", "instructions",
    "branches", "branch-misses", "L1-dcache-load-misses", "L1-icache-load-misses",
    "LLC-misses", "iTLB-load-misses", "LLC-store-misses", "LLC-loads",
    "dTLB-load-misses", "branch-instructions",
]


def cpu_info() -> dict:
    txt = sh(["lscpu"])

    def get(key: str) -> str:
        # lscpu labels contain regex metacharacters ("CPU(s)", "Core(s) per socket"),
        # so the key must be escaped before it goes into the pattern.
        m = re.search(rf"^{re.escape(key)}:\s*(.+)$", txt, re.M)
        return m.group(1).strip() if m else ""

    def num(key: str) -> int:
        v = get(key)
        return int(v) if v.isdigit() else 0

    return {
        "model": get("Model name") or platform.processor() or "unknown",
        "vendor": get("Vendor ID") or "unknown",
        "family": get("CPU family") or "unknown",
        "cores_per_socket": num("Core(s) per socket"),
        "threads_total": num("CPU(s)"),
        "threads_per_core": num("Thread(s) per core"),
        "sockets": num("Socket(s)"),
        "smt_siblings_cpu0": read_text("/sys/devices/system/cpu/cpu0/topology/thread_siblings_list"),
    }


def cache_info() -> dict:
    out: dict = {"levels": []}
    for i in range(5):
        d = Path(f"/sys/devices/system/cpu/cpu0/cache/index{i}")
        if not d.is_dir():
            continue
        out["levels"].append({
            "index": i,
            "level": read_int(d / "level"),
            "type": read_text(d / "type"),
            "size": read_text(d / "size"),
            "ways": read_int(d / "ways_of_associativity"),
            "line_size": read_int(d / "coherency_line_size"),
            "shared_cpu_list": read_text(d / "shared_cpu_list"),
        })
    groups = llc_groups()
    out["llc_groups"] = groups
    out["llc_is_partitioned"] = len(groups) > 1
    if out["llc_is_partitioned"]:
        out["llc_placement_constraint"] = (
            "Victim and attacker must be pinned into the SAME llc_group, or they "
            "contend for different caches and LLC-level observables are meaningless."
        )
    return out


def cpufreq_info() -> dict:
    base = Path("/sys/devices/system/cpu/cpu0/cpufreq")
    d: dict = {
        "driver": read_text(base / "scaling_driver"),
        "governor": read_text(base / "scaling_governor"),
        "available_governors": read_text(base / "scaling_available_governors"),
        "energy_performance_preference": read_text(base / "energy_performance_preference"),
        "epp_options": read_text(base / "energy_performance_available_preferences"),
        "scaling_max_freq_khz": read_int(base / "scaling_max_freq"),
        "cpuinfo_max_freq_khz": read_int(base / "cpuinfo_max_freq"),
    }
    boost = None
    for b in ("/sys/devices/system/cpu/cpufreq/boost",
              "/sys/devices/system/cpu/amd_pstate/boost"):
        v = read_text(b)
        if v:
            boost = {"path": b, "value": v}
            break
    d["boost"] = boost
    if boost is None:
        d["boost_note"] = (
            "No boost control exposed. On amd-pstate-epp turbo can only be limited "
            "by capping scaling_max_freq. Decide after measuring clock jitter."
        )
    return d


def power_info() -> dict:
    for p in sorted(Path("/sys/class/power_supply").glob("*/type")):
        if read_text(p) == "Mains":
            online = read_int(p.parent / "online")
            return {"on_mains": online == 1 if online is not None else None}
    return {"on_mains": None}


def resources() -> dict:
    df = sh(["df", "-BG", "--output=avail", str(REPO_ROOT)])
    free_gb = None
    if df:
        m = re.search(r"(\d+)", df.splitlines()[-1] if df else "")
        free_gb = int(m.group(1)) if m else None
    mem = sh(["bash", "-c", "free -g | awk '/^Mem:/{print $2}'"])
    return {
        "disk_free_gb": free_gb,
        "ram_total_gb": int(mem) if mem.isdigit() else None,
    }


def perf_section(log: Logger) -> dict:
    perf = find_perf()
    if not perf:
        log.result("FAIL", "no working perf binary")
        return {"path": None, "version": None, "usable": False}

    log.result("PASS", f"{perf_version(perf)} at {perf}")
    if perf != "/usr/bin/perf":
        log.kv("note", "run past the /usr/bin/perf dispatcher (kernel/tools version mismatch)")

    pmus = sorted(p.name for p in Path("/sys/bus/event_source/devices").iterdir()
                  if p.is_dir())

    availability = {}
    for ev in CAPACITY_PROBE:
        r = probe_event(perf, ev)
        availability[ev] = "supported" if r.supported else "not_supported"

    supported = [e for e in CAPACITY_PROBE if availability[e] == "supported"]
    log.kv("counter names supported", f"{len(supported)}/{len(CAPACITY_PROBE)}")
    missing = [e for e in CAPACITY_PROBE if availability[e] == "not_supported"]
    if missing:
        log.kv("not present on this PMU", ", ".join(missing))

    # Capacity comes from a real scheduling group filled in rank order. An
    # ungrouped run of every event is multiplexed, and which events then get full
    # time is decided by the kernel's rotation -- on Intel that dropped ranks 1
    # and 2 while counters were still free.
    exact = fit_group(perf, supported)
    starved = [e for e in supported if e not in exact]
    log.kv("rank-order group fit", f"{len(exact)} fit together (of {len(supported)})")
    if starved:
        log.kv("do not fit alongside higher ranks", ", ".join(starved))

    mux = probe_group(perf, supported)
    mux_exact = [e for e, p in mux.items() if p is not None and p >= 99.5]
    mux_scaled = [e for e, p in mux.items() if p is not None and p < 99.5]
    mux_starved = [e for e, p in mux.items() if p is None]
    log.kv("ungrouped run, informational",
           f"{len(mux_exact)} full time, {len(mux_scaled)} scaled, "
           f"{len(mux_starved)} never scheduled")

    return {
        "path": perf,
        "version": perf_version(perf),
        "usable": True,
        "dispatcher_bypass": perf != "/usr/bin/perf",
        "pmus": pmus,
        "event_availability": availability,
        "pmu_capacity": {
            "probe_list_size": len(CAPACITY_PROBE),
            "names_supported": len(supported),
            "simultaneous_exact": len(exact),
            "events_with_full_counter_time": exact,
            "events_not_fitting": starved,
            "ungrouped_run": {
                "full_time": mux_exact,
                "scaled": mux_scaled,
                "never_scheduled": mux_starved,
            },
            "note": (
                "events_with_full_counter_time is the largest prefix-greedy set of "
                "the probe list (base paper rank order) that counts as one perf "
                "scheduling group. ungrouped_run is every event multiplexed "
                "together; it shows rotation, not capacity, and must not drive "
                "feature selection."
            ),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO_ROOT / "profiles"))
    args = ap.parse_args()

    log = Logger("probe", "phase1")
    rc = 0
    try:
        host = sh(["hostname"]) or "unknown-host"
        log.h("Host")
        cpu = cpu_info()
        log.kv("model", cpu["model"])
        log.kv("vendor", cpu["vendor"])
        log.kv("topology", f"{cpu['threads_total']} threads, "
                           f"{cpu['threads_per_core']}/core, {cpu['sockets']} socket(s)")

        log.h("Caches")
        cache = cache_info()
        for lv in cache["levels"]:
            log.kv(f"L{lv['level']} {lv['type']}", f"{lv['size']} shared={lv['shared_cpu_list']}")
        log.kv("llc groups", cache["llc_groups"])
        if cache["llc_is_partitioned"]:
            log.result("WARN", "LLC is partitioned — same-group placement is mandatory")

        log.h("perf")
        perf = perf_section(log)

        log.h("Frequency")
        freq = cpufreq_info()
        log.kv("driver", freq["driver"])
        log.kv("governor", freq["governor"])
        log.kv("EPP", freq["energy_performance_preference"])
        log.kv("boost", freq["boost"] or freq.get("boost_note"))
        if freq["governor"] != "performance":
            log.result("WARN", "governor is not performance")

        profile = {
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "generated_by": "orchestrator/probe.py",
            "hostname": host,
            "cpu": cpu,
            "caches": cache,
            "os": {
                "kernel": platform.release(),
                "distro": read_text("/etc/os-release").splitlines()[0].split("=")[-1].strip('"'),
                "arch": platform.machine(),
            },
            "perf": perf,
            "sysctl": {
                "perf_event_paranoid": read_int("/proc/sys/kernel/perf_event_paranoid"),
                "nmi_watchdog": read_int("/proc/sys/kernel/nmi_watchdog"),
            },
            "cpufreq": freq,
            "power": power_info(),
            "resources": resources(),
            "logger": {"log_file": str(log.path)},
        }

        script = read_text("/proc/sys/kernel/perf_event_paranoid")
        if script == "4":
            log.result("FAIL", "perf_event_paranoid=4 blocks collection; run scripts/setup_privileged.sh")
            rc = 1

        out = Path(args.out) / f"{host}.yaml"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(yaml.safe_dump(profile, sort_keys=False, default_flow_style=False))
        log.h("Written")
        log.kv("profile", out)
        log.result("PASS", f"profile written for {host}")
    finally:
        log.footer(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
