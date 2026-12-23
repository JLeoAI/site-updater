"""Generate crisp 1200x630 dark tactical Discord/OpenGraph preview PNG cards into site/next/public/static/og/.

Reads strictly public build JSONs from site/next/public/d/, site/next/build_state.json,
site/public/games.json, and site/next/public/static/mods/mods.json.
Never touches dev builds or private data. Only rewrites a PNG when its bytes change.
"""
import io
import json
import os
import re
import site
import sys
from pathlib import Path

# Support running under `python -I` (used by publish_live.py) when Pillow lives in user site-packages.
_usp = site.getusersitepackages()
if _usp and os.path.isdir(_usp) and _usp not in sys.path:
    sys.path.append(_usp)

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont  # noqa: E402

HERE = Path(__file__).resolve().parent
SITE = HERE.parent
PUB = HERE / "public"
DATA = PUB / "d"
OLD = SITE / "public"
STATIC = PUB / "static"
OG_DIR = STATIC / "og"
W, H = 1200, 630

# Brand & faction palette (matches site.css)
BG = (18, 20, 24)
PANEL = (28, 31, 38)
PANEL_ALT = (35, 39, 48)
RULE = (58, 63, 74)
INK = (244, 241, 234)
SOFT = (196, 192, 184)
MUTE = (142, 140, 134)
CYAN = (0, 229, 238)
GOLD = (245, 194, 86)

RACE_HEX = {
    "Grell": "#8fd14f",
    "Legion": "#e8862e",
    "Protectorate": "#4aa8f0",
    "Xol": "#d61f4b",
}
RACE_RGB = {
    "Grell": (143, 209, 79),
    "Legion": (232, 134, 46),
    "Protectorate": (74, 168, 240),
    "Xol": (214, 31, 75),
}
ALLIANCE_RGB = {
    "The Eden Accord": (52, 211, 153),
    "The Keeper Council": (56, 189, 248),
    "The Obsidian Order": (244, 63, 94),
    "E": (52, 211, 153),
    "K": (56, 189, 248),
    "O": (244, 63, 94),
    "X": (214, 31, 75),
}
ALLIANCE_NAME = {
    "E": "The Eden Accord",
    "K": "The Keeper Council",
    "O": "The Obsidian Order",
    "X": "Xol Forces",
    "N": "Unclaimed",
}
CMD_META = {
    "Prefect Aster": ("aster", "Protectorate", "static/game/heroes/hero-prefect-aster.webp"),
    "Vynthra": ("vynthra", "Grell", "static/game/heroes/hero-vynthra.webp"),
    "Galavax": ("galavax", "Legion", "static/game/heroes/hero-galavax.webp"),
    "Anrubic": ("anrubic", "Xol", "static/game/heroes/hero-anrubic.webp"),
    "Arcadia": ("arcadia", "Protectorate", "static/game/heroes/hero-mera.webp"),
    "Mera": ("mera", "Protectorate", "static/game/heroes/hero-mera.webp"),
}
MAP_ART = {
    "Starsand": ("starsand", "static/game/maps/starsand.webp"),
    "Ascension": ("ascension", "static/game/maps/dune.webp"),
    "Canyon": ("canyon", "static/game/maps/canyon.webp"),
    "Tenebris": ("tenebris", "static/game/maps/swamp-fever.webp"),
    "Coastal Outpost": ("coastal-outpost", "static/game/maps/coastal-outpost.webp"),
}

BANNED = re.compile(
    r"7656119\d{10}|[a-z]:[/\\]+users|uploader|127\.0\.0\.1|photoshop:|gpslatitude|player_key",
    re.I,
)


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
    return "Player" if hidden and fnv1a_32(s) in hidden else s


def fmt_int(n):
    try:
        return f"{int(round(float(n))):,}"
    except (TypeError, ValueError):
        return "0"


def fmt_k(n):
    try:
        v = float(n)
    except (TypeError, ValueError):
        return "0"
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}M"
    if v >= 10_000:
        return f"{v / 1_000:.0f}k+"
    if v >= 1_000:
        return f"{v / 1_000:.1f}k"
    return f"{int(round(v)):,}"


def fmt_mmss(sec):
    try:
        s = max(0, int(round(float(sec))))
        return f"{s // 60}:{s % 60:02d}"
    except (TypeError, ValueError):
        return "0:00"


def hex_rgb(hx, fallback=CYAN):
    if not isinstance(hx, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", hx):
        return fallback
    return (int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16))


def _font_dir():
    win = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    if win.is_dir():
        return win
    return Path("/usr/share/fonts")


_FONT_CACHE = {}


def load_font(style, size):
    key = (style, size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    fdir = _font_dir()
    choices = {
        "display": ("bahnschrift.ttf", "segoeuib.ttf", "arialbd.ttf", "truetype/dejavu/DejaVuSans-Bold.ttf", "truetype/liberation/LiberationSans-Bold.ttf"),
        "bold": ("segoeuib.ttf", "arialbd.ttf", "bahnschrift.ttf", "truetype/dejavu/DejaVuSans-Bold.ttf", "truetype/liberation/LiberationSans-Bold.ttf"),
        "reg": ("segoeui.ttf", "arial.ttf", "bahnschrift.ttf", "truetype/dejavu/DejaVuSans.ttf", "truetype/liberation/LiberationSans-Regular.ttf"),
        "semi": ("segoeuisl.ttf", "segoeui.ttf", "arial.ttf", "truetype/dejavu/DejaVuSans.ttf", "truetype/liberation/LiberationSans-Regular.ttf"),
        "mono": ("consolab.ttf", "segoeuib.ttf", "arialbd.ttf", "truetype/dejavu/DejaVuSansMono-Bold.ttf", "truetype/liberation/LiberationMono-Bold.ttf"),
    }.get(style, ("segoeui.ttf", "arial.ttf", "truetype/dejavu/DejaVuSans.ttf"))
    font = None
    for name in choices:
        p = fdir / name
        if p.exists():
            try:
                font = ImageFont.truetype(str(p), size)
                if name == "bahnschrift.ttf":
                    try:
                        font.set_variation_by_name("SemiBold SemiCondensed" if style == "display" else "Regular")
                    except Exception:
                        pass
                break
            except OSError:
                continue
    if font is None:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def open_asset(rel):
    p = PUB / rel.lstrip("/")
    if not p.exists():
        return None
    try:
        return Image.open(p).convert("RGBA")
    except OSError:
        return None


def fit_cover(im, tw, th, align_y=0.5):
    iw, ih = im.size
    if iw <= 0 or ih <= 0:
        return Image.new("RGBA", (tw, th), BG + (255,))
    scale = max(tw / iw, th / ih)
    nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
    res = im.resize((nw, nh), Image.Resampling.LANCZOS)
    x0 = (nw - tw) // 2
    y0 = int(round((nh - th) * align_y))
    return res.crop((x0, y0, x0 + tw, y0 + th))


def fit_contain(im, max_w, max_h):
    iw, ih = im.size
    if iw <= 0 or ih <= 0:
        return im
    scale = min(max_w / iw, max_h / ih)
    nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
    return im.resize((nw, nh), Image.Resampling.LANCZOS)


def make_base(accent=CYAN, bg_art=None, bg_alpha=0.28):
    canvas = Image.new("RGBA", (W, H), BG + (255,))
    if bg_art:
        im = open_asset(bg_art)
        if im is not None:
            cov = fit_cover(im, W, H, align_y=0.35)
            cov = cov.filter(ImageFilter.GaussianBlur(2.5))
            cov = ImageEnhance.Contrast(cov).enhance(1.12)
            cov = ImageEnhance.Color(cov).enhance(0.85)
            # Apply soft alpha + directional scrim so left side stays dark and readable
            scrim = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            sd = ImageDraw.Draw(scrim)
            for x in range(W):
                t = x / (W - 1)
                # Left 0..55% dark, right reveals more art
                alpha_img = int(round(255 * bg_alpha * (0.35 + 0.65 * (t ** 1.15))))
                sd.line([(x, 0), (x, H)], fill=(255, 255, 255, alpha_img))
            cov.putalpha(scrim.getchannel("A"))
            canvas = Image.alpha_composite(canvas, cov)

    # Bottom + left dark vignette for razor-sharp typography
    vig = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vig)
    for y in range(H):
        t = y / (H - 1)
        a = int(170 * max(0.0, (t - 0.55) / 0.45) ** 1.4)
        if a > 0:
            vd.line([(0, y), (W, y)], fill=(12, 14, 18, a))
    for x in range(int(W * 0.65)):
        t = 1.0 - x / (W * 0.65)
        a = int(155 * (t ** 1.35))
        if a > 0:
            vd.line([(x, 0), (x, H)], fill=(14, 16, 20, a))
    canvas = Image.alpha_composite(canvas, vig)

    # Subtle accent radial glow in top-right quadrant
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((740, -140, 1340, 460), fill=accent + (46,))
    glow = glow.filter(ImageFilter.GaussianBlur(75))
    canvas = Image.alpha_composite(canvas, glow)

    # Subtle tactical grid lines
    grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    grd = ImageDraw.Draw(grid)
    for gx in range(60, W, 60):
        grd.line([(gx, 0), (gx, H)], fill=(255, 255, 255, 7), width=1)
    for gy in range(60, H, 60):
        grd.line([(0, gy), (W, gy)], fill=(255, 255, 255, 7), width=1)
    canvas = Image.alpha_composite(canvas, grid)

    draw = ImageDraw.Draw(canvas)
    # Top accent bar + outer subtle frame
    draw.rectangle((0, 0, W, 5), fill=accent + (255,))
    draw.rectangle((18, 18, W - 18, H - 18), outline=(255, 255, 255, 18), width=1)

    # Tactical corner ticks
    c_col = accent + (180,)
    for cx, cy, dx, dy in ((18, 18, 18, 18), (W - 18, 18, -18, 18), (18, H - 18, 18, -18), (W - 18, H - 18, -18, -18)):
        draw.line([(cx, cy), (cx + dx, cy)], fill=c_col, width=2)
        draw.line([(cx, cy), (cx, cy + dy)], fill=c_col, width=2)

    return canvas


