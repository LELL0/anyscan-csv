"""The local library: a plain folder of recordings plus a small JSON file with what we know about
each one (car, notes, where it came from). Also the phone sync: pull every recording the phone has
that the library hasn't seen yet."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import phone as ph
from .recording import Recording, parse

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "anyscan-csv"
# Optional: runs of the car-check Claude skill (recordings in <run>/files, car names in cars/VIN.md).
CARCHECK_DIR = Path(os.environ.get("ANYSCAN_CARCHECK_DIR") or Path.home() / "Desktop" / "Car-Check" / "car-checks")
DEFAULTS = {
    "auto_sync": True,          # pull new recordings whenever a phone is connected
    "poll_s": 10,
    "copy_to_phone": True,      # also put a copy in the phone's Download/AnyScan folder
    "phone_format": "original",  # original | clean | xlsx
    "notify": True,
    "default_car": "",
}
VIN_RE = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b")


def default_root() -> Path:
    env = os.environ.get("ANYSCAN_LIB")
    if env:
        return Path(env).expanduser()
    return Path.home() / "Documents" / "AnyScan Recordings"


def load_settings() -> dict:
    s = dict(DEFAULTS)
    try:
        s.update(json.loads((CONFIG_DIR / "settings.json").read_text()))
    except (OSError, ValueError):
        pass
    return s


def save_settings(s: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_DIR / "settings.json.part"
    tmp.write_text(json.dumps(s, indent=2))
    tmp.replace(CONFIG_DIR / "settings.json")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class SyncResult:
    new: list[Path] = field(default_factory=list)
    devices: list[ph.Device] = field(default_factory=list)
    on_phone: dict[str, int] = field(default_factory=dict)   # serial -> recordings in the app folder (None = no app folder)
    pushed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    new_reports: list[Path] = field(default_factory=list)
    labelled: list[str] = field(default_factory=list)


class Library:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else default_root()
        self.meta_dir = self.root / ".anyscan"
        self.removed_dir = self.meta_dir / "removed"
        self.meta_path = self.meta_dir / "library.json"
        self.reports_dir = self.root / "Anyscan reports"
        self._cache: dict[str, tuple[tuple[int, int], Recording]] = {}
        self.ensure()

    def ensure(self) -> None:
        self.removed_dir.mkdir(parents=True, exist_ok=True)
        (self.meta_dir / "partial").mkdir(exist_ok=True)

    # -- locking + metadata ------------------------------------------------------------------
    @contextmanager
    def lock(self):
        self.ensure()
        with open(self.meta_dir / "lock", "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def meta(self) -> dict:
        try:
            m = json.loads(self.meta_path.read_text())
        except (OSError, ValueError):
            m = {}
        m.setdefault("files", {})
        m.setdefault("seen", {})
        m.setdefault("vin_scans", {})   # phone key -> {"time": iso, "vin": ...}
        m.setdefault("reports", {})     # file name -> {"vin", "car", "time", "remote_path"}
        m.setdefault("vin_names", {})   # VIN -> car name (from reports, Car-Check, or the user)
        return m

    def _save(self, m: dict) -> None:
        tmp = self.meta_path.with_name("library.json.part")
        tmp.write_text(json.dumps(m, indent=1, ensure_ascii=False))
        tmp.replace(self.meta_path)

    def info(self, name: str) -> dict:
        return self.meta()["files"].get(name, {})

    def set_info(self, name: str, **fields) -> None:
        with self.lock():
            m = self.meta()
            e = m["files"].setdefault(name, {})
            for k, v in fields.items():
                if v is None:
                    e.pop(k, None)
                else:
                    e[k] = v
            self._save(m)

    # -- files ---------------------------------------------------------------------------------
    def files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return sorted((p for p in self.root.iterdir() if p.suffix.lower() == ".csv" and p.is_file() and not p.name.startswith(".")),
                      key=lambda p: p.name)

    def recording(self, path: Path) -> Recording:
        st = path.stat()
        key = (st.st_mtime_ns, st.st_size)
        hit = self._cache.get(str(path))
        if hit and hit[0] == key:
            return hit[1]
        rec = parse(path)
        self._cache[str(path)] = (key, rec)
        return rec

    def recordings(self) -> list[tuple[Path, Recording, dict]]:
        m = self.meta()["files"]
        out = []
        for p in self.files():
            try:
                rec = self.recording(p)
            except OSError:
                continue
            out.append((p, rec, m.get(p.name, {})))
        out.sort(key=lambda t: t[1].start or datetime.fromtimestamp(t[0].stat().st_mtime), reverse=True)
        return out

    def _known_shas(self, m: dict) -> dict[str, str]:
        shas = {}
        for p in self.files():
            e = m["files"].setdefault(p.name, {})
            if not e.get("sha256") or e.get("size") != p.stat().st_size:
                e["sha256"] = sha256(p)
                e["size"] = p.stat().st_size
            shas[e["sha256"]] = p.name
        return shas

    def _free_name(self, name: str) -> Path:
        dest = self.root / name
        stem, suf = os.path.splitext(name)
        n = 2
        while dest.exists() or (self.removed_dir / dest.name).exists():
            dest = self.root / f"{stem} ({n}){suf}"
            n += 1
        return dest

    def _add(self, m: dict, src: Path, name: str, info: dict, move: bool = False) -> tuple[Path | None, str]:
        """Copy (or move) src into the library unless the same content is already there.
        Returns (new path or None, library name holding that content)."""
        name = _safe_file_name(name)
        digest = sha256(src)
        shas = self._known_shas(m)
        if digest in shas:
            if move:
                src.unlink(missing_ok=True)
            return None, shas[digest]
        removed = next((k for k, e in m["files"].items() if e.get("removed") and e.get("sha256") == digest), None)
        if removed:
            if move:
                src.unlink(missing_ok=True)
            return None, removed
        dest = self._free_name(name)
        tmp = self.meta_dir / "partial" / (dest.name + ".part")
        if move:
            shutil.move(str(src), tmp)
        else:
            shutil.copy2(src, tmp)
        tmp.replace(dest)
        e = m["files"].setdefault(dest.name, {})
        e.update(info)
        e["sha256"] = digest
        e["size"] = dest.stat().st_size
        e["added_at"] = datetime.now().isoformat(timespec="seconds")
        return dest, dest.name

    def import_file(self, src: Path, car: str = "", source: str = "import", extra: dict | None = None) -> Path | None:
        src = Path(src)
        with self.lock():
            m = self.meta()
            info = {"source": source, "original_path": str(src)}
            if car:
                info["car"] = car
            info.update(extra or {})
            dest, _ = self._add(m, src, src.name, info)
            self._save(m)
        return dest

    # -- removing (kept in .anyscan/removed so it can come back) ---------------------------------
    def remove(self, name: str) -> None:
        with self.lock():
            m = self.meta()
            src = self.root / name
            if src.exists():
                shutil.move(str(src), self.removed_dir / name)
            e = m["files"].setdefault(name, {})
            e["removed"] = datetime.now().isoformat(timespec="seconds")
            self._save(m)

    def restore(self, name: str) -> Path | None:
        with self.lock():
            m = self.meta()
            src = self.removed_dir / name
            if not src.exists():
                return None
            dest = self.root / name
            if dest.exists():
                return None
            shutil.move(str(src), dest)
            m["files"].setdefault(name, {}).pop("removed", None)
            self._save(m)
            return dest

    def removed(self) -> list[str]:
        return sorted(p.name for p in self.removed_dir.glob("*.csv"))

    # -- cars ----------------------------------------------------------------------------------
    def known_cars(self) -> list[str]:
        cars = {e["car"] for e in self.meta()["files"].values() if e.get("car")}
        cars.update(carcheck_cars().values())
        s = load_settings().get("default_car")
        if s:
            cars.add(s)
        return sorted(cars, key=str.lower)

    # -- Car-Check runs --------------------------------------------------------------------------
    def import_carcheck(self, root: Path = CARCHECK_DIR) -> list[Path]:
        new = []
        if not root.is_dir():
            return new
        cars = carcheck_cars(root)
        for run in sorted(p for p in root.iterdir() if p.is_dir() and (p / "files").is_dir()):
            car = ""
            vin = _run_vin(run)
            if vin:
                car = cars.get(vin, vin)
            for f in sorted((run / "files").glob("*.csv")):
                try:
                    with f.open(encoding="utf-8-sig", errors="replace") as fh:
                        head = fh.readline()
                except OSError:
                    continue
                if not head.startswith(",") or "--" not in head:
                    continue  # not an app recording
                extra = {"carcheck_run": run.name}
                if vin:
                    extra["vin"] = vin
                p = self.import_file(f, car=car, source="car-check", extra=extra)
                if p:
                    new.append(p)
        return new

    # -- phone sync -------------------------------------------------------------------------------
    def sync(self, settings: dict | None = None, push=True) -> SyncResult:
        settings = settings or load_settings()
        res = SyncResult()
        res.devices = ph.devices()
        for d in res.devices:
            if not d.ready:
                continue
            try:
                listed = ph.list_recordings(d.serial)
            except ph.PhoneError as e:
                res.errors.append(f"{d.label}: {e}")
                continue
            if listed is None:
                continue
            now, files = listed
            res.on_phone[d.serial] = len(files)
            # The Android app makes its own Download/AnyScan copies; don't add a second set.
            push_here = push and settings.get("copy_to_phone") and not ph.has_companion_app(d.serial)
            for rf in files:
                key = f"{d.serial}|{rf.path}|{rf.size}"
                if key in self.meta()["seen"]:
                    continue
                if now and now - rf.mtime < 4:
                    continue  # still being written: next round
                part = self.meta_dir / "partial" / f"{d.serial}-{int(time.time() * 1000)}.csv"
                try:
                    ph.pull(d.serial, rf.path, str(part))
                    if part.stat().st_size != rf.size:
                        raise ph.PhoneError(f"{rf.name}: got {part.stat().st_size} bytes, the phone lists {rf.size}")
                except (ph.PhoneError, OSError) as e:
                    part.unlink(missing_ok=True)
                    res.errors.append(f"{d.label}: {e}")
                    continue
                with self.lock():
                    m = self.meta()
                    info = {"source": "phone", "serial": d.serial, "phone": d.label, "remote_path": rf.path,
                            "phone_mtime": rf.mtime, "pulled_at": datetime.now().isoformat(timespec="seconds")}
                    if settings.get("default_car"):
                        info["car"] = settings["default_car"]
                    dest, held = self._add(m, part, rf.name, info, move=True)
                    m["seen"][key] = held
                    self._save(m)
                if dest:
                    res.new.append(dest)
                    if push_here:
                        try:
                            res.pushed.append(self.copy_to_phone(d.serial, dest, settings.get("phone_format", "original")))
                        except (ph.PhoneError, OSError) as e:
                            res.errors.append(f"copy to phone Download: {e}")
            try:
                self._sync_extras(d, res)
            except (ph.PhoneError, OSError) as e:
                res.errors.append(f"{d.label}: VIN scans/reports: {e}")
        res.labelled = self.auto_label()
        return res

    # -- VIN scans and the app's PDF reports ------------------------------------------------------
    def _sync_extras(self, d, res: SyncResult) -> None:
        ex = ph.list_extras(d.serial)
        for rf in ex.vin_logs:
            key = f"{d.serial}|{rf.path}|{rf.size}"
            if key in self.meta()["vin_scans"]:
                continue
            part = self.meta_dir / "partial" / f"vin-{int(time.time() * 1000)}.log"
            ph.pull(d.serial, rf.path, str(part))
            text = part.read_text(encoding="latin-1", errors="replace")
            part.unlink(missing_ok=True)
            m = re.search(r"VIN=([A-HJ-NPR-Z0-9]{17})", text)
            t = _name_time(rf.name)
            with self.lock():
                meta = self.meta()
                meta["vin_scans"][key] = {"time": t.isoformat() if t else None, "vin": m[1] if m else None}
                self._save(meta)
        for rf in ex.reports:
            name = _safe_report_name(rf.name)
            with self.lock():
                known = self.meta()["reports"].get(name)
            if known and known.get("size") == rf.size:
                continue
            self.reports_dir.mkdir(exist_ok=True)
            part = self.meta_dir / "partial" / f"report-{int(time.time() * 1000)}.pdf"
            ph.pull(d.serial, rf.path, str(part))
            dest = self.reports_dir / name
            shutil.move(str(part), dest)
            info = {"size": rf.size, "remote_path": rf.path, "pulled_at": datetime.now().isoformat(timespec="seconds")}
            info.update(report_info(name))
            with self.lock():
                meta = self.meta()
                meta["reports"][name] = info
                if info.get("vin") and info.get("car"):
                    meta["vin_names"].setdefault(info["vin"], info["car"])
                self._save(meta)
            res.new_reports.append(dest)

    def reports(self) -> list[tuple[Path, dict]]:
        m = self.meta()["reports"]
        if not self.reports_dir.is_dir():
            return []
        rows = [(p, m.get(p.name, report_info(p.name))) for p in self.reports_dir.glob("*.pdf")]
        return sorted(rows, key=lambda r: r[1].get("time") or "", reverse=True)

    def vin_events(self) -> list[tuple[datetime, str]]:
        """(time, VIN) of every VIN read seen: the app's VIN scans and its saved reports."""
        m = self.meta()
        ev = []
        for e in m["vin_scans"].values():
            if e.get("vin") and e.get("time"):
                ev.append((datetime.fromisoformat(e["time"]), e["vin"]))
        for e in m["reports"].values():
            if e.get("vin") and e.get("time"):
                ev.append((datetime.fromisoformat(e["time"]), e["vin"]))
        return sorted(ev)

    def car_name(self, vin: str) -> str:
        from .analysis import vin_label
        names = dict(carcheck_cars())
        names.update(self.meta()["vin_names"])
        return names.get(vin) or vin_label(vin)

    def auto_label(self, before_min: float = 45, after_min: float = 15) -> list[str]:
        """Give recordings without a car the VIN the app read in the same session: a VIN scan or
        report from up to 45 min before to 15 min after the recording started, and only when the
        recording's make (KIA_, TOYOTA_...) doesn't contradict the VIN."""
        from datetime import timedelta
        from .analysis import make_matches
        events = self.vin_events()
        if not events:
            return []
        done = []
        for p, rec, info in self.recordings():
            if info.get("car") or info.get("vin") or not rec.start:
                continue
            near = [(abs((t - rec.start).total_seconds()), v) for t, v in events
                    if rec.start - timedelta(minutes=before_min) <= t <= rec.start + timedelta(minutes=after_min)]
            vins = {v for _, v in near if make_matches(rec.make, v)}
            if len(vins) != 1:
                continue  # none, or two different cars in the window: don't guess
            vin = vins.pop()
            self.set_info(p.name, vin=vin, car=self.car_name(vin), car_source="vin-scan")
            done.append(p.name)
        # Recordings in the middle of a session whose other recordings all name the same car.
        rows = self.recordings()
        for p, rec, info in rows:
            if info.get("car") or not rec.start:
                continue
            cars = {i2.get("car") for p2, r2, i2 in rows if p2 != p and i2.get("car") and i2.get("car_source") != "same-session"
                    and r2.start and abs((r2.start - rec.start).total_seconds()) <= 30 * 60 and r2.make == rec.make}
            if len(cars) == 1:
                self.set_info(p.name, car=cars.pop(), car_source="same-session")
                done.append(p.name)
        return done

    def remember_car(self, name: str, car: str | None) -> None:
        """When the user names the car of a recording that has a VIN, use that name for the VIN."""
        info = self.info(name)
        vin = info.get("vin")
        if not vin or not car:
            return
        with self.lock():
            m = self.meta()
            m["vin_names"][vin] = car
            for k, e in m["files"].items():
                if e.get("vin") == vin and e.get("car_source") == "vin-scan":
                    e["car"] = car
            self._save(m)

    def copy_to_phone(self, serial: str, path: Path, fmt: str = "original") -> str:
        """Put a recording (as-is, readable CSV or Excel) into the phone's Download/AnyScan folder."""
        from .exports import default_name, export
        import tempfile
        rec = self.recording(path)
        e = self.info(path.name)
        if fmt == "original":
            return ph.push_to_downloads(serial, str(path))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / default_name(rec, fmt)
            export(rec, fmt, out, e.get("car", ""), e.get("notes", ""))
            return ph.push_to_downloads(serial, str(out))


