"""Build compact public Co-op, Galactic War & Survival data for arrivalofthereplays.com.

Reads strictly from Phase 0's local DuckDB engine (`stats_api/db.py`, memory_limit='1500MB',
threads=4) and local public-build game files (resolved via `site/next/build_state.json`,
plus `stats_api/dim_lookups.json`).
ZERO live Stats API calls, ZERO API tokens touched.

Ironclad Privacy Firewall:
  - Outputs aggregate statistics ONLY.
  - ZERO player_key hashes, ZERO SteamIDs, ZERO raw local paths, ZERO usernames.
  - Strictly limited to the 4 public active Commanders (Vynthra, Prefect Aster, Galavax, Anrubic)
    and public Co-op missions, Survival waves, Relics, and Galactic War alliance totals.

Usage:
  python3 -X utf8 -I site/next/build_coop_data.py
"""

from __future__ import annotations

import gzip
import json
import site
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Support running under `python -I` when duckdb is installed in user site-packages.
try:
    import duckdb  # noqa: F401
except ImportError:
    usp = site.getusersitepackages()
    if usp and usp not in sys.path:
        sys.path.append(usp)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STATS_API_DIR = ROOT / "stats_api"
BUILD_STATE_JSON = HERE / "build_state.json"


def _public_build_id() -> str:
    """Resolve the active public build ID from site/next/build_state.json (never dev builds)."""
    state = json.loads(BUILD_STATE_JSON.read_text(encoding="utf-8"))
    bid = str(state.get("build") or "").strip()
    if not bid:
        raise RuntimeError(f"Missing public build ID in {BUILD_STATE_JSON}")
    return bid


PUBLIC_BUILD_ID = _public_build_id()
GAME_DATA_GZ = ROOT / "game_files" / PUBLIC_BUILD_ID / "data.json.gz"
DIM_LOOKUPS_JSON = STATS_API_DIR / "dim_lookups.json"
OUT_PATH = HERE / "public" / "d" / "coop.json"

if str(STATS_API_DIR) not in sys.path:
    sys.path.insert(0, str(STATS_API_DIR))

import db  # noqa: E402

# Strict public allow-list: ONLY the 4 active public Co-op Commanders.
PUBLIC_COMMANDERS: list[dict[str, Any]] = [
    {
        "id": 6,
        "name": "Prefect Aster",
        "race": "Protectorate",
        "raceSlug": "protectorate",
        "heroKey": "hero-prefect-aster",
    },
    {
        "id": 1,
        "name": "Vynthra",
        "race": "Grell",
        "raceSlug": "grell",
        "heroKey": "hero-vynthra",
    },
    {
        "id": 3,
        "name": "Galavax",
        "race": "Legion",
        "raceSlug": "legion",
        "heroKey": "hero-galavax",
    },
    {
        "id": 4,
        "name": "Anrubic",
        "race": "Xol",
        "raceSlug": "xol",
        "heroKey": "hero-anrubic",
    },
    {
        "id": 2,
        "name": "Mera",
        "race": "Protectorate",
        "raceSlug": "protectorate",
        "heroKey": "hero-mera",
        "beta": True,
    },
]
PUBLIC_CMD_IDS = tuple(c["id"] for c in PUBLIC_COMMANDERS)
CMD_BY_ID = {c["id"]: c for c in PUBLIC_COMMANDERS}

# Verified ENovaDifficulty enum & match_history.game_flags bitmask (bits 2..6).
DIFFICULTIES: list[dict[str, Any]] = [
    {"key": "casual", "label": "Casual", "enum": 0, "bit": 4},
    {"key": "normal", "label": "Normal", "enum": 1, "bit": 8},
    {"key": "hard", "label": "Hard", "enum": 2, "bit": 16},
    {"key": "brutal", "label": "Brutal", "enum": 3, "bit": 32},
    {"key": "nightmare", "label": "Nightmare", "enum": 4, "bit": 64},
]

# All 15 public Co-op missions verified in public build ST_MapNames.
COOP_MISSION_KEYS: list[str] = [
    "Coop_Advance",
    "Coop_Blockade",
    "Coop_Extraction",
    "Coop_Fabricators",
    "Coop_Hillside",
    "Coop_IronShield",
    "Coop_KoruHeartHarvest",
    "Coop_LegionFacility",
    "Coop_MarranArtillery",
    "Coop_Retreat",
    "Coop_Scavenging",
    "Coop_Siege",
    "Coop_Stronghold",
    "Coop_TugOfWar",
    "Coop_Tutorial",
]

U20_DATE = "2026-11-23"


def _round_pct(num: float, den: float, digits: int = 1) -> float | None:
    if not den:
        return None
    return round(100.0 * float(num) / float(den), digits)


def _load_mission_catalog() -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """Decode all 15 public Co-op mission names and ST_MapNames from public build data.json.gz."""
    catalog: dict[str, dict[str, str]] = {}
    st_maps: dict[str, str] = {}
    if GAME_DATA_GZ.is_file():
        with gzip.open(GAME_DATA_GZ, "rt", encoding="utf-8") as fh:
            gd = json.load(fh)
        st_maps = gd.get("strings", {}).get("ST_MapNames", {})

    for key in COOP_MISSION_KEYS:
        raw_name = str(st_maps.get(f"Custom.{key}", key)).strip()
        raw_desc = str(st_maps.get(f"Custom.{key}.Desc", "")).strip()
        if raw_desc in ("???", "None"):
            raw_desc = ""
        catalog[key] = {
            "key": key,
            "name": raw_name or key,
            "desc": raw_desc,
        }
    return catalog, st_maps


def _load_optional_lookups() -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """Check if Starlance static lookup tables have been dropped into stats_api/."""
    alliances_map: dict[int, dict[str, Any]] = {}
    alliances_file = STATS_API_DIR / "alliances.json"
    items_file = STATS_API_DIR / "item_types.json"
    nodes_file = STATS_API_DIR / "galaxy_nodes.json"

    if alliances_file.is_file():
        try:
            raw = json.loads(alliances_file.read_text(encoding="utf-8"))
            rows = raw if isinstance(raw, list) else raw.get("alliances", [])
            for row in rows:
                aid = row.get("alliance_id")
                if aid is not None:
                    alliances_map[int(aid)] = {
                        "name": str(row.get("name") or f"Alliance #{aid}"),
                        "color": str(row.get("color_hex") or ""),
                    }
        except Exception:
            alliances_map = {}

    lookups_status = [
        {
            "file": "item_types.json",
            "ready": items_file.is_file(),
            "unlocks": "Named Co-op Arsenal loadouts, upgrade priority, and Planet Shop worth-buying guide",
        },
        {
            "file": "galaxy_nodes.json",
            "ready": nodes_file.is_file(),
            "unlocks": "Interactive Galactic War Star Map with planet coordinates, hyperlanes, and Planetary Mastery planner",
        },
        {
            "file": "alliances.json",
            "ready": alliances_file.is_file() and bool(alliances_map),
            "unlocks": "Official Alliance names & crests (Eden Accord, Keeper Council, Obsidian Order) mapped to live IDs",
        },
    ]
    return alliances_map, lookups_status


