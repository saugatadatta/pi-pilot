"""Write app/static/help/sizes.js: the width and height of every Help picture.

Help uses them to keep each picture's space before it loads, so the page doesn't jump.
Run it again after adding or retaking a picture:  python tools/help_sizes.py
"""
import json
import pathlib
import struct

IMG = pathlib.Path(__file__).resolve().parent.parent / "app" / "static" / "help" / "img"


def webp_size(b):
    if b[:4] != b"RIFF" or b[8:12] != b"WEBP":
        raise ValueError("not a WebP")
    kind = b[12:16]
    if kind == b"VP8X":
        return 1 + int.from_bytes(b[24:27], "little"), 1 + int.from_bytes(b[27:30], "little")
    if kind == b"VP8 ":
        w, h = struct.unpack("<HH", b[26:30])
        return w & 0x3FFF, h & 0x3FFF
    if kind == b"VP8L":
        v = int.from_bytes(b[21:25], "little")
        return (v & 0x3FFF) + 1, ((v >> 14) & 0x3FFF) + 1
    raise ValueError("unknown WebP kind")


sizes = {p.name: list(webp_size(p.read_bytes())) for p in sorted(IMG.glob("*.webp"))}
out = IMG.parent / "sizes.js"
out.write_text("// Made by tools/help_sizes.py: each Help picture's width and height.\n"
               "window.PP_HELP_SIZES = " + json.dumps(sizes, separators=(",", ":")) + ";\n", encoding="utf-8", newline="\n")
print(f"{len(sizes)} pictures -> {out}")
