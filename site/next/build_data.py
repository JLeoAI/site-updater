"""Write every d/*.json file of the site (shapes: site/design/CONTRACT.md, spelled out in site/design/data-shapes.md).

Reads only: matches.db (read-only), replays/events, game_files/<build>, maps/maps.json, unit_stats.json (tier only) and
analysis/cache/counters_fights.json.gz (fight class counts only). Writes only next/public/d and next/cache.
Every field is chosen by allow-list; save() refuses a file that holds an id, a path, an email or an uploader field.
Names come from replay class names and slot codes, never from text, so client languages do not matter.

  python -I build_data.py               everything (slow replay pass cached by game under next/cache)
  python -I build_data.py --fast        skip reading new replays, use the cache as it is
"""
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))                  # python -I leaves the script's own folder out
import build_state as BS                       # noqa: E402  the game build the numbers are from

OUT = Path(os.environ.get("ZS_OUT") or HERE / "public" / "d")
CACHE = Path(os.environ.get("ZS_CACHE") or HERE / "cache" / "replays.json.gz")
EVENTS = ROOT / "replays" / "events"
DB = Path(os.environ.get("ZS_DB") or ROOT / "matches.db")
PORTRAITS = ROOT / "site" / "static_src" / "units"
FIGHTS = ROOT / "analysis" / "cache" / "counters_fights.json.gz"
RACES = ("Grell", "Legion", "Protectorate", "Xol")
PAIRS = [(a, b) for i, a in enumerate(RACES) for b in RACES[i + 1:]]
SHOWN = {"Dune": "Ascension", "Swamp Fever": "Tenebris"}   # the game's own names (ST_MapNames: Custom.Dune "Ascension", Custom.Swamp_Fever "Tenebris"); J, 28 Nov 2026
PATCH, PATCH_AT, PATCH_LABEL = BS.PATCH, BS.PATCH_AT, BS.PATCH_LABEL      # games before PATCH_AT are the old patch, that day's too
BUILD, OLD_BUILD, REMOVED = BS.BUILD, BS.OLD_BUILD, BS.REMOVED
# what the game files say nothing, or something older than Update #20, about: the developers' own words from that post.
# live/build_watch.py puts a key in NO_WORDS when a later build changes the thing: no words until somebody checks them
SAID = {"empire-hero1-improvedcharge": "+25% Charge range. Gives 3 armor for 3 seconds after charging.",
        "legion-mp-inquisitress-chargefire": "Charge leaves behind a fire trail, dealing 30 damage per second. Lasts 5 seconds.",
        "grell-mp-lasher-takeflight": "Lashers fly for 3 seconds with +250 move speed and cannot attack while flying.",
        "harbinger-speed-and-armor": "+175 move speed and +1 armor.",
        "legion-mp-stormbringer-buildingupgrade": "Tempest deals +50% damage to buildings.",
        "ab-tempest": "Channeled: lasts until canceled or out of energy. Starts small and grows over 2.5 seconds.",
        "heroxp-grell-gatherercultivatorbuff": "Harvesters generate biomass. Spawn Cultivator cooldown reduced by 30 seconds.",
        "talent-xol-mp-productionchargeupgrade-2": "+1 current and maximum production charge.",
        "grell-broodguard-regenupgrade": "2% of max health regenerated each second."}
ECON_FROM = "2026-10-03"     # the economy before the 3 Oct update is a different game
MIN_LEN, MIN_N = 60, 10
VERSION = 5
GRID = list(range(0, 1201, 30))
MERC = {5: "Marran", 6: "Free Corsairs", 7: "Valkaru", 8: "Cha'Kru", 9: "Arandi", 10: "Endari"}
PREFIX = {"Marran": "Marran", "Corsair": "Free Corsairs", "Valkaru": "Valkaru", "Cha'Kru": "Cha'Kru", "Arandi": "Arandi",
          "Endari": "Endari"}
BUCKETS = [("0-5", 0, 300), ("5-8", 300, 480), ("8-11", 480, 660), ("11-15", 660, 900), ("15+", 900, 10 ** 9)]

HEROES = {"Troop_MPHero_Vynthra_C": "Vynthra", "Troop_MPHero_Mera_C": "Mera", "Troop_MPHero_Tech_C": "Marv",
          "Troop_MP_ChakruHero_C": "Loi'kru", "Troop_MPHero_Dread_C": "Yearl", "Troop_MPHero_Mondar_C": "Mondar and Torq",
          "Troop_MPHero_Endari_C": "Umbra", "Troop_MPHero_Hel_C": "Hel", "Troop_MPHero_Iolin_C": "I'olin",
          "Troop_MPHero_Aster_C": "Prefect Aster", "Troop_Empire_Galavax_C": "Galavax", "Troop_Empire_Kraegar_C": "Kraegar",
          "Troop_Empire_Inquisitress_C": "Inquisitress", "Troop_Hero_MP_XolHero_C": "Anrubic"}
MERC_BUILDING = {"Building_Merc_Arandi_C": "Arandi", "Building_Merc_ChakruA_C": "Cha'Kru", "Building_Merc_ChakruB_C": "Cha'Kru",
                 "Building_Merc_Dread_C": "Free Corsairs", "Building_Merc_Endari_C": "Endari", "Building_Merc_Marran_C": "Marran",
                 "Building_Merc_Valkaru_C": "Valkaru", "Building_Dread_Sandbags_C": "Free Corsairs"}
HERO_PARTS = {"Troop_MPHero_Torq_C", "Troop_Empire_Sabretooth_C"}      # come with Mondar and Kraegar
WORKERS = {"Troop_Grell_Harvester_C": "Grell", "Troop_Prot_Harvester_C": "Protectorate", "Troop_Legion_Harvester_C": "Legion",
           "Troop_Xol_Harvester_C": "Xol"}
SCOUTS = {"Troop_ScoutingDrone_C", "Troop_ScoutingDrone_Legion_C", "Troop_Xol_ScoutingDrone_C"}
# army classes of the live 1v1 game (what the replays show players making); summons are never bought
ARMY = set("""Troop_Grell_Stinger_C Troop_GrellLasher_C Troop_Grell_MP_Mandragora_C Troop_GrellSkrelling_C
Troop_GrellHarbinger_C Troop_Grell_BroodGuard_C Troop_GrellWeaver_C Troop_GrellBehemoth_C Troop_GrellReaver_C
Troop_GrellThresher_C Troop_Xol_Rumbler_C Troop_Xol_Spectron_C Troop_Xol_Xyther_C Troop_Xol_Defiant_C Troop_Xol_Echo_C
Troop_Xol_Synapse_C Troop_Xol_TimeBender_C Troop_Xol_Eradicator_C Troop_Xol_Aegis_C Troop_Xol_Ripple_C
Troop_Xol_Catalyst_C Troop_Xol_Havoc_C Troop_Empire_Thrall_C Troop_Empire_Steelsworn_C Troop_Empire_Rhino_C
Troop_Empire_Fanatic_C Troop_Empire_Mammoth_C Troop_Legion_MP_StormBringer_C Troop_Leg_Dreadnaught_C
Troop_Leg_TerrorTank_C Troop_Prot_Commando_C Troop_Prot_Bastion_C Troop_Prot_MP_HeavyRail_C Troop_Prot_Titan_C
Troop_Prot_Predator_C Troop_Prot_Disruptor_C Troop_Prot_Ironwing_C Troop_Prot_MP_Hauler_C Troop_Prot_Hellfire_C
Troop_Prot_Juggernaut_C Troop_Prot_Griffin_C Troop_Prot_Strider_C Troop_DreadSniper_C Troop_Dread_Demo_C
Troop_Dread_Rover_C Troop_Dread_Flamer_C Troop_DreadHover_C Troop_Arandi_Prison_C Troop_Arandi_Ball_C
Troop_Arandi_Amplifier_C Troop_Arandi_MP_Judgement_C Troop_Arandi_PhoenixGuard_C Troop_Kingdom_Warrior_C
Troop_Kingdom_Crab_C Troop_KingdomCrabSmall_C Troop_Kingdom_CannibalShrimp_C Troop_Kingdom_Rageborn_C
Troop_KingdomCultist_C Troop_Endari_Devourer_C Troop_Endari_Needler_C Troop_Endari_Shade_C Troop_Endari_ShadowLeech_C
Troop_Endari_Drake_C Troop_MarranHoverTank_C Troop_Marran_Badger_C Troop_Marran_Halo_C Troop_Marran_MP_HeavyTrooper_C
Troop_Marran_Sharpshooter_C Troop_Valk_Hound_C Troop_Valkaru_Beast_C Troop_Valkaru_MP_Cannoneer_C
Troop_Valk_ShockTrooper_C Troop_Valk_Flamewalker_C Troop_Valk_Grabber_C""".split())
SUMMONS = {"Troop_Valkaru_Beast_C"}                    # no price was ever seen paid for it
COPIES = {"Troop_Xol_Echo_C", "Troop_KingdomCrabSmall_C"}              # more appear than were bought: left out of spend
SAME = {"Building_Grell_Cultivator_HarvesterSpawn_C": "Building_Grell_Cultivator_C"}      # one thing, two classes
RACE_OF = {"Troop_Leg_Dreadnaught_C": "Legion", "Troop_Xol_Havoc_C": "Xol", "Building_Prot_Research_C": "Protectorate"}               # the files call these merc or nothing
KEY_OF = {"Troop_Xol_ScoutingDrone_C": "xol-scouting-drone"}
NAME_OF = {"Building_Prot_Research_C": "Research Lab"}                                    # class with no title of its own
COMPANION = re.compile(r"Turret_C$|VineAttacker|^Empire_.*Turret|^Turret_|^Legion_Dreadn|^Legion_TerrorTank|^TerrorTank|"
                       r"^Dreadnought|^FluffyPlatformTurret|TunnelNetwork|_Armed_C$")
BASES = {"Building_Grell_RootColony_C": "Grell", "Building_Prot_ExtractorOperatingTower_C": "Protectorate",
         "Building_Legion_OT_C": "Legion", "Building_Xol_MP_WorldEngine_C": "Xol"}

# ---------------------------------------------------------------- writing
BAD = [("steam id", re.compile(r"7656119\d{5,}")), ("windows path", re.compile(r"[A-Za-z]:[\\/]{1,2}[A-Za-z]")),
       ("email", re.compile(r"[\w.+-]+@[\w-]+\.\w{2,}")),
       ("private field", re.compile(r'"(pid|uploader|sid|steam\w*|reader|host\w*|path)"\s*:', re.I))]


