"""Mercenary companies beside the races: next/public/d/mercs.json, from the replay cache build_data.py leaves.

  python -I build_mercs.py      (after build_data.py)

A side hires one set of mercenaries a game. Use counts every side. Wins leave out games where both sides hired the same company, which
have no winning company. Wins are left out under 10 games. Players are only ever counted.
"""
import json
import site
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Support running under `python -I` when duckdb lives in user site-packages.
try:
    import duckdb  # noqa: F401
except ImportError:
    _usp = site.getusersitepackages()
    if _usp and _usp not in sys.path:
        sys.path.append(_usp)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STATS_API_DIR = ROOT / "stats_api"
sys.path[:0] = [str(HERE), str(STATS_API_DIR)]
sys.argv[1:] = []
import build_data as BD    # noqa: E402
import db as stats_db      # noqa: E402

S1_START = "2026-10-03"
TRACKED_MERCS = ("Arandi", "Endari", "Free Corsairs", "Marran", "Valkaru")
RACES_4 = ("Grell", "Legion", "Protectorate", "Xol")


def build_parquet_matrix():
    """Query full 1v1 ladder Faction x Mercenary x Opponent matrix from local DuckDB views."""
    con = stats_db.connect(memory_limit="1500MB", threads=4)
    try:
        rows = con.execute(
            """
            WITH clean_m AS (
                SELECT match_key
                FROM v_pvp_1v1
                GROUP BY 1
                HAVING COUNT(*) = 2 AND COUNT(DISTINCT player_key) = 2
            ),
            sides AS (
                SELECT
                    a.match_key,
                    a.played_on,
                    a.faction,
                    b.faction AS opp_faction,
                    a.subfaction AS merc,
                    b.subfaction AS opp_merc,
                    a.won,
                    (a.tier_bucket != 'Unranked') AS is_t100
                FROM clean_m cm
                JOIN v_pvp_1v1 a ON cm.match_key = a.match_key
                JOIN v_pvp_1v1 b ON a.match_key = b.match_key AND a.player_key != b.player_key
                WHERE a.faction IN ('Grell', 'Legion', 'Protectorate', 'Xol')
                  AND b.faction IN ('Grell', 'Legion', 'Protectorate', 'Xol')
                  AND a.subfaction IN ('Arandi', 'Endari', 'Free Corsairs', 'Marran', 'Valkaru')
            )
            SELECT
                faction,
                merc,
                opp_faction,
                (merc = opp_merc) AS same_merc,
                (played_on >= DATE '2026-10-03') AS is_s1,
                is_t100,
                COUNT(*) AS games,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins
            FROM sides
            GROUP BY 1, 2, 3, 4, 5, 6
            """
        ).fetchall()

        meta = con.execute(
            """
            SELECT COUNT(DISTINCT match_key), MIN(played_on), MAX(played_on)
            FROM v_pvp_1v1
            WHERE subfaction IN ('Arandi', 'Endari', 'Free Corsairs', 'Marran', 'Valkaru')
            """
        ).fetchone()
    finally:
        con.close()

    def agg_split(pred):
        # overall: total picks + non-mirror wins/games for clean WR
        ov_picks = Counter()
        ov_nm_g = Counter()
        ov_nm_w = Counter()
        # byFaction: (fac, merc) -> [games, wins] (all games & non-mirror merc)
        by_fac = defaultdict(lambda: [0, 0])
        # byMatchup: (fac, merc, opp_fac) -> [games, wins]
        by_mu = defaultdict(lambda: [0, 0])

        for fac, merc, opp_fac, same_merc, is_s1, is_t100, g, w in rows:
            if not pred(is_s1, is_t100):
                continue
            gi, wi = int(g), int(w)
            ov_picks[merc] += gi
            if not same_merc:
                ov_nm_g[merc] += gi
                ov_nm_w[merc] += wi
            by_fac[(fac, merc)][0] += gi
            by_fac[(fac, merc)][1] += wi
            by_mu[(fac, merc, opp_fac)][0] += gi
            by_mu[(fac, merc, opp_fac)][1] += wi

        tot_sides = sum(ov_picks.values())
        overall = {}
        for m in TRACKED_MERCS:
            g_tot = ov_picks[m]
            g_nm = ov_nm_g[m]
            w_nm = ov_nm_w[m]
            overall[m] = {
                "games": g_tot,
                "wr": round(100.0 * w_nm / g_nm, 1) if g_nm >= 15 else None,
                "pickShare": round(100.0 * g_tot / tot_sides, 1) if tot_sides else 0.0,
            }

        by_faction_out = {}
        for fac in RACES_4:
            f_map = {}
            for m in TRACKED_MERCS:
                g_f, w_f = by_fac[(fac, m)]
                if g_f >= 15:
                    f_map[m] = {"games": g_f, "wr": round(100.0 * w_f / g_f, 1)}
            by_faction_out[fac] = f_map

        by_matchup_out = {}
        for fac in RACES_4:
            fm_map = {}
            for m in TRACKED_MERCS:
                o_map = {}
                for opp in RACES_4:
                    g_m, w_m = by_mu[(fac, m, opp)]
                    if g_m >= 15:
                        o_map[opp] = {"games": g_m, "wr": round(100.0 * w_m / g_m, 1)}
                if o_map:
                    fm_map[m] = o_map
            by_matchup_out[fac] = fm_map

        return {
            "totalSides": tot_sides,
            "overall": overall,
            "byFaction": by_faction_out,
            "byMatchup": by_matchup_out,
        }

    return {
        "from": str(meta[1]) if meta and meta[1] else None,
        "to": str(meta[2]) if meta and meta[2] else None,
        "season1From": S1_START,
        "totalMatches": int(meta[0] or 0) if meta else 0,
        "note": "Cha'Kru is absent from full ladder match subfaction records (recorded as unset), so Cha'Kru stats remain sourced from analyzed replays.",
        "splits": {
            "allTime": agg_split(lambda is_s1, is_t100: True),
            "season1": agg_split(lambda is_s1, is_t100: bool(is_s1)),
            "top100": agg_split(lambda is_s1, is_t100: bool(is_t100)),
            "ladder": agg_split(lambda is_s1, is_t100: not bool(is_t100)),
        },
    }


