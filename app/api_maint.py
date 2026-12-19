"""Updates and software, storage and clean-up, backup and restore."""
import asyncio
import datetime as dt
import json
import re
import time

from host import host, q
from jobs import jobs, store
from web import HTTPError, Stream, json_response
import sclock

PKG_RX = re.compile(r"^[a-z0-9][a-z0-9+.\-]{0,99}\Z")
KEEP_PKGS = {"openssh-server": "Pi Pilot connects through SSH", "openssh-client": "SSH", "network-manager": "Keeps the network connected",
             "wpasupplicant": "Wi-Fi login", "sudo": "Pi Pilot uses it for admin actions", "systemd": "Core system", "python3": "Pi Pilot's readers use it",
             "docker-ce": "Runs the containers, including this app", "containerd.io": "Docker depends on it", "nftables": "Firewall",
             "iptables": "Docker's network rules", "raspi-firmware": "Boots the Pi", "rpi-eeprom": "Bootloader updates", "dbus": "Core system",
             "linux-image-rpi-v8": "The running kernel", "linux-image-rpi-2712": "Kernel", "cron": "Scheduled tasks", "iw": "Wi-Fi details"}
APT_ENV = "DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a"
APT_OPTS = "-y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold -o APT::Status-Fd=1"


async def _paths():
    """The signed-in user, their home folder and the backup folder on this server."""
    from api_core import device_info
    i = await device_info()
    u = i.get("user") or "pi"
    h = i.get("home") or f"/home/{u}"
    return u, h, f"{h}/pi-pilot-backups"

BACKUP_SETS = {
    "containers": {"label": "Container Data And Settings", "paths": ["var/lib/docker/volumes"]},
    "system": {"label": "System Settings", "paths": ["etc", "boot/firmware/config.txt", "boot/firmware/cmdline.txt", "var/spool/cron/crontabs",
                                                     "root/.ssh", "opt"]},
    "home": {"label": "Home Folder", "paths": ["~"]},
}
NAME_RX = re.compile(r"^pi-pilot-[0-9]{8}-[0-9]{6}\.tar\.gz\Z")


def origin(uri):
    u = uri.lower()
    if "security" in u:
        return "Debian Security"
    if "raspberrypi" in u:
        return "Raspberry Pi"
    if "docker.com" in u:
        return "Docker"
    if "debian" in u:
        return "Debian"
    return re.sub(r"^\w+://([^/]+)/.*", r"\1", uri)


async def updates_data():
    r = await host.run(r"""apt list --upgradable 2>/dev/null | tail -n +2
echo '#URIS'; apt-get --print-uris -qq full-upgrade 2>/dev/null
echo '#META'; stat -c %Y /var/lib/apt/lists/partial 2>/dev/null; ls -t /var/lib/apt/lists/*_InRelease 2>/dev/null | head -1 | xargs -r stat -c %Y
echo '#REBOOT'; cat /var/run/reboot-required.pkgs 2>/dev/null; [ -f /var/run/reboot-required ] && echo REQUIRED
echo '#COUNT'; dpkg-query -W -f='${db:Status-Status}\n' 2>/dev/null | grep -c '^installed$'
echo '#AUTO'; dpkg -s unattended-upgrades >/dev/null 2>&1 && echo pkg=1 || echo pkg=0; apt-config dump 2>/dev/null | grep -E 'APT::Periodic::(Unattended-Upgrade|Update-Package-Lists) '
systemctl is-enabled apt-daily.timer 2>/dev/null | sed 's/^/daily=/'
echo '#RUN'; systemctl list-units --all --no-legend --plain 'pipilot-apt-*' 2>/dev/null""", sudo=True, timeout=60)
    secs = {}
    cur = "LIST"
    for ln in r.out.split("\n"):
        if ln.startswith("#") and ln[1:] in ("URIS", "META", "REBOOT", "COUNT", "AUTO", "RUN"):
            cur = ln[1:]
            continue
        secs.setdefault(cur, []).append(ln)
    sizes = {}
    for ln in secs.get("URIS", []):
        m = re.match(r"'([^']+)' (\S+?)_(\S+?)_\S+\.deb (\d+)", ln)
        if m:
            sizes[m.group(2)] = (int(m.group(4)), origin(m.group(1)))
    pk = []
    for ln in secs.get("LIST", []):
        m = re.match(r"^([^/]+)/(\S+) (\S+) (\S+) \[upgradable from: ([^\]]+)\]", ln)
        if not m:
            continue
        name, suite, new, _, old = m.groups()
        size, src = sizes.get(name, (None, "Debian Security" if "security" in suite else ("Raspberry Pi" if suite.endswith("rpi") else suite)))
        tag = "Kernel" if name.startswith(("linux-image", "raspi-firmware")) else ("Security" if src == "Debian Security" or "security" in suite else None)
        pk.append({"name": name, "suite": suite, "installed": old, "available": new, "size": size, "source": src, "tag": tag})
    pk.sort(key=lambda p: (p["tag"] is None, p["name"]))
    meta = [x for x in secs.get("META", []) if x.strip().isdigit()]
    reboot = [x for x in secs.get("REBOOT", []) if x.strip()]
    auto = dict(ln.split("=", 1) for ln in secs.get("AUTO", []) if "=" in ln and not ln.startswith("APT"))
    periodic = {m.group(1): m.group(2) for m in (re.match(r'APT::Periodic::(\S+) "(\d+)"', ln) for ln in secs.get("AUTO", [])) if m}
    running = [ln.split()[0] for ln in secs.get("RUN", []) if ln.strip() and " running " in f" {ln} "]
    return {"packages": pk, "total_size": sum(p["size"] or 0 for p in pk), "checked": max(int(x) for x in meta) if meta else None,
            "reboot_required": "REQUIRED" in reboot, "reboot_pkgs": [x for x in reboot if x != "REQUIRED"],
            "installed_count": int((secs.get("COUNT") or ["0"])[0] or 0),
            "auto": {"installed": auto.get("pkg") == "1", "security": periodic.get("Unattended-Upgrade") == "1" and auto.get("pkg") == "1",
                     "lists": periodic.get("Update-Package-Lists") == "1", "daily_timer": auto.get("daily") == "enabled"},
            "running": running[0] if running else None, "last_run": store.get("apt_run")}


