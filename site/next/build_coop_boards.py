"""Build compact public Galactic War, Pledge, Faction Damage & Survival player leaderboards.

Fetches top ranked players politely from https://playzerospace.com/api/rankings
and writes compact public JSON to:
  - site/next/public/d/coop_boards.json     (Season 1 live default GW Top 200 + Pledge Top 100 + All-Stars + Faction Damage + Survival — <=145 KB raw / <=40 KB gzip)
  - site/next/public/d/coop_boards_s0.json  (Season 0 archives: Main Galaxy Jun–Oct 2 + Galaxy 2 Jun–Aug 4, lazy-loaded — <=145 KB raw / <=40 KB gzip)

Upstream season mapping (internal only — never written to public JSON):
  - `w0`      -> Season 1 (Current, live since 2 Oct)
  - `current` -> Season 0 · Main Galaxy (Jun – Oct 2 archive)
  - `w2`      -> Season 0 · Galaxy 2 (Jun – Aug 4 overflow archive)

Strict Privacy & Safety Firewall:
  - NEVER writes SteamIDs (7656119...), player_key hashes, local paths, or presigned S3 URLs
    (PortraitURL / BorderURL / LeagueMedalURL).
  - Atomic .tmp swap; preserves the previous good JSON file if the upstream API is unreachable.
  - Self-verifies zero SteamIDs, zero 40+ hex hashes, zero S3 URLs, and zero scan.py matches.

Usage:
  python3 -X utf8 -I site/next/build_coop_boards.py
"""

from __future__ import annotations

import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OUT_PATH = HERE / "public" / "d" / "coop_boards.json"
OUT_S0_PATH = HERE / "public" / "d" / "coop_boards_s0.json"
API_BASE = "https://playzerospace.com/api/rankings"
HEADERS = {"User-Agent": "ArrivalOfTheReplays-bot/1.0", "Accept": "application/json"}
REQUEST_DELAY_SEC = 0.25
REQUEST_TIMEOUT_SEC = 15

# 6 core Galactic War boards:
#   - Season 1 (Current, live since 2 Oct): Top 200 (4 pages), DEFAULT active board.
#   - Season 0 · Main Galaxy (Jun – Oct 2 archive): Top 100 (2 pages), lazy-loaded archive.
#   - Season 0 · Galaxy 2 (Jun – Aug 4 overflow archive): Top 100 (2 pages), lazy-loaded archive.
GW_BOARDS: list[dict[str, Any]] = [
    {
        "key": "victories",
        "apiBoard": "Ldr_Coop_Victories",
        "label": "Victories",
        "shortLabel": "Victories",
        "scoreLabel": "Victories",
        "pagesS1": 4,
        "pagesArchive": 2,
        "core": True,
    },
    {
        "key": "influence",
        "apiBoard": "Ldr_Coop_InfluenceEarned",
        "label": "Occupation",
        "shortLabel": "Occupation",
        "scoreLabel": "Occupation",
        "pagesS1": 4,
        "pagesArchive": 2,
        "core": True,
    },
    {
        "key": "planets",
        "apiBoard": "Ldr_Coop_PlanetsConquered",
        "label": "Planets Conquered",
        "shortLabel": "Planets Conquered",
        "scoreLabel": "Planets",
        "pagesS1": 4,
        "pagesArchive": 2,
        "core": True,
    },
    {
        "key": "streak",
        "apiBoard": "Ldr_Coop_DailyStreak",
        "label": "Daily Streak",
        "shortLabel": "Daily Streak",
        "scoreLabel": "Days",
        "pagesS1": 4,
        "pagesArchive": 2,
        "core": True,
    },
    {
        "key": "donations",
        "apiBoard": "Ldr_Coop_DonationsToStructures",
        "label": "Structure Donations",
        "shortLabel": "Donations",
        "scoreLabel": "Donated",
        "pagesS1": 4,
        "pagesArchive": 2,
        "core": False,
    },
    {
        "key": "building",
        "apiBoard": "Ldr_Coop_InfluenceSpentBuilding",
        "label": "Building Influence",
        "shortLabel": "Building",
        "scoreLabel": "Influence Spent",
        "pagesS1": 4,
        "pagesArchive": 2,
        "core": False,
    },
]

