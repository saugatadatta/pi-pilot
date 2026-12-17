"""Speed test run on the Pi with its own python3 (stdlib only), fed on stdin.

Speedtest TCP protocol against an Ookla server, 4 streams, measured like a router:
the Wi-Fi/Ethernet byte counters read once a second (bytes on the wire). Prints one
JSON line per event so the app can show progress.
argv: iface seconds
"""
import json
import os
import socket
import sys
import threading
import time
import urllib.request

IFACE = sys.argv[1] if len(sys.argv) > 1 else "wlan0"
T = int(sys.argv[2]) if len(sys.argv) > 2 else 12
STREAMS, CHUNK, WARM = 4, 25_000_000, 3
PIECE = os.urandom(256 * 1024)


def emit(**kw):
    print(json.dumps(kw), flush=True)


def ctr(name):
    with open(f"/sys/class/net/{IFACE}/statistics/{name}") as f:
        return int(f.read())


def servers():
    try:
        req = urllib.request.Request("https://www.speedtest.net/api/js/servers?engine=js&limit=8&https_functional=true",
                                     headers={"User-Agent": "pi-pilot"})
        with urllib.request.urlopen(req, timeout=10) as r:
            for s in json.load(r):
                h, _, p = s["host"].partition(":")
                yield h, int(p or 8080), s.get("sponsor", ""), s.get("name", "")
    except Exception:  # noqa: BLE001
        return


def connect(addr):
    s = socket.create_connection(addr, timeout=15)
    f = s.makefile("rb")
    s.sendall(b"HI\n")
    if not f.readline().startswith(b"HELLO"):
        s.close()
        raise OSError("not a speedtest server")
    return s, f


def pick():
    for host, port, sponsor, name in servers():
        try:
            addr = (socket.getaddrinfo(host, port, socket.AF_INET)[0][4][0], port)
            s, f = connect(addr)
            pings = []
            for _ in range(5):
                t = time.perf_counter()
                s.sendall(b"PING %d\n" % int(time.time() * 1000))
                f.readline()
                pings.append((time.perf_counter() - t) * 1000)
            s.close()
            return addr, sponsor, name, sorted(pings)[len(pings) // 2]
        except OSError:
            continue
    raise SystemExit(emit(event="error", message="No speed test server answered"))


def dl(addr, stop, counts, i):
    s, f = connect(addr)
    try:
        while not stop.is_set():
            s.sendall(b"DOWNLOAD %d\n" % CHUNK)
            left = CHUNK
            while left > 0 and not stop.is_set():
                b = f.read1(min(262144, left))
                if not b:
                    return
                left -= len(b)
                counts[i] += len(b)
    finally:
        s.close()


def ul(addr, stop, counts, i):
    s, f = connect(addr)
    try:
        while not stop.is_set():
            hdr = b"UPLOAD %d 0\n" % CHUNK
            s.sendall(hdr)
            left = CHUNK - len(hdr) - 1
            while left > 0 and not stop.is_set():
                b = PIECE[:min(len(PIECE), left)]
                s.sendall(b)
                left -= len(b)
                counts[i] += len(b)
            if stop.is_set():
                break
            s.sendall(b"\n")
            f.readline()
    finally:
        s.close()


def loaded_ping(addr, stop, out):
    try:
        s, f = connect(addr)
        while not stop.is_set():
            t = time.perf_counter()
            s.sendall(b"PING %d\n" % int(time.time() * 1000))
            f.readline()
            out.append((time.perf_counter() - t) * 1000)
            time.sleep(0.5)
        s.close()
    except OSError:
        pass


def phase(addr, name, worker, key):
    counts, stop, pings = [0] * STREAMS, threading.Event(), []
    th = [threading.Thread(target=worker, args=(addr, stop, counts, i), daemon=True) for i in range(STREAMS)]
    pt = threading.Thread(target=loaded_ping, args=(addr, stop, pings), daemon=True)
    last, t0 = ctr(key), time.time()
    for t in th:
        t.start()
    pt.start()
    per = []
    for k in range(1, T + 1):
        time.sleep(max(0, t0 + k - time.time()))
        now = ctr(key)
        per.append((now - last) * 8 / 1e6)
        last = now
        emit(event="tick", phase=name, sec=k, of=T, mbps=round(per[-1], 1))
    stop.set()
    for t in th:
        t.join(timeout=10)
    steady = per[WARM:] or per
    return {"steady": round(sorted(steady)[len(steady) // 2], 1), "peak": round(max(per), 1), "per": [round(v, 1) for v in per],
            "ping_load": round(sorted(pings)[len(pings) // 2], 0) if pings else None}


addr, sponsor, where, idle = pick()
emit(event="server", sponsor=sponsor, name=where, ping=round(idle, 1))
down = phase(addr, "down", dl, "rx_bytes")
time.sleep(2)
up = phase(addr, "up", ul, "tx_bytes")
emit(event="result", server=f"{sponsor} {where}".strip(), ping=round(idle, 1), down=down, up=up, at=time.time())
