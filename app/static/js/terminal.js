"use strict";
// The terminal dock: real shells over Pi Pilot's SSH connection, drawn with xterm.js.
const TM = { list: [], active: -1, ctrl: false, alt: false, popout: new URLSearchParams(location.search).get("term") };
const XT_THEME = { background: "#0b0e14", foreground: "#d5dae3", cursor: "#d5dae3", cursorAccent: "#0b0e14", selectionBackground: "rgba(96,165,250,.35)",
  black: "#1b1f27", red: "#f87171", green: "#4ade80", yellow: "#fbbf24", blue: "#60a5fa", magenta: "#c084fc", cyan: "#22d3ee", white: "#d5dae3",
  brightBlack: "#7d8696", brightRed: "#fca5a5", brightGreen: "#86efac", brightYellow: "#fde68a", brightBlue: "#93c5fd", brightMagenta: "#d8b4fe", brightCyan: "#67e8f9", brightWhite: "#ffffff" };
const isPhone = () => matchMedia("(max-width: 700px)").matches;

function makeTerm(s) {
  const el = document.createElement("div");
  el.className = "xthost"; el.hidden = true;
  $("#termScreen").appendChild(el);
  const term = new Terminal({ fontFamily: '"Cascadia Mono", "Cascadia Code", Consolas, monospace', fontSize: isPhone() ? 12 : 13, lineHeight: 1.2, cursorBlink: true, scrollback: 5000, theme: XT_THEME, allowProposedApi: false, macOptionIsMeta: true });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(el);
  Object.assign(s, { term, fit, el, sendQ: "", sending: false, ended: false });
  // Keys typed in the terminal go to the Pi; Ctrl and Alt from the phone key row apply to the next key.
  term.onData(d => {
    if (TM.ctrl && d.length === 1) { const c = d.toUpperCase().charCodeAt(0); if (c >= 64 && c <= 95) d = String.fromCharCode(c - 64); setMod("ctrl", false); }
    if (TM.alt && d.length === 1) { d = "\x1b" + d; setMod("alt", false); }
    termSend(s, d);
  });
  term.onResize(({ cols, rows }) => { if (!s.ended) api(`/api/term/${s.id}/resize`, { cols, rows }).catch(() => {}); if (TM.list[TM.active] === s) showSize(); });
  term.attachCustomKeyEventHandler(e => {
    if (e.type !== "keydown") return true;
    // Ctrl+Shift+C, or Ctrl+C while text is selected (as in Windows Terminal), copies; plain Ctrl+C still interrupts
    if (e.ctrlKey && e.code === "KeyC" && (e.shiftKey || term.hasSelection())) {
      e.preventDefault(); const t = term.getSelection();
      if (t) copyText(t).then(ok => { if (ok) { term.clearSelection(); toast("Copied"); } else toast("The browser blocked copying here", "bad"); });
      return false;
    }
    // Ctrl+Shift+V: let the browser paste into the terminal itself, which needs no clipboard permission and works on http://
    if (e.ctrlKey && e.shiftKey && e.code === "KeyV") return false;
    if (e.ctrlKey && e.shiftKey && e.code === "KeyT") { newSession("pi"); return false; }
    return true;
  });
  el.addEventListener("contextmenu", e => {
    e.preventDefault(); e.stopPropagation();
    openMenu(`<button data-v="copy" ${term.hasSelection() ? "" : "disabled"}>Copy<kbd>Ctrl+Shift+C</kbd></button><button data-v="paste">Paste<kbd>Ctrl+Shift+V</kbd></button><hr><button data-v="all">Select All</button><button data-v="clear">Clear Screen</button>`, e.clientX, e.clientY, v => {
      if (v === "copy") copyText(term.getSelection()).then(ok => ok ? toast("Copied") : toast("The browser blocked copying here", "bad"));
      else if (v === "paste") {
        if (navigator.clipboard?.readText && window.isSecureContext) navigator.clipboard.readText().then(t => t && term.paste(t), () => toast("The browser blocked reading the clipboard. Use Ctrl+Shift+V.", "bad"));
        else toast("This browser only allows pasting with the keyboard here: press Ctrl+Shift+V", "warn");
      }
      else if (v === "all") term.selectAll();
      else term.clear();
      term.focus();
    });
  });
  attach(s);
}
// Output arrives numbered by byte offset. If the stream drops (network blip, laptop asleep), it reconnects asking
// only for what came after the last byte shown, so nothing is printed twice.
function attach(s) {
  s.es?.close(); clearTimeout(s.retryT);
  s.off ??= -1;
  s.es = stream(`/api/term/${s.id}/out${s.off >= 0 ? `?from=${s.off}` : ""}`, {
    open: () => { s.tries = 0; },
    data: m => {
      if (typeof m !== "object" || m === null) return;
      if (m.reset) s.term.reset();
      const bin = atob(m.d), u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
      s.term.write(u); s.off = m.o;
    },
    end: () => { s.es?.close(); s.ended = true; s.term.write(`\r\n\x1b[90m[Session ended. Close the tab, or press Enter to ${s.kind === "container" ? "pick a shell again" : "start a new one"}.]\x1b[0m\r\n`); renderTabs(); },
    error: () => {
      if (s.ended) return;
      s.es?.close();      // don't let the browser reconnect on its own: it would ask for everything again
      s.tries = (s.tries || 0) + 1;
      if (s.tries > 6) { s.ended = true; s.term.write("\r\n\x1b[90m[Lost the session.]\x1b[0m\r\n"); renderTabs(); return; }
      s.retryT = setTimeout(() => { if (!s.ended) attach(s); }, Math.min(1000 * s.tries, 5000));
    },
  });
}
// Input is sent in order, batching whatever was typed while the last request was on its way.
async function termSend(s, d) {
  if (s.ended) { if (d === "\r") { closeSession(TM.list.indexOf(s), true); if (s.kind === "container") pickShell(s.name); else newSession(s.kind, s.name); } return; }
  s.sendQ += d;
  if (s.sending) return;
  s.sending = true;
  while (s.sendQ) {
    const chunk = s.sendQ.slice(0, 60000); s.sendQ = s.sendQ.slice(chunk.length);
    try { await api(`/api/term/${s.id}/in`, { data: chunk }); } catch (e) { s.sendQ = ""; if (e.status === 404) { s.ended = true; renderTabs(); } else toast(e.message, "bad"); }
  }
  s.sending = false;
}
function renderTabs() {
  $("#termTabs").innerHTML = TM.list.map((s, i) => `<button class="ttab ${i === TM.active ? "on" : ""} ${s.ended ? "ended" : ""}" data-ti="${i}"><span class="dot ${s.kind === "root" ? "root" : ""}"></span>${s.kind === "container" ? ico("box") : ico("terminal")}${esc(s.title)}<span class="tx" data-tclose="${i}" aria-label="Close session">×</span></button>`).join("");
}
function showSize() { const s = TM.list[TM.active]; $("#termSize").textContent = s ? `${s.term.cols} × ${s.term.rows}` : ""; }
function activate(i) {
  TM.active = i;
  TM.list.forEach((s, k) => { s.el.hidden = k !== i; });
  renderTabs();
  const s = TM.list[i]; if (!s) return;
  requestAnimationFrame(() => { try { s.fit.fit(); } catch { /* hidden */ } showSize(); s.term.focus(); });
}
function sizeGuess() {
  const r = $("#termScreen").getBoundingClientRect();
  return { cols: Math.max(40, Math.floor((r.width - 20) / 7.8)) || 100, rows: Math.max(10, Math.floor((r.height - 10) / 17)) || 30 };
}
async function newSession(kind, name, opts = {}) {
  showDock();
  try {
    const d = await api("/api/term", { kind: kind === "ct" ? "container" : kind, name, ...opts, ...sizeGuess() });
    const s = { id: d.id, kind: d.kind, title: d.title, name, opts };
    makeTerm(s); TM.list.push(s); activate(TM.list.length - 1);
  } catch (e) { toast(e.message, "bad"); if (!TM.list.length) hideDock(); }
}
function closeSession(i, quiet) {
  const s = TM.list[i]; if (!s) return;
  s.es?.close(); clearTimeout(s.retryT); if (!s.ended) api(`/api/term/${s.id}/close`, {}).catch(() => {});
  s.term.dispose(); s.el.remove(); TM.list.splice(i, 1);
  if (!TM.list.length) { if (!quiet) hideDock(); TM.active = -1; renderTabs(); termRestoreBtn(); return; }
  activate(Math.min(TM.active, TM.list.length - 1));
}
// Opened on the Containers screen, the dock takes the space of the log panel below the list,
// unless its height was dragged by hand.
function coverLog() {
  if (TM.userH || isPhone() || $("#term").classList.contains("max")) return;
  const lp = $("#ctLog")?.closest(".panel");
  if (!lp || !lp.offsetParent) return;
  const r = lp.getBoundingClientRect(); if (r.height < 80) return;
  $("#term").style.setProperty("--th", Math.max(220, Math.min(innerHeight - 140, Math.round(innerHeight - r.top))) + "px");
  document.body.classList.add("term-cover");   // the log panel steps aside while the shell is open
}
function termRestoreBtn() {
  const b = $("#termRestore"); if (!b) return;
  b.hidden = !($("#term").hidden && TM.list.length && !TM.popout);
  $("#termRestoreN").textContent = TM.list.length;
  b.dataset.tip = `Show Terminal · ${TM.list.length} session${TM.list.length === 1 ? "" : "s"} running`;
}
function showDock() { if ($("#term").hidden) coverLog(); $("#term").hidden = false; document.body.classList.add("termopen"); termRestoreBtn(); requestAnimationFrame(() => { const s = TM.list[TM.active]; if (s) { try { s.fit.fit(); } catch { /* */ } s.term.focus(); } }); }
function hideDock() { $("#term").hidden = true; $("#term").classList.remove("max"); document.body.classList.remove("termopen", "term-cover"); termRestoreBtn(); }
// Opens the dock: a container shell, a root shell, or the first Pi session.
function openTerm(kind = "pi", name) {
  if (kind === "ct") return pickShell(name);
  if (kind === "root") return newSession("root");
  if (!TM.list.length) return newSession("pi");
  showDock(); activate(TM.active < 0 ? 0 : TM.active);
}
// Container shells: a small picker first, like Portainer's. Pi Pilot checks which shells the
// image really has (many minimal images have none), greys out the rest, and remembers the
// choice per container.
const SHELL_KEY = n => "pp-shell:" + n;
async function pickShell(name) {
  let info;
  try { info = await api(`/api/containers/${encodeURIComponent(name)}/shells`); } catch (e) { toast(e.message, "bad"); return; }
  if (!info.running) { toast(`${name} isn't running. Start it first.`, "bad"); return; }
  const saved = JSON.parse(localStorage.getItem(SHELL_KEY(name)) || "null") || {};
  const found = info.shells.filter(x => x.found).map(x => x.path);
  const pick = saved.shell && (found.includes(saved.shell) || !info.shells.some(x => x.path === saved.shell)) ? saved.shell : (found[0] || "other");
  const other = pick !== "other" && !info.shells.some(x => x.path === pick) ? pick : "";
  const open = TM.list.filter(s => s.kind === "container" && s.name === name && !s.ended);
  const userDefault = info.user ? `Image Default (${esc(info.user)})` : "Image Default (root)";
  const runAs = saved.user == null ? "" : saved.user;
  const html = `
    ${found.length ? `<p>Pick the shell to start inside <b>${esc(name)}</b>. Shells this image doesn't have are greyed out.</p>`
                   : `<p><b>${esc(name)}</b> has no standard shell. Many small images ship without one. If you know a program inside it that gives a prompt, enter its full path under Other.</p>`}
    <div class="prio shellpick">${info.shells.map(x => `<label class="${x.found ? "" : "off"}"><input type="radio" name="sh" value="${esc(x.path)}" ${x.found ? "" : "disabled"} ${pick === x.path ? "checked" : ""}> <span class="mono">${esc(x.path)}</span><span class="muted">${x.found ? "Found" : "Not In This Image"}</span></label>`).join("")}
      <label><input type="radio" name="sh" value="other" ${pick === "other" || other ? "checked" : ""}> Other <input class="search mono" id="shOther" placeholder="/usr/bin/fish" value="${esc(other)}"></label>
    </div>
    <div class="field"><span>Run As</span>
      <div class="frow"><div class="tabs" id="shUserTabs"><button type="button" data-u="" class="${runAs === "" ? "on" : ""}">${userDefault}</button><button type="button" data-u="root" class="${runAs === "root" ? "on" : ""}">root</button><button type="button" data-u="other" class="${runAs && runAs !== "root" ? "on" : ""}">Other</button></div>
      <input class="search mono" id="shUser" placeholder="user or uid, e.g. 1000" value="${runAs && runAs !== "root" ? esc(runAs) : ""}" ${runAs && runAs !== "root" ? "" : "hidden"}></div>
    </div>
    ${open.length ? `<p class="muted" style="margin-top:12px">${open.length} shell${open.length > 1 ? "s are" : " is"} already open in ${esc(name)}. This opens another tab.</p>` : ""}`;
  const body = $("#dBody");
  const done = dlg({ title: `Open A Shell In ${name}`, html, ok: "Connect", cls: "btn primary", run: async b => {
    let shell = b.querySelector("input[name=sh]:checked")?.value;
    if (shell === "other") shell = b.querySelector("#shOther").value.trim();
    if (!shell) throw new Error("Pick a shell, or enter a full path under Other");
    if (!/^\/[A-Za-z0-9_.+\/-]{1,80}$/.test(shell)) throw new Error("Enter the shell's full path, such as /bin/sh, with no spaces or arguments");
    const tab = b.querySelector("#shUserTabs .on")?.dataset.u || "";
    const user = tab === "other" ? b.querySelector("#shUser").value.trim() : tab;
    if (tab === "other" && !user) throw new Error("Enter the user name or id to run as");
    localStorage.setItem(SHELL_KEY(name), JSON.stringify({ shell, user }));
    await newSession("ct", name, { shell, user });
  } });
  const pickOther = () => { body.querySelector("input[name=sh][value=other]").checked = true; };
  body.querySelector("#shOther").addEventListener("input", pickOther);
  body.querySelector("#shOther").addEventListener("pointerdown", pickOther);
  setTimeout(() => body.querySelector("input[name=sh]:checked")?.focus(), 40);
  body.querySelector("#shUserTabs").addEventListener("click", e => {
    const t = e.target.closest("[data-u]"); if (!t) return;
    body.querySelectorAll("#shUserTabs button").forEach(x => x.classList.toggle("on", x === t));
    const inp = body.querySelector("#shUser"); inp.hidden = t.dataset.u !== "other"; if (!inp.hidden) inp.focus();
  });
  return done;
}
function setMod(k, on) { TM[k] = on; $$(`#termKeys [data-k=${k}]`).forEach(b => b.classList.toggle("on", on)); }

