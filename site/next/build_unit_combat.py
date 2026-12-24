"""Build real 1v1 ladder unit combat stats and kill-pair counters for arrivalofthereplays.com.

Writes site/next/public/d/unit_combat.json (strictly public Versus units from units.json only).
Sources:
  1. stats_api/parquet/match_chart_units/*.parquet joined with matches/*.parquet (1v1 matchmade ladder games)
     + optional unit_stats/*.parquet if synced locally.
  2. stats_api/parquet/unit_kill_totals/*.parquet (if synced locally) OR parsed 1v1 ladder replays
     (replays/events/*.jsonl.gz + replays/vet/*.jsonl.gz, cached incrementally in
     analysis/cache/unit_kill_pairs_v1.json.gz).

Usage:
  python -I site/next/build_unit_combat.py
"""
from __future__ import annotations

import gzip
import json
import os
import re
import site
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

# Allow duckdb/pyarrow from user site-packages even when invoked with `python -I` (daily.py)
_usp = site.getusersitepackages()
if _usp and _usp not in sys.path:
    sys.path.append(_usp)

ROOT = Path(__file__).resolve().parents[2]
NEXT = Path(__file__).resolve().parent
OUT_PATH = NEXT / "public" / "d" / "unit_combat.json"
UNITS_JSON = NEXT / "public" / "d" / "units.json"
PARQUET_DIR = ROOT / "stats_api" / "parquet"
ALIASES_PARQUET = ROOT / "stats_api" / "dim_unit_aliases.parquet"
ALIASES_I18N = ROOT / "aliases_i18n.json"
EVENTS_DIR = ROOT / "replays" / "events"
VET_DIR = ROOT / "replays" / "vet"
MATCHES_DB = ROOT / "matches.db"
CACHE_PATH = ROOT / "analysis" / "cache" / "unit_kill_pairs_v1.json.gz"

CACHE_VERSION = 2
MIN_GAMES_COMBAT = 30
MIN_PAIR_KILLS = 3
BANNED = re.compile(r"7656119\d{10}|[A-Za-z]:[/\\]+Users", re.I)

# Heroes/units that split into paired actors or have alternate canonical names in DuckDB aliases/charts
EXTRA_NAME_TO_KEY = {
    "mondar": "hero-mondar-and-torq",
    "torq": "hero-mondar-and-torq",
    "mondar & torq": "hero-mondar-and-torq",
    "mondar and torq": "hero-mondar-and-torq",
    "triarch i'olin": "hero-i-olin",
    "triarch i\u2019olin": "hero-i-olin",
    "i'olin": "hero-i-olin",
    "i\u2019olin": "hero-i-olin",
    "hel (hero)": "hero-hel",
    "endari drake": "wyrm",
    "endari-drache": "wyrm",
    "cha\u2019kru ghost crab": "ghost-crab",
}

MERC_BY_CODE = {5: "Marran", 6: "Free Corsairs", 7: "Valkaru", 8: "Cha'Kru", 9: "Arandi", 10: "Endari"}
RACES = ("Grell", "Legion", "Protectorate", "Xol")


def load_public_units():
    """Load strictly public Versus units from site/next/public/d/units.json."""
    raw = json.loads(UNITS_JSON.read_text(encoding="utf-8"))
    units = raw["units"] if isinstance(raw, dict) else raw
    by_key = {}
    name_to_key = dict(EXTRA_NAME_TO_KEY)
    for u in units:
        k = u["key"]
        by_key[k] = u
        name_to_key[u["name"].strip().lower()] = k
        name_to_key[k.strip().lower()] = k
    return by_key, name_to_key


def unit_cost(u: dict) -> float | None:
    c = u.get("cost")
    if not c:
        return None
    tot = (c.get("hexite", 0) or 0) + (c.get("flux", 0) or 0)
    per = c.get("per", 1) or 1
    return tot / per if tot > 0 else None


def _norm_name(s: str) -> str:
    return str(s).strip().lower().replace("\u2019", "'")


def build_alias_map(name_to_key: dict[str, str]) -> dict[str, str]:
    """Map raw/localized unit names strictly onto public unit keys."""
    out = dict(name_to_key)
    for k, v in list(out.items()):
        nk = _norm_name(k)
        if nk not in out:
            out[nk] = v

    # 1. aliases_i18n.json
    if ALIASES_I18N.exists():
        try:
            i18n = json.loads(ALIASES_I18N.read_text(encoding="utf-8"))
            for raw, canon in i18n.items():
                ck = out.get(_norm_name(canon))
                if ck:
                    raw_l = str(raw).strip().lower()
                    out[raw_l] = ck
                    out[_norm_name(raw_l)] = ck
        except Exception:
            pass

    # 2. matchup.py ALIAS
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from matchup import ALIAS as M_ALIAS  # type: ignore

        for raw, canon in M_ALIAS.items():
            ck = out.get(_norm_name(canon))
            if ck:
                raw_l = str(raw).strip().lower()
                out[raw_l] = ck
                out[_norm_name(raw_l)] = ck
    except Exception:
        pass

    # 3. dim_unit_aliases.parquet
    if ALIASES_PARQUET.exists():
        try:
            import duckdb

            con = duckdb.connect()
            p = str(ALIASES_PARQUET).replace("\\", "/")
            for raw_l, canon in con.execute(
                f"SELECT raw_name_lower, canonical_name FROM read_parquet('{p}')"
            ).fetchall():
                if not raw_l or not canon:
                    continue
                ck = out.get(_norm_name(canon))
                if ck:
                    rl = str(raw_l).strip().lower()
                    out[rl] = ck
                    out[_norm_name(rl)] = ck
            con.close()
        except Exception:
            pass

    return out


