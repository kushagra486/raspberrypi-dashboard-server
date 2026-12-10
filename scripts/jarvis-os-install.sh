#!/usr/bin/env bash
# Turn this Pi into JARVIS OS: boot straight into the JARVIS shell (PiDeck)
# as its own login session, with a JARVIS boot splash and no Pi desktop
# underneath. Raspberry Pi OS stays underneath, so apt updates and every app
# keep working, and "Raspberry Pi Desktop" can still be picked at the login
# screen (log out from JARVIS: Power > Log out).
#
#   scripts/jarvis-os-install.sh [--no-splash] [--no-autologin]
#
# Needs PiDeck installed first (scripts/pideck-install.sh). Run it as your
# normal user; it uses sudo where needed. Undo with scripts/jarvis-os-uninstall.sh.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}"
OSCONF="$CONF/jarvis-os/labwc"
LIGHTDM=/etc/lightdm/lightdm.conf
THEMES=/usr/share/plymouth/themes
SPLASH=1 AUTOLOGIN=1

for arg in "$@"; do
  case "$arg" in
    --no-splash) SPLASH=0 ;;
    --no-autologin) AUTOLOGIN=0 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" -eq 0 ]; then
  echo "Run this as your normal user, not root. It uses sudo where needed." >&2
  exit 1
fi
if ! command -v labwc >/dev/null; then
  echo "JARVIS OS runs on labwc, the Raspberry Pi OS desktop compositor; it isn't installed." >&2
  exit 1
fi
if [ ! -x "${XDG_DATA_HOME:-$HOME/.local/share}/pideck/venv/bin/python" ]; then
  echo "Install PiDeck first: scripts/pideck-install.sh" >&2
  exit 1
fi

step() { printf '\n==> %s\n' "$*"; }

step "JARVIS OS session config ($OSCONF)"
mkdir -p "$OSCONF"
# Keyboard layout, cursor and Xwayland settings: the system ones, then yours.
{
  cat /etc/xdg/labwc/environment 2>/dev/null || true
  cat "$CONF/labwc/environment" 2>/dev/null || true
} | grep -v '^DESKTOP_SESSION=' >"$OSCONF/environment"
echo "DESKTOP_SESSION=jarvis-os" >>"$OSCONF/environment"
for f in rc.xml menu.xml; do
  if [ -f "$CONF/labwc/$f" ]; then cp "$CONF/labwc/$f" "$OSCONF/$f"
  elif [ -f "/etc/xdg/labwc/$f" ]; then cp "/etc/xdg/labwc/$f" "$OSCONF/$f"; fi
done
# The abort key: Super+Escape or Ctrl+Alt+Escape stops whatever JARVIS is doing.
python3 "$REPO/scripts/pideck-keys.py" "$OSCONF/rc.xml" "$REPO/scripts/pideck-abort.sh"
cat >"$OSCONF/autostart" <<AUTO
# JARVIS OS session: display layout, the system services (keyring, polkit,
# power key, low-voltage warnings), then the JARVIS shell. No taskbar or
# desktop icons: "Classic desktop" in JARVIS brings them up on request.
/usr/bin/kanshi &
/usr/bin/lxsession-xdg-autostart
$REPO/scripts/pideck-session.sh &
AUTO

step "Plain Pi desktop for the classic session"
# PiDeck used to take over the normal desktop; now it has its own session, so
# "Raspberry Pi Desktop" goes back to stock.
if [ -s "$CONF/labwc/autostart.pideck-backup" ]; then
  mv "$CONF/labwc/autostart.pideck-backup" "$CONF/labwc/autostart"
elif [ -f "$CONF/labwc/autostart" ] && grep -q "added by PiDeck" "$CONF/labwc/autostart"; then
  rm -f "$CONF/labwc/autostart"
fi

step "Login session"
sudo install -m 755 "$REPO/os/jarvis-os-session" /usr/local/bin/jarvis-os-session
sudo install -m 644 "$REPO/os/jarvis-os.desktop" /usr/share/wayland-sessions/jarvis-os.desktop
if [ -f "$LIGHTDM" ]; then
  [ -f "$LIGHTDM.jarvis-backup" ] || sudo cp "$LIGHTDM" "$LIGHTDM.jarvis-backup"
  sudo sed -i -E 's/^#?user-session=.*/user-session=jarvis-os/' "$LIGHTDM"
  if [ "$AUTOLOGIN" -eq 1 ]; then
    if grep -qE '^#?autologin-session=' "$LIGHTDM"; then
      sudo sed -i -E 's/^#?autologin-session=.*/autologin-session=jarvis-os/' "$LIGHTDM"
    else
      sudo sed -i -E "s/^user-session=jarvis-os$/&\nautologin-session=jarvis-os/" "$LIGHTDM"
    fi
    grep -q '^autologin-user=' "$LIGHTDM" \
      || echo "  Note: auto-login is off, so pick JARVIS OS at the login screen (sudo raspi-config turns it on)."
  fi
else
  echo "  LightDM isn't set up here; pick \"JARVIS OS\" at your login screen."
fi

if [ "$SPLASH" -eq 1 ] && [ -d "$THEMES" ] && [ -x /usr/sbin/plymouth-set-default-theme ]; then
  step "Boot splash"
  sudo apt-get install -y --no-install-recommends python3-pil >/dev/null
  tmp="$(mktemp -d)"
  python3 "$REPO/os/plymouth/make_splash.py" "$tmp/splash.png"
  sudo install -d "$THEMES/jarvis"
  sudo install -m 644 "$tmp/splash.png" "$REPO/os/plymouth/jarvis.plymouth" "$REPO/os/plymouth/jarvis.script" "$THEMES/jarvis/"
  rm -rf "$tmp"
  sudo /usr/sbin/plymouth-set-default-theme jarvis
  # Rebuild the initramfs of every installed kernel so the splash shows from the
  # first second (-k all, not the running kernel, so this also works in an image build).
  if command -v update-initramfs >/dev/null; then sudo update-initramfs -u -k all; fi
fi

cat <<DONE

JARVIS OS is installed. Reboot to start it: sudo reboot
  - Power > Log out (in JARVIS) goes to the login screen, where
    "Raspberry Pi Desktop" is the normal Pi desktop.
  - Undo everything: scripts/jarvis-os-uninstall.sh
DONE
