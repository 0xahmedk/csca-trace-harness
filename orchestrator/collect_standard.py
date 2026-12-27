#!/usr/bin/env python3
"""Standard-tools collection: AES victim + Mastik Prime+Probe + external perfcollect.

    orchestrator/collect_standard.py --runs 10 --duration 60
    orchestrator/collect_standard.py --runs 1 --duration 10 --conditions NL --types VNA,VA

Reproduces the base paper's protocol (Ghabbara & Trifa, ICIW 2025) with standard
components instead of the bespoke self-sampling path:

  victim    workloads/victim/aes_victim   — MiBench Rijndael (T-table AES), looped
  attacker  workloads/attack/pp_attacker  — Mastik L1 Prime+Probe (VA sessions only)
  monitor   collector/perfcollect         — external, on the victim PID, 50 us
  FL load   MiBench rijndael looped on the other cores (the paper's "benign apps")

The matrix is {VNA, VA} x {NL, FL}, `--runs` sessions each, mirroring the paper's
"50 times under No Load and Full Load". VNA = victim alone (benign); VA = victim
with the attacker co-located. NL = nothing else; FL = benign load on other cores.

Output directories match orchestrator/collect.py exactly, so process/window.py and
the rest of the pipeline read them unchanged. Unlike the self-sampling path there
is no attacker hit rate to gate on: Prime+Probe does not recover a value here, it
generates a real contention footprint, whose effect is confirmed from the recorded
counters at the inspection step, not from a success metric.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from csca_common import REPO_ROOT, Logger  # noqa: E402
from collect import pick_placement, physical_cores, cpus_in_group, sha256_file, \
    resolved_events, DEFAULT_EVENTS  # noqa: E402

VICTIM_PP = REPO_ROOT / "workloads" / "victim" / "aes_victim"     # P+P: MiBench AES
VICTIM_FR = REPO_ROOT / "workloads" / "victim" / "fr_victim"      # F+R: shared-lib AES
ATTACKER_PP = REPO_ROOT / "workloads" / "attack" / "pp_attacker"
ATTACKER_FR = REPO_ROOT / "workloads" / "attack" / "fr_mastik"
LIBAES_FR = REPO_ROOT / "workloads" / "victim" / "libaes_fr.so"   # F+R shared target
RUN_BENIGN = REPO_ROOT / "workloads" / "benign" / "run_benign.sh"  # diverse MiBench benign
PERF = REPO_ROOT / "collector" / "perfcollect"
RIJNDAEL = REPO_ROOT / "third_party" / "mibench" / "security" / "rijndael" / "rijndael"
RAW = REPO_ROOT / "data" / "raw"
LOAD_KEY = "2b7e151628aed2a6abf7158809cf4f3c"  # AES-128 key for the FL load, any value
FR_TABLE_SYMBOL = "Te0"   # the AES forward T-table Flush+Reload targets


def te0_file_offset(lib: Path, symbol: str = FR_TABLE_SYMBOL) -> int:
    """File offset of `symbol` in the shared library, for map_offset.

    objdump -t gives the symbol's virtual address; map_offset wants the byte
    offset in the file. They differ by the hosting section's (addr - offset), so
    translate via readelf's section headers rather than assuming they are equal.
    """
    import re
    syms = subprocess.run(["objdump", "-t", str(lib)], capture_output=True, text=True).stdout
    vaddr = None
    for line in syms.splitlines():
        parts = line.split()
        if parts and parts[-1] == symbol and len(parts) >= 2:
            vaddr = int(parts[0], 16)
    if vaddr is None:
        raise SystemExit(f"{symbol} not found in {lib}")
    secs = subprocess.run(["readelf", "-SW", str(lib)], capture_output=True, text=True).stdout
    for line in secs.splitlines():
        if ".rodata" in line:
            m = re.search(r"\.rodata\s+\w+\s+([0-9a-f]+)\s+([0-9a-f]+)", line)
            if m:
                addr, off = int(m.group(1), 16), int(m.group(2), 16)
                return vaddr - addr + off
    raise SystemExit(f"no .rodata section in {lib}")


def smt_sibling(cpu: int) -> int | None:
    """The other hardware thread on cpu's physical core, or None if no SMT."""
    try:
        sibs = cpus_in_group(Path(
            f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text().strip())
    except OSError:
        return None
    others = [c for c in sibs if c != cpu]
    return others[0] if others else None


def placement(host: dict, attack: str) -> dict:
    """Where victim, attacker, collector and Full-Load apps go — by attack type.

    prime_probe is a same-core attack on this victim: the T-tables are L1 resident
    and the victim never reaches L3, so the attacker must share the victim's L1 —
    its SMT sibling. flush_reload is cross-core: it evicts the shared T-table line
    through the inclusive L3, so the attacker sits on a different physical core
    (co-located in the LLC group) and the SMT sibling is left idle. Collector and
    FL apps always go on other physical cores so they don't perturb the victim.
    """
    victim_cpu, cross_cpu = pick_placement(host)
    group = cpus_in_group(host["caches"]["llc_groups"][0])
    phys = physical_cores(group)
    sibling = smt_sibling(victim_cpu)
    if attack == "prime_probe":
        attacker_cpu = sibling if sibling is not None else cross_cpu
    else:  # flush_reload: different physical core, sibling idle
        attacker_cpu = cross_cpu
    busy = {victim_cpu, attacker_cpu, sibling}
    collector_cpu = next((c for c in phys if c not in busy), victim_cpu)
    busy.add(collector_cpu)
    load_cpus = [c for c in phys if c not in busy]
    return {"victim": victim_cpu, "attacker": attacker_cpu, "sibling": sibling,
            "collector": collector_cpu, "load": load_cpus}


def start_fl_load(load_cpus: list[int], tmp: Path, mode: str, duration: float) -> list[subprocess.Popen]:
    """Launch the Full-Load benign apps on the other cores, each in its own process
    group for clean teardown.

    mode 'rijndael': loop MiBench's tiny AES — a light, L1-resident benign app. It
    barely touches the shared L3, so it does not perturb the (also tiny) victim; a
    faithful "benign application" but a weak noise source.

    mode 'cache': stress-ng streaming a working set far larger than the 24 MiB L3,
    thrashing the shared, inclusive last-level cache. This evicts even the tiny
    victim's table lines from L3, raising the victim's benign cache/LLC misses — the
    overlap with the attack that a realistic busy system produces and that drives
    the base paper's false-alarm rate.
    """
    procs = []
    if mode == "cache":
        for c in load_cpus:
            cmd = ["taskset", "-c", str(c), "stress-ng", "--vm", "1",
                   "--vm-bytes", "48M", "--vm-method", "all",
                   "--timeout", f"{int(duration) + 5}s"]
            procs.append(subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, start_new_session=True))
        return procs
    infile = tmp / "load_in.bin"
    if not infile.exists():
        infile.write_bytes(os.urandom(1 << 20))  # 1 MiB to encrypt repeatedly
    for i, c in enumerate(load_cpus):
        outp = tmp / f"load_out_{i}.bin"
        loop = (f'while :; do "{RIJNDAEL}" "{infile}" "{outp}" e {LOAD_KEY} '
                f'>/dev/null 2>&1 || break; done')
        p = subprocess.Popen(["taskset", "-c", str(c), "bash", "-c", loop],
                             start_new_session=True)
        procs.append(p)
    return procs


