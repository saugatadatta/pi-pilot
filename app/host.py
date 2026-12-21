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

import timing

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


def with_arg(script, payload):
    """A helper script for `python3 -I -` with its request built in (as sys.argv[1]). The request travels on stdin
    with the script, never on the command line, where any user of that server could read it in `ps`."""
    import base64
    b = base64.b64encode(payload.encode()).decode()
    return f"import sys as _ppsys, base64 as _ppb64\n_ppsys.argv[1:] = [_ppb64.b64decode('{b}').decode()]\n" + script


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


# The connection's logind session: pam_systemd sets XDG_SESSION_ID; else its cgroup names it (session-N.scope).
SESSION_ID_SH = r'''echo "${XDG_SESSION_ID:-$(sed -n 's/.*session-\([0-9][0-9]*\)\.scope.*/\1/p' /proc/self/cgroup 2>/dev/null | head -n 1)}"'''


class _Conn:
    def __init__(self):
        self.conn = None
        self.users = 0
        self.lock = asyncio.Lock()
        self.fail_until = 0.0
        self.backoff = 1.0
        self.full_until = 0.0     # the server refused a channel here: use another connection for a while
        self.sid = ""             # the server's login session (logind) for this connection: Pi Pilot's own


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
                t0 = time.monotonic()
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
                slot.sid = await self._session_id(slot.conn)
                timing.add("connect", (time.monotonic() - t0) * 1000)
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

    @staticmethod
    async def _session_id(conn):
        """The login session number this connection got on the server. Every channel on one SSH connection
        shares its session, so this is how Pi Pilot tells its own sessions from anyone else's, even when they
        come from the same address."""
        try:
            r = await asyncio.wait_for(conn.run(SESSION_ID_SH, check=False), 8)
            sid = (r.stdout or "").strip().splitlines()
            return sid[0] if sid and sid[0].isdigit() else ""
        except Exception:  # noqa: BLE001
            return ""

    def own_sessions(self):
        """The session numbers of Pi Pilot's open connections to this server."""
        return {s.sid for s in self.pool if s.sid and s.conn is not None and not s.conn.is_closed()}

    async def _acquire(self, long=False, wait=0.0):
        # Prefer an open connection with spare channels; open another only when needed. Long-running streams
        # (terminals, log views) leave one place per connection free, so short commands always get through;
        # a short command waits a moment for a place rather than failing.
        limit = MAX_CHANNELS - 1 if long else MAX_CHANNELS
        deadline = time.monotonic() + wait
        while True:
            slot = self._free(limit)
            if slot is not None:
                break
            if time.monotonic() >= deadline:
                raise HostError(f"All the SSH sessions Pi Pilot uses for this server ({len(self.pool) * limit}) are busy. "
                                "Close a terminal or log view and try again.")
            await asyncio.sleep(0.25)
        slot.users += 1            # claim the place before connecting, so requests arriving together spread out
        try:
            conn = await self._connect(slot)
        except BaseException:
            self._release(slot)
            raise
        return slot, conn

    def _free(self, limit):
        now = time.monotonic()
        for slot in sorted(self.pool, key=lambda s: (s.conn is None or s.conn.is_closed(), s.users)):
            if slot.users < limit and slot.full_until <= now:
                return slot
        return None

    def _release(self, slot):
        slot.users = max(0, slot.users - 1)

    def _drop(self, slot, conn):
        # Forget a broken connection, and close it: a dropped-but-open connection kept its sessions on the server.
        if slot.conn is conn:
            slot.conn = None
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    async def _refused(self, slot, long=False):
        # sshd said no to one more session on this connection (MaxSessions). Rest it for a while and
        # retry once on another connection of the pool, opening one if there's room.
        log.warning("ssh %s refused a channel on a connection with %d in use; trying another", self.cfg.get("host"), slot.users)
        slot.full_until = time.monotonic() + 30
        self._release(slot)
        return await self._acquire(long=long, wait=0 if long else 10)

    async def run(self, cmd, sudo=False, timeout=30, input=None, check=False, what=None):
        if sudo and self.cfg.get("user") != "root":   # signed in as root already: no sudo needed (it may not even be installed)
            cmd = "sudo -n sh -c " + q(cmd)
        tally = timing.CUR.get()
        c0, t0 = (tally["connect"] if tally else 0), time.monotonic()
        slot, conn = await self._acquire(wait=15)
        if tally is not None:      # time spent waiting for a free SSH place, apart from opening a connection
            tally["wait"] += max(0.0, (time.monotonic() - t0) * 1000 - (tally["connect"] - c0))
        t0 = time.monotonic()
        try:
            try:
                r = await asyncio.wait_for(conn.run(cmd, input=input, check=False), timeout)
            except asyncssh.ChannelOpenError:
                slot, conn = await self._refused(slot)
                r = await asyncio.wait_for(conn.run(cmd, input=input, check=False), timeout)
            res = Result(r.exit_status if r.exit_status is not None else -1, r.stdout or "", r.stderr or "")
        except asyncio.TimeoutError as e:
            raise HostError(f"{what or 'command'} timed out after {timeout} s") from e
        except asyncssh.ChannelOpenError as e:      # refused on both tries: the connections themselves are fine
            raise HostError("The server refused another SSH session (its MaxSessions limit). Try again in a moment.") from e
        except (asyncssh.Error, OSError) as e:
            self._drop(slot, conn)
            raise HostError(str(e)) from e
        finally:
            self._release(slot)
            timing.add("ssh", (time.monotonic() - t0) * 1000, count=True)
        if check:
            res.check(what or cmd.split()[0])
        return res

    async def process(self, cmd, sudo=False, term=None, size=None, stdin_text=None):
        """Start a long-running process. Caller must call close_process(handle)."""
        if sudo and self.cfg.get("user") != "root":   # signed in as root already: no sudo needed (it may not even be installed)
            cmd = "sudo -n sh -c " + q(cmd)
        if term is None and stdin_text is None:
            cmd = stop_with_session(cmd)
        slot, conn = await self._acquire(long=True)
        kw = {"encoding": None}
        if term:
            kw.update(term_type=term, term_size=size or (100, 30))
        try:
            try:
                proc = await conn.create_process(cmd, **kw)
            except asyncssh.ChannelOpenError:
                slot, conn = await self._refused(slot, long=True)
                proc = await conn.create_process(cmd, **kw)
        except asyncssh.ChannelOpenError as e:
            self._release(slot)
            raise HostError("The server refused another SSH session (its MaxSessions limit). Close a terminal or log view and try again.") from e
        except BaseException:      # includes cancellation: never keep a slot counted for a channel we don't hold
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


def stop_with_session(cmd):
    """Wrap a long-running command so it ends when Pi Pilot closes its SSH session.

    Without a terminal, sshd doesn't signal a command when the session closes: a quiet one such as
    `docker logs -f` of an idle container never writes, never notices, and runs on for good, holding one of
    the server's sessions (sshd's MaxSessions) until new ones are refused. Here the command runs in its own
    process group with stdin from /dev/null, while a watcher reads the session's stdin; that read ends only
    when the session closes, and then the whole group is stopped. The command's own exit status is kept."""
    return ("exec 3<&0; "
            "if command -v setsid >/dev/null 2>&1; then setsid sh -c " + q(cmd) + " </dev/null & p=$!; g=-$p; "
            "else sh -c " + q(cmd) + " </dev/null & p=$!; g=$p; fi; "
            "{ cat <&3 >/dev/null 2>&1; kill -TERM -- $g 2>/dev/null; } & w=$!; "
            "wait $p; s=$?; kill $w 2>/dev/null; exit $s")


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
