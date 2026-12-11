"""Unit v unit search data: next/public/d/clashes.json, every fight in the held replays with both armies by unit.

J, 28 Nov 2026: "put in like, "rhino" vs "thrall" and it grabs every replay with like prominant rhino vs thrall action, and a
link to download the replay on playzerospace".
Reads analysis/cache/fights.jsonl.gz (counters.py, read-only) and d/units.json, d/objects.json. No player ids are written.
Also writes next/cache/downloads.json (never served): gid -> the player id the download link uses. serve_next.py answers
/dl/<gid> with a redirect, so no id is in any page or data file.

  python -I build_clashes.py                 build
  python -I build_clashes.py rhino thrall    build, then print what that search finds
"""
import gzip
import json
import sqlite3
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build_data import HIDE, HIDDEN as hidden   # the one list of names not shown
ROOT = HERE.parents[1]
D, PRIVATE = HERE / "public" / "d", HERE / "cache"
ALIAS = {"Rhino": "Exalted", "Krag'vorn": "Kraegar"}   # our older name -> the game's; Krag'vorn is Kraegar's other half
SAME_HERO = {"Krag'vorn"}                    # counted with max, not added: one hero, two bodies
SEARCH = {"rhino": "exalted"}   # words players type

HERO_VALUE = {"Torq": 110, "Mondar": 110}
MIN_BODIES, MIN_SHARE = 3, 0.15               # prominent: 3+ there (1+ when one is worth BIG or more) and 15%+ of that army
BIG = 150
MERGE_S = 20                                  # two fights this close in one game are one moment
DOWNLOAD_DAYS = 10                            # playzerospace gives 404 after about 11 days (probed 28 Nov 2026)


def squash(s):
    return "".join(c for c in s.lower() if c.isalnum())


def catalogue():
    units = json.loads((D / "units.json").read_text(encoding="utf-8"))["units"]
    objs = json.loads((D / "objects.json").read_text(encoding="utf-8"))
    cat = {}
    for kind in ("unit", "hero"):
        for k, o in objs[kind].items():
            cat[squash(o["name"])] = {"key": k, "kind": kind, "name": o["name"]}
    value = {}
    for u in units:
        c = u.get("cost") or {}
        value[u["key"]] = round(((c.get("hexite") or 0) + (c.get("flux") or 0)) / (c.get("per") or 1))
    return cat, value, objs


def find(cat, name):
    s = squash(ALIAS.get(name, name))
    if s in cat:
        return cat[s]
    hit = [v for k, v in cat.items() if v["kind"] == "hero" and s in k]
    return hit[0] if len(hit) == 1 else None


