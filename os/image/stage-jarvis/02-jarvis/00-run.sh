#!/bin/bash -e
# JARVIS: PiDeck plus the JARVIS OS session, set up by the same installers a
# running Pi uses (scripts/pideck-install.sh, scripts/jarvis-os-install.sh).
# The workflow puts this repository in files/pideck.tar.

HOME_DIR="${ROOTFS_DIR}/home/${FIRST_USER_NAME}"
install -d "${HOME_DIR}/pideck"
tar -xf files/pideck.tar -C "${HOME_DIR}/pideck"
install -m 755 files/jarvis-firstboot.sh "${ROOTFS_DIR}/usr/local/sbin/jarvis-firstboot"
install -m 644 files/jarvis-firstboot.service "${ROOTFS_DIR}/etc/systemd/system/jarvis-firstboot.service"

on_chroot <<CHROOT
set -e
chown -R ${FIRST_USER_NAME}:${FIRST_USER_NAME} /home/${FIRST_USER_NAME}/pideck
# Desktop auto-login, so the Pi boots straight into JARVIS.
raspi-config nonint do_boot_behaviour B4 || true
# The installers use sudo; allow it without a password only while they run.
echo "${FIRST_USER_NAME} ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/090-jarvis-build
chmod 440 /etc/sudoers.d/090-jarvis-build
su - ${FIRST_USER_NAME} -c "cd ~/pideck && scripts/pideck-install.sh --voice --phone && scripts/jarvis-os-install.sh"
rm -f /etc/sudoers.d/090-jarvis-build
# Brave opens links.
su - ${FIRST_USER_NAME} -c "xdg-mime default brave-browser.desktop x-scheme-handler/http x-scheme-handler/https text/html"
# The local AI model is fetched on first boot (it needs the Ollama server running).
systemctl enable jarvis-firstboot.service
CHROOT
