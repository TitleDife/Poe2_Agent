"""Application configuration: paths, tier tables, timeouts."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

# Both tables map area level -> highest uncut gem level that drops there
# (PoE2 wiki drop levels, Dec 2026; skill entries 36-52 are interpolated).
# Character level stands in for area level during the campaign.
DEFAULT_SUPPORT_TIERS = {1: 1, 16: 2, 33: 3, 45: 4, 55: 5}
DEFAULT_SKILL_TIERS = {1: 1, 4: 2, 7: 3, 11: 4, 15: 5, 19: 6, 23: 7, 27: 8,
                       32: 9, 36: 10, 41: 11, 46: 12, 52: 13, 58: 14}

_TABLE_FIELDS = ("support_tier_by_level", "skill_tier_by_level")
_PATH_FIELDS = ("data_dir", "pob_install", "pob_builds")


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "poe2-advisor"


def max_tier(table: dict[int, int], level: int) -> int:
    """Value of the highest key <= level (0 if none)."""
    keys = [k for k in table if k <= level]
    return table[max(keys)] if keys else 0


@dataclass
class AppConfig:
    data_dir: Path = field(default_factory=default_data_dir)
    pob_install: Path | None = None
    pob_builds: Path | None = None
    support_tier_by_level: dict[int, int] = field(default_factory=lambda: dict(DEFAULT_SUPPORT_TIERS))
    skill_tier_by_level: dict[int, int] = field(default_factory=lambda: dict(DEFAULT_SKILL_TIERS))
    engine_timeout_s: float = 5.0
    engine_startup_timeout_s: float = 120.0
    claude_timeout_s: float = 90.0
    claude_model: str | None = None  # None: CLI default
    port: int = 8765

    @classmethod
    def load(cls, path: Path | None = None) -> AppConfig:
        """Load defaults, overridden by an optional config.json (default: data_dir/config.json)."""
        cfg = cls()
        path = path or cfg.data_dir / "config.json"
        if not path.is_file():
            return cfg
        raw = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(cls)}
        for key, value in raw.items():
            if key not in known:
                continue
            if key in _TABLE_FIELDS:
                value = {int(k): int(v) for k, v in value.items()}
            elif key in _PATH_FIELDS:
                value = Path(value) if value else None
            setattr(cfg, key, value)
        return cfg
