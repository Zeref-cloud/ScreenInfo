"use strict";
/* ---------- helpers ---------- */
const $ = id => document.getElementById(id);
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el[k] = v;
    else if (k === "class") el.className = v;
    else if (["value", "checked", "disabled", "hidden", "selected", "htmlFor"].includes(k)) el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat(Infinity)) if (c != null && c !== false) el.append(c);
  return el;
}
const PATHS = {
  tv: '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M9 20h6"/>',
  lib: '<rect x="3" y="5" width="18" height="14" rx="1.5"/><path d="m4 17 5-5 4 4 3-3 4 4"/><circle cx="15.5" cy="9" r="1.3"/>',
  list: '<path d="M4 6h10M4 11h10M4 16h6"/><path d="m16 13 5 3.2-5 3.2z" fill="currentColor"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3.5 2"/>', gear: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="2.6"/><circle cx="8" cy="17" r="2.6"/>',
  x: '<path d="m6 6 12 12M18 6 6 18"/>', power: '<path d="M12 3v8"/><path d="M7 6.2a8 8 0 1 0 10 0"/>',
  up: '<path d="m6 15 6-6 6 6"/>', down: '<path d="m6 9 6 6 6-6"/>', left: '<path d="m15 6-6 6 6 6"/>', right: '<path d="m9 6 6 6-6 6"/>',
  back: '<path d="M9 6 4 11l5 5"/><path d="M4 11h10a5 5 0 0 1 0 10h-3"/>', home: '<path d="m4 11 8-7 8 7v9h-5v-6H9v6H4z"/>',
  mute: '<path d="M4 9.5v5h3.5L12 19V5L7.5 9.5z"/><path d="m16 9.5 5 5M21 9.5l-5 5"/>', menu: '<path d="M5 7h14M5 12h14M5 17h14"/>',
  play: '<path d="M8 5v14l11-7z" fill="currentColor"/>', pause: '<path d="M8 5v14M16 5v14" stroke-width="3"/>', stop: '<rect x="6" y="6" width="12" height="12" fill="currentColor"/>',
  rewind: '<path d="M12 6v12l-8-6zM20 6v12l-8-6z" fill="currentColor"/>', forward: '<path d="M4 6v12l8-6zM12 6v12l8-6z" fill="currentColor"/>',
  edit: '<path d="m4 20 1-4L16 5l3 3L8 19z"/>', trash: '<path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"/>', source: '<path d="M4 8V5h16v14H4v-3"/><path d="M3 12h9m-3-3 3 3-3 3"/>', cast: '<path d="M3 9V5h18v14h-7"/><path d="M3 13a6 6 0 0 1 6 6M3 17a2 2 0 0 1 2 2"/>',
};
function icon(n) { const s = h("span", {style: "display:contents", "aria-hidden": "true"}); s.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${PATHS[n]}</svg>`; return s; }
const btn = (label, onclick, cls = "", ic) => h("button", {class: "btn " + cls, type: "button", onclick}, ic && icon(ic), label);
const ico = (ic, label, onclick, extra = {}) => h("button", {class: "ico", type: "button", "aria-label": label, title: label, onclick, ...extra}, icon(ic));
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const mmss = s => { s = Math.round(s || 0); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };

function toast(msg, bad) {
  const t = h("div", {class: bad ? "bad" : ""}, msg);
  $("toasts").append(t);
  setTimeout(() => t.remove(), bad ? 9000 : 3500);
}
async function api(method, url, body) {
  let r;
  try {
    r = await fetch(url, {method, headers: body ? {"Content-Type": "application/json"} : {}, body: body ? JSON.stringify(body) : undefined});
  } catch { throw new Error("The ScreenInfo PC is not answering."); }
  if (r.status === 401) { location.href = "/login"; throw new Error("Please sign in."); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `Error ${r.status}`);
  return d;
}
const attempt = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message, true); } };
/* Send one action to one or many TVs and report per TV. */
const act = attempt(async (tvs, action, extra = {}, good) => {
  const {results} = await api("POST", "/api/do", {tvs, action, ...extra});
  const bad = results.filter(r => !r.ok), okn = results.length - bad.length;
  if (bad.length) toast(bad.map(r => `${tvOf(r.tv)?.name}: ${r.message}`).join("\n"), true);
  if (okn && good !== null) {
    const m = results.length === 1 ? results[0].message || good : good && `${good} on ${plural(okn, "TV")}`;
    if (m) toast(m);
  }
  return !bad.length;
});

function dialog(title, body, {wide, buttons = [], onclose} = {}) {
  const d = h("dialog", {class: wide ? "wide" : "", "aria-label": title},
    h("div", {class: "row"}, h("h2", {class: "grow"}, title), ico("x", "Close", () => d.close())), body,
    buttons.length ? h("div", {class: "foot"}, buttons) : null);
  d.addEventListener("close", () => { d.remove(); onclose?.(); });
  d.addEventListener("mousedown", e => { if (e.target === d) d.close(); });
  document.body.append(d); d.showModal();
  return d;
}
const confirmBox = (title, text, yes) => new Promise(res => {
  let v = false;
  const d = dialog(title, h("p", {}, text), {buttons: [btn("Cancel", () => d.close()), btn(yes, () => { v = true; d.close(); }, "bad")], onclose: () => res(v)});
});

/* ---------- state ---------- */
let S = null, view = "tvs", open = null, tab = "remote", editing = null;
const sel = new Set();
const tvOf = id => S?.tvs.find(t => t.id === id);
const mediaOf = id => S?.media.find(m => m.id === id);
const listeners = new Set(); // dialogs that follow live state

function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/ws`);
  ws.onmessage = e => { S = JSON.parse(e.data); $("lost").hidden = true; update(); };
  ws.onclose = async () => {
    if (S) $("lost").hidden = false;
    setTimeout(async () => { try { await api("GET", "/api/state"); } catch {} connect(); }, 2500);
  };
}
function update() {
  for (const id of sel) if (!tvOf(id)) sel.delete(id);
  if (open && !tvOf(open)) open = null;
  render(); listeners.forEach(f => f());
}
const last = {};
/* Redraw a region only when its data changed, keeping keyboard focus. */
function region(el, key, data, draw) {
  const sig = JSON.stringify(data);
  if (last[key] === sig) return;
  last[key] = sig;
  const f = el.contains(document.activeElement) ? document.activeElement.closest("[data-k]")?.dataset.k : null;
  el.replaceChildren(...[draw()].flat(Infinity).filter(Boolean));
  if (f) el.querySelector(`[data-k="${CSS.escape(f)}"]`)?.focus();
}
function render() {
  if (!S) return;
  region($("nav"), "nav", [view, !!editing], drawNav);
  const m = $("main");
  if (view === "tvs") region(m, "main", ["tvs", S.tvs.map(t => [t, {...t.status, position: 0}, 0]).map(([t, st]) => ({...t, status: st, checked: 0})), [...sel], open], drawTvs);
  else if (view === "library") region(m, "main", ["library", S.media], drawLibrary);
  else if (view === "playlists" && editing) region(m, "main", ["edit", editing.key], drawEditor);
  else if (view === "playlists") region(m, "main", ["playlists", S.playlists, S.media, S.tvs.map(t => t.signage?.playlist)], drawPlaylists);
  else if (view === "schedule") region(m, "main", ["schedule", S.schedules, S.playlists, S.tvs.map(t => [t.id, t.name, t.group])], drawSchedule);
  drawPanel(); drawBulk();
}
function go(v) { if (view === "playlists" && editing?.dirty && !confirm("Leave without saving this playlist?")) return; editing = null; view = v; if (v !== "tvs") { open = null; sel.clear(); } render(); scrollTo(0, 0); }

