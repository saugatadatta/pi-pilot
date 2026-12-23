"""Containers: list, actions, logs, image pulls with real byte progress
(Docker Engine API over the socket, via curl on the Pi), clean-up, networks."""
import urllib.parse
import asyncio
import json
import re
import time

import imgcheck
from ctx import current
from host import host, q, HostError, mask_cmd, with_arg
from jobs import jobs
from web import HTTPError, SSE, Stream, json_response

NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}\Z")
SHELLS = ["/bin/bash", "/bin/sh", "/bin/ash", "/bin/zsh", "/busybox/sh"]
SECRET_RX = re.compile(r"(pass|secret|token|key|auth|credential|cookie|pwd|server_user|smtp_user|_user$|username|api_id|access)", re.I)


async def inspect_all():
    r = await host.run("ids=$(docker ps -aq); [ -n \"$ids\" ] && docker inspect $ids || echo '[]'", timeout=40,
                       what="Reading the containers")
    if not r.ok:
        raise HTTPError(502, "Docker isn't answering: " + (r.err or r.out).strip()[:200])
    try:
        return json.loads(r.out or "[]")
    except ValueError as e:
        raise HTTPError(502, "Couldn't read docker inspect") from e


# Only what the container list shows, as one JSON line per container: about a tenth of `docker inspect`, which
# matters on a slow link (the list refreshes every 10 s). Environment values never leave the server: just how
# many there are, and Watchtower's schedule.
SLIM_FMT = (
    '{"Id":{{json .Id}},"Name":{{json .Name}},"Image":{{json .Image}},"Created":{{json .Created}},"RestartCount":{{.RestartCount}},'
    '"State":{"Status":{{json .State.Status}},"StartedAt":{{json .State.StartedAt}},"FinishedAt":{{json .State.FinishedAt}},'
    '"ExitCode":{{.State.ExitCode}},"Health":{{with index .State "Health"}}{"Status":{{json .Status}}}{{else}}null{{end}}},'
    '"Config":{"Image":{{json .Config.Image}},"Cmd":{{json .Config.Cmd}},"EnvN":{{len .Config.Env}},'
    '"Wt":[{{range .Config.Env}}{{if eq (printf "%.20s" .) "WATCHTOWER_SCHEDULE="}}{{json .}},{{end}}{{end}}""],'
    '"Labels":{"com.docker.compose.project":{{json (index .Config.Labels "com.docker.compose.project")}},'
    '"com.docker.compose.service":{{json (index .Config.Labels "com.docker.compose.service")}},'
    '"com.docker.compose.project.working_dir":{{json (index .Config.Labels "com.docker.compose.project.working_dir")}},'
    '"io.pi-pilot.stack":{{json (index .Config.Labels "io.pi-pilot.stack")}}}},'
    '"HostConfig":{"RestartPolicy":{{json .HostConfig.RestartPolicy}},"NetworkMode":{{json .HostConfig.NetworkMode}},'
    '"Memory":{{.HostConfig.Memory}},"NanoCpus":{{.HostConfig.NanoCpus}},"LogConfig":{{json .HostConfig.LogConfig}}},'
    '"NetworkSettings":{"Ports":{{json .NetworkSettings.Ports}},"Networks":{ {{range $k, $v := .NetworkSettings.Networks}}'
    '{{json $k}}:{"IPAddress":{{json $v.IPAddress}}},{{end}}"":{}}},"MountsN":{{len .Mounts}}}')


def _from_slim(d):
    """Shape one slim line like `docker inspect` output, so summarize() reads both."""
    cfg = d["Config"]
    wt = [e for e in cfg.pop("Wt", []) if e]
    cfg["Env"] = wt + ["-"] * max(0, cfg.pop("EnvN", 0) - len(wt))
    cfg["Labels"] = {k: v for k, v in (cfg.get("Labels") or {}).items() if v}
    nets = d["NetworkSettings"].get("Networks") or {}
    nets.pop("", None)
    d["Mounts"] = [None] * d.pop("MountsN", 0)
    return d


async def list_containers():
    """The Docker version and every container, slimmed, in one SSH command."""
    r = await host.run("docker version --format '{{.Server.Version}}' 2>/dev/null; echo ---; "
                       f"ids=$(docker ps -aq); [ -z \"$ids\" ] || docker inspect -f {q(SLIM_FMT)} $ids", timeout=40,
                       what="Reading the container list")
    ver, _, out = r.out.partition("---\n")
    if not r.ok and not out.strip():
        raise HTTPError(502, "Docker isn't answering: " + (r.err or r.out).strip()[:200])
    data = []
    for ln in out.splitlines():
        if ln.strip():
            try:
                data.append(_from_slim(json.loads(ln)))
            except (ValueError, KeyError) as e:
                raise HTTPError(502, "Couldn't read the container list") from e
    return ver.strip(), data


def _scope(ip):
    """Who can reach a port bound to this address: everyone, only the server itself, or one of its addresses."""
    ip = ip.strip("[]").split("%", 1)[0]
    if ip in ("", "0.0.0.0", "::", "*"):
        return {"scope": "all", "ip": ""}
    if ip.startswith("127.") or ip == "::1":
        return {"scope": "local", "ip": ip}
    return {"scope": "addr", "ip": ip}