REPORT_RE = re.compile(r"^(?P<year>\d{4})_(?P<make>[^_]+)_(?P<model>.+)_(?P<vin>[A-HJ-NPR-Z0-9]{17})_Report_(?P<date>\d{4}-\d{2}-\d{2}) (?P<time>\d{6})\.pdf$")


def report_info(name: str) -> dict:
    """What an Anyscan report's file name says: '2014_KIA_Rio_<VIN>_Report_2026-08-21 121342.pdf'."""
    m = REPORT_RE.match(name)
    if not m:
        # the other app's naming: "<label you typed><yyyymmddhhmm>.pdf"
        m2 = re.match(r"^(?P<label>.+?)(?P<ts>20\d{10})\.pdf$", name)
        if not m2:
            return {}
        try:
            t = datetime.strptime(m2["ts"], "%Y%m%d%H%M")
        except ValueError:
            return {}
        from .analysis import vin_make
        v = re.search(r"[A-HJ-NPR-Z0-9]{17}", m2["label"])
        vin = v[0] if v and vin_make(v[0]) else None  # only a VIN whose maker code we know, not a model code
        return {"car": m2["label"], "time": t.isoformat(), **({"vin": vin} if vin else {})}
    make = m["make"].title() if m["make"].isupper() else m["make"]
    t = datetime.strptime(f"{m['date']} {m['time']}", "%Y-%m-%d %H%M%S")
    return {"vin": m["vin"], "car": f"{make} {m['model']} {m['year']}".replace("  ", " "), "time": t.isoformat(), "year": int(m["year"])}


