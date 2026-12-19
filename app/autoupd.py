"""Automatic container image updates: per-container settings, the schedule,
runs (the work itself happens on the server, see au_remote.py), history,
notifications and the report email."""
import asyncio
import datetime as dt
import json
import logging
import os
import re
import secrets
import time

import imgcheck
import mailer
import notifier
from api_docker import NAME_RX
from api_extra import notify
from ctx import current
from host import host, q, with_arg
from jobs import jobs, store
from web import HTTPError, json_response
import sclock

log = logging.getLogger("pipilot")
HERE = os.path.dirname(os.path.abspath(__file__))
MODES = ("off", "download", "redeploy")
EVERY = ("hourly", "6h", "daily", "weekly")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEF = {"mode": "off", "every": "daily", "at": "03:00", "day": "sun", "rollback": True, "health": True, "prune": True,
       "mail": {"done": True, "fail": True, "wait": False}}
HIST_MAX, HIST_DAYS = 300, 90
TIME_RX = re.compile(r"^([01]\d|2[0-3]):[0-5]\d\Z")


# ---------------- which container Pi Pilot itself runs in ----------------
def _self_id():
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as f:
            m = re.search(r"/(?:docker|containers)/containers/([0-9a-f]{64})/", f.read())
        return m.group(1) if m else None
    except OSError:
        return None


SELF_ID = _self_id()


# ---------------- settings ----------------
def _norm(d, base):
    d = d if isinstance(d, dict) else {}
    out = dict(base, mail=dict(base["mail"]))
    if d.get("mode") in MODES:
        out["mode"] = d["mode"]
    if d.get("every") in EVERY:
        out["every"] = d["every"]
    if isinstance(d.get("at"), str) and TIME_RX.match(d["at"]):
        out["at"] = d["at"]
    if d.get("day") in DAYS:
        out["day"] = d["day"]
    for k in ("rollback", "health", "prune"):
        if k in d:
            out[k] = bool(d[k])
    for k in ("done", "fail", "wait"):
        if k in (d.get("mail") or {}):
            out["mail"][k] = bool(d["mail"][k])
    return out


def load():
    s = store.get("autoupdate") or {}
    d = _norm(s.get("def"), DEF)
    cts = {}
    for n, c in (s.get("cts") or {}).items():
        if isinstance(n, str) and NAME_RX.match(n) and isinstance(c, dict):
            cts[n] = {"follow": True} if c.get("follow") else dict(_norm(c, d), follow=False)
    return {"on": s.get("on", True) is not False, "def": d, "cts": cts}


def effective(cfg, name):
    c = cfg["cts"].get(name)
    return c if c and not c.get("follow") else cfg["def"]


def due(s, now):
    if s["mode"] == "off":
        return False
    hm = now.strftime("%H:%M")
    if s["every"] == "hourly":
        return now.minute == 0
    if s["every"] == "6h":
        return now.minute == 0 and now.hour % 6 == 0
    if s["every"] == "daily":
        return hm == s["at"]
    return hm == s["at"] and DAYS[now.weekday()] == s["day"]


# ---------------- history ----------------
def history():
    cut = time.time() - HIST_DAYS * 86400
    return [h for h in store.get("au_hist") or [] if h.get("t", 0) >= cut][:HIST_MAX]


def add_history(entries):
    store.put("au_hist", (sorted(entries, key=lambda e: -e["t"]) + history())[:HIST_MAX])


# ---------------- a run ----------------
def _script():
    src = open(imgcheck.__file__, encoding="utf-8").read()
    src = src.split('\nif __name__ == "__main__":', 1)[0]
    return src + "\n\n" + open(os.path.join(HERE, "au_remote.py"), encoding="utf-8").read()


def _item(name, s):
    return {"name": name, "mode": s["mode"], "rollback": s["rollback"], "health": s["health"], "prune": s["prune"]}


def _with_prev(items):
    """Tell the server which images Pi Pilot downloaded before, so earlier downloads can be found and removed."""
    dl = store.get("au_dl") or {}
    ids = sorted({i for v in dl.values() for i in v})[:200]
    return [dict(i, prev=ids) for i in items]


