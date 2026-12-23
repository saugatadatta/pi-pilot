"use strict";
// Processes, Performance, Containers and Services.
const PROTECTED = { ssh: "Pi Pilot connects through SSH", NetworkManager: "Keeps the network connected; stopping it can drop this server off the network", wpa_supplicant: "Handles the Wi-Fi login; stopping it drops a Wi-Fi server off the network", dbus: "Core system messaging; many services stop without it", "systemd-journald": "The system log; other services depend on it", "systemd-logind": "Tracks logins, including this app's" };
const STATE = { R: "Running", S: "Sleeping", D: "Waiting On Disk", Z: "Zombie", T: "Stopped", t: "Stopped", I: "Idle", X: "Ended" };

// Splits a log line into time and text, and spots warnings.
// Colour and cursor codes some programs write (Portainer, n8n…): drop them, keep the text
const ANSI = /[\u001b\u009b\ufffd]\[[0-9;?]*[A-Za-z]/g;
function logLine(raw) {
  raw = raw.replace(ANSI, "");
  let t = "", m = raw;
  const x = raw.match(/^(\d{4}-\d\d-\d\dT(\d\d:\d\d:\d\d)\S*)\s+(.*)$/);
  if (x) { const d = new Date(x[1]); t = isNaN(d) ? x[2] : fmt.hms(d / 1000); m = x[3]; }
  // journal lines repeat the hostname on every line; there is only one Pi, so drop it
  const hn = typeof INFO !== "undefined" && INFO && INFO.hostname;
  if (hn && m.startsWith(hn + " ")) m = m.slice(hn.length + 1);
  const lvl = /\b(error|err|fail(ed|ure)?|fatal|panic|crit(ical)?|denied)\b/i.test(m) ? "e" : /\b(warn(ing)?|timeout|retry|refused)\b/i.test(m) ? "w" : "";
  return `<div><span class="t">${esc(t)}</span><span class="${lvl}">${esc(m)}</span></div>`;
}
function appendLog(el, raw, filter, max = 1500) {
  if (filter && !raw.replace(ANSI, "").toLowerCase().includes(filter)) return;
  const stick = el.scrollTop + el.clientHeight >= el.scrollHeight - 30;
  el.insertAdjacentHTML("beforeend", logLine(raw));
  while (el.childElementCount > max) el.firstElementChild.remove();
  if (stick) el.scrollTop = el.scrollHeight;
}

// ===================== processes =====================
const PR = { sortKey: "cpu", dir: -1, grouped: true, sel: null, q: "", open: {}, col: { kernel: true, other: true }, hist: {}, det: {}, list: [] };
function procGroup(cg) {
  if (cg.startsWith("c:")) return { kind: "Container", group: LIVE.names.containers?.[cg] || cg.slice(2, 14), gid: "containers" };
  if (cg.startsWith("s:")) { const u = cg.slice(2); return { kind: "Service", group: u.replace(/@\d+$/, "@"), unit: u, gid: "services" }; }
  if (cg.startsWith("u:")) { const s = LIVE.names.sessions?.[cg]; return { kind: "Session", group: s ? s.label : cg.slice(2), ours: !!s?.ours, gid: "sessions" }; }
  if (cg === "k") return { kind: "Kernel", group: null, gid: "kernel" };
  return { kind: "Other", group: cg.replace(/^o:/, "") || "other", gid: "other" };
}
function readProcs(s) {
  return (s?.procs || []).map(r => ({ pid: r[0], ppid: r[1], name: r[2], user: r[3], state: r[4], cpu: r[5] || 0, mem: r[6] || 0, thr: r[7] || 0, nice: r[8] || 0, io: r[9] || 0, start: r[10], cg: r[11], ...procGroup(r[11]) }));
}
const fmtMem = mb => mb >= 1024 ? (mb / 1024).toFixed(1) + " GB" : mb.toFixed(1) + " MB";
const heat = (v, max) => v <= 0 ? "" : `background: rgba(var(--heat), ${Math.min(.24, .03 + v / max * .24).toFixed(3)})`;
const sumk = (ps, k) => ps.reduce((a, p) => a + (p[k] || 0), 0);
// Network And Ports: the network's name, then its address and each published port as a chip
function ctNet(c, nets) {
  const host = c.netmode === "host";
  const name = host ? "HOST" : nets.map(n => n[0]).join(", ") || c.netmode || "–";
  const ip = host ? "Server's own address" : nets.map(n => n[1]).filter(Boolean).join(", ");
  // one chip per host port and reach; protocols and who can reach it are in the tooltip
  const proto = x => String(x.container || "").includes("/") ? String(x.container).split("/").pop() : "tcp";
  const groups = new Map();
  for (const x of c.ports || []) { const k = `${x.host}|${x.scope || "all"}|${x.ip || ""}`; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(x); }
  const list = [...groups.values()];
  const chips = list.slice(0, 4).map(all => {
    const x = all[0], sc = x.scope || "all";
    const to = [...new Set(all.map(y => String(y.container).split("/")[0]))].join(", "), pr = [...new Set(all.map(proto))].sort().map(y => y.toUpperCase()).join(" and ");
    const where = sc === "local" ? ` · this server only (${x.ip})` : sc === "addr" ? ` · only on ${x.ip || "one of the server's addresses"}` : "";
    const tip = c.ports_live ? `Listening on ${x.host} · ${pr}${where}` : `${x.host} → ${to} · ${pr}${where}`;
    return `<span class="pchip" data-tip="${esc(tip)}">${esc(x.host)}</span>`; }).join("")
    + (list.length > 4 ? `<span class="pchip more" data-tip="${esc(list.slice(4).map(a => a[0].host).join(", "))}">+${list.length - 4}</span>` : "");
  return `<span class="cn-name ${host ? "host" : ""}">${ico(host ? "chip" : "route")}<span>${esc(name)}</span></span>`
    + `<span class="cn-line">${ip ? `<span class="cn-ip">${esc(ip)}</span>` : ""}${chips}</span>`;
}
function netOf(cg) { const n = LIVE.last?.cnet?.[cg]; return n ? (n[0] || 0) + (n[1] || 0) : null; }
function pcells(cpu, mem, io, net, thr) {
  return `<td class="n" style="${heat(cpu, 20)}">${cpu.toFixed(1)}%</td><td class="n" style="${heat(mem, 350)}">${fmtMem(mem)}</td>
    <td class="n" style="${heat(io / 1048576, 1.5)}">${(io / 1048576).toFixed(1)} MB/s</td><td class="n" style="${net ? heat(net * 8 / 1e6, 2) : ""}">${net == null ? '<span class="muted">–</span>' : fmt.mbit(net)}</td><td class="n">${thr}</td>`;
}
const pmatch = p => !PR.q || p.name.toLowerCase().includes(PR.q) || String(p.pid).includes(PR.q) || p.user.toLowerCase().includes(PR.q) || (p.group || "").toLowerCase().includes(PR.q);
const procRow = (p, child) => `<tr class="${child ? "child" : ""} ${p.pid === PR.sel ? "sel" : ""}" data-pid="${p.pid}"><td><span class="pname">${esc(p.name)}</span></td><td class="num muted">${p.pid}</td><td>${esc(p.user)}</td>
  <td class="${p.state === "R" ? "" : "muted"}">${STATE[p.state] || p.state}${p.nice ? ` <span class="warn">· nice ${p.nice}</span>` : ""}</td>${pcells(p.cpu, p.mem, p.io, null, p.thr)}</tr>`;
function pkey(o, isItem) {
  const k = PR.sortKey;
  if (k === "name") return o.name.toLowerCase();
  if (k === "user") return isItem ? "" : o.user;
  if (k === "pid") return isItem ? Math.min(...o.procs.map(p => p.pid)) : o.pid;
  if (k === "net") return isItem ? (o.net || 0) : 0;
  if (k === "disk") return isItem ? sumk(o.procs, "io") : o.io;
  return isItem ? sumk(o.procs, k) : (o[k] || 0);
}
const psort = isItem => (a, b) => { const x = pkey(a, isItem), y = pkey(b, isItem); return (x > y ? 1 : x < y ? -1 : 0) * PR.dir; };
const GROUPS = [["containers", "Containers", "Docker"], ["services", "Services", "systemd"], ["sessions", "Sessions", "Signed-in users and this app"], ["other", "Other", "Not in a service"], ["kernel", "Kernel Threads", "Run inside the kernel; can't be ended"]];
function renderProcs() {
  const all = PR.list;
  let html = "";
  if (!all.length) { $("#procBody").innerHTML = `<tr class="more"><td colspan="9">${LIVE.ok ? "Waiting for the first reading…" : "Not connected to the server."}</td></tr>`; return; }
  if (PR.grouped) {
    for (const [gid, title, hint] of GROUPS) {
      const ps = all.filter(p => p.gid === gid);
      if (!ps.length) continue;
      const byName = {};
      ps.forEach(p => { const k = gid === "kernel" ? "kernel" : p.group; (byName[k] = byName[k] || { name: k, kind: p.kind, procs: [], cg: p.cg, ours: p.ours }).procs.push(p); });
      let items = Object.values(byName).filter(it => it.procs.some(pmatch));
      if (!items.length) continue;
      items.forEach(it => { it.net = it.kind === "Container" ? netOf(it.cg) : null; });
      items.sort(psort(true));
      const isCol = PR.col[gid] && !PR.q;
      const count = gid === "kernel" ? ps.length : Object.keys(byName).length;
      html += `<tr class="grp" data-g="${gid}"><td colspan="9"><span class="caret ${isCol ? "" : "open"}">▶</span>${title} (${count})<span class="hint">${hint}</span></td></tr>`;
      if (isCol) continue;
      for (const it of items) {
        if (gid === "kernel") {
          const kp = it.procs.filter(pmatch).sort(psort(false));
          const busy = PR.q ? kp : kp.filter(p => p.cpu > 0 || p.pid === PR.sel).concat(kp.filter(p => !(p.cpu > 0 || p.pid === PR.sel)).slice(0, 8));
          html += busy.map(p => procRow(p, true)).join("");
          if (busy.length < kp.length) html += `<tr class="more"><td colspan="9">and ${kp.length - busy.length} more kernel threads, all idle</td></tr>`;
          continue;
        }
        const many = it.procs.length > 1, isOpen = PR.open[it.name] || (PR.q && many), one = it.procs[0];
        const tipTxt = it.ours ? "The live reader and SSH connection this app uses. It stops when you disconnect." : "";
        html += `<tr class="parent ${!many && one.pid === PR.sel ? "sel" : ""}" ${many ? `data-item="${esc(it.name)}"` : `data-pid="${one.pid}"`}>
          <td style="padding-left:24px"><span class="caret ${isOpen ? "open" : ""}" style="${many ? "" : "visibility:hidden"}">▶</span><span class="pname">${esc(it.ours ? "Pi Pilot (This App)" : it.name)}${many ? ` <span class="muted" style="font-weight:400">(${it.procs.length})</span>` : ""}</span>${tipTxt ? ` <span class="muted" data-tip="${esc(tipTxt)}" style="font-size:12px;margin-left:6px">What Is This</span>` : ""}${PROTECTED[it.name] ? `<span class="lock" data-tip="${esc(PROTECTED[it.name])}">${ico("lock")}</span>` : ""}</td>
          <td class="num muted">${many ? "" : one.pid}</td><td>${many ? "" : esc(one.user)}</td><td class="kind">${it.kind}</td>${pcells(sumk(it.procs, "cpu"), sumk(it.procs, "mem"), sumk(it.procs, "io"), it.net, sumk(it.procs, "thr"))}</tr>`;
        if (many && isOpen) html += it.procs.filter(pmatch).sort(psort(false)).map(p => procRow(p, true)).join("");
      }
    }
  } else html = all.filter(pmatch).sort(psort(false)).slice(0, 400).map(p => procRow(p, false)).join("");
  $("#procBody").innerHTML = html || `<tr class="more"><td colspan="9">No process matches “${esc(PR.q)}”.</td></tr>`;
  $$("#procTable th.sort").forEach(th => { th.querySelector(".arrow")?.remove(); if (th.dataset.sort === PR.sortKey) th.insertAdjacentHTML("beforeend", `<span class="arrow">${PR.dir < 0 ? "▼" : "▲"}</span>`); });
  const sel = selProc();
  $("#btnEnd").disabled = $("#btnPrio").disabled = !sel || !canTouch(sel);
}
const selProc = () => PR.list.find(p => p.pid === PR.sel);
const canTouch = p => p.kind !== "Kernel" && p.pid > 2 && !(p.kind === "Service" && PROTECTED[p.unit]) && !p.ours;
function procTotals(s) {
  if (!s) return;
  const m = s.mem || {};
  $("#totCpu").textContent = (s.cpu ?? 0).toFixed(0) + "%";
  $("#totMem").textContent = m.total ? ((1 - m.avail / m.total) * 100).toFixed(0) + "%" : "–";
  $("#totDisk").textContent = (s.disk?.busy ?? 0).toFixed(0) + "%";
  $("#totNet").textContent = s.net ? fmt.mbit((s.net.rx || 0) + (s.net.tx || 0)) : "–";
}
onLive((s, hello) => {
  PR.list = readProcs(s);
  for (const p of PR.list) { const h = PR.hist[p.pid] = PR.hist[p.pid] || []; h.push(p.cpu); if (h.length > N) h.shift(); }
  if (hello) for (const k of Object.keys(PR.hist)) if (!PR.list.some(p => p.pid === +k)) delete PR.hist[k];
  procTotals(s);
  if (current !== "processes") return;
  if (!menu.classList.contains("on")) renderProcs();
  if (PR.sel && $("#detail").classList.contains("on")) renderDetail(false);
});
$("#procBody").addEventListener("click", e => {
  const g = e.target.closest("tr.grp"); if (g) { PR.col[g.dataset.g] = !PR.col[g.dataset.g]; renderProcs(); return; }
  const it = e.target.closest("tr[data-item]"); if (it) { PR.open[it.dataset.item] = !PR.open[it.dataset.item]; renderProcs(); return; }
  const r = e.target.closest("tr[data-pid]"); if (r) { PR.sel = +r.dataset.pid; $("#detail").classList.add("on"); renderProcs(); renderDetail(true); }
});
$("#procBody").addEventListener("contextmenu", e => {
  const r = e.target.closest("tr[data-pid]"); if (!r) return;
  e.preventDefault(); e.stopPropagation(); PR.sel = +r.dataset.pid; renderProcs();
  const p = selProc(); if (!p) return;
  const can = canTouch(p);
  openMenu(document.body.classList.contains("ro") ? `<button data-v="details">Details</button>`
    : p.kind === "Kernel" ? `<button disabled>Kernel threads can't be ended</button><hr><button data-v="details">Details</button>`
    : `<button data-v="end" ${can ? "" : "disabled"}>End Process<kbd>Del</kbd></button><button data-v="kill" class="danger" ${can ? "" : "disabled"}>Force End</button><button data-v="prio" ${can ? "" : "disabled"}>Change Priority…</button><hr>
       ${p.kind === "Container" ? `<button data-v="restart">Restart Container ${esc(p.group)}</button>` : p.kind === "Service" ? `<button data-v="restart">Restart Service ${esc(p.unit)}</button>` : ""}
       <button data-v="copy">Copy Command Line</button><hr><button data-v="details">Details</button>`, e.clientX, e.clientY, v => procAction(v, p));
});
async function procAction(v, p) {
  if (v === "end" || v === "kill") return endProc(p, v === "kill");
  if (v === "prio") return prioProc(p);
  if (v === "restart") return p.kind === "Container" ? ctRestart(p.group) : svcRestart(p.unit);
  if (v === "details") { $("#detail").classList.add("on"); renderDetail(true); return; }
  if (v === "copy") { const d = await procDetail(p.pid); copyText(d?.cmd || p.name).then(ok => ok ? toast("Command line copied") : toast("The browser blocked copying here", "bad")); }
}
async function procDetail(pid, force) {
  if (!force && PR.det[pid]) return PR.det[pid];
  try { PR.det[pid] = await api(`/api/procs/${pid}`); } catch (e) { PR.det[pid] = { error: e.message }; }
  return PR.det[pid];
}
function endProc(p, kill) {
  const svc = p.kind === "Service", ctn = p.kind === "Container";
  const body = kill ? "<p>Stops it immediately (SIGKILL), with no chance to clean up. Use only if End Process didn't work.</p>"
    : `<p>Asks the process to close (SIGTERM). Unsaved work in it is lost.</p>${p.group && (svc || ctn) ? `<ul><li>It belongs to <b>${esc(p.group)}</b>, ${ctn ? "whose restart policy may start it again" : "which systemd may restart"}. To stop it for good, stop the ${ctn ? "container" : "service"} instead.</li></ul>` : ""}`;
  return confirmDo(`${kill ? "Force End" : "End"} ${p.name} (PID ${p.pid})?`, body, kill ? "Force End" : "End Process", "btn solid-danger", async () => {
    await api(`/api/procs/${p.pid}/signal`, { sig: kill ? "KILL" : "TERM" });
    toast(`${kill ? "KILL" : "TERM"} sent to ${p.name}`, "ok");
  });
}
function prioProc(p) {
  const opts = [["High", -10], ["Above Normal", -5], ["Normal", 0], ["Below Normal", 5], ["Low", 19]];
  return confirmDo(`Change Priority Of ${p.name}`, `<p>Lower priority gives other processes the CPU first. Lasts until the process restarts.</p><div class="prio">${opts.map(([l, v]) => `<label><input type="radio" name="prio" value="${v}" ${v === p.nice ? "checked" : ""}> ${l} <span class="muted num">nice ${v}</span></label>`).join("")}</div>`, "Apply", "btn primary", async body => {
    const v = $("input[name=prio]:checked", body); if (!v) throw new Error("Pick a priority");
    await api(`/api/procs/${p.pid}/nice`, { nice: +v.value });
    toast(`${p.name} now runs at nice ${v.value}`, "ok");
  });
}
async function renderDetail(fetchCmd) {
  const p = selProc();
  if (!p) { $("#detail").innerHTML = `<div class="ph dhead"><div><h3>Process Ended</h3><div class="what">PID ${PR.sel}</div></div><button class="xbtn" data-close-detail data-tip="Close" aria-label="Close"><svg class="ico"><use href="#i-x"/></svg></button></div>`; return; }
  const d = PR.det[p.pid] || {};
  const prot = p.kind === "Service" && PROTECTED[p.unit];
  const can = canTouch(p);
  const h = PR.hist[p.pid] || [];
  $("#detail").innerHTML = `<div class="ph dhead"><div><h3>${esc(p.name)}</h3><div class="what">PID ${p.pid} · ${esc(p.user)} · ${p.group ? `${p.kind} <b>${esc(p.group)}</b>` : p.kind}${prot ? `<span class="lock">${ico("lock")}Protected</span>` : ""}</div></div><button class="xbtn" data-close-detail data-tip="Close" aria-label="Close"><svg class="ico"><use href="#i-x"/></svg></button></div>
    <div class="pb"><div class="cmd" style="margin-top:0">${esc(d.cmd || LIVE.cmds[p.pid] || (d.error ? d.error : "Loading command line…"))}</div><h4>CPU, Last 60 Seconds</h4>${spark(h, Math.max(5, ...h) * 1.2)}
    <dl class="ledger" style="margin-top:8px"><div><dt>CPU</dt><dd>${p.cpu.toFixed(1)}<span class="unit">%</span></dd></div><div><dt>Memory</dt><dd>${fmtMem(p.mem)}</dd></div><div><dt>Threads</dt><dd>${p.thr}</dd></div>
      <div><dt>Disk</dt><dd>${fmt.rate(p.io)}</dd></div><div><dt>Status</dt><dd class="text">${STATE[p.state] || p.state}</dd></div><div><dt>Priority</dt><dd class="text">${p.nice ? `nice ${p.nice}` : "Normal"}</dd></div>
      <div><dt>Started</dt><dd class="text">${p.start ? fmt.when(p.start) : "–"}</dd></div><div><dt>Parent</dt><dd class="text">${d.parent ? `${esc(d.parent)} (${d.ppid})` : p.ppid || "–"}</dd></div>
      ${d.fds != null ? `<div><dt>Open Files</dt><dd>${d.fds}</dd></div>` : ""}${d.ports?.length ? `<div><dt>Listening On</dt><dd class="text mono">${d.ports.map(esc).join("<br>")}</dd></div>` : ""}</dl>
    <div class="btns">${p.kind === "Kernel" ? `<span class="muted" style="font-size:13px">Kernel threads can't be ended or changed.</span>`
      : prot ? `<button class="btn" data-pact="why">Why Can't I End This?</button><button class="btn" data-pact="restart">Restart Service</button>`
      : p.ours ? `<span class="muted" style="font-size:13px">Part of this app's own connection.</span>`
      : `<button class="btn" data-pact="prio" ${can ? "" : "disabled"}>Change Priority…</button><button class="btn danger" data-pact="end" ${can ? "" : "disabled"}>End Process</button>${p.kind === "Container" || p.kind === "Service" ? `<button class="btn" data-pact="restart">Restart ${p.kind}</button>` : ""}`}</div></div>`;
  if (fetchCmd) { await procDetail(p.pid, true); if (PR.sel === p.pid) renderDetail(false); }
}
$("#detail").addEventListener("click", e => {
  if (e.target.closest("[data-close-detail]")) { $("#detail").classList.remove("on"); return; }
  const b = e.target.closest("[data-pact]"); if (!b || b.disabled) return;
  const p = selProc(); if (!p) return;
  if (b.dataset.pact === "why") dlg({ title: `${p.unit} Is Protected`, html: `<p>${esc(PROTECTED[p.unit])}. Stopping it could cut Pi Pilot off, and you'd need a keyboard and screen on the server to get back in.</p><ul><li>Restarting it is safe: current connections stay up.</li></ul>`, ok: "Got It", cancel: "" });
  else procAction(b.dataset.pact, p);
});
$("#btnEnd").onclick = () => { const p = selProc(); if (p) endProc(p, false); };
$("#btnPrio").onclick = () => { const p = selProc(); if (p) prioProc(p); };
$$("#procTable th.sort").forEach(th => th.onclick = () => { const k = th.dataset.sort; PR.dir = k === PR.sortKey ? -PR.dir : (["name", "user", "pid"].includes(k) ? 1 : -1); PR.sortKey = k; renderProcs(); });
$("#procSearch").oninput = e => { PR.q = e.target.value.trim().toLowerCase(); renderProcs(); };
$$("#groupTabs button").forEach(b => b.onclick = () => { $$("#groupTabs button").forEach(x => x.classList.toggle("on", x === b)); PR.grouped = b.dataset.group === "1"; renderProcs(); });
addEventListener("keydown", e => { if (e.key === "Delete" && current === "processes" && PR.sel && !$("#scrim").classList.contains("on") && !e.target.closest("input")) { const p = selProc(); if (p && canTouch(p)) endProc(p, false); } });
VIEWS.processes = { enter: () => renderProcs(), escape: () => $("#detail").classList.remove("on") };

