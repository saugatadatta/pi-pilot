"""Automatic updates, the part that runs on the managed server.

Pi Pilot sends this file (after imgcheck.py, whose lookup() it uses) to python3 over SSH:
    python3 -I - '<json job>'
and reads one JSON object per line back: {"ev": "step", ...} while it works and
{"ev": "result", ...} once per container. It talks to Docker through its socket.

For each container:
  1. ask the registry for the digest its tag points to now (a HEAD request, no download);
  2. if that's newer, download it (or reuse a copy already downloaded);
  3. delete earlier downloads of that image nothing uses, so only the newest waits;
  4. "redeploy": Compose containers with `docker compose up -d <service>`, others are
     recreated through the Docker API with exactly the same settings;
  5. the new container must keep running (and pass its health check, when asked);
     if it doesn't, the old container (or the old image, for Compose) is put back;
  6. after a successful redeploy, the old image is deleted if nothing else uses it.
"""
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.parse

SOCK = "/var/run/docker.sock"
DEFAULT_PATH = "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"   # Docker adds this when an image sets no PATH
T0 = {}


class DockerError(Exception):
    pass


class _Conn(http.client.HTTPConnection):
    def __init__(self, timeout):
        super().__init__("localhost", timeout=timeout)

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(SOCK)
        self.sock = s


def dk(method, path, body=None, ok=(200, 201, 204, 304), timeout=120):
    c = _Conn(timeout)
    try:
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers={"Content-Type": "application/json"} if data is not None else {})
        r = c.getresponse()
        raw = r.read()
    except PermissionError:
        raise DockerError("This user can't use Docker on this server") from None
    finally:
        c.close()
    if r.status not in ok:
        try:
            msg = json.loads(raw).get("message", "")
        except ValueError:
            msg = raw[:200].decode(errors="replace")
        raise DockerError(f"Docker said {r.status}: {msg}")
    return json.loads(raw) if raw[:1] in (b"{", b"[") else None


def u(s):
    return urllib.parse.quote(s, safe="")


def out(obj):
    # Pi Pilot may lose the SSH link mid-run (or be the container being replaced): the work carries on regardless
    try:
        print(json.dumps(obj), flush=True)
    except (BrokenPipeError, OSError):
        pass


def step(ct, msg, k=""):
    out({"ev": "step", "ct": ct, "t": round(time.time() - T0.get(ct, time.time())), "m": msg, "k": k})


def mb(n):
    n = n or 0
    return f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{max(1, round(n / 1e3))} kB"


def nice(err):
    """Docker's start errors are long chains: keep the part a person needs."""
    err = str(err)
    if err in ("timed out", "The read operation timed out"):
        return "Docker didn't answer in time"
    for mark in ("error during container init: ", "exec format error", "OCI runtime create failed: "):
        if mark in err:
            tail = err.split(mark, 1)[1] if mark.endswith(": ") else mark
            tail = tail.replace("executable file not found in $PATH", "not found in the new image").strip()
            tail = tail[:-len(": unknown")] if tail.endswith(": unknown") else tail
            return "The new container wouldn't start: " + tail[:200]
    return err[:240]


def label(img, ref=""):
    """A version people recognise: the image's version label, else a *_VERSION setting (NGINX_VERSION=1.27.3), else its short id."""
    cfg = (img or {}).get("Config") or {}
    labels = cfg.get("Labels") or {}
    v = labels.get("org.opencontainers.image.version")
    if v and len(v) < 40 and v.lower() not in ("latest", "main", "master", "edge", "stable", "nightly"):
        return v
    rev = labels.get("org.opencontainers.image.revision") or ""
    if v and len(rev) >= 7:
        return f"{v} · {rev[:7]}"            # a moving tag: the commit it was built from tells versions apart
    name = repo_of(ref).rsplit("/", 1)[-1].upper().replace("-", "_")
    envs = [e.split("=", 1) for e in cfg.get("Env") or [] if "=" in e]
    vers = [(k, x) for k, x in envs if k.endswith("_VERSION") and x and len(x) < 30 and x[0].isdigit()]
    best = next((x for k, x in vers if k == name + "_VERSION"), vers[0][1] if vers else None)
    return best or (img or {}).get("Id", "sha256:?").split(":", 1)[-1][:12]


