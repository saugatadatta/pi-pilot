"""Deploy from a template: the community's Portainer app-template lists (format v2 or v3), reused as they are.

Pi Pilot downloads each list (never bundles it), keeps a copy in <data>/templates so the gallery opens offline,
and shows a list only on the processor types it suits (Show On: all, ARM or x86). A template becomes an ordinary
compose file in the Compose window, where Check runs before anything is deployed:
  type 1 (one container)  -> a compose file written from its image, ports, variables and folders
  type 3 (compose stack)  -> its compose file, fetched from the template's GitHub repository
  type 2 (Swarm stack)    -> skipped: Pi Pilot doesn't manage Swarm.

App-wide settings (appstore "tpl_settings"): sources [{id, name, url, show, on}], data_root; pasted templates
in appstore "tpl_custom". A source URL may contain {arch}: amd64, arm64 or arm32 for the server it's opened for.
"""
import asyncio
import datetime
import hashlib
import html
import json
import logging
import os
import posixpath
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from jobs import DATA, appstore
from web import HTTPError, Response, json_response

log = logging.getLogger("pipilot.templates")

CACHE = os.path.join(DATA, "templates")
MAX_LIST = 8 * 1024 * 1024
MAX_STACK = 256 * 1024
MAX_LOGO = 400 * 1024
STALE = 24 * 3600
NAME_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")
ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64",
        "armv7l": "arm32", "armv6l": "arm32", "armhf": "arm32", "armv8l": "arm32"}
RAW = "https://raw.githubusercontent.com/"
DEFAULT_SOURCES = [
    {"id": "pihosted", "name": "pi-hosted", "show": "arm", "on": True,
     "url": RAW + "novaspirit/pi-hosted/master/template/portainer-v3-{arch}.json"},
    {"id": "lsio", "name": "LinuxServer.io", "show": "all", "on": True,
     "url": RAW + "technorabilia/portainer-templates/main/lsio/templates/templates.json"},
    {"id": "portainer", "name": "Portainer", "show": "x86", "on": True,
     "url": RAW + "portainer/templates/v3/templates.json"},
    {"id": "lissy93", "name": "Lissy93", "show": "x86", "on": True,
     "url": RAW + "Lissy93/portainer-templates/main/templates.json"},
]
SHOW = ("all", "arm", "x86")
LOGO_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml", "image/x-icon",
              "image/vnd.microsoft.icon")


# ---------------- settings ----------------
def settings():
    s = appstore.get("tpl_settings") or {}
    return {"sources": s.get("sources") or [dict(x) for x in DEFAULT_SOURCES], "data_root": s.get("data_root") or "/data"}


def custom():
    return appstore.get("tpl_custom") or {}


def _clean_sources(lst):
    if not isinstance(lst, list) or len(lst) > 20:
        raise HTTPError(400, "Up to 20 template lists")
    out, seen = [], set()
    for x in lst:
        if not isinstance(x, dict):
            raise HTTPError(400, "Bad template list")
        url = str(x.get("url", "")).strip()
        name = re.sub(r"\s+", " ", str(x.get("name", "")).strip())[:40]
        if not name:
            raise HTTPError(400, "Every list needs a name")
        if not url.startswith("https://") or len(url) > 400 or any(c.isspace() for c in url):
            raise HTTPError(400, f"{name}: the address must start with https://")
        sid = re.sub(r"[^a-z0-9]+", "-", str(x.get("id") or name).lower()).strip("-")[:30] or "list"
        while sid in seen or sid == "custom":
            sid += "-2"
        seen.add(sid)
        show = x.get("show") if x.get("show") in SHOW else "all"
        out.append({"id": sid, "name": name, "url": url, "show": show, "on": bool(x.get("on", True))})
    return out


