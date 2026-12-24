"""Build public/d/tournaments.json for the Spoiler-Free Wardii Cup & Tournament Hub.

Reads strictly public tournament files (no yt-dlp, no matches.db, no Stats API
player_key or SteamID joins):
  - analysis/cache/tourney-wtvzsw12/weeklies.json
  - analysis/cache/tourney-wtvzsw12/raw/yt/streams_all.json
  - analysis/cache/wardi-races-20261128/raw/WTVZSW12.html
  - analysis/cache/wardi-races-20261128/raw/chan_videos.html
  - reviews/wardi-weeklies-20261120.json
  - zsdash/static/wardi-races.json
  - site/next/public/d/ratings.json
  - site/next/public/d/casts.json
  - site/public/games.json (optional replay gid matching)
  - site/next/tournaments/*.json (extensible drop-in registry for new cups)
  - site/next/tournaments/_vods_cache.json (synced public YouTube RSS VOD cache)

By default runs a polite, rate-limited (6h), fail-safe fetch_tournaments.sync_auto()
before rebuilding so daily.py automatically picks up new/irregular Wardii Cups & VODs
without ever breaking offline or on network errors. Pass --offline to skip network,
or --fetch to bypass the 6h cooldown.

Runs stats_api/assert_clean.py --strict-public on the generated JSON.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

WEEKLIES_JSON = ROOT / "analysis" / "cache" / "tourney-wtvzsw12" / "weeklies.json"
STREAMS_JSON = ROOT / "analysis" / "cache" / "tourney-wtvzsw12" / "raw" / "yt" / "streams_all.json"
W12_HTML = ROOT / "analysis" / "cache" / "wardi-races-20261128" / "raw" / "WTVZSW12.html"
W12_VODS_HTML = ROOT / "analysis" / "cache" / "wardi-races-20261128" / "raw" / "chan_videos.html"
REVIEWS_W8_11 = ROOT / "reviews" / "wardi-weeklies-20261120.json"
WARDI_RACES = ROOT / "zsdash" / "static" / "wardi-races.json"
RATINGS_JSON = HERE / "public" / "d" / "ratings.json"
CASTS_JSON = HERE / "public" / "d" / "casts.json"
GAMES_CANDIDATES = [
    HERE / "public" / "games.json",
    ROOT / "site" / "public" / "games.json",
]
DROPIN_DIR = HERE / "tournaments"
VODS_CACHE_PATH = DROPIN_DIR / "_vods_cache.json"
OUT_PATH = HERE / "public" / "d" / "tournaments.json"
ASSERT_CLEAN = ROOT / "stats_api" / "assert_clean.py"

RACES = ("Legion", "Protectorate", "Xol", "Grell")
RACE_CODE = {"Protectorate": "P", "Grell": "G", "Legion": "L", "Xol": "X"}
CODE_RACE = {v: k for k, v in RACE_CODE.items()}

# Public Challonge display handle -> canonical public display name
CANONICAL_NAMES: dict[str, str] = {
    "yoru1358": "Yoru",
    "yoru": "Yoru",
    "elazer": "Elazer",
    "clem_sc2": "Clem",
    "clem": "Clem",
    "showtime_462": "ShoWTimE",
    "showtime": "ShoWTimE",
    "am theory": "aM TheoRy",
    "fxotheory": "aM TheoRy",
    "theory": "aM TheoRy",
    "bouhrohh": "Bouhroh",
    "bouhroh": "Bouhroh",
    "daniex24": "Daniex 24",
    "daniex 24": "Daniex 24",
    "wolle_": "Wolle",
    "wolle": "Wolle",
    "zain_x_x": "Zain",
    "zain": "Zain",
    "corsairlv": "Corsair",
    "corsair": "Corsair",
    "meggysen": "Meggy",
    "meggy": "Meggy",
    "shøker": "Shoker",
    "shoker": "Shoker",
    "albino": "not albino",
    "not albino": "not albino",
    "thomap": "thomap",
    "d@rk chicken masalah tristarcie": "D@rk Chicken Masalah TristarCie",
    "nerchio": "Nerchio",
    "aureil": "Aureil",
    "mixu": "Mixu",
    "adagramus": "Adagramus",
    "bubbas": "Bubbas",
    "arrivalofthebirds": "ArrivalOfTheBirds",
    "gensokyocartographer": "GensokyoCartographer",
    "jayxp123": "jayxp123",
    "tailss": "Tailss",
    "markus": "Markus",
    "letalex": "LetaleX",
    "cstrange": "Cstrange",
    "nightz_og": "nightz_OG",
    "groschat": "GrosChat",
    "darkbutdie": "darkbutdie",
    "souperkraze": "Souperkraze",
    "foxer": "FoxeR",
    "gbur": "GBUR",
    "shadowfury333": "Shadowfury333",
}

WEEKLY_DATES: dict[int, str] = {
    1: "2026-09-01",
    2: "2026-09-08",
    3: "2026-09-15",
    4: "2026-09-22",
    5: "2026-09-29",
    6: "2026-10-06",
    7: "2026-10-13",
    8: "2026-10-20",
    9: "2026-10-27",
    10: "2026-11-03",
    11: "2026-11-17",
    12: "2026-11-24",
    13: "2026-12-15",
    14: "2026-12-22",
}

ROUND_ORDER_RANK: dict[str, int] = {
    "Round 1": 1,
    "Round of 32": 1,
    "Round 2": 2,
    "Round of 16": 2,
    "Quarterfinal": 3,
    "Quarterfinals": 3,
    "Semifinal": 4,
    "Semifinals": 4,
    "Final": 5,
    "Grand Final": 5,
}


def canon_name(raw: str | None) -> str | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    return CANONICAL_NAMES.get(s.lower(), s)


def norm_key(name: str | None) -> str:
    if not name:
        return ""
    c = canon_name(name) or ""
    return re.sub(r"[^a-z0-9]+", "", c.lower())


def parse_start_date(start_str: str | None, weekly_num: int | None) -> str:
    if weekly_num and weekly_num in WEEKLY_DATES:
        return WEEKLY_DATES[weekly_num]
    if start_str:
        m = re.match(r"([A-Za-z]+)\s+(\d+)(?:,\s*(\d{4}))?", start_str.strip())
        if m:
            mon, day, yr = m.group(1), int(m.group(2)), int(m.group(3) or 2026)
            try:
                dt = datetime.strptime(f"{mon} {day} {yr}", "%B %d %Y")
                return dt.strftime("%Y-%m-%d")
            except ValueError:
                pass
    return "2026-09-01"


def parse_ts_seconds(evidence: str | None) -> int | None:
    if not evidence:
        return None
    m = re.search(r"\[(\d+):(\d{2})(?::(\d{2}))?\]", evidence)
    if not m:
        return None
    if m.group(3) is not None:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return int(m.group(1)) * 60 + int(m.group(2))


def extract_yt_id(url: str | None) -> str | None:
    if not url:
        return None
    m = re.search(r"(?:v=|youtu\.be/)([\w-]{11})", url)
    if m:
        return m.group(1)
    if re.fullmatch(r"[\w-]{11}", url.strip()):
        return url.strip()
    return None


def parse_vod_title_info(title: str) -> dict[str, Any]:
    """Extract (player_a, player_b, races_a, races_b, weekly_num) from a WardiTV VOD title."""
    out: dict[str, Any] = {"p1": None, "p2": None, "r1": [], "r2": [], "weekly": None}
    mw = re.search(r"Weekly\s*#?(\d+)", title, re.IGNORECASE)
    if mw:
        out["weekly"] = int(mw.group(1))
    # Pattern: "PlayerA vs PlayerB (GvL/G)"
    mm = re.match(r"^\s*([^(\-–]+?)\s+vs\.?\s+([^(\-–]+?)(?:\s*\(([^)]+)\))?(?:\s*[-–|]|$)", title, re.IGNORECASE)
    if mm:
        out["p1"] = canon_name(mm.group(1).strip())
        out["p2"] = canon_name(mm.group(2).strip())
        tag = (mm.group(3) or "").strip()
        if tag:
            # e.g. GvL/G, PvX/L, LvP, XvL/X
            mt = re.match(r"^([PGLX](?:/[PGLX])*)\s*v\s*([PGLX](?:/[PGLX])*)$", tag, re.IGNORECASE)
            if mt:
                out["r1"] = [CODE_RACE[c.upper()] for c in mt.group(1).split("/") if c.upper() in CODE_RACE]
                out["r2"] = [CODE_RACE[c.upper()] for c in mt.group(2).split("/") if c.upper() in CODE_RACE]
    return out


def parse_w12_html() -> dict[str, Any] | None:
    if not W12_HTML.exists():
        return None
    raw = W12_HTML.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"window\._initialStoreState\['TournamentStore'\]\s*=\s*(\{.*?\});", raw)
    if not m:
        return None
    ts = json.loads(m.group(1))
    t = ts.get("tournament") or {}
    rounds = ts.get("matches_by_round") or {}
    participants: dict[int, dict[str, Any]] = {}
    matches: list[dict[str, Any]] = []

    round_keys = sorted((int(k) for k in rounds.keys()))
    max_r = max(round_keys) if round_keys else 4

    def round_label(rn: int) -> str:
        if rn == max_r:
            return "Final"
        if rn == max_r - 1:
            return "Semifinal"
        if rn == max_r - 2:
            return "Quarterfinal"
        return f"Round {rn}"

    match_seq = 0
    for rn in round_keys:
        for rm in rounds[str(rn)]:
            match_seq += 1
            p1_obj = rm.get("player1") or {}
            p2_obj = rm.get("player2") or {}
            for po in (p1_obj, p2_obj):
                if po.get("id"):
                    participants[po["id"]] = {
                        "id": po["id"],
                        "seed": po.get("seed"),
                        "name": po.get("display_name"),
                    }
            scores = rm.get("scores") or []
            s_str = f"{scores[0]}-{scores[1]}" if len(scores) == 2 else None
            wid = rm.get("winner_id")
            winner = None
            if wid and wid == p1_obj.get("id"):
                winner = p1_obj.get("display_name")
            elif wid and wid == p2_obj.get("id"):
                winner = p2_obj.get("display_name")
            matches.append({
                "round": rn,
                "round_label": round_label(rn),
                "match": match_seq,
                "p1": p1_obj.get("display_name"),
                "p1_seed": p1_obj.get("seed"),
                "p2": p2_obj.get("display_name"),
                "p2_seed": p2_obj.get("seed"),
                "score": s_str,
                "winner": winner,
                "best_of": 5 if rn == max_r else 3,
                "state": rm.get("state") or "open",
            })

    return {
        "slug": "WTVZSW12",
        "url": "https://challonge.com/WTVZSW12",
        "title": "WardiTV ZeroSpace Weekly #12",
        "start": "November 24, 2026 at 5:00 PM GMT",
        "state": t.get("state") or "underway",
        "players": len(participants),
        "format": "All matches BO3, finals BO5.",
        "map_pool": "Starsand, Tenebris, Ascension, Coastal Outpost, Canyon",
        "participants": sorted(participants.values(), key=lambda x: x.get("seed") or 999),
        "matches": matches,
    }


def parse_w12_vods() -> list[dict[str, Any]]:
    if not W12_VODS_HTML.exists():
        return []
    raw = W12_VODS_HTML.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", raw, re.S)
    if not m:
        return []
    acc: list[dict[str, Any]] = []

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            if "lockupViewModel" in o:
                lk = o["lockupViewModel"]
                md = lk.get("metadata", {}).get("lockupMetadataViewModel", {})
                title = md.get("title", {}).get("content") or ""
                img_s = json.dumps(lk.get("contentImage", {}))
                ml = re.search(r'"text": "(\d+:\d+(?::\d+)?)"', img_s)
                cid = lk.get("contentId")
                if cid and title:
                    acc.append({
                        "id": cid,
                        "url": f"https://www.youtube.com/watch?v={cid}",
                        "title": title,
                        "length": ml.group(1) if ml else None,
                    })
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(json.loads(m.group(1)))
    return acc


def load_ratings() -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Return (by_norm_key -> rating_row, by_norm_key -> exact_site_profile_name)."""
    if not RATINGS_JSON.exists():
        return {}, {}
    data = json.loads(RATINGS_JSON.read_text(encoding="utf-8"))
    by_key: dict[str, dict[str, Any]] = {}
    profile_names: dict[str, str] = {}
    for pool in (data.get("active_rankings") or [], data.get("predictor_players") or []):
        for row in pool:
            nm = row.get("name")
            if not nm or nm == "name hidden":
                continue
            nk = norm_key(nm)
            if nk and nk not in by_key:
                by_key[nk] = row
                profile_names[nk] = nm
    return by_key, profile_names