def pair(old_img, new_img, ref):
    """from and to labels; when both carry the same version (a build between releases), the commits tell them apart."""
    a, b = label(old_img, ref), label(new_img, ref)
    if a != b:
        return a, b
    def short(img):
        rev = (((img or {}).get("Config") or {}).get("Labels") or {}).get("org.opencontainers.image.revision") or ""
        return rev[:7] if len(rev) >= 7 else (img or {}).get("Id", "sha256:?").split(":", 1)[-1][:7]
    sa, sb = short(old_img), short(new_img)
    return (a, b) if sa == sb or "·" in a else (f"{a} · {sa}", f"{b} · {sb}")


def repo_of(ref):
    last = ref.rsplit("/", 1)[-1]
    return ref.rsplit(":", 1)[0] if ":" in last else ref


def digests(img):
    return {x.split("@", 1)[1] for x in (img or {}).get("RepoDigests") or [] if "@" in x}


def image(ref_or_id):
    try:
        return dk("GET", f"/images/{u(ref_or_id)}/json")
    except DockerError:
        return None


def clean_downloads(ct, ref, keep, prev=()):
    """Delete earlier downloads of this image that nothing uses: untagged copies of the same repository,
    or (with Docker's containerd image store, where untagged images forget their repository) the ones
    Pi Pilot itself downloaded before."""
    repo = repo_of(ref)
    used = {c.get("ImageID") for c in dk("GET", "/containers/json?all=1")}
    freed = 0
    for img in dk("GET", "/images/json"):
        if img["Id"] in keep or img["Id"] in used:
            continue
        tags = [t for t in img.get("RepoTags") or [] if t != "<none>:<none>"]
        mine = img["Id"] in prev or any(d.split("@", 1)[0] == repo for d in img.get("RepoDigests") or [])
        if tags or not mine:
            continue
        try:
            dk("DELETE", f"/images/{u(img['Id'])}")
            freed += img.get("Size") or 0
            step(ct, f"Deleted an earlier download nothing uses ({mb(img.get('Size'))})", "ok")
        except DockerError as e:
            step(ct, f"Kept an earlier download: {e}", "muted")
    return freed


def wait_ok(name, health, window=60):
    """True once the container has kept running (and is healthy, when asked); else the reason it isn't."""
    end = time.time() + (max(window, 180) if health else window)
    seen = None
    while time.time() < end:
        time.sleep(2)
        try:
            st = dk("GET", f"/containers/{u(name)}/json")["State"]
        except DockerError as e:
            return str(e)
        if st.get("Status") in ("exited", "dead"):
            return f"The new container stopped with exit code {st.get('ExitCode')}"
        if st.get("Restarting"):
            return "The new container keeps restarting"
        if st.get("Status") != "running":
            continue
        h = (st.get("Health") or {}).get("Status")
        if health and h:
            if h == "healthy":
                return True
            if h == "unhealthy":
                return "Its health check failed"
            continue
        seen = seen or time.time()
        if time.time() - seen >= 15:
            return True
    return "Its health check didn't pass in time" if health else "It didn't stay running"


def has_health(name):
    try:
        return bool((dk("GET", f"/containers/{u(name)}/json")["State"].get("Health") or {}).get("Status"))
    except DockerError:
        return False


