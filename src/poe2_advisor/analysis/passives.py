"""Passive analysis: nearby unallocated nodes ranked by DPS and EHP gain per point."""
from __future__ import annotations

from typing import Any

from ..models import PassiveOption, Stats

TOP_PER_KIND = 2


def _pct(before: float, after: float) -> float | None:
    return None if before == 0 else (after - before) / before * 100


def _top(options: list[PassiveOption], gain) -> list[PassiveOption]:
    """The best TOP_PER_KIND options by gain per point; options without a positive gain drop out."""
    scored = [(g / o.points, o) for o in options if (g := gain(o)) is not None and g > 0]
    scored.sort(key=lambda s: s[0], reverse=True)
    return [o for _, o in scored[:TOP_PER_KIND]]


def analyze_passives(engine: Any, base: Stats, max_points: int = 3) -> list[PassiveOption]:
    options: list[PassiveOption] = []
    for cand in engine.request("passive_candidates", max_points=max_points):
        after = Stats(**engine.request("passive_eval", nodes=cand["nodes"]))
        options.append(PassiveOption(
            cand["target_name"], list(cand["node_names"]), int(cand["points"]),
            _pct(base.combined_dps, after.combined_dps), _pct(base.total_ehp, after.total_ehp),
            after.life - base.life, after.energy_shield - base.energy_shield,
            after.evasion - base.evasion, "damage", [int(i) for i in cand["nodes"]]))

    damage = _top(options, lambda o: o.dps_pct)
    taken = {id(o) for o in damage}
    defence = [o for o in _top(options, lambda o: o.ehp_pct) if id(o) not in taken]
    for o in defence:
        o.kind = "defence"
    return damage + defence
