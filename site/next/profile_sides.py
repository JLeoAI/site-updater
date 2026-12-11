"""Every habit of every side of every ranked 1v1 game since ECON_FROM, for build_profiles.py. Nothing is decoded here that a cache
already holds: the scoreboard timelines come from matches.db, the replay habits from the analysis caches and cache/replays.json.gz.

sides(con, games) -> one dict per side: gid pid opid race orace won played len map mmr ommr, m {habit: value}, at {habit: second to
watch}, lead {180: x, 300: x} (resources gathered plus army, own less theirs, at 3:00 and 5:00).

A moment ("first base by") is only read from games that lasted to CAP, where not reached counts as CAP: otherwise games that ended early
would make the slow ones vanish. Fight habits are means over the side's fights of a game, so one game is one value.
"""
import bisect
import gzip
import json
import math
import re
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from statistics import mean, median

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
NEXT = next(p for p in (HERE, *HERE.parents) if (p / "build_data.py").exists())
sys.path.insert(0, str(NEXT))
import build_data as B   # noqa: E402

ROOT = NEXT.parents[1]
AC = ROOT / "analysis" / "cache"
KEEP = HERE if "_work" in HERE.parts else NEXT / "cache"      # what is kept between runs
HANDS = [KEEP / "profile_hands.jsonl", ROOT / "analysis" / "slow" / "hands.jsonl"]
READS = ("fight_factors_games.json.gz", "raids_micro_games.json.gz", "hero_kills_games.jsonl.gz", "economy_replays.json.gz", "timings_v2.json.gz")
BOTS = {"Jungle", "Jungle AI", "Relaxed A.I.", "PLAYER", ""}
ONE_BASE, TWO_BASES = 448, 784
NOT_LEGION = ("Grell", "Protectorate", "Xol")      # the scoreboard's army value misses Legion infantry