def compose_cmd():
    for cmd in (["docker", "compose"], ["docker-compose"]):
        try:
            if subprocess.run(cmd + ["version"], capture_output=True, timeout=30).returncode == 0:
                return cmd
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def compose_up(c, labels, base):
    files = [f for f in (labels.get("com.docker.compose.project.config_files") or "").split(",") if f]
    wd = labels.get("com.docker.compose.project.working_dir")
    cmd = base + ["-p", labels["com.docker.compose.project"]] + (["--project-directory", wd] if wd else [])
    for f in files:
        cmd += ["-f", f]
    cmd += ["up", "-d", "--no-deps", labels["com.docker.compose.service"]]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=wd if wd and os.path.isdir(wd) else None)
    if r.returncode != 0:
        raise DockerError((r.stderr or r.stdout).strip().splitlines()[-1][:600] if (r.stderr or r.stdout).strip() else "docker compose failed")


def clone_body(c, old_img, ref):
    """Create-container settings equal to the old container's, minus what came from the old image."""
    cfg = dict(c["Config"])
    ic = (old_img or {}).get("Config") or {}
    for k in ("Cmd", "Entrypoint", "WorkingDir", "User", "StopSignal", "Healthcheck", "Shell", "OnBuild"):
        if k in cfg and cfg.get(k) == ic.get(k):
            cfg.pop(k)
    cfg["Env"] = [e for e in cfg.get("Env") or [] if e not in (ic.get("Env") or [])
                  and not (e == DEFAULT_PATH and not any(x.startswith("PATH=") for x in ic.get("Env") or []))]
    cfg["Labels"] = {k: v for k, v in (cfg.get("Labels") or {}).items() if (ic.get("Labels") or {}).get(k) != v}
    cfg["ExposedPorts"] = {k: v for k, v in (cfg.get("ExposedPorts") or {}).items() if k not in (ic.get("ExposedPorts") or {})} or None
    cfg["Volumes"] = {k: v for k, v in (cfg.get("Volumes") or {}).items() if k not in (ic.get("Volumes") or {})} or None
    if cfg.get("Hostname") == c["Id"][:12]:
        cfg.pop("Hostname")
    cfg["Image"] = ref
    host = dict(c["HostConfig"])
    # keep anonymous volumes (an image's VOLUME): without this the new container would start with empty ones
    binds = list(host.get("Binds") or [])
    bound = {b.split(":")[1] for b in binds if b.count(":") >= 1}
    for m in c.get("Mounts") or []:
        if m.get("Type") == "volume" and m.get("Destination") not in bound and len(m.get("Name") or "") == 64:
            binds.append(f"{m['Name']}:{m['Destination']}")
    host["Binds"] = binds or None
    mode = host.get("NetworkMode") or "default"
    eps = {}
    if mode not in ("host", "none") and not mode.startswith("container:"):
        for n, ep in ((c.get("NetworkSettings") or {}).get("Networks") or {}).items():
            eps[n] = {"Aliases": [a for a in ep.get("Aliases") or [] if a != c["Id"][:12]] or None,
                      "IPAMConfig": ep.get("IPAMConfig"), "Links": ep.get("Links")}
    first = dict(list(eps.items())[:1])
    body = dict(cfg, HostConfig=host)
    if first:
        body["NetworkingConfig"] = {"EndpointsConfig": first}
    return body, {k: v for k, v in eps.items() if k not in first}


def state(ref):
    """The container's State; None when Docker has no such container. Raises OSError when Docker doesn't answer."""
    try:
        return dk("GET", f"/containers/{u(ref)}/json", timeout=30)["State"]
    except DockerError:
        return None


def stop_ct(ct, cid):
    """Stop it, and be sure it has stopped. Docker sometimes confirms a stop late or not at all,
    so when the call fails or times out, the container's own state decides."""
    try:
        dk("POST", f"/containers/{u(cid)}/stop?t=30", ok=(204, 304), timeout=75)
        return
    except (DockerError, OSError) as e:
        first = nice(e) or "no answer"
    killed = False
    for i in range(45):
        try:
            st = state(cid)
        except OSError:
            st = {"Running": True}
        if st is None:
            raise DockerError("The old container disappeared while stopping")
        if not st.get("Running"):
            step(ct, "Docker didn't confirm the stop, so Pi Pilot forced it; it has stopped" if killed
                 else f"Docker was slow to confirm the stop ({first}), but it has stopped", "muted")
            return
        if i == 5:
            try:
                dk("POST", f"/containers/{u(cid)}/kill", ok=(204, 304, 409), timeout=30)
                killed = True
            except (DockerError, OSError):
                pass
        time.sleep(2)
    raise DockerError(f"Docker didn't stop the old container ({first})")


