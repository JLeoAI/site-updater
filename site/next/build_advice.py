"""Per-game plain-English coaching advice vs winners of the same race, matchup, and rating.

  python -I build_advice.py [--force]
    -> d/advice/<gid>.json    both sides' top 3 tips vs winners (same race, matchup, and rating band where n >= 15)

Reuses build_data.py, profile_sides.py, and profile_stats.py. No player id or private field is ever written:
save() refuses them. Only emits a tip when the winner benchmark has n >= 15 winners for that race and matchup.
"""
import gzip
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import profile_sides as PS   # noqa: E402
import profile_stats as ST   # noqa: E402

B = PS.B
RACES = ST.RACES
MIN_WINNERS = 15
MAX_TIPS = 3
BUILD_DIR = HERE / "public" / "d" / "build"
ADVICE_DIR = B.OUT / "advice"
STATE = PS.KEEP / "advice_state.json"
VERSION = 1

LOSS_LABEL = "What went wrong vs winners"
WIN_LABEL = "Room to clean up vs winners"
IGNORED_RES = ("RI_TowerBonus", "RI_HeroXP")


def mmss(sec):
    sec = max(0, int(round(sec)))
    return f"{sec // 60}:{sec % 60:02d}"


def fmt_int(x):
    return f"{int(round(x)):,}"


def quant(xs, q):
    return ST.quant(xs, q)


def range_text(p25, med, p75, unit=""):
    lo, hi = int(round(p25)), int(round(p75))
    m = int(round(med))
    if lo < hi and hi - lo <= 2:
        return f"{lo}–{hi}{unit}"
    return f"{m}{unit}"


