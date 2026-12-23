"""Every Steam update since Early Access opened (20 July 2026), with its Versus changes word for word: next/public/d/updates.json.

J, 28 Nov 2026: "key markers for updates, and clicking the update shows you what changed, pulled from like steam what the update
was for versus". The posts come from Steam's public news feed (no sign-in, no player data). Nothing is reworded.
An update with no Versus section is kept with versus: [] so the marker can say so. A copy of the posts is kept in cache so a
feed failure leaves the last good ones.

  python -I build_updates.py           fetch, build
  python -I build_updates.py --show    also print what was read
"""
import html
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
D, CACHE = HERE / "public" / "d", HERE / "cache" / "steam_news.json"
FEED = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid=1605850&count=60&maxlength=0&feeds=steam_community_announcements"
SINCE = datetime(2026, 7, 20, tzinfo=timezone.utc)
# Picture headings: the Versus banner has had three pictures
BANNER = (
    "9930463c2b801f981b0336f67958be7dcb4fc0b6",
    "99c909ff71f2bfe0500eb20121ac301374edb2b1",
    "b8901f7510356f3ac98cff70111c0c202f65e24e",
    "b883bd1435b665b20a9ee6782fd4d8dbd84fe24c",   # Update #22+: All modes + PvE balance banner
)
# Inline faction / merc sub-banner PNGs used inside Update #21+ Versus [expand] blocks
SUB_BANNER = {
    "dda8a4c766fdf1d540c417d745bee0414ffedd9b": "All Factions",
    "9b4fb450acb47442b02f99a846b9ecdd78911f64": "Grell",
    "89a1fb906fc6f1935681e94bd254863b3c7f6fcd": "Legion",
    "e4be9531e3404595a6a5f14bc8ebfedd19aef53c": "Xol",
    "42f09790cb0c51257eb42cb536dce975aa865db4": "Protectorate",
    "1f0fb88998a957447c4caffe6f377718c26e2f78": "Endari",
    "f51810f0246111c7abb62dd10102f320f730d915": "Valkaru",
    "8c7247653cf08c87c155ac70c934c19ac6cdf6fc": "Mercenaries",
}
HEAD = re.compile(r"^(versus(/skirmish)?(/survival)?|pvp balance|pvp|pve balance|balancing)$", re.I)
KINDS = ("race", "merc", "unit", "hero", "building", "upgrade", "ability", "talent", "map")
DRONE = {"Protectorate": "recon-drone", "Xol": "xol-scouting-drone"}
PLAIN_HEADS = ("All Factions", "All modes", "PvE", "PvE Balance", "Arcadia", "General", "Balance", "Bugs/Misc")


def posts():
    try:
        req = urllib.request.Request(FEED, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            items = json.load(r)["appnews"]["newsitems"]
        if len(items) < 10:
            raise ValueError(f"only {len(items)} posts")
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(items), encoding="utf-8")
        return items, True
    except Exception as e:
        print("feed failed, using the last copy:", repr(e)[:120])
        return json.loads(CACHE.read_text(encoding="utf-8")), False


def lines(s):
    """[(kind, depth, text)] in order: h1 h2 h3, b (a bold line on its own), li, p, img (a picture), end (an [expand] closing)."""
    s = html.unescape(s).replace("\r", "")
    out, depth, buf, kind = [], 0, "", "p"

    def flush():
        nonlocal buf, kind
        t = re.sub(r"\s+", " ", buf.replace("​", "")).strip()
        if t.replace("\x01", "").replace("\x02", "").strip():
            b = re.fullmatch(r"\x01([^\x01]+)\x02:?", t)
            k = "b" if b and kind == "p" else kind
            out.append((k, depth if k == "li" else 0, re.sub(r"[\x01\x02]", "", t).strip()))
        buf, kind = "", "p"

    for tok in re.split(r"(\[/?[a-z0-9*]+(?:[ =][^\]]*)?\]|\n)", s, flags=re.I):
        m = re.fullmatch(r"\[(/?)([a-z0-9*]+)(?:[ =]([^\]]*))?\]", tok, re.I)
        if not m:
            if tok == "\n":
                if kind == "li":
                    buf += " "
                else:
                    flush()
            else:
                buf += tok
            continue
        close, tag = bool(m[1]), m[2].lower()
        if tag in ("h1", "h2", "h3"):
            if close:
                kind = "img" if kind == "img" else tag
                flush()
            else:
                flush()
                kind = tag
        elif tag == "b":
            buf += "\x02" if close else "\x01"
        elif tag == "list":
            flush()
            depth += -1 if close else 1
        elif tag == "*":
            flush()
            if not close:
                kind = "li"
        elif tag == "p":
            if kind != "li":
                flush()
        elif tag == "img" and not close:
            flush()
            out.append(("img", 0, m[3] or ""))
        elif tag == "img":
            buf = ""
        elif tag == "expand":
            flush()
            out.append(("end" if close else "exp", 0, ""))
    flush()
    return out


