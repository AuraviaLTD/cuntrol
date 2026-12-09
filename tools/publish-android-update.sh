#!/usr/bin/env bash
# Publish the built release APK as the app's self-update (served at /app/api/update.apk).
# Usage: tools/publish-android-update.sh [apk] [state-dir]
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
apk=${1:-$here/android/app/build/outputs/apk/release/app-release.apk}
dir=${2:-$HOME/.local/state/cuntrol}/app-update
gradle=$here/android/app/build.gradle.kts
code=$(sed -n 's/^ *versionCode = \([0-9]*\).*/\1/p' "$gradle")
name=$(sed -n 's/^ *versionName = "\([^"]*\)".*/\1/p' "$gradle")
[ -f "$apk" ] && [ -n "$code" ] && [ -n "$name" ] || { echo "APK oder Version fehlt" >&2; exit 1; }
mkdir -p "$dir"
file="cuntrol-$name.apk"
cp "$apk" "$dir/$file.tmp" && mv "$dir/$file.tmp" "$dir/$file"
sha=$(sha256sum "$dir/$file" | cut -d' ' -f1)
printf '{"version_code": %s, "version_name": "%s", "file": "%s", "sha256": "%s"}\n' "$code" "$name" "$file" "$sha" > "$dir/latest.json.tmp"
mv "$dir/latest.json.tmp" "$dir/latest.json"
echo "Veröffentlicht: $file (versionCode $code)"
