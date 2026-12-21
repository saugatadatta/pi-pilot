"""Every email and Telegram message Pi Pilot sends, or fails to send: App Settings → Email / Telegram → View Log.

App-wide (appstore "msglog"), newest first, kept 90 days and at most 1,000 entries. Each entry keeps a plain-text
copy of the message (cut at 3,000 characters), never a password or token.
"""
import html
import re
import time

from jobs import appstore

KEEP_DAYS = 90
KEEP_MAX = 1000
BODY_MAX = 3000


def plain(s):
    """Telegram HTML or an email's text part → plain text."""
    s = re.sub(r"<br\s*/?>", "\n", s or "")
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()


def record(channel, ok, subject, body, meta=None, error=""):
    meta = meta or {}
    now = time.time()
    items = [x for x in (appstore.get("msglog") or []) if now - x.get("t", 0) < KEEP_DAYS * 86400]
    b = plain(body)
    items.insert(0, {"t": now, "ch": channel, "ok": bool(ok), "subject": (subject or "")[:200],
                     "body": b[:BODY_MAX] + ("\n…" if len(b) > BODY_MAX else ""),
                     "kind": meta.get("kind", ""), "server": meta.get("server", ""), "error": (error or "")[:300]})
    appstore.put("msglog", items[:KEEP_MAX], private=True)


def items(channel=""):
    now = time.time()
    return [x for x in (appstore.get("msglog") or [])
            if now - x.get("t", 0) < KEEP_DAYS * 86400 and (not channel or x.get("ch") == channel)]
