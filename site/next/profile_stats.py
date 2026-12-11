"""The sums behind build_profiles.py: ratings for players with none, peers, the gap test and the winning link. Plain Python, no libraries.

ADJUST  v = the player's own level + the opponent's race + c * (opponent's rating less own): so a player is never called slow for having met
        harder races or better players. What is left, u, is compared. Values past the race's 2nd and 98th percentile are held to them.
GAP     mean u of the player's games less the mean of the peers' own means (each peer counted once), each peer carried to the player's rating
        by the race's slope of the habit on rating. Its error is the player's spread over games (one game, one value), the peers' spread over
        players and the slope's own. Welch's t test; Benjamini-Hochberg over that player's habits at 5%.
LINK    won, with opponent race, what the ratings predicted and the lead before the habit was measured held equal, against the habit.
        Errors by game or by player, whichever is wider; nobody counts for more than 40 games. The habits of a race are tested together
        (Benjamini-Hochberg at 5%), it must hold (1.96) with any one player left out, and it must not run against ratings: a habit that
        only follows from being ahead has no reason to differ between better and worse players, and one that better players do LESS is dropped.
"""
import math
from collections import defaultdict

RACES = ("Grell", "Legion", "Protectorate", "Xol")
MIN_N, MIN_PEERS, PEER_GAMES, NEAREST, WITHIN, FALLBACK_WITHIN, MAX_W = 10, 8, 3, 24, 250, 450, 40


def pick_peers(pid, rating, have):
    """Peers of pid from have: up to NEAREST within +/-WITHIN; when fewer than MIN_PEERS exist
    (e.g. top/bottom of ladder where +/-WITHIN is one-sided), widen to the nearest MIN_PEERS up to +/-FALLBACK_WITHIN."""
    r = rating[pid][0]
    ranked = sorted((abs(rating[p][0] - r), p) for p in have if p != pid and p in rating)
    close = [p for d, p in ranked if d <= WITHIN][:NEAREST]
    if len(close) >= MIN_PEERS:
        return close
    return [p for d, p in ranked if d <= FALLBACK_WITHIN][:MIN_PEERS]


def quant(xs, q):
    k = (len(xs) - 1) * q
    i = int(k)
    return xs[i] + (xs[min(i + 1, len(xs) - 1)] - xs[i]) * (k - i)


# ---------------------------------------------------------------- tails
def _betacf(a, b, x):
    c, d = 1.0, 1 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > 1e-300 else 1e-300)
    h = d
    for m in range(1, 200):
        for aa in (m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)), -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))):
            d = 1 + aa * d
            d = 1 / (d if abs(d) > 1e-300 else 1e-300)
            c = 1 + aa / c
            c = c if abs(c) > 1e-300 else 1e-300
            h *= d * c
        if abs(d * c - 1) < 1e-12:
            break
    return h


def t_p(t, df):
    """Two-sided p of Student's t."""
    x = df / (df + t * t)
    a, b = df / 2, .5
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)) if 0 < x < 1 else 0
    return min(1.0, bt * _betacf(a, b, x) / a if x < (a + 1) / (a + b + 2) else 1 - bt * _betacf(b, a, 1 - x) / b)


def z_p(z):
    return math.erfc(abs(z) / math.sqrt(2))


def bh(ps, q=.05):
    """The keys Benjamini-Hochberg keeps."""
    xs = sorted(ps.items(), key=lambda kv: kv[1])
    k = max((i for i, (_, p) in enumerate(xs, 1) if p <= q * i / len(xs)), default=0)
    return {x for x, _ in xs[:k]}