def running_soon(ref, secs=30):
    end = time.time() + secs
    while time.time() < end:
        time.sleep(2)
        try:
            st = state(ref)
        except OSError:
            continue
        if st and st.get("Running") and not st.get("Restarting"):
            return True
    return False


def put_back(ct, old_id, name, new_id, renamed):
    """Bring the old container back. Every step is tried even when one before it fails,
    so the old container always gets its start."""
    if new_id:
        try:
            dk("DELETE", f"/containers/{u(new_id)}?force=1", ok=(204, 404), timeout=60)
        except (DockerError, OSError) as e:
            step(ct, f"Couldn't remove the new container: {nice(e)}", "warn")
    if renamed:
        try:
            dk("POST", f"/containers/{u(old_id)}/rename?name={u(name)}", ok=(204,), timeout=30)
        except (DockerError, OSError) as e:
            step(ct, f"Couldn't give the old container its name back: {nice(e)}", "warn")
    try:
        dk("POST", f"/containers/{u(old_id)}/start", ok=(204, 304), timeout=90)
    except (DockerError, OSError) as e:
        step(ct, f"Couldn't start the old container again: {nice(e)}", "bad")
        return False
    if running_soon(old_id):
        step(ct, "Rolled back: the old container is running again", "warn")
        return True
    step(ct, "The old container was started again but isn't staying up", "bad")
    return False


def ensure_running(ct, name, old_id):
    """Last check after a failed redeploy: something called NAME must be running. If not, start the old container."""
    try:
        st = state(name)
        if st and st.get("Running"):
            return
        old = state(old_id)
    except OSError:
        step(ct, f"Docker isn't answering: check that {name} is running", "bad")
        return
    if old is None:
        step(ct, f"Nothing called {name} is running and the old container is gone: start it yourself", "bad")
        return
    if old.get("Running"):
        return
    try:
        dk("POST", f"/containers/{u(old_id)}/start", ok=(204, 304), timeout=90)
        if running_soon(old_id):
            step(ct, "Started the old container again, so it isn't left stopped", "warn")
            return
    except (DockerError, OSError):
        pass
    step(ct, f"Couldn't start the old container again: start {name} yourself", "bad")


def redeploy_clone(ct, c, old_img, ref, it):
    name = c["Name"].lstrip("/")
    body, more = clone_body(c, old_img, ref)
    parked = f"{name}-pp-old-{int(time.time())}"
    step(ct, "Recreating with the same settings: ports, volumes, networks, environment, restart policy")
    new_id, renamed = None, False
    try:
        stop_ct(ct, c["Id"])
        dk("POST", f"/containers/{u(c['Id'])}/rename?name={u(parked)}", ok=(204,), timeout=30)
        renamed = True
        new_id = dk("POST", f"/containers/create?name={u(name)}", body, ok=(201,))["Id"]
        for n, ep in more.items():
            dk("POST", f"/networks/{u(n)}/connect", {"Container": new_id, "EndpointConfig": ep}, ok=(200,))
        dk("POST", f"/containers/{u(new_id)}/start", ok=(204, 304))
        step(ct, "New container started")
        why = wait_ok(name, it.get("health"))
    except (DockerError, OSError, KeyError, ValueError) as e:
        why = nice(e) or "Docker didn't answer"
    if why is True:
        step(ct, "Healthy and running" if it.get("health") and has_health(name) else "Still running after 15 s", "ok")
        try:
            dk("DELETE", f"/containers/{u(c['Id'])}", ok=(204, 404), timeout=60)
        except (DockerError, OSError):
            step(ct, f"Couldn't remove the old container ({parked}): remove it yourself", "warn")
        return True
    step(ct, why, "bad")
    if not it.get("rollback") and new_id:
        step(ct, "Roll-back is off: the new container is left as it is, the old one is kept stopped as " + parked, "warn")
        return why
    return ("rolledback:" + why) if put_back(ct, c["Id"], name, new_id, renamed) else why


