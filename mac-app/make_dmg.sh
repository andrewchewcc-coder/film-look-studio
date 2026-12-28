#!/bin/bash
# Build the standalone Pyro Lab for friends: dist/Pyro Lab <version>.dmg
# Everything is inside the app: Python and its libraries (PyInstaller, packaging/pyrolab-server.spec),
# exiftool (runs on the Mac's own perl), the built-in looks. Nothing of yours goes in: no library,
# no saved looks, no website or Claude settings (those live in your Mac's Keychain and Library).
# Apple Silicon (M1 or later), macOS 13+. Not notarised (free route): see "Read me first.txt".
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$PROJECT/filmlook/__init__.py")"
OUT="$PROJECT/dist"
WORK="$PROJECT/build"
STAGE="$WORK/dmg"
APP="$STAGE/Pyro Lab.app"
EXIF="$(brew --prefix exiftool)/libexec"

rm -rf "$STAGE"; mkdir -p "$STAGE" "$OUT"
echo "1/4 Packing the server (a few minutes)…"
(cd "$PROJECT/packaging" && "$PROJECT/.venv/bin/pyinstaller" --noconfirm --log-level ERROR \
   --distpath "$WORK/pyi-dist" --workpath "$WORK/pyi-work" pyrolab-server.spec > "$WORK/pyinstaller.log" 2>&1) \
   || { tail -20 "$WORK/pyinstaller.log"; exit 1; }

echo "2/4 Making the app…"
"$HERE/make_app.sh" "$STAGE" bundle
R="$APP/Contents/Resources"
cp -R "$WORK/pyi-dist/server" "$R/server"
cp "$HERE/launch.sh" "$R/launch.sh"
mkdir -p "$R/exiftool/lib"
sed '1s|.*|#!/usr/bin/perl|' "$EXIF/bin/exiftool" > "$R/exiftool/exiftool"; chmod +x "$R/exiftool/exiftool"
cp -R "$EXIF/lib/perl5/Image" "$EXIF/lib/perl5/File" "$R/exiftool/lib/"
"$R/exiftool/exiftool" -ver > /dev/null                       # it runs on its own

echo "3/4 Signing (ad hoc)…"
codesign --force --deep -s - "$APP" > /dev/null 2>&1
codesign --verify --deep "$APP"

echo "4/4 Making the disk image…"
ln -s /Applications "$STAGE/Applications"
cat > "$STAGE/Read me first.txt" <<TXT
Pyro Lab $VERSION — for Macs with Apple Silicon (M1 or later), macOS 13 or newer.

1. Drag Pyro Lab onto the Applications folder.
2. Open Applications and double-click Pyro Lab. macOS says it can't check the app
   (it comes from a friend, not the App Store). Click Done.
3. Open System Settings › Privacy & Security, scroll down: "Pyro Lab was blocked…"
   Click Open Anyway, then Open. You only do this once.
4. When it asks to use your folders or external drives, click Allow.
5. A short Getting started guide opens the first time: the workflow in six steps.
   See it again any time with Help › Getting Started, or the ? button.

Pyro Lab only reads your photos: it never changes, moves or deletes them.
The first library scan downloads the picture-search model once (about 1.5 GB).
Which version you have: Pyro Lab menu › About Pyro Lab, or ⚙ Settings.
TXT
DMG="$OUT/Pyro Lab $VERSION.dmg"
rm -f "$DMG"
hdiutil create -volname "Pyro Lab $VERSION" -srcfolder "$STAGE" -fs HFS+ -format ULMO "$DMG" > /dev/null
echo "Made $DMG ($(du -h "$DMG" | cut -f1))"
