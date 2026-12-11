"""The scoreboard lists only each side's top 10 units by damage; for units in analysis/units_made.py with scoreboard_ok
False, "used" here is wrong. Use analysis/units_made.py for units made.

Win rate per unit and hero, for each faction, ranked 1v1 games in the last <days> days (J, 18 Nov: "winrates per
unit, and for heroes, and for all units etc. and what percent of that races games we see that unit"; "only games
played last 30 days"). Each player-side of a game is one sample; mirror games count both sides.
A unit counts as used when it is in that side's scoreboard, which lists only each player's top 10 by damage.
Writes unit_winrates.html and unit_winrates_artifact.html (the claude.ai artifact).  python -I unit_winrates.py [days]
analysis/meta.py imports read(), stat(), gap_of() and z2(); importing writes nothing.

Fixes after the 18 Nov audit (scratchpad audit_b): colour only gaps a 95% test says aren't chance; a merc unit or hero
is measured among sides that picked its company; a row several races use compares each side with its own race;
top 50 is the rank on the day the game was played; race win rates leave mirrors out."""
import html, json, math, sqlite3, sys
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from matchup import ALIAS, INFO, LOOK, SKIP, cost, slug

HERE = Path(__file__).parent
DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 30
FACS = ("Grell", "Legion", "Protectorate", "Xol")
MAINS = {f.lower() for f in FACS}
since = (datetime.now(timezone.utc) - timedelta(days=DAYS)).strftime("%Y-%m-%d")
con = sqlite3.connect(HERE / "matches.db")

GROUPS = ("Mercs", "Heroes", "T1 units", "T2 units", "T3 and up", "No tier listed")
MERC = {"arandi": "Arandi", "chakru": "Cha'Kru", "endari": "Endari", "free-corsairs": "Free Corsairs", "marran": "Marran", "valkaru": "Valkaru"}
FEW = 10
MIN_LEN = 180   # games under 3 minutes are leavers and disconnects
# Spawned or summoned, never built, and Krag'vorn always comes with Kraegar (audit 18 Nov)
NOT_BUILT = {"Arkanid", "Boomer", "Sol Invictus", "Emperor Projection", "Awoken Hollow", "Valkaru Beast", "Krag'vorn"}
# A merc building names the company when no merc unit or hero made the side's top 10
MERC_PREFIX = (("Marran", "marran"), ("Valkaru", "valkaru"), ("Cha'Kru", "chakru"), ("Corsair", "free-corsairs"),
               ("Endari", "endari"), ("Arandi", "arandi"))


def tier(name):
    """(group, exact tier when it isn't a plain T1/T2/T3) from the unit library; T0 counts as T1, T1.5 as T1, T2.5 as T2."""
    t = (INFO.get(slug(name)) or {}).get("tier") or ""
    g = {"T0": 1, "T1": 1, "T1.5": 1, "T2": 2, "T2.5": 2}.get(t, 3 if t else None)
    return (GROUPS[g + 1] if g else GROUPS[5]), ("" if t in ("T1", "T2", "T3", "") else t)


# J, 18 Nov: "show me winrate tables for top 50 players only, and then for outside top 50 please, like a toggle".
# A side is top 50 when that player was 50th or better on the daily top-100 ladder of the day the game was played
# (today's rank misassigned 23% of top-50 sides).
TOP = 50
DAILY = defaultdict(dict)
for day, pos, pid in con.execute("SELECT day,pos,pid FROM ladder_daily"):
    DAILY[datetime.strptime(day, "%d %b %Y").strftime("%Y-%m-%d")][str(pid)] = pos
DAYS_K = sorted(DAILY)


def rank_on(played, pid):
    """Ladder position on the latest daily snapshot on or before the game's day; None when outside the top 100."""
    return DAILY[DAYS_K[max(bisect_right(DAYS_K, played[:10]) - 1, 0)]].get(str(pid))


top = lambda r: r is not None and r <= TOP
VIEWS = (("All players", lambda r, o: True), (f"Top {TOP}", lambda r, o: top(r)),
         (f"Top {TOP} vs top {TOP}", lambda r, o: top(r) and top(o)), (f"Outside top {TOP}", lambda r, o: not top(r)))
OWNER = {}   # name -> owner in the unit library (a main race or a merc company slug)


