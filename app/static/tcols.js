// Drag a column heading's right edge to make that column wider or narrower; double-click the edge to fit the
// column to its contents. Widths are remembered per table in this browser. Right-click a heading for
// Reset Columns. Desktop and tablet only: on phones tables turn into cards and have no columns to size.
(() => {
  const EDGE = 6, MIN = 48, STORE = "pp-cols:";
  const narrow = matchMedia("(max-width: 700px)");
  const key = t => t.id || t.closest("[id]")?.id || "";
  const heads = t => (t.tHead && t.tHead.rows[0]) ? [...t.tHead.rows[0].cells] : [];

  function saved(t) { try { return JSON.parse(localStorage.getItem(STORE + key(t)) || "null"); } catch { return null; } }
  function save(t) {
    const h = heads(t);
    const w = h.slice(0, -1).map(th => Math.round(th.getBoundingClientRect().width));
    try { localStorage.setItem(STORE + key(t), JSON.stringify({ n: h.length, w })); } catch {}
  }

  // Fixed layout: every column but the last gets its width; the last takes what is left of the panel,
  // and the table scrolls sideways once the columns add up to more than the panel.
  function fix(t, widths) {
    const h = heads(t);
    h.forEach((th, i) => { th.style.width = i < h.length - 1 ? widths[i] + "px" : ""; });
    t.classList.add("tcw");
    roomForLast(t, widths);
  }
  // what a cell's contents really take, padding included (not its current width, which may be wider)
  function contentWidth(c) {
    const r = document.createRange(); r.selectNodeContents(c);
    const cs = getComputedStyle(c);
    return Math.ceil(r.getBoundingClientRect().width + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight)) + 2;
  }
  // the last column keeps room for what it holds (often a row of buttons)
  function roomForLast(t, widths) {
    const h = heads(t), li = h.length - 1;
    let need = MIN;
    for (const row of t.rows) { const c = row.cells[li]; if (c && row.cells.length === h.length) need = Math.max(need, contentWidth(c)); }
    const mw = widths.reduce((a, b) => a + b, 0) + need + "px";
    if (t.style.minWidth !== mw) t.style.minWidth = mw;
  }
  function unfix(t) {
    heads(t).forEach(th => (th.style.width = ""));
    t.style.minWidth = ""; t.classList.remove("tcw");
  }
  function restore(t) {
    if (!key(t) || narrow.matches) return;
    const s = saved(t), h = heads(t);
    if (!s || s.n !== h.length) return;
    // already sized: only the room the last column needs can have changed (its rows redraw live)
    if (t.classList.contains("tcw") && h[0]?.style.width) { roomForLast(t, s.w); return; }
    fix(t, s.w);
  }
  const restoreAll = () => document.querySelectorAll("table").forEach(t => narrow.matches ? unfix(t) : restore(t));

  // which column edge (if any) the pointer is on: the right edge of any heading but the last
  function edgeAt(e) {
    const th = e.target.closest?.("thead th");
    if (!th || narrow.matches) return null;
    const t = th.closest("table"), h = heads(t);
    if (!key(t) || th.cellIndex >= h.length - 1) return null;
    const r = th.getBoundingClientRect();
    return r.right - e.clientX <= EDGE && e.clientX <= r.right + 1 ? { t, th, i: th.cellIndex } : null;
  }

  let drag = null, hot = null;
  document.addEventListener("pointermove", e => {
    if (drag) {
      const w = Math.max(MIN, Math.round(drag.w0 + e.clientX - drag.x0));
      drag.widths[drag.i] = w; fix(drag.t, drag.widths);
      return;
    }
    const ed = edgeAt(e), th = ed?.th || null;
    if (th !== hot) { hot?.classList.remove("cedge"); th?.classList.add("cedge"); hot = th; }
  });
  document.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    const ed = edgeAt(e); if (!ed) return;
    e.preventDefault();
    const h = heads(ed.t);
    const widths = h.slice(0, -1).map(th => Math.round(th.getBoundingClientRect().width));
    drag = { ...ed, widths, x0: e.clientX, w0: widths[ed.i] };
    fix(ed.t, widths);
    document.documentElement.classList.add("cdrag");
    ed.th.setPointerCapture?.(e.pointerId);
  });
  const end = () => {
    if (!drag) return;
    save(drag.t); drag = null;
    document.documentElement.classList.remove("cdrag");
  };
  document.addEventListener("pointerup", end);
  document.addEventListener("pointercancel", end);

  // A click on an edge must not also sort the table (sorting listens for clicks further down).
  addEventListener("click", e => { if (edgeAt(e)) { e.stopPropagation(); e.preventDefault(); } }, true);

  // double-click an edge: fit the column to its widest cell
  addEventListener("dblclick", e => {
    const ed = edgeAt(e); if (!ed) return;
    e.stopPropagation(); e.preventDefault();
    const { t, i } = ed, h = heads(t);
    const widths = h.slice(0, -1).map(th => Math.round(th.getBoundingClientRect().width));
    let need = MIN;
    for (const row of t.rows) {
      const c = row.cells[i];
      if (!c || row.cells.length !== h.length) continue;
      need = Math.max(need, contentWidth(c));
    }
    widths[i] = Math.min(need, 900);
    fix(t, widths); save(t);
  }, true);

  // right-click a heading: Reset Columns
  let pop = null;
  const closePop = () => { pop?.remove(); pop = null; };
  addEventListener("contextmenu", e => {
    const th = e.target.closest?.("thead th"); closePop();
    if (!th || narrow.matches) return;
    const t = th.closest("table"); if (!key(t)) return;
    e.preventDefault();
    pop = document.createElement("div");
    pop.className = "menu on tcmenu";
    pop.innerHTML = `<button type="button" ${saved(t) ? "" : "disabled"}><span>Reset Columns</span></button>`;
    document.body.append(pop);
    pop.style.left = Math.max(8, Math.min(e.clientX, innerWidth - pop.offsetWidth - 8)) + "px";
    pop.style.top = Math.max(8, Math.min(e.clientY, innerHeight - pop.offsetHeight - 8)) + "px";
    pop.querySelector("button").addEventListener("click", () => {
      try { localStorage.removeItem(STORE + key(t)); } catch {}
      unfix(t); closePop();
    });
  }, true);
  addEventListener("pointerdown", e => { if (pop && !pop.contains(e.target)) closePop(); }, true);
  addEventListener("keydown", e => { if (e.key === "Escape") closePop(); });
  addEventListener("blur", closePop);

  // tables that appear or redraw their headings get their saved widths back
  let queued = false;
  new MutationObserver(() => {
    if (queued || drag) return; queued = true;
    requestAnimationFrame(() => { queued = false; restoreAll(); });
  }).observe(document.documentElement, { childList: true, subtree: true });
  narrow.addEventListener("change", restoreAll);
  restoreAll();
})();