async def follow_apt(job, unit):
    """Follow a detached apt run (a transient systemd unit) through the journal."""
    p = await host.process(f"journalctl -u {q(unit)} -f -n all -o cat --no-pager", sudo=True)
    job.cancel_hook = p.close
    done = asyncio.Event()

    async def watch():
        while True:
            await asyncio.sleep(2)
            r = await host.run(f"systemctl show -p ActiveState {q(unit)}; echo rc=$(cat /var/lib/pipilot/{unit}.rc 2>/dev/null)", timeout=15)
            s = dict(ln.split("=", 1) for ln in r.out.splitlines() if "=" in ln)
            if s.get("ActiveState") not in ("active", "activating", "deactivating") or s.get("rc"):
                await asyncio.sleep(1.5)
                job.meta["result"] = s
                done.set()
                p.close()
                return
    w = asyncio.create_task(watch())
    try:
        async for ln in p.lines():
            m = re.match(r"^(pm|dl)status:([^:]*):([\d.]+):(.*)$", ln)
            if m:
                job.set(stage="Installing" if m.group(1) == "pm" else "Downloading", package=m.group(2), pct=float(m.group(3)), msg=m.group(4))
                continue
            if ln.strip() and "pipilot-apt-" not in ln:
                job.log(ln)
            if done.is_set():
                break
    finally:
        w.cancel()
        p.close()
    await asyncio.sleep(0)
    res = job.meta.get("result") or {}
    ok = res.get("rc") == "0"
    run = {"unit": unit, "ok": ok, "at": time.time(), "status": res.get("rc") or "unknown", "title": job.title}
    store.put("apt_run", run)
    if not ok:
        raise RuntimeError(f"apt finished with status {res.get('rc') or 'unknown'}; see the output above")
    job.set(stage="Done", pct=100)
    return run


async def start_apt(title, args):
    unit = f"pipilot-apt-{int(time.time())}"
    inner = f"/usr/bin/apt-get {APT_OPTS} {args}; echo $? > /var/lib/pipilot/{unit}.rc"
    cmd = (f"mkdir -p /var/lib/pipilot && systemd-run --quiet --unit={unit} --property=KillMode=process --setenv=DEBIAN_FRONTEND=noninteractive "
           f"--setenv=NEEDRESTART_MODE=a /bin/sh -c {q(inner)}")
    await host.run(cmd, sudo=True, timeout=30, check=True, what="Start apt")
    store.put("apt_run", {"unit": unit, "ok": None, "at": time.time(), "title": title})

    async def run(job):
        return await follow_apt(job, unit)
    return jobs.start("apt", title, run, meta={"unit": unit})


def attach_running_apt():
    """After a restart (Docker upgrades restart this app), pick a still-running apt run back up."""
    last = store.get("apt_run")
    if not last or last.get("ok") is not None:
        return

    async def run(job):
        return await follow_apt(job, last["unit"])
    jobs.start("apt", last.get("title") or "Updates", run, meta={"unit": last["unit"]})


