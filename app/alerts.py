"""Optional alerts, one server at a time, written so they never flood anyone:

  security  the server's own automatic security updates installed something (read from apt's history log)
  weekly    once a week: pending OS updates, restart needed, container updates; skipped when there's nothing to say
  problems  a health check stays red for 10 minutes, and again once it's fixed; one message per problem,
            problems found together go together, and at most one message every 30 minutes per server

Where each goes (email, Telegram) and for which servers is set in notifier.py.
"""
import asyncio
import datetime as dt
import html
import logging
import re
import time

import mailer
import notifier
from ctx import current
from host import host
from jobs import store

log = logging.getLogger("pipilot")
PROBLEM_WAIT = 10 * 60      # a problem must last this long before anyone hears about it
PROBLEM_GAP = 30 * 60       # at most one problem message per server this often
SEC_EVERY = 15 * 60
esc = notifier.esc
C = mailer.C


# ---------------- one shared email look ----------------
def _email(server, kicker, title, sub, rows_html, accent=C["accent"]):
    link = mailer.settings().get("link", "") or ""
    button = (f'<tr><td style="padding:8px 28px 24px"><a href="{html.escape(link)}" style="display:inline-block;padding:11px 18px;background:{C["ink"]};'
              f'color:#ffffff;font:600 14px/1 Segoe UI,Arial,sans-serif;text-decoration:none">Open Pi Pilot</a></td></tr>') if link.startswith(("http://", "https://")) else ""
    return f'''<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head>
<body style="margin:0;padding:0;background:{C["bg"]}"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{C["bg"]}"><tr><td align="center" style="padding:28px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#ffffff;border:1px solid {C["line"]}">
<tr><td style="padding:26px 28px;background:{accent}">
<div style="font:700 12px/1.4 Segoe UI,Arial,sans-serif;letter-spacing:.08em;color:#ffffffcc;text-transform:uppercase">Pi Pilot · {esc(kicker)}</div>
<div style="font:700 24px/1.3 Segoe UI,Arial,sans-serif;color:#ffffff;margin-top:6px">{esc(title)}</div>
<div style="font:13px/1.5 Segoe UI,Arial,sans-serif;color:#ffffffd9;margin-top:6px">{esc(sub)}</div></td></tr>
<tr><td style="padding:18px 28px 8px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">{rows_html}</table></td></tr>
{button}
<tr><td style="padding:16px 28px;border-top:1px solid {C["line"]};background:#f8fafc;font:12px/1.6 Segoe UI,Arial,sans-serif;color:{C["muted"]}">
Sent by Pi Pilot for {esc(server)}. Choose which alerts you get, and where, under App Settings → Alerts.</td></tr>
</table></td></tr></table></body></html>'''


def _row(name, detail, pill=None, tone="muted"):
    p = (f'<span style="display:inline-block;white-space:nowrap;padding:3px 9px;font:600 12px/1.4 Segoe UI,Arial,sans-serif;'
         f'color:{C[tone]};background:{C[tone]}1a">{esc(pill)}</span>') if pill else ""
    return (f'<tr><td style="padding:12px 0;border-bottom:1px solid {C["line"]};vertical-align:top">'
            f'<div style="font:600 15px/1.3 Segoe UI,Arial,sans-serif;color:{C["ink"]}">{esc(name)}</div>'
            f'<div style="font:13px/1.5 Segoe UI,Arial,sans-serif;color:{C["muted"]};margin-top:3px">{detail}</div></td>'
            f'<td style="padding:12px 0;border-bottom:1px solid {C["line"]};vertical-align:top;text-align:right;white-space:nowrap">{p}</td></tr>')


def _head(text):
    return (f'<tr><td colspan="2" style="padding:16px 0 4px;font:700 12px/1.4 Segoe UI,Arial,sans-serif;letter-spacing:.06em;'
            f'color:{C["muted"]};text-transform:uppercase">{esc(text)}</td></tr>')


def _now():
    d = dt.datetime.now()
    return d.strftime("%H:%M on %A ") + str(d.day) + d.strftime(" %B")


async def _send(kind, title_line, kicker, title, sub, rows_html, tg_lines, accent=C["accent"]):
    srv = current()
    body = _email(srv.name, kicker, title, sub, rows_html, accent)
    text = re.sub(r"<[^>]+>", "", "\n".join(tg_lines)).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    tg = f"<b>{esc(title)}</b>\n" + "\n".join(tg_lines) + notifier.tg_link()
    notes = await notifier.deliver(kind, srv.id, email=(f"Pi Pilot · {title_line}", body, f"{title}\n{sub}\n\n{text}"), tg=tg)
    for n in notes:
        (log.warning if n[1] == "bad" else log.info)("%s: %s alert: %s", srv.name, kind, n[0])
    return notes


