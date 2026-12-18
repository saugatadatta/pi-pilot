"""Services, startup items and scheduled tasks (cron jobs and systemd timers)."""
import datetime as dt
import json
import re
import time

from api_core import PROTECTED_UNITS, device_info
from host import host, q
from live import live
from web import HTTPError, json_response

UNIT_RX = re.compile(r"^[A-Za-z0-9@_.\-]{1,120}\Z")
CAUTION = {"docker": "Stops every container, including this app", "containerd": "Docker depends on it; stopping it stops every container",
           "docker.socket": "Docker starts through it"}
CRON_FIELD = r"(\*|\d{1,2}(-\d{1,2})?)(/\d{1,2})?(,(\*|\d{1,2}(-\d{1,2})?)(/\d{1,2})?)*"
CRON_RX = re.compile(rf"^(@(reboot|hourly|daily|weekly|monthly|yearly)|{CRON_FIELD} {CRON_FIELD} {CRON_FIELD} {CRON_FIELD} ({CRON_FIELD}|[a-zA-Z]{{3}}(-[a-zA-Z]{{3}})?))$")
DISABLED = "#pipilot-off# "
NAME_TAG = "# pipilot-name: "


def parse_show(text):
    units, cur = [], {}
    for ln in text.split("\n"):
        if not ln.strip():
            if cur:
                units.append(cur)
                cur = {}
            continue
        k, _, v = ln.partition("=")
        # systemd repeats Timers* keys once per rule (OnBootUSec, OnUnitActiveUSec…): keep them all
        cur[k] = (cur[k] + "\n" + v) if k.startswith("Timers") and k in cur else v
    if cur:
        units.append(cur)
    return units


def mono_to_epoch(usec, now_mono, now):
    try:
        u = int(usec)
    except (TypeError, ValueError):
        return None
    return now - (now_mono - u / 1e6) if u else None


async def services_data():
    r = await host.run(r"""
systemctl list-units --type=service --all --no-legend --plain 2>/dev/null | awk '{print $1}' > /tmp/.pp_units
systemctl list-unit-files --type=service --no-legend 2>/dev/null | awk '{print $1}' >> /tmp/.pp_units
sort -u /tmp/.pp_units | grep -v '@\.service$' | xargs systemctl show -p Id -p Description -p LoadState -p ActiveState -p SubState -p UnitFileState -p MemoryCurrent -p ActiveEnterTimestampMonotonic -p MainPID -p Result 2>/dev/null
rm -f /tmp/.pp_units
echo '#MEM'; for f in /sys/fs/cgroup/system.slice/*.service/memory.current; do [ -f "$f" ] && echo "$(basename $(dirname $f)) $(cat $f)"; done
echo '#NOW'; cat /proc/uptime
""", timeout=30)
    body, _, now = r.out.partition("#NOW")
    body, _, memtxt = body.partition("#MEM")
    mems = {}
    for ln in memtxt.splitlines():
        p = ln.split()
        if len(p) == 2 and p[1].isdigit():
            mems[p[0]] = int(p[1])
    seen = set()
    # The Pi kernel boots with cgroup_disable=memory, so add up the live reader's per-process memory instead
    rss = {}
    for pr in (live.last or {}).get("procs", []):
        cg = pr[11] if len(pr) > 11 else ""
        if isinstance(cg, str) and cg.startswith("s:"):
            rss[cg[2:]] = rss.get(cg[2:], 0) + int((pr[6] or 0) * 1048576)
    up = float(now.split()[0]) if now.split() else 0
    t = time.time()
    out = []
    for u in parse_show(body):
        if u.get("LoadState") not in ("loaded",):
            continue
        uid = u.get("Id", "")
        if uid in seen:
            continue
        seen.add(uid)
        name = uid[:-8] if uid.endswith(".service") else uid
        if u.get("UnitFileState") in ("static", "indirect", "generated", "transient", "alias") and u.get("ActiveState") != "active":
            continue
        mem = str(mems.get(uid) or rss.get(name) or u.get("MemoryCurrent", ""))
        since = mono_to_epoch(u.get("ActiveEnterTimestampMonotonic"), up, t) if u.get("ActiveState") == "active" else None
        out.append({"name": name, "desc": u.get("Description", ""), "active": u.get("ActiveState"), "sub": u.get("SubState"),
                    "enabled": u.get("UnitFileState"), "mem": int(mem) if mem.isdigit() else None, "since": since,
                    "pid": int(u.get("MainPID") or 0), "result": u.get("Result"),
                    "protected": PROTECTED_UNITS.get(name), "caution": CAUTION.get(name)})
    out.sort(key=lambda s: (s["protected"] is None, s["caution"] is None, s["name"].lower()))
    return out


