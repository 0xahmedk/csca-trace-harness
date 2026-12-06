"""Shared helpers for the CSCA orchestrator.

Mirrors scripts/lib/log.sh and scripts/lib/perf.sh so the Python tools behave the
same way as the shell ones: everything is shown in the terminal and appended to a
per-run log under logs/<phase>/.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LOGS_ROOT = Path(os.environ.get("CSCA_LOG_ROOT", REPO_ROOT / "logs"))


# --------------------------------------------------------------------- logging


@dataclass
class Logger:
    """Tee stdout/stderr to a timestamped log file, like log.sh does for shell."""

    name: str
    phase: str
    _fh: object = field(default=None, repr=False)
    path: Path = field(init=False)

    def __post_init__(self) -> None:
        d = LOGS_ROOT / self.phase
        d.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
        self.path = d / f"{ts}_{self.name}_{os.getpid()}.log"
        self._fh = self.path.open("a", buffering=1)
        latest = d / "latest.log"
        try:
            if latest.is_symlink() or latest.exists():
                latest.unlink()
            latest.symlink_to(self.path.name)
        except OSError:
            pass
        self._header()
        self._t0 = time.time()

    # -- output ---------------------------------------------------------

    def _write(self, text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()
        self._fh.write(text)

    def out(self, msg: str = "") -> None:
        self._write(f"{msg}\n")

    def h(self, title: str) -> None:
        self.out()
        self.out(title)

    def kv(self, key: str, value: object) -> None:
        self.out(f"         {key}: {value}")

    def result(self, status: str, msg: str) -> None:
        self.out(f"  [{status}] {msg}")

    def _header(self) -> None:
        self.out(f"===== csca: {self.name} =====")
        self.out(f"phase      : {self.phase}")
        self.out(f"started    : {datetime.now().isoformat(timespec='seconds')}")
        self.out(f"host       : {os.uname().nodename}")
        self.out(f"user       : {os.environ.get('USER', '?')}")
        self.out(f"cwd        : {os.getcwd()}")
        self.out(f"kernel     : {os.uname().release}")
        self.out(f"command    : {' '.join(shlex.quote(a) for a in sys.argv)}")
        self.out(f"log file   : {self.path}")
        self.out("=" * 24)
        self.out()

    def footer(self, rc: int = 0) -> None:
        self.out()
        self.out("=" * 24)
        self.out(f"ended      : {datetime.now().isoformat(timespec='seconds')}")
        self.out(f"duration   : {time.time() - self._t0:.1f}s")
        self.out(f"exit code  : {rc}")
        self.out(f"log saved  : {self.path}")
        self.out("=" * 24)


# ----------------------------------------------------------------------- perf


def perf_candidates() -> list[str]:
    """Every perf binary worth trying, in priority order."""
    out = []
    if os.environ.get("CSCA_PERF"):
        out.append(os.environ["CSCA_PERF"])
    which = subprocess.run(["bash", "-lc", "command -v perf"],
                           capture_output=True, text=True).stdout.strip()
    if which:
        out.append(which)
    out.extend(sorted(glob.glob("/usr/lib/linux-tools-*/perf"), reverse=True))
    return out


def find_perf() -> str | None:
    """Return a perf binary that actually runs.

    Ubuntu's /usr/bin/perf is a dispatcher that exits 2 when linux-tools was built
    for a different kernel than the one booted, so existence proves nothing.
    """
    for p in perf_candidates():
        if not os.path.isfile(p) or not os.access(p, os.X_OK):
            continue
        try:
            r = subprocess.run([p, "--version"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0 and "perf version" in r.stdout:
            return p
    return None


def perf_version(perf: str) -> str:
    return subprocess.run([perf, "--version"], capture_output=True,
                          text=True).stdout.strip()


@dataclass
class CounterResult:
    event: str
    supported: bool
    ran_pct: float | None  # time_running/time_enabled; None if not applicable
    raw: str


def probe_event(perf: str, event: str, duration: float = 0.02) -> CounterResult:
    """Run one event alone and parse perf's verdict.

    perf stat exits 0 even for events the PMU does not have -- it prints
    "<not supported>". Availability must be parsed from the output, never taken
    from the exit code.
    """
    r = subprocess.run([perf, "stat", "-e", event, "--", "sleep", str(duration)],
                       capture_output=True, text=True, timeout=60)
    out = r.stdout + r.stderr
    if "<not supported>" in out:
        return CounterResult(event, False, None, out)
    return CounterResult(event, True, None, out)


def _pct_from_line(line: str) -> float | None:
    """Extract perf's trailing (NN.NN%) availability figure, if present."""
    if "(" not in line or "%" not in line:
        return None
    try:
        return float(line.rsplit("(", 1)[1].split("%", 1)[0])
    except (ValueError, IndexError):
        return None