class Rec:
    def __init__(self):
        self.w = self.n = self.use = 0
        self.who = Counter()

    def out(self, *more):
        d = BD.wn(self.w, self.n, self.who) if self.who else BD.wn(self.w, self.n, players=0)
        return {**d, "use": self.use} if "use" in more else d


def main():
    now = datetime.now(timezone.utc)
    con = sqlite3.connect(f"file:{BD.DB}?mode=ro", uri=True, timeout=60, isolation_level=None)
    con.row_factory = sqlite3.Row
    games = BD.clock([dict(r) for r in con.execute("SELECT * FROM games ORDER BY played DESC")])
    games = [g for g in games if g["p1_fac"] in BD.RACES and g["p2_fac"] in BD.RACES and (g["length_s"] or 0) >= BD.MIN_LEN]
    F = BD.Files()
    S = BD.rows_of(games, BD.replays(con, F, True))
    con.close()
    pairs = defaultdict(list)
    for s in S:
        pairs[s["gid"]].append(s)
    pairs = [p for p in pairs.values() if len(p) == 2 and p[0]["merc"] and p[1]["merc"]]
    monday = lambda iso: (lambda d: d - timedelta(days=d.weekday()))(date.fromisoformat(iso[:10])).isoformat()
    tot, by, vs, wk = (defaultdict(Rec) for _ in range(4))
    un = defaultdict(Rec)
    race_sides, week_sides = defaultdict(int), defaultdict(int)
    for p in pairs:
        for s, o in (p, p[::-1]):
            m, week = s["merc"], monday(s["played"])
            race_sides[s["race"]] += 1
            week_sides[week] += 1
            cells = [tot[m], by[m, s["race"]], wk[m, week]]
            for c in cells:
                c.use += 1
            mir = o["merc"] == m
            if not mir:
                cells.append(vs[m, o["merc"]])
                for c in cells:
                    c.n += 1
                    c.w += s["won"]
                    c.who[s["pid"]] += 1
            for c in {c for c in s["spawn"] if c in BD.ARMY and F.race(c)[1] == m}:
                u = un[m, c]
                u.use += 1
                if not mir:
                    u.n += 1
                    u.w += s["won"]
                    u.who[s["pid"]] += 1
    weeks = sorted(week_sides)
    out = {}
    for m in sorted(tot, key=lambda m: -tot[m].use):
        out[BD.slug(m)] = {
            "name": m, **tot[m].out("use"),
            "by": {r: {**by[m, r].out("use"), "sides": race_sides[r]} for r in BD.RACES},
            "vs": {BD.slug(o): vs[m, o].out() for o in tot if o != m and vs[m, o].n},
            "weeks": [[w, wk[m, w].use, *([wk[m, w].w, wk[m, w].n] if wk[m, w].n >= BD.MIN_N else [None, wk[m, w].n])] for w in weeks],
            "units": sorted(({"key": F.key(c), "name": F.name(c), **u.out("use")} for (mm, c), u in un.items() if mm == m),
                            key=lambda u: -u["use"])}
    for a in out:
        for b in out[a]["vs"]:
            if a < b:
                BD.even(out[a]["vs"], b, out[b]["vs"], a)
    days = sorted(p[0]["played"][:10] for p in pairs)
    assert sum(c["use"] for c in out.values()) == 2 * len(pairs)
    for a in out:
        for b, v in out[a]["vs"].items():
            x = out[b]["vs"][a]
            assert v["n"] == x["n"] and ("w" not in v or "w" not in x or v["w"] + x["w"] == v["n"])
    pm = build_parquet_matrix()
    BD.save("mercs.json", {"from": days[0], "to": days[-1], "games": len(pairs), "sides": 2 * len(pairs), "weeks": [[w, week_sides[w]] for w in weeks],
                           "notes": ["Games with a replay. A side hires one set of mercenaries a game.", "Use counts every side. Wins leave out games where both sides hired the same mercenaries.",
                                     "Wins are left out under 10 games. Who won, not why."], "companies": out, "parquetMatrix": pm}, now)
    print(json.dumps({k: [c["use"], c.get("w"), c["n"], c["players"], [(u["name"], u["use"]) for u in c["units"]]] for k, c in out.items()}))
    print("parquetMatrix:", pm["totalMatches"], "matches | splits:", {k: v["totalSides"] for k, v in pm["splits"].items()})
    print(weeks, [week_sides[w] for w in weeks])


if __name__ == "__main__":
    main()
