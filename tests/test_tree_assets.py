import json
import os
import struct
import time
from pathlib import Path

import pytest
import zstandard
from PIL import Image

from poe2_advisor.tree_assets import prepare_tree_assets


def _bc1(color0: int) -> bytes:
    return struct.pack("<HHI", color0, 0, 0)


def _dds(w: int, h: int, layers: list[bytes]) -> bytes:
    hdr = bytearray(128)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    struct.pack_into("<I", hdr, 8, 0x1 | 0x2 | 0x4 | 0x1000 | 0x80000)
    struct.pack_into("<I", hdr, 12, h)
    struct.pack_into("<I", hdr, 16, w)
    struct.pack_into("<I", hdr, 28, 1)
    struct.pack_into("<2I4s", hdr, 76, 32, 4, b"DX10")
    dx10 = struct.pack("<5I", 71, 3, 0, len(layers), 0)
    return bytes(hdr) + dx10 + b"".join(layers)


def _make_runtime(root: Path, dds_bytes: bytes | None = None) -> Path:
    tree = root / "TreeData" / "1_0"
    tree.mkdir(parents=True)
    (root / "TreeData" / "legion").mkdir()
    (root / "TreeData" / "0_4").mkdir()
    name = "skills_4_4_BC1.dds.zst"
    raw = dds_bytes if dds_bytes is not None else _dds(
        4, 4, [_bc1(0xF800), _bc1(0x001F), _bc1(0x07E0)])
    (tree / name).write_bytes(zstandard.ZstdCompressor().compress(raw))
    (tree / "tree.json").write_text(
        json.dumps({"ddsCoords": {name: {"A": 1, "B": 2}}}), encoding="utf-8")
    Image.new("RGBA", (2, 2), (1, 2, 3, 255)).save(tree / "x.png")
    return root


def test_converts_layers_to_sprites(tmp_path):
    rt = _make_runtime(tmp_path / "rt")
    out = prepare_tree_assets(rt, "0.27.0", tmp_path / "data")
    assert out == tmp_path / "data" / "tree-assets-0.27.0"
    man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert set(man["sprites"]) == {"skills|A", "skills|B"}
    b = man["sprites"]["skills|B"]
    assert (b["w"], b["h"]) == (4, 4)
    with Image.open(out / b["sheet"]) as im:
        sheet = im.convert("RGBA")
    assert sheet.getpixel((b["x"] + 1, b["y"] + 1))[2] > 200
    a = man["sprites"]["skills|A"]
    with Image.open(out / a["sheet"]) as im:
        assert im.convert("RGBA").getpixel((a["x"], a["y"]))[0] > 200


def test_ready_folder_is_reused(tmp_path):
    rt = _make_runtime(tmp_path / "rt")
    first = prepare_tree_assets(rt, "0.27.0", tmp_path / "data")
    m = first / "manifest.json"
    before = m.stat().st_mtime_ns
    time.sleep(0.05)
    second = prepare_tree_assets(rt, "0.27.0", tmp_path / "data")
    assert second == first and m.stat().st_mtime_ns == before


def test_old_versions_removed(tmp_path):
    rt = _make_runtime(tmp_path / "rt")
    data = tmp_path / "data"
    (data / "tree-assets-0.26.0").mkdir(parents=True)
    out = prepare_tree_assets(rt, "0.27.0", data)
    assert out is not None and not (data / "tree-assets-0.26.0").exists()


def test_bad_file_returns_none(tmp_path):
    rt = _make_runtime(tmp_path / "rt")
    (rt / "TreeData" / "1_0" / "skills_4_4_BC1.dds.zst").write_bytes(b"garbage")
    data = tmp_path / "data"
    assert prepare_tree_assets(rt, "0.27.0", data) is None
    assert not list(data.glob("tree-assets-*"))


def test_images_copied(tmp_path):
    rt = _make_runtime(tmp_path / "rt")
    out = prepare_tree_assets(rt, "0.27.0", tmp_path / "data")
    man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert man["images"] == {"x": "x.png"}
    assert (out / "x.png").is_file()


@pytest.mark.engine
def test_real_tree_assets(tmp_path):
    base = os.environ.get("LOCALAPPDATA")
    runtimes = sorted((Path(base) / "poe2-advisor").glob("pob-*")) if base else []
    if not runtimes:
        pytest.skip("no PoB2 runtime copy")
    t0 = time.time()
    out = prepare_tree_assets(runtimes[-1], "real", tmp_path)
    print("convert seconds", time.time() - t0,
          "bytes", sum(f.stat().st_size for f in out.iterdir()))
    man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert len(man["sprites"]) > 1000
    nodes = json.loads((runtimes[-1] / "TreeData" / "1_0" / "tree.json")
                       .read_text(encoding="utf-8"))["nodes"]
    ordered = sorted(nodes.values(), key=lambda n: int(n.get("skill", 0)))
    picks = [next(n for n in ordered if n.get(flag) and n.get("icon"))
             for flag in ("isNotable", "isKeystone")]
    picks.append(next(n for n in ordered if n.get("icon") and not any(
        n.get(f) for f in ("isNotable", "isKeystone", "isJewelSocket", "isAscendancyStart"))))
    for node in picks:
        for base in ("skills", "skills-disabled"):
            spr = man["sprites"][f"{base}|{node['icon']}"]
            assert spr["w"] > 0 and spr["h"] > 0
    assert man["images"]


