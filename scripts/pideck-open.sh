#!/usr/bin/env bash
# Bring the PiDeck launcher back after "Classic desktop" (the PiDeck menu entry).
rm -f "${XDG_CACHE_HOME:-$HOME/.cache}/pideck/classic-desktop"
# If PiDeck isn't running at all (e.g. started from a plain desktop), start it.
if ! pgrep -u "$(id -u)" -f "pideck-session.sh" >/dev/null; then
  exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/pideck-session.sh"
fi
