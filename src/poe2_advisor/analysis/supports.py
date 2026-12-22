"""Support gem analysis: removals that help, additions and swaps ranked by combined DPS."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import AppConfig, max_tier
from ..engine.client import EngineTimeout
from ..models import Gem, SkillGroup, SupportOption

MAX_SUPPORTS = 5
CONFLICT_PCT = 0.5
MIN_GAIN = 1.005
MAX_PLAIN = 8
MAX_LINEAGE = 3


class Blacklist:
    """Gem ids whose evaluation hung the engine; persisted as a JSON list."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._ids: set[str] = set()
        if self.path.is_file():
            try:
                self._ids = {str(i) for i in json.loads(self.path.read_text(encoding="utf-8"))}
            except (ValueError, OSError):
                self._ids = set()

    def contains(self, gem_id: str) -> bool:
        return gem_id in self._ids

    def add(self, gem_id: str) -> None:
        self._ids.add(gem_id)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(sorted(self._ids)), encoding="utf-8")


def _pct(before: float, after: float) -> float | None:
    return None if before == 0 else (after - before) / before * 100


def _has_free_slot(group: SkillGroup) -> bool:
    used = sum(1 for g in group.gems if g.is_support)
    limit = group.support_slots if group.support_slots is not None else MAX_SUPPORTS
    return used < limit


def _move_from(engine: Any, other_groups: list[SkillGroup], family: str | None
               ) -> tuple[str | None, float | None]:
    if not family:
        return None, None
    for group in other_groups:
        for pos, gem in enumerate(group.gems, 1):
            if gem.is_support and gem.family == family:
                base = float(engine.request("group_dps", group=group.index))
                after = float(engine.request("support_remove", group=group.index,
                                             gem_index=pos)["combined_dps"])
                return group.label, (None if base == 0 else (base - after) / base * 100)
    return None, None


def analyze_supports(engine: Any, groups: list[SkillGroup], main_index: int, level: int,
                     config: AppConfig, blacklist: Blacklist) -> list[SupportOption]:
    main = next(g for g in groups if g.index == main_index)
    others = [g for g in groups if g.index != main_index]
    before = float(engine.request("group_dps", group=main.index))
    supports: list[tuple[int, Gem]] = [(p, g) for p, g in enumerate(main.gems, 1) if g.is_support]

    options: list[SupportOption] = []
    removal_after: dict[int, float] = {}
    for pos, gem in supports:
        after = float(engine.request("support_remove", group=main.index,
                                     gem_index=pos)["combined_dps"])
        removal_after[pos] = after
        pct = _pct(before, after)
        if pct is not None and pct > CONFLICT_PCT:
            options.append(SupportOption("remove", gem.name, gem.gem_id, gem.tier, None, before,
                                         after, pct, None, None, True, False))

    cheapest = max(supports, key=lambda s: removal_after[s[0]], default=None)
    free = _has_free_slot(main)
    tier = max_tier(config.support_tier_by_level, level)
    candidates = engine.request("support_candidates", group=main.index, max_tier=tier)

    found: list[SupportOption] = []
    for cand in candidates:
        gem_id = cand["gem_id"]
        if blacklist.contains(gem_id):
            continue
        family = cand.get("family")
        same = next(((p, g) for p, g in supports if family and g.family == family), None)
        if same is not None:
            target: tuple[int, Gem] | None = same
        elif free or cheapest is None:
            target = None
        else:
            target = cheapest
        try:
            stats = engine.request("support_add", group=main.index, gem_id=gem_id,
                                   replace_index=target[0] if target else None)
        except EngineTimeout:
            blacklist.add(gem_id)
            continue
        after = float(stats["combined_dps"])
        if not after > before * MIN_GAIN:
            continue
        move_from, loss = _move_from(engine, others, family)
        found.append(SupportOption(
            "swap" if target else "add", cand["name"], gem_id, cand.get("tier"),
            target[1].name if target else None, before, after, _pct(before, after),
            move_from, loss, False, bool(cand.get("lineage"))))

    found.sort(key=lambda o: o.dps_after, reverse=True)
    plain = [o for o in found if not o.lineage][:MAX_PLAIN]
    lineage = [o for o in found if o.lineage][:MAX_LINEAGE]
    result = options + plain + lineage
    result.sort(key=lambda o: o.dps_after, reverse=True)
    return result