def build():
    cat, value, objs = catalogue()
    con = sqlite3.connect(f"file:{ROOT / 'matches.db'}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    games = {r["gid"]: r for r in con.execute("SELECT * FROM games")}
    avail = {r["gid"] for r in con.execute("SELECT gid FROM replay_avail WHERE status=302")}
    newest = {}                               # player id -> the newest name seen, for games whose link has no name
    for r in sorted(games.values(), key=lambda r: r["played"]):
        newest[r["p1"]], newest[r["p2"]] = r["p1_name"], r["p2_name"]
    con.close()
    own = {t.strip() for t in re.split(r"[\s,;]+", os.environ.get("NEVER_LINK_IDS", "")) if t.strip()}
    units, ui, gi, rows, fights, missing, downloads = [], {}, {}, [], [], Counter(), {}

    def unit(name):
        o = find(cat, name)
        if not o:
            missing[name] += 1
            return None
        if o["key"] not in ui:
            ui[o["key"]] = len(units)
            v = value.get(o["key"]) or HERO_VALUE.get(name) or (220 if o["kind"] == "hero" else 0)
            units.append([o["key"], o["kind"], o["name"], v])
        return ui[o["key"]]

    with gzip.open(ROOT / "analysis/cache/fights.jsonl.gz", "rt", encoding="utf-8") as fh:
        next(fh)
        for line in fh:
            f = json.loads(line)
            g = games.get(f["gid"])
            if not g or f["gid"] not in objs["replay"]:
                missing["game not held"] += 1
                continue
            side = {s["sid"]: s for s in f["sides"]}
            if set(side) != {g["p1"], g["p2"]}:
                missing["sides do not match the game"] += 1
                continue
            if f["gid"] not in gi:
                gi[f["gid"]] = len(rows)
                o = objs["replay"][f["gid"]]
                names = [k for kind, k in o["links"] if kind == "player"]
                if len(names) != 2:
                    names = [newest[g["p1"]], newest[g["p2"]]]
                names = [hidden if n in HIDE else n for n in names]
                mp = next((k for kind, k in o["links"] if kind == "map"), None)
                rows.append([f["gid"], g["played"], mp, g["p1_fac"], g["p2_fac"],
                             *names, 0 if g["p1_won"] else 1])
                if f["gid"] in avail:
                    downloads[f["gid"]] = next((p for p in (g["p2"], g["p1"]) if p not in own), None)
            armies = []
            for pid in (g["p1"], g["p2"]):
                c = Counter()
                for n, k in sorted(side[pid]["names"].items(), key=lambda x: x[0] in SAME_HERO):
                    u = unit(n)
                    if u is not None:
                        c[u] = max(c[u], 1) if n in SAME_HERO else c[u] + k
                armies.append([x for u, k in sorted(c.items()) for x in (u, k)])
            a, b = side[g["p1"]], side[g["p2"]]
            fights.append([gi[f["gid"]], round(f["t_start"]), round(f["t_end"]), armies[0], armies[1],
                           round(a["army_cost"]), round(b["army_cost"]), round(a["cost_lost"]), round(b["cost_lost"])])
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "notes": ["A fight is a run of deaths close together in time and place, with 150+ resources of army on both sides.",
                     "Armies are the units near the fight, dead or alive. Lost is hexite plus flux.",
                     "playzerospace keeps a replay for about 11 days. Ours stay watchable here."],
           "rule": {"bodies": MIN_BODIES, "share": MIN_SHARE, "big": BIG, "merge_s": MERGE_S, "download_days": DOWNLOAD_DAYS}, "words": SEARCH,
           "units": units, "games": rows, "fights": fights}
    text = json.dumps(out, separators=(",", ":"), ensure_ascii=False)
    tmp = D / "clashes.json.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, D / "clashes.json")
    highlights(out, {g: r["played"] for g, r in games.items()})
    PRIVATE.mkdir(exist_ok=True)
    (PRIVATE / "downloads.json").write_text(json.dumps({k: v for k, v in downloads.items() if v}), encoding="utf-8")
    print(json.dumps({"games": len(rows), "fights": len(fights), "units": len(units), "held by the game's site": len(downloads),
                      "kb": len(text.encode()) // 1024, "gz_kb": len(gzip.compress(text.encode())) // 1024,
                      "missing": dict(missing)}, ensure_ascii=False))
    return out


