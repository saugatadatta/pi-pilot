"""One SSH link per server, shared by every reading and action on it.

Pi Pilot is agentless: everything happens over SSH as the server's user, with
`sudo -n` where root is needed. A small pool of connections keeps the number of
channels per connection under sshd's MaxSessions (10), and reconnects back off
so a flapping link never trips sshd's per-source penalty. A server can ask for
an fwknop packet before every new connection.
"""
import asyncio
import logging
import os
import shlex
import time

import asyncssh

log = logging.getLogger("pipilot.host")

DATA = os.environ.get("PIPILOT_DATA", "/data")
KEY = os.environ.get("PIPILOT_KEY", os.path.join(DATA, "id_ed25519"))   # Pi Pilot's own key
MAX_CHANNELS = 7          # per connection, below sshd's MaxSessions of 10
POOL = 3                  # connections


class HostError(Exception):
    pass


class Result:
    __slots__ = ("rc", "out", "err")

    def __init__(self, rc, out, err):
        self.rc, self.out, self.err = rc, out, err

    @property
    def ok(self):
        return self.rc == 0

    def check(self, what="command"):
        if self.rc != 0:
            msg = (self.err or self.out or "").strip().splitlines()
            raise HostError(f"{what} failed: {msg[-1] if msg else 'exit ' + str(self.rc)}")
        return self


def q(s):
    return shlex.quote(str(s))


# Secrets on command lines (tunnel tokens, passwords, API keys) are blanked before they
# leave the Pi: "--token X", "--password=X", "token=X", and anything shaped like a JWT.
import re as _re
_FLAG_RX = _re.compile(r"(?i)(--?[\w.-]*(?:token|passw(?:or)?d|pass|secret|api[_-]?key|apikey|auth|credentials?|private[_-]?key)[\w.-]*)(=|\s+)(?!/)(\S+)")
_KV_RX = _re.compile(r"(?i)\b([\w.-]*(?:token|passw(?:or)?d|secret|api[_-]?key|apikey)[\w.-]*=)(\S+)")
_JWT_RX = _re.compile(r"\beyJ[A-Za-z0-9_-]{16,}(?:\.[A-Za-z0-9_-]+)*")


def mask_cmd(cmd):
    cmd = _FLAG_RX.sub(lambda m: m.group(1) + m.group(2) + "\u2022" * 6, cmd)
    cmd = _KV_RX.sub(lambda m: m.group(1) + "\u2022" * 6, cmd)
    return _JWT_RX.sub("\u2022" * 6, cmd)


class _Conn:
    def __init__(self):
        self.conn = None
        self.users = 0
        self.lock = asyncio.Lock()
        self.fail_until = 0.0
        self.backoff = 1.0


