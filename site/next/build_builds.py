"""d/build/<gid>.json: both sides' build order of every replay, with the Build Lab command for each step.

Side 0 is player 1. One file: {updated, build, sides: [{race, until, steps, unmapped, left_out}]}
  step      {t, key, name, cmd, n, ts?, est?, why?}   t = when it was paid, seconds. Identical steps in a row are one with n and ts.
            cmd null = the Lab has no command for it; why says what it is. est = the time is worked out, not read:
            queued units and calls show when they came out, so their start is that less the build time (checked on bank
            drops: 217 games, design/lab-data.md).
  unmapped  {name: count} of the steps with cmd null
  left_out  counts of orders that were given but are not steps: cancelled (left the queue with nothing made),
            unfinished (still queued at the end), and free pieces that came by themselves.
Incremental: a replay is read again only when its file, the Lab's data or VERSION changes.

  python -I build_builds.py [--all]
"""
import gzip
import hashlib
import json
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab_common as L  # noqa: E402

B, O = L.B, L.O
OUT = L.HERE / "public" / "d" / "build"
STATE = L.HERE / "cache" / "lab_builds.json"
EVENTS = B.EVENTS
VERSION = 7
RACE_CODE = {1: "Protectorate", 2: "Grell", 3: "Legion", 4: "Xol"}
MORPHS = {"Building_PlatformTurret_C", "Building_Platform_Vision_C"}
NO_STEP = O.SKIP | {"Building_Grell_TunnelNetwork_C", "Legion_DreadnaughtPlatform1X_C", "Legion_TerrorTankPlatform1X_C"}
ADDON = {"Legion_DreadnaughtTurretAA_2_C", "Legion_TerrorTank_GunEnhancer_C", "Turret_Legion_MP_GattlingGun_C",
         "Legion_Dreadnaught_BombBay2_C", "Legion_Dreadnought_CommandModule_C", "Legion_TerrorFlameTurret_C",
         "Legion_DreadnaughtShieldGenerator_C", "Legion_TerrorTankShieldGenerator_C", "Legion_TerrorTankGatlingGun_C"}
FREE = {"Building_Grell_Cultivator_HarvesterSpawn_C": "free, from a Gatherer"}
WHY = {"hero": "the Lab has no heroes for this race", "addon": "an add-on to a vehicle", "other": "not in the Lab",
       "defender": "the Lab turns one Cultivator only", "research": "not in the Lab"}
GONE = {"Corrosive Secretion", "Thermal Carapace", "Cardiovascular Boost", "Coagulated Membrane"}   # nobody after 23 Nov
ECHO_COPY_HP = 60          # a real Echo starts at 125 or more, a copy at 30 to 36
XOL_RAW = {"Troop_Xol_Rumbler_C", "Troop_Xol_Xyther_C", "Troop_Xol_Spectron_C", "Troop_Xol_Echo_C"}
_R = None


def tools():
    global _R
    if _R is None:
        F = B.Files()
        _R = F, {k: L.Race(n, F) for k, n in L.races().items()}
    return _R


def near(a, b, d=60):
    return abs(a[0] - b[0]) < d and abs(a[1] - b[1]) < d


