// The user Pi Pilot signs in as on this server (pi, azureuser, root…)
const ME = () => INFO.user || "pi";
"use strict";
// Network And Routing, Firewall, Updates, Startup, Scheduled Tasks, Storage, Backup, Users.

// ===================== network and routing =====================
const NETV = { d: null, scen: null, nodes: {}, edges: [], scens: [], speedJob: null };
async function loadNet() {
  const d = await load(null, () => api("/api/network")); if (!d) return;
  NETV.d = d; buildMap(d); drawMap(); renderNetTables(d);
}
function buildMap(d) {
  const N2 = {}, E = [], dk = HAS.docker;
  const ip = d.ip || "", wifi = d.wifi && d.wifi.ssid;
  N2.inet = [20, 60, 170, 74, "Internet", "Through your router", d.speed ? `${Math.round(d.speed.down.steady)} / ${Math.round(d.speed.up.steady)} Mbit/s` : ""];
  N2.router = [230, 60, 170, 74, "Home Router", d.gateway || "–", "Gateway · DNS"];
  N2.you = [230, 200, 170, 60, "This Device", "Your browser", ""];
  N2.pi = [450, 130, 190, 120, d.hostname || "Server", `${ip} · ${d.iface}`, wifi ? `Wi-Fi ${d.wifi.band || ""}` : "Wired"];
  E.push(["inet", "router"], ["router", "pi", wifi ? "Wi-Fi" : "Cable"], ["you", "router"]);
  let y = 20;
  const nets = dk ? (d.docker_networks || []).filter(n => n.containers.length && n.driver !== "null") : [];
  const ports = d.published || [];
  for (const n of nets) {
    const k = "n:" + n.name, h = Math.max(72, n.containers.length * 82 - 10);
    N2[k] = [682, y, 146, h, n.name, n.driver === "host" ? "Shares the server's network" : (n.subnets[0] || ""), n.driver === "host" ? "No isolation" : n.dev || ""];
    const pp = ports.filter(p => n.containers.includes(p.container)).map(p => p.host);
    E.push(["pi", k, "", [...new Set(pp)].join(" ")]);
    n.containers.forEach((c, i) => {
      const ck = "c:" + c;
      N2[ck] = [846, y + i * 82, 136, 72, c, n.driver === "host" ? "Host" : "", ""];
      E.push([k, ck]);
    });
    y += h + 24;
  }
  const cfc = nets.flatMap(n => n.containers).find(c => /cloudflared/i.test(c));
  if (cfc) { N2.cf = [20, Math.max(340, y - 100), 170, 74, "Cloudflare Edge", "Public hostname", "Tunnel"]; E.push(["c:" + cfc, "cf", "", "", "tunnel"], ["cf", "inet"]); }
  const H = Math.max(300, y + 40, cfc ? N2.cf[1] + 110 : 0);
  NETV.nodes = N2; NETV.edges = E; NETV.H = H; NETV.cfc = cfc;
  // Routes to trace, built from what is really on this Pi.
  const S = [];
  const self = nets.flatMap(n => n.containers.map(c => [n, c])).find(([, c]) => c === "pi-pilot");
  S.push({ id: "app", title: "This Page Reaches The Server", sub: `${location.host}`, path: ["you", "router", "pi", ...(self ? ["n:" + self[0].name, "c:pi-pilot"] : [])],
    steps: [`Your browser opens ${location.host} on your home network.`, `The router passes it to the server at ${ip}${wifi ? " over Wi-Fi" : ""}.`, self ? "Pi Pilot runs in a container on the server's own network, and reads the server over SSH to 127.0.0.1." : "Pi Pilot answers and reads the server over SSH."] });
  S.push({ id: "upd", title: "The Server Checks For Updates", sub: "Going out to the internet", path: ["pi", "router", "inet"],
    steps: ["apt asks the Debian and Raspberry Pi package servers for new packages.", `The request goes to the router at ${d.gateway}.`, "The router sends it out to the internet; replies come back the same way."] });
  const pub = ports.find(p => p.container !== "pi-pilot");
  if (pub) { const n = nets.find(x => x.containers.includes(pub.container));
    S.push({ id: "pub", title: `Open ${pub.container} From Your Device`, sub: `http://${ip}:${pub.host}`, path: ["you", "router", "pi", "n:" + n.name, "c:" + pub.container],
      steps: ["Your device sends the request to the router.", `The router passes it to the server at ${ip}, port ${pub.host}.`, `Docker's published port ${pub.host} hands it to the ${n.name} network.`, `${pub.container} answers on its own port ${pub.inside}.`] }); }
  if (cfc) S.push({ id: "cf", title: "A Visitor Opens Your Public Hostname", sub: "Through the Cloudflare Tunnel", path: ["cf", "c:" + cfc, "n:" + nets.find(n => n.containers.includes(cfc)).name, "pi"],
    steps: ["The visitor reaches Cloudflare's edge, not your home.", `${cfc} already holds an outbound connection to Cloudflare, so the request comes back down it. No router port is open.`, "It then calls the service it is set up for, usually a port on the server."] });
  const out = nets.filter(n => n.driver === "bridge").flatMap(n => n.containers.map(c => [n, c])).find(([, c]) => c !== cfc);
  if (out) S.push({ id: "out", title: `${out[1]} Goes Out To The Internet`, sub: "From a container", path: ["c:" + out[1], "n:" + out[0].name, "pi", "router", "inet"],
    steps: [`${out[1]} sends traffic to its network's gateway${out[0].subnets[0] ? " in " + out[0].subnets[0] : ""}.`, "The server swaps the container's address for its own (NAT) and sends it to the router.", "The router sends it out to the internet; replies come back the same way."] });
  const br = nets.filter(n => n.driver === "bridge");
  if (br.length > 1) { const a = br[0], b = br[1];
    S.push({ id: "iso", title: `${a.containers[0]} Tries To Reach ${b.containers[0]}`, sub: "Between two Docker networks", path: ["c:" + a.containers[0], "n:" + a.name, "pi"], blocked: true,
      steps: [`${a.containers[0]} is on ${a.name}; ${b.containers[0]} is on ${b.name}.`, "Docker blocks traffic between different networks.", "The request stops at the server. To allow it, connect both containers to one shared network."] }); }
  NETV.scens = S;
  if (!S.some(s => s.id === NETV.scen)) NETV.scen = S[0].id;
}
const mcenter = n => { const [x, y, w, h] = NETV.nodes[n]; return [x + w / 2, y + h / 2]; };
function drawMap() {
  if (!NETV.d) return;
  const sc = NETV.scens.find(s => s.id === NETV.scen), hotN = new Set(sc.path);
  const hotE = new Set(sc.path.slice(1).map((n, i) => [sc.path[i], n].sort().join("|")));
  const dk = Object.keys(NETV.nodes).some(k => k.startsWith("n:"));
  const W = dk ? 980 : 670, H = dk ? NETV.H : 300;
  $("#map").setAttribute("viewBox", `10 0 ${W} ${H}`); $("#map").style.maxWidth = dk ? "" : "760px";
  let s = `<rect class="zone" x="440" y="8" width="${dk ? 540 : 220}" height="${H - 20}" rx="0"/><text class="zlabel" x="456" y="30">INSIDE THE PI</text>
    <rect class="zone" x="220" y="40" width="190" height="236" rx="0" style="opacity:.6"/><text class="zlabel" x="232" y="290">HOME NETWORK</text>`;
  for (const [a, b, lbl, port, kind] of NETV.edges) {
    const [x1, y1] = mcenter(a), [x2, y2] = mcenter(b), hot = hotE.has([a, b].sort().join("|")), mx = (x1 + x2) / 2;
    const d = kind === "tunnel" ? `M${x1},${y1} C${x1},${H - 10} ${x2 + 60},${y2 + 70} ${x2},${y2}` : `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
    s += `<path class="edge ${kind || ""} ${hot ? "hot" : ""}" d="${d}"/>`;
    if (port) s += `<text class="port" text-anchor="end" x="${NETV.nodes[b][0] - 8}" y="${y2 - 7}">:${esc(port.replace(/ /g, " :"))}</text>`;
    if (lbl) s += `<text class="elabel" x="${(x1 + x2) / 2 - 10}" y="${(y1 + y2) / 2 - 8}">${esc(lbl)}</text>`;
    if (kind === "tunnel") s += `<text class="elabel" x="420" y="${H - 4}">Outbound tunnel · no router ports open</text>`;
  }
  const d = NETV.d, listen = [...new Set((FWV.d?.ports || []).filter(p => p.proto === "tcp").map(p => p.port))].slice(0, 6);
  for (const [k, [x, y, w, h, t1, t2, t3]] of Object.entries(NETV.nodes)) {
    s += `<g class="node ${hotN.has(k) ? "hot" : ""}"><rect x="${x}" y="${y}" width="${w}" height="${h}" rx="0"/><text class="t1" x="${x + 12}" y="${y + 24}">${esc(t1)}</text><text class="t2" x="${x + 12}" y="${y + 42}">${esc(t2)}</text>${t3 ? `<text class="t3" x="${x + 12}" y="${y + 58}">${esc(t3)}</text>` : ""}
      ${k === "pi" ? `<text class="t3" x="${x + 12}" y="${y + 78}">${listen.length ? "Listens: " + listen.join(" · ") : ""}</text><text class="t3" x="${x + 12}" y="${y + 96}">Firewall: ${FWV.d ? (FWV.d.active ? "basic, on" : "none on incoming") : "–"}</text>` : ""}</g>`;
  }
  if (sc.blocked) { const [x, y] = mcenter("pi"); s += `<text x="${x + 60}" y="${y - 70}" style="font:700 22px var(--display);fill:var(--bad)">✕ Blocked</text>`; }
  $("#map").innerHTML = s;
  fitMapText();
  $("#scen").innerHTML = NETV.scens.map(x => `<button class="${x.id === NETV.scen ? "on" : ""}" data-s="${x.id}"><b>${esc(x.title)}</b><span>${esc(x.sub)}</span></button>`).join("");
  $("#steps").innerHTML = sc.steps.map(t => `<li>${esc(t)}</li>`).join("");
  void d;
}
// Labels never run past their box: anything too long is shortened with "…", and the box's
// tooltip shows the full text.
function fitMapText() {
  $$("#map g.node").forEach(g => {
    const r = g.querySelector("rect"); if (!r) return;
    const maxW = Number(r.getAttribute("width")) - 24, full = [];
    g.querySelectorAll("text").forEach(t => {
      const text = t.textContent; if (!text) return;
      full.push(text);
      if (t.getComputedTextLength() <= maxW) return;
      let lo = 0, hi = text.length;
      while (lo < hi) {
        const mid = Math.ceil((lo + hi) / 2);
        t.textContent = text.slice(0, mid).trimEnd() + "…";
        if (t.getComputedTextLength() <= maxW) lo = mid; else hi = mid - 1;
      }
      t.textContent = text.slice(0, lo).trimEnd() + "…";
      g.dataset.cut = "1";
    });
    if (g.dataset.cut) g.dataset.tip = full.join(" · ");
  });
}
$("#scen").addEventListener("click", e => { const b = e.target.closest("[data-s]"); if (b) { NETV.scen = b.dataset.s; drawMap(); } });
function renderNetTables(d) {
  $("#routeBody").innerHTML = (d.routes || []).map(r => `<tr><td class="num" style="font-weight:600">${esc(r.dest)}</td><td>${esc(r.to)}</td><td class="muted plain" data-tip="${esc(r.raw)}">${esc(r.via)}</td></tr>`).join("") || emptyRow(3, "No routes found.");
  const w = d.wifi;
  $("#linkTitle").textContent = w && w.ssid ? "Wi-Fi Link" : "Network Link";
  $("#wifiSsid").textContent = w?.ssid || d.iface;
  const lat = d.latency;
  $("#wifiBox").innerHTML = ledger([
    w?.ssid ? ["Band And Channel", `${esc(w.band || "–")}${w.channel ? ` · Channel ${w.channel}` : ""}${w.width ? ` · ${w.width} MHz` : ""}`] : null,
    w?.signal != null ? ["Signal", `${w.signal} dBm · ${w.signal >= -60 ? "Strong" : w.signal >= -70 ? "Good" : "Weak"}`, w.signal >= -70 ? "" : "warn"] : null,
    w?.rx ? ["Link Rate", `${w.rx} Mbit/s down · ${w.tx} up`] : null,
    w && w.powersave != null ? ["Power Save", w.powersave ? "On, adds delay" : "Off", w.powersave ? "warn" : "", "Change it in System And Power."] : null,
    ["Address", esc(d.ip)], ["Gateway", esc(d.gateway || "–")], ["DNS", esc((d.dns || []).join(", ") || "–")],
    ...(lat?.targets || []).map(t => [`Latency To ${t.name}`, t.loss >= 100 ? "No Reply" : `${t.avg.toFixed(1)} ms${t.loss ? ` · ${t.loss}% lost` : ""}`, t.loss ? "warn" : ""]),
  ]);
  renderSpeed(d.speed);
  $("#pubBody").innerHTML = (d.published || []).map(p => `<tr><td class="num" style="font-weight:600">${esc(d.ip)}:${p.host}${p.proto !== "tcp" ? "/" + p.proto : ""}</td><td>${esc(p.container)}</td><td class="num muted">port ${p.inside}</td></tr>`).join("")
    + (NETV.cfc ? `<tr><td class="num" style="font-weight:600">Public Hostname</td><td>Via ${esc(NETV.cfc)} (Cloudflare Tunnel)</td><td class="num muted">Set in Cloudflare</td></tr>` : "") || emptyRow(3, "No container ports are published.");
  $("#netBody").innerHTML = (d.docker_networks || []).map(n => `<tr><td><span class="mono" style="font-weight:600">${esc(n.name)}</span><span class="sub">${esc(n.dev || n.driver)}${n.internal ? " · internal only" : ""}</span></td><td class="num">${esc(n.subnets.join(", ") || (n.driver === "host" ? "The Server's own network" : "–"))}</td><td>${n.containers.length ? esc(n.containers.join(", ")) : '<span class="muted">None</span>'}</td></tr>`).join("") || emptyRow(3, "No Docker networks.");
}
function renderSpeed(sp) {
  $("#speedAside").textContent = sp ? `${fmt.when(sp.at)} · ${sp.server || ""}` : "Not run yet";
  // one strip of six figures: steady and peak each way, ping idle and under load
  const tile = (label, val, unit, tipText, cls = "") => `<div class="${cls}" ${tipText ? `data-tip="${esc(tipText)}"` : ""}><span>${label}</span><b>${val}<small>${unit}</small></b></div>`;
  $("#speedBox").className = sp ? "speedtiles" : "pb tight";
  $("#speedBox").innerHTML = sp ? [
    tile("Download, Steady", sp.down.steady.toFixed(1), "Mbit/s", "Median of each second after a 3-second warm-up.", "dl"),
    tile("Download, Peak", sp.down.peak.toFixed(1), "Mbit/s", "", "dl"),
    tile("Upload, Steady", sp.up.steady.toFixed(1), "Mbit/s", "Median of each second after a 3-second warm-up.", "ul"),
    tile("Upload, Peak", sp.up.peak.toFixed(1), "Mbit/s", "", "ul"),
    tile("Ping, Idle", sp.ping, "ms"),
    tile("Ping While Downloading", sp.down.ping_load ?? "–", "ms", "A big rise under load means the router queues too much (bufferbloat).", sp.down.ping_load > 100 ? "warn" : ""),
  ].join("") : `<p class="muted" style="margin:0;font-size:13px">Measures with 4 connections for 12 seconds each way, using the server's own network counters. Uses about 300 MB.</p>`;
}
$("#btnLatency").onclick = async () => { $("#btnLatency").disabled = true; const d = await act("/api/network/latency", {}, "Latency measured"); $("#btnLatency").disabled = false; if (d) loadNet(); };
$("#btnSpeed").onclick = async () => {
  const box = $("#speedRun");
  const j = await runJob(box, "/api/network/speedtest", {}, {
    title: "Speed Test", keep: 0,
    pct: p => p.phase === "down" ? (p.sec / p.of) * 50 : p.phase === "up" ? 50 + (p.sec / p.of) * 50 : p.phase === "done" ? 100 : 2,
    status: p => p.phase === "down" ? `Download ${p.mbps?.toFixed(1)} Mbit/s` : p.phase === "up" ? `Upload ${p.mbps?.toFixed(1)} Mbit/s` : p.phase === "done" ? `${p.down?.toFixed(1)} down · ${p.up?.toFixed(1)} up Mbit/s` : p.server ? `Connected to ${p.server}, ping ${p.ping} ms` : "Finding the nearest server",
    onDone: () => { $("#btnSpeed").disabled = false; loadNet(); },
  });
  if (j) $("#btnSpeed").disabled = true;
};
VIEWS.routing = { enter: () => { if (!FWV.d) loadFwQuiet(); loadNet(); }, theme: drawMap };

// ===================== firewall =====================
const FWV = { d: null, t: null };
async function loadFwQuiet() { try { FWV.d = await api("/api/firewall"); } catch { /* the Firewall screen shows the error */ } }
async function loadFw() {
  const d = await load($("#fwBody"), () => api("/api/firewall")); if (!d) return;
  FWV.d = d; renderFw();
}
function renderFw() {
  const d = FWV.d, on = d.active, pend = d.pending_undo;
  const risky = d.ports.filter(p => p.tone === "bad" && p.allow === false || p.tone === "bad");
  $("#fwMark").className = "mark " + (on && !pend ? "ok" : "warn");
  $("#fwBig").textContent = pend ? `Checking You Can Still Reach The Server · ${d.undo_left ?? ""} s` : on ? "Basic Firewall Is On" : "No Firewall On Incoming Connections";
  $("#fwText").textContent = pend ? "The firewall undoes itself unless this page confirms it can still reach the server." : on ? `Only your home network can reach the server, on the ports allowed below. ${d.dropped ? fmt.num(d.dropped) + " connections blocked so far." : ""}` : `Every device on your network can reach every open port. ${risky.length ? `${risky.length} port${risky.length > 1 ? "s" : ""} should not be open.` : ""}`;
  $("#fwBtns").innerHTML = pend ? `<button class="btn primary" id="fwKeep">Keep It On</button>` : on ? `<button class="btn" id="fwOff">Turn Off…</button>` : `<button class="btn primary" id="fwOn">Turn On Basic Firewall…</button>`;
  setBadge("firewall", on ? 0 : "!", on ? null : "warn", on ? "" : "No firewall on incoming connections");
  $("#fwAside").textContent = `${d.ports.length} Listening`;
  $("#fwBody").innerHTML = d.ports.map(p => {
    const name = p.container ? `${p.name}` : p.name;
    return `<tr><td class="num" style="font-weight:600">${p.port}${p.proto !== "tcp" ? "/" + p.proto : ""}${p.locked ? `<span class="lock" data-tip="Always open: Pi Pilot needs it.">${ico("lock")}</span>` : ""}</td><td>${esc(name)}<span class="sub">${esc(p.container ? "container " + p.container : (p.procs || []).join(", "))}</span></td>
      <td class="${p.all ? "warn" : ""}">${p.all ? "Whole Home Network" : "This Server Only"}</td>
      <td>${p.all ? sw(p.allow, `aria-label="Allow with firewall" data-fwport="${esc(p.key)}" ${p.locked ? 'disabled data-tip="Always allowed."' : ""}`) + `<span class="swlbl ${p.allow ? "ok" : "bad"}">${p.allow ? "Allowed" : "Blocked"}</span>` : '<span class="muted">Not reachable</span>'}</td>
      <td class="wrap ${p.tone === "ok" ? "muted" : p.tone}">${esc(p.advice || "")}</td></tr>`;
  }).join("") || emptyRow(5, "Nothing is listening.");
  $("#fwTool").textContent = [d.nft ? `nftables ${d.nft}` : "", d.ufw ? `ufw ${d.ufw}` : ""].filter(Boolean).join(" · ");
  $("#fwRules").innerHTML = ledger([
    ["Basic Firewall", on ? (pend ? "On, Waiting For Confirmation" : "On") : "Off", on && !pend ? "ok" : "warn"],
    ["Stays On After Restart", d.persistent ? "Yes" : "No"], ["Incoming, Default", d.input_policy === "ACCEPT" && !on ? "Allow" : "Block"],
    HAS.docker ? ["Between Containers And Outside", d.forward_policy === "DROP" ? "Docker's Own Rules" : esc(d.forward_policy)] : null,
    on ? ["Blocked So Far", fmt.num(d.dropped)] : null,
  ]);
  clearTimeout(FWV.t);
  if (pend) FWV.t = setTimeout(loadFw, 2000);
}
async function fwConfirm() {
  // Reaching the app proves the browser still gets through; a fresh info call proves SSH still works.
  await api("/api/info?fresh=1"); await api("/api/firewall/confirm", {});
}
$("#fwBtns").addEventListener("click", e => {
  if (e.target.closest("#fwOn")) {
    const allow = FWV.d.ports.filter(p => p.all && p.allow), block = FWV.d.ports.filter(p => p.all && !p.allow);
    confirmDo("Turn On Basic Firewall?", `<p>Only your home network can reach the server, and only on these ports. Everything else coming in is blocked.</p>
      <div class="rules">${allow.map(p => `<div><span><b>${p.port}</b> ${esc(p.name)}</span><span class="ok">Allow, Home Network${p.locked ? " · Always" : ""}</span></div>`).join("")}${block.map(p => `<div><span><b>${p.port}</b> ${esc(p.name)}</span><span class="bad">Block</span></div>`).join("")}<div><span>Everything Else</span><span class="bad">Block</span></div></div>
      <ul><li>If this page can't confirm within 60 seconds that it still reaches the server, the firewall turns itself off again.</li></ul>`, "Turn On", "btn primary", async () => {
      await api("/api/firewall/enable", {});
      await sleep(1500);
      try { await fwConfirm(); toast("Basic firewall is on", "ok"); } catch (err) { toast("Couldn't confirm: " + err.message + ". It will undo itself.", "bad"); }
      loadFw();
    });
  }
  if (e.target.closest("#fwKeep")) fwConfirm().then(() => { toast("Basic firewall is on", "ok"); loadFw(); }, err => toast(err.message, "bad"));
  if (e.target.closest("#fwOff")) confirmDo("Turn Off The Firewall?", "<p>Every device on your network can reach every open port again. Your port choices are kept for next time.</p>", "Turn Off", "btn solid-danger", async () => { await api("/api/firewall/disable", {}); toast("Firewall turned off", "ok"); loadFw(); });
});
$("#fwBody").addEventListener("click", async e => {
  const s = e.target.closest("[data-fwport]"); if (!s || s.disabled) return;
  const allow = s.getAttribute("aria-checked") !== "true"; s.disabled = true;
  const ok = await act("/api/firewall/port", { key: s.dataset.fwport, allow }, `${s.dataset.fwport} ${allow ? "allowed" : "blocked"}${FWV.d.active ? "" : " when the firewall is on"}`);
  s.disabled = false; if (ok) loadFw();
});
$("#btnFwRules").onclick = async () => { const d = await load(null, () => api("/api/firewall/rules")); if (d) dlg({ title: "Firewall Rules", html: `<pre class="cfg dlgpre">${esc(d.text)}</pre>`, ok: "", cancel: "Close", wide: true }); };
VIEWS.firewall = { enter: loadFw, leave: () => clearTimeout(FWV.t) };

// ===================== updates and software =====================
const UPV = { d: null, tab: "avail", pk: null, pq: "", hist: null, job: null };
async function loadUpd() {
  const d = await load($("#updPanel"), () => api("/api/updates")); if (!d) return;
  UPV.d = d;
  const n = d.packages.length;
  $("#updN").textContent = n; $("#instN").textContent = d.installed_count;
  $("#updSub").textContent = `${n ? `${n} update${n > 1 ? "s" : ""} ready${d.total_size ? `, ${fmt.bytes(d.total_size)} to download` : ""}` : "Everything is up to date"} · checked ${d.checked ? fmt.ago(d.checked) : "never"}${d.reboot_required ? " · restart needed to finish the last update" : ""}`;
  $("#btnInstall").disabled = !n || !!d.running;
  $("#btnInstall").textContent = n ? `Install ${n} Update${n > 1 ? "s" : ""}…` : "Install Updates…";
  setBadge("updates", n, n ? (d.packages.some(p => p.tag === "Security") ? "warn" : "info") : null, n ? "Updates ready to install" : "");
  if (d.running && !UPV.job) { const j = (await api("/api/jobs")).jobs.find(x => x.kind === "apt" && x.state === "running"); if (j) followApt(j.id); }
  renderUpdTab();
  renderAuto(d.auto);
  loadFwm();
}
function renderUpdTab() {
  const d = UPV.d; if (!d) return;
  if (UPV.tab === "avail") {
    $("#updPanel").innerHTML = d.packages.length ? `<table><thead><tr><th>Package</th><th>Installed</th><th>Available</th><th>Source</th><th class="n">Size</th></tr></thead><tbody>${d.packages.map(p => `<tr><td><span class="name">${esc(p.name)}</span>${p.tag ? ` <span class="${p.tag === "Security" ? "warn" : "info"}" style="font-size:12px;font-weight:600;margin-left:6px">${p.tag}</span>` : ""}</td><td class="mono muted">${esc(p.installed)}</td><td class="mono">${esc(p.available)}</td><td class="muted">${esc(p.source)}</td><td class="n">${p.size != null ? fmt.bytes(p.size) : "–"}</td></tr>`).join("")}</tbody></table>`
      : `<div class="pb"><p class="muted" style="margin:0">No updates waiting. Pi Pilot checked ${d.checked ? fmt.when(d.checked) : "never"}${d.reboot_required ? `. <b class="warn">A restart is needed</b> to finish the last update${d.reboot_pkgs.length ? ` (${esc(d.reboot_pkgs.join(", "))})` : ""}.` : "."}</p></div>`;
  } else if (UPV.tab === "inst") renderInstalled();
  else renderHist();
  prepTables($("#updPanel"));
}
async function renderInstalled() {
  if (!UPV.pk) { $("#updPanel").innerHTML = `<div class="pb muted">Loading installed packages…</div>`; const d = await load($("#updPanel"), () => api("/api/packages")); if (!d) return; UPV.pk = d.packages; }
  if (UPV.tab !== "inst") return;
  const q = UPV.pq, rows = UPV.pk.filter(p => !q || p.name.includes(q) || (p.desc || "").toLowerCase().includes(q));
  const head = `<div class="ph"><input class="search" id="pkSearch" placeholder="Search ${UPV.pk.length} Installed Packages" value="${esc(q)}"><div class="btns"><span class="aside">${rows.length} Shown</span><button class="btn sm" id="pkInstall">Install A Package…</button></div></div>`;
  $("#updPanel").innerHTML = head + `<table><thead><tr><th>Package</th><th>Version</th><th>Description</th><th class="n">Size</th><th class="acts">Actions</th></tr></thead><tbody>${rows.slice(0, 300).map(p => `<tr><td class="name">${esc(p.name)}${p.manual ? "" : `<span class="sub">Added as a dependency</span>`}</td><td class="mono muted">${esc(p.version)}</td><td class="muted wrap">${esc(p.desc)}</td><td class="n">${fmt.bytes(p.size)}</td><td class="acts">${p.protected ? `<span class="lock" data-tip="${esc(p.protected)}">${ico("lock")}Protected</span>` : `<button class="link danger" data-pkrm="${esc(p.name)}">Remove…</button>`}</td></tr>`).join("")}${rows.length > 300 ? `<tr><td colspan="5" class="muted">and ${rows.length - 300} more · search to narrow it down</td></tr>` : ""}</tbody></table>`;
  const s = $("#pkSearch"); s.oninput = () => { UPV.pq = s.value.trim().toLowerCase(); const pos = s.selectionStart; renderInstalled(); const n = $("#pkSearch"); n.focus(); n.setSelectionRange(pos, pos); };
}
async function renderHist() {
  if (!UPV.hist) { $("#updPanel").innerHTML = `<div class="pb muted">Loading history…</div>`; const d = await load($("#updPanel"), () => api("/api/updates/history")); if (!d) return; UPV.hist = d.history; }
  if (UPV.tab !== "hist") return;
  $("#updPanel").innerHTML = `<table><thead><tr><th>When</th><th>What</th><th>Packages</th><th>Result</th></tr></thead><tbody>${UPV.hist.map((h, i) => `<tr><td class="num">${esc(h.start)}</td><td class="mono" style="font-size:12px">${esc(h.cmd)}</td><td>${h.changes.length ? `<button class="link" data-hist="${i}">${h.changes.length} package${h.changes.length > 1 ? "s" : ""}</button>` : "–"}</td><td>${h.error ? `<span class="st bad">${esc(h.error)}</span>` : stOk("OK")}</td></tr>`).join("") || emptyRow(4, "No package changes recorded.")}</tbody></table>`;
}
$("#updPanel").addEventListener("click", async e => {
  const h = e.target.closest("[data-hist]");
  if (h) { const x = UPV.hist[+h.dataset.hist]; dlg({ title: `${x.cmd}`, html: `<p class="muted">${esc(x.start)} · by ${esc(x.by || "–")}</p><div class="rules">${x.changes.map(c => `<div><span><b>${esc(c.name)}</b></span><span class="muted">${esc(c.action)} · ${esc(c.version)}</span></div>`).join("")}</div>`, ok: "", cancel: "Close" }); }
  const rm = e.target.closest("[data-pkrm]");
  if (rm) {
    const name = rm.dataset.pkrm;
    let dry; try { dry = await api("/api/packages/remove", { name, dry: true }); } catch (err) { return dlg({ title: `Can't Remove ${name}`, html: `<p>${esc(err.message)}</p>`, ok: "", cancel: "Close" }); }
    confirmDo(`Remove ${name}?`, `<p>apt will remove ${dry.would_remove.length} package${dry.would_remove.length > 1 ? "s" : ""}:</p><div class="cmd">${esc(dry.would_remove.join("\n"))}</div><ul><li>Settings files are kept, so installing it again restores them.</li></ul>`, "Remove", "btn solid-danger", async () => {
      const d = await api("/api/packages/remove", { name }); UPV.pk = null; followApt(d.job);
    });
  }
  if (e.target.closest("#pkInstall")) installDialog();
});
function installDialog() {
  dlg({ title: "Install A Package", html: `<p>Search Debian and Raspberry Pi packages.</p><input class="search wide" id="pkq" placeholder="Package Name, e.g. htop"><div class="rules pkres" id="pkres"></div>`, ok: "", cancel: "Close" });
  let t, pickName = null;
  $("#pkq").oninput = () => { clearTimeout(t); t = setTimeout(async () => {
    const q = $("#pkq").value.trim(); if (q.length < 2) { $("#pkres").innerHTML = ""; return; }
    const d = await api(`/api/packages/search?q=${encodeURIComponent(q)}`).catch(err => ({ results: [], error: err.message }));
    $("#pkres").innerHTML = d.results.slice(0, 30).map(r => `<div><span><b>${esc(r.name)}</b> <span class="muted">${esc(r.desc)}</span></span><button class="btn sm" data-pkadd="${esc(r.name)}">Install</button></div>`).join("") || `<div class="muted">${esc(d.error || "No package found.")}</div>`;
  }, 300); };
  $("#pkres").onclick = async e => { const b = e.target.closest("[data-pkadd]"); if (!b) return; pickName = b.dataset.pkadd; dlgClose(true);
    const d = await act("/api/packages/install", { name: pickName }); if (d) { UPV.pk = null; followApt(d.job); } };
}
function followApt(id) {
  UPV.job = id; $("#btnInstall").disabled = true; $("#btnCheck").disabled = true;
  jobBox($("#aptRun"), id, { title: "Installing", keep: 10, pct: p => p.pct ?? null, status: p => p.package ? `${p.stage} ${p.package}` : p.stage || "Starting",
    onDone: d => { UPV.job = null; $("#btnCheck").disabled = false; toast(d.state === "ok" ? "Packages installed" : "Install failed: see the output", d.state === "ok" ? "ok" : "bad"); UPV.pk = null; UPV.hist = null; loadUpd(); } });
}
$("#btnCheck").onclick = async () => {
  $("#btnCheck").disabled = true;
  await runJob($("#aptRun"), "/api/updates/check", {}, { title: "Checking For Updates", keep: 4, onDone: () => { $("#btnCheck").disabled = false; loadUpd(); setTimeout(() => { if (!UPV.job) $("#aptRun").hidden = true; }, 2500); } });
};
$("#btnInstall").onclick = () => {
  const d = UPV.d, k = d.packages.some(p => p.tag === "Kernel"), dkr = d.packages.some(p => /^(docker|containerd)/.test(p.name));
  confirmDo(`Install ${d.packages.length} Update${d.packages.length > 1 ? "s" : ""}?`, `<p>Downloads ${d.total_size ? "about " + fmt.bytes(d.total_size) : "the packages"} and installs them, with output shown live.</p><ul>${k ? "<li>Includes a new kernel or firmware: restart afterwards, when you choose.</li>" : ""}${dkr ? "<li>Docker restarts during the upgrade; containers are down for a few seconds.</li>" : ""}<li>It keeps running on the server even if you close this page.</li></ul>`, "Install Updates", "btn primary", async () => {
    const r = await api("/api/updates/install", {}); followApt(r.job);
  });
};
$$("#updTabs button").forEach(b => b.onclick = () => { $$("#updTabs button").forEach(x => x.classList.toggle("on", x === b)); UPV.tab = b.dataset.u; renderUpdTab(); });
function renderAuto(a) {
  const vendor = /^(Debian|Ubuntu|Raspbian)\b/.exec(INFO.os || "")?.[1] || "";   // whose security fixes these are
  $("#autoRows").innerHTML = `<div><div><b>Install Security Fixes Automatically</b><p>${a.installed ? `unattended-upgrades installs ${vendor || "the system's"} security fixes each night.` : `Installs the unattended-upgrades package, which applies ${vendor || "the system's"} security fixes each night.`}</p></div>${sw(a.security, 'id="autoSec" aria-label="Automatic security fixes"')}</div>
    <div><div><b>Refresh Package Lists Daily</b><p>apt checks for new versions twice a day so this page stays current.</p></div>${a.daily_timer ? stOk("On") : stOff("Off")}</div>`;
  $("#autoSec").onclick = () => {
    const on = !a.security;
    confirmDo(on ? "Install Security Fixes Automatically?" : "Stop Automatic Security Fixes?", on ? `<p>${a.installed ? "Turns on" : "Installs and turns on"} unattended-upgrades. Each night it installs security fixes${vendor ? ` from ${vendor}` : ""}, never new feature versions.</p><ul><li>A kernel fix still needs a restart, which it never does by itself.</li></ul>` : "<p>Security fixes then wait until you install them here.</p>", on ? "Turn On" : "Turn Off", "btn primary", async () => {
      const d = await api("/api/updates/auto", { security: on }); if (d.job) followApt(d.job); else { toast("Saved", "ok"); loadUpd(); }
    });
  };
}
async function loadSysVer() {
  $("#fwmTitle").textContent = "System Version";
  const v = await load($("#fwmBox"), () => api("/api/updates/system")); if (!v) return;
  const when = t => t ? new Date(t * 1000).toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }) : null;
  $("#fwmAside").innerHTML = v.reboot ? '<span class="warn">Restart Needed</span>' : "Up To Date";
  $("#fwmBox").innerHTML = ledger([
    v.os && ["Operating System", esc(v.os)],
    v.kernel && ["Running Kernel", `<span class="mono">${esc(v.kernel)}</span>`],
    v.kernel_waiting && ["Newest Installed Kernel", `<span class="mono">${esc(v.newest)}</span>`, "warn"],
    v.reboot && ["Restart To Finish", v.pkgs.length ? esc(v.pkgs.slice(0, 6).join(", ") + (v.pkgs.length > 6 ? ` and ${v.pkgs.length - 6} more` : "")) : "Updates are waiting for a restart", "warn"],
    v.last_apt && ["Last Software Change", esc(when(v.last_apt))],
    v.boot && ["Running Since", esc(when(v.boot))],
  ].filter(Boolean)) + (v.reboot ? `<div style="padding-top:10px"><button class="btn sm" data-goto="system">Restart In System And Power…</button></div>` : "");
}
document.addEventListener("click", e => { const b = e.target.closest("[data-goto]"); if (b) go(b.dataset.goto); });
async function loadFwm() {
  if (!INFO.pi) return loadSysVer();
  $("#fwmTitle").textContent = "Firmware";
  if (!HAS["rpi-eeprom-update"]) { $("#fwmAside").textContent = "rpi-eeprom not installed"; $("#fwmBox").innerHTML = ""; return; }
  const f = await load($("#fwmBox"), () => api("/api/updates/firmware")); if (!f) return;
  $("#fwmAside").textContent = f.update ? "Update Available" : "Up To Date";
  $("#fwmBox").innerHTML = ledger([["Bootloader Installed", esc(f.current || "–")], ["Latest Available", esc(f.latest || "–"), f.update ? "warn" : "ok"], ["Release Channel", esc(f.channel || "default")], f.pending ? ["Waiting", "Installs at the next restart", "warn"] : null])
    + (f.update ? `<div style="padding-top:10px"><button class="btn sm primary" id="fwmApply">Update Bootloader…</button></div>` : "");
  $("#fwmApply")?.addEventListener("click", () => confirmDo("Update The Bootloader?", "<p>Stages the new bootloader. It is written to the board's EEPROM at the next restart.</p><ul><li>Don't unplug the Pi during that restart.</li></ul>", "Update", "btn primary", async () => { const d = await api("/api/updates/firmware", {}); toast(d.reboot ? "Staged: restart to finish" : "Done", "ok"); loadFwm(); }));
}
VIEWS.updates = { enter: loadUpd };

