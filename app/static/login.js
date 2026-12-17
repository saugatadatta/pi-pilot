"use strict";
// Sign-in: password, then the authenticator code. First sign-ins also choose a password and set up the app.
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const FLOWS = {
  first: [["first", "Account"], ["totp", "Set Up"], ["recovery", "Recovery Codes"]],
  normal: [["password", "Password"], ["code", "Code"]],
  newuser: [["password", "Password"], ["change", "New Password"], ["totp", "Set Up"], ["recovery", "Recovery Codes"]],
};
let flow = "normal", who = "";

async function call(path, body) {
  const r = await fetch(path, { method: body === undefined ? "GET" : "POST", credentials: "same-origin",
    headers: { "X-PiPilot": "1", "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  let d = {};
  try { d = await r.json(); } catch { /* empty */ }
  if (!r.ok) { const e = new Error(d.error || `Something went wrong (${r.status})`); e.status = r.status; throw e; }
  return d;
}

function show(step) {
  const steps = FLOWS[flow];
  const at = steps.findIndex(([k]) => k === (step === "recoveryuse" ? "code" : step));
  $("#ssteps").style.gridTemplateColumns = `repeat(${steps.length}, 1fr)`;
  $("#ssteps").innerHTML = steps.map(([, label], i) => `<li class="${i === at ? "on" : i < at ? "done" : ""}">${i + 1}  ${label}</li>`).join("");
  $$("form[data-sp]").forEach(f => f.classList.toggle("on", f.dataset.sp === step));
  $$("form[data-sp] .err").forEach(e => (e.hidden = true));
  const f = $(`form[data-sp="${step}"]`);
  setTimeout(() => { const i = $("input:not([type=checkbox])", f); if (i) i.focus(); }, 30);
  if (step === "totp") startTotp();
  if (step === "code") { $("#codeFor").textContent = `Pi Pilot · ${who || "you"}`; clearOtp("#otpCode"); }
}
function fail(form, e) { const p = $(".err", form); p.textContent = e.message; p.hidden = false; }
function busy(form, on) { const b = $("button.primary", form); b.disabled = on; if (on) { b.dataset.l = b.textContent; b.textContent = "Working…"; } else if (b.dataset.l) b.textContent = b.dataset.l; }
function after(stage) {
  if (stage === "full") { location.href = "/"; return; }
  if (stage === "change") flow = "newuser";
  show(stage === "setup" ? "totp" : stage);
}

// ---------- six code boxes ----------
function otpBoxes(sel, onFull) {
  const box = $(sel);
  box.innerHTML = `${'<input inputmode="numeric" autocomplete="one-time-code">'}${'<input inputmode="numeric" autocomplete="off">'.repeat(2)}<i></i>${'<input inputmode="numeric" autocomplete="off">'.repeat(3)}`;
  const ins = $$("input", box);
  ins.forEach((inp, i) => {
    inp.addEventListener("input", () => { const d = inp.value.replace(/\D/g, ""); if (d.length > 1) { const at = d.length >= ins.length ? 0 : i; [...d.slice(0, ins.length - at)].forEach((c, j) => (ins[at + j].value = c)); (ins[Math.min(at + d.length, ins.length - 1)]).focus(); } else { inp.value = d; if (d && ins[i + 1]) ins[i + 1].focus(); } if (ins.every(x => x.value)) onFull(); });
    inp.addEventListener("keydown", e => { if (e.key === "Backspace" && !inp.value && ins[i - 1]) ins[i - 1].focus(); });
    inp.addEventListener("paste", e => { e.preventDefault(); const d = (e.clipboardData.getData("text") || "").replace(/\D/g, "").slice(0, 6); ins.forEach((x, j) => (x.value = d[j] || "")); ins[Math.min(d.length, ins.length - 1)].focus(); if (d.length === 6) onFull(); });
  });
}
const otpVal = sel => $$(`${sel} input`).map(i => i.value).join("");
function clearOtp(sel) { $$(`${sel} input`).forEach(i => (i.value = "")); }
otpBoxes("#otpCode", () => $('form[data-sp="code"]').requestSubmit());
otpBoxes("#otpSetup", () => $('form[data-sp="totp"]').requestSubmit());

// the ring shows how long the current code has left
setInterval(() => { const left = 30 - Math.floor(Date.now() / 1000) % 30; $("#ring").style.setProperty("--p", left / 30); $("#ringText").textContent = `New code in ${left} s`; }, 500);

// ---------- forms ----------
const on = (step, fn) => $(`form[data-sp="${step}"]`).addEventListener("submit", async e => {
  e.preventDefault(); const f = e.currentTarget;
  if ($("button.primary", f).disabled) return;
  busy(f, true);
  try { await fn(f, Object.fromEntries(new FormData(f))); } catch (err) { fail(f, err); } finally { busy(f, false); }
});
on("first", async (f, v) => {
  if (v.password !== v.again) throw new Error("The two passwords don't match.");
  const d = await call("/api/auth/setup", { code: v.code, user: v.user, password: v.password });
  who = v.user.trim().toLowerCase(); after(d.stage);
});
on("password", async (f, v) => {
  const d = await call("/api/auth/login", { user: v.user, password: v.password });
  who = v.user.trim().toLowerCase(); flow = (d.stage === "change" || d.stage === "setup") ? "newuser" : "normal"; after(d.stage);
});
on("change", async (f, v) => {
  if (v.password !== v.again) throw new Error("The two passwords don't match.");
  const d = await call("/api/auth/first-password", { password: v.password }); after(d.stage);
});
async function startTotp() {
  $("#qr").innerHTML = ""; $("#secret").textContent = "…"; clearOtp("#otpSetup");
  // Read Only users may skip two-step sign-in; admins can't
  call("/api/auth/state").then(st => {
    const ro = st.role === "ro";
    $("[data-skip2fa]").hidden = !ro;
    $("#totpLead").textContent = ro ? "Optional for Read Only users, and safer with it. Scan this with an authenticator app, such as Microsoft Authenticator, Google Authenticator or 2FAS, or skip it for now."
      : "Required for every Pi Pilot admin. Scan this with an authenticator app, such as Microsoft Authenticator, Google Authenticator or 2FAS.";
  }).catch(() => {});
  try { const d = await call("/api/auth/totp/new", {}); $("#qr").innerHTML = d.qr; $("#secret").textContent = d.secret; $("#acct").textContent = d.account; }
  catch (e) { fail($('form[data-sp="totp"]'), e); }
}
on("totp", async () => {
  const code = otpVal("#otpSetup"); if (code.length !== 6) throw new Error("Enter the 6-digit code the app shows.");
  try {
    const d = await call("/api/auth/totp/verify", { code });
    if (d.recovery) { $("#rcodes").innerHTML = d.recovery.map(c => `<code>${c}</code>`).join(""); show("recovery"); } else location.href = "/";
  } catch (e) { clearOtp("#otpSetup"); $("#otpSetup input").focus(); throw e; }
});
on("code", async () => {
  const code = otpVal("#otpCode"); if (code.length !== 6) throw new Error("Enter all 6 digits.");
  try { await call("/api/auth/code", { code }); location.href = "/"; }
  catch (e) { clearOtp("#otpCode"); $("#otpCode input").focus(); throw e; }
});
on("recoveryuse", async (f, v) => { await call("/api/auth/recovery", { code: v.code }); location.href = "/"; });
on("recovery", async () => { location.href = "/"; });

// recovery codes: copy, download, acknowledge
const codesText = () => "Pi Pilot recovery codes for " + who + "\nEach works once.\n\n" + $$("#rcodes code").map(c => c.textContent).join("\n") + "\n";
// Copy: the clipboard API only exists on https or localhost; on a plain http home address use a hidden text box.
async function copyText(t) {
  try { if (window.isSecureContext && navigator.clipboard) { await navigator.clipboard.writeText(t); return true; } } catch { /* fall back */ }
  const ta = document.createElement("textarea"); ta.value = t; ta.setAttribute("readonly", "");
  ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0"; document.body.append(ta); ta.select();
  let ok = false; try { ok = document.execCommand("copy"); } catch { /* blocked */ } ta.remove(); return ok;
}
$("#rcCopy").addEventListener("click", async () => {
  const ok = await copyText(codesText()), l = $("#rcCopy").lastChild;
  l.textContent = ok ? "Copied" : "Copy Failed: Use Download"; setTimeout(() => (l.textContent = "Copy All"), 2500);
});
$("#rcSave").addEventListener("click", () => {
  const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([codesText()], { type: "text/plain" }));
  a.download = `pi-pilot-recovery-${who}.txt`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
});
$("#rcAck").addEventListener("change", e => { $("#rcDone").disabled = !e.target.checked; });

document.addEventListener("click", async e => {
  const g = e.target.closest("[data-go]"); if (g) { show(g.dataset.go); return; }
  if (e.target.closest("[data-skip2fa]")) {
    try { await call("/api/auth/totp/skip", {}); location.href = "/"; } catch (err) { fail($('form[data-sp="totp"]'), err); }
    return;
  }
  if (e.target.closest("[data-restart]")) { await call("/api/auth/logout", {}).catch(() => {}); flow = "normal"; show("password"); }
});

// ---------- where to start ----------
(async () => {
  let s = {};
  try { s = await call("/api/auth/state"); } catch { /* shown as sign-in */ }
  who = s.user || "";
  if (s.stage === "full") { location.href = "/"; return; }
  if (!s.configured) { flow = "first"; show("first"); return; }
  if (s.stage === "change") { flow = "newuser"; show("change"); return; }
  if (s.stage === "setup") { flow = "newuser"; show("totp"); return; }
  if (s.stage === "code") { flow = "normal"; show("code"); return; }
  show("password");
})();
