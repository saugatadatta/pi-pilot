"""Compose in Containers: read a deployment's compose file, check a file before it runs
(Docker Compose's own validator plus checks against the server), and deploy it as a job.
The work on the server is done by compose_remote.py; this side turns its findings into
plain words with line numbers, and runs the deploy steps with live output."""
import asyncio
import json
import logging
import os
import posixpath
import re
import time

import imgcheck
from host import host, q, HostError, with_arg
from api_docker import pull_one
from ctx import current
from jobs import jobs, store
from autoupd import SELF_ID
from web import HTTPError, json_response

HERE = os.path.dirname(os.path.abspath(__file__))
NAME_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")
ENV_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
MAX_YAML = 96 * 1024
OVERRIDE = "pi-pilot.labels.yml"
LABEL = "io.pi-pilot.stack"
log = logging.getLogger("pipilot.compose")
STEPS = ["Check File", "Save To Server", "Pull Images", "Networks And Volumes", "Start Containers", "Wait Until Running"]


def _script():
    src = open(imgcheck.__file__, encoding="utf-8").read().split('\nif __name__ == "__main__":', 1)[0]
    return src + "\n\n" + open(os.path.join(HERE, "compose_remote.py"), encoding="utf-8").read()


async def remote(req, timeout=120):
    payload = json.dumps(req)
    if len(payload) > 120 * 1024:
        raise HTTPError(413, "The compose file is too big")
    r = await host.run("python3 -I -", input=with_arg(_script(), payload), timeout=timeout, what="compose helper")
    if r.rc == 127 or "python3: not found" in r.err:
        raise HTTPError(502, "This server has no python3, which Compose checks need")
    try:
        return json.loads(r.out.strip().splitlines()[-1])
    except (ValueError, IndexError) as e:
        raise HTTPError(502, "The compose helper failed: " + (r.err or r.out).strip()[-300:]) from e


# ---------------- what deployments exist ----------------
async def projects():
    """{project: {by, dir, files, containers, portainer}} from the containers' compose labels."""
    r = await host.run("ids=$(docker ps -aq); [ -n \"$ids\" ] && docker inspect --format '{{json .Name}}\t{{json .Config.Image}}\t{{json .Config.Labels}}' $ids", timeout=25)
    out, portainer = {}, False
    for ln in r.out.splitlines():
        try:
            n, img, lab = (json.loads(x) for x in ln.split("\t"))
        except ValueError:
            continue
        if "portainer/portainer" in (img or ""):
            portainer = True
        lab = lab or {}
        p = lab.get("com.docker.compose.project")
        if not p:
            continue
        d = out.setdefault(p, {"dir": lab.get("com.docker.compose.project.working_dir", ""), "files": [f for f in (lab.get("com.docker.compose.project.config_files") or "").split(",") if f],
                               "containers": [], "pp": False})
        d["containers"].append(n.lstrip("/"))
        d["pp"] = d["pp"] or LABEL in lab
    for d in out.values():
        d["by"] = "pp" if d["pp"] else ("portainer" if portainer and d["dir"].startswith("/data/compose/") else "compose")
    return out


# ---------------- deploy history (kept in Pi Pilot's own store, per server) ----------------
HIST_KEEP, HIST_LINES = 20, 4000


def _hkey(name):
    return f"deploys-{name}"


def save_history(job, name, state, error=None, extra=None, yml=None):
    lines = list(job.lines[-HIST_LINES:]) + ([extra] if extra else [])
    # the compose file this run used is kept with it (never the .env values), only readable by admins
    rec = {"id": job.id, "title": job.title, "state": state, "error": error, "started": job.started,
           "ended": time.time(), "mode": (job.meta or {}).get("mode"), "lines": lines,
           "yml": yml if isinstance(yml, str) and len(yml) <= 200_000 else None}
    try:
        h = [x for x in (store.get(_hkey(name)) or []) if x.get("id") != job.id]
        h.insert(0, rec)
        store.put(_hkey(name), h[:HIST_KEEP], private=True)
    except Exception:  # noqa: BLE001  (history must never break a deploy)
        pass


async def deploy_saved(job, name, yml, env, p, opts, old=None):
    try:
        res = await do_deploy(job, name, yml, env, p, opts, old)
    except asyncio.CancelledError:
        save_history(job, name, "cancelled", "Cancelled", yml=yml)
        raise
    except Exception as e:  # noqa: BLE001
        save_history(job, name, "failed", str(e), f"Error: {e}", yml=yml)
        raise
    save_history(job, name, "ok", yml=yml)
    return res


# ---------------- whole deployments: stop, start, restart, delete ----------------
async def _stack(name):
    p = (await projects()).get(name)
    if not p:
        raise HTTPError(404, f"No deployment called {name} on this server")
    f = f"label=com.docker.compose.project={name}"
    r = await host.run(f"docker ps -a --filter {q(f)} --format '{{{{.ID}}}}\t{{{{.Names}}}}\t{{{{.State}}}}'; echo '--'; "
                       f"docker network ls --filter {q(f)} --format '{{{{.Name}}}}'; echo '--'; "
                       f"docker volume ls --filter {q(f)} --format '{{{{.Name}}}}'; echo '--'; "
                       f"docker volume ls --filter {q(f)} --filter {q('label=' + LABEL + '=' + name)} --format '{{{{.Name}}}}'", timeout=30)
    parts = (r.out + "\n").split("--\n")
    cts = [dict(zip(("id", "name", "state"), ln.split("\t"))) for ln in parts[0].splitlines() if ln.count("\t") == 2]
    nets = [x for x in (parts[1] if len(parts) > 1 else "").split() if x]
    every = [x for x in (parts[2] if len(parts) > 2 else "").split() if x]
    # Only volumes this deployment made in Pi Pilot can ever be offered for deletion. A volume that was already on
    # the server (from a Portainer stack of the same name, say) and that the deployment only uses is never offered.
    made = set((parts[3] if len(parts) > 3 else "").split())
    vols = [v for v in every if v in made]
    p = dict(p, borrowed=[v for v in every if v not in made])
    self_in = any(c["name"] == "pi-pilot" or (SELF_ID and SELF_ID.startswith(c["id"][:12])) for c in cts)
    return p, cts, nets, vols, self_in


async def _net_users(nets, mine):
    """{network: [containers of OTHER deployments attached to it]}: Docker can't remove a network that is still in use."""
    if not nets:
        return {}
    r = await host.run("docker network inspect -f '{{.Name}}|{{range .Containers}}{{.Name}} {{end}}' " + " ".join(q(n) for n in nets), timeout=30)
    out = {}
    for ln in r.out.splitlines():
        n, _, users = ln.partition("|")
        others = [u for u in users.split() if u not in mine]
        if others:
            out[n.strip()] = others
    return out


_CLAIMED = set()   # (server, deployment) pairs a request is working on right now, before or while its job runs


def _busy(name):
    j = next((j for j in jobs.jobs.values() if j.kind == "compose" and j.state == "running" and (j.meta or {}).get("name") == name), None)
    if j:
        raise HTTPError(409, f"{j.title} is still running. Wait for it to finish, then try again.")
    if (current().id, name) in _CLAIMED:
        raise HTTPError(409, f"Something else is already being done to {name}. Wait for it to finish, then try again.")
    if jobs.running("autoupdate"):
        # an update recreating containers at the same time could bring back what this removes, or undo what it deploys
        raise HTTPError(409, "Automatic Update is running on this server. Wait for it to finish, then try again.")
    if jobs.running("prune"):
        raise HTTPError(409, "Unused images are being removed on this server. Wait for it to finish, then try again.")


class _claim:
    """Holds a deployment for the length of one request. Checked and taken with no await in between, so two requests
    that arrive together can't both get through; a deploy's own job takes over the hold once it is running."""
    def __init__(self, name):
        self.key = (current().id, name)
        _busy(name)
        _CLAIMED.add(self.key)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        _CLAIMED.discard(self.key)


def _stack_view(name, p, cts, nets, vols, self_in, shared=None):
    return {"name": name, "by": p["by"], "dir": p["dir"], "containers": cts, "networks": nets, "volumes": vols, "borrowed_volumes": p.get("borrowed") or [],
            "shared_nets": shared or {},
            "self": self_in, "deletable": p["by"] == "pp" and not self_in,
            "running": sum(1 for c in cts if c["state"] in ("running", "paused", "restarting"))}

# ---------------- YAML line finder (block style, enough to point at the right line) ----------------
def _ind(s):
    return len(s) - len(s.lstrip(" "))


def _skip(s):
    t = s.strip()
    return not t or t.startswith("#")


def _block_end(L, k, ind):
    for j in range(k + 1, len(L)):
        if not _skip(L[j]) and _ind(L[j]) <= ind:
            return j
    return len(L)


KEY_RX = re.compile(r"""^\s*(?:-\s+)?["']?([^"':#]+?)["']?\s*:(?:\s|$)""")


def key_line(text, path):
    """1-based line of the last key in path that could be found (0 if none)."""
    L = text.split("\n")
    start, end, parent, best = 0, len(L), -1, 0
    for key in path:
        hit, child = None, None
        for k in range(start, end):
            if _skip(L[k]) or _ind(L[k]) <= parent:
                continue
            if child is None:
                child = _ind(L[k])          # only keys directly inside the parent count
            if _ind(L[k]) != child:
                continue
            m = KEY_RX.match(L[k]) if len(L[k]) <= 400 else None
            if m and m.group(1).strip() == str(key):
                hit = k
                break
        if hit is None:
            return best
        best, parent = hit + 1, _ind(L[hit])
        start, end = hit + 1, _block_end(L, hit, parent)
    return best


def find_in(text, path, needle):
    L = text.split("\n")
    k = key_line(text, path)
    if not k:
        return 0
    if needle in L[k - 1]:
        return k
    for j in range(k, _block_end(L, k - 1, _ind(L[k - 1]))):
        if needle in L[j]:
            return j + 1
    return k


def first_line(text, needle):
    for i, ln in enumerate(text.split("\n")):
        if needle in ln:
            return i + 1
    return 0


