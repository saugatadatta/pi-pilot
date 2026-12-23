// ===================== Compose in Containers =====================
// Stack tags on the container list, Compose… for a deployment's file, and + Deploy: a file is
// checked by Docker Compose and against the server first; problems open a panel on the right.

// ---------- tags: every deployment its own colour, kept per server in this browser ----------
const TAGKEY = "pp-tagc:" + SID;
const TAGC = (() => { try { return JSON.parse(localStorage.getItem(TAGKEY) || "{}"); } catch { return {}; } })();
function tagIndex(name) {
  if (!(name in TAGC)) {
    const used = new Set(Object.values(TAGC)); let i = 0;
    while (used.has(i) && i < 9) i++;
    if (used.has(i)) i = Object.keys(TAGC).length % 10;
    TAGC[name] = i;
    try { localStorage.setItem(TAGKEY, JSON.stringify(TAGC)); } catch { /* private mode */ }
  }
  return TAGC[name];
}
const nextTag = () => { const used = new Set(Object.values(TAGC)); let i = 0; while (used.has(i) && i < 9) i++; return i; };
const BYTXT = { portainer: "Made in Portainer", compose: "Started with docker compose", pp: "Deployed from Pi Pilot" };
function stackBy(c) {
  if (c.stack_pp) return "pp";
  if ((c.stack_dir || "").startsWith("/data/compose/") && CT.list.some(x => (x.image || "").includes("portainer/portainer"))) return "portainer";
  return "compose";
}
function tagHtml(name, by, extra = "") {
  return `<span class="ptag" style="--t:var(--tg${tagIndex(name)})" data-tag="${esc(name)}" data-tip="${esc(`${name} · ${BYTXT[by] || "Deployment"}. Click to show only its containers.`)}"${extra}>${ico("tag")}${esc(name)}</span>`;
}
function stackTag(c) { return c.compose ? tagHtml(c.compose, stackBy(c)) : ""; }
// assign colours in name order the first time, so they don't depend on which container loads first
let tagsSeeded = false;
const seedTags = () => { if (tagsSeeded || !CT.list.length) return; tagsSeeded = true; [...new Set(CT.list.map(c => c.compose).filter(Boolean))].sort().forEach(tagIndex); };
function filterChip() {
  const f = $("#cpFilter"); f.hidden = !CT.stack;
  const html = CT.stack ? `<span>Showing</span>${tagHtml(CT.stack, stackBy(CT.list.find(c => c.compose === CT.stack) || {}))}<button id="cpUnfilter" aria-label="Show all containers" data-tip="Show all containers">${ico("x")}</button>${depButtons(CT.stack)}` : "";
  if (f.dataset.html !== html) { f.dataset.html = html; f.innerHTML = html; }
}
$("#ctBody").addEventListener("click", e => {
  const t = e.target.closest("[data-tag]"); if (!t) return;
  e.stopPropagation(); CT.stack = t.dataset.tag; filterChip(); renderCts();
}, true);
$("#cpFilter").addEventListener("click", async e => {
  if (e.target.closest("#cpUnfilter")) { CT.stack = null; filterChip(); renderCts(); return; }
  const b = e.target.closest("[data-dep]"); if (!b || b.disabled || !CT.stack) return;
  if (b.dataset.dep === "start") {
    b.disabled = true; b.classList.add("busy");
    try { await depAction("start", CT.stack); } finally { b.classList.remove("busy"); b.disabled = false; }
    return;
  }
  depAction(b.dataset.dep, CT.stack);
});
// keep tags seeded and the chip right whenever the list redraws
const _renderCts = renderCts;
renderCts = function () { seedTags(); if (CT.stack && !CT.list.some(c => c.compose === CT.stack)) CT.stack = null; filterChip(); _renderCts(); };
if (document.body.classList.contains("ro")) $("#cpDeploy").hidden = true;

