#!/usr/bin/env python3
"""A stand-in for adb in tests. The phone's /sdcard is $FAKE_DIR/sdcard; shell scripts run in the
local sh with /sdcard mapped there. Android-only commands (am, content, dumpsys) are faked.
$FAKE_DIR/devices holds the `adb devices -l` body (default: one ready phone). Every call is logged."""
import os
import shutil
import subprocess
import sys

D = os.environ["FAKE_DIR"]
SD = os.path.join(D, "sdcard")
args = sys.argv[1:]
with open(os.path.join(D, "calls.log"), "a") as f:
    f.write(" ".join(args) + "\n")


def mapped(p):
    return p.replace("/sdcard/", SD + "/").replace("/storage/emulated/0/", SD + "/")


if args[:1] == ["devices"]:
    body = "FAKE1          device usb:1-1 product:x model:Fake_Phone device:x transport_id:1\n"
    try:
        body = open(os.path.join(D, "devices")).read()
    except OSError:
        pass
    sys.stdout.write("List of devices attached\n" + body + "\n")
    sys.exit(0)
if args[:1] == ["-s"]:
    args = args[2:]
cmd = args[0]
if cmd == "pull":
    src = mapped(args[1])
    if not os.path.exists(src):
        sys.stderr.write(f"adb: error: failed to stat remote object '{args[1]}': No such file or directory\n")
        sys.exit(1)
    shutil.copy(src, args[2])
elif cmd == "push":
    dst = mapped(args[2])
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy(args[1], dst)
elif cmd == "shell":
    script = " ".join(args[1:])
    if script.startswith("am start"):
        print("Starting: Intent { act=android.intent.action.SEND }")
    elif script.startswith("am broadcast"):
        print("Broadcast completed: result=0")
    elif script.startswith("content query"):
        print("Row: 0 _id=4242")
    elif script.startswith("pm path"):
        if os.path.exists(os.path.join(D, "companion")):
            print("package:/data/app/io.github.lell0.anyscancsv/base.apk")
    elif script.startswith("dumpsys power"):
        print("  mWakefulness=Awake")
    else:
        r = subprocess.run(["sh", "-c", mapped(script)], capture_output=True, text=True)
        out = r.stdout.replace(SD + "/", "/sdcard/")
        sys.stdout.write(out)
        sys.exit(r.returncode)