# ---------------- Docker Compose's own errors, in plain words ----------------
def docker_issue(text, msg):
    m = re.search(r"line (\d+)", msg)
    line = int(m.group(1)) if m else 0
    path = None
    pm = re.search(r"\b(services|networks|volumes|configs|secrets)\.([\w.-]+?)(?:\.([\w-]+))?(?:\s|$|:)", msg)
    if pm:
        path = [x for x in pm.groups() if x]
    if not line and path:
        line = key_line(text, path)
    issue = {"kind": "bad", "line": line, "src": msg, "title": "Docker Compose can't use this file",
             "why": "Docker Compose stopped at this point. Its message below says what it expected; the server checks run once it's fixed."}
    if a := re.search(r"\.([\w-]+) must be a mapping", msg):
        key = a.group(1)
        issue.update(title=f"{key} is written in the wrong shape", why=f"Put each entry on its own line under {key}:, either as NAME: value or as - NAME=value.")
    elif a := re.search(r"\.([\w-]+) false schema", msg):
        prop = a.group(1)
        issue.update(title=f"{prop} isn't a setting Compose knows", why="Check its spelling and its indenting: a key indented one level too far or too little lands in the wrong place.")
    elif a := re.search(r"([\w.-]+)\.(ports|volumes|environment|networks|labels|command|depends_on) must be a (?:array|list)", msg):
        key = a.group(2)
        issue.update(title=f"{key} must be a list", why=f'Each entry goes on its own line under {key}:, starting with "- ". Docker stops here, so the server checks run once this is fixed.')
        L = text.split("\n")
        if line and re.match(rf"^\s*{key}:\s*\S", L[line - 1]):
            issue["fix"] = {"type": "to_list", "line": line, "label": "Rewrite As A List"}
    elif a := re.search(r"Additional property ([\w.-]+) is not allowed", msg):
        prop = a.group(1)
        if path:
            line = key_line(text, path + [prop]) or line
        issue.update(line=line, title=f"{prop} isn't a setting Compose knows", why="Check its spelling and its indenting: a key indented one level too far or too little lands in the wrong place.")
    elif "yaml:" in msg or "mapping values are not allowed" in msg or "did not find expected" in msg:
        issue.update(title="The file isn't valid YAML", why="Usually the indenting, a missing colon, or an unclosed quote on or just above this line. YAML only allows spaces for indenting, never tabs.")
        if "\t" in text:
            issue["fix"] = {"type": "tabs", "label": "Replace Tabs With Spaces"}
    elif a := re.search(r"refers to undefined (network|volume|config|secret) ([\w.-]+)", msg):
        kind, n = a.groups()
        line = first_line(text, n) or line
        issue.update(line=line, title=f"{kind.title()} {n} isn't declared", why=f"A service uses the {kind} {n}, but the file has no top-level {kind}s: entry for it. Add it there, or mark it external: true if it already exists.")
    elif "no service" in msg.lower() or "empty compose file" in msg.lower() or "services must be a mapping" in msg:
        issue.update(title="The file has no services", why="A compose file needs a services: section with at least one service under it.")
    elif a := re.search(r"required variable ([A-Za-z_][\w]*) is missing a value(?::\s*(.*))?", msg):
        v, hint = a.group(1), (a.group(2) or "").strip()
        issue.update(line=first_line(text, "${" + v) or line, title=f"{v} needs a value",
                     why=f"The file marks {v} as required, so Compose won't start without it." + (f" It says: {hint}." if hint else "")
                         + " Add it under Environment.",
                     fix={"type": "env", "name": v, "label": f"Add {v}"})
    elif a := re.search(r"services\.([\w.-]+)\.container_name '' does not match", msg):
        issue.update(title=f"{a.group(1)} has an empty container name",
                     why="container_name: is empty, usually because it is set from a variable with no value (like ${SERVICE}). "
                         "Give that variable a value under Environment, write a name, or delete the line to let Compose name it.")
    elif "invalid interpolation format" in msg:
        issue.update(title="A ${…} variable is written wrong", why="Variables are written ${NAME} or ${NAME:-default}. A literal $ has to be written $$.")
    elif "depends on undefined service" in msg or "depends_on" in msg:
        issue.update(title="A service waits for one that isn't in the file", why="depends_on names a service this file doesn't define. Check the spelling, or remove it.")
    return issue


