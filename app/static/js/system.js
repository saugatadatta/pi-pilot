"use strict";
// Health Check, Hardware, Overclock, Logs, System And Power.

// ===================== health =====================
async function loadHealth() {
  $("#hRun").disabled = true;
  const d = await load($("#checksBad"), () => api("/api/health"));
  $("#hRun").disabled = false;
  if (!d) return;
  renderHealth(d);
}
function renderHealth(d) {
  const bad = d.checks.filter(c => c.level !== "ok"), ok = d.checks.filter(c => c.level === "ok");
  const worst = bad.some(c => c.level === "bad") ? "bad" : bad.length ? "warn" : "ok";
  $("#hMark").className = "mark " + worst; $("#hMark use").setAttribute("href", worst === "ok" ? "#i-check" : "#i-alert");
  $("#hBig").textContent = bad.length ? `${bad.length} Thing${bad.length > 1 ? "s" : ""} To Look At` : "Everything Looks Healthy";
  $("#hText").textContent = `${d.checks.length} checks · up ${fmt.dur(d.uptime)}${d.peak?.temp ? ` · hottest today ${d.peak.temp.toFixed(1)} °C` : ""} · checked ${fmt.hms()}`;
  const row = c => `<div class="check"><span class="${c.level === "bad" ? "bad" : c.level}">${ico(c.level === "ok" ? "check" : "alert")}</span><div><b>${esc(c.title)}</b><p>${esc(c.text)}</p></div>${c.view && c.level !== "ok" ? `<button class="btn sm" data-go="${esc(c.view)}">Review</button>` : "<span></span>"}</div>`;
  $("#checksBad").innerHTML = bad.map(row).join("") || `<p class="empty">Nothing needs attention.</p>`;
  $("#checksOk").innerHTML = ok.map(row).join("");
  $("#hBadN").textContent = bad.length; $("#hOkN").textContent = ok.length;
  setBadge("health", bad.length, bad.length ? worst : null, bad.length ? `${bad.length} things to look at` : "");
}
$("#hRun").onclick = loadHealth;
VIEWS.health = { enter: loadHealth };

