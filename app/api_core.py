"""Device info, processes, logs, users and logins, hardware, power and settings."""
import asyncio
import json
import re
import time

from ctx import current
from host import host, q, HostError, mask_cmd
from jobs import store, appstore
from live import live
from web import HTTPError, SSE, Stream, json_response

PROTECTED_UNITS = {"ssh": "Pi Pilot connects through SSH",
                   "NetworkManager": "Keeps the network connected; stopping it can drop this server off the network",
                   "wpa_supplicant": "Handles the Wi-Fi login; stopping it drops a Wi-Fi server off the network",
                   "dbus": "Core system messaging; many services stop without it",
                   "systemd-journald": "The system log; other services depend on it",
                   "systemd-logind": "Tracks logins, including this app's"}
def _ic():
    """The device-facts cache of the current server."""
    import ctx
    return ctx.current().cache.setdefault("info", {"t": 0, "v": None})


def kv(text, sep="\t"):
    out = {}
    for ln in text.splitlines():
        k, s, v = ln.partition(sep)
        if s:
            out[k.strip()] = v.strip()
    return out


async def device_info(force=False):
    ic = _ic()
    if not force and ic["v"] and time.time() - ic["t"] < 60:
        return ic["v"]
    script = r"""
p(){ printf '%s\t%s\n' "$1" "$2"; }
p hostname "$(hostname)"
p user "$(id -un)"
p home "$(getent passwd "$(id -un)" | cut -d: -f6)"
p model "$(tr -d '\0' </proc/device-tree/model 2>/dev/null)"
p vendor "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)"
p product "$(cat /sys/class/dmi/id/product_name 2>/dev/null)"
p virt "$(systemd-detect-virt 2>/dev/null)"
p cpu "$(LC_ALL=C lscpu 2>/dev/null | awk -F: '/^Model name/{sub(/^ +/,"",$2); print $2; exit}')"
p cores "$(nproc)"
p serial "$(tr -d '\0' </sys/firmware/devicetree/base/serial-number 2>/dev/null)"
p revision "$(awk '/^Revision/{print $3}' /proc/cpuinfo)"
p os "$(. /etc/os-release; echo "$PRETTY_NAME")"
p os_id "$(. /etc/os-release; echo "$ID")"
p kernel "$(uname -r)"
p arch "$(uname -m)"
p memtotal "$(awk '/MemTotal/{print $2}' /proc/meminfo)"
p boot "$(awk '/btime/{print $2}' /proc/stat)"
p iface "$(ip route show default | awk '{print $5; exit}')"
p ip "$(ip -4 -o addr show "$(ip route show default | awk '{print $5; exit}')" | awk '{print $4; exit}')"
p gateway "$(ip route show default | awk '{print $3; exit}')"
p tz "$(z=$(timedatectl show -p Timezone --value 2>/dev/null); [ -n "$z" ] || z=$(readlink /etc/localtime 2>/dev/null | sed 's|.*/zoneinfo/||'); [ -n "$z" ] || z=$(cat /etc/timezone 2>/dev/null); echo "$z")"
p ntp "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)"
p docker "$(docker version --format '{{.Server.Version}}' 2>/dev/null)"
p docker_active "$(systemctl is-active docker 2>/dev/null)"
p nm "$(nmcli --version 2>/dev/null | awk '{print $NF}')"
p nm_active "$(systemctl is-active NetworkManager 2>/dev/null)"
for c in vcgencmd rpi-eeprom-update rpi-eeprom-config nft iptables ufw smartctl iw unattended-upgrade curl; do p "has_$c" "$(PATH=$PATH:/usr/sbin:/sbin command -v $c 2>/dev/null)"; done
p disk "$(lsblk -dno MODEL,SIZE "/dev/$(lsblk -no PKNAME "$(findmnt -no SOURCE /)" 2>/dev/null)" 2>/dev/null | sed 's/  */ /g')"
p sshpw "$(sudo -n sshd -T 2>/dev/null | awk '/^passwordauthentication/{print $2}')"
p persistent "$(test -d /var/log/journal && echo yes || echo no)"
p reboot_required "$(test -f /var/run/reboot-required && echo yes || echo no)"
"""
    r = await host.run(script, timeout=25)
    d = kv(r.out)
    mem_gb = int(d.get("memtotal", "0") or 0) / 1048576
    d["mem_gb"] = round(mem_gb, 1)
    d["has"] = {k[4:]: bool(v) for k, v in d.items() if k.startswith("has_")}
    d["has"]["docker"] = bool(d.get("docker"))
    d["pi"] = "raspberry pi" in (d.get("model") or "").lower()
    d["has"]["pi"] = d["pi"]
    if d.get("virt") == "none":
        d["virt"] = ""
    if not d.get("model"):
        vp = " ".join(x for x in (d.get("vendor"), d.get("product")) if x and x.lower() not in ("to be filled by o.e.m.", "system product name"))
        d["model"] = vp or d.get("cpu") or "Linux Server"
    ic.update(t=time.time(), v=d)
    # remember whether it has Docker, so App Settings knows after a restart before any tab is opened
    import ctx
    import servers
    sv = ctx.current()
    if sv is not None and sv.cfg.get("docker") is not d["has"]["docker"]:
        sv.cfg["docker"] = d["has"]["docker"]
        servers.registry.save()
    return d


def proc_index():
    s = live.last or {}
    return {p[0]: p for p in s.get("procs", [])}


