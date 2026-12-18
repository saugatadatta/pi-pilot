"""Long-running actions (image pulls, apt, speed tests, backups, overclock) run
as jobs: each keeps its output lines and progress, and any number of browser
tabs can follow it live. Finished jobs stay listed for an hour."""
import asyncio
import itertools
import json
import os
import time

DATA = os.environ.get("PIPILOT_DATA", "/data")
_ids = itertools.count(1)


class Job:
    def __init__(self, kind, title, meta=None):
        self.id = f"{kind}-{next(_ids)}-{int(time.time())}"
        self.kind, self.title, self.meta = kind, title, meta or {}
        self.state = "running"          # running | ok | failed | cancelled
        self.lines = []
        self.progress = {}
        self.result = None
        self.error = None
        self.started = time.time()
        self.ended = None
        self.task = None
        self.cancel_hook = None
        self._subs = set()

    def info(self, full=False):
        d = {"id": self.id, "kind": self.kind, "title": self.title, "state": self.state, "progress": self.progress,
             "result": self.result, "error": self.error, "started": self.started, "ended": self.ended, "meta": self.meta}
        if full:
            d["lines"] = self.lines[-500:]
        return d

    def _emit(self, ev, data):
        for q in list(self._subs):
            q.put_nowait((ev, data))

    def log(self, line):
        line = str(line)
        self.lines.append(line)
        if len(self.lines) > 5000:
            del self.lines[:1000]
        self._emit("line", line)

    def set(self, **progress):
        self.progress.update(progress)
        self._emit("progress", self.progress)

    def finish(self, state="ok", result=None, error=None):
        if self.state != "running":
            return
        self.state, self.result, self.error, self.ended = state, result, error, time.time()
        self._emit("done", self.info())

    async def follow(self):
        q = asyncio.Queue()
        self._subs.add(q)
        try:
            yield "info", self.info(full=True)
            if self.state != "running":
                yield "done", self.info()
                return
            while True:
                ev, data = await q.get()
                yield ev, data
                if ev == "done":
                    return
        finally:
            self._subs.discard(q)


class Jobs:
    def __init__(self):
        self.jobs = {}
        self.on_finish = []

    def start(self, kind, title, coro_fn, meta=None, unique=True):
        if unique:
            for j in self.jobs.values():
                if j.kind == kind and j.state == "running":
                    return j
        job = Job(kind, title, meta)
        self.jobs[job.id] = job

        async def runner():
            try:
                res = await coro_fn(job)
                job.finish("ok", res)
            except asyncio.CancelledError:
                job.finish("cancelled", error="Cancelled")
            except Exception as e:  # noqa: BLE001
                job.log(f"Error: {e}")
                job.finish("failed", error=str(e))
            for cb in self.on_finish:
                try:
                    cb(job)
                except Exception:  # noqa: BLE001
                    pass
        job.task = asyncio.create_task(runner())
        self._gc()
        return job

    def get(self, jid):
        return self.jobs.get(jid)

    def running(self, kind=None):
        return [j for j in self.jobs.values() if j.state == "running" and (kind is None or j.kind == kind)]

    def _gc(self):
        now = time.time()
        for k in [k for k, j in self.jobs.items() if j.ended and now - j.ended > 3600]:
            del self.jobs[k]


class Store:
    """Small JSON files in a folder for settings and history: one folder per server, one for the app."""
    def __init__(self, folder):
        self.folder = folder

    def get(self, name, default=None):
        try:
            with open(os.path.join(self.folder, name + ".json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def put(self, name, value, private=False):
        os.makedirs(self.folder, exist_ok=True)
        p = os.path.join(self.folder, name + ".json")
        if os.path.exists(p + ".tmp"):
            os.unlink(p + ".tmp")
        fd = os.open(p + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(value, f, indent=1, default=str)
        os.replace(p + ".tmp", p)

    def drop(self, name):
        try:
            os.remove(os.path.join(self.folder, name + ".json"))
        except OSError:
            pass


from ctx import Proxy  # noqa: E402

jobs = Proxy("jobs")          # the current server's jobs
store = Proxy("store")        # the current server's settings and history
appstore = Store(DATA)        # settings that belong to the app, not to one server
app_jobs = Jobs()             # jobs that belong to the app (adding a server)