// ===================== startup =====================
async function loadStartup() {
  const d = await load($("#startBody"), () => api("/api/startup")); if (!d) return;
  $("#startSub").textContent = `Last boot took ${d.total ? d.total.toFixed(1) + " s" : "–"}${d.parts ? ` (kernel ${d.parts.kernel} s, system ${d.parts.userspace} s)` : ""} · ${d.items.filter(i => i.enabled).length} things start at boot`;
  const impact = s => s == null ? ["–", "muted"] : s >= 5 ? ["High", "st warn"] : s >= 1 ? ["Medium", ""] : ["Low", ""];
  $("#startBody").innerHTML = d.items.map(i => {
    const [im, cls] = i.enabled ? impact(i.secs) : ["None", "muted"];
    return `<tr data-needs="${i.kind === "Container" ? "docker" : ""}"><td class="name">${esc(i.name)}${i.protected ? `<span class="lock" data-tip="${esc(i.protected)}">${ico("lock")}Protected</span>` : i.caution ? `<span class="caution" data-tip="${esc(i.caution)}">Caution</span>` : ""}</td><td>${esc(i.kind)}</td><td class="${cls}">${im}</td><td class="n">${i.secs != null ? i.secs.toFixed(1) + " s" : "–"}</td>
      <td class="acts">${sw(i.enabled, `aria-label="Start at boot" data-st="${esc(i.name)}" data-kind="${esc(i.kind)}" ${i.protected ? 'disabled data-tip="Protected: always starts at boot."' : ""}`)}</td></tr>`;
  }).join("");
  $$("#startBody tr[data-needs='']").forEach(tr => tr.removeAttribute("data-needs"));
}
$("#startBody").addEventListener("click", async e => {
  const s = e.target.closest("[data-st]"); if (!s || s.disabled) return;
  const on = s.getAttribute("aria-checked") !== "true", name = s.dataset.st, kind = s.dataset.kind;
  const go2 = async () => { s.disabled = true; const ok = await act("/api/startup/toggle", { name, kind, on }, `${name} ${on ? "starts" : "no longer starts"} at boot`); s.disabled = false; if (ok) loadStartup(); };
  if (!on && kind === "Container") confirmDo(`Stop ${name} Starting At Boot?`, `<p>Sets its restart policy to Never. It keeps running now, but won't start after the next restart.</p>`, "Turn Off", "btn primary", go2);
  else go2();
});
$("#btnChain").onclick = async () => { const d = await load(null, () => api("/api/startup/chain")); if (d) dlg({ title: "Boot Timeline", html: `<p class="muted">The chain of units the boot waited on, from systemd-analyze. Times after @ are when each was ready; after + how long it took.</p><pre class="cfg dlgpre">${esc(d.text)}</pre>`, ok: "", cancel: "Close", wide: true }); };
VIEWS.startup = { enter: loadStartup };

