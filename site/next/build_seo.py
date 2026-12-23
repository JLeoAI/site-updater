"""Generate SEO and AI/LLM discoverability files for https://arrivalofthereplays.com.

Writes into site/next/public/:
  - llms.txt          (llmstxt.org standard Markdown guide with live public highlights)
  - sitemap.xml       (XML sitemap for / and every clean indexable landing page)
  - <slug>/index.html (12 clean, pre-rendered, indexable landing pages that hydrate cleanly
                       into the full interactive app via shell.js CLEAN_ROUTES)

Reads strictly public JSONs from site/next/public/d/ and site/public/games.json.
Every generated file is scanned for private terms or SteamIDs before atomic replacement.
"""
import html
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = HERE.parent
PUB = HERE / "public"
DATA = PUB / "d"
OLD = SITE / "public"
ORIGIN = "https://arrivalofthereplays.com"

BANNED = re.compile(
    r"7656119\d{10}|[a-z]:[/\\]+users|uploader|127\.0\.0\.1|photoshop:|gpslatitude|player_key",
    re.I,
)

# Exact same apex redirect & localStorage migration script used in src/index.html
HEAD_BOOT = (
    '<script>document.documentElement.classList.add("js");(()=>{const N="arrivalofthereplays.com",O="arrivalofthereplays.pages.dev",l=location,'
    'go=u=>{const a=document.createElement("a");a.href=u;a.referrerPolicy="origin";a.click()};'
    'try{if(l.host==="www."+N)l.replace("https://"+N+l.pathname+l.search+l.hash);'
    'else if(l.host===O){const m={};let n=0;try{for(let i=0;i<localStorage.length;i++){'
    'const k=localStorage.key(i),v=localStorage.getItem(k);if(n+v.length<200000){m[k]=v;n+=v.length}}}catch{}'
    'go("https://"+N+l.pathname+l.search+"#moved="+encodeURIComponent(JSON.stringify([l.hash,m])))}'
    'else if(l.hash.startsWith("#moved=")){const[h,m]=JSON.parse(decodeURIComponent(l.hash.slice(7)));'
    'if(document.referrer==="https://"+O+"/")for(const k of Object.keys(m))try{if(typeof m[k]==="string"&&'
    'localStorage.getItem(k)===null)localStorage.setItem(k,m[k])}catch{}'
    'history.replaceState(null,"",l.pathname+l.search+(typeof h==="string"&&h[0]==="#"?h:""))}}catch{}})()</script>'
)

NAV_LINKS = (
    ("/", "Home"),
    ("/replays", "Replays"),
    ("/races", "Races & Balance"),
    ("/2v2", "2v2 Synergy & Ladder"),
    ("/units", "Units"),
    ("/maps", "Maps"),
    ("/players", "Players & Ratings"),
    ("/wardii-cup", "Wardii Cup"),
    ("/watch", "Watch Casts"),
    ("/galactic-map", "Galactic Map"),
    ("/galactic-war", "Galactic War"),
    ("/frontline", "War Frontline"),
    ("/coop-leaderboards", "Co-op Leaderboards"),
    ("/survival", "Survival"),
    ("/coop-calculator", "Unit Calculator"),
    ("/patch", "Patch Notes"),
    ("/build-lab", "Build Lab"),
    ("/challenge", "Challenges"),
    ("/mods", "Mods"),
)

OG_FILE_OVERRIDES = {
    "coop-leaderboards": "coop-boards.png",
}


def og_image_url(slug, dest=PUB):
    fname = OG_FILE_OVERRIDES.get(slug) or (slug.replace("/", "-") + ".png")
    if (Path(dest) / "static" / "og" / fname).exists() or (PUB / "static" / "og" / fname).exists():
        return f"{ORIGIN}/static/og/{fname}"
    return f"{ORIGIN}/static/og/home.png"


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def fnv1a_32(text):
    h = 2166136261
    for b in str(text).encode("utf-8"):
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return f"{h:08x}"


def mask_name(name, hidden):
    s = str(name or "").strip()
    if not s:
        return "Player"
    return "name hidden" if hidden and fnv1a_32(s) in hidden else s


def fmt_int(n):
    try:
        return f"{int(round(float(n))):,}"
    except (TypeError, ValueError):
        return "0"


def fmt_mmss(sec):
    try:
        s = max(0, int(round(float(sec))))
        return f"{s // 60}:{s % 60:02d}"
    except (TypeError, ValueError):
        return "0:00"


def iso_day(ts, fallback):
    if isinstance(ts, str) and len(ts) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", ts):
        return ts[:10]
    return fallback


def current_version(dest):
    idx = dest / "index.html"
    if idx.exists():
        m = re.search(r"/static/site\.js\?v=([0-9a-f]+)", idx.read_text(encoding="utf-8"))
        if m:
            return m.group(1)
    return "1"


def nav_html(current_slug):
    items = []
    for href, label in NAV_LINKS:
        cur = ' aria-current="page"' if href == f"/{current_slug}" else ""
        items.append(f'<a href="{href}"{cur}>{html.escape(label)}</a>')
    return '<nav aria-label="Sections">' + "".join(items) + "</nav>"


def render_page(*, slug, title, desc, body_html, ld_graph, version, dest=PUB):
    url = f"{ORIGIN}/{slug}"
    t = html.escape(title, quote=True)
    d = html.escape(desc, quote=True)
    og_img = og_image_url(slug, dest=dest)
    hydrate = ""
    if slug == "mods" or slug.startswith(("race/", "map/")):
        safe_h = json.dumps("#" + slug).replace("<", "\\u003c")
        hydrate = (
            f'<script>(()=>{{if(!location.hash){{try{{history.replaceState(null,"",'
            f'location.pathname+location.search+{safe_h})}}catch{{location.hash={safe_h}}}}}}})()</script>'
        )
    ld = json.dumps({"@context": "https://schema.org", "@graph": ld_graph}, ensure_ascii=False, separators=(",", ":"))
    ld = ld.replace("</", "<\\/")
    return (
        f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8">{HEAD_BOOT}{hydrate}'
        f'<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">\n'
        f"<title>{t}</title>\n"
        f'<meta name="description" content="{d}">\n'
        f'<link rel="canonical" href="{url}">\n'
        f'<meta property="og:site_name" content="ArrivalOfTheReplays — ZeroSpace">'
        f'<meta property="og:title" content="{t}">'
        f'<meta property="og:type" content="website">'
        f'<meta property="og:url" content="{url}">'
        f'<meta property="og:description" content="{d}">'
        f'<meta property="og:image" content="{og_img}">'
        f'<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">'
        f'<meta property="og:image:alt" content="{t}">'
        f'<meta name="twitter:card" content="summary_large_image">'
        f'<meta name="twitter:title" content="{t}">'
        f'<meta name="twitter:description" content="{d}">'
        f'<meta name="twitter:image" content="{og_img}">\n'
        f'<meta name="theme-color" content="#17181b">\n'
        f'<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">'
        f'<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">\n'
        f'<link rel="preload" as="font" type="font/woff2" crossorigin href="/static/fonts/sofia-cond-latin.woff2">'
        f'<link rel="preload" as="font" type="font/woff2" crossorigin href="/static/fonts/sofia-latin.woff2">\n'
        f'<link rel="stylesheet" href="/static/site.css?v={version}">\n'
        f'<script type="application/ld+json">{ld}</script>\n'
        f"</head><body>\n"
        f'<a class="skip" href="#main">Skip to content</a>\n'
        f'<aside id="side"></aside>\n'
        f'<header id="top"></header>\n'
        f'<main id="main" tabindex="-1"><article class="seo-pre">{body_html}{nav_html(slug)}</article></main>\n'
        f'<nav id="tabs" aria-label="Main"></nav>\n'
        f'<dialog id="sheet" aria-label="More pages"></dialog>\n'
        f'<dialog id="find" aria-label="Search"></dialog>\n'
        f'<div id="tip" class="tip" role="status" hidden></div>\n'
        f'<script src="/static/site.js?v={version}" defer></script>\n'
        f"</body></html>\n"
    )


def breadcrumb_ld(name, slug):
    return {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "ArrivalOfTheReplays", "item": f"{ORIGIN}/"},
            {"@type": "ListItem", "position": 2, "name": name, "item": f"{ORIGIN}/{slug}"},
        ],
    }


def webpage_ld(name, slug, desc, extra_type=None):
    node = {
        "@type": [extra_type, "WebPage"] if extra_type else "WebPage",
        "name": name,
        "url": f"{ORIGIN}/{slug}",
        "description": desc,
        "isPartOf": {"@type": "WebSite", "name": "ArrivalOfTheReplays", "url": f"{ORIGIN}/"},
    }
    if extra_type == "Dataset":
        node["isAccessibleForFree"] = True
    elif extra_type == "WebApplication":
        node["applicationCategory"] = "GameApplication"
        node["operatingSystem"] = "Any"
    return node


