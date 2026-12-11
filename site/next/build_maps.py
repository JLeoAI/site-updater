"""Map breakdowns: next/public/d/map/<key>.json (numbers), <key>-heat.json (points) and index.json (facts for the list page).

  python -I build_maps.py            read new replays only, then write every file (the 10-minute update can call it)
  python -I build_maps.py --fast     no new replays, use the cache as it is
  python -I build_maps.py --nodes    work the flux nodes and drop spots out again into map_nodes.json (rarely: it moves the names)

Reads only: matches.db (read-only: games, graphs), replays/events, maps/maps.json, game_files. Writes next/public/d/map, next/cache.
Every figure is per SIDE of a replayed ladder game. A side that started at the far start is turned 180 degrees about the map
centre, so "your side" is always the same start; that is done only on maps whose own nodes prove the symmetry (symmetry()).
Wins and medians are left out of a cell with under 10 different games (build_data's rule).
"""
import base64
import gzip
import json
import math
import re
import sqlite3
import struct
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_data as B  # noqa: E402

ROOT = HERE.parents[1]
CACHE = HERE / "cache" / "maps_games.json.gz"
NODES = HERE / "map_nodes.json"
GEO = json.loads((ROOT / "maps" / "maps.json").read_text(encoding="utf-8"))
RACES, MIN_N = B.RACES, B.MIN_N
VERSION = 6
STAGES = [(0, 300), (300, 600), (600, 10 ** 9)]
STEP, TOP = 30, 1200          # the clock: every 30 s to 20:00
R_BASE = 1500                 # a hall this close to a base spot is on it
R_FLUX = 900                  # a Harvester standing this close to a flux node mines it
R_DROP = 1000                 # or to a flux drop that has landed
R_TOWER = 1800                # a capture is put down to a tower only if its side's nearest unit stands within this
R_FIGHT, GAP = 2200, 9.0      # army deaths this close in place and time are one fight
FIGHT_MIN = 300               # resources lost by both sides together
HERO_W = 200                  # a hero's weight when the main army group is found (heroes have no price)
# control towers: where capturing units stand, over every held game (analysis/hero_opening.py find_towers), drawn and looked at
TOWERS = {"Dune": [(0, 0), (-4350, -3580), (4350, 3580)], "Canyon": [(0, 0), (-3370, 4580), (3370, -4580)],
          "Swamp Fever": [(0, 0), (-6930, 6930), (6930, -6930)], "Starsand": [(0, 0), (-6010, -4950), (6010, 4950)],
          "Coastal Outpost": [(-1970, -80), (1970, 80), (-2790, -7640), (2790, 7640)]}
HALL = re.compile(r"^Building_(Grell_RootColony|Prot_ExtractorOperatingTower|Legion_OT|Xol_MP_WorldEngine)(_Armed|_Turret)?_C$")
HARV = re.compile(r"^Troop_(Grell|Prot|Legion|Xol)_Harvester_C$")
EXTR = re.compile(r"^Troop_\w+_Extractor_C$")
DEFENCE = {"Building_Grell_CultivatorAttacker_C", "Building_PlatformTurret_C", "Building_Legion_Obelisk_Defensive_C",
           "Building_Xol_MP_PowerBeam_C", "Building_Legion_Monolith_C", "Building_Dread_Sandbags_C"}
TOWER_RI = "RI_TowerBonus_HQ_XP_C"


def game_xy(m, x, y):
    """Game units -> fraction across and down the map picture."""
    px, py = m["transform"]["px"], m["transform"]["py"]
    return (px[0] * x + px[1] * y + px[2]) / m["w"], (py[0] * x + py[1] * y + py[2]) / m["h"]


def centre(m):
    (a, b), (c, d) = m["starts"]
    return (a + c) / 2, (b + d) / 2


def home(m):
    """Index of the start drawn as "your side": the one nearer the top left of the picture."""
    return min((0, 1), key=lambda i: sum(game_xy(m, *m["starts"][i])))


def symmetry(points, c, tol=250):
    """How many points have a partner 180 degrees about c, and the worst distance from where the partner should be."""
    errs = [min(math.hypot(2 * c[0] - x - a, 2 * c[1] - y - b) for a, b in points) for x, y in points]
    return dict(n=len(errs), matched=sum(e <= tol for e in errs), worst=round(max(errs)) if errs else None)


