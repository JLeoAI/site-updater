"""Aureil's casts for the site: next/public/d/casts.json and next/public/static/casts/*.webp.

  python -I build_casts.py            ask YouTube now
  python -I build_casts.py --auto     the 10-minute run: asks at most every 30 minutes, else only rebuilds from what is kept
  python -I build_casts.py --offline  never asks

Reads the channel's public feed (no key, no AI). The feed holds only 15, so every cast ever seen is kept in cache/casts.json, which is
never served. A cast is joined to a replay only when exactly one fits. When YouTube does not answer, the files stay as they are.
Two files are read when they exist: cast_locks.json {id: {"gid", "points", "stops"}} (the video's clock against the game's), and
cast_asks.json {id: [seconds]} (when he asks for subscribers, as read by a person). Without one, plain captions are tried, then the end.
p always has two entries; what could not be read is {"name": "", "race": null}.
"""
import difflib
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = HERE.parent
PUB = HERE / "public"
CHANNEL = "UCdzLzVUlDioEeTc9iA5_CcA"
URL = "https://www.youtube.com/@AureilCasts"
UA = {"User-Agent": "ArrivalOfTheReplays-bot/1.0"}
FEED_EVERY, CHECK_EVERY, NEW_AT_ONCE = 1740, 86400, 8
ID = re.compile(r"[\w-]{11}", re.A)
RACES = ("Grell", "Legion", "Protectorate", "Xol")
RAWMAP = {"Dune": "Ascension", "Swamp Fever": "Tenebris"}
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015", "m": "http://search.yahoo.com/mrss/"}
COMPANY = re.compile(r"^(Arandi|Marran|Endari|Valkaru|Corsair|Cha'Kru) ")
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"


# ---------- words ----------
def clean(s, n=140):
    """Plain text on one line: no control or direction-changing characters. The page writes it as text, never as HTML."""
    s = unicodedata.normalize("NFC", str(s or ""))
    s = "".join(" " if c in "\r\n\t" else c for c in s if c in "\r\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"))
    return " ".join(s.split())[:n].strip()


def race_of(s):
    s = s.strip().lower()
    hit = [r for r in RACES if s and r.lower().startswith(s)]
    return hit[0] if len(hit) == 1 else None


SIDE = r"(.{1,60}?)\s*[\(\[]\s*([a-z]{1,12})\s*[\)\]]"
LINE = re.compile(rf"^\W*{SIDE}\s*(?:vs?\.?|versus)\s+{SIDE}(?:\s*(?:on|@|-)\s+(.{{1,40}}?))?\s*[.!]*$", re.I)


def versus(desc):
    """'X (P) vs Y (G) on Map', on any of the first lines -> ([(name, race), (name, race)], map words)"""
    for line in str(desc or "").splitlines()[:6]:
        m = LINE.match(clean(line, 200))
        if m:
            a, b = race_of(m[2]), race_of(m[4])
            if a and b:
                return [(clean(m[1], 40), a), (clean(m[3], 40), b)], clean(m[5], 40)
    return None, ""


def map_of(words, maps):
    names = {**{m.lower(): m for m in maps}, **{k.lower(): v for k, v in RAWMAP.items() if v in maps}}
    w = re.sub(r"^(new|the)\s+", "", words.lower().strip())
    if w in names:
        return names[w]
    hit = {names[k] for k in difflib.get_close_matches(w, list(names), n=3, cutoff=.8)} if w else set()
    return hit.pop() if len(hit) == 1 else None


def alike(a, b):
    """How well a name he typed fits one of ours, 0 to 1."""
    a, b = a.casefold().replace(" ", ""), b.casefold().replace(" ", "")
    if a == b:
        return 1.0
    if min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)):
        return .95
    r = difflib.SequenceMatcher(None, a, b).ratio()
    return r if min(len(a), len(b)) >= 4 and r >= .75 else 0.0