def load_combat_from_parquet(by_key: dict[str, dict], alias_map: dict[str, str]):
    """Aggregate real 1v1 matchmade ladder combat stats from match_chart_units + matches."""
    u_dir = PARQUET_DIR / "match_chart_units"
    m_dir = PARQUET_DIR / "matches"
    if not u_dir.is_dir() or not m_dir.is_dir():
        return {}, {"matches": 0, "from": None, "to": None, "hasHeal": False, "hasAbility": False}

    import duckdb

    con = duckdb.connect()
    con.execute("SET memory_limit='1500MB'; SET threads=4;")
    u_glob = str(u_dir / "*.parquet").replace("\\", "/")
    m_glob = str(m_dir / "*.parquet").replace("\\", "/")

    # Register alias map in DuckDB so aggregation happens directly at canonical public unit_key level
    # (critical for Mondar + Torq which emit two actor rows per match side!)
    con.execute("CREATE TEMP TABLE alias_pub (raw_l VARCHAR, unit_key VARCHAR)")
    con.executemany("INSERT INTO alias_pub VALUES (?, ?)", list(alias_map.items()))

    meta_row = con.execute(
        f"""
        WITH m1v1 AS (
            SELECT match_key, played_on
            FROM read_parquet('{m_glob}', union_by_name=true)
            WHERE numberofrealplayers = 2
              AND coalesce(numberofaiplayers, 0) = 0
              AND coalesce(ismatchmadegame, false) = true
              AND coalesce(iscustomgame, false) = false
              AND coalesce(ismmogame, false) = false
              AND coalesce(iscampaigngame, false) = false
              AND coalesce(isvsai, false) = false
        )
        SELECT count(DISTINCT u.match_key), min(m.played_on), max(m.played_on)
        FROM read_parquet('{u_glob}', union_by_name=true) u
        JOIN m1v1 m USING (match_key)
        WHERE u.unit IS NOT NULL
        """
    ).fetchone()

    # Aggregate per (match_key, series, unit_key) first so split actors (Mondar+Torq) combine into 1 side record
    rows = con.execute(
        f"""
        WITH m1v1 AS (
            SELECT match_key
            FROM read_parquet('{m_glob}', union_by_name=true)
            WHERE numberofrealplayers = 2
              AND coalesce(numberofaiplayers, 0) = 0
              AND coalesce(ismatchmadegame, false) = true
              AND coalesce(iscustomgame, false) = false
              AND coalesce(ismmogame, false) = false
              AND coalesce(iscampaigngame, false) = false
              AND coalesce(isvsai, false) = false
        ),
        per_side AS (
            SELECT
                u.match_key,
                u.series,
                a.unit_key,
                sum(coalesce(u.damage, 0.0)) AS damage,
                sum(coalesce(u.absorbed, 0.0)) AS absorbed,
                sum(coalesce(u.kills, 0)) AS kills,
                max(coalesce(u.created, 0)) AS created_max,
                sum(coalesce(u.created, 0)) AS created_sum,
                sum(coalesce(u.lost, 0)) AS lost
            FROM read_parquet('{u_glob}', union_by_name=true) u
            JOIN m1v1 USING (match_key)
            JOIN alias_pub a ON lower(trim(u.unit)) = a.raw_l
            WHERE u.unit IS NOT NULL
            GROUP BY 1, 2, 3
        )
        SELECT
            unit_key,
            count(*) AS sides,
            count(DISTINCT match_key) AS games,
            sum(damage) AS dmg,
            sum(absorbed) AS absorbed,
            sum(kills) AS kills,
            sum(CASE WHEN unit_key = 'hero-mondar-and-torq' THEN created_max ELSE created_sum END) AS created,
            sum(lost) AS lost
        FROM per_side
        GROUP BY 1
        """
    ).fetchall()

    # Optional future-proof check for unit_stats parquet (ability_damage / healed)
    extra_stats: dict[str, dict] = {}
    has_heal = False
    has_ability = False
    us_dir = PARQUET_DIR / "unit_stats"
    if us_dir.is_dir() and list(us_dir.glob("*.parquet")):
        try:
            us_glob = str(us_dir / "*.parquet").replace("\\", "/")
            cols = {
                c[0].lower(): c[0]
                for c in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{us_glob}', union_by_name=true)").fetchall()
            }
            unit_col = cols.get("unit") or cols.get("unit_name") or cols.get("name")
            heal_col = cols.get("healed") or cols.get("healing")
            ab_col = cols.get("ability_damage") or cols.get("abilitydamage")
            if unit_col and (heal_col or ab_col):
                sel_h = f"sum(coalesce({heal_col}, 0.0))" if heal_col else "0.0"
                sel_a = f"sum(coalesce({ab_col}, 0.0))" if ab_col else "0.0"
                for uk, hv, av in con.execute(
                    f"""
                    SELECT a.unit_key, {sel_h}, {sel_a}
                    FROM read_parquet('{us_glob}', union_by_name=true) s
                    JOIN alias_pub a ON lower(trim(s.{unit_col})) = a.raw_l
                    GROUP BY 1
                    """
                ).fetchall():
                    if hv > 0:
                        has_heal = True
                    if av > 0:
                        has_ability = True
                    extra_stats[uk] = {"healed": float(hv), "abilityDamage": float(av)}
        except Exception:
            pass

    con.close()

    combat = {}
    for uk, sides, games, dmg, absorbed, kills, created, lost in rows:
        if uk not in by_key or games < MIN_GAMES_COMBAT or created <= 0:
            continue
        u = by_key[uk]
        kind = u.get("kind", "unit")
        cost = unit_cost(u)
        is_hero = kind == "hero"

        avg_dmg = dmg / created
        avg_abs = absorbed / created
        avg_kills = kills / created
        kd = kills / max(1, lost)

        rec = {
            "games": int(games),
            "sides": int(sides),
            "kind": kind,
            "cost": round(cost, 1) if cost else None,
            "avgDamage": round(avg_dmg, 1),
            "avgAbsorbed": round(avg_abs, 1),
            "avgKills": round(avg_kills, 2),
            "kdRatio": round(kd, 2),
        }
        if cost and cost > 0:
            rec["dmgPer100"] = round(100.0 * dmg / (created * cost))
            rec["absorbedPer100"] = round(100.0 * absorbed / (created * cost))
        else:
            rec["dmgPer100"] = None
            rec["absorbedPer100"] = None

        if is_hero:
            # Heroes respawn across a match, so lost often exceeds created: report avg deaths/game
            rec["survivalPct"] = None
            rec["deathsPerGame"] = round(lost / max(1, sides), 2)
        else:
            rec["survivalPct"] = round(max(0.0, min(100.0, 100.0 * (1.0 - lost / created))), 1)

        if uk in extra_stats:
            if extra_stats[uk]["healed"] > 0:
                rec["avgHealed"] = round(extra_stats[uk]["healed"] / created, 1)
            if extra_stats[uk]["abilityDamage"] > 0:
                rec["avgAbilityDamage"] = round(extra_stats[uk]["abilityDamage"] / created, 1)

        combat[uk] = rec

    meta = {
        "matches": int(meta_row[0] or 0) if meta_row else 0,
        "from": str(meta_row[1]) if meta_row and meta_row[1] else None,
        "to": str(meta_row[2]) if meta_row and meta_row[2] else None,
        "hasHeal": has_heal,
        "hasAbility": has_ability,
    }
    return combat, meta


