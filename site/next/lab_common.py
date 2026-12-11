"""What build_builds.py, test_lab_data.py and the playback proof share: replay class -> Build Lab command."""
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
LAB = HERE / "lab_engine"
ENGINE = HERE / "lab_engine"       # the desktop's engine with the two data fixes (lab_engine/build.py); without its wasm, the desktop's own
if not (ENGINE / "desktop.wasm").exists():
    ENGINE = LAB / "native-assets"
XML = ENGINE / "ZeroSpaceGrell.xml" if ENGINE.name == "lab_engine" else LAB.parent / "zerospace-fusion/main/patch-20261123c/Versions/ZeroSpaceGrell.xml"
sys.path[:0] = [str(HERE), str(ROOT / "analysis")]
import build_data as B  # noqa: E402
import openers as O  # noqa: E402

BUILD = B.BS.LAB_BUILD            # the build the Lab's own data is from, whatever the site's numbers are from
# Two researches share one in-game name (Performance Enhancers): the class says which.
FIXED = {"RI_AThrall_T2Speed_C": "Research Steelsworn Speed", "RI_Thrall_T2Speed_C": "Research Thrall Attack + Move Speed",
         "Building_Grell_CultivatorAttacker_C": "Research Cultivator Defender"}
RAW_XOL = {"Roller", "Xyther", "Spectron"}        # pressed from a charged building: no queue in the replay


def races():
    return {r.findtext("Name"): r for r in ET.parse(XML).getroot().findall("Races/Race")}


class Race:
    def __init__(self, node, F):
        self.F, self.name = F, node.findtext("Name")
        self.commands = {x.findtext("Name"): x for x in node.findall("Commands/Command")}
        self.alias = {n.get("info")[9:].split(".")[0]: n.text for n in node.iter("Name") if (n.get("info") or "").startswith("In game: ")}
        self.alias.update({"Labourer": "Legion Labourer", "Merc: Free Corsairs": "Corsair Mercenaries",
                           **{"Merc: " + m: m + " Mercenaries" for m in ("Endari", "Valkaru", "Marran", "Arandi")},
                           "Merc: Cha'Kru Anqas temple": "Cha'Kru Mercenaries (Anqas)",
                           "Merc: Cha'Kru Stars temple": "Cha'Kru Mercenaries (Stars)"})
        self.memo = {}

    def match(self, cls, verbs):
        k = (cls, verbs)
        if k not in self.memo:
            self.memo[k] = self._match(cls, verbs)
        return self.memo[k]

    def _match(self, cls, verbs):
        if cls in FIXED:
            c = FIXED[cls]
            return c if c in self.commands else None
        for nm in (O.NAMES.get(cls, ("",))[0], O.UPG.get(cls), self.F.exact.get(cls, {}).get("name"), self.F.name(cls)):
            if not nm:
                continue
            for name in (self.alias.get(nm, nm), nm):
                for verb in verbs:
                    if f"{verb} {name}" in self.commands:
                        return f"{verb} {name}"
        return None

    def cost(self, cmd):
        c = self.commands[cmd]
        return float(c.findtext("HexCost") or 0), float(c.findtext("FluxCost") or 0)

    def done(self, cmd):
        """(what completes, after how many seconds, how many)"""
        c = self.commands[cmd]
        for tag in ("UnitComplete", "BuildingComplete", "ResearchComplete", "MorphSourceBuilding"):
            n = c.find(tag)
            if n is not None:
                return n.text, float(n.get("time") or 0), int(n.get("count") or 1)
        return None, 0.0, 1