async def unit_action(unit, act):
    if not UNIT_RX.match(unit):
        raise HTTPError(400, "Bad unit name")
    base = unit[:-8] if unit.endswith(".service") else unit
    if act in ("stop", "disable", "mask") and (base in PROTECTED_UNITS):
        raise HTTPError(403, f"{base} is protected: {PROTECTED_UNITS[base]}")
    if act not in ("start", "stop", "restart", "enable", "disable"):
        raise HTTPError(400, "Unknown action")
    r = await host.run(f"systemctl {act} {q(unit)}", sudo=True, timeout=90)
    if not r.ok:
        raise HTTPError(400, (r.err or r.out).strip().splitlines()[-1] if (r.err or r.out).strip() else "Failed")
    st = await host.run(f"systemctl is-active {q(unit)}; systemctl is-enabled {q(unit)}", timeout=15)
    a, e = (st.out.split() + ["", ""])[:2]
    return {"ok": True, "active": a, "enabled": e}


async def me():
    """The user Pi Pilot signs in as on this server (pi on a Pi, azureuser on Azure…)."""
    return (await device_info()).get("user") or "pi"


async def read_crontab(user):
    own = user == await me()
    cmd = "crontab -l" if own else f"crontab -l -u {q(user)}"
    r = await host.run(cmd + " 2>/dev/null", sudo=not own, timeout=15)
    return r.out if r.ok else ""


async def write_crontab(user, text):
    if not text.endswith("\n"):
        text += "\n"
    own = user == await me()
    cmd = "crontab -" if own else f"crontab -u {q(user)} -"
    r = await host.run(cmd, sudo=not own, input=text, timeout=15)
    if not r.ok:
        raise HTTPError(400, "crontab refused it: " + (r.err or r.out).strip())


def parse_crontab(text, user):
    jobs_, lines = [], text.split("\n")
    name = None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith(NAME_TAG):
            name = s[len(NAME_TAG):].strip()
            continue
        on = True
        if s.startswith(DISABLED):
            s, on = s[len(DISABLED):], False
        elif not s or s.startswith("#") or re.match(r"^[A-Z_]+=", s):
            name = None
            continue
        parts = s.split()
        if s.startswith("@"):
            sched, cmd = parts[0], " ".join(parts[1:])
        else:
            sched, cmd = " ".join(parts[:5]), " ".join(parts[5:])
        jobs_.append({"line": i, "user": user, "schedule": sched, "cmd": cmd, "on": on, "name": name or short_cmd(cmd)})
        name = None
    return jobs_


def short_cmd(cmd):
    c = re.sub(r"\s*[>&|].*$", "", cmd).strip()
    return (c[:60] + "…") if len(c) > 60 else c


# ---------- schedules in plain words ----------
# Every schedule (cron line, systemd timer rule, interval) is shown the same way,
# e.g. "Every day at 06:00 and 18:00", "Every Sunday at 03:10", "15 min after start, then every day".
DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DAY_ABBR = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}