def draw_pill(draw, x, y, text, accent=CYAN, bg_fill=(26, 30, 38, 225), text_col=None, font_size=18):
    font = load_font("bold", font_size)
    tb = draw.textbbox((0, 0), text, font=font)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    px, py = 14, 7
    w = tw + px * 2
    h = th + py * 2 + 2
    draw.rounded_rectangle((x, y, x + w, y + h), radius=6, fill=bg_fill, outline=accent + (180,), width=1)
    draw.text((x + px, y + py - tb[1]), text, font=font, fill=(text_col or accent) + (255,))
    return x + w


def draw_header(draw, badge, accent=CYAN, right_tag=None):
    # Brand wordmark pill + section badge
    f_brand = load_font("mono", 18)
    brand = "ARRIVALOFTHEREPLAYS.COM"
    x = 56
    y = 42
    draw.rectangle((x, y + 4, x + 5, y + 26), fill=accent + (255,))
    draw.text((x + 15, y + 4), brand, font=f_brand, fill=SOFT + (255,))
    bw = draw.textbbox((0, 0), brand, font=f_brand)[2]
    if badge:
        draw_pill(draw, x + 15 + bw + 18, y - 2, badge.upper(), accent=accent, font_size=16)
    if right_tag:
        ft = load_font("mono", 17)
        tw = draw.textbbox((0, 0), right_tag, font=ft)[2]
        draw.text((W - 56 - tw, y + 5), right_tag, font=ft, fill=MUTE + (255,))


def draw_footer(draw, slug, build_id="27273718", accent=CYAN):
    y = 576
    draw.line([(56, y - 10), (W - 56, y - 10)], fill=(255, 255, 255, 22), width=1)
    f = load_font("mono", 17)
    url = f"arrivalofthereplays.com/{slug}" if slug else "arrivalofthereplays.com"
    draw.text((56, y), url, font=f, fill=accent + (235,))
    right = f"ZEROSPACE COMMUNITY STATS  |  BUILD {build_id}"
    rw = draw.textbbox((0, 0), right, font=f)[2]
    draw.text((W - 56 - rw, y), right, font=f, fill=MUTE + (255,))


def wrap_lines(draw, text, font, max_w, max_lines=2):
    words = str(text or "").split()
    lines, cur = [], ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if draw.textbbox((0, 0), cand, font=font)[2] <= max_w:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    # Ellipsize last line if overflow
    if lines and len(lines) == max_lines:
        joined = " ".join(words)
        if " ".join(lines) != joined:
            last = lines[-1]
            while last and draw.textbbox((0, 0), last + "...", font=font)[2] > max_w:
                last = last[:-1].rstrip()
            lines[-1] = (last + "...") if last else "..."
    return lines


def draw_title_block(draw, title, subtitle, x=56, y=106, max_w=680, title_size=64, sub_size=24):
    # Auto-fit title font if single word/line too wide
    ts = title_size
    while ts > 42:
        ft = load_font("display", ts)
        lines = wrap_lines(draw, title, ft, max_w, max_lines=2)
        if all(draw.textbbox((0, 0), ln, font=ft)[2] <= max_w for ln in lines):
            break
        ts -= 4
    ft = load_font("display", ts)
    lines = wrap_lines(draw, title, ft, max_w, max_lines=2)
    cy = y
    for ln in lines:
        draw.text((x, cy), ln, font=ft, fill=INK + (255,))
        cy += int(ts * 1.06)
    cy += 12
    if subtitle:
        fs = load_font("reg", sub_size)
        slines = wrap_lines(draw, subtitle, fs, max_w, max_lines=2)
        for ln in slines:
            draw.text((x, cy), ln, font=fs, fill=SOFT + (255,))
            cy += int(sub_size * 1.32)
    return cy


def draw_stat_boxes(draw, stats, y=432, x=56, total_w=1088, accent=CYAN, h=110):
    if not stats:
        return
    gap = 18
    n = len(stats)
    bw = (total_w - gap * (n - 1)) // n
    f_val = load_font("display", 40)
    f_lbl = load_font("bold", 15)
    f_sub = load_font("reg", 15)
    for i, item in enumerate(stats):
        val, lbl = item[0], item[1]
        sub = item[2] if len(item) > 2 else ""
        col = item[3] if len(item) > 3 and item[3] else accent
        bx = x + i * (bw + gap)
        draw.rounded_rectangle((bx, y, bx + bw, y + h), radius=10, fill=(24, 27, 34, 232), outline=(66, 72, 84, 200), width=1)
        draw.rectangle((bx + 1, y + 1, bx + bw - 1, y + 4), fill=col + (255,))
        # Fit value text inside box
        vs = 40
        fv = f_val
        while vs > 24 and draw.textbbox((0, 0), str(val), font=fv)[2] > bw - 32:
            vs -= 3
            fv = load_font("display", vs)
        draw.text((bx + 18, y + 14), str(val), font=fv, fill=INK + (255,))
        draw.text((bx + 18, y + 62), str(lbl).upper(), font=f_lbl, fill=col + (245,))
        if sub:
            sl = wrap_lines(draw, str(sub), f_sub, bw - 32, max_lines=1)[0]
            draw.text((bx + 18, y + 83), sl, font=f_sub, fill=MUTE + (255,))


def paste_portrait_card(canvas, asset_rel, x, y, w, h, accent, emblem_rel=None):
    im = open_asset(asset_rel)
    draw = ImageDraw.Draw(canvas)
    # Soft backlit frame
    draw.rounded_rectangle((x, y, x + w, y + h), radius=16, fill=(22, 25, 32, 220), outline=accent + (180,), width=2)
    if im is not None:
        # Check if transparent cutout or opaque portrait
        alpha = im.getchannel("A")
        mn, _ = alpha.getextrema()
        if mn < 200:
            # Cutout portrait: place centered with glow
            glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ImageDraw.Draw(glow).ellipse((x + 20, y + 20, x + w - 20, y + h - 20), fill=accent + (85,))
            glow = glow.filter(ImageFilter.GaussianBlur(42))
            canvas.alpha_composite(glow)
            fitted = fit_contain(im, w - 16, h - 16)
            px = x + (w - fitted.width) // 2
            py = y + (h - fitted.height) // 2
            canvas.alpha_composite(fitted, (px, py))
        else:
            # Opaque faction/map art: cover with rounded mask
            cov = fit_cover(im, w - 4, h - 4, align_y=0.22)
            mask = Image.new("L", cov.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, cov.width, cov.height), radius=14, fill=255)
            cov.putalpha(mask)
            canvas.alpha_composite(cov, (x + 2, y + 2))
    if emblem_rel:
        em = open_asset(emblem_rel)
        if em is not None:
            em = fit_contain(em, 64, 64)
            ex, ey = x + w - em.width - 14, y + 14
            draw = ImageDraw.Draw(canvas)
            draw.rounded_rectangle((ex - 8, ey - 8, ex + em.width + 8, ey + em.height + 8), radius=10, fill=(16, 18, 23, 220), outline=accent + (190,), width=1)
            canvas.alpha_composite(em, (ex, ey))


