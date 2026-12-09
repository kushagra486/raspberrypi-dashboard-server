#!/usr/bin/env bash
# Install PiDeck, the full-screen launcher, on Raspberry Pi OS (Bookworm, labwc).
#
#   scripts/pideck-install.sh [--apps] [--voice] [--whisper] [--models] [--phone] [--keep-panel]
#
#   --apps        also install Kodi, VLC, RetroArch, SuperTuxKart and the
#                 Widevine DRM module (Netflix / Prime Video / Spotify)
#   --voice       offline voice input: "Hey Jarvis" wake word (openWakeWord)
#                 and speech recognition (Vosk small English model, ~40 MB)
#   --whisper     also install faster-whisper for more accurate recognition
#   --models      install Ollama and a set of local AI models sized for this
#                 Pi's memory (several GB of downloads)
#   --ollama      install Ollama with only the assistant model
#   --phone       install KDE Connect, to pair your Android phone (battery,
#                 notifications, find my phone, send links)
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
WANT_APPS=0 WANT_OLLAMA=0 WANT_MODELS=0 WANT_VOICE=0 WANT_WHISPER=0 WANT_PHONE=0 KEEP_PANEL=0
VOSK_URL=https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip

for arg in "$@"; do
  case "$arg" in
    --apps) WANT_APPS=1 ;;
    --ollama) WANT_OLLAMA=1 ;;
    --models) WANT_OLLAMA=1; WANT_MODELS=1 ;;
    --voice) WANT_VOICE=1 ;;
    --whisper) WANT_VOICE=1; WANT_WHISPER=1 ;;
    --phone) WANT_PHONE=1 ;;
    --keep-panel) KEEP_PANEL=1 ;;
    -h|--help) sed -n '2,21p' "$0"; exit 0 ;;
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
sudo apt-get install -y python3-venv curl unzip alsa-utils xdg-utils udisks2
sudo apt-get install -y wtype || true   # lets the assistant type into windows on Wayland
# Window switching, media keys, clipboard, screenshots and pop-up notifications for the assistant.
for pkg in wlrctl playerctl wl-clipboard grim libnotify-bin; do
  sudo apt-get install -y --no-install-recommends "$pkg" || echo "  (skipped $pkg: not available)"
done
command -v chromium-browser >/dev/null || command -v chromium >/dev/null \
  || sudo apt-get install -y chromium-browser || sudo apt-get install -y chromium

step "Installing JARVIS's voice (Piper, offline neural speech)"
sudo apt-get install -y --no-install-recommends espeak-ng || true   # fallback voice
PIPER_VERSION="2023.11.14-2"
VOICE_BASE="https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en"
case "$(uname -m)" in
  aarch64) PIPER_ARCH=aarch64 ;; x86_64) PIPER_ARCH=x86_64 ;; armv7l) PIPER_ARCH=armv7l ;; *) PIPER_ARCH="" ;;
esac
if [ -n "$PIPER_ARCH" ] && [ ! -x "$DATA/piper/piper" ]; then
  mkdir -p "$DATA"
  curl -fsSL "https://github.com/rhasspy/piper/releases/download/$PIPER_VERSION/piper_linux_$PIPER_ARCH.tar.gz" \
    | tar -xz -C "$DATA" || echo "  (couldn't download Piper; JARVIS will use espeak-ng)"
fi
mkdir -p "$DATA/voices"
# British male voices; Alan is the default.
for v in en_GB/alan/medium/en_GB-alan-medium en_GB/northern_english_male/medium/en_GB-northern_english_male-medium; do
  name="$(basename "$v")"
  for ext in onnx onnx.json; do
    [ -s "$DATA/voices/$name.$ext" ] && continue
    if curl -fsSL -o "$DATA/voices/$name.$ext.part" "$VOICE_BASE/$v.$ext"; then
      mv -f "$DATA/voices/$name.$ext.part" "$DATA/voices/$name.$ext"
    else
      rm -f "$DATA/voices/$name.$ext.part"; echo "  (couldn't download voice $name)"
    fi
  done
done
if [ -x "$DATA/piper/piper" ] && [ -s "$DATA/voices/en_GB-alan-medium.onnx" ]; then
  echo "Piper ready: $(ls "$DATA/voices" | grep -c '\.onnx$') voice(s)."
fi

if [ "$WANT_APPS" -eq 1 ]; then
  step "Installing media and game apps"
  for pkg in kodi vlc retroarch supertuxkart libwidevinecdm0; do
    sudo apt-get install -y "$pkg" || echo "  (skipped $pkg: not available)"
  done
fi

if [ "$WANT_PHONE" -eq 1 ]; then
  step "Installing KDE Connect (pairs your phone)"
  sudo apt-get install -y --no-install-recommends kdeconnect \
    || echo "  (couldn't install kdeconnect; the phone bridge still works without it)"
  echo "Install KDE Connect on the phone (Play Store or F-Droid), then pair it in PiDeck > Phone."
