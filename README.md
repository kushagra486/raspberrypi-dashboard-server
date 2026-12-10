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
  - a **menu** down the left edge with an icon for each area: Home, Apps, AI Router, Phone, Storage, GitHub, Cheat sheet, Customize and Power. Alt+1 to Alt+9 jump straight to each one; on small screens the menu moves to the bottom.
- **Cheat sheet**: every feature and voice phrase, in sections and searchable. Open it from the menu, with **?** or **F1**, or by saying "cheat sheet" or "what can you do". Tapping a phrase puts it in the command line.
- **Icons and motion**: line icons throughout, drawn as SVG and tinted with the HUD colour. Panels slide in, tiles rise in sequence, and a voice wave dances round the core while JARVIS listens or speaks.
  - Customize → Look → **Motion** chooses Full, Lite (lighter on the Pi) or Off.
  - Animations pause and the stats stop polling while another app covers JARVIS. Nothing that moves uses blur or animated filters, so it stays smooth on the Pi.
- **Assistant**: type at the command line (or press `/`, or **Y** on a gamepad).
  - It checks the Pi's health, reads logs, restarts services, updates and cleans up the system, opens apps and switches GPIO devices.
  - It uses free cloud models when the Pi is online (see Free cloud AI below), Claude if you have it, and a local Ollama model as the last resort.
  - Shell commands and applying updates show an **Authorize / Deny** card first.
  - It can speak its replies, using the browser's voices or `espeak-ng`, and listen for "Hey Jarvis" (see Voice below).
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

Install flags:

| Flag | What it adds |
| --- | --- |
| `--apps` | Emulators, streaming and media apps |
| `--ollama` | Ollama, for offline AI |
| `--models` | Ollama plus the local models that fit your Pi's memory |
| `--voice` | Wake word and offline speech recognition (openWakeWord + Vosk) |
| `--whisper` | faster-whisper, for more accurate (slower) speech recognition |
| `--phone` | KDE Connect, to pair your Android phone |
| `--keep-panel` | Keeps the stock taskbar |

For everything: `scripts/pideck-install.sh --apps --models --voice`.

### Voice

- Say **"Hey Jarvis"** while voice standby is on, then your command. A chime
  plays and the core glows while it listens.
- The **VOICE** chip in the top bar turns standby on or off. The mic button
  next to the command line listens once, without the wake word.
- Everything runs offline on the Pi. Audio isn't recorded or sent anywhere;
  only the text it hears goes to the assistant.
- Customize → Voice sets the wake engine (openWakeWord, or a Vosk phrase of
  your own), speech engine (Vosk or Whisper), sensitivity and microphone.

#### Hands-free commands

These work instantly and offline, with no AI model. A spoken question is
always answered aloud. If no launcher page is open, the Pi still answers
through its speaker.

| Say | Does |
| --- | --- |
| "shut down", "restart the Pi", "log out" | Asks "…? Say yes or no.", then listens again without the wake word. Nothing happens without a spoken yes within 30 seconds. |
| "yes" / "no" | Also answers JARVIS's approval cards. |
| "bluetooth on/off", "connect my DiscoBar", "disconnect X1", "bluetooth devices" | Bluetooth power, and paired speakers or headphones. |
| "wifi on", "am I online", "what's my IP", "connect to wifi Home" | Wi-Fi. Turning Wi-Fi off or switching networks asks first. |
| "switch sound to HDMI", "fix the sound", "what's the volume", "max volume" | Sound output. "Fix the sound" also repairs the HDMI speaker being missed at boot; this runs once by itself at start-up. |
| "screen off/on", "brightness 60", "dimmer", "what resolution" | Screen. Any later voice command turns the screen back on. |
| "new tab", "close tab", "go back", "scroll down", "zoom in", "full screen" | Keys for the window in front (the browser). |
| "close Firefox" | Asks first. |
| "play lo-fi beats", "skip ahead 30 seconds", "rewind 10 seconds" | Music and video. Plus the usual pause, next, volume up and mute commands. |
| "what time is it", "what's the date", "how hot is the Pi", "system status" | Quick answers. |