# ---------------- the server checks, in plain words ----------------
def explain(text, i, name):
    c, svc = i["code"], i.get("svc")
    out = {"kind": i["kind"], "line": 0}
    if c == "env":
        v = i["var"]
        out.update(line=first_line(text, "${" + v) or first_line(text, "$" + v), title=f"{v} isn't set",
                   why=f"The file uses ${{{v}}}, but it has no value here, so the container would get an empty string. Add it under Environment.",
                   src=f'The "{v}" variable is not set. Defaulting to a blank string.', fix={"type": "env", "name": v, "label": f"Add {v}"})
    elif c == "dollar":
        out.update(line=i["line"], title=f"$ signs in {i['key'] or 'this value'} are read as variables",
                   why="Compose treats $name as a variable, so this value would be cut short where a $ is followed by a letter. "
                       "Write each $ as $$ to keep it exactly as typed. Common in bcrypt hashes and passwords.",
                   src=f'The "{i["var"]}" variable is not set. Defaulting to a blank string.',
                   fix={"type": "dollar", "line": i["line"], "label": "Write $ As $$"})
    elif c == "net_driver":
        out.update(line=find_in(text, ["networks", i["net"]], "driver"), title=f"Network driver {i['driver']} isn't available",
                   why=f"Docker on this server has these drivers: {', '.join(i['have'])}. Use bridge for a normal private network.")
    elif c == "net_swarm":
        out.update(line=find_in(text, ["networks", i["net"]], "overlay"), title=f"{i['net']} needs Docker Swarm",
                   why="Overlay networks span several servers and only work when this server is in a swarm. Use bridge for a network on this server only.")
    elif c == "net_ifname_bad":
        ln = find_in(text, ["networks", i["net"]], i["ifname"])
        out.update(line=ln, title=f"Bridge name {i['ifname']} can't be used",
                   why="Linux interface names are at most 15 characters, using letters, numbers, - _ and . only. Docker would refuse to create it.",
                   fix={"type": "replace", "line": ln, "from": i["ifname"], "to": i["to"], "label": f"Use {i['to']}"} if ln and i.get("to") else None)
    elif c == "net_ifname_used":
        ln = find_in(text, ["networks", i["net"]], i["ifname"])
        who = f"The Docker network named {i['owner']} already uses it" if i["owner"] else "The server already has a network interface with that name"
        out.update(line=ln, title=f"Bridge name {i['ifname']} is taken",
                   why=f"{who}. Two networks can't share one bridge; Docker would refuse to create {i['net']}.",
                   fix={"type": "replace", "line": ln, "from": i["ifname"], "to": i["to"], "label": f"Use {i['to']}"} if ln and i.get("to") else None)
    elif c == "net_subnet_bad":
        out.update(line=find_in(text, ["networks", i["net"]], i["subnet"]), title=f"{i['subnet']} isn't a valid subnet",
                   why="A subnet is written as an address and a size, like 172.30.0.0/16.")
    elif c == "net_subnet_host":
        ln = find_in(text, ["networks", i["net"]], i["subnet"])
        out.update(line=ln, title=f"{i['subnet']} should start at {i['to'].split('/')[0]}",
                   why=f"A subnet must be written with its first address. Docker would refuse {i['subnet']}; the same network is {i['to']}.",
                   fix={"type": "replace", "line": ln, "from": i["subnet"], "to": i["to"], "label": f"Use {i['to']}"} if ln else None)
    elif c == "net_gateway":
        out.update(line=find_in(text, ["networks", i["net"]], i["gateway"]), title=f"Gateway {i['gateway']} isn't usable",
                   why=f"The gateway must be an address inside {i['subnet']}, and not its first or last address.")
    elif c == "net_range":
        out.update(line=find_in(text, ["networks", i["net"]], i["range"]), title=f"ip_range {i['range']} is outside the subnet",
                   why=f"ip_range is the part of {i['subnet']} Docker hands out automatically, so it must sit inside it.")
    elif c in ("net_overlap", "net_route", "net_twin"):
        ln = find_in(text, ["networks", i["net"]], i["subnet"])
        if c == "net_overlap":
            title, why = f"Subnet {i['subnet']} is already used", f"The Docker network named {i['other']} already covers these addresses. Two networks can't overlap, so Docker would refuse to create {i['net']}."
        elif c == "net_route":
            title, why = f"Subnet {i['subnet']} clashes with the server's own network", f"The server reaches {i['route']} through {i['iface']}. A Docker network with the same addresses would cut the server off from those devices."
        else:
            title, why = f"Subnet {i['subnet']} is used twice in this file", f"{i['net']} and {i['other']} overlap. Give each network its own range."
        out.update(line=ln, title=title, why=why + (f" {i['to']} is free." if i.get("to") else ""),
                   fix={"type": "replace", "line": ln, "from": i["subnet"], "to": i["to"], "label": f"Use {i['to']}"} if ln and i.get("to") else None)
    elif c == "net_changed":
        out.update(line=key_line(text, ["networks", i["net"]]), title=f"Network {i['real']} exists with other settings",
                   why=f"Docker can't change a network in place ({'; '.join(i['diff'])}). Compose will stop with an error unless the old network is removed first: take the deployment down, then deploy again.")
    elif c.startswith("ip_"):
        ln = find_in(text, ["services", svc, "networks", i["net"]], i["ip"]) or first_line(text, i["ip"])
        fx = {"type": "replace", "line": ln, "from": i["ip"], "to": i["to"], "label": f"Use {i['to']}"} if ln and i.get("to") else None
        T = {
            "ip_bad": (f"{i['ip']} isn't a valid address", "Write it as four numbers 0-255 with dots, like 172.30.0.10."),
            "ip_scale": (f"{svc} can't have a fixed address and {i.get('n')} copies", "Each copy needs its own address. Remove the fixed address, or run one copy."),
            "ip_v6": (f"{i['net']} has no IPv6", f"{svc} asks for an IPv6 address, but {i['net']} doesn't have enable_ipv6: true and an IPv6 subnet."),
            "ip_nosubnet": (f"{i['net']} has no fixed subnet", ("Docker only gives fixed addresses on networks made with a subnet of their own. "
                            + ("This network is made elsewhere; recreate it with a subnet, or drop the fixed address." if i.get("external") else
                               f"Add ipam: config: - subnet: … to {i['net']}, or drop the fixed address."))),
            "ip_outside": (f"{i['ip']} is outside {i['net']}", f"{i['net']} uses {i.get('subnet')}, so {svc} can't get {i['ip']}."),
            "ip_reserved": (f"{i['ip']} is the network's {i.get('what')} address", f"That address belongs to the network itself, so no container can have it."),
            "ip_dup": (f"{i['ip']} is given twice", f"{i.get('other')} and {svc} both ask for {i['ip']} on {i['net']}. Each container needs its own address."),
            "ip_taken": (f"{i['ip']} is already in use", f"{i.get('owner')} has {i['ip']} on {i['net']} right now, so {svc} couldn't start."),
            "ip_in_range": (f"{i['ip']} is in the automatic range", "Docker hands out addresses from ip_range to other containers too, so this one could be taken later. Pick an address outside ip_range."),
        }[c]
        out.update(line=ln, title=T[0], why=T[1] + (f" {i['to']} is free." if i.get("to") and c != "ip_scale" else ""), fix=fx)
    elif c == "version":
        ln = key_line(text, ["version"])
        out.update(line=ln, title="version: is no longer used", why="Docker Compose ignores the version line and warns about it. It can be deleted.",
                   fix={"type": "drop_line", "line": ln, "label": "Delete The Line"} if ln else None)
    elif c == "dir_used":
        if i.get("replace"):
            out.update(field="name", title=f"{i['path']} is left from an earlier try",
                       why=f"It holds only the compose file Pi Pilot saved for an earlier {name}, and nothing called {name} is running: "
                           "most likely a deploy that didn't finish. Replace It removes that file (and its .env), so this deploy can use the folder.",
                       fix={"type": "leftover", "name": name, "label": "Replace It"})
        else:
            out.update(field="name", title=f"{i['path']} is already used",
                       why=f"That folder still holds a compose file, .env or backups from an earlier deployment called {name}. Pick another name, or move that folder away first, so nothing in it is overwritten or lost.")
    elif c == "name_taken":
        out.update(field="name", title=f"{name} already exists on this server",
                   why="Deploying under the same name would take over that deployment's containers. Pick another name, or right-click one of its containers and choose Compose… to change it.")
    elif c == "port":
        p = i["port"]
        ln = find_in(text, ["services", svc, "ports"], f"{p}:") or find_in(text, ["services", svc, "ports"], str(p))
        proto = i.get("proto") or "tcp"
        hn = i.get("hostnet") or []
        if i["owner"]:
            who = f"{i['owner']} already uses port {p} on this server"
        elif hn:
            who = (f"Port {p}/{proto} is taken on this server. Docker can't show who has it, because "
                   f"{', '.join(hn)} {'uses' if len(hn) == 1 else 'use'} the server's own network (network_mode: host)"
                   + (", and a WireGuard interface's port doesn't even show among the server's open ports" if i.get("kernel") and proto == "udp" else ""))
        elif i.get("kernel"):
            who = (f"Port {p}/{proto} is taken on this server, though no program lists it: usually the kernel holds it, "
                   "for example a WireGuard interface")
        else:
            who = f"Something on this server already listens on port {p}/{proto} (a program, or a container on the host network)"
        out.update(line=ln, title=f"Port {p} is already used", why=f"{who}, so {svc} couldn't start. Change the left number to a free port; the right one is the port inside the container.",
                   fix={"type": "port", "line": ln, "from": p, "to": i["free"], "label": f"Use {i['free']} Instead"} if i.get("free") and ln else None)
    elif c == "port_host":
        p, proto = i["port"], i.get("proto") or "tcp"
        hn = i.get("hostnet") or []
        who = (f"{i['owner']} already publishes it" if i.get("owner")
               else f"{', '.join(hn)} on the server's own network may hold it" if hn
               else "the kernel holds it, for example a WireGuard interface" if i.get("kernel")
               else "a program on the server already listens on it")
        out.update(line=key_line(text, ["services", svc, "network_mode"]) or key_line(text, ["services", svc]), title=f"{svc} would open port {p}/{proto}, which is taken",
                   why=f"{svc} uses the server's own network (network_mode: host), so it opens its ports directly on the server "
                       f"instead of publishing them. Port {p}/{proto} is one it opens"
                       + (f" (its {i['var']} setting)" if i.get("var") else "") + f", and {who}. It would fail to start or "
                       "fight over the port. "
                       + (f"Set {i['var']} to a free port in the Environment tab, or stop the other one first." if i.get("var")
                          else "Change the port in the app's own settings, or stop the other one first."))
    elif c == "port_dup":
        p = i["port"]
        out.update(line=find_in(text, ["services", svc, "ports"], f"{p}:"), title=f"Port {p} is used twice in this file",
                   why=f"Both {i['other']} and {svc} publish port {p}. Only one can have it; change the left number of one of them.")
    elif c == "cname":
        ln = key_line(text, ["services", svc, "container_name"])
        out.update(line=ln, title=f"A container named {i['cname']} already exists",
                   why="Container names are unique on a server, and that one belongs to something else. Remove container_name to let Compose name it after the deployment, or pick another name.",
                   fix={"type": "drop_line", "line": ln, "label": "Remove container_name"} if ln else None)
    elif c == "net_missing":
        ln = find_in(text, ["networks", i["net"]], "external")
        have = ", ".join(i["have"]) or "none"
        out.update(line=ln, title=f"Network {i['real']} doesn't exist",
                   why=f"external: true means the network must already be there, made by something else. This server has: {have}. Pick one of those, or let this deployment create it.",
                   src=f"network {i['real']} declared as external, but could not be found",
                   fix={"type": "drop_line", "line": ln, "label": "Let This Deployment Create It"} if ln and "external" in text.split("\n")[ln - 1] else None)
    elif c == "net_shared":
        out.update(line=key_line(text, ["networks", i["net"]]), title=f"Network {i['real']} already exists",
                   why="It was made by something else, so this deployment will join it instead of making its own. Fine if that's what you want.")
    elif c == "vol_missing":
        out.update(line=key_line(text, ["volumes", i["vol"]]), title=f"Volume {i['real']} doesn't exist",
                   why="external: true means the volume must already be there. Create it first, or remove external: true to let this deployment create it.")
    elif c == "vol_exists":
        who = (f" It was made by the deployment {i['by_pp']} in Pi Pilot." if i.get("by_pp") else
               f" It was made by the stack {i['owner']} (Portainer or docker compose)." if i.get("owner") else
               " It was made outside Docker Compose.")
        out.update(line=key_line(text, ["volumes", i["vol"]]), title=f"Volume {i['real']} already exists: use it?",
                   why=("It is already on the server and may hold data." + who + " Pi Pilot never deletes or recreates a volume by itself. "
                        "Use This Volume keeps it, with its data, exactly as it is. To start with an empty volume instead, give it another name in the file."),
                   fix={"type": "use_volume", "vol": i["vol"], "real": i["real"], "line": key_line(text, ["volumes", i["vol"]]), "label": "Use This Volume"})
    elif c == "dir":
        out.update(line=first_line(text, i["path"]), title=f"Folder {i['path']} doesn't exist",
                   why="Docker would create it owned by root, and many images can't write to a root-owned folder. Pi Pilot creates it when you deploy, so it belongs to your user; or create it now."
                       + (" Its parent folder needs admin rights, so Pi Pilot creates it with sudo and then hands it to your user." if i.get("sudo") else "")
                       + _runs_as(i),
                   fix={"type": "mkdir", "path": i["path"], "label": "Create The Folder",
                        **({"owner": f"{i['uid']}:{i['gid']}"} if i.get("runs_as") and i.get("uid") else {})})
    elif c == "vol_perm":
        out.update(line=key_line(text, ["services", svc, "user"]), title=f"{svc} may not be able to write to volume {i['vol']}",
                   why=f"{svc} runs as user {i['user']}, but a new volume starts out owned by root, unless the image already has "
                       f"{i['target']} owned by that user. If {svc} stops with \"Permission denied\", remove user: {i['user']}, "
                       "or use a folder on the server owned by that user instead of the volume.")
    elif c == "bind_perm":
        how = {"puid": " (its PUID and PGID)", "image": " (set by its image)"}.get(i.get("via"), "")
        may = "may not be able to write" if i.get("via") == "puid" else "can't write"
        own = f"{i['uid']}:{i['gid']}"
        out.update(line=first_line(text, i["path"]), title=f"{svc} {may} to {i['path']}",
                   why=f"{svc} runs as user {i['user']}{how}, but {i['path']} belongs to {i['owner']} and others can't write to it. "
                       + ("Some images fix their own folders when they start; many don't. " if i.get("via") == "puid" else "")
                       + (f"It's empty, so Pi Pilot can give it to that user." if i.get("empty") else
                          f"It already holds files, so Pi Pilot only changes it when you ask: Give It And Its Files To User {own} "
                          f"(after you confirm), or on the server: sudo chown -R {own} {i['path']}.")
                       + f" Or add :ro to the mount if {svc} only reads it.",
                   fix={"type": "chown", "path": i["path"], "owner": own, "label": f"Give It To User {own}"} if i.get("empty") else
                       {"type": "chown", "path": i["path"], "owner": own, "all": True, "label": f"Give It And Its Files To User {own}"})
    elif c == "img_vol":
        ln, frm, to = _mount_line(text, i["target"], i["want"])
        out.update(line=ln, title=f"{svc} keeps its data in {i['want']}, not {i['target']}",
                   why=f"The image {i['image']} stores its data in {i['want']}, but the file mounts "
                       f"{i['source'] or 'a volume'} at {i['target']}, which the image doesn't use. The data would go to an unnamed "
                       f"Docker volume instead, and be easy to lose. Most likely a typo: mount it at {i['want']}.",
                   fix={"type": "replace", "line": ln, "from": frm, "to": to, "label": f"Use {i['want']}"} if ln else None)
    elif c == "file_missing":
        ln = first_line(text, i["path"].lstrip("./") if i.get("local") else i["path"])
        where = f"the deployment's folder ({i.get('dir')}), which only holds the compose file" if i.get("local") else "this server"
        out.update(line=ln, title=f"File {i['path']} isn't there",
                   why=f"It's looked for in {where}. Docker would create a folder with that name instead, and {svc} would likely fail. "
                       "Put the file on the server first and use its full path.")
    elif c == "dir_needed":
        out.update(line=first_line(text, i["path"]), title=f"Folder {i['path']} must exist first",
                   why="This mount is written in the long form, which doesn't create missing folders: Docker would refuse to start "
                       f"{svc}. Pi Pilot creates it when you deploy, or create it now." + (" Its parent needs admin rights, so Pi Pilot creates it with sudo and hands it to your user." if i.get("sudo") else "")
                       + _runs_as(i),
                   fix={"type": "mkdir", "path": i["path"], "label": "Create The Folder",
                        **({"owner": f"{i['uid']}:{i['gid']}"} if i.get("runs_as") else {})})
    elif c == "rename_vol":
        out.update(line=key_line(text, ["volumes", i["vol"]]), title=f"Volume {i['vol']} would start empty under the new name",
                   why=f"Docker Compose names it after the deployment, so the new name means a new, empty volume {i['new']}. "
                       f"The data is in {i['real']}. Keep The Data points the file at that volume, so it carries on with it.",
                   fix={"type": "use_volume", "vol": i["vol"], "real": i["real"], "line": key_line(text, ["volumes", i["vol"]]), "label": "Keep The Data"})
    elif c == "rename_rel":
        out.update(line=first_line(text, i["path"].lstrip("./")), title=f"{i['path']} is next to the compose file",
                   why=f"Folders written as ./something live in the deployment's own folder ({i['dir']}), which a rename moves to a new, empty one. "
                       "Write the full path instead (like /data/...), keep the name, or move the files yourself first.")
    elif c == "save":
        out.update(title="Pi Pilot can't save the file there", why=f"{i['path']} isn't writable by the user Pi Pilot signs in as, so the file can't be written.")
    elif c == "disk_low":
        gb = lambda b: f"{b / 1e9:.1f} GB"
        out.update(line=0, title=("Not enough disk space for the images" if i["kind"] == "bad" else "Disk space will be tight"),
                   why=f"The new images are about {gb(i['download'])} to download and take roughly {gb(i['need'])} once unpacked, "
                       f"but the server has {gb(i['free'])} free. A full disk can stop every app on the server, not just this one. "
                       "Free some space first (Clean Up removes unused images), or deploy fewer apps at once.")
    elif c == "img_arch":
        pl = ", ".join(i.get("platforms") or []) or "other processors"
        out.update(line=key_line(text, ["services", svc, "image"]), title=f"{i['image']} has no version for this server ({i['arch']})",
                   why=f"This server's processor is {i['arch']}, but the image is only built for {pl}. Docker couldn't download it "
                       "(\"no matching manifest\"), or it wouldn't start. Pick an image or tag made for this processor, "
                       "or deploy it on a server with one of those processors.")
    elif c == "img_missing":
        out.update(line=key_line(text, ["services", svc, "image"]), title=f"Image {i['image']} isn't on its registry",
                   why="That name or tag doesn't exist, so the pull would fail. Check the spelling and the version after the colon.")
    elif c == "img_unknown":
        if i.get("local"):
            out.update(line=key_line(text, ["services", svc, "image"]), title=f"{i['image']} isn't on this server",
                       why="It looks like an image built on another machine (Compose names builds <project>-<service>), and Docker Hub has no public image by that name. "
                           "Build it or load it on this server first (docker load), or point image: at a registry.")
        else:
            out.update(line=key_line(text, ["services", svc, "image"]), title=f"Couldn't check {i['image']}",
                       why=f"{i['why']}. If it's a private image, the server's saved Docker login is used when it's pulled.")
    else:
        out.update(title="Check", why=json.dumps(i)[:200])
    if not out.get("fix"):
        out.pop("fix", None)
    return out