# ---------------- security updates the server installed by itself ----------------
HIST_SH = r"""{ [ -r /var/log/apt/history.log ] && cat /var/log/apt/history.log || sudo -n cat /var/log/apt/history.log; } 2>/dev/null | tail -n 400
echo '#RB'; [ -f /var/run/reboot-required ] && { echo yes; cat /var/run/reboot-required.pkgs 2>/dev/null | head -20; }"""
PKG_RX = re.compile(r"([^\s,:()]+)(?::[a-z0-9]+)? \(([^,)]+)(?:, ([^)]+))?\)")


def parse_history(txt):
    """Runs of unattended-upgrade in apt's history log -> [{"end": epoch, "pkgs": [(name, old, new)]}]"""
    runs, cur = [], None
    for ln in txt.split("\n"):
        if ln.startswith("Start-Date:"):
            cur = {"unattended": False, "pkgs": [], "end": 0}
        elif cur is None:
            continue
        elif ln.startswith("Commandline:"):
            cur["unattended"] = bool(re.search(r"(^|/)unattended-upgrade(\s|$)", ln.split(":", 1)[1].strip()))   # the program, not a package of that name
        elif ln.startswith(("Upgrade:", "Install:")):
            for m in PKG_RX.finditer(ln.split(":", 1)[1]):
                upgrade = m.group(3) and m.group(3) != "automatic"     # "(old, new)" is an upgrade; "(ver)" or "(ver, automatic)" a new install
                cur["pkgs"].append((m.group(1), m.group(2) if upgrade else "", m.group(3) if upgrade else m.group(2)))
        elif ln.startswith("End-Date:"):
            try:
                cur["end"] = dt.datetime.strptime(" ".join(ln.split()[1:3]), "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                cur["end"] = 0
            if cur["unattended"] and cur["pkgs"] and cur["end"]:
                runs.append(cur)
            cur = None
    return runs


async def check_security():
    r = await host.run(HIST_SH, timeout=30)
    hist, _, rb = r.out.partition("#RB")
    runs = parse_history(hist)
    last = store.get("al_sec_last")
    newest = max([x["end"] for x in runs] or [0])
    if last is None:                       # first look: remember where we are, don't report the past
        store.put("al_sec_last", newest or time.time())
        return
    fresh = [x for x in runs if x["end"] > last]
    if not fresh:
        return
    store.put("al_sec_last", newest)
    pkgs = {}
    for x in fresh:
        for name, old, new in x["pkgs"]:
            pkgs[name] = (pkgs.get(name, (old, new))[0] or old, new)
    rb_lines = [ln for ln in rb.strip().split("\n") if ln.strip()]
    restart = bool(rb_lines and rb_lines[0] == "yes")
    srv = current()
    n = len(pkgs)
    title = f"{srv.name}: {n} security update{'s' if n != 1 else ''} installed"
    sub = f"Installed by the server's automatic updates · checked {_now()}" + (" · restart needed" if restart else "")
    names = sorted(pkgs)
    rows = "".join(_row(p, f'<span style="font-family:Consolas,Menlo,monospace">{esc(pkgs[p][0] or "new")} → {esc(pkgs[p][1])}</span>', "Installed", "ok")
                   for p in names[:40])
    if n > 40:
        rows += _row(f"…and {n - 40} more", "See Updates And Software in Pi Pilot.")
    if restart:
        rows = _row("Restart needed", "An update needs a restart to finish" + (f": {esc(', '.join(rb_lines[1:6]))}" if len(rb_lines) > 1 else "") + ".", "Restart", "warn") + rows
    tg = [f"{n} package{'s' if n != 1 else ''} installed by the server's automatic updates." + (" <b>Restart needed.</b>" if restart else "")]
    tg += [f"• <code>{esc(p)}</code> → {esc(pkgs[p][1])}" for p in names[:15]] + ([f"…and {n - 15} more"] if n > 15 else [])
    await _send("security", title, "Security Updates", title, sub, rows, tg, C["ok"] if not restart else C["warn"])


# ---------------- the weekly report ----------------
WEEK_SH = r"""apt list --upgradable 2>/dev/null | tail -n +2 | head -300
echo '#RB'; [ -f /var/run/reboot-required ] && echo yes
echo '#DF'; df -P / | tail -1 | awk '{print $5}'
echo '#FAILED'; systemctl --failed --no-legend --plain 2>/dev/null | awk '{print $1}' | head -20"""


def _due_weekly(now):
    w = notifier.settings()["weekly"]
    return notifier.DAYS[now.weekday()] == w["day"] and now.strftime("%H:%M") == w["at"]


async def weekly_report(force=False):
    srv = current()
    r = await host.run(WEEK_SH, timeout=60)
    secs, cur = {"UPD": []}, "UPD"
    for ln in r.out.split("\n"):
        if ln.startswith("#") and ln[1:] in ("RB", "DF", "FAILED"):
            cur = ln[1:]
            continue
        if ln.strip():
            secs.setdefault(cur, []).append(ln.strip())
    upd = []
    for ln in secs["UPD"]:
        m = re.match(r"^([^/]+)/(\S+) (\S+) \S+ \[upgradable from: ([^\]]+)\]", ln)
        if m:
            upd.append((m.group(1), m.group(4), m.group(3), "security" in m.group(2)))
    sec = [u for u in upd if u[3]]
    restart = bool(secs.get("RB"))
    disk = (secs.get("DF") or ["?"])[0]
    failed = secs.get("FAILED") or []
    week = time.time() - 7 * 86400
    hist = [h for h in store.get("au_hist") or [] if h.get("t", 0) >= week and h.get("ct") != "*"]
    ct_up = sorted({h["ct"] for h in hist if h.get("res") == "updated"})
    ct_wait = sorted({h["ct"] for h in hist if h.get("res") in ("downloaded", "waiting")})
    ct_bad = sorted({h["ct"] for h in hist if h.get("res") in ("failed", "rolledback")})
    if not force and not (upd or restart or failed or ct_wait or ct_bad):
        log.info("%s: weekly report skipped: nothing to report", srv.name)
        return []
    title = f"{srv.name}: weekly report"
    bits = [f"{len(upd)} update{'s' if len(upd) != 1 else ''} waiting" if upd else "OS up to date",
            f"{len(sec)} security" if sec else "", "restart needed" if restart else "", f"drive {disk} full"]
    sub = " · ".join(b for b in bits if b)
    rows = ""
    if restart:
        rows += _row("Restart needed", "An installed update needs a restart to finish.", "Restart", "warn")
    if failed:
        rows += _row(f"{len(failed)} failed service{'s' if len(failed) != 1 else ''}", esc(", ".join(f.removesuffix(".service") for f in failed)), "Failed", "bad")
    if upd:
        rows += _head(f"OS updates waiting · {len(upd)}")
        for name, old, new, is_sec in sorted(upd, key=lambda u: (not u[3], u[0]))[:40]:
            rows += _row(name, f'<span style="font-family:Consolas,Menlo,monospace">{esc(old)} → {esc(new)}</span>', "Security" if is_sec else None, "bad" if is_sec else "muted")
        if len(upd) > 40:
            rows += _row(f"…and {len(upd) - 40} more", "See Updates And Software in Pi Pilot.")
    if ct_up or ct_wait or ct_bad:
        rows += _head("Containers this week")
        if ct_up:
            rows += _row("Updated", esc(", ".join(ct_up)), str(len(ct_up)), "ok")
        if ct_wait:
            rows += _row("Downloaded, waiting for you", esc(", ".join(ct_wait)), str(len(ct_wait)), "info")
        if ct_bad:
            rows += _row("Reverted or failed", esc(", ".join(ct_bad)), str(len(ct_bad)), "bad")
    rows += _head("Drive")
    rows += _row("System drive", f"{esc(disk)} used")
    tg = [esc(sub) + "."]
    if failed:
        tg.append(f"<b>Failed services:</b> {esc(', '.join(f.removesuffix('.service') for f in failed))}")
    if sec:
        tg.append("<b>Security updates:</b> " + esc(", ".join(u[0] for u in sec[:12])) + (f" and {len(sec) - 12} more" if len(sec) > 12 else ""))
    if upd and len(upd) > len(sec):
        tg.append(f"Other updates: {len(upd) - len(sec)}")
    if ct_up:
        tg.append("Containers updated: " + esc(", ".join(ct_up)))
    if ct_wait:
        tg.append("Containers waiting for you: " + esc(", ".join(ct_wait)))
    if ct_bad:
        tg.append("<b>Containers reverted or failed:</b> " + esc(", ".join(ct_bad)))
    return await _send("weekly", title, "Weekly Report", title, sub, rows, tg)


# ---------------- problems and recovery ----------------
async def on_health(checks):
    """Called after every health check of this server. Only red ("bad") checks count as problems."""
    srv = current()
    if not any(notifier.wants("problems", srv.id)):
        store.put("al_prob", {})            # starts fresh when it's turned on again
        return
    now = time.time()
    st = store.get("al_prob") or {}
    probs, fixed = dict(st.get("open") or {}), list(st.get("fixed") or [])
    bad = {c["area"]: c for c in checks if c["level"] == "bad"}
    for area, c in bad.items():
        p = probs.get(area) or {"first": now, "sent": False}
        p.update(title=c["title"], text=c["text"])
        probs[area] = p
    for area in [a for a in probs if a not in bad]:
        p = probs.pop(area)
        if p.get("sent"):
            fixed.append({"area": area, "title": p["title"], "at": now, "lasted": now - p["first"]})
    ready = [a for a, p in probs.items() if not p["sent"] and now - p["first"] >= PROBLEM_WAIT]
    st = {"open": probs, "fixed": fixed, "last": st.get("last", 0)}
    if (ready or fixed) and now - st["last"] >= PROBLEM_GAP:
        await _problem_message([probs[a] | {"area": a} for a in ready], fixed, [p | {"area": a} for a, p in probs.items() if p["sent"]])
        for a in ready:
            probs[a]["sent"] = True
        st.update(fixed=[], last=now)
    store.put("al_prob", st)


def _lasted(sec):
    sec = int(sec)
    return f"{sec // 3600} h {sec % 3600 // 60} min" if sec >= 3600 else f"{max(1, sec // 60)} min"


async def _problem_message(new, fixed, ongoing):
    srv = current()
    if new:
        title = f"{srv.name}: {len(new)} problem{'s' if len(new) != 1 else ''}" + (f", {len(fixed)} fixed" if fixed else "")
    else:
        title = f"{srv.name}: {len(fixed)} problem{'s' if len(fixed) != 1 else ''} fixed"
    sub = f"Found by Pi Pilot's health check · {_now()}"
    rows = ""
    if new:
        rows += _head("Needs a look")
        rows += "".join(_row(p["title"], esc(p["text"]), p["area"], "bad") for p in new)
    if fixed:
        rows += _head("Fixed")
        rows += "".join(_row(f["title"], f"Back to normal after {_lasted(f['lasted'])}.", "Fixed", "ok") for f in fixed)
    if ongoing:
        rows += _head("Still open (already reported)")
        rows += "".join(_row(p["title"], esc(p["text"]), p["area"], "warn") for p in ongoing)
    tg = [f"🔴 <b>{esc(p['title'])}</b> · {esc(p['text'])}" for p in new]
    tg += [f"✅ Fixed: {esc(f['title'])} (after {_lasted(f['lasted'])})" for f in fixed]
    tg += [f"Still open: {esc(p['title'])}" for p in ongoing]
    await _send("problems", title, "Health Check", title, sub, rows, tg, C["bad"] if new else C["ok"])


# ---------------- API ----------------
def register(app):
    from web import HTTPError, json_response

    @app.route("POST", "/api/alerts/weekly/now")
    async def weekly_now(req):
        """Send this server's weekly report now, even with nothing to report: to see what it looks like."""
        mail, tg = notifier.wants("weekly", current().id)
        if not (mail or tg):
            raise HTTPError(400, "Turn on the weekly report for this server, with email or Telegram, first")
        notes = await weekly_report(force=True)
        bad = [n[0] for n in notes if n[1] == "bad"]
        if bad:
            raise HTTPError(502, "; ".join(bad))
        return json_response({"ok": True, "notes": [n[0] for n in notes]})


# ---------------- the loop, one per server ----------------
async def loop():
    srv = current()
    await asyncio.sleep(40)
    last_sec = 0
    while not srv.removed:
        try:
            if srv.cfg.get("watch", True):
                now = dt.datetime.now()
                if any(notifier.wants("weekly", srv.id)):
                    stamp = now.strftime("%Y%m%d%H%M")
                    if _due_weekly(now) and store.get("al_week") != stamp:
                        store.put("al_week", stamp)
                        await weekly_report()
                if any(notifier.wants("security", srv.id)):
                    if time.time() - last_sec >= SEC_EVERY:
                        last_sec = time.time()
                        await check_security()
                else:
                    store.drop("al_sec_last")      # turned on later: start from that moment, not from the past
        except Exception as e:  # noqa: BLE001
            log.info("%s: alerts: %s", srv.name, e)
        await asyncio.sleep(60 - time.time() % 60 + 2)
