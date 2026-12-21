"""Email: SMTP settings (password kept encrypted in the data folder) and the
automatic-update report email."""
import asyncio
import datetime as dt
import html
import os
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from cryptography.fernet import Fernet, InvalidToken

from jobs import DATA, appstore
from web import HTTPError, json_response

KEY_FILE = os.path.join(DATA, "smtp.key")
HOST_RX = re.compile(r"^(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9\-.]*[A-Za-z0-9])?\Z")
ADDR_RX = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~\-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9\-.]{0,251}[A-Za-z0-9])?\Z")
SECS = ("starttls", "ssl", "none")
C = {"ink": "#0f172a", "muted": "#64748b", "line": "#e2e8f0", "bg": "#f1f5f9", "accent": "#e11d63",
     "ok": "#059669", "warn": "#d97706", "info": "#0284c7", "bad": "#dc2626"}


def _fernet():
    if not os.path.exists(KEY_FILE):
        os.makedirs(DATA, exist_ok=True)
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    with open(KEY_FILE, "rb") as f:
        return Fernet(f.read().strip())


def settings():
    return appstore.get("smtp") or {}


def configured():
    s = settings()
    return bool(s.get("host") and s.get("from_addr") and s.get("to"))


def public(s=None):
    s = dict(s or settings())
    s["has_pass"] = bool(s.pop("pass_enc", None))
    return s


URL_RX = re.compile(r"^https?://[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::\d{1,5})?(?:/[A-Za-z0-9._~%/-]*)?$")


def _url(v):
    """The address people open Pi Pilot at, for the button in emails: blank, or http(s)://name[:port][/path]."""
    v = str(v or "").strip()
    if not v:
        return ""
    if "://" not in v:
        v = "https://" + v      # a bare name like pilot.example.com
    v = v.rstrip("/")
    if len(v) > 300 or not URL_RX.match(v):
        raise HTTPError(400, "Enter Pi Pilot's address like https://pilot.example.com, or leave it blank")
    return v