# Host-network containers publish nothing: their ports are whatever their processes listen on. `ss` names the
# process of each listening socket and /proc/<pid>/cgroup names its container. Kept for 15 s per server.
_LISTEN = {}
_LISTEN_SH = ('ss -tulnpH 2>/dev/null; echo ===; echo "range $(cat /proc/sys/net/ipv4/ip_local_port_range 2>/dev/null)"; for p in $(ss -tulnpH 2>/dev/null | grep -o "pid=[0-9]*" | cut -d= -f2 | sort -u); do '
              'echo "$p $(grep -o "[0-9a-f]\\{64\\}" /proc/$p/cgroup 2>/dev/null | head -1)"; done')


async def host_listen():
    key = id(current())
    t, m = _LISTEN.get(key, (0, None))
    if m is not None and time.monotonic() - t < 15:
        return m
    m = {}
    try:
        r = await host.run(_LISTEN_SH, sudo=True, timeout=15)
        socks, _, pids = r.out.partition("===\n")
        owner, lo, hi = {}, 32768, 60999
        for ln in pids.splitlines():
            f = ln.split()
            if len(f) == 3 and f[0] == "range" and f[1].isdigit() and f[2].isdigit():
                lo, hi = int(f[1]), int(f[2])
            elif len(f) == 2:
                owner[f[0]] = f[1]
        for ln in socks.splitlines():
            f = ln.split()
            if len(f) < 6 or f[0] not in ("tcp", "udp"):
                continue
            addr, _, port = f[4].rpartition(":")
            if not port.isdigit():
                continue
            pids = set(re.findall(r"pid=(\d+)", ln))
            # UDP has no "listening": an app's socket on a random port, or one tied to a peer, is it talking out.
            # A kernel socket (no process) on such a port is still a real service, WireGuard's for one.
            if f[0] == "udp" and (not f[5].endswith(":*") or (pids and lo <= int(port) <= hi)):
                continue
            if not pids:   # a kernel socket (WireGuard, for one): no process owns it
                m.setdefault("", []).append({"host": int(port), "container": f"{port}/{f[0]}", **_scope(addr)})
            for pid in pids:
                cid = owner.get(pid)
                if cid:
                    m.setdefault(cid, []).append({"host": int(port), "container": f"{port}/{f[0]}", **_scope(addr)})
        free = m.pop("", [])
        if free:
            # Kernel sockets nobody owns (WireGuard's): credit a host-network container that names the port, in
            # its image's exposed ports or in a setting named for a port (WG_PORT, PORT, LISTEN_PORT=51820). Any other setting
            # that happens to hold the number (PUID=1000) never counts. Matched on the server, so only the
            # container id, the setting's name and the port come back, never other settings.
            nums = "|".join(sorted({str(p["host"]) for p in free}))
            r2 = await host.run(
                f"for i in $(docker ps -q --no-trunc --filter network=host); do docker inspect -f "
                f"'{{{{json .Config.ExposedPorts}}}}{{{{range .Config.Env}}}}{{{{println}}}}{{{{.}}}}{{{{end}}}}' $i | "
                f"grep -oE '\"({nums})/(tcp|udp)\"|^([A-Za-z0-9]+_)*[Pp][Oo][Rr][Tt][Ss]?(_[A-Za-z0-9_]*)?=({nums})$' | sed \"s/^/$i /\"; done", timeout=15)
            for ln in r2.out.splitlines():
                cid, _, hit = ln.partition(" ")
                num = hit.rpartition("=")[2] if "=" in hit else hit.strip('"').split("/")[0]
                proto = "tcp" if "/tcp" in hit else "udp" if "/udp" in hit else ""
                for p in free:
                    if str(p["host"]) == num and (not proto or p["container"].endswith(proto)):
                        m.setdefault(cid, []).append(p)
    except Exception:   # no sudo, or ss missing: the ports just stay unknown
        m = {}
    _LISTEN[key] = (time.monotonic(), m)
    return m


