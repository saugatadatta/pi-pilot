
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


def _held(port, proto):
    """True when the port can't be taken on the host although nothing lists it, e.g. the kernel socket of a
    WireGuard interface (wg-easy and friends on the host network). The port is only bound for a moment, never
    listened on. Ports below 1024 need root to bind, so they can't be tested this way: None."""
    import socket
    import errno
    fams = [socket.AF_INET] + ([socket.AF_INET6] if socket.has_ipv6 else [])
    kind = socket.SOCK_DGRAM if proto == "udp" else socket.SOCK_STREAM
    for fam in fams:
        s = None
        try:
            s = socket.socket(fam, kind)
            if fam == socket.AF_INET6:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            s.bind(("::" if fam == socket.AF_INET6 else "0.0.0.0", port))
        except OSError as e:
            if e.errno == errno.EADDRINUSE:
                return True
            if e.errno in (errno.EACCES, errno.EPERM):
                return None
        finally:
            if s is not None:
                s.close()
    return False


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
        cts.append({"name": c.get("Names", ""), "project": lab.get("com.docker.compose.project"), "ports": ports,
                    "hostnet": (c.get("Networks") or "") == "host" and (c.get("State") or "") == "running"})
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
        # every host port this file publishes, and the ones already suggested: a suggestion must clash with neither
        # (two busy ports, 80 and 443, would otherwise both be offered 8000)
        avoid = set()
        for s in services.values():
            if s.get("network_mode") != "host":
                for p in s.get("ports") or []:
                    pub = str(p.get("published") or "")
                    if pub[:1].isdigit():
                        avoid.update(range(int(pub.split("-")[0]), int(pub.split("-")[-1]) + 1))
        def offer(port):
            f = _free(port, cts, listen, avoid)
            if f:
                avoid.add(f)
            return f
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
                        issues.append({"code": "port", "kind": "bad", "svc": sn, "port": port, "proto": proto, "owner": owner["name"], "free": offer(port)})
                    elif not any(key in c["ports"] and mine(c["project"]) for c in cts) and (
                            key in listen or (port >= 1024 and _held(port, proto))):
                        hosts = [c["name"] for c in cts if c.get("hostnet") and not mine(c["project"])]
                        issues.append({"code": "port", "kind": "bad", "svc": sn, "port": port, "proto": proto, "owner": "",
                                       "hostnet": hosts[:4], "kernel": key not in listen, "free": offer(port)})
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
                    issues.append({"code": "dir_needed", "kind": "warn", "svc": sn, "path": src, "sudo": sudo})
                else:
                    issues.append({"code": "dir", "kind": "warn", "svc": sn, "path": src, "sudo": sudo})
        # what each image says about itself: the folders it keeps data in (VOLUME) and the user it runs as (USER).
        # Read from the image when it's on the server, else from its registry, within 25 s in all.
        arch = {"x86_64": "amd64", "aarch64": "arm64", "armv7l": "arm", "armv6l": "arm"}.get(_os.uname().machine, _os.uname().machine)
        variant = {"armv7l": "v7", "armv6l": "v6", "aarch64": "v8"}.get(_os.uname().machine, "")
        icfg, t_end = {}, _time.time() + 25
        for sn, s in services.items():
            ref = (s.get("image") or "").strip()
            if ref and not s.get("build") and ref not in icfg:
                icfg[ref] = _image_cfg(ref, arch, variant, t_end)
                c = icfg[ref] or {}
                if c.get("arch_ok") is False and not s.get("platform"):
                    # no build for this server's processor: the download would fail ("no matching manifest for
                    # linux/arm64/v8"), or a single-processor image would fail to start
                    issues.append({"code": "img_arch", "kind": "bad", "svc": sn, "image": ref,
                                   "arch": arch + ("/" + variant if arch == "arm" and variant else ""), "platforms": c.get("platforms") or []})
        # a service on the host's own network publishes nothing: it simply opens its ports on the server. Check the
        # ports it will open (any listed under ports:, and the ones its image declares with EXPOSE) against the server.
        for sn, s in services.items():
            if s.get("network_mode") != "host":
                continue
            want = set()
            for p in s.get("ports") or []:
                v = p.get("published") or p.get("target")
                if str(v or "").split("-")[0].isdigit():
                    want.add((int(str(v).split("-")[0]), p.get("protocol") or "tcp"))
            ic = icfg.get((s.get("image") or "").strip()) or {}
            for e in ic.get("ports") or []:
                num, _, pr = str(e).partition("/")
                if num.isdigit():
                    want.add((int(num), pr or "tcp"))
            # many host-network apps take their ports from settings instead (PORT=51821, WG_PORT=51820, WEB_PORT...):
            # the image's defaults, then this file's values on top. Which protocol isn't said, so both are tried.
            env = {}
            for kv in ic.get("env") or []:
                k, _, v = kv.partition("=")
                env[k] = v
            se = s.get("environment") or {}
            if isinstance(se, dict):
                env.update({str(k): str(v) for k, v in se.items() if v is not None})
            portvars = {}
            for k, v in env.items():
                if _re.fullmatch(r"(?:[A-Z0-9]+_)*PORT", k.upper()) and v.strip().isdigit() and 0 < int(v) < 65536:
                    portvars[int(v)] = k
            for port in portvars:
                if (port, "tcp") not in want and (port, "udp") not in want:
                    want.add((port, "tcp?"))
            # this deployment's own host-network containers hold their ports now; a redeploy gives them back
            if any(c.get("hostnet") and mine(c["project"]) for c in cts):
                continue
            hosts = [c["name"] for c in cts if c.get("hostnet") and not mine(c["project"])]
            for port, proto in sorted(want):
                for pr in (("tcp", "udp") if proto == "tcp?" else (proto,)):
                    key = (port, pr)
                    owner = next((c["name"] for c in cts if key in c["ports"] and not mine(c["project"])), "")
                    if owner or key in listen or (port >= 1024 and _held(port, pr)):
                        issues.append({"code": "port_host", "kind": "warn", "svc": sn, "port": port, "proto": pr,
                                       "owner": owner, "hostnet": hosts[:4], "kernel": not owner and key not in listen,
                                       "var": portvars.get(port, "")})
                        break
        # room for the downloads: what the registries say the new images weigh (compressed), unpacked to about 2.5
        # times that on disk, against the free space where Docker keeps its images. A full disk stops every app.
        dl = sum(int(c.get("size") or 0) for c in icfg.values() if c and not c.get("local"))
        if dl:
            rc, root, _ = _run(["docker", "info", "--format", "{{.DockerRootDir}}"], 15)
            try:
                free = _shutil.disk_usage(root.strip() if rc == 0 and root.strip() else "/").free
            except OSError:
                free = _shutil.disk_usage("/").free
            need = int(dl * 2.5)
            if need > free or need + (1 << 30) > free:
                issues.append({"code": "disk_low", "kind": "bad" if need > free else "warn", "download": dl, "need": need, "free": free})
        # ./folders next to the compose file are made when the file is saved, by the signed-in user: the ones a service
        # running as another user writes to are handed to that user at deploy (rel_owner: known number, rel_pending: a
        # user name looked up in the image after the download)
        rel_owner, rel_pending = {}, {}

        def rel_of(src):
            for root in (tmp, pdir, sdir):
                if root and (src == root or src.startswith(root + "/")):
                    r = _os.path.relpath(src, root)
                    return r if r in rel_dirs else None
            return None
        # services that run as a non-root user: user: 1000 (or 1000:1000, or a name), PUID/PGID, which LinuxServer-style
        # images switch to after starting, or else the USER the image itself sets (Grafana's 472, nobody, node...):
        # can they write where they mount? A name is looked up in the image's own /etc/passwd, without running it.
        me = _os.getuid()
        for sn, s in services.items():
            ref = (s.get("image") or "").strip()
            spec, via = str(s.get("user") or "").strip(), "user"
            if not spec:
                ev = s.get("environment") or {}
                if isinstance(ev, list):
                    ev = dict(x.split("=", 1) for x in ev if "=" in x)
                pu, pg = str(ev.get("PUID") or "").strip(), str(ev.get("PGID") or "").strip()
                if _re.match(r"^\d+$", pu) and (not pg or _re.match(r"^\d+$", pg)):
                    spec, via = pu + (":" + pg if pg else ""), "puid"
            if not spec:
                spec, via = ((icfg.get(ref) or {}).get("user") or "").strip(), "image"
            if not spec or spec.split(":")[0] in ("0", "root"):
                continue
            um = _re.match(r"^(\d+)(?::(\d+))?$", spec)
            if not um:
                ids = _user_ids(ref, spec) if (icfg.get(ref) or {}).get("local") else None
                if ids:
                    um = _re.match(r"^(\d+)(?::(\d+))?$", ids)
                else:
                    # a user name in an image that isn't downloaded yet: its number is looked up when deploying
                    srcs = {(m.get("source") or "").rstrip("/") or "/" for m in s.get("volumes") or [] if m.get("type") == "bind" and not m.get("read_only")}
                    for i in issues:
                        if i.get("code") in ("dir", "dir_needed") and i.get("path") in srcs:
                            i.update(runs_as=spec, runs_svc=sn, me=me, uid=None, gid=None, via=via, image=ref)
                    for src in srcs:
                        r = rel_of(src)
                        if r:
                            rel_pending[r] = [ref, spec]
                    continue
            if not um or um.group(1) == "0":
                continue
            uid, gid = int(um.group(1)), (int(um.group(2)) if um.group(2) else None)
            u = spec if via == "user" and spec == "%s" % um.group(0) else "%d:%d" % (uid, gid if gid is not None else uid)
            if via == "image" or not _re.match(r"^\d", spec):
                u = "%s (%d:%d)" % (spec, uid, gid if gid is not None else uid) if spec != um.group(0) else u
            for m in s.get("volumes") or []:
                if m.get("read_only"):
                    continue
                if m.get("type") == "volume":
                    v = (cfg.get("volumes") or {}).get(m.get("source")) or {}
                    real = v.get("name") or m.get("source")
                    # a new volume takes the owner of the image's own folder, so the image's own user (and PUID
                    # images, which fix their folders) can write to it: only a user: line can go against that
                    if real and not v.get("external") and real not in vols and via == "user":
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
                            try:
                                empty = not _os.listdir(src)
                            except OSError:
                                empty = False
                            issues.append({"code": "bind_perm", "kind": "warn", "svc": sn, "path": src, "user": u, "uid": uid,
                                           "gid": gid if gid is not None else uid, "owner": owner, "via": via, "empty": empty})
                    elif uid != me:
                        r = rel_of(src)
                        if r:
                            rel_owner[r] = "%d:%d" % (uid, gid if gid is not None else uid)
                        for i in issues:
                            if i.get("code") in ("dir", "dir_needed") and i.get("path") == src:
                                i.update(runs_as=u, runs_svc=sn, me=me, uid=uid, gid=gid if gid is not None else uid, via=via, image=ref)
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
                # only the files a Pi Pilot deploy writes, and nothing running under that name: most likely a new
                # deploy that failed, which the user may replace (backups or other files: never)
                try:
                    extra = set(_os.listdir(left)) - {"docker-compose.yml", OVERRIDE, ".env"}
                except OSError:
                    extra = {"?"}
                issues.append({"code": "dir_used", "kind": "bad", "path": left,
                               "replace": not extra and not any(c["project"] == name for c in cts)})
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
        # where each image keeps its data (its VOLUME lines): a mount one letter off, like /backup for /backups, leaves
        # the data in an unnamed Docker volume instead of the folder the file names
        for sn, s in services.items():
            ref = (s.get("image") or "").strip()
            if not ref or s.get("build") or not s.get("volumes"):
                continue
            paths = (icfg.get(ref) or {}).get("volumes") or []
            targets = [(m.get("target") or "").rstrip("/") or "/" for m in s.get("volumes") or []]
            covered = lambda pth: any(pth == t or pth.startswith(t.rstrip("/") + "/") for t in targets)
            for want in paths:
                want = want.rstrip("/") or "/"
                if covered(want):
                    continue
                for m in s.get("volumes") or []:
                    t = (m.get("target") or "").rstrip("/")
                    if not t or t in paths or covered_by_decl(t, paths):
                        continue
                    if _close_path(t, want):
                        issues.append({"code": "img_vol", "kind": "warn", "svc": sn, "target": t, "want": want,
                                       "source": m.get("source") or "", "image": ref})
                        break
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
                   "img_svcs": {}, "rel_dirs": sorted(set(rel_dirs)), "rel_owner": rel_owner, "rel_pending": rel_pending}
        for sn, sv in services.items():
            if sv.get("image") and not sv.get("build"):
                summary["img_svcs"].setdefault(sv["image"].strip(), []).append(sn)
        return {"docker_ok": True, "issues": issues, "summary": summary}
    finally:
        _shutil.rmtree(tmp, ignore_errors=True)