def name_of(said, known):
    """The site's own spelling, or what he wrote: only when one name is clearly the one."""
    exact = [k for k in known if k.casefold() == said.casefold()]
    if exact:
        return exact[0]
    hit = sorted(((alike(said, k), k) for k in known), reverse=True)[:2]
    return hit[0][1] if hit and hit[0][0] >= .88 and (len(hit) < 2 or hit[0][0] - hit[1][0] >= .1) else said


LINKED = re.compile(r"playzerospace\.com/\S*?(?:gid=|replay/|game/)(\d{6,24})", re.I)


def replay_of(desc, sides, mp, date, games):
    """The one held game that fits, else None. A replay link in his own words settles it."""
    said = LINKED.findall(str(desc or ""))
    if said:
        hit = {g["gid"] for g in games if g["gid"] in said and g.get("replay")}
        return next(iter(hit)) if len(hit) == 1 and len(set(said)) == 1 else None
    if not sides or not mp:
        return None
    (a, ra), (b, rb) = sides
    fit = []
    for g in games:
        if not g.get("replay") or g["map"] != mp or g["played"] >= date:
            continue
        for n1, f1, n2, f2 in ((g["p1"], g["f1"], g["p2"], g["f2"]), (g["p2"], g["f2"], g["p1"], g["f1"])):
            if f1 == ra and f2 == rb and alike(a, n1) and alike(b, n2):
                fit.append(g["gid"])
                break
    return fit[0] if len(fit) == 1 else None


def named_units(words, races, codex):
    """Units and heroes whose whole name stands in his words, of a race in the game or of no race."""
    text = " " + re.sub(r"[^\w']+", " ", words.casefold()).strip() + " "
    units, heroes = [], []
    for u in codex:
        if u.get("kind") not in ("unit", "hero") or (u.get("race") and races and u["race"] not in races):
            continue
        at = min((text.find(f" {n} ") for n in {u["name"].casefold(), COMPANY.sub("", u["name"]).casefold()} if f" {n} " in text), default=-1)
        if at >= 0:
            (heroes if u["kind"] == "hero" else units).append((at, u["key"]))
    return [k for _, k in sorted(units)], [k for _, k in sorted(heroes)]


def nearly(title, keys, codex):
    """A title word that is all but one unit's name ("Dreadnaughts"), looked for only among what that very replay holds. One fit or none."""
    names = {COMPANY.sub("", u["name"]).casefold(): u["key"] for u in codex if u.get("key") in keys}
    words = [w[:-1] if w.endswith("s") else w for w in re.findall(r"[a-z]{6,}", title.casefold())]
    hit = {names[n] for w in words for n in names if difflib.SequenceMatcher(None, w, n).ratio() >= .88}
    return list(hit) if len(hit) == 1 else []


def fought(gid):
    """What both sides made in a held replay: unit keys, most spent on first, and hero keys."""
    codex = json.loads((PUB / "d/units.json").read_text(encoding="utf-8"))["units"]
    key = {}
    for u in codex:
        for n in (u["name"], COMPANY.sub("", u["name"])):
            key.setdefault(n.casefold(), u)
    cls = json.loads((SITE / "public/static/units.json").read_text(encoding="utf-8"))["units"]
    spent, heroes = Counter(), Counter()
    with gzip.open(SITE / "public/e" / f"{gid}.bin", "rt", encoding="utf-8") as f:
        head = json.loads(f.readline())
        names = {p["N"] for p in head["summary"]["P"] if p.get("T") in (1, 2)}
        for line in f:
            if '"spawn"' not in line:
                continue
            d = json.loads(line)
            if d.get("ev") != "spawn" or d.get("player") not in names:
                continue
            v = cls.get(d.get("cls", ""))
            u = v and key.get(str(v.get("name", "")).casefold())
            if u and u["kind"] == "hero":
                heroes[u["key"]] += 1
            elif u and u["kind"] == "unit":
                c = u.get("cost") or {}
                spent[u["key"]] += ((c.get("hexite") or 0) + (c.get("flux") or 0)) / (c.get("per") or 1) or 1
    return [k for k, _ in spent.most_common()], [k for k, _ in heroes.most_common()]


