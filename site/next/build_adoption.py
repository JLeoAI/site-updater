"""Build compact multi-slice Unit/Talent/Upgrade Adoption & Bias-Removed Merc Synergy data.

Writes:
  site/next/public/d/adoption.json   (<35 KB minified, 25 Patch x Elo x Matchup slices)
Cache:
  site/next/cache/adoption_replays_v1.json   (mtime/size-cached 1v1 replay summaries)

Sources:
  1. stats_api DuckDB views (`v_pvp_1v1`, `v_match_chart_units_clean`) for main-faction &
     5-merc combat unit adoption + 5-merc x 4-race synergy win/game grids.
  2. Parsed 1v1 ladder replays (`replays/events/*.jsonl.gz`) + `matches.db` (read-only) for
     talents, paired upgrades, merc hero picks, 0-damage support units (Hauler, Tow Bot),
     and all 6 Cha'Kru units + Cha'Kru replay synergy baseline.

Usage:
  python -I site/next/build_adoption.py
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import site
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

# Allow duckdb/pyarrow from user site-packages when invoked under `python -I` (daily.py / publish_live.py).
try:
    import duckdb  # noqa: F401
except ImportError:
    _usp = site.getusersitepackages()
    if _usp and _usp not in sys.path:
        sys.path.append(_usp)

NEXT = Path(__file__).resolve().parent
ROOT = NEXT.parents[1]
STATS_API_DIR = ROOT / "stats_api"
PARQUET_DIR = STATS_API_DIR / "parquet"
REPLAY_DIR = ROOT / "replays" / "events"
MATCHES_DB = ROOT / "matches.db"
CACHE_PATH = NEXT / "cache" / "adoption_replays_v1.json"
OUT_PATH = NEXT / "public" / "d" / "adoption.json"

CACHE_VERSION = 1

RACES = ["Grell", "Protectorate", "Legion", "Xol"]
MERCS_5 = ["Free Corsairs", "Valkaru", "Arandi", "Marran", "Endari"]
MERCS_6 = ["Free Corsairs", "Valkaru", "Arandi", "Marran", "Cha'Kru", "Endari"]

F_MAP = {1: "Protectorate", 2: "Grell", 3: "Legion", 4: "Xol"}
MF_MAP = {5: "Marran", 6: "Free Corsairs", 7: "Valkaru", 8: "Cha'Kru", 9: "Arandi", 10: "Endari"}

# Safety checks matching build_data.py & build_unit_combat.py
BANNED = re.compile(r"7656119\d{10}|[A-Za-z]:[/\\]+Users", re.I)
BAD_CHECKS = [
    ("steam id", re.compile(r"7656119\d{5,}")),
    ("windows path", re.compile(r"[A-Za-z]:[\\/]{1,2}[A-Za-z]")),
    ("email", re.compile(r"[\w.+-]+@[\w-]+\.\w{2,}")),
    ("private field", re.compile(r'"(pid|uploader|sid|steam\w*|reader|host\w*|path)"\s*:', re.I)),
]

# ---------------------------------------------------------------------------
# Verified static catalog ordering (MUST stay 100% aligned with adoption.js!)
# ---------------------------------------------------------------------------
MAIN_UNITS = {
    "Grell": {
        1: [
            ("Stinger", "Stinger", "chart"),
            ("Lasher", "Lasher", "chart"),
            ("Mandragora", "Mandragora", "chart"),
            ("Skrell", "Skrell", "chart"),
        ],
        2: [
            ("Keeper", "Keeper", "chart"),
            ("Harbinger", "Harbinger", "chart"),
            ("Weaver", "Weaver", "chart"),
        ],
        3: [
            ("Reaver", "Reaver", "chart"),
            ("Behemoth", "Behemoth", "chart"),
            ("Thresher", "Thresher", "chart"),
        ],
    },
    "Protectorate": {
        1: [
            ("Commando", "Commando", "chart"),
            ("Bastion", "Bastion", "chart"),
            ("Sentinel", "Sentinel", "chart"),
        ],
        2: [
            ("Titan", "Titan", "chart"),
            ("Predator", "Predator", "chart"),
            ("Ironwing", "Ironwing", "chart"),
            ("Griffin", "Griffin", "chart"),
            ("Hauler", "Troop_Prot_MP_Hauler_C", "replay"),
            ("Cyclops", "Cyclops", "chart"),
        ],
        3: [
            ("Hellfire", "Hellfire", "chart"),
            ("Juggernaut", "Juggernaut", "chart"),
            ("Strider", "Strider", "chart"),
        ],
    },
    "Legion": {
        1: [
            ("Thrall", "Thrall", "chart"),
            ("Exalted", "Exalted", "chart"),
            ("Steelsworn", "Steelsworn", "chart"),
        ],
        2: [
            ("Dark Disciple", "Dark Disciple", "chart"),
            ("Mammoth", "Mammoth", "chart"),
        ],
        3: [
            ("Terror Tank", "Terror Tank", "chart"),
            ("Dreadnought", "Dreadnought", "chart"),
            ("Storm Bringer", "Storm Bringer", "chart"),
        ],
    },
    "Xol": {
        1: [
            ("Spectron", "Spectron", "chart"),
            ("Roller", "Roller", "chart"),
            ("Xyther", "Xyther", "chart"),
        ],
        2: [
            ("Synapse", "Synapse", "chart"),
            ("Defiant", "Defiant", "chart"),
            ("Echo", "Echo", "chart"),
        ],
        3: [
            ("Paradox", "Paradox", "chart"),
            ("Eradicator", "Eradicator", "chart"),
            ("Aegis", "Aegis", "chart"),
            ("Cataclyst", "Cataclyst", "chart"),
            ("Gravitron", "Gravitron", "chart"),
        ],
    },
}

MAIN_TALENTS = {
    "Grell": {
        1: [
            ("T1", "Koru Symbiosis", "Koru Symbiosis", ["RI_HeroXP_Grell_T1HealBonus_C"]),
            ("T1", "Mycelial Reach", "Mycelial Reach", ["RI_HeroXP_Grell_GathererCultivatorBuff_C"]),
            ("T2", "Rapid Germ.", "Rapid Germination", ["RI_HeroXP_Grell_FasterConstruction_C"]),
        ],
        2: [
            ("T3", "Adaptive Mitosis", "Adaptive Mitosis", ["RI_HeroXP_Grell_InfuseRange_C"]),
            ("T3", "Catalyzed Inf.", "Catalyzed Infusion", ["RI_HeroXP_Grell_Infuse_Buff_C"]),
            ("T4", "Pheromone Inv.", "Pheromone Invigoration", ["RI_HeroXP_Grell_T4Speed_C"]),
        ],
        3: [
            ("T5", "Deep Nest", "Deep Nest", ["RI_Topbar_DeepNest_C"]),
            ("T5", "Tree of Life", "Tree of Life", ["RI_TopBar_GrellTreeOfLife_C"]),
            ("T6", "Bloom Fasciation", "Bloom Fasciation", ["RI_HeroXP_Grell_T6_InfuseBuff_C"]),
        ],
    },
    "Protectorate": {
        1: [
            ("T1", "Battle-Hardened", "Battle-Hardened", ["RI_HeroXP_Prot_VeterancyBonus_C"]),
            ("T1", "Rapid Reconst.", "Rapid Reconstitution", ["RI_HeroXP_Prot_ImprovedRecall_C"]),
            ("T2", "Energy Prod.", "Energy Production", ["RI_Talent_Prot_MP_TopbarPower_C"]),
        ],
        2: [
            ("T3", "Reinforcements", "Reinforcements", ["RI_TopBar_EnableReinforcements_C"]),
            ("T3", "Airstrike", "Airstrike", ["RI_TopBar_Airstrike_C"]),
            ("T4", "Arsenal of 5th", "Arsenal of the Fifth", ["RI_HeroXP_Prot_T4Weapon_C"]),
        ],
        3: [
            ("T5", "Force Multiplier", "Force Multiplier", ["RI_HeroXP_Prot_ForceMultiplier_C"]),
            ("T5", "Sol Invictus", "Sol Invictus", ["RI_TopBar_WeaponX_C"]),
            ("T6", "Priora's Finest", "Priora's Finest", ["RI_HeroXP_Prot_T6Veterancy_C"]),
        ],
    },
    "Legion": {
        1: [
            ("T1", "War Experience", "War Experience", ["RI_HeroXP_EmpireXPKills_C"]),
            ("T1", "Impr. Conduits", "Improved Conduits", ["RI_HeroXP_Empire_Conduits_C"]),
            ("T2", "Efficient Upg.", "Efficient Upgrades", ["RI_HeroXP_Legion_T2CheapUpgrades_C"]),
        ],
        2: [
            ("T3", "Trifecta", "Trifecta", ["RI_HeroXP_Empire_ReanimateHero_C"]),
            ("T3", "Summon Obelisk", "Summoning Obelisk", ["RI_Xol_TopbarAbility_MP_SummoningObelisk_C"]),
            ("T4", "Impr. Casting", "Improved Spellcasting", ["RI_HeroXP_Legion_T4EnergyCD_C"]),
        ],
        3: [
            ("T5", "Spawn Monolith", "Spawn Monolith", ["RI_Topbar_EmpireMonolith_C"]),
            ("T5", "Ritual", "Ritual", ["RI_TopBar_Empire_Ritual_C"]),
            ("T6", "Unending Army", "Unending Army", ["RI_HeroXP_Legion_T6ZombieBuff_C"]),
        ],
    },
    "Xol": {
        1: [
            ("T1", "Jump Start", "Jump Start", ["RI_Talent_Xol_MP_OverclockT1_C"]),
            ("T1", "Instant Core", "Instant Power Core", ["RI_Talent_Xol_MP_InstantPowerCore_C"]),
            (
                "T2",
                "Overclock Prod.",
                "Overclocked Production",
                [
                    "RI_Talent_Xol_MP_ProductionChargeUpgrade_2_C",
                    "RI_Talent_Xol_MP_ProductionChargeUpgrade_B_C",
                ],
            ),
        ],
        2: [
            ("T3", "Eff. Replication", "Efficient Replication", ["RI_Talent_Xol_MP_ReplicateTimeReduce_C"]),
            ("T3", "Unmerge", "Unmerge", ["RI_Xol_TopbarAbility_MP_Unmerge_C"]),
            ("T4", "Impr. Systems", "Improved Systems", ["RI_Talent_Xol_MP_T4OverclockBuff_C"]),
        ],
        3: [
            ("T5", "Orbital Laser", "Orbital Laser", ["RI_Xol_TopbarAbility_MP_OrbitalLaser_C"]),
            ("T5", "Havoc", "Havoc", ["RI_Topbar_Xol_Havoc_C"]),
            ("T6", "T2 Upgrades", "T2 Upgrades", ["RI_Talent_Xol_MP_T3Upgrades_C"]),
        ],
    },
}

MERC_HEROES = [
    ("Free Corsairs", "Yearl", "hero-yearl", "Yearl"),
    ("Valkaru", "Mondar & Torq", "hero-mondar-and-torq", "Mondar"),
    ("Arandi", "I'olin", "hero-i-olin", "I'olin"),
    ("Marran", "Hel", "hero-hel", "Hel"),
    ("Cha'Kru", "Loi'kru", "hero-loi-kru", "Loi'kru"),
    ("Endari", "Umbra", "hero-umbra", "Umbra"),
]

MERC_UNITS = {
    "Free Corsairs": {
        1: [
            ("Rover", "Corsair Rover", "chart"),
            ("Deadeye", "Corsair Deadeye", "chart"),
            ("Raider", "Corsair Raider", "chart"),
        ],
        2: [("Hovercraft", "Corsair Hovercraft", "chart")],
        3: [("Flamer", "Corsair Flamer", "chart")],
    },
    "Valkaru": {
        1: [
            ("Hound", "Valkaru Hound", "chart"),
            ("Shock Trooper", "Valkaru Shock Trooper", "chart"),
        ],
        2: [
            ("Mortar Brute", "Valkaru Mortar Brute", "chart"),
            ("Tow Bot", "Troop_Valk_Grabber_C", "replay"),
        ],
        3: [("Flame Walker", "Valkaru Flame Walker", "chart")],
    },
    "Arandi": {
        1: [
            ("Phoenix Guard", "Arandi Phoenix Guard", "chart"),
            ("Asterion", "Arandi Asterion", "chart"),
        ],
        2: [
            ("Judgement", "Arandi Judgement", "chart"),
            ("Ethermancer", "Arandi Ethermancer", "chart"),
        ],
        3: [("Chronowarper", "Arandi Chronowarper", "chart")],
    },
    "Marran": {
        1: [
            ("Pulse Skimmer", "Marran Pulse Skimmer", "chart"),
            ("Sharpshooter", "Marran Sharpshooter", "chart"),
        ],
        2: [
            ("Badger", "Marran Badger", "chart"),
            ("Heavy Trooper", "Marran Heavy Trooper", "chart"),
        ],
        3: [("Halo Tank", "Marran Halo Tank", "chart")],
    },
    "Cha'Kru": {
        1: [
            ("Chas'ki", "Troop_Kingdom_Warrior_C", "replay"),
            ("Clakjaw", "Troop_Kingdom_Crab_C", "replay"),
            ("Pak'o", "Troop_KingdomCultist_C", "replay"),
            ("Ghost Crab", "Troop_KingdomCrabSmall_C", "replay"),
        ],
        2: [("Saq'chi", "Troop_Kingdom_Rageborn_C", "replay")],
        3: [("Hat'un", "Troop_Kingdom_CannibalShrimp_C", "replay")],
    },
    "Endari": {
        1: [
            ("Shade", "Endari Shade", "chart"),
            ("Needler", "Endari Needler", "chart"),
            ("Shadow Leech", "Endari Shadow Leech", "chart"),
        ],
        2: [("Wyrm", "Endari Wyrm", "chart")],
        3: [("Devourer", "Endari Devourer", "chart")],
    },
}

MERC_TALENTS = {
    "Free Corsairs": {
        1: ("T2", "Pillage", "Pillage", ["RI_HeroXP_Dread_Pillage_C"]),
        2: ("T4", "Plundered Optics", "Plundered Optics", ["RI_HeroXP_Dread_VisionSpeed_C"]),
        3: ("T6", "Entrenched Hideouts", "Entrenched Hideouts", ["RI_HeroXP_Dread_T6DreadBunker_C"]),
    },
    "Valkaru": {
        1: (
            "T2",
            "Rocket Hounds",
            "Rocket Hounds",
            ["RI_HeroXP_Valkaru_T2_RocketHounds_C", "RI_HeroXP_Valkaru_HoundsOfWar_C"],
        ),
        2: ("T4", "Relic Plating", "Relic Plating", ["RI_HeroXP_Valkaru_T4Armor_C"]),
        3: ("T6", "Pulverizers", "Pulverizers", ["RI_HeroXP_Valkaru_Buff_C"]),
    },
    "Arandi": {
        1: ("T2", "Lore of Flux", "Lore of Flux", ["RI_HeroXP_Arandi_AdditionalHarvester_C"]),
        2: ("T4", "Ghostplane Sight", "Ghostplane Sight", ["RI_HeroXP_Arandi_T4RangeCD_C"]),
        3: ("T6", "Penumbra Ascendant", "Penumbra Ascendant", ["RI_HeroXP_Arandi_T6TavernBonus_C"]),
    },
    "Marran": {
        1: ("T2", "Life Path", "Life Path", ["RI_HeroXP_Marran_MoreXP_C"]),
        2: ("T4", "Pulse Capacitors", "Pulse Capacitors", ["RI_HeroXP_Marran_T4RangePower_C"]),
        3: ("T6", "Bulwark Amp.", "Bulwark Amplification", ["RI_HeroXP_Marran_T6TavernBonus_C"]),
    },
    "Cha'Kru": {
        1: ("T2", "Immortal Lineage", "Immortal Lineage", ["RI_HeroXP_Kingdom_T4_Revive_C"]),
        2: ("T4", "Blood for Blood", "Blood for Blood", ["RI_HeroXP_Kingdom_T4LifeArmor_C"]),
        3: ("T6", "Leviathan Children", "Children of the Leviathan", ["RI_HeroXP_Kingdom_T6ChakruBuff_C"]),
    },
    "Endari": {
        1: ("T2", "They Writhe", "They Writhe", ["RI_HeroXP_Endari_T2_ShadowLeeches_C"]),
        2: ("T4", "Unceasing Violence", "Unceasing Violence", ["RI_HeroXP_Endari_T4_Stats_C"]),
        3: ("T6", "The Veil Shatters", "The Veil Shatters", ["RI_HeroXP_Endari_T6_Night_C"]),
    },
}

UPG_GROUPS = {
    "Grell": {
        1: [
            (
                "STINGER",
                [
                    ("Extensor Adapt.", "Extensor Adaptation", "RI_Stinger_MovementSpeed_C"),
                    ("Biomass Subm.", "Biomass Submersion", "RI_Grelling_StealthCreep_C"),
                ],
            ),
            (
                "LASHER",
                [
                    ("Caustic Spines", "Caustic Spines", "RI_Lasher_Attack_Range_C"),
                    ("Sinuous Musc.", "Sinuous Musculature", "RI_Lasher_MovementSpeed_C"),
                ],
            ),
            (
                "MANDRAGORA",
                [
                    ("Wide Mandibles", "Wide Mandibles", "RI_Grell_Beetle_SplashWeapon_C"),
                    ("Tunnel", "Tunnel", "RI_Grell_Beetle_Burrow_C"),
                ],
            ),
            (
                "SKRELL",
                [
                    ("Thoracic Sacs", "Thoracic Sacs", "RI_Grell_Skrellin_Range_C"),
                    ("Volatile Acids", "Volatile Acids", "RI_Grell_Skrelling_SelfExplode_C"),
                ],
            ),
        ],
        2: [
            (
                "STINGER (T2)",
                [
                    ("Dissolving Venom", "Dissolving Venom", "RI_Stinger_PoisonSting_C"),
                    ("Pouncing Reflex", "Pouncing Reflex", "RI_Grelling_JumpDownCliffs_C"),
                ],
            ),
            (
                "LASHER (T2)",
                [
                    ("Camouflage", "Camouflage", "RI_Grell_Lasher_Camo_C"),
                    ("Take Flight", "Take Flight", "RI_Grell_MP_Lasher_TakeFlight_C"),
                ],
            ),
            (
                "KEEPER",
                [
                    ("Exoskeleton", "Exoskeleton Reinforcement", "RI_Grell_BroodGuard_HPUpgrade_C"),
                    ("Cytokinin Surge", "Cytokinin Surge", "RI_Grell_BroodGuard_RegenUpgrade_C"),
                ],
            ),
            (
                "HARBINGER",
                [
                    ("Hemal Vents", "Hemal Vents", "RI_Ability_EruptionRadius2_C"),
                    ("Myogenic Tarsals", "Myogenic Tarsals", "RI_Harbinger_Speed_and_Armor_C"),
                ],
            ),
            (
                "MANDRAGORA (T2)",
                [("Endorphic Frenzy", "Endorphic Frenzy", "RI_Grell_Beetle_KillStim_C")],
            ),
            (
                "WEAVER",
                [("Koru Neuropaths", "Koru Neuropaths", "RI_Grell_Weaver_CastRange_C")],
            ),
        ],
        3: [
            (
                "BEHEMOTH",
                [
                    ("Colossal Maw", "Colossal Maw", "RI_Grell_Behemoth_WeaponRange_C"),
                    ("Deathbloom", "Deathbloom", "RI_Grell_Behemoth_Sacrifice_C"),
                ],
            ),
            (
                "REAVER",
                [
                    ("Elder Carapace", "Elder Carapace", "RI_Grell_Reaver_ArmorRating_C"),
                    ("Fluxblood Surge", "Fluxblood Surge", "RI_Grell_Reaver_ImprovedCharge_C"),
                ],
            ),
            (
                "THRESHER",
                [
                    ("Corroding Exp.", "Corroding Expulsion", "RI_Grell_Thresher_DoT_C"),
                    ("Anchoring Tend.", "Anchoring Tendrils", "RI_Grell_Thresher_FastSiege_C"),
                ],
            ),
            (
                "KEEPER (T3)",
                [("Accel. Mitosis", "Accelerated Mitosis", "RI_Grell_BroodGuard_MoreSpiderlings_C")],
            ),
        ],
    },
    "Protectorate": {
        1: [
            (
                "COMMANDO",
                [
                    ("Magnetic Rifling", "Magnetic Rifiling", "RI_Prot_Com_Range_C"),
                    ("Impulse Thrusters", "Impulse Thrusters", "RI_Prot_Commando_ImprovedJump_C"),
                ],
            ),
            (
                "BASTION",
                [
                    ("Reactive Armor", "Reactive Armor", "RI_Prot_MedMech_Armor_C"),
                    ("Kinetic Mode", "Kinectic Mode", "RI_Prot_MedMech_SpeedyBuff_C"),
                ],
            ),
            (
                "SENTINEL",
                [
                    ("Longshot Calib.", "Longshot Calibration", "RI_RocketTrooper_AttackRange_C"),
                    ("Hyperdense Rds", "Hyperdense Rounds", "RI_RocketTrooper_HeavyAttack_C"),
                ],
            ),
        ],
        2: [
            (
                "TITAN",
                [
                    ("Antimatter Boost", "Antimatter Boosters", "RI_Atlas_Attack_Range_All_C"),
                    ("Jetpack", "Jetpack", "RI_Prot_Atlas_Jump_C"),
                ],
            ),
            (
                "BASTION (T2)",
                [
                    ("Overpressure", "Overpressure Nozzle", "RI_Prot_MedMech_Range_C"),
                    ("Retribution", "Retribution Protocol", "RI_Prot_MP_Bastion_SelfDestruct_C"),
                ],
            ),
            (
                "IRONWING",
                [
                    ("Crippling Payload", "Crippling Payload", "RI_Prot_MP_Ironwing_SunderMissileUpgrade_C"),
                    ("Thrust Boosters", "Thrust Boosters", "RI_Prot_MP_Ironwing_MovespeedUpgrade_C"),
                ],
            ),
            (
                "PREDATOR",
                [
                    ("Reinforced Matrix", "Reinforced Matrix", "RI_Prot_Predator_PermShield_C"),
                    ("Proximity Mine", "Proximity Mine", "RI_Predator_MineUpgrade_C"),
                ],
            ),
            (
                "HAULER",
                [
                    ("Medbays", "Medbays", "RI_Hauler_Upg_Healing_C"),
                    ("Transport", "Transport", "RI_Hauler_Upg_Transport_C"),
                ],
            ),
            (
                "GRIFFIN",
                [
                    ("Support Matrix", "Support Matrix", "RI_Prot_MP_Griffin_UpgradeHealTurret_C"),
                    ("EMP", "EMP", "RI_Prot_Artemis_EMP_C"),
                ],
            ),
            (
                "COMMANDO (T2)",
                [("Eagle Tactics", "Eagle Tactics", "RI_Prot_Commando_LandStim_C")],
            ),
            (
                "CYCLOPS",
                [("Charge Speed", "Charge Speed", "RI_Prot_Disrupter_ChargeTime_C")],
            ),
        ],
        3: [
            (
                "JUGGERNAUT",
                [
                    ("Heavy Plating", "Heavy Plating", "RI_Prot_MP_Juggernaut_Armor_C"),
                    ("Mobile Disch.", "Mobile Discharge", "RI_Prot_Juggernaut_HeatDischargeMoveCast_C"),
                ],
            ),
            (
                "HELLFIRE",
                [("Resonant Missiles", "Resonant Missiles", "RI_Prot_Striker_ResonantMissiles_C")],
            ),
        ],
    },
    "Legion": {
        1: [
            (
                "THRALL",
                [
                    ("Battle Frenzy", "Battle Frenzy", "RI_Empire_Thrall_T1A_C"),
                    ("Charged Shot", "Charged Shot", "RI_Empire_Thrall_T1B_C"),
                ],
            ),
            (
                "EXALTED",
                [
                    ("Hallowed Strike", "Hallowed Strike", "RI_Rhino_HallowedStrike_C"),
                    ("Maul", "Maul", "RI_Empire_Rhino_Maul_C"),
                ],
            ),
            (
                "STEELSWORN",
                [
                    ("Alloy Armor", "Alloy Armor", "RI_Empire_ThrallArmored_T1A_C"),
                    ("Saw", "Saw", "RI_Empire_ThrallArmored_Saw_C"),
                ],
            ),
        ],
        2: [
            (
                "GALAVAX (HERO)",
                [
                    ("Lightning Spear", "Lightning Spear", "RI_Empire_Hero3_LightningSpear_C"),
                    ("Boundless Aton.", "Boundless Atonement", "RI_Empire_Hero3_ImprovedSacrificeHealing_C"),
                ],
            ),
            (
                "KRAEGAR (HERO)",
                [
                    ("More Feed", "More Feed", "RI_Empire_Hero2_MoreFeed_C"),
                    ("Speedburst", "Speedburst Upgrade", "RI_Empire_Hero2_SpeedburstAOE_C"),
                ],
            ),
            (
                "INQUISITRESS",
                [
                    ("Impr. Charge", "Improved Charge", "RI_Empire_Hero1_ImprovedCharge_C"),
                    ("Impr. Cleave", "Improved Cleave", "RI_Empire_Hero1_ImprovedCleave_C"),
                ],
            ),
            (
                "DARK DISCIPLE",
                [("Frenzy", "Frenzy", "RI_Leg_Psyker_Frenzy_C")],
            ),
            (
                "MAMMOTH",
                [("Ironhide Accord", "Ironhide Accord", "RI_Empire_Mammoth_DoubleStats_C")],
            ),
        ],
        3: [
            (
                "KRAEGAR (T3)",
                [
                    ("Expl. Warhead", "Explosive Warhead", "RI_Empire_Hero2_PiercingShotExplosion_C"),
                    ("Beast Tamer", "Beast Tamer", "RI_Empire_Hero2_MoreDogs_C"),
                ],
            ),
            (
                "GALAVAX (T3)",
                [
                    ("Burning Fireball", "Burning Fireball", "RI_Empire_Hero3_ImprovedFireball_C"),
                    ("Fast Fireball", "Fast Fireball", "RI_Empire_Hero3_FastFireball_C"),
                ],
            ),
            (
                "INQUIS. (T3)",
                [
                    ("Wake of Fire", "Wake of Fire", "RI_Legion_MP_Inquisitress_ChargeFire_C"),
                    ("One Life", "One Life For Another", "RI_Empire_Hero1_OneLifeForAnother_C"),
                ],
            ),
            (
                "STORM BRINGER",
                [
                    ("Energy Siphon", "Energy Siphon", "RI_Legion_MP_Stormbringer_EnergyUpgrade_C"),
                    ("Siege Tempest", "Siege Tempest", "RI_Legion_MP_Stormbringer_BuildingUpgrade_C"),
                ],
            ),
            (
                "THRALL (T3)",
                [("Perf. Enhancers", "Performance Enhancers", "RI_Thrall_T2Speed_C")],
            ),
            (
                "STEELSWORN (T3)",
                [("Perf. Enhancers", "Performance Enhancers", "RI_AThrall_T2Speed_C")],
            ),
        ],
    },
    "Xol": {
        1: [],
        2: [],
        3: [
            (
                "WORLD FORGE — RANK 1",
                [
                    ("Damage", "Damage", "RI_Xol_Army_Damage_C"),
                    ("Weapon Range", "Weapon Range", "RI_Xol_Army_WeaponRange_C"),
                    ("Vitals", "Vitals", "RI_Xol_Army_Vitals_C"),
                    ("Cooldown Red.", "Cooldown reduction", "RI_Xol_Army_CDR_C"),
                    ("Casting Range", "Casting Range", "RI_Xol_Army_CastRange_C"),
                ],
            ),
            (
                "WORLD FORGE — RANK 2 (VIA T6 TALENT)",
                [
                    ("Damage II", "Damage", "RI_Xol_Army_Damage_T2_C"),
                    ("Range II", "Weapon Range", "RI_Xol_Army_WeaponRange_T2_C"),
                    ("Vitals II", "Vitals", "RI_Xol_Army_Vitals_T2_C"),
                    ("CDR II", "Cooldown reduction", "RI_Xol_Army_CDR_T2_C"),
                    ("Cast Range II", "Casting Range", "RI_Xol_Army_CastRange_T2_C"),
                ],
            ),
        ],
    },
}


# ---------------------------------------------------------------------------
# DuckDB queries (strictly anonymous stats_api Parquet views only)
# ---------------------------------------------------------------------------
def query_duckdb_tables():
    """Return (chart_side_rows, chart_unit_rows, syn_rows), or None if Parquet views are unavailable."""
    if not PARQUET_DIR.is_dir():
        return None

    if str(STATS_API_DIR) not in sys.path:
        sys.path.insert(0, str(STATS_API_DIR))
    try:
        import db as stats_db  # type: ignore
    except Exception:
        return None

    con = stats_db.connect(memory_limit="1500MB", threads=4)
    try:
        views = set(stats_db.list_views(con).get("curated", []))
        if "v_pvp_1v1" not in views or "v_match_chart_units_clean" not in views:
            return None

        # Materialize v_pvp_1v1 once in memory so clean_m and self-join don't rescan Parquet 3x.
        con.execute(
            """
            CREATE TEMP TABLE tmp_pvp_raw AS
            SELECT
                match_key,
                player_key,
                played_on,
                faction,
                subfaction,
                won,
                (tier_bucket != 'Unranked') AS is_t500,
                (best_rank IS NOT NULL AND best_rank <= 50) AS is_t100
            FROM v_pvp_1v1
            """
        )

        con.execute(
            """
            CREATE TEMP TABLE tmp_pvp_sides AS
            WITH clean_m AS (
                SELECT match_key
                FROM tmp_pvp_raw
                GROUP BY 1
                HAVING COUNT(*) = 2 AND COUNT(DISTINCT player_key) = 2
            )
            SELECT
                a.match_key,
                a.player_key,
                a.played_on,
                a.faction,
                b.faction AS opp_faction,
                a.subfaction AS merc,
                b.subfaction AS opp_merc,
                a.won,
                a.is_t500,
                a.is_t100
            FROM clean_m cm
            JOIN tmp_pvp_raw a ON cm.match_key = a.match_key
            JOIN tmp_pvp_raw b ON a.match_key = b.match_key AND a.player_key != b.player_key
            WHERE a.faction IN ('Grell', 'Legion', 'Protectorate', 'Xol')
              AND b.faction IN ('Grell', 'Legion', 'Protectorate', 'Xol')
            """
        )

        # 1. Synergy matrix counts across 5 tracked mercs
        syn_rows = con.execute(
            """
            SELECT
                CASE WHEN played_on >= DATE '2026-11-03' THEN 'nov'
                     WHEN played_on >= DATE '2026-10-03' THEN 's1_oct'
                     ELSE 'pre' END AS pbin,
                is_t500,
                is_t100,
                faction,
                opp_faction,
                merc,
                (merc = opp_merc) AS same_merc,
                COUNT(*) AS games,
                SUM(CASE WHEN won THEN 1 ELSE 0 END) AS wins
            FROM tmp_pvp_sides
            WHERE merc IN ('Arandi', 'Endari', 'Free Corsairs', 'Marran', 'Valkaru')
            GROUP BY 1, 2, 3, 4, 5, 6, 7
            """
        ).fetchall()

        # Scan v_match_chart_units_clean once, pre-filtered to clean 1v1 sides
        con.execute(
            """
            CREATE TEMP TABLE tmp_chart_u AS
            SELECT
                u.match_key,
                u.player_key,
                COALESCE(u.canonical_name, u.raw_unit) AS uname,
                (u.created >= 1) AS is_built
            FROM v_match_chart_units_clean u
            SEMI JOIN tmp_pvp_sides s
              ON u.match_key = s.match_key AND u.player_key = s.player_key
            """
        )

        # 2. Chart side denominators
        chart_side_rows = con.execute(
            """
            WITH cs AS (
                SELECT DISTINCT match_key, player_key FROM tmp_chart_u
            )
            SELECT
                CASE WHEN s.played_on >= DATE '2026-11-03' THEN 'nov'
                     WHEN s.played_on >= DATE '2026-10-15' THEN 's1_oct'
                     ELSE 'pre' END AS pbin,
                s.is_t500,
                s.is_t100,
                s.faction,
                s.opp_faction,
                s.merc,
                COUNT(*) AS sides
            FROM tmp_pvp_sides s
            JOIN cs ON s.match_key = cs.match_key AND s.player_key = cs.player_key
            GROUP BY 1, 2, 3, 4, 5, 6
            """
        ).fetchall()

        # 3. Chart unit built counts (created >= 1)
        chart_unit_rows = con.execute(
            """
            WITH built_u AS (
                SELECT DISTINCT match_key, player_key, uname
                FROM tmp_chart_u
                WHERE is_built
            )
            SELECT
                CASE WHEN s.played_on >= DATE '2026-11-03' THEN 'nov'
                     WHEN s.played_on >= DATE '2026-10-15' THEN 's1_oct'
                     ELSE 'pre' END AS pbin,
                s.is_t500,
                s.is_t100,
                s.faction,
                s.opp_faction,
                s.merc,
                u.uname,
                COUNT(*) AS built
            FROM tmp_pvp_sides s
            JOIN built_u u
              ON s.match_key = u.match_key AND s.player_key = u.player_key
            GROUP BY 1, 2, 3, 4, 5, 6, 7
            """
        ).fetchall()

        return chart_side_rows, chart_unit_rows, syn_rows
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Incremental 1v1 replay scanner (mtime/size cached; hashed local identifiers)
# ---------------------------------------------------------------------------
def _tok(val: str | None) -> str:
    """Short non-reversible hash for matching local replay sides to local ladder tiers."""
    if not val:
        return ""
    return hashlib.blake2b(val.encode("utf-8"), digest_size=8).hexdigest()


def _parse_one_replay(args: tuple[str, str]) -> tuple[str, dict | None]:
    gid, fp_str = args
    meta = None
    p_res: dict[str, set[str]] = defaultdict(set)
    p_cls: dict[str, set[str]] = defaultdict(set)
    try:
        with gzip.open(fp_str, "rt", encoding="utf-8") as fh:
            for line in fh:
                if '"ev": "meta"' in line or '"ev":"meta"' in line:
                    meta = json.loads(line)
                    s = meta.get("summary") or {}
                    if (meta.get("length") or 0) < 180 or s.get("AI") or s.get("MMO") or s.get("CU"):
                        return gid, {"skip": True}
                    humans = [p for p in (s.get("P") or []) if p.get("AI") == 0 and p.get("F") in F_MAP]
                    if len(humans) != 2:
                        return gid, {"skip": True}
                elif '"ev": "research"' in line or '"ev":"research"' in line:
                    obj = json.loads(line)
                    if obj.get("state") == "done" and obj.get("item"):
                        p_res[obj.get("player")].add(obj["item"])
                elif '"ev": "spawn"' in line or '"ev":"spawn"' in line:
                    if "Troop_" in line or "Hero" in line or "Strider" in line:
                        obj = json.loads(line)
                        if obj.get("cls") and obj.get("player"):
                            p_cls[obj["player"]].add(obj["cls"])
                elif '"ev": "produce"' in line or '"ev":"produce"' in line:
                    obj = json.loads(line)
                    if obj.get("item") and obj.get("player") and obj.get("state") in ("done", "end", "completed", None):
                        p_cls[obj["player"]].add(obj["item"])
    except Exception:
        return gid, None

    if not meta:
        return gid, {"skip": True}

    humans = [p for p in (meta["summary"].get("P") or []) if p.get("AI") == 0 and p.get("F") in F_MAP]
    fallback_day = str(meta.get("played") or meta.get("date") or "2026-10-15")[:10]
    sides = []
    for p in humans:
        pname = p.get("N")
        sides.append(
            {
                "f": int(p["F"]),
                "mf": int(p["MF"]) if p.get("MF") is not None else None,
                "sh": _tok(str(p.get("S") or "")),
                "nh": _tok(pname or ""),
                "w": bool(p["W"]) if "W" in p else None,
                "hr": sorted({str(h).lower() for h in (p.get("HR") or [])}),
                "res": sorted({str(r).lower() for r in p_res.get(pname, set())}),
                "cls": sorted(p_cls.get(pname, set())),
            }
        )
    return gid, {"skip": False, "day": fallback_day, "sides": sides}


def load_replay_sides() -> tuple[list[dict], dict[str, int]]:
    """Load 1v1 replay side records using incremental mtime/size cache + local ladder lookup."""
    t500_h: set[str] = set()
    t100_h: set[str] = set()
    game_meta: dict[str, dict] = {}

    if MATCHES_DB.is_file():
        mcon = sqlite3.connect(f"file:{MATCHES_DB}?mode=ro", uri=True, timeout=30)
        try:
            for tbl in ("ladder", "live_ladder"):
                for (pid,) in mcon.execute(f"SELECT DISTINCT pid FROM {tbl} WHERE pos <= 500"):
                    t500_h.add(_tok(str(pid)))
            for tbl in ("ladder", "live_ladder", "ladder_daily"):
                for (pid,) in mcon.execute(f"SELECT DISTINCT pid FROM {tbl} WHERE pos <= 100"):
                    t100_h.add(_tok(str(pid)))
            for gid, played, p1, p2, n1, n2, p1_won in mcon.execute(
                "SELECT gid, played, p1, p2, p1_name, p2_name, p1_won FROM games"
            ):
                game_meta[str(gid)] = {
                    "played": str(played)[:10],
                    "p1_h": _tok(str(p1)),
                    "p2_h": _tok(str(p2)),
                    "p1_nh": _tok(n1 or ""),
                    "p2_nh": _tok(n2 or ""),
                    "p1_won": bool(p1_won),
                }
        finally:
            mcon.close()

    cache_files: dict[str, dict] = {}
    if CACHE_PATH.is_file():
        try:
            cj = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if cj.get("v") == CACHE_VERSION and isinstance(cj.get("files"), dict):
                cache_files = cj["files"]
        except Exception:
            cache_files = {}

    ev_files = sorted(REPLAY_DIR.glob("*.jsonl.gz")) if REPLAY_DIR.is_dir() else []
    valid_gids: set[str] = set()
    todo: list[tuple[str, str, list[int]]] = []
    hits = 0

    for fp in ev_files:
        gid = fp.name.split(".")[0]
        valid_gids.add(gid)
        st = fp.stat()
        sig = [st.st_size, int(st.st_mtime)]
        prev = cache_files.get(gid)
        if prev and prev.get("sig") == sig:
            hits += 1
            continue
        todo.append((gid, str(fp), sig))

    dirty = False
    if todo:
        sig_by_gid = {g: s for g, _, s in todo}
        work_args = [(g, p) for g, p, _ in todo]
        if len(work_args) >= 40:
            workers = min(6, max(1, (os.cpu_count() or 4) - 2))
            with ProcessPoolExecutor(max_workers=workers) as ex:
                results = list(ex.map(_parse_one_replay, work_args, chunksize=8))
        else:
            results = [_parse_one_replay(a) for a in work_args]
        for gid, rec in results:
            if rec is not None:
                cache_files[gid] = {"sig": sig_by_gid[gid], **rec}
                dirty = True

    pruned_count = len(cache_files) - sum(1 for g in cache_files if g in valid_gids)
    if pruned_count > 0:
        cache_files = {g: v for g, v in cache_files.items() if g in valid_gids}
        dirty = True

    if dirty:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_PATH.with_name(CACHE_PATH.name + ".tmp")
        tmp.write_text(
            json.dumps({"v": CACHE_VERSION, "files": cache_files}, separators=(",", ":"), ensure_ascii=False),
            encoding="utf-8",
            newline="\n",
        )
        tmp.replace(CACHE_PATH)

    rep_sides: list[dict] = []
    for gid in sorted(valid_gids):
        rec = cache_files.get(gid)
        if not rec or rec.get("skip"):
            continue
        sides = rec.get("sides") or []
        if len(sides) != 2:
            continue
        gm = game_meta.get(gid)
        played_day = gm["played"] if gm else rec.get("day", "2026-10-15")
        for idx, p in enumerate(sides):
            opp = sides[1 - idx]
            sh = p["sh"]
            nh = p["nh"]
            won = p["w"]
            if gm:
                if nh and nh == gm["p1_nh"]:
                    won = gm["p1_won"]
                    if not sh:
                        sh = gm["p1_h"]
                elif nh and nh == gm["p2_nh"]:
                    won = not gm["p1_won"]
                    if not sh:
                        sh = gm["p2_h"]
            rep_sides.append(
                {
                    "day": played_day,
                    "fac": F_MAP[p["f"]],
                    "opp": F_MAP[opp["f"]],
                    "merc": MF_MAP.get(p["mf"], "Unknown"),
                    "opp_merc": MF_MAP.get(opp["mf"], "Unknown"),
                    "won": won,
                    "t500": sh in t500_h,
                    "t100": sh in t100_h,
                    "hr": p["hr"],
                    "res": set(p["res"]),
                    "cls": set(p["cls"]),
                }
            )

    stats = {"total_files": len(ev_files), "cache_hits": hits, "parsed": len(todo), "sides": len(rep_sides)}
    return rep_sides, stats


# ---------------------------------------------------------------------------
# Slice assembly & export
# ---------------------------------------------------------------------------
def _patch_ok(pbin: str, pkey: str) -> bool:
    if pkey == "all":
        return True
    if pkey == "s1":
        return pbin in ("nov", "s1_oct")
    if pkey == "nov":
        return pbin == "nov"
    return False


def _elo_ok(is_t500: bool, is_t100: bool, ekey: str) -> bool:
    if ekey == "all":
        return True
    if ekey == "top500":
        return bool(is_t500)
    if ekey == "top100":
        return bool(is_t100)
    return False


def _pct10(n: int, d: int) -> int:
    if d <= 0:
        return -1
    return int(round(1000.0 * min(n, d) / d))


def _logit(p: float) -> float:
    p = max(0.005, min(0.995, p))
    return math.log(p / (1.0 - p))


def _inv_logit(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def build_slices(chart_side_rows, chart_unit_rows, syn_rows, rep_sides) -> dict[str, dict]:
    main_u_order = [
        (r, t, lbl, src_id, src)
        for r in RACES
        for t in (1, 2, 3)
        for (lbl, src_id, src) in MAIN_UNITS[r][t]
    ]
    main_t_order = [
        (r, t, tag, short, full, [ri.lower() for ri in ris])
        for r in RACES
        for t in (1, 2, 3)
        for (tag, short, full, ris) in MAIN_TALENTS[r][t]
    ]
    merc_h_order = [(m, hname, hkey, hpref.lower()) for (m, hname, hkey, hpref) in MERC_HEROES]
    merc_u_order = [
        (m, t, short, src_id, src)
        for m in MERCS_6
        for t in (1, 2, 3)
        for (short, src_id, src) in MERC_UNITS[m][t]
    ]
    merc_t_order = [
        (m, t, tag, short, full, [ri.lower() for ri in ris])
        for m in MERCS_6
        for t in (1, 2, 3)
        for (tag, short, full, ris) in [MERC_TALENTS[m][t]]
    ]
    upg_order = [
        (r, t, glbl, short, lookup, ri.lower())
        for r in RACES
        for t in (1, 2, 3)
        for (glbl, items) in UPG_GROUPS[r][t]
        for (short, lookup, ri) in items
    ]

    mercs_5_set = set(MERCS_5)
    mercs_6_set = set(MERCS_6)

    # Pre-aggregate replay sides once by (pbin, t500, t100, opp) so building all 25 slices is instant.
    rep_buckets: dict[tuple[str, bool, bool, str], dict] = {}
    for s in rep_sides:
        day = s["day"]
        pbin = "nov" if day >= "2026-11-03" else ("s1_oct" if day >= "2026-10-03" else "pre")
        bkey = (pbin, bool(s["t500"]), bool(s["t100"]), s["opp"])
        b = rep_buckets.get(bkey)
        if b is None:
            b = {
                "fac_sides": Counter(),
                "merc_sides": Counter(),
                "fac_cls": defaultdict(Counter),
                "merc_cls": defaultdict(Counter),
                "fac_res": defaultdict(Counter),
                "merc_res": defaultdict(Counter),
                "merc_hr": defaultdict(Counter),
                "ck_g": Counter(),
                "ck_w": Counter(),
                "all_g": Counter(),
                "all_w": Counter(),
            }
            rep_buckets[bkey] = b
        fac, merc = s["fac"], s["merc"]
        b["fac_sides"][fac] += 1
        in_m6 = merc in mercs_6_set
        if in_m6:
            b["merc_sides"][merc] += 1
        for c in s["cls"]:
            b["fac_cls"][fac][c] += 1
            if in_m6:
                b["merc_cls"][merc][c] += 1
        for ri in s["res"]:
            b["fac_res"][fac][ri] += 1
            if in_m6:
                b["merc_res"][merc][ri] += 1
        if in_m6:
            for h in s["hr"]:
                b["merc_hr"][merc][h] += 1
        if s["won"] is not None:
            wi = int(s["won"])
            b["all_g"][fac] += 1
            b["all_w"][fac] += wi
            if merc == "Cha'Kru":
                b["ck_g"][fac] += 1
                b["ck_w"][fac] += wi

    def _one_slice(pkey: str, ekey: str, vs_key: str) -> dict:
        # 1. DuckDB chart side denominators + unit built counts
        d_fac_sides: Counter[str] = Counter()
        d_merc_sides: Counter[str] = Counter()
        for pbin, t5, t1, fac, opp, merc, n in chart_side_rows:
            if not _patch_ok(pbin, pkey) or not _elo_ok(t5, t1, ekey):
                continue
            if vs_key != "all" and opp != vs_key:
                continue
            ni = int(n)
            d_fac_sides[fac] += ni
            if merc in mercs_5_set:
                d_merc_sides[merc] += ni

        d_fac_u: dict[str, Counter[str]] = defaultdict(Counter)
        d_merc_u: dict[str, Counter[str]] = defaultdict(Counter)
        for pbin, t5, t1, fac, opp, merc, uname, built in chart_unit_rows:
            if not _patch_ok(pbin, pkey) or not _elo_ok(t5, t1, ekey):
                continue
            if vs_key != "all" and opp != vs_key:
                continue
            bi = int(built)
            d_fac_u[fac][uname] += bi
            if merc in mercs_5_set:
                d_merc_u[merc][uname] += bi

        # 2. Replay denominators + research/unit/hero/Cha'Kru counts (from pre-bucketed counters)
        r_fac_sides: Counter[str] = Counter()
        r_merc_sides: Counter[str] = Counter()
        r_fac_cls: dict[str, Counter[str]] = defaultdict(Counter)
        r_merc_cls: dict[str, Counter[str]] = defaultdict(Counter)
        r_fac_res: dict[str, Counter[str]] = defaultdict(Counter)
        r_merc_res: dict[str, Counter[str]] = defaultdict(Counter)
        r_merc_hr: dict[str, Counter[str]] = defaultdict(Counter)
        ck_fac_g: Counter[str] = Counter()
        ck_fac_w: Counter[str] = Counter()
        rep_all_fac_g: Counter[str] = Counter()
        rep_all_fac_w: Counter[str] = Counter()

        for (pbin, t5, t1, opp), b in rep_buckets.items():
            if not _patch_ok(pbin, pkey) or not _elo_ok(t5, t1, ekey):
                continue
            if vs_key != "all" and opp != vs_key:
                continue
            r_fac_sides.update(b["fac_sides"])
            r_merc_sides.update(b["merc_sides"])
            for k, cnt in b["fac_cls"].items():
                r_fac_cls[k].update(cnt)
            for k, cnt in b["merc_cls"].items():
                r_merc_cls[k].update(cnt)
            for k, cnt in b["fac_res"].items():
                r_fac_res[k].update(cnt)
            for k, cnt in b["merc_res"].items():
                r_merc_res[k].update(cnt)
            for k, cnt in b["merc_hr"].items():
                r_merc_hr[k].update(cnt)
            ck_fac_g.update(b["ck_g"])
            ck_fac_w.update(b["ck_w"])
            rep_all_fac_g.update(b["all_g"])
            rep_all_fac_w.update(b["all_w"])

        mu_arr = [
            _pct10(d_fac_u[r][src_id], d_fac_sides[r])
            if src == "chart"
            else _pct10(r_fac_cls[r][src_id], r_fac_sides[r])
            for (r, _t, _lbl, src_id, src) in main_u_order
        ]
        mt_arr = [
            _pct10(sum(r_fac_res[r][ri] for ri in ris), r_fac_sides[r])
            for (r, _t, _tag, _short, _full, ris) in main_t_order
        ]
        mh_arr = [
            _pct10(sum(v for k, v in r_merc_hr[m].items() if hp in k), r_merc_sides[m])
            for (m, _hname, _hkey, hp) in merc_h_order
        ]
        mcu_arr = [
            _pct10(d_merc_u[m][src_id], d_merc_sides[m])
            if src == "chart"
            else _pct10(r_merc_cls[m][src_id], r_merc_sides[m])
            for (m, _t, _short, src_id, src) in merc_u_order
        ]
        mct_arr = [
            _pct10(sum(r_merc_res[m][ri] for ri in ris), r_merc_sides[m])
            for (m, _t, _tag, _short, _full, ris) in merc_t_order
        ]
        upg_arr = [
            _pct10(r_fac_res[r][ri], r_fac_sides[r])
            for (r, _t, _glbl, _short, _lookup, ri) in upg_order
        ]

        # 3. Merc x Race Synergy grid (5 DuckDB mercs + Cha'Kru from replays)
        cell_g: dict[tuple[str, str], int] = defaultdict(int)
        cell_w: dict[tuple[str, str], int] = defaultdict(int)
        for pbin, t5, t1, fac, opp, merc, _same_merc, g, w in syn_rows:
            if not _patch_ok(pbin, pkey) or not _elo_ok(t5, t1, ekey):
                continue
            if vs_key != "all" and opp != vs_key:
                continue
            cell_g[(fac, merc)] += int(g)
            cell_w[(fac, merc)] += int(w)

        syn_grid = []
        for r in RACES:
            row = []
            for m in MERCS_6:
                if m == "Cha'Kru":
                    row.append([int(ck_fac_g[r]), int(ck_fac_w[r])])
                else:
                    row.append([int(cell_g[(r, m)]), int(cell_w[(r, m)])])
            syn_grid.append(row)

        ck_base = [[int(rep_all_fac_g[r]), int(rep_all_fac_w[r])] for r in RACES]

        return {
            "df": [int(d_fac_sides[r]) for r in RACES],
            "rf": [int(r_fac_sides[r]) for r in RACES],
            "dm": [int(d_merc_sides[m]) for m in MERCS_5],
            "rm": [int(r_merc_sides[m]) for m in MERCS_6],
            "mu": mu_arr,
            "mt": mt_arr,
            "mh": mh_arr,
            "mcu": mcu_arr,
            "mct": mct_arr,
            "u": upg_arr,
            "syn": syn_grid,
            "ckb": ck_base,
        }

    # Exact 25 production slices:
    # - 9 (s1|nov|all x all|top500|top100) for vs='all'
    # - 12 (s1 x all|top500|top100 x 4 matchups)
    # - 4 (all x all x 4 matchups)
    slices: dict[str, dict] = {}
    for pkey in ("s1", "nov", "all"):
        for ekey in ("all", "top500", "top100"):
            for vs_key in ("all", "Grell", "Protectorate", "Legion", "Xol"):
                if vs_key == "all" or pkey == "s1" or (pkey == "all" and ekey == "all"):
                    slices[f"{pkey}|{ekey}|{vs_key}"] = _one_slice(pkey, ekey, vs_key)
    return slices


def _verify_clean_text(text: str) -> None:
    bad = BANNED.search(text)
    if bad:
        raise SystemExit(f"adoption.json: banned token found: {bad.group(0)!r}")
    for what, rx in BAD_CHECKS:
        m = rx.search(text)
        if m:
            raise SystemExit(f"adoption.json: refused, holds a {what}: {m.group(0)!r}")


def _synergy_lift(sl: dict, r_idx: int, m_idx: int) -> tuple[float, float, int]:
    """Compute (actual_wr_pct, lift_pp, games) for a DuckDB merc cell (m_idx in {0,1,2,3,5})."""
    syn = sl["syn"]
    duck_idx = (0, 1, 2, 3, 5)
    tot_g = sum(syn[r][m][0] for r in range(4) for m in duck_idx)
    tot_w = sum(syn[r][m][1] for r in range(4) for m in duck_idx)
    fg = sum(syn[r_idx][m][0] for m in duck_idx)
    fw = sum(syn[r_idx][m][1] for m in duck_idx)
    mg = sum(syn[r][m_idx][0] for r in range(4))
    mw = sum(syn[r][m_idx][1] for r in range(4))
    g, w = syn[r_idx][m_idx]
    if g <= 0 or tot_g <= 0 or fg <= 0 or mg <= 0:
        return 0.0, 0.0, g
    wr = 100.0 * w / g
    exp_wr = 100.0 * _inv_logit(_logit(fw / fg) + _logit(mw / mg) - _logit(tot_w / tot_g))
    return wr, wr - exp_wr, g


def main() -> int:
    t0 = time.monotonic()

    duck_res = query_duckdb_tables()
    if duck_res is None:
        print("build_adoption: stats_api/parquet or required DuckDB views unavailable; keeping existing adoption.json")
        return 0
    chart_side_rows, chart_unit_rows, syn_rows = duck_res

    rep_sides, rep_stats = load_replay_sides()
    slices = build_slices(chart_side_rows, chart_unit_rows, syn_rows, rep_sides)

    payload = {
        "v": 1,
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "patches": [
            ["s1", "Season 1", "Oct 2026 \u2013 Present"],
            ["nov", "Nov\u2013Dec Patch", "Nov 3 \u2013 Present"],
            ["all", "All-Time", "Jun \u2013 Dec 2026"],
        ],
        "elos": [
            ["all", "All Ladder"],
            ["top500", "Top 500"],
            ["top100", "Top 100"],
        ],
        "races": RACES,
        "mercs": MERCS_6,
        "slices": slices,
    }

    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    _verify_clean_text(text)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_name(OUT_PATH.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(OUT_PATH)

    # Strict public leak firewall if assert_clean.py is present (in-process for speed)
    assert_clean_py = STATS_API_DIR / "assert_clean.py"
    if assert_clean_py.is_file():
        if str(STATS_API_DIR) not in sys.path:
            sys.path.insert(0, str(STATS_API_DIR))
        try:
            import assert_clean as _ac  # type: ignore
            if _ac.main(["--strict-public", str(OUT_PATH)]) != 0:
                raise SystemExit(f"assert_clean failed on {OUT_PATH}")
        except ImportError:
            r = subprocess.run(
                [sys.executable, "-I", str(assert_clean_py), "--strict-public", str(OUT_PATH)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )
            if r.returncode != 0:
                raise SystemExit(f"assert_clean failed on {OUT_PATH}: {r.stdout} {r.stderr}")

    raw_bytes = len(text.encode("utf-8"))
    gz_bytes = len(gzip.compress(text.encode("utf-8"), compresslevel=9))
    elapsed = time.monotonic() - t0

    s1 = slices["s1|all|all"]
    pe_wr, pe_lift, pe_n = _synergy_lift(s1, 1, 5)
    gc_wr, gc_lift, gc_n = _synergy_lift(s1, 0, 0)

    print(
        f"adoption.json written: {len(slices)} slices, {raw_bytes:,} B ({raw_bytes / 1024:.1f} KB) raw / "
        f"{gz_bytes:,} B ({gz_bytes / 1024:.1f} KB) gzip | "
        f"replays: {rep_stats['sides']} sides ({rep_stats['cache_hits']} cached, {rep_stats['parsed']} parsed) | "
        f"{elapsed:.2f}s"
    )
    print(
        f"  s1|all|all: Prot+Endari {pe_wr:.1f}% ({pe_lift:+.1f}pp, n={pe_n}) | "
        f"Grell+Corsairs {gc_wr:.1f}% ({gc_lift:+.1f}pp, n={gc_n}) | "
        f"Stinger {s1['mu'][0]/10:.1f}% | Hauler {s1['mu'][17]/10:.1f}% | "
        f"Tow Bot {s1['mcu'][8]/10:.1f}% | Chronowarper {s1['mcu'][14]/10:.1f}%"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