fi

step "Creating the Python environment in $DATA/venv"
mkdir -p "$DATA"
python3 -m venv "$DATA/venv"
"$DATA/venv/bin/pip" install --upgrade pip >/dev/null
"$DATA/venv/bin/pip" install -r "$REPO/requirements.txt"

if [ "$WANT_VOICE" -eq 1 ]; then
  step "Installing offline voice input"
  "$DATA/venv/bin/pip" install numpy "vosk>=0.3.45"
  # openWakeWord pulls in tflite-runtime, which has no build for newer Pythons
  # (Debian 13 has 3.13). PiDeck runs it on ONNX, so install it without that.
  if ! "$DATA/venv/bin/pip" install "openwakeword>=0.6"; then
    "$DATA/venv/bin/pip" install onnxruntime tqdm scipy scikit-learn requests \
      && "$DATA/venv/bin/pip" install --no-deps "openwakeword>=0.6" \
      || echo "  (openWakeWord not installed; use the Vosk wake phrase in Customize > Voice)"
  fi
  "$DATA/venv/bin/python" -c 'import openwakeword.utils as u; u.download_models()' \
    || echo "  (couldn't download wake-word models; the Vosk wake phrase still works)"
  if [ ! -d "$DATA/vosk-model" ]; then
    tmp="$(mktemp -d)"
    curl -fL "$VOSK_URL" -o "$tmp/vosk.zip"
    unzip -q "$tmp/vosk.zip" -d "$tmp"
    mv "$tmp"/vosk-model-* "$DATA/vosk-model"
    rm -rf "$tmp"
  fi
  if [ "$WANT_WHISPER" -eq 1 ]; then
    "$DATA/venv/bin/pip" install faster-whisper
  fi
  echo "Turn on the wake word in Customize > Voice, or tap VOICE in the top bar."
fi

if [ "$WANT_OLLAMA" -eq 1 ]; then
  step "Installing Ollama and the local model"
  if ! command -v ollama >/dev/null; then
    curl -fsSL https://ollama.com/install.sh | sh
  fi
  # On Pis with little memory, keep one model loaded and free it soon after use.
  if [ "$(awk '/MemTotal/ {print int($2/1048576)}' /proc/meminfo)" -lt 6 ] && [ -d /etc/systemd/system ]; then
    sudo mkdir -p /etc/systemd/system/ollama.service.d
    printf '[Service]\nEnvironment=OLLAMA_KEEP_ALIVE=2m\nEnvironment=OLLAMA_MAX_LOADED_MODELS=1\nEnvironment=OLLAMA_NUM_PARALLEL=1\n' \
      | sudo tee /etc/systemd/system/ollama.service.d/pideck.conf >/dev/null
    sudo systemctl daemon-reload
    sudo systemctl restart ollama 2>/dev/null || true
  fi
  for _ in $(seq 1 30); do curl -fs http://127.0.0.1:11434/api/tags >/dev/null && break; sleep 1; done
  if [ "$WANT_MODELS" -eq 1 ]; then
    (cd "$REPO" && "$DATA/venv/bin/python" -m pideck.models setup)
  else
    model="$(cd "$REPO" && "$DATA/venv/bin/python" -c 'from pideck.config import load_settings; print(load_settings()["ai"]["local_model"])')"
    ollama pull "$model"
  fi
fi

step "Starting PiDeck with the desktop"
mkdir -p "$CONF/labwc" "$CONF/pideck"
# Back up a real (non-empty, not ours) autostart once. An empty one would hide
# the system desktop's own startup lines, so the system file is used instead.
if [ -s "$AUTOSTART" ] && [ ! -f "$AUTOSTART.pideck-backup" ] && ! grep -q "$MARK" "$AUTOSTART"; then
  cp "$AUTOSTART" "$AUTOSTART.pideck-backup"
fi
[ -f "$AUTOSTART.pideck-backup" ] && [ ! -s "$AUTOSTART.pideck-backup" ] && rm "$AUTOSTART.pideck-backup"
if [ -s "$AUTOSTART.pideck-backup" ]; then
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
      *pcmanfm-pi*|*pcmanfm*--desktop*) echo "# $line  $MARK" ;;
      *wf-panel-pi*) if [ "$KEEP_PANEL" -eq 1 ]; then echo "$line"; else echo "# $line  $MARK"; fi ;;
      *) echo "$line" ;;
    esac
  done <"$base"
  echo "$REPO/scripts/pideck-session.sh &  $MARK"
} >"$AUTOSTART.new"
mv "$AUTOSTART.new" "$AUTOSTART"
chmod +x "$REPO/scripts/pideck-session.sh" "$REPO/scripts/pideck-open.sh"
mkdir -p "$HOME/.local/share/applications"
cat >"$HOME/.local/share/applications/pideck.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=PiDeck
Comment=Open the PiDeck launcher
Exec=$REPO/scripts/pideck-open.sh
Icon=applications-system
Categories=System;
DESK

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