// ===================== hardware =====================
const VIRT_NAMES = { microsoft: "Microsoft Hyper-V", kvm: "KVM", qemu: "QEMU", vmware: "VMware", oracle: "VirtualBox", xen: "Xen", amazon: "AWS Nitro", lxc: "LXC", docker: "Docker", podman: "Podman", wsl: "WSL", openvz: "OpenVZ", parallels: "Parallels", bhyve: "bhyve" };
async function loadHw() {
  const d = await load($("#hwBoard"), () => api("/api/hardware")); if (!d) return;
  HWV.d = d;
  $("#hwSub").textContent = `${d.model} · ${d.mem_gb} GB`;
  const thr = thrText(d.throttled), pi = !!INFO.pi;
  // Only rows this server can answer; Raspberry Pi board details only on a Pi.
  $("#hwBoardT").textContent = pi ? "Board" : "System";
  $("#hwBoard").innerHTML = ledger([
    ["Model", esc(d.model)],
    INFO.cpu && INFO.cpu !== d.model ? ["Processor", esc(INFO.cpu)] : null,
    INFO.cores ? ["Cores", esc(INFO.cores)] : null,
    ["Memory", `${d.mem_gb} GB`],
    INFO.virt ? ["Runs On", `${/lxc|docker|podman|wsl|openvz/.test(INFO.virt) ? "Container" : "Virtual Machine"} · ${esc(VIRT_NAMES[INFO.virt] || INFO.virt)}`, "", INFO.vendor ? `Provided by ${INFO.vendor}.` : ""] : null,
    INFO.arch ? ["Architecture", esc(INFO.arch)] : null,
    pi && d.revision ? ["Revision", esc(d.revision)] : null,
    d.serial ? ["Serial", `<span class="mono">${esc(d.serial)}</span>`] : null,
    pi && d.mem_split?.length ? ["Memory Split", esc(d.mem_split.join(" · ")), "", "How memory is shared between the CPU and the graphics chip."] : null,
    pi ? ["Power And Heat", thr[0], thr[1]] : null,
    pi ? ["Cooling", `<button class="btn sm" id="hwCool"></button>`, "", "What is fitted. Used for temperature advice and overclock estimates."] : null,
  ]);
  // Firmware And Boot: what a PC, server or VM reports about its firmware (the Pi has Bootloader Settings instead)
  const dmi = d.dmi || {}, bt = d.boot || {};
  const fw = pi ? [] : [
    dmi.bios_vendor || dmi.bios_version ? ["Firmware", esc([dmi.bios_vendor, dmi.bios_version].filter(Boolean).join(" · "))] : null,
    dmi.bios_date ? ["Firmware Date", esc(dmi.bios_date)] : null,
    dmi.board_vendor && dmi.board_vendor !== dmi.sys_vendor ? ["Platform", esc([dmi.board_vendor, dmi.board_name].filter(Boolean).join(" · "))] : null,
    bt.mode ? ["Boot Mode", bt.mode === "uefi" ? "UEFI" : "Legacy BIOS"] : null,
    bt.secureboot !== undefined && bt.secureboot !== "" ? ["Secure Boot", bt.secureboot === "1" ? "On" : "Off", bt.secureboot === "1" ? "ok" : "", "Secure Boot only starts a signed boot loader and kernel."] : null,
    bt.tpm ? ["TPM", `Version ${esc(bt.tpm)}`, "", "A security chip (or a virtual one) that can hold keys and measure the boot."] : null,
  ].filter(Boolean);
  $("#hwFw").innerHTML = ledger(fw);
  $("#hwFwPanel").hidden = !fw.length;
  $("#hwSplit").classList.toggle("one", !(pi && HAS["rpi-eeprom-update"]) && !fw.length);
  // Cloud Instance: what the provider's metadata service says (Azure, Hetzner)
  const c = d.cloud || {}, spaced = t => String(t).replace(/([a-z])([A-Z])/g, "$1 $2");
  const cl = [
    c.size ? ["Size", esc(c.size.replace(/_/g, " "))] : null,
    c.region ? ["Region", esc(spaced(c.region))] : null,
    c.zone ? ["Zone", esc(c.zone)] : null,
    c.image ? ["Image", esc(c.image)] : null,
    c.disk ? ["System Disk", esc(`${c.disk_gb ? c.disk_gb + " GB · " : ""}${c.disk.replace(/_/g, " ")}`), "", "The disk type the provider gives this machine. Standard LRS is spinning-disk class; Premium is SSD."] : null,
    c.priority && c.priority !== "Regular" ? ["Priority", esc(c.priority), "warn", "Spot machines can be taken back by the provider at short notice."] : null,
    c.id ? ["Instance", `<span class="mono">${esc(c.id)}</span>`] : null,
  ].filter(Boolean);
  $("#hwCloud").innerHTML = ledger(cl);
  $("#hwCloudAside").textContent = c.provider || "";
  $("#hwCloudPanel").hidden = !c.provider;
  // Disks And Network Cards: whole disks and real network interfaces
  const io = [
    ...(d.disks || []).map(k => [`Disk ${k.name}`, esc([fmt.bytes(k.size), k.model && !/^Virtual Disk$/i.test(k.model) ? k.model : INFO.virt ? "Virtual Disk" : "", k.tran ? k.tran.toUpperCase() : ""].filter(Boolean).join(" · "))]),
    ...(d.nics || []).map(n => [`Network ${n.name}`, esc([n.speed ? (n.speed >= 1000 ? `${+(n.speed / 1000).toFixed(1)} Gbit/s` : `${n.speed} Mbit/s`) : "", n.driver, n.state && n.state !== "up" ? fmt.title(n.state) : ""].filter(Boolean).join(" · ")), n.state && n.state !== "up" ? "warn" : ""]),
  ];
  $("#hwIo").innerHTML = ledger(io);
  $("#hwIoPanel").hidden = !io.length;
  $("#hwSplit2").classList.toggle("one", !c.provider || !io.length);
  $("#hwSplit2").hidden = !c.provider && !io.length;
  $("#hwDevAside").textContent = d.devices.some(x => x.bus === "PCI") ? "USB, PCI And Wireless" : "USB And Wireless";
  $("#hwDevPanel").hidden = !d.devices.length;
  if (pi) pick($("#hwCool"), ["None", "Passive Heatsink", "Heatsink And Fan", "Case Fan", "Active Cooler"].map(v => ({ v, label: v })), d.cooling || "None", async v => { if (await act("/api/hardware/cooling", { cooling: v === "None" ? "" : v }, "Saved")) INFO.cooling = v === "None" ? "" : v; });
  const e = d.eeprom || {};
  const order = (e.BOOT_ORDER || "").replace(/^0x/, "");
  const ORD = { 1: "SD Card", 2: "Network", 4: "USB", 6: "NVMe", f: "Restart", e: "Stop" };
  $("#hwBoot").innerHTML = ledger([
    ["Bootloader Version", esc((d.bootloader || [])[0] || "–")],
    ["Boot Order", order ? [...order].reverse().map(c => ORD[c.toLowerCase()] || c).join(" → ") : "Default (SD Card → USB)", "", "Tried left to right."],
    ["Power Off On Shutdown", e.POWER_OFF_ON_HALT === "1" ? "Yes, lowest power" : "No", "", "When on, the Pi uses almost no power after shutting down, but GPIO wake no longer works."],
    ["Network Install", e.NET_INSTALL_AT_POWER_ON === "1" ? "Available" : "Off"],
  ]);
  $("#btnEeprom").disabled = !HAS["rpi-eeprom-config"];
  $("#usbBody").innerHTML = d.devices.map(x => `<tr><td class="name">${esc(x.name)}${x.count > 1 ? ` <span class="muted">× ${x.count}</span>` : ""}<span class="sub mono">${esc(x.id || "")}</span></td><td>${esc(x.kind)}</td><td class="num">${esc(x.speed ? (x.speed >= 5000 ? `USB 3 · ${x.speed / 1000} Gbit/s` : x.speed >= 480 ? `USB 2 · ${x.speed} Mbit/s` : `USB · ${x.speed} Mbit/s`) : x.bus ? (typeof x.bus === "number" ? `Bus ${x.bus}` : x.bus) : "–")}</td><td class="mono muted">${esc(x.driver || "–")}</td></tr>`).join("") || emptyRow(4, "No devices found.");
}
const HWV = { d: null };
$("#btnEeprom").onclick = () => {
  const e = HWV.d?.eeprom || {}, cur = (e.BOOT_ORDER || "0xf41").toLowerCase();
  const opts = [["0xf41", "SD Card, Then USB", "Default. Starts from a card if one is in."], ["0xf14", "USB, Then SD Card", "Starts from the USB drive first: best when the system is on USB."], ["0xf1", "SD Card Only", ""], ["0xf4", "USB Only", ""], ["0xf21", "Network, Then SD Card", "Advanced: needs a network boot server."]];
  dlg({ title: "Bootloader Settings", html: `<p>Saved in the board's EEPROM and used from the next restart.</p><div class="prio">${opts.map(([v, l, s]) => `<label><input type="radio" name="bo" value="${v}" ${cur === v ? "checked" : ""}> ${l}<span class="muted">${esc(s)}</span></label>`).join("")}</div>
    <label class="cklbl" style="margin-top:12px"><input type="checkbox" class="ck" id="pooh" ${e.POWER_OFF_ON_HALT === "1" ? "checked" : ""}> Power off completely on shutdown (lowest standby power)</label>
    <label class="ack"><input type="checkbox" class="ck" data-ack> I understand a wrong boot order can stop the Pi starting until the SD card or drive it expects is plugged in.</label>`,
    ok: "Save Settings", run: async body => {
      const v = $("input[name=bo]:checked", body); if (!v) throw new Error("Pick a boot order");
      const r = await api("/api/hardware/eeprom", { boot_order: v.value, power_off_on_halt: $("#pooh").checked, apply: true });
      toast("Saved: used from the next restart", "ok"); loadHw();
    } });
};
VIEWS.hardware = { enter: loadHw };

