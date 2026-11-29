"""anyscan-csv: list, sync, inspect and export XTOOL Anyscan+ live-data recordings.

  anyscan-csv                               open the app
  anyscan-csv sync [--watch] [--json]       copy new recordings from the phone (--watch: keep doing it)
  anyscan-csv list [--json] [--car TEXT]    recordings in the library, newest first
  anyscan-csv show NAME [--json] [--from S] [--to S] [-i ITEM]...
                                            details, per-item min/avg/max, hints (optionally for a time window)
  anyscan-csv stats NAME [--from S] [--to S] [-i ITEM]... [--json]
                                            per-item stats only
  anyscan-csv data NAME [-i ITEM]... [--from S] [--to S] [--every N] [--format table|csv|json]
                                            the samples themselves
  anyscan-csv compare A B [--json]          same items in two recordings, and the change
  anyscan-csv chart NAME [-o FILE.png] [-i ITEM]... [--dark]
  anyscan-csv export NAME... [-f clean|xlsx|original|summary|png|zip] [-o DIR] [-i ITEM]...
  anyscan-csv set NAME [--car TEXT] [--notes TEXT]
  anyscan-csv import FILE... [--car TEXT]
  anyscan-csv phone [--json]                what adb sees on the phone
  anyscan-csv reports [--json]              the PDF reports the Anyscan app saved (copied from the phone)
  anyscan-csv path                          the library folder

NAME: 'latest', 'latest~1' (the one before), a file name, a unique part of one ('09-10'), or a path.
ITEM: an index from `show`, an exact item name, part of one ('fuel adaption'), or a short name:
      o2, rpm, stft, ltft, trim, map, maf, coolant, iat, throttle, battery, speed, load, status.
--phase idle|raised|off: only samples in that engine phase (found from RPM).
S: seconds from the first sample (pauses included), as `show` and `data` print them.
"""

from __future__ import annotations

import argparse
import csv
import json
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
from .query import QueryError, compare, data, describe, pick_items, resolve, window
from .recording import fmt_duration, fmt_num, fmt_size, short_info

APP_ID = "io.github.lell0.AnyScanCSV"


def _find(lib: Library, name: str) -> Path:
    return resolve(lib, name)


def _json(obj) -> None:
    print(json.dumps(obj, indent=1, ensure_ascii=False, default=str))


def cmd_list(lib: Library, a) -> int:
    rows = lib.recordings()
    if a.car:
        rows = [r for r in rows if a.car.lower() in r[2].get("car", "").lower()]
    if a.json:
        _json([{"name": rec.name, "file": str(p), "car": info.get("car", ""), "notes": info.get("notes", ""),
                "start": rec.start.isoformat(timespec="seconds") if rec.start else None,
                "length_s": round(rec.active_s, 1), "samples": rec.samples, "rate_hz": round(rec.rate_hz, 2),
                "items": [it.label for it in rec.items], "source": info.get("source", "")} for p, rec, info in rows])
        return 0
    if not rows:
        print(f"no recordings in {lib.root}")
        return 0
    for p, rec, info in rows:
        when = f"{rec.start:%Y-%m-%d %H:%M}" if rec.start else "????-??-?? ??:??"
        car = info.get("car", "")
        print(f"{when}  {p.name:<28} {short_info(rec):<36} {fmt_size(p.stat().st_size):>9}  {car}")
    print(f"{len(rows)} recording(s) in {lib.root}")
    return 0


def _print_items(items: list[dict]) -> None:
    rows = [("#", "Item", "Unit", "n", "Min", "Avg", "Max", "SD")]
    for d in items:
        if d["n"]:
            rows.append((str(d["index"]), d["name"], d["unit"], str(d["n"]), f"{(d['min'] or 0.0):g}",
                         fmt_num(d["avg"], 3), f"{(d['max'] or 0.0):g}", fmt_num(d["sd"], 3)))
        else:
            rows.append((str(d["index"]), d["name"], d["unit"], "0", "-", ", ".join(f"{k}x{v}" for k, v in d.get("text_values", {}).items()) or "-", "-", "-"))
    w = [max(len(r[i]) for r in rows) for i in range(8)]
    for j, r in enumerate(rows):
        print("  ".join(c.ljust(w[i]) if i in (1, 2) else c.rjust(w[i]) for i, c in enumerate(r)).rstrip())