# ---------------------------------------------------------------- raw caches
def load_fights():
    """gid -> {fights from fight_factors_games.json.gz}; fallback from fights.jsonl.gz."""
    ff = {}
    p_ff = PS.AC / "fight_factors_games.json.gz"
    if p_ff.exists():
        for v in PS.load_gz(p_ff).values():
            r = v.get("rec")
            if r and r.get("gid"):
                ff[str(r["gid"])] = r
    fl = defaultdict(list)
    p_fl = PS.AC / "fights.jsonl.gz"
    if p_fl.exists():
        with gzip.open(p_fl, "rt", encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if "gid" in rec and "sides" in rec:
                    fl[str(rec["gid"])].append(rec)
    return ff, fl


def load_hero_kills():
    hk = {}
    p = PS.AC / "hero_kills_games.jsonl.gz"
    if not p.exists():
        return hk
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        for line in fh:
            try:
                rec = json.loads(line).get("rec")
            except ValueError:
                continue
            if rec and rec.get("gid"):
                hk[str(rec["gid"])] = rec
    return hk


def load_builds(gids):
    out = {}
    for gid in gids:
        p = BUILD_DIR / f"{gid}.json"
        if p.exists():
            try:
                out[gid] = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
    return out


# ---------------------------------------------------------------- per-side feature extraction
def extract_build_feats(side_build):
    """Expansion times and research steps from d/build/<gid>.json."""
    if not side_build:
        return None
    exps = []
    res_steps = []
    wk_steps = []
    for st in side_build.get("steps") or ():
        cmd = st.get("cmd") or ""
        key = st.get("key") or ""
        ts = st.get("ts") or [st["t"]] * st.get("n", 1)
        if cmd == "Build Expansion":
            exps.extend(ts)
        elif key in ("gatherer", "prospector", "legion-labourer", "xol-harvester"):
            wk_steps.extend(ts)
        elif cmd.startswith("Research"):
            res_steps.extend(ts)
    exps.sort()
    wk_steps.sort()
    res_steps.sort()
    return {"exps": exps, "wk_steps": wk_steps, "res_steps": res_steps}


def extract_graph_feats(tl, length):
    """Economy, supply, bank, and gathered resources at 3:00 and 5:00 from matches.db graphs."""
    if not tl:
        return {}
    ts = [r["Time"] for r in tl]
    out = {}
    if length >= 180 and tl[-1]["Time"] >= 173:
        out["sup3"] = PS.at(tl, ts, 180, "Supply")
        hb3 = PS.over(tl, 90, 180, "ResourcesBanked")
        fb3 = PS.over(tl, 90, 180, "FluxBanked")
        if hb3 is not None and fb3 is not None:
            out["bank3"] = hb3 + fb3
        out["gath3"] = PS.at(tl, ts, 180, "ResourcesGathered")
    if length >= 300 and tl[-1]["Time"] >= 293:
        out["sup5"] = PS.at(tl, ts, 300, "Supply")
        hb5 = PS.over(tl, 120, 300, "ResourcesBanked")
        fb5 = PS.over(tl, 120, 300, "FluxBanked")
        if hb5 is not None and fb5 is not None:
            out["bank5"] = hb5 + fb5
        out["gath5"] = PS.at(tl, ts, 300, "ResourcesGathered")
        out["inc5"] = PS.at(tl, ts, 300, "ScrapIncome")
        out["finc5"] = PS.at(tl, ts, 300, "FluxIncome")
        # Integrate FluxIncome from 0 to 300s (same method as coach-20261203/benchmark.py)
        flx = 0.0
        for a, b in zip(tl, tl[1:]):
            if b["Time"] <= 300:
                flx += (a.get("FluxIncome") or 0) * (b["Time"] - a["Time"]) / 60.0
            elif a["Time"] < 300:
                flx += (a.get("FluxIncome") or 0) * (300 - a["Time"]) / 60.0
                break
        out["flxg5"] = flx
    return {k: v for k, v in out.items() if v is not None}


def extract_fight_feats(gid, name, pid, race, ff_rec, fl_list):
    """Per-side fight cohesion, army brought, and worst (deciding) fight."""
    concs, brings = [], []
    worst = None   # (net_loss, tc, lost, killed, conc_pct, bring_pct, tot)

    if ff_rec and ff_rec.get("fights"):
        # Match player name in fight_factors (by sid first, then exact name)
        fnm = next((p["name"] for p in ff_rec.get("players") or () if str(p.get("sid")) == str(pid)), None) or name
        for f in ff_rec["fights"]:
            smap = f.get("s") or {}
            if fnm not in smap or len(smap) != 2:
                continue
            onm = next(k for k in smap if k != fnm)
            a, o = smap[fnm], smap[onm]
            lost = (a.get("lost") or 0) + (a.get("wv") or 0)
            killed = (o.get("lost") or 0) + (o.get("wv") or 0)
            tot_dead = lost + killed
            if (a.get("v") or 0) >= 250 and tot_dead >= 200:
                conc = a.get("conc")
                if conc is not None:
                    concs.append(100.0 * conc)
                tot = a.get("tot") or 0
                bring = min(100.0, 100.0 * (a.get("at") or 0) / tot) if tot >= 500 else None
                if bring is not None:
                    brings.append(bring)
                net = lost - killed
                tc = f.get("tc", f.get("t0", 0))
                cand = (net, tc, lost, killed, 100.0 * conc if conc is not None else None, bring, tot)
                if worst is None or cand[0] > worst[0]:
                    worst = cand
    elif fl_list:
        for f in fl_list:
            sides = f.get("sides") or ()
            if len(sides) != 2:
                continue
            me = next((x for x in sides if str(x.get("sid")) == str(pid) or x.get("player") == name), None)
            op = next((x for x in sides if x is not me), None)
            if not me or not op:
                continue
            lost = me.get("cost_lost") or 0
            killed = me.get("cost_killed") or 0
            if (me.get("army_cost") or 0) >= 250 and lost + killed >= 200:
                net = lost - killed
                cand = (net, f.get("t_start", 0), lost, killed, None, None, me.get("army_cost") or 0)
                if worst is None or cand[0] > worst[0]:
                    worst = cand

    out = {}
    if concs:
        out["conc"] = median(concs)
    if brings:
        out["bring"] = median(brings)
    if worst is not None:
        out["worst_net"] = worst[0]
        out["worst_fight"] = worst
    return out


def extract_hero_deaths(name, pid, ff_rec, hk_rec):
    """Sorted hero death timestamps (seconds)."""
    if hk_rec and hk_rec.get("players"):
        idx = None
        if ff_rec and ff_rec.get("players"):
            fnm = next((p["name"] for p in ff_rec["players"] if str(p.get("sid")) == str(pid)), None)
            if fnm in hk_rec["players"]:
                idx = hk_rec["players"].index(fnm)
        if idx is None and name in hk_rec["players"]:
            idx = hk_rec["players"].index(name)
        if idx is not None:
            return sorted(e["ta"] for e in hk_rec.get("eps") or () if e.get("died") and e.get("s") == idx)
    if ff_rec and ff_rec.get("fights"):
        fnm = next((p["name"] for p in ff_rec.get("players") or () if str(p.get("sid")) == str(pid)), None) or name
        ds = []
        for f in ff_rec["fights"]:
            a = (f.get("s") or {}).get(fnm)
            if a and a.get("hero_died") is not None:
                ds.append(f.get("tc", f.get("t0", 0)) + a["hero_died"])
        return sorted(ds)
    return None


def collect_sides(con, games, R, rate, rating_map):
    """Extract per-side feature dicts for all games since ECON_FROM (used for both benchmarks and advice)."""
    builds = load_builds([g["gid"] for g in games])
    ff_map, fl_map = load_fights()
    hk_map = load_hero_kills()

    gi = {g["gid"]: g for g in games}
    tls = {}
    for gid, data in con.execute("SELECT gid, data FROM graphs WHERE gid IN (SELECT gid FROM games WHERE played >= ?)", (B.ECON_FROM,)):
        g = gi.get(gid)
        if not g or g["p1_name"] == g["p2_name"]:
            continue
        ser = PS.series(json.loads(data), g["p1_name"], g["p2_name"])
        if ser:
            tls[gid] = (ser[g["p1_name"]][0], ser[g["p2_name"]][0])

    rows = []
    for g in games:
        gid = g["gid"]
        L = g["length_s"]
        day = g["played"][:10]
        bdoc = builds.get(gid)
        rdoc = R.get(gid)
        tpair = tls.get(gid)
        frec = ff_map.get(gid)
        flist = fl_map.get(gid)
        hrec = hk_map.get(gid)

        for i in (0, 1):
            pid = g["p1"] if i == 0 else g["p2"]
            name = g["p1_name"] if i == 0 else g["p2_name"]
            race = g["p1_fac"] if i == 0 else g["p2_fac"]
            orace = g["p2_fac"] if i == 0 else g["p1_fac"]
            won = int((i == 0) == bool(g["p1_won"]))
            mmr = rate.near(pid, day)
            if mmr is None and pid in rating_map:
                mmr = rating_map[pid][0]

            feat = {}
            # 1) Build-order features (bases, natural, 3rd base)
            bf = extract_build_feats(bdoc["sides"][i]) if bdoc and len(bdoc.get("sides") or ()) == 2 else None
            if bf:
                exps = bf["exps"]
                if L >= 150:
                    feat["nat_t"] = exps[0] if exps else None
                    feat["nat_has"] = 1 if exps else 0
                if L >= 300:
                    feat["bases5"] = 1 + sum(1 for t in exps if t <= 300)
                if L >= 420:
                    feat["third_t"] = exps[1] if len(exps) >= 2 else None
                    feat["third_has"] = 1 if len(exps) >= 2 and exps[1] <= 480 else 0

            # 2) Replay cache features (alive harvesters, army value, upgrades)
            if rdoc and len(rdoc.get("sides") or ()) == 2:
                rs = rdoc["sides"][i]
                wk = rs.get("work") or []
                if L >= 180 and len(wk) > 6 and wk[6] is not None:
                    feat["wk3"] = wk[6]
                if L >= 300 and len(wk) > 10 and wk[10] is not None:
                    feat["wk5"] = wk[10]
                army = rs.get("army") or []
                if L >= 180 and len(army) > 6 and army[6] is not None:
                    feat["army3"] = army[6]
                if L >= 300 and len(army) > 10 and army[10] is not None:
                    feat["army5"] = army[10]
                res_times = [t for item, t in (rs.get("res") or {}).items() if not item.startswith(IGNORED_RES)]
                if L >= 480:
                    feat["ups8"] = sum(1 for t in res_times if t <= 480)
                if L >= 600:
                    feat["ups_after8"] = sum(1 for t in res_times if t > 480)
            elif bf:
                # Fallback if replay cache missing but build exists
                if L >= 180:
                    feat["wk3"] = sum(1 for t in bf["wk_steps"] if t <= 180)
                if L >= 300:
                    feat["wk5"] = sum(1 for t in bf["wk_steps"] if t <= 300)
                if L >= 480:
                    feat["ups8"] = sum(1 for t in bf["res_steps"] if t <= 480)
                if L >= 600:
                    feat["ups_after8"] = sum(1 for t in bf["res_steps"] if t > 480)

            # 3) Graph timeline features (supply, bank, Hexite/Flux gathered)
            if tpair:
                feat.update(extract_graph_feats(tpair[i], L))

            # 4) Fight cohesion / value lost in deciding fight
            feat.update(extract_fight_feats(gid, name, pid, race, frec, flist))

            # 5) Hero deaths
            hds = extract_hero_deaths(name, pid, frec, hrec)
            if hds is not None:
                if L >= 150:
                    hd5 = [t for t in hds if t < 300]
                    feat["hd5"] = len(hd5)
                    if hd5:
                        feat["hd5_first"] = hd5[0]
                if L >= 480:
                    hd10 = [t for t in hds if t < 600]
                    feat["hd10"] = len(hd10)
                    if hd10:
                        feat["hd10_first"] = hd10[0]

            rows.append({
                "gid": gid,
                "i": i,
                "race": race,
                "orace": orace,
                "won": won,
                "len": L,
                "mmr": mmr,
                "has_replay": bool(bdoc or rdoc),
                "f": feat,
            })
    return rows


# ---------------------------------------------------------------- race x matchup x rating winner benchmarks
class Benchmarks:
    """Winner distributions per (race, opp_race), stratified to same rating band when n >= 15."""

    KEYS = ("bases5", "nat_t", "nat_has", "third_t", "third_has", "wk3", "wk5",
            "sup3", "sup5", "bank3", "bank5", "gath5", "flxg5", "army3", "army5",
            "ups8", "ups_after8", "conc", "bring", "worst_net", "hd5", "hd10")

    def __init__(self, rows):
        self.pool = defaultdict(lambda: defaultdict(list))   # (race, orace) -> metric -> [(mmr, val)]
        for r in rows:
            if not r["won"]:
                continue
            k = (r["race"], r["orace"])
            f = r["f"]
            m = r["mmr"]
            for key in self.KEYS:
                if key in f and f[key] is not None:
                    self.pool[k][key].append((m, f[key]))

    def get(self, race, orace, metric, mmr=None):
        """Return {n, p25, med, p75, mean} for winners of (race, orace), rating-filtered when n >= 15, else None."""
        pts = self.pool.get((race, orace), {}).get(metric)
        if not pts or len(pts) < MIN_WINNERS:
            return None
        chosen = None
        if mmr is not None:
            for band in (250, 400):
                near = [v for m, v in pts if m is not None and abs(m - mmr) <= band]
                if len(near) >= MIN_WINNERS:
                    chosen = near
                    break
        if chosen is None:
            chosen = [v for _, v in pts]
        if len(chosen) < MIN_WINNERS:
            return None
        xs = sorted(chosen)
        return {
            "n": len(xs),
            "p25": quant(xs, 0.25),
            "med": quant(xs, 0.50),
            "p75": quant(xs, 0.75),
            "mean": sum(xs) / len(xs),
        }


# ---------------------------------------------------------------- tip generation
def advice_for_side(row, bm):
    """Return up to 3 plain-English tips ordered chronologically (earliest mistake first)."""
    race, orace, L, mmr, won = row["race"], row["orace"], row["len"], row["mmr"], bool(row["won"])
    f = row["f"]
    # Stricter bar for wins ("Room to clean up vs winners") so clean wins stay crisp
    win_mul = 1.25 if won else 1.0
    cands = []   # (category, impact, timestamp_s, text)

    def add(cat, impact, t, text):
        t_clamped = max(0, min(int(round(t)), max(0, int(L) - 5)))
        cands.append((cat, impact, t_clamped, text))

    # ---- 1. Natural expansion timing (also catches <5:00 survival mistakes)
    b_nh = bm.get(race, orace, "nat_has", mmr)
    b_nt = bm.get(race, orace, "nat_t", mmr)
    if b_nh and b_nt and b_nh["mean"] >= 0.75:
        if "nat_has" in f and f["nat_has"] == 0 and L >= max(165, b_nt["p75"] + 25):
            add("bases", 2.4, min(L - 10, b_nt["med"]),
                f"Never took a 2nd base — winners usually expand around {mmss(b_nt['med'])}")
        elif f.get("nat_t") is not None:
            delay = f["nat_t"] - b_nt["med"]
            if delay >= 40 * win_mul and f["nat_t"] > b_nt["p75"] + 15:
                impact = min(2.4, 1.0 + delay / 60.0)
                add("bases", impact, f["nat_t"],
                    f"Late 2nd base at {mmss(f['nat_t'])} — winners usually expand around {mmss(b_nt['med'])}")

    # ---- 2. Bases at 5:00
    if L >= 300 and "bases5" in f:
        b = bm.get(race, orace, "bases5", mmr)
        if b:
            diff = b["med"] - f["bases5"]
            if diff >= 1.0 and f["bases5"] < b["p25"] or (diff >= 1.0 and f["bases5"] == 1 and b["med"] >= 2.0):
                b_txt = range_text(b["p25"], b["med"], b["p75"])
                behind = int(round(diff))
                noun = "base" if behind == 1 else "bases"
                add("bases", 1.8 + 0.5 * behind, 296,
                    f"{behind} {noun} behind at 5:00 — {f['bases5']} vs {b_txt} for winners")

    # ---- 3. 3rd base timing (for games >= 7:00)
    if L >= 420:
        b_th = bm.get(race, orace, "third_has", mmr)
        b_tt = bm.get(race, orace, "third_t", mmr)
        if b_th and b_tt and b_th["mean"] >= 0.70:
            if f.get("third_t") is None and L >= 480:
                add("third", 1.75, min(L - 10, b_tt["med"]),
                    f"No 3rd base by 8:00 — winners usually take a 3rd around {mmss(b_tt['med'])}")
            elif f.get("third_t") is not None:
                delay = f["third_t"] - b_tt["med"]
                if delay >= 65 * win_mul and f["third_t"] > b_tt["p75"] + 25:
                    add("third", min(2.0, 1.0 + delay / 90.0), f["third_t"],
                        f"Late 3rd base at {mmss(f['third_t'])} — winners usually take a 3rd around {mmss(b_tt['med'])}")

    # ---- 4. Harvesters (workers) at 3:00 and 5:00
    if L < 300 and L >= 180 and "wk3" in f:
        b = bm.get(race, orace, "wk3", mmr)
        if b:
            gap = b["med"] - f["wk3"]
            if (f["wk3"] == 0 and b["med"] >= 2) or (gap >= 2 * win_mul and f["wk3"] < b["p25"]):
                add("workers", 1.4 + 0.4 * gap, 176,
                    f"Too few harvesters at 3:00: {int(f['wk3'])} alive vs {int(round(b['med']))} for winners")
    elif L >= 300 and "wk5" in f:
        b = bm.get(race, orace, "wk5", mmr)
        if b:
            gap = b["med"] - f["wk5"]
            if (f["wk5"] == 0 and b["med"] >= 2) or (gap >= 2 * win_mul and f["wk5"] <= b["p25"]):
                add("workers", 1.3 + 0.35 * gap, 296,
                    f"Too few harvesters at 5:00: {int(f['wk5'])} alive vs {int(round(b['med']))} for winners")
    if L >= 300 and "wk3" in f and f["wk3"] == 0:
        b3 = bm.get(race, orace, "wk3", mmr)
        if b3 and b3["med"] >= 2:
            add("workers", 1.5, 176,
                f"No harvesters alive at 3:00 vs {int(round(b3['med']))} for winners")

    # ---- 5. Supply at 3:00 (<5m) or 5:00 (>=5m)
    if L < 300 and L >= 180 and "sup3" in f:
        b = bm.get(race, orace, "sup3", mmr)
        if b:
            gap = b["med"] - f["sup3"]
            if gap >= max(5, 0.24 * b["med"]) * win_mul and f["sup3"] < b["p25"]:
                add("supply", 1.3 + gap / max(5.0, b["med"] * 0.25), 176,
                    f"Low supply at 3:00: {int(round(f['sup3']))} vs {int(round(b['med']))} for winners")
    elif L >= 300 and "sup5" in f:
        b = bm.get(race, orace, "sup5", mmr)
        if b:
            gap = b["med"] - f["sup5"]
            if gap >= max(6, 0.20 * b["med"]) * win_mul and f["sup5"] < b["p25"]:
                add("supply", 1.2 + gap / max(6.0, b["med"] * 0.25), 296,
                    f"Low supply at 5:00: {int(round(f['sup5']))} vs {int(round(b['med']))} for winners")

    # ---- 6. Early army shortfall in <5:00 losses
    if L < 300 and L >= 180 and "army3" in f:
        b = bm.get(race, orace, "army3", mmr)
        if b and b["med"] >= 250:
            gap = b["med"] - f["army3"]
            if gap >= max(200, 0.45 * b["med"]) * win_mul and f["army3"] <= b["p25"]:
                add("army_early", 1.45 + gap / max(200.0, b["med"]), 176,
                    f"Behind on army at 3:00: {fmt_int(f['army3'])} value vs {fmt_int(b['med'])} for winners")

    # ---- 7. Unspent bank at 3:00 (<5m) or 5:00 (>=5m)
    if L < 300 and L >= 180 and "bank3" in f:
        b = bm.get(race, orace, "bank3", mmr)
        if b:
            extra = f["bank3"] - b["med"]
            if extra >= max(140, 0.65 * b["med"]) * win_mul and f["bank3"] > b["p75"] + 50:
                add("bank", 1.25 + min(1.5, extra / 250.0), 150,
                    f"Floating too much bank before 3:00: {fmt_int(f['bank3'])} unspent vs {fmt_int(b['med'])} for winners")
    elif L >= 300 and "bank5" in f:
        b = bm.get(race, orace, "bank5", mmr)
        if b:
            extra = f["bank5"] - b["med"]
            if extra >= max(130, 0.48 * b["med"]) * win_mul and f["bank5"] > b["p75"] + 40:
                add("bank", 1.15 + min(1.4, extra / 220.0), 240,
                    f"Floating unspent bank before 5:00: {fmt_int(f['bank5'])} on average vs {fmt_int(b['med'])} for winners")

    # ---- 8. Hexite and Flux gathered by 5:00
    if L >= 300:
        if "gath5" in f:
            b = bm.get(race, orace, "gath5", mmr)
            if b:
                gap = b["med"] - f["gath5"]
                if gap >= max(300, 0.11 * b["med"]) * win_mul and f["gath5"] < b["p25"] - 80:
                    add("income", 1.1 + min(1.2, gap / 450.0), 296,
                        f"Behind on Hexite by 5:00: {fmt_int(f['gath5'])} gathered vs {fmt_int(b['med'])} for winners")
        if "flxg5" in f:
            b = bm.get(race, orace, "flxg5", mmr)
            if b and b["med"] >= 300:
                gap = b["med"] - f["flxg5"]
                if gap >= max(190, 0.36 * b["med"]) * win_mul and f["flxg5"] < b["p25"] - 40:
                    add("income", 1.05 + min(1.1, gap / 300.0), 296,
                        f"Low Flux gathered by 5:00: {fmt_int(f['flxg5'])} vs {fmt_int(b['med'])} for winners")

    # ---- 9. Upgrades by 8:00 and after 8:00
    if L >= 480 and "ups8" in f:
        b = bm.get(race, orace, "ups8", mmr)
        if b and b["med"] >= 1.0:
            if f["ups8"] == 0 and b["p25"] >= 1.0:
                u_txt = range_text(b["p25"], b["med"], b["p75"])
                add("upgrades", 1.75 if not won else 1.25, 476,
                    f"No upgrades finished by 8:00 — winners usually have {u_txt} by then")
            elif b["med"] - f["ups8"] >= 2.0 * win_mul and f["ups8"] < b["p25"]:
                add("upgrades", 1.35 + 0.25 * (b["med"] - f["ups8"]), 476,
                    f"Behind on upgrades by 8:00: {int(f['ups8'])} finished vs {int(round(b['med']))} for winners")
    if L >= 600 and "ups_after8" in f:
        b = bm.get(race, orace, "ups_after8", mmr)
        if b and b["med"] >= 2.0:
            if f["ups_after8"] == 0 and b["p25"] >= 1.0:
                add("upgrades", 1.85 if not won else 1.35, 540,
                    f"Stopped upgrading after 8:00: 0 upgrades vs {int(round(b['med']))}+ for winners")
            elif b["med"] - f["ups_after8"] >= 2.0 * win_mul and f["ups_after8"] < b["p25"]:
                add("upgrades", 1.3 + 0.25 * (b["med"] - f["ups_after8"]), 540,
                    f"Slow on late upgrades after 8:00: {int(f['ups_after8'])} vs {int(round(b['med']))} for winners")

    # ---- 10. Early hero deaths
    if "hd5" in f and f["hd5"] > 0:
        b = bm.get(race, orace, "hd5", mmr)
        if b:
            first_t = f.get("hd5_first", 240)
            if b["med"] == 0 and b["mean"] < 0.65 and not won:
                if f["hd5"] == 1:
                    add("hero", 1.9, max(0, first_t - 4),
                        f"Lost hero early at {mmss(first_t)} — winners usually keep their hero alive past 5:00")
                else:
                    add("hero", 2.2, max(0, first_t - 4),
                        f"Lost hero {int(f['hd5'])} times before 5:00 (first at {mmss(first_t)})")
            elif f["hd5"] > b["p75"] and f["hd5"] >= b["med"] + (2 if won else 1.5):
                w_med = int(round(b["med"]))
                cmp_txt = "— winners usually keep theirs alive past 5:00" if w_med == 0 else f"vs {w_med} for winners"
                add("hero", 1.85, max(0, first_t - 4),
                    f"Lost heroes {int(f['hd5'])} times before 5:00 (first at {mmss(first_t)}) {cmp_txt}")
    if L >= 480 and "hd10" in f:
        b = bm.get(race, orace, "hd10", mmr)
        if b and f["hd10"] > b["p75"] and f["hd10"] >= b["med"] + (3 if won else 2):
            first_t = f.get("hd10_first", 360)
            w_med = int(round(b["med"]))
            win_span = " before 10:00" if L >= 600 else ""
            cmp_txt = "— winners usually keep theirs alive" if w_med == 0 else f"vs {w_med} for winners"
            add("hero", 1.55 + 0.2 * (f["hd10"] - b["med"]), max(0, first_t - 4),
                f"Hero died {int(f['hd10'])} times{win_span} (first at {mmss(first_t)}) {cmp_txt}")

    # ---- 11. Army cohesion & value lost in the deciding fight
    wf = f.get("worst_fight")
    if wf:
        net, tc, lost, killed, w_conc, w_bring, w_tot = wf
        b_conc = bm.get(race, orace, "conc", mmr)
        b_bring = bm.get(race, orace, "bring", mmr)
        b_net = bm.get(race, orace, "worst_net", mmr)

        split_hit = (
            w_conc is not None and b_conc is not None
            and w_conc < 65.0 and w_conc <= b_conc["p25"]
            and b_conc["med"] - w_conc >= 14.0 * win_mul
            and lost >= (220 if L < 300 else 350)
        )
        left_out_hit = (
            not split_hit and w_bring is not None and b_bring is not None
            and w_tot >= 800 and w_bring < 56.0 and w_bring <= b_bring["p25"]
            and b_bring["med"] - w_bring >= 14.0 * win_mul
            and lost >= (220 if L < 300 else 350)
        )
        big_loss_hit = (
            b_net is not None
            and net >= max(240 if L < 300 else 480, b_net["p75"] * win_mul)
            and lost >= max(250 if L < 300 else 550, killed * 1.5)
        )

        fight_t = max(0, tc - 4)
        if split_hit and big_loss_hit:
            add("fight", 2.5 + min(1.0, net / 1500.0), fight_t,
                f"Army arrived split in the deciding fight at {mmss(tc)} ({int(round(w_conc))}% together vs {int(round(b_conc['med']))}% for winners; lost {fmt_int(lost)} vs {fmt_int(killed)} killed)")
        elif left_out_hit and big_loss_hit:
            add("fight", 2.4 + min(1.0, net / 1500.0), fight_t,
                f"Left part of the army out of the deciding fight at {mmss(tc)} ({int(round(w_bring))}% there vs {int(round(b_bring['med']))}% for winners; lost {fmt_int(lost)} vs {fmt_int(killed)} killed)")
        elif split_hit:
            add("fight", 1.85 + (b_conc["med"] - w_conc) / 40.0, fight_t,
                f"Army arrived split in the fight at {mmss(tc)} ({int(round(w_conc))}% together vs {int(round(b_conc['med']))}% for winners)")
        elif left_out_hit:
            add("fight", 1.75 + (b_bring["med"] - w_bring) / 40.0, fight_t,
                f"Left part of the army out of the fight at {mmss(tc)} ({int(round(w_bring))}% there vs {int(round(b_bring['med']))}% for winners)")
        elif big_loss_hit:
            add("fight", 2.1 + min(1.0, net / 1500.0), fight_t,
                f"Lost the deciding fight at {mmss(tc)}: {fmt_int(lost)} army lost vs {fmt_int(killed)} killed")

    # Deduplicate: keep highest-impact candidate per category
    best_by_cat = {}
    for item in cands:
        cat = item[0]
        if cat not in best_by_cat or item[1] > best_by_cat[cat][1]:
            best_by_cat[cat] = item

    # Avoid double-counting correlated early-econ reasons when there are other distinct mistakes
    picked = sorted(best_by_cat.values(), key=lambda x: (-x[1], x[2]))
    chosen = []
    econ_cats = {"bases", "third", "workers", "income", "supply", "bank"}
    has_non_econ = any(x[0] not in econ_cats for x in picked)
    econ_used = 0
    for item in picked:
        if len(chosen) >= MAX_TIPS:
            break
        if item[0] in econ_cats and has_non_econ and econ_used >= 2:
            continue
        chosen.append(item)
        if item[0] in econ_cats:
            econ_used += 1

    # Order chronologically (earliest mistake first), breaking ties by highest impact
    chosen.sort(key=lambda x: (x[2], -x[1]))
    return [{"t": t, "k": cat, "text": txt} for cat, _, t, txt in chosen]


# ---------------------------------------------------------------- build pipeline
def signature(con):
    h = hashlib.sha1()
    h.update(f"v={VERSION}".encode())
    for q in ("SELECT count(*),max(played) FROM games", "SELECT count(*) FROM graphs", "SELECT count(*),max(day) FROM ladder_daily"):
        h.update(repr(tuple(con.execute(q).fetchone())).encode())
    for p in [B.CACHE, BUILD_DIR / "summary.json", PS.AC / "fight_factors_games.json.gz",
              PS.AC / "fights.jsonl.gz", PS.AC / "hero_kills_games.jsonl.gz",
              Path(__file__).resolve(), Path(PS.__file__)]:
        if p.exists():
            h.update(f"{p.name}:{p.stat().st_size}:{int(p.stat().st_mtime)}".encode())
    return h.hexdigest()


def put(name, obj, now):
    p = B.OUT / name
    body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)[1:]
    try:
        if re.sub(r'^\{"updated":"[^"]*",', "", p.read_text(encoding="utf-8")) == body:
            return p.stat().st_size, 0
    except OSError:
        pass
    return B.save(name, obj, now, quiet=True), 1