def _mount_line(text, target, want=""):
    """The line that mounts something at exactly this path inside the container (short or long form), with the
    exact text to swap so only the container side changes: (line, from, to). The host side may contain the same
    letters (/data/x/backups:/backup), so the match includes the ':' or 'target:' in front of the path."""
    rx = re.compile(r"(:|target:\s*[\"']?)" + re.escape(target) + r"(?=[\"'\s:]|$)")
    for n, ln in enumerate(text.split("\n"), 1):
        hits = list(rx.finditer(ln))
        if len(hits) == 1:
            m = hits[0]
            return n, m.group(0), m.group(1) + want
    return 0, "", ""


def _runs_as(i):
    if not i.get("runs_as"):
        return ""
    how = {"puid": " (its PUID and PGID)", "image": " (set by its image)"}.get(i.get("via"), "")
    if i.get("uid") is None:
        return (f" {i['runs_svc']} runs as user {i['runs_as']}{how}. Pi Pilot looks up that user's number in the image once it is "
                f"downloaded, and creates the folder owned by it, so {i['runs_svc']} can write to it.")
    return f" {i['runs_svc']} runs as user {i['runs_as']}{how}, so Pi Pilot creates the folder owned by that user, and {i['runs_svc']} can write to it."


# (group, short name shown in the list, what the check covers, shown on hover)
PASSED = [("docker", "Compose File Valid", "Docker Compose read the file and found no errors"),
          ("port", "Ports Free", "Every published port is free on the server"),
          ("cname", "Names Free", "No other container already uses these container names"),
          ("net", "Networks OK", "Network drivers, bridge names and subnets are valid and free"),
          ("ip", "Fixed IPs Free", "Fixed addresses are valid, inside their subnet and not taken"),
          ("vol", "Volumes OK", "Named volumes exist or can be made; ones already on the server are used only when you choose to"),
          ("dir", "Folders Writable", "Bind folders and files exist, or can be made, and the containers can write to them"),
          ("env", "Variables Set", "Every variable the file uses has a value"),
          ("img", "Images Found", "Every image and tag exists on its registry")]
GROUP = {"port": "port", "port_dup": "port", "port_host": "port", "cname": "cname", "net_missing": "net", "net_shared": "net", "vol_missing": "vol", "vol_exists": "vol", "vol_perm": "vol", "bind_perm": "dir",
         **{k: "net" for k in ("net_driver", "net_swarm", "net_ifname_bad", "net_ifname_used", "net_subnet_bad", "net_subnet_host", "net_gateway",
                               "net_range", "net_overlap", "net_route", "net_twin", "net_changed")},
         **{k: "ip" for k in ("ip_bad", "ip_scale", "ip_v6", "ip_nosubnet", "ip_outside", "ip_reserved", "ip_dup", "ip_taken", "ip_in_range")},
         "dollar": "env", "file_missing": "dir", "dir_needed": "dir", "img_vol": "dir",
         "dir": "dir", "env": "env", "img_missing": "img", "img_unknown": "img", "img_arch": "img", "disk_low": "img", "rename_vol": "vol", "rename_rel": "dir"}


def _clean(b, need_name=True):
    name = str(b.get("name") or "").strip().lower()
    yml = str(b.get("yaml") or "")
    if len(yml.encode()) > MAX_YAML:
        raise HTTPError(413, "The compose file is bigger than 96 KB")
    if "\x00" in yml:
        raise HTTPError(400, "The file has binary content")
    env = []
    for row in b.get("env") or []:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise HTTPError(400, "Bad environment row")
        k, v = str(row[0]).strip(), str(row[1])
        if not k:
            continue
        if not ENV_RX.match(k):
            raise HTTPError(400, f"{k[:40]} can't be a variable name: use letters, numbers and _")
        if "\n" in v or "\r" in v or "\x00" in v:
            raise HTTPError(400, f"{k}: values can't contain line breaks")
        env.append([k, v])
    mode = "edit" if b.get("mode") == "edit" else "new"
    return name, yml, env, mode


async def target(name, mode):
    """Where the file lives and how it was made, for an edit; None for a new deployment."""
    if mode == "new":
        return None
    p = (await projects()).get(name)
    if not p:
        raise HTTPError(404, f"No deployment called {name} on this server")
    if p["by"] == "portainer":
        raise HTTPError(409, "Portainer made this deployment: change it in Portainer so the two stay in step")
    if not p["files"] or not p["dir"]:
        raise HTTPError(409, "Docker doesn't say which file this deployment came from")
    return p


HASHY = re.compile(r"\$(?:2[aby]?|[156]|argon2\w*|scrypt|pbkdf2[\w-]*)\$")


def _dollars(text, found):
    """A `$` inside a value (bcrypt hash, password) looks like a variable to Compose. Report that once per line, not as unset variables."""
    L, out, seen = text.split("\n"), [], set()
    for i in found:
        if i["code"] == "env" and not any(("${" + i["var"]) in ln for ln in L):
            # every line where it appears unescaped: the same value is often repeated in several services
            rx = re.compile(r"(?<!\$)\$" + re.escape(i["var"]) + r"(?!\w)")
            ks = [n for n, ln in enumerate(L) if rx.search(ln) and not ln.lstrip().startswith("#")]
            if ks and all(HASHY.search(L[k]) or L[k].count("$") > 1 for k in ks):
                for k in ks:
                    if k not in seen:
                        seen.add(k)
                        m = re.match(r"^\s*-?\s*[\"']?([\w.-]+)[\"']?\s*[:=]", L[k])
                        out.append({"code": "dollar", "kind": "bad", "line": k + 1, "var": i["var"], "key": m.group(1) if m else ""})
                continue
        out.append(i)
    return out