async def removal_check(names):
    r = await host.run(f"apt-get -s remove {' '.join(q(n) for n in names)}", timeout=60)
    gone = re.findall(r"^Remv (\S+)", r.out, re.M)
    bad = [g for g in gone if g in KEEP_PKGS]
    return gone, bad, r


def register(app):
    @app.route("GET", "/api/updates")
    async def updates(req):
        return json_response(await updates_data())

    @app.route("POST", "/api/updates/check")
    async def check(req):
        async def run(job):
            p = await host.process("apt-get update 2>&1", sudo=True)
            job.cancel_hook = p.close
            n = 0
            try:
                async for ln in p.lines():
                    if ln.strip():
                        n += 1
                        job.log(ln)
                        job.set(lines=n)
                rc = await p.wait()
            finally:
                p.close()
            if rc:
                raise RuntimeError(f"apt-get update exited with {rc}")
            d = await updates_data()
            return {"count": len(d["packages"])}
        job = jobs.start("apt-check", "Check For Updates", run)
        return json_response({"job": job.id})

    @app.route("POST", "/api/updates/install")
    async def install(req):
        b = await req.json()
        names = [str(n) for n in (b.get("packages") or [])]
        if any(not PKG_RX.match(n) for n in names):
            raise HTTPError(400, "Bad package name")
        if jobs.running("apt"):
            raise HTTPError(409, "An update is already running")
        if names:
            job = await start_apt(f"Install {len(names)} Updates", "install --only-upgrade " + " ".join(q(n) for n in names))
        else:
            job = await start_apt("Install All Updates", "full-upgrade")
        return json_response({"job": job.id})

    @app.route("GET", "/api/packages")
    async def packages(req):
        r = await host.run(r"dpkg-query -W -f='${db:Status-Status}\t${Package}\t${Version}\t${Installed-Size}\t${Priority}\t${Essential}\t${Section}\t${binary:Summary}\n'",
                           timeout=30)
        manual = set((await host.run("apt-mark showmanual 2>/dev/null", timeout=20)).out.split())
        out = []
        for ln in r.out.splitlines():
            p = ln.split("\t")
            if len(p) < 8 or p[0] != "installed":
                continue
            name = p[1].split(":")[0]
            prot = KEEP_PKGS.get(name) or ("Part of the base system" if p[5] == "yes" or p[4] == "required" else None)
            out.append({"name": name, "version": p[2], "size": int(p[3] or 0) * 1024, "priority": p[4], "section": p[6], "desc": p[7],
                        "manual": name in manual, "protected": prot})
        return json_response({"packages": out})

    @app.route("POST", "/api/packages/remove")
    async def remove(req):
        b = await req.json()
        name = str(b.get("name", ""))
        if not PKG_RX.match(name):
            raise HTTPError(400, "Bad package name")
        gone, bad, r = await removal_check([name])
        if not gone:
            raise HTTPError(400, (r.err or r.out).strip().splitlines()[-1] if (r.err or r.out).strip() else "Nothing to remove")
        if bad:
            raise HTTPError(403, f"Removing {name} would also remove {', '.join(bad)}, which Pi Pilot or this server needs")
        if b.get("dry"):
            return json_response({"would_remove": gone})
        if jobs.running("apt"):
            raise HTTPError(409, "An update is already running")
        job = await start_apt(f"Remove {name}", "remove " + q(name))
        return json_response({"job": job.id, "would_remove": gone})

    @app.route("POST", "/api/packages/install")
    async def pinstall(req):
        b = await req.json()
        name = str(b.get("name", ""))
        if not PKG_RX.match(name):
            raise HTTPError(400, "Bad package name")
        r = await host.run(f"apt-cache policy {q(name)} | sed -n 2,3p", timeout=20)
        if "Candidate" not in r.out or "(none)" in r.out:
            raise HTTPError(404, f"No package called {name} is available")
        if jobs.running("apt"):
            raise HTTPError(409, "An update is already running")
        job = await start_apt(f"Install {name}", "install --no-install-recommends " + q(name))
        return json_response({"job": job.id})

    @app.route("GET", "/api/packages/search")
    async def psearch(req):
        term = req.query.get("q", "")
        if not re.fullmatch(r"[a-z0-9+.\-]{2,40}", term):
            return json_response({"results": []})
        r = await host.run(f"apt-cache search --names-only {q(term)} | head -30", timeout=20)
        return json_response({"results": [dict(zip(("name", "desc"), ln.split(" - ", 1))) for ln in r.out.splitlines() if " - " in ln]})

    @app.route("GET", "/api/updates/history")
    async def history(req):
        r = await host.run("(zcat -f $(ls -tr /var/log/apt/history.log* 2>/dev/null)) 2>/dev/null | tail -c 400000", sudo=True, timeout=30)
        out = []
        for block in r.out.split("\n\n"):
            e = {}
            for ln in block.strip().splitlines():
                k, _, v = ln.partition(": ")
                e[k] = v
            if "Start-Date" not in e:
                continue
            changes = []
            for k in ("Install", "Upgrade", "Remove", "Purge"):
                if k in e:
                    for m in re.finditer(r"([^ ,:]+)(?::\w+)? \(([^)]*)\)", e[k]):
                        changes.append({"action": k, "name": m.group(1), "version": m.group(2).split(", ")[-1]})
            if changes:
                out.append({"start": e["Start-Date"], "end": e.get("End-Date"), "cmd": e.get("Commandline", ""), "error": e.get("Error"),
                            "by": e.get("Requested-By", ""), "changes": changes})
        return json_response({"history": list(reversed(out))[:60]})

    @app.route("GET", "/api/updates/system")
    async def system_version(req):
        """For servers without Pi firmware: OS, the running and newest installed kernel, and whether a restart is waiting."""
        r = await host.run(r"""(. /etc/os-release 2>/dev/null; echo "os=$PRETTY_NAME"); echo "kernel=$(uname -r)"
echo "newest=$(ls -1 /boot/vmlinuz-* 2>/dev/null | sed 's|^/boot/vmlinuz-||' | sort -V | tail -1)"
[ -f /var/run/reboot-required ] && echo "reboot=1"
echo "pkgs=$(sort -u /var/run/reboot-required.pkgs 2>/dev/null | tr '\n' ' ')"
echo "lastapt=$(stat -c %Y /var/log/apt/history.log 2>/dev/null)"
echo "boot=$(awk '/^btime/{print $2}' /proc/stat)" """, timeout=20)
        d = dict(ln.split("=", 1) for ln in r.out.splitlines() if "=" in ln)
        kernel, newest = d.get("kernel", ""), d.get("newest", "")
        return json_response({"os": d.get("os") or None, "kernel": kernel or None, "newest": newest or None,
                              "kernel_waiting": bool(newest and kernel and newest != kernel),
                              "reboot": d.get("reboot") == "1" or bool(newest and kernel and newest != kernel),
                              "pkgs": d.get("pkgs", "").split(), "last_apt": int(d["lastapt"]) if d.get("lastapt", "").isdigit() else None,
                              "boot": int(d["boot"]) if d.get("boot", "").isdigit() else None})

    @app.route("GET", "/api/updates/firmware")
    async def firmware(req):
        r = await host.run("rpi-eeprom-update 2>&1; echo '#CFG'; grep -E '^FIRMWARE_RELEASE_STATUS' /etc/default/rpi-eeprom-update 2>/dev/null", sudo=True, timeout=30)
        text, _, cfg = r.out.partition("#CFG")
        cur = re.search(r"CURRENT: (.+?)\s*\((\d+)\)", text)
        lat = re.search(r"LATEST: (.+?)\s*\((\d+)\)", text)
        st = re.search(r"BOOTLOADER: (.+)", text)
        ch = re.search(r'"?(\w+)"?\s*$', cfg.strip())
        return json_response({"status": st.group(1).strip() if st else text.strip()[:200], "current": cur.group(1).strip() if cur else None,
                              "latest": lat.group(1).strip() if lat else None, "update": bool(cur and lat and int(lat.group(2)) > int(cur.group(2))),
                              "channel": ch.group(1) if ch else "default", "pending": "pending" in text.lower(), "raw": text.strip()})

    @app.route("POST", "/api/updates/firmware")
    async def firmware_apply(req):
        r = await host.run("rpi-eeprom-update -a 2>&1", sudo=True, timeout=120)
        if not r.ok:
            raise HTTPError(400, r.out.strip()[-300:])
        return json_response({"ok": True, "text": r.out.strip(), "reboot": "reboot" in r.out.lower()})

    @app.route("POST", "/api/updates/auto")
    async def auto(req):
        b = await req.json()
        on = bool(b.get("security"))
        if on:
            d = await updates_data()
            if not d["auto"]["installed"]:
                if jobs.running("apt"):
                    raise HTTPError(409, "An update is already running")
                await host.run("printf '%s\\n' 'APT::Periodic::Update-Package-Lists \"1\";' 'APT::Periodic::Unattended-Upgrade \"1\";' > /etc/apt/apt.conf.d/20auto-upgrades",
                               sudo=True, timeout=15, check=True, what="Auto updates")
                job = await start_apt("Install Automatic Security Updates", "install --no-install-recommends unattended-upgrades")
                return json_response({"ok": True, "job": job.id})
        val = "1" if on else "0"
        await host.run(f"printf '%s\\n' 'APT::Periodic::Update-Package-Lists \"1\";' 'APT::Periodic::Unattended-Upgrade \"{val}\";' > /etc/apt/apt.conf.d/20auto-upgrades",
                       sudo=True, timeout=15, check=True, what="Auto updates")
        return json_response({"ok": True})

    # ---------------- storage ----------------
    @app.route("GET", "/api/storage")
    async def storage(req):
        r = await host.run(r"""df -B1 -x tmpfs -x devtmpfs -x overlay -x squashfs -x efivarfs --output=source,fstype,size,used,avail,target | tail -n +2
echo '#LSBLK'; lsblk -J -b -o NAME,SIZE,MODEL,VENDOR,TRAN,TYPE,MOUNTPOINT,FSTYPE,ROTA,RM,SERIAL,LABEL
echo '#USB'; for d in /sys/block/sd*; do [ -e "$d" ] || continue; n=$(basename $d); p=$(readlink -f $d/device); u=$p; while [ "$u" != / ] && [ ! -f "$u/speed" ]; do u=$(dirname $u); done; drv=$(basename $(readlink -f $d/device/../../../driver 2>/dev/null) 2>/dev/null); echo "$n $(cat $u/speed 2>/dev/null) $(cat $u/version 2>/dev/null | tr -d ' ') $drv"; done
echo '#ERR'; dmesg 2>/dev/null | grep -ciE 'I/O error|blk_update_request|reset (high|super)speed USB|uas_eh|critical medium error'
echo '#APT'; du -sb /var/cache/apt/archives 2>/dev/null | cut -f1
echo '#JOURNAL'; journalctl --disk-usage 2>/dev/null | grep -oE '[0-9.]+[KMGT]?B?' | head -1; ls -d /var/log/journal 2>/dev/null
echo '#DOCKER'; docker system df --format '{{json .}}' 2>/dev/null
echo '#ROOT'; findmnt -n -o SOURCE /""", sudo=True, timeout=40)
        secs, cur = {}, "DF"
        for ln in r.out.split("\n"):
            if ln.startswith("#") and ln[1:] in ("LSBLK", "USB", "ERR", "APT", "JOURNAL", "DOCKER", "ROOT"):
                cur = ln[1:]
                continue
            secs.setdefault(cur, []).append(ln)
        mounts = []
        for ln in secs.get("DF", []):
            p = ln.split()
            if len(p) >= 6:
                mounts.append({"dev": p[0], "type": p[1], "size": int(p[2]), "used": int(p[3]), "free": int(p[4]), "mount": " ".join(p[5:])})
        try:
            blk = json.loads("\n".join(secs.get("LSBLK", [])) or "{}").get("blockdevices", [])
        except ValueError:
            blk = []
        usb = {}
        for ln in secs.get("USB", []):
            p = ln.split()
            if p:
                usb[p[0]] = {"speed": p[1] if len(p) > 1 else None, "usb": p[2] if len(p) > 2 else None, "driver": p[3] if len(p) > 3 else None}
        drives = []
        for d in blk:
            if d.get("type") != "disk" or d["name"].startswith(("zram", "loop", "ram")):
                continue
            drives.append({"name": d["name"], "size": d.get("size"), "model": " ".join(filter(None, [(d.get("vendor") or "").strip(), (d.get("model") or "").strip()])),
                           "tran": d.get("tran"), "rota": d.get("rota"), "removable": d.get("rm"),
                           # USB details only for a real USB drive: virtual disks (hv_storvsc, virtio) have no USB link
                           "usb": usb.get(d["name"]) if d.get("tran") == "usb" and (usb.get(d["name"]) or {}).get("speed", "").isdigit() else None,
                           "parts": [{"name": c["name"], "size": c.get("size"), "fs": c.get("fstype"), "mount": c.get("mountpoint"), "label": c.get("label")}
                                     for c in d.get("children") or []]})
        dk = {}
        for ln in secs.get("DOCKER", []):
            try:
                x = json.loads(ln)
                dk[x["Type"]] = x
            except (ValueError, KeyError):
                pass
        journal = (secs.get("JOURNAL") or [""])
        root = (secs.get("ROOT") or [""])[0].strip()
        return json_response({"mounts": mounts, "drives": drives, "errors": int((secs.get("ERR") or ["0"])[0] or 0), "root": root,
                              "apt_cache": int((secs.get("APT") or ["0"])[0] or 0), "journal": journal[0].strip() if journal else "",
                              "journal_persistent": any("/var/log/journal" in x for x in journal), "docker": dk,
                              "speed": store.get("diskspeed"), "scan": store.get("du_scan"),
                              "other_drives": [d["name"] for d in drives if not any((p.get("mount") or "") in ("/", "/boot/firmware") for p in d["parts"])]})

    @app.route("POST", "/api/storage/clean")
    async def clean(req):
        b = await req.json()
        what = b.get("what")
        if what == "apt":
            await host.run("apt-get clean", sudo=True, timeout=60, check=True, what="Clear package cache")
        elif what == "journal":
            await host.run("journalctl --vacuum-size=16M", sudo=True, timeout=60, check=True, what="Trim log")
        else:
            raise HTTPError(400, "Unknown clean-up")
        return json_response({"ok": True})

    @app.route("POST", "/api/storage/scan")
    async def scan(req):
        async def run(job):
            job.set(stage="Scanning")
            r = await host.run("du -x -B1 -d 3 / 2>/dev/null | sort -rn | head -80", sudo=True, timeout=600)
            rows = []
            for ln in r.out.splitlines():
                sz, _, path = ln.partition("\t")
                if sz.isdigit():
                    rows.append({"path": path, "size": int(sz), "depth": 0 if path == "/" else path.count("/")})
            res = {"at": time.time(), "rows": rows}
            store.put("du_scan", res)
            return res
        job = jobs.start("du", "Scan Folders", run)
        return json_response({"job": job.id})

    @app.route("POST", "/api/storage/speedtest")
    async def disk_speed(req):
        U, H, BD = await _paths()

        async def run(job):
            f = q(f"{H}/.pipilot-disktest")
            job.set(stage="Writing 256 MB")
            w = await host.run(f"dd if=/dev/zero of={f} bs=1M count=256 oflag=direct conv=fsync 2>&1 | tail -1", timeout=600)
            job.log("Write: " + w.out.strip())
            job.set(stage="Reading 256 MB")
            rd = await host.run(f"sync; echo 3 > /proc/sys/vm/drop_caches; dd if={f} of=/dev/null bs=1M iflag=direct 2>&1 | tail -1; rm -f {f}", sudo=True, timeout=600)
            job.log("Read: " + rd.out.strip())

            def mbs(t):
                m = re.search(r"([\d.,]+) ([kMG]?B)/s", t)
                if not m:
                    return None
                v = float(m.group(1).replace(",", "."))
                return round(v / 1000 if m.group(2) == "kB" else v * 1000 if m.group(2) == "GB" else v, 1)
            res = {"read": mbs(rd.out), "write": mbs(w.out), "at": time.time()}
            store.put("diskspeed", res)
            return res
        job = jobs.start("diskspeed", "Drive Speed Test", run)
        return json_response({"job": job.id})

    # ---------------- backup ----------------
    @app.route("GET", "/api/backup")
    async def backup(req):
        U, H, BD = await _paths()
        r = await host.run(f"""ls -l --time-style=+%s {BD}/*.tar.gz 2>/dev/null | awk '{{print $5, $6, $7}}'
echo '#EST'; du -sb /var/lib/docker/volumes 2>/dev/null | cut -f1; du -sbc /etc /boot/firmware/config.txt /var/spool/cron/crontabs /root/.ssh /opt 2>/dev/null | tail -1 | cut -f1
du -sb --exclude=pi-pilot-backups --exclude=.cache {q(H)} 2>/dev/null | cut -f1
echo '#VOL'; docker ps -a --format '{{{{.Names}}}}' 2>/dev/null | while read n; do echo "$n $(docker inspect -f '{{{{range .Mounts}}}}{{{{if eq .Type "volume"}}}}{{{{.Name}}}} {{{{end}}}}{{{{end}}}}' $n)"; done
echo '#FREE'; df -B1 --output=avail {q(H)} | tail -1""", sudo=True, timeout=40)
        lst, _, rest = r.out.partition("#EST")
        est, _, rest = rest.partition("#VOL")
        vol, _, free = rest.partition("#FREE")
        files = []
        for ln in lst.splitlines():
            p = ln.split()
            if len(p) == 3:
                name = p[2].rsplit("/", 1)[-1]
                if NAME_RX.match(name):
                    meta = (store.get("backups") or {}).get(name, {})
                    files.append({"name": name, "size": int(p[0]), "at": int(p[1]), **meta})
        files.sort(key=lambda f: -f["at"])
        e = [int(x) for x in est.split() if x.isdigit()] + [0, 0, 0]
        vols = {}
        for ln in vol.splitlines():
            p = ln.split()
            if p:
                vols[p[0]] = p[1:]
        cfg = store.get("backup_cfg") or {"sets": ["containers", "system"], "keep": 4, "schedule": {"on": False, "day": 6, "time": "02:00"}}
        return json_response({"files": files, "dir": BD, "estimate": {"containers": e[0], "system": e[1], "home": e[2]},
                              "volumes": vols, "free": int(free.strip() or 0), "config": cfg, "sets": {k: v["label"] for k, v in BACKUP_SETS.items()},
                              "last": files[0] if files else None, "running": bool(jobs.running("backup"))})

    @app.route("POST", "/api/backup/config")
    async def backup_cfg(req):
        b = await req.json()
        sets = [s for s in b.get("sets", []) if s in BACKUP_SETS]
        keep = int(b.get("keep", 4))
        sch = b.get("schedule") or {}
        if not sets or not 1 <= keep <= 30:
            raise HTTPError(400, "Pick at least one thing to back up and keep 1 to 30 backups")
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(sch.get("time", "02:00"))) or int(sch.get("day", 6)) not in range(-1, 7):
            raise HTTPError(400, "Bad schedule")
        cfg = {"sets": sets, "keep": keep, "schedule": {"on": bool(sch.get("on")), "day": int(sch.get("day", 6)), "time": sch.get("time", "02:00")}}
        store.put("backup_cfg", cfg)
        return json_response({"ok": True, "config": cfg})

    @app.route("POST", "/api/backup/run")
    async def run_backup(req):
        b = await req.json()
        job = start_backup(b.get("sets"))
        return json_response({"job": job.id})

    @app.route("POST", "/api/backup/delete")
    async def bdelete(req):
        U, H, BD = await _paths()
        b = await req.json()
        name = str(b.get("name", ""))
        if not NAME_RX.match(name):
            raise HTTPError(400, "Bad backup name")
        await host.run(f"rm -f {BD}/{name}", sudo=True, timeout=20, check=True, what="Delete backup")
        return json_response({"ok": True})

    @app.route("GET", "/api/backup/contents")
    async def contents(req):
        U, H, BD = await _paths()
        name = req.query.get("name", "")
        if not NAME_RX.match(name):
            raise HTTPError(400, "Bad backup name")
        r = await host.run(f"tar -tzf {BD}/{name} 2>/dev/null | awk -F/ '{{p=$1; if (NF>1 && $2!=\"\") p=p\"/\"$2; if (NF>2 && $3!=\"\") p=p\"/\"$3; print p}}' | sort | uniq -c | sort -k2",
                           sudo=True, timeout=120)
        items = []
        for ln in r.out.splitlines():
            c, _, path = ln.strip().partition(" ")
            if path:
                items.append({"path": path, "files": int(c)})
        return json_response({"items": items})

    @app.route("POST", "/api/backup/restore")
    async def restore(req):
        U, H, BD = await _paths()
        b = await req.json()
        name = str(b.get("name", ""))
        paths = [str(p) for p in b.get("paths") or []]
        to = b.get("to", "folder")
        if not NAME_RX.match(name) or not paths:
            raise HTTPError(400, "Pick a backup and what to restore")
        for p in paths:
            if p.startswith("/") or ".." in p.split("/") or not re.fullmatch(r"[A-Za-z0-9_.@+\-/ ]{1,300}", p):
                raise HTTPError(400, f"Bad path: {p}")
        dest = "/" if to == "original" else f"{H}/restored-{dt.datetime.now():%Y%m%d-%H%M%S}"

        async def run(job):
            job.log(f"Restoring {len(paths)} item(s) from {name} to {dest}")
            r = await host.run(f"mkdir -p {q(dest)} && tar -xzpvf {BD}/{name} -C {q(dest)} -- {' '.join(q(p) for p in paths)} 2>&1 | tail -200"
                               + (f" && chown -R {q(U)}: {q(dest)}" if to != "original" else ""), sudo=True, timeout=1800)
            for ln in r.out.splitlines()[-200:]:
                job.log(ln)
            if not r.ok:
                raise RuntimeError("tar reported a problem; see the output")
            return {"dest": dest}
        job = jobs.start("restore", "Restore From Backup", run)
        return json_response({"job": job.id, "dest": dest})

    @app.route("GET", "/api/backup/download")
    async def download(req):
        U, H, BD = await _paths()
        name = req.query.get("name", "")
        if not NAME_RX.match(name):
            raise HTTPError(400, "Bad backup name")

        async def gen():
            p = await host.process(f"cat {BD}/{name}", sudo=True)
            try:
                while True:
                    chunk = await p.read(262144)
                    if not chunk:
                        break
                    yield chunk
            finally:
                p.close()
        return Stream(gen(), "application/gzip", name)


