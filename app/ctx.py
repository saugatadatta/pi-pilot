"""Which server a request or background task is working on.

Pi Pilot manages several servers. Every server has its own SSH link, live
reader, jobs and settings. The API modules use `host`, `live`, `jobs` and
`store` as before; those names are proxies that look up the server of the
current request (or background task) in a context variable.
"""
import contextvars

CURRENT = contextvars.ContextVar("pp_server", default=None)


class NoServer(Exception):
    pass


class Proxy:
    """Forwards attribute access to one part (host, live, jobs, store) of the current server."""
    __slots__ = ("_part",)

    def __init__(self, part):
        object.__setattr__(self, "_part", part)

    def _target(self):
        s = CURRENT.get()
        if s is None:
            raise NoServer("No server chosen for this request")
        return getattr(s, object.__getattribute__(self, "_part"))

    def __getattr__(self, name):
        return getattr(self._target(), name)

    def __setattr__(self, name, value):
        setattr(self._target(), name, value)


def current():
    return CURRENT.get()


def run_for(server, coro_fn, *args):
    """Start a background task that works on `server` (its own copy of the context)."""
    import asyncio
    c = contextvars.copy_context()
    c.run(CURRENT.set, server)
    return asyncio.get_running_loop().create_task(coro_fn(*args), context=c)