def summarize(c):
    st = c.get("State", {})
    cfg = c.get("Config", {})
    hc = c.get("HostConfig", {})
    nets = c.get("NetworkSettings", {}).get("Networks", {}) or {}
    ports = []
    for cport, binds in (c.get("NetworkSettings", {}).get("Ports") or {}).items():
        for bnd in binds or []:
            if str(bnd.get("HostPort") or "").isdigit():
                ip = bnd.get("HostIp") or ""
                ports.append({"host": int(bnd["HostPort"]), "container": cport, **_scope(ip)})
    seen, uniq = set(), []
    for p in ports:   # one per port, protocol and address: 53/tcp and 53/udp are both kept, 0.0.0.0 and :: are one
        k = (p["host"], p["container"].rsplit("/", 1)[-1] if "/" in p["container"] else "tcp", p["scope"], p["ip"])
        if k not in seen:
            seen.add(k); uniq.append(p)
    health = (st.get("Health") or {}).get("Status")
    rp = hc.get("RestartPolicy", {}) or {}
    labels = cfg.get("Labels") or {}
    return {
        "id": c["Id"], "name": c["Name"].lstrip("/"), "image": cfg.get("Image", ""), "image_id": c.get("Image", ""),
        "state": st.get("Status", ""), "health": health, "restarts": c.get("RestartCount", 0),
        "started": st.get("StartedAt"), "finished": st.get("FinishedAt"), "exit": st.get("ExitCode"),
        "created": c.get("Created"), "policy": rp.get("Name") or "no",
        "networks": {k: v.get("IPAddress") or "" for k, v in nets.items()}, "netmode": hc.get("NetworkMode", ""),
        "ports": sorted(uniq, key=lambda p: p["host"]), "mounts": len(c.get("Mounts") or []),
        "env": len(cfg.get("Env") or []), "mem_limit": hc.get("Memory", 0), "cpus": (hc.get("NanoCpus") or 0) / 1e9,
        "log": (hc.get("LogConfig") or {}).get("Type", ""), "log_opts": (hc.get("LogConfig") or {}).get("Config") or {},
        "compose": labels.get("com.docker.compose.project"), "service": labels.get("com.docker.compose.service"),
        "stack_dir": labels.get("com.docker.compose.project.working_dir") or "", "stack_pp": "io.pi-pilot.stack" in labels,
        "cmd": mask_cmd(" ".join(cfg.get("Cmd") or [])), "watchtower_schedule": next((e.split("=", 1)[1] for e in cfg.get("Env") or [] if e.startswith("WATCHTOWER_SCHEDULE=")), None),
    }


async def check_name(name):
    if not NAME_RX.match(name):
        raise HTTPError(400, "Bad container name")
    r = await host.run("docker ps -a --format '{{.Names}}'", timeout=15)
    if name not in r.out.split():
        raise HTTPError(404, f"No container called {name}")


def _hb(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024


async def pull_one(job, it, items):
    """Pull one image through the Docker API, keeping it["total"/"dl"/"ex"/"speed"/"stage"] current in job.items."""
    ref = it["image"]
    repo, tag = (ref.rsplit(":", 1) if ":" in ref.split("/")[-1] else (ref, "latest"))
    it["stage"] = "check"
    job.set(items=items)
    url = "http://localhost/v1.41/images/create?" + urllib.parse.urlencode({"fromImage": repo, "tag": tag})
    proc = await host.process(f"curl -sS -N --unix-socket /var/run/docker.sock -X POST {q(url)}")
    layers = {}
    unpack_logged = False
    last_t, last_b = time.monotonic(), 0
    status_line = ""
    try:
        async for ln in proc.lines():
            try:
                ev = json.loads(ln)
            except ValueError:
                continue
            if ev.get("error"):
                raise HostError(ev["error"])
            lid, st, pd = ev.get("id"), ev.get("status", ""), ev.get("progressDetail") or {}
            if st.startswith("Status:") or st.startswith("Digest:"):
                status_line = st if st.startswith("Status:") else status_line
                job.log(f"{ref}: {st}")
                continue
            if not lid or lid == tag:
                continue
            # Only real layers count. Docker also reports internal pieces (config, index) as "Download complete";
            # they never get a size and would hold the bar at "downloading" forever.
            if st in ("Pulling fs layer", "Waiting", "Downloading", "Extracting", "Already exists"):
                L = layers.setdefault(lid, {"total": 0, "dl": 0, "ex": 0, "got": False, "done": False, "layer": False})
                # real layers announce themselves; other downloads (index, attestations) are fetched but never unpacked
                if st != "Downloading":
                    L["layer"] = True
            else:
                L = layers.get(lid)
                if L is None:
                    continue
            if st == "Downloading" and pd.get("total"):
                L["total"], L["dl"] = pd["total"], pd.get("current", 0)
                if it["stage"] != "ex":
                    it["stage"] = "dl"
            elif st in ("Download complete", "Verifying Checksum"):
                L["dl"], L["got"] = L["total"], True
            elif st == "Extracting":
                L["got"], L["dl"] = True, L["total"]
                it["stage"] = "ex"
                if pd.get("units") == "s":
                    # containerd image store: no byte count while unpacking, so time each layer here
                    L.setdefault("t0", time.monotonic())
                    it["ex_layer"], it["ex_size"] = lid, L["total"]
                    it["ex_secs"] = int(time.monotonic() - L["t0"])
                elif pd.get("total"):
                    L["total"] = L["total"] or pd["total"]
                    L["ex"] = pd.get("current", 0)
            elif st == "Pull complete":
                L["dl"] = L["ex"] = L["total"]
                L["got"] = L["done"] = True
                n = sum(1 for x in layers.values() if x["layer"])
                k = sum(1 for x in layers.values() if x["layer"] and x["done"])
                if it.get("ex_layer") == lid:
                    it["ex_secs"], it["ex_size"] = 0, 0
                job.log(f"{ref}: unpacked layer {k} of {n}" + (f" ({_hb(L['total'])})" if L["total"] else ""))
            elif st == "Already exists":
                layers.pop(lid, None)
            it["total"] = sum(x["total"] for x in layers.values())
            it["dl"] = sum(x["dl"] for x in layers.values())
            it["ex"] = sum(x["ex"] for x in layers.values())
            it["lt"] = sum(1 for x in layers.values() if x["layer"])
            it["ld"] = sum(1 for x in layers.values() if x["layer"] and x["done"])
            # everything is downloaded: Docker is unpacking now (it may not report that, or queue it)
            if it["stage"] in ("dl", "ex") and not unpack_logged and layers and all(x["got"] or (x["total"] and x["dl"] >= x["total"]) for x in layers.values()):
                it["stage"], unpack_logged = "ex", True
                job.log(f"{ref}: downloaded {_hb(it['total'])}, unpacking {it['lt']} layer{'s' if it['lt'] != 1 else ''}")
            now = time.monotonic()
            if now - last_t >= 0.5:
                moved = (it["ex"] if it["stage"] == "ex" else it["dl"])
                it["speed"] = max(0.0, (moved - last_b) / (now - last_t))
                last_t, last_b = now, moved
                job.set(items=items)
        await proc.wait()
    finally:
        proc.close()
    it["fresh"] = "Downloaded newer image" in status_line
    it["stage"] = "done" if it["fresh"] else "same"
    it["dl"] = it["ex"] = it["total"]
    job.log(f"{ref}: {'newer image downloaded' if it['fresh'] else 'already up to date'}")
    job.set(items=items)


_UNITS = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12, "kB": 1e3}


