"""A profile for every player: what they do, race by race, against players of their race near their rating.

  python -I build_profiles.py [--force]
    -> d/profiles.json        every player: [address, race, games held, won of them (null under 10), 1 if a profile with peers, name if it differs]
       d/prof/<hash>.json     one player. The name is the FNV-1a hash of the page address (two players with one hash: the second is <hash>-2)
       d/prof/habits.json     what each habit is, and how it goes with winning in each race

Games since ECON_FROM. Nothing under 10 games is an average or a percentage. No player id is written: save() refuses them. Files are rewritten
only when what they say changes, and nothing at all is done when nothing it reads has changed. The sums: profile_stats.py, profile_sides.py.
"""
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import profile_hands   # noqa: E402
import profile_sides as PS   # noqa: E402
import profile_stats as ST   # noqa: E402
import build_advice   # noqa: E402
B = PS.B

MIN_N = ST.MIN_N
STATE = PS.KEEP / "profiles_state.json"
SEEN_BEFORE = 4                      # seconds a link opens before the moment
MOMENTS, OPEN_DEPTH = 3, 3


def sig(x, k=4):
    """A number at k significant figures: more would only be noise in the files."""
    if x is None or x == 0:
        return x
    v = round(x, k - 1 - math.floor(math.log10(abs(x))))
    return int(v) if v == int(v) else v


# ---------------------------------------------------------------- who is who
def people(con, games):
    """pid -> {key, name, race, w, n}: the top 500 as the Players page names them, then everyone else met, by their newest name."""
    P = {}
    src = next(p for p in (B.OUT / "players.json", PS.NEXT / "public" / "d" / "players.json") if p.exists())
    d = json.loads(src.read_text(encoding="utf-8"))
    at = {r["pos"]: r["pid"] for r in con.execute("SELECT pos,pid FROM ladder WHERE snap=?", (d["ladder_day"],))}
    used = set()
    for p in d["players"]:
        pid = at.get(p["day_pos"])
        if pid is not None:
            P[pid] = {"key": p["key"], "name": p["name"], "race": p["race"], "mmr": p["mmr"]}
            used.add(p["key"])
    rec = defaultdict(lambda: [0, 0])
    races, gids = defaultdict(Counter), defaultdict(list)
    for g in games:                               # newest first
        for pid, name, race, won in ((g["p1"], g["p1_name"], g["p1_fac"], bool(g["p1_won"])), (g["p2"], g["p2_name"], g["p2_fac"], not g["p1_won"])):
            rec[pid][0] += won
            rec[pid][1] += 1
            races[pid][race] += 1
            gids[pid].append(g["gid"])
            if pid not in P:
                name = B.shown(name)
                key, k = name, 2
                while key in used:
                    key, k = f"{name} ({k})", k + 1
                used.add(key)
                P[pid] = {"key": key, "name": name, "race": None, "mmr": None}
    for pid, p in P.items():
        p["race"] = p["race"] if p["race"] in B.RACES else (races[pid].most_common(1) or [("", 0)])[0][0]
        p["w"], p["n"] = rec[pid]
        p["gids"] = gids[pid]
    return {pid: p for pid, p in P.items() if p["name"] != B.HIDDEN}