def read(since):
    """Every usable side of a ranked game played on or after since: (SIDES, GAME, first, last, DROPPED).
    SIDES rows are (rank, opponent's rank, faction, opponent faction, won, {name: (group, exact tier)},
    [(name, dealt, taken, spent)]); GAME[i] describes SIDES[i]'s game (gid, played, map, length, scoreboard names).
    analysis/meta.py imports this."""
    SIDES, GAME, first, last, DROPPED = [], [], None, None, Counter()
    for gid, mp, played, ln, p1, n1, f1, p2, n2, f2, w1, data in con.execute(
            "SELECT gid,map,played,length_s,p1,p1_name,p1_fac,p2,p2_name,p2_fac,p1_won,x.data FROM games g JOIN graphs x USING(gid) WHERE played>=?", (since,)):
        if n1 == n2:
            continue
        if ln is not None and ln < MIN_LEN:
            DROPPED["under 3 minutes"] += 1; continue
        first, last = min(first or played, played), max(last or played, played)
        humans = [s for s in json.loads(data).get("Score", []) if not s.get("Bot") and s["Name"] not in ("Jungle", "Relaxed A.I.", "PLAYER")]
        sc = {s["Name"]: s for s in humans}
        # The scoreboard can cut a ladder name ("D@rk Chicken Masalah TristarCie" plays as "D@rk Chicken Masalah"):
        # with two humans, the one that isn't the other player is this one
        if len(humans) == 2:
            for a, b in ((n1, n2), (n2, n1)):
                if a not in sc and b in sc:
                    sc[a] = next(h for h in humans if h["Name"] != b)
        r1, r2 = rank_on(played, p1), rank_on(played, p2)
        for r, o, n, f, of, won, on in ((r1, r2, n1, f1, f2, w1, n2), (r2, r1, n2, f2, f1, 1 - w1, n1)):
            if f not in FACS or n not in sc:
                continue
            side = _side(sc[n])
            if side is None:   # nothing on the list resolves (an untranslated client): unknown, not "used nothing"
                DROPPED["no unit name recognised"] += 1; continue
            SIDES.append((r, o, f, of, won) + side)
            GAME.append(dict(gid=gid, played=played, map=mp, len=ln, pid=p1 if n == n1 else p2,
                             board=sc[n]["Name"], oboard=sc[on]["Name"] if on in sc else None))
    return SIDES, GAME, first, last, DROPPED


def _side(score):
    """({name: (group, exact tier)}, [(name, dealt, taken, spent)]) for one scoreboard entry; None when no name resolves."""
    used, mercs, dmg, bldg, known = {}, Counter(), [], Counter(), 0
    for u in score["Units"]:
        k = ALIAS.get(u["Name"].strip(), u["Name"].strip())
        k = (INFO.get(slug(k)) or {}).get("name") or k   # one spelling per unit ("Arandi-Asterion" is Arandi Asterion)
        hit = LOOK.get(slug(k))
        if not hit:
            bldg.update(o for pre, o in MERC_PREFIX if k.startswith(pre))
            continue
        known += 1
        if k in SKIP or k in NOT_BUILT:
            continue
        owner, kind = hit[0][0], hit[0][1]
        OWNER[k] = owner
        if owner not in MAINS and (kind == "hero" or u["Created"]):
            mercs[owner] += u["Created"] or 1
        c = cost(k)[0]
        if c and u["Created"]:
            dmg.append((k, u["Damage"], u["Absorbed"], c * u["Created"]))
        if kind == "hero":
            used[k] = ("Heroes", "")
        elif kind == "unit" and u["Created"]:
            used[k] = tier(k)
    if not known:
        return None
    merc = MERC.get((mercs or bldg).most_common(1)[0][0]) if (mercs or bldg) else "No merc"
    used[merc] = ("Mercs", "")
    return used, dmg


def homes(SIDES):
    """Which races a race's own unit or hero belongs to, decided once over every player so it doesn't change between
    views: its home race, plus any race that uses it in 5+ sides and 5%+ of its sides (Grell picks Mera; a stray
    mislabel doesn't make a unit shared)."""
    _n, _by = Counter(f for _, _, f, *_ in SIDES), defaultdict(Counter)
    for _, _, f, _, _, used, _ in SIDES:
        for k in used:
            _by[k][f] += 1
    HOME = {}
    for k, by in _by.items():
        if OWNER.get(k) in MAINS:
            HOME[k] = sorted({OWNER[k].title()} | {f for f, c in by.items() if c >= 5 and c >= 0.05 * _n[f]}, key=FACS.index)
    return HOME


