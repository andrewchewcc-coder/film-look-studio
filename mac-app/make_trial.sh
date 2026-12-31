#!/bin/bash
# Build /Applications/Pyro Lab Trial.app from this folder: a new version to try beside the everyday Pyro Lab.
#   ./mac-app/make_trial.sh          new code; the trial's library is copied from the everyday one the first time,
#                                    then kept, so what was marked in the trial stays
#   ./mac-app/make_trial.sh fresh    also start again from a new copy of the everyday library (the old copy goes to the Bin)
# The everyday library is only read. The trial's code is a copy, so work in this folder doesn't disturb it.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"
REAL="$HOME/Library/Application Support/Pyro Lab"
T="$HOME/Library/Application Support/Pyro Lab Trial"
PY="$PROJECT/.venv/bin/python"
if /usr/bin/curl -s -o /dev/null --max-time 2 http://127.0.0.1:8770/; then echo "Quit Pyro Lab Trial first."; exit 1; fi

mkdir -p "$T"
if [ "$1" = "fresh" ] && [ -d "$T/library" ]; then mv -n "$T/library" "$HOME/.Trash/Pyro Lab Trial library $(date +%Y-%m-%d-%H%M%S)"; fi
if [ ! -d "$T/library" ]; then
  mkdir -p "$T/library.new"
  "$PY" - "$REAL/library.db" "$T/library.new/library.db" <<'PY'
import sqlite3, sys, urllib.parse
src = sqlite3.connect(f"file:{urllib.parse.quote(sys.argv[1])}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
dst.close()
PY
  # -c: copies that share the disk space until one side changes, so 3 GB of previews cost nothing
  for x in thumbs essay_thumbs views masks settings.json publish.json website-names.json; do
    if [ -e "$REAL/$x" ]; then cp -cR "$REAL/$x" "$T/library.new/$x"; fi
  done
  mv "$T/library.new" "$T/library"
fi
if [ ! -d "$T/looks" ]; then mkdir -p "$T/looks"; cp -R "$PROJECT/looks/user/." "$T/looks/" 2>/dev/null || true; fi

mkdir -p "$T/app.new"
cp -R "$PROJECT/filmlook" "$PROJECT/looks" "$T/app.new/"
echo "$PY" > "$T/python"
rm -rf "$T/app"; mv "$T/app.new" "$T/app"                       # our own copy of the code, made by this script

APP_NAME="Pyro Lab Trial" BUNDLE_ID="com.andrewchew.pyrolab.trial" APP_PORT=8770 ICON_LABEL="TRIAL" "$HERE/make_app.sh" /Applications bundle
APP="/Applications/Pyro Lab Trial.app"
cp "$HERE/trial_launch.sh" "$APP/Contents/Resources/launch.sh"
chmod +x "$APP/Contents/Resources/launch.sh"
codesign --force --deep -s - "$APP" >/dev/null 2>&1 || true
touch "$APP"