# ---------------------------------------------------------------- one replay -> a small record, nothing personal in it
def read(job):
    path, p1, p2, price, towers, bases, starts, rises = job
    meta, who, team, ev = None, {}, {}, []
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                if meta is None:
                    meta = json.loads(line)
                    P = [p for p in (meta.get("summary") or {}).get("P") or [] if not p.get("AI")]
                    if len(P) != 2 or {str(p.get("S")) for p in P} != {p1, p2}:
                        return None
                    for p in P:
                        i = 0 if str(p["S"]) == p1 else 1
                        who[p["N"]] = i
                        team[str(p.get("T"))] = i
                    if len(who) != 2 or len(team) != 2:
                        return None
                    continue
                k = line.find('"ev":"')
                if line[k + 6:k + 9] in ("spa", "pos", "dea", "des") or TOWER_RI in line:
                    e = json.loads(line)
                    if e["ev"] != "research" or (e.get("state") == "done" and e.get("item") == TOWER_RI):
                        ev.append(e)
    except (OSError, EOFError, ValueError):
        return None
    if not meta:
        return None
    ev.sort(key=lambda e: e["t"])
    L = max(meta.get("length") or 0, ev[-1]["t"] if ev else 0)          # two files run 30 s past the length they state
    st = [None, None]
    for e in ev:
        if e["ev"] == "spawn" and e["t"] < 6 and HALL.match(e.get("cls") or "") and who.get(e.get("player")) is not None:
            st[who[e["player"]]] = st[who[e["player"]]] or (e["x"], e["y"])
    if None in st:
        return None
    st = [min(starts, key=lambda q: math.dist(q, p)) for p in st]
    if st[0] == st[1]:
        return None
    unit, pos, dead = {}, {}, {}                  # id -> (side, class, kind); id -> (t, x, y); id -> when it died
    halls, blds, harv, creeps, drops, crystals, bat = [], [], {}, {}, [], {}, {}
    deaths, ext, group, visits, reach, had = [], [0, 0], [], {}, {}, ([], [])

    def nearest(side, x, y, kinds="ahwse"):
        return min((math.hypot(p[1] - x, p[2] - y) for i, p in pos.items()
                    if i not in dead and unit[i][0] == side and unit[i][2] in kinds), default=1e9)

    # control towers: the scoreboard's towers-held line says how many, the capturing side's nearest unit says which
    ri = {s: [e["t"] for e in ev if e["ev"] == "research" and who.get(e.get("player")) == s] for s in (0, 1)}
    todo = []
    for tm, steps in rises.items():
        s, prev = team.get(tm), (0.0, 0)
        for t, n in steps if s is not None else ():
            exact = [x for x in ri[s] if prev[0] - 1 <= x <= t + 1]
            todo.append((exact[0] if n > prev[1] and exact else t, s, n))
            prev = (t, n)
    todo.sort()
    owner, caps, tlost = {}, [], []

    def tower_step(t, s, n):
        mine = [k for k, o in owner.items() if o == s]
        while len(mine) < n:
            free = [k for k in range(len(towers)) if owner.get(k) != s]
            if not free:
                break
            k = min(free, key=lambda k: nearest(s, *towers[k]))
            if owner.get(k) is not None:
                tlost.append([round(t, 1), 1 - s, k])
            owner[k] = s
            caps.append([round(t, 1), s, k, int(nearest(s, *towers[k]) <= R_TOWER)])
            mine.append(k)
        while len(mine) > n:
            k = min(mine, key=lambda k: nearest(1 - s, *towers[k]))
            del owner[k]
            mine.remove(k)
            tlost.append([round(t, 1), s, k])

    def snapshot(T):
        for s in (0, 1):
            pts = [(p[1], p[2], price.get(unit[i][1]) or HERO_W) for i, p in pos.items()
                   if i not in dead and unit[i][0] == s and unit[i][2] in "ah"]
            tot = sum(p[2] for p in pts)
            if tot < 150:
                continue

            def near(p):
                return [q for q in pts if (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2 < 1800 ** 2]
            g = max((near(p) for p in pts), key=lambda g: sum(q[2] for q in g))
            w = sum(q[2] for q in g)
            group.append([T, s, round(sum(q[0] * q[2] for q in g) / w), round(sum(q[1] * q[2] for q in g) / w), round(w), round(tot)])

    nxt = 10
    for e in ev:
        t, k, i = e["t"], e["ev"], e.get("id")
        while nxt <= min(t, L):
            snapshot(nxt)
            nxt += 10
        while todo and todo[0][0] <= t:
            tower_step(*todo.pop(0))
        if k == "pos":
            if i not in unit:
                continue
            s, c, kd = unit[i]
            back = False
            if i in dead:
                if kd not in "hw" or t - dead[i] <= 20:           # only heroes and Harvesters come back
                    continue
                del dead[i]
                back = True
            p = pos.get(i)
            if kd == "w":
                h = harv[i]
                if h["moved"] and not back and t - p[0] >= 10:
                    h["stay"].append([round(p[0], 1), round(t, 1), round(p[1]), round(p[2])])
                h["moved"] = True
            pos[i] = (t, e["x"], e["y"])
            if t <= 600 and kd != "w" and kd != "e":
                foe = st[1 - s]
                if s not in reach and math.dist((e["x"], e["y"]), foe) < 3000:
                    reach[s] = [round(t, 1), c]
                for bi, (bx, by) in enumerate(bases):
                    if (s, bi) not in visits and (e["x"] - bx) ** 2 + (e["y"] - by) ** 2 < R_BASE ** 2:
                        visits[(s, bi)] = [round(t, 1), c]
        elif k == "spawn":
            c, s = e.get("cls") or "", who.get(e.get("player"))
            x, y = e.get("x"), e.get("y")
            if e.get("player") == "Jungle":
                creeps[i] = [x, y, None, None]
            elif c == "ScrapCrystalHighYield_C":
                crystals[i] = len(drops)
                drops.append([round(t, 1), round(x), round(y), None, None])
            elif s is None or x is None:
                continue
            elif e.get("kind") == "building":
                if HALL.match(c):
                    bat[i] = ("h", len(halls))
                    halls.append([s, round(t, 1), round(x), round(y), None, None])          # death, destroy
                elif c.startswith("Building_") and not B.COMPANION.search(c) and (x, y) != (0, 0):
                    bat[i] = ("b", len(blds))
                    blds.append([s, round(t, 1), round(x), round(y), c, None])
            else:
                kd = "w" if HARV.match(c) else "e" if EXTR.match(c) else "s" if c in B.SCOUTS else "h" if c in B.HEROES else \
                    "a" if c in price and c not in B.WORKERS else None
                if kd:
                    unit[i] = (s, c, kd)
                    pos[i] = (t, x, y)
                    if kd == "w":
                        harv[i] = dict(s=s, t=t, moved=False, stay=[])
                    elif kd == "e":
                        ext[s] += 1
                    elif kd == "h" and c not in had[s]:
                        had[s].append(c)
        elif k in ("death", "destroy"):
            if i in crystals and k == "destroy":
                d = drops[crystals[i]]
                a, b = nearest(0, d[1], d[2], "w"), nearest(1, d[1], d[2], "w")
                d[3] = round(t, 1)
                d[4] = None if min(a, b) > R_DROP else int(b < a)
            elif i in creeps:
                if k == "death" and creeps[i][2] is None:
                    a, b = nearest(0, *creeps[i][:2]), nearest(1, *creeps[i][:2])
                    creeps[i][2:] = [round(t, 1), None if min(a, b) > 2500 else int(b < a)]
            elif i in bat:
                kind, j = bat[i]
                if kind == "h":
                    q = 4 if k == "death" else 5
                    halls[j][q] = halls[j][q] or round(t, 1)
                elif k == "death" and blds[j][5] is None:
                    blds[j][5] = round(t, 1)
            elif i in unit and i not in dead:
                s, c, kd = unit[i]
                p = pos[i]
                dead[i] = t
                if kd == "w" and harv[i]["moved"] and t - p[0] >= 10:
                    harv[i]["stay"].append([round(p[0], 1), round(t, 1), round(p[1]), round(p[2])])
                if k == "death" and kd != "s":
                    x, y = (e["x"], e["y"]) if e.get("x") is not None else p[1:]
                    deaths.append([round(t, 1), s, round(x), round(y), kd, c if kd in "ah" else i if kd == "w" else 0])
    while nxt <= L:
        snapshot(nxt)
        nxt += 10
    for tt in todo:
        tower_step(*tt)
    for i, h in harv.items():                 # still standing at its flux when the game ends
        if i not in dead and h["moved"] and L - pos[i][0] >= 10:
            h["stay"].append([round(pos[i][0], 1), round(L, 1), round(pos[i][1]), round(pos[i][2])])
    chain = []                                # an upgrade is a second actor on the same spot: one base is a chain of actors
    for s, t, x, y, d, z in sorted(halls, key=lambda h: h[1]):
        e = min((q for q in (d, z) if q is not None), default=None)
        c = next((c for c in chain if c["s"] == s and math.hypot(c["x"] - x, c["y"] - y) < 400 and (c["d"] is None or c["d"] > t)
                  and any(q is None or t - q <= 3 for q in c["e"])), None)
        if c is None:
            c = dict(s=s, t=t, x=x, y=y, d=None, e=[])
            chain.append(c)
        c["e"].append(e)
        if d is not None:                     # the base falls with the first of its actors to die; the other is cleared away after
            c["d"] = d if c["d"] is None else min(c["d"], d)
    H = []
    for c in chain:
        z = None if None in c["e"] else max(c["e"])                  # an upgrade called off leaves the hall under it standing
        gone = c["d"] is None and z is not None and z < L - 2        # taken down without dying: cancelled
        H.append([c["s"], c["t"], c["x"], c["y"], z if gone else c["d"], "gone" if gone else "lost" if c["d"] is not None else None])
    seen, bl = set(), []
    for b in blds:
        k = (b[0], b[4], round(b[2] / 60), round(b[3] / 60))
        if k not in seen:
            seen.add(k)
            bl.append(b)
    return dict(len=round(L, 1), st=[list(q) for q in st], halls=H, blds=bl, harv=[[h["s"], round(h["t"], 1), h["stay"], i] for i, h in harv.items()],
                deaths=deaths, ext=ext, drops=drops, creeps=list(creeps.values()), caps=caps, tlost=tlost, army=group,
                visits=[[s, b, *v] for (s, b), v in visits.items()], reach=[reach.get(0), reach.get(1)], towers=bool(rises), had=had)


def tower_lines(con, gids):
    """gid -> team -> [(time, towers held)] at every change of the scoreboard's line."""
    out = {}
    for gid, data in con.execute("SELECT gid,data FROM graphs"):
        if gid not in gids:
            continue
        by = defaultdict(list)
        for r in json.loads(data).get("Rows", []):
            m = re.search(r"\[T(\d+)\]\s*$", r.get("Series", ""))
            if m:
                by[m[1]].append((r["Time"], int(r.get("XPTowers") or 0)))
        out[gid] = {}
        for k, v in by.items():
            steps, p = [], 0
            for t, n in sorted(v):
                if n != p:
                    steps.append((t, n))
                    p = n
            out[gid][k] = steps
    return out


def replays(con, games, price, fast):
    try:
        with gzip.open(CACHE, "rt", encoding="utf-8") as fh:
            old = json.load(fh)
    except (OSError, ValueError):
        old = {}
    tag = f"{VERSION}:{sum(price.values()):.1f}:{sum(abs(v) for t in TOWERS.values() for p in t for v in p)}"
    by = {g["gid"]: g for g in games}
    graphs = {r[0] for r in con.execute("SELECT gid FROM graphs")}
    keep, need = {}, {}
    for p in sorted(B.EVENTS.glob("*.jsonl.gz")):
        gid = p.name.split(".")[0]
        if gid not in by:
            continue
        s = p.stat()
        k = f"{tag}:{s.st_size}:{int(s.st_mtime)}:{int(gid in graphs)}"
        if gid in old and (old[gid]["k"] == k or fast):
            keep[gid] = old[gid]
        elif not fast:
            need[gid] = (p, k)
    if need:
        lines = tower_lines(con, set(need))
        jobs = []
        for gid, (p, k) in need.items():
            g, m = by[gid], GEO[by[gid]["geo"]]
            jobs.append((gid, k, (str(p), str(g["p1"]), str(g["p2"]), price, TOWERS[g["geo"]], m["bases"], m["starts"], lines.get(gid, {}))))
        print(f"reading {len(jobs)} replays", flush=True)
        with ProcessPoolExecutor(max_workers=6) as ex:
            for (gid, k, _), rec in zip(jobs, ex.map(read, [j[2] for j in jobs], chunksize=4)):
                keep[gid] = {"k": k, "r": rec}
    if need or set(keep) != set(old):
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=5) as fh:
            json.dump(keep, fh, separators=(",", ":"))
        tmp.replace(CACHE)
    return {g: v["r"] for g, v in keep.items() if v["r"]}


