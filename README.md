# raspberrypi-dashboard-server

A lightweight web dashboard for a Raspberry Pi. It shows CPU temperature, CPU
usage and load, memory, disk, uptime and per-interface network traffic, and it
refreshes itself every few seconds. The same data is available as JSON.

| Route         | What it returns                       |
|---------------|---------------------------------------|
| `/`           | The dashboard page                    |
| `/api/stats`  | Current system stats as JSON          |
| `/healthz`    | `{"status": "ok"}` for health checks  |

## Quick start

```bash
git clone https://github.com/kushagra486/raspberrypi-dashboard-server.git
cd raspberrypi-dashboard-server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Then open `http://<pi-ip>:8080` from any device on your network.

### Configuration

| Variable            | Default   | Meaning                         |
|---------------------|-----------|---------------------------------|
| `DASHBOARD_HOST`    | `0.0.0.0` | Bind address (`app.py` only)    |
| `DASHBOARD_PORT`    | `8080`    | Port (`app.py` only)            |
| `DASHBOARD_REFRESH` | `3`       | Page refresh interval, seconds  |

## Run on boot (systemd)

The included unit assumes the repo is at `/home/pi/raspberrypi-dashboard-server`
and runs as user `pi`; edit `pi-dashboard.service` if yours differs.

```bash
sudo cp pi-dashboard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pi-dashboard
systemctl status pi-dashboard
```

## Update and clean up the Pi

`scripts/pi-maintain.sh` updates everything (packages, kernel, firmware and,
on a Pi 4/5, the bootloader) and clears out what isn't needed. It only shows
what it would do until you add `--apply`.

```bash
sudo ./scripts/pi-maintain.sh                    # preview, changes nothing
sudo ./scripts/pi-maintain.sh --apply            # update + clean up
sudo ./scripts/pi-maintain.sh --apply --extras   # also remove bundled desktop apps
sudo ./scripts/pi-maintain.sh --apply --headless # also boot to console, not desktop
```

Cleanup covers unused packages and old kernels, the apt download cache, system
logs beyond the newest 100 MB, and thumbnail and pip caches. `--extras` removes
apps such as LibreOffice, Wolfram, Scratch, Sonic Pi and Thonny if they're
installed. It never runs `rpi-update`, which installs beta firmware.

## PiDeck: a full-screen launcher with an AI agent

PiDeck replaces the Pi OS desktop icons and taskbar with a holographic HUD
desktop, inspired by the JARVIS interface in the Iron Man films. Pi OS stays
underneath, so every normal app still works, and the **Classic desktop** dock
icon brings the stock taskbar back for the session.

- **Desktop layout**:
  - top status bar with the AI link state, date, clock and live readouts
  - system diagnostic gauges (CPU, memory, storage, temperature) and GPIO devices on the left
  - the assistant in the centre: an animated core that spins up while it thinks, turns amber when it needs your authorization, and red on errors
  - app modules on the right (Watch, Play, Stream, AI, Smart, System)
  - a dock of favourites along the bottom
- **Assistant**: type at the command line (or press `/`, or **Y** on a gamepad).
  - It checks the Pi's health, reads logs, restarts services, updates and cleans up the system, opens apps and switches GPIO devices.
  - It uses Claude when the Pi is online and a local Ollama model when it isn't.
  - Shell commands and applying updates show an **Authorize / Deny** card first.
  - It can speak its replies, using the browser's voices or `espeak-ng`.
- **Customize** (palette icon in the dock):
  - the assistant's name (JARVIS by default) and your name
  - spoken replies and the boot sequence
  - HUD colour (cyan, gold, red, green, violet, white or any custom colour)
  - background (holo grid, hex mesh, deep space, plain or an image URL)
  - tile size, visible modes and apps, dock favourites, AI settings and GPIO devices

Install it as your normal user, on Raspberry Pi OS Bookworm with the default
labwc desktop:

```bash
cd ~/raspberrypi-dashboard-server
scripts/pideck-install.sh --apps          # add --ollama for offline AI, --keep-panel to keep the taskbar
```

Then log out and back in. To remove it: `scripts/pideck-uninstall.sh`.

**Cloud AI sign-in.** Run `ant auth login` on the Pi (browser sign-in to an
Anthropic Console account, no key to copy), or put `ANTHROPIC_API_KEY=...` in
`~/.config/pideck/env` and `chmod 600` it. Cloud requests are billed to that
account. Without either, the agent uses the local model.

**How it's built.** `pideck/server.py` is a small Flask app on
`127.0.0.1:8765` only. It rejects requests whose Host isn't localhost and
requires a per-start random token on every request that changes something, so
web pages you visit can't drive it. The agent loop (`pideck/agent.py`) runs on
the Pi and calls the Claude Messages API directly, because its tools act on
the Pi and need your on-screen approval. In-launcher installs, updates and
service restarts use `sudo -n`, which works for the default Pi user (it has
passwordless sudo); for other users those actions report an error.

## Security note

There's no authentication. Anyone who can reach the port can see your Pi's
stats, so keep it on a trusted LAN or put it behind a reverse proxy with auth.

## Tests

```bash
.venv/bin/pip install pytest
.venv/bin/pytest
```
