"use strict";
// The shell around the servers: the band (Pi Pilot menu with the server list, server tabs, account), App Settings and the add-server flow.
// Each server tab is the full app for that server (/app?s=<id>) in a frame.
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ico = id => `<svg class="ico"><use href="#i-${id}"/></svg>`;
const sleep = ms => new Promise(r => setTimeout(r, ms));

let ME = {}, SERVERS = [], SETTINGS = {}, SEC = {}, CG = [], USERS = [], TABS = [], ACTIVE = "welcome";
const FRAMES = {};

// ===================== API =====================
// Not Pi Pilot's answer: a tunnel or proxy in between (e.g. Cloudflare while its container restarts) sent its own page
const gateErr = s => `Lost the connection to Pi Pilot for a moment: something in between answered instead (${s}). If you just updated or restarted the tunnel container, wait a few seconds and reload.`;
async function api(path, body, retried) {
  const opt = { method: body === undefined ? "GET" : "POST", credentials: "same-origin", headers: { "X-PiPilot": "1" } };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  let r;
  try { r = await fetch(path, opt); } catch { throw new Error("Can't reach Pi Pilot. Check the network."); }
  let d = {};
  const t = await r.text();
  try { d = t ? JSON.parse(t) : {}; } catch { d = { error: gateErr(r.status) }; }
  if (r.status === 401) {
    if (d.need_code && !retried) { if (await askCode()) return api(path, body, true); throw new Error("Cancelled: no code entered"); }
    location.href = "/login"; throw new Error("Signed out");
  }
  if (!r.ok) { const e = new Error(d.error || `Request failed (${r.status})`); e.status = r.status; throw e; }
  return d;
}
let toastT;
// Copy that also works on plain http:// and inside tabs, where browsers hide navigator.clipboard.
// Must be called from a click or key press. Resolves true when the text reached the clipboard.
async function copyText(t) {
  if (!t) return false;
  try { if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(t); return true; } } catch { /* fall back */ }
  const a = document.createElement("textarea"), back = document.activeElement;
  a.value = t; a.setAttribute("readonly", ""); a.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
  document.body.appendChild(a); a.select();
  let ok = false; try { ok = document.execCommand("copy"); } catch { ok = false; }
  a.remove(); back?.focus?.();
  return ok;
}
function toast(t, kind) { const n = $("#toast"); n.textContent = t; n.dataset.kind = kind || ""; n.classList.add("on"); clearTimeout(toastT); toastT = setTimeout(() => n.classList.remove("on"), kind === "bad" ? 5000 : 2600); }

function otpBoxes(box, onFull) {
  box.innerHTML = `${'<input inputmode="numeric" autocomplete="one-time-code">'}${'<input inputmode="numeric" autocomplete="off">'.repeat(2)}<i></i>${'<input inputmode="numeric" autocomplete="off">'.repeat(3)}`;
  const ins = $$("input", box);
  ins.forEach((inp, i) => {
    inp.addEventListener("input", () => { const d = inp.value.replace(/\D/g, ""); if (d.length > 1) { const at = d.length >= ins.length ? 0 : i; [...d.slice(0, ins.length - at)].forEach((c, j) => (ins[at + j].value = c)); (ins[Math.min(at + d.length, ins.length - 1)]).focus(); } else { inp.value = d; if (d && ins[i + 1]) ins[i + 1].focus(); } if (onFull && ins.every(x => x.value)) onFull(); });
    inp.addEventListener("keydown", e => { if (e.key === "Backspace" && !inp.value && ins[i - 1]) ins[i - 1].focus(); if (e.key === "Enter" && onFull) { e.preventDefault(); onFull(); } });
    inp.addEventListener("paste", e => { e.preventDefault(); const d = (e.clipboardData.getData("text") || "").replace(/\D/g, "").slice(0, 6); ins.forEach((x, j) => (x.value = d[j] || "")); ins[Math.min(d.length, ins.length - 1)].focus(); if (onFull && d.length === 6) onFull(); });
  });
  return () => ins.map(i => i.value).join("");
}
// A fresh code before a risky change: its own small dialog, above any other.
function askCode() {
  let el = $("#codeScrim");
  if (!el) {
    el = document.createElement("div"); el.className = "scrim codescrim"; el.id = "codeScrim";
    el.innerHTML = `<div class="dialog codeask" role="dialog" aria-modal="true" aria-labelledby="caTitle"><h3 id="caTitle">Enter Your Code</h3>
      <p>This change needs a fresh code from your authenticator app.</p><div class="otp"></div><p class="err" hidden></p>
      <div class="btns"><span class="grow"></span><button class="btn" data-cc>Cancel</button><button class="btn primary" data-cok>Continue</button></div></div>`;
    document.body.appendChild(el);
    el._val = otpBoxes($(".otp", el), () => $("[data-cok]", el).click());
  }
  return new Promise(res => {
    const ins = $$(".otp input", el), err = $(".err", el), ok = $("[data-cok]", el);
    ins.forEach(i => (i.value = "")); err.hidden = true; ok.disabled = false; ok.textContent = "Continue";
    el.classList.add("on"); setTimeout(() => ins[0].focus(), 30);
    const done = v => { el.classList.remove("on"); ok.onclick = null; res(v); };
    $("[data-cc]", el).onclick = () => done(false);
    ok.onclick = async () => {
      const code = el._val();
      if (code.length !== 6) { err.textContent = "Enter all 6 digits."; err.hidden = false; return; }
      ok.disabled = true; ok.textContent = "Checking…";
      try { await api("/api/auth/stepup", { code }, true); done(true); }
      catch (e) { err.textContent = e.message; err.hidden = false; ok.disabled = false; ok.textContent = "Continue"; ins.forEach(i => (i.value = "")); ins[0].focus(); }
    };
  });
}

// ===================== general dialog =====================
let gResolve = null, gRun = null;
function gdlg({ title, html = "", ok = "OK", cls = "btn primary", cancel = "Cancel", wide = false, run = null }) {
  if (gResolve) gResolve(false);
  $("#gTitle").textContent = title; $("#gTitle").hidden = !title; $("#gBody").innerHTML = html; $("#gErr").hidden = true;
  $("#gOk").textContent = ok; $("#gOk").className = cls; $("#gOk").hidden = !ok; $("#gOk").disabled = false;
  $("#gCancel").textContent = cancel || "Close"; $("#gDialog").classList.toggle("wide", wide);
  $("#gScrim").classList.add("on"); gRun = run;
  const ack = $("#gBody [data-ack]"); if (ack) { $("#gOk").disabled = true; ack.onchange = () => { $("#gOk").disabled = !ack.checked; }; }
  setTimeout(() => ($("#gBody input:not([type=checkbox]):not([type=radio])") || $("#gCancel")).focus(), 30);
  return new Promise(res => { gResolve = res; });
}
// ===================== About =====================
async function openAbout() {
  let a; try { a = await api("/api/about"); } catch (e) { return toast(e.message, "bad"); }
  const mark = $("#appBtn .pmark").outerHTML;
  gdlg({ title: "", ok: "", cancel: "Close", html: `<div class="about">
    <div class="about-head">${mark}<div><b>Pi <em>Pilot</em></b><span>Manage Linux servers from the browser, agentless over SSH</span></div></div>
    <dl class="about-facts">
      <div><dt>Version</dt><dd>${esc(a.version)}</dd></div>
      <div><dt>Build</dt><dd>${a.build ? esc(a.build.slice(0, 7)) : "Local copy"}</dd></div>
      <div><dt>Licence</dt><dd>${esc(a.license)} · free to use, change and share, with no warranty</dd></div>
      <div><dt>Author</dt><dd>Saugata Datta + Opus 5.5</dd></div>
      <div><dt>Website</dt><dd><a href="https://technochat.in/pi-pilot/" target="_blank" rel="noopener">Home</a> · <a href="https://technochat.in/tutorials/" target="_blank" rel="noopener">Tutorials</a></dd></div>
      <div><dt>GitHub</dt><dd><a href="${esc(a.repo)}" target="_blank" rel="noopener">${esc(a.repo.replace("https://", ""))}</a></dd></div>
      <div><dt>Python</dt><dd>${esc(a.python)}</dd></div>
    </dl>
    <h4>Built With</h4>
    <ul class="about-libs">${a.libraries.map(([n, w, l]) => `<li><b>${esc(n)}</b><span>${esc(w)}</span><em>${esc(l)}</em></li>`).join("")}</ul>
  </div>` });
}
$("#appMenu [data-about]").addEventListener("click", openAbout);
$("#aboutMore").addEventListener("click", openAbout);

function gClose(v) { $("#gDialog").classList.remove("mailwide"); $("#gScrim").classList.remove("on"); const r = gResolve; gResolve = null; gRun = null; if (r) r(v); }
$("#gCancel").onclick = () => gClose(false);
$("#gOk").onclick = async () => {
  if (!gRun) return gClose(true);
  const b = $("#gOk"), label = b.textContent; b.disabled = true; b.textContent = "Working…"; $("#gErr").hidden = true;
  try { const v = await gRun($("#gBody")); if (v !== "keep") gClose(v === undefined ? true : v); else { b.disabled = false; b.textContent = label; } }
  catch (e) { $("#gErr").textContent = e.message; $("#gErr").hidden = false; b.disabled = false; b.textContent = label; }
};
$("#gBody").addEventListener("keydown", e => { if (e.key === "Enter" && e.target.matches("input:not([type=checkbox]):not([type=radio])") && !$("#gOk").disabled) { e.preventDefault(); $("#gOk").click(); } });

// ===================== menus =====================
function closeAll() {
  for (const [m, b] of [["#appMenu", "#appBtn"], ["#acctMenu", "#whoBtn"]]) { $(m).classList.remove("on"); $(b).classList.remove("on"); }
  $("#rowMenu").classList.remove("on"); $("#pickMenu").classList.remove("on");
  if (pickFrom) pickFrom.classList.remove("open"); pickFrom = null;
}
function toggle(menuSel, btnSel) { const on = !$(menuSel).classList.contains("on"); closeAll(); $(menuSel).classList.toggle("on", on); $(btnSel).classList.toggle("on", on); return on; }
function place(menu, btn, alignRight = true) {
  const r = btn.getBoundingClientRect(), w = menu.offsetWidth, h = menu.offsetHeight;
  menu.style.left = Math.max(8, Math.min(alignRight ? r.right - w : r.left, innerWidth - w - 8)) + "px";
  menu.style.top = (r.bottom + 4 + h > innerHeight ? Math.max(8, r.top - h - 4) : r.bottom + 4) + "px";
}
let rowPick = null;
function rowMenu(btn, items, onPick) {
  closeAll();
  const m = $("#rowMenu");
  m.innerHTML = items.map(it => it === "-" ? "<hr>" : `<button data-k="${it[0]}" class="${it[3] || ""}" ${it[4] ? "disabled" : ""}><span>${ico(it[2])}${esc(it[1])}</span></button>`).join("");
  rowPick = onPick; m.classList.add("on"); place(m, btn);
}
$("#rowMenu").addEventListener("click", e => { const b = e.target.closest("button[data-k]"); if (!b || b.disabled) return; $("#rowMenu").classList.remove("on"); if (rowPick) rowPick(b.dataset.k); });
let pickCb = null;
let pickFrom = null;     // the drop-down button whose list is open, so clicking it again closes it
function pick(btn, options, current, onPick) {
  const again = pickFrom === btn && $("#pickMenu").classList.contains("on");
  closeAll();
  if (again) return;
  pickFrom = btn; btn.classList.add("open");
  const m = $("#pickMenu");
  m.innerHTML = options.map(([v, l]) => `<button data-v="${esc(v)}" class="${String(v) === String(current) ? "chosen" : ""}"><span>${esc(l)}</span></button>`).join("");
  pickCb = onPick; m.style.minWidth = btn.offsetWidth + "px"; m.classList.add("on"); place(m, btn);
}
$("#pickMenu").addEventListener("click", e => { const b = e.target.closest("button[data-v]"); if (!b) return; const cb = pickCb; closeAll(); if (cb) cb(b.dataset.v); });

$("#appBtn").addEventListener("click", e => { e.stopPropagation(); openLauncher(); });
$("#whoBtn").addEventListener("click", e => { e.stopPropagation(); toggle("#acctMenu", "#whoBtn"); });
// the Pi Pilot menu holds the server list, Add Server, App Settings and the theme
function openLauncher() { $("#lSearch").value = ""; renderLauncher(); if (toggle("#appMenu", "#appBtn") && matchMedia("(hover: hover)").matches) setTimeout(() => $("#lSearch").focus(), 30); }
document.addEventListener("click", e => {
  if (e.target.closest("[data-add]")) { e.preventDefault(); closeAll(); openAdd(); return; }
  const g = e.target.closest("[data-goto]"); if (g) { closeAll(); openTab(g.dataset.goto); return; }
  const gs = e.target.closest("[data-goto-sec]"); if (gs) { closeAll(); openTab("settings"); goSec(gs.dataset.gotoSec); return; }
  if (e.target.closest("[data-launch]")) { e.stopPropagation(); openLauncher(); return; }
  if (e.target.closest("[data-theme-toggle]")) { setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"); closeAll(); return; }
  if (e.target.closest("[data-chpw]")) { closeAll(); changePassword(); return; }
  if (e.target.closest("[data-move2fa]")) { closeAll(); move2fa(); return; }
  const o = e.target.closest("[data-open]"); if (o) { closeAll(); openTab(o.dataset.open); return; }
  if (!e.target.closest(".appmenu, .acctmenu, #rowMenu, #pickMenu, [data-set], [data-sec-set]")) closeAll();
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape") { closeAll(); if ($("#addScrim").classList.contains("on") && !ADD.busy) closeAdd(); }
  if ((e.ctrlKey || e.metaKey) && (e.key === "k" || e.key === "K")) { e.preventDefault(); openLauncher(); }
});
// a click inside a server tab never reaches this page: close open menus when focus moves into it
addEventListener("blur", () => setTimeout(() => { if (document.activeElement?.tagName === "IFRAME") closeAll(); }, 0));
$$("#appMenu button, #acctMenu button").forEach(b => b.addEventListener("click", () => setTimeout(closeAll, 0)));

// tooltips
const tip = $("#tip");
// On touch screens a tap fakes a hover that never ends, so tips would stay up: ignore hovers that come
// from a touch, and hide any tip on the next touch or scroll.
let tipTouchAt = 0;
const tipHide = () => tip.classList.remove("on");
addEventListener("touchstart", () => { tipTouchAt = Date.now(); tipHide(); }, { passive: true, capture: true });
addEventListener("scroll", tipHide, { passive: true, capture: true });
document.addEventListener("mouseover", e => {
  if (Date.now() - tipTouchAt < 1500) return;
  const el = e.target.closest("[data-tip]"); if (!el || !el.dataset.tip) return;
  tip.textContent = el.dataset.tip; tip.classList.add("on");
  const r = el.getBoundingClientRect(), w = tip.offsetWidth;
  tip.style.left = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), innerWidth - w - 8) + "px";
  tip.style.top = r.bottom + 8 + "px";
});
document.addEventListener("mouseout", e => { if (e.target.closest("[data-tip]")) tip.classList.remove("on"); });