def check_clean_text(texts, name):
    blob = " | ".join(str(t) for t in texts if t)
    m = BANNED.search(blob)
    if m:
        sys.exit(f"build_og_cards refused {name}: matched banned pattern {m.group(0)!r}")


def save_card(canvas, filename, texts_used):
    check_clean_text(texts_used, filename)
    rgb = canvas.convert("RGB")
    # Crisp 256-color octree PNG preserves small bright accent badges at ~60-130 KB
    quant = rgb.quantize(colors=256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
    buf = io.BytesIO()
    quant.save(buf, format="PNG", optimize=True, compress_level=9)
    raw = buf.getvalue()
    OG_DIR.mkdir(parents=True, exist_ok=True)
    dst = OG_DIR / filename
    if dst.exists() and dst.read_bytes() == raw:
        return len(raw), False
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, dst)
    return len(raw), True


def build_all():
    bstate = read_json(HERE / "build_state.json") or {}
    build_id = str(bstate.get("build") or "27273718")
    if (SITE.parent / "game_files" / build_id / ".dev").exists() or "dev" in build_id.lower():
        sys.exit(f"build_og_cards refused non-public build: {build_id}")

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
    updates_data = read_json(DATA / "updates.json") or {}
    twovtwo_data = read_json(DATA / "twovtwo.json") or {}
    mode_boards = read_json(DATA / "mode_boards.json") or {}
    games_data = read_json(OLD / "games.json") or {}
    mods_data = read_json(STATIC / "mods" / "mods.json") or {}

    hidden = set(meta.get("hidden") or [])
    totals = meta.get("totals") or {}
    periods = {p["key"]: p for p in (meta.get("periods") or []) if isinstance(p, dict) and "key" in p}
    patch_label = (periods.get("patch") or {}).get("label") or "Latest Patch"
    all_games = (periods.get("all") or {}).get("games") or totals.get("games") or 0
    all_players = (periods.get("all") or {}).get("players") or totals.get("players") or 0
    d30_races = races.get("d30") or {}
    games_list = [g for g in (games_data.get("games") or []) if (g.get("len") or 0) >= 60]

    gw = coop.get("galacticWar") or {}
    gw_season = gw.get("season", 1)
    gw_battles = gw.get("totalBattles") or (galmap.get("coverage") or {}).get("totalBattles") or 0
    gw_cmds = coop.get("commanders") or []
    bp_cmds = {c.get("name"): c for c in ((coop.get("brutal") or {}).get("commanders") or []) if isinstance(c, dict)}
    coop_runs_total = sum((c.get("all") or {}).get("n") or 0 for c in gw_cmds)
    surv = coop.get("survival") or {}

    gm_cov = galmap.get("coverage") or {}
    gm_total_sys = gm_cov.get("total") or 82
    gm_charted = gm_cov.get("charted") or 70
    gm_lanes = gm_cov.get("totalLanes") or 152
    gm_alliances = galmap.get("alliances") or []
    gm_flips = galmap.get("recentFlips") or []
    gm_masteries = galmap.get("masteries") or []

    cc_cmds = coop_calc.get("commanders") or []
    cc_mods = coop_calc.get("modifiers") or []
    cc_units_total = sum(len(c.get("units") or []) for c in cc_cmds)
    cc_build = str(coop_calc.get("build") or build_id)

    t2_sum = twovtwo_data.get("summary") or {}
    t2_comps = twovtwo_data.get("comps") or []
    t2_board = next((b for b in (mode_boards.get("boards") or []) if b.get("id") == "2v2"), None)

    tsum = tourneys.get("summary") or {}
    casts_list = casts_data.get("casts") or []
    units_list = units_data.get("units") or []
    updates_list = [u for u in (updates_data.get("updates") or []) if u.get("versus")]
    mods_list = mods_data.get("mods") or []
    map_entries = sorted(
        ((k, v) for k, v in maps_data.items() if isinstance(v, dict) and "games" in v and not k.startswith("_")),
        key=lambda kv: -(kv[1].get("games") or 0),
    )

    results = []

    def emit(fname, canvas, texts):
        sz, changed = save_card(canvas, fname, texts)
        results.append((fname, sz, changed))

    # 1. home.png
    c = make_base(CYAN, "static/game/keyart/zerospace-troops-2x.webp", bg_alpha=0.26)
    d = ImageDraw.Draw(c)
    draw_header(d, "LIVE ZEROSPACE HUB", CYAN, f"SEASON {gw_season} LIVE")
    draw_title_block(
        d,
        "ArrivalOfTheReplays",
        "Live 1v1 replays, 3D replay viewer, race balance, unit codex, 2v2 synergy & Galactic War telemetry.",
        max_w=640,
        title_size=66,
    )
    # Right side: 4 race emblem tiles with live 30d WR
    rx, ry = 748, 108
    for idx, rname in enumerate(("Protectorate", "Grell", "Legion", "Xol")):
        col = RACE_RGB[rname]
        rd = d30_races.get(rname) or {}
        w_n, n_n = rd.get("w") or 0, rd.get("n") or 0
        wr_s = f"{100 * w_n / n_n:.1f}%" if n_n >= 10 else "--"
        sh_s = f"{rd.get('share', 0):.0f}% share"
        bx = rx + (idx % 2) * 204
        by = ry + (idx // 2) * 146
        d.rounded_rectangle((bx, by, bx + 190, by + 132), radius=12, fill=(22, 25, 32, 232), outline=col + (180,), width=1)
        d.rectangle((bx + 1, by + 1, bx + 189, by + 4), fill=col + (255,))
        em = open_asset(f"static/game/emblems/{rname.lower()}.webp")
        if em:
            em = fit_contain(em, 50, 50)
            c.alpha_composite(em, (bx + 14, by + 18))
        d.text((bx + 70, by + 18), rname, font=load_font("bold", 17), fill=INK + (255,))
        d.text((bx + 70, by + 42), wr_s, font=load_font("display", 32), fill=col + (255,))
        d.text((bx + 16, by + 96), f"30D WR  |  {sh_s}", font=load_font("mono", 14), fill=MUTE + (255,))
    draw_stat_boxes(d, [
        (fmt_int(all_games), "1v1 Ladder Games", f"{fmt_int(len(games_list))} playable 3D replays", CYAN),
        (fmt_k(coop_runs_total or gw_battles), "Co-op Commander Runs", f"{fmt_int(gw_battles)} Galactic War battles", ALLIANCE_RGB["E"]),
        (fmt_int(all_players), "Tracked Players", f"{len(units_list)} units · {fmt_int(gm_total_sys)} star systems", GOLD),
    ], accent=CYAN)
    draw_footer(d, "", build_id, CYAN)
    emit("home.png", c, ["ArrivalOfTheReplays", patch_label])

    # 2. galactic-map.png (Live Season 1 territory split bar across 82 systems + latest flip headline!)
    c = make_base(ALLIANCE_RGB["E"], "static/game/keyart/star-map-bridge-dark.webp", bg_alpha=0.30)
    d = ImageDraw.Draw(c)
    draw_header(d, f"SEASON {gw_season} LIVE TERRITORY", ALLIANCE_RGB["E"], f"{gm_total_sys} STAR SYSTEMS")
    draw_title_block(
        d,
        "Galactic War Star Map",
        f"Live territory control across {gm_total_sys} systems, {gm_lanes} hyperlanes & all {len(gm_masteries) or 10} System Masteries.",
        max_w=1080,
        title_size=62,
        sub_size=24,
    )
    # Full-width territory split bar (y=266..312)
    bar_x, bar_y, bar_w, bar_h = 56, 266, 1088, 42
    d.rounded_rectangle((bar_x, bar_y, bar_x + bar_w, bar_y + bar_h), radius=8, fill=(32, 36, 44, 240), outline=(74, 80, 94, 220), width=1)
    al_sum = sum(int(a.get("planets") or 0) for a in gm_alliances)
    rem_sys = max(0, gm_total_sys - al_sum)
    segs = [(a.get("name", ""), int(a.get("planets") or 0), hex_rgb(a.get("color"), CYAN), int(a.get("score") or 0)) for a in gm_alliances]
    if rem_sys > 0:
        segs.append(("Xol / Unclaimed", rem_sys, (92, 100, 118), 0))
    cur_x = bar_x + 2
    inner_w = bar_w - 4
    for idx_s, (aname, pcnt, acol, ascore) in enumerate(segs):
        sw = max(4, int(round(inner_w * pcnt / max(1, gm_total_sys))))
        if idx_s == len(segs) - 1:
            sw = (bar_x + bar_w - 2) - cur_x
        if sw > 0:
            d.rectangle((cur_x, bar_y + 2, cur_x + sw, bar_y + bar_h - 2), fill=acol + (245,))
            if sw > 78:
                lbl = f"{pcnt}"
                f_b = load_font("bold", 20)
                lw = d.textbbox((0, 0), lbl, font=f_b)[2]
                d.text((cur_x + (sw - lw) // 2, bar_y + 8), lbl, font=f_b, fill=(14, 16, 20, 255))
            cur_x += sw
    # Legend under split bar
    lx = 56
    for aname, pcnt, acol, ascore in segs:
        d.rounded_rectangle((lx, 322, lx + 14, 336), radius=3, fill=acol + (255,))
        txt = f"{aname}: {pcnt}" + (f" ({ascore} pts)" if ascore else "")
        d.text((lx + 22, 319), txt, font=load_font("bold", 17), fill=INK if ascore else MUTE)
        lx += d.textbbox((0, 0), txt, font=load_font("bold", 17))[2] + 42

    # Latest flip headline banner
    flip_text = f"{fmt_int(gm_cov.get('totalFlips'))} Season 1 flips tracked across {gm_charted} charted systems"
    flip_col = CYAN
    if gm_flips:
        lf = gm_flips[0]
        fname = lf.get("name") or "Contested System"
        to_code = str(lf.get("t") or "")
        from_code = str(lf.get("f") or "")
        to_nm = ALLIANCE_NAME.get(to_code, to_code)
        from_nm = ALLIANCE_NAME.get(from_code, from_code)
        flip_col = ALLIANCE_RGB.get(to_code, CYAN)
        flip_text = f"LATEST FLIP:  {fname}   ({from_nm}  ->  {to_nm})"
    d.rounded_rectangle((56, 362, 1144, 412), radius=8, fill=(24, 28, 36, 238), outline=flip_col + (190,), width=1)
    d.rectangle((56, 362, 63, 412), fill=flip_col + (255,))
    d.text((80, 374), wrap_lines(d, flip_text, load_font("bold", 20), 1040, max_lines=1)[0], font=load_font("bold", 20), fill=INK + (255,))

    draw_stat_boxes(d, [
        (f"{gm_charted}/{gm_total_sys}", "Charted Systems", f"{gm_lanes} mapped hyperlanes", ALLIANCE_RGB["E"]),
        (fmt_int(gm_cov.get("totalBattles")), "Season 1 Battles", f"{fmt_int(gm_cov.get('totalFlips'))} territory flips", ALLIANCE_RGB["K"]),
        (f"{len(gm_masteries) or 10} Types", "System Masteries", "Interactive time-lapse & search", GOLD),
    ], y=436, accent=ALLIANCE_RGB["E"])
    draw_footer(d, "galactic-map", build_id, ALLIANCE_RGB["E"])
    emit("galactic-map.png", c, ["Galactic War Star Map", flip_text])

    # 3. galactic-war.png (Co-op Commanders & matches banner with 4 portraits!)
    c = make_base(RACE_RGB["Protectorate"], "static/game/keyart/flagship.webp", bg_alpha=0.25)
    d = ImageDraw.Draw(c)
    draw_header(d, "CO-OP GALACTIC WAR", RACE_RGB["Protectorate"], f"{fmt_k(coop_runs_total)} MATCHES")
    draw_title_block(
        d,
        "Galactic War Co-op",
        "Commander clear rates, 4x4 duo synergy matrix, unit damage rankings, missions & speedruns.",
        max_w=630,
        title_size=62,
    )
    # 2x2 commander portrait showcase on right
    for i, cmd in enumerate(gw_cmds[:4]):
        nm = cmd.get("name", "")
        slug_c, race_c, art_c = CMD_META.get(nm, ("aster", "Protectorate", ""))
        col = RACE_RGB.get(race_c, CYAN)
        bx = 730 + (i % 2) * 212
        by = 98 + (i // 2) * 158
        d.rounded_rectangle((bx, by, bx + 198, by + 144), radius=12, fill=(22, 25, 33, 235), outline=col + (185,), width=1)
        im = open_asset(art_c)
        if im:
            im = fit_contain(im, 98, 98)
            c.alpha_composite(im, (bx + 8, by + 42))
        wr_c = (cmd.get("all") or {}).get("wr") or 0
        sh_c = (cmd.get("all") or {}).get("share") or 0
        d.text((bx + 12, by + 10), nm.replace("Prefect ", ""), font=load_font("bold", 19), fill=INK + (255,))
        d.text((bx + 110, by + 46), f"{wr_c:.0f}%", font=load_font("display", 36), fill=col + (255,))
        d.text((bx + 110, by + 90), "CLEAR", font=load_font("mono", 13), fill=MUTE + (255,))
        d.text((bx + 110, by + 110), f"{sh_c:.0f}% pick", font=load_font("reg", 15), fill=SOFT + (255,))
    draw_stat_boxes(d, [
        (fmt_int(coop_runs_total), "Commander Runs", "All difficulties + Brutal+", RACE_RGB["Protectorate"]),
        ("4 Commanders", "4x4 Duo Matrix", "Aster · Vynthra · Galavax · Anrubic", RACE_RGB["Grell"]),
        (fmt_int(gw_battles), "Galactic Battles", f"Season {gw_season} live telemetry", GOLD),
    ], accent=RACE_RGB["Protectorate"])
    draw_footer(d, "galactic-war", build_id, RACE_RGB["Protectorate"])
    emit("galactic-war.png", c, ["Galactic War Co-op"])

    # 4. coop-calculator.png
    c = make_base(CYAN, "static/game/keyart/teal-planet-2x.webp", bg_alpha=0.26)
    d = ImageDraw.Draw(c)
    draw_header(d, "INTERACTIVE TOOL", CYAN, f"VERIFIED BUILD {cc_build}")
    draw_title_block(
        d,
        "Co-op Unit Calculator",
        "Live DPS, HP, armor & cooldown math across commander talents, Arsenal items & System Masteries.",
        max_w=700,
        title_size=62,
    )
    # Right side: formula card preview
    d.rounded_rectangle((790, 110, 1144, 386), radius=14, fill=(22, 26, 34, 236), outline=CYAN + (170,), width=1)
    d.rectangle((790, 110, 1144, 114), fill=CYAN + (255,))
    d.text((814, 130), "VERIFIED GAME MATH", font=load_font("mono", 15), fill=CYAN + (255,))
    formula_lines = [
        ("Effective DPS", "Dmg x (1 + AtkSpd) / Cooldown"),
        ("Armor Mitigation", "Base + Upgrades + Mastery"),
        ("Arsenal Stacking", "Additive vs Multiplicative"),
        ("System Masteries", f"All {len(gm_masteries) or 10} Sector Bonuses"),
    ]
    fy = 166
    for fl, eq in formula_lines:
        d.text((814, fy), fl, font=load_font("bold", 19), fill=INK + (255,))
        d.text((814, fy + 24), eq, font=load_font("mono", 14), fill=SOFT + (255,))
        fy += 54
    draw_stat_boxes(d, [
        (f"{len(cc_cmds) or 4}", "Co-op Commanders", "Full public rosters", RACE_RGB["Protectorate"]),
        (f"{cc_units_total or 40}", "Co-op Units", "Exact weapon & HP scaling", CYAN),
        (f"{len(cc_mods) or 152}", "Live Modifiers", "Upgrades, talents, Arsenal & sectors", GOLD),
    ], accent=CYAN)
    draw_footer(d, "coop-calculator", cc_build, CYAN)
    emit("coop-calculator.png", c, ["Co-op Unit Calculator", cc_build])

    # 5. survival.png
    c = make_base(RACE_RGB["Xol"], "static/game/keyart/red-planet-2x.webp", bg_alpha=0.28)
    d = ImageDraw.Draw(c)
    draw_header(d, "ENDLESS CO-OP MODE", RACE_RGB["Xol"], "WAVE TRACKER")
    draw_title_block(
        d,
        "ZeroSpace Survival",
        "Wave survival curves, deadliest killer waves, peak records & ranked Survival leaderboard.",
        max_w=680,
        title_size=64,
    )
    # Right side wave record monument
    d.rounded_rectangle((810, 112, 1144, 382), radius=16, fill=(26, 20, 25, 236), outline=RACE_RGB["Xol"] + (200,), width=2)
    d.text((842, 136), "PEAK RECORDED WAVE", font=load_font("mono", 16), fill=RACE_RGB["Xol"] + (255,))
    d.text((842, 166), f"WAVE {fmt_int(surv.get('peakWave') or 28)}", font=load_font("display", 74), fill=INK + (255,))
    d.line([(842, 268), (1112, 268)], fill=(255, 255, 255, 32), width=1)
    d.text((842, 286), f"Victory Benchmark: Wave {fmt_int(surv.get('victoryWave') or 10)}", font=load_font("bold", 20), fill=SOFT + (255,))
    d.text((842, 320), f"Median Run: Wave {fmt_int(surv.get('medianWave') or 4)}", font=load_font("reg", 19), fill=MUTE + (255,))
    draw_stat_boxes(d, [
        (fmt_int(surv.get("totalRuns")), "Survival Runs", "Tracked end-to-end", RACE_RGB["Xol"]),
        (fmt_int(surv.get("players")), "Unique Players", "Ranked Survival ladder", GOLD),
        (f"Wave {fmt_int(surv.get('peakWave') or 28)}", "All-Time Peak", f"Victory at Wave {fmt_int(surv.get('victoryWave') or 10)}", CYAN),
    ], accent=RACE_RGB["Xol"])
    draw_footer(d, "survival", build_id, RACE_RGB["Xol"])
    emit("survival.png", c, ["ZeroSpace Survival"])

    # 6. frontline.png
    c = make_base(ALLIANCE_RGB["O"], "static/game/keyart/orbital-ring.webp", bg_alpha=0.28)
    d = ImageDraw.Draw(c)
    draw_header(d, f"SEASON {gw_season} STANDINGS", ALLIANCE_RGB["O"], "ALLIANCE WAR")
    draw_title_block(
        d,
        "War Frontline",
        "Alliance territory control, Season 0 vs Season 1 champions, contested worlds & occupation swings.",
        max_w=640,
        title_size=64,
    )
    # Right side: Alliance standings bars
    d.rounded_rectangle((740, 108, 1144, 384), radius=14, fill=(22, 25, 33, 236), outline=RULE + (220,), width=1)
    d.text((766, 128), f"SEASON {gw_season} ALLIANCE CONTROL", font=load_font("mono", 15), fill=SOFT + (255,))
    max_p = max([int(a.get("planets") or 1) for a in gm_alliances] or [1])
    ay = 168
    for a in gm_alliances[:3]:
        anm = a.get("name", "")
        pcnt = int(a.get("planets") or 0)
        sc = int(a.get("score") or 0)
        acol = hex_rgb(a.get("color"), CYAN)
        d.text((766, ay), anm, font=load_font("bold", 20), fill=INK + (255,))
        rt = f"{pcnt} sys · {sc} pts"
        rw = d.textbbox((0, 0), rt, font=load_font("mono", 15))[2]
        d.text((1118 - rw, ay + 4), rt, font=load_font("mono", 15), fill=acol + (255,))
        d.rounded_rectangle((766, ay + 32, 1118, ay + 46), radius=5, fill=(38, 42, 52, 255))
        fw = max(14, int(round(352 * pcnt / max_p)))
        d.rounded_rectangle((766, ay + 32, 766 + fw, ay + 46), radius=5, fill=acol + (255,))
        ay += 68
    leader = gm_alliances[0] if gm_alliances else {"name": "The Eden Accord", "planets": 0, "score": 0}
    draw_stat_boxes(d, [
        (leader.get("name", "Leader").replace("The ", ""), "Current Leader", f"{leader.get('planets', 0)} systems · {leader.get('score', 0)} pts", hex_rgb(leader.get("color"), ALLIANCE_RGB["E"])),
        (fmt_int(gw_battles), "Season 1 Battles", f"Across {gm_total_sys} star systems", ALLIANCE_RGB["K"]),
        (fmt_int(gm_cov.get("totalFlips")), "Planet Flips", "Live frontline swings", ALLIANCE_RGB["O"]),
    ], accent=ALLIANCE_RGB["O"])
    draw_footer(d, "frontline", build_id, ALLIANCE_RGB["O"])
    emit("frontline.png", c, ["War Frontline", leader.get("name", "")])

    # 7. coop-boards.png
    gw_b = boards.get("gw") or []
    pl_b = boards.get("pledge") or []
    fd_b = boards.get("factionDamage") or []
    total_boards = len(gw_b) + len(pl_b) + len(fd_b)
    c = make_base(GOLD, "static/game/keyart/ship-bridge.webp", bg_alpha=0.25)
    d = ImageDraw.Draw(c)
    draw_header(d, "RANKED CO-OP HUB", GOLD, f"{total_boards or 18} BOARDS")
    draw_title_block(
        d,
        "Co-op Leaderboards",
        "Season 1 Live Galactic War rankings, Season 0 archives, Pledge squads & Faction Damage Hall of Fame.",
        max_w=700,
        title_size=60,
    )
    draw_stat_boxes(d, [
        (f"{total_boards or 18} Boards", "Searchable Rankings", "Live Season 1 + Season 0", GOLD),
        (f"{len(pl_b) or 5} Boards", "Pledge & Squads", "Guild & alliance boards", ALLIANCE_RGB["K"]),
        (f"{len(fd_b) or 7} Boards", "Faction Damage", "All-time Hall of Fame", RACE_RGB["Legion"]),
    ], accent=GOLD)
    draw_footer(d, "coop-leaderboards", build_id, GOLD)
    emit("coop-boards.png", c, ["Co-op Leaderboards"])

    # 8. 2v2.png
    c = make_base(RACE_RGB["Grell"], "static/game/keyart/war-machine-wide.webp", bg_alpha=0.26)
    d = ImageDraw.Draw(c)
    draw_header(d, "2V2 TEAM META", RACE_RGB["Grell"], f"{fmt_int(t2_sum.get('matches'))} MATCHES")
    draw_title_block(
        d,
        "ZeroSpace 2v2 Synergy",
        "All 10 team race duos, synergy lift matrix, cross-race unit combos, 2v2 maps & Top 100 ladder.",
        max_w=640,
        title_size=60,
    )
    # Right side: Top 3 2v2 comps
    d.rounded_rectangle((740, 108, 1144, 384), radius=14, fill=(22, 25, 33, 236), outline=RULE + (220,), width=1)
    d.text((766, 128), "TOP 2V2 WINNING DUOS", font=load_font("mono", 15), fill=RACE_RGB["Grell"] + (255,))
    cy2 = 166
    for comp in t2_comps[:3]:
        rs = comp.get("races") or []
        pair_txt = " + ".join(rs)
        wr_v = comp.get("wr") or 0
        lift_v = comp.get("lift") or 0
        c1 = RACE_RGB.get(rs[0], CYAN) if rs else CYAN
        c2 = RACE_RGB.get(rs[1], GOLD) if len(rs) > 1 else c1
        d.rounded_rectangle((766, cy2 + 4, 778, cy2 + 24), radius=3, fill=c1 + (255,))
        d.rounded_rectangle((782, cy2 + 4, 794, cy2 + 24), radius=3, fill=c2 + (255,))
        d.text((806, cy2 + 1), pair_txt, font=load_font("bold", 17), fill=INK + (255,))
        wt = f"{wr_v:.1f}% ({lift_v:+.1f} pp)"
        ww = d.textbbox((0, 0), wt, font=load_font("mono", 15))[2]
        d.text((1118 - ww, cy2 + 3), wt, font=load_font("mono", 15), fill=RACE_RGB["Grell"] + (255,))
        d.rounded_rectangle((766, cy2 + 34, 1118, cy2 + 46), radius=4, fill=(38, 42, 52, 255))
        bw2 = max(12, int(round(352 * min(100, wr_v) / 100)))
        d.rounded_rectangle((766, cy2 + 34, 766 + bw2, cy2 + 46), radius=4, fill=c1 + (245,))
        cy2 += 68
    best_comp = t2_comps[0] if t2_comps else {"races": ["Grell", "Xol"], "wr": 60.0, "lift": 5.0}
    draw_stat_boxes(d, [
        (fmt_int(t2_sum.get("matches")), "2v2 Matches", f"{fmt_int(t2_sum.get('uniquePlayers'))} tracked players", RACE_RGB["Grell"]),
        (" + ".join(best_comp.get("races") or []), "Top Duo Comp", f"{best_comp.get('wr', 0):.1f}% WR ({best_comp.get('lift', 0):+.1f} pp lift)", CYAN),
        (fmt_int((t2_board or {}).get("total") or 0), "Ranked 2v2 Ladder", "Top 100 searchable standings", GOLD),
    ], accent=RACE_RGB["Grell"])
    draw_footer(d, "2v2", build_id, RACE_RGB["Grell"])
    emit("2v2.png", c, ["ZeroSpace 2v2 Synergy"])

    # 9. races.png
    c = make_base(RACE_RGB["Protectorate"], "static/game/keyart/desert-planet-ship.webp", bg_alpha=0.25)
    d = ImageDraw.Draw(c)
    draw_header(d, "1V1 FACTION BALANCE", RACE_RGB["Protectorate"], patch_label.upper())
    draw_title_block(
        d,
        "Races & 1v1 Balance",
        "Non-mirror win rates, matchup matrices, game-length curves & mercenary picks across all 4 factions.",
        max_w=630,
        title_size=62,
    )
    # Right side: 4-race WR bars with emblems
    d.rounded_rectangle((734, 102, 1144, 392), radius=14, fill=(22, 25, 33, 236), outline=RULE + (220,), width=1)
    d.text((758, 120), "30-DAY NON-MIRROR WIN RATE", font=load_font("mono", 14), fill=SOFT + (255,))
    ry_b = 154
    for rname in ("Protectorate", "Grell", "Legion", "Xol"):
        rd = d30_races.get(rname) or {}
        w_n, n_n = rd.get("w") or 0, rd.get("n") or 0
        wr_v = (100 * w_n / n_n) if n_n >= 10 else 50.0
        col = RACE_RGB[rname]
        em = open_asset(f"static/game/emblems/{rname.lower()}.webp")
        if em:
            c.alpha_composite(fit_contain(em, 36, 36), (758, ry_b + 4))
        d.text((806, ry_b), rname, font=load_font("bold", 20), fill=INK + (255,))
        vt = f"{wr_v:.1f}%  ({n_n}g)"
        vw = d.textbbox((0, 0), vt, font=load_font("mono", 15))[2]
        d.text((1120 - vw, ry_b + 3), vt, font=load_font("mono", 15), fill=col + (255,))
        d.rounded_rectangle((806, ry_b + 30, 1120, ry_b + 42), radius=4, fill=(38, 42, 52, 255))
        bw_r = max(12, int(round(314 * min(100, wr_v) / 100)))
        d.rounded_rectangle((806, ry_b + 30, 806 + bw_r, ry_b + 42), radius=4, fill=col + (255,))
        ry_b += 58
    d30_games = (periods.get("d30") or {}).get("games") or 0
    draw_stat_boxes(d, [
        (fmt_int(d30_games), "30-Day 1v1 Games", f"{fmt_int(all_games)} all-time recorded", RACE_RGB["Protectorate"]),
        ("4 Factions", "Full Matchup Matrix", "Grell · Legion · Protectorate · Xol", RACE_RGB["Grell"]),
        ("6 Mercenaries", "Hire & Win Rates", "Split by hiring race & unit", GOLD),
    ], accent=RACE_RGB["Protectorate"])
    draw_footer(d, "races", build_id, RACE_RGB["Protectorate"])
    emit("races.png", c, ["Races & 1v1 Balance", patch_label])

    # 10. units.png
    c = make_base(RACE_RGB["Legion"], "static/game/keyart/strider-depot.webp", bg_alpha=0.26)
    d = ImageDraw.Draw(c)
    draw_header(d, "COMPLETE CODEX", RACE_RGB["Legion"], f"{len(units_list)} ENTRIES")
    draw_title_block(
        d,
        "ZeroSpace Unit Database",
        "Costs, HP, DPS, upgrades, abilities & live head-to-head combat counters from real 1v1 replays.",
        max_w=680,
        title_size=60,
    )
    paste_portrait_card(c, "static/game/heroes/hero-kraegar.webp", 828, 102, 316, 290, RACE_RGB["Legion"], "static/game/emblems/legion.webp")
    draw_stat_boxes(d, [
        (fmt_int(len(units_list)), "Units & Heroes", "All 4 races + 6 mercenary companies", RACE_RGB["Legion"]),
        (fmt_int(units_data.get("fights")), "Tracked Fights", f"Across {fmt_int(units_data.get('fight_games'))} 1v1 replays", CYAN),
        ("Unit Compare", "Side-by-Side Tool", "Direct stat & combat matchups", GOLD),
    ], accent=RACE_RGB["Legion"])
    draw_footer(d, "units", build_id, RACE_RGB["Legion"])
    emit("units.png", c, ["ZeroSpace Unit Database"])

    # 11. maps.png
    c = make_base(CYAN, "static/game/keyart/desert-horizon.webp", bg_alpha=0.25)
    d = ImageDraw.Draw(c)
    draw_header(d, "1V1 LADDER MAP POOL", CYAN, f"{len(map_entries)} ACTIVE MAPS")
    draw_title_block(
        d,
        "ZeroSpace 1v1 Maps",
        "Matchup win rates, median match lengths, expansion timings & live battle death heatmaps.",
        max_w=640,
        title_size=62,
    )
    # Mini gallery of top 4 maps on right
    for i, (mname, mv) in enumerate(map_entries[:4]):
        _, mart = MAP_ART.get(mname, ("", "static/game/maps/starsand.webp"))
        bx = 738 + (i % 2) * 208
        by = 104 + (i // 2) * 148
        paste_portrait_card(c, mart, bx, by, 194, 134, CYAN)
        d = ImageDraw.Draw(c)
        d.rectangle((bx + 2, by + 98, bx + 192, by + 132), fill=(14, 16, 20, 215))
        d.text((bx + 10, by + 104), f"{mname} ({mv.get('games', 0)})", font=load_font("bold", 15), fill=INK + (255,))
    top_map = map_entries[0][0] if map_entries else "Starsand"
    draw_stat_boxes(d, [
        (f"{len(map_entries)} Maps", "Active 1v1 Pool", ", ".join(k for k, _ in map_entries[:3]), CYAN),
        (top_map, "Most Played Map", f"{fmt_int(map_entries[0][1].get('games'))} games (30d)" if map_entries else "", GOLD),
        ("Heatmaps", "Spatial Telemetry", "Bases, Flux drops & battle zones", RACE_RGB["Grell"]),
    ], accent=CYAN)
    draw_footer(d, "maps", build_id, CYAN)
    emit("maps.png", c, ["ZeroSpace 1v1 Maps", top_map])

    # 12. players.png
    active_pl = ratings.get("active_rankings") or []
    c = make_base(GOLD, "static/game/keyart/moon-ship.webp", bg_alpha=0.26)
    d = ImageDraw.Draw(c)
    draw_header(d, "LADDER & MATCHUP ELO", GOLD, f"{fmt_int(all_players)} PLAYERS")
    draw_title_block(
        d,
        "Players & Ratings",
        "1v1 standings, matchup-specific ratings (vP, vG, vL, vX), series odds predictor & mode ladders.",
        max_w=640,
        title_size=62,
    )
    # Right side: Top 4 active players
    d.rounded_rectangle((740, 108, 1144, 384), radius=14, fill=(22, 25, 33, 236), outline=RULE + (220,), width=1)
    d.text((766, 128), "TOP ACTIVE 1V1 RATINGS", font=load_font("mono", 15), fill=GOLD + (255,))
    py = 166
    for p in active_pl[:4]:
        pname = mask_name(p.get("name"), hidden)
        prace = p.get("race") or ""
        pcol = RACE_RGB.get(prace, CYAN)
        d.text((766, py), f"#{p.get('rank')}", font=load_font("mono", 18), fill=GOLD + (255,))
        d.text((810, py - 2), pname[:18], font=load_font("bold", 21), fill=INK + (255,))
        rt = f"{fmt_int(p.get('overall'))}  {prace[:4].upper()}"
        rw = d.textbbox((0, 0), rt, font=load_font("mono", 16))[2]
        d.text((1118 - rw, py + 2), rt, font=load_font("mono", 16), fill=pcol + (255,))
        py += 52
    draw_stat_boxes(d, [
        (fmt_int(all_players), "Tracked Players", "1v1 + 2v2 + AI ladders", GOLD),
        ("vP · vG · vL · vX", "Matchup Ratings", "Per-race skill breakdowns", CYAN),
        ("Odds Model", "Series Predictor", "Bo1, Bo3, Bo5 & Bo7 win odds", RACE_RGB["Protectorate"]),
    ], accent=GOLD)
    draw_footer(d, "players", build_id, GOLD)
    emit("players.png", c, ["Players & Ratings"] + [mask_name(p.get("name"), hidden) for p in active_pl[:4]])

    # 13. replays.png
    c = make_base(CYAN, "static/game/keyart/night-planet.webp", bg_alpha=0.28)
    d = ImageDraw.Draw(c)
    draw_header(d, "IN-BROWSER 3D VIEWER", CYAN, f"{fmt_int(len(games_list))} REPLAYS")
    draw_title_block(
        d,
        "ZeroSpace 1v1 Replays",
        "Watch ladder games directly in 3D with synchronized build timelines, breakdowns & spoiler-free mode.",
        max_w=740,
        title_size=62,
    )
    draw_stat_boxes(d, [
        (fmt_int(len(games_list)), "Playable Replays", "Updated every 10 minutes", CYAN),
        ("3D Terrain", "Browser Playback", "No game client required", RACE_RGB["Protectorate"]),
        ("Spoiler-Free", "Hide Winners Toggle", "Build orders & vs-Winners grades", RACE_RGB["Grell"]),
    ], accent=CYAN)
    draw_footer(d, "replays", build_id, CYAN)
    emit("replays.png", c, ["ZeroSpace 1v1 Replays"])

    # 14. patch.png
    c = make_base(RACE_RGB["Legion"], "static/game/keyart/red-planet.webp", bg_alpha=0.28)
    d = ImageDraw.Draw(c)
    draw_header(d, "BALANCE HISTORY", RACE_RGB["Legion"], patch_label.upper())
    draw_title_block(
        d,
        "Versus Patch Notes",
        "Chronological ZeroSpace balance updates linked directly to unit stats & before/after win-rate shifts.",
        max_w=760,
        title_size=62,
    )
    latest_u = updates_list[0].get("title", "Latest Balance Update") if updates_list else "Latest Balance Update"
    draw_stat_boxes(d, [
        (f"{len(updates_list)} Updates", "Tracked Patches", "Linked to unit codex pages", RACE_RGB["Legion"]),
        (patch_label, "Active Window", "Post-patch race win shifts", CYAN),
        (latest_u[:22], "Latest Patch", "Full diff & meta breakdown", GOLD),
    ], accent=RACE_RGB["Legion"])
    draw_footer(d, "patch", build_id, RACE_RGB["Legion"])
    emit("patch.png", c, ["Versus Patch Notes", patch_label, latest_u])

    # 15. wardii-cup.png (STRICTLY SPOILER-FREE!)
    c = make_base(GOLD, "static/game/keyart/zerospace-troops.webp", bg_alpha=0.26)
    d = ImageDraw.Draw(c)
    draw_header(d, "SPOILER-FREE BRACKETS", GOLD, "WARDITV WEEKLY")
    draw_title_block(
        d,
        "Wardii Cup Tournaments",
        "Spoiler-free WardiTV ZeroSpace Weekly brackets, timestamped VODs & tournament race meta.",
        max_w=760,
        title_size=62,
    )
    draw_stat_boxes(d, [
        (fmt_int(tsum.get("events_total")), "Weekly Cups", "Results hidden by default", GOLD),
        (fmt_int(tsum.get("series_total")), "Tournament Series", f"{fmt_int(tsum.get('maps_total'))} maps indexed", CYAN),
        (fmt_int(tsum.get("vods_matched")), "Matched VODs", "WardiTV & Aureil Casts", RACE_RGB["Protectorate"]),
    ], accent=GOLD)
    draw_footer(d, "wardii-cup", build_id, GOLD)
    emit("wardii-cup.png", c, ["Wardii Cup Tournaments"])

    # 16. watch.png
    c = make_base(RACE_RGB["Protectorate"], "static/game/keyart/teal-planet-close.webp", bg_alpha=0.28)
    d = ImageDraw.Draw(c)
    draw_header(d, "AUREIL CASTS", RACE_RGB["Protectorate"], f"{len(casts_list)} EPISODES")
    draw_title_block(
        d,
        "Watch ZeroSpace Casts",
        "High-level 1v1 video casts by Aureil paired with interactive replays, build timelines & player profiles.",
        max_w=760,
        title_size=62,
    )
    draw_stat_boxes(d, [
        (fmt_int(len(casts_list)), "Indexed Casts", "Auto-synced with ladder replays", RACE_RGB["Protectorate"]),
        ("Synced Map", "Tactical Overlay", "Jump straight into 3D replay", CYAN),
        ("Spoiler-Free", "Safe Browsing", "Winners hidden until revealed", GOLD),
    ], accent=RACE_RGB["Protectorate"])
    draw_footer(d, "watch", build_id, RACE_RGB["Protectorate"])
    emit("watch.png", c, ["Watch ZeroSpace Casts"])

    # 17. mods.png
    c = make_base(RACE_RGB["Grell"], "static/game/keyart/star-map-bridge.webp", bg_alpha=0.24)
    d = ImageDraw.Draw(c)
    draw_header(d, "CUSTOM GAMES ONLY", RACE_RGB["Grell"], f"{len(mods_list)} MODS")
    draw_title_block(
        d,
        "ZeroSpace Mods",
        "1-click community mod manager & manual .pak downloads. Steam files untouched, instant removal.",
        max_w=640,
        title_size=62,
    )
    # Right side 2x2 mod art grid
    mod_thumbs = ["static/mods/observer-pro.webp", "static/mods/staratt-mod.webp", "static/mods/battle-chess.webp", "static/mods/ironhaven.webp"]
    for i, mt in enumerate(mod_thumbs):
        bx = 740 + (i % 2) * 206
        by = 106 + (i // 2) * 144
        paste_portrait_card(c, mt, bx, by, 194, 132, RACE_RGB["Grell"])
    draw_stat_boxes(d, [
        (f"{len(mods_list)} Mods", "Curated Catalogue", "HUDs, custom modes & trainers", RACE_RGB["Grell"]),
        ("1-Click", "Safe Install", "Zero Steam files modified", CYAN),
        ("Manual .pak", "No .exe Option", "Direct verified downloads", GOLD),
    ], accent=RACE_RGB["Grell"])
    draw_footer(d, "mods", build_id, RACE_RGB["Grell"])
    emit("mods.png", c, ["ZeroSpace Mods"])

    # 18. build-lab.png
    c = make_base(CYAN, "static/game/keyart/strider-depot.webp", bg_alpha=0.24)
    d = ImageDraw.Draw(c)
    draw_header(d, "OPENING SIMULATOR", CYAN, "INTERACTIVE TOOL")
    draw_title_block(
        d,
        "ZeroSpace Build Lab",
        "Plan, time & compare 1v1 build orders across all 4 races with live Hexite, Flux & supply curves.",
        max_w=760,
        title_size=62,
    )
    draw_stat_boxes(d, [
        ("4 Factions", "Full Economy Sim", "Exact build & harvester math", CYAN),
        ("Compare", "vs Real Replays", "Overlay ladder openings", RACE_RGB["Protectorate"]),
        ("Shareable", "Instant Build Links", "Export & copy build timelines", GOLD),
    ], accent=CYAN)
    draw_footer(d, "build-lab", build_id, CYAN)
    emit("build-lab.png", c, ["ZeroSpace Build Lab"])

    # 19. challenge.png
    c = make_base(RACE_RGB["Legion"], "static/game/keyart/war-machine.webp", bg_alpha=0.25)
    d = ImageDraw.Draw(c)
    draw_header(d, "RTS MICRO & QUIZ", RACE_RGB["Legion"], "9 MINI-GAMES")
    draw_title_block(
        d,
        "ZeroSpace Challenges",
        "Train kiting, splitting, focus fire, minimap alarms & unit stats right in your browser.",
        max_w=760,
        title_size=62,
    )
    draw_stat_boxes(d, [
        ("9 Games", "Micro & Knowledge", "Kite · Scatter · Focus · Alarm · Quiz", RACE_RGB["Legion"]),
        ("Leaderboards", "Daily & All-Time", "Shareable high-score challenges", GOLD),
        ("Instant Play", "Zero Download", "Runs in desktop & mobile browsers", CYAN),
    ], accent=RACE_RGB["Legion"])
    draw_footer(d, "challenge", build_id, RACE_RGB["Legion"])
    emit("challenge.png", c, ["ZeroSpace Challenges"])

    # 20-23. 4 Commander cards (commander-aster, commander-vynthra, commander-galavax, commander-anrubic)
    calc_by_id = {x.get("id"): x for x in cc_cmds if isinstance(x, dict)}
    for cmd in gw_cmds:
        nm = cmd.get("name", "")
        if nm not in CMD_META:
            continue
        cslug, crace, cart = CMD_META[nm]
        col = RACE_RGB.get(crace, CYAN)
        call = cmd.get("all") or {}
        cbp = bp_cmds.get(nm) or {}
        cc_entry = calc_by_id.get(cslug) or {}
        unit_cnt = len(cc_entry.get("units") or [])
        c = make_base(col, f"static/game/faction/{crace.lower()}-1.webp", bg_alpha=0.18)
        d = ImageDraw.Draw(c)
        draw_header(d, f"{crace.upper()} CO-OP COMMANDER", col, f"BUILD {cc_build}")
        draw_title_block(
            d,
            nm,
            cc_entry.get("summary") or f"{crace} Galactic War commander stats, unit roster, talents, upgrades & Brutal+ duo synergies.",
            max_w=680,
            title_size=68,
            sub_size=23,
        )
        paste_portrait_card(c, cart, 800, 96, 344, 304, col, f"static/game/emblems/{crace.lower()}.webp")
        bp_str = f"{cbp['wr']:.1f}%" if cbp.get("wr") is not None else "--"
        draw_stat_boxes(d, [
            (f"{call.get('wr', 0):.1f}%", "Overall Clear Rate", f"Brutal+: {bp_str}  ({fmt_int(call.get('n'))} runs)", col),
            (f"{call.get('share', 0):.1f}%", "Co-op Pick Share", f"Median clear {fmt_mmss(call.get('medSec'))}", CYAN),
            (f"{unit_cnt or 10} Units", "Co-op Roster", "Full calculator & duo matrix", GOLD),
        ], accent=col)
        draw_footer(d, f"commander/{cslug}", cc_build, col)
        emit(f"commander-{cslug}.png", c, [nm, crace, cc_entry.get("summary", "")])

    # 24-27. 4 Race cards (race-grell, race-protectorate, race-legion, race-xol)
    race_blurb = {
        "Grell": "Swarming bio-organic faction — map splits, unit codex, heroes, openings & 1v1 matchup curves.",
        "Protectorate": "High-tech human vanguard — map splits, unit codex, heroes, openings & 1v1 matchup curves.",
        "Legion": "Relentless armored war machine — map splits, unit codex, heroes, openings & 1v1 matchup curves.",
        "Xol": "Psionic precision & high-value tech — map splits, unit codex, heroes, openings & 1v1 matchup curves.",
    }
    for rname in ("Grell", "Protectorate", "Legion", "Xol"):
        rslug = rname.lower()
        col = RACE_RGB[rname]
        rd = d30_races.get(rname) or {}
        w_n, n_n = rd.get("w") or 0, rd.get("n") or 0
        wr_s = f"{100 * w_n / n_n:.1f}%" if n_n >= 10 else "--"
        sh_s = f"{rd.get('share', 0):.1f}%"
        rcnt = sum(1 for u in units_list if u.get("race") == rname)
        c = make_base(col, f"static/game/faction/{rslug}-2.webp", bg_alpha=0.22)
        d = ImageDraw.Draw(c)
        draw_header(d, "1V1 FACTION GUIDE", col, patch_label.upper())
        draw_title_block(
            d,
            rname,
            race_blurb[rname],
            max_w=680,
            title_size=72,
            sub_size=24,
        )
        paste_portrait_card(c, f"static/game/faction/{rslug}-1.webp", 812, 96, 332, 304, col, f"static/game/emblems/{rslug}.webp")
        draw_stat_boxes(d, [
            (wr_s, "30-Day 1v1 Win Rate", f"{w_n}-{max(0, n_n - w_n)} non-mirror record", col),
            (sh_s, "Ladder Pick Share", f"{fmt_int(n_n)} non-mirror games", CYAN),
            (f"{rcnt} Units", f"{rname} Codex", "Heroes, openings & map splits", GOLD),
        ], accent=col)
        draw_footer(d, f"race/{rslug}", build_id, col)
        emit(f"race-{rslug}.png", c, [rname, race_blurb[rname]])

    # 28-32. 5 Active 1v1 Map cards
    for mname, mv in map_entries:
        if mname not in MAP_ART:
            continue
        mslug, mart = MAP_ART[mname]
        c = make_base(CYAN, mart, bg_alpha=0.22)
        d = ImageDraw.Draw(c)
        draw_header(d, "1V1 LADDER MAP", CYAN, patch_label.upper())
        draw_title_block(
            d,
            mname,
            f"1v1 race win rates, median match duration, expansion stats & spatial battle heatmaps on {mname}.",
            max_w=680,
            title_size=68,
            sub_size=24,
        )
        paste_portrait_card(c, mart, 816, 98, 328, 300, CYAN)
        # Find strongest race on this map if present
        top_r, top_wr = "Balanced", ""
        best_val = -1.0
        for rname in ("Grell", "Protectorate", "Legion", "Xol"):
            rm = ((d30_races.get(rname) or {}).get("maps") or {}).get(mname) or {}
            rw_n, rn_n = rm.get("w") or 0, rm.get("n") or 0
            if rn_n >= 10:
                val = 100 * rw_n / rn_n
                if val > best_val:
                    best_val, top_r, top_wr = val, rname, f"{val:.1f}% WR ({rn_n}g)"
        draw_stat_boxes(d, [
            (fmt_int(mv.get("games")), "30-Day 1v1 Games", "Ranked ladder sample", CYAN),
            (fmt_mmss(mv.get("len_med")), "Median Duration", "Match pace & timing", GOLD),
            (top_r, "Top Performing Race", top_wr or "All 4 factions tracked", RACE_RGB.get(top_r, CYAN)),
        ], accent=CYAN)
        draw_footer(d, f"map/{mslug}", build_id, CYAN)
        emit(f"map-{mslug}.png", c, [mname, top_r])

    written = sum(1 for _, _, ch in results if ch)
    total_kb = sum(sz for _, sz, _ in results) / 1024
    print(f"build_og_cards ok: {len(results)} cards ({written} updated, total {total_kb:.1f} KB, avg {total_kb / max(1, len(results)):.1f} KB)")
    return results


if __name__ == "__main__":
    build_all()
