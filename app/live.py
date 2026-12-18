"""Keeps the live reader running on each server and fans its samples out to
every open browser tab. A server nobody is looking at is read every few
seconds (the light watch); an open tab switches it to the faster rate. Also
names what each process belongs to: a container, a service, a login session or
the kernel."""
import asyncio
import json
import logging
import os
import time

from host import HostError
from jobs import appstore

log = logging.getLogger("pipilot.live")
HERE = os.path.dirname(__file__)
HIST = 60


def rates():
    s = appstore.get("app_settings") or {}
    return float(s.get("open_rate", 1)), float(s.get("watch_rate", 5))


class Live:
    def __init__(self, srv):
        self.srv = srv
        self.interval = None       # seconds between samples, as the reader runs now
        self.idle_since = time.monotonic()
        self.sudo = True
        self.last_rx = 0.0          # when the last sample arrived (this app's clock)
        self.last = None
        self.history = []          # last 60 samples without the process list
        self.cmds = {}             # pid -> command line
        self.containers = {}       # full id -> name
        self.sessions = {}         # "u:session-N" -> {label, remote, tty, ...}
        self.subs = set()
        self.running = False
        self.error = ""
        self.limited = ""   # reachable, but live readings can't run here (no python3)
        self.started = 0
        self.peak = srv.store.get("peak", {}) or {}
        self.events = []           # (time, kind, text) for notifications
        self._last_thr = None

    def wanted(self):
        fast, slow = rates()
        if self.subs:
            return fast
        # keep the fast rate for half a minute after the last tab closes (a reload, a tab switch)
        return fast if time.monotonic() - self.idle_since < 30 else slow

    async def _rate_watch(self, proc):
        while not proc.closed:
            await asyncio.sleep(1)
            if self.wanted() != self.interval:
                self._planned = True
                proc.close()
                return

    async def run(self):
        host = self.srv.host
        script = open(os.path.join(HERE, "sampler_remote.py"), encoding="utf-8").read()
        backoff = 2
        asyncio.create_task(self._names_loop())
        while not self.srv.removed:
            if not self.srv.cfg.get("watch", True):
                self.running, self.error = False, "Watching is off for this server"
                await asyncio.sleep(5)
                continue
            proc = None
            self._planned = False
            try:
                if self.interval is None:
                    # first start on this link: can we use sudo, and is there a python3?
                    r = await host.run("command -v python3 >/dev/null || echo NOPY; sudo -n true 2>/dev/null || echo NOSUDO", timeout=20)
                    if "NOPY" in r.out:
                        # the server answers; it just can't run the reader. Look again every 10 minutes, not every 30 s.
                        self.limited, self.error = "No python3 on this server: no live readings", ""
                        await asyncio.sleep(600)
                        continue
                    self.limited = ""
                    self.sudo = "NOSUDO" not in r.out
                self.interval = self.wanted()
                proc = await host.process(f"python3 -u - {self.interval:g}", sudo=self.sudo, stdin_text=script)
                self.running, self.error, self.started = True, "", time.time()
                backoff = 2
                watch = asyncio.create_task(self._rate_watch(proc))
                async for line in proc.lines():
                    try:
                        s = json.loads(line)
                    except ValueError:
                        continue
                    self._ingest(s)
                watch.cancel()
                if not self._planned:
                    err = await proc.stderr()
                    self.error = (err.strip().splitlines() or ["live reader stopped"])[-1]
            except (HostError, OSError) as e:
                self.error = str(e)
                self.interval = None
            except Exception as e:  # noqa: BLE001
                log.exception("live reader")
                self.error = f"{type(e).__name__}: {e}"
                self.interval = None
            finally:
                if proc:
                    proc.close()
                self.running = False
            if self._planned:
                continue
            log.warning("live reader on %s stopped: %s (retry in %s s)", self.srv.name, self.error, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    def _ingest(self, s):
        self.last_rx = time.time()
        for p in s.get("procs", []):
            if len(p) > 12:
                self.cmds[p[0]] = p[12]
        alive = {p[0] for p in s.get("procs", [])}
        if len(self.cmds) > len(alive) + 200:
            self.cmds = {k: v for k, v in self.cmds.items() if k in alive}
        lite = {k: v for k, v in s.items() if k != "procs"}
        self.history.append(lite)
        if len(self.history) > HIST:
            self.history.pop(0)
        self.last = s
        self._track(s)
        for q in list(self.subs):
            if q.qsize() < 5:
                q.put_nowait(s)

    def _track(self, s):
        day = time.strftime("%Y-%m-%d")
        t = s.get("temp") or 0
        if self.peak.get("day") != day:
            self.peak = {"day": day, "temp": t, "at": time.time()}
        if t > self.peak.get("temp", 0):
            self.peak.update(temp=t, at=time.time())
            if int(time.time()) % 60 == 0:
                self.srv.store.put("peak", self.peak)
        thr = s.get("thr")
        if thr and thr != self._last_thr:
            try:
                v = int(thr, 16)
            except ValueError:
                v = 0
            if self._last_thr is not None and v & 0xF:
                self.events.append((time.time(), "power", f"Throttle flags now {thr}"))
            self._last_thr = thr

    def names(self):
        return {"containers": {("c:" + k): v for k, v in self.containers.items()}, "sessions": self.sessions}

    async def _names_loop(self):
        host = self.srv.host
        while True:
            if not self.srv.cfg.get("watch", True) or self.srv.removed:
                if self.srv.removed:
                    return
                await asyncio.sleep(5)
                continue
            try:
                r = await host.run("docker ps -a --no-trunc --format '{{.ID}} {{.Names}}' 2>/dev/null; echo ---; "
                                   "loginctl list-sessions --no-legend 2>/dev/null | awk '{print $1}' | while read s; do "
                                   "echo \"S $s $(loginctl show-session $s -p Remote -p RemoteHost -p TTY -p Name -p Timestamp -p IdleSinceHint -p Type -p Class | tr '\\n' '|')\"; done",
                                   timeout=20)
                cont, _, sess = r.out.partition("---")
                own = host.own_sessions()
                self.containers = dict(ln.split(" ", 1) for ln in cont.split("\n") if " " in ln)
                ss = {}
                for ln in sess.splitlines():
                    if not ln.startswith("S "):
                        continue
                    _, sid, rest = ln.split(" ", 2)
                    kv = dict(x.split("=", 1) for x in rest.split("|") if "=" in x)
                    rhost, tty, name, ts = kv.get("RemoteHost", ""), kv.get("TTY", ""), kv.get("Name", ""), kv.get("Timestamp", "")
                    idle, typ, cls = kv.get("IdleSinceHint", ""), kv.get("Type", ""), kv.get("Class", "")
                    # Pi Pilot's own sessions are told by session number, not address: on a server reached from
                    # home, Pi Pilot and your own logins share one address. Only if the numbers couldn't be read
                    # is the address used, so the app's connection is never offered for sign-out by mistake.
                    if own:
                        ours = sid in own
                    else:
                        ours = bool(rhost) and (rhost in ("127.0.0.1", "::1") or rhost == host.local_ip
                                                or rhost == os.environ.get("PIPILOT_SELF_IP", ""))
                    ss["u:session-" + sid] = {"id": sid, "user": name, "from": rhost or "local", "tty": tty, "since": ts,
                                              "idle": idle, "type": typ, "class": cls, "ours": ours,
                                              "label": "Pi Pilot (This App)" if ours else f"{name} from {rhost or 'this server'}"}
                self.sessions = ss
            except HostError:
                pass
            except Exception:  # noqa: BLE001
                log.exception("names loop")
            await asyncio.sleep(10 if self.subs else 30)

    async def follow(self, rate=1.0):
        q = asyncio.Queue()
        self.subs.add(q)
        try:
            yield "hello", {"history": self.history, "names": self.names(), "cmds": self.cmds, "peak": self.peak,
                            "last": self.last}
            last_sent = 0.0
            last_names = 0.0
            while True:
                s = await q.get()
                now = time.monotonic()
                if now - last_sent < rate - 0.2:
                    continue
                last_sent = now
                if now - last_names > 10:
                    last_names = now
                    yield "names", self.names()
                yield "sample", s
        finally:
            self.subs.discard(q)
            if not self.subs:
                self.idle_since = time.monotonic()


from ctx import Proxy  # noqa: E402

live = Proxy("live")