def ladder(con):
    """The site's own game list (build_data main): ranked 1v1, both races known, a minute or more."""
    out = []
    for g in B.clock([dict(r) for r in con.execute("SELECT gid,played,map,length_s,p1,p1_fac,p2,p2_fac,p1_won FROM games ORDER BY played DESC")]):
        if g["p1_fac"] in RACES and g["p2_fac"] in RACES and (g["length_s"] or 0) >= B.MIN_LEN and g["map"] in GEO:
            g["geo"], g["map"] = g["map"], B.SHOWN.get(g["map"], g["map"])
            out.append(g)
    return out


# ---------------------------------------------------------------- the fixed places of a map
def fold(m, side_start, x, y):
    """A place as seen by the side that started at side_start, turned so that side starts at home(m)."""
    if tuple(side_start) == tuple(m["starts"][home(m)]):
        return x, y
    c = centre(m)
    return 2 * c[0] - x, 2 * c[1] - y


def landings(rec):
    """Flux drops of one game: [(t, x, y, crystals, mined by side 0, by side 1)], one per place and landing."""
    out = []
    for t, x, y, gone, by in rec["drops"]:
        g = next((g for g in out if abs(g[0] - t) < 2 and math.hypot(g[1] / g[3] - x, g[2] / g[3] - y) < 1500), None)
        if g is None:
            g = [t, 0, 0, 0, [0, 0]]
            out.append(g)
        g[1] += x
        g[2] += y
        g[3] += 1
        if by is not None:
            g[4][by] += 1
    return [(g[0], g[1] / g[3], g[2] / g[3], g[3], *g[4]) for g in out]


def on_drop(land, t0, t1, x, y):
    return any(d[0] <= t1 and t0 >= d[0] - 60 and math.hypot(d[1] - x, d[2] - y) < R_DROP for d in land)


def peaks(pts, c, cell, apart, least):
    """Places where weight piles up, as pairs 180 degrees apart about c: [(x, y, weight)], heaviest first."""
    G = defaultdict(float)
    for x, y, w in pts:
        G[(round((x - c[0]) / cell), round((y - c[1]) / cell))] += w
    S = {k: sum(G.get((k[0] + i, k[1] + j), 0) + G.get((-k[0] - i, -k[1] - j), 0) for i in (-1, 0, 1) for j in (-1, 0, 1)) for k in G}
    out = []
    for k, w in sorted(S.items(), key=lambda kv: (-kv[1], kv[0])):
        if w < least:
            break
        if all(math.dist(k, q) * cell > apart and math.dist((-k[0], -k[1]), q) * cell > apart for q, _ in out):
            out.append((k, w))
    res = []
    for k, w in out:
        kx, ky = k[0] * cell, k[1] * cell
        near = []
        for x, y, v in pts:
            for u, z in ((x - c[0], y - c[1]), (c[0] - x, c[1] - y)):
                if math.hypot(u - kx, z - ky) < apart * .6:
                    near.append((u, z, v))
        v = sum(n[2] for n in near)
        res.append((round(c[0] + sum(n[0] * n[2] for n in near) / v), round(c[1] + sum(n[1] * n[2] for n in near) / v), w))
    return res


