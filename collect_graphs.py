"""Fetch each game's Graphs page (unit breakdown + timeline) into matches.db.

The page embeds the game's data as JSON: per-player scoreboard with a unit
breakdown, and timeline rows (army value, supply, income, XP). Stored raw in
table graphs(gid, data); games already stored are skipped.

Usage: python -I collect_graphs.py [days]   (default 30)
"""
import json
import re
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))  # -I drops the script dir
from collect import BASE, DB, WORKERS, get

BLOB_RE = re.compile(r'JSON\.parse\((".*?")\)', re.S)


def graphs(pid, gid):
    page = get(f"{BASE}player/graphs?id={pid}&gid={gid}")
    m = BLOB_RE.search(page)
    return json.loads(json.loads(m.group(1))) if m else None


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS graphs(gid TEXT PRIMARY KEY, data TEXT)")
    todo = con.execute("SELECT gid, p1, p2 FROM games WHERE played >= ? AND gid NOT IN (SELECT gid FROM graphs)",
                       (since,)).fetchall()
    print(f"{len(todo)} games to fetch", flush=True)

    def one(row):
        # Graphs live only under the player who uploaded them, so try both sides.
        gid, *pids = row
        err = None
        for pid in pids:
            try:
                return gid, graphs(pid, gid)
            except Exception as e:
                err = e
        print(f"  skip {gid}: {err}", flush=True)
        return gid, None

    done = missing = 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for gid, data in ex.map(one, todo):
            done += 1
            if data is None:
                missing += 1
            else:
                con.execute("INSERT OR REPLACE INTO graphs VALUES (?, ?)", (gid, json.dumps(data)))
            if done % 100 == 0:
                con.commit()
                print(f"  {done}/{len(todo)}", flush=True)
    con.commit()
    print(f"stored {done - missing}, no data {missing}")


if __name__ == "__main__":
    main()
