// ===================== deploy from a template =====================
// The community's Portainer app lists, chosen per server (ARM lists for a Pi, x86 lists elsewhere). Picking an app
// builds an ordinary compose file and opens it in the Compose window, where Check runs before anything starts.
const TPL = { data: null, q: "", cat: "", type: "", cur: null, busy: false, picks: {}, page: 0, fk: "", srcOpen: false };
const TPL_PER = 300;
const TPL_TYPE = { container: "Container", stack: "Stack" };

function tplSlug(s) { return String(s || "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|-+$/g, "").slice(0, 63) || "app"; }
// A short default deployment name (it becomes the tag, the container name and the data folder): filler words
// and version marks go, then whole words are kept up to about 20 characters ("nginx-proxy-manager-sqllite-goaccess"
// becomes "nginx-proxy-manager"). It can still be changed before deploying.
const TPL_FILLER = new Set(["with", "and", "the", "for", "of", "a", "an", "by", "on", "in", "server", "docker", "container", "official", "latest", "deprecated"]);
function tplShortName(s) {
  const all = tplSlug(s).split(/[-_]+/).filter(Boolean);
  const words = all.filter(w => !TPL_FILLER.has(w) && !/^v?\d+(\.\d+)*$/.test(w));
  const use = words.length ? words : all;
  let out = use[0] || "app";
  for (const w of use.slice(1)) { if ((out + "-" + w).length > 20) break; out += "-" + w; }
  return out.slice(0, 32).replace(/-+$/, "") || "app";
}
const tplLogo = t => t.logo ? `<img src="/api/app/templates/icon/${esc(t.logo)}" alt="" loading="lazy" decoding="async">`
  : `<b>${esc((t.title.match(/[A-Za-z0-9]/) || ["?"])[0].toUpperCase())}</b>`;
// a logo that doesn't load becomes the app's first letter
document.addEventListener("error", e => {
  const i = e.target; if (i.tagName !== "IMG" || !i.closest(".tpl-logo")) return;
  const t = i.closest("[data-tpl]") || $("#tplDetail"); const title = t?.dataset.title || "?";
  i.replaceWith(Object.assign(document.createElement("b"), { textContent: (title.match(/[A-Za-z0-9]/) || ["?"])[0].toUpperCase() }));
}, true);

// Logos that come on a plain white box: clear the box so the logo sits on the card.
// Only light pixels joined to the edge go; a light part inside the logo stays.
const TPL_CLEAN = new Map();
function tplClean(img) {
  const key = img.src, done = TPL_CLEAN.get(key);
  if (done !== undefined) {
    if (done === "tile") img.closest(".tpl-logo").classList.add("tile");
    else if (done) { img.dataset.clean = "1"; img.src = done; }
    return;
  }
  const nw = img.naturalWidth, nh = img.naturalHeight;
  if (!nw || !nh) return;
  const k = 128 / Math.max(nw, nh), w = Math.max(1, Math.round(nw * k)), h = Math.max(1, Math.round(nh * k));
  const cv = document.createElement("canvas"); cv.width = w; cv.height = h;
  const cx = cv.getContext("2d", { willReadFrequently: true });
  let px;
  try { cx.drawImage(img, 0, 0, w, h); px = cx.getImageData(0, 0, w, h); } catch { TPL_CLEAN.set(key, ""); return; }
  const d = px.data, light = i => d[i + 3] > 200 && Math.min(d[i], d[i + 1], d[i + 2]) > 185 && Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]) < 30;
  const edge = [];
  for (let x = 0; x < w; x++) edge.push(x, (h - 1) * w + x);
  for (let y = 1; y < h - 1; y++) edge.push(y * w, y * w + w - 1);
  if (edge.filter(p => light(p * 4)).length < edge.length * 0.85) { TPL_CLEAN.set(key, ""); return; }
  const seen = new Uint8Array(w * h), q = edge.filter(p => light(p * 4));
  q.forEach(p => { seen[p] = 1; });
  while (q.length) {
    const p = q.pop(), i = p * 4, lo = Math.min(d[i], d[i + 1], d[i + 2]);
    d[i + 3] = lo >= 200 ? 0 : Math.round(d[i + 3] * (200 - lo) / 15);   // soft edge, no white fringe
    const x = p % w, y = (p / w) | 0;
    for (const n of [x > 0 ? p - 1 : -1, x < w - 1 ? p + 1 : -1, y > 0 ? p - w : -1, y < h - 1 ? p + w : -1])
      if (n >= 0 && !seen[n]) { seen[n] = 1; if (light(n * 4)) q.push(n); }
  }
  // dark text or lines left behind would vanish on a dark card: keep those on a white tile instead
  let solid = 0, dark = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 128) { solid++; if (Math.max(d[i], d[i + 1], d[i + 2]) < 80) dark++; }
  if (!solid || dark > solid * 0.2) { TPL_CLEAN.set(key, "tile"); img.closest(".tpl-logo").classList.add("tile"); return; }
  cx.putImageData(px, 0, 0);
  const url = cv.toDataURL("image/png");
  TPL_CLEAN.set(key, url); img.dataset.clean = "1"; img.src = url;
}
document.addEventListener("load", e => {
  const i = e.target;
  if (i.tagName === "IMG" && !i.dataset.clean && i.closest(".tpl-logo")) tplClean(i);
}, true);

