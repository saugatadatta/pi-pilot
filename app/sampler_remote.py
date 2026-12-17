# Pi Pilot live reader. Sent over SSH to the Pi's own python3 on stdin and run
# as root (sudo), so it can read every process's I/O. Prints one JSON line per
# interval. It only reads /proc, /sys and two vcgencmd values; it changes nothing.
import json, os, subprocess, sys, time

INTERVAL = float(sys.argv[1]) if len(sys.argv) > 1 else 1.0
HZ = os.sysconf("SC_CLK_TCK")
PAGE = os.sysconf("SC_PAGE_SIZE")
NCPU = os.cpu_count() or 1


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


def rd(p, default=""):
    try:
        with open(p) as f:
            return f.read()
    except Exception:
        return default


def users():
    m = {}
    for ln in rd("/etc/passwd").splitlines():
        parts = ln.split(":")
        if len(parts) > 2:
            m[int(parts[2])] = parts[0]
    return m


UID = users()
BTIME = 0
for ln in rd("/proc/stat").splitlines():
    if ln.startswith("btime"):
        BTIME = int(ln.split()[1])


def root_disk():
    # Found from the root folder's device number, not the mount table: cloud images
    # list the root as "/dev/root", which is no real device.
    name = ""
    try:
        st = os.stat("/").st_dev
        name = os.path.basename(os.path.realpath(f"/sys/dev/block/{os.major(st)}:{os.minor(st)}"))
    except Exception:
        pass
    if not name or not os.path.exists(f"/sys/class/block/{name}"):
        for ln in rd("/proc/self/mounts").splitlines():
            p = ln.split()
            if len(p) > 1 and p[1] == "/" and p[0].startswith("/dev/"):
                name = os.path.basename(os.path.realpath(p[0]))
    if os.path.exists(f"/sys/class/block/{name}/partition"):
        name = os.path.basename(os.path.dirname(os.path.realpath(f"/sys/class/block/{name}")))
    return name or "sda"


def temp_path():
    # The CPU's own sensor when there is one; None on most virtual machines.
    zones = sorted(d for d in os.listdir("/sys/class/thermal") if d.startswith("thermal_zone")) if os.path.isdir("/sys/class/thermal") else []
    for z in zones:
        if rd(f"/sys/class/thermal/{z}/type").strip() in ("cpu-thermal", "cpu_thermal", "x86_pkg_temp", "soc_thermal", "cpu"):
            return f"/sys/class/thermal/{z}/temp"
    if os.path.isdir("/sys/class/hwmon"):
        for h in sorted(os.listdir("/sys/class/hwmon")):
            if rd(f"/sys/class/hwmon/{h}/name").strip() in ("coretemp", "k10temp", "zenpower", "cpu_thermal") and os.path.exists(f"/sys/class/hwmon/{h}/temp1_input"):
                return f"/sys/class/hwmon/{h}/temp1_input"
    return f"/sys/class/thermal/{zones[0]}/temp" if zones else None


def cpu_mhz():
    v = rd("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq").strip()
    if v:
        return int(v) // 1000
    for ln in rd("/proc/cpuinfo").splitlines():
        if ln.lower().startswith("cpu mhz"):
            try:
                return int(float(ln.split(":")[1]))
            except Exception:
                return 0
    return 0


def route_iface():
    for ln in rd("/proc/net/route").splitlines()[1:]:
        p = ln.split()
        if len(p) > 2 and p[1] == "00000000":
            return p[0]
    return "wlan0"


DISK = root_disk()
IFACE = route_iface()
TEMP = temp_path()
WIRELESS = os.path.isdir(f"/sys/class/net/{IFACE}/wireless") or os.path.isdir(f"/sys/class/net/{IFACE}/phy80211")


def _uv_path():
    """Raspberry Pi: the firmware's under-voltage alarm (1 while the supply is too low)."""
    try:
        for h in os.listdir("/sys/class/hwmon"):
            if rd(f"/sys/class/hwmon/{h}/name").strip() == "rpi_volt" and os.path.exists(f"/sys/class/hwmon/{h}/in0_lcrit_alarm"):
                return f"/sys/class/hwmon/{h}/in0_lcrit_alarm"
    except OSError:
        pass
    return None


UV = _uv_path()
VC = any(os.access(os.path.join(d, "vcgencmd"), os.X_OK) for d in os.environ.get("PATH", "/usr/bin:/bin").split(":") + ["/usr/bin"])
PMIC = [VC]   # Raspberry Pi 5 can read its 5 V input and every rail's current; earlier models can't