# ladder names not shown anywhere: the one list, used by every builder and, as hashes in meta.json, by the pages
HIDE, HIDDEN = {"Niggoo"}, "name hidden"


def shown(name):
    return HIDDEN if name in HIDE else name


def name_hash(name):
    """FNV-1a of the UTF-8 bytes: the pages compare it, so the name itself never ships."""
    h = 2166136261
    for b in name.encode():
        h = (h ^ b) * 16777619 & 0xffffffff
    return f"{h:08x}"


def save(name, obj, now, quiet=False):
    obj = {"updated": now.isoformat(timespec="seconds"), **obj}
    text = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    for what, rx in BAD:
        m = rx.search(text)
        if m:
            raise SystemExit(f"{name}: refused, holds a {what}")
    (OUT / name).parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT / (name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(OUT / name)
    size = len(text.encode())
    if not quiet:
        print(f"{name:16} {size:>9,} bytes")
    return size


def wn(w, n, who=None, **more):
    """A win record. The wins are left out under 10 games, so no page can turn them into a rate. who (a Counter of players) adds how many
    players it is; where one of them is over half, that record is not the thing's: the wins are left out and one is that player's count."""
    if who:
        more["players"], one = len(who), max(who.values())
        if n >= MIN_N and 2 * one > n:
            return {"n": n, "one": one, **more}
    return {"w": w, "n": n, **more} if n >= MIN_N else {"n": n, **more}


def even(A, b, B, a):
    x, y = A[b], B[a]
    for p, q, Q, k in ((x, y, B, a), (y, x, A, b)):
        if "one" in p and "one" not in q:
            Q[k] = {k_: v for k_, v in {**q, "one": p["one"]}.items() if k_ != "w"}


def won_of(rows):
    return wn(sum(s["won"] for s in rows), len(rows), Counter(s["pid"] for s in rows))


def quant(xs, q):
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower().replace("’", "'")).strip("-")


def ri_key(c):
    return slug(re.sub(r"^RI_|_C$", "", c))


# ---------------------------------------------------------------- game files: names, prices, stats
class Files:
    def __init__(self, base=None):
        base = base or BS.folder(BUILD)
        rows = json.loads((base / "exact.json").read_text(encoding="utf-8"))["rows"]
        self.exact = {r["class"]: r for r in rows}
        self.units = {k.split("/")[-1] + "_C": v for k, v in json.loads((base / "units.json").read_text(encoding="utf-8")).items()}
        self.ri = {r["id"] + "_C": r for r in json.loads((base / "upgrades.json").read_text(encoding="utf-8"))["rows"]}
        self.tier = {slug(v["name"]): v.get("tier") for v in
                     json.loads((ROOT / "unit_stats.json").read_text(encoding="utf-8")).values() if v.get("name")}
        self.talent = {}
        self.price = {}
        for c in ARMY | set(WORKERS):
            r = self.exact.get(c)
            if c in SUMMONS or not r:
                self.price[c] = 0.0
                continue
            cost = r["cost"]               # the file's price; its few replay "mismatches" are one to three payments mixed with income
            self.price[c] = ((cost.get("hexite") or 0) + (cost.get("flux") or 0)) / (r.get("batch") or 1)

    def name(self, cls):
        if cls in HEROES:
            return HEROES[cls]
        if cls in NAME_OF:
            return NAME_OF[cls]
        if cls == "Troop_Legion_Harvester_C":
            return "Legion Labourer"
        r = self.exact.get(cls) or self.units.get(cls)
        n = (r or {}).get("name")
        if not n and cls in self.ri:
            n = self.ri[cls].get("title")
        return n.strip().replace("’", "'") if n else None

    def race(self, cls):
        """(race or None, merc company or None)"""
        n = self.name(cls) or ""
        if cls in RACE_OF:
            return RACE_OF[cls], None
        if cls in MERC_BUILDING:
            return None, MERC_BUILDING[cls]
        for p, m in PREFIX.items():
            if n.startswith(p + " "):
                return None, m
        r = (self.exact.get(cls) or {}).get("race")
        return (r if r in RACES else None), None

    def key(self, cls):
        cls = SAME.get(cls, cls)
        if cls in KEY_OF:
            return KEY_OF[cls]
        if cls.startswith("RI_"):
            return ri_key(cls)
        n = self.name(cls)
        if not n:
            return slug(re.sub(r"_C$", "", cls))
        if cls in HEROES:
            return "hero-" + slug(n)
        if cls.startswith("Building_"):
            return "b-" + slug(re.sub(r"^Building_|_C$", "", cls))
        for p in PREFIX:
            if n.startswith(p + " "):
                return slug(n[len(p) + 1:])
        return slug(n)


# ---------------------------------------------------------------- replays: one pass, cached by game
def read_replay(job):
    """One replay -> counts per side. The pid pair comes in only to tell which player is p1; nothing personal goes out."""
    path, p1, p2, price = job
    units, gone, seen_bld = {}, {}, set()
    sides = [dict(spawn=Counter(), first={}, queued={}, res={}, tal={}, bld={}, steps=[], merc=None) for _ in (0, 1)]
    meta, who, deaths = None, {}, []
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
                        sides[i]["merc"] = MERC.get(p.get("MF"))
                    if len(who) != 2:
                        return None
                    continue
                h = line[:60]
                if not ('"spawn"' in h or '"death"' in h or '"destroy"' in h or '"produce"' in h or '"research"' in h):
                    continue
                e = json.loads(line)
                ev, t = e["ev"], e["t"]
                if ev in ("death", "destroy"):
                    i = e["id"]
                    if i in units and i not in gone:
                        gone[i] = t
                        c = units[i][0]
                        if ev == "death" and e.get("x") is not None and (c in price or c in HEROES):
                            deaths.append((e["x"], e["y"]))
                    continue
                s = who.get(e.get("player"))
                if s is None:
                    continue
                S = sides[s]
                if ev == "spawn":
                    c = e.get("cls")
                    if not c:
                        continue
                    if e.get("kind") == "unit" or c in HEROES:
                        units[e["id"]] = (c, s, t)
                        S["spawn"][c] += 1
                        S["first"].setdefault(c, round(t, 1))
                    elif e.get("kind") == "building" and t >= 10 and not COMPANION.search(c):
                        spot = (c, round(e["x"] / 60), round(e["y"] / 60))
                        if spot in seen_bld:
                            continue
                        seen_bld.add(spot)
                        S["bld"].setdefault(c, round(t, 1))
                        if t <= 240:
                            S["steps"].append([round(t, 1), c])
                elif e.get("item"):
                    c, st = e["item"], e.get("state")
                    if ev == "produce" and st == "queued" and t <= 240:
                        S["steps"].append([round(t, 1), c])
                    elif ev == "research":
                        if st == "queued":
                            S["queued"].setdefault(c, t)
                            if t <= 240:
                                S["steps"].append([round(t, 1), c])
                        elif st == "done" and c in S["queued"]:
                            S["res"].setdefault(c, round(t, 1))
                        elif st == "done" and t > 1:
                            S["tal"].setdefault(c, round(t, 1))
    except (OSError, EOFError, ValueError):
        return None
    if not meta:
        return None
    length = meta.get("length") or 0
    for i, S in enumerate(sides):
        mine = [(c, t0, gone.get(u, 10 ** 9)) for u, (c, o, t0) in units.items() if o == i]
        S["army"] = [round(sum(price.get(c, 0) for c, a, b in mine if a <= t < b and c not in WORKERS)) if t <= length else None
                     for t in GRID]
        S["work"] = [sum(1 for c, a, b in mine if c in WORKERS and a <= t < b) if t <= length else None for t in GRID]
        S["steps"].sort()
        del S["queued"]
    cells = Counter((round(x / 125), round(y / 125)) for x, y in deaths)
    return dict(len=round(length, 1), sides=sides, deaths=[[x, y, n] for (x, y), n in cells.items()])


def replays(con, F, fast):
    try:
        with gzip.open(CACHE, "rt", encoding="utf-8") as fh:
            old = json.load(fh)
    except (OSError, ValueError):
        old = {}
    tag = f"{VERSION}:{hashlib.sha1(json.dumps(sorted(F.price.items())).encode()).hexdigest()[:10]}"      # one price up and another down is a change too
    pids = {r["gid"]: (r["p1"], r["p2"]) for r in con.execute("SELECT gid,p1,p2 FROM games")}
    keep, jobs = {}, []
    for p in sorted(EVENTS.glob("*.jsonl.gz")):
        gid = p.name.split(".")[0]
        st = p.stat()
        k = f"{tag}:{st.st_size}:{int(st.st_mtime)}"
        if gid in old and (old[gid]["k"] == k or fast):
            keep[gid] = old[gid]
        elif gid in pids and not fast:
            jobs.append((gid, k, (str(p), str(pids[gid][0]), str(pids[gid][1]), F.price)))
    if jobs:
        print(f"reading {len(jobs)} replays", flush=True)
        with ProcessPoolExecutor(max_workers=6) as ex:
            for (gid, k, _), rec in zip(jobs, ex.map(read_replay, [j[2] for j in jobs], chunksize=4)):
                keep[gid] = {"k": k, "r": rec}
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=5) as fh:
            json.dump(keep, fh, separators=(",", ":"))
        tmp.replace(CACHE)
    return {g: v["r"] for g, v in keep.items() if v["r"]}


def rows_of(games, R):
    """One row per side of every replayed ladder game."""
    out = []
    for g in games:
        r = R.get(g["gid"])
        if not r:
            continue
        for i, s in enumerate(r["sides"]):
            a, b = (g["p1_fac"], g["p2_fac"]) if i == 0 else (g["p2_fac"], g["p1_fac"])
            out.append(dict(gid=g["gid"], race=a, opp=b, mirror=a == b, won=int((i == 0) == bool(g["p1_won"])),
                            map=g["map"], played=g["played"], pid=g["p1"] if i == 0 else g["p2"], omerc=r["sides"][1 - i].get("merc"), **s))
    return out


# ---------------------------------------------------------------- meta and races
def period_list(games, now):
    d30 = (now - timedelta(days=30)).isoformat()
    first = datetime.fromisoformat(min(g["played"] for g in games))
    return [("d30", "Last 30 days", [g for g in games if g["played"] >= d30]),
            ("patch", PATCH_LABEL, [g for g in games if g["played"] >= PATCH_AT]),
            ("all", f"Everything since {first.day} {first:%b %Y}", games)]