// ===================== performance =====================
let perfSel = UI.perf || "cpu", cpuMode = UI.cpuMode || "overall", DRIVE = null, PINFO = null, DNETS = null;
// Hardware facts (CPU layout, caches, file system, network card) change rarely: read once per visit.
async function loadPinfo() {
  if (PINFO) return;
  try { PINFO = await api("/api/perfinfo"); } catch { PINFO = {}; }
  if (HAS.docker) { try { DNETS = (await api("/api/docker/networks")).networks || []; } catch { DNETS = []; } }
  if (current === "performance") renderPerf();
}
const mb = kb => fmt.bytes((kb || 0) * 1024);
const pct = (a, b) => b ? Math.round(a / b * 100) : 0;
// CPU time split: what the CPU spent its busy time on. Steal only matters on a virtual machine.
const SPLIT = [["u", "User", "--c-cpu", "Programs"], ["s", "System", "--c-mem", "The kernel working for programs"], ["io", "I/O Wait", "--c-disk", "Idle while waiting for the disk or network"], ["irq", "Interrupts", "--c-read", "Handling hardware interrupts"], ["st", "Steal", "--c-temp", "Time the host gave to other virtual machines"]];
const splitShown = s => SPLIT.filter(([k]) => k !== "st" || INFO.virt || (s.cpus?.st || 0) > 0);
const linkSpeed = v => v >= 1000 ? `${+(v / 1000).toFixed(1)} Gbit/s` : `${v} Mbit/s`;
const memUsed = s => s.mem?.total ? (s.mem.total - s.mem.avail) / 1024 : 0;
const thrText = t => { const v = parseInt(t || "0", 16); if (!v) return ["None Since Boot", "ok"]; if (v & 0x7) return [(v & 1 ? "Under-Voltage Now" : v & 4 ? "Throttled Now" : "Speed Capped Now"), "bad"]; return [(v & 0x10000 ? "Under-Voltage Since Boot" : "Throttled Since Boot"), "warn"]; };
// Readings a server may not have: virtual machines have no temperature sensor or CPU speed control.
const hasTemp = s => s?.temp != null;
const vmName = () => `Virtual Machine${INFO.vendor ? " · " + INFO.vendor : ""}`;
const ghz = s => s.mhz ? `${(s.mhz / 1000).toFixed(2)} GHz` : `${s.ncpu || "–"} Cores`;
const perfDefs = [
  { id: "cpu", title: "CPU", color: "--c-cpu", big: s => [(s.cpu ?? 0).toFixed(0), "%"], sub: s => `${ghz(s)} · Load ${(s.load?.[0] ?? 0).toFixed(2)}`, line: s => s.cpu, max: () => 100 },
  { id: "mem", title: "Memory", color: "--c-mem", big: s => [(memUsed(s) / 1024).toFixed(2), `/ ${(s.mem.total / 1048576).toFixed(1)} GB`], sub: s => `${(memUsed(s) / (s.mem.total / 1024) * 100).toFixed(0)}% In Use · ${fmt.bytes(s.mem.cached * 1024)} Cached`, line: memUsed, max: s => s.mem.total / 1024 },
  { id: "disk", title: () => `Disk (${LIVE.last?.disk_dev || "–"})`, color: "--c-disk", big: s => [(s.disk?.busy ?? 0).toFixed(0), "% Active"], sub: s => `R ${fmt.rate(s.disk?.r)} · W ${fmt.rate(s.disk?.w)}`, line: s => s.disk?.busy, max: () => 100 },
  { id: "net", title: () => LIVE.last?.wifi ? "Wi-Fi" : "Ethernet", color: "--c-net", big: s => [((s.net?.rx || 0) * 8 / 1e6).toFixed(1), "Mbit/s In"], sub: s => `Out ${((s.net?.tx || 0) * 8 / 1e6).toFixed(1)} Mbit/s${s.wifi?.freq ? ` · ${s.wifi.freq < 3000 ? "2.4" : "5"} GHz` : s.iface ? ` · ${s.iface}` : ""}`, line: s => (s.net?.rx || 0) * 8 / 1e6, max: () => Math.max(5, ...series(s => ((s.net?.rx || 0) + 0) * 8 / 1e6)) * 1.15 },
  { id: "temp", title: () => LIVE.last?.volt != null ? "Temp & Power" : "Temperature", color: "--c-temp", na: s => !hasTemp(s), big: s => [s.temp.toFixed(1), "°C"],
    sub: s => s.volt != null ? `${(s.vin ?? s.volt).toFixed(s.vin != null ? 2 : 3)} V · ${s.uv ? "Under-Voltage Now" : thrText(s.thr)[0] === "None Since Boot" ? "Supply OK" : thrText(s.thr)[0]}` : INFO.pi ? `${thrText(s.thr)[0]} · Limit 80 °C` : "Limit 80 °C", line: s => s.temp, max: () => 90, min: 30 },
];
// A reading the server doesn't have (no temperature sensor on a VM) is left out, not shown empty.
const shownDefs = s => perfDefs.filter(d => !d.na?.(s));
const ptitle = d => typeof d.title === "function" ? d.title() : d.title;
function renderPerfList() {
  const s = LIVE.last; if (!s) { $("#perfList").innerHTML = `<p class="empty">Waiting for the first reading…</p>`; return; }
  const defs = shownDefs(s);
  $("#perfList").innerHTML = defs.map(d => `<button class="pitem ${d.id === perfSel ? "on" : ""}" data-p="${d.id}" style="--ic: var(${d.color})"><svg data-mini="${d.id}"></svg><span><b>${esc(ptitle(d))}</b><span class="pv">${d.big(s)[0]}<small>${d.big(s)[1]}</small></span><small>${esc(d.sub(s))}</small></span></button>`).join("");
  defs.forEach(d => drawSvg($(`svg[data-mini="${d.id}"]`), [[series(d.line), d.color]], d.max(s), { min: typeof d.min === "function" ? d.min(s) : d.min, grid: false, head: false, hover: false, n: N }));
}
$("#perfList").addEventListener("click", e => { const b = e.target.closest(".pitem"); if (b) { perfSel = b.dataset.p; remember("perf", perfSel); renderPerf(); } });
const stat = (label, val, unit = "", id = "") => `<div><span>${label}</span><b>${id ? `<span id="${id}">${val}</span>` : val}${unit ? `<small>${unit}</small>` : ""}</b></div>`;
const foot = `<div class="gfoot"><span>60 Seconds</span><span>Now</span></div>`;
function cpuHw() {
  const c = PINFO?.cpu; if (!c) return "";
  const lay = [c.sockets && /^\d+$/.test(c.sockets) && +c.sockets > 1 ? `${c.sockets} Sockets` : "", c.cores_per ? `${c.cores_per} Cores` : "", c.threads_per ? `${c.threads_per} Thread${c.threads_per === "1" ? "" : "s"} Each` : ""].filter(Boolean).join(" · ");
  const cache = [c.l1d || c.l1i ? `L1 ${[c.l1d, c.l1i].filter(Boolean).map(x => x.split(" (")[0]).join(" + ")}` : "", c.l2 ? `L2 ${c.l2.split(" (")[0]}` : "", c.l3 ? `L3 ${c.l3.split(" (")[0]}` : ""].filter(Boolean).join(" · ");
  const bad = c.vuln_bad || [];
  return ledger([
    c.vendor || c.arch ? ["Architecture", esc([c.arch, c.vendor && c.vendor !== c.model ? c.vendor : ""].filter(Boolean).join(" · "))] : null,
    lay ? ["Layout", esc(lay)] : null,
    cache ? ["Cache", esc(cache), "", "L1 is per core (data + instructions); L2 and L3 are shared caches."] : null,
    c.minmhz ? ["Lowest Speed", `${(+c.minmhz / 1000).toFixed(2)} GHz`] : null,
    c.hyper && !INFO.virt ? ["Hypervisor", esc(c.hyper)] : null,
    c.sets?.length ? ["Instruction Sets", esc(c.sets.join(", ")), "", "Speed-ups this CPU offers, such as for encryption (AES) and vector maths."] : null,
    c.vuln_total ? (bad.length ? ["CPU Flaws", esc(`${bad.length} Not Fully Mitigated: ${bad.join(", ")}`), "warn", "Known CPU design flaws the kernel reports as not fully protected. Usually low risk at home; kernel updates may add protection."] : ["CPU Flaws", `All ${c.vuln_total} Known Flaws Mitigated Or Not Affected`, "ok"]) : null,
  ]);
}
function memHw(m) {
  return ledger([
    m.commit != null && m.climit ? ["Promised To Programs", `${mb(m.commit)} of ${mb(m.climit)} Limit`, m.commit > m.climit ? "warn" : "", "Memory programs have reserved. Above the limit, the kernel may have to stop programs if they all use it."] : null,
    m.majf != null ? ["Page Faults From Disk", `<span id="sMajf">${fmt.num(m.majf)}</span><span class="unit">/s</span>`, "", "Memory a program needed that had to be read back from disk. Often high means memory is short."] : null,
    m.swin != null ? ["Swap Activity", `<span id="sSwio">In ${fmt.rate(m.swin)} · Out ${fmt.rate(m.swout)}</span>`, "", "Memory moved to and from swap. Steady traffic here means the server is short of memory."] : null,
    ...(PINFO?.mem?.modules || []).map((x, i) => [`Module ${i + 1}`, esc(x)]),
  ]);
}
function diskHw(s) {
  const d = PINFO?.disk; if (!d) return "";
  return ledger([
    d.fs ? ["File System", esc(`${d.fs} on ${d.source || "/"}, mounted at /`)] : null,
    d.size ? ["Space", `${fmt.bytes(d.used)} Used · ${fmt.bytes(d.avail)} Free (${pct(d.used, d.size)}%)`, pct(d.used, d.size) >= 90 ? "bad" : pct(d.used, d.size) >= 80 ? "warn" : ""] : null,
    d.opts?.length ? ["Mount Options", esc(d.opts.join(", ")), "", "noatime and relatime cut down writes; discard trims free space as files are deleted."] : null,
    d.sched ? ["I/O Scheduler", esc(d.sched), "", "How the kernel orders disk requests. none suits fast or virtual disks."] : null,
    ["TRIM", d.trim ? "Supported" : "Not Supported", "", "TRIM tells an SSD which blocks are free, which keeps it fast."],
    s.disk?.ri != null ? ["Operations", `<span id="sRw">Reads ${fmt.num(s.disk.ri)} · Writes ${fmt.num(s.disk.wi)}</span><span class="unit">/s</span>`] : null,
    s.disk?.rt != null ? ["Since Start", `<span id="sDtot">Read ${fmt.bytes(s.disk.rt)} · Written ${fmt.bytes(s.disk.wt)}</span>`] : null,
  ]);
}
function netHw(s) {
  const n = PINFO?.net || {};
  return ledger([
    n.mac ? ["Hardware Address", esc(n.mac)] : null,
    n.speed > 0 ? ["Link Speed", `${linkSpeed(n.speed)}${n.duplex ? ` · ${esc(n.duplex[0].toUpperCase() + n.duplex.slice(1))} Duplex` : ""}`] : null,
    n.mtu ? ["MTU", esc(n.mtu), "", "Largest packet the card sends. 1500 is standard."] : null,
    n.driver ? ["Driver", esc(n.driver)] : null,
    n.ip6?.length ? ["IPv6 Address", esc(n.ip6.map(x => x.split("/")[0]).join(", "))] : null,
    n.dns?.length ? ["DNS Servers", esc(n.dns.join(", "))] : null,
    s.net?.rxt != null ? ["Since Start", `<span id="sNtot">Received ${fmt.bytes(s.net.rxt)} · Sent ${fmt.bytes(s.net.txt)}</span>`] : null,
  ]);
}
// Docker networks: a bridge's counters seen from the server, so its "received" is what containers sent.
function dockerNets(s) {
  if (!HAS.docker || !DNETS?.length) return "";
  const live = br => { const b = s.brs?.[br]; return b ? [fmt.rate(b[0]), fmt.rate(b[1])] : ["–", "–"]; };
  return `<div class="gcap"><span>Docker Networks</span></div><div class="dnets"><table><thead><tr><th>Network</th><th>Driver</th><th>Address Range</th><th>Containers</th><th class="n" data-tip="What the containers on this network sent, per second">Sent</th><th class="n" data-tip="What the containers on this network received, per second">Received</th></tr></thead><tbody>${DNETS.filter(n => n.containers?.length || !["host", "none"].includes(n.name)).map(n => {
    const [tx, rx] = live(n.bridge), cs = (n.containers || []).map(c => c.name + (c.ip ? " " + c.ip : ""));
    return `<tr><td><b>${esc(n.name)}</b>${n.internal ? ` <span class="st warn">Internal</span>` : ""}</td><td>${esc(n.driver || "")}</td><td class="mono">${esc(n.subnet || "–")}</td><td class="dncs" ${cs.length ? `data-tip="${esc(cs.join(", "))}"` : ""}>${cs.length ? esc((n.containers || []).map(c => c.name).join(", ")) : `<span class="muted">None</span>`}</td><td class="n" id="dnt-${esc(n.bridge || n.name)}">${tx}</td><td class="n" id="dnr-${esc(n.bridge || n.name)}">${rx}</td></tr>`;
  }).join("")}</tbody></table></div>`;
}
function renderPerf() {
  renderPerfList();
  loadPinfo();
  const s = LIVE.last, b = $("#perfBody");
  if (!s) { b.innerHTML = ""; return; }
  if (!shownDefs(s).some(d => d.id === perfSel)) { perfSel = "cpu"; renderPerfList(); }
  const [thr, thrCls] = thrText(s.thr), v = parseInt(s.thr || "0", 16), m = s.mem || {};
  if (perfSel === "cpu") {
    b.innerHTML = `<div class="phead"><h2>CPU</h2><div class="model">${esc(INFO.cpu || INFO.model || "")} · ${s.ncpu || "–"} Cores</div></div>
      <div class="gcap"><span>% Utilization</span><div class="tabs"><button class="${cpuMode === "overall" ? "on" : ""}" data-cm="overall">Overall</button><button class="${cpuMode === "cores" ? "on" : ""}" data-cm="cores">Each Core</button></div></div>
      ${cpuMode === "overall" ? `<svg class="g big" id="gMain"></svg>${foot}` : `<div class="cores">${(s.cores || []).map((_, i) => `<div><svg class="g core" id="gCore${i}"></svg><div class="gfoot"><span>Core ${i}</span><span id="coreV${i}"></span></div></div>`).join("")}</div>`}
      ${s.cpus ? `<div class="compo" style="margin-top:18px"><div class="gcap" style="margin-top:0"><span>Where The Time Goes</span><span>% Of All Cores</span></div><div class="bar">${splitShown(s).map(([k, , c]) => `<i id="cb-${k}" style="width:${s.cpus[k] || 0}%;background:var(${c})"></i>`).join("")}</div>
        <div class="legend">${splitShown(s).map(([k, l, c, t]) => `<span data-tip="${t}"><i style="background:var(${c})"></i>${l}<b id="cs-${k}">${(s.cpus[k] || 0).toFixed(1)}%</b></span>`).join("")}</div></div>` : ""}
      <div class="pstats"><div class="bigstats">${stat("Utilization", (s.cpu ?? 0).toFixed(0), "%", "sCpu")}${s.mhz ? stat("Speed", (s.mhz / 1000).toFixed(2), "GHz", "sClk") : ""}${hasTemp(s) ? stat("Temperature", s.temp.toFixed(1), "°C", "sTemp") : ""}
        ${stat("Processes", s.nproc ?? "–", "", "sNp")}${stat("Threads", s.nthr ?? "–", "", "sNt")}${stat("Uptime", fmt.dur(s.up), "", "sUp")}${stat("Switches", fmt.num(s.ctx), "/s", "sCtx")}${stat("Interrupts", fmt.num(s.intr), "/s", "sIntr")}${stat("Load, 1 Min", (s.load?.[0] ?? 0).toFixed(2), "", "sLoad")}</div>
      <dl class="ledger">${s.maxmhz ? `<div><dt>Max Speed</dt><dd>${(s.maxmhz / 1000).toFixed(2)}<span class="unit">GHz</span></dd></div>` : ""}${INFO.virt ? `<div><dt>Runs On</dt><dd class="text">${esc(vmName())}</dd></div>` : ""}<div><dt>Cores</dt><dd>${s.ncpu || "–"}</dd></div>
        <div><dt data-tip="Average number of processes wanting the CPU over 1, 5 and 15 minutes. Below the core count means the CPU keeps up.">Load Average</dt><dd id="sLoads">${(s.load || []).map(x => x.toFixed(2)).join(" · ")}</dd></div>
        ${s.gov ? `<div><dt data-tip="How the CPU speed is chosen. ondemand raises it under load and drops it when idle.">Governor</dt><dd class="text">${esc(s.gov)}</dd></div>` : ""}${INFO.pi ? `<div><dt>Core Voltage</dt><dd>${s.volt ? s.volt.toFixed(3) : "–"}<span class="unit">V</span></dd></div>
        <div><dt>Throttling</dt><dd class="text st ${thrCls}">${thr}</dd></div><div><dt>Under-Voltage</dt><dd class="text st ${v & 0x10001 ? "bad" : "ok"}">${v & 1 ? "Now" : v & 0x10000 ? "Since Boot" : "Never Since Boot"}</dd></div>` : ""}${cpuHw()}</dl></div>`;
    $$("[data-cm]", b).forEach(x => x.onclick = () => { cpuMode = x.dataset.cm; remember("cpuMode", cpuMode); renderPerf(); });
  } else if (perfSel === "mem") {
    const used = memUsed(s), tot = m.total / 1024, cached = m.cached / 1024, free = m.free / 1024;
    b.innerHTML = `<div class="phead"><h2>Memory</h2><div class="model">${(tot / 1024).toFixed(1)} GB usable</div></div><div class="gcap"><span>Memory In Use</span><span>${(tot / 1024).toFixed(1)} GB</span></div><svg class="g big" id="gMain"></svg>${foot}
      <div class="compo" style="margin-top:18px"><div class="gcap" style="margin-top:0"><span>Composition</span></div><div class="bar"><i style="width:${used / tot * 100}%;background:linear-gradient(90deg, ${css("--c-mem")}, ${css("--c-cpu")})"></i><i style="width:${cached / tot * 100}%;background:color-mix(in srgb, ${css("--c-mem")} 30%, transparent)"></i></div>
        <div class="legend"><span><i style="background:${css("--c-mem")}"></i>In Use<b>${fmt.bytes(used * 1048576)}</b></span><span><i style="background:color-mix(in srgb, ${css("--c-mem")} 30%, transparent)"></i>Cached<b>${fmt.bytes(cached * 1048576)}</b></span><span><i style="background:var(--sunken)"></i>Free<b>${fmt.bytes(free * 1048576)}</b></span></div></div>
      <div class="pstats"><div class="bigstats">${stat("In Use", used.toFixed(0), "MB", "sMem")}${stat("Available", (m.avail / 1048576).toFixed(1), "GB", "sAvail")}${stat("Cached", (cached / 1024).toFixed(1), "GB")}${m.buf != null ? stat("Buffers", (m.buf / 1024).toFixed(0), "MB", "sBuf") : ""}${m.slab != null ? stat("Kernel", (m.slab / 1024).toFixed(0), "MB", "sSlab") : ""}${stat("Swap Used", ((m.swap_u || 0) / 1024).toFixed(0), "MB", "sSwap")}${stat("Shared", ((m.shared || 0) / 1024).toFixed(1), "MB")}${m.dirty != null ? stat("Waiting To Write", (m.dirty / 1024).toFixed(1), "MB", "sDirty") : ""}${stat("Page Faults", fmt.num(m.pgf), "/s", "sPgf")}</div>
      <dl class="ledger">${memHw(m)}<div><dt>Swap Size</dt><dd>${fmt.bytes((m.swap_t || 0) * 1024)}</dd></div><div><dt>Biggest User</dt><dd class="text">${(() => { const p = [...PR.list].sort((a, c) => c.mem - a.mem)[0]; return p ? `${esc(p.group || p.name)}, ${fmtMem(p.mem)}` : "–"; })()}</dd></div>
        <div><dt>Out-Of-Memory Kills</dt><dd class="text st ${m.oom ? "bad" : "ok"}">${m.oom ? m.oom + " Since Boot" : "None"}</dd></div></dl></div>`;
  } else if (perfSel === "disk") {
    b.innerHTML = `<div class="phead"><h2>Disk (${esc(s.disk_dev || "")})</h2><div class="model">${esc(INFO.disk || "")}</div></div><div class="gcap"><span>Active Time</span><span>100%</span></div><svg class="g mid" id="gMain"></svg>${foot}
      <div class="gcap"><span>Transfer Rate<span class="key"><i style="background:${css("--c-read")}"></i>Read</span><span class="key"><i style="background:${css("--c-disk")}"></i>Write</span></span><span id="xferMax"></span></div><svg class="g mid" id="gXfer"></svg>${foot}
      <div class="pstats"><div class="bigstats">${stat("Active Time", (s.disk?.busy ?? 0).toFixed(0), "%", "sAct")}${stat("Average Response", (s.disk?.resp ?? 0).toFixed(1), "ms", "sResp")}${stat("Queue", s.disk?.q ?? 0, "", "sQ")}${stat("Read", fmt.rate(s.disk?.r), "", "sRd")}${stat("Write", fmt.rate(s.disk?.w), "", "sWr")}${s.disk?.ri != null ? stat("Operations", fmt.num(s.disk.ri + s.disk.wi), "/s", "sOps") : ""}</div>
      <div class="ledgers"><dl class="ledger" id="driveLedger"></dl><dl class="ledger">${diskHw(s)}</dl></div></div>`;
    renderDriveLedger();
  } else if (perfSel === "net") {
    const w = s.wifi || {};
    b.innerHTML = `<div class="phead"><h2>${s.wifi ? "Wi-Fi" : "Ethernet"}</h2><div class="model">${esc(s.iface || "")}${w.freq ? ` · ${w.freq < 3000 ? "2.4" : "5"} GHz` : ""}</div></div>
      <div class="gcap"><span>Throughput<span class="key"><i style="background:${css("--c-net")}"></i>Receive</span><span class="key"><i style="background:${css("--c-read")}"></i>Send</span></span><span id="netMax"></span></div><svg class="g big" id="gMain"></svg>${foot}
      <div class="pstats"><div class="bigstats">${stat("Send", ((s.net?.tx || 0) * 8 / 1e6).toFixed(2), "Mbit/s", "sNs")}${stat("Receive", ((s.net?.rx || 0) * 8 / 1e6).toFixed(2), "Mbit/s", "sNr")}${w.signal != null ? stat("Signal", w.signal, "dBm", "sSig") : ""}${w.rxrate ? stat("Link Rate", w.rxrate.toFixed(0), "Mbit/s", "sLink") : ""}${s.net?.rxp != null ? stat("Packets In", fmt.num(s.net.rxp), "/s", "sPi") + stat("Packets Out", fmt.num(s.net.txp), "/s", "sPo") : ""}${stat("Dropped", fmt.num(s.net?.drop), "Total", "sDrop")}${s.net?.err != null ? stat("Errors", fmt.num(s.net.err), "Total", "sErr") : ""}</div>
      <dl class="ledger">${w.ssid ? `<div><dt>Network</dt><dd class="text">${esc(w.ssid)}</dd></div>` : ""}<div><dt>IPv4 Address</dt><dd class="text">${esc((INFO.ip || "").split("/")[0])}</dd></div><div><dt>Gateway</dt><dd class="text">${esc(INFO.gateway || "–")}</dd></div>
        ${s.wifi ? `<div><dt data-tip="Power save makes Wi-Fi sleep between packets, which adds delay.">Power Save</dt><dd class="text">${w.powersave ? "On" : "Off"}</dd></div><div><dt>Retries</dt><dd>${fmt.num(w.retries)}</dd></div>` : ""}${netHw(s)}</dl></div>${dockerNets(s)}`;
  } else {
    const pw = s.volt != null, vin = s.vin != null, uvEver = !!(v & 0x10000), vd = vin ? 2 : 3;
    b.innerHTML = `<div class="phead"><h2>${pw ? "Temperature And Power" : "Temperature"}</h2><div class="model">${INFO.pi ? "SoC Sensor" : "CPU Sensor"}${INFO.cooling ? " · " + esc(INFO.cooling) : ""}</div></div><div class="gcap"><span>°C</span><span>90 °C</span></div><svg class="g ${pw ? "mid" : "big"}" id="gMain"></svg><div class="gfoot"><span>60 Seconds</span><span>30 °C</span></div>
      ${pw ? `<div class="gcap"><span>${vin ? "Input Voltage" : "Core Voltage"}</span><span>${vin ? "5.40 V" : "1.10 V"}</span></div><svg class="g mid" id="gVolt"></svg><div class="gfoot"><span>60 Seconds</span><span>${vin ? "4.60 V" : "0.70 V"}</span></div>` : ""}
      <div class="pstats"><div class="bigstats">${stat("Now", (s.temp ?? 0).toFixed(1), "°C", "sT")}${stat("Peak Today", LIVE.peak?.temp?.toFixed(1) ?? "–", "°C", "sPeak")}${stat("Headroom", (80 - (s.temp ?? 0)).toFixed(1), "°C", "sHd")}${pw ? stat(vin ? "Input" : "Core Voltage", (vin ? s.vin : s.volt).toFixed(vd), "V", "sV") + stat("Lowest", "–", "V", "sVlo") + stat("Highest", "–", "V", "sVhi") + (s.watts != null ? stat("Power Draw", s.watts.toFixed(1), "W", "sW") : "") : ""}</div>
      <dl class="ledger">${pw ? `<div><dt data-tip="${vin ? "The firmware raises this alarm when the 5 V input sags too low." : "A Raspberry Pi 4 can't measure its 5 V input. The firmware raises this alarm when it sags below about 4.63 V."}">Supply</dt><dd class="text st ${s.uv ? "bad" : "ok"}" id="sUv">${s.uv ? "Under-Voltage Now" : "OK"}</dd></div><div><dt>Under-Voltage Since Boot</dt><dd class="text st ${uvEver ? "warn" : "ok"}">${uvEver ? "Has Happened" : "Never"}</dd></div>` : ""}${INFO.pi ? `<div><dt>Throttle Flags</dt><dd class="text st ${thrCls}" id="sThr">${thr}</dd></div>` : ""}<div><dt>Soft Limit</dt><dd>80<span class="unit">°C</span></dd></div>${pw ? `<div><dt data-tip="The core voltage follows the CPU speed: it rises under load and drops when idle.">CPU Speed</dt><dd><span id="sPclk">${((s.mhz || 0) / 1000).toFixed(2)}</span><span class="unit">GHz</span></dd></div>` : ""}</dl></div>`;
  }
  drawPerf();
}
async function renderDriveLedger() {
  if (!DRIVE) { try { DRIVE = await api("/api/storage"); } catch { DRIVE = {}; } }
  const el = $("#driveLedger"); if (!el) return;
  const d = (DRIVE.drives || []).find(x => x.name === LIVE.last?.disk_dev) || {};
  const sp = DRIVE.speed;
  el.innerHTML = ledger([
    d.size ? ["Capacity", fmt.bytes(d.size)] : null, d.model ? ["Model", esc(d.model)] : null,
    d.usb ? ["Connection", `USB ${esc(d.usb.usb)} · ${d.usb.speed >= 5000 ? (d.usb.speed / 1000) + " Gbit/s" : d.usb.speed + " Mbit/s"}`] : d.tran ? ["Connection", esc(d.tran.toUpperCase())] : INFO.virt ? ["Connection", "Virtual Disk"] : null,
    d.usb ? ["Driver", esc(d.usb.driver), d.usb.driver === "uas" ? "" : "warn", d.usb.driver === "uas" ? "" : "This drive uses the slower usb-storage driver, not UAS."] : null,
    sp && sp.read != null && sp.write != null ? ["Measured", `Read ${sp.read} · Write ${sp.write} MB/s`, sp.write < 20 ? "warn" : "", "From the last drive speed test in Storage."] : ["Measured", "Not tested yet · Storage"],
  ]);
}
function drawPerf() {
  const g = $("#gMain"), s = LIVE.last; if (!s) return;
  if (perfSel === "cpu") { if (cpuMode === "overall") drawSvg(g, [[series(x => x.cpu), "--c-cpu"]], 100, { n: N, names: ["CPU"], fmt: v => v.toFixed(0) + " %" }); else (s.cores || []).forEach((_, i) => { drawSvg($("#gCore" + i), [[series(x => x.cores?.[i]), "--c-cpu"]], 100, { n: N, names: [`Core ${i}`], fmt: v => v.toFixed(0) + " %" }); const e = $("#coreV" + i); if (e) e.textContent = (s.cores[i] ?? 0).toFixed(0) + "%"; }); }
  else if (perfSel === "mem") drawSvg(g, [[series(memUsed), "--c-mem"]], s.mem.total / 1024, { n: N, names: ["In Use"], fmt: v => v.toFixed(2) + " GB" });
  else if (perfSel === "disk") {
    drawSvg(g, [[series(x => x.disk?.busy), "--c-disk"]], 100, { n: N, names: ["Active"], fmt: v => v.toFixed(0) + " %" });
    const r = series(x => (x.disk?.r || 0) / 1048576), w = series(x => (x.disk?.w || 0) / 1048576), mx = Math.max(1, ...r, ...w) * 1.15;
    drawSvg($("#gXfer"), [[r, "--c-read", false], [w, "--c-disk"]], mx, { n: N, names: ["Read", "Write"], fmt: v => v.toFixed(2) + " MB/s" }); const e = $("#xferMax"); if (e) e.textContent = mx.toFixed(1) + " MB/s";
  } else if (perfSel === "net") {
    const rx = series(x => (x.net?.rx || 0) * 8 / 1e6), tx = series(x => (x.net?.tx || 0) * 8 / 1e6), mx = Math.max(1, ...rx, ...tx) * 1.15;
    drawSvg(g, [[rx, "--c-net"], [tx, "--c-read", false]], mx, { n: N, names: ["Receive", "Send"], fmt: v => v.toFixed(2) + " Mbit/s" }); const e = $("#netMax"); if (e) e.textContent = mx.toFixed(1) + " Mbit/s";
  } else if (g) {
    drawSvg(g, [[series(x => x.temp), "--c-temp"]], 90, { min: 30, limit: 80, n: N, names: ["Temperature"], fmt: v => v.toFixed(1) + " °C" });
    const gv = $("#gVolt");
    if (gv) {
      const vin = s.vin != null, d = series(x => vin ? x.vin : x.volt);
      drawSvg(gv, [[d, "--c-power"]], vin ? 5.4 : 1.1, vin ? { min: 4.6, limit: 4.63, limitText: "Under-Voltage Below 4.63 V", n: N, names: ["Input"], fmt: v => v.toFixed(2) + " V" } : { min: 0.7, n: N, names: ["Core"], fmt: v => v.toFixed(3) + " V" });
      const ok = d.filter(x => x != null), e1 = $("#sVlo"), e2 = $("#sVhi");
      if (ok.length && e1 && e2) { e1.textContent = Math.min(...ok).toFixed(vin ? 2 : 3); e2.textContent = Math.max(...ok).toFixed(vin ? 2 : 3); }
    }
  }
}
function updatePerfNumbers(s) {
  const set = (id, v) => { const e = $(id); if (e) e.textContent = v; }, m = s.mem || {};
  set("#sCpu", (s.cpu ?? 0).toFixed(0)); set("#sClk", ((s.mhz || 0) / 1000).toFixed(2)); set("#sTemp", hasTemp(s) ? s.temp.toFixed(1) : "–"); set("#sNp", s.nproc); set("#sNt", s.nthr); set("#sUp", fmt.dur(s.up));
  set("#sCtx", fmt.num(s.ctx)); set("#sIntr", fmt.num(s.intr)); set("#sLoad", (s.load?.[0] ?? 0).toFixed(2)); set("#sLoads", (s.load || []).map(x => x.toFixed(2)).join(" · "));
  set("#sMem", memUsed(s).toFixed(0)); set("#sAvail", (m.avail / 1048576).toFixed(1)); set("#sSwap", ((m.swap_u || 0) / 1024).toFixed(0)); set("#sPgf", fmt.num(m.pgf));
  set("#sAct", (s.disk?.busy ?? 0).toFixed(0)); set("#sResp", (s.disk?.resp ?? 0).toFixed(1)); set("#sQ", s.disk?.q ?? 0); set("#sRd", fmt.rate(s.disk?.r)); set("#sWr", fmt.rate(s.disk?.w));
  set("#sNs", ((s.net?.tx || 0) * 8 / 1e6).toFixed(2)); set("#sNr", ((s.net?.rx || 0) * 8 / 1e6).toFixed(2)); set("#sSig", s.wifi?.signal); set("#sLink", s.wifi?.rxrate?.toFixed(0)); set("#sDrop", fmt.num(s.net?.drop));
  if (s.cpus) SPLIT.forEach(([k]) => { const v = s.cpus[k] || 0, bar = $("#cb-" + k); if (bar) bar.style.width = v + "%"; set("#cs-" + k, v.toFixed(1) + "%"); });
  set("#sBuf", ((m.buf || 0) / 1024).toFixed(0)); set("#sSlab", ((m.slab || 0) / 1024).toFixed(0)); set("#sDirty", ((m.dirty || 0) / 1024).toFixed(1)); set("#sMajf", fmt.num(m.majf));
  if (m.swin != null) set("#sSwio", `In ${fmt.rate(m.swin)} · Out ${fmt.rate(m.swout)}`);
  if (s.disk?.ri != null) { set("#sOps", fmt.num(s.disk.ri + s.disk.wi)); set("#sRw", `Reads ${fmt.num(s.disk.ri)} · Writes ${fmt.num(s.disk.wi)}`); } if (s.disk?.rt != null) set("#sDtot", `Read ${fmt.bytes(s.disk.rt)} · Written ${fmt.bytes(s.disk.wt)}`);
  set("#sPi", fmt.num(s.net?.rxp)); set("#sPo", fmt.num(s.net?.txp)); set("#sErr", fmt.num(s.net?.err)); if (s.net?.rxt != null) set("#sNtot", `Received ${fmt.bytes(s.net.rxt)} · Sent ${fmt.bytes(s.net.txt)}`);
  Object.entries(s.brs || {}).forEach(([br, b]) => { set("#dnt-" + CSS.escape(br), fmt.rate(b[0])); set("#dnr-" + CSS.escape(br), fmt.rate(b[1])); });
  if (hasTemp(s)) { set("#sT", s.temp.toFixed(1)); set("#sHd", (80 - s.temp).toFixed(1)); } set("#sPeak", LIVE.peak?.temp?.toFixed(1) ?? "–"); set("#sThr", thrText(s.thr)[0]);
  if (s.volt != null) { set("#sV", (s.vin ?? s.volt).toFixed(s.vin != null ? 2 : 3)); set("#sPclk", ((s.mhz || 0) / 1000).toFixed(2)); if (s.watts != null) set("#sW", s.watts.toFixed(1));
    const e = $("#sUv"); if (e) { e.textContent = s.uv ? "Under-Voltage Now" : "OK"; e.className = "text st " + (s.uv ? "bad" : "ok"); } }
}
onLive((s, hello) => { if (current !== "performance") return; if (hello || !$("#gMain") && !$("#gCore0")) renderPerf(); else { renderPerfList(); drawPerf(); updatePerfNumbers(s); } });
addEventListener("resize", () => { if (current === "performance") { renderPerfList(); drawPerf(); } });
VIEWS.performance = { enter: () => { DRIVE = null; PINFO = null; DNETS = null; renderPerf(); }, theme: () => renderPerf() };