def side_steps(race, ev, length):
    """The ordered events of one player -> (steps, left_out). A step is [t, cls, cmd or None, est, why]."""
    F, R = tools()
    r = R[race]
    steps, left = [], Counter()
    prod, spawns, places, batch, lastcall = {}, defaultdict(list), [], Counter(), {}
    research, defender = {}, False
    for e in ev:
        t, k = e["t"], e["ev"]
        if k == "produce":
            prod.setdefault((e["item"], e["id"]), {}).setdefault(e["state"], t)
        elif k == "research":
            research.setdefault(e["item"], []).append((t, e["state"]))
        elif e.get("kind") == "building" and e["cls"] not in NO_STEP and t > 1:
            cls, at = e["cls"], (e["x"], e["y"])
            armed = O.ARMED.get(cls)
            if armed:
                cmd, span = "Morph Expansion Turret", 25
            elif cls in FREE:
                steps.append([t, cls, None, 0, FREE[cls]])
                continue
            elif cls in ADDON:
                steps.append([t, cls, None, 0, WHY["addon"]])
                continue
            elif cls not in MORPHS and O.COMPANION.search(cls):
                continue
            else:
                cmd = r.match(cls, ("Build", "Morph", "Research"))
                span = r.done(cmd)[1] if cmd else 60
            # a building shows again when it completes, at the same spot: not a second order
            old = next((p for p in places if p[0] == cls and near(p[1], at)), None)
            if old and (not old[3] or t - old[2] <= span + 6):
                continue
            if old:
                places.remove(old)
            places.append([cls, at, t, None, e["id"]])
            travel = float(r.commands[cmd].findtext("WorkerTravelTime") or 0) if cmd else 0
            why = None if cmd else WHY["other"]
            if cmd == "Research Cultivator Defender":
                if defender:
                    cmd, why = None, WHY["defender"]
                defender = True
            steps.append([max(0, t - travel), cls, cmd, 0, why])
        elif k == "gone":
            for p in places:
                if p[4] == e["id"]:
                    p[3] = t
        elif e["cls"] in B.HEROES:
            spawns[e["cls"]].append(t)
        elif e.get("kind") == "unit" and e["cls"].startswith("Troop_"):
            cls = e["cls"]
            if cls == "Troop_Xol_Echo_C" and (e.get("hp") or 999) < ECHO_COPY_HP:
                left["free"] += 1
                continue
            spawns[cls].append(t)
            cmd = r.match(cls, ("Call", "Merge")) or (r.match(cls, ("Build",)) if race == "Xol" and cls in XOL_RAW else None)
            if cmd:
                count = r.done(cmd)[2]
                if t - lastcall.get(cmd, -10) > .6:
                    batch[cmd] = 0
                if batch[cmd] % count == 0:
                    steps.append([t, cls, cmd, 1, None])
                batch[cmd] += 1
                lastcall[cmd] = t
    own = {c for c in spawns if r.match(c, ("Call", "Merge"))} | (XOL_RAW if race == "Xol" else set())
    for (cls, _), st in sorted(prod.items(), key=lambda x: x[1].get("queued", 0)):
        if cls in NO_STEP or "queued" not in st or cls in own:
            continue
        cmd = r.match(cls, ("Build", "Merge"))
        dur = r.done(cmd)[1] if cmd else F.exact.get(cls, {}).get("time")
        timed = isinstance(dur, (int, float))
        end = st.get("end")
        if end is None:
            left["unfinished" if not timed or st["queued"] + dur >= length - 3 else "cancelled"] += 1
            continue
        got = min(spawns[cls], key=lambda s: abs(s - end), default=None)
        if got is None or abs(got - end) > .6:
            if cls in B.HEROES and end - st["queued"] > 5:       # a hero who died comes back without a new spawn
                steps.append([st["queued"], cls, None, 0, "hero brought back"])
            elif cls in B.WORKERS and 59 <= end - st["queued"] <= 61:   # comes with a base: 60 s, never paid for
                left["free"] += 1
            else:
                left["cancelled"] += 1
            continue
        spawns[cls].remove(got)
        at = max(st["queued"], end - dur) if timed else st["queued"]
        steps.append([at, cls, cmd, 1, None if cmd else WHY["hero" if cls in B.HEROES else "other"]])
    for cls, rows in research.items():
        if not any(s == "queued" for _, s in rows):
            continue                                   # unlocked by a building or a talent point, never ordered
        cmd, at = r.match(cls, ("Research",)), None
        span = r.done(cmd)[1] if cmd else F.ri.get(cls, {}).get("time") or 60
        for t, s in rows:
            if s == "queued":
                if at is not None:
                    left["cancelled"] += 1
                at = t
            elif s == "started" and at is not None:
                at = t
            elif s in ("done", "end") and at is not None:
                if any(x == "done" and abs(y - t) < 1 for y, x in rows):
                    steps.append([at, cls, cmd, 0, None if cmd else WHY["research"]])
                else:
                    left["cancelled"] += 1
                at = None
        if at is not None:
            if at + span >= length - 3:
                steps.append([at, cls, cmd, 0, None if cmd else WHY["research"]])
            else:
                left["cancelled"] += 1
    steps.sort(key=lambda s: s[0])
    return steps, left