def cut(ls):
    """[(start, stop)] line ranges that are the Versus text."""
    got = []
    for i, (k, _, t) in enumerate(ls):
        if k == "img" and any(b in t for b in BANNER):
            if i + 1 < len(ls) and ls[i + 1][0] == "exp":
                j = next((j for j in range(i + 2, len(ls)) if ls[j][0] == "end"), len(ls))
                got.append((i + 2, j))
            else:
                j = next((j for j in range(i + 1, len(ls)) if ls[j][0] in ("end", "img", "h1")), len(ls))
                got.append((i + 1, j))
        elif k in ("h1", "h2", "h3") and HEAD.match(t.strip()):
            j = next((j for j in range(i + 1, len(ls)) if ls[j][0] in ("h1", "h2", "h3")[:int(k[1])] or ls[j][0] == "end"), len(ls))
            got.append((i + 1, j))
    return got


def sq(t):
    return re.sub(r"[^a-z0-9]", "", t.lower())


def index():
    objs = json.loads((D / "objects.json").read_text(encoding="utf-8"))
    ix = {}
    for kind in KINDS:
        for k, o in objs.get(kind, {}).items():
            names = {o["name"]}
            if o.get("merc"):
                names.update(o["name"].split(" ", 1)[1:])
            for n in names:
                ix.setdefault(sq(n), (kind, k))
    ix.pop("harvester", None)                  # every race has one: the race heading says whose
    ix.update({
        "freecorsair": ("merc", "free-corsairs"),
        "aster": ("hero", "hero-prefect-aster"),
        "rhino": ("unit", "exalted"),
        "towbot": ("unit", "tow-bot"),
        "dreadrover": ("unit", "rover"),
        "dreadsandbags": ("building", "b-dread-sandbags"),
        "moltenroller": ("unit", "roller"),
        "moltenxyther": ("unit", "xyther"),
        "moltenspectron": ("unit", "spectron"),
        "shewhostalks": ("hero", "hero-umbra"),
        "deepone": ("building", "b-merc-endari"),
    })
    return ix


