"""Build Player Head-to-Head, Rivals, Streaks, Per-Faction Ladders & Daily Movers for arrivalofthereplays.com.

Lane B Public Named ONLY:
  - Reads strictly from `matches.db` (`games`, `faction_ladder`, `ladder`, `ladder_daily`, `live_last`, `activity`)
    and `site/next/public/d/tournaments.json`.
  - NEVER touches `stats_api/parquet` or anonymous `player_key` hashes.
  - Applies the exact player privacy filter/masking from `build_data.py` (`HIDE` + `meta.json["hidden"]` FNV-1a).
  - ZERO SteamIDs, ZERO 40+ hex hashes, ZERO local paths.

Writes:
  site/next/public/d/h2h.json

Usage:
  python -X utf8 -I site/next/build_h2h.py
"""
from __future__ import annotations

import gzip
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PUBLIC = HERE / "public"
META_JSON = PUBLIC / "d" / "meta.json"
TOURNAMENTS_JSON = PUBLIC / "d" / "tournaments.json"
OUT_PATH = PUBLIC / "d" / "h2h.json"

sys.path[:0] = [str(HERE)]
import build_data as BD  # noqa: E402

RACES = ("Grell", "Protectorate", "Legion", "Xol")

STEAM_RE = re.compile(r"7656119\d{10}")
HEX40_RE = re.compile(r"\b[0-9a-fA-F]{40,}\b")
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
    hashes = {_fnv1a_32(n) for n in BD.HIDE}
    try:
        meta = json.loads(META_JSON.read_text(encoding="utf-8"))
        hashes.update(meta.get("hidden") or [])
    except Exception:
        pass
    return hashes


def _is_hidden(raw: Any, hidden: set[str]) -> bool:
    s = CTRL_RE.sub("", str(raw or "")).strip()
    if not s:
        return True
    if s in BD.HIDE or s == BD.HIDDEN or _fnv1a_32(s) in hidden:
        return True
    low = s.lower()
    if STEAM_RE.search(s) or HEX40_RE.search(s) or any(w in low for w in SCAN_WORDS):
        return True
    return False


def _clean_ladder_name(raw: Any, hidden: set[str]) -> str:
    s = CTRL_RE.sub("", str(raw or "")).strip()
    if not s:
        return "Player"
    if len(s) > 64:
        s = s[:64].rstrip()
    if _is_hidden(s, hidden):
        return BD.HIDDEN
    return s


def _norm_map(raw: Any) -> str:
    m = str(raw or "").strip()
    return BD.SHOWN.get(m, m) or "Unknown"