// ===================== overclock =====================
const OCV = { d: null, sel: null, job: null, es: null };
const OCP = [
  { id: "stock", name: "Stock", mhz: 1800, ov: 0, desc: "What the Pi 4 ships with." },
  { id: "mild", name: "Mild", mhz: 2000, ov: 6, desc: "About 11% faster. The speed most Pi 4 boards handle." },
  { id: "strong", name: "Strong", mhz: 2147, ov: 8, desc: "About 19% faster. Needs a fan; not every Pi 4 is stable here." },
  { id: "custom", name: "Custom", mhz: 2000, ov: 6, desc: "Set your own speed and voltage step." },
];
const ocNeedOv = mhz => Math.max(0, Math.ceil((mhz - 1800) / 350 * 8));
function ocInfo(o) {
  const base = OCV.d?.baseline_peak || 76.4;
  const peak = base + (o.mhz - 1800) / 100 * 2 + o.ov * 0.3, need = ocNeedOv(o.mhz), gain = (o.mhz / 1800 - 1) * 100;
  const unstable = o.ov < need, beyond = need > 8;
  const cooling = peak <= 79 ? ["Heatsink Is Enough", "ok"] : peak <= 83 ? ["Fan Recommended", "warn"] : ["Fan Required", "bad"];
  const stability = beyond ? ["Beyond What Most Pi 4 Boards Manage", "bad"] : unstable ? [`Likely Unstable: Needs Step ${need} Or More`, "bad"] : o.mhz > 1800 ? ["Should Be Stable, The Test Confirms It", "ok"] : ["Stable", "ok"];
  return { peak, gain, unstable: unstable || beyond, cooling, stability };
}
async function loadOc() {
  const d = await load($("#ocList"), () => api("/api/overclock")); if (!d) return;
  OCV.d = d;
  const cur = d.running.arm_freq || 1800, st = d.state || {}, busy = ["trying", "testing"].includes(st.stage);
  if (!OCV.sel) OCV.sel = (OCP.find(o => o.mhz === cur && o.ov === (d.running.over_voltage || 0)) || (cur === 1800 ? OCP[0] : OCP[3])).id;
  if (OCV.sel === "custom" && !OCV.customSet) { $("#ocMhz").value = cur; $("#ocOv").value = d.running.over_voltage || 0; OCV.customSet = true; }
  $("#ocSub").textContent = d.pi4 ? `${d.model} · running at ${(cur / 1000).toFixed(2)} GHz${d.config.ours ? " · set by Pi Pilot" : d.config.arm_freq ? " · set in config.txt" : " · stock"}` : `${d.model}: overclock presets here are for the Pi 4 only.`;
  $("#ocRestore").disabled = !(d.config.arm_freq || d.config.over_voltage) || busy;
  const hero = busy ? ["warn", st.stage === "trying" ? `Testing ${(st.mhz / 1000).toFixed(2)} GHz: Restarting` : `Testing ${(st.mhz / 1000).toFixed(2)} GHz: Stress Test`, st.stage === "trying" ? "The Pi restarts once on the new speed. This page reconnects by itself and carries on." : "All 4 cores are at full load for 10 minutes. It rolls back by itself on any problem."]
    : st.stage === "rolled_back" ? ["bad", "Last Test Rolled Back", st.reason || "The old settings are back."]
    : st.stage === "kept" ? ["ok", `Running At ${(st.mhz / 1000).toFixed(2)} GHz`, `Passed the 10-minute test${st.peak ? ` with a peak of ${st.peak.toFixed(1)} °C` : ""}.`]
    : cur > 1800 ? ["ok", `Overclocked To ${(cur / 1000).toFixed(2)} GHz`, "Set in config.txt outside Pi Pilot."] : ["ok", "Stock Speed", "Pick a speed below to try it safely: once, with a test, and only kept if it passes."];
  $("#ocMark").className = "mark " + hero[0]; $("#ocBig").textContent = hero[1]; $("#ocText").textContent = hero[2];
  $("#ocHeroBtns").innerHTML = busy && st.stage === "trying" ? `<button class="btn" id="ocCancel">Cancel The Test…</button>` : "";
  $("#ocUv").setAttribute("aria-checked", (d.cfg?.uv_rollback ?? true) !== false);
  $("#ocHist").innerHTML = d.history.length ? `<table><thead><tr><th>When</th><th>What</th><th>Speed</th><th>Result</th></tr></thead><tbody>${d.history.map(h => `<tr><td class="num">${fmt.when(h.at)}</td><td>${esc({ trying: "Trial Started", kept: "Passed, Kept", rolled_back: "Rolled Back", stock: "Stock Restored", cancelled: "Cancelled", uv_rollback: "Under-Voltage Rollback" }[h.event] || h.event)}</td><td class="num">${h.mhz ? h.mhz + " MHz" + (h.ov ? ` · step ${h.ov}` : "") : "–"}</td><td class="${h.event === "kept" ? "ok" : h.event.includes("roll") ? "bad" : "muted"}">${esc(h.reason || (h.peak ? `Peak ${h.peak.toFixed(1)} °C` : ""))}</td></tr>`).join("")}</tbody></table>` : `<p class="empty">No overclock tried yet.</p>`;
  prepTables($("#ocHist"));
  renderOc();
  const j = (await api("/api/jobs").catch(() => ({ jobs: [] }))).jobs.find(x => x.kind === "overclock" && x.state === "running");
  if (j && OCV.job !== j.id) followOc(j.id);
}
function renderOc() {
  const d = OCV.d; if (!d) return;
  const cu = OCP.find(x => x.id === "custom"); cu.mhz = +$("#ocMhz").value; cu.ov = +$("#ocOv").value;
  const cur = d.running.arm_freq || 1800, busy = ["trying", "testing"].includes(d.state?.stage);
  $("#ocList").innerHTML = OCP.map(o => { const f = ocInfo(o), isCur = o.id !== "custom" && o.mhz === cur && o.ov === (d.running.over_voltage || 0); return `<button class="${o.id === OCV.sel ? "on" : ""}" data-oc-pick="${o.id}"><span class="rd"></span>
    <span><b>${o.name}${isCur ? '<span class="tagline ok">Current</span>' : ""}</b><p>${o.desc}</p></span>
    <span class="est">${(o.mhz / 1000).toFixed(2)} GHz<small class="${f.peak > 80 ? "warn" : ""}">about ${f.peak.toFixed(0)} °C at full load</small></span></button>`; }).join("");
  $("#ocCustom").hidden = OCV.sel !== "custom";
  const o = OCP.find(x => x.id === OCV.sel), f = ocInfo(o);
  $("#ocName").textContent = `${o.name} · ${(o.mhz / 1000).toFixed(2)} GHz`;
  $("#ocExpect").innerHTML = `<div><dt>Speed Gain</dt><dd>${f.gain >= 0 ? "+" : ""}${f.gain.toFixed(0)}<span class="unit">%</span></dd></div>
    <div><dt>Voltage Step</dt><dd>${o.ov}<span class="unit">${o.ov ? `+${o.ov * 25} mV` : "stock"}</span></dd></div>
    <div><dt data-tip="Rough estimate from the stock-speed stress test on this Pi.">Peak At Full Load</dt><dd class="${f.peak > 80 ? "warn" : ""}">${f.peak.toFixed(1)}<span class="unit">°C</span></dd></div>
    <div><dt>Slows Down Under Long Full Load</dt><dd class="text ${f.peak > 80 ? "warn" : "ok"}">${f.peak > 80 ? "Yes, Above 80 °C" : "No"}</dd></div>
    <div><dt>Cooling</dt><dd class="text ${f.cooling[1]}">${f.cooling[0]}</dd></div><div><dt>Stability</dt><dd class="text ${f.stability[1]}">${f.stability[0]}</dd></div>`;
  const same = o.mhz === cur && o.ov === (d.running.over_voltage || 0);
  $("#ocApply").disabled = !d.pi4 || busy || same || o.id === "stock";
  $("#ocApply").textContent = o.id === "stock" || same ? "Apply…" : `Apply ${(o.mhz / 1000).toFixed(2)} GHz…`;
  $("#ocMhzV").textContent = `${cu.mhz} MHz`; $("#ocOvV").textContent = `${cu.ov} · +${cu.ov * 25} mV`;
  $$("#ocCustom input[type=range]").forEach(r => r.style.setProperty("--fill", `${(r.value - r.min) / (r.max - r.min) * 100}%`));
}
$("#ocList").addEventListener("click", e => { const b = e.target.closest("[data-oc-pick]"); if (b) { OCV.sel = b.dataset.ocPick; renderOc(); } });
$$("#ocCustom input[type=range]").forEach(r => r.addEventListener("input", renderOc));
$("#ocApply").onclick = () => {
  const o = OCP.find(x => x.id === OCV.sel), f = ocInfo(o);
  dlg({ title: `Overclock To ${(o.mhz / 1000).toFixed(2)} GHz?`, html: `<p>Pi Pilot will change config.txt and restart the Pi into a one-time test boot.</p>
    <div class="cmd">[all]\n+ arm_freq=${o.mhz}${o.ov ? `\n+ over_voltage=${o.ov}` : ""}</div>
    <ul><li>config.txt is backed up first.</li><li>The Pi restarts on the new speed once and is offline for about a minute. Everything it serves is down meanwhile.</li>
    <li>A 10-minute stress test runs, and the old settings come back straight away on a crash, throttling, under-voltage or 85 °C.</li><li>The speed is kept only if the test passes.</li>
    <li>Peak at full load is about ${f.peak.toFixed(0)} °C${f.peak > 80 ? ", above 80 °C, so it will slow down under long full load" : ""}.</li></ul>
    ${f.unstable ? `<p class="bad" style="margin-top:10px"><b>${f.stability[0]}.</b> The Pi may crash during the test and roll back.</p>` : ""}
    <label class="ack"><input type="checkbox" class="ck" data-ack> I understand the Pi may restart more than once, and an unstable speed can crash it and damage files being written at that moment.</label>`,
    ok: "Restart And Test", run: async () => { await api("/api/overclock/apply", { mhz: o.mhz, ov: o.ov }); toast("Restarting into the test boot", "ok"); setTimeout(loadOc, 1500); } });
};
$("#ocRestore").onclick = () => confirmDo("Restore Stock Settings?", "<p>Removes the overclock lines from config.txt. The Pi runs at stock speed from the next restart.</p><ul><li>config.txt is backed up first.</li></ul>", "Restore Stock", "btn primary", async () => { await api("/api/overclock/stock", {}); toast("Stock settings restored: used from the next restart", "ok"); loadOc(); });
$("#ocHeroBtns").addEventListener("click", e => { if (e.target.closest("#ocCancel")) confirmDo("Cancel The Overclock Test?", "<p>Removes the trial settings. If the Pi hasn't restarted yet, it stays on its current speed.</p>", "Cancel Test", "btn primary", async () => { await api("/api/overclock/cancel", {}); toast("Test cancelled", "ok"); loadOc(); }); });
$("#ocUv").onclick = async () => { const on = $("#ocUv").getAttribute("aria-checked") !== "true"; if (await act("/api/overclock/settings", { uv_rollback: on }, on ? "Will roll back on under-voltage" : "Under-voltage rollback off")) $("#ocUv").setAttribute("aria-checked", on); };
function followOc(id) {
  OCV.job = id;
  jobBox($("#ocRun"), id, { title: "Overclock Stress Test", keep: 4, closeable: true,
    pct: p => p.of ? p.secs / p.of * 100 : null,
    status: p => p.of ? `${fmt.dur(p.of - p.secs)} left · ${p.temp?.toFixed(1) ?? "–"} °C now, peak ${p.peak?.toFixed(1) ?? "–"} °C · ${p.mhz || "–"} MHz` : p.stage || "",
    onDone: () => { OCV.job = null; loadOc(); } });
}
onLive(s => {
  if (current !== "overclock") return;
  $("#ocClk").textContent = ((s.mhz || 0) / 1000).toFixed(2); $("#ocTemp").textContent = (s.temp ?? 0).toFixed(1); $("#ocVolt").textContent = s.volt ? s.volt.toFixed(3) : "–";
  const t = thrText(s.thr); $("#ocThr").textContent = t[0]; $("#ocThr").className = "text st " + t[1];
});
VIEWS.overclock = { enter: loadOc };