# Single-word generic English prose words that must NEVER match globally without strict owner/faction context
GENERIC_STOP = {
    "armor", "range", "speed", "shield", "shields", "charge", "heal", "cloak", "sight", "mine",
    "web", "pulse", "blast", "storm", "nova", "aura", "dash", "jump", "blink", "beam", "strike",
    "slash", "shot", "bolt", "wave", "burst", "surge", "focus", "fury", "rage", "guard", "ward",
    "mark", "lock", "drop", "root", "trap", "wall", "link", "swap", "push", "pull", "warp",
    "rift", "void", "flame", "frost", "acid", "venom", "toxin", "poison", "drain", "leech",
    "spore", "creep", "mass", "core", "pod", "node", "well", "pit", "nest", "den", "hive",
    "keep", "fort", "gate", "spire", "tower", "beacon", "relay", "pylon", "turret", "bunker",
    "depot", "vault", "forge", "lab", "bay", "dock", "yard", "pad", "camp", "base", "main",
    "natural",
    # Generic English words that also happen to be entity names in objects.json
    "damage", "vitals", "transport", "phase", "unphase", "cleave", "crash", "merge", "stealth",
    "snipe", "teleport", "transform", "unload", "tunnel", "saw", "maul", "frenzy", "tempest",
    "devour", "torrent", "boulder", "eruption", "fireball", "grapple", "ravage", "thieve",
    "uproot", "paradox", "echo", "shade", "beast", "hound", "raider", "rover", "roller",
    "aegis", "havoc", "defiant", "barracks", "canyon", "ascension", "charge speed",
    "weapon range", "cooldown reduction", "t2 upgrades", "bombardment",
}
# Words that are too generic to match on race/merc block alone — they require the owning unit/hero in context
STRICT_OWNER_ONLY = {
    "charge", "jump", "stealth", "phase", "unphase", "merge", "transport", "pull", "crash",
    "unload", "tunnel", "saw", "frenzy", "cloak", "rift", "transform", "damage", "vitals",
    "charge speed", "weapon range", "cooldown reduction", "t2 upgrades", "paradox",
    "beast", "hound", "raider", "rover", "roller", "echo", "shade",
}
REF_ALIASES = {
    ("upgrade", "grell-skrelling-selfexplode"): ["Volatile Acid"],
    ("upgrade", "prot-com-range"): ["Magnetic Rifling"],
    ("upgrade", "prot-medmech-speedybuff"): ["Kinetic Mode"],
    ("building", "b-dread-sandbags"): ["Dread Sandbags"],
    ("ability", "ab-speedburst"): ["Speed Burst"],
    ("ability", "ab-leap-smash"): ["Leap Smash"],
    ("ability", "ab-ground-ripper"): ["Ground Rupper"],
    ("unit", "storm-bringer"): ["Stormbringer"],
    ("unit", "dreadnought"): ["Deadnought"],
    ("unit", "tow-bot"): ["Towbot", "Tow-bot"],
    ("unit", "clakjaw"): ["Clackjaw"],
    ("hero", "hero-umbra"): ["She Who Stalks"],
    ("hero", "hero-mera"): ["Arcadia", "Mera Arcadia", "House Arcadia"],
    ("talent", "heroxp-valkaru-t2-rockethounds"): ["Valkaru Rocket Hounds", "Rocket Hounds"],
}


def build_ref_catalog(objs):
    """Build longest-first matcher entries for exact whole-word entity tagging."""
    entries = []
    # Map entity -> metadata (race, merc, owners)
    meta_by_id = {}
    for kind in ("unit", "hero", "building", "upgrade", "ability", "talent", "map"):
        for key, o in objs.get(kind, {}).items():
            race = o.get("race")
            merc = o.get("merc")
            owners = set()
            for l in o.get("links", []):
                if l[0] in ("unit", "hero"):
                    owners.add((l[0], l[1]))
                elif l[0] == "race" and not race:
                    race = l[1]
                elif l[0] == "merc" and not merc:
                    merc = l[1]
            # Infer race/merc from owners if missing
            if not race and not merc and owners:
                for ok, okey in owners:
                    oo = objs.get(ok, {}).get(okey, {})
                    if oo.get("race"):
                        race = oo["race"]
                    if oo.get("merc"):
                        merc = oo["merc"]
            meta_by_id[(kind, key)] = {"race": race, "merc": merc, "owners": owners, "name": o["name"]}

    # Track how many entities share the same normalized name (e.g. Barracks, Performance Enhancers, Scouting Drone)
    term_map = {}
    for kind in ("unit", "hero", "building", "upgrade", "ability", "talent", "map"):
        for key, o in objs.get(kind, {}).items():
            names = [o["name"]] + list(REF_ALIASES.get((kind, key), []))
            if kind == "unit" and o.get("merc") and " " in o["name"]:
                short = o["name"].split(" ", 1)[1]
                if short and short.lower() not in ("guard",):
                    names.append(short)
            for nm in names:
                tl = nm.lower().strip()
                if not tl or tl == "harvester":
                    continue
                term_map.setdefault(tl, []).append((kind, key, nm))

    # Prefer unit/hero/building/upgrade/talent/map over same-named ability (e.g. Paradox unit vs Paradox ability)
    kind_pri = {"unit": 0, "hero": 1, "building": 2, "upgrade": 3, "talent": 4, "map": 5, "ability": 6}
    for tl, items in term_map.items():
        # Deduplicate preserving order
        seen = set()
        uniq = []
        for it in sorted(items, key=lambda x: kind_pri.get(x[0], 9)):
            if (it[0], it[1]) not in seen:
                seen.add((it[0], it[1]))
                uniq.append(it)
        # Allow optional plural 's' or possessive "'s" / "’s" (and apostrophe normalization for Loi'Kru / Cha'Kru)
        esc = re.escape(tl).replace(r"\'", "['’]").replace("'", "['’]")
        pat = re.compile(r"(?<![A-Za-z0-9])" + esc + r"(?:s|['’]s)?(?![A-Za-z0-9])", re.I)
        entries.append((len(tl), tl, pat, uniq))
    entries.sort(key=lambda e: (-e[0], e[1]))
    return entries, meta_by_id