def find_nodes(games, R):
    out = {}
    for geo, m in GEO.items():
        c, stays, lands, n, took = centre(m), [], [], 0, Counter()
        for g in games:
            r = R.get(g["gid"])
            if not r or g["geo"] != geo:
                continue
            n += 1
            land = landings(r)
            lands += [(d[1], d[2], 1) for d in land]
            for s in (0, 1):
                took.update({min(range(len(m["bases"])), key=lambda i: math.dist(m["bases"][i], fold(m, r["st"][s], h[2], h[3])))
                             for h in r["halls"] if h[0] == s and h[1] >= 6 and h[5] != "gone"})
            for s, _, st, _ in r["harv"]:
                stays += [(*fold(m, r["st"][s], x, y), (b - a) / 60) for a, b, x, y in st if not on_drop(land, a, b, x, y)]
        flux = peaks(stays, c, 200, 1300, .25 * n)
        drop = peaks(lands, c, 300, 1100, 1.9)
        me, foe = m["starts"][home(m)], m["starts"][1 - home(m)]

        def yours(q, w):
            """Of a spot and its twin, the one a side uses more (or the nearer one)."""
            o = (2 * c[0] - q[0], 2 * c[1] - q[1])
            return [round(v) for v in (q if w(q) >= w(o) else o)]
        flux = [yours(q[:2], lambda q: sum(v for x, y, v in stays if math.dist((x, y), q) < R_FLUX)) for q in flux]
        drop = [yours(q[:2], lambda q: math.dist(q, foe) - math.dist(q, me)) for q in drop]
        out[geo] = {"games": n, "flux": flux, "drops": drop,
                    "bases": [m["bases"][i] for i, _ in took.most_common()]}
        print(geo, n, "games", len(flux), "flux pairs", len(drop), "drop pairs")
    NODES.write_text(json.dumps(out, indent=1), encoding="utf-8")


def places(geo, m, N):
    """Every place of a map in your-side view: bases, flux, drops, towers, each with its twin across the map."""
    h, c = home(m), centre(m)
    me, foe = m["starts"][h], m["starts"][1 - h]

    def twin(p):
        return 2 * c[0] - p[0], 2 * c[1] - p[1]

    def both(ps):
        out = []
        for p in ps:
            for q in (tuple(p), twin(p)):
                if all(math.dist(q, o) > 300 for o in out):
                    out.append(q)
        return out

    def pair(rows):
        for r in rows:
            j = min(range(len(rows)), key=lambda j: math.dist(twin(rows[j]["at"]), r["at"]))
            r["twin"] = j
        return rows
    rank = {tuple(q): i for i, q in enumerate(N["bases"])}
    bases = [dict(at=tuple(b), r=rank.get(tuple(b), 99)) for b in m["bases"]]
    for b in bases:                             # of a spot and its twin, yours is the one a side takes more; the starts are fixed
        o = min(bases, key=lambda x: math.dist(x["at"], twin(b["at"])))
        b["own"] = math.dist(b["at"], me) < 300 or (math.dist(b["at"], foe) >= 300 and
                                                    (b["r"], math.dist(b["at"], me)) < (o["r"], math.dist(o["at"], me)))
    mine = sorted((b for b in bases if b["own"]), key=lambda b: (math.dist(b["at"], me) > 300, b["r"]))
    rows = []
    for k, b in enumerate(mine):
        rows.append(dict(at=b["at"], own=True, name="Main" if k == 0 else f"Base {k + 1}", num=k + 1))
    for k, b in enumerate(mine):
        t = min((x for x in bases if not x["own"]), key=lambda x: math.dist(x["at"], twin(b["at"])))
        rows.append(dict(at=t["at"], own=False, name="Their main" if k == 0 else f"Their base {k + 1}", num=k + 1))
    bases = pair(rows)

    def named(ps, word):
        """Numbered as the list comes (most used first), the one of each pair a side uses more as yours."""
        rows, done = [], []
        for q in map(tuple, ps):
            if any(math.dist(q, o) < 300 or math.dist(twin(q), o) < 300 for o in done):
                continue
            done.append(q)
            a, b = q, twin(q)
            rows += [dict(at=a, own=True, name=f"{word} {len(done)}", num=len(done)), dict(at=b, own=False, name=f"Their {word.lower()} {len(done)}", num=len(done))]
        return pair(rows)
    flux, drops = named(N["flux"], "Flux"), named(N["drops"], "Drop")
    d = sorted(TOWERS[geo], key=lambda p: math.dist(p, c))
    mids = d[:2] if len(d) == 4 else d[:1]
    tw = []
    for p in TOWERS[geo]:
        grp = sorted(mids if p in mids else [q for q in d if q not in mids], key=lambda q: math.dist(q, me))
        word = "middle tower" if p in mids else "tower"
        tw.append(dict(at=p, own=None, name="Middle tower" if len(grp) == 1 else f"{'Near' if grp[0] == p else 'Far'} {word}"))
    return dict(bases=bases, flux=flux, drops=drops, towers=pair(tw))


# ---------------------------------------------------------------- adding up
FILTERS = ["*-*"] + [f"{r}-*" for r in RACES] + [f"*-{r}" for r in RACES] + [f"{a}-{b}" for a in RACES for b in RACES]


def keys_of(side):
    return ("*-*", f"{side['race']}-*", f"*-{side['opp']}", f"{side['race']}-{side['opp']}")


def stages_of(t):
    return ("a", "0" if t < 300 else "1" if t < 600 else "2")


def q3(xs, gs):
    """Quartiles, only from 10 different games."""
    return [round(B.quant(xs, q)) for q in (.25, .5, .75)] if len(set(gs)) >= MIN_N else None


class Cell:
    """What happened at one place for one filter and stage. Wins are counted once a side."""
    __slots__ = ("sides", "t", "n", "p")

    def __init__(self):
        self.sides, self.t, self.n, self.p = {}, defaultdict(list), Counter(), defaultdict(Counter)

    def side(self, s, t=None):
        if s["id"] not in self.sides:
            self.sides[s["id"]] = s
            if t is not None:
                self.t["t"].append((t, s["gid"]))

    def out(self):
        gs = {s["gid"] for s in self.sides.values()}
        o = {"n": len(self.sides), "g": len(gs)} if self.sides else {}
        if len(gs) >= MIN_N:                     # one player over half of it: that player's wins, not the place's (build_data wn)
            o.update({k: v for k, v in B.won_of(list(self.sides.values())).items() if k in ("w", "one")})
        for k, v in self.t.items():
            q = q3([t for t, _ in v], [g for _, g in v])
            if q:
                o[k] = q
        o.update({k: round(v, 1) if isinstance(v, float) else v for k, v in self.n.items() if v})
        for k, w, one in (("en", "ew", "eo"), ("f", "fw", "fo")):
            c = self.p.get(k)
            if c and 2 * max(c.values()) > sum(c.values()):
                o.pop(w, None)
                o[one] = max(c.values())
        return o


