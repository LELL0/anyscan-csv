"""Read an Anyscan+ live-data recording (the CSV the app saves) and work out its details.

The app writes a header ",Item--unit,Item--unit,..." and one row per sample that starts with
the time in epoch milliseconds. Short rows (fewer values than items) happen when a recording
is paused or stopped mid-sample.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

NAME_RE = re.compile(r"^(?P<make>.+?)_(?P<y>\d{2})-(?P<m>\d{2})-(?P<d>\d{2}) (?P<H>\d{2})-(?P<M>\d{2})-(?P<S>\d{2})$")
# A gap this many times the usual sample interval (and at least PAUSE_MIN_S) counts as a pause.
PAUSE_FACTOR = 8
PAUSE_MIN_S = 3.0


@dataclass
class Item:
    index: int
    name: str
    unit: str
    raw: list[str] = field(default_factory=list)       # as written, "" when missing
    values: list[float | None] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.name} ({self.unit})" if self.unit else self.name

    @property
    def numbers(self) -> list[float]:
        return [v for v in self.values if v is not None]

    @property
    def text_values(self) -> list[str]:
        return [r for r, v in zip(self.raw, self.values) if v is None and r != ""]

    def stats(self, rows: list[int] | None = None) -> dict:
        """min/avg/max/... over all samples, or only over the sample indexes in rows."""
        if rows is None:
            vals, raws = self.values, self.raw
        else:
            vals, raws = [self.values[i] for i in rows], [self.raw[i] for i in rows]
        nums = [v for v in vals if v is not None]
        if not nums:
            texts = Counter(r for r, v in zip(raws, vals) if v is None and r != "")
            return {"n": 0, "texts": texts.most_common(5)}
        avg = sum(nums) / len(nums)
        var = sum((x - avg) ** 2 for x in nums) / len(nums)
        return {
            "n": len(nums),
            "min": min(nums),
            "max": max(nums),
            "avg": avg,
            "sd": math.sqrt(var),
            "first": nums[0],
            "last": nums[-1],
            "constant": min(nums) == max(nums),
            "decimals": max((len(r.split(".")[1]) if "." in r else 0) for r in raws if r) if any(raws) else 0,
        }


@dataclass
class Pause:
    at_s: float       # elapsed time (from the first sample) where the pause starts
    length_s: float


@dataclass
class Recording:
    path: Path
    items: list[Item]
    times_ms: list[int]
    short_rows: int = 0
    long_rows: int = 0
    bad_rows: int = 0
    header_merged: bool = False

    # -- names and dates -------------------------------------------------------------------
    @property
    def name(self) -> str:
        return self.path.stem

    @property
    def make(self) -> str:
        m = NAME_RE.match(self.name)
        if m:
            return m["make"]
        return self.name.split("_")[0] if "_" in self.name else ""

    @property
    def named_time(self) -> datetime | None:
        m = NAME_RE.match(self.name)
        if not m:
            return None
        try:
            return datetime(2000 + int(m["y"]), int(m["m"]), int(m["d"]), int(m["H"]), int(m["M"]), int(m["S"]))
        except ValueError:
            return None

    @property
    def start(self) -> datetime | None:
        if self.times_ms:
            return datetime.fromtimestamp(self.times_ms[0] / 1000)
        return self.named_time

    @property
    def end(self) -> datetime | None:
        if self.times_ms:
            return datetime.fromtimestamp(self.times_ms[-1] / 1000)
        return None

    # -- timing -----------------------------------------------------------------------------
    @property
    def samples(self) -> int:
        return len(self.times_ms)

    @property
    def elapsed(self) -> list[float]:
        if not self.times_ms:
            return []
        t0 = self.times_ms[0]
        return [(t - t0) / 1000 for t in self.times_ms]

    @property
    def span_s(self) -> float:
        return (self.times_ms[-1] - self.times_ms[0]) / 1000 if len(self.times_ms) > 1 else 0.0

    @property
    def usual_interval_s(self) -> float:
        gaps = sorted((b - a) / 1000 for a, b in zip(self.times_ms, self.times_ms[1:]) if b > a)
        return gaps[len(gaps) // 2] if gaps else 0.0

    @property
    def pauses(self) -> list[Pause]:
        usual = self.usual_interval_s
        limit = max(PAUSE_MIN_S, usual * PAUSE_FACTOR)
        el = self.elapsed
        return [Pause(a, b - a) for a, b in zip(el, el[1:]) if b - a > limit]

    @property
    def active_s(self) -> float:
        return self.span_s - sum(p.length_s for p in self.pauses)

    @property
    def rate_hz(self) -> float:
        a = self.active_s
        return (self.samples - 1) / a if a > 0 and self.samples > 1 else 0.0

    def active_axis(self) -> list[float]:
        """Elapsed time with the pauses cut out (for charts)."""
        out, cut, prev = [], 0.0, None
        usual = self.usual_interval_s
        limit = max(PAUSE_MIN_S, usual * PAUSE_FACTOR)
        for t in self.elapsed:
            if prev is not None and t - prev > limit:
                cut += (t - prev) - usual
            out.append(t - cut)
            prev = t
        return out

    def item(self, name_or_index) -> Item | None:
        if isinstance(name_or_index, int):
            return self.items[name_or_index] if 0 <= name_or_index < len(self.items) else None
        for it in self.items:
            if it.name == name_or_index:
                return it
        return None

    @property
    def warnings(self) -> list[str]:
        w = []
        if self.short_rows:
            w.append(f"{self.short_rows} sample(s) missing some values (pause or stop mid-sample)")
        if self.long_rows:
            w.append(f"{self.long_rows} row(s) had more values than items; extra values ignored")
        if self.bad_rows:
            w.append(f"{self.bad_rows} line(s) without a valid time were skipped")
        if self.header_merged:
            w.append("an item name contains a comma; columns were matched by their '--unit' part")
        return w


def _split_header(line: str) -> tuple[list[str], bool]:
    """Item columns of the header. Joins pieces of a name that held a comma."""
    tokens = line.split(",")[1:]
    plain = tokens
    merged, buf = [], None
    for t in tokens:
        buf = t if buf is None else buf + "," + t
        if "--" in buf:
            merged.append(buf)
            buf = None
    if buf is not None:
        merged.append(buf)
    return (merged, len(merged) != len(plain)) if merged else (plain, False)


def _number(s: str) -> float | None:
    s = s.strip()
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def parse(path: str | Path) -> Recording:
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = [ln.rstrip("\r") for ln in text.split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return Recording(path, [], [])
    cols, merged = _split_header(lines[0])
    plain_cols = lines[0].split(",")[1:]
    rows = [ln.split(",") for ln in lines[1:] if ln.strip()]
    # If the merged header doesn't fit the rows but the plain split does, trust the plain split.
    if merged and rows:
        widths = Counter(len(r) - 1 for r in rows).most_common(1)[0][0]
        if widths == len(plain_cols) and widths != len(cols):
            cols, merged = plain_cols, False
    items = []
    for i, c in enumerate(cols):
        name, sep, unit = c.rpartition("--")
        if not sep:
            name, unit = c, ""
        items.append(Item(i, name.strip(), unit.strip()))
    rec = Recording(path, items, [], header_merged=merged)
    n = len(items)
    for r in rows:
        try:
            t = int(r[0].strip())
        except ValueError:
            rec.bad_rows += 1
            continue
        vals = r[1:]
        if len(vals) > n:
            rec.long_rows += 1
            vals = vals[:n]
        vals = vals + [""] * (n - len(vals))
        if any(not v.strip() for v in vals):
            rec.short_rows += 1
        rec.times_ms.append(t)
        for it, v in zip(items, vals):
            v = v.strip()
            it.raw.append(v)
            it.values.append(_number(v))
    return rec


# ------------------------------------------------------------------------------------------
# Formatting helpers


def fmt_duration(s: float) -> str:
    s = int(round(s))
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min {s} s" if s else f"{m} min"
    h, m = divmod(m, 60)
    return f"{h} h {m} min"


def fmt_num(v: float | None, decimals: int = 2) -> str:
    if v is None:
        return "-"
    if decimals <= 0:
        return f"{v:.0f}"
    return f"{v:.{decimals}f}"


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def short_info(rec: Recording) -> str:
    parts = [fmt_duration(rec.active_s), f"{len(rec.items)} item" + ("s" if len(rec.items) != 1 else ""), f"{rec.samples} samples"]
    return " · ".join(parts)