// ===================== scheduled tasks =====================
const TK = { list: [], sel: null, q: "" };
const TKIND = { user: "Yours", app: "Container", system: "System", package: "System" };
async function loadTasks() {
  const d = await load($("#taskBody"), () => api("/api/tasks")); if (!d) return;
  TK.list = d.tasks; renderTasks();
}
function renderTasks() {
  const L = TK.list.filter(t => !TK.q || (t.name + " " + (t.cmd || "") + " " + t.src).toLowerCase().includes(TK.q));
  const off = TK.list.filter(t => !t.on).length;
  $("#taskSub").textContent = `${TK.list.length} tasks · ${TK.list.length - off} enabled · ${off} disabled · right-click a task for more`;
  setBadge("tasks", TK.list.length);
  $("#taskBody").innerHTML = L.map(t => `<tr class="task-row ${t.on ? "" : "off"} ${t.id === TK.sel ? "sel" : ""}" data-t="${esc(t.id)}">
    <td class="tk-name"><span class="name" data-tip="${esc(t.name)}">${esc(t.name)}</span>${t.cmd ? `<span class="sub mono" data-tip="${esc(t.cmd)}">${esc(t.cmd)}</span>` : ""}</td><td class="tk-runs">${esc(t.runs)}</td><td class="num">${t.on ? (t.next ? fmt.when(t.next) : '<span class="muted">–</span>') : '<span class="muted">Disabled</span>'}</td><td class="num muted">${t.last ? fmt.when(t.last) : "–"}</td>
    <td class="${t.result === "OK" ? "st ok" : t.result ? "st warn" : "muted"}">${esc(t.result || "–")}</td>
    <td><span class="kindtag" data-tip="${t.kind === "user" ? "Your own cron job. It can be edited or deleted." : t.kind === "app" ? "Set inside the container. Change it in the container's settings." : "Installed by a system package. It can be disabled, not deleted."}">${TKIND[t.kind] || t.kind}</span><span class="sub">${esc(t.src)}</span></td>
    <td class="acts">${sw(t.on, `aria-label="Enabled" data-tsw="${esc(t.id)}" ${t.kind === "app" ? 'disabled data-tip="Controlled by the container."' : ""}`)}</td>
    <td class="acts" style="width:44px"><button class="iconbtn" data-tip="More" data-tmore="${esc(t.id)}" data-menu-btn>${ico("dots")}</button></td></tr>`).join("") || emptyRow(8, TK.q ? "No task matches." : "No scheduled tasks.");
}
const tget = id => TK.list.find(t => t.id === id);
function taskMenu(id, x, y, btn) {
  TK.sel = id; renderTasks();
  const t = tget(id), user = t.kind === "user";
  const html = `<button data-v="run" ${t.kind === "app" ? "disabled" : ""}>Run Now</button><button data-v="toggle" ${t.kind === "app" ? "disabled" : ""}>${t.on ? "Disable" : "Enable"}</button>
    <button data-v="edit" ${user ? "" : "disabled"}>Edit…</button><button data-v="log" ${t.kind === "app" ? "disabled" : ""}>View Last Output</button><hr>
    <button data-v="delete" class="danger" ${user ? "" : "disabled"}>Delete…<kbd>${t.kind === "app" ? "Container" : user ? "Del" : "System"}</kbd></button>`;
  const fn = v => taskAction(v, t);
  const items = document.body.classList.contains("ro") ? `<button data-v="log" ${t.kind === "app" ? "disabled" : ""}>View Last Output</button>` : html;
  if (btn) menuAt(btn, items, fn); else openMenu(items, x, y, fn);
}
async function taskAction(v, t) {
  if (v === "toggle") { if (await act("/api/tasks/toggle", { id: t.id, on: !t.on }, `${t.name} ${t.on ? "disabled" : "enabled"}`)) loadTasks(); }
  else if (v === "run") confirmDo(`Run ${t.name} Now?`, `<p>Starts it once, now, outside its schedule.</p>${t.cmd ? `<div class="cmd">${esc(t.cmd)}</div>` : ""}`, "Run Now", "btn primary", async () => { await api("/api/tasks/run", { id: t.id }); toast(`${t.name} started`, "ok"); setTimeout(loadTasks, 3000); });
  else if (v === "log") { const d = await load(null, () => api(`/api/tasks/output?id=${encodeURIComponent(t.id)}`)); if (d) dlg({ title: `${t.name}: Last Output`, html: `<pre class="cfg dlgpre">${esc(d.text || "No output recorded yet.")}</pre>`, ok: "", cancel: "Close", wide: true }); }
  else if (v === "delete") confirmDo(`Delete ${t.name}?`, `<p>Removes this job from ${esc(t.user || INFO.user || "your")}'s crontab. It can't be undone from here.</p><div class="cmd">${esc(t.schedule || t.runs)}  ${esc(t.cmd || "")}</div><ul><li>To keep it but stop it running, choose Disable instead.</li></ul>`, "Delete Task", "btn solid-danger", async () => { await api("/api/tasks/delete", { id: t.id }); toast(`${t.name} deleted`, "ok"); TK.sel = null; loadTasks(); });
  else if (v === "edit") taskForm(t);
}
const CRON_PRESETS = [["@hourly", "Every Hour"], ["*/5 * * * *", "Every 5 Minutes"], ["*/15 * * * *", "Every 15 Minutes"], ["0 3 * * *", "Daily 03:00"], ["30 2 * * *", "Daily 02:30"], ["0 4 * * 0", "Weekly, Sunday 04:00"], ["0 5 1 * *", "Monthly, 1st 05:00"], ["@reboot", "At Every Boot"]];
function taskForm(t) {
  const edit = !!t;
  dlg({ title: edit ? `Edit ${t.name}` : "New Scheduled Task", html: `
    <label class="field"><span>Name</span><input class="search wide" id="tfName" placeholder="e.g. Back Up RouterDash" value="${esc(t?.name || "")}"></label>
    <label class="field"><span>Command</span><input class="search wide mono" id="tfCmd" placeholder="${esc((INFO.home || "~") + "/backup.sh")}" value="${esc(t?.cmd || "")}"></label>
    <div class="field"><span>Schedule</span><div class="frow"><input class="search mono" id="tfSched" placeholder="30 2 * * *" value="${esc(t?.schedule || "0 3 * * *")}"><button class="btn" id="tfPreset" type="button">Presets</button></div><small class="muted">Five cron fields: minute, hour, day, month, weekday. Or @daily, @hourly, @reboot.</small></div>
    <div class="field"><span>Run As</span><div class="tabs" id="tfUser"><button class="${(t?.user || ME()) === ME() ? "on" : ""}" data-u="${esc(ME())}" type="button">${esc(ME())}</button>${ME() === "root" ? "" : `<button class="${t?.user === "root" ? "on" : ""}" data-u="root" type="button" ${edit ? "disabled" : ""}>root</button>`}</div></div>`,
    ok: edit ? "Save" : "Create Task", run: async () => {
      const body = { name: $("#tfName").value, cmd: $("#tfCmd").value, schedule: $("#tfSched").value, user: $("#tfUser .on").dataset.u };
      if (edit) await api("/api/tasks/cron/update", { id: t.id, ...body }); else await api("/api/tasks/cron", body);
      toast(edit ? "Task saved" : "Task created", "ok"); loadTasks();
    } });
  $("#tfUser").onclick = e => { const b = e.target.closest("[data-u]"); if (!b || b.disabled) return; $$("#tfUser button").forEach(x => x.classList.toggle("on", x === b)); };
  $("#tfPreset").setAttribute("data-menu-btn", "");
  $("#tfPreset").onclick = e => { e.stopPropagation(); const r = e.currentTarget.getBoundingClientRect(); openMenu(CRON_PRESETS.map(([v, l]) => `<button data-v="${v}">${l}<kbd>${v}</kbd></button>`).join(""), r.left, r.bottom + 4, v => { $("#tfSched").value = v; }); };
}
$("#btnNewTask").onclick = () => taskForm(null);
$("#taskSearch").oninput = e => { TK.q = e.target.value.trim().toLowerCase(); renderTasks(); };
$("#taskBody").addEventListener("contextmenu", e => { const r = e.target.closest("tr[data-t]"); if (!r) return; e.preventDefault(); e.stopPropagation(); taskMenu(r.dataset.t, e.clientX, e.clientY); });
$("#taskBody").addEventListener("click", e => {
  const s = e.target.closest("[data-tsw]"); if (s) { e.stopPropagation(); if (!s.disabled) taskAction("toggle", tget(s.dataset.tsw)); return; }
  const m = e.target.closest("[data-tmore]"); if (m) { taskMenu(m.dataset.tmore, 0, 0, m); return; }
  const r = e.target.closest("tr[data-t]"); if (r) { TK.sel = r.dataset.t; renderTasks(); }
});
addEventListener("keydown", e => { if (e.key === "Delete" && current === "tasks" && TK.sel && !$("#scrim").classList.contains("on") && !e.target.closest("input")) { const t = tget(TK.sel); if (t?.kind === "user") taskAction("delete", t); } });
VIEWS.tasks = { enter: loadTasks };

