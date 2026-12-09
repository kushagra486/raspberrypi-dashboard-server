"use strict";

const TOKEN = document.querySelector('meta[name="pideck-token"]').content;
const MODE_LABELS = {
  home: "Home", watch: "Watch", play: "Play", stream: "Stream",
  ai: "AI", smart: "Smart", system: "System",
};
const SWATCHES = ["#35d0ff", "#ffc94a", "#ff4b4b", "#5dffb0", "#a07cff", "#e8f4ff"];
const PRESETS = ["grid", "hex", "stars", "plain"];
const QUICK = [
  ["Status report", "Give me a quick status report on the Pi."],
  ["Check for updates", "Check whether there are system updates, without installing anything yet."],
  ["What's using the CPU?", "What is using the most CPU and memory right now?"],
  ["Free up space", "How much disk space is free, and what could I clean up?"],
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
  chip.textContent = local ? "LOCAL AI" : "ONLINE";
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

const CORE_TEXT = { idle: "Standing by", thinking: "Processing", speaking: "Speaking", alert: "Awaiting authorization", error: "Link error" };
function setCore(mode) {
  const core = document.getElementById("core");
  core.className = `core ${mode}`;
  document.getElementById("core-state").textContent = CORE_TEXT[mode];
}

document.getElementById("core").addEventListener("click", () => document.getElementById("command-input").focus());

// ---------- voice ----------

function pickVoice() {
  const voices = window.speechSynthesis?.getVoices() || [];
  return voices.find((v) => v.lang === "en-GB" && /male|daniel|george|arthur/i.test(v.name))
    || voices.find((v) => v.lang === "en-GB") || voices.find((v) => v.lang.startsWith("en")) || null;
}

function speak(text) {
  if (!state.settings.appearance.voice || !text) return;
  const voice = pickVoice();
  if (voice) {
    speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.voice = voice; u.rate = 1.02; u.pitch = 0.9;
    u.onstart = () => setCore("speaking");
    u.onend = u.onerror = () => setCore("idle");
    speechSynthesis.speak(u);
  } else {
    api("/api/speak", { method: "POST", body: { text } });  // espeak-ng on the Pi
  }
}

// ---------- stats ----------

function gauge(label, pct, text, hot) {
  const r = 46, c = 2 * Math.PI * r;
  const ring = svg("svg", { viewBox: "0 0 110 110" });
  ring.append(svg("circle", { cx: 55, cy: 55, r, class: "track" }));
  ring.append(svg("circle", {
    cx: 55, cy: 55, r, class: "val",
    "stroke-dasharray": c, "stroke-dashoffset": c * (1 - Math.min(Math.max(pct, 0), 100) / 100),
  }));
  return el("div", { class: "gauge" + (hot ? " hot" : "") }, ring, el("div", { class: "num" }, text), el("div", { class: "lbl" }, label));
}

async function loadStats() {
  try { state.stats = await api("/api/stats"); } catch { return; }
  const s = state.stats;
  if (!s.cpu) return;
  const temp = s.cpu.temperature_c;
  const ip = s.network.find((n) => n.ipv4)?.ipv4 || "offline";
  document.getElementById("gauges").replaceChildren(
    gauge("CPU", s.cpu.percent, `${Math.round(s.cpu.percent)}%`, s.cpu.percent > 90),
    gauge("Memory", s.memory.percent, `${Math.round(s.memory.percent)}%`, s.memory.percent > 90),
    gauge("Storage", s.disk.percent, `${Math.round(s.disk.percent)}%`, s.disk.percent > 90),
    gauge("Core temp", temp == null ? 0 : temp, temp == null ? "n/a" : `${Math.round(temp)}°`, temp >= 75),
  );
  const rows = [
    ["Host", s.hostname], ["Address", ip], ["Uptime", fmtUptime(s.uptime_seconds)],
    ["Load", s.cpu.load_avg.filter((x) => x != null).join("  ") || "n/a"],
    ["Memory", `${fmtBytes(s.memory.used)} / ${fmtBytes(s.memory.total)}`],
    ["Storage", `${fmtBytes(s.disk.used)} / ${fmtBytes(s.disk.total)}`],
  ];
  document.getElementById("sysinfo").replaceChildren(...rows.flatMap(([k, v]) => [el("dt", {}, k), el("dd", { title: v }, v)]));
  document.getElementById("readouts").replaceChildren(...[
    el("span", {}, "CPU ", el("b", {}, `${Math.round(s.cpu.percent)}%`)),
    el("span", {}, "MEM ", el("b", {}, `${Math.round(s.memory.percent)}%`)),
    temp == null ? null : el("span", { class: temp >= 75 ? "hot" : "" }, "TEMP ", el("b", {}, `${temp}°C`)),
    el("span", {}, "NET ", el("b", {}, ip)),
  ].filter(Boolean));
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

function tile(app) {
  return el("button", {
    class: "tile" + (app.installed ? "" : " missing"),
    title: app.note || (app.installed ? app.name : `${app.name} (not installed)`),
    onclick: () => openApp(app),
  },
  el("span", { class: "icon", "aria-hidden": "true" }, app.icon || "▫️"),
  el("span", { class: "label" }, app.name),
  !app.installed && el("span", { class: "badge" }, "GET"));
}

function renderModes() {
  document.getElementById("modes").replaceChildren(...state.settings.modes.filter((m) => MODE_LABELS[m]).map((m) =>
    el("button", {
      role: "tab", "aria-selected": String(m === state.mode),
      onclick: () => { state.mode = m; renderModes(); renderTiles(); },
    }, MODE_LABELS[m])));
}

function renderTiles() {
  const apps = visibleApps();
  const list = state.mode === "home"
    ? apps.filter((a) => a.installed && !a.builtin)
    : apps.filter((a) => a.mode === state.mode);
  document.getElementById("tiles").replaceChildren(...(list.length ? list.map(tile)
    : [el("p", { class: "hint" }, "Nothing installed here yet. Pick a mode above to find apps to install.")]));
}

function renderDock() {
  const apps = visibleApps();
  const favs = state.settings.favorites.map((id) => apps.find((a) => a.id === id)).filter(Boolean);
  const item = (icon, label, onclick) => el("button", { onclick, "aria-label": label }, icon, el("span", { class: "tip" }, label));
  const extras = ["customize", "desktop"].map((id) => state.apps.find((a) => a.id === id)).filter(Boolean)
    .filter((a) => !favs.includes(a));
  document.getElementById("dock").replaceChildren(
    ...favs.map((a) => item(a.icon, a.name, () => openApp(a))),
    favs.length && extras.length ? el("span", { class: "sep" }) : null,
    ...extras.map((a) => item(a.icon, a.name, () => openApp(a))),
  );
}

async function openApp(app) {
  if (app.builtin === "agent") return document.getElementById("command-input").focus();
  if (app.builtin === "smart") return document.querySelector("#devices button")?.focus();
  if (app.builtin === "stats") return sendChat("Give me a full status report on the Pi.");
  if (app.builtin === "customize") return openPanel("customize");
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
  if (name === "customize") fillCustomize();
  panel.querySelector("input, select, button:not(.close)")?.focus();
}

function closePanels() {
  document.querySelectorAll(".panel").forEach((p) => (p.hidden = true));
}

document.addEventListener("click", (e) => {
  if (e.target.closest("[data-close]")) closePanels();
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
  if (r.backend) setLink(r.backend);
  const said = [];
  for (const ev of r.events || []) {
    if (ev.type === "tool") addMsg("tool", `${ev.name}: ${ev.text.split("\n")[0].slice(0, 120)}`);
    else addMsg(ev.type, ev.text);
    if (ev.type === "assistant") said.push(ev.text);
  }
  const pending = r.pending || [];
  renderApprovals(pending);
  setCore(pending.length ? "alert" : (r.events || []).some((e) => e.type === "notice") && !said.length ? "error" : "idle");
  speak(said.join(" "));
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

async function sendChat(text) {
  addMsg("user", text);
  setCore("thinking");
  const thinking = addMsg("thinking", "PROCESSING…");
  try {
    showResult(await api("/api/agent/chat", { method: "POST", body: { session: state.session, text } }), thinking);
  } catch (err) {
    thinking.remove();
    setCore("error");
    addMsg("notice", `Couldn't reach PiDeck: ${err.message}`);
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

document.getElementById("quick").replaceChildren(...QUICK.map(([label, prompt]) =>
  el("button", { onclick: () => sendChat(prompt) }, label)));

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
  f.clock_24h.checked = a.clock_24h;
  f.show_stats.checked = a.show_stats;
  const preset = PRESETS.includes(a.wallpaper) ? a.wallpaper : /^https:/.test(a.wallpaper) ? "custom" : "grid";
  f.wallpaper_preset.value = preset;
  f.wallpaper_url.value = preset === "custom" ? a.wallpaper : "";
  document.getElementById("wallpaper-url-row").hidden = preset !== "custom";
  f.backend.value = s.ai.backend;
  f.cloud_model.value = s.ai.cloud_model;
  f.effort.value = s.ai.effort;
  f.local_model.value = s.ai.local_model;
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
        accent: f.accent.value, wallpaper, tile_size: f.tile_size.value,
        clock_24h: f.clock_24h.checked, show_stats: f.show_stats.checked,
      },
      modes: modes.length ? modes : ["home"],
      hidden_apps: state.apps.map((a) => a.id).filter((id) => !shown.has(id)),
      favorites,
      ai: { backend: f.backend.value, cloud_model: f.cloud_model.value.trim(), effort: f.effort.value, local_model: f.local_model.value.trim() },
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
  if (e.key === "Escape" || e.key === "BrowserBack") { closePanels(); active?.blur(); return; }
  if (ARROWS[e.key] && !(typing && (e.key === "ArrowLeft" || e.key === "ArrowRight" || active.tagName === "SELECT"))) {
    e.preventDefault();
    moveFocus(ARROWS[e.key]);
  }
  if (!typing && e.key === "/") { e.preventDefault(); document.getElementById("command-input").focus(); }
});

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
  buildTicks();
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
  document.querySelector(".tile, .dock button")?.focus();
})();