# ---------------- downloading ----------------
def _get_list(url, etag):
    """A list, or None when it hasn't changed since the copy tagged `etag` (GitHub answers 304)."""
    if not url.startswith("https://"):
        raise RuntimeError("Only https:// addresses")
    h = {"User-Agent": "pi-pilot (+https://github.com/saugatadatta/pi-pilot)", "Accept": "application/json"}
    if etag:
        h["If-None-Match"] = etag
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=25) as r:
            data = r.read(MAX_LIST + 1)
            tag = r.headers.get("etag") or ""
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None, etag
        raise RuntimeError(f"The server answered {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"Couldn't download it: {getattr(e, 'reason', e)}") from None
    if len(data) > MAX_LIST:
        raise RuntimeError(f"Bigger than {MAX_LIST // 1048576} MB")
    return data, tag


def _get(url, limit, accept="*/*"):
    if not url.startswith("https://"):
        raise RuntimeError("Only https:// addresses")
    req = urllib.request.Request(url, headers={"User-Agent": "pi-pilot (+https://github.com/saugatadatta/pi-pilot)",
                                               "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            data = r.read(limit + 1)
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"The server answered {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"Couldn't download it: {getattr(e, 'reason', e)}") from None
    if len(data) > limit:
        raise RuntimeError(f"Bigger than {limit // 1048576 or 1} MB")
    return data, ctype


def _upstream_date(url):
    """When the file last changed on GitHub (the last commit that touched it), or None."""
    m = re.match(r"https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$", url)
    if not m:
        return None
    o, r, ref, path = m.groups()
    api = (f"https://api.github.com/repos/{o}/{r}/commits?per_page=1&sha={urllib.parse.quote(ref)}"
           f"&path={urllib.parse.quote(path)}")
    try:
        d = json.loads(_get(api, 512 * 1024, "application/vnd.github+json")[0])
        iso = d[0]["commit"]["committer"]["date"]
        return datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (RuntimeError, ValueError, KeyError, IndexError, TypeError):
        return None


def _key(url):
    return hashlib.sha256(url.encode()).hexdigest()[:20]


def _read_cache(url):
    try:
        with open(os.path.join(CACHE, _key(url) + ".json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _parse(raw):
    d = json.loads(raw)
    t = d.get("templates") if isinstance(d, dict) else d if isinstance(d, list) else None
    if not isinstance(t, list):
        raise RuntimeError("Not a template list: no \"templates\" in it")
    return [x for x in t if isinstance(x, dict)], str(d.get("version", "")) if isinstance(d, dict) else ""


def _refresh_sync(url):
    old = _read_cache(url)
    raw, tag = _get_list(url, (old or {}).get("etag", ""))
    if raw is None:
        # unchanged upstream: keep the copy, just note that it was checked
        c = old
        c["fetched"] = time.time()
    else:
        try:
            tpls, ver = _parse(raw)
        except ValueError:
            raise RuntimeError("Not a template list: it isn't JSON") from None
        c = {"url": url, "fetched": time.time(), "updated": _upstream_date(url), "version": ver, "templates": tpls, "etag": tag}
    tpls = c["templates"]
    os.makedirs(CACHE, exist_ok=True)
    p = os.path.join(CACHE, _key(url) + ".json")
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(c, f)
    os.replace(p + ".tmp", p)
    with open(p[:-5] + ".meta", "w", encoding="utf-8") as f:     # small, for App Settings: no need to read the list
        json.dump({"fetched": c["fetched"], "updated": c["updated"], "count": sum(1 for i, t in enumerate(tpls) if _norm("", i, t))}, f)
    return c


def list_info(src):
    """When a list was last changed upstream and last downloaded, for any processor type it was opened for."""
    best = None
    for a in sorted(set(ARCH.values())):
        try:
            with open(os.path.join(CACHE, _key(src["url"].replace("{arch}", a)) + ".meta"), encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        if not best or m.get("fetched", 0) > best.get("fetched", 0):
            best = m
    return best


_busy = {}


async def refresh(url):
    """One download per address at a time; later callers wait for it."""
    if url in _busy:
        return await asyncio.shield(_busy[url])
    fut = asyncio.get_running_loop().run_in_executor(None, _refresh_sync, url)
    _busy[url] = fut
    try:
        return await fut
    finally:
        _busy.pop(url, None)


# ---------------- which lists, for this server ----------------
async def server_arch():
    from api_core import device_info
    try:
        m = (await device_info()).get("arch", "") or ""
    except Exception:  # noqa: BLE001 - an offline server still gets a gallery
        m = ""
    return ARCH.get(m, "amd64")


def applies(src, arch):
    fam = "arm" if arch.startswith("arm") else "x86"
    return src["show"] == "all" or src["show"] == fam


def _text(v, cap):
    v = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>", "\n", str(v or ""))   # keep the template's line breaks
    v = html.unescape(re.sub(r"<[^>]+>", " ", v))
    v = re.sub(r"!?\[([^\]]*)\]\([^)\s]*\)", r"\1", v)          # markdown links: just their text
    v = re.sub(r"[ \t]+", " ", v)
    v = re.sub(r" ?\n ?", "\n", v)
    v = re.sub(r"\n{3,}", "\n\n", v).strip()
    return v[:cap] + ("…" if len(v) > cap else "")


def _env(lst):
    out = []
    for e in lst if isinstance(lst, list) else []:
        if not isinstance(e, dict) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", str(e.get("name", ""))):
            continue
        sel = [{"text": _text(o.get("text", o.get("value")), 80), "value": str(o.get("value", "")), "default": bool(o.get("default"))}
               for o in e["select"] if isinstance(o, dict)] if isinstance(e.get("select"), list) else []
        out.append({"name": e["name"], "label": _text(e.get("label") or e["name"], 80), "desc": _text(e.get("description"), 240),
                    "default": str(e.get("default", "")), "preset": bool(e.get("preset")), "select": sel})
    return out


def _norm(src_id, i, t):
    typ = {1: "container", 3: "stack"}.get(t.get("type"))
    if not typ or t.get("platform") not in (None, "", "linux") or not t.get("title"):
        return None
    repo = t.get("repository") if isinstance(t.get("repository"), dict) else {}
    if typ == "container" and not isinstance(t.get("image"), str):
        return None
    if typ == "stack" and not (repo.get("url") and repo.get("stackfile")):
        return None
    cats = [_text(c, 30) for c in t["categories"] if isinstance(c, str)][:5] if isinstance(t.get("categories"), list) else []
    return {"id": f"{src_id}:{i}", "src": src_id, "type": typ, "title": _text(t["title"], 60),
            "desc": _text(t.get("description"), 600), "note": _text(t.get("note"), 1500), "cats": cats,
            "logo": bool(isinstance(t.get("logo"), str) and t["logo"].startswith("https://")),
            "image": t.get("image", "") if typ == "container" else "",
            "repo": f'{repo.get("url", "")} · {repo.get("stackfile", "")}' if typ == "stack" else "",
            "ports": [p for p in t["ports"] if isinstance(p, str)][:20] if isinstance(t.get("ports"), list) else [],
            "env": _env(t.get("env")), "name": t["name"] if isinstance(t.get("name"), str) else "",
            "moves_dirs": typ == "container" and any(isinstance(v, dict) and isinstance(v.get("bind"), str) and _moves(v["bind"])
                                                         for v in (t.get("volumes") if isinstance(t.get("volumes"), list) else []))}


LOGOS = {}            # icon key -> its address, for every list Pi Pilot has read
_logo_scan = [0.0]


def _logo_key(t):
    u = t.get("logo") if isinstance(t, dict) else None
    if isinstance(u, str) and u.startswith("https://"):
        k = _key(u)
        LOGOS[k] = u
        return k
    return ""


def _scan_logos():
    """After a restart, before the gallery was opened: learn the icons from the copies on disk (at most once a minute)."""
    if time.time() - _logo_scan[0] < 60:
        return
    _logo_scan[0] = time.time()
    try:
        names = [n for n in os.listdir(CACHE) if n.endswith(".json")]
    except OSError:
        names = []
    for n in names:
        try:
            with open(os.path.join(CACHE, n), encoding="utf-8") as f:
                for t in json.load(f).get("templates", []):
                    _logo_key(t)
        except (OSError, ValueError, AttributeError):
            continue
    try:
        for t in _parse(custom().get("text") or "{}")[0]:
            _logo_key(t)
    except (ValueError, RuntimeError):
        pass


async def gallery(force=False):
    """The lists that suit this server: missing ones (or all, with force) are downloaded now,
    stale ones refreshed in the background."""
    arch = await server_arch()
    st = settings()
    out_src, out_tpl, seen = [], [], set()
    lists = [dict(s) for s in st["sources"]]
    cu = custom()
    if cu.get("text"):
        lists.append({"id": "custom", "name": "Your Templates", "url": "", "show": "all", "on": True})
    for s in lists:
        info = {"id": s["id"], "name": s["name"], "show": s["show"], "on": s["on"], "applies": applies(s, arch),
                "fetched": None, "updated": None, "count": 0, "error": ""}
        out_src.append(info)
        if not (s["on"] and info["applies"]):
            continue
        if s["id"] == "custom":
            try:
                tpls, _ = _parse(cu["text"])
                c = {"templates": tpls, "fetched": cu.get("t"), "updated": cu.get("t")}
            except (ValueError, RuntimeError) as e:
                info["error"] = f"Your pasted templates can't be read: {e}"
                continue
        else:
            url = s["url"].replace("{arch}", arch)
            c = _read_cache(url)
            try:
                if force or not c:
                    c = await refresh(url)
                elif time.time() - c.get("fetched", 0) > STALE:
                    asyncio.get_running_loop().create_task(_quiet_refresh(url))
            except RuntimeError as e:
                info["error"] = str(e)
                if not c:
                    continue
        info.update(fetched=c.get("fetched"), updated=c.get("updated"))
        for i, t in enumerate(c.get("templates", [])):
            n = _norm(s["id"], i, t)
            if not n:
                continue
            k = (n["title"].lower(), n["image"] or n["repo"])
            if k in seen:
                continue
            seen.add(k)
            n["logo"] = _logo_key(t) if n["logo"] else ""
            out_tpl.append(n)
            info["count"] += 1
    return {"arch": arch, "sources": out_src, "templates": out_tpl, "data_root": st["data_root"]}


def _logo_path(url):
    return os.path.join(CACHE, "logos", _key(url))


def _fetch_logo(url):
    """Download one icon into the cache; returns (data, type). Only images, at most MAX_LOGO."""
    data, ctype = _get(url, MAX_LOGO, "image/*")
    if ctype not in LOGO_TYPES and data.lstrip()[:5] in (b"<?xml", b"<svg "):
        ctype = "image/svg+xml"
    if ctype not in LOGO_TYPES:
        raise RuntimeError("Not an image")
    p = _logo_path(url)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "wb") as f:
        f.write(data)
    os.replace(p + ".tmp", p)
    with open(p + ".type", "w", encoding="utf-8") as f:
        f.write(ctype)
    return data, ctype


# ---------------- background cache ----------------
# Where a server has Docker, Pi Pilot keeps the lists that suit it and every icon in them on disk ahead of time,
# so the gallery opens at once. Lists are checked with their ETag (an unchanged list costs one short request),
# icons are fetched one at a time with a pause, failed ones are tried again after a week, and icons that no list
# uses any more are removed.
WARM_EVERY = 6 * 3600
WARM_FIRST = 90
LOGO_RETRY = 7 * 24 * 3600
WARM = {"t": None, "running": False, "docker": 0, "lists": 0, "icons": 0, "cached": 0, "failed": 0, "new": 0, "size": 0, "error": ""}


def _failed_path():
    return os.path.join(CACHE, "logos", "failed.json")


def _load_failed():
    try:
        with open(_failed_path(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_failed(d):
    os.makedirs(os.path.dirname(_failed_path()), exist_ok=True)
    with open(_failed_path(), "w", encoding="utf-8") as f:
        json.dump(d, f)


async def _docker_arches():
    """{processor type} of every server with Docker. A server that can't be reached keeps the type seen last."""
    import contextvars
    import ctx
    import servers
    from api_core import device_info
    known = appstore.get("tpl_arches") or {}
    out = {}
    for s in list(servers.registry.servers.values()):
        inf = (s.cache.get("info") or {}).get("v") or {}
        if not inf:
            c = contextvars.copy_context()
            c.run(ctx.CURRENT.set, s)
            try:
                inf = await asyncio.wait_for(asyncio.get_running_loop().create_task(device_info(), context=c), 60)
            except Exception:  # noqa: BLE001 - offline: use what was seen before
                inf = {}
        docker = inf.get("docker") if inf else s.cfg.get("docker")
        arch = ARCH.get(inf.get("arch", ""), "") if inf else ""
        arch = arch or known.get(s.id, {}).get("arch", "")
        if arch:
            known[s.id] = {"arch": arch, "docker": bool(docker)}
        if docker and arch:
            out[s.id] = arch
    known = {k: v for k, v in known.items() if k in servers.registry.servers}
    appstore.put("tpl_arches", known)
    return set(out.values())


async def warm_once():
    if WARM["running"]:
        return
    WARM.update(running=True, error="")
    loop = asyncio.get_running_loop()
    try:
        arches = await _docker_arches()
        WARM["docker"] = len(arches)
        if not arches:          # no server has Docker: nothing to keep ready, nothing downloaded
            WARM.update(t=time.time(), lists=0, icons=0, new=0, failed=0)
            return
        st = settings()
        urls = []
        for src in st["sources"]:
            if src["on"]:
                urls += [src["url"].replace("{arch}", a) for a in sorted(arches) if applies(src, a)]
        urls = list(dict.fromkeys(urls))
        logos, all_read = {}, True
        for url in urls:
            c = _read_cache(url)
            if not c or time.time() - c.get("fetched", 0) > WARM_EVERY - 600:
                try:
                    c = await refresh(url)
                except RuntimeError as e:
                    log.info("Template list %s not refreshed: %s", url, e)
                    if not c:
                        all_read = False
                        continue
            for t in c.get("templates", []):
                k = _logo_key(t)
                if k:
                    logos[k] = LOGOS[k]
        cu = custom()
        if cu.get("text"):
            try:
                for t in _parse(cu["text"])[0]:
                    k = _logo_key(t)
                    if k:
                        logos[k] = LOGOS[k]
            except (ValueError, RuntimeError):
                pass
        failed = _load_failed()
        now = time.time()
        new = 0
        for k, url in logos.items():
            p = _logo_path(url)
            if os.path.exists(p) and os.path.exists(p + ".type"):
                continue
            if now - failed.get(k, 0) < LOGO_RETRY:
                continue
            try:
                await loop.run_in_executor(None, _fetch_logo, url)
                failed.pop(k, None)
                new += 1
            except (RuntimeError, OSError):
                failed[k] = now
            await asyncio.sleep(0.4)          # gentle on the icon hosts and on a small server
        # icons no list uses any more: only when every list could be read, so a bad network day removes nothing
        d = os.path.join(CACHE, "logos")
        if all_read and urls:
            keep = set(logos)
            for f in os.listdir(d) if os.path.isdir(d) else []:
                base = f.split(".")[0]
                if re.fullmatch(r"[0-9a-f]{20}", base) and base not in keep:
                    try:
                        os.remove(os.path.join(d, f))
                    except OSError:
                        pass
            failed = {k: v for k, v in failed.items() if k in keep}
        _save_failed(failed)
        cached = size = 0
        for f in os.listdir(d) if os.path.isdir(d) else []:
            if re.fullmatch(r"[0-9a-f]{20}", f):
                cached += 1
                try:
                    size += os.path.getsize(os.path.join(d, f))
                except OSError:
                    pass
        WARM.update(t=time.time(), lists=len(urls), icons=len(logos), cached=cached, new=new,
                    failed=sum(1 for k in failed if k in logos), size=size)
        if new:
            log.info("Templates cached: %d lists, %d new icons (%d of %d on disk)", len(urls), new, cached, len(logos))
    except Exception as e:  # noqa: BLE001 - never stop the loop
        WARM["error"] = str(e)[:200]
        log.warning("Template cache: %s", e)
    finally:
        WARM["running"] = False


async def warm_loop():
    await asyncio.sleep(WARM_FIRST)          # let the servers connect first
    while True:
        await warm_once()
        await asyncio.sleep(WARM_EVERY)


def start():
    asyncio.get_running_loop().create_task(warm_loop())


async def _quiet_refresh(url):
    try:
        await refresh(url)
    except RuntimeError as e:
        log.info("Template list %s not refreshed: %s", url, e)


async def _find(tid):
    """The raw template behind an id like "lissy93:12", from the copy on disk."""
    src_id, _, idx = str(tid or "").partition(":")
    if not idx.isdigit():
        raise HTTPError(400, "Unknown template")
    if src_id == "custom":
        try:
            tpls, _ = _parse(custom().get("text") or "{}")
        except (ValueError, RuntimeError):
            raise HTTPError(404, "Your pasted templates can't be read") from None
    else:
        s = next((x for x in settings()["sources"] if x["id"] == src_id), None)
        if not s:
            raise HTTPError(404, "That template list isn't in App Settings any more")
        c = _read_cache(s["url"].replace("{arch}", await server_arch()))
        if not c:
            raise HTTPError(404, "Open the template gallery again: the list isn't downloaded")
        tpls = c["templates"]
    i = int(idx)
    if i >= len(tpls):
        raise HTTPError(404, "That template isn't in the list any more: refresh the gallery")
    return tpls[i]


# ---------------- a template -> a compose file ----------------
def _q(v):
    """A YAML double-quoted string (JSON's form is valid YAML)."""
    return json.dumps(str(v), ensure_ascii=False)


# where the lists keep app data: Portainer's own folder, LinuxServer.io's /srv/lsio, or nowhere at all
APPDATA = re.compile(r"^/(portainer/Files/AppData|portainer/Files|srv/lsio)(/|$)")


# the same folders inside a stack's compose file: only where a path starts (after a space, quote, "-" or "=")
APPDATA_IN_YAML = re.compile(r"(?<=[\s'\"=-])/(?:portainer/Files/AppData(?:/Config)?|portainer/Files|srv/lsio)(?=/|[\s'\":])")

# Portainer's media folders (/portainer/Books, /portainer/Music…): like app data, they move into the
# app's own folder, <data folder>/<app>/books, <data folder>/<app>/music…, so each app keeps its files together
SHARED = re.compile(r"^/portainer/(?!Files(?:/|$))([A-Za-z0-9._-]+)(/.*)?$")
SHARED_IN_YAML = re.compile(r"(?<=[\s'\"=-])/portainer/(?!Files(?:/|[\s'\":]))([A-Za-z0-9._-]+)(?=/|[\s'\":])")


# a stack's short-form volume line: "- /host/folder:/in/container[:ro]", quoted or not
VOL_LINE = re.compile(r"""^(\s*-\s*["']?)(/[^:"'\s]*):(/[^:"'\s]*)((?::[a-z,]+)?["']?\s*(?:#.*)?)$""")

# The server's own files a template may need (the clock, the Docker socket, devices, logs, the whole disk
# read-only for monitors…) stay where they are; every other folder is the app's data and goes in its own folder.
SYSTEM = re.compile(r"^/(?:$|(?:etc|dev|sys|proc|run|var/run|var/log|var/lib/docker|lib|lib64|usr|boot|bin|sbin|root|home|tmp|snap|opt/vc)(?:/|$))")


def _moves(b, base=""):
    """True when a template's host folder will be put in the app's own folder."""
    return bool(b) and not SYSTEM.match(b) and not (base and (b == base or b.startswith(base + "/")))


def _tail(container, used, owner=""):
    """A folder name from where the folder shows up inside the container (/config -> config); when that name is
    taken, the whole path, then the service's name in front (db-config), then a number."""
    clean = lambda x: re.sub(r"[^A-Za-z0-9._-]+", "-", x).strip("-.")
    first = clean(container.rstrip("/").rsplit("/", 1)[-1]) or "data"
    for tail in (first, clean(container.strip("/")), clean(f"{owner}-{first}") if owner else ""):
        if tail and tail not in used:
            break
    else:
        tail = next(f"{first}{i}" for i in range(2, 999) if f"{first}{i}" not in used)
    used.add(tail)
    return tail


def _bind(b, name, container, root, used, moved=None):
    """Every folder the app keeps goes to <root>/<name>/<folder>, named after where it shows up inside the
    container, whatever the template had (Portainer's folders, /srv/lsio, /mnt/…, /data/Music). The server's own
    files (/etc/localtime, the Docker socket…) stay. A folder that's replaced is noted in moved, so the user is told."""
    base = posixpath.join(root.rstrip("/") or "/data", name)
    if b and not _moves(b, base):
        return b
    to = posixpath.join(base, _tail(container, used))
    if b and moved is not None:
        moved.append([b, to])
    return to


def compose_for(t, name, vals, root, moved=None):
    L = ["services:", f"  {name}:", f"    image: {_q(t['image'])}", f"    container_name: {_q(name)}"]
    if isinstance(t.get("hostname"), str) and t["hostname"]:
        L.append(f"    hostname: {_q(t['hostname'])}")
    L.append(f"    restart: {_q(t.get('restart_policy') or 'unless-stopped')}")
    net = t.get("network") if isinstance(t.get("network"), str) else ""
    if net in ("host", "none"):
        L.append(f"    network_mode: {_q(net)}")
    if t.get("privileged") is True:
        L.append("    privileged: true")
    if t.get("interactive") is True:
        L += ["    stdin_open: true", "    tty: true"]
    if isinstance(t.get("command"), str) and t["command"].strip():
        L.append(f"    command: {_q(t['command'].strip())}")
    ports = [p for p in t.get("ports") or [] if isinstance(p, str) and re.fullmatch(r"[0-9.:/a-z\[\]-]{1,60}", p)]
    if ports and net != "host":
        L.append("    ports:")
        L += [f"      - {_q(p)}" for p in ports]
    env = [(e["name"], vals.get(e["name"], e["default"])) for e in _env(t.get("env"))]
    if env:
        L.append("    environment:")
        L += [f"      {e}: {_q(str(v).replace('$', '$$'))}" for e, v in env]
    vols, used = [], set()
    for v in t.get("volumes") or [] if isinstance(t.get("volumes"), list) else []:
        c = v.get("container") if isinstance(v, dict) else None
        if not isinstance(c, str) or not c.startswith("/"):
            continue
        b = _bind(v.get("bind") if isinstance(v.get("bind"), str) else "", name, c, root, used, moved)
        vols.append(f"{b}:{c}" + (":ro" if v.get("readonly") else ""))
    if vols:
        L.append("    volumes:")
        L += [f"      - {_q(x)}" for x in vols]
    labels = [(x["name"], x.get("value", "")) for x in t["labels"] if isinstance(x, dict) and isinstance(x.get("name"), str)] \
        if isinstance(t.get("labels"), list) else []
    if labels:
        L.append("    labels:")
        L += [f"      {_q(k)}: {_q(v)}" for k, v in labels]
    return "\n".join(L) + "\n"


async def build(tid, name, vals):
    t = await _find(tid)
    root = settings()["data_root"]
    base = posixpath.join(root.rstrip("/") or "/data", name)
    if t.get("type") == 1:
        moved = []
        y = compose_for(t, name, vals, root, moved)
        return {"yaml": y, "env": [], "moved": len(moved), "moves": moved[:60], "base": base}
    repo = t.get("repository") if isinstance(t.get("repository"), dict) else {}
    m = re.match(r"https://github\.com/([^/]+)/([^/#?]+?)(?:\.git)?/?$", str(repo.get("url", "")))
    path = str(repo.get("stackfile", "")).lstrip("/")
    if not m or not path or ".." in path.split("/"):
        raise HTTPError(400, "Pi Pilot can only fetch stack templates kept on GitHub")
    url = f"{RAW}{m.group(1)}/{m.group(2)}/HEAD/{urllib.parse.quote(path)}"
    try:
        raw, _ = await asyncio.get_running_loop().run_in_executor(None, _get, url, MAX_STACK, "text/plain")
    except RuntimeError as e:
        raise HTTPError(502, f"Couldn't fetch the stack's compose file: {e}") from None
    env = [[e["name"], vals.get(e["name"], e["default"])] for e in _env(t.get("env"))]
    # the lists keep app data in Portainer's own folder; use this server's data folder instead, like container templates
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
    yaml, moves, used, svc = [], {}, set(), ""
    for line in text.split("\n"):
        s_m = re.match(r"^  ([A-Za-z0-9._-]+):\s*(?:#.*)?$", line)
        if s_m:
            svc = s_m.group(1)
        m = VOL_LINE.match(line)
        if m and _moves(m.group(2), base):
            to = moves.get(m.group(2)) or posixpath.join(base, _tail(m.group(3), used, svc))
            moves[m.group(2)] = to
            line = m.group(1) + to + ":" + m.group(3) + m.group(4)
        yaml.append(line)
    text, n0 = "\n".join(yaml), len(moves)
    moves.update({m.group(0): base for m in APPDATA_IN_YAML.finditer(text)})
    moves.update({m.group(0): posixpath.join(base, m.group(1).lower()) for m in SHARED_IN_YAML.finditer(text)})
    yaml, n1 = APPDATA_IN_YAML.subn(base, text)
    yaml, n2 = SHARED_IN_YAML.subn(lambda m: posixpath.join(base, m.group(1).lower()), yaml)
    return {"yaml": yaml, "env": env, "source": url, "moved": n0 + n1 + n2, "moves": sorted(map(list, moves.items()))[:60], "base": base}


# ---------------- routes ----------------
def register(app):
    @app.route("GET", "/api/templates")
    async def get_gallery(req):
        # the browser keeps the list; it is sent again only when it changed
        body = json.dumps(await gallery(), separators=(",", ":"), default=str).encode()
        tag = '"' + hashlib.sha256(body).hexdigest()[:24] + '"'
        hdrs = {"ETag": tag, "Cache-Control": "private, no-cache"}
        if req.headers.get("if-none-match") == tag:
            return Response(304, b"", "application/json", hdrs)
        return Response(200, body, "application/json", hdrs)

    @app.route("POST", "/api/templates/refresh")
    async def post_refresh(req):
        return json_response(await gallery(force=True))

    @app.route("POST", "/api/templates/build")
    async def post_build(req):
        b = await req.json()
        name = str(b.get("name", "")).strip().lower()
        if not NAME_RX.match(name):
            raise HTTPError(400, "Name: lower-case letters, digits, - and _, starting with a letter or digit")
        vals = b.get("env") if isinstance(b.get("env"), dict) else {}
        vals = {str(k): str(v) for k, v in vals.items() if isinstance(v, (str, int, float))}
        return json_response(await build(b.get("id"), name, vals))

    @app.route("GET", "/api/app/templates/icon/{key}")
    async def logo(req):
        # by the address's key, the same for every server, so the browser keeps each icon once.
        # Only addresses found in the lists are ever downloaded.
        key = req.params.get("key", "")
        if key not in LOGOS and re.fullmatch(r"[0-9a-f]{20}", key):
            await asyncio.get_running_loop().run_in_executor(None, _scan_logos)
        url = LOGOS.get(key, "")
        if not url.startswith("https://"):
            raise HTTPError(404, "No logo")
        p = _logo_path(url)
        try:
            with open(p + ".type", encoding="utf-8") as f:
                ctype = f.read().strip()
            with open(p, "rb") as f:
                data = f.read()
        except OSError:
            try:
                data, ctype = await asyncio.get_running_loop().run_in_executor(None, _fetch_logo, url)
            except (RuntimeError, OSError):
                raise HTTPError(404, "Logo not found") from None
        # an SVG opened on its own must not run anything: sandbox it
        return Response(200, data, ctype, {"Cache-Control": "private, max-age=31536000, immutable",
                                           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})

    @app.route("POST", "/api/app/templates/cache")
    async def post_cache(req):
        if not WARM["running"]:
            asyncio.get_running_loop().create_task(warm_once())
            await asyncio.sleep(0)
        return json_response({"ok": True})

    @app.route("GET", "/api/app/templates")
    async def get_settings(req):
        cu = custom()
        st = settings()
        try:
            n = len(_parse(cu["text"])[0]) if cu.get("text") else 0
        except (ValueError, RuntimeError):
            n = 0
        return json_response({**st, "info": {x["id"]: list_info(x) for x in st["sources"]}, "defaults": DEFAULT_SOURCES,
                              "custom": cu.get("text", ""), "custom_t": cu.get("t"), "custom_n": n, "cache": WARM})

    @app.route("POST", "/api/app/templates")
    async def set_settings(req):
        b = await req.json()
        s = appstore.get("tpl_settings") or {}
        if "sources" in b:
            s["sources"] = _clean_sources(b["sources"])
        if b.get("reset"):
            s.pop("sources", None)
        if "data_root" in b:
            r = str(b["data_root"]).strip().rstrip("/") or "/"
            if not re.fullmatch(r"/[A-Za-z0-9._/-]{0,200}", r) or ".." in r.split("/") or r == "/":
                raise HTTPError(400, "Data folder: an absolute path such as /data")
            s["data_root"] = r
        if "custom" in b:
            text = str(b["custom"] or "").strip()
            if len(text) > 2 * 1024 * 1024:
                raise HTTPError(400, "Pasted templates: up to 2 MB")
            if text:
                try:
                    tpls, _ = _parse(text)
                except json.JSONDecodeError as e:
                    raise HTTPError(400, f"Pasted templates: that isn't valid JSON (line {e.lineno}, column {e.colno})") from None
                except (ValueError, RuntimeError) as e:
                    raise HTTPError(400, f"Pasted templates: {e}") from None
                if not tpls:
                    raise HTTPError(400, "Pasted templates: the list is empty")
            appstore.put("tpl_custom", {"text": text, "t": time.time()} if text else {})
        appstore.put("tpl_settings", s)
        if "sources" in b or b.get("reset") or "custom" in b:
            asyncio.get_running_loop().create_task(warm_once())     # new lists: cache them and their icons now
        return await get_settings(req)