// ===================== containers =====================
// the column headings sit right under the locked toolbar, however tall it is (it wraps on small screens)
new ResizeObserver(() => { const h = $("#ctHead"); h.parentElement.style.setProperty("--cth", h.offsetHeight + "px"); }).observe($("#ctHead"));
const CT = { list: [], sel: new Set(), focus: UI.ct || null, tab: "logs", follow: true, es: null, filter: "", timer: null, pull: null, inspect: {} };
const POLICY = { "unless-stopped": "Unless Stopped", always: "Always", "on-failure": "On Failure", no: "Never" };
async function loadCts() {
  // One at a time, so a slow server never gets a pile of them. Asked again while one runs (after Stop, say),
  // it reads once more when that one ends, so the list always shows the result.
  if (CT.loading) return CT.queued ||= CT.loading.then(() => { CT.queued = null; return loadCts(); });
  CT.loading = load(null, () => api("/api/containers")).finally(() => { CT.loading = null; });
  const d = await CT.loading; if (!d) return;
  CT.list = d.containers || [];
  if (!CT.focus || !CT.list.some(c => c.name === CT.focus)) CT.focus = CT.list[0]?.name || null;
  const run = CT.list.filter(c => c.state === "running").length;
  $("#ctAside").textContent = `${run} of ${CT.list.length} Running · Docker ${d.version || ""}`;
  setBadge("containers", CT.list.length);
  renderCts();
  if (!CT.upd && !CT.updBusy) loadImgUpd(false);
  if (typeof auLoad === "function") auLoad();
}
// Image updates: does each image's registry have a newer one? Checked from the server, cached 6 hours.
async function loadImgUpd(fresh) {
  CT.updBusy = true; const b = $("#btnUpd"); if (b) { b.disabled = true; b.classList.add("busy"); }
  try { const d = await api("/api/images/updates" + (fresh ? "?fresh=1" : "")); CT.upd = d.images || {}; CT.updAt = d.checked; }
  catch (e) { if (fresh) toast(e.message, "bad"); }
  CT.updBusy = false; if (b) { b.disabled = false; b.classList.remove("busy"); }
  if (current === "containers") renderCts();
  if (fresh && CT.upd) { const n = CT.list.filter(c => ["update", "recreate"].includes(updState(c)?.[0])).length; toast(n ? `${n} container${n > 1 ? "s have" : " has"} an image update` : "All images are up to date", n ? "warn" : "ok"); }
}
function updState(c) {
  const u = CT.upd?.[c.image]; if (!u) return null;
  if (u.state === "current" && u.id && c.image_id && u.id !== c.image_id) return ["recreate", "Recreate To Update", "warn", "The newer image is already downloaded. Recreate the container to start using it."];
  if (u.state === "current") return ["current", "Up To Date", "ok", u.why];
  if (u.state === "update") return ["update", "Update Available", "warn", "The registry has a newer image for this tag. Pull Latest Images, then recreate the container."];
  if (u.state === "unknown") return ["unknown", "Can't Check", "off", u.why];
  return null;
}
// Small round marks: green tick, amber "!" (update), grey "?" (can't check). The words are in the tip.
const UPD_MARK = {
  ok: `<path d="M4.6 8.3l2.2 2.2 4.6-4.8" fill="none" stroke="#fff" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>`,
  warn: `<path d="M8 4.2v4.6" stroke="#fff" stroke-width="2" stroke-linecap="round"/><circle cx="8" cy="11.7" r="1.15" fill="#fff"/>`,
  off: `<path d="M6.1 6.3a1.95 1.95 0 1 1 2.7 1.8c-.5.2-.8.6-.8 1.1v.3" fill="none" stroke="#fff" stroke-width="1.6" stroke-linecap="round"/><circle cx="8" cy="11.9" r="1" fill="#fff"/>`,
};
const updBadge = c => { const u = updState(c); return u ? `<span class="ibadge ${u[2]}" role="img" aria-label="${u[1]}" data-tip="${esc(u[1] + ": " + u[3])}"><svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="8" fill="currentColor"/>${UPD_MARK[u[2]]}</svg></span>` : ""; };
function ctLive(c) {
  const cg = "c:" + c.id, ps = PR.list.filter(p => p.cg === cg);
  return { cpu: sumk(ps, "cpu"), mem: sumk(ps, "mem"), net: netOf(cg) };
}
// the list, narrowed to one deployment when its tag was clicked
const ctShown = () => CT.stack ? CT.list.filter(c => c.compose === CT.stack) : CT.list;
function renderCts() {
  if (CT.focus) remember("ct", CT.focus);
  if (!CT.list.length) { $("#ctBody").innerHTML = emptyRow(9, "No containers on this server yet."); $("#bulk").hidden = true; renderCtLower(); return; }
  $("#ctBody").innerHTML = ctShown().map(c => {
    const run = c.state === "running", paused = c.state === "paused", lv = ctLive(c);
    const nets = Object.entries(c.networks || {});
    const self = c.name === "pi-pilot";
    const tone = run ? (c.health === "unhealthy" ? "is-warn" : "") : paused ? "is-paused" : "is-stopped";
    return `<tr class="ct-row ${tone} ${c.name === CT.focus ? "sel" : ""}" data-ct="${esc(c.name)}">
      <td><input type="checkbox" class="ck" data-ck="${esc(c.name)}" ${CT.sel.has(c.name) ? "checked" : ""} aria-label="Select ${esc(c.name)}"></td>
      <td><span class="name">${esc(c.name)}</span>${typeof stackTag === "function" ? stackTag(c) : ""}${self ? `<span class="lock" data-tip="This app. It can be restarted, not stopped.">${ico("lock")}</span>` : ""}${updBadge(c)}<span class="sub">${esc(c.image)}</span></td>
      <td>${run ? stOk("Running") : paused ? stWarn("Paused") : stOff(c.state === "exited" ? `Stopped (Exit ${c.exit})` : fmt.title(c.state))}<span class="sub2">${!run ? "–" : c.health ? (c.health === "healthy" ? "Healthy" : `<span class="warn">${esc(fmt.title(c.health))}</span>`) : '<span data-tip="This image has no health check, so only running or stopped is known.">No Health Check</span>'}</span></td>
      <td class="ctnet">${ctNet(c, nets)}</td>
      <td class="n">${run ? lv.cpu.toFixed(1) + "%" : "–"}</td><td class="n">${run ? fmtMem(lv.mem) : "–"}</td>
      <td class="n">${c.restarts ? `<span class="warn">${c.restarts}</span>` : 0}</td><td class="n">${run ? fmt.dur(Date.now() / 1000 - Date.parse(c.started) / 1000) : "–"}</td>
      <td class="acts"><span class="ct-act">
        ${run || paused ? `<button class="iconbtn danger" data-tip="${self ? "Pi Pilot can't stop itself" : "Stop"}" data-act="stop" data-name="${esc(c.name)}" ${self ? "disabled" : ""}>${ico("stop")}</button>` : `<button class="iconbtn" data-tip="Start" data-act="start" data-name="${esc(c.name)}">${ico("play")}</button>`}
        <button class="iconbtn" data-tip="Restart" data-act="restart" data-name="${esc(c.name)}" ${run ? "" : "disabled"}>${ico("restart")}</button>
        <button class="iconbtn" data-tip="Open A Shell Inside" data-act="shell" data-name="${esc(c.name)}" ${run ? "" : "disabled"}>${ico("terminal")}</button>
        ${typeof auBtn === "function" ? auBtn(c) : ""}<button class="iconbtn" data-tip="More" data-more="${esc(c.name)}" data-menu-btn>${ico("dots")}</button></span></td></tr>`;
  }).join("");
  for (const n of [...CT.sel]) if (!CT.list.some(c => c.name === n)) CT.sel.delete(n);
  const n = CT.sel.size; $("#bulk").hidden = !n; $("#bulkCount").textContent = `${n} Selected`;
  $("#ckAll").checked = n > 0 && n === CT.list.length; $("#ckAll").indeterminate = n > 0 && n < CT.list.length;
  if (typeof auCount === "function") auCount();
  renderCtLower();
}
const ctByName = n => CT.list.find(c => c.name === n);
async function ctDo(name, a, msg) { const ok = await act(`/api/containers/${encodeURIComponent(name)}/${a}`, {}, msg); await loadCts(); return ok; }
function ctRestart(name) { return confirmDo(`Restart ${name}?`, "<p>Stops and starts it again, usually within 5 seconds.</p>", "Restart", "btn primary", async () => { await api(`/api/containers/${encodeURIComponent(name)}/restart`, {}); toast(`${name} restarted`, "ok"); loadCts(); }); }
async function ctAction(a, name) {
  const c = ctByName(name); if (!c) return;
  if (a === "compose") return openCompose(c.compose);
  if (a === "stop") return confirmDo(`Stop ${name}?`, `<p>It stays stopped until you start it again${c.policy === "always" ? ", or until Docker or the server restarts (its policy is Always)" : ""}.</p>`, "Stop", "btn solid-danger", async () => { await api(`/api/containers/${encodeURIComponent(name)}/stop`, {}); toast(`${name} stopped`, "ok"); loadCts(); });
  if (a === "restart") return ctRestart(name);
  if (a === "start" || a === "unpause" || a === "pause") return ctDo(name, a, `${name} ${a === "pause" ? "paused" : a === "unpause" ? "resumed" : "started"}`);
  if (a === "shell") return openTerm("ct", name);
  if (a === "logs") { CT.focus = name; setCtTab("logs"); renderCts(); return; }
  if (a === "auto") return auOpen(name);
  if (a === "inspect") { CT.focus = name; setCtTab("details"); renderCts(); return; }
  if (a === "pull") return startPull([name]);
  if (a === "recreate") return confirmDo(`Recreate ${name}?`, `<p>Replaces the container with a new one from the newest local copy of <span class="mono">${esc(c.image)}</span>, keeping its settings, volumes and networks.</p><ul><li>It is down for a few seconds.</li><li>Pull the latest image first to get a newer version.</li></ul>`, "Recreate", "btn primary", async () => {
    const d = await api(`/api/containers/${encodeURIComponent(name)}/recreate`, {});
    $("#pull").hidden = false; jobBox($("#pull"), d.job, { title: `Recreate ${name}`, onDone: () => loadCts() });
  });
  if (a === "policy") {
    const items = Object.entries(POLICY).map(([v, label]) => `<label><input type="radio" name="pol" value="${v}" ${c.policy === v ? "checked" : ""}> ${label}<span class="muted">${{ "unless-stopped": "Starts at boot unless you stopped it", always: "Always starts, even after you stop it and Docker restarts", "on-failure": "Restarts only when it crashes", no: "Never restarts by itself" }[v]}</span></label>`).join("");
    return confirmDo(`Restart Policy For ${name}`, `<p>What Docker does when the container stops or the server restarts.</p><div class="prio">${items}</div>`, "Apply", "btn primary", async body => {
      const v = $("input[name=pol]:checked", body)?.value; if (!v) throw new Error("Pick a policy");
      await api(`/api/containers/${encodeURIComponent(name)}/policy`, { policy: v }); toast(`${name}: ${POLICY[v]}`, "ok"); loadCts();
    });
  }
  if (a === "remove" && c.stack_pp && c.compose) {
    // Part of a deployment made in Pi Pilot: the whole deployment is what should go, so say so, and make removing
    // just this one a deliberate choice (type its name). Nothing brings it back by itself.
    const dep = c.compose;
    const p = dlg({ title: `Remove ${name}?`, html: `<div class="au-note warn" style="margin-top:0">${ico("alert")}<div><b>${esc(name)} is part of the deployment ${esc(dep)}, made in Pi Pilot.</b>
        <p style="margin:6px 0 0">Removing only this container leaves the rest of ${esc(dep)} in place: its other containers, networks, volumes and compose file. Nothing recreates it by itself; it stays gone until ${esc(dep)} is deployed again.</p></div></div>
      <p style="margin:16px 0 8px">To take the whole deployment away, use <b>Delete Deployment</b> instead.</p>
      <p style="margin:0 0 16px"><button class="btn sm" id="rmWhole">${ico("trash")}Delete The Whole Deployment…</button></p>
      <label class="field"><span>To remove only this container, type <b class="mono">${esc(name)}</b></span><input class="search plainin mono" id="rmType" autocomplete="off" spellcheck="false"></label>`,
      ok: "Remove This Container", cls: "btn solid-danger", run: async () => {
        if ($("#rmType").value.trim() !== name) throw new Error(`Type ${name} to remove it`);
        await api(`/api/containers/${encodeURIComponent(name)}/remove`, {}); toast(`${name} removed`, "ok"); CT.sel.delete(name); loadCts();
      } });
    const ok = $("#dOk"), inp = $("#rmType");
    ok.disabled = true;
    inp.addEventListener("input", () => { ok.disabled = inp.value.trim() !== name; });
    $("#rmWhole").addEventListener("click", () => depAction("delete", dep));
    setTimeout(() => inp.focus(), 50);
    return p;
  }
  if (a === "remove") return dlg({ title: `Remove ${name}?`, html: `<p>Deletes the container. Its image and named volumes stay, so it can be created again from its compose file.</p>${c.compose ? `<ul><li>It belongs to compose project <b>${esc(c.compose)}</b>. Run <span class="mono">docker compose up -d</span> in its folder to bring it back.</li></ul>` : "<ul><li>It was not created with compose: you'd need its original run command to bring it back.</li></ul>"}<label class="ack"><input type="checkbox" class="ck" data-ack> I understand the container is deleted.</label>`, ok: "Remove", cls: "btn solid-danger", run: async () => { await api(`/api/containers/${encodeURIComponent(name)}/remove`, {}); toast(`${name} removed`, "ok"); CT.sel.delete(name); loadCts(); } });
}
$("#ctBody").addEventListener("click", e => {
  const ck = e.target.closest("[data-ck]"); if (ck) { ck.checked ? CT.sel.add(ck.dataset.ck) : CT.sel.delete(ck.dataset.ck); renderCts(); return; }
  const a = e.target.closest("[data-act]"); if (a) { if (!a.disabled) ctAction(a.dataset.act, a.dataset.name); return; }
  const m = e.target.closest("[data-more]"); if (m) { ctMenu(m.dataset.more, m); return; }
  const row = e.target.closest("tr[data-ct]"); if (row && row.dataset.ct !== CT.focus) { CT.focus = row.dataset.ct; renderCts(); }
});
$("#ctBody").addEventListener("contextmenu", e => { const row = e.target.closest("tr[data-ct]"); if (!row) return; e.preventDefault(); e.stopPropagation(); CT.focus = row.dataset.ct; renderCts(); ctMenu(row.dataset.ct, null, e.clientX, e.clientY); });
function ctMenu(name, btn, x, y) {
  const c = ctByName(name); if (!c) return;
  const run = c.state === "running", paused = c.state === "paused", self = name === "pi-pilot";
  const up = run || paused;   // a paused container can be stopped or restarted, not started
  const html = `<button data-v="${up ? "stop" : "start"}" ${self && up ? "disabled" : ""}>${up ? "Stop…" : "Start"}</button><button data-v="restart" ${up ? "" : "disabled"}>Restart…</button><button data-v="shell" ${run ? "" : "disabled"}>Open Shell Inside</button><hr>${document.body.classList.contains("ro") ? "" : c.compose ? `<button data-v="compose">${stackBy(c) === "portainer" ? "View Compose…" : "Compose…"}<kbd>${esc(c.compose)}</kbd></button><hr>` : `<button disabled data-tip="Not started from a compose file or a Portainer stack, so there's no file to show. Use + Deploy to make it one.">Compose…<kbd>None</kbd></button><hr>`}
    <button data-v="${c.state === "paused" ? "unpause" : "pause"}" ${self || !(run || c.state === "paused") ? "disabled" : ""}>${c.state === "paused" ? "Resume" : "Pause"}</button><button data-v="pull">Pull Latest Image</button><button data-v="auto">Auto-Update…</button><button data-v="recreate">Recreate With Latest Image…</button><button data-v="policy">Restart Policy…</button><button data-v="inspect">Details</button><hr><button data-v="remove" class="danger" ${self ? "disabled" : ""}>Remove Container…</button>`;
  // Read Only: only what looks, nothing that changes (the server refuses those anyway)
  const items = document.body.classList.contains("ro") ? '<button data-v="auto">Auto-Update…</button>' : html;
  if (btn) menuAt(btn, items, v => ctAction(v, name)); else openMenu(items, x, y, v => ctAction(v, name));
}
$("#ckAll").onchange = e => { CT.list.forEach(c => e.target.checked ? CT.sel.add(c.name) : CT.sel.delete(c.name)); renderCts(); };
$("#bulkClear").onclick = () => { CT.sel.clear(); renderCts(); };
$("#bulk").addEventListener("click", e => {
  const b = e.target.closest("[data-bulk]"); if (!b) return;
  const a = b.dataset.bulk, names = [...CT.sel].filter(n => !(n === "pi-pilot" && ["stop", "pause"].includes(a)));
  if (!names.length) return;
  const run = async () => { for (const n of names) await api(`/api/containers/${encodeURIComponent(n)}/${a}`, {}).catch(err => toast(`${n}: ${err.message}`, "bad")); toast(`${fmt.title(a)}: ${names.join(", ")}`, "ok"); loadCts(); };
  if (a === "stop" || a === "restart") confirmDo(`${fmt.title(a)} ${names.length} Container${names.length > 1 ? "s" : ""}?`, `<p>${names.map(esc).join(", ")} will ${a === "stop" ? "stay stopped until started again" : "stop and start again, usually within 5 seconds each"}.</p>`, fmt.title(a), a === "stop" ? "btn solid-danger" : "btn primary", run);
  else run();
});
function setCtTab(t) { CT.tab = t; $$("#ctTabs button").forEach(x => x.classList.toggle("on", x.dataset.ct === t)); }
$$("#ctTabs button").forEach(b => b.onclick = () => { setCtTab(b.dataset.ct); renderCtLower(); });
$$("#followTabs button").forEach(b => b.onclick = () => { $$("#followTabs button").forEach(x => x.classList.toggle("on", x === b)); CT.follow = b.dataset.f === "1"; if (CT.follow) $("#ctLog").scrollTop = 1e6; });
$("#ctFilter").oninput = e => { CT.filter = e.target.value.trim().toLowerCase(); CT.shown = null; renderCtLower(); };
$("#ctDl").onclick = () => { if (CT.focus) location.href = sUrl(`/api/containers/${encodeURIComponent(CT.focus)}/logs.txt`); };
function renderCtLower() {
  const c = ctByName(CT.focus);
  $("#ctFilter").hidden = $("#followTabs").hidden = $("#ctDl").hidden = CT.tab !== "logs";
  $("#ctMax").hidden = CT.tab !== "perf"; if (CT.tab !== "perf") ctFull(false);
  if (!c) { $("#logName").textContent = "–"; $("#logMeta").textContent = ""; $("#ctLog").innerHTML = ""; CT.es?.close(); CT.es = null; CT.shown = null; return; }
  $("#logName").textContent = c.name;
  $("#logMeta").textContent = `${c.image} · ${c.netmode === "host" ? "host network" : Object.entries(c.networks || {}).map(([n, ip]) => `${n} ${ip}`).join(", ")} · restart ${(POLICY[c.policy] || c.policy).toLowerCase()}`;
  $("#ctLog").hidden = CT.tab !== "logs"; $("#ctFacts").hidden = CT.tab !== "details"; $("#ctUpd").hidden = CT.tab !== "updates"; $("#ctPerf").hidden = CT.tab !== "perf";
  if (CT.tab === "perf") { CT.es?.close(); CT.es = null; CT.shown = null; ctPerf(c, true); return; }
  if (CT.tab === "updates") { CT.es?.close(); CT.es = null; CT.shown = null; $("#ctUpd").innerHTML = typeof auLower === "function" ? auLower(c) : ""; return; }
  if (CT.tab === "logs") {
    const key = c.name + "|" + CT.filter;
    if (CT.shown === key && CT.es) return;
    CT.es?.close(); CT.shown = key; $("#ctLog").innerHTML = "";
    CT.es = stream(`/api/containers/${encodeURIComponent(c.name)}/logs?tail=300`, {
      line: l => { if (CT.follow || $("#ctLog").scrollTop + $("#ctLog").clientHeight < $("#ctLog").scrollHeight - 30) appendLog($("#ctLog"), l, CT.filter); },
      end: () => { CT.es?.close(); CT.es = null; $("#ctLog").insertAdjacentHTML("beforeend", `<div class="muted"><span class="t"></span><span>Log ended: the container stopped.</span></div>`); },
    });
  } else {
    CT.es?.close(); CT.es = null; CT.shown = null;
    $("#ctFacts").innerHTML = [
      [["Image", c.image], ["Created", fmt.when(Date.parse(c.created) / 1000)], ["Started", c.state === "running" ? fmt.when(Date.parse(c.started) / 1000) : "–"], ["Restart Policy", POLICY[c.policy] || c.policy], ["Restarts", c.restarts]],
      [["Network", c.netmode], ["Address", Object.values(c.networks || {}).join(", ") || (c.netmode === "host" ? "The server's own" : "–")], ["Published Ports", c.ports?.length ? c.ports.map(p => `${p.host} → ${p.container}`).join(", ") : "None"], ["Volumes And Folders", `${c.mounts} mounted`], ["Compose Project", c.compose || "–"]],
      [["Command", c.cmd || "–"], ["Environment", `${c.env} variables · values hidden`], ["Memory Limit", c.mem_limit ? fmt.bytes(c.mem_limit) : "None"], ["CPU Limit", c.cpus ? c.cpus + " CPUs" : "None"], ["Logs", `${c.log}${c.log_opts?.["max-size"] ? ` · ${c.log_opts["max-size"]} × ${c.log_opts["max-file"] || 1}` : " · no size limit"}`]],
    ].map(col => `<dl class="ledger">${col.map(([k, v]) => `<div><dt>${k}</dt><dd class="text">${esc(String(v))}</dd></div>`).join("")}</dl>`).join("");
  }
}
// ----- image pull with progress -----
async function startPull(names) {
  if (CT.pull) { toast("A pull is already running"); return; }
  try {
    const d = await api("/api/images/pull", names ? { names } : {});
    CT.pull = d.job; $("#btnPull").disabled = true; $("#pull").hidden = false;
    let prog = { items: [] }, info = { state: "running" };
    const render = () => renderPull(prog.items || [], info);
    $("#pull").onclick = async e => {
      if (e.target.closest("#pullCancel")) await act(`/api/jobs/${CT.pull}/cancel`, {});
      if (e.target.closest("#pullClose")) $("#pull").hidden = true;
      const rc = e.target.closest("[data-recreate]"); if (rc) { for (const n of rc.dataset.recreate.split(",")) await ctAction("recreate", n); }
    };
    followJob(d.job, {
      info(x) { info = x; prog = x.progress || prog; render(); },
      progress(p) { prog = p; render(); },
      done(x) { info = x; prog = x.progress || prog; CT.pull = null; $("#btnPull").disabled = false; render(); const f = x.result?.fresh || []; toast(x.state !== "ok" ? `Pull ${x.state}` : f.length ? `${f.length} newer image${f.length > 1 ? "s" : ""} downloaded` : "All images are up to date", x.state === "ok" ? "ok" : "bad");  CT.upd = null; loadCts(); },
      lost() { CT.pull = null; $("#btnPull").disabled = false; },
    });
  } catch (e) { toast(e.message, "bad"); }
}
function renderPull(its, info) {
  const done = info.state !== "running";
  const pctOf = i => i.stage === "same" || i.stage === "done" ? 100 : i.total ? (i.dl * .5 + i.ex * .5) / i.total * 100 : i.stage === "check" ? 5 : 0;
  const totalB = its.reduce((a, i) => a + (i.total || 0), 0), doneB = its.reduce((a, i) => a + (i.dl || 0), 0);
  const pct = its.length ? its.reduce((a, i) => a + pctOf(i) * ((i.total || 0) + 8e6), 0) / its.reduce((a, i) => a + (i.total || 0) + 8e6, 0) : 0;
  const cur = its.find(i => ["check", "dl", "ex"].includes(i.stage));
  const fresh = info.result?.fresh || [];
  const head = done
    ? (info.state !== "ok" ? `<b>Pull ${info.state === "cancelled" ? "Cancelled" : "Failed"}</b>${info.error ? `<span class="bad">${esc(info.error)}</span>` : ""}` : `<b>Pull Finished</b><span class="num">${fresh.length ? `${fresh.length} newer image${fresh.length > 1 ? "s" : ""} · ${fmt.bytes(info.result.bytes)}` : "Everything was up to date"}</span>`)
    : `<b>Pulling Latest Images</b><span class="num">${pct.toFixed(0)}% · ${cur?.stage === "ex" ? "writing to disk" : cur?.stage === "dl" ? `${fmt.bytes(doneB)} of ${fmt.bytes(totalB)}` : "checking"}</span>`;
  const btns = done ? `${fresh.length ? `<button class="btn sm primary" data-recreate="${esc(fresh.join(","))}">Recreate ${fresh.length} Container${fresh.length > 1 ? "s" : ""}…</button>` : ""}<button class="btn sm" id="pullClose">Close</button>` : `<button class="btn sm" id="pullCancel">Cancel</button>`;
  const st = i => {
    if (i.stage === "wait") return "Waiting";
    if (i.stage === "check") return "Checking registry";
    if (i.stage === "same") return `Up To Date<small>no download</small>`;
    if (i.stage === "dl") return `${fmt.bytes(i.dl)} / ${fmt.bytes(i.total)}<small>${fmt.rate(i.speed)} · downloading</small>`;
    if (i.stage === "ex") return `${i.lt ? `Unpacking ${Math.min(i.ld + 1, i.lt)} of ${i.lt} Layers` : "Unpacking"}<small>${i.ex ? `${fmt.bytes(i.ex)} of ${fmt.bytes(i.total)} written` : `${fmt.bytes(i.total)} downloaded`}${i.ex_size ? ` · this layer ${fmt.bytes(i.ex_size)}, ${i.ex_secs || 0} s` : " · writing to disk"}</small>`;
    if (i.stage === "error") return `<span class="bad">Failed</span><small>${esc(i.error || "")}</small>`;
    return `<span class="ok">Downloaded</span><small>${fmt.bytes(i.total)} · newer image</small>`;
  };
  $("#pull").innerHTML = `<div class="pull-head">${head}<div class="btns">${btns}</div></div>
    <div class="pbar total ${done ? (info.state === "ok" ? "done" : "idle") : ""}"><i style="width:${done && info.state === "ok" ? 100 : pct}%"></i></div>
    ${its.map(i => `<div class="pull-row"><span><b>${esc(i.names.join(", "))}</b><code>${esc(i.image)}</code></span><div class="pbar ${i.stage === "done" || i.stage === "same" ? "done" : i.stage === "wait" ? "idle" : ""}"><i style="width:${pctOf(i)}%"></i></div><span class="stat">${st(i)}</span></div>`).join("")}`;
}
$("#btnPull").onclick = () => startPull();
$("#btnUpd").onclick = () => loadImgUpd(true);
// The broom: scan images, networks and volumes no container uses (with an animation: measuring can take a
// while on a slow disk), then list them grouped, with a tick box each. Images and networks start ticked; volumes
// hold data, so each one is ticked by hand, and turns red with a can't-undo warning when it is.
const CLEAN_KINDS = [["images", "Images", "box"], ["networks", "Networks", "route"], ["volumes", "Volumes", "drive"]];
$("#btnPrune").onclick = async () => {
  if (CT.pull) return toast("Wait for the image download to finish first", "bad");
  dlg({ title: "Clean Up Docker", ok: "", cancel: "Cancel",
    html: `<div class="cscan">
      <div class="cs-head">${ico("broom", "ico cs-broom")}<div><b id="csTitle">Scanning Docker…</b><small>Images, networks and volumes no container uses, running or stopped.</small></div></div>
      <div class="cs-cards">${CLEAN_KINDS.map(([k, label, icon]) => `<div class="cs-card" data-sl="${k}"><div class="cs-ring">${ico(icon)}</div><b>${label}</b><em>Scanning…</em></div>`).join("")}</div>
      <div class="cs-bar"><i></i></div></div>` });
  $("#dialog").classList.add("compact");          // small while scanning; widened only for a list to tick
  let u;
  try { u = await api("/api/images/unused"); }
  catch (e) { dlgUpdate({ html: `<div class="scanbox">${ico("alert", "ico scanico bad")}<b>Couldn't scan Docker</b><small>${esc(e.message)}</small></div>`, cancel: "Close" }); return; }
  const free = { images: u.images, networks: u.networks.filter(x => !x.kept), volumes: u.volumes.filter(x => !x.kept) };
  // count off each line in turn, so the result reads as three finished checks rather than a jump
  for (const [k] of CLEAN_KINDS) {
    const el = $(`#dBody [data-sl="${k}"]`); if (!el) return;       // closed meanwhile
    const n = free[k].length, kept = u[k].length - n;
    el.classList.add(n ? "found" : "clean");
    el.querySelector("em").innerHTML = n ? `<strong>${n}</strong>unused${kept ? ` · ${kept} kept` : ""}` : `${ico("check")}${kept ? `${kept} kept` : "All in use"}`;
    await new Promise(r => setTimeout(r, 300));
  }
  const tt = $("#csTitle"); if (tt) { tt.textContent = "Scan Complete"; tt.closest(".cscan").classList.add("done"); }
  await new Promise(r => setTimeout(r, 700));
  if (!$("#dBody [data-sl]")) return;
  const total = free.images.length + free.networks.length + free.volumes.length;
  if (!total && !u.networks.length && !u.volumes.length) {
    $("#dialog").classList.add("tiny");
    const stat = (n, one, many, icon) => `<div>${ico(icon)}<b>${n}</b><small>${n === 1 ? one : many}</small></div>`;
    dlgUpdate({ cancel: "Close", html: `<div class="allclean">
      <span class="ac-badge">${ico("check")}</span>
      <b>All Clean</b>
      <small>Every image, network and volume is used by a container, running or stopped.</small>
      <div class="ac-stats">${stat(u.total, "Image", "Images", "box")}${stat(u.net_total, "Network", "Networks", "route")}${stat(u.vol_total, "Volume", "Volumes", "drive")}</div>
    </div>` });
    return;
  }
  const volB = free.volumes.reduce((a, x) => a + (x.b || 0), 0), volSome = free.volumes.some(x => x.b == null);
  const keptTag = x => x.kept ? `<span class="unkept" data-tip="Named in the saved deployment ${esc(x.kept)}: its next deploy needs it, so it is kept.">${ico("lock")}Kept for ${esc(x.kept)}</span>` : "";
  const row = (k, val, on, main, sub, age, size, extra = "", kept = "") => `<label class="unrow sel ${k === "volumes" ? "vol" : ""} ${kept ? "kept" : ""}">
      <input type="checkbox" class="ck" data-k="${k}" value="${esc(val)}" ${on && !kept ? "checked" : ""} ${kept ? "disabled" : ""}>
      <span><b>${main}</b><code>${sub}</code>${extra}</span><span class="unage">${age}</span><span class="unsize">${size}</span>
      ${k === "volumes" && !kept ? `<i class="irrev">${ico("alert")}Can't be undone: the data in this volume is deleted.</i>` : ""}</label>`;
  const grp = (k, label, hint, items, on, body) => items.length ? `<section class="ungrp" data-g="${k}">
      <label class="unghead"><input type="checkbox" class="ck" data-all="${k}" ${on && items.some(x => !x.kept) ? "checked" : ""} ${items.every(x => x.kept) ? "disabled" : ""}><b>${label}</b><small>${hint}</small></label>${body}</section>` : "";
  const imgs = grp("images", "Images", "Can be downloaded again", u.images, true,
    u.images.map(i => row("images", i.key, true, esc(i.names.length ? i.names.join(", ") : "Untagged"), esc(i.id), esc(i.age || ""), esc(i.size))).join(""));
  const nets = grp("networks", "Networks", "Compose makes its networks again on the next deploy", u.networks, true,
    u.networks.map(n => row("networks", n.name, true, esc(n.name), esc([n.driver, n.subnet].filter(Boolean).join(" · ") || "network"), n.project ? `from ${esc(n.project)}` : "", "", keptTag(n), n.kept)).join(""));
  const vols = grp("volumes", "Volumes", "Hold data · tick each one yourself", u.volumes, false,
    u.volumes.map(v => row("volumes", v.name, false, v.anon ? `${esc(v.name.slice(0, 12))}… <span class="muted">(no name)</span>` : esc(v.name),
      esc(v.project ? `from deployment ${v.project}` : v.created ? `created ${v.created}` : "volume"), v.project && v.created ? esc(v.created) : "", esc(v.size || "–"), keptTag(v), v.kept)).join(""));
  const tile = (n, label, extra) => `<div><b>${n}</b><small>${label}${extra ? ` · ${extra}` : ""}</small></div>`;
  $("#dialog").classList.remove("compact"); $("#dialog").classList.add("wide");
  dlgUpdate({ ok: "Remove", cls: "btn danger", cancel: "Cancel",
    html: `<div class="unhead">${tile(free.images.length, `Unused Image${free.images.length === 1 ? "" : "s"}`, free.images.length ? `${esc(u.free)}${u.exact ? "" : " at most"}` : "")}${tile(free.networks.length, `Unused Network${free.networks.length === 1 ? "" : "s"}`, "")}${tile(free.volumes.length, `Unused Volume${free.volumes.length === 1 ? "" : "s"}`, free.volumes.length && volB ? `${volSome ? "over " : ""}${fmt.bytes(volB)}` : "")}</div>
      <div class="unlist grouped">${imgs}${nets}${vols}</div>
      <p class="muted small">Nothing here is used by a container, running or stopped. Removal runs in the background, one item at a time; anything put back into use meanwhile is left alone.</p>
      ${u.busy ? `<p class="bad small">An update, download or deployment is running on this server: wait for it to finish first.</p>` : ""}`,
    run: async body => {
      const pick = { images: [], networks: [], volumes: [] };
      body.querySelectorAll("input[data-k]:checked").forEach(c => pick[c.dataset.k].push(c.value));
      if (pick.volumes.length) return cleanVolConfirm(pick, u.volumes);
      await cleanStart(pick);
    } });
  const body = $("#dBody"), okb = $("#dOk");
  const recount = () => {
    if (!body.querySelector("input[data-k]")) return;     // on the volume step now: nothing to count
    const on = [...body.querySelectorAll("input[data-k]:checked")], nv = on.filter(c => c.dataset.k === "volumes").length;
    okb.disabled = !on.length;
    okb.textContent = on.length ? `Remove ${on.length} Item${on.length === 1 ? "" : "s"}${nv ? ` (${nv} Volume${nv === 1 ? "" : "s"})` : ""}` : "Nothing Ticked";
    body.querySelectorAll("[data-all]").forEach(a => {
      const box = [...body.querySelectorAll(`input[data-k="${a.dataset.all}"]:not(:disabled)`)], n = box.filter(c => c.checked).length;
      a.checked = !!box.length && n === box.length; a.indeterminate = n > 0 && n < box.length;
    });
  };
  body.addEventListener("change", e => {
    const all = e.target.dataset.all;
    if (all) body.querySelectorAll(`input[data-k="${all}"]:not(:disabled)`).forEach(c => { c.checked = e.target.checked; });
    recount();
  });
  recount();
};
// Removing volumes deletes data for good: after the list, a second step names each volume and needs DELETE typed.
function cleanVolConfirm(pick, vols) {
  const n = pick.volumes.length, byName = Object.fromEntries(vols.map(v => [v.name, v]));
  const other = [pick.images.length && `${pick.images.length} image${pick.images.length === 1 ? "" : "s"}`, pick.networks.length && `${pick.networks.length} network${pick.networks.length === 1 ? "" : "s"}`].filter(Boolean);
  dlgUpdate({ ok: `Delete ${n} Volume${n === 1 ? "" : "s"}`, cls: "btn danger", cancel: "Cancel",
    html: `<div class="vconf">
      <div class="vc-head">${ico("alert", "ico")}<div><b>Delete ${n} volume${n === 1 ? "" : "s"} for good?</b><small>The data inside is erased. This can't be undone, and Pi Pilot keeps no copy.</small></div></div>
      <div class="vc-list">${pick.volumes.map(nm => { const v = byName[nm] || {}; return `<div>${ico("drive")}<span>${v.anon ? `${esc(nm.slice(0, 12))}… <em>(no name)</em>` : esc(nm)}</span><b>${esc(v.size || "")}</b></div>`; }).join("")}</div>
      ${other.length ? `<p class="muted small">Also removing ${other.join(" and ")}.</p>` : ""}
      <label class="field vc-type"><span>To delete ${n === 1 ? "this volume" : `these ${n} volumes`}, type <b class="mono">DELETE</b></span><input class="search plainin mono" id="vcType" autocomplete="off" spellcheck="false"></label></div>`,
    run: async () => { await cleanStart({ ...pick, confirm: "DELETE" }); } });
  const ok = $("#dOk"), inp = $("#vcType");
  ok.disabled = true;
  inp.oninput = () => { ok.disabled = inp.value.trim() !== "DELETE"; };
  setTimeout(() => inp.focus(), 30);
  return DLG_KEEP;
}
async function cleanStart(pick) {
  const d = await api("/api/images/prune", pick);
  jobBox($("#pull"), d.job, { title: "Clean Up Docker", keep: 10,
    pct: p => p.total ? (p.done / p.total) * 100 : null, status: p => p.stage || "",
    onDone: x => toast(x.state === "ok" ? `${x.result?.removed ?? 0} removed, ${x.result?.freed || "0 B"} freed` : `Clean up ${x.state}`, x.state === "ok" ? "ok" : "bad") });
}
onLive(() => { if (current === "containers" && !menu.classList.contains("on") && CT.list.length) { const scroll = $("#ctBody").closest(".panel")?.scrollTop; renderCtsLiveCells(); void scroll; } });
// Only the live numbers change each second; rebuilding the whole table would reset checkboxes and hover.
// ----- one container's live graphs: CPU, memory, disk, network -----
// Figures come from the server's sampler (per container totals) and its last minute of history.
const LOCC = ["--c-net", "--c-read", "--c-mem", "--c-disk", "--c-power", "--c-cpu"];   // one colour per Cloudflare DC
function ctPerf(c, rebuild) {
  const box = $("#ctPerf"); if (!box || !c) return;
  if (c.state !== "running") { box.innerHTML = `<div class="ctp-empty">${esc(c.name)} isn't running, so there's nothing to measure.</div>`; CT.perfFor = null; return; }
  const host = c.netmode === "host", cg = "c:" + c.id, key = (v, t) => `<span class="key" data-tip="${t}"><i style="background:${css(v)}"></i><em>${t}</em></span>`;
  // cloudflared on the server's network: the tunnel's own counters stand in for the network graph
  const cf = host ? LIVE.last?.cft?.[cg] : null, tun = !!cf, locs = tun && cf[0] != null ? Object.keys(cf[8] || {}) : [];
  // WireGuard: a host-network container that owns a WireGuard interface's listening port (wg-easy owns 51820)
  const wgE = !tun && host ? Object.entries(LIVE.last?.wg || {}).find(([, x]) => x.port && (c.ports || []).some(p => p.container === `${x.port}/udp`)) : null;
  const wgi = wgE?.[0], wg = wgE?.[1], wpeers = wg?.peers ? wg.peers.filter(p => (p[3] != null && p[3] < 180) || p[1] + p[2] > 0).map(p => p[0]).sort() : [];
  const pk = c.name + (tun ? "|t|" + locs.join(",") : wg ? "|w|" + wpeers.join(",") : "");
  if (rebuild || CT.perfFor !== pk) {
    CT.perfFor = pk;
    // one line per title: name, colour key, any details, the current value; what doesn't fit hides (CSS)
    const cell = (id, title, keys, extra = "") => `<div class="ctp"><div class="gcap"><span class="ctp-t"><b>${title}</b>${keys}</span>${extra}<span class="ctp-v" id="${id}V"></span></div><svg class="g ctp-g" id="${id}"></svg></div>`;
    box.innerHTML = `<div class="ctp-head" id="ctpHead"></div>` + cell("cpG", "CPU", "") + cell("cmG", "Memory", c.mem_limit ? `<span class="ctp-lim">limit ${fmt.bytes(c.mem_limit)}</span>` : "")
      + cell("cdG", "Disk", key("--c-read", "Read") + key("--c-disk", "Write"))
      + (tun ? cell("cnG", "Tunnel", key("--c-read", "In") + key("--c-net", "Out"), `<span class="ctp-ov" id="cnF"></span>`)
        + (locs.length ? `<div class="ctp ctp-locs"><div class="gcap"><span><b>Tunnel By DC</b>${locs.map((l, i) => `<span class="key ctp-lkey"><i style="background:${css(LOCC[i % LOCC.length])}"></i><b>${esc(l.toUpperCase())}</b><span id="clV${i}"></span><span class="ctp-lx" id="clX${i}"></span></span>`).join("")}</span><span class="ctp-v">In and out, per Cloudflare DC</span></div><svg class="g ctp-g" id="clG"></svg></div>` : "")
        : wg ? cell("cnG", "WireGuard", key("--c-read", "In") + key("--c-net", "Out"), `<span class="ctp-ov" id="cnF"></span>`)
          + (wpeers.length ? `<div class="ctp ctp-locs"><div class="gcap"><span><b>WireGuard By Peer</b>${wpeers.map((l, i) => `<span class="key ctp-lkey"><i style="background:${css(LOCC[i % LOCC.length])}"></i><b>${esc(l)}</b><span id="clV${i}"></span><span class="ctp-lx" id="clX${i}"></span></span>`).join("")}</span><span class="ctp-v">In and out, per connected peer</span></div><svg class="g ctp-g" id="clG"></svg></div>` : "")
        : host ? `<div class="ctp"><div class="gcap"><span><b>Network</b></span></div><div class="ctp-note">${ico("chip")}<span><span>Uses the server's own network, so its traffic can't be told apart from the server's.</span><a href="#performance" class="ctp-go" data-goperf="net">${ico("activity")}Open the Server's Network Graph</a></span></div></div>`
              : cell("cnG", "Network", key("--c-read", "In") + key("--c-net", "Out")));
  }
  if (document.body.classList.contains("ctp-full")) ctpHead(c);
  const H = LIVE.hist || [], at = (s, k, i) => s[k]?.[cg]?.[i] ?? null, mb = 1048576;
  const cpu = H.map(s => at(s, "cst", 0)), mem = H.map(s => at(s, "cst", 1));
  const rd = H.map(s => (at(s, "cst", 2) ?? 0) / mb), wr = H.map(s => (at(s, "cst", 3) ?? 0) / mb);
  const nums = a => a.filter(v => v != null), top = (a, f) => Math.max(f, ...nums(a)) * 1.2, val = (id, t) => { const e = $("#" + id + "V"); if (e) e.innerHTML = t; }, w = t => `<i class="w"> ${t}</i>`;
  const lc = last(nums(cpu)) ?? 0, lm = last(nums(mem)) ?? 0;
  drawSvg($("#cpG"), [[cpu, "--c-cpu"]], Math.min(100, top(cpu, 2)), { n: N, names: ["CPU"], fmt: v => v.toFixed(1) + " %" }); val("cpG", lc.toFixed(1) + " %");
  drawSvg($("#cmG"), [[mem, "--c-mem"]], top(mem, 16), { n: N, names: ["Memory"], fmt: v => fmtMem(v) }); val("cmG", fmtMem(lm));
  drawSvg($("#cdG"), [[rd, "--c-read", false], [wr, "--c-disk"]], top([...rd, ...wr], .05), { n: N, names: ["Read", "Write"], fmt: v => fmt.rate(v * mb) });
  val("cdG", `${fmt.rate((last(rd) || 0) * mb)}${w("read")} · ${fmt.rate((last(wr) || 0) * mb)}${w("write")}`);
  if (tun) {
    const bytes = cf[0] != null;   // QUIC tunnels count bytes; an http2 tunnel only counts requests
    if (bytes) {
      const rx = H.map(s => (at(s, "cft", 0) ?? 0) / mb), tx = H.map(s => (at(s, "cft", 1) ?? 0) / mb);
      drawSvg($("#cnG"), [[rx, "--c-read", false], [tx, "--c-net"]], top([...rx, ...tx], .0002), { n: N, names: ["In", "Out"], fmt: v => fmt.rate(v * mb) });
      val("cnG", `${fmt.rate(cf[0])}${w("in")} · ${fmt.rate(cf[1])}${w("out")}`);
    } else {
      const rq = H.map(s => at(s, "cft", 3) ?? 0);
      drawSvg($("#cnG"), [[rq, "--c-net"]], top(rq, 1), { n: N, names: ["Requests"], fmt: v => v.toFixed(1) + "/s" });
      val("cnG", `${cf[3].toFixed(1)} requests/s`);
    }
    if (locs.length) {
      const lines = locs.map((l, i) => [H.map(s => { const x = s.cft?.[cg]?.[8]?.[l]; return x ? (x[0] + x[1]) / mb : 0; }), LOCC[i % LOCC.length], false]);
      drawSvg($("#clG"), lines, top(lines.flatMap(x => x[0]), .0002), { n: N, names: locs.map(l => l.toUpperCase()), fmt: v => fmt.rate(v * mb) });
      locs.forEach((l, i) => {
        const x = cf[8][l], e = $("#clV" + i);
        if (e) { e.textContent = fmt.rate(x[0] + x[1]); e.parentElement.dataset.tip = `${l.toUpperCase()}: ${fmt.rate(x[0])} in · ${fmt.rate(x[1])} out · ${x[3]} ${x[3] === 1 ? "connection" : "connections"}${x[2] != null ? ` · ${x[2]} ms round trip` : ""}`; }
        const m = $("#clX" + i); if (m) m.textContent = `· ${x[3]} conn${x[2] != null ? ` · ${x[2]} ms` : ""}`;
      });
    }
    const f = $("#cnF");
    // the tunnel's details, in a row between its title and its graph
    if (f) f.innerHTML = [
      `<span class="c-conn" data-tip="Tunnel connections to Cloudflare${locs.length ? "" : `: ${esc((cf[6] || []).join(", ").toUpperCase())}`}"><b>${cf[2]}</b> ${cf[2] === 1 ? "conn" : "conns"}</span>`,
      cf[5] != null ? `<span class="c-ms" data-tip="Round trip to Cloudflare"><b>${cf[5]}</b> ms</span>` : "",
      bytes ? `<span class="c-req" data-tip="Requests through the tunnel"><b>${cf[3].toFixed(1)}</b> req/s</span>` : "",
      `<span class="c-err ${cf[4] ? "bad" : ""}" data-tip="Failed requests since cloudflared started"><b>${cf[4]}</b> ${cf[4] === 1 ? "error" : "errors"}</span>`,
      cf[7] ? `<span class="c-ver" data-tip="cloudflared's version">v${esc(cf[7])}</span>` : ""].join("");
  } else if (wg) {
    const ago = v => v == null ? "never" : v < 90 ? `${v} s ago` : v < 5400 ? `${Math.round(v / 60)} min ago` : `${Math.round(v / 3600)} h ago`;
    const rx = H.map(s => (s.wg?.[wgi]?.rx ?? 0) / mb), tx = H.map(s => (s.wg?.[wgi]?.tx ?? 0) / mb);
    drawSvg($("#cnG"), [[rx, "--c-read", false], [tx, "--c-net"]], top([...rx, ...tx], .0002), { n: N, names: ["In", "Out"], fmt: v => fmt.rate(v * mb) });
    val("cnG", `${fmt.rate(wg.rx)}${w("in")} · ${fmt.rate(wg.tx)}${w("out")}`);
    const peer = (s, ip) => s.wg?.[wgi]?.peers?.find(p => p[0] === ip);
    if (wpeers.length) {
      const lines = wpeers.map((ip, i) => [H.map(s => { const x = peer(s, ip); return x ? (x[1] + x[2]) / mb : 0; }), LOCC[i % LOCC.length], false]);
      drawSvg($("#clG"), lines, top(lines.flatMap(x => x[0]), .0002), { n: N, names: wpeers, fmt: v => fmt.rate(v * mb) });
      wpeers.forEach((ip, i) => {
        const x = peer(LIVE.last, ip) || [ip, 0, 0, null], e = $("#clV" + i);
        if (e) { e.textContent = fmt.rate(x[1] + x[2]); e.parentElement.dataset.tip = `${ip}: ${fmt.rate(x[1])} in · ${fmt.rate(x[2])} out · last handshake ${ago(x[3])}`; }
        const m = $("#clX" + i); if (m) m.textContent = "· " + ago(x[3]);
      });
    }
    const hs = (wg.peers || []).map(p => p[3]).filter(v => v != null), f = $("#cnF");
    // the interface's details, in the title row like the tunnel's
    if (f) f.innerHTML = [
      wg.n != null ? `<span class="c-err ${wg.act ? "" : "bad"}" data-tip="Peers with a handshake in the last 3 minutes, of all peers set up"><b>${wg.act}</b>/${wg.n} active</span>` : "",
      hs.length ? `<span class="c-ms" data-tip="The most recent handshake with any peer"><b>${ago(Math.min(...hs))}</b></span>` : "",
      `<span class="c-conn" data-tip="WireGuard interface and its listening port"><b>${esc(wgi)}</b> :${wg.port}</span>`].join("");
  } else if (!host) {
    const rx = H.map(s => (at(s, "cnet", 0) ?? 0) / mb), tx = H.map(s => (at(s, "cnet", 1) ?? 0) / mb);
    drawSvg($("#cnG"), [[rx, "--c-read", false], [tx, "--c-net"]], top([...rx, ...tx], .01), { n: N, names: ["In", "Out"], fmt: v => fmt.rate(v * mb) });
    val("cnG", `${fmt.rate((last(rx) || 0) * mb)}${w("in")} · ${fmt.rate((last(tx) || 0) * mb)}${w("out")}`);
  }
}
// ----- full screen: the graphs fill the window, under the container's details -----
function ctFull(on) {
  const was = document.body.classList.contains("ctp-full");
  if (on === was) return;
  document.body.classList.toggle("ctp-full", on);
  const b = $("#ctMax"); b.dataset.tip = on ? "Exit Full Screen (Esc)" : "Full Screen"; b.setAttribute("aria-label", b.dataset.tip);
  b.querySelector("use").setAttribute("href", on ? "#i-shrink" : "#i-expand");
  const c = ctByName(CT.focus); if (c) ctPerf(c, true);   // graphs redraw at their new size
}
function ctpHead(c) {
  const h = $("#ctpHead"); if (!h) return;
  const run = c.state === "running", t0 = Date.parse(c.started) / 1000, lv = run ? ctLive(c) : null;
  const tile = (ico, tone, k, v, sub, cls = "", tip = "") =>
    `<div class="cph ${cls}"${(tip = tip || String(sub).replace(/<[^>]*>/g, "")) ? ` data-tip="${esc(tip)}"` : ""}><span class="cph-i" style="--t:${css(tone)}"><svg class="ico"><use href="#i-${ico}"/></svg></span><div class="cph-b"><span class="cph-k">${k}</span><span class="cph-v">${v}</span><span class="cph-s">${sub}</span></div></div>`;
  const health = !run ? (c.exit != null ? `Exit code ${c.exit}` : "Not running") : !c.health ? "No health check" : c.health === "healthy" ? `<span class="ok">Healthy</span>` : `<span class="warn">${esc(fmt.title(c.health))}</span>`;
  const memLim = c.mem_limit ? c.mem_limit / 1048576 : 0, memPct = lv && memLim ? Math.round(lv.mem / memLim * 100) : null;
  const stackV = c.compose ? esc(c.compose) : "None", stackS = c.compose ? (c.service ? `Service ${esc(c.service)}` : "Compose") : "Started on its own";
  h.innerHTML = `<div class="ctph">${[
    tile("power", run ? "--ok" : "--bad", "Status", run ? stOk("Running") : stOff(fmt.title(c.state)), health),
    tile("clock", "--info", "Uptime", run ? fmt.dur(Date.now() / 1000 - t0) : "–", run && t0 ? `Since ${new Date(t0 * 1000).toDateString() === new Date().toDateString() ? fmt.clock(t0) : new Date(t0 * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" })}` : "", "", run && t0 ? new Date(t0 * 1000).toLocaleString() : ""),
    tile("chip", "--c-cpu", "CPU", lv ? lv.cpu.toFixed(1) + " %" : "–", c.cpus ? `Limit ${c.cpus} CPUs` : "No limit"),
    tile("gauge", "--c-mem", "Memory", lv ? fmtMem(lv.mem) : "–", memLim ? `${memPct ?? "–"} % of ${fmtMem(memLim)}` : "No limit"),
    tile("restart", c.restarts ? "--warn" : "--muted", "Restarts", c.restarts ? `<span class="warn">${c.restarts}</span>` : "0", `Policy ${esc(POLICY[c.policy] || c.policy || "–")}`),
    tile("archive", "--accent", "Stack", stackV, stackS),
    tile("drive", "--c-disk", "Storage", `${c.mounts} mount${c.mounts === 1 ? "" : "s"}`, `${c.env} setting${c.env === 1 ? "" : "s"}`),
    tile("route", "--c-net", "Network And Ports", `<span class="ctnet">${ctNet(c, Object.entries(c.networks || {}))}</span>`, "", "wide"),
  ].join("")}</div>`;
}
$("#ctMax").onclick = () => ctFull(!document.body.classList.contains("ctp-full"));
document.addEventListener("keydown", e => { if (e.key === "Escape" && document.body.classList.contains("ctp-full") && !document.querySelector(".scrim.on, .menu.on")) ctFull(false); });
$("#ctPerf").addEventListener("click", e => { const a = e.target.closest("[data-goperf]"); if (!a) return; e.preventDefault(); perfSel = a.dataset.goperf; remember("perf", perfSel); go("performance"); });
onLive(() => { if (current === "containers" && CT.tab === "perf" && !$("#ctPerf").hidden) ctPerf(ctByName(CT.focus)); });
function renderCtsLiveCells() {
  $$("#ctBody tr[data-ct]").forEach(tr => {
    const c = ctByName(tr.dataset.ct); if (!c || c.state !== "running") return;
    const lv = ctLive(c), td = tr.children;
    td[4].textContent = lv.cpu.toFixed(1) + "%"; td[5].textContent = fmtMem(lv.mem);
  });
}
VIEWS.containers = {
  enter() {
    clearTimeout(CT.timer);
    const tick = async () => { await loadCts(); if (current === "containers") CT.timer = setTimeout(tick, 10000); };
    tick();
  },
  leave() { clearTimeout(CT.timer); CT.es?.close(); CT.es = null; CT.shown = null; },
};

// ===================== services =====================
const SV = { list: [], f: "all", q: "" };
async function loadSvcs() {
  const d = await load(null, () => api("/api/services")); if (!d) return;
  SV.list = d.services || [];
  renderSvcs();
}
function renderSvcs() {
  const L = SV.list, run = L.filter(s => s.active === "active"), failed = L.filter(s => s.active === "failed"), prot = L.filter(s => s.protected);
  $("#svcNAll").textContent = L.length; $("#svcNRun").textContent = run.length; $("#svcNFail").textContent = failed.length; $("#svcNProt").textContent = prot.length;
  $("#svcSub").textContent = `${run.length} running · ${failed.length} failed · ${L.length - run.length - failed.length} stopped`;
  setBadge("services", failed.length ? failed.length : run.length, failed.length ? "bad" : null, failed.length ? `${failed.length} failed` : "");
  let rows = SV.f === "run" ? run : SV.f === "failed" ? failed : SV.f === "prot" ? prot : L;
  if (SV.q) rows = rows.filter(s => s.name.toLowerCase().includes(SV.q) || (s.desc || "").toLowerCase().includes(SV.q));
  rows = [...rows].sort((a, b) => (b.active === "failed") - (a.active === "failed") || (b.active === "active") - (a.active === "active") || a.name.localeCompare(b.name));
  $("#svcBody").innerHTML = rows.length ? rows.map(s => {
    const on = s.active === "active", fail = s.active === "failed", canBoot = ["enabled", "disabled"].includes(s.enabled);
    const bootTip = s.protected ? "Protected services always start at boot." : !canBoot ? `Started by other services when needed (${s.enabled}).` : "";
    return `<tr data-svc="${esc(s.name)}"><td><span class="mono" style="font-weight:600">${esc(s.name)}</span>${s.protected ? `<span class="lock" data-tip="${esc(s.protected)}. It can be restarted, not stopped.">${ico("lock")}Protected</span>` : s.caution ? `<span class="caution" data-tip="${esc(s.caution)}.">Caution</span>` : ""}</td>
      <td class="muted wrap">${esc(s.desc)}</td><td>${on ? stOk(s.sub === "running" ? "Running" : fmt.title(s.sub)) : fail ? `<span class="st bad">Failed</span>` : stOff(s.sub === "dead" ? "Stopped" : fmt.title(s.sub))}</td>
      <td>${sw(s.enabled === "enabled", `aria-label="Starts at boot" data-boot="${esc(s.name)}" ${s.protected || !canBoot ? "disabled" : ""} ${bootTip ? `data-tip="${esc(bootTip)}"` : ""}`)}</td>
      <td class="n">${s.mem ? fmt.bytes(s.mem) : "–"}</td><td class="n">${on && s.since ? fmt.dur(Date.now() / 1000 - s.since) : "–"}</td>
      <td class="acts"><button class="link" data-sa="log">Log</button>${on ? `<button class="link" data-sa="restart">Restart</button><button class="link ${s.protected ? "" : "danger"}" data-sa="stop" ${s.protected ? 'style="opacity:.5"' : ""}>Stop</button>` : `<button class="link" data-sa="start">Start</button>`}</td></tr>`;
  }).join("") : emptyRow(7, "No services match.");
}
function svcRestart(name) {
  const s = SV.list.find(x => x.name === name) || { name };
  return confirmDo(`Restart ${name}?`, name === "ssh" ? "<p>Reloads the SSH service. Current connections, including this app's, stay up.</p>" : s.caution ? `<p>${esc(s.caution)}.</p>` : "<p>Stops and starts it again, usually within 5 seconds.</p>", "Restart", "btn primary", async () => { await api(`/api/services/${encodeURIComponent(name)}/restart`, {}); toast(`${name} restarted`, "ok"); loadSvcs(); });
}
$("#svcBody").addEventListener("click", async e => {
  const bt = e.target.closest("[data-boot]");
  if (bt) { if (bt.disabled) return; const on = bt.getAttribute("aria-checked") !== "true"; bt.disabled = true; const ok = await act(`/api/services/${encodeURIComponent(bt.dataset.boot)}/${on ? "enable" : "disable"}`, {}, `${bt.dataset.boot} ${on ? "starts" : "no longer starts"} at boot`); if (ok) bt.setAttribute("aria-checked", on); bt.disabled = false; loadSvcs(); return; }
  const b = e.target.closest("[data-sa]"); if (!b) return;
  const name = b.closest("tr").dataset.svc, s = SV.list.find(x => x.name === name), a = b.dataset.sa;
  if (a === "log") {
    const d = await load(null, () => api(`/api/units/${encodeURIComponent(name)}/log?n=300`)); if (!d) return;
    dlg({ title: `${name} Log`, html: `<div class="console dlglog">${(d.lines || []).map(logLine).join("") || '<div class="muted">No log lines.</div>'}</div>`, ok: "", cancel: "Close", wide: true });
    setTimeout(() => { const c = $(".dlglog"); if (c) c.scrollTop = 1e6; }, 30);
  } else if (a === "restart") svcRestart(name);
  else if (a === "stop") {
    if (s.protected) return dlg({ title: `${name} Is Protected`, html: `<p>${esc(s.protected)}. Stopping it could cut Pi Pilot off, and you'd need a keyboard and screen on the server to get back in.</p><ul><li>Restarting it is safe.</li></ul>`, ok: "Got It", cancel: "" });
    confirmDo(`Stop ${name}?`, s.caution ? `<p>${esc(s.caution)}.</p><p>It stays stopped until you start it again or the server restarts.</p>` : "<p>It stays stopped until you start it again or the server restarts.</p>", "Stop", "btn solid-danger", async () => { await api(`/api/services/${encodeURIComponent(name)}/stop`, {}); toast(`${name} stopped`, "ok"); loadSvcs(); });
  } else if (a === "start") { await act(`/api/services/${encodeURIComponent(name)}/start`, {}, `${name} started`); loadSvcs(); }
});
$("#svcSearch").oninput = e => { SV.q = e.target.value.trim().toLowerCase(); renderSvcs(); };
$$("#svcTabs button").forEach(b => b.onclick = () => { $$("#svcTabs button").forEach(x => x.classList.toggle("on", x === b)); SV.f = b.dataset.sf; renderSvcs(); });
VIEWS.services = { enter: loadSvcs };