async function openTemplates(force) {
  if (document.body.classList.contains("ro")) return;
  $("#tplScrim").classList.add("on");
  tplShowList();
  if (TPL.data && !force) { tplRender(); setTimeout(() => $("#tplQ").focus(), 60); return; }
  $("#tplGrid").innerHTML = `<div class="tpl-wait"><i class="cp-spin"></i><span>${force ? "Downloading the lists again…" : "Opening the app lists…"}</span></div>`;
  $("#tplSrcs").innerHTML = ""; $("#tplCount").textContent = "";
  try { TPL.data = await api(force ? "/api/templates/refresh" : "/api/templates", force ? {} : undefined); }
  catch (e) { $("#tplGrid").innerHTML = `<div class="tpl-wait bad">${ico("alert")}<span>Couldn't open the lists. ${esc(e.message)}</span></div>`; return; }
  tplCats(); tplRender();
  setTimeout(() => $("#tplQ").focus(), 60);
}
function tplCats() {
  const n = new Map();
  TPL.data.templates.forEach(t => t.cats.forEach(c => { const k = fmt.title(c.toLowerCase()); n.set(k, (n.get(k) || 0) + 1); }));
  const items = [{ v: "", label: "All Categories" }, ...[...n].sort((a, b) => a[0].localeCompare(b[0])).map(([k, c]) => ({ v: k, label: k, sub: String(c) }))];
  if (!items.some(i => i.v === TPL.cat)) TPL.cat = "";
  pick($("#tplCat"), items, TPL.cat, v => { TPL.cat = v; tplRender(); }, { search: true });
}
function tplSources() {
  const d = TPL.data, fam = d.arch.startsWith("arm") ? "ARM" : "x86";
  const on = d.sources.filter(s => s.on && s.applies), off = d.sources.filter(s => s.on && !s.applies);
  const when = ts => ts ? fmt.date(ts) : "unknown";
  $("#tplSub").textContent = `Community app lists for ${fam} servers like ${HOSTNAME()}. Each app opens in the Compose window to check before deploying.`;
  const bad = on.filter(s => s.error).length;
  $("#tplSrcs").innerHTML = `<button class="tpl-srctog ${bad ? "bad" : ""}" data-srctog aria-expanded="${TPL.srcOpen}">${ico(bad ? "alert" : "list")}<span>${on.length} App List${on.length === 1 ? "" : "s"}${bad ? ` · ${bad} can't be read` : ""}</span>${ico("chev")}</button>`
    + `<span class="tpl-srcbody" ${TPL.srcOpen ? "" : "hidden"}>` + on.map(s => `<span class="tpl-src ${s.error ? "bad" : ""}" data-tip="${esc(s.error ? s.error
      : `List last changed ${when(s.updated)}. Pi Pilot downloaded it ${s.fetched ? fmt.ago(s.fetched) : "—"}${s.id === "custom" ? " (pasted in App Settings)" : ""}.`)}">
      ${ico(s.error ? "alert" : "list")}<b>${esc(s.name)}</b><span>${s.count} app${s.count === 1 ? "" : "s"} · updated ${when(s.updated)}</span></span>`).join("")
    + (off.length ? `<span class="tpl-src off" data-tip="Change which lists show on which servers in App Settings → Containers">${ico("chip")}<span>${esc(off.map(s => s.name).join(", "))} ${off.length === 1 ? "is" : "are"} for ${fam === "ARM" ? "x86" : "ARM"} servers</span></span>` : "")
    + (on.length ? "" : `<span class="tpl-src bad">${ico("alert")}<span>No list is turned on for ${fam} servers. Choose them in App Settings → Containers.</span></span>`) + "</span>";
}
function tplMatches() {
  const q = TPL.q.toLowerCase();
  return TPL.data.templates.filter(t => (!TPL.type || t.type === TPL.type)
    && (!TPL.cat || t.cats.some(c => fmt.title(c.toLowerCase()) === TPL.cat))
    && (!q || t.title.toLowerCase().includes(q) || t.desc.toLowerCase().includes(q) || t.image.toLowerCase().includes(q)));
}
function tplRender() {
  tplSources();
  const names = Object.fromEntries(TPL.data.sources.map(s => [s.id, s.name]));
  const list = tplMatches().sort((a, b) => a.title.localeCompare(b.title, undefined, { sensitivity: "base" }));
  // a new search or filter starts again at page 1
  const fk = [TPL.q, TPL.cat, TPL.type].join("|");
  if (fk !== TPL.fk) { TPL.fk = fk; TPL.page = 0; }
  const pages = Math.max(1, Math.ceil(list.length / TPL_PER));
  TPL.page = Math.min(TPL.page, pages - 1);
  const from = TPL.page * TPL_PER, to = Math.min(from + TPL_PER, list.length);
  $("#tplCount").textContent = pages > 1 ? `${from + 1}–${to} of ${list.length} apps` : `${list.length} of ${TPL.data.templates.length} apps`;
  const pager = pages > 1 ? `<div class="tpl-pager"><button class="btn" data-pg="-1" ${TPL.page ? "" : "disabled"}><span class="pg-prev">${ico("chev")}</span>Previous</button>`
    + `<span>Page ${TPL.page + 1} of ${pages}</span><button class="btn" data-pg="1" ${TPL.page < pages - 1 ? "" : "disabled"}>Next<span class="pg-next">${ico("chev")}</span></button></div>` : "";
  $("#tplGrid").innerHTML = list.slice(from, to).map(t => `<button class="tpl-card" data-tpl="${esc(t.id)}" data-title="${esc(t.title)}">
      <span class="tpl-logo">${tplLogo(t)}</span>
      <span class="tpl-main"><b>${esc(t.title)}</b><span class="tpl-tags"><span class="tpl-type ${t.type}">${TPL_TYPE[t.type]}</span><span>${esc(names[t.src] || t.src)}</span></span>
      <span class="tpl-desc">${esc(t.desc || t.image || "No description")}</span></span></button>`).join("")
    + pager
    || `<div class="tpl-wait">${ico("box")}<span>No app matches${TPL.q ? ` "${esc(TPL.q)}"` : ""}.</span></div>`;
}
function tplShowList() {
  TPL.cur = null;
  $("#tplList").hidden = false; $("#tplDetail").hidden = true;
  $("#tplBack").hidden = $("#tplUse").hidden = true; $("#tplCount").hidden = false; $("#tplCancel").textContent = "Cancel";
}
// Time zone settings get a searchable list of zones, each with its offset from UTC right now.
// The names come from the server's own zone list (current names such as Asia/Kolkata);
// the browser's list, which keeps some old names, is only a stand-in until that arrives.
const TZ_ENV = /^(TZ|TIMEZONE|TIME_ZONE|GENERIC_TIMEZONE)$/i;
const tzZones = [];
let tzFrom = "";
function tzFill(names, from) {
  const now = new Date(), off = v => { try { const o = new Intl.DateTimeFormat("en-GB", { timeZone: v, timeZoneName: "shortOffset" }).formatToParts(now).find(p => p.type === "timeZoneName").value.replace("GMT", "UTC"); return o === "UTC" ? "UTC+0" : o; } catch { return ""; } };
  tzZones.splice(0, tzZones.length, ...["UTC", ...names.filter(v => v !== "UTC" && v !== "Etc/UTC")].map(v => ({ v, label: v, sub: off(v) })));
  tzFrom = from;
}
function tzItems(cur) {
  if (!tzFrom) {
    let z = []; try { z = Intl.supportedValuesOf("timeZone"); } catch { /* old browser */ }
    tzFill(z, "browser");
    api("/api/system/timezones").then(d => { if (d.zones?.length) tzFill(d.zones, "server"); }).catch(() => {});
  }
  if (cur && !tzZones.some(i => i.v === cur)) tzZones.unshift({ v: cur, label: cur });
  return tzZones;
}
const tzField = e => TZ_ENV.test(e.name) && !e.preset && !e.select.length;
function tplEnvField(e, i) {
  const id = `tplE${i}`, hint = e.desc ? `<small>${esc(e.desc)}</small>` : "";
  if (e.select.length || tzField(e)) return `<label class="field tpl-f"><span>${esc(e.label)}</span><button class="btn" type="button" id="${id}" data-env="${esc(e.name)}"></button>${hint}</label>`;
  const secret = /PASS|TOKEN|SECRET|KEY|PWD/i.test(e.name);
  return `<label class="field tpl-f"><span>${esc(e.label)}${e.preset ? ` <em class="muted">Set by the template</em>` : ""}</span>
    <input class="search plainin" id="${id}" data-env="${esc(e.name)}" value="${esc(e.default)}" ${e.preset ? "readonly" : ""} ${secret ? 'type="password"' : ""} spellcheck="false" autocomplete="off" placeholder="${esc(e.name)}">${hint}</label>`;
}
function tplOpen(id) {
  const t = TPL.data.templates.find(x => x.id === id); if (!t) return;
  TPL.cur = t;
  const src = TPL.data.sources.find(s => s.id === t.src), root = TPL.data.data_root;
  const d = $("#tplDetail"); d.dataset.title = t.title;
  d.innerHTML = `<div class="tpl-dhead"><span class="tpl-logo big">${tplLogo(t)}</span>
      <div><h4>${esc(t.title)}</h4><span class="tpl-tags"><span class="tpl-type ${t.type}">${TPL_TYPE[t.type]}</span><span>${esc(src ? src.name : t.src)}</span>${t.cats.map(c => `<span>${esc(fmt.title(c.toLowerCase()))}</span>`).join("")}</span></div></div>
    ${t.desc ? `<p class="tpl-dtext">${esc(t.desc)}</p>` : ""}
    <dl class="tpl-facts">${t.image ? `<div><dt>Image</dt><dd class="mono">${esc(t.image)}</dd></div>` : ""}${t.repo ? `<div><dt>Compose File</dt><dd class="mono">${esc(t.repo)}</dd></div>` : ""}${t.ports.length ? `<div><dt>Ports</dt><dd class="mono">${esc(t.ports.join(", "))}</dd></div>` : ""}</dl>
    ${t.note ? `<div class="cp-note">${ico("file")}<span>${esc(t.note)}</span></div>` : ""}
    <label class="field tpl-f"><span>Deployment Name <em>Required</em></span><input class="search plainin" id="tplName" value="${esc(tplShortName(t.name || t.title))}" spellcheck="false" autocomplete="off"><small id="tplNameHint"></small></label>
    ${t.env.length ? `<h5 class="tpl-h">Settings <span>${t.env.length}</span></h5><div class="tpl-env">${t.env.map(tplEnvField).join("")}</div>` : ""}
    <div class="cp-note">${ico(t.type === "stack" ? "upload" : "drive")}<span>${t.type === "stack"
      ? "Pi Pilot fetches this stack's compose file from GitHub; its settings go in the Environment tab. Read it in the Compose window before deploying."
      : `App data goes in <b class="mono" id="tplRoot">${esc(root)}/…</b>, one folder per path the app keeps. The server's own files the template asks for, like the Docker socket, stay as they are.`}</span></div>
    ${t.moves_dirs || t.portainer_dirs || t.type === "stack" ? `<div class="cp-note warn">${ico("alert")}<span>${t.type === "stack"
      ? "If the stack keeps data in other folders, Pi Pilot moves them into the app's own folder and tells you. "
      : "This template keeps data in other folders (such as Portainer's /portainer/…), so Pi Pilot moves them into the app's own folder. "}You can change any folder yourself in the Compose window before deploying.</span></div>` : ""}`;
  TPL.picks = {};
  t.env.forEach((e, i) => { if (e.select.length) TPL.picks[e.name] = pick($(`#tplE${i}`), e.select.map(o => ({ v: o.value, label: o.text })), (e.select.find(o => o.default) || e.select[0]).value, () => {});
    else if (tzField(e)) TPL.picks[e.name] = pick($(`#tplE${i}`), tzItems(e.default), e.default || "UTC", () => {}, { search: true, max: 1000 }); });
  const nameChk = () => {
    const n = $("#tplName").value.trim().toLowerCase(), ok = NAME_RX.test(n);
    $("#tplName").classList.toggle("bad", !!n && !ok);
    $("#tplNameHint").textContent = ok ? `Tags everything it creates${t.type === "container" ? ` · data in ${root}/${n}/` : ""}` : "Lowercase letters, numbers, - and _, starting with a letter or number.";
    $("#tplNameHint").classList.toggle("bad", !ok);
    const r = $("#tplRoot"); if (r) r.textContent = `${root}/${ok ? n : "…"}/`;
    $("#tplUse").disabled = !ok;
  };
  $("#tplName").oninput = nameChk; nameChk();
  $("#tplList").hidden = true; d.hidden = false; d.scrollTop = 0;
  $("#tplBack").hidden = $("#tplUse").hidden = false; $("#tplCount").hidden = true; $("#tplCancel").textContent = "Close";
  setTimeout(() => $("#tplName").focus(), 40);
}
async function tplUse() {
  const t = TPL.cur; if (!t || TPL.busy) return;
  const name = $("#tplName").value.trim().toLowerCase(), env = {};
  $$("#tplDetail [data-env]").forEach(x => { env[x.dataset.env] = x.tagName === "BUTTON" ? TPL.picks[x.dataset.env].value : x.value; });
  TPL.busy = true; const b = $("#tplUse"); b.disabled = true; b.textContent = t.type === "stack" ? "Fetching…" : "Building…";
  try {
    const r = await api("/api/templates/build", { id: t.id, name, env });
    $("#tplScrim").classList.remove("on");
    const src = TPL.data.sources.find(s => s.id === t.src), mv = r.moves || [];
    openComposeWith({ name, yaml: r.yaml, env: r.env || [],
    });
    $("#cpNotice").hidden = false; $("#cpNoticeBtn").onclick = () => tplMovesShow(t, src, r);
  } catch (e) { toast(e.message, "bad"); }
  finally { TPL.busy = false; b.textContent = "Use Template"; b.disabled = false; }
}
// The template's notice, in a popup so the Compose window keeps its room for the file: where it came from,
// what to do next, and every folder Pi Pilot moved into the app's own folder.
function tplMovesShow(t, src, r) {
  const mv = r.moves || [], nEnv = (r.env || []).length, more = r.moved - mv.length;
  const fact = (k, v) => v ? `<div><dt>${k}</dt><dd>${v}</dd></div>` : "";
  const step = (n, html) => `<li><span class="tn-n">${n}</span><span>${html}</span></li>`;
  let n = 0;
  dlg({ title: "Template Notice", ok: "", cancel: "Close", wide: true,
    html: `<div class="tn">
      <div class="tn-head"><span class="tn-logo">${tplLogo(t)}</span><div><b>${esc(t.title)}</b><span class="muted">${esc(t.type === "stack" ? "Stack" : "Container")} template from ${esc(src ? src.name : t.src)}</span></div></div>
      <dl class="tn-facts">${fact("Deployment", `<span class="mono">${esc($("#cpName").value || "")}</span>`)}${fact("App Folder", `<span class="mono">${esc(r.base)}/</span>`)}${fact("Image", t.image ? `<span class="mono">${esc(t.image)}</span>` : "")}${fact("Ports", t.ports?.length ? `<span class="mono">${esc(t.ports.join(", "))}</span>` : "")}${fact("Settings", nEnv ? `${nEnv} in the Environment tab` : "")}</dl>
      ${mv.length ? `<h4 class="tn-h">${ico("drive")}Folders Moved <span class="tn-c">${mv.length}</span></h4>
      <p class="tn-sub">The template kept data outside the app's own folder, so Pi Pilot moved ${mv.length === 1 ? "it" : "them"} into <span class="mono">${esc(r.base)}/</span>. Each folder is named after where it shows up inside the container.</p>
      <div class="tn-moves">${mv.map(([a, b]) => `<div class="tn-mv"><span class="tn-from mono">${esc(a)}</span><span class="tn-to mono">${ico("chev")}${esc(b)}</span></div>`).join("")}</div>
      ${more > 0 ? `<p class="tn-sub">The same change is made in ${more} more place${more === 1 ? "" : "s"} in the file.</p>` : ""}` : ""}
      <h4 class="tn-h">${ico("check")}Before You Deploy</h4>
      <ol class="tn-steps">${nEnv ? step(++n, `Fill in its ${nEnv} setting${nEnv === 1 ? "" : "s"} in the <b>Environment</b> tab.`) : ""}${step(++n, "Look over the file: every path, port and setting can still be changed.")}${step(++n, "Press <b>Check</b>. It tests the file on this server and starts nothing; then <b>Deploy</b>.")}</ol>
      <p class="tn-foot">${ico("lock")}<span>The server's own files a template asks for, like the Docker socket or <span class="mono">/etc/localtime</span>, are never moved.</span></p>
    </div>` });
}
function tplClose() { $("#tplScrim").classList.remove("on"); closeMenu(); }

