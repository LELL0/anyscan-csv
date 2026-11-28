#!/usr/bin/env bash
# Build the release files into dist/:
#   anyscan-csv-<version>.tar.gz     source (install with: bash install.sh)
#   anyscan-csv_<version>_all.deb    Debian/Ubuntu package (sudo apt install ./anyscan-csv_<version>_all.deb)
set -euo pipefail
cd "$(dirname "$0")/.."
V=$(python3 -c 'import re; print(re.search(r"__version__ = \"([^\"]+)\"", open("anyscan_csv/__init__.py").read())[1])')
ID=io.github.lell0.AnyScanCSV
rm -rf dist && mkdir -p dist

# -- source tarball ---------------------------------------------------------------------------
SRC=dist/anyscan-csv-$V
mkdir -p "$SRC"
cp -r anyscan_csv data tests scripts claude anyscan-csv install.sh README.md LICENSE CHANGELOG.md "$SRC/"
find "$SRC" -name __pycache__ -type d -prune -exec rm -rf {} +
tar -C dist -czf "dist/anyscan-csv-$V.tar.gz" "anyscan-csv-$V"
rm -rf "$SRC"

# -- .deb ---------------------------------------------------------------------------------------
R=dist/deb
mkdir -p "$R/DEBIAN" "$R/usr/bin" "$R/usr/lib/anyscan-csv" "$R/usr/share/applications" \
  "$R/usr/share/icons/hicolor/scalable/apps" "$R/usr/share/icons/hicolor/symbolic/apps" \
  "$R/usr/lib/systemd/user" "$R/usr/share/doc/anyscan-csv"
cp -r anyscan_csv "$R/usr/lib/anyscan-csv/"
find "$R" -name __pycache__ -type d -prune -exec rm -rf {} +
cat > "$R/usr/bin/anyscan-csv" <<'SH'
#!/bin/sh
PYTHONPATH=/usr/lib/anyscan-csv${PYTHONPATH:+:$PYTHONPATH} exec python3 -m anyscan_csv "$@"
SH
chmod 755 "$R/usr/bin/anyscan-csv"
cp "data/icons/hicolor/scalable/apps/$ID.svg" "$R/usr/share/icons/hicolor/scalable/apps/"
cp data/icons/hicolor/symbolic/apps/anyscan-chart-symbolic.svg "$R/usr/share/icons/hicolor/symbolic/apps/"
sed "s|%h/.local/bin/anyscan-csv|/usr/bin/anyscan-csv|" data/anyscan-csv-sync.service > "$R/usr/lib/systemd/user/anyscan-csv-sync.service"
cat > "$R/usr/share/applications/$ID.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=AnyScan CSV
GenericName=OBD recordings
Comment=List, chart, export and share the live-data recordings Anyscan+ saves
Exec=anyscan-csv
Icon=$ID
Terminal=false
Categories=Utility;
Keywords=OBD;car;csv;xtool;anyscan;live data;scanner;
StartupNotify=true
StartupWMClass=$ID
DESK
cp README.md CHANGELOG.md "$R/usr/share/doc/anyscan-csv/"
cat > "$R/usr/share/doc/anyscan-csv/copyright" <<COPY
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: anyscan-csv
Source: https://github.com/LELL0/anyscan-csv

Files: *
Copyright: 2026 LELL0
License: MIT
$(sed 's/^$/./; s/^/ /' LICENSE)
COPY
SIZE=$(du -sk "$R/usr" | cut -f1)
cat > "$R/DEBIAN/control" <<CTRL
Package: anyscan-csv
Version: $V
Section: utils
Priority: optional
Architecture: all
Installed-Size: $SIZE
Depends: python3 (>= 3.10), python3-gi, python3-gi-cairo, python3-cairo, gir1.2-gtk-4.0, gir1.2-adw-1 (>= 1.5), adb | android-tools-adb
Recommends: libnotify-bin, xdg-utils
Maintainer: LELL0 <81851926+LELL0@users.noreply.github.com>
Homepage: https://github.com/LELL0/anyscan-csv
Description: list, chart, export and share XTOOL Anyscan+ live-data recordings
 A GNOME app that copies the live-data recordings the XTOOL Anyscan+ app saves
 on an Android phone (over adb), lists them with details and simple hints,
 charts them, and exports them as readable CSV, Excel, text summary, PNG or ZIP.
 Files can be shared from the laptop (clipboard, drag and drop, email) or from
 the phone (Download folder copy, Android share sheet).
CTRL
cat > "$R/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
  echo "AnyScan CSV: open it from the app grid. To keep copying recordings while it is closed, turn on"
  echo "Preferences > 'Keep copying in the background' (or: systemctl --user enable --now anyscan-csv-sync.service)."
fi
POST
chmod 755 "$R/DEBIAN/postinst"
find "$R" -type d -exec chmod 755 {} +
find "$R/usr" -type f ! -path "*/usr/bin/*" -exec chmod 644 {} +
dpkg-deb --root-owner-group -Zxz --build "$R" "dist/anyscan-csv_${V}_all.deb" >/dev/null
rm -rf "$R"
(cd dist && sha256sum ./* > SHA256SUMS)
ls -la dist
