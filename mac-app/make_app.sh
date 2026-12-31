#!/bin/bash
# Build "Pyro Lab.app": a real Mac app with its own window, Dock icon and menu bar
# (mac-app/PyroLab.swift, compiled with swiftc). It starts the server with launch.sh and shows
# the app in a WebKit window. ⌘Q or closing the window quits; the server then stops by itself.
#   ./mac-app/make_app.sh                  -> /Applications/Pyro Lab.app + a Desktop alias (runs from this project)
#   ./mac-app/make_app.sh <folder>         -> <folder>/Pyro Lab.app (no alias)
#   ./mac-app/make_app.sh <folder> bundle  -> a shell for the standalone app: make_dmg.sh fills in the server
# Rebuilding changes the app's signature, so macOS asks once more for Documents / Removable Volumes.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"
DEST="${1:-/Applications}"
KIND="${2:-project}"
NAME="${APP_NAME:-Pyro Lab}"                         # make_trial.sh sets these three
BUNDLE_ID="${BUNDLE_ID:-com.andrewchew.filmlookstudio}"
PORT="${APP_PORT:-8765}"
APP="$DEST/$NAME.app"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$PROJECT/filmlook/__init__.py")"
BUILD_NO="$(cd "$PROJECT" && git rev-list --count HEAD 2>/dev/null || echo 1)"
TMP="$(mktemp -d)"

swiftc -O -target arm64-apple-macos13 -framework Cocoa -framework WebKit "$HERE/PyroLab.swift" -o "$TMP/$NAME"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$TMP/$NAME" "$APP/Contents/MacOS/$NAME"

# icon
"$PROJECT/.venv/bin/python" "$HERE/make_icon.py" "$TMP/icon.png"
if [ -n "$ICON_LABEL" ]; then "$PROJECT/.venv/bin/python" "$HERE/label_icon.py" "$TMP/icon.png" "$ICON_LABEL"; fi
mkdir "$TMP/icon.iconset"
for s in 16 32 128 256 512; do
  sips -z $s $s "$TMP/icon.png" --out "$TMP/icon.iconset/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$TMP/icon.png" --out "$TMP/icon.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$TMP/icon.iconset" -o "$APP/Contents/Resources/AppIcon.icns"

if [ "$KIND" = "project" ]; then
  PROJECT_KEY="<key>FLSProjectDir</key><string>$PROJECT</string>"
  DOCS="<key>NSDocumentsFolderUsageDescription</key><string>$NAME runs from your Documents folder.</string>"
else
  PROJECT_KEY=""; DOCS="<key>NSDocumentsFolderUsageDescription</key><string>$NAME reads photo folders you add to its library (it never changes them).</string>"
fi
# The bundle identifier stays the old one: the window keeps your on-screen choices and macOS its permissions.
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleExecutable</key><string>$NAME</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
  <key>FLSPort</key><string>$PORT</string>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$BUILD_NO</string>
  <key>NSHumanReadableCopyright</key><string>Version $VERSION (build $BUILD_NO)</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSArchitecturePriority</key><array><string>arm64</string></array>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSSupportsAutomaticGraphicsSwitching</key><true/>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  $DOCS
  <key>NSDesktopFolderUsageDescription</key><string>$NAME reads photo folders you add to its library (it never changes them).</string>
  <key>NSDownloadsFolderUsageDescription</key><string>$NAME saves photos you drag out or export here.</string>
  <key>NSRemovableVolumesUsageDescription</key><string>$NAME reads your photos on external drives and memory cards (it never changes them).</string>
  $PROJECT_KEY
</dict></plist>
PLIST
rm -rf "$TMP"
if [ "$KIND" = "project" ]; then
  codesign --force --deep -s - "$APP" >/dev/null 2>&1 || true
  touch "$APP"
fi

if [ -z "$1" ]; then                                         # a Desktop shortcut to the app
  rm -f "$HOME/Desktop/Film Look Studio" "$HOME/Desktop/$NAME"
  osascript -e "tell application \"Finder\" to make alias file to (POSIX file \"$APP\") at (path to desktop folder)" >/dev/null
  # the same app under its old name, built by this script before the rename
  OLD="/Applications/Film Look Studio.app"
  if [ -d "$OLD" ] && /usr/libexec/PlistBuddy -c "Print :FLSProjectDir" "$OLD/Contents/Info.plist" >/dev/null 2>&1; then
    rm -rf "$OLD"
  fi
fi
echo "Made $APP ($VERSION, build $BUILD_NO)"
