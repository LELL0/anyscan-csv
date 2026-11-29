"""Talk to the phone over adb. Read-only on the app's folder: list and pull recordings.
The only writes are copies into the phone's Download folder (and, on request, opening the
phone's share sheet for such a copy). Nothing is ever tapped."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass

APP_PKG = "com.xtooltech.ANYMOBIL"          # Anyscan+; com.xtooltech.XtoolAnyscan is another variant
APPS_GLOB = "/sdcard/Android/data/com.xtooltech.*"
REC_SUBDIR = "files/Diagnosis/CSVRecords"
REC_DIR = f"/sdcard/Android/data/{APP_PKG}/{REC_SUBDIR}"
PHONE_EXPORT_DIR = "/sdcard/Download/AnyScan"


class PhoneError(Exception):
    pass


@dataclass
class Device:
    serial: str
    state: str          # device / unauthorized / offline ...
    model: str = ""

    @property
    def ready(self) -> bool:
        return self.state == "device"

    @property
    def label(self) -> str:
        return (self.model.replace("_", " ") or self.serial) if self.ready else f"{self.model or self.serial} ({self.state})"


@dataclass
class RemoteFile:
    path: str
    size: int
    mtime: int

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


def adb_path() -> str | None:
    a = os.environ.get("ADB")
    if a:
        return a
    return shutil.which("adb")


def _run(args: list[str], timeout: float = 20, check: bool = True) -> str:
    adb = adb_path()
    if not adb:
        raise PhoneError("adb is not installed (sudo apt install adb)")
    try:
        p = subprocess.run([adb, *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise PhoneError(f"adb {' '.join(args[:3])} timed out") from None
    if check and p.returncode != 0:
        raise PhoneError((p.stderr or p.stdout).strip() or f"adb exited {p.returncode}")
    return p.stdout.replace("\r\n", "\n")


def devices() -> list[Device]:
    if not adb_path():
        return []
    try:
        out = _run(["devices", "-l"], timeout=10)
    except PhoneError:
        return []
    devs = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2 or parts[0].startswith("*"):
            continue
        model = next((p.split(":", 1)[1] for p in parts[2:] if p.startswith("model:")), "")
        devs.append(Device(parts[0], parts[1], model))
    return devs


def shell(serial: str, script: str, timeout: float = 20, check: bool = True) -> str:
    return _run(["-s", serial, "shell", script], timeout=timeout, check=check)


COMPANION_PKG = "io.github.lell0.anyscancsv"


def has_companion_app(serial: str) -> bool:
    """True when the AnyScan CSV Android app is installed: it makes its own Download/AnyScan copies."""
    out = shell(serial, f"pm path {COMPANION_PKG}", check=False, timeout=10)
    return "package:" in out


@dataclass
class Extras:
    vin_logs: list[RemoteFile]   # Diagnosis/traces/LXH_VINSCAN-*/*.log (plain text, "VIN=...")
    reports: list[RemoteFile]    # Diagnosis/Reports/*.pdf (reports the app saved)


def list_extras(serial: str) -> Extras:
    script = (f"for a in {APPS_GLOB}; do [ -d \"$a\" ] || continue; "
              "for f in \"$a\"/files/Diagnosis/traces/LXH_VINSCAN-*/*.log; do [ -f \"$f\" ] && [ ! -L \"$f\" ] && echo \"V $(stat -c '%s %Y' \"$f\") $f\"; done; "
              "for f in \"$a\"/files/Diagnosis/Reports/*.pdf; do [ -f \"$f\" ] && [ ! -L \"$f\" ] && echo \"R $(stat -c '%s %Y' \"$f\") $f\"; done; done; echo END")
    out = shell(serial, script, timeout=25)
    ex = Extras([], [])
    for line in out.splitlines():
        m = re.match(r"^([VR]) (\d+) (\d+) (/.+)$", line)
        if m:
            (ex.vin_logs if m[1] == "V" else ex.reports).append(RemoteFile(m[4], int(m[2]), int(m[3])))
    return ex


def list_recordings(serial: str) -> tuple[int, list[RemoteFile]] | None:
    """(phone time, recordings) from every XTOOL app on the phone (Anyscan+ and its variants),
    or None when none of them is installed. An app that hasn't saved a recording yet has no
    CSVRecords folder: that's an empty list, not None."""
    script = ("echo NOW $(date +%s); found=0; "
              f"for a in {APPS_GLOB}; do [ -d \"$a\" ] || continue; found=1; d=\"$a/{REC_SUBDIR}\"; "
              "[ -d \"$d\" ] || continue; "
              "for f in \"$d\"/*.csv; do [ -f \"$f\" ] && stat -c '%s %Y %n' \"$f\"; done; done; "
              "[ $found = 1 ] || echo NODIR; echo END")
    out = shell(serial, script, timeout=25)
    now, files, ended = 0, [], False
    for line in out.splitlines():
        if line.startswith("NOW "):
            try:
                now = int(line.split()[1])
            except (IndexError, ValueError):
                pass
        elif line == "NODIR":
            return None
        elif line == "END":
            ended = True
        else:
            m = re.match(r"^(\d+) (\d+) (/.+)$", line)
            if m:
                files.append(RemoteFile(m[3], int(m[1]), int(m[2])))
    if not ended:
        raise PhoneError("the phone stopped answering while listing recordings")
    return now, files