def _remember_downloads(results):
    dl = store.get("au_dl") or {}
    for r in results:
        if r.get("new_id") and r.get("ref"):
            dl[r["ref"]] = ([r["new_id"]] + [x for x in dl.get(r["ref"], []) if x != r["new_id"]])[:10]
    store.put("au_dl", dl)


def _entry(r, steps, why):
    took = r.get("t") or 0
    return {"t": time.time() - took, "ct": r["ct"], "res": r["res"], "from": r.get("from") or "", "to": r.get("to") or "",
            "took": took, "why": why, "steps": steps}


def _note_history(entries, note):
    """Add the email line to runs that are already in the history (kept back while Pi Pilot updated itself)."""
    keys = {(e["ct"], round(e["t"])) for e in entries}
    hist = store.get("au_hist") or []
    for h in hist:
        if (h.get("ct"), round(h.get("t", 0))) in keys:
            h.setdefault("steps", []).append({"s": h.get("took", 0), "m": note[0], "k": note[1]})
    store.put("au_hist", hist)


def _tg_text(server, pick, started):
    title, _ = mailer.headline(server, pick)
    lines = []
    for e in sorted(pick, key=lambda x: ({"failed": 0, "rolledback": 1, "updated": 2}.get(x["res"], 3), x["ct"])):
        label = mailer.RES.get(e["res"], (e["res"].title(), ""))[0]
        ver = f' · {e.get("from") or "?"} → {e.get("to") or "?"}' if e.get("to") and e.get("to") != e.get("from") else ""
        mark = {"updated": "✅", "failed": "🔴", "rolledback": "🟠"}.get(e["res"], "🔵")
        lines.append(f"{mark} <b>{notifier.esc(e['ct'])}</b>: {label}{notifier.esc(ver)}")
    when = mailer._when(started)
    return f"<b>{notifier.esc(title)}</b>\nAutomatic updates · check at {notifier.esc(when)}\n" + "\n".join(lines) + notifier.tg_link()


async def _mail(pick, started, job=None):
    """One message for a whole run (email and/or Telegram). Entries marked _held were saved before Pi Pilot replaced itself."""
    srv = current()
    mail_on, tg_on = notifier.wants("autoupdate", srv.id)
    if not pick or not (mail_on or tg_on):
        for e in pick:
            e.pop("_held", None)
        return
    subject, body, text = mailer.render(srv.name, pick, started, time.time() - started, mailer.settings().get("link", ""))
    notes = await notifier.deliver("autoupdate", srv.id, email=(subject, body, text), tg=_tg_text(srv.name, pick, started),
                                   force=(mail_on, tg_on))
    old = [e for e in pick if e.pop("_held", False)]
    for note in notes:
        for e in pick:
            if e not in old:
                e["steps"].append({"s": e["took"], "m": note[0], "k": note[1]})
        if old:
            _note_history(old, note)
        if job:
            job.log(note[0])


def _take_held():
    """Results an earlier run kept back so they go out in one email with Pi Pilot's own update."""
    h = store.get("au_mail_hold") or {}
    if h:
        store.drop("au_mail_hold")
    return [dict(e, _held=True) for e in h.get("entries") or []], h.get("started")


HOLD_MAX = 45 * 60     # a held email goes out on its own if Pi Pilot's own update never reports back


async def send_stale_hold():
    h = store.get("au_mail_hold") or {}
    if h and not (store.get("au_pending") or {}).get("base") and time.time() - h.get("t", 0) > HOLD_MAX:
        held, started = _take_held()
        await _mail(held, started or time.time())


