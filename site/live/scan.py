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
EMAIL_RE = re.compile(rb"[a-z0-9._%+-]{2,64}@[a-z0-9-]{2,63}(?:\.[a-z0-9-]{2,63})*\.(?:com|co\.uk|org|net|io|gg|uk|dev|me|edu|gov|info|biz|ai)\b", re.I)
MEDIA_EXTS = {".mp4", ".webp", ".png", ".jpg", ".jpeg", ".glb", ".woff2", ".wasm", ".anim"}


def _extra_words():
    raw = os.environ.get("SCAN_EXTRA_WORDS", "")
    return tuple(
        tok.strip().lower().encode("utf-8")
        for tok in re.split(r"[\r\n,;]+", raw)
        if tok.strip()
    )


KEY = repr((WORDS, STEAM.pattern, WIN_PATH.pattern, EMAIL_RE.pattern)).encode()


def one(p):
    p = Path(p)
    d = p.read_bytes()
    name = p.name.encode()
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
    if b":\\users" in d or b":/users" in d:
        hits |= set(WIN_PATH.findall(d))
    if p.suffix.lower() not in MEDIA_EXTS and b"@" in d:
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
