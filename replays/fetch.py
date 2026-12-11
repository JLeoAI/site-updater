"""Download every available replay (replay_avail status 302) into replays/raw/<gid>.replay, skipping ones already saved.
Replays stay on the site about 19 days (27 Nov: 8 Nov still there, 7 Nov gone); run daily.  python -I replays/fetch.py [workers]"""
import shutil, sqlite3, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
HERE = Path(__file__).resolve().parent
RAW = HERE / "raw"
RAW.mkdir(exist_ok=True)
UA = {"User-Agent": "ArrivalOfTheReplays-bot/1.0"}
MIN_FREE = 25e9  # replays are about 35 MB each; stop well before the disk fills


def get(row):
    gid, pid = row
    out = RAW / f"{gid}.replay"
    if (out.exists() and out.stat().st_size > 1_000_000) or (RAW / f"{gid}.replay.gz").exists():
        return gid, "have"  # .replay.gz = saved and compressed after reading
    if shutil.disk_usage(RAW).free < MIN_FREE:
        return gid, "skipped: disk below 25 GB free"
    url = f"https://playzerospace.com/player/replay?id={pid}&gid={gid}&ver=1"
    for wait in (0, 2, 4):
        time.sleep(wait)
        try:
            b = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120).read()
            if b[:4] == b"\x7f\xe2\xa2\x1c":
                tmp = out.with_suffix(".part")
                tmp.write_bytes(b)
                tmp.replace(out)
                return gid, "ok"
            return gid, "not a replay"
        except Exception as e:
            err = str(e)
            if getattr(e, "code", None) == 404:  # a 404 is final
                break
    return gid, "fail " + err


def main():
    con = sqlite3.connect(HERE.parent / "matches.db")
    rows = con.execute("SELECT r.gid, r.uploader FROM replay_avail r JOIN games g USING(gid) WHERE r.status=302 ORDER BY g.played DESC").fetchall()
    n = {}
    with ThreadPoolExecutor(int(sys.argv[1]) if len(sys.argv) > 1 else 3) as ex:
        for gid, s in ex.map(get, rows):
            k = s.split()[0]
            n[k] = n.get(k, 0) + 1
            if k not in ("ok", "have"):
                print(gid, s, flush=True)
    print(n)


if __name__ == "__main__":  # importable by cloud updater
    main()
