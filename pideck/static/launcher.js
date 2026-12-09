"use strict";

const TOKEN = document.querySelector('meta[name="pideck-token"]').content;
const MODE_LABELS = {
  home: "Home", watch: "Watch", play: "Play", stream: "Stream",
  ai: "AI", smart: "Smart home", system: "System",
};
const state = { settings: null, apps: [], mode: "home", session: null, stats: null };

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
  for (const c of children.flat()) if (c != null) node.append(c);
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

// ---------- appearance ----------

function applyAppearance() {
  const a = state.settings.appearance;
  const root = document.documentElement;
  root.dataset.theme = a.theme;
  root.dataset.tiles = a.tile_size;
  root.style.setProperty("--accent", a.accent);
  const wp = document.getElementById("wallpaper");
  if (/^https:\/\//.test(a.wallpaper)) {
    wp.removeAttribute("data-preset");
    wp.style.backgroundImage = `url("${encodeURI(a.wallpaper)}")`;
  } else {
    wp.style.backgroundImage = "";
    wp.dataset.preset = a.wallpaper || "aurora";
  }
  document.getElementById("statbar").hidden = !a.show_stats;
}

function tickClock() {
  const a = state.settings?.appearance || { clock_24h: true, user_name: "" };
  const now = new Date();
  document.getElementById("clock").textContent = now.toLocaleTimeString([], {
    hour: "2-digit", minute: "2-digit", hour12: !a.clock_24h,
  });
  const h = now.getHours();
  const part = h < 5 ? "Good night" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  document.getElementById("greeting").textContent =
    `${part}${a.user_name ? ", " + a.user_name : ""} · ${now.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" })}`;
}

// ---------- tiles ----------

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
  app.installed ? null : el("span", { class: "badge" }, "Install"));
}

function renderModes() {
  const nav = document.getElementById("modes");
  nav.replaceChildren(...state.settings.modes.filter((m) => MODE_LABELS[m]).map((m) =>
    el("button", {
      role: "tab", "aria-selected": String(m === state.mode),
      onclick: () => { state.mode = m; renderModes(); renderTiles(); },
    }, MODE_LABELS[m])));
}

function renderTiles() {
  const apps = visibleApps();
  const favIds = state.settings.favorites;
  const favs = favIds.map((id) => apps.find((a) => a.id === id)).filter(Boolean);
  const home = state.mode === "home";
  document.getElementById("favorites-wrap").hidden = !home || favs.length === 0;
  document.getElementById("favorites").replaceChildren(...favs.map(tile));
  const list = home ? apps.filter((a) => !favIds.includes(a.id) && a.installed) : apps.filter((a) => a.mode === state.mode);
  document.getElementById("mode-title").textContent = home ? "Installed apps" : MODE_LABELS[state.mode];
  document.getElementById("tiles").replaceChildren(...list.map(tile));
}

async function openApp(app) {
  if (app.builtin && app.builtin !== "desktop") return openPanel(app.builtin);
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
  if (name === "smart") loadDevices();
  if (name === "stats") renderStatsDetail();
  if (name === "customize") fillCustomize();
  const first = panel.querySelector("input, select, .tile, button:not(.close)");
  (name === "agent" ? document.getElementById("chat-input") : first)?.focus();
}

function closePanels() {
  document.querySelectorAll(".panel").forEach((p) => (p.hidden = true));
}

document.addEventListener("click", (e) => {
  if (e.target.closest("[data-close]")) closePanels();
});

// ---------- stats ----------

async function loadStats() {
  try {
    state.stats = await api("/api/stats");
  } catch { return; }
  const s = state.stats;
  const temp = s.cpu.temperature_c;
  document.getElementById("statbar").replaceChildren(...[
    el("span", {}, "CPU ", el("b", {}, `${Math.round(s.cpu.percent)}%`)),
    el("span", {}, "RAM ", el("b", {}, `${Math.round(s.memory.percent)}%`)),
    temp == null ? null : el("span", { class: temp >= 75 ? "hot" : "" }, "🌡 ", el("b", {}, `${temp}°C`)),
  ].filter(Boolean));
  if (!document.getElementById("panel-stats").hidden) renderStatsDetail();
}

