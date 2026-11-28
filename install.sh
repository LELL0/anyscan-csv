#!/usr/bin/env bash
# Install AnyScan CSV for this user: launcher, app menu entry, icons, background copy service.
#   bash install.sh               install (and start the background service)
#   bash install.sh --no-service  install without the background service
#   bash install.sh --uninstall   remove all of it (the library folder and its recordings stay)
#   A Claude Code skill (claude/skills/anyscan-csv) is copied to ~/.claude/skills when ~/.claude exists.
set -euo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
ID=io.github.lell0.AnyScanCSV
BIN=$HOME/.local/bin
APPS=$HOME/.local/share/applications
ICONS=$HOME/.local/share/icons/hicolor
UNIT=$HOME/.config/systemd/user/anyscan-csv-sync.service

if [ "${1:-}" = --uninstall ]; then
  systemctl --user disable --now anyscan-csv-sync.service 2>/dev/null || true
  rm -rf "$HOME/.claude/skills/anyscan-csv"
  rm -f "$UNIT" "$BIN/anyscan-csv" "$APPS/$ID.desktop" "$ICONS/scalable/apps/$ID.svg" "$ICONS/symbolic/apps/anyscan-chart-symbolic.svg"
  systemctl --user daemon-reload || true
  echo "removed (recordings in ~/Documents/AnyScan Recordings are kept)"
  exit 0
fi

# Dependencies: PyGObject with GTK 4 + libadwaita (>= 1.5), pycairo, adb.
if ! python3 -c 'import gi, cairo; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1"); from gi.repository import Gtk, Adw; assert (Adw.get_major_version(), Adw.get_minor_version()) >= (1, 5)' 2>/dev/null \
   || ! command -v adb >/dev/null; then
  echo "Missing dependencies. Install them first:"
  echo "  Debian/Ubuntu: sudo apt install python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-4.0 gir1.2-adw-1 adb libnotify-bin"
  echo "  Fedora:        sudo dnf install python3-gobject python3-cairo gtk4 libadwaita android-tools libnotify"
  echo "  Arch:          sudo pacman -S python-gobject python-cairo gtk4 libadwaita android-tools libnotify"
  exit 1
fi

mkdir -p "$BIN" "$APPS" "$ICONS/scalable/apps" "$ICONS/symbolic/apps" "$(dirname "$UNIT")"
ln -sfn "$DIR/anyscan-csv" "$BIN/anyscan-csv"
cp "$DIR/data/icons/hicolor/scalable/apps/$ID.svg" "$ICONS/scalable/apps/"
cp "$DIR/data/icons/hicolor/symbolic/apps/anyscan-chart-symbolic.svg" "$ICONS/symbolic/apps/"
cat > "$APPS/$ID.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=AnyScan CSV
GenericName=OBD recordings
Comment=List, chart, export and share the live-data recordings Anyscan+ saves
Exec=$BIN/anyscan-csv
Icon=$ID
Terminal=false
Categories=Utility;
Keywords=OBD;car;csv;xtool;anyscan;live data;scanner;
StartupNotify=true
StartupWMClass=$ID
DESK
command -v update-desktop-database >/dev/null && update-desktop-database "$APPS" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && [ -f "$ICONS/index.theme" ] && gtk-update-icon-cache -q "$ICONS" 2>/dev/null || true
if [ -d "$HOME/.claude" ]; then
  mkdir -p "$HOME/.claude/skills/anyscan-csv"
  cp "$DIR/claude/skills/anyscan-csv/SKILL.md" "$HOME/.claude/skills/anyscan-csv/"
  echo "Claude Code skill: ~/.claude/skills/anyscan-csv (use /anyscan-csv, or just ask about your recordings)"
fi
cp "$DIR/data/anyscan-csv-sync.service" "$UNIT"
systemctl --user daemon-reload
if [ "${1:-}" != --no-service ]; then
  systemctl --user enable --now anyscan-csv-sync.service
  echo "background copy service: $(systemctl --user is-active anyscan-csv-sync.service)"
fi
echo "installed: open 'AnyScan CSV' from the app grid, or run anyscan-csv"
