"""Convert PoB2's zstd-compressed DDS texture arrays into PNG sprite sheets."""
from __future__ import annotations

import io
import json
import logging
import re
import shutil
import struct
from pathlib import Path

import zstandard
from PIL import Image

log = logging.getLogger(__name__)

READY = ".ready"
_MAX_SHEET_WIDTH = 8192
_BC1 = (71, 72)
_RGBA8 = (28, 29)


def _latest_tree_dir(runtime_dir: Path) -> Path:
    best: tuple[tuple[int, ...], Path] | None = None
    for d in (runtime_dir / "TreeData").iterdir():
        if d.is_dir() and re.fullmatch(r"\d+_\d+", d.name):
            key = tuple(int(p) for p in d.name.split("_"))
            if best is None or key > best[0]:
                best = (key, d)
    if best is None:
        raise RuntimeError("no tree data folder")
    return best[1]


def _level(x: int) -> int:
    return max(1, (x + 3) // 4)


def _decode_layers(raw: bytes) -> tuple[int, int, list[Image.Image]]:
    if raw[:4] != b"DDS " or len(raw) < 148:
        raise ValueError("not a DX10 DDS")
    h, w, mips = struct.unpack_from("<3I", raw, 12)[0], struct.unpack_from("<I", raw, 16)[0], \
        max(1, struct.unpack_from("<I", raw, 28)[0])
    dxgi, dim, misc, arr, misc2 = struct.unpack_from("<5I", raw, 128)
    arr = max(1, arr)
    if dxgi in _RGBA8:
        def size(mw: int, mh: int) -> int:
            return mw * mh * 4
    else:
        bpb = 8 if dxgi in _BC1 else 16

        def size(mw: int, mh: int) -> int:
            return _level(mw) * _level(mh) * bpb
    layer = sum(size(max(1, w >> m), max(1, h >> m)) for m in range(mips))
    if 148 + layer * arr != len(raw):
        raise ValueError("unexpected DDS size")
    hdr = bytearray(raw[:128])
    struct.pack_into("<I", hdr, 28, 1)
    struct.pack_into("<I", hdr, 8, struct.unpack_from("<I", hdr, 8)[0] & ~0x20000)
    prefix = bytes(hdr) + struct.pack("<5I", dxgi, dim, misc, 1, misc2)
    top = size(w, h)
    layers = []
    for i in range(arr):
        off = 148 + layer * i
        with Image.open(io.BytesIO(prefix + raw[off:off + top])) as im:
            layers.append(im.convert("RGBA"))
    return w, h, layers


def _build(tree_dir: Path, dest: Path) -> None:
    tree = json.loads((tree_dir / "tree.json").read_text(encoding="utf-8"))
    sprites: dict[str, dict] = {}
    dctx = zstandard.ZstdDecompressor()
    for file, coords in tree["ddsCoords"].items():
        base = re.split(r"_\d", file, maxsplit=1)[0]
        if base == "legion":  # Legion jewel art is never drawn on the tree
            continue
        with open(tree_dir / file, "rb") as fh:
            raw = dctx.stream_reader(fh).read()
        w, h, layers = _decode_layers(raw)
        cols = max(1, min(len(layers), _MAX_SHEET_WIDTH // w))
        rows = (len(layers) + cols - 1) // cols
        sheet = Image.new("RGBA", (cols * w, rows * h), (0, 0, 0, 0))
        for i, im in enumerate(layers):
            sheet.paste(im, ((i % cols) * w, (i // cols) * h))
        sheet_name = file.split(".", 1)[0] + ".png"
        sheet.save(dest / sheet_name, compress_level=1)
        for key, idx in coords.items():
            # Most values are a 1-based layer; some are [x, y, x2, y2, layer].
            i = int(idx[-1] if isinstance(idx, list) else idx) - 1
            if not 0 <= i < len(layers):
                raise ValueError(f"{file}: layer {idx} out of range")
            sprites[f"{base}|{key}"] = {"sheet": sheet_name, "x": (i % cols) * w,
                                        "y": (i // cols) * h, "w": w, "h": h}
    images = {}
    for png in sorted(tree_dir.glob("*.png")):
        shutil.copyfile(png, dest / png.name)
        images[png.stem] = png.name
    (dest / "manifest.json").write_text(
        json.dumps({"sprites": sprites, "images": images}), encoding="utf-8")


def prepare_tree_assets(runtime_dir: Path, pob_version: str, data_dir: Path) -> Path | None:
    target = data_dir / f"tree-assets-{pob_version}"
    if (target / READY).is_file():
        return target
    tmp = data_dir / f"tree-assets-{pob_version}.partial"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        for stale in (tmp, target):
            shutil.rmtree(stale, ignore_errors=True)
        tmp.mkdir()
        _build(_latest_tree_dir(runtime_dir), tmp)
        (tmp / READY).write_text(pob_version, encoding="utf-8")
        tmp.rename(target)
    except Exception:
        log.exception("tree art conversion failed")
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    for old in data_dir.glob("tree-assets-*"):
        if old != target and old.is_dir():
            shutil.rmtree(old, ignore_errors=True)
    return target
