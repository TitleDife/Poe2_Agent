"""Private copy of the PoB2 install plus the headless Lua files."""
from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Callable

import httpx

from .config import AppConfig
from .paths import PobInstall

HEADLESS_FILES = ("HeadlessWrapper.lua", "_SimpleGraphic.def.lua")
_URL = ("https://raw.githubusercontent.com/PathOfBuildingCommunity/"
        "PathOfBuilding-PoE2/v{version}/src/{name}")
_EXCLUDED = {"Settings.xml", "poe_api_response.json", "Update"}
READY = ".ready"


def default_fetch(url: str) -> bytes:
    last: Exception | None = None
    for attempt in range(5):
        try:
            resp = httpx.get(url, timeout=30, follow_redirects=True)
            resp.raise_for_status()
            return resp.content
        except httpx.HTTPError as exc:
            last = exc
            time.sleep(min(2 ** attempt, 8))
    raise RuntimeError(f"download failed: {url}") from last


def prepare_runtime(pob: PobInstall, config: AppConfig,
                    fetch: Callable[[str], bytes] = default_fetch) -> Path:
    target = config.data_dir / f"pob-{pob.version}"
    if (target / READY).is_file():
        return target
    config.data_dir.mkdir(parents=True, exist_ok=True)
    tmp = config.data_dir / f"pob-{pob.version}.partial"
    for stale in (tmp, target):
        shutil.rmtree(stale, ignore_errors=True)
    root = pob.root

    def ignore(directory: str, names: list[str]) -> list[str]:
        return [n for n in names if n in _EXCLUDED] if Path(directory) == root else []

    try:
        shutil.copytree(root, tmp, ignore=ignore)
        for name in HEADLESS_FILES:
            data = fetch(_URL.format(version=pob.version, name=name))
            (tmp / name).write_bytes(data)
        (tmp / READY).write_text(pob.version, encoding="utf-8")
        tmp.rename(target)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    for old in config.data_dir.glob("pob-*"):
        if old != target and old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
    return target