def annotate_refs(versus, entries, meta_by_id):
    """Scan each Versus row for exact whole-word entity mentions and store deduplicated refs: [[kind, key], ...]."""
    race_names = ("Protectorate", "Grell", "Legion", "Xol")
    merc_slugs = {
        "arandi": "arandi", "cha'kru": "cha-kru", "cha’kru": "cha-kru", "chakru": "cha-kru",
        "endari": "endari", "erandi": "endari", "free corsairs": "free-corsairs", "free corsair": "free-corsairs",
        "corsair": "free-corsairs", "marran": "marran", "valkaru": "valkaru",
    }

    for b in versus:
        block_race = b["key"] if b.get("kind") == "race" else None
        block_merc = b["key"] if b.get("kind") == "merc" else None
        rows = b["rows"]
        parent_d0 = None
        parent_d1 = None

        for i, r in enumerate(rows):
            d = r["d"]
            is_note = bool(r.get("note"))
            # Track active parent entity across both d=0/d=1 and d=1/d=2 Steam formats
            if not is_note:
                if d == 0:
                    parent_d0 = (r["kind"], r["key"]) if r.get("key") else None
                    parent_d1 = None
                elif d == 1:
                    nxt = rows[i + 1] if i + 1 < len(rows) else None
                    has_children = bool(nxt and not nxt.get("note") and nxt["d"] > 1)
                    if has_children:
                        parent_d1 = (r["kind"], r["key"]) if r.get("key") else None
                    else:
                        parent_d1 = None
            active_parent = parent_d1 if d >= 2 else (parent_d0 if d == 1 else None)

            # Skip dev commentary notes except All Factions balance lines
            if is_note and b.get("head") != "All Factions":
                continue
            txt = r["t"]
            # Skip non-Versus survival boss model tweaks
            if re.search(r"\bin survival\b", txt, re.I):
                continue
            # Mask parenthetical comparative asides like "(Same as Commando)" or "(now fills an entire Strider)"
            scan_txt = re.sub(r"\((?:same as|now fills)[^)]*\)", lambda m: " " * len(m.group(0)), txt, flags=re.I)

            # Detect explicit faction/merc mentions in this row
            row_races = {rn for rn in race_names if re.search(r"(?<![A-Za-z])" + rn + r"(?![A-Za-z])", scan_txt, re.I)}
            row_mercs = {ms for kw, ms in merc_slugs.items() if re.search(r"(?<![A-Za-z])" + re.escape(kw) + r"(?![A-Za-z])", scan_txt, re.I)}

            # First pass: find all non-overlapping longest-first matches
            used = []
            matched_spans = []
            for _, tl, pat, candidates in entries:
                for m in pat.finditer(scan_txt):
                    a, z = m.span()
                    if any(not (z <= ua or a >= uz) for ua, uz in used):
                        continue
                    # Determine which candidate(s) are valid in this context
                    valid = []
                    # Entities already known in this row (primary, active parent, or earlier matched units/heroes)
                    ctx_entities = {x for x in ((r.get("kind"), r.get("key")), active_parent) if x and x[1]}
                    for _, _, prev_cands in matched_spans:
                        for pk, pkey in prev_cands:
                            if pk in ("unit", "hero"):
                                ctx_entities.add((pk, pkey))
                    for ck, ckey, _ in candidates:
                        meta = meta_by_id[(ck, ckey)]
                        c_race, c_merc, c_owners = meta["race"], meta["merc"], meta["owners"]
                        c_merc_slug = merc_slugs.get((c_merc or "").lower()) if c_merc else None
                        # Map Scouting Drone by faction when inside a race block
                        if tl == "scouting drone":
                            if block_race:
                                want = DRONE.get(block_race, "scouting-drone")
                                if ckey != want:
                                    continue
                            elif row_races:
                                wants = {DRONE.get(rr, "scouting-drone") for rr in row_races}
                                if ckey not in wants:
                                    continue
                        # Strict owner-only generic words require owner entity in context
                        if tl in STRICT_OWNER_ONLY:
                            if ck == "ability" and ckey == "ab-paradox":
                                continue
                            if c_owners:
                                if not (c_owners & ctx_entities):
                                    # Special case: Endari block Transform/Jump on 2026-07-30 under Umbra's untagged heading
                                    if block_merc == "endari" and ckey in ("ab-transform", "ab-jump") and not active_parent:
                                        pass
                                    else:
                                        continue
                            elif ck == "unit" and c_merc_slug:
                                # Short merc unit name like "Beast", "Hound", "Shade": require matching merc block or explicit merc mention
                                if not (block_merc == c_merc_slug or c_merc_slug in row_mercs):
                                    continue
                            elif ck == "unit" and c_race:
                                # Generic race unit name like "Echo", "Roller": require matching race block, explicit race, or "Fixed <Name>"
                                if not (block_race == c_race or c_race in row_races or re.match(r"^(?:fixed|molten)\b", scan_txt, re.I)):
                                    continue
                            else:
                                continue
                        elif tl in GENERIC_STOP:
                            # Generic word (like Fireball, Tempest, Overclock, Grapple, Maul, Eruption, Devour, Torrent, Barracks, etc.)
                            owner_ok = bool(c_owners and (c_owners & ctx_entities))
                            race_ok = bool(c_race and (block_race == c_race or c_race in row_races))
                            merc_ok = bool(c_merc_slug and (block_merc == c_merc_slug or c_merc_slug in row_mercs))
                            if ck == "building" and tl == "barracks":
                                if not race_ok:
                                    continue
                            elif ck in ("ability", "upgrade"):
                                if not (owner_ok or race_ok or merc_ok):
                                    continue
                                # If multiple factions/units could own it or wrong block, enforce compatibility
                                if c_owners and active_parent and active_parent not in c_owners and not any(o in ctx_entities for o in c_owners):
                                    # e.g. under Mammoth/Terror Tank, skip another unit's generic ability
                                    if active_parent[0] in ("unit", "hero") and not (tl == "devour" and "devourer" in scan_txt.lower()):
                                        continue
                            elif ck == "map":
                                # Only match generic map words like Canyon/Ascension if explicitly framed as a map
                                if not re.search(r"\bmap\b", scan_txt, re.I):
                                    continue
                            elif ck == "unit" and re.match(r"^(?:fixed|molten)\b", scan_txt, re.I):
                                pass
                            else:
                                if not (owner_ok or race_ok or merc_ok):
                                    continue
                        else:
                            # Multi-word official name or unique proper noun: still enforce faction/owner compatibility when ambiguous or conflicting!
                            if len(candidates) > 1:
                                # Ambiguous name like Performance Enhancers (thrall vs steelsworn) or Jetpack (titan vs commando/aster)
                                owner_ok = bool(c_owners and (c_owners & ctx_entities))
                                if owner_ok:
                                    pass
                                elif block_race and c_race and block_race != c_race:
                                    continue
                                else:
                                    continue
                            else:
                                # Even for unique names like "Charged Shot" (Legion Thrall), block cross-faction collision (Marran Badger)
                                if ck in ("upgrade", "ability", "talent"):
                                    if block_race and c_race and block_race != c_race and c_race not in row_races:
                                        continue
                                    if block_merc and c_race and c_race not in row_races:
                                        continue
                                    if block_race and c_merc_slug and c_merc_slug not in row_mercs:
                                        continue
                                    if block_merc and c_merc_slug and block_merc != c_merc_slug and c_merc_slug not in row_mercs:
                                        continue
                        valid.append((ck, ckey))
                    if valid:
                        used.append((a, z))
                        matched_spans.append((a, z, valid))

            # Collect deduplicated refs excluding primary row target and active parent
            primary = (r.get("kind"), r.get("key")) if r.get("key") else None
            refs = []
            seen_ref = set()
            for _, _, cands in matched_spans:
                for ck, ckey in cands:
                    pair = (ck, ckey)
                    if pair == primary or pair == active_parent or pair in seen_ref:
                        continue
                    seen_ref.add(pair)
                    refs.append([ck, ckey])
            if refs:
                r["refs"] = refs


