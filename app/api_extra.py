"""Overclock (trial boot + stress test + rollback), health checks, notifications, jobs and the terminal."""
import asyncio
import base64
import datetime as dt
import itertools
import re
import logging
import time

from host import host, q, HostError
from jobs import jobs, store
from live import live
from web import HTTPError, SSE, json_response

log = logging.getLogger("pipilot")

CFG = "/boot/firmware/config.txt"
TRY = "/boot/firmware/tryboot.txt"
MARK = "# pi-pilot overclock"
STRESS_SECS = 600
ABORT_TEMP = 85.0


# ---------------- notifications ----------------
def notify(level, title, text, view=None, key=None):
    """level: ok | info | warn | bad. `key` stops the same open problem being repeated."""
    notes = store.get("notes") or []
    if key and any(n.get("key") == key and not n.get("closed") for n in notes):
        return
    notes.insert(0, {"id": f"{int(time.time() * 1000)}", "level": level, "title": title, "text": text, "view": view, "key": key,
                     "at": time.time(), "read": False})
    store.put("notes", notes[:150])


def close_key(key):
    notes = store.get("notes") or []
    changed = False
    for n in notes:
        if n.get("key") == key and not n.get("closed"):
            n["closed"] = True
            changed = True
    if changed:
        store.put("notes", notes)


JOB_NOTES = {"speedtest": "routing", "apt": "updates", "apt-check": "updates", "backup": "backup", "restore": "backup", "pull": "containers",
             "recreate": "containers", "du": "storage", "diskspeed": "storage", "overclock": "overclock"}


def job_done(job):
    if job.kind not in JOB_NOTES:
        return
    if job.state == "ok":
        res = job.result or {}
        text = {"speedtest": lambda: f"{res.get('down', {}).get('steady')} Mbit/s down, {res.get('up', {}).get('steady')} up. "
                                     f"Ping under load {res.get('down', {}).get('ping_load')} ms.",
                "apt-check": lambda: f"{res.get('count', 0)} updates ready.",
                "backup": lambda: f"{res.get('name')} · {round((res.get('size') or 0) / 1e6, 1)} MB."}.get(job.kind, lambda: "Finished.")()
        notify("ok", job.title + " Finished", text, JOB_NOTES[job.kind])
    elif job.state == "failed":
        notify("bad", job.title + " Failed", job.error or "See the output for details.", JOB_NOTES[job.kind])


# ---------------- overclock ----------------
def strip_oc(text):
    out = []
    for ln in text.split("\n"):
        s = ln.strip()
        if s == MARK or re.match(r"^(arm_freq|over_voltage|over_voltage_delta)\s*=", s):
            continue
        out.append(ln)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out) + "\n"


def with_oc(text, mhz, ov):
    return strip_oc(text) + f"\n[all]\n{MARK}\narm_freq={mhz}\nover_voltage={ov}\n"


