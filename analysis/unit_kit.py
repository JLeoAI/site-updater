"""What a unit can really do in the live game: its own abilities, the upgrades its building offers, and (for mercs) the
merc talents and top bar. Everything else in the game files that merely shares the unit's name is cut, test or co-op
content and must never be claimed.

Why this exists (J, 25 Nov 2026: "Lol deadeye doesn't have crippling shot. Work out exactly how you made this wrong
decision. This can't keep happening"): an agent told J the Corsair Deadeye has Crippling Shot, and listed Sharpshooter
upgrades (Hot Shot, Fast Reload...), by grepping data.json.gz for assets named like the unit. The game files hold those
assets, but nothing in the game offers them. The live wiring is:
  - abilities a unit is born with: the unit's CDO.InnateAbilities
  - upgrades: the unit's production research item (RI_Troop_*) CDO.AppliedUpgrades
  - merc talents: the merc faction's CDO.DeckInfo.FactionResearchTree; merc top bar: CDO.DeckInfo.TopBarAbilities
Checked against: Rhino -> Maul, Hallowed Strike; Behemoth -> Colossal Maw, Sacrifice; Sharpshooter -> Firing
Position only; Deadeye -> nothing; all four agree with the zerospace.fr wiki export.

Use: python3 -I analysis/unit_kit.py Deadeye "Sharpshooter" Behemoth
     add --json for machine output.
"""
import gzip
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAME = os.path.join(ROOT, "game_files")
WIKI_GLOB = os.environ.get("ZS_WIKI_GLOB", "")


def latest_build():
    # .dev marks a beta-branch snapshot (game_files.mark_branch): the live game's kit comes from the newest public build
    builds = [d for d in os.listdir(GAME) if d.isdigit() and os.path.isfile(os.path.join(GAME, d, "data.json.gz"))
              and not os.path.exists(os.path.join(GAME, d, ".dev"))]
    return os.path.join(GAME, max(builds, key=int))


def short(ref):
    """'/Game/Nova/.../RI_X.RI_X_C' or 'RI_X_C' -> 'RI_X'"""
    return re.sub(r"_C$", "", str(ref).split(".")[-1].split("/")[-1])


