"""Discover the Path of Building 2 install and builds folder (read only)."""
from __future__ import annotations

import ctypes
import os
import sys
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


CSIDL_PERSONAL = 5  # the user's Documents folder (follows OneDrive redirection)
_MAX_PATH = 260


def _known_documents() -> Path | None:
    """Documents from the Windows shell, or None off Windows / on failure."""
    if sys.platform != "win32":
        return None
    try:
        buf = ctypes.create_unicode_buffer(_MAX_PATH)
        if ctypes.windll.shell32.SHGetFolderPathW(None, CSIDL_PERSONAL, None, 0, buf) != 0:
            return None
    except (AttributeError, OSError):
        return None
    return Path(buf.value) if buf.value else None


def documents_dir() -> Path:
    return _known_documents() or (
        Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Documents")


def discover_builds(config: AppConfig) -> Path | None:
    builds = config.pob_builds or documents_dir() / "Path of Building (PoE2)" / "Builds"
    return builds if builds.is_dir() else None


def character_file(pob: PobInstall) -> Path:
    return pob.root / "poe_api_response.json"
