"""fwknop Single Packet Authorization (SPA): one encrypted, signed packet that asks the server's fwknopd to open SSH for us.

Built to match the fwknop client (libfko) defaults: Rijndael (AES-256-CBC, OpenSSL-style salted key derivation),
SHA-256 digest inside the packet and HMAC-SHA-256 over it. Uses the 'cryptography' package that asyncssh already needs.
"""
import asyncio
import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
import socket
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PROTOCOL_VERSION = "3.0.0"
ACCESS_MSG = 1                    # FKO_ACCESS_MSG
SALT_PREFIX_B64 = "U2FsdGVkX1"    # base64 of "Salted__": the same on every packet, so fwknop leaves it out
DEFAULT_PORT = 62201


class SpaError(Exception):
    pass


def _b64(data):
    """fwknop's base64: standard alphabet, trailing '=' removed."""
    return base64.b64encode(data).decode().rstrip("=")


def decode_key(text, what):
    """A KEY_BASE64 / HMAC_KEY_BASE64 value to bytes, with a plain error if it isn't base64."""
    t = re.sub(r"\s+", "", str(text or ""))
    if not t:
        raise SpaError(f"Enter the {what}")
    try:
        raw = base64.b64decode(t + "=" * (-len(t) % 4), validate=True)
    except (binascii.Error, ValueError):
        raise SpaError(f"The {what} isn't valid base64") from None
    if not raw:
        raise SpaError(f"The {what} is empty")
    return raw


def _evp_bytes_to_key(key, salt):
    """OpenSSL EVP_BytesToKey with MD5, as fwknop's rij_salt_and_iv: 32-byte AES key and 16-byte IV."""
    out, prev = b"", b""
    while len(out) < 48:
        prev = hashlib.md5(prev + key + salt).digest()
        out += prev
    return out[:32], out[32:48]


def build(enc_key, hmac_key, allow_ip, access, user="pipilot", now=None):
    """The SPA packet as text. allow_ip: the address fwknopd should open for ('0.0.0.0' = the packet's source).
    access: what to open, like 'tcp/22'."""
    if len(enc_key) > 32:
        raise SpaError("The key is longer than 32 bytes, which fwknop doesn't accept")
    rand = str(secrets.randbelow(9 * 10 ** 15) + 10 ** 15)          # 16 digits
    fields = [rand, _b64(user.encode()), str(int(now if now is not None else time.time())), PROTOCOL_VERSION,
              str(ACCESS_MSG), _b64(f"{allow_ip},{access}".encode())]
    encoded = ":".join(fields)
    digest = _b64(hashlib.sha256(encoded.encode()).digest())
    plain = f"{encoded}:{digest}".encode()

    salt = os.urandom(8)
    k, iv = _evp_bytes_to_key(enc_key, salt)
    pad = 16 - len(plain) % 16
    enc = Cipher(algorithms.AES(k), modes.CBC(iv)).encryptor()
    ct = b"Salted__" + salt + enc.update(plain + bytes([pad]) * pad) + enc.finalize()
    data = _b64(ct)
    if not data.startswith(SALT_PREFIX_B64):
        raise SpaError("Internal error building the packet")
    mac = _b64(hmac.new(hmac_key, data.encode(), hashlib.sha256).digest())   # signed with the prefix…
    return data[len(SALT_PREFIX_B64):] + mac                                   # …which is then left out of the packet


def local_ip_for(host):
    """The address this machine uses to reach host (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((host, 9))
        return s.getsockname()[0]


async def send(cfg, host, ssh_port):
    """Send one SPA packet for cfg ({key, hmac, port, proto, allow}) asking to open tcp/<ssh_port> on host.
    allow: 'source' (fwknopd opens for whatever address the packet arrives from: right behind NAT),
    'auto' (this machine's own address on the way to host: right on a home network) or a fixed IPv4 address."""
    loop = asyncio.get_running_loop()
    addr = (await loop.getaddrinfo(host, None, family=socket.AF_INET))[0][4][0]
    allow = cfg.get("allow") or "source"
    if allow == "source":
        allow_ip = "0.0.0.0"
    elif allow == "auto":
        allow_ip = await loop.run_in_executor(None, local_ip_for, addr)
    else:
        allow_ip = allow
    pkt = build(decode_key(cfg["key"], "key"), decode_key(cfg["hmac"], "HMAC key"), allow_ip, f"tcp/{int(cfg.get('open') or ssh_port)}").encode()
    port = int(cfg.get("port") or DEFAULT_PORT)
    if cfg.get("proto", "udp") == "tcp":
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(addr, port), 5)
            w.write(pkt)
            await w.drain()
            w.close()
        except (OSError, asyncio.TimeoutError):
            pass   # fwknopd usually sniffs the packet without accepting the connection
    else:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(pkt, (addr, port))
    return allow_ip


