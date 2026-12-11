"""Control towers for the site: d/tw/<gid>.json, who holds each tower and how far each capture has got, from the raw replay.

  py build_towers.py [--all | --again]     incremental, 40 at a time; --all does every one that is missing, --again reads every replay anew. Needs the raw replays: run before any is deleted.

The replay carries one NovaTowerBonusDefault_C per tower: its place, OwningTeam (-1 nobody), LastTeamOnSite, CurrentCaptureBar (0 to
10) and CaptureState (0 nobody's and empty, 1 filling, 2 draining, 3 held, 4 both sides on it).
File: {"tw": [{"x", "y", "own": [[t, team] ...], "bar": [[t, 0 to 10, whose, contested] ...]}]}. Team is the number in the replay's own header: 0 is a team, -1 is nobody.
"""
import copy
import gzip
import json
import os
import struct
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "replays" / "py"))
RAW, OUT = ROOT / "replays" / "raw", HERE / "public" / "d" / "tw"
WORKERS, TOL = 3, .35          # a worker is new for each replay, so that memory is given back


def thin(p):
    """Ramer-Douglas-Peucker on [t, value, whose, contested]: a change of whose or contested is always kept."""
    keep = [0] + [i for i in range(1, len(p)) if p[i][2:] != p[i - 1][2:] for i in (i - 1, i)] + [len(p) - 1]
    keep = sorted(set(keep))
    out = set(keep)
    stack = list(zip(keep, keep[1:]))
    while stack:
        a, b = stack.pop()
        best, at = TOL, None
        for i in range(a + 1, b):
            v = p[a][1] + (p[b][1] - p[a][1]) * (p[i][0] - p[a][0]) / ((p[b][0] - p[a][0]) or 1)
            if abs(v - p[i][1]) > best:
                best, at = abs(v - p[i][1]), i
        if at is not None:
            out.add(at)
            stack += [(a, at), (at, b)]
    return [p[i] for i in sorted(out)]


def one(path):
    import ue4rep as ue
    import zsreplay as zs
    tw = {}

    class G(zs.Game):
        def attach(s, rf, cache, con):
            class E(dict):
                def __missing__(d, i):
                    d[i] = ue.ExportGroup(f"unidentified_{i}", 0)
                    return d[i]
            cache.groups = E(cache.groups)
            super().attach(rf, cache, con)

        def spawn(s, t, ch, guid, arch, loc, rot):
            r = super().spawn(t, ch, guid, arch, loc, rot)
            a = s.actors.get(guid)
            if a and a.cls == "NovaTowerBonusDefault_C" and loc:
                tw[guid] = dict(x=round(loc[0]), y=round(loc[1]), own=[], bar=[], last=-1, st=0, v=0.0, o=-1)
            return r

        def rep(s, t, a, grp, props, is_actor):
            w = tw.get(getattr(a, "guid", None)) if is_actor else None
            if w is None:
                return
            hit = False
            for h, v in props:
                n = grp.exports.get(h)
                y = copy.copy(v)
                try:
                    if n == "OwningTeam":
                        w["o"] = struct.unpack("<i", struct.pack("<I", y.bits(32)))[0]
                    elif n == "LastTeamOnSite":
                        w["last"] = struct.unpack("<i", struct.pack("<I", y.bits(32)))[0]
                    elif n == "CurrentCaptureBar":
                        w["v"] = round(y.f32(), 2)
                    elif n == "CaptureState":
                        w["st"] = y.bits(y.left())
                    else:
                        continue
                    hit = True
                except Exception:
                    return
            if not hit:
                return
            if not w["own"] or w["own"][-1][1] != w["o"]:
                w["own"].append([round(t, 1), w["o"]])
            b = w["bar"]
            whose = w["o"] if w["o"] >= 0 else b[-1][2] if w["last"] < 0 and w["v"] > 0 and b else w["last"]
            if b and t - b[-1][0] > 1:            # sent only while it moves: it stood still until just now
                b.append([round(t - .3, 1), *b[-1][1:]])
            b.append([round(t, 1), w["v"], whose, int(w["st"] == 4)])

    g = G(lambda o: None)
    try:
        ue.run(ue.ReplayFile(str(path)), g)
    except Exception as e:
        return path.name.split(".")[0], None, repr(e)[:80]
    rows = []
    for w in tw.values():
        rows.append(dict(x=w["x"], y=w["y"], own=[e for e in w["own"] if e[1] >= 0 or e is not w["own"][0]], bar=thin(w["bar"]) if w["bar"] else []))
    return path.name.split(".")[0], rows, None


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    listed = {f.stem for f in (HERE.parent / "public" / "e").glob("*.bin")}
    raw = {p.name.split(".")[0]: p for p in RAW.glob("*.replay*")}
    again = "--again" in sys.argv
    todo = [raw[g] for g in sorted(listed) if g in raw and (again or not (OUT / f"{g}.json").exists() or (OUT / f"{g}.json").stat().st_size < 5)]
    if "--all" not in sys.argv and not again:     # the hourly run: new games, and at most a few minutes of old ones
        todo = todo[-40:]
    made, bad = 0, []
    with ProcessPoolExecutor(WORKERS, max_tasks_per_child=1) as ex:
        for gid, rows, err in ex.map(one, todo, chunksize=1):
            if err or not rows:
                bad.append((gid, err or "no towers"))
                continue
            tmp = OUT / f"{gid}.part"
            tmp.write_text(json.dumps({"tw": rows}, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, OUT / f"{gid}.json")
            made += 1
    for g in listed:                              # no raw replay held, or none readable: an empty file, so the page's ask is answered
        if (g not in raw or any(g == b[0] for b in bad)) and not (OUT / f"{g}.json").exists():
            (OUT / f"{g}.json").write_text("{}", encoding="utf-8")
    print("towers: made", made, "no file", len(bad), bad[:6], "of", len(listed))


if __name__ == "__main__":
    main()