class Table:
    """cells[place][(filter, stage)]"""
    def __init__(self, n):
        self.c = [defaultdict(Cell) for _ in range(n)]

    def each(self, i, s, st):
        for k in keys_of(s):
            for a in st:
                yield self.c[i][(k, a)]

    def out(self, i):
        o = defaultdict(dict)
        for (k, a), c in self.c[i].items():
            v = c.out()
            if v:
                o[k][a] = v
        return dict(o)


def fights(rec, price):
    """Army deaths gathered in place and time: [t0, t1, x, y, lost by side 0, by side 1, deaths]."""
    live, out = [], []
    for t, s, x, y, kd, c in rec["deaths"]:
        if kd != "a":
            continue
        v = price.get(c) or 0
        f = next((f for f in live if t - f["t1"] <= GAP and math.hypot(f["x"] / f["w"] - x, f["y"] / f["w"] - y) < R_FIGHT), None)
        if f is None:
            f = dict(t0=t, t1=t, x=0.0, y=0.0, w=0.0, v=[0.0, 0.0], n=0)
            live.append(f)
            out.append(f)
        w = v or 1
        f["t1"] = t
        f["x"] += x * w
        f["y"] += y * w
        f["w"] += w
        f["v"][s] += v
        f["n"] += 1
        live = [q for q in live if t - q["t1"] <= GAP]
    return [[f["t0"], f["t1"], f["x"] / f["w"], f["y"] / f["w"], round(f["v"][0]), round(f["v"][1]), f["n"]]
            for f in out if sum(f["v"]) >= FIGHT_MIN]


class Watch:
    """Replay moments of a place, newest first, three to a matchup and kind."""
    def __init__(self):
        self.rows, self.n = [], Counter()

    def add(self, kind, s, t):
        k = (kind, s["race"], s["opp"])
        if self.n[k] < 3:
            self.n[k] += 1
            self.rows.append([kind, s["gi"], max(0, round(t) - 12), s["i"]])


class Points:
    """Heat points, 8 bytes each: x, y (1/255 of the picture), t in seconds (u16), game * 2 + side (u16), two small numbers."""
    def __init__(self):
        self.b, self.off = [], 0

    def add(self, at, t, s, v=0, k=0):
        fx, fy = at
        if not (0 <= fx <= 1 and 0 <= fy <= 1):
            self.off += 1
            return
        t = min(65535, int(t))
        self.b.append((t, struct.pack("<BBHHBB", round(fx * 255), round(fy * 255), t, s["gi"] * 2 + s["i"],
                                      max(0, min(255, round(v))), max(0, min(255, round(k))))))

    def out(self):
        self.b.sort(key=lambda p: p[0])
        return {"n": len(self.b), "b": base64.b64encode(b"".join(p[1] for p in self.b)).decode(), **({"off": self.off} if self.off else {})}


LENS = [("0-5", 0, 300), ("5-8", 300, 480), ("8-11", 480, 660), ("11-15", 660, 900), ("15+", 900, 10 ** 9)]


