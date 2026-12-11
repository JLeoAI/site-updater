"""Gzip plain replays/events/<gid>.jsonl files (the dashboard poller wrote these until 23 Nov 2026) into <gid>.jsonl.gz,
which counters.py and most analysis scripts read; 109 of 575 games were missing from every fight page before this ran.
A file is converted only when it is complete (its last line is whole JSON) and untouched for 2 minutes; the plain file is
removed once the .gz reads back with the same lines.  python -I replays/gzip_events.py   (daily.py runs it)"""
import gzip, json, os, time
from pathlib import Path

EVENTS = Path(__file__).resolve().parent / "events"


def lines(p):
    op = gzip.open if p.name.endswith(".gz") else open
    with op(p, "rt", encoding="utf-8") as fh:
        return fh.read().splitlines()


def main():
    done = kept = 0
    for p in sorted(EVENTS.glob("*.jsonl")):
        gz = p.with_name(p.name + ".gz")
        if time.time() - p.stat().st_mtime < 120:
            kept += 1
            continue
        L = lines(p)
        try:
            json.loads(L[-1])
        except (IndexError, ValueError):
            kept += 1                                  # half-written: leave it
            continue
        if not gz.exists():
            part = gz.with_name(gz.name + ".part")
            with gzip.open(part, "wt", encoding="utf-8", newline="\n", compresslevel=6) as fh:
                fh.write("\n".join(L) + "\n")
            os.replace(part, gz)
        if lines(gz) == L:
            p.unlink()
            done += 1
        else:
            kept += 1
    print(f"gzipped {done} event files, left {kept}")


if __name__ == "__main__":
    main()