def _image_cfg(ref, arch, variant, t_end):
    """{"volumes": [...], "user": "...", "local": bool} for an image, or None when it can't be read in time."""
    rc, out, _ = _run(["docker", "image", "inspect", "--format", "{{json .Config}}", ref], 15)
    if rc == 0:
        try:
            cf = _json.loads(out.strip() or "null") or {}
            return {"volumes": sorted((cf.get("Volumes") or {}).keys()), "user": str(cf.get("User") or ""), "local": True,
                    "ports": sorted((cf.get("ExposedPorts") or {}).keys()), "env": [str(x) for x in cf.get("Env") or []][:200]}
        except ValueError:
            return None
    if _time.time() < t_end:
        c = image_config(ref, arch, variant)
        if c:
            c["local"] = False
        return c
    return None


def _user_ids(ref, spec):
    """'uid:gid' for a user spec (name, name:group, uid:group) as the image itself defines its users, read from its
    /etc/passwd and /etc/group without running it: the image must be on the server. None when it can't be told."""
    name, _, grp = spec.partition(":")
    files = {}
    rc, cid, _ = _run(["docker", "create", "--network", "none", "--entrypoint", "/pp-none", ref], 30)
    cid = cid.strip()
    if rc != 0 or not _re.match(r"^[0-9a-f]{12,64}$", cid):
        return None
    try:
        for f in ("passwd", "group"):
            pr = _sp.run(["docker", "cp", cid + ":/etc/" + f, "-"], capture_output=True, timeout=20)
            if pr.returncode == 0 and len(pr.stdout) < 2_000_000:
                try:
                    with _tar.open(fileobj=_io.BytesIO(pr.stdout)) as t:
                        m = next((x for x in t.getmembers() if x.isfile()), None)
                        files[f] = t.extractfile(m).read().decode("utf-8", "replace") if m else ""
                except _tar.TarError:
                    pass
    finally:
        _run(["docker", "rm", "-f", cid], 20)
    rows = lambda f: [ln.split(":") for ln in files.get(f, "").splitlines() if ln and not ln.startswith("#")]
    uid = gid = None
    if name.isdigit():
        uid = int(name)
        row = next((r for r in rows("passwd") if len(r) > 3 and r[2] == name), None)
    else:
        row = next((r for r in rows("passwd") if len(r) > 3 and r[0] == name), None)
        if row and row[2].isdigit():
            uid = int(row[2])
    if row and len(row) > 3 and row[3].isdigit():
        gid = int(row[3])
    if grp:
        if grp.isdigit():
            gid = int(grp)
        else:
            g = next((r for r in rows("group") if len(r) > 2 and r[0] == grp and r[2].isdigit()), None)
            gid = int(g[2]) if g else gid
    if uid is None:
        return None
    return "%d:%d" % (uid, gid if gid is not None else uid)