def link(text, ix):
    s = sq(re.sub(r"^the ", "", text.strip().strip(":"), flags=re.I))
    for c in (s, s[:-1] if s.endswith("s") else s):
        if c in ix:
            return ix[c]
    return None


def starts(text, ix):
    """The thing a bullet is about, when it opens with a unit or hero's name ("Titan health 300 to 320")."""
    w = text.split()
    for n in (4, 3, 2, 1):
        if len(w) > n:
            o = link(re.sub(r"['’]s$", "", " ".join(w[:n]).rstrip("':,")), ix)
            if o and o[0] in ("unit", "hero", "building", "merc"):
                return o
    return None


def blocks(ls, ix):
    """[{head, kind?, key?, rows: [{t, d, kind?, key?, note?}]}]. d is the bullet's depth; 0 is a line naming what is under it."""
    out = [{"head": "General", "rows": []}]
    for k, d, t in ls:
        if k == "img":
            head = next((h for b, h in SUB_BANNER.items() if b in t), None)
            if head:
                o = link(head, ix)
                out.append({"head": head, **({"kind": o[0], "key": o[1]} if o else {}), "rows": []})
            continue
        if k in ("end", "exp"):
            continue
        o = link(t, ix)
        if k in ("h1", "h2", "h3") or (k == "b" and (t in PLAIN_HEADS or (o and o[0] in ("race", "merc")))):
            out.append({"head": t, **({"kind": o[0], "key": o[1]} if o else {}), "rows": []})
            continue
        row = {"t": t, "d": d}
        if k == "p" and t.startswith("- "):
            row = {"t": t[2:].strip(), "d": 1}
        elif k == "p":
            row["note"] = 1
        if "note" not in row:
            o = o or starts(row["t"], ix)
            if o and o[1] == "scouting-drone":     # three races have one
                o = ("unit", DRONE.get(out[-1].get("key"), o[1]))
            if o:
                row["kind"], row["key"] = o
        out[-1]["rows"].append(row)
    return [b for b in out if b["rows"]]