def solve(A, y):
    n = len(A)
    M = [r[:] + [v] for r, v in zip(A, y)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        if abs(M[c][c]) < 1e-10:
            M[c][c] += 1e-6
        for r in range(n):
            if r != c:
                f = M[r][c] / M[c][c]
                if f:
                    M[r] = [a - f * b for a, b in zip(M[r], M[c])]
    return [M[i][n] / M[i][i] for i in range(n)]


def residual(X, y, w):
    """y less its weighted least-squares fit on X."""
    k = len(X[0])
    A = [[0.0] * k for _ in range(k)]
    b = [0.0] * k
    for x, v, c in zip(X, y, w):
        for i in range(k):
            xi = x[i] * c
            if xi:
                b[i] += xi * v
                for j in range(i, k):
                    A[i][j] += xi * x[j]
    for i in range(k):
        A[i][i] += 1e-9
        for j in range(i):
            A[i][j] = A[j][i]
    beta = solve(A, b)
    return [v - sum(p * q for p, q in zip(beta, x)) for x, v in zip(X, y)]


# ---------------------------------------------------------------- ratings
def fit_scale(S):
    """Rating points behind ten-to-one, from the games with both ratings held."""
    rows = [(s["mmr"] - s["ommr"], s["won"]) for s in S if s["mmr"] and s["ommr"]]
    b = .006
    for _ in range(30):
        g = h = 0.0
        for d, w in rows:
            p = 1 / (1 + math.exp(-b * d))
            g += d * (w - p)
            h += d * d * p * (1 - p)
        b += g / h
    return b, len(rows)


def estimate(S, b, rate):
    """pid -> (rating, held or not). Held: the middle of the readings near the player's games, else the last reading. The rest are the rating that
    best fits their results against everyone they met, pulled towards the average of players with none (a spread of 150)."""
    by, reads = defaultdict(list), defaultdict(list)
    for s in S:
        by[s["pid"]].append((s["opid"], s["won"], s["ommr"]))
        if s["mmr"]:
            reads[s["pid"]].append(s["mmr"])
    known = {p: quant(sorted(v), .5) for p, v in reads.items()}
    for p in by:
        if p not in known and rate.h.get(p):
            known[p] = rate.h[p][-1][1]
    est = {p: 1300.0 for p in by if p not in known}
    mu = 1300.0
    for _ in range(40):
        worst = 0
        for p in est:
            r = est[p]
            g, h = (mu - r) / 150 ** 2, 1 / 150 ** 2
            for o, w, om in by[p]:
                q = 1 / (1 + math.exp(-b * (r - (om or known.get(o) or est[o]))))
                g += b * (w - q)
                h += b * b * q * (1 - q)
            d = max(-100, min(100, g / h))
            est[p] = r + d
            worst = max(worst, abs(d))
        mu = sum(est.values()) / len(est) if est else mu
        if worst < .05:
            break
    return {**{p: (v, True) for p, v in known.items()}, **{p: (v, False) for p, v in est.items()}}


# ---------------------------------------------------------------- one habit of one race
class Habit:
    """rows: sides of one race that have the habit. Holds each player's adjusted games, and the winning link."""
    def __init__(self, key, rows, rating, lead_at, fights=()):
        self.key = key
        xs = sorted(s["m"][key] for s in rows)
        self.lo, self.hi = xs[round(.02 * (len(xs) - 1))], xs[round(.98 * (len(xs) - 1))]      # real values, so a count stays a count
        self.rows = rows
        self.raw = [s["m"][key] for s in rows]
        v = [min(self.hi, max(self.lo, x)) for x in self.raw]
        d = [(s["ommr_"] - s["mmr_"]) / 100 for s in rows]
        by, op = defaultdict(list), defaultdict(list)
        for i, s in enumerate(rows):
            by[s["pid"]].append(i)
            op[s["orace"]].append(i)
        n = len(v)
        a, bo, g = dict.fromkeys(by, 0.0), dict.fromkeys(op, 0.0), 0.0
        for it in range(60):
            for p, ii in by.items():
                a[p] = sum(v[i] - bo[rows[i]["orace"]] - g * d[i] for i in ii) / len(ii)
            for o, ii in op.items():
                bo[o] = sum(v[i] - a[rows[i]["pid"]] - g * d[i] for i in ii) / (len(ii) + 1e-9)
            e = [v[i] - a[s["pid"]] - bo[s["orace"]] for i, s in enumerate(rows)]
            # only what a player does differently from game to game says what the opponent's rating does
            dm = {p: sum(d[i] for i in ii) / len(ii) for p, ii in by.items()}
            sx = sum((d[i] - dm[s["pid"]]) ** 2 for i, s in enumerate(rows))
            g2 = sum((d[i] - dm[s["pid"]]) * e[i] for i, s in enumerate(rows)) / (sx + 25)
            done = abs(g2 - g) < 1e-6 * (abs(g) + 1e-9)
            g = g2
            if done and it > 8:
                break
        c = sum(bo[s["orace"]] for s in rows) / n
        self.bo, self.g = {o: x - c for o, x in bo.items()}, g
        self.v = v
        self.u = [v[i] - self.bo[s["orace"]] - g * d[i] for i, s in enumerate(rows)]
        self.by = dict(by)
        self.sd = (sum((x - sum(v) / n) ** 2 for x in v) / max(1, n - 1)) ** .5
        self.stats(self.by)
        self.link(rows, rating, lead_at, fights)

    def stats(self, by):
        self.mean, self.nn, self.var = {}, {}, {}
        ss = df = 0.0
        for p, ii in by.items():
            k = len(ii)
            m = sum(self.u[i] for i in ii) / k
            q = sum((self.u[i] - m) ** 2 for i in ii)
            self.mean[p], self.nn[p] = m, k
            self.var[p] = q
            ss += q
            df += k - 1
        self.pool = ss / max(1, df)

    def slope(self, pid, rating):
        """What a point of rating goes with, over every other player of the race with 3 games or more, and its error."""
        pts = [(rating[p][0], self.mean[p], k / (k + 5)) for p, k in self.nn.items() if k >= PEER_GAMES and p != pid]
        w = sum(q[2] for q in pts)
        mx, my = sum(q[0] * q[2] for q in pts) / w, sum(q[1] * q[2] for q in pts) / w
        sxx = sum(q[2] * (q[0] - mx) ** 2 for q in pts) + 1e-9
        b = sum(q[2] * (q[0] - mx) * (q[1] - my) for q in pts) / sxx
        return b, sum((q[2] * (q[0] - mx) * (q[1] - my - b * (q[0] - mx))) ** 2 for q in pts) ** .5 / sxx

    # ---- does it go with winning
    def link(self, rows, rating, lead_at, fights):
        self.dir, self.z, self.p, self.why, self.grad, self.n_link, self.k_link = 0, 0.0, 1.0, "", 0.0, 0, 0
        if lead_at is False:
            self.why = "size"
            return
        if lead_at in ("fight", "rest"):
            y_of = "won" if lead_at == "fight" else "rest"
            rows = [f for f in fights if self.key in f["row"] and f[y_of] is not None]
            val = [f["row"][self.key] for f in rows]
            won, extra, cap = [f[y_of] for f in rows], [f["size"] for f in rows], MAX_W * 2
        else:
            quiet, at = lead_at == "quiet", 180 if lead_at == "quiet" else lead_at
            keep = [i for i, s in enumerate(rows) if (at is None or at in s["lead"]) and (s["quiet"] or not quiet)]
            val, rows = [self.v[i] for i in keep], [rows[i] for i in keep]
            won, extra, cap = [s["won"] for s in rows], [[] if at is None else [s["lead"][at] / 500] for s in rows], MAX_W
        n = len(rows)
        if n < 100 or len({s["pid"] for s in rows}) < 12:
            self.why = "few"
            return
        m = sum(val) / n
        sd = (sum((x - m) ** 2 for x in val) / (n - 1)) ** .5
        if sd < 1e-9:
            self.why = "few"
            return
        use = list(range(n))
        cnt = defaultdict(int)
        for s in rows:
            cnt[s["pid"]] += 1
        w = [min(1, cap / cnt[s["pid"]]) for s in rows]
        opp = sorted({s["orace"] for s in rows})
        X = [[float(s["orace"] == o) for o in opp] + [s["exp"]] + e for s, e in zip(rows, extra)]
        h = residual(X, [x / sd for x in val], w)
        y = residual(X, [float(x) for x in won], w)

        def slope(keep):
            sx = sum(w[j] * h[j] ** 2 for j in keep)
            if sx < 1e-6:
                return 0, 0
            b = sum(w[j] * h[j] * y[j] for j in keep) / sx
            G, P = defaultdict(float), defaultdict(float)
            for j in keep:
                e = w[j] * h[j] * (y[j] - b * h[j])
                G[rows[use[j]]["gid"]] += e
                P[rows[use[j]]["pid"]] += e
            se = max(sum(x * x for x in G.values()) * len(G) / (len(G) - 1), sum(x * x for x in P.values()) * len(P) / (len(P) - 1)) ** .5 / sx
            return b, b / se if se else 0
        every = range(len(use))
        self.b, self.z = slope(every)
        self.p = z_p(self.z)
        self.n_link, self.k_link = len(use), len(cnt)
        sg = 1 if self.b > 0 else -1
        if abs(self.z) < 1.96:
            self.why = "no link"
            return
        for p in cnt:
            if sg * slope([j for j in every if rows[use[j]]["pid"] != p])[1] < 1.96:
                self.why = "one player"
                return
        # do better players do it more: between players, each with 3 games or more
        pts = [(rating[p][0], self.mean[p], self.nn[p] / (self.nn[p] + 5)) for p in self.mean if self.nn[p] >= PEER_GAMES]
        W = sum(q[2] for q in pts)
        mx, my = sum(q[0] * q[2] for q in pts) / W, sum(q[1] * q[2] for q in pts) / W
        sxx = sum(q[2] * (q[0] - mx) ** 2 for q in pts)
        gr = sum(q[2] * (q[0] - mx) * (q[1] - my) for q in pts) / sxx
        se = sum((q[2] * (q[0] - mx) * (q[1] - my - gr * (q[0] - mx))) ** 2 for q in pts) ** .5 / sxx
        self.grad = gr / se if se else 0
        if sg * self.grad < -1.96:
            self.why = "better players do the opposite"
            return
        self.dir = sg

    # ---- a player against peers
    def peers(self, pid, rating):
        return pick_peers(pid, rating, [p for p, k in self.nn.items() if k >= PEER_GAMES])

    def gap(self, pid, rating):
        k = self.nn.get(pid, 0)
        if k < MIN_N:
            return None
        ps = self.peers(pid, rating)
        if len(ps) < MIN_PEERS:
            return None
        r = rating[pid][0]
        b, be = self.slope(pid, rating)
        at = {p: self.mean[p] + b * (r - rating[p][0]) for p in ps}
        ms = list(at.values())
        M = sum(ms) / len(ms)
        pv = sum((x - M) ** 2 for x in ms) / (len(ms) - 1) / len(ms)
        # a few games cannot say the player never varies: five games' worth of the race's usual spread is mixed in
        s2 = (self.var[pid] + 5 * self.pool) / (k - 1 + 5)
        sv = (be * (r - sum(rating[p][0] for p in ps) / len(ps))) ** 2
        se = (s2 / k + pv + sv) ** .5
        if se < 1e-12:
            return None
        g = self.mean[pid] - M
        return dict(gap=g, se=se, p=t_p(g / se, se ** 4 / ((s2 / k) ** 2 / (k - 1 + 5) + (pv + sv) ** 2 / (len(ps) - 1))), n=k, peers=ps, peer_mean=M, at=at)
