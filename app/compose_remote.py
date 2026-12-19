
# ===================== Compose helper: runs ON the managed server =====================
# Sent over SSH to `python3 -I - '<json>'` with imgcheck.py prepended (for the registry check).
# Reads one JSON request from argv[1], prints one JSON answer. Never runs anything from the
# request through a shell: every command is an argument list.
import urllib.parse as _up
import io as _io
import json as _json
import os as _os
import re as _re
import shutil as _shutil
import subprocess as _sp
import sys as _sys
import tarfile as _tar
import tempfile as _tmp
import time as _time

STACKS = _os.path.join(_os.path.expanduser("~"), "pi-pilot", "stacks")
OVERRIDE = "pi-pilot.labels.yml"
LABEL = "io.pi-pilot.stack"


def _run(args, timeout=60, data=None):
    try:
        p = _sp.run(args, input=data, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except FileNotFoundError:
        return 127, "", f"{args[0]}: not found"
    except _sp.TimeoutExpired:
        return 124, "", "timed out"


def _jsonl(text):
    out = []
    t = text.strip()
    if t.startswith("["):
        try:
            return _json.loads(t)
        except ValueError:
            return []
    for ln in t.splitlines():
        try:
            out.append(_json.loads(ln))
        except ValueError:
            pass
    return out


def _labels(s):
    if isinstance(s, dict):
        return s
    d = {}
    for part in (s or "").split(","):
        k, _, v = part.partition("=")
        if k:
            d[k.strip()] = v
    return d


def _portainer():
    rc, out, _ = _run(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Image}}"], 20)
    for ln in out.splitlines():
        n, _, img = ln.partition("\t")
        if "portainer/portainer" in img:
            return n
    return None


def _from_container(ct, path):
    """Read one file out of a container through the Docker API (works for images with no shell)."""
    url = "http://localhost/containers/%s/archive?path=%s" % (_up.quote(ct, safe=""), _up.quote(path, safe="/"))
    try:
        p = _sp.run(["curl", "-sf", "--unix-socket", "/var/run/docker.sock", url], capture_output=True, timeout=20)
    except (FileNotFoundError, _sp.TimeoutExpired):
        return None
    if p.returncode != 0 or not p.stdout:
        return None
    try:
        with _tar.open(fileobj=_io.BytesIO(p.stdout)) as t:
            for m in t.getmembers():
                if m.isfile():
                    return t.extractfile(m).read().decode("utf-8", "replace")
    except _tar.TarError:
        return None
    return None


def _read_env(text):
    rows = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, _, v = s.partition("=")
        k = k.strip().removeprefix("export ").strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        rows.append([k, v])
    return rows


def act_read(a):
    """The compose file (and .env) of a running project."""
    d, files, by = a["dir"], a["files"], a["by"]
    first = files[0] if files else _os.path.join(d, "docker-compose.yml")
    if by == "portainer":
        pc = _portainer()
        if not pc:
            return {"error": "Portainer isn't running, so its stack file can't be read."}
        text = _from_container(pc, first)
        if text is None:
            return {"error": "Couldn't read the file out of Portainer."}
        env = _from_container(pc, _os.path.join(d, "stack.env")) or ""
        return {"text": text, "env": _read_env(env), "file": first, "writable": False}
    try:
        text = open(first, encoding="utf-8").read()
    except OSError as e:
        return {"error": "Couldn't read %s: %s" % (first, e.strerror or e)}
    env = ""
    try:
        env = open(_os.path.join(d, ".env"), encoding="utf-8").read()
    except OSError:
        pass
    w = _os.access(d, _os.W_OK) and _os.access(first, _os.W_OK)
    return {"text": text, "env": _read_env(env), "file": first, "writable": w, "extra": files[1:]}


def _env_text(env):
    out = []
    for k, v in env:
        v = str(v)
        out.append("%s=%s" % (k, ("'" + v + "'") if _re.search(r"[\s#'\"$]", v) and "'" not in v else v))
    return "\n".join(out) + ("\n" if out else "")


def _listening():
    """Ports something listens on, from /proc (no tools needed): {(port, proto)}."""
    got = set()
    for f, proto, state in (("tcp", "tcp", "0A"), ("tcp6", "tcp", "0A"), ("udp", "udp", "07"), ("udp6", "udp", "07")):
        try:
            for ln in open("/proc/net/" + f).read().splitlines()[1:]:
                p = ln.split()
                if len(p) > 3 and p[3] == state:
                    got.add((int(p[1].rsplit(":", 1)[1], 16), proto))
        except OSError:
            pass
    return got


