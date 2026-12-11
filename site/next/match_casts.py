"""Which replay a cast is of, and how its clock runs against the game's, read from the video itself. Writes cast_locks.json.

  py -X utf8 match_casts.py                   match again from what was read before (--offline says the same)
  py -X utf8 match_casts.py --seen FILE       take in what a person read off one cast while watching it (below)
  py -X utf8 match_casts.py --file ID VIDEO   read a video file the caster himself gave us; the file is left where it is

It never asks YouTube for anything and holds no downloader (J, 29 Nov 2026). build_casts.py calls it on every run, in a process of its own. It costs
nothing when no cast and no game is new: what was read of a video (names, map, clock, supply) is kept in cache/cast_match.json, never served.

A cast nobody has read yet gets status "unread". No game is given to it and no clock is guessed: the first eight videos start 5.95 to 15.35 s
into the game, so a guess from any one of them would be up to 9 s wrong, and a cut or a pause would not be seen at all.

--seen FILE is json, read off a cast watched normally, about 12 moments spread over it, each with the clock on his screen to the second:
  {"id": "...", "a": upper name, "b": lower name, "races": [upper, lower], "map": "...", "dur": seconds, "exact": false,
   "moments": [[video second, "m:ss", upper supply, lower supply], ...]}
"exact" is false when the video second is the player's own whole second, true when it carries its fraction. Every moment bounds the clock; they
must all hold together to 1 s (so the clock is known to half a second, kept as "wide"), or it paused, jumped or was misread and there is no lock:
read more moments. The lock runs from the first moment to the last only. A pause shorter than a second can hide in it.

A cast is joined to a game only when ALL of these agree, for exactly one ranked game ever played:
  names    on his screen (read by Windows' own text reader), and in his words when they can be read
  map      on his screen, and in his words
  races    the two emblems on his screen, and in his words
  clock    the game ran at least as long as his clock did
  numbers  supply of both players on his screen against the game's own graph, a row every 6 s: 85 in 100 rows equal, no other game near
  events   supply falling on his screen when a burst of deaths begins in the replay file: 7 bursts in 10, half of them within 1 s
The lock is the game's own clock on his screen, a digit's change found to a tenth of a second. A stretch that cannot be read, a pause, a
fast-forward or a menu is a stop. Too little read, or events that do not agree: no lock at all.
Of a cast read by a person the events cannot be seen, only the supply at their moments: there every other line must hold, 8 in 10 supplies fit
and no other game be near (SEEN below).
(On the first three casts the true clock gave 82 to 85 in 100 and 0.15 to 0.6 s; a clock 2 s or more wrong never passed.)

Needs numpy and cast_hud.npz (what the figures look like, learned from a cast whose replay is certain), and ffmpeg for --file.
"""
import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = HERE.parent
ROOT = SITE.parent
PRIV, WORK = HERE / "cache", HERE / "_work" / "castmap"
STATE, LOCKS, HUD = PRIV / "cast_match.json", HERE / "cast_locks.json", HERE / "cast_hud.npz"
RAWMAP = {"Ascension": "Dune", "Tenebris": "Swamp Fever"}
RACES = ("Grell", "Legion", "Protectorate", "Xol")
HIDE = 0x08000000 if os.name == "nt" else 0
W, H, FPS, BFPS = 854, 480, 10, 5                                # the size the figures were learned at, and how often they are read
WAIT = 6 * 3600
VERSION = 1
P, CX, ROWS = 5.8, 43.0, (21.5, 51.0)                            # supply: width of a figure, middle of the column, the two rows
try:
    import numpy as np
except ImportError:
    np = None


def ffmpeg():
    """As build_casts.py finds it: on the path, else where winget puts it"""
    w = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/WinGet/Packages"
    return shutil.which("ffmpeg") or next((str(x) for x in w.glob("Gyan.FFmpeg*/ffmpeg-*/bin/ffmpeg.exe")), None)


def tell(*a):
    print("match:", *a, flush=True)


def load(p, other):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return other


def save(p, d, **kw):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, **kw), encoding="utf-8", newline="\n")
    os.replace(tmp, p)