def cmd_show(lib: Library, a) -> int:
    p = _find(lib, a.name)
    d = describe(lib, p, a.from_s, a.to_s, a.items, a.phase)
    if a.json:
        _json(d)
        return 0
    print(f"{d['name']}" + (f" — {d['car']}" if d["car"] else ""))
    print(f"file:     {d['file']}")
    print(f"recorded: {d['start']} to {d['end']}")
    print(f"length:   {fmt_duration(d['length_s'])}" + (f" ({fmt_duration(d['span_s'])} incl. pauses at " + ", ".join(f"{x['at_s']}s for {x['length_s']}s" for x in d["pauses"]) + ")" if d["pauses"] else ""))
    print(f"samples:  {d['samples']} ({d['rate_hz']}/s)")
    if d["notes"]:
        print(f"notes:    {d['notes']}")
    if d.get("window"):
        w = d["window"]
        print(f"window:   {w['from_s']}..{w['to_s']} s -> {w['samples']} samples ({w['first_s']}..{w['last_s']} s)")
    if d["phases"]:
        print("phases:   " + ", ".join(f"{x['kind']} {x['from_s']:g}-{x['to_s']:g}s" for x in d["phases"] if x["kind"] != "transition"))
    print()
    _print_items(d["items"])
    if d["by_phase"] and not d.get("window"):
        kinds = list(d["by_phase"])
        print("\nby phase (avg, min-max):")
        rows = [["Item"] + [f"{k} ({d['by_phase'][k]['samples']})" for k in kinds]]
        for j, it in enumerate(d["items"]):
            row = [it["name"]]
            for k in kinds:
                x = d["by_phase"][k]["items"][j]
                row.append(f"{fmt_num(x['avg'], 2)} ({(x['min'] or 0.0):g}-{(x['max'] or 0.0):g})" if x["n"] else ", ".join(f"{t}x{c}" for t, c in x.get("text_values", {}).items()) or "-")
            rows.append(row)
        w = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        for r in rows:
            print("  ".join(c.ljust(w[i]) for i, c in enumerate(r)).rstrip())
    if d["hints"] and not d.get("window"):
        print("\nhints (simple rules, not a diagnosis):")
        for h in d["hints"]:
            print(f"  {h['level'].upper():5} {h['title']}: {h['detail']}")
    for w in d["warnings"]:
        print(f"note: {w}")
    return 0


def cmd_stats(lib: Library, a) -> int:
    p = _find(lib, a.name)
    d = describe(lib, p, a.from_s, a.to_s, a.items, a.phase)
    if a.json:
        _json({"name": d["name"], "window": d.get("window"), "items": d["items"]})
    else:
        _print_items(d["items"])
    return 0


def cmd_data(lib: Library, a) -> int:
    p = _find(lib, a.name)
    rec = lib.recording(p)
    items = pick_items(rec, a.items)
    rows = window(rec, a.from_s, a.to_s, a.phase)
    head, out = data(rec, items, rows, max(1, a.every))
    if a.limit:
        out = out[: a.limit]
    if a.format == "json":
        _json({"columns": head, "rows": out})
    elif a.format == "csv":
        w = csv.writer(sys.stdout, lineterminator="\n")
        w.writerow(head)
        w.writerows(["" if v is None else v for v in r] for r in out)
    else:
        cells = [head] + [["-" if v is None else (f"{v:g}" if isinstance(v, float) else str(v)) for v in r] for r in out]
        wd = [max(len(c[i]) for c in cells) for i in range(len(head))]
        for r in cells:
            print("  ".join(c.rjust(wd[i]) for i, c in enumerate(r)))
    return 0


def cmd_compare(lib: Library, a) -> int:
    d = compare(lib, _find(lib, a.a), _find(lib, a.b))
    if a.json:
        _json(d)
        return 0
    print(f"A: {d['a']['name']} {d['a']['car']} ({d['a']['start']})")
    print(f"B: {d['b']['name']} {d['b']['car']} ({d['b']['start']})")
    rows = [("Item", "Unit", "A avg", "B avg", "Change")]
    for r in d["items"]:
        if "avg_change" in r:
            pct = f" ({r['avg_change_pct']:+.1f}%)" if "avg_change_pct" in r else ""
            rows.append((r["name"], r["unit"], fmt_num(r["a"]["avg"], 3), fmt_num(r["b"]["avg"], 3), f"{r['avg_change']:+.3f}{pct}"))
    w = [max(len(x[i]) for x in rows) for i in range(5)]
    for x in rows:
        print("  ".join(c.ljust(w[i]) if i < 2 else c.rjust(w[i]) for i, c in enumerate(x)))
    if d["only_in_a"]:
        print("only in A: " + "; ".join(d["only_in_a"]))
    if d["only_in_b"]:
        print("only in B: " + "; ".join(d["only_in_b"]))
    return 0


