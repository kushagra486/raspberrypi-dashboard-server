"use strict";

const TOKEN = document.querySelector('meta[name="pideck-token"]').content;
const MODE_LABELS = {
  home: "Home", apps: "Apps", work: "Work", watch: "Watch", play: "Play", stream: "Stream",
  ai: "AI", smart: "Smart", system: "System",
};
const SWATCHES = ["#35d0ff", "#ffc94a", "#ff4b4b", "#5dffb0", "#a07cff", "#e8f4ff"];
const PRESETS = ["grid", "hex", "stars", "plain"];
const QUICK = [
  ["chart", "Status report", "system status"],
  ["download", "Check for updates", "Check whether there are system updates, without installing anything yet."],
  ["cpu", "What's using the CPU?", "What is using the most CPU and memory right now?"],
  ["drive", "Free up space", "How much disk space is free, and what could I clean up?"],
  ["book", "Cheat sheet", null],
];
const state = { settings: null, apps: [], mode: "home", session: null, stats: null, booted: false };

// ---------- helpers ----------

async function api(path, options = {}) {
  const init = { ...options, headers: { "X-PiDeck-Token": TOKEN, ...(options.headers || {}) } };
  if (init.body && typeof init.body !== "string") {
    init.body = JSON.stringify(init.body);
    init.headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok && !data.message) data.message = `Request failed (${res.status})`;
  data.httpOk = res.ok;
  return data;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) node.append(c);
  return node;
}

function svg(tag, attrs = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

let toastTimer;
function toast(text) {
  const t = document.getElementById("toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 4000);
}

const fmtBytes = (n) => {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)} ${units[i]}`;
};
const fmtUptime = (s) => `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
const assistantName = () => state.settings?.appearance.assistant_name || "Assistant";

// ---------- appearance ----------

function applyAppearance() {
  const a = state.settings.appearance;
  const root = document.documentElement;
  root.dataset.tiles = a.tile_size;
  root.dataset.motion = a.motion || "full";
  root.style.setProperty("--accent", a.accent);
  const wp = document.getElementById("wallpaper");
  if (/^https:\/\//.test(a.wallpaper)) {
    wp.removeAttribute("data-preset");
    wp.style.backgroundImage = `url("${encodeURI(a.wallpaper)}")`;
  } else {
    wp.style.backgroundImage = "";
    wp.dataset.preset = PRESETS.includes(a.wallpaper) ? a.wallpaper : "grid";
  }
  document.getElementById("readouts").hidden = !a.show_stats;
  document.getElementById("assistant-name").textContent = assistantName().toUpperCase();
  document.title = assistantName();
  setLink(null);
}

function setLink(backend) {
  const chip = document.getElementById("link-status");
  const s = state.settings;
  const local = backend ? backend === "local" : s.ai.backend === "local" || !s.cloud_ready;
  chip.textContent = local ? "LOCAL AI" : backend ? `ONLINE · ${backend.toUpperCase()}` : "ONLINE";
  chip.className = "chip " + (local ? "local" : "online");
}

function tickClock() {
  const a = state.settings?.appearance || { clock_24h: true };
  const now = new Date();
  document.getElementById("clock").textContent = now.toLocaleTimeString([], {
    hour: "2-digit", minute: "2-digit", hour12: !a.clock_24h,
  });
  document.getElementById("date").textContent =
    now.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" });
}

function greeting() {
  const h = new Date().getHours();
  const part = h < 5 ? "Good evening" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  const name = state.settings.appearance.user_name;
  return `${part}${name ? ", " + name : ""}. All systems are online. How can I help?`;
}

// ---------- the core ----------

function buildTicks() {
  const g = document.getElementById("ticks");
  for (let i = 0; i < 72; i++) {
    const long = i % 6 === 0;
    const a = (i / 72) * Math.PI * 2;
    const r1 = 100, r2 = long ? 108 : 104;
    g.append(svg("line", {
      x1: 150 + r1 * Math.cos(a), y1: 150 + r1 * Math.sin(a),
      x2: 150 + r2 * Math.cos(a), y2: 150 + r2 * Math.sin(a),
    }));
  }
}

const CORE_TEXT = { listening: "Listening", transcribing: "Transcribing", idle: "Standing by", thinking: "Processing", speaking: "Speaking", alert: "Awaiting authorization", error: "Link error" };
function setCore(mode) {
  const core = document.getElementById("core");
  core.className = `core ${mode}`;
  document.getElementById("core-state").textContent = CORE_TEXT[mode];
  updateAbort();
}

// The ■ stop button shows while JARVIS is thinking, speaking or waiting on an approval.
function updateAbort() {
  const b = document.getElementById("abort");
  if (b) b.hidden = !((state.busy || 0) > 0 || /thinking|speaking|alert/.test(document.getElementById("core").className));
}

document.getElementById("core").addEventListener("click", () => document.getElementById("command-input").focus());

// ---------- voice ----------

function pickVoice() {
  const voices = window.speechSynthesis?.getVoices() || [];
  return voices.find((v) => v.lang === "en-GB" && /male|daniel|george|arthur/i.test(v.name))
    || voices.find((v) => v.lang === "en-GB") || voices.find((v) => v.lang.startsWith("en")) || null;
}

// spoken: the question was spoken, so the answer is always said aloud (hands-free).
// listen: JARVIS asked a yes/no question, so the mic opens again once it has finished talking.
function speak(text, { spoken = false, listen = false } = {}) {
  if (!(state.settings.appearance.voice || spoken) || !text) return;
  // JARVIS's own voice, made on the Pi (Piper's British male voice, else espeak-ng).
  // The server pauses the wake word while it talks and sends "speech" events.
  if (state.settings.speech_engine) {
    api("/api/speak", { method: "POST", body: { text, listen_after: listen } });
    return;
  }
  const picked = pickVoice();
  if (!picked) return;
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.voice = picked; u.rate = 1.02; u.pitch = 0.9;
  u.onstart = () => { setCore("speaking"); pauseVoice(true); };
  u.onend = u.onerror = () => {
    setCore("idle"); pauseVoice(false);
    if (listen && voice.state === "standby") api("/api/voice/listen", { method: "POST" });
  };
  speechSynthesis.speak(u);
}

// ---------- stats ----------

const GAUGE_R = 46, GAUGE_C = 2 * Math.PI * GAUGE_R;
function gauge(label, pct, text, hot) {
  const box = document.getElementById("gauges");
  let g = box.querySelector(`[data-gauge="${label}"]`);
  if (!g) {
    const ring = svg("svg", { viewBox: "0 0 110 110" });
    ring.append(svg("circle", { cx: 55, cy: 55, r: GAUGE_R, class: "track" }));
    ring.append(svg("circle", { cx: 55, cy: 55, r: GAUGE_R, class: "val", "stroke-dasharray": GAUGE_C, "stroke-dashoffset": GAUGE_C }));
    g = el("div", { class: "gauge", "data-gauge": label }, ring, el("div", { class: "num" }), el("div", { class: "lbl" }, label));
    box.append(g);
  }
  g.classList.toggle("hot", !!hot);
  g.querySelector(".num").textContent = text;
  // Set after the first paint so a new gauge sweeps up from zero.
  requestAnimationFrame(() => g.querySelector(".val").setAttribute("stroke-dashoffset",
    GAUGE_C * (1 - Math.min(Math.max(pct, 0), 100) / 100)));
  return g;
}

async function loadStats() {
  if (document.documentElement.classList.contains("asleep") && state.stats) return;   // nobody is looking
  try { state.stats = await api("/api/stats"); } catch { return; }
  const s = state.stats;
  if (!s.cpu) return;
  const temp = s.cpu.temperature_c;
  const ip = s.network.find((n) => n.ipv4)?.ipv4 || "offline";
  gauge("CPU", s.cpu.percent, `${Math.round(s.cpu.percent)}%`, s.cpu.percent > 90);
  gauge("Memory", s.memory.percent, `${Math.round(s.memory.percent)}%`, s.memory.percent > 90);
  gauge("Storage", s.disk.percent, `${Math.round(s.disk.percent)}%`, s.disk.percent > 90);
  gauge("Core temp", temp == null ? 0 : temp, temp == null ? "n/a" : `${Math.round(temp)}°`, temp >= 75);
  const rows = [
    ["Host", s.hostname], ["Address", ip], ["Uptime", fmtUptime(s.uptime_seconds)],
    ["Load", s.cpu.load_avg.filter((x) => x != null).join("  ") || "n/a"],
    ["Memory", `${fmtBytes(s.memory.used)} / ${fmtBytes(s.memory.total)}`],
    ["Storage", `${fmtBytes(s.disk.used)} / ${fmtBytes(s.disk.total)}`],
  ];
  document.getElementById("sysinfo").replaceChildren(...rows.flatMap(([k, v]) => [el("dt", {}, k), el("dd", { title: v }, v)]));
  document.getElementById("readouts").replaceChildren(...[
    el("span", {}, icon("cpu"), el("b", {}, `${Math.round(s.cpu.percent)}%`)),
    el("span", {}, icon("layers"), el("b", {}, `${Math.round(s.memory.percent)}%`)),
    temp == null ? null : el("span", { class: temp >= 75 ? "hot" : "" }, icon("thermo"), el("b", {}, `${temp}°C`)),
  ].filter(Boolean));   // the IP address is in Diagnostics and Connectivity; the top bar keeps room for the clock
}

// ---------- devices ----------

async function loadDevices() {
  const devices = await api("/api/gpio");
  const box = document.getElementById("devices");
  if (!Array.isArray(devices) || devices.length === 0) {
    box.replaceChildren(
      el("p", { class: "hint" }, "No devices linked. Add lamps, fans or relays on the Pi's GPIO pins."),
      el("button", { onclick: () => openPanel("customize") }, "+ Link a device"));
    return;
  }
  box.replaceChildren(...devices.map((d) => el("button", {
    class: "device" + (d.on ? " on" : ""),
    onclick: async () => {
      const r = await api(`/api/gpio/${d.pin}`, { method: "POST", body: { on: !d.on } });
      if (!r.ok) toast(r.message);
      loadDevices();
    },
  }, el("span", {}, d.icon || "🔌"), el("span", {}, d.name), el("span", { class: "dot", title: d.on == null ? "unknown" : d.on ? "on" : "off" }))));
}

// ---------- apps and dock ----------

function visibleApps() {
  const hidden = new Set(state.settings.hidden_apps);
  return state.apps.filter((a) => !hidden.has(a.id));
}

function appIcon(app) {
  const known = APP_ICONS[app.id];
  const fallback = () => {
    if (!known) return el("span", { class: "icon", "aria-hidden": "true" }, app.icon || "▫️");
    const node = icon(known[0], "icon");
    if (known[1]) node.style.setProperty("--tint", known[1]);
    return node;
  };
  if (!app.icon_url) return fallback();
  return el("img", { class: "logo", src: app.icon_url, alt: "", loading: "lazy",
    onerror: (e) => e.target.replaceWith(fallback()) });
}

function tile(app, i = 0) {
  return el("button", {
    style: `--i:${Math.min(i, 24)}`,
    class: "tile" + (app.installed ? "" : " missing"),
    title: app.note || (app.installed ? app.name : `${app.name} (not installed)`),
    onclick: () => openApp(app),
  },
  appIcon(app),
  el("span", { class: "label" }, app.name),
  !app.installed && el("span", { class: "badge" }, "GET"));
}

function shownModes() {
  const modes = state.settings.modes.filter((m) => MODE_LABELS[m]);
  // Apps and Work arrived later; add them for settings saved before.
  for (const m of ["work", "apps"]) if (!modes.includes(m)) modes.splice(modes.indexOf("home") + 1, 0, m);
  return modes;
}

function renderModes() {
  document.getElementById("modes").replaceChildren(...shownModes().map((m) =>
    el("button", {
      role: "tab", "aria-selected": String(m === state.mode),
      onclick: () => { state.mode = m; renderModes(); renderTiles(); },
    }, MODE_LABELS[m])));
}

async function renderTiles() {
  if (state.mode === "apps") {
    if (!allApps.loaded) {
      const inst = await api("/api/installed");
      allApps.list = inst.apps || [];
      allApps.groups = ["All", ...(inst.groups || []).filter((g) => allApps.list.some((a) => a.group === g))];
      allApps.loaded = true;
    }
    document.getElementById("tiles").replaceChildren(...allApps.list.map((a, i) => tile({
      name: a.name, note: a.comment || a.name, installed: true, icon: "▫️",
      icon_url: a.has_icon ? `/api/installed/${encodeURIComponent(a.id)}/icon` : null,
      desktopId: a.id,
    }, i)));
    return;
  }
  const apps = visibleApps();
  const list = state.mode === "home"
    ? apps.filter((a) => a.installed && !a.builtin)
    : apps.filter((a) => a.mode === state.mode);
  document.getElementById("tiles").replaceChildren(...(list.length ? list.map(tile)
    : [el("p", { class: "hint" }, "Nothing installed here yet. Pick a mode above to find apps to install.")]));
}

// The dock holds your favourite apps; the menu on the left holds the rest of JARVIS OS.
function renderDock() {
  const apps = visibleApps();
  const favs = state.settings.favorites.map((id) => apps.find((a) => a.id === id)).filter(Boolean);
  const item = (node, label, onclick) => el("button", { onclick, "aria-label": label }, node, el("span", { class: "tip" }, label));
  const allapps = state.apps.find((a) => a.id === "allapps");
  document.getElementById("dock").replaceChildren(
    ...favs.map((a) => item(appIcon(a), a.name, () => openApp(a))),
    favs.length ? el("span", { class: "sep" }) : null,
    allapps && !favs.includes(allapps) ? item(icon("grid", "icon"), "All apps", () => openPanel("allapps")) : null,
    item(icon("book", "icon"), "Cheat sheet", () => openPanel("cheatsheet")),
  );
}

async function openApp(app) {
  if (app.desktopId) return openInstalled({ id: app.desktopId });
  if (app.builtin === "github") return openPanel("github");
  if (app.builtin === "agent") return document.getElementById("command-input").focus();
  if (app.builtin === "smart") return document.querySelector("#devices button")?.focus();
  if (app.builtin === "stats") return sendChat("Give me a full status report on the Pi.");
  if (app.builtin === "customize") return openPanel("customize");
  if (app.builtin === "storage") return openPanel("storage");
  if (app.builtin === "phone") return openPanel("phone");
  if (app.builtin === "allapps") return openPanel("allapps");
  if (app.builtin === "power") return openPanel("power");
  if (app.builtin === "airouter") return openPanel("airouter");
  if (!app.installed) {
    if (!app.package) return toast(app.note || `${app.name} isn't installed.`);
    if (!confirm(`${app.name} isn't installed. Install the "${app.package}" package now? This can take a few minutes.`)) return;
    toast(`Installing ${app.package}…`);
    const r = await api(`/api/apps/${encodeURIComponent(app.id)}/install`, { method: "POST" });
    toast(r.message);
    if (r.ok) await loadApps();
    return;
  }
  const r = await api(`/api/launch/${encodeURIComponent(app.id)}`, { method: "POST" });
  toast(r.message);
}

// ---------- panels ----------

function openPanel(name) {
  closePanels();
  const panel = document.getElementById(`panel-${name}`);
  if (!panel) return;
  panel.hidden = false;
  document.getElementById("scrim").hidden = false;
  markRail(name);
  if (name === "cheatsheet") renderCheats();
  if (name === "customize") fillCustomize();
  if (name === "storage") loadStorage();
  if (name === "phone") loadPhone();
  if (name === "allapps") loadAllApps();
  if (name === "github") loadGitHub();
  if (name === "connect") loadConnect();
  if (name === "cloudflare") loadCloudflare();
  if (name === "airouter") loadRouter();
  panel.querySelector("input, select, button:not(.close)")?.focus();
}

function closePanels() {
  document.querySelectorAll(".panel").forEach((p) => (p.hidden = true));
  document.getElementById("scrim").hidden = true;
  markRail("home");
}

document.addEventListener("click", (e) => {
  if (e.target.closest("[data-close]") || e.target.id === "scrim") closePanels();
});

// ---------- assistant ----------

function addMsg(kind, text) {
  const log = document.getElementById("log");
  const node = el("div", { class: `msg ${kind}` }, text);
  log.append(node);
  while (log.children.length > 60) log.firstChild.remove();
  log.scrollTop = log.scrollHeight;
  return node;
}

function showResult(r, thinking) {
  thinking?.remove();
  if (!r.httpOk && !r.events) { setCore("error"); return addMsg("notice", r.message); }
  state.session = r.session;
  if (r.backend && r.backend !== "instant") setLink(r.backend);
  const said = [];
  for (const ev of r.events || []) {
    if (ev.type === "tool") addMsg("tool", `${ev.name}: ${ev.text.split("\n")[0].slice(0, 120)}`);
    else addMsg(ev.type, ev.text);
    if (ev.type === "assistant") said.push(ev.text);
  }
  if (r.model && r.backend && r.backend !== "instant" && said.length) {
    addMsg("route", `via ${r.backend} · ${r.model}${r.task ? " · " + r.task : ""}`);
  }
  const pending = r.pending || [];
  renderApprovals(pending);
  setCore(pending.length ? "alert" : (r.events || []).some((e) => e.type === "notice") && !said.length ? "error" : "idle");
  if (pending.length) said.push(`I need your OK to run: ${pending.map((p) => p.summary).join("; ").slice(0, 200)}. Say yes or no.`);
  speak(said.join(" "), { spoken: !!r.voice, listen: !!r.expect_reply });
}

function renderApprovals(pending) {
  const box = document.getElementById("approvals");
  if (!pending.length) return box.replaceChildren();
  const decisions = {};
  const finish = async () => {
    if (Object.keys(decisions).length < pending.length) return;
    box.replaceChildren();
    setCore("thinking");
    const thinking = addMsg("thinking", "PROCESSING…");
    showResult(await api("/api/agent/approve", { method: "POST", body: { session: state.session, decisions } }), thinking);
  };
  box.replaceChildren(...pending.map((p) => {
    const card = el("div", { class: "approval" },
      el("strong", {}, p.name === "run_command" ? "Authorization required: command" : "Authorization required"),
      el("code", {}, p.summary),
      p.reason ? el("div", { class: "why" }, p.reason) : null);
    card.append(el("div", { class: "buttons" },
      el("button", { class: "allow", onclick: () => { decisions[p.id] = true; card.remove(); finish(); } }, "Authorize"),
      el("button", { onclick: () => { decisions[p.id] = false; card.remove(); finish(); } }, "Deny")));
    return card;
  }));
  box.querySelector("button")?.focus();
}

const HELP_RE = /^(?:(?:hey |ok )?(?:jarvis|friday)[, ]+)?(?:(?:show|open)(?: me)? (?:the )?cheat ?sheet|cheat ?sheet|help|what can you do\??|show (?:me )?(?:the )?commands|list (?:the )?commands)[.!?]*$/i;

async function sendChat(text, voice = false) {
  if (HELP_RE.test(text.trim())) {
    addMsg("user", text);
    openPanel("cheatsheet");
    const reply = "Here's everything I can do. Say any of these after Hey Friday.";
    addMsg("assistant", reply);
    speak(reply, { spoken: voice });
    return;
  }
  addMsg("user", text);
  setCore("thinking");
  const thinking = addMsg("thinking", "PROCESSING…");
  state.busy = (state.busy || 0) + 1;
  updateAbort();
  try {
    showResult(await api("/api/agent/chat", { method: "POST", body: { session: state.session, text, voice } }), thinking);
  } catch (err) {
    thinking.remove();
    setCore("error");
    addMsg("notice", `Couldn't reach PiDeck: ${err.message}`);
  } finally {
    state.busy = Math.max(0, (state.busy || 0) - 1);
    updateAbort();
  }
}

document.getElementById("command").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = document.getElementById("command-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  sendChat(text);
});

