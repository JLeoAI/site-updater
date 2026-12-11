"""Generic privacy & leak scanner for public dist outputs. Opens gzip and zlib too.

Extra operator-specific blocklist terms can be supplied via SCAN_EXTRA_WORDS (comma/newline separated)
so personal or internal words never need to live in public source control.

  python -I scan.py <folder>    exit 1 and the list when something is found
"""
import gzip
import os
import re
import sys
import zlib
from pathlib import Path

WORDS = tuple(w.encode() for w in (
    "uploader", "127.0.0.1", "photoshop:", "gpslatitude", "player_key",
))
STEAM = re.compile(rb"7656119\d{10}")
WIN_PATH = re.compile(rb"[a-z]:[/\\]+users[/\\]", re.I)
EMAIL_RE = re.compile(rb"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", re.I)


def _extra_words():
    raw = os.environ.get("SCAN_EXTRA_WORDS", "")
    return tuple(
        tok.strip().lower().encode("utf-8")
        for tok in re.split(r"[\r\n,;]+", raw)
        if tok.strip()
    )


KEY = repr((WORDS, STEAM.pattern, WIN_PATH.pattern)).encode()


def one(p):
    d = Path(p).read_bytes()
    name = os.path.basename(p).encode()
    if d[:2] == b"\x1f\x8b":
        d = d[:200] + gzip.decompress(d)
    elif d[:1] == b"x" and d[1:2] in (bytes([1]), bytes([156]), bytes([218])):
        try:
            d = d + zlib.decompress(d)
        except zlib.error:
            pass
    d = (d + b"\n" + name).lower()
    all_words = WORDS + _extra_words()
    hits = {w for w in all_words if w in d}
    if b"7656119" in d:
        hits |= set(STEAM.findall(d))
    hits |= set(WIN_PATH.findall(d))
    for em in EMAIL_RE.findall(d):
        if not em.endswith(b"arrivalofthereplays.com"):
            hits.add(em)
    return hits


def scan(folder):
    hits, n = {}, 0
    for root, _, fs in os.walk(folder):
        for f in fs:
            n += 1
            for m in one(os.path.join(root, f)):
                hits.setdefault(m, []).append(os.path.join(root, f))
    return n, hits


if __name__ == "__main__":
    n, h = scan(sys.argv[1])
    print(n, "files", {k.decode(errors="replace"): (len(v), v[:3]) for k, v in h.items()})
    sys.exit(1 if h else 0)
