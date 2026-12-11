"""Openers: the exact build orders of the first minutes, as an expandable tree (J, 18 Nov: "like how the stormgate thing
had it ... harv first percent. Then you click in and it expands ... with winrates for all the tree").
Reads every parsed replay in replays/events, ranked 1v1 games of 3 minutes or more, and writes analysis/openers.json.
python -I analysis/openers.py

What counts as a step (checked by eye on Grell and Legion games, 18 Nov):
- a unit or hero the player queued (`produce` queued; the hero that arrives free at 0:22 is not a step),
- a building the player placed (`spawn` kind building; turrets and vines that come with a building, the starting
  town hall and the Tunnel Network are left out; an expansion later replaced by its armed version = "Expansion turret"),
- an upgrade the player queued (`research` queued). `research` done events are automatic unlocks and hero XP picks, so
  none of them are steps. Merc units arrive in waves from the merc building, so they are not steps either.
Identical steps in a row merge into one with a count ("Gatherer x2").
The tree itself is built in the browser from the per-side step lists below, so every filter mix works."""
import bisect, os, gzip, json, math, re, sqlite3, sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
EVENTS = HERE / "replays/events"
ME = ""
MAX_T = 240  # the deepest depth switch (4:00)
RACES = {2: "Grell", 3: "Legion", 1: "Protectorate", 4: "Xol"}  # summary F code -> race; tab order is Grell first
MERCS = {5: "Marran", 6: "Free Corsairs", 7: "Valkaru", 8: "Cha'Kru", 9: "Arandi", 10: "Endari"}  # summary MF code