def cmd_chart(lib: Library, a) -> int:
    from .chart import render_png
    p = _find(lib, a.name)
    rec = lib.recording(p)
    items = pick_items(rec, a.items)
    out = Path(a.out).expanduser() if a.out else Path.cwd() / f"{rec.name} chart.png"
    if out.suffix.lower() != ".png":
        raise QueryError(f"chart output must be a .png file, not {out.name!r}")
    if out.exists() and not a.force:
        raise QueryError(f"{out} exists (add --force to replace it)")
    car = lib.info(p.name).get("car", "")
    print(render_png(rec, out, items, title=(car + " · " if car else "") + rec.name, dark=a.dark))
    return 0


def cmd_set(lib: Library, a) -> int:
    p = _find(lib, a.name)
    fields = {}
    if a.car is not None:
        fields["car"] = a.car or None
    if a.notes is not None:
        fields["notes"] = a.notes or None
    if not fields:
        raise QueryError("nothing to set (use --car and/or --notes; an empty value clears it)")
    if "car" in fields:
        fields["car_source"] = "user" if fields["car"] else None
    lib.set_info(p.name, **fields)
    lib.remember_car(p.name, fields.get("car"))
    print(f"{p.name}: " + ", ".join(f"{k}={v!r}" for k, v in fields.items() if k != "car_source"))
    return 0


def cmd_reports(lib: Library, a) -> int:
    rows = lib.reports()
    if a.json:
        _json([{"file": str(p), "name": p.name, **info} for p, info in rows])
        return 0
    if not rows:
        print("no Anyscan reports yet (they're copied from the phone with the recordings)")
        return 0
    for p, info in rows:
        print(f"{(info.get('time') or '?')[:16].replace('T', ' ')}  {info.get('car', ''):<32} {info.get('vin', ''):<17}  {p}")
    return 0


def cmd_import(lib: Library, a) -> int:
    n = 0
    for f in a.files:
        dest = lib.import_file(Path(f).expanduser(), car=a.car or "")
        print(f"imported {dest}" if dest else f"already in the library: {f}")
        n += bool(dest)
    print(f"{n} new recording(s)")
    return 0


def cmd_export(lib: Library, a) -> int:
    out_dir = Path(a.out).expanduser() if a.out else Path.cwd()
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = [_find(lib, n) for n in a.names]
    def target(name: str) -> Path:
        t = out_dir / name
        if t.exists() and not a.force:
            raise QueryError(f"{t} exists (add --force to replace it)")
        return t
    if a.format == "zip":
        recs = [(lib.recording(p), lib.info(p.name).get("car", ""), lib.info(p.name).get("notes", "")) for p in paths]
        name = paths[0].stem + ".zip" if len(paths) == 1 else f"AnyScan recordings {time.strftime('%Y-%m-%d %H-%M')}.zip"
        print(write_zip(recs, target(name)))
        return 0
    jobs = [(p, lib.recording(p)) for p in paths]
    outs = [target(default_name(rec, a.format)) for _, rec in jobs]  # check all before writing any
    for (p, rec), out in zip(jobs, outs):
        info = lib.info(p.name)
        items = pick_items(rec, a.items) if a.items else None
        print(export(rec, a.format, out, info.get("car", ""), info.get("notes", ""), chart_items=items))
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
        if a.json:
            _json({"new": [str(p) for p in res.new], "new_reports": [str(p) for p in res.new_reports], "labelled": res.labelled,
                   "copied_to_phone": res.pushed, "errors": res.errors,
                   "devices": [{"serial": d.serial, "state": d.state, "model": d.model} for d in res.devices],
                   "recordings_on_phone": res.on_phone})
        else:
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