def _vol_labels():
    rc, out, _ = _run(["docker", "volume", "ls", "--format", "{{json .}}"], 30)
    return {o.get("Name"): _labels(o.get("Labels")) for o in _jsonl(out)}


def _state():
    cts = []
    rc, out, _ = _run(["docker", "ps", "-a", "--no-trunc", "--format", "{{json .}}"], 30)
    for c in _jsonl(out):
        lab = _labels(c.get("Labels"))
        ports = set()
        for m in _re.finditer(r"(?:[\d.]+|\[?::\]?):(\d+)->\d+/(tcp|udp)", c.get("Ports") or ""):
            ports.add((int(m.group(1)), m.group(2)))
        cts.append({"name": c.get("Names", ""), "project": lab.get("com.docker.compose.project"), "ports": ports})
    def objs(kind):
        rc, out, _ = _run(["docker", kind, "ls", "--format", "{{json .}}"], 30)
        return {o.get("Name"): _labels(o.get("Labels")).get("com.docker.compose.project") for o in _jsonl(out)}
    rc, out, _ = _run(["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"], 30)
    return cts, objs("network"), objs("volume"), set(out.split())


# ---------------- networks and static addresses ----------------
def _net_info():
    """Every Docker network with its subnets, bridge name and the addresses its containers hold."""
    rc, out, _ = _run(["docker", "network", "ls", "-q"], 30)
    ids = out.split()
    if not ids:
        return {}
    rc, out, _ = _run(["docker", "network", "inspect"] + ids, 60)
    nets = {}
    for n in _jsonl(out):
        cfgs = (n.get("IPAM") or {}).get("Config") or []
        held = {}
        for c in (n.get("Containers") or {}).values():
            for k in ("IPv4Address", "IPv6Address"):
                ip = (c.get(k) or "").split("/")[0]
                if ip:
                    held[ip] = (c.get("Name") or "").lstrip("/")
        nets[n.get("Name")] = {"driver": n.get("Driver"), "subnets": [c.get("Subnet") for c in cfgs if c.get("Subnet")],
                               "gateways": [c.get("Gateway") for c in cfgs if c.get("Gateway")],
                               "ifname": (n.get("Options") or {}).get("com.docker.network.bridge.name") or (
                                   ("br-" + n.get("Id", "")[:12]) if n.get("Driver") == "bridge" and n.get("Name") != "bridge" else ("docker0" if n.get("Name") == "bridge" else "")),
                               "ipv6": bool(n.get("EnableIPv6")), "held": held,
                               "project": _labels(n.get("Labels")).get("com.docker.compose.project")}
    return nets


def _host_routes():
    """IPv4 networks the server itself reaches through its own interfaces (not Docker's bridges)."""
    import ipaddress as _ip
    out = []
    try:
        rows = open("/proc/net/route").read().splitlines()[1:]
    except OSError:
        return out
    for r in rows:
        f = r.split()
        if len(f) < 8:
            continue
        iface, dest, mask = f[0], int(f[1], 16), int(f[7], 16)
        if dest == 0 or iface == "docker0" or iface.startswith(("br-", "veth")):
            continue
        try:
            d = _ip.ip_address(dest.to_bytes(4, "little"))
            m = bin(int.from_bytes(mask.to_bytes(4, "little"), "big")).count("1")
            out.append((iface, _ip.ip_network("%s/%d" % (d, m), strict=False)))
        except ValueError:
            pass
    return out


def _free_subnet(prefix, taken):
    import ipaddress as _ip
    prefix = max(16, min(int(prefix), 28))
    for top in list(range(20, 32)) + list(range(16, 20)):
        for cand in _ip.ip_network("172.%d.0.0/16" % top).subnets(new_prefix=prefix):
            if not any(cand.overlaps(t) for t in taken):
                return str(cand)
    return None


def _free_ip(net, avoid):
    hosts = net.hosts()
    for i, h in enumerate(hosts):
        if i < 9:
            continue
        if str(h) not in avoid:
            return str(h)
        if i > 4096:
            break
    return None