function renderStatsDetail() {
  const s = state.stats;
  if (!s) return;
  const stat = (k, v, pct) => el("div", { class: "stat" },
    el("div", { class: "k" }, k), el("div", { class: "v" }, v),
    pct == null ? null : el("div", { class: "bar" }, el("i", { style: `width:${Math.min(pct, 100)}%` })));
  const up = s.uptime_seconds;
  const ip = s.network.find((n) => n.ipv4)?.ipv4 || "offline";
  document.getElementById("stats-detail").replaceChildren(
    stat("CPU", `${Math.round(s.cpu.percent)}%`, s.cpu.percent),
    stat("Temperature", s.cpu.temperature_c == null ? "n/a" : `${s.cpu.temperature_c}°C`, s.cpu.temperature_c),
    stat("Memory", `${fmtBytes(s.memory.used)} / ${fmtBytes(s.memory.total)}`, s.memory.percent),
    stat("Disk", `${fmtBytes(s.disk.used)} / ${fmtBytes(s.disk.total)}`, s.disk.percent),
    stat("Uptime", `${Math.floor(up / 86400)}d ${Math.floor((up % 86400) / 3600)}h`),
    stat("Network", ip),
  );
}

document.getElementById("ask-health").addEventListener("click", () => {
  openPanel("agent");
  sendChat("Give me a quick health check of the Pi and anything I should fix.");
});

// ---------- devices ----------

async function loadDevices() {
  const devices = await api("/api/gpio");
  const box = document.getElementById("devices");
  if (!Array.isArray(devices) || devices.length === 0) {
    box.replaceChildren(el("p", { class: "hint" }, "No devices yet."));
    return;
  }
  box.replaceChildren(...devices.map((d) => el("button", {
    class: "tile" + (d.on ? " on" : ""),
    onclick: async () => {
      const r = await api(`/api/gpio/${d.pin}`, { method: "POST", body: { on: !d.on } });
      if (!r.ok) toast(r.message);
      loadDevices();
    },
  }, el("span", { class: "icon" }, d.icon || "🔌"), el("span", { class: "label" }, d.name),
  el("span", { class: "badge" }, d.on == null ? "?" : d.on ? "On" : "Off"))));
}

// ---------- agent ----------

function addMsg(kind, text) {
  const chat = document.getElementById("chat");
  const node = el("div", { class: `msg ${kind}` }, text);
  chat.append(node);
  chat.scrollTop = chat.scrollHeight;
  return node;
}

function showResult(r, thinking) {
  thinking?.remove();
  if (!r.httpOk && !r.events) return addMsg("notice", r.message);
  state.session = r.session;
  document.getElementById("agent-backend").textContent = r.backend === "local" ? "· local model" : r.backend ? "· Claude" : "";
  for (const ev of r.events || []) {
    if (ev.type === "tool") addMsg("tool", `⚙ ${ev.name}: ${ev.text.split("\n")[0].slice(0, 120)}`);
    else addMsg(ev.type, ev.text);
  }
  renderApprovals(r.pending || []);
}

function renderApprovals(pending) {
  const box = document.getElementById("approvals");
  if (!pending.length) return box.replaceChildren();
  const decisions = {};
  const finish = async () => {
    if (Object.keys(decisions).length < pending.length) return;
    box.replaceChildren();
    const thinking = addMsg("thinking", "…");
    showResult(await api("/api/agent/approve", { method: "POST", body: { session: state.session, decisions } }), thinking);
  };
  box.replaceChildren(...pending.map((p) => {
    const card = el("div", { class: "approval" },
      el("strong", {}, p.name === "run_command" ? "Run this command?" : "Allow this action?"),
      el("code", {}, p.summary),
      p.reason ? el("div", { class: "why" }, p.reason) : null);
    const buttons = el("div", { class: "buttons" },
      el("button", { class: "primary", onclick: () => { decisions[p.id] = true; card.remove(); finish(); } }, "Allow"),
      el("button", { onclick: () => { decisions[p.id] = false; card.remove(); finish(); } }, "Deny"));
    card.append(buttons);
    return card;
  }));
  box.querySelector("button")?.focus();
}