// ===================== storage =====================
const STV = { d: null };
async function loadSto() {
  const d = await load($("#fsBody"), () => api("/api/storage")); if (!d) return;
  STV.d = d; DRIVE = d;
  const root = d.mounts.find(m => m.mount === "/");
  $("#stoSub").textContent = root ? `${fmt.bytes(root.free)} free of ${fmt.bytes(root.size)} on the system drive` : "";
  $("#fsBody").innerHTML = d.mounts.map(m => { const pct = m.size ? m.used / m.size * 100 : 0; return `<tr><td class="mono" style="font-weight:600">${esc(m.mount)}</td><td class="mono muted">${esc(m.dev.replace("/dev/", ""))}</td><td>${esc(m.type)}</td><td><span class="meter ${pct > 90 ? "bad" : pct > 80 ? "warn" : ""}"><i style="width:${pct.toFixed(0)}%"></i></span><span class="num">${pct.toFixed(0)}%</span></td><td class="n">${fmt.bytes(m.free)}</td><td class="n">${fmt.bytes(m.size)}</td></tr>`; }).join("");
  const sc = d.scan;
  $("#scanAside").textContent = sc ? `Scanned ${fmt.when(sc.at)}` : "Not scanned yet";
  $("#bigDirs").innerHTML = sc ? sc.rows.filter(r => r.depth >= 1).sort((a, b) => b.size - a.size).slice(0, 10).map(r => `<div><dt class="mono" style="font-size:12.5px">${esc(r.path)}</dt><dd>${fmt.bytes(r.size)}</dd></div>`).join("") : `<p class="muted" style="margin:0;font-size:13px">Scan Folders finds what uses the most space. It reads the whole drive and takes about a minute.</p>`;
  const dk = d.docker || {}, img = dk.Images;
  $("#cleanRows").innerHTML = `<div><div><b>Downloaded Package Files</b><p>${fmt.bytes(d.apt_cache)} of installers apt keeps after updating. Safe to delete.</p></div><button class="btn sm" data-clean="apt" ${d.apt_cache > 0 ? "" : "disabled"}>Clean</button></div>
    <div><div><b>System Log</b><p>${esc(d.journal || "–")} of logs${d.journal_persistent ? " kept across restarts" : ""}. Cleaning keeps the last 7 days.</p></div><button class="btn sm" data-clean="journal">Clean</button></div>
    ${img ? `<div data-needs="docker"><div><b>Unused Docker Images</b><p>${esc(img.Reclaimable)} could be freed from ${esc(img.Size)} of images.</p></div><button class="btn sm" data-go="containers">Review</button></div>` : ""}`;
  $("#cleanAside").textContent = "";
  const drv = d.drives.find(x => d.root?.includes(x.name)) || d.drives[0];
  $("#driveAside").textContent = drv ? `${drv.model || drv.name} · ${fmt.bytes(drv.size)}` : "";
  $("#driveBox").innerHTML = drv ? ledger([
    drv.usb ? ["Connection", `USB ${esc(drv.usb.usb)} · ${drv.usb.speed >= 5000 ? drv.usb.speed / 1000 + " Gbit/s" : drv.usb.speed + " Mbit/s"}`] : drv.tran ? ["Connection", esc(drv.tran.toUpperCase())] : INFO.virt ? ["Connection", "Virtual Disk"] : null,
    drv.usb ? ["Driver", esc(drv.usb.driver), drv.usb.driver === "uas" ? "" : "warn", drv.usb.driver === "uas" ? "" : "usb-storage is slower than UAS. Some enclosures and flash drives only support usb-storage."] : null,
    ["Partitions", (drv.parts || []).map(p => `${esc(p.name)} ${esc(p.fs || "")} ${p.mount ? "· " + esc(p.mount) : ""}`).join("<br>")],
    d.speed?.read != null && d.speed?.write != null ? ["Measured Speed", `Read ${d.speed.read} MB/s · Write ${d.speed.write} MB/s`, d.speed.write < 20 ? "warn" : "ok", `Tested ${fmt.when(d.speed.at)}, cache bypassed.`] : ["Measured Speed", "Not tested yet"],
    ["Read Errors Since Boot", d.errors ? String(d.errors) : "None", d.errors ? "bad" : "ok"],
    HAS.smartctl ? ["Health Report", "smartctl available"] : null,
  ]) : "";
  $("#btnMove").disabled = !(d.other_drives || []).length;
  $("#btnMove").dataset.tip = (d.other_drives || []).length ? "" : "Plug in a second drive to move the system onto it.";
  applyHas();
}
$("#cleanRows").addEventListener("click", e => {
  const b = e.target.closest("[data-clean]"); if (!b || b.disabled) return;
  const w = b.dataset.clean;
  confirmDo(w === "apt" ? "Delete Downloaded Package Files?" : "Clean The System Log?", w === "apt" ? "<p>Deletes the installers apt keeps in /var/cache/apt. Installed software is not touched.</p>" : "<p>Deletes log entries older than 7 days. Recent logs stay.</p>", "Clean", "btn primary", async () => { await api("/api/storage/clean", { what: w }); toast("Cleaned", "ok"); loadSto(); });
});
$("#btnScan").onclick = async () => { $("#btnScan").disabled = true; await runJob($("#stoRun"), "/api/storage/scan", {}, { title: "Scanning Folders", keep: 3, onDone: () => { $("#btnScan").disabled = false; loadSto(); setTimeout(() => { $("#stoRun").hidden = true; }, 2500); } }); };
$("#btnDiskTest").onclick = () => confirmDo("Test Drive Speed?", "<p>Writes a 256 MB test file to the system drive, reads it back with the cache bypassed, then deletes it.</p><ul><li>Takes up to a minute on a slow drive. Other disk work slows down meanwhile.</li></ul>", "Start Test", "btn primary", async () => {
  const r = await api("/api/storage/speedtest", {}); $("#btnDiskTest").disabled = true;
  jobBox($("#stoRun"), r.job, { title: "Drive Speed Test", keep: 3, onDone: d => { $("#btnDiskTest").disabled = false; if (d.result) toast(`Read ${d.result.read} MB/s · Write ${d.result.write} MB/s`, "ok"); loadSto(); } });
});
$("#btnMove").onclick = () => dlg({ title: "Move The System To Another Drive", html: `<p>Pi Pilot doesn't copy a running system by itself: it's safest done with the Pi's own tools.</p><ul><li>Install <span class="mono">rpi-clone</span> and run <span class="mono">sudo rpi-clone sdb</span> in the Terminal, or use SD Card Copier on a desktop Pi.</li><li>Then set the boot order in Hardware, Bootloader Settings, so the Pi starts from the new drive.</li><li>Back up first.</li></ul>`, ok: "", cancel: "Close" });
VIEWS.storage = { enter: loadSto };

