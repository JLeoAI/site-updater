"""Which games have a downloadable replay. A 404 is re-checked on every run while the game is inside `since`:
the live poller probes minutes after a game ends, before the replay is uploaded (27 Nov: 38 of 40 such 404s were there later).
 Writes table replay_avail(gid, uploader, status) in matches.db.
python -I replays/avail.py [limit] [since]   (top-50-on-the-day games first, newest first)"""
import sqlite3, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
DB = Path(__file__).resolve().parents[1] / "matches.db"
UA = {"User-Agent": "ArrivalOfTheReplays-bot/1.0"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def probe(pid, gid):
    url = f"https://playzerospace.com/player/replay?id={pid}&gid={gid}&ver=1"
    for wait in (0, 2, 4):
        time.sleep(wait)
        try:
            r = OPENER.open(urllib.request.Request(url, headers=UA), timeout=30)
            return r.status
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 404):
                return e.code
        except Exception:
            pass
    return -1


def check(row):
    gid, p1, p2 = row
    for pid in (p1, p2):
        s = probe(pid, gid)
        if s in (200, 302):
            return gid, pid, s
    return gid, None, s


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    since = sys.argv[2] if len(sys.argv) > 2 else "2026-10-18"
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS replay_avail(gid TEXT PRIMARY KEY, uploader TEXT, status INT)")
    top = "(SELECT 1 FROM ladder_daily d WHERE d.day=substr(g.played,1,10) AND d.pos<=50 AND d.pid IN (g.p1,g.p2))"
    rows = con.execute(f"""SELECT g.gid,g.p1,g.p2 FROM games g JOIN graphs USING(gid)
      WHERE g.played>=? AND g.gid NOT IN (SELECT gid FROM replay_avail WHERE status IN (200, 302))
      ORDER BY EXISTS{top} DESC, g.played DESC LIMIT ?""", (since, limit)).fetchall()
    with ThreadPoolExecutor(4) as ex:
        for gid, up, s in ex.map(check, rows):
            con.execute("INSERT OR REPLACE INTO replay_avail VALUES(?,?,?)", (gid, up, s))
    con.commit()
    print(con.execute("SELECT status, count(*) FROM replay_avail GROUP BY status").fetchall())


if __name__ == "__main__":  # importable by cloud updater
    main()