async def _finish(entries, quiet, why, started, cfg, job=None, checked=0, hold=False, held=False):
    """Save history, raise notifications and send the email for one finished run.
    hold: Pi Pilot replaces itself next, so keep this run's email back and send it with that result.
    held: this is that result, so add what was kept back and send one email."""
    srv = current()
    real = [e for e in entries if e["res"] in ("updated", "downloaded", "rolledback", "failed")]
    if not real and (why == "manual" or time.time() - max([h["t"] for h in history() if h["ct"] == "*"] or [0]) > 20 * 3600):
        waiting = sum(1 for e in quiet if e["res"] == "waiting")
        one = quiet[0] if checked == 1 and len(quiet) == 1 else None    # a check of one container is shown under its own name
        real.append({"t": started, "ct": one["ct"] if one else "*", "res": "waiting" if one and one["res"] == "waiting" else "current",
                     "from": (one or {}).get("from", ""), "to": (one or {}).get("to", "") if one and one["res"] == "waiting" else "", "took": round(time.time() - started), "why": why,
                     "steps": one["steps"] if one else [
                         {"s": 0, "m": f"Checked {checked} image{'s' if checked != 1 else ''} against their registries", "k": ""},
                         {"s": round(time.time() - started), "k": "ok", "m": "All up to date" + (f" · {waiting} downloaded and waiting for you" if waiting else "")}]})
    store.put("au_last", {"t": started, "n": checked})
    # email: per container, which outcomes it wants to hear about
    pick = []
    for e in real:
        if e["ct"] == "*":
            continue
        m = effective(cfg, e["ct"])["mail"]
        if (e["res"] == "updated" and m["done"]) or (e["res"] in ("failed", "rolledback") and m["fail"]) or (e["res"] == "downloaded" and m["wait"]):
            pick.append(e)
    if hold:
        if pick:
            store.put("au_mail_hold", {"t": time.time(), "started": started,
                                       "entries": [{k: v for k, v in e.items() if k != "ref"} for e in pick]})
            for e in pick:
                e["steps"].append({"s": e["took"], "m": "Email waits for Pi Pilot's own update, so one email covers the whole run", "k": "muted"})
            if job:
                job.log("The email waits for Pi Pilot's own update, so one email covers the whole run")
    else:
        if held:
            old, first = _take_held()
            pick, started = old + pick, min(started, first or started)
        await _mail(pick, started, job)
    add_history(real)
    names = lambda res: ", ".join(e["ct"] for e in real if e["res"] in res and not e.get("self"))  # noqa: E731   (Pi Pilot's own hand-off isn't "waiting for you")
    if names(("updated",)):
        notify("ok", "Containers Updated", f"{names(('updated',))} now run{'s' if ',' not in names(('updated',)) else ''} the newest image.", "containers")
    if names(("rolledback",)):
        notify("warn", "Update Rolled Back", f"{names(('rolledback',))}: the new image didn't start properly, so the old one is running again.", "containers")
    if names(("failed",)):
        notify("bad", "Automatic Update Failed", f"{names(('failed',))}. See Containers → Auto-Update → History.", "containers", key="au-failed-" + names(("failed",)))
    if names(("downloaded",)):
        notify("info", "New Images Downloaded", f"{names(('downloaded',))}: ready for you to redeploy.", "containers")
    imgcheck.forget(srv.id, [e.get("ref") for e in entries if e.get("ref")])


async def _run(job, items, why, cfg):
    started = time.time()
    job.log(f"Checking {len(items)} container{'s' if len(items) != 1 else ''}: {', '.join(i['name'] for i in items)}")
    payload = {"items": _with_prev(items), "self": SELF_ID}
    proc = await host.process("python3 -I -", stdin_text=with_arg(_script(), json.dumps(payload)))
    steps, entries, quiet, self_wait = {}, [], [], None
    done = 0
    try:
        async for line in proc.lines():
            try:
                ev = json.loads(line)
            except ValueError:
                if line.strip():
                    job.log(line.strip()[:300])
                continue
            if ev.get("ev") == "step":
                steps.setdefault(ev["ct"], []).append({"s": ev.get("t", 0), "m": ev.get("m", ""), "k": ev.get("k", "")})
                job.log(f"{ev['ct']}: {ev.get('m', '')}")
            elif ev.get("ev") == "result":
                done += 1
                job.set(done=done, total=len(items), ct=ev["ct"])
                e = _entry(ev, steps.pop(ev["ct"], []), why)
                e["ref"] = ev.get("ref")
                e["self"] = bool(ev.get("self"))
                _remember_downloads([ev])
                if ev.get("res") in ("current", "skipped", "waiting"):
                    quiet.append(e)
                else:
                    entries.append(e)
                want = next((i for i in items if i["name"] == ev["ct"]), {})
                if SELF_ID and want.get("mode") == "redeploy" and ev.get("res") in ("downloaded", "waiting") and ev.get("self"):
                    self_wait = want
        code = await proc.wait()
    finally:
        proc.close()
    if done < len(items):
        raise RuntimeError("The update run on the server stopped early" + (f" (exit code {code})" if code else "") +
                           (": python3 isn't installed there" if code == 127 else ""))
    await _finish(entries, quiet, why, started, cfg, job, checked=len(items), hold=bool(self_wait))
    if self_wait:
        try:
            await start_self(self_wait, why)
        except RuntimeError as err:
            fail = {"t": time.time(), "ct": self_wait["name"], "res": "failed", "from": "", "to": "", "took": 0, "why": why,
                    "steps": [{"s": 0, "m": str(err), "k": "bad"}]}
            await _finish([fail], [], why, started, cfg, job, checked=1, held=True)
            raise
        job.log("Pi Pilot's own update runs on its own now: Pi Pilot restarts in a moment")
    return {"updated": [e["ct"] for e in entries if e["res"] == "updated"], "problems": [e["ct"] for e in entries if e["res"] in ("failed", "rolledback")],
            "downloaded": [e["ct"] for e in entries if e["res"] == "downloaded"], "checked": len(items)}


