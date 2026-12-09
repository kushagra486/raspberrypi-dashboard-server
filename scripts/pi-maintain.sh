#!/usr/bin/env bash
# Update a Raspberry Pi completely and clear out things it doesn't need.
#
# Safe by default: without --apply it only shows what it would do.
#
#   sudo ./scripts/pi-maintain.sh                 # preview
#   sudo ./scripts/pi-maintain.sh --apply         # update + clean up
#   sudo ./scripts/pi-maintain.sh --apply --extras   # also remove bundled desktop apps
#   sudo ./scripts/pi-maintain.sh --apply --headless # also boot to console instead of desktop
#
# It never runs rpi-update (beta firmware); firmware comes from apt and the
# stable EEPROM channel only.

set -euo pipefail

APPLY=0
EXTRAS=0
HEADLESS=0
JOURNAL_MAX=100M

# Bundled Raspberry Pi OS desktop apps that a server or agent box rarely needs.
# Only the ones actually installed are touched.
EXTRA_PACKAGES=(
  wolfram-engine
  'libreoffice*'
  'scratch*'
  sonic-pi
  minecraft-pi
  claws-mail
  smartsim
  thonny
  geany
  bluej
  greenfoot-unbundled
  nodered
  realvnc-vnc-viewer
  'mu-editor*'
)

usage() { sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --extras) EXTRAS=1 ;;
    --headless) HEADLESS=1 ;;
    -h|--help) usage 0 ;;
    *) echo "Unknown option: $arg" >&2; usage 1 ;;
  esac
done

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo: sudo $0 $*" >&2
  exit 1
fi

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
run() {
  if (( APPLY )); then
    echo "+ $*"
    "$@"
  else
    echo "[preview] $*"
  fi
}

free_kb() { df --output=avail -k / | tail -1 | tr -d ' '; }
START_FREE=$(free_kb)

(( APPLY )) || echo "Preview only. Nothing will change. Add --apply to do it."

export DEBIAN_FRONTEND=noninteractive
APT_OPTS=(-y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)

step "Refreshing package lists"
apt-get update   # read-only on the system, so it runs in preview too

step "Packages that would be upgraded"
apt-get -s full-upgrade | awk '/^Inst /{print "  " $2}' || true
run apt-get "${APT_OPTS[@]}" full-upgrade

if command -v rpi-eeprom-update >/dev/null 2>&1; then
  step "Bootloader EEPROM (Pi 4/5)"
  rpi-eeprom-update || true
  run rpi-eeprom-update -a
fi

if (( EXTRAS )); then
  step "Bundled desktop apps"
  installed=()
  for pattern in "${EXTRA_PACKAGES[@]}"; do
    while read -r pkg; do
      [[ -n $pkg ]] && installed+=("$pkg")
    done < <(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' "$pattern" 2>/dev/null \
               | awk '$1 ~ /^ii/ {print $2}')
  done
  if (( ${#installed[@]} )); then
    printf '  %s\n' "${installed[@]}"
    run apt-get "${APT_OPTS[@]}" purge "${installed[@]}"
  else
    echo "  none installed"
  fi
fi

step "Unused dependencies and old kernels"
apt-get -s autoremove --purge | awk '/^Remv /{print "  " $2}' || true
run apt-get "${APT_OPTS[@]}" autoremove --purge

step "Downloaded package files"
du -sh /var/cache/apt/archives 2>/dev/null || true
run apt-get clean

step "System logs (keeping the newest $JOURNAL_MAX)"
journalctl --disk-usage 2>/dev/null || true
run journalctl --vacuum-size="$JOURNAL_MAX"

step "User caches (thumbnails, pip)"
for home in /root /home/*; do
  for dir in "$home/.cache/thumbnails" "$home/.cache/pip"; do
    if [[ -d $dir ]]; then
      du -sh "$dir"
      run rm -rf "$dir"
    fi
  done
done

if (( HEADLESS )); then
  step "Boot to console instead of the desktop (reversible with raspi-config)"
  if command -v raspi-config >/dev/null 2>&1; then
    run raspi-config nonint do_boot_behaviour B1
  else
    echo "  raspi-config not found; skipping"
  fi
fi

step "Summary"
END_FREE=$(free_kb)
if (( APPLY )); then
  echo "Free space on /: $((START_FREE / 1024)) MB -> $((END_FREE / 1024)) MB"
  if [[ -f /var/run/reboot-required ]] || (( HEADLESS )); then
    echo "Reboot to finish: sudo reboot"
  fi
else
  echo "Free space on /: $((START_FREE / 1024)) MB. Run again with --apply to make the changes."
fi