# 5 Galactic War Pledge & Squad boards (Top 100 each = 2 pages).
# Fetch `current` for all 5, plus `w2` when non-empty.
PLEDGE_BOARDS: list[dict[str, Any]] = [
    {
        "key": "most_pledges",
        "apiBoard": "Ldr_Coop_MostPledges",
        "label": "Most Pledged To",
        "shortLabel": "Most Pledged To",
        "scoreLabel": "Pledges",
        "pages": 2,
    },
    {
        "key": "pledge_victories",
        "apiBoard": "Ldr_Coop_PledgeVictories",
        "label": "Pledge Victories",
        "shortLabel": "Pledge Victories",
        "scoreLabel": "Victories",
        "pages": 2,
    },
    {
        "key": "pledge_influence",
        "apiBoard": "Ldr_Coop_PledgeInfluence",
        "label": "Pledge Influence",
        "shortLabel": "Pledge Influence",
        "scoreLabel": "Influence",
        "pages": 2,
    },
    {
        "key": "pledge_donations",
        "apiBoard": "Ldr_Coop_PledgeDonations",
        "label": "Pledge Donations",
        "shortLabel": "Pledge Donations",
        "scoreLabel": "Donated",
        "pages": 2,
    },
    {
        "key": "pledge_builds",
        "apiBoard": "Ldr_Coop_PledgeBuilds",
        "label": "Pledge Building",
        "shortLabel": "Pledge Building",
        "scoreLabel": "Built",
        "pages": 2,
    },
]

# 7 Faction Total Damage Hall-of-Fame boards (season=current, Top 100 each = 2 pages).
FACTION_DAMAGE_BOARDS: list[dict[str, Any]] = [
    {
        "key": "prot_dmg",
        "apiBoard": "Ldr_ProtTotalDamage",
        "label": "Protectorate",
        "shortLabel": "Protectorate",
        "scoreLabel": "Total Damage",
        "faction": "Protectorate",
        "pages": 2,
    },
    {
        "key": "grell_dmg",
        "apiBoard": "Ldr_GrellTotalDamage",
        "label": "Grell",
        "shortLabel": "Grell",
        "scoreLabel": "Total Damage",
        "faction": "Grell",
        "pages": 2,
    },
    {
        "key": "legion_dmg",
        "apiBoard": "Ldr_LegionTotalDamage",
        "label": "Legion",
        "shortLabel": "Legion",
        "scoreLabel": "Total Damage",
        "faction": "Legion",
        "pages": 2,
    },
    {
        "key": "marran_dmg",
        "apiBoard": "Ldr_MarranTotalDamage",
        "label": "Marran",
        "shortLabel": "Marran",
        "scoreLabel": "Total Damage",
        "faction": "Marran",
        "pages": 2,
    },
    {
        "key": "valk_dmg",
        "apiBoard": "Ldr_ValkTotalDamage",
        "label": "Valkaru",
        "shortLabel": "Valkaru",
        "scoreLabel": "Total Damage",
        "faction": "Valkaru",
        "pages": 2,
    },
    {
        "key": "chakru_dmg",
        "apiBoard": "Ldr_ChakruTotalDamage",
        "label": "Cha'Kru",
        "shortLabel": "Cha'Kru",
        "scoreLabel": "Total Damage",
        "faction": "Cha'Kru",
        "pages": 2,
    },
    {
        "key": "dread_dmg",
        "apiBoard": "Ldr_DreadTotalDamage",
        "label": "Dread Raiders",
        "shortLabel": "Dread Raiders",
        "scoreLabel": "Total Damage",
        "faction": "Dread Raiders",
        "pages": 2,
    },
]

SURVIVAL_BOARD: dict[str, Any] = {
    "key": "survival",
    "apiBoard": "Ldr_MMR_Survival",
    "label": "Survival Ranked MMR",
    "scoreLabel": "MMR",
    "pages": 2,
}

STEAM_RE = re.compile(r"7656119\d{10}")
HEX40_RE = re.compile(r"\b[0-9a-fA-F]{40,}\b")
S3_RE = re.compile(r"amazonaws\.com|X-Amz-Signature|PortraitURL|LeagueMedalURL|BorderURL", re.I)
RANKED_RE = re.compile(r"([\d,]+)\s+ranked", re.I)
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

