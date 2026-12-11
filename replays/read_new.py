"""Read every saved replay that has no events yet (the daily fetch brings these; the dashboard poller only reads games it found).
Hard-links them into replays/new/, runs the reader's folder mode into events/ (<gid>.jsonl.gz), then removes the links.
python -I replays/read_new.py   (standalone replay reader)"""
import os, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW, EVENTS, NEW = HERE / "raw", HERE / "events", HERE / "new"


def has_events(gid):
    return (EVENTS / f"{gid}.jsonl.gz").exists() or (EVENTS / f"{gid}.jsonl").exists()


todo = [p for p in sorted(RAW.glob("*.replay*")) if p.name.endswith((".replay", ".replay.gz"))
        and not has_events(p.name.split(".")[0])]
if not todo:
    print("read 0 new replays"); sys.exit(0)
NEW.mkdir(exist_ok=True)
for p in todo:
    link = NEW / p.name
    if not link.exists():
        os.link(p, link)
EVENTS.mkdir(exist_ok=True)
r = subprocess.run([sys.executable, "-I", str(HERE / "py" / "zsreplay.py"), str(NEW), str(EVENTS)],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
failed = [l for l in r.stdout.splitlines() if "FAILED" in l]
for p in NEW.iterdir():
    p.unlink()
NEW.rmdir()
print(f"read {len(todo) - len(failed)} new replays, {len(failed)} failed" + (f": {failed[:3]}" if failed else ""))
