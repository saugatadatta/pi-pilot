"""Sign-in for Pi Pilot: users, roles and two-step sign-in.

* Users are Admin or Read Only. Read Only can look at everything but can't
  change anything, open a terminal or download backups; the server enforces it.
* Two-step sign-in (TOTP, RFC 6238) is required for every admin. Read Only
  users may skip it, and turn it on or off later in My Account. A new user
  gets a one-time password (24 h), picks their own password, then sets up an
  authenticator app (or, Read Only, skips it) and gets 10 one-time recovery codes.
* A user who becomes an admin without two-step sign-in is signed out, so the
  next sign-in sets it up before any admin page opens.
* Only salted PBKDF2 hashes of passwords and SHA-256 hashes of recovery codes,
  session tokens and trusted-device tokens are stored. TOTP secrets are stored
  as they must be, in an owner-only file.
* Wrong passwords or codes lock that user from that address for a while.
* The riskiest admin actions ask for a fresh code (step-up) if the last one
  is more than 5 minutes old.
* Sessions are random tokens in an HttpOnly, SameSite=Strict cookie. Every
  state-changing request must also carry the X-PiPilot header, which a
  cross-site form or image cannot send.
"""
import base64
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import struct
import time
import urllib.parse

from web import HTTPError, Response, json_response

log = logging.getLogger("pipilot.auth")
DATA = os.environ.get("PIPILOT_DATA", "/data")
USERS_FILE = os.path.join(DATA, "users.json")
SESS_FILE = os.path.join(DATA, "sessions.json")
TRUST_FILE = os.path.join(DATA, "trusted.json")
OLD_AUTH = os.path.join(DATA, "auth.json")
SETUP_FILE = os.path.join(DATA, "setup_code")
COOKIE, TRUST_COOKIE = "pp_s", "pp_td"
SESSION_DAYS = 30
PARTIAL_MIN = 10            # a half-finished sign-in lasts this long
STEPUP_SEC = 300            # a code is "fresh" for this long
ITER = 310_000
ISSUER = "Pi Pilot"
NAME_RX = re.compile(r"[a-z][a-z0-9._-]{1,31}")
WORDS = ("acorn amber anchor apple arrow aspen atlas autumn badge bamboo banjo basil beacon berry birch bison blossom bonsai "
         "breeze brook cabin cactus camel candle canyon cedar cherry cinder clover cobalt comet copper coral cosmos cotton "
         "crane crystal daisy delta desert dolphin dragon dune eagle ember falcon fern fiddle fig flint forest fossil fox "
         "galaxy garnet glacier granite grape harbor hazel heron honey island ivory jade jasmine juniper kayak kettle kiwi "
         "lagoon lantern lava lemon lilac lime lotus lumen magnet mango maple marble meadow melon meteor mint moss nectar "
         "nimbus noble oak oasis ocean olive onyx orbit orchid otter owl panda papaya pebble pepper pine planet plum polar "
         "poppy prism pumpkin quartz quill radish raven reef ripple river robin ruby saffron sage salmon sand sapphire "
         "sequoia shadow shell sierra silver slate sparrow spruce star stone summit sunset swan tango tiger timber topaz "
         "tulip tundra velvet violet walnut willow winter yarrow zephyr").split()
