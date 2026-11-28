#!/usr/bin/env bash
# Build the signed release APK and attach it to the GitHub release of the current version.
# The signing key never leaves this computer: it is read from
# ~/.config/anyscan-csv-release/keystore.properties (or -PanyscanKeystore=...).
#   bash scripts/release-apk.sh            build + upload to release v<version>
#   bash scripts/release-apk.sh --build    build only (android/app/build/outputs/apk/release/)
set -euo pipefail
cd "$(dirname "$0")/.."
V=$(python3 -c 'import re; print(re.search(r"__version__ = \"([^\"]+)\"", open("anyscan_csv/__init__.py").read())[1])')
PROPS=${ANYSCAN_KEYSTORE:-$HOME/.config/anyscan-csv-release/keystore.properties}
[ -f "$PROPS" ] || { echo "no signing key at $PROPS"; exit 1; }
(cd android && ./gradlew --no-daemon -q testDebugUnitTest assembleRelease -PanyscanKeystore="$PROPS")
mkdir -p dist
OUT="dist/anyscan-csv-$V.apk"
cp android/app/build/outputs/apk/release/app-release.apk "$OUT"
"${ANDROID_HOME:-$HOME/Android/Sdk}"/build-tools/*/apksigner verify "$OUT" 2>/dev/null || true
echo "built $OUT ($(du -h "$OUT" | cut -f1))"
[ "${1:-}" = --build ] && exit 0
# The tag's workflow creates the release; wait for it, then add the APK.
for _ in $(seq 60); do gh release view "v$V" >/dev/null 2>&1 && break; sleep 10; done
gh release upload "v$V" "$OUT" --clobber
echo "uploaded to release v$V"
