"""The servers Pi Pilot manages, and adding them.

Each server has a folder under DATA/servers/<id>: its recorded identity
(known_hosts), its settings and history, and, when you gave your own private
key, that key (owner-only). Servers added with a password use Pi Pilot's own
key instead: the password signs in once, adds the key to the server's
authorized_keys (locked to this app's address), and is then forgotten.
"""
import asyncio
import logging
import os
import re
import secrets
import shutil
import time

import asyncssh

import ctx
import spa
import timing
import version
from host import Host, HostError, KEY, q
from jobs import DATA, Jobs, Store, appstore, app_jobs
from live import Live
from web import HTTPError, SSE, json_response

log = logging.getLogger("pipilot.servers")
SDIR = os.path.join(DATA, "servers")


def _pub_line():
    with open(KEY + ".pub") as f:
        return f.read().strip()


def app_key_line(src_ip):
    """The authorized_keys line for Pi Pilot's key: only from this app's address, no forwarding."""
    kt, kb = _pub_line().split()[:2]
    return f'restrict,pty,from="{src_ip}" {kt} {kb} pi-pilot'


def fingerprint(path_or_key):
    k = asyncssh.read_public_key(path_or_key) if isinstance(path_or_key, str) else path_or_key
    return k.get_fingerprint("sha256")


class Server:
    def __init__(self, cfg):
        self.cfg = cfg
        self.id = cfg["id"]
        self.dir = os.path.join(SDIR, self.id)
        os.makedirs(self.dir, exist_ok=True)
        self.store = Store(self.dir)
        self.jobs = Jobs()
        self.cache = {}
        self.terms = {}
        self.tasks = []
        self.removed = False
        self.host = Host(self.host_cfg())
        self.live = Live(self)

    @property
    def name(self):
        return self.cfg.get("name") or self.cfg["host"]

    def host_cfg(self):
        c = self.cfg
        key = c.get("key_path") or (os.path.join(self.dir, "id") if c.get("auth") == "key" else KEY)
        known = c.get("known_path") or os.path.join(self.dir, "known_hosts")
        keys = spa.load_keys(self.dir) if c.get("spa") else None
        return {"host": c["host"], "port": int(c.get("port", 22)), "user": c["user"], "key": key, "known": known,
                "spa": {**c["spa"], **keys} if keys else None}

    def refresh_cfg(self):
        self.host.cfg = self.host_cfg()

    def start(self):
        import api_extra
        import api_maint
        import alerts
        import autoupd

        async def first():
            try:
                await self.host.ping()
                api_maint.attach_running_apt()
                import api_core
                await api_core.device_info()    # learns (and remembers) its processor and whether it has Docker
            except Exception as e:  # noqa: BLE001
                log.info("%s: first contact: %s", self.name, e)
        for fn in (self.live.run, api_maint.backup_scheduler, api_extra.health_loop, api_extra.undervolt_watch, api_extra.oc_watch, autoupd.scheduler, alerts.loop, first):
            self.tasks.append(ctx.run_for(self, fn))

    async def stop(self):
        self.removed = True
        for t in self.tasks:
            t.cancel()
        for t in list(self.terms.values()):
            try:
                t.proc.close()
            except Exception:  # noqa: BLE001
                pass
        await self.host.close()

    def status(self):
        h, lv = self.host, self.live
        last = lv.last or {}
        mem = last.get("mem") or {}
        notes = [n for n in (self.store.get("notes") or []) if not n.get("read")]   # same count as the bell inside the tab
        worst = "bad" if any(n["level"] == "bad" for n in notes) else "warn" if any(n["level"] == "warn" for n in notes) else None
        cpu = last.get("cpu")
        if isinstance(cpu, dict):
            cpu = cpu.get("total")
        fresh = time.time() - lv.last_rx < max(30, (lv.interval or 5) * 4)
        online = h.connected and (fresh or lv.running or bool(lv.limited))
        inf = (self.cache.get("info") or {}).get("v") or {}   # what the server said about itself, when the tab has been opened
        return {
            "id": self.id, "name": self.name, "host": self.cfg["host"], "port": int(self.cfg.get("port", 22)), "user": self.cfg["user"],
            "auth": self.cfg.get("auth", "app"), "spa": bool(self.cfg.get("spa")), "spa_cfg": self.cfg.get("spa") or None,
            "watch": self.cfg.get("watch", True), "os": self.cfg.get("os") or inf.get("os", ""), "os_id": self.cfg.get("os_id") or inf.get("os_id", ""),
            "kind": self.cfg.get("kind") or ("pi" if inf.get("pi") else ""), "added": self.cfg.get("added"),
            # Docker: what the server said once its tab opened, else what the Add Server check found
            "docker": bool(inf.get("docker")) if inf else self.cfg.get("docker"),   # None: not known yet
            "online": bool(online), "error": "" if online else (lv.error or h.last_error), "down_since": h.down_since,
            "rtt": h.rtt_ms, "rate": lv.interval, "cpu": cpu, "temp": last.get("temp"),
            "mem": round(100 - mem.get("avail", 0) * 100 / mem["total"]) if mem.get("total") else None,
            "alerts": len(notes), "alert_level": worst, "health": self.cache.get("health"), "limited": lv.limited,
        }