def proc_group(p):
    cg = p[11]
    if cg.startswith("c:"):
        return "Container", live.containers.get(cg[2:], cg[2:14])
    if cg.startswith("s:"):
        return "Service", cg[2:]
    if cg.startswith("u:"):
        return "Session", cg[2:]
    if cg == "k":
        return "Kernel", None
    return "Other", None


def guard_pid(pid):
    idx = proc_index()
    p = idx.get(pid)
    if not p:
        raise HTTPError(404, "That process has ended")
    kind, grp = proc_group(p)
    if kind == "Kernel" or pid in (1, 2):
        raise HTTPError(400, "Kernel threads and systemd can't be ended or changed")
    if kind == "Service" and grp in PROTECTED_UNITS:
        raise HTTPError(403, f"{p[2]} belongs to {grp}, which is protected: {PROTECTED_UNITS[grp]}")
    sess = live.sessions.get(p[11]) if kind == "Session" else None
    if sess and sess.get("ours"):
        raise HTTPError(403, "That process is part of Pi Pilot's own connection")
    return p


# ---------------- hardware details for the Performance panels ----------------
PERF_SH = r"""
echo '#LSCPU'; lscpu -J 2>/dev/null
echo '#VULN'; grep -H . /sys/devices/system/cpu/vulnerabilities/* 2>/dev/null
echo '#DMI'; dmidecode -t 17 2>/dev/null | grep -E '^\s+(Size|Type|Speed|Configured Memory Speed|Form Factor|Manufacturer):' | head -40
echo '#ROOT'; findmnt -n -o SOURCE,FSTYPE,OPTIONS / 2>/dev/null; df -B1 --output=size,used,avail / 2>/dev/null | tail -1
D=$(basename "$(readlink -f /sys/dev/block/$(mountpoint -d /))" 2>/dev/null); P=$D
[ -e "/sys/class/block/$D/partition" ] && P=$(basename "$(readlink -f /sys/class/block/$D/..)")
echo "disk=$P"; echo "sched=$(cat /sys/block/$P/queue/scheduler 2>/dev/null)"; echo "rota=$(cat /sys/block/$P/queue/rotational 2>/dev/null)"
echo "discard=$(cat /sys/block/$P/queue/discard_max_bytes 2>/dev/null)"; echo "lbs=$(cat /sys/block/$P/queue/logical_block_size 2>/dev/null)"
echo '#NET'; I=$(ip -o route show default 2>/dev/null | awk '{print $5; exit}'); echo "iface=$I"
for k in address mtu speed duplex operstate; do echo "$k=$(cat /sys/class/net/$I/$k 2>/dev/null)"; done
echo "driver=$(basename "$(readlink -f /sys/class/net/$I/device/driver)" 2>/dev/null)"
echo "ip6=$(ip -o -6 addr show dev $I scope global 2>/dev/null | awk '{print $4}' | tr '\n' ' ')"
echo "dns=$( (resolvectl dns $I 2>/dev/null | sed 's/^[^:]*: *//'; grep -E '^nameserver' /etc/resolv.conf | awk '{print $2}') | tr ' ' '\n' | grep -v '^$' | sort -u | tr '\n' ' ')"
"""


def _kv(text):
    return dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln)


async def perf_info():
    import json as _json
    r = await host.run(PERF_SH, sudo=True, timeout=25)
    parts, cur = {}, None
    for ln in r.out.splitlines():
        if ln.startswith("#") and ln[1:].isupper():
            cur = ln[1:]; parts[cur] = []
        elif cur:
            parts[cur].append(ln)
    out = {"cpu": {}, "mem": {}, "disk": {}, "net": {}}
    # CPU: lscpu's own words, the useful ones
    try:
        rows = {}
        def walk(items):
            for it in items:
                rows[it.get("field", "").rstrip(":")] = it.get("data")
                walk(it.get("children") or [])
        walk(_json.loads("\n".join(parts.get("LSCPU", [])) or "{}").get("lscpu", []))
    except ValueError:
        rows = {}
    flags = set((rows.get("Flags") or "").split())
    sets = [n for f, n in (("avx512f", "AVX-512"), ("avx2", "AVX2"), ("aes", "AES"), ("sha_ni", "SHA"), ("sha2", "SHA-2"),
                           ("asimd", "NEON"), ("crc32", "CRC32"), ("atomics", "LSE Atomics")) if f in flags]
    vuln = [ln.split(":", 1) for ln in parts.get("VULN", []) if ":" in ln]
    bad = [p.rsplit("/", 1)[-1].replace("_", " ").title() for p, v in vuln if v.strip().lower().startswith("vulnerable")]
    out["cpu"] = {"vendor": rows.get("Vendor ID"), "model": rows.get("Model name"), "arch": rows.get("Architecture"),
                  "sockets": rows.get("Socket(s)"), "cores_per": rows.get("Core(s) per socket") or rows.get("Core(s) per cluster"),
                  "threads_per": rows.get("Thread(s) per core"), "l1d": rows.get("L1d cache"), "l1i": rows.get("L1i cache"),
                  "l2": rows.get("L2 cache"), "l3": rows.get("L3 cache"), "virt": rows.get("Virtualization"),
                  "hyper": rows.get("Hypervisor vendor"), "bogomips": rows.get("BogoMIPS"), "minmhz": rows.get("CPU min MHz"),
                  "sets": sets, "vuln_total": len(vuln), "vuln_bad": bad}
    # memory modules, where the firmware lists them (not on a Pi; usually not on a VM)
    mods, m = [], {}
    for ln in parts.get("DMI", []):
        k, _, v = ln.strip().partition(": ")
        if k == "Size" and m:
            mods.append(m); m = {}
        m[k] = v
    if m:
        mods.append(m)
    mods = [x for x in mods if x.get("Size") and "No Module" not in x["Size"]]
    if mods and any(x.get("Type") not in (None, "Unknown", "Other", "RAM") for x in mods):
        out["mem"]["modules"] = [{"size": x.get("Size"), "type": x.get("Type"), "speed": x.get("Configured Memory Speed") or x.get("Speed"),
                                  "form": x.get("Form Factor")} for x in mods]
    # disk: the root filesystem and its drive
    root = parts.get("ROOT", [])
    if root:
        f = root[0].split(None, 2) + ["", "", ""]
        out["disk"].update({"source": f[0], "fs": f[1], "opts": f[2].split(",")[:8]})
        if len(root) > 1 and len(root[1].split()) == 3:
            sz, used, av = map(int, root[1].split())
            out["disk"].update({"size": sz, "used": used, "avail": av})
        kv = _kv("\n".join(root[2:]))
        sch = kv.get("sched", "")
        out["disk"].update({"dev": kv.get("disk"), "sched": (re.search(r"\[(\w[\w-]*)\]", sch) or [None, sch or None])[1],
                            "ssd": kv.get("rota") == "0", "trim": kv.get("discard", "0").isdigit() and int(kv.get("discard", "0")) > 0,
                            "block": kv.get("lbs")})
    n = _kv("\n".join(parts.get("NET", [])))
    out["net"] = {"iface": n.get("iface"), "mac": n.get("address"), "mtu": n.get("mtu"),
                  "speed": int(n["speed"]) if n.get("speed", "").lstrip("-").isdigit() and int(n["speed"]) > 0 else None,
                  "duplex": n.get("duplex") if n.get("duplex") not in ("", "unknown") else None, "state": n.get("operstate"),
                  "driver": n.get("driver") or None, "ip6": n.get("ip6", "").split(), "dns": n.get("dns", "").split()}
    return out


