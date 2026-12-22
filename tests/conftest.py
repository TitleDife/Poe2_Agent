import os
from pathlib import Path

import pytest

MANIFEST = '<?xml version="1.0" encoding="UTF-8"?>\n<PoBVersion>\n\t<Version platform="win32" number="{v}" branch="master"/>\n</PoBVersion>\n'


def write_manifest(root: Path, version: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.xml").write_text(MANIFEST.format(v=version), encoding="utf-8")


@pytest.fixture
def fake_pob(tmp_path):
    root = tmp_path / "pob"
    write_manifest(root, "0.27.0")
    return root


@pytest.fixture(scope="session")
def fixture_character() -> Path:
    raw = os.environ.get("POE2_FIXTURE")
    if not raw or not Path(raw).is_file():
        pytest.skip("POE2_FIXTURE not set")
    return Path(raw)


@pytest.fixture(scope="session")
def engine_client(fixture_character):
    """One real PoB2 worker per test session (startup takes ~40 s)."""
    from poe2_advisor.config import AppConfig
    from poe2_advisor.engine.client import EngineClient
    from poe2_advisor.paths import discover_pob, version_ok
    from poe2_advisor.runtime import prepare_runtime

    config = AppConfig()
    pob = discover_pob(config)
    if pob is None or not version_ok(pob.version):
        pytest.skip("PoB2 >= 0.27.0 not installed")
    client = EngineClient(prepare_runtime(pob, config), config)
    client.start()
    yield client
    client.close()