# ---------- YouTube ----------
def get(url, cap=4_000_000):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
        return r.read(cap)


def read_feed(xml):
    """[{id, title, desc, date}] newest first. Anything that is not this channel's feed raises ValueError."""
    if len(xml) > 2_000_000 or b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
        raise ValueError("not a feed")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise ValueError(str(e))
    if not root.tag.endswith("}feed"):
        raise ValueError("not a feed")
    out = []
    for e in root.findall("a:entry", NS):
        vid, ch = e.findtext("yt:videoId", "", NS), e.findtext("yt:channelId", "", NS)
        title, date = clean(e.findtext("a:title", "", NS)), e.findtext("a:published", "", NS)
        if not ID.fullmatch(vid) or ch != CHANNEL or not title:
            continue
        try:
            date = datetime.fromisoformat(date).astimezone(timezone.utc).isoformat()
        except ValueError:
            continue
        link = e.find("a:link", NS)
        if link is not None and "/shorts/" in (link.get("href") or ""):
            continue
        out.append({"id": vid, "title": title, "desc": (e.findtext("m:group/m:description", "", NS) or "")[:4000], "date": date})
    return out


def standing(vid):
    """True when YouTube still lets it be shown, False when it says no, None when it did not answer."""
    try:
        get(f"https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch?v={vid}", 20000)
        return True
    except urllib.error.HTTPError as e:
        return False if e.code in (400, 401, 403, 404, 410) else None
    except OSError:
        return None


def said_subscribe(text):
    """Seconds at which a caption file says it, one for each stretch of 30 s."""
    out = []
    for e in json.loads(text).get("events", []):
        if "subscrib" in "".join(s.get("utf8", "") for s in e.get("segs") or []).lower():
            t = round(e.get("tStartMs", 0) / 1000)
            if not out or t - out[-1] > 30:
                out.append(t)
    return out


def look(vid):
    """What the video's own public page says: its length, and where he asks, when its captions are plainly there."""
    page = get(f"https://www.youtube.com/watch?v={vid}").decode("utf-8", "replace")
    m = re.search(r'"lengthSeconds":"(\d{1,6})"', page)
    out = {"len": int(m[1]) if m else None, "ask": None}
    m = re.search(r'"captionTracks":(\[.*?\])', page)
    if m:
        try:
            t = [t for t in json.loads(m[1]) if str(t.get("languageCode", "")).startswith("en")]
            if t and t[0]["baseUrl"].startswith("https://www.youtube.com/api/timedtext?"):
                out["ask"] = said_subscribe(get(t[0]["baseUrl"] + "&fmt=json3").decode("utf-8"))
        except (ValueError, KeyError, OSError):
            pass
    return out


def picture(vid):
    big, small = PUB / f"static/casts/{vid}.webp", PUB / f"static/casts/{vid}-480.webp"
    if big.exists() and small.exists():
        return True
    for n in ("maxresdefault", "sddefault", "hqdefault"):
        try:
            raw = get(f"https://i.ytimg.com/vi/{vid}/{n}.jpg")
            break
        except urllib.error.HTTPError:
            continue
        except OSError:
            return False
    else:
        return False
    return shrink(raw, small, 480, 76) and shrink(raw, big, 1280, 78)


def shrink(raw, dst, width, q, ratio="16/9"):
    """Our own copy: cut to the ratio, no wider than asked, nothing written inside it but the picture."""
    if raw[:2] != b"\xff\xd8":
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    (HERE / "cache").mkdir(parents=True, exist_ok=True)
    tmp = HERE / "cache" / (dst.stem + ".tmp.webp")
    vf = f"crop=w='min(iw,ih*{ratio})':h='min(ih,iw/({ratio}))',scale=w='min({width},iw)':h=-2"
    r = subprocess.run([shutil.which("ffmpeg") or FFMPEG, "-v", "error", "-y", "-f", "image2pipe", "-c:v", "mjpeg", "-i", "-", "-frames:v", "1", "-map_metadata", "-1",
                        "-vf", vf, "-c:v", "libwebp", "-quality", str(q), "-f", "webp", str(tmp)],
                       input=raw, capture_output=True, timeout=60)
    if r.returncode or not tmp.exists() or tmp.stat().st_size < 500:
        tmp.unlink(missing_ok=True)
        print("picture not made:", r.stderr.decode("utf-8", "replace")[-200:])
        return False
    os.replace(tmp, dst)
    return True