# key: (group, label, kind, lead held equal from, races or None, source, what is counted)
# kind: t = moment, n = number, p = percent. lead: None (nothing held), 180/300/480 the checkpoint whose lead is held equal, "quiet" the lead at 3:00
# in games with no big fight before 5:00, "fight" the fight itself (armies there and whole armies held equal), "rest" what came after its first 6 s, False never called good or bad (a size is the lead itself; a first big loss is a result)
# more words than the label needs are in what: it is the hover text
H = {
    "nat": ("Economy", "Second base mining", "t", None, None, "g", "first time hexite income passes one base's 448 a minute"),
    "third": ("Economy", "Third base mining", "t", 300, None, "g", "first time hexite income passes two bases' 784 a minute"),
    "inc5": ("Economy", "Hexite a minute at 5:00", "n", 300, None, "g", ""),
    "inc8": ("Economy", "Hexite a minute at 8:00", "n", 480, None, "g", ""),
    "flux5": ("Economy", "Flux a minute at 5:00", "n", 300, None, "g", ""),
    "flux8": ("Economy", "Flux a minute at 8:00", "n", 480, None, "g", ""),
    "bank5": ("Economy", "Unspent hexite, 2:00 to 5:00", "n", 300, None, "g", "average held"),
    "bank8": ("Economy", "Unspent hexite, 5:00 to 8:00", "n", 480, None, "g", "average held"),
    "fbank5": ("Economy", "Unspent flux, 2:00 to 5:00", "n", 300, None, "g", "average held"),
    "fbank8": ("Economy", "Unspent flux, 5:00 to 8:00", "n", 480, None, "g", "average held"),
    "fharv5": ("Economy", "Flux harvesters made by 5:00", "n", 300, None, "r", ""),
    "sup5": ("Army", "Supply at 5:00", "n", "quiet", None, "g", "army and workers"),
    "sup8": ("Army", "Supply at 8:00", "n", False, None, "g", "army and workers"),
    "army5": ("Army", "Money in army at 5:00", "p", "quiet", NOT_LEGION, "g", "army value as a share of hexite gathered"),
    "army8": ("Army", "Money in army at 8:00", "p", False, NOT_LEGION, "g", "army value as a share of hexite gathered"),
    "armyv5": ("Army", "Army alive at 5:00", "n", "quiet", ("Legion",), "r", "price of every army unit alive"),
    "armyv8": ("Army", "Army alive at 8:00", "n", False, ("Legion",), "r", "price of every army unit alive"),
    "tow5": ("Army", "Towers held at 5:00", "n", 300, None, "g", ""),
    "tow8": ("Army", "Towers held at 8:00", "n", 480, None, "g", ""),
    "ffight": ("Fights", "First heavy army loss", "t", False, None, "g", "army loses a quarter of its hit points, 300 or more, in 30 s"),
    "ratio": ("Fights", "Army against theirs when a fight starts", "x", False, NOT_LEGION, "g", "own army value over theirs, middle of the big fights from 5:00 to 12:00; not against Legion"),
    "fbring": ("Fights", "Army brought to fights", "p", False, None, "r", "share of the whole army there 5 s after contact, fights from 5:00 to 10:00"),
    "fconc": ("Fights", "Arrives together", "p", False, None, "r", "share of the fighting army there 5 s after contact, fights from 5:00 to 10:00"),
    "farc": ("Fights", "Width of the surround", "deg", "fight", None, "r", "degrees around the enemy army at contact, fights from 5:00 to 10:00"),
    "feven": ("Fights", "Even fights won", "p", 300, None, "r", "fights from 5:00 to 10:00 with armies there within a quarter of each other and whole armies within a third: killed more than lost"),
    "fprod": ("Fights", "Army made while fighting", "n", 300, None, "r", "price of army units made in the first 15 s, fights from 5:00 to 10:00"),
    "lost8": ("Harass and defense", "Extractors lost by 8:00, army not behind", "n", 180, None, "g", "lasting drops in income while own army has three quarters of their hit points or more"),
    "killed8": ("Harass and defense", "Extractors killed by 8:00, army not ahead", "n", 180, None, "g", "lasting drops in their income while own army has under four thirds of their hit points"),
    "raids10": ("Harass and defense", "Raids before 10:00", "n", 300, None, "r", "attacks near their base with their army away"),
    "raidwk10": ("Harass and defense", "Workers killed by raids before 10:00", "n", 300, None, "r", ""),
    "raidlost10": ("Harass and defense", "Workers lost to raids before 10:00, army not behind", "n", 300, None, "r", "while own army is worth three quarters of theirs or more"),
    "harvd8": ("Harass and defense", "Flux harvesters lost by 8:00, army not behind", "n", 180, None, "r", "while own army is worth three quarters of theirs or more"),
    "hdeath10": ("Heroes and abilities", "Hero deaths before 10:00", "n", 180, None, "r", ""),
    "fhero": ("Heroes and abilities", "Hero there when a fight starts", "p", False, None, "r", "fights from 5:00 to 10:00"),
    "lvl5": ("Heroes and abilities", "Level at 5:00", "n1", 300, None, "g", ""),
    "lvl8": ("Heroes and abilities", "Level at 8:00", "n1", 480, None, "g", ""),
    "abil": ("Heroes and abilities", "Abilities used a minute", "n1", None, None, "r", "after 2:00"),
    "up1": ("Upgrades", "First upgrade finished", "t", 180, None, "r", ""),
    "ups8": ("Upgrades", "Upgrades finished by 8:00", "n1", 480, None, "r", ""),
    "t2": ("Units", "First tier 2 unit", "t", 300, None, "r", "own race's units"),
    "kinds8": ("Units", "Kinds of army unit made by 8:00", "n1", 480, None, "r", ""),
    "merc": ("Units", "Army money in mercenaries", "p", False, None, "r", ""),
    "cpm": ("Hands", "Commands a minute", "n", None, None, "r", "clicks on groups, after 2:00"),
    "dec": ("Hands", "Army decisions a minute", "n", None, None, "r", "army commands 1 s or 1,000 range apart, after 2:00"),
    "jump": ("Hands", "Camera jumps a minute", "n1", None, None, "r", "after 2:00"),
    "ld": ("Hands", "Looking to acting", "s", None, None, "r", "seconds from a camera jump to the first command, middle"),
    "sel": ("Hands", "Units per army command", "n1", None, None, "r", "after 2:00"),
    "fgrp": ("Hands", "Group orders in a fight's first 6 s", "n1", False, None, "r", "fights from 5:00 to 10:00"),
    "fstut": ("Hands", "Move-then-attack orders a unit", "n2", "rest", None, "r", "first 6 s of fights from 5:00 to 10:00"),
    "ffocus": ("Hands", "Damage that finishes a unit", "p", "rest", None, "r", "share of damage dealt in a fight's first 6 s to units dead by then"),
}
CAP = {"nat": 330, "third": 720, "ffight": 480, "up1": 480, "t2": 600}
AT = {"inc5": 290, "inc8": 470, "flux5": 290, "flux8": 470, "bank5": 180, "bank8": 400, "fbank5": 180, "fbank8": 400, "fharv5": 290, "sup5": 290, "sup8": 470,
      "army5": 290, "army8": 470, "armyv5": 290, "armyv8": 470, "tow5": 290, "tow8": 470, "lvl5": 290, "lvl8": 470, "ups8": 470, "kinds8": 470, "merc": 470}


