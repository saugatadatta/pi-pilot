// ===================== deploy from a template =====================
// The community's Portainer app lists, chosen per server (ARM lists for a Pi, x86 lists elsewhere). Picking an app
// builds an ordinary compose file and opens it in the Compose window, where Check runs before anything starts.
const TPL = { data: null, q: "", cat: "", type: "", cur: null, busy: false, picks: {}, page: 0, fk: "", srcOpen: false };
const TPL_PER = 300;
const TPL_TYPE = { container: "Container", stack: "Stack" };

function tplSlug(s) { return String(s || "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|-+$/g, "").slice(0, 63) || "app"; }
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
function tplEnvField(e, i) {
  const id = `tplE${i}`, hint = e.desc ? `<small>${esc(e.desc)}</small>` : "";
  if (e.select.length) return `<label class="field tpl-f"><span>${esc(e.label)}</span><button class="btn" type="button" id="${id}" data-env="${esc(e.name)}"></button>${hint}</label>`;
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
    <label class="field tpl-f"><span>Deployment Name <em>Required</em></span><input class="search plainin" id="tplName" value="${esc(tplSlug(t.name || t.title))}" spellcheck="false" autocomplete="off"><small id="tplNameHint"></small></label>
    ${t.env.length ? `<h5 class="tpl-h">Settings <span>${t.env.length}</span></h5><div class="tpl-env">${t.env.map(tplEnvField).join("")}</div>` : ""}
    <div class="cp-note">${ico(t.type === "stack" ? "upload" : "drive")}<span>${t.type === "stack"
      ? "Pi Pilot fetches this stack's compose file from GitHub; its settings go in the Environment tab. Read it in the Compose window before deploying."
      : `App data goes in <b class="mono" id="tplRoot">${esc(root)}/…</b>, one folder per path the app keeps. Shared system paths the template asks for, like the Docker socket, stay as they are.`}</span></div>
    ${t.portainer_dirs || t.type === "stack" ? `<div class="cp-note warn">${ico("alert")}<span>${t.type === "stack"
      ? "If the stack keeps data in Portainer's own folders (/portainer/…), Pi Pilot changes them to this server's data folder and tells you. "
      : "This template uses Portainer's own folders (/portainer/…), which aren't used here, so Pi Pilot changes the location. "}You can change any folder yourself in the Compose window before deploying.</span></div>` : ""}`;
  TPL.picks = {};
  t.env.forEach((e, i) => { if (e.select.length) TPL.picks[e.name] = pick($(`#tplE${i}`), e.select.map(o => ({ v: o.value, label: o.text })), (e.select.find(o => o.default) || e.select[0]).value, () => {}); });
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
    const src = TPL.data.sources.find(s => s.id === t.src);
    openComposeWith({ name, yaml: r.yaml, env: r.env || [],
      note: `Made from the <b>${esc(t.title)}</b> template (${esc(src ? src.name : t.src)}).`
        + (r.moved ? ` <b>Location changed:</b> it used Portainer's folders, which aren't used here, so ${r.moved === 1 ? "that folder moves" : "they move"}: ${(r.moves || []).map(([a, b]) => `<span class="mono">${esc(a)}</span> → <b class="mono">${esc(b)}</b>`).join(", ")}${r.moved > (r.moves || []).length ? ", …" : ""}. Shared folders like Books or Downloads go straight under the data folder so apps can still share them. Change the volumes in the file if you want them elsewhere.` : "")
        + ((r.env || []).length ? ` Fill in its settings in the <b>Environment</b> tab.` : "")
        + ` Look it over, then <b>Check</b> and <b>Deploy</b>.`, warn: !!r.moved });
  } catch (e) { toast(e.message, "bad"); }
  finally { TPL.busy = false; b.textContent = "Use Template"; b.disabled = false; }
}
function tplClose() { $("#tplScrim").classList.remove("on"); closeMenu(); }

$("#tplGrid").addEventListener("click", e => {
  const pg = e.target.closest("[data-pg]");
  if (pg) { TPL.page += +pg.dataset.pg; tplRender(); $("#tplGrid").scrollTop = 0; return; }
  const c = e.target.closest("[data-tpl]"); if (c) tplOpen(c.dataset.tpl);
});
$("#tplSrcs").addEventListener("click", e => { if (e.target.closest("[data-srctog]")) { TPL.srcOpen = !TPL.srcOpen; tplSources(); } });
let tplT = 0;
$("#tplQ").addEventListener("input", () => { clearTimeout(tplT); tplT = setTimeout(() => { TPL.q = $("#tplQ").value.trim(); tplRender(); $("#tplGrid").scrollTop = 0; }, 120); });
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