class Registry:
    def __init__(self):
        self.servers = {}

    def load(self):
        cfgs = appstore.get("servers") or []
        if not cfgs:
            cfgs = self._legacy()
        for c in cfgs:
            self.servers[c["id"]] = Server(c)

    def _legacy(self):
        """A copy set up before Pi Pilot handled several servers: turn its one server into the first entry."""
        h = os.environ.get("PIPILOT_HOST")
        known = os.environ.get("PIPILOT_KNOWN_HOSTS", os.path.join(DATA, "known_hosts"))
        if not h or not os.path.exists(KEY) or not os.path.exists(known):
            return []
        sid = "rpisd"
        cfg = {"id": sid, "name": os.environ.get("PIPILOT_NAME", "This Server"), "host": h, "port": int(os.environ.get("PIPILOT_PORT", "22")),
               "user": os.environ.get("PIPILOT_USER", "pi"), "auth": "app", "known_path": known, "watch": True, "added": time.time(),
               "kind": "pi", "os_id": "debian"}
        d = os.path.join(SDIR, sid)
        os.makedirs(d, exist_ok=True)
        for f in os.listdir(DATA):
            if f.endswith(".json") and f not in ("servers.json", "users.json", "sessions.json", "app_settings.json", "self_pub.json",
                                                 "auth.json", "trusted.json"):
                shutil.move(os.path.join(DATA, f), os.path.join(d, f))
        appstore.put("servers", [cfg])
        log.warning("Moved the single-server set-up into the server list as %s", cfg["name"])
        return [cfg]

    def save(self):
        appstore.put("servers", [s.cfg for s in self.servers.values()])

    def get(self, sid):
        return self.servers.get(sid)

    def start_all(self):
        for s in self.servers.values():
            s.start()

    def add(self, cfg):
        s = Server(cfg)
        for cb in ON_ADD:
            cb(s)
        self.servers[s.id] = s
        self.save()
        s.start()
        return s

    async def remove(self, sid):
        s = self.servers.pop(sid, None)
        if not s:
            return
        self.save()
        await s.stop()
        shutil.rmtree(s.dir, ignore_errors=True)


registry = Registry()
ON_ADD = []          # callbacks for a newly added server (set up by server.py)


