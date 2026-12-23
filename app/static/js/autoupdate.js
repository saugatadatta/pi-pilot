// ===================== automatic image updates =====================
// Settings, history and runs live on the Pi Pilot server (autoupd.py); the work itself runs on the managed server.
const AU_DEF = { mode: "off", every: "daily", at: "03:00", day: "sun", rollback: true, health: true, prune: true, mail: { done: true, fail: true, wait: false } };
const AU = {
  on: true, tab: "settings", sel: "*", smtp: false, filter: "all", open: null, dirty: false, loaded: false,
  def: { ...AU_DEF, mail: { ...AU_DEF.mail } }, cts: {}, last: 0, hist: [], self: null, running: null, saved: null, es: null, live: "",
};
const AU_MODES = [
  ["off", "Leave It Alone", "Never checked, never touched.", "x"],
  ["download", "Download Only", "Keeps the newest image ready. Older downloads nothing uses are deleted.", "download"],
  ["redeploy", "Download And Redeploy", "Recreates it with the new image, then removes the old one. Rolls back if it fails.", "zap"],
];
const AU_EVERY = [["hourly", "Every Hour"], ["6h", "Every 6 Hours"], ["daily", "Daily"], ["weekly", "Weekly"]];
const AU_DAYS = [["mon", "Monday"], ["tue", "Tuesday"], ["wed", "Wednesday"], ["thu", "Thursday"], ["fri", "Friday"], ["sat", "Saturday"], ["sun", "Sunday"]];
const AU_TIMES = Array.from({ length: 48 }, (_, i) => `${String(i >> 1).padStart(2, "0")}:${i % 2 ? "30" : "00"}`);