async def oc_data():
    r = await host.run(f"""cat {CFG}; echo '#GET'; vcgencmd get_config arm_freq; vcgencmd get_config over_voltage; vcgencmd get_config arm_boost
vcgencmd measure_volts core; vcgencmd get_throttled; vcgencmd measure_temp; vcgencmd measure_clock arm
echo '#MODEL'; tr -d '\\0' < /proc/device-tree/model; echo; [ -f {TRY} ] && echo tryboot_file=1
echo '#BK'; ls -1t /boot/firmware/config.txt.pipilot-* 2>/dev/null | head -5""", timeout=20)
    cfg, _, rest = r.out.partition("#GET")
    get, _, rest = rest.partition("#MODEL")
    model, _, bk = rest.partition("#BK")

    def val(name, src):
        m = re.search(rf"^{name}=(\S+)", src, re.M)
        return m.group(1) if m else None
    clock = re.search(r"frequency\(\d+\)=(\d+)", get)
    st = store.get("oc") or {}
    return {"config": {"arm_freq": val("arm_freq", cfg), "over_voltage": val("over_voltage", cfg), "arm_boost": val("arm_boost", cfg),
                       "force_turbo": val("force_turbo", cfg), "ours": MARK in cfg},
            "running": {"arm_freq": int(val("arm_freq", get) or 0), "over_voltage": int(val("over_voltage", get) or 0),
                        "volts": float(re.search(r"volt=([\d.]+)", get).group(1)) if "volt=" in get else None,
                        "throttled": val("throttled", get), "temp": float(re.search(r"temp=([\d.]+)", get).group(1)) if "temp=" in get else None,
                        "clock": int(clock.group(1)) // 1_000_000 if clock else None},
            "model": model.strip().splitlines()[0] if model.strip() else "", "pi4": "Pi 4" in model, "backups": bk.split(),
            "state": st, "cfg": store.get("oc_cfg") or {}, "history": store.get("oc_history") or [], "baseline_peak": (store.get("oc_baseline") or {}).get("peak", 76.4)}


def oc_log(event, **kw):
    h = store.get("oc_history") or []
    h.insert(0, {"at": time.time(), "event": event, **kw})
    store.put("oc_history", h[:50])


async def oc_stress(job, mhz, ov):
    """10-minute all-core stress; abort on 85 °C, throttling or under-voltage."""
    job.set(stage="Stress Test", secs=0, of=STRESS_SECS, peak=0, temp=None)
    p = await host.process(f"timeout {STRESS_SECS} sh -c 'for i in 1 2 3 4; do (while :; do :; done) & done; wait'")
    job.cancel_hook = p.close
    peak, t0, reason = 0.0, time.monotonic(), None
    try:
        while time.monotonic() - t0 < STRESS_SECS:
            await asyncio.sleep(2)
            s = live.last or {}
            t = s.get("temp") or 0
            peak = max(peak, t)
            try:
                thr = int(s.get("thr") or "0", 16)
            except ValueError:
                thr = 0
            job.set(secs=round(time.monotonic() - t0), temp=t, peak=peak, mhz=s.get("mhz"), thr=s.get("thr"))
            if t >= ABORT_TEMP:
                reason = f"Reached {t:.1f} °C"
            elif thr & 0x1:
                reason = "Under-voltage while under load"
            elif thr & 0x6:
                reason = f"The Pi slowed itself down (throttle flags {s.get('thr')})"
            if reason:
                break
    finally:
        p.close()
        await host.run("pkill -f 'while :; do :; d[o]ne' 2>/dev/null; true", timeout=10)
    return peak, reason


def start_oc_test(mhz, ov, resumed=False):
    async def run(job):
        st = store.get("oc") or {}
        job.log(f"Running at {mhz} MHz, voltage step {ov}. Starting the 10-minute stress test.")
        st.update(stage="testing", test_started=time.time())
        store.put("oc", st)
        peak, reason = await oc_stress(job, mhz, ov)
        if reason:
            job.log(f"Stopped: {reason}. Peak {peak:.1f} °C. Restarting on the old settings.")
            st.update(stage="rolled_back", reason=reason, peak=peak, ended=time.time())
            store.put("oc", st)
            oc_log("rolled_back", mhz=mhz, ov=ov, reason=reason, peak=peak)
            notify("bad", "Overclock Rolled Back", f"{reason}. The Pi is restarting on its old settings.", "overclock")
            await host.run(f"rm -f {TRY}; systemctl reboot", sudo=True, timeout=20)
            raise RuntimeError(reason)
        await host.run(f"cp {TRY} {CFG} && rm -f {TRY} && sync", sudo=True, timeout=20, check=True, what="Keep settings")
        st.update(stage="kept", peak=peak, ended=time.time())
        store.put("oc", st)
        oc_log("kept", mhz=mhz, ov=ov, peak=peak)
        notify("ok", "Overclock Passed And Kept", f"{mhz} MHz held for 10 minutes. Peak {peak:.1f} °C, no throttling.", "overclock")
        job.log(f"Passed. Peak {peak:.1f} °C. The new speed is now saved in config.txt.")
        return {"mhz": mhz, "ov": ov, "peak": peak}
    return jobs.start("overclock", f"Overclock Test · {mhz} MHz", run, meta={"mhz": mhz, "ov": ov, "resumed": resumed})


async def oc_resume():
    """Called at start-up: carry on an overclock trial across the trial restart."""
    st = store.get("oc") or {}
    if st.get("stage") not in ("trying", "testing") or jobs.running("overclock"):
        return
    try:
        up = float((await host.run("cut -d' ' -f1 /proc/uptime", timeout=10)).out.strip() or 0)
    except (HostError, ValueError):
        return
    if time.time() - up < st.get("at", 0):
        return   # the trial restart hasn't happened yet
    for _ in range(30):
        if live.last:
            break
        await asyncio.sleep(2)
    try:
        r = await host.run("vcgencmd get_config arm_freq", timeout=15)
    except HostError:
        return
    m = re.search(r"=(\d+)", r.out)
    now = int(m.group(1)) if m else 0
    if now != st.get("mhz"):
        st.update(stage="rolled_back", reason="The trial start didn't come up at the new speed (crash, power or firmware), so the old settings were used",
                  ended=time.time())
        store.put("oc", st)
        oc_log("rolled_back", mhz=st.get("mhz"), ov=st.get("ov"), reason=st["reason"])
        notify("bad", "Overclock Rolled Back", st["reason"] + ".", "overclock")
        await host.run(f"rm -f {TRY}", sudo=True, timeout=10)
        return
    start_oc_test(st["mhz"], st["ov"], resumed=True)


async def oc_watch():
    """Picks the trial back up once the Pi has restarted (works whether or not this app restarted with it)."""
    while True:
        await asyncio.sleep(15)
        try:
            if (store.get("oc") or {}).get("stage") in ("trying", "testing"):
                await oc_resume()
        except Exception:  # noqa: BLE001
            pass


async def undervolt_watch():
    """Any under-voltage while an overclock is saved puts stock settings back for the next restart."""
    while True:
        await asyncio.sleep(10)
        try:
            s = live.last or {}
            thr = int(s.get("thr") or "0", 16)
            if not thr & 0x1:
                continue
            st = store.get("oc") or {}
            if st.get("stage") != "kept" or (store.get("oc_cfg") or {}).get("uv_rollback") is False:
                continue
            r = await host.run(f"cat {CFG}", timeout=10)
            if MARK not in r.out:
                continue
            await host.run(f"cp {CFG} {CFG}.pipilot-uv-{dt.datetime.now():%Y%m%d-%H%M%S} && cat > {CFG}", sudo=True,
                           input=strip_oc(r.out), timeout=15, check=True, what="Restore stock")
            st.update(stage="stock_pending", reason="Under-voltage while overclocked")
            store.put("oc", st)
            oc_log("uv_rollback", mhz=st.get("mhz"))
            notify("bad", "Under-Voltage: Overclock Removed", "Stock settings are back in config.txt and take effect at the next restart. "
                   "Check the power supply.", "overclock")
        except Exception:  # noqa: BLE001
            pass


# ---------------- health ----------------
async def health_data():
    from api_core import device_info
    s = live.last or {}
    info = await device_info()
    r = await host.run("""systemctl --failed --no-legend --plain 2>/dev/null | awk '{print $1}'
echo '#DF'; df -B1 --output=pcent,target / | tail -1
echo '#CT'; docker ps -a --format '{{.Names}}\t{{.State}}\t{{.Status}}' 2>/dev/null
echo '#SSH'; sudo -n sshd -T 2>/dev/null | grep -E '^(passwordauthentication|permitrootlogin) '
echo '#UPD'; apt list --upgradable 2>/dev/null | tail -n +2 | wc -l; apt list --upgradable 2>/dev/null | grep -c -- '-security'
echo '#RB'; [ -f /var/run/reboot-required ] && echo yes""", timeout=30)
    secs, cur = {}, "FAILED"
    for ln in r.out.split("\n"):
        if ln.startswith("#") and ln[1:] in ("DF", "CT", "SSH", "UPD", "RB"):
            cur = ln[1:]
            continue
        if ln.strip():
            secs.setdefault(cur, []).append(ln)
    checks = []

    def add(level, area, title, text, view):
        checks.append({"level": level, "area": area, "title": title, "text": text, "view": view})
    try:
        thr = int(s.get("thr") or "0", 16)
    except ValueError:
        thr = 0
    t = s.get("temp")
    pi = bool((info.get("has") or {}).get("vcgencmd"))
    if not pi:
        pass   # power and throttling only exist on a Raspberry Pi
    elif thr & 0x1:
        add("bad", "Power", "Under-Voltage Now", "The power supply isn't keeping up. Use the official 5.1 V 3 A supply.", "hardware")
    elif thr & 0x10000:
        add("warn", "Power", "Under-Voltage Since Start", "It happened at least once since the last restart.", "hardware")
    else:
        add("ok", "Power", "Power Supply Steady", f"Core {s.get('volt') or '—'} V, no under-voltage since start.", "hardware")
    if pi and (thr & 0x6 or thr & 0x8):
        add("warn", "Heat", "Slowing Down Now", f"Throttle flags {s.get('thr')}.", "performance")
    elif t and t >= 80:
        add("warn", "Heat", f"Running Hot · {t:.0f} °C", "The Pi slows down at 80–85 °C." if pi else "Check the cooling.", "performance")
    elif t:
        add("ok", "Heat", f"Temperature {t:.0f} °C", f"Peak today {live.peak.get('temp', 0):.1f} °C.", "performance")
    failed = secs.get("FAILED", [])
    add("bad" if failed else "ok", "Services", f"{len(failed)} Failed Service{'s' if len(failed) != 1 else ''}" if failed else "All Services Fine",
        ", ".join(f[:-8] if f.endswith(".service") else f for f in failed) or "Nothing has failed.", "services")
    df = (secs.get("DF") or ["0% /"])[0].split()[0].rstrip("%")
    pct = int(df) if df.isdigit() else 0
    add("bad" if pct >= 90 else "warn" if pct >= 80 else "ok", "Storage", f"Drive {pct}% Full", "Clean up or move to a bigger drive." if pct >= 80 else "Plenty of room.", "storage")
    mem = s.get("mem") or {}
    if mem.get("total"):
        used = 100 - mem.get("avail", 0) * 100 / mem["total"]
        add("warn" if used >= 90 else "ok", "Memory", f"Memory {used:.0f}% Used", "Close or limit a heavy container." if used >= 90 else "Comfortable.", "performance")
    if (info.get("has") or {}).get("docker"):
        bad = [ln.split("\t") for ln in secs.get("CT", []) if "\t" in ln and ("unhealthy" in ln or "Restarting" in ln or ln.split("\t")[1] == "dead")]
        stopped = [ln.split("\t")[0] for ln in secs.get("CT", []) if "\t" in ln and ln.split("\t")[1] == "exited"]
        n = len(secs.get("CT", []))
        if bad:
            add("bad", "Containers", f"{len(bad)} Container{'s' if len(bad) > 1 else ''} In Trouble", ", ".join(b[0] for b in bad), "containers")
        else:
            add("warn" if stopped else "ok", "Containers", f"{n - len(stopped)} Of {n} Running", ("Stopped: " + ", ".join(stopped)) if stopped else "All healthy.", "containers")
    upd = secs.get("UPD") or ["0", "0"]
    n_upd, n_sec = int(upd[0] or 0), int(upd[1] or 0) if len(upd) > 1 else 0
    add("warn" if n_sec else "info" if n_upd else "ok", "Updates", f"{n_upd} Updates Ready" if n_upd else "Up To Date",
        f"{n_sec} are security fixes." if n_sec else ("Install when convenient." if n_upd else "Nothing to install."), "updates")
    if secs.get("RB"):
        add("warn", "Updates", "Restart Needed", "An update needs a restart to finish.", "system")
    sshd = dict(ln.split(" ", 1) for ln in secs.get("SSH", []) if " " in ln)
    if sshd.get("passwordauthentication") == "yes":
        add("warn", "Security", "SSH Accepts Passwords", "Keys only is safer.", "users")
    last = (store.get("backups") or {})
    files = sorted(last.keys())
    if not files:
        add("warn", "Backup", "No Backup Yet", "If the drive fails, everything on it is lost.", "backup")
    else:
        m = re.match(r"pi-pilot-(\d{8})", files[-1])
        age = (dt.date.today() - dt.datetime.strptime(m.group(1), "%Y%m%d").date()).days if m else 0
        add("warn" if age > 14 else "ok", "Backup", f"Last Backup {age} Day{'s' if age != 1 else ''} Ago" if age else "Backed Up Today", files[-1], "backup")
    if s.get("wifi"):
        w = s["wifi"]
        sig = w.get("signal")
        add("warn" if sig is not None and sig < -72 else "ok", "Network", f"Wi-Fi {sig} dBm" if sig is not None else "Wi-Fi", w.get("ssid") or "", "routing")
    order = {"bad": 0, "warn": 1, "info": 2, "ok": 3}
    checks.sort(key=lambda c: order[c["level"]])
    return checks


async def health_loop():
    import ctx
    from jobs import appstore
    srv = ctx.current()
    await asyncio.sleep(20)
    while not srv.removed:
        if not srv.cfg.get("watch", True):
            await asyncio.sleep(15)
            continue
        try:
            checks = await health_data()
            srv.cache["health"] = {"bad": sum(c["level"] == "bad" for c in checks), "warn": sum(c["level"] == "warn" for c in checks),
                                   "top": next((c["title"] for c in checks if c["level"] in ("bad", "warn")), ""), "at": time.time()}
            for c in checks:
                key = f"h:{c['area']}:{c['title'].split(' ')[0]}"
                if c["level"] in ("bad", "warn"):
                    notify(c["level"], c["title"], c["text"], c["view"], key=f"h:{c['area']}")
                else:
                    close_key(f"h:{c['area']}")
                _ = key
            import alerts
            await alerts.on_health(checks)
        except Exception as e:  # noqa: BLE001
            log.info("%s: health check: %s", srv.name, e)
        await asyncio.sleep(max(1, float((appstore.get("app_settings") or {}).get("health_min", 3))) * 60)


# ---------------- terminal ----------------
_tids = itertools.count(1)
MAX_TERMS = 6


class _Terms:
    """The current server's terminal sessions."""
    def _d(self):
        import ctx
        return ctx.current().terms

    def get(self, k):
        return self._d().get(k)

    def values(self):
        return list(self._d().values())

    def pop(self, k, default=None):
        return self._d().pop(k, default)

    def __setitem__(self, k, v):
        self._d()[k] = v


TERMS = _Terms()


class Term:
    def __init__(self, kind, title, proc):
        self.id = f"t{next(_tids)}{int(time.time()) % 10000}"
        self.kind, self.title, self.proc = kind, title, proc
        self.buf = bytearray()
        self.total = 0          # bytes produced since the session started; buf holds the last part of them
        self.subs = set()
        self.alive = True
        self.task = asyncio.create_task(self._pump())

    async def _pump(self):
        try:
            while True:
                chunk = await self.proc.read(65536)
                if not chunk:
                    break
                self.buf += chunk
                self.total += len(chunk)
                if len(self.buf) > 131072:
                    del self.buf[:len(self.buf) - 131072]
                for qq in list(self.subs):
                    qq.put_nowait((chunk, self.total))
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.alive = False
            for qq in list(self.subs):
                qq.put_nowait(None)
            self.proc.close()

    def close(self):
        self.proc.close()
        self.task.cancel()
        TERMS.pop(self.id, None)


def register(app):
    # ---------- overclock ----------
    @app.route("GET", "/api/overclock")
    async def overclock(req):
        return json_response(await oc_data())

    @app.route("POST", "/api/overclock/apply")
    async def oc_apply(req):
        b = await req.json()
        mhz, ov = int(b.get("mhz", 0)), int(b.get("ov", 0))
        if not 1500 <= mhz <= 2300 or not 0 <= ov <= 8:
            raise HTTPError(400, "Speed must be 1500–2300 MHz and the voltage step 0–8")
        d = await oc_data()
        if not d["pi4"]:
            raise HTTPError(400, "Overclocking here is only set up for the Raspberry Pi 4")
        if jobs.running("overclock") or (d["state"].get("stage") in ("trying", "testing")):
            raise HTTPError(409, "An overclock test is already running")
        thr = int(d["running"]["throttled"] or "0", 16)
        if thr & 0x10001:
            raise HTTPError(409, "The Pi has had under-voltage since it started. Fix the power supply before overclocking.")
        if (d["running"]["temp"] or 0) > 70:
            raise HTTPError(409, "The Pi is already above 70 °C at rest. Improve cooling first.")
        if d["config"]["force_turbo"] == "1":
            raise HTTPError(409, "force_turbo is set in config.txt; remove it first")
        r = await host.run(f"cat {CFG}", timeout=10, check=True)
        stamp = f"{dt.datetime.now():%Y%m%d-%H%M%S}"
        await host.run(f"cp -p {CFG} {CFG}.pipilot-{stamp} && cat > {TRY} && sync", sudo=True, input=with_oc(r.out, mhz, ov),
                       timeout=20, check=True, what="Write trial settings")
        st = {"stage": "trying", "mhz": mhz, "ov": ov, "from": d["running"]["arm_freq"], "backup": f"{CFG}.pipilot-{stamp}", "at": time.time()}
        store.put("oc", st)
        oc_log("trying", mhz=mhz, ov=ov)
        notify("info", "Trying A New Speed", f"Restarting once at {mhz} MHz. If it doesn't come back in 3 minutes, unplug and replug the Pi: "
               "it starts on the old settings.", "overclock")

        async def later():
            await asyncio.sleep(2)
            try:
                await host.run("systemctl reboot '0 tryboot' || reboot '0 tryboot'", sudo=True, timeout=10)
            except HostError:
                pass
        asyncio.create_task(later())
        return json_response({"ok": True, "state": st})

    @app.route("POST", "/api/overclock/stock")
    async def oc_stock(req):
        r = await host.run(f"cat {CFG}", timeout=10, check=True)
        if MARK not in r.out and not re.search(r"^(arm_freq|over_voltage)\s*=", r.out, re.M):
            return json_response({"ok": True, "changed": False})
        stamp = f"{dt.datetime.now():%Y%m%d-%H%M%S}"
        await host.run(f"cp -p {CFG} {CFG}.pipilot-{stamp} && cat > {CFG} && rm -f {TRY} && sync", sudo=True, input=strip_oc(r.out),
                       timeout=20, check=True, what="Restore stock")
        st = store.get("oc") or {}
        st.update(stage="stock_pending", at=time.time())
        store.put("oc", st)
        oc_log("stock")
        return json_response({"ok": True, "changed": True, "restart": True})

    @app.route("POST", "/api/overclock/cancel")
    async def oc_cancel(req):
        st = store.get("oc") or {}
        for j in jobs.running("overclock"):
            if j.cancel_hook:
                j.cancel_hook()
            j.task.cancel()
        await host.run(f"rm -f {TRY}", sudo=True, timeout=10)
        st.update(stage="cancelled", ended=time.time())
        store.put("oc", st)
        oc_log("cancelled")
        return json_response({"ok": True, "restart": True})

    @app.route("POST", "/api/overclock/settings")
    async def oc_settings(req):
        b = await req.json()
        cfg = store.get("oc_cfg") or {}
        if "uv_rollback" in b:
            cfg["uv_rollback"] = bool(b["uv_rollback"])
        store.put("oc_cfg", cfg)
        return json_response({"ok": True, "settings": cfg})

    # ---------- health and notifications ----------
    @app.route("GET", "/api/health")
    async def health(req):
        return json_response({"checks": await health_data(), "peak": live.peak, "uptime": (live.last or {}).get("up")})

    @app.route("GET", "/api/notes")
    async def notes(req):
        n = store.get("notes") or []
        if req.role != "admin":
            # a read-only user's "read" marks are their own: they never change what admins see
            n = [dict(x, read=x.get("read") or req.user in (x.get("seen") or [])) for x in n]
        return json_response({"notes": n[:80], "unread": sum(1 for x in n if not x.get("read"))})

    @app.route("POST", "/api/notes/read")
    async def notes_read(req):
        b = await req.json()
        n = store.get("notes") or []
        for x in n:
            if b.get("all") or x["id"] == b.get("id"):
                if req.role == "admin":
                    x["read"] = True
                elif req.user not in (x.get("seen") or []):
                    x["seen"] = (x.get("seen") or []) + [req.user]
        store.put("notes", n)
        return json_response({"ok": True})

    @app.route("POST", "/api/notes/clear")
    async def notes_clear(req):
        store.put("notes", [x for x in (store.get("notes") or []) if not x.get("read")])
        return json_response({"ok": True})

    # ---------- jobs ----------
    @app.route("GET", "/api/jobs")
    async def list_jobs(req):
        # Compose deploy logs can quote the compose file, which Read Only users may not open
        hide = ("compose",) if getattr(req, "role", "admin") != "admin" else ()
        return json_response({"jobs": [j.info() for j in sorted(jobs.jobs.values(), key=lambda j: -j.started) if j.kind not in hide]})

    @app.route("GET", "/api/jobs/{jid}")
    async def follow_job(req):
        j = jobs.get(req.params["jid"])
        if not j:
            raise HTTPError(404, "That job has finished and is no longer kept")
        if j.kind == "compose" and getattr(req, "role", "admin") != "admin":
            raise HTTPError(403, "Read-only users can't open this")
        return SSE(j.follow())

    @app.route("POST", "/api/jobs/{jid}/cancel")
    async def cancel_job(req):
        j = jobs.get(req.params["jid"])
        if not j or j.state != "running":
            raise HTTPError(404, "Not running")
        if j.kind in ("apt",):
            raise HTTPError(409, "Package installs can't be stopped halfway; it would leave packages broken")
        if j.cancel_hook:
            j.cancel_hook()
        j.task.cancel()
        return json_response({"ok": True})

    # ---------- terminal ----------
    @app.route("GET", "/api/term")
    async def terms(req):
        return json_response({"sessions": [{"id": t.id, "kind": t.kind, "title": t.title, "alive": t.alive, "name": getattr(t, "name", None),
                                             "shell": getattr(t, "shell", None), "user": getattr(t, "user", None)} for t in TERMS.values()]})

    @app.route("POST", "/api/term")
    async def term_new(req):
        b = await req.json()
        kind = b.get("kind", "pi")
        cols, rows = max(20, min(int(b.get("cols", 100)), 400)), max(5, min(int(b.get("rows", 30)), 200))
        if len([t for t in TERMS.values() if t.alive]) >= MAX_TERMS:
            raise HTTPError(429, f"Up to {MAX_TERMS} terminal sessions at once; close one first")
        if kind == "pi":
            who = (await host.run("printf '%s@%s' \"$(id -un)\" \"$(hostname)\"", timeout=10)).out.strip()
            cmd, title = "command -v bash >/dev/null && exec bash -l || exec sh -l", who or "shell"
        elif kind == "root":
            cmd, title = ("exec bash -l 2>/dev/null || exec sh -l" if host.cfg.get("user") == "root" else "exec sudo -i"), "root"
        elif kind == "container":
            name = str(b.get("name", ""))
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}", name):
                raise HTTPError(400, "Bad container name")
            shell, user = str(b.get("shell") or ""), str(b.get("user") or "")
            if shell and not re.fullmatch(r"/[A-Za-z0-9_.+/-]{1,80}", shell):
                raise HTTPError(400, "The shell must be a full path such as /bin/sh, with no spaces or arguments")
            if user and not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}(:[A-Za-z0-9_.-]{1,32})?", user):
                raise HTTPError(400, "Run As takes a user name or id, such as root or 1000")
            run_as = f"-u {q(user)} " if user else ""
            if shell:
                # Run the shell directly: no wrapper, so it works in images that have only this one shell.
                cmd = f"exec docker exec -it {run_as}{q(name)} {q(shell)}"
                title = f"{name} · {shell.rsplit('/', 1)[-1]}" + (f" ({user})" if user else "")
            else:
                cmd = f"exec docker exec -it {run_as}{q(name)} sh -c 'command -v bash >/dev/null && exec bash || exec sh'"
                title = name
        else:
            raise HTTPError(400, "Unknown kind")
        try:
            proc = await host.process(cmd, term="xterm-256color", size=(cols, rows))
        except HostError as e:
            raise HTTPError(502, str(e)) from e
        t = Term(kind, title, proc)
        TERMS[t.id] = t
        t.name, t.shell, t.user = (b.get("name"), b.get("shell"), b.get("user")) if kind == "container" else (None, None, None)
        return json_response({"id": t.id, "title": title, "kind": kind})

    @app.route("GET", "/api/term/{tid}/out")
    async def term_out(req):
        t = TERMS.get(req.params["tid"])
        if not t:
            raise HTTPError(404, "Session ended")

        # ?from=N: the page already has the first N bytes (it reconnected), so send only what came after.
        # Without it, or if those bytes have already left the buffer, the page gets the whole buffer and a reset.
        try:
            frm = int(req.query.get("from") or -1)
        except ValueError:
            frm = -1

        def pack(b, end, reset=False):
            return {"d": base64.b64encode(b).decode(), "o": end, **({"reset": 1} if reset else {})}

        async def gen():
            qq = asyncio.Queue()
            t.subs.add(qq)
            try:
                start = t.total - len(t.buf)
                if 0 <= frm and start <= frm <= t.total:
                    if frm < t.total:
                        yield "data", pack(bytes(t.buf[frm - start:]), t.total)
                elif t.buf:
                    yield "data", pack(bytes(t.buf), t.total, reset=frm >= 0)
                if not t.alive:
                    yield "end", "{}"
                    return
                while True:
                    item = await qq.get()
                    if item is None:
                        yield "end", "{}"
                        return
                    chunk, end = item
                    while not qq.empty():
                        more = qq.get_nowait()
                        if more is None:
                            yield "data", pack(chunk, end)
                            yield "end", "{}"
                            return
                        chunk += more[0]; end = more[1]
                    yield "data", pack(chunk, end)
            finally:
                t.subs.discard(qq)
        return SSE(gen())

    @app.route("POST", "/api/term/{tid}/in")
    async def term_in(req):
        t = TERMS.get(req.params["tid"])
        if not t or not t.alive:
            raise HTTPError(404, "Session ended")
        b = await req.json()
        data = str(b.get("data", ""))
        if len(data) > 65536:
            raise HTTPError(413, "Too much at once")
        t.proc.write(data.encode("utf-8"))
        return json_response({"ok": True})

    @app.route("POST", "/api/term/{tid}/resize")
    async def term_resize(req):
        t = TERMS.get(req.params["tid"])
        if not t:
            raise HTTPError(404, "Session ended")
        b = await req.json()
        t.proc.resize(max(20, min(int(b.get("cols", 100)), 400)), max(5, min(int(b.get("rows", 30)), 200)))
        return json_response({"ok": True})

    @app.route("POST", "/api/term/{tid}/close")
    async def term_close(req):
        t = TERMS.get(req.params["tid"])
        if t:
            t.close()
        return json_response({"ok": True})