# Mirror scan.py's public-safety word list so a random player handle can never trip publish_live.py.
SCAN_WORDS = (
    "uploader", "127.0.0.1", "photoshop:", "gpslatitude", "player_key",
) + tuple(w.strip().lower() for w in re.split(r"[\r\n,;]+", os.environ.get("SCAN_EXTRA_WORDS", "")) if w.strip())


def _clean_name(raw: Any) -> str:
    name = CTRL_RE.sub("", str(raw or "")).strip()
    if not name:
        return "Player"
    if len(name) > 64:
        name = name[:64].rstrip()
    low = name.lower()
    if STEAM_RE.search(name) or HEX40_RE.search(name) or S3_RE.search(name) or any(w in low for w in SCAN_WORDS):
        return "Player"
    return name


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


def _fetch_page(api_board: str, season: str, page: int) -> dict[str, Any]:
    url = f"{API_BASE}?board={api_board}&season={season}&page={page}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict) or not data.get("Success"):
        raise RuntimeError(f"API error on {api_board} ({season}) p{page}: {data.get('Message') if isinstance(data, dict) else 'bad payload'}")
    return data


def _fetch_board(
    spec: dict[str, Any],
    season: str,
    max_pages: int,
    is_survival: bool = False,
) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
    """Fetch pages 1..N for a board & season. Returns (public_board_dict, in_memory_id_rows).
    in_memory_id_rows carries temporary SteamID keys strictly for in-RAM All-Stars matching
    and is NEVER serialized."""
    rows_public: list[dict[str, Any]] = []
    id_rows: list[tuple[str, dict[str, Any]]] = []
    total_ranked = 0
    seen_pos: set[int] = set()

    for page in range(1, max_pages + 1):
        payload = _fetch_page(spec["apiBoard"], season, page)
        if page == 1:
            total_ranked = _parse_total_ranked(payload)
        raw_rows = payload.get("Rows") or []
        for item in raw_rows:
            pos = int(item.get("Position") or 0)
            if pos <= 0 or pos in seen_pos:
                continue
            seen_pos.add(pos)
            name = _clean_name(item.get("Name"))
            ephemeral_id = str(item.get("SteamID") or "").strip() or f"name:{name.lower()}"
            if is_survival:
                mmr = int(item.get("MMR") or item.get("Score") or 0)
                wins = int(item.get("Wins") or 0)
                losses = int(item.get("Losses") or 0)
                games = wins + losses
                wr = round(100.0 * wins / games, 1) if games > 0 else float(item.get("WinRate") or 0)
                row = {
                    "rank": pos,
                    "name": name,
                    "mmr": mmr,
                    "league": str(item.get("LeagueTitle") or "").strip(),
                    "wins": wins,
                    "losses": losses,
                    "wr": wr,
                    "faction": str(item.get("TopFaction") or "").strip(),
                }
            else:
                score_raw = item.get("Score")
                try:
                    score_num: int | float = int(score_raw) if float(score_raw).is_integer() else round(float(score_raw), 2)
                except (TypeError, ValueError):
                    score_num = 0
                score_text = str(item.get("ScoreText") or f"{score_num:,}").strip()
                row = {
                    "r": pos,
                    "n": name,
                    "s": score_num,
                    "t": score_text,
                }
            rows_public.append(row)
            id_rows.append((ephemeral_id, row))

        page_count = int(payload.get("PageCount") or 1)
        if page >= page_count or not raw_rows:
            break
        time.sleep(REQUEST_DELAY_SEC)

    board_obj: dict[str, Any] = {
        "key": spec["key"],
        "label": spec["label"],
        "scoreLabel": spec["scoreLabel"],
        "totalRanked": total_ranked,
        "rows": rows_public,
    }
    if "shortLabel" in spec:
        board_obj["shortLabel"] = spec["shortLabel"]
    if "faction" in spec:
        board_obj["faction"] = spec["faction"]
    return board_obj, id_rows


