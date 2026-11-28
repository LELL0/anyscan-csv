"""anyscan-csv: list, sync and export Anyscan+ live-data recordings.

  anyscan-csv                     open the app
  anyscan-csv sync [--watch]      pull new recordings from the phone (--watch: keep doing it)
  anyscan-csv list                recordings in the library
  anyscan-csv export NAME [-f clean|xlsx|summary|png|original|zip] [-o DIR]
  anyscan-csv import-carcheck     copy recordings from ~/Desktop/Car-Check runs into the library
  anyscan-csv phone               what adb sees
"""

from __future__ import annotations

import argparse
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import phone as ph
from .exports import FORMATS, default_name, export, write_zip
from .library import Library, load_settings
from .recording import fmt_duration, fmt_size, short_info

APP_ID = "io.github.lell0.AnyScanCSV"


def _find(lib: Library, name: str) -> Path:
    p = Path(name).expanduser()
    if p.is_file():
        return p
    for f in lib.files():
        if f.name == name or f.stem == name:
            return f
    hits = [f for f in lib.files() if name.lower() in f.name.lower()]
    if len(hits) == 1:
        return hits[0]
    raise SystemExit(f"no single recording matches {name!r}" + (f" ({len(hits)} do)" if hits else ""))


def cmd_list(lib: Library, _a) -> int:
    rows = lib.recordings()
    if not rows:
        print(f"no recordings in {lib.root}")
        return 0
    for p, rec, info in rows:
        when = f"{rec.start:%Y-%m-%d %H:%M}" if rec.start else "????-??-?? ??:??"
        car = info.get("car", "")
        print(f"{when}  {p.name:<28} {short_info(rec):<36} {fmt_size(p.stat().st_size):>9}  {car}")
    print(f"{len(rows)} recording(s) in {lib.root}")
    return 0


def cmd_export(lib: Library, a) -> int:
    out_dir = Path(a.out).expanduser() if a.out else Path.cwd()
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = [_find(lib, n) for n in a.names]
    if a.format == "zip":
        recs = [(lib.recording(p), lib.info(p.name).get("car", ""), lib.info(p.name).get("notes", "")) for p in paths]
        name = paths[0].stem + ".zip" if len(paths) == 1 else f"AnyScan recordings {time.strftime('%Y-%m-%d %H-%M')}.zip"
        print(write_zip(recs, out_dir / name))
        return 0
    for p in paths:
        rec = lib.recording(p)
        info = lib.info(p.name)
        print(export(rec, a.format, out_dir / default_name(rec, a.format), info.get("car", ""), info.get("notes", "")))
    return 0


def _app_running() -> bool:
    if not shutil.which("gdbus"):
        return False
    try:
        out = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus", "--object-path", "/org/freedesktop/DBus",
                              "--method", "org.freedesktop.DBus.NameHasOwner", APP_ID], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "true" in out


def _notify(title: str, body: str, open_name: str | None = None) -> None:
    if not shutil.which("notify-send"):
        return
    args = ["notify-send", "-a", "AnyScan CSV", "-i", APP_ID, title, body]
    if open_name:
        args[1:1] = ["--action=open=Open", "--wait"]

        def wait():
            try:
                r = subprocess.run(args, capture_output=True, text=True, timeout=3600)
            except (OSError, subprocess.TimeoutExpired):
                return
            if r.stdout.strip() == "open":
                subprocess.Popen([sys.executable, "-m", "anyscan_csv", "--show", open_name],
                                 cwd=str(Path(__file__).resolve().parent.parent), start_new_session=True)
        threading.Thread(target=wait, daemon=True).start()
    else:
        subprocess.run(args, timeout=10, check=False)