# ---------------- adding a server ----------------
def _clean(b, old_keys=None):
    name = str(b.get("name") or "").strip()[:40]
    host = str(b.get("host") or "").strip()
    user = str(b.get("user") or "").strip()
    try:
        port = int(b.get("port") or 22)
    except (TypeError, ValueError):
        raise HTTPError(400, "The SSH port must be a number") from None
    if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]{1,253}", host):
        raise HTTPError(400, "Enter the server's address: an IP address or a host name")
    host = host.strip("[]")
    if not re.fullmatch(r"[a-z_][A-Za-z0-9_.\-]{0,31}", user):
        raise HTTPError(400, "Enter the user name to sign in as")
    if not 1 <= port <= 65535:
        raise HTTPError(400, "The SSH port must be between 1 and 65535")
    if name and not re.fullmatch(r"[^\x00-\x1f<>\"]{1,40}", name):
        raise HTTPError(400, "The name can't contain < > or quotes")
    auth = b.get("auth")
    if auth not in ("password", "key"):
        raise HTTPError(400, "Choose Password or Private Key")
    try:
        spa_cfg, spa_keys = spa.validate(b.get("spa"), old_keys)
    except spa.SpaError as e:
        raise HTTPError(400, str(e)) from None
    return {"name": name or host, "host": host, "port": port, "user": user, "auth": auth, "spa": spa_cfg, "spa_keys": spa_keys}


def _known_line(host, port, key):
    pat = host if port == 22 else f"[{host}]:{port}"
    return pat + " " + key.export_public_key("openssh").decode().strip().split("\n")[0] + "\n"


