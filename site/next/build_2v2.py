"""Build compact public 2v2 analytics and extra Ranked Mode Leaderboards for arrivalofthereplays.com.

Writes two strictly public, atomic-swapped JSON files:
  - site/next/public/d/twovtwo.json      (2v2 team comps, synergy lift, cross-race unit/healing/merc
                                          breakdowns, 2v2 maps, pair matchups — target <= 110 KB raw / <= 28 KB gzip)
  - site/next/public/d/mode_boards.json  (Ranked 2v2, Free For All when active, Ranked 1vAI, Ranked 2vAI
                                          Top 100 leaderboards — target <= 85 KB raw / <= 22 KB gzip)

Strict Privacy & Discretion Firewall:
  - NEVER writes SteamIDs (7656119...), 40+ hex hashes, local paths, or presigned S3 URLs.
  - NEVER writes internal tooling or vendor terms into public JSON.
  - Masks any player name whose FNV-1a 32-bit hash appears in meta.json hidden list.
  - Atomic .tmp swap; preserves previous good mode_boards.json if upstream rankings cannot be reached.

Usage:
  python3 -X utf8 -I site/next/build_2v2.py
"""

from __future__ import annotations

import gzip
import json
import os
import re
import site
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Support running under `python -I` when duckdb lives in user site-packages.
try:
    import duckdb  # noqa: F401
except ImportError:
    _usp = site.getusersitepackages()
    if _usp and _usp not in sys.path:
        sys.path.append(_usp)
    import duckdb  # noqa: F401

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PARQUET_DIR = ROOT / "stats_api" / "parquet"
DIM_LOOKUPS = ROOT / "stats_api" / "dim_lookups.json"
ALIASES_PARQUET = ROOT / "stats_api" / "dim_unit_aliases.parquet"
UNITS_JSON = HERE / "public" / "d" / "units.json"
META_JSON = HERE / "public" / "d" / "meta.json"
OUT_2V2 = HERE / "public" / "d" / "twovtwo.json"
OUT_BOARDS = HERE / "public" / "d" / "mode_boards.json"

RANKINGS_BASE = "https://playzerospace.com/api/rankings"
HEADERS = {"User-Agent": "ArrivalOfTheReplays-bot/1.0", "Accept": "application/json"}
REQUEST_DELAY_SEC = 0.3
REQUEST_TIMEOUT_SEC = 15

RACES = ("Grell", "Legion", "Protectorate", "Xol")
ALL_PAIRS = tuple((RACES[i], RACES[j]) for i in range(len(RACES)) for j in range(i, len(RACES)))
HARVESTERS = frozenset({"gatherer", "prospector", "legion labourer", "xol harvester"})
HERO_NAMES = frozenset({
    "vynthra", "prefect aster", "mera", "galavax", "kraegar", "inquisitress",
    "anrubic", "xyther", "i'olin", "mondar & torq", "mondar and torq", "hel",
})

# Display names and verified existing art assets for the 4 active 2v2 maps.
MAP_META: dict[str, tuple[str, str]] = {
    "Bravery_2v2": ("Bravery", "/static/game/keyart/war-machine.webp"),
    "Pathfinder_2v2": ("Pathfinder", "/static/game/keyart/desert-horizon.webp"),
    "Plains_2v2": ("Plains", "/static/game/keyart/strider-depot.webp"),
    "Clover_2v2": ("Clover", "/static/game/keyart/teal-planet-close.webp"),
}

MODE_SPECS: list[dict[str, Any]] = [
    {
        "key": "2v2",
        "board": "Ldr_MMR_2v2",
        "label": "Ranked 2v2",
        "shortLabel": "Ranked 2v2",
        "pages": 2,
    },
    {
        "key": "ffa",
        "board": "Ldr_MMR_FFA",
        "label": "Free For All",
        "shortLabel": "Free For All",
        "pages": 2,
    },
    {
        "key": "1vai",
        "board": "Ldr_MMR_1vAI",
        "label": "Ranked 1vAI",
        "shortLabel": "1vAI",
        "pages": 2,
    },
    {
        "key": "2vai",
        "board": "Ldr_MMR_2vAI",
        "label": "Ranked 2v2 vs AI",
        "shortLabel": "2vAI",
        "pages": 2,
    },
]

STEAM_RE = re.compile(r"7656119\d{10}")
HEX40_RE = re.compile(r"\b[0-9a-fA-F]{40,}\b")
S3_RE = re.compile(r"amazonaws\.com|X-Amz-Signature|PortraitURL|LeagueMedalURL|BorderURL", re.I)
DISCRETION_RE = re.compile(r"\b(?:starlance|marv|parquet|server-side|pending|lookup)\b", re.I)
RANKED_RE = re.compile(r"([\d,]+)\s+ranked", re.I)
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

SCAN_WORDS = (
    "uploader", "127.0.0.1", "photoshop:", "gpslatitude", "player_key",
) + tuple(w.strip().lower() for w in re.split(r"[\r\n,;]+", os.environ.get("SCAN_EXTRA_WORDS", "")) if w.strip())


def _fnv1a_32(text: str) -> str:
    h = 2166136261
    for b in text.encode("utf-8"):
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return f"{h:08x}"


def _load_hidden_hashes() -> set[str]:
    try:
        meta = json.loads(META_JSON.read_text(encoding="utf-8"))
        return set(meta.get("hidden") or [])
    except Exception:
        return set()


def _clean_name(raw: Any, hidden: set[str]) -> str:
    name = CTRL_RE.sub("", str(raw or "")).strip()
    if not name:
        return "Player"
    if len(name) > 64:
        name = name[:64].rstrip()
    if hidden and _fnv1a_32(name) in hidden:
        return "name hidden"
    low = name.lower()
    if (
        STEAM_RE.search(name)
        or HEX40_RE.search(name)
        or S3_RE.search(name)
        or DISCRETION_RE.search(name)
        or any(w in low for w in SCAN_WORDS)
    ):
        return "Player"
    return name


def _norm_faction_name(raw: Any, fac_map: dict[str, str]) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    hit = fac_map.get(s.lower())
    if hit:
        return hit
    for r in RACES:
        if r.lower() in s.lower():
            return r
    return ""