def cmd_phone(_lib, a) -> int:
    if not ph.adb_path():
        print("adb not found")
        return 1
    devs = ph.devices()
    out = []
    for d in devs:
        e = {"serial": d.serial, "state": d.state, "model": d.model, "anyscan": None, "recordings": []}
        if d.ready:
            try:
                r = ph.list_recordings(d.serial)
            except ph.PhoneError as err:
                e["error"] = str(err)
                r = None
            if r is not None:
                e["anyscan"] = True
                e["recordings"] = [{"name": f.name, "path": f.path, "size": f.size,
                                    "mtime": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(f.mtime))} for f in r[1]]
            elif "error" not in e:
                e["anyscan"] = False
        out.append(e)
    if a.json:
        _json(out)
        return 0 if devs else 1
    if not devs:
        print("no phone (USB debugging on? cable a data cable?)")
        return 1
    for e in out:
        print(f"{e['serial']}  {e['state']}  {e['model']}")
        if e.get("error"):
            print(f"  error: {e['error']}")
        elif e["anyscan"] is False:
            print(f"  no XTOOL app ({ph.APPS_GLOB})")
        elif e["anyscan"] and not e["recordings"]:
            print("  Anyscan installed, no recordings saved yet")
        for f in e["recordings"]:
            print(f"  {f['name']}  {fmt_size(f['size'])}  {f['mtime'].replace('T', ' ')[:16]}")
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
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def win(p):
        p.add_argument("--from", dest="from_s", type=float, help="start, seconds from the first sample")
        p.add_argument("--to", dest="to_s", type=float, help="end, seconds from the first sample")
        p.add_argument("--phase", choices=("idle", "raised", "off"), help="only samples in this engine phase (by RPM)")

    def items(p):
        p.add_argument("-i", "--item", dest="items", action="append", help="item index, name or part of a name (repeatable)")

    s = sub.add_parser("sync", help="copy new recordings from the phone")
    s.add_argument("--watch", action="store_true")
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("list", help="recordings in the library")
    s.add_argument("--json", action="store_true")
    s.add_argument("--car", help="only recordings whose car contains this")
    for name, hlp in (("show", "details, stats and hints"), ("stats", "per-item stats")):
        s = sub.add_parser(name, help=hlp)
        s.add_argument("name")
        s.add_argument("--json", action="store_true")
        win(s)
        items(s)
    s = sub.add_parser("data", help="the samples")
    s.add_argument("name")
    win(s)
    items(s)
    s.add_argument("--every", type=int, default=1, help="keep 1 sample in N")
    s.add_argument("--limit", type=int, help="at most this many rows")
    s.add_argument("--format", choices=("table", "csv", "json"), default="table")
    s = sub.add_parser("compare", help="two recordings side by side")
    s.add_argument("a")
    s.add_argument("b")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("chart", help="chart as a PNG")
    s.add_argument("name")
    s.add_argument("-o", "--out")
    s.add_argument("--dark", action="store_true")
    s.add_argument("--force", action="store_true", help="replace an existing file")
    items(s)
    s = sub.add_parser("export", help="save as readable CSV, Excel, summary, PNG, original or ZIP")
    s.add_argument("names", nargs="+")
    s.add_argument("-f", "--format", default="clean", choices=list(FORMATS) + ["zip"])
    s.add_argument("-o", "--out", help="folder (default: current folder)")
    s.add_argument("--force", action="store_true", help="replace existing files")
    items(s)
    s = sub.add_parser("set", help="set the car and/or notes of a recording")
    s.add_argument("name")
    s.add_argument("--car")
    s.add_argument("--notes")
    s = sub.add_parser("import", help="copy CSV recordings into the library")
    s.add_argument("files", nargs="+")
    s.add_argument("--car")
    sub.add_parser("import-carcheck", help="copy recordings from Car-Check runs")
    s = sub.add_parser("phone", help="what adb sees")
    s.add_argument("--json", action="store_true")
    sub.add_parser("path", help="print the library folder")
    s = sub.add_parser("reports", help="the PDF reports the Anyscan app saved (copied from the phone)")
    s.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    lib = Library(Path(a.library).expanduser() if a.library else None)
    if a.cmd == "path":
        print(lib.root)
        return 0
    if a.cmd == "import-carcheck":
        new = lib.import_carcheck()
        for p in new:
            print(f"imported {p}")
        print(f"{len(new)} new recording(s)")
        return 0
    cmds = {"sync": cmd_sync, "list": cmd_list, "show": cmd_show, "stats": cmd_stats, "data": cmd_data,
            "compare": cmd_compare, "chart": cmd_chart, "export": cmd_export, "set": cmd_set,
            "import": cmd_import, "phone": cmd_phone, "reports": cmd_reports}
    try:
        return cmds[a.cmd](lib, a)
    except QueryError as e:
        if getattr(a, "json", False):
            _json({"error": str(e)})
        else:
            print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