document.getElementById("quick").replaceChildren(...QUICK.map(([ico, label, prompt]) =>
  el("button", { onclick: () => (prompt ? sendChat(prompt) : openPanel("cheatsheet")) }, icon(ico), label)));

// ---------- customize ----------

function fillCustomize() {
  const s = state.settings;
  const f = document.getElementById("customize");
  const a = s.appearance;
  f.assistant_name.value = a.assistant_name;
  f.user_name.value = a.user_name;
  f.voice.checked = a.voice;
  f.boot_animation.checked = a.boot_animation;
  f.accent.value = a.accent;
  f.tile_size.value = a.tile_size;
  f.motion.value = a.motion || "full";
  f.clock_24h.checked = a.clock_24h;
  f.show_stats.checked = a.show_stats;
  const preset = PRESETS.includes(a.wallpaper) ? a.wallpaper : /^https:/.test(a.wallpaper) ? "custom" : "grid";
  f.wallpaper_preset.value = preset;
  f.wallpaper_url.value = preset === "custom" ? a.wallpaper : "";
  document.getElementById("wallpaper-url-row").hidden = preset !== "custom";
  f.backend.value = s.ai.backend;
  f.cloud_model.value = s.ai.cloud_model;
  f.effort.value = s.ai.effort;
  f.alerts_enabled.checked = s.alerts.enabled;
  f.alerts_speak.checked = s.alerts.speak;
  f.alerts_voltage.checked = s.alerts.voltage !== false;
  f.housekeeping_enabled.checked = s.housekeeping.enabled;
  f.housekeeping_time.value = s.housekeeping.time;
  f.briefing_enabled.checked = s.briefing.enabled;
  f.briefing_time.value = s.briefing.time;
  loadProviders();
  loadMemories();
  const v = s.voice;
  f.voice_enabled.checked = v.enabled;
  f.wake_engine.value = v.wake_engine;
  f.wake_word.value = v.wake_word;
  f.wake_phrase.value = v.wake_phrase;
  f.stt.value = v.stt;
  f.whisper_model.value = v.whisper_model;
  f.sensitivity.value = v.sensitivity;
  f.mic.value = v.mic;
  loadModels();
  f.keep_desktop_panel.checked = s.keep_desktop_panel;
  document.getElementById("cloud-status").textContent = s.cloud_ready
    ? "Cloud sign-in found. Cloud requests are billed to your Anthropic Console account."
    : "No cloud sign-in found, so the local model is used. Run `ant auth login` on the Pi (or put ANTHROPIC_API_KEY in ~/.config/pideck/env), then restart PiDeck.";

  const swatches = document.getElementById("swatches");
  swatches.replaceChildren(...SWATCHES.map((c) => {
    const b = el("button", {
      type: "button", style: `background:${c}`, "aria-label": `Colour ${c}`,
      "aria-pressed": String(c.toLowerCase() === f.accent.value.toLowerCase()),
      onclick: () => {
        f.accent.value = c;
        swatches.querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      },
    });
    return b;
  }));

  document.getElementById("mode-checks").replaceChildren(...Object.entries(MODE_LABELS).map(([id, label]) =>
    el("label", { class: "check" }, el("input", { type: "checkbox", name: "mode", value: id, checked: s.modes.includes(id) }), " " + label)));

  const hidden = new Set(s.hidden_apps);
  document.getElementById("app-checks").replaceChildren(...state.apps.map((app) => {
    const star = el("button", {
      type: "button", class: "star", "data-app": app.id, "aria-label": `Put ${app.name} in the dock`,
      "aria-pressed": String(s.favorites.includes(app.id)),
      onclick: () => star.setAttribute("aria-pressed", String(star.getAttribute("aria-pressed") !== "true")),
    }, "★");
    return el("label", {}, el("input", { type: "checkbox", name: "app", value: app.id, checked: !hidden.has(app.id) }), star, `${app.icon || ""} ${app.name}`);
  }));

  document.getElementById("gpio-rows").replaceChildren();
  s.gpio_devices.forEach(addGpioRow);
}