def build(R=None, rate=None, rating_map=None, now=None, force=False):
    t0 = time.time()
    now = now or datetime.now(timezone.utc)
    con = sqlite3.connect(f"file:{B.DB}?mode=ro", uri=True, timeout=60, isolation_level=None)
    sig_ = signature(con)
    try:
        old = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    if not force and old.get("sig") == sig_ and ADVICE_DIR.is_dir() and any(ADVICE_DIR.glob("*.json")):
        con.close()
        print(f"advice: nothing new, {time.time() - t0:.1f} s")
        return

    con.row_factory = sqlite3.Row
    games = B.clock([dict(r) for r in con.execute("SELECT * FROM games WHERE played >= ? ORDER BY played DESC, gid", (B.ECON_FROM,))])
    games = [g for g in games if g["p1_fac"] in RACES and g["p2_fac"] in RACES and g["p1_won"] in (0, 1) and (g["length_s"] or 0) >= B.MIN_LEN]
    con.row_factory = None

    if R is None:
        R = {g: v["r"] for g, v in PS.load_gz(B.CACHE).items() if v.get("r")}
    if rate is None:
        rate = PS.Ratings(con)
    rating_map = rating_map or {}

    rows = collect_sides(con, games, R, rate, rating_map)
    con.close()

    bm = Benchmarks(rows)
    by_gid = defaultdict(dict)
    for r in rows:
        if r["has_replay"]:
            by_gid[r["gid"]][r["i"]] = r

    ADVICE_DIR.mkdir(parents=True, exist_ok=True)
    files, wrote, size, with_tips = set(), 0, 0, 0
    loss_tips, win_tips = 0, 0

    for gid, pair in sorted(by_gid.items()):
        if 0 not in pair or 1 not in pair:
            continue
        sides_out = []
        for i in (0, 1):
            r = pair[i]
            tips = advice_for_side(r, bm)
            res = "win" if r["won"] else "loss"
            if tips:
                with_tips += 1
                if r["won"]:
                    win_tips += len(tips)
                else:
                    loss_tips += len(tips)
            sides_out.append({
                "race": r["race"],
                "res": res,
                "label": WIN_LABEL if r["won"] else LOSS_LABEL,
                "tips": tips,
            })
        fname = f"{gid}.json"
        files.add(fname)
        z, w = put("advice/" + fname, {"sides": sides_out}, now)
        size += z
        wrote += w

    gone = 0
    for p in ADVICE_DIR.glob("*.json"):
        if p.name not in files:
            p.unlink()
            gone += 1

    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sig": sig_}), encoding="utf-8")
    tmp.replace(STATE)
    print(f"advice: {len(files)} games, {with_tips} sides with tips (loss tips {loss_tips}, win tips {win_tips}), "
          f"{size:,} bytes, {wrote} written, {gone} removed, {time.time() - t0:.1f} s")


def main():
    build(force="--force" in sys.argv)


if __name__ == "__main__":
    main()