async def connect_flow(job, b, save):
    """Test (save=False) or add (save=True) a server, or with b["sid"] test or save new connection details
    for a server already in the list (its id, history and settings stay). Each step reports to the job."""
    edit = registry.get(str(b.get("sid") or "")) if b.get("sid") else None
    if b.get("sid") and not edit:
        raise HostError("That server isn't in the list any more")
    if edit and b.get("auth") == "keep":
        b = {**b, "auth": "key"}          # sign in with the key it already uses
        keep_key = edit.host.cfg["key"]
    else:
        keep_key = None
    c = _clean(b, spa.load_keys(edit.dir) if edit else None)
    pw = str(b.get("password") or "")
    keytext = str(b.get("key") or "")
    passphrase = str(b.get("passphrase") or "") or None
    expect_fp = str(b.get("expect_fp") or "")
    steps = ["knock", "connect", "host", "signin", "key", "detect"]
    for st in steps:
        job.progress.setdefault("steps", {})[st] = {"state": "wait", "text": ""}

    def step(name, state, text=""):
        job.progress["steps"][name] = {"state": state, "text": text}
        job.set()

    for s in registry.servers.values():
        if s is not edit and s.cfg["host"] == c["host"] and int(s.cfg.get("port", 22)) == c["port"] and s.cfg["user"] == c["user"]:
            raise HostError(f"{c['user']}@{c['host']} is already in the list as {s.name}")

    client_key = None
    if keep_key:
        pass
    elif c["auth"] == "key":
        if not keytext.strip():
            raise HostError("Paste the private key, or choose its file")
        try:
            client_key = asyncssh.import_private_key(keytext.strip() + "\n", passphrase)
        except (asyncssh.KeyImportError, asyncssh.KeyEncryptionError) as e:
            m = str(e)
            if "requires bcrypt" in m:
                raise HostError("Keys with a passphrase need the bcrypt library, which this copy of Pi Pilot is missing") from e
            if "must be specified" in m:
                raise HostError("This key has a passphrase: enter it under the key") from e
            if isinstance(e, asyncssh.KeyEncryptionError) or "decrypt" in m.lower() or "passphrase" in m.lower():
                raise HostError("Wrong passphrase for this key") from e
            raise HostError(f"That private key can't be read ({m})") from e
    elif not pw:
        raise HostError("Enter the password. It's used once and not kept.")

    kn = c["spa"]
    door = {"host": c["host"], "port": c["port"], "spa": {**kn, **c["spa_keys"]} if kn else None}

    async def knock():
        await spa.knock(door)

    if kn:
        step("knock", "run")
        try:
            allow = await spa.send(door["spa"], c["host"], c["port"])
        except (OSError, spa.SpaError) as e:
            step("knock", "fail", str(e))
            raise HostError(f"Couldn't send the fwknop packet: {e}") from e
        await asyncio.sleep(kn["wait_ms"] / 1000)
        step("knock", "ok", f"{kn['proto'].upper()} {kn['port']} · opens tcp/{kn.get('open') or c['port']} for " + ("the packet's source" if allow == "0.0.0.0" else allow))
    else:
        step("knock", "skip", "Off")

    step("connect", "run")
    t0 = time.monotonic()
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(c["host"], c["port"]), 8)
        w.close()
    except (OSError, asyncio.TimeoutError) as e:
        step("connect", "fail", "No answer" if isinstance(e, asyncio.TimeoutError) else str(e))
        raise HostError(f"Can't reach {c['host']} port {c['port']}" + (" (did fwknopd accept the packet? Check its keys and port)" if kn else "")) from e
    step("connect", "ok", f"{round((time.monotonic() - t0) * 1000)} ms")

    step("host", "run")
    if kn:
        await knock()
    try:
        hk = await asyncio.wait_for(asyncssh.get_server_host_key(c["host"], c["port"]), 15)
    except Exception as e:  # noqa: BLE001
        step("host", "fail", str(e))
        raise HostError(f"The server didn't answer as an SSH server: {e}") from e
    if hk is None:
        raise HostError("The server didn't show an identity key")
    fp = hk.get_fingerprint("sha256")
    if expect_fp and expect_fp != fp:
        step("host", "fail", fp)
        raise HostError("The server's identity changed since the test. Check it before adding.")
    step("host", "ok", f"{hk.get_algorithm()} {fp}")
    job.progress["fp"] = fp

    tmpdir = os.path.join(SDIR, ".new-" + secrets.token_hex(4))
    os.makedirs(tmpdir, exist_ok=True)
    known = os.path.join(tmpdir, "known_hosts")
    with open(known, "w") as f:
        f.write(_known_line(c["host"], c["port"], hk))
    try:
        step("signin", "run")
        if kn:
            await knock()
        kw = {"known_hosts": known, "agent_path": None, "username": c["user"], "port": c["port"]}
        if client_key or keep_key:
            kw.update(client_keys=[client_key or keep_key], password=None)
        else:
            kw.update(client_keys=None, password=pw, kbdint_auth=True)
        try:
            conn = await asyncio.wait_for(asyncssh.connect(c["host"], **kw), 20)
        except asyncssh.PermissionDenied as e:
            step("signin", "fail", "Not accepted")
            raise HostError("The server didn't accept that " + ("key" if client_key or keep_key else "password") + f" for {c['user']}") from e
        except Exception as e:  # noqa: BLE001
            step("signin", "fail", str(e))
            raise HostError(f"Sign-in failed: {e}") from e
        step("signin", "ok", f"as {c['user']}")
        async with conn:
            if c["auth"] == "password" and save:
                step("key", "run")
                src = (await conn.run("printf '%s' \"${SSH_CLIENT%% *}\"", check=False)).stdout.strip()
                if not re.fullmatch(r"[0-9A-Fa-f.:]{2,45}", src or ""):
                    raise HostError("Couldn't tell which address this app connects from")
                line = app_key_line(src)
                kb = line.split()[-2]
                r = await conn.run("umask 077; mkdir -p ~/.ssh && touch ~/.ssh/authorized_keys && "
                                   f"(grep -qF {q(kb)} ~/.ssh/authorized_keys || printf '%s\\n' {q(line)} >> ~/.ssh/authorized_keys)", check=False)
                if r.exit_status != 0:
                    step("key", "fail", (r.stderr or "").strip()[:120])
                    raise HostError("Couldn't add Pi Pilot's key: " + ((r.stderr or "").strip() or f"exit {r.exit_status}"))
                # prove the key works on its own before the password is dropped
                try:
                    if kn:
                        await knock()
                    c2 = await asyncio.wait_for(asyncssh.connect(c["host"], port=c["port"], username=c["user"], client_keys=[KEY],
                                                                 known_hosts=known, agent_path=None, password=None), 20)
                    c2.close()
                except Exception as e:  # noqa: BLE001
                    step("key", "fail", "Added, but signing in with it failed")
                    raise HostError(f"Pi Pilot's key was added, but the server won't accept it ({e}). "
                                    "Its SSH settings may not allow keys.") from e
                step("key", "ok", f"Locked to {src}; password forgotten")
            elif c["auth"] == "password":
                step("key", "skip", "Added when you press Add Server")
            else:
                step("key", "skip", "Using the current key" if keep_key else "Using your key")

            step("detect", "run")
            r = await conn.run(r"""
. /etc/os-release 2>/dev/null; printf 'os\t%s\nos_id\t%s\n' "$PRETTY_NAME" "$ID"
printf 'hostname\t%s\n' "$(hostname)"
printf 'arch\t%s\n' "$(uname -m)"
command -v python3 >/dev/null && echo 'python3	yes'
sudo -n true 2>/dev/null && echo 'sudo	yes'
command -v docker >/dev/null && echo 'docker	yes'
command -v vcgencmd >/dev/null || test -e /usr/bin/vcgencmd && echo 'pi	yes'
for f in ufw nft; do PATH=$PATH:/usr/sbin:/sbin command -v $f >/dev/null && printf 'fw\t%s\n' $f; done
""", check=False)
            d = {}
            for ln in (r.stdout or "").splitlines():
                k, _, v = ln.partition("\t")
                if k == "fw":
                    d.setdefault("fw", []).append(v)
                elif k:
                    d[k] = v
            found = [d.get("os") or "Linux"]
            if d.get("docker"):
                found.append("Docker")
            found += d.get("fw", [])[:1]
            missing = []
            if not d.get("python3"):
                missing.append("no python3: live readings won't run")
            if not d.get("sudo"):
                missing.append("no passwordless sudo: root actions won't work")
            step("detect", "warn" if missing else "ok", ", ".join(found) + ((" · " + "; ".join(missing)) if missing else ""))
            job.progress["found"] = d
    finally:
        if not save:
            shutil.rmtree(tmpdir, ignore_errors=True)

    if not save:
        return {"ok": True, "fp": fp}

    if edit:
        # New connection details for a server already in the list: same id, history and settings.
        os.replace(os.path.join(tmpdir, "known_hosts"), os.path.join(edit.dir, "known_hosts"))
        shutil.rmtree(tmpdir, ignore_errors=True)
        spa.save_keys(edit.dir, c["spa_keys"])
        ec = edit.cfg
        if client_key:
            kp = os.path.join(edit.dir, "id")
            client_key.write_private_key(kp)
            os.chmod(kp, 0o600)
            ec["auth"] = "key"
        elif not keep_key:                   # signed in with a password: Pi Pilot's own key is on it now
            ec["auth"] = "app"
            try:
                os.remove(os.path.join(edit.dir, "id"))
            except OSError:
                pass
        if not keep_key or client_key:
            ec.pop("key_path", None)
        ec.pop("known_path", None)           # the identity just checked lives in the server's own folder
        ec.pop("knock", None)
        ec.update(name=c["name"], host=c["host"], port=c["port"], user=c["user"], spa=c["spa"] or None, fp=fp,
                  os=d.get("os", ec.get("os", "")), os_id=d.get("os_id", ec.get("os_id", "")),
                  kind="pi" if d.get("pi") else "", hostname=d.get("hostname", ""))
        registry.save()
        edit.cache.pop("info", None)
        edit.refresh_cfg()
        await edit.host.close()              # reconnect with the new details
        log.info("edited server %s (%s@%s:%s)", edit.id, c["user"], c["host"], c["port"])
        return {"ok": True, "id": edit.id, "fp": fp}

    sid = re.sub(r"[^a-z0-9]+", "-", (c["name"] or c["host"]).lower()).strip("-")[:24] or "server"
    while sid in registry.servers or os.path.exists(os.path.join(SDIR, sid)):
        sid = sid[:19] + "-" + secrets.token_hex(2)
    final = os.path.join(SDIR, sid)
    os.replace(tmpdir, final)
    spa.save_keys(final, c["spa_keys"])     # owner-only file, never in servers.json
    auth = "app"
    if client_key:
        kp = os.path.join(final, "id")
        client_key.write_private_key(kp)   # stored without the passphrase, readable by this app only
        os.chmod(kp, 0o600)
        auth = "key"
    cfg = {"id": sid, "name": c["name"], "host": c["host"], "port": c["port"], "user": c["user"], "auth": auth,
           "spa": c["spa"] or None, "watch": True, "added": time.time(), "fp": fp,
           "os": d.get("os", ""), "os_id": d.get("os_id", ""), "kind": "pi" if d.get("pi") else "", "hostname": d.get("hostname", ""),
           "docker": bool(d.get("docker"))}
    registry.add(cfg)
    log.info("added server %s (%s@%s:%s)", sid, c["user"], c["host"], c["port"])
    return {"ok": True, "id": sid, "fp": fp}


