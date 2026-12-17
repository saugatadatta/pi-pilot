"""Network: addresses, routes, Wi-Fi, listening ports, latency, speed test; and the basic firewall."""
import asyncio
import ipaddress
import json
import os
import re
import time

from host import host, q
from jobs import jobs, store
from web import HTTPError, json_response

HERE = os.path.dirname(os.path.abspath(__file__))
# Pi Pilot's own firewall table never blocks these. That is not "opening" them: a block anywhere else
# (fwknopd, ufw, the provider's firewall) still wins, so fwknop stays in charge of SSH.
ALWAYS_OPEN = {22: "Pi Pilot connects through SSH; this firewall leaves it to the server's own rules, such as fwknop", 8770: "This app"}
DEFAULT_BLOCK = {20241}
KNOWN = {22: "SSH", 53: "DNS", 80: "Web", 443: "Secure Web", 5353: "Name Discovery (mDNS)", 8770: "Pi Pilot",
         9443: "Portainer Web", 8000: "Portainer Edge Agent", 9000: "Portainer (Old Port)", 20241: "cloudflared Metrics",
         8765: "RouterDash", 631: "Printing", 445: "File Sharing", 139: "File Sharing", 5900: "Remote Desktop (VNC)",
         3389: "Remote Desktop", 1883: "MQTT", 8123: "Home Assistant", 51820: "WireGuard VPN", 41641: "Tailscale VPN"}
FW_FILE = "/etc/pipilot/firewall.nft"
FW_UNIT = "pipilot-firewall.service"
UNDO = "pipilot-fw-undo"


async def listeners():
    r = await host.run("ss -tulnpH", sudo=True, timeout=15)
    out = {}
    for ln in r.out.splitlines():
        p = ln.split()
        if len(p) < 5:
            continue
        proto, local = p[0], p[4]
        addr, _, port = local.rpartition(":")
        if not port.isdigit():
            continue
        addr = addr.strip("[]").split("%")[0]
        try:
            loop = ipaddress.ip_address(addr).is_loopback
        except ValueError:
            loop = addr in ("localhost",)
        procs = re.findall(r'\("([^"]+)"', ln)
        key = (proto, int(port))
        e = out.setdefault(key, {"proto": proto, "port": int(port), "addrs": set(), "procs": set(), "local_only": True})
        e["addrs"].add(addr)
        e["procs"].update(procs)
        if not loop:
            e["local_only"] = False
    return out


async def published():
    r = await host.run("docker ps --format '{{.Names}}\t{{.Ports}}' 2>/dev/null", timeout=15)
    pub = {}
    for ln in r.out.splitlines():
        name, _, ports = ln.partition("\t")
        for m in re.finditer(r"(?:[\d.]+|\[::\]|::):(\d+)->(\d+)/(tcp|udp)", ports):
            pub.setdefault((m.group(3), int(m.group(1))), {"container": name, "inside": int(m.group(2))})
    return pub


def lan_of(addrs, iface):
    nets = []
    for a in addrs:
        if a.get("ifname") != iface:
            continue
        for ai in a.get("addr_info", []):
            if ai.get("scope") == "global":
                try:
                    nets.append(str(ipaddress.ip_interface(f"{ai['local']}/{ai['prefixlen']}").network))
                except ValueError:
                    pass
    return nets


def plain_route(r, names):
    dst, dev, via = r.get("dst", ""), r.get("dev", ""), r.get("gateway")
    if dst == "default":
        return {"dest": "Everything Else (Internet)", "to": "Home Router", "via": f"{via} on {dev}", "raw": f"default via {via} dev {dev}"}
    what = names.get(dev)
    if dev.startswith("docker0") or dev.startswith("br-"):
        to = f"Containers On {what}" if what else "A Docker Network"
    elif dev.startswith("wlan") or dev.startswith("eth"):
        to = "Devices On The Home Network"
    elif dev == "lo":
        to = "This Server Itself"
    else:
        to = dev
    return {"dest": dst, "to": to, "via": f"{dev} · direct" if not via else f"{via} on {dev}", "raw": f"{dst} dev {dev}" + (f" via {via}" if via else ""),
            "down": "linkdown" in r.get("flags", [])}


