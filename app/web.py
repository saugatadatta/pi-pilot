"""A small asyncio HTTP/1.1 server: JSON API, static files, Server-Sent Events
and streamed downloads. Standard library only."""
import asyncio
import ipaddress
import json
import logging
import mimetypes
import hashlib
import os
import re
import time
import urllib.parse

import timing

log = logging.getLogger("pipilot.web")
MAX_BODY = 2 * 1024 * 1024          # JSON bodies
MAX_UPLOAD = 4 * 1024 * 1024 * 1024  # backup uploads stream to disk

SEC_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    # no-transform: proxies such as Cloudflare must not add their own scripts (the CSP above would block them anyway)
    "Cache-Control": "no-store, no-transform",
}
# a proxy on these addresses (Cloudflare's tunnel, a reverse proxy on the same machine) passes on the visitor's own
# address; nobody else can set it. More with PIPILOT_TRUSTED_PROXIES=10.0.0.5,172.17.0.1 (comma separated).
TRUSTED_PROXIES = {x.strip() for x in os.environ.get("PIPILOT_TRUSTED_PROXIES", "").split(",") if x.strip()}


def _ip(v):
    try:
        return str(ipaddress.ip_address(v.strip()))
    except ValueError:
        return ""
def is_https(req):
    """True when the browser reached Pi Pilot over https: a proxy in front says so (X-Forwarded-Proto, Forwarded,
    Cloudflare's CF-Visitor). A browser that fakes it only stops its own cookie from working over http."""
    if req is None:
        return False
    h = req.headers
    if (h.get("x-forwarded-proto") or "").split(",")[0].strip().lower() == "https":
        return True
    if "proto=https" in (h.get("forwarded") or "").lower():
        return True
    return '"scheme":"https"' in (h.get("cf-visitor") or "").replace(" ", "").lower()


mimetypes.add_type("text/x-shellscript", ".sh")   # the fwknop setup script in Help
mimetypes.add_type("image/webp", ".webp")   # Help screenshots, whatever the system's own list says
ASSET_RX = re.compile(rb'((?:src|href)="/[A-Za-z0-9_./-]+\.(?:js|css))"')
PAGES = {"/": "/shell.html", "": "/shell.html", "/app": "/index.html", "/login": "/login.html",
         "/index.html": "/404", "/shell.html": "/404", "/login.html": "/404"}
PUBLIC = ("/login", "/login.js", "/login.css", "/app.css", "/favicon.svg", "/theme.js")
REASONS = {200: "OK", 204: "No Content", 302: "Found", 304: "Not Modified", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
           404: "Not Found", 405: "Method Not Allowed", 409: "Conflict", 413: "Payload Too Large",
           429: "Too Many Requests", 500: "Internal Server Error", 502: "Bad Gateway", 503: "Service Unavailable"}


class HTTPError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


class Request:
    def __init__(self, method, path, query, headers, reader, peer):
        self.method, self.path, self.query, self.headers = method, path, query, headers
        self.reader, self.peer = reader, peer
        self.params = {}
        self.session = None
        self._body = None

    @property
    def cookies(self):
        out = {}
        for part in self.headers.get("cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k:
                out[k] = v
        return out

    @property
    def client_ip(self):
        """The visitor's address. Behind Cloudflare's tunnel or a proxy on this machine every visitor arrives from
        127.0.0.1, so sign-in lockouts would hit everyone at once: there the proxy's word for the visitor is used."""
        peer = self.peer[0] if self.peer else ""
        try:
            local = ipaddress.ip_address(peer.split("%")[0]).is_loopback
        except ValueError:
            local = False
        if local or peer in TRUSTED_PROXIES:
            cf = _ip(self.headers.get("cf-connecting-ip", ""))
            if cf:
                return cf
            xf = self.headers.get("x-forwarded-for", "")
            if xf:
                last = _ip(xf.split(",")[-1])   # the address the nearest proxy saw
                if last:
                    return last
        return peer

    async def body(self, limit=MAX_BODY):
        if self._body is None:
            n = int(self.headers.get("content-length", "0") or 0)
            if n > limit:
                raise HTTPError(413, "Request too large")
            self._body = await self.reader.readexactly(n) if n else b""
        return self._body

    async def json(self):
        raw = await self.body()
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise HTTPError(400, "Invalid JSON") from e
        if not isinstance(data, dict):
            raise HTTPError(400, "Expected a JSON object")
        return data


# Read Only users never see addresses: IPv4, IPv6 and MAC addresses in replies and live streams are blanked.
_IP4 = re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:/\d{1,2})?(?![\w.])")
_HEX = r"[0-9A-Fa-f]{1,4}"
_IP6 = re.compile(r"(?<![\w:.])(?:(?:" + _HEX + r":){3,7}" + _HEX + r"|(?:" + _HEX + r":){0,6}" + _HEX + r"?::(?:" + _HEX + r"(?::" + _HEX + r")*)?)(?:/\d{1,3})?(?![\w:])")
HIDDEN = "Hidden"