# ---------------------------------------------------------------- ratings
def _iso(d):
    for f, k in (("%Y-%m-%d", 10), ("%d %b %Y", 11)):
        try:
            return datetime.strptime(d[:k].strip(), f).date().isoformat()
        except ValueError:
            pass


class Ratings:
    """A player's rating nearest the day, within 14 days, from every ladder reading held."""
    def __init__(self, con):
        h = defaultdict(list)
        for q in ("SELECT day,pid,mmr FROM ladder_daily", "SELECT snap,pid,mmr FROM ladder", "SELECT at,pid,mmr FROM live_ladder", "SELECT at,pid,mmr FROM activity"):
            for d, p, m in con.execute(q + " WHERE mmr IS NOT NULL"):
                d = _iso(d or "")
                if d:
                    h[p].append((d, m))
        self.h = {p: sorted(v) for p, v in h.items()}

    def near(self, pid, day, days=14):
        v = self.h.get(pid)
        if not v:
            return None
        i = bisect.bisect_left(v, (day, -1))
        D = date.fromisoformat
        best = min((v[j] for j in (i - 1, i) if 0 <= j < len(v)), key=lambda x: abs((D(x[0]) - D(day)).days))
        return best[1] if abs((D(best[0]) - D(day)).days) <= days else None


# ---------------------------------------------------------------- the scoreboard timeline
def at(tl, ts, t, key):
    if not tl or tl[-1]["Time"] < t - 7:
        return None
    return tl[max(bisect.bisect_right(ts, t) - 1, 0)][key]


def over(tl, a, b, key):
    """The average of a reading between two times; None where the game did not last."""
    if not tl or tl[-1]["Time"] < b - 7:
        return None
    xs = [r[key] for r in tl if a <= r["Time"] <= b]
    return mean(xs) if xs else None


def big_fights(tl):
    out, last, k = [], -99, 0
    for i, a in enumerate(tl):
        k = max(k, i)
        while k < len(tl) and tl[k]["Time"] < a["Time"] + 30:
            k += 1
        if k == len(tl):
            break
        lost = a["ArmyVitals"] - tl[k]["ArmyVitals"]
        if lost >= 300 and lost >= .25 * a["ArmyVitals"] and a["Time"] - last > 40:
            out.append(a["Time"])
            last = a["Time"]
    return out


def drops(tl, race):
    """Extractors lost, from income steps that did not come back: [(t, count)]."""
    unit, out = (84 if race == "Xol" else 60), []
    for i in range(1, len(tl)):
        a, b, t = tl[i - 1]["ScrapIncome"], tl[i]["ScrapIncome"], tl[i]["Time"]
        if b >= a or t >= 600 or a - b < 28 or any(r["ScrapIncome"] >= a for r in tl[i + 1:i + 4] if r["Time"] <= t + 15):
            continue
        out.append((t, max(1, round((a - b) / unit))))
    return out


def series(d, n1, n2):
    """The two players' timelines and scoreboard rows, by the names the scoreboard uses."""
    rows = defaultdict(list)
    for r in d.get("Rows") or []:
        rows[re.sub(r" \[T\d+\]$", "", r["Series"])].append(r)
    hum = [s for s in d.get("Score") or [] if not s.get("Bot") and s["Name"] not in BOTS]
    sc = {s["Name"]: s for s in hum}
    if len(hum) == 2:
        for a, b in ((n1, n2), (n2, n1)):
            if a not in sc and b in sc:
                sc[a] = next(h for h in hum if h["Name"] != b)
    ser = {}
    for a in (n1, n2):
        nm = sc[a]["Name"] if a in sc else a
        ser[a] = rows.get(nm) or next((v for k, v in rows.items() if a.startswith(k) or k.startswith(a)), None)
    if len(rows) == 2:
        for a, b in ((n1, n2), (n2, n1)):
            if ser[a] is None and ser[b] is not None:
                ser[a] = next(v for v in rows.values() if v is not ser[b])
    if not ser[n1] or not ser[n2] or ser[n1] is ser[n2]:
        return None
    return {n: (sorted(ser[n], key=lambda r: r["Time"]), sc.get(n)) for n in (n1, n2)}