// ---------- the window ----------
const CP = { mode: "new", name: null, by: null, ro: false, issues: [], ok: false, running: false, job: null, es: null, seq: 0 };
const cpLines = () => $("#cpYaml").value.split("\n");
function cpGutter() {
  const n = cpLines().length, mark = {};
  CP.issues.forEach(i => { if (i.line && (!mark[i.line] || i.kind === "bad")) mark[i.line] = i.kind; });
  $("#cpGut").innerHTML = Array.from({ length: n }, (_, i) => mark[i + 1] ? `<span class="${mark[i + 1]}">${i + 1}</span>` : i + 1).join("\n");
  $("#cpLines").textContent = `${n} Line${n === 1 ? "" : "s"}`;
  cpPaint();
}
// ---- YAML colours: a coloured copy of the text sits exactly behind the (see-through) text box ----
const yEsc = t => t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
function yValue(v) {
  // a value: quoted text, ${VARIABLES}, numbers and true/false/null, anchors; anything else stays plain
  return v.replace(/("(?:[^"\\]|\\.)*"?|'(?:[^']|'')*'?)|(\$\{[^}]*\}?|\$[A-Za-z_]\w*)|(^|[\s\[,{])((?:-?\d[\d._]*(?:\.\d+)?)|true|false|yes|no|on|off|null|~)(?=$|[\s,\]}])|([&*][\w-]+)/gi,
    (m, q, vr, pre, lit, anc) => q ? `<i class="ys">${yEsc(q).replace(/(\$\{[^}]*\}?)/g, '<i class="yv">$1</i>')}</i>` : vr ? `<i class="yv">${yEsc(vr)}</i>`
      : lit ? `${yEsc(pre)}<i class="yn">${yEsc(lit)}</i>` : anc ? `<i class="ya">${yEsc(anc)}</i>` : yEsc(m));
}
function yLine(l) {
  // split off a comment: a # at the start or after a space, outside quotes
  let cut = -1, sq = false, dq = false;
  for (let i = 0; i < l.length; i++) {
    const c = l[i];
    if (c === "'" && !dq) sq = !sq; else if (c === '"' && !sq && l[i - 1] !== "\\") dq = !dq;
    else if (c === "#" && !sq && !dq && (i === 0 || /\s/.test(l[i - 1]))) { cut = i; break; }
  }
  const body = cut < 0 ? l : l.slice(0, cut), note = cut < 0 ? "" : `<i class="yc">${yEsc(l.slice(cut))}</i>`;
  const m = body.match(/^(\s*)((?:-\s+)*)((?:"[^"]*"|'[^']*'|[^\s:#'"][^:#]*?))(\s*:)(?=\s|$)(.*)$/);
  if (m) return `${m[1]}${m[2] ? `<i class="yp">${yEsc(m[2])}</i>` : ""}<i class="yk">${yEsc(m[3])}</i><i class="yp">${yEsc(m[4])}</i>${yValue(m[5])}${note}`;
  const d = body.match(/^(\s*)((?:-\s*)+)(.*)$/);
  if (d) return `${d[1]}<i class="yp">${yEsc(d[2])}</i>${yValue(d[3])}${note}`;
  return yValue(body) + note;
}
function cpPaint() {
  const ta = $("#cpYaml");
  // the extra line keeps the coloured copy as tall as the text box when the file ends in a new line
  $("#cpHl").innerHTML = ta.value ? ta.value.split("\n").map(yLine).join("\n") + "\n " : "";
  cpScrollHl();
}
function cpScrollHl() { const ta = $("#cpYaml"), hl = $("#cpHl"); hl.scrollTop = ta.scrollTop; hl.scrollLeft = ta.scrollLeft; }
$("#cpYaml").addEventListener("scroll", () => { $("#cpGut").scrollTop = $("#cpYaml").scrollTop; cpScrollHl(); });
$("#cpYaml").addEventListener("input", () => cpStale());
$("#cpCopy").addEventListener("click", async () => {
  const t = $("#cpYaml").value;
  if (!t.trim()) return toast("The file is empty", "bad");
  toast(await copyText(t) ? `Copied ${$("#cpFileName").textContent}` : "Couldn't copy: select the text and press Ctrl+C", "");
});
$("#cpYaml").addEventListener("keydown", e => { if (e.key === "Tab" && !CP.ro) { e.preventDefault(); document.execCommand("insertText", false, "  "); } });
function cpStrip(state, html) { const c = $("#cpCheck"); c.className = "cp-check " + (state || ""); c.innerHTML = html; }
const cpNarrow = () => innerWidth <= 1100;
function cpSide(open) {
  const win = $("#cpWin"), sd = $("#cpSide");
  win.classList.toggle("wide", open);
  if (cpNarrow()) { const w = win.getBoundingClientRect(); sd.style.top = Math.round($(".cp-head", win).getBoundingClientRect().bottom - w.top) + "px"; sd.style.bottom = Math.round(w.bottom - $("#cpCheck").getBoundingClientRect().top) + "px"; }
  else sd.style.top = sd.style.bottom = "";
  const sh = $("#cpShowSide"); if (sh) sh.hidden = open || !CP.issues.length;
}
addEventListener("resize", () => { if ($("#cpWin").classList.contains("wide")) cpSide(true); });
function cpStale() {
  CP.seq++; $("#cpName").classList.remove("bad");
  CP.ok = false; CP.issues = []; cpGutter(); cpSide(false); $("#cpIssues").innerHTML = ""; $("#cpGo").disabled = true;
  if (!CP.ro) cpStrip("", `${ico("file")}<span>Not checked yet. <b>Check</b> runs the file past Docker Compose and this server; nothing starts.</span>`);
}
const NAME_RX = /^[a-z0-9][a-z0-9_-]{0,62}$/;
function cpNameTag() {
  const n = $("#cpName").value.trim().toLowerCase(), ok = NAME_RX.test(n);
  for (const id of ["#cpTagPrev", "#cpTagPrev2"]) {
    const t = $(id); t.classList.toggle("empty", !ok);
    t.style.setProperty("--t", ok ? `var(--tg${n in TAGC ? TAGC[n] : nextTag()})` : "var(--muted)");
    t.innerHTML = `${ico("tag")}${esc(ok ? n : "Tag")}`;
  }
  $("#cpDir").textContent = CP.mode === "edit" && !cpRenaming() ? CP.dir : `~/pi-pilot/stacks/${ok ? n : "…"}`;
  cpRenameUi();
  $("#cpHint").classList.toggle("bad", !!n && !ok);
  $("#cpHint").textContent = !n ? "Required. Every container, network and volume this file creates is tagged with it."
    : !ok ? "Use lowercase letters, numbers, - and _, starting with a letter or number."
    : `Every container, network and volume this file creates is tagged ${n}.`;
}
$("#cpName").addEventListener("input", () => { cpNameTag(); cpStale(); });
// renaming: only Pi Pilot's own deployments, by typing a new name and redeploying
const cpRenaming = () => CP.mode === "edit" && CP.by === "pp" && !CP.ro && !!CP.name && $("#cpName").value.trim().toLowerCase() !== CP.name;
function cpRenameUi() {
  if (CP.mode !== "edit" || CP.running || !$("#cpForm") || $("#cpForm").hidden) return;
  const r = cpRenaming();
  $("#cpGo").textContent = r ? "Rename And Redeploy" : "Redeploy";
  const n = $("#cpRename"); if (!n) return;
  n.hidden = !r;
  if (r) n.innerHTML = `${ico("alert")}<span>Renaming stops ${esc(CP.name)} and starts it again as ${esc($("#cpName").value.trim().toLowerCase() || "…")}. Volumes and data folders stay; the check shows anything that would start empty. If the new one fails, ${esc(CP.name)} is started again.</span>`;
}
function cpEnvRows(rows) {
  $("#cpEnv").innerHTML = rows.map(([k, v]) => cpEnvRow(k, v)).join("") || `<p class="muted" style="margin:0;font-size:12.5px">No variables. The file can use \${NAME} and fill it from here.</p>`;
  cpEnvCount();
}
const SECRETISH = /PASS|TOKEN|SECRET|KEY|PWD/i;
const cpEnvRow = (k = "", v = "") => `<div class="row"><input class="search plainin" value="${esc(k)}" placeholder="NAME" spellcheck="false" autocomplete="off" ${CP.ro ? "readonly" : ""}><input class="search plainin" value="${esc(v)}" placeholder="Value" spellcheck="false" autocomplete="off" ${SECRETISH.test(k) ? 'type="password"' : ""} ${CP.ro ? "readonly" : ""}><button class="del" aria-label="Remove variable" ${CP.ro ? "disabled" : ""}>${ico("x")}</button></div>`;
const cpEnvVals = () => $$("#cpEnv .row").map(r => [r.children[0].value.trim(), r.children[1].value]).filter(r => r[0]);
const cpEnvCount = () => { $("#cpEnvN").textContent = cpEnvVals().length; };
$("#cpEnv").addEventListener("click", e => { const d = e.target.closest(".del"); if (d && !d.disabled) { d.parentElement.remove(); if (!$("#cpEnv .row")) cpEnvRows([]); cpEnvCount(); cpStale(); } });
$("#cpEnv").addEventListener("input", () => { cpEnvCount(); cpStale(); });
function cpAddEnv(k = "", v = "") {
  if (!$("#cpEnv .row")) $("#cpEnv").innerHTML = "";
  $("#cpEnv").insertAdjacentHTML("beforeend", cpEnvRow(k, v));
  cpEnvCount(); return $("#cpEnv .row:last-child");
}
$("#cpAddEnv").onclick = () => { cpAddEnv().children[0].focus(); cpStale(); };
// .env and compose files are read in the browser; nothing is uploaded until Deploy
function pickFile(accept, onText) {
  const inp = document.createElement("input"); inp.type = "file"; inp.accept = accept;
  inp.onchange = () => { const f = inp.files[0]; if (!f) return; if (f.size > 96 * 1024) { toast("That file is bigger than 96 KB", "bad"); return; } f.text().then(t => onText(t, f.name)); };
  inp.click();
}
function readEnvText(t) {
  return t.split(/\r?\n/).map(l => l.trim()).filter(l => l && !l.startsWith("#") && l.includes("=")).map(l => {
    let [k, ...v] = l.split("="); v = v.join("=").trim(); k = k.replace(/^export\s+/, "").trim();
    if (v.length > 1 && v[0] === v[v.length - 1] && `"'`.includes(v[0])) v = v.slice(1, -1);
    return [k, v];
  });
}
$("#cpLoadEnv").onclick = () => pickFile(".env,text/plain", t => {
  const rows = readEnvText(t), have = new Map(cpEnvVals());
  rows.forEach(([k, v]) => have.set(k, v)); cpEnvRows([...have]); cpStale(); toast(`${rows.length} variable${rows.length === 1 ? "" : "s"} loaded`, "ok");
});
function cpPane(t) { $$("#cpTabs button").forEach(b => b.classList.toggle("on", b.dataset.t === t)); $("#cpPaneFile").hidden = t !== "file"; $("#cpPaneEnv").hidden = t !== "env"; $("#cpPaneOpts").hidden = t !== "opts"; }
$("#cpTabs").addEventListener("click", e => { const b = e.target.closest("button"); if (b) cpPane(b.dataset.t); });
function cpSrc(src) { $$("#cpSrc button").forEach(x => x.classList.toggle("on", x.dataset.src === src)); cpPane("file"); $("#cpEditor").hidden = src !== "write"; $("#cpDrop").hidden = src === "write"; }
$("#cpSrc").addEventListener("click", e => { const b = e.target.closest("button"); if (b && !CP.ro) cpSrc(b.dataset.src); });
function loadYaml(t, fname) {
  $("#cpYaml").value = t.replace(/\r\n/g, "\n"); $("#cpFileName").textContent = fname || "docker-compose.yml"; cpSrc("write"); cpStale();
  if (!$("#cpName").value.trim()) { const m = t.match(/^services:\s*\n+\s+([\w.-]+):/m); if (m && NAME_RX.test(m[1].toLowerCase())) { $("#cpName").value = m[1].toLowerCase(); cpNameTag(); } }
  toast(`${fname || "File"} opened in the editor`, "ok");
}
$("#cpPick").onclick = () => pickFile(".yml,.yaml,text/yaml,text/plain", loadYaml);
const drop = $("#cpDrop");
drop.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", e => { e.preventDefault(); drop.classList.remove("over"); const f = e.dataTransfer.files[0]; if (!f) return; if (f.size > 96 * 1024) { toast("That file is bigger than 96 KB", "bad"); return; } f.text().then(t => loadYaml(t, f.name)); });
$$(".cp-opt .switch").forEach(s => s.addEventListener("click", () => { if (!CP.ro) s.setAttribute("aria-checked", s.getAttribute("aria-checked") !== "true"); }));
const cpOpt = i => $$(".cp-opt .switch")[i].getAttribute("aria-checked") === "true";

function cpReset(title, sub) {
  $("#cpForm").hidden = false; $("#cpCheck").hidden = false; $("#cpRun").hidden = true; $("#cpResult").hidden = true;
  $("#cpTitle").textContent = title; $("#cpSub").textContent = sub;
  $("#cpValidate").hidden = CP.ro; $("#cpGo").hidden = CP.ro; $("#cpValidate").disabled = false;
  $("#cpGo").textContent = CP.mode === "edit" ? "Redeploy" : "Deploy"; $("#cpGo").onclick = cpDeploy;
  $("#cpCancel").textContent = CP.ro ? "Close" : "Cancel";
  cpRenameUi();
}
function openComposeWin() { $("#cpScrim").classList.add("on"); }
async function openCompose(name) {
  $("#cpNotice").hidden = true;
  if (document.body.classList.contains("ro")) return;
  CP.mode = name ? "edit" : "new"; CP.name = name; CP.ro = false; CP.dir = ""; $("#cpRename").hidden = true;
  const c = name && CT.list.find(x => x.compose === name);
  CP.by = c ? stackBy(c) : "pp";
  $("#cpName").value = name || ""; $("#cpName").disabled = !!name;
  $("#cpSrc").parentElement.hidden = !!name;
  $$(".cp-opt .switch").forEach((s, i) => s.setAttribute("aria-checked", i < 2 ? "true" : "false"));
  if (!name) {
    $("#cpYaml").value = ""; $("#cpYaml").readOnly = false; $("#cpYaml").placeholder = "services:\n  web:\n    image: nginx:alpine\n    ports:\n      - \"8080:80\"";
    $("#cpFileName").textContent = "docker-compose.yml"; $("#cpNote").hidden = true;
    cpEnvRows([]); cpSrc("write"); cpNameTag(); cpReset("Deploy With Compose", `Checked on ${HOSTNAME()} before anything starts.`); cpStale();
    openComposeWin(); setTimeout(() => $("#cpName").focus(), 60);
    return;
  }
  cpReset(`Compose · ${name}`, "Reading the file…"); $("#cpYaml").value = ""; cpEnvRows([]); cpStale(); cpGutter();
  cpStrip("run", `<i class="cp-spin"></i><span>Reading ${esc(name)}'s compose file…</span>`);
  openComposeWin();
  let d;
  try { d = await api(`/api/compose/file?project=${encodeURIComponent(name)}`); }
  catch (e) { cpStrip("bad", `${ico("alert")}<span><b>Couldn't read the file.</b> <span class="muted">${esc(e.message)}</span></span>`); $("#cpSub").textContent = BYTXT[CP.by] || ""; $("#cpValidate").hidden = $("#cpGo").hidden = true; $("#cpCancel").textContent = "Close"; return; }
  CP.by = d.by; CP.dir = d.dir; CP.ro = d.by === "portainer" || !d.writable;
  $("#cpName").disabled = CP.ro || d.by !== "pp";
  $("#cpName").closest(".field").dataset.tip = d.by === "pp" && !CP.ro ? "Type a new name to rename this deployment" : "";
  $("#cpYaml").value = d.text; $("#cpYaml").readOnly = CP.ro; $("#cpFileName").textContent = d.file.split("/").pop();
  cpEnvRows(d.env || []); cpNameTag();
  const note = $("#cpNote"); note.hidden = false; note.classList.remove("warn");
  note.innerHTML = d.by === "portainer" ? `${ico("lock")}<span>Portainer made this deployment, so the file is view only here. Change it in Portainer so the two stay in step.</span>`
    : !d.writable ? `${ico("lock")}<span>The file isn't writable by the user Pi Pilot signs in as, so it's view only.</span>`
    : d.by === "compose" ? `${ico("file")}<span>Pi Pilot edits this file in place, keeps the old one in .pp-backup, then redeploys only what changed.</span>`
    : `${ico("file")}<span>Kept in Pi Pilot's stacks folder. Changes are checked, then only the services that changed are recreated. To rename it, type a new Deployment Name.</span>`;
  cpReset(CP.ro ? `${name} · Compose File` : `Compose · ${name}`, `${BYTXT[d.by]} · ${d.file}`);
  cpStale(); cpGutter();
  if (CP.ro) cpStrip("", `${ico("lock")}<span>View only.${d.by === "portainer" ? " Use Portainer to change or redeploy this deployment." : ""}</span>`);
}
const HOSTNAME = () => (INFO && INFO.hostname) || "this server";
function closeCompose() {
  if (CP.running) { $("#cpScrim").classList.remove("on"); toast("The deploy keeps running. Its result shows in notifications."); return; }
  $("#cpScrim").classList.remove("on"); cpSide(false); CP.es?.close(); CP.es = null;
}
// +Deploy: your own compose file, or one built from a community template
$("#cpDeploy").onclick = e => {
  const btn = e.currentTarget; e.stopPropagation();
  if (menuFrom === btn && menu.classList.contains("on")) { closeMenu(); return; }
  menuAt(btn, `<button data-v="write" class="mi2"><span><b>Write Compose</b><small>Paste, write or upload your own file</small></span></button>
    <button data-v="tpl" class="mi2"><span><b>From Template</b><small>Pick an app from the community lists</small></span></button>`, v => v === "tpl" ? openTemplates() : openCompose(null));
  menu.style.left = btn.getBoundingClientRect().left + "px";
  if (menuFrom) menuFrom.classList.remove("open");
  menuFrom = btn; btn.classList.add("open");
};
// a compose file someone else made (a template): a new deployment, ready for Check
function openComposeWith({ name, yaml, env = [], note = "", warn = false }) {
  openCompose(null);
  $("#cpName").value = name; cpNameTag();
  $("#cpYaml").value = yaml; cpEnvRows(env);
  if (note) { const el = $("#cpNote"); el.hidden = false; el.classList.toggle("warn", warn); el.innerHTML = `${ico(warn ? "alert" : "file")}<span>${note}</span>`; }
  cpStale(); cpGutter();
  setTimeout(() => $("#cpValidate").focus(), 80);
}
$("#cpClose").onclick = closeCompose;
$("#cpCancel").onclick = closeCompose;
document.addEventListener("keydown", e => { if (e.key === "Escape" && $("#cpScrim").classList.contains("on") && !$("#menu").classList.contains("on") && !document.querySelector("#codeScrim.on")) closeCompose(); });

// ---------- check ----------
const passList = list => `<h5>${list.some(p => p.wait) ? "Waiting For The File" : "Passed"}<span>${list.length}</span></h5><ul>${list.map(p => `<li class="${p.wait ? "skip" : ""}" data-tip="${esc(p.wait ? "Runs once Docker Compose accepts the file" : (p.tip || p.t))}"><i>${ico(p.wait ? "clock" : "check")}</i><span>${esc(p.t)}</span></li>`).join("")}</ul>`;
function cpRenderSide(r) {
  const bad = CP.issues.filter(i => i.kind === "bad").length, warn = CP.issues.length - bad;
  if (!$("#cpHideSide")) $(".cp-sidehead").insertAdjacentHTML("beforeend", `<button class="btn sm" id="cpHideSide">Hide</button>`);
  $("#cpSideTitle").innerHTML = `Check Results${bad ? `<span class="cp-cnt bad" data-tip="Must be fixed before Deploy">${bad}</span>` : ""}${warn ? `<span class="cp-cnt warn" data-tip="Worth fixing; Deploy still allowed">${warn}</span>` : ""}`;
  $("#cpSideSub").textContent = r.docker ? `Docker Compose and ${HOSTNAME()} checks` : `Docker Compose stopped at the file, so the ${HOSTNAME()} checks wait`;
  $("#cpIssues").innerHTML = CP.issues.map((i, k) => `<div class="cp-issue ${i.kind}" data-k="${k}"><span class="cp-iico">${ico("alert")}</span>
    <div class="cp-ibody"><div class="cp-ihead"><b>${esc(i.title)}</b>${i.line ? `<span class="cp-ln">Line ${i.line}</span>` : i.field ? `<span class="cp-ln">Name</span>` : ""}</div>
    <p class="cp-why">${esc(i.why)}</p>${i.src ? `<div class="cp-src"><span>Docker Said</span><code>${esc(i.src)}</code></div>` : ""}
    ${i.fix ? `<button class="btn sm cp-fix" data-fix="${k}">${ico("fix")}${esc(i.fix.label)}</button>` : ""}</div></div>`).join("");
  $("#cpPassed").innerHTML = passList(r.passed || []);
}
// one-click fixes change the file (or the server, for folders), then the check runs again
async function cpApplyFix(f) {
  const L = cpLines();
  if (f.type === "to_list") { const m = L[f.line - 1].match(/^(\s*)([\w-]+):\s*(.+)$/); if (m) L.splice(f.line - 1, 1, `${m[1]}${m[2]}:`, `${m[1]}  - ${m[3]}`); }
  else if (f.type === "drop_line") L.splice(f.line - 1, 1);
  else if (f.type === "use_volume") {
    // the volume's own settings only describe how to create it; an existing one is used as it is
    const i = f.line - 1, m = (L[i] || "").match(/^(\s*)(["']?)([^"':#]+)\2\s*:/);
    if (!m || m[3].trim() !== f.vol) throw new Error(`Couldn't find the volume ${f.vol} in the file. Under it, write external: true and name: ${f.real}.`);
    const ind = m[1].length, isBody = l => !l.trim() || l.trim().startsWith("#") || l.search(/\S/) > ind;
    let j = i + 1, child = null;
    while (j < L.length && isBody(L[j])) { if (child === null && L[j].trim() && !L[j].trim().startsWith("#")) child = L[j].search(/\S/); j++; }
    while (j > i + 1 && (!L[j - 1].trim() || L[j - 1].trim().startsWith("#"))) j--;
    const pad = " ".repeat(child ?? ind + 2);
    L.splice(i, j - i, `${m[1]}${m[2]}${m[3]}${m[2]}:`, `${pad}external: true    # already on the server: used as it is, with its data`, `${pad}name: ${JSON.stringify(f.real)}`);
  }
  else if (f.type === "replace") L[f.line - 1] = L[f.line - 1].split(f.from).join(f.to);
  else if (f.type === "dollar") L[f.line - 1] = L[f.line - 1].replace(/(?<!\$)\$(?![{$])/g, "$$$$");
  else if (f.type === "port") L[f.line - 1] = L[f.line - 1].replace(new RegExp(`(^|[^\\d])${f.from}:`), `$1${f.to}:`);
  else if (f.type === "tabs") { $("#cpYaml").value = $("#cpYaml").value.replace(/\t/g, "  "); return; }
  else if (f.type === "name") { $("#cpName").value = f.value; cpNameTag(); return; }
  else if (f.type === "env") { cpPane("env"); const r = cpAddEnv(f.name, ""); r.classList.add("flash"); setTimeout(() => { r.children[1].focus(); r.classList.remove("flash"); }, 60); if (cpNarrow()) cpSide(false); return "nocheck"; }
  else if (f.type === "chown") {
    const give = async () => { await api("/api/compose/chown", { path: f.path, owner: f.owner, all: !!f.all }); toast(`${f.path} now belongs to user ${f.owner}`, "ok"); };
    if (!f.all) { await give(); return; }
    confirmDo(`Give ${f.path} To User ${f.owner}?`,
      `<p>Every file and folder inside <code>${esc(f.path)}</code> will belong to user <b>${esc(f.owner)}</b>, so the container can write to them.</p><p class="muted">Other apps or users that use these files under their old owner may lose access. Pi Pilot can't undo this.</p>`,
      "Change Owner", "btn danger", async () => { await give(); cpCheck(true); });
    return "nocheck";
  }
  else if (f.type === "leftover") { await api("/api/compose/leftover", { name: f.name }); toast("Removed what the earlier try left", "ok"); return; }
  else if (f.type === "mkdir") { const r = await api("/api/compose/mkdir", { path: f.path, owner: f.owner || "" }); toast(r.existed ? `${f.path} is already there` : `Created ${f.path}${r.owner ? `, owned by user ${r.owner}` : r.sudo ? " with sudo, owned by your user" : ""}`, "ok"); return; }
  $("#cpYaml").value = L.join("\n");
}
$("#cpIssues").addEventListener("click", async e => {
  const f = e.target.closest("[data-fix]");
  if (f) {
    f.disabled = true;
    try { const r = await cpApplyFix(CP.issues[+f.dataset.fix].fix); if (r !== "nocheck") cpCheck(true); }
    catch (err) { toast(err.message, "bad"); f.disabled = false; }
    return;
  }
  const it = e.target.closest(".cp-issue"); if (!it) return;
  $$(".cp-issue").forEach(x => x.classList.toggle("on", x === it));
  const i = CP.issues[+it.dataset.k];
  if (cpNarrow()) cpSide(false);
  if (i.field) { $("#cpName").focus(); return; }
  if (i.line) { cpPane("file"); cpSrc("write"); const ta = $("#cpYaml"), L = cpLines(), s = L.slice(0, i.line - 1).reduce((a, l) => a + l.length + 1, 0); ta.focus(); ta.setSelectionRange(s, s + (L[i.line - 1] || "").length); ta.scrollTop = Math.max(0, (i.line - 5) * 20.6); $("#cpGut").scrollTop = ta.scrollTop; }
});
$("#cpSide").addEventListener("click", e => { if (e.target.closest("#cpHideSide")) cpSide(false); });
$("#cpCheck").addEventListener("click", e => { if (e.target.closest("#cpShowSide")) cpSide(true); });
const cpBody = () => ({ name: $("#cpName").value.trim().toLowerCase(), yaml: $("#cpYaml").value, env: cpEnvVals(), mode: CP.mode, ...(cpRenaming() ? { rename_from: CP.name } : {}) });
async function cpCheck(again) {
  if (!$("#cpYaml").value.trim()) { cpPane("file"); cpSrc("write"); cpStrip("bad", `${ico("alert")}<span><b>The file is empty.</b> <span class="muted">Paste a compose file, or upload one.</span></span>`); $("#cpYaml").focus(); return; }
  const seq = ++CP.seq;
  cpStrip("run", `<i class="cp-spin"></i><span>${again ? "Checking again" : `Checking with Docker Compose on ${esc(HOSTNAME())}`}…</span>`);
  $("#cpValidate").disabled = true; $("#cpGo").disabled = true;
  let r;
  try { r = await api("/api/compose/check", cpBody()); }
  catch (e) { if (seq === CP.seq) { $("#cpValidate").disabled = false; cpStrip("bad", `${ico("alert")}<span><b>The check didn't run.</b> <span class="muted">${esc(e.message)}</span></span>`); } return; }
  if (seq !== CP.seq) return;            // the file changed while it was being checked
  $("#cpValidate").disabled = false;
  CP.issues = r.issues; cpGutter(); $("#cpName").classList.toggle("bad", r.issues.some(i => i.field));
  const bad = r.issues.filter(i => i.kind === "bad").length, warn = r.issues.length - bad;
  const show = `<button class="link" id="cpShowSide" hidden>Show</button>`;
  if (bad) { CP.ok = false; cpStrip("bad", `${ico("alert")}<span><b>${bad} problem${bad > 1 ? "s" : ""} to fix${warn ? `, ${warn} warning${warn > 1 ? "s" : ""}` : ""}.</b> <span class="muted">Deploy turns on once the check passes.</span></span>${show}`); }
  else {
    CP.ok = true; $("#cpGo").disabled = false;
    const s = r.summary || {}, n = $("#cpName").value.trim().toLowerCase();
    const res = `${s.services} container${s.services === 1 ? "" : "s"}${s.volumes ? `, ${s.volumes} volume${s.volumes > 1 ? "s" : ""}` : ""}${s.networks ? `, ${s.networks} network${s.networks > 1 ? "s" : ""}` : ""}`;
    if (warn) cpStrip("warn", `${ico("alert")}<span><b>Ready, with ${warn} warning${warn > 1 ? "s" : ""}.</b> <span class="muted">${res}, tagged ${esc(n)}.</span></span>${show}`);
    else cpStrip("ok", `${ico("check")}<span><b>All checks passed.</b> <span class="muted">${res}, all tagged ${esc(n)}.</span></span>`);
  }
  if (r.issues.length) { cpRenderSide(r); cpSide(true); } else { cpSide(false); $("#cpIssues").innerHTML = ""; }
  if (CP.ok) $("#cpGo").focus();
}
$("#cpValidate").onclick = () => cpCheck(false);

// ---------- deploy ----------
const CP_STEPS = ["Check File", "Save To Server", "Pull Images", "Networks And Volumes", "Start Containers", "Wait Until Running"];
function cpBar(i, fail, skipped = []) {
  $("#cpBar").innerHTML = CP_STEPS.map((t, k) => `<div class="${k < i ? "done" : k === i ? (fail ? "fail" : "now") : ""}" ${skipped.includes(k) ? 'data-tip="Skipped"' : ""}><i></i><span>${t}</span></div>`).join("");
  $("#cpCount").textContent = i >= CP_STEPS.length ? `${CP_STEPS.length} Of ${CP_STEPS.length} Done` : `Step ${i + 1} Of ${CP_STEPS.length}`;
}
function cpLog(t) {
  const l = $("#cpLog"), cls = /^\$/.test(t) ? "dim" : /error|failed|denied|unhealthy|exited/i.test(t) ? "bad" : /Created|Pulled|Started|Running|healthy|valid|Wrote|Kept/.test(t) ? "ok" : "";
  const stick = l.scrollTop + l.clientHeight >= l.scrollHeight - 30;
  l.insertAdjacentHTML("beforeend", `<span class="${cls}">${esc(t)}</span>\n`); if (stick) l.scrollTop = l.scrollHeight;
}
function cpPull(its, step) {
  const box = $("#cpPull");
  if (!its.length) { box.hidden = true; return; }
  box.hidden = false;
  const pctOf = i => ["same", "done", "local"].includes(i.stage) ? 100 : i.total ? (i.dl * .5 + i.ex * .5) / i.total * 100 : i.stage === "check" ? 5 : 0;
  const totalB = its.reduce((a, i) => a + (i.total || 0), 0), doneB = its.reduce((a, i) => a + (i.dl || 0), 0);
  const pct = its.reduce((a, i) => a + pctOf(i) * ((i.total || 0) + 8e6), 0) / its.reduce((a, i) => a + (i.total || 0) + 8e6, 0);
  const finished = step > 2 || its.every(i => ["same", "done", "local"].includes(i.stage));
  const st = i => {
    if (i.stage === "wait") return "Waiting";
    if (i.stage === "check") return "Checking registry";
    if (i.stage === "same") return `Up To Date<small>no download</small>`;
    if (i.stage === "local") return `On This Server<small>not on a registry</small>`;
    if (i.stage === "dl") return i.total && i.dl >= i.total ? `${fmt.bytes(i.total)} downloaded<small>unpacking next</small>`
      : `${fmt.bytes(i.dl)} / ${fmt.bytes(i.total)}<small>${fmt.rate(i.speed)} · downloading</small>`;
    if (i.stage === "ex") return `${i.lt ? `Unpacking ${Math.min(i.ld + 1, i.lt)} of ${i.lt} Layers` : "Unpacking"}<small>${i.ex ? `${fmt.bytes(i.ex)} of ${fmt.bytes(i.total)} written` : `${fmt.bytes(i.total)} downloaded`}${i.ex_size ? ` · this layer ${fmt.bytes(i.ex_size)}, ${i.ex_secs || 0} s` : " · writing to disk"}</small>`;
    if (i.stage === "error") return `<span class="bad">Failed</span><small>${esc(i.error || "")}</small>`;
    return `<span class="ok">Downloaded</span><small>${i.total ? fmt.bytes(i.total) + " · " : ""}newer image</small>`;
  };
  box.innerHTML = `<div class="cp-pullhead"><b>${finished ? "Images Ready" : "Pulling Images"}</b><span class="num">${finished ? `${its.length} image${its.length > 1 ? "s" : ""}` : `${pct.toFixed(0)}% · ${its.some(i => i.stage === "ex") ? `${fmt.bytes(its.reduce((a, i) => a + (i.ex || 0), 0))} of ${fmt.bytes(totalB)} written` : `${fmt.bytes(doneB)} of ${fmt.bytes(totalB)} downloaded`}`}</span></div>
    ${its.map(i => `<div class="pull-row"><span><b>${esc((i.names || []).join(", ") || i.image.split("/").pop())}</b><code>${esc(i.image)}</code></span><div class="pbar ${["done", "same", "local"].includes(i.stage) ? "done" : i.stage === "wait" ? "idle" : ""}"><i style="width:${pctOf(i)}%"></i></div><span class="stat">${st(i)}</span></div>`).join("")}`;
}
async function cpDeploy() {
  if (!CP.ok) return;
  const body = { ...cpBody(), pull: cpOpt(0), wait: cpOpt(1), orphans: cpOpt(2) }, name = body.name, edit = CP.mode === "edit", from = body.rename_from;
  let r;
  $("#cpGo").disabled = true;
  try { r = await api("/api/compose/deploy", body); }
  catch (e) { $("#cpGo").disabled = false; toast(e.message, "bad"); return; }
  if (!edit || from) tagIndex(name);
  cpShowJob(r.job, name, edit);
  if (from) { CP.name = name; $("#cpTitle").textContent = `Renaming ${from} To ${name}`; }
  cpJobsRefresh();
}
// the live view of a deploy: right after Deploy, or reopened later from the "Deploying …" button
function cpShowJob(job, name, edit) {
  try { CP.es?.close(); } catch { /* already closed */ }
  CP.mode = edit ? "edit" : "new"; CP.job = job;
  $("#cpScrim").classList.add("on");
  CP.running = true; cpSide(false);
  $("#cpForm").hidden = true; $("#cpCheck").hidden = true; $("#cpRun").hidden = false; $("#cpResult").hidden = true; $("#cpLog").innerHTML = ""; $("#cpPull").hidden = true; $("#cpPull").innerHTML = "";
  $("#cpTitle").textContent = `${edit ? "Redeploying" : "Deploying"} ${name}`;
  $("#cpSub").textContent = `Running on ${HOSTNAME()}. Closing this window doesn't stop it.`;
  $("#cpValidate").hidden = true; $("#cpCancel").textContent = "Run In Background";
  cpBar(0); $("#cpNow").textContent = "Checking the file…";
  const NOW = ["Checking the file", "Saving the file to the server", "Pulling images", "Creating networks and volumes", "Starting containers", "Waiting until everything stays running"];
  let last = 0, skipped = [];
  CP.es = followJob(job, {
    info: d => { $("#cpLog").innerHTML = ""; (d.lines || []).forEach(cpLog); if (d.progress?.step != null) { last = d.progress.step; cpBar(last, false, d.progress.skipped || []); if (d.progress.items) cpPull(d.progress.items, last); } },
    line: cpLog,
    progress: p => { last = p.step ?? last; skipped = p.skipped || []; cpBar(last, false, skipped); $("#cpNow").textContent = NOW[last] + "…"; if (p.items) cpPull(p.items, last); },
    done: d => {
      CP.running = false; CP.es = null; $("#cpResult").hidden = false; $("#cpCancel").textContent = "Close"; $("#cpGo").disabled = false;
      const ok = d.state === "ok", took = d.result?.took;
      if (ok) {
        cpBar(CP_STEPS.length, false, skipped);
        $("#cpTitle").textContent = `${name} ${edit ? "Redeployed" : "Deployed"}`; $("#cpSub").textContent = took != null ? `Finished on ${HOSTNAME()} in ${took} s.` : "Finished.";
        $("#cpNow").textContent = `${name} is running`;
        $("#cpResult").className = "cp-result ok";
        $("#cpResult").innerHTML = `${ico("check")}<div><b>${edit ? "Redeployed" : "Deployed"}${d.result?.running ? `: ${d.result.running} container${d.result.running > 1 ? "s" : ""} running` : ""}${d.result?.finished ? `${d.result.running ? "," : ":"} ${d.result.finished} ran once and finished` : ""}</b><span>${skipped.includes(5) ? "Wait Until Running was off, so only the start was checked. " : ""}Everything it made carries the ${esc(name)} tag.</span></div>`;
        $("#cpGo").textContent = "Show Its Containers";
        $("#cpGo").onclick = () => { $("#cpScrim").classList.remove("on"); CT.stack = name; filterChip(); renderCts(); };
      } else {
        cpBar(last, true, skipped);
        $("#cpTitle").textContent = `${name} Didn't ${edit ? "Redeploy" : "Start"}`; $("#cpSub").textContent = `Stopped at ${CP_STEPS[last]}. The file is kept, so you can fix it and try again.`;
        $("#cpNow").textContent = `Stopped at ${CP_STEPS[last]}`;
        $("#cpResult").className = "cp-result bad";
        $("#cpResult").innerHTML = `${ico("alert")}<div><b>${esc((d.error || "It failed").split(". ")[0])}</b><span>${esc((d.error || "").split(". ").slice(1).join(". "))}</span></div>`;
        $("#cpGo").textContent = "Back To The File";
        $("#cpGo").onclick = () => { cpReset(edit ? `Compose · ${name}` : "Deploy With Compose", edit ? $("#cpSub").textContent : `Checked on ${HOSTNAME()} before anything starts.`); cpStale(); cpCheck(true); };
      }
      loadCts();
    },
    lost: () => { CP.running = false; $("#cpNow").textContent = "Lost touch with the deploy: it may still be running. Check Containers in a moment."; $("#cpCancel").textContent = "Close"; },
  });
}

// ---------- deploys still running (or just finished) can be reopened ----------
// Shows only deploys still running, plus failed ones you haven't opened yet. A deploy that finishes while you're
// on this page says so in a short message; a successful one then leaves the button.
const CP_SEEN = new Set(JSON.parse(sessionStorage.getItem("cp-seen") || "[]"));
const cpSeen = id => { CP_SEEN.add(id); sessionStorage.setItem("cp-seen", JSON.stringify([...CP_SEEN].slice(-50))); };
let CP_WAS = new Set();
async function cpJobsRefresh() {
  const b = $("#cpJobs");
  if (!b || document.body.classList.contains("ro")) return;
  let all = [];
  try { all = ((await api("/api/jobs")).jobs || []).filter(j => j.kind === "compose"); }
  catch { return; }
  for (const j of all) if (j.state !== "running" && CP_WAS.has(j.id)) {
    const nm = j.meta?.name || j.title;
    toast(j.state === "ok" ? `${nm} ${j.meta?.mode === "edit" ? "redeployed" : "deployed"}` : `${nm} didn't ${j.meta?.mode === "edit" ? "redeploy" : "start"}: open it from the button beside Deploy`, j.state === "ok" ? "ok" : "bad");
    if (j.state === "ok") cpSeen(j.id);
  }
  CP_WAS = new Set(all.filter(j => j.state === "running").map(j => j.id));
  const jobs = all.filter(j => j.state === "running" || (j.state !== "ok" && !CP_SEEN.has(j.id) && Date.now() / 1000 - (j.ended || 0) < 3600));
  CP.jobs = jobs;
  if (!jobs.length) { b.hidden = true; if (menu.classList.contains("on") && menu.dataset.for === "cpJobs") closeMenu(); return; }
  b.hidden = false;
  const run = jobs.filter(j => j.state === "running");
  b.classList.toggle("running", !!run.length); b.classList.toggle("bad", !run.length);
  b.innerHTML = run.length ? `<i class="cp-spin"></i><b>${run.length}</b>` : `${ico("alert")}<b>${jobs.length}</b>`;
  const line = j => `${j.meta?.name || j.title}: ${j.state === "running" ? CP_STEPS[j.progress?.step ?? 0] : "didn't start"}`;
  b.dataset.tip = jobs.map(line).join(" · ");
  b.setAttribute("aria-label", run.length ? `${run.length} deploy${run.length > 1 ? "s" : ""} running` : "Deploys that failed");
}
$("#cpJobs")?.addEventListener("click", e => {
  const jobs = CP.jobs || [];
  const show = j => { if (j.state !== "running") { cpSeen(j.id); setTimeout(cpJobsRefresh, 0); } cpShowJob(j.id, j.meta?.name || "", j.meta?.mode === "edit"); };
  if (jobs.length === 1) return show(jobs[0]);
  const html = jobs.map((j, k) => `<button data-v="${k}">${esc(j.meta?.name || j.title)}<kbd>${j.state === "running" ? esc(CP_STEPS[j.progress?.step ?? 0] || "Running") : "Failed"}</kbd></button>`).join("");
  menuAt(e.currentTarget, html, v => show(jobs[+v]));
  menu.dataset.for = "cpJobs";
});
cpJobsRefresh();
setInterval(() => { if (!document.hidden && PP_SHOWN) cpJobsRefresh(); }, 5000);
