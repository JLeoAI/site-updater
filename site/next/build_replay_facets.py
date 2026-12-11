"""Build Compact Replay Facets (Mercs, Units, Cast/VOD flag, Duration) for arrivalofthereplays.com.

Reads strictly from local public build caches:
  - `site/public/games.json` (or `site/live/dist/games.json` fallback)
  - `site/next/cache/replays.json.gz` (parsed replay spawn/merc cache built by `build_data.py`)
  - `site/next/public/d/casts.json` (cast/VOD replay links)
  - `site/next/public/d/units.json` (canonical site unit slugs)

Zero SteamIDs, zero 40+ hex hashes, zero local paths, zero player PII.

Writes:
  site/next/public/d/replay_facets.json

Usage:
  python -X utf8 -I site/next/build_replay_facets.py
"""
from __future__ import annotations

import gzip
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PUBLIC = HERE / "public"
GAMES_CANDIDATES = (
    ROOT / "site" / "public" / "games.json",
    ROOT / "site" / "live" / "dist" / "games.json",
)
REPLAY_CACHE = HERE / "cache" / "replays.json.gz"
CASTS_JSON = PUBLIC / "d" / "casts.json"
UNITS_JSON = PUBLIC / "d" / "units.json"
OUT_PATH = PUBLIC / "d" / "replay_facets.json"

sys.path[:0] = [str(HERE)]
import build_data as BD  # noqa: E402

MERC_NAMES = ["Arandi", "Cha'Kru", "Endari", "Free Corsairs", "Marran", "Valkaru"]
MERC_IDX = {m: i for i, m in enumerate(MERC_NAMES)}

SCAN_WORDS = (
    "uploader", "127.0.0.1", "photoshop:", "gpslatitude", "player_key",
) + tuple(w.strip().lower() for w in re.split(r"[\r\n,;]+", os.environ.get("SCAN_EXTRA_WORDS", "")) if w.strip())
STEAM_RE = re.compile(r"7656119\d{10}")
HEX40_RE = re.compile(r"\b[0-9a-fA-F]{40,}\b")


def _load_games() -> dict[str, dict[str, Any]]:
    for cand in GAMES_CANDIDATES:
        if cand.is_file():
            raw = json.loads(cand.read_text(encoding="utf-8"))
            rows = raw.get("games") if isinstance(raw, dict) else raw
            if isinstance(rows, list):
                return {str(g["gid"]): g for g in rows if isinstance(g, dict) and g.get("gid")}
    return {}


def _load_cast_gids() -> set[str]:
    out: set[str] = set()
    if CASTS_JSON.is_file():
        raw = json.loads(CASTS_JSON.read_text(encoding="utf-8"))
        for c in (raw.get("casts") or []) if isinstance(raw, dict) else []:
            gid = c.get("gid")
            if gid:
                out.add(str(gid))
    return out