# ---------------------------------------------------------------- everything the labels need
class World:
    """Every habit of every race, and each player's gaps and labels."""
    def __init__(self, S, FIGHTS, rate):
        self.S = S
        self.b, self.n_scale = ST.fit_scale(S)
        self.rating = ST.estimate(S, self.b, rate)
        for s in S:
            s["mmr_"], s["ommr_"] = s["mmr"] or self.rating[s["pid"]][0], s["ommr"] or self.rating[s["opid"]][0]
            s["exp"] = 1 / (1 + math.exp(-self.b * (s["mmr_"] - s["ommr_"])))
        side = {(s["gid"], s["pid"]): s for s in S}
        FR = defaultdict(list)
        for f in FIGHTS:
            s = side.get((f["gid"], f["pid"]))
            if s:
                f.update(orace=s["orace"], exp=s["exp"])
                FR[s["race"]].append(f)
        self.by_race = {r: [s for s in S if s["race"] == r] for r in ST.RACES}
        self.H = {r: {} for r in ST.RACES}
        for r in ST.RACES:
            for h, spec in PS.H.items():
                rows = [s for s in self.by_race[r] if h in s["m"]]
                if len(rows) >= 50:
                    self.H[r][h] = ST.Habit(h, rows, self.rating, spec[3], FR[r])
            keep = ST.bh({h: x.p for h, x in self.H[r].items()})
            for h, x in self.H[r].items():
                if x.dir and h not in keep:
                    x.dir, x.why = 0, "chance"

    def gaps(self, r, pid):
        G = {h: x.gap(pid, self.rating) for h, x in self.H[r].items()}
        G = {h: g for h, g in G.items() if g}
        for h in ST.bh({h: g["p"] for h, g in G.items()}) if G else ():
            d = self.H[r][h].dir * G[h]["gap"]
            G[h]["lab"] = "good" if d > 0 else "bad" if d < 0 else "diff"
        return G


# ---------------------------------------------------------------- one player, one race
def when(s, h):
    """The second to watch for a habit of a side: its own moment, else that game's first big fight."""
    t = s["at"].get(h)
    if t is None:
        t = min(s["at"].get("ffight", 240), 480)
    return max(0, min(int(t), int(s["len"]) - 10) - SEEN_BEFORE)