// ===================== theme =====================
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("pp-theme", t); } catch { /* private mode */ }
  for (const f of Object.values(FRAMES)) { try { f.contentDocument.documentElement.dataset.theme = t; } catch { /* loading */ } }
  syncTheme();
}
function syncTheme() {
  const t = document.documentElement.dataset.theme;
  $$("#themeTabs button").forEach(b => b.classList.toggle("on", b.dataset.themeSet === t));
  $("#appMenu [data-theme-toggle] em").textContent = t === "dark" ? "Light Theme" : "Dark Theme";
  $("#appMenu [data-theme-toggle] use").setAttribute("href", t === "dark" ? "#i-sun" : "#i-moon");
}
// the theme button inside a server tab saves the choice; the top bar and the other tabs follow it
addEventListener("storage", e => {
  if (e.key === "pp-theme" && (e.newValue === "dark" || e.newValue === "light") && e.newValue !== document.documentElement.dataset.theme) setTheme(e.newValue);
});
$("#themeTabs").addEventListener("click", e => { const b = e.target.closest("[data-theme-set]"); if (b) setTheme(b.dataset.themeSet); });

// ===================== servers: look =====================
const OS = { raspbian: ["Pi", "pi"], debian: ["D", "debian"], ubuntu: ["U", "ubuntu"], fedora: ["F", "fedora"], rhel: ["R", "rhel"], centos: ["C", "rhel"],
  rocky: ["R", "rhel"], almalinux: ["A", "rhel"], arch: ["A", "arch"], alpine: ["A", "alpine"] };
function tile(s, cls = "") {
  let [t, c] = s.kind === "pi" ? ["Pi", "pi"] : (OS[s.os_id] || [(s.name || "?")[0].toUpperCase(), "linux"]);
  if (!s.online) c = "off";
  return `<span class="lic ${c} ${cls}">${esc(t)}</span>`;
}
const byId = id => SERVERS.find(s => s.id === id);
function line(s) {
  if (!s.watch) return "Watching paused";
  if (!s.online) return s.down_since ? `Offline since ${clock(s.down_since)}` : (s.error ? "Can't connect" : "Connecting…");
  if (s.limited) return "Online · " + s.limited;
  const bits = [];
  if (s.cpu != null) bits.push(`CPU ${Math.round(s.cpu)}%`);
  if (s.temp) bits.push(`${Math.round(s.temp)} °C`);
  if (s.mem != null) bits.push(`Mem ${s.mem}%`);
  return "Online" + (bits.length ? " · " + bits.join(" · ") : "");
}
function clock(ts) { const d = new Date(ts * 1000); return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`; }
function ago(ts) {
  if (!ts) return "Never";
  const s = Date.now() / 1000 - ts;
  if (s < 90) return "Just now"; if (s < 3600) return `${Math.round(s / 60)} min ago`; if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  const d = Math.round(s / 86400); return d === 1 ? "Yesterday" : `${d} days ago`;
}
// one short reading for the server list: what matters at a glance
function brief(s) {
  if (!s.watch) return "Paused";
  if (!s.online) return `<span class="bad-t">${s.down_since ? "Offline since " + clock(s.down_since) : s.error ? "Can't connect" : "Connecting…"}</span>`;
  if (s.limited) return "No live readings";
  const bits = [];
  if (s.cpu != null) bits.push(`${Math.round(s.cpu)}% CPU`);
  if (s.temp) bits.push(`${Math.round(s.temp)} °C`);
  return bits.join(" · ") || "Online";
}
const addr = s => s.host ? `${s.user}@${s.host}${s.port !== 22 ? ":" + s.port : ""}` : (s.os || "Server");
const dot = s => `<i class="sdot ${!s.watch ? "" : s.online ? (s.alert_level === "bad" ? "bad" : "ok") : "bad"}"></i>`;
const bubble = s => s.alerts ? `<span class="bubble ${s.alert_level === "bad" ? "bad" : "warn"}">${s.alerts > 99 ? "99+" : s.alerts}</span>` : "";

// ===================== tabs =====================
function saveTabs() { try { localStorage.setItem("pp-tabs", JSON.stringify({ tabs: TABS, active: ACTIVE })); } catch { /* private */ } }
function renderTabs() {
  const html = TABS.map(id => {
    if (id === "settings") return `<button class="stab ${ACTIVE === id ? "on" : ""}" data-tab="settings">${ico("cog").replace('class="ico"', 'class="ico sico"')}<span class="sname"><b>${ME.role === "admin" ? "App Settings" : "My Account"}</b><small>${ME.role === "admin" ? "Servers, Users, Account" : "Password, Two-Step, Theme"}</small></span><span class="tx" aria-label="Close tab">${ico("x")}</span></button>`;
    const s = byId(id); if (!s) return "";
    const sub = s.online || !s.watch ? `${s.host || s.os || "Online"}` : "Offline";
    return `<button class="stab ${ACTIVE === id ? "on" : ""}" data-tab="${esc(id)}">${dot(s)}<span class="sname"><b>${esc(s.name)}</b><small class="${s.online || !s.watch ? "" : "err-t"}">${esc(sub)}</small></span>${bubble(s)}<span class="tx" aria-label="Close tab">${ico("x")}</span></button>`;
  }).join("");
  $("#stabs").innerHTML = html + `<button class="newtab" id="newTab" aria-label="Open a server" data-tip="Open A Server">${ico("plus")}</button>`;
}
$("#stabs").addEventListener("click", e => {
  if (e.target.closest("#newTab")) { e.stopPropagation(); openLauncher(); return; }
  const t = e.target.closest(".stab"); if (!t) return;
  if (e.target.closest(".tx")) { e.stopPropagation(); closeTab(t.dataset.tab); return; }
  openTab(t.dataset.tab);
});
// middle-click closes a tab, like a browser
$("#stabs").addEventListener("auxclick", e => { const t = e.target.closest(".stab"); if (t && e.button === 1) { e.preventDefault(); closeTab(t.dataset.tab); } });

function openTab(id) {
  if (id !== "settings" && id !== "welcome" && !byId(id)) return;
  if (id !== "welcome" && !TABS.includes(id)) TABS.push(id);
  if (id !== "settings" && id !== "welcome" && !FRAMES[id]) {
    const f = document.createElement("iframe");
    f.className = "srvframe"; f.dataset.pane = id; f.title = byId(id).name;
    f.src = `/app?s=${encodeURIComponent(id)}`;
    $("#stage").appendChild(f); FRAMES[id] = f;
  }
  ACTIVE = id;
  try { sessionStorage.setItem("pp-active", id); } catch { /* private */ }
  $$("#stage > [data-pane]").forEach(p => p.classList.toggle("on", p.dataset.pane === id));
  for (const [k, f] of Object.entries(FRAMES)) { try { f.contentWindow.ppShown?.(k === id); } catch { /* still loading: it checks for itself */ } }
  if (id === "settings") loadSettings();
  renderTabs(); saveTabs(); closeAll();
  document.title = id === "settings" ? (ME.role === "admin" ? "App Settings" : "My Account") + " · Pi Pilot" : id === "welcome" ? "Pi Pilot" : `${byId(id).name} · Pi Pilot`;
}
function closeTab(id) {
  const i = TABS.indexOf(id); if (i < 0) return;
  TABS.splice(i, 1);
  if (FRAMES[id]) { FRAMES[id].remove(); delete FRAMES[id]; }   // closing the frame ends its live stream; the server drops to the light watch
  if (ACTIVE === id) openTab(TABS[Math.min(i, TABS.length - 1)] || "welcome"); else { renderTabs(); saveTabs(); }
  welcome();
}
function welcome() {
  const n = SERVERS.length;
  $("#wTitle").textContent = n ? "Open A Server" : (ME.role === "admin" ? "Add Your First Server" : "No Servers Yet");
  $("#wText").textContent = n ? `${n} server${n > 1 ? "s" : ""} watched. Pick one to open it in a tab.` : (ME.role === "admin" ? "Pi Pilot signs in over SSH. Nothing is installed on the server." : "Ask an admin to add one.");
  $("#wOpen").hidden = !n;
}

// ===================== server list (in the Pi Pilot menu) =====================
function renderLauncher() {
  const q = $("#lSearch").value.trim().toLowerCase();
  const list = SERVERS.filter(s => !q || (s.name + " " + (s.host || "") + " " + (s.os || "")).toLowerCase().includes(q));
  $("#lgrid").innerHTML = list.map(s => `<button class="amsrv ${s.online ? "" : "off"} ${s.watch ? "" : "paused"} ${ACTIVE === s.id ? "cur" : ""}" data-open="${esc(s.id)}">${dot(s)}<span class="lbody"><b>${esc(s.name)}</b><small>${esc(addr(s))} · ${brief(s)}</small></span>${bubble(s)}</button>`).join("")
    || `<p class="amnone">${SERVERS.length ? "No server matches." : "No servers yet."}</p>`;
  const on = SERVERS.filter(s => s.online).length;
  $("#lCount").textContent = SERVERS.length ? `${on} of ${SERVERS.length} Online` : "";
}
$("#lSearch").addEventListener("input", renderLauncher);
$("#lSearch").addEventListener("keydown", e => {
  if (e.key === "Enter") { const c = $("#lgrid [data-open]"); if (c) { closeAll(); openTab(c.dataset.open); } }
  if (e.key === "ArrowDown") { e.preventDefault(); $("#lgrid [data-open]")?.focus(); }
});
$("#lgrid").addEventListener("keydown", e => {
  const b = e.target.closest("[data-open]"); if (!b || !["ArrowDown", "ArrowUp"].includes(e.key)) return;
  e.preventDefault(); const n = e.key === "ArrowDown" ? b.nextElementSibling : b.previousElementSibling;
  if (n) n.focus(); else if (e.key === "ArrowUp") $("#lSearch").focus();
});

// ===================== status =====================
async function refreshServers() {
  try { SERVERS = (await api("/api/app/servers")).servers; } catch { return; }
  for (const id of [...TABS]) if (id !== "settings" && !byId(id)) closeTab(id);
  renderTabs(); welcome();
  if ($("#appMenu").classList.contains("on")) renderLauncher();
  if (ACTIVE === "settings") renderServers();
  $("#cntServers").textContent = SERVERS.length;
}

// the page never scrolls (each part has its own scroll box); undo any stray scroll so the top bar can't get stuck off screen
addEventListener("scroll", () => { if (scrollX || scrollY) scrollTo(0, 0); }, { passive: true });

// ===================== App Settings =====================
function goSec(id) {
  try { sessionStorage.setItem("pp-sec", id); } catch { /* private */ }
  $$("#setnav button").forEach(x => x.classList.toggle("on", x.dataset.sec === id));
  const sec = document.getElementById(id);
  // scroll only the settings list and the section strip: scrollIntoView would also move the page itself,
  // which can't be scrolled back by hand and pushed the top bar off screen on phones
  const box = sec?.closest(".setbody");
  if (box) box.scrollTo({ top: box.scrollTop + sec.getBoundingClientRect().top - box.getBoundingClientRect().top, behavior: "smooth" });
  const nav = $("#setnav"), nb = $(`#setnav [data-sec="${id}"]`);
  if (nb && nav.scrollWidth > nav.clientWidth + 1) {
    const x = nav.scrollLeft + nb.getBoundingClientRect().left - nav.getBoundingClientRect().left - (nav.clientWidth - nb.offsetWidth) / 2;
    nav.scrollTo({ left: Math.max(0, x), behavior: "smooth" });
  }
  // the picked section's title lights up, so it's clear which one it is even when the page can't scroll to it
  $$(".panel.sec-on").forEach(x => { if (x !== sec) x.classList.toggle("sec-on", false); });
  if (sec) { sec.classList.toggle("sec-flash", false); void sec.offsetWidth; sec.classList.add("sec-on", "sec-flash"); }
}
$("#setnav").addEventListener("click", e => { const b = e.target.closest("[data-sec]"); if (b) goSec(b.dataset.sec); });
async function loadSettings() {
  renderAccount();
  api("/api/about").then(a => {
    $("#aboutVer").textContent = `Version ${a.version}`; $("#aboutRepo").href = a.repo;
    $("#aboutTpl").innerHTML = (a.templates || []).map(([n, by, u]) => `<div><span><b><a href="${esc(u)}" target="_blank" rel="noopener">${esc(n)}</a></b><small>${esc(by)}</small></span><span class="muted">Thank you</span></div>`).join("");
    $("#aboutTplHead").hidden = !(a.templates || []).length;
  }).catch(() => {});
  if (ME.role !== "admin") { goSec("s-account"); return; }   // Read Only: their own account and the theme, nothing else
  renderServers();
  try { SETTINGS = await api("/api/app/settings"); renderMonitoring(); } catch (e) { toast(e.message, "bad"); }
  {
    api("/api/app/key").then(k => { $("#keyLine").textContent = k.line; $("#keyFp").textContent = `Fingerprint ${k.fingerprint}`; $("#keyAside").textContent = `On ${k.used_by} Server${k.used_by === 1 ? "" : "s"}`; }).catch(() => {});
    loadUsers();
    loadMail();
    loadNotify(); loadTime(); loadCt();
  }
  // after a refresh, come back to the section you were on (once: switching tabs later keeps your own scroll)
  if (!loadSettings.restored) {
    loadSettings.restored = true;
    let sec = null; try { sec = sessionStorage.getItem("pp-sec"); } catch { /* private */ }
    if (sec && document.getElementById(sec)) setTimeout(() => goSec(sec), 600);
  }
}
// ===================== App Settings → Containers =====================
let CTS = null;
const ctDate = t => { if (!t) return "–"; const d = new Date(t * 1000); return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }); };
const CT_SHOW = [["all", "All Servers"], ["arm", "ARM (Raspberry Pi)"], ["x86", "x86 (PC, Cloud)"]];
function ctVisible() {
  // only when at least one server has Docker: its templates, alerts and settings mean nothing otherwise
  const on = SERVERS.some(s => s.docker === true);
  $("#ctNav").hidden = $("#s-ct").hidden = !on;
}
async function loadCt() {
  ctVisible();
  try { CTS = await api("/api/app/templates"); } catch (e) { $("#ctSrcs").innerHTML = `<p class="muted small ctempty">${esc(e.message)}</p>`; return; }
  CTS.edit = CTS.sources.map(x => ({ ...x }));
  renderCt();
}
function renderCt() {
  const when = ctDate;
  $("#ctSrcs").innerHTML = CTS.edit.map((s, i) => {
    const inf = CTS.info?.[s.id];
    return `<div class="ctsrc ${s.on ? "" : "off"}" data-i="${i}">
      <button class="switch" role="switch" aria-checked="${s.on}" aria-label="Use ${esc(s.name || "this list")}" data-ct="on"></button>
      <input class="search plainin ctname" value="${esc(s.name)}" placeholder="Name" maxlength="40" data-ct="name" aria-label="List name">
      <input class="search plainin mono cturl" value="${esc(s.url)}" placeholder="https://…/templates.json" data-ct="url" spellcheck="false" autocomplete="off" aria-label="List address">
      <button class="select ctshow" data-ct="show" data-tip="Which servers see this list"><span>${esc(CT_SHOW.find(x => x[0] === s.show)?.[1] || "All Servers")}</span>${ico("chev")}</button>
      <span class="ctinfo">${inf ? `<b>${inf.count} apps</b><small>Updated ${when(inf.updated)}</small><small>Downloaded ${ago(inf.fetched).toLowerCase()}</small>` : `<small>Not downloaded yet</small>`}</span>
      <button class="iconbtn" data-ct="del" data-tip="Remove This List" aria-label="Remove ${esc(s.name)}">${ico("trash")}</button></div>`;
  }).join("") || `<p class="muted small ctempty">No lists. Add one, or Reset To Defaults.</p>`;
  $("#ctRoot").value = CTS.data_root;
  $("#ctCustomInfo").textContent = CTS.custom ? `${CTS.custom_n} app${CTS.custom_n === 1 ? "" : "s"} · ${ctDate(CTS.custom_t)}` : "None";
  $("#ctCustom").textContent = CTS.custom ? "Edit Templates…" : "Paste Templates…";
  ctCacheInfo(CTS.cache);
  ctDirty(false);
}
function ctCacheInfo(c) {
  const el = $("#ctCache");
  if (!c) return;
  const mb = c.size >= 1048576 ? `${(c.size / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round((c.size || 0) / 1024))} KB`;
  el.textContent = c.running ? "Checking…" : !c.t ? (c.error ? "Not ready: " + c.error : "Starts shortly after Pi Pilot starts")
    : !c.docker ? "Off: no server has Docker"
    : `${c.lists} list${c.lists === 1 ? "" : "s"} · ${Math.min(c.cached, c.icons)} of ${c.icons} icons · ${mb} · checked ${ago(c.t).toLowerCase()}`;
  el.title = c.failed ? `${c.failed} icon${c.failed === 1 ? "" : "s"} couldn't be downloaded; tried again after a week` : "";
  $("#ctWarm").disabled = !!c.running;
}
$("#ctWarm").onclick = async () => {
  $("#ctWarm").disabled = true; $("#ctCache").textContent = "Checking…";
  try { await api("/api/app/templates/cache", {}); } catch (e) { toast(e.message, "bad"); }
  for (let i = 0; i < 600; i++) {
    await new Promise(r => setTimeout(r, 2000));
    let d; try { d = await api("/api/app/templates"); } catch { break; }
    CTS.cache = d.cache; ctCacheInfo(d.cache);
    if (!d.cache.running) { CTS.info = d.info; toast("Templates and icons are up to date", "ok"); break; }
    if ($("#s-ct").hidden) break;
  }
};
function ctDirty(on = true) { $("#ctSave").disabled = !on; }
$("#ctSrcs").addEventListener("input", e => {
  const r = e.target.closest("[data-i]"), k = e.target.dataset.ct; if (!r || !k) return;
  CTS.edit[+r.dataset.i][k] = e.target.value; ctDirty();
});
$("#ctSrcs").addEventListener("click", e => {
  const b = e.target.closest("[data-ct]"), r = e.target.closest("[data-i]"); if (!b || !r) return;
  const s = CTS.edit[+r.dataset.i];
  if (b.dataset.ct === "on") { s.on = !s.on; b.setAttribute("aria-checked", s.on); r.classList.toggle("off", !s.on); ctDirty(); }
  else if (b.dataset.ct === "del") { CTS.edit.splice(+r.dataset.i, 1); renderCt(); ctDirty(); }
  else if (b.dataset.ct === "show") { e.stopPropagation(); pick(b, CT_SHOW, s.show, v => { s.show = v; b.querySelector("span").textContent = CT_SHOW.find(x => x[0] === v)[1]; ctDirty(); }); }
});
$("#ctAdd").onclick = () => {
  CTS.edit.push({ id: "", name: "", url: "", show: "all", on: true }); renderCt(); ctDirty();
  $("#ctSrcs .ctsrc:last-child .ctname").focus();
};
$("#ctReset").onclick = async () => {
  if (!await gdlg({ title: "Reset Template Lists", html: `<p>Go back to Pi Pilot's four lists: pi-hosted, LinuxServer.io, Portainer and Lissy93? Lists you added are removed; your pasted templates stay.</p>`, ok: "Reset" })) return;
  try { CTS = { ...await api("/api/app/templates", { reset: true }) }; CTS.edit = CTS.sources.map(x => ({ ...x })); renderCt(); toast("Template lists reset", "ok"); }
  catch (e) { toast(e.message, "bad"); }
};
$("#ctRoot").addEventListener("input", () => ctDirty());
$("#ctSave").onclick = async () => {
  const b = $("#ctSave"); b.disabled = true;
  try {
    CTS = await api("/api/app/templates", { sources: CTS.edit, data_root: $("#ctRoot").value.trim() });
    CTS.edit = CTS.sources.map(x => ({ ...x })); renderCt(); toast("Container settings saved", "ok");
  } catch (e) { toast(e.message, "bad"); b.disabled = false; }
};
$("#ctCustom").onclick = () => gdlg({
  title: "Your Own Templates", wide: true, ok: "Save", cls: "btn primary",
  html: `<p class="muted small" style="margin:0 0 10px">Paste the whole file: <span class="mono">{ "version": "3", "templates": [ … ] }</span>. Clear the box and save to remove them.</p>
    <textarea class="search plainin mono cttext" id="ctText" spellcheck="false" autocomplete="off" placeholder='{ "version": "3", "templates": [] }'>${esc(CTS.custom || "")}</textarea>`,
  run: async () => {
    const d = await api("/api/app/templates", { custom: $("#ctText").value });
    CTS = { ...d, edit: CTS.edit }; renderCt();
    toast(d.custom ? `${d.custom_n} template${d.custom_n === 1 ? "" : "s"} saved` : "Your templates are removed", "ok");
  },
});

