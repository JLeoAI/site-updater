"""Smooth playback copies for the replay viewer: every raw replay -> replays/fine/<gid>.jsonl.gz with a unit position
every 0.25 s instead of every 1.0 s (about twice the size of the normal event file, ~0.5 MB a game).

J, 27 Nov 2026: "I want like higher fps but sped up ... so units move smoothly but fast". Only the viewer reads these
(server.py /events/<gid>.jsonl?fine=1); every analysis keeps reading replays/events at 1.0 s, so no result changes.
python -I replays/make_fine.py [workers]   skips games already done; the nightly runs it after the reader."""
import os, re, sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW, FINE = HERE / "raw", HERE / "fine"
STEP = 0.25
sys.path.insert(0, str(HERE / "py"))


def one(src):
    import zsreplay as z
    gid = re.sub(r"\.replay(\.gz)?$", "", src.name)
    out = FINE / f"{gid}.jsonl.gz"
    part = FINE / f"{gid}.jsonl.gz.part"
    try:
        z.convert(str(src), str(part), STEP)
        os.replace(part, out)
        return gid, None
    except Exception as e:
        part.unlink(missing_ok=True)
        return gid, f"{type(e).__name__}: {e}"


def main():
    FINE.mkdir(exist_ok=True)
    workers = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    done = {p.name.split(".")[0] for p in FINE.glob("*.jsonl.gz")}
    todo = sorted(p for p in RAW.iterdir() if re.search(r"\.replay(\.gz)?$", p.name) and p.name.split(".")[0] not in done)
    bad = []
    with ProcessPoolExecutor(workers) as ex:
        for gid, err in ex.map(one, todo):
            if err:
                bad.append(f"{gid} {err}")
    print(f"fine copies: {len(todo) - len(bad)} new, {len(bad)} failed, {len(done) + len(todo) - len(bad)} in all", bad[:5])


if __name__ == "__main__":
    main()
