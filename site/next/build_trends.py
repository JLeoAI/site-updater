"""Win and pick counts by day since 11 Aug 2026, for races, matchups, units, heroes and mercs: next/public/d/trends.json.

J, 28 Nov 2026: "winrates, and pick rates over time, with key markers for updates". Days, not rates, are written, so the page can
add them up into weeks or into the stretch between two updates. Sides come from unit_winrates.read(), the same reading the
unit tables use: ranked 1v1, 3+ minutes, mirrors count both sides. No player ids or names are written.

  python -I build_trends.py            build, then check itself against a straight count in matches.db
"""
import gzip
import json
import os
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
D = HERE / "public" / "d"
FROM = date(2026, 8, 11)
RACES = ("Grell", "Legion", "Protectorate", "Xol")
sys.path[:0] = [str(ROOT), str(HERE)]
sys.argv[1:] = []                             # unit_winrates reads argv as a day count
import build_clashes as BC                    # noqa: E402
import build_data as BD                       # noqa: E402
import unit_winrates as UW                    # noqa: E402

MERC = {"Arandi": "arandi", "Cha'Kru": "chakru", "Endari": "endari", "Free Corsairs": "free-corsairs", "Marran": "marran",
        "Valkaru": "valkaru"}


def flat(days):
    """{day: [n, w]} -> [day, n, w, day, n, w ...]"""
    return [x for d in sorted(days) for x in (d, *days[d])]


def build():
    sides, games, first, last, dropped = UW.read(FROM.isoformat())
    cat, _, objs = BC.catalogue()
    day = lambda iso: (date.fromisoformat(iso[:10]) - FROM).days
    cell = lambda: defaultdict(lambda: [0, 0])
    race, every, mu, use = defaultdict(cell), cell(), defaultdict(cell), defaultdict(cell)
    missing = defaultdict(int)
    for s, g in zip(sides, games):
        d, fac, opp, won, used = day(g["played"]), s[2], s[3], s[4], s[5]
        race[fac][d][0] += 1
        race[fac][d][1] += won
        if fac < opp:                         # a mirror has no winner race, and each other game is counted once, from here
            mu[f"{fac}-{opp}".lower()][d][0] += 1
            mu[f"{fac}-{opp}".lower()][d][1] += won
        for name, (grp, _) in used.items():
            if grp == "Mercs":
                if name not in MERC:
                    continue
                o = ("merc", MERC[name])
            else:
                f = BC.find(cat, name)
                if not f:
                    missing[name] += 1
                    continue
                o = (f["kind"], f["key"])
            c = use[(*o, fac)][d]
            c[0] += 1
            c[1] += won
    # Races by the race cards' own rule (a minute or more, scoreboard or not), so a week and the card above it can be added up; mirrors have no winner race.
    con = sqlite3.connect(f"file:{BD.DB}?mode=ro", uri=True, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    gs = [g for g in BD.clock([dict(r) for r in con.execute("SELECT * FROM games WHERE played>=? ORDER BY played DESC", (FROM.isoformat(),))])
          if g["p1_fac"] in RACES and g["p2_fac"] in RACES and (g["length_s"] or 0) >= BD.MIN_LEN]
    con.close()
    nm, race = defaultdict(cell), defaultdict(cell)
    for g in gs:
        for fac, opp, won in ((g["p1_fac"], g["p2_fac"], bool(g["p1_won"])), (g["p2_fac"], g["p1_fac"], not g["p1_won"])):
            c = race[fac][day(g["played"])]
            c[0] += 1
            c[1] += won
            if fac != opp:
                c = nm[fac][day(g["played"])]
                c[0] += 1
                c[1] += won
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "from": FROM.isoformat(), "to": last[:10],
           "notes": ["Ranked 1v1 games we hold: races a minute or longer, units, heroes and mercenaries 3 minutes or longer with a scoreboard.",
                     "A unit is picked when it is in that side's ten biggest damage dealers, the only units the scoreboard lists. "
                     "A unit made but doing little damage is not counted.",
                     "Win rates are who won, not why: better players may pick a unit more.", "Race and matchup win rates leave mirrors out."],
           "race": {r: {"sides": flat(race[r]), "games": flat(nm[r])} for r in RACES},
           "matchup": {k: flat(v) for k, v in sorted(mu.items())}, "unit": {}, "hero": {}, "merc": {}}
    for (kind, key, fac), v in sorted(use.items()):
        out[kind].setdefault(key, {})[fac] = flat(v)
    text = json.dumps(out, separators=(",", ":"), ensure_ascii=False)
    tmp = D / "trends.json.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, D / "trends.json")
    print(json.dumps({"sides": len(sides), "days": day(last) + 1, "units": len(out["unit"]), "heroes": len(out["hero"]), "mercs": len(out["merc"]),
                      "dropped": dict(dropped), "unnamed": dict(missing), "kb": len(text.encode()) // 1024,
                      "gz_kb": len(gzip.compress(text.encode())) // 1024}, ensure_ascii=False))
    return out, sides, games


def check(out, sides):
    """Two independent counts. Exits 1 on a mismatch."""
    bad = []
    con = sqlite3.connect(f"file:{ROOT / 'matches.db'}?mode=ro", uri=True, timeout=30)
    for r in RACES:
        # straight from the games table; a length taken from the replay can put a game either side of the minute
        n, w = con.execute("""SELECT COUNT(*), SUM(CASE WHEN p1_fac=:r THEN p1_won ELSE 1-p1_won END) FROM games g
            WHERE played>=:d AND length_s>=60 AND (p1_fac=:r)<>(p2_fac=:r)
            AND p1_fac IN ('Grell','Legion','Protectorate','Xol') AND p2_fac IN ('Grell','Legion','Protectorate','Xol')""",
                           {"r": r, "d": FROM.isoformat()}).fetchone()
        a = out["race"][r]["games"]
        ours, won = sum(a[1::3]), sum(a[2::3])
        print(f"{r}: ours {won}/{ours} = {100 * won / ours:.1f}%, straight count {w}/{n} = {100 * w / n:.1f}%")
        if abs(ours - n) > 0.01 * n or abs(won / ours - w / n) > 0.01:
            bad.append(r)
    for name, kind, key in (("Stinger", "unit", "stinger"), ("Thrall", "unit", "thrall"), ("Kraegar", "hero", "hero-kraegar")):
        n = sum(name in s[5] for s in sides)
        m = sum(sum(v[1::3]) for v in out[kind][key].values())
        print(name, n, m)
        if n != m:
            bad.append(name)
    if bad:
        sys.exit(f"MISMATCH {bad}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    o, s, _ = build()
    check(o, s)