# Blueprint class -> (name, kind). Units checked against scoreboard Created counts in the same games (Keeper is
# Troop_Grell_BroodGuard_C, Exalted Troop_Empire_Rhino_C, Cyclops Troop_Prot_Disruptor_C ...); buildings and heroes
# from the zerospace.fr wiki asset names.
U, B, H, X = "unit", "building", "hero", "expansion"
NAMES = {
    # Grell
    "Troop_Grell_Harvester_C": ("Gatherer", U), "Troop_Grell_Stinger_C": ("Stinger", U), "Troop_GrellLasher_C": ("Lasher", U),
    "Troop_Grell_MP_Mandragora_C": ("Mandragora", U), "Troop_GrellSkrelling_C": ("Skrell", U), "Troop_Grell_BroodGuard_C": ("Keeper", U),
    "Troop_GrellHarbinger_C": ("Harbinger", U), "Troop_GrellWeaver_C": ("Weaver", U), "Troop_GrellReaver_C": ("Reaver", U),
    "Troop_GrellBehemoth_C": ("Behemoth", U), "Troop_GrellThresher_C": ("Thresher", U),
    "Building_Grell_MP_NourishingPod_C": ("Nourishing Pod", B), "Building_Grell_Production_C": ("Broodwomb", B),
    "Building_Grell_RootColony_C": ("Expansion", X), "Building_Grell_Research_C": ("Young Canopy", B),
    "Building_Grell_ResearchSpc_C": ("Synapse Canopy", B), "Building_Grell_Production_Adv_C": ("Incubator", B),
    "Building_Grell_Production_Spc_C": ("Elderwomb", B), "Building_Grell_SkrellingNest_C": ("Skyclutch", B),
    "Building_Grell_Cultivator_C": ("Cultivator", B), "Building_Grell_Cultivator_HarvesterSpawn_C": ("Cultivator", B),
    "Building_Grell_CultivatorAttacker_C": ("Cultivator Defender", B),
    # Protectorate
    "Troop_Prot_Harvester_C": ("Prospector", U), "Troop_Prot_Commando_C": ("Commando", U), "Troop_Prot_Titan_C": ("Titan", U),
    "Troop_ScoutingDrone_C": ("Recon Drone", U), "Troop_Prot_Bastion_C": ("Bastion", U), "Troop_Prot_Predator_C": ("Predator", U),
    "Troop_Prot_Disruptor_C": ("Cyclops", U), "Troop_Prot_MP_HeavyRail_C": ("Sentinel", U), "Troop_Prot_Ironwing_C": ("Ironwing", U),
    "Troop_Prot_Hellfire_C": ("Hellfire", U), "Troop_Prot_Juggernaut_C": ("Juggernaut", U), "Troop_Prot_Griffin_C": ("Griffin", U),
    "Troop_Prot_Strider_C": ("Strider", U), "Troop_Prot_MP_Hauler_C": ("Hauler", U),
    "Building_Platform_C": ("Supply Platform", B), "Building_Prot_Factory_Barracks_C": ("Barracks", B),
    "Building_Prot_ExtractorOperatingTower_C": ("Expansion", X), "Building_Prot_Factory_Med_C": ("Assembly Plant", B),
    "Building_Prot_Research_C": ("Research Lab", B), "Building_Prot_ResearchAdv_C": ("Mechanical Research Lab", B),
    "Building_PlatformTurret_C": ("Turret Platform", B), "Building_Prot_MP_Starport_C": ("Skydock", B),
    "Building_Prot_Factory_Adv_C": ("War Foundry", B), "Building_Platform_Vision_C": ("Sensor Platform", B),
    "Building_Prot_Airstrip_C": ("Airstrip", B), "Building_Prot_Strider_C": ("Strider building", B),
    # Legion
    "Troop_Legion_Harvester_C": ("Labourer", U), "Troop_Empire_Rhino_C": ("Exalted", U), "Troop_Empire_Thrall_C": ("Thrall", U),
    "Troop_Empire_Steelsworn_C": ("Steelsworn", U), "Troop_ScoutingDrone_Legion_C": ("Scouting Drone", U),
    "Troop_Empire_Fanatic_C": ("Dark Disciple", U), "Troop_Empire_Mammoth_C": ("Mammoth", U), "Troop_Leg_TerrorTank_C": ("Terror Tank", U),
    "Troop_Leg_Dreadnaught_C": ("Dreadnought", U), "Troop_Legion_MP_StormBringer_C": ("Storm Bringer", U),
    "Building_Legion_Supply_C": ("Idal Conduit", B), "Building_Legion_Barracks_C": ("Barracks", B),
    "Building_Legion_Beastiary_C": ("Bestiary", B), "Building_Legion_Citadel_C": ("Citadel", B), "Building_Legion_OT_C": ("Expansion", X),
    "Building_Legion_HeroBarracks_C": ("Altar", B), "Building_Legion_Research1_C": ("Armory", B),
    "Building_Legion_TerrorTower_C": ("Terror Tower", B), "Building_Legion_Obelisk_Defensive_C": ("Guardian Obelisk", B),
    "Building_Legion_Obelisk_Healing_C": ("Healing Obelisk", B), "Building_Legion_MP_SummoningObelisk_C": ("Summoning Obelisk", B),
    "Building_Legion_Stardock_C": ("Stardock", B), "Building_Legion_Monolith_C": ("Monolith", B),
    "Building_Legion_MP_TerrorTank_C": ("Terror Tank (building)", B),
    # Xol (Xol units come out of their buildings on their own: no unit queue shows in the replay)
    "Troop_Xol_Harvester_C": ("Xol Harvester", U), "Troop_Xol_ScoutingDrone_C": ("Scouting Drone", U),
    "Building_Xol_MP_PowerCore_C": ("Power Core", B), "Building_Xol_MP_Replicator_C": ("Molten Core", B),
    "Building_Xol_MP_RollerProducer_C": ("Gyroforge", B), "Building_Xol_MP_WorldEngine_C": ("Expansion", X),
    "Building_Xol_MP_SpectronProducer_C": ("Spectral Foundry", B), "Building_Xol_MP_XytherProducer_C": ("Xyther Assembler", B),
    "Building_Xol_MP_WorldForge_C": ("World Forge", B), "Building_Xol_MP_PowerBeam_C": ("Resonator", B),
    # heroes (queued; Torq and Krag'vorn come with Mondar and Kraegar, so they are not counted twice)
    "Troop_MPHero_Vynthra_C": ("Vynthra", H), "Troop_MPHero_Mera_C": ("Mera", H), "Troop_MPHero_Tech_C": ("Marv", H),
    "Troop_MP_ChakruHero_C": ("Loi'kru", H), "Troop_MPHero_Dread_C": ("Yearl", H), "Troop_MPHero_Mondar_C": ("Mondar and Torq", H),
    "Troop_MPHero_Endari_C": ("Umbra", H), "Troop_MPHero_Hel_C": ("Hel", H), "Troop_MPHero_Iolin_C": ("I'olin", H),
    "Troop_MPHero_Aster_C": ("Prefect Aster", H), "Troop_Empire_Galavax_C": ("Galavax", H), "Troop_Empire_Kraegar_C": ("Kraegar", H),
    "Troop_Empire_Inquisitress_C": ("Inquisitress", H), "Troop_Hero_MP_XolHero_C": ("Anrubic", H),
    # merc buildings and merc ground pieces
    "Building_Merc_Dread_C": ("Merc: Free Corsairs", B), "Building_Merc_Valkaru_C": ("Merc: Valkaru", B),
    "Building_Merc_ChakruA_C": ("Merc: Cha'Kru Anqas temple", B), "Building_Merc_ChakruB_C": ("Merc: Cha'Kru Stars temple", B),
    "Building_Merc_Endari_C": ("Merc: Endari", B), "Building_Merc_Marran_C": ("Merc: Marran", B),
    "Building_Merc_Arandi_C": ("Merc: Arandi", B), "Building_Dread_Sandbags_C": ("Sandbags", B),
}
SKIP = {"Troop_MPHero_Torq_C", "Troop_Empire_Sabretooth_C", "Building_Grell_TunnelNetwork_C"}
# pieces that spawn on their own with or inside a building (same spot, building stays): never a step
COMPANION = re.compile(r"Turret_C$|VineAttacker|^Empire_.*Turret|^Turret_|^Legion_Dreadn|^Legion_TerrorTank|^TerrorTank|"
                       r"^Dreadnought|^FluffyPlatformTurret")