def graph_habits(tl, ot, race, orace, length):
    ts, ots = [r["Time"] for r in tl], [r["Time"] for r in ot]
    m, w = {}, {}

    def moment(k, t):
        if length >= CAP[k]:
            m[k] = min(t, CAP[k]) if t is not None else CAP[k]
            w[k] = m[k]
    moment("nat", next((r["Time"] for r in tl if r["ScrapIncome"] > ONE_BASE), None))
    moment("third", next((r["Time"] for r in tl if r["ScrapIncome"] > TWO_BASES), None))
    for T, k in ((300, "5"), (480, "8")):
        m["inc" + k], m["flux" + k], m["sup" + k] = (at(tl, ts, T, x) for x in ("ScrapIncome", "FluxIncome", "Supply"))
        m["tow" + k], m["lvl" + k] = at(tl, ts, T, "XPTowers"), at(tl, ts, T, "XPGathered")
        g, a = at(tl, ts, T, "ResourcesGathered"), at(tl, ts, T, "ArmyValue")
        if g and a is not None and race in NOT_LEGION:
            m["army" + k] = 100 * a / g
        lo, hi = (120, 300) if k == "5" else (300, 480)
        m["bank" + k], m["fbank" + k] = over(tl, lo, hi, "ResourcesBanked"), over(tl, lo, hi, "FluxBanked")
    fs = big_fights(tl)
    moment("ffight", fs[0] if fs else None)
    if race in NOT_LEGION and orace in NOT_LEGION:
        rr = [(at(tl, ts, t, "ArmyValue"), at(ot, ots, t, "ArmyValue"), t) for t in fs if 300 <= t < 720]
        rr = [(a / b, t) for a, b, t in rr if a and b]
        if rr:
            m["ratio"], w["ratio"] = median(x for x, _ in rr), min(rr)[1]
    if length >= 480:
        def size(t):
            a, b = at(tl, ts, max(0, t - 15), "ArmyVitals"), at(ot, ots, max(0, t - 15), "ArmyVitals")
            return None if a is None or b is None else (a + 1) / (b + 1)
        d = [x for x in drops(tl, race) if x[0] < 480 and (size(x[0]) or 0) >= .75]
        k = [x for x in drops(ot, orace) if x[0] < 480 and (size(x[0]) or 9) <= 1.33]
        m["lost8"], m["killed8"] = sum(c for _, c in d), sum(c for _, c in k)
        if d:
            w["lost8"] = max(d, key=lambda x: x[1])[0] - 12
    lead = {}
    for T in (180, 300, 480):
        v = [at(x, y, T, "ResourcesGathered") for x, y in ((tl, ts), (ot, ots))] + [at(x, y, T, "ArmyValue") for x, y in ((tl, ts), (ot, ots))]
        if None not in v:
            lead[T] = v[0] - v[1] + v[2] - v[3]
    return m, w, lead, fs[0] if fs else 1e9