# Each admin change belongs to one task group; each group can ask for a fresh code (all on by default).
CODE_GROUPS = [
    ("Containers & Docker", [
        ("containers", "Containers", "Start, stop, restart, recreate, update and remove"),
        ("compose", "Compose & Deployments", "Deploy, redeploy, stop, restart or delete a deployment"),
        ("images", "Images & Clean Up", "Download images; remove unused images, networks and volumes"),
        ("autoupdate", "Auto-Update", "Its settings and Check Now")]),
    ("Server", [
        ("services", "Services", "Start, stop, enable and startup items"),
        ("tasks", "Scheduled Tasks", "Add, edit, run, pause and delete"),
        ("updates", "System Updates & Packages", "Check, install, automatic updates, firmware, packages"),
        ("power", "Power & System Settings", "Restart, shut down, host name, logs, power saving"),
        ("time", "Time Zone & Clock", "The server's time zone and which clock schedules follow"),
        ("backups", "Backups & Storage", "Back up, restore, delete backups, clean up storage"),
        ("terminal", "Terminal & Processes", "Open a terminal, end or slow down processes, end sign-in sessions"),
        ("firewall", "Firewall", "Turn it on or off, open or close ports"),
        ("hardware", "Overclock & Hardware", "Overclock, cooling and bootloader settings"),
        ("sshkeys", "SSH Keys", "Add or remove sign-in keys on the server")]),
    ("Pi Pilot", [
        ("servers", "Servers", "Add, edit, reconnect and remove servers"),
        ("users", "Users", "Add or remove users, roles, server access, resets"),
        ("alerts", "Email & Alerts", "Email, Telegram, alert settings, tests and Send Now"),
        ("appset", "App Settings", "Monitoring and tab settings")]),
]
CODE_KEYS = tuple(k for _, g in CODE_GROUPS for k, _, _ in g)
# first match wins; a change not listed here always asks
CODE_ROUTES = (
    ("/api/containers/", "containers"), ("/api/compose/", "compose"), ("/api/images/", "images"),
    ("/api/autoupdate", "autoupdate"),
    ("/api/services/", "services"), ("/api/startup/", "services"), ("/api/tasks/", "tasks"),
    ("/api/updates/", "updates"), ("/api/packages/", "updates"), ("/api/system/power", "power"),
    ("/api/backup/", "backups"), ("/api/storage/clean", "backups"),
    ("/api/procs/", "terminal"), ("/api/users/sessions/", "terminal"), ("/api/firewall/", "firewall"),
    ("/api/overclock/", "hardware"), ("/api/hardware/", "hardware"), ("/api/users/keys", "sshkeys"),
    ("/api/app/templates", "compose"), ("/api/app/servers", "servers"), ("/api/app/users", "users"),
    ("/api/app/smtp", "alerts"), ("/api/app/notify", "alerts"), ("/api/alerts/", "alerts"),
)
# never ask: signing in, reading the bell, typing into an open terminal, checks and measurements that change
# nothing, and the safety steps (cancel an overclock trial, keep a firewall change, stop a running job)
CODE_NEVER = ("/api/auth/", "/api/notes/", "/api/term/", "/api/compose/check", "/api/app/servers/test",
              "/api/app/notify/tg/chats", "/api/overclock/cancel", "/api/firewall/confirm", "/api/jobs/",
              "/api/storage/scan", "/api/storage/speedtest", "/api/network/", "/api/templates/",
              "/api/app/loadtimes", "/api/app/templates/cache")
SECURITY_FRESH = 30          # changing the security settings themselves needs a code from just now


async def code_group(req):
    """Which group an admin change belongs to: None never asks, "*" always asks."""
    p = req.path
    if p.startswith(CODE_NEVER):
        return None
    if p == "/api/term":
        return "terminal"
    if p == "/api/system/settings":
        return "time" if (await req.json()).get("key") == "tz" else "power"
    if p == "/api/app/settings":
        return "time" if "sched_clock" in (await req.json()) else "appset"
    if p == "/api/app/security":
        return "*"
    for pre, g in CODE_ROUTES:
        if p.startswith(pre):
            return g
    return "*"
RO_ALLOWED_POST = ("/api/auth/", "/api/notes/read")
RO_BLOCKED_GET = ("/api/term", "/api/backup", "/api/app/", "/api/users", "/api/logs/export", "/api/compose", "/api/templates")   # GET /api/app/servers is let through below
RO_OPEN_GET = ("/api/app/servers",)