$("#termBtn").onclick = () => { if (!$("#term").hidden) { hideDock(); return; } openTerm("pi"); };
$("#termTabs").addEventListener("click", e => {
  const x = e.target.closest("[data-tclose]"); if (x) { e.stopPropagation(); closeSession(+x.dataset.tclose); return; }
  const t = e.target.closest("[data-ti]"); if (t) activate(+t.dataset.ti);
});
$("#termNew").setAttribute("data-menu-btn", "");
$("#termNew").onclick = async e => {
  e.stopPropagation();
  const r = e.currentTarget.getBoundingClientRect();
  if (HAS.docker && !CT.list.length) await loadCts();   // list container shells even before Containers was opened
  const cts = HAS.docker ? (CT.list.length ? CT.list : []).filter(c => c.state === "running").map(c => `<button data-v="ct:${esc(c.name)}">Shell In ${esc(c.name)}</button>`).join("") : "";
  openMenu(`<button data-v="pi">New Session<kbd>Ctrl+Shift+T</kbd></button><button data-v="root">Root Shell (sudo -i)…</button>${cts ? "<hr>" + cts : ""}`, r.left, r.top, v => {
    if (v === "pi") newSession("pi");
    else if (v === "root") rootShell();
    else openTerm("ct", v.slice(3));
  });
  menu.style.top = Math.max(8, r.top - menu.offsetHeight - 4) + "px";
};
function rootShell() {
  confirmDo("Open A Root Shell?", `<p>Opens <span class="mono">sudo -i</span> over the same SSH connection. Every command in it runs with full control of the server, including deleting system files and changing SSH.</p><ul><li>The tab is marked with an amber dot so it's easy to tell apart.</li><li>Pi Pilot never sends commands into it on its own.</li></ul>`, "Open Root Shell", "btn primary", async () => { await newSession("root"); });
}
$("#termKeys").addEventListener("click", e => {
  const b = e.target.closest("[data-k]"); if (!b) return; const k = b.dataset.k, s = TM.list[TM.active]; if (!s) return;
  if (k === "ctrl" || k === "alt") { setMod(k, !TM[k]); s.term.focus(); return; }
  const seq = { esc: "\x1b", tab: "\t", up: "\x1b[A", down: "\x1b[B", right: "\x1b[C", left: "\x1b[D" }[k] ?? k;
  termSend(s, TM.alt ? "\x1b" + seq : seq); setMod("alt", false); s.term.focus();
});
$("#termClear").onclick = () => { const s = TM.list[TM.active]; if (s) { s.term.clear(); s.term.focus(); } };
$("#termMax").onclick = () => { const on = $("#term").classList.toggle("max"); $("#termMax use").setAttribute("href", on ? "#i-restore" : "#i-max"); $("#termMax").dataset.tip = on ? "Restore Size" : "Maximise"; activate(TM.active); };
$("#termMin").onclick = () => { hideDock(); toast("Terminal hidden · sessions keep running. Bring it back with Terminal at the bottom right."); };
$("#termRestore").onclick = () => { showDock(); activate(TM.active < 0 ? 0 : TM.active); };
$("#termClose").onclick = () => confirmDo("Close All Terminal Sessions?", `<p>Ends every open session. Anything still running in them, such as a <span class="mono">docker logs -f</span> or an editor, is stopped.</p><ul><li>To keep them running, use Hide instead.</li></ul>`, "Close Sessions", "btn solid-danger", async () => { while (TM.list.length) closeSession(0, true); hideDock(); toast("All terminal sessions closed"); });
$("#termPop").onclick = () => {
  const s = TM.list[TM.active]; if (!s) return;
  const w = window.open(`/app?s=${encodeURIComponent(SID)}&term=${encodeURIComponent(s.id)}`, "pp-term-" + s.id, "width=980,height=620");
  if (!w) toast("The browser blocked the new window", "bad");
};
$("#termGrip").addEventListener("pointerdown", e => {
  const t = $("#term"), y0 = e.clientY, h0 = t.offsetHeight; t.classList.add("drag"); t.classList.remove("max"); TM.userH = true;
  const mv = ev => { t.style.setProperty("--th", Math.max(160, Math.min(innerHeight - 140, h0 + (y0 - ev.clientY))) + "px"); };
  const up = () => { t.classList.remove("drag"); removeEventListener("pointermove", mv); removeEventListener("pointerup", up); activate(TM.active); };
  addEventListener("pointermove", mv); addEventListener("pointerup", up);
});
new ResizeObserver(() => { const s = TM.list[TM.active]; if (s && !$("#term").hidden) { try { s.fit.fit(); } catch { /* */ } } }).observe($("#termScreen"));
// Sessions keep running on the server; after a page reload they are picked up again.
async function restoreTerms() {
  try {
    const d = await api("/api/term");
    for (const x of d.sessions.filter(x => x.alive)) { const s = { id: x.id, kind: x.kind, title: x.title, name: x.kind === "container" ? (x.name || x.title) : undefined, opts: x.shell ? { shell: x.shell, user: x.user || "" } : {} }; makeTerm(s); TM.list.push(s); }
    renderTabs();
    if (TM.popout) {
      document.body.classList.add("popout");
      const i = TM.list.findIndex(s => s.id === TM.popout);
      if (i < 0) { document.body.innerHTML = `<p style="padding:24px;font:14px system-ui">That terminal session has ended.</p>`; return; }
      showDock(); $("#term").classList.add("max"); activate(i); document.title = TM.list[i].title + " · Pi Pilot";
    } else if (TM.list.length) TM.active = 0;
    termRestoreBtn();
  } catch { /* the dock works without them */ }
}