def _verify_clean(serialized: str, label: str) -> None:
    if STEAM_RE.search(serialized):
        raise ValueError(f"PRIVACY FAIL ({label}): SteamID detected")
    if HEX40_RE.search(serialized):
        raise ValueError(f"PRIVACY FAIL ({label}): 40+ hex hash detected")
    if S3_RE.search(serialized):
        raise ValueError(f"PRIVACY FAIL ({label}): S3 field detected")
    m = DISCRETION_RE.search(serialized)
    if m:
        raise ValueError(f"DISCRETION FAIL ({label}): blocked word {m.group(0)!r} detected")
    low = serialized.lower()
    for w in SCAN_WORDS:
        if w in low:
            raise ValueError(f"PRIVACY FAIL ({label}): scan word {w!r} detected")


def _write_atomic(path: Path, payload: dict[str, Any]) -> tuple[float, float]:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    _verify_clean(text, path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    raw_bytes = text.encode("utf-8")
    return len(raw_bytes) / 1024.0, len(gzip.compress(raw_bytes, compresslevel=9)) / 1024.0


def _median(vals: list[float | int]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    n = len(s)
    return float(s[n // 2]) if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def _pair_key(r1: str, r2: str) -> str:
    a, b = sorted((r1, r2))
    return f"{a}+{b}"


def build_twovtwo(now_iso: str, fac_map: dict[str, str], flag_map: dict[str, str], sub_map: dict[str, str], free_spawns: set[str]) -> dict[str, Any]:
    con = duckdb.connect()
    con.execute("SET memory_limit='1500MB'; SET threads=4;")
    pq = PARQUET_DIR.as_posix()

    # Load public units allow-list (strictly public Versus units from units.json)
    pub_raw = json.loads(UNITS_JSON.read_text(encoding="utf-8"))
    pub_list = pub_raw["units"] if isinstance(pub_raw, dict) else pub_raw
    pub_by_name: dict[str, dict[str, Any]] = {}
    for u in pub_list:
        nm = str(u.get("name") or "").strip()
        if nm:
            pub_by_name[nm.lower()] = u

    aliases = con.execute(
        f"SELECT raw_name_lower, canonical_name FROM read_parquet('{ALIASES_PARQUET.as_posix()}')"
    ).fetchall()
    alias_map = {str(a).strip().lower(): str(c).strip() for a, c in aliases if a and c}

    def norm_race(ff: Any, fac: Any) -> str | None:
        if ff is not None and str(ff) in flag_map:
            return flag_map[str(ff)]
        if fac:
            return fac_map.get(str(fac).strip().lower())
        return None

    def norm_merc(sub: Any) -> str | None:
        if not sub:
            return None
        return sub_map.get(str(sub).strip().lower())

    def norm_combat_unit(raw: Any) -> dict[str, Any] | None:
        if not raw:
            return None
        lo = str(raw).strip().lower()
        canon = alias_map.get(lo, str(raw).strip())
        u = pub_by_name.get(canon.lower()) or pub_by_name.get(lo)
        if not u:
            return None
        un_lo = u["name"].lower()
        if un_lo in free_spawns or un_lo in HARVESTERS:
            return None
        if DISCRETION_RE.search(u["name"]) or DISCRETION_RE.search(str(u.get("key") or "")):
            return None
        if u.get("role") in ("worker", "building"):
            return None
        return u

    # 1. Pull all clean 2v2 human-vs-human matches (>=90s, 4 human rows, 2 winners, 2 losers, <=2 teams, 0 AI)
    match_rows = con.execute(f"""
    WITH cand AS (
        SELECT match_key
        FROM read_parquet('{pq}/match_history/*.parquet')
        WHERE game_mode IN ('2v2', 'custom') AND duration_seconds >= 90
        GROUP BY match_key
        HAVING count(*) = 4
           AND sum(CASE WHEN won THEN 1 ELSE 0 END) = 2
           AND sum(CASE WHEN NOT won THEN 1 ELSE 0 END) = 2
    ),
    mp_dedup AS (
        SELECT match_key, player_key,
               any_value(teamid) AS teamid,
               any_value(faction) AS faction,
               any_value(subfaction) AS subfaction,
               bool_or(coalesce(isai, false)) AS isai
        FROM read_parquet('{pq}/match_players/*.parquet')
        WHERE match_key IN (SELECT match_key FROM cand)
        GROUP BY match_key, player_key
    ),
    bad_team AS (
        SELECT match_key
        FROM mp_dedup
        GROUP BY match_key
        HAVING count(DISTINCT teamid) > 2 OR bool_or(isai)
    ),
    mcp_dedup AS (
        SELECT match_key, player_key,
               max(damage) AS damage,
               max(absorbed) AS absorbed,
               max(healed) AS healed,
               max(spent) AS spent,
               max(resources_lost) AS res_lost,
               max(kills) AS kills,
               max(created) AS created,
               max(lost) AS lost
        FROM read_parquet('{pq}/match_chart_players/*.parquet')
        WHERE match_key IN (SELECT match_key FROM cand)
        GROUP BY match_key, player_key
    )
    SELECT mh.match_key, mh.player_key, mh.game_mode, mh.map_name, mh.duration_seconds,
           mh.won, mh.faction_flags, mh.started_at,
           mp.faction, mp.subfaction,
           mcp.damage, mcp.absorbed, mcp.healed, mcp.spent, mcp.res_lost, mcp.kills, mcp.created, mcp.lost
    FROM cand
    JOIN read_parquet('{pq}/match_history/*.parquet') mh USING (match_key)
    LEFT JOIN mp_dedup mp ON mh.match_key = mp.match_key AND mh.player_key = mp.player_key
    LEFT JOIN mcp_dedup mcp ON mh.match_key = mcp.match_key AND mh.player_key = mcp.player_key
    WHERE mh.match_key NOT IN (SELECT match_key FROM bad_team)
    """).fetchall()

    by_match: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
    for r in match_rows:
        by_match[r[0]].append(r)

    # 2. Pull unit chart records for those same matches
    unit_rows = con.execute(f"""
    WITH cand AS (
        SELECT match_key
        FROM read_parquet('{pq}/match_history/*.parquet')
        WHERE game_mode IN ('2v2', 'custom') AND duration_seconds >= 90
        GROUP BY match_key
        HAVING count(*) = 4
           AND sum(CASE WHEN won THEN 1 ELSE 0 END) = 2
           AND sum(CASE WHEN NOT won THEN 1 ELSE 0 END) = 2
    ),
    mp_dedup AS (
        SELECT match_key, player_key, any_value(teamid) AS teamid, bool_or(coalesce(isai, false)) AS isai
        FROM read_parquet('{pq}/match_players/*.parquet')
        WHERE match_key IN (SELECT match_key FROM cand)
        GROUP BY match_key, player_key
    ),
    bad_team AS (
        SELECT match_key FROM mp_dedup GROUP BY match_key HAVING count(DISTINCT teamid) > 2 OR bool_or(isai)
    )
    SELECT u.match_key, u.player_key, u.unit,
           max(u.damage) AS dmg, max(u.absorbed) AS abs, max(u.kills) AS kills,
           max(u.created) AS cr, max(u.lost) AS lost
    FROM read_parquet('{pq}/match_chart_units/*.parquet') u
    WHERE u.match_key IN (SELECT match_key FROM cand)
      AND u.match_key NOT IN (SELECT match_key FROM bad_team)
    GROUP BY u.match_key, u.player_key, u.unit
    """).fetchall()
    # 3. 2v2 vs AI (game_mode = '2vai') live summary, top Faction comps & carry units (bot=FALSE)
    vsai_summary_row = con.execute(f"""
    WITH m2ai AS (
        SELECT match_key, MIN(started_at) AS started_at, BOOL_OR(won) AS won
        FROM read_parquet('{pq}/match_history/*.parquet')
        WHERE game_mode = '2vai' AND duration_seconds >= 60
        GROUP BY match_key
    )
    SELECT COUNT(*), MIN(started_at), MAX(started_at),
           SUM(CASE WHEN won THEN 1 ELSE 0 END)
    FROM m2ai
    """).fetchone()

    vsai_comp_rows = con.execute(f"""
    WITH m2ai AS (
        SELECT match_key, BOOL_OR(won) AS won
        FROM read_parquet('{pq}/match_history/*.parquet')
        WHERE game_mode = '2vai' AND duration_seconds >= 60
        GROUP BY match_key
        HAVING COUNT(*) = 2 AND COUNT(DISTINCT player_key) = 2
    ),
    mp AS (
        SELECT mh.match_key, mh.player_key, mh.faction_flags, m2.won,
               ANY_VALUE(p.faction) AS faction
        FROM read_parquet('{pq}/match_history/*.parquet') mh
        JOIN m2ai m2 ON mh.match_key = m2.match_key
        LEFT JOIN read_parquet('{pq}/match_players/*.parquet') p
          ON mh.match_key = p.match_key AND mh.player_key = p.player_key
        WHERE mh.game_mode = '2vai'
        GROUP BY 1, 2, 3, 4
    )
    SELECT match_key, player_key, won, faction_flags, faction
    FROM mp
    """).fetchall()

    vsai_unit_rows = con.execute(f"""
    WITH m2ai AS (
        SELECT match_key, BOOL_OR(won) AS won
        FROM read_parquet('{pq}/match_history/*.parquet')
        WHERE game_mode = '2vai' AND duration_seconds >= 60
        GROUP BY match_key
    ),
    per_mu AS (
        SELECT u.match_key, m2.won, u.unit,
               SUM(COALESCE(u.damage, 0)) AS dmg,
               SUM(COALESCE(u.kills, 0)) AS kills,
               SUM(COALESCE(u.created, 0)) AS cr
        FROM read_parquet('{pq}/match_chart_units/*.parquet') u
        JOIN read_parquet('{pq}/match_chart_players/*.parquet') p
          ON u.match_key = p.match_key AND u.series = p.series
        JOIN m2ai m2 ON u.match_key = m2.match_key
        WHERE NOT COALESCE(p.bot, FALSE)
          AND u.unit IS NOT NULL
          AND TRIM(u.unit) != ''
          AND (COALESCE(u.damage, 0) > 0 OR COALESCE(u.created, 0) > 0)
        GROUP BY 1, 2, 3
    )
    SELECT unit, COUNT(*) AS runs, SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins,
           AVG(dmg) AS avg_dmg, AVG(kills) AS avg_kills
    FROM per_mu
    GROUP BY 1
    """).fetchall()
    con.close()

    # Build vsAi payload
    vsai_by_m: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
    for r in vsai_comp_rows:
        vsai_by_m[str(r[0])].append(r)
    vsai_pair_acc: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for mk, rows_m in vsai_by_m.items():
        if len(rows_m) != 2:
            continue
        r0 = norm_race(rows_m[0][3], rows_m[0][4])
        r1 = norm_race(rows_m[1][3], rows_m[1][4])
        if not r0 or not r1:
            continue
        pk = _pair_key(r0, r1)
        vsai_pair_acc[pk][1] += 1
        if rows_m[0][2]:
            vsai_pair_acc[pk][0] += 1
    vsai_comps_out = [
        {
            "pair": pk,
            "races": pk.split("+"),
            "games": n,
            "clearRate": round(100.0 * w / n, 1),
        }
        for pk, (w, n) in vsai_pair_acc.items()
        if n >= 15
    ]
    vsai_comps_out.sort(key=lambda x: (-x["clearRate"], -x["games"]))

    vsai_u_acc: dict[str, dict[str, Any]] = {}
    for raw_u, runs, wins, avg_dmg, avg_kills in vsai_unit_rows:
        u = norm_combat_unit(raw_u)
        if not u:
            continue
        un = u["name"]
        rec = vsai_u_acc.get(un)
        ri = int(runs)
        wi = int(wins)
        if not rec:
            vsai_u_acc[un] = {
                "name": un,
                "key": u["key"],
                "race": u.get("race") or u.get("merc") or "",
                "runs": ri,
                "wins": wi,
                "dmgSum": float(avg_dmg or 0) * ri,
                "killsSum": float(avg_kills or 0) * ri,
            }
        else:
            rec["runs"] += ri
            rec["wins"] += wi
            rec["dmgSum"] += float(avg_dmg or 0) * ri
            rec["killsSum"] += float(avg_kills or 0) * ri
    vsai_units_out = []
    for rec in vsai_u_acc.values():
        if rec["runs"] < 30:
            continue
        vsai_units_out.append({
            "name": rec["name"],
            "key": rec["key"],
            "race": rec["race"],
            "runs": rec["runs"],
            "clearRate": round(100.0 * rec["wins"] / rec["runs"], 1),
            "avgDmg": int(round(rec["dmgSum"] / rec["runs"])),
            "avgKills": round(rec["killsSum"] / rec["runs"], 1),
        })
    vsai_units_out.sort(key=lambda x: (-x["avgDmg"], -x["runs"]))
    vsai_tot = int(vsai_summary_row[0] or 0) if vsai_summary_row else 0
    vsai_wins = int(vsai_summary_row[3] or 0) if vsai_summary_row else 0
    vs_ai_out = {
        "totalMatches": vsai_tot,
        "clearRate": round(100.0 * vsai_wins / vsai_tot, 1) if vsai_tot else None,
        "activeFrom": str(vsai_summary_row[1])[:10] if vsai_summary_row and vsai_summary_row[1] else "",
        "activeThrough": str(vsai_summary_row[2])[:10] if vsai_summary_row and vsai_summary_row[2] else "",
        "topComps": vsai_comps_out[:10],
        "topCarryUnits": vsai_units_out[:12],
    }

    # Index unit rows by (match_key, player_key)
    units_by_mp: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for mk, pk, raw_u, dmg, ab, kills, cr, lost in unit_rows:
        u = norm_combat_unit(raw_u)
        if not u:
            continue
        if (cr or 0) <= 0 and (dmg or 0) <= 0:
            continue
        un = u["name"]
        rec = units_by_mp[(mk, pk)].get(un)
        if not rec:
            units_by_mp[(mk, pk)][un] = {
                "name": un,
                "key": u["key"],
                "race": u.get("race") or "",
                "isHero": un.lower() in HERO_NAMES or str(u.get("key") or "").startswith("hero-"),
                "dmg": float(dmg or 0),
                "abs": float(ab or 0),
                "kills": int(kills or 0),
                "cr": int(cr or 0),
                "lost": int(lost or 0),
            }
        else:
            rec["dmg"] += float(dmg or 0)
            rec["abs"] += float(ab or 0)
            rec["kills"] += int(kills or 0)
            rec["cr"] += int(cr or 0)
            rec["lost"] += int(lost or 0)

    # Aggregate 2v2 stats
    total_matches = 0
    ranked_matches = 0
    custom_matches = 0
    chart_matches = 0
    all_durs: list[int] = []
    all_players: set[str] = set()
    dates: list[str] = []

    # Solo race baseline (non-mirror matches where opposing team composition differs)
    race_base = {r: {"w": 0, "n": 0, "allN": 0} for r in RACES}

    # Per-comp stats (all 10 pairs)
    comp_acc: dict[str, dict[str, Any]] = {}
    for a, b in ALL_PAIRS:
        pk = f"{a}+{b}"
        comp_acc[pk] = {
            "key": pk,
            "races": [a, b],
            "isMirror": a == b,
            "n": 0,
            "w": 0,
            "nmN": 0,
            "nmW": 0,
            "durs": [],
            "players": set(),
            "buckets": [[0, 0], [0, 0], [0, 0]],  # [w, n] for 0-8m, 8-15m, 15m+ (non-mirror)
            "bucketsAll": [[0, 0], [0, 0], [0, 0]],
        }

    # Map stats
    map_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "durs": [], "pairs": defaultdict(lambda: [0, 0])}
    )

    # Pair vs Pair matchups (non-mirror)
    pair_vs: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])

    # Merc stats (overall, per-pair, and ranked 2v2 merc pair synergies)
    merc_all: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    pair_merc: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    ranked_merc_pairs: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])

    # Chart metrics per (self_race, ally_race)
    ally_chart: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "w": 0, "dmg": 0.0, "abs": 0.0, "heal": 0.0, "allyHeal": 0.0, "spent": 0.0, "resLost": 0.0}
    )
    # Also overall race chart baseline (across ALL allies) for delta computation
    race_chart_all: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "dmg": 0.0, "abs": 0.0, "heal": 0.0, "spent": 0.0, "resLost": 0.0}
    )

    # Unit stats inside each pair & cross-ally unit combos
    pair_units: dict[str, dict[tuple[str, str], dict[str, Any]]] = defaultdict(dict)
    pair_unit_combos: dict[str, dict[tuple[tuple[str, str, str], tuple[str, str, str]], dict[str, Any]]] = defaultdict(dict)
    global_unit_combos: dict[tuple[tuple[str, str, str], tuple[str, str, str]], dict[str, Any]] = {}

    for mk, plist in by_match.items():
        if len(plist) != 4:
            continue
        winners = [p for p in plist if p[5]]
        losers = [p for p in plist if not p[5]]
        if len(winners) != 2 or len(losers) != 2:
            continue
        w_races = [norm_race(p[6], p[8]) for p in winners]
        l_races = [norm_race(p[6], p[8]) for p in losers]
        if any(r is None for r in w_races + l_races):
            continue

        total_matches += 1
        gm = str(plist[0][2] or "")
        if gm == "2v2":
            ranked_matches += 1
        else:
            custom_matches += 1

        dur = int(plist[0][4] or 0)
        all_durs.append(dur)
        dt = plist[0][7]
        if dt is not None:
            dates.append(str(dt)[:10])

        b_idx = 0 if dur < 480 else (1 if dur < 900 else 2)
        wp = _pair_key(w_races[0], w_races[1])  # type: ignore[arg-type]
        lp = _pair_key(l_races[0], l_races[1])  # type: ignore[arg-type]
        same_comp_match = wp == lp

        raw_map = str(plist[0][3] or "Unknown")
        map_acc[raw_map]["n"] += 1
        map_acc[raw_map]["durs"].append(dur)

        has_match_chart = all(p[10] is not None for p in plist)
        if has_match_chart:
            chart_matches += 1

        for team_rows, t_races, t_pair, won in ((winners, w_races, wp, True), (losers, l_races, lp, False)):
            ca = comp_acc[t_pair]
            ca["n"] += 1
            if won:
                ca["w"] += 1
            ca["durs"].append(dur)
            ca["bucketsAll"][b_idx][1] += 1
            if won:
                ca["bucketsAll"][b_idx][0] += 1
            if not same_comp_match:
                ca["nmN"] += 1
                if won:
                    ca["nmW"] += 1
                ca["buckets"][b_idx][1] += 1
                if won:
                    ca["buckets"][b_idx][0] += 1
                map_acc[raw_map]["pairs"][t_pair][1] += 1
                if won:
                    map_acc[raw_map]["pairs"][t_pair][0] += 1

            # Track ranked 2v2 teammate Mercenary pair synergy
            if gm == "2v2":
                tm0 = norm_merc(team_rows[0][9])
                tm1 = norm_merc(team_rows[1][9])
                if tm0 and tm1:
                    mpk = (tm0, tm1) if tm0 <= tm1 else (tm1, tm0)
                    ranked_merc_pairs[mpk][1] += 1
                    if won:
                        ranked_merc_pairs[mpk][0] += 1

            for idx, p in enumerate(team_rows):
                pk_id = str(p[1])
                all_players.add(pk_id)
                ca["players"].add(pk_id)
                r_self = t_races[idx]
                r_ally = t_races[1 - idx]
                ally = team_rows[1 - idx]
                race_base[r_self]["allN"] += 1  # type: ignore[index]
                if not same_comp_match:
                    race_base[r_self]["n"] += 1  # type: ignore[index]
                    if won:
                        race_base[r_self]["w"] += 1  # type: ignore[index]

                mc = norm_merc(p[9])
                if mc:
                    merc_all[mc][1] += 1
                    if won:
                        merc_all[mc][0] += 1
                    pair_merc[t_pair][mc][1] += 1
                    if won:
                        pair_merc[t_pair][mc][0] += 1

                # Chart telemetry (both players present)
                if p[10] is not None and ally[10] is not None:
                    dmg = float(p[10] or 0)
                    ab = float(p[11] or 0)
                    heal = float(p[12] or 0)
                    spent = float(p[13] or 0)
                    rlost = float(p[14] or 0)
                    a_heal = float(ally[12] or 0)
                    ac = ally_chart[(r_self, r_ally)]  # type: ignore[index]
                    ac["n"] += 1
                    if won:
                        ac["w"] += 1
                    ac["dmg"] += dmg
                    ac["abs"] += ab
                    ac["heal"] += heal
                    ac["allyHeal"] += a_heal
                    ac["spent"] += spent
                    ac["resLost"] += rlost

                    rc = race_chart_all[r_self]  # type: ignore[index]
                    rc["n"] += 1
                    rc["dmg"] += dmg
                    rc["abs"] += ab
                    rc["heal"] += heal
                    rc["spent"] += spent
                    rc["resLost"] += rlost

                # Per-unit stats inside this comp
                u_map = units_by_mp.get((mk, pk_id))
                if u_map:
                    for un, ust in u_map.items():
                        if ust["cr"] < 1 and ust["dmg"] < 500:
                            continue
                        uk = (r_self, un)  # type: ignore[assignment]
                        rec = pair_units[t_pair].get(uk)
                        if not rec:
                            rec = {
                                "race": r_self,
                                "unit": un,
                                "key": ust["key"],
                                "isHero": ust["isHero"],
                                "n": 0,
                                "w": 0,
                                "dmg": 0.0,
                                "abs": 0.0,
                                "cr": 0,
                                "lost": 0,
                                "players": set(),
                            }
                            pair_units[t_pair][uk] = rec
                        rec["n"] += 1
                        if won:
                            rec["w"] += 1
                        rec["dmg"] += ust["dmg"]
                        rec["abs"] += ust["abs"]
                        rec["cr"] += ust["cr"]
                        rec["lost"] += ust["lost"]
                        rec["players"].add(pk_id)

            # Cross-ally combat unit combos (both allies have chart units)
            p0, p1 = team_rows[0], team_rows[1]
            u0_map = units_by_mp.get((mk, str(p0[1])))
            u1_map = units_by_mp.get((mk, str(p1[1])))
            if u0_map and u1_map:
                u0s = [
                    (t_races[0], st["name"], st["key"])
                    for st in u0_map.values()
                    if st["dmg"] >= 1500 or st["cr"] >= 2 or st["isHero"]
                ]
                u1s = [
                    (t_races[1], st["name"], st["key"])
                    for st in u1_map.values()
                    if st["dmg"] >= 1500 or st["cr"] >= 2 or st["isHero"]
                ]
                seen_k: set[Any] = set()
                team_sig = tuple(sorted((str(p0[1]), str(p1[1]))))
                for a_u in u0s:
                    for b_u in u1s:
                        ck = tuple(sorted((a_u, b_u)))
                        if ck in seen_k:
                            continue
                        seen_k.add(ck)
                        for bucket in (pair_unit_combos[t_pair], global_unit_combos):
                            crec = bucket.get(ck)
                            if not crec:
                                crec = {"w": 0, "n": 0, "teams": set(), "pair": t_pair}
                                bucket[ck] = crec
                            crec["n"] += 1
                            if won:
                                crec["w"] += 1
                            crec["teams"].add(team_sig)

        if not same_comp_match:
            pair_vs[(wp, lp)][0] += 1
            pair_vs[(wp, lp)][1] += 1
            pair_vs[(lp, wp)][1] += 1

    # Compute race baselines
    total_player_slots = sum(v["allN"] for v in race_base.values()) or 1
    race_baselines: dict[str, dict[str, Any]] = {}
    base_wr_num: dict[str, float] = {}
    for r in RACES:
        rb = race_base[r]
        wr = round(100.0 * rb["w"] / rb["n"], 1) if rb["n"] else 50.0
        base_wr_num[r] = 100.0 * rb["w"] / rb["n"] if rb["n"] else 50.0
        race_baselines[r] = {
            "w": rb["w"],
            "n": rb["n"],
            "wr": wr,
            "pickPct": round(100.0 * rb["allN"] / total_player_slots, 1),
        }

    # Build all 10 Team Race Comps
    total_team_apps = sum(c["n"] for c in comp_acc.values()) or 1
    comps_out: list[dict[str, Any]] = []
    comp_wr_map: dict[str, float] = {}
    bucket_labels = ("0–8m", "8–15m", "15m+")
    for pk, ca in comp_acc.items():
        r0, r1 = ca["races"]
        use_nm = ca["nmN"] >= 10
        denom = ca["nmN"] if use_nm else ca["n"]
        wins = ca["nmW"] if use_nm else ca["w"]
        wr = round(100.0 * wins / denom, 1) if denom else 50.0
        exp_wr = round((base_wr_num[r0] + base_wr_num[r1]) / 2.0, 1)
        lift = round(wr - exp_wr, 1) if denom else 0.0
        comp_wr_map[pk] = wr

        b_src = ca["buckets"] if use_nm else ca["bucketsAll"]
        buckets_out = []
        for idx, lbl in enumerate(bucket_labels):
            bw, bn = b_src[idx]
            buckets_out.append({
                "label": lbl,
                "w": bw,
                "n": bn,
                "wr": round(100.0 * bw / bn, 1) if bn >= 4 else None,
            })

        comps_out.append({
            "key": pk,
            "races": ca["races"],
            "isMirror": ca["isMirror"],
            "n": ca["n"],
            "nmN": ca["nmN"],
            "w": wins,
            "wr": wr,
            "pickPct": round(100.0 * ca["n"] / total_team_apps, 1),
            "expectedWr": exp_wr,
            "lift": lift,
            "uniquePlayers": len(ca["players"]),
            "medSec": int(round(_median(ca["durs"]))),
            "avgSec": int(round(sum(ca["durs"]) / len(ca["durs"]))) if ca["durs"] else 0,
            "buckets": buckets_out,
        })

    comps_out.sort(key=lambda x: (-x["wr"], -x["n"]))

    # Compute overall race chart averages (for "vs other partners" deltas)
    def _chart_summary(rec: dict[str, Any]) -> dict[str, Any]:
        n = rec["n"]
        if n <= 0:
            return {}
        avg_dmg = rec["dmg"] / n
        avg_abs = rec["abs"] / n
        avg_heal = rec["heal"] / n
        avg_spent = rec["spent"] / n
        avg_lost = rec["resLost"] / n
        dmg_eff = (avg_dmg / avg_spent) if avg_spent > 0 else 0.0
        loss_pct = (100.0 * avg_lost / avg_spent) if avg_spent > 0 else 0.0
        return {
            "n": n,
            "avgDmg": int(round(avg_dmg)),
            "avgAbs": int(round(avg_abs)),
            "avgHeal": int(round(avg_heal)),
            "dmgPerSpent": round(dmg_eff, 2),
            "lossPct": round(loss_pct, 1),
        }

    # Build per-pair Synergy Lab breakdowns
    by_pair_out: dict[str, dict[str, Any]] = {}
    for a, b in ALL_PAIRS:
        pk = f"{a}+{b}"
        sides_out = []
        side_pairs = [(a, a)] if a == b else [(a, b), (b, a)]
        for r_self, r_ally in side_pairs:
            ac = ally_chart.get((r_self, r_ally))
            if not ac or ac["n"] < 6:
                continue
            cs = _chart_summary(ac)
            # Compare against same race paired with ALL OTHER partners
            other_n = 0
            other_heal = other_dmg = other_abs = other_spent = other_lost = 0.0
            for (rs2, ra2), ac2 in ally_chart.items():
                if rs2 == r_self and ra2 != r_ally:
                    other_n += ac2["n"]
                    other_heal += ac2["heal"]
                    other_dmg += ac2["dmg"]
                    other_abs += ac2["abs"]
                    other_spent += ac2["spent"]
                    other_lost += ac2["resLost"]
            heal_delta_pct = None
            eff_delta = None
            loss_delta = None
            abs_delta_pct = None
            if other_n >= 8:
                o_heal = other_heal / other_n
                o_abs = other_abs / other_n
                o_eff = (other_dmg / other_spent) if other_spent > 0 else 0.0
                o_loss = (100.0 * other_lost / other_spent) if other_spent > 0 else 0.0
                if o_heal > 50:
                    heal_delta_pct = round(100.0 * (cs["avgHeal"] - o_heal) / o_heal)
                if o_abs > 100:
                    abs_delta_pct = round(100.0 * (cs["avgAbs"] - o_abs) / o_abs)
                eff_delta = round(cs["dmgPerSpent"] - o_eff, 2)
                loss_delta = round(cs["lossPct"] - o_loss, 1)

            sides_out.append({
                "race": r_self,
                "ally": r_ally,
                "chartN": ac["n"],
                "chartWr": round(100.0 * ac["w"] / ac["n"], 1),
                "avgDmg": cs["avgDmg"],
                "avgAbs": cs["avgAbs"],
                "avgHeal": cs["avgHeal"],
                "allyHeal": int(round(ac["allyHeal"] / ac["n"])),
                "dmgPerSpent": cs["dmgPerSpent"],
                "lossPct": cs["lossPct"],
                "healDeltaPct": heal_delta_pct,
                "absDeltaPct": abs_delta_pct,
                "effDelta": eff_delta,
                "lossDelta": loss_delta,
            })

        # Heroes & top combat units inside this pair (min n >= 6)
        heroes_out = []
        units_out = []
        for (_, _), urec in pair_units.get(pk, {}).items():
            if urec["n"] < 6:
                continue
            item = {
                "race": urec["race"],
                "unit": urec["unit"],
                "key": urec["key"],
                "n": urec["n"],
                "w": urec["w"],
                "wr": round(100.0 * urec["w"] / urec["n"], 1),
                "avgDmg": int(round(urec["dmg"] / urec["n"])),
            }
            if urec["isHero"]:
                item["deathsPerGame"] = round(urec["lost"] / urec["n"], 1)
                heroes_out.append(item)
            else:
                if urec["cr"] > 0:
                    item["survPct"] = round(100.0 * max(0.0, 1.0 - urec["lost"] / urec["cr"]))
                units_out.append(item)
        heroes_out.sort(key=lambda x: (-x["wr"], -x["n"]))
        units_out.sort(key=lambda x: (-x["wr"], -x["n"]))

        # Cross-ally unit combos inside this pair (n >= 10, uniqueTeams >= 3)
        combos_out = []
        base_cwr = comp_wr_map.get(pk, 50.0)
        for ck, crec in pair_unit_combos.get(pk, {}).items():
            if crec["n"] < 10 or len(crec["teams"]) < 3:
                continue
            wr = round(100.0 * crec["w"] / crec["n"], 1)
            combos_out.append({
                "r1": ck[0][0], "u1": ck[0][1], "k1": ck[0][2],
                "r2": ck[1][0], "u2": ck[1][1], "k2": ck[1][2],
                "w": crec["w"],
                "n": crec["n"],
                "wr": wr,
                "lift": round(wr - base_cwr, 1),
                "teams": len(crec["teams"]),
            })
        combos_out.sort(key=lambda x: (-x["wr"], -x["n"]))

        # Per-pair mercs (n >= 15)
        mercs_out = []
        for mc, (mw, mn) in pair_merc.get(pk, {}).items():
            if mn < 15:
                continue
            mercs_out.append({
                "merc": mc,
                "w": mw,
                "n": mn,
                "wr": round(100.0 * mw / mn, 1),
            })
        mercs_out.sort(key=lambda x: (-x["wr"], -x["n"]))

        by_pair_out[pk] = {
            "sides": sides_out,
            "heroes": heroes_out[:8],
            "units": units_out[:8],
            "unitCombos": combos_out[:8],
            "mercs": mercs_out,
        }

    # Global top cross-ally combat unit combos (n >= 15, uniqueTeams >= 3)
    global_combos_out = []
    for ck, crec in global_unit_combos.items():
        if crec["n"] < 15 or len(crec["teams"]) < 3:
            continue
        wr = round(100.0 * crec["w"] / crec["n"], 1)
        pair_k = crec["pair"]
        global_combos_out.append({
            "pair": pair_k,
            "r1": ck[0][0], "u1": ck[0][1], "k1": ck[0][2],
            "r2": ck[1][0], "u2": ck[1][1], "k2": ck[1][2],
            "w": crec["w"],
            "n": crec["n"],
            "wr": wr,
            "lift": round(wr - comp_wr_map.get(pair_k, 50.0), 1),
            "teams": len(crec["teams"]),
        })
    global_combos_out.sort(key=lambda x: (-x["wr"], -x["n"]))

    # Global Mercenaries in 2v2
    total_merc_picks = sum(v[1] for v in merc_all.values()) or 1
    mercs_global_out = []
    for mc, (mw, mn) in merc_all.items():
        if mn < 15:
            continue
        # Best and worst duo for this merc (n >= 15)
        duo_list = [
            (pk, round(100.0 * v[0] / v[1], 1), v[1])
            for pk, md in pair_merc.items()
            for m2, v in md.items()
            if m2 == mc and v[1] >= 15
        ]
        duo_list.sort(key=lambda x: -x[1])
        mercs_global_out.append({
            "merc": mc,
            "w": mw,
            "n": mn,
            "wr": round(100.0 * mw / mn, 1),
            "pickPct": round(100.0 * mn / total_merc_picks, 1),
            "bestPair": {"pair": duo_list[0][0], "wr": duo_list[0][1], "n": duo_list[0][2]} if duo_list else None,
            "worstPair": {"pair": duo_list[-1][0], "wr": duo_list[-1][1], "n": duo_list[-1][2]} if len(duo_list) > 1 else None,
        })
    mercs_global_out.sort(key=lambda x: (-x["wr"], -x["n"]))

    # 2v2 Maps Breakdown (maps with >= 15 games)
    maps_out = []
    for raw_m, st in sorted(map_acc.items(), key=lambda kv: -kv[1]["n"]):
        if st["n"] < 15:
            continue
        disp, bg = MAP_META.get(raw_m, (raw_m.replace("_2v2", "").replace("_", " "), "/static/game/keyart/war-machine.webp"))
        top_duos = [
            {"pair": pk, "races": pk.split("+"), "w": v[0], "n": v[1], "wr": round(100.0 * v[0] / v[1], 1)}
            for pk, v in st["pairs"].items()
            if v[1] >= 15
        ]
        if not top_duos:
            top_duos = [
                {"pair": pk, "races": pk.split("+"), "w": v[0], "n": v[1], "wr": round(100.0 * v[0] / v[1], 1)}
                for pk, v in st["pairs"].items()
                if v[1] >= 10
            ]
        top_duos.sort(key=lambda x: (-x["wr"], -x["n"]))
        maps_out.append({
            "name": disp,
            "games": st["n"],
            "sharePct": round(100.0 * st["n"] / total_matches, 1) if total_matches else 0.0,
            "medSec": int(round(_median(st["durs"]))),
            "bg": bg,
            "topComps": top_duos[:3],
        })

    # Pair vs Pair Matchups (n >= 15, canonical once per unordered pair)
    matchups_out = []
    seen_vs: set[tuple[str, str]] = set()
    for (pa, pb), (w, n) in sorted(pair_vs.items(), key=lambda kv: -kv[1][1]):
        if n < 15:
            continue
        canon = tuple(sorted((pa, pb)))
        if canon in seen_vs:
            continue
        seen_vs.add(canon)
        # Put the higher-winrate side first for crisp scanning
        wr_a = round(100.0 * w / n, 1)
        if wr_a >= 50.0:
            matchups_out.append({"a": pa, "b": pb, "w": w, "l": n - w, "n": n, "wr": wr_a})
        else:
            matchups_out.append({"a": pb, "b": pa, "w": n - w, "l": w, "n": n, "wr": round(100.0 - wr_a, 1)})
    matchups_out.sort(key=lambda x: (-x["n"], -x["wr"]))

    merc_pairs_out = [
        {
            "m1": m1,
            "m2": m2,
            "games": n,
            "wr": round(100.0 * w / n, 1),
        }
        for (m1, m2), (w, n) in ranked_merc_pairs.items()
        if n >= 10
    ]
    merc_pairs_out.sort(key=lambda x: (-x["wr"], -x["games"]))

    return {
        "updated": now_iso,
        "summary": {
            "matches": total_matches,
            "rankedMatches": ranked_matches,
            "customMatches": custom_matches,
            "chartMatches": chart_matches,
            "uniquePlayers": len(all_players),
            "medianSec": int(round(_median(all_durs))),
            "dateFrom": min(dates) if dates else "",
            "dateTo": max(dates) if dates else "",
            "raceBaselines": race_baselines,
        },
        "comps": comps_out,
        "synergies": {
            "byPair": by_pair_out,
            "topUnitCombos": global_combos_out[:16],
            "mercs": mercs_global_out,
        },
        "mercPairs": merc_pairs_out,
        "vsAi": vs_ai_out,
        "maps": maps_out,
        "matchups": matchups_out,
    }