def register(app):
    @app.route("GET", "/api/perfinfo")
    async def perfinfo(req):
        return json_response(await perf_info())

    @app.route("GET", "/api/clock")
    async def clock(req):
        """The server's own clock: what time it is there, and in which zone."""
        import sclock
        r = await host.run("date '+%s %z %Z'", timeout=10)
        epoch, z, abbr = (r.out.split() + ["", "", ""])[:3]
        c = current().cache.get("clock")
        moved = bool(c and z and c.get("z") != z)     # the zone was changed outside Pi Pilot
        if moved:
            await sclock.zone(force=True)
        d = await device_info(force=moved)
        return json_response({"epoch": int(epoch or 0), "z": z, "abbr": abbr, "tz": d.get("tz") or "", "ntp": d.get("ntp") == "yes",
                              "name": current().name, "by": "server" if sclock.by_server() else "pp", "pp": sclock.own()})

    @app.route("GET", "/api/app/clock")
    async def app_clock(req):
        """Pi Pilot's own clock (the container's), which its schedules use."""
        import os as _os
        import sclock
        return json_response({"epoch": int(time.time()), **sclock.own(), "container": _os.path.exists("/.dockerenv"),
                              "by": "server" if sclock.by_server() else "pp"})

    @app.route("GET", "/api/info")
    async def info(req):
        d = await device_info(force=req.query.get("fresh") == "1")
        d = dict(d)
        d["connected"] = host.connected
        d["live"] = live.running
        d["live_error"] = live.error
        try:
            d["rtt"] = await host.ping()
        except HostError as e:
            d["rtt"] = None
            d["error"] = str(e)
        return json_response(d)

    @app.route("GET", "/api/live")
    async def live_stream(req):
        try:
            rate = max(1.0, min(10.0, float(req.query.get("rate", "1"))))
        except ValueError:
            rate = 1.0
        return SSE(live.follow(rate))

    # ---------------- processes ----------------
    def _pid(req):
        p = req.params["pid"]
        if not p.isdigit() or not 0 < int(p) < 2 ** 22:
            raise HTTPError(400, "That isn't a process number")
        return int(p)

    @app.route("GET", "/api/procs/{pid}")
    async def proc_detail(req):
        pid = _pid(req)
        r = await host.run(f"ps -o ppid=,lstart=,args= -p {pid}; echo ---; "
                           f"sudo -n ls /proc/{pid}/fd 2>/dev/null | wc -l; echo ---; "
                           f"sudo -n ss -tulnpH 2>/dev/null | grep -F 'pid={pid},' | awk '{{print $1\" \"$5}}'", timeout=15)
        a, b, c = (r.out.split("---") + ["", "", ""])[:3]
        a = a.strip()
        if not a:
            raise HTTPError(404, "That process has ended")
        m = re.match(r"\s*(\d+)\s+(\w+\s+\w+\s+\d+\s+[\d:]+\s+\d+)\s+(.*)", a)
        ppid = int(m.group(1)) if m else 0
        parent = proc_index().get(ppid)
        return json_response({"pid": pid, "ppid": ppid, "parent": parent[2] if parent else "", "started": m.group(2) if m else "",
                              "cmd": mask_cmd(m.group(3) if m else a), "fds": int(b.strip() or 0),
                              "ports": [ln.strip() for ln in c.strip().splitlines() if ln.strip()]})

    @app.route("POST", "/api/procs/{pid}/signal")
    async def proc_signal(req):
        pid = _pid(req)
        b = await req.json()
        sig = {"TERM": "TERM", "KILL": "KILL"}.get(str(b.get("sig", "TERM")).upper())
        if not sig:
            raise HTTPError(400, "Unknown signal")
        p = guard_pid(pid)
        r = await host.run(f"kill -{sig} {pid}", sudo=True, timeout=10)
        if not r.ok:
            raise HTTPError(400, (r.err or r.out).strip() or "Could not signal the process")
        return json_response({"ok": True, "name": p[2]})

    @app.route("POST", "/api/procs/{pid}/nice")
    async def proc_nice(req):
        pid = _pid(req)
        b = await req.json()
        try:
            nice = int(b.get("nice", 0))
        except (TypeError, ValueError):
            raise HTTPError(400, "Priority must be a whole number") from None
        if nice < -10 or nice > 19:
            raise HTTPError(400, "Priority must be between -10 and 19")
        p = guard_pid(pid)
        r = await host.run(f"renice -n {nice} -p {pid}", sudo=True, timeout=10)
        if not r.ok:
            raise HTTPError(400, (r.err or r.out).strip())
        return json_response({"ok": True, "name": p[2], "nice": nice})

    # ---------------- logs ----------------
    SOURCES = {"journal": "", "kernel": "-k", "ssh": "-u ssh -u sshd", "docker": "-u docker -u containerd", "boot": "-b -1"}

    def journal_cmd(src, follow, lines, warn, unit=None, grep=None):
        if unit:
            base = f"journalctl -u {q(unit)}"
        else:
            if src not in SOURCES:
                raise HTTPError(400, "Unknown log")
            base = "journalctl " + SOURCES[src]
        base += f" -n {int(lines)} --no-pager -o short-iso"
        if warn:
            base += " -p warning"
        if grep:
            base += f" --grep {q(grep)} --case-sensitive=false"
        if follow and src != "boot":
            base += " -f"
        return base

    @app.route("GET", "/api/logs")
    async def logs_stream(req):
        src = req.query.get("src", "journal")
        warn = req.query.get("warn") == "1"
        grep = req.query.get("grep") or None
        cmd = journal_cmd(src, True, 300, warn, grep=grep)

        async def gen():
            proc = await host.process(cmd + " 2>&1", sudo=True)
            try:
                async for ln in proc.lines():
                    yield "line", ln
                yield "end", ""
            finally:
                proc.close()
        return SSE(gen())

    @app.route("GET", "/api/logs/export")
    async def logs_export(req):
        src = req.query.get("src", "journal")
        unit = req.query.get("unit")
        if unit and not re.fullmatch(r"[\w@.\-]+", unit):
            raise HTTPError(400, "Bad unit")
        cmd = journal_cmd(src, False, 20000, req.query.get("warn") == "1", unit=unit, grep=req.query.get("grep") or None)

        async def gen():
            proc = await host.process(cmd + " 2>&1", sudo=True)
            try:
                while True:
                    b = await proc.read()
                    if not b:
                        break
                    yield b
            finally:
                proc.close()
        name = (unit or src) + time.strftime("-%Y%m%d-%H%M.log")
        return Stream(gen(), "text/plain; charset=utf-8", name)

    @app.route("GET", "/api/units/{unit}/log")
    async def unit_log(req):
        unit = req.params["unit"]
        if not re.fullmatch(r"[\w@.\-]+", unit):
            raise HTTPError(400, "Bad unit name")
        r = await host.run(journal_cmd("", False, int(req.query.get("n", "200")), False, unit=unit), sudo=True, timeout=20)
        return json_response({"lines": r.out.splitlines()[-1000:]})

    # ---------------- users and logins ----------------
    @app.route("GET", "/api/users")
    async def users(req):
        r = await host.run(r"""
echo '#KEYS'; cat ~/.ssh/authorized_keys 2>/dev/null
echo '#FP'; ssh-keygen -lf ~/.ssh/authorized_keys 2>/dev/null
echo '#LOG'; sudo -n journalctl -u ssh -u sshd --since -24h --no-pager -o short-iso 2>/dev/null | grep -E 'Accepted|Failed|Invalid user|Connection closed by|penalty|Disconnected from authenticating|Connection reset' | tail -400
echo '#SSHD'; sudo -n sshd -T 2>/dev/null | grep -E '^(passwordauthentication|permitrootlogin|pubkeyauthentication|persourcepenalties) '
echo '#SELF'; cat /data/id_ed25519.pub 2>/dev/null
""", timeout=25)
        sec = {}
        cur = None
        for ln in r.out.splitlines():
            if ln.startswith("#") and ln[1:] in ("KEYS", "FP", "LOG", "SSHD", "SELF"):
                cur = ln[1:]
                sec[cur] = []
            elif cur:
                sec[cur].append(ln)
        keys = []
        fps = sec.get("FP", [])
        klines = [k for k in sec.get("KEYS", []) if k.strip() and not k.strip().startswith("#")]
        logs = sec.get("LOG", [])
        self_key = (appstore.get("self_pub") or "").split()
        for i, k in enumerate(klines):
            parts = k.split()
            typ = next((p for p in parts if p.startswith(("ssh-", "ecdsa-", "sk-"))), "?")
            body_i = parts.index(typ) + 1 if typ in parts else 1
            comment = " ".join(parts[body_i + 1:]) if len(parts) > body_i + 1 else ""
            fp = fps[i].split()[1] if i < len(fps) and len(fps[i].split()) > 1 else ""
            used = ""
            for ln in reversed(logs):
                if fp and fp in ln and "Accepted" in ln:
                    used = ln.split()[0]
                    break
            ours = len(self_key) > 1 and len(parts) > body_i and parts[body_i] == self_key[1]
            keys.append({"i": i, "type": typ.replace("ssh-", "").upper(), "comment": comment or "(no name)", "fp": fp, "last_used": used, "ours": ours})
        logins = []
        for ln in logs:
            m = re.match(r"(\S+)\s+\S+\s+(.*)", ln)
            if not m:
                continue
            ts, msg = m.groups()
            a = re.search(r"Accepted (\w+) for (\S+) from (\S+) port \d+(?: ssh2: (\S+))?", msg)
            if a:
                logins.append({"t": ts, "user": a.group(2), "from": a.group(3), "method": "SSH key" if a.group(1) == "publickey" else a.group(1), "ok": True})
                continue
            f = re.search(r"(Failed \w+|Invalid user) (?:for )?(?:invalid user )?(\S+)? ?from (\S+)", msg)
            if f:
                logins.append({"t": ts, "user": f.group(2) or "–", "from": f.group(3), "method": "SSH", "ok": False, "why": f.group(1)})
                continue
            c = re.search(r"(?:Connection closed by|Disconnected from authenticating user \S+|Connection reset by) (\S+) port", msg)
            if c and "preauth" in msg:
                logins.append({"t": ts, "user": "–", "from": c.group(1), "method": "SSH", "ok": False, "why": "Closed before login"})
            p = re.search(r"penalty.*?(\d+\.\d+\.\d+\.\d+)", msg)
            if p:
                logins.append({"t": ts, "user": "–", "from": p.group(1), "method": "SSH", "ok": False, "why": "Refused (per-source penalty)"})
        # fold repeated failures from one address into one row
        folded = []
        for l in logins:
            if folded and not l["ok"] and not folded[-1]["ok"] and folded[-1]["from"] == l["from"] and folded[-1].get("why") == l.get("why"):
                folded[-1]["n"] = folded[-1].get("n", 1) + 1
                folded[-1]["t0"] = folded[-1].get("t0", folded[-1]["t"])
                folded[-1]["t"] = l["t"]
                continue
            folded.append(dict(l))
        sessions = [dict(v, cg=k) for k, v in live.sessions.items()]
        return json_response({"keys": keys, "logins": list(reversed(folded))[:60], "sessions": sessions,
                              "sshd": kv("\n".join(sec.get("SSHD", [])), " ")})

    @app.route("POST", "/api/users/sessions/{sid}/terminate")
    async def terminate_session(req):
        sid = req.params["sid"]
        if not sid.isdigit():
            raise HTTPError(400, "Bad session")
        s = live.sessions.get("u:session-" + sid)
        if not s:
            raise HTTPError(404, "That session has ended")
        if s.get("ours"):
            raise HTTPError(403, "That is Pi Pilot's own connection")
        await host.run(f"loginctl terminate-session {sid}", sudo=True, timeout=10, check=True, what="Sign out")
        return json_response({"ok": True})

    KEY_RX = re.compile(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/=]{40,} ?[\w@.\- ]{0,80}\Z")

    @app.route("POST", "/api/users/keys")
    async def add_key(req):
        b = await req.json()
        key = " ".join(str(b.get("key", "")).split())
        if not KEY_RX.match(key):
            raise HTTPError(400, "That doesn't look like an SSH public key (one line starting with ssh-ed25519, ssh-rsa or ecdsa-…)")
        r = await host.run("K=" + q(key) + "; f=~/.ssh/authorized_keys; mkdir -p ~/.ssh && chmod 700 ~/.ssh && touch $f && chmod 600 $f && "
                           "if grep -qF \"$(printf %s \"$K\" | awk '{print $2}')\" $f; then echo DUP; else printf '%s\\n' \"$K\" >> $f && echo OK; fi",
                           timeout=10, check=True, what="Add key")
        if "DUP" in r.out:
            raise HTTPError(409, "That key is already there")
        chk = await host.run("ssh-keygen -lf ~/.ssh/authorized_keys >/dev/null", timeout=10)
        return json_response({"ok": True, "valid": chk.ok})

    @app.route("POST", "/api/users/keys/remove")
    async def remove_key(req):
        b = await req.json()
        fp = str(b.get("fp", ""))
        if not re.fullmatch(r"SHA256:[A-Za-z0-9+/=]{20,}", fp):
            raise HTTPError(400, "Bad fingerprint")
        r = await host.run("cat ~/.ssh/authorized_keys; echo '#FP'; ssh-keygen -lf ~/.ssh/authorized_keys", timeout=10, check=True)
        keys_txt, _, fps = r.out.partition("#FP")
        lines = keys_txt.split("\n")
        klines = [i for i, k in enumerate(lines) if k.strip() and not k.strip().startswith("#")]
        fpl = [x.split()[1] for x in fps.strip().splitlines() if len(x.split()) > 1]
        if fp not in fpl:
            raise HTTPError(404, "That key is not there any more")
        idx = klines[fpl.index(fp)]
        self_key = (appstore.get("self_pub") or "").split()
        if len(self_key) > 1 and self_key[1] in lines[idx]:
            raise HTTPError(403, "That is the key Pi Pilot signs in with")
        if len(klines) <= 1:
            raise HTTPError(403, "It's the only key; removing it would lock everyone out")
        keep = "\n".join(l for i, l in enumerate(lines) if i != idx).rstrip("\n") + "\n"
        await host.run("f=~/.ssh/authorized_keys; cp $f $f.pipilot-bak && cat > $f.new && chmod 600 $f.new && mv $f.new $f",
                       input=keep, timeout=10, check=True, what="Remove key")
        return json_response({"ok": True})

    # ---------------- hardware ----------------
    @app.route("GET", "/api/hardware")
    async def hardware(req):
        r = await host.run(r"""
echo '#EEPROM'; sudo -n rpi-eeprom-config 2>/dev/null
echo '#BLV'; vcgencmd bootloader_version 2>/dev/null
echo '#USB'; lsusb 2>/dev/null
echo '#TREE'; lsusb -t 2>/dev/null
echo '#FAN'; ls /sys/class/thermal/ 2>/dev/null | grep cooling; cat /sys/class/thermal/cooling_device*/type 2>/dev/null
echo '#WIFI'; basename "$(readlink -f /sys/class/net/wlan0/device/driver 2>/dev/null)"; sudo -n dmesg 2>/dev/null | grep -m1 -oE 'Firmware: BCM[0-9A-Za-z/]+ wl0: [^)]*' ; cat /sys/class/net/wlan0/device/device 2>/dev/null
echo '#BT'; ls /sys/class/bluetooth 2>/dev/null; basename "$(readlink -f /sys/class/bluetooth/hci0/device/driver 2>/dev/null)" 2>/dev/null
echo '#MEM'; vcgencmd get_mem arm 2>/dev/null; vcgencmd get_mem gpu 2>/dev/null
echo '#THR'; vcgencmd get_throttled 2>/dev/null
echo '#DMI'; for f in sys_vendor product_name product_version bios_vendor bios_version bios_date board_vendor board_name chassis_asset_tag; do printf '%s=%s\n' $f "$(cat /sys/class/dmi/id/$f 2>/dev/null)"; done
echo '#VIRT'; systemd-detect-virt 2>/dev/null
echo '#BOOT'; [ -d /sys/firmware/efi ] && echo mode=uefi || echo mode=bios
  sb=$(od -An -t u1 /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c 2>/dev/null | awk '{print $NF}'); echo "secureboot=$sb"
  [ -e /sys/class/tpm/tpm0 ] && echo "tpm=$(cat /sys/class/tpm/tpm0/tpm_version_major 2>/dev/null || echo 1)"
echo '#DISKS'; lsblk -dbnP -o NAME,SIZE,ROTA,TRAN,TYPE,MODEL -e 1,7,11 2>/dev/null
echo '#NICS'; for n in /sys/class/net/*; do b=${n##*/}; [ -e "$n/device" ] || continue; printf '%s|%s|%s|%s|%s\n' "$b" "$(basename "$(readlink -f $n/device/driver)" 2>/dev/null)" "$(cat $n/speed 2>/dev/null)" "$(cat $n/address 2>/dev/null)" "$(cat $n/operstate 2>/dev/null)"; done
echo '#PCI'; command -v lspci >/dev/null && lspci -mm 2>/dev/null | head -40
echo '#CLOUD'; v=$(cat /sys/class/dmi/id/sys_vendor /sys/class/dmi/id/chassis_asset_tag 2>/dev/null | tr 'A-Z' 'a-z')
case "$v" in
  *microsoft*|*7783-7084-3265-9085-8269-3286-77*) python3 -c "
import json, urllib.request
r = urllib.request.Request('http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01', headers={'Metadata': 'true'})
d = json.load(urllib.request.urlopen(r, timeout=2))
od = (d.get('storageProfile') or {}).get('osDisk') or {}
print(json.dumps({'provider': 'Microsoft Azure', 'size': d.get('vmSize'), 'region': d.get('location'), 'zone': d.get('zone'),
  'image': ' '.join(x for x in (d.get('publisher'), d.get('offer'), d.get('sku')) if x), 'priority': d.get('priority'),
  'disk': ((od.get('managedDisk') or {}).get('storageAccountType') or ''), 'disk_gb': od.get('diskSizeGB')}))" 2>/dev/null;;
  *hetzner*) python3 -c "
import json, urllib.request
t = urllib.request.urlopen('http://169.254.169.254/hetzner/v1/metadata', timeout=2).read().decode()
d = dict(l.split(': ', 1) for l in t.splitlines() if ': ' in l and not l.startswith(' '))
print(json.dumps({'provider': 'Hetzner Cloud', 'region': d.get('region'), 'zone': d.get('availability-zone'), 'id': d.get('instance-id')}))" 2>/dev/null;;
  *amazon*) echo '{"provider": "Amazon Web Services"}';;
  *google*) echo '{"provider": "Google Cloud"}';;
  *digitalocean*) echo '{"provider": "DigitalOcean"}';;
esac
""", timeout=25)
        sec, cur = {}, None
        for ln in r.out.splitlines():
            if ln.startswith("#") and ln[1:] in ("EEPROM", "BLV", "USB", "TREE", "FAN", "WIFI", "BT", "MEM", "THR", "DMI", "VIRT", "BOOT", "DISKS", "NICS", "PCI", "CLOUD"):
                cur = ln[1:]
                sec[cur] = []
            elif cur:
                sec[cur].append(ln)
        ee = {}
        for ln in sec.get("EEPROM", []):
            if "=" in ln and not ln.startswith("["):
                k, _, v = ln.partition("=")
                ee[k.strip()] = v.strip()
        blv = sec.get("BLV", [])
        devices, seen_usb = [], set()
        tree = "\n".join(sec.get("TREE", []))
        for ln in sec.get("USB", []):
            m = re.match(r"Bus (\d+) Device (\d+): ID (\w+:\w+) (.*)", ln)
            if not m:
                continue
            bus, dev, vid, name = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
            if "root hub" in name or (bus, dev) in seen_usb:
                continue
            seen_usb.add((bus, dev))
            drv, spd = "", ""
            for t in tree.splitlines():
                mm = re.search(rf"Port \d+: Dev {dev}, .*?Class=([\w ]+), Driver=([\w\-/]+), ([\d.]+[MG])", t)
                if mm and (f"Bus {bus:03d}" in tree or True):
                    kind_, drv, spd = mm.group(1).strip(), mm.group(2), mm.group(3)
                    break
            devices.append({"name": name.strip(), "id": vid, "bus": bus, "driver": drv, "speed": spd,
                            "kind": "Storage" if drv in ("usb-storage", "uas") else ("Hub" if drv == "hub" else "USB Device")})
        wifi = sec.get("WIFI", [])
        if wifi and wifi[0]:
            devices.append({"name": (wifi[1].split(":")[1].strip() if len(wifi) > 1 and ":" in wifi[1] else "Wi-Fi chip"), "kind": "Wi-Fi", "driver": wifi[0], "speed": "", "bus": "SDIO"})
        bt = sec.get("BT", [])
        if bt and bt[0]:
            devices.append({"name": "Bluetooth controller (" + bt[0] + ")", "kind": "Bluetooth", "driver": bt[1] if len(bt) > 1 else "", "speed": "", "bus": "UART"})
        # PCI devices (on a VM these are its virtual hardware), skipping bridges nobody needs to see
        for ln in sec.get("PCI", []):
            f = re.findall(r'"([^"]*)"', ln)
            if len(f) >= 3 and not re.search(r"bridge|host bridge", f[0], re.I):
                cls = re.sub(r"\s*\[[0-9a-f]{4}\]$", "", f[0]).replace("Unclassified device", "Other Device")
                devices.append({"name": f"{f[1]} {f[2]}".strip(), "id": ln.split()[0], "kind": f"PCI · {cls}", "driver": "", "speed": "", "bus": "PCI"})
        merged = []
        for d in devices:
            twin = next((m for m in merged if m["name"] == d["name"] and m["kind"] == d["kind"] and m["bus"] == d["bus"] and d["bus"] != "PCI"), None)
            if twin:
                twin["count"] = twin.get("count", 1) + 1
            else:
                merged.append(d)
        devices = merged
        dmi = dict(x.split("=", 1) for x in sec.get("DMI", []) if "=" in x)
        boot = dict(x.split("=", 1) for x in sec.get("BOOT", []) if "=" in x)
        disks = []
        for ln in sec.get("DISKS", []):
            p = dict(re.findall(r'(\w+)="([^"]*)"', ln))
            if p.get("TYPE") == "disk" and p.get("SIZE", "").isdigit() and int(p["SIZE"]) > 0:
                disks.append({"name": p.get("NAME", ""), "size": int(p["SIZE"]), "rota": p.get("ROTA") == "1",
                              "tran": p.get("TRAN", ""), "model": p.get("MODEL", "").strip()})
        nics = []
        for ln in sec.get("NICS", []):
            p = (ln.split("|") + [""] * 5)[:5]
            sp = int(p[2]) if p[2].lstrip("-").isdigit() and int(p[2]) > 0 else None
            nics.append({"name": p[0], "driver": p[1], "speed": sp, "mac": p[3], "state": p[4]})
        cloud = {}
        for ln in sec.get("CLOUD", []):
            try:
                cloud = {k: v for k, v in json.loads(ln).items() if v}
            except ValueError:
                pass
        fans = [x for x in sec.get("FAN", []) if x and not x.startswith("cooling_device")]
        thr = (sec.get("THR") or ["throttled=0x0"])[0].split("=")[-1]
        info = await device_info()
        return json_response({"eeprom": ee, "bootloader": blv, "devices": devices, "fans": fans, "throttled": thr,
                              "mem_split": sec.get("MEM", []), "model": info.get("model"), "serial": info.get("serial"),
                              "revision": info.get("revision"), "mem_gb": info.get("mem_gb"),
                              "cooling": store.get("settings", {}).get("cooling", ""),
                              "dmi": {k: v for k, v in dmi.items() if v and v.lower() not in ("to be filled by o.e.m.", "default string", "not specified", "none")},
                              "virt": (sec.get("VIRT") or [""])[0], "boot": boot, "disks": disks, "nics": nics, "cloud": cloud})

    BOOT_ORDERS = {"0xf41": "SD Card, Then USB", "0xf14": "USB, Then SD Card", "0xf21": "Network, Then SD Card", "0xf1": "SD Card Only", "0xf4": "USB Only"}

    @app.route("POST", "/api/hardware/eeprom")
    async def eeprom(req):
        b = await req.json()
        order = str(b.get("boot_order", ""))
        if order not in BOOT_ORDERS:
            raise HTTPError(400, "Unknown boot order")
        pooh = 1 if b.get("power_off_on_halt") else 0
        apply_ = bool(b.get("apply"))
        script = f"""set -e
T=$(mktemp); sudo -n rpi-eeprom-config > $T
grep -q '^BOOT_ORDER=' $T && sed -i 's/^BOOT_ORDER=.*/BOOT_ORDER={order}/' $T || echo 'BOOT_ORDER={order}' >> $T
grep -q '^POWER_OFF_ON_HALT=' $T && sed -i 's/^POWER_OFF_ON_HALT=.*/POWER_OFF_ON_HALT={pooh}/' $T || echo 'POWER_OFF_ON_HALT={pooh}' >> $T
cat $T
{"sudo -n rpi-eeprom-config --apply $T" if apply_ else "echo DRYRUN"}
rm -f $T"""
        r = await host.run(script, timeout=60)
        if not r.ok:
            raise HTTPError(400, (r.err or r.out).strip().splitlines()[-1] if (r.err or r.out).strip() else "Failed")
        return json_response({"ok": True, "applied": apply_, "config": r.out})

    @app.route("POST", "/api/hardware/cooling")
    async def cooling(req):
        b = await req.json()
        c = str(b.get("cooling", ""))[:40]
        s = store.get("settings", {}) or {}
        s["cooling"] = c
        store.put("settings", s)
        return json_response({"ok": True})

    # ---------------- system and power ----------------
    @app.route("GET", "/api/system")
    async def system(req):
        r = await host.run(r"""
echo '#CFG'; cat /boot/firmware/config.txt 2>/dev/null
echo '#PS'; /usr/sbin/iw dev wlan0 get power_save 2>/dev/null; cat /etc/NetworkManager/conf.d/*powersave* 2>/dev/null
echo '#SCHED'; cat /run/systemd/shutdown/scheduled 2>/dev/null
echo '#TZS'; timedatectl list-timezones 2>/dev/null | wc -l
""", timeout=20)
        sec, cur = {}, None
        for ln in r.out.splitlines():
            if ln.startswith("#") and ln[1:] in ("CFG", "PS", "SCHED", "TZS"):
                cur = ln[1:]
                sec[cur] = []
            elif cur:
                sec[cur].append(ln)
        sched = kv("\n".join(sec.get("SCHED", [])), "=")
        when = None
        if sched.get("USEC"):
            when = int(sched["USEC"]) / 1e6
        info = await device_info()
        ps = " ".join(sec.get("PS", []))
        return json_response({"config": "\n".join(sec.get("CFG", [])), "powersave": "Power save: on" in ps,
                              "scheduled": {"when": when, "mode": sched.get("MODE")} if when else None,
                              "persistent_logs": info.get("persistent") == "yes", "hostname": info.get("hostname"),
                              "tz": info.get("tz"), "ntp": info.get("ntp") == "yes", "info": info})

    @app.route("GET", "/api/system/timezones")
    async def timezones(req):
        r = await host.run("timedatectl list-timezones", timeout=15)
        return json_response({"zones": r.out.split()})

    @app.route("POST", "/api/system/power")
    async def power(req):
        b = await req.json()
        act = b.get("action")
        if act == "reboot":
            asyncio.get_running_loop().call_later(1.0, lambda: asyncio.ensure_future(host.run("systemctl reboot", sudo=True, timeout=10)))
            return json_response({"ok": True, "msg": "Restarting"})
        if act == "shutdown":
            asyncio.get_running_loop().call_later(1.0, lambda: asyncio.ensure_future(host.run("systemctl poweroff", sudo=True, timeout=10)))
            return json_response({"ok": True, "msg": "Shutting down"})
        if act == "schedule":
            at = str(b.get("at", ""))
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d|\+\d{1,4}", at):
                raise HTTPError(400, "Use a time like 04:00 or +30 (minutes)")
            r = await host.run(f"shutdown -r {at}", sudo=True, timeout=10)
            if not r.ok:
                raise HTTPError(400, (r.err or r.out).strip())
            return json_response({"ok": True, "msg": (r.err or r.out).strip()})
        if act == "cancel":
            await host.run("shutdown -c", sudo=True, timeout=10, check=True, what="Cancel")
            return json_response({"ok": True})
        raise HTTPError(400, "Unknown action")

    @app.route("POST", "/api/system/settings")
    async def settings(req):
        b = await req.json()
        key, val = b.get("key"), b.get("value")
        if key == "powersave":
            on = bool(val)
            mode = 3 if on else 2
            await host.run(f"""set -e
printf '[connection]\\nwifi.powersave = {mode}\\n' > /etc/NetworkManager/conf.d/pipilot-powersave.conf
/usr/sbin/iw dev wlan0 set power_save {'on' if on else 'off'}""", sudo=True, timeout=15, check=True, what="Wi-Fi power save")
        elif key == "persistent_logs":
            if val:
                await host.run("""set -e
mkdir -p /etc/systemd/journald.conf.d /var/log/journal
printf '[Journal]\\nStorage=persistent\\nSystemMaxUse=200M\\n' > /etc/systemd/journald.conf.d/pipilot-persistent.conf
systemd-tmpfiles --create --prefix /var/log/journal
systemctl restart systemd-journald""", sudo=True, timeout=30, check=True, what="Keep logs")
            else:
                await host.run("""set -e
rm -f /etc/systemd/journald.conf.d/pipilot-persistent.conf
journalctl --relinquish-var || true
rm -rf /var/log/journal
systemctl restart systemd-journald""", sudo=True, timeout=30, check=True, what="Keep logs")
        elif key == "hostname":
            name = str(val)
            if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?", name):
                raise HTTPError(400, "Use letters, numbers and dashes, up to 63 characters")
            await host.run(f"""set -e
old=$(hostname)
hostnamectl set-hostname {q(name)}
sed -i "s/^127\\.0\\.1\\.1.*/127.0.1.1\\t{name}/" /etc/hosts""", sudo=True, timeout=20, check=True, what="Hostname")
        elif key == "tz":
            tz = str(val)
            r = await host.run("timedatectl list-timezones", timeout=15)
            if tz not in r.out.split():
                raise HTTPError(400, "Unknown time zone")
            await host.run(f"timedatectl set-timezone {q(tz)}", sudo=True, timeout=15, check=True, what="Time zone")
            current().cache.pop("clock", None)      # schedules and emails pick up the new zone at once
        else:
            raise HTTPError(400, "Unknown setting")
        _ic()["t"] = 0
        return json_response({"ok": True})