# ---------- the video ----------
def strips(mp4, d):
    """The clock and the supply column of every frame wanted, and a whole lower bar every 20 s for names, map and emblems."""
    ff = ffmpeg()
    if not ff:
        raise RuntimeError("no ffmpeg")
    g = (f"[0:v]scale={W}:{H}:flags=area,format=yuv420p,split=3[a][b][c];[a]fps={FPS},crop=28:12:820:354,format=gray[a1];"
         f"[b]fps={BFPS},crop=100:64:180:412,format=gray[b1];[c]fps=1/20,crop=320:64:0:412,format=rgb24[c1]")
    r = subprocess.run([ff, "-v", "error", "-nostdin", "-threads", "4", "-y", "-i", str(mp4), "-an", "-filter_complex", g, "-map", "[a1]", "-f", "rawvideo", str(d / "clk"),
                        "-map", "[b1]", "-f", "rawvideo", str(d / "sup"), "-map", "[c1]", "-f", "rawvideo", str(d / "bar")], capture_output=True, timeout=240)
    if r.returncode:
        raise RuntimeError("ffmpeg: " + r.stderr.decode("utf-8", "replace")[-120:])

    def rd(n, *s):
        return np.fromfile(d / n, np.uint8).reshape(-1, *s)
    return rd("clk", 12, 28), rd("sup", 64, 100), rd("bar", 64, 320, 3)


OCR = r"""param([string]$dir)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
[void][Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime]
$m=([System.WindowsRuntimeSystemExtensions].GetMethods()|?{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]
function W($op,$t){$k=$m.MakeGenericMethod($t).Invoke($null,@($op));[void]$k.Wait(20000);$k.Result}
$e=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
[Console]::OutputEncoding=[Text.Encoding]::UTF8
Get-ChildItem -LiteralPath $dir -Filter *.png|%{
 $f=W ([Windows.Storage.StorageFile]::GetFileFromPathAsync($_.FullName)) ([Windows.Storage.StorageFile])
 $s=W ($f.OpenAsync(0)) ([Windows.Storage.Streams.IRandomAccessStream])
 $d=W ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
 $b=W ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
 $r=W ($e.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult])
 $_.BaseName+"`t"+$r.Text; $s.Dispose()
}"""


def png(a, p):
    """Four times the size with a border, black on white from end to end: what the text reader likes."""
    a = np.clip((a - a.min()) / max(1, np.percentile(a, 99) - a.min()) * 255, 0, 255)
    a = np.pad(255 - a, 8, mode="edge").astype(np.uint8)
    subprocess.run([ffmpeg(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{a.shape[1]}x{a.shape[0]}", "-i", "-", "-vf", "scale=iw*4:ih*4:flags=lanczos",
                    "-frames:v", "1", str(p)], input=a.tobytes(), capture_output=True, timeout=30)


def words_on(bar, d):
    """{"map", "a", "b"} as Windows reads them; what it cannot read is left out"""
    grey = np.median(bar.mean(3), 0)
    box, ps = d / "ocr", d / "ocr.ps1"
    box.mkdir(exist_ok=True)
    for n, (y0, y1, x0, x1) in {"map": (0, 14, 84, 300), "a": (13, 31, 34, 190), "b": (42, 60, 34, 190)}.items():
        png(grey[y0:y1, x0:x1], box / f"{n}.png")
    ps.write_text(OCR, encoding="utf-8")
    exe = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        r = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(ps), str(box)], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out = {}
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        k, _, v = line.partition("\t")
        if k in ("map", "a", "b") and v.strip():
            out[k] = v.strip()
    return out


def emblem(bar, row):
    """The race whose colour the emblem on that row wears, or None. Xol and Legion are both red: Legion's is the paler."""
    y = (16, 45)[row]
    e = np.median(bar[:, y:y + 13, 2:16], 0).reshape(-1, 3)
    s = e.max(1) - e.min(1)
    e = e[s > max(35, .6 * s.max())]
    if len(e) < 20:
        return None
    r, g, b = e.mean(0)
    if g > 1.6 * r and g > 1.6 * b:
        return "Grell"
    if b > 1.8 * r and g > 1.4 * r:
        return "Protectorate"
    if r > 1.25 * g and r > 1.25 * b:
        return "Xol" if g < .32 * r else "Legion" if g > .42 * r else None
    return None