def _report(res, quiet: bool) -> None:
    for e in res.errors:
        print(f"error: {e}", file=sys.stderr, flush=True)
    for p in res.new:
        print(f"new: {p}", flush=True)
    for r in res.pushed:
        print(f"copied to phone: {r}", flush=True)
    if not quiet and not res.new:
        ready = [d for d in res.devices if d.ready]
        if not res.devices:
            print("no phone connected (adb devices is empty)", flush=True)
        elif not ready:
            print("phone not ready: " + ", ".join(d.label for d in res.devices) + " (accept the USB debugging prompt)", flush=True)
        elif not res.on_phone:
            print("phone connected, but Anyscan is not installed on it", flush=True)
        else:
            print("up to date: " + ", ".join(f"{n} recording(s) on {s}" for s, n in res.on_phone.items()), flush=True)


def _notify_new(lib: Library, res) -> None:
    """Desktop notification for new recordings, unless the app is open (it shows its own)."""
    if not res.new or _app_running():
        return
    extra = " · copied to phone Download/AnyScan" if res.pushed else ""
    if len(res.new) == 1:
        p = res.new[0]
        _notify("New AnyScan recording", f"{p.stem} · {short_info(lib.recording(p))}{extra}", p.name)
    else:
        _notify(f"{len(res.new)} new AnyScan recordings", ", ".join(p.stem for p in res.new[:4]) + extra, res.new[0].name)


def cmd_sync(lib: Library, a) -> int:
    if not a.watch:
        res = lib.sync()
        _report(res, a.quiet)
        return 1 if res.errors and not res.new else 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"watching for new recordings (library {lib.root})", flush=True)
    last_state = None
    while True:
        s = load_settings()
        if s.get("auto_sync", True):
            try:
                res = lib.sync(s)
            except Exception as e:  # keep the watcher alive; say what went wrong
                print(f"error: {e}", file=sys.stderr, flush=True)
                res = None
            if res is not None:
                state = (tuple((d.serial, d.state) for d in res.devices), tuple(sorted(res.on_phone.items())))
                _report(res, state == last_state)
                last_state = state
                if s.get("notify", True):
                    _notify_new(lib, res)
        time.sleep(max(3, int(s.get("poll_s", 10))))


def cmd_phone(_lib, _a) -> int:
    devs = ph.devices()
    if not ph.adb_path():
        print("adb not found")
        return 1
    if not devs:
        print("no phone (USB debugging on? cable a data cable?)")
        return 1
    for d in devs:
        print(f"{d.serial}  {d.state}  {d.model}")
        if d.ready:
            try:
                r = ph.list_recordings(d.serial)
            except ph.PhoneError as e:
                print(f"  error: {e}")
                continue
            if r is None:
                print(f"  no XTOOL app ({ph.APPS_GLOB})")
            elif not r[1]:
                print("  Anyscan installed, no recordings saved yet")
            else:
                for f in r[1]:
                    print(f"  {f.name}  {fmt_size(f.size)}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(f.mtime))}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] in (["--version"], ["-V"]):
        from . import __version__
        print(f"anyscan-csv {__version__}")
        return 0
    if not argv or argv[0] in ("--show", "gui") or argv[0].startswith("--gapplication"):
        from .gui import run
        return run(argv)
    ap = argparse.ArgumentParser(prog="anyscan-csv", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--library", help="library folder (default ~/Documents/AnyScan Recordings)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync")
    s.add_argument("--watch", action="store_true")
    s.add_argument("--quiet", action="store_true")
    sub.add_parser("list")
    e = sub.add_parser("export")
    e.add_argument("names", nargs="+")
    e.add_argument("-f", "--format", default="clean", choices=list(FORMATS) + ["zip"])
    e.add_argument("-o", "--out")
    sub.add_parser("import-carcheck")
    sub.add_parser("phone")
    a = ap.parse_args(argv)
    lib = Library(Path(a.library).expanduser() if a.library else None)
    if a.cmd == "import-carcheck":
        new = lib.import_carcheck()
        for p in new:
            print(f"imported {p}")
        print(f"{len(new)} new recording(s)")
        return 0
    return {"sync": cmd_sync, "list": cmd_list, "export": cmd_export, "phone": cmd_phone}[a.cmd](lib, a)


if __name__ == "__main__":
    sys.exit(main())