def habits(W, r, pid, P, open_):
    out = []
    G = W.gaps(r, pid)
    for h in PS.H:
        x = W.H[r].get(h)
        n = x.nn.get(pid, 0) if x else 0
        if not n:
            continue
        if n < MIN_N:
            out.append({"h": h, "n": n})
            continue
        ii = x.by[pid]
        me = sum(x.v[i] for i in ii) / n
        row = {"h": h, "n": n, "v": sig(me)}
        g = G.get(h)
        if g:
            shift = me - x.mean[pid]              # peers as they would be against this player's opponents

            def hold(v):
                return sig(min(x.hi, max(x.lo, v + shift)))
            ms = sorted(g["at"].values())
            rs = [W.rating[p][0] for p in g["peers"]]
            row.update(p=hold(g["peer_mean"]), q=[hold(ST.quant(ms, f)) for f in (.1, .25, .75, .9)], k=len(ms), kn=sum(x.nn[p] for p in g["peers"]),
                       kr=[round(min(rs)), round(max(rs))], d=sorted(hold(g["at"][p]) for p in g["peers"] if x.nn[p] >= MIN_N))
            if x.dir:
                row["dir"] = x.dir
            if "lab" in g:
                row["lab"] = g["lab"]
            if row.get("lab") == "bad":
                mine = sorted((x.rows[i] for i in ii if x.rows[i]["gid"] in open_), key=lambda s: s["played"], reverse=True)
                mine.sort(key=lambda s: x.dir * s["m"][h])
                worse = [s for s in mine if x.dir * (s["m"][h] - row["p"]) < 0]
                row["worst"] = [[s["gid"], when(s, h), sig(s["m"][h]), s["orace"], s["map"]] for s in worse[:MOMENTS]]
                # a game by one of the better half of the peers, nearest to what the best quarter of them do
                best = sorted((p for p in g["peers"] if p in P), key=lambda p: -x.dir * x.mean[p])[:max(1, len(ms) // 2)]
                aim = ST.quant(ms, .75 if x.dir > 0 else .25)
                not_again = {m[0] for m in row["worst"]}
                see = [s for p in best for s in (x.rows[i] for i in x.by[p])
                       if s["gid"] in open_ and s["gid"] not in not_again and s["opid"] != pid and x.dir * (s["m"][h] - g["peer_mean"]) > 0]
                if see:
                    s = min(see, key=lambda s: (abs(s["m"][h] - aim), s["gid"]))
                    row["see"] = [s["gid"], when(s, h), sig(s["m"][h]), P[s["pid"]]["key"]]
        out.append(row)
    return out


def near(W, pid, have):
    return ST.pick_peers(pid, W.rating, have)


def unit_tables(W, R, F):
    """race -> pid -> army money by unit over replays; race -> pid -> unit -> damage, price and games over scoreboards."""
    cls, clash = {}, set()
    for c in sorted(B.ARMY):
        if c in B.COPIES or not F.price.get(c) or not F.name(c):
            continue
        n = F.name(c)
        if n in cls and F.price[cls[n]] != F.price[c]:
            clash.add(n)
        cls.setdefault(n, c)
    mix, dmg = defaultdict(dict), defaultdict(dict)
    for s in W.S:
        if s["rep"] and s["len"] >= 180:
            tot = defaultdict(float)
            for c, n in R[s["gid"]]["sides"][s["i"]]["spawn"].items():
                if c in B.ARMY and c not in B.COPIES and F.price.get(c):
                    tot[F.key(c)] += n * F.price[c]
            if tot:
                a = mix[s["race"]].setdefault(s["pid"], {"n": 0, "u": defaultdict(float)})
                a["n"] += 1
                t = sum(tot.values())
                for k, v in tot.items():
                    a["u"][k] += v / t
        for u in (s["score"] or {}).get("Units") or ():
            c = cls.get(u["Name"])
            if c and u["Name"] not in clash and u["Created"] > 0:
                a = dmg[s["race"]].setdefault(s["pid"], {}).setdefault(F.key(c), [0.0, 0.0, 0])
                a[0] += u["Damage"]
                a[1] += u["Created"] * F.price[c]
                a[2] += 1
    return mix, dmg


def units_block(W, r, pid, mix, dmg):
    out = {}
    m = mix[r].get(pid)
    if m:
        out["mix_n"] = m["n"]
        if m["n"] >= MIN_N:
            ps = near(W, pid, [p for p, x in mix[r].items() if x["n"] >= ST.PEER_GAMES])
            ok = len(ps) >= ST.MIN_PEERS
            peer = defaultdict(float)
            for p in ps if ok else ():
                for k, v in mix[r][p]["u"].items():
                    peer[k] += v / mix[r][p]["n"] / len(ps)
            me = {k: v / m["n"] for k, v in m["u"].items()}
            ks = sorted(set(me) | set(peer), key=lambda k: (-max(me.get(k, 0), peer.get(k, 0)), k))
            out["mix"] = [[k, sig(100 * me.get(k, 0), 3), *([sig(100 * peer.get(k, 0), 3)] if ok else [])] for k in ks if max(me.get(k, 0), peer.get(k, 0)) >= .03][:10]
            if ok:
                out["mix_k"], out["mix_kn"] = len(ps), sum(mix[r][p]["n"] for p in ps)
    rows = []
    for k, (dm, pr, n) in dmg[r].get(pid, {}).items():
        if n < MIN_N:
            continue
        ps = near(W, pid, [p for p, x in dmg[r].items() if k in x and x[k][2] >= ST.PEER_GAMES])
        row = [k, sig(100 * dm / pr, 3), n]
        if len(ps) >= ST.MIN_PEERS:
            row += [sig(sum(100 * dmg[r][p][k][0] / dmg[r][p][k][1] for p in ps) / len(ps), 3), len(ps), sum(dmg[r][p][k][2] for p in ps)]
        rows.append(row)
    if rows:
        out["dmg"] = sorted(rows, key=lambda x: (-x[2], x[0]))[:10]
    return out


def record(ss, R, F):
    ss = sorted(ss, key=lambda s: s["played"], reverse=True)

    def by(f):
        c = defaultdict(lambda: [0, 0])
        for s in ss:
            k = f(s)
            c[k][0] += s["won"]
            c[k][1] += 1
        return c
    out = {"vs": {k: B.wn(*v) for k, v in sorted(by(lambda s: s["orace"]).items())},
           "maps": {k: B.wn(*v) for k, v in sorted(by(lambda s: s["map"]).items())}}
    ln = by(lambda s: next(b for b, lo, hi in B.BUCKETS if lo <= s["len"] < hi))
    out["len"] = [{"b": b, **B.wn(*ln[b])} for b, _, _ in B.BUCKETS if b in ln]
    op, got = defaultdict(list), 0
    for s in ss:
        if s["rep"]:
            st = B.opener_steps(R[s["gid"]]["sides"][s["i"]], F, Counter())[:OPEN_DEPTH]
            if len(st) == OPEN_DEPTH:
                op[tuple(c for c, _ in st)].append((st, s["won"]))
                got += 1
    top = sorted(op.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:4]
    # under 10 games there is no middle time either: the newest game's own
    out["op"] = [{"steps": [{"key": F.key(c), "name": F.name(c), **({"t": round(ST.quant(sorted(x[0][j][1] for x in v), .5))} if len(v) >= MIN_N else {})} for j, c in enumerate(k)],
                  **B.wn(sum(x[1] for x in v), len(v))} for k, v in top if len(v) >= 2]
    out["op_n"] = got
    return out


# ---------------------------------------------------------------- files
def put(name, obj, now):
    """Written only when it says something new."""
    p = B.OUT / name
    body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)[1:]
    try:
        if re.sub(r'^\{"updated":"[^"]*",', "", p.read_text(encoding="utf-8")) == body:
            return p.stat().st_size, 0
    except OSError:
        pass
    return B.save(name, obj, now, quiet=True), 1


def signature(con):
    h = hashlib.sha1()
    for q in ("SELECT count(*),max(played) FROM games", "SELECT count(*) FROM graphs", "SELECT count(*),max(day) FROM ladder_daily", "SELECT count(*),max(snap) FROM ladder"):
        h.update(repr(tuple(con.execute(q).fetchone())).encode())
    for p in [B.CACHE, *PS.HANDS, *(PS.AC / f for f in PS.READS), *sorted(Path(__file__).resolve().parent.glob("*profile*.py")), Path(B.__file__)]:
        if p.exists():
            h.update(f"{p.name}:{p.stat().st_size}:{int(p.stat().st_mtime)}".encode())
    h.update(repr(sorted(open_games())).encode())
    return h.hexdigest()


def open_games():
    """The games whose replay the site can open."""
    return {g["gid"] for g in json.loads((B.ROOT / "site/public/games.json").read_text(encoding="utf-8"))["games"]}


def load():
    con = sqlite3.connect(f"file:{B.DB}?mode=ro", uri=True, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    games = B.clock([dict(r) for r in con.execute("SELECT * FROM games ORDER BY played DESC,gid")])
    games = [g for g in games if g["p1_fac"] in B.RACES and g["p2_fac"] in B.RACES and (g["length_s"] or 0) >= B.MIN_LEN]
    for g in games:
        g["map"] = B.SHOWN.get(g["map"], g["map"])
    F = B.Files()
    R = {g: v["r"] for g, v in PS.load_gz(B.CACHE).items() if v["r"]}
    P = people(con, games)
    con.row_factory = None
    rate = PS.Ratings(con)
    S, FIGHTS = PS.sides(con, [g for g in games if g["played"] >= B.ECON_FROM], R, F, rate)
    con.close()
    return F, R, P, S, FIGHTS, rate


def profiles(F, R, P, W):
    open_ = open_games()
    mix, dmg = unit_tables(W, R, F)
    mine = defaultdict(lambda: defaultdict(list))
    for s in W.S:
        mine[s["pid"]][s["race"]].append(s)
    names = Counter(p["name"] for p in P.values())
    played = {r: Counter(s["pid"] for s in W.by_race[r]) for r in ST.RACES}
    for pid, p in sorted(P.items(), key=lambda kv: (kv[1]["key"], kv[0])):
        out = {"key": p["key"], "name": p["name"], "race": p["race"], "since": B.ECON_FROM, "n": sum(len(v) for v in mine[pid].values()), "races": {}}
        own = [g for g in p["gids"] if g in open_]
        out["recent"] = own[:10]
        if names[p["name"]] > 1:                  # a shared name: the page cannot tell whose replays are whose
            out["own"] = own
        if pid in W.rating:
            v, held = W.rating[pid]
            if held or out["n"] >= MIN_N:         # a rating worked out from under 10 games is no rating
                out["rating"] = round(v) if held else 10 * round(v / 10)
                if not held:
                    out["est"] = 1
        for r, ss in sorted(mine[pid].items(), key=lambda kv: (-len(kv[1]), kv[0])):
            x = B.wn(sum(s["won"] for s in ss), len(ss), reps=sum(s["rep"] for s in ss))
            ps = near(W, pid, [q for q, k in played[r].items() if k >= ST.PEER_GAMES])
            if len(ss) >= MIN_N and len(ps) >= ST.MIN_PEERS:
                rs = [W.rating[q][0] for q in ps]
                x["peers"] = {"k": len(ps), "from": round(min(rs)), "to": round(max(rs)), "est": sum(not W.rating[q][1] for q in ps)}
            x["habits"] = habits(W, r, pid, P, open_)
            x.update(units_block(W, r, pid, mix, dmg))
            x["rec"] = record(ss, R, F)
            out["races"][r] = x
        yield pid, out


def habit_file(W):
    out = {}
    for h, (group, label, kind, lead, _, src, words) in PS.H.items():
        x = {"g": group, "l": label, "k": kind, "src": src, "held": lead or 0}
        if h in PS.CAP:
            x["cap"] = PS.CAP[h]
        if words:
            x["w"] = words
        x["win"] = {r: [W.H[r][h].dir, W.H[r][h].n_link, W.H[r][h].k_link] for r in ST.RACES if h in W.H[r] and W.H[r][h].dir}
        out[h] = x
    return out


def main():
    t0 = time.time()
    now = datetime.now(timezone.utc)
    new = 0
    try:
        new = profile_hands.update()
    except Exception as e:                        # the rest of a profile does not wait for this
        print("hands not read:", repr(e)[:200])
    con = sqlite3.connect(f"file:{B.DB}?mode=ro", uri=True, timeout=60)
    sig_ = signature(con)
    con.close()
    try:
        old = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    if old.get("sig") == sig_ and (B.OUT / "profiles.json").exists() and "--force" not in sys.argv:
        print(f"nothing new, {time.time() - t0:.1f} s")
        build_advice.build(now=now, force=False)
        return
    F, R, P, S, FIGHTS, rate = load()
    W = World(S, FIGHTS, rate)
    (B.OUT / "prof").mkdir(parents=True, exist_ok=True)
    put("prof/habits.json", {"habits": habit_file(W)}, now)
    index, files, size, wrote, biggest = [], {"habits.json"}, 0, 0, 0
    lab, who = Counter(), Counter()
    for pid, o in profiles(F, R, P, W):
        f, k = B.name_hash(o["key"]), 2
        name = f"{f}.json"
        while name in files:                      # the page tries the next one when the file is not the player it asked for
            name, k = f"{f}-{k}.json", k + 1
        files.add(name)
        z, w = put("prof/" + name, o, now)
        size, wrote, biggest = size + z, wrote + w, max(biggest, z)
        for x in o["races"].values():
            for h in x["habits"]:
                if "lab" in h:
                    lab[h["lab"]] += 1
                    who[o["key"]] += h["lab"] != "diff"
        p = P[pid]
        index.append([p["key"], p["race"], p["n"], p["w"] if p["n"] >= MIN_N else None, int(any("peers" in x for x in o["races"].values())), *([p["name"]] if p["name"] != p["key"] else [])])
    index.sort(key=lambda x: (-x[2], x[0]))
    put("profiles.json", {"players": index}, now)
    gone = 0
    for p in (B.OUT / "prof").glob("*.json"):
        if p.name not in files:
            p.unlink()
            gone += 1
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sig": sig_}), encoding="utf-8")
    tmp.replace(STATE)
    print(f"{len(index)} players, {sum(x[4] for x in index)} with peers, labels {dict(lab)}, players with good or bad {sum(v > 0 for v in who.values())}; "
          f"{size:,} bytes, biggest {biggest:,}, {wrote} written, {gone} removed, {new} replays' hands, {time.time() - t0:.1f} s")
    build_advice.build(R=R, rate=rate, rating_map=W.rating, now=now, force="--force" in sys.argv)


if __name__ == "__main__":
    main()