async def rename_source(old, new):
    """The deployment being renamed: only Pi Pilot's own, and never to a name that's already used."""
    if not NAME_RX.match(old or ""):
        raise HTTPError(400, "Bad deployment name")
    p = await target(old, "edit")
    if p["by"] != "pp":
        raise HTTPError(409, "Only deployments made in Pi Pilot can be renamed")
    if new in await projects():
        raise HTTPError(409, f"A deployment called {new} is already on this server: pick another name")
    return p


async def run_check(name, yml, env, mode, rename_from=None):
    issues = []
    if rename_from and rename_from == name:
        rename_from = None
    if rename_from:
        mode = "new"
        if name and NAME_RX.match(name):
            await rename_source(rename_from, name)
    if not name:
        svc = re.search(r"^services:\s*\n+\s+([\w.-]+):", yml, re.M)
        issues.append({"kind": "bad", "field": "name", "title": "Deployment name is missing",
                       "why": "Every deployment needs a name. It becomes the tag on all of its containers, networks and volumes, and its folder on the server.",
                       **({"fix": {"type": "name", "value": svc.group(1).lower(), "label": f"Use {svc.group(1).lower()}"}} if svc and NAME_RX.match(svc.group(1).lower()) else {})})
    elif not NAME_RX.match(name):
        issues.append({"kind": "bad", "field": "name", "title": "This name can't be used",
                       "why": "Use lowercase letters, numbers, - and _, starting with a letter or number. Docker Compose uses it as the project name."})
    valid = bool(name) and bool(NAME_RX.match(name))
    p = await target(name, mode) if valid else None
    r = await remote({"do": "check", "name": name if valid else "pp-check", "yaml": yml, "env": env, "mode": mode,
                      "dir": p["dir"] if p else None, "from": rename_from}, timeout=150)
    if r.get("fatal"):
        raise HTTPError(409, r["fatal"])
    found = [i for i in r.get("issues") or [] if valid or i["code"] != "name_taken"]
    found = _dollars(yml, found)
    if not r.get("docker_ok"):
        issues.append(docker_issue(yml, r.get("docker_err", "")))
        found = [i for i in found if i["code"] in ("env", "version", "dollar")]
    issues += [explain(yml, i, name) for i in found]
    groups = {GROUP.get(i["code"]) for i in found}
    if not r.get("docker_ok"):
        groups.add("docker")
    passed = [{"t": t, "tip": tip, "wait": not r.get("docker_ok") and k != "docker"} for k, t, tip in PASSED if k not in groups]
    issues.sort(key=lambda i: (i["kind"] != "bad", i.get("line") or 0))
    # the bind folders to create at deploy, with the user each one goes to (the issues above are only for reading)
    folders = [{k: i.get(k) for k in ("path", "runs_as", "uid", "gid", "image")} for i in found if i["code"] in ("dir", "dir_needed")]
    return {"issues": issues, "docker": bool(r.get("docker_ok")), "passed": passed, "summary": r.get("summary"),
            "ok": not any(i["kind"] == "bad" for i in issues), "rename": rename_from, "folders": folders}


SYSTEM_DIRS = ("/proc", "/sys", "/dev", "/boot", "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/run", "/var/lib/docker", "/root")


def register(app):
    @app.route("GET", "/api/compose/stack")
    async def stack_info(req):
        name = (req.query.get("project") or "").strip()
        st = await _stack(name)
        return json_response(_stack_view(name, *st, shared=await _net_users(st[2], {c["name"] for c in st[1]})))

    @app.route("POST", "/api/compose/stack/action")
    async def stack_action(req):
        b = await req.json()
        name, act = str(b.get("project", "")).strip(), b.get("action")
        if act not in ("stop", "start", "restart"):
            raise HTTPError(400, "Unknown action")
        with _claim(name):
            p, cts, nets, vols, self_in = await _stack(name)
            if self_in and act in ("stop", "restart"):
                raise HTTPError(403, "This deployment includes Pi Pilot itself. Stopping it would switch Pi Pilot off.")
            if not cts:
                raise HTTPError(409, f"{name} has no containers")
            ids = " ".join(q(c["id"]) for c in cts)
            r = await host.run(f"docker {act} {ids}", timeout=240)
            if not r.ok:
                raise HTTPError(400, (r.err or r.out).strip()[:400] or f"Docker couldn't {act} {name}")
            log.info("%s %s deployment %s on %s", req.user, act, name, current().name)
            return json_response({"ok": True, "count": len(cts)})

    @app.route("POST", "/api/compose/stack/delete")
    async def stack_delete(req):
        b = await req.json()
        name = str(b.get("project", "")).strip()
        pick = b.get("volumes")      # the volumes the user ticked, one by one; nothing is deleted unless ticked
        if not NAME_RX.match(name):
            raise HTTPError(400, "Unknown deployment")
        with _claim(name):
            p, cts, nets, vols, self_in = await _stack(name)
            every = vols + p.get("borrowed", [])
            if isinstance(pick, list):
                bad = [v for v in pick if v not in every]
                if bad:
                    raise HTTPError(400, f"{bad[0]} isn't one of this deployment's volumes")
                gone = [v for v in every if v in pick]
            else:
                gone = list(vols) if pick is True else []     # older pages: the volumes it made, when ticked
            if self_in:
                raise HTTPError(403, "This deployment includes Pi Pilot itself, so Pi Pilot can't delete it.")
            if p["by"] != "pp":
                raise HTTPError(403, "Only deployments made in Pi Pilot can be deleted here. Delete it where it was made"
                                     + (" (Portainer)." if p["by"] == "portainer" else "."))
            home = (await host.run("printf %s \"$HOME\"", timeout=10)).out.strip()
            files = p["files"] or [posixpath.join(p["dir"], "docker-compose.yml")]
            base = f"cd {q(p['dir'])} && docker compose -p {q(name)} " + " ".join(f"-f {q(f)}" for f in files)
            r = await host.run(base + " down --remove-orphans 2>&1", timeout=300)
            out = [ln.strip() for ln in r.out.splitlines() if ln.strip()]
            if not r.ok:
                raise HTTPError(400, (out[-1] if out else "Docker Compose couldn't remove it")[:400])
            if gone:
                # exactly the volumes the user ticked in the confirmation
                rv = await host.run("docker volume rm -- " + " ".join(q(v) for v in gone) + " 2>&1", timeout=120)
                out += [ln.strip() for ln in rv.out.splitlines() if ln.strip() and ln.strip() not in gone]
            left = (await host.run(f"docker ps -aq --filter {q('label=com.docker.compose.project=' + name)}", timeout=20)).out.split()
            still = (await host.run(f"docker network ls --format '{{{{.Name}}}}' --filter {q('label=com.docker.compose.project=' + name)}", timeout=20)).out.split()
            kept_nets = await _net_users(still, set())
            removed_dir, kept_dir = False, ""
            std = f"{home}/pi-pilot/stacks/{name}" if home else ""
            if std and posixpath.normpath(p["dir"]) == std and not left:
                removed_dir = await _tidy_dir(std, posixpath.basename(files[0]))
                kept_dir = "" if removed_dir else std
            try:
                store.drop(_hkey(name))
            except Exception:  # noqa: BLE001
                pass
            log.info("%s deleted deployment %s on %s (volumes deleted: %s)", req.user, name, current().name, ", ".join(gone) or "none")
            return json_response({"ok": True, "log": out[-40:], "containers": len(cts), "networks": nets,
                                  "volumes": gone, "kept_volumes": [v for v in every if v not in gone],
                                  "removed_dir": removed_dir, "kept_dir": kept_dir, "dir": p["dir"], "kept_networks": kept_nets})

    @app.route("GET", "/api/compose/history")
    async def history(req):
        name = (req.query.get("project") or "").strip()
        if not NAME_RX.match(name):
            raise HTTPError(400, "Unknown deployment")
        h = store.get(_hkey(name)) or []
        return json_response({"name": name, "runs": [{k: v for k, v in x.items() if k not in ("lines", "yml")} | {"lines_n": len(x.get("lines") or [])} for x in h]})

    @app.route("GET", "/api/compose/history/log")
    async def history_log(req):
        name, rid = (req.query.get("project") or "").strip(), req.query.get("id") or ""
        if not NAME_RX.match(name):
            raise HTTPError(400, "Unknown deployment")
        rec = next((x for x in (store.get(_hkey(name)) or []) if x.get("id") == rid), None)
        if not rec:
            raise HTTPError(404, "That run is no longer kept")
        return json_response(rec)
    @app.route("GET", "/api/compose/projects")
    async def list_projects(req):
        return json_response({"projects": {k: {"by": v["by"], "containers": v["containers"]} for k, v in (await projects()).items()}})

    @app.route("GET", "/api/compose/file")
    async def read_file(req):
        name = (req.query.get("project") or "").strip()
        p = (await projects()).get(name)
        if not p:
            raise HTTPError(404, f"No deployment called {name} on this server")
        r = await remote({"do": "read", "dir": p["dir"], "files": p["files"], "by": p["by"]}, timeout=40)
        if r.get("error"):
            raise HTTPError(409, r["error"])
        return json_response({"name": name, "by": p["by"], "dir": p["dir"], "file": r["file"], "text": r["text"], "env": r["env"],
                              "writable": r.get("writable", False), "extra": r.get("extra") or [], "containers": p["containers"]})

    @app.route("POST", "/api/compose/check")
    async def check(req):
        b = await req.json()
        name, yml, env, mode = _clean(b)
        old = str(b.get("rename_from") or "").strip().lower() if mode == "edit" else ""
        return json_response(await run_check(name, yml, env, mode, rename_from=old or None))

    @app.route("POST", "/api/compose/mkdir")
    async def mkdir(req):
        b = await req.json()
        return json_response(await make_folder(b.get("path"), b.get("owner")))

    @app.route("POST", "/api/compose/chown")
    async def chown(req):
        b = await req.json()
        return json_response(await give_folder(b.get("path"), b.get("owner"), b.get("all") is True))

    @app.route("POST", "/api/compose/leftover")
    async def leftover(req):
        """Remove what an unfinished deploy left in ~/pi-pilot/stacks/<name>: only when it holds nothing but the
        files Pi Pilot writes, and nothing by that name exists on the server."""
        b = await req.json()
        name = str(b.get("name", "")).strip().lower()
        if not NAME_RX.match(name):
            raise HTTPError(400, "Unknown deployment")
        with _claim(name):
            if name in await projects():
                raise HTTPError(409, f"{name} exists on this server, so its folder stays")
            home = (await host.run("printf %s \"$HOME\"", timeout=10)).out.strip()
            if not home.startswith("/"):
                raise HTTPError(409, "Couldn't find the home folder")
            d = f"{home}/pi-pilot/stacks/{name}"
            ls = await host.run(f"cd {q(d)} 2>/dev/null && ls -A || echo PP-NODIR", timeout=10)
            left = set(ls.out.split())
            if "PP-NODIR" in left:
                return json_response({"ok": True, "gone": True})
            if left - {"docker-compose.yml", OVERRIDE, ".env"}:
                raise HTTPError(409, f"{d} holds other files now, so Pi Pilot leaves it")
            if not await _tidy_dir(d):
                raise HTTPError(409, f"Couldn't remove {d}")
            log.info("%s removed the leftover folder %s on %s", req.user, d, current().name)
            return json_response({"ok": True})

    @app.route("POST", "/api/compose/deploy")
    async def deploy(req):
        b = await req.json()
        name, yml, env, mode = _clean(b)
        if not name:
            raise HTTPError(400, "Give the deployment a name first")
        if not NAME_RX.match(name):
            raise HTTPError(400, "This name can't be used: use lowercase letters, numbers, - and _, starting with a letter or number")
        opts = {"pull": b.get("pull", True) is not False, "wait": b.get("wait", True) is not False, "orphans": bool(b.get("orphans"))}
        old = str(b.get("rename_from") or "").strip().lower() if mode == "edit" else ""
        if old and old != name:
            with _claim(old), _claim(name):
                po = await rename_source(old, name)
                job = jobs.start("compose", f"Rename {old} To {name}",
                                 lambda j: deploy_saved(j, name, yml, env, None, opts, old={"name": old, "p": po}),
                                 meta={"name": name, "mode": "rename", "from": old, "steps": STEPS}, unique=False)
                return json_response({"job": job.id})
        with _claim(name):
            p = await target(name, mode)
            job = jobs.start("compose", f"{'Redeploy' if p else 'Deploy'} {name}", lambda j: deploy_saved(j, name, yml, env, p, opts),
                             meta={"name": name, "mode": mode, "steps": STEPS}, unique=False)
            return json_response({"job": job.id})


