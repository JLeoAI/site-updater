"""ZeroSpace ranked 1v1 collector.

Pulls the top 500 from the rankings API, then each player's public match
history (the site shows only the newest 25 per player), then one hop out to
their opponents to recover older games. Every game is stored once by game id
in matches.db, so running this daily builds history beyond the 25-game cap.

Usage: python -I collect.py [--hop-limit N]
"""
import html
import json
import re
import sqlite3
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://playzerospace.com/"
UA = {"User-Agent": "ArrivalOfTheReplays-bot/1.0"}
DB = Path(__file__).with_name("matches.db")
WORKERS = 4

ROW_RE = re.compile(r'<div class="pm-row (pm-win|pm-loss)[^"]*">(.*?)</div>\s*(?=<div class="pm-row|<div class="profile-pager|$)', re.S)
MAP_RE = re.compile(r'<span class="pm-map">.*?<span>(.*?)</span>', re.S)
MODE_RE = re.compile(r'<span class="pm-mode">(.*?)</span>')
ME_RE = re.compile(r'<span class="me" data-pid="(\d+)">(.*?)</span>\s*<i>(.*?)</i>')
OPP_RE = re.compile(r'<a data-pid="(\d+)" href="/player\?id=\d+">(.*?)</a>\s*<i>(.*?)</i>')
WHEN_RE = re.compile(r'class="pm-when" title="([^"]+)"')
GID_RE = re.compile(r'gid=(\d+)')
LEN_RE = re.compile(r'<span class="pm-len">(?:(\d+)m )?(\d+)s</span>')


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            # A 404 is final (e.g. graphs exist only under the uploader's id); don't retry it.
            if i == tries - 1 or getattr(e, "code", None) == 404:
                raise
            time.sleep(2 * (i + 1))


def rankings():
    rows = []
    for page in range(1, 11):
        d = json.loads(get(f"{BASE}api/rankings?board=Ldr_MMR_1v1&season=current&league=&faction=&page={page}"))
        rows += d["Rows"]
        if page >= d.get("PageCount", 1):
            break
    return rows


def history(pid):
    """Parse one player's newest 25 ranked 1v1 games."""
    page = get(f"{BASE}player?id={pid}&mode=1v1")
    games = []
    for result, body in ROW_RE.findall(page):
        mode = MODE_RE.search(body)
        me, opp, when, gid = ME_RE.search(body), OPP_RE.search(body), WHEN_RE.search(body), GID_RE.search(body)
        if not (mode and me and opp and when and gid) or mode.group(1).strip() != "Ranked 1v1":
            continue
        ln = LEN_RE.search(body)
        secs = (int(ln.group(1) or 0) * 60 + int(ln.group(2))) if ln else None
        ts = datetime.strptime(when.group(1), "%b %d, %Y %H:%M UTC").replace(tzinfo=timezone.utc)
        mp = MAP_RE.search(body)
        games.append({
            "gid": gid.group(1), "played": ts.isoformat(), "map": html.unescape(mp.group(1)) if mp else "",
            "length_s": secs,
            "p1": me.group(1), "p1_name": html.unescape(me.group(2)), "p1_fac": html.unescape(me.group(3)),
            "p2": opp.group(1), "p2_name": html.unescape(opp.group(2)), "p2_fac": html.unescape(opp.group(3)),
            "p1_won": 1 if result == "pm-win" else 0,
        })
    return games


def store(con, games, seen_from):
    for g in games:
        # One row per game, players in id order so both sides' copies match.
        if g["p1"] > g["p2"]:
            g = {**g, "p1": g["p2"], "p1_name": g["p2_name"], "p1_fac": g["p2_fac"],
                 "p2": g["p1"], "p2_name": g["p1_name"], "p2_fac": g["p1_fac"], "p1_won": 1 - g["p1_won"]}
        con.execute("""INSERT OR IGNORE INTO games VALUES (:gid,:played,:map,:length_s,:p1,:p1_name,:p1_fac,
                       :p2,:p2_name,:p2_fac,:p1_won)""", g)
    # oldest = how far back this player's own 25-game page reaches; if it is
    # past the report window (or n < 25), their record for that window is complete.
    oldest = min((g["played"] for g in games), default=None)
    con.execute("INSERT OR REPLACE INTO crawled VALUES (?,?,?,?)",
                (seen_from, datetime.now(timezone.utc).isoformat(), len(games), oldest))


def main():
    hop_limit = int(sys.argv[sys.argv.index("--hop-limit") + 1]) if "--hop-limit" in sys.argv else 3000
    con = sqlite3.connect(DB)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS games(gid TEXT PRIMARY KEY, played TEXT, map TEXT, length_s INT,
        p1 TEXT, p1_name TEXT, p1_fac TEXT, p2 TEXT, p2_name TEXT, p2_fac TEXT, p1_won INT);
    CREATE TABLE IF NOT EXISTS crawled(pid TEXT PRIMARY KEY, at TEXT, n INT, oldest TEXT);
    CREATE TABLE IF NOT EXISTS ladder(snap TEXT, pos INT, pid TEXT, name TEXT, mmr INT, wins INT, losses INT,
        top_faction TEXT, PRIMARY KEY(snap,pid));
    """)
    if "oldest" not in [r[1] for r in con.execute("PRAGMA table_info(crawled)")]:
        con.execute("ALTER TABLE crawled ADD COLUMN oldest TEXT")
    snap = datetime.now(timezone.utc).date().isoformat()
    rows = rankings()
    con.executemany("INSERT OR REPLACE INTO ladder VALUES (?,?,?,?,?,?,?,?)",
                    [(snap, r["Position"], r["SteamID"], r["Name"], r["MMR"], r.get("Wins"), r.get("Losses"),
                      r.get("TopFaction")) for r in rows])
    con.commit()
    print(f"ladder: {len(rows)} players")

    def crawl(pids, label):
        done = 0
        with ThreadPoolExecutor(WORKERS) as ex:
            for pid, games in zip(pids, ex.map(lambda p: (p, safe_history(p)), pids)):
                games = games[1]
                if games is not None:
                    store(con, games, pid)
                done += 1
                if done % 50 == 0:
                    con.commit()
                    print(f"  {label}: {done}/{len(pids)}", flush=True)
        con.commit()

    top = [r["SteamID"] for r in rows]
    crawl(top, "top 500")
    # One hop: opponents of the top 100, most frequent first.
    top100 = set(top[:100])
    q = """SELECT opp, COUNT(*) c FROM (
             SELECT p2 opp FROM games WHERE p1 IN ({0}) UNION ALL SELECT p1 FROM games WHERE p2 IN ({0}))
           WHERE opp NOT IN (SELECT pid FROM crawled WHERE at >= ?) GROUP BY opp ORDER BY c DESC""".format(
        ",".join("?" * len(top100)))
    hop = [r[0] for r in con.execute(q, [*top100, *top100, snap])][:hop_limit]
    crawl(hop, "opponents")
    n = con.execute("SELECT COUNT(*) FROM games").fetchone()[0]
    print(f"games in db: {n}")


def safe_history(pid):
    try:
        return history(pid)
    except Exception as e:
        print(f"  skip {pid}: {e}", flush=True)
        return None


if __name__ == "__main__":
    main()
