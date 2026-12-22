from pathlib import Path

import pytest

from poe2_advisor.config import AppConfig
from poe2_advisor.paths import PobInstall
from poe2_advisor.runtime import prepare_runtime


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "pob"
    (root / "Update").mkdir(parents=True)
    (root / "sub").mkdir()
    (root / "Launch.lua").write_text("launch")
    (root / "sub" / "a.lua").write_text("a")
    (root / "Settings.xml").write_text("SECRET")
    (root / "poe_api_response.json").write_text("{}")
    (root / "Update" / "x.lua").write_text("x")
    cfg = AppConfig(data_dir=tmp_path / "data")
    return PobInstall(root=root, version="0.27.0"), cfg


def make_fetch(calls):
    def fetch(url: str) -> bytes:
        calls.append(url)
        return b"-- " + url.rsplit("/", 1)[1].encode()
    return fetch


def test_copy_excludes_secrets(setup):
    pob, cfg = setup
    out = prepare_runtime(pob, cfg, fetch=make_fetch([]))
    assert out == cfg.data_dir / "pob-0.27.0"
    assert (out / "Launch.lua").is_file()
    assert (out / "sub" / "a.lua").is_file()
    assert (out / "HeadlessWrapper.lua").is_file()
    assert (out / "_SimpleGraphic.def.lua").is_file()
    assert (out / ".ready").is_file()
    for name in ("Settings.xml", "poe_api_response.json", "Update"):
        assert not (out / name).exists()


def test_fetch_urls_use_version_tag(setup):
    pob, cfg = setup
    calls = []
    prepare_runtime(pob, cfg, fetch=make_fetch(calls))
    assert len(calls) == 2
    assert all("/v0.27.0/src/" in u for u in calls)
    assert {u.rsplit("/", 1)[1] for u in calls} == {"HeadlessWrapper.lua", "_SimpleGraphic.def.lua"}


def test_reuses_ready_copy(setup):
    pob, cfg = setup
    prepare_runtime(pob, cfg, fetch=make_fetch([]))
    calls = []
    prepare_runtime(pob, cfg, fetch=make_fetch(calls))
    assert calls == []


def test_removes_old_versions(setup):
    pob, cfg = setup
    old = cfg.data_dir / "pob-0.26.0"
    old.mkdir(parents=True)
    (old / "f").write_text("x")
    (cfg.data_dir / "config.json").write_text("{}")
    prepare_runtime(pob, cfg, fetch=make_fetch([]))
    assert not old.exists()
    assert (cfg.data_dir / "config.json").exists()


def test_failed_copy_is_redone(setup):
    pob, cfg = setup

    def bad(url):
        raise RuntimeError("net")

    with pytest.raises(RuntimeError):
        prepare_runtime(pob, cfg, fetch=bad)
    assert not (cfg.data_dir / "pob-0.27.0").exists()
    out = prepare_runtime(pob, cfg, fetch=make_fetch([]))
    assert (out / ".ready").is_file()
