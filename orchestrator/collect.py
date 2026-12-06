#!/usr/bin/env python3
"""Run collection sessions and write self-describing trace directories.

    orchestrator/collect.py --benign 1 --attack 1 --duration 60

Each session produces data/raw/<session_id>/ containing the counter trace, its
header, the exact commands run, a session sidecar recording the episode schedule
and core placement, and checksums. The protocol these follow is docs/PROTOCOL.md.

Two session types for now:

  benign   the victim runs alone
  attack   the victim runs with a Flush+Reload attacker on a co-located core

The attacker's measured hit rate is recorded in the sidecar. An attack session
whose attacker did not clearly work is marked failed and its trace is not part of
the dataset: a benign recording wearing attack labels is worse than no recording,
because it teaches a model that the attack looks like nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from csca_common import REPO_ROOT, Logger, llc_groups  # noqa: E402

VICTIM = REPO_ROOT / "workloads" / "victim" / "selfsample"
ATTACKER = REPO_ROOT / "workloads" / "attack" / "fr_attacker"
RAW = REPO_ROOT / "data" / "raw"
SHM = "/dev/shm/csca_victim"

# Fallback only. The default event set is the host's resolved v1 feature set
# (orchestrator/resolve.py), so a session records every counter this PMU can
# carry at once rather than the six-counter AMD subset. This literal is used only
# when no resolved profile exists for the host.
DEFAULT_EVENTS = ("cache-references,cache-misses,cpu-cycles,"
                  "instructions,branches,branch-misses")


def resolved_events(profile_path: Path) -> str | None:
    """The host's v1 feature set as a comma list, or None if not resolved yet."""
    resolved = profile_path.with_name(profile_path.stem + ".resolved.yaml")
    if not resolved.exists():
        return None
    data = yaml.safe_load(resolved.read_text())
    feats = data.get("v1_feature_set") or []
    return ",".join(feats) or None

# An attacker below this is not separating the victim's line from the flushed
# rest, so the trace cannot be labelled an attack. Chance is 1/256 = 0.39%.
ATTACK_MIN_HIT_RATE = 50.0