def _build_all_stars(core_id_maps: dict[str, list[tuple[str, dict[str, Any]]]], pool_size: int = 200) -> list[dict[str, Any]]:
    """Compute Top 15 Galactic War Multi-Board Legends across the 4 core boards
    (Victories, Influence, Planets, Daily Streak). Uses ephemeral SteamIDs in memory only."""
    core_keys = ("victories", "influence", "planets", "streak")
    by_player: dict[str, dict[str, Any]] = {}

    for bkey in core_keys:
        for pid, row in core_id_maps.get(bkey, []):
            rec = by_player.setdefault(pid, {"name": row["n"], "ranks": {}})
            if rec["name"] == "Player" and row["n"] != "Player":
                rec["name"] = row["n"]
            rec["ranks"][bkey] = {"r": row["r"], "s": row["s"], "t": row["t"]}

    scored: list[dict[str, Any]] = []
    base = pool_size + 1
    for rec in by_player.values():
        ranks = rec["ranks"]
        bcount = len(ranks)
        if bcount < 2:
            continue
        pts = 0.0
        rank_vals = []
        for bkey in core_keys:
            if bkey in ranks:
                r = int(ranks[bkey]["r"])
                rank_vals.append(r)
                pts += max(1, base - r) + (160.0 / (r + 3.0))
        pts += (bcount - 1) * 45.0
        avg_rank = round(sum(rank_vals) / len(rank_vals), 1)
        best_rank = min(rank_vals)
        scored.append(
            {
                "name": rec["name"],
                "boards": bcount,
                "avgRank": avg_rank,
                "bestRank": best_rank,
                "points": round(pts, 1),
                "ranks": ranks,
            }
        )

    scored.sort(key=lambda x: (-x["points"], -x["boards"], x["avgRank"], x["bestRank"], x["name"].lower()))
    return [{"rank": idx, **item} for idx, item in enumerate(scored[:15], start=1)]


def _verify_clean(serialized: str, label: str) -> None:
    if STEAM_RE.search(serialized):
        raise ValueError(f"PRIVACY FAIL ({label}): SteamID pattern detected")
    if HEX40_RE.search(serialized):
        raise ValueError(f"PRIVACY FAIL ({label}): 40+ hex hash detected")
    if S3_RE.search(serialized):
        raise ValueError(f"PRIVACY FAIL ({label}): S3/presigned URL field detected")
    low = serialized.lower()
    for w in SCAN_WORDS:
        if w in low:
            raise ValueError(f"PRIVACY FAIL ({label}): scan.py blocked word {w!r} detected")