async def stream_cmd(job, cmd, on_line=None, timeout=900):
    proc = await host.process(cmd + " 2>&1")
    tail = []
    last = {"t": time.monotonic(), "since": time.monotonic(), "ln": "", "said": 0.0}

    async def tick():
        # Docker can go quiet for a minute or more (on a Pi, creating a container from a big image):
        # say what it is still doing, so the log never looks stuck
        while True:
            await asyncio.sleep(5)
            now = time.monotonic()
            if now - last["t"] >= 15 and now - last["said"] >= 15:
                last["said"] = now
                m = re.match(r"\s*(Container|Network|Volume)\s+(\S+)\s+(\w+)", last["ln"])
                verb = {"Recreate": "recreating", "Create": "creating", "Waiting": "waiting for"}.get(m.group(3), m.group(3).lower()) if m else ""
                what = f"{verb} {m.group(1).lower()} {m.group(2)}" if m and verb.endswith(("ing", "for")) else "working"
                if m and m.group(3) in ("Creating", "Recreate") and m.group(1) == "Container" and not last.get("told"):
                    last["told"] = True
                    job.log("… Docker is preparing the container's file system; big images take longer")
                job.log(f"… still {what}, {int(now - last['since'])} s")

    ticker = asyncio.ensure_future(tick())
    try:
        async def read():
            async for ln in proc.lines():
                ln = ln.strip()   # Compose indents its own lines by one space; keep the log flush left
                if not ln:
                    continue
                job.log(ln)
                last["t"] = last["since"] = time.monotonic()
                last["ln"], last["said"] = ln, 0.0
                tail.append(ln)
                del tail[:-30]
                if on_line:
                    on_line(ln)
        await asyncio.wait_for(read(), timeout)
        code = await proc.wait()
    finally:
        ticker.cancel()
        proc.close()
    return code, tail


async def _tidy_dir(d, fname="docker-compose.yml"):
    """Remove Pi Pilot's own files from a stack folder (compose file, .env, labels file, .pp-backup) and any empty
    folders, then the folder itself if nothing is left. Anything else in it (like ./data a container wrote to) stays,
    and so does the folder. Returns True when the folder is gone."""
    r = await host.run(f"d={q(d)}; cd \"$d\" 2>/dev/null || {{ echo GONE; exit 0; }}; "
                       f"rm -f -- {q(fname)} .env {q(OVERRIDE)}; rm -rf -- .pp-backup; "
                       "find . -mindepth 1 -depth -type d -empty -delete 2>/dev/null; cd /; rmdir -- \"$d\" 2>/dev/null; "
                       "[ -d \"$d\" ] && echo KEPT || echo GONE", timeout=30)
    return "GONE" in r.out


def _last_said(said):
    """The container's last error line (or else its last line), without Compose's "name-1  | " prefix: an app often
    prints its error and then a restart banner, and the banner says nothing about why."""
    lines = [t for t in ((ln.split("|", 1)[-1].strip() if "|" in ln[:40] else ln.strip()) for ln in said) if t]
    err = [t for t in lines if re.search(r"\b(error|fatal|panic|denied|cannot|can't|failed|not permitted|not writable)\b", t, re.I)]
    return (err or lines or [""])[-1][:220]


def _plain_fail(tail):
    t = "\n".join(tail)
    if m := re.search(r"Bind for [\d.:\[\]]*:(\d+) failed: port is already allocated|address already in use.*:(\d+)", t):
        p = m.group(1) or m.group(2)
        return f"Port {p} was taken by something else while deploying. Change the left number of that port in the file to a free one."
    if "pull access denied" in t or "manifest unknown" in t or "not found: manifest" in t:
        return "An image couldn't be downloaded: its name or tag is wrong, or it's private."
    if "no space left on device" in t:
        return "The server's disk is full."
    if m := re.search(r"Error response from daemon: (.+)", t):
        return m.group(1)[:300]
    return (tail[-1] if tail else "Docker Compose stopped with an error")[:300]


async def pull_images(job, st, summary):
    """Download each image with byte progress (Docker API). Private images fall back to `docker pull`, which uses the
    server's saved logins; an image that can't be downloaded but is already on the server (built there) is used as is."""
    svcs = summary.get("img_svcs") or {}
    items = [{"image": i, "names": svcs.get(i, []), "stage": "wait", "total": 0, "dl": 0, "ex": 0, "speed": 0.0, "fresh": None}
             for i in summary.get("images") or []]
    st["items"] = items
    job.set(**st)
    if not items:
        job.log("No images to pull: every service is built from source")
    for it in items:
        ref = it["image"]
        try:
            await pull_one(job, it, items)
            continue
        except HostError as e:
            first = str(e)
        job.log(f"{ref}: {first}")
        job.log(f"$ docker pull {ref}")
        it["stage"] = "check"
        job.set(items=items)
        code, tail = await stream_cmd(job, f"docker pull {q(ref)}", timeout=900)
        if code == 0:
            it["stage"], it["fresh"] = "done", True
            job.set(items=items)
            continue
        have = (await host.run(f"docker image inspect --format ok {q(ref)}", timeout=20, check=False)).out.strip() == "ok"
        if have:
            it["stage"] = "local"
            job.log(f"{ref}: not on any registry this server can reach; using the copy already on {current().name}")
            job.set(items=items)
            continue
        it["stage"], it["error"] = "error", _plain_fail(tail or first)
        job.set(items=items)
        raise RuntimeError(f"Couldn't download {ref}: {_plain_fail(tail or first)}")
    try:
        imgcheck.forget(current().id, [i["image"] for i in items])
    except Exception:
        pass


async def _data_path(path, what="create folders"):
    """A full path that is safe to work on: not inside a system folder (links followed), returned normalised."""
    if not path.startswith("/") or ".." in path.split("/") or "\x00" in path or len(path) > 400:
        raise HTTPError(400, "Give a full folder path")
    path = posixpath.normpath(path)
    rr = (await host.run(f"realpath -m -- {q(path)}; printf '%s\\n' \"$HOME\"", timeout=10)).out.splitlines()
    real, home = (rr + [path, ""])[:2] if len(rr) >= 2 else (path, "")
    inside = lambda y, x: y == x or y.startswith(x.rstrip("/") + "/")
    sysdir = None if home.startswith("/") and home != "/" and inside(real, home) else \
        next((x for x in SYSTEM_DIRS for y in (path, real) if inside(y, x)), None)
    if sysdir:
        raise HTTPError(409, f"Pi Pilot won't {what} inside {sysdir}: pick a folder for data, like /data or /srv")
    return path


async def give_folder(path, owner, everything=False):
    """Hand an EMPTY folder to the user a container runs as. A folder with files in it is changed only when the
    user asked for it and confirmed (everything=True): then the folder and everything in it (chown -R)."""
    path, owner = str(path or ""), str(owner or "")
    if not re.fullmatch(r"[1-9]\d{0,9}:\d{1,10}", owner):
        raise HTTPError(400, "The owner must be a user number and group number, like 1000:1000")
    path = await _data_path(path, "change owners")
    if everything:
        # never a whole home folder or a top-level folder like /data itself: only a folder below one
        home = (await host.run("printf %s \"$HOME\"", timeout=10)).out.strip()
        if path.count("/") < 2 or path == home:
            raise HTTPError(409, f"Pi Pilot won't change the owner of everything in {path}: pick the app's own folder")
    r = await host.run(f"d={q(path)}; [ -d \"$d\" ] && [ ! -L \"$d\" ] || {{ echo NODIR; exit 0; }}; "
                       + (f"chown -R -- {q(owner)} \"$d\" && echo OK" if everything else
                          f"[ -z \"$(ls -A -- \"$d\")\" ] || {{ echo FULL; exit 0; }}; chown -- {q(owner)} \"$d\" && echo OK"),
                       sudo=True, timeout=120)
    if "NODIR" in r.out:
        raise HTTPError(409, f"{path} isn't a folder")
    if "FULL" in r.out:
        raise HTTPError(409, f"{path} has files in it now, so Pi Pilot leaves its owner as it is")
    if "OK" not in r.out:
        raise HTTPError(409, f"Couldn't give {path} to user {owner}: {(r.err or r.out).strip()[:160] or 'sudo was refused'}")
    return {"ok": True, "owner": owner}