def _build_replay_cls_map(by_key: dict[str, dict], alias_map: dict[str, str]) -> dict[str, str]:
    """Map replay UE troop class names to public units.json keys (100% coverage of units.json)."""
    cls_to_key: dict[str, str] = {}

    # 1. Authoritative class->key mapping from build_data.py (covers Pak'o, Hauler, Scouting Drone, all Cha'Kru & heroes)
    try:
        if str(NEXT) not in sys.path:
            sys.path.insert(0, str(NEXT))
        import build_data as bd  # type: ignore

        F = bd.Files()
        for cls in bd.ARMY | set(bd.HEROES) | set(bd.WORKERS) | bd.SCOUTS:
            uk = F.key(cls)
            if uk in by_key:
                cls_to_key[cls] = uk
    except Exception:
        pass

    # 2. Supplement with coach.class_table() for any additional replay actor classes
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        if str(ROOT / "analysis") not in sys.path:
            sys.path.insert(0, str(ROOT / "analysis"))
        import coach  # type: ignore

        ctab = coach.class_table()
        for cls, tup in ctab.items():
            if cls in cls_to_key:
                continue
            kind_c, cname = tup[2], tup[3]
            if kind_c not in ("army", "hero", "other"):
                continue
            uk = alias_map.get(_norm_name(cname))
            if uk and uk in by_key and by_key[uk].get("kind") in ("unit", "hero", "summon"):
                cls_to_key[cls] = uk
    except Exception:
        pass

    return cls_to_key


def _load_db_1v1_games() -> dict[str, dict]:
    """Load verified 1v1 ladder games (>= 60s, valid races) from matches.db (read-only)."""
    if not MATCHES_DB.exists():
        return {}
    con = sqlite3.connect(f"file:{MATCHES_DB}?mode=ro", uri=True, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT gid, p1, p2, p1_fac, p2_fac, p1_won, length_s FROM games"
        ).fetchall()
    finally:
        con.close()
    out: dict[str, dict] = {}
    for r in rows:
        if r["p1_fac"] in RACES and r["p2_fac"] in RACES and (r["length_s"] or 0) >= 60:
            out[str(r["gid"])] = {
                "p1": str(r["p1"]),
                "p2": str(r["p2"]),
                "p1_fac": r["p1_fac"],
                "p2_fac": r["p2_fac"],
                "p1_won": bool(r["p1_won"]),
            }
    return out