def load_public_games() -> list[dict[str, Any]]:
    for cand in GAMES_CANDIDATES:
        if cand.exists():
            data = json.loads(cand.read_text(encoding="utf-8"))
            return data.get("games") or []
    return []


def compute_odds(
    r_row1: dict[str, Any] | None,
    race1: str | None,
    r_row2: dict[str, Any] | None,
    race2: str | None,
    bo: int,
) -> dict[str, Any] | None:
    if not r_row1 or not r_row2:
        return None
    eff_r1 = race1 if race1 in RACE_CODE else r_row1.get("race")
    eff_r2 = race2 if race2 in RACE_CODE else r_row2.get("race")
    c1 = RACE_CODE.get(eff_r1 or "")
    c2 = RACE_CODE.get(eff_r2 or "")
    rt1 = (r_row1.get("v" + c2) if c2 else None) or r_row1.get("overall")
    rt2 = (r_row2.get("v" + c1) if c1 else None) or r_row2.get("overall")
    if rt1 is None or rt2 is None:
        return None
    diff = float(rt1) - float(rt2)
    p_map = 1.0 / (1.0 + math.pow(10.0, -diff / 400.0))
    need = (bo // 2) + 1
    p_series = 0.0
    for losses in range(need):
        p_series += math.comb(need - 1 + losses, losses) * (p_map ** need) * ((1.0 - p_map) ** losses)
    return {
        "p1_map": round(p_map, 3),
        "p1_series": round(p_series, 3),
        "r1": int(round(rt1)),
        "r2": int(round(rt2)),
        "mu": f"{c1 or '?'}v{c2 or '?'}",
    }


def parse_score(score_str: str | None) -> tuple[int, int] | None:
    if not score_str:
        return None
    m = re.match(r"^\s*(-?\d+)\s*[-–]\s*(-?\d+)\s*$", str(score_str))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def wire_bracket_tree(matches: list[dict[str, Any]]) -> None:
    """Link each match to its feeder matches (f1, f2) in the previous round and assign exact
    top-to-bottom bracket slot indices (0 .. 2^(max_rn - rn) - 1) so the visual tree aligns
    cleanly without crossed connector lines."""
    if not matches:
        return
    by_id: dict[str, dict[str, Any]] = {m["id"]: m for m in matches}
    by_rn: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for m in matches:
        by_rn[int(m.get("rn") or 1)].append(m)

    rns = sorted(by_rn.keys())
    if not rns:
        return

    # 1. Link f1 / f2 from previous round winners
    for i in range(1, len(rns)):
        prev_ms = by_rn[rns[i - 1]]
        cur_ms = by_rn[rns[i]]
        prev_winner_to_id: dict[str, str] = {}
        for pm in prev_ms:
            w = pm.get("winner")
            if w in (1, 2):
                wp = pm.get("p1") if w == 1 else pm.get("p2")
                wn = norm_key((wp or {}).get("name"))
                if wn:
                    prev_winner_to_id[wn] = pm["id"]
        for cm in cur_ms:
            if not cm.get("f1"):
                k1 = norm_key((cm.get("p1") or {}).get("name"))
                if k1 in prev_winner_to_id:
                    cm["f1"] = prev_winner_to_id[k1]
            if not cm.get("f2"):
                k2 = norm_key((cm.get("p2") or {}).get("name"))
                if k2 in prev_winner_to_id:
                    cm["f2"] = prev_winner_to_id[k2]

    # 2. Assign geometric top-to-bottom slot index recursively backwards from the Final
    max_rn = rns[-1]
    assigned: set[str] = set()

    def assign_slot(mid: str, slot: int) -> None:
        m = by_id.get(mid)
        if not m or mid in assigned:
            return
        assigned.add(mid)
        m["slot"] = slot
        if m.get("f1"):
            assign_slot(m["f1"], slot * 2)
        if m.get("f2"):
            assign_slot(m["f2"], slot * 2 + 1)

    for idx, fm in enumerate(by_rn[max_rn]):
        assign_slot(fm["id"], idx)

    # Fallback for any unlinked matches (e.g., pending future rounds)
    for rn in reversed(rns):
        used = {m["slot"] for m in by_rn[rn] if "slot" in m}
        nxt = 0
        for m in by_rn[rn]:
            if "slot" not in m:
                while nxt in used:
                    nxt += 1
                m["slot"] = nxt
                used.add(nxt)
                nxt += 1

    # 3. Sort matches in place by (rn asc, slot asc, mn asc)
    matches.sort(key=lambda m: (int(m.get("rn") or 1), int(m.get("slot") or 0), int(m.get("mn") or 0)))


def is_walkover_score(sc: tuple[int, int] | None) -> bool:
    if not sc:
        return False
    a, b = sc
    return a < 0 or b < 0 or a >= 50 or b >= 50


def load_synced_vods(vods_cache_path: Path = VODS_CACHE_PATH) -> list[dict[str, Any]]:
    if not vods_cache_path.exists():
        return []
    try:
        doc = json.loads(vods_cache_path.read_text(encoding="utf-8"))
        vods = doc.get("vods") if isinstance(doc, dict) else doc
        return [v for v in (vods or []) if isinstance(v, dict) and v.get("id")]
    except Exception:
        return []


def build_all(
    *,
    dropin_dir: Path = DROPIN_DIR,
    vods_cache_path: Path | None = None,
) -> dict[str, Any]:
    effective_vods_cache = vods_cache_path if vods_cache_path is not None else (dropin_dir / "_vods_cache.json")
    ratings_by_key, profile_names = load_ratings()
    public_games = load_public_games()

    # Index public games by (date_str, frozenset({nk1, nk2})) and all-time by pair (newest first)
    games_by_day_pair: dict[tuple[str, frozenset[str]], list[dict[str, Any]]] = defaultdict(list)
    games_by_pair: dict[frozenset[str], list[dict[str, Any]]] = defaultdict(list)
    for g in public_games:
        dt = str(g.get("played") or "")[:10]
        k1, k2 = norm_key(g.get("p1")), norm_key(g.get("p2"))
        if dt and k1 and k2:
            pair_key = frozenset((k1, k2))
            games_by_day_pair[(dt, pair_key)].append(g)
            games_by_pair[pair_key].append(g)
    for plist in games_by_pair.values():
        plist.sort(key=lambda x: str(x.get("played") or ""), reverse=True)

    # Load _baseline.json (falling back to legacy baseline_1_12.json) when weeklies.json is absent
    baseline_path = dropin_dir / "_baseline.json"
    if not baseline_path.exists():
        baseline_path = dropin_dir / "baseline_1_12.json"
    baseline_doc = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.exists() else {}
    wdata = json.loads(WEEKLIES_JSON.read_text(encoding="utf-8")) if WEEKLIES_JSON.exists() else {}
    raw_weeklies = [ev for ev in (wdata.get("weeklies") or []) if ev.get("matches")]

    # Replace pending WTVZSW12 with actual Nov-28 bracket
    w12_actual = parse_w12_html()
    if w12_actual:
        raw_weeklies = [ev for ev in raw_weeklies if ev.get("slug") != "WTVZSW12"]
        raw_weeklies.append(w12_actual)

    # Collect stream VODs by weekly number
    stream_vods: dict[int, dict[str, Any]] = {}
    if STREAMS_JSON.exists():
        for s in json.loads(STREAMS_JSON.read_text(encoding="utf-8")):
            mw = re.search(r"Weekly\s*#?(\d+)", s.get("title") or "", re.IGNORECASE)
            if mw:
                wn = int(mw.group(1))
                vid = s.get("id")
                if vid:
                    stream_vods[wn] = {
                        "id": vid,
                        "url": f"https://www.youtube.com/watch?v={vid}",
                        "title": s.get("title"),
                        "len": s.get("length"),
                    }

    # Load detailed reviews W8-11
    w8_11_by_key: dict[tuple[int, frozenset[str], str], dict[str, Any]] = {}
    w8_11_by_pair: dict[tuple[int, frozenset[str]], dict[str, Any]] = {}
    w8_11_data = json.loads(REVIEWS_W8_11.read_text(encoding="utf-8")) if REVIEWS_W8_11.exists() else {}
    for c in w8_11_data.get("cups") or []:
        wn = c.get("n")
        sid = extract_yt_id(c.get("stream"))
        if wn and sid and wn not in stream_vods:
            stream_vods[wn] = {"id": sid, "url": f"https://www.youtube.com/watch?v={sid}", "title": f"WardiTV ZeroSpace Weekly #{wn} Stream"}

    for m in w8_11_data.get("matches") or []:
        mc = re.search(r"Weekly\s*#?(\d+)", m.get("cup") or "", re.IGNORECASE)
        if not mc:
            continue
        wn = int(mc.group(1))
        pair = frozenset((norm_key(m.get("player_a")), norm_key(m.get("player_b"))))
        rlabel = (m.get("round") or "").strip().lower()
        w8_11_by_key[(wn, pair, rlabel)] = m
        w8_11_by_pair[(wn, pair)] = m

    # Collect per-match VODs from weeklies.json + Nov28 chan_videos.html + synced _vods_cache.json
    synced_vods = load_synced_vods(effective_vods_cache)
    vod_pool: list[dict[str, Any]] = []
    seen_vod_ids: set[str] = set()
    for v in (wdata.get("vods") or []) + parse_w12_vods() + synced_vods:
        vid = extract_yt_id(v.get("url") or v.get("id"))
        title = v.get("title") or ""
        if not vid or vid in seen_vod_ids:
            continue
        if v.get("is_stream") or re.match(r"^\s*LIVE\b", title, re.IGNORECASE):
            # Stream VOD
            mw = re.search(r"Weekly\s*#?(\d+)", title, re.IGNORECASE)
            wn_s = v.get("weekly") or (int(mw.group(1)) if mw else None)
            if wn_s and int(wn_s) not in stream_vods:
                stream_vods[int(wn_s)] = {
                    "id": vid,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "title": title,
                    **({"len": v.get("length") or v.get("len")} if (v.get("length") or v.get("len")) else {}),
                }
            continue
        seen_vod_ids.add(vid)
        info = parse_vod_title_info(title)
        wn = v.get("weekly") or info["weekly"]
        vod_pool.append({
            "id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": title,
            "len": v.get("length") or v.get("len"),
            "weekly": wn,
            "p1": v.get("p1") or info["p1"],
            "p2": v.get("p2") or info["p2"],
            "r1": v.get("r1") or info["r1"],
            "r2": v.get("r2") or info["r2"],
        })

    # Index match VODs by (weekly_num, frozenset({nk1, nk2}))
    vods_by_pair: dict[tuple[int, frozenset[str]], dict[str, Any]] = {}
    for vp in vod_pool:
        if vp["weekly"] and vp["p1"] and vp["p2"]:
            pair = frozenset((norm_key(vp["p1"]), norm_key(vp["p2"])))
            vods_by_pair[(int(vp["weekly"]), pair)] = vp

    # Load wardi-races.json for verified cast-only race meta
    wr_data = json.loads(WARDI_RACES.read_text(encoding="utf-8")) if WARDI_RACES.exists() else {}
    wr_cups_by_n: dict[int, dict[str, Any]] = {int(c["n"]): c for c in (wr_data.get("cups") or [])}

    # Build events
    events: list[dict[str, Any]] = []
    all_players_set: set[str] = set()
    player_known_race: dict[str, Counter[str]] = defaultdict(Counter)

    # Seed known races from wardi-races.json or baseline_1_12.json
    for race_name, plist in (wr_data.get("players") or {}).items():
        for pname, _w, n_g in plist:
            nk = norm_key(pname)
            if nk:
                player_known_race[nk][race_name] += int(n_g)
    for pname, rcounts in (baseline_doc.get("player_races") or {}).items():
        nk = norm_key(pname)
        if nk:
            for rnm, cnt in rcounts.items():
                player_known_race[nk][rnm] += int(cnt)
    if not raw_weeklies and baseline_doc.get("events"):
        for bev in baseline_doc["events"]:
            ev_copy = json.loads(json.dumps(bev))
            for bm in ev_copy.get("matches") or []:
                for side in ("p1", "p2"):
                    nm = (bm.get(side) or {}).get("name")
                    if nm and nm != "TBD":
                        all_players_set.add(nm)
            events.append(ev_copy)

    for ev in raw_weeklies:
        slug = ev.get("slug") or ""
        m_num = re.search(r"(\d+)$", slug)
        wn = int(m_num.group(1)) if m_num else 0
        dt = parse_start_date(ev.get("start"), wn)
        raw_matches = ev.get("matches") or []
        state = ev.get("state") or "complete"

        # Normalize matches
        out_matches: list[dict[str, Any]] = []
        rounds_seen: list[str] = []

        for idx, rm in enumerate(raw_matches, start=1):
            p1_raw = rm.get("p1")
            p2_raw = rm.get("p2")
            p1_name = canon_name(p1_raw)
            p2_name = canon_name(p2_raw)
            if not p1_name and not p2_name:
                continue
            if p1_name:
                all_players_set.add(p1_name)
            if p2_name:
                all_players_set.add(p2_name)

            nk1, nk2 = norm_key(p1_name), norm_key(p2_name)
            rlabel = rm.get("round_label") or f"Round {rm.get('round', 1)}"
            if rlabel not in rounds_seen:
                rounds_seen.append(rlabel)
            bo = int(rm.get("best_of") or (5 if rlabel == "Final" else 3))

            sc_parsed = parse_score(rm.get("score"))
            walkover = is_walkover_score(sc_parsed)
            winner_name = canon_name(rm.get("winner"))
            winner_side: int | None = None
            if winner_name and p1_name and norm_key(winner_name) == nk1:
                winner_side = 1
            elif winner_name and p2_name and norm_key(winner_name) == nk2:
                winner_side = 2

            # Match detailed W8-11 data if available
            pair = frozenset((nk1, nk2))
            det = w8_11_by_key.get((wn, pair, rlabel.lower())) or w8_11_by_pair.get((wn, pair))
            det_flipped = False
            if det:
                det_a = norm_key(det.get("player_a"))
                if det_a == nk2 and det_a != nk1:
                    det_flipped = True
                if det.get("walkover"):
                    walkover = True

            # Match per-match YouTube VOD
            vod_hit = vods_by_pair.get((wn, pair))
            if not vod_hit and det:
                for src_u in det.get("sources") or []:
                    vid = extract_yt_id(src_u)
                    if vid and (wn not in stream_vods or stream_vods[wn]["id"] != vid):
                        vod_hit = {
                            "id": vid,
                            "url": f"https://www.youtube.com/watch?v={vid}",
                            "title": det.get("vod_title") or f"{p1_name} vs {p2_name}",
                            "len": None,
                            "p1": det.get("player_a"),
                            "p2": det.get("player_b"),
                            "r1": [],
                            "r2": [],
                        }
                        break

            # Determine races for p1 and p2
            r1_main: str | None = None
            r2_main: str | None = None
            r1_seq: list[str] = []
            r2_seq: list[str] = []
            how1: str | None = None
            how2: str | None = None
            games_out: list[dict[str, Any]] = []

            if det and not walkover:
                ra = det.get("race_b" if det_flipped else "race_a")
                rb = det.get("race_a" if det_flipped else "race_b")
                ha = det.get("how_b" if det_flipped else "how_a")
                hb = det.get("how_a" if det_flipped else "how_b")
                r1_main = ra if ra in RACES else None
                r2_main = rb if rb in RACES else None
                how1 = ha
                how2 = hb
                seq_a = det.get("races_by_game_b" if det_flipped else "races_by_game_a") or ""
                seq_b = det.get("races_by_game_a" if det_flipped else "races_by_game_b") or ""
                r1_seq = [c for c in seq_a.split("/") if c in CODE_RACE]
                r2_seq = [c for c in seq_b.split("/") if c in CODE_RACE]
                for g in det.get("games") or []:
                    ga = g.get("race_b" if det_flipped else "race_a")
                    gb = g.get("race_a" if det_flipped else "race_b")
                    ma = g.get("merc_b" if det_flipped else "merc_a")
                    mb = g.get("merc_a" if det_flipped else "merc_b")
                    gw = canon_name(g.get("winner"))
                    gw_side = 1 if (gw and norm_key(gw) == nk1) else 2 if (gw and norm_key(gw) == nk2) else None
                    g_obj: dict[str, Any] = {
                        "n": int(g.get("game") or len(games_out) + 1),
                        "r1": ga if ga in RACES else r1_main,
                        "r2": gb if gb in RACES else r2_main,
                        "w": gw_side,
                    }
                    if g.get("map"):
                        g_obj["map"] = g["map"]
                    if ma:
                        g_obj["m1"] = ma
                    if mb:
                        g_obj["m2"] = mb
                    ts = parse_ts_seconds(g.get("evidence"))
                    if ts is not None and not g.get("order_unknown"):
                        g_obj["ts"] = ts
                    games_out.append(g_obj)

            # Supplement races from VOD title if still missing (e.g. W1-7, W12)
            if vod_hit and (not r1_main or not r2_main):
                vp1_k = norm_key(vod_hit.get("p1"))
                v_flipped = vp1_k == nk2 and vp1_k != nk1
                vr1 = vod_hit.get("r2" if v_flipped else "r1") or []
                vr2 = vod_hit.get("r1" if v_flipped else "r2") or []
                if not r1_main and vr1:
                    r1_main = vr1[0]
                    how1 = "stated"
                    r1_seq = [RACE_CODE[x] for x in vr1 if x in RACE_CODE]
                if not r2_main and vr2:
                    r2_main = vr2[0]
                    how2 = "stated"
                    r2_seq = [RACE_CODE[x] for x in vr2 if x in RACE_CODE]

            # Fallback race from ratings.json or cast history (marked as "ladder"/"known")
            rr1 = ratings_by_key.get(nk1)
            rr2 = ratings_by_key.get(nk2)
            if not r1_main:
                if player_known_race.get(nk1):
                    r1_main = player_known_race[nk1].most_common(1)[0][0]
                    how1 = "known"
                elif rr1 and rr1.get("race") in RACES:
                    r1_main = rr1["race"]
                    how1 = "ladder"
            if not r2_main:
                if player_known_race.get(nk2):
                    r2_main = player_known_race[nk2].most_common(1)[0][0]
                    how2 = "known"
                elif rr2 and rr2.get("race") in RACES:
                    r2_main = rr2["race"]
                    how2 = "ladder"

            # If games_out is empty and we have a real non-walkover score, create compact game slots
            if not games_out and sc_parsed and not walkover:
                s1, s2 = sc_parsed
                total_g = s1 + s2
                if 1 <= total_g <= bo:
                    for gi in range(1, total_g + 1):
                        games_out.append({
                            "n": gi,
                            "r1": r1_main,
                            "r2": r2_main,
                            "w": None,
                        })

            # Try conservative public replay gid matching from games.json
            day_hits = games_by_day_pair.get((dt, pair)) or []
            if day_hits and games_out:
                used_gids: set[str] = set()
                for go in games_out:
                    for dg in day_hits:
                        if dg["gid"] in used_gids:
                            continue
                        # Verify race match if known
                        d1_is_p1 = norm_key(dg.get("p1")) == nk1
                        df1 = dg.get("f1") if d1_is_p1 else dg.get("f2")
                        df2 = dg.get("f2") if d1_is_p1 else dg.get("f1")
                        if go.get("r1") and df1 and go["r1"] != df1:
                            continue
                        if go.get("r2") and df2 and go["r2"] != df2:
                            continue
                        go["gid"] = str(dg["gid"])
                        if not go.get("map") and dg.get("map"):
                            go["map"] = dg["map"]
                        used_gids.add(str(dg["gid"]))
                        break

            # Pre-match Aligulac Win Odds from ratings.json
            odds = compute_odds(rr1, r1_main, rr2, r2_main, bo)

            def pack_player(
                name: str | None,
                nk: str,
                seed: Any,
                race: str | None,
                rseq: list[str],
                how: str | None,
                rrow: dict[str, Any] | None,
            ) -> dict[str, Any]:
                if not name:
                    return {"name": "TBD"}
                obj: dict[str, Any] = {"name": name}
                pkey = profile_names.get(nk)
                if pkey and pkey != name:
                    obj["key"] = pkey
                if seed is not None:
                    obj["seed"] = int(seed)
                if race:
                    obj["race"] = race
                if len(set(rseq)) > 1:
                    obj["seq"] = "/".join(rseq)
                if how and how in ("heard", "stated", "inferred", "guess", "ladder", "known"):
                    obj["how"] = how
                if rrow and rrow.get("overall") is not None:
                    obj["rating"] = int(round(rrow["overall"]))
                return obj

            m_obj: dict[str, Any] = {
                "id": f"{slug.lower()}-r{rm.get('round', 1)}-m{rm.get('match', idx)}",
                "round": rlabel,
                "rn": int(rm.get("round") or ROUND_ORDER_RANK.get(rlabel, 1)),
                "mn": int(rm.get("match") or idx),
                "bo": bo,
                "p1": pack_player(p1_name, nk1, rm.get("p1_seed"), r1_main, r1_seq, how1, rr1),
                "p2": pack_player(p2_name, nk2, rm.get("p2_seed"), r2_main, r2_seq, how2, rr2),
                "score": list(sc_parsed) if (sc_parsed and not walkover) else None,
                "winner": winner_side,
                "walkover": walkover,
                "cast": bool(vod_hit or (det and det.get("cast_on_stream"))),
            }
            if odds:
                m_obj["odds"] = odds
            if vod_hit:
                m_obj["vod"] = {
                    "id": vod_hit["id"],
                    "title": vod_hit["title"],
                    **({"len": vod_hit["len"]} if vod_hit.get("len") else {}),
                }
            if games_out:
                m_obj["games"] = games_out

            # Bonus: link recent public ladder replays between these two players (clearly labeled as ladder, not tournament)
            h2h_hits = games_by_pair.get(pair) or []
            if h2h_hits:
                m_obj["h2h"] = [
                    {
                        "gid": str(hg["gid"]),
                        "map": hg.get("map") or "",
                        "date": str(hg.get("played") or "")[:10],
                        **({"len": int(hg["len"])} if hg.get("len") else {}),
                    }
                    for hg in h2h_hits[:3]
                ]

            out_matches.append(m_obj)

        # Wire exact parent->feeder bracket tree links (f1, f2) and top-to-bottom geometric slot positions
        wire_bracket_tree(out_matches)

        # Find champion & runner-up from Final
        final_m = next((x for x in reversed(out_matches) if x["round"] == "Final"), None)
        champion_obj = None
        if final_m and final_m.get("winner") in (1, 2):
            w_p = final_m["p1"] if final_m["winner"] == 1 else final_m["p2"]
            l_p = final_m["p2"] if final_m["winner"] == 1 else final_m["p1"]
            sc = final_m.get("score")
            sc_txt = f"{max(sc)}–{min(sc)}" if sc else None
            champion_obj = {
                "name": w_p["name"],
                **({"key": w_p["key"]} if w_p.get("key") else {}),
                "race": w_p.get("race"),
                "runner_up": l_p["name"],
                **({"runner_up_key": l_p["key"]} if l_p.get("key") else {}),
                "runner_up_race": l_p.get("race"),
                "score": sc_txt,
            }

        # Event cast race counts from wardi-races.json
        wr_cup = wr_cups_by_n.get(wn)
        ev_races = None
        if wr_cup:
            ev_races = {
                "races": wr_cup.get("races") or {},
                "share": wr_cup.get("share") or {},
                "mirrors": wr_cup.get("mirrors", 0),
            }

        map_pool = [m.strip() for m in str(ev.get("map_pool") or "").split(",") if m.strip()]
        ev_obj: dict[str, Any] = {
            "id": slug.lower(),
            "slug": slug,
            "num": wn,
            "series": "WardiTV ZeroSpace Weekly",
            "title": f"WardiTV ZeroSpace Weekly #{wn}" if wn else ev.get("title"),
            "short": f"Weekly #{wn}" if wn else ev.get("title"),
            "date": dt,
            "caster": "warditv",
            "status": "complete" if (champion_obj is not None) else state,
            "players_count": int(ev.get("players") or len(ev.get("participants") or [])),
            "format": ev.get("format") or "All matches BO3, finals BO5.",
            "map_pool": map_pool,
            "bracket_url": ev.get("url") or f"https://challonge.com/{slug}",
            "stream_vod": stream_vods.get(wn),
            "champion": champion_obj,
            "race_meta": ev_races,
            "rounds": rounds_seen,
            "matches": out_matches,
        }
        events.append(ev_obj)

    # Merge any extensible drop-in tournament JSON files from site/next/tournaments/*.json
    try:
        import fetch_tournaments as _ft  # type: ignore[import-not-found]
    except Exception:
        _ft = None

    if dropin_dir.is_dir():
        by_id = {e["id"]: i for i, e in enumerate(events)}
        for fp in sorted(dropin_dir.glob("*.json")):
            if fp.name.startswith("_") or fp.name == "baseline_1_12.json":
                continue
            try:
                custom = json.loads(fp.read_text(encoding="utf-8"))
            except Exception as exc:
                print(f"[warn] skipping invalid drop-in {fp.name}: {exc}", file=sys.stderr)
                continue
            items = custom if isinstance(custom, list) else [custom]
            for item in items:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                if not (item.get("matches") or []):
                    continue

                # Flexible VOD matching from synced YouTube cache (handles delayed VODs & special cups)
                matched_stream_vod = None
                matched_pair_vods: dict[frozenset[str], dict[str, Any]] = {}
                if _ft is not None and synced_vods:
                    matched_stream_vod, matched_pair_vods = _ft.match_vods_to_event(item, synced_vods)
                if matched_stream_vod and not item.get("stream_vod"):
                    item["stream_vod"] = matched_stream_vod
                elif not item.get("stream_vod") and item.get("num") and int(item["num"]) in stream_vods:
                    item["stream_vod"] = stream_vods[int(item["num"])]

                # Enrich drop-in matches with canonical names, profile keys, ratings, races, VODs, h2h & Aligulac odds
                for m in item.get("matches") or []:
                    if not isinstance(m, dict):
                        continue
                    for side in ("p1", "p2"):
                        pobj = m.get(side)
                        if not isinstance(pobj, dict):
                            m[side] = {"name": "TBD"}
                            continue
                        nm = canon_name(pobj.get("name")) or "TBD"
                        pobj["name"] = nm
                        if nm == "TBD":
                            continue
                        all_players_set.add(nm)
                        nk = norm_key(nm)
                        pkey = profile_names.get(nk)
                        if pkey and pkey != nm and not pobj.get("key"):
                            pobj["key"] = pkey
                        rr = ratings_by_key.get(nk)
                        if rr and rr.get("overall") is not None and pobj.get("rating") is None:
                            pobj["rating"] = int(round(rr["overall"]))

                    k1 = norm_key((m.get("p1") or {}).get("name"))
                    k2 = norm_key((m.get("p2") or {}).get("name"))
                    pair = frozenset((k1, k2)) if (k1 and k2 and k1 != "tbd" and k2 != "tbd") else None

                    # Attach synced VOD + stated races if missing
                    if pair and not m.get("vod"):
                        vhit = matched_pair_vods.get(pair)
                        if not vhit and item.get("num"):
                            vhit = vods_by_pair.get((int(item["num"]), pair))
                        if vhit:
                            m["cast"] = True
                            m["vod"] = {
                                "id": vhit["id"],
                                "title": vhit["title"],
                                **({"len": vhit["len"]} if vhit.get("len") else {}),
                            }
                            vp1_k = norm_key(vhit.get("p1"))
                            v_flip = vp1_k == k2 and vp1_k != k1
                            vr1 = vhit.get("r2" if v_flip else "r1") or []
                            vr2 = vhit.get("r1" if v_flip else "r2") or []
                            if vr1 and not m["p1"].get("race"):
                                m["p1"]["race"] = vr1[0]
                                m["p1"]["how"] = "stated"
                            if vr2 and not m["p2"].get("race"):
                                m["p2"]["race"] = vr2[0]
                                m["p2"]["how"] = "stated"

                    # Fallback races from cast history or ladder ratings if still missing
                    for side, nk in (("p1", k1), ("p2", k2)):
                        pobj = m[side]
                        if pobj.get("name") == "TBD" or pobj.get("race"):
                            continue
                        if player_known_race.get(nk):
                            pobj["race"] = player_known_race[nk].most_common(1)[0][0]
                            pobj["how"] = "known"
                        elif ratings_by_key.get(nk) and ratings_by_key[nk].get("race") in RACES:
                            pobj["race"] = ratings_by_key[nk]["race"]
                            pobj["how"] = "ladder"

                    if not m.get("odds") and pair:
                        od = compute_odds(
                            ratings_by_key.get(k1),
                            m["p1"].get("race"),
                            ratings_by_key.get(k2),
                            m["p2"].get("race"),
                            int(m.get("bo") or 3),
                        )
                        if od:
                            m["odds"] = od

                    if pair and not m.get("h2h"):
                        h2h_hits = games_by_pair.get(pair) or []
                        if h2h_hits:
                            m["h2h"] = [
                                {
                                    "gid": str(hg["gid"]),
                                    "map": hg.get("map") or "",
                                    "date": str(hg.get("played") or "")[:10],
                                    **({"len": int(hg["len"])} if hg.get("len") else {}),
                                }
                                for hg in h2h_hits[:3]
                            ]

                wire_bracket_tree(item.get("matches") or [])

                # Refresh champion race/key metadata from enriched Final match
                final_m = next((x for x in reversed(item.get("matches") or []) if x.get("round") == "Final"), None)
                if final_m and final_m.get("winner") in (1, 2):
                    w_p = final_m["p1"] if final_m["winner"] == 1 else final_m["p2"]
                    l_p = final_m["p2"] if final_m["winner"] == 1 else final_m["p1"]
                    ch = item.get("champion")
                    if not isinstance(ch, dict):
                        sc = final_m.get("score")
                        ch = {
                            "name": w_p["name"],
                            "race": w_p.get("race"),
                            "runner_up": l_p["name"],
                            "runner_up_race": l_p.get("race"),
                            "score": f"{max(sc)}–{min(sc)}" if sc else None,
                        }
                        item["champion"] = ch
                    else:
                        if not ch.get("race") and w_p.get("race"):
                            ch["race"] = w_p["race"]
                        if not ch.get("runner_up_race") and l_p.get("race"):
                            ch["runner_up_race"] = l_p["race"]
                    if w_p.get("key") and not ch.get("key"):
                        ch["key"] = w_p["key"]
                    if l_p.get("key") and not ch.get("runner_up_key"):
                        ch["runner_up_key"] = l_p["key"]
                    item["status"] = "complete"

                eid = str(item["id"]).lower()
                item["id"] = eid
                if eid in by_id:
                    # Never allow a drop-in with fewer completed matches to downgrade a verified event
                    existing_ev = events[by_id[eid]]
                    old_done = sum(1 for x in (existing_ev.get("matches") or []) if x.get("winner") in (1, 2))
                    new_done = sum(1 for x in (item.get("matches") or []) if x.get("winner") in (1, 2))
                    if new_done >= old_done:
                        # Preserve any verified race_meta / stream_vod from baseline if omitted on drop-in
                        if existing_ev.get("race_meta") and not item.get("race_meta"):
                            item["race_meta"] = existing_ev["race_meta"]
                        if existing_ev.get("stream_vod") and not item.get("stream_vod"):
                            item["stream_vod"] = existing_ev["stream_vod"]
                        events[by_id[eid]] = item
                else:
                    by_id[eid] = len(events)
                    events.append(item)

    # Sort events newest first (by date desc, num desc)
    events.sort(key=lambda e: (e.get("date") or "", int(e.get("num") or 0)), reverse=True)

    # Compute overall summary + champion history + race meta
    total_series = 0
    total_maps = 0
    vods_matched = 0
    titles_by_race: Counter[str] = Counter()
    finals_by_race: Counter[str] = Counter()
    champions: list[dict[str, Any]] = []

    for e in events:
        for m in e.get("matches") or []:
            if not m.get("walkover") and (m.get("score") or m.get("winner")):
                total_series += 1
                if m.get("score"):
                    total_maps += sum(m["score"])
            if m.get("vod"):
                vods_matched += 1
        ch = e.get("champion")
        if ch:
            if ch.get("race") in RACES:
                titles_by_race[ch["race"]] += 1
                finals_by_race[ch["race"]] += 1
            if ch.get("runner_up_race") in RACES:
                finals_by_race[ch["runner_up_race"]] += 1
            champions.append({
                "id": e["id"],
                "short": e["short"],
                "date": e["date"],
                "winner": ch["name"],
                **({"key": ch["key"]} if ch.get("key") else {}),
                "race": ch.get("race"),
                "runner_up": ch.get("runner_up"),
                "runner_up_race": ch.get("runner_up_race"),
                "score": ch.get("score"),
            })
        elif e.get("status") == "underway":
            final_m = next((x for x in reversed(e.get("matches") or []) if x.get("round") == "Final"), None)
            if final_m:
                champions.append({
                    "id": e["id"],
                    "short": e["short"],
                    "date": e["date"],
                    "winner": None,
                    "pending": f"{final_m['p1']['name']} vs {final_m['p2']['name']}",
                    "status": "underway",
                })

    # Aggregate verified cast-only race meta (from wardi-races.json, else baseline_1_12.json) + live titles/finals
    base_rm = baseline_doc.get("race_meta") or {}
    race_totals: dict[str, dict[str, Any]] = {
        r: {"w": 0, "n": 0, "share": 0, "titles": titles_by_race[r], "finals": finals_by_race[r], "top": []}
        for r in RACES
    }
    total_share_slots = 0
    cups_timeline: list[dict[str, Any]] = []
    for c in sorted((wr_data.get("cups") or []), key=lambda x: int(x.get("n") or 0)):
        wn_c = int(c.get("n") or 0)
        cup_sh_total = sum(int((c.get("share") or {}).get(r) or 0) for r in RACES)
        cup_races: dict[str, Any] = {}
        for r in RACES:
            pair_wn = (c.get("races") or {}).get(r) or [0, 0]
            cw, cn = int(pair_wn[0]), int(pair_wn[1])
            race_totals[r]["w"] += cw
            race_totals[r]["n"] += cn
            sh = int((c.get("share") or {}).get(r) or 0)
            race_totals[r]["share"] += sh
            total_share_slots += sh
            cup_races[r] = {
                "w": cw,
                "n": cn,
                "wr": round(100.0 * cw / cn, 1) if cn > 0 else None,
                "pick": round(100.0 * sh / cup_sh_total, 1) if cup_sh_total > 0 else 0.0,
                "slots": sh,
            }
        cups_timeline.append({
            "n": wn_c,
            "short": f"#{wn_c}",
            "date": WEEKLY_DATES.get(wn_c, ""),
            "slots": cup_sh_total,
            "races": cup_races,
        })

    for r in RACES:
        rt = race_totals[r]
        rt["wr"] = round(100.0 * rt["w"] / rt["n"], 1) if rt["n"] > 0 else None
        rt["pick_pct"] = round(100.0 * rt["share"] / total_share_slots, 1) if total_share_slots > 0 else None
        top_raw = (wr_data.get("players") or {}).get(r) or []
        rt["top"] = [
            {
                "name": canon_name(p[0]) or p[0],
                "w": int(p[1]),
                "n": int(p[2]),
            }
            for p in top_raw[:3]
        ]

    # Check if Aureil casts count exists
    aureil_count = 0
    if CASTS_JSON.exists():
        try:
            aureil_count = len((json.loads(CASTS_JSON.read_text(encoding="utf-8"))).get("casts") or [])
        except Exception:
            aureil_count = 0

    payload: dict[str, Any] = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "schema": "tournaments_v1",
        "privacy_lane": "LANE_B_PUBLIC_NAMED_ONLY",
        "casters": {
            "warditv": {
                "name": "WardiTV",
                "channel": "WardiTV ZeroSpace",
                "youtube": "https://www.youtube.com/@WardiTV",
                "youtube_zs": "https://www.youtube.com/@WardiTVZS",
                "sub": "https://www.youtube.com/@WardiTV?sub_confirmation=1",
                "twitch": "https://www.twitch.tv/wardiii",
                "tagline": "Weekly ZeroSpace open cups cast live on Twitch & uploaded to YouTube.",
            },
            "aureil": {
                "name": "Aureil Casts",
                "youtube": "https://www.youtube.com/@AureilCasts",
                "sub": "https://www.youtube.com/@AureilCasts?sub_confirmation=1",
                "casts_count": aureil_count,
            },
        },
        "summary": {
            "events_total": len(events),
            "events_completed": sum(1 for e in events if e.get("status") == "complete"),
            "series_total": total_series,
            "maps_total": total_maps,
            "vods_matched": vods_matched,
            "unique_players": len(all_players_set),
            "champions": champions,
        },
        "race_meta": (
            {
                **base_rm,
                "races": {
                    r: {
                        **(base_rm.get("races", {}).get(r) or race_totals[r]),
                        "titles": titles_by_race[r],
                        "finals": finals_by_race[r],
                    }
                    for r in RACES
                },
            }
            if (not wr_data and base_rm)
            else {
                "source": "WardiTV ZeroSpace Weeklies #1–#12 (cast games, non-mirrors)",
                "cast_games": int(wr_data.get("games") or 0),
                "races": race_totals,
                "cups": cups_timeline,
                "matchups": wr_data.get("matchups") or [],
            }
        ),
        "events": events,
    }
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="build_tournaments.py",
        description="Build public/d/tournaments.json with optional fail-safe Wardii Cup auto-sync.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Skip live fetch_tournaments.sync_auto() and build strictly from local caches/drop-ins.",
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="Force a live fetch_tournaments.sync_auto(force=True) ignoring the 6-hour cooldown.",
    )
    args = parser.parse_args(argv)

    DROPIN_DIR.mkdir(parents=True, exist_ok=True)

    # Polite, rate-limited, fail-safe auto-sync (default when called by daily.py; skipped with --offline)
    if not args.offline:
        try:
            import fetch_tournaments  # type: ignore[import-not-found]
            fetch_tournaments.sync_auto(force=bool(args.fetch))
        except Exception as exc:
            print(f"[build_tournaments] sync_auto skipped (non-fatal): {type(exc).__name__}: {exc}")

    payload = build_all()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    tmp = OUT_PATH.with_name(OUT_PATH.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(OUT_PATH)

    size_kb = OUT_PATH.stat().st_size / 1024.0
    s = payload["summary"]
    print(
        f"[build_tournaments] wrote {OUT_PATH.name}: {size_kb:.1f} KB | "
        f"events={s['events_total']} ({s['events_completed']} complete) | "
        f"series={s['series_total']} | maps={s['maps_total']} | "
        f"players={s['unique_players']} | vods={s['vods_matched']}"
    )
    if size_kb >= 250.0:
        print(f"[build_tournaments] ERROR: output {size_kb:.1f} KB exceeds 250 KB budget!", file=sys.stderr)
        return 1

    # Strict public privacy & secret lint
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", str(ASSERT_CLEAN), "--strict-public", str(OUT_PATH)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    print(proc.stdout.strip())
    if proc.stderr.strip():
        print(proc.stderr.strip(), file=sys.stderr)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