async def make_folder(path, owner=""):
    """Create a folder for a bind mount; the new folder goes to owner (uid:gid) when given, else the signed-in user."""
    path, owner = str(path or ""), str(owner or "")
    if owner and not re.fullmatch(r"[1-9]\d{0,9}:\d{1,10}", owner):
        raise HTTPError(400, "The owner must be a user number and group number, like 1000:1000")
    path = await _data_path(path)
    existed = (await host.run(f"[ -e {q(path)} ] && echo Y || echo N", timeout=10)).out.strip() == "Y"
    if existed:
        # already there: nothing is changed, and a folder that exists is never given to another user
        if owner:
            raise HTTPError(409, f"{path} already exists, so Pi Pilot leaves its owner as it is")
        return {"ok": True, "existed": True}

    async def hand_over(res):
        # the service runs as its own user: the new (last) folder becomes theirs, so the container can write to it
        if owner:
            rc = await host.run(f"chown -h -- {q(owner)} {q(path)}", sudo=True, timeout=20)
            if rc.rc != 0:
                raise HTTPError(409, f"Created {path}, but couldn't give it to user {owner}: {(rc.err or rc.out).strip()[:160] or 'sudo was refused'}")
            res["owner"] = owner
        return res
    r = await remote({"do": "mkdir", "path": path}, timeout=20)
    if r.get("error") and "ermission" in r["error"]:
        # the parent belongs to root (e.g. /data): create it with sudo, then hand it to the user Pi Pilot signs in as
        who = (await host.run("printf '%s:%s' \"$(id -un)\" \"$(id -gn)\"", timeout=10)).out.strip()
        u, g = who.split(":")[0], who.split(":")[-1]
        # every level that doesn't exist yet is created and handed to the user, not just the last one
        rs = await host.run(f"p={q(path)}; set --; while [ ! -d \"$p\" ]; do set -- \"$p\" \"$@\"; p=$(dirname \"$p\"); done; "
                            f"for x; do install -d -o {q(u)} -g {q(g)} -m 755 \"$x\" || exit 1; done", sudo=True, timeout=20)
        if rs.rc != 0:
            raise HTTPError(409, f"Couldn't create {path}: {(rs.err or rs.out).strip()[:200] or 'sudo was refused'}")
        return await hand_over({"ok": True, "sudo": True})
    if r.get("error"):
        raise HTTPError(409, r["error"])
    return await hand_over({"ok": True})


