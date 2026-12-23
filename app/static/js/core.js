"use strict";
// Shared helpers for every screen: API calls, live stream, dialogs, menus, notifications, jobs.
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const pad = n => String(n).padStart(2, "0");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ico = (id, cls = "ico") => `<svg class="${cls}"><use href="#i-${id}"/></svg>`;
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const last = a => a[a.length - 1];
const sleep = ms => new Promise(r => setTimeout(r, ms));

const HAS = { docker: false };
let INFO = {};

// ===================== formatting =====================
const fmt = {
  bytes(n, d = 1) {
    if (n == null || isNaN(n)) return "–";
    const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0; n = +n;
    while (Math.abs(n) >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n.toFixed(0) : n.toFixed(n >= 100 ? 0 : d)) + " " + u[i];
  },
  rate(bps) { return bps == null ? "–" : fmt.bytes(bps) + "/s"; },
  mbit(bps) { return bps == null ? "–" : (bps * 8 / 1e6).toFixed(bps * 8 / 1e6 >= 10 ? 0 : 1) + " Mbit/s"; },
  dur(s) {
    if (s == null || isNaN(s) || s < 0) return "–";
    s = Math.floor(s);
    if (s < 60) return s + " s";
    if (s < 3600) return Math.floor(s / 60) + " m";
    if (s < 86400) return Math.floor(s / 3600) + " h " + Math.floor(s % 3600 / 60) + " m";
    return Math.floor(s / 86400) + " d " + Math.floor(s % 86400 / 3600) + " h";
  },
  ago(ts) { if (!ts) return "Never"; const s = Date.now() / 1000 - ts; return s < 45 ? "Just Now" : s < 3600 ? Math.round(s / 60) + " min ago" : s < 86400 ? Math.round(s / 3600) + " h ago" : Math.round(s / 86400) + " days ago"; },
  clock(ts) { const d = new Date(ts * 1000); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; },
  hms(ts) { const d = ts ? new Date(ts * 1000) : new Date(); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; },
  when(ts) {
    if (!ts) return "–";
    const d = new Date(ts * 1000), now = new Date(), day = 86400000;
    const d0 = new Date(d.getFullYear(), d.getMonth(), d.getDate()), n0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const diff = Math.round((d0 - n0) / day), t = fmt.clock(ts);
    if (diff === 0) return "Today " + t;
    if (diff === -1) return "Yesterday " + t;
    if (diff === 1) return "Tomorrow " + t;
    if (diff > 1 && diff < 7) return d.toLocaleDateString(undefined, { weekday: "short" }) + " " + t;
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${t}`;
  },
  date(ts) { const d = new Date(ts * 1000); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; },
  num(n, d = 0) { return n == null || isNaN(n) ? "–" : (+n).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }); },
  title(s) { return String(s || "").replace(/\b[a-z]/g, c => c.toUpperCase()); },
};

// ===================== API =====================
// This page shows one server; the server's id travels with every request (?s=), so links and live streams work too.
const SID = new URLSearchParams(location.search).get("s") || "";
const FRAMED = window.top !== window;
// ---------- where you were: a page refresh comes back to the same screen, sub-tab and selection (this browser tab only) ----------
const UIKEY = "pp-ui:" + SID;
const UI = (() => { try { return JSON.parse(sessionStorage.getItem(UIKEY) || "{}"); } catch { return {}; } })();
function remember(k, v) { if (UI[k] === v) return; UI[k] = v; try { sessionStorage.setItem(UIKEY, JSON.stringify(UI)); } catch { /* private mode */ } }
// Every row of sub-tabs (Grouped / Flat, Logs / Details, Available / Installed...) is remembered by its id and position.
document.addEventListener("click", e => { const b = e.target.closest(".tabs[id] > button"); if (b) remember("tab:" + b.parentElement.id, [...b.parentElement.children].indexOf(b)); });
function restoreTabs() {
  Object.entries(UI).forEach(([k, i]) => {
    if (!k.startsWith("tab:")) return;
    const b = document.getElementById(k.slice(4))?.children[i];
    if (b && !b.classList.contains("on") && !b.disabled) b.click();
  });
}
function sUrl(path) {
  if (!SID || !path.startsWith("/api/") || path.startsWith("/api/auth/") || path.startsWith("/api/app/")) return path;
  return path + (path.includes("?") ? "&" : "?") + "s=" + encodeURIComponent(SID);
}
function toLogin() { (FRAMED ? window.top : window).location.href = "/login"; }
// Not Pi Pilot's answer: a tunnel or proxy in between (e.g. Cloudflare while its container restarts) sent its own page
const gateErr = s => `Lost the connection to Pi Pilot for a moment: something in between answered instead (${s}). If you just updated or restarted the tunnel container, wait a few seconds and reload.`;
async function api(path, body, method, retried) {
  const opt = { method: method || (body === undefined ? "GET" : "POST"), credentials: "same-origin", headers: { "X-PiPilot": "1" } };
  if (opt.method !== "GET") { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body ?? {}); }
  let r;
  const lt = opt.method === "GET" && ltTrack(path);
  try { r = await fetch(sUrl(path), opt); } catch (e) { if (lt) ltDone(lt, null); throw new Error("Can't reach Pi Pilot. Check the network."); }
  let data = null;
  const txt = await r.text();
  if (lt) ltDone(lt, r);
  try { data = txt ? JSON.parse(txt) : {}; } catch { data = { error: gateErr(r.status) }; }
  if (r.status === 401) {
    // the riskiest changes ask for a fresh code from the authenticator app, then go ahead
    if (data.need_code && !retried) { if (await askCode()) return api(path, body, method, true); const e = new Error("Cancelled: no code entered"); e.status = 401; throw e; }
    toLogin(); throw new Error("Signed out");
  }
  if (!r.ok) { const e = new Error(data.error || `Request failed (${r.status})`); e.status = r.status; throw e; }
  return data;
}
// Load times (App Settings > Servers > Show Load Times, admins only): how long a screen took to load, timed from
// opening it until the requests it started have all answered. Each answer carries the server's own breakdown
// (Server-Timing): time its SSH commands ran, time spent waiting for a free SSH place, and connecting.
// Only requests started in the screen's first moment count (its first load), not the refreshes it repeats later.
const LT = { on: false, screen: "", t0: 0, open: 0, pending: 0, reqs: [], timer: 0, cap: 0, n: 0 };
function ltBegin(screen) {
  if (!LT.on) return;
  clearTimeout(LT.timer); clearTimeout(LT.cap);
  Object.assign(LT, { screen, t0: performance.now(), open: performance.now() + 400, pending: 0, reqs: [], n: LT.n + 1 });
  const b = $("#ltB"); b.className = "ltb busy"; $("#ltT").textContent = "…"; b.dataset.tip = "Loading " + (TITLES[screen] || screen) + "…";
  LT.timer = setTimeout(ltFinish, 700);                 // nothing asked for in that moment: it showed what it had
  LT.cap = setTimeout(() => ltFinish(true), 60000);      // never left spinning by a request that doesn't come back
}
function ltTrack(path) {
  if (!LT.on || !LT.screen || path.startsWith("/api/app/") || path.startsWith("/api/auth/")) return null;
  const now = performance.now();
  if (now > LT.open) return null;       // a refresh or a later follow-up, not part of opening the screen
  LT.pending++; clearTimeout(LT.timer);
  return { path: path.split("?")[0], t: now, n: LT.n };
}
function ltDone(h, r) {
  if (h.n !== LT.n || !LT.screen) return;   // another screen opened since, or this one already finished
  const st = {};
  for (const part of (r?.headers.get("Server-Timing") || "").split(",")) {
    const m = part.trim().match(/^(\w+);dur=([\d.]+)/); if (m) st[m[1]] = +m[2];
  }
  LT.reqs.push({ path: h.path, ms: performance.now() - h.t, end: performance.now(), status: r ? r.status : 0, ...st });
  if (--LT.pending <= 0) { LT.pending = 0; clearTimeout(LT.timer); LT.timer = setTimeout(ltFinish, 150); }
}
function ltFmt(ms) { return ms < 1000 ? Math.round(ms) + " ms" : (ms / 1000).toFixed(ms < 10000 ? 1 : 0) + " s"; }
function ltFinish(capped) {
  if (!LT.screen) return;
  clearTimeout(LT.timer); clearTimeout(LT.cap);
  const b = $("#ltB"), name = TITLES[LT.screen] || LT.screen;
  if (!LT.reqs.length && !LT.pending) {
    b.className = "ltb ok"; $("#ltT").textContent = "Instant"; b.dataset.tip = `${name}: shown from what was already here, nothing to fetch`;
    LT.screen = ""; return;
  }
  const end = capped ? performance.now() : Math.max(...LT.reqs.map(x => x.end));
  const total = end - LT.t0, failed = LT.reqs.filter(x => x.status === 0 || x.status >= 400).length;
  b.className = "ltb " + (capped || total >= 4000 ? "bad" : total >= 1500 ? "warn" : "ok");
  $("#ltT").textContent = (capped ? "> " : "") + ltFmt(total);
  const lines = [...LT.reqs].sort((a, c) => c.ms - a.ms).slice(0, 5).map(x => {
    const queued = x.total != null ? Math.max(0, x.ms - x.total) : 0;
    const bits = [x.ssh != null ? `SSH ${ltFmt(x.ssh)}${x.cmds > 1 ? ` (${x.cmds} commands)` : ""}` : "", x.wait >= 50 ? "waiting for SSH " + ltFmt(x.wait) : "",
      x.connect >= 50 ? "connecting " + ltFmt(x.connect) : "", queued >= 300 ? "queued in browser " + ltFmt(queued) : "", x.status >= 400 || x.status === 0 ? "failed" : ""].filter(Boolean);
    return `• ${x.path.replace("/api/", "")}: ${ltFmt(x.ms)}${bits.length ? " · " + bits.join(", ") : ""}`;
  });
  b.dataset.tip = `${name} loaded in ${capped ? "over " : ""}${ltFmt(total)}: ${LT.reqs.length} request${LT.reqs.length === 1 ? "" : "s"}` +
    `${LT.pending ? `, ${LT.pending} still running` : ""}${failed ? `, ${failed} failed` : ""}.\n` + lines.join("\n");
  api("/api/app/loadtimes/screen", { server: SID, screen: LT.screen, ms: Math.round(total), requests: LT.reqs.length }).catch(() => {});
  LT.screen = "";
}
// Called at start and by App Settings when the switch changes.
window.ltSet = on => { LT.on = !!on; $("#ltB").hidden = !LT.on; if (LT.on && current) go(current, { reload: true }); };
// A fresh code before a risky change. Its own small dialog, so it can sit over another one.
function askCode() {
  let el = document.getElementById("codeScrim");
  if (!el) {
    el = document.createElement("div"); el.className = "scrim codescrim"; el.id = "codeScrim";
    el.innerHTML = `<div class="dialog codeask" role="dialog" aria-modal="true" aria-labelledby="caTitle"><h3 id="caTitle">Enter Your Code</h3>
      <p>This change needs a fresh code from your authenticator app.</p>
      <div class="otp"><input inputmode="numeric" autocomplete="one-time-code">${"<input inputmode=\"numeric\" autocomplete=\"off\">".repeat(2)}<i></i>${"<input inputmode=\"numeric\" autocomplete=\"off\">".repeat(3)}</div>
      <p class="derr bad" hidden></p>
      <div class="btns"><span style="flex:1"></span><button class="btn" data-cc>Cancel</button><button class="btn primary" data-cok>Continue</button></div></div>`;
    document.body.appendChild(el);
    otpBoxes($(".otp", el), () => $("[data-cok]", el).click());
  }
  return new Promise(res => {
    const ins = $$(".otp input", el), err = $(".derr", el), ok = $("[data-cok]", el);
    ins.forEach(i => (i.value = "")); err.hidden = true; ok.disabled = false; ok.textContent = "Continue";
    el.classList.add("on"); setTimeout(() => ins[0].focus(), 30);
    const done = v => { el.classList.remove("on"); ok.onclick = null; $("[data-cc]", el).onclick = null; res(v); };
    $("[data-cc]", el).onclick = () => done(false);
    ok.onclick = async () => {
      const code = ins.map(i => i.value).join("");
      if (code.length !== 6) { err.textContent = "Enter all 6 digits."; err.hidden = false; return; }
      ok.disabled = true; ok.textContent = "Checking…";
      try { await api("/api/auth/stepup", { code }, "POST", true); done(true); }
      catch (e) { err.textContent = e.message; err.hidden = false; ok.disabled = false; ok.textContent = "Continue"; ins.forEach(i => (i.value = "")); ins[0].focus(); }
    };
  });
}
// Six one-digit boxes: typing moves on, Backspace moves back, a pasted code fills them all.
function otpBoxes(box, onFull) {
  const ins = $$("input", box);
  ins.forEach((inp, i) => {
    inp.addEventListener("input", () => { const d = inp.value.replace(/\D/g, ""); if (d.length > 1) { const at = d.length >= ins.length ? 0 : i; [...d.slice(0, ins.length - at)].forEach((c, j) => (ins[at + j].value = c)); (ins[Math.min(at + d.length, ins.length - 1)]).focus(); } else { inp.value = d; if (d && ins[i + 1]) ins[i + 1].focus(); } if (onFull && ins.every(x => x.value)) onFull(); });
    inp.addEventListener("keydown", e => { if (e.key === "Backspace" && !inp.value && ins[i - 1]) ins[i - 1].focus(); if (e.key === "Enter" && onFull) onFull(); });
    inp.addEventListener("paste", e => { e.preventDefault(); const d = (e.clipboardData.getData("text") || "").replace(/\D/g, "").slice(0, ins.length); ins.forEach((x, j) => (x.value = d[j] || "")); ins[Math.min(d.length, ins.length - 1)].focus(); if (onFull && d.length === ins.length) onFull(); });
  });
}
// Runs an action and shows a toast for the result. Returns the data, or null when it failed.
async function act(path, body, okMsg) {
  try { const d = await api(path, body ?? {}); if (okMsg) toast(okMsg, "ok"); return d; }
  catch (e) { toast(e.message, "bad"); return null; }
}
// Over plain http a browser opens at most 6 connections to one address, shared by every tab and frame of it, and each
// open stream holds one. So: every stream is tracked and closed the moment the page goes away (a refresh then gets a
// connection straight away), and a server tab that isn't in front closes its live streams until it is shown again.
const STREAMS = new Set();
addEventListener("pagehide", () => { STREAMS.forEach(es => es.close()); STREAMS.clear(); });
function stream(path, handlers) {
  const es = new EventSource(sUrl(path));
  STREAMS.add(es);
  const close = es.close.bind(es);
  es.close = () => { STREAMS.delete(es); close(); };
  for (const [ev, fn] of Object.entries(handlers)) {
    if (ev === "error" || ev === "open") continue;
    es.addEventListener(ev, m => { let d; try { d = JSON.parse(m.data); } catch { d = m.data; } fn(d); });
  }
  if (handlers.error) es.onerror = handlers.error;
  if (handlers.open) es.onopen = handlers.open;
  return es;
}

// ===================== tooltip, toast =====================
const tip = $("#tip");
const iconRail = matchMedia("(min-width: 701px) and (max-width: 1100px)");
function showTip(text, x, y) { tip.textContent = text; tip.classList.add("on"); const w = tip.offsetWidth, h = tip.offsetHeight; tip.style.left = Math.min(Math.max(8, x - w / 2), innerWidth - w - 8) + "px"; tip.style.top = (y - h - 10 < 8 ? y + 22 : y - h - 10) + "px"; }
// On touch screens a tap fakes a hover that never ends, so tips would stay up: ignore hovers that come
// from a touch, and hide any tip on the next touch or scroll.
let tipTouchAt = 0;
const tipHide = () => tip.classList.remove("on");
addEventListener("touchstart", () => { tipTouchAt = Date.now(); tipHide(); }, { passive: true, capture: true });
addEventListener("scroll", tipHide, { passive: true, capture: true });
document.addEventListener("mouseover", e => {
  if (Date.now() - tipTouchAt < 1500) return;
  const nv = e.target.closest(".rail .nav");
  if (nv && iconRail.matches) { const r = nv.getBoundingClientRect(); tip.textContent = nv.querySelector(".lbl").textContent; tip.classList.add("on"); tip.style.left = r.right + 8 + "px"; tip.style.top = r.top + (r.height - tip.offsetHeight) / 2 + "px"; return; }
  const el = e.target.closest("[data-tip]"); if (!el || !el.dataset.tip) return; const r = el.getBoundingClientRect(); showTip(el.dataset.tip, r.left + r.width / 2, r.top);
});
document.addEventListener("mouseout", e => { if (e.target.closest("[data-tip], .rail .nav")) tip.classList.remove("on"); });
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

// ===================== menus =====================
const menu = $("#menu");
let menuPick = null;
function openMenu(html, x, y, onPick) {
  menu.innerHTML = html; menuPick = onPick || null; menu.style.bottom = "auto"; menu.classList.add("on");
  menu.style.left = Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 8)) + "px";
  menu.style.top = Math.max(8, Math.min(y, innerHeight - menu.offsetHeight - 8)) + "px";
  tip.classList.remove("on");
}
let menuFrom = null;     // the drop-down button whose list is open, so clicking it again closes it
function closeMenu() { menu.classList.remove("on"); menuPick = null; if (menuFrom) menuFrom.classList.remove("open"); menuFrom = null; }
// Opens a menu under the button that asked for it, its right edge on the button's. A screen may have redrawn its
// rows (to highlight the picked one) since the click, so find the same button again before measuring it.
function menuAt(btn, html, onPick) {
  if (!btn.isConnected) {
    const a = [...btn.attributes].find(x => x.name.startsWith("data-") && !["data-tip", "data-menu-btn"].includes(x.name));
    const again = a && document.querySelector(`[${a.name}="${CSS.escape(a.value)}"]`);
    if (again) btn = again;
  }
  const r = btn.getBoundingClientRect();
  openMenu(html, r.right, r.bottom + 6, onPick);
  const w = menu.offsetWidth, h = menu.offsetHeight;
  menu.style.left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8)) + "px";
  if (r.bottom + 6 + h > innerHeight - 8) menu.style.top = Math.max(8, r.top - h - 6) + "px";   // no room below: open upwards
}
menu.addEventListener("click", e => {
  const b = e.target.closest("button[data-v]"); if (!b || b.disabled) return;
  const fn = menuPick; closeMenu(); if (fn) fn(b.dataset.v, b);
});
document.addEventListener("click", e => { if (!e.target.closest("#menu") && !e.target.closest("[data-menu-btn]")) closeMenu(); });
// The browser's own right-click menu is never shown; text fields keep it for copy and paste.
document.addEventListener("contextmenu", e => {
  if (e.target.closest("input, textarea, .xterm")) return;
  e.preventDefault();
  const con = e.target.closest(".console, pre");
  if (con) openMenu(`<button data-v="copy">Copy Selected Text<kbd>Ctrl+C</kbd></button><button data-v="all">Copy All Lines</button>`, e.clientX, e.clientY, v => {
    const text = v === "all" ? con.innerText : String(getSelection());
    copyText(text).then(ok => toast(ok ? "Copied" : "Couldn't copy: select the text and press Ctrl+C", ok ? "" : "bad"));
  });
});
// Search boxes wrapped in .sclr get a clear button that shows while there's text; clearing runs the search again.
document.addEventListener("input", e => { const x = e.target.closest?.(".sclr")?.querySelector(".sclr-x"); if (x) x.hidden = !e.target.value; }, true);
document.addEventListener("click", e => {
  const x = e.target.closest?.(".sclr-x"); if (!x) return;
  e.stopPropagation(); e.preventDefault();
  const inp = x.parentElement.querySelector("input"); inp.value = ""; x.hidden = true;
  inp.dispatchEvent(new Event("input", { bubbles: true })); inp.focus();
}, true);
// A custom drop-down: a button that opens a list in the app's own menu.
function pick(btn, items, value, onChange, opts = {}) {
  const lab = v => (items.find(i => i.v === v) || {}).label ?? v ?? "Choose…";
  btn.classList.add("select"); btn.setAttribute("data-menu-btn", "");
  btn.innerHTML = `<span>${esc(lab(value))}</span>${ico("chev")}`;
  btn.onclick = e => {
    e.stopPropagation();
    if (menuFrom === btn && menu.classList.contains("on")) { closeMenu(); return; }
    const r = btn.getBoundingClientRect();
    const list = q => items.filter(i => !q || i.label.toLowerCase().includes(q) || (i.sub || "").toLowerCase().includes(q)).slice(0, opts.max || 400)
      .map(i => `<button data-v="${esc(i.v)}" class="${i.v === value ? "chosen" : ""}">${esc(i.label)}${i.sub ? `<kbd>${esc(i.sub)}</kbd>` : ""}</button>`).join("");
    openMenu(`${opts.search ? `<span class="sclr"><input class="search menusearch" placeholder="Search"><button class="sclr-x" type="button" aria-label="Clear Search" hidden><svg class="ico"><use href="#i-x"/></svg></button></span>` : ""}<div class="mlist">${list("")}</div>`, r.left, r.bottom + 4, v => { value = v; btn.querySelector("span").textContent = lab(v); onChange(v); });
    menu.style.minWidth = r.width + "px";
    // Stay attached to the button: below it when the list fits there, otherwise above it, held by its bottom
    // edge so the list shrinking while you search doesn't leave it floating away from the button.
    const ml0 = $(".mlist", menu), extra = menu.offsetHeight - ml0.offsetHeight;
    const below = innerHeight - r.bottom - 12, above = r.top - 12, up = menu.offsetHeight > below && above > below;
    ml0.style.maxHeight = Math.max(120, Math.min(360, (up ? above : below) - extra)) + "px";
    if (up) { menu.style.top = "auto"; menu.style.bottom = (innerHeight - r.top + 4) + "px"; }
    else menu.style.top = (r.bottom + 4) + "px";
    if (menuFrom) menuFrom.classList.remove("open");
    menuFrom = btn; btn.classList.add("open");
    const s = $(".menusearch", menu);
    if (s) { s.focus(); s.oninput = () => { $(".mlist", menu).innerHTML = list(s.value.trim().toLowerCase()); }; s.onclick = ev => ev.stopPropagation(); }
    const ch = $(".chosen", menu), ml = ch?.closest(".mlist") || menu;
    if (ch) ml.scrollTop += ch.getBoundingClientRect().top - ml.getBoundingClientRect().top - (ml.clientHeight - ch.offsetHeight) / 2;
  };
  return { get value() { return value; } };
}

// ===================== dialogs =====================
// dlg() shows the app's own dialog. With run(), OK waits for it and shows any error inside the dialog.
let dlgResolve = null, dlgRun = null;
function dlg({ title, html = "", ok = "OK", cls = "btn primary", cancel = "Cancel", run = null, wide = false }) {
  if (dlgResolve) dlgResolve(false);
  $("#dTitle").textContent = title; $("#dBody").innerHTML = html + `<p class="derr bad" hidden></p>`;
  $("#dOk").textContent = ok; $("#dOk").className = cls; $("#dOk").hidden = !ok; $("#dOk").disabled = false;
  $("#dCancel").textContent = cancel || "Close"; $("#dialog").classList.toggle("wide", wide); $("#dialog").classList.remove("compact", "tiny");
  const ack = $("#dBody [data-ack]"); if (ack) { $("#dOk").disabled = true; ack.onchange = () => { $("#dOk").disabled = !ack.checked; }; }
  $("#scrim").classList.add("on");
  dlgRun = run;
  setTimeout(() => ($("#dBody input:not([type=checkbox]):not([type=radio]), #dBody textarea") || $("#dCancel")).focus(), 30);
  return new Promise(res => { dlgResolve = res; });
}
const DLG_KEEP = Symbol("keep");   // returned by a dialog's run(): it drew a next step, so stay open
function dlgClose(v) { $("#scrim").classList.remove("on"); const r = dlgResolve; dlgResolve = null; dlgRun = null; if (r) r(v); }
$("#dCancel").onclick = () => dlgClose(false);
$("#dOk").onclick = async () => {
  if (!dlgRun) return dlgClose(true);
  const b = $("#dOk"), err = $("#dBody .derr"), label = b.textContent;
  b.disabled = true; b.textContent = "Working…"; err.hidden = true;
  try { const v = await dlgRun($("#dBody")); if (v === DLG_KEEP) return; dlgClose(v === undefined ? true : v); }
  catch (e) { err.textContent = e.message; err.hidden = false; b.disabled = false; b.textContent = label; }
};
$("#scrim").addEventListener("pointerdown", e => { if (e.target.id === "scrim" && !dlgRun) dlgClose(false); });
$("#dBody").addEventListener("keydown", e => { if (e.key === "Enter" && e.target.matches("input:not([type=checkbox])") && !$("#dOk").disabled) $("#dOk").click(); });
const confirmDo = (title, html, ok, cls, run) => dlg({ title, html, ok, cls: cls || "btn primary", run });
// Change the open dialog in place (after a scan, say); false when it was closed meanwhile.
function dlgUpdate({ html, ok, cls = "btn primary", cancel, run = null }) {
  if (!dlgResolve) return false;
  if (html != null) $("#dBody").innerHTML = html + `<p class="derr bad" hidden></p>`;
  $("#dOk").textContent = ok || ""; $("#dOk").className = cls; $("#dOk").hidden = !ok; $("#dOk").disabled = false;
  if (cancel) $("#dCancel").textContent = cancel;
  dlgRun = run;
  return true;
}

// ===================== navigation =====================
const NAV = [
  ["Monitor", [["processes", "Processes", "list"], ["performance", "Performance", "activity"], ["containers", "Containers", "box", "docker"], ["services", "Services", "cog"]]],
  ["Network", [["routing", "Network And Routing", "route"], ["firewall", "Firewall", "shield"]]],
  ["Manage", [["health", "Health Check", "heart"], ["updates", "Updates And Software", "download"], ["startup", "Startup", "power"], ["tasks", "Scheduled Tasks", "clock"], ["storage", "Storage", "drive"], ["backup", "Backup And Restore", "archive"], ["users", "Users And Logins", "user"]]],
  ["System", [["hardware", "Hardware", "chip"], ["overclock", "Overclock", "gauge", "vcgencmd"], ["logs", "Logs", "file"], ["system", "System And Power", "sliders"]]],
];
const TITLES = {};
$("#navs").innerHTML = NAV.map(([g, items]) => `<div class="navgroup">${g}</div>` + items.map(([id, label, icon, needs]) => {
  TITLES[id] = label;
  return `<button class="nav" data-view="${id}" ${needs ? `data-needs="${needs}"` : ""}><span class="ni">${ico(icon)}</span><span class="lbl">${label}</span><span class="badge" id="nb-${id}"></span></button>`;
}).join("")).join("");
// A count (grey) or a notification bubble (coloured) next to a screen's name.
function setBadge(id, val, kind, tipText) {
  const el = $("#nb-" + id); if (!el) return;
  if (val == null || val === 0 || val === "") { el.className = "badge"; el.innerHTML = ""; return; }
  el.className = "badge";
  el.innerHTML = kind ? `<span class="bubble ${kind === "bad" ? "bad" : kind === "warn" ? "warn" : ""}" ${tipText ? `data-tip="${esc(tipText)}"` : ""}>${esc(val)}</span>` : `<span class="cnt">${esc(val)}</span>`;
}
const VIEWS = {};
let current = null;
function go(id, opts = {}) {
  if (!VIEWS[id] || (needsMissing($(`.nav[data-view="${id}"]`))) || (document.body.classList.contains("ro") && ["users", "backup"].includes(id))) id = "processes";
  if (current && current !== id) VIEWS[current]?.leave?.();
  const first = current !== id;
  current = id;
  $$(".nav[data-view]").forEach(x => x.classList.toggle("on", x.dataset.view === id));
  $$(".view").forEach(v => v.classList.toggle("on", v.id === id));
  $("#viewTitle").textContent = TITLES[id];
  $("#topSub").textContent = "";
  if (location.hash !== "#" + id) history.replaceState(null, "", "#" + id);
  remember("view", id);
  document.body.classList.remove("navopen");
  closeMenu();
  if (first || opts.reload) { ltBegin(id); VIEWS[id]?.enter?.(); }
}
function needsMissing(el) { const n = el?.dataset.needs; return n && !HAS[n]; }
// Called by the band above when this server's tab is put in front (true) or behind another one (false).
// Behind: the live readings and the screen's own streams and timers stop; in front again: they start where they were.
let PP_SHOWN = true;
window.ppShown = on => {
  if (on === PP_SHOWN) return;
  PP_SHOWN = on;
  if (!on) { LIVE.es?.close(); LIVE.es = null; if (current) VIEWS[current]?.leave?.(); return; }
  liveStart(); if (current) VIEWS[current]?.enter?.();
};
$("#navs").addEventListener("click", e => { const b = e.target.closest(".nav[data-view]"); if (b) go(b.dataset.view); });
$("#hamb").onclick = () => document.body.classList.toggle("navopen");
$("#railScrim").onclick = () => document.body.classList.remove("navopen");
document.addEventListener("click", e => { const g = e.target.closest("[data-go]"); if (g) go(g.dataset.go); });
// F1 opens Help in the page around this server tab, at this screen
addEventListener("keydown", e => { if (e.key === "F1" && parent !== window) { e.preventDefault(); parent.postMessage("pp-help", location.origin); } });
addEventListener("keydown", e => {
  if (e.key !== "Escape") return;
  document.body.classList.remove("navopen"); closeMenu(); $("#drawer").classList.remove("on");
  if ($("#scrim").classList.contains("on") && !dlgRun) dlgClose(false);
  VIEWS[current]?.escape?.();
});
function applyHas() {
  document.body.classList.toggle("no-docker", !HAS.docker);
  $$("[data-needs]").forEach(el => { el.hidden = !HAS[el.dataset.needs]; });
  if (current && needsMissing($(`.nav[data-view="${current}"]`))) go("processes");
}

// ===================== theme =====================
function setThemeButton() {
  const dark = document.documentElement.dataset.theme === "dark";
  $("#themeBtn").dataset.tip = dark ? "Switch To Light Theme" : "Switch To Dark Theme";
  $("#themeBtn use").setAttribute("href", dark ? "#i-sun" : "#i-moon");
}
$("#themeBtn").onclick = () => {
  const dark = document.documentElement.dataset.theme !== "dark";
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  localStorage.setItem("pp-theme", dark ? "dark" : "light");
  setThemeButton(); tip.classList.remove("on");
  VIEWS[current]?.theme?.();
  document.dispatchEvent(new Event("pp-theme"));
};
setThemeButton();

// ===================== charts =====================
let gid = 0;
function drawSvg(svg, lines, max, opts = {}) {
  if (!svg) return;
  const w = svg.clientWidth || 600, h = svg.clientHeight || 200, min = opts.min || 0, grid = opts.grid !== false;
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
  let s = "<defs>";
  const ids = lines.map(([, c]) => { const id = "gr" + (++gid); s += `<linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${css(c)}" stop-opacity=".22"/><stop offset="1" stop-color="${css(c)}" stop-opacity="0"/></linearGradient>`; return id; });
  s += "</defs>";
  if (grid) { for (let i = 1; i < 10; i++) s += `<line class="gridl" x1="${i * w / 10}" x2="${i * w / 10}" y1="0" y2="${h}"/>`; for (let i = 1; i < 5; i++) s += `<line class="gridl" x1="0" x2="${w}" y1="${i * h / 5}" y2="${i * h / 5}"/>`; }
  const Y = v => h - 3 - (Math.max(min, Math.min(v, max)) - min) / (max - min || 1) * (h - 8);
  if (opts.limit) s += `<line class="limit" x1="0" x2="${w}" y1="${Y(opts.limit)}" y2="${Y(opts.limit)}"/><text class="lbl" x="8" y="${Y(opts.limit) - 6}" fill="${css("--bad")}">${opts.limitText ?? `Throttle Limit ${opts.limit} °C`}</text>`;
  lines.forEach(([data, c, fill], k) => {
    if (!data.length) return;
    const n = opts.n || data.length, off = n - data.length;
    const X = i => ((i + off) / Math.max(1, n - 1) * w).toFixed(1);
    const pts = data.map((v, i) => `${X(i)},${Y(v ?? 0).toFixed(1)}`).join(" ");
    if (fill !== false) s += `<polygon fill="url(#${ids[k]})" points="${X(0)},${h} ${pts} ${w},${h}"/>`;
    s += `<polyline class="ln" stroke="${css(c)}" points="${pts}"/>`;
    if (opts.head !== false) s += `<rect x="${w - 6}" y="${Y(last(data) ?? 0) - 3}" width="6" height="6" fill="${css(c)}"/>`;
  });
  svg.innerHTML = s;
  // remembered for the hover line: which values sit where
  svg._pp = opts.hover === false ? null : { w, h, n: opts.n || Math.max(1, ...lines.map(l => l[0].length)), Y, lines,
    names: opts.names || [], fmt: opts.fmt || (v => (+v).toFixed(1)) };
  if (svg._pp && HOVER.f != null) hoverPaint(svg);
}

// ----- hover: one moment across every graph on the screen -----
// Pointing at a graph picks a moment; every graph on the same screen shows a line there with its values.
const HOVER = { f: null };
function hoverPaint(svg) {
  svg.querySelector(".hov")?.remove();
  const g = svg._pp; if (!g || HOVER.f == null) return;
  const { w, h, n, Y, lines, names, fmt } = g;
  const slot = Math.round(HOVER.f * (n - 1)), x = slot / Math.max(1, n - 1) * w;
  const rows = []; let dots = "";
  lines.forEach(([data, c], k) => {
    const v = data[slot - (n - data.length)]; if (v == null) return;
    dots += `<rect class="hdot" x="${(x - 3.5).toFixed(1)}" y="${(Y(v) - 3.5).toFixed(1)}" width="7" height="7" fill="${css(c)}"/>`;
    rows.push([names[k] || "", fmt(v), c]);
  });
  const secs = (n - 1 - slot) * (LIVE.rate || 1), when = secs ? `${secs} s ago` : "Now";
  const texts = [when, ...rows.map(r => `${r[0]}${r[0] ? " " : ""}${r[1]}`)];
  const bw = Math.max(...texts.map(t => t.length)) * 7 + (rows.length ? 30 : 16), bh = texts.length * 17 + 8;
  const bx = x + 10 + bw > w ? x - 10 - bw : x + 10, by = 6;
  let box = `<rect class="hbox" x="${bx.toFixed(1)}" y="${by}" width="${bw}" height="${bh}"/><text class="htime" x="${(bx + 8).toFixed(1)}" y="${by + 16}">${esc(when)}</text>`;
  rows.forEach((r, i) => {
    const ty = by + 16 + (i + 1) * 17;
    box += `<rect x="${(bx + 8).toFixed(1)}" y="${ty - 9}" width="8" height="8" fill="${css(r[2])}"/><text class="hval" x="${(bx + 22).toFixed(1)}" y="${ty}">${esc(texts[i + 1])}</text>`;
  });
  svg.insertAdjacentHTML("beforeend", `<g class="hov"><line class="hline" x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="0" y2="${h}"/>${dots}${box}</g>`);
}
function hoverAll() { $$(".view.on svg, #term svg").forEach(s => { if (s._pp) hoverPaint(s); }); }
document.addEventListener("pointermove", e => {
  const svg = e.target.closest?.("svg");
  if (svg && svg._pp) {
    const r = svg.getBoundingClientRect();
    HOVER.f = Math.max(0, Math.min(1, (e.clientX - r.left) / (r.width || 1)));
    hoverAll();
  } else if (HOVER.f != null) { HOVER.f = null; hoverAll(); }
});
document.addEventListener("pointerleave", () => { if (HOVER.f != null) { HOVER.f = null; hoverAll(); } });
function spark(data, max, color = "--c-cpu") {
  data = data.length ? data : [0];
  const w = 300, h = 60, pts = data.map((v, i) => `${(i / Math.max(1, data.length - 1) * w).toFixed(1)},${(h - 2 - Math.min(v, max) / max * (h - 6)).toFixed(1)}`).join(" ");
  const id = "sg" + (++gid);
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${css(color)}" stop-opacity=".35"/><stop offset="1" stop-color="${css(color)}" stop-opacity="0"/></linearGradient></defs><polygon points="0,${h} ${pts} ${w},${h}" fill="url(#${id})"/><polyline points="${pts}" fill="none" stroke="${css(color)}" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>`;
}

// ===================== live stream =====================
// One stream of readings from the Pi; screens subscribe with onLive().
const LIVE = { hist: [], last: null, names: { containers: {}, sessions: {} }, cmds: {}, peak: null, es: null, rate: 1, ok: false };
const liveSubs = [];
const onLive = fn => liveSubs.push(fn);
const N = 60;
function liveStart() {
  LIVE.es?.close(); LIVE.es = null;
  if (!LIVE.rate) return;
  LIVE.es = stream(`/api/live?rate=${LIVE.rate}`, {
    hello(d) { LIVE.hist = (d.history || []).slice(-N); LIVE.names = d.names || LIVE.names; LIVE.cmds = d.cmds || {}; LIVE.peak = d.peak; if (d.last) { LIVE.last = d.last; if (!LIVE.hist.length || last(LIVE.hist).t !== d.last.t) LIVE.hist.push(d.last); } setOnline(true); liveSubs.forEach(f => f(LIVE.last, true)); },
    names(d) { LIVE.names = d; },
    sample(s) { LIVE.last = s; LIVE.hist.push(s); if (LIVE.hist.length > N) LIVE.hist.shift(); if (s.temp && (!LIVE.peak || s.temp > LIVE.peak.temp)) LIVE.peak = { ...(LIVE.peak || {}), temp: s.temp }; setOnline(true); liveSubs.forEach(f => f(s, false)); },
    error() { setOnline(false); },
  });
}
$$("#rates button").forEach(b => b.onclick = () => {
  $$("#rates button").forEach(x => x.classList.toggle("on", x === b));
  LIVE.rate = +b.dataset.rate;
  document.body.classList.toggle("paused", !LIVE.rate);
  $("#liveState").textContent = LIVE.rate ? "Live" : "Paused";
  liveStart();
});
const series = key => LIVE.hist.map(s => key(s) ?? 0);

// ===================== connection state =====================
let onlineState = null;
function setOnline(on, text) {
  LIVE.ok = on;
  $("#offline").hidden = on;
  if (!on) $("#offlineText").textContent = text || "Lost the connection to the server. Reconnecting…";
  if (on !== onlineState) { onlineState = on; $("#devDot").className = on ? "" : "off"; $("#devState").textContent = on ? "Connected" : "Reconnecting"; }
}
async function refreshInfo(fresh) {
  try {
    const d = await api("/api/info" + (fresh ? "?fresh=1" : ""));
    INFO = d;
    Object.assign(HAS, d.has || {});
    $("#devName").textContent = d.hostname || "Server";
    $("#devRtt").textContent = d.rtt != null ? `SSH · ${Math.round(d.rtt)} ms` : "";
    $("#devSub").textContent = (d.ip || "").split("/")[0];
    $("#devsel").dataset.tip = `${d.model || ""} · ${d.os || ""}`;
    $("#termRtt").textContent = d.rtt != null ? `● SSH · ${Math.round(d.rtt)} ms` : "● SSH";
    if (!d.connected) setOnline(false, "Can't reach the server over SSH. Retrying…");
    else if (!LIVE.rate) setOnline(true);
    applyHas();
    return d;
  } catch (e) { setOnline(false, e.message); return null; }
}

// ===================== notifications =====================
let NOTES = [];
const sevIcon = { warn: "alert", bad: "alert", ok: "check", info: "bell" };
async function loadNotes() {
  try { const d = await api("/api/notes"); NOTES = d.notes || []; renderNotes(d.unread || 0); } catch { /* shown by the offline banner */ }
}
function renderNotes(unread) {
  $("#bellBubble").textContent = unread > 99 ? "99+" : unread; $("#bellBubble").hidden = !unread;
  $("#notifList").innerHTML = NOTES.length ? NOTES.map(n => `<div class="notif ${n.read ? "" : "unread"}" data-n="${esc(n.id)}" style="--sev:var(--${n.level === "bad" ? "bad" : n.level})">${ico(sevIcon[n.level] || "bell")}<div><b>${esc(n.title)}</b><p>${esc(n.text)}</p><time>${esc(fmt.when(n.at))}</time></div></div>`).join("")
    : `<p class="empty">Nothing new. Pi Pilot posts here when a check finds a problem or a long task finishes.</p>`;
}
$("#bell").onclick = () => $("#drawer").classList.toggle("on");
$("#drawerClose").onclick = () => $("#drawer").classList.remove("on");
$("#markRead").onclick = async () => { await act("/api/notes/read", { all: true }); loadNotes(); };
$("#clearRead").onclick = async () => { await act("/api/notes/clear", {}); loadNotes(); };
$("#notifList").onclick = async e => {
  const el = e.target.closest(".notif"); if (!el) return;
  const n = NOTES.find(x => x.id === el.dataset.n); if (!n) return;
  $("#drawer").classList.remove("on");
  if (!n.read) { await act("/api/notes/read", { id: n.id }); loadNotes(); }
  if (n.view) go(n.view);
};

// ===================== jobs =====================
// Long tasks run on the server; jobBox() follows one and shows its progress and output.
function followJob(id, h) {
  let finished = false;
  const es = stream(`/api/jobs/${encodeURIComponent(id)}`, {
    info: d => h.info?.(d), line: l => h.line?.(l), progress: p => h.progress?.(p),
    done: d => { finished = true; es.close(); h.done?.(d); },
    // The browser retries a dropped stream by itself; a 404 (job gone) closes it for good.
    error: () => { if (!finished && es.readyState === 2) h.lost?.(); },
  });
  return es;
}
function jobBox(el, id, { title, pct, status, onDone, keep = 8, closeable = true } = {}) {
  el.hidden = false;
  let lines = [], prog = {}, info = { title, state: "running" };
  const render = () => {
    const done = info.state !== "running";
    const p = pct ? pct(prog, info) : null;
    const st = status ? status(prog, info) : (prog.stage || "");
    const head = done
      ? `<b>${esc(info.title || title)}: ${info.state === "ok" ? "Finished" : info.state === "cancelled" ? "Cancelled" : "Failed"}</b>${info.error ? `<span class="bad">${esc(info.error)}</span>` : st ? `<span class="num">${esc(st)}</span>` : ""}`
      : `<b>${esc(info.title || title)}</b><span class="num">${p != null ? p.toFixed(0) + "% · " : ""}${esc(st)}</span>`;
    el.innerHTML = `<div class="pull-head">${head}<div class="btns">${!done ? (info.kind === "apt" ? "" : `<button class="btn sm" data-jcancel>Cancel</button>`) : closeable ? `<button class="btn sm" data-jclose>Close</button>` : ""}</div></div>
      <div class="pbar total ${done ? (info.state === "ok" ? "done" : "idle") : p == null ? "busy" : ""}"><i style="width:${done ? 100 : p ?? 30}%"></i></div>
      ${lines.length ? `<div class="console joblog">${lines.slice(-keep).map(l => `<div>${esc(l)}</div>`).join("")}</div>` : ""}`;
    const c = $(".joblog", el); if (c) c.scrollTop = 1e6;
  };
  el.onclick = async e => {
    if (e.target.closest("[data-jclose]")) { el.hidden = true; es?.close(); }
    if (e.target.closest("[data-jcancel]")) await act(`/api/jobs/${id}/cancel`, {});
  };
  render();
  const es = followJob(id, {
    info(d) { info = d; prog = d.progress || {}; lines = d.lines || []; render(); },
    line(l) { lines.push(l); if (lines.length > 300) lines.splice(0, 100); render(); },
    progress(p) { prog = p; render(); },
    done(d) { info = d; prog = d.progress || prog; render(); onDone?.(d); },
    lost() { if (info.state === "running") { info = { ...info, state: "failed", error: "Lost track of this task. It may still be running on the server." }; render(); } },
  });
  return es;
}
// Starts a job with a POST and follows it in a box.
async function runJob(el, path, body, opts) {
  try { const d = await api(path, body ?? {}); jobBox(el, d.job, opts); return d.job; }
  catch (e) { toast(e.message, "bad"); return null; }
}

// ===================== tables on phones =====================
// Each cell gets its column name, so a phone can show rows as stacked label and value lines.
function labelTable(t) {
  const heads = [...t.querySelectorAll("thead th")].map(th => (th.querySelector(".tot") ? th.lastChild.textContent : th.textContent).trim());
  t.querySelectorAll("tbody tr").forEach(tr => [...tr.children].forEach((td, i) => { if (!td.hasAttribute("colspan")) td.dataset.label = heads[i] || ""; }));
}
const tableObs = new MutationObserver(ms => { const seen = new Set(); ms.forEach(m => { const t = m.target.closest?.("table"); if (t && !seen.has(t)) { seen.add(t); labelTable(t); } }); });
function prepTables(root = document) {
  $$("table:not(#procTable):not(#ctTable)", root).forEach(t => { if (t.classList.contains("cards")) return; t.classList.add("cards"); labelTable(t); const tb = t.tBodies[0]; if (tb) tableObs.observe(tb, { childList: true }); });
}
new MutationObserver(() => prepTables($("#updPanel"))).observe($("#updPanel"), { childList: true });

// Small helpers used by several screens.
const stOk = t => `<span class="st ok">${esc(t)}</span>`;
const stWarn = t => `<span class="st warn">${esc(t)}</span>`;
const stOff = t => `<span class="st off">${esc(t)}</span>`;
const ledger = rows => rows.filter(Boolean).map(([k, v, cls, tipText]) => `<div><dt ${tipText ? `data-tip="${esc(tipText)}"` : ""}>${esc(k)}</dt><dd class="text ${cls || ""}">${v}</dd></div>`).join("");
const emptyRow = (cols, text) => `<tr><td colspan="${cols}" class="muted empty">${esc(text)}</td></tr>`;
function sw(on, attrs = "") { return `<button class="switch" role="switch" aria-checked="${!!on}" ${attrs}></button>`; }
async function load(el, fn) { try { return await fn(); } catch (e) { if (el) el.innerHTML = `<p class="loaderr bad">${esc(e.message)}</p>`; else toast(e.message, "bad"); return null; } }
$$("input").forEach(i => { i.autocomplete = "off"; i.spellcheck = false; });

/* ---------- header alignment: side-by-side panels share one header line ---------- */
// In every row of panels (.split, .proc-wrap) the first header of each panel on the same
// line gets the tallest one's height, so the dividing rules always line up at any width,
// however the header text wraps.
const HEAD_SEL = ":scope > .ph, :scope > .proc-tools, :scope > .ph.dhead";
function alignHeads() {
  $$(".split, .proc-wrap").forEach(row => {
    if (!row.offsetParent) return;
    const heads = [...row.children].map(p => p.querySelector(HEAD_SEL)).filter(Boolean);
    heads.forEach(h => (h.style.minHeight = ""));
    if (heads.length < 2) return;
    const lines = {};
    heads.forEach(h => { const top = Math.round(h.getBoundingClientRect().top); (lines[top] = lines[top] || []).push(h); });
    Object.values(lines).forEach(g => {
      if (g.length < 2) return;
      const tall = Math.max(...g.map(h => h.getBoundingClientRect().height));
      g.forEach(h => (h.style.minHeight = tall + "px"));
    });
  });
}
let alignPending = 0;
function queueAlign() { if (!alignPending) alignPending = requestAnimationFrame(() => { alignPending = 0; alignHeads(); }); }
addEventListener("resize", queueAlign);
new MutationObserver(queueAlign).observe($("main"), { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "hidden"] });
