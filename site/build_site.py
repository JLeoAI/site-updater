"""Build the public ZeroSpace ladder replay site (Cloudflare Pages) into site/public/.

J, 28 Nov 2026: "how do we put together a page somewhere to view ladder games? this ladder game viewer and watch as
they come in ... along with like statistics etc on sstuff, like just straight replay statistics nothing contrived",
then "ok do the cloudflare, set i tup".

Reads matches.db read-only and the replay copies; never writes anywhere but site/public/.
  games.json        watchable games, newest first (the list page polls it every minute)
  g/<gid>.json      nothing: the list row is the game info (public.js answers /api/game from games.json)
  e/<gid>.bin       the smooth replay copy (replays/fine/<gid>.jsonl.gz, else replays/events/<gid>.jsonl.gz), gzipped
  stats.json        plain counts: race win %, matchups, by map, game length; a cell shows only at 10+ games
  static/           the dashboard's own viewer.js, app.css, mp4-muxer.js, units.json, portraits and map pictures
  index.html        site/src/index.html with the version stamp

  python -I site/build_site.py            build (copies only replay files that changed)
  python -I site/build_site.py --check    build, then print what is there
"""
import gzip
import os
import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median, quantiles

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
SRC = SITE / "src"
OUT = SITE / "public"
STATIC = ROOT / "site" / "static_src"
EVENTS = ROOT / "replays" / "events"
FINE = ROOT / "replays" / "fine"
DB = ROOT / "matches.db"
RACES = ("Grell", "Legion", "Protectorate", "Xol")
SHOWN = {"Dune": "Ascension", "Swamp Fever": "Tenebris"}   # the game's own names (ST_MapNames: Custom.Dune "Ascension", Custom.Swamp_Fever "Tenebris"); J, 28 Nov 2026
sys.path.insert(0, str(SITE / "next"))
import build_state as BS   # noqa: E402  the game build the numbers are from
PATCH = (BS.PATCH_FROM, BS.PATCH_LABEL)
MIN_LEN = 60          # games under a minute are disconnects, left out of the stats
MIN_N = 10            # J: "I also only want to see things from now on with at least let's say 10 instances."
MAX_FILE = 25 * 1024 * 1024   # Cloudflare Pages limit per file
ESBUILD = Path(os.environ.get("ESBUILD") or shutil.which("esbuild") or "esbuild")


def replay_copy(gid):
    for p in (FINE / f"{gid}.jsonl.gz", EVENTS / f"{gid}.jsonl.gz"):
        if p.exists():
            return p
    p = EVENTS / f"{gid}.jsonl"
    return p if p.exists() else None


def _fresh(src, dst):
    """dst was made from this src: every output gets its source's modified time."""
    return dst.exists() and int(src.stat().st_mtime) == int(dst.stat().st_mtime)


def _finish(src, tmp, dst):
    shutil.copystat(src, tmp)
    tmp.replace(dst)
    return True


def sync(src, dst):
    """Plain copy when missing or changed. Returns True when it copied."""
    if _fresh(src, dst) and src.stat().st_size == dst.stat().st_size:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    shutil.copy2(src, tmp)
    return _finish(src, tmp, dst)


def pack_replay(src, dst):
    """A replay for the public site: gzipped, with each player's Steam ID ("S") taken out of the first (meta) line.
    J, 28 Nov 2026: "make sure theres no identifiable info for a hacker or technical or non to work out who i am"."""
    if _fresh(src, dst):
        return False
    if dst.exists() and src.parent == EVENTS and not (FINE / f"{dst.stem}.jsonl.gz").exists() and dst.stat().st_size > 0:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    opener = gzip.open if src.name.endswith(".gz") else open
    with opener(src, "rb") as fi, gzip.open(tmp, "wb", compresslevel=6) as fo:
        meta = json.loads(fi.readline())
        for p in (meta.get("summary") or {}).get("P") or []:
            p.pop("S", None)
        fo.write(json.dumps(meta, separators=(",", ":")).encode() + b"\n")
        shutil.copyfileobj(fi, fo, 1 << 20)
    return _finish(src, tmp, dst)


