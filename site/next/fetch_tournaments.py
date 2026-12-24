"""Polite, zero-brittleness automatic Wardii Cup / ZeroSpace tournament fetcher.

Discovers and updates WardiTV ZeroSpace tournaments from strictly public sources:
  1. WardiTV ZeroSpace YouTube Atom RSS feeds (@WardiTVZS + @WardiTV filtered for ZeroSpace)
     - Discovers new stream VODs and match VODs (including delayed uploads)
     - Extracts Challonge bracket links from video descriptions to catch non-weekly,
       monthly, open, qualifier, or unusually named ZeroSpace cups automatically
  2. Public Challonge embed pages (https://challonge.com/<slug>/module)
     - Probes active/recent incomplete brackets, the next several WTVZSW<N> slugs
       (handling skipped/cancelled weeks), known special series (e.g. WTVZSCGQ1-2),
       and any ZeroSpace slugs discovered via YouTube RSS

Hard guarantees:
  - Rate-limited in --auto mode via site/next/_private/tournament_sync_state.json
    (checks external sources at most once every 6 hours unless --force is passed)
  - NEVER invents empty brackets or fake future weeklies (requires real participants
    and at least 1 completed match or complete state)
  - NEVER assumes weekly cadence or consecutive dates
  - NEVER overwrites or deletes verified past Weeklies (#1-#12) on 404/empty/errors
  - NEVER stores SteamIDs, private tokens, or local user paths in any public JSON
  - Zero-failure guarantee: any network error, HTTP 403/404/429, or missing cup
    logs a crisp 1-line summary and exits 0.

Usage:
  python -I site/next/fetch_tournaments.py --auto
  python -I site/next/fetch_tournaments.py --force
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

DROPIN_DIR = HERE / "tournaments"
PRIVATE_DIR = HERE / "cache"
STATE_PATH = PRIVATE_DIR / "tournament_sync_state.json"
VODS_CACHE_PATH = DROPIN_DIR / "_vods_cache.json"
WATCH_SLUGS_PATH = DROPIN_DIR / "_watch_slugs.json"
WEEKLIES_JSON = DROPIN_DIR / "_baseline.json" if (DROPIN_DIR / "_baseline.json").exists() else (DROPIN_DIR / "baseline_1_12.json")

USER_AGENT = "ArrivalOfTheReplays-bot/1.0"
DEFAULT_MIN_INTERVAL_SEC = 6 * 3600  # 6 hours between automatic network checks
DEFAULT_TIMEOUT_SEC = 18
POLITE_DELAY_SEC = 0.35
LOOKAHEAD_WEEKLIES = 4  # Look 4 slugs ahead to handle skipped/cancelled weeks cleanly

# Verified completed Weeklies #1-#11 are immutable in weeklies.json; never overwrite them.
PROTECTED_COMPLETE_SLUGS = frozenset(f"WTVZSW{i}" for i in range(1, 12))

# Known verified dates for Weeklies #1-#12 (never assumed for #13+)
KNOWN_WEEKLY_DATES: dict[int, str] = {
    1: "2026-09-01",
    2: "2026-09-08",
    3: "2026-09-15",
    4: "2026-09-22",
    5: "2026-09-29",
    6: "2026-10-06",
    7: "2026-10-13",
    8: "2026-10-20",
    9: "2026-10-27",
    10: "2026-11-03",
    11: "2026-11-17",
    12: "2026-11-24",
    13: "2026-12-15",
    14: "2026-12-22",
}

# W12 baseline completed matches already stored in local WTVZSW12.html (11/12 complete, Final open).
# We only emit a WTVZSW12 drop-in when Challonge progresses beyond 11 completed matches or completes.
W12_BASELINE_COMPLETED = 11

# Public YouTube Atom RSS feeds for WardiTV
YOUTUBE_FEEDS: list[dict[str, Any]] = [
    {
        "name": "WardiTVZS",
        "channel_id": "UCbYkLY_BYifoR5XCcV02d7Q",
        "require_zs_keyword": False,  # Dedicated ZeroSpace channel
    },
    {
        "name": "WardiTV",
        "channel_id": "UC-kJ4M7QkznEU9nUDepR1Lw",
        "require_zs_keyword": True,   # Main channel: require ZeroSpace mention
    },
]

# Known non-weekly WardiTV ZeroSpace Challonge prefixes/slugs to watch politely
KNOWN_SPECIAL_SLUGS = ("WTVZSCGQ1", "WTVZSCGQ2")

# Challonge URL path segments that are never tournament slugs
CHALLONGE_RESERVED_SLUGS = frozenset({
    "about", "announcements", "api", "assets", "blog", "communities", "contact",
    "dashboard", "events", "faq", "help", "login", "logout", "module", "new",
    "orgs", "privacy", "search", "settings", "signup", "support", "teams",
    "terms", "tournaments", "users",
})

# Mirror canonical display names from build_tournaments.py (public handles only)
CANONICAL_NAMES: dict[str, str] = {
    "yoru1358": "Yoru",
    "yoru": "Yoru",
    "elazer": "Elazer",
    "clem_sc2": "Clem",
    "clem": "Clem",
    "showtime_462": "ShoWTimE",
    "showtime": "ShoWTimE",
    "am theory": "aM TheoRy",
    "fxotheory": "aM TheoRy",
    "theory": "aM TheoRy",
    "bouhrohh": "Bouhroh",
    "bouhroh": "Bouhroh",
    "daniex24": "Daniex 24",
    "daniex 24": "Daniex 24",
    "wolle_": "Wolle",
    "wolle": "Wolle",
    "zain_x_x": "Zain",
    "zain": "Zain",
    "corsairlv": "Corsair",
    "corsair": "Corsair",
    "meggysen": "Meggy",
    "meggy": "Meggy",
    "shøker": "Shoker",
    "shoker": "Shoker",
    "albino": "not albino",
    "not albino": "not albino",
    "thomap": "thomap",
    "d@rk chicken masalah tristarcie": "D@rk Chicken Masalah TristarCie",
    "nerchio": "Nerchio",
    "aureil": "Aureil",
    "mixu": "Mixu",
    "adagramus": "Adagramus",
    "bubbas": "Bubbas",
    "arrivalofthebirds": "ArrivalOfTheBirds",
    "gensokyocartographer": "GensokyoCartographer",
    "jayxp123": "jayxp123",
    "tailss": "Tailss",
    "markus": "Markus",
    "letalex": "LetaleX",
    "cstrange": "Cstrange",
    "nightz_og": "nightz_OG",
    "groschat": "GrosChat",
    "darkbutdie": "darkbutdie",
    "souperkraze": "Souperkraze",
    "foxer": "FoxeR",
    "gbur": "GBUR",
    "shadowfury333": "Shadowfury333",
}

RACE_CODE = {"Protectorate": "P", "Grell": "G", "Legion": "L", "Xol": "X"}
CODE_RACE = {v: k for k, v in RACE_CODE.items()}

HttpGetFn = Callable[[str, int], tuple[int, str, dict[str, str]]]


def canon_name(raw: str | None) -> str | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    return CANONICAL_NAMES.get(s.lower(), s)


def norm_key(name: str | None) -> str:
    if not name:
        return ""
    c = canon_name(name) or ""
    return re.sub(r"[^a-z0-9]+", "", c.lower())


def default_http_get(url: str, timeout: int = DEFAULT_TIMEOUT_SEC) -> tuple[int, str, dict[str, str]]:
    """Polite stdlib HTTP GET returning (status_code, text_body, lower_headers).

    Never raises on HTTP error responses; returns (status, '', headers) on HTTPError
    and (0, error_msg, {}) on connection/timeout errors.
    """
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), body, headers
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        return int(exc.code), "", headers
    except Exception as exc:
        return 0, f"{type(exc).__name__}: {exc}", {}


def atomic_write_json(path: Path, data: Any, *, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if compact:
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def load_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def parse_iso_date(raw: str | None) -> str | None:
    """Extract YYYY-MM-DD from an ISO-8601 timestamp or human date string."""
    if not raw:
        return None
    s = str(raw).strip()
    m_iso = re.search(r"(?<![0-9])(20\d{2}-\d{2}-\d{2})(?![0-9])", s)
    if m_iso:
        try:
            date.fromisoformat(m_iso.group(1))
            return m_iso.group(1)
        except ValueError:
            pass
    m_hum = re.search(
        r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})(?:,\s*(20\d{2}))?\b",
        s,
        re.IGNORECASE,
    )
    if m_hum:
        mon, day, yr = m_hum.group(1), int(m_hum.group(2)), int(m_hum.group(3) or datetime.now(timezone.utc).year)
        try:
            return datetime.strptime(f"{mon} {day} {yr}", "%B %d %Y").strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def parse_weekly_number(text: str | None) -> int | None:
    if not text:
        return None
    s = str(text)
    m = re.search(r"Weekly\s*#?\s*(\d+)\b", s, re.IGNORECASE)
    if m:
        return int(m.group(1))
    m2 = re.fullmatch(r"WTVZSW(\d+)", s.strip(), re.IGNORECASE)
    if m2:
        return int(m2.group(1))
    return None


def extract_challonge_slugs(text: str | None) -> list[str]:
    """Extract candidate tournament slugs from text containing challonge.com/<slug> links."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    # Match https://challonge.com/<slug> or https://warditv.challonge.com/<slug>
    for m in re.finditer(
        r"https?://(?:[a-z0-9-]+\.)?challonge\.com/(?:[a-z]{2}/)?([A-Za-z0-9][A-Za-z0-9_-]{2,48})(?:[/?#\s\"'<>)]|$)",
        text,
        re.IGNORECASE,
    ):
        slug = m.group(1).strip()
        low = slug.lower()
        if low in CHALLONGE_RESERVED_SLUGS:
            continue
        if low not in seen:
            seen.add(low)
            found.append(slug)
    return found


