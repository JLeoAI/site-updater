"""The scoreboard lists only each side's top 10 units by damage; for units in analysis/units_made.py with scoreboard_ok
False, "used" here is wrong. Use analysis/units_made.py for units made.

Grell matchup deep dive: commanders, mercs, expansions, Gatherers, army mix, what the
opponent builds and what beats it, supply, game length, and one player's own games.
Games since <since> (default 2026-10-03, the update), either player in today's top 500.

Usage: python -I matchup.py <Legion|Protectorate|Xol|Grell> [since] [player]
"""
import json, os, re, sqlite3, statistics as st, sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
MAIN = {"grell", "legion", "protectorate", "xol"}
ALIAS = {"Rover corsaire": "Corsair Rover", "Korsaren-Rover": "Corsair Rover", "Sniper corsaire": "Corsair Deadeye",
         "Vorbote": "Harbinger", "Flagelleur": "Lasher", "Peitscher": "Lasher", "Mandragore": "Mandragora",
         "Collecteur": "Gatherer", "Incendiaire corsaire": "Corsair Flamer"}
# "Faucheur" is NOT Reaver: it only ever shows on Xol sides (audit 18 Nov), so it stays unmapped.
# French, German and Italian game clients write translated unit names into the scoreboard (J, 18 Nov: Asterion and
# Phoenix Guard looked far too rare). Only names whose meaning is certain are mapped; the rest stay uncounted.
ALIAS.update(json.loads((HERE / "aliases_i18n.json").read_text(encoding="utf-8")))
SKIP = {"Gatherer", "Seedling", "Legion Labourer", "Legion Build Drone", "Scouting Drone", "Cultivator",
        "Xol Harvester", "Prospector"}
GRELL = ("Corsair Rover", "Stinger", "Harbinger", "Corsair Deadeye", "Lasher", "Skrell", "Mandragora", "Keeper",
         "Weaver", "Reaver", "Behemoth", "Corsair Raider", "Cha'Kru Chas'ki", "Cha'Kru Clakjaw")
STARS = ("StarAtt", "GBUR")  # strongest Grell players, shown separately so they don't skew commander rates


def slug(n):
    return re.sub(r"[^a-z0-9]+", "-", n.lower().replace("'", "")).strip("-")


stats = json.loads((HERE / "unit_stats.json").read_text(encoding="utf-8"))
INFO = {slug(v["name"]): v for v in stats.values() if v.get("name")}
LOOK = json.loads((HERE / "unit_factions.json").read_text())
# Tiers J has corrected from play; zerospace.gg is out of date on these (J, 18 Nov: "Skrell is t1.5")
for _s, _t in {"skrell": "T1.5"}.items():
    if _s in INFO:
        INFO[_s]["tier"] = _t
# zerospace.gg's costs are stale (Skrell 75 flux, now 50) and miss Xol merged units, so the newest zerospace.fr wiki
# repo (the Build Lab's source) overrides cost, batch size and hp for every unit. A merged unit's cost includes its parts.
_syncs = sorted(Path(os.environ["ZS_WIKI_DIR"]).glob("*")) if os.environ.get("ZS_WIKI_DIR") else []
for _f in (_syncs[-1].glob("*/unit/*.json") if _syncs else []):
    _r = json.loads(_f.read_text(encoding="utf-8"))
    _v = INFO.get(_f.stem) or INFO.get(slug(_r.get("name", "")))
    if _v and isinstance(_r.get("cost"), dict):
        _v.update(hexiteCost=_r["cost"].get("hexite") or 0, fluxCost=_r["cost"].get("flux") or 0, buildCount=_r.get("count") or 1)
        if _r.get("hp"):
            _v["hp"] = _r["hp"]