// ===================== backup and restore =====================
const BKV = { d: null };
const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
async function loadBk() {
  const d = await load($("#bkBody"), () => api("/api/backup")); if (!d) return;
  BKV.d = d;
  const c = d.config, last = d.last;
  $("#bkSub").textContent = `Saved on the server in ${d.dir} · ${fmt.bytes(d.free)} free`;
  $("#bkMark").className = "mark " + (last && Date.now() / 1000 - last.at < 14 * 86400 ? "ok" : "warn");
  $("#bkBig").textContent = last ? `Last Backup ${fmt.when(last.at)}` : "No Backup Yet";
  $("#bkText").textContent = last ? `${fmt.bytes(last.size)} · ${(last.sets || []).map(s => d.sets[s]).join(", ") || "backup"}${c.schedule.on ? ` · next ${DAYS[c.schedule.day]} ${c.schedule.time} ${schedZone()}` : " · no schedule"}` : "If the drive fails, everything on it is lost. Back up now, then copy the file somewhere else with Download.";
  setBadge("backup", last ? 0 : "!", last ? null : "warn", last ? "" : "Never backed up");
  $("#btnBackup").disabled = d.running;
  $("#bkSets").innerHTML = Object.entries(d.sets).map(([k, label]) => `<div ${k === "containers" ? 'data-needs="docker"' : ""}><div><b>${esc(label)}</b><p>${esc({ containers: `Docker volumes: ${Object.entries(d.volumes).filter(([, v]) => v.length).map(([n, v]) => `${n} (${v.length})`).join(", ") || "none"}`, system: "/etc, boot config, crontabs, root's SSH keys and /opt", home: `Everything in ${INFO.home || "your home folder"} except these backups and caches` }[k])} · about ${fmt.bytes(d.estimate[k])}</p></div>${sw(c.sets.includes(k), `data-bkset="${k}" aria-label="Include ${esc(label)}"`)}</div>`).join("");
  $("#bkWhere").innerHTML = `<div><dt>Folder</dt><dd class="text mono">${esc(d.dir)}</dd></div>
    <div><dt>Keep</dt><dd class="text"><button class="btn sm" id="bkKeep"></button></dd></div>
    <div><dt>Weekly Backup</dt><dd class="text">${sw(c.schedule.on, 'id="bkSchedOn" aria-label="Weekly backup"')}</dd></div>
    <div><dt>On</dt><dd class="text"><span class="frow"><button class="btn sm" id="bkDay"></button><button class="btn sm" id="bkTime"></button>${zoneTag()}</span></dd></div>
    <div><dt data-tip="A backup on the same drive doesn't survive the drive failing.">Copy Elsewhere</dt><dd class="text muted">Use Download on a backup below</dd></div>`;
  pick($("#bkKeep"), [1, 2, 3, 4, 6, 8, 12].map(n => ({ v: String(n), label: `Last ${n}` })), String(c.keep), v => saveBk({ keep: +v }));
  pick($("#bkDay"), DAYS.map((l, i) => ({ v: String(i), label: l })), String(c.schedule.day), v => saveBk({ schedule: { ...c.schedule, day: +v } }));
  pick($("#bkTime"), ["00:00", "01:00", "02:00", "03:00", "04:00", "05:00", "12:00", "22:00", "23:00"].map(v => ({ v, label: v })), c.schedule.time, v => saveBk({ schedule: { ...c.schedule, time: v } }));
  $("#bkSchedOn").onclick = () => saveBk({ schedule: { ...c.schedule, on: !c.schedule.on } });
  $("#bkAside").textContent = `${d.files.length} Saved · Keeps The Last ${c.keep}`;
  $("#bkBody").innerHTML = d.files.map(f => `<tr><td class="name">${fmt.when(f.at)}<span class="sub mono">${esc(f.name)}</span></td><td>${esc((f.sets || []).map(s => d.sets[s]).join(", ") || "–")}</td><td class="n">${fmt.bytes(f.size)}</td>
    <td class="acts"><a class="link" href="${sUrl(`/api/backup/download?name=${encodeURIComponent(f.name)}`)}" download>Download</a><button class="link" data-bkr="${esc(f.name)}">Restore…</button><button class="link danger" data-bkd="${esc(f.name)}">Delete…</button></td></tr>`).join("") || emptyRow(4, "No backups yet.");
  applyHas();
}
async function saveBk(change) {
  const c = BKV.d.config, body = { sets: c.sets, keep: c.keep, schedule: c.schedule, ...change };
  if (await act("/api/backup/config", body, "Saved")) loadBk(); else loadBk();
}
$("#bkSets").addEventListener("click", e => { const s = e.target.closest("[data-bkset]"); if (!s) return; const k = s.dataset.bkset, sets = new Set(BKV.d.config.sets); sets.has(k) ? sets.delete(k) : sets.add(k); saveBk({ sets: [...sets] }); });
$("#btnBackup").onclick = async () => {
  $("#btnBackup").disabled = true;
  await runJob($("#bkRun"), "/api/backup/run", {}, { title: "Backing Up", keep: 3, status: p => p.bytes ? `${p.stage} · ${fmt.bytes(p.bytes)} written` : p.stage || "", onDone: d => { toast(d.state === "ok" ? "Backup saved" : "Backup failed", d.state === "ok" ? "ok" : "bad"); loadBk(); } });
  setTimeout(() => { if (!BKV.d?.running) $("#btnBackup").disabled = false; }, 1500);
};
$("#bkBody").addEventListener("click", async e => {
  const del = e.target.closest("[data-bkd]");
  if (del) confirmDo("Delete This Backup?", `<p><span class="mono">${esc(del.dataset.bkd)}</span> is deleted from the server. A copy you downloaded is not affected.</p>`, "Delete", "btn solid-danger", async () => { await api("/api/backup/delete", { name: del.dataset.bkd }); toast("Backup deleted", "ok"); loadBk(); });
  const r = e.target.closest("[data-bkr]");
  if (r) {
    const name = r.dataset.bkr, c = await load(null, () => api(`/api/backup/contents?name=${encodeURIComponent(name)}`)); if (!c) return;
    dlg({ title: "Restore From Backup", html: `<p>Pick what to restore from <span class="mono">${esc(name)}</span>.</p><div class="rules pkres">${c.items.map((it, i) => `<div><label class="cklbl"><input type="checkbox" class="ck" data-rp="${i}"> <span class="mono">/${esc(it.path)}</span></label><span class="muted">${fmt.num(it.files)} files</span></div>`).join("")}</div>
      <div class="prio"><label><input type="radio" name="rto" value="folder" checked> Into a new folder in ${esc(INFO.home || "your home folder")} <span class="muted">Safe: compare and copy back what you need</span></label><label><input type="radio" name="rto" value="original"> Over the original files <span class="muted">Replaces what is there now</span></label></div>
      <label class="ack" id="rtoAck" hidden><input type="checkbox" class="ck" id="rtoOk"> I understand the current files are replaced by the backup's copies, and newer changes in them are lost.</label>`,
      ok: "Restore", run: async body => {
        const paths = $$("[data-rp]:checked", body).map(x => c.items[+x.dataset.rp].path); if (!paths.length) throw new Error("Pick at least one item");
        const to = $("input[name=rto]:checked", body).value;
        if (to === "original" && !$("#rtoOk").checked) throw new Error("Tick the box to confirm overwriting the original files");
        const d = await api("/api/backup/restore", { name, paths, to });
        jobBox($("#bkRun"), d.job, { title: "Restoring", keep: 4, onDone: x => toast(x.state === "ok" ? `Restored to ${d.dest}` : "Restore failed", x.state === "ok" ? "ok" : "bad") });
      } });
    $$("input[name=rto]").forEach(x => x.onchange = () => { $("#rtoAck").hidden = $("input[name=rto]:checked").value !== "original"; });
  }
});
VIEWS.backup = { enter: loadBk };