def act_imguser(a):
    """The numbers of the user an image runs as (its own USER, or the spec given), once it is on the server."""
    ref, spec = a["image"], str(a.get("user") or "").strip()
    if not spec:
        rc, out, _ = _run(["docker", "image", "inspect", "--format", "{{.Config.User}}", ref], 15)
        if rc != 0:
            return {"error": "The image isn't on the server"}
        spec = out.strip()
    if not spec or spec.split(":")[0] in ("0", "root"):
        return {"user": ""}
    m = _re.match(r"^(\d+)(?::(\d+))?$", spec)
    if m:
        return {"user": "%s:%s" % (m.group(1), m.group(2) or m.group(1))}
    ids = _user_ids(ref, spec)
    return {"user": ids} if ids else {"error": "Couldn't find user %s in the image" % spec}


def covered_by_decl(t, paths):
    """A mount inside one of the image's data folders is meant for it, not a near miss."""
    return any(t.startswith(p.rstrip("/") + "/") for p in paths)


def _close_path(a, b):
    """/backup and /backups, /config and /confg: same folder above, names one or two letters apart."""
    if _os.path.dirname(a) != _os.path.dirname(b):
        return False
    x, y = _os.path.basename(a), _os.path.basename(b)
    if not x or not y or x == y or min(len(x), len(y)) < 3:
        return False
    if x.rstrip("s") == y.rstrip("s"):
        return True
    prev = list(range(len(y) + 1))
    for i, cx in enumerate(x, 1):
        cur = [i]
        for j, cy in enumerate(y, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (cx != cy)))
        prev = cur
    return prev[-1] <= (1 if min(len(x), len(y)) < 6 else 2)