def group_counts(perf: str, events: list[str], duration: float = 0.1) -> bool:
    """True if every event counts when requested as ONE scheduling group.

    A brace group is all-or-nothing: the kernel schedules every member together
    or none of them, so this is a direct test of whether the set fits the PMU.
    Output is parsed per line; perf exits 0 when the group did not count.
    """
    if not events:
        return True
    r = subprocess.run([perf, "stat", "-x,", "-e", "{" + ",".join(events) + "}",
                        "--", "sleep", str(duration)],
                       capture_output=True, text=True, timeout=120)
    lines = [l for l in (r.stdout + r.stderr).splitlines() if l.count(",") >= 3]
    counted = [l for l in lines if re.match(r"^\d", l)]
    return len(lines) == len(events) and len(counted) == len(events)


def fit_group(perf: str, events: list[str]) -> list[str]:
    """Greedily fit events into one group, in the order given.

    Each event is kept only if the group still counts with it added, so earlier
    (higher-ranked) events always win. This respects constraints a counter total
    cannot express: fixed-function counters (Intel cycles/instructions), and the
    two offcore-response MSRs that every Intel LLC-* generic event competes for.
    """
    fitted: list[str] = []
    for ev in events:
        if group_counts(perf, fitted + [ev]):
            fitted.append(ev)
    return fitted


def probe_group(perf: str, events: list[str], duration: float = 0.3) -> dict[str, float | None]:
    """Run all events together, ungrouped; return {requested_event: ran_pct}.

    The events are NOT a scheduling group, so the kernel multiplexes them and
    which ones get full time depends on its rotation, not on what fits. Use
    fit_group() for capacity; this is informational only.

    ran_pct is None when the counter produced no data at all -- perf reports that
    as "<not counted>" (never scheduled onto a counter) or "<not supported>" (not
    on this PMU). A partial percentage means the counter was multiplexed and its
    reading is a scaled estimate rather than a count.

    Keys are the event names AS REQUESTED. Normalising them would collide
    "branches" with "branch-instructions", which are the same architectural event
    but are requested separately here.
    """
    if not events:
        return {}

    r = subprocess.run([perf, "stat", "-e", ",".join(events), "--", "sleep", str(duration)],
                       capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr

    result: dict[str, float | None] = {}
    for line in out.splitlines():
        unsupported = "<not supported>" in line
        starved = "<not counted>" in line or unsupported
        for ev in events:
            if ev in result:
                continue
            # Match the event as a standalone token so "branches" cannot match
            # inside another event's name.
            if not re.search(rf"(?:^|\s){re.escape(ev)}(?:\s|$)", line):
                continue
            if starved:
                result[ev] = None
            else:
                pct = _pct_from_line(line)
                result[ev] = 100.0 if pct is None else pct

    for ev in events:
        result.setdefault(ev, None)
    return result


# ---------------------------------------------------------------------- shell


def sh(cmd: list[str], timeout: int = 30) -> str:
    """Run a command and return stripped stdout, empty string on any failure."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def read_text(path: str | Path) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def read_int(path: str | Path) -> int | None:
    t = read_text(path)
    try:
        return int(t)
    except ValueError:
        return None


def llc_groups() -> list[str]:
    """Distinct last-level-cache sharing groups, e.g. ['0-5', '6-11'].

    A single group means a unified LLC. More than one means the LLC is
    partitioned, which constrains where a victim and attacker may be placed.
    """
    groups = set()
    for p in glob.glob("/sys/devices/system/cpu/cpu*/cache/index3/shared_cpu_list"):
        t = read_text(p)
        if t:
            groups.add(t)
    return sorted(groups)
