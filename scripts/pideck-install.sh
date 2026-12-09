#!/usr/bin/env bash
# Install PiDeck, the full-screen launcher, on Raspberry Pi OS (Bookworm, labwc).
#
#   scripts/pideck-install.sh [--apps] [--ollama] [--keep-panel]
#
#   --apps        also install Kodi, VLC, RetroArch, SuperTuxKart and the
#                 Widevine DRM module (Netflix / Prime Video / Spotify)
#   --ollama      also install Ollama and the local model (offline AI)
#   --keep-panel  keep the Pi OS taskbar visible under PiDeck
#
# Run it as your normal user (not with sudo). Undo with scripts/pideck-uninstall.sh.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/pideck"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}"
AUTOSTART="$CONF/labwc/autostart"
SYSTEM_AUTOSTART=/etc/xdg/labwc/autostart
MARK="# added by PiDeck"
WANT_APPS=0 WANT_OLLAMA=0 KEEP_PANEL=0

for arg in "$@"; do
  case "$arg" in
    --apps) WANT_APPS=1 ;;
    --ollama) WANT_OLLAMA=1 ;;
    --keep-panel) KEEP_PANEL=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" -eq 0 ]; then
  echo "Run this as your normal user, not root. It uses sudo where needed." >&2
  exit 1
fi

step() { printf '\n==> %s\n' "$*"; }

step "Installing system packages"
sudo apt-get update
sudo apt-get install -y python3-venv curl
command -v chromium-browser >/dev/null || command -v chromium >/dev/null \
  || sudo apt-get install -y chromium-browser || sudo apt-get install -y chromium

if [ "$WANT_APPS" -eq 1 ]; then
  step "Installing media and game apps"
  for pkg in kodi vlc retroarch supertuxkart libwidevinecdm0 espeak-ng; do
    sudo apt-get install -y "$pkg" || echo "  (skipped $pkg: not available)"
  done
fi

step "Creating the Python environment in $DATA/venv"
mkdir -p "$DATA"
python3 -m venv "$DATA/venv"
"$DATA/venv/bin/pip" install --upgrade pip >/dev/null
"$DATA/venv/bin/pip" install -r "$REPO/requirements.txt"

if [ "$WANT_OLLAMA" -eq 1 ]; then
  step "Installing Ollama and the local model"
  if ! command -v ollama >/dev/null; then
    curl -fsSL https://ollama.com/install.sh | sh
  fi
  model="$(python3 -c 'import json,sys
try: print(json.load(open(sys.argv[1]))["ai"]["local_model"])
except Exception: print("qwen2.5:3b")' "$CONF/pideck/settings.json")"
  ollama pull "$model"
fi

step "Starting PiDeck with the desktop"
mkdir -p "$CONF/labwc" "$CONF/pideck"
if [ -f "$AUTOSTART" ] && [ ! -f "$AUTOSTART.pideck-backup" ]; then
  cp "$AUTOSTART" "$AUTOSTART.pideck-backup"
fi
if [ -f "$AUTOSTART.pideck-backup" ]; then
  base="$AUTOSTART.pideck-backup"
elif [ -f "$SYSTEM_AUTOSTART" ]; then
  base="$SYSTEM_AUTOSTART"
else
  base=/dev/null
fi
{
  echo "$MARK: the stock desktop icons and taskbar are replaced by the launcher."
  echo "$MARK: run scripts/pideck-uninstall.sh to restore them."
  while IFS= read -r line; do
    case "$line" in
      *"$MARK"*|*pideck-session.sh*) continue ;;
      *pcmanfm*--desktop*) echo "# $line  $MARK" ;;
      *wf-panel-pi*) if [ "$KEEP_PANEL" -eq 1 ]; then echo "$line"; else echo "# $line  $MARK"; fi ;;
      *) echo "$line" ;;
    esac
  done <"$base"
  echo "$REPO/scripts/pideck-session.sh &  $MARK"
} >"$AUTOSTART.new"
mv "$AUTOSTART.new" "$AUTOSTART"
chmod +x "$REPO/scripts/pideck-session.sh"

if ! command -v labwc >/dev/null; then
  cat <<MSG

This Pi doesn't use labwc (the default since late 2024), so the autostart file
above won't be read. Add this line to your desktop's autostart instead:
  $REPO/scripts/pideck-session.sh &
  - Wayfire: under [autostart] in ~/.config/wayfire.ini as  pideck = $REPO/scripts/pideck-session.sh
  - X11/LXDE: in ~/.config/lxsession/LXDE-pi/autostart as  @$REPO/scripts/pideck-session.sh
Or switch to labwc in: sudo raspi-config > Advanced Options > Wayland.
MSG
fi

step "AI sign-in"
if [ -n "${ANTHROPIC_API_KEY:-}" ] || [ -d "$HOME/.config/anthropic" ] || grep -qs ANTHROPIC_API_KEY "$CONF/pideck/env"; then
  echo "Cloud AI sign-in found."
else
  cat <<MSG
No cloud AI sign-in yet; the agent will use the local model (if installed).
To use Claude, either:
  1. Sign in with your Anthropic Console account using the ant CLI:  ant auth login
     (no key to copy; PiDeck picks the sign-in up after a restart), or
  2. Put your API key in $CONF/pideck/env as a line
       ANTHROPIC_API_KEY=...
     then run:  chmod 600 $CONF/pideck/env
Cloud requests are billed to that Console account.
MSG
fi

if ! sudo -n true 2>/dev/null; then
  echo
  echo "Note: your user needs passwordless sudo for in-launcher installs, updates and"
  echo "service restarts. Without it those actions will report an error."
fi

step "Done"
echo "Log out and back in (or reboot) to start PiDeck."
echo "To try it now without logging out:  $REPO/scripts/pideck-session.sh &"