# ---------- the clock ----------
def unit(x):
    x = x - x.mean(-1, keepdims=True)
    return x / (np.linalg.norm(x, axis=-1, keepdims=True) + 1e-6)


ONES = [f"{i:02d}".count("1") for i in range(60)]                # a 1 is narrower: it moves the minutes


def seconds_on(clk, hud):
    """For every frame the seconds 0-59 and the minute on the clock, -1 where it cannot be read"""
    a = clk.astype(np.float32)
    f = a[:, :, 14:].reshape(len(a), -1)
    c = unit(f) @ unit(hud["SS"].reshape(60, -1)).T
    top = np.sort(c, 1)
    s = np.where((top[:, -1] > .88) & (top[:, -1] - top[:, -2] > .006) & (f.std(1) > 12), c.argmax(1), -1)
    m, left, ones = np.full(len(a), -1), unit(a[:, :, :15].reshape(len(a), -1)), np.array(ONES)
    for o in range(3):
        pick, ks = np.flatnonzero((s >= 0) & (ones[np.maximum(s, 0)] == o)), np.flatnonzero(hud["MK"][:, 1] == o)
        if len(pick) and len(ks) > 1:
            c = left[pick] @ unit(hud["MM"][ks].reshape(len(ks), -1)).T
            top = np.sort(c, 1)
            m[pick] = np.where((top[:, -1] > .9) & (top[:, -1] - top[:, -2] > .006), hud["MK"][ks[c.argmax(1)], 0], -1)
    return s, m


def wrap(x):
    return (x + 30) % 60 - 30