function addGpioRow(dev = { icon: "💡", name: "", pin: 17 }) {
  const remove = el("button", { type: "button", "aria-label": "Remove device" }, "✕");
  const row = el("div", { class: "gpio-row" },
    el("input", { name: "g_icon", value: dev.icon, maxlength: "4", "aria-label": "Icon" }),
    el("input", { name: "g_name", value: dev.name, placeholder: "Desk lamp", "aria-label": "Name" }),
    el("input", { name: "g_pin", type: "number", min: "0", max: "27", value: dev.pin, "aria-label": "BCM pin" }),
    remove);
  remove.addEventListener("click", () => row.remove());
  document.getElementById("gpio-rows").append(row);
}

document.getElementById("add-gpio").addEventListener("click", () => addGpioRow());
document.querySelector('[name="wallpaper_preset"]').addEventListener("change", (e) => {
  document.getElementById("wallpaper-url-row").hidden = e.target.value !== "custom";
});

document.getElementById("customize").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const wallpaper = f.wallpaper_preset.value === "custom" ? f.wallpaper_url.value.trim() : f.wallpaper_preset.value;
  if (f.wallpaper_preset.value === "custom" && !/^https:\/\//.test(wallpaper)) return toast("Image URL must start with https://");
  const modes = [...f.querySelectorAll('[name="mode"]:checked')].map((i) => i.value);
  const shown = new Set([...f.querySelectorAll('[name="app"]:checked')].map((i) => i.value));
  const favorites = [...f.querySelectorAll('.star[aria-pressed="true"]')].map((b) => b.dataset.app);
  const gpio = [...document.querySelectorAll(".gpio-row")].map((r) => ({
    icon: r.querySelector('[name="g_icon"]').value || "🔌",
    name: r.querySelector('[name="g_name"]').value.trim(),
    pin: parseInt(r.querySelector('[name="g_pin"]').value, 10),
  })).filter((d) => d.name && d.pin >= 0 && d.pin <= 27);
  const saved = await api("/api/settings", {
    method: "POST",
    body: {
      appearance: {
        assistant_name: f.assistant_name.value.trim() || "JARVIS",
        user_name: f.user_name.value.trim(), voice: f.voice.checked, boot_animation: f.boot_animation.checked,
        accent: f.accent.value, wallpaper, tile_size: f.tile_size.value, motion: f.motion.value,
        clock_24h: f.clock_24h.checked, show_stats: f.show_stats.checked,
      },
      modes: modes.length ? modes : ["home"],
      hidden_apps: state.apps.map((a) => a.id).filter((id) => !shown.has(id)),
      favorites,
      ai: {
        backend: f.backend.value, cloud_model: f.cloud_model.value.trim(), effort: f.effort.value,
        ...roleChoices(),
      },
      alerts: { enabled: f.alerts_enabled.checked, speak: f.alerts_speak.checked, voltage: f.alerts_voltage.checked },
      housekeeping: { enabled: f.housekeeping_enabled.checked, time: f.housekeeping_time.value || "03:30" },
      briefing: { enabled: f.briefing_enabled.checked, time: f.briefing_time.value || "08:00" },
      voice: {
        enabled: f.voice_enabled.checked, wake_engine: f.wake_engine.value, wake_word: f.wake_word.value,
        wake_phrase: f.wake_phrase.value.trim().toLowerCase() || "hey friday", stt: f.stt.value,
        whisper_model: f.whisper_model.value, sensitivity: parseFloat(f.sensitivity.value),
        mic: f.mic.value.trim() || "default",
      },
      gpio_devices: gpio,
      keep_desktop_panel: f.keep_desktop_panel.checked,
    },
  });
  if (!saved.httpOk) return toast(saved.message);
  await loadSettings();
  if (!state.settings.modes.includes(state.mode)) state.mode = state.settings.modes[0];
  renderModes();
  renderTiles();
  renderDock();
  loadDevices();
  toast("Configuration saved.");
});

// ---------- boot sequence ----------

async function boot() {
  const box = document.getElementById("boot");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (!state.settings.appearance.boot_animation || reduced) return;
  box.hidden = false;
  const log = document.getElementById("boot-log");
  let skip = false;
  const stop = () => (skip = true);
  addEventListener("keydown", stop, { once: true });
  box.addEventListener("click", stop, { once: true });
  const local = state.settings.ai.backend === "local" || !state.settings.cloud_ready;
  const lines = [
    `INITIALIZING ${assistantName().toUpperCase()}`,
    "CORE SYSTEMS ............ ONLINE",
    `TELEMETRY ............... ${state.stats?.cpu ? "ONLINE" : "PENDING"}`,
    `AI LINK ................. ${local ? "LOCAL" : "CLOUD"}`,
    `MODULES ................. ${state.apps.length} LOADED`,
    "",
    "READY.",
  ];
  for (const line of lines) {
    if (skip) break;
    log.textContent += line + "\n";
    await new Promise((r) => setTimeout(r, 260));
  }
  box.classList.add("fade");
  await new Promise((r) => setTimeout(r, skip ? 0 : 500));
  box.hidden = true;
}

// ---------- keyboard, remote and gamepad navigation ----------

function focusables() {
  const panel = [...document.querySelectorAll(".panel")].find((p) => !p.hidden);
  return [...(panel || document).querySelectorAll("button, input, select")]
    .filter((n) => n.offsetParent !== null && !n.disabled);
}

function moveFocus(dir) {
  const items = focusables();
  const cur = document.activeElement;
  if (!items.includes(cur)) return items[0]?.focus();
  const a = cur.getBoundingClientRect();
  const ax = a.left + a.width / 2, ay = a.top + a.height / 2;
  let best = null, bestScore = Infinity;
  for (const n of items) {
    if (n === cur) continue;
    const b = n.getBoundingClientRect();
    const dx = b.left + b.width / 2 - ax, dy = b.top + b.height / 2 - ay;
    const along = { left: -dx, right: dx, up: -dy, down: dy }[dir];
    if (along <= 1) continue;
    const across = dir === "left" || dir === "right" ? Math.abs(dy) : Math.abs(dx);
    const score = along + across * 2.5;
    if (score < bestScore) { bestScore = score; best = n; }
  }
  if (best) { best.focus(); best.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
}

const ARROWS = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down" };
document.addEventListener("keydown", (e) => {
  const active = document.activeElement;
  const typing = ["INPUT", "SELECT"].includes(active?.tagName) && active.type !== "checkbox";
  if (e.key === "Escape" && jarvisBusy()) { e.preventDefault(); abortJarvis(); return; }
  if (e.key === "Escape" || e.key === "BrowserBack") { closePanels(); active?.blur(); return; }
  if (ARROWS[e.key] && !(typing && (e.key === "ArrowLeft" || e.key === "ArrowRight" || active.tagName === "SELECT"))) {
    e.preventDefault();
    moveFocus(ARROWS[e.key]);
  }
  if (!typing && e.key === "/") { e.preventDefault(); document.getElementById("command-input").focus(); }
  if (e.key === "F1" || (!typing && e.key === "?")) { e.preventDefault(); openPanel("cheatsheet"); }
  if (e.altKey && /^[0-9]$/.test(e.key)) { e.preventDefault(); NAV[(Number(e.key) || 10) - 1]?.go(); }
  if ((e.ctrlKey || e.metaKey) && (e.key === "k" || e.key === "K")) { e.preventDefault(); document.getElementById("ws-input").focus(); }
});

// ---------- abort key ----------
// Escape (while JARVIS is busy), the ■ button, Super+Escape anywhere in JARVIS OS, or saying
// "Friday, stop" ends the current answer, the commands JARVIS is running and its voice.

function jarvisBusy() {
  const core = document.getElementById("core").className;
  return (state.busy || 0) > 0 || /thinking|speaking|alert|transcribing/.test(core);
}

async function abortJarvis() {
  window.speechSynthesis?.cancel();
  const r = await api("/api/abort", { method: "POST" });
  if (!r.httpOk) toast(r.message || "Couldn't stop");
}

function onAborted(ev) {
  document.querySelectorAll(".msg.thinking").forEach((m) => m.remove());
  document.getElementById("approvals").replaceChildren();
  setCore("idle");
  pauseVoice(false);
  const what = [ev.turns ? "the answer" : "", ev.commands ? `${ev.commands} command${ev.commands > 1 ? "s" : ""}` : ""].filter(Boolean);
  toast(what.length ? `Stopped ${what.join(" and ")}` : "Stopped");
}

document.getElementById("abort").addEventListener("click", abortJarvis);

// Gamepad: D-pad or left stick moves, A selects, B goes back, Y talks to the assistant.
const pads = { last: {}, lastMove: 0 };
function pollGamepads() {
  for (const gp of navigator.getGamepads ? navigator.getGamepads() : []) {
    if (!gp) continue;
    const pressed = (i) => gp.buttons[i]?.pressed;
    const now = performance.now();
    const ax = gp.axes[0] || 0, ay = gp.axes[1] || 0;
    const dir = pressed(12) || ay < -0.6 ? "up" : pressed(13) || ay > 0.6 ? "down"
      : pressed(14) || ax < -0.6 ? "left" : pressed(15) || ax > 0.6 ? "right" : null;
    if (dir && now - pads.lastMove > 180) { moveFocus(dir); pads.lastMove = now; }
    const prev = pads.last[gp.index] || [];
    const edge = (i) => pressed(i) && !prev[i];
    if (edge(0)) document.activeElement?.click();
    if (edge(1)) closePanels();
    if (edge(3)) document.getElementById("command-input").focus();
    pads.last[gp.index] = gp.buttons.map((b) => b.pressed);
  }
  requestAnimationFrame(pollGamepads);
}

// ---------- voice ----------

const voice = { state: "off" };

function pauseVoice(paused) {
  if (voice.state !== "off") api("/api/voice/pause", { method: "POST", body: { paused } });
}

function chime(up = true) {
  try {
    const ctx = chime.ctx || (chime.ctx = new AudioContext());
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.frequency.setValueAtTime(up ? 660 : 880, ctx.currentTime);
    o.frequency.linearRampToValueAtTime(up ? 990 : 550, ctx.currentTime + 0.12);
    g.gain.setValueAtTime(0.08, ctx.currentTime);
    g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.25);
    o.connect(g).connect(ctx.destination);
    o.start(); o.stop(ctx.currentTime + 0.25);
  } catch { /* no audio output */ }
}