def minify(src, dst):
    """JS and CSS go out without comments (they quote J and name our folders): esbuild --minify, from wrangler's install."""
    if _fresh(src, dst):
        return False
    if dst.exists() and src.parent == EVENTS and not (FINE / f"{dst.stem}.jsonl.gz").exists() and dst.stat().st_size > 0:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp" + src.suffix)
    r = subprocess.run([str(ESBUILD), str(src), "--minify", "--legal-comments=none", f"--outfile={tmp}"],
                       capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise RuntimeError(f"esbuild {src.name}: {r.stderr[-400:]}")
    return _finish(src, tmp, dst)


def mmr_at(con):
    """pid -> [(at, mmr)]: the live ladder (kept since 18 Nov), the daily top 500 (17 Nov) and the daily top 100 (19 Oct). A day's list
    counts from the end of that day, so no game is given a rating read after it."""
    out = {}
    for pid, at, m in con.execute("SELECT pid, at, mmr FROM live_ladder WHERE mmr IS NOT NULL"):
        out.setdefault(str(pid), []).append((at, m))
    for pid, at, m in con.execute("SELECT pid, snap, mmr FROM ladder WHERE mmr IS NOT NULL"):
        out.setdefault(str(pid), []).append((at[:10] + "T23:59:59+00:00", m))
    for pid, day, m in con.execute("SELECT pid, day, mmr FROM ladder_daily WHERE mmr IS NOT NULL"):
        out.setdefault(str(pid), []).append((datetime.strptime(day, "%d %b %Y").date().isoformat() + "T23:59:59+00:00", m))
    for xs in out.values():
        xs.sort()
    return out


def rating(hist, pid, played):
    best = None
    for at, m in hist.get(str(pid), ()):
        if at <= played:
            best = m
        else:
            break
    return best


_LEN = {}


def game_len(gid, listed):
    """The replay's own clock (what the player shows), unless the replay was cut short; the server's length also counts loading."""
    if gid not in _LEN:
        try:
            with gzip.open(OUT / "e" / f"{gid}.bin", "rt", encoding="utf-8") as f:
                _LEN[gid] = float(json.loads(f.readline()).get("length") or 0)
        except (OSError, ValueError):
            _LEN[gid] = 0
    own = _LEN[gid]
    return round(own) if own and abs(own - (listed or own)) <= 30 else listed


def cut_at(gid, listed):
    """Where a replay stops, if it stops over 30 s before its game did."""
    n = game_len(gid, listed)
    return {"cut": round(_LEN[gid])} if _LEN[gid] and n - _LEN[gid] > 30 else {}


def build_games(con):
    hist = mmr_at(con)
    rows, copied, too_big = [], 0, []
    for r in con.execute("SELECT * FROM games ORDER BY played DESC"):
        src = replay_copy(r["gid"])
        if not src:
            continue
        if src.stat().st_size > MAX_FILE:
            too_big.append(r["gid"])
            continue
        copied += pack_replay(src, OUT / "e" / f"{r['gid']}.bin")
        a, b = rating(hist, r["p1"], r["played"]), rating(hist, r["p2"], r["played"])
        rows.append({"gid": r["gid"], "played": r["played"], "map": SHOWN.get(r["map"], r["map"]), "len": game_len(r["gid"], r["length_s"]), **cut_at(r["gid"], r["length_s"]),
                     "p1": r["p1_name"], "f1": r["p1_fac"], "p2": r["p2_name"], "f2": r["p2_fac"],
                     "winner": r["p1_name"] if r["p1_won"] else r["p2_name"], "replay": True, "has": "events",
                     "mmr": round((a + b) / 2) if a and b else None})
    keep = {r["gid"] for r in rows}
    for old in (OUT / "e").glob("*.bin") if (OUT / "e").exists() else ():
        if old.stem not in keep:
            old.unlink()
    maps = sorted({r["map"] for r in rows})
    return rows, maps, copied, too_big


def stats_block(games):
    """Plain counts for one period. games: list of sqlite rows."""
    games = [g for g in games if g["p1_fac"] in RACES and g["p2_fac"] in RACES and (g["length_s"] or 0) >= MIN_LEN]
    races = []
    seen = sum(2 for _ in games)
    for race in RACES:
        w = n = 0
        for g in games:
            if g["p1_fac"] == g["p2_fac"]:
                continue
            if race in (g["p1_fac"], g["p2_fac"]):
                n += 1
                w += (g["p1_fac"] == race) == bool(g["p1_won"])
        picks = sum((g["p1_fac"] == race) + (g["p2_fac"] == race) for g in games)
        if n >= MIN_N:
            races.append({"race": race, "w": w, "n": n, "pct": round(100 * w / n), "share": round(100 * picks / seen) if seen else 0})
    pairs = [(a, b) for i, a in enumerate(RACES) for b in RACES[i + 1:]]

    def tally(gs, a, b):
        aw = n = 0
        for g in gs:
            if {g["p1_fac"], g["p2_fac"]} != {a, b}:
                continue
            n += 1
            aw += (g["p1_fac"] == a) == bool(g["p1_won"])
        return aw, n

    matchups = []
    for a, b in pairs:
        aw, n = tally(games, a, b)
        if n >= MIN_N:
            matchups.append({"a": a, "b": b, "aw": aw, "n": n})
    mapnames = sorted({SHOWN.get(g["map"], g["map"]) for g in games})
    rows = []
    for mp in mapnames:
        gs = [g for g in games if SHOWN.get(g["map"], g["map"]) == mp]
        cells = []
        for a, b in pairs:
            aw, n = tally(gs, a, b)
            cells.append({"aw": aw, "n": n} if n else None)
        rows.append({"map": mp, "n": len(gs), "cells": cells})
    lengths = []
    for a, b in [(r, r) for r in RACES] + pairs:
        ls = sorted(g["length_s"] for g in games if sorted([g["p1_fac"], g["p2_fac"]]) == sorted([a, b]))
        if len(ls) >= MIN_N:
            q = quantiles(ls, n=4)
            lengths.append({"a": a, "b": b, "n": len(ls), "med": round(median(ls)), "p25": round(q[0]), "p75": round(q[2])})
    return {"games": len(games), "races": races, "matchups": matchups,
            "maps": {"matchups": [list(p) for p in pairs], "rows": rows}, "lengths": lengths}


def build_stats(con, now):
    allg = list(con.execute("SELECT * FROM games"))
    d30 = (now - timedelta(days=30)).isoformat()
    first = datetime.fromisoformat(min(g["played"] for g in allg))
    periods = [("patch", PATCH[1], [g for g in allg if g["played"] >= PATCH[0]]),
               ("d30", "Last 30 days", [g for g in allg if g["played"] >= d30]),
               ("all", f"Everything since {first.day} {first:%b %Y}", allg)]
    return {"updated": now.isoformat(timespec="seconds"),
            "periods": [{"key": k, "label": f"{lab} · {len(gs):,} games"} for k, lab, gs in periods],
            "data": {k: stats_block(gs) for k, _, gs in periods}}


def build_static():
    st = OUT / "static"
    for name in ("app.css", "viewer.js", "mp4-muxer.js"):
        minify(STATIC / name, st / name)
    minify(SRC / "public.js", st / "public.js")
    sync(STATIC / "units.json", st / "units.json")
    for p in STATIC.glob("map-*.jpg"):
        sync(p, st / p.name)
    for p in (STATIC / "units").glob("*.png"):
        sync(p, st / "units" / p.name)


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def main():
    now = datetime.now(timezone.utc)
    OUT.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    rows, maps, copied, too_big = build_games(con)
    write_json(OUT / "games.json", {"updated": now.isoformat(timespec="seconds"), "maps": maps, "games": rows})
    write_json(OUT / "stats.json", build_stats(con, now))
    con.close()
    build_static()
    v = now.strftime("%Y%m%d%H%M")
    (OUT / "index.html").write_text((SRC / "index.html").read_text(encoding="utf-8").replace("__V__", v), encoding="utf-8")
    # replays never change once written; the list and stats always fresh
    (OUT / "_headers").write_text("/e/*\n  Cache-Control: private, no-store\n"
                                  "/games.json\n  Cache-Control: no-store\n/stats.json\n  Cache-Control: no-store\n",
                                  encoding="utf-8")
    print(json.dumps({"games": len(rows), "copied": copied, "too_big": too_big, "maps": maps}))
    if "--check" in sys.argv:
        files = [p for p in OUT.rglob("*") if p.is_file()]
        print(f"{len(files)} files, {sum(p.stat().st_size for p in files) / 1e6:.0f} MB, largest "
              f"{max(p.stat().st_size for p in files) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
