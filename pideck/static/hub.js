"use strict";
// JARVIS OS hub: the web search bar, the Connectivity panel and its status icons,
// the AI usage bars and the GitHub card on the home screen, and the GitHub panel.
// Uses api(), el(), icon(), toast(), openPanel() and browse() from launcher.js.

const hub = { connect: null, ghTab: "actions", ghRepo: "", engines: [], suggestIndex: -1 };
const isAsleep = () => document.documentElement.classList.contains("asleep");

function since(iso) {
  const m = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (!isFinite(m)) return "";
  return m < 1 ? "now" : m < 60 ? `${m}m` : m < 1440 ? `${Math.round(m / 60)}h` : `${Math.round(m / 1440)}d`;
}

function until(seconds) {
  if (seconds == null) return "";
  const h = Math.floor(seconds / 3600), m = Math.round((seconds % 3600) / 60);
  return h ? `${h}h ${m}m` : `${m}m`;
}

const num = (n) => (n == null ? "" : Number(n).toLocaleString());
const openUrl = (url) => api("/api/browse", { method: "POST", body: { url, mode: "tab" } }).then((r) => toast(r.message));

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-open]");
  if (b) { e.stopPropagation(); openPanel(b.dataset.open); }
});

// ---------- web search bar ----------

const ENGINE_LABELS = { google: "Google", duckduckgo: "DuckDuckGo", bing: "Bing", brave: "Brave", youtube: "YouTube",
  wikipedia: "Wikipedia", maps: "Maps", images: "Images", news: "News", github: "GitHub", amazon: "Amazon", reddit: "Reddit" };
const LOOKS_LIKE_URL = /^(https?:\/\/\S+|(?:[\w-]+\.)+[a-z]{2,}(?::\d+)?(?:\/\S*)?)$/i;

async function setupSearch() {
  const sel = document.getElementById("ws-engine");
  const r = await api("/api/browsers");
  hub.engines = r.engines || ["google"];
  const order = Object.keys(ENGINE_LABELS).filter((k) => hub.engines.includes(k));
  sel.replaceChildren(...order.map((k) => el("option", { value: k }, ENGINE_LABELS[k])));
  sel.value = state.settings?.search?.engine || "google";
  sel.addEventListener("change", () => api("/api/settings", { method: "POST", body: { search: { engine: sel.value } } }));
}

async function webSearch(text) {
  text = text.trim();
  if (!text) return;
  const engine = document.getElementById("ws-engine").value;
  const body = LOOKS_LIKE_URL.test(text) && !text.includes(" ") ? { url: text, mode: "tab" } : { query: text, engine };
  const r = await api("/api/browse", { method: "POST", body });
  toast(r.message);
  if (r.ok) {
    document.getElementById("ws-input").value = "";
    hideSuggest();
    document.getElementById("ws-input").blur();
  }
}

function hideSuggest() {
  const box = document.getElementById("ws-suggest");
  box.hidden = true;
  box.replaceChildren();
  hub.suggestIndex = -1;
}