def _extract_replay_data(args):
    """Worker: extract attributed enemy kill pairs + per-side unit stats from one replay (events + optional vet)."""
    gid, ev_path, vet_path, cls_to_key, pair_keys, hero_keys, p1_sid, p2_sid = args
    spawn: dict[int, tuple[str, str]] = {}
    death_first: dict[int, float] = {}
    death_events: list[tuple[int, float]] = []
    gone: dict[int, float] = {}

    who: dict[str, int] = {}
    sides_merc: list[str | None] = [None, None]
    # per side -> uk -> [created, lost, kills]
    side_u: list[dict[str, list[int]]] = [{}, {}]

    try:
        with gzip.open(ev_path, "rt", encoding="utf-8") as fh:
            first = True
            for line in fh:
                if first:
                    first = False
                    if p1_sid and p2_sid:
                        meta = json.loads(line)
                        P = [p for p in (meta.get("summary") or {}).get("P") or [] if not p.get("AI")]
                        if len(P) == 2 and {str(p.get("S")) for p in P} == {p1_sid, p2_sid}:
                            for p in P:
                                idx = 0 if str(p["S"]) == p1_sid else 1
                                who[p["N"]] = idx
                                sides_merc[idx] = MERC_BY_CODE.get(p.get("MF"))
                            if len(who) != 2:
                                who.clear()
                    continue
                h = line[:32]
                if '"spawn"' in h:
                    e = json.loads(line)
                    if e.get("kind") != "building" and e.get("cls") and e.get("player"):
                        uk = cls_to_key.get(e["cls"])
                        if uk:
                            pl = e["player"]
                            spawn[e["id"]] = (uk, pl)
                            si = who.get(pl)
                            if si is not None:
                                slot = side_u[si].get(uk)
                                if slot is None:
                                    side_u[si][uk] = [1, 0, 0]
                                else:
                                    slot[0] += 1
                elif '"death"' in h:
                    e = json.loads(line)
                    eid = e["id"]
                    t = e["t"]
                    death_first.setdefault(eid, t)
                    death_events.append((eid, t))
                    sv = spawn.get(eid)
                    if sv:
                        si = who.get(sv[1])
                        if si is not None:
                            slot = side_u[si].get(sv[0])
                            if slot is not None:
                                slot[1] += 1
                elif '"destroy"' in h:
                    e = json.loads(line)
                    gone.setdefault(e["id"], e["t"])
    except Exception:
        return gid, None, None, False

    has_vet = bool(vet_path)
    pairs_out: dict[str, float] = {}

    if has_vet and spawn:
        tg: dict[int, list[tuple[float, int]]] = defaultdict(list)
        xp_kills: dict[int, list[float]] = defaultdict(list)
        last_xp_k: dict[int, int] = {}

        try:
            with gzip.open(vet_path, "rt", encoding="utf-8") as fh:
                for line in fh:
                    h = line[:32]
                    if '"tgt"' in h:
                        e = json.loads(line)
                        aid = e["id"]
                        if aid in spawn:
                            tg[aid].append((e["t"], e["target"]))
                    elif '"xp"' in h:
                        e = json.loads(line)
                        aid = e["id"]
                        k = e.get("kills")
                        if aid in spawn and k is not None:
                            prev = last_xp_k.get(aid, 0)
                            if k > prev:
                                xp_kills[aid].append(e["t"])
                                last_xp_k[aid] = k
        except Exception:
            return gid, None, None, False

        # Attribute cumulative xp kills to per-side unit stats
        for aid, k in last_xp_k.items():
            if k <= 0:
                continue
            sa = spawn.get(aid)
            if sa:
                si = who.get(sa[1])
                if si is not None:
                    slot = side_u[si].get(sa[0])
                    if slot is not None:
                        slot[2] += int(k)

        if death_events:
            # Build reverse target intervals: victim_id -> [(t_start, t_end, attacker_id)]
            rev: dict[int, list[tuple[float, float, int]]] = defaultdict(list)
            for aid, L in tg.items():
                sa = spawn[aid]
                if sa[0] not in pair_keys:
                    continue
                L.sort()
                # Heroes respawn with the same entity ID; don't cut off their target intervals at first death
                end_a = gone.get(aid, 9e9) if sa[0] in hero_keys else death_first.get(aid, gone.get(aid, 9e9))
                n = len(L)
                for i, (ts, tgt) in enumerate(L):
                    if not tgt or tgt not in spawn or spawn[tgt][0] not in pair_keys:
                        continue
                    te = min(L[i + 1][0] if i + 1 < n else 9e9, end_a) + 1.5
                    rev[tgt].append((ts, te, aid))

            pairs: dict[str, float] = defaultdict(float)
            for vid, td in death_events:
                sv = spawn.get(vid)
                if not sv or sv[0] not in pair_keys:
                    continue
                v_key, v_pl = sv
                attackers = []
                exact_xp = []
                for ts, te, aid in rev.get(vid, ()):
                    if ts <= td <= te:
                        sa = spawn[aid]
                        if sa[1] != v_pl:
                            attackers.append((aid, sa[0]))
                            xts = xp_kills.get(aid)
                            if xts:
                                for xt in xts:
                                    if abs(xt - td) <= 0.7:
                                        exact_xp.append(sa[0])
                                        break
                if exact_xp:
                    w = 1.0 / len(exact_xp)
                    for a_key in exact_xp:
                        pairs[f"{a_key}>{v_key}"] += w
                elif attackers:
                    w = 1.0 / len(attackers)
                    for _, a_key in attackers:
                        pairs[f"{a_key}>{v_key}"] += w

            pairs_out = {k: round(v, 3) for k, v in pairs.items() if v > 0}

    sides_out = (
        [{"m": sides_merc[0], "u": side_u[0]}, {"m": sides_merc[1], "u": side_u[1]}]
        if len(who) == 2
        else None
    )
    return gid, pairs_out, sides_out, has_vet


