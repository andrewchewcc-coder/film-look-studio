#!/bin/bash
# What "Pyro Lab Trial.app" runs (make_trial.sh puts this inside it): the trial's own copy of the code, on its own
# port, with its own library, looks, previews and log. FILMLOOK_TRIAL=1 switches off everything that would write
# anywhere else (filmlook/trial.py). start | status | stop, like launch.sh.
T="$HOME/Library/Application Support/Pyro Lab Trial"
URL="http://127.0.0.1:8770/"
LOG="$HOME/Library/Logs/Pyro Lab Trial.log"
PIDFILE="$T/server.pid"
export FILMLOOK_TRIAL=1 FILMLOOK_LIBRARY="$T/library" FILMLOOK_USER_LOOKS="$T/looks" FILMLOOK_CACHE="$T/cache" \
       FILMLOOK_ESSAYS="$T/essays"
answers() { /usr/bin/curl -s --max-time 2 "${URL}api/settings" | grep -q '"trial": *true'; }

case "$1" in
  status) answers ;;
  start)
    answers && exit 0
    [ -f "$FILMLOOK_LIBRARY/library.db" ] || { echo "no trial library" >> "$LOG"; exit 1; }
    cd "$T/app" || exit 1                                      # -m finds the trial's own code here, not the installed one
    { echo; echo "=== started $(date) ==="; } >> "$LOG"
    PATH="/opt/homebrew/bin:/usr/local/bin:$PATH" nohup "$(cat "$T/python")" -m filmlook.cli serve --port 8770 --no-browser --auto-stop >> "$LOG" 2>&1 < /dev/null &
    echo $! > "$PIDFILE"
    for _ in $(seq 1 240); do answers && exit 0; sleep 0.5; done
    exit 1 ;;
  stop)
    if [ -f "$PIDFILE" ]; then kill "$(cat "$PIDFILE")" 2>/dev/null; rm -f "$PIDFILE"; fi ;;
esac