def stop_procs(procs: list[subprocess.Popen]) -> None:
    for p in procs:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    for p in procs:
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass


def run_session(log: Logger, *, attack: str, condition: str, stype: str, duration: float,
                events: str, interval_us: int, place: dict, seed: int,
                sleep_us: int, batch: int, fr_offset: int, fl_mode: str,
                benign_workload: str, monitor: str, co_tenant: str = "none",
                sibling_tenant: str = "none") -> dict:
    is_attack = (stype == "VA")
    label_type = "attack" if is_attack else "benign"
    stamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    short = "pp" if attack == "prime_probe" else "fr"
    sid = f"{stamp}_{short}_{condition}_{stype}_s{seed}"
    outdir = RAW / sid
    outdir.mkdir(parents=True, exist_ok=True)
    trace = outdir / "counters.bin"
    tmp = outdir / "_tmp"
    tmp.mkdir(exist_ok=True)

    # The victim outlives the collector, which outlives the attacker, so the whole
    # attack episode sits inside the recorded trace with margin on both ends.
    victim_dur = duration + 3.0
    attacker_dur = max(1.0, duration - 3.0)

    # Victim command. VNA with the mibench benign class runs the diverse workload
    # cycler; everything else (all VA, and the aes benign class) runs the AES
    # victim the attack targets.
    if (not is_attack) and benign_workload == "mibench":
        vcmd = ["taskset", "-c", str(place["victim"]), "bash", str(RUN_BENIGN),
                "--duration", str(victim_dur)]
    else:
        victim_bin = VICTIM_PP if attack == "prime_probe" else VICTIM_FR
        vcmd = ["taskset", "-c", str(place["victim"]), str(victim_bin),
                "--duration", str(victim_dur), "--sleep-us", str(sleep_us), "--batch", str(batch)]
    # Co-tenant: the MiBench cycler shares the victim core with the AES victim in
    # BOTH classes, so the attack is the only thing that differs between benign and
    # attack sessions. Without it, benign=MiBench vs attack=AES-loop confounds the
    # label with the program running, and a classifier can learn the program.
    tenants: list[tuple[str, list[str]]] = []
    if co_tenant == "mibench":
        tenants.append(("co-tenant", ["taskset", "-c", str(place["victim"]), "bash",
                                      str(RUN_BENIGN), "--duration", str(victim_dur)]))
    # Sibling tenant: a benign cycler on the victim core's SMT sibling in BOTH
    # classes. Prime+Probe's attacker sits on that sibling, and any busy sibling
    # perturbs the victim core (shared pipeline and L1); with the sibling idle in
    # benign sessions, "sibling busy" would be confounded with "attack". It uses a
    # private benchmark copy so it never collides with the co-tenant's files.
    if sibling_tenant == "mibench":
        if place.get("sibling") is None:
            raise RuntimeError("--sibling-tenant needs SMT; victim core has no sibling")
        tenants.append(("sibling-tenant", ["taskset", "-c", str(place["sibling"]), "bash",
                                           str(RUN_BENIGN), "--duration", str(victim_dur),
                                           "--instance", "sibling"]))
    # --exclude-kernel: count user-space only, keeping out interrupt/scheduler
    # activity (the Cook "Bigger Fish" artifact). Monitoring is by --pid (the
    # victim process, cleanest) or --cpu (the victim core, which is required for
    # the mibench benign class since its short-lived programs have no stable pid,
    # and is the more realistic deployment scope).
    pcmd = ["taskset", "-c", str(place["collector"]), str(PERF),
            "--events", events, "--interval-us", str(interval_us),
            "--exclude-kernel", "--duration", str(duration), "--out", str(trace)]
    if monitor == "core":
        pcmd[6:6] = ["--cpu", str(place["victim"])]
    else:
        pcmd[6:6] = ["--pid", ""]  # filled with the victim pid once it starts
    if attack == "prime_probe":
        acmd = ["taskset", "-c", str(place["attacker"]), str(ATTACKER_PP),
                "--level", "1", "--duration", str(attacker_dur)]
    else:
        acmd = ["taskset", "-c", str(place["attacker"]), str(ATTACKER_FR),
                "--lib", str(LIBAES_FR), "--offset", str(fr_offset),
                "--lines", "16", "--duration", str(attacker_dur)]

    log.h(f"Session {sid}")
    log.kv("condition", f"{condition}  ({'benign apps on other cores' if condition=='FL' else 'idle'})")
    log.kv("type", f"{stype}  -> label '{label_type}'")
    log.kv("placement", f"victim cpu {place['victim']}, attacker cpu "
           f"{place['attacker'] if is_attack else '-'}, collector cpu {place['collector']}, "
           f"load cpus {place['load'] if condition=='FL' else '-'}")

    vstart = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # Own process group so the benign cycler (bash + its benchmark child) can be
    # torn down as a unit; the single-binary victims tear down the same way.
    vproc = subprocess.Popen(vcmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, start_new_session=True)
    tprocs = [(name, subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, start_new_session=True))
              for name, cmd in tenants]
    time.sleep(0.5)  # let the victim enter its loop before monitoring starts

    load_procs = start_fl_load(place["load"], tmp, fl_mode, duration) if condition == "FL" else []

    if monitor == "pid":
        pcmd[pcmd.index("--pid") + 1] = str(vproc.pid)
    pproc = subprocess.Popen(pcmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    episode_start_ns = episode_end_ns = None
    aout = ""
    if is_attack:
        episode_start_ns = int(time.clock_gettime(time.CLOCK_MONOTONIC) * 1e9)
        aproc = subprocess.Popen(acmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        aout, _ = aproc.communicate(timeout=duration + 60)
        episode_end_ns = int(time.clock_gettime(time.CLOCK_MONOTONIC) * 1e9)

    pout, _ = pproc.communicate(timeout=duration + 60)
    stop_procs(load_procs)
    try:
        os.killpg(os.getpgid(vproc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    vout, _ = vproc.communicate(timeout=30)
    touts: dict[str, str] = {}
    for name, tp in tprocs:
        try:
            os.killpg(os.getpgid(tp.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        touts[name], _ = tp.communicate(timeout=30)
    vend = datetime.now(timezone.utc).isoformat(timespec="seconds")

    header_path = trace.with_suffix(".bin.json")
    ok = trace.exists() and header_path.exists()
    header = json.loads(header_path.read_text()) if header_path.exists() else {}

    if is_attack and header and episode_end_ns is not None:
        episode_end_ns = min(episode_end_ns, header.get("t_end_ns", episode_end_ns))
        t0, t1 = header.get("t_start_ns", 0), header.get("t_end_ns", 0)
        if not (t0 <= episode_start_ns <= t1):
            episode_start_ns = max(episode_start_ns, t0)
        if not (t0 <= episode_start_ns <= t1 and t0 <= episode_end_ns <= t1):
            log.result("FAIL", "attack episode falls outside the trace; clock mismatch")
            ok = False

    sidecar = {
        "schema_version": 1,
        "session_id": sid,
        "session_type": label_type,          # 'benign'/'attack' — what window.py reads
        "load_condition": condition,          # NL / FL
        "fl_load": (fl_mode if condition == "FL" else None),
        "benign_workload": (benign_workload if not is_attack else None),
        "monitor": monitor,                   # pid / core
        "co_tenant": co_tenant,               # none / mibench (shares the victim core)
        "sibling_tenant": sibling_tenant,     # none / mibench (on the victim's SMT sibling)
        "sibling_cpu": place.get("sibling"),
        "attack_type": attack if is_attack else None,
        "collection": "external_perfcollect_on_victim_pid",
        "seed": seed,
        "duration_s": duration,
        "victim_cpu": place["victim"],
        "attacker_cpu": place["attacker"] if is_attack else None,
        "collector_cpu": place["collector"],
        "load_cpus": place["load"] if condition == "FL" else [],
        "events": header.get("events"),
        "interval_us": header.get("interval_us"),
        "samples": header.get("samples"),
        "warmup_until_ns": None,              # applied at the windowing step
        "t_start_ns": header.get("t_start_ns"),
        "victim_started_utc": vstart,
        "victim_ended_utc": vend,
        "episodes": ([{"index": 0, "start_ns": episode_start_ns, "end_ns": episode_end_ns,
                       "attack": attack, "hit_rate_pct": None}]
                     if is_attack else []),
        "attack_hit_rate_pct": None,          # no hit rate; effect is seen in the counters
        "status": "complete" if ok else "failed",
    }
    (outdir / "session.json").write_text(json.dumps(sidecar, indent=2))
    (outdir / "commands.txt").write_text(
        "victim   : " + " ".join(vcmd) + "\n" +
        "".join(f"{name}: " + " ".join(cmd) + "\n" for name, cmd in tenants) +
        "collector: " + " ".join(pcmd) + "\n" +
        (("attacker : " + " ".join(acmd) + "\n") if is_attack else "") +
        (f"fl_load  : rijndael loop on cpus {place['load']}\n" if condition == "FL" else "") +
        "\n--- victim stdout ---\n" + (vout or "") +
        "".join(f"\n--- {name} stdout ---\n" + (out or "") for name, out in touts.items()) +
        "\n--- collector stdout ---\n" + (pout or "") +
        (("\n--- attacker stdout ---\n" + aout) if aout else ""))

    # checksums, then drop the session's scratch dir
    for f in sorted(tmp.glob("*")):
        f.unlink()
    tmp.rmdir()
    digests = [f"{sha256_file(p)}  {p.name}" for p in sorted(outdir.iterdir())
               if p.is_file() and p.name != "sha256sums.txt"]
    (outdir / "sha256sums.txt").write_text("\n".join(digests) + "\n")

    log.kv("samples", header.get("samples"))
    log.kv("status", sidecar["status"])
    log.result("PASS" if ok else "FAIL", f"{sid} -> {outdir}")
    return {"session_id": sid, "status": sidecar["status"],
            "bytes": trace.stat().st_size if trace.exists() else 0,
            "samples": header.get("samples")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=10, help="sessions per (condition,type) cell")
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--interval-us", type=int, default=50)
    ap.add_argument("--conditions", default="NL,FL", help="comma list of NL,FL")
    ap.add_argument("--types", default="VNA,VA", help="comma list of VNA,VA")
    ap.add_argument("--events", default=None, help="default: host's resolved v1 set")
    ap.add_argument("--seed", type=int, default=20000)
    ap.add_argument("--victim-sleep-us", type=int, default=0, help="victim throttle (0=busy)")
    ap.add_argument("--victim-batch", type=int, default=4096)
    ap.add_argument("--attack", default="prime_probe",
                    choices=["prime_probe", "flush_reload"],
                    help="attack for the VA sessions")
    ap.add_argument("--fl-load", default="rijndael", choices=["rijndael", "cache"],
                    help="Full-Load benign apps: light MiBench AES, or cache-heavy stress-ng")
    ap.add_argument("--benign-workload", default="aes", choices=["aes", "mibench"],
                    help="VNA victim: the AES loop, or the diverse MiBench cycler (RO2)")
    ap.add_argument("--monitor", default="pid", choices=["pid", "core"],
                    help="perfcollect scope: victim pid (clean) or victim core (realistic)")
    ap.add_argument("--co-tenant", default="none", choices=["none", "mibench"],
                    help="run the MiBench cycler on the victim core alongside the AES "
                         "victim in BOTH classes (attack is then the only difference)")
    ap.add_argument("--sibling-tenant", default="none", choices=["none", "mibench"],
                    help="run a MiBench cycler on the victim core's SMT sibling in BOTH "
                         "classes (controls for P+P's attacker occupying that sibling)")
    args = ap.parse_args()
    if args.co_tenant == "mibench" and args.benign_workload == "mibench":
        ap.error("--co-tenant mibench already puts MiBench in every session; "
                 "keep --benign-workload aes so the victim is the same in both classes")
    # The cycler has no stable pid, so per-core monitoring is required with it.
    if (args.benign_workload == "mibench" or args.co_tenant == "mibench"
            or args.sibling_tenant == "mibench") and args.monitor != "core":
        args.monitor = "core"

    log = Logger("collect_standard", "phase3")
    rc = 0
    try:
        victim_bin = VICTIM_PP if args.attack == "prime_probe" else VICTIM_FR
        attacker_bin = ATTACKER_PP if args.attack == "prime_probe" else ATTACKER_FR
        need = [victim_bin, attacker_bin, PERF, RIJNDAEL]
        fr_offset = 0
        if args.attack == "flush_reload":
            need.append(LIBAES_FR)
        if "mibench" in (args.benign_workload, args.co_tenant, args.sibling_tenant):
            need.append(RUN_BENIGN)
        for b in need:
            if not b.exists():
                log.result("FAIL", f"missing {b}; build it (make, make -C workloads standard)")
                return 1
        if args.attack == "flush_reload":
            fr_offset = te0_file_offset(LIBAES_FR)

        profs = [p for p in sorted((REPO_ROOT / "profiles").glob("*.yaml"))
                 if not p.name.endswith(".resolved.yaml")]
        if not profs:
            log.result("FAIL", "no host profile; run orchestrator/probe.py")
            return 1
        host = yaml.safe_load(profs[-1].read_text())
        place = placement(host, args.attack)

        events = args.events or resolved_events(profs[-1]) or DEFAULT_EVENTS
        conditions = [c.strip() for c in args.conditions.split(",") if c.strip()]
        types = [t.strip() for t in args.types.split(",") if t.strip()]

        log.h("Plan")
        log.kv("attack", args.attack
               + ("  (same-core L1; attacker on victim's SMT sibling)" if args.attack == "prime_probe"
                  else f"  (cross-core LLC; Te0 file offset 0x{fr_offset:x})"))
        log.kv("host profile", profs[-1].name)
        log.kv("events", events)
        log.kv("placement", place)
        log.kv("matrix", f"{conditions} x {types} x {args.runs} runs "
               f"= {len(conditions)*len(types)*args.runs} sessions")
        log.kv("victim intensity", f"sleep_us={args.victim_sleep_us} batch={args.victim_batch}")
        log.kv("benign workload", args.benign_workload)
        log.kv("monitor scope", args.monitor)
        log.kv("co-tenant", args.co_tenant
               + ("  (MiBench shares the victim core in every session)"
                  if args.co_tenant == "mibench" else ""))
        log.kv("sibling tenant", args.sibling_tenant
               + (f"  (MiBench on SMT sibling cpu {place.get('sibling')} in every session)"
                  if args.sibling_tenant == "mibench" else ""))

        results, seed = [], args.seed
        for cond in conditions:
            for stype in types:
                for i in range(args.runs):
                    results.append(run_session(
                        log, attack=args.attack, condition=cond, stype=stype, duration=args.duration,
                        events=events, interval_us=args.interval_us, place=place,
                        seed=seed, sleep_us=args.victim_sleep_us, batch=args.victim_batch,
                        fr_offset=fr_offset, fl_mode=args.fl_load,
                        benign_workload=args.benign_workload, monitor=args.monitor,
                        co_tenant=args.co_tenant, sibling_tenant=args.sibling_tenant))
                    seed += 1

        log.h("Summary")
        for r in results:
            log.kv(r["session_id"], f"{r['status']}  {r.get('samples')} samples")
        total = sum(r["bytes"] for r in results)
        log.kv("total trace bytes", f"{total/1e6:.1f} MB")
        if any(r["status"] != "complete" for r in results):
            rc = 1
    finally:
        log.footer(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
