#!/usr/bin/env bash
# Started from the desktop autostart: runs the PiDeck server and keeps the
# full-screen launcher open. Logs go to ~/.cache/pideck/session.log.
set -u

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/pideck"
PORT="${PIDECK_PORT:-8765}"
URL="http://127.0.0.1:${PORT}/"
LOG_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/pideck"
mkdir -p "$LOG_DIR"
exec >>"$LOG_DIR/session.log" 2>&1
echo "--- PiDeck session $(date)"

PY="$DATA/venv/bin/python"
[ -x "$PY" ] || PY=python3

# KDE Connect's background service, if installed (phone battery, notifications).
if command -v kdeconnect-cli >/dev/null && ! pgrep -u "$(id -u)" -x kdeconnectd >/dev/null; then
  for d in /usr/lib/*/libexec /usr/libexec /usr/lib/libexec; do
    if [ -x "$d/kdeconnectd" ]; then "$d/kdeconnectd" & break; fi
  done
fi

cd "$REPO" || exit 1
"$PY" -m pideck.server &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null' EXIT

# Up to a minute: on a cold boot Docker and friends start at the same time.
for _ in $(seq 1 120); do
  curl -fsS "${URL}healthz" >/dev/null 2>&1 && break
  sleep 0.5
done

# Newer Pi OS starts labwc with -m, which also runs /etc/xdg/labwc/autostart,
# so the taskbar and desktop icons come back even though our autostart
# comments them out. Stop the ones the installer turned off; "Classic
# desktop" (pideck/apps.py) starts them again on request.
hide_stock_desktop() {
  local auto="${XDG_CONFIG_HOME:-$HOME/.config}/labwc/autostart" prog
  [ -f "$auto" ] || return 0
  for prog in pcmanfm-pi wf-panel-pi; do
    grep -q "^#.*${prog}.*added by PiDeck" "$auto" || continue
    pkill -u "$(id -u)" -f "lwrespawn /usr/bin/${prog}"
    pkill -u "$(id -u)" -x "$prog"
  done
  grep -q "^#.*pcmanfm-pi.*added by PiDeck" "$auto" && pkill -u "$(id -u)" -f "pcmanfm --desktop"
  return 0
}
# A few passes: the system autostart may still be starting them.
( for _ in 1 2 3 4; do hide_stock_desktop; sleep 5; done ) &

BROWSER="$(command -v chromium-browser || command -v chromium)"
if [ -z "$BROWSER" ]; then
  echo "Chromium not found; open $URL in a browser."
  wait "$SERVER"
  exit 1
fi

# Reopen the launcher if it is closed, as long as the server is running,
# except while the classic desktop is in use (see scripts/pideck-open.sh).
CLASSIC="${XDG_CACHE_HOME:-$HOME/.cache}/pideck/classic-desktop"
rm -f "$CLASSIC"
while kill -0 "$SERVER" 2>/dev/null; do
  if [ -e "$CLASSIC" ]; then sleep 1; continue; fi
  "$BROWSER" --kiosk --app="$URL" \
    --user-data-dir="$HOME/.config/pideck/chromium" \
    --noerrdialogs --disable-infobars --no-first-run \
    --password-store=basic --disable-features=Translate \
    --enable-features=OverlayScrollbar
  sleep 2
done