# ports other common services expect: never offered, even when free (8770 is Pi Pilot itself)
WELL_KNOWN = {20, 21, 22, 23, 25, 53, 67, 68, 69, 110, 111, 123, 135, 137, 138, 139, 143, 161, 162, 389, 445, 465, 514,
              515, 587, 631, 636, 873, 993, 995, 1433, 1521, 2049, 2375, 2376, 3306, 3389, 5353, 5432, 5900, 6379, 8770, 27017}


def _free(port, cts, listen, avoid=()):
    """The free port nearest to the busy one: one above, then one below, then two above... (80 -> 81, 443 -> 444,
    8080 -> 8081), skipping ports in use, ports this file already uses or was offered, and well-known service ports."""
    used = {p for c in cts for p, _ in c["ports"]} | {p for p, _ in listen} | set(avoid)
    for d in range(1, 1000):
        for cand in (port + d, port - d):
            if 0 < cand < 65536 and cand not in used and cand not in WELL_KNOWN and not (cand >= 1024 and _held(cand, "tcp")) \
                    and not (cand >= 1024 and _held(cand, "udp")):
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
    fn = {"read": act_read, "check": act_check, "save": act_save, "mkdir": act_mkdir, "restore": act_restore,
          "imguser": act_imguser}[req["do"]]
    print(_json.dumps(fn(req)))
