#!/usr/bin/env python3
"""Cross-platform (Linux / GitHub Actions) updater for https://arrivalofthereplays.com.

Replaces local Windows scheduled scripts with a clean, self-contained Linux pipeline:
  1. Fast replay & ladder ingestion from playzerospace.com (delta-polled every 15 min;
     broader top-500 + daily archive pass once an hour) -> matches.db + replays/events +
     replays/fine -> build_towers.py -> site/build_site.py -> cleanup raw/fine temps.
  2. Hourly stats rebuild: optional stats_api/sync.py (when ZEROSPACE_STATS_TOKEN_FILE
     is present), all 18 HOURLY builders (+ build_coop_data.py when Galactic War updates),
     expired /dl probe, and build_casts.py --auto.
  3. Assemble site/live/dist + Cloudflare Pages Function maps (downloads.json filtered
     by NEVER_LINK_IDS env var, gids.json, cards.json, castcards.json).
  4. Mandatory pre-deploy gates:
       - check_front() (JS syntax via node --check, asset refs, JSON validity)
       - site/live/scan.py (generic patterns + SCAN_EXTRA_WORDS env secret)
       - stats_api/assert_clean.py --strict-public
  5. Deploy via `wrangler pages deploy` using CLOUDFLARE_API_TOKEN + CLOUDFLARE_ACCOUNT_ID.

Usage:
  python3 -I site/cloud_updater/run_cloud_update.py [--mode auto|fast|hourly|deploy-only] [--dry] [--force]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SITE = HERE.parent
ROOT = SITE.parent
LIVE = SITE / "live"
NEXT = SITE / "next" / "public"
OLD = SITE / "public"
DIST = LIVE / "dist"
STATE = LIVE / "state.json"
SEAL = LIVE / "scan-ok.json"
CLEAN = LIVE / "scan-cache.json"
LOG = LIVE / "publish.log"
DB = ROOT / "matches.db"

USER_AGENT = "ArrivalOfTheReplays-bot/1.0"
PY = sys.executable

OK_EXTS = {
    ".html", ".js", ".css", ".json", ".webp", ".png", ".jpg", ".svg",
    ".glb", ".woff2", ".bin", ".wasm", ".txt", ".xml", ".gz", ".anim", ".mp4",
}

HEADERS = """/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin
/sitemap.xml
  Cache-Control: public, max-age=3600
/robots.txt
  Cache-Control: public, max-age=3600
/llms.txt
  Cache-Control: public, max-age=3600