def _name_time(name: str):
    m = re.match(r"^(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})\.log$", name)
    if not m:
        return None
    try:
        return datetime(2000 + int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6]))
    except ValueError:
        return None


def _safe_report_name(name: str) -> str:
    from .exports import safe_name
    n = safe_name(name)
    return n if n.lower().endswith(".pdf") else n + ".pdf"


def _safe_file_name(name: str) -> str:
    from .exports import safe_name
    n = safe_name(name)
    return n if n.lower().endswith(".csv") else n + ".csv"


def carcheck_cars(root: Path = CARCHECK_DIR) -> dict[str, str]:
    """VIN -> short car name from Car-Check's cars/VIN.md files."""
    out = {}
    d = root / "cars"
    if not d.is_dir():
        return out
    for f in d.glob("*.md"):
        try:
            first = f.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        except (OSError, IndexError):
            continue
        title = first.lstrip("# ").split(",")[0].strip()
        if title:
            out[f.stem] = title
    return out


def _run_vin(run: Path) -> str | None:
    for name in ("report.md", "progress.md"):
        try:
            vins = list(dict.fromkeys(VIN_RE.findall((run / name).read_text(encoding="utf-8", errors="replace"))))
        except OSError:
            continue
        if name == "report.md" and vins:
            return vins[0]
        if len(vins) == 1:
            return vins[0]
    return None