def pull(serial: str, remote: str, local: str) -> None:
    _run(["-s", serial, "pull", remote, local], timeout=120)
    if not os.path.exists(local):
        raise PhoneError(f"pull of {remote} produced no file")


def push_to_downloads(serial: str, local: str, name: str | None = None, folder: str = PHONE_EXPORT_DIR) -> str:
    """Copy a file into the phone's Download folder so the phone's own apps can open and share it."""
    name = name or os.path.basename(local)
    remote = f"{folder}/{name}"
    shell(serial, f"mkdir -p {shlex.quote(folder)}")
    _run(["-s", serial, "push", local, remote], timeout=120)
    media_scan(serial, remote)
    return remote


def media_scan(serial: str, remote: str) -> None:
    """Ask Android to index a new file so it shows in Files/Gallery and in app pickers right away."""
    uri = "file://" + remote.replace("/sdcard/", "/storage/emulated/0/")
    shell(serial, f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d {shlex.quote(uri)}", check=False, timeout=15)


def _content_uri(serial: str, remote: str) -> str | None:
    real = remote.replace("/sdcard/", "/storage/emulated/0/")
    where = shlex.quote(f"_data='{real}'")
    out = shell(serial, f"content query --uri content://media/external/file --projection _id --where {where}", check=False, timeout=15)
    m = re.search(r"_id=(\d+)", out)
    return f"content://media/external/file/{m[1]}" if m else None


MIME = {".csv": "text/csv", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".txt": "text/plain", ".png": "image/png", ".zip": "application/zip"}


def open_share_sheet(serial: str, remote: str) -> None:
    """Open Android's share sheet on the phone with this (Download-folder) file attached.
    The person picks the app on the phone; nothing is sent from here."""
    uri = None
    for _ in range(4):
        uri = _content_uri(serial, remote)
        if uri:
            break
        media_scan(serial, remote)
        time.sleep(1)
    if not uri:
        raise PhoneError("the phone hasn't indexed the copied file yet; try again in a few seconds")
    mime = MIME.get(os.path.splitext(remote)[1].lower(), "*/*")
    out = shell(serial, " ".join([
        "am", "start", "-a", "android.intent.action.SEND", "-t", shlex.quote(mime),
        "--eu", "android.intent.extra.STREAM", shlex.quote(uri),
        "--grant-read-uri-permission",
    ]), check=False, timeout=15)
    if "Error" in out:
        raise PhoneError(out.strip().splitlines()[-1])


def wake_hint(serial: str) -> bool:
    """True when the phone's screen is on (the share sheet is only useful then)."""
    out = shell(serial, "dumpsys power | grep -m1 'mWakefulness='", check=False, timeout=10)
    return "Awake" in out
