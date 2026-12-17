// Click any column heading to sort that table; click again to reverse. Works on every table in the app and in
// App Settings, and keeps the order when a screen redraws its rows. The Processes table sorts itself.
(() => {
  const STATE = new Map();            // table key -> { col, dir }
  const SKIP = "#procTable, [data-nosort]";
  const UNIT = { b: 1, kb: 1e3, mb: 1e6, gb: 1e9, tb: 1e12, kib: 1024, mib: 1048576, gib: 1073741824, tib: 1099511627776 };
  const TIME = { s: 1, sec: 1, m: 60, min: 60, h: 3600, d: 86400, w: 604800 };
  const key = t => t.id || t.closest("[id]")?.id || "";
  const usable = th => th && !th.classList.contains("acts") && !th.querySelector("input") && th.textContent.trim() !== "";

  // A cell's sort value: a data-sort attribute, a size, a duration, a number, or else its text.
  function value(td) {
    if (!td) return "";
    if (td.dataset.sort !== undefined) { const n = parseFloat(td.dataset.sort); return isNaN(n) ? td.dataset.sort.toLowerCase() : n; }
    const t = td.textContent.replace(/\s+/g, " ").trim();
    if (!t || t === "–" || t === "-") return -Infinity;
    let m = t.match(/^(-?[\d.,]+)\s*(B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)\b/i);
    if (m) return parseFloat(m[1].replace(/,/g, "")) * UNIT[m[2].toLowerCase()];
    if (/^\d+(\.\d+)?\s*(s|sec|m|min|h|d|w)\b/i.test(t)) {
      let s = 0; for (const x of t.matchAll(/(\d+(?:\.\d+)?)\s*(sec|min|s|m|h|d|w)\b/gi)) s += parseFloat(x[1]) * TIME[x[2].toLowerCase()];
      return s;
    }
    m = t.match(/^-?[\d,]+(\.\d+)?/);
    if (m && !/^\d+\.\d+\.\d+/.test(t)) return parseFloat(m[0].replace(/,/g, ""));
    return t.toLowerCase();
  }
  const cmp = (a, b) => typeof a === "number" && typeof b === "number" ? a - b
    : typeof a === "number" ? -1 : typeof b === "number" ? 1 : String(a).localeCompare(String(b), undefined, { numeric: true });

  let busy = false;
  function apply(table) {
    const st = STATE.get(key(table)), body = table.tBodies[0];
    if (!st || !body || busy) return;
    const heads = table.tHead ? [...table.tHead.rows[0].cells] : [];
    heads.forEach((th, i) => {
      const a = th.querySelector(".arrow");
      if (i === st.col) { const g = st.dir < 0 ? "▼" : "▲"; if (!a) th.insertAdjacentHTML("beforeend", `<span class="arrow">${g}</span>`); else if (a.textContent !== g) a.textContent = g; }
      else a?.remove();
    });
    const rows = [...body.rows];
    // only plain tables: an empty-state or group row (one cell across the table) leaves the order alone
    if (rows.length < 2 || rows.some(r => r.cells.length !== heads.length)) return;
    const sorted = rows.map((r, i) => ({ r, i, v: value(r.cells[st.col]) }))
      .sort((x, y) => cmp(x.v, y.v) * st.dir || x.i - y.i).map(x => x.r);
    if (sorted.every((r, i) => r === rows[i])) return;
    busy = true; body.append(...sorted); busy = false;
  }

  document.addEventListener("click", e => {
    const th = e.target.closest("thead th");
    if (!th || e.target.closest("input, button, a")) return;
    const table = th.closest("table");
    if (!table || table.matches(SKIP) || !usable(th)) return;
    const k = key(table), col = th.cellIndex, st = STATE.get(k);
    STATE.set(k, { col, dir: st && st.col === col ? -st.dir : 1 });
    apply(table);
  });

  // screens redraw their rows (live updates); put them back in the chosen order
  let queued = new Set();
  new MutationObserver(list => {
    if (busy) return;
    for (const m of list) { const t = m.target.closest?.("table"); if (t && STATE.has(key(t))) queued.add(t); }
    if (queued.size) queueMicrotask(() => { const q = queued; queued = new Set(); q.forEach(apply); });
  }).observe(document.documentElement, { childList: true, subtree: true });

})();
