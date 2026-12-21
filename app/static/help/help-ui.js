// Pi Pilot Help window: topics on the left, the article on the right. Opens at the topic for the screen in use.
(() => {
  const T = window.PP_HELP || [], BY = Object.fromEntries(T.map(t => [t.id, t]));
  const SIZES = window.PP_HELP_SIZES || {};
  // pictures carry this script's version, so the browser keeps them until Pi Pilot is updated
  const V = ((document.currentScript && document.currentScript.src.match(/[?&]v=([\w-]+)/)) || [])[1] || "";
  const pic = n => `/help/img/${n}${V ? `?v=${V}` : ""}`;
  const fetched = new Set();
  const prefetch = names => names.forEach(n => { if (!fetched.has(n)) { fetched.add(n); const im = new Image(); im.decoding = "async"; im.src = pic(n); } });
  const picsOf = t => t ? t.blocks.filter(b => b.img).map(b => b.img) : [];
  // "Pi Pilot" in titles in the logo's two tones
  const brand = h => h.replace(/\bPi Pilot\b/g, '<span class="hbrand">Pi <em>Pilot</em></span>');     // width and height of each picture, so its space is kept before it loads
  const $ = s => document.querySelector(s);
  const esc = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const icon = n => `<svg class="ico"><use href="#i-${n}"/></svg>`;
  // **bold**, `code`, *em*, [[id|text]], [text](https://…): escaped first, then marked up
  const md = s => esc(s)
    .replace(/\[\[([a-z0-9-]+)\|([^\]]+)\]\]/g, (_, id, t) => BY[id] ? `<a href="#" data-help-go="${id}">${t}</a>` : t)
    .replace(/\[([^\]]+)\]\((https:\/\/[^)\s"]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*([^*]+)\*/g, "<em>$1</em>");
  const text = t => [t.title, t.sum, ...t.blocks.flatMap(b => [b.p, b.h, b.tip, b.warn, b.cap, b.code, b.dl?.[2], ...(b.steps || []), ...(b.list || []), ...(b.features || []).flat()])].filter(Boolean).join(" ").toLowerCase();
  const INDEX = Object.fromEntries(T.map(t => [t.id, text(t)]));

  const host = document.createElement("div");
  host.className = "scrim helpscrim"; host.id = "helpScrim";
  host.innerHTML = `<div class="help" role="dialog" aria-modal="true" aria-labelledby="helpTitle">
    <header class="help-top">
      <button class="iconbtn help-menu" id="helpMenu" aria-label="Topics" data-tip="Topics">${icon("list")}</button>
      <h2 id="helpTitle">${icon("help")}<span>Help</span></h2>
      <label class="help-search">${icon("search")}<input id="helpQ" placeholder="Search Help" autocomplete="off" spellcheck="false" aria-label="Search help"></label>
      <button class="iconbtn closex" id="helpClose" aria-label="Close help" data-tip="Close">${icon("x")}</button>
    </header>
    <div class="help-body">
      <nav class="help-nav" id="helpNav" aria-label="Help topics"></nav>
      <article class="help-art" id="helpArt" tabindex="-1"></article>
    </div>
  </div>`;
  document.body.appendChild(host);
  const zoom = document.createElement("div");
  zoom.className = "helpzoom"; zoom.id = "helpZoom"; zoom.innerHTML = `<img alt="">`;
  document.body.appendChild(zoom);

  let cur = null;
  function nav(q = "") {
    const hits = q ? T.filter(t => q.split(/\s+/).every(w => INDEX[t.id].includes(w))) : T;
    const groups = [...new Set(hits.map(t => t.group))];
    $("#helpNav").innerHTML = hits.length ? groups.map(g => `<div class="hg">${esc(g)}</div>` + hits.filter(t => t.group === g).map(t =>
      `<button data-help-go="${t.id}" class="${t.id === cur ? "on" : ""}">${icon(t.icon)}<span>${esc(t.title)}</span></button>`).join("")).join("")
      : `<p class="hnone">Nothing matches “${esc(q)}”.</p>`;
  }
  function block(b) {
    if (b.img) return `<figure><button class="hshot" data-zoom="${esc(pic(b.img))}" aria-label="Show larger"><img src="${esc(pic(b.img))}" alt="${esc(b.cap || "")}"${(SIZES[b.img] ? ` width="${SIZES[b.img][0]}" height="${SIZES[b.img][1]}"` : "")} decoding="async"></button>${b.cap ? `<figcaption>${md(b.cap)}</figcaption>` : ""}</figure>`;
    if (b.features) return `<div class="hfeat c${b.features.length % 3 === 0 ? 3 : 2}">${b.features.map(([ic, t, d]) => `<div>${icon(ic)}<span><b>${esc(t)}</b><small>${md(d)}</small></span></div>`).join("")}</div>`;
    if (b.h) return `<h4>${brand(md(b.h))}</h4>`;
    if (b.p) return `<p>${md(b.p)}</p>`;
    if (b.steps) return `<ol class="hsteps">${b.steps.map(x => `<li>${md(x)}</li>`).join("")}</ol>`;
    if (b.list) return `<ul class="hlist">${b.list.map(x => `<li>${md(x)}</li>`).join("")}</ul>`;
    if (b.tip) return `<div class="hnote tip">${icon("info")}<p>${md(b.tip)}</p></div>`;
    if (b.warn) return `<div class="hnote warn">${icon("alert")}<p>${md(b.warn)}</p></div>`;
    if (b.dl) return `<p><a class="btn hdl" href="${esc(b.dl[0])}" download="${esc(b.dl[1])}">${icon("download")}<span>${esc(b.dl[2])}</span></a></p>`;
    if (b.code) return `<div class="hcode"><pre>${esc(b.code)}</pre><button type="button" class="btn icon" data-help-copy data-tip="Copy" aria-label="Copy">${icon("copy")}</button></div>`;
    return "";
  }
  // bring the current topic into view in the left list, centred, without moving anything else
  function revealNav(smooth = false) {
    setTimeout(() => {
      const nv = $("#helpNav"), b = nv.querySelector("button.on");
      if (!b || !nv.clientHeight) return;
      const top = b.getBoundingClientRect().top - nv.getBoundingClientRect().top + nv.scrollTop;
      if (top < nv.scrollTop + 40 || top + b.offsetHeight > nv.scrollTop + nv.clientHeight - 40)
        nv.scrollTo({ top: Math.max(0, top - (nv.clientHeight - b.offsetHeight) / 2), behavior: smooth ? "smooth" : "auto" });
    }, 0);
  }
  function show(id) {
    const t = BY[id] || T[0]; cur = t.id;
    const i = T.indexOf(t), prev = T[i - 1], next = T[i + 1];
    $("#helpArt").innerHTML = `<div class="hcrumb">${esc(t.group)}</div><h3>${icon(t.icon)}<span>${brand(esc(t.title))}</span></h3><p class="hsum">${md(t.sum)}</p>`
      + t.blocks.map(block).join("")
      + `<footer class="hfoot">${prev ? `<button class="btn" data-help-go="${prev.id}">‹ ${esc(prev.title)}</button>` : "<span></span>"}${next ? `<button class="btn" data-help-go="${next.id}">${esc(next.title)} ›</button>` : ""}</footer>`;
    $("#helpArt").scrollTop = 0;
    picsOf(t).forEach(n => fetched.add(n));
    prefetch([...picsOf(next), ...picsOf(prev)]);       // the next and previous topics are ready before they're opened
    $("#helpNav").querySelectorAll("button").forEach(b => b.classList.toggle("on", b.dataset.helpGo === cur));
    const wasOpen = host.classList.contains("on");
    host.classList.remove("navopen");
    revealNav(wasOpen);
    try { sessionStorage.setItem("pp-help", cur); } catch { /* private */ }
  }

  // which topic fits what is on screen now
  const SEC = { "s-servers": "settings-servers", "s-key": "settings-key", "s-watch": "settings-watch", "s-notify": "settings-notify", "s-mail": "settings-notify", "s-tg": "settings-notify", "s-time": "settings-time", "s-alerts": "settings-alerts", "s-ct": "settings-containers",
    "s-account": "settings-account", "s-users": "settings-users", "s-look": "settings-look", "s-about": "start" };
  function context() {
    if ($("#addScrim")?.classList.contains("on")) return "add-server";
    const pane = document.querySelector("#stage > [data-pane].on");
    if (!pane || pane.dataset.pane === "welcome") return "start";
    if (pane.dataset.pane === "settings") {
      let s = null; try { s = sessionStorage.getItem("pp-sec"); } catch { /* private */ }
      return SEC[s] || "settings-servers";
    }
    const f = pane.tagName === "IFRAME" ? pane : pane.querySelector("iframe");
    try {
      const d = f.contentDocument;
      if (d.querySelector("#tplScrim.on")) return "templates";
      if (d.querySelector("#cpScrim.on")) return "compose";
      if (d.querySelector("#auScrim.on")) return "autoupdate";
      const v = (f.contentWindow.location.hash || "").slice(1);
      return BY[v] ? v : "processes";
    } catch { return "start"; }
  }
  function open(id) {
    $("#helpQ").value = ""; nav();
    show(id || context());
    host.classList.add("on");
    revealNav();
    // then the rest, a few at a time while the browser is idle
    const rest = T.flatMap(picsOf);
    const idle = window.requestIdleCallback || (f => setTimeout(f, 400));
    const more = () => { const left = rest.filter(n => !fetched.has(n)); if (left.length && host.classList.contains("on")) { prefetch(left.slice(0, 4)); idle(more); } };
    idle(more);
    setTimeout(() => $("#helpArt").focus({ preventScroll: true }), 30);
  }
  function close() { host.classList.remove("on", "navopen"); zoom.classList.remove("on"); }
  window.openHelp = open;

  host.addEventListener("click", e => {
    if (e.target === host) return close();
    const g = e.target.closest("[data-help-go]"); if (g) { e.preventDefault(); show(g.dataset.helpGo); return; }
    const z = e.target.closest("[data-zoom]"); if (z) { zoom.querySelector("img").src = z.dataset.zoom; zoom.classList.add("on"); }
    const c = e.target.closest("[data-help-copy]");
    if (c) copyText(c.parentElement.querySelector("pre").textContent).then(ok => toast(ok ? "Copied" : "Couldn't copy: select the text and copy it", ok ? "ok" : "bad"));
  });
  zoom.addEventListener("click", () => zoom.classList.remove("on"));
  $("#helpClose").onclick = close;
  $("#helpMenu").onclick = () => { host.classList.toggle("navopen"); revealNav(); };
  $("#helpQ").addEventListener("input", e => { nav(e.target.value.trim().toLowerCase()); host.classList.add("navopen"); });
  $("#helpQ").addEventListener("keydown", e => { if (e.key === "Enter") { const b = $("#helpNav button"); if (b) show(b.dataset.helpGo); } });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && host.classList.contains("on")) { e.stopPropagation(); zoom.classList.contains("on") ? zoom.classList.remove("on") : close(); }
    if (e.key === "F1") { e.preventDefault(); host.classList.contains("on") ? close() : open(); }
  }, true);
  // F1 pressed inside a server tab
  addEventListener("message", e => { if (e.origin === location.origin && e.data === "pp-help") open(); });
  $("#helpBtn")?.addEventListener("click", () => open());
})();
