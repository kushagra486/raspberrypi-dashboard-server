#!/bin/bash
# The abort key (Super+Escape or Ctrl+Alt+Escape in JARVIS OS): stop whatever
# JARVIS is doing now: its answer, the commands it is running, its voice.
# Signals the PiDeck server, so it needs no token and only works for your user.
if pkill -USR1 -u "$(id -u)" -f "[p]ideck\.server"; then
  command -v notify-send >/dev/null && notify-send -t 1500 "JARVIS" "Stopped." || true
else
  echo "PiDeck isn't running." >&2
  exit 1
fi