async def wifi_info(iface):
    r = await host.run(f"""/usr/sbin/iw dev {q(iface)} link 2>/dev/null; echo '#INFO'; /usr/sbin/iw dev {q(iface)} info 2>/dev/null; echo '#PS'; /usr/sbin/iw dev {q(iface)} get power_save 2>/dev/null
echo '#NM'; nmcli -t -f GENERAL.CONNECTION,IP4.DNS device show {q(iface)} 2>/dev/null""", timeout=15)
    link, _, rest = r.out.partition("#INFO")
    info, _, rest = rest.partition("#PS")
    ps, _, nm = rest.partition("#NM")
    w = {}
    m = re.search(r"SSID: (.+)", link)
    w["ssid"] = m.group(1).strip() if m else None
    for k, rx in (("freq", r"freq: ([\d.]+)"), ("signal", r"signal: (-?\d+)"), ("rx", r"rx bitrate: ([\d.]+)"), ("tx", r"tx bitrate: ([\d.]+)")):
        m = re.search(rx, link)
        w[k] = float(m.group(1)) if m else None
    m = re.search(r"channel (\d+) \((\d+) MHz\), width: (\d+) MHz", info)
    if m:
        w["channel"], w["width"] = int(m.group(1)), int(m.group(3))
    m = re.search(r"txpower ([\d.]+) dBm", info)
    w["txpower"] = float(m.group(1)) if m else None
    w["powersave"] = "on" in ps.lower() if ps.strip() else None
    m = re.search(r"tx bitrate: [\d.]+ MBit/s (.*)", link)
    w["mode"] = m.group(1).strip() if m else ""
    w["band"] = ("2.4 GHz" if w["freq"] and w["freq"] < 3000 else "5 GHz" if w["freq"] and w["freq"] < 5925 else "6 GHz") if w["freq"] else None
    return w


async def network_data():
    r = await host.run("""ip -j addr; echo '#R4'; ip -j route; echo '#R6'; ip -j -6 route; echo '#DNS'; grep -E '^nameserver' /etc/resolv.conf
echo '#NETS'; docker network ls -q 2>/dev/null | xargs -r docker network inspect 2>/dev/null; echo '#HOST'; hostname""", timeout=20)
    a, _, rest = r.out.partition("#R4")
    r4, _, rest = rest.partition("#R6")
    r6, _, rest = rest.partition("#DNS")
    dns, _, rest = rest.partition("#NETS")
    nets_txt, _, hostname = rest.partition("#HOST")

    def j(t, d):
        try:
            return json.loads(t.strip() or "null") or d
        except ValueError:
            return d
    addrs, routes4, routes6, nets = j(a, []), j(r4, []), j(r6, []), j(nets_txt, [])
    bridge_names = {}
    dnets = []
    for n in nets:
        opts = n.get("Options") or {}
        dev = opts.get("com.docker.network.bridge.name") or ("br-" + n["Id"][:12] if n.get("Driver") == "bridge" and n.get("Name") != "bridge" else "docker0" if n.get("Name") == "bridge" else "")
        bridge_names[dev] = n.get("Name")
        sub = [c.get("Subnet") for c in (n.get("IPAM") or {}).get("Config") or [] if c.get("Subnet")]
        dnets.append({"name": n.get("Name"), "driver": n.get("Driver"), "dev": dev, "subnets": sub, "internal": n.get("Internal"),
                      "containers": sorted(c.get("Name") for c in (n.get("Containers") or {}).values())})
    default = next((x for x in routes4 if x.get("dst") == "default"), {})
    iface = default.get("dev", "wlan0")
    ifaces = []
    for x in addrs:
        name = x.get("ifname", "")
        if name.startswith("veth"):
            continue
        ifaces.append({"name": name, "state": x.get("operstate"), "mac": x.get("address"), "mtu": x.get("mtu"),
                       "addrs": [f"{i['local']}/{i['prefixlen']}" for i in x.get("addr_info", []) if i.get("scope") != "link"],
                       "docker": bridge_names.get(name)})
    pi_ip = next((i.split("/")[0] for f in ifaces if f["name"] == iface for i in f["addrs"] if ":" not in i), None)
    plain = [plain_route(x, bridge_names) for x in routes4 if x.get("type", "unicast") == "unicast"]
    plain6 = [{"dest": x.get("dst"), "via": x.get("gateway") or "direct", "dev": x.get("dev")} for x in routes6 if not x.get("dev", "").startswith("veth")]
    wifi = await wifi_info(iface) if iface.startswith("wl") else None
    pub = await published()
    return {"iface": iface, "ip": pi_ip, "gateway": default.get("gateway"), "hostname": hostname.strip(), "lan": lan_of(addrs, iface),
            "dns": [d.split()[1] for d in dns.splitlines() if len(d.split()) > 1], "interfaces": ifaces, "routes": plain, "routes6": plain6,
            "wifi": wifi, "docker_networks": dnets,
            "published": [{"host": p, "proto": pr, **v} for (pr, p), v in sorted(pub.items(), key=lambda kv: kv[0][1])],
            "speed": store.get("speed"), "latency": store.get("latency")}


