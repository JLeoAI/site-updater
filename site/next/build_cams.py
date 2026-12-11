"""Player cameras for the site: reads new raw replays (replays/cams.py), then public/d/cam/<gid>.json for every listed game."""
import gzip
import json
import subprocess
import sys
from pathlib import Path

NEXT = Path(__file__).resolve().parent
ROOT = NEXT.parents[1]
sys.path.insert(0, str(NEXT))
from build_data import HIDDEN, HIDE

SRC, OUT = ROOT / "replays" / "cams", NEXT / "public" / "d" / "cam"

if __name__ == "__main__":
    if "--export" not in sys.argv:
        subprocess.run([sys.executable, "-I", str(ROOT / "replays" / "cams.py")], timeout=1000, check=False)
    games = {g["gid"]: (g["p1"], g["p2"]) for g in json.loads((ROOT / "site/public/games.json").read_text(encoding="utf-8"))["games"]}
    OUT.mkdir(parents=True, exist_ok=True)
    n = odd = 0
    for gid, ps in games.items():
        f = SRC / f"{gid}.json.gz"
        d = OUT / f"{gid}.json"
        if not f.exists():
            if not d.exists():
                d.write_text("{}", encoding="utf-8")   # no camera track was recorded: an empty file, so the page's ask is answered
            continue
        cams = json.loads(gzip.open(f).read())
        out = {}
        for p in ps:                                  # the game list's own spelling; a clan tag can come or go
            k = next((c for c in cams if c == p or c.startswith(p + " ") or p.startswith(c + " ")), None)
            if k:
                out[HIDDEN if p in HIDE or k in HIDE else p] = cams[k]
        if not out:
            odd += 1
            if not d.exists():
                d.write_text("{}", encoding="utf-8")
            continue
        t = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        if not d.exists() or d.read_text(encoding="utf-8") != t:
            d.write_text(t, encoding="utf-8", newline="\n")
        n += 1
    print("cameras for", n, "of", len(games), "games; no name match", odd)