# Top priority (23 Nov 2026): game_files/<build>/exact.json, read from the game's own cooked files and checked against
# ranked replays' bank drops (analysis/exact_table.py). Cost is per batch with buildCount = batch, like the wiki's.
# A file cost the replays contradict is skipped; so are spawn-only units (no research item, never queued).
EXACT_CHANGES = []
_ex = sorted(p for p in (HERE / "game_files").glob("*/exact.json") if p.parent.name.isdigit())  # build folders only
for _r in (json.loads(_ex[-1].read_text(encoding="utf-8"))["rows"] if _ex else []):
    if _r.get("kind") != "unit" or not _r.get("name") or _r["class"].startswith("Static_"):
        continue
    _v = INFO.get(slug(_r["name"]))
    if not _v:
        continue
    _c = _r["check"]
    _old = (_v.get("hexiteCost"), _v.get("fluxCost"), _v.get("buildCount"), _v.get("hp"))
    _spawn_only = not _r.get("research_item") and not _r["seen_in_replays"].get("produce")
    if _c.get("cost", {}).get("status") != "MISMATCH" and not _spawn_only:
        _v.update(hexiteCost=_r["cost"]["hexite"], fluxCost=_r["cost"]["flux"], buildCount=_r["batch"])
    if _r.get("hp") and _c.get("hp", {}).get("status") != "MISMATCH":
        _v["hp"] = _r["hp"]
    _new = (_v.get("hexiteCost"), _v.get("fluxCost"), _v.get("buildCount"), _v.get("hp"))
    if [float(x or 0) for x in _old] != [float(x or 0) for x in _new]:
        EXACT_CHANGES.append((_r["name"], _old, _new))
# Same build's units.json (analysis/game_data.unit_table) for the rest of what the library holds: build time, supply per
# unit, shields, armour (CDO.Vitals ArmorRating), armour class and the tags (flying is "Attackable.FlyingUnit"), and speed.
# zerospace.gg keeps only what the files lack (tier, description, createdBy). The library has no weapon fields; the
# Army Finder's weapons come from the files too (personal/zerospace-fusion/updates-20261123/combat_files.py).
FILE_CHANGES = []
_un = sorted(p for p in (HERE / "game_files").glob("*/units.json") if p.parent.name.isdigit())  # build folders only
_seen = {r.get("asset") for r in (json.loads(_ex[-1].read_text(encoding="utf-8"))["rows"] if _ex else [])}
_byname = {}
for _k, _r in (json.loads(_un[-1].read_text(encoding="utf-8")).items() if _un else []):
    _byname.setdefault(slug(_r["name"]), []).append(_r)
for _s, _rs in _byname.items():
    _v = INFO.get(_s)
    if not _v:
        continue
    _r = ([r for r in _rs if r["asset"] in _seen] or [r for r in _rs if "/Multiplayer/" in r["asset"]] or _rs)[0]
    _vit = _r.get("vitals") or {}
    _at = [t.split(".")[-1].lower() for t in _r.get("tags") or [] if t.startswith("Attackable.ArmorType.")
           and t.split(".")[-1] in ("Light", "Medium", "Heavy")]
    _put = {"buildTime": _r.get("time"), "supply": _r.get("supply"), "shields": _vit.get("MaxShields") or 0.0,
            "armor": _vit.get("ArmorRating") or 0.0, "armorType": _at[0] if _at else None, "speed": _r.get("speed"),
            "tags": _r.get("tags") or None}
    for _f, _x in _put.items():
        if _x is not None and _v.get(_f) != _x:
            FILE_CHANGES.append((_v["name"], _f, _v.get(_f), _x))
            _v[_f] = _x


WORKERS = {"gatherer", "seedling", "legion-labourer", "legion-build-drone", "scouting-drone", "cultivator",
           "xol-harvester", "prospector", "protectorate-build-drone", "recon-drone", "hauler"}