# ---------------- firewall ----------------
def fw_ruleset(open_tcp, open_udp, block_fwd):
    tcp = ", ".join(str(p) for p in sorted(set(open_tcp) | set(ALWAYS_OPEN)))
    udp = ", ".join(str(p) for p in sorted(set(open_udp) | {5353}))
    lines = ["table inet pipilot {}", "delete table inet pipilot", "table inet pipilot {", "  counter dropped {}",
             "  chain input {", "    type filter hook input priority filter - 5; policy accept;",
             '    iif "lo" accept', "    ct state established,related accept", "    ct state invalid drop",
             "    meta l4proto { icmp, ipv6-icmp } accept", "    udp sport 67 udp dport 68 accept", "    udp sport 547 udp dport 546 accept",
             '    iifname "docker0" accept', '    iifname "br-*" accept',
             f"    tcp dport {{ {tcp} }} accept", f"    udp dport {{ {udp} }} accept",
             '    counter name "dropped" drop', "  }"]
    lines += ["  chain forward {", "    type filter hook forward priority filter - 5; policy accept;"]
    if block_fwd:
        lines.append(f"    ct status dnat meta l4proto tcp ct original proto-dst {{ {', '.join(str(p) for p in sorted(block_fwd))} }} counter drop")
    lines += ["  }", "}"]
    return "\n".join(lines) + "\n"


async def fw_state():
    r = await host.run(f"""nft -j list table inet pipilot >/dev/null 2>&1 && echo active=1 || echo active=0
echo enabled=$(systemctl is-enabled {FW_UNIT} 2>/dev/null)
echo undo=$(systemctl is-active {UNDO}.timer 2>/dev/null)
echo dropped=$(nft -j list counter inet pipilot dropped 2>/dev/null | grep -oE '"packets": [0-9]+' | grep -oE '[0-9]+$')
echo in_policy=$(iptables -S INPUT 2>/dev/null | head -1 | awk '{{print $3}}')
echo fwd_policy=$(iptables -S FORWARD 2>/dev/null | head -1 | awk '{{print $3}}')
echo nft_version=$(nft --version 2>/dev/null | awk '{{print $2}}')
echo ufw=$(command -v ufw >/dev/null && ufw status 2>/dev/null | head -1)""", sudo=True, timeout=20)
    s = dict(ln.split("=", 1) for ln in r.out.splitlines() if "=" in ln)
    return {"active": s.get("active") == "1", "persistent": s.get("enabled") == "enabled", "pending_undo": s.get("undo") == "active",
            "undo_left": max(0, round(60 - (time.time() - (store.get("fw_pending") or 0)))) if s.get("undo") == "active" else None, "dropped": int(s.get("dropped") or 0), "input_policy": s.get("in_policy") or "ACCEPT",
            "forward_policy": s.get("fwd_policy") or "ACCEPT", "nft": s.get("nft_version"), "ufw": s.get("ufw") or None}