function drawNav() {
  const b = (id, ic, label) => h("button", {type: "button", "data-k": id, "aria-current": view === id ? "page" : null, onclick: () => go(id)}, icon(ic), label);
  return [h("div", {class: "brand"}, h("img", {src: "/static/icon.svg", alt: ""}), "ScreenInfo"),
    b("tvs", "tv", "TVs"), b("library", "lib", "Library"), b("playlists", "list", "Playlists"), b("schedule", "clock", "Schedule"),
    h("button", {class: "end", type: "button", onclick: settings}, icon("gear"), "Settings")];
}

/* ---------- the wall ---------- */
const mainPair = t => t.connections.find(c => c.pairing && !c.paired && c.kind !== "adb");
const hasDisplay = t => t.connections.some(c => c.kind === "mdc");
function screenFace(t, live) {
  const v = t.view;
  if (live) return [live];
  if (v.how === "off") return [h("span", {class: "off", title: t.status.online ? "Standby" : "Not answering"})];
  if (v.thumb) return [h("img", {src: v.thumb, alt: "", loading: "lazy"}), h("div", {class: "cap cut"}, v.label)];
  return [h("div", {class: "say"}, v.label || "On")];
}
function statusLine(t) {
  const s = t.status;
  let cls = "on", text;
  if (!t.checked && !t.page_alive) [cls, text] = ["", "Checking"];
  else if (t.signage?.note) [cls, text] = ["warn", "Signage needs attention"];
  else if (!s.online) [cls, text] = ["", t.ip ? "Off or out of reach" : "Waiting for its page to open"];
  else if (!s.power) [cls, text] = ["", "Standby"];
  else if (t.signage) text = "Signage: " + (S.playlists.find(p => p.id === t.signage.playlist)?.name || "playlist");
  else text = {playing: "Playing", paused: "Paused", buffering: "Loading"}[s.state] || "On";
  return h("div", {class: "stat " + cls}, h("i"), h("span", {class: "cut"}, text));
}
function drawTvs() {
  const head = h("header", {}, h("h1", {}, "TVs"), S.tvs.length > 1 && btn(sel.size === S.tvs.length ? "Clear selection" : "Select all", () => {
    if (sel.size === S.tvs.length) sel.clear(); else S.tvs.forEach(t => sel.add(t.id)); render();
  }, "quiet"), displays().length ? btn("Set up Samsung displays", () => displaySetup()) : null, btn("Find TVs", () => findTvs(), S.tvs.length ? "" : "main"));
  if (!S.tvs.length) return [head, h("div", {class: "empty"}, h("h2", {}, "No TVs yet"),
    h("p", {}, "Turn on a TV that is on the same network as this PC, then search. ScreenInfo finds Samsung, LG, Sony, Android and Google TV, Chromecast, Roku, Fire TV and any TV with DLNA."),
    h("div", {class: "row"}, btn("Find TVs", () => findTvs(true), "main"), btn("Add one by hand", addBlank)))];
  const groups = [...new Set(S.tvs.map(t => t.group))].sort((a, b) => !a - !b || a.localeCompare(b));
  return [head, ...groups.map(g => {
    const tvs = S.tvs.filter(t => t.group === g).sort((a, b) => a.name.localeCompare(b.name, undefined, {numeric: true}));
    const all = tvs.every(t => sel.has(t.id));
    return h("section", {class: "site"}, groups.length > 1 || g ? h("div", {class: "row"}, h("h2", {}, g || "No location"),
      btn(all ? "Deselect" : "Select", () => { tvs.forEach(t => all ? sel.delete(t.id) : sel.add(t.id)); render(); }, "quiet small")) : null,
    h("div", {class: "wall"}, tvs.map(t => h("div", {class: "tv" + (sel.has(t.id) ? " sel" : "")},
      h("button", {class: "set", type: "button", "data-k": "tv" + t.id, "aria-label": `Open ${t.name}`, onclick: () => { open = t.id; tab = "remote"; last.panel = null; render(); }}, h("div", {class: "glass"}, screenFace(t))),
      h("div", {class: "under"}, h("label", {class: "pick"}, h("input", {type: "checkbox", "data-k": "c" + t.id, checked: sel.has(t.id), "aria-label": `Select ${t.name}`, onchange: e => { e.target.checked ? sel.add(t.id) : sel.delete(t.id); render(); }})),
        h("div", {class: "grow"}, h("b", {class: "cut"}, t.name), statusLine(t),
          mainPair(t) && h("button", {class: "flag", type: "button", style: "margin-top:6px", onclick: () => pair(t.id, mainPair(t))}, mainPair(t).kind === "mdc" ? "Connect display control" : "Connect remote")))))));
  })];
}
function drawBulk() {
  const b = $("bulk");
  b.hidden = !sel.size || view !== "tvs";
  if (b.hidden) return;
  const ids = [...sel];
  region(b, "bulk", ids, () => [h("b", {}, plural(ids.length, "TV")), btn("Cast", () => castDialog(ids), "", "cast"), btn("Signage", () => signageDialog(ids), "", "list"), btn("Take over", () => { toast("Taking over, up to a minute"); act(ids, "takeover", {}, "Took over"); }, "", "tv"),
    btn("Stop", () => act(ids, "media", {cmd: "stop"}, "Stopped"), "", "stop"), btn("Turn on", () => act(ids, "power_on", {}, "Wake signal sent"), ""), btn("Turn off", () => act(ids, "power_off", {}, "Turned off"), ""),
    btn("Mute", () => act(ids, "mute", {muted: true}, "Muted"), ""), btn("Set location", () => setGroup(ids), ""), ico("x", "Clear selection", () => { sel.clear(); render(); })]);
}
function setGroup(ids) {
  const i = h("input", {list: "groups", placeholder: "Head office lobby", maxlength: 60});
  const d = dialog("Set location", h("label", {}, "Location", i, groupList()), {buttons: [btn("Save", attempt(async () => {
    for (const id of ids) await api("PATCH", `/api/tvs/${id}`, {group: i.value});
    d.close();
  }), "main")]});
}
const groupList = () => h("datalist", {id: "groups"}, [...new Set(S.tvs.map(t => t.group).filter(Boolean))].map(g => h("option", {value: g})));