def main() -> int:
    games_map = _load_games()
    cast_gids = _load_cast_gids()

    # Load canonical combat unit & hero slugs from public/d/units.json
    pub_raw = json.loads(UNITS_JSON.read_text(encoding="utf-8"))
    pub_list = pub_raw["units"] if isinstance(pub_raw, dict) else pub_raw
    valid_slugs = {
        u["key"]
        for u in pub_list
        if u.get("kind") in ("unit", "hero")
    }

    F = BD.Files()
    combat_classes = (BD.ARMY | set(BD.HEROES)) - set(BD.SUMMONS) - set(BD.WORKERS) - set(BD.SCOUTS)

    # Load parsed replay cache
    if not REPLAY_CACHE.is_file():
        raise SystemExit(f"Missing replay cache: {REPLAY_CACHE}")
    with gzip.open(REPLAY_CACHE, "rt", encoding="utf-8") as fh:
        rc = json.load(fh)

    # First pass: collect core army units per side (top 3 combat units by spend, >= 300 total spend)
    # so filtering by a unit returns games where that unit actually mattered, while keeping JSON ultra-compact.
    raw_facets: dict[str, tuple[list[int], set[str], int, int]] = {}
    unit_freq: dict[str, int] = {}

    gids = sorted(set(games_map.keys()) | set(rc.keys()))
    for gid in gids:
        g_meta = games_map.get(gid)
        # Only emit games that are in public games.json (when games.json exists)
        if games_map and g_meta is None:
            continue
        entry = rc.get(gid)
        r = entry.get("r") if isinstance(entry, dict) else None
        mercs_set: set[int] = set()
        units_set: set[str] = set()
        dur = int(round(float((g_meta or {}).get("len") or 0)))

        if isinstance(r, dict):
            if not dur and r.get("len"):
                dur = int(round(float(r["len"])))
            for s in r.get("sides") or []:
                m_nm = s.get("merc")
                if not m_nm:
                    for cls in (s.get("spawn") or {}):
                        _, mm = F.race(cls)
                        if mm in MERC_IDX:
                            mercs_set.add(MERC_IDX[mm])
                elif m_nm in MERC_IDX:
                    mercs_set.add(MERC_IDX[m_nm])

                sp = s.get("spawn") or {}
                side_spend: list[tuple[float, str]] = []
                for cls, cnt in sp.items():
                    if cls not in combat_classes or cls in BD.HEROES or (cnt or 0) <= 0:
                        continue
                    ukey = F.key(cls)
                    if ukey not in valid_slugs:
                        continue
                    u_info = F.units.get(cls) or {}
                    ex_info = F.exact.get(cls) or {}
                    batch = max(1, int(ex_info.get("batch") or u_info.get("qty") or 1))
                    unit_cost = (float(u_info.get("hexite") or 0) + float(u_info.get("flux") or 0)) / batch
                    spend = unit_cost * int(cnt)
                    if spend >= 250 or int(cnt) >= 3:
                        side_spend.append((spend, ukey))
                side_spend.sort(reverse=True)
                for _, ukey in side_spend[:3]:
                    units_set.add(ukey)

        for ukey in units_set:
            unit_freq[ukey] = unit_freq.get(ukey, 0) + 1
        has_cast = 1 if gid in cast_gids else 0
        raw_facets[gid] = (sorted(mercs_set), units_set, has_cast, dur)

    # Sort unit vocabulary by descending frequency so top units get single-digit indices (0..9)
    units_list = sorted(unit_freq.keys(), key=lambda u: (-unit_freq[u], u))
    unit_idx = {u: i for i, u in enumerate(units_list)}

    by_game: dict[str, dict[str, Any]] = {}
    for gid in sorted(raw_facets.keys(), reverse=True):
        m_idxs, u_set, has_cast, dur = raw_facets[gid]
        by_game[gid] = {
            "m": m_idxs,
            "u": sorted(unit_idx[u] for u in u_set),
            "c": has_cast,
            "d": dur,
        }

    payload = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mercs": MERC_NAMES,
        "units": units_list,
        "byGame": by_game,
    }

    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    low = text.lower()
    for w in SCAN_WORDS:
        if w in low:
            raise SystemExit(f"PRIVACY FAIL in replay_facets.json: blocked word {w!r}")
    if STEAM_RE.search(text) or HEX40_RE.search(text):
        raise SystemExit("PRIVACY FAIL in replay_facets.json: SteamID or 40+ hex detected")

    raw_bytes = text.encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_name(OUT_PATH.name + ".tmp")
    tmp.write_bytes(raw_bytes)
    os.replace(tmp, OUT_PATH)

    print(
        f"wrote {OUT_PATH.name}: {len(raw_bytes)/1024:.1f} KB raw / {len(gz_bytes)/1024:.1f} KB gzip | "
        f"games={len(by_game)} | mercs={len(MERC_NAMES)} | units={len(units_list)} | casts={sum(v['c'] for v in by_game.values())}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