def read(path):
    """One event file -> ({Steam id, for matching only: (race, events)}, length)"""
    sides, hp, mine, who = {}, {}, {}, {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        meta = json.loads(next(fh))
        length = meta.get("length") or 0
        for p in (meta.get("summary") or {}).get("P") or []:
            if not p.get("AI") and p.get("F") in RACE_CODE:
                who[p["N"]] = str(p["S"])
                sides[str(p["S"])] = [RACE_CODE[p["F"]], []]
        for line in fh:
            h = line[:60]
            if '"spawn"' in h or '"produce"' in h or '"research"' in h:
                e = json.loads(line)
                s = who.get(e.get("player"))
                if s and (e.get("cls") or e.get("item")):
                    sides[s][1].append(e)
                    if e["ev"] == "spawn":
                        mine[e["id"]] = s
                        if e["cls"] == "Troop_Xol_Echo_C":
                            hp[e["id"]] = e
            elif '"death"' in h or '"destroy"' in h:
                e = json.loads(line)
                if e["id"] in mine:
                    sides[mine[e["id"]]][1].append({"t": e["t"], "ev": "gone", "id": e["id"]})
            elif hp and '"hp"' in h:
                e = json.loads(line)
                if e["id"] in hp:
                    hp.pop(e["id"])["hp"] = e["hp"]
    return sides, length


def rows_of(steps):
    F, _ = tools()
    rows, un = [], Counter()
    for t, cls, cmd, est, why in steps:
        t = round(t, 1)
        cls = O.ARMED.get(cls, cls)
        name = "Expansion turret" if cmd == "Morph Expansion Turret" else F.name(cls) or O.name_of(cls, "")[0]
        if cmd is None:
            un[name] += 1
            why = "gone since the 23 Nov update" if name in GONE else why
        last = rows[-1] if rows else None
        if last and last["name"] == name and last["cmd"] == cmd:
            last.setdefault("ts", [last["t"]]).append(t)
            last["n"] += 1
            continue
        rows.append({"t": t, "key": F.key(cls), "name": name, "cmd": cmd, "n": 1,
                     **({"est": 1} if est else {}), **({"why": why} if why else {})})
    return rows, un


def one(job):
    path, gid, p1, p2 = job
    try:
        sides, length = read(path)
    except (OSError, EOFError, ValueError, StopIteration):
        return gid, None
    if set(sides) != {p1, p2}:
        return gid, None
    out = []
    for pid in (p1, p2):
        race, ev = sides[pid]
        steps, left = side_steps(race, ev, length)
        rows, un = rows_of(steps)
        out.append({"race": race, "until": round(length, 1), "steps": rows, "unmapped": dict(un), "left_out": dict(left)})
    return gid, out


def main():
    import sqlite3
    now = datetime.now(timezone.utc)
    OUT.mkdir(parents=True, exist_ok=True)
    code = L.XML.read_bytes() + Path(__file__).read_bytes() + (L.HERE / "lab_common.py").read_bytes()
    tag = f"{VERSION}:{hashlib.sha1(code).hexdigest()[:10]}"
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    con = sqlite3.connect(f"file:{B.DB.as_posix()}?mode=ro", uri=True)
    pids = {g: (str(a), str(b)) for g, a, b in con.execute("SELECT gid,p1,p2 FROM games")}
    jobs, keys, skipped = [], {}, []
    for p in sorted(EVENTS.glob("*.jsonl.gz")):
        gid = p.name.split(".")[0]
        if gid not in pids:
            skipped.append(gid)
            continue
        st = p.stat()
        keys[gid] = f"{tag}:{st.st_size}:{int(st.st_mtime)}"
        fresh = state.get(gid, {}).get("k") == keys[gid] and ((OUT / f"{gid}.json").exists() or state[gid].get("bad"))
        if "--all" in sys.argv or not fresh:
            jobs.append((str(p), gid, *pids[gid]))
    print(f"{len(keys)} replays, {len(jobs)} to read, {len(skipped)} without a ladder game", flush=True)
    if jobs:
        with ProcessPoolExecutor(max_workers=6) as ex:
            for gid, sides in ex.map(one, jobs, chunksize=6):
                if not sides:
                    state[gid] = {"k": keys[gid], "bad": 1}
                    continue
                B.save(f"build/{gid}.json", {"build": L.BUILD, "sides": sides}, now, quiet=True)
                state[gid] = {"k": keys[gid], "s": [{"race": s["race"], "n": sum(x["n"] for x in s["steps"]),
                                                     "est": sum(x["n"] for x in s["steps"] if x.get("est")),
                                                     "un": s["unmapped"], "left": s["left_out"]} for s in sides]}
        state = {g: v for g, v in state.items() if g in keys}
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
        tmp.replace(STATE)
    tot = defaultdict(lambda: dict(sides=0, steps=0, worked_out=0, unmapped=Counter(), left_out=Counter()))
    for v in state.values():
        for s in v.get("s", []):
            q = tot[s["race"]]
            q["sides"] += 1
            q["steps"] += s["n"]
            q["worked_out"] += s["est"]
            q["unmapped"].update(s["un"])
            q["left_out"].update(s["left"])
    B.save("build/summary.json", {"build": L.BUILD, "replays": sum(1 for v in state.values() if v.get("s")),
                                  "unreadable": sum(1 for v in state.values() if v.get("bad")),
                                  "races": {r: {**q, "unmapped_steps": sum(q["unmapped"].values()),
                                                "unmapped": dict(q["unmapped"].most_common()),
                                                "left_out": dict(q["left_out"])} for r, q in sorted(tot.items())}}, now)
    for r, q in sorted(tot.items()):
        u = sum(q["unmapped"].values())
        print(f"{r:13} {q['sides']:4} sides {q['steps']:6} steps, {u} without a command ({100 * u / max(1, q['steps']):.1f}%): "
              f"{q['unmapped'].most_common(8)}; left out {dict(q['left_out'])}")


if __name__ == "__main__":
    main()