// The container log panel: drag its top edge to share the height between the list and the log; remembered per browser.
(() => {
  const split = $("#containers .ct-split"), grip = $("#ctGrip"), log = split.lastElementChild;
  const apply = h => { split.style.setProperty("--logh", h + "px"); split.classList.add("sized"); };
  const saved = +localStorage.getItem("pp-logh"); if (saved) apply(saved);
  grip.addEventListener("pointerdown", e => {
    e.preventDefault(); const y0 = e.clientY, h0 = log.offsetHeight, max = () => split.clientHeight - 120;
    split.classList.add("drag"); grip.setPointerCapture(e.pointerId);
    const mv = ev => apply(Math.round(Math.max(160, Math.min(max(), h0 + (y0 - ev.clientY)))));
    const up = () => { split.classList.remove("drag"); grip.removeEventListener("pointermove", mv); grip.removeEventListener("pointerup", up); grip.removeEventListener("pointercancel", up); localStorage.setItem("pp-logh", parseInt(getComputedStyle(split).getPropertyValue("--logh")) || ""); };
    grip.addEventListener("pointermove", mv); grip.addEventListener("pointerup", up); grip.addEventListener("pointercancel", up);
  });
  grip.addEventListener("dblclick", () => { split.classList.remove("sized"); localStorage.removeItem("pp-logh"); });
})();