def compose_busy():
    """A Compose deploy, redeploy, stop, start or delete is running on this server (or about to)."""
    import api_compose   # here, not at the top: api_compose imports this module
    sid = current().id
    return bool(jobs.running("compose")) or any(k[0] == sid for k in api_compose._CLAIMED)


def start_run(items, why, cfg):
    if not items:
        raise HTTPError(400, "Nothing to check: Auto-Update is off for every container")
    if compose_busy():
        if why != "schedule":
            raise HTTPError(409, "A Compose deploy or change is running on this server. Wait for it to finish, then run Auto-Update.")
        # the schedule waits for it (up to an hour) instead of recreating containers in the middle of it
        store.put("au_wait", {"names": [i["name"] for i in items], "until": time.time() + 3600})
        log.info("scheduled update on %s waits: a Compose change is running", current().name)
        return None
    running = jobs.running("autoupdate")
    if running:
        return running[0]
    return jobs.start("autoupdate", "Automatic Update", lambda job: _run(job, items, why, cfg), meta={"names": [i["name"] for i in items]})


# ---------------- Pi Pilot updating itself ----------------
async def start_self(item, why):
    """Recreating Pi Pilot's own container stops Pi Pilot, so that run is left to work on its own on the server."""
    base = f"/tmp/pp-au-{secrets.token_hex(6)}"
    payload = json.dumps({"items": _with_prev([dict(item, mode="redeploy")]), "self": SELF_ID, "detached": True})
    cmd = (f"umask 077; cat > {base}.py && (setsid nohup python3 -I {base}.py {q(payload)} > {base}.log 2>&1 < /dev/null &) && echo started")
    store.put("au_pending", {"base": base, "t": time.time(), "ct": item["name"], "why": why})
    r = await host.run(cmd, input=_script(), timeout=30)
    if "started" not in r.out:
        store.put("au_pending", {})
        raise RuntimeError("Couldn't start Pi Pilot's own update: " + (r.err or r.out).strip()[:200])


async def check_pending():
    p = store.get("au_pending") or {}
    if not p.get("base"):
        await send_stale_hold()
        return
    r = await host.run(f"cat {q(p['base'] + '.log')} 2>/dev/null", timeout=20)
    lines = [ln for ln in r.out.splitlines() if ln.startswith("{")]
    evs = []
    for ln in lines:
        try:
            evs.append(json.loads(ln))
        except ValueError:
            pass
    ended = any(e.get("ev") == "end" for e in evs)
    if not ended and time.time() - p["t"] < 1800:
        return
    steps = [{"s": e.get("t", 0), "m": e.get("m", ""), "k": e.get("k", "")} for e in evs if e.get("ev") == "step"]
    res = next((e for e in evs if e.get("ev") == "result"), None)
    if res:
        entry = _entry(res, steps, p.get("why", "schedule"))
    else:
        entry = {"t": p["t"], "ct": p["ct"], "res": "failed", "from": "", "to": "", "took": 0, "why": p.get("why", ""),
                 "steps": steps + [{"s": 0, "m": "Lost track of Pi Pilot's own update: it left no result", "k": "bad"}]}
    entry["ref"] = (res or {}).get("ref")
    if entry["res"] in ("skipped", "current", "waiting"):
        entry["res"] = "failed"      # it was started to replace Pi Pilot; anything short of that is worth a look
        entry["steps"].append({"s": entry["took"], "m": "Pi Pilot wasn't replaced", "k": "bad"})
    store.put("au_pending", {})
    await host.run(f"rm -f {q(p['base'] + '.py')} {q(p['base'] + '.log')}", timeout=20)
    await _finish([entry], [], entry["why"], entry["t"], load(), checked=1, held=True)