def _parse_total_ranked(payload: dict[str, Any]) -> int:
    note = str(payload.get("Note") or "")
    m = RANKED_RE.search(note)
    if m:
        try:
            return int(m.group(1).replace(",", ""))
        except ValueError:
            pass
    try:
        return int(payload.get("BoardSize") or 0)
    except (TypeError, ValueError):
        return 0


def _fetch_rankings_page(board: str, season: str, page: int) -> dict[str, Any]:
    url = f"{RANKINGS_BASE}?board={board}&season={season}&page={page}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict) or not data.get("Success"):
        raise RuntimeError(f"rankings failure on {board} p{page}")
    return data


def _board_sig(rows: list[dict[str, Any]]) -> tuple[tuple[str, int], ...]:
    return tuple((str(r.get("Name") or ""), int(r.get("MMR") or r.get("Score") or 0)) for r in rows[:5])


def build_mode_boards(now_iso: str, fac_map: dict[str, str], hidden: set[str]) -> dict[str, Any] | None:
    existing: dict[str, Any] | None = None
    if OUT_BOARDS.exists():
        try:
            existing = json.loads(OUT_BOARDS.read_text(encoding="utf-8"))
        except Exception:
            existing = None

    # Probe 1v1 page 1 purely to verify no other board silently falls back to 1v1
    sig_1v1: tuple[tuple[str, int], ...] = ()
    try:
        p1_1v1 = _fetch_rankings_page("Ldr_MMR_1v1", "current", 1)
        sig_1v1 = _board_sig(p1_1v1.get("Rows") or [])
        time.sleep(REQUEST_DELAY_SEC)
    except Exception:
        pass

    boards_out: list[dict[str, Any]] = []
    failed = 0
    for spec in MODE_SPECS:
        try:
            rows_pub: list[dict[str, Any]] = []
            seen_pos: set[int] = set()
            total_ranked = 0
            sig_cur: tuple[tuple[str, int], ...] = ()
            for pg in range(1, int(spec["pages"]) + 1):
                payload = _fetch_rankings_page(spec["board"], "current", pg)
                raw_rows = payload.get("Rows") or []
                if pg == 1:
                    total_ranked = _parse_total_ranked(payload)
                    sig_cur = _board_sig(raw_rows)
                    if sig_1v1 and sig_cur == sig_1v1:
                        rows_pub = []
                        break
                for item in raw_rows:
                    pos = int(item.get("Position") or 0)
                    if pos <= 0 or pos in seen_pos:
                        continue
                    seen_pos.add(pos)
                    mmr = int(item.get("MMR") or item.get("Score") or 0)
                    wins = int(item.get("Wins") or 0)
                    losses = int(item.get("Losses") or 0)
                    games = wins + losses
                    wr = round(100.0 * wins / games, 1) if games > 0 else round(float(item.get("WinRate") or 0), 1)
                    rows_pub.append({
                        "rank": pos,
                        "name": _clean_name(item.get("Name"), hidden),
                        "mmr": mmr,
                        "league": str(item.get("LeagueTitle") or "").strip(),
                        "race": _norm_faction_name(item.get("TopFaction"), fac_map),
                        "wins": wins,
                        "losses": losses,
                        "wr": wr,
                    })
                page_count = int(payload.get("PageCount") or 1)
                if pg >= page_count or not raw_rows:
                    break
                time.sleep(REQUEST_DELAY_SEC)

            time.sleep(REQUEST_DELAY_SEC)
            # Only keep boards that have real active ranked players (mmr > 0 and games > 0)
            active_rows = [r for r in rows_pub if r["mmr"] > 0 and (r["wins"] + r["losses"]) > 0]
            if len(active_rows) < 5:
                continue
            boards_out.append({
                "id": spec["key"],
                "label": spec["label"],
                "shortLabel": spec["shortLabel"],
                "total": total_ranked,
                "updated": now_iso,
                "rows": active_rows[:100],
            })
        except Exception as exc:
            failed += 1
            print(f"board {spec['key']} fetch error: {exc}", file=sys.stderr)
            if existing and isinstance(existing.get("boards"), list):
                prev = next((b for b in existing["boards"] if b.get("id") == spec["key"]), None)
                if prev:
                    boards_out.append(prev)

    if failed >= len(MODE_SPECS):
        if existing is not None:
            print("Rankings unreachable; keeping previous mode_boards.json")
            return None
        raise RuntimeError("Rankings unreachable and no previous mode_boards.json")

    return {
        "updated": now_iso,
        "boards": boards_out,
    }