def redact(text, extra=()):
    text = _IP6.sub(lambda m: HIDDEN if ("::" in m.group(0) or m.group(0).count(":") >= 3) else m.group(0), text)
    text = _IP4.sub(lambda m: m.group(0) if m.group(0).split("/")[0] in ("0.0.0.0", "127.0.0.1") else HIDDEN, text)
    for word in extra:
        if word and len(word) > 3:
            text = text.replace(word, HIDDEN)
    return text


class Response:
    def __init__(self, status=200, body=b"", ctype="application/json", headers=None):
        self.status, self.body, self.ctype = status, body, ctype
        self.headers = headers or {}


def json_response(data, status=200, headers=None):
    return Response(status, json.dumps(data, separators=(",", ":"), default=str).encode(), "application/json", headers)


class SSE:
    """Returned by a handler that streams events; `gen` is an async generator of (event, data)."""
    def __init__(self, gen):
        self.gen = gen


class Stream:
    """Returned by a handler that streams a download; `gen` yields bytes."""
    def __init__(self, gen, ctype="application/octet-stream", filename=None):
        self.gen, self.ctype, self.filename = gen, ctype, filename


class App:
    def __init__(self, static_dir):
        self.routes = []
        self.patterns = {}
        self.static_dir = static_dir
        self.middleware = None

    def route(self, method, pattern, auth=True):
        # literal parts match exactly (dots are dots), and the whole path must match: nothing may trail it
        parts = re.split(r"(\{\w+\})", pattern)
        rx = re.compile("".join(f"(?P<{x[1:-1]}>[^/]+)" if x.startswith("{") else re.escape(x) for x in parts) + r"\Z")

        def deco(fn):
            self.routes.append((method, rx, fn, auth))
            self.patterns[rx] = pattern
            return fn
        return deco

    async def handle(self, reader, writer):
        peer = writer.get_extra_info("peername")
        try:
            line = await asyncio.wait_for(reader.readline(), 30)
            if not line:
                return
            try:
                method, target, _ = line.decode("latin-1").split(" ", 2)
            except ValueError:
                return
            headers = {}
            while True:
                h = await asyncio.wait_for(reader.readline(), 30)
                if h in (b"\r\n", b"\n", b""):
                    break
                k, _, v = h.decode("latin-1").partition(":")
                headers[k.strip().lower()] = v.strip()
                if len(headers) > 100:
                    return
            u = urllib.parse.urlsplit(target)
            path = urllib.parse.unquote(u.path)
            query = dict(urllib.parse.parse_qsl(u.query))
            req = Request(method, path, query, headers, reader, peer)
            t0 = time.monotonic()
            tally = timing.start() if path.startswith("/api/") else None
            try:
                try:
                    res = await self.dispatch(req)
                except Exception as e:  # noqa: BLE001
                    if type(e).__name__ == "HostError":
                        raise HTTPError(502, str(e)) from e
                    raise
            except HTTPError as e:
                res = json_response({"error": e.message}, e.status)
            except Exception as e:  # noqa: BLE001
                log.exception("handler error on %s %s", method, path)
                res = json_response({"error": f"{type(e).__name__}: {e}"}, 500)
            if tally is not None and isinstance(res, Response):
                total = (time.monotonic() - t0) * 1000
                res.headers["Server-Timing"] = timing.header(tally, total)
                sid = getattr(req, "server_id", None)
                if sid and method == "GET":
                    timing.record(sid, getattr(req, "route", path), total, tally, res.status)
            await self.send(writer, req, res)
            if not isinstance(res, (SSE, Stream)):
                log.debug("%s %s %s %.0fms", method, path, getattr(res, "status", "-"), (time.monotonic() - t0) * 1000)
        except (asyncio.TimeoutError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def dispatch(self, req):
        for method, rx, fn, auth in self.routes:
            m = rx.fullmatch(req.path)
            if m and method == req.method:
                req.params = m.groupdict()
                req.route = self.patterns.get(rx, req.path)
                if self.middleware:
                    r = await self.middleware(req, auth)
                    if r is not None:
                        return r
                return await fn(req)
        if req.method == "GET" and not req.path.startswith("/api/"):
            if self.middleware:
                r = await self.middleware(req, req.path not in PUBLIC)
                if r is not None:
                    return r
            return self.static(req.path, bool(req.query.get("v")))
        if any(rx.fullmatch(req.path) for _, rx, _, _ in self.routes):
            raise HTTPError(405, "Method not allowed")
        raise HTTPError(404, "Not found")

    def asset_version(self):
        """A short hash of every script and style the pages use, worked out once per start."""
        if not getattr(self, "_assets_v", None):
            h = hashlib.sha1()
            for base, _, files in sorted(os.walk(self.static_dir)):
                for fn in sorted(files):
                    # Help's pictures count too: their links carry the same version
                    if fn.endswith((".js", ".css")) or os.path.basename(base) == "img" and fn.endswith((".webp", ".png", ".jpg")):
                        with open(os.path.join(base, fn), "rb") as f:
                            h.update(fn.encode() + f.read())
            self._assets_v = h.hexdigest()[:10].encode()
        return self._assets_v

    def static(self, path, versioned=False):
        path = PAGES.get(path, path)
        full = os.path.realpath(os.path.join(self.static_dir, path.lstrip("/")))
        root = os.path.realpath(self.static_dir)
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            raise HTTPError(404, "Not found")
        with open(full, "rb") as f:
            data = f.read()
        if full.endswith(".html"):
            # links to scripts and styles carry a version, so an update is never served from a cache in between
            data = ASSET_RX.sub(lambda m: m.group(1) + b"?v=" + self.asset_version() + b'"', data)
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        # a versioned link (?v=) changes whenever the file does, so the browser may keep it a week; pages never
        hdrs = {"Cache-Control": "private, max-age=604800, immutable"} if versioned and not full.endswith(".html") else None
        return Response(200, data, ctype, hdrs)

    async def send(self, writer, req, res):
        if isinstance(res, Response) and getattr(req, "redact", None) is not None and res.ctype.startswith("application/json"):
            res.body = redact(res.body.decode("utf-8", "replace"), req.redact).encode()
        if isinstance(res, SSE):
            head = ["HTTP/1.1 200 OK", "Content-Type: text/event-stream; charset=utf-8", "Cache-Control: no-store, no-transform",
                    "Connection: keep-alive", "X-Accel-Buffering: no"]
            writer.write(("\r\n".join(head + [f"{k}: {v}" for k, v in SEC_HEADERS.items() if k != "Cache-Control"]) + "\r\n\r\n").encode())
            await writer.drain()
            last = time.monotonic()
            agen = res.gen
            nxt = None
            # A page that goes away closes its connection. Watch for that directly: a quiet stream (an idle
            # container's logs) may never write, and on some systems a write to a closed connection doesn't fail,
            # so the stream and the SSH session behind it used to stay open for good.
            gone = asyncio.ensure_future(req.reader.read(1)) if req.reader is not None else None
            try:
                while True:
                    # Keep one pending read of the generator across pings: wait_for would cancel it on timeout,
                    # which ends the generator, so every quiet stream used to close after 15 s and reconnect.
                    if nxt is None:
                        nxt = asyncio.ensure_future(agen.__anext__())
                    done, _ = await asyncio.wait({nxt} | ({gone} if gone else set()), timeout=15,
                                                 return_when=asyncio.FIRST_COMPLETED)
                    if gone is not None and gone.done():
                        break                      # the page closed the connection (or sent something it shouldn't)
                    if writer.is_closing():
                        break
                    if not done:
                        writer.write(b": ping\n\n")
                        await writer.drain()
                        continue
                    try:
                        ev, data = nxt.result()
                    except StopAsyncIteration:
                        nxt = None
                        break
                    except Exception as e:  # noqa: BLE001
                        # the stream's own code failed (e.g. the server refused an SSH session): tell the page, don't crash
                        nxt = None
                        log.warning("stream %s ended: %s", req.path, e)
                        msg = str(e) if e.__class__.__name__ == "HostError" else f"{type(e).__name__}: {e}"
                        writer.write(("event: fail\n" + "data: " + json.dumps({"error": msg}) + "\n\n").encode())
                        await writer.drain()
                        break
                    nxt = None
                    payload = data if isinstance(data, str) else json.dumps(data, separators=(",", ":"), default=str)
                    if getattr(req, "redact", None) is not None:
                        payload = redact(payload, req.redact)
                    msg = (f"event: {ev}\n" if ev else "") + "".join(f"data: {ln}\n" for ln in payload.split("\n")) + "\n"
                    writer.write(msg.encode())
                    await writer.drain()
                    last = time.monotonic()
            except (ConnectionError, asyncio.CancelledError):
                pass
            finally:
                if gone is not None:
                    if not gone.done():
                        gone.cancel()
                    elif not gone.cancelled():
                        gone.exception()           # read it, so asyncio doesn't warn about it
                if nxt is not None and not nxt.done():
                    nxt.cancel()
                    try:
                        await nxt
                    except BaseException:  # noqa: BLE001
                        pass
                try:
                    await agen.aclose()
                except Exception:  # noqa: BLE001
                    pass
            return
        if isinstance(res, Stream):
            head = ["HTTP/1.1 200 OK", f"Content-Type: {res.ctype}", "Connection: close"]
            if res.filename:
                head.append(f'Content-Disposition: attachment; filename="{res.filename}"')
            writer.write(("\r\n".join(head + [f"{k}: {v}" for k, v in SEC_HEADERS.items()]) + "\r\n\r\n").encode())
            try:
                async for chunk in res.gen:
                    writer.write(chunk)
                    await writer.drain()
            except (ConnectionError, asyncio.CancelledError):
                pass
            return
        body = res.body if isinstance(res.body, bytes) else str(res.body).encode()
        head = [f"HTTP/1.1 {res.status} {REASONS.get(res.status, 'OK')}", f"Content-Type: {res.ctype}",
                f"Content-Length: {len(body)}", "Connection: close"]
        hdrs = dict(SEC_HEADERS)
        hdrs.update(res.headers)
        lines = []
        https = is_https(req)
        for k, v in hdrs.items():
            vals = list(v) if isinstance(v, (list, tuple)) else [v]
            if k.lower() == "set-cookie" and https:
                # reached over https (directly or through a proxy such as Cloudflare): the browser must never send it over plain http
                vals = [x if "; Secure" in x else x + "; Secure" for x in vals]
            lines += [f"{k}: {x}" for x in vals]
        writer.write(("\r\n".join(head + lines) + "\r\n\r\n").encode() + body)
        await writer.drain()