class Kit:
    def __init__(self, build=None):
        self.build = build or latest_build()
        d = json.load(gzip.open(os.path.join(self.build, "data.json.gz"), "rt", encoding="utf-8"))
        self.M = d["merged"]
        self.by_name = {}
        for k in self.M:
            self.by_name.setdefault(k.split("/")[-1], k)
        units = json.load(open(os.path.join(self.build, "units.json"), encoding="utf-8"))
        self.units = list(units.values()) if isinstance(units, dict) else units
        wikis = sorted(glob.glob(WIKI_GLOB))
        self.wiki, self.wiki_short, self.wiki_factions = {}, {}, set()
        if wikis:
            for f in glob.glob(wikis[-1] + "/*/*/*.json") + glob.glob(wikis[-1] + "/*.json"):
                try:
                    r = json.load(open(f, encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(r, dict) or not r.get("asset"):
                    continue
                self.wiki.setdefault(r["asset"], []).append(r)
                self.wiki_short[short(r["asset"])] = r
                if r.get("kind") == "mercenary" or f.count("/") == wikis[-1].count("/") + 1:
                    self.wiki_factions.add(short(r["asset"]))

    def cdo(self, name):
        k = self.by_name.get(short(name))
        return (self.M.get(k) or {}).get("CDO") or {} if k else {}

    def describe(self, name):
        c, w = self.cdo(name), self.wiki_short.get(short(name)) or {}
        what = c.get("Description") or c.get("ShortDescription") or w.get("description") or ""
        for k, v in (w.get("values") or {}).items():   # the game text keeps {placeholders}; the wiki export holds the numbers
            what = what.replace("{" + k + "}", str(v))
        cost = {short(k).replace("import:RTS", "").replace("ResourceType", "").lower(): v
                for k, v in (c.get("ResearchCost") or {}).items() if v}
        return {"id": short(name), "title": c.get("Title"), "what": re.sub(r"<br>|\s*\n\s*", " ", what) or None,
                "cost": cost or None, "research_s": c.get("ResearchTime"),
                "pick_one_of": c.get("LocalMutualExclusionTag") or None}

    ALIAS = {"rhino": "exalted"}   # players' names for units whose game name differs

    def find_unit(self, q):
        ql = self.ALIAS.get(q.lower(), q.lower())
        hits = [u for u in self.units if ql == (u.get("name") or "").lower()] or \
               [u for u in self.units if ql in (u.get("name") or "").lower()]
        return hits

    def merc_faction(self, research):
        """the playable merc faction that recruits this unit (old and co-op factions list the same units: skip them)"""
        rs, found = short(research), []
        for k, rec in self.M.items():
            if "/Archetypes_Factions/" not in "/" + k:
                continue
            deck = ((rec.get("CDO") or {}).get("DeckInfo") or {})
            if any(short(x) == rs for x in deck.get("Research") or []):
                found.append((k, deck))
        live = [f for f in found if short(f[0]) in self.wiki_factions]
        return (live or found or [(None, None)])[0]

    def kit(self, u):
        asset, research = u.get("asset"), u.get("research")
        innate = [self.describe(a) for a in (self.cdo(asset).get("InnateAbilities") or []) if a]
        upgrades = [self.describe(a) for a in (self.cdo(research).get("AppliedUpgrades") or []) if a]
        out = {"unit": u.get("name"), "asset": asset, "build": os.path.basename(self.build),
               "abilities": innate, "upgrades": upgrades}
        fk, deck = self.merc_faction(research)
        if fk:
            talents = []
            for i, layer in enumerate((deck.get("FactionResearchTree") or {}).get("Layers") or []):
                for r in layer.get("Researches") or []:
                    if r.get("Research"):
                        talents.append(dict(self.describe(r["Research"]), level=i + 1))
            out["merc"] = {"faction": fk.split("/")[-1], "talents": talents,
                           "topbar": [self.describe(t) for t in deck.get("TopBarAbilities") or [] if t]}
        # the trap: same-name assets nothing in the game offers
        real = {x["id"] for x in innate + upgrades} | {short(research), short(asset)}
        if "merc" in out:
            real |= {x["id"] for x in out["merc"]["talents"] + out["merc"]["topbar"]}
        real |= {short(self.cdo(x).get("GrantAbilityCached") or self.cdo(x).get("GrantAbility") or "") for x in list(real)}   # the ability a real item grants
        stems = {re.sub(r"^(RI_)?Troop_(Legion_|Empire_)?", "", short(x)).replace("_", "").lower() for x in (asset, research)}
        stems = {s[:-1] for s in stems if len(s) >= 6}   # drop the last letter: the files spell DreadSniper as DreadSnipe too
        cut = []
        for k in self.M:
            n = k.split("/")[-1]
            if not (n.startswith("RI_") or "Abilit" in n) or n in real:
                continue
            if any(st in n.replace("_", "").lower() for st in stems):
                t = self.cdo(n).get("Title")
                cut.append(f"{n}" + (f' ("{t}")' if t else ""))
        out["in_files_not_in_game"] = sorted(cut)
        w = self.wiki.get(research) or []
        if w:
            out["wiki_abilities"] = sorted({a.get("name") for r in w for a in r.get("abilities") or []})
        return out


def show(o):
    print(f"\n## {o['unit']}  ({o['asset']}, game build {o['build']})")
    for label, key in (("Abilities it is born with", "abilities"), ("Upgrades its building offers", "upgrades")):
        rows = o[key]
        print(f"  {label}: " + ("none" if not rows else ""))
        for r in rows:
            extra = " | ".join(x for x in (f"cost {r['cost']}" if r["cost"] else "",
                                            f"{r['research_s']:g} s" if r["research_s"] else "",
                                            "pick one of " + ", ".join(r["pick_one_of"]) if r["pick_one_of"] else "") if x)
            print(f"    - {r['title'] or r['id']}: {r['what'] or ''}" + (f"  [{extra}]" if extra else ""))
    if "merc" in o:
        m = o["merc"]
        print(f"  Faction {m['faction']}: talents by level")
        for t in m["talents"]:
            print(f"    - level {t['level']}: {t['title'] or t['id']}: {t['what'] or ''}")
        for t in m["topbar"]:
            print(f"    - top bar: {t['title'] or t['id']}: {t['what'] or ''}")
    if "wiki_abilities" in o:
        print(f"  Wiki agrees? its abilities: {o['wiki_abilities'] or 'none'}")
    if o["in_files_not_in_game"]:
        print("  NEVER CLAIM (in the files, offered nowhere in the game):")
        for c in o["in_files_not_in_game"]:
            print(f"    x {c}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:                 # the nightly run calls every analysis script bare: that is not a failure (was exit 1 nightly)
        print(__doc__)
        sys.exit(0)
    K = Kit()
    res = []
    for q in args:
        hits = K.find_unit(q)
        if not hits:
            print(f"\n## {q}: no unit by that name in units.json")
            continue
        for u in hits[:3]:
            res.append(K.kit(u))
    if "--json" in sys.argv:
        print(json.dumps(res, indent=1, ensure_ascii=False))
    else:
        for o in res:
            show(o)
