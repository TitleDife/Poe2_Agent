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
    sheet = Image.open(out / b["sheet"]).convert("RGBA")
    assert sheet.getpixel((b["x"] + 1, b["y"] + 1))[2] > 200
    a = man["sprites"]["skills|A"]
    assert Image.open(out / a["sheet"]).convert("RGBA").getpixel((a["x"], a["y"]))[0] > 200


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
    assert "skills|" + next(k.split("|", 1)[1] for k in man["sprites"]
                            if k.startswith("skills|")) in man["sprites"]
    assert any(k.startswith("skills-disabled|") for k in man["sprites"])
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
    sheet = Image.open(out / c["sheet"]).convert("RGBA")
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
        assert Image.open(out / s["sheet"]).size == (512, 512)
