"""Hands of the replays analysis/slow/hands.jsonl does not hold yet, one line a replay, by the same code (analysis/slow/extract.py one()).

  python -I profile_hands.py [most replays to read, 80 if not said]     -> profile_hands.jsonl beside the replay cache

build_profiles.py calls update() itself. A replay that cannot be read is written down with its error and not tried again.
"""
import importlib.util
import json
import sys
from concurrent.futures import ProcessPoolExecutor

sys.dont_write_bytecode = True
from pathlib import Path   # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import profile_sides as PS   # noqa: E402


def one(gid):
    s = importlib.util.spec_from_file_location("slow_extract", PS.ROOT / "analysis" / "slow" / "extract.py")
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m.one(gid)


def update(most=80):
    have = set()
    for p in PS.HANDS:
        if p.exists():
            with p.open(encoding="utf-8") as f:
                have |= {json.loads(x)["gid"] for x in f}
    # a replay without its camera track yet would lose its camera habits for good: it waits
    todo = [g for g in sorted(p.name.split(".")[0] for p in PS.B.EVENTS.glob("*.jsonl.gz")) if g not in have and (PS.ROOT / "replays" / "cams" / f"{g}.json.gz").exists()][-most:]
    if not todo:
        return 0
    with ProcessPoolExecutor(2) as ex, PS.HANDS[0].open("a", encoding="utf-8") as f:
        for r in ex.map(one, todo):
            f.write(json.dumps(r) + "\n")
            f.flush()
    return len(todo)


if __name__ == "__main__":
    print(update(int(sys.argv[1]) if len(sys.argv) > 1 else 80), "replays read")