"Hey Friday", "Hey JARVIS" and "NØVA" in front of a command are all fine.
From the phone, shutdown, restart and log-out are refused: say them at the Pi.

### Local AI models

`--models` pulls small open models from Ollama, picked by the Pi's RAM, and
gives each a job:

| Job | 8 GB Pi | 4 GB Pi |
| --- | --- | --- |
| Assistant (offline) | qwen2.5:3b | qwen2.5:1.5b |
| Quick answers | llama3.2:1b | qwen2.5:0.5b |
| Code | qwen2.5-coder:1.5b | qwen2.5:1.5b |
| Files (summaries, sorting) | llama3.2:1b | qwen2.5:1.5b |

Customize → Local AI models shows what's installed and lets you download,
remove or reassign models (gemma3:1b, qwen3:1.7b, llama3.2:3b and phi4-mini are
also listed). Run `.venv/bin/python -m pideck.models setup` to set them up later.

### Free cloud AI, with a local fallback

The assistant runs on free API models so the Pi's CPU and memory stay free for
you. It tries each provider in order and moves on when one is rate limited,
out of quota or offline; a provider that hit a limit rests until its limit
resets, then JARVIS goes back to it.

| Order | Provider | Free key | Notes |
| --- | --- | --- | --- |
| 1 | Google Gemini (Flash) | aistudio.google.com/apikey | Largest free tier; Google may use free-tier prompts to improve its models |
| 2 | Groq | console.groq.com/keys | Very fast; small per-minute limits, so it gets the core tool set |
| 3 | OpenRouter | openrouter.ai/keys | Uses the `openrouter/free` router, never a paid model |
| 4 | Mistral | console.mistral.ai/api-keys | Free "Experiment" plan |
| 5 | NVIDIA NIM | build.nvidia.com/settings/api-keys | Free developer access (about 40 requests a minute) |
| 6 | Cloudflare Workers AI | dash.cloudflare.com/profile/api-tokens | Daily free allowance; enter `ACCOUNT_ID:API_TOKEN` |
| 7 | Claude | — | Used if an Anthropic key or Claude login is present |
| 8 | Local (Ollama) | — | Always last; works offline |

**AI Router.** With routing "By task" (the default), JARVIS sorts each
question before sending it: quick questions go to Groq first, code to NVIDIA
NIM, long reasoning to OpenRouter's free models, writing to Gemini, and
questions about the Pi to the provider with the full tool set. The **AI
Router** app (🧭, AI mode) lists the models, which question went to which
model, what was skipped and why, and lights up the one answering right now.
"Fixed order" uses the table above for every question.

Add keys in **Customize → AI** on the Pi's own screen: paste the key, then
**Test**. Keys are saved to `~/.config/pideck/env` (mode 600), never in the
repo and never shown again in the UI. Customize → AI → Backend can also pin
JARVIS to local only.

The local model is kept small and capped: on 4 GB Pis Ollama gets two cores,
at most 1.8 GB of memory, low CPU and disk priority, and unloads after a
minute idle. Besides being the fallback, it does the nightly housekeeping
below, so data about your Pi stays on the Pi.

### Phone control

The phone bridge (PiDeck → Phone) also gives a paired phone the Pi's live
dashboard: CPU, memory, temperature, disk, alerts, failed services, the
housekeeping summary and the AI Router's recent routes. With **Allow phone
control** switched on (it is off by default), the NØVA app can also:

- **RAM boost**: unload the local AI model and list the apps using the most memory
- **Clean storage**: caches and the Trash only (anything else must be cleaned on the Pi)
- **AI mode**: auto, cloud or local, and routing by task or fixed order
- **Talk to JARVIS** from the phone's microphone; actions that need approval
  show the same Authorize / Deny card on the phone

Each control action shows a notice on the Pi's screen. Only phones on your
home network with the bridge key can connect.

### Smart features

Customize → Smart features turns these on or off:

- **Health alerts**: every minute PiDeck checks power (under-voltage), heat,
  disk space, memory, failed services and unhealthy containers. Problems pop
  up on screen and can be spoken; each kind repeats at most every 30 minutes
  to 6 hours. Ask
  "any alerts?" or "is everything ok?".