def cpus_in_group(group: str) -> list[int]:
    out: list[int] = []
    for part in group.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            out.extend(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return out


def physical_cores(cpus: list[int]) -> list[int]:
    """Keep one CPU per physical core, dropping SMT siblings.

    Read from sysfs rather than assumed, because the numbering is not portable: a
    busy sibling shares L1/L2 with the victim and injects unrelated cache traffic
    into the same core's counters.
    """
    out = []
    for c in cpus:
        try:
            sib = Path(f"/sys/devices/system/cpu/cpu{c}/topology/thread_siblings_list").read_text().strip()
        except OSError:
            out.append(c)
            continue
        first = cpus_in_group(sib)[0]
        if c == first:
            out.append(c)
    return out or cpus


def pick_placement(host_profile: dict) -> tuple[int, int]:
    """Victim and attacker MUST share an LLC group, or they contend for different
    caches and there is nothing for the attack to observe.

    Both also get their own physical core, and the victim avoids the lowest-numbered
    core, which is where the kernel puts more of its own work.
    """
    groups = host_profile.get("caches", {}).get("llc_groups") or []
    if not groups:
        raise SystemExit("host profile has no llc_groups; re-run probe.py")
    group = cpus_in_group(groups[0])
    cores = physical_cores(group)
    if len(cores) < 2:
        raise SystemExit(f"LLC group {groups[0]} has too few physical cores ({cores})")
    if len(cores) == 2:
        return cores[0], cores[1]
    # Leave the first core to the system; victim in the middle, attacker last.
    return cores[len(cores) // 2], cores[-1]


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_session(log: Logger, *, session_type: str, duration: float, events: str,
                victim_cpu: int, attacker_cpu: int, seed: int, keep_failed: bool) -> dict:
    stamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    sid = f"{stamp}_{session_type}_s{seed}"
    outdir = RAW / sid
    outdir.mkdir(parents=True, exist_ok=True)
    trace = outdir / "counters.bin"

    shm = Path(SHM)
    if shm.exists():
        shm.unlink()

    vcmd = ["taskset", "-c", str(victim_cpu), str(VICTIM),
            "--out", str(trace), "--events", events,
            "--duration", str(duration), "--shm", SHM,
            "--secret", str(seed % 251)]
    # Attack for slightly less than the victim runs, so the episode closes inside
    # the trace and the final windows remain labelable.
    acmd = ["taskset", "-c", str(attacker_cpu), str(ATTACKER),
            "--shm", SHM, "--duration", str(max(1.0, duration - 1.5))]

    log.h(f"Session {sid}")
    log.kv("type", session_type)
    log.kv("duration", f"{duration}s")
    log.kv("victim cpu", victim_cpu)
    log.kv("attacker cpu", attacker_cpu if session_type == "attack" else "-")

    vstart = datetime.now(timezone.utc).isoformat(timespec="seconds")
    vproc = subprocess.Popen(vcmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(1.0)  # let the victim publish its table before the attacker attaches

    aout, attacker_rc, acc = "", None, None
    episode_start_ns = episode_end_ns = None
    if session_type == "attack":
        # clock_gettime returns SECONDS as a float; the sidecar and the trace both
        # record integer nanoseconds, so convert. Storing seconds here silently
        # produced episodes a billionth the size they should be, which overlapped
        # no windows at all and labelled an entire attack recording as benign.
        episode_start_ns = int(time.clock_gettime(time.CLOCK_MONOTONIC) * 1e9)
        aproc = subprocess.Popen(acmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        aout, _ = aproc.communicate(timeout=duration + 60)
        attacker_rc = aproc.returncode
        episode_end_ns = int(time.clock_gettime(time.CLOCK_MONOTONIC) * 1e9)
        # The episode is clamped to the trace's end below, once the victim has
        # exited and written its header. It cannot be read here: the victim is
        # still running (it outlives the attacker by design) and writes the
        # .json only on exit, so reading it now raises FileNotFoundError.
        for line in aout.splitlines():
            if "matched the secret" in line:
                try:
                    acc = float(line.rsplit("(", 1)[1].split("%", 1)[0])
                except (ValueError, IndexError):
                    pass
        log.kv("attacker hit rate", f"{acc}%" if acc is not None else "unknown")
        if acc is not None and acc < ATTACK_MIN_HIT_RATE:
            log.result("WARN", f"attacker below {ATTACK_MIN_HIT_RATE}% -- recording is not a "
                               "usable attack trace")

    vout, _ = vproc.communicate(timeout=120)
    vend = datetime.now(timezone.utc).isoformat(timespec="seconds")

    ok = trace.exists() and (trace.with_suffix(".bin.json")).exists()
    if session_type == "attack" and (acc is None or acc < ATTACK_MIN_HIT_RATE):
        ok = False

    if not ok and not keep_failed:
        log.result("FAIL", "session incomplete or attack ineffective; discarding")
        shutil.rmtree(outdir, ignore_errors=True)
        return {"session_id": sid, "status": "discarded", "session_type": session_type}

    header = json.loads(trace.with_suffix(".bin.json").read_text()) if trace.exists() else {}

    # Now that the victim has exited and written its header, clamp the episode end
    # to the trace end: the attacker stops before the victim, but scheduling
    # slippage could still push the recorded timestamp past the last sample, which
    # would leave the final windows unlabelable.
    if session_type == "attack" and header and episode_end_ns is not None:
        episode_end_ns = min(episode_end_ns, header.get("t_end_ns", episode_end_ns))

    # Guard: the episode timestamps and the trace must share a clock and a unit.
    # If they do not, every window lands outside every episode and an entire attack
    # recording gets labelled benign without anything appearing to go wrong.
    if session_type == "attack" and header and episode_start_ns is not None:
        t0, t1 = header.get("t_start_ns", 0), header.get("t_end_ns", 0)
        if not (t0 <= episode_start_ns <= t1 and t0 <= episode_end_ns <= t1):
            log.result("FAIL", "episode timestamps do not fall inside the trace; "
                               "clock or unit mismatch between orchestrator and collector")
            ok = False
    sidecar = {
        "schema_version": 1,
        "session_id": sid,
        "session_type": session_type,
        "seed": seed,
        "duration_s": duration,
        "victim_cpu": victim_cpu,
        "attacker_cpu": attacker_cpu if session_type == "attack" else None,
        "events": header.get("events"),
        "interval_us": header.get("interval_us"),
        "samples": header.get("samples"),
        "warmup_until_ns": None,  # set by the windowing step, relative to t_start
        "t_start_ns": header.get("t_start_ns"),
        "victim_started_utc": vstart,
        "victim_ended_utc": vend,
        "episodes": ([{"index": 0, "start_ns": episode_start_ns, "end_ns": episode_end_ns,
                       "attack": "flush_reload", "hit_rate_pct": acc}]
                     if session_type == "attack" else []),
        "attack_hit_rate_pct": acc,
        "status": "complete" if ok else "failed",
    }
    (outdir / "session.json").write_text(json.dumps(sidecar, indent=2))
    (outdir / "commands.txt").write_text(
        "victim  : " + " ".join(vcmd) + "\n" +
        (("attacker: " + " ".join(acmd) + "\n") if session_type == "attack" else "") +
        "\n--- victim stdout ---\n" + (vout or "") +
        (("\n--- attacker stdout ---\n" + aout) if aout else "")
    )
    digests = []
    for p in sorted(outdir.iterdir()):
        if p.is_file() and p.name != "sha256sums.txt":
            digests.append(f"{sha256_file(p)}  {p.name}")
    (outdir / "sha256sums.txt").write_text("\n".join(digests) + "\n")

    if trace.exists():
        mb = trace.stat().st_size / 1e6
        log.kv("trace", f"{trace} ({mb:.1f} MB)")
    log.result("PASS" if ok else "WARN", f"session {sid} -> {outdir}")
    return {"session_id": sid, "status": sidecar["status"],
            "session_type": session_type, "hit_rate": acc,
            "bytes": trace.stat().st_size if trace.exists() else 0}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--benign", type=int, default=1)
    ap.add_argument("--attack", type=int, default=1)
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--interval-us", type=int, default=50)
    ap.add_argument("--events", default=None,
                    help="comma list; default is the host's resolved v1 feature set")
    ap.add_argument("--seed", type=int, default=12345)
    ap.add_argument("--keep-failed", action="store_true")
    args = ap.parse_args()

    log = Logger("collect", "phase3")
    rc = 0
    try:
        profs = [p for p in sorted((REPO_ROOT / "profiles").glob("*.yaml"))
                 if not p.name.endswith(".resolved.yaml")]
        if not profs:
            log.result("FAIL", "no host profile; run orchestrator/probe.py")
            return 1
        host = yaml.safe_load(profs[-1].read_text())
        victim_cpu, attacker_cpu = pick_placement(host)

        # Default to the counters resolve.py confirmed fit this PMU. Fall back to
        # the six-counter literal only when the host has not been resolved.
        events = args.events
        events_source = "--events"
        if events is None:
            events = resolved_events(profs[-1])
            events_source = f"resolved: {profs[-1].stem}.resolved.yaml"
            if events is None:
                events = DEFAULT_EVENTS
                events_source = "built-in fallback (host not resolved)"
        args.events = events

        log.h("Plan")
        log.kv("host profile", profs[-1])
        log.kv("llc groups", host["caches"]["llc_groups"])
        log.kv("victim cpu", victim_cpu)
        log.kv("attacker cpu", attacker_cpu)
        log.kv("events", f"{events}")
        log.kv("events source", events_source)
        log.kv("event count", str(len(events.split(","))))
        log.kv("interval", f"{args.interval_us} us")
        log.kv("sessions", f"{args.benign} benign, {args.attack} attack")

        # The interval is baked into the victim binary's default; pass explicitly.
        os.environ.setdefault("CSCA_INTERVAL", str(args.interval_us))

        results = []
        for i in range(args.benign):
            results.append(run_session(log, session_type="benign", duration=args.duration,
                                       events=args.events, victim_cpu=victim_cpu,
                                       attacker_cpu=attacker_cpu, seed=args.seed + i,
                                       keep_failed=args.keep_failed))
        for i in range(args.attack):
            results.append(run_session(log, session_type="attack", duration=args.duration,
                                       events=args.events, victim_cpu=victim_cpu,
                                       attacker_cpu=attacker_cpu,
                                       seed=args.seed + 1000 + i,
                                       keep_failed=args.keep_failed))

        total = sum(r.get("bytes", 0) for r in results)
        log.h("Summary")
        for r in results:
            log.kv(r["session_id"], f"{r['status']}"
                  + (f"  hit {r['hit_rate']}%" if r.get("hit_rate") is not None else ""))
        log.kv("total trace bytes", f"{total/1e6:.1f} MB")
        if any(r["status"] != "complete" for r in results):
            rc = 1
    finally:
        log.footer(rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
