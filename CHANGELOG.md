# Changelog

## 1.2.1 - 2026-11-29

Security fixes, desktop and Android:
- The Readable CSV export puts an apostrophe in front of any text cell that starts with `=`, `+`,
  `-`, `@`, a tab or CR, so a crafted recording can't run a formula in a spreadsheet. Numbers
  such as `-3.5` are unchanged.
- ZIP folder names and imported file names are cleaned: no `..`, path separators or control
  characters.
- Android: the Shizuku reader checks the real path (symlinks resolved) before reading, and so
  does the root reader. The phone listing skips symlinks.

## 1.2.0 - 2026-11-29

- **Android app (APK).** It lists, charts, exports and shares recordings on the phone itself:
  - It copies new recordings from Anyscan's hidden folder by itself, through
    [Shizuku](https://shizuku.rikka.app/) (no root) or root. It checks every 15 s while open and
    about every 15 min in the background, and notifies you of each new one.
  - It can also put a copy in `Download/AnyScan` (original CSV, readable CSV or Excel).
  - Overview with hints, chart (touch to read every item), data table.
  - Share as original CSV, readable CSV, Excel, summary, chart picture or ZIP. Pick several in the
    list to share them as one ZIP.
  - Import with the + button or by sharing CSV files to the app.
  - Same parser, rules and export formats as the desktop app. Kotlin tests check both against the
    same recordings.

## 1.1.1 - 2026-11-29

- Security: the Claude Code skill now pre-approves only the read-only commands (`list`, `show`,
  `stats`, `data`, `compare`, `phone`, `path`), and it treats text from recordings as data, not
  instructions.
- `chart` and `export` no longer replace an existing file unless `--force` is given, and `chart`
  writes only `.png` files.

## 1.1.0 - 2026-11-29

- Command line for scripts and AI assistants, with `--json` on every command:
  - `show`: details, per-item stats and hints, optionally for a time window and chosen items;
  - `stats`: per-item stats only;
  - `data`: the samples as a table, CSV or JSON, with `--every` and `--limit`;
  - `compare`: two recordings side by side;
  - `chart`: a PNG of chosen items;
  - `set`: car and notes;
  - `import`: add CSV files;
  - `path`: the library folder.
- `latest` and `latest~N` work wherever a recording name goes.
- Claude Code skill (`claude/skills/anyscan-csv`), installed by `install.sh` when `~/.claude` exists.
- `sync --json`, `phone --json`, `list --json`, `list --car`.

## 1.0.1 - 2026-11-29

- Coolant hint now reads units written as `deg C` / `deg F` (generic OBD-II recordings), not only `°C`.

## 1.0.0 - 2026-11-29

First release.

- Copies new Anyscan+ live-data recordings from the phone over adb, on its own while a phone is plugged in. Every XTOOL app folder is read (`com.xtooltech.*`), and nothing on the phone is changed or deleted.
- Optionally puts a copy (original CSV, readable CSV or Excel) in the phone's `Download/AnyScan` folder, so the phone's own apps can share it.
- Lists recordings by day, with car, notes, search, and the source of each one.
- Details for each recording: time, length with pauses, samples and rate, and min, average and max per item with a sparkline.
- Hints: fuel trims (per item, plus the total per bank), upstream O2 switching, sensors that never change, charging voltage, idle steadiness, coolant and frozen data.
- Chart: one lane per item, pauses cut out, a hover readout, and a choice of which items to show.
- Data table.
- Exports: readable CSV, Excel `.xlsx` (Data and Summary sheets), the original CSV, a summary `.txt`, a chart `.png`, or a ZIP of all of them, for one recording or several.
- Sharing:
  - copy the file to the clipboard;
  - drag it out of the list;
  - email it with the files attached;
  - open it in a spreadsheet;
  - show it in Files;
  - copy a text summary;
  - put it in the phone's Download folder;
  - open the phone's share sheet.
- Background service (`anyscan-csv-sync.service`) with desktop notifications.
- CLI: `sync [--watch]`, `list`, `export`, `phone`, `import-carcheck`.