ARMED = {"Building_Grell_RootColony_Armed_C": "Building_Grell_RootColony_C",
         "Building_Prot_ExtractorOperatingTower_Armed_C": "Building_Prot_ExtractorOperatingTower_C",
         "Building_Legion_OT_Armed_C": "Building_Legion_OT_C",
         "Building_Xol_MP_WorldEngine_Turret_C": "Building_Xol_MP_WorldEngine_C"}


def upgrade_names():
    """Upgrade names from the newest zerospace.fr wiki sync: asset RI_Stinger_MovementSpeed -> Extensor Adaptation."""
    syncs = sorted(Path(os.environ["ZS_WIKI_DIR"]).glob("*")) if os.environ.get("ZS_WIKI_DIR") else []
    out = {}
    for f in (syncs[-1].glob("*/*/*.json") if syncs else []):
        r = json.loads(f.read_text(encoding="utf-8"))
        a = (r.get("asset") or "").split("/")[-1]
        if a.startswith("RI_") and r.get("name") and r.get("kind") == "upgrade":
            out[a + "_C"] = r["name"]
    return out


UPG = upgrade_names()
unnamed = Counter()


def name_of(cls, kind):
    if cls in NAMES:
        return NAMES[cls]
    if kind == "upgrade" and cls in UPG:
        return UPG[cls], "upgrade"
    unnamed[cls] += 1
    base = re.sub(r"^(RI_|Troop_|Building_)|_C$", "", cls).replace("_", " ")
    return base, kind


def ranks(con):
    daily = defaultdict(dict)
    for day, pos, pid in con.execute("SELECT day,pos,pid FROM ladder_daily"):
        daily[datetime.strptime(day, "%d %b %Y").date()][pid] = pos
    days = sorted(daily)

    def rank_on(pid, d):
        """Rank in the daily top-100 of that day (or the latest one up to 3 days before); 0 outside it; None if no snapshot."""
        i = bisect.bisect_right(days, d) - 1
        if i < 0 or (d - days[i]).days > 3:
            return None
        return daily[days[i]].get(pid, 0)
    return rank_on


def read(f):
    op = gzip.open if f.name.endswith(".gz") else open
    with op(f, "rt", encoding="utf-8") as fh:
        for line in fh:
            yield json.loads(line)


