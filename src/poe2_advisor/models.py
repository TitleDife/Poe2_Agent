"""Dataclasses shared by all layers. Field names match the engine bridge's JSON."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


class _Model:
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)  # type: ignore[call-overload]


@dataclass
class Gem(_Model):
    name: str
    gem_id: str
    is_support: bool
    enabled: bool
    tier: int | None
    family: str | None


@dataclass
class SkillGroup(_Model):
    index: int  # 1-based, as used by set_main_skill
    label: str  # active gem names joined by " + "
    gems: list[Gem]
    dps: float  # CombinedDPS with this group as the main skill
    # Support sockets on the active gem, from the PoE API character file; None for
    # build XML sources and unmatched groups (PoB2 has no per-group socket count).
    support_slots: int | None


@dataclass
class Stats(_Model):
    total_dps: float
    combined_dps: float  # the ranking DPS everywhere
    total_ehp: float
    life: float
    energy_shield: float
    evasion: float
    warnings: list[str] = field(default_factory=list)


@dataclass
class CharacterSummary(_Model):
    """No character name, by design: it must never reach Claude."""
    class_name: str
    ascendancy: str | None
    level: int


@dataclass
class SupportOption(_Model):
    kind: str  # "remove" | "add" | "swap"
    gem_name: str
    gem_id: str
    tier: int | None
    replaces: str | None
    dps_before: float
    dps_after: float
    pct: float | None  # None when dps_before == 0
    move_from: str | None
    move_from_loss_pct: float | None
    conflict: bool
    needs_socket: bool = False  # an "add" whose free socket is unknown (Jeweller's Orb)


@dataclass
class PassiveOption(_Model):
    target_name: str
    node_names: list[str]  # the unallocated nodes to take, target first (PoB's node.path order)
    points: int
    dps_pct: float | None  # None when the base combined DPS is 0
    ehp_pct: float | None  # None when the base EHP is 0
    life_delta: float
    es_delta: float
    evasion_delta: float
    kind: str  # "damage" | "defence"
    node_ids: list[int] = field(default_factory=list)  # same order as node_names


@dataclass
class PairingOption(_Model):
    condition_label: str
    dps_pct: float | None  # None for mechanic-only pairings that were not measured
    candidate_skills: list[str]  # owned skills first, prefixed "(มีแล้ว) "
    measured: bool  # True: the gain comes from the engine


@dataclass
class Explanation(_Model):
    status: str  # "ok" | "pending" | "unavailable"
    # keys: supports, pairings, passives; item: {title, why, pros, cons, option_ref}
    sections: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    message: str | None = None
    tree_summary: str | None = None  # 1-2 Thai sentences on where the passive tree is heading