def power():
    """Core voltage every reading; on a Pi 5 also the 5 V input and the board's power draw."""
    out = {}
    if not VC:
        return out
    v = vc("measure_volts", "core").split("=")[-1].rstrip("V")
    try:
        out["volt"] = float(v)
    except ValueError:
        pass
    if UV:
        out["uv"] = rd(UV).strip() == "1"
    if PMIC[0]:
        volts, amps = {}, {}
        for ln in vc("pmic_read_adc").splitlines():
            m = _re.match(r"\s*(\S+)_([AV])\s+\w+\(\d+\)=([\d.]+)[AV]", ln)
            if m:
                (volts if m.group(2) == "V" else amps)[m.group(1)] = float(m.group(3))
        if "EXT5V" not in volts:
            PMIC[0] = False
        else:
            out["vin"] = round(volts["EXT5V"], 3)
            out["watts"] = round(sum(a * volts[k] for k, a in amps.items() if k in volts), 2)
    return out
HOSTNS = os.readlink("/proc/1/ns/net") if os.path.exists("/proc/1/ns/net") else ""


def cpu_times():
    out = {}
    for ln in rd("/proc/stat").splitlines():
        if ln.startswith("cpu"):
            p = ln.split()
            v = list(map(int, p[1:9]))
            idle = v[3] + v[4]
            out[p[0]] = (sum(v), idle)
            if p[0] == "cpu":   # user+nice, system, iowait, irq+softirq, steal
                out["split"] = (v[0] + v[1], v[2], v[4], v[5] + v[6], v[7], sum(v))
        elif ln.startswith("ctxt"):
            out["ctxt"] = int(ln.split()[1])
        elif ln.startswith("intr"):
            out["intr"] = int(ln.split()[1])
    return out


def meminfo():
    m = {}
    for ln in rd("/proc/meminfo").splitlines():
        k, _, v = ln.partition(":")
        m[k] = int(v.split()[0]) if v.split() else 0
    return m


def vmstat():
    m = {}
    for ln in rd("/proc/vmstat").splitlines():
        k, _, v = ln.partition(" ")
        if k in ("pgfault", "oom_kill", "pgmajfault", "pswpin", "pswpout"):
            m[k] = int(v)
    return m


def diskstat():
    for ln in rd("/proc/diskstats").splitlines():
        p = ln.split()
        if len(p) > 13 and p[2] == DISK:
            return list(map(int, p[3:14]))
    return [0] * 11


def netdev(path="/proc/net/dev", iface=None):
    rx = tx = drop = rxp = txp = err = 0
    for ln in rd(path).splitlines()[2:]:
        name, _, rest = ln.partition(":")
        name = name.strip()
        if name == "lo" or (iface and name != iface):
            continue
        p = rest.split()
        if len(p) >= 11:
            rx += int(p[0]); tx += int(p[8]); drop += int(p[3]) + int(p[11] if len(p) > 11 else 0)
            rxp += int(p[1]); txp += int(p[9]); err += int(p[2]) + int(p[10])
    return rx, tx, drop, rxp, txp, err


def bridges():
    """Bytes in and out of each Docker bridge (docker0, br-…): traffic of the containers on that network."""
    out = {}
    for ln in rd("/proc/net/dev").splitlines()[2:]:
        name, _, rest = ln.partition(":")
        name = name.strip()
        # Docker names its bridges docker0 or br-<id>, or whatever a network's bridge.name option says
        if name == "docker0" or name.startswith("br-") or os.path.isdir(f"/sys/class/net/{name}/bridge"):
            p = rest.split()
            if len(p) >= 9:
                out[name] = (int(p[0]), int(p[8]))
    return out


