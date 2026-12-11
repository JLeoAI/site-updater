"""Build public Galactic War Star Map dataset for https://arrivalofthereplays.com/galactic-map.

Reads:
  - stats_api/galactic_map_live_s1.json  (verified public build 26864440 live Season 1 capture)
  - stats_api/parquet/{planet_ownership_events,planet_influence,planet_season_flips,
                       planet_season_big_gains,alliance_war_scores_daily}

Outputs:
  - site/next/public/d/galactic_map.json  (strictly public, zero player keys/hashes, <= 120 KB raw)

Wired into site/live/publish_live.py HOURLY so ownership, battles, heatmaps,
capture history, and the Season 1 Territory Time-Lapse update automatically.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import site
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from itertools import permutations
import math
from pathlib import Path
from typing import Any

# Support running under `python -I` (used by publish_live.py) when duckdb is in user site-packages.
try:
    import duckdb
except ImportError:
    usp = site.getusersitepackages()
    if usp and usp not in sys.path:
        sys.path.append(usp)
    import duckdb

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CAPTURE_JSON = ROOT / "stats_api" / "galactic_map_live_s1.json"
SYNC_STATE_JSON = ROOT / "stats_api" / "sync_state.json"
PARQUET_DIR = ROOT / "stats_api" / "parquet"
OUT_JSON = HERE / "public" / "d" / "galactic_map.json"
COOP_JSON = HERE / "public" / "d" / "coop.json"

SEASON_1_START = "2026-10-02"
SEASON_KEY_LIVE = 2
WORLD_ID_LIVE = 0

# Verified public build 26864440 Lv 5 text for RI_MMO_Mastery_UnitEnergyCooldown
# (UE4 clipped the long Lv 5 line in the in-game tooltip screenshot)
UNIT_ENERGY_LV5_VERIFIED = "+10% unit max energy & regen, -5% unit ability cooldown (non-hero)"

# Verified missing fogged hyperlane spotted in live audit (Lights Bounty -> northeast dust node 937,669)
EXTRA_VERIFIED_FOG_LANES: tuple[tuple[str, str], ...] = (
    ("Lights Bounty", "dust-937-669"),
)

# Verified 1:1 Season 1 logical_node_id bijection for the 16 systems whose node_name is NULL
# in planet_ownership_events (matched via live occupation vector + battle totals + hyperlane co-travelers).
# Pinning these prevents future hourly territory flips from ever breaking blank-name matching.
VERIFIED_S1_BLANK_LIDS: dict[str, int] = {
    "the high council": 0,
    "neeras gift": 1,
    "typhons call": 2,
    "artemis grotto": 3,
    "glittering hope": 7,
    "edens heart": 10,
    "raiders reef": 15,
    "occams abode": 18,
    "titans fall": 21,
    "idals word": 47,
    "infernos edge stronghold": 53,
    "vulcans breath": 65,
    "wilds end": 67,
    "leviathans wake": 71,
    "devils trident": 73,
    "orions gate": 74,
}

# Alliance codes: single-letter compact keys used across systems, history & timeline
ALLIANCE_META: dict[str, dict[str, Any]] = {
    "E": {
        "code": "E",
        "id": 1,
        "name": "The Eden Accord",
        "short": "Eden Accord",
        "color": "#34d399",
        "homeworld": "Eden's Heart",
        "crest": "/static/game/galmap/eden.webp",
    },
    "K": {
        "code": "K",
        "id": 0,
        "name": "The Keeper Council",
        "short": "Keeper Council",
        "color": "#38bdf8",
        "homeworld": "The High Council",
        "crest": "/static/game/galmap/keeper.webp",
    },
    "O": {
        "code": "O",
        "id": 2,
        "name": "The Obsidian Order",
        "short": "Obsidian Order",
        "color": "#f43f5e",
        "homeworld": "Obsidian Palace",
        "crest": "/static/game/galmap/obsidian.webp",
    },
    "X": {
        "code": "X",
        "id": 4,
        "name": "Xol",
        "short": "Xol",
        "color": "#a855f7",
        "homeworld": None,
        "crest": None,
    },
    "P": {
        "code": "P",
        "id": 100,
        "name": "Pirate Warlords",
        "short": "Pirates / Neutral",
        "color": "#f59e0b",
        "homeworld": None,
        "crest": None,
    },
}

AID_TO_CODE: dict[int, str] = {0: "K", 1: "E", 2: "O", 4: "X", 100: "P"}
NAME_TO_CODE: dict[str, str] = {
    "the eden accord": "E",
    "eden accord": "E",
    "eden": "E",
    "the keeper council": "K",
    "keeper council": "K",
    "keeper": "K",
    "the obsidian order": "O",
    "obsidian order": "O",
    "obsidian": "O",
    "xol": "X",
    "pirate warlords": "P",
    "pirates": "P",
    "neutral": "P",
}

# All 10 unique live System Masteries — each mapped to a distinct, verified public 26864440 icon
MASTERY_SPECS: dict[str, dict[str, Any]] = {
    "Unit health and shields": {
        "slug": "unit-health-shields",
        "short": "Unit Health",
        "title": "Unit Health & Shields",
        "icon": "/static/game/coop-icons/tgui-icon-skill-infused-lifesteal.webp",
        "color": "#34d399",
        "keywords": ["unit", "health", "hp", "shields", "regen", "regeneration", "toughness", "survivability"],
        "lv1_4_summary": "+1% unit health & shields / level (+4% at Lv 4)",
        "lv1_4_clean": ["+1% unit health & shields"] * 4,
        "lv5_clean": "+1 unit health & shield regen",
    },
    "Hero damage": {
        "slug": "hero-damage",
        "short": "Hero Damage",
        "title": "Hero Damage",
        "icon": "/static/game/coop-icons/tui-icon-mat-swords.webp",
        "color": "#f43f5e",
        "keywords": ["hero", "damage", "dps", "attack", "cooldown", "cdr", "ability", "power"],
        "lv1_4_summary": "+3% hero damage / level (+12% at Lv 4)",
        "lv1_4_clean": ["+3% hero damage"] * 4,
        "lv5_clean": "-5% cooldown on hero abilities",
    },
    "Hero health and shields": {
        "slug": "hero-health-shields",
        "short": "Hero Health",
        "title": "Hero Health & Shields",
        "icon": "/static/game/coop-icons/tgui-icon-skill-infantry-armor.webp",
        "color": "#fb7185",
        "keywords": ["hero", "health", "hp", "shields", "regen", "regeneration", "vitality", "tank"],
        "lv1_4_summary": "+3% hero health & shields / level (+12% at Lv 4)",
        "lv1_4_clean": ["+3% hero health & shields"] * 4,
        "lv5_clean": "+4 hero health & shield regen",
    },
    "Unit energy and ability cooldown": {
        "slug": "unit-energy-cooldown",
        "short": "Energy & CDR",
        "title": "Unit Energy & Cooldown",
        "icon": "/static/game/coop-icons/tgui-icon-skill-marran-unit-energy-regeneration.webp",
        "color": "#38bdf8",
        "keywords": ["unit", "energy", "regen", "regeneration", "cooldown", "cdr", "ability", "caster", "mana"],
        "lv1_4_summary": "Lv 1, 3: +5% unit max energy & regen · Lv 2, 4: -3% unit ability cooldown",
        "lv1_4_clean": [
            "+5% unit max energy & regen",
            "-3% unit ability cooldown (non-hero)",
            "+5% unit max energy & regen",
            "-3% unit ability cooldown (non-hero)",
        ],
        "lv5_clean": UNIT_ENERGY_LV5_VERIFIED,
    },
    "Unit vision and range": {
        "slug": "unit-vision-range",
        "short": "Vision & Range",
        "title": "Unit Vision & Range",
        "icon": "/static/game/coop-icons/tgui-icon-skill-unit-vision.webp",
        "color": "#a78bfa",
        "keywords": ["unit", "vision", "sight", "range", "attack range", "optics", "reach"],
        "lv1_4_summary": "+0.5 unit vision range / level (+2.0 at Lv 4)",
        "lv1_4_clean": ["+0.5 unit vision range"] * 4,
        "lv5_clean": "+0.1 unit attack range",
    },
    "Topbar energy": {
        "slug": "topbar-energy",
        "short": "Topbar Energy",
        "title": "Topbar Energy",
        "icon": "/static/game/coop-icons/tgui-icon-skill-marran-energy-buff.webp",
        "color": "#fbbf24",
        "keywords": ["topbar", "energy", "starting energy", "max energy", "calldown", "powers"],
        "lv1_4_summary": "+1 topbar starting energy / level (+4 at Lv 4)",
        "lv1_4_clean": ["+1 topbar starting energy"] * 4,
        "lv5_clean": "+2 topbar starting & +5 max energy",
    },
    "Supply": {
        "slug": "supply",
        "short": "Supply",
        "title": "Supply & Logistics",
        "icon": "/static/game/coop-icons/tgui-icon-protectorate-building-supplyupgrade-portrait.webp",
        "color": "#2dd4bf",
        "keywords": ["supply", "max supply", "starting supply", "army cap", "logistics", "population"],
        "lv1_4_summary": "+2 max supply / level (+8 at Lv 4)",
        "lv1_4_clean": ["+2 max supply"] * 4,
        "lv5_clean": "+5 starting & max supply",
    },
    "Building production speed": {
        "slug": "building-production",
        "short": "Production",
        "title": "Building Production Speed",
        "icon": "/static/game/coop-icons/tgui-icon-skill-improved-repair.webp",
        "color": "#fb923c",
        "keywords": ["building", "production", "speed", "training", "macro", "build speed", "queue"],
        "lv1_4_summary": "+1% building production speed / level (+4% at Lv 4)",
        "lv1_4_clean": ["+1% building production speed"] * 4,
        "lv5_clean": "+5% building production speed",
    },
    "Building health and shields": {
        "slug": "building-health-shields",
        "short": "Building HP",
        "title": "Building Health & Shields",
        "icon": "/static/game/coop-icons/tgui-icon-skill-vehicle-armor.webp",
        "color": "#94a3b8",
        "keywords": ["building", "structure", "health", "hp", "shields", "armor", "defense", "carapace"],
        "lv1_4_summary": "+2% building health & shields / level (+8% at Lv 4)",
        "lv1_4_clean": ["+2% building health & shields"] * 4,
        "lv5_clean": "+5% building health & shields",
    },
    "Turret damage": {
        "slug": "turret-damage",
        "short": "Turret Damage",
        "title": "Turret Damage & Speed",
        "icon": "/static/game/coop-icons/tgui-icon-skill-galavax-monolith.webp",
        "color": "#f97316",
        "keywords": ["turret", "damage", "attack speed", "defense", "static defense", "tower", "bunker"],
        "lv1_4_summary": "+5% turret damage / level (+20% at Lv 4)",
        "lv1_4_clean": ["+5% turret damage"] * 4,
        "lv5_clean": "+10% turret attack speed",
    },
}


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower().replace("'", "").replace("\u2019", "")).strip("-")
    return s or "system"


def norm_name(text: str) -> str:
    """Normalize planet name for exact matching (apostrophes/punctuation only — never fuzzy)."""
    s = str(text or "").lower().replace("\u2019", "").replace("'", "")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def map_alliance_name(name: str | None) -> str:
    if not name:
        return "P"
    k = str(name).strip().lower()
    return NAME_TO_CODE.get(k, "P")


def clean_sentence(s: str | None) -> str:
    if not s:
        return ""
    return re.sub(r"\s+", " ", str(s).strip()).rstrip(".")


def normalize_bonus(s: str | None) -> str:
    t = clean_sentence(s)
    if not t:
        return ""
    repls = (
        ("Unit health and shields", "unit health & shields"),
        ("health and shields", "health & shields"),
        ("vision and attack range", "vision & attack range"),
        ("max energy and regeneration", "max energy & regen"),
        ("Starting Hexite", "starting Hexite"),
        ("Starting Flux", "starting Flux"),
        ("Topbar ", "topbar "),
    )
    for old, new in repls:
        t = t.replace(old, new)
    return t


def daterange(start_iso: str, end_iso: str) -> list[str]:
    d0 = date.fromisoformat(start_iso)
    d1 = date.fromisoformat(end_iso)
    out = []
    cur = d0
    while cur <= d1:
        out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def pq_glob(table: str) -> str:
    return (PARQUET_DIR / table / "*.parquet").as_posix()


def build() -> dict[str, Any]:
    if not CAPTURE_JSON.exists():
        sys.exit(f"Missing live capture: {CAPTURE_JSON}")

    cap = json.loads(CAPTURE_JSON.read_text(encoding="utf-8"))
    captured_at = str(cap.get("capturedAt") or "2026-12-09T00:00:00+00:00")
    captured_dt = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    if captured_dt.tzinfo is not None:
        captured_dt_naive = captured_dt.astimezone(timezone.utc).replace(tzinfo=None)
    else:
        captured_dt_naive = captured_dt

    raw_systems: list[dict[str, Any]] = cap.get("systems") or []
    ov_w = float(cap.get("overviewWidth") or 1410)
    ov_h = float(cap.get("overviewHeight") or 1960)

    # Collect all 15 uncharted dust nodes from edgesWithFoggedEndpoints
    dust_nodes_map: dict[str, tuple[float, float]] = {}
    for edge in cap.get("edgesWithFoggedEndpoints") or []:
        if not isinstance(edge, list) or len(edge) != 2:
            continue
        for endpoint in edge:
            if isinstance(endpoint, str) and endpoint.startswith("dust-"):
                m = re.match(r"^dust-(\d+)-(\d+)$", endpoint)
                if m:
                    px, py = float(m.group(1)), float(m.group(2))
                    dust_nodes_map[endpoint] = (px / ov_w, py / ov_h)

    # Compute aspect-preserving normalized coordinate space (height 1000, width ~830)
    all_px = [float(s["nx"]) * ov_w for s in raw_systems] + [nx * ov_w for nx, _ in dust_nodes_map.values()]
    all_py = [float(s["ny"]) * ov_h for s in raw_systems] + [ny * ov_h for _, ny in dust_nodes_map.values()]
    min_px, max_px = min(all_px), max(all_px)
    min_py, max_py = min(all_py), max(all_py)
    span_x = max(1.0, max_px - min_px)
    span_y = max(1.0, max_py - min_py)
    # Fit inside a clean 1000-unit tall space with 60-unit padding so aspect ratio is exact 1:1 with in-game map
    pad = 60.0
    scale = (1000.0 - 2 * pad) / span_y
    map_w = round(span_x * scale + 2 * pad, 1)
    map_h = 1000.0

    def to_xy(nx: float, ny: float) -> tuple[float, float]:
        x = (nx * ov_w - min_px) * scale + pad
        y = (ny * ov_h - min_py) * scale + pad
        return round(x, 1), round(y, 1)

    # --- Query live Season 1 parquets via DuckDB ---
    con = duckdb.connect()
    con.execute("SET memory_limit='1200MB'")
    con.execute("SET threads=4")

    # 1. All Season 1 ownership events (world_id=0, event_at >= 2026-10-02)
    oe_rows = con.execute(
        f"""
        SELECT
            event_at,
            node_object_id,
            node_logical_id,
            node_name,
            previous_alliance_id,
            new_alliance_id
        FROM read_parquet('{pq_glob("planet_ownership_events")}')
        WHERE world_id = {WORLD_ID_LIVE}
          AND event_at >= TIMESTAMP '{SEASON_1_START}'
        ORDER BY event_at ASC
        """
    ).fetchall()

    # 1b. Secondary verified fallback lookup across ALL world_id=0 planet_ownership_events
    # For each logical_node_id, use its most recent non-generic node_name so pre-rework IDs never collide.
    oe_hist_latest_rows = con.execute(
        f"""
        SELECT
            node_logical_id,
            ARG_MAX(node_name, event_at) AS latest_name,
            MAX(event_at) AS latest_at
        FROM read_parquet('{pq_glob("planet_ownership_events")}')
        WHERE world_id = {WORLD_ID_LIVE}
          AND node_logical_id IS NOT NULL
          AND node_name IS NOT NULL
          AND node_name NOT LIKE 'Node %'
          AND node_name NOT LIKE 'Node_%'
        GROUP BY 1
        ORDER BY latest_at ASC
        """
    ).fetchall()

    # Check if planet_season_flips has season_key=2 entries (populates at season close)
    flips_s2_rows = con.execute(
        f"""
        SELECT
            event_at,
            node_object_id,
            previous_alliance_id,
            new_alliance_id
        FROM read_parquet('{pq_glob("planet_season_flips")}')
        WHERE world_id = {WORLD_ID_LIVE}
          AND season_key = {SEASON_KEY_LIVE}
        ORDER BY event_at ASC
        """
    ).fetchall()

    # Index OE by normalized node_name and by logical_node_id, then clean chains:
    # 1) Sort chronologically and deduplicate same-second duplicate rows
    # 2) Drop no-op rows where cur.t == prev_owner (eliminates phantom Pirates -> same_owner spikes)
    # 3) Normalize cur.f = prev_owner whenever cur.f == "P" and prev_owner != "P" so chains are contiguous
    oe_name_to_lid: dict[str, int] = {}
    raw_events_by_lid: dict[int, list[dict[str, Any]]] = defaultdict(list)

    for row in oe_rows:
        ev_at, oid, lid, nm, prev_a, new_a = row
        ev_day = str(ev_at)[:10]
        lid_int = int(lid) if lid is not None else (int(oid) % 1000000 if oid is not None else -1)
        if nm and not str(nm).startswith("Node "):
            nn = norm_name(nm)
            if nn:
                oe_name_to_lid[nn] = lid_int

        raw_events_by_lid[lid_int].append({
            "at": ev_at,
            "d": ev_day,
            "f": AID_TO_CODE.get(int(prev_a) if prev_a is not None else 100, "P"),
            "t": AID_TO_CODE.get(int(new_a) if new_a is not None else 100, "P"),
        })

    # Merge any future season_key=2 flips from planet_season_flips (deduplicated below)
    for row in flips_s2_rows:
        ev_at, oid, prev_a, new_a = row
        lid_int = int(oid) % 1000000 if int(oid) >= 1000000 and int(oid) < 2000000 else int(oid)
        ev_day = str(ev_at)[:10]
        raw_events_by_lid[lid_int].append({
            "at": ev_at,
            "d": ev_day,
            "f": AID_TO_CODE.get(int(prev_a) if prev_a is not None else 100, "P"),
            "t": AID_TO_CODE.get(int(new_a) if new_a is not None else 100, "P"),
        })

    oe_events_by_lid: dict[int, list[dict[str, Any]]] = {}
    oe_all_daily_flips: Counter[str] = Counter()
    oe_xol_daily_gains: Counter[str] = Counter()
    oe_xol_daily_losses: Counter[str] = Counter()

    for lid_int, raw_evs in raw_events_by_lid.items():
        raw_evs.sort(key=lambda e: str(e["at"]))
        seen_sec: set[tuple[str, str, str]] = set()
        cleaned: list[dict[str, Any]] = []
        prev_owner: str | None = None
        for ev in raw_evs:
            sec_key = (str(ev["at"])[:19], ev["f"], ev["t"])
            if sec_key in seen_sec:
                continue
            seen_sec.add(sec_key)
            f_code, t_code = ev["f"], ev["t"]
            if prev_owner is not None and t_code == prev_owner:
                continue
            if prev_owner is not None and f_code == "P" and prev_owner != "P":
                f_code = prev_owner
            item = {"at": ev["at"], "d": ev["d"], "f": f_code, "t": t_code}
            cleaned.append(item)
            prev_owner = t_code
            oe_all_daily_flips[item["d"]] += 1
            if t_code == "X" and f_code != "X":
                oe_xol_daily_gains[item["d"]] += 1
            elif f_code == "X" and t_code != "X":
                oe_xol_daily_losses[item["d"]] += 1
        if cleaned:
            oe_events_by_lid[lid_int] = cleaned

    # 2. Live Season 1 planet_influence aggregates (all-time + current week_battles) by logical_node_id
    pi_agg_rows = con.execute(
        f"""
        WITH mx AS (
            SELECT MAX(week_key) AS wk
            FROM read_parquet('{pq_glob("planet_influence")}')
            WHERE world_id = {WORLD_ID_LIVE} AND season_key = {SEASON_KEY_LIVE}
        )
        SELECT
            logical_node_id,
            SUM(all_time_battles) AS battles,
            SUM(all_time_influence) AS influence,
            SUM(CASE WHEN week_key = mx.wk THEN week_battles ELSE 0 END) AS week_battles
        FROM read_parquet('{pq_glob("planet_influence")}'), mx
        WHERE world_id = {WORLD_ID_LIVE} AND season_key = {SEASON_KEY_LIVE} AND logical_node_id >= 0
        GROUP BY 1
        """
    ).fetchall()
    pi_by_lid: dict[int, dict[str, int]] = {}
    for lid, bat, inf, wbat in pi_agg_rows:
        pi_by_lid[int(lid)] = {
            "battles": int(bat or 0),
            "influence": int(inf or 0),
            "week_battles": int(wbat or 0),
        }

    # Per-alliance live influence breakdown per logical_node_id
    pi_al_rows = con.execute(
        f"""
        SELECT logical_node_id, alliance_id, SUM(all_time_influence) AS inf
        FROM read_parquet('{pq_glob("planet_influence")}')
        WHERE world_id = {WORLD_ID_LIVE} AND season_key = {SEASON_KEY_LIVE} AND logical_node_id >= 0 AND alliance_id IN (0, 1, 2)
        GROUP BY 1, 2
        """
    ).fetchall()
    pi_occ_by_lid: dict[int, dict[str, int]] = defaultdict(dict)
    for lid, aid, inf in pi_al_rows:
        code = AID_TO_CODE.get(int(aid))
        if code and int(inf or 0) > 0:
            pi_occ_by_lid[int(lid)][code] = int(inf)

    # Co-traveler (player, day) sets per logical_node_id for exact 1:1 blank-name system matching
    pih_cotravel_rows = con.execute(
        f"""
        SELECT logical_node_id, player_key, day_key
        FROM read_parquet('{pq_glob("planet_influence_history")}')
        WHERE world_id = {WORLD_ID_LIVE} AND season_key = {SEASON_KEY_LIVE} AND logical_node_id >= 0
        GROUP BY 1, 2, 3
        """
    ).fetchall()
    pd_by_lid: dict[int, set[tuple[Any, int]]] = defaultdict(set)
    for lid, pk, dk in pih_cotravel_rows:
        pd_by_lid[int(lid)].add((pk, int(dk)))

    # Daily battle activity from planet_influence_history (season_key=2, world_id=0) for peak battle day detection
    daily_battles_rows = con.execute(
        f"""
        SELECT
            CAST(day_key AS VARCHAR) AS dk,
            SUM(day_battles) AS b,
            SUM(day_influence) AS inf
        FROM (
            SELECT player_key, logical_node_id, day_key, MAX(day_battles) AS day_battles, MAX(day_influence) AS day_influence
            FROM read_parquet('{pq_glob("planet_influence_history")}')
            WHERE world_id = {WORLD_ID_LIVE} AND season_key = {SEASON_KEY_LIVE} AND day_key >= 20261002
            GROUP BY 1, 2, 3
        )
        GROUP BY 1
        ORDER BY 1 ASC
        """
    ).fetchall()
    daily_battles: dict[str, int] = {}
    for dk, b, _ in daily_battles_rows:
        if dk and len(dk) == 8 and dk.isdigit():
            iso = f"{dk[:4]}-{dk[4:6]}-{dk[6:8]}"
            daily_battles[iso] = int(b or 0)

    # 3. Daily official alliance war scores & planet counts (world_id=0, >= 2026-10-02)
    aw_rows = con.execute(
        f"""
        SELECT snapshot_date, alliance_id, total_score, planets_controlled, system_control_points, influence_pool_points, pirate_penalty
        FROM read_parquet('{pq_glob("alliance_war_scores_daily")}')
        WHERE world_id = {WORLD_ID_LIVE} AND snapshot_date >= '{SEASON_1_START}' AND alliance_id IN (0, 1, 2)
        ORDER BY snapshot_date ASC, alliance_id ASC
        """
    ).fetchall()
    aw_by_day: dict[str, dict[str, dict[str, int]]] = defaultdict(dict)
    for dt, aid, sc, pl, scp, ipp, pp in aw_rows:
        code = AID_TO_CODE[int(aid)]
        aw_by_day[str(dt)[:10]][code] = {
            "score": int(sc or 0),
            "planets": int(pl or 0),
            "controlPts": int(scp or 0),
            "poolPts": int(ipp or 0),
            "piratePenalty": int(pp or 0),
        }

    # Live Season 1 alliance totals from planet_influence (strictly public: battles & influence only)
    al_pi_rows = con.execute(
        f"""
        SELECT alliance_id, SUM(all_time_battles), SUM(all_time_influence)
        FROM read_parquet('{pq_glob("planet_influence")}')
        WHERE world_id = {WORLD_ID_LIVE} AND season_key = {SEASON_KEY_LIVE} AND alliance_id IN (0, 1, 2)
        GROUP BY 1
        """
    ).fetchall()
    al_pi_map: dict[str, dict[str, int]] = {}
    for aid, bat, inf in al_pi_rows:
        al_pi_map[AID_TO_CODE[int(aid)]] = {
            "battles": int(bat or 0),
            "influence": int(inf or 0),
        }

    con.close()

    # Build collision-free fallback lookup for systems that didn't flip in S1 OE (exact normalized name only)
    claimed_s1_lids: set[int] = set(oe_name_to_lid.values()) | set(VERIFIED_S1_BLANK_LIDS.values())
    for s in raw_systems:
        if s.get("logical_node_id") is not None:
            claimed_s1_lids.add(int(s["logical_node_id"]))
    oe_fallback_name_to_lid: dict[str, int] = {}
    hist_named_lids: set[int] = set()
    for lid_h, nm_h, _ in oe_hist_latest_rows:
        lid_int = int(lid_h)
        hist_named_lids.add(lid_int)
        if lid_int in claimed_s1_lids:
            continue
        nn_h = norm_name(nm_h)
        if nn_h:
            oe_fallback_name_to_lid[nn_h] = lid_int

    # --- Pass 1: Exact Name / Verified ID Match ---
    xol_targets_norm = {norm_name(n) for n in (cap.get("xolInvasion") or {}).get("targetNames") or []}
    sys_edges: dict[str, list[str]] = defaultdict(list)
    for a, b in cap.get("edges") or []:
        sys_edges[a].append(b)
        sys_edges[b].append(a)

    pass1_lid_by_idx: dict[int, int] = {}
    pass1_lid_by_name: dict[str, int] = {}
    unmatched_indices: list[int] = []

    for idx, s in enumerate(raw_systems):
        name = str(s["name"]).strip()
        nn = norm_name(name)
        lid = oe_name_to_lid.get(nn)
        if lid is None and s.get("logical_node_id") is not None:
            lid = int(s["logical_node_id"])
        if lid is None:
            lid = VERIFIED_S1_BLANK_LIDS.get(nn)
        if lid is None:
            lid = oe_fallback_name_to_lid.get(nn)
        if lid is not None:
            pass1_lid_by_idx[idx] = lid
            pass1_lid_by_name[name] = lid
        else:
            unmatched_indices.append(idx)

    # --- Pass 2: Exact 1:1 Fingerprint Matching for Blank-Name / Apostrophe Systems ---
    # ZeroSpace leaves node_name = NULL on ~16 apostrophe/blank-name systems in planet_ownership_events.
    # Match remaining nameless S1 logical_node_ids (excluding named uncharted frontier systems & Ring World)
    # 1:1 via verified live owner + alliance influence vector + hyperlane co-traveler overlap!
    claimed_all_lids = set(pass1_lid_by_idx.values())
    all_s1_lids = {l for l in (set(pi_by_lid.keys()) | set(oe_events_by_lid.keys())) if 0 <= l < 10000}
    unclaimed_nameless_lids = sorted(
        l for l in all_s1_lids
        if l not in claimed_all_lids and l not in hist_named_lids
    )

    def _cotravel(la: int, lb: int) -> float:
        sa, sb = pd_by_lid.get(la), pd_by_lid.get(lb)
        if not sa or not sb:
            return 0.0
        return len(sa & sb) / max(1, min(len(sa), len(sb)))

    def _occ_vec(s_obj: dict[str, Any]) -> tuple[int, int, int]:
        occ_d = s_obj.get("occupationPointsDisplayed") or {}
        return (
            int(occ_d.get("The Eden Accord") or 0),
            int(occ_d.get("The Keeper Council") or 0),
            int(occ_d.get("The Obsidian Order") or 0),
        )

    def _pi_vec(lid_val: int) -> tuple[int, int, int]:
        d = pi_occ_by_lid.get(lid_val) or {}
        return (int(d.get("E", 0)), int(d.get("K", 0)), int(d.get("O", 0)))

    def _vec_l1_mag(o_vec: tuple[int, int, int], p_vec: tuple[int, int, int]) -> tuple[float, float]:
        so = sum(o_vec) or 1
        sp = sum(p_vec) or 1
        l1 = sum(abs(a / so - b / sp) for a, b in zip(o_vec, p_vec))
        mag = abs(math.log10(max(1, so)) - math.log10(max(1, sp)))
        return l1, mag

    def _lid_live_owner(lid_val: int) -> str:
        evs = oe_events_by_lid.get(lid_val) or []
        if evs:
            return evs[-1]["t"]
        e_v, k_v, o_v = _pi_vec(lid_val)
        if e_v >= k_v and e_v >= o_v:
            return "E"
        if k_v >= e_v and k_v >= o_v:
            return "K"
        return "O"

    recovered_lid_by_idx: dict[int, tuple[int, str]] = {}
    if unmatched_indices and len(unmatched_indices) == len(unclaimed_nameless_lids):
        rem_lids = set(unclaimed_nameless_lids)
        rem_idxs = list(unmatched_indices)

        # Bucket 1: Obsidian ('O') — verified latest owner == 'O'
        obs_idxs = [i for i in rem_idxs if map_alliance_name(raw_systems[i].get("alliance")) == "O"]
        obs_lids = [l for l in sorted(rem_lids) if _lid_live_owner(l) == "O"]
        if len(obs_idxs) == 1 and len(obs_lids) == 1:
            i0, l0 = obs_idxs[0], obs_lids[0]
            recovered_lid_by_idx[i0] = (l0, f"1:1 sole Obsidian unclaimed lid ({len(oe_events_by_lid.get(l0) or [])} flips)")
            pass1_lid_by_name[str(raw_systems[i0]["name"]).strip()] = l0
            rem_lids.remove(l0)
            rem_idxs.remove(i0)

        # Bucket 2: Xol ('X') — verified latest owner == 'X' (exact 5-to-5 bijection)
        xol_idxs = [i for i in rem_idxs if map_alliance_name(raw_systems[i].get("alliance")) == "X"]
        xol_lids = [l for l in sorted(rem_lids) if _lid_live_owner(l) == "X"]
        if xol_idxs and len(xol_idxs) == len(xol_lids) <= 7:
            best_xol_score = -1e9
            second_xol_score = -1e9
            best_xol_perm: tuple[int, ...] | None = None
            for perm in permutations(xol_lids):
                sc = 0.0
                for idx_s, lid_c in zip(xol_idxs, perm):
                    s_obj = raw_systems[idx_s]
                    nm_s = str(s_obj["name"]).strip()
                    evs_c = oe_events_by_lid.get(lid_c) or []
                    is_cat = norm_name(nm_s) in xol_targets_norm
                    is_sh = str(s_obj.get("role") or "").lower() == "stronghold"
                    # 1) Catalyst opening wave (Nov 15) & stronghold flip resistance
                    first_x_day = next((e["d"] for e in evs_c if e["t"] == "X"), "")
                    if is_cat and first_x_day == "2026-11-15":
                        sc += 2.0
                    elif not is_cat and first_x_day == "2026-11-15":
                        sc -= 2.0
                    if is_sh and len(evs_c) <= 25:
                        sc += 0.6
                    # 2) Neighbor alliance (E, K, O) influence proportion vs lid's S1 (E, K, O) proportion
                    nb_e = nb_k = nb_o = 0
                    cotr_sum = 0.0
                    cotr_n = 0
                    for nb in sys_edges.get(nm_s) or []:
                        nlid = pass1_lid_by_name.get(nb)
                        if nlid is not None:
                            pe, pk, po = _pi_vec(nlid)
                            nb_e += pe
                            nb_k += pk
                            nb_o += po
                            cotr_sum += _cotravel(lid_c, nlid)
                            cotr_n += 1
                    if nb_e + nb_k + nb_o > 0:
                        l1_nb, _ = _vec_l1_mag((nb_e, nb_k, nb_o), _pi_vec(lid_c))
                        sc -= l1_nb * 2.5
                    if cotr_n > 0:
                        sc += (cotr_sum / cotr_n) * 18.0
                if sc > best_xol_score:
                    second_xol_score = best_xol_score
                    best_xol_score = sc
                    best_xol_perm = perm
                elif sc > second_xol_score:
                    second_xol_score = sc
            if best_xol_perm is not None and (best_xol_score - second_xol_score) > 0.15:
                for idx_s, lid_c in zip(xol_idxs, best_xol_perm):
                    evs_c = oe_events_by_lid.get(lid_c) or []
                    pe, pk, po = _pi_vec(lid_c)
                    tot_p = max(1, pe + pk + po)
                    recovered_lid_by_idx[idx_s] = (
                        lid_c,
                        f"Xol 1:1 (flips={len(evs_c)}, E/K/O={pe*100/tot_p:.0f}/{pk*100/tot_p:.0f}/{po*100/tot_p:.0f}%, margin={best_xol_score-second_xol_score:.2f})",
                    )
                    pass1_lid_by_name[str(raw_systems[idx_s]["name"]).strip()] = lid_c
                    rem_lids.remove(lid_c)
                    rem_idxs.remove(idx_s)

        # Bucket 3: Eden ('E') — verified Eden-held systems vs remaining Eden-heavy lids
        eden_idxs = [i for i in rem_idxs if map_alliance_name(raw_systems[i].get("alliance")) == "E"]
        # Pick remaining lids with latest owner == 'E' OR highest E/(E+K+O) share (e.g. Raider's Reef lid=15 at 43% E)
        eden_lids_strict = [l for l in sorted(rem_lids) if _lid_live_owner(l) == "E"]
        if len(eden_lids_strict) < len(eden_idxs):
            extra_e = sorted(
                (l for l in rem_lids if l not in eden_lids_strict),
                key=lambda l: _pi_vec(l)[0] / max(1, sum(_pi_vec(l))),
                reverse=True,
            )
            eden_lids = sorted(eden_lids_strict + extra_e[: len(eden_idxs) - len(eden_lids_strict)])
        else:
            eden_lids = eden_lids_strict
        if eden_idxs and len(eden_idxs) == len(eden_lids) <= 6:
            best_e_score = -1e9
            second_e_score = -1e9
            best_e_perm: tuple[int, ...] | None = None
            for perm in permutations(eden_lids):
                sc = 0.0
                for idx_s, lid_c in zip(eden_idxs, perm):
                    s_obj = raw_systems[idx_s]
                    nm_s = str(s_obj["name"]).strip()
                    l1, mag = _vec_l1_mag(_occ_vec(s_obj), _pi_vec(lid_c))
                    sc -= (l1 * 3.0 + mag * 1.5)
                    nbs = [pass1_lid_by_name[nb] for nb in (sys_edges.get(nm_s) or []) if nb in pass1_lid_by_name]
                    if nbs:
                        sc += (sum(_cotravel(lid_c, nl) for nl in nbs) / len(nbs)) * 12.0
                if sc > best_e_score:
                    second_e_score = best_e_score
                    best_e_score = sc
                    best_e_perm = perm
                elif sc > second_e_score:
                    second_e_score = sc
            if best_e_perm is not None and (best_e_score - second_e_score) > 0.2:
                for idx_s, lid_c in zip(eden_idxs, best_e_perm):
                    l1, mag = _vec_l1_mag(_occ_vec(raw_systems[idx_s]), _pi_vec(lid_c))
                    recovered_lid_by_idx[idx_s] = (
                        lid_c,
                        f"Eden 1:1 (L1={l1:.3f}, mag={mag:.2f}, flips={len(oe_events_by_lid.get(lid_c) or [])})",
                    )
                    pass1_lid_by_name[str(raw_systems[idx_s]["name"]).strip()] = lid_c
                    rem_lids.remove(lid_c)
                    rem_idxs.remove(idx_s)

        # Bucket 4: Keeper ('K') — Homeworld first, then exact graph co-traveler + influence bijection
        keep_idxs = [i for i in rem_idxs if map_alliance_name(raw_systems[i].get("alliance")) == "K"]
        keep_lids = sorted(rem_lids)
        if keep_idxs and len(keep_idxs) == len(keep_lids):
            # Lock Keeper Homeworld first (massive >20M influence signature)
            hw_k = [i for i in keep_idxs if str(raw_systems[i].get("role") or "").lower() == "homeworld"]
            if len(hw_k) == 1:
                hw_i = hw_k[0]
                top_lid = max(keep_lids, key=lambda l: _pi_vec(l)[1])
                l1, mag = _vec_l1_mag(_occ_vec(raw_systems[hw_i]), _pi_vec(top_lid))
                recovered_lid_by_idx[hw_i] = (top_lid, f"Keeper HW 1:1 (L1={l1:.3f}, mag={mag:.2f})")
                pass1_lid_by_name[str(raw_systems[hw_i]["name"]).strip()] = top_lid
                keep_idxs.remove(hw_i)
                keep_lids.remove(top_lid)
            if keep_idxs and len(keep_idxs) == len(keep_lids) <= 6:
                best_k_score = -1e9
                second_k_score = -1e9
                best_k_perm: tuple[int, ...] | None = None
                for perm in permutations(keep_lids):
                    assign_map = dict(pass1_lid_by_name)
                    for idx_s, lid_c in zip(keep_idxs, perm):
                        assign_map[str(raw_systems[idx_s]["name"]).strip()] = lid_c
                    edge_ov = 0.0
                    seen_e: set[tuple[int, int]] = set()
                    occ_pen = 0.0
                    for idx_s, lid_c in zip(keep_idxs, perm):
                        nm_s = str(raw_systems[idx_s]["name"]).strip()
                        for nb in sys_edges.get(nm_s) or []:
                            lnb = assign_map.get(nb)
                            if lnb is None:
                                continue
                            ek = (min(lid_c, lnb), max(lid_c, lnb))
                            if ek in seen_e:
                                continue
                            seen_e.add(ek)
                            edge_ov += _cotravel(lid_c, lnb)
                        l1, mag = _vec_l1_mag(_occ_vec(raw_systems[idx_s]), _pi_vec(lid_c))
                        occ_pen += l1 * 0.4 + mag * 0.25
                    sc = edge_ov * 10.0 - occ_pen
                    if sc > best_k_score:
                        second_k_score = best_k_score
                        best_k_score = sc
                        best_k_perm = perm
                    elif sc > second_k_score:
                        second_k_score = sc
                if best_k_perm is not None:
                    for idx_s, lid_c in zip(keep_idxs, best_k_perm):
                        l1, mag = _vec_l1_mag(_occ_vec(raw_systems[idx_s]), _pi_vec(lid_c))
                        recovered_lid_by_idx[idx_s] = (
                            lid_c,
                            f"Keeper graph+occ 1:1 (L1={l1:.3f}, mag={mag:.2f})",
                        )
                        pass1_lid_by_name[str(raw_systems[idx_s]["name"]).strip()] = lid_c

    if recovered_lid_by_idx:
        print(f"Recovered {len(recovered_lid_by_idx)}/{len(unmatched_indices)} blank-name systems via 1:1 fingerprint:")
        for idx_s in sorted(recovered_lid_by_idx, key=lambda i: recovered_lid_by_idx[i][0]):
            lid_c, proof = recovered_lid_by_idx[idx_s]
            nm_s = str(raw_systems[idx_s]["name"]).strip()
            print(f"  lid={lid_c:2d} <- {nm_s:26s} | {proof}")

    # --- Assemble 70 Charted Systems ---
    mastery_counts: Counter[str] = Counter()
    mastery_systems: dict[str, list[str]] = defaultdict(list)

    systems_out: list[dict[str, Any]] = []
    charted_flips_all: list[tuple[str, int, dict[str, Any]]] = []
    name_to_idx: dict[str, int] = {}
    matched_parquet_count = 0
    matched_lid_for_idx: dict[int, int] = {}

    def _iso_utc(ts_val: Any) -> str:
        if isinstance(ts_val, datetime):
            if ts_val.tzinfo is not None:
                ts_val = ts_val.astimezone(timezone.utc)
            return ts_val.strftime("%Y-%m-%dT%H:%M:%SZ")
        s_ts = str(ts_val or "").strip().replace(" ", "T")
        if len(s_ts) >= 19:
            return s_ts[:19] + "Z"
        return s_ts[:10] + "T00:00:00Z"

    for idx, s in enumerate(raw_systems):
        name = str(s["name"]).strip()
        slug = slugify(name)
        name_to_idx[name] = idx
        x, y = to_xy(float(s["nx"]), float(s["ny"]))
        nn = norm_name(name)

        lid = pass1_lid_by_idx.get(idx)
        if lid is None and idx in recovered_lid_by_idx:
            lid = recovered_lid_by_idx[idx][0]

        cap_owner = map_alliance_name(s.get("alliance"))
        owner = cap_owner
        flips_count = 0
        last_flip_at = None
        capture_history: list[dict[str, Any]] = []
        battles = 0
        week_battles = 0
        influence = 0

        if lid is not None:
            matched_lid_for_idx[idx] = lid
            evs = list(oe_events_by_lid.get(lid) or [])
            pi = pi_by_lid.get(lid)
            if evs or pi:
                matched_parquet_count += 1
            if pi:
                battles = pi["battles"]
                week_battles = pi["week_battles"]
                influence = pi["influence"]
            if evs:
                # Server-authoritative live parquet ownership events always define the current owner
                # (keeps hourly automated syncs live and guarantees owner === hist[-1].t on 100% of systems).
                owner = evs[-1]["t"]

                flips_count = len(evs)
                last_flip_at = evs[-1]["d"]

                for e in evs:
                    iso_at = _iso_utc(e["at"])
                    charted_flips_all.append((
                        iso_at,
                        idx,
                        {"d": e["d"], "at": iso_at, "id": idx, "name": name, "f": e["f"], "t": e["t"]},
                    ))

                # Emit up to 14 chronological flips; if truncated, insert explicit {"gap": N} between evs[0] and evs[-13]
                if len(evs) <= 14:
                    capture_history = [
                        {"d": e["d"], "f": e["f"], "t": e["t"]}
                        for e in evs
                    ]
                else:
                    gap_n = len(evs) - 14
                    capture_history = [
                        {"d": evs[0]["d"], "f": evs[0]["f"], "t": evs[0]["t"]},
                        {"gap": gap_n},
                        *({"d": e["d"], "f": e["f"], "t": e["t"]} for e in evs[-13:]),
                    ]

        # Occupation points breakdown: prefer captured in-game displayed occupation, supplement with live S1 influence
        occ_raw = s.get("occupationPointsDisplayed") or {}
        occ: dict[str, int] = {}
        for k_al, val in occ_raw.items():
            if not val or int(val) <= 0:
                continue
            code = map_alliance_name(k_al) if str(k_al).lower() != "alliance" else ("A" if owner == "X" else owner)
            if code in ("E", "K", "O", "X", "P", "A"):
                occ[code] = occ.get(code, 0) + int(val)
        if not occ and lid is not None and lid in pi_occ_by_lid:
            occ = dict(pi_occ_by_lid[lid])

        # Mastery metadata
        sm = s.get("systemMastery") or {}
        cat_raw = str(sm.get("summary_category") or sm.get("category") or "").strip()
        spec = MASTERY_SPECS.get(cat_raw)
        if not spec:
            sys.exit(f"Unknown mastery category on {name}: {cat_raw!r}")
        m_slug = spec["slug"]
        mastery_counts[m_slug] += 1
        mastery_systems[m_slug].append(slug)

        # POI markers & role normalization
        role_raw = str(s.get("role") or "").strip().lower().replace(" ", "_")
        role = role_raw if role_raw in ("homeworld", "homeworld_system", "stronghold", "core", "side") else None
        markers_set = set(str(m).strip().lower() for m in (s.get("markers") or []) if m)
        if role == "homeworld":
            markers_set.add("homeworld")
        if role == "stronghold":
            markers_set.add("stronghold")
        if nn in xol_targets_norm:
            markers_set.add("xol_catalyst")
        # Clean POI list in display order
        poi_order = ("homeworld", "stronghold", "shop", "shipyard", "xol_catalyst")
        pois = [p for p in poi_order if p in markers_set]

        planet_bonus = normalize_bonus(s.get("planetBonus"))

        sys_obj: dict[str, Any] = {
            "id": idx,
            "slug": slug,
            "name": name,
            "x": x,
            "y": y,
            "owner": owner,
            "m": m_slug,
            "pois": pois,
            "role": role,
            "bonus": planet_bonus or None,
            "occ": occ or None,
            "b": battles,
            "wb": week_battles,
            "inf": influence,
            "flips": flips_count,
            "lastFlip": last_flip_at,
            "hist": capture_history,
        }
        systems_out.append(sys_obj)

    charted_flips_all.sort(key=lambda item: (item[0], item[1]), reverse=True)
    recent_flips_out = [item[2] for item in charted_flips_all[:15]]

    # --- Assemble Uncharted Frontier Nodes ---
    dust_names = sorted(dust_nodes_map.keys())
    dust_out: list[dict[str, Any]] = []
    dust_id_map: dict[str, int] = {}
    for d_i, dk in enumerate(dust_names):
        nx, ny = dust_nodes_map[dk]
        x, y = to_xy(nx, ny)
        node_idx = len(systems_out) + d_i
        dust_id_map[dk] = node_idx
        dust_out.append({"id": node_idx, "x": x, "y": y})

    # --- Assemble All Hyperlanes (charted-to-charted + frontier lanes + verified missing fog lanes) ---
    lanes_out: list[list[int]] = []
    seen_lanes: set[tuple[int, int]] = set()
    named_lanes = 0
    frontier_lanes = 0

    for a, b in cap.get("edges") or []:
        if a in name_to_idx and b in name_to_idx:
            ia, ib = name_to_idx[a], name_to_idx[b]
            key = (min(ia, ib), max(ia, ib))
            if key not in seen_lanes and ia != ib:
                seen_lanes.add(key)
                lanes_out.append([key[0], key[1], 0])  # 0 = charted-to-charted
                named_lanes += 1

    fog_edges_all = list(cap.get("edgesWithFoggedEndpoints") or []) + [list(e) for e in EXTRA_VERIFIED_FOG_LANES]
    for a, b in fog_edges_all:
        ia = name_to_idx.get(a, dust_id_map.get(a))
        ib = name_to_idx.get(b, dust_id_map.get(b))
        if ia is not None and ib is not None and ia != ib:
            key = (min(ia, ib), max(ia, ib))
            if key not in seen_lanes:
                seen_lanes.add(key)
                lanes_out.append([key[0], key[1], 1])  # 1 = frontier lane touching uncharted dust node
                frontier_lanes += 1

    # --- Assemble 10-Mastery Catalog (normalized copy casing & zero clipped Lv 5 text!) ---
    cap_mc = {m["category"]: m for m in cap.get("masteryCatalog") or []}
    masteries_out: list[dict[str, Any]] = []
    for cat_raw, spec in MASTERY_SPECS.items():
        cm = cap_mc.get(cat_raw) or {}
        lv1_4 = list(spec.get("lv1_4_clean") or [clean_sentence(t) for t in (cm.get("lv1_4") or [])])
        lv5 = str(spec.get("lv5_clean") or clean_sentence(cm.get("lv5")) or UNIT_ENERGY_LV5_VERIFIED)
        masteries_out.append({
            "slug": spec["slug"],
            "short": spec["short"],
            "title": spec["title"],
            "icon": spec["icon"],
            "color": spec["color"],
            "keywords": spec["keywords"],
            "lv1_4Summary": spec["lv1_4_summary"],
            "lv1_4": lv1_4,
            "lv5": lv5,
            "count": mastery_counts.get(spec["slug"], 0),
        })
    masteries_out.sort(key=lambda m: (-m["count"], m["title"]))

    # --- Assemble Live Alliance Standings FIRST so Header, LIVE Timeline frame, & Final Turning Point agree 100% ---
    total_visible_sys = len(systems_out) + len(dust_out)
    aw_sorted_days = sorted(aw_by_day.keys())
    latest_dates = [SEASON_1_START]
    if aw_by_day:
        latest_dates.append(aw_sorted_days[-1])
    if oe_all_daily_flips:
        latest_dates.append(max(oe_all_daily_flips.keys()))
    end_date = max(latest_dates)
    latest_aw = aw_by_day.get(end_date) or (aw_by_day[aw_sorted_days[-1]] if aw_sorted_days else {})

    cap_al_map = {map_alliance_name(a.get("name")): a for a in cap.get("alliances") or []}
    charted_owner_counts = Counter(s["owner"] for s in systems_out)
    alliances_out: list[dict[str, Any]] = []
    for code in ("E", "K", "O"):
        meta = ALLIANCE_META[code]
        aw_now = latest_aw.get(code) or {}
        cap_a = cap_al_map.get(code) or {}
        pi_a = al_pi_map.get(code) or {}
        # Prefer latest live daily score if strictly newer than capture date, else capture live standings
        score = int(cap_a.get("score") or aw_now.get("score") or 0)
        if aw_sorted_days and aw_sorted_days[-1] > captured_at[:10]:
            score = int(aw_now.get("score") or score)
        planets = int(cap_a.get("planets") or aw_now.get("planets") or charted_owner_counts[code])
        if aw_sorted_days and aw_sorted_days[-1] > captured_at[:10]:
            planets = int(aw_now.get("planets") or planets)
        alliances_out.append({
            "code": code,
            "name": meta["name"],
            "short": meta["short"],
            "color": meta["color"],
            "homeworld": meta["homeworld"],
            "crest": meta["crest"],
            "score": score,
            "planets": planets,
            "chartedPlanets": charted_owner_counts[code],
            "battles": pi_a.get("battles", 0),
            "influence": pi_a.get("influence", 0),
        })
    alliances_out.sort(key=lambda a: (-a["score"], -a["planets"]))
    live_al_by_code = {a["code"]: a for a in alliances_out}
    xol_total_live = max(
        0,
        total_visible_sys - (live_al_by_code["E"]["planets"] + live_al_by_code["K"]["planets"] + live_al_by_code["O"]["planets"]),
    )

    # --- Build Season 1 Territory Time-Lapse (2026-10-02 -> Latest Live Date) ---
    all_days = daterange(SEASON_1_START, end_date)

    # Reconstruct Day 0 owner for all 70 charted systems and daily diffs
    start_owners = [s["owner"] for s in systems_out]
    daily_changes: dict[str, dict[int, str]] = defaultdict(dict)
    for idx, lid in matched_lid_for_idx.items():
        evs = oe_events_by_lid.get(lid) or []
        if evs:
            # Owner at start of Season 1 before the first recorded S1 flip
            start_owners[idx] = evs[0]["f"]
            for e in evs:
                if e["d"] in daily_changes or (SEASON_1_START <= e["d"] <= end_date):
                    daily_changes[e["d"]][idx] = e["t"]

    cur_owners = list(start_owners)
    timeline_out: list[dict[str, Any]] = []
    last_known_scores = [0, 0, 0]
    last_known_official_planets = [0, 0, 0]

    for day in all_days:
        changes_today = daily_changes.get(day) or {}
        ch_list: list[list[Any]] = []
        for idx, new_o in sorted(changes_today.items()):
            if cur_owners[idx] != new_o:
                cur_owners[idx] = new_o
                ch_list.append([idx, new_o])

        # Official war scores & full-galaxy planet counts from alliance_war_scores_daily
        aw_d = aw_by_day.get(day)
        if aw_d:
            last_known_scores = [
                aw_d.get("E", {}).get("score", last_known_scores[0]),
                aw_d.get("K", {}).get("score", last_known_scores[1]),
                aw_d.get("O", {}).get("score", last_known_scores[2]),
            ]
            last_known_official_planets = [
                aw_d.get("E", {}).get("planets", last_known_official_planets[0]),
                aw_d.get("K", {}).get("planets", last_known_official_planets[1]),
                aw_d.get("O", {}).get("planets", last_known_official_planets[2]),
            ]

        cnt = Counter(cur_owners)
        # On final LIVE day (only when timeline reaches capture date or later), align with live standings
        if day == end_date and day >= captured_at[:10]:
            for idx, s in enumerate(systems_out):
                if cur_owners[idx] != s["owner"]:
                    cur_owners[idx] = s["owner"]
                    ch_list.append([idx, s["owner"]])
            cnt = Counter(cur_owners)
            last_known_scores = [
                live_al_by_code["E"]["score"],
                live_al_by_code["K"]["score"],
                live_al_by_code["O"]["score"],
            ]
            last_known_official_planets = [
                live_al_by_code["E"]["planets"],
                live_al_by_code["K"]["planets"],
                live_al_by_code["O"]["planets"],
            ]

        xc_day = max(0, total_visible_sys - sum(last_known_official_planets))
        entry: dict[str, Any] = {
            "d": day,
            "c": [cnt["E"], cnt["K"], cnt["O"], cnt["X"], cnt["P"]],
            "pc": list(last_known_official_planets),
            "xc": xc_day,
            "sc": list(last_known_scores),
            "f": oe_all_daily_flips.get(day, 0),
            "b": daily_battles.get(day, 0),
        }
        if ch_list:
            entry["ch"] = ch_list
        timeline_out.append(entry)

    # --- Detect 5-6 Factual Season 1 Key Dates (crisp, plain tags — zero dramatic fluff) ---
    day_to_tl_idx = {row["d"]: i for i, row in enumerate(timeline_out)}
    turning_points: list[dict[str, Any]] = []
    used_days: set[str] = set()

    def add_tp(day_str: str, label: str, stat: str, kind: str) -> None:
        if day_str in day_to_tl_idx and day_str not in used_days:
            used_days.add(day_str)
            turning_points.append({
                "d": day_str,
                "idx": day_to_tl_idx[day_str],
                "label": label,
                "stat": stat,
                "kind": kind,
            })

    # 1. Season 1 start
    add_tp(
        SEASON_1_START,
        "Season 1 start",
        f"Season 1 opens ({total_visible_sys} systems)",
        "launch",
    )

    # 2. Most flips in 24h
    if oe_all_daily_flips:
        peak_flip_day, peak_flips = max(
            ((d, c) for d, c in oe_all_daily_flips.items() if d != SEASON_1_START),
            key=lambda x: x[1],
            default=(None, 0),
        )
        if peak_flip_day and peak_flips > 0:
            add_tp(
                peak_flip_day,
                f"{peak_flips:,} flips",
                f"{peak_flips:,} system flips in 24h",
                "flips",
            )

    # 3. Biggest single-day alliance gain
    best_surge = (0, None, None, 0, 0)
    for i in range(1, len(aw_sorted_days)):
        d0, d1 = aw_sorted_days[i - 1], aw_sorted_days[i]
        if d1 in used_days:
            continue
        for code in ("E", "K", "O"):
            if code in aw_by_day[d0] and code in aw_by_day[d1]:
                p0 = aw_by_day[d0][code]["planets"]
                p1 = aw_by_day[d1][code]["planets"]
                dp = p1 - p0
                if dp > best_surge[0]:
                    best_surge = (dp, d1, code, p0, p1)
    if best_surge[0] >= 3 and best_surge[1]:
        dp, d1, code, p0, p1 = best_surge
        short_one = ALLIANCE_META[code]["short"].split()[0]
        add_tp(
            d1,
            f"{short_one} +{dp}",
            f"{ALLIANCE_META[code]['short']} +{dp} systems ({p0} → {p1})",
            "surge",
        )

    # 4. Peak Xol day
    if oe_xol_daily_gains:
        xol_peak_day, xol_gains = max(
            ((d, c) for d, c in oe_xol_daily_gains.items() if d not in used_days),
            key=lambda x: x[1],
            default=(None, 0),
        )
        if xol_peak_day and xol_gains >= 2:
            add_tp(
                xol_peak_day,
                f"Xol +{xol_gains}",
                f"Xol takes {xol_gains} systems in 24h",
                "xol",
            )

    # 5. Most systems retaken from Xol in 24h (or peak battle day)
    added_fifth = False
    if oe_xol_daily_losses:
        lib_day, lib_cnt = max(
            ((d, c) for d, c in oe_xol_daily_losses.items() if d not in used_days and d != end_date),
            key=lambda x: x[1],
            default=(None, 0),
        )
        if lib_day and lib_cnt >= 3:
            add_tp(
                lib_day,
                f"{lib_cnt} freed from Xol",
                f"{lib_cnt} systems retaken from Xol in 24h",
                "counter",
            )
            added_fifth = True

    if not added_fifth and daily_battles:
        pb_day, pb_cnt = max(
            ((d, c) for d, c in daily_battles.items() if d not in used_days and d != end_date),
            key=lambda x: x[1],
            default=(None, 0),
        )
        if pb_day and pb_cnt > 0:
            add_tp(
                pb_day,
                f"{pb_cnt:,} battles",
                f"{pb_cnt:,} battles logged",
                "battles",
            )

    # 6. Today — synced 100% with live standings
    leader = alliances_out[0]
    add_tp(
        end_date,
        "Today",
        f"{leader['short']} leads ({leader['score']} score · {leader['planets']} systems)",
        "latest",
    )

    turning_points.sort(key=lambda t: t["idx"])

    # Verify Season 1 Day 1 Xol == 0 and print milestone audit
    tl_by_d = {row["d"]: row["c"] for row in timeline_out}
    oct2_c = tl_by_d.get(SEASON_1_START, [0, 0, 0, 0, 0])
    if oct2_c[3] != 0:
        sys.exit(f"ASSERTION FAILED: Xol should be 0 on {SEASON_1_START}, got {oct2_c}")
    print("Timeline audit [E, K, O, X, P]:")
    for md in (SEASON_1_START, "2026-11-14", "2026-11-15", "2026-11-19", "2026-11-25", "2026-12-04", "2026-12-05", "2026-12-08", end_date):
        if md in tl_by_d:
            print(f"  {md}: {tl_by_d[md]}")

    xol_raw = cap.get("xolInvasion") or {}
    charted_catalysts = sum(1 for s in systems_out if "xol_catalyst" in s["pois"])
    total_s1_flips = sum(oe_all_daily_flips.values())
    total_s1_battles = sum(a["battles"] for a in alliances_out)

    data_window: str | None = None
    if SYNC_STATE_JSON.exists():
        try:
            ss = json.loads(SYNC_STATE_JSON.read_text(encoding="utf-8"))
            if isinstance(ss.get("window_utc"), str) and ss["window_utc"].strip():
                data_window = ss["window_utc"].strip()
        except Exception:
            data_window = None

    payload: dict[str, Any] = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "capturedAt": captured_at[:10],
        "dataWindow": data_window,
        "season": 1,
        "seasonStart": SEASON_1_START,
        "latestDate": end_date,
        "bounds": {"w": map_w, "h": map_h},
        "coverage": {
            "charted": len(systems_out),
            "total": len(systems_out) + len(dust_out),
            "uncharted": len(dust_out),
            "namedLanes": named_lanes,
            "frontierLanes": frontier_lanes,
            "totalLanes": len(lanes_out),
            "matchedSystems": matched_parquet_count,
            "totalFlips": total_s1_flips,
            "totalBattles": total_s1_battles,
        },
        "xolInvasion": {
            "catalystsCount": int(xol_raw.get("catalystsDisplayed") or 30),
            "ringWorldPower": int(xol_raw.get("ringWorldPowerDisplayed") or 28213212),
            "chartedCatalysts": charted_catalysts,
            "xolSystems": charted_owner_counts["X"],
            "xolTotal": xol_total_live,
        },
        "alliances": alliances_out,
        "factions": {
            code: {
                "name": m["name"],
                "short": m["short"],
                "color": m["color"],
                "crest": m["crest"],
            }
            for code, m in ALLIANCE_META.items()
        },
        "masteries": masteries_out,
        "systems": systems_out,
        "uncharted": dust_out,
        "lanes": lanes_out,
        "recentFlips": recent_flips_out,
        "timelineStart": "".join(start_owners),
        "timeline": timeline_out,
        "turningPoints": turning_points,
    }

    return payload


def main() -> None:
    payload = build()
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    raw_bytes = text.encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9)

    # Hard privacy & public-copy sanity check before atomic write
    forbidden = re.compile(
        r"7656119\d{10}|[a-z]:[/\\]+users|player_key|formation_proof",
        re.I,
    )
    m = forbidden.search(text)
    if m:
        sys.exit(f"REFUSED: forbidden token in galactic_map.json: {m.group(0)!r}")
    if re.search(r"\b[0-9a-f]{64}\b", text, re.I):
        sys.exit("REFUSED: 64-char hex hash detected in galactic_map.json")

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_JSON.with_suffix(".json.tmp")
    tmp.write_bytes(raw_bytes)
    os.replace(tmp, OUT_JSON)

    cov = payload["coverage"]
    print(
        f"galactic_map.json built: {len(raw_bytes):,} B raw ({len(raw_bytes)/1024:.1f} KB) | "
        f"{len(gz_bytes):,} B gzip ({len(gz_bytes)/1024:.1f} KB) | "
        f"systems={cov['charted']}/{cov['total']} (matched={cov['matchedSystems']}) | "
        f"lanes={cov['totalLanes']} ({cov['namedLanes']} named + {cov['frontierLanes']} frontier) | "
        f"timeline={len(payload['timeline'])} days | turningPoints={len(payload['turningPoints'])}"
    )


if __name__ == "__main__":
    main()