def _write(path, obj):
    tmp = path + ".tmp"
    if os.path.exists(tmp):
        os.unlink(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def _read(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


DUMMY_SALT = secrets.token_hex(16)


def _pbkdf(password, salt_hex=None, it=ITER):
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    return salt.hex(), hashlib.pbkdf2_hmac("sha256", password.encode(), salt, it).hex(), it


def _pw_ok(rec, password):
    if not rec or not rec.get("hash"):
        return False
    _, h, _ = _pbkdf(password, rec["salt"], rec.get("iter", ITER))
    return hmac.compare_digest(h, rec["hash"])


def _check_new_password(pw, user):
    if len(pw) < 10:
        raise HTTPError(400, "Use at least 10 characters.")
    if pw.lower() == user.lower() or pw.lower() in ("password12", "1234567890"):
        raise HTTPError(400, "Choose a password that isn't your user name or a common one.")


# ---------------- TOTP (RFC 6238, SHA-1, 6 digits, 30 s) ----------------
def totp_at(secret_b32, counter):
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_check(secret_b32, code, last_counter=-1):
    """Returns the matching time step (±1 step for clock drift), or None. A step already used is refused."""
    code = re.sub(r"\D", "", str(code))
    if len(code) != 6 or not secret_b32:
        return None
    now = int(time.time() // 30)
    for c in (now, now - 1, now + 1):
        if c > last_counter and hmac.compare_digest(totp_at(secret_b32, c), code):
            return c
    return None


def totp_uri(secret, user):
    label = urllib.parse.quote(f"{ISSUER}:{user}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={urllib.parse.quote(ISSUER)}&algorithm=SHA1&digits=6&period=30"


def qr_svg(text):
    import segno
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", xmldecl=False, svgns=True, nl=False, scale=4, border=2,
                                     dark="#111111", light="#ffffff", svgclass="qrsvg", lineclass=None)
    return buf.getvalue().decode()


def _recovery_codes():
    alpha = "abcdefghjkmnpqrstuvwxyz23456789"
    return ["".join(secrets.choice(alpha) for _ in range(4)) + "-" + "".join(secrets.choice(alpha) for _ in range(4)) + "-" +
            "".join(secrets.choice(alpha) for _ in range(2)) for _ in range(10)]


def one_time_password():
    return f"{secrets.choice(WORDS)}-{secrets.choice(WORDS)}-{secrets.randbelow(90) + 10}-{secrets.choice(WORDS)}"


def _device(ua):
    ua = ua or ""
    for k, v in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Phone" if "Mobile" in ua else "Tablet"),
                 ("Windows", "Windows"), ("Macintosh", "Mac"), ("Linux", "Linux"), ("CrOS", "Chromebook")):
        if k in ua:
            return v
    return "Browser"


class Auth:
    def __init__(self):
        os.makedirs(DATA, exist_ok=True)
        self.fails = {}          # (user, ip) -> [times];  ("*", ip) -> [times]
        self.users = _read(USERS_FILE, {})
        self.sessions = _read(SESS_FILE, {})
        self.trusted = _read(TRUST_FILE, {})
        self._migrate()
        self._prune()
        if not self.configured:
            code = None
            try:
                with open(SETUP_FILE) as f:
                    code = f.read().strip()
            except OSError:
                pass
            if not code:
                code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
                fd = os.open(SETUP_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(code)
            log.warning("Pi Pilot is not set up yet. Setup code: %s", code)

    def _migrate(self):
        """A copy from before user accounts: its one password becomes the user 'admin', who sets up two-step at next sign-in."""
        old = _read(OLD_AUTH, None)
        if old and not self.users:
            self.users["admin"] = {"role": "admin", "salt": old["salt"], "hash": old["hash"], "iter": old.get("iter", ITER),
                                   "totp": None, "recovery": [], "created": time.time(), "created_by": "", "must_change": False}
            self._save_users()
            self.sessions = {}
            _write(SESS_FILE, self.sessions)
            os.replace(OLD_AUTH, OLD_AUTH + ".old")
            log.warning("Moved the old single password to the user 'admin'. Two-step sign-in is set up at the next sign-in.")

    # ---------- storage ----------
    @property
    def configured(self):
        return bool(self.users)

    def _save_users(self):
        _write(USERS_FILE, self.users)

    def _save_sessions(self):
        _write(SESS_FILE, self.sessions)

    def _prune(self):
        now = time.time()
        self.sessions = {k: v for k, v in self.sessions.items() if v.get("exp", 0) > now and v.get("user") in self.users}
        self.trusted = {k: v for k, v in self.trusted.items() if v.get("exp", 0) > now and v.get("user") in self.users}

    @staticmethod
    def settings():
        from jobs import appstore
        s = appstore.get("app_settings") or {}
        off = set(s.get("code_off") or ())
        return {"trust_days": int(s.get("trust_days", 0)), "lock": str(s.get("lock", "5/15")),
                "code": {k: k not in off for k in CODE_KEYS}}

    # ---------- lockout ----------
    def _lock_rule(self):
        tries, minutes = (self.settings()["lock"].split("/") + ["15"])[:2]
        return int(tries), int(minutes) * 60

    def _limit(self, user, ip):
        tries, window = self._lock_rule()
        now = time.time()
        for k, cap in (((user, ip), tries), (("*", ip), max(20, tries * 4))):
            recent = [t for t in self.fails.get(k, []) if now - t < window]
            self.fails[k] = recent
            if len(recent) >= cap:
                wait = int(window - (now - recent[0])) // 60 + 1
                raise HTTPError(429, f"Too many wrong tries. Try again in {wait} minute{'s' if wait != 1 else ''}.")

    def _fail(self, user, ip):
        now = time.time()
        self.fails.setdefault((user, ip), []).append(now)
        self.fails.setdefault(("*", ip), []).append(now)

    def _ok(self, user, ip):
        self.fails.pop((user, ip), None)

    # ---------- sessions ----------
    def _new_session(self, user, stage, req, code_t=0.0):
        tok = secrets.token_urlsafe(32)
        life = SESSION_DAYS * 86400 if stage == "full" else PARTIAL_MIN * 60
        self.sessions[_sha(tok)] = {"user": user, "stage": stage, "exp": time.time() + life, "ip": req.client_ip,
                                    "ua": _device(req.headers.get("user-agent")), "t": time.time(), "code_t": code_t}
        self._save_sessions()
        return tok

    def _sess(self, req):
        tok = req.cookies.get(COOKIE)
        if not tok:
            return None, None
        k = _sha(tok)
        s = self.sessions.get(k)
        if s and s["exp"] > time.time() and s.get("user") in self.users:
            return k, s
        return None, None

    def _promote(self, k, s, stage, req=None, code_t=None):
        """Move a session on to the next stage. A finished sign-in gets a new token with a full-length life:
        the caller must send it back as the cookie (the sign-in steps' cookie only lasts a few minutes)."""
        s["stage"] = stage
        tok = None
        if stage == "full":
            s["exp"] = time.time() + SESSION_DAYS * 86400
            tok = secrets.token_urlsafe(32)
            self.sessions.pop(k, None)
            self.sessions[_sha(tok)] = s
            u = self.users[s["user"]]
            u["last"] = {"t": time.time(), "ip": s["ip"], "ua": s.get("ua", "")}
            self._save_users()
        if code_t is not None:
            s["code_t"] = code_t
        self._save_sessions()
        return tok

    def end_sessions(self, user, keep=None):
        self.sessions = {k: v for k, v in self.sessions.items() if v.get("user") != user or k == keep}
        self.trusted = {k: v for k, v in self.trusted.items() if v.get("user") != user}
        self._save_sessions()
        _write(TRUST_FILE, self.trusted)

    @staticmethod
    def cookie(tok, clear=False, partial=False):
        if clear:
            return f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
        age = PARTIAL_MIN * 60 if partial else SESSION_DAYS * 86400
        return f"{COOKIE}={tok}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}"

    def _trusted(self, req, user):
        tok = req.cookies.get(TRUST_COOKIE)
        t = self.trusted.get(_sha(tok)) if tok else None
        return bool(t and t["user"] == user and t["exp"] > time.time())

    def _trust_cookie(self, user):
        days = self.settings()["trust_days"]
        if not days:
            return None
        tok = secrets.token_urlsafe(32)
        self.trusted[_sha(tok)] = {"user": user, "exp": time.time() + days * 86400}
        _write(TRUST_FILE, self.trusted)
        return f"{TRUST_COOKIE}={tok}; Path=/; HttpOnly; SameSite=Strict; Max-Age={days * 86400}"

    # ---------- sign-in steps ----------
    def _next_stage(self, u, req, name):
        if u.get("must_change"):
            return "change"
        if not u.get("totp"):
            # Read Only users may go without two-step sign-in; admins never
            return "full" if u["role"] == "ro" and u.get("totp_skip") else "setup"
        if self._trusted(req, name):
            return "full"
        return "code"

    def login(self, name, password, req):
        name = name.strip().lower()
        ip = req.client_ip
        self._limit(name, ip)
        u = self.users.get(name)
        if not u or not u.get("hash"):
            _pbkdf(password, DUMMY_SALT)    # same work as a real check, so the time taken never tells which names exist
        ok = _pw_ok(u, password)
        used_otp = False
        if not ok and u and u.get("otp") and u["otp"]["exp"] > time.time() and _pw_ok(u["otp"], password):
            ok, used_otp = True, True
        if not ok:
            self._fail(name, ip)
            raise HTTPError(403, "Wrong user name or password")
        self._ok(name, ip)
        if used_otp:
            u["must_change"] = True
            self._save_users()
        stage = self._next_stage(u, req, name)
        return self._new_session(name, stage, req), stage

    def setup(self, code, name, password, req):
        ip = req.client_ip
        self._limit("*setup", ip)
        if self.configured:
            raise HTTPError(409, "Already set up")
        try:
            with open(SETUP_FILE) as f:
                want = f.read().strip()
        except OSError:
            want = ""
        if not want or not hmac.compare_digest(code.strip().upper(), want):
            self._fail("*setup", ip)
            raise HTTPError(403, "That setup code is not right. It is in Pi Pilot's log: docker logs pi-pilot, or the window run.ps1 opened")
        name = name.strip().lower()
        if not NAME_RX.fullmatch(name):
            raise HTTPError(400, "User names are 2–32 lower-case letters, digits, dots, dashes or underscores, starting with a letter.")
        _check_new_password(password, name)
        salt, h, it = _pbkdf(password)
        self.users[name] = {"role": "admin", "salt": salt, "hash": h, "iter": it, "totp": None, "recovery": [],
                            "created": time.time(), "created_by": "", "must_change": False}
        self._save_users()
        os.remove(SETUP_FILE)
        return self._new_session(name, "setup", req)

    # ---------- middleware ----------
    async def middleware(self, req, needs_auth):
        # the role checks below compare path prefixes: never let "..", "." or "//" bend a path past them
        dp = urllib.parse.unquote(req.path)
        if "/../" in dp + "/" or "/./" in dp + "/" or "//" in dp or "\\" in dp or any(ord(c) < 32 or ord(c) == 127 for c in dp):
            raise HTTPError(400, "Bad path")
        if req.method not in ("GET", "HEAD") and req.headers.get("x-pipilot") != "1":
            raise HTTPError(403, "Missing request header")
        k, s = self._sess(req)
        req.session_key, req.session = k, s
        req.user = s["user"] if s else None
        req.role = self.users[s["user"]]["role"] if s else None
        if not needs_auth:
            return None
        if s and s["stage"] == "full":
            p = req.path
            if req.role == "admin" and not self.users[s["user"]].get("totp"):
                # never an admin page without two-step sign-in, however the account got here
                self.end_sessions(s["user"])
                raise HTTPError(401, "Sign in again to set up two-step sign-in")
            if req.role != "admin":
                if req.method not in ("GET", "HEAD") and not p.startswith(RO_ALLOWED_POST):
                    raise HTTPError(403, "Read-only users can't make changes")
                if (p.startswith(RO_BLOCKED_GET) or p.endswith("/logs.txt")) and p not in RO_OPEN_GET:
                    raise HTTPError(403, "Read-only users can't open this")
                req.redact = ()   # every reply to a Read Only user has addresses blanked
            elif req.method not in ("GET", "HEAD"):
                g = await code_group(req)
                fresh = SECURITY_FRESH if p == "/api/app/security" else STEPUP_SEC
                if g and (g == "*" or self.settings()["code"].get(g, True)) and time.time() - s.get("code_t", 0) > fresh:
                    return json_response({"error": "Enter a code from your authenticator app to do this", "need_code": True}, 401)
            return None
        if req.path.startswith("/api/"):
            raise HTTPError(401, "Sign in first")
        return Response(302, b"", "text/plain", {"Location": "/login"})


auth = Auth()


def _user_view(name, u, me):
    otp = u.get("otp") or {}
    return {"name": name, "role": u["role"], "me": name == me, "totp": bool(u.get("totp")), "recovery_left": len(u.get("recovery") or []),
            "created": u.get("created"), "created_by": u.get("created_by", ""), "last": u.get("last"),
            "pending": bool(u.get("must_change") or (not u.get("totp") and not (u["role"] == "ro" and u.get("totp_skip")))),
            "totp_skip": bool(u["role"] == "ro" and u.get("totp_skip") and not u.get("totp")),
            "servers": list(u.get("servers") or []) if u["role"] == "ro" else None,
            "otp_exp": otp.get("exp") if otp.get("exp", 0) > time.time() else None}


def allowed_servers(user):
    """Server ids a user may open: every server for an admin, only the ones an admin chose for Read Only."""
    import servers as srv   # late: servers doesn't need auth, auth needs the registry only here
    u = auth.users.get(user) or {}
    ids = list(srv.registry.servers)
    return ids if u.get("role") == "admin" else [i for i in (u.get("servers") or []) if i in srv.registry.servers]


def _server_ids(b):
    import servers as srv
    ids = b.get("servers")
    if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
        raise HTTPError(400, "Choose the servers as a list")
    bad = [i for i in ids if i not in srv.registry.servers]
    if bad:
        raise HTTPError(400, "One of those servers isn't in Pi Pilot")
    return list(dict.fromkeys(ids))


def _admins_with_2fa(exclude=None):
    return [n for n, u in auth.users.items() if u["role"] == "admin" and u.get("totp") and n != exclude]


def register(app):
    def need(req, *stages):
        k, s = auth._sess(req)
        if not s or s["stage"] not in stages:
            raise HTTPError(401, "Start again from the sign-in page")
        return k, s

    def reply(data, tok=None, partial=False, extra=None):
        hdr = {}
        cookies = []
        if tok:
            cookies.append(Auth.cookie(tok, partial=partial))
        if extra:
            cookies.append(extra)
        if cookies:
            hdr["Set-Cookie"] = cookies     # web.send writes one header line per cookie
        return json_response(data, headers=hdr)

    @app.route("GET", "/api/auth/state", auth=False)
    async def state(req):
        _, s = auth._sess(req)
        out = {"configured": auth.configured, "stage": s["stage"] if s else None}
        if s:
            u = auth.users[s["user"]]
            out.update(user=s["user"], role=u["role"], totp=bool(u.get("totp")), recovery_left=len(u.get("recovery") or []),
                       totp_optional=u["role"] == "ro",
                       fresh=time.time() - s.get("code_t", 0) < STEPUP_SEC)
        return json_response(out)

    @app.route("POST", "/api/auth/setup", auth=False)
    async def setup(req):
        b = await req.json()
        tok = auth.setup(str(b.get("code", "")), str(b.get("user", "")), str(b.get("password", "")), req)
        return reply({"ok": True, "stage": "setup"}, tok, partial=True)

    @app.route("POST", "/api/auth/login", auth=False)
    async def login(req):
        b = await req.json()
        tok, stage = auth.login(str(b.get("user", "")), str(b.get("password", "")), req)
        if stage == "full":
            k = _sha(tok)
            tok = auth._promote(k, auth.sessions[k], "full")
        return reply({"ok": True, "stage": stage}, tok, partial=stage != "full")

    @app.route("POST", "/api/auth/first-password", auth=False)
    async def first_password(req):
        k, s = need(req, "change")
        b = await req.json()
        u = auth.users[s["user"]]
        pw = str(b.get("password", ""))
        _check_new_password(pw, s["user"])
        if u.get("otp") and _pw_ok(u["otp"], pw):
            raise HTTPError(400, "Choose a new password, not the one-time one.")
        u["salt"], u["hash"], u["iter"] = _pbkdf(pw)
        u["must_change"], u["otp"] = False, None
        u["pw_changed"] = time.time()
        auth._save_users()
        stage = auth._next_stage(u, req, s["user"])
        tok = auth._promote(k, s, stage)
        return reply({"ok": True, "stage": stage}, tok)

    @app.route("POST", "/api/auth/totp/new", auth=False)
    async def totp_new(req):
        """Start setting up an authenticator: during first sign-in, or (with a fresh code) to move to a new phone."""
        k, s = need(req, "setup", "full")
        has = bool(auth.users[s["user"]].get("totp"))
        if s["stage"] == "full" and has and time.time() - s.get("code_t", 0) > STEPUP_SEC:
            return json_response({"error": "Enter a code from your current authenticator app first", "need_code": True}, 401)
        secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
        s["pending_totp"] = secret
        auth._save_sessions()
        uri = totp_uri(secret, s["user"])
        return json_response({"secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "uri": uri,
                              "qr": qr_svg(uri), "account": f"{ISSUER} · {s['user']}"})

    @app.route("POST", "/api/auth/totp/verify", auth=False)
    async def totp_verify(req):
        k, s = need(req, "setup", "full")
        b = await req.json()
        secret = s.get("pending_totp")
        if not secret:
            raise HTTPError(400, "Start the set-up again")
        auth._limit(s["user"], req.client_ip)
        c = totp_check(secret, b.get("code", ""))
        if c is None:
            auth._fail(s["user"], req.client_ip)
            raise HTTPError(403, "That code doesn't match. Check the phone's clock and try the next code.")
        u = auth.users[s["user"]]
        first = not u.get("totp")
        u["totp"], u["totp_last"] = secret, c
        u.pop("totp_skip", None)
        s.pop("pending_totp", None)
        codes = None
        if first or not u.get("recovery"):
            codes = _recovery_codes()
            u["recovery"] = [_sha(x) for x in codes]
        auth._save_users()
        tok = auth._promote(k, s, "full", code_t=time.time())
        return reply({"ok": True, "recovery": codes}, tok, extra=auth._trust_cookie(s["user"]) if first else None)

    @app.route("POST", "/api/auth/totp/skip", auth=False)
    async def totp_skip(req):
        """Read Only users may sign in without two-step sign-in. Admins can't skip it."""
        k, s = need(req, "setup")
        u = auth.users[s["user"]]
        if u["role"] != "ro":
            raise HTTPError(403, "Admins must set up two-step sign-in")
        u["totp_skip"] = True
        auth._save_users()
        log.info("%s (read only) chose to sign in without two-step sign-in", s["user"])
        tok = auth._promote(k, s, "full")
        return reply({"ok": True}, tok)

    @app.route("POST", "/api/auth/totp/off")
    async def totp_off(req):
        """A Read Only user turns their own two-step sign-in off (with a fresh code)."""
        u = auth.users[req.user]
        if u["role"] != "ro":
            raise HTTPError(403, "Admins can't turn two-step sign-in off")
        if not u.get("totp"):
            return json_response({"ok": True})
        if time.time() - req.session.get("code_t", 0) > STEPUP_SEC:
            return json_response({"error": "Enter a code from your authenticator app to do this", "need_code": True}, 401)
        u["totp"], u["recovery"], u["totp_last"], u["totp_skip"] = None, [], -1, True
        auth._save_users()
        auth.trusted = {k2: v for k2, v in auth.trusted.items() if v.get("user") != req.user}
        _write(TRUST_FILE, auth.trusted)
        log.info("%s (read only) turned two-step sign-in off", req.user)
        return json_response({"ok": True})

    @app.route("POST", "/api/auth/code", auth=False)
    async def code(req):
        k, s = need(req, "code")
        b = await req.json()
        u = auth.users[s["user"]]
        auth._limit(s["user"], req.client_ip)
        c = totp_check(u.get("totp"), b.get("code", ""), u.get("totp_last", -1))
        if c is None:
            auth._fail(s["user"], req.client_ip)
            raise HTTPError(403, "That code isn't right, or it was already used. Wait for the next one.")
        auth._ok(s["user"], req.client_ip)
        u["totp_last"] = c
        auth._save_users()
        tok = auth._promote(k, s, "full", code_t=time.time())
        return reply({"ok": True}, tok, extra=auth._trust_cookie(s["user"]))

    @app.route("POST", "/api/auth/recovery", auth=False)
    async def recovery(req):
        k, s = need(req, "code")
        b = await req.json()
        u = auth.users[s["user"]]
        auth._limit(s["user"], req.client_ip)
        h = _sha(re.sub(r"\s", "", str(b.get("code", "")).lower()))
        if h not in (u.get("recovery") or []):
            auth._fail(s["user"], req.client_ip)
            raise HTTPError(403, "That recovery code isn't right, or it was already used.")
        u["recovery"].remove(h)
        auth._save_users()
        tok = auth._promote(k, s, "full", code_t=time.time())
        return reply({"ok": True, "left": len(u["recovery"])}, tok)

    @app.route("POST", "/api/auth/stepup")
    async def stepup(req):
        u = auth.users[req.user]
        b = await req.json()
        auth._limit(req.user, req.client_ip)
        c = totp_check(u.get("totp"), b.get("code", ""), u.get("totp_last", -1))
        if c is None:
            auth._fail(req.user, req.client_ip)
            raise HTTPError(403, "That code isn't right, or it was already used. Wait for the next one.")
        u["totp_last"] = c
        auth._save_users()
        req.session["code_t"] = time.time()
        auth._save_sessions()
        return json_response({"ok": True})

    @app.route("POST", "/api/auth/logout", auth=False)
    async def logout(req):
        k, _ = auth._sess(req)
        if k:
            auth.sessions.pop(k, None)
            auth._save_sessions()
        return json_response({"ok": True}, headers={"Set-Cookie": Auth.cookie("", clear=True)})

    @app.route("POST", "/api/auth/password")
    async def password(req):
        b = await req.json()
        u = auth.users[req.user]
        auth._limit(req.user, req.client_ip)
        if not _pw_ok(u, str(b.get("current", ""))):
            auth._fail(req.user, req.client_ip)
            raise HTTPError(403, "The current password is not right")
        new = str(b.get("new", ""))
        _check_new_password(new, req.user)
        u["salt"], u["hash"], u["iter"] = _pbkdf(new)
        u["pw_changed"] = time.time()
        auth._save_users()
        auth.end_sessions(req.user, keep=req.session_key)
        return json_response({"ok": True})

    @app.route("POST", "/api/auth/signout-everywhere")
    async def signout_all(req):
        auth.end_sessions(req.user, keep=req.session_key)
        return json_response({"ok": True})

    # ---------- managing users (admins) ----------
    def target(req):
        name = req.params["name"]
        if name not in auth.users:
            raise HTTPError(404, "No such user")
        return name, auth.users[name]

    @app.route("GET", "/api/app/users")
    async def users(req):
        return json_response({"users": [_user_view(n, u, req.user) for n, u in sorted(auth.users.items())],
                              "settings": auth.settings(),
                              "code_groups": [[t, [list(x) for x in g]] for t, g in CODE_GROUPS]})

    @app.route("POST", "/api/app/users")
    async def add_user(req):
        b = await req.json()
        name = str(b.get("name", "")).strip().lower()
        role = b.get("role")
        if not NAME_RX.fullmatch(name):
            raise HTTPError(400, "User names are 2–32 lower-case letters, digits, dots, dashes or underscores, starting with a letter.")
        if name in auth.users:
            raise HTTPError(409, f"There's already a user called {name}")
        if role not in ("admin", "ro"):
            raise HTTPError(400, "Choose Admin or Read Only")
        chosen = _server_ids(b) if role == "ro" else None
        pw = one_time_password()
        salt, h, it = _pbkdf(pw)
        auth.users[name] = {"role": role, "salt": "", "hash": "", "iter": ITER, "totp": None, "recovery": [],
                            "created": time.time(), "created_by": req.user, "must_change": True,
                            "otp": {"salt": salt, "hash": h, "iter": it, "exp": time.time() + 86400}}
        if role == "ro":
            auth.users[name]["servers"] = chosen
        auth._save_users()
        log.info("%s added user %s (%s)", req.user, name, role)
        return json_response({"ok": True, "password": pw})

    @app.route("POST", "/api/app/users/{name}/servers")
    async def set_servers(req):
        name, u = target(req)
        if u["role"] != "ro":
            raise HTTPError(409, "Admins can open every server")
        u["servers"] = _server_ids(await req.json())
        auth._save_users()
        log.info("%s set %s's servers to %s", req.user, name, ", ".join(u["servers"]) or "none")
        return json_response({"ok": True})

    @app.route("POST", "/api/app/users/{name}/role")
    async def set_role(req):
        name, u = target(req)
        role = (await req.json()).get("role")
        if role not in ("admin", "ro"):
            raise HTTPError(400, "Choose Admin or Read Only")
        if name == req.user:
            raise HTTPError(409, "You can't change your own role")
        if role == "ro" and u["role"] == "admin" and not _admins_with_2fa(exclude=name):
            raise HTTPError(409, "Keep at least one admin with two-step sign-in")
        u["role"] = role
        if role == "ro":
            u.setdefault("servers", [])   # a new Read Only user sees no server until an admin chooses some
        if role == "admin":
            u.pop("totp_skip", None)
            if not u.get("totp"):
                auth.end_sessions(name)   # their next sign-in sets up two-step before any admin page opens
        auth._save_users()
        return json_response({"ok": True})

    @app.route("POST", "/api/app/users/{name}/reset-2fa")
    async def reset_2fa(req):
        name, u = target(req)
        if name == req.user:
            raise HTTPError(409, "Use Move Two-Step To A New Phone for your own account")
        u["totp"], u["recovery"], u["totp_last"] = None, [], -1
        auth._save_users()
        auth.end_sessions(name)
        return json_response({"ok": True})

    @app.route("POST", "/api/app/users/{name}/one-time-password")
    async def new_otp(req):
        name, u = target(req)
        if name == req.user:
            raise HTTPError(409, "Use Change Password for your own account")
        pw = one_time_password()
        salt, h, it = _pbkdf(pw)
        u["otp"] = {"salt": salt, "hash": h, "iter": it, "exp": time.time() + 86400}
        u["must_change"] = True
        auth._save_users()
        auth.end_sessions(name)
        return json_response({"ok": True, "password": pw})

    @app.route("POST", "/api/app/users/{name}/signout")
    async def user_signout(req):
        name, _ = target(req)
        auth.end_sessions(name, keep=req.session_key if name == req.user else None)
        return json_response({"ok": True})

    @app.route("POST", "/api/app/users/{name}/remove")
    async def remove_user(req):
        name, u = target(req)
        if name == req.user:
            raise HTTPError(409, "You can't remove yourself")
        if u["role"] == "admin" and not _admins_with_2fa(exclude=name):
            raise HTTPError(409, "Keep at least one admin with two-step sign-in")
        auth.users.pop(name)
        auth._save_users()
        auth.end_sessions(name)
        log.info("%s removed user %s", req.user, name)
        return json_response({"ok": True})

    @app.route("POST", "/api/app/security")
    async def security(req):
        from jobs import appstore
        b = await req.json()
        s = appstore.get("app_settings") or {}
        if "trust_days" in b:
            if int(b["trust_days"]) not in (0, 7, 30):
                raise HTTPError(400, "Trust a device for Never, 7 or 30 days")
            s["trust_days"] = int(b["trust_days"])
        if "lock" in b:
            if b["lock"] not in ("5/15", "3/30", "10/5"):
                raise HTTPError(400, "Unknown lock rule")
            s["lock"] = b["lock"]
        if "code" in b:
            c = b["code"]
            if not isinstance(c, dict) or any(k not in CODE_KEYS or not isinstance(v, bool) for k, v in c.items()):
                raise HTTPError(400, "Unknown task group")
            off = set(s.get("code_off") or ()) - {k for k, v in c.items() if v}
            off |= {k for k, v in c.items() if not v}
            s["code_off"] = sorted(off)
        s.pop("stepup", None)
        appstore.put("app_settings", s)
        return json_response(auth.settings())