def cost(name):
    """(resources per unit made, 'unit' or 'hero', owner) from the library; heroes count 220 each time they are made.
    (None, None, None) for workers, buildings and anything without a cost."""
    v = INFO.get(slug(name))
    hit = LOOK.get(slug(name))
    if hit and hit[0][1] == "hero":
        return 220.0, "hero", hit[0][0]
    if not v or v.get("type") != "unit" or slug(name) in WORKERS:
        return None, None, None
    c = ((v.get("hexiteCost") or 0) + (v.get("fluxCost") or 0)) / (v.get("buildCount") or 1)
    return (c or None), "unit", v.get("faction")


def army(units):
    """Resources spent per real army unit, heroes used, and the merc company used most."""
    spend, heroes, merc = Counter(), [], Counter()
    for u in units:
        n = ALIAS.get(u["Name"].strip(), u["Name"].strip())
        hit = LOOK.get(slug(n))
        if hit and hit[0][1] == "hero":
            heroes.append(n)
        if hit and hit[0][0] not in MAIN and u["Created"]:
            merc[hit[0][0]] += u["Created"]
        v = INFO.get(slug(n))
        if not v or v.get("type") != "unit" or n in SKIP:
            continue
        c = ((v.get("hexiteCost") or 0) + (v.get("fluxCost") or 0)) / (v.get("buildCount") or 1)
        if c and u["Created"]:
            spend[n] += c * u["Created"]
    return spend, heroes, (merc.most_common(1)[0][0] if merc else "none")


def at(t, m):
    xs = [r for r in t if r["Time"] <= m * 60]
    return xs[-1] if xs and t[-1]["Time"] >= m * 60 else None


def mmss(s):
    return "-" if s is None else f"{int(s // 60)}:{int(s % 60):02d}"


def load(opp, since):
    con = sqlite3.connect(HERE / "matches.db")
    snap = con.execute("SELECT MAX(snap) FROM ladder").fetchone()[0]
    rank = dict(con.execute("SELECT pid,pos FROM ladder WHERE snap=?", (snap,)))
    names = dict(con.execute("SELECT pid,name FROM ladder WHERE snap=?", (snap,)))
    S = []
    q = """SELECT p1,p1_name,p1_fac,p2,p2_name,p2_fac,p1_won,length_s,played,x.data
           FROM games g JOIN graphs x USING(gid) WHERE played>=?"""
    for p1, n1, f1, p2, n2, f2, w1, length, played, data in con.execute(q, (since,)):
        if sorted((f1, f2)) != sorted(("Grell", opp)) or n1 == n2 or min(rank.get(p1, 10**9), rank.get(p2, 10**9)) > 500:
            continue
        d = json.loads(data)
        sc = {s["Name"]: s for s in d.get("Score", [])}
        rows = defaultdict(list)
        for r in d.get("Rows", []):
            rows[re.sub(r" \[T\d+\]$", "", r["Series"])].append(r)
        for pid, name, fac, oname, won in ((p1, n1, f1, n2, w1), (p2, n2, f2, n1, 1 - w1)):
            if fac != "Grell" or name not in sc or oname not in sc:
                continue
            tl = sorted(rows.get(name, []), key=lambda r: r["Time"])
            ot = sorted(rows.get(oname, []), key=lambda r: r["Time"])
            if len(tl) < 5 or len(ot) < 5:
                continue
            gs, gh, gm = army(sc[name]["Units"])
            os_, _, om = army(sc[oname]["Units"])
            t = {}
            for m in (3, 4, 5, 6, 7, 8, 10):
                a, b = at(tl, m), at(ot, m)
                if a and b:
                    t[m] = dict(gath=a["FluxIncome"] / 60, sup=a["Supply"] - b["Supply"],
                                mined=a["ResourcesGathered"] - b["ResourcesGathered"])
            S.append(dict(pid=pid, name=names.get(pid, name), opp=oname, date=played[:10], won=won,
                          len=length or tl[-1]["Time"], gs=gs, gt=sum(gs.values()) or 1, os=os_,
                          ot=sum(os_.values()) or 1, heroes=gh, merc=gm, omerc=om, t=t,
                          b2=next((r["Time"] for r in tl if r["ScrapIncome"] > 448), None),
                          b3=next((r["Time"] for r in tl if r["ScrapIncome"] > 784), None),
                          b4=next((r["Time"] for r in tl if r["ScrapIncome"] > 1120), None)))
    return S


