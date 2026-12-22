"""Support gem analysis: removals that help, additions and swaps ranked by combined DPS."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from ..config import AppConfig, max_tier
from ..engine.client import EngineError, EngineTimeout
from ..models import Gem, SkillGroup, SupportOption

log = logging.getLogger(__name__)

MAX_SUPPORTS = 5
CONFLICT_PCT = 0.5
MIN_GAIN = 1.005
MAX_PLAIN = 8
MAX_LINEAGE = 3
HANGS_TO_SKIP = 2  # timeouts for one gem, on one PoB2 version, before it is skipped


class Blacklist:
    """Support gems whose evaluation hung the engine, per PoB2 version.

    Stored as {"<pob_version>": {"<gem_id>": timeouts}}. A gem is skipped once it timed
    out HANGS_TO_SKIP times on the current version; a PoB2 update starts a clean slate.
    A file in the old list format is ignored. `skipped` collects the gems skipped in
    the current analysis (cleared by the caller).
    """

    def __init__(self, path: Path, version: str) -> None:
        self.path = Path(path)
        self.version = version
        self.skipped: set[str] = set()
        self._data: dict[str, dict[str, int]] = {}
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                raw = None
            if isinstance(raw, dict):
                for ver, counts in raw.items():
                    if isinstance(counts, dict):
                        self._data[str(ver)] = {
                            str(k): int(v) for k, v in counts.items()
                            if isinstance(v, int) and not isinstance(v, bool)}

    def _counts(self) -> dict[str, int]:
        return self._data.get(self.version, {})

    def contains(self, gem_id: str) -> bool:
        return self._counts().get(gem_id, 0) >= HANGS_TO_SKIP

    def add(self, gem_id: str) -> None:
        """Record one timeout of gem_id on the current version."""
        counts = self._data.setdefault(self.version, {})
        counts[gem_id] = counts.get(gem_id, 0) + 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._data, indent=1, sort_keys=True), encoding="utf-8")


def _pct(before: float, after: float) -> float | None:
    return None if before == 0 else (after - before) / before * 100


def _move_from(engine: Any, other_groups: list[SkillGroup], family: str | None
               ) -> tuple[str | None, float | None]:
    """The other group already using this family's gem, with its DPS loss. An engine
    failure here only drops the move hint."""
    if not family:
        return None, None
    for group in other_groups:
        for pos, gem in enumerate(group.gems, 1):
            if gem.is_support and gem.family == family:
                try:
                    base = float(engine.request("group_dps", group=group.index))
                    after = float(engine.request("support_remove", group=group.index,
                                                 gem_index=pos)["combined_dps"])
                except EngineError:
                    log.warning("move-from check failed for %s in %s", gem.name, group.label)
                    return None, None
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
        try:
            after = float(engine.request("support_remove", group=main.index,
                                         gem_index=pos)["combined_dps"])
        except EngineError:
            log.warning("removal what-if failed for %s", gem.name)
            continue
        removal_after[pos] = after
        pct = _pct(before, after)
        if pct is not None and pct > CONFLICT_PCT:
            options.append(SupportOption("remove", gem.name, gem.gem_id, gem.tier, None, before,
                                         after, pct, None, None, True, False))

    # Swap target when no socket is free: the support whose removal costs least.
    measured = [s for s in supports if s[0] in removal_after]
    cheapest = max(measured, key=lambda s: removal_after[s[0]], default=None)
    known = main.support_slots is not None
    limit = main.support_slots if known else MAX_SUPPORTS
    free = len(supports) < limit
    tier = max_tier(config.support_tier_by_level, level)
    candidates = engine.request("support_candidates", group=main.index, max_tier=tier)

    found: list[SupportOption] = []
    for cand in candidates:
        gem_id = cand["gem_id"]
        if blacklist.contains(gem_id):
            blacklist.skipped.add(gem_id)
            continue
        family = cand.get("family")
        same = next(((p, g) for p, g in supports if family and g.family == family), None)
        if same is not None:
            target: tuple[int, Gem] | None = same
        elif free:
            target = None
        elif cheapest is None:
            continue  # no free socket and nothing to swap out
        else:
            target = cheapest
        try:
            stats = engine.request("support_add", group=main.index, gem_id=gem_id,
                                   replace_index=target[0] if target else None)
        except EngineTimeout:
            blacklist.add(gem_id)
            blacklist.skipped.add(gem_id)
            continue
        except EngineError:
            log.warning("add what-if failed for %s", gem_id)
            continue
        after = float(stats["combined_dps"])
        if not after > before * MIN_GAIN:
            continue
        move_from, loss = _move_from(engine, others, family)
        found.append(SupportOption(
            "swap" if target else "add", cand["name"], gem_id, cand.get("tier"),
            target[1].name if target else None, before, after, _pct(before, after),
            move_from, loss, False, bool(cand.get("lineage")),
            needs_socket=target is None and not known))

    found.sort(key=lambda o: o.dps_after, reverse=True)
    plain = [o for o in found if not o.lineage][:MAX_PLAIN]
    lineage = [o for o in found if o.lineage][:MAX_LINEAGE]
    result = options + plain + lineage
    result.sort(key=lambda o: o.dps_after, reverse=True)
    return result