def _net_checks(cfg, name, cts, issues, old=None):
    import ipaddress as _ip
    mine_ct = {c["name"] for c in cts if c["project"] in (name, old)}
    nets = _net_info()
    # a rename takes the old deployment down first, which removes its networks: their bridges and subnets free up
    gone = {nn for nn, x in nets.items() if old and x.get("project") == old}
    bridges = {x.get("ifname") for x in nets.values() if x.get("ifname")}
    routes = [(i, n) for i, n in _host_routes() if i not in bridges]      # Docker's own bridges, custom names included
    rc, out, _ = _run(["docker", "info", "--format", "{{json .Plugins.Network}}|{{.Swarm.LocalNodeState}}"], 30)
    plug, _, swarm = out.strip().partition("|")
    try:
        drivers = set(_json.loads(plug) or []) | {"bridge", "host", "null", "none", "overlay", "macvlan", "ipvlan"}
    except ValueError:
        drivers = {"bridge", "host", "none", "overlay", "macvlan", "ipvlan"}
    ifaces = set(_os.listdir("/sys/class/net")) if _os.path.isdir("/sys/class/net") else set()
    declared = cfg.get("networks") or {}
    # subnets this file asks for, per network key
    want = {}
    for key, n in declared.items():
        real = n.get("name") or key
        if n.get("external"):
            ex = nets.get(real) or {}
            want[key] = {"real": real, "subnets": [], "gateways": ex.get("gateways", []), "ranges": [], "ipv6": ex.get("ipv6", False),
                         "user": True, "held": ex.get("held", {}), "external": True, "missing": real not in nets}
            for sn in ex.get("subnets", []):
                try:
                    want[key]["subnets"].append(_ip.ip_network(sn, strict=False))
                except ValueError:
                    pass
            continue
        drv = n.get("driver") or "bridge"
        exist = nets.get(real)
        w = {"real": real, "subnets": [], "gateways": [], "ranges": [], "ipv6": bool(n.get("enable_ipv6")), "user": False,
             "held": (exist or {}).get("held", {}), "external": False}
        want[key] = w
        if drv not in drivers:
            issues.append({"code": "net_driver", "kind": "bad", "net": key, "driver": drv, "have": sorted(drivers - {"null"})})
        if drv == "overlay" and swarm.strip() != "active":
            issues.append({"code": "net_swarm", "kind": "bad", "net": key})
        ifn = (n.get("driver_opts") or {}).get("com.docker.network.bridge.name")
        if ifn:
            ifn = str(ifn)
            if len(ifn) > 15 or not _re.match(r"^[A-Za-z0-9_.-]+$", ifn):
                issues.append({"code": "net_ifname_bad", "kind": "bad", "net": key, "ifname": ifn, "to": _re.sub(r"[^A-Za-z0-9_.-]", "", ifn)[:15]})
            else:
                owner = next((nn for nn, x in nets.items() if x.get("ifname") == ifn), None)
                if (owner and owner != real and owner not in gone) or (not owner and ifn in ifaces):
                    alt = next(("%s%d" % (ifn[:14], i) for i in range(2, 10) if ("%s%d" % (ifn[:14], i)) not in ifaces
                                and not any(x.get("ifname") == "%s%d" % (ifn[:14], i) for x in nets.values())), None)
                    issues.append({"code": "net_ifname_used", "kind": "bad", "net": key, "ifname": ifn, "owner": owner or "", "to": alt})
        for c in (n.get("ipam") or {}).get("config") or []:
            sub = c.get("subnet")
            if not sub:
                continue
            try:
                sn = _ip.ip_network(sub, strict=False)
            except ValueError:
                issues.append({"code": "net_subnet_bad", "kind": "bad", "net": key, "subnet": sub})
                continue
            if str(sn) != sub and _ip.ip_network(sub, strict=False).network_address != _ip.ip_interface(sub).ip:
                issues.append({"code": "net_subnet_host", "kind": "bad", "net": key, "subnet": sub, "to": str(sn)})
            w["subnets"].append(sn)
            w["user"] = True
            gw = c.get("gateway")
            if gw:
                try:
                    g = _ip.ip_address(gw)
                    if g not in sn or g in (sn.network_address, getattr(sn, "broadcast_address", None)):
                        issues.append({"code": "net_gateway", "kind": "bad", "net": key, "gateway": gw, "subnet": str(sn)})
                    w["gateways"].append(gw)
                except ValueError:
                    issues.append({"code": "net_gateway", "kind": "bad", "net": key, "gateway": gw, "subnet": str(sn)})
            elif sn.num_addresses > 2:
                w["gateways"].append(str(next(sn.hosts())))
            rg = c.get("ip_range")
            if rg:
                try:
                    r = _ip.ip_network(rg, strict=False)
                    if not r.subnet_of(sn) if r.version == sn.version else True:
                        issues.append({"code": "net_range", "kind": "bad", "net": key, "range": rg, "subnet": str(sn)})
                    w["ranges"].append(r)
                except ValueError:
                    issues.append({"code": "net_range", "kind": "bad", "net": key, "range": rg, "subnet": str(sn)})
            # clashes: other Docker networks, the server's own networks, and other networks in this file
            taken = [_ip.ip_network(x, strict=False) for nn, x2 in nets.items() if nn != real and nn not in gone for x in x2["subnets"]] + [r for _, r in routes]
            other = next((nn for nn, x2 in nets.items() if nn != real and nn not in gone for x in x2["subnets"]
                          if _ip.ip_network(x, strict=False).version == sn.version and _ip.ip_network(x, strict=False).overlaps(sn)), None)
            route = next(((i, r) for i, r in routes if r.version == sn.version and r.overlaps(sn)), None)
            twin = next((k2 for k2, w2 in want.items() if k2 != key for x in w2["subnets"] if x.version == sn.version and x.overlaps(sn)), None)
            fixable = not gw and not rg and sn.version == 4
            free = _free_subnet(sn.prefixlen, taken + [x for w2 in want.values() for x in w2["subnets"] if w2 is not w]) if fixable else None
            if other:
                issues.append({"code": "net_overlap", "kind": "bad", "net": key, "subnet": sub, "other": other, "to": free})
            elif route:
                issues.append({"code": "net_route", "kind": "bad", "net": key, "subnet": sub, "iface": route[0], "route": str(route[1]), "to": free})
            elif twin:
                issues.append({"code": "net_twin", "kind": "bad", "net": key, "subnet": sub, "other": twin})
        # the network already exists (a redeploy, or a leftover): Docker won't change it in place
        if exist:
            diff = []
            if exist["driver"] != drv:
                diff.append("driver %s → %s" % (exist["driver"], drv))
            if w["subnets"] and sorted(exist["subnets"]) != sorted(str(x) for x in w["subnets"]):
                diff.append("subnet %s → %s" % (", ".join(exist["subnets"]) or "automatic", ", ".join(str(x) for x in w["subnets"])))
            if ifn and exist.get("ifname") != ifn:
                diff.append("bridge %s → %s" % (exist.get("ifname") or "automatic", ifn))
            if diff:
                issues.append({"code": "net_changed", "kind": "warn", "net": key, "real": real, "diff": diff})
    # static addresses
    used_in_file = {}
    for svn, sv in (cfg.get("services") or {}).items():
        sn_nets = sv.get("networks") or {}
        if not isinstance(sn_nets, dict):
            continue
        reps = ((sv.get("deploy") or {}).get("replicas")) or sv.get("scale") or 1
        for key, opt in sn_nets.items():
            if not isinstance(opt, dict):
                continue
            for fam in ("ipv4_address", "ipv6_address"):
                ipv = opt.get(fam)
                if not ipv:
                    continue
                w = want.get(key) or {"real": key, "subnets": [], "gateways": [], "ranges": [], "ipv6": False, "user": False, "held": {}, "external": False}
                if w.get("missing"):
                    continue          # "network doesn't exist" already says it all
                base = {"svc": svn, "net": key, "ip": ipv}
                try:
                    a = _ip.ip_address(ipv)
                except ValueError:
                    issues.append(dict(base, code="ip_bad", kind="bad"))
                    continue
                if int(reps) > 1:
                    issues.append(dict(base, code="ip_scale", kind="bad", n=int(reps)))
                if a.version == 6 and not w["ipv6"]:
                    issues.append(dict(base, code="ip_v6", kind="bad"))
                    continue
                subs = [x for x in w["subnets"] if x.version == a.version]
                if not w["user"] or not subs:
                    issues.append(dict(base, code="ip_nosubnet", kind="bad", external=w["external"]))
                    continue
                home = next((x for x in subs if a in x), None)
                avoid = set(w["held"]) | set(w["gateways"]) | {k for (k, n2) in used_in_file if n2 == key}
                if not home:
                    issues.append(dict(base, code="ip_outside", kind="bad", subnet=", ".join(str(x) for x in subs), to=_free_ip(subs[0], avoid)))
                    continue
                if a == home.network_address or (home.version == 4 and a == home.broadcast_address and home.prefixlen < 31):
                    issues.append(dict(base, code="ip_reserved", kind="bad", what="network" if a == home.network_address else "broadcast", to=_free_ip(home, avoid)))
                    continue
                if str(a) in w["gateways"]:
                    issues.append(dict(base, code="ip_reserved", kind="bad", what="gateway", to=_free_ip(home, avoid)))
                    continue
                if (str(a), key) in used_in_file:
                    issues.append(dict(base, code="ip_dup", kind="bad", other=used_in_file[(str(a), key)]))
                    continue
                used_in_file[(str(a), key)] = svn
                holder = w["held"].get(str(a))
                if holder and holder not in mine_ct:
                    issues.append(dict(base, code="ip_taken", kind="bad", owner=holder, to=_free_ip(home, avoid | {str(a)})))
                    continue
                if any(a in r for r in w["ranges"] if r.version == a.version):
                    issues.append(dict(base, code="ip_in_range", kind="warn"))
    return [k for k, n in declared.items() if not n.get("external")]