// ===================== logs =====================
const LG = { src: "journal", warn: false, q: "", es: null, t: null };
function startLog() {
  LG.es?.close();
  const el = $("#sysLog"); el.innerHTML = "";
  const qs = new URLSearchParams({ src: LG.src }); if (LG.warn) qs.set("warn", "1"); if (LG.q) qs.set("grep", LG.q);
  $("#logsSub").textContent = LG.src === "boot" ? "From the previous boot" : `Follows live${LG.warn ? " · warnings and errors only" : ""}${LG.q ? ` · matching “${LG.q}”` : ""}`;
  LG.es = stream("/api/logs?" + qs, { line: l => appendLog(el, l, null, 3000), end: () => { LG.es?.close(); LG.es = null; if (!el.childElementCount) el.innerHTML = `<div class="muted"><span class="t"></span><span>No log lines${LG.q || LG.warn ? " match" : ""}.</span></div>`; } });
}
$$("#logTabs button").forEach(b => b.onclick = () => { $$("#logTabs button").forEach(x => x.classList.toggle("on", x === b)); LG.src = b.dataset.log; startLog(); });
$("#logWarn").onclick = () => { LG.warn = !LG.warn; $("#logWarn").classList.toggle("primary", LG.warn); startLog(); };
$("#logSearch").oninput = e => { clearTimeout(LG.t); LG.t = setTimeout(() => { LG.q = e.target.value.trim(); startLog(); }, 400); };
$("#logExport").onclick = () => { const qs = new URLSearchParams({ src: LG.src }); if (LG.warn) qs.set("warn", "1"); if (LG.q) qs.set("grep", LG.q); location.href = "/api/logs/export?" + qs; };
VIEWS.logs = { enter: startLog, leave: () => { LG.es?.close(); LG.es = null; } };