function showVoice(state) {
  voice.state = state;
  const chip = document.getElementById("voice-chip");
  chip.querySelector("span").textContent = { off: "VOICE OFF", standby: "VOICE STANDBY", listening: "LISTENING", transcribing: "TRANSCRIBING" }[state] || state;
  chip.className = `chip voice-chip ${state}`;
  document.getElementById("mic").classList.toggle("live", state === "listening");
  if (state === "listening") { setCore("listening"); chime(true); }
  else if (state === "transcribing") setCore("transcribing");
  else if (["listening", "transcribing"].some((c) => document.getElementById("core").classList.contains(c))) setCore("idle");
}

async function refreshVoice() {
  const st = await api("/api/voice");
  showVoice(st.state || "off");
}

document.getElementById("voice-chip").addEventListener("click", async () => {
  const r = await api("/api/voice", { method: "POST", body: { enabled: !["standby", "listening", "transcribing"].includes(voice.state) } });
  if (!r.httpOk) toast(r.message);
  refreshVoice();
});

document.getElementById("mic").addEventListener("click", async () => {
  const r = await api("/api/voice/listen", { method: "POST" });
  if (!r.httpOk) toast(r.message);
});

function connectEvents() {
  const es = new EventSource("/api/events");
  es.onmessage = (msg) => {
    let ev;
    try { ev = JSON.parse(msg.data); } catch { return; }
    if (ev.type === "voice") showVoice(ev.state);
    else if (ev.type === "heard") { chime(false); sendChat(ev.text, true); }
    else if (ev.type === "aborted") onAborted(ev);
    else if (ev.type === "speech") setCore(ev.state === "start" ? "speaking" : "idle");
    else if (ev.type === "reminder") showReminder(ev.text);
    else if (ev.type === "reminders") refreshTicker();
    else if (ev.type === "alert") { toast(ev.text); addMsg("notice", `⚠ ${ev.text}`); }
    else if (ev.type === "briefing") addMsg("assistant", ev.text);
    else if (ev.type === "route") showRoute(ev.route);
    else if (ev.type === "housekeeping") { if (!document.getElementById("panel-storage").hidden) loadHousekeeping(); }
    else if (ev.type === "phone") { refreshPhoneChip(); if (!document.getElementById("panel-phone").hidden) loadPhone(); }
    else if (ev.type === "voice_error") { toast(ev.text); if (document.getElementById("core").classList.contains("listening")) setCore("idle"); }
  };
}

// ---------- all apps, web, windows, timers ----------

const allApps = { list: [], groups: [], group: "All", loaded: false };

async function loadAllApps() {
  const [inst, br] = await Promise.all([api("/api/installed"), api("/api/browsers")]);
  allApps.list = inst.apps || [];
  allApps.groups = ["All", ...(inst.groups || []).filter((g) => allApps.list.some((a) => a.group === g))];
  const engine = document.getElementById("web-engine");
  if (!engine.options.length) {
    engine.replaceChildren(...(br.engines || []).map((e) => el("option", { value: e, selected: e === "google" }, e)));
  }
  document.getElementById("web-browser").replaceChildren(...(br.browsers || []).map((b) =>
    el("option", { value: b.id, selected: b.default }, b.name + (b.default ? " (default)" : ""))));
  renderAllApps();
  loadBookmarks();
  loadWindows();
  renderTimers();
}

function renderAllApps() {
  const q = document.getElementById("apps-q").value.trim().toLowerCase();
  document.getElementById("apps-groups").replaceChildren(...allApps.groups.map((g) =>
    el("button", { role: "tab", "aria-selected": String(g === allApps.group),
      onclick: () => { allApps.group = g; renderAllApps(); } }, g)));
  const shown = allApps.list.filter((a) =>
    (allApps.group === "All" || a.group === allApps.group)
    && (!q || (a.name + " " + a.comment + " " + a.id).toLowerCase().includes(q)));
  document.getElementById("apps-grid").replaceChildren(...(shown.length ? shown.map((a) =>
    el("button", { class: "tile", title: a.comment || a.name, onclick: () => openInstalled(a) },
      a.has_icon
        ? el("img", { src: `/api/installed/${encodeURIComponent(a.id)}/icon`, alt: "", loading: "lazy",
            onerror: (e) => e.target.replaceWith(el("span", { class: "icon", "aria-hidden": "true" }, "▫️")) })
        : el("span", { class: "icon", "aria-hidden": "true" }, "▫️"),
      el("span", { class: "label" }, a.name)))
    : [el("p", { class: "hint" }, "No app matches.")]));
}

async function openInstalled(app) {
  const r = await api(`/api/installed/${encodeURIComponent(app.id)}/open`, { method: "POST" });
  toast(r.message);
  if (r.ok) closePanels();
}

async function loadBookmarks() {
  const q = document.getElementById("web-q").value.trim();
  const list = await api("/api/bookmarks?q=" + encodeURIComponent(q.includes(".") ? "" : q));
  document.getElementById("bookmarks").replaceChildren(...(Array.isArray(list) ? list.slice(0, 18) : []).map((b) =>
    el("button", { title: b.url, onclick: () => browse({ url: b.url, browser: b.browser }) }, "★ " + (b.title || b.url))));
}

async function browse(req) {
  const r = await api("/api/browse", { method: "POST", body: { browser: document.getElementById("web-browser").value, ...req } });
  toast(r.message);
  if (r.ok) closePanels();
}

document.getElementById("web-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = document.getElementById("web-q").value.trim();
  if (!q) return;
  const looksLikeUrl = /^(https?:\/\/)?[\w-]+(\.[\w-]+)+(\/\S*)?$/i.test(q);
  if (looksLikeUrl) browse({ url: /^https?:/i.test(q) ? q : "https://" + q });
  else browse({ query: q, engine: document.getElementById("web-engine").value });
});
let bmTimer;
document.getElementById("web-q").addEventListener("input", () => { clearTimeout(bmTimer); bmTimer = setTimeout(loadBookmarks, 300); });
document.getElementById("apps-q").addEventListener("input", renderAllApps);

async function loadWindows() {
  const d = await api("/api/desktop");
  const box = document.getElementById("windows");
  const wins = (d.windows || []).filter((w) => !/pideck/i.test(w.title));
  if (!d.windows) {
    box.replaceChildren(el("p", { class: "hint" }, "Window control needs wlrctl (sudo apt install wlrctl)."));
    return;
  }
  const act = async (action, w) => {
    if (action === "close" && !confirm(`Close ${w.title || w.app_id}? Unsaved work there may be lost.`)) return;
    const r = await api("/api/windows", { method: "POST", body: { action, window: w.app_id } });
    toast(r.message);
    if (r.ok && action !== "close") closePanels(); else loadWindows();
  };
  box.replaceChildren(...(wins.length ? wins.map((w) => el("div", { class: "win-item" },
    el("span", { class: "a" }, w.app_id), el("span", { class: "t" }, w.title),
    el("button", { onclick: () => act("focus", w) }, "Show"),
    el("button", { onclick: () => act("minimize", w) }, "Hide"),
    el("button", { class: "warn-btn", onclick: () => act("close", w) }, "Close")))
    : [el("p", { class: "hint" }, "No other windows are open.")]));
}

// timers and the top-bar ticker
const ticker = { reminders: [], fetched: 0, media: null };

function fmtLeft(sec) {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}

function renderTimers() {
  const now = Date.now() / 1000;
  const box = document.getElementById("timers");
  if (box) {
    box.replaceChildren(...(ticker.reminders.length ? ticker.reminders.map((r) => el("div", { class: "win-item" },
      el("span", { class: "a" }, fmtLeft(r.due - now)), el("span", { class: "t" }, r.label),
      el("button", { onclick: async () => { await api("/api/reminders", { method: "POST", body: { cancel: r.id } }); refreshTicker(); } }, "Cancel")))
      : [el("p", { class: "hint" }, "No timers. Or just say “set a timer for 10 minutes”.")]));
  }
  const chip = document.getElementById("timer-chip");
  const next = ticker.reminders[0];
  chip.hidden = !next;
  if (next) {
    const left = next.due - now;
    chip.replaceChildren("⏱ ", el("b", {}, fmtLeft(left)), " " + next.label.slice(0, 24));
    chip.classList.toggle("due", left < 60);
  }
}

async function refreshTicker() {
  const d = await api("/api/desktop");
  ticker.reminders = Array.isArray(d.reminders) ? d.reminders : [];
  ticker.media = d.media || null;
  const chip = document.getElementById("media-chip");
  const m = ticker.media;
  chip.hidden = !(m && m.title);
  if (m && m.title) {
    document.getElementById("media-title").textContent = (m.status === "Playing" ? "♪ " : "❚❚ ") + m.title + (m.artist ? " — " + m.artist : "");
  }
  renderTimers();
}

