"""Build Patch-Impact Win-Rate & Pick-Rate Deltas for arrivalofthereplays.com.

Reads strictly from local DuckDB views (`stats_api/db.py`, memory_limit='1500MB', threads=4),
active public build state (`site/next/build_state.json`), and `site/next/public/d/updates.json`.
NEVER reads dev builds and outputs aggregate stats ONLY.

Compares:
  - 1v1 Ladder: 30d pre-patch window (before patch date, excluding dev builds) vs post-patch public build.
  - Co-op Brutal+: Previous public build vs active public build.
  - Launch-day guard: if the active public build has fewer than 25 1v1 matches in Parquet, computes
    impact tables for the previous completed patch and emits `pendingPatch` so `/patch` shows a live
    collection status pill until 25+ matches arrive.

Writes:
  site/next/public/d/patch_impact.json

Usage:
  python -X utf8 -I site/next/build_patch_impact.py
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
from pathlib import Path
from typing import Any

# Support running under `python -I` when duckdb lives in user site-packages.
try:
    import duckdb  # noqa: F401
except ImportError:
    _usp = site.getusersitepackages()
    if _usp and _usp not in sys.path:
        sys.path.append(_usp)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STATS_API_DIR = ROOT / "stats_api"
PUBLIC = HERE / "public"
UNITS_JSON = PUBLIC / "d" / "units.json"
UPDATES_JSON = PUBLIC / "d" / "updates.json"
OUT_PATH = PUBLIC / "d" / "patch_impact.json"
MIN_AFTER_MATCHES = 25

sys.path[:0] = [str(HERE), str(STATS_API_DIR)]
import build_state as BS  # noqa: E402
import db as stats_db     # noqa: E402

RACES = ("Grell", "Legion", "Protectorate", "Xol")
MERCS = ("Arandi", "Endari", "Free Corsairs", "Marran", "Valkaru")
CMD_MAP = {
    6: ("Prefect Aster", "Protectorate"),
    1: ("Vynthra", "Grell"),
    3: ("Galavax", "Legion"),
    4: ("Anrubic", "Xol"),
}
COOP_SIG_UNITS = frozenset({
    "Sol Invictus", "Emperor Projection", "Destroyer", "Tempest Core",
    "Nano Swarm", "Predator",
})
COOP_EXCL_UNITS = frozenset({
    "Boomer", "Extractor", "Faction Powers", "Bloomwell", "Arkanid",
    "Operating Tower Turret", "Garrison Tower Turret", "Turret Platform",
    "Light Turret", "Barracks", "Supply Platform", "Monolith",
    "Guardian Obelisk", "Cultivator Defender", "Gatling Gun",
    "World Engine Turret", "Prospector", "Gatherer", "Legion Labourer",
    "Xol Harvester", "Predator Mine", "Mine", "Dummy",
})
UNRELEASED_CMD_NAMES = frozenset({
    "Dread", "Yearl", "Koru", "Mera", "Hel", "Umbra", "Loi'kru", "I'olin",
    "Triarch I'olin", "Mondar and Torq", "Mondar & Torq", "Marv", "Handsome Jack",
    "Lilutra", "Lilutra (Hero)", "Kraegar", "Inquisitress",
})

HERO_FACTION_BY_KEY = {
    "hero-prefect-aster": "Protectorate",
    "hero-marv": "Protectorate",
    "hero-mera": "Protectorate",
    "hero-vynthra": "Grell",
    "hero-galavax": "Legion",
    "hero-kraegar": "Legion",
    "hero-inquisitress": "Legion",
    "hero-anrubic": "Xol",
    "hero-hel": "Marran",
    "hero-yearl": "Free Corsairs",
    "hero-umbra": "Endari",
    "hero-mondar-and-torq": "Valkaru",
    "hero-i-olin": "Arandi",
    "hero-loi-kru": "Cha'Kru",
}

SCAN_WORDS = (
    "uploader", "127.0.0.1", "photoshop:", "gpslatitude", "player_key",
) + tuple(w.strip().lower() for w in re.split(r"[\r\n,;]+", os.environ.get("SCAN_EXTRA_WORDS", "")) if w.strip())
STEAM_RE = re.compile(r"7656119\d{10}")
HEX40_RE = re.compile(r"\b[0-9a-fA-F]{40,}\b")


def _pct(w: float, n: float) -> float | None:
    if not n or n <= 0:
        return None
    return round(100.0 * float(w) / float(n), 1)


def _delta(after: float | None, before: float | None) -> float | None:
    if after is None or before is None:
        return None
    return round(after - before, 1)


def _load_updates() -> list[dict[str, Any]]:
    if not UPDATES_JSON.exists():
        return []
    try:
        raw = json.loads(UPDATES_JSON.read_text(encoding="utf-8"))
        ups = raw.get("updates", []) if isinstance(raw, dict) else []
        return sorted(ups, key=lambda u: str(u.get("date", "")))
    except Exception:
        return []


def _resolve_patch_info(patch_label: str, patch_iso: str, updates: list[dict[str, Any]]) -> dict[str, str]:
    """Derive canonical patch titles (e.g. Update #21 / U21, prior Update #20 / U20) dynamically."""
    lbl = str(patch_label or "").strip()
    iso = str(patch_iso or "")[:10]
    m = re.search(r"Update\s*#?(\d+)", lbl, re.I)
    num = int(m.group(1)) if m else None
    if num is None and iso and updates:
        try:
            target_dt = date.fromisoformat(iso)
            best = None
            for u in updates:
                u_iso = str(u.get("date", ""))[:10]
                if not u_iso:
                    continue
                diff = abs((date.fromisoformat(u_iso) - target_dt).days)
                if diff <= 2:
                    um = re.search(r"Update\s*#?(\d+)", str(u.get("title", "")), re.I)
                    if um and (best is None or diff < best[0]):
                        best = (diff, int(um.group(1)))
            if best is not None:
                num = best[1]
        except Exception:
            pass
    if num is not None:
        title = f"Update #{num}"
        short = f"U{num}"
        prev_n = max(1, num - 1)
        before_title = f"Update #{prev_n}"
        before_short = f"U{prev_n}"
        if not lbl and iso:
            lbl = f"Since {title} ({BS.day(iso)})"
        return {
            "title": title,
            "short": short,
            "beforeTitle": before_title,
            "beforeShort": before_short,
            "label": lbl or title,
        }
    clean = re.sub(r"^Since\s+", "", lbl, flags=re.I).strip() or (f"Patch {iso}" if iso else "Current Patch")
    short = clean.split("(")[0].strip() or "Post"
    return {
        "title": short,
        "short": short,
        "beforeTitle": "Previous patch",
        "beforeShort": "Prev",
        "label": lbl or clean,
    }


def main() -> int:
    active_build = str(BS.BUILD)
    active_old_build = str(BS.OLD_BUILD)
    active_patch_iso = str(BS.PATCH)[:10]
    active_patch_label = str(BS.PATCH_LABEL)
    updates_list = _load_updates()
    active_info = _resolve_patch_info(active_patch_label, active_patch_iso, updates_list)

    # Load public units.json for canonical unit slugs and race attribution
    pub_raw = json.loads(UNITS_JSON.read_text(encoding="utf-8"))
    pub_list = pub_raw["units"] if isinstance(pub_raw, dict) else pub_raw
    unit_by_name = {
        str(u["name"]).strip().lower().replace("\u2019", "'"): u
        for u in pub_list
        if u.get("name")
    }

    con = stats_db.connect(memory_limit="1500MB", threads=4)
    try:
        # Check how many clean 1v1 matches exist for the active public build before committing to it.
        active_after_row = con.execute(f"""
            WITH clean_m AS (
                SELECT match_key
                FROM v_pvp_1v1
                WHERE buildversion = '{active_build}'
                GROUP BY 1
                HAVING COUNT(*) = 2 AND COUNT(DISTINCT player_key) = 2
            )
            SELECT COUNT(DISTINCT cm.match_key)
            FROM clean_m cm
            JOIN v_pvp_1v1 a ON cm.match_key = a.match_key
            JOIN v_pvp_1v1 b ON a.match_key = b.match_key AND a.player_key != b.player_key
            WHERE a.faction IN ('Grell', 'Legion', 'Protectorate', 'Xol')
              AND b.faction IN ('Grell', 'Legion', 'Protectorate', 'Xol')
        """).fetchone()
        active_after_1v1_m = int(active_after_row[0] if active_after_row and active_after_row[0] else 0)

        pending_patch: dict[str, Any] | None = None
        if active_after_1v1_m < MIN_AFTER_MATCHES:
            pending_patch = {
                "title": active_info["title"],
                "short": active_info["short"],
                "build": active_build,
                "date": active_patch_iso,
                "matches": active_after_1v1_m,
                "minMatches": MIN_AFTER_MATCHES,
            }
            new_build = active_old_build
            past_entries = BS.S.get("past") if isinstance(BS.S.get("past"), list) else []
            past_hit = next(
                (p for p in reversed(past_entries) if isinstance(p, dict) and str(p.get("build", "")) == new_build),
                None,
            )
            if past_hit and past_hit.get("old_build") and past_hit.get("patch"):
                old_build = str(past_hit["old_build"])
                patch_iso = str(past_hit["patch"])[:10]
                patch_label = str(past_hit.get("patch_label") or "")
            else:
                # Derive previous completed patch start date & prior public build from DuckDB
                min_dt_row = con.execute(
                    f"SELECT MIN(played_on) FROM v_pvp_1v1 WHERE buildversion = '{new_build}'"
                ).fetchone()
                patch_iso = str(min_dt_row[0])[:10] if min_dt_row and min_dt_row[0] else active_patch_iso
                prev_b_row = con.execute(f"""
                    SELECT buildversion
                    FROM raw_matches
                    WHERE buildversion IS NOT NULL
                      AND TRY_CAST(buildversion AS BIGINT) IS NOT NULL
                      AND TRY_CAST(buildversion AS BIGINT) < TRY_CAST('{new_build}' AS BIGINT)
                    GROUP BY 1
                    HAVING COUNT(DISTINCT match_key) >= 100
                    ORDER BY TRY_CAST(buildversion AS BIGINT) DESC
                    LIMIT 1
                """).fetchone()
                old_build = str(prev_b_row[0]) if prev_b_row and prev_b_row[0] else new_build
                patch_label = ""
            comp_info = _resolve_patch_info(patch_label, patch_iso, updates_list)
        else:
            new_build = active_build
            old_build = active_old_build
            patch_iso = active_patch_iso
            comp_info = active_info

        patch_dt = date.fromisoformat(patch_iso[:10])
        pre_start = (patch_dt - timedelta(days=30)).isoformat()

        # --- 1. 1v1 Ladder Window Materialization (pre-patch 30d vs post-patch public build) ---
        con.execute(f"""
            CREATE TEMP TABLE t_patch_1v1 AS
            WITH clean_m AS (
                SELECT match_key
                FROM v_pvp_1v1
                WHERE (played_on >= DATE '{pre_start}' AND played_on < DATE '{patch_iso}')
                   OR buildversion = '{new_build}'
                GROUP BY 1
                HAVING COUNT(*) = 2 AND COUNT(DISTINCT player_key) = 2
            )
            SELECT
                a.match_key,
                a.player_key,
                CASE WHEN a.buildversion = '{new_build}' THEN 'after' ELSE 'before' END AS win,
                a.faction,
                b.faction AS opp_faction,
                a.subfaction AS merc,
                b.subfaction AS opp_merc,
                a.won
            FROM clean_m cm
            JOIN v_pvp_1v1 a ON cm.match_key = a.match_key
            JOIN v_pvp_1v1 b ON a.match_key = b.match_key AND a.player_key != b.player_key
            WHERE a.faction IN ('Grell', 'Legion', 'Protectorate', 'Xol')
              AND b.faction IN ('Grell', 'Legion', 'Protectorate', 'Xol')
        """)

        w_counts = dict(
            con.execute(
                "SELECT win, COUNT(DISTINCT match_key) FROM t_patch_1v1 GROUP BY 1"
            ).fetchall()
        )
        before_1v1_m = int(w_counts.get("before", 0))
        after_1v1_m = int(w_counts.get("after", 0))

        # 1A. Factions (pick share over all 1v1 sides; WR over non-mirror 1v1 sides)
        fac_rows = con.execute("""
            SELECT
                win,
                faction,
                COUNT(*) AS all_sides,
                SUM(CASE WHEN faction != opp_faction THEN 1 ELSE 0 END) AS nm_games,
                SUM(CASE WHEN faction != opp_faction AND won THEN 1 ELSE 0 END) AS nm_wins
            FROM t_patch_1v1
            GROUP BY 1, 2
        """).fetchall()
        fac_tot = Counter()
        fac_map: dict[tuple[str, str], tuple[int, int, int]] = {}
        for w_k, fac, all_s, nm_g, nm_w in fac_rows:
            fac_tot[w_k] += int(all_s)
            fac_map[(w_k, fac)] = (int(all_s), int(nm_g), int(nm_w))

        factions_out = []
        for fac in RACES:
            b_all, b_g, b_w = fac_map.get(("before", fac), (0, 0, 0))
            a_all, a_g, a_w = fac_map.get(("after", fac), (0, 0, 0))
            b_wr = _pct(b_w, b_g)
            a_wr = _pct(a_w, a_g)
            b_pk = _pct(b_all, fac_tot["before"])
            a_pk = _pct(a_all, fac_tot["after"])
            factions_out.append({
                "name": fac,
                "beforeWr": b_wr,
                "afterWr": a_wr,
                "deltaWr": _delta(a_wr, b_wr),
                "beforePickPct": b_pk,
                "afterPickPct": a_pk,
                "deltaPickPct": _delta(a_pk, b_pk),
                "beforeGames": b_g,
                "afterGames": a_g,
            })
        factions_out.sort(key=lambda x: -(x["deltaWr"] if x["deltaWr"] is not None else -999))

        # 1B. Mercenaries (pick share over known-merc sides; WR over non-mirror merc games)
        merc_rows = con.execute("""
            SELECT
                win,
                merc,
                COUNT(*) AS all_sides,
                SUM(CASE WHEN merc != opp_merc THEN 1 ELSE 0 END) AS nm_games,
                SUM(CASE WHEN merc != opp_merc AND won THEN 1 ELSE 0 END) AS nm_wins
            FROM t_patch_1v1
            WHERE merc IN ('Arandi', 'Endari', 'Free Corsairs', 'Marran', 'Valkaru')
            GROUP BY 1, 2
        """).fetchall()
        merc_tot = Counter()
        merc_map: dict[tuple[str, str], tuple[int, int, int]] = {}
        for w_k, m, all_s, nm_g, nm_w in merc_rows:
            merc_tot[w_k] += int(all_s)
            merc_map[(w_k, m)] = (int(all_s), int(nm_g), int(nm_w))

        mercs_out = []
        for m in MERCS:
            b_all, b_g, b_w = merc_map.get(("before", m), (0, 0, 0))
            a_all, a_g, a_w = merc_map.get(("after", m), (0, 0, 0))
            b_wr = _pct(b_w, b_g) if b_g >= 15 else None
            a_wr = _pct(a_w, a_g) if a_g >= 15 else None
            b_pk = _pct(b_all, merc_tot["before"])
            a_pk = _pct(a_all, merc_tot["after"])
            mercs_out.append({
                "name": m,
                "beforeWr": b_wr,
                "afterWr": a_wr,
                "deltaWr": _delta(a_wr, b_wr),
                "beforePickPct": b_pk,
                "afterPickPct": a_pk,
                "deltaPickPct": _delta(a_pk, b_pk),
                "beforeGames": b_g,
                "afterGames": a_g,
            })
        mercs_out.sort(key=lambda x: -(x["deltaWr"] if x["deltaWr"] is not None else -999))

        # 1C. 1v1 Units (match_chart_units pick rate & WR deltas, min sample >= 20 in each window)
        chart_side_counts = dict(
            con.execute("""
                SELECT s.win, COUNT(DISTINCT s.match_key || ':' || s.player_key)
                FROM t_patch_1v1 s
                JOIN v_match_chart_units_clean u
                  ON s.match_key = u.match_key AND s.player_key = u.player_key
                GROUP BY 1
            """).fetchall()
        )
        u1v1_rows = con.execute("""
            WITH per_side AS (
                SELECT
                    s.win,
                    s.match_key,
                    s.player_key,
                    s.won,
                    REPLACE(u.canonical_name, CHR(8217), '''') AS cname
                FROM t_patch_1v1 s
                JOIN v_match_chart_units_clean u
                  ON s.match_key = u.match_key AND s.player_key = u.player_key
                WHERE u.unit_class IN ('Troop', 'Hero')
                  AND NOT COALESCE(u.is_free_spawn, FALSE)
                  AND (COALESCE(u.created, 0) > 0 OR COALESCE(u.damage, 0) > 0)
                GROUP BY 1, 2, 3, 4, 5
            )
            SELECT
                win,
                cname,
                COUNT(*) AS games,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins
            FROM per_side
            GROUP BY 1, 2
        """).fetchall()
        u1v1_by_name: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)
        for w_k, cname, g, w in u1v1_rows:
            u1v1_by_name[str(cname)][str(w_k)] = (int(g), int(w))

        units_1v1_out = []
        b_cs = int(chart_side_counts.get("before", 0))
        a_cs = int(chart_side_counts.get("after", 0))
        for cname, wmap in u1v1_by_name.items():
            b_g, b_w = wmap.get("before", (0, 0))
            a_g, a_w = wmap.get("after", (0, 0))
            if b_g < 20 or a_g < 20:
                continue
            pub_u = unit_by_name.get(cname.lower())
            if not pub_u or pub_u.get("kind") in ("worker", "building"):
                continue
            b_wr = _pct(b_w, b_g)
            a_wr = _pct(a_w, a_g)
            b_pk = _pct(b_g, b_cs)
            a_pk = _pct(a_g, a_cs)
            units_1v1_out.append({
                "name": pub_u["name"],
                "key": pub_u["key"],
                "race": pub_u.get("race") or pub_u.get("merc") or HERO_FACTION_BY_KEY.get(pub_u["key"]) or "Neutral",
                "beforeWr": b_wr,
                "afterWr": a_wr,
                "deltaWr": _delta(a_wr, b_wr),
                "beforePickPct": b_pk,
                "afterPickPct": a_pk,
                "deltaPickPct": _delta(a_pk, b_pk),
                "beforeGames": b_g,
                "afterGames": a_g,
            })
        units_1v1_out.sort(key=lambda x: -abs(x["deltaWr"] or 0.0))

        # --- 2. Co-op Brutal+ Comparison (strictly public old_build vs public new_build) ---
        coop_cmd_rows = con.execute(f"""
            SELECT
                CASE WHEN m.buildversion = '{new_build}' THEN 'after' ELSE 'before' END AS win,
                mh.commander_id,
                COUNT(*) AS runs,
                SUM(CASE WHEN mh.won THEN 1 ELSE 0 END) AS wins
            FROM raw_matches m
            JOIN raw_match_history mh ON m.match_key = mh.match_key
            WHERE mh.mmo = TRUE
              AND m.buildversion IN ('{old_build}', '{new_build}')
              AND mh.commander_id IN (1, 3, 4, 6)
              AND (TRY_CAST(mh.game_flags AS BIGINT) & 96) != 0
            GROUP BY 1, 2
        """).fetchall()
        cmd_tot = Counter()
        cmd_grid: dict[tuple[str, int], tuple[int, int]] = {}
        for w_k, cid, runs, wins in coop_cmd_rows:
            cmd_tot[w_k] += int(runs)
            cmd_grid[(w_k, int(cid))] = (int(runs), int(wins))

        coop_cmds_out = []
        for cid, (cname, race) in CMD_MAP.items():
            b_g, b_w = cmd_grid.get(("before", cid), (0, 0))
            a_g, a_w = cmd_grid.get(("after", cid), (0, 0))
            b_wr = _pct(b_w, b_g)
            a_wr = _pct(a_w, a_g)
            b_pk = _pct(b_g, cmd_tot["before"])
            a_pk = _pct(a_g, cmd_tot["after"])
            coop_cmds_out.append({
                "name": cname,
                "race": race,
                "beforeWr": b_wr,
                "afterWr": a_wr,
                "deltaWr": _delta(a_wr, b_wr),
                "beforePickPct": b_pk,
                "afterPickPct": a_pk,
                "deltaPickPct": _delta(a_pk, b_pk),
                "beforeGames": b_g,
                "afterGames": a_g,
            })
        coop_cmds_out.sort(key=lambda x: -(x["deltaWr"] if x["deltaWr"] is not None else -999))

        # Co-op Brutal+ Units (bot=FALSE, public old_build vs new_build)
        coop_bp_match_counts = dict(
            con.execute(f"""
                WITH bp_m AS (
                    SELECT DISTINCT
                        m.match_key,
                        CASE WHEN m.buildversion = '{new_build}' THEN 'after' ELSE 'before' END AS win
                    FROM raw_matches m
                    JOIN raw_match_history mh ON m.match_key = mh.match_key
                    WHERE mh.mmo = TRUE
                      AND m.buildversion IN ('{old_build}', '{new_build}')
                      AND mh.commander_id IN (1, 3, 4, 6)
                      AND (TRY_CAST(mh.game_flags AS BIGINT) & 96) != 0
                )
                SELECT b.win, COUNT(DISTINCT u.match_key)
                FROM bp_m b
                JOIN raw_match_chart_units u ON b.match_key = u.match_key
                JOIN raw_match_chart_players p ON u.match_key = p.match_key AND u.series = p.series
                WHERE p.bot = FALSE
                GROUP BY 1
            """).fetchall()
        )

        # Unambiguous commander ownership from solo runs for tagging coopUnits
        cmd_owner_rows = con.execute("""
            WITH solo_m AS (
                SELECT match_key, ANY_VALUE(commander_id) AS cid
                FROM raw_match_history
                WHERE mmo = TRUE AND commander_id IN (1, 3, 4, 6) AND human_players = 1
                GROUP BY match_key
                HAVING COUNT(*) = 1
            )
            SELECT
                COALESCE(a.canonical_name, TRIM(REPLACE(u.unit, CHR(160), ' '))) AS cname,
                COUNT(*) AS cnt,
                SUM(CASE WHEN m.cid = 6 THEN 1 ELSE 0 END) AS c6,
                SUM(CASE WHEN m.cid = 1 THEN 1 ELSE 0 END) AS c1,
                SUM(CASE WHEN m.cid = 3 THEN 1 ELSE 0 END) AS c3,
                SUM(CASE WHEN m.cid = 4 THEN 1 ELSE 0 END) AS c4
            FROM raw_match_chart_units u
            JOIN raw_match_chart_players p ON u.match_key = p.match_key AND u.series = p.series
            JOIN solo_m m ON u.match_key = m.match_key
            LEFT JOIN dim_unit_aliases a ON LOWER(TRIM(REPLACE(u.unit, CHR(160), ' '))) = a.raw_name_lower
            WHERE p.bot = FALSE AND u.unit IS NOT NULL AND TRIM(REPLACE(u.unit, CHR(160), ' ')) != ''
            GROUP BY 1
            HAVING COUNT(*) >= 30
        """).fetchall()
        unit_cmd_owner: dict[str, str | None] = {}
        for cname, cnt, c6, c1, c3, c4 in cmd_owner_rows:
            shares = [(c6, "Prefect Aster"), (c1, "Vynthra"), (c3, "Galavax"), (c4, "Anrubic")]
            top_c, top_nm = max(shares, key=lambda x: x[0])
            unit_cmd_owner[str(cname).strip()] = top_nm if (cnt > 0 and top_c / cnt >= 0.80) else None

        coop_u_rows = con.execute(f"""
            WITH bp_m AS (
                SELECT
                    m.match_key,
                    CASE WHEN m.buildversion = '{new_build}' THEN 'after' ELSE 'before' END AS win,
                    BOOL_OR(mh.won) AS won
                FROM raw_matches m
                JOIN raw_match_history mh ON m.match_key = mh.match_key
                WHERE mh.mmo = TRUE
                  AND m.buildversion IN ('{old_build}', '{new_build}')
                  AND mh.commander_id IN (1, 3, 4, 6)
                  AND (TRY_CAST(mh.game_flags AS BIGINT) & 96) != 0
                GROUP BY 1, 2
            ),
            per_mu AS (
                SELECT
                    b.win,
                    b.match_key,
                    b.won,
                    COALESCE(a.canonical_name, TRIM(REPLACE(u.unit, CHR(160), ' '))) AS cname,
                    ANY_VALUE(du.unit_class) AS uclass
                FROM raw_match_chart_units u
                JOIN raw_match_chart_players p ON u.match_key = p.match_key AND u.series = p.series
                JOIN bp_m b ON u.match_key = b.match_key
                LEFT JOIN dim_unit_aliases a ON LOWER(TRIM(REPLACE(u.unit, CHR(160), ' '))) = a.raw_name_lower
                LEFT JOIN dim_units du ON a.blueprint_id_24 = du.blueprint_id_24 AND a.blueprint_id_24 != ''
                WHERE p.bot = FALSE
                  AND u.unit IS NOT NULL
                  AND TRIM(REPLACE(u.unit, CHR(160), ' ')) != ''
                  AND (COALESCE(u.damage, 0) > 0 OR COALESCE(u.created, 0) > 0)
                GROUP BY 1, 2, 3, 4
            )
            SELECT
                win,
                cname,
                ANY_VALUE(uclass) AS uclass,
                COUNT(*) AS matches,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins
            FROM per_mu
            GROUP BY 1, 2
        """).fetchall()

        cu_by_name: dict[str, dict[str, tuple[int, int]]] = defaultdict(dict)
        cu_class: dict[str, str | None] = {}
        for w_k, cname, uclass, m_cnt, wins in coop_u_rows:
            nm = str(cname).strip()
            cu_by_name[nm][str(w_k)] = (int(m_cnt), int(wins))
            if uclass:
                cu_class[nm] = str(uclass)

        b_cm = int(coop_bp_match_counts.get("before", 0))
        a_cm = int(coop_bp_match_counts.get("after", 0))
        coop_units_out = []
        for nm, wmap in cu_by_name.items():
            if not nm or nm in COOP_EXCL_UNITS or nm in UNRELEASED_CMD_NAMES:
                continue
            if any(bad in nm.lower() for bad in ("mine", "dummy", "turret", "placeholder", "test", "debug", "unknown", "node", "barrel", "pod")):
                continue
            if cu_class.get(nm) not in ("Troop", "Hero") and nm not in COOP_SIG_UNITS:
                continue
            b_g, b_w = wmap.get("before", (0, 0))
            a_g, a_w = wmap.get("after", (0, 0))
            if b_g < 50 or a_g < 50:
                continue
            b_wr = _pct(b_w, b_g)
            a_wr = _pct(a_w, a_g)
            b_pk = _pct(b_g, b_cm)
            a_pk = _pct(a_g, a_cm)
            row: dict[str, Any] = {
                "name": nm,
                "beforeWr": b_wr,
                "afterWr": a_wr,
                "deltaWr": _delta(a_wr, b_wr),
                "beforePickPct": b_pk,
                "afterPickPct": a_pk,
                "deltaPickPct": _delta(a_pk, b_pk),
                "beforeGames": b_g,
                "afterGames": a_g,
            }
            if unit_cmd_owner.get(nm):
                row["cmd"] = unit_cmd_owner[nm]
            coop_units_out.append(row)
        coop_units_out.sort(key=lambda x: -abs(x["deltaWr"] or 0.0))
    finally:
        con.close()

    comp_short = comp_info["short"]
    prev_short = comp_info["beforeShort"]
    payload: dict[str, Any] = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "patch": {
            "title": comp_info["title"],
            "short": comp_short,
            "beforeTitle": comp_info["beforeTitle"],
            "beforeShort": prev_short,
            "label": comp_info["label"],
            "date": patch_iso,
            "oldBuild": old_build,
            "newBuild": new_build,
        },
        "windows": {
            "pvp1v1": {
                "beforeLabel": f"Pre-{comp_short} ({pre_start} to {patch_iso})",
                "afterLabel": f"{comp_short} (Build {new_build})",
                "beforeShort": f"Pre-{comp_short}",
                "afterShort": comp_short,
                "beforeMatches": before_1v1_m,
                "afterMatches": after_1v1_m,
            },
            "coopBrutalPlus": {
                "beforeLabel": f"{prev_short} (Build {old_build})",
                "afterLabel": f"{comp_short} (Build {new_build})",
                "beforeShort": prev_short,
                "afterShort": comp_short,
                "beforeMatches": b_cm,
                "afterMatches": a_cm,
            },
        },
        "factions": factions_out,
        "mercs": mercs_out,
        "units1v1": units_1v1_out,
        "coopCommanders": coop_cmds_out,
        "coopUnits": coop_units_out,
    }
    if pending_patch is not None:
        payload["pendingPatch"] = pending_patch

    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    low = text.lower()
    for w in SCAN_WORDS:
        if w in low:
            raise SystemExit(f"PRIVACY FAIL in patch_impact.json: blocked word {w!r}")
    if STEAM_RE.search(text) or HEX40_RE.search(text):
        raise SystemExit("PRIVACY FAIL in patch_impact.json: SteamID or 40+ hex detected")

    raw_bytes = text.encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_name(OUT_PATH.name + ".tmp")
    tmp.write_bytes(raw_bytes)
    os.replace(tmp, OUT_PATH)

    pend_note = (
        f" | pending={pending_patch['short']}({pending_patch['matches']}/{pending_patch['minMatches']})"
        if pending_patch is not None
        else ""
    )
    print(
        f"wrote {OUT_PATH.name} ({prev_short}->{comp_short}{pend_note}): {len(raw_bytes)/1024:.1f} KB raw / {len(gz_bytes)/1024:.1f} KB gzip | "
        f"1v1({before_1v1_m} vs {after_1v1_m}) units={len(units_1v1_out)} | "
        f"coopBP({b_cm} vs {a_cm}) cmds={len(coop_cmds_out)} units={len(coop_units_out)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