def build_meta(periods, R, now):
    pl = []
    for k, lab, gs in periods:
        days = [g["played"][:10] for g in gs]
        pl.append(dict(key=k, label=lab, games=len(gs), players=len({p for g in gs for p in (g["p1"], g["p2"])}),
                       **({"from": min(days), "to": max(days)} if days else {}), **({"thin": True} if k == "patch" else {})))
    allg = periods[-1][2]
    save("meta.json", {"periods": pl, "default": "d30", **BS.behind(),
                       "hidden": sorted(name_hash(n) for n in HIDE),
                       "totals": {"games": len(allg), "replays": sum(g["gid"] in R for g in allg),
                                  "players": len({p for g in allg for p in (g["p1"], g["p2"])})},
                       "notes": ["Ranked 1v1 games of a minute or more.",
                                 "Games are collected from the top players' pages, so most games have top 500 players in them.",
                                 "Counts of games held are not a measure of how many people play."]}, now)


def race_stats(gs):
    out = {}
    nm = [g for g in gs if g["p1_fac"] != g["p2_fac"]]
    for race in RACES:
        vs = {o: [0, 0, Counter()] for o in RACES if o != race}
        mp, ln, pl = defaultdict(lambda: [0, 0, Counter()]), {b[0]: [0, 0, Counter()] for b in BUCKETS}, defaultdict(lambda: [0, 0])
        w = n = 0
        for g in nm:
            if race not in (g["p1_fac"], g["p2_fac"]):
                continue
            one = g["p1_fac"] == race
            won = int(one == bool(g["p1_won"]))
            opp, pid = (g["p2_fac"], g["p1"]) if one else (g["p1_fac"], g["p2"])
            n += 1
            w += won
            pl[pid][0] += won
            pl[pid][1] += 1
            v = vs[opp]
            v[0] += won
            v[1] += 1
            v[2][pid] += 1
            m = mp[g["map"]]
            m[0] += won
            m[1] += 1
            m[2][pid] += 1
            b = ln[next(b[0] for b in BUCKETS if b[1] <= g["length_s"] < b[2])]
            b[0] += won
            b[1] += 1
            b[2][pid] += 1
        picks = sum((g["p1_fac"] == race) + (g["p2_fac"] == race) for g in gs)
        out[race] = wn(w, n, Counter({p: x[1] for p, x in pl.items()}))
        if n >= MIN_N:                     # how far one player carries it, and the rate when every player weighs the same
            out[race]["top"] = max(x[1] for x in pl.values())
            if len(pl) >= MIN_N:
                out[race]["each"] = round(100 * sum(x[0] / x[1] for x in pl.values()) / len(pl), 1)
        if len(gs) >= MIN_N and n >= MIN_N:
            out[race]["share"] = round(100 * picks / (2 * len(gs)), 1)
        out[race]["vs"] = {o: wn(*(v if v[1] else (0, 0))) for o, v in vs.items() if v[1]}
        out[race]["maps"] = {m: wn(*(v if v[1] else (0, 0))) for m, v in sorted(mp.items())}
        out[race]["len"] = [{"b": b, **wn(*(v if v[1] else (0, 0)))} for b, v in ln.items()]
    for a, b in [(a, b) for a in RACES for b in RACES if a < b and b in out[a]["vs"]]:      # a pair is judged once: one side's lone player spoils both
        even(out[a]["vs"], b, out[b]["vs"], a)
    return out


def build_races(periods, now):
    save("races.json", {"notes": ["Mirror games are left out of wins and counts; share counts every side, mirrors included.",
                                  "Wins are left out where there are under 10 games.",
                                  "Win rates are for the games held, by the players who played them.",
                                  "top: games of this race by its most active player. each: the mean of its players' own win rates, where there are 10 or more players.",
                                  "The patch period is thin: few games, few players."],
                        **{k: race_stats(gs) for k, _, gs in periods}}, now)


# ---------------------------------------------------------------- race kits (replays)
def tally(rows, label):
    d = defaultdict(lambda: [0, 0, Counter()])
    for s in rows:
        for k in label(s):
            d[k][0] += s["won"]
            d[k][1] += 1
            d[k][2][s["pid"]] += 1
    return d