class Host:
    def __init__(self, cfg):
        self.cfg = cfg                 # {host, port, user, key, known, spa}
        self.pool = [_Conn() for _ in range(POOL)]
        self.connected = False
        self.last_error = ""
        self.rtt_ms = None
        self.local_ip = ""             # our address as this server sees it
        self.down_since = None

    async def _connect(self, slot: _Conn):
        async with slot.lock:
            if slot.conn is not None and not slot.conn.is_closed():
                return slot.conn
            now = time.monotonic()
            if now < slot.fail_until:
                raise HostError(self.last_error or "SSH not connected")
            try:
                c = self.cfg
                if not os.path.exists(c["known"]):
                    raise HostError("This server's identity isn't recorded. Remove it and add it again.")
                if c.get("spa"):
                    import spa
                    await spa.knock(c)     # fwknop: one signed packet asks the server's firewall to let us in
                slot.conn = await asyncio.wait_for(asyncssh.connect(
                    c["host"], port=int(c.get("port", 22)), username=c["user"], client_keys=[c["key"]],
                    known_hosts=c["known"], agent_path=None, keepalive_interval=15, keepalive_count_max=3), 20)
                slot.backoff = 1.0
                self.connected = True
                self.last_error = ""
                self.down_since = None
                try:
                    self.local_ip = slot.conn.get_extra_info("sockname")[0]
                except Exception:  # noqa: BLE001
                    pass
                return slot.conn
            except Exception as e:  # noqa: BLE001
                slot.conn = None
                slot.fail_until = time.monotonic() + slot.backoff
                slot.backoff = min(slot.backoff * 2, 60)
                self.connected = any(s.conn and not s.conn.is_closed() for s in self.pool)
                self.last_error = str(e) if isinstance(e, HostError) else f"{type(e).__name__}: {e}"
                if not self.connected and self.down_since is None:
                    self.down_since = time.time()
                log.warning("ssh connect to %s failed: %s", self.cfg.get("host"), self.last_error)
                raise HostError(self.last_error) from e

    async def _acquire(self):
        # Prefer an open connection with spare channels; open another only when needed.
        for slot in sorted(self.pool, key=lambda s: (s.conn is None or s.conn.is_closed(), s.users)):
            if slot.users < MAX_CHANNELS:
                conn = await self._connect(slot)
                slot.users += 1
                return slot, conn
        raise HostError("too many open channels")

    def _release(self, slot):
        slot.users = max(0, slot.users - 1)

    async def run(self, cmd, sudo=False, timeout=30, input=None, check=False, what=None):
        if sudo and self.cfg.get("user") != "root":   # signed in as root already: no sudo needed (it may not even be installed)
            cmd = "sudo -n sh -c " + q(cmd)
        slot, conn = await self._acquire()
        try:
            r = await asyncio.wait_for(conn.run(cmd, input=input, check=False), timeout)
            res = Result(r.exit_status if r.exit_status is not None else -1, r.stdout or "", r.stderr or "")
        except asyncio.TimeoutError as e:
            raise HostError(f"{what or 'command'} timed out after {timeout} s") from e
        except (asyncssh.Error, OSError) as e:
            slot.conn = None
            raise HostError(str(e)) from e
        finally:
            self._release(slot)
        if check:
            res.check(what or cmd.split()[0])
        return res

    async def process(self, cmd, sudo=False, term=None, size=None, stdin_text=None):
        """Start a long-running process. Caller must call close_process(handle)."""
        if sudo and self.cfg.get("user") != "root":   # signed in as root already: no sudo needed (it may not even be installed)
            cmd = "sudo -n sh -c " + q(cmd)
        slot, conn = await self._acquire()
        try:
            kw = {"encoding": None}
            if term:
                kw.update(term_type=term, term_size=size or (100, 30))
            proc = await conn.create_process(cmd, **kw)
        except Exception:
            self._release(slot)
            raise
        if stdin_text is not None:
            proc.stdin.write(stdin_text.encode())
            proc.stdin.write_eof()
        return _Proc(self, slot, proc)

    async def ping(self):
        if not self.connected:
            await self.run("true", timeout=30)   # connect (and knock) first, so the time is the round trip only
        t = time.monotonic()
        await self.run("true", timeout=10)
        self.rtt_ms = round((time.monotonic() - t) * 1000)
        return self.rtt_ms

    async def close(self):
        for slot in self.pool:
            if slot.conn is not None:
                try:
                    slot.conn.close()
                except Exception:  # noqa: BLE001
                    pass
                slot.conn = None
        self.connected = False

    def reset_backoff(self):
        for slot in self.pool:
            slot.fail_until, slot.backoff = 0.0, 1.0


class _Proc:
    def __init__(self, host, slot, proc):
        self.host, self.slot, self.proc = host, slot, proc
        self.closed = False

    async def lines(self):
        """Yield decoded stdout lines until the process ends."""
        buf = b""
        while True:
            chunk = await self.proc.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                yield line.decode("utf-8", "replace").rstrip("\r")
        if buf:
            yield buf.decode("utf-8", "replace")

    async def read(self, n=65536):
        return await self.proc.stdout.read(n)

    def write(self, data: bytes):
        self.proc.stdin.write(data)

    def resize(self, cols, rows):
        try:
            self.proc.change_terminal_size(cols, rows)
        except Exception:  # noqa: BLE001
            pass

    async def stderr(self):
        try:
            return (await asyncio.wait_for(self.proc.stderr.read(), 2)).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return ""

    async def wait(self):
        r = await self.proc.wait(check=False)
        return r.exit_status

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.proc.close()
        except Exception:  # noqa: BLE001
            pass
        self.host._release(self.slot)


from ctx import Proxy  # noqa: E402

host = Proxy("host")