let suggestTimer;
document.getElementById("ws-input").addEventListener("input", (e) => {
  clearTimeout(suggestTimer);
  const q = e.target.value.trim();
  if (q.length < 2) return hideSuggest();
  suggestTimer = setTimeout(async () => {
    const items = (await api(`/api/bookmarks?q=${encodeURIComponent(q)}`)) || [];
    const list = (Array.isArray(items) ? items : []).slice(0, 6);
    const box = document.getElementById("ws-suggest");
    if (!list.length || document.getElementById("ws-input").value.trim() !== q) return hideSuggest();
    box.replaceChildren(...list.map((b) => el("li", { role: "option", "data-url": b.url,
      onmousedown: (ev) => { ev.preventDefault(); openUrl(b.url); hideSuggest(); } },
    icon("bookmark"), el("span", { class: "t" }, b.title || b.url), el("span", { class: "u" }, b.url.replace(/^https?:\/\//, "")))));
    box.hidden = false;
  }, 180);
});

document.getElementById("ws-input").addEventListener("keydown", (e) => {
  const box = document.getElementById("ws-suggest");
  const items = [...box.querySelectorAll("li")];
  if (e.key === "Escape") { hideSuggest(); e.target.blur(); e.stopPropagation(); return; }
  if (!items.length || box.hidden) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    e.stopPropagation();
    // Cycles through the suggestions and back to the typed text (-1).
    const n = items.length + 1;
    hub.suggestIndex = ((hub.suggestIndex + 1 + (e.key === "ArrowDown" ? 1 : -1)) % n + n) % n - 1;
    items.forEach((li, i) => li.setAttribute("aria-selected", i === hub.suggestIndex));
  }
});

document.getElementById("ws-input").addEventListener("blur", () => setTimeout(hideSuggest, 150));

document.getElementById("websearch").addEventListener("submit", (e) => {
  e.preventDefault();
  const picked = document.querySelector("#ws-suggest li[aria-selected='true']");
  if (picked) { openUrl(picked.dataset.url); hideSuggest(); return; }
  webSearch(document.getElementById("ws-input").value);
});

// ---------- AI usage bars (home) ----------

function usageRow(p) {
  const pct = p.percent;
  const level = pct == null ? "none" : pct >= 90 ? "high" : pct >= 70 ? "mid" : "low";
  const headline = p.limit
    ? `${num(p.limit - (p.left ?? 0))} / ${num(p.limit)}`
    : `${num(p.requests)} today`;
  const bits = [];
  if (p.limit) bits.push(`${num(p.left)} left`);
  else bits.push(p.id === "local" ? "unlimited" : "no daily cap");
  if (p.tokens) bits.push(`${num(p.tokens)} tokens`);
  if (p.reset_in != null && p.limit) bits.push(`resets in ${until(p.reset_in)}`);
  const bar = el("div", { class: `ubar ${level}`, role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100",
    "aria-valuenow": pct ?? 0, "aria-label": `${p.name} daily usage` }, el("i", { style: `--w:${pct ?? 0}%` }));
  return el("div", { class: "urow" + (p.rate_limited ? " limited" : ""), title: p.note },
    el("div", { class: "uhead" },
      el("span", { class: "uname" }, p.name),
      p.rate_limited ? el("span", { class: "ubadge" }, "resting") : null,
      p.source === "live" ? el("span", { class: "ubadge live" }, "live") : null,
      el("span", { class: "unum" }, headline, pct != null ? el("b", {}, ` ${pct}%`) : null)),
    bar,
    el("div", { class: "umeta" }, bits.join(" · ")));
}

async function loadUsage() {
  if (isAsleep() && hub.usageLoaded) return;
  const box = document.getElementById("usage");
  const r = await api("/api/ai/usage");
  hub.usageLoaded = true;
  const rows = r.providers || [];
  if (!rows.length) {
    return box.replaceChildren(el("p", { class: "hint" }, "No AI providers set up yet. Add free keys in Customize → AI."));
  }
  box.replaceChildren(...rows.map(usageRow),
    el("p", { class: "umeta total" }, `Today: ${num(r.total_requests)} requests · ${num(r.total_tokens)} tokens`));
}

function dailyLimitInput(id, name) {
  const current = state.settings?.ai?.daily_limits?.[id] || "";
  const input = el("input", { type: "number", min: "0", max: "1000000", step: "1", value: current, class: "limit-in",
    placeholder: "Daily limit", title: `Your own requests-a-day limit for ${name} (empty: the provider's published one)`,
    "aria-label": `${name} daily limit` });
  input.addEventListener("change", async () => {
    const v = input.value === "" ? 0 : Math.max(0, Math.min(1000000, Math.round(Number(input.value) || 0)));
    const saved = await api("/api/settings", { method: "POST", body: { ai: { daily_limits: { [id]: v } } } });
    if (saved.ai) state.settings = saved;
    toast(v ? `${name}: ${v.toLocaleString()} requests a day.` : `${name}: using its published daily limit.`);
    loadUsage();
  });
  return input;
}

// ---------- GitHub ----------

const RUN_STATE = (r) => r.status !== "completed" ? (r.status === "queued" || r.status === "waiting" ? "queued" : "running")
  : r.conclusion === "success" ? "ok" : ["failure", "timed_out", "startup_failure"].includes(r.conclusion) ? "fail" : "skip";
const RUN_WORD = { ok: "passed", fail: "failed", running: "running", queued: "queued", skip: "cancelled/skipped" };

function runDot(r) {
  const s = RUN_STATE(r);
  return el("span", { class: `rdot ${s}`, title: RUN_WORD[s] + (r.conclusion && s === "skip" ? ` (${r.conclusion})` : "") });
}

function runRow(r, withButtons) {
  const s = RUN_STATE(r);
  const act = async (action, ask) => {
    if (ask && !confirm(ask)) return;
    const out = await api("/api/github/run", { method: "POST", body: { repo: r.repo, id: r.id, action } });
    toast(out.message);
    setTimeout(() => { loadGitHub(); loadGhWidget(); }, 1500);
  };
  return el("div", { class: "gh-row" },
    runDot(r),
    el("div", { class: "gh-main" },
      el("div", { class: "gh-title" }, r.name || r.title, el("span", { class: "gh-num" }, ` #${r.number}`)),
      el("div", { class: "gh-sub" }, `${r.repo.split("/")[1]} · ${r.branch} · ${r.event} · ${RUN_WORD[s]} · ${since(r.when)}`)),
    withButtons ? el("div", { class: "gh-acts" },
      s === "fail" ? el("button", { onclick: () => act("rerun-failed") }, "Re-run failed") : null,
      s === "ok" || s === "fail" || s === "skip" ? el("button", { onclick: () => act("rerun", `Run "${r.name}" again on ${r.repo}?`) }, "Re-run") : null,
      s === "running" || s === "queued" ? el("button", { class: "warn-btn", onclick: () => act("cancel", `Cancel "${r.name}" on ${r.repo}?`) }, "Cancel") : null,
      el("button", { onclick: () => openUrl(r.url) }, "Open")) : null);
}

function commitRow(c, compact) {
  return el("div", { class: "gh-row", onclick: compact ? () => openUrl(c.url) : null },
    el("code", { class: "sha" }, c.sha),
    el("div", { class: "gh-main" },
      el("div", { class: "gh-title" }, c.message),
      el("div", { class: "gh-sub" }, `${c.repo.split("/")[1]} · ${c.author} · ${since(c.when)}`)),
    compact ? null : el("div", { class: "gh-acts" }, el("button", { onclick: () => openUrl(c.url) }, "Open")));
}

async function loadGhWidget() {
  const card = document.getElementById("gh-widget");
  if (isAsleep() && hub.ghWidget) return;
  const d = await api("/api/github/widget");
  hub.ghWidget = d;
  card.hidden = !d.signed_in;
  if (d.signed_in) renderGhWidget();
}

function renderGhWidget() {
  const d = hub.ghWidget;
  if (!d) return;
  document.querySelectorAll("#gh-widget [data-ghw]").forEach((b) => b.setAttribute("aria-selected", b.dataset.ghw === hub.ghTab));
  const box = document.getElementById("gh-widget-body");
  const list = hub.ghTab === "actions" ? (d.actions || []).slice(0, 5).map((r) => {
    const row = runRow(r, false);
    row.addEventListener("click", () => openUrl(r.url));
    return row;
  }) : (d.history || []).slice(0, 5).map((c) => commitRow(c, true));
  box.replaceChildren(...(list.length ? list : [el("p", { class: "hint" },
    hub.ghTab === "actions" ? "No workflow runs in your recent repos." : "No commits yet.")]));
  if (hub.ghTab === "actions" && d.actions?.length) {
    const fails = d.actions.filter((r) => RUN_STATE(r) === "fail").length;
    const running = d.actions.filter((r) => ["running", "queued"].includes(RUN_STATE(r))).length;
    box.prepend(el("div", { class: "gh-sum" },
      el("span", { class: "rdot ok" }), `${d.actions.length - fails - running} passed`,
      el("span", { class: "rdot fail" }), `${fails} failed`,
      el("span", { class: "rdot running" }), `${running} running`));
  }
}

document.getElementById("gh-widget").addEventListener("click", (e) => {
  const tab = e.target.closest("[data-ghw]");
  if (tab) { hub.ghTab = tab.dataset.ghw; renderGhWidget(); }
});

async function loadGitHub(section) {
  const box = document.getElementById("gh-body");
  hub.ghSection = section || hub.ghSection || "overview";
  if (!box.children.length) box.replaceChildren(el("p", { class: "hint" }, "Loading GitHub…"));
  const d = await api("/api/github");
  if (!d.signed_in) {
    box.replaceChildren(
      el("p", { class: "hint" }, d.message || "GitHub isn't signed in on this Pi."),
      el("button", { onclick: async () => { const r = await api("/api/github/signin", { method: "POST" }); toast(r.message); } },
        icon("git"), " Sign in to GitHub"));
    return;
  }
  const tabs = [{ id: "overview", label: "Overview", icon: "bell" }, { id: "actions", label: "Actions", icon: "play" },
    { id: "history", label: "History", icon: "clock" }, { id: "settings", label: "Settings", icon: "settings" }];
  const nav = el("div", { class: "seg wide", role: "tablist" }, ...tabs.map((t) =>
    el("button", { role: "tab", "aria-selected": hub.ghSection === t.id, onclick: () => loadGitHub(t.id) }, icon(t.icon), t.label)));
  const sec = (title, rows, empty, extra) => el("section", { class: "st-section" }, el("h3", {}, title, extra || null),
    el("div", { class: "gh-list" }, ...(rows && rows.length ? rows : [el("p", { class: "hint" }, empty)])));
  const head = el("div", { class: "gh-account" },
    d.account.avatar ? el("img", { src: d.account.avatar, alt: "", width: "36", height: "36", referrerpolicy: "no-referrer" }) : icon("git"),
    el("div", {}, el("strong", {}, d.account.name), el("div", { class: "hint" }, `@${d.account.login}`)),
    el("button", { onclick: () => openUrl(d.account.url) }, "Profile"),
    el("button", { onclick: () => { loadGitHub(); loadGhWidget(); } }, icon("refresh"), " Refresh"));
  let body;
  const pr = d.pull_requests || { mine: [], review_requested: [] };
  const item = (left, title, url, right) => el("div", { class: "gh-row" }, el("span", { class: "gh-tag" }, left),
    el("div", { class: "gh-main" }, el("div", { class: "gh-title" }, title), right ? el("div", { class: "gh-sub" }, right) : null),
    url ? el("div", { class: "gh-acts" }, el("button", { onclick: () => openUrl(url) }, "Open")) : null);
  if (hub.ghSection === "actions") {
    body = [sec("Workflow runs", (d.actions || []).map((r) => runRow(r, true)), "No workflow runs in the watched repos.")];
  } else if (hub.ghSection === "history") {
    const repos = (d.repos || []).map((r) => r.name);
    const pick = el("select", { "aria-label": "Repository", onchange: async (e) => {
      hub.ghRepo = e.target.value;
      const out = await api(`/api/github/history${hub.ghRepo ? "?repo=" + encodeURIComponent(hub.ghRepo) : ""}`);
      list.replaceChildren(...((out.commits || []).map((c) => commitRow(c, false))));
    } }, el("option", { value: "" }, "All watched repos"), ...repos.map((n) => el("option", { value: n, selected: n === hub.ghRepo }, n)));
    const list = el("div", { class: "gh-list" }, ...((d.history || []).map((c) => commitRow(c, false))));
    body = [el("section", { class: "st-section" }, el("h3", {}, "Commit history"), pick, list),
      sec("Recent activity", (d.activity || []).map((a) => item(since(a.when), `${a.what} ${a.repo}`, null, a.detail)), "No recent activity.")];
    if (hub.ghRepo) pick.dispatchEvent(new Event("change"));
  } else if (hub.ghSection === "settings") {
    body = [el("div", { id: "gh-settings" }, el("p", { class: "hint" }, "Loading settings…"))];
    setTimeout(loadGhSettings, 0);
  } else {
    const unread = (d.notifications || []).filter((n) => n.unread).length;
    body = [
      sec(`Notifications${unread ? ` (${unread} unread)` : ""}`, (d.notifications || []).map((n) =>
        item(n.type, n.title, n.url, `${n.repo} · ${n.reason} · ${since(n.updated)}`)), "No notifications.",
      unread ? el("button", { class: "mini-text", onclick: async () => {
        const r = await api("/api/github/notifications/read", { method: "POST" }); toast(r.message); loadGitHub();
      } }, "Mark all read") : null),
      sec("Waiting for your review", pr.review_requested.map((p) => item(`#${p.number}`, p.title, p.url, `${p.repo} · ${since(p.updated)}`)), "Nothing to review."),
      sec("Your open pull requests", pr.mine.map((p) => item(`#${p.number}`, p.title, p.url, `${p.repo} · ${p.draft ? "draft · " : ""}${since(p.updated)}`)), "No open pull requests."),
      sec("Repositories", (d.repos || []).map((r) => item(r.private ? "private" : "public", r.name, r.url, `pushed ${since(r.pushed)} ago · ${r.open_issues} open issues`)), "No repositories."),
    ];
  }
  box.replaceChildren(head, nav, ...body);
}

async function loadGhSettings() {
  const box = document.getElementById("gh-settings");
  if (!box) return;
  const s = await api("/api/github/settings");
  const prefs = s.prefs || {};
  const watched = new Set(prefs.repos || []);
  const name = el("input", { value: s.git?.name || "", placeholder: "Your name", "aria-label": "Git name", maxlength: "80" });
  const email = el("input", { value: s.git?.email || "", placeholder: "you@example.com", "aria-label": "Git email", type: "email" });
  const proto = el("select", { "aria-label": "Git protocol" }, ...["https", "ssh"].map((p) =>
    el("option", { value: p, selected: (s.protocol || "https") === p }, p)));
  proto.addEventListener("change", async () => {
    const r = await api("/api/github/settings", { method: "POST", body: { protocol: proto.value } }); toast(r.message);
  });
  const widget = el("input", { type: "checkbox", checked: prefs.widget !== false });
  widget.addEventListener("change", async () => {
    await api("/api/settings", { method: "POST", body: { github: { widget: widget.checked } } });
    loadGhWidget();
  });
  const repoBoxes = (s.available_repos || []).map((r) => {
    const cb = el("input", { type: "checkbox", value: r, checked: watched.has(r) });
    return el("label", { class: "check" }, cb, r);
  });
  const saveRepos = async () => {
    const chosen = [...box.querySelectorAll(".gh-repos input:checked")].map((c) => c.value);
    if (chosen.length > 8) return toast("Pick up to 8 repositories.");
    await api("/api/settings", { method: "POST", body: { github: { repos: chosen } } });
    toast(chosen.length ? `Watching ${chosen.length} repos.` : "Watching your most recently pushed repos.");
    loadGhWidget();
  };
  box.replaceChildren(
    el("section", { class: "st-section" }, el("h3", {}, "Account"),
      el("dl", { class: "sysinfo" },
        el("dt", {}, "Signed in as"), el("dd", {}, s.login || "—"),
        el("dt", {}, "Permissions"), el("dd", {}, s.scopes || "—"),
        el("dt", {}, "Sign-in kept in"), el("dd", {}, s.stored || "—")),
      el("div", { class: "row" },
        el("button", { onclick: () => openUrl("https://github.com/settings/applications") }, "Manage app access"),
        el("button", { class: "warn-btn", onclick: async () => {
          if (!confirm("Sign out of GitHub on this Pi? The GitHub panel and git over https stop working until you sign in again.")) return;
          const r = await api("/api/github/signout", { method: "POST" }); toast(r.message); loadGitHub("overview"); loadGhWidget();
        } }, "Sign out"))),
    el("section", { class: "st-section" }, el("h3", {}, "Git on this Pi"),
      el("p", { class: "hint" }, "The name and email git puts on commits made on this Pi."),
      el("div", { class: "row" }, name, email,
        el("button", { onclick: async () => {
          const r = await api("/api/github/settings", { method: "POST", body: { name: name.value, email: email.value } }); toast(r.message);
        } }, "Save")),
      el("label", { class: "check" }, "Clone and push over ", proto)),
    el("section", { class: "st-section" }, el("h3", {}, "Watched repositories"),
      el("p", { class: "hint" }, "Actions and history come from these. None ticked: your 4 most recently pushed repos."),
      el("div", { class: "gh-repos checks" }, ...repoBoxes),
      el("button", { onclick: saveRepos }, "Save")),
    el("section", { class: "st-section" }, el("h3", {}, "Home screen"),
      el("label", { class: "check" }, widget, "Show the GitHub card (Actions and history) on the home screen")));
}

// ---------- Connectivity ----------

function bars(signal) {
  const n = signal >= 75 ? 4 : signal >= 50 ? 3 : signal >= 25 ? 2 : 1;
  return el("span", { class: "sbars", title: `${signal}%`, "aria-label": `signal ${signal}%` },
    ...[1, 2, 3, 4].map((i) => el("i", { class: i <= n ? "on" : "" })));
}

async function cx(path, body, quiet) {
  const r = await api(path, { method: "POST", body });
  if (!quiet || !r.ok) toast(r.message || (r.ok ? "Done." : "That didn't work."));
  return r;
}

function renderQs(d) {
  const set = (id, on, title) => {
    const b = document.getElementById(id);
    b.classList.toggle("off", !on);
    b.title = title;
    b.setAttribute("aria-label", title);
  };
  const w = d.wifi, bt = d.bluetooth, snd = d.sound;
  set("qs-wifi", w?.wifi_on && w?.connected, w ? (w.wifi_on ? (w.connected ? `Wi-Fi: ${w.connected} (${w.signal}%)` : "Wi-Fi on, not connected") : "Wi-Fi off") : "Wi-Fi");
  const live = (bt?.devices || []).filter((x) => x.connected).map((x) => x.name);
  set("qs-bt", bt?.powered, bt?.available ? (bt.powered ? (live.length ? `Bluetooth: ${live.join(", ")}` : "Bluetooth on") : "Bluetooth off") : "No Bluetooth");
  document.getElementById("qs-bt").classList.toggle("linked", live.length > 0);
  set("qs-vol", snd && !snd.muted, snd?.volume != null ? `Volume ${snd.volume}%${snd.muted ? ", muted" : ""}` : "Sound");
}

async function refreshQs() {
  if (isAsleep() && hub.connect) return;
  const d = await api("/api/connect");
  hub.connect = d;
  renderQs(d);
  if (!document.getElementById("panel-connect").hidden) renderConnect();
}

async function loadConnect() {
  if (hub.connect) renderConnect();
  else document.getElementById("cx-wifi").replaceChildren(el("p", { class: "hint" }, "Loading…"));
  await refreshQs();
  renderConnect();
}

function toggleTile(ico, label, on, sub, onclick, cls = "") {
  return el("button", { class: `cx-tile ${on ? "on" : ""} ${cls}`, "aria-pressed": on ? "true" : "false", onclick },
    icon(ico), el("span", { class: "l" }, label), el("span", { class: "s" }, sub));
}

function renderConnect() {
  const d = hub.connect || {};
  const w = d.wifi, bt = d.bluetooth, snd = d.sound, net = d.network, scr = d.screen;
  const wired = (net?.links || []).some((l) => l.type === "ethernet" && l.connected);
  const airplane = w && !w.wifi_on && (!bt?.available || !bt.powered);
  document.getElementById("cx-toggles").replaceChildren(
    toggleTile("wifi", "Wi-Fi", w?.wifi_on, w ? (w.wifi_on ? w.connected || "Not connected" : "Off") : "Unavailable", async () => {
      if (!w) return;
      if (w.wifi_on && !wired && !confirm("Turn Wi-Fi off? The Pi has no cable connection, so it goes offline.")) return;
      await cx("/api/connect/wifi", { action: w.wifi_on ? "off" : "on" }); refreshQs();
    }),
    toggleTile("bluetooth", "Bluetooth", bt?.powered, bt?.available ? (bt.powered ? `${(bt.devices || []).filter((x) => x.connected).length} connected` : "Off") : "No adapter", async () => {
      if (!bt?.available) return toast(bt?.message || "No Bluetooth adapter.");
      await cx("/api/connect/bluetooth", { action: bt.powered ? "off" : "on" }); refreshQs();
    }),
    toggleTile("volume", snd?.muted ? "Muted" : "Sound", snd && !snd.muted, snd?.volume != null ? `${snd.volume}%` : "—", async () => {
      await cx("/api/connect/sound", { mute: !snd?.muted }, true); refreshQs();
    }),
    toggleTile("plane", "Airplane", airplane, airplane ? "On" : "Off", async () => {
      if (!airplane) {
        if (!confirm(`Airplane mode: turn Wi-Fi and Bluetooth off?${wired ? " The network cable keeps working." : " The Pi goes offline."}`)) return;
        await cx("/api/connect/wifi", { action: "off" }, true);
        if (bt?.available) await cx("/api/connect/bluetooth", { action: "off" }, true);
        toast("Airplane mode on.");
      } else {
        await cx("/api/connect/wifi", { action: "on" }, true);
        if (bt?.available) await cx("/api/connect/bluetooth", { action: "on" }, true);
        toast("Airplane mode off.");
      }
      refreshQs();
    }, "airplane"),
  );

  // Wi-Fi networks
  const wbox = document.getElementById("cx-wifi");
  if (!w) wbox.replaceChildren(el("p", { class: "hint" }, "Wi-Fi isn't available (NetworkManager missing)."));
  else if (!w.wifi_on) wbox.replaceChildren(el("p", { class: "hint" }, "Wi-Fi is off."));
  else {
    const nets = [...w.in_range].sort((a, b) => b.active - a.active || b.saved - a.saved || b.signal - a.signal);
    wbox.replaceChildren(el("div", { class: "gh-list" }, ...nets.map((n) => {
      const pw = el("input", { type: "password", placeholder: "Password", autocomplete: "off", class: "pw", hidden: true,
        "aria-label": `Password for ${n.ssid}` });
      const join = async () => {
        if (n.secure && !n.saved && pw.hidden) { pw.hidden = false; pw.focus(); return; }
        if (n.secure && !n.saved && !pw.value) return toast("Type the password first.");
        if (!n.secure && !n.saved && !confirm(`${n.ssid} is an open network: anyone nearby can see the traffic. Join it?`)) return;
        toast(`Joining ${n.ssid}…`);
        const r = await cx("/api/connect/wifi", { action: "join", ssid: n.ssid, password: pw.value || null });
        pw.value = "";
        if (r.ok) refreshQs();
      };
      pw.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); join(); } });
      return el("div", { class: "gh-row" + (n.active ? " active" : "") },
        bars(n.signal),
        el("div", { class: "gh-main" }, el("div", { class: "gh-title" }, n.ssid, n.secure ? icon("lock", "tiny") : null),
          el("div", { class: "gh-sub" }, n.active ? "Connected" : n.saved ? "Saved" : n.secure ? "Secured" : "Open")),
        el("div", { class: "gh-acts" }, pw,
          n.active ? null : el("button", { onclick: join }, "Connect"),
          n.saved ? el("button", { onclick: async () => {
            if (!confirm(`Forget ${n.ssid}? You'll need its password to join again.`)) return;
            await cx("/api/connect/wifi", { action: "forget", ssid: n.ssid }); refreshQs();
          } }, "Forget") : null));
    })), ...(nets.length ? [] : [el("p", { class: "hint" }, "No networks found. Press scan.")]));
  }

  // Bluetooth devices
  const bbox = document.getElementById("cx-bt");
  if (!bt?.available) bbox.replaceChildren(el("p", { class: "hint" }, bt?.message || "No Bluetooth."));
  else if (!bt.powered) bbox.replaceChildren(el("p", { class: "hint" }, "Bluetooth is off."));
  else {
    const dev = (x, paired) => el("div", { class: "gh-row" + (x.connected ? " active" : "") },
      icon(/(head|bud|pod|ear)/i.test(x.name) ? "music" : /(key|mouse|pad|controller)/i.test(x.name) ? "keyboard" : "bluetooth", "dev"),
      el("div", { class: "gh-main" }, el("div", { class: "gh-title" }, x.name),
        el("div", { class: "gh-sub" }, paired ? (x.connected ? "Connected" : "Paired") : "Nearby, not paired")),
      el("div", { class: "gh-acts" },
        paired ? el("button", { onclick: async () => {
          toast(x.connected ? "Disconnecting…" : `Connecting ${x.name}…`);
          await cx("/api/connect/bluetooth", { action: x.connected ? "disconnect" : "connect", address: x.address }); refreshQs();
        } }, x.connected ? "Disconnect" : "Connect")
          : el("button", { onclick: async () => {
            toast(`Pairing ${x.name}…`);
            const r = await cx("/api/connect/bluetooth", { action: "pair", address: x.address });
            if (r.ok) { hub.nearby = (hub.nearby || []).filter((n) => n.address !== x.address); refreshQs(); }
          } }, "Pair"),
        paired ? el("button", { onclick: async () => {
          if (!confirm(`Forget ${x.name}? You'll need to pair it again.`)) return;
          await cx("/api/connect/bluetooth", { action: "forget", address: x.address }); refreshQs();
        } }, "Forget") : null));
    bbox.replaceChildren(...[
      el("div", { class: "gh-list" }, ...(bt.devices || []).map((x) => dev(x, true))),
      (bt.devices || []).length ? null : el("p", { class: "hint" }, "Nothing paired yet. Put the device in pairing mode and press find."),
      hub.nearby?.length ? el("h4", { class: "sub" }, "Nearby") : null,
      el("div", { class: "gh-list" }, ...(hub.nearby || []).map((x) => dev(x, false)))].filter(Boolean));
  }

  // Sound
  const sbox = document.getElementById("cx-sound");
  if (!snd) sbox.replaceChildren(el("p", { class: "hint" }, "Sound settings aren't available."));
  else {
    const vol = el("input", { type: "range", min: "0", max: "100", step: "5", value: snd.volume ?? 50, "aria-label": "Volume" });
    const label = el("b", { class: "vol-num" }, `${snd.volume ?? "—"}%`);
    let t;
    vol.addEventListener("input", () => {
      label.textContent = `${vol.value}%`;
      clearTimeout(t);
      t = setTimeout(() => cx("/api/connect/sound", { volume: Number(vol.value) }, true), 150);
    });
    const outs = snd.outputs || [];
    const out = el("select", { "aria-label": "Sound output" }, ...outs.map((o) => el("option", { value: o.id, selected: o.default }, o.name)));
    out.addEventListener("change", async () => { await cx("/api/connect/sound", { output: out.value }); refreshQs(); });
    sbox.replaceChildren(
      el("div", { class: "row slider-row" }, icon("volume"), vol, label,
        el("button", { onclick: async () => { await cx("/api/connect/sound", { mute: !snd.muted }, true); refreshQs(); } }, snd.muted ? "Unmute" : "Mute")),
      el("label", { class: "check" }, "Output ", out),
      el("button", { onclick: async () => { toast("Checking the sound…"); await cx("/api/connect/sound", { fix: true }); refreshQs(); } }, icon("refresh"), " Fix sound"));
  }

  // Screen
  const scbox = document.getElementById("cx-screen");
  if (scr?.brightness) {
    const b = el("input", { type: "range", min: "5", max: "100", step: "5", value: hub.brightness ?? 80, "aria-label": "Brightness" });
    let t;
    b.addEventListener("input", () => {
      hub.brightness = Number(b.value);
      clearTimeout(t);
      t = setTimeout(() => cx("/api/connect/screen", { brightness: Number(b.value) }, true), 250);
    });
    scbox.replaceChildren(el("div", { class: "row slider-row" }, icon("sun"), b));
  } else {
    scbox.replaceChildren(el("p", { class: "hint" }, "This screen sets its own brightness: use its buttons or remote. Say \"turn off the screen\" to blank it."));
  }

  // Network
  const rows = [["Device name", net?.hostname], ["IP address", net?.ip], ["Router", net?.gateway],
    ...(net?.links || []).map((l) => [l.type === "wifi" ? `Wi-Fi (${l.device})` : `Cable (${l.device})`, l.connected ? l.connection || "connected" : "not connected"])];
  document.getElementById("cx-net").replaceChildren(...rows.filter((r) => r[1]).flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
}

document.getElementById("cx-rescan").addEventListener("click", async () => {
  toast("Scanning for Wi-Fi networks…");
  const r = await cx("/api/connect/wifi", { action: "rescan" }, true);
  if (r.ok && hub.connect) { hub.connect.wifi = r.wifi; renderConnect(); }
});

document.getElementById("cx-btscan").addEventListener("click", async () => {
  toast("Looking for Bluetooth devices in pairing mode (about 10 seconds)…");
  const r = await cx("/api/connect/bluetooth", { action: "scan" }, true);
  if (r.ok) {
    hub.nearby = r.nearby;
    toast(r.nearby.length ? `Found ${r.nearby.length} device${r.nearby.length === 1 ? "" : "s"}.` : "Nothing new found. Is the device in pairing mode?");
    await refreshQs();
    renderConnect();
  }
});

for (const id of ["qs-wifi", "qs-bt", "qs-vol"]) document.getElementById(id).addEventListener("click", () => openPanel("connect"));

// ---------- start ----------

// ---------- Cloudflare: account, Workers AI, Workers ----------
// The sign-in lives with wrangler on the Pi; this page never sees a token.

async function loadCloudflare(refresh) {
  const acct = document.getElementById("cf-account");
  if (!hub.cf || refresh) acct.replaceChildren(el("p", { class: "hint" }, "Checking Cloudflare…"));
  hub.cf = await api("/api/cloudflare" + (refresh ? "?refresh=1" : ""));
  renderCloudflare();
}

function renderCloudflare() {
  const d = hub.cf || {};
  const acct = document.getElementById("cf-account"), ai = document.getElementById("cf-ai"),
    wk = document.getElementById("cf-workers");
  const signIn = el("button", { type: "button", onclick: async () => {
    const r = await cx("/api/cloudflare/signin", {});
    if (r.ok) setTimeout(() => loadCloudflare(true), 30000);
  } }, "Sign in to Cloudflare");
  if (!d.signed_in) {
    acct.replaceChildren(el("p", { class: "hint" }, d.message || "Not signed in."),
      d.installed === false ? null : el("div", { class: "gh-acts" }, signIn), el("p", { class: "hint" },
        "Cloudflare's page opens in the Pi's browser; press Allow, then Refresh here."));
    ai.replaceChildren(el("p", { class: "hint" }, "Sign in to let JARVIS use Workers AI's free daily allowance."));
    wk.replaceChildren();
    return;
  }
  const accounts = d.accounts || [];
  const picker = accounts.length > 1 ? el("select", { "aria-label": "Cloudflare account", onchange: async (e) => {
    await cx("/api/cloudflare/account", { account: e.target.value }); loadCloudflare(true);
  } }, ...accounts.map((a) => el("option", { value: a.id, ...(a.id === d.account ? { selected: "" } : {}) }, a.name))) : null;
  acct.replaceChildren(
    el("div", { class: "gh-row" }, icon("cloud"), el("div", { class: "gh-main" },
      el("div", { class: "gh-title" }, d.email || "Signed in"),
      el("div", { class: "gh-sub" }, (accounts.find((a) => a.id === d.account) || {}).name || ""))),
    picker,
    el("div", { class: "gh-acts" },
      el("button", { type: "button", onclick: () => openUrl(d.dashboard) }, "Open dashboard"),
      el("button", { type: "button", class: "warn-btn", onclick: async () => {
        if (!confirm("Sign out of Cloudflare on this Pi? JARVIS stops using Workers AI until you sign in again.")) return;
        await cx("/api/cloudflare/signout", {}); loadCloudflare(true);
      } }, "Sign out")),
    ...(d.problems || []).map((m) => el("p", { class: "hint" }, m)));
  ai.replaceChildren(el("p", { class: "hint" }, "JARVIS can use Cloudflare's free daily allowance with this sign-in. It's in the AI chain; its usage shows on Home."),
    el("div", { class: "gh-acts" },
      el("button", { type: "button", onclick: () => cx("/api/ai/test", { provider: "cloudflare" }) }, "Test Workers AI")));
  const items = d.workers?.items || [];
  wk.replaceChildren(...(items.length ? items.map((w) => el("div", { class: "gh-row" },
    el("span", { class: "rdot " + (w.health ? (w.health.ok ? "ok" : "fail") : "skip") }),
    el("div", { class: "gh-main" },
      el("div", { class: "gh-title" }, w.name + (w.nova ? " · NØVA" : "")),
      el("div", { class: "gh-sub" }, [w.modified ? `changed ${since(w.modified)} ago` : "",
        w.health ? (w.health.ok ? "healthy" : "not answering") : ""].filter(Boolean).join(" · "))),
    el("div", { class: "gh-acts" },
      w.url ? el("button", { type: "button", onclick: () => openUrl(w.url) }, "Open") : null,
      el("button", { type: "button", onclick: () => openUrl(w.dashboard) }, "Dashboard"))))
    : [el("p", { class: "hint" }, "No Workers on this account yet.")]));
}

document.getElementById("cf-refresh")?.addEventListener("click", () => loadCloudflare(true));

(async function startHub() {
  while (!state.settings) await new Promise((r) => setTimeout(r, 100));   // launcher.js loads settings first
  setupSearch();
  loadUsage();
  loadGhWidget();
  refreshQs();
  setInterval(loadUsage, 60 * 1000);
  setInterval(loadGhWidget, 3 * 60 * 1000);
  setInterval(refreshQs, 30 * 1000);
})();