def highlights(out, played, keep=10):
    """The home page's fights: big on both sides, even, bloody, lately, well-rated. One a game, three a player, never the same two players twice."""
    try:
        mmr = {g["gid"]: g.get("mmr") for g in json.loads((HERE.parent / "public/games.json").read_text(encoding="utf-8"))["games"]}
    except (OSError, ValueError, KeyError):
        mmr = {}
    joined = []                               # fights under ten seconds apart are one, up to fifty seconds long
    for f in sorted(out["fights"], key=lambda f: (f[0], f[1])):
        p = joined[-1] if joined else None
        if p and p[0] == f[0] and f[1] - p[2] <= 10 and max(p[2], f[2]) - p[1] <= 50:
            big = max(p, f, key=lambda x: x[5] + x[6])
            joined[-1] = [p[0], p[1], max(p[2], f[2]), big[3], big[4], big[5], big[6], p[7] + f[7], p[8] + f[8]]
        else:
            joined.append(list(f))
    now, best = datetime.now(timezone.utc), {}
    for g, t0, t1, a, b, va, vb, la, lb in joined:
        gid = out["games"][g][0]
        days = (now - datetime.fromisoformat(played[gid])).total_seconds() / 86400
        if days > 12 or min(va, vb) < 700 or min(la, lb) < 250 or t1 - t0 < 6:
            continue
        sc = (la + lb) ** .8 * (min(va, vb) / max(va, vb)) ** .6 * .5 ** (days / 3) * max(.5, (mmr.get(gid) or 1300) / 1600) ** 1.5
        if sc > best.get(g, (0,))[0]:
            best[g] = (sc, t0, t1, a, b, la, lb)
    pick, seen, pairs = [], Counter(), set()
    for g, (sc, t0, t1, a, b, la, lb) in sorted(best.items(), key=lambda x: -x[1][0]):
        gid, _, _, _, _, p1, p2, _ = out["games"][g]
        t1 = min(t1, t0 + 45)                 # a long one is shown from its start
        if seen[p1] >= 3 or seen[p2] >= 3 or frozenset((p1, p2)) in pairs:
            continue
        seen[p1] += 1
        seen[p2] += 1
        pairs.add(frozenset((p1, p2)))
        # the two units each side brought the most value of
        top = [[[out["units"][u][0], k] for u, k in sorted(zip(x[::2], x[1::2]), key=lambda q: -q[1] * out["units"][q[0]][3])[:2]] for x in (a, b)]
        pick.append({"gid": gid, "t0": t0, "t1": t1, "a": top[0], "b": top[1], "lost": [la, lb]})
        if len(pick) == keep:
            break
    tmp = D / "highlights.json.tmp"
    tmp.write_text(json.dumps({"updated": out["updated"], "clips": pick}, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, D / "highlights.json")


def search(data, left, right):
    """[(score, game row, moments)] with the most action first. left, right: unit keys. A moment is
    (value, t0, t1, left's side, left there, right there, lost by left's army, lost by right's army)."""
    idx = {u[0]: i for i, u in enumerate(data["units"])}
    L, R, rule, val = idx[left], idx[right], data["rule"], [u[3] for u in data["units"]]
    need = [1 if v >= rule["big"] else rule["bodies"] for v in val]
    hit = {}
    for g, t0, t1, a, b, va, vb, la, lb in data["fights"]:
        for s, (x, y, vx, vy, lx, ly) in enumerate(((a, b, va, vb, la, lb), (b, a, vb, va, lb, la))):
            if left == right and s:
                continue
            nx, ny = dict(zip(x[::2], x[1::2])).get(L, 0), dict(zip(y[::2], y[1::2])).get(R, 0)
            wx, wy = nx * val[L], ny * val[R]
            if nx < need[L] or ny < need[R] or wx < rule["share"] * vx or wy < rule["share"] * vy:
                continue
            hit.setdefault(g, []).append((min(wx, wy), t0, t1, s, nx, ny, lx, ly))
    out = []
    for g, ms in hit.items():
        keep = []                             # moments MERGE_S apart join up: longest span, biggest clash, losses added
        for m in sorted(ms, key=lambda m: m[1]):
            p = keep[-1] if keep else None
            if p and m[3] == p[3] and m[1] - p[2] <= rule["merge_s"]:
                top = max(p, m, key=lambda x: x[0])
                keep[-1] = (top[0], p[1], max(p[2], m[2]), p[3], top[4], top[5], p[6] + m[6], p[7] + m[7])
            else:
                keep.append(m)
        out.append((sum(m[0] for m in keep), data["games"][g], sorted(keep, reverse=True)))
    return sorted(out, key=lambda r: -r[0])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    d = build()
    if len(sys.argv) > 2:
        l, r = (SEARCH.get(w, w) for w in sys.argv[1:3])
        res = search(d, l, r)
        print(len(res), "replays;", sum(len(x[2]) for x in res), "fights")
        for sc, g, ms in res[:8]:
            print(sc, g, [(f"{m[1] // 60}:{m[1] % 60:02d}", f"{m[4]}v{m[5]}", f"lost {m[6]}/{m[7]}") for m in ms[:3]])