def redeploy_compose(ct, c, old_img, ref, it, base):
    labels = c["Config"].get("Labels") or {}
    name = c["Name"].lstrip("/")
    step(ct, f"Compose project {labels['com.docker.compose.project']}: recreating service {labels['com.docker.compose.service']}")
    try:
        compose_up(c, labels, base)
        step(ct, "New container started")
        why = wait_ok(name, it.get("health"))
    except (DockerError, OSError, subprocess.TimeoutExpired) as e:
        why = nice(e) or "Docker didn't answer"
    if why is True:
        step(ct, "Healthy and running" if it.get("health") and has_health(name) else "Still running after 15 s", "ok")
        return True
    step(ct, why, "bad")
    if not it.get("rollback"):
        return why
    # put the old image back under the tag, and let Compose recreate it again
    tag = ref.rsplit(":", 1) if ":" in ref.rsplit("/", 1)[-1] else (ref, "latest")
    try:
        dk("POST", f"/images/{u(old_img['Id'])}/tag?repo={u(tag[0])}&tag={u(tag[1])}", ok=(201,))
        compose_up(c, labels, base)
        back = wait_ok(name, False, 45)
    except (DockerError, OSError, subprocess.TimeoutExpired) as e:
        back = nice(e) or "Docker didn't answer"
    step(ct, "Rolled back: the old image is in use again" if back is True else f"Roll-back didn't work either: {back}", "warn" if back is True else "bad")
    return "rolledback:" + why