def clock_runs(s, m, fps=FPS, win=4):
    """[(v0, v1, [[v, g], ...])]: stretches where the clock on the screen ran at the speed of the video. Every window of 4 s must agree on
    one c with floor(v + c) = the clock; the clock is then known to about 0.05 s."""
    n, w, wins = len(s), win * fps, []
    v = np.arange(n) / fps
    for a in range(0, n - w + 1, fps):
        i = np.arange(a, a + w)
        i = i[s[i] >= 0]
        if len(i) < .6 * w:
            continue
        o = (s[i] - v[i]) % 60                                   # spread evenly over c - 1 to c when it runs
        mid = float(np.angle(np.exp(2j * np.pi * o / 60).mean()) * 60 / (2 * np.pi))
        d = wrap(o - mid)
        ok = np.abs(d) < .75
        if ok.mean() < .85 or d[ok].max() - d[ok].min() < .55:   # frozen, or at another speed
            continue
        q = np.sort(d[ok])
        cut = int(len(q) * .02)
        c = (mid + (q[cut] + q[-1 - cut] + 1) / 2) % 60
        j = i[ok][m[i[ok]] >= 0]
        wins.append((a / fps, c, [int(round((m[x] * 60 + s[x] - v[x] - (c - .5)) / 60)) for x in j]))
    runs = []
    for x in wins:
        if runs and x[0] - runs[-1][-1][0] < 12 and abs(wrap(x[1] - runs[-1][-1][1])) < .35:
            runs[-1].append(x)
        else:
            runs.append([x])
    out = []
    for run in runs:
        if len(run) < 8:
            continue
        c0, turn, off = run[0][1], 0, []
        for k, x in enumerate(run):                              # c without its wrap at 60, along the run
            prev = off[-1] if off else c0
            off.append(prev + wrap(x[1] - prev))
        mins = Counter(q + round((x[1] - o) / 60) for x, o in zip(run, off) for q in x[2])
        if not mins:
            continue
        k, hits = mins.most_common(1)[0]
        if hits < .7 * sum(mins.values()) or hits < 20:
            continue

        def c_at(t):
            return float(np.median([o for x, o in zip(run, off) if abs(x[0] + win / 2 - t) <= 25])) + 60 * k
        v0, v1 = run[0][0], run[-1][0] + win
        # a window reaches over the edge of a pause: the run ends where the clock stops agreeing, second by second
        near = lambda i: s[i] >= 0 and abs(wrap(s[i] - np.floor(i / fps + c_at(i / fps)))) < .5
        good = [k for k in range(int(v0), int(v1)) if np.mean([near(i) for i in range(k * fps, min(n, (k + 1) * fps))] or [0]) >= .7]
        if len(good) < 8:
            continue
        v0, v1 = float(good[0] + (good[0] > 0)), float(good[-1])  # a frozen clock agrees for up to a second more: not counted
        ts = [v0] + [v0 + 60 * j for j in range(1, int((v1 - v0) // 60) + 1) if v1 - (v0 + 60 * j) > 20] + [v1]
        out.append((v0, v1, [[t, t + c_at(min(max(t, v0 + win / 2), v1 - win / 2))] for t in ts]))
    return out


def lock_of(runs, dur):
    """{"points", "stops"} from the runs, or None. A run lasts 20 s or more, the game only goes forward, and all of them are half the video."""
    kept = []
    for r in sorted((r for r in runs if r[1] - r[0] >= 20), key=lambda r: r[0]):
        if not kept or r[2][0][1] >= kept[-1][2][-1][1] - .5:
            kept.append(r)
        elif r[1] - r[0] > kept[-1][1] - kept[-1][0]:            # he went back: the longer stretch stands
            kept[-1] = r
    while len(kept) > 1 and kept[-1][2][0][1] < kept[-2][2][-1][1] - .5:
        kept.pop(-2)
    if not kept or sum(r[1] - r[0] for r in kept) < .5 * dur:
        return None
    return {"points": [[round(v, 2), round(g, 2)] for r in kept for v, g in r[2] if g >= 0], "stops": [[round(a[1], 2), round(b[0], 2)] for a, b in zip(kept, kept[1:]) if b[0] - a[1] > .2]}


def along(points, x, i, o):
    if not points or x < points[0][i] or x > points[-1][i]:
        return None
    for a, b in zip(points, points[1:]):
        if a[i] <= x <= b[i]:
            return a[o] if b[i] == a[i] else a[o] + (b[o] - a[o]) * (x - a[i]) / (b[i] - a[i])
    return None


def video_at(lock, g):
    v = along(lock["points"], g, 1, 0)
    return None if v is None or any(a < v < b for a, b in lock["stops"]) else v


# ---------- the supply ----------
def patches(frames, cx, cy, w=7, h=12):
    """A 7 x 12 piece of every frame about (cx, cy), between the pixels"""
    xs, ys = cx - (w - 1) / 2, cy - (h - 1) / 2
    x0, y0 = int(np.floor(xs)), int(np.floor(ys))
    fx, fy = xs - x0, ys - y0
    f = frames[:, y0:y0 + h + 1, x0:x0 + w + 1].astype(np.float32)
    return ((f[:, :-1, :-1] * (1 - fx) + f[:, :-1, 1:] * fx) * (1 - fy) + (f[:, 1:, :-1] * (1 - fx) + f[:, 1:, 1:] * fx) * fy).reshape(len(frames), -1)


def supply_on(sup, hud, row):
    """The first number of "used / room" on that row for every frame, -1 where it cannot be read. The text stands in the middle of its column,
    so "13 / 12" fits inside "113 / 126": of the layouts that read well the longest is the one."""
    q, n = unit(hud["SUP"]), len(sup)                            # 0-9 and the slash
    best, val = np.full(n, -1.0), np.full(n, -1)                 # best: layout length, then how well it read
    for la in (1, 2, 3):
        for lb in (2, 3):
            L = la + 3 + lb
            xs = [CX - L * P / 2 + (i + .5) * P for i in range(L)]
            c = [unit(patches(sup, x, ROWS[row])) @ q.T for x in xs]
            figs = [i for i in range(L) if i not in (la, la + 1, la + 2)]
            each = [c[i][:, :10].max(1) for i in figs] + [c[la + 1][:, 10]]
            low, mean = np.min(each, 0), np.mean(each, 0)
            lead = np.min([np.diff(np.sort(c[i][:, :10], 1)[:, -2:], axis=1)[:, 0] for i in range(la)], 0)
            got = np.zeros(n, int)
            for i in range(la):
                got = got * 10 + c[i][:, :10].argmax(1)
            lit = np.min([patches(sup, x, ROWS[row]).std(1) for x in (xs[0], xs[-1])], 0) > 30        # an empty cell is no figure
            fine = (low > .6) & (lead > .01) & lit & (L + mean > best)
            best, val = np.where(fine, L + mean, best), np.where(fine, got, val)
    return val


def steady(x):
    """A value stands when a frame beside it says the same"""
    y = x.copy()
    if len(x) > 2:
        y[1:-1] = np.where((x[1:-1] != x[:-2]) & (x[1:-1] != x[2:]), -1, x[1:-1])
    return y


def read_video(vid, hud, mp4, folder=None):
    """Everything wanted from one video file we were given; our working files are gone afterwards, his is untouched."""
    d = (folder or WORK) / ("m_" + re.sub(r"\W", "_", vid))
    d.mkdir(parents=True, exist_ok=True)
    try:
        clk, sup, bar = strips(Path(mp4).resolve(), d)
        if len(clk) < 100:
            raise RuntimeError("too short")
        s, m = seconds_on(clk, hud)
        return {"v": VERSION, "dur": len(clk) / FPS, "said": words_on(bar, d), "races": [emblem(bar, 0), emblem(bar, 1)], "seen": round(float((s >= 0).mean()), 3),
                "lock": lock_of(clock_runs(s, m), len(clk) / FPS), "sup": [[int(x) for x in steady(supply_on(sup, hud, r))] for r in (0, 1)]}
    finally:
        for p in sorted(d.rglob("*"), reverse=True):
            p.rmdir() if p.is_dir() else p.unlink(missing_ok=True)
        d.rmdir()


# ---------- a cast read by a person who watched it ----------
# moments needed, supplies that fit, how well any other game may, and how wide the clock may stay. 12 moments taken out of the three casts read in
# full: the true game fits 82 to 96 in 100, the best of every other game held at most 55 (29 Nov 2026)
MOMENTS, SEEN, SEEN_NEAR, WIDE = 10, .8, .6, 1.001


def read_seen(d):
    """What a person read while watching, as read_video gives it but with "moments" in place of every frame. ValueError when it cannot be so."""
    def sec(x):
        m = re.fullmatch(r"(\d{1,3}):([0-5]\d)", str(x))
        if not m:
            raise ValueError(f"not a clock: {x!r}")
        return int(m[1]) * 60 + int(m[2])
    if len(d.get("races") or []) != 2 or any(r not in RACES for r in d["races"]) or not all(isinstance(d.get(k), str) and d[k].strip() for k in ("a", "b", "map")):
        raise ValueError("names, races or map missing")
    ms = sorted((float(v), sec(g), int(a), int(b)) for v, g, a, b in d["moments"])
    if len(ms) < MOMENTS:
        raise ValueError(f"{len(ms)} moments, {MOMENTS} needed")
    # a clock showing g at video second v: g <= v + c < g + 1; a whole second on the player hides up to one more
    loose = 0 if d.get("exact") else 1
    lo, hi = max(g - v - loose for v, g, _, _ in ms), min(g + 1 - v for v, g, _, _ in ms)
    lock = None
    if .01 < hi - lo <= WIDE:
        c, v0, v1 = (lo + hi) / 2, ms[0][0], ms[-1][0]
        if v1 - v0 >= .5 * float(d["dur"]):
            lock = {"points": [[round(v, 2), round(v + c, 2)] for v in (v0, v1)], "stops": []}
    return {"v": VERSION, "dur": float(d["dur"]), "said": {k: d[k].strip() for k in ("a", "b", "map")}, "races": list(d["races"]), "seen": len(ms), "lock": lock,
            "wide": round(hi - lo, 2), "moments": [list(x) for x in ms]}


def seen_fit(read, ga, gb):
    """(share, supplies compared): a supply fits when it lies between the graph's values on both sides of that moment"""
    ok = n = 0
    for v, _, *two in read["moments"]:
        g = along(read["lock"]["points"], v, 0, 1)
        for s, rows in zip(two, (ga, gb)):
            n += 1
            for (t0, s0), (t1, s1) in zip(rows, rows[1:]):
                if g is not None and t0 <= g <= t1:
                    ok += min(s0, s1) <= s <= max(s0, s1) + 1      # his screen rounds a half up, graph_rows rounds it down
                    break
    return ok / max(1, n), n


# ---------- the games ----------
def plain(s):
    s = re.sub(r"[^\w]", "", unicodedata.normalize("NFKC", s).casefold().replace("!", "l"))
    return s.replace("1", "l").replace("i", "l").replace("0", "o").replace("t", "l")          # what the text reader mixes up


def alike(a, b):
    a, b = plain(a), plain(b)
    return 0.0 if not a or not b else 1.0 if a == b else SequenceMatcher(None, a, b).ratio()


def map_of(words, maps):
    w = re.sub(r"^\W*\w?ew\s+", "", str(words or "").strip(), flags=re.I).casefold()
    hit = sorted(((SequenceMatcher(None, w, m.casefold()).ratio(), m) for m in maps), reverse=True)
    return hit[0][1] if hit and hit[0][0] > .8 and (len(hit) < 2 or hit[0][0] - hit[1][0] > .15) else None


def graph_rows(data):
    """{name: [(t, supply)]} from the game's own end-of-match graph"""
    out = {}
    for x in json.loads(data).get("Rows") or []:
        m = re.match(r"(.*) \[T\d+\]$", x.get("Series") or "", re.S)
        if m and x.get("Time") is not None:
            out.setdefault(m[1], []).append((float(x["Time"]), int(round(x.get("Supply") or 0))))
    return out


def fits(read, row, rows, shift=0.0):
    """(rows equal, rows compared) of one player's graph against one row of the screen, the clock moved by shift"""
    eq = n = 0
    for t, s in rows:
        v = video_at(read["lock"], t + shift)
        i = None if v is None else int(round(v * BFPS))
        if i is None or not 0 <= i < len(row) or row[i] < 0:
            continue
        n += 1
        eq += row[i] == s
    return eq, n


def numbers(read, ga, gb):
    """(share equal, rows compared, seconds the best fit is away from the lock): both players, a on the upper row"""
    got = {}
    for k in range(-15, 16):
        e1, n1 = fits(read, read["sup"][0], ga, k / 10)
        e2, n2 = fits(read, read["sup"][1], gb, k / 10)
        got[k / 10] = ((e1 + e2) / max(1, n1 + n2), n1 + n2)
    top = max(x for x, _ in got.values())
    same = [k for k, (x, _) in got.items() if x >= top - .005]
    return top, got[min(same, key=abs)][1], round(sum(same) / len(same), 2)


ARMY = {"light", "medium", "heavy", "air", "hero"}


def deaths_of(gid):
    """[(t, name)] of every army unit that dies in a held replay"""
    out, who = [], {}
    cls = json.loads((SITE / "public/static/units.json").read_text(encoding="utf-8"))["units"]
    with gzip.open(SITE / "public/e" / f"{gid}.bin", "rt", encoding="utf-8") as f:
        next(f)
        for line in f:
            if '"spawn"' not in line and '"death"' not in line:
                continue
            d = json.loads(line)
            if d["ev"] == "spawn":
                if (cls.get(d.get("cls", "")) or {}).get("role") in ARMY and d.get("player"):
                    who[d["id"]] = d["player"]
            elif d["ev"] == "death" and d["id"] in who:
                out.append((d["t"], who.pop(d["id"])))
    return sorted(out)


def event_error(read, deaths, a, b, shift=0.0):
    """How far the replay's deaths are from supply falling on his screen, in seconds: {"n", "hit", "med", "p90", "late"}, or None. The start of
    each burst counts: a death with none of that player's in the 3 s before it, against the first fall from 3 s before to 3 s after.
    hit is the share of them with a fall at all. Not the nearest fall, which would make any clock look right."""
    errs, n = [], 0
    for name, row in ((a, read["sup"][0]), (b, read["sup"][1])):
        ts = [t for t, p in deaths if p == name]
        for k, t in enumerate(ts):
            v = video_at(read["lock"], t + shift)
            if v is None or (k and t - ts[k - 1] < 3):
                continue
            lo, hi = int((v - 3) * BFPS), int((v + 3) * BFPS) + 1
            if lo < 0 or hi > len(row):
                continue
            n += 1
            last = None
            for i in range(lo, hi):
                if row[i] < 0:
                    continue
                if last is not None and row[i] < last:
                    errs.append(i / BFPS - v)
                    break
                last = row[i]
    if n < 5 or len(errs) < 5:
        return None
    e = sorted(abs(x) for x in errs)
    return {"n": n, "hit": round(len(errs) / n, 2), "med": round(e[len(e) // 2], 2), "p90": round(e[int(len(e) * .9)], 2), "late": round(sorted(errs)[len(errs) // 2], 2)}


SIDE = r"(.{1,60}?)\s*[\(\[]\s*([a-z]{1,12})\s*[\)\]]"
LINE = re.compile(rf"^\W*{SIDE}\s*(?:vs?\.?|versus)\s+{SIDE}(?:\s*(?:on|@|-)\s+(.{{1,40}}?))?\s*[.!]*$", re.I)


def his_words(desc):
    """[(name, race), (name, race)], map words: from 'X (P) vs Y (G) on Map', or None"""
    for line in str(desc or "").splitlines()[:6]:
        m = LINE.match(" ".join(line.split())[:200])
        if m:
            r = [[x for x in RACES if x.lower().startswith(m[i].lower())] for i in (2, 4)]
            if len(r[0]) == 1 and len(r[1]) == 1:
                return [(m[1], r[0][0]), (m[3], r[1][0])], m[5] or ""
    return None, ""


def decide(cast, read, rows_of, held, maps, deaths=deaths_of):
    """{"status": "matched", "gid", ...} only when exactly one game agrees in everything; else why not.
    rows_of(map, before) gives the ranked games: (gid, length, name, race, name, race, graph or None)."""
    def no(why, **kw):
        return {"status": "none", "why": why, **kw}
    said, lock = read["said"], read["lock"]
    if not said.get("a") or not said.get("b"):
        return no("names on the screen not read")
    if not lock:
        return no("clock on the screen not read")
    if any(r is None for r in read["races"]):
        return no("emblems on the screen not read")
    mp = map_of(said.get("map"), maps)
    if not mp:
        return no("map on the screen not read")
    words, wmap = his_words(cast.get("desc"))
    if wmap and map_of(wmap, maps) not in (None, mp):
        return no("his words name another map")
    if words and sorted(r for _, r in words) != sorted(read["races"]):
        return no("his words name other races")
    last, good, near, pair = lock["points"][-1][1], [], 0.0, 0
    for gid, length, n1, f1, n2, f2, data in rows_of(mp, cast["date"]):
        for a, fa, b, fb in ((n1, f1, n2, f2), (n2, f2, n1, f1)):
            same = alike(said["a"], a or "") >= .8 and alike(said["b"], b or "") >= .8 and [fa, fb] == read["races"]
            pair += same
            if not data or (length or 0) < last - 3:
                continue
            g = graph_rows(data)
            if a not in g or b not in g:
                continue
            told = not words or max(min(alike(words[0][0], a), alike(words[1][0], b)), min(alike(words[0][0], b), alike(words[1][0], a))) >= .45
            if "moments" in read:
                share, n = seen_fit(read, g[a], g[b])
                if same and told and share >= SEEN and n >= 2 * MOMENTS:
                    good.append({"gid": gid, "a": a, "b": b, "equal": round(share, 3), "rows": n, "shift": 0.0})
                else:
                    near = max(near, share)
                continue
            e1, k1 = fits(read, read["sup"][0], g[a][::3])       # a quick look first
            e2, k2 = fits(read, read["sup"][1], g[b][::3])
            quick = (e1 + e2) / (k1 + k2) if k1 + k2 >= 10 else 0
            if quick < .45:
                near = max(near, quick)
                continue
            share, n, shift = numbers(read, g[a], g[b])
            if same and told and share >= .85 and n >= 40 and abs(shift) <= 1:
                good.append({"gid": gid, "a": a, "b": b, "equal": round(share, 3), "rows": n, "shift": shift})
            else:
                near = max(near, share)
    near = round(near, 2)
    if len(good) != 1:
        return no(f"{len(good)} ranked games agree; {pair} with these names, races and map", near=near)
    g = {**good[0], "near": near}
    if near > (SEEN_NEAR if "moments" in read else .6):
        return no("another game is too near", **g)
    if g["gid"] not in held:
        return {"status": "unheld", "why": "the game is known, its replay is not held", **g}
    if "moments" in read:
        return {"status": "matched", "events": None, **g}
    try:
        ev = event_error(read, deaths(g["gid"]), g["a"], g["b"])
    except (OSError, ValueError, KeyError):
        return no("replay not read")
    if not ev or ev["med"] > 1.0 or ev["hit"] < .7:
        return no("replay events do not agree", events=ev, **g)
    return {"status": "matched", "events": ev, **g}


# ---------- the run ----------
def games_in(db):
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)

    def rows_of(mp, before):
        return con.execute("SELECT g.gid, g.length_s, g.p1_name, g.p1_fac, g.p2_name, g.p2_fac, r.data FROM games g LEFT JOIN graphs r USING(gid) WHERE g.map=? AND g.played<?",
                           (RAWMAP.get(mp, mp), before))
    return con, rows_of


def update(argv=()):
    if np is None or not HUD.exists():
        tell("numpy or cast_hud.npz missing: nothing done")
        return 0
    st = load(STATE, None)
    if st is None and STATE.exists():
        tell("cache/cast_match.json cannot be read: left alone")
        return 1
    st = st or {}
    before, now = json.dumps(st, sort_keys=True), time.time()
    kept = {v: k for v, k in load(PRIV / "casts.json", {"casts": {}})["casts"].items() if re.fullmatch(r"[\w-]{11}", v, re.A) and k.get("no", 0) < 2}
    for v in kept:                                               # known, nobody has read it yet: no game, no clock
        st.setdefault(v, {"status": "unread", "why": "not read from its screen yet"})
    try:
        if "--seen" in argv:
            d = json.loads(Path(argv[argv.index("--seen") + 1]).read_text(encoding="utf-8"))
            v, read = d["id"], read_seen(d)
        elif "--file" in argv:
            v, mp4 = argv[argv.index("--file") + 1:][:2]
            with np.load(HUD) as z:
                hud = {k: z[k] for k in z.files}
            read = read_video(v, hud, mp4) if v in kept else None
        else:
            v = read = None
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError) as x:
        tell("not read:", f"{type(x).__name__}: {str(x)[:140]}")
        return 1
    if v is not None:
        if v not in kept:
            tell(v, "is not one of his casts")
            return 1
        if "moments" in read and st[v].get("status") == "matched" and "moments" not in st[v]["read"]:
            tell(v, "was read frame by frame: that stands")
            return 1
        st[v] = {"at": now, "read": read}
        tell(v, "read:", read["said"], read["races"], "lock" if read["lock"] else f"no lock {read.get('wide', '')}")
    need = [v for v, e in st.items() if v in kept and e.get("read") and e.get("status") != "matched"]
    if need and (ROOT / "matches.db").exists():
        con, rows_of = games_in(ROOT / "matches.db")
        held = {g["gid"] for g in load(SITE / "public/games.json", {"games": []})["games"] if g.get("replay")}
        maps = load(SITE / "public/games.json", {}).get("maps") or []
        key = f"{con.execute('SELECT COUNT(*) FROM graphs').fetchone()[0]}:{len(held)}"
        for v in need:
            e = st[v]
            # tried against just these games already, or within six hours, or for two weeks now: a game played before its cast comes no later
            if e.get("tried") == key or (e.get("tried") and "--offline" not in argv and (now - e.get("when", 0) < WAIT or now - e.get("at", 0) > 14 * 86400)):
                continue
            st[v] = {k: x for k, x in e.items() if k in ("read", "at", "tries")}
            st[v].update(decide(kept[v], e["read"], rows_of, held, maps), tried=key, when=now)
            tell(v, {k: x for k, x in st[v].items() if k in ("status", "why", "gid", "equal", "rows", "shift", "events", "near")})
        con.close()
    locks = {v: {"gid": e["gid"], **e["read"]["lock"], "proof": {k: e[k] for k in ("equal", "rows", "shift", "near", "events")}, **({"wide": e["read"]["wide"]} if "wide" in e["read"] else {})} for v, e in sorted(st.items()) if e.get("status") == "matched"}
    if json.dumps(st, sort_keys=True) != before:
        save(STATE, st, separators=(",", ":"))
    if load(LOCKS, None) != locks:
        save(LOCKS, locks, indent=1)
        tell("cast_locks.json written:", len(locks))
    return 0


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(update(sys.argv[1:]))