def load_replay_data(by_key: dict[str, dict], alias_map: dict[str, str]):
    """Load kill pairs + cached per-side 1v1 replay stats (for units dropped by chart API)."""
    cls_to_key = _build_replay_cls_map(by_key, alias_map)
    pair_keys = {k for k, u in by_key.items() if u.get("kind") in ("unit", "hero", "summon")}
    hero_keys = {k for k, u in by_key.items() if u.get("kind") == "hero"}
    db_games = _load_db_1v1_games()

    # Load incremental cache (version 2 holds both kill pairs and per-side unit stats)
    cache: dict[str, dict] = {}
    if CACHE_PATH.exists():
        try:
            with gzip.open(CACHE_PATH, "rt", encoding="utf-8") as fh:
                cj = json.load(fh)
            if cj.get("version") == CACHE_VERSION:
                cache = cj.get("games", {})
        except Exception:
            cache = {}

    ev_files = sorted(EVENTS_DIR.glob("*.jsonl.gz")) if EVENTS_DIR.is_dir() else []
    todo = []
    valid_gids = set()
    for ep in ev_files:
        gid = ep.name[:-9]
        vp = VET_DIR / ep.name if VET_DIR.is_dir() else None
        has_vp = bool(vp and vp.exists())
        ginfo = db_games.get(gid)
        if not has_vp and not ginfo:
            continue
        valid_gids.add(gid)
        e_st = ep.stat()
        v_st = vp.stat() if has_vp and vp else None
        sig = [
            e_st.st_size,
            int(e_st.st_mtime),
            v_st.st_size if v_st else 0,
            int(v_st.st_mtime) if v_st else 0,
            1 if ginfo else 0,
        ]
        prev = cache.get(gid)
        if prev and prev.get("sig") == sig:
            continue
        p1_sid = ginfo["p1"] if ginfo else ""
        p2_sid = ginfo["p2"] if ginfo else ""
        todo.append((gid, str(ep), str(vp) if has_vp and vp else "", p1_sid, p2_sid, sig))

    if todo:
        workers = min(6, max(1, (os.cpu_count() or 4) - 2))
        work_args = [
            (g, e, v, cls_to_key, pair_keys, hero_keys, p1, p2)
            for g, e, v, p1, p2, _ in todo
        ]
        sig_by_gid = {g: s for g, _, _, _, _, s in todo}
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for gid, pairs, sides, has_vet in ex.map(_extract_replay_data, work_args, chunksize=8):
                if pairs is not None:
                    cache[gid] = {"sig": sig_by_gid[gid], "p": pairs, "s": sides, "v": bool(has_vet)}

        # Prune deleted replays & save cache atomically
        cache = {g: v for g, v in cache.items() if g in valid_gids}
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_PATH.with_name(CACHE_PATH.name + ".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump({"version": CACHE_VERSION, "games": cache}, fh, separators=(",", ":"))
        tmp.replace(CACHE_PATH)

    # 1. Optional stats_api/parquet/unit_kill_totals if synced locally in future
    ukt_dir = PARQUET_DIR / "unit_kill_totals"
    if ukt_dir.is_dir() and list(ukt_dir.glob("*.parquet")):
        try:
            import duckdb

            con = duckdb.connect()
            g = str(ukt_dir / "*.parquet").replace("\\", "/")
            cols = {c[0].lower(): c[0] for c in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{g}', union_by_name=true)").fetchall()}
            kc = cols.get("killer") or cols.get("killer_unit") or cols.get("attacker")
            vc = cols.get("victim") or cols.get("victim_unit") or cols.get("killed")
            nc = cols.get("kills") or cols.get("count") or cols.get("total")
            if kc and vc and nc:
                kill_mat: dict[tuple[str, str], float] = defaultdict(float)
                pair_games: dict[tuple[str, str], int] = defaultdict(int)
                for k_raw, v_raw, cnt in con.execute(
                    f"SELECT {kc}, {vc}, sum({nc}) FROM read_parquet('{g}', union_by_name=true) GROUP BY 1, 2"
                ).fetchall():
                    kk = alias_map.get(_norm_name(k_raw or ""))
                    vk = alias_map.get(_norm_name(v_raw or ""))
                    if kk and vk and kk in by_key and vk in by_key and cnt:
                        kill_mat[(kk, vk)] += float(cnt)
                        pair_games[tuple(sorted((kk, vk)))] = max(1, int(cnt))
                con.close()
                if kill_mat:
                    return kill_mat, pair_games, 0, "unit_kill_totals", cache, db_games
            con.close()
        except Exception:
            pass

    # 2. Primary local source: parsed 1v1 ladder replays (replays/events + replays/vet)
    kill_mat = defaultdict(float)
    pair_games = defaultdict(int)
    replay_games = 0

    for gid in valid_gids:
        rec = cache.get(gid)
        if not rec or not rec.get("p"):
            continue
        replay_games += 1
        seen_pairs = set()
        for k_str, val in rec["p"].items():
            a, b = k_str.split(">", 1)
            if a in by_key and b in by_key:
                kill_mat[(a, b)] += float(val)
                if a != b:
                    seen_pairs.add((a, b) if a < b else (b, a))
        for sp in seen_pairs:
            pair_games[sp] += 1

    return kill_mat, pair_games, replay_games, "replays_vet_events", cache, db_games


def populate_replay_fallback(
    combat: dict[str, dict],
    by_key: dict[str, dict],
    replay_cache: dict[str, dict],
    db_games: dict[str, dict],
) -> int:
    """Populate combat rows from parsed 1v1 replays for units dropped by chart API (0-dmg support, Cha'Kru, I'olin)."""
    missing_keys = [k for k in by_key if k not in combat]
    if not missing_keys or not replay_cache or not db_games:
        return 0

    # Aggregate eligible side counts (all sides, per race, per merc company) across verified 1v1 replays
    total_sides = 0
    race_sides: Counter[str] = Counter()
    merc_sides: Counter[str] = Counter()

    # Per missing unit: games set, sides, wins, created, lost, vet_created, vet_lost, vet_kills
    agg = {
        k: {
            "gids": set(),
            "sides": 0,
            "wins": 0,
            "created": 0,
            "lost": 0,
            "vet_created": 0,
            "vet_lost": 0,
            "vet_kills": 0,
        }
        for k in missing_keys
    }
    missing_set = set(missing_keys)

    for gid, rec in replay_cache.items():
        ginfo = db_games.get(gid)
        sides = rec.get("s")
        if not ginfo or not sides or len(sides) != 2:
            continue
        has_vet = bool(rec.get("v"))
        facs = (ginfo["p1_fac"], ginfo["p2_fac"])
        wons = (1 if ginfo["p1_won"] else 0, 0 if ginfo["p1_won"] else 1)

        for si in (0, 1):
            total_sides += 1
            race_sides[facs[si]] += 1
            m = sides[si].get("m")
            if m:
                merc_sides[m] += 1
            u_map = sides[si].get("u") or {}
            for uk, vals in u_map.items():
                if uk not in missing_set:
                    continue
                created, lost, kills = vals[0], vals[1], vals[2]
                if created <= 0:
                    continue
                st = agg[uk]
                st["gids"].add(gid)
                st["sides"] += 1
                st["wins"] += wons[si]
                st["created"] += created
                st["lost"] += lost
                if has_vet:
                    st["vet_created"] += created
                    st["vet_lost"] += lost
                    st["vet_kills"] += kills

    added = 0
    for uk in missing_keys:
        st = agg[uk]
        games = len(st["gids"])
        sides = st["sides"]
        created = st["created"]
        if games <= 0 or sides <= 0 or created <= 0:
            continue

        u = by_key[uk]
        kind = u.get("kind", "unit")
        cost = unit_cost(u)
        is_hero = kind == "hero"

        if u.get("merc"):
            eligible = merc_sides.get(u["merc"], total_sides)
        elif u.get("race"):
            eligible = race_sides.get(u["race"], total_sides)
        else:
            eligible = total_sides

        wins = st["wins"]
        lost = st["lost"]
        wr = round(100.0 * wins / max(1, sides), 1)
        pick_rate = round(100.0 * sides / max(1, eligible), 1)

        if st["vet_created"] > 0:
            avg_kills = st["vet_kills"] / st["vet_created"]
            kd = st["vet_kills"] / max(1, st["vet_lost"])
        else:
            avg_kills = 0.0
            kd = 0.0

        rec = {
            "games": int(games),
            "sides": int(sides),
            "wins": int(wins),
            "wr": wr,
            "pick_rate": pick_rate,
            "source": "replays",
            "kind": kind,
            "cost": round(cost, 1) if cost else None,
            "avg_dmg": 0,
            "avgDamage": 0.0,
            "avgAbsorbed": 0.0,
            "avgKills": round(avg_kills, 2),
            "kdRatio": round(kd, 2),
            "dmgPer100": None,
            "absorbedPer100": None,
        }

        if is_hero:
            rec["survivalPct"] = None
            rec["deathsPerGame"] = round(lost / max(1, sides), 2)
        else:
            rec["survivalPct"] = round(max(0.0, min(100.0, 100.0 * (1.0 - lost / created))), 1)

        combat[uk] = rec
        added += 1

    return added


def compute_ranks(units_out: dict[str, dict]):
    """Compute ranks separately for regular army units vs heroes so respawning heroes don't crowd unit ranks."""
    for bucket_name, pred in [
        ("unit", lambda r: r["kind"] == "unit"),
        ("hero", lambda r: r["kind"] == "hero"),
    ]:
        keys = [k for k, r in units_out.items() if pred(r)]
        if not keys:
            continue
        for field, rkey in [
            ("dmgPer100", "dmg"),
            ("absorbedPer100", "abs"),
            ("kdRatio", "kd"),
            ("survivalPct", "surv"),
        ]:
            ranked = sorted(
                [k for k in keys if units_out[k].get(field) is not None],
                key=lambda k: -units_out[k][field],
            )
            total = len(ranked)
            for idx, k in enumerate(ranked, 1):
                units_out[k].setdefault("ranks", {})[rkey] = [idx, total]


def main():
    by_key, name_to_key = load_public_units()
    alias_map = build_alias_map(name_to_key)

    combat, meta = load_combat_from_parquet(by_key, alias_map)
    if not combat and OUT_PATH.exists():
        print("build_unit_combat: stats_api/parquet unavailable or returned 0 units; keeping existing unit_combat.json")
        return
    kill_mat, pair_games, replay_games, kill_source, replay_cache, db_games = load_replay_data(by_key, alias_map)
    replay_fallback_added = populate_replay_fallback(combat, by_key, replay_cache, db_games)

    # Load existing unit_combat.json so cloud runs without replays/vet preserve kill-pair counters
    prev_doc = {}
    if OUT_PATH.exists():
        try:
            prev_doc = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        except Exception:
            prev_doc = {}
    prev_units = prev_doc.get("units") if isinstance(prev_doc.get("units"), dict) else {}
    prev_pairs = prev_doc.get("pairs") if isinstance(prev_doc.get("pairs"), dict) else {}

    # Total kills & deaths per unit in kill_mat (excluding mirror self-kills for share calculation)
    tot_kills_by = defaultdict(float)
    tot_deaths_of = defaultdict(float)
    total_attributed = 0.0
    for (a, b), v in kill_mat.items():
        total_attributed += v
        if a != b:
            tot_kills_by[a] += v
            tot_deaths_of[b] += v

    # Ensure every unit with combat stats gets prey/predators attached
    for uk, rec in combat.items():
        cost_a = rec.get("cost") or 100.0
        prey_strict = []
        prey_fallback = []
        pred_strict = []
        pred_fallback = []

        # Collect all enemy units interacting with uk
        others = set()
        for a, b in kill_mat:
            if a == uk and b != uk:
                others.add(b)
            elif b == uk and a != uk:
                others.add(a)

        for ok in others:
            if ok not in by_key or by_key[ok].get("kind") == "worker":
                continue
            k_ab = kill_mat.get((uk, ok), 0.0)
            k_ba = kill_mat.get((ok, uk), 0.0)
            tot = k_ab + k_ba
            g = pair_games.get((uk, ok) if uk < ok else (ok, uk), 0)
            if tot < 6 or g < 3:
                continue

            cost_b = unit_cost(by_key[ok]) or 100.0
            ratio_ab = (k_ab + 0.5) / (k_ba + 0.5)
            ratio_ba = (k_ba + 0.5) / (k_ab + 0.5)
            val_ab = (k_ab * cost_b + 50.0) / (k_ba * cost_a + 50.0)
            val_ba = (k_ba * cost_a + 50.0) / (k_ab * cost_b + 50.0)

            raw_r_ab = round(k_ab / k_ba, 1) if k_ba >= 1.0 else round(k_ab, 1)
            raw_r_ba = round(k_ba / k_ab, 1) if k_ab >= 1.0 else round(k_ba, 1)
            vr_ab = round((k_ab * cost_b) / max(1.0, k_ba * cost_a), 2) if k_ba >= 0.5 else round(k_ab * cost_b / max(1.0, cost_a), 1)
            vr_ba = round((k_ba * cost_a) / max(1.0, k_ab * cost_b), 2) if k_ab >= 0.5 else round(k_ba * cost_a / max(1.0, cost_b), 1)
            share_k = round(100.0 * k_ab / max(1.0, tot_kills_by[uk]), 1)
            share_d = round(100.0 * k_ba / max(1.0, tot_deaths_of[uk]), 1)

            def _rk(v):
                return int(round(v)) if v >= 10 else round(v, 1)

            prey_row = {
                "key": ok, "k": _rk(k_ab), "d": _rk(k_ba), "r": raw_r_ab, "vr": vr_ab, "share": share_k, "g": int(g),
            }
            pred_row = {
                "key": ok, "k": _rk(k_ba), "d": _rk(k_ab), "r": raw_r_ba, "vr": vr_ba, "share": share_d, "g": int(g),
            }

            # Best Targets (Prey): strictly positive K:D ratio (> 1.15:1)
            if k_ab >= 5 and k_ab > k_ba * 1.15:
                score = (min(ratio_ab, 12.0) ** 0.55) * (min(val_ab, 8.0) ** 0.45) * (1.0 + (k_ab ** 0.35))
                prey_strict.append((score, prey_row))
            elif k_ab >= 10 and g >= 5:
                # Swarm/cheap unit fallback: top targets killed by volume & value efficiency
                prey_fallback.append((k_ab * (min(val_ab, 4.0) ** 0.5), prey_row))

            # Biggest Threats (Predators): enemy has strictly positive K:D (> 1.15:1)
            if k_ba >= 5 and k_ba > k_ab * 1.15:
                score = (min(ratio_ba, 12.0) ** 0.55) * (min(val_ba, 8.0) ** 0.45) * (1.0 + (k_ba ** 0.35))
                pred_strict.append((score, pred_row))
            elif k_ba >= 5 and g >= 5:
                # Boss hero fallback: units responsible for the most kills on this hero
                pred_fallback.append((k_ba * (min(val_ba, 4.0) ** 0.35), pred_row))

        prey_strict.sort(key=lambda x: -x[0])
        prey_fallback.sort(key=lambda x: -x[0])
        pred_strict.sort(key=lambda x: -x[0])
        pred_fallback.sort(key=lambda x: -x[0])

        prey_pick = [x[1] for x in prey_strict[:5]]
        if len(prey_pick) < 3:
            seen_p = {x["key"] for x in prey_pick}
            for _, row in prey_fallback:
                if row["key"] not in seen_p:
                    prey_pick.append(row)
                    seen_p.add(row["key"])
                if len(prey_pick) >= 5:
                    break

        pred_pick = [x[1] for x in pred_strict[:5]]
        if len(pred_pick) < 3:
            seen_d = {x["key"] for x in pred_pick}
            for _, row in pred_fallback:
                if row["key"] not in seen_d:
                    pred_pick.append(row)
                    seen_d.add(row["key"])
                if len(pred_pick) >= 5:
                    break

        if not prey_pick and replay_games == 0 and isinstance(prev_units.get(uk), dict) and prev_units[uk].get("prey"):
            prey_pick = prev_units[uk]["prey"]
        if not pred_pick and replay_games == 0 and isinstance(prev_units.get(uk), dict) and prev_units[uk].get("predators"):
            pred_pick = prev_units[uk]["predators"]

        rec["prey"] = prey_pick
        rec["predators"] = pred_pick

    compute_ranks(combat)

    # Compact pairwise lookup pairs["a|b"] = [kAB, kBA, games] (alphabetical a < b)
    pairs_out = {}
    all_unordered = set()
    for a, b in kill_mat:
        if a != b and a in by_key and b in by_key:
            all_unordered.add((a, b) if a < b else (b, a))

    def _pk(v):
        return int(round(v)) if v >= 10 else round(v, 1)

    for a, b in sorted(all_unordered):
        kab = kill_mat.get((a, b), 0.0)
        kba = kill_mat.get((b, a), 0.0)
        g = pair_games.get((a, b), 0)
        if kab + kba >= MIN_PAIR_KILLS and g >= 2:
            pairs_out[f"{a}|{b}"] = [_pk(kab), _pk(kba), int(g)]

    if replay_games == 0 and not pairs_out and prev_pairs:
        pairs_out = prev_pairs
        replay_games = int(prev_doc.get("replayGames") or 0)
        total_attributed = float(prev_doc.get("attributedKills") or 0)
        kill_source = "preserved_existing_pairs"

    payload = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "matches": meta["matches"],
        "from": meta["from"],
        "to": meta["to"],
        "replayGames": replay_games,
        "attributedKills": round(total_attributed),
        "units": combat,
        "pairs": pairs_out,
    }

    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    bad = BANNED.search(text)
    if bad:
        sys.exit(f"unit_combat.json: banned token found: {bad.group(0)!r}")

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_name(OUT_PATH.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(OUT_PATH)

    # Privacy/leak firewall check if assert_clean.py is present
    assert_clean = ROOT / "stats_api" / "assert_clean.py"
    if assert_clean.exists():
        r = subprocess.run(
            [sys.executable, "-I", str(assert_clean), "--strict-public", str(OUT_PATH)],
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        if r.returncode != 0:
            sys.exit(f"assert_clean failed on {OUT_PATH}: {r.stdout} {r.stderr}")

    gz_bytes = len(gzip.compress(text.encode("utf-8")))
    print(
        f"unit_combat.json written: {len(combat)} units ({replay_fallback_added} replay fallback), "
        f"{len(pairs_out)} kill pairs, {meta['matches']} 1v1 matches, {replay_games} replays "
        f"({round(total_attributed)} attributed kills), {len(text)/1024:.1f} KB raw / {gz_bytes/1024:.1f} KB gzip [{kill_source}]"
    )


if __name__ == "__main__":
    main()
