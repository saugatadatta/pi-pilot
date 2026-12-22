"""Pi Pilot: entry point. Serves the pages and the API, and starts every server's background readers."""
import asyncio
import logging
import os
import signal
import sys
import warnings

# asyncssh still names the old DSA key type, which the cryptography library warns about on every start; Pi Pilot never uses DSA
warnings.filterwarnings("ignore", message=".*DSA is deprecated.*")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import api_compose  # noqa: E402
import api_core  # noqa: E402
import api_docker  # noqa: E402
import api_extra  # noqa: E402
import api_maint  # noqa: E402
import api_net  # noqa: E402
import api_units  # noqa: E402
import auth as auth_mod  # noqa: E402
import autoupd  # noqa: E402
import ctx  # noqa: E402
import mailer  # noqa: E402
import notifier  # noqa: E402
import alerts  # noqa: E402
import templates  # noqa: E402
import timing  # noqa: E402
import servers  # noqa: E402
from host import KEY  # noqa: E402
from jobs import appstore  # noqa: E402
from web import App, HTTPError  # noqa: E402

logging.basicConfig(level=os.environ.get("PIPILOT_LOG", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("pipilot")
logging.getLogger("asyncssh").setLevel(logging.WARNING)
BIND = os.environ.get("PIPILOT_BIND", "0.0.0.0")
LISTEN = int(os.environ.get("PIPILOT_LISTEN", "8770"))


def ensure_key():
    """First run: make this app's own SSH key. Adding a server with a password puts its public half on that server."""
    import asyncssh
    if not os.path.exists(KEY):
        os.makedirs(os.path.dirname(KEY), exist_ok=True)
        k = asyncssh.generate_private_key("ssh-ed25519", comment="pi-pilot")
        k.write_private_key(KEY)
        os.chmod(KEY, 0o600)
        k.write_public_key(KEY + ".pub")
        log.warning("Made Pi Pilot's own SSH key %s.pub", KEY)
    try:
        with open(KEY + ".pub") as f:
            pub = f.read().strip()
        if appstore.get("self_pub") != pub:
            appstore.put("self_pub", pub)
    except OSError:
        pass


async def middleware(req, needs_auth):
    """Sign-in and roles first, then: which server is this request about?"""
    r = await auth_mod.auth.middleware(req, needs_auth)
    if r is not None:
        return r
    if req.path.startswith("/api/") and not req.path.startswith(("/api/auth/", "/api/app/")) and req.path != "/api/about":
        sid = req.query.get("s") or req.headers.get("x-pipilot-server") or ""
        s = servers.registry.get(sid)
        if not s or (req.role != "admin" and sid not in auth_mod.allowed_servers(req.user)):
            raise HTTPError(404, "That server isn't in Pi Pilot any more")
        if getattr(req, "redact", None) is not None:
            req.redact = (s.cfg.get("host", ""),)   # its address, even when that's a name, never reaches Read Only
        ctx.CURRENT.set(s)
        req.server_id = s.id
    return None


async def main():
    ensure_key()
    app = App(os.path.join(HERE, "static"))
    app.middleware = middleware
    for mod in (auth_mod, servers, api_core, api_docker, api_compose, api_units, api_net, api_maint, api_extra, autoupd, mailer, notifier, alerts, templates):
        mod.register(app)
    servers.registry.load()
    timing.load()
    timing.set_enabled(servers._settings().get("load_times"))
    for s in servers.registry.servers.values():
        s.jobs.on_finish.append(api_extra.job_done)
    servers.ON_ADD.append(lambda s: s.jobs.on_finish.append(api_extra.job_done))
    servers.registry.start_all()
    templates.start()
    srv = await asyncio.start_server(app.handle, BIND, LISTEN, limit=1 << 20)
    log.info("Pi Pilot listening on %s:%s, managing %d server(s)", BIND, LISTEN, len(servers.registry.servers))
    # Docker stops a container with SIGTERM: finish at once and cleanly (exit 0), not by being killed
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass      # Windows test copy
    async with srv:
        waiter = asyncio.create_task(stop.wait())
        serving = asyncio.create_task(srv.serve_forever())
        await asyncio.wait({waiter, serving}, return_when=asyncio.FIRST_COMPLETED)
        log.info("Pi Pilot stopping")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