def _norm_image(ref):
    last = ref.rsplit("/", 1)[-1]
    return ref if (":" in last or "@" in ref) else ref + ":latest"


def act_check(a):
    name, yml, env, mode = a["name"], a["yaml"], a.get("env") or [], a["mode"]
    issues = []
    rc, out, err = _run(["docker", "compose", "version", "--short"], 20)
    if rc != 0:
        return {"fatal": "Docker Compose isn't installed on this server (the docker compose plugin is needed)."}
    tmp = _tmp.mkdtemp(prefix="pp-compose-")
    try:
        f = _os.path.join(tmp, "docker-compose.yml")
        open(f, "w", encoding="utf-8").write(yml)
        ef = _os.path.join(tmp, ".env")
        open(ef, "w", encoding="utf-8").write(_env_text(env))
        pdir = a.get("dir") if a.get("dir") and _os.path.isdir(a["dir"]) else tmp
        args = ["docker", "compose", "-p", name, "--project-directory", pdir, "-f", f, "--env-file", ef, "config", "--format", "json"]
        rc, out, err = _run(args, 60)
        warns = [ln for ln in err.splitlines() if ln.strip()]
        for ln in warns:
            m = _re.search(r'(\w+)\\?"? variable is not set', ln)
            if m:
                issues.append({"code": "env", "kind": "warn", "var": m.group(1)})
            elif "`version` is obsolete" in ln or "version is obsolete" in ln:
                issues.append({"code": "version", "kind": "warn"})
        if rc != 0:
            msg = "\n".join(ln for ln in err.splitlines() if "variable is not set" not in ln and "is obsolete" not in ln).strip()
            msg = _re.sub(r"(validating|parsing) " + _re.escape(f) + r":?\s*", "", msg).replace(f, "docker-compose.yml").replace(tmp, ".")
            return {"docker_ok": False, "docker_err": msg[:1500] or "Docker Compose couldn't read the file", "issues": issues}
        try:
            cfg = _json.loads(out)
        except ValueError:
            return {"docker_ok": False, "docker_err": "Docker Compose gave no readable result", "issues": issues}
        services = cfg.get("services") or {}
        if not services:
            return {"docker_ok": False, "docker_err": "no services defined", "issues": issues}
        cts, nets, vols, imgs = _state()
        listen = _listening()
        old = a.get("from") or None       # a rename: what the old name holds now is given up during the deploy
        mine = lambda proj: proj in (name, old)
        vlab = _vol_labels()
        # A volume that is already on the server and isn't this Pi Pilot deployment's own: it may hold data.
        # Pi Pilot never decides about it (Compose would offer to recreate it, losing the data): the user does.
        foreign = lambda real: real in vols and vlab.get(real, {}).get(LABEL) not in (name, old)
        # deployment name
        if mode == "new" and any(c["project"] == name for c in cts):
            issues.append({"code": "name_taken", "kind": "bad"})
        # ports
        seen = {}
        for sn, s in services.items():
            if s.get("network_mode") == "host":
                continue
            for p in s.get("ports") or []:
                pub = p.get("published")
                if not pub:
                    continue
                proto = p.get("protocol") or "tcp"
                for port in range(int(str(pub).split("-")[0]), int(str(pub).split("-")[-1]) + 1):
                    key = (port, proto)
                    if key in seen:
                        issues.append({"code": "port_dup", "kind": "bad", "svc": sn, "port": port, "other": seen[key]})
                        continue
                    seen[key] = sn
                    owner = next((c for c in cts if key in c["ports"] and not mine(c["project"])), None)
                    if owner:
                        issues.append({"code": "port", "kind": "bad", "svc": sn, "port": port, "proto": proto, "owner": owner["name"], "free": _free(port, cts, listen)})
                    elif key in listen and not any(key in c["ports"] and mine(c["project"]) for c in cts):
                        issues.append({"code": "port", "kind": "bad", "svc": sn, "port": port, "proto": proto, "owner": "", "free": _free(port, cts, listen)})
        # container names
        for sn, s in services.items():
            cn = s.get("container_name")
            if cn:
                other = next((c for c in cts if c["name"] == cn and not mine(c["project"])), None)
                if other:
                    issues.append({"code": "cname", "kind": "bad", "svc": sn, "cname": cn})
        # networks
        for key, n in (cfg.get("networks") or {}).items():
            real = n.get("name") or key
            if n.get("external"):
                if real not in nets:
                    issues.append({"code": "net_missing", "kind": "bad", "net": key, "real": real, "have": sorted(x for x in nets if x not in ("host", "none"))})
            elif n.get("name") and real in nets and nets[real] and not mine(nets[real]):
                issues.append({"code": "net_shared", "kind": "warn", "net": key, "real": real})
        _net_checks(cfg, name, cts, issues, old)
        # volumes
        for key, v in (cfg.get("volumes") or {}).items():
            real = v.get("name") or key
            if v.get("external"):
                if real not in vols:
                    issues.append({"code": "vol_missing", "kind": "bad", "vol": key, "real": real})
            elif foreign(real):
                lab = vlab.get(real, {})
                issues.append({"code": "vol_exists", "kind": "bad", "vol": key, "real": real,
                               "owner": lab.get("com.docker.compose.project") or "", "by_pp": lab.get(LABEL) or ""})
        # folders and files on the server
        sdir = a.get("dir") or _os.path.join(STACKS, name)
        done, rel_dirs, rel_any = set(), [], []
        for sn, s in services.items():
            for m in s.get("volumes") or []:
                if m.get("type") != "bind":
                    continue
                src = (m.get("source") or "").rstrip("/") or "/"
                if not src.startswith("/") or src in done:
                    continue
                done.add(src)
                filey = bool(_re.search(r"\.[A-Za-z0-9]{1,6}$", _os.path.basename(src)))
                makes = m.get("bind") == {} or bool((m.get("bind") or {}).get("create_host_path"))
                local = None
                for root in (tmp, pdir, sdir):
                    root = (root or "").rstrip("/")
                    if root and (src == root or src.startswith(root + "/")):
                        local = _os.path.relpath(src, root)
                        break
                if local is not None:
                    rel_any.append("./" + local)
                    # ./something: lives in the deployment's own folder, which Pi Pilot writes
                    if local == "." or _os.path.exists(_os.path.join(sdir, local)):
                        continue
                    if filey:
                        issues.append({"code": "file_missing", "kind": "warn", "svc": sn, "path": "./" + local, "local": True, "dir": sdir})
                    else:
                        rel_dirs.append(local)
                    continue
                if _os.path.exists(src):
                    continue
                up = src
                while up and not _os.path.exists(up):
                    up = _os.path.dirname(up)
                sudo = not _os.access(up or "/", _os.W_OK)
                if filey:
                    issues.append({"code": "file_missing", "kind": "warn", "svc": sn, "path": src, "local": False})
                elif not makes:
                    issues.append({"code": "dir_needed", "kind": "bad", "svc": sn, "path": src, "sudo": sudo})
                else:
                    issues.append({"code": "dir", "kind": "warn", "svc": sn, "path": src, "sudo": sudo})
        # services the file runs as a numeric non-root user (user: 1000 or 1000:1000): can they write where they mount?
        me = _os.getuid()
        for sn, s in services.items():
            um = _re.match(r"^(\d+)(?::(\d+))?$", str(s.get("user") or "").strip())
            if not um or um.group(1) == "0":
                continue
            uid, gid, u = int(um.group(1)), (int(um.group(2)) if um.group(2) else None), str(s.get("user")).strip()
            for m in s.get("volumes") or []:
                if m.get("read_only"):
                    continue
                if m.get("type") == "volume":
                    v = (cfg.get("volumes") or {}).get(m.get("source")) or {}
                    real = v.get("name") or m.get("source")
                    if real and not v.get("external") and real not in vols:
                        issues.append({"code": "vol_perm", "kind": "warn", "svc": sn, "vol": m.get("source"), "target": m.get("target"), "user": u})
                elif m.get("type") == "bind":
                    src = (m.get("source") or "").rstrip("/") or "/"
                    if _os.path.isdir(src):
                        st = _os.stat(src)
                        if not ((st.st_uid == uid and st.st_mode & 0o200) or (gid is not None and st.st_gid == gid and st.st_mode & 0o020)
                                or st.st_mode & 0o002):
                            try:
                                import pwd as _pwd
                                owner = _pwd.getpwuid(st.st_uid).pw_name
                            except Exception:  # noqa: BLE001
                                owner = str(st.st_uid)
                            issues.append({"code": "bind_perm", "kind": "warn", "svc": sn, "path": src, "user": u, "uid": uid,
                                           "gid": gid if gid is not None else uid, "owner": owner})
                    elif uid != me:
                        for i in issues:
                            if i.get("code") in ("dir", "dir_needed") and i.get("path") == src:
                                i.update(runs_as=u, runs_svc=sn, me=me, uid=uid, gid=gid if gid is not None else uid)
        # where the file goes
        if mode == "new":
            base = STACKS
            while base and not _os.path.exists(base):
                base = _os.path.dirname(base)
            if not _os.access(base or "/", _os.W_OK):
                issues.append({"code": "save", "kind": "bad", "path": _os.path.join(STACKS, name)})
            # a folder left from an earlier deployment of this name: a failed new deploy tidies its folder, and
            # would take that deployment's kept files and backups with it
            left = _os.path.join(STACKS, name)
            if _os.path.isdir(left) and any(_os.path.exists(_os.path.join(left, f)) for f in
                                           ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml", ".env", ".pp-backup")):
                issues.append({"code": "dir_used", "kind": "bad", "path": left})
        elif a.get("dir") and not _os.access(a["dir"], _os.W_OK):
            issues.append({"code": "save", "kind": "bad", "path": a["dir"]})
        # images: on the server already, or on the registry
        checked = set()
        for sn, s in services.items():
            ref = s.get("image")
            if not ref or ref in checked or s.get("build"):
                continue
            checked.add(ref)
            if _norm_image(ref) in imgs or ref in imgs:
                continue
            dg, why = lookup(ref)
            if dg:
                continue
            if why == "Tag not found on the registry":
                issues.append({"code": "img_missing", "kind": "bad", "svc": sn, "image": ref})
            elif why and why != "Pinned to a digest":
                issues.append({"code": "img_unknown", "kind": "warn", "svc": sn, "image": ref.strip(), "why": why,
                               # a short name Docker Hub refuses (401) is most likely a local build; a timeout or rate limit is just "couldn't check"
                               "local": "/" not in ref and "." not in ref.split(":")[0] and why == "Needs a login"})
        if old:
            # a rename: volumes Compose names <project>_<key> would start empty under the new name
            for k, v in (cfg.get("volumes") or {}).items():
                real = v.get("name") or k
                if not v.get("external") and real == "%s_%s" % (name, k) and "%s_%s" % (old, k) in vols:
                    issues.append({"code": "rename_vol", "kind": "bad", "vol": k, "real": "%s_%s" % (old, k), "new": real})
            if rel_any:
                issues.append({"code": "rename_rel", "kind": "bad", "path": sorted(set(rel_any))[0], "dir": _os.path.join(STACKS, old)})
        summary = {"services": len(services), "volumes": sum(1 for v in (cfg.get("volumes") or {}).values() if not v.get("external")),
                   "networks": sum(1 for k, n in (cfg.get("networks") or {}).items() if not n.get("external") and k != "default")
                   + (1 if any(not s.get("network_mode") and (not s.get("networks") or "default" in (s.get("networks") or {})) for s in services.values()) else 0),
                   "svc_names": list(services), "net_keys": [k for k, n in (cfg.get("networks") or {}).items() if not n.get("external")],
                   # never tag a volume that already exists: changing its labels makes Compose want to recreate it
                   "vol_keys": [k for k, v in (cfg.get("volumes") or {}).items() if not v.get("external") and not foreign(v.get("name") or k)],
                   "images": sorted({(s.get("image") or "").strip() for s in services.values() if s.get("image") and not s.get("build")}),
                   "img_svcs": {}, "rel_dirs": sorted(set(rel_dirs))}
        for sn, sv in services.items():
            if sv.get("image") and not sv.get("build"):
                summary["img_svcs"].setdefault(sv["image"].strip(), []).append(sn)
        return {"docker_ok": True, "issues": issues, "summary": summary}
    finally:
        _shutil.rmtree(tmp, ignore_errors=True)


def _free(port, cts, listen):
    used = {p for c in cts for p, _ in c["ports"]} | {p for p, _ in listen}
    for cand in list(range(port + 1, port + 50)) + list(range(8000, 9000)):
        if cand not in used and cand > 1024:
            return cand
    return None


def act_save(a):
    """Write the file, .env and Pi Pilot's label file. The old file is kept in .pp-backup."""
    d, fname, yml, env = a["dir"], a["file"], a["yaml"], a.get("env")
    _os.makedirs(d, exist_ok=True)
    path = _os.path.join(d, fname)
    kept = kept_env = None
    ep0 = _os.path.join(d, ".env")
    had_env = _os.path.exists(ep0)
    if _os.path.exists(path):
        bdir = _os.path.join(d, ".pp-backup")
        _os.makedirs(bdir, exist_ok=True)
        stamp = _time.strftime("%Y%m%d-%H%M%S")
        kept = _os.path.join(bdir, "%s.%s" % (fname, stamp))
        _shutil.copy2(path, kept)
        if had_env:
            kept_env = _os.path.join(bdir, ".env.%s" % stamp)
            _shutil.copy2(ep0, kept_env)
            _os.chmod(kept_env, 0o600)
    fd = _os.open(path + ".pp-new", _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)
    with _os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(yml if yml.endswith("\n") else yml + "\n")
    _os.replace(path + ".pp-new", path)
    wrote_env = False
    if env is not None and (env or _os.path.exists(_os.path.join(d, ".env"))):
        ep = _os.path.join(d, ".env")
        fd = _os.open(ep + ".pp-new", _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)
        with _os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_env_text(env))
        _os.replace(ep + ".pp-new", ep)
        wrote_env = True
    if a.get("labels"):
        s = a["labels"]
        lines = ["# Written by Pi Pilot: tags everything this deployment creates", "services:"]
        lines += ["  %s:\n    labels:\n      %s: %s" % (_json.dumps(n), LABEL, _json.dumps(a["name"])) for n in s["svc_names"]]
        if s.get("net_keys"):
            lines += ["networks:"] + ["  %s:\n    labels:\n      %s: %s" % (_json.dumps(n), LABEL, _json.dumps(a["name"])) for n in s["net_keys"]]
        if s.get("vol_keys"):
            lines += ["volumes:"] + ["  %s:\n    labels:\n      %s: %s" % (_json.dumps(n), LABEL, _json.dumps(a["name"])) for n in s["vol_keys"]]
        open(_os.path.join(d, OVERRIDE), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    made = []
    root = _os.path.realpath(d)
    for rel in a.get("rel_dirs") or []:
        p = _os.path.realpath(_os.path.join(d, rel))
        if p.startswith(root + _os.sep) and not _os.path.exists(p):
            _os.makedirs(p, exist_ok=True)
            made.append("./" + _os.path.relpath(p, root))
    return {"path": path, "kept": kept, "env": wrote_env, "kept_env": kept_env, "had_env": had_env, "made": made}


def act_restore(a):
    """Put back the file (and .env) a failed redeploy replaced."""
    d, fname = a["dir"], a["file"]
    bdir = _os.path.realpath(_os.path.join(d, ".pp-backup"))
    for k in ("kept", "kept_env"):
        if a.get(k) and _os.path.dirname(_os.path.realpath(a[k])) != bdir:
            return {"error": "backup isn't in the deployment's folder"}
    try:
        path = _os.path.join(d, fname)
        _shutil.copy2(a["kept"], path + ".pp-new")
        _os.replace(path + ".pp-new", path)
        ep = _os.path.join(d, ".env")
        if a.get("kept_env"):
            _shutil.copy2(a["kept_env"], ep + ".pp-new")
            _os.chmod(ep + ".pp-new", 0o600)
            _os.replace(ep + ".pp-new", ep)
        elif not a.get("had_env") and _os.path.exists(ep):
            _os.remove(ep)
        return {"ok": True}
    except OSError as e:
        return {"error": str(e.strerror or e)}


def act_mkdir(a):
    p = a["path"]
    try:
        _os.makedirs(p, exist_ok=True)
        return {"ok": True}
    except OSError as e:
        return {"error": "Couldn't create %s: %s" % (p, e.strerror or e)}


if __name__ == "__main__":
    req = _json.loads(_sys.argv[1])
    fn = {"read": act_read, "check": act_check, "save": act_save, "mkdir": act_mkdir, "restore": act_restore}[req["do"]]
    print(_json.dumps(fn(req)))