$("#tplGrid").addEventListener("click", e => {
  const pg = e.target.closest("[data-pg]");
  if (pg) { TPL.page += +pg.dataset.pg; tplRender(); $("#tplGrid").scrollTop = 0; return; }
  const c = e.target.closest("[data-tpl]"); if (c) tplOpen(c.dataset.tpl);
});
$("#tplSrcs").addEventListener("click", e => { if (e.target.closest("[data-srctog]")) { TPL.srcOpen = !TPL.srcOpen; tplSources(); } });
let tplT = 0;
$("#tplQ").addEventListener("input", () => { TPL.q = $("#tplQ").value.trim(); TPL.page = 0; tplRender(); $("#tplGrid").scrollTop = 0; });
$("#tplType").addEventListener("click", e => { const b = e.target.closest("button"); if (!b) return; TPL.type = b.dataset.t; $$("#tplType button").forEach(x => x.classList.toggle("on", x === b)); tplRender(); });
$("#tplRefresh").onclick = () => openTemplates(true);
$("#tplBack").onclick = () => { tplShowList(); tplRender(); };
$("#tplUse").onclick = tplUse;
$("#tplClose").onclick = tplClose;
$("#tplCancel").onclick = tplClose;
document.addEventListener("keydown", e => {
  if (!$("#tplScrim").classList.contains("on") || menu.classList.contains("on") || document.querySelector("#codeScrim.on")) return;
  if (e.key === "Escape") { if (TPL.cur) { tplShowList(); tplRender(); } else tplClose(); }
  if (e.key === "Enter" && TPL.cur && e.target.matches("#tplDetail input")) { e.preventDefault(); tplUse(); }
});
