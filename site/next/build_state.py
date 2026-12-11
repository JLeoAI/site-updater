"""Which game build the site's numbers are from. Every builder reads build_state.json through here; only live/build_watch.py writes it.

  build, old_build     the build in use, and the one its "changed" rows are against
  installed            the build Steam has on this PC (newer than build while a new one waits or is held)
  patch, patch_at, patch_from, patch_label     when the numbers last changed, where "since patch" windows start, and what they are called
  lab_build, lab_patch                         the build the Build Lab's own data is from (moved by hand when the Lab is updated)
  removed              upgrades no longer in the game: no page, and no row among today's upgrades
  no_words             keys of abilities, upgrades and talents whose words a later build may contradict: shown without words until checked
  no_tier              keys of units whose building changed since the community library gave their tier: shown without one until checked
  seen, watch, past    the watcher's own notes: when each build was first seen, what it is doing, the builds switched before
A trial build points these at its own copies: ZS_BUILD_STATE, ZS_INCOMING, ZS_OUT, ZS_CACHE, ZS_DB.
"""
import json
import os
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FILE = Path(os.environ.get("ZS_BUILD_STATE") or HERE / "build_state.json")
S = json.loads(FILE.read_text(encoding="utf-8"))
BUILD, OLD_BUILD, LAB_BUILD, LAB_PATCH = S["build"], S["old_build"], S["lab_build"], S["lab_patch"]
PATCH, PATCH_AT, PATCH_FROM, PATCH_LABEL = S["patch"], S["patch_at"], S["patch_from"], S["patch_label"]
REMOVED, NO_WORDS, NO_TIER = set(S["removed"]), set(S["no_words"]), set(S["no_tier"])


def folder(b):
    """A build's extracted files; a trial reads the new build from where it is waiting."""
    inc = os.environ.get("ZS_INCOMING")
    return Path(inc) / b if inc and (Path(inc) / b).is_dir() else ROOT / "game_files" / b


def day(iso):
    d = date.fromisoformat(iso[:10])
    return f"{d.day} {d:%b}"


def behind(s=None):
    """Words for the pages while Steam has a newer build than the numbers; nothing when they are the same."""
    s, out = s or S, {}
    newer = int(s["installed"]) > int(s["build"])
    if newer:
        out["numbers"] = f"Numbers from the {day(s['patch'])} patch"
    if newer or s["lab_patch"] != s["patch"]:
        out["lab_numbers"] = f"Lab numbers from the {day(s['lab_patch'])} patch"
    return out