def _clean(b, old, origin):
    url = _url(b.get("url"))
    host = str(b.get("host") or "").strip()
    if not HOST_RX.match(host):
        raise HTTPError(400, "Enter the SMTP server's name, like smtp.example.com")
    try:
        port = int(b.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise HTTPError(400, "The port must be 1–65535")
    sec = b.get("sec") if b.get("sec") in SECS else "starttls"
    user = str(b.get("user") or "").strip()
    if len(user) > 200 or any(ch in user for ch in "\r\n"):
        raise HTTPError(400, "That user name can't be used")
    from_name = str(b.get("from_name") or "Pi Pilot").strip()[:80]
    if any(ch in from_name for ch in "\r\n<>\""):
        raise HTTPError(400, "The sender name can't contain line breaks, quotes or < >")
    from_addr = str(b.get("from_addr") or "").strip()
    if not ADDR_RX.match(from_addr):
        raise HTTPError(400, "Enter the sender's email address")
    to = b.get("to") or []
    if isinstance(to, str):
        to = [t for t in re.split(r"[,;\s]+", to) if t]
    to = [str(t).strip() for t in to][:10]
    if not to or not all(ADDR_RX.match(t) for t in to):
        raise HTTPError(400, "Enter one or more recipient addresses, separated by commas")
    out = {"host": host, "port": port, "sec": sec, "user": user, "from_name": from_name, "from_addr": from_addr,
           "to": to, "url": url, "link": url or origin or old.get("link", ""), "saved": time.time()}
    pw = b.get("password")
    if pw is None or pw == "":
        if old.get("pass_enc") and user:
            # blank keeps the saved one, but only for the same mail server and user: never hand it to another server
            if (host, port, user) != (old.get("host"), old.get("port"), old.get("user")):
                raise HTTPError(400, "The mail server or user changed: enter the password again")
            out["pass_enc"] = old["pass_enc"]
    else:
        pw = str(pw)
        if len(pw) > 500:
            raise HTTPError(400, "That password is too long")
        out["pass_enc"] = _fernet().encrypt(pw.encode()).decode()
    if b.get("clear_password"):
        out.pop("pass_enc", None)
    return out


def _password(s):
    if not s.get("pass_enc"):
        return None
    try:
        return _fernet().decrypt(s["pass_enc"].encode()).decode()
    except (InvalidToken, ValueError, OSError):
        raise RuntimeError("The saved SMTP password can't be read any more: enter it again under App Settings → Email") from None


def _send_sync(s, subject, html_body, text_body):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((s.get("from_name") or "Pi Pilot", s["from_addr"]))
    msg["To"] = ", ".join(s["to"])
    msg["Message-ID"] = make_msgid(domain=s["from_addr"].split("@", 1)[1])
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    ctx = ssl.create_default_context()
    if s["sec"] == "ssl":
        smtp = smtplib.SMTP_SSL(s["host"], s["port"], timeout=25, context=ctx)
    else:
        smtp = smtplib.SMTP(s["host"], s["port"], timeout=25)
    try:
        smtp.ehlo()
        if s["sec"] == "starttls":
            smtp.starttls(context=ctx)
            smtp.ehlo()
        pw = _password(s)
        if s.get("user") and pw is not None:
            if s["sec"] not in ("ssl", "starttls"):
                raise RuntimeError("Pi Pilot sends the mail password only over an encrypted connection: pick SSL or STARTTLS")
            smtp.login(s["user"], pw)
        smtp.send_message(msg)
    finally:
        try:
            smtp.quit()
        except (smtplib.SMTPException, OSError):
            pass


def _friendly(e):
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return "The SMTP server refused the user name or password"
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return "The SMTP server refused the recipient address"
    if isinstance(e, smtplib.SMTPSenderRefused):
        return "The SMTP server refused the sender address"
    if isinstance(e, ssl.SSLError):
        return "Secure connection failed: check the security setting and port"
    if isinstance(e, (TimeoutError, OSError)) and not isinstance(e, smtplib.SMTPException):
        return f"Couldn't reach the SMTP server: {getattr(e, 'strerror', None) or e}"
    return str(e)[:200] or e.__class__.__name__


async def send(subject, html_body, text_body, s=None, meta=None):
    """Raises RuntimeError with a plain reason when it can't send. Every try goes in the message log."""
    import msglog
    s = s or settings()
    try:
        if not (s.get("host") and s.get("from_addr") and s.get("to")):
            raise RuntimeError("Email isn't set up: App Settings → Email")
        try:
            await asyncio.get_running_loop().run_in_executor(None, _send_sync, s, subject, html_body, text_body)
        except RuntimeError:
            raise
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(_friendly(e)) from None
    except RuntimeError as e:
        msglog.record("email", False, subject, text_body, meta, str(e))
        raise
    msglog.record("email", True, subject, text_body, meta)


# ---------------- the update report ----------------
RES = {"updated": ("Updated", "ok"), "rolledback": ("Reverted", "warn"), "failed": ("Failed", "bad"),
       "downloaded": ("Waiting", "info"), "waiting": ("Waiting", "info")}


def _when(t):
    import sclock
    return sclock.when(t)


def _took(sec):
    sec = int(sec or 0)
    return f"{sec // 60} min {sec % 60} s" if sec >= 60 else f"{sec} s"


def headline(server, entries):
    n = {k: sum(1 for e in entries if e["res"] == k or (k == "downloaded" and e["res"] == "waiting")) for k in ("updated", "rolledback", "failed", "downloaded")}
    bits = [f"{n['updated']} updated" if n["updated"] else "", f"{n['rolledback']} reverted" if n["rolledback"] else "",
            f"{n['failed']} failed" if n["failed"] else "", f"{n['downloaded']} waiting" if n["downloaded"] else ""]
    return f"{server}: " + (", ".join(b for b in bits if b) or "all up to date"), n


def describe(e):
    last = [s for s in e.get("steps") or [] if s.get("k") in ("bad", "warn")]
    if e["res"] == "updated":
        how = next((s["m"] for s in e.get("steps") or [] if s["m"].startswith(("Compose project", "Recreating"))), "")
        return ("Redeployed with Compose" if how.startswith("Compose") else "Recreated with the same settings") + \
               (" · old image removed" if any("Removed the old image" in s["m"] for s in e.get("steps") or []) else "")
    if e["res"] in ("downloaded", "waiting"):
        return "Downloaded. Download Only is set, so redeploy it when you're ready."
    return " ".join(s["m"].rstrip(".") + "." for s in last[-2:]) or "See the update history for details."


def render(server, entries, started, took, link=""):
    title, n = headline(server, entries)
    esc = html.escape

    def pill(t, c):
        return f'<span style="display:inline-block;white-space:nowrap;padding:3px 9px;font:600 12px/1.4 Segoe UI,Arial,sans-serif;color:{c};background:{c}1a">{esc(t)}</span>'

    def stat(num, t, c):
        return (f'<td style="padding:14px 16px;background:#ffffff;border:1px solid {C["line"]}" width="33%"><div style="font:700 26px/1 Segoe UI,Arial,sans-serif;color:{c}">{num}</div>'
                f'<div style="font:13px/1.4 Segoe UI,Arial,sans-serif;color:{C["muted"]};margin-top:6px">{t}</div></td>')
    problems = n["rolledback"] + n["failed"]
    stats = stat(n["updated"], "Updated", C["ok"]) + stat(problems, "Reverted or failed" if n["failed"] else "Reverted", C["warn"] if not n["failed"] else C["bad"]) + \
        stat(n["downloaded"], "Waiting for you", C["info"])
    rows = []
    order = {"failed": 0, "rolledback": 1, "updated": 2, "downloaded": 3, "waiting": 3}
    for e in sorted(entries, key=lambda x: (order.get(x["res"], 4), x["ct"])):
        label, tone = RES.get(e["res"], (e["res"].title(), "muted"))
        ver = f'{esc(e.get("from") or "?")} → {esc(e.get("to") or "?")}' if e.get("to") and e.get("to") != e.get("from") else esc(e.get("from") or "")
        rows.append(f'''<tr><td style="padding:14px 0;border-bottom:1px solid {C["line"]};vertical-align:top">
      <div style="font:600 15px/1.3 Segoe UI,Arial,sans-serif;color:{C["ink"]}">{esc(e["ct"])}</div>
      <div style="font:13px/1.5 Consolas,Menlo,monospace;color:{C["muted"]};margin-top:2px">{ver}</div>
      <div style="font:13px/1.5 Segoe UI,Arial,sans-serif;color:{C["muted"]};margin-top:4px">{esc(describe(e))}</div></td>
      <td style="padding:14px 0;border-bottom:1px solid {C["line"]};vertical-align:top;text-align:right;white-space:nowrap">{pill(label, C.get(tone, C["muted"]))}</td></tr>''')
    button = (f'<tr><td style="padding:8px 28px 24px"><a href="{esc(link)}" style="display:inline-block;padding:11px 18px;background:{C["ink"]};color:#ffffff;'
              f'font:600 14px/1 Segoe UI,Arial,sans-serif;text-decoration:none">Open Pi Pilot</a></td></tr>') if link.startswith(("http://", "https://")) else ""
    body = f'''<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head><body style="margin:0;padding:0;background:{C["bg"]}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{C["bg"]};padding:28px 12px"><tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#ffffff;border:1px solid {C["line"]}">
  <tr><td style="background:{C["accent"]};background-image:linear-gradient(135deg,#e11d63,#f9733f);padding:22px 28px">
    <div style="font:700 13px/1 Segoe UI,Arial,sans-serif;letter-spacing:.08em;text-transform:uppercase;color:#ffffffcc">Pi Pilot · Automatic Updates</div>
    <div style="font:700 24px/1.25 Segoe UI,Arial,sans-serif;color:#ffffff;margin-top:8px">{esc(title)}</div>
    <div style="font:14px/1.4 Segoe UI,Arial,sans-serif;color:#ffffffdd;margin-top:6px">Check at {esc(_when(started))} · took {_took(took)}</div>
  </td></tr>
  <tr><td style="padding:22px 28px 6px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse"><tr>{stats}</tr></table></td></tr>
  <tr><td style="padding:18px 28px 4px;font:600 12px/1 Segoe UI,Arial,sans-serif;letter-spacing:.06em;text-transform:uppercase;color:{C["muted"]}">Containers</td></tr>
  <tr><td style="padding:6px 28px 10px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">
    {"".join(rows)}
  </table></td></tr>
  {button}
  <tr><td style="padding:16px 28px;background:{C["bg"]};border-top:1px solid {C["line"]};font:12px/1.6 Segoe UI,Arial,sans-serif;color:{C["muted"]}">Sent by Pi Pilot because automatic updates are on for these containers. Change what's sent under Containers → Auto-Update, or the address under App Settings → Email.</td></tr>
</table></td></tr></table></body></html>'''
    text = "\n".join([f"Pi Pilot · Automatic Updates", title, f"Check at {_when(started)}, took {_took(took)}", ""] +
                     [f"- {e['ct']}: {RES.get(e['res'], (e['res'],))[0]}. {describe(e)}" for e in sorted(entries, key=lambda x: (order.get(x["res"], 4), x["ct"]))] + (["", link] if link else []))
    return f"Pi Pilot · {title}", body, text


def sample():
    t = time.time()
    st = lambda *l: [{"s": 0, "m": m, "k": k} for m, k in l]  # noqa: E731
    return [
        {"ct": "routerdash", "res": "updated", "from": "1.4.2", "to": "1.4.3",
         "steps": st(("Compose project routerdash: recreating service routerdash", ""), ("Removed the old image (1.4.2, 40.8 MB freed)", "ok"))},
        {"ct": "cloudflared-tunnel", "res": "rolledback", "from": "2026.11.1", "to": "2026.12.0",
         "steps": st(("The new container stopped with exit code 1", "bad"), ("Rolled back: the old container is running again", "warn"))},
        {"ct": "portainer", "res": "downloaded", "from": "2.21.4", "to": "2.21.5", "steps": []},
    ], t - 112, 112


def register(app):
    @app.route("GET", "/api/app/smtp")
    async def get_smtp(req):
        return json_response(public())

    @app.route("POST", "/api/app/smtp")
    async def save_smtp(req):
        b = await req.json()
        origin = (req.headers.get("origin") or "").strip()
        s = _clean(b, settings(), origin if re.match(r"^https?://[A-Za-z0-9.\-:\[\]]+$", origin) else "")
        appstore.put("smtp", s, private=True)
        return json_response(public(s))

    @app.route("POST", "/api/app/smtp/remove")
    async def remove_smtp(req):
        appstore.put("smtp", {}, private=True)
        return json_response({"ok": True})

    @app.route("POST", "/api/app/smtp/test")
    async def test_smtp(req):
        b = await req.json()
        s = settings()
        if b.get("host"):     # test what's in the form, before saving it
            s = _clean(b, s, s.get("link", ""))
        entries, started, took = sample()
        subject, body, text = render("Test", entries, started, took, s.get("link", ""))
        try:
            await send("Pi Pilot · Test email", body, "This is a test email from Pi Pilot.\n\n" + text, s, meta={"kind": "test"})
        except RuntimeError as e:
            raise HTTPError(502, str(e)) from None
        return json_response({"ok": True, "to": s["to"]})

    @app.route("GET", "/api/app/smtp/preview")
    async def preview(req):
        entries, started, took = sample()
        _, body, _ = render("Example Server", entries, started, took, settings().get("link", ""))
        return json_response({"html": body})