SIDES, GAME, first, last, DROPPED = read(since)
HOME = homes(SIDES)


def load(keep):
    """Fill sides, races and DMG with the sides whose ranks pass keep."""
    global sides, races, DMG
    sides, races = defaultdict(list), []
    DMG = defaultdict(lambda: [0.0, 0.0, 0.0])   # (faction, name) -> damage dealt, damage taken, resources spent
    for r, o, f, of, won, used, dmg in SIDES:
        if not keep(r, o):
            continue
        sides[f].append((won, used))
        races.append((f, of, won))
        for k, a, b, c in dmg:
            d = DMG[(f, k)]
            d[0] += a; d[1] += b; d[2] += c


def pct(xs):
    return 100 * sum(xs) / len(xs) if xs else None


def base_of(k, f):
    """The sides k could appear in, by race; f is a race (race tab) or None (All races)."""
    o = OWNER.get(k)
    company = MERC.get(o) if o and o not in MAINS else None
    facs = [f] if f else (HOME.get(k) or list(FACS))
    return {g: [(w, u) for w, u in sides[g] if company is None or company in u] for g in facs}, company


def gap_of(pools, k):
    """(gap in points, z): sides using k against the same pool's sides without it, pooled over pools weighted by uses.
    analysis/meta.py passes its own pools (race and game-length band, race and army lead at 8:00)."""
    gap = var = wsum = 0.0
    for p in pools.values():
        y = [w for w, u in p if k in u]
        x = [w for w, u in p if k not in u]
        if y and x:
            a, b = sum(y) / len(y), sum(x) / len(x)
            q = (sum(y) + sum(x)) / (len(y) + len(x))
            gap += len(y) * (a - b); var += len(y) ** 2 * q * (1 - q) * (1 / len(y) + 1 / len(x)); wsum += len(y)
    gap = 100 * gap / wsum if wsum else None
    z = (gap / 100 * wsum / math.sqrt(var)) if wsum and var else 0
    return gap, z


def stat(k, f):
    """The numbers in one table row (see row); analysis/meta.py imports this."""
    pools, company = base_of(k, f)
    n = sum(len(p) for p in pools.values())
    yes = [w for p in pools.values() for w, u in p if k in u]
    g, wy = len(yes), pct(yes)
    gap, z = gap_of(pools, k)
    wn = wy - gap if gap is not None else None
    tone = "few" if g < FEW else "good" if z >= 1.96 else "bad" if z <= -1.96 else ""
    dmg = [sum(DMG[(r, k)][i] for r in pools) for i in range(3)]
    return dict(pools=pools, company=company, n=n, g=g, wy=wy, wn=wn, gap=gap, z=z, tone=tone, seen=100 * g / n, dmg=dmg)


def row(k, exact, grp, f):
    """One table row. Win % not used and the gap compare each side with sides of its own race (and, for a merc unit or
    hero, of its own company); colour shows only a gap a 95% test says isn't chance."""
    st = stat(k, f)
    pools, company, n, g, wy, wn, gap, tone, seen, dmg = (st[x] for x in ("pools", "company", "n", "g", "wy", "wn", "gap", "tone", "seen", "dmg"))
    of = (f'of {company} picks' if company else
          f'of {n}' + ('' if f else ' ' + ("all" if len(pools) == 4 else " + ".join(x.replace("Protectorate", "Prot") for x in pools))))
    label = html.escape(k) + (f' <small>{exact}</small>' if exact else '')
    if f:
        race = ''
    elif len(pools) > 1 or company or grp == "Mercs":
        by = Counter(r for r, p in pools.items() for _, u in p if k in u)
        race = '<td><span class="mix">' + " · ".join(f"{r} {c}" for r, c in sorted(by.items(), key=lambda t: (-t[1], FACS.index(t[0])))) + '</span></td>'
    else:
        race = f'<td>{next(iter(pools))}</td>'
    return seen, (f'<tr class="{tone}"><td>{label}</td>{race}'
                  f'<td class="n seen"><span class="bar" style="--w:{seen:.0f}"></span>{seen:.0f}% <small>{of}</small></td>'
                  f'<td class="n">{g}</td><td class="n">{wy:.0f}%</td><td class="n">{"-" if wn is None else f"{wn:.0f}%"}</td>'
                  f'<td class="n gap">{"-" if gap is None else "0" if abs(gap) < 0.5 else f"{gap:+.0f}"}</td>'
                  + (f'<td class="n">{100 * dmg[0] / dmg[2]:.0f}</td><td class="n">{100 * dmg[1] / dmg[2]:.0f}</td>' if dmg[2]
                     else '<td class="n">-</td><td class="n">-</td>') + '</tr>')