# ---------- the file ----------
def load(p, other):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return other


def save(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, p)


def fnv(s):
    h = 2166136261
    for b in s.encode():
        h = (h ^ b) * 16777619 & 0xFFFFFFFF
    return f"{h:08x}"


def private_words():
    sys.path.insert(0, str(SITE / "live"))
    import scan
    return lambda s: any(w.decode() in s.lower() for w in scan.WORDS) or scan.STEAM.search(s.encode()) is not None


def refresh(kept, now):
    """Ask YouTube: the feed, then a little about each cast that needs it. Returns whether the feed answered."""
    try:
        new = read_feed(get("https://www.youtube.com/feeds/videos.xml?channel_id=" + CHANNEL, 2_000_001))
    except (OSError, ValueError) as e:
        print("feed not read:", type(e).__name__, str(e)[:120])
        return False
    for e in new:
        k = kept.setdefault(e["id"], {"seen": now, "no": 0})
        k.update({n: e[n] for n in ("title", "desc", "date")})
        k["no"], k["checked"] = 0, now                # in the feed: it is up
    todo = [(v, k) for v, k in sorted(kept.items(), key=lambda x: x[1]["date"], reverse=True)]
    def due(k):
        if k.get("no", 0) >= 2:
            return False
        if not k.get("len"):
            return now - k.get("look_at", 0) > FEED_EVERY
        return k.get("ask") is None and k.get("looked", 0) < 3 and now - k.get("look_at", 0) > CHECK_EVERY
    for v, k in [x for x in todo if due(x[1])][:NEW_AT_ONCE]:
        k["look_at"], k["looked"] = now, k.get("looked", 0) + 1
        try:
            got = look(v)
        except OSError:
            continue
        k["len"], k["ask"] = got["len"] or k.get("len"), got["ask"] if got["ask"] is not None else k.get("ask")
        time.sleep(1)
    for v, k in [x for x in todo if now - x[1].get("checked", 0) > (3600 if x[1].get("no") else CHECK_EVERY)][:NEW_AT_ONCE]:
        up = standing(v)
        if up is not None:
            k["checked"], k["no"] = now, 0 if up else k.get("no", 0) + 1
    for v, k in todo:
        if k.get("no", 0) < 2 and not k.get("pic"):
            k["pic"] = picture(v)
    return True


