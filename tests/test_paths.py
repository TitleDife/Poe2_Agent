from poe2_advisor.config import AppConfig, max_tier
from poe2_advisor.paths import character_file, discover_builds, discover_pob, version_ok

from conftest import write_manifest


def cfg(tmp_path, **kw):
    return AppConfig(data_dir=tmp_path / "data", **kw)


def test_discover_reads_version(fake_pob, tmp_path):
    pob = discover_pob(cfg(tmp_path, pob_install=fake_pob))
    assert pob.version == "0.27.0"
    assert pob.pending_update is None
    assert pob.root == fake_pob
    assert character_file(pob) == fake_pob / "poe_api_response.json"


def test_discover_detects_pending_update(fake_pob, tmp_path):
    write_manifest(fake_pob / "Update", "0.28.1")
    assert discover_pob(cfg(tmp_path, pob_install=fake_pob)).pending_update == "0.28.1"
    write_manifest(fake_pob / "Update", "0.27.0")
    assert discover_pob(cfg(tmp_path, pob_install=fake_pob)).pending_update is None


def test_discover_returns_none_when_missing(tmp_path):
    assert discover_pob(cfg(tmp_path, pob_install=tmp_path / "nope")) is None


def test_discover_builds(tmp_path):
    assert discover_builds(cfg(tmp_path, pob_builds=tmp_path)) == tmp_path
    assert discover_builds(cfg(tmp_path, pob_builds=tmp_path / "nope")) is None


def test_version_ok():
    assert not version_ok("0.23.1")
    assert version_ok("0.27.0")
    assert version_ok("0.100.0")


def test_max_tier():
    t = {1: 1, 20: 2, 40: 3}
    assert max_tier(t, 35) == 2
    assert max_tier(t, 1) == 1


def test_config_load_overrides(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "config.json").write_text('{"port": 9000, "support_tier_by_level": {"1": 2}}')
    c = AppConfig.load(d / "config.json")
    assert c.port == 9000
    assert c.support_tier_by_level == {1: 2}
    assert c.engine_timeout_s == 5.0


def test_discover_builds_uses_known_documents_folder(tmp_path, monkeypatch):
    from poe2_advisor import paths

    docs = tmp_path / "OneDrive" / "Documents"
    builds = docs / "Path of Building (PoE2)" / "Builds"
    builds.mkdir(parents=True)
    monkeypatch.setattr(paths, "_known_documents", lambda: docs)
    assert discover_builds(cfg(tmp_path)) == builds


def test_discover_builds_falls_back_to_userprofile(tmp_path, monkeypatch):
    from poe2_advisor import paths

    builds = tmp_path / "Documents" / "Path of Building (PoE2)" / "Builds"
    builds.mkdir(parents=True)
    monkeypatch.setattr(paths, "_known_documents", lambda: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert discover_builds(cfg(tmp_path)) == builds


def test_known_documents_is_a_real_folder():
    import sys

    from poe2_advisor import paths

    found = paths._known_documents()
    if sys.platform == "win32":
        assert found is not None and found.is_dir()
    else:
        assert found is None