// ===================== system and power =====================
const SYV = { d: null };
async function loadSys() {
  const d = await load($("#sysRows"), () => api("/api/system")); if (!d) return;
  SYV.d = d; const i = d.info;
  $("#sysSub").textContent = `${i.hostname} · ${i.os} · kernel ${i.kernel} · up ${fmt.dur(Date.now() / 1000 - +i.boot)}`;
  $("#schedText").textContent = d.scheduled ? `Restart scheduled for ${fmt.when(d.scheduled.when)}.` : "Back in about a minute. Everything that starts at boot comes back by itself.";
  $("#btnSched").textContent = d.scheduled ? "Cancel Scheduled Restart…" : "Schedule…";
  $("#btnReboot").textContent = "Restart…"; $("#btnShutdown").textContent = "Shut Down…";
  $("#sysRows").innerHTML = `<div><div><b>Name On The Network</b><p><span class="mono">${esc(d.hostname)}</span> · reachable as ${esc(d.hostname)}.local</p></div><button class="btn sm" id="setHost">Change…</button></div>
    <div><div><b>Time Zone</b><p>${esc(d.tz || "Not set")}${d.ntp ? " · synced with internet time" : ' · <span class="warn">not synced</span>'}</p></div><button class="btn sm" id="setTz"></button></div>
    ${INFO.iface?.startsWith("wl") || LIVE.last?.wifi ? `<div><div><b>Wi-Fi Power Save</b><p>Saves a little power but adds delay to every reply. Off is better for a server.</p></div>${sw(d.powersave, 'id="setPs" aria-label="Wi-Fi power save"')}</div>` : ""}
    <div><div><b>Keep Logs Across Restarts</b><p>Saves the system log on the drive (up to 200 MB), so you can see what happened before a crash or restart.</p></div>${sw(d.persistent_logs, 'id="setLogs" aria-label="Keep logs"')}</div>`;
  $("#cfgPre").textContent = d.config || "";
  $("#cfgPanel").hidden = !(d.config || "").trim();   // only Raspberry Pi has /boot/firmware/config.txt
  renderDetected();
  $("#setHost").onclick = () => dlg({ title: "Change The Server's Name", html: `<p>Used on your network, for example <span class="mono">name.local</span>. Letters, numbers and dashes.</p><input class="search wide mono" id="hostIn" value="${esc(d.hostname)}"><ul><li>Open SSH sessions keep working. Some programs show the new name only after a restart.</li></ul>`, ok: "Change Name", run: async () => { await api("/api/system/settings", { key: "hostname", value: $("#hostIn").value.trim() }); toast("Name changed", "ok"); refreshInfo(true); loadSys(); } });
  api("/api/system/timezones").then(z => pick($("#setTz"), z.zones.map(v => ({ v, label: v })), d.tz, v => confirmDo(`Change Time Zone To ${v}?`, "<p>Times in logs and schedules use the new zone from now on. Cron jobs run at their times in the new zone.</p>", "Change", "btn primary", async () => { await api("/api/system/settings", { key: "tz", value: v }); toast("Time zone changed", "ok"); loadSys(); clockLoad(); }).then(ok => { if (!ok) loadSys(); }), { search: true })).catch(() => { $("#setTz").textContent = d.tz; });
  $("#setPs")?.addEventListener("click", async e => { const on = e.currentTarget.getAttribute("aria-checked") !== "true"; if (await act("/api/system/settings", { key: "powersave", value: on }, `Wi-Fi power save ${on ? "on" : "off"}`)) loadSys(); });
  $("#setLogs").onclick = () => { const on = !d.persistent_logs; confirmDo(on ? "Keep Logs Across Restarts?" : "Stop Keeping Logs On The Drive?", on ? "<p>The system log is saved in /var/log/journal, using up to 200 MB of the drive.</p>" : "<p>Logs are kept in memory only and lost at every restart. Saved logs are deleted.</p>", on ? "Turn On" : "Turn Off", "btn primary", async () => { await api("/api/system/settings", { key: "persistent_logs", value: on }); toast("Saved", "ok"); loadSys(); }); };
}
function renderDetected() {
  const i = INFO, h = HAS;
  // Only what this server actually has; anything missing is simply left out.
  const rows = [
    h.docker && ["Docker Engine", [`${i.docker} · ${i.docker_active === "active" ? "Running" : "Stopped"}`, i.docker_active === "active" ? "ok" : "warn"], "Containers, Docker networks, published ports and image clean-up"],
    h.vcgencmd && ["Raspberry Pi Firmware Tools", ["vcgencmd", "ok"], "Temperature, throttling, voltages and Overclock"],
    h["rpi-eeprom-update"] && ["Raspberry Pi Bootloader", ["rpi-eeprom", "ok"], "Bootloader settings and firmware updates"],
    i.nm && ["NetworkManager", [`${i.nm} · ${i.nm_active === "active" ? "Running" : "Stopped"}`, "ok"], "Network details and Wi-Fi settings"],
    (h.ufw || h.nft) && ["Firewall Tool", [h.ufw ? "ufw" : "nftables", "ok"], h.ufw ? "ufw is installed; Pi Pilot's basic firewall works alongside it" : "The basic firewall uses nftables directly"],
    h.smartctl && ["Drive Health Tool", ["smartctl", "ok"], "Installed on this server. Pi Pilot doesn't read drive health yet."],
    h["unattended-upgrade"] && ["Automatic Updates", ["unattended-upgrades", "ok"], "Nightly security fixes, set in Updates"],
  ].filter(Boolean);
  $("#detected").innerHTML = !rows.length ? `<p class="empty">No extra tools found. The core screens work on any Linux server.</p>` : rows.map(r => `<div><div><b>${r[0]}</b><p>${esc(r[2])}</p></div><span class="found ${r[1][1]}">${esc(r[1][0])}</span></div>`).join("");
}
$("#btnReboot").onclick = () => confirmDo(`Restart ${INFO.hostname || "The Server"}?`, "<p>The server restarts now and is back in about a minute.</p><ul><li>Anything served from the server is down while it restarts.</li><li>Pi Pilot reconnects by itself.</li></ul>", "Restart", "btn primary", async () => { await api("/api/system/power", { action: "reboot" }); setOnline(false, "The server is restarting. Reconnecting when it's back…"); });
$("#btnShutdown").onclick = () => dlg({ title: `Shut Down ${INFO.hostname || "The Server"}?`, html: "<p>The server powers off and can't be turned back on from here.</p><ul><li>Unplug and replug the power to start it again.</li><li>This page stops working until then.</li></ul><label class=\"ack\"><input type=\"checkbox\" class=\"ck\" data-ack> I can reach the server's power plug.</label>", ok: "Shut Down", cls: "btn solid-danger", run: async () => { await api("/api/system/power", { action: "shutdown" }); setOnline(false, "The server is shutting down. Unplug and replug it to start it again."); } });
$("#btnSched").onclick = () => {
  if (SYV.d?.scheduled) return confirmDo("Cancel The Scheduled Restart?", `<p>The restart set for ${fmt.when(SYV.d.scheduled.when)} won't happen.</p>`, "Cancel Restart", "btn primary", async () => { await api("/api/system/power", { action: "cancel" }); toast("Scheduled restart cancelled", "ok"); loadSys(); });
  dlg({ title: "Schedule A Restart", html: `<p>Restart once, later. For a regular restart, add a Scheduled Task instead.</p><div class="field"><span>When</span><div class="frow"><button class="btn" id="schWhen"></button></div></div><ul><li>Signed-in users get a warning a few minutes before.</li></ul>`, ok: "Schedule", run: async () => {
    const r = await api("/api/system/power", { action: "schedule", at: SCH.value }); toast(r.msg || "Restart scheduled", "ok"); loadSys();
  } });
  const SCH = pick($("#schWhen"), [["+15", "In 15 Minutes"], ["+60", "In 1 Hour"], ["02:00", "Tonight 02:00"], ["03:00", "Tonight 03:00"], ["04:00", "Tonight 04:00"], ["05:00", "Tonight 05:00"]].map(([v, label]) => ({ v, label })), "03:00", () => {});
};
VIEWS.system = { enter: loadSys };