def sides_of(f, game, rank_on):
    """One record per human side: race, opponent race, merc, won, rank on the day, and its merged step list."""
    it = read(f)
    meta = next(it)
    P = [p for p in meta["summary"]["P"] if not p.get("AI")]
    if len(P) != 2 or any(p.get("F") not in RACES for p in P):
        return []
    by = {p["N"]: p for p in P}
    raw = defaultdict(list)       # player -> [(t, cls, kind)]
    blds = defaultdict(list)      # player -> [(t, cls, x, y)]
    for e in it:
        if e["t"] > MAX_T:
            break
        pl = e.get("player")
        if pl not in by:
            continue
        ev = e["ev"]
        if ev == "produce" and e["state"] == "queued":
            if e["item"] not in SKIP:
                raw[pl].append((e["t"], e["item"], "unit"))
        elif ev == "research" and e["state"] == "queued":
            raw[pl].append((e["t"], e["item"], "upgrade"))
        elif ev == "spawn" and e.get("kind") == "building":
            c = e["cls"] or ""
            if c in SKIP or COMPANION.search(c):
                continue
            if c in ARMED:
                base = ARMED[c]
                if not any(b[1] == base and abs(b[2] - e["x"]) < 60 and abs(b[3] - e["y"]) < 60 for b in blds[pl]):
                    continue  # the starting town hall (or a spawn we can't place): not a step
                raw[pl].append((e["t"], "@turret", "building"))
            else:
                raw[pl].append((e["t"], c, "building"))
            blds[pl].append((e["t"], c, e["x"], e["y"]))
    played = datetime.fromisoformat(game["played"]).astimezone(timezone.utc).date()
    out = []
    for p in P:
        opp = next(q for q in P if q is not p)
        steps = []
        for t, c, kind in sorted(raw[p["N"]], key=lambda r: r[0]):
            nm, kd = ("Expansion turret", "upgrade") if c == "@turret" else name_of(c, kind)
            if steps and steps[-1][0] == (nm, kd):
                steps[-1][1] += 1
            else:
                steps.append([(nm, kd), 1, round(t, 1)])
        r = rank_on(p.get("S"), played)
        out.append(dict(race=RACES[p["F"]], vs=RACES[opp["F"]], merc=MERCS.get(p.get("MF"), "none"), w=int(bool(p.get("W"))),
                        top=1 if r and r <= 50 else 0, me=1 if p.get("S") == ME else 0, steps=steps, gid=game["gid"],
                        who=p.get("S") or p["N"], name=p["N"]))
    return out


# ---------- statistics ----------
def wilson(k, n, z=1.96):
    if not n:
        return 0, 1
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h


def sig(k, n, p0):
    """True when k wins in n differs from the base rate p0 at 95% (normal approximation to the binomial)."""
    if n < 10 or p0 in (0, 1):
        return False
    return abs(k / n - p0) / math.sqrt(p0 * (1 - p0) / n) >= 1.96


def bucket(c):
    """Counts 1, 2 and 3 stay exact; 4 or more is one bucket so big army queues don't split the tree (the page does the same)."""
    return min(c, 4)


def trie(sides, tmax):
    """prefix (tuple of (name, count bucket)) -> [n, wins, sum of t of the last step]"""
    T = defaultdict(lambda: [0, 0, 0.0])
    for s in sides:
        pre = ()
        for (nm, kd), c, t in s["steps"]:
            if t > tmax:
                break
            pre = pre + ((nm, bucket(c)),)
            x = T[pre]
            x[0] += 1; x[1] += s["w"]; x[2] += t
    return T


def label(pre):
    return " → ".join(nm + ("" if c == 1 else " ×4+" if c == 4 else f" ×{c}") for nm, c in pre)


def mmss(s):
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}"