function renderServers() {
  ctVisible();
  const on = SERVERS.filter(s => s.online).length;
  $("#srvAside").textContent = `${SERVERS.length} Server${SERVERS.length === 1 ? "" : "s"} · ${on} Online`;
  $("#aboutCount").textContent = `${SERVERS.length} server${SERVERS.length === 1 ? "" : "s"}`;
  if (!SERVERS.length) { $("#srvBody").innerHTML = `<tr class="empty-row"><td colspan="7">No servers yet.</td></tr>`; return; }
  $("#srvBody").innerHTML = SERVERS.map(s => {
    const st = !s.watch ? `<span class="st off">Paused</span><small class="sub2">Not watched</small>`
      : s.online ? `<span class="st ok">Online</span><small class="sub2">${[s.rtt != null ? s.rtt + " ms" : "", s.cpu != null ? `CPU ${Math.round(s.cpu)}%` : "", s.temp ? `${Math.round(s.temp)} °C` : "", s.alerts ? `${s.alerts} alert${s.alerts > 1 ? "s" : ""}` : ""].filter(Boolean).join(" · ")}</small>`
      : `<span class="st bad">Offline</span><small class="sub2" data-tip="${esc(s.error || "")}">${s.down_since ? "Since " + clock(s.down_since) + " · " : ""}${esc((s.error || "Connecting").slice(0, 60))}</small>`;
    return `<tr class="${s.online || !s.watch ? "" : "is-off"} ${s.watch ? "" : "watchoff"}"><td><span class="srow">${tile(s, "sm")}<span><b>${esc(s.name)}</b><small>${esc(s.os || "Linux")}</small></span></span></td>
      <td class="mono">${esc(addr(s))}</td><td>${s.auth === "key" ? "Your Key" : "Pi Pilot Key"}</td><td class="${s.spa ? "" : "muted"}">${s.spa ? `On · ${esc((s.spa_cfg?.proto || "udp").toUpperCase())} ${esc(s.spa_cfg?.port || 62201)}` : "Off"}</td>
      <td>${st}</td><td class="admin-only"><button class="switch" role="switch" aria-checked="${s.watch}" aria-label="Watch ${esc(s.name)}" data-watch="${esc(s.id)}"></button></td>
      <td class="acts admin-only"><button class="link" data-open="${esc(s.id)}">Open</button><button class="iconbtn" data-smenu="${esc(s.id)}" aria-label="More for ${esc(s.name)}">${ico("dots")}</button></td></tr>`;
  }).join("");
}
$("#srvBody").addEventListener("click", async e => {
  const w = e.target.closest("[data-watch]");
  if (w) {
    const on = w.getAttribute("aria-checked") !== "true"; w.setAttribute("aria-checked", on);
    try { await api(`/api/app/servers/${w.dataset.watch}`, { watch: on }); toast(on ? "Watching again" : "Watching paused: no readings, no alerts", "ok"); refreshServers(); }
    catch (err) { toast(err.message, "bad"); w.setAttribute("aria-checked", !on); }
    return;
  }
  const m = e.target.closest("[data-smenu]"); if (!m) return;
  e.stopPropagation();
  const s = byId(m.dataset.smenu);
  rowMenu(m, [["edit", "Edit Connection…", "pencil"], ["rename", "Rename…", "pencil"], ["knock", "fwknop…", "key"], ["reconnect", "Reconnect Now", "refresh"], "-", ["remove", "Remove…", "trash", "danger"]], k => serverAction(s, k));
});
async function serverAction(s, k) {
  if (k === "rename") {
    gdlg({ title: `Rename ${s.name}`, html: `<label class="field"><span>Name</span><input class="search plainin" id="rnName" maxlength="40" value="${esc(s.name)}"></label>`, ok: "Rename",
      run: async b => { await api(`/api/app/servers/${s.id}`, { name: $("#rnName", b).value }); toast("Renamed", "ok"); refreshServers(); } });
  } else if (k === "reconnect") {
    toast(`Connecting to ${s.name}…`);
    try { const d = await api(`/api/app/servers/${s.id}/reconnect`, {}); toast(`${s.name} answered in ${d.rtt} ms`, "ok"); } catch (e) { toast(e.message, "bad"); }
    refreshServers();
  } else if (k === "edit") {
    openAdd(s);
  } else if (k === "knock") {
    gdlg({ title: `fwknop For ${s.name}`, wide: true, ok: "Save",
      html: `<p>Before every new connection Pi Pilot sends one signed fwknop packet, and the server's fwknopd opens SSH for it.</p>${spaBlock(s.spa_cfg, s.spa)}`,
      run: async b => {
        await api(`/api/app/servers/${s.id}`, { spa: readSpa(b) });
        toast("Saved: used from the next connection", "ok"); refreshServers();
      } });
    wireSpa($("#gBody"));
  } else if (k === "remove") {
    gdlg({ title: `Remove ${s.name}?`, ok: "Remove", cls: "btn danger",
      html: `<p>Pi Pilot stops watching it and forgets its settings, history and identity. Nothing else on the server changes.</p>${s.auth === "app" ? `<label class="ckline"><input type="checkbox" class="ck" id="rmKey" checked> <span>Also take Pi Pilot's key off the server</span></label>` : ""}`,
      run: async b => {
        const d = await api(`/api/app/servers/${s.id}/remove`, { remove_key: !!$("#rmKey", b)?.checked });
        closeTab(s.id); toast(d.note || `${s.name} removed`, d.note && d.note.startsWith("Couldn't") ? "bad" : "ok"); refreshServers();
      } });
  }
}
// ---- monitoring choices ----
const CHOICES = {
  watch_rate: [[2, "Every 2 Seconds"], [5, "Every 5 Seconds"], [10, "Every 10 Seconds"], [30, "Every 30 Seconds"]],
  open_rate: [[1, "Every Second"], [2, "Every 2 Seconds"], [5, "Every 5 Seconds"]],
  health_min: [[1, "Every Minute"], [3, "Every 3 Minutes"], [5, "Every 5 Minutes"], [15, "Every 15 Minutes"]],
  trust_days: [[0, "Never"], [7, "7 Days"], [30, "30 Days"]],
  lock: [["5/15", "5 Tries, Then 15 Minutes"], ["3/30", "3 Tries, Then 30 Minutes"], ["10/5", "10 Tries, Then 5 Minutes"]],
};
const label = (k, v) => (CHOICES[k].find(([x]) => String(x) === String(v)) || [v, String(v)])[1];
function renderMonitoring() {
  $$("[data-set]").forEach(b => { b.innerHTML = esc(label(b.dataset.set, SETTINGS[b.dataset.set])) + ico("chev"); });
  $("#reopenSw").setAttribute("aria-checked", SETTINGS.reopen_tabs !== false);
  $("#ltSw").setAttribute("aria-checked", !!SETTINGS.load_times);
}
document.addEventListener("click", e => {
  const b = e.target.closest("[data-set], [data-sec-set]"); if (!b) return;
  e.stopPropagation();
  const k = b.dataset.set || b.dataset.secSet, sec = !!b.dataset.secSet;
  pick(b, CHOICES[k], (sec ? SEC : SETTINGS)[k], async v => {
    try {
      if (sec) { SEC = await api("/api/app/security", { [k]: k === "trust_days" ? +v : v }); renderSecurity(); }
      else { SETTINGS = await api("/api/app/settings", { [k]: +v }); renderMonitoring(); }
      toast("Saved", "ok");
    } catch (err) { toast(err.message, "bad"); }
  });
});
$("#reopenSw").addEventListener("click", async () => {
  const on = $("#reopenSw").getAttribute("aria-checked") !== "true";
  try { SETTINGS = await api("/api/app/settings", { reopen_tabs: on }); renderMonitoring(); } catch (e) { toast(e.message, "bad"); }
});
$("#ltSw").addEventListener("click", async () => {
  const on = $("#ltSw").getAttribute("aria-checked") !== "true";
  try {
    SETTINGS = await api("/api/app/settings", { load_times: on }); renderMonitoring();
    $$("#stage iframe[data-pane]").forEach(f => { try { f.contentWindow.ltSet?.(SETTINGS.load_times); } catch { /* still loading */ } });
    toast(on ? "Load times on: open a screen to see its badge" : "Load times off", "ok");
  } catch (e) { toast(e.message, "bad"); }
});
// ---- load times log ----
const LTL = { d: null, sid: "", kind: "screens" };
const ltFmtMs = ms => ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(ms < 10000 ? 1 : 0) + " s";
const ltCls = ms => ms < 1500 ? "ok" : ms < 4000 ? "warn" : "bad";
function ltlRender() {
  const d = LTL.d, sids = Object.keys(d.servers);
  if (!sids.includes(LTL.sid)) LTL.sid = sids[0] || "";
  const g = d.servers[LTL.sid] || { screens: {}, requests: {} };
  const tab = (k, v, label, c) => `<button data-ltl-${k}="${esc(v)}" class="${LTL[k] === v ? "on" : ""}">${esc(label)}${c != null ? `<span class="mlc">${c}</span>` : ""}</button>`;
  $("#gBody .mlbar").innerHTML = `<div class="tabs">${sids.map(s => tab("sid", s, d.names[s] || s, null)).join("")}</div>
    <div class="tabs">${tab("kind", "screens", "Screens", Object.keys(g.screens).length)}${tab("kind", "requests", "Requests", Object.keys(g.requests).length)}</div>`;
  const cell = ms => `<td class="num"><span class="ltv ${ltCls(ms)}">${ltFmtMs(ms)}</span></td>`;
  const title = k => k.charAt(0).toUpperCase() + k.slice(1);
  let html = "";
  if (LTL.kind === "screens") {
    const rows = Object.entries(g.screens).sort((a, b) => b[1].median - a[1].median).map(([k, v]) =>
      `<tr><td><b>${esc(title(k))}</b></td><td class="num">${v.n}</td>${cell(v.last)}${cell(v.median)}${cell(v.p90)}${cell(v.max)}<td class="when">${esc(fmtWhen(v.at))}</td></tr>`);
    if (rows.length) html = `<table class="lttable"><thead><tr><th>Screen</th><th class="num">Loads</th><th class="num">Last</th><th class="num">Typical</th><th class="num">Slow (90%)</th><th class="num">Slowest</th><th>Last Opened</th></tr></thead><tbody>${rows.join("")}</tbody></table>`;
  } else {
    const rows = Object.entries(g.requests).sort((a, b) => b[1].median - a[1].median).map(([k, v]) =>
      `<tr><td class="mono">${esc(k.replace("/api/", ""))}${v.errors ? `<span class="lterr">${v.errors} failed</span>` : ""}</td><td class="num">${v.n}</td>${cell(v.median)}${cell(v.p90)}${cell(v.max)}
        <td class="num">${ltFmtMs(v.ssh)}<small> · ${v.cmds}×</small></td><td class="num">${v.wait >= 50 ? `<span class="ltv warn">${ltFmtMs(v.wait)}</span>` : ltFmtMs(v.wait)}</td><td class="num">${v.connect >= 50 ? ltFmtMs(v.connect) : "–"}</td></tr>`);
    if (rows.length) html = `<table class="lttable"><thead><tr><th>Request</th><th class="num">Count</th><th class="num">Typical</th><th class="num">Slow (90%)</th><th class="num">Slowest</th><th class="num" data-tip="Average time its commands ran on the server over SSH, and how many it runs">SSH</th><th class="num" data-tip="Average time spent waiting for a free SSH place, because this server's other places were busy">Waiting</th><th class="num" data-tip="Average time spent opening a new SSH connection">Connecting</th></tr></thead><tbody>${rows.join("")}</tbody></table>`;
  }
  $("#gBody .mllist").innerHTML = html || `<p class="muted mlempty">${d.enabled ? "Nothing logged yet: open a few screens of a server." : "Load times are off. Switch on Show Load Times, then open a few screens."}</p>`;
}
$("#ltLog").addEventListener("click", async () => {
  try { LTL.d = await api("/api/app/loadtimes"); } catch (err) { return toast(err.message, "bad"); }
  const since = LTL.d.since ? fmtWhen(LTL.d.since) : "";
  const done = gdlg({ title: "Load Times", ok: "Clear Log", cls: "btn", cancel: "Close", wide: true,
    html: `<p>How long each screen took to load, per server${since ? `, since ${esc(since)}` : ""}. <b>Typical</b> is the middle value; <b>Slow</b> is what 1 load in 10 is slower than. Requests show where the time went: commands running over SSH, waiting for a free SSH place, or opening a connection.</p>
      <div class="mlbar"></div><div class="mllist ltlist"></div>` });
  $("#gDialog").classList.add("mailwide", "ltwide");
  ltlRender();
  if (await done) {
    try { await api("/api/app/loadtimes/clear", {}); toast("Load times log cleared", "ok"); } catch (e) { toast(e.message, "bad"); }
  }
});
$("#gBody").addEventListener("click", e => {
  const s = e.target.closest("[data-ltl-sid]"), k = e.target.closest("[data-ltl-kind]");
  if (s) LTL.sid = s.dataset.ltlSid; else if (k) LTL.kind = k.dataset.ltlKind; else return;
  ltlRender();
});
$("#keyCopy").addEventListener("click", async () => { (await copyText($("#keyLine").textContent)) ? toast("Copied", "ok") : toast("Couldn't copy: select the line and press Ctrl+C", "bad"); });

