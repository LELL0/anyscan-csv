# AnyScan CSV

**Get the live-data recordings out of the XTOOL Anyscan+ app and do something with them.**

AnyScan CSV is a GNOME desktop app (GTK 4 + libadwaita) for the CSV recordings the
[XTOOL Anyscan+](https://www.xtooltech.com/) OBD app saves on an Android phone. You plug in the
phone and every recording you saved is copied to your computer by itself. Then you can see
the details and simple hints, chart it, read the raw data, export it as a readable CSV, Excel,
text summary, picture or ZIP, and share it from the computer or straight from the phone.

![Overview](docs/screenshots/overview.png)

| Chart (hover to read every item) | Data |
|---|---|
| ![Chart](docs/screenshots/chart.png) | ![Data](docs/screenshots/data.png) |

![Chart, dark mode, with a pause](docs/screenshots/chart-dark.png)

> Not affiliated with XTOOL. "Anyscan" is XTOOL's product name; this app only reads the files it saves.

**Android:** the same app for the phone, as an APK. See [Android app](#android-app).

| List | Hints | Chart | Data |
|---|---|---|---|
| ![List](docs/screenshots/android-list.png) | ![Hints](docs/screenshots/android-hints.png) | ![Chart](docs/screenshots/android-chart.png) | ![Data](docs/screenshots/android-data.png) |

## Why

Anyscan+ saves each recording (Live Data › Custom › Data recording › Save) to
`Android/data/com.xtooltech.ANYMOBIL/files/Diagnosis/CSVRecords/`. Since Android 11, other
phone apps (file managers, WhatsApp, mail) are not allowed into `Android/data`, so on the phone
the files are hard to find, share or open. Inside, the timestamps are epoch milliseconds and the
headers look like `Item--unit`.

USB debugging (adb) can still read that folder. AnyScan CSV uses it to copy the recordings, then
makes them easy to read and send.

## Features

- **Automatic copy.** While a phone is plugged in, new recordings are copied to
  `~/Documents/AnyScan Recordings` within seconds, and a notification says so. A small background
  service can keep doing this when the app is closed. Every XTOOL app folder on the phone is
  checked (`com.xtooltech.*`, so other Anyscan variants work too). **The phone's app folder is
  only read: nothing there is changed or deleted.**
- **A copy on the phone.** Each new recording can also be put in the phone's `Download/AnyScan`
  folder (as the original CSV, a readable CSV or an Excel file), so the phone's own apps can open
  and share it.
- **All recordings in one list.** Grouped by day, showing car, time, length, number of items and
  notes. Search covers names, cars, item names and notes.
- **Details.** Start and end time, length (pauses shown apart), samples and samples per second,
  file size and where the recording came from. You can add a car and notes. Every item shows its
  min, average and max with a sparkline.
- **Engine phases.** Each recording is split into idle, above idle and engine off from RPM, and
  every item is compared idle vs above idle. A faulty O2 sensor or fuel trim often only shows
  at idle.
- **Car names by themselves.** The VIN the Anyscan app read in the same session (its VIN scans
  and saved reports) names the recording; this is checked against the make and never guessed
  between two cars.
- **Anyscan's own PDF reports** are copied with the recordings (Menu › Anyscan reports).
- **PDF report** of any recording (hints, idle vs above-idle table, chart), ready to send to a
  mechanic, plus a comparison with the previous recording of the same car.
- **Hints.** Simple rules of thumb (a reading aid, not a diagnosis):
  - fuel trims per item, plus the total short + long trim per bank (±5% good, ±5–10% watch,
    beyond ±10% check);
  - upstream O2 switching (below 0.3 V and above 0.6 V);
  - sensors that never change (not fitted or a placeholder);
  - charging voltage (13.2–14.8 V with the engine running);
  - idle steadiness;
  - coolant warm-up;
  - frozen live data;
  - the ECU's own fuel-system status (`CL-Fault`: it has found an O2-feedback fault);
  - a front O2 sensor dead at idle but switching above it (the P0134 pattern);
  - short-term trim stuck at its limit;
  - long-term trim reset to exactly 0.
- **Chart.** One lane per item, each on its own scale, on a shared time axis with the pauses cut
  out. Hovering reads every item at that moment, and you can pick the items to show.
- **Data.** The full table with the time of each sample.
- **Export** one recording or several (Ctrl/Shift + click):
  - **Readable CSV**: real date and time, elapsed seconds, `Item (unit)` headers, UTF-8 that Excel
    reads correctly;
  - **Excel (.xlsx)**: a Data sheet with real timestamps, and a Summary sheet with min, average,
    max and the hints;
  - **Original CSV**: as the app saved it;
  - **Summary (.txt)**: ready to paste into a chat;
  - **Chart (.png)**: high resolution;
  - **ZIP** with all of the above, one folder per recording.
- **Share**:
  - copy the file to the clipboard and paste it into Files, a chat or a mail;
  - drag a recording from the list into any window;
  - **Share from the phone…** puts the file on the phone and opens Android's share sheet there;
    you pick the app on the phone;
  - **Email…** opens a new mail with the CSV and Excel attached and the summary in the body;
  - open in a spreadsheet, or show in Files;
  - copy the summary as text.
- **Import** CSV files by hand (drag them in, or Menu › Import).
- **Remove** keeps a safety copy in `.anyscan/removed`, with Undo. A removed recording is never
  copied from the phone again.
- **CLI** for scripts: `sync`, `list`, `export`, `phone`.

## Install

### Debian 13, Ubuntu 24.04 or newer (.deb)

Download `anyscan-csv_<version>_all.deb` from the [latest release](https://github.com/LELL0/anyscan-csv/releases/latest), then:

```sh
sudo apt install ./anyscan-csv_*_all.deb
```

Open **AnyScan CSV** from the app grid. To keep copying while the app is closed, turn on
Preferences › *Keep copying in the background*.

### Any distro (from source)

Needs Python 3.10+, PyGObject with GTK 4 and libadwaita 1.5+, pycairo and adb:

```sh
# Debian/Ubuntu
sudo apt install python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-4.0 gir1.2-adw-1 adb libnotify-bin
# Fedora
sudo dnf install python3-gobject python3-cairo gtk4 libadwaita android-tools libnotify
# Arch
sudo pacman -S python-gobject python-cairo gtk4 libadwaita android-tools libnotify

git clone https://github.com/LELL0/anyscan-csv.git
cd anyscan-csv
bash install.sh               # launcher in ~/.local/bin, app-grid entry, icon, background service
# bash install.sh --no-service   (without the background service)
# bash install.sh --uninstall    (removes the app; your recordings stay)
```

`install.sh` links to the cloned folder, so a `git pull` updates the app.

## Android app

Download `anyscan-csv-<version>.apk` from the [latest release](https://github.com/LELL0/anyscan-csv/releases/latest)
and open it on the phone (allow "install unknown apps" for your browser or file manager when
Android asks). Android 10 or newer.

Android hides Anyscan's folder from other apps, so the app needs one of these to copy recordings
by itself:

- **Shizuku (recommended, no root).** Install [Shizuku](https://shizuku.rikka.app/) from the Play
  Store or [GitHub](https://github.com/RikkaApps/Shizuku/releases). Open it and start it with
  *Wireless debugging* (Shizuku walks you through it), or from a computer with adb. Then open
  AnyScan CSV › Settings › Shizuku › **Allow in Shizuku**. Shizuku must be started again after
  each reboot.
- **Root** (Magisk etc.): Settings › Root › **Check root** and grant it.
- **Neither:** import CSV files with **+**, or share them to *AnyScan CSV* from a file manager.

Through either way in, the app only lists and reads `Android/data/com.xtooltech.*/files/Diagnosis/CSVRecords`.
It checks every 15 s while open and about every 15 minutes in the background, notifies you of
each new recording, and can put a copy in `Download/AnyScan`.

## Phone setup for the desktop app (once)

1. **Developer options**: Settings › About phone › Software information › tap **Build number**
   seven times. On Pixel and most other phones it's Settings › About phone › Build number.
2. **USB debugging**: Settings › Developer options › turn on **USB debugging**.
3. Plug the phone in with a **data** cable and accept **Allow USB debugging** (tick *Always allow
   from this computer*).
4. Check it: `anyscan-csv phone` lists the phone and its recordings.

On Linux, adb usually needs no extra setup. If `adb devices` shows `no permissions`, install your
distro's `android-sdk-platform-tools-common` (Debian/Ubuntu) or `android-udev-rules` package.

## Recording in Anyscan+

Live Data › tick the items › **Custom** › **Data recording** › … › **Save** › confirm the name with
**OK**. The recording runs until that OK. Fewer items give more samples per second (with more
than about six items the app drops below ~2 samples/s).

Within a few seconds of the OK, the recording shows up in AnyScan CSV and, if that's turned on,
in `Download/AnyScan` on the phone.

## Command line

Every command takes `--json` where it makes sense, so scripts and AI assistants can use it.

```
anyscan-csv                               open the app
anyscan-csv sync [--watch] [--json]       copy new recordings from the phone now (--watch: keep doing it)
anyscan-csv list [--json] [--car TEXT]    recordings, newest first
anyscan-csv show NAME [--json] [--from S] [--to S] [--phase P] [-i ITEM]...   details, stats, phases, hints
anyscan-csv stats NAME [--from S] [--to S] [--phase idle|raised|off] [-i ITEM]... [--json]
anyscan-csv data NAME [-i ITEM]... [--from S] [--to S] [--phase P] [--every N] [--format table|csv|json]
anyscan-csv compare A B [--json]          the same items in two recordings, and the change
anyscan-csv chart NAME [-o FILE.png] [-i ITEM]... [--dark]
anyscan-csv export NAME... [-f pdf|clean|xlsx|original|summary|png|zip] [-o DIR] [-i ITEM]...
anyscan-csv reports [--json]              the PDF reports the Anyscan app saved
anyscan-csv set NAME [--car TEXT] [--notes TEXT]
anyscan-csv import FILE... [--car TEXT]
anyscan-csv phone [--json]                what adb sees on the phone
anyscan-csv path                          the library folder
anyscan-csv --version
```

- `NAME`: `latest`, `latest~1` (the one before), a file name, a unique part of one (`09-10`) or a
  path.
- `ITEM`: an index from `show`, an exact item name, part of one (`short term`), or a short name:
  `o2`, `rpm`, `stft`, `ltft`, `trim`, `map`, `maf`, `coolant`, `iat`, `throttle`, `battery`,
  `speed`, `load`, `status`. Repeat `-i` for several.
- `S`: seconds from the first sample, as `data` prints them.

Examples:

```sh
anyscan-csv show latest
anyscan-csv stats latest --phase idle -i o2 -i stft           # just while idling
anyscan-csv export latest -f pdf -o ~/Downloads                # report for a mechanic
anyscan-csv compare latest~1 latest                            # before / after a repair
anyscan-csv export latest -f xlsx -o ~/Downloads
```

## Use with Claude Code

`install.sh` also installs a [Claude Code](https://claude.com/claude-code) skill
(`claude/skills/anyscan-csv/SKILL.md`, copied to `~/.claude/skills/anyscan-csv`) when `~/.claude`
exists. Then you can just ask Claude Code, for example:

- "look at my last Anyscan recording, are the fuel trims OK?"
- "compare today's idle recording with last week's"
- "send the 23:11 recording as Excel to my Downloads"

Claude Code runs the tool's JSON commands, charts the data and reads the chart. With the `.deb`,
copy that file to `~/.claude/skills/anyscan-csv/SKILL.md` yourself.

## Where things are

| What | Where |
|---|---|
| Recordings | `~/Documents/AnyScan Recordings/*.csv` (set `ANYSCAN_LIB` to use another folder) |
| Car, notes, source of each file | `~/Documents/AnyScan Recordings/.anyscan/library.json` |
| Removed recordings | `~/Documents/AnyScan Recordings/.anyscan/removed/` |
| Settings | `~/.config/anyscan-csv/settings.json` |
| Background service | `anyscan-csv-sync.service` (`systemctl --user status anyscan-csv-sync`, `journalctl --user -u anyscan-csv-sync`) |
| Copies on the phone | `Download/AnyScan/` |

## Privacy

Everything stays on your computer and your phone. The app makes no network connections. It
talks only to the phone, over adb. On the phone it reads the XTOOL app folders and writes only
to `Download/AnyScan`, and only when you ask for it or turn on the automatic copy. A share only
happens when you pick the target yourself.

## Troubleshooting

- **"No phone"**: check the cable is a data cable, USB debugging is on, and run `adb devices`.
- **"unlock the phone and allow USB debugging"**: the phone shows a prompt; accept it.
- **"Anyscan isn't installed on it"**: no `com.xtooltech.*` app folder was found on the phone.
- **"no recordings saved in Anyscan yet"**: the app creates its `CSVRecords` folder with the first
  saved recording.
- **Share sheet shows "Just once / Always"**: pick **Just once**, otherwise Android will always
  send CSV files to that app.
- **A recording didn't come over**: it appears only after the OK in Anyscan's save dialog; the
  file must be at least a few seconds old.

## Development

```sh
python3 -m unittest discover -s tests -v    # offline tests with a fake adb (tests/fake_adb.py)
python3 tests/make_fixtures.py              # regenerate the synthetic recordings in tests/fixtures
bash scripts/build-release.sh               # dist/: .tar.gz, .deb, SHA256SUMS
cd android && ./gradlew testDebugUnitTest assembleDebug   # Android app (Kotlin, Jetpack Compose)
bash scripts/release-apk.sh                 # signed APK, attached to the release of the current version
```

The Android app (`android/`) is a Kotlin port of the same parser, rules and exports. Its tests
(`android/app/src/test`) read the same `tests/fixtures`. Shizuku access runs in
`FileService` (an AIDL user service running as the shell user), and it refuses any path outside
the XTOOL recording folders.

| Module | What it does |
|---|---|
| `anyscan_csv/recording.py` | parser, timing, pauses, stats |
| `anyscan_csv/hints.py` | rules |
| `anyscan_csv/exports.py` | readable CSV, xlsx (written by hand, no extra packages), summary, ZIP |
| `anyscan_csv/chart.py` | cairo chart used by the app and the PNG export |
| `anyscan_csv/phone.py` | adb |
| `anyscan_csv/library.py` | library and sync |
| `anyscan_csv/gui.py` | the app |
| `anyscan_csv/cli.py` | command line |

A release is built by pushing a tag `vX.Y.Z` that matches `__version__` in `anyscan_csv/__init__.py`.
GitHub Actions then runs the tests, builds the `.deb` and `.tar.gz`, and publishes them with the
`CHANGELOG.md` notes. `scripts/release-apk.sh` then adds the signed APK. The signing key stays on
the maintainer's computer.

Tested on Debian 13 (GNOME 48, libadwaita 1.7); phone side with Anyscan+ 2.4 on Android 14. The Android app was tested on an
Android 15 emulator: import, hints, chart, data, exports and sharing. The Shizuku and root paths have not been tested on a device yet.

## License

MIT