def run_one(it, self_id, detached, base):
    name = ct = it["name"]
    T0[ct] = time.time()
    res = {"ev": "result", "ct": ct, "res": "failed", "from": "", "to": "", "ref": "", "stage": "check"}
    old_id = None     # set once a running container is about to be replaced
    try:
        c = dk("GET", f"/containers/{u(name)}/json")
        ref = res["ref"] = c["Config"]["Image"]
        if self_id and c["Id"] == self_id and it["mode"] == "redeploy" and not detached:
            it = dict(it, mode="download")   # replacing itself is done by a separate run that outlives Pi Pilot
            res["self"] = True
        old_img = image(c["Image"])
        res["from"] = label(old_img, ref)
        if "@" in ref or ref.startswith("sha256:"):
            step(ct, "Pinned to one digest: nothing newer to fetch", "muted")
            return dict(res, res="skipped")
        # A local build has no registry digest. But with Docker's containerd image store, an image that was pulled
        # also loses its digest once a newer download takes its tag, so only call it local when the tag has none either.
        if not digests(old_img) and not digests(image(ref)):
            step(ct, "Built on this server, not pulled from a registry", "muted")
            return dict(res, res="skipped")
        dg, err = lookup(ref)  # noqa: F821  (from imgcheck.py, sent ahead of this file)
        if err == "Needs a login":
            # Docker Hub answers "login" for a repository it doesn't have, so this is a private image or one built here.
            step(ct, f"{ref} isn't a public image: it's private or built on this server, so Pi Pilot leaves it alone", "muted")
            return dict(res, res="skipped")
        if err:
            step(ct, f"Couldn't check {ref}: {err}", "bad")
            return res
        if dg in digests(old_img):
            step(ct, f"{ref} is up to date", "ok")
            return dict(res, res="current", to=res["from"])
        tag_img = image(ref)
        if tag_img and dg in digests(tag_img) and tag_img["Id"] != c["Image"]:
            new_img = tag_img
            res["from"], res["to"] = pair(old_img, new_img, ref)
            res["new_id"] = new_img["Id"]
            if res.get("self"):
                step(ct, "The newer image is downloaded: Pi Pilot replaces itself in a separate run that carries on while it restarts")
                return dict(res, res="waiting")
            if it["mode"] == "download" or c["State"].get("Status") != "running":
                step(ct, f"The newer {ref} is already downloaded and waiting", "muted")
                return dict(res, res="waiting")
            step(ct, f"The newer {ref} is already downloaded")
        else:
            step(ct, f"The registry has a newer {ref}: downloading")
            p = subprocess.run(["docker", "pull", ref], capture_output=True, text=True, timeout=1800)
            if p.returncode != 0:
                step(ct, "Download failed: " + ((p.stderr or p.stdout).strip().splitlines() or ["?"])[-1][:200], "bad")
                return res
            new_img = image(ref)
            if not new_img or new_img["Id"] == c["Image"]:
                step(ct, f"{ref} is up to date", "ok")
                return dict(res, res="current", to=res["from"])
            step(ct, f"Downloaded the new image ({mb(new_img.get('Size'))})")
        res["from"], res["to"] = pair(old_img, new_img, ref)
        res["new_id"] = new_img["Id"]
        clean_downloads(ct, ref, {new_img["Id"], c["Image"]}, it.get("prev") or ())
        if res.get("self"):
            step(ct, "Pi Pilot replaces itself in a separate run that carries on while it restarts")
            return dict(res, res="downloaded")
        if it["mode"] == "download":
            step(ct, "Waiting for you to redeploy: Download Only is set", "muted")
            return dict(res, res="downloaded")
        if c["State"].get("Status") != "running":
            step(ct, "It isn't running, so it's left stopped. The new image is ready for its next start.", "muted")
            return dict(res, res="downloaded")
        labels = c["Config"].get("Labels") or {}
        files = [f for f in (labels.get("com.docker.compose.project.config_files") or "").split(",") if f]
        use_compose = labels.get("com.docker.compose.service") and files and all(os.path.isfile(f) for f in files) and base
        if labels.get("com.docker.compose.service") and not use_compose:
            step(ct, "Its Compose files aren't readable here, so it's recreated with the same settings instead", "muted")
        old_id = c["Id"]
        res["stage"] = "update"     # from here a failure means the update itself didn't work
        ok = redeploy_compose(ct, c, old_img, ref, it, base) if use_compose else redeploy_clone(ct, c, old_img, ref, it)
        if ok is not True:
            ensure_running(ct, name, old_id)
        old_id = None
        if ok is True:
            if it.get("prune", True):
                try:
                    dk("DELETE", f"/images/{u(c['Image'])}")
                    step(ct, f"Removed the old image ({res['from']}, {mb((old_img or {}).get('Size'))} freed)", "ok")
                except DockerError:
                    step(ct, "Kept the old image: something else still uses it", "muted")
                clean_downloads(ct, ref, {new_img["Id"]}, it.get("prev") or ())
            else:
                step(ct, f"Kept the old image ({res['from']}): Remove The Old Image is off", "muted")
            return dict(res, res="updated")
        return dict(res, res="rolledback" if str(ok).startswith("rolledback:") else "failed")
    except (DockerError, OSError, subprocess.TimeoutExpired, KeyError, ValueError) as e:
        step(ct, f"Stopped: {nice(e) or 'Docker did not answer'}", "bad")
        if old_id:
            ensure_running(ct, name, old_id)
        return res


def main():
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    job = json.loads(sys.argv[1])
    base = compose_cmd()
    for it in job["items"]:
        out(dict(run_one(it, job.get("self"), job.get("detached"), base), t=round(time.time() - T0.get(it["name"], time.time()))))
    out({"ev": "end"})


main()