// ---- my account ----
function renderAccount() {
  $("#acctAside").textContent = `${ME.user} · ${ME.role === "admin" ? "Admin" : "Read Only"}`;
  const off = !ME.totp;
  $("#tsInfo").innerHTML = off ? `<span class="st off">Off</span> · Optional for Read Only users. Turning it on protects your account if your password leaks.`
    : `<span class="st ok">On</span> · Authenticator app · ${ME.recovery_left} of 10 recovery codes left`;
  $("#ts2faBtn").textContent = off ? "Set Up…" : "Move To A New Phone…";
  $("#ts2faOff").hidden = off || ME.role === "admin";
  $("#mTsBtn").textContent = off ? "Set Up Two-Step Sign-In…" : "Move Two-Step To A New Phone…";
  const m = $("#mTs"); m.classList.toggle("offline", off); m.lastChild.textContent = off ? "Two-Step Sign-In Off" : "Two-Step Sign-In On";
}
$("#ts2faOff").addEventListener("click", () => gdlg({ title: "Turn Off Two-Step Sign-In?", ok: "Turn Off", cls: "btn danger",
  html: `<p>You'll sign in with just your password. Your recovery codes stop working. You can set it up again any time.</p>`,
  run: async () => { await api("/api/auth/totp/off", {}); ME = await api("/api/auth/state"); renderAccount(); toast("Two-step sign-in is off", "ok"); } }));
function changePassword() {
  gdlg({ title: "Change Password", ok: "Change Password",
    html: `<p>Your other signed-in devices are signed out.</p><label class="field"><span>Current Password</span><input class="search plainin" type="password" id="cpOld" autocomplete="current-password"></label>
      <label class="field"><span>New Password</span><input class="search plainin" type="password" id="cpNew" autocomplete="new-password" placeholder="At least 10 characters"></label>
      <label class="field"><span>New Password Again</span><input class="search plainin" type="password" id="cpNew2" autocomplete="new-password"></label>`,
    run: async b => {
      if ($("#cpNew", b).value !== $("#cpNew2", b).value) throw new Error("The two new passwords don't match.");
      await api("/api/auth/password", { current: $("#cpOld", b).value, new: $("#cpNew", b).value }); toast("Password changed", "ok");
    } });
}
async function move2fa() {
  let d;
  try { d = await api("/api/auth/totp/new", {}); } catch (e) { if (e.message !== "Cancelled: no code entered") toast(e.message, "bad"); return; }
  let val;
  const first = !ME.totp;
  gdlg({ title: first ? "Set Up Two-Step Sign-In" : "Move Two-Step To A New Phone", wide: true, ok: first ? "Verify And Turn On" : "Verify And Switch",
    html: `<p>${first ? "Scan this with an authenticator app, then enter the code it shows." : "Scan this with the authenticator app on your new phone, then enter the code it shows. Until then, your old phone keeps working."}</p>
      <div class="enrol"><div class="qr">${d.qr}</div><div><span class="flabel">Can't Scan? Type This Key</span><code class="secret">${esc(d.secret)}</code><span class="flabel">Account</span><span class="mono small">${esc(d.account)}</span></div></div>
      <div class="field"><span>Code From The New Phone</span><div class="otp sm" id="mvOtp"></div></div>`,
    run: async () => { const code = val(); if (code.length !== 6) throw new Error("Enter the 6-digit code."); const r = await api("/api/auth/totp/verify", { code }); ME = await api("/api/auth/state"); renderAccount();
      toast(first ? "Two-step sign-in is on" : "Two-step sign-in moved to the new phone", "ok");
      if (r.recovery) setTimeout(() => showRecovery(r.recovery), 250); } });
  val = otpBoxes($("#mvOtp"), () => $("#gOk").click());
}
$("#signOutOthers").addEventListener("click", () => gdlg({ title: "Sign Out Everywhere Else?", ok: "Sign Out Others", cls: "btn danger",
  html: "<p>Every other browser and phone signed in as you has to sign in again. This one stays signed in.</p>",
  run: async () => { await api("/api/auth/signout-everywhere", {}); toast("Other devices signed out", "ok"); } }));
$("#signOut").addEventListener("click", async () => { await api("/api/auth/logout", {}).catch(() => {}); location.href = "/login"; });

// ---- users ----
async function loadUsers() {
  try { const d = await api("/api/app/users"); USERS = d.users; SEC = d.settings; CG = d.code_groups || []; } catch (e) { toast(e.message, "bad"); return; }
  renderUsers(); renderSecurity();
}
function renderSecurity() {
  $$("[data-sec-set]").forEach(b => { b.innerHTML = esc(label(b.dataset.secSet, SEC[b.dataset.secSet])) + ico("chev"); });
  const c = SEC.code || {}, all = Object.keys(c).length, on = Object.values(c).filter(Boolean).length;
  const row = $(".coderow"); row.classList.toggle("part", !!all && on > 0 && on < all); row.classList.toggle("none", !!all && on === 0);
  $("#codeReq").dataset.tip = !all ? "" : on === all ? "Every task asks for a code" : on ? `${on} of ${all} tasks ask for a code` : "No task asks: only security settings do";
}
// Which tasks ask for a fresh code: a popup, in groups, all on by default. Saving it always asks for a code.
const cgWarn = b => { const off = $$("[data-cg]", b).filter(x => x.getAttribute("aria-checked") !== "true").length;
  const w = $(".cgwarn", b); w.hidden = !off; w.querySelector("b").textContent = off === 1 ? "1 task won't ask" : `${off} tasks won't ask`; };