def parse_vod_title_info(title: str) -> dict[str, Any]:
    """Parse WardiTV ZeroSpace VOD title for players, races, weekly num, and stream flag."""
    out: dict[str, Any] = {
        "is_stream": bool(re.match(r"^\s*LIVE\b", title, re.IGNORECASE)),
        "weekly": parse_weekly_number(title),
        "p1": None,
        "p2": None,
        "r1": [],
        "r2": [],
    }
    if out["is_stream"]:
        return out
    mm = re.match(
        r"^\s*([^(\-–|]+?)\s+vs\.?\s+([^(\-–|]+?)(?:\s*\(([^)]+)\))?(?:\s*[-–|]|$)",
        title,
        re.IGNORECASE,
    )
    if mm:
        out["p1"] = canon_name(mm.group(1).strip())
        out["p2"] = canon_name(mm.group(2).strip())
        tag = (mm.group(3) or "").strip()
        if tag:
            mt = re.match(r"^([PGLX](?:/[PGLX])*)\s*v\s*([PGLX](?:/[PGLX])*)$", tag, re.IGNORECASE)
            if mt:
                out["r1"] = [CODE_RACE[c.upper()] for c in mt.group(1).split("/") if c.upper() in CODE_RACE]
                out["r2"] = [CODE_RACE[c.upper()] for c in mt.group(2).split("/") if c.upper() in CODE_RACE]
    return out


def parse_youtube_rss(xml_text: str, *, require_zs_keyword: bool = False) -> list[dict[str, Any]]:
    """Parse a public YouTube Atom RSS XML feed into clean public VOD dicts."""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
    }
    vods: list[dict[str, Any]] = []
    for ent in root.findall("atom:entry", ns):
        vid = (ent.findtext("yt:videoId", "", ns) or "").strip()
        title = (ent.findtext("atom:title", "", ns) or "").strip()
        published_raw = (ent.findtext("atom:published", "", ns) or "").strip()
        desc = (ent.findtext("media:group/media:description", "", ns) or "").strip()
        if not vid or not title or not re.fullmatch(r"[\w-]{11}", vid):
            continue
        haystack = f"{title}\n{desc}".lower()
        if require_zs_keyword and "zerospace" not in haystack:
            continue
        # Even on @WardiTVZS, skip completely unrelated uploads if any ever appear
        if not require_zs_keyword and not any(
            kw in haystack for kw in ("zerospace", "warditv", "weekly", "challonge", "vs ")
        ):
            continue
        info = parse_vod_title_info(title)
        slugs = extract_challonge_slugs(desc)
        pub_date = parse_iso_date(published_raw)
        vods.append({
            "id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": title,
            "published": pub_date,
            "is_stream": info["is_stream"],
            "weekly": info["weekly"],
            "p1": info["p1"],
            "p2": info["p2"],
            "r1": info["r1"],
            "r2": info["r2"],
            "challonge_slugs": slugs,
        })
    return vods


