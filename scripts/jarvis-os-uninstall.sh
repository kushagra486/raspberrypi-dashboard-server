#!/usr/bin/env bash
# Undo scripts/jarvis-os-install.sh: back to the Raspberry Pi desktop and boot
# splash. PiDeck itself stays installed (open it from the Pi menu, or run
# scripts/pideck-install.sh again to make it take over the desktop).
set -euo pipefail

LIGHTDM=/etc/lightdm/lightdm.conf
if [ -f "$LIGHTDM.jarvis-backup" ]; then
  sudo mv "$LIGHTDM.jarvis-backup" "$LIGHTDM"
elif [ -f "$LIGHTDM" ]; then
  sudo sed -i -E 's/^user-session=jarvis-os$/user-session=rpd-labwc/; /^autologin-session=jarvis-os$/d' "$LIGHTDM"
fi
sudo rm -f /usr/share/wayland-sessions/jarvis-os.desktop /usr/local/bin/jarvis-os-session
if [ -d /usr/share/plymouth/themes/jarvis ]; then
  if [ -d /usr/share/plymouth/themes/pix ]; then
    sudo /usr/sbin/plymouth-set-default-theme pix
    if command -v update-initramfs >/dev/null; then sudo update-initramfs -u -k all; fi
  fi
  sudo rm -rf /usr/share/plymouth/themes/jarvis
fi
rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/jarvis-os"
echo "JARVIS OS removed. Reboot to get the Raspberry Pi desktop back: sudo reboot"