def start_backup(sets=None):
    cfg = store.get("backup_cfg") or {"sets": ["containers", "system"], "keep": 4}
    sets = [s for s in (sets or cfg["sets"]) if s in BACKUP_SETS] or ["system"]
    keep = int(cfg.get("keep", 4))

    async def run(job):
        U, H, BD = await _paths()
        name = f"pi-pilot-{dt.datetime.now():%Y%m%d-%H%M%S}.tar.gz"
        paths = [H.lstrip("/") if p == "~" else p for s in sets for p in BACKUP_SETS[s]["paths"]]
        job.log("Backing up: " + ", ".join(BACKUP_SETS[s]["label"] for s in sets))
        job.set(stage="Packing", file=name)
        exist = (await host.run(" ; ".join(f"[ -e /{p} ] && echo {q(p)}" for p in paths), sudo=True, timeout=15)).out.split()
        cmd = (f"mkdir -p {BD} && chown {q(U)}: {BD} && chmod 700 {BD} && "
               f"tar -czpf {BD}/{name}.part --ignore-failed-read --warning=no-file-changed --exclude={q(H.lstrip('/') + '/pi-pilot-backups')} "
               f"--exclude={q(H.lstrip('/') + '/.cache')} --exclude='*.sock' -C / {' '.join(q(p) for p in exist)}; rc=$?; "
               f"[ $rc -le 1 ] && mv {BD}/{name}.part {BD}/{name} && chown {q(U)}: {BD}/{name} && chmod 600 {BD}/{name}; "
               f"echo rc=$rc; stat -c %s {BD}/{name} 2>/dev/null")
        p = await host.process(cmd, sudo=True)
        job.cancel_hook = p.close
        t0 = time.monotonic()
        out = []
        try:
            reader = asyncio.ensure_future(_collect(p, out))
            while not reader.done():
                await asyncio.sleep(2)
                s = await host.run(f"stat -c %s {BD}/{name}.part 2>/dev/null || stat -c %s {BD}/{name} 2>/dev/null", sudo=True, timeout=10)
                if s.out.strip().isdigit():
                    job.set(stage="Packing", bytes=int(s.out.strip()), secs=round(time.monotonic() - t0))
            await reader
        finally:
            p.close()
        rc = next((int(x[3:]) for x in out if x.startswith("rc=")), 2)
        size = next((int(x) for x in out if x.isdigit()), 0)
        if rc > 1 or not size:
            await host.run(f"rm -f {BD}/{name}.part", sudo=True, timeout=10)
            raise RuntimeError("tar failed: " + " ".join(out[-5:]))
        meta = store.get("backups") or {}
        meta[name] = {"sets": sets, "labels": [BACKUP_SETS[s]["label"] for s in sets]}
        # keep the newest N
        ls = await host.run(f"ls -1t {BD}/pi-pilot-*.tar.gz 2>/dev/null", timeout=10)
        old = [x.rsplit("/", 1)[-1] for x in ls.out.split()][keep:]
        old = [o for o in old if NAME_RX.match(o)]
        if old:
            await host.run("rm -f " + " ".join(f"{BD}/{o}" for o in old), sudo=True, timeout=20)
            job.log(f"Removed {len(old)} older backup(s) to keep the last {keep}")
            for o in old:
                meta.pop(o, None)
        store.put("backups", meta)
        job.log(f"Saved {name} ({size / 1e6:.1f} MB) in {round(time.monotonic() - t0)} s")
        return {"name": name, "size": size}
    return jobs.start("backup", "Back Up Now", run)


async def _collect(p, out):
    async for ln in p.lines():
        out.append(ln.strip())


async def backup_scheduler():
    """Runs scheduled backups. Checked every minute."""
    while True:
        await asyncio.sleep(60)
        try:
            cfg = store.get("backup_cfg") or {}
            sch = cfg.get("schedule") or {}
            if not sch.get("on"):
                continue
            now = await sclock.now()
            if now is None:
                continue
            # the page counts days from Sunday (0), Python from Monday (0)
            if now.strftime("%H:%M") != sch.get("time") or (sch.get("day", -1) != -1 and (now.weekday() + 1) % 7 != sch.get("day")):
                continue
            stamp = now.strftime("%Y%m%d%H%M")
            if store.get("backup_last_sched") == stamp:
                continue
            store.put("backup_last_sched", stamp)
            start_backup()
        except Exception:  # noqa: BLE001
            pass