def _load_existing(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_atomic(path: Path, payload: dict[str, Any]) -> tuple[float, float]:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    _verify_clean(text, path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    raw_bytes = text.encode("utf-8")
    raw_kb = len(raw_bytes) / 1024.0
    gz_kb = len(gzip.compress(raw_bytes, compresslevel=9)) / 1024.0
    return raw_kb, gz_kb


def _fallback_board(existing: dict[str, Any] | None, field: str, key: str) -> dict[str, Any] | None:
    if not existing or not isinstance(existing.get(field), list):
        return None
    return next((b for b in existing[field] if isinstance(b, dict) and b.get("key") == key), None)


def _find_prev_archive(existing_s0: dict[str, Any] | None, existing_main: dict[str, Any] | None, archive_id: str) -> dict[str, Any] | None:
    if isinstance(existing_s0, dict):
        arch = (existing_s0.get("archives") or {}).get(archive_id)
        if isinstance(arch, dict):
            return arch
        if str(existing_s0.get("season") or "") == archive_id:
            return existing_s0
    if isinstance(existing_main, dict) and str(existing_main.get("season") or "") == archive_id:
        return existing_main
    return None


def main() -> int:
    existing_main = _load_existing(OUT_PATH)
    existing_s0 = _load_existing(OUT_S0_PATH)

    prev_s1_doc = existing_main if isinstance(existing_main, dict) and str(existing_main.get("season") or "") == "s1" else None
    prev_s0_main = _find_prev_archive(existing_s0, existing_main, "s0_main")
    prev_s0_g2 = _find_prev_archive(existing_s0, existing_main, "s0_g2")

    gw_s1_out: list[dict[str, Any]] = []
    gw_s0_main_out: list[dict[str, Any]] = []
    gw_s0_g2_out: list[dict[str, Any]] = []
    core_id_s1: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    core_id_s0_main: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    core_id_s0_g2: dict[str, list[tuple[str, dict[str, Any]]]] = {}

    pledge_s1_out: list[dict[str, Any]] = []
    pledge_s0_main_out: list[dict[str, Any]] = []
    pledge_s0_g2_out: list[dict[str, Any]] = []

    faction_dmg_out: list[dict[str, Any]] = []
    failed: list[str] = []
    attempted = 0

    # 1. 6 Core Galactic War boards across all 3 seasons:
    #    - Season 1 (Current, live since 2 Oct): upstream param `w0`, Top 200 (4 pages)
    #    - Season 0 · Main Galaxy (Jun – Oct 2): upstream param `current`, Top 100 (2 pages)
    #    - Season 0 · Galaxy 2 (Jun – Aug 4): upstream param `w2`, Top 100 (2 pages)
    for spec in GW_BOARDS:
        # Season 1 (Current)
        attempted += 1
        try:
            b_s1, id_s1 = _fetch_board(spec, "w0", int(spec["pagesS1"]), is_survival=False)
            gw_s1_out.append(b_s1)
            if spec.get("core"):
                core_id_s1[spec["key"]] = id_s1
            time.sleep(REQUEST_DELAY_SEC)
        except Exception as exc:
            failed.append(f"s1:{spec['key']}: {exc}")
            prev = _fallback_board(prev_s1_doc, "gw", spec["key"])
            if prev:
                gw_s1_out.append(prev)

        # Season 0 · Main Galaxy
        attempted += 1
        try:
            b_m, id_m = _fetch_board(spec, "current", int(spec["pagesArchive"]), is_survival=False)
            gw_s0_main_out.append(b_m)
            if spec.get("core"):
                core_id_s0_main[spec["key"]] = id_m
            time.sleep(REQUEST_DELAY_SEC)
        except Exception as exc:
            failed.append(f"s0_main:{spec['key']}: {exc}")
            prev = _fallback_board(prev_s0_main, "gw", spec["key"])
            if prev:
                gw_s0_main_out.append(prev)

        # Season 0 · Galaxy 2
        attempted += 1
        try:
            b_g2, id_g2 = _fetch_board(spec, "w2", int(spec["pagesArchive"]), is_survival=False)
            gw_s0_g2_out.append(b_g2)
            if spec.get("core"):
                core_id_s0_g2[spec["key"]] = id_g2
            time.sleep(REQUEST_DELAY_SEC)
        except Exception as exc:
            failed.append(f"s0_g2:{spec['key']}: {exc}")
            prev = _fallback_board(prev_s0_g2, "gw", spec["key"])
            if prev:
                gw_s0_g2_out.append(prev)

    # 2. 5 Pledge & Squad boards across Season 1 (w0), Season 0 Main (current), and Season 0 Galaxy 2 (w2)
    for spec in PLEDGE_BOARDS:
        attempted += 1
        try:
            b_p1, _ = _fetch_board(spec, "w0", int(spec["pages"]), is_survival=False)
            pledge_s1_out.append(b_p1)
            time.sleep(REQUEST_DELAY_SEC)
        except Exception as exc:
            failed.append(f"pledge_s1:{spec['key']}: {exc}")
            prev = _fallback_board(prev_s1_doc, "pledge", spec["key"])
            if prev:
                pledge_s1_out.append(prev)

        attempted += 1
        try:
            b_pm, _ = _fetch_board(spec, "current", int(spec["pages"]), is_survival=False)
            pledge_s0_main_out.append(b_pm)
            time.sleep(REQUEST_DELAY_SEC)
        except Exception as exc:
            failed.append(f"pledge_s0_main:{spec['key']}: {exc}")
            prev = _fallback_board(prev_s0_main, "pledge", spec["key"])
            if prev:
                pledge_s0_main_out.append(prev)

        attempted += 1
        s1_pledge_ref = next((b for b in pledge_s1_out if b.get("key") == spec["key"]), None)
        try:
            b_pg2, _ = _fetch_board(spec, "w2", int(spec["pages"]), is_survival=False)
            # Skip when upstream `w2` aliases the live Season 1 (`w0`) board byte-for-byte
            # so live Season 1 standings never masquerade as Season 0 Galaxy 2 archive data.
            is_shared_live_s1 = (
                s1_pledge_ref is not None
                and b_pg2.get("totalRanked") == s1_pledge_ref.get("totalRanked")
                and b_pg2.get("rows") == s1_pledge_ref.get("rows")
            )
            if b_pg2.get("rows") and not is_shared_live_s1:
                pledge_s0_g2_out.append(b_pg2)
            time.sleep(REQUEST_DELAY_SEC)
        except Exception as exc:
            failed.append(f"pledge_s0_g2:{spec['key']}: {exc}")
            prev = _fallback_board(prev_s0_g2, "pledge", spec["key"])
            is_prev_dup = (
                prev is not None
                and s1_pledge_ref is not None
                and prev.get("totalRanked") == s1_pledge_ref.get("totalRanked")
                and prev.get("rows") == s1_pledge_ref.get("rows")
            )
            if prev and prev.get("rows") and not is_prev_dup:
                pledge_s0_g2_out.append(prev)

    # 3. 7 Faction Total Damage Hall-of-Fame boards (season=current, Top 100 each)
    for spec in FACTION_DAMAGE_BOARDS:
        attempted += 1
        try:
            b_fd, _ = _fetch_board(spec, "current", int(spec["pages"]), is_survival=False)
            faction_dmg_out.append(b_fd)
            time.sleep(REQUEST_DELAY_SEC)
        except Exception as exc:
            failed.append(f"fd:{spec['key']}: {exc}")
            prev = _fallback_board(existing_main, "factionDamage", spec["key"])
            if prev:
                faction_dmg_out.append(prev)

    # 4. Survival Ranked MMR (season=current, Top 100)
    attempted += 1
    survival_out: dict[str, Any] | None = None
    try:
        survival_out, _ = _fetch_board(SURVIVAL_BOARD, "current", int(SURVIVAL_BOARD["pages"]), is_survival=True)
    except Exception as exc:
        failed.append(f"survival: {exc}")
        if existing_main and isinstance(existing_main.get("survival"), dict):
            survival_out = existing_main["survival"]

    # If the upstream API was completely unreachable, preserve existing good files untouched.
    if len(failed) >= attempted:
        if existing_main is not None:
            print(f"API unreachable ({len(failed)} calls failed); keeping existing {OUT_PATH.name}")
            return 0
        print("API unreachable and no existing file:", "; ".join(failed[:6]), file=sys.stderr)
        return 1

    # Compute All-Stars separately for Season 1, Season 0 Main Galaxy, and Season 0 Galaxy 2.
    if len(core_id_s1) == 4:
        all_stars_s1 = _build_all_stars(core_id_s1, pool_size=200)
    elif prev_s1_doc and isinstance(prev_s1_doc.get("allStars"), list):
        all_stars_s1 = prev_s1_doc["allStars"]
    else:
        all_stars_s1 = _build_all_stars(core_id_s1, pool_size=200)

    if len(core_id_s0_main) == 4:
        all_stars_s0_main = _build_all_stars(core_id_s0_main, pool_size=100)
    elif prev_s0_main and isinstance(prev_s0_main.get("allStars"), list):
        all_stars_s0_main = prev_s0_main["allStars"]
    else:
        all_stars_s0_main = _build_all_stars(core_id_s0_main, pool_size=100)

    if len(core_id_s0_g2) == 4:
        all_stars_s0_g2 = _build_all_stars(core_id_s0_g2, pool_size=100)
    elif prev_s0_g2 and isinstance(prev_s0_g2.get("allStars"), list):
        all_stars_s0_g2 = prev_s0_g2["allStars"]
    else:
        all_stars_s0_g2 = _build_all_stars(core_id_s0_g2, pool_size=100)

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    seasons_meta = {
        "default": "s1",
        "list": [
            {
                "id": "s1",
                "label": "Season 1 (Current)",
                "shortLabel": "Season 1 (Current)",
                "statusLine": "Season 1 · Live (since 2 Oct)",
                "span": "Oct 2 – Live",
                "live": True,
                "file": "coop_boards",
            },
            {
                "id": "s0_main",
                "label": "Season 0 · Main Galaxy",
                "shortLabel": "Season 0 · Main Galaxy",
                "statusLine": "Season 0 Archive · Main Galaxy (Jun–Oct 2)",
                "span": "Jun – Oct 2",
                "live": False,
                "file": "coop_boards_s0",
            },
            {
                "id": "s0_g2",
                "label": "Season 0 · Galaxy 2",
                "shortLabel": "Season 0 · Galaxy 2",
                "statusLine": "Season 0 Archive · Galaxy 2 (Jun–Aug 4)",
                "span": "Jun – Aug 4",
                "live": False,
                "file": "coop_boards_s0",
            },
        ],
    }

    main_payload = {
        "updated": now_iso,
        "season": "s1",
        "seasonLabel": "Season 1 (Current)",
        "season1Live": True,
        "seasons": seasons_meta,
        "gw": gw_s1_out,
        "allStars": all_stars_s1,
        "pledge": pledge_s1_out,
        "factionDamage": faction_dmg_out,
        "survival": survival_out,
    }
    s0_payload = {
        "updated": now_iso,
        "archives": {
            "s0_main": {
                "label": "Season 0 · Main Galaxy",
                "statusLine": "Season 0 Archive · Main Galaxy (Jun–Oct 2)",
                "span": "Jun – Oct 2",
                "gw": gw_s0_main_out,
                "allStars": all_stars_s0_main,
                "pledge": pledge_s0_main_out,
            },
            "s0_g2": {
                "label": "Season 0 · Galaxy 2",
                "statusLine": "Season 0 Archive · Galaxy 2 (Jun–Aug 4)",
                "span": "Jun – Aug 4",
                "gw": gw_s0_g2_out,
                "allStars": all_stars_s0_g2,
                "pledge": pledge_s0_g2_out,
            },
        },
    }

    main_raw, main_gz = _write_atomic(OUT_PATH, main_payload)
    s0_raw, s0_gz = _write_atomic(OUT_S0_PATH, s0_payload)

    s1_sum = ", ".join(f"{b['key']}={len(b['rows'])}/{b['totalRanked']}" for b in gw_s1_out)
    s0m_sum = ", ".join(f"{b['key']}={len(b['rows'])}/{b['totalRanked']}" for b in gw_s0_main_out)
    s0g_sum = ", ".join(f"{b['key']}={len(b['rows'])}/{b['totalRanked']}" for b in gw_s0_g2_out)
    pl1_sum = ", ".join(f"{b['key']}={len(b['rows'])}" for b in pledge_s1_out)
    fd_sum = f"{len(faction_dmg_out)} boards"
    surv_n = len((survival_out or {}).get("rows") or [])
    print(
        f"wrote {OUT_PATH.name}: {main_raw:.1f} KB raw / {main_gz:.1f} KB gzip | "
        f"s1({s1_sum}) | allStars={len(all_stars_s1)} | pledge_s1({pl1_sum}) | "
        f"factionDamage({fd_sum}) | survival={surv_n}"
    )
    print(
        f"wrote {OUT_S0_PATH.name}: {s0_raw:.1f} KB raw / {s0_gz:.1f} KB gzip | "
        f"s0_main({s0m_sum}, pledge={len(pledge_s0_main_out)}) | "
        f"s0_g2({s0g_sum}, pledge={len(pledge_s0_g2_out)})"
    )
    if main_raw > 145.0 or main_gz > 40.0:
        print(
            f"WARNING: {OUT_PATH.name} ({main_raw:.1f} KB raw / {main_gz:.1f} KB gzip) exceeded 145 KB raw / 40 KB gzip budget!",
            file=sys.stderr,
        )
    if s0_raw > 145.0 or s0_gz > 40.0:
        print(
            f"WARNING: {OUT_S0_PATH.name} ({s0_raw:.1f} KB raw / {s0_gz:.1f} KB gzip) exceeded 145 KB raw / 40 KB gzip budget!",
            file=sys.stderr,
        )
    if failed:
        print("partial fallback:", "; ".join(failed[:8]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
