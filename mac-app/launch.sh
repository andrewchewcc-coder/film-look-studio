#!/bin/bash
# What the Pyro Lab app does (the app itself only calls this, so fixes here need no rebuild).
#   launch.sh start   start the server in the background if it isn't running; wait until it answers
#   launch.sh status  exit 0 if the app answers on port 8765
#   launch.sh stop    stop the server this launcher started
# Two places it can live:
#   <project>/mac-app/launch.sh               runs ./studio from the project folder (this Mac's build)
#   Pyro Lab.app/Contents/Resources/launch.sh runs the server bundled inside the app (standalone build)
HERE="$(cd "$(dirname "$0")" && pwd)"
URL="http://127.0.0.1:8765/"
LOG="$HOME/Library/Logs/Pyro Lab.log"
PIDFILE="$HOME/Library/Caches/Pyro Lab/server.pid"   # not in Application Support: the app moves that folder over from the old name itself
answers() { /usr/bin/curl -s -o /dev/null --max-time 2 "$URL"; }

if [ -x "$HERE/server/pyrolab-server" ]; then
  RUN=("$HERE/server/pyrolab-server" serve --no-browser --auto-stop)
  export PATH="$HERE/exiftool:$PATH"                  # bundled exiftool (uses the Mac's own perl)
else
  cd "$HERE/.." || exit 1
  RUN=(./studio serve --no-browser --auto-stop)
fi

# One-time move from the old app name (Film Look Studio), only when the app isn't running. A rename on
# the same disk: nothing copied or deleted. If the new folder already exists, nothing is touched.
rename_old() {
  [ -d "$2" ] && [ ! -e "$1" ] && mv -n "$2" "$1"
  return 0
}

case "$1" in
  status) answers ;;
  start)
    answers && exit 0
    rename_old "$HOME/Library/Application Support/Pyro Lab" "$HOME/Library/Application Support/Film Look Studio"
    rename_old "$HOME/Pictures/Pyro Lab Essays" "$HOME/Pictures/Film Look Studio Essays"
    mkdir -p "$(dirname "$PIDFILE")" "$(dirname "$LOG")"
    { echo; echo "=== started $(date) ==="; } >> "$LOG"
    nohup "${RUN[@]}" >> "$LOG" 2>&1 < /dev/null &
    echo $! > "$PIDFILE"
    for _ in $(seq 1 240); do answers && exit 0; sleep 0.5; done   # up to 2 minutes
    exit 1 ;;
  stop)
    if [ -f "$PIDFILE" ]; then kill "$(cat "$PIDFILE")" 2>/dev/null; rm -f "$PIDFILE"; fi ;;
esac