/* ---------- finding and pairing ---------- */
function findTvs(now) {
  const range = h("input", {placeholder: "192.168.20.0/24", "aria-label": "Address or range", onkeydown: e => e.key === "Enter" && scan(range.value)});
  const out = h("div", {class: "stack"});
  const scan = attempt(r => api("POST", "/api/scan", {range: r}));
  const draw = () => {
    const s = S.scan;
    out.replaceChildren(...[
      s.running ? h("p", {}, s.progress ? `Checking ${s.progress}` : "Searching the network. This takes about ten seconds.") : null,
      !s.running && s.error && !s.found.length ? h("p", {}, s.error + " Check that the TV is on and on this network. If the TV is on another subnet or VLAN, enter its address below.") : null,
      s.found.length ? h("div", {class: "list"}, s.found.map(f => h("div", {class: "it"}, h("div", {class: "grow"}, h("h3", {class: "cut"}, f.name),
        h("div", {class: "small soft"}, [f.brand, f.model].filter(Boolean).join(" "), ` at ${f.ip}`)),
        btn("Add", attempt(async e => { e.target.disabled = true; const r = await api("POST", "/api/tvs", {ip: f.ip}); offerPair(r.id); }), "main")))) : null].filter(Boolean));
  };
  listeners.add(draw);
  dialog("Find TVs", h("div", {class: "stack"}, h("div", {}, btn("Search this network", () => scan(""), "main")), out,
    h("div", {class: "stack", style: "border-top:1px solid var(--line);padding-top:16px"}, h("label", {}, "Search another subnet, VLAN or site", h("div", {class: "row", style: "flex-wrap:nowrap"}, range, btn("Check", () => scan(range.value)))),
      h("p", {class: "small soft"}, "Searching by address also reaches TVs at other sites, as long as this PC can route to them."),
      h("div", {}, btn("Add a screen by hand", addBlank, "quiet")))), {onclose: () => listeners.delete(draw)});
  draw(); if (now) scan("");
}
function offerPair(id) {
  const t = tvOf(id);
  if (!t) return void setTimeout(() => offerPair(id), 300);
  const c = mainPair(t);
  if (c) pair(id, c); else toast(`${t.name} added`);
}
function addBlank() {
  const name = h("input", {placeholder: "Reception screen", maxlength: 80}), ip = h("input", {placeholder: "Optional"});
  const d = dialog("Add a screen by hand", h("div", {class: "stack"}, h("p", {}, "For a TV that the search does not find. Any TV, tablet or PC with a web browser can show your library and playlists this way."), h("label", {}, "Name", name), h("label", {}, "Its IP address", ip)),
    {buttons: [btn("Add screen", attempt(async () => { const r = await api("POST", "/api/tvs", {blank: true, name: name.value, ip: ip.value}); d.close(); view = "tvs"; open = r.id; tab = "details"; document.querySelectorAll("dialog").forEach(x => x.close()); setTimeout(render, 400); }), "main")]});
}
const PAIR_TEXT = {
  samsung: "The TV will ask whether to allow ScreenInfo. Choose Allow with the TV's own remote.",
  lg: "The TV will ask whether to accept ScreenInfo. Choose Yes or Accept with the TV's own remote.",
  androidtv: "The TV will show a six-character code.",
  mdc: "This is a Samsung commercial display. Connecting its control port lets ScreenInfo take over the screen, switch sources and set the volume. If the display has Secured Protocol turned on, you will need its PIN.",
  adb: "First turn on USB debugging on the TV: Settings, System, About, press OK on the build number seven times, then open Developer options. After you press Start, tick Always allow on the TV and choose Allow. Debugging gives this PC full control of the TV, so only use it on a network you trust.",
};
function pair(id, c) {
  const t = tvOf(id), msg = h("p", {class: "err", role: "alert"}), body = h("div", {class: "stack"}, h("p", {}, PAIR_TEXT[c.kind]), msg);
  const done = () => { d.close(); toast(`Connected to ${t.name}`); setTimeout(() => { const n = tvOf(id), more = n && mainPair(n); if (more && more.kind !== c.kind) pair(id, more); }, 900); };
  const start = h("button", {class: "btn main", type: "button", onclick: async () => {
    start.disabled = true; msg.textContent = ""; start.textContent = c.pairing === "code" ? "Starting" : "Waiting for the TV";
    try {
      const r = await api("POST", `/api/tvs/${id}/pair`, {kind: c.kind});
      if (r.done) return done();
      const pin = r.ask === "pin";
      const code = h("input", {autocomplete: "off", maxlength: 8, inputmode: pin ? "numeric" : null, style: "font-size:24px;letter-spacing:.2em;max-width:210px;text-transform:uppercase"});
      const send = btn("Connect", async () => { send.disabled = true; try { await api("POST", `/api/tvs/${id}/pair`, {kind: c.kind, code: code.value}); done(); } catch (e) { msg.textContent = e.message; send.disabled = false; start.hidden = false; start.disabled = false; start.textContent = "Get a new code"; start.hidden = pin; } }, "main");
      code.onkeydown = e => e.key === "Enter" && send.click();
      body.replaceChildren(h("label", {}, pin ? "Display PIN" : "Code on the TV", code), pin ? h("p", {class: "small soft"}, "The PIN that opens the display's settings. New displays use 0000 or 000000. Several wrong tries block sign-in for a while.") : "", h("div", {}, send), msg); start.hidden = true; code.focus();
    } catch (e) { msg.textContent = e.message; start.disabled = false; start.textContent = "Try again"; }
  }}, "Start");
  const d = dialog(`Connect to ${t.name}`, body, {buttons: [start]});
}

