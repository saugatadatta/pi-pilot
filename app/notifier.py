"""Where alerts go: email (mailer.py) and Telegram, and which alerts are on.

App-wide settings (appstore "notify"):
  tg:      {"token_enc", "chat", "chat_name"}   the bot token is kept encrypted, like the SMTP password
  alerts:  {kind: {"on", "email", "tg", "servers"}}   servers: None = every server, else a list of server ids
  weekly:  {"day", "at"}                          when the weekly report goes out (Pi Pilot's own clock)
"""
import asyncio
import html
import json
import re
import time
import urllib.error
import urllib.request

import mailer
from jobs import appstore
from web import HTTPError, json_response

KINDS = {
    "autoupdate": {"on": True, "email": True, "tg": False},
    "security": {"on": False, "email": True, "tg": False},
    "weekly": {"on": False, "email": True, "tg": False},
    "problems": {"on": False, "email": False, "tg": True},
}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TIME_RX = re.compile(r"^([01]\d|2[0-3]):[0-5]\d\Z")
TOKEN_RX = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,64}\Z")
CHAT_RX = re.compile(r"^(-?\d{1,20}|@[A-Za-z0-9_]{5,32})\Z")
TG_API = "https://api.telegram.org/bot{}/{}"
TG_MAX = 4000            # Telegram allows 4096 characters a message


def _raw():
    return appstore.get("notify") or {}


def settings():
    s = _raw()
    alerts = {}
    for k, d in KINDS.items():
        a = (s.get("alerts") or {}).get(k) or {}
        sv = a.get("servers")
        alerts[k] = {"on": bool(a.get("on", d["on"])), "email": bool(a.get("email", d["email"])), "tg": bool(a.get("tg", d["tg"])),
                     "servers": [str(x) for x in sv] if isinstance(sv, list) else None}
    w = s.get("weekly") or {}
    weekly = {"day": w.get("day") if w.get("day") in DAYS else "mon", "at": w.get("at") if TIME_RX.match(str(w.get("at") or "")) else "09:00"}
    tg = s.get("tg") or {}
    return {"alerts": alerts, "weekly": weekly, "tg": tg}


def tg_ready(s=None):
    tg = (s or settings())["tg"]
    return bool(tg.get("token_enc") and tg.get("chat"))


def public():
    s = settings()
    tg = s["tg"]
    return {"alerts": s["alerts"], "weekly": s["weekly"], "smtp": mailer.configured(),
            "tg": {"has_token": bool(tg.get("token_enc")), "chat": tg.get("chat", ""), "chat_name": tg.get("chat_name", ""), "ready": tg_ready(s)}}


def wants(kind, srv_id):
    """Is this alert on for this server, and on which channels? -> (email, telegram)"""
    a = settings()["alerts"].get(kind)
    if not a or not a["on"] or (a["servers"] is not None and srv_id not in a["servers"]):
        return False, False
    return a["email"] and mailer.configured(), a["tg"] and tg_ready()


# ---------------- Telegram ----------------
def _token(tg):
    try:
        return mailer._fernet().decrypt(tg["token_enc"].encode()).decode()
    except Exception:  # noqa: BLE001
        raise RuntimeError("The saved Telegram bot token can't be read any more: enter it again under App Settings → Telegram") from None