def _ordinal(n):
    n = int(n)
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _and(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _times(hours, minute):
    """'06,18' + '00' -> '06:00 and 18:00'; None when the parts aren't plain numbers."""
    hs, ms = hours.split(","), minute.split(",")
    if not all(x.isdigit() for x in hs + ms):
        return None
    return _and([f"{int(h):02d}:{int(m):02d}" for h in hs for m in ms])


def _days(spec):
    """'Sun' / 'Mon..Fri' / 'Sat,Sun' / cron '1-5' -> words; None if unreadable."""
    s = spec.lower()
    if s in ("mon..fri", "mon-fri", "1-5"):
        return "weekday"
    if s in ("sat,sun", "sat..sun", "0,6", "6,0", "6-7"):
        return "Saturday and Sunday"
    out = []
    for part in s.split(","):
        if part.isdigit() and int(part) < 8:
            out.append(DAY_NAMES[int(part)])
        elif part[:3] in DAY_ABBR:
            out.append(DAY_ABBR[part[:3]])
        else:
            return None
    return _and(out)


def describe(sched):
    """A cron schedule (5 fields, or 6 with seconds first) in plain words."""
    named = {"@reboot": "At every start", "@hourly": "Every hour", "@daily": "Every day at 00:00", "@midnight": "Every day at 00:00",
             "@weekly": "Every Sunday at 00:00", "@monthly": "On the 1st of every month at 00:00", "@yearly": "Every 1 January at 00:00",
             "@annually": "Every 1 January at 00:00"}
    if sched in named:
        return named[sched]
    p = sched.split()
    if len(p) == 6:
        p = p[1:]
    if len(p) != 5:
        return sched
    mi, h, dom, mon, dow = p
    if mi == "*" and h == "*" and dom == mon == dow == "*":
        return "Every minute"
    if mi.startswith("*/") and h == "*" and dom == mon == dow == "*":
        return f"Every {mi[2:]} minutes"
    st = re.fullmatch(r"(\d+)(?:-\d+)?/(\d+)", mi)   # '5-55/10' or '5/10' -> every 10 minutes from :05
    if st and h == "*" and dom == mon == dow == "*":
        a, n = int(st.group(1)), int(st.group(2))
        return f"Every {n} minutes" + (f", from {a} min past" if a else "")
    st = re.fullmatch(r"(\d+)(?:-\d+)?/(\d+)", h)    # '0 2-22/4 * * *' -> every 4 hours from 02:00
    if st and mi.isdigit() and dom == mon == dow == "*":
        return f"Every {int(st.group(2))} hours from {int(st.group(1)):02d}:{int(mi):02d}"
    if mi.isdigit() and h == "*" and dom == mon == dow == "*":
        return "Every hour" if int(mi) == 0 else f"Every hour at {int(mi)} min past"
    if mi.isdigit() and h.startswith("*/") and dom == mon == dow == "*":
        return f"Every {h[2:]} hours" + (f" at {int(mi)} min past" if int(mi) else "")
    t = _times(h, mi)
    if t:
        if dom == mon == "*" and dow == "*":
            return f"Every day at {t}"
        if dom == mon == "*":
            d = _days(dow)
            if d:
                return f"Every {d} at {t}"
        if mon == "*" and dow == "*" and dom.isdigit():
            return f"On the {_ordinal(dom)} of every month at {t}"
        if mon == "*" and dow == "*" and re.fullmatch(r"(\*|1)/\d+", dom):
            # a day step restarts each month: */40 can only hit the 1st, */10 hits the 1st, 11th, 21st and 31st
            n = int(dom.split("/")[1])
            days = list(range(1, 32, n)) if n > 0 else []
            if len(days) == 1:
                return f"On the 1st of every month at {t}"
            if days:
                return f"Every {n} days at {t} (counting from the 1st of each month)"
    return "Cron " + sched


def _span(v):
    """systemd time span '1d' / '15min' / '3h' / '1w' / '30s' -> words."""
    m = re.fullmatch(r"\s*(\d+)\s*(us|ms|s|sec|min|m|h|d|w|month|y)?\s*", v or "")
    if not m:
        return v
    n, u = int(m.group(1)), m.group(2) or "s"
    word = {"s": "second", "sec": "second", "min": "minute", "m": "minute", "h": "hour", "d": "day", "w": "week",
            "month": "month", "y": "year"}.get(u, u)
    if word == "minute":
        return f"{n} min"
    return word if n == 1 else f"{n} {word}s"


def describe_monotonic(text):
    """TimersMonotonic '{ OnBootUSec=15min ... } { OnUnitActiveUSec=1d ... }' -> '15 min after start, then every day'."""
    rules = dict(re.findall(r"(On\w+?USec)=([^;}\s]+(?:\s+[^;}\s=]+)*?)\s*;", text or ""))
    first = rules.get("OnBootUSec") or rules.get("OnStartupUSec")
    every = rules.get("OnUnitActiveUSec") or rules.get("OnUnitInactiveUSec")
    if first and every:
        return f"{_span(first)} after start, then every {_span(every)}"
    if every:
        return f"Every {_span(every)}"
    if first:
        return f"{_span(first)} after start"
    return "After start"


def describe_calendar(spec):
    """systemd OnCalendar (as systemctl normalises it) -> words, e.g. 'Sun *-*-* 03:10:00' -> 'Every Sunday at 03:10'."""
    s = spec.strip()
    simple = {"minutely": "Every minute", "hourly": "Every hour", "daily": "Every day at 00:00", "weekly": "Every Monday at 00:00",
              "monthly": "On the 1st of every month at 00:00", "yearly": "Every 1 January at 00:00"}
    if s.lower() in simple:
        return simple[s.lower()]
    m = re.fullmatch(r"(?:(\S+)\s+)?(\*|\d{4})-(\*|[\d,]+)-(\*|[\d,]+)\s+([\d,*/]+):([\d,*/]+)(?::[\d.*/]+)?", s)
    if not m:
        return s
    dow, year, mon, dom, h, mi = m.groups()
    every_day = not dow and dom == mon == "*"
    on_days = ""
    if dow and dom == mon == "*" and _days(dow):   # 'Mon *-*-* *:00/10' -> '…, on Monday'
        on_days = ", on " + ("weekdays" if _days(dow) == "weekday" else _days(dow))
        every_day = True
    if h == "*" and mi == "*":
        return "Every minute" + on_days if every_day else s
    st = re.fullmatch(r"(\d+)/(\d+)", mi)
    if h == "*" and st:   # '*:00/10' -> every 10 minutes, '*:05/15' -> every 15 minutes from :05
        a, n = int(st.group(1)), int(st.group(2))
        when = "Every minute" if n == 1 else f"Every {n} minutes" + (f", from {a} min past" if a else "")
        return when + on_days if every_day else s
    st = re.fullmatch(r"(\d+)/(\d+)", h)
    if st and mi.isdigit():   # '00/6:30' -> every 6 hours from 00:30
        a, n = int(st.group(1)), int(st.group(2))
        return (f"Every {n} hours from {a:02d}:{int(mi):02d}" if n > 1 else f"Every hour at {int(mi)} min past") + on_days if every_day else s
    if on_days:
        every_day = False   # the plain-time forms below name the days themselves
    if h == "*" and mi.isdigit():
        when = "Every hour" if int(mi) == 0 else f"Every hour at {int(mi)} min past"
        return when + on_days if (not dow or on_days) and dom == mon == "*" else s
    if h.startswith("*/") and mi.isdigit():
        return f"Every {h[2:]} hours" + on_days if (not dow or on_days) and dom == mon == "*" else s
    t = _times(h, mi)
    if not t:
        return s
    if year == "*" and mon == "*" and dom == "*":
        if not dow:
            return f"Every day at {t}"
        d = _days(dow)
        return f"Every {d} at {t}" if d else s
    if year == "*" and mon == "*" and not dow and dom.replace(",", "").isdigit():
        return f"On the {_and([_ordinal(x) for x in dom.split(',')])} of every month at {t}"
    return s


def register(app):
    @app.route("GET", "/api/services")
    async def services(req):
        return json_response({"services": await services_data()})

    @app.route("POST", "/api/services/{unit}/{act}")
    async def service_act(req):
        return json_response(await unit_action(req.params["unit"], req.params["act"]))

    # ---------------- startup ----------------
    @app.route("GET", "/api/startup")
    async def startup(req):
        r = await host.run(r"""
systemd-analyze 2>/dev/null | head -1
echo '#BLAME'; systemd-analyze blame --no-pager 2>/dev/null | head -60
echo '#EN'; systemctl list-unit-files --type=service --state=enabled,disabled --no-legend 2>/dev/null
echo '#CT'; docker ps -a --format '{{.Names}}' 2>/dev/null | while read n; do echo "$n $(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$n")"; done
""", timeout=40)
        head, _, rest = r.out.partition("#BLAME")
        blame_txt, _, rest = rest.partition("#EN")
        en_txt, _, ct_txt = rest.partition("#CT")
        blame = {}
        for ln in blame_txt.splitlines():
            m = re.match(r"\s*((?:[\d.]+min )?[\d.]+m?s)\s+(\S+)", ln)
            if m:
                tstr = m.group(1)
                secs = 0.0
                for part in tstr.split():
                    if part.endswith("min"):
                        secs += float(part[:-3]) * 60
                    elif part.endswith("ms"):
                        secs += float(part[:-2]) / 1000
                    elif part.endswith("s"):
                        secs += float(part[:-1])
                blame[m.group(2)] = secs
        items = []
        for ln in en_txt.splitlines():
            p = ln.split()
            if len(p) >= 2 and p[0].endswith(".service") and "@" not in p[0]:
                n = p[0][:-8]
                items.append({"name": n, "kind": "Service", "enabled": p[1] == "enabled", "secs": blame.get(p[0]),
                              "protected": PROTECTED_UNITS.get(n), "caution": "Waits for the network before services that need it start" if "wait-online" in n else None})
        for ln in ct_txt.splitlines():
            p = ln.split()
            if len(p) == 2:
                items.append({"name": p[0], "kind": "Container", "enabled": p[1] in ("always", "unless-stopped"), "policy": p[1], "secs": None})
        m = re.search(r"Startup finished in (.*?)(?: = ([\d.]+s|[\d.]+min [\d.]+s))?$", head.strip())
        parts = {}
        if m:
            for seg in m.group(1).split(" + "):
                mm = re.match(r"([\d.]+min )?([\d.]+)(m?s) \((\w+)\)", seg.strip())
                if mm:
                    v = float(mm.group(2)) / (1000 if mm.group(3) == "ms" else 1) + (float(mm.group(1)[:-4]) * 60 if mm.group(1) else 0)
                    parts[mm.group(4)] = round(v, 1)
        total = round(sum(parts.values()), 1) if parts else None
        items.sort(key=lambda x: (-(x["secs"] or 0), x["name"]))
        return json_response({"summary": head.strip(), "parts": parts, "total": total, "items": items})

    @app.route("GET", "/api/startup/chain")
    async def chain(req):
        r = await host.run("systemd-analyze critical-chain --no-pager 2>&1 | head -60", timeout=30)
        return json_response({"text": r.out})

    @app.route("POST", "/api/startup/toggle")
    async def startup_toggle(req):
        b = await req.json()
        name, kind, on = str(b.get("name", "")), b.get("kind"), bool(b.get("on"))
        if kind == "Container":
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}", name):
                raise HTTPError(400, "Bad name")
            if name == "pi-pilot" and not on:
                raise HTTPError(403, "Pi Pilot needs to start at boot to be reachable")
            await host.run(f"docker update --restart={'unless-stopped' if on else 'no'} {q(name)}", timeout=20, check=True, what="Restart policy")
            return json_response({"ok": True})
        return json_response(await unit_action(name + ".service", "enable" if on else "disable"))

    # ---------------- scheduled tasks ----------------
    @app.route("GET", "/api/tasks")
    async def tasks(req):
        r = await host.run(r"""
echo '#TIMERS'; systemctl list-timers --all --output=json --no-pager 2>/dev/null
echo '#TSHOW'; systemctl list-timers --all --no-legend --plain 2>/dev/null | grep -oE '[A-Za-z0-9@_.-]+\.timer' | sort -u | xargs -r systemctl show -p Id -p UnitFileState -p ActiveState -p Description -p Triggers -p TimersCalendar -p TimersMonotonic 2>/dev/null
echo '#RES'; systemctl list-timers --all --no-legend --plain 2>/dev/null | grep -oE '[A-Za-z0-9@_.-]+\.service' | sort -u | xargs -r systemctl show -p Id -p Result -p ExecMainStatus -p ExecMainExitTimestamp 2>/dev/null
echo '#CROND'; for f in /etc/cron.d/*; do [ -f "$f" ] && grep -vE '^\s*(#|$|[A-Z_]+=)' "$f" | sed "s|^|$(basename $f)\t|"; done
echo '#CRONLOG'; sudo -n journalctl -u cron --since -7d --no-pager -o short-iso 2>/dev/null | grep 'CMD (' | tail -300
""", timeout=40)
        sec, cur = {}, None
        for ln in r.out.split("\n"):
            if ln.startswith("#") and ln[1:] in ("TIMERS", "TSHOW", "RES", "CROND", "CRONLOG"):
                cur = ln[1:]
                sec[cur] = []
            elif cur:
                sec[cur].append(ln)
        out = []
        try:
            timers = json.loads("\n".join(sec.get("TIMERS", [])) or "[]")
        except ValueError:
            timers = []
        shows = {u.get("Id"): u for u in parse_show("\n".join(sec.get("TSHOW", [])))}
        res = {u.get("Id"): u for u in parse_show("\n".join(sec.get("RES", [])))}
        for t in timers:
            unit = t.get("unit", "")
            sh = shows.get(unit, {})
            svc = t.get("activates", "")
            rs = res.get(svc, {})
            cal = sh.get("TimersCalendar", "")
            m = re.search(r"OnCalendar=([^;]+)", cal)
            runs = describe_calendar(m.group(1)) if m else describe_monotonic(sh.get("TimersMonotonic", ""))
            nxt = (t.get("next") or 0) / 1e6 or None
            last = (t.get("last") or 0) / 1e6 or None
            result = rs.get("Result")
            out.append({"id": "timer:" + unit, "kind": "system", "name": sh.get("Description") or unit, "unit": unit, "service": svc,
                        "runs": runs, "rule": m.group(1).strip() if m else "",
                        "next": nxt, "last": last, "on": sh.get("UnitFileState") == "enabled" or sh.get("ActiveState") == "active",
                        "result": ("OK" if result == "success" else (result or "")) if last else "", "src": unit})
        cronlog = sec.get("CRONLOG", [])
        for user in dict.fromkeys((await me(), "root")):
            for j in parse_crontab(await read_crontab(user), user):
                last = None
                for ln in reversed(cronlog):
                    if f"({user}) CMD ({j['cmd']}" in ln:
                        last = ln.split()[0]
                        break
                out.append({"id": f"cron:{user}:{j['line']}", "kind": "user", "name": j["name"], "runs": describe(j["schedule"]),
                            "schedule": j["schedule"], "cmd": j["cmd"], "user": user, "on": j["on"], "last": last, "next": None,
                            "result": "", "src": f"crontab · {user}"})
        for ln in sec.get("CROND", []):
            if "\t" not in ln:
                continue
            f, rule = ln.split("\t", 1)
            p = rule.split()
            if len(p) < 7 and not rule.startswith("@"):
                continue
            sched = p[0] if rule.startswith("@") else " ".join(p[:5])
            rest = p[1:] if rule.startswith("@") else p[5:]
            nth = sum(1 for o in out if o["id"].startswith(f"crond:{f}:"))
            out.append({"id": f"crond:{f}:{nth}", "kind": "package", "name": f"{f} ({'weekly' if sched.split()[-1] != '*' else 'daily'})" if not rule.startswith("@") else f, "runs": describe(sched), "schedule": sched,
                        "cmd": " ".join(rest[1:]), "user": rest[0] if rest else "", "on": True, "last": None, "next": None, "result": "",
                        "src": f"/etc/cron.d/{f}"})
        # schedules that live inside containers (Watchtower)
        ct = await host.run("ids=$(docker ps -aq 2>/dev/null); [ -n \"$ids\" ] && docker inspect $ids || echo '[]'", timeout=20)
        try:
            cts = json.loads(ct.out or "[]")
        except ValueError:
            cts = []
        for c in cts:
            cfg = c.get("Config") or {}
            if "watchtower" not in (cfg.get("Image") or "").lower():
                continue
            env = dict(e.split("=", 1) for e in cfg.get("Env") or [] if "=" in e)
            args = c.get("Args") or []
            sched = env.get("WATCHTOWER_SCHEDULE")
            interval = env.get("WATCHTOWER_POLL_INTERVAL")
            for i, a in enumerate(args):
                if a in ("--schedule", "-s") and i + 1 < len(args):
                    sched = args[i + 1]
                if a in ("--interval", "-i") and i + 1 < len(args):
                    interval = args[i + 1]
            st = c.get("State") or {}
            running = st.get("Running")
            nxt, runs = None, "Every day"
            if sched:
                runs = describe(sched)
            elif interval and str(interval).isdigit():
                iv = int(interval)
                runs = ("Every day" if iv == 86400 else f"Every {_span(f'{iv // 86400}d')}" if iv % 86400 == 0
                        else f"Every {_span(f'{iv // 3600}h')}" if iv % 3600 == 0 else f"Every {_span(f'{max(1, iv // 60)}min')}")
                try:
                    started = dt.datetime.fromisoformat(st.get("StartedAt", "")[:26].rstrip("Z")).replace(tzinfo=dt.timezone.utc).timestamp()
                    k = int((time.time() - started) // iv) + 1
                    nxt = started + k * iv
                except ValueError:
                    pass
            out.append({"id": f"app:{c['Name'].lstrip('/')}", "kind": "app", "name": "Container Image Updates", "runs": runs,
                        "on": bool(running), "last": nxt - int(interval) if nxt and interval else None, "next": nxt if running else None,
                        "result": "", "src": f"{c['Name'].lstrip('/')} container"})
        return json_response({"tasks": out})

    async def find_cron(tid):
        m = re.fullmatch(r"cron:(pi|root):(\d+)", tid)
        if not m:
            raise HTTPError(400, "Only your own cron jobs can be changed this way")
        user, line = m.group(1), int(m.group(2))
        text = await read_crontab(user)
        lines = text.split("\n")
        jobs_ = parse_crontab(text, user)
        j = next((x for x in jobs_ if x["line"] == line), None)
        if not j:
            raise HTTPError(409, "The crontab changed. Refresh and try again.")
        return user, lines, j

    def cron_line(sched, cmd, on=True):
        return (DISABLED if not on else "") + f"{sched} {cmd}"

    def validate(b, own):
        sched = " ".join(str(b.get("schedule", "")).split())
        cmd = str(b.get("cmd", "")).strip()
        name = " ".join(str(b.get("name", "")).split())[:80]
        user = b.get("user") or own
        if user not in (own, "root"):
            raise HTTPError(400, f"Run as {own} or root")
        if not CRON_RX.match(sched):
            raise HTTPError(400, "That schedule isn't valid cron (five fields like 30 2 * * * or @daily)")
        if not cmd or "\n" in cmd or "\r" in cmd or len(cmd) > 1000:
            raise HTTPError(400, "Enter a one-line command")
        return sched, cmd, name, user

    @app.route("POST", "/api/tasks/cron")
    async def cron_create(req):
        sched, cmd, name, user = validate(await req.json(), await me())
        text = (await read_crontab(user)).rstrip("\n")
        add = (NAME_TAG + name + "\n" if name else "") + cron_line(sched, cmd)
        await write_crontab(user, (text + "\n" if text else "") + add + "\n")
        return json_response({"ok": True})

    @app.route("POST", "/api/tasks/cron/update")
    async def cron_update(req):
        b = await req.json()
        user, lines, j = await find_cron(str(b.get("id", "")))
        sched, cmd, name, _ = validate({**b, "user": user}, await me())
        lines[j["line"]] = cron_line(sched, cmd, j["on"])
        if j["line"] > 0 and lines[j["line"] - 1].strip().startswith(NAME_TAG):
            lines[j["line"] - 1] = NAME_TAG + name if name else ""
        elif name:
            lines.insert(j["line"], NAME_TAG + name)
        await write_crontab(user, "\n".join(lines))
        return json_response({"ok": True})

    @app.route("POST", "/api/tasks/toggle")
    async def toggle(req):
        b = await req.json()
        tid, on = str(b.get("id", "")), bool(b.get("on"))
        if tid.startswith("timer:"):
            unit = tid[6:]
            if not UNIT_RX.match(unit) or not unit.endswith(".timer"):
                raise HTTPError(400, "Bad timer")
            await host.run(f"systemctl {'enable --now' if on else 'disable --now'} {q(unit)}", sudo=True, timeout=30, check=True, what="Timer")
            return json_response({"ok": True})
        user, lines, j = await find_cron(tid)
        lines[j["line"]] = cron_line(j["schedule"], j["cmd"], on)
        await write_crontab(user, "\n".join(lines))
        return json_response({"ok": True})

    @app.route("POST", "/api/tasks/delete")
    async def delete(req):
        b = await req.json()
        user, lines, j = await find_cron(str(b.get("id", "")))
        drop = {j["line"]}
        if j["line"] > 0 and lines[j["line"] - 1].strip().startswith(NAME_TAG):
            drop.add(j["line"] - 1)
        await write_crontab(user, "\n".join(l for i, l in enumerate(lines) if i not in drop))
        return json_response({"ok": True})

    @app.route("POST", "/api/tasks/run")
    async def run_now(req):
        b = await req.json()
        tid = str(b.get("id", ""))
        if tid.startswith("timer:"):
            r = await host.run(f"systemctl show -p Triggers --value {q(tid[6:])}", timeout=10)
            svc = r.out.strip().split()[0] if r.out.strip() else ""
            if not UNIT_RX.match(svc):
                raise HTTPError(400, "Couldn't find what the timer runs")
            await host.run(f"systemctl start --no-block {q(svc)}", sudo=True, timeout=20, check=True, what="Run")
            return json_response({"ok": True, "started": svc})
        user, _, j = await find_cron(tid)
        cmd = j["cmd"]
        r = await host.run(f"cd ~ && timeout 120 sh -c {q(cmd)}" if user != "root" else f"cd /root && timeout 120 sh -c {q(cmd)}",
                           sudo=(user == "root"), timeout=130)
        return json_response({"ok": r.ok, "rc": r.rc, "output": (r.out + r.err)[-8000:]})

    @app.route("GET", "/api/tasks/output")
    async def output(req):
        tid = req.query.get("id", "")
        if tid.startswith("timer:"):
            r = await host.run(f"systemctl show -p Triggers --value {q(tid[6:])}", timeout=10)
            svc = r.out.strip().split()[0] if r.out.strip() else ""
            if not UNIT_RX.match(svc):
                raise HTTPError(400, "Unknown timer")
            r = await host.run(f"journalctl -u {q(svc)} -n 80 --no-pager -o short-iso", sudo=True, timeout=20)
            return json_response({"text": r.out})
        if tid.startswith("cron:"):
            user, _, j = await find_cron(tid)
            r = await host.run(f"journalctl -u cron --since -7d --no-pager -o short-iso | grep -F {q('(' + user + ') CMD (' + j['cmd'][:60])} | tail -40",
                               sudo=True, timeout=20)
            return json_response({"text": r.out or "No runs logged in the last 7 days. Cron only logs that a job started; its output goes wherever the command sends it."})
        raise HTTPError(400, "No output kept for this task")