def build(kept, games, maps, known, codex, locks, asks, hidden, private, units_of=fought):
    """The public list. Everything it needs is handed to it."""
    out = []
    for v, k in kept.items():
        if k.get("no", 0) >= 2 or not k.get("pic"):              # taken down (said no twice), or no picture of it yet
            continue
        sides, words = versus(k["desc"])
        mp = map_of(words, maps)
        lk = locks.get(v) or {}                                  # the game, only where the cast's own screen agreed with it (match_casts.py)
        g = next((g for g in games if g["gid"] == lk.get("gid") and g.get("replay")), None)
        gid = g and g["gid"]
        if g:                                                   # the replay's own spelling, in the order he named them
            mp = g["map"]
            a, b = (g["p1"], g["f1"]), (g["p2"], g["f2"])
            fit = lambda s, x: alike(s[0], x[0]) + (s[1] == x[1])
            sides = [a, b] if not sides or fit(sides[0], a) + fit(sides[1], b) >= fit(sides[0], b) + fit(sides[1], a) else [b, a]
        elif sides:
            sides = [(name_of(n, known), r) for n, r in sides]
        sides = [("name hidden" if fnv(n) in hidden else n, r) for n, r in sides or [("", None), ("", None)]]
        races = {r for _, r in sides if r}
        tu, th = named_units(k["title"], races, codex)
        if gid and k.get("from") != gid:
            try:
                k["made"], k["from"] = [list(x) for x in units_of(gid)], gid
            except (OSError, ValueError, KeyError) as e:
                print("replay not read:", gid, type(e).__name__)
        if gid and k.get("from") == gid:
            units, heroes = (list(x) for x in k["made"])
            tu = tu or nearly(k["title"], units, codex)
        else:                                                   # title, and the words of the description outside the line of players
            rest = " ".join(x for x in k["desc"].splitlines()[:6] if not LINE.match(clean(x, 200)) and "http" not in x)
            du, dh = named_units(rest, races, codex)
            units, heroes = list(dict.fromkeys(tu + du)), list(dict.fromkeys(th + dh))
        n = k.get("len")
        ask = asks.get(v) if isinstance(asks.get(v), list) else k.get("ask")
        ask = [int(s) for s in ask or [] if isinstance(s, (int, float)) and 0 <= s <= (n or 10 ** 6)] or ([max(0, n - 8)] if n else [])
        row = {"id": v, "title": k["title"], "date": k["date"], "len": n, "p": [{"name": a, "race": r} for a, r in sides], "map": mp, "gid": gid,
               "unit": next(iter(tu or units), None), "units": units[:12], "heroes": heroes[:8], "ask": ask,
               "lock": {"points": lk["points"], "stops": lk.get("stops", [])} if gid and lk and lk.get("gid") == gid and len(lk.get("points") or []) > 1 else None}
        if private(json.dumps(row, ensure_ascii=False)):         # one such word would hold up the whole site
            print("left out, a word the scan refuses:", v)
            continue
        out.append(row)
    return sorted(out, key=lambda c: (c["date"], c["id"]), reverse=True)


def main():
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    now, keep = time.time(), HERE / "cache/casts.json"
    st = load(keep, None)
    if st is None and keep.exists():
        sys.exit("cache/casts.json cannot be read: left alone")
    st = st or {"feed_at": 0, "casts": {}}
    before = json.dumps(st, sort_keys=True)
    if "--offline" not in sys.argv and ("--auto" not in sys.argv or now - st["feed_at"] > FEED_EVERY):
        st["feed_at"] = now
        refresh(st["casts"], now)
    try:                                                        # match again what was read before: no video is fetched here
        subprocess.run([sys.executable, "-P", "-E", "-X", "utf8", str(HERE / "match_casts.py"), "--offline"], capture_output=True, timeout=120, cwd=HERE)
    except (OSError, subprocess.TimeoutExpired) as e:
        print("match_casts:", type(e).__name__)
    lst = load(SITE / "public/games.json", {"games": [], "maps": []})
    games = [g for g in lst["games"] if not g.get("len", 0) < 60]
    if not games:
        sys.exit("no games list: left alone")
    players = load(PUB / "d/players.json", {}).get("players", [])
    known = list(dict.fromkeys([n for g in games for n in (g["p1"], g["p2"])] + [p["name"] for p in players]))
    casts = build(st["casts"], games, lst["maps"], known, load(PUB / "d/units.json", {}).get("units", []), load(HERE / "cast_locks.json", {}),
                  load(HERE / "cast_asks.json", {}), set(load(PUB / "d/meta.json", {}).get("hidden", [])), private_words())
    if json.dumps(st, sort_keys=True) != before:
        save(keep, json.dumps(st, ensure_ascii=False, indent=1))
    body = {"channel": {"name": "Aureil Casts", "url": URL, "sub": URL + "?sub_confirmation=1"}, "casts": casts}
    dst = PUB / "d/casts.json"
    old = load(dst, {})
    if {k: old.get(k) for k in body} != body and (casts or not old.get("casts")):
        save(dst, json.dumps({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), **body}, ensure_ascii=False, separators=(",", ":")))
        print("casts.json written:", len(casts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
