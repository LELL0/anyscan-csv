"""Questions asked from the command line (and by scripts or AI assistants): find a recording,
describe it, slice it by time and item, compare two. Everything returns plain dicts/lists that
turn into JSON as they are."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from .analysis import PHASE_NAMES, phase_rows, phases, synonyms
from .hints import hints
from .library import Library
from .recording import Recording


class QueryError(Exception):
    pass


def resolve(lib: Library, name: str) -> Path:
    """A recording by path, file name, stem, unique part of the name, or 'latest' / 'latest~N'
    (newest first, by recording time)."""
    m = re.fullmatch(r"latest(?:~(\d+))?", name.strip().lower())
    if m:
        rows = lib.recordings()
        k = int(m[1] or 0)
        if k >= len(rows):
            raise QueryError(f"only {len(rows)} recording(s) in the library")
        return rows[k][0]
    p = Path(name).expanduser()
    if p.is_file():
        return p
    files = lib.files()
    for f in files:
        if f.name == name or f.stem == name:
            return f
    hits = [f for f in files if name.lower() in f.name.lower()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise QueryError(f"{len(hits)} recordings match {name!r}: " + ", ".join(f.stem for f in hits[:8]))
    raise QueryError(f"no recording matches {name!r} (try: anyscan-csv list)")


def pick_items(rec: Recording, specs: list[str] | None) -> list[int]:
    """Item indexes from specs: an index ('0'), an exact name, or a case-insensitive part of a
    name ('rpm', 'fuel adaption'). No specs = every item."""
    if not specs:
        return list(range(len(rec.items)))
    out: list[int] = []
    for spec in specs:
        spec = spec.strip()
        if spec.isdigit() and int(spec) < len(rec.items):
            idx = [int(spec)]
        else:
            exact = [it.index for it in rec.items if it.name.lower() == spec.lower()]
            idx = exact or [it.index for it in rec.items if spec.lower() in it.label.lower()]
            if not idx:  # o2 -> oxygen, rpm -> engine speed, stft, ltft, map, ...
                idx = [it.index for it in rec.items if any(w in it.label.lower() for w in synonyms(spec))]
        if not idx:
            raise QueryError(f"no item matches {spec!r}; items: " + "; ".join(f"{it.index}={it.name}" for it in rec.items))
        out += [i for i in idx if i not in out]
    return out


def window(rec: Recording, from_s: float | None = None, to_s: float | None = None, phase: str | None = None) -> list[int]:
    """Sample indexes whose elapsed time (s from the first sample, pauses included) is in [from, to],
    and, with phase, only those in that engine phase (idle, raised, off)."""
    lo = -1e18 if from_s is None else from_s
    hi = 1e18 if to_s is None else to_s
    rows = [i for i, t in enumerate(rec.elapsed) if lo <= t <= hi]
    if phase:
        if phase not in PHASE_NAMES:
            raise QueryError(f"phase must be one of {', '.join(PHASE_NAMES)}")
        keep = set(phase_rows(rec, phase))
        rows = [i for i in rows if i in keep]
    return rows


def _r(v, nd=4):
    return round(v, nd) if isinstance(v, float) else v


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="milliseconds") if dt else None


def item_summary(rec: Recording, idx: int, rows: list[int] | None = None) -> dict:
    it = rec.items[idx]
    s = it.stats(rows)
    d = {"index": idx, "name": it.name, "unit": it.unit, "n": s["n"]}
    if s["n"]:
        d.update({k: _r(s[k]) for k in ("min", "avg", "max", "sd", "first", "last")})
        d["constant"] = s["constant"]
    else:
        d["text_values"] = dict(s["texts"])
    return d


def describe(lib: Library, path: Path, from_s=None, to_s=None, items: list[str] | None = None, phase: str | None = None) -> dict:
    rec = lib.recording(path)
    info = lib.info(path.name)
    rows = window(rec, from_s, to_s, phase) if (from_s is not None or to_s is not None or phase) else None
    idx = pick_items(rec, items)
    d = {
        "name": rec.name,
        "file": str(path),
        "car": info.get("car", ""),
        "notes": info.get("notes", ""),
        "source": {k: info[k] for k in ("source", "phone", "serial", "remote_path", "pulled_at", "carcheck_run", "vin") if k in info},
        "make": rec.make,
        "start": _iso(rec.start),
        "end": _iso(rec.end),
        "length_s": _r(rec.active_s, 2),
        "span_s": _r(rec.span_s, 2),
        "samples": rec.samples,
        "rate_hz": _r(rec.rate_hz, 2),
        "pauses": [{"at_s": _r(p.at_s, 2), "length_s": _r(p.length_s, 2)} for p in rec.pauses],
        "items": [item_summary(rec, i, rows) for i in idx],
        "hints": [{"level": h.level, "title": h.title, "detail": h.detail, "items": list(h.items)} for h in hints(rec)],
        "phases": [{"kind": p.kind, "from_s": _r(p.from_s, 2), "to_s": _r(p.to_s, 2), "samples": len(p.rows), "rpm_avg": _r(p.rpm_avg, 0)} for p in phases(rec)],
        "by_phase": by_phase(rec, idx),
        "warnings": rec.warnings,
    }
    if rows is not None:
        el = rec.elapsed
        d["window"] = {"from_s": from_s, "to_s": to_s, "phase": phase, "samples": len(rows),
                       "first_s": _r(el[rows[0]], 3) if rows else None, "last_s": _r(el[rows[-1]], 3) if rows else None}
    return d


def by_phase(rec: Recording, idx: list[int] | None = None) -> dict:
    """Per-item stats for each engine phase that has samples (idle / raised / off)."""
    out = {}
    for kind in ("idle", "raised", "off"):
        rows = phase_rows(rec, kind)
        if len(rows) >= 3:
            out[kind] = {"samples": len(rows), "items": [item_summary(rec, i, rows) for i in (idx if idx is not None else range(len(rec.items)))]}
    return out if len(out) > 1 else {}


def data(rec: Recording, items: list[int], rows: list[int], every: int = 1) -> tuple[list[str], list[list]]:
    """Header + rows: time, elapsed seconds, then the picked items (numbers where they parse)."""
    head = ["time", "elapsed_s"] + [rec.items[i].label for i in items]
    el = rec.elapsed
    out = []
    for k, r in enumerate(rows):
        if every > 1 and k % every:
            continue
        t = datetime.fromtimestamp(rec.times_ms[r] / 1000).strftime("%H:%M:%S.") + f"{rec.times_ms[r] % 1000:03d}"
        vals = []
        for i in items:
            v = rec.items[i].values[r]
            vals.append(v if v is not None else (rec.items[i].raw[r] or None))
        out.append([t, round(el[r], 3)] + vals)
    return head, out


def compare(lib: Library, a: Path, b: Path) -> dict:
    """Items present in both recordings (matched by name), with each one's stats and the change from a to b."""
    ra, rb = lib.recording(a), lib.recording(b)
    by_name = {it.name.lower(): it for it in rb.items}
    rows = []
    for it in ra.items:
        other = by_name.get(it.name.lower())
        if not other:
            continue
        sa, sb = item_summary(ra, it.index), item_summary(rb, other.index)
        row = {"name": it.name, "unit": it.unit, "a": sa, "b": sb}
        if sa["n"] and sb["n"]:
            row["avg_change"] = _r(sb["avg"] - sa["avg"])
            if sa["avg"]:
                row["avg_change_pct"] = _r((sb["avg"] - sa["avg"]) / abs(sa["avg"]) * 100, 1)
        rows.append(row)
    only_a = [it.name for it in ra.items if it.name.lower() not in by_name]
    names_a = {it.name.lower() for it in ra.items}
    only_b = [it.name for it in rb.items if it.name.lower() not in names_a]
    return {"a": {"name": ra.name, "start": _iso(ra.start), "car": lib.info(a.name).get("car", "")},
            "b": {"name": rb.name, "start": _iso(rb.start), "car": lib.info(b.name).get("car", "")},
            "items": rows, "only_in_a": only_a, "only_in_b": only_b}