def main() -> int:
    hidden = _load_hidden_hashes()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    con = sqlite3.connect(f"file:{BD.DB}?mode=ro", uri=True, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row

    # 1. Per-Faction Ladders (Top 50 per faction) + player factionRanks + peakMmr
    faction_ladders: dict[str, list[dict[str, Any]]] = {r: [] for r in RACES}
    faction_ranks: dict[str, dict[str, int]] = defaultdict(dict)
    peak_mmr: dict[str, int] = {}
    canonical_name: dict[str, str] = {}  # lower -> display name

    def _reg_name(nm: str) -> str:
        lo = nm.lower()
        if lo not in canonical_name:
            canonical_name[lo] = nm
        return canonical_name[lo]

    def _bump_mmr(nm: str, val: Any) -> None:
        if val is None:
            return
        try:
            iv = int(val)
        except (TypeError, ValueError):
            return
        if iv > 0:
            cur = peak_mmr.get(nm, 0)
            if iv > cur:
                peak_mmr[nm] = iv

    for r in con.execute(
        "SELECT faction, pos, name, mmr, wins, losses FROM faction_ladder ORDER BY faction, pos ASC"
    ):
        fac = str(r["faction"] or "").strip()
        if fac not in faction_ladders:
            continue
        pos = int(r["pos"] or 0)
        mmr = int(r["mmr"] or 0)
        w = int(r["wins"] or 0)
        l = int(r["losses"] or 0)
        g = w + l
        disp = _clean_ladder_name(r["name"], hidden)
        if len(faction_ladders[fac]) < 50:
            faction_ladders[fac].append({
                "rank": pos,
                "name": disp,
                "mmr": mmr,
                "games": g,
                "wr": round(100.0 * w / g, 1) if g > 0 else None,
            })
        if disp != BD.HIDDEN and not _is_hidden(r["name"], hidden):
            cn = _reg_name(disp)
            if fac not in faction_ranks[cn] or pos < faction_ranks[cn][fac]:
                faction_ranks[cn][fac] = pos
            _bump_mmr(cn, mmr)

    # Peak MMR across ladder, ladder_daily, live_last, activity
    for sql in (
        "SELECT name, MAX(mmr) AS m FROM ladder WHERE name IS NOT NULL GROUP BY name",
        "SELECT name, MAX(mmr) AS m FROM ladder_daily WHERE name IS NOT NULL GROUP BY name",
        "SELECT name, MAX(mmr) AS m FROM live_last WHERE name IS NOT NULL GROUP BY name",
        "SELECT name, MAX(mmr) AS m FROM activity WHERE name IS NOT NULL GROUP BY name",
    ):
        for r in con.execute(sql):
            if _is_hidden(r["name"], hidden):
                continue
            cn = _reg_name(CTRL_RE.sub("", str(r["name"])).strip())
            _bump_mmr(cn, r["m"])

    # 2. Load 1v1 Ladder Games (ordered chronologically ascending for last10 & streak)
    raw_games = con.execute(
        """
        SELECT gid, played, map, length_s, p1_name, p1_fac, p2_name, p2_fac, p1_won
        FROM games
        WHERE p1_name IS NOT NULL AND p2_name IS NOT NULL AND p1_name != p2_name
        ORDER BY played ASC, gid ASC
        """
    ).fetchall()

    # Track per-player results, pair tallies, map tallies
    player_results: dict[str, list[str]] = defaultdict(list)  # name -> ["W","L",...]
    # Canonical pair key (a, b) with a.lower() < b.lower()
    pair_acc: dict[tuple[str, str], dict[str, Any]] = {}
    player_vs: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))

    def _get_pair(n1: str, n2: str) -> tuple[dict[str, Any], bool]:
        if n1.lower() <= n2.lower():
            key = (n1, n2)
            swapped = False
        else:
            key = (n2, n1)
            swapped = True
        rec = pair_acc.get(key)
        if rec is None:
            rec = {
                "p1": key[0],
                "p2": key[1],
                "w1": 0,
                "w2": 0,
                "tourneyW1": 0,
                "tourneyW2": 0,
                "maps": defaultdict(lambda: [0, 0]),
                "lastPlayed": "",
            }
            pair_acc[key] = rec
        return rec, swapped

    total_ladder_games = 0
    for g in raw_games:
        if (g["length_s"] or 0) < BD.MIN_LEN:
            continue
        if g["p1_fac"] not in BD.RACES or g["p2_fac"] not in BD.RACES:
            continue
        if _is_hidden(g["p1_name"], hidden) or _is_hidden(g["p2_name"], hidden):
            continue
        n1 = _reg_name(CTRL_RE.sub("", str(g["p1_name"])).strip())
        n2 = _reg_name(CTRL_RE.sub("", str(g["p2_name"])).strip())
        if n1 == n2:
            continue

        total_ladder_games += 1
        p1_won = bool(g["p1_won"])
        player_results[n1].append("W" if p1_won else "L")
        player_results[n2].append("L" if p1_won else "W")

        player_vs[n1][n2][0 if p1_won else 1] += 1
        player_vs[n2][n1][1 if p1_won else 0] += 1

        rec, swapped = _get_pair(n1, n2)
        p1_is_winner = (not p1_won) if swapped else p1_won
        if p1_is_winner:
            rec["w1"] += 1
        else:
            rec["w2"] += 1
        mp = _norm_map(g["map"])
        rec["maps"][mp][0 if p1_is_winner else 1] += 1
        day = str(g["played"] or "")[:10]
        if day > rec["lastPlayed"]:
            rec["lastPlayed"] = day

    # 3. Merge Wardii Cup / Tournament Series from public/d/tournaments.json
    tourney_series_count = 0
    if TOURNAMENTS_JSON.is_file():
        tdata = json.loads(TOURNAMENTS_JSON.read_text(encoding="utf-8"))
        for ev in tdata.get("events") or []:
            ev_date = str(ev.get("date") or "")[:10]
            for m in ev.get("matches") or []:
                if m.get("walkover"):
                    continue
                winner = m.get("winner")
                if winner not in (1, 2):
                    continue
                p1_raw = (m.get("p1") or {}).get("name")
                p2_raw = (m.get("p2") or {}).get("name")
                if _is_hidden(p1_raw, hidden) or _is_hidden(p2_raw, hidden):
                    continue
                n1 = _reg_name(CTRL_RE.sub("", str(p1_raw)).strip())
                n2 = _reg_name(CTRL_RE.sub("", str(p2_raw)).strip())
                if n1 == n2:
                    continue
                tourney_series_count += 1
                rec, swapped = _get_pair(n1, n2)
                p1_won_s = (winner == 2) if swapped else (winner == 1)
                if p1_won_s:
                    rec["tourneyW1"] += 1
                else:
                    rec["tourneyW2"] += 1
                if ev_date > rec["lastPlayed"]:
                    rec["lastPlayed"] = ev_date

    # Filter pairs: >= 2 named ladder games OR >= 1 tournament series
    pairs_out: list[dict[str, Any]] = []
    for rec in pair_acc.values():
        lad_n = rec["w1"] + rec["w2"]
        trn_n = rec["tourneyW1"] + rec["tourneyW2"]
        if lad_n < 2 and trn_n < 1:
            continue
        pairs_out.append({
            "p1": rec["p1"],
            "p2": rec["p2"],
            "w1": rec["w1"],
            "w2": rec["w2"],
            "tourneyW1": rec["tourneyW1"],
            "tourneyW2": rec["tourneyW2"],
            "maps": {k: v for k, v in sorted(rec["maps"].items())},
            "lastPlayed": rec["lastPlayed"] or None,
        })
    pairs_out.sort(key=lambda x: (-(x["w1"] + x["w2"] + x["tourneyW1"] + x["tourneyW2"]), -(x["tourneyW1"] + x["tourneyW2"]), x["p1"].lower()))

    # 4. Build per-player Rivals, Streaks, Last10, PeakMMR, FactionRanks
    rivals_out: dict[str, dict[str, Any]] = {}
    all_named = sorted(set(player_results.keys()) | set(faction_ranks.keys()), key=lambda s: s.lower())
    for nm in all_named:
        res = player_results.get(nm, [])
        fr = faction_ranks.get(nm, {})
        if not res and not fr:
            continue
        last10 = res[-10:]
        if res:
            st_type = res[-1]
            st_len = 0
            for ch in reversed(res):
                if ch == st_type:
                    st_len += 1
                else:
                    break
            streak = {"type": st_type, "len": st_len}
        else:
            streak = None

        # Nemesis (most net losses vs an opponent, >= 2 games and l > w)
        # Victim (most net wins vs an opponent, >= 2 games and w > l)
        vs_map = player_vs.get(nm, {})
        nem_cands = [
            (opp, wl[0], wl[1])
            for opp, wl in vs_map.items()
            if (wl[0] + wl[1]) >= 2 and wl[1] > wl[0]
        ]
        nem_cands.sort(key=lambda x: (-(x[2] - x[1]), -x[2], x[0].lower()))
        nemesis = {"vs": nem_cands[0][0], "w": nem_cands[0][1], "l": nem_cands[0][2]} if nem_cands else None

        vic_cands = [
            (opp, wl[0], wl[1])
            for opp, wl in vs_map.items()
            if (wl[0] + wl[1]) >= 2 and wl[0] > wl[1]
        ]
        vic_cands.sort(key=lambda x: (-(x[1] - x[2]), -x[1], x[0].lower()))
        victim = {"vs": vic_cands[0][0], "w": vic_cands[0][1], "l": vic_cands[0][2]} if vic_cands else None

        rivals_out[nm] = {
            "last10": last10,
            "streak": streak,
            "peakMmr": peak_mmr.get(nm),
            "nemesis": nemesis,
            "victim": victim,
            "factionRanks": dict(sorted(fr.items())),
        }

    # 5. Daily Movers from `activity` (last 14 days relative to MAX(at))
    max_at_row = con.execute("SELECT MAX(at) AS m FROM activity").fetchone()
    max_at_str = str(max_at_row["m"]) if max_at_row and max_at_row["m"] else None
    movers_by_player: dict[str, dict[str, Any]] = {}
    if max_at_str:
        try:
            max_dt = datetime.fromisoformat(max_at_str.replace("Z", "+00:00"))
        except ValueError:
            max_dt = datetime.now(timezone.utc)
        cutoff = (max_dt - timedelta(days=14)).isoformat()
        act_rows = con.execute(
            """
            SELECT at, name, fac, league, pos, mmr, mmr_delta, wins_d, losses_d
            FROM activity
            WHERE at >= ? AND name IS NOT NULL
            ORDER BY at ASC
            """,
            (cutoff,),
        ).fetchall()
        for ar in act_rows:
            if _is_hidden(ar["name"], hidden):
                continue
            cn = _reg_name(CTRL_RE.sub("", str(ar["name"])).strip())
            wd = int(ar["wins_d"] or 0)
            ld = int(ar["losses_d"] or 0)
            md = int(ar["mmr_delta"] or 0)
            rec = movers_by_player.get(cn)
            if rec is None:
                rec = {
                    "name": cn,
                    "fac": str(ar["fac"] or ""),
                    "league": str(ar["league"] or ""),
                    "pos": int(ar["pos"] or 0),
                    "mmr": int(ar["mmr"] or 0),
                    "delta": 0,
                    "wins": 0,
                    "losses": 0,
                    "games": 0,
                    "lastAt": "",
                }
                movers_by_player[cn] = rec
            rec["fac"] = str(ar["fac"] or rec["fac"])
            rec["league"] = str(ar["league"] or rec["league"])
            rec["pos"] = int(ar["pos"] or rec["pos"])
            rec["mmr"] = int(ar["mmr"] or rec["mmr"])
            rec["delta"] += md
            rec["wins"] += max(0, wd)
            rec["losses"] += max(0, ld)
            rec["games"] += max(0, wd) + max(0, ld)
            rec["lastAt"] = str(ar["at"] or "")[:19]

    con.close()

    active_movers = [v for v in movers_by_player.values() if v["games"] > 0]
    climbers = sorted([v for v in active_movers if v["delta"] > 0], key=lambda x: (-x["delta"], -x["games"]))[:10]
    sliders = sorted([v for v in active_movers if v["delta"] < 0], key=lambda x: (x["delta"], -x["games"]))[:10]
    grinders = sorted(active_movers, key=lambda x: (-x["games"], -x["delta"]))[:10]

    daily_movers = {
        "asOf": max_at_str,
        "windowDays": 14,
        "activePlayers": len(active_movers),
        "climbers": climbers,
        "sliders": sliders,
        "grinders": grinders,
    }

    payload = {
        "updated": now_iso,
        "summary": {
            "players": len(rivals_out),
            "pairs": len(pairs_out),
            "ladderGames": total_ladder_games,
            "tourneySeries": tourney_series_count,
        },
        "rivals": rivals_out,
        "pairs": pairs_out,
        "factionLadders": faction_ladders,
        "dailyMovers": daily_movers,
    }

    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    low = text.lower()
    for w in SCAN_WORDS:
        if w in low:
            raise SystemExit(f"PRIVACY FAIL in h2h.json: blocked word {w!r}")
    if STEAM_RE.search(text) or HEX40_RE.search(text):
        raise SystemExit("PRIVACY FAIL in h2h.json: SteamID or 40+ hex detected")

    raw_bytes = text.encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_name(OUT_PATH.name + ".tmp")
    tmp.write_bytes(raw_bytes)
    os.replace(tmp, OUT_PATH)

    print(
        f"wrote {OUT_PATH.name}: {len(raw_bytes)/1024:.1f} KB raw / {len(gz_bytes)/1024:.1f} KB gzip | "
        f"rivals={len(rivals_out)} | pairs={len(pairs_out)} | tourneySeries={tourney_series_count} | "
        f"movers(active={len(active_movers)}, climbers={len(climbers)}, sliders={len(sliders)})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