def wr(xs):
    if not xs:
        return "-"
    return f"{round(100 * sum(x['won'] for x in xs) / len(xs))}% ({len(xs)}g {len({x['pid'] for x in xs})}p)"


def sh(s, u):
    return s["gs"].get(u, 0) / s["gt"]


def report(opp, since, me):
    S = load(opp, since)
    print(f"######## Grell vs {opp} since {since}, either player in top 500: {wr(S)}")
    rest = [s for s in S if s["name"] not in STARS]
    print(f"  without {' and '.join(STARS)}: {wr(rest)}")

    print("\n-- Game length")
    for lo, hi in ((0, 360), (360, 480), (480, 600), (600, 780), (780, 1020), (1020, 99999)):
        g = [s for s in S if lo <= s["len"] < hi]
        print(f"  {lo // 60}-{hi // 60 if hi < 9999 else 'end'} min: Grell {wr(g)}, losses {sum(1 for s in g if not s['won'])}")

    print("\n-- Commanders: all | without the two stars")
    for h, _ in Counter(h for s in S for h in set(s["heroes"])).most_common(8):
        print(f"  {h:12} {wr([s for s in S if h in s['heroes']]):>18} | {wr([s for s in rest if h in s['heroes']])}")
    print("-- Grell merc: all | without the two stars")
    for m, _ in Counter(s["merc"] for s in S).most_common():
        print(f"  {m:14} {wr([s for s in S if s['merc'] == m]):>18} | {wr([s for s in rest if s['merc'] == m])}")
    if opp != "Grell":
        print(f"-- {opp}'s merc (Grell win rate)")
        for m, _ in Counter(s["omerc"] for s in S).most_common(6):
            print(f"  {m:14} {wr([s for s in S if s['omerc'] == m])}")

    print("\n-- Expansions (Grell win rate by when each base starts)")
    for key, edges, cut in (("b2", (135, 180, 225, 300), 300), ("b3", (330, 420, 540), 540), ("b4", (480, 600, 720), 720)):
        lo, cells = 0, []
        for hi in edges:
            cells.append(f"{mmss(lo)}-{mmss(hi)} {wr([s for s in S if s[key] and lo <= s[key] < hi])}")
            lo = hi
        cells.append(f"none by {mmss(cut)} (game past it) {wr([s for s in S if s['len'] >= cut and not (s[key] and s[key] < cut)])}")
        print(f"  base {key[1]}: " + " | ".join(cells))

    print("\n-- Gatherers (flux income / 60), Grell win rate")
    for m in (3, 4, 5, 6, 7):
        have = [s for s in S if m in s["t"]]
        print(f"  at {m}:00: " + " | ".join(f"{k}{'+' if k == 7 else ''}: {wr([s for s in have if min(round(s['t'][m]['gath']), 7) == k])}" for k in range(1, 8)))
    print("-- Supply and mining vs opponent")
    for m in (4, 6, 8):
        have = [s for s in S if m in s["t"]]
        print(f"  {m}:00 supply even or ahead {wr([s for s in have if s['t'][m]['sup'] >= 0])} | behind {wr([s for s in have if s['t'][m]['sup'] < 0])}"
              f"   mined more {wr([s for s in have if s['t'][m]['mined'] >= 0])} | less {wr([s for s in have if s['t'][m]['mined'] < 0])}")

    print("\n-- Grell units: 10%+ of army spend | built at all | not built")
    for u in GRELL:
        if any(s["gs"].get(u) for s in S):
            print(f"  {u:16} {wr([s for s in S if sh(s, u) >= .10]):>18} | {wr([s for s in S if s['gs'].get(u)]):>18} | {wr([s for s in S if not s['gs'].get(u)])}")
    print("-- Share of army spend, Grell win rate")
    for u in ("Harbinger", "Stinger", "Corsair Rover", "Corsair Deadeye", "Skrell", "Mandragora", "Lasher"):
        cells = [f"{round(lo * 100)}-{round(hi * 100)}% {wr([s for s in S if lo <= sh(s, u) < hi])}"
                 for lo, hi in ((0, .01), (.01, .1), (.1, .2), (.2, .35), (.35, 1.01))]
        print(f"  {u:16} " + " | ".join(cells))
    core = [s for s in S if all(s["gs"].get(u) for u in ("Corsair Rover", "Stinger", "Harbinger"))]
    print(f"-- Rover + Stinger + Harbinger all built: {wr(core)}; + Deadeye {wr([s for s in core if s['gs'].get('Corsair Deadeye')])}")

    print(f"\n-- What {opp} builds (unit 15%+ of their spend): Grell win rate, and Grell units at 10%+ against it")
    for u, n in Counter(u for s in S for u in s["os"] if s["os"][u] / s["ot"] >= .15).most_common(10):
        G = [s for s in S if s["os"].get(u, 0) / s["ot"] >= .15]
        best = []
        for g in GRELL:
            w = [s for s in G if sh(s, g) >= .10]
            if len(w) >= 5:
                best.append((round(100 * sum(x["won"] for x in w) / len(w)), f"{g} {round(100 * sum(x['won'] for x in w) / len(w))}% ({len(w)})"))
        print(f"  {u:20} {n:3} games, Grell {wr(G)}; " + ", ".join(b for _, b in sorted(best, reverse=True)))

    mine = [s for s in S if s["name"] == me]
    print(f"\n-- {me} in this matchup: {sum(s['won'] for s in mine)}-{len(mine) - sum(s['won'] for s in mine)}")
    for s in sorted(mine, key=lambda s: s["date"]):
        g = "/".join(f"{s['t'][m]['gath']:.0f}" if m in s["t"] else "-" for m in (4, 6, 7))
        mix = ", ".join(f"{u} {round(100 * v / s['gt'])}" for u, v in s["gs"].most_common(4))
        print(f"  {s['date']} {'W' if s['won'] else 'L'} {mmss(s['len']):>5} vs {s['opp'][:14]:14} base2 {mmss(s['b2']):>5} base3 {mmss(s['b3']):>5}"
              f"  Gatherers 4/6/7 {g:8} supply@6 {s['t'][6]['sup'] if 6 in s['t'] else '-':>5}  {','.join(set(s['heroes']))[:14]:14} {s['merc']:13} {mix}")
    if mine:
        meds = lambda k: mmss(st.median([s[k] for s in mine if s[k]])) if any(s[k] for s in mine) else "-"
        gm = lambda m: st.median([s["t"][m]["gath"] for s in mine if m in s["t"]]) if any(m in s["t"] for s in mine) else 0
        top = [s for s in S if s["name"] != me and s["won"]]
        tm = lambda m: st.median([s["t"][m]["gath"] for s in top if m in s["t"]])
        tk = lambda k: mmss(st.median([s[k] for s in top if s[k]]))
        print(f"  your medians: base2 {meds('b2')} base3 {meds('b3')} Gatherers 4/6/7 {gm(4):.1f}/{gm(6):.1f}/{gm(7):.1f}"
              f"   | winning Grell: base2 {tk('b2')} base3 {tk('b3')} Gatherers 4/6/7 {tm(4):.1f}/{tm(6):.1f}/{tm(7):.1f}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    report(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "2026-10-03", sys.argv[3] if len(sys.argv) > 3 else "ArrivalOfTheBirds")
