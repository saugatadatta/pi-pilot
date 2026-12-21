"use strict";
// Starts the page: device facts, live readings, notifications, badges, terminal sessions, then the screen in the address.
async function refreshBadges() {
  try {
    const d = await api("/api/health");
    const bad = d.checks.filter(c => c.level !== "ok");
    const worst = bad.some(c => c.level === "bad") ? "bad" : "warn";
    setBadge("health", bad.length, bad.length ? worst : null, bad.length ? `${bad.length} things to look at` : "");
    const views = new Map();
    bad.forEach(c => { if (c.view && c.view !== "health") views.set(c.view, c); });
    for (const v of ["firewall", "backup", "storage"]) { const c = views.get(v); setBadge(v, c ? "!" : 0, c ? (c.level === "bad" ? "bad" : "warn") : null, c ? c.title : ""); }
    if (current === "health") renderHealth(d);
  } catch { /* offline banner covers it */ }
  try {
    const u = await api("/api/updates");
    const n = u.packages.length;
    setBadge("updates", n, n ? (u.packages.some(p => p.tag === "Security") ? "warn" : "info") : null, n ? "Updates ready to install" : "");
  } catch { /* */ }
}
(async () => {
  // shown inside a server tab: the band above carries the name, the menus and the account
  if (FRAMED) document.body.classList.add("framed");
  if (!SID) { (FRAMED ? window.top : window).location.href = "/"; return; }
  try { const me = await api("/api/auth/state"); if (me.role === "ro") document.body.classList.add("ro"); window.ME = me; } catch { /* sign-in sends to /login */ }
  if (window.ME?.role === "admin") try { if ((await api("/api/app/settings")).load_times) { LT.on = true; $("#ltB").hidden = false; } } catch { /* stays off */ }
  addEventListener("storage", e => { if (e.key === "pp-theme" && e.newValue) document.documentElement.dataset.theme = e.newValue; });
  prepTables();
  const d = await refreshInfo();
  if (!d) await sleep(1500);
  const want = (location.hash || "").slice(1) || UI.view;
  go(VIEWS[want] ? want : "processes");
  restoreTabs();
  if (FRAMED && window.frameElement && !window.frameElement.classList.contains("on")) window.ppShown(false); else liveStart();
  loadNotes();
  restoreTerms();
  setTimeout(refreshBadges, 1500);
  setInterval(loadNotes, 20000);
  setInterval(() => refreshInfo(), 30000);
  setInterval(refreshBadges, 180000);
  // A dropped live stream is retried by the browser; if the Pi was away, re-read everything once it is back.
  let wasOff = false;
  setInterval(() => { if (!LIVE.ok) wasOff = true; else if (wasOff) { wasOff = false; refreshInfo(true); loadNotes(); if (current) go(current, { reload: true }); } }, 3000);
})();
