#!/bin/bash
# JARVIS OS first boot: install Ollama and JARVIS's local model once the Pi
# is online, then switch this service off. Log: journalctl -u jarvis-firstboot
set -euo pipefail

USER_NAME="$(getent passwd 1000 | cut -d: -f1)"
REPO="/home/${USER_NAME}/pideck"

if ! command -v ollama >/dev/null; then
  curl -fsSL https://ollama.com/install.sh | sh
fi
# Small Pis: one model in memory, freed soon after use.
if [ "$(awk '/MemTotal/ {print int($2/1048576)}' /proc/meminfo)" -lt 6 ]; then
  mkdir -p /etc/systemd/system/ollama.service.d
  printf '[Service]\nEnvironment=OLLAMA_KEEP_ALIVE=2m\nEnvironment=OLLAMA_MAX_LOADED_MODELS=1\nEnvironment=OLLAMA_NUM_PARALLEL=1\n' \
    >/etc/systemd/system/ollama.service.d/pideck.conf
  systemctl daemon-reload
fi
systemctl enable --now ollama
for _ in $(seq 1 60); do curl -fs http://127.0.0.1:11434/api/tags >/dev/null && break; sleep 2; done
model="$(cd "$REPO" && runuser -u "$USER_NAME" -- "/home/${USER_NAME}/.local/share/pideck/venv/bin/python" \
  -c 'from pideck.config import load_settings; print(load_settings()["ai"]["local_model"])')"
ollama pull "$model"
systemctl disable jarvis-firstboot.service