$("#codeReq").addEventListener("click", () => {
  const c = SEC.code || {};
  gdlg({ title: "Code (OTP) Required For", ok: "Save", wide: true,
    html: `<p>These changes ask for a fresh code (OTP) from your authenticator app, if the last one is more than 5 minutes old. Signing in and looking never ask.</p>
      <div class="cglist">${CG.map(([t, g]) => `<div class="cghead"><span>${esc(t)}</span><button type="button" class="linkbtn" data-cg-all>All On</button></div>${
        g.map(([k, n, d]) => `<div class="cgrow"><span><b>${esc(n)}</b><small>${esc(d)}</small></span><button type="button" class="switch" role="switch" aria-checked="${c[k] !== false}" data-cg="${esc(k)}" aria-label="${esc(n)}"></button></div>`).join("")}`).join("")}</div>
      <p class="cgwarn" hidden><svg class="ico"><use href="#i-alert"/></svg><span><b></b> for a code: anyone at a signed-in admin's open browser can make those changes.</span></p>
      <p class="cgnote"><svg class="ico"><use href="#i-lock"/></svg><span>Saving asks for a code. Security settings, and any change not listed here, always ask.</span></p>`,
    run: async b => {
      const code = Object.fromEntries($$("[data-cg]", b).map(x => [x.dataset.cg, x.getAttribute("aria-checked") === "true"]));
      SEC = await api("/api/app/security", { code }); renderSecurity(); toast("Saved", "ok");
    } });
  cgWarn($("#gBody"));
});
$("#gBody").addEventListener("click", e => {
  const sw = e.target.closest("[data-cg]"), all = e.target.closest("[data-cg-all]");
  if (sw) sw.setAttribute("aria-checked", sw.getAttribute("aria-checked") !== "true");
  else if (all) { let n = all.parentElement.nextElementSibling; while (n && n.classList.contains("cgrow")) { n.querySelector("[data-cg]").setAttribute("aria-checked", "true"); n = n.nextElementSibling; } }
  else return;
  cgWarn($("#gBody"));
});
const AV_COL = ["#e11d63", "#0ea5e9", "#8b5cf6", "#10b981", "#f97316", "#6366f1", "#14b8a6", "#ec4899"];
const avColor = n => AV_COL[[...n].reduce((a, c) => a + c.charCodeAt(0), 0) % AV_COL.length];
function renderUsers() {
  $("#cntUsers").textContent = USERS.length;
  $("#usersAside").textContent = `${USERS.length} User${USERS.length === 1 ? "" : "s"} · Two-Step Required For Admins`;
  $("#userBody").innerHTML = USERS.map(u => {
    const role = u.role === "admin" ? `<span class="role admin">${ico("shield")}Admin</span>` : `<span class="role ro">${ico("eye")}Read Only</span>`;
    const ts = u.totp ? `<span class="st ok">On</span><small class="sub2">Authenticator app · ${u.recovery_left} code${u.recovery_left === 1 ? "" : "s"} left</small>`
      : u.totp_skip ? `<span class="st off">Off</span><small class="sub2">Read Only, chose to skip it</small>`
      : `<span class="st warn">Not Set Up Yet</span><small class="sub2">${u.otp_exp ? `Sets it up at first sign-in · one-time password ends in ${Math.max(1, Math.round((u.otp_exp - Date.now() / 1000) / 3600))} h` : "Sets it up at next sign-in"}</small>`;
    const last = u.last ? `${ago(u.last.t)}<small class="sub2">${esc(u.last.ua || "")}${u.last.ip ? " · " + esc(u.last.ip) : ""}</small>` : `<span class="muted">Never</span>`;
    const srv = u.role === "admin" ? `<span class="muted">All Servers</span>`
      : (u.servers || []).length ? esc(u.servers.map(i => byId(i)?.name || i).join(", ")) : `<span class="st warn">None</span><small class="sub2">Choose some from ⋯</small>`;
    return `<tr class="${u.pending ? "is-pending" : ""}"><td><span class="srow"><span class="av" style="background:${avColor(u.name)}">${esc(u.name[0])}</span><span><b>${esc(u.name)}${u.me ? ' <em class="you">You</em>' : ""}</b><small class="dadded">Added ${ago(u.created).toLowerCase()}${u.created_by ? " by " + esc(u.created_by) : ""}</small><small class="mrole">${u.role === "admin" ? "Admin" : "Read Only"}</small></span></span></td>
      <td>${role}</td><td>${srv}</td><td>${ts}</td><td>${last}</td><td class="acts"><button class="iconbtn" data-umenu="${esc(u.name)}" aria-label="More for ${esc(u.name)}">${ico("dots")}</button></td></tr>`;
  }).join("");
}
$("#userBody").addEventListener("click", e => {
  const b = e.target.closest("[data-umenu]"); if (!b) return;
  e.stopPropagation();
  const u = USERS.find(x => x.name === b.dataset.umenu);
  rowMenu(b, [["role", u.role === "admin" ? "Make Read Only" : "Make Admin", "shield", "", u.me], ["servers", "Choose Servers…", "server", "", u.role !== "ro"], ["reset", "Reset Two-Step Sign-In…", "refresh", "", u.me || !u.totp],
    ["otp", "New One-Time Password…", "key", "", u.me], ["signout", "Sign Out Everywhere", "logout"], "-", ["remove", "Remove User…", "trash", "danger", u.me]], k => userAction(u, k));
});
async function userAction(u, k) {
  const base = `/api/app/users/${encodeURIComponent(u.name)}`;
  try {
    if (k === "role") { const role = u.role === "admin" ? "ro" : "admin"; await api(base + "/role", { role }); toast(`${u.name} is now ${role === "admin" ? "an admin" : "read only"}`, "ok"); }
    else if (k === "servers") {
      await gdlg({ title: `Servers ${u.name} Can Open`, ok: "Save",
        html: `<p>Read Only users see only these servers. Their addresses and sign-in details stay hidden either way.</p>${srvPick(u.servers || [])}`,
        run: async b => { await api(base + "/servers", { servers: picked(b) }); toast(`Saved ${u.name}'s servers`, "ok"); } });
    }
    else if (k === "signout") { await api(base + "/signout", {}); toast(`${u.name} signed out everywhere`, "ok"); }
    else if (k === "reset") {
      await gdlg({ title: `Reset ${u.name}'s Two-Step Sign-In?`, ok: "Reset", cls: "btn danger",
        html: `<p>Their authenticator and recovery codes stop working and they're signed out. They set up a new authenticator at their next sign-in, with their password.</p>`,
        run: async () => { await api(base + "/reset-2fa", {}); toast("Reset. They set it up at next sign-in.", "ok"); } });
    } else if (k === "otp") {
      await gdlg({ title: `New One-Time Password For ${u.name}?`, ok: "Make One",
        html: `<p>Their current password stops working and they're signed out. The new one works once, for 24 hours, then they choose their own.</p>`,
        run: async () => { const d = await api(base + "/one-time-password", {}); setTimeout(() => showOtp(u.name, d.password), 50); } });
    } else if (k === "remove") {
      await gdlg({ title: `Remove ${u.name}?`, ok: "Remove", cls: "btn danger", html: `<p>They're signed out everywhere and can't sign in again.</p>`,
        run: async () => { await api(base + "/remove", {}); toast(`${u.name} removed`, "ok"); } });
    }
  } catch (e) { toast(e.message, "bad"); }
  loadUsers();
}
function showOtp(name, pw) {
  gdlg({ title: `${name}'s One-Time Password`, ok: "", cancel: "Done",
    html: `<p>Give this to ${esc(name)}. It works once, for 24 hours, and isn't shown again.</p><div class="otppw"><code id="otpPw">${esc(pw)}</code><button class="btn sm" id="otpCopy">${ico("copy")}Copy</button></div>
      <p class="hint" style="margin-top:12px">${ico("shield")}They set up two-step sign-in on their own phone right after.</p>` });
  $("#otpCopy").onclick = async () => { (await copyText(pw)) ? toast("Copied", "ok") : toast("Couldn't copy: select it and press Ctrl+C", "bad"); };
}
$("#addUserBtn").addEventListener("click", () => {
  gdlg({ title: "Add A User", ok: "Add User",
    html: `<p>They sign in with this name and a one-time password, then set up two-step sign-in on their own phone.</p>
      <label class="field"><span>User Name</span><input class="search plainin" id="nuName" placeholder="mira" autocomplete="off" spellcheck="false" autocapitalize="none" maxlength="32"></label>
      <div class="field"><span>Role</span><div class="rolepick"><label><input type="radio" name="nurole" value="ro" checked><span><b>Read Only</b><small>Sees everything, changes nothing.</small></span></label>
      <label><input type="radio" name="nurole" value="admin"><span><b>Admin</b><small>Full control, including users.</small></span></label></div></div>
      <div id="nuSrv">${srvPick([])}</div>`,
    run: async b => {
      const role = $("input[name=nurole]:checked", b).value, name = $("#nuName", b).value.trim().toLowerCase();
      const d = await api("/api/app/users", role === "ro" ? { name, role, servers: picked(b) } : { name, role }); loadUsers(); setTimeout(() => showOtp(name, d.password), 50);
    } });
});

// one switch per server: which servers a Read Only user may open
function srvPick(sel, label = "Servers They Can Open") {
  return `<div class="field srvpick"><span>${esc(label)} <button type="button" class="linkbtn" data-pick-all>Select All</button></span><div class="pickrows">${
    SERVERS.map(s => `<div class="pickrow">${dot(s)}<span><b>${esc(s.name)}</b><small>${esc(s.os || "")}</small></span><button type="button" class="switch" role="switch" aria-checked="${sel.includes(s.id)}" data-pick="${esc(s.id)}" aria-label="${esc(s.name)}"></button></div>`).join("")
    || `<p class="muted">No servers yet.</p>`}</div></div>`;
}
const picked = b => $$("[data-pick]", b).filter(x => x.getAttribute("aria-checked") === "true").map(x => x.dataset.pick);
$("#gBody").addEventListener("click", e => {
  const sw = e.target.closest("[data-pick]");
  if (sw) { sw.setAttribute("aria-checked", sw.getAttribute("aria-checked") !== "true"); return; }
  if (e.target.closest("[data-pick-all]")) { const all = $$("#gBody [data-pick]"); const on = all.some(x => x.getAttribute("aria-checked") !== "true"); all.forEach(x => x.setAttribute("aria-checked", on)); }
});
$("#gBody").addEventListener("change", e => { if (e.target.name === "nurole") $("#nuSrv").hidden = e.target.value !== "ro"; });