/* ---------- one TV ---------- */
let liveOn = false, liveTimer = 0, liveImg = null;
function stopLive() { liveOn = false; clearTimeout(liveTimer); liveImg = null; }
function startLive(id) {
  liveOn = true; liveImg = h("img", {alt: "Live picture from the TV"});
  const tick = async () => {
    if (!liveOn || open !== id) return;
    try {
      const r = await fetch(`/api/tvs/${id}/screen.jpg?t=${Date.now()}`);
      if (!r.ok) throw new Error((await r.json()).error);
      const url = URL.createObjectURL(await r.blob()), old = liveImg?.src;
      if (liveImg) liveImg.src = url;
      if (old) URL.revokeObjectURL(old);
      liveTimer = setTimeout(tick, 1200);
    } catch (e) { toast(e.message, true); stopLive(); last.face = null; render(); }
  };
  tick();
}
function drawPanel() {
  const p = $("panel"), t = open && tvOf(open);
  document.body.classList.toggle("open", !!t);
  if (!t) { if (!p.hidden) { p.hidden = true; p.replaceChildren(); last.panel = last.face = last.vol = null; stopLive(); } return; }
  p.hidden = false;
  const caps = new Set(t.caps);
  if (last.panelId !== t.id) { stopLive(); last.panelId = t.id; last.panel = null; }
  region(p, "panel", [t.id, tab, t.caps, t.connections, t.name, t.group, t.mac, t.ip, t.signage && {...t.signage, note: 0}, t.page_alive, S.playlists.map(x => [x.id, x.name]), caps.has("volume")], () => {
    last.face = last.vol = null;
    const tabs = [["remote", "Remote"], ["apps", "Apps"], ["signage", "Signage"], ["details", "Details"]];
    return [h("div", {class: "row", style: "flex-wrap:nowrap"}, h("h2", {class: "grow cut"}, t.name), ico("x", "Close", () => { open = null; render(); })),
      h("div", {id: "face"}), h("div", {class: "quick"}, btn("Cast", () => castDialog([t.id]), "main", "cast"), btn("Stop", () => act([t.id], "media", {cmd: "stop"}, "Stopped"), "", "stop"),
        btn("Turn on", () => act([t.id], "power_on", {}, "Wake signal sent"), "", "power"), btn("Turn off", () => act([t.id], "power_off", {}, "Turned off"), "", "power")),
      caps.has("takeover") ? h("div", {style: "margin:-6px 0 14px"}, t.page_alive ? btn("Give the screen back", () => act([t.id], "release", {}, "Screen handed back"), "wide") : btn("Take over screen", async e => {
        const b = e.currentTarget; b.disabled = true; b.textContent = "Taking over, up to a minute";
        if (!await act([t.id], "takeover", {}, "ScreenInfo has the screen") && hasDisplay(t)) displayHelp(t);
        if (b.isConnected) { b.disabled = false; b.textContent = "Take over screen"; }
      }, "wide")) : null,
      h("div", {id: "vol"}), h("div", {class: "tabs", role: "tablist"}, tabs.map(([k, l]) => h("button", {type: "button", role: "tab", "data-k": "tab" + k, "aria-selected": String(tab === k), onclick: () => { tab = k; render(); }}, l))),
      h("div", {}, {remote: tabRemote, apps: tabApps, signage: tabSignage, details: tabDetails}[tab](t, caps))];
  });
  region($("face"), "face", [t.view, t.status.state, t.status.online, t.status.power, liveOn], () => [h("div", {class: "glass"}, screenFace(t, liveOn && liveImg)),
    h("div", {class: "row", style: "margin-top:8px;min-height:40px"}, h("div", {class: "grow"}, statusLine(t), t.view.how === "sent" && !liveOn ? h("div", {class: "small soft"}, "Shows what ScreenInfo sent, not a camera view") : null),
      caps.has("screenshot") && btn(liveOn ? "Stop live view" : "Live view", () => { liveOn ? stopLive() : startLive(t.id); render(); }))]);
  const s = t.status;
  region($("vol"), "vol", caps.has("set_volume") ? [s.volume, s.muted, t.id] : [t.id], () => !caps.has("set_volume") ? [] : h("div", {class: "row", style: "flex-wrap:nowrap"},
    h("button", {class: "ico", type: "button", "data-k": "mute", "aria-pressed": String(!!s.muted), "aria-label": s.muted ? "Unmute" : "Mute", style: s.muted ? "color:var(--red)" : "", onclick: () => act([t.id], "mute", {muted: !s.muted}, null)}, icon("mute")),
    h("input", {type: "range", min: 0, max: 100, value: s.volume ?? 0, "data-k": "volume", "aria-label": "Volume", oninput: e => { e.target.nextSibling.textContent = e.target.value; }, onchange: e => act([t.id], "volume", {level: +e.target.value}, null)}), h("span", {style: "min-width:28px;text-align:right"}, String(s.volume ?? "?"))));
}
function tabRemote(t, caps) {
  if (!caps.has("key")) {
    const c = mainPair(t);
    if (c) return h("div", {class: "stack"}, h("p", {}, "Connect once to use the remote, open apps and read the TV's status."), h("div", {}, btn("Connect", () => pair(t.id, c), "main")));
    const media = caps.has("media_control") && h("div", {class: "row"}, btn("Play", () => act([t.id], "media", {cmd: "play"}, null), "", "play"), btn("Pause", () => act([t.id], "media", {cmd: "pause"}, null), "", "pause"));
    return h("div", {class: "stack"}, h("p", {}, "This TV takes media but has no remote-control connection."), media);
  }
  const k = (key, label, inner, cls = "") => h("button", {type: "button", class: cls, "aria-label": label, title: label, onclick: () => act([t.id], "key", {key}, null)}, inner);
  const color = (key, c) => h("button", {type: "button", "aria-label": `${key} key`, style: `background:${c}`, onclick: () => act([t.id], "key", {key}, null)});
  const txt = h("input", {placeholder: "Type into the TV", "aria-label": "Text for the TV", onkeydown: e => e.key === "Enter" && sendText()});
  const sendText = () => txt.value && act([t.id], "text", {text: txt.value}, "Typed").then(ok => { if (ok) txt.value = ""; });
  const nums = h("div", {class: "nums", hidden: true}, [1, 2, 3, 4, 5, 6, 7, 8, 9].map(n => k(String(n), String(n), String(n))), h("span"), k("0", "0", "0"));
  return h("div", {class: "stack"}, h("div", {class: "remote", tabindex: 0, "aria-label": "Remote. Arrow keys, Enter and Backspace work here.", onkeydown: e => {
      const m = {ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right", Backspace: "back", Escape: "back"}[e.key] || (e.key === "Enter" && e.target.classList.contains("remote") ? "ok" : null);
      if (m) { e.preventDefault(); act([t.id], "key", {key: m}, null); }
    }},
    h("div", {class: "r"}, k("power", "Power", icon("power"), "pw"), k("source", "Input", icon("source")), k("mute", "Mute", icon("mute"))),
    h("div", {class: "pad"}, k("up", "Up", icon("up"), "up"), k("left", "Left", icon("left"), "left"), k("ok", "OK", "OK", "ok"), k("right", "Right", icon("right"), "right"), k("down", "Down", icon("down"), "down")),
    h("div", {class: "r"}, k("back", "Back", icon("back")), k("home", "Home", icon("home")), k("menu", "Menu", icon("menu"))),
    h("div", {class: "r"}, h("div", {class: "rock"}, k("volup", "Volume up", "+"), h("span", {}, "Vol"), k("voldown", "Volume down", "−")),
      h("div", {style: "display:grid;gap:10px"}, h("div", {class: "r", style: "gap:8px"}, k("play", "Play", icon("play")), k("pause", "Pause", icon("pause"))), h("div", {class: "r", style: "gap:8px"}, k("rewind", "Rewind", icon("rewind")), k("forward", "Fast forward", icon("forward")))),
      h("div", {class: "rock"}, k("chup", "Channel up", icon("up")), h("span", {}, "Ch"), k("chdown", "Channel down", icon("down")))),
    h("div", {class: "r col"}, color("red", "#e0402f"), color("green", "#22a45d"), color("yellow", "#f3b90c"), color("blue", "#2a5bff")), nums,
    h("button", {type: "button", style: "width:auto;height:34px;border-radius:17px;font-size:13px", onclick: e => { nums.hidden = !nums.hidden; e.target.textContent = nums.hidden ? "Numbers" : "Hide numbers"; }}, "Numbers")),
    caps.has("send_text") && h("div", {class: "row", style: "flex-wrap:nowrap"}, txt, btn("Send", sendText)),
    caps.has("toast") && btn("Show a pop-up message", () => { const i = h("input", {maxlength: 200}); const d = dialog("Pop-up message", h("label", {}, "Message", i), {buttons: [btn("Show", async () => { if (await act([t.id], "toast", {text: i.value}, "Shown")) d.close(); }, "main")]}); }));
}
function tabApps(t, caps) {
  const box = (what, action, empty) => {
    const el = h("div", {class: "apps"}, h("span", {class: "soft"}, "Loading"));
    api("GET", `/api/tvs/${t.id}/${what}`).then(l => el.replaceChildren(...(l.length ? l.map(a => btn(a.name, () => act([t.id], action, {id: a.id}, `Opened ${a.name}`))) : [h("span", {class: "soft"}, empty)])))
      .catch(e => el.replaceChildren(h("span", {style: "grid-column:1/-1"}, e.message)));
    return el;
  };
  const url = h("input", {placeholder: "example.com", "aria-label": "Web address", onkeydown: e => e.key === "Enter" && goUrl()}), goUrl = () => act([t.id], "open_url", {url: url.value}, "Opened");
  const any = caps.has("inputs") || caps.has("apps");
  return h("div", {class: "stack"}, caps.has("inputs") && [h("h3", {}, "Inputs"), box("inputs", "input", "No inputs reported.")],
    caps.has("open_url") || caps.has("open_link") ? [h("h3", {}, "Open a web page"), h("div", {class: "row", style: "flex-wrap:nowrap"}, url, btn("Open", goUrl))] : null,
    caps.has("apps") && [h("h3", {}, "Apps"), box("apps", "launch", "The TV did not list its apps.")],
    !any && h("p", {}, mainPair(t) ? "Connect to this TV first to see its apps and inputs." : "This TV does not share its apps or inputs."));
}
function tabSignage(t) {
  const s = t.signage, pl = h("select", {}, S.playlists.map(p => h("option", {value: p.id, selected: s?.playlist === p.id}, p.name)));
  const mode = h("select", {}, [["auto", "Choose for me"], ["page", "On the TV's web browser"], ["direct", "Sent from this PC, item by item"]].map(([v, l]) => h("option", {value: v, selected: s?.mode === v}, l)));
  return h("div", {class: "stack"},
    S.playlists.length ? [h("label", {}, "Playlist", pl), h("label", {}, "How to show it", mode),
      h("p", {class: "small soft"}, "The TV's browser gives smooth changes, the ticker and the clock, and keeps going if this PC restarts. Sending from this PC works on TVs without a browser."),
      h("div", {class: "row"}, btn(s ? "Restart" : "Start signage", () => act([t.id], "signage", {playlist: pl.value, mode: mode.value}, "Signage started"), "main"), s && btn("Stop signage", () => act([t.id], "signage_stop", {}, "Signage stopped"), "bad"))]
      : [h("p", {}, "Make a playlist first. It can mix pictures, videos, messages and web pages."), h("div", {}, btn("New playlist", () => { go("playlists"); newPlaylist(); }, "main"))],
    s && h("label", {class: "check"}, h("input", {type: "checkbox", checked: s.keep, onchange: attempt(e => api("PATCH", `/api/tvs/${t.id}`, {keep: e.target.checked}))}), "Reopen it if the TV restarts or someone closes it"),
    s && t.signage.note ? h("p", {class: "err"}, t.signage.note) : null,
    h("div", {class: "stack", style: "border-top:1px solid var(--line);padding-top:14px"}, h("h3", {}, "This TV's page"), hasDisplay(t) && !t.page_alive ? [h("div", {}, btn("Set it up from here", () => displaySetup(t.id))), h("p", {class: "small soft"}, "Or on the display itself:"), displaySteps(t)] : h("p", {class: "small"}, t.page_alive ? "Open on the TV now." : "If the page does not open by itself, type this address into the TV's web browser:"),
      hasDisplay(t) && !t.page_alive ? null : h("b", {style: "overflow-wrap:anywhere;user-select:all"}, t.page_url.replace("http://", ""))));
}
function tabDetails(t) {
  const name = h("input", {value: t.name, maxlength: 80}), group = h("input", {value: t.group, list: "groups", maxlength: 60, placeholder: "Head office lobby"}), mac = h("input", {value: t.mac || "", placeholder: "a1:b2:c3:d4:e5:f6"});
  return h("div", {class: "stack"}, h("label", {}, "Name", name), h("label", {}, "Location", group, groupList()), h("label", {}, "MAC address, used to turn the TV on", mac),
    h("div", {}, btn("Save", attempt(async () => { await api("PATCH", `/api/tvs/${t.id}`, {name: name.value, group: group.value, mac: mac.value}); toast("Saved"); }), "main")),
    h("p", {class: "small soft"}, [t.brand, t.model].filter(Boolean).join(" "), t.ip ? ` at ${t.ip}` : ""),
    t.connections.length ? h("div", {}, h("h3", {style: "margin-bottom:8px"}, "Connections"), t.connections.map(c => h("div", {class: "conn"}, h("div", {class: "row"}, h("div", {class: "grow stat " + (c.paired ? "on" : "")}, h("i"), c.label), c.pairing && btn(c.paired ? "Connect again" : "Connect", () => pair(t.id, c))),
      c.kind === "adb" && !c.paired ? h("p", {class: "small soft"}, "Optional. Adds live view, the full app list and web pages.") : null))) : null,
    h("div", {}, btn("Remove this TV", async () => { if (await confirmBox(`Remove ${t.name}?`, "Its name, connections and signage settings are deleted from ScreenInfo. The TV itself is not changed.", "Remove")) { await attempt(() => api("DELETE", `/api/tvs/${t.id}`))(); } }, "bad")));
}

/* ---------- Samsung commercial displays ---------- */
const displays = () => S.tvs.filter(hasDisplay);
const linked = (t, k) => t.connections.some(c => c.kind === k && c.paired);
const ready = t => linked(t, "mdc") && linked(t, "samsung");
/* Three steps: connect all, show ScreenInfo the way on one display, repeat on the rest. */
function displaySetup(first) {
  const body = h("div", {class: "stack", style: "gap:26px"}), pin = h("input", {inputmode: "numeric", maxlength: 8, placeholder: "Only if asked", style: "max-width:170px"});
  const chosen = new Set(), teacher = h("select", {}), rec = {on: false, steps: [], last: 0, busy: false};
  const trail = h("p", {class: "small", style: "min-height:20px"}), pad = h("div", {class: "teach"});
  const rows = h("div", {}), copyRows = h("div", {}), copyHead = h("div", {});
  const row = (t, extra) => { const j = S.job.rows[t.id]; return h("div", {class: "it"}, extra, h("div", {class: "grow"}, h("h3", {class: "cut"}, t.name), h("div", {class: "small " + (j?.state === "failed" ? "err" : "soft")}, j ? j.text : `${t.model || "Samsung display"} at ${t.ip}`))); };
  const mark = (good, text) => h("div", {class: "stat " + (good ? "on" : "")}, h("i"), text);
  const draw = () => {
    const ds = displays(), ok = ds.filter(ready);
    rows.replaceChildren(h("div", {class: "list"}, ds.map(t => h("div", {class: "it"}, row(t).firstChild, mark(linked(t, "mdc"), "Control"), mark(linked(t, "samsung"), "Remote")))));
    const pick = teacher.value || first;
    teacher.replaceChildren(...ok.map(t => h("option", {value: t.id, selected: t.id === pick}, t.name)));
    teacher.disabled = rec.on;
    copyHead.replaceChildren(S.taught ? h("p", {}, `Recorded ${plural(S.taught.steps.length, "step")}${S.taught.model ? ` on a ${S.taught.model}` : ""}. Use them on displays of the same model.`) : h("p", {class: "soft"}, "Finish step 2 first."));
    copyRows.replaceChildren(S.taught ? h("div", {class: "list"}, ok.map(t => row(t, h("input", {type: "checkbox", checked: chosen.has(t.id), "aria-label": `Set up ${t.name}`, onchange: e => e.target.checked ? chosen.add(t.id) : chosen.delete(t.id)})))) : "");
    copyBtn.disabled = !S.taught || S.job.running || rec.on; conBtn.disabled = S.job.running || rec.on || ds.every(ready);
    conBtn.textContent = S.job.running && S.job.title === "Connecting" ? "Connecting" : "Connect all";
  };
  const post = attempt((what, d) => api("POST", `/api/displays/${what}`, d));
  const conBtn = btn("Connect all", () => post("connect", {tvs: displays().filter(t => !ready(t)).map(t => t.id), pin: pin.value}), "main");
  const copyBtn = btn("Set up selected displays", () => chosen.size ? post("copy", {tvs: [...chosen]}) : toast("Choose at least one display.", true), "main");
  const showTrail = () => { trail.textContent = rec.steps.length ? rec.steps.map(s => s.address ? "address" : s.key).join(", ") : "Nothing recorded yet."; };
  const press = async s => {
    if (rec.busy) return; rec.busy = true;
    const now = Date.now(), step = {...s, gap: (now - rec.last) / 1000};
    if (await act([teacher.value], s.address ? "type_home" : "key", s, null)) { rec.steps.push(step); rec.last = now; showTrail(); }
    rec.busy = false;
  };
  const k = (key, label, inner) => h("button", {type: "button", class: "btn", "aria-label": label, onclick: () => press({key})}, inner || label);
  const begin = async () => {
    if (!teacher.value) return toast("Connect a display first.", true);
    startBtn.disabled = true; startBtn.textContent = "Opening the browser";
    const good = await act([teacher.value], "browser_start", {}, null);
    startBtn.disabled = false; startBtn.textContent = "Start recording";
    if (!good) return;
    Object.assign(rec, {on: true, steps: [], last: Date.now()}); showTrail(); drawPad(); draw();
  };
  const finish = async e => {
    if (!rec.steps.some(s => s.address)) return toast("Press Type the address while the address field is open.", true);
    const b = e.currentTarget; b.disabled = true; b.textContent = "Checking, up to a minute";
    const good = await act([teacher.value], "check_home", {}, null);
    if (good && await post("taught", {tv: teacher.value, steps: rec.steps})) { rec.on = false; toast("Recorded. The home page works on this display."); displays().filter(t => ready(t) && t.id !== teacher.value).forEach(t => chosen.add(t.id)); drawPad(); setTimeout(draw, 500); }
    else { b.disabled = false; b.textContent = "Finish and check"; }
  };
  const startBtn = btn("Start recording", begin, "main");
  const drawPad = () => pad.replaceChildren(...(rec.on ? [
    h("p", {}, "Watch the display and wait for its browser. Then move to Settings, Home Page, Custom, and open the address field. Press Type the address, and confirm."),
    h("div", {class: "keys"}, k("back", "Back", icon("back")), k("up", "Up", icon("up")), k("home", "Home", icon("home")), k("left", "Left", icon("left")), k("ok", "OK"), k("right", "Right", icon("right")), h("span"), k("down", "Down", icon("down")), k("menu", "Menu", icon("menu"))),
    h("div", {class: "row"}, btn("Type the address", () => press({address: true}), "main"), btn("Finish and check", finish), btn("Start over", begin, "quiet"), btn("Cancel", () => { rec.on = false; drawPad(); draw(); }, "quiet")), trail] : [h("div", {class: "row"}, teacher, startBtn)]));
  body.append(
    h("section", {class: "stack"}, h("h3", {}, "1. Connect the displays"), h("p", {class: "small soft"}, "Each display may ask you to choose Allow. The PIN is only needed where Secured Protocol is on, and is tried once per display."), rows, h("div", {class: "row", style: "align-items:end"}, h("label", {}, "Display PIN", pin), conBtn)),
    h("section", {class: "stack"}, h("h3", {}, "2. Show ScreenInfo the way on one display"), h("p", {class: "small soft"}, "Stand where you can see this display. ScreenInfo types the address for you and remembers every press."), pad),
    h("section", {class: "stack"}, h("h3", {}, "3. Repeat it on the others"), copyHead, copyRows, h("div", {}, copyBtn)));
  listeners.add(draw); drawPad(); draw();
  dialog("Set up Samsung displays", body, {wide: true, onclose: () => listeners.delete(draw)});
}
const displaySteps = t => h("ol", {style: "margin:0;padding-left:20px;display:grid;gap:7px"},
  h("li", {}, "On the display's remote, open Menu, Features, Web Browser. On older models it is under Source."),
  h("li", {}, "Move down to Settings and set Home Page to Custom."),
  h("li", {}, "Enter this address, the same on every display: ", h("b", {style: "overflow-wrap:anywhere;user-select:all"}, t.home_url)),
  h("li", {}, "Come back here and press Take over screen."));
const displayHelp = t => dialog("Set up this display once", h("div", {class: "stack"}, h("p", {}, "ScreenInfo can switch the display to its web browser, but only the display can store which page opens there. ScreenInfo can enter it for you, on one display or many."),
  h("div", {}, btn("Set it up from here", () => { document.querySelectorAll("dialog").forEach(d => d.close()); displaySetup(t.id); }, "main")), h("h3", {}, "Or on the display itself"), displaySteps(t),
  h("p", {class: "small soft"}, "The address contains this PC's IP, so give the PC a fixed address. If the page still does not load, run allow-firewall.bat and allow TCP 8770 in your antivirus firewall.")));

/* ---------- casting ---------- */
function mediaTile(m, onclick, foot, picked) {
  const inner = m.status === "ready" ? h("img", {src: `/m/${m.id}/thumb.jpg`, alt: "", loading: "lazy"}) : h("span", {class: "say"}, m.status === "error" ? "Could not be read" : "Converting for TVs");
  return h("div", {class: "file" + (picked ? " sel" : "")}, h("button", {class: "pic", type: "button", "aria-label": m.name, "data-k": "m" + m.id, onclick, title: m.error || m.name, disabled: m.status === "converting"}, inner, m.kind === "video" && m.status === "ready" && h("span", {class: "len"}, mmss(m.duration))), foot || h("div", {class: "cut small", style: "margin-top:5px"}, m.name));
}
function castDialog(ids) {
  const url = h("input", {placeholder: "example.com or a link to a video file", "aria-label": "Web address"}), grid = h("div", {class: "files", style: "max-height:46vh;overflow:auto;padding:8px"});
  const draw = () => region(grid, "castgrid", S.media, () => S.media.length ? S.media.map(m => mediaTile(m, async () => { if (m.status !== "ready") return toast(m.error, true); toast(`Sending ${m.name}`); if (await act(ids, "cast", {media: m.id}, "Sent")) d.close(); })) : h("p", {class: "soft"}, "Nothing in the library yet. Add a picture or video to start."));
  last.castgrid = null; listeners.add(draw);
  const d = dialog(ids.length === 1 ? `Cast to ${tvOf(ids[0]).name}` : `Cast to ${plural(ids.length, "TV")}`, h("div", {class: "stack"}, h("div", {}, uploadButton("Add files", "main")), grid,
    h("label", {}, "Or a web address", h("div", {class: "row", style: "flex-wrap:nowrap"}, url, btn("Show", async () => { if (await act(ids, "cast_url", {url: url.value}, "Sent")) d.close(); })))), {wide: true, onclose: () => listeners.delete(draw)});
  draw();
}
function signageDialog(ids) {
  if (!S.playlists.length) return toast("Make a playlist first, under Playlists.", true);
  const pl = h("select", {}, S.playlists.map(p => h("option", {value: p.id}, p.name)));
  const d = dialog(`Signage on ${plural(ids.length, "TV")}`, h("label", {}, "Playlist", pl), {buttons: [btn("Stop signage", async () => { await act(ids, "signage_stop", {}, "Signage stopped"); d.close(); }, "bad"), btn("Start signage", async () => { if (await act(ids, "signage", {playlist: pl.value}, "Signage started")) d.close(); }, "main")]});
}

/* ---------- library ---------- */
function uploadButton(label, cls) {
  const i = h("input", {type: "file", multiple: true, accept: "image/*,video/*,.mkv,.heic,.ts", hidden: true, onchange: () => { upload([...i.files]); i.value = ""; }});
  return h("span", {}, i, btn(label, () => i.click(), cls));
}
async function upload(files) {
  for (const f of files) {
    const t = h("div", {}, `Uploading ${f.name}`); $("toasts").append(t);
    await new Promise(res => {
      const x = new XMLHttpRequest(), fd = new FormData(); fd.append("file", f);
      x.upload.onprogress = e => { t.textContent = `Uploading ${f.name} ${Math.round(100 * e.loaded / e.total)}%`; };
      x.onload = () => { if (x.status !== 200) { let m = "Upload failed."; try { m = JSON.parse(x.responseText).error; } catch {} toast(m, true); } res(); };
      x.onerror = () => { toast(`${f.name} did not upload.`, true); res(); };
      x.open("POST", "/api/media"); x.send(fd);
    });
    t.remove();
  }
}
addEventListener("dragover", e => { if (e.dataTransfer?.types.includes("Files")) { e.preventDefault(); $("main").classList.add("drop"); } });
addEventListener("dragleave", e => { if (!e.relatedTarget) $("main").classList.remove("drop"); });
addEventListener("drop", e => { $("main").classList.remove("drop"); if (e.dataTransfer?.files.length) { e.preventDefault(); upload([...e.dataTransfer.files]); } });

function drawLibrary() {
  const head = h("header", {}, h("h1", {}, "Library"), btn("New message", () => messageDialog()), uploadButton("Add files", "main"));
  if (!S.media.length) return [head, h("div", {class: "empty"}, h("h2", {}, "Add something to show"), h("p", {}, "Drop pictures and videos anywhere on this page. They are converted so that every brand of TV can play them. You can also write a message and put it on screen."))];
  return [head, h("div", {class: "files"}, S.media.map(m => mediaTile(m, () => m.status === "ready" ? pickTvs(`Show ${m.name}`, "Cast", ids => act(ids, "cast", {media: m.id}, "Sent")) : toast(m.error, true),
    h("div", {class: "row"}, h("span", {class: "grow cut small", title: m.name}, m.name), ico("edit", `Edit ${m.name}`, () => m.message ? messageDialog(m) : renameDialog(m)),
      ico("trash", `Delete ${m.name}`, async () => { const used = S.playlists.filter(p => p.items.some(i => i.media === m.id)).length; if (await confirmBox(`Delete ${m.name}?`, used ? `It is also removed from ${plural(used, "playlist")}.` : "This cannot be undone.", "Delete")) attempt(() => api("DELETE", `/api/media/${m.id}`))(); })))))];
}
function renameDialog(m) {
  const i = h("input", {value: m.name, maxlength: 120});
  const d = dialog("Rename", h("label", {}, "Name", i), {buttons: [btn("Save", attempt(async () => { await api("PATCH", `/api/media/${m.id}`, {name: i.value}); d.close(); }), "main")]});
}
function messageDialog(m) {
  const o = m?.message || {title: "", text: "", bg: "#0f3d5c", fg: "#ffffff"};
  const title = h("input", {value: o.title, maxlength: 200}), text = h("textarea", {maxlength: 1500}), bg = h("input", {type: "color", value: o.bg}), fg = h("input", {type: "color", value: o.fg});
  text.value = o.text;
  const d = dialog(m ? "Edit message" : "New message", h("div", {class: "stack"}, h("label", {}, "Headline", title), h("label", {}, "Text", text), h("div", {class: "row"}, h("label", {}, "Background", bg), h("label", {}, "Text colour", fg))),
    {buttons: [btn("Save message", attempt(async () => { await api("POST", "/api/messages", {id: m?.id, title: title.value, text: text.value, bg: bg.value, fg: fg.value}); d.close(); toast("Message saved to the library"); }), "main")]});
}
function pickTvs(title, yes, fn) {
  if (!S.tvs.length) return toast("Add a TV first.", true);
  const boxes = S.tvs.map(t => h("label", {class: "check"}, h("input", {type: "checkbox", value: t.id, checked: S.tvs.length === 1}), t.name, t.group && h("span", {class: "soft small"}, t.group)));
  const d = dialog(title, h("div", {class: "pickset"}, boxes), {buttons: [btn(yes, async () => { const ids = boxes.map(b => b.firstChild).filter(c => c.checked).map(c => c.value); if (!ids.length) return toast("Choose at least one TV.", true); if (await fn(ids)) d.close(); }, "main")]});
}

/* ---------- playlists ---------- */
function thumbOf(i) { const m = mediaOf(i.media); return h("div", {class: "th"}, i.type === "web" ? "Web" : m?.status === "ready" ? h("img", {src: `/m/${m.id}/thumb.jpg`, alt: ""}) : "…"); }
function drawPlaylists() {
  const head = h("header", {}, h("h1", {}, "Playlists"), btn("New playlist", newPlaylist, "main"));
  if (!S.playlists.length) return [head, h("div", {class: "empty"}, h("h2", {}, "Run your own information screens"), h("p", {}, "A playlist loops pictures, videos, messages and web pages on as many TVs as you like."))];
  return [head, h("div", {class: "list"}, S.playlists.map(p => { const on = S.tvs.filter(t => t.signage?.playlist === p.id).length;
    return h("div", {class: "it"}, p.items[0] ? thumbOf(p.items[0]) : h("div", {class: "th"}), h("div", {class: "grow"}, h("h3", {class: "cut"}, p.name), h("div", {class: "small soft"}, plural(p.items.length, "item") + (on ? `, on ${plural(on, "TV")}` : ""))),
      btn("Show on TVs", () => pickTvs(`Show ${p.name}`, "Start signage", ids => act(ids, "signage", {playlist: p.id}, "Signage started"))), ico("edit", `Edit ${p.name}`, () => { editing = {...structuredClone(p), key: p.id + Date.now()}; render(); }),
      ico("trash", `Delete ${p.name}`, async () => { if (await confirmBox(`Delete ${p.name}?`, on ? `It stops on ${plural(on, "TV")}, and schedules that use it are deleted.` : "Schedules that use it are deleted too.", "Delete")) attempt(() => api("DELETE", `/api/playlists/${p.id}`))(); })); }))];
}
function newPlaylist() { editing = {id: null, name: "", items: [], ticker: "", clock: false, shuffle: false, key: "new" + Date.now()}; view = "playlists"; render(); }
function drawEditor() {
  const p = editing, list = h("div", {}), touch = () => { p.dirty = true; };
  const draw = focus => {
    list.replaceChildren(p.items.length ? h("div", {class: "list"}, p.items.map((i, n) => { const m = mediaOf(i.media), vid = m?.kind === "video", nm = i.type === "web" ? i.url : m?.name || "Missing file";
      const move = d => { p.items.splice(n + d, 0, p.items.splice(n, 1)[0]); touch(); draw([n + d, d]); };
      return h("div", {class: "it"}, thumbOf(i), h("div", {class: "grow cut"}, nm), vid ? h("span", {class: "small soft"}, mmss(m.duration)) : h("label", {class: "dur small"}, "Seconds", h("input", {type: "number", min: 3, max: 86400, value: i.duration, "aria-label": `Seconds to show ${nm}`, oninput: e => { i.duration = +e.target.value; touch(); }})),
        h("div", {class: "row", style: "gap:0;flex-wrap:nowrap"}, ico("up", "Move up", () => move(-1), {disabled: !n, "data-k": `${n}u`}), ico("down", "Move down", () => move(1), {disabled: n === p.items.length - 1, "data-k": `${n}d`}), ico("x", "Remove", () => { p.items.splice(n, 1); touch(); draw(); }))); }))
      : h("p", {class: "soft"}, "Empty. Add pictures, videos or messages from your library, or a web page."));
    if (focus) (list.querySelector(`[data-k="${focus[0]}${focus[1] < 0 ? "u" : "d"}"]:not(:disabled)`) || list.querySelector(`[data-k^="${focus[0]}"]:not(:disabled)`))?.focus();
  };
  draw();
  const name = h("input", {value: p.name, maxlength: 80, placeholder: "Lobby loop", oninput: e => { p.name = e.target.value; touch(); }});
  const save = attempt(async () => { if (!p.items.length) throw new Error("Add at least one item first."); await api(p.id ? "PUT" : "POST", p.id ? `/api/playlists/${p.id}` : "/api/playlists", p); editing = null; toast("Playlist saved"); last.main = null; setTimeout(render, 350); });
  const tick = (k, l) => h("label", {class: "check"}, h("input", {type: "checkbox", checked: p[k], onchange: e => { p[k] = e.target.checked; touch(); }}), l);
  return [h("header", {}, h("h1", {}, p.id ? "Edit playlist" : "New playlist"), btn("Cancel", () => go("playlists"), "quiet"), btn("Save playlist", save, "main")),
    h("div", {class: "two"}, h("div", {class: "stack"}, h("label", {}, "Name", name), list, h("div", {class: "row"}, btn("Add from library", () => pickMedia(ids => { ids.forEach(id => p.items.push({type: "media", media: id, duration: 10})); touch(); draw(); })), btn("Add web page", () => webItem(u => { p.items.push({type: "web", url: u, duration: 30}); touch(); draw(); })))),
      h("div", {class: "stack"}, h("label", {}, "Ticker along the bottom", h("textarea", {oninput: e => { p.ticker = e.target.value; touch(); }}, p.ticker)), tick("clock", "Show the time"), tick("shuffle", "Play in random order"), h("p", {class: "small soft"}, "The ticker, time, and random order appear when the playlist runs in the TV's web browser.")))];
}
function webItem(fn) {
  const i = h("input", {placeholder: "https://"});
  const d = dialog("Add web page", h("div", {class: "stack"}, h("label", {}, "Web address", i), h("p", {class: "small soft"}, "Some sites refuse to be shown inside another page. Dashboards with an embed or share link usually work.")), {buttons: [btn("Add", () => { const v = i.value.trim(); if (!v) return; fn(v.includes("://") ? v : "https://" + v); d.close(); }, "main")]});
}
function pickMedia(fn) {
  const picked = [], grid = h("div", {class: "files", style: "max-height:55vh;overflow:auto;padding:8px"});
  const draw = () => grid.replaceChildren(...S.media.map(m => mediaTile(m, () => { const n = picked.indexOf(m.id); n < 0 ? picked.push(m.id) : picked.splice(n, 1); draw(); add.disabled = !picked.length; add.textContent = picked.length ? `Add ${plural(picked.length, "item")}` : "Add"; }, null, picked.includes(m.id))));
  listeners.add(draw);
  const add = btn("Add", () => { fn(picked); d.close(); }, "main"); add.disabled = true;
  const d = dialog("Add from library", h("div", {class: "stack"}, h("div", {}, uploadButton("Upload files")), grid), {wide: true, buttons: [add], onclose: () => listeners.delete(draw)});
  draw();
}

/* ---------- schedule ---------- */
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const ACTIONS = {play: "Turn on and play a playlist", stop: "Stop signage", on: "Turn on", off: "Turn off"};
const daysText = d => d.length === 7 ? "Every day" : d.join() === "0,1,2,3,4" ? "Weekdays" : d.join() === "5,6" ? "Weekends" : d.map(x => DAYS[x]).join(", ");
const targetText = t => t.includes("all") ? "all TVs" : t.map(x => x.startsWith("group:") ? x.slice(6) : tvOf(x)?.name).filter(Boolean).join(", ") || "no TVs";
function drawSchedule() {
  const head = h("header", {}, h("h1", {}, "Schedule"), btn("New schedule", () => scheduleDialog(), "main"));
  if (!S.schedules.length) return [head, h("div", {class: "empty"}, h("h2", {}, "Let the TVs run themselves"), h("p", {}, "Turn screens on in the morning, change playlists at lunch, and turn everything off at night. Schedules use this PC's clock and need ScreenInfo to be running."))];
  return [head, h("div", {class: "list"}, S.schedules.map(s => h("div", {class: "it"}, h("b", {style: "font-size:22px;min-width:66px"}, s.time), h("div", {class: "grow"}, h("h3", {}, s.action === "play" ? `Play ${S.playlists.find(p => p.id === s.playlist)?.name}` : ACTIONS[s.action], ` on ${targetText(s.targets)}`), h("div", {class: "small soft"}, daysText(s.days))),
    h("label", {class: "check"}, h("input", {type: "checkbox", checked: s.enabled, "aria-label": "Active", "data-k": "e" + s.id, onchange: attempt(e => api("PUT", `/api/schedules/${s.id}`, {...s, enabled: e.target.checked}))}), "Active"), ico("edit", "Edit schedule", () => scheduleDialog(s)), ico("trash", "Delete schedule", async () => { if (await confirmBox("Delete this schedule?", "The TVs keep doing what they are doing now.", "Delete")) attempt(() => api("DELETE", `/api/schedules/${s.id}`))(); }))))];
}
function scheduleDialog(s) {
  if (!S.tvs.length) return toast("Add a TV first.", true);
  const o = s || {time: "08:00", days: [0, 1, 2, 3, 4], action: S.playlists.length ? "play" : "on", targets: ["all"], playlist: S.playlists[0]?.id, enabled: true};
  const time = h("input", {type: "time", value: o.time}), pl = h("select", {}, S.playlists.map(p => h("option", {value: p.id, selected: p.id === o.playlist}, p.name))), plBox = h("label", {}, "Playlist", pl);
  const action = h("select", {onchange: () => { plBox.hidden = action.value !== "play"; }}, Object.entries(ACTIONS).filter(([k]) => k !== "play" || S.playlists.length).map(([k, l]) => h("option", {value: k, selected: k === o.action}, l)));
  plBox.hidden = action.value !== "play";
  const days = DAYS.map((d, i) => h("label", {}, h("input", {type: "checkbox", checked: o.days.includes(i)}), h("span", {}, d)));
  const groups = [...new Set(S.tvs.map(t => t.group).filter(Boolean))];
  const targets = [["all", "All TVs"], ...groups.map(g => ["group:" + g, `Everything in ${g}`]), ...S.tvs.map(t => [t.id, t.name])].map(([v, l]) => h("label", {class: "check"}, h("input", {type: "checkbox", value: v, checked: o.targets.includes(v)}), l));
  const d = dialog(s ? "Edit schedule" : "New schedule", h("div", {class: "stack"}, h("label", {}, "Time", time), h("div", {class: "days", role: "group", "aria-label": "Days"}, days), h("label", {}, "What happens", action), plBox, h("div", {}, h("h3", {style: "margin-bottom:5px"}, "Which TVs"), h("div", {class: "pickset"}, targets))),
    {buttons: [btn("Save schedule", attempt(async () => { await api(s ? "PUT" : "POST", s ? `/api/schedules/${s.id}` : "/api/schedules", {name: ACTIONS[action.value], time: time.value, days: days.map((x, i) => x.firstChild.checked ? i : -1).filter(i => i >= 0), action: action.value, playlist: pl.value, enabled: o.enabled, targets: targets.map(x => x.firstChild).filter(c => c.checked).map(c => c.value)}); d.close(); }), "main")]});
}

/* ---------- settings ---------- */
function settings() {
  const cur = h("input", {type: "password", autocomplete: "current-password"}), nw = h("input", {type: "password", autocomplete: "new-password", minlength: 8});
  dialog("Settings", h("div", {class: "stack"}, h("div", {}, h("h3", {}, "Open ScreenInfo on your phone"), h("p", {class: "small soft", style: "margin:3px 0 6px"}, "On the same network, go to:"), S.addresses.map(a => h("div", {style: "user-select:all;font-weight:560"}, a))),
    h("h3", {style: "border-top:1px solid var(--line);padding-top:16px"}, "Change password"), h("label", {}, "Current password", cur), h("label", {}, "New password, at least 8 characters", nw),
    h("div", {class: "row"}, btn("Change password", attempt(async () => { await api("POST", "/api/password", {current: cur.value, password: nw.value}); cur.value = nw.value = ""; toast("Password changed. Other devices are signed out."); })), btn("Sign out", async () => { await attempt(() => api("POST", "/api/logout", {}))(); location.href = "/login"; }, "quiet")), h("p", {class: "small soft"}, `Version ${S.version}`)));
}
connect();