async def remove_app_key(s):
    """Take Pi Pilot's key line back off a server before forgetting it."""
    kb = _pub_line().split()[1]
    await s.host.run(f"f=~/.ssh/authorized_keys; [ -f $f ] && grep -vF {q(kb)} $f > $f.pp-tmp; "
                     f"[ -f $f.pp-tmp ] && cat $f.pp-tmp > $f; rm -f $f.pp-tmp", timeout=20, check=True, what="Removing the key")


# ---------------- API ----------------
def _settings():
    d = {"watch_rate": 5, "open_rate": 1, "health_min": 3, "reconnect_min": 1, "reopen_tabs": True, "sched_clock": "server", "load_times": False}
    d.update(appstore.get("app_settings") or {})
    return d


SETTING_CHOICES = {"watch_rate": (2, 5, 10, 30), "open_rate": (1, 2, 5), "health_min": (1, 3, 5, 15),
                   "reconnect_min": (1, 5, 15), "trust_days": (0, 7, 30), "phone_rate": (1, 2, 5)}


def register(app):
    @app.route("GET", "/api/app/servers")
    async def list_servers(req):
        if req.role == "admin":
            return json_response({"servers": [s.status() for s in registry.servers.values()]})
        import auth as auth_mod
        mine = auth_mod.allowed_servers(req.user)
        keep = ("id", "name", "os", "os_id", "kind", "online", "down_since", "rate", "cpu", "temp", "mem",
                "alerts", "alert_level", "health", "limited", "watch")
        out = []
        for sid in mine:
            st = registry.servers[sid].status()
            v = {k: st.get(k) for k in keep}
            v["error"] = "" if st["online"] else "Can't reach this server"
            out.append(v)
        req.redact = tuple(registry.servers[i].cfg.get("host", "") for i in mine)
        return json_response({"servers": out})

    async def _start(req, save):
        b = await req.json()
        job = app_jobs.start("add-server", "Adding A Server" if save else "Testing A Connection",
                             lambda j: connect_flow(j, b, save), unique=False)
        return json_response({"job": job.id})

    @app.route("POST", "/api/app/servers/test")
    async def test_server(req):
        return await _start(req, False)

    @app.route("POST", "/api/app/servers")
    async def add_server(req):
        return await _start(req, True)

    @app.route("GET", "/api/app/jobs/{jid}")
    async def follow(req):
        j = app_jobs.get(req.params["jid"])
        if not j:
            raise HTTPError(404, "Not found")
        return SSE(j.follow())

    @app.route("POST", "/api/app/servers/{sid}")
    async def edit_server(req):
        s = registry.get(req.params["sid"])
        if not s:
            raise HTTPError(404, "No such server")
        b = await req.json()
        if "name" in b:
            n = str(b["name"]).strip()[:40]
            if not n:
                raise HTTPError(400, "Enter a name")
            if not re.fullmatch(r"[^\x00-\x1f<>\"]{1,40}", n):
                raise HTTPError(400, "Enter a name without < > or quotes")
            s.cfg["name"] = n
        if "watch" in b:
            s.cfg["watch"] = bool(b["watch"])
            if not s.cfg["watch"]:
                await s.host.close()
        if "spa" in b:
            tmp = _clean({**s.cfg, "auth": "key", "spa": b["spa"]}, spa.load_keys(s.dir))
            spa.save_keys(s.dir, tmp["spa_keys"])
            s.cfg["spa"] = tmp["spa"] or None
            s.cfg.pop("knock", None)
            await s.host.close()            # the next connection uses the new settings
        registry.save()
        s.refresh_cfg()
        return json_response({"ok": True, "server": s.status()})

    @app.route("POST", "/api/app/servers/{sid}/reconnect")
    async def reconnect(req):
        s = registry.get(req.params["sid"])
        if not s:
            raise HTTPError(404, "No such server")
        await s.host.close()
        s.host.reset_backoff()
        try:
            rtt = await s.host.ping()
        except HostError as e:
            raise HTTPError(502, str(e)) from e
        return json_response({"ok": True, "rtt": rtt})

    @app.route("POST", "/api/app/servers/{sid}/remove")
    async def remove(req):
        s = registry.get(req.params["sid"])
        if not s:
            raise HTTPError(404, "No such server")
        b = await req.json()
        note = ""
        if b.get("remove_key") and s.cfg.get("auth") == "app":
            try:
                await remove_app_key(s)
                note = "Pi Pilot's key was taken off the server."
            except HostError as e:
                note = f"Couldn't take Pi Pilot's key off the server ({e}); remove the pi-pilot line from its authorized_keys yourself."
        await registry.remove(s.id)
        return json_response({"ok": True, "note": note})

    @app.route("GET", "/api/about")   # every signed-in user, Read Only too
    async def about_info(req):
        return json_response(version.about())

    @app.route("GET", "/api/app/key")
    async def key_info(req):
        line = app_key_line("<this app's address>")
        return json_response({"line": line, "fingerprint": fingerprint(KEY + ".pub"),
                              "used_by": sum(1 for s in registry.servers.values() if s.cfg.get("auth", "app") == "app")})

    @app.route("GET", "/api/app/settings")
    async def get_settings(req):
        return json_response(_settings())

    @app.route("POST", "/api/app/settings")
    async def set_settings(req):
        b = await req.json()
        s = appstore.get("app_settings") or {}
        for k, v in b.items():
            if k in SETTING_CHOICES:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    raise HTTPError(400, f"Bad value for {k}") from None
                if v not in SETTING_CHOICES[k]:
                    raise HTTPError(400, f"{k} can be {', '.join(str(x) for x in SETTING_CHOICES[k])}")
                s[k] = v
            elif k in ("reopen_tabs", "load_times"):
                s[k] = bool(v)
            elif k == "sched_clock":
                if v not in ("server", "pp"):
                    raise HTTPError(400, "sched_clock can be server or pp")
                s[k] = v
        appstore.put("app_settings", s)
        timing.set_enabled(_settings()["load_times"])
        return json_response(_settings())

    @app.route("GET", "/api/app/loadtimes")
    async def loadtimes(req):
        if req.role != "admin":
            raise HTTPError(403, "Only admins can see load times")
        out = timing.summary(req.query.get("server") or None)
        names = {sid: s.name for sid, s in registry.servers.items()}
        out["names"] = names
        return json_response(out)

    @app.route("POST", "/api/app/loadtimes/screen")
    async def loadtimes_screen(req):
        if req.role != "admin" or not timing.ENABLED:
            return json_response({"ok": False})
        b = await req.json()
        sid, screen = str(b.get("server") or ""), str(b.get("screen") or "")
        if sid not in registry.servers or not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", screen):
            raise HTTPError(400, "Unknown server or screen")
        try:
            ms, n = float(b.get("ms")), int(b.get("requests") or 0)
        except (TypeError, ValueError):
            raise HTTPError(400, "Bad time") from None
        if 0 <= ms < 600000:
            timing.record_screen(sid, screen, ms, max(0, min(n, 999)))
        return json_response({"ok": True})

    @app.route("POST", "/api/app/loadtimes/clear")
    async def loadtimes_clear(req):
        if req.role != "admin":
            raise HTTPError(403, "Only admins can clear load times")
        timing.clear()
        return json_response({"ok": True})