def build_data() -> dict[str, Any]:
    mission_catalog, st_maps = _load_mission_catalog()
    alliances_map, pending_lookups = _load_optional_lookups()

    # Cross-verify local dim_lookups.json exists (without exposing local paths).
    dim_meta: dict[str, Any] = {}
    if DIM_LOOKUPS_JSON.is_file():
        dim_meta = json.loads(DIM_LOOKUPS_JSON.read_text(encoding="utf-8"))
    for cid in PUBLIC_CMD_IDS:
        assert str(cid) in dim_meta.get("commanders", {}), f"Missing commander_id={cid} in dim_lookups.json"

    con = db.connect(memory_limit="1500MB", threads=4)
    try:
        # 1. Headline Pulse & Mode Scale (raw_matches + v_coop_matches_clean + v_coop_item_instances_clean)
        min_date, max_date = con.execute(
            "SELECT CAST(MIN(started_at) AS VARCHAR), CAST(MAX(started_at) AS VARCHAR) "
            "FROM v_coop_matches_clean"
        ).fetchone()

        u20_row = con.execute(
            f"""
            SELECT
                COUNT(DISTINCT CASE WHEN ismmogame THEN match_key END) AS u20_coop,
                COUNT(DISTINCT CASE WHEN ismmogame AND numberofrealplayers = 1 THEN match_key END) AS u20_solo,
                COUNT(DISTINCT CASE WHEN ismmogame AND numberofrealplayers >= 2 THEN match_key END) AS u20_duo,
                COUNT(DISTINCT CASE
                    WHEN ismatchmadegame AND NOT isvsai AND NOT ismmogame
                     AND NOT iscampaigngame AND NOT iscustomgame AND numberofrealplayers = 2
                    THEN match_key END) AS u20_1v1,
                DATEDIFF('day', DATE '{U20_DATE}', MAX(played_on)) + 1 AS u20_days
            FROM raw_matches
            WHERE played_on >= DATE '{U20_DATE}'
            """
        ).fetchone()
        u20_coop, u20_solo, u20_duo, u20_1v1, u20_days = (
            int(u20_row[0] or 0),
            int(u20_row[1] or 0),
            int(u20_row[2] or 0),
            int(u20_row[3] or 0),
            max(1, int(u20_row[4] or 16)),
        )

        all_row = con.execute(
            """
            SELECT
                COUNT(DISTINCT CASE WHEN ismmogame THEN match_key END) AS all_coop,
                COUNT(DISTINCT CASE
                    WHEN ismatchmadegame AND NOT isvsai AND NOT ismmogame
                     AND NOT iscampaigngame AND NOT iscustomgame AND numberofrealplayers = 2
                    THEN match_key END) AS all_1v1,
                COUNT(DISTINCT CASE WHEN iscampaigngame THEN match_key END) AS all_campaign,
                COUNT(DISTINCT CASE WHEN isvsai AND NOT ismmogame AND NOT iscampaigngame THEN match_key END) AS all_vsai,
                COUNT(DISTINCT CASE WHEN iscustomgame AND NOT ismmogame AND NOT iscampaigngame THEN match_key END) AS all_custom
            FROM raw_matches
            """
        ).fetchone()

        coop_player_counts = con.execute(
            f"""
            SELECT
                COUNT(DISTINCT player_key) AS all_players,
                COUNT(DISTINCT CASE WHEN started_at >= TIMESTAMP '{U20_DATE}' THEN player_key END) AS u20_players,
                COUNT(DISTINCT match_key) AS history_matches
            FROM v_coop_matches_clean
            """
        ).fetchone()

        clean_items_row = con.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM v_coop_item_instances_clean) AS clean_instances,
                (SELECT COUNT(*) FROM raw_coop_item_instances WHERE COALESCE(cheat, FALSE) = TRUE) AS cheat_filtered,
                (SELECT COUNT(*) FROM v_coop_clean) AS clean_loadouts,
                (SELECT COUNT(DISTINCT item_type_id) FROM v_coop_item_instances_clean) AS distinct_items
            """
        ).fetchone()

        diff_pulse_rows = con.execute(
            """
            SELECT
                CASE
                    WHEN (TRY_CAST(game_flags AS BIGINT) & 64) != 0 THEN 'nightmare'
                    WHEN (TRY_CAST(game_flags AS BIGINT) & 32) != 0 THEN 'brutal'
                    WHEN (TRY_CAST(game_flags AS BIGINT) & 16) != 0 THEN 'hard'
                    WHEN (TRY_CAST(game_flags AS BIGINT) & 8) != 0 THEN 'normal'
                    WHEN (TRY_CAST(game_flags AS BIGINT) & 4) != 0 THEN 'casual'
                    ELSE 'other'
                END AS diff,
                COUNT(*) AS n,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins
            FROM raw_match_history
            WHERE mmo = TRUE AND (commander_id IN (1, 3, 4, 6) OR (commander_id = 2 AND started_at >= TIMESTAMP '2026-12-19'))
            GROUP BY 1
            """
        ).fetchall()
        diff_pulse = {r[0]: {"n": int(r[1]), "wins": int(r[2]), "wr": _round_pct(r[2], r[1])} for r in diff_pulse_rows}

        bp_totals_row = con.execute(
            """
            SELECT
                COUNT(*) AS all_rows,
                COUNT(DISTINCT match_key) AS all_battles,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS all_wins,
                SUM(CASE WHEN (TRY_CAST(game_flags AS BIGINT) & 96) != 0 THEN 1 ELSE 0 END) AS bp_rows,
                COUNT(DISTINCT CASE WHEN (TRY_CAST(game_flags AS BIGINT) & 96) != 0 THEN match_key END) AS bp_battles,
                SUM(CASE WHEN (TRY_CAST(game_flags AS BIGINT) & 96) != 0 AND won THEN 1 ELSE 0 END) AS bp_wins
            FROM raw_match_history
            WHERE mmo = TRUE AND (commander_id IN (1, 3, 4, 6) OR (commander_id = 2 AND started_at >= TIMESTAMP '2026-12-19'))
            """
        ).fetchone()
        all_hist_rows = int(bp_totals_row[0] or 0)
        all_hist_battles = int(bp_totals_row[1] or 0)
        all_hist_wins = int(bp_totals_row[2] or 0)
        bp_total_rows = int(bp_totals_row[3] or 0)
        bp_total_battles = int(bp_totals_row[4] or 0)
        bp_total_wins = int(bp_totals_row[5] or 0)

        # 2. Commander Meta (4 active public commanders, overall + U20 + by difficulty + solo/duo)
        cmd_overall_rows = con.execute(
            f"""
            SELECT
                c.commander_id,
                COUNT(*) AS n,
                COUNT(DISTINCT c.match_key) AS matches,
                COUNT(DISTINCT c.player_key) AS players,
                SUM(CASE WHEN c.won THEN 1 ELSE 0 END) AS wins,
                MEDIAN(CASE WHEN c.duration_seconds >= 60 THEN c.duration_seconds END) AS med_sec,
                AVG(CASE WHEN c.duration_seconds >= 60 THEN c.duration_seconds END) AS avg_sec,
                AVG(CASE WHEN c.faction_level_after > 0 THEN c.faction_level_after END) AS avg_lvl,
                SUM(CASE WHEN c.human_players = 1 THEN 1 ELSE 0 END) AS solo_n,
                SUM(CASE WHEN c.human_players = 1 AND c.won THEN 1 ELSE 0 END) AS solo_w,
                SUM(CASE WHEN c.human_players = 2 THEN 1 ELSE 0 END) AS duo_n,
                SUM(CASE WHEN c.human_players = 2 AND c.won THEN 1 ELSE 0 END) AS duo_w,
                SUM(CASE WHEN c.started_at >= TIMESTAMP '{U20_DATE}' THEN 1 ELSE 0 END) AS u20_n,
                SUM(CASE WHEN c.started_at >= TIMESTAMP '{U20_DATE}' AND c.won THEN 1 ELSE 0 END) AS u20_w
            FROM v_coop_matches_clean c
            WHERE (c.commander_id IN (1, 3, 4, 6) OR (c.commander_id = 2 AND c.started_at >= TIMESTAMP '2026-12-19'))
            GROUP BY c.commander_id
            """
        ).fetchall()
        cmd_overall_map = {int(r[0]): r for r in cmd_overall_rows}
        total_cmd_rows = sum(int(r[1]) for r in cmd_overall_rows)
        total_u20_cmd_rows = sum(int(r[12]) for r in cmd_overall_rows)

        cmd_diff_rows = con.execute(
            """
            SELECT
                mh.commander_id,
                CASE
                    WHEN (TRY_CAST(mh.game_flags AS BIGINT) & 64) != 0 THEN 'nightmare'
                    WHEN (TRY_CAST(mh.game_flags AS BIGINT) & 32) != 0 THEN 'brutal'
                    WHEN (TRY_CAST(mh.game_flags AS BIGINT) & 16) != 0 THEN 'hard'
                    WHEN (TRY_CAST(mh.game_flags AS BIGINT) & 8) != 0 THEN 'normal'
                    WHEN (TRY_CAST(mh.game_flags AS BIGINT) & 4) != 0 THEN 'casual'
                    ELSE NULL
                END AS diff,
                COUNT(*) AS n,
                SUM(CASE WHEN mh.won THEN 1 ELSE 0 END) AS wins,
                MEDIAN(CASE WHEN mh.duration_seconds >= 60 THEN mh.duration_seconds END) AS med_sec,
                AVG(CASE WHEN mh.duration_seconds >= 60 THEN mh.duration_seconds END) AS avg_sec,
                AVG(CASE WHEN mh.faction_level_after > 0 THEN mh.faction_level_after END) AS avg_lvl,
                COUNT(DISTINCT mh.player_key) AS players
            FROM raw_match_history mh
            WHERE mh.mmo = TRUE
              AND (mh.commander_id IN (1, 3, 4, 6) OR (mh.commander_id = 2 AND mh.started_at >= TIMESTAMP '2026-12-19'))
            GROUP BY 1, 2
            HAVING diff IS NOT NULL
            """
        ).fetchall()
        diff_totals: dict[str, int] = {}
        cmd_diff_map: dict[tuple[int, str], tuple[Any, ...]] = {}
        for r in cmd_diff_rows:
            cid, dkey, n = int(r[0]), str(r[1]), int(r[2])
            diff_totals[dkey] = diff_totals.get(dkey, 0) + n
            cmd_diff_map[(cid, dkey)] = r

        cmd_bp_rows = con.execute(
            """
            SELECT
                mh.commander_id,
                COUNT(*) AS n,
                COUNT(DISTINCT mh.match_key) AS matches,
                COUNT(DISTINCT mh.player_key) AS players,
                SUM(CASE WHEN mh.won THEN 1 ELSE 0 END) AS wins,
                MEDIAN(CASE WHEN mh.duration_seconds >= 60 THEN mh.duration_seconds END) AS med_sec,
                AVG(CASE WHEN mh.faction_level_after > 0 THEN mh.faction_level_after END) AS avg_lvl,
                SUM(CASE WHEN mh.human_players = 1 THEN 1 ELSE 0 END) AS solo_n,
                SUM(CASE WHEN mh.human_players = 1 AND mh.won THEN 1 ELSE 0 END) AS solo_w,
                SUM(CASE WHEN mh.human_players = 2 THEN 1 ELSE 0 END) AS duo_n,
                SUM(CASE WHEN mh.human_players = 2 AND mh.won THEN 1 ELSE 0 END) AS duo_w
            FROM raw_match_history mh
            WHERE mh.mmo = TRUE
              AND (mh.commander_id IN (1, 3, 4, 6) OR (mh.commander_id = 2 AND mh.started_at >= TIMESTAMP '2026-12-19'))
              AND (TRY_CAST(mh.game_flags AS BIGINT) & 96) != 0
            GROUP BY mh.commander_id
            """
        ).fetchall()
        cmd_bp_map = {int(r[0]): r for r in cmd_bp_rows}
        total_bp_cmd_rows = sum(int(r[1]) for r in cmd_bp_rows)

        # 3. 4x4 Commander Duo Synergy Matrix (strictly valid 2-player matches: COUNT(*)=2, distinct players=2)
        duo_rows = con.execute(
            """
            WITH valid_duo AS (
                SELECT match_key
                FROM raw_match_history
                WHERE mmo = TRUE AND human_players = 2 AND (commander_id IN (1, 3, 4, 6) OR (commander_id = 2 AND started_at >= TIMESTAMP '2026-12-19'))
                GROUP BY match_key
                HAVING COUNT(*) = 2 AND COUNT(DISTINCT player_key) = 2
            ),
            m AS (
                SELECT
                    mh.match_key,
                    mh.player_key,
                    mh.commander_id,
                    mh.won,
                    mh.duration_seconds,
                    TRY_CAST(mh.game_flags AS BIGINT) AS gf
                FROM raw_match_history mh
                JOIN valid_duo vd ON mh.match_key = vd.match_key
                WHERE mh.mmo = TRUE AND (mh.commander_id IN (1, 3, 4, 6) OR (mh.commander_id = 2 AND mh.started_at >= TIMESTAMP '2026-12-19'))
            ),
            pairs AS (
                SELECT
                    LEAST(a.commander_id, b.commander_id) AS c1,
                    GREATEST(a.commander_id, b.commander_id) AS c2,
                    (a.won AND b.won) AS won,
                    GREATEST(a.duration_seconds, b.duration_seconds) AS dur,
                    (a.gf | b.gf) AS gf
                FROM m a
                JOIN m b
                  ON a.match_key = b.match_key
                 AND a.player_key < b.player_key
            )
            SELECT
                c1,
                c2,
                COUNT(*) AS all_n,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS all_w,
                MEDIAN(CASE WHEN dur >= 60 THEN dur END) AS all_med,
                SUM(CASE WHEN (gf & 32) != 0 THEN 1 ELSE 0 END) AS brutal_n,
                SUM(CASE WHEN (gf & 32) != 0 AND won THEN 1 ELSE 0 END) AS brutal_w,
                MEDIAN(CASE WHEN (gf & 32) != 0 AND dur >= 60 THEN dur END) AS brutal_med,
                SUM(CASE WHEN (gf & 64) != 0 THEN 1 ELSE 0 END) AS nm_n,
                SUM(CASE WHEN (gf & 64) != 0 AND won THEN 1 ELSE 0 END) AS nm_w,
                MEDIAN(CASE WHEN (gf & 64) != 0 AND dur >= 60 THEN dur END) AS nm_med,
                SUM(CASE WHEN (gf & 96) != 0 THEN 1 ELSE 0 END) AS bp_n,
                SUM(CASE WHEN (gf & 96) != 0 AND won THEN 1 ELSE 0 END) AS bp_w,
                MEDIAN(CASE WHEN (gf & 96) != 0 AND dur >= 60 THEN dur END) AS bp_med
            FROM pairs
            GROUP BY 1, 2
            ORDER BY all_n DESC
            """
        ).fetchall()

        ordered_cmd_names = [c["name"] for c in PUBLIC_COMMANDERS if not c.get("beta") or int((cmd_overall_map.get(c["id"]) or (0, 0))[1]) > 0]
        duo_modes: dict[str, dict[str, dict[str, Any]]] = {
            "all": {a: {} for a in ordered_cmd_names},
            "brutal": {a: {} for a in ordered_cmd_names},
            "nightmare": {a: {} for a in ordered_cmd_names},
        }
        duo_bp_matrix: dict[str, dict[str, Any]] = {a: {} for a in ordered_cmd_names}
        duo_pairs_all: list[dict[str, Any]] = []
        duo_total_matches = 0
        duo_bp_total_matches = 0

        # Compute per-commander duo winrate baselines per mode so every cell gets synergy lift (pp).
        mode_slot_n: dict[str, dict[str, int]] = {mk: {} for mk in ("all", "brutal", "nightmare", "brutalPlus")}
        mode_slot_w: dict[str, dict[str, int]] = {mk: {} for mk in ("all", "brutal", "nightmare", "brutalPlus")}
        for r in duo_rows:
            c1_name = CMD_BY_ID[int(r[0])]["name"]
            c2_name = CMD_BY_ID[int(r[1])]["name"]
            mode_counts = (
                ("all", int(r[2]), int(r[3])),
                ("brutal", int(r[5]), int(r[6])),
                ("nightmare", int(r[8]), int(r[9])),
                ("brutalPlus", int(r[11]), int(r[12])),
            )
            for mk, mn, mw in mode_counts:
                for cn in (c1_name, c2_name):
                    mode_slot_n[mk][cn] = mode_slot_n[mk].get(cn, 0) + mn
                    mode_slot_w[mk][cn] = mode_slot_w[mk].get(cn, 0) + mw
        mode_base_wr: dict[str, dict[str, float]] = {}
        for mk in ("all", "brutal", "nightmare", "brutalPlus"):
            mode_base_wr[mk] = {
                cn: (100.0 * mode_slot_w[mk][cn] / mode_slot_n[mk][cn])
                for cn in ordered_cmd_names
                if mode_slot_n[mk].get(cn, 0) > 0
            }

        def _duo_cell(mk: str, c1n: str, c2n: str, mn: int, mw: int, mmed: int) -> dict[str, Any]:
            wr = _round_pct(mw, mn)
            b1 = mode_base_wr[mk].get(c1n)
            b2 = mode_base_wr[mk].get(c2n)
            lift = round(wr - 0.5 * (b1 + b2), 1) if (wr is not None and mn >= 10 and b1 is not None and b2 is not None) else None
            return {"n": mn, "wins": mw, "wr": wr, "lift": lift, "medSec": mmed}

        for r in duo_rows:
            c1_name = CMD_BY_ID[int(r[0])]["name"]
            c2_name = CMD_BY_ID[int(r[1])]["name"]
            all_n, all_w, all_med = int(r[2]), int(r[3]), int(round(r[4] or 0))
            br_n, br_w, br_med = int(r[5]), int(r[6]), int(round(r[7] or 0))
            nm_n, nm_w, nm_med = int(r[8]), int(r[9]), int(round(r[10] or 0))
            bp_n, bp_w, bp_med = int(r[11]), int(r[12]), int(round(r[13] or 0))
            duo_total_matches += all_n
            duo_bp_total_matches += bp_n

            cell_all = _duo_cell("all", c1_name, c2_name, all_n, all_w, all_med)
            cell_br = _duo_cell("brutal", c1_name, c2_name, br_n, br_w, br_med)
            cell_nm = _duo_cell("nightmare", c1_name, c2_name, nm_n, nm_w, nm_med)
            cell_bp = _duo_cell("brutalPlus", c1_name, c2_name, bp_n, bp_w, bp_med)

            for mode_key, cell in (("all", cell_all), ("brutal", cell_br), ("nightmare", cell_nm)):
                duo_modes[mode_key][c1_name][c2_name] = cell
                duo_modes[mode_key][c2_name][c1_name] = cell
            duo_bp_matrix[c1_name][c2_name] = cell_bp
            duo_bp_matrix[c2_name][c1_name] = cell_bp

            duo_pairs_all.append({
                "a": c1_name,
                "b": c2_name,
                "all": cell_all,
                "brutal": cell_br,
                "nightmare": cell_nm,
            })

        # Determine top partner commander for each commander (highest Brutal win rate with n >= 500, else overall)
        commanders_out: list[dict[str, Any]] = []
        brutal_commanders_out: list[dict[str, Any]] = []
        for meta in PUBLIC_COMMANDERS:
            cid = meta["id"]
            cname = meta["name"]
            ov = cmd_overall_map.get(cid)
            n = int(ov[1]) if ov else 0
            if meta.get("beta") and n == 0:
                continue
            wins = int(ov[4]) if ov else 0
            u20_n = int(ov[12]) if ov else 0
            u20_w = int(ov[13]) if ov else 0

            by_diff: dict[str, Any] = {}
            for d in DIFFICULTIES:
                dk = d["key"]
                dr = cmd_diff_map.get((cid, dk))
                dn = int(dr[2]) if dr else 0
                dw = int(dr[3]) if dr else 0
                by_diff[dk] = {
                    "n": dn,
                    "wins": dw,
                    "wr": _round_pct(dw, dn),
                    "share": _round_pct(dn, diff_totals.get(dk, 0)),
                    "medSec": int(round(dr[4] or 0)) if dr else None,
                    "avgSec": int(round(dr[5] or 0)) if dr else None,
                    "avgLevel": round(float(dr[6]), 1) if dr and dr[6] is not None else None,
                    "players": int(dr[7]) if dr else 0,
                }

            # Best non-mirror duo partner (by Brutal win rate with strong sample, fallback overall)
            partner_candidates = []
            bp_partner_candidates = []
            for other in PUBLIC_COMMANDERS:
                oname = other["name"]
                if oname == cname:
                    continue
                br_cell = duo_modes["brutal"].get(cname, {}).get(oname)
                all_cell = duo_modes["all"].get(cname, {}).get(oname)
                bp_cell = duo_bp_matrix.get(cname, {}).get(oname)
                if br_cell and br_cell["n"] >= 100:
                    partner_candidates.append((br_cell["wr"] or 0, br_cell["n"], other, br_cell, all_cell))
                elif all_cell and all_cell["n"] > 0:
                    partner_candidates.append((all_cell["wr"] or 0, all_cell["n"], other, br_cell, all_cell))
                if bp_cell and bp_cell["n"] >= 50:
                    bp_partner_candidates.append((bp_cell["wr"] or 0, bp_cell["n"], other, bp_cell))
            partner_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
            top_partner = None
            if partner_candidates:
                _, _, other, br_cell, all_cell = partner_candidates[0]
                top_partner = {
                    "name": other["name"],
                    "race": other["race"],
                    "brutalWr": br_cell["wr"] if br_cell else None,
                    "brutalN": br_cell["n"] if br_cell else 0,
                    "allWr": all_cell["wr"] if all_cell else None,
                    "allN": all_cell["n"] if all_cell else 0,
                }

            bp_partner_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
            bp_top_partner = None
            if bp_partner_candidates:
                _, _, other, bp_cell = bp_partner_candidates[0]
                bp_top_partner = {
                    "name": other["name"],
                    "race": other["race"],
                    "wr": bp_cell["wr"],
                    "lift": bp_cell["lift"],
                    "n": bp_cell["n"],
                }

            bpr = cmd_bp_map.get(cid)
            bp_n = int(bpr[1]) if bpr else 0
            bp_w = int(bpr[4]) if bpr else 0
            brutal_commanders_out.append({
                "name": cname,
                "n": bp_n,
                "matches": int(bpr[2]) if bpr else 0,
                "players": int(bpr[3]) if bpr else 0,
                "wins": bp_w,
                "wr": _round_pct(bp_w, bp_n),
                "share": _round_pct(bp_n, total_bp_cmd_rows),
                "medSec": int(round(bpr[5] or 0)) if bpr else None,
                "avgLevel": round(float(bpr[6]), 1) if bpr and bpr[6] is not None else None,
                "soloN": int(bpr[7]) if bpr else 0,
                "soloWr": _round_pct(bpr[8], bpr[7]) if bpr else None,
                "duoN": int(bpr[9]) if bpr else 0,
                "duoWr": _round_pct(bpr[10], bpr[9]) if bpr else None,
                "topPartner": bp_top_partner,
            })

            cmd_wr = _round_pct(wins, n)
            cmd_share = _round_pct(n, total_cmd_rows)
            stat_parts: list[str] = []
            if cmd_wr is not None:
                stat_parts.append(f"{cmd_wr:.1f}% Co-op clear rate")
            if cmd_share is not None:
                stat_parts.append(f"{cmd_share:.1f}% pick share")
            stat_parts.append(f"View the {meta['race']} 1v1 Versus guide")

            commanders_out.append({
                **meta,
                "bridgeLine": " · ".join(stat_parts) + ".",
                "all": {
                    "n": n,
                    "matches": int(ov[2]) if ov else 0,
                    "players": int(ov[3]) if ov else 0,
                    "wins": wins,
                    "wr": cmd_wr,
                    "share": cmd_share,
                    "medSec": int(round(ov[5] or 0)) if ov else None,
                    "avgSec": int(round(ov[6] or 0)) if ov else None,
                    "avgLevel": round(float(ov[7]), 1) if ov and ov[7] is not None else None,
                    "soloN": int(ov[8]) if ov else 0,
                    "soloWr": _round_pct(ov[9], ov[8]) if ov else None,
                    "duoN": int(ov[10]) if ov else 0,
                    "duoWr": _round_pct(ov[11], ov[10]) if ov else None,
                },
                "u20": {
                    "n": u20_n,
                    "wins": u20_w,
                    "wr": _round_pct(u20_w, u20_n),
                    "share": _round_pct(u20_n, total_u20_cmd_rows),
                },
                "byDiff": by_diff,
                "topPartner": top_partner,
            })

        # 4. All 15 Co-op Missions (clear rates, Brutal/Nightmare, median & p10 speedrun, best commander, FPS)
        mission_keys_sql = ", ".join(f"'{k}'" for k in COOP_MISSION_KEYS)
        mission_rows = con.execute(
            f"""
            WITH per_match AS (
                SELECT
                    match_key,
                    ANY_VALUE(map_name) AS map_name,
                    BOOL_OR(won) AS won,
                    MAX(duration_seconds) AS dur,
                    BIT_OR(TRY_CAST(game_flags AS BIGINT)) AS gf
                FROM raw_match_history
                WHERE mmo = TRUE AND map_name IN ({mission_keys_sql})
                GROUP BY match_key
                HAVING COUNT(*) BETWEEN 1 AND 4
            )
            SELECT
                map_name,
                COUNT(*) AS n,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins,
                MEDIAN(CASE WHEN dur >= 60 THEN dur END) AS med_sec,
                PERCENTILE_CONT(0.10) WITHIN GROUP (ORDER BY dur) FILTER (WHERE won AND dur >= 120) AS p10_sec,
                SUM(CASE WHEN (gf & 32) != 0 THEN 1 ELSE 0 END) AS br_n,
                SUM(CASE WHEN (gf & 32) != 0 AND won THEN 1 ELSE 0 END) AS br_w,
                MEDIAN(CASE WHEN (gf & 32) != 0 AND dur >= 60 THEN dur END) AS br_med,
                PERCENTILE_CONT(0.10) WITHIN GROUP (ORDER BY dur) FILTER (WHERE (gf & 32) != 0 AND won AND dur >= 120) AS br_p10,
                SUM(CASE WHEN (gf & 64) != 0 THEN 1 ELSE 0 END) AS nm_n,
                SUM(CASE WHEN (gf & 64) != 0 AND won THEN 1 ELSE 0 END) AS nm_w,
                MEDIAN(CASE WHEN (gf & 64) != 0 AND dur >= 60 THEN dur END) AS nm_med,
                PERCENTILE_CONT(0.10) WITHIN GROUP (ORDER BY dur) FILTER (WHERE (gf & 64) != 0 AND won AND dur >= 120) AS nm_p10,
                SUM(CASE WHEN (gf & 96) != 0 THEN 1 ELSE 0 END) AS bp_n,
                SUM(CASE WHEN (gf & 96) != 0 AND won THEN 1 ELSE 0 END) AS bp_w,
                MEDIAN(CASE WHEN (gf & 96) != 0 AND dur >= 60 THEN dur END) AS bp_med,
                PERCENTILE_CONT(0.10) WITHIN GROUP (ORDER BY dur) FILTER (WHERE (gf & 96) != 0 AND won AND dur >= 120) AS bp_p10
            FROM per_match
            GROUP BY map_name
            """
        ).fetchall()
        mission_stats_map = {str(r[0]): r for r in mission_rows}

        # Fallback total counts from raw_matches for rarely played maps like Coop_MarranArtillery / Coop_Stronghold
        raw_mission_counts = dict(
            con.execute(
                f"SELECT map_name, COUNT(DISTINCT match_key) FROM raw_matches WHERE map_name IN ({mission_keys_sql}) GROUP BY 1"
            ).fetchall()
        )

        # Best Commander per mission (Brutal+ preferred, fallback overall)
        mission_cmd_rows = con.execute(
            f"""
            SELECT
                map_name,
                commander_id,
                COUNT(*) AS all_n,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS all_w,
                SUM(CASE WHEN (TRY_CAST(game_flags AS BIGINT) & 96) != 0 THEN 1 ELSE 0 END) AS hi_n,
                SUM(CASE WHEN (TRY_CAST(game_flags AS BIGINT) & 96) != 0 AND won THEN 1 ELSE 0 END) AS hi_w
            FROM raw_match_history
            WHERE mmo = TRUE AND (commander_id IN (1, 3, 4, 6) OR (commander_id = 2 AND started_at >= TIMESTAMP '2026-12-19')) AND map_name IN ({mission_keys_sql})
            GROUP BY 1, 2
            """
        ).fetchall()
        mission_best_cmd: dict[str, dict[str, Any]] = {}
        mission_best_cmd_bp: dict[str, dict[str, Any]] = {}
        by_map_cmds: dict[str, list[tuple[Any, ...]]] = {}
        for r in mission_cmd_rows:
            by_map_cmds.setdefault(str(r[0]), []).append(r)
        for mk, rows in by_map_cmds.items():
            hi = [r for r in rows if int(r[4]) >= 50]
            if hi:
                best = max(hi, key=lambda r: (float(r[5]) / float(r[4]), int(r[4])))
                cm = CMD_BY_ID[int(best[1])]
                mission_best_cmd[mk] = {
                    "name": cm["name"],
                    "race": cm["race"],
                    "wr": _round_pct(best[5], best[4]),
                    "n": int(best[4]),
                    "scope": "Brutal+",
                }
                mission_best_cmd_bp[mk] = {
                    "name": cm["name"],
                    "race": cm["race"],
                    "wr": _round_pct(best[5], best[4]),
                    "n": int(best[4]),
                }
            else:
                hi_small = [r for r in rows if int(r[4]) >= 10]
                if hi_small:
                    best = max(hi_small, key=lambda r: (float(r[5]) / float(r[4]), int(r[4])))
                    cm = CMD_BY_ID[int(best[1])]
                    mission_best_cmd_bp[mk] = {
                        "name": cm["name"],
                        "race": cm["race"],
                        "wr": _round_pct(best[5], best[4]),
                        "n": int(best[4]),
                    }
                ov = [r for r in rows if int(r[2]) >= 10]
                if ov:
                    best = max(ov, key=lambda r: (float(r[3]) / float(r[2]), int(r[2])))
                    cm = CMD_BY_ID[int(best[1])]
                    mission_best_cmd[mk] = {
                        "name": cm["name"],
                        "race": cm["race"],
                        "wr": _round_pct(best[3], best[2]),
                        "n": int(best[2]),
                        "scope": "All",
                    }

        # Mission FPS & performance telemetry from v_fps_clean
        fps_rows = con.execute(
            f"""
            SELECT map_name, COUNT(*) AS n,
                   ROUND(MEDIAN(medianfps10), 0),
                   ROUND(MEDIAN(medianfps10plus), 0),
                   ROUND(MEDIAN(gpuboundpct10plus), 1)
            FROM v_fps_clean
            WHERE map_name IN ({mission_keys_sql})
            GROUP BY 1
            """
        ).fetchall()
        fps_map = {str(r[0]): {"n": int(r[1]), "early": int(r[2]), "late": int(r[3])} for r in fps_rows}
        perf_map = {
            str(r[0]): {
                "medianFps10": int(r[2]),
                "medianFps10Plus": int(r[3]),
                "gpuBound10Plus": float(r[4]) if r[4] is not None else None,
                "lagWarning": int(r[3]) <= 35,
            }
            for r in fps_rows
        }

        # Per-mission difficulty breakdown (Casual, Normal, Hard, Brutal, Nightmare)
        diff_case_parts = []
        for d in DIFFICULTIES:
            diff_case_parts.append(
                f"SUM(CASE WHEN (gf & {d['bit']}) != 0 THEN 1 ELSE 0 END) AS {d['key']}_n, "
                f"SUM(CASE WHEN (gf & {d['bit']}) != 0 AND won THEN 1 ELSE 0 END) AS {d['key']}_w, "
                f"MEDIAN(CASE WHEN (gf & {d['bit']}) != 0 AND dur >= 60 THEN dur END) AS {d['key']}_med"
            )
        mission_diff_rows = con.execute(
            f"""
            WITH per_match AS (
                SELECT
                    match_key,
                    ANY_VALUE(map_name) AS map_name,
                    BOOL_OR(won) AS won,
                    MAX(duration_seconds) AS dur,
                    BIT_OR(TRY_CAST(game_flags AS BIGINT)) AS gf
                FROM raw_match_history
                WHERE mmo = TRUE AND map_name IN ({mission_keys_sql})
                GROUP BY match_key
                HAVING COUNT(*) BETWEEN 1 AND 4
            )
            SELECT map_name, {", ".join(diff_case_parts)}
            FROM per_match
            GROUP BY map_name
            """
        ).fetchall()
        mission_by_diff: dict[str, dict[str, dict[str, Any]]] = {}
        for r in mission_diff_rows:
            mk_s = str(r[0])
            d_dict: dict[str, dict[str, Any]] = {}
            for idx, d in enumerate(DIFFICULTIES):
                dn = int(r[1 + idx * 3] or 0)
                dw = int(r[2 + idx * 3] or 0)
                dmed = r[3 + idx * 3]
                d_dict[d["label"]] = {
                    "runs": dn,
                    "clearRate": _round_pct(dw, dn) if dn >= 5 else None,
                    "medTime": int(round(dmed)) if dmed is not None else None,
                }
            mission_by_diff[mk_s] = d_dict

        # Per-mission Top 3 Commander Duo pairings on Brutal+
        mission_duo_rows = con.execute(
            f"""
            WITH duo_m AS (
                SELECT
                    match_key,
                    ANY_VALUE(map_name) AS map_name,
                    BOOL_OR(won) AS won,
                    MIN(commander_id) AS c1,
                    MAX(commander_id) AS c2
                FROM raw_match_history
                WHERE mmo = TRUE
                  AND map_name IN ({mission_keys_sql})
                  AND commander_id IN (1, 2, 3, 4, 6)
                  AND (TRY_CAST(game_flags AS BIGINT) & 96) != 0
                GROUP BY match_key
                HAVING COUNT(*) = 2 AND COUNT(DISTINCT player_key) = 2
            )
            SELECT
                map_name, c1, c2,
                COUNT(*) AS runs,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins
            FROM duo_m
            GROUP BY 1, 2, 3
            HAVING COUNT(*) >= 5
            """
        ).fetchall()
        mission_top_duos: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for mk_s, c1, c2, runs, wins in mission_duo_rows:
            if int(c1) not in CMD_BY_ID or int(c2) not in CMD_BY_ID:
                continue
            mission_top_duos[str(mk_s)].append({
                "c1": CMD_BY_ID[int(c1)]["name"],
                "c2": CMD_BY_ID[int(c2)]["name"],
                "runs": int(runs),
                "clearRate": _round_pct(wins, runs),
            })
        for mk_s in mission_top_duos:
            # Prefer solid-sample high-clear duos (>= 20 runs if available, else >= 5)
            duos_list = mission_top_duos[mk_s]
            solid = [d for d in duos_list if d["runs"] >= 20]
            pick = solid if len(solid) >= 3 else duos_list
            pick.sort(key=lambda x: (x["clearRate"] or 0.0, x["runs"]), reverse=True)
            mission_top_duos[mk_s] = pick[:3]

        # Per-mission Co-op human unit meta (match_chart_units JOIN match_chart_players bot=FALSE)
        # Build unambiguous commander ownership from solo runs of the 4 public commanders
        COOP_SIG_UNITS = (
            "Sol Invictus", "Emperor Projection", "Destroyer", "Tempest Core",
            "Nano Swarm", "Predator",
        )
        COOP_EXCL_UNITS = {
            "Boomer", "Extractor", "Faction Powers", "Bloomwell", "Arkanid",
            "Operating Tower Turret", "Garrison Tower Turret", "Turret Platform",
            "Light Turret", "Barracks", "Supply Platform", "Monolith",
            "Guardian Obelisk", "Cultivator Defender", "Gatling Gun",
            "World Engine Turret", "Prospector", "Gatherer", "Legion Labourer",
            "Xol Harvester", "Predator Mine", "Mine", "Dummy",
        }
        # Restrict strictly to clean public units (dim_units Hero/Troop or explicit Co-op signature units)
        # Never expose unreleased commanders (Dread/Koru/Mera/etc.)
        UNRELEASED_CMD_NAMES = {
            "Dread", "Yearl", "Koru", "Mera", "Hel", "Umbra", "Loi'kru", "I'olin",
            "Triarch I'olin", "Mondar and Torq", "Mondar & Torq", "Marv", "Handsome Jack",
            "Lilutra", "Lilutra (Hero)", "Kraegar", "Inquisitress",
        }

        unit_cmd_rows = con.execute(
            """
            WITH solo_m AS (
                SELECT match_key, ANY_VALUE(commander_id) AS cid
                FROM raw_match_history
                WHERE mmo = TRUE AND (commander_id IN (1, 3, 4, 6) OR (commander_id = 2 AND started_at >= TIMESTAMP '2026-12-19')) AND human_players = 1
                GROUP BY match_key
                HAVING COUNT(*) = 1
            )
            SELECT
                COALESCE(a.canonical_name, TRIM(REPLACE(u.unit, CHR(160), ' '))) AS cname,
                du.unit_class,
                COUNT(*) AS cnt,
                SUM(CASE WHEN m.cid = 6 THEN 1 ELSE 0 END) AS c6,
                SUM(CASE WHEN m.cid = 1 THEN 1 ELSE 0 END) AS c1,
                SUM(CASE WHEN m.cid = 3 THEN 1 ELSE 0 END) AS c3,
                SUM(CASE WHEN m.cid = 4 THEN 1 ELSE 0 END) AS c4
            FROM raw_match_chart_units u
            JOIN raw_match_chart_players p
              ON u.match_key = p.match_key AND u.series = p.series
            JOIN solo_m m ON u.match_key = m.match_key
            LEFT JOIN dim_unit_aliases a
              ON LOWER(TRIM(REPLACE(u.unit, CHR(160), ' '))) = a.raw_name_lower
            LEFT JOIN dim_units du
              ON a.blueprint_id_24 = du.blueprint_id_24 AND a.blueprint_id_24 != ''
            WHERE p.bot = FALSE
              AND u.unit IS NOT NULL
              AND TRIM(REPLACE(u.unit, CHR(160), ' ')) != ''
            GROUP BY 1, 2
            HAVING COUNT(*) >= 30
            """
        ).fetchall()
        unit_cmd_owner: dict[str, str | None] = {}
        allowed_coop_units: set[str] = set(COOP_SIG_UNITS)
        for cname, uclass, cnt, c6, c1, c3, c4 in unit_cmd_rows:
            nm = str(cname).strip()
            if not nm or nm in COOP_EXCL_UNITS or nm in UNRELEASED_CMD_NAMES:
                continue
            if any(bad in nm.lower() for bad in ("mine", "dummy", "turret", "placeholder", "test", "debug", "unknown", "node", "barrel", "pod")):
                continue
            if uclass in ("Hero", "Troop") or nm in COOP_SIG_UNITS:
                allowed_coop_units.add(nm)
                shares = [(c6, "Prefect Aster"), (c1, "Vynthra"), (c3, "Galavax"), (c4, "Anrubic")]
                top_c, top_nm = max(shares, key=lambda x: x[0])
                if cnt > 0 and (top_c / cnt) >= 0.80:
                    unit_cmd_owner[nm] = top_nm
                else:
                    unit_cmd_owner[nm] = None

        mission_unit_rows = con.execute(
            f"""
            WITH mmo_m AS (
                SELECT
                    match_key,
                    ANY_VALUE(map_name) AS map_name,
                    BOOL_OR(won) AS won,
                    (BIT_OR(TRY_CAST(game_flags AS BIGINT)) & 96) != 0 AS is_bp
                FROM raw_match_history
                WHERE mmo = TRUE
                  AND map_name IN ({mission_keys_sql})
                  AND commander_id IN (1, 2, 3, 4, 6)
                GROUP BY match_key
            ),
            per_match_unit AS (
                SELECT
                    m.map_name,
                    m.match_key,
                    m.won,
                    m.is_bp,
                    COALESCE(a.canonical_name, TRIM(REPLACE(u.unit, CHR(160), ' '))) AS cname,
                    SUM(COALESCE(u.damage, 0)) AS dmg,
                    SUM(COALESCE(u.kills, 0)) AS kills,
                    SUM(COALESCE(u.created, 0)) AS created,
                    SUM(COALESCE(u.lost, 0)) AS lost
                FROM raw_match_chart_units u
                JOIN raw_match_chart_players p
                  ON u.match_key = p.match_key AND u.series = p.series
                JOIN mmo_m m ON u.match_key = m.match_key
                LEFT JOIN dim_unit_aliases a
                  ON LOWER(TRIM(REPLACE(u.unit, CHR(160), ' '))) = a.raw_name_lower
                WHERE p.bot = FALSE
                  AND u.unit IS NOT NULL
                  AND TRIM(REPLACE(u.unit, CHR(160), ' ')) != ''
                  AND (COALESCE(u.damage, 0) > 0 OR COALESCE(u.created, 0) > 0)
                GROUP BY 1, 2, 3, 4, 5
            )
            SELECT
                map_name,
                is_bp,
                cname,
                COUNT(*) AS matches,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins,
                ROUND(AVG(dmg)) AS avg_dmg,
                ROUND(AVG(kills), 1) AS avg_kills,
                ROUND(AVG(created), 1) AS avg_created,
                ROUND(AVG(lost), 1) AS avg_lost
            FROM per_match_unit
            GROUP BY 1, 2, 3
            """
        ).fetchall()

        mu_all_acc: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]))
        mu_bp_acc: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]))
        for mk_s, is_bp, cname, matches, wins, avg_dmg, avg_kills, avg_cr, avg_lost in mission_unit_rows:
            nm = str(cname).strip()
            if nm not in allowed_coop_units:
                continue
            m_i = int(matches)
            w_i = int(wins)
            for acc in ([mu_all_acc, mu_bp_acc] if is_bp else [mu_all_acc]):
                rec = acc[str(mk_s)][nm]
                rec[0] += m_i
                rec[1] += w_i
                rec[2] += float(avg_dmg or 0) * m_i
                rec[3] += float(avg_kills or 0) * m_i
                rec[4] += float(avg_cr or 0) * m_i
                rec[5] += float(avg_lost or 0) * m_i

        def _fmt_unit_meta(bucket: dict[str, list[float]], min_n: int = 10) -> list[dict[str, Any]]:
            items = []
            for nm, (m_n, w_n, d_s, k_s, c_s, l_s) in bucket.items():
                mi = int(m_n)
                if mi < min_n:
                    continue
                row: dict[str, Any] = {
                    "name": nm,
                    "matches": mi,
                    "winRate": _round_pct(w_n, mi),
                    "avgDmg": int(round(d_s / mi)),
                    "avgKills": round(k_s / mi, 1),
                    "avgCreated": round(c_s / mi, 1),
                    "avgLost": round(l_s / mi, 1),
                }
                owner = unit_cmd_owner.get(nm)
                if owner:
                    row["cmd"] = owner
                items.append(row)
            items.sort(key=lambda x: (-x["matches"], -(x["avgDmg"] or 0)))
            return items[:12]

        missions_out: list[dict[str, Any]] = []
        brutal_missions_out: list[dict[str, Any]] = []
        for mk in COOP_MISSION_KEYS:
            cat = mission_catalog[mk]
            r = mission_stats_map.get(mk)
            n = int(r[1]) if r else 0
            wins = int(r[2]) if r else 0
            br_n = int(r[5]) if r else 0
            br_w = int(r[6]) if r else 0
            nm_n = int(r[9]) if r else 0
            nm_w = int(r[10]) if r else 0
            bp_n = int(r[13]) if r else 0
            bp_w = int(r[14]) if r else 0
            missions_out.append({
                "key": mk,
                "name": cat["name"],
                "desc": cat["desc"],
                "n": n,
                "rawMatches": int(raw_mission_counts.get(mk, n)),
                "wins": wins,
                "wr": _round_pct(wins, n) if n >= 10 else None,
                "medSec": int(round(r[3])) if r and r[3] is not None else None,
                "p10Sec": int(round(r[4])) if r and r[4] is not None else None,
                "brutal": {
                    "n": br_n,
                    "wins": br_w,
                    "wr": _round_pct(br_w, br_n) if br_n >= 10 else None,
                    "medSec": int(round(r[7])) if r and r[7] is not None else None,
                    "p10Sec": int(round(r[8])) if r and r[8] is not None else None,
                },
                "nightmare": {
                    "n": nm_n,
                    "wins": nm_w,
                    "wr": _round_pct(nm_w, nm_n) if nm_n >= 10 else None,
                    "medSec": int(round(r[11])) if r and r[11] is not None else None,
                    "p10Sec": int(round(r[12])) if r and r[12] is not None else None,
                },
                "bestCommander": mission_best_cmd.get(mk),
                "fps": fps_map.get(mk),
                "byDifficulty": mission_by_diff.get(mk, {}),
                "topDuos": mission_top_duos.get(mk, []),
                "perf": perf_map.get(mk),
                "unitMeta": {
                    "brutalPlus": _fmt_unit_meta(mu_bp_acc.get(mk, {}), min_n=10),
                    "all": _fmt_unit_meta(mu_all_acc.get(mk, {}), min_n=10),
                },
            })
            brutal_missions_out.append({
                "key": mk,
                "n": bp_n,
                "wins": bp_w,
                "wr": _round_pct(bp_w, bp_n) if bp_n >= 10 else None,
                "medSec": int(round(r[15])) if r and r[15] is not None else None,
                "p10Sec": int(round(r[16])) if r and r[16] is not None else None,
                "bestCommander": mission_best_cmd_bp.get(mk),
            })
        missions_out.sort(key=lambda m: (-m["n"], m["name"]))
        brutal_missions_out.sort(key=lambda m: (-m["n"], m["key"]))

        # 5. Relic Progression & Season 1 (season_key=2) Hardcore Difficulty Distribution
        relic_rows = con.execute(
            "SELECT highest_level, COUNT(*) AS n FROM raw_relic_progress GROUP BY 1 ORDER BY 1"
        ).fetchall()
        relic_counts = {int(r[0]): int(r[1]) for r in relic_rows if r[0] is not None}
        relic_total = sum(relic_counts.values())
        relic_maxed = relic_counts.get(10, 0)
        relic_levels = [
            {
                "level": lv,
                "n": relic_counts.get(lv, 0),
                "pct": _round_pct(relic_counts.get(lv, 0), relic_total, 2) or 0.0,
            }
            for lv in range(1, 11)
        ]

        s2_diff_rows = con.execute(
            """
            WITH latest AS (
                SELECT player_key, MAX(highest_difficulty_won) AS max_d, SUM(battles_played) AS b, SUM(battles_won) AS w
                FROM raw_world_player_stats
                WHERE world_id = 0 AND season_key = 2 AND battles_played > 0
                GROUP BY 1
            )
            SELECT max_d, COUNT(*) AS players, SUM(b) AS battles, SUM(w) AS wins
            FROM latest
            GROUP BY 1
            ORDER BY 1
            """
        ).fetchall()
        s2_diff_by_enum = {int(r[0]): r for r in s2_diff_rows if r[0] is not None}
        s2_total_players = sum(int(r[1]) for r in s2_diff_rows)
        s2_total_battles = sum(int(r[2]) for r in s2_diff_rows)
        s2_difficulty = []
        for d in DIFFICULTIES:
            row = s2_diff_by_enum.get(d["enum"])
            p = int(row[1]) if row else 0
            b = int(row[2]) if row else 0
            w = int(row[3]) if row else 0
            s2_difficulty.append({
                "key": d["key"],
                "label": d["label"],
                "enum": d["enum"],
                "players": p,
                "playerPct": _round_pct(p, s2_total_players) or 0.0,
                "battles": b,
                "battlePct": _round_pct(b, s2_total_battles) or 0.0,
                "wr": _round_pct(w, b),
            })

        # 6. Survival Wave Tracker & Exact Percentile Lookup Array
        surv_totals = con.execute(
            """
            SELECT
                COUNT(DISTINCT match_key) AS total_runs,
                COUNT(DISTINCT player_key) AS total_players,
                COUNT(DISTINCT CASE WHEN days_survived > 0 THEN match_key END) AS tracked_runs,
                MAX(days_survived) AS peak_wave
            FROM raw_match_history
            WHERE game_mode = 'survival'
            """
        ).fetchone()
        surv_total_runs = int(surv_totals[0] or 0)
        surv_total_players = int(surv_totals[1] or 0)
        surv_tracked_runs = int(surv_totals[2] or 0)
        surv_peak_wave = int(surv_totals[3] or 28)

        surv_wave_rows = con.execute(
            """
            WITH per_match AS (
                SELECT
                    match_key,
                    MAX(days_survived) AS wave,
                    MAX(duration_seconds) AS dur,
                    BOOL_OR(won) AS won
                FROM raw_match_history
                WHERE game_mode = 'survival' AND days_survived > 0
                GROUP BY match_key
            )
            SELECT
                wave,
                COUNT(*) AS runs,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins,
                MEDIAN(CASE WHEN dur >= 10 THEN dur END) AS med_sec
            FROM per_match
            GROUP BY wave
            ORDER BY wave
            """
        ).fetchall()
        wave_map = {int(r[0]): (int(r[1]), int(r[2]), int(round(r[3] or 0))) for r in surv_wave_rows}
        surv_sum = sum(v[0] for v in wave_map.values())

        # Compute cumulative survival curves and exact dense 1..peakWave lookup
        waves_out: list[dict[str, Any]] = []
        lookup_out: list[dict[str, Any]] = []
        cum_below = 0
        median_wave = 1
        found_median = False
        for w in range(1, surv_peak_wave + 1):
            runs, wins, med_s = wave_map.get(w, (0, 0, None))
            reached_or_beat = surv_sum - cum_below
            top_pct = round(100.0 * reached_or_beat / surv_sum, 2) if surv_sum else 0.0
            share_pct = round(100.0 * runs / surv_sum, 2) if surv_sum else 0.0
            if not found_median and (cum_below + runs) >= surv_sum / 2.0:
                median_wave = w
                found_median = True
            lookup_out.append({
                "wave": w,
                "topPct": top_pct,
                "reachedOrBeat": reached_or_beat,
                "wipedHere": runs,
                "medSec": med_s,
            })
            if runs > 0:
                waves_out.append({
                    "wave": w,
                    "runs": runs,
                    "sharePct": share_pct,
                    "topPct": top_pct,
                    "reachedOrBeat": reached_or_beat,
                    "wins": wins,
                    "medSec": med_s,
                })
            cum_below += runs

        killer_waves = sorted(
            [w for w in waves_out if w["wave"] >= 2],
            key=lambda x: x["runs"],
            reverse=True,
        )[:4]

        # 6b. Survival Meta: Solo vs Duo, Faction x Mercenary Combos, and Top 15 Human Carry Units
        surv_sd_rows = con.execute(
            """
            WITH pm AS (
                SELECT
                    match_key,
                    MAX(human_players) AS hp,
                    MAX(days_survived) AS nights,
                    BOOL_OR(won) AS won
                FROM raw_match_history
                WHERE game_mode = 'survival' AND days_survived > 0
                GROUP BY match_key
            )
            SELECT
                CASE WHEN hp = 1 THEN 'solo' WHEN hp = 2 THEN 'duo' END AS kind,
                COUNT(*) AS runs,
                ROUND(AVG(nights), 2) AS avg_nights,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins,
                MAX(nights) AS peak_wave
            FROM pm
            WHERE hp IN (1, 2)
            GROUP BY 1
            """
        ).fetchall()
        surv_solo_vs_duo: dict[str, dict[str, Any]] = {}
        for kind, runs, avg_n, wins, peak_w in surv_sd_rows:
            surv_solo_vs_duo[str(kind)] = {
                "runs": int(runs),
                "avgNights": round(float(avg_n or 0), 2),
                "winRate": _round_pct(wins, runs),
                "peakWave": int(peak_w or 0),
            }

        surv_combo_rows = con.execute(
            """
            SELECT
                df.canonical_faction AS faction,
                ds.canonical_subfaction AS merc,
                COUNT(*) AS runs,
                ROUND(AVG(mh.days_survived), 2) AS avg_nights,
                SUM(CASE WHEN mh.won THEN 1 ELSE 0 END) AS wins
            FROM raw_match_history mh
            JOIN raw_match_players mp
              ON mh.match_key = mp.match_key AND mh.player_key = mp.player_key
            JOIN dim_factions df
              ON LOWER(TRIM(COALESCE(mp.faction, ''))) = df.raw_faction_lower
            JOIN dim_subfactions ds
              ON LOWER(TRIM(COALESCE(mp.subfaction, ''))) = ds.raw_subfaction_lower
            WHERE mh.game_mode = 'survival'
              AND NOT COALESCE(mp.isai, FALSE)
              AND mh.days_survived > 0
              AND df.canonical_faction IN ('Grell', 'Legion', 'Protectorate', 'Xol')
            GROUP BY 1, 2
            HAVING COUNT(*) >= 20
            ORDER BY avg_nights DESC, runs DESC
            """
        ).fetchall()
        surv_combos_out = [
            {
                "faction": str(fac),
                "merc": str(merc),
                "runs": int(runs),
                "avgNights": round(float(avg_n or 0), 2),
                "winRate": _round_pct(wins, runs),
            }
            for fac, merc, runs, avg_n, wins in surv_combo_rows
        ]

        surv_carry_rows = con.execute(
            """
            WITH surv_m AS (
                SELECT match_key, MAX(days_survived) AS nights
                FROM raw_match_history
                WHERE game_mode = 'survival' AND days_survived > 0
                GROUP BY match_key
            ),
            per_match_u AS (
                SELECT
                    u.match_key,
                    m.nights,
                    COALESCE(a.canonical_name, TRIM(REPLACE(u.unit, CHR(160), ' '))) AS cname,
                    ANY_VALUE(du.unit_class) AS uclass,
                    SUM(COALESCE(u.damage, 0)) AS dmg,
                    SUM(COALESCE(u.kills, 0)) AS kills
                FROM raw_match_chart_units u
                JOIN raw_match_chart_players p
                  ON u.match_key = p.match_key AND u.series = p.series
                JOIN surv_m m ON u.match_key = m.match_key
                LEFT JOIN dim_unit_aliases a
                  ON LOWER(TRIM(REPLACE(u.unit, CHR(160), ' '))) = a.raw_name_lower
                LEFT JOIN dim_units du
                  ON a.blueprint_id_24 = du.blueprint_id_24 AND a.blueprint_id_24 != ''
                WHERE p.bot = FALSE
                  AND u.unit IS NOT NULL
                  AND TRIM(REPLACE(u.unit, CHR(160), ' ')) != ''
                  AND COALESCE(u.damage, 0) > 0
                GROUP BY 1, 2, 3
            )
            SELECT
                cname,
                ANY_VALUE(uclass) AS uclass,
                COUNT(*) AS runs,
                ROUND(AVG(nights), 2) AS avg_nights,
                ROUND(AVG(dmg)) AS avg_dmg,
                ROUND(AVG(kills), 1) AS avg_kills
            FROM per_match_u
            GROUP BY 1
            HAVING COUNT(*) >= 30
            ORDER BY avg_nights DESC, avg_dmg DESC
            """
        ).fetchall()
        surv_carry_out: list[dict[str, Any]] = []
        for cname, uclass, runs, avg_n, avg_dmg, avg_kills in surv_carry_rows:
            nm = str(cname).strip()
            if not nm or nm in COOP_EXCL_UNITS or nm in UNRELEASED_CMD_NAMES:
                continue
            if uclass not in ("Troop", "Hero") and nm not in COOP_SIG_UNITS:
                continue
            if any(bad in nm.lower() for bad in ("turret", "mine", "dummy", "tower", "obelisk", "platform")):
                continue
            surv_carry_out.append({
                "name": nm,
                "runs": int(runs),
                "avgNights": round(float(avg_n or 0), 2),
                "avgDmg": int(round(float(avg_dmg or 0))),
                "avgKills": round(float(avg_kills or 0), 1),
            })
        surv_carry_out = surv_carry_out[:15]

        surv_meta_out = {
            "soloVsDuo": surv_solo_vs_duo,
            "combos": surv_combos_out,
            "carryUnits": surv_carry_out,
        }

        # 7. Galactic War Frontline (Season 1 / season_key=2 planet_influence + alliance_war_scores_daily + hotspots + boards)
        gw_latest_date = con.execute(
            "SELECT MAX(snapshot_date) FROM raw_alliance_war_scores_daily WHERE world_id = 0"
        ).fetchone()[0]
        gw_latest_iso = str(gw_latest_date)[:10] if gw_latest_date else ""

        # Sync latest alliance standings with live Season 1 map capture when capture date >= latest daily snapshot
        # so /frontline and /galactic-map always agree 100% on live scores & controlled planets.
        live_cap_scores: dict[int, tuple[int, int]] = {}
        live_cap_as_of: str | None = None
        cap_file = STATS_API_DIR / "galactic_map_live_s1.json"
        if cap_file.is_file():
            try:
                cap_raw = json.loads(cap_file.read_text(encoding="utf-8"))
                cap_ts = str(cap_raw.get("capturedAt") or cap_raw.get("captured_at") or "")
                cap_day = cap_ts[:10]
                if cap_day and (not gw_latest_iso or cap_day >= gw_latest_iso):
                    name_to_aid = {
                        "the keeper council": 0, "keeper council": 0, "keeper": 0,
                        "the eden accord": 1, "eden accord": 1, "eden": 1,
                        "the obsidian order": 2, "obsidian order": 2, "obsidian": 2,
                    }
                    for a_row in cap_raw.get("alliances") or []:
                        aid_c = name_to_aid.get(str(a_row.get("name") or "").strip().lower())
                        if aid_c is not None:
                            live_cap_scores[aid_c] = (
                                int(a_row.get("score") or 0),
                                int(a_row.get("planets") or 0),
                            )
                    if live_cap_scores:
                        live_cap_as_of = cap_day
            except (OSError, ValueError, TypeError):
                live_cap_scores = {}

        gw_scores_rows = con.execute(
            """
            SELECT
                alliance_id,
                total_score,
                system_control_points,
                influence_pool_points,
                pirate_penalty,
                planets_controlled,
                pirates_in_territory,
                home_core_planets_owned,
                enemy_core_planets_owned,
                middle_planets_owned,
                side_planets_owned
            FROM raw_alliance_war_scores_daily
            WHERE world_id = 0 AND snapshot_date = ?
            ORDER BY total_score DESC
            """,
            [gw_latest_date],
        ).fetchall()
        gw_scores_map = {int(r[0]): r for r in gw_scores_rows}

        gw_inf_rows = con.execute(
            """
            SELECT
                alliance_id,
                COUNT(DISTINCT player_key) AS players,
                COUNT(DISTINCT node_object_id) AS sectors,
                SUM(all_time_influence) AS influence,
                SUM(all_time_battles) AS battles,
                SUM(all_time_wins) AS wins,
                SUM(month_influence) AS month_influence,
                SUM(month_battles) AS month_battles
            FROM raw_planet_influence
            WHERE world_id = 0 AND season_key = 2 AND alliance_id >= 0
            GROUP BY alliance_id
            ORDER BY influence DESC
            """
        ).fetchall()
        gw_total_inf = sum(int(r[3] or 0) for r in gw_inf_rows)
        gw_total_battles = sum(int(r[4] or 0) for r in gw_inf_rows)
        gw_total_sectors = max((int(r[2] or 0) for r in gw_inf_rows), default=0)

        # Active alliance members from v_player_alliances_clean (world_id = 0)
        pa_rows = con.execute(
            """
            SELECT alliance_id, COUNT(DISTINCT player_key) AS members
            FROM v_player_alliances_clean
            WHERE world_id = 0 AND alliance_id >= 0
            GROUP BY 1
            """
        ).fetchall()
        pa_map = {int(r[0]): int(r[1]) for r in pa_rows}

        # Verified in-game Galactic War Alliance names & colours (ST_GalacticWar.uexp + commander correlation)
        default_alliances = {
            0: ("The Keeper Council", "#4aa8f0"),
            1: ("The Eden Accord", "#8fd14f"),
            2: ("The Obsidian Order", "#e25b4b"),
        }
        alliances_out: list[dict[str, Any]] = []
        for r in gw_inf_rows:
            aid = int(r[0])
            sc = gw_scores_map.get(aid)
            mapped = aid in alliances_map or aid in default_alliances
            aname = (
                alliances_map[aid]["name"]
                if aid in alliances_map
                else default_alliances.get(aid, (f"Alliance #{aid}", "#8f8c86"))[0]
            )
            acolor = (
                alliances_map[aid]["color"]
                if aid in alliances_map and alliances_map[aid]["color"]
                else default_alliances.get(aid, ("", "#8f8c86"))[1]
            )
            inf = int(r[3] or 0)
            bat = int(r[4] or 0)
            win = int(r[5] or 0)
            cap_ov = live_cap_scores.get(aid)
            eff_score = cap_ov[0] if cap_ov else (int(sc[1]) if sc else None)
            eff_planets = cap_ov[1] if cap_ov else (int(sc[5]) if sc else None)
            alliances_out.append({
                "id": aid,
                "name": aname,
                "mapped": mapped,
                "color": acolor,
                "players": int(r[1] or 0),
                "allTimeMembers": pa_map.get(aid, int(r[1] or 0)),
                "sectors": int(r[2] or 0),
                "influence": inf,
                "influencePct": _round_pct(inf, gw_total_inf) or 0.0,
                "battles": bat,
                "battlePct": _round_pct(bat, gw_total_battles) or 0.0,
                "wins": win,
                "wr": _round_pct(win, bat),
                "monthInfluence": int(r[6] or 0),
                "monthBattles": int(r[7] or 0),
                "totalScore": eff_score,
                "systemControlPoints": int(sc[2]) if sc else None,
                "influencePoolPoints": int(sc[3]) if sc else None,
                "piratePenalty": int(sc[4]) if sc else 0,
                "planetsControlled": eff_planets,
                "piratesInTerritory": int(sc[6]) if sc else 0,
            })

        # 7a. Bloodiest Contested Planets (Season 1 only, matching /galactic-map exact clean-flip rule)
        # Filter strictly to world_id=0 and event_at >= 2026-10-02, resolve blank-name Season 1
        # logical_node_ids via verified bijection, drop same-second duplicates and phantom
        # previous_alliance_id=100 no-ops, and merge by LOWER(TRIM(name)) so casing variants never split.
        SEASON_1_START = "2026-10-02"
        VERIFIED_S1_BLANK_LIDS: dict[int, str] = {
            0: "The High Council",
            1: "Neera's Gift",
            2: "Typhon's Call",
            3: "Artemis Grotto",
            7: "Glittering Hope",
            10: "Eden's Heart",
            15: "Raider's Reef",
            18: "Occam's Abode",
            21: "Titan's Fall",
            47: "Idal's Word",
            53: "Inferno's Edge Stronghold",
            65: "Vulcan's Breath",
            67: "Wilds End",
            71: "Leviathan's Wake",
            73: "Devil's Trident",
            74: "Orion's Gate",
        }
        oe_s1_rows = con.execute(
            f"""
            SELECT
                event_at,
                node_object_id,
                node_logical_id,
                node_name,
                previous_alliance_id,
                new_alliance_id,
                decisive_commander_id
            FROM raw_planet_ownership_events
            WHERE world_id = 0
              AND event_at >= TIMESTAMP '{SEASON_1_START}'
              AND new_alliance_id IN (0, 1, 2, 4)
            ORDER BY event_at ASC
            """
        ).fetchall()

        lid_name_history: dict[int, list[tuple[Any, str]]] = defaultdict(list)
        raw_evs_by_lid: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for ev_at, oid, lid, nm, prev_a, new_a, cmd_id in oe_s1_rows:
            lid_i = int(lid) if lid is not None else (int(oid) % 1000000 if oid is not None else -1)
            nm_s = str(nm).strip() if nm is not None else ""
            if nm_s and not nm_s.startswith("Node ") and not nm_s.startswith("Node_"):
                lid_name_history[lid_i].append((ev_at, nm_s))
            raw_evs_by_lid[lid_i].append({
                "at": ev_at,
                "prev": int(prev_a) if prev_a is not None else 100,
                "new": int(new_a),
                "cmd": int(cmd_id) if cmd_id is not None and int(cmd_id) in (1, 2, 3, 4, 6) else None,
            })

        # Also merge any future season_key=2 flips from raw_planet_season_flips (deduplicated below)
        try:
            flips_s2_rows = con.execute(
                """
                SELECT event_at, node_object_id, previous_alliance_id, new_alliance_id
                FROM raw_planet_season_flips
                WHERE world_id = 0 AND season_key = 2 AND new_alliance_id IN (0, 1, 2, 4)
                ORDER BY event_at ASC
                """
            ).fetchall()
            for ev_at, oid, prev_a, new_a in flips_s2_rows:
                oid_i = int(oid)
                lid_i = oid_i % 1000000 if 1000000 <= oid_i < 2000000 else oid_i
                raw_evs_by_lid[lid_i].append({
                    "at": ev_at,
                    "prev": int(prev_a) if prev_a is not None else 100,
                    "new": int(new_a),
                    "cmd": None,
                })
        except Exception:
            pass

        # Resolve canonical name per LID (prefer latest non-ALL-CAPS title casing), then group by LOWER(TRIM(name))
        events_by_canon_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
        names_by_canon_key: dict[str, list[tuple[Any, str]]] = defaultdict(list)
        for lid_i, evs in raw_evs_by_lid.items():
            hist = lid_name_history.get(lid_i)
            if hist:
                non_caps = [x for x in hist if not (x[1].isupper() and len(x[1]) > 3)]
                canon_name = non_caps[-1][1] if non_caps else hist[-1][1]
                canon_at = non_caps[-1][0] if non_caps else hist[-1][0]
            elif lid_i in VERIFIED_S1_BLANK_LIDS:
                canon_name = VERIFIED_S1_BLANK_LIDS[lid_i]
                canon_at = evs[-1]["at"]
            else:
                continue
            key = canon_name.strip().lower()
            if not key:
                continue
            names_by_canon_key[key].append((canon_at, canon_name))
            events_by_canon_key[key].extend(evs)

        hotspots_all: list[dict[str, Any]] = []
        for key, raw_evs in events_by_canon_key.items():
            raw_evs.sort(key=lambda e: str(e["at"]))
            seen_sec: set[tuple[str, int, int]] = set()
            cleaned: list[dict[str, Any]] = []
            prev_owner: int | None = None
            for ev in raw_evs:
                p_id, n_id = ev["prev"], ev["new"]
                sec_key = (str(ev["at"])[:19], p_id, n_id)
                if sec_key in seen_sec:
                    continue
                seen_sec.add(sec_key)
                if prev_owner is not None and n_id == prev_owner:
                    continue
                if prev_owner is not None and p_id == 100 and prev_owner != 100:
                    p_id = prev_owner
                cleaned.append({"at": ev["at"], "prev": p_id, "new": n_id, "cmd": ev["cmd"]})
                prev_owner = n_id
            if not cleaned:
                continue
            cands = sorted(names_by_canon_key[key], key=lambda x: str(x[0]))
            non_caps = [x for x in cands if not (x[1].isupper() and len(x[1]) > 3)]
            disp_name = non_caps[-1][1] if non_caps else cands[-1][1]
            cmds = [e["cmd"] for e in cleaned if e["cmd"] is not None]
            top_cmd_id = Counter(cmds).most_common(1)[0][0] if cmds else None
            hotspots_all.append({
                "name": disp_name,
                "flips": len(cleaned),
                "lastFlip": str(cleaned[-1]["at"])[:10],
                "holderId": int(cleaned[-1]["new"]),
                "topCommander": CMD_BY_ID[top_cmd_id]["name"] if top_cmd_id is not None and top_cmd_id in CMD_BY_ID else None,
                "topRace": CMD_BY_ID[top_cmd_id]["race"] if top_cmd_id is not None and top_cmd_id in CMD_BY_ID else None,
            })

        hotspots_all.sort(key=lambda x: (-x["flips"], x["name"]))
        hotspots_out = hotspots_all[:12]

        # 7b. Season 1 Alliance War Score Timeline (strictly since Season 1 start 2026-10-02, sampled every 3 days)
        tl_rows = con.execute(
            f"""
            SELECT CAST(snapshot_date AS VARCHAR) AS dt, alliance_id, total_score, planets_controlled
            FROM raw_alliance_war_scores_daily
            WHERE world_id = 0 AND snapshot_date >= '{SEASON_1_START}' AND alliance_id IN (0, 1, 2)
            ORDER BY snapshot_date ASC, alliance_id ASC
            """
        ).fetchall()
        tl_by_dt: dict[str, dict[int, tuple[int, int]]] = {}
        for dt, aid, sc, pl in tl_rows:
            tl_by_dt.setdefault(str(dt)[:10], {})[int(aid)] = (int(sc or 0), int(pl or 0))
        if live_cap_scores and live_cap_as_of:
            tl_by_dt.setdefault(live_cap_as_of, {}).update(live_cap_scores)
        all_dts = sorted(tl_by_dt.keys())
        keep_dts = [d for i, d in enumerate(all_dts) if i % 3 == 0 or i == len(all_dts) - 1]
        timeline_out = [
            {
                "d": d,
                "s": [tl_by_dt[d].get(a, (0, 0))[0] for a in (0, 1, 2)],
                "p": [tl_by_dt[d].get(a, (0, 0))[1] for a in (0, 1, 2)],
            }
            for d in keep_dts
        ]

        # 7c. Biggest single-battle occupation swings (Season 0 archive Aug–Oct 2; real battles game_time > 0 only, zero player_keys)
        swing_rows = con.execute(
            """
            SELECT
                commander_id,
                map_name,
                COUNT(*) AS n,
                MAX(influence_earned) AS max_inf,
                CAST(ROUND(MEDIAN(influence_earned)) AS BIGINT) AS med_inf,
                CAST(ROUND(MEDIAN(game_time)) AS BIGINT) AS med_sec
            FROM raw_planet_season_big_gains
            WHERE world_id = 0
              AND battle_won = TRUE
              AND game_time > 0
              AND commander_id IN (1, 2, 3, 4, 6)
              AND map_name IS NOT NULL
            GROUP BY 1, 2
            HAVING COUNT(*) >= 5
            ORDER BY max_inf DESC
            LIMIT 10
            """
        ).fetchall()
        big_swings_out = [
            {
                "commander": CMD_BY_ID[int(r[0])]["name"],
                "race": CMD_BY_ID[int(r[0])]["race"],
                "mapKey": str(r[1]),
                "mapName": mission_catalog.get(str(r[1]), {}).get("name", str(r[1]).replace("Coop_", "")),
                "maxInf": int(r[3] or 0),
                "medInf": int(r[4] or 0),
                "medSec": int(r[5] or 0),
            }
            for r in swing_rows
        ]

        # 7d. Alliance Territory Breakdown (latest daily war score snapshot for world_id=0)
        territory_out: list[dict[str, Any]] = []
        for r in gw_scores_rows:
            aid = int(r[0])
            aname = (
                alliances_map[aid]["name"]
                if aid in alliances_map
                else default_alliances.get(aid, (f"Alliance #{aid}", "#8f8c86"))[0]
            )
            acolor = (
                alliances_map[aid]["color"]
                if aid in alliances_map and alliances_map[aid]["color"]
                else default_alliances.get(aid, ("", "#8f8c86"))[1]
            )
            cap_ov = live_cap_scores.get(aid)
            t_score = cap_ov[0] if cap_ov else int(r[1] or 0)
            t_planets = cap_ov[1] if cap_ov else int(r[5] or 0)
            t_sc_pts = int(r[2] or 0) + (t_score - int(r[1] or 0))
            t_side = max(0, int(r[10] or 0) + (t_planets - int(r[5] or 0)))
            territory_out.append({
                "id": aid,
                "name": aname,
                "color": acolor,
                "totalScore": t_score,
                "systemControlPts": t_sc_pts,
                "influencePoolPts": int(r[3] or 0),
                "piratePenalty": int(r[4] or 0),
                "planetsControlled": t_planets,
                "pirates": int(r[6] or 0),
                "homeCore": int(r[7] or 0),
                "enemyCore": int(r[8] or 0),
                "middle": int(r[9] or 0),
                "side": t_side,
            })
        territory_out.sort(key=lambda x: (-x["totalScore"], -x["planetsControlled"]))

        # 7e. Season 0 vs Season 1 Champions & History (deduplicated war_seasons + war_season_alliances)
        seasons_out: list[dict[str, Any]] = []
        s1_meta = con.execute(
            """
            SELECT DISTINCT
                season_key,
                CAST(war_end_at AS VARCHAR) AS end_at,
                window_hours,
                winner_alliance_id
            FROM raw_war_seasons
            WHERE world_id = 0
            ORDER BY season_key ASC
            """
        ).fetchall()
        s1_all_rows = con.execute(
            """
            SELECT
                season_key,
                alliance_id,
                MAX(final_score) AS final_score,
                MAX(seconds_at_rank1) AS sec1,
                MAX(seconds_at_rank2) AS sec2,
                MAX(seconds_at_rank3) AS sec3
            FROM raw_war_season_alliances
            WHERE world_id = 0
            GROUP BY 1, 2
            ORDER BY 1 ASC, final_score DESC
            """
        ).fetchall()
        s1_by_season: dict[int, list[dict[str, Any]]] = {}
        for skey, aid, fsc, s1, s2, s3 in s1_all_rows:
            aid_i = int(aid)
            aname = (
                alliances_map[aid_i]["name"]
                if aid_i in alliances_map
                else default_alliances.get(aid_i, (f"Alliance #{aid_i}", "#8f8c86"))[0]
            )
            acolor = (
                alliances_map[aid_i]["color"]
                if aid_i in alliances_map and alliances_map[aid_i]["color"]
                else default_alliances.get(aid_i, ("", "#8f8c86"))[1]
            )
            s1_by_season.setdefault(int(skey), []).append({
                "id": aid_i,
                "name": aname,
                "color": acolor,
                "finalScore": int(fsc or 0),
                "hoursAtRank1": round((s1 or 0) / 3600.0, 1),
                "hoursAtRank2": round((s2 or 0) / 3600.0, 1),
                "hoursAtRank3": round((s3 or 0) / 3600.0, 1),
            })

        seen_season_keys: set[int] = set()
        for skey, end_at, win_hrs, winner_id in s1_meta:
            sk = int(skey)
            if sk in seen_season_keys:
                continue
            seen_season_keys.add(sk)
            wid = int(winner_id) if winner_id is not None else None
            wname = (
                alliances_map[wid]["name"]
                if wid is not None and wid in alliances_map
                else default_alliances.get(wid, (f"Alliance #{wid}", "#8f8c86"))[0]
                if wid is not None
                else None
            )
            wcol = (
                alliances_map[wid]["color"]
                if wid is not None and wid in alliances_map and alliances_map[wid]["color"]
                else default_alliances.get(wid, ("", "#8f8c86"))[1]
                if wid is not None
                else "#8f8c86"
            )
            display_season = max(0, sk - 1)
            seasons_out.append({
                "season": display_season,
                "label": f"Season {display_season} (Archive)" if display_season == 0 else f"Season {display_season}",
                "status": "completed",
                "date": str(end_at)[:10] if end_at else None,
                "windowHours": int(win_hrs or 48),
                "winnerId": wid,
                "winner": wname,
                "winnerColor": wcol,
                "alliances": s1_by_season.get(sk, []),
            })

        # Append live Season 1 (season_key=2) summary computed from daily war scores (strictly since Season 1 start 2026-10-02)
        s2_daily_lead = con.execute(
            f"""
            WITH ranked AS (
                SELECT
                    snapshot_date,
                    alliance_id,
                    total_score,
                    planets_controlled,
                    RANK() OVER (PARTITION BY snapshot_date ORDER BY total_score DESC) AS rk
                FROM raw_alliance_war_scores_daily
                WHERE world_id = 0 AND snapshot_date >= '{SEASON_1_START}' AND alliance_id IN (0, 1, 2)
            )
            SELECT
                alliance_id,
                COUNT(*) AS days_tracked,
                SUM(CASE WHEN rk = 1 THEN 1 ELSE 0 END) AS days_rank1,
                MAX(total_score) AS peak_score,
                MAX(planets_controlled) AS peak_planets
            FROM ranked
            GROUP BY 1
            """
        ).fetchall()
        s2_lead_map = {
            int(r[0]): {
                "daysTracked": int(r[1] or 0),
                "daysAtRank1": int(r[2] or 0),
                "peakScore": int(r[3] or 0),
                "peakPlanets": int(r[4] or 0),
            }
            for r in s2_daily_lead
        }
        s2_days_tracked = max((v["daysTracked"] for v in s2_lead_map.values()), default=0)
        s2_alliances_summary = []
        for a in sorted(alliances_out, key=lambda x: -(x.get("totalScore") or 0)):
            lm = s2_lead_map.get(a["id"], {})
            s2_alliances_summary.append({
                "id": a["id"],
                "name": a["name"],
                "color": a["color"],
                "finalScore": a.get("totalScore") or 0,
                "peakScore": lm.get("peakScore", a.get("totalScore") or 0),
                "planetsControlled": a.get("planetsControlled") or 0,
                "peakPlanets": lm.get("peakPlanets", a.get("planetsControlled") or 0),
                "daysAtRank1": lm.get("daysAtRank1", 0),
                "hoursAtRank1": round(lm.get("daysAtRank1", 0) * 24.0, 1),
                "influencePct": a.get("influencePct") or 0.0,
            })
        s2_leader = s2_alliances_summary[0] if s2_alliances_summary else None
        seasons_out.append({
            "season": 1,
            "label": "Season 1 (Live)",
            "status": "active",
            "startDate": SEASON_1_START,
            "date": str(gw_latest_date)[:10] if gw_latest_date else None,
            "daysTracked": s2_days_tracked,
            "winnerId": s2_leader["id"] if s2_leader else None,
            "winner": s2_leader["name"] if s2_leader else None,
            "winnerColor": s2_leader["color"] if s2_leader else "#8f8c86",
            "alliances": s2_alliances_summary,
        })

        # 7f. Daily Galactic War Momentum & Pirate Pressure (last 14d from raw_alliance_war_scores_daily,
        # synced with live standings so planet counts & scores never contradict top standings or /galactic-map).
        # Strictly aggregate alliance score/planets/pirates — ZERO route or coverage-window spoilers.
        hp_rows = con.execute(
            """
            WITH mx AS (
                SELECT MAX(CAST(snapshot_date AS DATE)) AS max_d
                FROM raw_alliance_war_scores_daily
                WHERE world_id = 0 AND alliance_id IN (0, 1, 2)
            )
            SELECT
                CAST(snapshot_date AS VARCHAR) AS dt,
                alliance_id,
                total_score,
                planets_controlled,
                pirate_penalty,
                pirates_in_territory
            FROM raw_alliance_war_scores_daily, mx
            WHERE world_id = 0
              AND alliance_id IN (0, 1, 2)
              AND CAST(snapshot_date AS DATE) >= mx.max_d - INTERVAL 14 DAY
            ORDER BY snapshot_date ASC, alliance_id ASC
            """
        ).fetchall()

        hp_by_day: dict[str, dict[int, tuple[int, int, int, int]]] = {}
        for dt, aid, sc, pl, pp, pir in hp_rows:
            d_key = str(dt)[:10]
            hp_by_day.setdefault(d_key, {})[int(aid)] = (
                int(sc or 0),
                int(pl or 0),
                int(pp or 0),
                int(pir or 0),
            )
        if live_cap_scores and live_cap_as_of:
            cur_day = hp_by_day.setdefault(live_cap_as_of, {})
            for a_id, (c_sc, c_pl) in live_cap_scores.items():
                prev_pp, prev_pir = cur_day.get(a_id, (0, 0, 0, 0))[2:]
                cur_day[a_id] = (c_sc, c_pl, prev_pp, prev_pir)

        all_hp_days = sorted(hp_by_day.keys())
        hp_points_out = [
            {
                "t": d,
                "score": [hp_by_day[d].get(a, (0, 0, 0, 0))[0] for a in (0, 1, 2)],
                "planets": [hp_by_day[d].get(a, (0, 0, 0, 0))[1] for a in (0, 1, 2)],
                "piratePenalty": [hp_by_day[d].get(a, (0, 0, 0, 0))[2] for a in (0, 1, 2)],
                "pirates": [hp_by_day[d].get(a, (0, 0, 0, 0))[3] for a in (0, 1, 2)],
            }
            for d in all_hp_days
        ]

        # Compute clean latest 24h + last 7d delta summary per alliance (0=Keeper, 1=Eden, 2=Obsidian)
        ALLIANCE_SHORTS = {0: "Keeper", 1: "Eden", 2: "Obsidian"}
        hp_last24h: list[dict[str, Any]] = []
        if all_hp_days:
            latest_d = all_hp_days[-1]
            prev_1d = all_hp_days[-2] if len(all_hp_days) >= 2 else latest_d
            prev_7d = all_hp_days[max(0, len(all_hp_days) - 8)]
            for a in (0, 1, 2):
                cur = hp_by_day[latest_d].get(a, (0, 0, 0, 0))
                prv1 = hp_by_day[prev_1d].get(a, (0, 0, 0, 0))
                prv7 = hp_by_day[prev_7d].get(a, (0, 0, 0, 0))
                aname = (
                    alliances_map[a]["name"]
                    if a in alliances_map
                    else default_alliances.get(a, (ALLIANCE_SHORTS[a], "#8f8c86"))[0]
                )
                hp_last24h.append({
                    "id": a,
                    "short": ALLIANCE_SHORTS[a],
                    "name": aname,
                    "score": cur[0],
                    "planets": cur[1],
                    "scoreDelta": cur[0] - prv1[0],
                    "planetDelta": cur[1] - prv1[1],
                    "scoreDelta7d": cur[0] - prv7[0],
                    "planetDelta7d": cur[1] - prv7[1],
                    "piratePressure": cur[2],
                    "pirates": cur[3],
                })

        hourly_pulse_out = {
            "cadence": "daily",
            "intervalHours": 24,
            "asOf": all_hp_days[-1] if all_hp_days else None,
            "alliances": [
                {
                    "id": a,
                    "short": ALLIANCE_SHORTS[a],
                    "name": (
                        alliances_map[a]["name"]
                        if a in alliances_map
                        else default_alliances.get(a, (ALLIANCE_SHORTS[a], "#8f8c86"))[0]
                    ),
                }
                for a in (0, 1, 2)
            ],
            "last24h": hp_last24h,
            "points": hp_points_out,
        }

        # 8. Co-op Unit Damage Leaderboard (world_player_breakdowns kind='damage_by_unit_type')
        # Strict public-4-Commander allow-list so unreleased commanders (Dread/Koru/Mera) are never exposed.
        COOP_UNIT_MAP: dict[str, tuple[str, str, str, str]] = {
            "Troop_Aster_Ironwing_C": ("Ironwing", "Prefect Aster", "Protectorate", "ironwing"),
            "Troop_Aster_Commando_C": ("Commando", "Prefect Aster", "Protectorate", "commando"),
            "Troop_Aster_Sentinel_C": ("Sentinel", "Prefect Aster", "Protectorate", "sentinel"),
            "Troop_Coop_Aster_C": ("Prefect Aster (Hero)", "Prefect Aster", "Protectorate", "prefect-aster"),
            "Troop_Prot_Bastion_C": ("Bastion (Core)", "Prefect Aster", "Protectorate", "bastion"),
            "Troop_Aster_Bastion_C": ("Bastion (Aster)", "Prefect Aster", "Protectorate", "bastion"),
            "Troop_Aster_WeaponX_C": ("Sol Invictus", "Prefect Aster", "Protectorate", "sol-invictus"),
            "Troop_Aster_Titan_C": ("Titan", "Prefect Aster", "Protectorate", "titan"),
            "Troop_Aster_Strider_C": ("Strider", "Prefect Aster", "Protectorate", "strider"),
            "Troop_Aster_Juggernaut_C": ("Juggernaut", "Prefect Aster", "Protectorate", "juggernaut"),
            "Troop_Aster_Griffin_C": ("Griffin", "Prefect Aster", "Protectorate", "griffin"),
            "Troop_Aster_PredatorMine": ("Predator Mine", "Prefect Aster", "Protectorate", "predator"),
            "Troop_Coop_Aster_Predato": ("Predator", "Prefect Aster", "Protectorate", "predator"),
            "GrellVineAttacker_C": ("Cultivator Defender", "Vynthra", "Grell", "cultivator"),
            "Troop_Vynthra_Behemoth_C": ("Behemoth", "Vynthra", "Grell", "behemoth"),
            "Troop_Coop_Vynthra_C": ("Vynthra (Hero)", "Vynthra", "Grell", "vynthra"),
            "Troop_Grell_ManEater_C": ("Mandragora", "Vynthra", "Grell", "mandragora"),
            "Troop_GrellThresher_C": ("Thresher", "Vynthra", "Grell", "thresher"),
            "Troop_GrellReaver_C": ("Reaver", "Vynthra", "Grell", "reaver"),
            "Troop_GrellLasher_C": ("Lasher", "Vynthra", "Grell", "lasher"),
            "Troop_GrellStinger_C": ("Stinger", "Vynthra", "Grell", "stinger"),
            "Troop_GrellHarbinger_C": ("Harbinger", "Vynthra", "Grell", "harbinger"),
            "Empire_DefensiveObelisk_": ("Guardian Obelisk", "Galavax", "Legion", "guardian-obelisk"),
            "Troop_Galavax_EmperorPro": ("Emperor's Prototype", "Galavax", "Legion", "dreadnought"),
            "Troop_Galavax_TerrorTank": ("Terror Tank", "Galavax", "Legion", "terror-tank"),
            "Troop_Coop_Galavax_C": ("Galavax (Hero)", "Galavax", "Legion", "galavax"),
            "Troop_Galavax_Thrall_C": ("Thrall", "Galavax", "Legion", "thrall"),
            "Troop_Galavax_Steelsworn": ("Steelsworn", "Galavax", "Legion", "steelsworn"),
            "Galavax_DN_LightningRod_": ("Dreadnought Lightning Rod", "Galavax", "Legion", "dreadnought"),
            "Empire_MonolithTurret_C": ("Monolith Turret", "Galavax", "Legion", "monolith"),
            "Galavax_DN_GatlingGun_C": ("Dreadnought Gatling", "Galavax", "Legion", "dreadnought"),
            "Troop_Galavax_Dreadnough": ("Dreadnought", "Galavax", "Legion", "dreadnought"),
            "Troop_Anrubic_Spectron_C": ("Spectron", "Anrubic", "Xol", "spectron"),
            "Troop_Anrubic_Havoc_C": ("Havoc", "Anrubic", "Xol", "havoc"),
            "Troop_Coop_Anrubic_C": ("Anrubic (Hero)", "Anrubic", "Xol", "anrubic"),
            "Troop_Anrubic_Echo_C": ("Echo", "Anrubic", "Xol", "echo"),
            "Troop_Anrubic_Rumbler_C": ("Rumbler", "Anrubic", "Xol", "rumbler"),
            "Troop_Anrubic_Defiant_C": ("Defiant", "Anrubic", "Xol", "defiant"),
            "Troop_Anrubic_Synapse_C": ("Synapse", "Anrubic", "Xol", "synapse"),
            "Troop_Anrubic_Paradox_C": ("Paradox", "Anrubic", "Xol", "paradox"),
        }
        dmg_rows = con.execute(
            """
            SELECT
                item,
                COUNT(*) AS players,
                CAST(ROUND(SUM(value)) AS BIGINT) AS tot_dmg,
                CAST(ROUND(AVG(value)) AS BIGINT) AS avg_dmg,
                CAST(ROUND(MAX(value)) AS BIGINT) AS max_dmg
            FROM raw_world_player_breakdowns
            WHERE kind = 'damage_by_unit_type' AND value > 0
            GROUP BY 1
            HAVING COUNT(*) >= 100
            ORDER BY tot_dmg DESC
            """
        ).fetchall()
        unit_damage_out = []
        for raw_item, players, tot_dmg, avg_dmg, max_dmg in dmg_rows:
            meta_u = COOP_UNIT_MAP.get(str(raw_item))
            if not meta_u:
                continue
            uname, cname, race, pic = meta_u
            unit_damage_out.append({
                "name": uname,
                "commander": cname,
                "race": race,
                "pic": pic,
                "players": int(players),
                "totalDmg": int(tot_dmg),
                "avgDmg": int(avg_dmg),
                "maxDmg": int(max_dmg),
            })

        # 9. Mission Speedruns, Cleanest Clears & Survival Records (mission_records)
        rec_rows = con.execute(
            """
            SELECT
                mission,
                stat,
                COUNT(*) AS n,
                CAST(ROUND(QUANTILE_CONT(value, 0.05)) AS BIGINT) AS p05,
                CAST(ROUND(QUANTILE_CONT(value, 0.10)) AS BIGINT) AS p10,
                CAST(ROUND(MEDIAN(value)) AS BIGINT) AS med,
                CAST(ROUND(QUANTILE_CONT(value, 0.95)) AS BIGINT) AS p95,
                CAST(ROUND(MAX(value)) AS BIGINT) AS mx
            FROM raw_mission_records
            WHERE (stat = 'FastestTime' AND value >= 180)
               OR (stat IN ('UnitsLost', 'EnemiesDestroyed', 'NightsSurvived', 'TimeSurvived', 'FinalWaveKills', 'BeyondWaveKills') AND value > 0)
            GROUP BY 1, 2
            """
        ).fetchall()
        rec_by_m: dict[str, dict[str, dict[str, int]]] = {}
        for m_key, st, n, p05, p10, med, p95, mx in rec_rows:
            rec_by_m.setdefault(str(m_key), {})[str(st)] = {
                "n": int(n), "p05": int(p05), "p10": int(p10), "med": int(med), "p95": int(p95), "max": int(mx),
            }
        speedruns_out = []
        for m_key in COOP_MISSION_KEYS:
            if m_key == "Coop_Tutorial":
                continue
            rm = rec_by_m.get(m_key, {})
            ft = rm.get("FastestTime")
            ul = rm.get("UnitsLost")
            ed = rm.get("EnemiesDestroyed")
            if not (ft or ul or ed):
                continue
            speedruns_out.append({
                "key": m_key,
                "name": mission_catalog.get(m_key, {}).get("name", m_key),
                "p05Sec": ft["p05"] if ft else None,
                "medSec": ft["med"] if ft else None,
                "lowLossP10": ul["p10"] if ul else None,
                "medLoss": ul["med"] if ul else None,
                "killsP95": ed["p95"] if ed else None,
                "killsMed": ed["med"] if ed else None,
                "killsMax": ed["max"] if ed else None,
            })
        speedruns_out.sort(key=lambda x: x["p05Sec"] or 999999)

        # 9b. Brutal & Nightmare Only Speedruns & Cleanest Clears (raw_match_history + raw_match_chart_players)
        bp_speed_rows = con.execute(
            f"""
            WITH per_match AS (
                SELECT
                    match_key,
                    ANY_VALUE(map_name) AS map_name,
                    BOOL_OR(won) AS won,
                    MAX(duration_seconds) AS dur,
                    BIT_OR(TRY_CAST(game_flags AS BIGINT)) AS gf
                FROM raw_match_history
                WHERE mmo = TRUE AND map_name IN ({mission_keys_sql}) AND map_name != 'Coop_Tutorial'
                GROUP BY match_key
                HAVING COUNT(*) BETWEEN 1 AND 4
            )
            SELECT
                map_name,
                COUNT(*) FILTER (WHERE (gf & 96) != 0 AND won AND dur >= 180) AS n_win,
                CAST(ROUND(QUANTILE_CONT(dur, 0.05) FILTER (WHERE (gf & 96) != 0 AND won AND dur >= 180)) AS BIGINT) AS p05,
                CAST(ROUND(MEDIAN(dur) FILTER (WHERE (gf & 96) != 0 AND won AND dur >= 180)) AS BIGINT) AS med
            FROM per_match
            GROUP BY map_name
            """
        ).fetchall()
        bp_speed_map = {str(r[0]): r for r in bp_speed_rows}

        bp_chart_rows = con.execute(
            f"""
            WITH bp_wins AS (
                SELECT DISTINCT match_key, map_name
                FROM raw_match_history
                WHERE mmo = TRUE
                  AND won = TRUE
                  AND (TRY_CAST(game_flags AS BIGINT) & 96) != 0
                  AND map_name IN ({mission_keys_sql})
                  AND map_name != 'Coop_Tutorial'
            )
            SELECT
                b.map_name,
                CAST(ROUND(QUANTILE_CONT(c.lost, 0.10) FILTER (WHERE c.lost > 0)) AS BIGINT) AS loss_p10,
                CAST(ROUND(MEDIAN(c.lost) FILTER (WHERE c.lost > 0)) AS BIGINT) AS loss_med,
                CAST(ROUND(QUANTILE_CONT(c.kills, 0.95) FILTER (WHERE c.kills > 0)) AS BIGINT) AS kills_p95,
                CAST(ROUND(MEDIAN(c.kills) FILTER (WHERE c.kills > 0)) AS BIGINT) AS kills_med,
                CAST(ROUND(MAX(c.kills)) AS BIGINT) AS kills_max
            FROM raw_match_chart_players c
            JOIN bp_wins b ON c.match_key = b.match_key
            WHERE NOT c.bot
            GROUP BY b.map_name
            """
        ).fetchall()
        bp_chart_map = {str(r[0]): r for r in bp_chart_rows}

        brutal_speedruns_out = []
        for m_key in COOP_MISSION_KEYS:
            if m_key == "Coop_Tutorial":
                continue
            sr = bp_speed_map.get(m_key)
            cr = bp_chart_map.get(m_key)
            n_win = int(sr[1] or 0) if sr else 0
            if n_win < 10:
                continue
            brutal_speedruns_out.append({
                "key": m_key,
                "name": mission_catalog.get(m_key, {}).get("name", m_key),
                "n": n_win,
                "p05Sec": int(sr[2]) if sr and sr[2] is not None else None,
                "medSec": int(sr[3]) if sr and sr[3] is not None else None,
                "lowLossP10": int(cr[1]) if cr and cr[1] is not None else None,
                "medLoss": int(cr[2]) if cr and cr[2] is not None else None,
                "killsP95": int(cr[3]) if cr and cr[3] is not None else None,
                "killsMed": int(cr[4]) if cr and cr[4] is not None else None,
                "killsMax": int(cr[5]) if cr and cr[5] is not None else None,
            })
        brutal_speedruns_out.sort(key=lambda x: x["p05Sec"] or 999999)

        surv_rec_out = []
        tenebris_base = str(st_maps.get("Custom.Tenebris_H2P", "Survival")).strip() or "Survival"
        tenebris_label = f"{tenebris_base} (Tenebris)"
        hillside_label = mission_catalog.get("Coop_Hillside", {}).get("name") or str(
            st_maps.get("Custom.Coop_Hillside", "The Frozen Watch")
        ).strip() or "The Frozen Watch"
        for m_key, label in (("Tenebris_H2P", tenebris_label), ("Coop_Hillside", hillside_label)):
            rm = rec_by_m.get(m_key, {})
            if not rm:
                continue
            surv_rec_out.append({
                "key": m_key,
                "name": label,
                "nightsMed": rm.get("NightsSurvived", {}).get("med"),
                "nightsP95": rm.get("NightsSurvived", {}).get("p95"),
                "nightsMax": rm.get("NightsSurvived", {}).get("max"),
                "timeMed": rm.get("TimeSurvived", {}).get("med"),
                "timeP95": rm.get("TimeSurvived", {}).get("p95"),
                "timeMax": rm.get("TimeSurvived", {}).get("max"),
                "finalKillsP95": rm.get("FinalWaveKills", {}).get("p95"),
                "finalKillsMax": rm.get("FinalWaveKills", {}).get("max"),
                "beyondKillsP95": rm.get("BeyondWaveKills", {}).get("p95"),
                "beyondKillsMax": rm.get("BeyondWaveKills", {}).get("max"),
            })

        # 10. Commander Loadout & Arsenal Meta (coop_loadout_items + planet_shop_offers + item_types.json if present)
        items_lookup: dict[int, str] = {}
        items_file = STATS_API_DIR / "item_types.json"
        if items_file.is_file():
            try:
                raw_it = json.loads(items_file.read_text(encoding="utf-8"))
                rows_it = raw_it if isinstance(raw_it, list) else raw_it.get("items", [])
                for row_it in rows_it:
                    iid = row_it.get("item_type_id") or row_it.get("id")
                    nm = row_it.get("name") or row_it.get("display_name")
                    if iid is not None and nm:
                        items_lookup[int(iid)] = str(nm)
            except Exception:
                items_lookup = {}

        lo_cmd_rows = con.execute(
            """
            SELECT
                commander_id,
                COUNT(DISTINCT player_key) AS players,
                COUNT(DISTINCT CASE WHEN slot_group = 'base' THEN player_key END) AS base_players,
                COUNT(DISTINCT CASE WHEN slot_group = 'topbar' THEN player_key END) AS topbar_players,
                COUNT(CASE WHEN slot_group = 'base' THEN 1 END) AS base_slots,
                COUNT(CASE WHEN slot_group = 'topbar' THEN 1 END) AS topbar_slots
            FROM raw_coop_loadout_items
            WHERE commander_id IN (1, 2, 3, 4, 6)
            GROUP BY 1
            ORDER BY 2 DESC
            """
        ).fetchall()
        lo_top_rows = con.execute(
            """
            SELECT commander_id, slot_group, item_type_id, COUNT(DISTINCT player_key) AS eq_players
            FROM raw_coop_loadout_items
            WHERE commander_id IN (1, 2, 3, 4, 6) AND slot_group IN ('base', 'topbar')
            GROUP BY 1, 2, 3
            ORDER BY 1, 2, 4 DESC
            """
        ).fetchall()
        top_by_cmd: dict[int, dict[str, list[dict[str, Any]]]] = {}
        for cid, sg, iid, cnt in lo_top_rows:
            arr = top_by_cmd.setdefault(int(cid), {}).setdefault(str(sg), [])
            if len(arr) < 5:
                arr.append({
                    "id": int(iid),
                    "name": items_lookup.get(int(iid)),
                    "players": int(cnt),
                })

        shop_row = con.execute(
            """
            SELECT
                COUNT(*) AS offers,
                SUM(CASE WHEN purchased THEN 1 ELSE 0 END) AS bought,
                COUNT(DISTINCT item_type_id) AS distinct_items
            FROM raw_planet_shop_offers
            """
        ).fetchone()
        shop_top_rows = con.execute(
            """
            SELECT item_type_id, COUNT(*) AS offers, SUM(CASE WHEN purchased THEN 1 ELSE 0 END) AS bought
            FROM raw_planet_shop_offers
            GROUP BY 1
            HAVING COUNT(*) >= 30
            ORDER BY (1.0 * SUM(CASE WHEN purchased THEN 1 ELSE 0 END) / COUNT(*)) DESC
            LIMIT 8
            """
        ).fetchall()
        arsenal_stats_row = con.execute(
            """
            SELECT
                CAST(ROUND(MEDIAN(arsenal_upgrades_done)) AS BIGINT),
                CAST(ROUND(QUANTILE_CONT(arsenal_upgrades_done, 0.90)) AS BIGINT),
                MAX(arsenal_upgrades_done),
                CAST(ROUND(MEDIAN(best_win_streak)) AS BIGINT),
                MAX(best_win_streak)
            FROM raw_world_player_stats
            WHERE world_id = 0 AND battles_played >= 5
            """
        ).fetchone()

        loadout_meta_out = {
            "namedReady": bool(items_lookup),
            "shopBuyRatePct": _round_pct(shop_row[1] or 0, shop_row[0] or 0),
            "shopDistinctItems": int(shop_row[2] or 0),
            "arsenalMedUpgrades": int(arsenal_stats_row[0] or 0),
            "arsenalTop10Upgrades": int(arsenal_stats_row[1] or 0),
            "arsenalMaxUpgrades": int(arsenal_stats_row[2] or 0),
            "medWinStreak": int(arsenal_stats_row[3] or 0),
            "maxWinStreak": int(arsenal_stats_row[4] or 0),
            "commanders": [
                {
                    "name": CMD_BY_ID[int(r[0])]["name"],
                    "race": CMD_BY_ID[int(r[0])]["race"],
                    "avgBaseSlots": round((r[4] or 0) / max(1, r[2] or 1), 1),
                    "avgTopbarSlots": round((r[5] or 0) / max(1, r[3] or 1), 1),
                    "topBase": [
                        {**x, "equipPct": _round_pct(x["players"], r[2] or 1)}
                        for x in top_by_cmd.get(int(r[0]), {}).get("base", [])
                    ],
                    "topTopbar": [
                        {**x, "equipPct": _round_pct(x["players"], r[3] or 1)}
                        for x in top_by_cmd.get(int(r[0]), {}).get("topbar", [])
                    ],
                }
                for r in lo_cmd_rows
            ],
            "topShop": [
                {
                    "id": int(r[0]),
                    "name": items_lookup.get(int(r[0])),
                    "buyRatePct": _round_pct(r[2] or 0, r[1] or 1),
                }
                for r in shop_top_rows
            ],
        }

        # Build compact final JSON payload
        payload: dict[str, Any] = {
            "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "dataWindow": {
                "from": str(min_date)[:10] if min_date else None,
                "to": str(max_date)[:10] if max_date else None,
                "u20Since": U20_DATE,
                "u20Days": u20_days,
            },
            "pulse": {
                "u20Coop": u20_coop,
                "u20CoopSolo": u20_solo,
                "u20CoopDuo": u20_duo,
                "u20CoopPerDay": round(u20_coop / u20_days, 1),
                "u20Ranked1v1": u20_1v1,
                "u20Ratio": round(u20_coop / u20_1v1, 1) if u20_1v1 else None,
                "allTimeCoop": int(all_row[0] or 0),
                "allTimeRanked1v1": int(all_row[1] or 0),
                "allTimeCampaign": int(all_row[2] or 0),
                "allTimeVsAi": int(all_row[3] or 0),
                "allTimeCustom": int(all_row[4] or 0),
                "allTimePlayers": int(coop_player_counts[0] or 0),
                "u20Players": int(coop_player_counts[1] or 0),
                "allBattles": all_hist_battles,
                "allRows": all_hist_rows,
                "allWinRate": _round_pct(all_hist_wins, all_hist_rows),
                "brutalWinRate": diff_pulse.get("brutal", {}).get("wr"),
                "brutalRows": diff_pulse.get("brutal", {}).get("n", 0),
                "nightmareWinRate": diff_pulse.get("nightmare", {}).get("wr"),
                "nightmareRows": diff_pulse.get("nightmare", {}).get("n", 0),
                "brutalPlusBattles": bp_total_battles,
                "brutalPlusRows": bp_total_rows,
                "brutalPlusWinRate": _round_pct(bp_total_wins, bp_total_rows),
                "relicCapPct": _round_pct(relic_maxed, relic_total),
                "relicTotalRows": relic_total,
                "survivalPeakWave": surv_peak_wave,
                "survivalRuns": surv_total_runs,
                "cleanItemsVerified": {
                    "cheatFiltered": int(clean_items_row[1] or 0),
                    "cleanInstances": int(clean_items_row[0] or 0),
                    "cleanLoadouts": int(clean_items_row[2] or 0),
                    "distinctItems": int(clean_items_row[3] or 0),
                },
            },
            "difficulties": [{"key": d["key"], "label": d["label"]} for d in DIFFICULTIES],
            "commanders": commanders_out,
            "duos": {
                "commanders": ordered_cmd_names,
                "totalMatches": duo_total_matches,
                "modes": duo_modes,
                "pairs": duo_pairs_all,
            },
            "missions": missions_out,
            "unitDamage": unit_damage_out,
            "speedruns": speedruns_out,
            "brutal": {
                "battles": bp_total_battles,
                "rows": bp_total_rows,
                "wins": bp_total_wins,
                "wr": _round_pct(bp_total_wins, bp_total_rows),
                "commanders": brutal_commanders_out,
                "duos": {
                    "totalMatches": duo_bp_total_matches,
                    "matrix": duo_bp_matrix,
                },
                "missions": brutal_missions_out,
                "speedruns": brutal_speedruns_out,
            },
            "loadouts": loadout_meta_out,
            "relics": {
                "totalRows": relic_total,
                "maxLevel": 10,
                "maxedRows": relic_maxed,
                "maxedPct": _round_pct(relic_maxed, relic_total),
                "levels": relic_levels,
                "s2TotalPlayers": s2_total_players,
                "s2TotalBattles": s2_total_battles,
                "s2Difficulty": s2_difficulty,
            },
            "survival": {
                "totalRuns": surv_total_runs,
                "trackedRuns": surv_tracked_runs,
                "players": surv_total_players,
                "peakWave": surv_peak_wave,
                "medianWave": median_wave,
                "victoryWave": 10,
                "waves": waves_out,
                "lookup": lookup_out,
                "killerWaves": killer_waves,
                "records": surv_rec_out,
                "meta": surv_meta_out,
            },
            "galacticWar": {
                "season": 1,
                "asOf": str(gw_latest_date) if gw_latest_date else None,
                "sectorsTracked": gw_total_sectors,
                "totalInfluence": gw_total_inf,
                "totalBattles": gw_total_battles,
                "alliances": alliances_out,
                "territory": territory_out,
                "seasons": seasons_out,
                "hotspots": hotspots_out,
                "timeline": timeline_out,
                "bigSwings": big_swings_out,
                "hourlyPulse": hourly_pulse_out,
            },
        }
        return payload
    finally:
        con.close()


def main() -> int:
    payload = build_data()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    tmp = OUT_PATH.with_name(OUT_PATH.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(OUT_PATH)
    size_kb = OUT_PATH.stat().st_size / 1024.0
    print(
        f"wrote {OUT_PATH.name}: {size_kb:.1f} KB | "
        f"u20_coop={payload['pulse']['u20Coop']} vs u20_1v1={payload['pulse']['u20Ranked1v1']} | "
        f"commanders={len(payload['commanders'])} | missions={len(payload['missions'])} | "
        f"duos={payload['duos']['totalMatches']} | survival_tracked={payload['survival']['trackedRuns']} (peak W{payload['survival']['peakWave']})"
    )
    if size_kb >= 400.0:
        print(f"ERROR: {OUT_PATH.name} exceeded 400 KB budget ({size_kb:.1f} KB)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