const AU_RES = {
  updated: ["ok", "Updated", "check"], downloaded: ["info", "Downloaded", "download"], rolledback: ["warn", "Reverted", "restart"],
  failed: ["bad", "Failed", "alert"], current: ["muted", "Up To Date", "check"], waiting: ["info", "Waiting", "download"],
};
// "1.0 → 1.1"; before the new image is downloaded its version isn't known yet
const auVer = x => x.to ? `${esc(x.from)} → ${esc(x.to)}` : `${esc(x.from)} → <span class="muted">newer version, not downloaded yet</span>`;
const auRes = (r, x) => x && x.retry ? ["warn", "Will Retry", "clock"] : AU_RES[r] || AU_RES.current;
// a retry's time on the schedule clock, e.g. "02:05 IST"
const auAt = r => typeof clockFmt === "function" && CLOCK.ok ? `${clockFmt(r.at * 1000, schedClock().tz, schedClock().z, false)} ${schedZone()}` : fmt.when(r.at);
const auRetryTxt = (n, r) => `${r.stage === "update" ? "tries the update once more" : `retry ${r.n} of ${r.of || 3}`} at ${auAt(r)}`;
const auTook = s => (s = Math.round(s || 0)) >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`;
const auRO = () => document.body.classList.contains("ro");

const auSet = n => n === "*" ? AU.def : (AU.cts[n] && !AU.cts[n].follow ? { ...AU.def, mail: { ...AU.def.mail }, ...AU.cts[n] } : AU.def);
const auFollows = n => n !== "*" && !(AU.cts[n] && !AU.cts[n].follow);
// what the registry can do for this image: public registries only, and never a pinned digest or a local build
function auWhy(c) {
  if (!c) return "";
  const st = auState(c), why = CT.upd?.[c.image]?.why || "";
  if (/@sha256:/.test(c.image)) return "This image is pinned to one digest, so there's nothing newer to fetch.";
  if (st === "local") return "Built on this server, not pulled from a registry.";
  if (st === "unknown" && /denied|unauthor|private|sign/i.test(why)) return "This registry needs a sign-in. Pi Pilot updates public images only.";
  return "";
}
// Pi Pilot's own container, when it runs on this server (the server tells us its id)
const auSelf = n => !!AU.self && (CT.list || []).some(c => c.name === n && c.id === AU.self);
// update state of a container's image: current, update, recreate, local or unknown
const auState = c => (c && ((typeof updState === "function" && updState(c)?.[0]) || CT.upd?.[c.image]?.state)) || null;
const auWatchtower = () => (CT.list || []).find(c => /watchtower/i.test(c.image) && c.state === "running");
function auSummary(s) {
  if (s.mode === "off") return "Off";
  const when = s.every === "hourly" ? "every hour" : s.every === "6h" ? "every 6 hours" : s.every === "daily" ? `daily at ${s.at}` : `${(AU_DAYS.find(d => d[0] === s.day) || [])[1]}s at ${s.at}`;
  return `${s.mode === "redeploy" ? "Redeploy" : "Download"} · ${when}`;
}
const auChip = s => `<span class="au-chip ${s.mode}">${s.mode === "off" ? "Off" : s.mode === "download" ? "Download" : "Redeploy"}</span>`;
function auNext(s) {
  if (s.mode === "off" || !AU.on) return "No checks";
  const now = schedWall(), n = new Date(now);
  if (s.every === "hourly") { n.setMinutes(0, 0, 0); n.setHours(n.getHours() + 1); }
  else if (s.every === "6h") { n.setMinutes(0, 0, 0); n.setHours(Math.floor(n.getHours() / 6) * 6 + 6); }
  else {
    const [h, m] = s.at.split(":").map(Number); n.setHours(h, m, 0, 0);
    if (s.every === "daily") { if (n <= now) n.setDate(n.getDate() + 1); }
    else { const want = AU_DAYS.findIndex(d => d[0] === s.day), wd = (n.getDay() + 6) % 7; let add = (want - wd + 7) % 7; if (add === 0 && n <= now) add = 7; n.setDate(n.getDate() + add); }
  }
  const day = n.toDateString() === now.toDateString() ? "Today" : n.toDateString() === new Date(now.getTime() + 864e5).toDateString() ? "Tomorrow" : n.toLocaleDateString(undefined, { weekday: "long" });
  return `${day} ${n.toTimeString().slice(0, 5)} ${schedZone()}`;
}

// ---------- the Containers screen: toolbar button, row button, Updates tab ----------
function auBtn(c) {
  const s = auSet(c.name), on = AU.on && s.mode !== "off";
  return `<button class="iconbtn au-rowbtn ${on ? "on " + s.mode : ""}" data-au-open="${esc(c.name)}" data-tip="${on ? "Auto-Update: " + esc(auSummary(s)) : "Set Up Auto-Update"}">${ico("zap")}</button>`;
}
function auCount() {
  const n = (CT.list || []).filter(c => auSet(c.name).mode !== "off").length;
  const el = $("#auCount"); if (el) { el.textContent = AU.on ? n : "Off"; el.classList.toggle("off", !AU.on || !n); }
  const b = $("#btnAuto"); if (b) b.dataset.tip = AU.on ? `Auto-Update: ${n ? `on for ${n} container${n === 1 ? "" : "s"}` : "on, no containers picked yet"}. Click to set it up.` : "Auto-Update is paused for this server. Click to set it up.";
}
function auLower(c) {
  const s = auSet(c.name), h = AU.hist.filter(x => x.ct === c.name || x.ct === "*").slice(0, 8);
  return `<div class="au-lower"><div class="au-lsum">${auChip(s)}<span><b>${esc(auSummary(s))}</b><small>${auFollows(c.name) ? "Follows the All Containers setting" : "Its own setting"} · ${(AU.retry || {})[c.name] ? `<b class="warn">${esc(auRetryTxt(c.name, AU.retry[c.name]))}</b>` : `next check ${esc(auNext(s))}`}</small></span><button class="btn sm" data-au-open="${esc(c.name)}">${ico("sliders")}Change…</button></div>
    ${h.length ? `<div class="au-mini">${h.map(auMiniRow).join("")}</div>` : `<p class="muted au-none">Nothing yet. Each check, download and redeploy shows up here.</p>`}</div>`;
}
function auMiniRow(x) {
  const [tone, label, icon] = auRes(x.res, x);
  return `<div class="au-mrow"><span class="au-res ${tone}">${ico(icon)}${label}</span><span class="mono">${x.from ? auVer(x) : x.ct === "*" ? "All containers" : ""}</span><span class="muted">${fmt.when(x.t)}</span></div>`;
}

// ---------- the popup ----------
function auOpen(sel = "*", tab = "settings") {
  AU.sel = sel; AU.tab = tab; AU.open = null; AU.scrollTo = sel !== "*";
  $("#auScrim").classList.add("on");
  auRender();
}
function auClose() {
  $("#auScrim").classList.remove("on"); closeMenu();
  if (AU.dirty && AU.saved) { auApply(AU.saved); AU.dirty = false; auCount(); renderCts(); }   // closing without Save drops the changes
}
// ---------- talking to Pi Pilot ----------
function auApply(st) {
  AU.on = st.on; AU.def = { ...AU_DEF, ...st.def, mail: { ...AU_DEF.mail, ...st.def.mail } };
  AU.cts = JSON.parse(JSON.stringify(st.cts || {}));
  AU.saved = JSON.parse(JSON.stringify(st));
}
function auRetries() {
  const r = Object.entries(AU.retry || {});
  if (!r.length) return "";
  if (r.length === 1) return ` · <b class="warn">${esc(r[0][0])} ${esc(auRetryTxt(...r[0]))}</b>`;
  return ` · <b class="warn" data-tip="${esc(r.map(([n, x]) => `${n}: ${auRetryTxt(n, x)}`).join(" · "))}">${r.length} retries waiting</b>`;
}
async function auLoad() {
  let d;
  try { d = await api("/api/autoupdate"); } catch { return; }
  if (!AU.dirty) auApply(d.settings);
  AU.hist = d.hist || []; AU.last = d.last?.t || 0; AU.smtp = d.smtp; AU.self = d.self; AU.retry = d.retry || {}; AU.loaded = true;
  if (d.running && !AU.es) auFollow(d.running);
  auCount(); if (typeof renderCtLower === "function" && CT.tab === "updates") renderCtLower();
  if ($("#auScrim").classList.contains("on")) auRender();
}
async function auSave(quiet) {
  const d = await api("/api/autoupdate", { on: AU.on, def: AU.def, cts: AU.cts });
  auApply(d.settings); AU.dirty = false;
  if (!quiet) toast("Auto-Update settings saved", "ok");
  auCount(); renderCts();
}
function auFollow(id) {
  AU.running = id; AU.live = "";
  AU.es = followJob(id, {
    line: l => { AU.live = l; if ($("#auScrim").classList.contains("on")) auRender(); },
    progress: p => { if (p.total) AU.live = `${p.done} of ${p.total} · ${p.ct || ""}`; },
    done: d => {
      AU.running = null; AU.es = null;
      const r = d.result || {};
      if (d.state !== "ok") toast(d.error || "The check didn't finish", "bad");
      else toast(r.problems?.length ? `Problems with ${r.problems.join(", ")}: see History` : r.updated?.length ? `Updated ${r.updated.join(", ")}`
        : r.downloaded?.length ? `Downloaded new images for ${r.downloaded.join(", ")}` : `Checked ${r.checked}: all up to date`, r.problems?.length ? "warn" : "ok");
      auLoad(); loadCts(); if (typeof loadImgUpd === "function") loadImgUpd(true);
    },
    lost: () => { AU.running = null; AU.es = null; auLoad(); },
  });
  if ($("#auScrim").classList.contains("on")) auRender();
}
function auRender() {
  $("#auMaster").setAttribute("aria-checked", AU.on);
  $("#auMasterLbl").textContent = AU.on ? "On" : "Paused";
  $$("#auTabs button").forEach(b => b.classList.toggle("on", b.dataset.auTab === AU.tab));
  $("#auHistN").textContent = AU.hist.length;
  const wt = auWatchtower();
  $("#auWt").hidden = !wt;
  if (wt) $("#auWtName").textContent = wt.name;
  $("#auPaneSet").hidden = AU.tab !== "settings"; $("#auPaneHist").hidden = AU.tab !== "history";
  $("#auSave").hidden = $("#auCancel").hidden = AU.tab !== "settings";
  const waiting = (CT.list || []).filter(c => ["update", "recreate"].includes(auState(c))).length;
  $("#auStatus").innerHTML = AU.running ? `<span class="au-spin"></span><span><b>Checking…</b> ${esc(AU.live)}</span>`
    : `${ico("clock")}<span>${AU.last ? `Last check ${fmt.when(AU.last)}` : "Not checked yet"}${waiting ? ` · <b>${waiting} update${waiting > 1 ? "s" : ""} waiting</b>` : AU.last ? " · all current" : ""}${auRetries()}</span>`;
  $("#auCheck").disabled = !!AU.running;
  if (AU.tab === "settings") { auList(); auDetail(); } else auHistory();
  if (AU.shownSel !== AU.sel + AU.tab) {
    AU.shownSel = AU.sel + AU.tab; $(".au-detail").scrollTop = 0; $("#auHist").scrollTop = 0;
  }
  // once per opening: bring the chosen container into view in the list (it may be far down when opened from its
  // Change button); waits until the list has its rows
  const L = $("#auList"), r = AU.scrollTo && L?.querySelector(".au-row.on");
  if (r && L.clientHeight) {
    AU.scrollTo = false;
    const lr = L.getBoundingClientRect(), rr = r.getBoundingClientRect();
    if (rr.top < lr.top || rr.bottom > lr.bottom) L.scrollTop += rr.top - lr.top - (lr.height - rr.height) / 2;
  }
}
function auList() {
  const cts = CT.list || [];
  const used = cts.filter(c => auFollows(c.name)).length;
  const rows = [`<button class="au-row all ${AU.sel === "*" ? "on" : ""}" data-au-sel="*"><span class="au-ri">${ico("box")}</span><span class="au-rn"><b>All Containers</b><small>Used by ${used} of ${cts.length}</small></span>${auChip(AU.def)}</button>`,
    `<div class="au-lh">Containers</div>`]
    .concat(cts.map(c => {
      const s = auSet(c.name), why = auWhy(c), st = auState(c);
      return `<button class="au-row ${AU.sel === c.name ? "on" : ""}" data-au-sel="${esc(c.name)}"><i class="sdot ${c.state === "running" ? "ok" : ""}"></i><span class="au-rn"><b>${esc(c.name)}${st === "update" || st === "recreate" ? `<em class="au-new" data-tip="A newer image is available">New</em>` : ""}</b><small>${why ? "Can't update" : auFollows(c.name) ? "Uses All Containers" : "Own setting"}</small></span>${why ? `<span class="au-chip na">–</span>` : auChip(s)}</button>`;
    }));
  $("#auList").innerHTML = rows.join("");
  // phones: the list becomes a drop-down above the settings
  pick($("#auPick"), [{ v: "*", label: "All Containers" }, ...cts.map(c => ({ v: c.name, label: c.name, sub: auSummary(auSet(c.name)) }))], AU.sel, v => { AU.sel = v; auRender(); });
}
function auDetail() {
  const n = AU.sel, all = n === "*", c = all ? null : ctByName(n);
  const s = auSet(n), follow = auFollows(n), why = auWhy(c), self = auSelf(n), lock = !all && (follow || !!why);
  const st = auState(c);
  const reg = c ? (/^ghcr\.io\//.test(c.image) ? "GitHub · Public" : /^[^/]+\.[^/]+\//.test(c.image) ? c.image.split("/")[0] + " · Public" : "Docker Hub · Public") : "";
  const facts = all ? `<div class="au-hero"><span class="au-hi">${ico("box")}</span><span><b>All Containers</b><small>Containers set to follow this use it. A container's own setting always wins.</small></span></div>`
    : `<div class="au-facts">
        <div><span>Image</span><b class="mono">${esc(c.image)}</b></div>
        <div><span>Registry</span><b>${esc(reg)}</b></div>
        <div><span>Redeploys With</span><b>${c.compose ? `Compose · ${esc(c.compose)} / ${esc(c.service || c.name)}` : "The same settings, recreated"}</b></div>
        <div><span>Right Now</span><b>${st === "update" ? `<span class="warn">A newer image is available</span>` : st === "current" ? `<span class="ok">Up to date</span>` : st === "recreate" ? `<span class="warn">Downloaded, not redeployed</span>` : "Not checked yet"}</b></div>
      </div>`;
  const notes = [
    why && `<div class="au-note na">${ico("lock")}<span>${esc(why)}</span></div>`,
    self && `<div class="au-note warn">${ico("alert")}<span><b>This is Pi Pilot itself.</b> Download Only is the safe choice. Redeploying restarts the app you're using, and if the new one doesn't start, there's nothing left to roll it back: you'd fix it from the server's console.</span></div>`,
    c && /watchtower/i.test(c.image) && `<div class="au-note info">${ico("alert")}<span><b>This is Watchtower.</b> Pi Pilot does what it does, with history, roll-back and email. Leave this Off, then stop or remove Watchtower.</span></div>`,
  ].filter(Boolean).join("");
  const tile = ([v, t, d, i]) => {
    const dis = lock || (self && v === "redeploy" && false);
    return `<button type="button" class="au-mode ${v} ${s.mode === v ? "on" : ""}" data-au-mode="${v}" ${dis ? "disabled" : ""}><span class="au-mi">${ico(i)}</span><b>${self && v === "redeploy" ? "Download And Redeploy Itself" : t}</b><small>${self && v === "redeploy" ? "Restarts Pi Pilot. No roll-back." : d}</small>${s.mode === v ? `<span class="au-tick">${ico("check")}</span>` : ""}</button>`;
  };
  const sw = (k, on, dis) => `<button type="button" class="switch" role="switch" aria-checked="${!!on}" data-au-sw="${k}" ${dis ? "disabled" : ""}></button>`;
  const row = (k, t, d, on, dis, lockTxt) => `<div class="au-opt ${dis ? "dis" : ""}"><span><b>${t}</b><small>${d}</small></span>${lockTxt ? `<span class="locked">${ico("lock")}${lockTxt}</span>` : sw(k, on, dis)}</div>`;
  const off = s.mode === "off", red = s.mode === "redeploy";
  $("#auDetail").innerHTML = `
    ${facts}${notes}
    ${all || why ? "" : `<div class="au-follow"><span><b>Use The All Containers Setting</b><small>${follow ? `Now: ${esc(auSummary(AU.def))}` : "Off: this container has its own setting"}</small></span>${sw("follow", follow)}</div>`}
    <div class="au-sec ${lock ? "locked-sec" : ""}">
      <h4>When A Newer Image Is Found</h4>
      <div class="au-modes">${AU_MODES.map(tile).join("")}</div>
    </div>
    <div class="au-sec ${lock || off ? "locked-sec" : ""}">
      <h4>Check The Registry</h4>
      <div class="au-when"><div class="tabs" id="auEvery">${AU_EVERY.map(([v, l]) => `<button type="button" data-au-every="${v}" class="${s.every === v ? "on" : ""}" ${lock || off ? "disabled" : ""}>${l}</button>`).join("")}</div>
        <span class="au-at" ${["daily", "weekly"].includes(s.every) ? "" : "hidden"}>${s.every === "weekly" ? `<button type="button" id="auDay"></button>` : ""}<span class="muted">at</span><button type="button" id="auAt"></button>${zoneTag()}</span></div>
      <p class="au-next">${ico("clock")}Next check: <b>${esc(auNext(s))}</b></p>
    </div>
    <div class="au-sec ${lock || off ? "locked-sec" : ""}">
      <h4>Safety</h4>
      ${red ? row("rollback", "Roll Back If It Fails", "If the new container isn't running within 60 seconds, the old one is put back.", s.rollback, lock || self, self ? "Not Possible For Itself" : "") : ""}
      ${red ? row("health", "Wait For The Health Check", "When the image has a health check, it must pass before the update counts.", s.health, lock) : ""}
      ${red ? row("prune", "Remove The Old Image", "Only after the new container is up. Frees the space right away.", s.prune, lock) : ""}
      ${row("keep", "Keep Only The Newest Download", "When a newer image arrives, earlier downloads nothing uses are deleted. Seven updates in seven days leave one image, not seven.", true, true, "Always")}
    </div>
    <div class="au-sec ${lock || off ? "locked-sec" : ""}">
      <h4>Email</h4>
      ${AU.smtp ? "" : `<div class="au-note mail">${ico("mail")}<span>Email isn't set up yet. These take effect once it is.</span><button type="button" class="btn sm" id="auMailSetup">Set Up Email…</button></div>`}
      ${row("done", red ? "When It's Updated" : "When A New Image Is Downloaded", red ? "Which containers changed, from which version to which." : "So you know a redeploy is ready.", s.mail.done, lock || off)}
      ${row("fail", "When Something Fails", "Download errors, a container that wouldn't start, a roll-back.", s.mail.fail, lock || off)}
      ${red ? "" : row("wait", "Daily Reminder While One Waits", "Once a day until it's redeployed.", s.mail.wait, lock || off)}
    </div>`;
  if (["daily", "weekly"].includes(s.every)) {
    pick($("#auAt"), AU_TIMES.map(t => ({ v: t, label: t })), s.at, v => auEdit({ at: v }));
    if ($("#auDay")) pick($("#auDay"), AU_DAYS.map(([v, l]) => ({ v, label: l })), s.day, v => auEdit({ day: v }));
    if (lock || off) $$("#auAt, #auDay").forEach(b => { b.disabled = true; });
  }
}
// change the selected container's (or the default) setting; a following container gets its own copy first
function auEdit(ch) {
  if (auRO()) return;
  const n = AU.sel;
  if (n === "*") Object.assign(AU.def, ch);
  else { const cur = auSet(n); AU.cts[n] = { ...cur, mail: { ...cur.mail }, ...(AU.cts[n] || {}), follow: false, ...ch }; }
  AU.dirty = true; auRender();
}
function auHistory() {
  const f = AU.filter;
  const list = AU.hist.filter(x => f === "all" || (f === "updated" && x.res === "updated") || (f === "downloaded" && x.res === "downloaded") || (f === "problems" && ["failed", "rolledback"].includes(x.res)));
  const n = k => AU.hist.filter(x => k === "all" || (k === "problems" ? ["failed", "rolledback"].includes(x.res) : x.res === k)).length;
  $("#auHistTabs").innerHTML = [["all", "All"], ["updated", "Updated"], ["downloaded", "Downloaded"], ["problems", "Problems"]]
    .map(([k, l]) => `<button type="button" data-au-f="${k}" class="${f === k ? "on" : ""}">${l} <span class="c">${n(k)}</span></button>`).join("");
  $("#auHist").innerHTML = list.length ? list.map((x, i) => {
    const [tone, label, icon] = auRes(x.res, x), key = x.t + x.ct, open = AU.open === key;
    return `<div class="au-h ${open ? "open" : ""}"><button type="button" class="au-hrow" data-au-h="${esc(key)}">
        <span class="au-res ${tone}">${ico(icon)}${label}</span>
        <span class="au-hn"><b>${x.ct === "*" ? "All Containers" : esc(x.ct)}</b><small>${x.from ? `<span class="mono">${auVer(x)}</span>` : "No change"}</small></span>
        <span class="au-ht"><b>${fmt.when(x.t)}</b><small>${x.why === "manual" ? "Check Now" : x.why === "retry" ? "Retry" : "Scheduled"} · took ${auTook(x.took)}</small></span>${ico("chev")}</button>
      ${open ? `<div class="au-steps">${x.steps.map(st => `<div class="${st.k}"><span class="t">+${st.s}s</span><span>${esc(st.m)}</span></div>`).join("")}</div>` : ""}</div>`;
  }).join("") : `<p class="muted au-none">Nothing here yet.</p>`;
}

// ---------- events ----------
document.body.insertAdjacentHTML("beforeend", `
<div class="scrim" id="auScrim"><div class="au" role="dialog" aria-modal="true" aria-labelledby="auTitle">
  <header class="au-head">
    <span class="au-icon">${ico("zap")}</span>
    <div class="au-ht1"><h3 id="auTitle">Automatic Updates</h3><p>Checks each image's registry and keeps containers current. Public registries only.</p></div>
    <div class="tabs au-tabs" id="auTabs"><button type="button" data-au-tab="settings">Settings</button><button type="button" data-au-tab="history">History <span class="c" id="auHistN"></span></button></div>
    <span class="au-master"><span id="auMasterLbl">On</span><button type="button" class="switch" role="switch" id="auMaster" aria-label="Automatic updates on this server"></button></span>
    <button type="button" class="xbtn" id="auClose" aria-label="Close">${ico("x")}</button>
  </header>
  <div class="au-banner" id="auWt" hidden>${ico("alert")}<span><b>Watchtower (<span id="auWtName"></span>) is also updating containers here.</b><em class="au-wtmore"> Two updaters race each other. Pi Pilot does what Watchtower does, plus history, roll-back and email: stop Watchtower once you've set this up.</em></span><button type="button" class="btn sm" id="auWtStop">Stop Watchtower…</button></div>
  <div class="au-body" id="auPaneSet">
    <aside class="au-list" id="auList"></aside>
    <section class="au-detail"><button type="button" class="au-pick" id="auPick"></button><div id="auDetail"></div></section>
  </div>
  <div class="au-body au-histpane" id="auPaneHist" hidden>
    <div class="au-histbar"><div class="tabs" id="auHistTabs"></div><span class="muted">Kept for 90 days</span></div>
    <div class="au-hist" id="auHist"></div>
  </div>
  <footer class="au-foot"><span class="au-status" id="auStatus"></span><span class="btns"><button type="button" class="btn" id="auCheck">${ico("restart")}Check Now</button><button type="button" class="btn" id="auCancel">Cancel</button><button type="button" class="btn primary" id="auSave">Save</button></span></footer>