/e/*
  Cache-Control: public, max-age=31536000, immutable
/games.json
  Cache-Control: public, max-age=60, must-revalidate
/d/*
  Cache-Control: public, max-age=300
/static/vendor/*
  Cache-Control: public, max-age=31536000, immutable
/static/fonts/*
  Cache-Control: public, max-age=31536000, immutable
/static/og/*
  Cache-Control: public, max-age=3600, stale-while-revalidate=86400
/static/*.css
  Cache-Control: public, max-age=31536000, immutable
/static/site.js
  Cache-Control: public, max-age=31536000, immutable
/static/bird.js
  Cache-Control: public, max-age=31536000, immutable
/static/warp.js
  Cache-Control: public, max-age=31536000, immutable
/static/viewer.js
  Cache-Control: public, max-age=31536000, immutable
/static/mp4-muxer.js
  Cache-Control: public, max-age=31536000, immutable
/static/theatre.js
  Cache-Control: public, max-age=31536000, immutable
/static/challenge.js
  Cache-Control: public, max-age=31536000, immutable
/static/castmap.js
  Cache-Control: public, max-age=31536000, immutable
/static/desk.js
  Cache-Control: public, max-age=31536000, immutable
/static/lab.js
  Cache-Control: public, max-age=31536000, immutable
/static/coop.js
  Cache-Control: public, max-age=31536000, immutable
/static/coopcalc.js
  Cache-Control: public, max-age=31536000, immutable
/static/galmap.js
  Cache-Control: public, max-age=31536000, immutable
/static/twovtwo.js
  Cache-Control: public, max-age=31536000, immutable
/static/world/app.js
  Cache-Control: public, max-age=31536000, immutable
/static/stage-worker.js
  Cache-Control: public, max-age=300, stale-while-revalidate=86400
/static/game/*
  Cache-Control: public, max-age=3600, stale-while-revalidate=604800
/static/casts/*
  Cache-Control: public, max-age=86400, stale-while-revalidate=604800
/static/world/*.glb
  Content-Type: application/wasm
  Cache-Control: public, max-age=86400, stale-while-revalidate=604800
/static/world/*.webp
  Cache-Control: public, max-age=86400, stale-while-revalidate=604800
/static/game/*.glb
  Content-Type: application/wasm
"""

ROUTES_INCLUDE = [
    "/dl/*", "/r/*", "/c/*", "/v/*", "/api/zsv", "/api/zsc",
    "/race/*", "/unit/*", "/hero/*", "/map/*", "/player/*", "/commander/*", "/commanders/*",
    "/mission/*", "/mods", "/mods/*", "/compare", "/compare/*", "/matchups", "/matchup/*",
    "/replay/*", "/cast/*", "/tournament/*",
    "/merc/*", "/building/*", "/upgrade/*", "/ability/*", "/talent/*",
]

ROBOTS = (
    "User-agent: *\n"
    "Allow: /\n"
    "Disallow: /api/\n"
    "Disallow: /dl/\n\n"
    "Sitemap: https://arrivalofthereplays.com/sitemap.xml\n"
)

MISSING = (
    '<!doctype html><html lang="en"><meta charset="utf-8">'
    '<title>Not here</title><p><a href="/">ArrivalOfTheReplays</a></p></html>'
)

HOURLY = (
    "build_data.py",
    "build_unit_combat.py",
    "build_profiles.py",
    "build_tournaments.py",
    "build_h2h.py",
    "build_mercs.py",
    "build_replay_facets.py",
    "build_trends.py",
    "build_updates.py",
    "build_builds.py",
    "build_maps.py",
    "build_cams.py",
    "build_stage.py",
    "build_towers.py",
    "build_coop_boards.py",
    "build_galactic_map.py",
    "build_2v2.py",
    "build_patch_impact.py",
    "build_og_cards.py",
    "build_seo.py",
)

GALWAR_TABLES = (
    "planet_ownership_events",
    "planet_influence",
    "alliance_war_scores_daily",
    "war_season_alliances",
    "planet_season_flips",
    "alliance_rank_samples",
)


def log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {msg}"
    LOG.parent.mkdir(parents=True, exist_ok=True)
    lines = (LOG.read_text(encoding="utf-8").splitlines() if LOG.exists() else [])[-1999:] + [line]
    LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(line, flush=True)


def run_cmd(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 1200,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _write_gh_output(pairs: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with open(out_path, "a", encoding="utf-8") as fh:
        for k, v in pairs.items():
            fh.write(f"{k}={v}\n")


def _dir_sig(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for base in paths:
        if base.is_file():
            st = base.stat()
            h.update(f"F|{base.as_posix()}|{st.st_size}|{st.st_mtime_ns}\n".encode())
        elif base.is_dir():
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    st = p.stat()
                    h.update(f"D|{p.relative_to(base).as_posix()}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    return h.hexdigest()[:16]


def _never_link_ids() -> set[str]:
    raw = os.environ.get("NEVER_LINK_IDS", "")
    return {tok.strip() for tok in re.split(r"[\s,;]+", raw) if tok.strip()}


def _extra_scan_words() -> tuple[bytes, ...]:
    raw = os.environ.get("SCAN_EXTRA_WORDS", "")
    out = []
    for tok in re.split(r"[\r\n,;]+", raw):
        w = tok.strip().lower()
        if w:
            out.append(w.encode("utf-8"))
    return tuple(out)


# ---------------------------------------------------------------------------
# Stage 1: Fast / hourly replay & ladder ingestion from playzerospace.com
# ---------------------------------------------------------------------------
def _ensure_db_tables(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS games(
            gid TEXT PRIMARY KEY, played TEXT, map TEXT, length_s INT,
            p1 TEXT, p1_name TEXT, p1_fac TEXT, p2 TEXT, p2_name TEXT, p2_fac TEXT, p1_won INT
        );
        CREATE TABLE IF NOT EXISTS crawled(pid TEXT PRIMARY KEY, at TEXT, n INT, oldest TEXT);
        CREATE TABLE IF NOT EXISTS ladder(
            snap TEXT, pos INT, pid TEXT, name TEXT, mmr INT, wins INT, losses INT,
            top_faction TEXT, PRIMARY KEY(snap,pid)
        );
        CREATE TABLE IF NOT EXISTS ladder_daily(
            day TEXT, pos INT, pid TEXT, name TEXT, mmr INT, PRIMARY KEY(day,pid)
        );
        CREATE TABLE IF NOT EXISTS live_last(
            pid TEXT PRIMARY KEY, name TEXT, fac TEXT, league TEXT, pos INT,
            mmr INT, wins INT, losses INT, seen TEXT
        );
        CREATE TABLE IF NOT EXISTS live_ladder(
            at TEXT, pid TEXT, pos INT, name TEXT, mmr INT, wins INT, losses INT,
            fac TEXT, league TEXT, PRIMARY KEY(at, pid)
        );
        CREATE TABLE IF NOT EXISTS graphs(gid TEXT PRIMARY KEY, data TEXT);
        CREATE TABLE IF NOT EXISTS replay_avail(gid TEXT PRIMARY KEY, uploader TEXT, status INT);
        """
    )


def _sync_daily_ladders(con: sqlite3.Connection) -> int:
    api = "https://playzerospace.com/api/"
    headers = {"User-Agent": USER_AGENT}

    def get_json(path: str) -> Any:
        req = urllib.request.Request(api + path, headers=headers)
        with urllib.request.urlopen(req, timeout=45) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    have = {d for (d,) in con.execute("SELECT DISTINCT day FROM ladder_daily")}
    added = 0
    for s in get_json("boards?board=Ldr_MMR_1v1").get("Seasons", []):
        if s.get("Kind") != "archive" or not str(s.get("Value", "")).startswith("day") or s.get("Name") in have:
            continue
        for page in (1, 2):
            rows = get_json(f"rankings?board=Ldr_MMR_1v1&season={s['Value']}&league=&faction=&page={page}").get("Rows", [])
            for r in rows:
                con.execute(
                    "INSERT OR IGNORE INTO ladder_daily VALUES(?,?,?,?,?)",
                    (s["Name"], r["Position"], str(r["SteamID"]), r["Name"], r["MMR"]),
                )
        added += 1
    con.commit()
    return added


def _parse_and_pack_new_replays(new_raw_files: list[Path]) -> tuple[int, int]:
    """Parse newly downloaded raw .replay files into 1.0s events/ and 0.25s fine/, run build_towers."""
    if not new_raw_files:
        return 0, 0
    sys.path.insert(0, str(ROOT / "replays" / "py"))
    import zsreplay  # type: ignore[import-not-found]

    events_dir = ROOT / "replays" / "events"
    fine_dir = ROOT / "replays" / "fine"
    events_dir.mkdir(parents=True, exist_ok=True)
    fine_dir.mkdir(parents=True, exist_ok=True)

    ok_ev = ok_fine = 0
    for raw in new_raw_files:
        gid = raw.name.split(".")[0]
        ev_out = events_dir / f"{gid}.jsonl.gz"
        fine_out = fine_dir / f"{gid}.jsonl.gz"
        try:
            if not ev_out.exists():
                part = ev_out.with_name(ev_out.name + ".part")
                zsreplay.convert(str(raw), str(part), 1.0)
                os.replace(part, ev_out)
                ok_ev += 1
            if not fine_out.exists():
                part = fine_out.with_name(fine_out.name + ".part")
                zsreplay.convert(str(raw), str(part), 0.25)
                os.replace(part, fine_out)
                ok_fine += 1
        except Exception as exc:
            log(f"replay parse failed for {gid}: {type(exc).__name__}: {str(exc)[:180]}")
    return ok_ev, ok_fine


def ingest_replays(*, hourly: bool, max_new_replays: int = 25) -> int:
    """Delta-poll playzerospace.com for new ranked 1v1 games, graphs, and replays."""
    if not DB.exists():
        log("matches.db missing; initializing fresh schema")
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "replays"))
    import collect  # type: ignore[import-not-found]
    import avail as rep_avail  # type: ignore[import-not-found]
    import fetch as rep_fetch  # type: ignore[import-not-found]

    con = sqlite3.connect(DB, timeout=60)
    _ensure_db_tables(con)

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    snap = datetime.now(timezone.utc).date().isoformat()
    before_games = con.execute("SELECT COUNT(*) FROM games").fetchone()[0]

    # 1. Fetch current top-500 ladder and detect players whose W/L or MMR changed
    try:
        rows = collect.rankings()
    except Exception as exc:
        log(f"rankings fetch failed: {type(exc).__name__}: {str(exc)[:180]}")
        con.close()
        return 0

    prev_last = {
        str(pid): (mmr, wins, losses)
        for pid, mmr, wins, losses in con.execute("SELECT pid, mmr, wins, losses FROM live_last")
    }
    changed_pids: list[str] = []
    for r in rows:
        pid = str(r["SteamID"])
        mmr = r.get("MMR")
        wins = r.get("Wins")
        losses = r.get("Losses")
        league = r.get("LeagueTitle") or r.get("League")
        prev = prev_last.get(pid)
        if prev != (mmr, wins, losses):
            changed_pids.append(pid)
            con.execute(
                "INSERT OR REPLACE INTO live_ladder VALUES (?,?,?,?,?,?,?,?,?)",
                (now_iso, pid, r.get("Position"), r.get("Name"), mmr, wins, losses, r.get("TopFaction"), league),
            )
        con.execute(
            "INSERT OR REPLACE INTO live_last VALUES (?,?,?,?,?,?,?,?,?)",
            (pid, r.get("Name"), r.get("TopFaction"), league, r.get("Position"), mmr, wins, losses, now_iso),
        )
        con.execute(
            "INSERT OR REPLACE INTO ladder VALUES (?,?,?,?,?,?,?,?)",
            (snap, r.get("Position"), pid, r.get("Name"), mmr, wins, losses, r.get("TopFaction")),
        )
    con.commit()

    # Crawl changed top-500 players + recently active off-ladder players (whose W/L never
    # appears in the top-500 rankings API) + top 25/150 safety net.
    top500_set = {str(r["SteamID"]) for r in rows}
    off_cut = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    off_ladder_pids = [
        str(p)
        for (p,) in con.execute(
            """SELECT p FROM (
                   SELECT p1 AS p, MAX(played) AS lp FROM games WHERE played >= ? GROUP BY p1
                   UNION ALL
                   SELECT p2 AS p, MAX(played) AS lp FROM games WHERE played >= ? GROUP BY p2
               )
               GROUP BY p
               ORDER BY MAX(lp) DESC""",
            (off_cut, off_cut),
        )
        if str(p) not in top500_set
    ][: (80 if hourly else 30)]

    crawl_pids = list(dict.fromkeys(changed_pids + off_ladder_pids + [str(r["SteamID"]) for r in rows[: (150 if hourly else 25)]]))
    crawl_pids = crawl_pids[: (250 if hourly else 100)]
    if crawl_pids:
        with ThreadPoolExecutor(4) as ex:
            for pid, games in zip(crawl_pids, ex.map(collect.safe_history, crawl_pids)):
                if games is not None:
                    collect.store(con, games, pid)
        con.commit()

        # One-hop follow-up for any newly discovered off-ladder opponents so chains of
        # games between off-ladder players are captured in the same run.
        if con.execute("SELECT COUNT(*) FROM games").fetchone()[0] > before_games:
            crawled_set = set(crawl_pids)
            new_opps = [
                str(p)
                for (p,) in con.execute(
                    """SELECT DISTINCT p FROM (
                           SELECT p1 AS p FROM games WHERE played >= ?
                           UNION SELECT p2 AS p FROM games WHERE played >= ?
                       )""",
                    (off_cut, off_cut),
                )
                if str(p) not in crawled_set and str(p) not in top500_set
            ][:20]
            if new_opps:
                with ThreadPoolExecutor(4) as ex:
                    for pid, games in zip(new_opps, ex.map(collect.safe_history, new_opps)):
                        if games is not None:
                            collect.store(con, games, pid)
                con.commit()

    added_days = 0
    if hourly:
        try:
            added_days = _sync_daily_ladders(con)
            if added_days:
                log(f"ladder_daily: +{added_days} archive day(s)")
        except Exception as exc:
            log(f"ladder_daily skipped: {type(exc).__name__}: {str(exc)[:160]}")

    after_games = con.execute("SELECT COUNT(*) FROM games").fetchone()[0]
    new_games = after_games - before_games
    con.close()

    # 2. Fetch recent graphs for games missing graphs
    graph_days = "5" if hourly else "2"
    r_gr = run_cmd([PY, "-I", str(ROOT / "collect_graphs.py"), graph_days], cwd=ROOT, timeout=420)
    if r_gr.returncode:
        log("collect_graphs warning: " + (r_gr.stderr or r_gr.stdout)[-240:].replace("\n", " | "))

    # 3. Probe replay availability for recent games (last 10 days)
    since = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d")
    con = sqlite3.connect(DB, timeout=60)
    to_probe = con.execute(
        """SELECT g.gid, g.p1, g.p2 FROM games g
           WHERE g.played >= ? AND g.gid NOT IN (SELECT gid FROM replay_avail WHERE status IN (200, 302))
           ORDER BY g.played DESC LIMIT ?""",
        (since, 120 if hourly else 40),
    ).fetchall()
    prev_avail = {
        gid: (up, status)
        for gid, up, status in con.execute("SELECT gid, uploader, status FROM replay_avail")
    } if to_probe else {}
    probed_changed = 0
    if to_probe:
        with ThreadPoolExecutor(4) as ex:
            for gid, up, status in ex.map(rep_avail.check, to_probe):
                if prev_avail.get(gid) != (up, status):
                    probed_changed += 1
                con.execute("INSERT OR REPLACE INTO replay_avail VALUES(?,?,?)", (gid, up, status))
        con.commit()

    # 4. Download ONLY replays we do not already have parsed (events + e/<gid>.bin)
    events_dir = ROOT / "replays" / "events"
    pub_e_dir = OLD / "e"
    avail_rows = con.execute(
        """SELECT r.gid, r.uploader FROM replay_avail r
           JOIN games g USING(gid)
           WHERE r.status = 302 AND g.played >= ?
           ORDER BY g.played DESC""",
        ((datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d"),),
    ).fetchall()
    con.close()

    need_dl = [
        (gid, up)
        for gid, up in avail_rows
        if up and (not (events_dir / f"{gid}.jsonl.gz").exists() or not (pub_e_dir / f"{gid}.bin").exists())
    ][:max_new_replays]

    raw_dir = ROOT / "replays" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    downloaded_raw: list[Path] = []
    if need_dl:
        with ThreadPoolExecutor(3) as ex:
            for gid, status in ex.map(rep_fetch.get, need_dl):
                if status in ("ok", "have"):
                    cand = raw_dir / f"{gid}.replay"
                    if cand.exists():
                        downloaded_raw.append(cand)

    ok_ev, ok_fine = _parse_and_pack_new_replays(downloaded_raw)

    # Extract control towers while raw .replay files are still on disk!
    if downloaded_raw and (SITE / "next" / "build_towers.py").exists():
        r_tw = run_cmd([PY, "-I", str(SITE / "next" / "build_towers.py")], cwd=SITE / "next", timeout=600)
        if r_tw.returncode:
            log("build_towers warning: " + (r_tw.stderr or r_tw.stdout)[-240:].replace("\n", " | "))

    # Run site/build_site.py now so new 0.25s replays/fine/<gid>.jsonl.gz pack into site/public/e/<gid>.bin
    r_bs = run_cmd([PY, "-I", str(SITE / "build_site.py")], cwd=ROOT, timeout=900)
    if r_bs.returncode:
        log("build_site failed: " + (r_bs.stderr or r_bs.stdout)[-300:].replace("\n", " | "))

    # Clean up temporary raw .replay files AND temporary replays/fine/*.jsonl.gz
    # (site/public/e/<gid>.bin already holds the smooth 0.25s gzipped copy, saving ~1 GB of cache!).
    for raw in downloaded_raw:
        raw.unlink(missing_ok=True)
    fine_dir = ROOT / "replays" / "fine"
    if fine_dir.is_dir():
        for fp in fine_dir.glob("*.jsonl.gz"):
            gid = fp.name.split(".")[0]
            if (pub_e_dir / f"{gid}.bin").exists():
                fp.unlink(missing_ok=True)

    log(
        f"ingest ({'hourly' if hourly else 'fast'}): changed_players={len(changed_pids)} "
        f"off_ladder={len(off_ladder_pids)} new_games={new_games} probed={len(to_probe)} "
        f"probed_changed={probed_changed} dl={len(downloaded_raw)} parsed_ev={ok_ev} parsed_fine={ok_fine}"
    )
    return len(downloaded_raw) + new_games + len(changed_pids) + probed_changed + added_days


# ---------------------------------------------------------------------------
# Stage 2: Hourly Stats API sync & 18 HOURLY builders
# ---------------------------------------------------------------------------
def sync_galwar(*, full_core: bool = False) -> int:
    token_file = os.environ.get("ZEROSPACE_STATS_TOKEN_FILE", "")
    if not token_file or not Path(token_file).is_file():
        log("sync_galwar skipped: ZEROSPACE_STATS_TOKEN_FILE not configured")
        return 0
    cmd = [PY, "-I", str(ROOT / "stats_api" / "sync.py")]
    if full_core:
        cmd.extend(["--tier", "core"])
    else:
        for tbl in GALWAR_TABLES:
            cmd.extend(["--table", tbl])
    try:
        r = run_cmd(cmd, cwd=ROOT, timeout=600 if full_core else 240)
    except subprocess.TimeoutExpired:
        log("sync_galwar skipped: timeout")
        return 0
    if r.returncode:
        log(f"sync_galwar failed (exit {r.returncode}): " + ((r.stderr or "") + (r.stdout or ""))[-240:].replace("\n", " | "))
        return 0
    m = re.search(r"\[sync\] DONE\b[^\n]*\bdl=(\d+)", r.stdout or "")
    dl = int(m.group(1)) if m else 0
    if dl > 0:
        log(f"sync_galwar downloaded {dl} updated parquet file(s)")
    return dl


def galwar_window() -> str:
    try:
        ss = json.loads((ROOT / "stats_api" / "sync_state.json").read_text(encoding="utf-8"))
        return str(ss.get("window_utc") or "")
    except Exception:
        return ""


def run_hourly_builders(st: dict[str, Any], *, sync_stats: bool) -> None:
    st["data_at"] = time.time()
    st["data_failed"] = []

    gw_dl = 0
    if sync_stats:
        # Run core tier once per day (04:00 UTC), Galactic War tables hourly
        now_utc = datetime.now(timezone.utc)
        do_core = now_utc.hour == 4 and st.get("core_sync_day") != now_utc.strftime("%Y-%m-%d")
        gw_dl = sync_galwar(full_core=do_core)
        if do_core:
            st["core_sync_day"] = now_utc.strftime("%Y-%m-%d")

    gw_win = galwar_window()
    coop_script = SITE / "next" / "build_coop_data.py"
    coop_sha = hashlib.sha256(coop_script.read_bytes()).hexdigest()[:12] if coop_script.exists() else ""
    need_coop_data = gw_dl > 0 or (bool(gw_win) and gw_win != st.get("gw_win")) or (bool(coop_sha) and coop_sha != st.get("coop_sha")) or not (NEXT / "d" / "coop.json").exists()

    builders = list(HOURLY)
    if need_coop_data and "build_coop_data.py" not in builders:
        pos = builders.index("build_coop_boards.py") if "build_coop_boards.py" in builders else len(builders)
        builders.insert(pos, "build_coop_data.py")

    timings: list[str] = []
    for name in builders:
        script = SITE / "next" / name
        if not script.exists():
            log(f"{name} skipped: not present")
            continue
        cmd = [PY, "-I", str(script)]
        # On Linux, build_cams.py must export existing camera tracks only (do not invoke Windows zsreplay.exe)
        if name == "build_cams.py" and os.name != "nt":
            cmd.append("--export")
        t0 = time.monotonic()
        try:
            r = run_cmd(cmd, cwd=SITE / "next", timeout=1200)
        except subprocess.TimeoutExpired:
            st["data_failed"].append(name)
            log(f"{name} timed out (>20 min)")
            continue
        dt = time.monotonic() - t0
        timings.append(f"{name[6:-3]}={dt:.1f}s")
        if r.returncode:
            st["data_failed"].append(name)
            tail = ((r.stderr or "") + "\n" + (r.stdout or ""))[-320:].replace("\n", " | ")
            log(f"{name} failed (exit {r.returncode}): {tail}")
        elif name == "build_coop_data.py":
            if gw_win:
                st["gw_win"] = gw_win
            if coop_sha:
                st["coop_sha"] = coop_sha

    log("hourly builders done: " + " ".join(timings))


def refresh_casts() -> None:
    script = SITE / "next" / "build_casts.py"
    if not script.exists():
        return
    try:
        r = run_cmd([PY, "-I", str(script), "--auto"], cwd=SITE / "next", timeout=300)
        if r.returncode:
            log("build_casts warning: " + (r.stderr or r.stdout)[-240:].replace("\n", " | "))
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"build_casts skipped: {type(exc).__name__}")


def downloads(games: dict[str, Any]) -> dict[str, str]:
    """gid -> player id for /dl/<gid> Cloudflare Function, excluding NEVER_LINK_IDS."""
    own = _never_link_ids()
    if not DB.exists():
        return {}
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        rows = con.execute(
            "SELECT g.gid, g.p1, g.p2 FROM games g JOIN replay_avail a ON a.gid = g.gid WHERE a.status = 302"
        ).fetchall()
    finally:
        con.close()
    d = {str(gid): next((p for p in (p2, p1) if p and p not in own), None) for gid, p1, p2 in rows}
    listed = {g["gid"] for g in games.get("games", [])}
    return {k: v for k, v in d.items() if v and k in listed}


def update_expired(st: dict[str, Any]) -> None:
    """Update next/public/d/dl.json for replays aged 9.5-14d that playzerospace dropped."""
    games_path = OLD / "games.json"
    if not games_path.exists():
        return
    games = json.loads(games_path.read_text(encoding="utf-8"))
    have = downloads(games)
    gone = set(st.get("dl_gone", []))
    now = datetime.now(timezone.utc)
    age = {g["gid"]: (now - datetime.fromisoformat(g["played"])).total_seconds() / 86400 for g in games["games"]}
    gone &= {k for k, a in age.items() if a < 15}
    if time.time() - st.get("dl_at", 0) > 3300:
        st["dl_at"] = time.time()
        ask = [k for k, a in age.items() if 9.5 < a < 14 and k in have and k not in gone][:140]

        def probe(gid: str) -> tuple[str, str]:
            try:
                r = run_cmd(
                    ["curl", "-s", "-m", "20", "-o", os.devnull, "-w", "%{http_code}", f"https://arrivalofthereplays.com/dl/{gid}"],
                    timeout=40,
                )
                return gid, r.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                return gid, ""

        with ThreadPoolExecutor(3) as ex:
            gone |= {k for k, code in ex.map(probe, ask) if code == "404"}
    st["dl_gone"] = sorted(gone)
    text = json.dumps({"x": sorted(k for k, a in age.items() if a < 14.5 and (k in gone or k not in have))}, separators=(",", ":"))
    p = NEXT / "d" / "dl.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists() or p.read_text(encoding="utf-8") != text:
        tmp = p.with_name("dl.json.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)


# ---------------------------------------------------------------------------
# Stage 3: Assemble site/live/dist, verify, scan, and deploy via Wrangler
# ---------------------------------------------------------------------------
def _put(src: Path, rel: str) -> int:
    dst = DIST / rel
    if dst.exists() and (dst.stat().st_mtime_ns, dst.stat().st_size) == (src.stat().st_mtime_ns, src.stat().st_size):
        return 0
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    return 1


def castcards() -> dict[str, list[str]]:
    try:
        cs = json.loads((NEXT / "d" / "casts.json").read_text(encoding="utf-8"))["casts"]
        return {c["id"]: [c["title"], " v ".join(p["name"] for p in c["p"] if p["name"]), c["map"] or ""] for c in cs}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def assemble(front: bool) -> tuple[int, dict[str, Any]]:
    games = json.loads((OLD / "games.json").read_text(encoding="utf-8"))
    want: dict[str, Path] = {}
    changed = 0
    for p in OLD.rglob("*"):
        rel = p.relative_to(OLD).as_posix()
        if p.is_file() and ".bak" not in p.name and not p.name.endswith((".tmp", ".part")) and (
            rel.startswith("e/")
            or rel in ("games.json", "stats.json")
            or rel.startswith("static/units/")
            or re.fullmatch(r"static/(map-[\w-]+\.jpg|units\.json)", rel)
        ):
            want[rel] = p
    if front:
        for p in NEXT.rglob("*"):
            if p.is_file() and ".bak" not in p.name and not p.name.endswith((".tmp", ".part")):
                rel = p.relative_to(NEXT).as_posix()
                if rel in ("d/clashes.json", "d/adoption.json", "d/heroes.json"):
                    continue
                want[rel] = p
    for rel, p in want.items():
        if p.suffix not in OK_EXTS:
            sys.exit(f"refused non-public extension: {rel}")
        if p.stat().st_size > 25 * 1024 * 1024:
            sys.exit(f"refused file over Cloudflare 25 MB limit: {rel}")
        changed += _put(p, rel)

    have_e = {p.stem for p in (DIST / "e").glob("*.bin")} if (DIST / "e").exists() else set()
    gone = [g["gid"] for g in games["games"] if g.get("replay") and g["gid"] not in have_e]
    if gone:
        sys.exit(f"listed game missing replay copy: {gone[:5]}")

    for p in list(DIST.rglob("*")):
        rel = p.relative_to(DIST).as_posix()
        if p.is_file() and rel not in want and rel not in ("_headers", "_routes.json", "404.html", "robots.txt") and (front or rel.startswith("e/")):
            p.unlink()
    if front:
        for d in sorted((p for p in DIST.rglob("*") if p.is_dir()), key=lambda x: len(x.parts), reverse=True):
            try:
                d.rmdir()
            except OSError:
                pass

    for name, text in (
        ("_headers", HEADERS),
        ("404.html", MISSING),
        ("robots.txt", ROBOTS),
        ("_routes.json", json.dumps({"version": 1, "include": ROUTES_INCLUDE, "exclude": []})),
    ):
        (DIST / name).write_text(text, encoding="utf-8", newline="\n")

    (LIVE / "downloads.json").write_text(json.dumps(downloads(games)), encoding="utf-8")
    (LIVE / "gids.json").write_text(json.dumps(sorted({g["gid"] for g in games["games"]})), encoding="utf-8")
    (LIVE / "cards.json").write_text(
        json.dumps({g["gid"]: [g["p1"], g["f1"], g["p2"], g["f2"], g["map"]] for g in games["games"]}),
        encoding="utf-8",
    )
    (LIVE / "castcards.json").write_text(json.dumps(castcards()), encoding="utf-8")
    return changed, games


def games_print() -> str:
    games = json.loads((OLD / "games.json").read_text(encoding="utf-8"))["games"]
    return hashlib.sha256(json.dumps(games, sort_keys=True).encode()).hexdigest()


def _file_sha256(path: Path) -> bytes:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.digest()


def front_print() -> str:
    """Content-based fingerprint of site/next/public + site/live/functions.
    Never hashes st_mtime_ns: ephemeral GitHub Actions checkouts give every file a fresh mtime."""
    files = [
        p
        for p in sorted(NEXT.rglob("*"))
        if p.is_file()
        and ".bak" not in p.name
        and not p.name.endswith((".tmp", ".part"))
        and p.relative_to(NEXT).as_posix() != "d/clashes.json"
    ]
    fn_files = [p for p in sorted((LIVE / "functions").rglob("*.js")) if p.is_file()]
    with ThreadPoolExecutor(4) as ex:
        digests = list(ex.map(_file_sha256, files))
    h = hashlib.sha256()
    for p, dig in zip(files, digests):
        h.update(p.relative_to(NEXT).as_posix().encode("utf-8"))
        h.update(b"\0")
        h.update(dig)
    for p in fn_files:
        h.update(b"FN:")
        h.update(p.relative_to(LIVE / "functions").as_posix().encode("utf-8"))
        h.update(b"\0")
        h.update(_file_sha256(p))
    return h.hexdigest()


def _meta_updated_ts() -> float:
    try:
        raw = json.loads((NEXT / "d" / "meta.json").read_text(encoding="utf-8")).get("updated")
        if raw:
            return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except Exception:
        pass
    return 0.0


def check_front() -> list[str]:
    bad: list[str] = []
    node = shutil.which("node")
    if node and (DIST / "static").exists():
        for p in (DIST / "static").glob("*.js"):
            mod = p.suffix == ".mjs" or re.search(rb"^\s*(import|export)\b", p.read_bytes()[:4000], re.M)
            if not mod and run_cmd([node, "--check", str(p)], timeout=60).returncode:
                bad.append("does not parse: " + p.name)
    idx = DIST / "index.html"
    if not idx.exists():
        bad.append("missing index.html")
    else:
        html_txt = idx.read_text(encoding="utf-8")
        for m in re.findall(r'(?:src|href)="(/static/[^"?]+)', html_txt):
            if not (DIST / m.lstrip("/")).exists():
                bad.append(f"missing ref: {m}")
    if (DIST / "d").exists():
        for p in (DIST / "d").rglob("*.json"):
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                bad.append(f"invalid json: {p.relative_to(DIST).as_posix()}")
    assets_file = DIST / "d" / "assets.json"
    if assets_file.exists():
        art = json.loads(assets_file.read_text(encoding="utf-8"))
        paths = set(re.findall(r'"(/?static/[^"]+\.(?:webp|png|jpg|svg))"', json.dumps(art)))
        bad += [f"missing asset: {m}" for m in sorted(paths) if not (DIST / m.lstrip("/")).exists()]
    return bad


def run_security_gates() -> tuple[int, list[tuple[str, list[str]]]]:
    """Mandatory pre-deploy privacy & secret scan: scan.py + SCAN_EXTRA_WORDS + assert_clean.py --strict-public."""
    sys.path.insert(0, str(LIVE))
    import scan as S  # type: ignore[import-not-found]

    extra = _extra_scan_words()
    pat_key = hashlib.sha1(S.KEY + repr(extra).encode()).hexdigest()
    seen = json.loads(CLEAN.read_text(encoding="utf-8")) if CLEAN.exists() else {}
    if seen.get("_pat") != pat_key:
        seen = {"_pat": pat_key}

    hits: list[tuple[str, list[str]]] = []
    n = 0
    jobs: list[tuple[str, str, Path]] = []
    for p in DIST.rglob("*"):
        if not p.is_file():
            continue
        n += 1
        rel = p.relative_to(DIST).as_posix()
        st = p.stat()
        sig = f"{st.st_mtime_ns}:{st.st_size}"
        if seen.get(rel) == sig:
            continue
        jobs.append((rel, sig, p))

    def scan_one(job: tuple[str, str, Path]) -> set[bytes]:
        path = job[2]
        found = set(S.one(path))
        if extra:
            raw = path.read_bytes()
            if raw[:2] == b"\x1f\x8b":
                try:
                    raw = raw[:200] + gzip.decompress(raw)
                except OSError:
                    pass
            low = (raw + b"\n" + path.name.encode("utf-8")).lower()
            found |= {w for w in extra if w in low}
        return found

    with ThreadPoolExecutor(4) as ex:
        for (rel, sig, _), found in zip(jobs, ex.map(scan_one, jobs)):
            if found:
                hits.append((rel, sorted(x.decode(errors="replace") for x in found)))
            else:
                seen[rel] = sig

    CLEAN.write_text(json.dumps(seen), encoding="utf-8")
    SEAL.write_text(json.dumps({"hits": len(hits), "files": n, "at": time.time()}), encoding="utf-8")

    # Second mandatory gate: stats_api/assert_clean.py --strict-public on dist/
    assert_clean = ROOT / "stats_api" / "assert_clean.py"
    if not assert_clean.exists():
        sys.exit("REFUSED: stats_api/assert_clean.py missing")
    r = run_cmd([PY, "-I", str(assert_clean), "--strict-public", "--json", str(DIST)], cwd=ROOT, timeout=600)
    if r.returncode != 0:
        try:
            rep = json.loads(r.stdout)
            for v in rep.get("violations", [])[:20]:
                hits.append((v.get("file", "dist"), [f"{v.get('rule')}: {v.get('detail')}"]))
        except Exception:
            hits.append(("assert_clean", [(r.stderr or r.stdout)[-300:]]))

    return n, hits


def deploy_wrangler() -> str:
    """Deploy site/live/dist + site/live/functions to Cloudflare Pages via wrangler."""
    project = os.environ.get("CLOUDFLARE_PAGES_PROJECT", "arrivalofthereplays").strip()
    branch = os.environ.get("CLOUDFLARE_PAGES_BRANCH", "main").strip()
    if not os.environ.get("CLOUDFLARE_API_TOKEN") or not os.environ.get("CLOUDFLARE_ACCOUNT_ID"):
        sys.exit("REFUSED: CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID must be set")

    wrangler = shutil.which("wrangler")
    cmd = (
        [wrangler, "pages", "deploy", "dist", f"--project-name={project}", f"--branch={branch}", "--commit-dirty=true"]
        if wrangler
        else ["npx", "--yes", "wrangler", "pages", "deploy", "dist", f"--project-name={project}", f"--branch={branch}", "--commit-dirty=true"]
    )
    r = run_cmd(cmd, cwd=LIVE, timeout=1800)
    combined = (r.stdout or "") + "\n" + (r.stderr or "")
    if r.returncode != 0:
        sys.exit(f"wrangler pages deploy failed (exit {r.returncode}): {combined[-800:]}")
    m = re.search(r"https://[a-z0-9.-]+\.pages\.dev", combined)
    return m.group(0) if m else f"https://{project}.pages.dev"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Linux / GitHub Actions updater for arrivalofthereplays.com")
    parser.add_argument("--mode", choices=("auto", "fast", "hourly", "deploy-only"), default="auto")
    parser.add_argument("--dry", action="store_true", help="Assemble and run all security gates, stop before deploy.")
    parser.add_argument("--force", action="store_true", help="Deploy even if games.json and front_print are unchanged.")
    parser.add_argument("--skip-ingest", action="store_true", help="Skip playzerospace.com ladder/replay polling.")
    parser.add_argument("--skip-stats-api", action="store_true", help="Skip stats_api/sync.py even if token is set.")
    parser.add_argument("--max-new-replays", type=int, default=25, help="Cap replays downloaded per run (default 25).")
    args = parser.parse_args(argv)

    parquet_before = _dir_sig([ROOT / "stats_api" / "parquet"])
    replays_before = _dir_sig([ROOT / "replays" / "events", OLD / "e"])
    state_before = _dir_sig([DB, STATE, SITE / "next" / "cache", NEXT / "d"])

    st: dict[str, Any] = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}

    do_hourly = args.mode == "hourly"
    if args.mode == "auto":
        data_at = float(st.get("data_at", 0))
        age = time.time() - data_at
        do_hourly = age >= 3600
        # Self-healing guard: if d/meta.json fell back to an older git snapshot than
        # state.json's data_at (e.g. cache miss/eviction), force an hourly rebuild so
        # a fast run can never overwrite live production with stale d/*.json.
        meta_ts = _meta_updated_ts()
        if not do_hourly and data_at > 0 and meta_ts < data_at - 300:
            log(
                f"stale d/meta.json detected (meta_ts={int(meta_ts)} < data_at={int(data_at)}); "
                "forcing hourly rebuild"
            )
            do_hourly = True

    ingest_changes = 0
    if args.mode != "deploy-only":
        if not args.skip_ingest:
            ingest_changes = ingest_replays(hourly=do_hourly, max_new_replays=args.max_new_replays)
        else:
            r_bs = run_cmd([PY, "-I", str(SITE / "build_site.py")], cwd=ROOT, timeout=900)
            if r_bs.returncode:
                log("build_site failed: " + (r_bs.stderr or r_bs.stdout)[-300:].replace("\n", " | "))

        # Keep fast replay drops going live immediately; if a new game just arrived and
        # data_at is < 2h old in auto mode (and d/meta.json is fresh), defer hourly rebuild.
        if args.mode == "auto" and do_hourly and (OLD / "games.json").exists():
            data_at = float(st.get("data_at", 0))
            meta_fresh = data_at > 0 and _meta_updated_ts() >= data_at - 300
            if meta_fresh and games_print() != st.get("fp") and (time.time() - data_at) < 7200:
                log("new replay detected: publishing fast first, deferring hourly rebuild to next run")
                do_hourly = False

        if do_hourly:
            run_hourly_builders(st, sync_stats=not args.skip_stats_api)
            try:
                update_expired(st)
            except Exception as exc:
                log(f"expired probe skipped: {type(exc).__name__}")
            refresh_casts()
            STATE.write_text(json.dumps(st), encoding="utf-8")

        # Always regenerate deterministic SEO HTML / sitemap.xml / llms.txt (~0.1s) after
        # both hourly builds (incl. refresh_casts) and fast runs so fast runs match hourly
        # runs byte-for-byte and stay in sync with cached d/*.json, games.json, and index.html.
        seo_script = SITE / "next" / "build_seo.py"
        if seo_script.exists() and (OLD / "games.json").exists():
            r_seo = run_cmd([PY, "-I", str(seo_script)], cwd=SITE / "next", timeout=120)
            if r_seo.returncode:
                log("build_seo warning: " + (r_seo.stderr or r_seo.stdout)[-240:].replace("\n", " | "))

    # Assemble + validate + security scan + deploy
    if not (OLD / "games.json").exists() and DB.exists():
        r_bs = run_cmd([PY, "-I", str(SITE / "build_site.py")], cwd=ROOT, timeout=900)
        if r_bs.returncode:
            log("build_site failed: " + (r_bs.stderr or r_bs.stdout)[-300:].replace("\n", " | "))
    if not (OLD / "games.json").exists():
        sys.exit("REFUSED: site/public/games.json missing (cache/seed not restored?)")

    seen_front = front_print()
    fp = games_print()
    changed_content = args.force or args.mode == "deploy-only" or fp != st.get("fp") or seen_front != st.get("front")
    deployed = False

    if not changed_content and not args.dry:
        log("no site changes detected; skipping deploy")
    else:
        changed_files, games = assemble(front=True)
        bad = check_front()
        if bad:
            log(f"REFUSED upload, check_front failed: {bad[:8]}")
            return 1
        n_scanned, hits = run_security_gates()
        if hits:
            log(f"REFUSED upload, security gate found {len(hits)} hit(s): {hits[:8]}")
            return 1
        if args.dry:
            log(f"DRY RUN CLEAN: {n_scanned} files scanned, {changed_files} changed, {len(games['games'])} games")
        else:
            addr = deploy_wrangler()
            st.update(fp=fp, front=seen_front, at=time.time(), address=addr)
            STATE.write_text(json.dumps(st), encoding="utf-8")
            deployed = True
            log(f"DEPLOYED: {n_scanned} files, {len(games['games'])} games -> {addr}")

    parquet_after = _dir_sig([ROOT / "stats_api" / "parquet"])
    replays_after = _dir_sig([ROOT / "replays" / "events", OLD / "e"])
    state_after = _dir_sig([DB, STATE, SITE / "next" / "cache", NEXT / "d"])
    state_changed = bool(do_hourly or deployed or ingest_changes > 0)

    _write_gh_output(
        {
            "parquet_changed": "true" if parquet_after != parquet_before else "false",
            "replays_changed": "true" if replays_after != replays_before else "false",
            "state_changed": "true" if state_changed else "false",
            "deployed": "true" if deployed else "false",
            "parquet_key": f"zs-parquet-{parquet_after}",
            "replays_key": f"zs-replays-{replays_after}",
            "state_key": f"zs-state-{state_after}",
        }
    )
    return 0


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