def hot_fixes(ls, ix):
    """3 October's post ends with its 2 October hot fixes, whose Gameplay and Balance lines mix Versus and co-op."""
    h = next((i for i, l in enumerate(ls) if l[2] == "10/2 Hot Fixes"), None)
    if h is None:
        return []
    sec, part = [], None
    for k, d, t in ls[h + 1:]:
        if t.startswith("## "):
            part = t[3:]
        elif k[0] == "h":
            break
        elif part in ("Gameplay", "Balance"):
            sec.append((k, d, t))
    return [{**b, "head": "2 October hot fixes (Versus and co-op together)", "mixed": True} for b in blocks(sec, ix)]


UNDOCUMENTED = {
    "1851729137113101": {
        "build": "27273718",
        "rows": [
            {
                "tag": "Versus · Global",
                "t": "7 live 1v1 slow effects switched from Multiplicitive to Division math: Grell Underground Transport (0.8x to /1.25), Xol Eradicator Launch Rollers (0.5x to /2.0), Protectorate Mera Weapon Switch (0.9x to /1.11), Arandi I'olin Singularity (0.5x to /2.0), Black Hole linger (0.5x to /2.0), Chronowarper Phase (0.7x to /1.43), and Free Corsairs Hovercraft Mine (0.5x to /2.0; plus Co-op Aster Predator Mine & Anrubic Xyther Power Discharge)",
                "refs": [
                    ["race", "Grell"],
                    ["unit", "eradicator"],
                    ["ability", "ab-launch-rollers"],
                    ["hero", "hero-mera"],
                    ["ability", "ab-weapon-switch"],
                    ["hero", "hero-i-olin"],
                    ["ability", "ab-singularity"],
                    ["ability", "ab-black-hole"],
                    ["unit", "chronowarper"],
                    ["ability", "ab-phase"],
                    ["unit", "hovercraft"],
                ],
                "bird": "A single slow on a normal unit feels identical, stacking multiple slows is weaker (diminishing returns instead of freezing to 0 speed: two 50% slows leave 33% speed instead of 0%), and slows are stronger against % speed buffs like Stim, Rally, or Speed Burst (now halving the buffed speed instead of just cancelling the bonus).",
            },
            {
                "tag": "Hotkeys",
                "t": "Added Allow Multiple Keys and Conflict singlecast / Conflict multicast toggles to the Hotkeys menu",
                "bird": "Two new hotkey buttons added alongside rapid fire that weren't in the Steam post — lets you allow multiple keys per action (manual profile edits) and choose whether non-targeted abilities sharing a key cast one or all of them.",
            },
            {
                "tag": "Co-op · Xol",
                "t": "Anrubic Replicate now triggers Forced Assimilation visual FX on cloned Forced-Assimilated units",
                "kind": "hero",
                "key": "hero-anrubic",
                "bird": "Replicated Forced-Assimilated units in Co-op now properly show the Forced Assimilation visuals instead of looking unbuffed.",
            },
            {
                "tag": "Custom Maps",
                "t": "Renamed 2 custom skirmish maps: Iron Shield 2x3/3v3 to Iron Shield // Custom, and Hillside 2x3/2v4 to The Frozen Watch // Custom",
                "bird": "Updated the custom skirmish map titles and descriptions to match their campaign missions.",
            },
        ],
    },
}