def lengths(gs):
    """Game length and wins by length, every ladder game held on the map (replay or not), by filter."""
    L, W, G = defaultdict(list), defaultdict(lambda: defaultdict(lambda: [0, 0, Counter()])), defaultdict(set)
    for g in gs:
        for a, b, won, pid in ((g["p1_fac"], g["p2_fac"], bool(g["p1_won"]), g["p1"]), (g["p2_fac"], g["p1_fac"], not g["p1_won"], g["p2"])):
            b_ = next(n for n, lo, hi in LENS if lo <= g["length_s"] < hi)
            for k in keys_of(dict(race=a, opp=b)):
                L[k].append((g["length_s"], g["gid"]))
                G[k].add(g["gid"])
                q = W[k][b_]
                q[0] += 1
                q[1] += won
                q[2][pid] += 1
    out = {}
    for k, v in L.items():
        one = {gid: t for t, gid in v}
        o = {"n": len(v), "g": len(G[k])}
        if len(G[k]) >= MIN_N:
            o["t"] = [round(B.quant(list(one.values()), q)) for q in (.25, .5, .75)]
            o.update({x: y for x, y in B.wn(sum(q[1] for q in W[k].values()), len(v), sum((q[2] for q in W[k].values()), Counter())).items() if x in ("w", "one")})
        a, _, b = k.partition("-")
        o["by"] = [[n, q[0]] + ([] if q[0] < MIN_N or a == b else [None, max(q[2].values())] if 2 * max(q[2].values()) > q[0] else [q[1]]) for n, q in ((n, W[k][n]) for n, _, _ in LENS) if q[0]]
        o["h"] = [sum(1 for t in one.values() if min(int(t // 120), 12) == j) for j in range(13)]          # games in every two minutes; the last is 24:00 on
        out[k] = o
    return out


def build_map(geo, games, R, N, F, objs, now):
    m, name = GEO[geo], B.SHOWN.get(geo, geo)
    gs = [g for g in games if g["geo"] == geo and g["gid"] in R]
    if not gs:
        return None
    P, c = places(geo, m, N), centre(m)
    if len(TOWERS[geo]) < 3:
        raise SystemExit(f"{name}: no tower spots")
    # is this map the same turned round? Asked of its bases, towers, spiderling camps and the landings of its flux drops
    sym = {"bases": symmetry([tuple(b) for b in m["bases"]], c), "towers": symmetry(TOWERS[geo], c, 300)}
    cells = Counter((round(q[0] / 400), round(q[1] / 400)) for g in gs for q in R[g["gid"]]["creeps"])
    spots = [(x * 400, y * 400) for (x, y), k in cells.items() if k >= .4 * len(gs)]
    if spots:
        sym["camps"] = symmetry(spots, c, 500)
    errs = []
    for g in gs:
        land = landings(R[g["gid"]])
        for d in land:
            e = [math.hypot(2 * c[0] - d[1] - b[1], 2 * c[1] - d[2] - b[2]) for b in land if abs(d[0] - b[0]) < 2]
            errs.append(min(e))
    if errs:
        sym["drops"] = dict(n=len(errs), matched=sum(e <= 700 for e in errs), worst=round(max(errs)))
    if not all(v["matched"] >= .9 * v["n"] for v in sym.values()):
        raise SystemExit(f"{name}: its places are not symmetric any more, so the two starts must not be combined: {sym}")

    tab = {k: Table(len(P[k])) for k in ("bases", "flux", "drops", "towers")}
    watch = {k: [Watch() for _ in P[k]] for k in tab}
    tot, order = defaultdict(Cell), defaultdict(Cell)            # (filter, stage); (filter, nth base, place or -1)
    hero, had, defence, forward, scout, seen = (defaultdict(Cell) for _ in range(6))
    scout_by = defaultdict(Counter)
    pts = (TOP // STEP) + 1
    hold = {k: [defaultdict(lambda: [0] * pts) for _ in P[k]] for k in ("bases", "towers", "flux")}
    alive, talive, fight_at = defaultdict(lambda: [0] * pts), defaultdict(lambda: [0] * pts), defaultdict(lambda: [0] * pts)
    heat = {k: Points() for k in ("army", "deaths", "heroes", "harv", "fights", "ends", "defence", "forward")}
    big, rows, stray, towered, who = [], [], Counter(), 0, {}
    res = F.price

    def near(kind, p, r):
        if not P[kind]:
            return None
        i = min(range(len(P[kind])), key=lambda i: math.dist(P[kind][i]["at"], p))
        return i if math.dist(P[kind][i]["at"], p) <= r else None

    def named(cls):
        k = F.key(cls)
        kind = "hero" if cls in B.HEROES else "building" if cls.startswith("Building_") else "unit"
        return {"name": F.name(cls) or re.sub(r"^Building_|^Troop_|_C$", "", cls).replace("_", " "), **({"key": k, "kind": kind} if k in objs.get(kind, {}) else {})}

    heroes, dcls = sorted(B.HEROES), sorted(DEFENCE)
    bcls = sorted({b[4] for g in gs for b in R[g["gid"]]["blds"]})
    for gi, g in enumerate(gs):
        r = R[g["gid"]]
        L = r["len"]
        rows.append([g["gid"], RACES.index(g["p1_fac"]), RACES.index(g["p2_fac"]), int(bool(g["p1_won"])), round(L), *(who.setdefault(p, len(who)) for p in (g["p1"], g["p2"]))])
        towered += r["towers"]
        land = landings(r)
        grid = [T for T in range(0, TOP + 1, STEP) if T <= L]
        fl = fights(r, res)
        sides = []
        for i in (0, 1):
            a, b = (g["p1_fac"], g["p2_fac"]) if i == 0 else (g["p2_fac"], g["p1_fac"])
            sides.append(dict(id=(gi, i), gi=gi, i=i, gid=g["gid"], race=a, opp=b, won=int((i == 0) == bool(g["p1_won"])), pid=g["p1"] if i == 0 else g["p2"]))
        for s in sides:
            i, me, ks = s["i"], r["st"][s["i"]], keys_of(s)

            def view(x, y, me=me):
                return fold(m, me, x, y)

            def pic(x, y):
                return game_xy(m, *view(x, y))
            for k in ks:
                for a in ("a", "0", "1", "2"):
                    if a == "a" or L > STAGES[int(a)][0]:
                        tot[(k, a)].side(s)
                for j in range(len(grid)):
                    alive[k][j] += 1
                    talive[k][j] += r["towers"]
            # bases
            taken, spans = [], defaultdict(list)
            for hs, t, x, y, end, how in r["halls"]:
                if hs != i:
                    continue
                b = near("bases", view(x, y), R_BASE)
                if b is None:
                    stray["halls"] += 1
                    continue
                if how == "gone":
                    for q in tab["bases"].each(b, s, stages_of(t)):
                        q.n["off"] += 1
                    continue
                if t >= 6:
                    for q in tab["bases"].each(b, s, stages_of(t)):
                        q.side(s, t)
                        q.n["h"] += 1
                    watch["bases"][b].add("take", s, t)
                    if b not in [x_[1] for x_ in taken]:
                        taken.append((t, b))
                spans[b].append((t, end if how == "lost" else L + 1))
                for a, (lo, hi) in enumerate(STAGES):            # bases that stood at some time in the stage
                    if t < min(hi, L) and (end if how == "lost" else L) >= lo and L > lo:
                        for q in tab["bases"].each(b, s, (str(a),)):
                            q.n["held"] += 1
                for q in tab["bases"].each(b, s, ("a",)):
                    q.n["held"] += 1
                if how == "lost":
                    watch["bases"][b].add("lose", s, end)
                    for q in tab["bases"].each(b, s, stages_of(end)):
                        q.n["lost"] += 1
                        q.t["lt"].append((end, g["gid"]))
            for n, (t, b) in enumerate(sorted(taken), 2):
                for k in ks:
                    for pl in (b, -1):
                        order[(k, min(n, 6), pl)].side(s, t)
            for b, sp in spans.items():
                for j, T in enumerate(grid):
                    if any(a <= T < e for a, e in sp):
                        for k in ks:
                            hold["bases"][b][k][j] += 1
            # Harvesters: where they stand, and where they die
            mined, by_unit = {}, defaultdict(list)
            for hs, _, stays, hid in r["harv"]:
                if hs != i:
                    continue
                for a, b, x, y in stays:
                    v = view(x, y)
                    kind = "drops" if on_drop(land, a, b, x, y) else "flux"
                    p = near(kind, v, R_DROP + 400 if kind == "drops" else R_FLUX)
                    if p is None:
                        stray["harvester minutes"] += (b - a) / 60
                        continue
                    stray["harvester minutes placed"] += (b - a) / 60
                    mined[(kind, p)] = min(mined.get((kind, p), a), a)
                    by_unit[(kind, p, hid)].append((a, b))
                    if kind == "flux":
                        for j, T in enumerate(grid):
                            if a <= T < b:
                                for k in ks:
                                    hold["flux"][p][k][j] += 1
            for (kind, p), t in mined.items():
                for q in tab[kind].each(p, s, ("a",)):
                    q.side(s, t)
                watch[kind][p].add("mine", s, t)
            for (kind, p, _), sp in by_unit.items():
                for a in ("a", "0", "1", "2"):
                    lo, hi = (0, 10 ** 9) if a == "a" else STAGES[int(a)]
                    mins = sum(max(0, min(b, hi) - max(x, lo)) for x, b in sp) / 60
                    if mins > 0:
                        for q in tab[kind].each(p, s, (a,)):
                            q.side(s)
                            q.n["hg"] += 1
                            q.n["hm"] += mins
            died = set()
            for t, ds, x, y, kd, cls in r["deaths"]:
                if ds != i:
                    continue
                at = pic(x, y)
                if kd == "a":
                    heat["deaths"].add(at, t, s, (res.get(cls) or 0) / 4)
                elif kd == "h":
                    heat["heroes"].add(at, t, s, 0, heroes.index(cls))
                    for k in ks:
                        for a in stages_of(t):
                            q = hero[(k, a, cls)]
                            q.side(s)
                            q.n["d"] += 1
                elif kd == "w":
                    heat["harv"].add(at, t, s)
                    kind = "drops" if on_drop(land, t, t, x, y) else "flux"
                    p = near(kind, view(x, y), R_DROP + 400 if kind == "drops" else R_FLUX + 300)
                    for k in ks:
                        for a in stages_of(t):
                            tot[(k, a)].n["hd"] += 1
                            if p is None:
                                tot[(k, a)].n["hx"] += 1
                    if p is None:
                        continue
                    for q in tab[kind].each(p, s, stages_of(t)):
                        q.n["d"] += 1
                    if (kind, p) not in died:
                        died.add((kind, p))
                        for q in tab[kind].each(p, s, ("a",)):
                            q.n["dg"] += 1
                    watch[kind][p].add("die", s, t)
                elif kd == "e":
                    b = near("bases", view(x, y), R_BASE + 300)
                    if b is not None:
                        for q in tab["bases"].each(b, s, stages_of(t)):
                            q.n["ext"] += 1
            # flux drops: landings, and who mined the crystals
            for t, x, y, nc, m0, m1 in land:
                p = near("drops", view(x, y), R_DROP + 400)
                if p is None:
                    stray["drops"] += 1
                    continue
                for q in tab["drops"].each(p, s, stages_of(t)):
                    q.n["land"] += 1
                    q.n["cr"] += nc
                    q.n["mine"] += (m0, m1)[i]
                    q.n["theirs"] += (m1, m0)[i]
                    q.t["lt"].append((t, g["gid"]))
            # towers
            if r["towers"]:
                for k in ks:
                    for a in ("a", "0", "1", "2"):
                        if a == "a" or L > STAGES[int(a)][0]:
                            tot[(k, a)].n["tg"] += 1
                for t, cs, k_, good in r["caps"]:
                    if cs != i or not good:
                        stray["captures"] += cs == i
                        continue
                    p = near("towers", view(*TOWERS[geo][k_]), 400)
                    for q in tab["towers"].each(p, s, stages_of(t)):
                        q.side(s, t)
                        q.n["caps"] += 1
                    watch["towers"][p].add("cap", s, t)
                for t, cs, k_ in r["tlost"]:
                    if cs == i:
                        p = near("towers", view(*TOWERS[geo][k_]), 400)
                        for q in tab["towers"].each(p, s, stages_of(t)):
                            q.n["lost"] += 1
                steps = sorted([(t, 1, k_, cs) for t, cs, k_, _ in r["caps"]] + [(t, 0, k_, cs) for t, cs, k_ in r["tlost"]])
                own, e_ = {}, 0
                for j, T in enumerate(grid):
                    while e_ < len(steps) and steps[e_][0] <= T:
                        _, up, k_, cs = steps[e_]
                        own[k_] = cs if up else (None if own.get(k_) == cs else own.get(k_))
                        e_ += 1
                    for k_, o in own.items():
                        if o == i:
                            p = near("towers", view(*TOWERS[geo][k_]), 400)
                            for k in ks:
                                hold["towers"][p][k][j] += 1
                for k_ in range(len(TOWERS[geo])):                  # who took it first in the game
                    fc = min((q for q in r["caps"] if q[2] == k_ and q[3]), default=None)
                    if fc and fc[1] == i:
                        for q in tab["towers"].each(near("towers", view(*TOWERS[geo][k_]), 400), s, ("a",)):
                            q.n["f"] += 1
                            q.p["f"][s["pid"]] += 1
                            q.n["fw"] += s["won"]
            # spiderlings round a tower: cleared when the last is dead, by the side whose unit stood nearest
            for k_ in range(len(TOWERS[geo])):
                cr = [q for q in r["creeps"] if math.dist(q[:2], TOWERS[geo][k_]) < 1500]
                if not cr:
                    continue
                p = near("towers", view(*TOWERS[geo][k_]), 400)
                for q in tab["towers"].each(p, s, ("a",)):
                    q.n["cg"] += 1                                  # sides whose tower had spiderlings
                if all(q[2] for q in cr) and max(cr, key=lambda q: q[2])[3] == i:
                    for q in tab["towers"].each(p, s, ("a",)):
                        q.n["cc"] += 1
                        q.t["ct"].append((max(x_[2] for x_ in cr), g["gid"]))
            # the army, defences, buildings put down forward, scouting
            track = [a for a in r["army"] if a[1] == i]
            for a, b in zip(track, track[1:] + [None]):
                at, dx, dy = pic(a[2], a[3]), 0, 0
                if b and b[0] - a[0] == 10:
                    to = pic(b[2], b[3])
                    dx, dy = to[0] - at[0], to[1] - at[1]
                heat["army"].add(at, a[0], s, 128 + dx * 900, 128 + dy * 900)
            for cls in r["had"][i]:
                for k in ks:
                    for a in ("a", "0", "1", "2"):
                        if a == "a" or L > STAGES[int(a)][0]:
                            had[(k, a, cls)].side(s)
            for bs, t, x, y, cls, d in r["blds"]:
                if bs != i:
                    continue
                if cls in DEFENCE:
                    heat["defence"].add(pic(x, y), t, s, 1 if d else 0, dcls.index(cls))
                    for k in ks:
                        for a in stages_of(t):
                            q = defence[(k, a, cls)]
                            q.side(s, t)
                            q.n["b"] += 1
                            q.n["lost"] += d is not None
                    b = near("bases", view(x, y), R_BASE)
                    if b is not None:
                        for q in tab["bases"].each(b, s, stages_of(t)):
                            q.n["def"] += 1
                if t < 420 and math.dist((x, y), r["st"][1 - i]) < math.dist((x, y), r["st"][i]):
                    heat["forward"].add(pic(x, y), t, s, 0, bcls.index(cls))
                    for k in ks:
                        for a in stages_of(t):
                            q = forward[(k, a, cls)]
                            q.side(s, t)
                            q.n["b"] += 1
            rc = r["reach"][i]
            if L >= 240:
                for k in ks:
                    q = scout[k]
                    q.n["of"] += 1
                    if rc and rc[0] <= 240:
                        q.side(s, rc[0])
                        scout_by[k][rc[1]] += 1
                for vs, b, t, cls in r["visits"]:
                    if vs == i and t <= 240:
                        p = near("bases", view(*m["bases"][b]), 400)
                        for k in ks:
                            seen[(k, p)].side(s, t)
            # fights, as this side saw them
            for f in fl:
                heat["fights"].add(pic(f[2], f[3]), f[0], s, f[4 + i] / 20, f[5 - i] / 20)
                for k in ks:
                    for a in stages_of(f[0]):
                        tot[(k, a)].n["fi"] += 1
                    if f[0] <= TOP:
                        fight_at[k][int(f[0] // STEP)] += 1
                b = near("bases", view(f[2], f[3]), 2400)
                if b is not None:
                    for q in tab["bases"].each(b, s, stages_of(f[0])):
                        q.n["fi"] += 1
            if fl:
                f = max([f for f in fl if f[4] + f[5] >= 600] or fl, key=lambda f: f[1])
                heat["ends"].add(pic(f[2], f[3]), f[0], s, (f[4] + f[5]) / 20, s["won"])
                b = near("bases", view(f[2], f[3]), 2400)
                for k in ks:
                    for a in stages_of(f[0]):
                        tot[(k, a)].n["en"] += 1
                if b is not None:
                    for q in tab["bases"].each(b, s, stages_of(f[0])):
                        q.n["en"] += 1
                        q.n["ew"] += s["won"]
                        q.p["en"][s["pid"]] += 1
        for f in fl:
            big.append([f[4] + f[5], gi, round(f[0]), round(f[1]), f[4], f[5], f[6], *(round(v, 4) for v in game_xy(m, *fold(m, r["st"][0], f[2], f[3])))])

    out = {"name": name, "key": B.slug(name), "from": min(g["played"] for g in gs)[:10], "to": max(g["played"] for g in gs)[:10],
           "games": len(gs), "sides": 2 * len(gs), "held_games": sum(g["geo"] == geo for g in games), "tower_games": towered,
           "w": m["w"], "h": m["h"], "centre": [round(v, 4) for v in game_xy(m, *c)], "unit": round(1000 * abs(m["transform"]["px"][1]) / m["w"], 4),
           "sym": sym, "races": RACES, "list": rows, "step": STEP}
    out["places"] = {k: [{"name": p["name"], "at": [round(v, 4) for v in game_xy(m, *p["at"])], "own": p["own"], "twin": p["twin"],
                          **({"num": p["num"]} if "num" in p else {}), "c": tab[k].out(i), "watch": watch[k][i].rows,
                          **({"hold": dict(hold[k][i])} if k in hold else {})} for i, p in enumerate(P[k])] for k in tab}
    out["tot"] = defaultdict(dict)
    for (k, a), q in tot.items():
        out["tot"][k][a] = q.out()
    out["alive"], out["talive"], out["fights_at"] = dict(alive), dict(talive), dict(fight_at)
    od = defaultdict(lambda: defaultdict(dict))
    for (k, n, p), q in order.items():
        o = q.out()
        if p == -1:
            od[k][n].update(o)
        else:
            od[k][n].setdefault("at", []).append({"p": p, **o})
    for k in od:
        for n in od[k]:
            od[k][n]["at"].sort(key=lambda x: -x["n"])
    out["order"] = od
    out["len"] = lengths([g for g in games if g["geo"] == geo])
    hs = defaultdict(lambda: defaultdict(list))
    for (k, a, cls), q in hero.items():
        hs[k][a].append({**named(cls), **q.out(), "had": len(had[(k, a, cls)].sides)})
    out["heroes"] = {k: {a: sorted(v, key=lambda x: -x["d"]) for a, v in o.items()} for k, o in hs.items()}
    dv = defaultdict(lambda: defaultdict(list))
    for (k, a, cls), q in defence.items():
        dv[k][a].append({**named(cls), **q.out()})
    out["defence"] = {k: {a: sorted(v, key=lambda x: -x["b"]) for a, v in o.items()} for k, o in dv.items()}
    fw = defaultdict(lambda: defaultdict(list))
    for (k, a, cls), q in forward.items():
        fw[k][a].append({**named(cls), **q.out()})
    out["forward"] = {k: {a: sorted(v, key=lambda x: -x["n"]) for a, v in o.items()} for k, o in fw.items()}
    sc = {}
    for k, q in scout.items():
        sc[k] = {**q.out(), "by": [{**named(cl), "n": n} for cl, n in scout_by[k].most_common(6)], "seen": []}
    for (k, p), q in seen.items():
        sc[k]["seen"].append({"p": p, **{a: b for a, b in q.out().items() if a not in ("w", "one")}})
    for v in sc.values():
        v["seen"].sort(key=lambda x: -x["n"])
    out["scout"] = sc
    pick, per = [], Counter()
    for f in sorted(big, reverse=True):
        pair = tuple(sorted(rows[f[1]][1:3]))
        if len(pick) < 25 or per[pair] < 6:
            per[pair] += 1
            pick.append(f)
    out["big"] = pick
    size = B.save(f"map/{out['key']}.json", out, now, True)
    hsize = B.save(f"map/{out['key']}-heat.json", {"list": rows, "heroes": [named(x) for x in heroes], "defence": [named(x) for x in dcls], "buildings": [named(x) for x in bcls],
                                                  "layers": {k: p.out() for k, p in heat.items()}}, now, True)
    print(f"{name:16} {len(gs)} games, {size:,} + {hsize:,} bytes, " + ", ".join(f"{k} {len(p.b)}" for k, p in heat.items())
          + f"; off the picture {sum(p.off for p in heat.values())}; not at a known place: {dict((k, round(v)) for k, v in stray.items())}; symmetric {sym}", flush=True)
    return out


def facts(o):
    """The two or three facts a map wears on the list page."""
    c = {"key": o["key"], "name": o["name"], "games": o["games"], "sides": o["sides"], "from": o["from"], "to": o["to"]}
    ex = o["order"].get("*-*", {}).get(2)
    if ex and ex.get("t"):
        a = ex["at"][0]
        c["second"] = {"p": o["places"]["bases"][a["p"]]["name"], "n": a["n"], "of": ex["n"], "t": ex["t"]}
    best = max((p for p in o["places"]["flux"]), key=lambda p: p["c"].get("*-*", {}).get("a", {}).get("d", 0), default=None)
    if best:
        c["flux"] = {"p": best["name"], "at": best["at"], "d": best["c"]["*-*"]["a"].get("d", 0), "n": o["tot"]["*-*"]["a"]["n"]}
    lost = [(p["c"]["*-*"]["a"].get("lost", 0) / p["c"]["*-*"]["a"]["held"], p) for p in o["places"]["bases"] if p["c"].get("*-*", {}).get("a", {}).get("held", 0) >= 20]
    if lost:
        p = max(lost, key=lambda x: x[0])[1]
        c["lost"] = {"p": p["name"], "lost": p["c"]["*-*"]["a"].get("lost", 0), "held": p["c"]["*-*"]["a"]["held"]}
    c["fights"] = o["tot"]["*-*"]["a"].get("fi", 0) // 2
    return c


def main():
    now = datetime.now(timezone.utc)
    con = sqlite3.connect(f"file:{B.DB}?mode=ro", uri=True, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    games = ladder(con)
    F = B.Files()
    R = replays(con, games, F.price, "--fast" in sys.argv)
    con.close()
    if "--nodes" in sys.argv or not NODES.exists():
        find_nodes(games, R)
    N = json.loads(NODES.read_text(encoding="utf-8"))
    objs = json.loads((B.OUT / "objects.json").read_text(encoding="utf-8"))
    index = {}
    for geo in GEO:
        o = build_map(geo, games, R, N[geo], F, objs, now)
        if o:
            index[o["name"]] = facts(o)
    B.save("map/index.json", {"maps": index}, now, True)
    print(f"{len(R)} replays, {(datetime.now(timezone.utc) - now).seconds} s")


if __name__ == "__main__":
    main()