// ===================== Telegram and alerts =====================
let NOTE = null;
const AL_KINDS = [
  ["autoupdate", "Automatic Container Updates", "One message per update run and server, even when Pi Pilot updates itself. A retry that works sends its own message."],
  ["security", "Security Updates Installed", "When a server's own automatic security updates install something: which packages, and whether a restart is needed."],
  ["weekly", "Weekly Update Report", "Waiting OS updates (security ones first), restart needed, and the week's container updates. Skipped when there's nothing to report."],
  ["problems", "Problems And Recovery", "A red health check that lasts 10 minutes, and again once it's fixed. Each problem once; at most one message every 30 minutes per server."],
];
const AL_CT = ["autoupdate"];        // container alerts live under App Settings → Containers
const DAYS = [["mon", "Monday"], ["tue", "Tuesday"], ["wed", "Wednesday"], ["thu", "Thursday"], ["fri", "Friday"], ["sat", "Saturday"], ["sun", "Sunday"]];
async function loadNotify() { try { NOTE = await api("/api/app/notify"); renderNotify(); } catch (e) { toast(e.message, "bad"); } }
function srvLabel(sv) {
  if (!sv) return "All Servers";
  const names = SERVERS.filter(s => sv.includes(s.id)).map(s => s.name);
  return !names.length ? "No Servers" : names.length === SERVERS.length ? "All Servers" : names.length <= 2 ? names.join(", ") : `${names.length} Servers`;
}
function renderNotify() {
  if (!NOTE) return;
  const tg = NOTE.tg;
  $("#tgToken").value = ""; $("#tgToken").placeholder = tg.has_token ? "Saved · paste a new one to change" : "123456789:AAH…";
  $("#tgChat").value = tg.chat || "";
  $("#tgAside").textContent = tg.ready ? `Set Up${tg.chat_name ? " · " + tg.chat_name : ""}` : tg.has_token ? "Chat Missing" : "Not Set Up";
  $("#tgRemove").hidden = !tg.has_token;
  const chan = (k, a, ch) => {
    const ready = ch === "email" ? NOTE.smtp : tg.ready, on = a[ch];
    const tip = ready ? "" : ch === "email" ? "Set up Email first" : "Set up Telegram first";
    return `<button type="button" class="${on ? "on" : ""} ${!ready ? "off" : ""}" data-al-ch="${ch}" ${tip ? `data-tip="${tip}"` : ""}>${ch === "email" ? "Email" : "Telegram"}</button>`;
  };
  const alRow = ([k, name, txt]) => {
    const a = NOTE.alerts[k];
    return `<div class="alrow ${a.on ? "" : "is-off"}" data-kind="${k}"><span><b>${esc(name)}</b><small>${esc(txt)}</small></span>
      <span class="alctl"><span class="tabs multi">${chan(k, a, "email")}${chan(k, a, "tg")}</span>
      <button type="button" class="btn sm alsrv" data-al-srv data-tip="Which servers send this">${esc(srvLabel(a.servers))}</button>
      <button type="button" class="switch" role="switch" aria-checked="${a.on}" data-al-on aria-label="${esc(name)}"></button></span></div>`;
  };
  $("#ctAlertRows").innerHTML = `<div class="cthead"><span><b>Notifications</b><small>Email and Telegram for container updates. They also show in the bell, as always.</small></span></div>`
    + AL_KINDS.filter(x => AL_CT.includes(x[0])).map(alRow).join("")
    + `<div class="mailfoot"><span class="mailnote"><svg class="ico"><use href="#i-bell"/></svg>Which outcomes count (updated, failed, update waiting) is set per container under Containers → Auto-Update on each server.</span><span class="btns"><button class="btn primary" id="ctAlSave">Save</button></span></div>`;
  $("#alertRows").innerHTML = AL_KINDS.filter(x => !AL_CT.includes(x[0])).map(alRow).join("") + `<div class="alrow alweek"><span><b>Weekly Report Time</b><small>${schedBy() === "pp" ? "By Pi Pilot's clock" : "By each server's own clock"}, as set under Time. Each server sends its own report.</small></span>
      <span class="alctl"><button type="button" class="select" id="alDay">${esc(DAYS.find(d => d[0] === NOTE.weekly.day)[1])}</button><input class="search plainin mono altime" id="alAt" value="${esc(NOTE.weekly.at)}" maxlength="5" aria-label="Time" spellcheck="false">
      <button type="button" class="btn sm" id="alNow" data-tip="Send one server's report now, even with nothing to report">Send Now…</button></span></div>
    <div class="mailfoot"><span class="mailnote"><svg class="ico"><use href="#i-bell"/></svg>Alerts also show in the bell as always. Email and Telegram are only sent for what's switched on here.</span><span class="btns"><button class="btn primary" id="alSave">Save</button></span></div>`;
  $("#alertRows").dataset.day = NOTE.weekly.day;
}
// ---------- Time and schedules: Pi Pilot's own clock, each server's clock, and which one schedules use ----------
const TIME = { pp: null, srv: {} };
const schedBy = () => SETTINGS.sched_clock === "pp" ? "pp" : "server";
const tOff = z => z ? `UTC${z.slice(0, 3)}:${z.slice(3)}` : "";
const tMin = z => { const m = /^([+-])(\d\d)(\d\d)$/.exec(z || ""); return m ? (m[1] === "-" ? -1 : 1) * (+m[2] * 60 + +m[3]) : 0; };
function tFmt(ms, tz, z) {
  const o = { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false };
  try { if (tz) return new Intl.DateTimeFormat("en-GB", { ...o, timeZone: tz }).format(ms); } catch { /* unknown zone */ }
  return new Intl.DateTimeFormat("en-GB", { ...o, timeZone: "UTC" }).format(ms + tMin(z) * 60000);
}
const tDiff = (a, b) => { const d = tMin(a) - tMin(b); if (!d) return "Same time as Pi Pilot"; const h = Math.floor(Math.abs(d) / 60), m = Math.abs(d) % 60;
  return `${h ? `${h} h` : ""}${h && m ? " " : ""}${m ? `${m} min` : ""} ${d > 0 ? "ahead of" : "behind"} Pi Pilot`; };
const tAbbr = c => c.abbr && /^[A-Za-z]{2,6}$/.test(c.abbr) ? c.abbr : tOff(c.z);     // "IST", "UTC"; long names become UTC+05:30
const tZone = c => `<span class="tzb">${esc(tAbbr(c))}</span>`;
async function loadTime() {
  try { const d = await api("/api/app/clock"); TIME.pp = { ...d, skew: d.epoch * 1000 - Date.now() }; } catch { /* shown as unknown */ }
  await Promise.all(SERVERS.map(async s => {
    try { const d = await api(`/api/clock?s=${encodeURIComponent(s.id)}`); TIME.srv[s.id] = { ...d, skew: d.epoch * 1000 - Date.now() }; } catch { TIME.srv[s.id] = null; }
  }));
  renderTime();
}
function renderTime() {
  const p = TIME.pp, now = Date.now();
  const differ = SERVERS.filter(s => TIME.srv[s.id] && p && TIME.srv[s.id].z !== p.z);
  const first = SERVERS[0] ? esc(SERVERS[0].name) : "a server";
  $("#timeRows").innerHTML = (p ? `<div class="trow pp"><span><b>Pi Pilot</b><small>${p.container ? "The container's" : "This computer's"} clock: ${esc(p.tz || "time zone not set")}, ${tOff(p.z)}${p.container ? ". Set with TZ in docker-compose.yml." : "."}</small></span>
      <span class="tclock"><b data-tick="pp">${tFmt(now + p.skew, p.tz, p.z)}</b>${tZone(p)}</span></div>` : "")
    + SERVERS.map(s => { const c = TIME.srv[s.id];
      return `<div class="trow"><span><b>${esc(s.name)}</b><small>${c ? `${esc(c.tz || "Time zone not set")}, ${tOff(c.z)} · ${p ? tDiff(c.z, p.z) : ""}${c.ntp ? "" : " · not synced with internet time"}` : "Can't read its clock right now"}</small></span>
      <span class="tclock">${c ? `<b data-tick="${esc(s.id)}">${tFmt(now + c.skew, c.tz, c.z)}</b>${tZone(c)}` : "<b>--:--</b>"}</span></div>`; }).join("")
    + `<div class="trow"><span><b>Schedules Run By</b><small>${schedBy() === "server"
        ? `Each server's own clock: Auto-Update at 03:00 on ${first} means 03:00 on ${first}. Backups and the weekly report too.`
        : "Pi Pilot's clock for every server: 03:00 is 03:00 on Pi Pilot, whatever the server's own time."}</small></span>
      <span class="tabs" id="timeBy"><button type="button" data-by="server" class="${schedBy() === "server" ? "on" : ""}">Each Server's Clock</button><button type="button" data-by="pp" class="${schedBy() === "pp" ? "on" : ""}">Pi Pilot's Clock</button></span></div>`
    + (differ.length && p ? `<div class="mailfoot"><span class="mailnote warn"><svg class="ico"><use href="#i-alert"/></svg><span>Pi Pilot runs on ${esc(tAbbr(p))}; ${esc(differ.map(s => s.name).join(", "))} ${differ.length > 1 ? "are" : "is"} on another zone. Pi Pilot's own logs use ${esc(tAbbr(p))}: set <code>TZ</code> in docker-compose.yml (for example <code>Asia/Kolkata</code>) to match yours.</span></span></div>` : "");
}
setInterval(() => {
  const box = $("#timeRows");
  if (!box || !box.offsetParent) return;
  const now = Date.now();
  $$("#timeRows [data-tick]").forEach(b => { const k = b.dataset.tick, c = k === "pp" ? TIME.pp : TIME.srv[k]; if (c) b.textContent = tFmt(now + c.skew, c.tz, c.z); });
}, 1000);
$("#timeRows").addEventListener("click", async e => {
  const b = e.target.closest("[data-by]"); if (!b || b.dataset.by === schedBy()) return;
  try { SETTINGS = await api("/api/app/settings", { sched_clock: b.dataset.by }); renderTime(); if (typeof renderNotify === "function" && NOTE) renderNotify();
    toast(b.dataset.by === "server" ? "Schedules now go by each server's own clock" : "Schedules now go by Pi Pilot's clock", "ok"); }
  catch (err) { toast(err.message, "bad"); }
});

function alForm(box = "#alertRows", weekly = true) {
  const alerts = {};
  $$(`${box} .alrow[data-kind]`).forEach(r => {
    const k = r.dataset.kind;
    alerts[k] = { on: $("[data-al-on]", r).getAttribute("aria-checked") === "true", email: $('[data-al-ch="email"]', r).classList.contains("on"),
      tg: $('[data-al-ch="tg"]', r).classList.contains("on"), servers: NOTE.alerts[k].servers };
  });
  return weekly ? { alerts, weekly: { day: $("#alertRows").dataset.day, at: $("#alAt").value.trim() } } : { alerts };
}
async function alClick(e) {
  const row = e.target.closest(".alrow[data-kind]"), k = row?.dataset.kind;
  const ch = e.target.closest("[data-al-ch]");
  if (ch) {
    if (ch.classList.contains("off")) return toast(ch.dataset.tip, "warn");
    ch.classList.toggle("on"); return;
  }
  const on = e.target.closest("[data-al-on]");
  if (on) { const v = on.getAttribute("aria-checked") !== "true"; on.setAttribute("aria-checked", v); row.classList.toggle("is-off", !v); return; }
  if (e.target.closest("[data-al-srv]")) {
    const cur = NOTE.alerts[k].servers || SERVERS.map(s => s.id);
    const name = AL_KINDS.find(x => x[0] === k)[1];
    gdlg({ title: name, ok: "Done", html: `<p>Which servers send this alert. New servers are included only while every server is on.</p>${srvPick(cur, "Servers")}`,
      run: async b => { const ids = picked(b); NOTE.alerts[k].servers = ids.length === SERVERS.length ? null : ids; $("[data-al-srv]", row).textContent = srvLabel(NOTE.alerts[k].servers); } });
    return;
  }
  if (e.target.closest("#alDay")) { e.stopPropagation(); pick($("#alDay"), DAYS, $("#alertRows").dataset.day, v => { $("#alertRows").dataset.day = v; $("#alDay").textContent = DAYS.find(d => d[0] === v)[1]; }); return; }
  if (e.target.closest("#alNow")) {
    e.stopPropagation();       // or the page's click-elsewhere handler closes the list as it opens
    if (!SERVERS.length) return toast("Add a server first", "warn");
    rowMenu($("#alNow"), SERVERS.map(s => [s.id, s.name, "i-server"]), async id => {
      toast("Sending the weekly report…");
      try { const d = await api(`/api/alerts/weekly/now?s=${encodeURIComponent(id)}`, {}); toast(d.notes.join(" · ") || "Sent", "ok"); } catch (err) { toast(err.message, "bad"); }
    });
    return;
  }
  const save = e.target.closest("#alSave, #ctAlSave");
  if (save) {
    const ct = save.id === "ctAlSave"; save.disabled = true;
    try { NOTE = await api("/api/app/notify", alForm(ct ? "#ctAlertRows" : "#alertRows", !ct)); renderNotify(); toast(ct ? "Container notifications saved" : "Alerts saved", "ok"); }
    catch (err) { toast(err.message, "bad"); } finally { save.disabled = false; }
  }
}
$("#alertRows").addEventListener("click", alClick);
$("#ctAlertRows").addEventListener("click", alClick);
const tgForm = () => ({ token: $("#tgToken").value.trim(), chat: $("#tgChat").value.trim(), chat_name: $("#tgChat").dataset.name || "" });
$("#tgChat").addEventListener("input", () => { delete $("#tgChat").dataset.name; });
$("#tgFind").onclick = async () => {
  const b = $("#tgFind"), t = b.textContent; b.disabled = true; b.textContent = "Looking…";
  try {
    const d = await api("/api/app/notify/tg/chats", { token: $("#tgToken").value.trim() }), box = $("#tgChats");
    if (!d.chats.length) { box.hidden = true; return toast(`No messages yet: send @${d.bot || "your bot"} any message in Telegram, then try again`, "warn"); }
    const use = c => { $("#tgChat").value = c.id; $("#tgChat").dataset.name = c.name; box.hidden = true; toast(`Chat ${c.name} picked: Save to keep it`, "ok"); };
    if (d.chats.length === 1) return use(d.chats[0]);
    box.innerHTML = `<span><b>Pick A Chat</b><small>Chats that messaged @${esc(d.bot)} lately.</small></span><span class="tgpick">${d.chats.map((c, i) => `<button type="button" class="btn sm" data-tgc="${i}">${esc(c.name)} <small>${esc(c.type)}</small></button>`).join("")}</span>`;
    box.hidden = false; box.onclick = e => { const x = e.target.closest("[data-tgc]"); if (x) use(d.chats[+x.dataset.tgc]); };
  } catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; b.textContent = t; }
};
$("#tgSave").onclick = async () => {
  const b = $("#tgSave"); b.disabled = true;
  try { NOTE = await api("/api/app/notify", { tg: tgForm() }); renderNotify(); toast("Telegram settings saved", "ok"); } catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; }
};
$("#tgSample").onclick = async () => {
  const b = $("#tgSample"), t = b.textContent; b.disabled = true; b.textContent = "Sending…";
  try { await api("/api/app/notify/tg/sample", {}); toast("Sample sent: check Telegram", "ok"); }
  catch (e) { toast(e.message, "bad"); }
  b.disabled = false; b.textContent = t;
};