# ---------------- the schedule ----------------
async def tick():
    srv = current()
    if not srv.cfg.get("watch", True):
        return
    cfg = load()
    if not cfg["on"]:
        return
    w = store.get("au_wait")
    if w:
        if time.time() > w.get("until", 0):
            store.drop("au_wait")
        elif not compose_busy():
            store.drop("au_wait")
            start_run([_item(n, effective(cfg, n)) for n in w.get("names", []) if NAME_RX.match(n)], "schedule", cfg)
            return
    now = await sclock.now()            # the server's own clock (or Pi Pilot's, if chosen in App Settings → Time)
    if now is None:
        return
    stamp = now.strftime("%Y%m%d%H%M")
    if store.get("au_tick") == stamp:
        return
    scheds = [cfg["def"]] + [c for c in cfg["cts"].values() if not c.get("follow")]
    if not any(due(s, now) for s in scheds):
        return
    store.put("au_tick", stamp)
    r = await host.run("docker ps -a --format '{{.Names}}'", timeout=20)
    if not r.ok:
        return
    items = []
    for name in r.out.split():
        s = effective(cfg, name)
        if due(s, now):
            items.append(_item(name, s))
    if items:
        start_run(items, "schedule", cfg)


async def scheduler():
    await asyncio.sleep(25)
    while True:
        try:
            await check_pending()
        except Exception as e:  # noqa: BLE001
            log.info("%s: auto-update: %s", current().name, e)
        await asyncio.sleep(60 - time.time() % 60 + 1)
        try:
            await tick()
        except Exception as e:  # noqa: BLE001
            log.info("%s: auto-update: %s", current().name, e)


# ---------------- API ----------------
def register(app):
    @app.route("GET", "/api/autoupdate")
    async def get_au(req):
        running = jobs.running("autoupdate")
        return json_response({"settings": load(), "hist": history(), "last": store.get("au_last") or {},
                              "smtp": mailer.configured(), "self": SELF_ID, "running": running[0].id if running else None,
                              "pending": bool((store.get("au_pending") or {}).get("base"))})

    @app.route("POST", "/api/autoupdate")
    async def save_au(req):
        b = await req.json()
        d = _norm(b.get("def"), DEF)
        cts = {}
        raw = b.get("cts") or {}
        if not isinstance(raw, dict) or len(raw) > 300:
            raise HTTPError(400, "Too many containers in one save")
        for n, c in raw.items():
            if not (isinstance(n, str) and NAME_RX.match(n) and isinstance(c, dict)):
                raise HTTPError(400, "Bad container name")
            cts[n] = {"follow": True} if c.get("follow") else dict(_norm(c, d), follow=False)
        cfg = {"on": bool(b.get("on", True)), "def": d, "cts": cts}
        store.put("autoupdate", cfg)
        return json_response({"settings": load()})

    @app.route("POST", "/api/autoupdate/run")
    async def run_au(req):
        b = await req.json()
        cfg = load()
        names = b.get("names")
        r = await host.run("docker ps -a --format '{{.Names}}'", timeout=20, check=True)
        have = r.out.split()
        if names:
            if not isinstance(names, list) or not all(isinstance(n, str) and NAME_RX.match(n) for n in names):
                raise HTTPError(400, "Bad container name")
            missing = [n for n in names if n not in have]
            if missing:
                raise HTTPError(404, f"No container called {missing[0]}")
            off = [n for n in names if effective(cfg, n)["mode"] == "off"]
            if off:
                raise HTTPError(400, f"Auto-Update is off for {off[0]}: choose Download Only or Download And Redeploy first")
        else:
            names = [n for n in have if effective(cfg, n)["mode"] != "off"]
        job = start_run([_item(n, effective(cfg, n)) for n in names], "manual", cfg)
        return json_response(job.info())