def vc(*args):
    try:
        return subprocess.run(["vcgencmd", *args], capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:
        return ""


def wifi():
    if not WIRELESS:
        return None
    out = {}
    try:
        txt = subprocess.run(["/usr/sbin/iw", "dev", IFACE, "link"], capture_output=True, text=True, timeout=3).stdout
    except Exception:
        txt = ""
    for ln in txt.splitlines():
        ln = ln.strip()
        if ln.startswith("SSID:"):
            out["ssid"] = ln[5:].strip()
        elif ln.startswith("freq:"):
            out["freq"] = float(ln.split()[1])
        elif ln.startswith("signal:"):
            out["signal"] = int(float(ln.split()[1]))
        elif ln.startswith("rx bitrate:"):
            out["rxrate"] = float(ln.split()[2])
        elif ln.startswith("tx bitrate:"):
            out["txrate"] = float(ln.split()[2])
    try:
        ps = subprocess.run(["/usr/sbin/iw", "dev", IFACE, "get", "power_save"], capture_output=True, text=True, timeout=3).stdout
        out["powersave"] = "on" in ps.split(":")[-1]
    except Exception:
        pass
    for ln in rd("/proc/net/wireless").splitlines()[2:]:
        p = ln.split()
        if p and p[0].rstrip(":") == IFACE and len(p) > 9:
            out["retries"] = int(p[8].rstrip("."))
            out["misc"] = int(p[9].rstrip("."))
    return out


def classify(pid):
    cg = rd(f"/proc/{pid}/cgroup").strip().split("\n")[-1].split("::")[-1]
    if not cg or cg == "/":
        return "k" if pid == 2 or ppid_of(pid) == 2 else "o"
    parts = cg.strip("/").split("/")
    for seg in parts:
        if seg.startswith("docker-") and seg.endswith(".scope"):
            return "c:" + seg[7:-6]
    if parts[0] == "system.slice" and len(parts) > 1:
        u = parts[1]
        return "s:" + (u[:-8] if u.endswith(".service") else u)
    if parts[0] == "user.slice":
        for seg in parts:
            if seg.startswith("session-") and seg.endswith(".scope"):
                return "u:" + seg[:-6]
            if seg.startswith("user@") and seg.endswith(".service"):
                return "s:" + seg[:-8]
    if parts[0] == "init.scope":
        return "s:systemd"
    return "o:" + parts[-1]


def ppid_of(pid):
    s = rd(f"/proc/{pid}/stat")
    r = s.rfind(")")
    try:
        return int(s[r + 2:].split()[1])
    except Exception:
        return 0


prev = {}
pcache = {}      # pid -> (start, cg, cmd)
tick = 0
SLOW = {}


def sample(dt):
    global tick
    tick += 1
    now = time.time()
    ct = cpu_times()
    out = {"t": round(now, 2), "iface": IFACE, "disk_dev": DISK, "ncpu": NCPU}
    pc = prev.get("cpu")
    if pc:
        def pct(k):
            a, b = ct.get(k, (0, 0)), pc.get(k, (0, 0))
            tot = a[0] - b[0]
            return round(100.0 * (1 - (a[1] - b[1]) / tot), 1) if tot > 0 else 0.0
        out["cpu"] = pct("cpu")
        a, b = ct.get("split"), pc.get("split")
        if a and b and a[5] > b[5]:
            tot = a[5] - b[5]
            out["cpus"] = {k: round(100.0 * (a[i] - b[i]) / tot, 1) for i, k in enumerate(("u", "s", "io", "irq", "st"))}
        out["cores"] = [pct(f"cpu{i}") for i in range(NCPU)]
        out["ctx"] = round((ct["ctxt"] - pc["ctxt"]) / dt)
        out["intr"] = round((ct["intr"] - pc["intr"]) / dt)
    prev["cpu"] = ct
    out["mhz"] = cpu_mhz()
    t = rd(TEMP).strip() if TEMP else ""
    out["temp"] = round(int(t) / 1000, 1) if t.lstrip("-").isdigit() else None
    la = rd("/proc/loadavg").split()
    out["load"] = [float(x) for x in la[:3]] if la else [0, 0, 0]
    out["up"] = int(float(rd("/proc/uptime", "0 0").split()[0]))
    if tick % 5 == 1:
        SLOW["thr"] = vc("get_throttled").split("=")[-1]
        SLOW["wifi"] = wifi()
        SLOW["gov"] = rd("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").strip()
        SLOW["maxmhz"] = int(rd("/sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq", "0") or 0) // 1000 or None
    out.update({k: SLOW.get(k) for k in ("thr", "wifi", "gov", "maxmhz")})
    out.update(power())

    m = meminfo()
    vm = vmstat()
    mem = {"total": m.get("MemTotal", 0), "avail": m.get("MemAvailable", 0), "free": m.get("MemFree", 0),
           "cached": m.get("Cached", 0) + m.get("SReclaimable", 0) + m.get("Buffers", 0),
           "shared": m.get("Shmem", 0), "swap_t": m.get("SwapTotal", 0), "swap_u": m.get("SwapTotal", 0) - m.get("SwapFree", 0),
           "oom": vm.get("oom_kill", 0), "buf": m.get("Buffers", 0), "slab": m.get("Slab", 0), "dirty": m.get("Dirty", 0),
           "commit": m.get("Committed_AS", 0), "climit": m.get("CommitLimit", 0), "anon": m.get("AnonPages", 0)}
    if "vm" in prev:
        pv = prev["vm"]
        mem["pgf"] = round((vm.get("pgfault", 0) - pv.get("pgfault", 0)) / dt)
        mem["majf"] = round((vm.get("pgmajfault", 0) - pv.get("pgmajfault", 0)) / dt)
        mem["swin"] = round((vm.get("pswpin", 0) - pv.get("pswpin", 0)) * PAGE / dt)
        mem["swout"] = round((vm.get("pswpout", 0) - pv.get("pswpout", 0)) * PAGE / dt)
    prev["vm"] = vm
    out["mem"] = mem

    d = diskstat()
    if "disk" in prev:
        p = prev["disk"]
        ios = (d[0] - p[0]) + (d[4] - p[4])
        out["disk"] = {"r": round((d[2] - p[2]) * 512 / dt), "w": round((d[6] - p[6]) * 512 / dt),
                       "busy": round(min(100.0, (d[9] - p[9]) / (dt * 10)), 1),
                       "resp": round(((d[3] - p[3]) + (d[7] - p[7])) / ios, 1) if ios else 0.0, "q": d[8],
                       "ri": round((d[0] - p[0]) / dt), "wi": round((d[4] - p[4]) / dt), "rt": d[2] * 512, "wt": d[6] * 512}
    prev["disk"] = d

    n = netdev(iface=IFACE)
    if "net" in prev:
        p = prev["net"]
        out["net"] = {"rx": round((n[0] - p[0]) / dt), "tx": round((n[1] - p[1]) / dt), "drop": n[2],
                      "rxp": round((n[3] - p[3]) / dt), "txp": round((n[4] - p[4]) / dt), "err": n[5], "rxt": n[0], "txt": n[1]}
    prev["net"] = n
    br = bridges()
    if br and "br" in prev:
        out["brs"] = {k: [round((v[0] - prev["br"][k][0]) / dt), round((v[1] - prev["br"][k][1]) / dt), v[0], v[1]]
                      for k, v in br.items() if k in prev["br"]}
    prev["br"] = br

    procs = []
    nthr = 0
    seen = set()
    pp = prev.get("procs", {})
    newp = {}
    cnet_pid = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        s = rd(f"/proc/{pid}/stat")
        if not s:
            continue
        r = s.rfind(")")
        comm = s[s.find("(") + 1:r]
        f = s[r + 2:].split()
        try:
            state, ppid = f[0], int(f[1])
            ut, st = int(f[11]), int(f[12])
            nice, thr, start, rss = int(f[16]), int(f[17]), int(f[19]), int(f[21])
        except Exception:
            continue
        seen.add(pid)
        nthr += thr
        key = pcache.get(pid)
        if not key or key[0] != start:
            cmd = mask_cmd(rd(f"/proc/{pid}/cmdline").replace("\0", " ").strip())[:400]
            try:
                uid = os.stat(f"/proc/{pid}").st_uid
            except Exception:
                uid = -1
            cg = "k" if ppid == 2 or pid == 2 else classify(pid)
            key = pcache[pid] = (start, cg, cmd, UID.get(uid, str(uid)), True)
        io = rd(f"/proc/{pid}/io")
        iob = 0
        for ln in io.splitlines():
            if ln.startswith("read_bytes") or ln.startswith("write_bytes"):
                iob += int(ln.split()[1])
        cur = (ut + st, iob)
        newp[pid] = cur
        old = pp.get(pid)
        cpu = round(100.0 * (cur[0] - old[0]) / (dt * HZ * NCPU), 2) if old else 0.0
        dio = round((cur[1] - old[1]) / dt) if old else 0
        cg = key[1]
        row = [pid, ppid, comm, key[3], state, cpu, round(rss * PAGE / 1048576, 1), thr, nice, dio,
               int(BTIME + start / HZ), cg]
        if key[4] or tick % 30 == 0:
            row.append(key[2])
            pcache[pid] = key[:4] + (False,)
        procs.append(row)
        if cg.startswith("c:") and cg not in cnet_pid:
            cnet_pid[cg] = pid
    for pid in list(pcache):
        if pid not in seen:
            del pcache[pid]
    prev["procs"] = newp
    out["procs"] = procs
    out["nproc"] = len(procs)
    out["nthr"] = nthr

    cn = {}
    pcn = prev.get("cnet", {})
    for cg, pid in cnet_pid.items():
        try:
            ns = os.readlink(f"/proc/{pid}/ns/net")
        except Exception:
            continue
        if ns == HOSTNS:
            continue
        rx, tx = netdev(f"/proc/{pid}/net/dev")[:2]
        cn[cg] = (rx, tx)
    out["cnet"] = {cg: [round((v[0] - pcn[cg][0]) / dt), round((v[1] - pcn[cg][1]) / dt)] for cg, v in cn.items() if cg in pcn}
    prev["cnet"] = cn
    return out


last = time.monotonic()
sample(1.0)
time.sleep(min(INTERVAL, 1.0))
while True:
    t0 = time.monotonic()
    dt = max(0.05, t0 - last)
    last = t0
    try:
        sys.stdout.write(json.dumps(sample(dt), separators=(",", ":")) + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        break
    time.sleep(max(0.05, INTERVAL - (time.monotonic() - t0)))
