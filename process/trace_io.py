"""Read and write perfcollect traces.

A trace is a pair of files: a fixed-width binary of samples and a JSON header that
names the counters in column order. The binary is deliberately unreadable on its
own, so nothing here will open a file without its header -- a trace read with the
wrong column order would produce plausible, wrong features, which is the most
dangerous kind of bug this project could have.

Record layout (little-endian), as written by collector/perfcollect.c:

    offset 0   u64  t_ns        CLOCK_MONOTONIC when the group was read
    offset 8   u64  enabled     group time_enabled, ns
    offset 16  u64  running     group time_running, ns
    offset 24  u64  values[n]   per-counter delta since the previous sample

    record_size = 24 + 8*n
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from pathlib import Path

REC_FIXED = 24


class TraceError(Exception):
    pass


def _sum(x) -> float:
    """Sum a column that may be a numpy array or a plain list.

    numpy's .sum() is orders of magnitude faster than sum() over 1.2 million
    elements, so prefer it when the column came from the fast reader.
    """
    method = getattr(x, "sum", None)
    return float(method()) if callable(method) else float(sum(x))


@dataclass
class Trace:
    """One recording, already checked for internal consistency."""

    path: Path
    header: dict
    t_ns: list[int]
    enabled: list[int]
    running: list[int]
    values: list[list[int]]  # values[sample][event]

    @property
    def events(self) -> list[str]:
        return list(self.header["events"])

    @property
    def n_events(self) -> int:
        return int(self.header["n_events"])

    @property
    def n_samples(self) -> int:
        return len(self.t_ns)

    def column(self, event: str):
        """Every sample's value for one counter, in sample order."""
        try:
            i = self.events.index(event)
        except ValueError:
            raise TraceError(f"{event!r} is not in this trace; it has {self.events}") from None
        if getattr(self.values, "ndim", 0) == 2:
            return self.values[:, i]
        return [row[i] for row in self.values]

    def totals(self) -> dict[str, int]:
        return {e: int(_sum(self.column(e))) for e in self.events}

    def intervals_ns(self):
        """Measured gap between consecutive samples.

        This is the sampling jitter, as a property of the data rather than an
        assumption about it. The thesis measures inference latency against the
        sampling budget, and the budget is only meaningful beside this.
        """
        if getattr(self.t_ns, "ndim", 0) == 1:
            return self.t_ns[1:] - self.t_ns[:-1]
        return [b - a for a, b in zip(self.t_ns, self.t_ns[1:])]

    def availability(self) -> dict[str, float]:
        """Fraction of the recording each counter was actually scheduled for.

        Below 1.0 the counter was multiplexed and its values are scaled
        estimates; near zero it was never scheduled and its values are noise.
        """
        if len(self.t_ns) == 0:
            return {e: 0.0 for e in self.events}
        en = _sum(self.enabled)
        run = _sum(self.running)
        return {e: (run / en if en else 0.0) for e in self.events}


def read_trace(binary_path: str | Path) -> Trace:
    """Load a trace, validating its header against the file it describes."""
    binary_path = Path(binary_path)
    header_path = binary_path.with_suffix(binary_path.suffix + ".json")
    if not header_path.exists():
        raise TraceError(
            f"no header at {header_path}. The binary is unreadable without it: "
            "it does not record which column is which counter."
        )

    header = json.loads(header_path.read_text())
    if header.get("schema_version") != 1:
        raise TraceError(f"unsupported schema_version {header.get('schema_version')!r}")

    n = int(header["n_events"])
    events = header["events"]
    if len(events) != n:
        raise TraceError(f"header is inconsistent: {n} columns but {len(events)} names")

    rec_size = int(header["record_size"])
    expected = REC_FIXED + 8 * n
    if rec_size != expected:
        raise TraceError(
            f"header says record_size={rec_size}, layout implies {expected}"
        )
    if header.get("endianness") != "little":
        raise TraceError(f"unsupported endianness {header.get('endianness')!r}")

    raw = binary_path.read_bytes()
    if len(raw) % rec_size:
        raise TraceError(
            f"{binary_path} is {len(raw)} bytes, not a multiple of {rec_size}. "
            "A truncated trace cannot be repaired; the session is incomplete."
        )

    n_samples = len(raw) // rec_size

    # Records are fixed-width little-endian u64 with no padding, so the whole file
    # is one flat array. Reading it that way matters at this size: a 60 s session
    # is 1.2 million records, and a per-record unpack loop takes seconds where this
    # takes milliseconds.
    try:
        import numpy as np
        arr = np.frombuffer(raw, dtype="<u8").reshape(n_samples, 3 + n)
        return Trace(binary_path, header, arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3:])
    except ImportError:
        pass

    fmt = "<" + "Q" * (3 + n)
    t_ns: list[int] = []
    enabled: list[int] = []
    running: list[int] = []
    values: list[list[int]] = []
    for i in range(n_samples):
        fields = struct.unpack_from(fmt, raw, i * rec_size)
        t_ns.append(fields[0])
        enabled.append(fields[1])
        running.append(fields[2])
        values.append(list(fields[3:]))

    return Trace(binary_path, header, t_ns, enabled, running, values)


def write_trace(path: str | Path, header: dict, rows: list[list[int]]) -> None:
    """Write a trace in the same format, for round-trip tests."""
    path = Path(path)
    n = int(header["n_events"])
    rec_size = REC_FIXED + 8 * n
    with path.open("wb") as fh:
        for r in rows:
            if len(r) != 3 + n:
                raise TraceError(f"row has {len(r)} fields, expected {3 + n}")
            fh.write(struct.pack("<" + "Q" * (3 + n), *r))
    header = dict(header, record_size=rec_size, samples=len(rows))
    path.with_suffix(path.suffix + ".json").write_text(json.dumps(header, indent=2))