async def do_deploy(job, name, yml, env, p, opts, old=None):
    t0 = time.time()
    st = {"step": 0, "steps": STEPS, "skipped": []}
    job.set(**st)

    def step(i):
        st["step"] = i
        job.set(**st)

    # 1) check again: the server may have changed since the user pressed Check
    job.log(f"$ docker compose -p {name} config --quiet")
    chk = await run_check(name, yml, env, "edit" if p else "new", rename_from=old["name"] if old else None)
    bad = [i for i in chk["issues"] if i["kind"] == "bad"]
    if bad:
        raise RuntimeError("The file no longer passes the check: " + bad[0]["title"])
    job.log("File is valid")
    # 2) save
    step(1)
    if p:
        d, fname = p["dir"], posixpath.basename(p["files"][0])
        labels = p["by"] == "pp"
    else:
        home = (await host.run("printf %s \"$HOME\"", timeout=10)).out.strip() or "~"
        d, fname, labels = f"{home}/pi-pilot/stacks/{name}", "docker-compose.yml", True
    sv = await remote({"do": "save", "name": name, "dir": d, "file": fname, "yaml": yml, "env": env,
                       "labels": chk["summary"] if labels else None, "rel_dirs": (chk.get("summary") or {}).get("rel_dirs")}, timeout=40)
    if sv.get("error"):
        raise RuntimeError(sv["error"])
    job.log(f"Wrote {sv['path']}")
    if sv.get("kept"):
        job.log(f"Kept the previous file as {sv['kept']}")
    for m in sv.get("made") or []:
        job.log(f"Created folder {m} (owned by the signed-in user)")
    if sv.get("env"):
        job.log(f"Wrote .env ({len(env)} variable{'s' if len(env) != 1 else ''})")
    files = list(dict.fromkeys([posixpath.join(d, fname)] + ([posixpath.join(d, OVERRIDE)] if labels else []) + ([f for f in p["files"][1:]] if p else [])))
    base = f"cd {q(d)} && docker compose -p {q(name)} " + " ".join(f"-f {q(f)}" for f in files)
    made_dirs = []          # the top folder of each bind folder this deploy created: a failed NEW deploy removes them if still empty

    async def drop_new_dirs():
        """Remove the folders this deploy created, but only the empty ones: anything a container wrote stays."""
        kept = []
        for top in reversed(made_dirs):
            r = await host.run(f"t={q(top)}; [ -d \"$t\" ] || exit 0; find \"$t\" -depth -type d -empty -delete 2>/dev/null; "
                               "[ -d \"$t\" ] && echo KEPT", sudo=True, timeout=30)
            (kept.append(top) if "KEPT" in r.out else job.log(f"Removed {top}"))
        return kept

    async def tidy_failed_new():
        """A NEW deployment that failed before anything ran: take away its saved file and the folders it made."""
        msg = ""
        if not p:
            kept = await drop_new_dirs()
            if await _tidy_dir(d, fname):
                job.log(f"Removed {d}")
                msg = " Nothing this deploy made is left on the server; your file is still in the editor."
            if kept:
                msg = f" Kept {', '.join(kept)}: {'they hold' if len(kept) > 1 else 'it holds'} files."
        return msg

    # 3) pull
    step(2)
    if opts["pull"]:
        try:
            await pull_images(job, st, chk.get("summary") or {})
        except RuntimeError as e:
            raise RuntimeError(str(e) + await tidy_failed_new()) from None
    else:
        st["skipped"].append(2)
        job.log("Skipped: Pull Images First is off")
    # bind folders that don't exist yet: made by Pi Pilot, not by Docker (which would make them root's), owned by
    # the user the service runs as: user:, PUID/PGID, or the USER its image sets (a name is looked up in the image,
    # which is downloaded by now), or else by the signed-in user
    ids = {}
    for i in chk.get("folders") or []:
        if not i.get("path"):
            continue
        owner = f"{i['uid']}:{i['gid'] if i.get('gid') is not None else i['uid']}" if i.get("runs_as") and i.get("uid") else ""
        if not owner and i.get("runs_as") and i.get("uid") is None and i.get("image"):
            key = (i["image"], i["runs_as"])
            if key not in ids:
                r = await remote({"do": "imguser", "image": i["image"], "user": i["runs_as"]}, timeout=90)
                ids[key] = r.get("user") or ""
                job.log(f"{i['image']} runs as user {i['runs_as']}" + (f", number {ids[key]}" if ids[key] else f": {r.get('error') or 'not found'}"))
            owner = ids[key] if re.fullmatch(r"[1-9]\d*:\d+", ids[key] or "") else ""
        try:
            top = (await host.run(f"p={q(i['path'])}; t=; while [ ! -e \"$p\" ]; do t=$p; p=$(dirname \"$p\"); done; printf %s \"$t\"", timeout=10)).out.strip()
            r = await make_folder(i["path"], owner)
            if not r.get("existed"):
                if top.startswith("/") and top != "/":
                    made_dirs.append(top)
                job.log(f"Created folder {i['path']}" + (f" owned by user {r['owner']}" if r.get("owner") else " (owned by the signed-in user)"))
        except HTTPError as e:
            job.log(f"Couldn't create {i['path']} ({e.message if hasattr(e, 'message') else e}): Docker will create it, owned by root")
    # ./folders next to the compose file, made just now when it was saved: handed to the user the service runs as
    summ = chk.get("summary") or {}
    made_rel = {m[2:] for m in sv.get("made") or [] if m.startswith("./")}
    want = dict(summ.get("rel_owner") or {})
    for rel, (img, spec) in (summ.get("rel_pending") or {}).items():
        key = (img, spec)
        if key not in ids:
            r = await remote({"do": "imguser", "image": img, "user": spec}, timeout=90)
            ids[key] = r.get("user") or ""
            job.log(f"{img} runs as user {spec}" + (f", number {ids[key]}" if ids[key] else f": {r.get('error') or 'not found'}"))
        want[rel] = ids[key]
    for rel, owner in want.items():
        if rel in made_rel and re.fullmatch(r"[1-9]\d*:\d+", owner or ""):
            try:
                await give_folder(posixpath.join(d, rel), owner)
                job.log(f"Gave ./{rel} to user {owner}")
            except HTTPError as e:
                job.log(f"Couldn't give ./{rel} to user {owner}: {e.message if hasattr(e, 'message') else e}")
    # a rename: the old name gives up its containers and networks now (its volumes and folder stay), just before
    # the new name starts, so names, ports and bridges are free and the downtime is as short as it can be
    old_base = ""
    if old:
        po = old["p"]
        old_base = f"cd {q(po['dir'])} && docker compose -p {q(old['name'])} " + " ".join(f"-f {q(f)}" for f in dict.fromkeys(po["files"]))
        job.log(f"Stopping {old['name']}: its containers and networks are removed, its volumes and folder stay")
        c0, t0_ = await stream_cmd(job, old_base + " down", timeout=300)
        if c0 != 0:
            msg = f"Couldn't stop {old['name']}: " + _plain_fail(t0_)
            c1, _ = await stream_cmd(job, old_base + " up -d", timeout=600)
            msg += f" {old['name']} was started again." if c1 == 0 else f" Starting {old['name']} again failed too."
            await _tidy_dir(d, fname)
            raise RuntimeError(msg + " Nothing runs under the new name.")

    async def restore_old():
        if not old:
            return ""
        job.log(f"Starting {old['name']} again under its old name")
        c2, t2 = await stream_cmd(job, old_base + " up -d", timeout=600)
        if c2 != 0:
            return f" Starting {old['name']} again failed too: " + _plain_fail(t2)
        job.log(f"{old['name']} is running again")
        return f" {old['name']} was started again under its old name, as it was."

    # 4 + 5) networks, volumes, containers
    step(3)

    def on_up(ln):
        if st["step"] < 4 and re.search(r"\bContainer\b", ln):
            step(4)
    async def put_back():
        """A failed redeploy: the previous file and .env go back, and the previous version is started again."""
        if not (p and sv.get("kept")):
            return ""
        job.log("Putting the previous version back")
        rb = await remote({"do": "restore", "dir": d, "file": fname, "kept": sv["kept"], "kept_env": sv.get("kept_env"),
                           "had_env": sv.get("had_env")}, timeout=30)
        if rb.get("error"):
            return f" Putting the previous version back failed: {rb['error']}."
        c2, t2 = await stream_cmd(job, base + " up -d", timeout=600)
        if c2 != 0:
            return " Putting the previous version back failed too: " + _plain_fail(t2)
        job.log("The previous version is running again")
        return " The previous version was put back and started again. Your changes are still in the editor."

    vol_filter = q("label=com.docker.compose.project=" + name)
    vols_before = set() if p else set((await host.run(f"docker volume ls -q --filter {vol_filter}", timeout=20)).out.split())

    async def scrap_new():
        """A NEW deployment that failed: take away everything this deploy made, so nothing is left behind.
        Volumes are never removed: Pi Pilot doesn't decide to delete data, even in a volume this deploy just made."""
        await stream_cmd(job, base + " down", timeout=120)
        made = [v for v in (await host.run(f"docker volume ls -q --filter {vol_filter}", timeout=20)).out.split() if v not in vols_before]
        if made:
            job.log(f"Kept volume{'s' if len(made) > 1 else ''} {', '.join(made)}: Pi Pilot never deletes a volume by itself. "
                    f"Deploying {name} again uses {'them' if len(made) > 1 else 'it'}.")
        kept = await drop_new_dirs()
        also = f" Kept {', '.join(kept)}: {'they hold' if len(kept) > 1 else 'it holds'} files the containers wrote." if kept else ""
        if await _tidy_dir(d, fname):
            job.log(f"Removed {d}")
            return (" Nothing this deploy made is left on the server; your file is still in the editor." if not kept and not made
                    else " The containers and networks were removed again; your file is still in the editor." + also)
        job.log(f"Kept {d}: it holds files the containers wrote")
        return f" The containers and networks were removed again. {d} is kept because it holds files the containers wrote." + also

    code, tail = await stream_cmd(job, base + " up -d" + (" --remove-orphans" if opts["orphans"] else ""), on_up)
    if code != 0:
        msg = _plain_fail(tail)
        if not p:
            msg += await scrap_new()
            msg += await restore_old()
        else:
            msg += await put_back()
        raise RuntimeError(msg)
    if st["step"] < 4:
        step(4)
    # 6) wait until running (and healthy, where there's a health check)
    step(5)
    if not opts["wait"]:
        st["skipped"].append(5)
        job.log("Skipped: Wait Until Running is off")
        if old:
            await finish_rename(job, old, name, d)
        return {"took": round(time.time() - t0), "dir": d}
    deadline, steady, shown, told = time.time() + 150, None, None, False
    base_rc, since = {}, time.time() - 5
    while True:
        r = await host.run(base + " ps -a --format json", timeout=30)
        rows = []
        t = r.out.strip()
        try:
            rows = json.loads(t) if t.startswith("[") else [json.loads(x) for x in t.splitlines() if x.strip().startswith("{")]
        except ValueError:
            rows = []
        rcs = {}
        ids = " ".join(q(x["ID"]) for x in rows if x.get("ID"))
        if ids:
            ri = await host.run("docker inspect --format '{{.Name}}|{{.RestartCount}}|{{.State.ExitCode}}|{{.Created}}' " + ids, timeout=30)
            for ln in ri.out.splitlines():
                f = ln.strip().lstrip("/").split("|")
                if len(f) == 4 and f[1].isdigit():
                    rcs[f[0]] = (int(f[1]), int(f[2]) if f[2].lstrip("-").isdigit() else 0, f[3])
        for nm, (cnt, _, created) in rcs.items():
            if nm not in base_rc:
                # containers this deploy made start from 0; one left untouched keeps whatever count it already had
                fresh = created[:19] >= time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since))
                base_rc[nm] = 0 if fresh else cnt
        looping = [x for x in rows if rcs.get(x.get("Name"), (0,))[0] > base_rc.get(x.get("Name"), 0)]
        # most images have no health check: then "running, and still running 10 s later" is the test.
        # a one-shot service that exits 0 (a migration, an init job) has done its job; a crash loop fails at once.
        def _code(x):
            m = re.search(r"\((\d+)\)", x.get("Status") or "")
            return int(x.get("ExitCode", m.group(1) if m else 1) or 0)
        done = [x for x in rows if x.get("State") == "exited" and _code(x) == 0]
        bad_rows = [x for x in rows if (x.get("State") in ("exited", "dead") and x not in done)
                    or x.get("State") == "restarting" or x.get("Health") == "unhealthy" or x in looping]
        waiting = [x for x in rows if x.get("State") == "created" or x.get("Health") == "starting"]
        if rows and not told:
            told = True
            plain = [x.get("Service") or x.get("Name") for x in rows if not x.get("Health")]
            if plain:
                job.log(f"No health check in {', '.join(plain)}: watching that {'it stays' if len(plain) == 1 else 'they stay'} running for 10 s")
        if bad_rows:
            x = bad_rows[0]
            lg = await host.run(base + f" logs --no-color --tail 12 {q(x.get('Service', ''))}", timeout=30)
            # the container's own lines; Compose's warnings about the file (time="..." level=warning ...) are not its log
            own = lambda t: [ln for ln in t.strip().splitlines() if ln.strip() and not re.match(r'^time="[^"]*" level=', ln)]
            said = (own(lg.out) or own(lg.err))[-12:]
            for ln in said:
                job.log("  " + ln)
            if x.get("Health") == "unhealthy":
                why = "failed its health check"
            elif x.get("State") == "restarting" or x in looping:
                n = rcs.get(x.get("Name"), (0, 0))
                code = n[1] or _code(x)
                why = f"keeps crashing and restarting ({n[0] - base_rc.get(x.get('Name'), 0) or 1} restart{'s' if n[0] - base_rc.get(x.get('Name'), 0) > 1 else ''} so far{f', exit code {code}' if code else ''})"
            else:
                why = f"stopped ({x.get('Status', 'exited')})"
            last = _last_said(said)
            msg = f"{x.get('Service') or x.get('Name')} {why}. " + (f"Its last log line: \u201c{last}\u201d." if last else "It printed nothing to its log before stopping.")
            if any(re.search(r"permission denied|read-only file system|operation not permitted|not writable|EACCES", ln, re.I) for ln in said):
                msg += " It can't write where it needs to: check the folder's owner, the volume, or a :ro on the mount."
            if not p:
                msg += await scrap_new()
                msg += await restore_old()
            else:
                msg += await put_back()
            raise RuntimeError(msg)
        now_txt = [f"{x.get('Name')} {'finished (exit 0)' if x in done else x.get('State')}{' · ' + x['Health'] if x.get('Health') else ''}" for x in rows]
        if now_txt != shown:
            shown = now_txt
            for t in now_txt:
                job.log(t)
        # done only once everything has stayed up for 10 s: a container that starts and exits at once must not pass
        if rows and not waiting:
            steady = steady or time.time()
            if time.time() - steady >= 10:
                up = len(rows) - len(done)
                fin = len(done)
                job.log((f"All {up} running for 10 s" if up > 1 else "Running for 10 s" if up else "")
                        + (f"{', ' if up else ''}{fin} ran once and finished (exit 0)" if fin else ""))
                break
        else:
            steady = None
        if time.time() > deadline:
            msg = "Still starting after 2½ minutes: " + ", ".join(x.get("Service", "") for x in waiting) + "."
            if not p:
                msg += await scrap_new()
                msg += await restore_old()
            else:
                msg += await put_back()
            raise RuntimeError(msg)
        await asyncio.sleep(3)
    if old:
        await finish_rename(job, old, name, d)
    return {"took": round(time.time() - t0), "dir": d, "running": up, "finished": fin}


async def finish_rename(job, old, name, d):
    """The new name runs: tidy the old folder and carry the history and Auto-Update settings over."""
    po = old["p"]
    if await _tidy_dir(po["dir"], posixpath.basename(po["files"][0]) if po["files"] else "docker-compose.yml"):
        job.log(f"Removed {po['dir']}")
    else:
        job.log(f"Kept {po['dir']}: it holds files the containers wrote")
    h_old = store.get(_hkey(old["name"])) or []
    if h_old:
        store.put(_hkey(name), ((store.get(_hkey(name)) or []) + h_old)[:HIST_KEEP])
        store.drop(_hkey(old["name"]))
    cfg = store.get("autoupdate") or {}
    cts = cfg.get("cts") or {}
    moved = {k: k.replace(old["name"] + "-", name + "-", 1) for k in cts if k.startswith(old["name"] + "-")}
    if moved:
        cfg["cts"] = {moved.get(k, k): v for k, v in cts.items()}
        store.put("autoupdate", cfg)
        job.log("Auto-Update settings moved to the new container names")
    job.log(f"Renamed {old['name']} to {name}")