def build(dest=PUB, version=None):
    dest = Path(dest)
    ver = version or current_version(dest)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    meta = read_json(DATA / "meta.json") or {}
    coop = read_json(DATA / "coop.json") or {}
    galmap = read_json(DATA / "galactic_map.json") or {}
    coop_calc = read_json(DATA / "coop_calc.json") or {}
    boards = read_json(DATA / "coop_boards.json") or {}
    tourneys = read_json(DATA / "tournaments.json") or {}
    ratings = read_json(DATA / "ratings.json") or {}
    races = read_json(DATA / "races.json") or {}
    maps_data = read_json(DATA / "maps.json") or {}
    units_data = read_json(DATA / "units.json") or {}
    casts_data = read_json(DATA / "casts.json") or {}
    patch_data = read_json(DATA / "patch.json") or {}
    mercs_data = read_json(DATA / "mercs.json") or {}
    updates_data = read_json(DATA / "updates.json") or {}
    twovtwo_data = read_json(DATA / "twovtwo.json") or {}
    mode_boards = read_json(DATA / "mode_boards.json") or {}
    games_data = read_json(OLD / "games.json") or {}
    mods_data = read_json(PUB / "static" / "mods" / "mods.json") or {}

    hidden = set(meta.get("hidden") or [])
    totals = meta.get("totals") or {}
    periods = {p["key"]: p for p in (meta.get("periods") or []) if isinstance(p, dict) and "key" in p}
    patch_label = (periods.get("patch") or {}).get("label") or "Latest patch"
    d30_info = periods.get("d30") or {}
    all_info = periods.get("all") or {}

    # Shared summaries from public JSONs
    gw = coop.get("galacticWar") or {}
    gw_season = gw.get("season", 1)
    gw_alliances = gw.get("alliances") or []
    gw_seasons = gw.get("seasons") or []
    gw_commanders = coop.get("commanders") or []
    gw_missions = coop.get("missions") or []
    aux_mission_keys = {"Coop_Tutorial", "Coop_Stronghold", "Coop_MarranArtillery"}
    gw_std_missions = [
        m for m in gw_missions
        if m.get("key") not in aux_mission_keys and (m.get("n") or 0) > 0
    ]
    gm_total_systems = (galmap.get("coverage") or {}).get("total") or 82
    gw_boards = boards.get("gw") or []
    gw_allstars = boards.get("allStars") or []
    pledge_boards = boards.get("pledge") or []
    fd_boards = boards.get("factionDamage") or []
    total_coop_boards = len(gw_boards) + len(pledge_boards) + len(fd_boards)

    surv = coop.get("survival") or {}
    surv_board = (boards.get("survival") or {}).get("rows") or []

    tsum = tourneys.get("summary") or {}
    tevents = tourneys.get("events") or []

    d30_races = races.get("d30") or {}
    race_order = ["Grell", "Legion", "Protectorate", "Xol"]
    mercs_list = [v.get("name") for v in (mercs_data.get("companies") or {}).values() if isinstance(v, dict) and v.get("name")]

    map_entries = [
        (k, v) for k, v in maps_data.items()
        if isinstance(v, dict) and "games" in v and not k.startswith("_")
    ]
    map_entries.sort(key=lambda kv: -(kv[1].get("games") or 0))

    units_list = units_data.get("units") or []
    unit_counts = {}
    for u in units_list:
        r = u.get("race") or "Mercenary & Neutral"
        unit_counts[r] = unit_counts.get(r, 0) + 1

    active_players = ratings.get("active_rankings") or []
    casts_list = casts_data.get("casts") or []
    games_list = [g for g in (games_data.get("games") or []) if (g.get("len") or 0) >= 60]
    updates_list = [u for u in (updates_data.get("updates") or []) if u.get("versus")]
    updates_list.sort(key=lambda u: str(u.get("date") or ""), reverse=True)

    meta_day = iso_day(meta.get("updated"), today)
    coop_day = iso_day(coop.get("updated") or boards.get("updated"), today)
    tourn_day = iso_day(tourneys.get("updated"), today)
    casts_day = iso_day(casts_data.get("updated"), today)
    games_day = iso_day(games_data.get("updated"), meta_day)
    patch_day = iso_day(patch_data.get("updated") or (updates_list[0].get("date") if updates_list else None), meta_day)

    pages = []

    # 0. /galactic-map
    gm_cov = galmap.get("coverage") or {}
    gm_masteries = galmap.get("masteries") or []
    gm_alliances = galmap.get("alliances") or []
    gm_xol = galmap.get("xolInvasion") or {}
    gm_day = iso_day(galmap.get("updated"), coop_day)
    gm_title = "ZeroSpace Galactic War Star Map — Interactive Season 1 Map & System Masteries | ArrivalOfTheReplays"
    gm_desc = (
        f"Interactive ZeroSpace Galactic War Season 1 Star Map: {fmt_int(gm_cov.get('charted') or 70)} charted star systems "
        f"across {fmt_int(gm_cov.get('totalLanes') or 152)} hyperlanes, all {len(gm_masteries) or 10} System Masteries, "
        f"battle heatmaps, flip counts, POIs, and Season 1 territory time-lapse."
    )
    gm_al_li = "".join(
        f"<li><strong>{html.escape(a.get('name', ''))}</strong>: {fmt_int(a.get('score'))} war score, "
        f"{fmt_int(a.get('planets'))} systems controlled, homeworld {html.escape(a.get('homeworld') or '')}.</li>"
        for a in gm_alliances
    )
    gm_m_li = "".join(
        f"<li><strong>{html.escape(m.get('title', ''))}</strong> ({fmt_int(m.get('count'))} systems) — "
        f"Lv 1–4: {html.escape(m.get('lv1_4Summary', ''))}; Lv 5: {html.escape(m.get('lv5', ''))}.</li>"
        for m in gm_masteries
    )
    gm_body = (
        f"<h1>ZeroSpace Galactic War Star Map</h1>"
        f"<p>Interactive Season 1 star chart covering {fmt_int(gm_cov.get('charted') or 70)} of {fmt_int(gm_cov.get('total') or 82)} "
        f"systems and {fmt_int(gm_cov.get('totalLanes') or 152)} hyperlanes, with System Mastery search, live alliance standings, "
        f"battle heatmaps, flip history, {fmt_int(gm_xol.get('catalystsCount') or 30)} Xol Catalysts, and a day-by-day "
        f"Season 1 territory time-lapse.</p>"
        + (f"<h2>Season 1 Alliance Standings</h2><ul>{gm_al_li}</ul>" if gm_al_li else "")
        + (f"<h2>All {len(gm_masteries)} System Masteries</h2><ul>{gm_m_li}</ul>" if gm_m_li else "")
    )
    pages.append(("galactic-map", gm_title, gm_desc, gm_body,
                  [webpage_ld("ZeroSpace Galactic War Star Map", "galactic-map", gm_desc, "WebApplication"),
                   breadcrumb_ld("Galactic Map", "galactic-map")],
                  gm_day, "hourly", "0.95"))

    # 1. /galactic-war
    gw_title = "ZeroSpace Galactic War — Commanders, Duo Matrix & Co-op Missions | ArrivalOfTheReplays"
    gw_desc = (
        f"Live ZeroSpace Galactic War stats: {len(gw_commanders)} commanders, 4x4 duo synergy matrix, "
        f"{len(gw_std_missions)} standard co-op missions, unit damage rankings, speedruns, and Season 1 leaderboards."
    )
    alliance_li = "".join(
        f"<li><strong>{html.escape(a['name'])}</strong>: {fmt_int(a.get('planetsControlled'))} planets controlled, "
        f"{a.get('influencePct', 0):.1f}% Galactic Occupation share ({fmt_int(a.get('battles'))} battles, "
        f"score {fmt_int(a.get('totalScore'))}).</li>"
        for a in gw_alliances
    )
    cmd_slug_map = {
        "Prefect Aster": "aster",
        "Vynthra": "vynthra",
        "Galavax": "galavax",
        "Anrubic": "anrubic",
        "Arcadia": "arcadia",
        "Mera": "arcadia",
        "Mera": "mera",
    }
    cmd_li = "".join(
        f'<li><a href="/commander/{cmd_slug_map.get(c["name"], "aster")}"><strong>{html.escape(c["name"])}</strong></a> ({html.escape(c.get("race", ""))}) — '
        f'{html.escape(c.get("bridgeLine", ""))}</li>'
        for c in gw_commanders
    )
    mission_names = ", ".join(html.escape(m["name"]) for m in gw_std_missions if m.get("name"))
    board_li = "".join(
        f"<li><strong>{html.escape(b.get('label', ''))}</strong>: {fmt_int(b.get('totalRanked'))} ranked players"
        + (f" (top score: {html.escape(str(b['rows'][0].get('t') or b['rows'][0].get('s', '')))})." if b.get("rows") else ".")
        + "</li>"
        for b in gw_boards
    )
    gw_body = (
        f"<h1>ZeroSpace Galactic War</h1>"
        f"<p>Season {gw_season} Galactic War overview across {fmt_int(gm_total_systems)} Season 1 star systems and "
        f"{len(gw_std_missions)} standard co-op missions. Compare the four co-op commanders, duo synergies, unit damage "
        f"benchmarks, speedruns, and Season 1 leaderboards.</p>"
        f"<h2>Commanders</h2><ul>{cmd_li}</ul>"
        f"<h2>Standard Co-op Missions ({len(gw_std_missions)})</h2><p>{mission_names}.</p>"
        + (f"<h2>Season 1 Leaderboards</h2><ul>{board_li}</ul>" if board_li else "")
    )
    pages.append(("galactic-war", gw_title, gw_desc, gw_body,
                  [webpage_ld("ZeroSpace Galactic War", "galactic-war", gw_desc, "Dataset"),
                   breadcrumb_ld("Galactic War", "galactic-war")],
                  coop_day, "hourly", "0.9"))

    # 1a. /commander/<slug> (4 dedicated Co-op Commander pages)
    bp_cmds_by_name = {c.get("name"): c for c in ((coop.get("brutal") or {}).get("commanders") or []) if isinstance(c, dict)}
    bp_duos_mat = (((coop.get("brutal") or {}).get("duos") or {}).get("matrix")) or {}
    calc_cmds_by_id = {c.get("id"): c for c in (coop_calc.get("commanders") or []) if isinstance(c, dict)}
    calc_mods_all = coop_calc.get("modifiers") or []
    calc_build_id = str(coop_calc.get("build") or "27273718")
    fd_by_faction = {b.get("faction"): b for b in fd_boards if isinstance(b, dict) and b.get("faction")}
    for c in gw_commanders:
        c_name = c.get("name") or ""
        c_slug = cmd_slug_map.get(c_name)
        if not c_slug:
            continue
        c_race = c.get("race") or ""
        c_all = c.get("all") or {}
        c_bp = bp_cmds_by_name.get(c_name) or {}
        c_calc = calc_cmds_by_id.get(c_slug) or {}
        c_units = c_calc.get("units") or []
        c_talents = [m for m in calc_mods_all if m.get("cat") == "talent" and m.get("cmd") == c_slug]
        c_upgrades = [m for m in calc_mods_all if m.get("cat") == "upgrade" and m.get("cmd") == c_slug]
        c_partners = sorted(
            ((p, v) for p, v in (bp_duos_mat.get(c_name) or {}).items() if isinstance(v, dict) and v.get("wr") is not None),
            key=lambda kv: -(kv[1].get("wr") or 0),
        )
        c_led = [
            m for m in gw_std_missions
            if (m.get("bestCommander") or {}).get("name") == c_name
        ]
        c_fd = fd_by_faction.get(c_race)
        c_route = f"commander/{c_slug}"
        c_title = f"{c_name} ({c_race}) — ZeroSpace Co-op Commander Stats, Roster & Upgrades | ArrivalOfTheReplays"
        c_desc = (
            f"{c_name} ({c_race}) ZeroSpace Galactic War Co-op Commander guide: "
            f"{c_all.get('wr', 0):.1f}% overall clear rate"
            + (f", {c_bp['wr']:.1f}% Brutal+ clear" if c_bp.get("wr") is not None else "")
            + f", {c_all.get('share', 0):.1f}% pick share, {len(c_units)} Co-op units, "
            f"{len(c_talents)} talents, {len(c_upgrades)} upgrades (build {calc_build_id}), and duo synergies."
        )
        u_li = "".join(
            f'<li><strong>{html.escape(u.get("name", ""))}</strong> ({html.escape(u.get("role", ""))}) — '
            f'HP {fmt_int(u.get("hp"))}{(" +" + fmt_int(u.get("shields")) + " Shields") if u.get("shields") else ""}'
            + (f', {u["weapon"]["dps"]:.1f} DPS' if isinstance(u.get("weapon"), dict) and u["weapon"].get("dps") else "")
            + "</li>"
            for u in c_units
        )
        t_li = "".join(
            f'<li><strong>{html.escape(m.get("name", ""))}</strong>'
            + (f' (Lv {m["levelReq"]})' if m.get("levelReq") is not None else "")
            + f': {html.escape(m.get("desc", ""))}</li>'
            for m in c_talents
        )
        p_li = "".join(
            f'<li><a href="/commander/{cmd_slug_map.get(p, c_slug)}"><strong>{html.escape(("Double " + p) if p == c_name else p)}</strong></a>: '
            f'{v["wr"]:.1f}% Brutal+ clear ({fmt_int(v.get("n"))} duos, median {fmt_mmss(v.get("medSec"))})</li>'
            for p, v in c_partners[:4]
        )
        m_li = "".join(
            f'<li><strong>{html.escape(m.get("name", ""))}</strong>: '
            f'{(m.get("bestCommander") or {}).get("wr", 0):.1f}% Brutal+ clear ({fmt_int((m.get("bestCommander") or {}).get("n"))} runs)</li>'
            for m in c_led
        )
        fd_li = "".join(
            f'<li>#{r.get("r")} <strong>{html.escape(mask_name(r.get("n"), hidden))}</strong> — {html.escape(str(r.get("t") or fmt_int(r.get("s"))))}</li>'
            for r in ((c_fd.get("rows") or [])[:5] if c_fd else [])
        )
        c_body = (
            f"<h1>{html.escape(c_name)} — {html.escape(c_race)} Co-op Commander</h1>"
            + (f"<p>{html.escape(c_calc['summary'])}</p>" if c_calc.get("summary") else "")
            + f"<p>All-difficulty clear rate: <strong>{c_all.get('wr', 0):.1f}%</strong> ({fmt_int(c_all.get('n'))} runs, "
            f"Solo {c_all.get('soloWr', 0):.1f}% / Duo {c_all.get('duoWr', 0):.1f}%)"
            + (f", Brutal+ clear rate: <strong>{c_bp['wr']:.1f}%</strong> ({fmt_int(c_bp.get('n'))} runs)" if c_bp.get("wr") is not None else "")
            + f", pick share <strong>{c_all.get('share', 0):.1f}%</strong>, median clear {fmt_mmss(c_all.get('medSec'))}.</p>"
            + f'<p><a href="/coop-calculator?cmd={c_slug}">Open {html.escape(c_name)} in Unit Calculator</a> · '
            f'<a href="/galactic-war">All Co-op Commanders</a></p>'
            + (f"<h2>Co-op Roster (Build {html.escape(calc_build_id)})</h2><ul>{u_li}</ul>" if u_li else "")
            + (f"<h2>Commander Talents</h2><ul>{t_li}</ul>" if t_li else "")
            + (f"<h2>Best Brutal+ Duo Partners</h2><ul>{p_li}</ul>" if p_li else "")
            + (f"<h2>Missions Led (#1 Brutal+ Clear)</h2><ul>{m_li}</ul>" if m_li else "")
            + (f"<h2>Top {html.escape(c_race)} Faction Damage Players</h2><ul>{fd_li}</ul>" if fd_li else "")
        )
        c_bc = {
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "ArrivalOfTheReplays", "item": f"{ORIGIN}/"},
                {"@type": "ListItem", "position": 2, "name": "Galactic War", "item": f"{ORIGIN}/galactic-war"},
                {"@type": "ListItem", "position": 3, "name": c_name, "item": f"{ORIGIN}/{c_route}"},
            ],
        }
        pages.append((c_route, c_title, c_desc, c_body,
                      [webpage_ld(f"{c_name} — Co-op Commander", c_route, c_desc, "Dataset"), c_bc],
                      coop_day, "daily", "0.85"))

    # 1b. /frontline
    fl_title = "ZeroSpace War Frontline — Alliance Standings, Territory & Season History | ArrivalOfTheReplays"
    fl_desc = (
        f"ZeroSpace Galactic War Frontline tracker: Season {gw_season} alliance standings (The Eden Accord, "
        f"The Keeper Council, The Obsidian Order), territory control, Season 0 vs Season 1 champions, "
        f"bloodiest contested planets, and relic cap share."
    )
    seasons_li = "".join(
        f"<li><strong>{html.escape(s.get('label', ''))}</strong> ({html.escape(str(s.get('status', '')))}"
        + (f", {html.escape(str(s.get('date', '')))}" if s.get("date") else "")
        + f"): led by <strong>{html.escape(str(s.get('winner') or ''))}</strong>.</li>"
        for s in gw_seasons
    )
    hotspot_names = ", ".join(html.escape(h["name"]) for h in (gw.get("hotspots") or [])[:12] if h.get("name"))
    fl_body = (
        f"<h1>ZeroSpace War Frontline</h1>"
        f"<p>Season {gw_season} Alliance standings, territory scoring, score timeline, Season 0 vs Season 1 "
        f"champions, contested planets, and single-battle occupation swings across {fmt_int(gm_total_systems)} Season 1 star systems.</p>"
        + (f"<h2>Season {gw_season} Alliance Standings</h2><ul>{alliance_li}</ul>" if alliance_li else "")
        + (f"<h2>Season History</h2><ul>{seasons_li}</ul>" if seasons_li else "")
        + (f"<h2>Most Contested Planets</h2><p>{hotspot_names}.</p>" if hotspot_names else "")
    )
    pages.append(("frontline", fl_title, fl_desc, fl_body,
                  [webpage_ld("ZeroSpace War Frontline", "frontline", fl_desc, "Dataset"),
                   breadcrumb_ld("War Frontline", "frontline")],
                  coop_day, "hourly", "0.85"))

    # 1c. /coop-leaderboards
    cb_title = "ZeroSpace Co-op Leaderboards — Season 1, Pledge & Faction Damage | ArrivalOfTheReplays"
    cb_desc = (
        f"Full ZeroSpace Co-op leaderboard hub covering {total_coop_boards or 18} ranked boards: "
        f"Season 1 (Live) Galactic War standings, Season 0 archives (Main Galaxy & Galaxy 2), "
        f"{len(pledge_boards) or 5} Pledge & Squad boards, and {len(fd_boards) or 7} All-Time Faction Damage Hall-of-Fame boards."
    )
    pledge_li = "".join(
        f"<li><strong>{html.escape(b.get('label', ''))}</strong>: {fmt_int(b.get('totalRanked'))} ranked players.</li>"
        for b in pledge_boards
    )
    fd_li = "".join(
        f"<li><strong>{html.escape(b.get('label', ''))}</strong>: {fmt_int(b.get('totalRanked'))} ranked players"
        + (f" (top: {html.escape(str(b['rows'][0].get('t') or ''))})." if b.get("rows") else ".")
        + "</li>"
        for b in fd_boards
    )
    cb_body = (
        f"<h1>ZeroSpace Co-op Leaderboards</h1>"
        f"<p>Search across {total_coop_boards or 18} ZeroSpace Co-op leaderboards: Season 1 (Live) Galactic War standings "
        f"and All-Stars, Season 0 archives (Main Galaxy &amp; Galaxy 2), {len(pledge_boards) or 5} Pledge &amp; Squad boards, "
        f"and {len(fd_boards) or 7} All-Time Faction Damage Hall-of-Fame boards.</p>"
        + (f"<h2>Season 1 (Live) Galactic War Boards</h2><ul>{board_li}</ul>" if board_li else "")
        + (f"<h2>Pledge &amp; Squad Boards</h2><ul>{pledge_li}</ul>" if pledge_li else "")
        + (f"<h2>All-Time Faction Damage Hall of Fame</h2><ul>{fd_li}</ul>" if fd_li else "")
    )
    pages.append(("coop-leaderboards", cb_title, cb_desc, cb_body,
                  [webpage_ld("ZeroSpace Co-op Leaderboards", "coop-leaderboards", cb_desc, "Dataset"),
                   breadcrumb_ld("Co-op Leaderboards", "coop-leaderboards")],
                  coop_day, "hourly", "0.85"))

    # 2. /survival
    sv_title = "ZeroSpace Survival — Wave Tracker, Peak Waves & Leaderboard | ArrivalOfTheReplays"
    sv_desc = (
        f"ZeroSpace Survival mode wave tracker across {fmt_int(surv.get('totalRuns'))} runs and "
        f"{fmt_int(surv.get('players'))} players: peak wave {fmt_int(surv.get('peakWave'))}, "
        f"median wave {fmt_int(surv.get('medianWave'))}, killer waves, and top ranked survivors."
    )
    killer_li = "".join(
        f"<li><strong>Wave {kw.get('wave')}</strong>: {kw.get('sharePct', 0):.1f}% of tracked runs end here "
        f"(median time {fmt_mmss(kw.get('medSec'))}).</li>"
        for kw in (surv.get("killerWaves") or [])[:5]
    )
    surv_top = "".join(
        f"<li>#{r.get('rank')} <strong>{html.escape(mask_name(r.get('name'), hidden))}</strong> "
        f"({html.escape(r.get('faction', ''))}) — {fmt_int(r.get('mmr'))} rating, {html.escape(r.get('league', ''))}.</li>"
        for r in surv_board[:5]
    )
    sv_body = (
        f"<h1>ZeroSpace Survival Mode</h1>"
        f"<p>Track endless Survival wave progression across {fmt_int(surv.get('totalRuns'))} total runs by "
        f"{fmt_int(surv.get('players'))} players. Highest recorded wave: Wave {fmt_int(surv.get('peakWave'))} "
        f"(victory benchmark Wave {fmt_int(surv.get('victoryWave'))}, median Wave {fmt_int(surv.get('medianWave'))}).</p>"
        + (f"<h2>Hardest Waves</h2><ul>{killer_li}</ul>" if killer_li else "")
        + (f"<h2>Top Survival Leaderboard</h2><ul>{surv_top}</ul>" if surv_top else "")
    )
    pages.append(("survival", sv_title, sv_desc, sv_body,
                  [webpage_ld("ZeroSpace Survival Tracker", "survival", sv_desc, "Dataset"),
                   breadcrumb_ld("Survival", "survival")],
                  coop_day, "hourly", "0.85"))

    # 2b. /coop-calculator
    cc_cmds = coop_calc.get("commanders") or []
    cc_mods = coop_calc.get("modifiers") or []
    cc_forms = coop_calc.get("formulas") or []
    cc_build = str(coop_calc.get("build") or "27273718")
    cc_day = iso_day(coop_calc.get("updated"), coop_day)
    cc_unit_cnt = sum(len(c.get("units") or []) for c in cc_cmds)
    cc_item_cnt = sum(1 for m in cc_mods if m.get("cat") in ("item", "mastery", "topbar"))
    cc_sec_cnt = sum(1 for m in cc_mods if m.get("cat") == "sector")
    cc_title = "ZeroSpace Co-op Unit Calculator — Live Stats, Arsenal & System Masteries | ArrivalOfTheReplays"
    cc_desc = (
        f"Interactive ZeroSpace Co-op unit, Arsenal item, Planet Mastery, Topbar power, and Galactic War System Mastery "
        f"calculator across {len(cc_cmds) or 4} commanders and {cc_unit_cnt or 40} units with verified public build {cc_build} stat formulas."
    )
    cc_cmd_li = "".join(
        f"<li><strong>{html.escape(c['name'])}</strong> ({html.escape(c.get('race', ''))}): "
        f"{len(c.get('units') or [])} units — {html.escape(c.get('summary', ''))}</li>"
        for c in cc_cmds
    )
    cc_form_li = "".join(
        f"<li><strong>{html.escape(f['title'])}</strong>: {html.escape(f.get('equation', ''))}</li>"
        for f in cc_forms
    )
    cc_body = (
        f"<h1>ZeroSpace Co-op Unit Calculator</h1>"
        f"<p>Calculate exact buffed Co-op unit stats across {len(cc_cmds) or 4} public commanders and {cc_unit_cnt or 40} units "
        f"using verified public build {html.escape(cc_build)} game math — covering commander upgrades, talents, "
        f"{cc_item_cnt or 26} General Arsenal, Planet Mastery &amp; Topbar items, and {len(gm_masteries) or 10} Galactic War System Mastery types ({cc_sec_cnt or 23} mastery tiers).</p>"
        + (f"<h2>Commanders ({len(cc_cmds)})</h2><ul>{cc_cmd_li}</ul>" if cc_cmd_li else "")
        + (f"<h2>Verified Stat Formulas ({len(cc_forms)})</h2><ul>{cc_form_li}</ul>" if cc_form_li else "")
    )
    pages.append(("coop-calculator", cc_title, cc_desc, cc_body,
                  [webpage_ld("ZeroSpace Co-op Unit Calculator", "coop-calculator", cc_desc, "WebApplication"),
                   breadcrumb_ld("Co-op Unit Calculator", "coop-calculator")],
                  cc_day, "daily", "0.9"))

    # 3. /wardii-cup (STRICTLY SPOILER-FREE!)
    wc_title = "Wardii Cup — Spoiler-Free ZeroSpace Tournament Brackets & VODs | ArrivalOfTheReplays"
    wc_desc = (
        f"Spoiler-free WardiTV ZeroSpace Weekly brackets, match VODs, and tournament race meta across "
        f"{fmt_int(tsum.get('events_total'))} cups, {fmt_int(tsum.get('series_total'))} series, and "
        f"{fmt_int(tsum.get('maps_total'))} tournament maps."
    )
    ev_li = "".join(
        f"<li><strong>{html.escape(e.get('title', ''))}</strong> ({html.escape(str(e.get('date', ''))[:10])}) — "
        f"{fmt_int(e.get('players_count'))} players, spoiler-free bracket &amp; VOD links.</li>"
        for e in tevents[:12]
    )
    wc_body = (
        f"<h1>Wardii Cup — ZeroSpace Tournaments</h1>"
        f"<p>Spoiler-free interactive brackets and matched VOD timestamps for the WardiTV ZeroSpace Weekly series, "
        f"covering {fmt_int(tsum.get('events_total'))} cups, {fmt_int(tsum.get('series_total'))} series, "
        f"{fmt_int(tsum.get('maps_total'))} maps, {fmt_int(tsum.get('vods_matched'))} matched VODs, and "
        f"{fmt_int(tsum.get('unique_players'))} tournament competitors. Cast by WardiTV and Aureil Casts. "
        f"Results stay hidden by default so you can watch without spoilers.</p>"
        f"<h2>WardiTV ZeroSpace Weekly Cups</h2><ul>{ev_li}</ul>"
    )
    pages.append(("wardii-cup", wc_title, wc_desc, wc_body,
                  [webpage_ld("Wardii Cup — ZeroSpace Tournaments", "wardii-cup", wc_desc),
                   breadcrumb_ld("Wardii Cup", "wardii-cup")],
                  tourn_day, "daily", "0.9"))

    # 4. /races
    rc_title = "ZeroSpace Races & Balance — Grell, Legion, Protectorate & Xol | ArrivalOfTheReplays"
    rc_desc = (
        f"ZeroSpace 1v1 race balance and matchup win rates across Grell, Legion, Protectorate, and Xol "
        f"({fmt_int(d30_info.get('games'))} recent 1v1 games; {fmt_int(all_info.get('games'))} all-time), "
        f"plus mercenary company pick rates."
    )
    race_li = []
    for rname in race_order:
        rd = d30_races.get(rname) or {}
        w, n = rd.get("w"), rd.get("n") or 0
        wr = f"{round(100 * w / n)}% non-mirror win rate" if n >= 10 and w is not None else f"{fmt_int(n)} games"
        sh = f"{rd.get('share', 0):.1f}% ladder share" if rd.get("share") is not None else ""
        race_li.append(f'<li><a href="/race/{rname.lower()}"><strong>{rname}</strong></a>: {wr}, {sh} across {fmt_int(n)} non-mirror games (last 30 days).</li>')
    rc_body = (
        f"<h1>ZeroSpace Races &amp; 1v1 Balance</h1>"
        f"<p>Compare all four ZeroSpace factions — Grell, Legion, Protectorate, and Xol — with matchup matrices, "
        f"game-length win curves, map splits, and skill-adjusted balance trends ({html.escape(patch_label)}).</p>"
        f"<h2>30-Day Ladder Snapshot</h2><ul>{''.join(race_li)}</ul>"
        + (f"<h2>Mercenary Companies</h2><p>{html.escape(', '.join(mercs_list))}.</p>" if mercs_list else "")
    )
    pages.append(("races", rc_title, rc_desc, rc_body,
                  [webpage_ld("ZeroSpace Races & Balance", "races", rc_desc, "Dataset"),
                   breadcrumb_ld("Races & Balance", "races")],
                  meta_day, "hourly", "0.9"))

    # 4a. /race/<slug> (4 dedicated faction pages)
    all_races = races.get("all") or {}
    for rname in race_order:
        rslug = rname.lower()
        rroute = f"race/{rslug}"
        rd30 = d30_races.get(rname) or {}
        rall = all_races.get(rname) or {}
        rw, rn = rd30.get("w"), rd30.get("n") or 0
        rwr_str = f"{100 * rw / rn:.1f}%" if rn >= 10 and rw is not None else f"{fmt_int(rn)} games"
        rsh_str = f"{rd30.get('share', 0):.1f}%" if rd30.get("share") is not None else ""
        rmaps = sorted(
            ((mk, mv) for mk, mv in (rd30.get("maps") or {}).items() if isinstance(mv, dict) and (mv.get("n") or 0) > 0),
            key=lambda kv: -((kv[1].get("w") or 0) / max(1, kv[1].get("n") or 1)),
        )
        rmap_items = []
        for mk, mv in rmaps:
            mk_slug = re.sub(r"[^a-z0-9]+", "-", mk.lower()).strip("-")
            mw, mn = mv.get("w"), mv.get("n") or 0
            mstat = f"{100 * mw / mn:.1f}% WR ({mw}–{mn - mw})" if mn >= 10 and mw is not None else f"{fmt_int(mn)} games"
            rmap_items.append(f'<li><a href="/map/{mk_slug}"><strong>{html.escape(mk)}</strong></a>: {mstat}</li>')
        rmap_li = "".join(rmap_items)
        runits = [u.get("name") for u in units_list if u.get("race") == rname and u.get("name") and not BANNED.search(u.get("name", ""))]
        r_title = f"{rname} — ZeroSpace 1v1 Win Rates, Units, Maps & Openings | ArrivalOfTheReplays"
        r_desc = (
            f"ZeroSpace {rname} 1v1 faction guide & live stats: {rwr_str} 30-day non-mirror win rate"
            + (f", {rsh_str} ladder share" if rsh_str else "")
            + f", map splits, game-length curves, heroes, and {len(runits)} faction units ({patch_label})."
        )
        r_body = (
            f"<h1>{rname} — ZeroSpace Faction Stats</h1>"
            f"<p>Live 1v1 performance for <strong>{rname}</strong> ({html.escape(patch_label)}): "
            f"<strong>{rwr_str}</strong> non-mirror win rate across {fmt_int(rn)} recent games"
            + (f" ({rsh_str} ladder share)" if rsh_str else "")
            + (f", and {fmt_int(rall.get('n'))} all-time non-mirror games" if rall.get("n") else "")
            + '.</p><p><a href="/races">All 4 ZeroSpace Races</a> · <a href="/units">Unit Database</a> · <a href="/replays">1v1 Replays</a></p>'
            + (f"<h2>{rname} Map Performance (30 Days)</h2><ul>{rmap_li}</ul>" if rmap_li else "")
            + (f"<h2>{rname} Units &amp; Heroes</h2><p>{html.escape(', '.join(runits))}.</p>" if runits else "")
        )
        r_bc = {
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "ArrivalOfTheReplays", "item": f"{ORIGIN}/"},
                {"@type": "ListItem", "position": 2, "name": "Races & Balance", "item": f"{ORIGIN}/races"},
                {"@type": "ListItem", "position": 3, "name": rname, "item": f"{ORIGIN}/{rroute}"},
            ],
        }
        pages.append((rroute, r_title, r_desc, r_body,
                      [webpage_ld(f"{rname} — ZeroSpace Faction", rroute, r_desc, "Dataset"), r_bc],
                      meta_day, "hourly", "0.85"))

    # 4b. /2v2
    t2_sum = twovtwo_data.get("summary") or {}
    t2_comps = twovtwo_data.get("comps") or []
    t2_maps = twovtwo_data.get("maps") or []
    t2_day = iso_day(twovtwo_data.get("updated"), meta_day)
    t2_board = next((b for b in (mode_boards.get("boards") or []) if b.get("id") == "2v2"), None)
    t2_title = "ZeroSpace 2v2 — Team Race Synergy Matrix, Unit Combos & Ranked 2v2 Ladder | ArrivalOfTheReplays"
    t2_desc = (
        f"ZeroSpace 2v2 team race synergy matrix across {fmt_int(t2_sum.get('matches'))} matches: "
        f"all 10 duo win rates, synergy lift, cross-race healing and unit breakdowns, 2v2 map stats, "
        f"and Ranked 2v2 Top 100 leaderboard."
    )
    t2_comp_li = "".join(
        f"<li><strong>{html.escape(' + '.join(c.get('races') or []))}</strong>: "
        f"{c.get('wr', 0):.1f}% win rate ({c.get('lift', 0):+.1f} pp synergy lift, "
        f"{fmt_int(c.get('n'))} games, median {fmt_mmss(c.get('medSec'))}).</li>"
        for c in t2_comps[:10]
    )
    t2_map_names = ", ".join(html.escape(m.get("name", "")) for m in t2_maps if m.get("name"))
    t2_top_li = "".join(
        f"<li>#{r.get('rank')} <strong>{html.escape(mask_name(r.get('name'), hidden))}</strong> "
        f"({html.escape(r.get('race', ''))}) — {fmt_int(r.get('mmr'))} MMR, {html.escape(r.get('league', ''))}.</li>"
        for r in ((t2_board or {}).get("rows") or [])[:5]
    )
    t2_body = (
        f"<h1>ZeroSpace 2v2 Synergy &amp; Ladder</h1>"
        f"<p>Compare all 10 ZeroSpace 2v2 team race compositions across {fmt_int(t2_sum.get('matches'))} matches "
        f"({fmt_int(t2_sum.get('uniquePlayers'))} tracked players), including synergy lift over solo 2v2 baselines, "
        f"cross-race healing and damage efficiency splits, hero and unit combos, mercenary win rates, 2v2 maps, "
        f"and the Ranked 2v2 Top 100 leaderboard"
        + (f" ({fmt_int(t2_board.get('total'))} ranked players)." if t2_board else ".")
        + "</p>"
        + (f"<h2>2v2 Team Race Compositions</h2><ul>{t2_comp_li}</ul>" if t2_comp_li else "")
        + (f"<h2>2v2 Maps</h2><p>{t2_map_names}.</p>" if t2_map_names else "")
        + (f"<h2>Top Ranked 2v2 Players</h2><ul>{t2_top_li}</ul>" if t2_top_li else "")
    )
    pages.append(("2v2", t2_title, t2_desc, t2_body,
                  [webpage_ld("ZeroSpace 2v2 Synergy & Ladder", "2v2", t2_desc, "Dataset"),
                   breadcrumb_ld("2v2", "2v2")],
                  t2_day, "hourly", "0.9"))

    # 5. /units
    un_title = "ZeroSpace Unit Database — Stats, Costs, Heroes & Counters | ArrivalOfTheReplays"
    un_desc = (
        f"Complete ZeroSpace unit codex covering {len(units_list)} units, heroes, and mercenary troops across "
        f"Grell, Legion, Protectorate, and Xol with costs, combat stats, upgrades, and matchup counters."
    )
    unit_race_li = "".join(
        f"<li><strong>{html.escape(r)}</strong>: {cnt} units and heroes in the codex.</li>"
        for r, cnt in sorted(unit_counts.items())
    )
    sample_units = ", ".join(html.escape(u["name"]) for u in units_list[:24] if u.get("name"))
    un_body = (
        f"<h1>ZeroSpace Unit Database</h1>"
        f"<p>Full unit, hero, building, upgrade, and mercenary reference for ZeroSpace ({len(units_list)} entries, "
        f"backed by {fmt_int(units_data.get('fights'))} tracked 1v1 engagements across {fmt_int(units_data.get('fight_games'))} replays).</p>"
        f"<h2>Units by Faction</h2><ul>{unit_race_li}</ul>"
        f"<h2>Featured Units</h2><p>{sample_units}.</p>"
    )
    pages.append(("units", un_title, un_desc, un_body,
                  [webpage_ld("ZeroSpace Unit Database", "units", un_desc, "Dataset"),
                   breadcrumb_ld("Unit Database", "units")],
                  meta_day, "daily", "0.85"))

    # 6. /replays
    rp_title = "ZeroSpace 1v1 Replays — Watch in 3D & Download Ladder Matches | ArrivalOfTheReplays"
    rp_desc = (
        f"Browse and watch {fmt_int(len(games_list))} ZeroSpace 1v1 ladder replays directly in your browser with "
        f"3D terrain playback, build order timelines, post-game breakdowns, and spoiler-free winner hiding."
    )
    recent_li = "".join(
        f"<li>{html.escape(mask_name(g.get('p1'), hidden))} ({html.escape(g.get('f1', ''))}) vs "
        f"{html.escape(mask_name(g.get('p2'), hidden))} ({html.escape(g.get('f2', ''))}) on "
        f"{html.escape(g.get('map', ''))} — {fmt_mmss(g.get('len'))}</li>"
        for g in games_list[:10]
    )
    rp_body = (
        f"<h1>ZeroSpace 1v1 Ladder Replays</h1>"
        f"<p>Filter {fmt_int(len(games_list))} live ZeroSpace 1v1 ladder replays by race, matchup, map, rating, or player. "
        f"Every replay plays in-browser with 3D map terrain, synchronized build-order timelines, and optional spoiler-free mode.</p>"
        f"<h2>Latest 1v1 Matches</h2><ul>{recent_li}</ul>"
    )
    pages.append(("replays", rp_title, rp_desc, rp_body,
                  [webpage_ld("ZeroSpace 1v1 Replays", "replays", rp_desc, "Dataset"),
                   breadcrumb_ld("Replays", "replays")],
                  games_day, "hourly", "0.9"))

    # 7. /maps
    mp_title = "ZeroSpace 1v1 Maps — Win Rates, Match Length & Death Heatmaps | ArrivalOfTheReplays"
    mp_desc = (
        f"ZeroSpace 1v1 ladder map pool stats across {', '.join(k for k, _ in map_entries)}: "
        f"matchup win rates, median game lengths, and battle heatmaps."
    )
    map_li = "".join(
        f'<li><a href="/map/{re.sub(r"[^a-z0-9]+", "-", k.lower()).strip("-")}"><strong>{html.escape(k)}</strong></a>: '
        f"{fmt_int(v.get('games'))} games (last 30 days), median match length {fmt_mmss(v.get('len_med'))}.</li>"
        for k, v in map_entries
    )
    mp_body = (
        f"<h1>ZeroSpace 1v1 Maps</h1>"
        f"<p>Explore the ZeroSpace 1v1 ladder map pool with faction win rates, median match duration, "
        f"and unit battle heatmaps for every map.</p>"
        f"<h2>Active 1v1 Map Pool</h2><ul>{map_li}</ul>"
    )
    pages.append(("maps", mp_title, mp_desc, mp_body,
                  [webpage_ld("ZeroSpace 1v1 Maps", "maps", mp_desc, "Dataset"),
                   breadcrumb_ld("Maps", "maps")],
                  meta_day, "daily", "0.8"))

    # 7a. /map/<slug> (active 1v1 ladder map pages)
    for mname, mv in map_entries:
        mslug = re.sub(r"[^a-z0-9]+", "-", mname.lower()).strip("-")
        mroute = f"map/{mslug}"
        m_race_li = []
        for rname in race_order:
            rm = ((d30_races.get(rname) or {}).get("maps") or {}).get(mname) or {}
            rw, rn = rm.get("w"), rm.get("n") or 0
            if rn >= 10 and rw is not None:
                m_race_li.append(
                    f'<li><a href="/race/{rname.lower()}"><strong>{rname}</strong></a>: '
                    f"{100 * rw / rn:.1f}% non-mirror win rate ({rw}–{rn - rw}, {fmt_int(rn)} games)</li>"
                )
            elif rn > 0:
                m_race_li.append(f'<li><a href="/race/{rname.lower()}"><strong>{rname}</strong></a>: {fmt_int(rn)} games</li>')
        m_title = f"{mname} — ZeroSpace 1v1 Map Stats, Win Rates & Heatmaps | ArrivalOfTheReplays"
        m_desc = (
            f"{mname} ZeroSpace 1v1 ladder map stats: {fmt_int(mv.get('games'))} games (last 30 days), "
            f"median match length {fmt_mmss(mv.get('len_med'))}, faction win rates, expansion timings, and battle heatmaps."
        )
        m_body = (
            f"<h1>{html.escape(mname)} — ZeroSpace 1v1 Map</h1>"
            f"<p>Live 1v1 ladder telemetry for <strong>{html.escape(mname)}</strong>: {fmt_int(mv.get('games'))} recorded "
            f"games in the last 30 days with a median match length of {fmt_mmss(mv.get('len_med'))}, plus spatial "
            f"expansion, Flux drop, tower, and death heatmaps.</p>"
            f'<p><a href="/maps">All Active 1v1 Maps</a> · <a href="/replays">1v1 Replays</a></p>'
            + (f"<h2>Faction Win Rates on {html.escape(mname)} (30 Days)</h2><ul>{''.join(m_race_li)}</ul>" if m_race_li else "")
        )
        m_bc = {
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "ArrivalOfTheReplays", "item": f"{ORIGIN}/"},
                {"@type": "ListItem", "position": 2, "name": "Maps", "item": f"{ORIGIN}/maps"},
                {"@type": "ListItem", "position": 3, "name": mname, "item": f"{ORIGIN}/{mroute}"},
            ],
        }
        pages.append((mroute, m_title, m_desc, m_body,
                      [webpage_ld(f"{mname} — ZeroSpace Map", mroute, m_desc, "Dataset"), m_bc],
                      meta_day, "daily", "0.75"))

    # 8. /players
    pl_title = "ZeroSpace Players — 1v1 Ladder, Matchup Ratings & Odds | ArrivalOfTheReplays"
    pl_desc = (
        f"ZeroSpace 1v1 leaderboard and matchup-specific player ratings across {fmt_int(totals.get('players') or ratings.get('total_players'))} "
        f"players and {fmt_int(totals.get('games') or ratings.get('total_games'))} ranked games, plus match odds and records."
    )
    top_pl_li = "".join(
        f"<li>#{p.get('rank')} <strong>{html.escape(mask_name(p.get('name'), hidden))}</strong> "
        f"({html.escape(p.get('race', ''))}) — {fmt_int(p.get('overall'))} rating "
        f"(vP {fmt_int(p.get('vP'))}, vG {fmt_int(p.get('vG'))}, vL {fmt_int(p.get('vL'))}, vX {fmt_int(p.get('vX'))}).</li>"
        for p in active_players[:10]
    )
    pl_body = (
        f"<h1>ZeroSpace Players &amp; Matchup Ratings</h1>"
        f"<p>Live 1v1 ladder rankings, race-vs-race matchup ratings (vP, vG, vL, vX), head-to-head series odds predictor, "
        f"and all-time win streak records across {fmt_int(totals.get('players') or ratings.get('total_players'))} players.</p>"
        + (f"<h2>Top Rated Active Players</h2><ul>{top_pl_li}</ul>" if top_pl_li else "")
    )
    pages.append(("players", pl_title, pl_desc, pl_body,
                  [webpage_ld("ZeroSpace Players & Ratings", "players", pl_desc, "Dataset"),
                   breadcrumb_ld("Players", "players")],
                  meta_day, "hourly", "0.85"))

    # 9. /build-lab
    bl_title = "ZeroSpace Build Lab — Interactive Build Order Planner | ArrivalOfTheReplays"
    bl_desc = (
        "Plan, time, and compare ZeroSpace 1v1 build orders in your browser across Grell, Legion, Protectorate, and Xol "
        "with live Hexite, Flux, supply, and upgrade timelines."
    )
    bl_body = (
        f"<h1>ZeroSpace Build Lab</h1>"
        f"<p>Interactive build order planner and simulator for ZeroSpace 1v1. Test openings for Grell, Legion, "
        f"Protectorate, and Xol with live Hexite and Flux economy curves, harvester timing, tech unlocks, and "
        f"side-by-side comparison against real ladder replays.</p>"
        f"<h2>What You Can Test</h2><ul>"
        f"<li>Exact build timelines for all four ZeroSpace races and mercenary companies.</li>"
        f"<li>Shareable build-order links with supply, resource, and production tracking.</li>"
        f"<li>Compare your opening directly against recorded ladder games.</li></ul>"
    )
    pages.append(("build-lab", bl_title, bl_desc, bl_body,
                  [webpage_ld("ZeroSpace Build Lab", "build-lab", bl_desc, "WebApplication"),
                   breadcrumb_ld("Build Lab", "build-lab")],
                  meta_day, "weekly", "0.8"))

    # 10. /challenge
    ch_title = "ZeroSpace Micro Challenges — Kite, Split, Focus Fire & Unit Quiz | ArrivalOfTheReplays"
    ch_desc = (
        "Play browser-based ZeroSpace RTS micro and knowledge mini-games: kiting, splitting, focus fire, "
        "unit sorting, minimap alarms, silhouette quiz, and stat comparisons with daily leaderboards."
    )
    ch_body = (
        f"<h1>ZeroSpace Challenges</h1>"
        f"<p>Sharpen your ZeroSpace RTS mechanics and unit knowledge directly in the browser with nine fast micro "
        f"and quiz challenges, complete with daily, weekly, and all-time leaderboards.</p>"
        f"<h2>Mini-Games</h2><ul>"
        f"<li><strong>Kite</strong> — step back while your weapon reloads.</li>"
        f"<li><strong>Scatter</strong> — split your squad before splash lands.</li>"
        f"<li><strong>Focus Fire</strong> — outperform attack-move in live skirmishes.</li>"
        f"<li><strong>Sort, Sort 2.0 &amp; Flood</strong> — fast multi-group micro under pressure.</li>"
        f"<li><strong>Alarm</strong> — gather resources while catching minimap alerts.</li>"
        f"<li><strong>Who’s That Xolkimon? &amp; Know Your Units</strong> — ZeroSpace silhouette and stat quizzes.</li></ul>"
    )
    pages.append(("challenge", ch_title, ch_desc, ch_body,
                  [webpage_ld("ZeroSpace Micro Challenges", "challenge", ch_desc, "WebApplication"),
                   breadcrumb_ld("Challenges", "challenge")],
                  meta_day, "weekly", "0.75"))

    # 11. /watch
    wt_title = "Watch ZeroSpace Casts — Aureil Casts & Synced Replays | ArrivalOfTheReplays"
    wt_desc = (
        f"Watch {len(casts_list)} ZeroSpace pro and high-level 1v1 casts by Aureil Casts, linked directly to "
        f"interactive replays, player profiles, and map breakdowns."
    )
    cast_li = "".join(
        f"<li><strong>{html.escape(c.get('title', ''))}</strong> ({html.escape(str(c.get('date', ''))[:10])}"
        + (f", {html.escape(c['map'])}" if c.get("map") else "")
        + ")</li>"
        for c in casts_list[:10]
    )
    wt_body = (
        f"<h1>Watch ZeroSpace Casts</h1>"
        f"<p>Curated high-level ZeroSpace 1v1 video casts by Aureil Casts ({len(casts_list)} episodes indexed), "
        f"paired with interactive replays, build timelines, and player profiles.</p>"
        + (f"<h2>Latest Casts</h2><ul>{cast_li}</ul>" if cast_li else "")
    )
    pages.append(("watch", wt_title, wt_desc, wt_body,
                  [webpage_ld("Watch ZeroSpace Casts", "watch", wt_desc),
                   breadcrumb_ld("Watch Casts", "watch")],
                  casts_day, "daily", "0.8"))

    # 12. /patch
    pt_title = "ZeroSpace Patch Notes — Versus Balance Changes & Meta Shifts | ArrivalOfTheReplays"
    pt_desc = (
        f"ZeroSpace Versus patch notes with linked unit pages and before/after race win-rate shifts "
        f"({html.escape(patch_label)}, {len(updates_list)} balance updates tracked)."
    )
    upd_li = "".join(
        f"<li><strong>{html.escape(u.get('title', ''))}</strong> ({html.escape(str(u.get('date', ''))[:10])})</li>"
        for u in updates_list[:10]
    )
    pt_body = (
        f"<h1>ZeroSpace Versus Patch Notes</h1>"
        f"<p>Every ZeroSpace Versus balance patch in chronological order, linking each unit, hero, and upgrade change "
        f"directly to live unit stats and post-patch race win-rate shifts ({html.escape(patch_label)}).</p>"
        + (f"<h2>Recent Balance Updates</h2><ul>{upd_li}</ul>" if upd_li else "")
    )
    pages.append(("patch", pt_title, pt_desc, pt_body,
                  [webpage_ld("ZeroSpace Patch Notes", "patch", pt_desc),
                   breadcrumb_ld("Patch Notes", "patch")],
                  patch_day, "weekly", "0.8"))

    # 13. /mods
    mods_list = [m for m in (mods_data.get("mods") or []) if isinstance(m, dict) and m.get("name")]
    mods_day = iso_day(mods_data.get("updated"), meta_day)
    md_title = "ZeroSpace Mods — Community Mod Manager & Custom Game Mods | ArrivalOfTheReplays"
    md_desc = (
        f"Browse {len(mods_list)} curated ZeroSpace community mods for custom games: observer HUDs, custom modes, "
        f"trainers, and balance mods with 1-click install or direct manual .pak downloads. Steam files stay untouched."
    )
    mod_li = "".join(
        f"<li><strong>{html.escape(m.get('name', ''))}</strong>"
        + (f" — {html.escape(str(m.get('line') or m.get('short') or ''))}" if (m.get("line") or m.get("short")) else "")
        + "</li>"
        for m in mods_list[:20]
        if not BANNED.search(str(m.get("name", "")) + " " + str(m.get("line") or m.get("short") or ""))
    )
    md_body = (
        f"<h1>ZeroSpace Mods</h1>"
        f"<p>Install {len(mods_list)} curated community mods for ZeroSpace custom games via ZeroSpace Mods or direct "
        f"manual .pak downloads. Steam game files are never modified, mods stay isolated in their own folder, and "
        f"unmodded ranked play launches normally from Steam.</p>"
        + (f"<h2>Available Mods ({len(mods_list)})</h2><ul>{mod_li}</ul>" if mod_li else "")
    )
    pages.append(("mods", md_title, md_desc, md_body,
                  [webpage_ld("ZeroSpace Mods", "mods", md_desc, "WebApplication"),
                   breadcrumb_ld("Mods", "mods")],
                  mods_day, "weekly", "0.8"))

    # Build llms.txt (llmstxt.org standard)
    race_summary = ", ".join(
        f"{r} ({round(100 * d30_races[r]['w'] / d30_races[r]['n'])}% non-mirror WR, {d30_races[r].get('share', 0):.1f}% share)"
        for r in race_order
        if r in d30_races and (d30_races[r].get("n") or 0) >= 10 and d30_races[r].get("w") is not None
    )
    alliance_summary = "; ".join(
        f"{a['name']} ({fmt_int(a.get('planetsControlled'))} planets, {a.get('influencePct', 0):.1f}% occupation)"
        for a in gw_alliances
    )
    cmd_summary = ", ".join(f"{c['name']} ({c.get('race', '')})" for c in gw_commanders)
    map_summary = ", ".join(k for k, _ in map_entries)

    llms_lines = [
        "# ArrivalOfTheReplays",
        "",
        "> Community statistics, 1v1 ladder replay hub, 3D replay viewer, unit codex, spoiler-free Wardii Cup brackets, Galactic War tracker, and Survival wave leaderboards for ZeroSpace (real-time strategy game by Starlance Studios).",
        "",
        "## Live Public Highlights",
        "",
        f"- **Current balance window**: {patch_label} (data refreshed {meta_day}).",
        f"- **1v1 Ladder dataset**: {fmt_int(all_info.get('games') or totals.get('games'))} ranked 1v1 games, {fmt_int(len(games_list))} playable replays, {fmt_int(all_info.get('players') or totals.get('players'))} tracked players.",
        f"- **4 Versus races (last 30 days)**: {race_summary or 'Grell, Legion, Protectorate, Xol'}.",
        f"- **6 Mercenary companies**: {', '.join(mercs_list) or 'Free Corsairs, Valkaru, Arandi, Endari, Marran, Cha-Kru'}.",
        f"- **Active 1v1 maps**: {map_summary or 'Starsand, Ascension, Canyon, Tenebris, Coastal Outpost'}.",
        f"- **Unit database**: {len(units_list)} units, heroes, and mercenaries with stats and combat data.",
        f"- **Galactic War (Season {gw_season})**: {fmt_int(gw.get('totalBattles'))} battles across {fmt_int(gm_total_systems)} Season 1 star systems and {len(gw_std_missions)} standard co-op missions.",
        f"- **Galactic War commanders**: {cmd_summary or 'Prefect Aster (Protectorate), Vynthra (Grell), Galavax (Legion), Anrubic (Xol)'}.",
        f"- **3 Galactic War alliances**: {alliance_summary or 'The Eden Accord, The Keeper Council, The Obsidian Order'}.",
        f"- **Co-op leaderboards**: {total_coop_boards or 18} ranked boards covering Season 1 (Live) Galactic War, Season 0 archives (Main Galaxy & Galaxy 2), {len(pledge_boards) or 5} Pledge & Squad boards, and {len(fd_boards) or 7} All-Time Faction Damage Hall-of-Fame boards.",
        f"- **Survival mode**: Peak recorded wave {fmt_int(surv.get('peakWave'))} (median wave {fmt_int(surv.get('medianWave'))}, victory wave {fmt_int(surv.get('victoryWave'))}) across {fmt_int(surv.get('totalRuns'))} runs and {fmt_int(surv.get('players'))} players.",
        f"- **Wardii Cup (spoiler-free)**: {fmt_int(tsum.get('events_total'))} WardiTV ZeroSpace Weekly tournaments, {fmt_int(tsum.get('series_total'))} series, {fmt_int(tsum.get('maps_total'))} maps, {fmt_int(tsum.get('vods_matched'))} matched VODs (WardiTV & Aureil Casts).",
        f"- **Interactive browser tools**: 3D Replay Viewer, Co-op Unit Calculator ({len(cc_cmds) or 4} commanders, {cc_unit_cnt or 40} units, {cc_item_cnt or 26} live items & powers, {len(gm_masteries) or 10} System Mastery types ({cc_sec_cnt or 23} mastery tiers), verified build {cc_build} formulas), Build Lab opening planner, and 9 RTS micro/knowledge Challenges.",
        "",
        "## Pages",
        "",
        f"- [Home]({ORIGIN}/): Main ZeroSpace hub with latest 1v1 replays, balance highlights, and navigation.",
        f"- [Galactic War Star Map]({ORIGIN}/galactic-map): Interactive Season 1 star chart with {fmt_int(gm_cov.get('charted') or 70)}/{fmt_int(gm_cov.get('total') or 82)} charted systems, {fmt_int(gm_cov.get('totalLanes') or 152)} hyperlanes, 1-tap search for all {len(gm_masteries) or 10} System Masteries, battle heatmaps, flip history, and Season 1 territory time-lapse.",
        f"- [Galactic War]({ORIGIN}/galactic-war): Co-op commanders, 4x4 duo synergy matrix, unit damage leaderboard, co-op missions, and speedruns.",
        f"- [Co-op Commander Profiles]({ORIGIN}/commander/aster): Dedicated pages for [Prefect Aster]({ORIGIN}/commander/aster), [Vynthra]({ORIGIN}/commander/vynthra), [Galavax]({ORIGIN}/commander/galavax), and [Anrubic]({ORIGIN}/commander/anrubic) with difficulty curves, build {cc_build} rosters, talents, upgrades, duo partners, and top players.",
        f"- [War Frontline]({ORIGIN}/frontline): Season {gw_season} alliance standings, territory breakdown, score timeline, Season 0 vs Season 1 champions, contested planets, and relic cap.",
        f"- [Co-op Leaderboards]({ORIGIN}/coop-leaderboards): Full {total_coop_boards or 18}-board hub covering Season 1 (Live) Galactic War, Season 0 archives (Main Galaxy & Galaxy 2), {len(pledge_boards) or 5} Pledge & Squad boards, and {len(fd_boards) or 7} All-Time Faction Damage Hall-of-Fame boards.",
        f"- [Survival]({ORIGIN}/survival): Endless Survival wave distribution, hardest waves, peak wave records, and Survival leaderboard.",
        f"- [Co-op Unit Calculator]({ORIGIN}/coop-calculator): Live Co-op unit, Arsenal item, Planet Mastery, Topbar power, and Galactic War System Mastery stat calculator with verified build {cc_build} formulas.",
        f"- [Wardii Cup]({ORIGIN}/wardii-cup): Spoiler-free WardiTV ZeroSpace Weekly tournament brackets, matched VODs, and tournament race meta.",
        f"- [Races & Balance]({ORIGIN}/races): Win rates and matchup splits for Grell, Legion, Protectorate, and Xol plus mercenary pick rates.",
        f"- [2v2 Synergy & Ladder]({ORIGIN}/2v2): All 10 2v2 team race compositions, synergy lift matrix, cross-race healing/unit/merc breakdowns, 2v2 maps, and Ranked 2v2 Top 100 leaderboard.",
        f"- [Unit Database]({ORIGIN}/units): Full ZeroSpace codex of {len(units_list)} units, heroes, buildings, upgrades, and matchup counters.",
        f"- [1v1 Replays]({ORIGIN}/replays): Searchable ladder replays with in-browser 3D playback, build-order timelines, and spoiler-free winner hiding.",
        f"- [Maps]({ORIGIN}/maps): 1v1 ladder map win rates, median match durations, and engagement heatmaps.",
        f"- [Players & Ratings]({ORIGIN}/players): 1v1 ladder standings, Ranked 2v2 / 1vAI / 2vAI mode leaderboards, matchup-specific ratings (vP, vG, vL, vX), series odds predictor, and records.",
        f"- [Watch Casts]({ORIGIN}/watch): High-level ZeroSpace video casts by Aureil Casts linked to replays and player profiles.",
        f"- [Patch Notes]({ORIGIN}/patch): Versus balance patch history linked to unit stats and post-patch win-rate shifts.",
        f"- [Build Lab]({ORIGIN}/build-lab): Interactive ZeroSpace build-order planner and economy simulator.",
        f"- [Challenges]({ORIGIN}/challenge): Nine browser-based RTS micro and ZeroSpace unit knowledge mini-games with leaderboards.",
        f"- [Mods]({ORIGIN}/mods): {len(mods_list)} curated ZeroSpace custom-game mods with 1-click manager and manual .pak downloads (Steam files untouched).",
        f"- [Faction Guides]({ORIGIN}/race/grell): Dedicated 1v1 pages for [Grell]({ORIGIN}/race/grell), [Protectorate]({ORIGIN}/race/protectorate), [Legion]({ORIGIN}/race/legion), and [Xol]({ORIGIN}/race/xol).",
        "",
        "## Sitemap & Attribution",
        "",
        f"- Sitemap: {ORIGIN}/sitemap.xml",
        "- ArrivalOfTheReplays is a fan-made community site for ZeroSpace and is not officially endorsed by Starlance Studios.",
        "",
    ]
    llms_text = "\n".join(llms_lines)

    # Build sitemap.xml
    sm_entries = [(f"{ORIGIN}/", max(meta_day, coop_day, games_day), "hourly", "1.0")]
    for slug, _, _, _, _, lastmod, freq, prio in pages:
        sm_entries.append((f"{ORIGIN}/{slug}", lastmod, freq, prio))
    sm_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(
            f"  <url><loc>{loc}</loc><lastmod>{lm}</lastmod><changefreq>{cf}</changefreq><priority>{pr}</priority></url>\n"
            for loc, lm, cf, pr in sm_entries
        )
        + "</urlset>\n"
    )

    # Prepare all outputs, verify zero banned leaks BEFORE writing anything
    outputs = {
        "llms.txt": llms_text,
        "sitemap.xml": sm_xml,
    }
    for slug, title, desc, body_html, ld_graph, _, _, _ in pages:
        outputs[f"{slug}.html"] = render_page(
            slug=slug, title=title, desc=desc, body_html=body_html, ld_graph=ld_graph, version=ver, dest=dest
        )

    for rel, text in outputs.items():
        m = BANNED.search(text)
        if m:
            sys.exit(f"build_seo refused {rel}: matched banned pattern {m.group(0)!r}")

    ready = []
    for rel, text in outputs.items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        ready.append((tmp, p))
    for tmp, p in ready:
        os.replace(tmp, p)

    print(f"build_seo ok: {len(outputs)} files (v={ver}, llms.txt={len(llms_text)}B, sitemap={len(sm_entries)} URLs)")


if __name__ == "__main__":
    build()