// ===================== Email and Telegram log =====================
const ML_KIND = { autoupdate: "Auto-Update", security: "Security Updates", weekly: "Weekly Report", problems: "Problems", test: "Test" };
const ML = { items: [], ch: "", res: "", open: -1 };
function mlRender() {
  const list = ML.items.filter(x => (!ML.ch || x.ch === ML.ch) && (!ML.res || (ML.res === "ok") === x.ok));
  const n = (ch, res) => ML.items.filter(x => (!ch || x.ch === ch) && (!res || (res === "ok") === x.ok)).length;
  const tab = (k, v, label, c) => `<button data-ml-${k}="${v}" class="${ML[k] === v ? "on" : ""}">${label}<span class="mlc">${c}</span></button>`;
  $("#gBody .mlbar").innerHTML = `<div class="tabs">${tab("ch", "", "All", n("", ML.res))}${tab("ch", "email", "Email", n("email", ML.res))}${tab("ch", "tg", "Telegram", n("tg", ML.res))}</div>
    <div class="tabs">${tab("res", "", "All", n(ML.ch, ""))}${tab("res", "ok", "Sent", n(ML.ch, "ok"))}${tab("res", "bad", "Failed", n(ML.ch, "bad"))}</div>`;
  $("#gBody .mllist").innerHTML = list.length ? list.map(x => {
    const i = ML.items.indexOf(x), open = ML.open === i;
    return `<div class="mlrow${open ? " open" : ""}" data-ml-row="${i}">
      <span class="mlres ${x.ok ? "ok" : "bad"}">${ico(x.ok ? "check" : "alert")}${x.ok ? "Sent" : "Failed"}</span>
      <span class="mlmain"><b>${esc(x.subject || "(no title)")}</b><small>${ico(x.ch === "tg" ? "send" : "mail")}${x.ch === "tg" ? "Telegram" : "Email"}${x.server ? " · " + esc(x.server) : ""}${x.kind ? " · " + esc(ML_KIND[x.kind] || x.kind) : ""}</small></span>
      <span class="mlwhen">${esc(fmtWhen(x.t))}</span>${ico("chev")}
      ${open ? `<div class="mlbody">${x.error ? `<p class="mlerr">${esc(x.error)}</p>` : ""}<pre>${esc(x.body || "")}</pre></div>` : ""}</div>`;
  }).join("") : `<p class="muted mlempty">Nothing here yet.</p>`;
}
const fmtWhen = t => { const d = new Date(t * 1000), now = new Date(), y = new Date(now - 864e5);
  const hm = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === now.toDateString() ? `Today ${hm}` : d.toDateString() === y.toDateString() ? `Yesterday ${hm}` : `${d.toLocaleDateString([], { day: "numeric", month: "short" })} ${hm}`; };
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-msglog]"); if (!b) return;
  let d; try { d = await api("/api/app/notify/log"); } catch (err) { return toast(err.message, "bad"); }
  Object.assign(ML, { items: d.items, ch: b.dataset.msglog === "all" ? "" : b.dataset.msglog, res: "", open: -1 });
  gdlg({ title: "Email And Telegram Log", ok: "", cancel: "Close", wide: true,
    html: `<p>Every message Pi Pilot sent or tried to send, newest first. Kept for ${d.keep_days} days, up to ${d.keep_max.toLocaleString()} messages. Click one to read it.</p>
      <div class="mlbar"></div><div class="mllist"></div>` });
  $("#gDialog").classList.add("mailwide");
  mlRender();
});
$("#gBody").addEventListener("click", e => {
  const c = e.target.closest("[data-ml-ch]"), r = e.target.closest("[data-ml-res]"), row = e.target.closest("[data-ml-row]");
  if (c) ML.ch = c.dataset.mlCh; else if (r) ML.res = r.dataset.mlRes;
  else if (row && !e.target.closest(".mlbody")) { const i = +row.dataset.mlRow; ML.open = ML.open === i ? -1 : i; }
  else return;
  mlRender();
});

$("#tgTest").onclick = async () => {
  const b = $("#tgTest"), t = b.textContent; b.disabled = true; b.textContent = "Sending…";
  try { await api("/api/app/notify/tg/test", tgForm()); toast("Test message sent: check Telegram", "ok"); } catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; b.textContent = t; }
};
$("#tgRemove").onclick = async () => {
  if (!await gdlg({ title: "Remove Telegram?", html: "<p>The bot token and chat are forgotten. Alerts keep going by email where that's switched on.</p>", ok: "Remove", cls: "btn danger" })) return;
  try { NOTE = await api("/api/app/notify", { tg: { remove: true } }); renderNotify(); toast("Telegram removed", "ok"); } catch (e) { toast(e.message, "bad"); }
};

// ===================== Add Server =====================
const ADD = { busy: false, job: null, fp: "", es: null };
// ---------- fwknop (Single Packet Authorization) ----------
// One block for Add Server and for a server's fwknop… dialog. Keys never come back from the server:
// when they're saved already the fields stay blank, and blank means "keep the saved keys".
function spaBlock(cfg, saved) {
  const c = { port: 62201, proto: "udp", allow: "source", wait_ms: 1000, ...(cfg || {}) };
  const fixed = !["source", "auto"].includes(c.allow);
  const tab = (grp, v, label, on) => `<button type="button" data-${grp}="${v}" class="${on ? "on" : ""}">${label}</button>`;
  const keyPh = saved ? "Saved · leave blank to keep" : "Paste or read from the QR";
  return `<div class="adv spa" data-spa-root>
    <div class="advhead"><span><b>fwknop</b><small>A signed packet opens SSH before every connect.</small></span><button type="button" class="switch" role="switch" aria-checked="${!!cfg?.on}" data-spa-sw aria-label="fwknop"></button></div>
    <div class="advbody" data-spa-body ${cfg?.on ? "" : "hidden"}>
      <div class="spaqr"><label class="btn sm filebtn">${ico("qr")}Read QR Image…<input type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/bmp" data-spa-file hidden></label><span>Or paste a QR picture or the client settings anywhere in this box</span></div>
      <p class="spamsg" data-spa-msg hidden></p>
      <label class="field"><span>Key <small class="muted">KEY_BASE64</small></span><input class="search plainin mono" type="password" data-spa="key" autocomplete="off" spellcheck="false" placeholder="${keyPh}"></label>
      <label class="field"><span>HMAC Key <small class="muted">HMAC_KEY_BASE64</small></span><input class="search plainin mono" type="password" data-spa="hmac" autocomplete="off" spellcheck="false" placeholder="${keyPh}"></label>
      <div class="spagrid">
        <label class="field"><span>Port</span><input class="search plainin mono" data-spa="port" value="${esc(c.port)}" inputmode="numeric"></label>
        <div class="field"><span>Protocol</span><div class="tabs" data-spa-tabs="proto">${tab("v", "udp", "UDP", c.proto !== "tcp")}${tab("v", "tcp", "TCP", c.proto === "tcp")}</div></div>
        <label class="field"><span>Then Wait <small class="muted">ms</small></span><input class="search plainin mono" data-spa="wait_ms" value="${esc(c.wait_ms)}" inputmode="numeric"></label>
        <label class="field" data-tip="The port fwknopd opens. Blank means the SSH port; set it when a router forwards another port to SSH."><span>Opens Port</span><input class="search plainin mono" data-spa="open" value="${c.open ? esc(c.open) : ""}" placeholder="SSH" inputmode="numeric"></label>
      </div>
      <div class="field"><span>Open SSH For</span><div class="tabs" data-spa-tabs="allow">${tab("v", "source", "Packet Source", c.allow === "source")}${tab("v", "auto", "This App's Address", c.allow === "auto")}${tab("v", "ip", "Fixed Address", fixed)}</div></div>
      <input class="search plainin mono" data-spa="ip" placeholder="e.g. 203.0.113.7" value="${fixed ? esc(c.allow) : ""}" ${fixed ? "" : "hidden"}>
      <p class="hint">${ico("lock")}<span>Keys are kept with Pi Pilot in an owner-only file, never shown again. <b>Packet Source</b> suits servers on the internet; <b>This App's Address</b> suits your home network.</span></p>
    </div></div>`;
}
function readSpa(root) {
  const r = $("[data-spa-root]", root), v = k => ($(`[data-spa="${k}"]`, r)?.value || "").trim();
  const tabv = g => $(`[data-spa-tabs="${g}"] .on`, r)?.dataset.v;
  const allow = tabv("allow");
  return { on: $("[data-spa-sw]", r).getAttribute("aria-checked") === "true", key: v("key"), hmac: v("hmac"),
    port: +v("port") || 62201, proto: tabv("proto") || "udp", allow: allow === "ip" ? v("ip") : allow, wait_ms: +v("wait_ms") || 1000, open: v("open") };
}
// Client settings as the fwknop tools write them: "KEY_BASE64: …", a .fwknoprc stanza, or Fwknop2's QR text.
function parseSpaText(t) {
  const out = {}, pats = { key: /\bKEY_BASE64\s*[:=]?\s*([A-Za-z0-9+/=]+)/i, hmac: /\bHMAC_KEY_BASE64\s*[:=]?\s*([A-Za-z0-9+/=]+)/i,
    port: /\bSPA_SERVER_PORT\s*[:=]?\s*(\d{1,5})/i, proto: /\bSPA_SERVER_PROTO\s*[:=]?\s*(udp|tcp)/i, ip: /\bALLOW_IP\s*[:=]?\s*((?:\d{1,3}\.){3}\d{1,3})/i, open: /\bACCESS\s*[:=]?\s*tcp\/(\d{1,5})/i };
  // KEY_BASE64 also matches inside HMAC_KEY_BASE64, so take the key only from a match that isn't preceded by HMAC_
  const km = [...t.matchAll(/(^|[^A-Z_])KEY_BASE64\s*[:=]?\s*([A-Za-z0-9+/=]+)/gi)][0]; if (km) out.key = km[2];
  for (const [k, re] of Object.entries(pats)) { if (k === "key") continue; const m = t.match(re); if (m) out[k] = k === "proto" ? m[1].toLowerCase() : m[1]; }
  return out;
}
let jsqrLoading = null;
function loadJsQR() {
  if (window.jsQR) return Promise.resolve(window.jsQR);
  return jsqrLoading ||= new Promise((ok, bad) => { const sc = document.createElement("script"); sc.src = "/vendor/jsqr.js"; sc.onload = () => ok(window.jsQR); sc.onerror = () => { jsqrLoading = null; bad(new Error("Couldn't load the QR reader")); }; document.head.appendChild(sc); });
}
async function qrFromImage(file) {
  if (!/^image\/(png|jpeg|webp|gif|bmp)$/.test(file.type)) throw new Error("Choose a PNG, JPEG, WebP, GIF or BMP picture");
  if (file.size > 12 * 1048576) throw new Error("That picture is over 12 MB");
  const [jsQR, bmp] = await Promise.all([loadJsQR(), createImageBitmap(file).catch(() => { throw new Error("That file isn't a picture this browser can read"); })]);
  if (bmp.width * bmp.height > 60e6) throw new Error("That picture is too large");
  for (const max of [1600, 900, 2400]) {   // a few sizes: small QR codes in big screenshots need more pixels
    const k = Math.min(1, max / Math.max(bmp.width, bmp.height)), w = Math.round(bmp.width * k), h = Math.round(bmp.height * k);
    const cv = document.createElement("canvas"); cv.width = w; cv.height = h;
    const cx = cv.getContext("2d", { willReadFrequently: true }); cx.fillStyle = "#fff"; cx.fillRect(0, 0, w, h); cx.drawImage(bmp, 0, 0, w, h);
    const r = jsQR(cx.getImageData(0, 0, w, h).data, w, h, { inversionAttempts: "attemptBoth" });
    if (r?.data) return r.data;
  }
  throw new Error("No QR code found in that picture");
}
function wireSpa(root) {
  const r = $("[data-spa-root]", root), msg = $("[data-spa-msg]", r);
  const say = (t, cls) => { msg.textContent = t; msg.className = "spamsg " + (cls || ""); msg.hidden = !t; };
  $("[data-spa-sw]", r).onclick = e => { const v = e.currentTarget.getAttribute("aria-checked") !== "true"; e.currentTarget.setAttribute("aria-checked", v); $("[data-spa-body]", r).hidden = !v; };
  $$("[data-spa-tabs]", r).forEach(g => g.addEventListener("click", e => { const b = e.target.closest("[data-v]"); if (!b) return; $$("[data-v]", g).forEach(x => x.classList.toggle("on", x === b)); if (g.dataset.spaTabs === "allow") { $('[data-spa="ip"]', r).hidden = b.dataset.v !== "ip"; if (b.dataset.v === "ip") $('[data-spa="ip"]', r).focus(); } }));
  const fill = (text, from) => {
    const d = parseSpaText(text || "");
    if (!d.key && !d.hmac) { say(`${from} has no fwknop keys in it (looked for KEY_BASE64 and HMAC_KEY_BASE64).`, "bad"); return; }
    if (d.key) $('[data-spa="key"]', r).value = d.key;
    if (d.hmac) $('[data-spa="hmac"]', r).value = d.hmac;
    if (d.port) $('[data-spa="port"]', r).value = d.port;
    if (d.open) $('[data-spa="open"]', r).value = d.open;
    if (d.proto) $(`[data-spa-tabs="proto"] [data-v="${d.proto}"]`, r).click();
    if (d.ip) { $(`[data-spa-tabs="allow"] [data-v="ip"]`, r).click(); $('[data-spa="ip"]', r).value = d.ip; }
    const got = [d.key && "Key", d.hmac && "HMAC Key", d.port && "Port", d.proto && "Protocol", d.open && "Opens Port", d.ip && "Address"].filter(Boolean);
    say(`Filled from ${from}: ${got.join(", ")}.${d.hmac ? "" : " No HMAC key in it: enter that too."}`, d.hmac ? "ok" : "warn");
  };
  const fromImage = async f => { say("Reading the QR code…"); try { fill(await qrFromImage(f), "the QR code"); } catch (e) { say(e.message, "bad"); } };
  $("[data-spa-file]", r).onchange = e => { const f = e.target.files[0]; e.target.value = ""; if (f) fromImage(f); };
  r.addEventListener("paste", e => {
    const items = [...(e.clipboardData?.items || [])], img = items.find(i => i.kind === "file" && i.type.startsWith("image/"));
    if (img) { e.preventDefault(); fromImage(img.getAsFile()); return; }
    const t = e.clipboardData?.getData("text") || "";
    if (/KEY_BASE64/i.test(t)) { e.preventDefault(); fill(t, "the pasted settings"); }
  });
}
// With a server: the same window edits its connection (address, port, user, sign-in, fwknop).
// Nothing is saved until the new details pass the same checks as adding a server.
function openAdd(srv = null) {
  if (ME.role !== "admin") return;
  const f = $("#addScrim form"); f.reset(); ADD.edit = srv;
  const first = srv ? "keep" : "password";
  $('#authTabs [data-auth="keep"]').hidden = !srv;
  $$("#authTabs button").forEach(b => b.classList.toggle("on", b.dataset.auth === first));
  $$("[data-authpane]").forEach(p => p.classList.toggle("on", p.dataset.authpane === first));
  $("#addTitle").textContent = srv ? `Edit Connection · ${srv.name}` : "Add A Server";
  $("#addLead").textContent = srv ? "Change how Pi Pilot reaches this server. Its history and settings stay. Nothing is saved until the new details pass the test." : "Signs in over SSH. Nothing is installed on the server.";
  $("#btnAdd").textContent = srv ? "Save Changes" : "Add Server";
  if (srv) {
    f.elements.name.value = srv.name; f.elements.host.value = srv.host; f.elements.port.value = srv.port || 22; f.elements.user.value = srv.user;
    $("#keepText").textContent = srv.auth === "key" ? "Signs in with the private key you gave it." : "Signs in with Pi Pilot's own key.";
  }
  $("#spaAdd").innerHTML = spaBlock(srv ? srv.spa_cfg : null, !!(srv && srv.spa)); wireSpa($("#spaAdd"));
  $("#addErr").hidden = true; ADD.fp = ""; ADD.ran = false; setBusy(false); idleTest();
  $("#addScrim").classList.add("on"); setTimeout(() => $("#addScrim input[name=name]").focus(), 30);
}
// The test panel is always there, so running a test fills it in instead of growing the window.
function idleTest() { if (ADD.ran) return; $("#testState").textContent = "Not Tested Yet"; $("#testState").className = ""; drawSteps(addBody(), {}); }
function closeAdd() { if (ADD.es) ADD.es.close(); $("#addScrim").classList.remove("on"); }
$("#addScrim").addEventListener("click", e => { if (e.target.closest("[data-close]") && !ADD.busy) closeAdd(); });
$("#authTabs").addEventListener("click", e => { const b = e.target.closest("[data-auth]"); if (!b) return; $$("#authTabs button").forEach(x => x.classList.toggle("on", x === b)); $$("[data-authpane]").forEach(p => p.classList.toggle("on", p.dataset.authpane === b.dataset.auth)); });
$("#keyFile").addEventListener("change", e => {
  const f = e.target.files[0]; if (!f) return;
  if (f.size > 16384) { toast("That file is too big to be a private key", "bad"); return; }
  const r = new FileReader(); r.onload = () => { $("#addScrim textarea[name=key]").value = r.result; }; r.readAsText(f); e.target.value = "";
});
// any change to what was tested means the next Add checks the identity afresh
// changing any detail after a test clears its result: it no longer applies
function staleTest() { if (ADD.busy) return; ADD.ran = false; $("#addErr").hidden = true; idleTest(); }
$("#addScrim form").addEventListener("input", e => { if (["host", "port"].includes(e.target.name)) ADD.fp = ""; staleTest(); });
$("#addScrim form").addEventListener("click", e => { if (e.target.closest("[data-auth], [data-spa-sw], [data-spa-tabs] button")) setTimeout(staleTest); });
function addBody() {
  const f = $("#addScrim form"), v = Object.fromEntries(new FormData(f));
  const auth = $("#authTabs .on").dataset.auth;
  return { sid: ADD.edit ? ADD.edit.id : undefined, name: v.name, host: v.host, port: +v.port || 22, user: v.user, auth,
    password: auth === "password" ? v.password : "", key: auth === "key" ? v.key : "", passphrase: auth === "key" ? v.passphrase : "",
    spa: readSpa($("#spaAdd")), expect_fp: ADD.fp };
}
function setBusy(on) { ADD.busy = on; $("#btnTest").disabled = on; $("#btnAdd").disabled = on; $$("#addScrim input, #addScrim textarea").forEach(i => (i.disabled = on)); }
const STEP_TEXT = b => ({ knock: b.spa?.on ? "Send the fwknop packet" : "fwknop", connect: `Reach ${b.host} port ${b.port}`, host: "Check the server's identity", signin: `Sign in as ${b.user}`,
  key: b.auth === "password" ? "Add Pi Pilot's key, forget the password" : b.auth === "keep" ? "Keep the current key" : "Use your key", detect: "Find what's there" });