def headline(sides, mine):
    """At most three tiles: the opener the most players use, the best-winning one (n >= 20, ranked by the Wilson lower bound),
    and J's own (Grell tab) or the weakest (ranked by the Wilson upper bound). Best and weakest show only when they pass
    the 95% test against the race's overall rate. "Most players" = the first 4 steps within 2:00; best/weakest look at 2 to 6."""
    race = sides[0]["race"]
    n0, k0 = len(sides), sum(s["w"] for s in sides)
    p0 = k0 / n0 if n0 else 0
    T = trie(sides, 120)
    tiles, used = [], set()

    def players(pre):
        """Who played this opener: the top players and their games, when one player holds a quarter or more of them."""
        c, names = Counter(), {}
        for s in sides:
            p = tuple((nm, bucket(c2)) for (nm, kd), c2, t in s["steps"] if t <= 120)[:len(pre)]
            if p == pre:
                c[s["who"]] += 1; names[s["who"]] = s["name"]
        top = c.most_common(2)
        if not top or top[0][1] * 4 < sum(c.values()):
            return ""
        return "; " + " and ".join(f"{names[w]} {m}" for w, m in top if m * 4 >= sum(c.values()) or w == top[0][0])

    def tile(kind, pre, v, bars=None, extra=""):
        n, k, ts = v
        used.add(pre)
        passes = sig(k, n, p0)
        mk = None if n < 10 else ("noise" if not passes else "solid" if n >= 20 else "lean")
        return {"link": "#plan/2", "linkText": "Openings, one intercept per player →", "title": f"{kind}: {label(pre)}", "value": f"{round(100 * k / n)}%", "sub": f"won, {n} games" + (", " + extra if extra else "") + ("" if kind == "Your usual" else players(pre)),
                "bars": bars or [{"label": "This opener", "value": round(100 * k / n), "n": n},
                                 {"label": f"All {race}", "value": round(100 * p0), "n": n0}],
                "tip": f"Done by {mmss(ts / n)} on average. Won {k} of {n}. "
                       + ("Differs from all " + race + " at 95%" if passes else "Could be chance at 95%")
                       + (f" ({mk}). " if mk else ". ") + "Win % as played: skill is not held equal, and strong players carry their "
                       "own openers; the Opening tab of the Game plan holds each choice with one intercept per player."}
    if mine and race == "Grell":   # J's own card first, so the others don't repeat his opener
        Tm = trie(mine, 120)
        m4 = {p: v for p, v in Tm.items() if len(p) == 4 and v[0] >= 10}   # J's rule: nothing under 10 cases
        if m4:
            pre, (n, k, ts) = max(m4.items(), key=lambda kv: kv[1][0])
            a = T.get(pre, [0, 0, 0])
            km = sum(s["w"] for s in mine)
            tiles.append(tile("Your usual", pre, (n, k, ts), bars=[
                {"label": "You, this opener", "value": round(100 * k / n), "n": n},
                {"label": "You, other openers", "value": round(100 * (km - k) / (len(mine) - n)) if len(mine) - n >= 10 else None, "n": len(mine) - n},
                {"label": "Other Grell, this opener", "value": round(100 * (a[1] - k) / (a[0] - n)) if a[0] - n >= 10 else None, "n": a[0] - n}]))
    deep = {p: v for p, v in T.items() if 2 <= len(p) <= 6 and v[0] >= 20}
    up = {p: v for p, v in deep.items() if v[1] / v[0] > p0 and sig(v[1], v[0], p0) and p not in used}
    down = {p: v for p, v in deep.items() if v[1] / v[0] < p0 and sig(v[1], v[0], p0) and p not in used}
    best = max(up.items(), key=lambda kv: wilson(kv[1][1], kv[1][0])[0]) if up else None
    if best:
        used.add(best[0])
    # "most players" = the 4-step opener the most different players use: an exact opener is often one player's habit
    # (Legion's most-played 4 steps, 18 Nov: 24 games, all one player). Skip ones that start like a card already shown.
    who4 = defaultdict(set)
    for s in sides:
        p = tuple((nm, bucket(c)) for (nm, kd), c, t in s["steps"] if t <= 120)[:4]
        if len(p) == 4 and not any(p[:3] == q[:3] for q in used):
            who4[p].add(s["who"])
    pre = max(who4, key=lambda p: (len(who4[p]), T[p][0])) if who4 else None
    if pre and len(who4[pre]) >= 5 and T[pre][0] >= 10:   # fewer different players than that says little; 10+ games
        tiles.append(tile("Most players", pre, T[pre], extra=f"{len(who4[pre])} players"))
    if best:
        tiles.append(tile("Wins most", *best))
    if down and len(tiles) < 3:
        pre, v = min(down.items(), key=lambda kv: wilson(kv[1][1], kv[1][0])[1])
        tiles.append(tile("Loses most", pre, v))
    return tiles