def _runtime_with(root: Path, name: str, dds: bytes, coords: dict) -> Path:
    tree = root / "TreeData" / "1_0"
    tree.mkdir(parents=True)
    (tree / name).write_bytes(zstandard.ZstdCompressor().compress(dds))
    (tree / "tree.json").write_text(json.dumps({"ddsCoords": {name: coords}}), encoding="utf-8")
    return root


def test_list_coords_are_cropped(tmp_path):
    # 8x8 layer: top-left 4x4 block red, the other three blue.
    layer = _bc1(0xF800) + _bc1(0x001F) * 3
    rt = _runtime_with(tmp_path / "rt", "skills_8_8_BC1.dds.zst", _dds(8, 8, [layer]),
                       {"Crop": [4, 0, 4, 4, 1], "Full": 1})
    out = prepare_tree_assets(rt, "v", tmp_path / "data")
    man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    c = man["sprites"]["skills|Crop"]
    assert (c["w"], c["h"]) == (4, 4)
    with Image.open(out / c["sheet"]) as im:
        sheet = im.convert("RGBA")
    px = sheet.getpixel((c["x"], c["y"]))
    assert px[2] > 200 and px[0] < 50  # blue block, not the red one
    assert man["sprites"]["skills|Full"]["w"] == 8


def test_large_sprites_are_single_files(tmp_path):
    layer = _bc1(0xF800) * (128 * 128)  # 512x512
    rt = _runtime_with(tmp_path / "rt", "big_512_512_BC1.dds.zst",
                       _dds(512, 512, [layer, layer]), {"One": 1, "Two": [0, 0, 512, 512, 2]})
    out = prepare_tree_assets(rt, "v", tmp_path / "data")
    man = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    one, two = man["sprites"]["big|One"], man["sprites"]["big|Two"]
    assert one["sheet"] != two["sheet"]
    for s in (one, two):
        assert (s["x"], s["y"], s["w"], s["h"]) == (0, 0, 512, 512)
        with Image.open(out / s["sheet"]) as im:
            assert im.size == (512, 512)


def test_concurrent_callers_get_same_folder(tmp_path):
    import threading
    rt = _make_runtime(tmp_path / "rt")
    results = []
    threads = [threading.Thread(target=lambda: results.append(
        prepare_tree_assets(rt, "0.27.0", tmp_path / "data"))) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(results) == 2 and results[0] == results[1] is not None
    assert (results[0] / ".ready").is_file()
    assert not list((tmp_path / "data").glob("*.partial*"))


def test_rename_collision_returns_ready_target(tmp_path, monkeypatch):
    rt = _make_runtime(tmp_path / "rt")
    data = tmp_path / "data"
    target = data / "tree-assets-0.27.0"
    orig = Path.rename

    def racing(self, dst):
        # another process finishes first
        target.mkdir(parents=True)
        (target / ".ready").write_text("x")
        return orig(self, dst)

    monkeypatch.setattr(Path, "rename", racing)
    assert prepare_tree_assets(rt, "0.27.0", data) == target
    assert not list(data.glob("*.partial*"))


def test_unrelated_sibling_survives_and_bad_version_rejected(tmp_path):
    rt = _make_runtime(tmp_path / "rt")
    data = tmp_path / "data"
    (data / "pob-0.27.0").mkdir(parents=True)
    assert prepare_tree_assets(rt, "0.27.0", data) is not None
    assert (data / "pob-0.27.0").is_dir()
    assert prepare_tree_assets(rt, "../evil", data) is None


def test_out_of_bounds_crop_returns_none(tmp_path):
    layer = _bc1(0xF800) * 4
    rt = _runtime_with(tmp_path / "rt", "skills_8_8_BC1.dds.zst", _dds(8, 8, [layer]),
                       {"Bad": [4, 4, 8, 8, 1]})
    assert prepare_tree_assets(rt, "v", tmp_path / "data") is None


@pytest.mark.parametrize("missing", ["zstandard", "PIL"])
def test_missing_image_packages_mean_fallback(tmp_path, monkeypatch, missing):
    import importlib
    import sys

    import poe2_advisor
    import poe2_advisor.analysis.service  # noqa: F401  (loaded so it can be restored)
    rt = _make_runtime(tmp_path / "rt")
    # keep the package attributes too, so later tests see the original modules
    monkeypatch.setattr(poe2_advisor, "tree_assets", sys.modules["poe2_advisor.tree_assets"])
    monkeypatch.setattr(poe2_advisor.analysis, "service",
                        sys.modules["poe2_advisor.analysis.service"])
    monkeypatch.setitem(sys.modules, missing, None)  # import raises ImportError
    monkeypatch.delitem(sys.modules, "poe2_advisor.tree_assets", raising=False)
    monkeypatch.delitem(sys.modules, "poe2_advisor.analysis.service", raising=False)
    service = importlib.import_module("poe2_advisor.analysis.service")
    mod = importlib.import_module("poe2_advisor.tree_assets")
    assert service.prepare_tree_assets is mod.prepare_tree_assets
    assert mod.prepare_tree_assets(rt, "0.27.0", tmp_path / "data") is None
    assert not list((tmp_path / "data").glob("tree-assets-*"))