document.querySelectorAll("[data-media]").forEach((b) => b.addEventListener("click", async () => {
  const r = await api("/api/media", { method: "POST", body: { action: b.dataset.media } });
  if (!r.ok) toast(r.message);
  setTimeout(refreshTicker, 400);
}));

document.getElementById("timer-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const minutes = Number(document.getElementById("timer-min").value);
  const label = document.getElementById("timer-label").value.trim() || "Timer";
  const r = await api("/api/reminders", { method: "POST", body: { seconds: Math.round(minutes * 60), label } });
  toast(r.ok ? `Timer set: ${label}, ${minutes} min` : r.message);
  document.getElementById("timer-label").value = "";
  refreshTicker();
});

function showReminder(text) {
  document.querySelector(".reminder-banner")?.remove();
  const banner = el("div", { class: "reminder-banner", role: "alert" }, "⏰ " + text,
    el("button", { onclick: () => banner.remove() }, "OK"));
  document.body.append(banner);
  banner.querySelector("button").focus();
  addMsg("assistant", "Reminder: " + text);
  try { chime(true); } catch { /* sound is optional */ }
  refreshTicker();
}

async function refreshWeather() {
  const w = await api("/api/weather");
  const chip = document.getElementById("weather-chip");
  if (!w.httpOk || w.temp_c === undefined) { chip.hidden = true; return; }
  chip.hidden = false;
  chip.title = `${w.place}: feels like ${w.feels_like_c}°C, humidity ${w.humidity}%`;
  chip.replaceChildren(el("b", {}, `${w.temp_c}°C`), " " + w.summary.toLowerCase());
}

function startTicker() {
  refreshTicker();
  refreshWeather();
  setInterval(renderTimers, 1000);
  setInterval(refreshTicker, 6000);
  setInterval(refreshWeather, 30 * 60 * 1000);
}

// GitHub, Connectivity, AI usage and web search live in hub.js.

// ---------- local models ----------

const ROLE_LABELS = { assistant: "Assistant (offline agent)", quick: "Quick answers", code: "Code", files: "Files" };
let modelInfo = null;

function roleChoices() {
  const out = {};
  const pick = (role) => document.querySelector(`[name="role_${role}"]`)?.value;
  if (pick("assistant")) out.local_model = pick("assistant");
  const roles = {};
  for (const r of ["quick", "code", "files"]) if (pick(r)) roles[r] = pick(r);
  if (Object.keys(roles).length) out.roles = roles;
  return out;
}

async function loadModels() {
  modelInfo = await api("/api/models");
  const m = modelInfo;
  const names = new Set([...(m.installed || []).map((x) => x.name), ...Object.values(m.roles)]);
  document.getElementById("models-status").textContent = m.error
    ? m.error
    : `${m.installed.length} installed · this Pi has ${m.ram_gb} GB of memory · bigger models are smarter but slower.`;
  document.getElementById("model-roles").replaceChildren(...Object.entries(ROLE_LABELS).map(([role, label]) =>
    el("label", {}, label, el("select", { name: `role_${role}` }, ...[...names].map((n) =>
      el("option", { value: n, selected: n === m.roles[role] }, n + ((m.installed || []).some((x) => x.name === n) ? "" : " (not installed)")))))));
  document.getElementById("model-catalog").replaceChildren(...m.catalog.map((c) => {
    const have = (m.installed || []).some((x) => x.name === c.name || x.name === c.name + ":latest");
    const pull = m.pulls[c.name];
    let action;
    if (have) action = el("span", { class: "hint" }, "Installed");
    else if (pull && !["done", "failed"].includes(pull.status)) {
      action = el("span", { class: "hint" }, pull.total ? `${Math.round((pull.completed / pull.total) * 100)}%` : pull.status);
    } else {
      action = el("button", { type: "button", onclick: async () => {
        const r = await api("/api/models/pull", { method: "POST", body: { name: c.name } });
        if (!r.httpOk) return toast(r.message);
        toast(`Downloading ${c.name} (about ${c.size_gb} GB)…`);
        pollModels();
      } }, pull?.status === "failed" ? "Retry" : `Get · ${c.size_gb} GB`);
    }
    return el("div", { class: "model-row" + (c.fits ? "" : " nofit") },
      el("strong", {}, c.name), action,
      el("div", { class: "about" }, `${c.about} Good for: ${c.roles.join(", ")}.${c.fits ? "" : ` Wants ${c.min_ram_gb} GB of memory.`}`));
  }));
}

let modelPoll;
function pollModels() {
  clearInterval(modelPoll);
  modelPoll = setInterval(async () => {
    if (document.getElementById("panel-customize").hidden) return clearInterval(modelPoll);
    const before = JSON.stringify(modelInfo?.pulls);
    const info = await api("/api/models");
    if (JSON.stringify(info.pulls) !== before) {
      const keep = roleChoices();
      await loadModels();
      for (const [role, name] of Object.entries({ assistant: keep.local_model, ...(keep.roles || {}) })) {
        const sel = document.querySelector(`[name="role_${role}"]`);
        if (sel && name) sel.value = name;
      }
    }
    if (!Object.values(info.pulls).some((p) => !["done", "failed"].includes(p.status))) clearInterval(modelPoll);
  }, 2000);
}

// ---------- phone ----------

const ago = (t) => {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  return s < 60 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
};
const battery = (p) => (p.battery == null ? "" : `🔋 ${p.battery}%${p.charging ? " ⚡" : ""}`);

function noteRows(list) {
  return (list || []).slice(0, 8).map((n) => el("div", { class: "note" }, el("b", {}, n.app || "App"), " ", n.title || "", n.text ? ` · ${n.text}` : ""));
}

function pushedCard(p) {
  const status = Object.entries(p.status || {});
  return el("div", { class: "phone-card" },
    el("div", { class: "top" }, el("strong", {}, p.device), el("span", { class: "meta" }, `${battery(p)}  ${ago(p.received)}`)),
    p.message ? el("p", {}, p.message) : null,
    status.length ? el("dl", { class: "kv" }, ...status.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)])) : null,
    (p.apps || []).length ? el("dl", { class: "kv" }, ...p.apps.slice(0, 20).flatMap((a) => [
      el("dt", {}, a.name), el("dd", {}, [a.detail, a.minutes != null ? `${a.minutes} min` : ""].filter(Boolean).join(" · ") || "—")])) : null,
    ...noteRows(p.notifications),
    el("div", { class: "row" }, el("button", { type: "button", onclick: async () => {
      await api("/api/phone/forget", { method: "POST", body: { device: p.device } });
      loadPhone();
    } }, "Forget")));
}

async function kdeAction(device, action) {
  let url;
  if (action === "share") {
    url = prompt("Link to send to the phone (http or https):");
    if (!url) return;
  }
  const r = await api("/api/phone/kde", { method: "POST", body: { device, action, url } });
  toast(r.message);
}

function kdeCard(d) {
  const state = !d.paired ? "not paired" : d.reachable ? "connected" : "offline";
  const btn = (label, action) => el("button", { type: "button", onclick: () => kdeAction(d.id, action) }, label);
  return el("div", { class: "phone-card" },
    el("div", { class: "top" }, el("strong", {}, d.name), el("span", { class: "meta" }, `${battery(d)}  ${state}`)),
    ...noteRows(d.notifications),
    el("div", { class: "row" }, ...(d.paired
      ? (d.reachable ? [btn("Ping", "ping"), btn("Ring (find it)", "ring"), btn("Send link", "share")] : [])
      : [btn("Pair", "pair")])));
}

let phoneInfo = null;
async function loadPhone() {
  phoneInfo = await api("/api/phone");
  const pushed = phoneInfo.pushed || [];
  document.getElementById("ph-pushed").replaceChildren(...(pushed.length ? pushed.map(pushedCard)
    : [el("p", { class: "hint" }, "Nothing received yet. Turn on the phone bridge below, then link NØVA to it.")]));
  const kde = phoneInfo.kde || {};
  document.getElementById("ph-kde").replaceChildren(...(!kde.installed
    ? [el("p", { class: "hint" }, "KDE Connect isn't installed. Run scripts/pideck-install.sh --phone, then install KDE Connect on the phone (Play Store or F-Droid) and pair.")]
    : kde.devices.length ? kde.devices.map(kdeCard)
      : [el("p", { class: "hint" }, "No phones found. Open KDE Connect on the phone, on the same Wi-Fi, and it will appear here to pair.")]));
  showBridge(phoneInfo.bridge);
  refreshPhoneChip(phoneInfo);
}

function showBridge(b) {
  document.getElementById("ph-bridge").checked = b.running;
  document.getElementById("ph-control").checked = !!state.settings?.phone?.control;
  document.getElementById("ph-mic").checked = !!state.settings?.phone?.mic;
  document.getElementById("ph-bridge-info").hidden = !b.running;
  document.getElementById("ph-urls").replaceChildren(...(b.urls.length ? b.urls.map((u) => el("div", {}, u))
    : [el("div", {}, `Port ${b.port} (no network address found)`)]));
  document.getElementById("ph-bridge-status").textContent = b.error || (b.running ? "Listening on your home network." : "Off.");
  document.getElementById("ph-key").textContent = "••••••••";
}

document.getElementById("ph-bridge").addEventListener("change", async (e) => {
  const r = await api("/api/phone/bridge", { method: "POST", body: { enabled: e.target.checked } });
  if (!r.httpOk) toast(r.message);
  showBridge(r);
});

document.getElementById("ph-control").addEventListener("change", async (e) => {
  const r = await api("/api/settings", { method: "POST", body: { phone: { control: e.target.checked } } });
  if (r.httpOk) state.settings = r;
  toast(e.target.checked ? "Phone control on" : "Phone control off");
});

document.getElementById("ph-mic").addEventListener("change", async (e) => {
  const r = await api("/api/settings", { method: "POST", body: { phone: { mic: e.target.checked } } });
  if (r.httpOk) state.settings = r;
  toast(e.target.checked ? "Phone microphone on: turn on \"Be the Pi's microphone\" in the NØVA app" : "Phone microphone off");
});

document.getElementById("ph-show-key").addEventListener("click", async () => {
  const r = await api("/api/phone/bridge/key", { method: "POST", body: {} });
  document.getElementById("ph-key").textContent = r.key || "";
});

document.getElementById("ph-rekey").addEventListener("click", async () => {
  if (!confirm("Make a new key? Phones using the old key stop updating until you enter the new one.")) return;
  const r = await api("/api/phone/bridge/key", { method: "POST", body: { rotate: true } });
  document.getElementById("ph-key").textContent = r.key || "";
});