// ---------- whole deployments: start, stop, restart, delete, deploy history ----------
// the four deployment buttons shown beside the "Showing <tag>" chip while one deployment is picked
function depButtons(name) {
  const mine = CT.list.filter(x => x.compose === name);
  if (!mine.length || document.body.classList.contains("ro")) return "";
  const by = stackBy(mine[0]), hasSelf = mine.some(x => x.name === "pi-pilot" || x.self);
  const allUp = mine.every(x => x.state === "running"), n = `${mine.length} container${mine.length === 1 ? "" : "s"}`;
  const selfTip = "It includes Pi Pilot itself, so Pi Pilot can't stop or restart it.";
  const delWhy = hasSelf ? "It includes Pi Pilot itself." : by === "portainer" ? "Made in Portainer: delete it there, so Portainer keeps track of it." : by !== "pp" ? "Not deployed by Pi Pilot: delete it where it was made." : "";
  const b = (act, icon, tip, dis, cls = "") => `<button type="button" class="iconbtn nbtn ${cls}" data-dep="${act}" aria-label="${esc(tip)}" data-tip="${esc(tip)}" ${dis ? "disabled" : ""}>${ico(icon)}</button>`;
  return `<span class="dep-bar">`
    + (allUp ? b("stop", "stop", hasSelf ? selfTip : `Stop Deployment: stops all ${n} of ${name}`, hasSelf)
             : b("start", "play", `Start Deployment: starts all ${n} of ${name}`, false))
    + b("restart", "restart", hasSelf ? selfTip : `Restart Deployment: restarts all ${n} of ${name}`, hasSelf)
    + b("history", "clock", by === "pp" ? `Deploy History: every deploy of ${name} made in Pi Pilot, with its full log` : "Deploy History: only deployments made in Pi Pilot keep a history", by !== "pp")
    + b("delete", "trash", delWhy ? `Delete Deployment: ${delWhy}` : `Delete Deployment: removes ${name} and everything it created`, !!delWhy, "danger dep-del")
    + `</span>`;
}
const depQ = n => `project=${encodeURIComponent(n)}`;
// Volumes hold data, so each is the user's own choice: every one listed, every box unticked.
function volPicker(made, borrowed) {
  if (!made.length && !borrowed.length) return "";
  const row = v => `<label class="ack dep-vol"><input type="checkbox" class="ck" data-delvol="${esc(v)}"> <span>Delete <b class="mono">${esc(v)}</b></span><em class="irrev">${ico("alert")}Can't Be Undone: Its Data Is Lost For Good</em></label>`;
  return `<h5 class="dep-h">Volumes<span>${made.length + borrowed.length}</span></h5>`
    + `<p class="dep-note">${ico("alert")}<span>Volumes are kept unless you tick them. The data in a deleted volume is lost.</span></p>`
    + made.map(row).join("")
    + (borrowed.length ? `<p class="muted dep-sub">Already on the server before this deployment, which only uses ${borrowed.length === 1 ? "it" : "them"}:</p>` + borrowed.map(row).join("") : "");
}
const depList = (t, a) => a.length ? `<h5 class="dep-h">${t}<span>${a.length}</span></h5><ul class="dep-list">${a.map(x => `<li class="mono">${esc(x)}</li>`).join("")}</ul>` : "";
async function depAction(a, name) {
  if (a === "history") return depHistory(name);
  let d; try { d = await api(`/api/compose/stack?${depQ(name)}`); } catch (e) { return toast(e.message, "bad"); }
  const names = d.containers.map(x => x.name);
  const go = async act => { const r = await api("/api/compose/stack/action", { project: name, action: act }); toast(`${name}: ${r.count} container${r.count === 1 ? "" : "s"} ${act === "stop" ? "stopped" : act === "start" ? "started" : "restarted"}`, "ok"); loadCts(); };
  if (a === "start") { try { await go("start"); } catch (e) { toast(e.message, "bad"); } return; }
  if (a === "stop" || a === "restart") return confirmDo(`${a === "stop" ? "Stop" : "Restart"} ${name}?`,
    `<p>${a === "stop" ? "Stops" : "Restarts"} every container of this deployment together.${a === "stop" ? " They stay stopped until you start them again, or until Docker or the server restarts if their policy says so." : ""}</p>${depList("Containers", names)}`,
    a === "stop" ? "Stop All" : "Restart All", "btn primary", () => go(a));
  if (a === "delete") return dlg({ title: `Delete ${name}?`, ok: "Delete Deployment", cls: "btn solid-danger",
    html: `<p>Stops and removes everything this deployment created. Pi Pilot's saved compose file for it goes too. Folders on the server (like <span class="mono">/data/${esc(name)}</span>) are never touched.</p>`
      + depList("Containers", names) + depList("Networks", d.networks)
      + Object.entries(d.shared_nets || {}).map(([n, u]) => `<p class="dep-note">${ico("alert")}<span><b class="mono">${esc(n)}</b> stays: ${esc(u.join(", "))} from another deployment still ${u.length === 1 ? "uses" : "use"} it. Docker removes a network only when nothing uses it.</span></p>`).join("")
      + volPicker(d.volumes, d.borrowed_volumes || [])
      + `<label class="ack"><input type="checkbox" class="ck" data-ack> I understand ${esc(name)} is deleted.</label>`,
    run: async body => {
      const vols = [...body.querySelectorAll("[data-delvol]:checked")].map(x => x.dataset.delvol);
      const r = await api("/api/compose/stack/delete", { project: name, volumes: vols });
      toast(`${name} deleted${r.kept_volumes.length ? ` · ${r.kept_volumes.length} volume${r.kept_volumes.length === 1 ? "" : "s"} kept` : ""}${r.kept_dir ? ` · ${r.kept_dir} kept: it holds data` : ""}${Object.keys(r.kept_networks || {}).length ? ` · network ${Object.keys(r.kept_networks).join(", ")} kept: still in use` : ""}`, "ok");
      CT.sel.clear(); loadCts();
    } });
}
async function depHistory(name) {
  let h; try { h = await api(`/api/compose/history?${depQ(name)}`); } catch (e) { return toast(e.message, "bad"); }
  const pill = s => s === "ok" ? `<span class="st ok">Deployed</span>` : s === "failed" ? `<span class="st bad">Failed</span>` : `<span class="st warn">${esc(fmt.title(s))}</span>`;
  const rows = h.runs.map((r, i) => `<button type="button" class="dep-run ${i === 0 ? "on" : ""}" data-run="${esc(r.id)}"><b>${esc(r.title)}</b>${pill(r.state)}<small>${fmt.when(r.started)} · ${fmt.dur(r.ended - r.started)}</small></button>`).join("");
  dlg({ title: `Deploy History · ${name}`, ok: "", cancel: "Close", wide: true,
    html: h.runs.length ? `<div class="dep-hist"><div class="dep-runs">${rows}</div><div class="dep-logbox"><div class="dep-loghead"><span id="depLogTitle"></span><div class="tabs dep-tabs" id="depTabs"><button type="button" data-dt="log" class="on">Log</button><button type="button" data-dt="yml">Compose File</button></div><button type="button" class="iconbtn" id="depCopy" data-tip="Copy what is shown">${ico("file")}</button></div><pre class="dep-log" id="depLog"></pre></div></div>`
      : `<p>No deploys from Pi Pilot are recorded for ${esc(name)} yet. Each deploy or redeploy made here keeps its full log, the last 20 per deployment.</p>` });
  if (!h.runs.length) return;
  let cur = null, view = "log";
  const paint = () => {
    $$("#depTabs [data-dt]").forEach(b => b.classList.toggle("on", b.dataset.dt === view));
    const yb = $('#depTabs [data-dt="yml"]'); yb.disabled = !cur?.yml;
    yb.dataset.tip = cur?.yml ? "The compose file this deploy used (.env values are never kept)" : "Not kept for this run: only deploys made after this update keep their compose file";
    const log = $("#depLog"), yml = view === "yml" && !!cur;
    log.classList.toggle("yml", yml); log.classList.toggle("cp-hl", yml);
    if (yml) log.innerHTML = cur.yml.split("\n").map(yLine).join("\n");   // same colouring as the Compose window (yLine escapes)
    else log.textContent = !cur ? "" : (cur.lines || []).join("\n");
    log.scrollTop = view === "yml" ? 0 : 1e9;
    $("#depCopy").dataset.tip = view === "yml" ? "Copy the compose file" : "Copy this log";
  };
  const show = async id => {
    document.querySelectorAll("#dBody .dep-run").forEach(b => b.classList.toggle("on", b.dataset.run === id));
    try {
      cur = await api(`/api/compose/history/log?${depQ(name)}&id=${encodeURIComponent(id)}`);
      $("#depLogTitle").textContent = `${cur.title} · ${fmt.when(cur.started)}${cur.error ? " · " + cur.error : ""}`;
      if (view === "yml" && !cur.yml) view = "log";
      paint();
    } catch (e) { cur = null; $("#depLog").textContent = e.message; }
  };
  $("#depTabs").onclick = e => { const b = e.target.closest("[data-dt]"); if (!b || b.disabled) return; e.stopPropagation(); view = b.dataset.dt; paint(); };
  $("#dBody .dep-runs").onclick = e => { const b = e.target.closest("[data-run]"); if (b) { e.stopPropagation(); show(b.dataset.run); } };
  $("#depCopy").onclick = () => copyText($("#depLog").textContent).then(ok => toast(ok ? (view === "yml" ? "Compose file copied" : "Log copied") : "Couldn't copy", ok ? "ok" : "warn"));
  show(h.runs[0].id);
}
