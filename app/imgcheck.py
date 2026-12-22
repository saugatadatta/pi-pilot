"""Is a container's image the newest one its registry has?

Pi Pilot asks the image's registry for the digest its tag points to now (a HEAD
request for the manifest, which Docker Hub doesn't count as a pull) and
compares it with the digests Docker recorded when the image was pulled.
Nothing is downloaded. Only public images can be checked: a registry that
wants a login gives "Can't Check".
"""
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
])
TTL = 6 * 3600          # a result is reused for 6 hours unless the user asks to check now
UA = "pi-pilot-image-check"
_cache = {}             # (registry, repo, tag) -> (time, digest or None, error)


def parse_ref(ref):
    """'nginx' -> ('registry-1.docker.io', 'library/nginx', 'latest', 'docker.io/library/nginx')."""
    if "@" in ref:
        return None
    name, tag = ref, "latest"
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        name, tag = ref.rsplit(":", 1)
    first, _, rest = name.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        reg, repo = first, rest
    else:
        reg, repo = "docker.io", name
    if reg == "docker.io":
        if "/" not in repo:
            repo = "library/" + repo
        api = "registry-1.docker.io"
    else:
        api = reg
    return api, repo, tag, f"{reg}/{repo}"


def _req(url, headers, method="HEAD"):
    r = urllib.request.Request(url, headers={"User-Agent": UA, **headers}, method=method)
    return urllib.request.urlopen(r, timeout=12)


def _token(challenge, repo):
    """Anonymous pull token from the realm the registry named in WWW-Authenticate."""
    if not challenge.lower().startswith("bearer "):
        raise PermissionError("Needs a login")
    p = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
    if "realm" not in p:
        raise PermissionError("Needs a login")
    q = {"scope": p.get("scope") or f"repository:{repo}:pull"}
    if p.get("service"):
        q["service"] = p["service"]
    with _req(p["realm"] + "?" + urllib.parse.urlencode(q), {}, "GET") as r:
        d = json.loads(r.read() or b"{}")
    t = d.get("token") or d.get("access_token")
    if not t:
        raise PermissionError("Needs a login")
    return t


def _remote_digest(api, repo, tag):
    url = f"https://{api}/v2/{repo}/manifests/{urllib.parse.quote(tag)}"
    h = {"Accept": ACCEPT}
    for attempt in range(2):
        try:
            with _req(url, h) as r:
                dg = r.headers.get("Docker-Content-Digest")
            if dg:
                return dg
            with _req(url, h, "GET") as r:     # registries that leave the digest out of HEAD
                return "sha256:" + hashlib.sha256(r.read()).hexdigest()
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0:
                h["Authorization"] = "Bearer " + _token(e.headers.get("WWW-Authenticate", ""), repo)
                continue
            if e.code in (401, 403):
                raise PermissionError("Needs a login") from e
            if e.code == 404:
                raise LookupError("Tag not found on the registry") from e
            if e.code == 429:
                raise LookupError("The registry is limiting requests; try later") from e
            raise LookupError(f"Registry answered {e.code}") from e
    raise PermissionError("Needs a login")