def main() -> int:
    lookups = json.loads(DIM_LOOKUPS.read_text(encoding="utf-8"))
    flag_map = {str(v): k for k, v in (lookups.get("faction_flags") or {}).items()}
    fac_map = {k.lower(): v for k, v in (lookups.get("factions") or {}).items()}
    fac_map["thelegion"] = "Legion"
    fac_map["thexol"] = "Xol"
    sub_map = {k.lower(): v for k, v in (lookups.get("subfactions") or {}).items()}
    sub_map["thearandi"] = "Arandi"
    free_spawns = {str(s).lower() for s in (lookups.get("free_spawn_units") or [])}
    hidden = _load_hidden_hashes()

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    t2_payload = build_twovtwo(now_iso, fac_map, flag_map, sub_map, free_spawns)
    t2_raw, t2_gz = _write_atomic(OUT_2V2, t2_payload)
    s = t2_payload["summary"]
    print(
        f"wrote {OUT_2V2.name}: {t2_raw:.1f} KB raw / {t2_gz:.1f} KB gzip | "
        f"matches={s['matches']} (ranked={s['rankedMatches']}, custom={s['customMatches']}, chart={s['chartMatches']}) | "
        f"comps={len(t2_payload['comps'])} | maps={len(t2_payload['maps'])} | matchups={len(t2_payload['matchups'])}"
    )

    mb_payload = build_mode_boards(now_iso, fac_map, hidden)
    if mb_payload is not None:
        mb_raw, mb_gz = _write_atomic(OUT_BOARDS, mb_payload)
        bsum = ", ".join(f"{b['id']}={len(b['rows'])}/{b['total']}" for b in mb_payload["boards"])
        print(f"wrote {OUT_BOARDS.name}: {mb_raw:.1f} KB raw / {mb_gz:.1f} KB gzip | boards({bsum})")

    return 0


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
