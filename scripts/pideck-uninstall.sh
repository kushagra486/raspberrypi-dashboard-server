#!/usr/bin/env bash
# Remove PiDeck from the desktop autostart and bring back the stock Pi OS desktop.
# Your settings (~/.config/pideck) and the Python environment are kept unless
# you pass --purge.
set -euo pipefail

CONF="${XDG_CONFIG_HOME:-$HOME/.config}"
AUTOSTART="$CONF/labwc/autostart"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/pideck"

if [ -s "$AUTOSTART.pideck-backup" ]; then
  mv "$AUTOSTART.pideck-backup" "$AUTOSTART"
  echo "Restored your previous $AUTOSTART"
elif [ -f "$AUTOSTART" ] && grep -q "added by PiDeck" "$AUTOSTART"; then
  rm -f "$AUTOSTART" "$AUTOSTART.pideck-backup"
  echo "Removed $AUTOSTART; the system default desktop autostart applies again."
else
  echo "PiDeck isn't in $AUTOSTART; nothing to change there."
fi

if [ "${1:-}" = "--purge" ]; then
  rm -rf "$DATA" "$CONF/pideck"
  echo "Deleted $DATA and $CONF/pideck"
fi

pkill -f "pideck-session.sh" 2>/dev/null || true
pkill -f "pideck.server" 2>/dev/null || true
echo "Log out and back in (or reboot) to get the stock desktop back."
rm -f "$HOME/.local/share/applications/pideck.desktop"
