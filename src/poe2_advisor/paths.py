"""Discover the Path of Building 2 install and builds folder (read only)."""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .config import AppConfig

MIN_VERSION = "0.27.0"


@dataclass
class PobInstall:
    root: Path
    version: str
    pending_update: str | None = None


def _vkey(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def version_ok(version: str) -> bool:
    try:
        return _vkey(version) >= _vkey(MIN_VERSION)
    except ValueError:
        return False


def _read_version(manifest: Path) -> str | None:
    try:
        node = ET.parse(manifest).getroot().find("Version")
    except (OSError, ET.ParseError):
        return None
    return node.get("number") if node is not None else None


def discover_pob(config: AppConfig) -> PobInstall | None:
    root = config.pob_install
    if root is None:
        appdata = os.environ.get("APPDATA")
        if not appdata:
            return None
        root = Path(appdata) / "Path of Building Community (PoE2)"
    version = _read_version(root / "manifest.xml")
    if version is None:
        return None
    pending = _read_version(root / "Update" / "manifest.xml")
    try:
        if pending is not None and _vkey(pending) <= _vkey(version):
            pending = None
    except ValueError:
        pending = None
    return PobInstall(root=root, version=version, pending_update=pending)


def discover_builds(config: AppConfig) -> Path | None:
    builds = config.pob_builds or (
        Path(os.environ.get("USERPROFILE", str(Path.home())))
        / "Documents" / "Path of Building (PoE2)" / "Builds")
    return builds if builds.is_dir() else None


def character_file(pob: PobInstall) -> Path:
    return pob.root / "poe_api_response.json"