# ---------------------------------------------------------------- replay habits, from the caches
def load_gz(p):
    p = Path(p)
    if not p.exists():
        return {}
    with gzip.open(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def replay_habits(R, F, pid_of):
    """(gid, pid) -> (habits, moments), and one row a fight side. R: build_data's replay pass; pid_of[gid] -> (p1, p2)."""
    M, W, FIGHTS = defaultdict(dict), defaultdict(dict), []
    heroes = set(B.HEROES)
    for gid, r in R.items():
        if gid not in pid_of:
            continue
        for i, s in enumerate(r["sides"]):
            k = (gid, pid_of[gid][i])
            m, w = M[k], W[k]
            for T, n in ((300, "5"), (480, "8")):
                v = s["army"][T // 30]
                if v is not None:
                    m["armyv" + n] = v
            if r["len"] >= CAP["up1"]:
                t = min(s["res"].values(), default=CAP["up1"])
                m["up1"] = w["up1"] = min(t, CAP["up1"])
            if r["len"] >= 480:
                m["ups8"] = sum(t <= 480 for t in s["res"].values())
                early = [c for c, t in s["first"].items() if t <= 480 and c in B.ARMY]
                m["kinds8"] = len(early)
                tot = sum(n * F.price[c] for c, n in s["spawn"].items() if c in B.ARMY and c not in B.COPIES)
                mer = sum(n * F.price[c] for c, n in s["spawn"].items() if c in B.ARMY and c not in B.COPIES and F.race(c)[1])
                if tot:
                    m["merc"] = 100 * mer / tot

    def behind(gid, pid, t):
        """Own army worth under three quarters of theirs just before t, from the replay's own army line."""
        i = pid_of[gid].index(pid)
        a, b = (R[gid]["sides"][j]["army"][min(40, int(t // 30))] for j in (i, 1 - i))
        return a is None or b is None or a < .75 * b
    sid = {}
    for v in load_gz(AC / "fight_factors_games.json.gz").values():
        r = v.get("rec")
        if not r or r["gid"] not in pid_of:
            continue
        sid[r["gid"]] = who = {p["name"]: p["sid"] for p in r["players"]}
        acc = defaultdict(lambda: defaultdict(list))
        for f in r["fights"]:
            if not 300 <= f["tc"] < 600 or len(f["s"]) != 2:
                continue
            a, b = f["s"]
            for p, o in ((a, b), (b, a)):
                s, q, A = f["s"][p], f["s"][o], acc[p]
                t = f["tc"] - 6
                row, put = {}, lambda h, x: (A[h].append((x, t)), row.__setitem__(h, x))   # noqa: B023
                if s.get("tot"):
                    put("fbring", 100 * min(1, s["at"] / s["tot"]))
                if s.get("conc") is not None:
                    put("fconc", 100 * s["conc"])
                if s.get("arc") is not None and s["arc"] >= 0:
                    put("farc", s["arc"])
                put("fprod", s["prod15"])
                put("fhero", 100 * s["hero_here"])
                ok = s.get("ok6") or {}
                put("fgrp", ok.get("grp", 0))
                put("fstut", ok.get("stut", 0) / max(1, s["n"]))
                if q.get("kill6") is not None:
                    put("ffocus", 100 * q["kill6"])
                if .8 <= s["v"] / max(1, q["v"]) <= 1.25 and .75 <= (s["tot"] or 1) / (q["tot"] or 1) <= 4 / 3 and s["lost"] + s["wv"] != q["lost"] + q["wv"]:
                    put("feven", 100 * (q["lost"] + q["wv"] > s["lost"] + s["wv"]))
                a1, b1, a2, b2 = s["lost"] + s["wv"], q["lost"] + q["wv"], s["lost"] + s["wv"] - s["e6"], q["lost"] + q["wv"] - q["e6"]
                FIGHTS.append(dict(gid=r["gid"], pid=who.get(p), row=row, won=None if a1 == b1 else int(b1 > a1), rest=None if a2 == b2 else int(b2 > a2),
                                   size=[math.log(s["v"] / q["v"]), math.log(max(100, s["tot"] or 0) / max(100, q["tot"] or 0))]))
        for p, A in acc.items():
            k = (r["gid"], who.get(p))
            for h, xs in A.items():
                M[k][h] = mean(x for x, _ in xs)
                W[k][h] = min(xs)[1]
    # ---- raids
    for v in load_gz(AC / "raids_micro_games.json.gz").values():
        if not isinstance(v, dict) or not v.get("players") or v["gid"] not in pid_of or v["gid"] not in R or (v.get("length") or 0) < 600:
            continue
        who = {p["name"]: p["sid"] for p in v["players"]}
        if len(who) != 2:
            continue
        for p in who:
            o = next(x for x in who if x != p)
            mine, theirs = ([r for r in v["raids"] if r["p"] == x and r["t0"] < 600] for x in (p, o))
            k = (v["gid"], who[p])
            M[k].update(raids10=len(mine), raidwk10=sum(r["wk"] or 0 for r in mine), raidlost10=sum(r["wk"] for r in theirs if r["wk"] and not behind(v["gid"], who[p], r["t0"])))
            hit = [r for r in theirs if r["wk"] and not behind(v["gid"], who[p], r["t0"])]
            if hit:
                W[k]["raidlost10"] = max(hit, key=lambda r: r["wk"])["t0"] - 6
    hk = AC / "hero_kills_games.jsonl.gz"
    if hk.exists():
        with gzip.open(hk, "rt", encoding="utf-8") as f:
            for line in f:
                r = json.loads(line).get("rec")
                if not r or r["gid"] not in sid or (r.get("length") or 0) < 600:
                    continue
                for i, name in enumerate(r["players"]):
                    k = (r["gid"], sid[r["gid"]].get(name))
                    dead = sorted(e["ts"] for e in r["eps"] if e.get("died") and e["s"] == i and e["ta"] < 600)
                    M[k]["hdeath10"] = len(dead)
                    if dead:
                        W[k]["hdeath10"] = dead[0] - 5
    for v in load_gz(AC / "economy_replays.json.gz").values():
        r = v.get("rec")
        if not r or r["gid"] not in pid_of or r["gid"] not in R or r["length"] < 480:
            continue
        for p in r["players"]:
            d, k = r["data"].get(p["name"]) or {}, (r["gid"], p["sid"])
            dd = sorted(t for t in d.get("harv_d", []) if t < 480 and not behind(r["gid"], p["sid"], t))
            M[k]["harvd8"] = len(dd)
            if dd:
                W[k]["harvd8"] = dd[0] - 6
    tm = load_gz(AC / "timings_v2.json.gz")
    for gid, ss in tm.items():
        if not isinstance(ss, list) or gid not in sid or gid not in R:
            continue
        for s in ss:
            k = (gid, sid[gid].get(s["N"]))
            if R[gid]["len"] >= 300:
                M[k]["fharv5"] = sum(t <= 300 for t in s["hv"])
            if R[gid]["len"] >= CAP["t2"]:
                M[k]["t2"] = W[k]["t2"] = min(s["t2"] if s["t2"] is not None else CAP["t2"], CAP["t2"])
    seen = set()
    for p in HANDS:
        if not p.exists():
            continue
        for line in p.open(encoding="utf-8"):
            r = json.loads(line)
            if r.get("err") or r["gid"] not in pid_of or r["gid"] in seen or r["L"] < 300:
                continue
            seen.add(r["gid"])
            for s in r["sides"]:
                k = (r["gid"], s["sid"])
                for a in ("cpm", "dec", "jump", "ld", "sel", "abil"):
                    if s.get(a) is not None:
                        M[k][a] = s[a]
    return M, W, FIGHTS


# ---------------------------------------------------------------- one row a side
def sides(con, games, R, F, rate):
    pid_of = {g["gid"]: (g["p1"], g["p2"]) for g in games}
    M, W, FIGHTS = replay_habits(R, F, pid_of)
    gi = {g["gid"]: g for g in games}
    out, score = [], {}
    q = "SELECT gid,data FROM graphs WHERE gid IN (SELECT gid FROM games WHERE played>=?)"
    tls = {}
    for gid, data in con.execute(q, (B.ECON_FROM,)):
        g = gi.get(gid)
        if not g or g["p1_name"] == g["p2_name"]:
            continue
        x = series(json.loads(data), g["p1_name"], g["p2_name"])
        if not x:
            continue
        a, b = x[g["p1_name"]], x[g["p2_name"]]
        tls[gid] = [graph_habits(a[0], b[0], g["p1_fac"], g["p2_fac"], g["length_s"]), graph_habits(b[0], a[0], g["p2_fac"], g["p1_fac"], g["length_s"])]
        score[gid] = [a[1], b[1]]
    for g in games:
        for i in (0, 1):
            p, o = (g["p1"], g["p2"]) if i == 0 else (g["p2"], g["p1"])
            race, orace = (g["p1_fac"], g["p2_fac"]) if i == 0 else (g["p2_fac"], g["p1_fac"])
            m, w, lead, quiet = {}, {}, {}, False
            if g["length_s"] >= 180:
                k = (g["gid"], p)
                m, w = dict(M.get(k, {})), dict(W.get(k, {}))
                if g["gid"] in tls:
                    a, b, lead, ff = tls[g["gid"]][i]
                    quiet = min(ff, tls[g["gid"]][1 - i][3]) >= 300
                    m.update(a)
                    w.update(b)
            m = {h: v for h, v in m.items() if v is not None and h in H and (H[h][4] is None or race in H[h][4])}
            day = g["played"][:10]
            out.append(dict(gid=g["gid"], i=i, pid=p, opid=o, race=race, orace=orace, won=int((i == 0) == bool(g["p1_won"])), played=g["played"], len=g["length_s"], map=g["map"],
                            mmr=rate.near(p, day), ommr=rate.near(o, day), m=m, at={**{h: t for h, t in AT.items() if h in m}, **w}, lead=lead, quiet=quiet,
                            score=(score.get(g["gid"]) or [None, None])[i], rep=g["gid"] in R))
    return out, FIGHTS
