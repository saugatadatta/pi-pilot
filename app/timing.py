"""Load times: how long each request took, and how much of that was SSH.

Off unless App Settings > Servers > Show Load Times is on. While on, every API
request about a server is timed: the whole request, the time its SSH commands
ran, the time spent waiting for a free SSH place, and connecting. Responses
carry it in a Server-Timing header (the page's load-time badge reads it), and a
small log keeps the last few thousand for comparing over time.
"""
import collections
import contextvars
import json
import os
import statistics
import time

DATA = os.environ.get("PIPILOT_DATA", "/data")
LOG_FILE = os.path.join(DATA, "loadtimes.json")
KEEP = 4000
SAVE_EVERY = 30          # seconds between writes of the log

ENABLED = False
CUR = contextvars.ContextVar("pp_timing", default=None)
_reqs = collections.deque(maxlen=KEEP)      # [ts, server, route, ms, ssh, wait, connect, commands, status]
_screens = collections.deque(maxlen=KEEP)   # [ts, server, screen, ms, requests]
_dirty = False
_saved = 0.0


def load():
    global _dirty
    try:
        with open(LOG_FILE) as f:
            d = json.load(f)
        _reqs.extend(d.get("requests", [])[-KEEP:])
        _screens.extend(d.get("screens", [])[-KEEP:])
    except (OSError, ValueError):
        pass
    _dirty = False


def _save(force=False):
    global _dirty, _saved
    if not _dirty or (not force and time.monotonic() - _saved < SAVE_EVERY):
        return
    tmp = LOG_FILE + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump({"requests": list(_reqs), "screens": list(_screens)}, f, separators=(",", ":"))
        os.replace(tmp, LOG_FILE)
        _dirty, _saved = False, time.monotonic()
    except OSError:
        pass


def set_enabled(on):
    global ENABLED
    ENABLED = bool(on)
    if not ENABLED:
        _save(force=True)


def start():
    """Begin timing the current request (a fresh tally in this request's context)."""
    d = {"ssh": 0.0, "wait": 0.0, "connect": 0.0, "n": 0} if ENABLED else None
    CUR.set(d)
    return d


def add(key, ms, count=False):
    d = CUR.get()
    if d is not None:
        d[key] += ms
        if count:
            d["n"] += 1


def header(d, total):
    return (f"total;dur={total:.0f}, ssh;dur={d['ssh']:.0f};desc=\"SSH commands\", "
            f"wait;dur={d['wait']:.0f};desc=\"Waiting for SSH\", connect;dur={d['connect']:.0f};desc=\"Connecting\", "
            f"cmds;dur={d['n']}")


def record(server, route, total, d, status):
    global _dirty
    _reqs.append([int(time.time()), server, route, round(total), round(d["ssh"]), round(d["wait"]),
                  round(d["connect"]), d["n"], status])
    _dirty = True
    _save()


def record_screen(server, screen, ms, n):
    global _dirty
    _screens.append([int(time.time()), server, screen, round(ms), n])
    _dirty = True
    _save()


def clear():
    global _dirty
    _reqs.clear()
    _screens.clear()
    _dirty = True
    _save(force=True)


def _stats(vals):
    vals = sorted(vals)
    return {"n": len(vals), "median": round(statistics.median(vals)), "p90": vals[min(len(vals) - 1, int(len(vals) * 0.9))],
            "max": vals[-1]}


def summary(server=None):
    """Per server: each screen's load times, and each request's, with how much of it was SSH."""
    out = {}
    for ts, sid, screen, ms, n in _screens:
        if server and sid != server:
            continue
        g = out.setdefault(sid, {"screens": {}, "requests": {}})["screens"].setdefault(screen, {"v": [], "last": 0, "at": 0})
        g["v"].append(ms)
        g["last"], g["at"] = ms, ts
    for ts, sid, route, ms, ssh, wait, conn, n, status in _reqs:
        if server and sid != server:
            continue
        g = out.setdefault(sid, {"screens": {}, "requests": {}})["requests"].setdefault(route, {"v": [], "ssh": 0, "wait": 0, "connect": 0, "cmds": 0, "last": 0, "at": 0, "errors": 0})
        g["v"].append(ms)
        g["ssh"] += ssh
        g["wait"] += wait
        g["connect"] += conn
        g["cmds"] += n
        g["last"], g["at"] = ms, ts
        g["errors"] += status >= 400
    for sid, g in out.items():
        for k, v in list(g["screens"].items()):
            g["screens"][k] = {**_stats(v["v"]), "last": v["last"], "at": v["at"]}
        for k, v in list(g["requests"].items()):
            n = len(v["v"])
            g["requests"][k] = {**_stats(v["v"]), "last": v["last"], "at": v["at"], "errors": v["errors"],
                                "ssh": round(v["ssh"] / n), "wait": round(v["wait"] / n), "connect": round(v["connect"] / n),
                                "cmds": round(v["cmds"] / n, 1)}
    since = min([r[0] for r in _reqs] + [r[0] for r in _screens], default=None)
    return {"enabled": ENABLED, "since": since, "servers": out}