def build(show=False):
    items, fresh = posts()
    objs = json.loads((D / "objects.json").read_text(encoding="utf-8"))
    ref_entries, ref_meta = build_ref_catalog(objs)
    ix, out = index(), []
    for n in items:
        at = datetime.fromtimestamp(n["date"], timezone.utc)
        if at < SINCE:
            continue
        ls = lines(n["contents"])
        u = {"id": str(n["gid"]), "date": at.isoformat(timespec="seconds"), "title": n["title"],
             "url": f"https://steamcommunity.com/games/1605850/announcements/detail/{n['gid']}"}
        parts = cut(ls)
        hot = next((i for i, l in enumerate(ls) if l[2] == "Changelog: October 5 Hotfix"), None)
        if hot is not None:                    # 10 October's post also lists the hotfix of the 5th
            out.append({**u, "id": u["id"] + "-oct5", "date": "2026-10-05T12:00:00+00:00", "title": "Hotfix - October 5th 2026",
                        "no_time": True, "versus": [b for a, z in parts if a >= hot for b in blocks(ls[a:z], ix)]})
            parts = [p for p in parts if p[0] < hot]
        u["versus"] = [b for a, z in parts for b in blocks(ls[a:z], ix)] + hot_fixes(ls, ix)
        if u["id"] in UNDOCUMENTED:
            u["undocumented"] = UNDOCUMENTED[u["id"]]
        out.append(u)
    for u in out:
        annotate_refs(u["versus"], ref_entries, ref_meta)
        touched = {(x["kind"], x["key"]) for b in u["versus"] for x in [b, *b["rows"]] if x.get("key")}
        for b in u["versus"]:
            for r in b["rows"]:
                for rk, rkey in r.get("refs", ()):
                    touched.add((rk, rkey))
        for r in (u.get("undocumented") or {}).get("rows", ()):
            if r.get("kind") and r.get("key"):
                touched.add((r["kind"], r["key"]))
            for rk, rkey in r.get("refs", ()):
                touched.add((rk, rkey))
        u["touched"] = sorted(touched)
        if not u["versus"] and not re.match(r"(minor update|update #|hotfix|zerospace (update|hotfix|performance))", u["title"], re.I):
            u["news"] = True                   # an announcement, not an update
        u["n"] = sum(1 for b in u["versus"] for r in b["rows"] if r["d"] and not r.get("note"))
    out.sort(key=lambda u: u["date"])
    doc = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "fresh": fresh,
           "notes": ["Words are from the developers' Steam posts. date is when the post went up.",
                     "An update with an empty versus list had no Versus section."], "updates": out}
    tmp = D / "updates.json.tmp"
    tmp.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, D / "updates.json")
    for u in out:
        print(u["date"][:10], "|", u["title"][:60], "|", u["n"], "changes |", len(u["touched"]), "things |", [b["head"] for b in u["versus"]])
        for b in u["versus"] if show else ():
            print("   ##", b["head"], b.get("key"))
            for r in b["rows"]:
                print("     " + "  " * r["d"] + ("~ " if r.get("note") else "") + r["t"][:110], "->", r.get("key") or "")
    return doc


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    build("--show" in sys.argv)
