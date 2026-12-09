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

for _ in $(seq 1 50); do
  curl -fsS "${URL}healthz" >/dev/null 2>&1 && break
  sleep 0.2
done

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
