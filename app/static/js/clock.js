// The server's own clock in the header: its time and zone, ticking every second, so schedules make sense.
const CLOCK = { skew: 0, tz: "", z: "", abbr: "", ntp: true, ok: false, by: "server", pp: null };
const offTxt = z => z ? `UTC${z.slice(0, 3)}:${z.slice(3)}` : "";
function clockFmt(epochMs, tz, z, secs = true) {
  const o = { hour: "2-digit", minute: "2-digit", hour12: false, ...(secs ? { second: "2-digit" } : {}) };
  try { if (tz) return new Intl.DateTimeFormat("en-GB", { ...o, timeZone: tz }).format(epochMs); } catch { /* not a zone the browser knows */ }
  const m = /^([+-])(\d\d)(\d\d)$/.exec(z || "+0000"), off = m ? (m[1] === "-" ? -1 : 1) * (+m[2] * 60 + +m[3]) : 0;
  return new Intl.DateTimeFormat("en-GB", { ...o, timeZone: "UTC" }).format(epochMs + off * 60000);
}
async function clockLoad() {
  try {
    const t0 = Date.now(), d = await api("/api/clock"), rtt = Date.now() - t0;
    Object.assign(CLOCK, { skew: d.epoch * 1000 - (t0 + rtt / 2), tz: d.tz, z: d.z, abbr: d.abbr, ntp: d.ntp, ok: true, name: d.name, by: d.by || "server", pp: d.pp || null });
    clockTick();
    document.dispatchEvent(new Event("pp-clock"));     // screens showing schedule times redraw them
  } catch { /* the badge keeps its last time */ }
}
function clockTick() {
  if (!CLOCK.ok) return;
  const now = Date.now() + CLOCK.skew, off = Math.abs(CLOCK.skew) > 90000;
  $("#clockT").textContent = clockFmt(now, CLOCK.tz, CLOCK.z, innerWidth > 700);
  $("#clockZ").textContent = CLOCK.abbr && /^[A-Za-z]{2,6}$/.test(CLOCK.abbr) ? CLOCK.abbr : offTxt(CLOCK.z);
  const b = $("#clockB"); b.classList.toggle("warn", off || !CLOCK.ntp);
  b.dataset.tip = `${CLOCK.name || "This server"}'s clock · ${CLOCK.tz || "time zone not set"}, ${offTxt(CLOCK.z)}`
    + (off ? ` · ${Math.round(Math.abs(CLOCK.skew) / 60000)} min ${CLOCK.skew > 0 ? "ahead of" : "behind"} this device`
      : CLOCK.ntp ? " · in sync with internet time" : " · not synced with internet time")
    + ". Schedules for this server run by this clock.";
}
// the clock schedules on this server go by: its own (default) or Pi Pilot's, as set in App Settings → Time
const schedClock = () => CLOCK.by === "pp" && CLOCK.pp ? CLOCK.pp : CLOCK;
const schedZone = () => { const c = schedClock(); return c.abbr && /^[A-Za-z]{2,6}$/.test(c.abbr) ? c.abbr : offTxt(c.z); };
// "now" on that clock, as a Date whose local fields read as that clock's wall time (for next-run arithmetic)
function schedWall() {
  const c = schedClock(), ms = Date.now() + CLOCK.skew;
  if (!CLOCK.ok) return new Date();
  let p;
  try { p = new Intl.DateTimeFormat("en-GB", { timeZone: c.tz || "UTC", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(c.tz ? ms : ms + (() => { const m = /^([+-])(\d\d)(\d\d)$/.exec(c.z || "+0000"); return m ? (m[1] === "-" ? -1 : 1) * (+m[2] * 60 + +m[3]) * 60000 : 0; })()); }
  catch { return new Date(); }
  const g = t => +p.find(x => x.type === t).value;
  return new Date(g("year"), g("month") - 1, g("day"), g("hour"), g("minute"), g("second"));
}
const zoneTag = () => CLOCK.ok ? `<span class="zonetag" data-tip="${esc(CLOCK.by === "pp" ? "Pi Pilot's clock" : `${CLOCK.name || "This server"}'s clock`)}: schedules go by it">${esc(schedZone())}</span>` : "";
clockLoad(); setInterval(clockTick, 1000); setInterval(clockLoad, 2 * 60000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) clockLoad(); });