def table(title, rows, race_col):
    if not rows:
        return ""
    rows.sort(key=lambda r: -r[0])
    return (f'<h3>{title}</h3><div class="tw"><table class="{"all" if race_col else ""}"><thead><tr><th>Name</th>' + ('<th>Race</th>' if race_col else '') +
            '<th class="n">Seen in</th><th class="n">Games</th><th class="n">Win % used</th>'
            '<th class="n" title="the same races (and merc company) without it">Win % not used</th>'
            '<th class="n">Gap</th><th class="n" title="damage dealt per 100 resources spent">Dmg / 100</th>'
            '<th class="n" title="damage taken per 100 resources spent">Taken / 100</th></tr></thead><tbody>' + "".join(r for _, r in rows) + '</tbody></table></div>')


def nomirror(f):
    return [w for g, o, w in races if g == f and o != f]


def races_table():
    """Main races: share of sides, win rate leaving mirrors out, and win rate against each race."""
    head = "".join(f'<th class="n">vs {o.replace('Protectorate', 'Prot')}</th>' for o in FACS)
    out = ['<h3>Main races</h3><div class="tw"><table class="races"><thead><tr><th>Race</th><th class="n">Picked</th><th class="n">Sides</th>'
           f'<th class="n" title="mirror games left out">Win %</th>{head}</tr></thead><tbody>']
    for f in FACS:
        xs, nm = [w for g, _, w in races if g == f], nomirror(f)
        vs = ""
        for op in FACS:
            ys = [w for g, o, w in races if g == f and o == op]
            vs += ('<td class="n">-</td>' if op == f or not ys else
                   f'<td class="n{" few" if len(ys) < FEW else ""}">{pct(ys):.0f}% <small>({len(ys)})</small></td>')
        share = 100 * len(xs) / len(races) if races else 0
        out.append(f'<tr><td>{f}</td><td class="n seen"><span class="bar" style="--w:{share:.0f}"></span>{share:.0f}%</td>'
                   f'<td class="n">{len(xs)}</td><td class="n">{"-" if not nm else f"{pct(nm):.0f}%"}</td>{vs}</tr>')
    return "".join(out) + '</tbody></table></div>'


def z2(xs, ns):
    """Two-proportion z score of win list xs against win list ns (0 when either is empty or neither varies)."""
    if not xs or not ns:
        return 0
    q = (sum(xs) + sum(ns)) / (len(xs) + len(ns))
    se = math.sqrt(q * (1 - q) * (1 / len(xs) + 1 / len(ns))) if 0 < q < 1 else 0
    return (sum(xs) / len(xs) - sum(ns) / len(ns)) / se if se else 0


def merc_by_race():
    """Merc company picks per main race (J, 18 Nov: "merc pics per main race, and win percents"): each cell is the
    share of that race's sides using the company and that race's win rate with it."""
    names = sorted({m for f in FACS for _, u in sides[f] for m, (g, _) in u.items() if g == "Mercs"},
                   key=lambda m: (m == "No merc", m))
    out = ['<h3>Merc picks per race</h3><p class="base"><b>Picked</b> = share of that race&rsquo;s sides using the merc. '
           '<b>Win %</b> = that race&rsquo;s win rate in those sides (count in brackets); green or red when it differs from the '
           'race&rsquo;s other sides by more than chance.</p>'
           '<div class="tw"><table class="mx"><thead><tr><th rowspan="2">Merc</th>'
           + "".join(f'<th colspan="2" class="race">{f}<span>{len(sides[f])} sides</span></th>' for f in FACS)
           + '</tr><tr>' + '<th class="n">Picked</th><th class="n">Win %</th>' * len(FACS) + '</tr></thead><tbody>']
    for m in names:
        cells = []
        for f in FACS:
            xs = [w for w, u in sides[f] if m in u]
            ns = [w for w, u in sides[f] if m not in u]
            if not xs:
                cells.append('<td class="n pick">-</td><td class="n">-</td>'); continue
            wr = pct(xs)
            cls = "few" if len(xs) < FEW else ""
            if not cls and ns:
                z = z2(xs, ns)
                cls = "up" if z >= 1.96 else "down" if z <= -1.96 else ""
            cells.append(f'<td class="n pick{" few" if cls == "few" else ""}">{100 * len(xs) / len(sides[f]):.0f}%</td>'
                         f'<td class="n win {cls}">{wr:.0f}% <small>({len(xs)})</small></td>')
        out.append(f'<tr><td>{m}</td>{"".join(cells)}</tr>')
    return "".join(out) + '</tbody></table></div>'


