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