async function refreshPhoneChip(info) {
  info = info || await api("/api/phone?quick=1");
  const all = [...(info.pushed || []), ...((info.kde || {}).devices || []).filter((d) => d.battery != null)];
  const chip = document.getElementById("phone-chip");
  const p = all.find((d) => d.battery != null) || all[0];
  chip.hidden = !p;
  if (p) chip.querySelector("span").textContent = `${p.battery != null ? p.battery + "%" : "PHONE"}${p.charging ? " ⚡" : ""}`;
}
document.getElementById("phone-chip").addEventListener("click", () => openPanel("phone"));

// ---------- storage ----------

const CAT_COLORS = {
  video: "#ff6b6b", audio: "#ffb347", image: "#ffd93d", document: "#6bcb77", code: "#4d96ff",
  archive: "#9b72cf", "disk image": "#c56cf0", installer: "#f78fb3", "game rom": "#ff9f43",
  "ai model": "#35d0ff", database: "#1dd1a1", other: "#7f8c8d",
};
const short = (p) => p.replace(/^\/home\/[^/]+/, "~");
const fmtSize = (n) => fmtBytes(n || 0);

function meter(pct, hot) {
  return el("div", { class: "meter" + (hot ? " hot" : "") }, el("i", { style: `width:${Math.min(Math.max(pct, 0), 100)}%` }));
}

async function loadStorage() {
  loadHousekeeping();
  loadDrives();
  const st = await api("/api/storage/scan");
  showScan(st);
  if (st.running) watchScan(); else loadSummary();
}

async function loadDrives() {
  const drives = await api("/api/storage/drives");
  document.getElementById("st-drives").replaceChildren(...(Array.isArray(drives) ? drives : []).map((d) => {
    const label = d.mounted ? `${d.mountpoint}` : `${d.label || d.device} (not mounted)`;
    const btn = d.mounted
      ? (d.removable ? el("button", { onclick: () => mountDrive(d.device, true) }, "Eject") : el("span"))
      : el("button", { onclick: () => mountDrive(d.device, false) }, "Mount");
    return el("div", { class: "drive" },
      el("div", {}, el("strong", {}, label), el("div", { class: "meta" },
        d.mounted ? `${fmtSize(d.used)} used · ${fmtSize(d.free)} free of ${fmtSize(d.total)} · ${d.fstype}` : `${fmtSize(d.total)} · ${d.fstype}`)),
      btn,
      d.mounted ? meter(d.percent, d.percent > 90) : null);
  }));
}

async function mountDrive(device, unmount) {
  const r = await api("/api/storage/mount", { method: "POST", body: { device, unmount } });
  toast(r.message || (unmount ? "Ejected." : "Mounted."));
  loadDrives();
}

function showScan(st) {
  const out = document.getElementById("st-scan-status");
  if (st.running) out.textContent = `Scanning ${short(st.root)}: ${st.phase}, ${st.files.toLocaleString()} files, ${fmtSize(st.bytes)}…`;
  else if (st.phase === "failed") out.textContent = `Scan failed: ${st.error}`;
  else if (st.finished) out.textContent = `Last scan of ${short(st.root)} finished ${new Date(st.finished * 1000).toLocaleTimeString()}.`;
  else out.textContent = "Scan a folder to see what's using space. Your home folder takes a minute or two.";
}

let scanTimer;
function watchScan() {
  clearInterval(scanTimer);
  scanTimer = setInterval(async () => {
    const st = await api("/api/storage/scan");
    showScan(st);
    if (!st.running) { clearInterval(scanTimer); loadSummary(); }
  }, 1500);
}

document.getElementById("st-scan").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await api("/api/storage/scan", { method: "POST", body: { path: e.target.path.value.trim() } });
  if (!r.httpOk) return toast(r.message);
  showScan(r);
  watchScan();
});

function listRows(items, max) {
  return items.map((it) => el("div", { class: "list-row", title: it.title || it.name },
    el("span", { class: "name" }, it.name), el("span", { class: "size" }, fmtSize(it.bytes)),
    meter((it.bytes / (max || 1)) * 100)));
}

async function loadSummary() {
  const s = await api("/api/storage/summary");
  const box = document.getElementById("st-overview");
  box.hidden = !s.scanned;
  if (!s.scanned) return;
  const total = s.total_bytes || 1;
  document.getElementById("st-catbar").replaceChildren(...s.categories.map((c) =>
    el("i", { style: `width:${(c.bytes / total) * 100}%;background:${CAT_COLORS[c.category] || "#888"}`, title: `${c.category} ${fmtSize(c.bytes)}` })));
  document.getElementById("st-legend").replaceChildren(...s.categories.map((c) =>
    el("span", { style: `--c:${CAT_COLORS[c.category] || "#888"}` }, `${c.category} ${fmtSize(c.bytes)} · ${c.files.toLocaleString()}`)));
  document.getElementById("st-folders").replaceChildren(...listRows(
    s.folders.map((f) => ({ name: f.folder, bytes: f.bytes })), s.folders[0]?.bytes));
  document.getElementById("st-largest").replaceChildren(...listRows(
    s.largest.slice(0, 12).map((f) => ({ name: f.path.split("/").pop(), title: short(f.path), bytes: f.bytes })), s.largest[0]?.bytes));
  document.getElementById("st-projects").replaceChildren(...(s.projects.length ? s.projects.slice(0, 15).map((p) =>
    el("div", { class: "list-row", title: short(p.path) },
      el("span", { class: "name" }, `${p.path.split("/").pop()} · ${p.kind} · edited ${p.modified ? new Date(p.modified * 1000).toLocaleDateString() : "?"}`),
      el("span", { class: "size" }, fmtSize(p.bytes) + (p.artifacts_bytes ? ` (${fmtSize(p.artifacts_bytes)} build output)` : ""))))
    : [el("p", { class: "hint" }, "No coding projects found.")]));
  const sys = s.system || {};
  const soft = (s.software || []).slice(0, 10);
  document.getElementById("st-software").replaceChildren(
    el("p", { class: "hint" }, [
      sys.apt_cache != null ? `Package cache ${fmtSize(sys.apt_cache)}` : null,
      sys.journal != null ? `system logs ${fmtSize(sys.journal)}` : null,
      sys.autoremovable_packages != null ? `${sys.autoremovable_packages} unneeded packages` : null,
    ].filter(Boolean).join(" · ") + ". The assistant's \"update and clean up\" clears these."),
    ...listRows(soft.map((p) => ({ name: `${p.name}${p.about ? " · " + p.about : ""}`, bytes: p.bytes })), soft[0]?.bytes));
}

let findingsList = [];
function updateSelected() {
  const picked = findingsList.filter((f) => document.getElementById(`f-${f.id}`)?.checked);
  document.getElementById("st-selected").textContent = `${picked.length} selected · about ${fmtSize(picked.reduce((a, f) => a + f.bytes, 0))}`;
  document.getElementById("st-clean").disabled = !picked.length;
  return picked;
}

async function loadFindings() {
  document.getElementById("st-findings").replaceChildren(el("p", { class: "hint" }, "Looking…"));
  findingsList = await api("/api/storage/findings");
  if (!Array.isArray(findingsList)) findingsList = [];
  document.getElementById("st-clean-bar").hidden = !findingsList.length;
  document.getElementById("st-findings").replaceChildren(...(findingsList.length ? findingsList.map((f) =>
    el("label", { class: "finding" },
      el("input", { type: "checkbox", id: `f-${f.id}`, checked: ["cache", "trash", "build_output", "empty_dirs", "broken_links"].includes(f.kind), onchange: updateSelected }),
      el("span", {}, f.title), el("span", { class: "size" }, f.bytes ? fmtSize(f.bytes) : ""),
      el("span", { class: "detail" }, f.detail + (f.paths.length > 1 ? ` (${f.paths.length} items)` : ""))))
    : [el("p", { class: "hint" }, "Nothing worth cleaning. Run a scan first to find duplicates and old projects.")]));
  updateSelected();
}

document.getElementById("st-find").addEventListener("click", loadFindings);
document.getElementById("st-clean").addEventListener("click", async () => {
  const picked = updateSelected();
  if (!picked.length) return;
  if (!confirm(`Clean ${picked.length} item(s), about ${fmtSize(picked.reduce((a, f) => a + f.bytes, 0))}?\n\n` +
    picked.map((f) => "• " + f.title).join("\n"))) return;
  const r = await api("/api/storage/clean", { method: "POST", body: { ids: picked.map((f) => f.id) } });
  toast(`Freed about ${fmtSize(r.freed)}.` + (r.errors?.length ? ` ${r.errors.length} problem(s): ${r.errors[0]}` : ""));
  loadFindings();
  loadDrives();
});

let currentPlan = null;
document.getElementById("st-organize").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await api("/api/storage/organize", { method: "POST", body: { path: e.target.path.value.trim(), mode: e.target.mode.value } });
  const box = document.getElementById("st-plan");
  const apply = document.getElementById("st-apply");
  if (!r.httpOk) { box.replaceChildren(); apply.hidden = true; return toast(r.message); }
  currentPlan = r;
  apply.hidden = !r.moves.length;
  apply.textContent = `Move ${r.moves.length} files`;
  box.replaceChildren(...(r.moves.length ? r.moves.slice(0, 60).map((m) =>
    el("div", { class: "plan-row" }, el("b", {}, m.from.split("/").pop()), ` → ${short(m.to.slice(0, m.to.lastIndexOf("/")))}`))
    : [el("p", { class: "hint" }, "Nothing to sort here.")]),
  ...(r.moves.length > 60 ? [el("p", { class: "hint" }, `…and ${r.moves.length - 60} more`)] : []));
});

document.getElementById("st-apply").addEventListener("click", async () => {
  if (!currentPlan || !confirm(`Move ${currentPlan.moves.length} files? You can undo this.`)) return;
  const r = await api("/api/storage/organize/apply", { method: "POST", body: { plan: currentPlan.plan } });
  toast(r.httpOk ? `Moved ${r.moved} files.` : r.message);
  currentPlan = null;
  document.getElementById("st-apply").hidden = true;
  document.getElementById("st-plan").replaceChildren();
});

document.getElementById("st-undo").addEventListener("click", async () => {
  const r = await api("/api/storage/organize/undo", { method: "POST" });
  toast(r.httpOk ? `Put back ${r.restored} files.` : r.message);
});

// ---------- navigation menu ----------

const NAV = [
  { id: "home", icon: "home", label: "Home", go: () => { closePanels(); document.getElementById("command-input").focus(); } },
  { id: "connect", icon: "wifi", label: "Connectivity", go: () => openPanel("connect") },
  { id: "allapps", icon: "grid", label: "Apps", go: () => openPanel("allapps") },
  { id: "airouter", icon: "route", label: "AI Router", go: () => openPanel("airouter") },
  { id: "phone", icon: "phone", label: "Phone", go: () => openPanel("phone") },
  { id: "storage", icon: "drive", label: "Storage", go: () => openPanel("storage") },
  { id: "github", icon: "git", label: "GitHub", go: () => openPanel("github") },
  { id: "cloudflare", icon: "cloud", label: "Cloudflare", go: () => openPanel("cloudflare") },
  { id: "cheatsheet", icon: "book", label: "Cheat sheet", go: () => openPanel("cheatsheet") },
  { id: "customize", icon: "sliders", label: "Customize", go: () => openPanel("customize") },
  { id: "power", icon: "power", label: "Power", go: () => openPanel("power"), end: true },
];