def _tg_call(token, method, payload=None):
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(TG_API.format(token, method), data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            out = json.loads(r.read(1_000_000) or b"{}")
    except urllib.error.HTTPError as e:
        try:
            out = json.loads(e.read(100_000) or b"{}")
        except ValueError:
            out = {}
        desc = str(out.get("description") or "")
        if e.code == 401:
            raise RuntimeError("Telegram refused the bot token: copy it again from @BotFather") from None
        if e.code in (400, 403) and "chat" in desc.lower():
            raise RuntimeError("Telegram can't reach that chat: send your bot a message first, then use Find My Chat ID") from None
        raise RuntimeError(f"Telegram said: {desc[:160] or e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"Couldn't reach Telegram: {getattr(e, 'reason', None) or e}") from None
    if not out.get("ok"):
        raise RuntimeError(f"Telegram said: {str(out.get('description') or 'no')[:160]}")
    return out.get("result")


async def _tg(token, method, payload=None):
    return await asyncio.get_running_loop().run_in_executor(None, _tg_call, token, method, payload)


# Everything Telegram's HTML mode can show: no colours, tables, fonts or pictures inside the text.
TG_SAMPLE = """<b>Pi Pilot · Formatting sample</b>
This shows every style a Telegram message can use.

<b>Bold</b>, <i>italic</i>, <u>underline</u>, <s>strike-through</s> and <b><i>bold italic</i></b>
Inline code: <code>docker compose up -d</code>

<pre><code class="language-bash">docker image ls
docker compose pull &amp;&amp; docker compose up -d</code></pre>
<blockquote><b>RPISD</b> · 2 containers updated
routerdash 1.4.2 → 1.4.3
cloudflared 2026.11.1 → 2026.12.0</blockquote>
<blockquote expandable><b>Expandable quote</b>: tap to open
Line 2 of a longer report
Line 3 of a longer report
Line 4 of a longer report
Line 5 of a longer report</blockquote>
Spoiler: <tg-spoiler>tap to reveal</tg-spoiler>
Emoji work too: ✅ ⚠️ 🔄 🔒
<a href="https://github.com/saugatadatta/pi-pilot">A link</a>"""


async def tg_send(text, tg=None, meta=None):
    """Every try goes in the message log; the first line is its title."""
    import msglog
    tg = tg or settings()["tg"]
    title = msglog.plain(text.split("\n", 1)[0])
    try:
        if not (tg.get("token_enc") and tg.get("chat")):
            raise RuntimeError("Telegram isn't set up: App Settings → Telegram")
        if len(text) > TG_MAX:
            text = text[:TG_MAX - 40].rsplit("\n", 1)[0] + "\n…and more in Pi Pilot"
        await _tg(_token(tg), "sendMessage", {"chat_id": tg["chat"], "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})
    except RuntimeError as e:
        msglog.record("tg", False, title, text, meta, str(e))
        raise
    msglog.record("tg", True, title, text, meta)


# ---------------- sending one alert ----------------
def esc(v):
    return html.escape(str(v), quote=False)


def tg_link():
    link = mailer.settings().get("link", "") or ""
    return f'\n<a href="{html.escape(link)}">Open Pi Pilot</a>' if link.startswith(("http://", "https://")) else ""


async def deliver(kind, srv_id, email=None, tg=None, force=None):
    """email: (subject, html, text); tg: Telegram HTML. Sends to the channels this alert uses.
    force: (email, tg) to override the alert's own switches (used by the auto-update email). Returns a list of notes."""
    want_mail, want_tg = force if force is not None else wants(kind, srv_id)
    from servers import registry
    srv = registry.get(srv_id)
    meta = {"kind": kind, "server": srv.name if srv else srv_id}
    notes = []
    if want_mail and email:
        try:
            await mailer.send(*email, meta=meta)
            notes.append(("Email sent", "muted"))
        except RuntimeError as e:
            notes.append((f"Email not sent: {e}", "bad"))
    if want_tg and tg:
        try:
            await tg_send(tg, meta=meta)
            notes.append(("Telegram message sent", "muted"))
        except RuntimeError as e:
            notes.append((f"Telegram message not sent: {e}", "bad"))
    return notes


# ---------------- settings API ----------------
def _clean_alerts(b, old):
    from servers import registry
    out = {}
    raw = b if isinstance(b, dict) else {}
    for k in KINDS:
        a = raw.get(k) or old.get(k) or {}
        sv = a.get("servers")
        if isinstance(sv, list):
            sv = [str(x) for x in sv if str(x) in registry.servers][:100]
        else:
            sv = None
        out[k] = {"on": bool(a.get("on")), "email": bool(a.get("email")), "tg": bool(a.get("tg")), "servers": sv}
    return out


def _clean_tg(b, old):
    if b is None:
        return old
    tg = dict(old)
    tok = str(b.get("token") or "").strip()
    if tok:
        if not TOKEN_RX.match(tok):
            raise HTTPError(400, "That doesn't look like a bot token: it's like 123456789:AAH… from @BotFather")
        tg["token_enc"] = mailer._fernet().encrypt(tok.encode()).decode()
    chat = str(b.get("chat") or "").strip()
    if chat and not CHAT_RX.match(chat):
        raise HTTPError(400, "A chat ID is a number like 123456789 (or -100… for a group)")
    tg["chat"] = chat
    tg["chat_name"] = str(b.get("chat_name") or (old.get("chat_name") if chat == old.get("chat") else "") or "")[:80]
    if b.get("remove"):
        tg = {}
    return tg


def register(app):
    @app.route("GET", "/api/app/notify")
    async def get_notify(req):
        return json_response(public())

    @app.route("POST", "/api/app/notify")
    async def save_notify(req):
        b = await req.json()
        s = _raw()
        w = b.get("weekly") or s.get("weekly") or {}
        if w.get("day") not in DAYS or not TIME_RX.match(str(w.get("at") or "")):
            raise HTTPError(400, "Pick a day and a time like 09:00 for the weekly report")
        new = {"alerts": _clean_alerts(b.get("alerts"), s.get("alerts") or {}), "weekly": {"day": w["day"], "at": w["at"]},
               "tg": _clean_tg(b.get("tg"), s.get("tg") or {}), "saved": time.time()}
        appstore.put("notify", new, private=True)
        return json_response(public())

    @app.route("POST", "/api/app/notify/tg/chats")
    async def find_chats(req):
        """Chats that have messaged the bot lately, to pick from (Telegram keeps them about a day)."""
        b = await req.json()
        tok = str(b.get("token") or "").strip()
        if tok:
            if not TOKEN_RX.match(tok):
                raise HTTPError(400, "That doesn't look like a bot token: it's like 123456789:AAH… from @BotFather")
        else:
            tg = settings()["tg"]
            if not tg.get("token_enc"):
                raise HTTPError(400, "Paste the bot token first")
            try:
                tok = _token(tg)
            except RuntimeError as e:
                raise HTTPError(400, str(e)) from None
        try:
            me = await _tg(tok, "getMe")
            ups = await _tg(tok, "getUpdates", {"limit": 100, "allowed_updates": ["message", "channel_post", "my_chat_member"]})
        except RuntimeError as e:
            raise HTTPError(502, str(e)) from None
        chats = {}
        for u in ups or []:
            m = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
            c = m.get("chat") or {}
            if "id" in c:
                name = c.get("title") or " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x) or c.get("username") or str(c["id"])
                chats[str(c["id"])] = {"id": str(c["id"]), "name": name[:80], "type": c.get("type", "")}
        return json_response({"bot": (me or {}).get("username", ""), "chats": list(chats.values())})

    @app.route("GET", "/api/app/notify/log")
    async def msg_log(req):
        import msglog
        ch = req.query.get("ch", "")
        return json_response({"items": msglog.items(ch if ch in ("email", "tg") else ""),
                              "keep_days": msglog.KEEP_DAYS, "keep_max": msglog.KEEP_MAX})

    @app.route("POST", "/api/app/notify/tg/sample")
    async def tg_sample(req):
        """One message using every style Telegram's HTML allows, to see what alerts could look like."""
        tg = settings()["tg"]
        if not (tg.get("token_enc") and tg.get("chat")):
            raise HTTPError(400, "Set up and save Telegram first")
        try:
            await tg_send(TG_SAMPLE + tg_link(), tg, meta={"kind": "test"})
        except RuntimeError as e:
            raise HTTPError(502, str(e)) from None
        return json_response({"ok": True})

    @app.route("POST", "/api/app/notify/tg/test")
    async def tg_test(req):
        b = await req.json()
        tg = _clean_tg(b, settings()["tg"]) if b else settings()["tg"]
        if not tg.get("chat"):
            raise HTTPError(400, "Pick or enter the chat ID first")
        try:
            await tg_send("<b>Pi Pilot · Test message</b>\nTelegram alerts work. Turn alerts on under App Settings → Alerts." + tg_link(), tg,
                          meta={"kind": "test"})
        except RuntimeError as e:
            raise HTTPError(502, str(e)) from None
        return json_response({"ok": True})