def _get_json(url, h, limit=4_000_000):
    """GET a registry document. The login goes only to the registry itself: blobs redirect to a CDN that must not see it."""
    r = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": h.get("Accept", "*/*")}, method="GET")
    if h.get("Authorization"):
        r.add_unredirected_header("Authorization", h["Authorization"])
    with urllib.request.urlopen(r, timeout=12) as resp:
        return json.loads(resp.read(limit) or b"{}")


def image_volumes(ref, arch="amd64", variant=""):
    """The VOLUME paths an image declares (where it keeps its data), from its registry; None when unreadable."""
    c = image_config(ref, arch, variant)
    return c["volumes"] if c else None


def image_config(ref, arch="amd64", variant=""):
    """What an image declares about itself, from its registry, for one processor: its VOLUME paths (where it keeps
    its data) and the USER it runs as ("" for root). None when it can't be read. Costs one manifest GET (and one
    more for a multi-arch list) plus the small config blob."""
    p = parse_ref(ref)
    if not p:
        return None
    api, repo, tag, _ = p
    h = {"Accept": ACCEPT}

    def get(url):
        for attempt in range(2):
            try:
                return _get_json(url, h)
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 0:
                    h["Authorization"] = "Bearer " + _token(e.headers.get("WWW-Authenticate", ""), repo)
                    continue
                raise
    try:
        m = get(f"https://{api}/v2/{repo}/manifests/{urllib.parse.quote(tag)}")
        if m.get("manifests"):
            def score(x):
                pl = x.get("platform") or {}
                if pl.get("os") not in (None, "linux") or pl.get("architecture") != arch:
                    return -1
                # 32-bit ARM: a v7 server can't run a v8-only build; a v6 build runs on v7
                if arch == "arm" and variant and pl.get("variant") and pl.get("variant") > variant:
                    return -1
                return 2 if (pl.get("variant") or "") == variant else 1
            best = max(m["manifests"], key=score, default=None)
            if not best or score(best) < 0:
                plats = sorted({"/".join(x for x in (pl.get("architecture"), pl.get("variant")) if x)
                                for pl in ((y.get("platform") or {}) for y in m["manifests"])
                                if pl.get("os") in (None, "linux") and pl.get("architecture") not in (None, "unknown")})
                return {"volumes": [], "user": "", "arch_ok": False, "platforms": plats} if plats else None
            h["Accept"] = ACCEPT
            m = get(f"https://{api}/v2/{repo}/manifests/{best['digest']}")
        dg = (m.get("config") or {}).get("digest")
        if not dg:
            return None
        h["Accept"] = "*/*"
        c = get(f"https://{api}/v2/{repo}/blobs/{dg}")
        cf = c.get("config") or {}
        a = c.get("architecture") or ""
        # a single-processor image (no list): Docker would download it and then fail with "exec format error"
        ok = not a or a == arch or (arch == "arm" and a == "arm")
        return {"volumes": sorted((cf.get("Volumes") or {}).keys()), "user": str(cf.get("User") or ""), "arch_ok": ok,
                "ports": sorted((cf.get("ExposedPorts") or {}).keys()), "env": [str(x) for x in cf.get("Env") or []][:200],
                "platforms": [] if ok else ["/".join(x for x in (a, c.get("variant")) if x)],
                "size": sum(int(x.get("size") or 0) for x in m.get("layers") or [])}
    except (urllib.error.URLError, OSError, ValueError, PermissionError, LookupError, KeyError, TypeError):
        return None


def lookup(ref):
    """(digest, None) or (None, reason) for one image reference."""
    p = parse_ref(ref)
    if not p:
        return None, "Pinned to a digest"
    try:
        return _remote_digest(*p[:3]), None
    except (PermissionError, LookupError) as e:
        return None, str(e)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, "Registry not reachable: " + str(getattr(e, "reason", e))[:80]


def cache_key(sid, ref):
    p = parse_ref(ref)
    return (sid,) + (p[:3] if p else (ref,))


def cached(sid, ref, fresh):
    hit = _cache.get(cache_key(sid, ref))
    # a failed check (a DNS hiccup, a busy registry) is retried after 10 minutes, not 6 hours
    if hit and not fresh and time.time() - hit[0] < (600 if hit[2] else TTL):
        return hit[1], hit[2]
    return None


def remember(sid, ref, dg, err):
    _cache[cache_key(sid, ref)] = (time.time(), dg, err)


def forget(sid, refs):
    """Drop cached answers for these images (after a pull)."""
    for ref in refs:
        _cache.pop(cache_key(sid, ref), None)


def compare(images, digests):
    """images: {ref: {"id", "digests"}}; digests: {ref: (registry digest, error)}.
    Returns {ref: {"state": current|update|local|unknown, "why", "id"}}. The page compares
    "id" with each container's own image to spot an update pulled but not yet in use."""
    out = {}
    for ref, d in images.items():
        if not d.get("digests"):
            out[ref] = {"state": "local", "why": "Built on this server, not pulled from a registry", "id": d["id"]}
            continue
        dg, err = digests.get(ref, (None, "Not checked"))
        if err:
            out[ref] = {"state": "unknown", "why": err, "id": d["id"]}
        elif dg not in {x.split("@", 1)[1] for x in d["digests"] if "@" in x}:
            out[ref] = {"state": "update", "why": "The registry has a newer image for this tag", "id": d["id"]}
        else:
            out[ref] = {"state": "current", "why": "Same image as the registry has now", "id": d["id"]}
    return out


if __name__ == "__main__":
    # Run on the managed server (it is the one that pulls): python3 - '["nginx:latest", ...]'
    import sys
    from concurrent.futures import ThreadPoolExecutor
    refs = json.loads(sys.argv[1])
    with ThreadPoolExecutor(4) as ex:
        print(json.dumps(dict(zip(refs, ex.map(lookup, refs)))))