function buildRail() {
  const rail = document.getElementById("rail");
  rail.replaceChildren(
    el("div", { class: "rail-mark", "aria-hidden": "true" }, icon("hex")),
    el("span", { class: "rail-glow", "aria-hidden": "true" }),
    ...NAV.map((n, i) => el("button", {
      class: "rail-item" + (n.end ? " end" : ""), "data-nav": n.id, "aria-label": n.label,
      title: i < 10 ? `${n.label}  (Alt+${(i + 1) % 10})` : n.label, onclick: n.go,
    }, icon(n.icon), el("span", { class: "rail-label" }, n.label))));
  markRail("home");
}

function markRail(id) {
  const rail = document.getElementById("rail");
  if (!rail) return;
  let current = null;
  rail.querySelectorAll(".rail-item").forEach((b) => {
    const on = b.dataset.nav === id;
    b.toggleAttribute("aria-current", on);
    if (on) current = b;
  });
  // The glowing marker glides to the open item (transform only: cheap to animate).
  const glow = rail.querySelector(".rail-glow");
  if (glow && current) glow.style.transform = `translateY(${current.offsetTop}px)`;
  if (glow) glow.style.opacity = current ? "1" : "0";
}

const PANEL_ICONS = { storage: "drive", allapps: "grid", power: "power", airouter: "route", github: "git", connect: "wifi", cloudflare: "cloud",
  phone: "phone", customize: "sliders", cheatsheet: "book" };
function decoratePanels() {
  for (const [id, name] of Object.entries(PANEL_ICONS)) {
    const h = document.querySelector(`#panel-${id} .panel-head h2`);
    if (h && !h.querySelector("svg")) h.prepend(icon(name));
  }
}

// ---------- cheat sheet ----------
// [phrase, what it does]. Quoted phrases are things to say (or type); others are keys and places.

const CHEATS = [
  { id: "voice", icon: "mic", title: "Talk to JARVIS", items: [
    ['"Hey Friday" …', "The Pi listens and answers through its own speaker."],
    ['"Hey JARVIS" … (at the phone)', "NØVA sends it to the Pi's AI; the phone speaks the answer."],
    ['"Hey NØVA" … (at the phone)', "The phone's own assistant answers."],
    ["Mic button / core", "Listen once, no wake word needed."],
    ['"stop" · "Friday, stop"', "Stops the answer, the commands JARVIS is running and its voice."],
    ['"yes" · "no"', "Answers JARVIS's questions and approval cards, hands-free."],
    ['"cheat sheet" · "what can you do"', "Opens this page."],
  ] },
  { id: "system", icon: "power", title: "System", items: [
    ['"shut down" · "restart the Pi" · "log out"', "JARVIS asks first; say yes within 30 seconds."],
    ['"system status"', "Temperature, CPU, memory, storage and uptime."],
    ['"how hot is the Pi"', "The core temperature."],
    ['"what time is it" · "what\'s the date"', "Quick answers, offline."],
    ['"any alerts" · "is everything ok"', "Recent warnings from the Pi."],
    ['"check for updates"', "The AI checks; installing asks for your OK."],
  ] },
  { id: "network", icon: "wifi", title: "Wi-Fi & Bluetooth", items: [
    ['"am I online" · "what\'s my IP"', "The network the Pi is on, and its address."],
    ['"wifi on" · "turn off the wifi"', "Turning Wi-Fi off asks first: the phone link drops too."],
    ['"connect to wifi Home"', "Joins a network the Pi already knows (asks first)."],
    ['"bluetooth on" · "bluetooth off"', "Bluetooth power."],
    ['"connect my DiscoBar" · "disconnect X1"', "Paired speakers and headphones, by name."],
    ['"bluetooth devices"', "What's paired and what's connected."],
  ] },
  { id: "sound", icon: "volume", title: "Sound & music", items: [
    ['"volume up" · "volume down" · "volume 40"', "Speaker volume."],
    ['"mute" · "unmute" · "max volume"', "Mute and quick levels."],
    ['"what\'s the volume"', "The current level."],
    ['"pause" · "play" · "next song" · "previous"', "Any player: browser, VLC, Kodi, Spotify."],
    ['"what\'s playing"', "The current track."],
    ['"play lo-fi beats"', "Finds it on YouTube."],
    ['"skip ahead 30 seconds" · "rewind 10 seconds"', "Seek in what's playing."],
    ['"switch sound to HDMI" · "fix the sound"', "Sound output, and repair when sound goes nowhere."],
  ] },
  { id: "screen", icon: "monitor", title: "Screen & windows", items: [
    ['"screen off" · "screen on"', "Any later voice command wakes the screen too."],
    ['"brightness 60" · "dimmer" · "brighter"', "Backlit screens and DDC monitors."],
    ['"what resolution"', "The connected screens."],
    ['"switch to Firefox" · "minimise Kodi"', "Bring a window forward or hide it."],
    ['"make YouTube full screen"', "Full screen or maximise a window."],
    ['"close Firefox"', "Asks first, so nothing unsaved is lost."],
    ['"take a screenshot"', "Saved to Pictures."],
  ] },
  { id: "web", icon: "globe", title: "Web & apps", items: [
    ['"open YouTube" · "open Files" · "launch Kodi"', "Any app on the Pi, or one from the catalog."],
    ['"open github.com in Firefox"', "A website, in the browser you name."],
    ['"search for Pi 5 cases"', "Google, in the default browser."],
    ['"search YouTube for lo-fi" · "look up Tokyo on Wikipedia"', "YouTube, Wikipedia, Maps, Amazon, Reddit, GitHub."],
    ['"directions to the airport"', "Google Maps."],
    ['"new tab" · "close tab" · "reopen tab" · "next tab"', "Browser tabs, hands-free."],
    ['"go back" · "scroll down" · "zoom in" · "full screen"', "Keys for the window in front."],
    ["Search bar (top)", "Words search the web with the engine picked beside it; an address opens the site. Bookmarks are suggested as you type."],
  ] },
  { id: "connect", icon: "wifi", title: "Connectivity", items: [
    ["Connectivity (menu) · Wi-Fi icon, top right", "Wi-Fi, Bluetooth, sound and screen in one panel."],
    ["Wi-Fi", "Turn it on or off, join a network (password typed in the panel, never in chat), forget one."],
    ["Bluetooth", "Turn it on or off, find new devices, pair, connect, disconnect, forget."],
    ["Sound", "Output, volume slider, mute, and Fix sound when it goes silent."],
    ["Airplane mode", "Turns Wi-Fi and Bluetooth off together (the network cable keeps working)."],
  ] },
  { id: "github", icon: "git", title: "GitHub", items: [
    ["GitHub card (home)", "The latest Actions runs and commits, with a tick or cross for each run."],
    ["GitHub (menu) → Actions", "Every recent workflow run: open it, re-run it, re-run only the failed jobs, or cancel it."],
    ["GitHub (menu) → History", "Recent commits, for all your watched repos or one."],
    ["GitHub (menu) → Settings", "Account, git name and email, https or ssh, which repos to watch, the home card, sign out."],
  ] },
  { id: "cloudflare", icon: "cloud", title: "Cloudflare", items: [
    ["Cloudflare (menu) → Sign in", "Opens Cloudflare's sign-in on the Pi; press Allow in the browser. No key to copy."],
    ["Workers AI", "Once signed in, JARVIS can use Cloudflare's free daily AI allowance (shown in AI usage)."],
    ["Workers", "Your Workers, newest first, with the NØVA app's Worker health and a dashboard link."],
  ] },
  { id: "day", icon: "clock", title: "Everyday", items: [
    ['"set a timer for 10 minutes"', "Timers show at the top of the screen."],
    ['"remind me to stretch in 20 minutes"', "Spoken and shown when due."],
    ['"my reminders" · "cancel my timers"', "See or clear them."],
    ['"weather" · "weather in London"', "Now and tomorrow."],
    ['"good morning" · "briefing"', "The day's briefing."],
    ['"remember that my car is a Swift"', "JARVIS keeps it for later chats."],
    ['"what do you remember" · "forget that …"', "Your saved facts."],
  ] },
  { id: "ai", icon: "sparkles", title: "AI", items: [
    ["Ask anything", "Spoken questions go to the fastest model and get a short spoken answer."],
    ["AI Router (menu)", "Which model answered, how fast each one is, and the order they're tried."],
    ["Customize → AI", "Free API keys (Groq, OpenRouter, Mistral, NVIDIA…), daily limits and the local model."],
    ["AI usage today (home)", "Each provider's daily allowance: used, left, and when it resets."],
    ["Approval cards", "Commands, power, Wi-Fi changes and installs always ask first."],
  ] },
  { id: "keys", icon: "keyboard", title: "Keys & remote", items: [
    ["Super+Esc · Ctrl+Alt+Esc", "Abort key: stops JARVIS from anywhere in JARVIS OS."],
    ["Esc", "Stop JARVIS while it's busy, else close the open panel."],
    ["/", "Jump to the command line."],
    ["? · F1", "This cheat sheet."],
    ["Alt+1 … Alt+0", "The menu on the left, top to bottom."],
    ["Ctrl+K", "The web search bar at the top."],
    ["Arrow keys · Enter", "Move around and pick, like a TV remote."],
    ["Gamepad D-pad · A · B", "The same, from a controller."],
  ] },
  { id: "phone", icon: "phone", title: "Phone (NØVA)", items: [
    ["Phone (menu)", "Pairing, battery and notifications from the phone."],
    ["Phone microphone", "The phone can be the Pi's microphone, for \"Hey Friday\" across the room."],
    ["Allow phone control", "Off by default. On: the phone can ask JARVIS and run media controls."],
    ["Shut down from the phone", "Refused for safety: say it at the Pi."],
  ] },
];

const cheat = { section: "all" };