async function sendChat(text) {
  addMsg("user", text);
  const thinking = addMsg("thinking", "…");
  try {
    showResult(await api("/api/agent/chat", { method: "POST", body: { session: state.session, text } }), thinking);
  } catch (err) {
    thinking.remove();
    addMsg("notice", `Couldn't reach PiDeck: ${err.message}`);
  }
}

document.getElementById("chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = document.getElementById("chat-input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  sendChat(text);
});

// ---------- customize ----------

const PRESETS = ["aurora", "sunset", "ocean", "forest", "midnight"];

function fillCustomize() {
  const s = state.settings;
  const f = document.getElementById("customize");
  const a = s.appearance;
  f.user_name.value = a.user_name;
  f.theme.value = a.theme;
  f.accent.value = a.accent;
  f.tile_size.value = a.tile_size;
  f.clock_24h.checked = a.clock_24h;
  f.show_stats.checked = a.show_stats;
  const preset = PRESETS.includes(a.wallpaper) ? a.wallpaper : "custom";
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

  document.getElementById("mode-checks").replaceChildren(...Object.entries(MODE_LABELS).map(([id, label]) =>
    el("label", { class: "check" }, el("input", { type: "checkbox", name: "mode", value: id, checked: s.modes.includes(id) }), " " + label)));

  const hidden = new Set(s.hidden_apps);
  document.getElementById("app-checks").replaceChildren(...state.apps.map((app) => {
    const star = el("button", {
      type: "button", class: "star", "data-app": app.id, "aria-label": `Favorite ${app.name}`,
      "aria-pressed": String(s.favorites.includes(app.id)),
      onclick: () => star.setAttribute("aria-pressed", String(star.getAttribute("aria-pressed") !== "true")),
    }, "★");
    return el("label", {}, el("input", { type: "checkbox", name: "app", value: app.id, checked: !hidden.has(app.id) }), star, `${app.icon || ""} ${app.name}`);
  }));

  const rows = document.getElementById("gpio-rows");
  rows.replaceChildren();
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
  if (f.wallpaper_preset.value === "custom" && !/^https:\/\//.test(wallpaper)) return toast("Wallpaper URL must start with https://");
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
        user_name: f.user_name.value.trim(), theme: f.theme.value, accent: f.accent.value,
        wallpaper, tile_size: f.tile_size.value,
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
  toast("Saved.");
});

// ---------- keyboard, remote and gamepad navigation ----------

function focusables() {
  const panel = [...document.querySelectorAll(".panel")].find((p) => !p.hidden);
  const scope = panel || document;
  return [...scope.querySelectorAll("button, input, select")].filter((n) => n.offsetParent !== null && !n.disabled);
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
  const typing = ["INPUT", "SELECT"].includes(document.activeElement?.tagName) && document.activeElement.type !== "checkbox";
  if (e.key === "Escape" || e.key === "BrowserBack") { closePanels(); return; }
  if (ARROWS[e.key] && !(typing && (e.key === "ArrowLeft" || e.key === "ArrowRight" || document.activeElement.tagName === "SELECT"))) {
    e.preventDefault();
    moveFocus(ARROWS[e.key]);
  }
  if (!typing && e.key === "/") { e.preventDefault(); openPanel("agent"); }
});

// Gamepad: D-pad or left stick moves, A selects, B goes back, Y opens the agent.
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
    if (edge(3)) openPanel("agent");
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
}

(async function start() {
  await loadSettings();
  state.mode = state.settings.modes[0] || "home";
  renderModes();
  await loadApps();
  loadStats();
  setInterval(tickClock, 1000);
  setInterval(loadStats, 5000);
  requestAnimationFrame(pollGamepads);
  document.querySelector(".tile")?.focus();
})();
