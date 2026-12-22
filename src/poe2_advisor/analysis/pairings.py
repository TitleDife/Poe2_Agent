"""Skill pairing analysis: which enemy conditions raise DPS, and which skills can cause them."""
from __future__ import annotations

import logging
from typing import Any

from ..config import AppConfig, max_tier
from ..engine.client import EngineTimeout
from ..models import PairingOption, SkillGroup, Stats

log = logging.getLogger(__name__)

MIN_GAIN_PCT = 1.0
TOP_CONDITIONS = 4
MAX_CANDIDATES = 5
OWNED_PREFIX = "(มีแล้ว) "
ANY_TIER = 99  # owned gems may exceed the obtainable tier; look them up regardless

# (config variable, Thai label, gem tags that can cause the condition)
CONDITIONS: list[tuple[str, str, list[str]]] = [
    ("conditionEnemyShocked", "ศัตรูติด Shock", ["lightning"]),
    ("conditionEnemyElectrocuted", "ศัตรูติด Electrocute", ["lightning"]),
    ("conditionEnemyChilled", "ศัตรูติด Chill", ["cold"]),
    ("conditionEnemyFrozen", "ศัตรูติด Freeze", ["cold"]),
    ("conditionEnemyIgnited", "ศัตรูติด Ignite", ["fire"]),
    ("conditionEnemyPoisoned", "ศัตรูติด Poison", ["chaos"]),
    ("conditionEnemyBleeding", "ศัตรูติด Bleed", ["physical"]),
    ("conditionEnemyArmourBroken", "เกราะศัตรูแตก", ["physical"]),
    ("conditionEnemyDazed", "ศัตรูติด Daze", ["physical"]),
    ("conditionEnemyPinned", "ศัตรูติด Pin", ["physical"]),
    ("conditionEnemyCursed", "ศัตรูโดน Curse", ["curse"]),
    ("conditionEnemyBlinded", "ศัตรูติด Blind", []),
]


def _measure_once(engine: Any, var: str) -> Stats:
    try:
        return Stats(**engine.request("set_condition", var=var, value=True))
    finally:
        engine.request("set_condition", var=var, value=False)


def _measure(engine: Any, var: str) -> Stats:
    """DPS with the condition on; the condition is always switched off again. Other
    threads (tree node evaluations) never see the engine with the condition on.

    A timeout (the game competing for the CPU; the client restarts the worker) is
    retried once, whole on/off pair; a second one propagates."""
    with engine.exclusive():
        try:
            return _measure_once(engine, var)
        except EngineTimeout:
            log.warning("pairing %s timed out; retrying once", var)
            return _measure_once(engine, var)


def _candidates(tags: list[str], owned: dict[str, set[str]], obtainable: list[dict]) -> list[str]:
    """Owned skills with a matching tag first, then obtainable gems, at most MAX_CANDIDATES."""
    if not tags:
        return []
    wanted = set(tags)
    names = [OWNED_PREFIX + name for name, gem_tags in owned.items() if wanted & gem_tags]
    for gem in sorted(obtainable, key=lambda g: (-g["tier"], g["name"])):
        if gem["name"] not in owned and wanted & set(gem["tags"]):
            names.append(gem["name"])
    return names[:MAX_CANDIDATES]


def analyze_pairings(engine: Any, base: Stats, owned: list[SkillGroup], level: int,
                     config: AppConfig) -> list[PairingOption]:
    if base.combined_dps <= 0:
        return []
    gains = []
    for var, label, tags in CONDITIONS:
        after = _measure(engine, var)
        pct = (after.combined_dps - base.combined_dps) / base.combined_dps * 100
        if pct > MIN_GAIN_PCT:
            gains.append((pct, label, tags))
    gains.sort(key=lambda g: g[0], reverse=True)
    if not gains:
        return []

    # One lookup with no tier cap: owned gems may be above the obtainable tier.
    all_gems = engine.request("skill_gems", max_tier=ANY_TIER)
    by_id = {g["gem_id"]: g for g in all_gems}
    owned_tags: dict[str, set[str]] = {}
    for group in owned:
        for gem in group.gems:
            if not gem.is_support and gem.gem_id in by_id:
                owned_tags.setdefault(gem.name, set(by_id[gem.gem_id]["tags"]))
    cap = max_tier(config.skill_tier_by_level, level)
    obtainable = [g for g in all_gems if g["tier"] <= cap]

    return [PairingOption(label, pct, _candidates(tags, owned_tags, obtainable), True)
            for pct, label, tags in gains[:TOP_CONDITIONS]]