def _bytes(s):
    m = re.match(r"\s*([\d.]+)\s*([kKMGT]?B)", s or "")
    return float(m.group(1)) * _UNITS.get(m.group(2), _UNITS.get(m.group(2).upper(), 1)) if m else 0.0


def _human(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1000
    return f"{n:.1f} TB"


async def _disk_free():
    """Free bytes on the disk holding Docker's data: instant, unlike `docker system df`."""
    r = await host.run("df -PB1 \"$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)\" | awk 'NR==2{print $4}'",
                       timeout=20, what="Reading free space")
    try:
        return float(r.out.strip())
    except ValueError:
        return None


BUILTIN_NETS = {"bridge", "host", "none", "docker_gwbridge", "ingress"}
ANON_VOL_RX = re.compile(r"^[0-9a-f]{64}\Z")


async def unused_all(measure=False):
    """What no container uses, running or stopped: images, networks and volumes.
    Networks and volumes named in a saved Pi Pilot deployment (~/pi-pilot/stacks) are marked kept: its next
    deploy would need them. With measure, also Docker's figure for the space images give back, and each unused
    volume's size (both capped in time: on a slow disk they can take a long while)."""
    df = "; echo ===D; timeout 20 docker system df --format '{{json .}}' 2>/dev/null" if measure else ""
    r = await host.run(
        "echo ===C; docker ps -aq | xargs -r docker inspect -f "
        "'{{.Image}}|{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}|{{range .Mounts}}{{if eq .Type \"volume\"}}{{.Name}} {{end}}{{end}}'; "
        "echo ===I; docker images --no-trunc --format '{{.ID}}\t{{.Repository}}:{{.Tag}}\t{{.Size}}\t{{.CreatedSince}}'; "
        "echo ===N; ids=$(docker network ls -q); [ -n \"$ids\" ] && docker network inspect $ids || echo '[]'; "
        "echo ===V; vs=$(docker volume ls -q); [ -n \"$vs\" ] && docker volume inspect $vs || echo '[]'; "
        "echo ===S; for f in \"$HOME\"/pi-pilot/stacks/*/docker-compose.yml; do [ -f \"$f\" ] || continue; "
        "echo \"@@ $(basename \"$(dirname \"$f\")\")\"; head -c 200000 \"$f\"; echo; done" + df,
        timeout=90, what="Scanning Docker")
    sec, cur = {}, None
    for ln in r.out.split("\n"):
        if ln.startswith("===") and len(ln) == 4:
            cur = ln[3]; sec[cur] = []
        elif cur:
            sec[cur].append(ln)
    if "I" not in sec or "V" not in sec:
        raise HTTPError(502, "Docker isn't answering: " + (r.err or r.out).strip()[:200])
    used_img, used_net, used_vol = set(), set(), set()
    for ln in sec.get("C", []):
        p = (ln.split("|") + ["", "", ""])[:3]
        if p[0]:
            used_img.add(p[0])
        used_net.update(p[1].split()); used_vol.update(p[2].split())
    # saved deployments: name -> compose text, to tell which networks and volumes a later deploy needs
    stacks, name = {}, None
    for ln in sec.get("S", []):
        if ln.startswith("@@ "):
            name = ln[3:].strip(); stacks[name] = []
        elif name:
            stacks[name].append(ln)
    stacks = {k: "\n".join(v) for k, v in stacks.items()}

    def kept_by(obj_name, labels):
        proj = (labels or {}).get("com.docker.compose.project")
        if proj and proj in stacks:
            return proj
        for st, text in stacks.items():
            if re.search(r"(?<![\w.-])" + re.escape(obj_name) + r"(?![\w.-])", text):
                return st
        return None

    images, total_img = {}, set()
    for ln in sec["I"]:
        iid, ref, size, age = (ln.split("\t") + ["", "", "", ""])[:4]
        if not iid:
            continue
        total_img.add(iid)
        if iid not in used_img:
            t = images.setdefault(iid, {"refs": [], "size": size, "age": age})
            if ref and "<none>" not in ref:
                t["refs"].append(ref)

    def js(lines):
        try:
            return json.loads("\n".join(lines) or "[]")
        except ValueError:
            return []
    nets, total_net = [], 0
    for n in js(sec.get("N", [])):
        nm = n.get("Name") or ""
        if nm in BUILTIN_NETS or n.get("Ingress") or n.get("Scope") == "swarm":
            continue
        total_net += 1
        if nm in used_net or (n.get("Containers") or {}):
            continue
        cfg = ((n.get("IPAM") or {}).get("Config") or [{}])
        labels = n.get("Labels") or {}
        proj = labels.get("com.docker.compose.project")
        # a compose network is made again by its compose file; any other network named in a saved deployment isn't
        keep = None if proj else kept_by(nm, labels)
        nets.append({"name": nm, "driver": n.get("Driver") or "", "subnet": (cfg[0] or {}).get("Subnet") or "",
                     "project": proj or "", "kept": keep or ""})
    vols, total_vol = [], 0
    for v in js(sec.get("V", [])):
        nm = v.get("Name") or ""
        total_vol += 1
        if not nm or nm in used_vol:
            continue
        labels = v.get("Labels") or {}
        vols.append({"name": nm, "anon": bool(ANON_VOL_RX.match(nm)) or "com.docker.volume.anonymous" in labels,
                     "project": labels.get("com.docker.compose.project") or "", "created": (v.get("CreatedAt") or "")[:10],
                     "kept": kept_by(nm, labels) or "", "mount": v.get("Mountpoint") or "", "driver": v.get("Driver") or ""})
    reclaim = None
    for ln in sec.get("D", []):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if d.get("Type") == "Images":
            reclaim = d.get("Reclaimable")
    if measure and vols:
        local = [x for x in vols if x["driver"] == "local" and x["mount"].startswith("/")]
        if local:
            try:
                rr = await host.run("timeout 20 du -sk -- " + " ".join(q(x["mount"]) for x in local) + " 2>/dev/null",
                                    sudo=True, timeout=30, what="Measuring volumes")
                sizes = {}
                for ln in rr.out.splitlines():
                    k, _, path = ln.partition("\t")
                    if k.isdigit():
                        sizes[path] = int(k) * 1024
                for x in local:
                    if x["mount"] in sizes:
                        x["bytes"] = sizes[x["mount"]]
            except HostError:
                pass       # sizes are a nicety: the list works without them
    return {"images": images, "img_total": len(total_img), "img_reclaim": reclaim,
            "networks": nets, "net_total": total_net, "volumes": vols, "vol_total": total_vol}


def _cleanup_job(pick):
    """A background job removing what was ticked, re-checked against a fresh scan first: anything put back into
    use since the popup was opened, or kept for a saved deployment, is left alone."""
    async def run(job):
        job.set(stage="Checking again", done=0, total=0)
        u = await unused_all()
        imgs = [(k, t) for k, t in u["images"].items() if k in pick["images"]]
        nets = [x for x in u["networks"] if x["name"] in pick["networks"] and not x["kept"]]
        vols = [x for x in u["volumes"] if x["name"] in pick["volumes"] and not x["kept"]]
        skipped = len(pick["images"]) + len(pick["networks"]) + len(pick["volumes"]) - len(imgs) - len(nets) - len(vols)
        n = len(imgs) + len(nets) + len(vols)
        if skipped:
            job.log(f"{skipped} item{'s' if skipped != 1 else ''} left alone: in use again, or needed by a saved deployment.")
        if not n:
            job.set(stage="Nothing to remove", done=0, total=0)
            return {"removed": 0, "failed": 0, "freed": "0 B"}
        before = await _disk_free()
        i, removed, failed = 0, 0, 0

        async def rm(kind, label, cmd, size=""):
            nonlocal i, removed, failed
            i += 1
            job.set(stage=f"Removing {i} of {n}: {label}", done=i - 1, total=n)
            t0 = time.monotonic()
            rr = await host.run(cmd + " 2>&1", timeout=900, what=f"Removing {label}")
            took = time.monotonic() - t0
            extra = f" ({size})" if size else ""
            if rr.ok:
                removed += 1
                job.log(f"Removed {kind} {label}{extra}" + (f" in {took:.0f} s" if took >= 2 else ""))
            else:
                failed += 1
                msg = (rr.out or rr.err).strip()
                job.log(f"Kept {kind} {label}: {msg.splitlines()[-1][:200] if msg else 'docker said no'}")

        for iid, t in imgs:
            # by name when it has names (an image with two names can't be removed by its ID without forcing), else by ID
            await rm("image", ", ".join(t["refs"]) or f"untagged {iid.split(':')[-1][:12]}",
                     "docker rmi " + (" ".join(q(x) for x in t["refs"]) or q(iid)), t["size"])
        for x in nets:
            await rm("network", x["name"], "docker network rm " + q(x["name"]))
        for x in vols:
            await rm("volume", x["name"] if not x["anon"] else x["name"][:12] + "… (no name)", "docker volume rm " + q(x["name"]),
                     _human(x["bytes"]) if "bytes" in x else "")
        job.set(stage="Tidying up", done=n, total=n)
        if imgs and len(imgs) == len(u["images"]):     # every unused image was ticked: dangling layers can go too
            await host.run("docker image prune -f >/dev/null 2>&1", timeout=300)
        after = await _disk_free()
        freed = max(0.0, after - before) if before is not None and after is not None else 0.0
        summary = f"Removed {removed} of {n} item{'s' if n != 1 else ''}, freed {_human(freed)}" + (f"; {failed} kept" if failed else "")
        job.log(summary)
        job.set(stage=summary, done=n, total=n)
        return {"removed": removed, "failed": failed, "freed": _human(freed)}
    return run


def register(app):
    @app.route("GET", "/api/containers")
    async def containers(req):
        # One command: the Docker version and every container. `docker system df` used to run here too; it adds
        # seconds on a slow disk or link and nothing showed it.
        ver, data = await list_containers()
        out = [summarize(c) for c in data]
        if any(c["netmode"] == "host" and c["state"] == "running" for c in out):
            lp = await host_listen()
            for c in out:
                if c["netmode"] == "host":
                    seen, ports = set(), []
                    for p in lp.get(c["id"], []):
                        k = (p["host"], p["container"], p["scope"], p["ip"])
                        if k not in seen:
                            seen.add(k); ports.append(p)
                    c["ports"], c["ports_live"] = sorted(ports, key=lambda p: (p["host"], p["container"])), True
        if req.role != "admin":   # Read Only users don't see the server's own addresses
            for c in out:
                for p in c["ports"]:
                    if p["scope"] == "addr":
                        p["ip"] = ""
        return json_response({"version": ver, "containers": out})

    @app.route("GET", "/api/containers/{name}/inspect")
    async def inspect(req):
        name = req.params["name"]
        await check_name(name)
        r = await host.run(f"docker inspect {q(name)}", timeout=15, check=True)
        d = json.loads(r.out)[0]
        cfg = d.setdefault("Config", {})
        env = cfg.get("Env") or []
        # Read Only users see variable names only; admins see values except ones whose name looks secret
        ro = req.role != "admin"
        cfg["Env"] = [e.split("=", 1)[0] + "=••••••" if ro or SECRET_RX.search(e.split("=", 1)[0]) else e for e in env]
        # command lines can carry tokens (cloudflared --token …): mask them like everywhere else
        for k in ("Cmd", "Entrypoint"):
            if isinstance(cfg.get(k), list):
                cfg[k] = mask_cmd(" ".join(cfg[k])).split(" ")
        if isinstance(d.get("Args"), list):
            d["Args"] = mask_cmd(" ".join(d["Args"])).split(" ")
        if isinstance(cfg.get("Labels"), dict):
            cfg["Labels"] = {k: "••••••" if SECRET_RX.search(k.rsplit(".", 1)[-1]) else v for k, v in cfg["Labels"].items()}
        return json_response(d)

    @app.route("GET", "/api/containers/{name}/shells")
    async def shells(req):
        """Which shells exist inside the container. Checked through the Docker API's file
        stat, so it works even in images with no shell or tools at all."""
        name = req.params["name"]
        await check_name(name)
        paths = " ".join(SHELLS)
        r = await host.run(
            f"for p in {paths}; do printf '%s %s\\n' \"$p\" \"$(curl -s -o /dev/null -w '%{{http_code}}' -I "
            f"--unix-socket /var/run/docker.sock \"http://localhost/containers/{name}/archive?path=$p\")\"; done; "
            f"echo ---; docker inspect -f '{{{{.State.Running}}}} {{{{.Config.User}}}}' {q(name)}", timeout=20)
        found, _, info = r.out.partition("---")
        codes = dict(ln.split() for ln in found.strip().splitlines() if len(ln.split()) == 2)
        running, _, user = info.strip().partition(" ")
        return json_response({"shells": [{"path": p, "found": codes.get(p) == "200"} for p in SHELLS],
                              "running": running == "true", "user": user.strip()})

    @app.route("GET", "/api/containers/{name}/stats")
    async def stats(req):
        name = req.params["name"]
        await check_name(name)
        r = await host.run(f"docker stats --no-stream --format '{{{{json .}}}}' {q(name)}", timeout=20, check=True)
        return json_response(json.loads(r.out.strip().splitlines()[-1]))

    @app.route("POST", "/api/containers/{name}/{act}")
    async def act(req):
        name, act_ = req.params["name"], req.params["act"]
        await check_name(name)
        if name == "pi-pilot" and act_ in ("stop", "pause", "remove"):
            raise HTTPError(403, "That would switch Pi Pilot itself off")
        cmds = {"start": "docker start", "stop": "docker stop", "restart": "docker restart", "pause": "docker pause",
                "unpause": "docker unpause", "remove": "docker rm -f"}
        if act_ in cmds:
            r = await host.run(f"{cmds[act_]} {q(name)}", timeout=90)
            if not r.ok:
                raise HTTPError(400, (r.err or r.out).strip())
            return json_response({"ok": True})
        if act_ == "recreate":
            if jobs.running("prune"):
                raise HTTPError(409, "Unused images are being removed on this server. Wait for it to finish, then try again.")
            job = jobs.start("recreate", f"Recreate {name}", lambda j: recreate(j, name), unique=False)
            return json_response({"job": job.id})
        if act_ == "policy":
            b = await req.json()
            pol = b.get("policy")
            if pol not in ("no", "always", "unless-stopped", "on-failure"):
                raise HTTPError(400, "Unknown restart policy")
            await host.run(f"docker update --restart={pol} {q(name)}", timeout=20, check=True, what="Restart policy")
            return json_response({"ok": True})
        raise HTTPError(400, "Unknown action")

    async def recreate(job, name):
        # Watchtower knows how to recreate a container with its exact settings on a newer image.
        job.log(f"Recreating {name} with its current settings and the newest local image")
        img = "nickfedor/watchtower:latest"
        chk = await host.run(f"docker image inspect {img} >/dev/null 2>&1 && echo Y || echo N", timeout=15)
        if "Y" not in chk.out:
            img = "containrrr/watchtower:latest"
        proc = await host.process(f"docker run --rm -v /var/run/docker.sock:/var/run/docker.sock {img} "
                                  f"--run-once --no-pull --include-stopped --cleanup=false {q(name)} 2>&1")
        try:
            async for ln in proc.lines():
                job.log(ln)
            rc = await proc.wait()
        finally:
            proc.close()
        if rc not in (0, None):
            raise HostError(f"watchtower exited with {rc}")
        st = await host.run(f"docker inspect -f '{{{{.State.Status}}}} {{{{.Created}}}}' {q(name)}", timeout=15)
        job.log("Now: " + st.out.strip())
        return {"state": st.out.strip()}

    # ---------------- logs ----------------
    @app.route("GET", "/api/containers/{name}/logs")
    async def logs(req):
        name = req.params["name"]
        await check_name(name)
        tail = int(req.query.get("tail", "200"))

        async def gen():
            proc = await host.process(f"docker logs -t --tail {min(tail, 2000)} -f {q(name)} 2>&1")
            try:
                async for ln in proc.lines():
                    yield "line", ln
                yield "end", ""
            finally:
                proc.close()
        return SSE(gen())

    @app.route("GET", "/api/containers/{name}/logs.txt")
    async def logs_file(req):
        name = req.params["name"]
        await check_name(name)

        async def gen():
            proc = await host.process(f"docker logs -t --tail 20000 {q(name)} 2>&1")
            try:
                while True:
                    b = await proc.read()
                    if not b:
                        break
                    yield b
            finally:
                proc.close()
        return Stream(gen(), "text/plain; charset=utf-8", f"{name}-{time.strftime('%Y%m%d-%H%M')}.log")

    # ---------------- images ----------------
    @app.route("POST", "/api/images/pull")
    async def pull(req):
        b = await req.json()
        names = b.get("names") or []
        data = [summarize(c) for c in await inspect_all()]
        if names:
            data = [c for c in data if c["name"] in names]
        images = []
        for c in data:
            if c["image"] and c["image"] not in [i["image"] for i in images] and not c["image"].startswith("sha256:"):
                images.append({"image": c["image"], "names": [c["name"]], "old": c["image_id"]})
            elif c["image"]:
                next(i for i in images if i["image"] == c["image"])["names"].append(c["name"])
        if not images:
            raise HTTPError(400, "Nothing to pull")
        if jobs.running("prune"):
            raise HTTPError(409, "Unused images are being removed on this server. Wait for it to finish, then try again.")
        job = jobs.start("pull", "Pull latest images", lambda j: do_pull(j, images), meta={"images": images})
        return json_response({"job": job.id})

    async def do_pull(job, images):
        items = [{"image": i["image"], "names": i["names"], "stage": "wait", "total": 0, "dl": 0, "ex": 0, "speed": 0.0, "fresh": None}
                 for i in images]
        job.set(items=items)
        for it in items:
            await pull_one(job, it, items)
        fresh = [i for i in items if i["fresh"]]
        imgcheck.forget(current().id, [i["image"] for i in items])
        return {"fresh": [n for i in fresh for n in i["names"]], "bytes": sum(i["total"] for i in fresh)}

    @app.route("GET", "/api/images/updates")
    async def updates(req):
        """For each image the containers use: does its registry have a newer one? (fresh=1 skips the 6-hour cache)"""
        fresh = req.query.get("fresh") == "1"
        refs = sorted({c["image"] for c in map(summarize, await inspect_all()) if c["image"] and not c["image"].startswith("sha256:")})
        if not refs:
            return json_response({"images": {}, "checked": time.time()})
        r = await host.run("for r in " + " ".join(q(x) for x in refs) + "; do docker image inspect --format '{{.Id}} {{json .RepoDigests}}' \"$r\" 2>/dev/null || echo; done", timeout=30)
        lines = (r.out or "").splitlines()
        images = {}
        for ref, ln in zip(refs, lines + [""] * len(refs)):
            iid, _, dj = ln.strip().partition(" ")
            try:
                digests = json.loads(dj) if dj else []
            except ValueError:
                digests = []
            if iid:
                images[ref] = {"id": iid, "digests": digests or []}
        sid = current().id
        digests, todo = {}, []
        for ref, d in images.items():
            hit = imgcheck.cached(sid, ref, fresh) if d["digests"] else (None, None)
            if hit:
                digests[ref] = hit
            else:
                todo.append(ref)
        if todo:
            # Ask from the server itself: it is the machine that pulls, so its network and DNS are the right ones.
            script = open(imgcheck.__file__, encoding="utf-8").read()
            rr = await host.run("python3 -I -", input=with_arg(script, json.dumps(todo)), timeout=60)
            try:
                got = json.loads(rr.out.strip().splitlines()[-1])
            except (ValueError, IndexError):
                got = {ref: (None, "Couldn't check from this server" + (" (no python3)" if "python3" in rr.err else "")) for ref in todo}
            for ref in todo:
                dg, err = got.get(ref) or (None, "Not checked")
                imgcheck.remember(sid, ref, dg, err)
                digests[ref] = (dg, err)
        res = imgcheck.compare(images, digests)
        for ref in refs:
            res.setdefault(ref, {"state": "unknown", "why": "Image not found on this server"})
        return json_response({"images": res, "checked": time.time()})

    @app.route("GET", "/api/images/unused")
    async def unused(req):
        """The broom's scan: images, networks and volumes no container uses, and how much space they take."""
        u = await unused_all(measure=True)
        imgs = [{"key": iid, "id": iid.split(":")[-1][:12], "names": t["refs"], "b": _bytes(t["size"]), "age": t["age"]}
                for iid, t in u["images"].items()]
        imgs.sort(key=lambda x: -x["b"])
        sizes = sum(x["b"] for x in imgs)
        for x in imgs:
            x["size"] = _human(x.pop("b"))
        # Docker's figure counts layers shared with images in use only once; without it, the sizes added up (at most)
        reclaim = u["img_reclaim"]
        free = _human(_bytes(reclaim)) if reclaim else (_human(sizes) if imgs else "0 B")
        vols = []
        for x in u["volumes"]:
            vols.append({"name": x["name"], "anon": x["anon"], "project": x["project"], "created": x["created"],
                         "kept": x["kept"], "size": _human(x["bytes"]) if "bytes" in x else "", "b": x.get("bytes")})
        vols.sort(key=lambda x: (bool(x["kept"]), -(x["b"] or 0), x["name"]))
        return json_response({"images": imgs, "total": u["img_total"], "in_use": u["img_total"] - len(imgs), "free": free, "exact": bool(reclaim),
                              "networks": sorted(u["networks"], key=lambda x: (bool(x["kept"]), x["name"])), "net_total": u["net_total"],
                              "volumes": vols, "vol_total": u["vol_total"],
                              "busy": bool(any(jobs.running(k) for k in ("autoupdate", "compose", "pull", "recreate", "prune")))})

    @app.route("POST", "/api/images/prune")
    async def prune(req):
        # A background job, one item at a time with progress: on a slow disk a big image takes minutes to delete.
        # a download, recreate or deployment in progress has images, networks and volumes no container uses yet
        if any(jobs.running(k) for k in ("autoupdate", "compose", "pull", "recreate", "prune")):
            raise HTTPError(409, "An update, download, deployment or clean-up is running on this server. Wait for it to finish, then try again.")
        b = await req.json()
        if not isinstance(b, dict):
            raise HTTPError(400, "Bad request")

        def names(key, rx):
            v = b.get(key) or []
            if not isinstance(v, list) or len(v) > 2000 or not all(isinstance(x, str) and rx.match(x) for x in v):
                raise HTTPError(400, f"Bad {key} list")
            return set(v)
        pick = {"images": names("images", re.compile(r"^sha256:[0-9a-f]{64}\Z")),
                "networks": names("networks", NAME_RX), "volumes": names("volumes", NAME_RX)}
        if not any(pick.values()):
            raise HTTPError(400, "Nothing was ticked")
        # volumes hold data: the page asks a second time, with DELETE typed, and so must every other caller
        if pick["volumes"] and b.get("confirm") != "DELETE":
            raise HTTPError(400, "Deleting volumes needs a second confirmation: send confirm \"DELETE\"")
        job = jobs.start("prune", "Clean Up Docker", _cleanup_job(pick))
        return json_response({"job": job.id})

    # ---------------- networks ----------------
    @app.route("GET", "/api/docker/networks")
    async def networks(req):
        r = await host.run("ids=$(docker network ls -q); [ -n \"$ids\" ] && docker network inspect $ids || echo '[]'", timeout=20, check=True)
        out = []
        for n in json.loads(r.out):
            cfg = (n.get("IPAM") or {}).get("Config") or []
            opts = n.get("Options") or {}
            br = opts.get("com.docker.network.bridge.name") or ("br-" + n["Id"][:12] if n.get("Driver") == "bridge" else "")
            out.append({"name": n["Name"], "driver": n.get("Driver"), "subnet": cfg[0].get("Subnet") if cfg else "",
                        "gateway": cfg[0].get("Gateway") if cfg else "", "bridge": br, "internal": n.get("Internal"),
                        "containers": [{"name": v.get("Name"), "ip": (v.get("IPv4Address") or "").split("/")[0]} for v in (n.get("Containers") or {}).values()]})
        return json_response({"networks": out})
