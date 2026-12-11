"""What the 3D replay stage needs beside the replay itself.

  py build_stage.py eco      d/eco/<gid>.json: supply, hexite, flux, income, level and towers of both sides over the game, from
                             the game's own end-of-match graphs (a row about every 6 s). Incremental; run after new replays.
  py build_stage.py art      pictures of the few units and buildings that had none or sat in a painted square (Pillow, so not -I)
  py build_stage.py vendor   static/vendor/three-<version>.js: only the parts the stage uses (vendor/three-entry.js)

eco file: {updated, sides: {"1": {t, s, h, f, hi, fi, lv, tw}, "2": {...}}}. The key is the team number in the replay's own header.
  t seconds  s supply used  h, f hexite and flux in the bank  hi, fi hexite and flux a minute  lv level 0-7  tw towers held
"""
import json
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PUB = HERE / "public"
ECO = PUB / "d" / "eco"
FIELDS = {"s": "Supply", "h": "ResourcesBanked", "f": "FluxBanked", "hi": "ScrapIncome", "fi": "FluxIncome", "lv": "XPGathered", "tw": "XPTowers"}


def eco():
    con = sqlite3.connect(f"file:{(ROOT / 'matches.db').as_posix()}?mode=ro", uri=True)
    ECO.mkdir(parents=True, exist_ok=True)
    made = none = 0
    for f in sorted((HERE.parent / "public" / "e").glob("*.bin")):
        out = ECO / f"{f.stem}.json"
        if out.exists() and out.stat().st_size > 4:
            continue
        r = con.execute("SELECT data FROM graphs WHERE gid=?", (f.stem,)).fetchone()
        sides = {}
        for x in (json.loads(r[0]).get("Rows") or []) if r else []:
            m = re.search(r"\[T(\d)\]$", x.get("Series") or "")
            if not m:
                continue
            s = sides.setdefault(m[1], {"t": [], **{k: [] for k in FIELDS}})
            s["t"].append(round(x["Time"], 1))
            for k, n in FIELDS.items():
                s[k].append(int(round(x.get(n) or 0)))
        if len(sides) != 2 or min(len(s["t"]) for s in sides.values()) < 3:
            none += 1
            out.write_text("{}", encoding="utf-8")   # the game kept no graphs: an empty file, so the page's ask is answered; tried again next run
            continue
        out.write_text(json.dumps({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sides": sides}, separators=(",", ":")), encoding="utf-8")
        made += 1
    print("eco: made", made, "no graphs", none, "held", len(list(ECO.glob("*.json"))))


def cutout(im, tol=26):
    """A picture on a painted square: take away what joins the edge and is close in colour to its neighbour."""
    from collections import deque
    from PIL import ImageFilter
    im = im.convert("RGBA")
    w, h = im.size
    px = im.load()
    seen, q = set(), deque()
    for x in range(w):
        q += [(x, 0, None), (x, h - 1, None)]
    for y in range(h):
        q += [(0, y, None), (w - 1, y, None)]
    # the square's own colour: the median of the second ring. Its paint fades slowly, so a step to the next pixel is small
    ring = sorted([px[x, y][:3] for x in range(2, w - 2) for y in (3, h - 4)] + [px[x, y][:3] for y in range(2, h - 2) for x in (3, w - 4)], key=sum)
    base = ring[len(ring) // 2]
    hue = lambda p: max(range(3), key=lambda i: p[i])
    while q:
        x, y, frm = q.popleft()
        if (x, y) in seen or not (0 <= x < w and 0 <= y < h):
            continue
        p = px[x, y]
        edge = min(x, y, w - 1 - x, h - 1 - y) < 3
        if not edge and p[3] > 30:
            step = max(abs(p[i] - frm[i]) for i in range(3)) if frm else 0
            far = max(abs(p[i] - base[i]) for i in range(3))
            if far > tol and (step > 9 or far > 3 * tol or (hue(p) != hue(base) and far > tol)):
                continue
        seen.add((x, y))
        q += [(x + 1, y, p), (x - 1, y, p), (x, y + 1, p), (x, y - 1, p)]
    a = im.getchannel("A")
    ap = a.load()
    for x, y in seen:
        ap[x, y] = 0
    a = a.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(.6))
    im.putalpha(a)
    return im


def art():
    from PIL import Image
    import build_assets as B
    B.IDX.update(B.pak_index())
    for k in B.IDX:
        if k.endswith(".uasset"):
            B.LOW[k.rsplit("/", 1)[-1][:-7].lower()].append(k[:-7])
    out = PUB / "static/game/theatre/pics"
    out.mkdir(parents=True, exist_ok=True)
    made = {}

    def save(name, im):
        box = im.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()
        im = im.crop(box) if box else im
        im.thumbnail((128, 128), Image.LANCZOS)
        im.save(out / f"{name}.webp", "WEBP", quality=84, method=6)
        made[name] = f"/static/game/theatre/pics/{name}.webp"
    for name, tex in {"drone": "TGUI_portrait_unit_protectorate_drone", "cultist": "TGUI_Kingdom_Cultist",
                      "sol-invictus": "Troop_Prot_SolInvictus_Campaign", "ripple": "Troop_Xol_Ripple"}.items():
        im = B.load(B.tex(tex)).convert("RGBA")
        save(name, im)
    m = B.load(B.tex("TGUI_icons_empire_mines")).convert("RGBA")
    m = m.crop((int(m.width * .45), int(m.height * .12), m.width, int(m.height * .56)))
    save("mine", cutout(m, 34))
    for f in sorted((PUB / "static/game/buildings").glob("*.webp")):
        im = Image.open(f).convert("RGBA")
        w, h = im.size
        if min(im.getchannel("A").getpixel(p) for p in ((4, 4), (w - 5, 4), (4, h - 5), (w - 5, h - 5))) > 60:
            save("bld-" + f.stem, cutout(im))
    (out / "pics.json").write_text(json.dumps(made, indent=0), encoding="utf-8")
    print("art", len(made))


def vendor():
    sys.path.insert(0, str(HERE))
    import build_front as F
    src = Path(os.environ.get("THREE_DIR", "node_modules/three"))
    ver = json.loads((src / "package.json").read_text(encoding="utf-8"))["version"]
    dst = PUB / "static/vendor" / f"three-{ver}.js"
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(F.ESBUILD), str(HERE / "vendor/three-entry.js"), "--bundle", "--minify", "--format=esm", "--target=es2022",
                    "--legal-comments=inline", "--charset=utf8", f"--alias:three={src.as_posix()}/build/three.module.js",
                    f"--alias:three-examples={src.as_posix()}/examples/jsm", f"--outfile={dst}"], check=True)
    print("vendor", dst.name, dst.stat().st_size)


if __name__ == "__main__":
    for a in sys.argv[1:] or ["eco"]:
        {"eco": eco, "art": art, "vendor": vendor}[a]()