// ===================== users and logins =====================
async function loadUsers() {
  const d = await load($("#sessBody"), () => api("/api/users")); if (!d) return;
  const fails = d.logins.filter(l => !l.ok).reduce((a, l) => a + (l.n || 1), 0);
  $("#usersSub").textContent = `${d.sessions.length} signed in · ${d.keys.length} SSH key${d.keys.length === 1 ? "" : "s"} · password login ${d.sshd.passwordauthentication === "no" ? "off" : "ON"} · ${fails} refused in 24 h`;
  $("#sessBody").innerHTML = d.sessions.map(s => `<tr><td class="name">${esc(s.user)}</td><td>${esc(s.from === "local" ? "This Server" : s.from)}</td><td class="muted">${esc(s.tty ? "Terminal " + s.tty : s.class === "manager" ? "systemd user manager" : "SSH, no terminal")}</td><td class="num">${esc(s.since.replace(/^\w+ /, "").replace(/ \w+$/, ""))}</td><td class="n">${esc(s.idle === "0" || !s.idle ? "–" : s.idle)}</td>
    <td class="acts">${s.ours ? `<span class="lock" data-tip="The connection this app uses.">${ico("lock")}This App</span>` : s.class === "manager" ? "" : `<button class="link danger" data-sess="${esc(s.id)}" data-who="${esc(s.label)}">Sign Out…</button>`}</td></tr>`).join("") || emptyRow(6, "Nobody is signed in.");
  $("#keyUser").textContent = "User " + ME();
  $("#keyBody").innerHTML = d.keys.map(k => `<tr><td class="name">${esc(k.comment || "(no name)")}</td><td>${esc(k.type)}</td><td class="mono muted" style="font-size:12px">${esc(k.fp.slice(0, 20))}…</td><td class="num">${k.last_used ? fmt.when(Date.parse(k.last_used) / 1000) : "–"}</td>
    <td class="acts">${k.ours ? `<span class="lock" data-tip="The key Pi Pilot signs in with. Removing it would lock this app out.">${ico("lock")}Used By Pi Pilot</span>` : `<button class="link danger" data-key="${esc(k.fp)}" data-kn="${esc(k.comment)}">Remove…</button>`}</td></tr>`).join("") || emptyRow(5, "No keys.");
  $("#loginBody").innerHTML = d.logins.slice(0, 60).map(l => `<tr><td class="num">${esc(fmt.when(Date.parse(l.t) / 1000))}</td><td>${esc(l.user || "–")}</td><td>${esc(l.from)}</td><td>${esc(l.method || "SSH")}</td><td>${l.ok ? stOk("Signed In") : `<span class="st warn" ${l.why ? `data-tip="${esc(l.why)}"` : ""}>${l.n > 1 ? l.n + " × " : ""}Refused</span>`}</td></tr>`).join("") || emptyRow(5, "No logins in the last day.");
}
$("#sessBody").addEventListener("click", e => { const b = e.target.closest("[data-sess]"); if (!b) return; confirmDo(`Sign Out ${b.dataset.who}?`, "<p>Ends that session. Programs running in it are stopped and unsaved work is lost.</p>", "Sign Out", "btn solid-danger", async () => { await api(`/api/users/sessions/${b.dataset.sess}/terminate`, {}); toast("Signed out", "ok"); loadUsers(); }); });
$("#keyBody").addEventListener("click", e => { const b = e.target.closest("[data-key]"); if (!b) return; confirmDo(`Remove Key ${b.dataset.kn || ""}?`, `<p>Whoever holds this key can no longer sign in to the server as pi.</p><div class="cmd">${esc(b.dataset.key)}</div>`, "Remove Key", "btn solid-danger", async () => { await api("/api/users/keys/remove", { fp: b.dataset.key }); toast("Key removed", "ok"); loadUsers(); }); });
$("#btnAddKey").onclick = () => dlg({ title: "Add An SSH Key", html: `<p>Paste a public key, the one-line contents of a <span class="mono">.pub</span> file. Never paste a private key.</p><textarea class="search wide mono" id="newKey" rows="4" placeholder="ssh-ed25519 AAAA… name@laptop"></textarea>`, ok: "Add Key", run: async () => { await api("/api/users/keys", { key: $("#newKey").value }); toast("Key added", "ok"); loadUsers(); } });
VIEWS.users = { enter: loadUsers };

// the server's clock arrived (or changed): the backup schedule names its zone
document.addEventListener("pp-clock", () => { if (BKV.d && $("#backup").classList.contains("on")) loadBk(); });