def fetch_youtube_vods(
    http_get: HttpGetFn,
    *,
    feeds: list[dict[str, Any]] = YOUTUBE_FEEDS,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch public YouTube RSS feeds and return (vod_list, warnings)."""
    by_id: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    for feed in feeds:
        cid = feed["channel_id"]
        url = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
        status, body, _headers = http_get(url, DEFAULT_TIMEOUT_SEC)
        if status != 200 or not body:
            warnings.append(f"yt:{feed['name']}:HTTP_{status}")
            continue
        for v in parse_youtube_rss(body, require_zs_keyword=bool(feed.get("require_zs_keyword"))):
            if v["id"] not in by_id:
                by_id[v["id"]] = v
    return list(by_id.values()), warnings


def is_walkover_scores(scores: list[int] | None, forfeited: Any) -> bool:
    if forfeited:
        return True
    if not scores or len(scores) != 2:
        return False
    a, b = scores
    return a < 0 or b < 0 or a >= 50 or b >= 50


def normalize_round_label(raw_title: str | None, rn: int, max_pos_r: int) -> str:
    if rn < 0:
        return f"Losers Round {abs(rn)}"
    if raw_title:
        tl = raw_title.strip().lower()
        if tl in ("final", "finals", "grand final", "grand finals"):
            return "Final"
        if tl in ("semifinal", "semifinals", "semi-final", "semi-finals"):
            return "Semifinal"
        if tl in ("quarterfinal", "quarterfinals", "quarter-final", "quarter-finals"):
            return "Quarterfinal"
    if rn == max_pos_r:
        return "Final"
    if rn == max_pos_r - 1 and max_pos_r >= 2:
        return "Semifinal"
    if rn == max_pos_r - 2 and max_pos_r >= 3:
        return "Quarterfinal"
    return raw_title.strip() if raw_title else f"Round {rn}"


def clean_challonge_title(raw_title: str | None, slug: str) -> str:
    if not raw_title:
        return slug
    t = html_lib.unescape(raw_title)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\s*[-–|]\s*Challonge\s*$", "", t, flags=re.IGNORECASE).strip()
    # Normalize "Weekly 13" -> "Weekly #13" for visual consistency
    t = re.sub(r"\bWeekly\s+(\d+)\b", r"Weekly #\1", t, flags=re.IGNORECASE)
    return t or slug


def make_short_label(title: str, weekly_num: int | None, slug: str) -> str:
    if weekly_num:
        return f"Weekly #{weekly_num}"
    s = re.sub(r"^WardiTV\s+", "", title, flags=re.IGNORECASE).strip()
    s = re.sub(r"^ZeroSpace\s+", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\bQualifier\b", "Qual", s, flags=re.IGNORECASE)
    if not s:
        return slug
    if len(s) > 26:
        s = s[:25].rstrip() + "…"
    return s


def make_series_name(title: str, weekly_num: int | None) -> str:
    if weekly_num:
        return "WardiTV ZeroSpace Weekly"
    if "christmas" in title.lower():
        return "WardiTV ZeroSpace Christmas Games"
    if "open" in title.lower():
        return "WardiTV ZeroSpace Open"
    if "monthly" in title.lower():
        return "WardiTV ZeroSpace Monthly"
    return "WardiTV ZeroSpace Special"


import subprocess as _subprocess


def fetch_challonge_iris_json(slug: str, timeout: int = DEFAULT_TIMEOUT_SEC) -> tuple[int, dict[str, Any] | None, dict[str, Any] | None]:
    """Fetch public Challonge Iris bracket.json + summary.json via curl with browser headers."""
    ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ref = f"https://challonge.com/{slug}/module"

    def _get(endpoint: str) -> tuple[int, dict[str, Any] | None]:
        url = f"https://challonge.com/api/iris/tournament/{endpoint}.json?url={slug}&embed=1"
        try:
            r = _subprocess.run(
                [
                    "curl", "-sS", "-L", "--max-time", str(timeout),
                    "-H", "Accept: application/json",
                    "-H", f"Referer: {ref}",
                    "-H", f"User-Agent: {ua}",
                    "-w", "\n%{http_code}",
                    url,
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout + 5,
            )
            if r.returncode != 0:
                return 0, None
            parts = r.stdout.rsplit("\n", 1)
            body = parts[0] if len(parts) == 2 else ""
            code = int(parts[1].strip()) if len(parts) == 2 and parts[1].strip().isdigit() else 0
            if code != 200 or not body.strip().startswith("{"):
                return code, None
            return code, json.loads(body)
        except Exception:
            return 0, None

    b_code, bracket = _get("bracket")
    if b_code != 200 or not isinstance(bracket, dict):
        return b_code, None, None
    s_code, summary = _get("summary")
    return 200, bracket, summary if (s_code == 200 and isinstance(summary, dict)) else None


def parse_challonge_iris_json(slug: str, bracket: dict[str, Any], summary: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Parse Challonge Iris API bracket.json (+ optional summary.json) into structured bracket dict."""
    if not isinstance(bracket, dict):
        return None
    t = bracket.get("tournament") or {}
    mbr = bracket.get("matches_by_round") or {}
    if not isinstance(mbr, dict) or not mbr:
        return None
    sa = ((summary or {}).get("data") or {}).get("attributes") or {}

    raw_title = sa.get("name") or t.get("name") or slug
    title = clean_challonge_title(raw_title, slug)
    weekly_num = parse_weekly_number(title) or parse_weekly_number(slug)

    explicit_date: str | None = None
    for src_d in (sa, t):
        for k in ("started_at", "start_at", "completed_at", "created_at"):
            dt = parse_iso_date(src_d.get(k))
            if dt:
                explicit_date = dt
                break
        if explicit_date:
            break

    raw_parts = bracket.get("participants") or {}
    p_by_id: dict[int, dict[str, Any]] = {}
    if isinstance(raw_parts, dict):
        for k, pt in raw_parts.items():
            if isinstance(pt, dict):
                pid = int(pt.get("id") or k)
                p_by_id[pid] = pt
    elif isinstance(raw_parts, list):
        for pt in raw_parts:
            if isinstance(pt, dict) and pt.get("id") is not None:
                p_by_id[int(pt["id"])] = pt

    round_titles_by_num: dict[int, str] = {}
    for robj in bracket.get("rounds") or []:
        if isinstance(robj, dict) and robj.get("number") is not None:
            rt = robj.get("title")
            if rt:
                round_titles_by_num[int(robj["number"])] = str(rt)

    round_keys = sorted((int(k) for k in mbr.keys()), key=lambda r: (0 if r > 0 else 1, abs(r)))
    pos_rounds = [r for r in round_keys if r > 0]
    max_pos_r = max(pos_rounds) if pos_rounds else 1

    participants: dict[int, dict[str, Any]] = {}
    for pid, pt in p_by_id.items():
        dname = pt.get("display_name") or pt.get("name")
        if dname:
            participants[pid] = {
                "name": canon_name(dname) or str(dname).strip(),
                "seed": int(pt["seed"]) if pt.get("seed") is not None else None,
            }

    matches: list[dict[str, Any]] = []
    rounds_seen: list[str] = []
    ident_to_match_id: dict[int, str] = {}
    completed_matches = 0
    raw_match_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []

    match_seq = 0
    for rn in round_keys:
        rlabel = normalize_round_label(round_titles_by_num.get(rn), rn, max_pos_r)
        if rlabel not in rounds_seen:
            rounds_seen.append(rlabel)
        for rm in mbr.get(str(rn)) or []:
            match_seq += 1
            ident = rm.get("identifier")
            mn = int(ident) if isinstance(ident, int) else match_seq
            mid = f"{slug.lower()}-r{rn}-m{mn}"
            if isinstance(ident, int):
                ident_to_match_id[ident] = mid

            p1_id = rm.get("player1_id")
            p2_id = rm.get("player2_id")
            p1_obj = p_by_id.get(int(p1_id)) if p1_id is not None else (rm.get("player1") or {})
            p2_obj = p_by_id.get(int(p2_id)) if p2_id is not None else (rm.get("player2") or {})
            p1_obj = p1_obj or {}
            p2_obj = p2_obj or {}

            p1_name = canon_name(p1_obj.get("display_name") or p1_obj.get("name"))
            p2_name = canon_name(p2_obj.get("display_name") or p2_obj.get("name"))

            raw_scores = rm.get("scores") or []
            parsed_scores: list[int] | None = None
            if len(raw_scores) == 2:
                try:
                    parsed_scores = [int(raw_scores[0]), int(raw_scores[1])]
                except (TypeError, ValueError):
                    parsed_scores = None
            walkover = is_walkover_scores(parsed_scores, rm.get("forfeited"))

            wid = rm.get("winner_id")
            winner_side: int | None = None
            if wid is not None:
                if p1_id is not None and int(p1_id) == int(wid):
                    winner_side = 1
                elif p2_id is not None and int(p2_id) == int(wid):
                    winner_side = 2

            m_state = str(rm.get("state") or "open").lower()
            if m_state == "complete" or winner_side is not None:
                completed_matches += 1

            max_sc = max(parsed_scores) if (parsed_scores and not walkover) else 0
            if rlabel == "Final":
                bo = 7 if max_sc >= 4 else 5
            else:
                bo = 5 if max_sc >= 3 else 3

            p1_dict: dict[str, Any] = {"name": p1_name or "TBD"}
            if p1_name and p1_obj.get("seed") is not None:
                p1_dict["seed"] = int(p1_obj["seed"])
            p2_dict: dict[str, Any] = {"name": p2_name or "TBD"}
            if p2_name and p2_obj.get("seed") is not None:
                p2_dict["seed"] = int(p2_obj["seed"])

            m_obj: dict[str, Any] = {
                "id": mid,
                "round": rlabel,
                "rn": rn,
                "mn": mn,
                "bo": bo,
                "p1": p1_dict,
                "p2": p2_dict,
                "score": parsed_scores if (parsed_scores and not walkover) else None,
                "winner": winner_side,
                "walkover": walkover,
                "cast": False,
            }
            if parsed_scores and not walkover:
                total_g = parsed_scores[0] + parsed_scores[1]
                if 1 <= total_g <= bo:
                    m_obj["games"] = [
                        {"n": gi, "r1": None, "r2": None, "w": None}
                        for gi in range(1, total_g + 1)
                    ]
            raw_match_rows.append((rm, m_obj))
            matches.append(m_obj)

    for rm, m_obj in raw_match_rows:
        pre1 = rm.get("player1_prereq_identifier")
        pre2 = rm.get("player2_prereq_identifier")
        if isinstance(pre1, int) and pre1 in ident_to_match_id and not rm.get("player1_is_prereq_match_loser"):
            m_obj["f1"] = ident_to_match_id[pre1]
        if isinstance(pre2, int) and pre2 in ident_to_match_id and not rm.get("player2_is_prereq_match_loser"):
            m_obj["f2"] = ident_to_match_id[pre2]

    final_m = next((x for x in reversed(matches) if x["round"] == "Final"), None)
    champion_obj: dict[str, Any] | None = None
    if final_m and final_m.get("winner") in (1, 2):
        w_p = final_m["p1"] if final_m["winner"] == 1 else final_m["p2"]
        l_p = final_m["p2"] if final_m["winner"] == 1 else final_m["p1"]
        sc = final_m.get("score")
        sc_txt = f"{max(sc)}–{min(sc)}" if sc else None
        champion_obj = {
            "name": w_p["name"],
            "race": w_p.get("race"),
            "runner_up": l_p["name"],
            "runner_up_race": l_p.get("race"),
            "score": sc_txt,
        }

    raw_state = str(sa.get("state") or t.get("state") or "pending").lower()
    status = "complete" if (raw_state == "complete" or champion_obj is not None) else raw_state

    return {
        "slug": slug,
        "id": slug.lower(),
        "title": title,
        "weekly_num": weekly_num,
        "raw_state": raw_state,
        "status": status,
        "explicit_date": explicit_date,
        "players_count": len(participants),
        "participants": list(participants.values()),
        "completed_matches": completed_matches,
        "total_matches": len(matches),
        "format": "All matches BO3, finals BO5.",
        "map_pool": ["Starsand", "Tenebris", "Ascension", "Coastal Outpost", "Canyon"],
        "bracket_url": f"https://challonge.com/{slug}",
        "rounds": rounds_seen,
        "matches": matches,
        "champion": champion_obj,
    }


def _extract_next_f_payload(raw_html: str) -> str:
    """Decode and join Next.js App Router self.__next_f.push([1, "..."]) chunks."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', raw_html, re.S)
    if not chunks:
        return ""
    parts: list[str] = []
    for c in chunks:
        try:
            parts.append(json.loads('"' + c + '"'))
        except json.JSONDecodeError:
            continue
    return "".join(parts)


def _find_json_object_at(text: str, start_idx: int) -> dict[str, Any] | None:
    """Extract a balanced JSON object starting at text[start_idx] == '{'."""
    if start_idx < 0 or start_idx >= len(text) or text[start_idx] != "{":
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start_idx, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start_idx : i + 1])
                        return obj if isinstance(obj, dict) else None
                    except json.JSONDecodeError:
                        return None
    return None


def parse_challonge_module_html(slug: str, raw_html: str) -> dict[str, Any] | None:
    """Parse a public Challonge /module HTML page into a structured bracket dict.

    Supports both legacy window._initialStoreState['TournamentStore'] and Challonge's
    Next.js App Router payload (self.__next_f.push([1, ...]) + Iris bracket API).
    Returns None if no TournamentStore/bracket exists (e.g. unstarted signup stub or 404 page).
    """
    if not raw_html:
        return None
    ts: dict[str, Any] | None = None
    m = re.search(
        r"window\._initialStoreState\['TournamentStore'\]\s*=\s*(\{.*?\});\s*(?:window\._initialStoreState|</script>)",
        raw_html,
        re.S,
    )
    if not m:
        m = re.search(r"window\._initialStoreState\['TournamentStore'\]\s*=\s*(\{.*?\});", raw_html)
    if m:
        try:
            ts = json.loads(m.group(1))
        except json.JSONDecodeError:
            ts = None

    if ts is None and "__next_f" in raw_html:
        nf = _extract_next_f_payload(raw_html)
        if nf:
            # Check if Next.js RSC payload embeds matches_by_round directly
            idx_mbr = nf.find('"matches_by_round"')
            if idx_mbr >= 0:
                brace = nf.rfind("{", 0, idx_mbr)
                while brace >= 0:
                    cand = _find_json_object_at(nf, brace)
                    if isinstance(cand, dict) and isinstance(cand.get("matches_by_round"), dict):
                        ts = cand
                        break
                    brace = nf.rfind("{", 0, brace)
            # Challonge Next.js /module hydrates bracket matches from Iris API
            if ts is None and (slug.lower() in nf.lower() or '"tournamentUrl"' in nf):
                code, bracket, summary = fetch_challonge_iris_json(slug, DEFAULT_TIMEOUT_SEC)
                if code == 200 and isinstance(bracket, dict):
                    return parse_challonge_iris_json(slug, bracket, summary)

    if not isinstance(ts, dict):
        return None

    t = ts.get("tournament") or {}
    mbr = ts.get("matches_by_round") or {}
    if not isinstance(mbr, dict) or not mbr:
        return None

    # Extract title from og:title or <title>
    og_m = re.search(
        r"<meta[^>]+(?:property=['\"]og:title['\"][^>]+content=['\"]([^'\"]+)['\"]|content=['\"]([^'\"]+)['\"][^>]+property=['\"]og:title['\"])",
        raw_html,
        re.IGNORECASE,
    )
    raw_title = (og_m.group(1) or og_m.group(2)) if og_m else None
    if not raw_title:
        tt_m = re.search(r"<title>(.*?)</title>", raw_html, re.S | re.IGNORECASE)
        raw_title = tt_m.group(1) if tt_m else slug
    title = clean_challonge_title(raw_title, slug)
    weekly_num = parse_weekly_number(title) or parse_weekly_number(slug)

    # Extract explicit date if present anywhere in tournament object, matches, or HTML start block
    explicit_date: str | None = None
    for k in ("started_at", "start_at", "completed_at", "created_at"):
        dt = parse_iso_date(t.get(k))
        if dt:
            explicit_date = dt
            break
    if not explicit_date:
        # Check match underway_at / scheduled_time
        match_dates: list[str] = []
        for ms in mbr.values():
            for rm in ms or []:
                for mk in ("underway_at", "scheduled_time", "completed_at"):
                    dt = parse_iso_date(rm.get(mk))
                    if dt:
                        match_dates.append(dt)
        if match_dates:
            explicit_date = min(match_dates)
    if not explicit_date:
        # Check human "Start <Month> <Day>, <Year>" text if present (e.g. full page or future module)
        txt = html_lib.unescape(re.sub(r"<[^>]+>", " ", raw_html))
        sm = re.search(
            r"\bStart(?:\s+Time)?\s+([A-Z][a-z]+\s+\d{1,2}(?:,\s*20\d{2})?)",
            txt,
        )
        if sm:
            explicit_date = parse_iso_date(sm.group(1))

    # Extract optional format / map pool if present in HTML text
    fmt = "All matches BO3, finals BO5."
    map_pool: list[str] = []
    txt_for_meta = html_lib.unescape(re.sub(r"<[^>]+>", " ", raw_html))
    mf = re.search(r"Format\s*:\s*([^.\n]{4,120}\.)", txt_for_meta)
    if mf:
        fmt = re.sub(r"\s+", " ", mf.group(1)).strip()
    mm = re.search(r"Map Pool\s*:\s*([^\n]{4,160}?)(?:\s+Veto|\s+Format|$)", txt_for_meta)
    if mm:
        map_pool = [x.strip() for x in mm.group(1).split(",") if x.strip()]

    # Round labels from Challonge rounds array
    round_titles_by_num: dict[int, str] = {}
    for robj in ts.get("rounds") or []:
        if isinstance(robj, dict) and robj.get("number") is not None:
            rt = robj.get("title")
            if rt:
                round_titles_by_num[int(robj["number"])] = str(rt)

    round_keys = sorted((int(k) for k in mbr.keys()), key=lambda r: (0 if r > 0 else 1, abs(r)))
    pos_rounds = [r for r in round_keys if r > 0]
    max_pos_r = max(pos_rounds) if pos_rounds else 1

    participants: dict[int, dict[str, Any]] = {}
    matches: list[dict[str, Any]] = []
    rounds_seen: list[str] = []
    ident_to_match_id: dict[int, str] = {}
    completed_matches = 0
    raw_match_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []

    match_seq = 0
    for rn in round_keys:
        rlabel = normalize_round_label(round_titles_by_num.get(rn), rn, max_pos_r)
        if rlabel not in rounds_seen:
            rounds_seen.append(rlabel)
        for rm in mbr.get(str(rn)) or []:
            match_seq += 1
            ident = rm.get("identifier")
            mn = int(ident) if isinstance(ident, int) else match_seq
            mid = f"{slug.lower()}-r{rn}-m{mn}"
            if isinstance(ident, int):
                ident_to_match_id[ident] = mid

            p1_obj = rm.get("player1") or {}
            p2_obj = rm.get("player2") or {}
            for po in (p1_obj, p2_obj):
                pid = po.get("id")
                dname = po.get("display_name")
                if pid and dname:
                    participants[int(pid)] = {
                        "name": canon_name(dname) or str(dname).strip(),
                        "seed": int(po["seed"]) if po.get("seed") is not None else None,
                    }

            p1_name = canon_name(p1_obj.get("display_name"))
            p2_name = canon_name(p2_obj.get("display_name"))

            raw_scores = rm.get("scores") or []
            parsed_scores: list[int] | None = None
            if len(raw_scores) == 2:
                try:
                    parsed_scores = [int(raw_scores[0]), int(raw_scores[1])]
                except (TypeError, ValueError):
                    parsed_scores = None
            walkover = is_walkover_scores(parsed_scores, rm.get("forfeited"))

            wid = rm.get("winner_id")
            winner_side: int | None = None
            if wid is not None:
                if p1_obj.get("id") == wid:
                    winner_side = 1
                elif p2_obj.get("id") == wid:
                    winner_side = 2

            m_state = str(rm.get("state") or "open").lower()
            if m_state == "complete" or winner_side is not None:
                completed_matches += 1

            # Infer best_of cleanly: Final is BO5 (or higher if score >= 4), others BO3 (or BO5 if max score >= 3)
            max_sc = max(parsed_scores) if (parsed_scores and not walkover) else 0
            if rlabel == "Final":
                bo = 7 if max_sc >= 4 else 5
            else:
                bo = 5 if max_sc >= 3 else 3

            p1_dict: dict[str, Any] = {"name": p1_name or "TBD"}
            if p1_name and p1_obj.get("seed") is not None:
                p1_dict["seed"] = int(p1_obj["seed"])
            p2_dict: dict[str, Any] = {"name": p2_name or "TBD"}
            if p2_name and p2_obj.get("seed") is not None:
                p2_dict["seed"] = int(p2_obj["seed"])

            m_obj: dict[str, Any] = {
                "id": mid,
                "round": rlabel,
                "rn": rn,
                "mn": mn,
                "bo": bo,
                "p1": p1_dict,
                "p2": p2_dict,
                "score": parsed_scores if (parsed_scores and not walkover) else None,
                "winner": winner_side,
                "walkover": walkover,
                "cast": False,
            }
            if parsed_scores and not walkover:
                total_g = parsed_scores[0] + parsed_scores[1]
                if 1 <= total_g <= bo:
                    m_obj["games"] = [
                        {"n": gi, "r1": None, "r2": None, "w": None}
                        for gi in range(1, total_g + 1)
                    ]
            raw_match_rows.append((rm, m_obj))
            matches.append(m_obj)

    # Wire exact feeder match IDs from Challonge prereq identifiers (works even while underway!)
    for rm, m_obj in raw_match_rows:
        pre1 = rm.get("player1_prereq_identifier")
        pre2 = rm.get("player2_prereq_identifier")
        if isinstance(pre1, int) and pre1 in ident_to_match_id and not rm.get("player1_is_prereq_match_loser"):
            m_obj["f1"] = ident_to_match_id[pre1]
        if isinstance(pre2, int) and pre2 in ident_to_match_id and not rm.get("player2_is_prereq_match_loser"):
            m_obj["f2"] = ident_to_match_id[pre2]

    # Compute champion from Final match if decided
    final_m = next((x for x in reversed(matches) if x["round"] == "Final"), None)
    champion_obj: dict[str, Any] | None = None
    if final_m and final_m.get("winner") in (1, 2):
        w_p = final_m["p1"] if final_m["winner"] == 1 else final_m["p2"]
        l_p = final_m["p2"] if final_m["winner"] == 1 else final_m["p1"]
        sc = final_m.get("score")
        sc_txt = f"{max(sc)}–{min(sc)}" if sc else None
        champion_obj = {
            "name": w_p["name"],
            "race": w_p.get("race"),
            "runner_up": l_p["name"],
            "runner_up_race": l_p.get("race"),
            "score": sc_txt,
        }

    raw_state = str(t.get("state") or "pending").lower()
    status = "complete" if (raw_state == "complete" or champion_obj is not None) else raw_state

    return {
        "slug": slug,
        "id": slug.lower(),
        "title": title,
        "weekly_num": weekly_num,
        "raw_state": raw_state,
        "status": status,
        "explicit_date": explicit_date,
        "players_count": len(participants),
        "participants": list(participants.values()),
        "completed_matches": completed_matches,
        "total_matches": len(matches),
        "format": fmt,
        "map_pool": map_pool,
        "bracket_url": f"https://challonge.com/{slug}",
        "rounds": rounds_seen,
        "matches": matches,
        "champion": champion_obj,
    }


def is_zerospace_tournament(parsed: dict[str, Any], *, from_zs_vod: bool = False) -> bool:
    if from_zs_vod:
        return True
    title_low = (parsed.get("title") or "").lower()
    slug_low = (parsed.get("slug") or "").lower()
    if "zerospace" in title_low or slug_low.startswith("wtvzs"):
        return True
    return False


def is_publishable_tournament(parsed: dict[str, Any]) -> tuple[bool, str]:
    """Strict gate preventing empty brackets or cancelled/unstarted weeklies from being emitted."""
    players_n = int(parsed.get("players_count") or 0)
    done_n = int(parsed.get("completed_matches") or 0)
    raw_state = (parsed.get("raw_state") or "").lower()
    if players_n < 2:
        return False, f"only {players_n} participants"
    if done_n < 1 and raw_state != "complete":
        return False, f"state={raw_state} with 0 completed matches"
    return True, "ok"


def _date_diff_days(d1: str | None, d2: str | None) -> int | None:
    if not d1 or not d2:
        return None
    try:
        return (date.fromisoformat(d1[:10]) - date.fromisoformat(d2[:10])).days
    except ValueError:
        return None


def _title_tokens(text: str) -> set[str]:
    stop = {"warditv", "zerospace", "live", "the", "and", "for", "cup", "tournament", "challonge", "stream"}
    toks = set(re.findall(r"[a-z0-9]+", text.lower()))
    return {t for t in toks if len(t) >= 3 and t not in stop}


def match_vods_to_event(
    event: dict[str, Any],
    all_vods: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[frozenset[str], dict[str, Any]]]:
    """Match a stream VOD and per-match VODs to a tournament flexibly.

    Handles:
      - Weekly #N explicit number in VOD title (highest priority; immune to Wardi copy-pasting
        last week's Challonge link in the description)
      - Non-weekly / special cups via Challonge slug in description, title keyword overlap,
        or date window (VOD published -1..+5 days from tournament date, matching bracket players)
    """
    slug_low = (event.get("slug") or "").lower()
    wn = int(event.get("num") or 0) or None
    ev_date = event.get("date")
    ev_tokens = _title_tokens(event.get("title") or "")

    # Build set of player pairs and player names present in this event
    bracket_pairs: set[frozenset[str]] = set()
    bracket_players: set[str] = set()
    for m in event.get("matches") or []:
        k1 = norm_key((m.get("p1") or {}).get("name"))
        k2 = norm_key((m.get("p2") or {}).get("name"))
        if k1 and k1 != "tbd":
            bracket_players.add(k1)
        if k2 and k2 != "tbd":
            bracket_players.add(k2)
        if k1 and k2 and k1 != "tbd" and k2 != "tbd":
            bracket_pairs.add(frozenset((k1, k2)))

    stream_vod: dict[str, Any] | None = None
    match_vods: dict[frozenset[str], dict[str, Any]] = {}

    for v in all_vods:
        v_wn = v.get("weekly")
        v_slugs = {s.lower() for s in (v.get("challonge_slugs") or [])}
        v_date = v.get("published")
        v_title = v.get("title") or ""
        v_is_stream = bool(v.get("is_stream"))

        # Check explicit weekly mismatch first: never assign a "Weekly #11" VOD to Weekly #10 or a special cup
        if v_wn is not None and wn is not None and int(v_wn) != int(wn):
            continue
        if v_wn is not None and wn is None:
            continue

        belongs = False
        if wn is not None and v_wn is not None and int(v_wn) == int(wn):
            belongs = True
        elif slug_low and slug_low in v_slugs and v_wn is None:
            belongs = True
        else:
            # Flexible non-weekly or untagged match: check title similarity or date window
            dd = _date_diff_days(v_date, ev_date)  # positive = VOD uploaded after event
            in_window = dd is not None and (-1 <= dd <= 5)
            v_tokens = _title_tokens(v_title)
            title_overlap = len(ev_tokens & v_tokens) >= 2 if (ev_tokens and v_tokens) else False
            if v_is_stream:
                if title_overlap and (dd is None or -2 <= dd <= 7):
                    belongs = True
                elif in_window and wn is None and not v_wn:
                    belongs = True
            else:
                pk1, pk2 = norm_key(v.get("p1")), norm_key(v.get("p2"))
                pair = frozenset((pk1, pk2)) if (pk1 and pk2) else None
                if pair and pair in bracket_pairs and (title_overlap or in_window):
                    belongs = True

        if not belongs:
            continue

        if v_is_stream:
            if stream_vod is None:
                stream_vod = {
                    "id": v["id"],
                    "url": v["url"],
                    "title": v_title,
                    **({"len": v["len"]} if v.get("len") else {}),
                }
        else:
            pk1, pk2 = norm_key(v.get("p1")), norm_key(v.get("p2"))
            if pk1 and pk2:
                pair = frozenset((pk1, pk2))
                if pair in bracket_pairs and pair not in match_vods:
                    match_vods[pair] = v

    return stream_vod, match_vods


def infer_event_date(
    parsed: dict[str, Any],
    all_vods: list[dict[str, Any]],
    existing_dropin: dict[str, Any] | None,
    state: dict[str, Any],
    today_utc: str,
) -> str:
    """Determine accurate tournament date without ever assuming weekly cadence."""
    slug = parsed["slug"]
    wn = parsed.get("weekly_num")

    # 1. Explicit date parsed from Challonge tournament/matches
    if parsed.get("explicit_date"):
        return parsed["explicit_date"]

    # 2. Known verified date for Weeklies #1-#12
    if wn and wn in KNOWN_WEEKLY_DATES:
        return KNOWN_WEEKLY_DATES[wn]

    # 3. Matching YouTube LIVE stream VOD date (or earliest matching match VOD date)
    slug_low = slug.lower()
    ev_tokens = _title_tokens(parsed.get("title") or "")
    stream_dates: list[str] = []
    match_dates: list[str] = []
    for v in all_vods:
        v_date = v.get("published")
        if not v_date:
            continue
        v_wn = v.get("weekly")
        v_slugs = {s.lower() for s in (v.get("challonge_slugs") or [])}
        matched = False
        if wn and v_wn and int(wn) == int(v_wn):
            matched = True
        elif not v_wn and slug_low in v_slugs:
            matched = True
        elif not wn and not v_wn and len(ev_tokens & _title_tokens(v.get("title") or "")) >= 2:
            matched = True
        if matched:
            if v.get("is_stream"):
                stream_dates.append(v_date)
            else:
                match_dates.append(v_date)
    if stream_dates:
        return min(stream_dates)
    if match_dates:
        return min(match_dates)

    # 4. Previously recorded date on existing drop-in or sync state (never drift on re-fetches)
    if existing_dropin and parse_iso_date(existing_dropin.get("date")):
        return str(existing_dropin["date"])[:10]
    first_seen = (state.get("first_seen_dates") or {}).get(slug_low)
    if parse_iso_date(first_seen):
        return str(first_seen)[:10]

    # 5. Record today's UTC date as first_seen so future runs stay pinned
    state.setdefault("first_seen_dates", {})[slug_low] = today_utc
    return today_utc


def build_dropin_event(
    parsed: dict[str, Any],
    ev_date: str,
    all_vods: list[dict[str, Any]],
) -> dict[str, Any]:
    """Convert parsed Challonge module data + matched VODs into site/next/tournaments/<slug>.json."""
    slug = parsed["slug"]
    wn = parsed.get("weekly_num")
    title = parsed["title"]

    event: dict[str, Any] = {
        "id": slug.lower(),
        "slug": slug,
        "num": int(wn) if wn else 0,
        "series": make_series_name(title, wn),
        "title": f"WardiTV ZeroSpace Weekly #{wn}" if wn else title,
        "short": make_short_label(title, wn, slug),
        "date": ev_date,
        "caster": "warditv",
        "status": parsed["status"],
        "players_count": int(parsed["players_count"]),
        "format": parsed["format"],
        "map_pool": parsed["map_pool"],
        "bracket_url": parsed["bracket_url"],
        "stream_vod": None,
        "champion": parsed["champion"],
        "rounds": parsed["rounds"],
        "matches": parsed["matches"],
    }

    stream_vod, match_vods = match_vods_to_event(event, all_vods)
    if stream_vod:
        event["stream_vod"] = stream_vod

    # Attach per-match VODs and races stated in VOD titles
    for m in event["matches"]:
        k1 = norm_key((m.get("p1") or {}).get("name"))
        k2 = norm_key((m.get("p2") or {}).get("name"))
        if not k1 or not k2 or k1 == "tbd" or k2 == "tbd":
            continue
        pair = frozenset((k1, k2))
        vhit = match_vods.get(pair)
        if vhit:
            m["cast"] = True
            m["vod"] = {
                "id": vhit["id"],
                "title": vhit["title"],
                **({"len": vhit["len"]} if vhit.get("len") else {}),
            }
            vp1_k = norm_key(vhit.get("p1"))
            flipped = vp1_k == k2 and vp1_k != k1
            vr1 = vhit.get("r2" if flipped else "r1") or []
            vr2 = vhit.get("r1" if flipped else "r2") or []
            if vr1 and not m["p1"].get("race"):
                m["p1"]["race"] = vr1[0]
                m["p1"]["how"] = "stated"
                if len(set(vr1)) > 1:
                    m["p1"]["seq"] = "/".join(RACE_CODE[x] for x in vr1 if x in RACE_CODE)
            if vr2 and not m["p2"].get("race"):
                m["p2"]["race"] = vr2[0]
                m["p2"]["how"] = "stated"
                if len(set(vr2)) > 1:
                    m["p2"]["seq"] = "/".join(RACE_CODE[x] for x in vr2 if x in RACE_CODE)
            if m.get("games"):
                for g in m["games"]:
                    if not g.get("r1") and m["p1"].get("race"):
                        g["r1"] = m["p1"]["race"]
                    if not g.get("r2") and m["p2"].get("race"):
                        g["r2"] = m["p2"]["race"]

    # Refresh champion races if Final VOD gave races
    if event.get("champion"):
        final_m = next((x for x in reversed(event["matches"]) if x["round"] == "Final"), None)
        if final_m and final_m.get("winner") in (1, 2):
            w_p = final_m["p1"] if final_m["winner"] == 1 else final_m["p2"]
            l_p = final_m["p2"] if final_m["winner"] == 1 else final_m["p1"]
            if not event["champion"].get("race") and w_p.get("race"):
                event["champion"]["race"] = w_p["race"]
            if not event["champion"].get("runner_up_race") and l_p.get("race"):
                event["champion"]["runner_up_race"] = l_p["race"]

    return event


def _count_completed(ev: dict[str, Any]) -> int:
    return sum(1 for m in (ev.get("matches") or []) if m.get("winner") in (1, 2))


def _count_vods(ev: dict[str, Any]) -> int:
    return (1 if ev.get("stream_vod") else 0) + sum(1 for m in (ev.get("matches") or []) if m.get("vod"))


def collect_candidate_slugs(
    dropin_dir: Path,
    vods: list[dict[str, Any]],
    today_utc: str,
    watch_slugs_path: Path | None = None,
) -> tuple[list[str], set[str]]:
    """Build an ordered, deduplicated list of Challonge slugs to probe politely.

    Returns (candidate_slugs, vod_discovered_slugs_lower).
    """
    candidates: list[str] = []
    seen_low: set[str] = set()
    vod_slugs_low: set[str] = set()

    def add_slug(s: str) -> None:
        s_clean = s.strip()
        if not s_clean:
            return
        low = s_clean.lower()
        if low in CHALLONGE_RESERVED_SLUGS:
            return
        if s_clean.upper() in PROTECTED_COMPLETE_SLUGS:
            return
        if low not in seen_low:
            seen_low.add(low)
            candidates.append(s_clean)

    # 1. Determine highest weekly number already present (baseline 12 from weeklies.json + W12.html)
    max_weekly = 12
    max_cgq = 2
    recent_cutoff = date.fromisoformat(today_utc) - timedelta(days=14)

    # Inspect existing drop-ins: re-check incomplete or recent drop-ins, and track max numbers
    if dropin_dir.is_dir():
        for fp in sorted(dropin_dir.glob("*.json")):
            if fp.name.startswith("_") or fp.name == "baseline_1_12.json":
                continue
            ev = load_json_safe(fp, None)
            if not isinstance(ev, dict):
                continue
            slug = str(ev.get("slug") or fp.stem)
            wn = parse_weekly_number(slug) or int(ev.get("num") or 0) or None
            if wn and wn > max_weekly:
                max_weekly = wn
            mcgq = re.fullmatch(r"WTVZSCGQ(\d+)", slug, re.IGNORECASE)
            if mcgq and int(mcgq.group(1)) > max_cgq:
                max_cgq = int(mcgq.group(1))
            # Re-check if incomplete or within 14 days (for late Finals / VOD updates)
            ev_dt_str = parse_iso_date(ev.get("date"))
            is_recent = False
            if ev_dt_str:
                try:
                    is_recent = date.fromisoformat(ev_dt_str) >= recent_cutoff
                except ValueError:
                    pass
            if ev.get("status") != "complete" or is_recent:
                add_slug(slug)

    # 2. Check WTVZSW12 if no completed wtvzsw12.json exists yet (currently underway 11/12)
    w12_drop = load_json_safe(dropin_dir / "wtvzsw12.json", None)
    if not (isinstance(w12_drop, dict) and w12_drop.get("status") == "complete"):
        add_slug("WTVZSW12")

    # 3. Sequential lookahead WTVZSW{max+1..max+LOOKAHEAD_WEEKLIES} (handles skipped weeks!)
    for n in range(max_weekly + 1, max_weekly + LOOKAHEAD_WEEKLIES + 1):
        add_slug(f"WTVZSW{n}")

    # 4. Known special WardiTV ZeroSpace slugs
    for s in KNOWN_SPECIAL_SLUGS:
        add_slug(s)
    if max_cgq >= 2:
        add_slug(f"WTVZSCGQ{max_cgq + 1}")

    # 5. Any Challonge slugs discovered in ZeroSpace YouTube VOD descriptions!
    for v in vods:
        for s in v.get("challonge_slugs") or []:
            vod_slugs_low.add(s.lower())
            add_slug(s)

    # 6. Optional manual watch list (_watch_slugs.json)
    if watch_slugs_path and watch_slugs_path.exists():
        extra = load_json_safe(watch_slugs_path, [])
        if isinstance(extra, list):
            for s in extra:
                if isinstance(s, str):
                    add_slug(s)

    return candidates, vod_slugs_low


def merge_vod_cache(existing_vods: list[dict[str, Any]], new_vods: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge newly fetched YouTube VODs into cached list without losing older entries."""
    by_id: dict[str, dict[str, Any]] = {}
    for v in existing_vods:
        if isinstance(v, dict) and v.get("id"):
            by_id[str(v["id"])] = v
    for v in new_vods:
        if isinstance(v, dict) and v.get("id"):
            vid = str(v["id"])
            if vid in by_id:
                merged = dict(by_id[vid])
                merged.update({k: val for k, val in v.items() if val is not None and val != []})
                by_id[vid] = merged
            else:
                by_id[vid] = v
    out = list(by_id.values())
    out.sort(key=lambda x: (str(x.get("published") or ""), str(x.get("id") or "")), reverse=True)
    return out


def sync_tournaments(
    *,
    auto: bool = True,
    force: bool = False,
    min_interval_sec: int = DEFAULT_MIN_INTERVAL_SEC,
    dropin_dir: Path = DROPIN_DIR,
    state_path: Path = STATE_PATH,
    vods_cache_path: Path = VODS_CACHE_PATH,
    watch_slugs_path: Path = WATCH_SLUGS_PATH,
    http_get: HttpGetFn = default_http_get,
    polite_delay_sec: float = POLITE_DELAY_SEC,
    now_utc: datetime | None = None,
    extra_slugs: list[str] | None = None,
) -> dict[str, Any]:
    """Run one polite, fail-safe Wardii Cup / ZeroSpace sync pass.

    Never raises; returns a summary dict.
    """
    now = now_utc or datetime.now(timezone.utc)
    today_utc = now.strftime("%Y-%m-%d")
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    state = load_json_safe(state_path, {})
    if not isinstance(state, dict):
        state = {}

    # 1. Rate-limit check in --auto mode
    if auto and not force:
        last_ts = state.get("last_checked_epoch")
        if isinstance(last_ts, (int, float)):
            elapsed = now.timestamp() - float(last_ts)
            if 0 <= elapsed < min_interval_sec:
                hrs = elapsed / 3600.0
                return {
                    "ok": True,
                    "skipped": True,
                    "reason": f"checked {hrs:.1f}h ago (< {min_interval_sec / 3600.0:.1f}h)",
                    "vods_fetched": 0,
                    "vods_total": len(load_json_safe(vods_cache_path, {}).get("vods") or []),
                    "probed": 0,
                    "updated": [],
                    "ignored": [],
                    "warnings": [],
                }

    dropin_dir.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    # 2. Fetch public YouTube RSS feeds & merge into _vods_cache.json
    cached_vod_doc = load_json_safe(vods_cache_path, {})
    existing_vods = cached_vod_doc.get("vods") if isinstance(cached_vod_doc, dict) else []
    if not isinstance(existing_vods, list):
        existing_vods = []

    fetched_vods, yt_warns = fetch_youtube_vods(http_get)
    warnings.extend(yt_warns)
    all_vods = merge_vod_cache(existing_vods, fetched_vods)

    if fetched_vods or not vods_cache_path.exists():
        atomic_write_json(
            vods_cache_path,
            {
                "updated": now_iso,
                "source": "YouTube Atom RSS (@WardiTVZS + @WardiTV ZeroSpace filter)",
                "vods": all_vods,
            },
        )

    # 3. Collect candidate Challonge slugs & probe politely via /module
    candidates, vod_slugs_low = collect_candidate_slugs(
        dropin_dir, all_vods, today_utc, watch_slugs_path=watch_slugs_path
    )
    if extra_slugs:
        seen = {c.lower() for c in candidates}
        for s in extra_slugs:
            if s and s.lower() not in seen and s.upper() not in PROTECTED_COMPLETE_SLUGS:
                seen.add(s.lower())
                candidates.append(s)

    probed = 0
    updated_slugs: list[str] = []
    ignored: list[str] = []
    rate_limited = False

    for idx, slug in enumerate(candidates):
        if rate_limited:
            break
        if idx > 0 and polite_delay_sec > 0:
            time.sleep(polite_delay_sec)

        probed += 1
        parsed = None
        if http_get is default_http_get:
            iris_st, iris_b, iris_s = fetch_challonge_iris_json(slug, DEFAULT_TIMEOUT_SEC)
            if iris_st == 429:
                warnings.append(f"challonge:{slug}:HTTP_429_rate_limited")
                rate_limited = True
                break
            if iris_st == 404:
                ignored.append(f"{slug}:404")
                continue
            if iris_st == 200 and iris_b:
                parsed = parse_challonge_iris_json(slug, iris_b, iris_s)

        if parsed is None:
            url = f"https://challonge.com/{slug}/module"
            status, body, headers = http_get(url, DEFAULT_TIMEOUT_SEC)
            if status == 429:
                warnings.append(f"challonge:{slug}:HTTP_429_rate_limited")
                rate_limited = True
                break
            if status == 403:
                cf = headers.get("cf-mitigated") or "forbidden"
                warnings.append(f"challonge:{slug}:HTTP_403_{cf}")
                rate_limited = True
                break
            if status == 404:
                ignored.append(f"{slug}:404")
                continue
            if status != 200 or not body:
                warnings.append(f"challonge:{slug}:HTTP_{status}")
                continue
            parsed = parse_challonge_module_html(slug, body)
        if not parsed:
            ignored.append(f"{slug}:no_bracket_yet")
            continue

        if not is_zerospace_tournament(parsed, from_zs_vod=(slug.lower() in vod_slugs_low)):
            ignored.append(f"{slug}:not_zerospace")
            continue

        publishable, why = is_publishable_tournament(parsed)
        if not publishable:
            ignored.append(f"{slug}:{why}")
            continue

        # Protect W12 baseline: only write wtvzsw12.json once Challonge progresses past baseline 11/12
        if slug.upper() == "WTVZSW12":
            if parsed["completed_matches"] <= W12_BASELINE_COMPLETED and parsed["status"] != "complete":
                ignored.append(f"{slug}:unchanged_11_of_12")
                continue

        out_path = dropin_dir / f"{slug.lower()}.json"
        existing = load_json_safe(out_path, None)
        if not isinstance(existing, dict):
            existing = None

        ev_date = infer_event_date(parsed, all_vods, existing, state, today_utc)
        ev_obj = build_dropin_event(parsed, ev_date, all_vods)

        # Never downgrade an existing drop-in (keep richer data if live returns fewer matches)
        if existing is not None:
            old_done = _count_completed(existing)
            new_done = _count_completed(ev_obj)
            if new_done < old_done:
                ignored.append(f"{slug}:skip_downgrade({new_done}<{old_done})")
                continue
            # Preserve existing VOD links if newly built object lost any
            if existing.get("stream_vod") and not ev_obj.get("stream_vod"):
                ev_obj["stream_vod"] = existing["stream_vod"]
            old_m_by_id = {m.get("id"): m for m in (existing.get("matches") or []) if isinstance(m, dict)}
            for m in ev_obj.get("matches") or []:
                om = old_m_by_id.get(m.get("id"))
                if om and om.get("vod") and not m.get("vod"):
                    m["vod"] = om["vod"]
                    m["cast"] = True
            if existing == ev_obj:
                ignored.append(f"{slug}:unchanged")
                continue

        atomic_write_json(out_path, ev_obj)
        updated_slugs.append(slug)

    # 4. Also refresh VOD links on any existing drop-in files (e.g., delayed VOD published 3 days later!)
    if dropin_dir.is_dir() and all_vods:
        for fp in sorted(dropin_dir.glob("*.json")):
            if fp.name.startswith("_") or fp.name == "baseline_1_12.json":
                continue
            ev = load_json_safe(fp, None)
            if not isinstance(ev, dict) or not ev.get("id"):
                continue
            slug = str(ev.get("slug") or fp.stem)
            if slug in updated_slugs:
                continue
            stream_vod, match_vods = match_vods_to_event(ev, all_vods)
            changed = False
            if stream_vod and not ev.get("stream_vod"):
                ev["stream_vod"] = stream_vod
                changed = True
            for m in ev.get("matches") or []:
                if m.get("vod"):
                    continue
                k1 = norm_key((m.get("p1") or {}).get("name"))
                k2 = norm_key((m.get("p2") or {}).get("name"))
                if not k1 or not k2 or k1 == "tbd" or k2 == "tbd":
                    continue
                vhit = match_vods.get(frozenset((k1, k2)))
                if vhit:
                    m["cast"] = True
                    m["vod"] = {
                        "id": vhit["id"],
                        "title": vhit["title"],
                        **({"len": vhit["len"]} if vhit.get("len") else {}),
                    }
                    changed = True
            if changed:
                atomic_write_json(fp, ev)
                updated_slugs.append(f"{slug}(vod)")

    # 5. Update private sync state
    state["last_checked_utc"] = now_iso
    state["last_checked_epoch"] = int(now.timestamp())
    state["last_summary"] = {
        "vods_fetched": len(fetched_vods),
        "vods_total": len(all_vods),
        "probed": probed,
        "updated": updated_slugs,
        "warnings": warnings,
    }
    atomic_write_json(state_path, state)

    return {
        "ok": True,
        "skipped": False,
        "vods_fetched": len(fetched_vods),
        "vods_total": len(all_vods),
        "probed": probed,
        "updated": updated_slugs,
        "ignored": ignored,
        "warnings": warnings,
    }


def sync_auto(*, force: bool = False) -> dict[str, Any]:
    """Fail-safe entry point called by build_tournaments.py during daily runs."""
    try:
        res = sync_tournaments(auto=True, force=force)
        if res.get("skipped"):
            print(f"[fetch_tournaments] skipped ({res.get('reason')})")
        else:
            upd = ",".join(res.get("updated") or []) or "none"
            warn = f" | warnings={len(res['warnings'])}" if res.get("warnings") else ""
            print(
                f"[fetch_tournaments] ok | vods={res['vods_fetched']} (cache={res['vods_total']}) | "
                f"probed={res['probed']} | updated={upd}{warn}"
            )
        return res
    except Exception as exc:
        print(f"[fetch_tournaments] soft-error (ignored): {type(exc).__name__}: {exc}")
        return {"ok": False, "skipped": False, "error": str(exc), "updated": []}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fetch_tournaments.py",
        description="Polite automatic Wardii Cup / ZeroSpace tournament & VOD fetcher.",
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Rate-limited mode (checks at most once every 6 hours via _private state).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Ignore the 6-hour cooldown and probe external sources now.",
    )
    parser.add_argument(
        "--slug",
        action="append",
        default=[],
        help="Optional extra Challonge slug(s) to probe in this run.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print detailed ignored slugs and warnings.",
    )
    args = parser.parse_args(argv)

    try:
        res = sync_tournaments(
            auto=args.auto or (not args.force),
            force=args.force,
            extra_slugs=args.slug or None,
        )
        if res.get("skipped"):
            print(f"[fetch_tournaments] skipped ({res.get('reason')})")
        else:
            upd = ",".join(res.get("updated") or []) or "none"
            warn = f" | warnings={';'.join(res['warnings'])}" if res.get("warnings") else ""
            print(
                f"[fetch_tournaments] ok | vods={res['vods_fetched']} (cache={res['vods_total']}) | "
                f"probed={res['probed']} | updated={upd}{warn}"
            )
            if args.verbose and res.get("ignored"):
                print("[fetch_tournaments] ignored:", ", ".join(res["ignored"]))
    except Exception as exc:
        # Zero-failure guarantee: never crash callers or daily.py
        print(f"[fetch_tournaments] soft-error (ignored): {type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