def main():
    con = sqlite3.connect(HERE / "matches.db")
    games = {r[0]: dict(gid=r[0], played=r[1], length=r[2]) for r in con.execute("SELECT gid,played,length_s FROM games")}
    rank_on = ranks(con)
    files = [f for f in sorted(EVENTS.iterdir()) if f.name.endswith((".jsonl.gz", ".jsonl"))]
    seen, sides, skipped = set(), [], Counter()
    for f in files:
        gid = f.name.split(".")[0]
        if gid in seen:
            continue
        seen.add(gid)
        g = games.get(gid)
        if not g:
            skipped["not a ranked game we hold"] += 1; continue
        if g["length"] is not None and g["length"] < 180:
            skipped["under 3 minutes"] += 1; continue
        try:
            ss = sides_of(f, g, rank_on)
        except (OSError, EOFError, ValueError) as e:
            skipped[f"unreadable ({type(e).__name__})"] += 1; continue
        if not ss:
            skipped["not two main-race players"] += 1; continue
        sides += ss
    games_n = len({s["gid"] for s in sides})
    print(f"{len(files)} event files, {games_n} games used, skipped {dict(skipped)}")

    tabs = []
    for race in RACES.values():
        rs = [s for s in sides if s["race"] == race]
        if not rs:
            continue
        mine = [s for s in rs if s["me"]]
        steps, idx = [], {}
        packed = []
        for s in rs:
            seq = []
            for key, c, t in s["steps"]:
                if key not in idx:
                    idx[key] = len(steps); steps.append({"name": key[0], "kind": key[1]})
                seq.append([idx[key], c, t])
            packed.append({"w": s["w"], "vs": s["vs"], "merc": s["merc"], "top": s["top"], "me": s["me"], "s": seq})
        mercs = [m for m, _ in Counter(s["merc"] for s in rs).most_common() if m != "none"]
        filters = [{"key": "vs", "label": "Against", "options": [{"v": r, "label": r} for r in RACES.values()]},
                   {"key": "top", "label": "Players", "options": [{"v": 1, "label": "Top 50 on the day"}]},
                   {"key": "merc", "label": "Merc", "options": [{"v": m, "label": m} for m in mercs]}]
        if mine:
            filters.append({"key": "me", "label": "Games", "options": [{"v": 1, "label": f"Yours ({len(mine)})"}]})
        wins = sum(s["w"] for s in rs)
        tree = {"type": "tree", "title": f"{race} build orders", "link": "#army_plan", "linkText": "Army plan →", "steps": steps, "sides": packed, "filters": filters,
                "depths": [120, 180, 240], "depth": 180, "min_n": 10, "base": race,
                "note": f"{len(rs)} {race} sides in {games_n} ranked 1v1 games with replays ({race} won {round(100 * wins / len(rs))}%). "
                        "A step is a unit or hero queued, a building placed or an upgrade queued; the same step again "
                        "in a row counts once (Gatherer ×2). Merc units, automatic unlocks and hero XP picks are left out. "
                        "Win % is coloured only when it differs from this filter's overall rate at 95%; steps under 10 games fold into the "
                        "'rarer' line. Win % here is as played, with skill not held equal. "
                        "Deep rows are often one player's habit, so a strong player can carry a row."
                        + (" Xol units come out of their buildings on their own, so a Xol tree is buildings and workers."
                           if race == "Xol" else "")}
        tabs.append({"name": race, "blocks": [{"type": "actions", "items": headline(rs, mine)}, tree]})
        print(race, len(rs), "sides,", len(mine), "J's;", [t["title"] + " " + t["value"] + " | " + str([(b["label"], b["value"], b["n"]) for b in t["bars"]]) for t in tabs[-1]["blocks"][0]["items"]])

    out = {"module": "openers", "title": "Openers", "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
           "intro": "Every build order of the first minutes, step by step. Click a step to see what players did next, and how often that won.",
           "tabs": tabs}
    (HERE / "analysis/openers.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("unnamed classes:", dict(unnamed.most_common()))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