function drawSteps(b, steps) {
  // only checks that apply get a segment: no fwknop step when it's off, no key step when the current key is kept
  const t = STEP_TEXT(b), st = k => (steps || {})[k] || { state: "wait" };
  const keys = Object.keys(t).filter(k => !(k === "knock" && !b.spa?.on) && !(k === "key" && b.auth === "keep"));
  $("#tsteps").innerHTML = keys.map(k => `<i class="${st(k).state}" data-tip="${esc(t[k])}${st(k).text ? " · " + esc(st(k).text) : ""}"></i>`).join("");
  const done = keys.filter(k => ["ok", "warn", "skip", "fail"].includes(st(k).state)).length, cur = keys.find(k => st(k).state === "run");
  const warn = keys.find(k => st(k).state === "warn");
  ADD.warn = warn ? st(warn).text || t[warn] : "";
  $("#testCount").textContent = ADD.ran ? `${done} / ${keys.length}` : "";
  if (cur) { $("#testState").textContent = t[cur] + "…"; $("#testState").className = ""; }
}
async function runAdd(save) {
  const b = addBody();
  $("#addErr").hidden = true;
  if (!b.host.trim() || !b.user.trim()) { $("#addErr").textContent = "Enter the address and the user name."; $("#addErr").hidden = false; return; }
  setBusy(true); ADD.ran = true;
  if (innerWidth < 980) requestAnimationFrame(() => { const t = $("#testBox"), c = t.closest(".addsrv"); if (c) c.scrollTo({ top: c.scrollTop + t.getBoundingClientRect().bottom - c.getBoundingClientRect().bottom + 8, behavior: "smooth" }); }); $("#testTitle").textContent = save ? (b.sid ? "Saving" : "Adding") : "Connection Test"; $("#testState").textContent = save ? (b.sid ? "Saving…" : "Adding…") : "Testing…"; drawSteps(b, {});
  let job;
  try { job = (await api(save ? "/api/app/servers" : "/api/app/servers/test", b)).job; }
  catch (e) { setBusy(false); $("#testState").textContent = "Didn't work"; if (e.message !== "Cancelled: no code entered") { $("#addErr").textContent = e.message; $("#addErr").hidden = false; } return; }
  await new Promise(res => {
    const es = ADD.es = new EventSource(`/api/app/jobs/${encodeURIComponent(job)}`);
    addEventListener("pagehide", () => es.close(), { once: true });
    const upd = p => { if (p && p.steps) drawSteps(b, p.steps); if (p && p.fp) ADD.fp = p.fp; };
    es.addEventListener("info", m => upd(JSON.parse(m.data).progress));
    es.addEventListener("progress", m => upd(JSON.parse(m.data)));
    es.addEventListener("done", m => {
      es.close(); ADD.es = null; const d = JSON.parse(m.data); upd(d.progress); setBusy(false);
      if (d.state === "ok") {
        $("#testState").textContent = save ? (b.sid ? "Saved" : "Added") : ADD.warn ? `Works · ${ADD.warn}` : (b.sid ? "All good · ready to save" : "All good · ready to add");
        $("#testState").className = ADD.warn ? "warn" : "ok"; $("#testState").dataset.tip = $("#testState").textContent;
        if (save && b.sid) { closeAdd(); toast(`${b.name || b.host}: new connection details saved. Reconnecting.`, "ok"); refreshServers(); }
        else if (save) { closeAdd(); toast(`${b.name || b.host} added. Watching starts now.`, "ok"); refreshServers().then(() => { if (d.result && d.result.id) openTab(d.result.id); }); }
      } else { $("#testState").textContent = "Didn't work"; $("#addErr").textContent = d.error || "Failed"; $("#addErr").hidden = false; }
      res();
    });
    es.onerror = () => { if (es.readyState === 2) { setBusy(false); res(); } };
  });
}
$("#btnTest").addEventListener("click", () => runAdd(false));
$("#addScrim form").addEventListener("submit", e => { e.preventDefault(); runAdd(true); });

// ===================== start =====================
(async () => {
  try { ME = await api("/api/auth/state"); } catch { return; }
  if (ME.stage !== "full") { location.href = "/login"; return; }
  document.body.classList.toggle("admin", ME.role === "admin");
  document.body.classList.toggle("ro", ME.role !== "admin");
  const letter = (ME.user || "?")[0].toUpperCase();
  $("#whoAv").textContent = letter; $("#mAv").textContent = letter;
  $("#whoAv").style.background = $("#mAv").style.background = avColor(ME.user);
  $("#mName").textContent = ME.user; $("#mRole").textContent = ME.role === "admin" ? "Admin" : "Read Only";
  $("#whoBtn").dataset.tip = `${ME.user} · ${ME.role === "admin" ? "Admin" : "Read Only"}`;
  syncTheme();
  try { SETTINGS = await api("/api/app/settings"); } catch { /* defaults */ }
  await refreshServers();
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem("pp-tabs") || "{}"); } catch { /* none */ }
  const want = SETTINGS.reopen_tabs !== false ? (saved.tabs || []).filter(id => id === "settings" || byId(id)) : [];
  want.forEach(id => { if (!TABS.includes(id)) TABS.push(id); });
  let here = null; try { here = sessionStorage.getItem("pp-active"); } catch { /* private */ }
  if (here && (here === "settings" || byId(here)) && !want.includes(here)) want.push(here);   // a refresh always comes back to this tab
  if (here && want.includes(here) && !TABS.includes(here)) TABS.push(here);
  const first = (here && want.includes(here) && here) || (want.includes(saved.active) && saved.active) || want[0] || (SERVERS[0] && SERVERS[0].id) || (ME.role === "admin" ? "settings" : "welcome");
  if (!SERVERS.length && ME.role === "admin") openTab("welcome"); else openTab(first);
  setInterval(refreshServers, 5000);
})();

// Recovery codes after turning two-step sign-in on from My Account (shown once)
function showRecovery(codes) {
  gdlg({ title: "Save Your Recovery Codes", ok: "Done", cancel: "",
    html: `<p>Each code signs you in once if you lose your phone. They're shown only now.</p><div class="rcgrid">${codes.map(c => `<code>${esc(c)}</code>`).join("")}</div>
      <div class="btns" style="margin-top:12px"><button class="btn sm" id="rcCopyAll">Copy All</button></div>` });
  $("#rcCopyAll").onclick = async () => { (await copyText(codes.join("\n"))) ? toast("Copied", "ok") : toast("Couldn't copy: select them and press Ctrl+C", "bad"); };
}

// ===================== Email =====================
let MAIL = {};
const mailSec = () => $("#mSec button.on")?.dataset.msec || "starttls";
function renderMail() {
  $("#mHost").value = MAIL.host || ""; $("#mPort").value = MAIL.port || 587;
  $$("#mSec button").forEach(x => x.classList.toggle("on", x.dataset.msec === (MAIL.sec || "starttls")));
  $("#mUser").value = MAIL.user || ""; $("#mPass").value = "";
  $("#mPass").placeholder = MAIL.has_pass ? "Saved · type to change" : "App password";
  $("#mFromName").value = MAIL.from_name || "Pi Pilot"; $("#mFrom").value = MAIL.from_addr || ""; $("#mTo").value = (MAIL.to || []).join(", "); $("#mUrl").value = MAIL.url || "";
  $("#mailAside").textContent = MAIL.host ? `Set Up · ${MAIL.host}` : "Not Set Up";
}
async function loadMail() { try { MAIL = await api("/api/app/smtp"); renderMail(); } catch (e) { toast(e.message, "bad"); } }
const mailForm = () => ({ host: $("#mHost").value.trim(), port: +$("#mPort").value, sec: mailSec(), user: $("#mUser").value.trim(), password: $("#mPass").value,
  from_name: $("#mFromName").value.trim(), from_addr: $("#mFrom").value.trim(), to: $("#mTo").value, url: $("#mUrl").value.trim() });
$$("#mSec button").forEach(b => b.onclick = () => { $$("#mSec button").forEach(x => x.classList.toggle("on", x === b)); $("#mPort").value = { starttls: 587, ssl: 465, none: 25 }[b.dataset.msec]; });
$("#mSave").onclick = async () => {
  const b = $("#mSave"); b.disabled = true;
  try { MAIL = await api("/api/app/smtp", mailForm()); renderMail(); toast("Email settings saved", "ok"); } catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; }
};
$("#mTest").onclick = async () => {
  const b = $("#mTest"), t = b.innerHTML; b.disabled = true; b.textContent = "Sending…";
  try { const d = await api("/api/app/smtp/test", mailForm()); toast(`Test email sent to ${d.to.join(", ")}`, "ok"); } catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; b.innerHTML = t; }
};
$("#mPreview").onclick = async () => {
  let d; try { d = await api("/api/app/smtp/preview"); } catch (e) { return toast(e.message, "bad"); }
  gdlg({ title: "Update Email Preview", ok: "", cancel: "Close", wide: true, html: `<div class="mailprev"><div class="mailmeta"><span><b>From</b>${esc($("#mFromName").value || "Pi Pilot")} &lt;${esc($("#mFrom").value || "pi-pilot@example.com")}&gt;</span><span><b>Subject</b>Pi Pilot · Example Server: 1 updated, 1 rolled back, 1 waiting</span></div><iframe id="mailFrame" title="Email preview" sandbox="allow-same-origin"></iframe></div>` });
  $("#gDialog").classList.add("mailwide"); $("#mailFrame").srcdoc = d.html;
};