IPV4_RX = re.compile(r"(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}")
KEYS_FILE = "fwknop.json"


def validate(b, old_keys=None):
    """fwknop settings from the page -> (settings kept in servers.json, keys kept apart), or ({}, None) when off.
    Blank key fields keep the keys already saved (the page never gets them back)."""
    if not b or not b.get("on"):
        return {}, None
    key_t = re.sub(r"\s+", "", str(b.get("key") or "")) or (old_keys or {}).get("key", "")
    hmac_t = re.sub(r"\s+", "", str(b.get("hmac") or "")) or (old_keys or {}).get("hmac", "")
    if len(decode_key(key_t, "Key (KEY_BASE64)")) > 32:
        raise SpaError("The Key is longer than 32 bytes, which fwknop doesn't accept")
    decode_key(hmac_t, "HMAC Key (HMAC_KEY_BASE64)")
    try:
        port = int(b.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        raise SpaError("The fwknop port must be a number") from None
    if not 1 <= port <= 65535:
        raise SpaError("The fwknop port must be between 1 and 65535")
    proto = "tcp" if str(b.get("proto", "udp")).lower() == "tcp" else "udp"
    allow = str(b.get("allow") or "source").strip()
    if allow not in ("source", "auto") and not IPV4_RX.fullmatch(allow):
        raise SpaError("Allow must be Packet Source, This App's Address, or an IPv4 address")
    try:
        wait = max(0, min(int(b.get("wait_ms") or 1000), 10000))
    except (TypeError, ValueError):
        wait = 1000
    # the port fwknopd opens: blank means the SSH port; differs when a router forwards, say, 2223 to the server's 22
    opn = str(b.get("open") or "").strip()
    if opn:
        if not opn.isdigit() or not 1 <= int(opn) <= 65535:
            raise SpaError("Opens Port must be a port between 1 and 65535, or blank for the SSH port")
        opn = int(opn)
    return ({"on": True, "port": port, "proto": proto, "allow": allow, "wait_ms": wait, "open": opn or None},
            {"key": key_t, "hmac": hmac_t})


def save_keys(folder, keys):
    """Keys go in their own owner-only file in the server's folder, never in servers.json."""
    import json
    p = os.path.join(folder, KEYS_FILE)
    if not keys:
        if os.path.exists(p):
            os.remove(p)
        return
    fd = os.open(p + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(keys, f)
    os.replace(p + ".tmp", p)


def load_keys(folder):
    import json
    try:
        with open(os.path.join(folder, KEYS_FILE)) as f:
            k = json.load(f)
        return k if k.get("key") and k.get("hmac") else None
    except (OSError, ValueError):
        return None


async def knock(c):
    """Before a connection: send the SPA packet when this server uses fwknop, then give fwknopd a moment."""
    s = c.get("spa")
    if not s:
        return
    await send(s, c["host"], int(c.get("port", 22)))
    await asyncio.sleep(int(s.get("wait_ms", 1000)) / 1000)


def parse_client_settings(text):
    """Read fwknop client settings (a QR's text, a .fwknoprc stanza or key-gen output) into our fields."""
    out = {}
    pats = {"key": r"\bKEY_BASE64\s*[:=]?\s*([A-Za-z0-9+/=]+)", "hmac": r"\bHMAC_KEY_BASE64\s*[:=]?\s*([A-Za-z0-9+/=]+)",
            "port": r"\bSPA_SERVER_PORT\s*[:=]?\s*(\d+)", "proto": r"\bSPA_SERVER_PROTO\s*[:=]?\s*(udp|tcp)",
            "allow": r"\bALLOW_IP\s*[:=]?\s*([0-9.]+)", "open": r"\bACCESS\s*[:=]?\s*tcp/(\d+)"}
    for k, p in pats.items():
        m = re.search(p, text, re.I)
        if m:
            out[k] = m.group(1).lower() if k == "proto" else m.group(1)
    return out