- **Nightly housekeeping** (03:30 by default, only when the Pi is idle):
  PiDeck collects disk use, clean-up candidates, failed services and the
  day's log errors into a short report. The smallest local model adds notes
  only when enough memory is free, so it never pushes the desktop into swap. See it under Storage →
  Housekeeping report; **Clean up with JARVIS** asks before deleting anything.
- **Morning briefing** (off by default): weather, reminders, GitHub, disk,
  temperature and overnight alerts, shown and spoken at the time you pick.
  "Good morning" or "briefing" gives it any time.
- **Memory**: "remember that my sister is Riya", "what do you remember",
  "forget about Riya". JARVIS uses these notes in its answers; when the model
  itself wants to remember something, it asks you first. Notes are stored in
  `~/.config/pideck/memory.json` and listed in Customize.

### Computer control

The assistant can open websites, files and apps; set the volume; list and stop
programs; type text into the focused window; check Wi-Fi; list and disable
startup services; and reboot, shut down or suspend. Stopping a program,
typing, power actions, disabling services, clean-ups and file moves always ask
you to **Authorize** first.

### Phone

The **Phone** app (in the dock, and a 📱 battery chip in the top bar) shows your
Android phone two ways. You can use either or both.

- **NØVA**: on the Pi, open Phone and tick **Accept updates from my phone**,
  then **Show key**. In the [NØVA app](https://github.com/kushagra486/andorid-ai-Standby-)
  (v1.0.3 or later) open Settings → PiDeck and enter the address and key. While
  NØVA is on screen it sends battery, Wi-Fi, music, weather, next event,
  timers, reminders and which apps have notifications every minute
  (notification text only if you turn that on). NØVA gets the Pi's
  temperature, CPU, memory and disk back: ask it "how's the Pi?".
- **KDE Connect**: install with `--phone`, install KDE Connect on the phone
  (Play Store or F-Droid), and pair from the Phone panel. You get battery and
  notifications, and can ping, ring (find) or send a link to the phone.
- **Other apps**: Tasker, MacroDroid or HTTP Shortcuts can send the same JSON
  to the bridge; the panel shows an example.

The bridge listens on port 8766 on your home network only, needs the key,
locks out a device after repeated wrong keys, and can only display what the
phone sends: nothing on the Pi can be changed through it. **New key** cuts off
phones using the old one. You can also ask the assistant "what's my phone's
battery?" or "ring my phone".

### Storage

The **Storage** app (also in the dock) works like ncdu, BleachBit and
czkawka in one place:

- **Drives**: every disk and USB stick, with usage; mount unmounted ones.
- **Scan**: indexes your home folder (or a drive) and shows space by type
  (video, images, code, documents…), the biggest folders and files, your code
  projects with their build output size, and installed software by size.
- **Clean-up**: finds caches, the Trash, old downloads, duplicate files,
  stale build folders (`node_modules`, `target`, `.venv`…), big files you
  haven't opened in months, empty folders and broken links. Tick what to remove
  and confirm. Files go to the Trash, so you can restore them; only caches and
  build output (which rebuild themselves) are deleted outright.
- **Sort**: previews moving a messy folder's files into Pictures, Music,
  Videos, Documents and so on (or subfolders by type or month), then applies
  it. **Undo** puts everything back.

It never reads, moves or deletes keys and private settings (`.ssh`, `.gnupg`,
`.env`, `*.pem`, `~/.config/pideck` and the like). You can also ask the
assistant: "what's using my space?", "clean up my Pi", "sort my Downloads".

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

### Connectivity, AI usage, GitHub and web search

- **Connectivity** (menu, or the Wi-Fi / Bluetooth / speaker icons at the top right): one panel with
  Wi-Fi (on/off, networks in range, join with the password typed in the panel, forget), Bluetooth
  (on/off, find devices in pairing mode, pair, connect, disconnect, forget), sound (output, volume,
  mute, Fix sound), screen brightness where the screen allows it, airplane mode and the network
  details. Wi-Fi passwords go straight to NetworkManager; PiDeck doesn't store or log them, and the
  assistant never sees them. Turning Wi-Fi off asks first when there's no network cable.
- **AI usage today** (home screen): a bar per AI provider showing today's requests against its daily
  allowance, what's left and when it resets. Groq reports its exact limit with every answer ("live");
  OpenRouter says whether the key is on the free tier (50 a day) or has credit (1,000 a day); the others
  use their published free-tier figures. Set your own daily limit per provider in Customize → AI.
  Only counts are kept (`~/.config/pideck/usage.json`, one week), never questions or answers.
- **GitHub**: a home-screen card with the latest Actions runs (passed, failed, running) and commits,
  and a GitHub panel with Overview (notifications, pull requests, repos), Actions (re-run, re-run failed
  jobs, cancel), History (commits per repo, activity) and Settings (account, git name and email,
  https or ssh, which repos to watch, the home card, sign out). It uses the GitHub CLI's own sign-in.
- **Web search bar** (top centre, Ctrl+K): words search with the engine picked beside it (Google,
  DuckDuckGo, Bing, Brave, YouTube, Wikipedia…); an address opens the site; bookmarks are suggested.

## JARVIS OS

JARVIS OS turns the Pi into a JARVIS machine. It boots past a JARVIS splash
straight into the JARVIS shell (PiDeck), running as a login session of its own,
with no Pi taskbar or desktop underneath. Raspberry Pi OS stays underneath, so
`apt` updates and every app keep working.

**On a Pi you already have** (install PiDeck first):

```bash
scripts/jarvis-os-install.sh      # --no-splash, --no-autologin
sudo reboot
```

- **Power** in the dock has Restart, Shut down, Sleep, Log out and Classic desktop.
- Log out reaches the login screen, where **Raspberry Pi Desktop** is the stock
  Pi desktop again (PiDeck no longer takes it over).
- `scripts/jarvis-os-uninstall.sh` puts back the Pi desktop and boot splash.

**As a fresh SD card image.** `.github/workflows/jarvis-os-image.yml` builds a
Raspberry Pi OS (trixie, 64-bit) desktop image with pi-gen, using the custom
stage in `os/image/stage-jarvis`. That stage adds:

- Brave (the default browser), Chromium, Kodi, VLC, KDE Connect and the Piper voice.
- PiDeck and JARVIS OS, set up by the same two install scripts.
- A first-boot service that installs Ollama and JARVIS's local model once the
  Pi is online. It needs a server running, so it can't be baked into the image.

To build it:

1. Add a repository secret `JARVIS_OS_PASSWORD`, the image's login password.
2. Run **Actions → JARVIS OS image → Run workflow**. GitHub only lists a manual
   workflow once it is on the default branch.
3. The run takes 1–2 hours. Download the `jarvis-os-image` artifact and write the
   `.img.xz` file with Raspberry Pi Imager.

The first user gets passwordless sudo, as on a stock Pi, because the
launcher's installs and updates use it.

## Security note

There's no authentication. Anyone who can reach the port can see your Pi's
stats, so keep it on a trusted LAN or put it behind a reverse proxy with auth.

## Tests

```bash
.venv/bin/pip install pytest
.venv/bin/pytest
```

### Cloudflare

The **Cloudflare** menu item connects the Pi to your Cloudflare account with Cloudflare's own
tool, wrangler (install it once with `scripts/install-wrangler.sh`; it goes in
`~/.local/share/pideck/wrangler`, not your home folder).

- **Sign in** opens Cloudflare's page in the Pi's browser; press Allow. There is no key to copy:
  wrangler keeps the sign-in and refreshes it. PiDeck asks wrangler for the current token only
  when it calls Cloudflare, keeps it in memory, and never sends it to the page or the assistant.
- **Workers AI**: once signed in, JARVIS uses Cloudflare's free daily allowance as one of its
  AIs (no `CLOUDFLARE_API_TOKEN` needed; a saved token still takes priority). It shows in AI usage.
- **Workers**: your Workers, newest first, with a link to each and to the dashboard. The NØVA
  app's Worker (`andorid-ai-standby`) is listed first with its health.
- Pick another account if your login has several; **Sign out** runs `wrangler logout`.