async def fw_ports():
    ls, pub = await listeners(), await published()
    choice = (store.get("firewall") or {}).get("ports", {})
    rows = []
    for (proto, port), e in sorted(ls.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if e["local_only"] or not proto.startswith(("tcp", "udp")):
            continue
        proto = "tcp" if proto.startswith("tcp") else "udp"
        if proto == "udp" and (port in (68, 546, 323) or port >= 32768):
            continue   # DHCP/NTP clients and short-lived outgoing sockets, not services
        pb = pub.get((proto, port))
        procs = sorted(p for p in e["procs"] if p != "docker-proxy")
        name = KNOWN.get(port) or (pb["container"] if pb else None) or (procs[0] if procs else "Unknown")
        key = f"{proto}/{port}"
        allow = choice.get(key, port not in DEFAULT_BLOCK)
        locked = port in ALWAYS_OPEN and proto == "tcp"
        if locked:
            allow = True
        if locked:
            advice, tone = f"Keep. {ALWAYS_OPEN[port]}.", "ok"
        elif port in DEFAULT_BLOCK:
            advice, tone = "Should only be reachable on the server itself.", "bad"
        elif port == 8000:
            advice, tone = "Not used unless you run Portainer Edge; could be closed.", "warn"
        elif name == "Unknown":
            advice, tone = "Find out what this is before leaving it open.", "warn"
        else:
            advice, tone = "Fine for home use.", "ok"
        if not any(r["port"] == port and r["proto"] == proto for r in rows):
            rows.append({"port": port, "proto": proto, "key": key, "name": name, "procs": procs, "container": pb["container"] if pb else None,
                         "docker": bool(pb), "allow": allow, "locked": locked, "advice": advice, "tone": tone,
                         "all": "0.0.0.0" in e["addrs"] or "::" in e["addrs"] or "*" in e["addrs"]})
    return rows


async def fw_apply(rows):
    open_tcp = [r["port"] for r in rows if r["proto"] == "tcp" and r["allow"] and not r["docker"]]
    open_udp = [r["port"] for r in rows if r["proto"] == "udp" and r["allow"] and not r["docker"]]
    block_fwd = [r["port"] for r in rows if r["docker"] and not r["allow"] and r["proto"] == "tcp"]
    rules = fw_ruleset(open_tcp, open_udp, block_fwd)
    unit = f"""[Unit]
Description=Pi Pilot basic firewall
After=network-pre.target
Before=network.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f {FW_FILE}
ExecStop=-/usr/sbin/nft delete table inet pipilot

[Install]
WantedBy=multi-user.target
"""
    await host.run(f"mkdir -p /etc/pipilot && cat > {FW_FILE}.new", sudo=True, input=rules, timeout=15, check=True, what="Write rules")
    r = await host.run(f"nft -c -f {FW_FILE}.new", sudo=True, timeout=15)
    if not r.ok:
        raise HTTPError(400, "The rules didn't check out: " + (r.err or r.out).strip()[-300:])
    await host.run(f"mv {FW_FILE}.new {FW_FILE} && cat > /etc/systemd/system/{FW_UNIT} && systemctl daemon-reload", sudo=True, input=unit,
                   timeout=20, check=True, what="Install firewall service")
    return rules


def register(app):
    @app.route("GET", "/api/network")
    async def network(req):
        return json_response(await network_data())

    @app.route("POST", "/api/network/latency")
    async def latency(req):
        d = await network_data()
        targets = [("Home Router", d["gateway"]), ("Cloudflare DNS", "1.1.1.1"), ("Google DNS", "8.8.8.8")]
        cmd = "; ".join(f"echo '#{i}'; ping -n -c 5 -i 0.2 -W 2 {q(ip)} 2>&1 | tail -2" for i, (_, ip) in enumerate(targets) if ip)
        r = await host.run(cmd, timeout=30)
        out = []
        for i, (name, ip) in enumerate(targets):
            seg = r.out.split(f"#{i}")[1].split("#")[0] if f"#{i}" in r.out else ""
            m = re.search(r"= ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+)", seg)
            loss = re.search(r"(\d+)% packet loss", seg)
            out.append({"name": name, "ip": ip, "min": float(m.group(1)) if m else None, "avg": float(m.group(2)) if m else None,
                        "max": float(m.group(3)) if m else None, "jitter": float(m.group(4)) if m else None, "loss": int(loss.group(1)) if loss else 100})
        res = {"at": time.time(), "targets": out}
        store.put("latency", res)
        return json_response(res)

    @app.route("POST", "/api/network/speedtest")
    async def speedtest(req):
        d = await network_data()
        iface = d["iface"]

        async def run(job):
            with open(os.path.join(HERE, "speed_remote.py")) as f:
                script = f.read()
            job.set(phase="connect", sec=0, of=12, mbps=0, down=None, up=None)
            p = await host.process(f"python3 -u - {q(iface)} 12", stdin_text=script)
            job.cancel_hook = p.close
            try:
                async for ln in p.lines():
                    try:
                        ev = json.loads(ln)
                    except ValueError:
                        job.log(ln)
                        continue
                    e = ev.pop("event", "")
                    if e == "server":
                        job.log(f"Server: {ev['sponsor']} {ev['name']}, ping {ev['ping']} ms")
                        job.set(server=f"{ev['sponsor']} {ev['name']}", ping=ev["ping"])
                    elif e == "tick":
                        job.set(phase=ev["phase"], sec=ev["sec"], of=ev["of"], mbps=ev["mbps"])
                    elif e == "result":
                        store.put("speed", ev)
                        job.set(phase="done", down=ev["down"]["steady"], up=ev["up"]["steady"])
                        job.log(f"Download {ev['down']['steady']} Mbit/s, upload {ev['up']['steady']} Mbit/s, ping under load {ev['down']['ping_load']} ms")
                        return ev
                    elif e == "error":
                        raise RuntimeError(ev.get("message"))
                err = await p.stderr()
                raise RuntimeError((err or "The speed test stopped").strip().splitlines()[-1])
            finally:
                p.close()
        job = jobs.start("speedtest", "Speed Test", run)
        return json_response({"job": job.id})

    # ---------------- firewall ----------------
    @app.route("GET", "/api/firewall")
    async def firewall(req):
        st, rows = await asyncio.gather(fw_state(), fw_ports())
        return json_response({**st, "ports": rows})

    @app.route("POST", "/api/firewall/port")
    async def fw_port(req):
        b = await req.json()
        key, allow = str(b.get("key", "")), bool(b.get("allow"))
        if not re.fullmatch(r"(tcp|udp)/\d{1,5}", key):
            raise HTTPError(400, "Bad port")
        if int(key.split("/")[1]) in ALWAYS_OPEN and not allow:
            raise HTTPError(403, "Pi Pilot's firewall doesn't block this port: " + ALWAYS_OPEN[int(key.split("/")[1])])
        cfg = store.get("firewall") or {}
        cfg.setdefault("ports", {})[key] = allow
        store.put("firewall", cfg)
        st = await fw_state()
        if st["active"]:
            await fw_apply(await fw_ports())
            await host.run(f"systemctl reload-or-restart {FW_UNIT} 2>/dev/null || nft -f {FW_FILE}", sudo=True, timeout=20, check=True, what="Reload firewall")
        return json_response({"ok": True, "applied": st["active"]})

    @app.route("POST", "/api/firewall/enable")
    async def fw_enable(req):
        rows = await fw_ports()
        rules = await fw_apply(rows)
        # load now, and take it away again in 60 s unless the browser confirms it can still reach us
        await host.run(f"systemctl stop {UNDO}.timer 2>/dev/null; systemctl reset-failed {UNDO}.service 2>/dev/null; "
                       f"nft -f {FW_FILE} && systemd-run --quiet --unit={UNDO} --on-active=60 "
                       f"/bin/sh -c 'nft delete table inet pipilot; systemctl disable {FW_UNIT}'",
                       sudo=True, timeout=20, check=True, what="Turn on firewall")
        store.put("fw_pending", time.time())
        return json_response({"ok": True, "pending": True, "seconds": 60, "rules": rules})

    @app.route("POST", "/api/firewall/confirm")
    async def fw_confirm(req):
        r = await host.run(f"systemctl is-active {UNDO}.timer", sudo=True, timeout=10)
        if r.out.strip() != "active":
            raise HTTPError(409, "Too late: the firewall was already turned off again")
        await host.run(f"systemctl stop {UNDO}.timer; systemctl enable {FW_UNIT}", sudo=True, timeout=20, check=True, what="Keep firewall")
        return json_response({"ok": True})

    @app.route("POST", "/api/firewall/disable")
    async def fw_disable(req):
        await host.run(f"systemctl stop {UNDO}.timer 2>/dev/null; systemctl disable --now {FW_UNIT} 2>/dev/null; nft delete table inet pipilot 2>/dev/null; true",
                       sudo=True, timeout=20)
        return json_response({"ok": True})

    @app.route("GET", "/api/firewall/rules")
    async def fw_rules(req):
        r = await host.run("nft list table inet pipilot 2>/dev/null || echo 'Basic firewall is off.'; echo; echo '# Docker and other rules'; iptables -S 2>/dev/null | head -80",
                           sudo=True, timeout=15)
        return json_response({"text": r.out})