def view(name, keep):
    """One player filter's tabs and tables."""
    load(keep)
    blocks, nav = [], ['<button role="tab">All races</button>']
    for f in FACS:
        S, nm = sides[f], nomirror(f)
        base = pct(nm)
        nav.append(f'<button role="tab">{f}<span>{"-" if base is None else f"{base:.0f}%"}</span></button>')
        names = {k: v for _, u in S for k, v in u.items()}
        out = [f'<section><h2>{f}</h2><p class="base"><b>{"-" if base is None else f"{base:.0f}%"}</b> win rate over <b>{len(nm)}</b> '
               f'games against other races ({len(S) - len(nm)} mirror sides as well). Merc units sit in their tier.</p>']
        for grp in GROUPS:
            out.append(table(grp, [row(k, ex, grp, f) for k, (gg, ex) in names.items() if gg == grp], False))
        out.append('</section>')
        blocks.append("".join(out))
    # All races: one row per name (J, 18 Nov: "aggregate all hels etc!"), over the games it could appear in
    # (J: "stinger seen in is only looking at games where there was a grell").
    every = defaultdict(list)
    for k, (grp, ex) in {k: v for f in FACS for _, u in sides[f] for k, v in u.items()}.items():
        every[grp].append(row(k, ex, grp, None))
    blocks.insert(0, '<section><h2>All races</h2><p class="base">"Seen in" is the share of the sides it could appear in: '
                  'its own race&rsquo;s for a race&rsquo;s unit (Stinger: Grell sides), the sides that picked the company for a merc '
                  'unit or hero (Corsair Rover: Free Corsairs picks), every side for a merc company. "Win % not used" is those same '
                  'sides without it, each compared with its own race.</p>'
                  + races_table() + merc_by_race() + "".join(table(grp, every[grp], True) for grp in GROUPS) + '</section>')
    n = sum(len(v) for v in sides.values())
    return (f'<div class="view"><div class="wrap"><nav role="tablist">{"".join(nav)}</nav><main>'
            f'<p class="base"><b>{name}</b>: {n:,} sides.</p>{"".join(blocks)}</main></div></div>')


NOTE = ("<b>Used</b> means it made that side&rsquo;s top 10 by damage: the game&rsquo;s scoreboard lists only 10 entries per player. "
        "Spawned units (Arkanid, Boomer, Valkaru Beast and the like) are left out, as are games under 3 minutes.")


if __name__ == "__main__":
    views = [view(name, keep) for name, keep in VIEWS]
    page = (HERE / "unit_winrates_template.html").read_text(encoding="utf-8")
    page = (page.replace("{{TOGGLE}}", "".join(f'<button>{n}</button>' for n, _ in VIEWS)).replace("{{BODY}}", "".join(views))
            .replace("{{RANGE}}", f"Ranked 1v1, {first[:10]} to {last[:10]}. Top {TOP} is the player's rank on the day of the game.")
            .replace("{{NOTE}}", NOTE))
    (HERE / "unit_winrates_artifact.html").write_text(page, encoding="utf-8")   # published as the claude.ai artifact
    full = '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' + page
    (HERE / "unit_winrates.html").write_text(full, encoding="utf-8")
    (HERE / "view").mkdir(exist_ok=True)
    (HERE / "view" / "index.html").write_text(full, encoding="utf-8")   # served alone for T3's side browser
    print("wrote unit_winrates.html", {n: sum(k(r, o) for r, o, *_ in SIDES) for n, k in VIEWS}, "dropped", dict(DROPPED))