def build_kit(S, F, OF, now):
    """OF: upgrade class -> the unit classes whose building offers it."""
    out = {}
    unit_names = {F.name(c) for c in ARMY}
    unknown = Counter()
    for race in RACES:
        allr = [s for s in S if s["race"] == race]
        nm = [s for s in allr if not s["mirror"]]
        hm = [s for s in allr if s["merc"] and s["omerc"] and s["omerc"] != s["merc"]]      # the company pages' rule: no game where both hired it

        def own(c, s):                    # this race's unit, or one from the company this side hired (not a copy or a capture)
            r, m = F.race(c)
            return r == race or (m is not None and m == s["merc"])
        heroes = []
        for c, v in tally(nm, lambda s: {c for c in s["spawn"] if c in HEROES}).items():
            mrec = mirror_of(c, race, S)
            heroes.append({"key": F.key(c), "name": HEROES[c], **wn(*v), **({"mirror": mrec} if mrec else {})})
        mercs = [{"key": slug(m), "name": m, **wn(*v)} for m, v in tally(hm, lambda s: [s["merc"]]).items()]
        pool_m = Counter(s["merc"] for s in hm)
        units = []
        hired = tally(hm, lambda s: {c for c in s["spawn"] if c in ARMY and F.race(c)[1] == s["merc"] and F.race(c)[0] != race})
        for c, v in [*tally(nm, lambda s: {c for c in s["spawn"] if c in ARMY and F.race(c)[0] == race}).items(), *hired.items()]:
            m = F.race(c)[1] if c in hired else None
            mrec = None if m else mirror_of(c, race, S)
            units.append({"key": F.key(c), "name": F.name(c), **({"merc": m} if m else {}), "sides": pool_m[m] if m else len(nm), **wn(*v), **({"mirror": mrec} if mrec else {})})
        ups = []
        done = defaultdict(list)
        for s in nm:
            for c, t in s["res"].items():
                done[c].append((s["won"], t, s["pid"]))
        for c, xs in done.items():
            n = F.name(c) or (F.ri.get(c) or {}).get("title")
            if not n:
                unknown[c] += len(xs)
                continue
            own_by = sorted({F.key(u) for u in OF.get(c, ()) if F.race(u)[0] in (race, None)})
            ups.append({"key": ri_key(c), "name": n.strip(), **({"units": own_by} if own_by else {}), "sides": len(nm),
                        **wn(sum(x[0] for x in xs), len(xs), Counter(x[2] for x in xs)), **({"t": round(median(x[1] for x in xs))} if len(xs) >= MIN_N else {})})
        named = {}                                                 # one talent can have two ids across builds; income steps are not a choice
        for s in nm:
            for c in s["tal"]:
                if (F.ri.get(c) or {}).get("hero_talent") and F.name(c) and "DripRes" not in c:
                    named.setdefault(F.name(c), Counter())[c] += 1
        tal = [{"key": ri_key(cs.most_common(1)[0][0]), "name": n, **won_of(took)} for n, cs in named.items()
               for took in [[s for s in nm if any(c in s["tal"] for c in cs)]]]
        spend, made = Counter(), Counter()
        for s in allr:
            for c, k in s["spawn"].items():
                if c in ARMY and F.price[c] and own(c, s) and c not in COPIES:
                    spend[c] += k * F.price[c]
                    made[c] += 1
        tot = sum(spend.values()) or 1
        sp = [{"key": F.key(c), "name": F.name(c), "pct": round(100 * v / tot, 1), "sides": made[c]} for c, v in spend.most_common()
              if made[c] >= MIN_N]
        tm = defaultdict(list)
        for s in allr:
            for c, t in s["first"].items():
                if (c in ARMY and own(c, s)) or c in HEROES:
                    tm[(c, "hero" if c in HEROES else "unit")].append(t)
            blds = {}
            for c, t in s["bld"].items():
                if not F.name(c):
                    unknown[c] += 1
                elif F.name(c) not in unit_names:          # a unit that has rooted itself is not a building
                    c = SAME.get(c, c)
                    blds[c] = min(t, blds.get(c, t))
            for c, t in blds.items():
                tm[(c, "building")].append(t)
        times = []
        for (c, kind), ts in tm.items():
            if len(ts) >= MIN_N:
                times.append({"key": F.key(c), "name": f"Second base ({F.name(c)})" if c in BASES else F.name(c), "kind": kind,
                              "median": round(median(ts)), "p25": round(quant(ts, .25)), "p75": round(quant(ts, .75)), "n": len(ts)})
        times.sort(key=lambda x: x["median"])
        mirror_sides = sum(1 for s in allr if s["mirror"])
        out[race] = dict(sides=len(nm), all=len(allr), mirror_sides=mirror_sides, mirror_games=mirror_sides // 2,
                         players=len({s["pid"] for s in nm}),
                         heroes=sorted(heroes, key=lambda x: -x["n"]), mercs=sorted(mercs, key=lambda x: -x["n"]),
                         units=sorted(units, key=lambda x: -x["n"]), upgrades=sorted(ups, key=lambda x: -x["n"]),
                         talents=sorted(tal, key=lambda x: -x["n"]), spend=sp,
                         openers=openers(nm, F, unknown), timings=times)
    days = sorted(s["played"][:10] for s in S)
    four = {p for p, _ in Counter(s["pid"] for s in S).most_common(4)}
    save("race_kit.json", {"from": days[0], "to": days[-1], "games": len({s["gid"] for s in S}), "most_from": days[len(days) // 50],
                           "four": len({s["gid"] for s in S if s["pid"] in four}),
                           "notes": ["From replays only. n counts sides (one player in one game); mirror games are left out of wins.",
                                     "Units and heroes count sides that fielded at least one. A side can field more than one hero.",
                                     "Mercenaries and their units: sides that hired that company, left out where both sides of the game hired it (race mirrors stay in), as on the company pages.",
                                     "Late units and upgrades come in long games and to players already ahead, so their win rates are not their strength.",
                                     "Spend is the price of every unit that appeared; Echo and Ghost Crab, where copies cannot be told from bought ones, are left out.",
                                     "Upgrades and talents count sides that finished them. Talents come with hero levels, so they also follow game length.",
                                     "Openers are the first building, unit, hero and upgrade orders inside 4:00, workers and scouts left out. "
                                     "Xol units come out of their buildings without an order, so Xol openers are mostly buildings.",
                                     "most_from: 98% of the sides are on or after this day. four: games with at least one of the four most active players in them.",
                                     "Times are in seconds."], **out}, now)
    if unknown:
        print("no name in the game files (left out):", unknown.most_common(12))
    return out


def opener_steps(s, F, unknown):
    steps = []
    for t, c in s["steps"]:
        c = SAME.get(c, c)
        if c in WORKERS or c in SCOUTS or c in HERO_PARTS:
            continue
        if not F.name(c):
            unknown[c] += 1
            continue
        if steps and steps[-1][0] == c:
            continue
        steps.append((c, t))
    return steps


def openers(rows, F, unknown):
    seqs = [(opener_steps(s, F, unknown), s["won"], s["pid"]) for s in rows]
    for depth in (6, 5, 4, 3):
        groups = defaultdict(list)
        for st, w, pid in seqs:
            if len(st) >= depth:
                groups[tuple(c for c, _ in st[:depth])].append((st[:depth], w, pid))
        good = {k: v for k, v in groups.items() if len(v) >= MIN_N}
        if len(good) >= 4 or depth == 3:
            break
    out = []
    for k, v in sorted(good.items(), key=lambda kv: -len(kv[1])):
        out.append({"steps": [{"key": F.key(c), "name": F.name(c), "t": round(median(x[0][i][1] for x in v))} for i, c in enumerate(k)],
                    **wn(sum(x[1] for x in v), len(v), Counter(x[2] for x in v))})
    return out


# ---------------------------------------------------------------- maps
def map_block(gs):
    ls = [g["length_s"] for g in gs]
    mu = []
    for a, b in PAIRS:
        rs = [g for g in gs if {g["p1_fac"], g["p2_fac"]} == {a, b}]
        if rs:
            aw = sum((g["p1_fac"] == a) == bool(g["p1_won"]) for g in rs)
            lone = max(Counter(p for g in rs for p in (g["p1"], g["p2"])).values(), default=0)
            mu.append({"a": a, "b": b, **({} if len(rs) < MIN_N else {"one": lone} if 2 * lone > len(rs) else {"aw": aw}), "n": len(rs),
                       "pa": len({g["p1"] if g["p1_fac"] == a else g["p2"] for g in rs}),
                       "pb": len({g["p1"] if g["p1_fac"] == b else g["p2"] for g in rs})})
    return {"games": len(gs), **({"len_med": round(median(ls))} if len(ls) >= MIN_N else {}), "matchups": mu}


def build_maps(periods, games, R, now):
    geo = json.loads((ROOT / "maps" / "maps.json").read_text(encoding="utf-8"))
    out = {}
    gw = 64
    for key, m in geo.items():
        name = SHOWN.get(key, key)
        per = {k: map_block([g for g in gs if g["map"] == name]) for k, _, gs in periods}
        gh = round(gw * m["h"] / m["w"])
        grid, used = [0] * (gw * gh), 0
        px, py = m["transform"]["px"], m["transform"]["py"]
        for g in games:
            r = R.get(g["gid"])
            if not r or g["map"] != name:
                continue
            used += 1
            for x, y, n in r["deaths"]:
                x, y = x * 125, y * 125
                gx = math.floor((px[0] * x + px[1] * y + px[2]) / m["w"] * gw)
                gy = math.floor((py[0] * x + py[1] * y + py[2]) / m["h"] * gh)
                if 0 <= gx < gw and 0 <= gy < gh:
                    grid[gy * gw + gx] += n
        block = {"img": "static/" + m["web"], "img_w": m["w"], "img_h": m["h"], **per["d30"], "periods": per}
        if used >= MIN_N:
            block.update(deaths={"w": gw, "h": gh, "grid": grid}, games_in_heat=used)
        out[name] = block
    save("maps.json", {"notes": ["games, len_med and matchups at the top of each map are the last 30 days; the other periods are under periods.",
                                 "Matchups leave mirrors out; wins are left out under 10 games.",
                                 "Deaths are where units, workers and heroes died in every replay held for the map, whatever the period. "
                                 "The grid is row by row from the top left of the map picture.",
                                 "len_med is seconds and counts every game, mirrors included."], **out}, now)


# ---------------------------------------------------------------- units
UNSETTLED = {"Titan", "Cyclops"}          # the Build Lab's weapon table and the game files differ, and nothing settles it: no damage a second is shown


def text_of(d):
    t = re.sub(r"<[^>]+>", " ", (d.get("what") or ""))
    t = re.sub(r"\s+", " ", t).strip()
    if re.fullmatch(r"\[.*\]|(?:[A-Z][\w-]+ ?){2,4}", t):          # a placeholder or a second name, not what it does
        return None
    return None if not t or "{" in t else t


def spread(per_game):
    """Share won with a 99% range (over a hundred pairs are tested, so a 95% one would call several by chance). Fights of one game hang together, so the range is the wider of Wilson's and the game-clustered one."""
    n, w = sum(v[0] for v in per_game.values()), sum(v[1] for v in per_game.values())
    p, g, z = w / n, len(per_game), 2.576
    mid, half = (p + z * z / (2 * n)) / (1 + z * z / n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    se = math.sqrt(sum((v[1] - p * v[0]) ** 2 for v in per_game.values()) * g / max(1, g - 1)) / n
    return n, w, g, round(max(0, min(mid - half, p - z * se)), 3), round(min(1, max(mid + half, p + z * se)), 3)


def fights_of(games, R, F):
    """Even fights between armies that had X and Y: how many, and how many X's side won (more value killed than lost).
    Also, per unit, the fights worth watching (only in games whose replay is held)."""
    try:
        with gzip.open(FIGHTS, "rt", encoding="utf-8") as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        return {}, {}, 0, 0
    ok = {g["gid"] for g in games}
    value = dict(F.price)
    for c in HEROES:
        value[c] = 220.0
    res, pl = defaultdict(lambda: defaultdict(lambda: [0, 0])), defaultdict(Counter)
    seen, fights, gids = defaultdict(dict), 0, set()

    def label(arm, tot, first):
        cs = [c for c in sorted(arm, key=lambda c: -arm[c]) if c not in HEROES and arm[c] >= .2 * tot][:2]
        if first not in cs:
            cs = [first] + cs[:1]
        return ", ".join(F.name(c) for c in cs)
    for v in rec.values():
        r = v.get("rec") or {}
        gid = str(r.get("gid"))
        if gid not in ok:
            continue
        sid = {p["name"]: p.get("sid") or p["name"] for p in r.get("players") or ()}
        for f in r.get("fights") or ():
            near, lost = f.get("near") or {}, f.get("lost") or {}
            if len(near) != 2:
                continue
            a, b = near
            arm = {p: {c: value[c] * k for c, k in near[p].items() if c not in WORKERS and value.get(c)} for p in (a, b)}
            tot = {p: sum(arm[p].values()) for p in (a, b)}
            if min(tot.values()) < 300:
                continue
            even = min(tot.values()) >= 600 and max(tot.values()) <= 1.5 * min(tot.values())
            ls = {p: sum(value.get(c, 0) * k for c, k in (lost.get(p) or {}).items()) for p in (a, b)}
            if gid in R and sum(ls.values()) >= 300:
                for p, o in ((a, b), (b, a)):
                    foes = [c for c in sorted(arm[o], key=lambda c: -arm[o][c]) if c not in HEROES][:2]
                    if not foes:
                        continue
                    for x, cx in arm[p].items():
                        score = (even and (cx >= .2 * tot[p] or x in HEROES), round(sum(ls.values())))
                        if score > seen[x].get(gid, ((False, 0),))[0]:
                            seen[x][gid] = (score, max(0, int(f["t0"]) - 5), f"{label(arm[p], tot[p], x)} against {', '.join(F.name(c) for c in foes)}")
            if not even or ls[a] == ls[b]:
                continue
            fights += 1
            gids.add(gid)
            for p, o in ((a, b), (b, a)):
                for x, cx in arm[p].items():
                    if x in HEROES or cx < .2 * tot[p]:
                        continue
                    for y, cy in arm[o].items():
                        if y in HEROES or y == x or cy < .2 * tot[o]:
                            continue
                        e = res[(x, y)][gid]
                        e[0] += 1
                        e[1] += ls[o] > ls[p]
                        pl[(x, y)][sid.get(p, p)] += 1
    out = defaultdict(list)
    for (x, y), per in res.items():
        n, w, g, lo, hi = spread(per)
        row = {"key": F.key(y), "name": F.name(y), "n": n, "games": g}
        one = max(max(pl[q].values()) for q in ((x, y), (y, x)))          # a pair is judged once: one side's lone player spoils both
        out[x].append(row if g < MIN_N else {**row, "one": one} if 2 * one > n else {**row, "won": w, "lo": lo, "hi": hi})
    watch = {}
    for x, d in seen.items():
        best = sorted(d.items(), key=lambda kv: (kv[1][0], kv[0]), reverse=True)[:6]
        watch[x] = [{"gid": g, "t": t, "what": what} for g, (_, t, what) in best]
    return out, watch, fights, len(gids)


FIRST = [("0-3", 0, 180), ("3-5", 180, 300), ("5-7", 300, 420), ("7-10", 420, 600), ("10+", 600, 10 ** 9)]


def fielders(c, race, merc, S, nm, hero_race):
    """The sides that could field it, mirrors left out: its race's, its company's hirers, or every side for a hero of no one race."""
    if c in HEROES:
        return [s for s in nm if s["race"] == hero_race[c]] if c in hero_race else nm
    if merc:                              # a mirror is both sides hiring it, whatever the races: the rule the company pages use
        return [s for s in S if s["merc"] == merc and s["omerc"] and s["omerc"] != merc]
    return [s for s in nm if s["race"] == race]


def mirror_of(c, race, Sw):
    """Mirror-matchup record for a race unit/hero: asymmetric win rate (games where only one side made it),
    plus both (mirror games where both sides made it), all_w/all_n (all mirror sides making it), and sides (total mirror sides)."""
    ms = [s for s in Sw if s["mirror"] and s["race"] == race]
    if not ms:
        return None
    by_gid = defaultdict(list)
    for s in ms:
        by_gid[s["gid"]].append(s)
    asym, both_g, all_made = [], 0, []
    for pair in by_gid.values():
        if len(pair) != 2:
            continue
        m0, m1 = (c in pair[0]["spawn"]), (c in pair[1]["spawn"])
        if m0:
            all_made.append(pair[0])
        if m1:
            all_made.append(pair[1])
        if m0 and m1:
            both_g += 1
        elif m0:
            asym.append(pair[0])
        elif m1:
            asym.append(pair[1])
    if not all_made:
        return None
    rec = wn(sum(s["won"] for s in asym), len(asym), Counter(s["pid"] for s in asym))
    rec["mirror"] = True
    rec["both"] = both_g
    rec["sides"] = len(ms)
    rec["all_n"] = len(all_made)
    rec["all_w"] = sum(s["won"] for s in all_made)
    rec["all_players"] = len({s["pid"] for s in all_made})
    early = [s for s in asym if (s["first"].get(c) or 9999) < 180]
    later = [s for s in asym if (s["first"].get(c) or 9999) >= 180]
    if early:
        rec["early"] = {"w": sum(s["won"] for s in early), "n": len(early)}
    if later:
        rec["later"] = {"w": sum(s["won"] for s in later), "n": len(later)}
    return rec


def made_of(c, pool, Sw=None, race=None, merc=None):
    took = [s for s in pool if c in s["spawn"]]
    mrec = mirror_of(c, race, Sw) if (Sw is not None and race in RACES and not merc) else None
    if not took and not mrec:
        return None
    vs = tally(took, lambda s: [s["opp"]])
    vs_race = {k: wn(*vs[k]) for k in RACES if k in vs}
    if mrec:
        vs_race[race] = mrec
    mp = tally(took, lambda s: [s["map"]])
    ft = tally([s for s in took if c in s["first"]], lambda s: [next(b[0] for b in FIRST if b[1] <= s["first"][c] < b[2])])
    ar = tally(took, lambda s: [s["race"]])
    as_race = {"as_race": {k: wn(*ar[k]) for k in RACES if k in ar}} if len({s["race"] for s in pool}) > 1 else {}
    return {**won_of(took), "sides": len(pool),
            "base": wn(sum(s["won"] for s in pool), len(pool)), **as_race,
            "vs_race": vs_race, "map": {k: wn(*v) for k, v in sorted(mp.items())},
            "first": [{"b": b[0], **wn(*ft[b[0]])} for b in FIRST if b[0] in ft]}


def unit_files(S, F, kits, vs, watch, patch, hero_race, now):
    """d/unit/<key>.json: one page's numbers per unit and hero."""
    nm = [s for s in S if not s["mirror"]]
    d10_cut = (now - timedelta(days=10)).isoformat()
    d30_cut = (now - timedelta(days=30)).isoformat()
    win_defs = [
        ("d10", "Last 10 days", [s for s in S if s["played"] >= d10_cut]),
        ("d30", "Last 30 days", [s for s in S if s["played"] >= d30_cut]),
        ("patch", PATCH_LABEL, [s for s in S if s["played"] >= PATCH_AT]),
        ("all", "All replays", S),
    ]
    win_meta = {}
    for wk, wlab, Sw in win_defs:
        days = [s["played"][:10] for s in Sw]
        win_meta[wk] = (wlab, Sw, [s for s in Sw if not s["mirror"]], min(days) if days else None, max(days) if days else None)
    mates = ARMY | set(HEROES)
    total = 0
    keep = set()
    for c in sorted(ARMY | set(WORKERS) | SCOUTS | set(HEROES)):
        if not F.name(c):
            continue
        race, merc = F.race(c)
        eff_race = hero_race.get(c) if c in HEROES else race
        pool = fielders(c, race, merc, S, nm, hero_race)
        rows = sorted(vs.get(c, ()), key=lambda r: -r["n"])
        d = {"key": F.key(c), "n_means": "fights",
             "good": sorted((r for r in rows if r.get("lo", 0) > .5), key=lambda r: -r["won"] / r["n"]),
             "bad": sorted((r for r in rows if r.get("hi", 1) < .5), key=lambda r: r["won"] / r["n"])}
        d["close"] = [r for r in rows if r not in d["good"] and r not in d["bad"]]
        made_by = {}
        if c in mates:
            for wk, (wlab, Sw, nmw, wfrom, wto) in win_meta.items():
                poolw = fielders(c, race, merc, Sw, nmw, hero_race)
                mw = made_of(c, poolw, Sw, eff_race, merc)
                if mw:
                    mw["label"] = wlab
                    if wfrom:
                        mw["from"], mw["to"] = wfrom, wto
                    made_by[wk] = mw
        m = made_by.get("all")
        if m:
            d["made"] = m
            d["made_by"] = made_by
            took = [s for s in pool if c in s["spawn"]]
            w = Counter(x for s in took for x in s["spawn"] if x in mates and x != c and x not in SUMMONS
                        and (x in HEROES or F.race(x)[0] == s["race"] or F.race(x)[1] == s["merc"] is not None))
            d["with"] = [{"key": F.key(x), "n": n} for x, n in w.most_common(12)]
            ups = []
            for u in kits.get(c, {}).get("upgrades", ()):
                had = [s for s in took if u["cls"] in s["res"]]
                if had:
                    ups.append({"key": u["key"], "name": u["name"], **won_of(had)})
            d["upgrades"] = sorted(ups, key=lambda x: -x["n"])
        mine = {d["key"]} | {u["key"] for u in kits.get(c, {}).get("upgrades", ())}
        d["patch"] = [p for p in patch if p["key"] in mine]
        d["watch"] = watch.get(c, [])
        d["notes"] = ["good, bad and close: even fights (both armies 600+ in value, the bigger at most 1.5 times the smaller) where each unit was a "
                      "fifth or more of its army. n counts fights, games counts games, won is fights its side won (destroyed more value than it lost).",
                      "good and bad are only where the 99% range lo to hi stays clear of one half; rows from under 10 games show no wins.",
                      "made: non-mirror sides that fielded it, of the sides that could (for mercenaries, games where both sides hired them are left out). "
                      "Mirror matchups appear in vs_race with mirror=true: w/n count games where only one side made the unit (asymmetric), while both counts mirror games where both sides made it. "
                      "made_by gives last 10 days, last 30 days, since latest patch, and all replays. first is minutes into the game.",
                      "with and upgrades count the sides that fielded this unit and that one too. watch t is seconds."]
        total += save(f"unit/{d['key']}.json", d, now, quiet=True)
        keep.add(d["key"] + ".json")
    for old in (OUT / "unit").glob("*.json"):
        if old.name not in keep:
            old.unlink()
    print(f"unit/*.json      {total:>9,} bytes in {len(keep)} files")


def kits_of(F):
    """class -> its abilities and upgrades: {key, name, text, cost, cls}"""
    sys.path.insert(0, str(ROOT / "analysis"))
    import unit_kit                       # only reads the game files
    K, out = unit_kit.Kit(str(BS.folder(BUILD))), {}
    for c in ARMY | set(WORKERS) | SCOUTS | set(HEROES):
        u = F.units.get(c) or {}
        if not u.get("research"):
            continue
        kit, out[c] = K.kit(u), {}
        for field in ("abilities", "upgrades"):
            rows, seen = [], set()
            for a in kit[field]:
                name = (a["title"] or "").strip()
                if not name or name in seen:
                    continue
                seen.add(name)
                key = "ab-" + slug(name) if field == "abilities" else ri_key(a["id"])
                txt = None if key in BS.NO_WORDS else SAID.get(key) or text_of(a)
                cst = {("hexite" if k == "scrap" else k): round(v) for k, v in (a["cost"] or {}).items() if k in ("scrap", "hexite", "flux")}
                rows.append({"key": key, "name": name,
                             **({"text": txt} if txt else {}), **({"cost": cst} if cst else {}), "cls": re.sub("_C$", "", a["id"]) + "_C"})
            out[c][field] = rows
        for t in (kit.get("merc") or {}).get("talents", ()):
            if t["title"] and F.race(c)[1]:
                F.talent.setdefault(re.sub("_C$", "", t["id"]) + "_C", (F.race(c)[1], t["title"].strip(), None if ri_key(t["id"]) in BS.NO_WORDS else text_of(t)))
    return out


def beam(w):
    return not w.get("ShotCooldown") and ("DamageApplicationTickTime" in w or "BeamLeewayAfterTargeting" in w or "BEAM" in str(w.get("ProjectileType")))


AGAINST = {"ArmorType.Light": "light", "ArmorType.Medium": "medium", "ArmorType.Heavy": "heavy", "ArmorType.Harvester": "harvesters", "FlyingUnit": "air", "Building": "buildings"}
OTHER_FORM = {"Troop_GrellThresher_C"}          # its rooted form fires another weapon
GROUND_HITS = {"Troop_Xol_Harvester_C"}        # tagged flying, but replays show Stingers and Bastions hitting it (6 and 16 a time)


def raw_files():
    with gzip.open(BS.folder(BUILD) / "data.json.gz", "rt", encoding="utf-8") as fh:
        M = json.load(fh)["merged"]
    return M, {k.split("/")[-1]: k for k in M}


def traits(c, u, kit, hero, RAW):
    """What the weapon does beyond its damage: bonuses against a kind of target, splash and the rest, with what each upgrade's own weapon adds.

    Only what the weapon's file states; a bonus an ability or effect gives is left to that ability's own words. Distances as in the files."""
    M, by = RAW
    w = u.get("weapon") or {}
    if not w.get("DamagePerShot") or "ONLYTEAM" in str(w.get("ScanTargetType")):
        return {}
    cdo = (M.get(w.get("asset")) or {}).get("CDO") or {}

    def bonus(d):
        out = {}
        for k, v in (d.get("DamageAffinities") or {}).items():
            m = re.search(r"Attackable\.([A-Za-z.]+)", k)
            if m and m.group(1) in AGAINST and v != 1:
                out[AGAINST[m.group(1)]] = round(v, 2)
        return out

    def extras(d):
        e = {}
        if (d.get("AreaEffectRange") or 0) > 0:
            e["splash"] = round(d["AreaEffectRange"])
        if d.get("bLineDamage"):
            e["line"] = True
        if (d.get("MaxChainTargets") or 0) > 1:
            e["chain"] = int(d["MaxChainTargets"])
        if (d.get("ArmorPenetration") or 0) > 0:
            e["pierce"] = round(d["ArmorPenetration"])
        if (d.get("MinRange") or 0) > 0:
            e["min"] = round(d["MinRange"])
        return e
    base, ext = bonus(cdo), extras(cdo)
    rows = [{"vs": k, "x": v} for k, v in base.items()]
    more = [{"what": k, "n": v} for k, v in ext.items()]
    # a second weapon, a turret that fires on its own, or a form with another weapon may reach what this one cannot
    text = json.dumps(M.get(u.get("asset")) or {})
    weapons = {t for t in re.findall(r"[A-Za-z0-9_]+(?=_C\b)", text) if "/Weapons/" in by.get(t, "")}
    alone = not hero and c not in OTHER_FORM and "TurretClassToSpawn" not in text and weapons <= {str(w["asset"]).split("/")[-1]}
    if alone and "Attackable.FlyingUnit" in (cdo.get("CannotAttack") or ()):
        more.append({"what": "ground"})
    for up in kit.get("upgrades", ()):
        ri = (M.get(by.get(re.sub("_C$", "", up["cls"]), "")) or {}).get("CDO") or {}
        g = re.search(r"/Game/Nova/([^.]+)\.", str(ri.get("GrantWeapon") or ""))
        nw = (M.get(g.group(1)) or {}).get("CDO") if g else None
        if not nw:
            continue
        rows += [{"vs": k, "x": v, "with": up["name"], "key": up["key"]} for k, v in bonus(nw).items() if base.get(k) != v]
        more += [{"what": k, "n": v, "with": up["name"], "key": up["key"]} for k, v in extras(nw).items() if ext.get(k) != v]
    return {k: v for k, v in (("bonus", rows), ("hits", more)) if v}


def build_units(S, F, kits, vs, nf, ng, hero_race, now):
    nm = [s for s in S if not s["mirror"]]
    out, RAW = [], raw_files()
    for c in sorted(ARMY | set(WORKERS) | SCOUTS | set(HEROES), key=lambda c: (F.race(c)[0] or "Z", F.race(c)[1] or "", F.name(c) or c)):
        n = F.name(c)
        if not n:
            print("no name:", c)
            continue
        u, x = F.units.get(c) or {}, F.exact.get(c) or {}
        chk = {k: v.get("status") for k, v in (x.get("check") or {}).items() if isinstance(v, dict)}
        race, merc = F.race(c)
        hero = c in HEROES
        if hero:
            race = hero_race.get(c)
        key = F.key(c)
        r = {"key": key, "name": n}
        if race:
            r["race"] = race
        if merc:
            r["merc"] = merc
        r["kind"] = "hero" if hero else "worker" if c in WORKERS else "scout" if c in SCOUTS else "summon" if c in SUMMONS else "unit"
        tier = F.tier.get(slug(n)) or F.tier.get(slug(n.replace("'", "")))
        if tier and not hero and key not in BS.NO_TIER:
            r["tier"] = tier
        if (PORTRAITS / f"{key}.png").exists():
            r["pic"] = f"static/units/{key}.png"
        cost = x.get("cost") or {}
        if any(cost.values()) and c not in SUMMONS:
            r["cost"] = {"hexite": round(cost.get("hexite") or 0), "flux": round(cost.get("flux") or 0),
                         **({"per": x["batch"]} if (x.get("batch") or 1) > 1 and not hero else {})}

        def put(field, val, check=None):
            if val is not None and chk.get(check) != "MISMATCH":
                r[field] = round(val, 2) if val % 1 else int(val)
        put("hp", x.get("hp") if x.get("hp") is not None else u.get("hp"), "hp")
        put("shields", x.get("shields") or u.get("shields"), "shields")
        put("armour", x.get("armor_rating") if x.get("armor_rating") is not None else u.get("armor_rating"), "armor_rating")
        tags = u.get("tags") or []
        at = [t.split(".")[-1] for t in tags if t.startswith("Attackable.ArmorType.")]
        if at and not hero:
            r["armour_type"] = at[0].lower()
        if c not in GROUND_HITS and any("FlyingUnit" in t for t in tags):
            r["air"] = True
        w = u.get("weapon") or {}
        if w.get("DamagePerShot") and "ONLYTEAM" not in str(w.get("ScanTargetType")):      # ONLYTEAM: heals or repairs
            put("damage", w["DamagePerShot"])
            if not beam(w) and F.name(c) not in UNSETTLED:                # the files hold a beam's damage per tick; the rate they give for it is wrong
                put("dps", w.get("dps"))
            put("range", w.get("EffectiveRange"))
        r.update(traits(c, u, kits.get(c, {}), hero, RAW))
        put("speed", u.get("speed"))
        if not hero:
            put("supply", x.get("supply") or u.get("supply"), "supply")
            put("build_s", x.get("time") or u.get("time"), "time")
        for field, rows in kits.get(c, {}).items():
            if rows:
                r[field] = [{k: v for k, v in a.items() if k != "cls"} for a in rows]
        pool = fielders(c, race, merc, S, nm, hero_race)
        took = [s for s in pool if c in s["spawn"]]
        if took and c not in WORKERS:
            r["use"] = {"sides": len(pool), **won_of(took)}
        if race in RACES and not merc and c not in WORKERS:
            mrec = mirror_of(c, race, S)
            if mrec:
                r["mirror"] = mrec
        rows = sorted((v for v in vs.get(c, ()) if "won" in v or "one" in v), key=lambda v: -v["n"])
        if rows:
            r["vs"] = [{"key": v["key"], "name": v["name"], "fights": v["n"], **({"won": v["won"]} if "won" in v else {"one": v["one"]}), "games": v["games"]} for v in rows]
        out.append(r)
    save("units.json", {"build": BUILD, "fights": nf, "fight_games": ng,
                        "notes": ["Stats are the game files' values for the current build, before upgrades. Distances and speeds are game units.",
                                  "cost is per purchase; per is how many units one purchase makes when that is more than one.",
                                  "dps is the main weapon against a target with no bonus or armour. Beam weapons show damage per tick and no dps; healers show neither.",
                                  "bonus: the weapon's damage against that kind of target is multiplied by x, before armour is taken off; with is the upgrade it needs. "
                                  "hits: splash radius, chain targets, armour ignored (pierce), closest range (min), ground = it cannot attack air.",
                                  "Prices are the files' own. Steelsworn, Cyclops, Ironwing and Juggernaut are checked by only one to three replay payments.",
                                  "tier is from the community wiki library, not the game files.",
                                  "use: sides that could field it (a merc unit's sides hired those mercenaries), n of them that did; mirrors left out.",
                                  "vs: even fights (both armies 600+ in value, the bigger at most 1.5 times the smaller) where each unit was a fifth or more of "
                                  "its army. fights counts fights, games counts games; won is when its side destroyed more value than it lost. Rows need 10 games."],
                        "units": out}, now)
    return out


# ---------------------------------------------------------------- patch
UNIT_FIELDS = [("hexite", "Hexite cost"), ("flux", "Flux cost"), ("time", "Build time (s)"), ("supply", "Supply"), ("qty", "Units per purchase"),
               ("hp", "Health"), ("shields", "Shields"), ("armor_rating", "Armour"), ("speed", "Movement speed"), ("sight", "Sight")]
WEAPON_FIELDS = [("DamagePerShot", "Damage per shot"), ("ShotCooldown", "Attack cooldown (s)"), ("BurstLength", "Shots per burst"),
                 ("EffectiveRange", "Attack range")]
COSTS = (("import:RTSScrapResourceType_C", "Hexite cost"), ("import:RTSFluxResourceType_C", "Flux cost"))
ABILITY_FIELDS = {"CooldownTime": "cooldown (s)", "Damage": "damage", "Radius": "radius", "AOERange": "radius",
                  "UpgradeCooldown": "upgraded cooldown (s)"}
# abilities whose asset carries no title: asset -> (class they belong to, race, name)
ABILITY_OF = {"TroopAbility_PsykerStorm_MP": ("Troop_Legion_MP_StormBringer_C", "Legion", "Tempest"),
              "TroopAbility_Xol_MP_XolHero_FireRoller": ("Troop_Xol_Eradicator_C", "Xol", "Launch Rollers"),
              "TroopAbility_SpawnCultivator": ("Troop_Grell_Harvester_C", "Grell", "Cultivator")}


# changed numbers that sit outside the common tables: asset, field, name, race, words
EXTRA = [("Building_Grell_MP_NourishingPod", "HealPerEnergy", "Nourishing Pod", "Grell", "Healing per energy"),
         ("Building_Grell_MP_NourishingPod", "MaxHealEnergy", "Nourishing Pod", "Grell", "Most energy spent on a heal"),
         ("RI_T7_EnergyFromTowers", "PowerMultiplier", "The Stars in Our Reach", "Protectorate", "Power multiplier")]


def build_patch(F, hero_race, now):
    def load(b):
        with gzip.open(BS.folder(b) / "data.json.gz", "rt", encoding="utf-8") as fh:
            return {k.split("/")[-1]: v for k, v in json.load(fh)["merged"].items()}
    N, O = load(BUILD), load(OLD_BUILD)
    uo = {k.split("/")[-1] + "_C": v for k, v in json.loads((BS.folder(OLD_BUILD) / "units.json").read_text(encoding="utf-8")).items()}
    ch = []

    def num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    def add(unit, key, race, what, a, b):
        if not (num(a) and num(b)) or a == b:
            return
        if what.endswith((" range", " radius")):                  # on the pages range is in the game's own steps, 100 to one
            a, b = a / 100, b / 100
        c = {"unit": unit, "key": key, **({"race": race} if race in RACES else {"merc": race} if race else {}), "what": what,
             "old": int(a) if float(a).is_integer() else round(a, 2), "new": int(b) if float(b).is_integer() else round(b, 2)}
        if c not in ch:
            ch.append(c)
    for c in sorted(ARMY | set(WORKERS) | SCOUTS | set(HEROES)):
        a, b = uo.get(c), F.units.get(c)
        if not a or not b:
            continue
        race, merc = F.race(c)
        if c in HEROES:
            race, merc = hero_race.get(c), None
        for f, what in UNIT_FIELDS:
            if merc and f in ("hexite", "flux", "time", "supply", "qty"):
                continue                   # the unit table's merc prices are not what a company charges
            va, vb = a.get(f), b.get(f)
            if f in ("shields", "armor_rating", "flux"):
                va, vb = va or 0, vb or 0
            add(F.name(c), F.key(c), race or merc, what, va, vb)
        wa, wb = a.get("weapon") or {}, b.get("weapon") or {}
        for f, what in WEAPON_FIELDS:
            add(F.name(c), F.key(c), race or merc, what, wa.get(f), wb.get(f))
    for c, r in F.exact.items():
        asset = re.sub(r"_C$", "", c)
        a, b, name = O.get(asset), N.get(asset), F.name(c)
        if not a or not b or not name:
            continue
        race = r["race"] if r["race"] in RACES else F.race(c)[1]
        if r["kind"] == "building":
            x, y = a.get("NovaConstructionSite") or {}, b.get("NovaConstructionSite") or {}
            for res, what in COSTS:
                add(name, F.key(c), race, what, (x.get("ConstructionCosts") or {}).get(res, 0), (y.get("ConstructionCosts") or {}).get(res, 0))
            add(name, F.key(c), race, "Build time (s)", x.get("ConstructionTime"), y.get("ConstructionTime"))
            va, vb = vitals(a), vitals(b)
            add(name, F.key(c), race, "Health", va.get("MaxHealth"), vb.get("MaxHealth"))
        elif r["kind"] == "research":
            k = ri_key(asset)
            x, y = a.get("CDO") or {}, b.get("CDO") or {}
            for res, what in COSTS:
                add(name, k, race, what, (x.get("ResearchCost") or {}).get(res, 0), (y.get("ResearchCost") or {}).get(res, 0))
            add(name, k, race, "Research time (s)", x.get("ResearchTime"), y.get("ResearchTime"))
    for asset, (cls, race, words) in ABILITY_OF.items():
        a, b = (O.get(asset) or {}).get("CDO") or {}, (N.get(asset) or {}).get("CDO") or {}
        for f, what in ABILITY_FIELDS.items():
            add(F.name(cls), F.key(cls), race, f"{words} {what}", a.get(f), b.get(f))
    for asset, f, unit, race, what in EXTRA:
        a, b = (O.get(asset) or {}).get("CDO") or {}, (N.get(asset) or {}).get("CDO") or {}
        add(unit, F.key(asset + "_C"), race, what, a.get(f), b.get(f))
    ch.sort(key=lambda c: (RACES.index(c["race"]) if c.get("race") in RACES else 9, c.get("merc") or "", c["unit"], c["what"]))
    save("patch.json", {"from": OLD_BUILD, "to": BUILD, "date": PATCH,
                        "notes": ["Changed numbers between the two game builds, read from the game files. from and to are build numbers; date is when the new one went live.",
                                  "Only plain numbers on things in ranked 1v1. New and reworked upgrades have no old number, so they are not rows here."],
                        "changes": ch}, now)
    return ch


def vitals(m):
    out = {}
    for v in (m.get("CDO") or {}).get("Vitals") or []:
        if isinstance(v, dict):
            a = v.get("Attribute")
            n = a.get("AttributeName") or a.get("Attribute") if isinstance(a, dict) else a
            out[str(n).split(".")[-1].split(":")[-1]] = v.get("AttributeValue")
    return out


# ---------------------------------------------------------------- players and movers
def ratings(con):
    """pid -> {day: last rating that day}"""
    out = defaultdict(dict)
    for r in con.execute("SELECT day,pid,mmr FROM ladder_daily WHERE mmr IS NOT NULL"):
        out[r["pid"]][datetime.strptime(r["day"], "%d %b %Y").date().isoformat()] = r["mmr"]
    for r in con.execute("SELECT snap,pid,mmr FROM ladder WHERE mmr IS NOT NULL"):
        out[r["pid"]][r["snap"][:10]] = r["mmr"]
    for r in con.execute("SELECT at,pid,mmr FROM live_ladder WHERE mmr IS NOT NULL ORDER BY at"):
        out[r["pid"]][r["at"][:10]] = r["mmr"]
    return out


def build_players(con, games, R, now):
    snap = con.execute("SELECT max(snap) FROM ladder").fetchone()[0]
    live = {r["pid"]: r for r in con.execute("SELECT pid,name,league,mmr,seen FROM live_last")}
    hist = ratings(con)
    by = defaultdict(list)
    for g in games:
        by[g["p1"]].append((g, True))
        by[g["p2"]].append((g, False))
    rows, names, pkey = [], Counter(), {}
    for r in con.execute("SELECT pos,pid,name,mmr,top_faction FROM ladder WHERE snap=? ORDER BY pos", (snap,)):
        lv = live.get(r["pid"])
        fresh = lv is not None and lv["seen"] >= snap
        p = {"name": lv["name"] if fresh and lv["name"] else r["name"], "race": r["top_faction"],
             "mmr": lv["mmr"] if fresh and lv["mmr"] else r["mmr"], "pos": r["pos"]}
        if lv and lv["league"]:
            p["league"] = lv["league"]
        p["name"] = shown(p["name"])
        rec, rr, mm, vv = [0, 0], defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
        mine = sorted(by.get(r["pid"], ()), key=lambda x: x[0]["played"], reverse=True)
        for g, one in mine:
            won = int(one == bool(g["p1_won"]))
            me, opp = (g["p1_fac"], g["p2_fac"]) if one else (g["p2_fac"], g["p1_fac"])
            for d in (rec, rr[me], mm[g["map"]], vv[opp]):
                d[0] += won
                d[1] += 1
        p.update(wn(*rec))
        p["races"] = {k: wn(*v) for k, v in sorted(rr.items())}
        p["maps"] = {k: wn(*v) for k, v in sorted(mm.items())}
        p["vs"] = {k: wn(*v) for k, v in sorted(vv.items())}
        h = sorted(hist.get(r["pid"], {}).items())
        p["rating"] = [[d, m] for i, (d, m) in enumerate(h) if i in (0, len(h) - 1) or m != h[i - 1][1] or m != h[i + 1][1]]
        p["recent"] = [g["gid"] for g, _ in mine if g["gid"] in R][:10]
        names[p["name"]] += 1
        p["key"] = p["name"] if names[p["name"]] == 1 else f"{p['name']} ({names[p['name']]})"
        rows.append(p)
        pkey[r["pid"]] = p["key"]
    # the ladder is read once a day and ratings after that: number by the rating shown, so a higher one never sits lower
    rows.sort(key=lambda p: (-p["mmr"], p["pos"]))
    for i, p in enumerate(rows, 1):
        p["day_pos"], p["pos"] = p["pos"], i
    save("players.json", {"ladder_day": snap,
                          "notes": ["Top 500 of the ladder. pos follows the rating shown, day_pos is the place on the ladder day. w and n are the games held, not the player's whole ladder record; wins are left out under 10 games.",
                                    "vs and races include mirror games. rating is one reading a day on the days it changed.",
                                    "recent is up to ten replays that can be opened. key is the address of the player's page; it differs from name only where two share one."],
                          "players": rows}, now)
    print("names shared by two or more players:", sum(k > 1 for k in names.values()))
    return pkey, rows


def build_movers(con, pkey, players, now):
    snaps = [r[0] for r in con.execute("SELECT DISTINCT snap FROM ladder ORDER BY snap")]
    last = snaps[-1]
    want = (datetime.fromisoformat(last) - timedelta(days=7)).date().isoformat()
    first = max((s for s in snaps if s <= want), default=snaps[0])
    a = {r["pid"]: r["mmr"] for r in con.execute("SELECT pid,mmr FROM ladder WHERE snap=?", (first,))}
    rows, by = [], {p["key"]: p for p in players}
    for r in con.execute("SELECT pid,name,mmr,top_faction FROM ladder WHERE snap=?", (last,)):
        o = a.get(r["pid"])
        p = by.get(pkey.get(r["pid"]))
        to = p["mmr"] if p else r["mmr"]   # the rating the player list shows: one reading everywhere
        if o is not None and o != to:
            rows.append({**({"key": p["key"], "name": p["name"]} if p else {"name": shown(r["name"])}), "race": r["top_faction"], "from": o, "to": to})
    up = sorted((r for r in rows if r["to"] > r["from"]), key=lambda r: r["from"] - r["to"])[:10]
    dn = sorted((r for r in rows if r["to"] < r["from"]), key=lambda r: r["to"] - r["from"])[:10]
    save("movers.json", {"window": {"from": first, "to": last}, "up": up, "down": dn, "moved": len(rows),
                         "notes": ["Players on the top 500 list on both days whose rating changed. Most of the list did not play in the window."]}, now)


# ---------------------------------------------------------------- economy
def build_economy(con, games, S, now):
    keep = {g["gid"]: g for g in games if g["played"] >= ECON_FROM}
    inc, bank = defaultdict(list), defaultdict(list)
    for r in con.execute("SELECT gid,data FROM graphs"):
        g = keep.get(r["gid"])
        if not g or g["p1_name"] == g["p2_name"]:
            continue
        try:
            raw = json.loads(r["data"]).get("Rows") or []
        except ValueError:
            continue
        by = defaultdict(list)
        for x in raw:
            by[re.sub(r"\s\[T\d+\]$", "", x.get("Series") or "")].append(x)
        for i, (nm, fac) in enumerate(((g["p1_name"], g["p1_fac"]), (g["p2_name"], g["p2_fac"]))):
            xs = sorted(by.get(nm, ()), key=lambda x: x["Time"])
            if not xs:
                continue
            won, j = (i == 0) == bool(g["p1_won"]), 0
            for k, t in enumerate(GRID):
                if t > xs[-1]["Time"] + 10:
                    break
                while j + 1 < len(xs) and xs[j + 1]["Time"] <= t:
                    j += 1
                if xs[j]["Time"] > t + 10:
                    continue
                x = xs[j]
                inc[(fac, won, k)].append((x.get("ScrapIncome") or 0) + (x.get("FluxIncome") or 0))
                bank[(fac, won, k)].append((x.get("ResourcesBanked") or 0) + (x.get("FluxBanked") or 0))
    army, work = defaultdict(list), defaultdict(list)
    for s in S:
        if s["played"] < ECON_FROM:
            continue
        for k, v in enumerate(s["army"]):
            if v is not None:
                army[(s["race"], bool(s["won"]), k)].append(v)
                work[(s["race"], bool(s["won"]), k)].append(s["work"][k])

    def band(d, race, won):
        cells = [sum((d.get((race, w, k), []) for w in won), []) for k in range(len(GRID))]
        return ({q: [round(quant(c, f)) if len(c) >= MIN_N else None for c in cells] for q, f in (("p25", .25), ("med", .5), ("p75", .75))},
                [len(c) for c in cells])

    def block(race, won):
        (a, na), (i, n) = band(army, race, won), band(inc, race, won)
        return {"army": a, "income": i, "bank": band(bank, race, won)[0], "workers": band(work, race, won)[0], "n": n, "n_army": na}
    out = {race: {"t": GRID, **block(race, (True, False)), "won": block(race, (True,)), "lost": block(race, (False,))} for race in RACES}
    save("economy.json", {"from": ECON_FROM, "notes": [
        "All sides at the top of each race; won and lost hold the same lines for winners and losers only. Null where under 10 sides.",
        "income is hexite plus flux a minute and bank is hexite plus flux unspent, from end-of-game graphs; n counts those sides at each time.",
        "army is the price of the army units alive and workers the workers alive, from replays; n_army counts those sides. "
        "The game's own army graph is not used: it leaves out most of Legion's army and counts Grell eggs.",
        "Only games still running at a time are in it, so late times are long games only."], **out}, now)


# ---------------------------------------------------------------- objects: every named thing, its address and what it touches
def mkey(a, b):
    if a == b:
        return f"{a}-vs-{a}".lower()
    a, b = sorted((a, b), key=RACES.index)
    return f"{a}-{b}".lower()


def build_objects(F, S, games, R, kit, units, patch, pkey, players, vs, now):
    obj = {k: {} for k in ("unit", "hero", "building", "upgrade", "ability", "talent", "merc", "race", "matchup", "map", "player", "replay")}
    links = defaultdict(list)
    try:
        A = json.loads((OUT / "assets.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        A = {}

    def art(o, pic):
        if isinstance(pic, str) and pic.startswith("/static/"):
            o.setdefault("pic", pic)

    def put(kind, key, name, tables=(), **more):
        o = obj[kind].setdefault(key, {"name": name})
        o.update({k: v for k, v in more.items() if v})
        for t in tables:
            art(o, (A.get(t) or {}).get(key))
        return o

    def link(a, b):
        for x, y in ((a, b), (b, a)):
            if y not in links[x]:
                links[x].append(y)

    def owner(kind, key, race, merc):
        if race:
            link((kind, key), ("race", race))
        if merc:
            link((kind, key), ("merc", slug(merc)))
    for r in RACES:
        put("race", r, r, ("emblems",))
    for a, b in PAIRS:
        put("matchup", mkey(a, b), f"{a} v {b}")
        link(("race", a), ("matchup", mkey(a, b)))
        link(("race", b), ("matchup", mkey(a, b)))
    for r in RACES:
        mk = mkey(r, r)
        put("matchup", mk, f"{r} vs {r}", mirror=True)
        link(("race", r), ("matchup", mk))
    for m in MERC.values():
        art(put("merc", slug(m), m), ((A.get("mercs") or {}).get(slug(m)) or {}).get("art"))
    for name in sorted({g["map"] for g in games}):
        art(put("map", slug(name), name), (A.get("minimaps") or {}).get(name))
        for k in obj["matchup"]:
            link(("map", slug(name)), ("matchup", k))
    for u in units:
        kind = "hero" if u["kind"] == "hero" else "unit"
        o = put(kind, u["key"], u["name"], ("heroIcons", "units"), race=u.get("race"), merc=u.get("merc"))
        art(o, "/" + u["pic"] if u.get("pic") else None)
        owner(kind, u["key"], u.get("race"), u.get("merc"))
        for field, k2, table in (("abilities", "ability", "abilities"), ("upgrades", "upgrade", "upgrades")):
            for a in u.get(field, ()):
                put(k2, a["key"], a["name"], (table,), text=a.get("text"), cost=a.get("cost"), race=u.get("race"))
                link((kind, u["key"]), (k2, a["key"]))
    for k2 in ("ability", "upgrade"):                              # one that several races share is no one race's
        for key, o in obj[k2].items():
            if len({obj[k][x].get("race") for k, x in links[(k2, key)] if k in obj and x in obj[k]}) > 1:
                o.pop("race", None)
    for race in RACES:
        K = kit[race]
        for h in K["heroes"]:
            link(("hero", h["key"]), ("race", race))
        for m in K["mercs"]:
            link(("merc", m["key"]), ("race", race))
        for u in K["upgrades"]:
            put("upgrade", u["key"], u["name"], ("upgrades",), race=race)
            if not u.get("units"):
                link(("upgrade", u["key"]), ("race", race))
        for t in K["talents"]:
            put("talent", t["key"], t["name"], ("talents",), text=None if t["key"] in BS.NO_WORDS else SAID.get(t["key"]))
    for c, (m, name, text) in F.talent.items():
        put("talent", ri_key(c), name, ("talents",), merc=m, text=text)
        owner("talent", ri_key(c), None, m)
    for c, r in F.ri.items():
        o = obj["talent"].get(ri_key(c))
        text = text_of({"what": r.get("desc") or r.get("short")}) if o and ri_key(c) not in BS.NO_WORDS else None
        if text:
            o.setdefault("text", text)
    for race in RACES:
        for t in kit[race]["talents"]:
            if "merc" not in obj["talent"][t["key"]]:
                link(("talent", t["key"]), ("race", race))
    unit_names = {F.name(c) for c in ARMY}
    for c in sorted({SAME.get(c, c) for s in S for c in s["bld"]}):
        if F.name(c) and F.name(c) not in unit_names:
            race, merc = F.race(c)
            put("building", F.key(c), F.name(c), ("buildings",), race=race, merc=merc)
            owner("building", F.key(c), race, merc)
    for p in patch:
        if any(p["key"] in obj[k] for k in obj):
            continue
        kind = "building" if p["key"].startswith("b-") else "talent" if any(ri_key(c) == p["key"] and r.get("hero_talent") for c, r in F.ri.items()) else "upgrade"
        put(kind, p["key"], p["unit"], (kind + "s",), race=p.get("race"), merc=p.get("merc"))
        owner(kind, p["key"], p.get("race"), p.get("merc"))
    for c in ARMY:                                                 # the units it met most in the measured fights
        for v in sorted((v for v in vs.get(c, ()) if "won" in v or "one" in v), key=lambda v: -v["n"])[:8]:
            if ("unit", v["key"]) not in links[("unit", F.key(c))]:
                links[("unit", F.key(c))].append(("unit", v["key"]))
    for p in players:
        put("player", p["key"], p["name"], race=p["race"] if p["race"] in RACES else None)
        if p["race"] in RACES:
            links[("player", p["key"])].append(("race", p["race"]))
    for g in games:
        if g["gid"] not in R:
            continue
        a, b = g["p1_fac"], g["p2_fac"]
        put("replay", g["gid"], f"{a} v {b}, {g['map']}", len=round(R[g["gid"]]["len"]))
        ls = links[("replay", g["gid"])]
        ls += [("map", slug(g["map"]))] + [("race", r) for r in dict.fromkeys((a, b))] + [("matchup", mkey(a, b))]
        ls += [("player", pkey[p]) for p in (g["p1"], g["p2"]) if p in pkey]
    for kind in obj:
        for key, o in obj[kind].items():
            o["links"] = [[k, x] for k, x in links[(kind, key)] if x in obj[k]]
    save("objects.json", {"notes": ["Addresses are #kind/key. text and cost are the game files' own for the current build."], **obj}, now)
    print("objects:", {k: len(v) for k, v in obj.items()})


def clock(games):
    """One length per game everywhere: where the replay is held, its own clock (games.json, build_site.game_len), else the listed one."""
    try:
        own = {g["gid"]: g["len"] for g in json.loads((ROOT / "site/public/games.json").read_text(encoding="utf-8"))["games"]}
    except (OSError, ValueError, KeyError):
        own = {}
    for g in games:
        g["length_s"] = own.get(g["gid"]) or g["length_s"]
    return games


def clocked(con):
    """The same for a check that asks the database itself: this connection's view of games carries the one clock."""
    cols = [r[1] for r in con.execute("PRAGMA main.table_info(games)")]
    con.execute("CREATE TEMP TABLE own_len(gid PRIMARY KEY, len)")
    con.executemany("INSERT INTO own_len VALUES(?,?)", [(g["gid"], g["length_s"]) for g in clock([{"gid": r[0], "length_s": r[1]} for r in con.execute("SELECT gid,length_s FROM main.games")])])
    con.execute("CREATE TEMP VIEW games AS SELECT " + ",".join("o.len AS length_s" if c == "length_s" else "g." + c for c in cols) + " FROM main.games g JOIN own_len o ON o.gid=g.gid")


# ---------------------------------------------------------------- main
def main():
    now = datetime.now(timezone.utc)
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    games = clock([dict(r) for r in con.execute("SELECT * FROM games ORDER BY played DESC")])
    games = [g for g in games if g["p1_fac"] in RACES and g["p2_fac"] in RACES and (g["length_s"] or 0) >= MIN_LEN]
    for g in games:
        g["map"] = SHOWN.get(g["map"], g["map"])
    periods = period_list(games, now)
    F = Files()
    R = replays(con, F, "--fast" in sys.argv)
    S = rows_of(games, R)
    for s in S:
        s["res"] = {k: v for k, v in s["res"].items() if k not in REMOVED} if isinstance(s["res"], dict) else type(s["res"])(k for k in s["res"] if k not in REMOVED)
    hero_race = {}
    for c in HEROES:
        by = Counter(s["race"] for s in S if c in s["spawn"])
        if len(by) == 1 and sum(by.values()) >= MIN_N:
            hero_race[c] = next(iter(by))
    kits = kits_of(F)
    OF = defaultdict(list)
    for c, k in kits.items():
        for u in k.get("upgrades", ()):
            OF[u["cls"]].append(c)
    build_meta(periods, R, now)
    build_races(periods, now)
    pkey, players = build_players(con, games, R, now)
    build_movers(con, pkey, players, now)
    patch = build_patch(F, hero_race, now)
    build_maps(periods, games, R, now)
    kit = build_kit(S, F, OF, now)
    vs, watch, nf, ng = fights_of(games, R, F)
    units = build_units(S, F, kits, vs, nf, ng, hero_race, now)
    unit_files(S, F, kits, vs, watch, patch, hero_race, now)
    build_economy(con, games, S, now)
    build_objects(F, S, games, R, kit, units, patch, pkey, players, vs, now)
    con.close()
    print(f"{len(games)} games, {len(R)} replays, {len(S)} replay sides, {(datetime.now(timezone.utc) - now).seconds} s")


if __name__ == "__main__":
    main()
