"""Which clock schedules run by: each server's own (the default), or Pi Pilot's.

Auto-Update, scheduled backups and the weekly report ask now() for "what time is it" and compare it with the time
the user picked, so 03:00 means 03:00 on that server, whatever zone Pi Pilot's own container runs in."""
import datetime as dt
import re
import time

from ctx import current
from host import host
from jobs import appstore

ZONE_SH = ("z=$(timedatectl show -p Timezone --value 2>/dev/null); "
           "[ -n \"$z\" ] || z=$(readlink /etc/localtime 2>/dev/null | sed 's|.*/zoneinfo/||'); "
           "[ -n \"$z\" ] || z=$(cat /etc/timezone 2>/dev/null); "
           "printf '%s|%s|%s\\n' \"$z\" \"$(date +%z)\" \"$(date +%Z)\"")
FRESH = 1800            # read the server's zone again every 30 minutes (and so after a daylight-saving change)


def by_server():
    return (appstore.get("app_settings") or {}).get("sched_clock", "server") != "pp"


def own():
    """Pi Pilot's own clock: its zone name, offset and short name."""
    import os
    return {"tz": os.environ.get("TZ") or "", "z": time.strftime("%z"), "abbr": time.strftime("%Z")}


async def zone(force=False):
    """This server's zone, read over SSH and kept for a while. None if it can't be read."""
    c = current().cache.get("clock")
    if force or not c or time.time() - c["t"] > FRESH:
        try:
            r = await host.run(ZONE_SH, timeout=10)
            tz, z, abbr = (r.out.strip().split("|") + ["", "", ""])[:3]
            if re.fullmatch(r"[+-]\d{4}", z):
                c = {"t": time.time(), "tz": tz.strip(), "z": z, "abbr": abbr.strip()}
                current().cache["clock"] = c
        except Exception:  # noqa: BLE001   (unreachable: keep the last one we had)
            pass
    return c


def _wall(c, t=None):
    """The wall-clock time in zone c (now, or at epoch t), as a naive datetime."""
    t = time.time() if t is None else t
    if c.get("tz"):
        try:
            from zoneinfo import ZoneInfo
            return dt.datetime.fromtimestamp(t, ZoneInfo(c["tz"])).replace(tzinfo=None)
        except Exception:  # noqa: BLE001   (no tz database here, or an unknown name: use the offset)
            pass
    z = c["z"]
    off = (1 if z[0] == "+" else -1) * (int(z[1:3]) * 60 + int(z[3:5]))
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(minutes=off)


def _short(c):
    a = c.get("abbr") or ""
    return a if re.fullmatch(r"[A-Za-z]{2,6}", a) else f"UTC{c['z'][:3]}:{c['z'][3:]}"


def when(t=None):
    """'03:00 IST on Saturday 19 December' by the schedule clock, for emails and messages."""
    c = None
    if by_server():
        try:
            c = current().cache.get("clock")
        except Exception:  # noqa: BLE001   (not working on a server: Pi Pilot's own clock)
            c = None
    if c:
        d, zn = _wall(c, t), _short(c)
    else:
        d = dt.datetime.fromtimestamp(time.time() if t is None else t)
        zn = _short(own())
    return d.strftime("%H:%M ") + zn + d.strftime(" on %A ") + str(d.day) + d.strftime(" %B")


async def now():
    """The time schedules go by for the current server. None when the server's clock isn't known yet:
    the caller skips this minute rather than run at the wrong time."""
    if not by_server():
        return dt.datetime.now()
    c = await zone()
    return _wall(c) if c else None