</div></div>`);

$("#auScrim").addEventListener("click", e => {
  if (e.target.id === "auScrim") return auClose();
  const sel = e.target.closest("[data-au-sel]"); if (sel) { AU.sel = sel.dataset.auSel; return auRender(); }
  const tab = e.target.closest("[data-au-tab]"); if (tab) { AU.tab = tab.dataset.auTab; return auRender(); }
  const m = e.target.closest("[data-au-mode]"); if (m && !m.disabled) {
    const v = m.dataset.auMode;
    if (auSelf(AU.sel) && v === "redeploy") return dlg({ title: "Let Pi Pilot Redeploy Itself?", ok: "Turn It On", cls: "btn danger",
      html: `<p>When a newer Pi Pilot image arrives, Pi Pilot recreates its own container. The page reconnects after about 20 seconds.</p><ul><li>If the new one doesn't start, nothing is left to roll it back. You'd fix it from the server's console.</li><li>Your settings, users and servers are kept: they're in the data volume, not the image.</li></ul><label class="ack"><input type="checkbox" class="ck" data-ack> I understand Pi Pilot can't roll itself back</label>`,
      run: async () => auEdit({ mode: "redeploy", rollback: false }) });
    return auEdit({ mode: v });
  }
  const ev = e.target.closest("[data-au-every]"); if (ev && !ev.disabled) return auEdit({ every: ev.dataset.auEvery });
  const sw = e.target.closest("[data-au-sw]"); if (sw && !sw.disabled) {
    const k = sw.dataset.auSw, on = sw.getAttribute("aria-checked") !== "true";
    if (auRO()) return;
    if (k === "follow") { if (on) { AU.cts[AU.sel] = { ...(AU.cts[AU.sel] || {}), follow: true }; } else { const cur = auSet("*"); AU.cts[AU.sel] = { ...cur, mail: { ...cur.mail }, follow: false }; } AU.dirty = true; return auRender(); }
    if (["done", "fail", "wait"].includes(k)) { const cur = auSet(AU.sel); return auEdit({ mail: { ...cur.mail, [k]: on } }); }
    return auEdit({ [k]: on });
  }
  const f = e.target.closest("[data-au-f]"); if (f) { AU.filter = f.dataset.auF; return auHistory(); }
  const h = e.target.closest("[data-au-h]"); if (h) { AU.open = AU.open === h.dataset.auH ? null : h.dataset.auH; return auHistory(); }
  if (e.target.closest("#auMailSetup")) { try { parent.openTab("settings"); parent.goSec("s-notify"); } catch { /* opened on its own */ } return auClose(); }
  if (e.target.closest("#auWtStop")) { const wt = auWatchtower(); if (wt) { auClose(); ctAction("stop", wt.name); } return; }
});
$("#auMaster").onclick = () => { if (auRO()) return; AU.on = !AU.on; AU.dirty = true; auRender(); auCount(); };
$("#auClose").onclick = $("#auCancel").onclick = auClose;
$("#auSave").onclick = async () => {
  const b = $("#auSave"); b.disabled = true;
  try { await auSave(); auClose(); } catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; }
};
$("#auCheck").onclick = async () => {
  try {
    if (AU.dirty) await auSave(true);
    const job = await api("/api/autoupdate/run", AU.sel === "*" ? {} : { names: [AU.sel] });
    auFollow(job.id);
  } catch (e) { toast(e.message, "bad"); }
};
document.addEventListener("keydown", e => { if (e.key === "Escape" && $("#auScrim").classList.contains("on")) auClose(); });
$("#btnAuto").onclick = () => auOpen("*");
$("#ctBody").addEventListener("click", e => { const b = e.target.closest("[data-au-open]"); if (b) { e.stopPropagation(); auOpen(b.dataset.auOpen); } }, true);
$("#ctFacts").parentElement.addEventListener("click", e => { const b = e.target.closest("[data-au-open]"); if (b) auOpen(b.dataset.auOpen); });
auCount();

// the server's clock arrived (or changed): times in the open window name their zone
document.addEventListener("pp-clock", () => { if ($("#auScrim").classList.contains("on")) auRender(); });