function renderCheats() {
  const filter = (document.getElementById("cheat-filter").value || "").trim().toLowerCase();
  const tabs = [{ id: "all", icon: "layers", title: "All" }, ...CHEATS];
  document.getElementById("cheat-tabs").replaceChildren(...tabs.map((t) => el("button", {
    "aria-pressed": String(cheat.section === t.id),
    onclick: () => { cheat.section = t.id; renderCheats(); },
  }, icon(t.icon), t.title)));
  const sections = CHEATS.filter((c) => cheat.section === "all" || cheat.section === c.id || filter)
    .map((c) => ({ ...c, items: c.items.filter(([a, b]) => !filter || (a + " " + b + " " + c.title).toLowerCase().includes(filter)) }))
    .filter((c) => c.items.length);
  let n = 0;
  document.getElementById("cheat-body").replaceChildren(...(sections.length ? sections.map((c) =>
    el("section", { class: "cheat-card", style: `--i:${n++}` },
      el("h3", {}, icon(c.icon), c.title),
      ...c.items.map(([phrase, what]) => {
        const say = phrase.startsWith('"') ? phrase.split(" · ")[0].replace(/"/g, "").replace(/ …$/, "") : null;
        return el("div", { class: "cheat-row" },
          say && !phrase.includes("Hey ")
            ? el("button", { class: "say", title: "Put it in the command line",
              onclick: () => { closePanels(); const i = document.getElementById("command-input"); i.value = say; i.focus(); } }, phrase)
            : el("span", { class: "key" }, phrase),
          el("span", { class: "what" }, what));
      })))
    : [el("p", { class: "hint" }, "Nothing matches. Try another word, or just ask JARVIS.")]));
}
document.getElementById("cheat-filter").addEventListener("input", renderCheats);

// ---------- core motion: the voice wave ----------
// 48 bars round the core that dance while JARVIS listens or speaks. Only transforms animate.

function buildWave() {
  const g = document.getElementById("wave");
  for (let i = 0; i < 48; i++) {
    // The rotation sits on a wrapper: CSS animates the bar's own transform.
    const spoke = svg("g", { transform: `rotate(${(i * 360) / 48} 150 150)` });
    const bar = svg("rect", { x: 148.75, y: 66, width: 2.5, height: 12, rx: 1.25, class: "bar" });
    bar.style.setProperty("--d", `${((i * 7) % 11) * 70}ms`);
    spoke.append(bar);
    g.append(spoke);
  }
}

// ---------- rest when nobody is looking ----------
// When another app covers JARVIS (or the screen sleeps), animations pause and stats stop polling.

function watchAttention() {
  const root = document.documentElement;
  const update = () => {
    const was = root.classList.contains("asleep");
    root.classList.toggle("asleep", document.hidden || !document.hasFocus());
    if (was && !root.classList.contains("asleep")) loadStats();
  };
  addEventListener("blur", () => setTimeout(update, 1500));
  addEventListener("focus", update);
  document.addEventListener("visibilitychange", update);
  document.addEventListener("pointerdown", () => root.classList.remove("asleep"));
}

// ---------- start ----------

async function loadSettings() {
  state.settings = await api("/api/settings");
  applyAppearance();
  tickClock();
}

async function loadApps() {
  state.apps = await api("/api/apps");
  renderTiles();
  renderDock();
}

(async function start() {
  fillIcons();
  decoratePanels();
  buildRail();
  buildTicks();
  buildWave();
  watchAttention();
  await loadSettings();
  state.mode = state.settings.modes[0] || "home";
  renderModes();
  await Promise.all([loadApps(), loadStats()]);
  loadDevices();
  await boot();
  addMsg("assistant", greeting());
  setInterval(tickClock, 1000);
  setInterval(loadStats, 5000);
  requestAnimationFrame(pollGamepads);
  connectEvents();
  refreshVoice();
  refreshPhoneChip();
  startTicker();
  setInterval(() => refreshPhoneChip(), 60000);
  document.querySelector(".tile, .dock button")?.focus();
})();

// ---------- power ----------

const POWER_ASK = {
  reboot: "Restart the Pi now?",
  poweroff: "Shut down the Pi now?",
  suspend: "Put the Pi to sleep?",
  logout: "Log out to the login screen? Open apps will close.",
};

document.getElementById("panel-power").addEventListener("click", async (e) => {
  const action = e.target.closest("[data-power]")?.dataset.power;
  if (!action) return;
  if (action === "desktop") {
    closePanels();
    return openApp(state.apps.find((a) => a.id === "desktop"));
  }
  if (!confirm(POWER_ASK[action])) return;
  const r = await api("/api/power", { method: "POST", body: { action } });
  toast(r.message);
});

// ---------- AI providers, memory, housekeeping ----------

async function loadProviders() {
  const box = document.getElementById("ai-providers");
  const r = await api("/api/ai/providers");
  if (!r.providers) return box.replaceChildren(el("p", { class: "hint" }, r.message || "Couldn't load the AI list."));
  const row = (p) => {
    const input = el("input", { type: "password", placeholder: p.has_key ? "Key saved (type to replace)" : "Paste key",
      autocomplete: "off", spellcheck: "false", "aria-label": `${p.name} key` });
    const result = el("span", { class: "meta" }, p.cooling_down ? "resting after a rate limit" : "");
    const post = async (path, payload, done) => {
      const out = await api(path, { method: "POST", body: payload });
      result.textContent = out.message || "";
      if (done) loadProviders();
    };
    return el("div", { class: "ai-provider" },
      el("div", {}, el("strong", {}, `${p.has_key ? "✓" : "○"} ${p.name}`),
        el("div", { class: "meta" }, (p.via ? `Connected through your ${p.via}. ` : "") + p.note + (p.model ? ` Model: ${p.model}.` : ""))),
      el("div", { class: "ai-provider-actions" },
        input,
        el("button", { type: "button", onclick: () => input.value.trim()
          ? post("/api/ai/keys", { provider: p.id, key: input.value.trim() }, true)
          : toast("Paste the key first.") }, "Save"),
        p.has_key ? el("button", { type: "button", onclick: () => post("/api/ai/test", { provider: p.id }) }, "Test") : null,
        p.has_key ? el("button", { type: "button", onclick: () => confirm(`Remove the ${p.name} key?`)
          && post("/api/ai/keys", { provider: p.id, key: null }, true) }, "Remove") : null,
        el("button", { type: "button", onclick: () => api("/api/browse", { method: "POST", body: { url: p.signup } })
          .then((o) => toast(o.message || "Opening the sign-up page…")) }, "Get free key"),
        dailyLimitInput(p.id, p.name),
        result));
  };
  box.replaceChildren(...r.providers.map(row),
    el("p", { class: "hint" }, `Order: ${r.chain.join(" → ")}. ${r.claude ? "Claude sign-in found." : "No Claude sign-in (optional, paid)."}`));
}

async function loadMemories() {
  const list = document.getElementById("memory-list");
  const r = await api("/api/memory");
  const facts = r.facts || [];
  list.replaceChildren(...(facts.length ? facts.map((f) => el("li", {}, f.text, " ",
    el("button", { type: "button", "aria-label": `Forget ${f.text}`, onclick: async () => {
      const out = await api("/api/memory", { method: "POST", body: { forget: f.id } });
      toast(out.message); loadMemories();
    } }, "✕"))) : [el("li", { class: "hint" }, "Nothing yet.")]));
}

async function loadHousekeeping() {
  const box = document.getElementById("st-house");
  const r = await api("/api/housekeeping");
  const rep = r.report;
  const run = el("button", { onclick: async () => {
    const out = await api("/api/housekeeping", { method: "POST" });
    toast(out.message);
  } }, "Check now");
  const ask = el("button", { onclick: () => { closePanels(); sendChat("Look at the housekeeping report and clean up what's safe to clean. Ask me before deleting anything."); } },
    "Clean up with JARVIS");
  if (!rep) return box.replaceChildren(el("p", { class: "hint" }, "No report yet. It runs every night, or now:"), run);
  const f = rep.facts;
  const when = new Date(rep.finished * 1000).toLocaleString();
  box.replaceChildren(
    el("p", {}, `Disk ${f.disk.used_pct}% full, ${f.disk.free} free. About ${f.cleanable_total} can be cleaned.`
      + (f.failed_services?.length ? ` Failed: ${f.failed_services.join(", ")}.` : "")
      + (f.log_errors?.total ? ` ${f.log_errors.total} log errors today.` : "")),
    rep.summary ? el("pre", { class: "house-summary" }, rep.summary)
      : el("p", { class: "hint" }, rep.summary_error ? `Local AI notes unavailable: ${rep.summary_error}` : ""),
    el("p", { class: "meta" }, `Checked ${when}.`),
    el("div", { class: "chips" }, run, ask));
}


// -- AI router ---------------------------------------------------------------

function describeRoute(rt) {
  const took = rt.ms != null ? ` · ${(rt.ms / 1000).toFixed(1)} s` : "";
  const skipped = (rt.skipped || []).map((k) => `${k.backend} skipped (${k.reason})`).join("; ");
  return { head: `${rt.task_label} → ${rt.backend} · ${rt.model || ""}`, tail: `${rt.status}${took}${skipped ? " · " + skipped : ""}` };
}

function showRoute(rt) {
  const now = document.getElementById("router-now");
  if (!now) return;
  if (rt.status === "answering") now.textContent = `Answering now: ${rt.backend} · ${rt.model || ""} (${rt.task_label})`;
  else if (now.textContent.startsWith("Answering now")) now.textContent = "Idle";
  if (!document.getElementById("panel-airouter").hidden) loadRouter();
}

async function loadRouter() {
  const r = await api("/api/ai/routes");
  if (!r.httpOk) return;
  document.querySelectorAll("[data-routing]").forEach((b) => b.classList.toggle("active", b.dataset.routing === r.routing));
  const answering = r.current;
  document.getElementById("router-now").textContent = answering
    ? `Answering now: ${answering.backend} · ${answering.model || ""} (${answering.task_label})`
    : r.mode === "local" ? "Local model only (Customize → AI)" : "Idle";
  document.getElementById("router-models").replaceChildren(...r.models.map((m) => el("li", {
    class: ["router-model", m.ready ? "ready" : "off", m.resting ? "resting" : "", answering?.backend === m.id ? "live" : ""].join(" "),
  }, el("strong", {}, m.name), el("span", {}, ` ${m.model || ""}`),
     el("small", {}, m.ready ? (m.resting ? " · resting after a limit" : " · ready") : " · no key"),
     m.ms ? el("small", { title: "Average response time, measured" }, ` · ⏱ ${(m.ms / 1000).toFixed(1)} s`) : "",
     m.best_for.length ? el("small", {}, ` · best for ${m.best_for.join(", ")}`) : "")));
  const routes = r.routes.map((rt) => {
    const d = describeRoute(rt);
    return el("li", { class: `router-route ${rt.status === "answering" ? "live" : ""}` },
      el("q", {}, rt.question), el("div", {}, d.head), el("small", {}, d.tail));
  });
  document.getElementById("router-routes").replaceChildren(...(routes.length ? routes : [el("li", { class: "hint" }, "No questions yet.")]));
}

document.querySelectorAll("[data-routing]").forEach((b) => b.addEventListener("click", async () => {
  await api("/api/settings", { method: "POST", body: { ai: { routing: b.dataset.routing } } });
  loadRouter();
}));
