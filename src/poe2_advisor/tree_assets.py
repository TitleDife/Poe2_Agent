"""Convert PoB2's zstd-compressed DDS texture arrays into PNG sprite sheets.

Notes: Legion texture files are skipped (never drawn); uncompressed RGBA8
(dxgi 28/29, the oils file) is decoded at 4 bytes per pixel. Sprites that are
512 px or more on a side are written as individual PNGs.
"""
from __future__ import annotations

import io
import json
import logging
import re
import shutil
import struct
import threading
import time
import uuid
from pathlib import Path

import zstandard
from PIL import Image

log = logging.getLogger(__name__)

READY = ".ready"
_LOCK = threading.Lock()
_STALE_PARTIAL_SECONDS = 3600
_MAX_SHEET_WIDTH = 8192
_SINGLE_FILE_PX = 512  # sprites at least this big on a side get their own PNG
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
        stem = file.split(".", 1)[0]
        # value = 1-based layer (whole layer) or [x, y, w, h, layer] (sub-rect)
        entries = []  # (key, layer index, x, y, w, h)
        for key, val in coords.items():
            if isinstance(val, list):
                x, y, cw, ch, layer = (int(v) for v in val)
            else:
                x, y, cw, ch, layer = 0, 0, w, h, int(val)
            if not 1 <= layer <= len(layers):
                raise ValueError(f"{file}: layer {layer} out of range")
            if x < 0 or y < 0 or cw <= 0 or ch <= 0 or x + cw > w or y + ch > h:
                raise ValueError(f"{file}: rect for {key!r} outside the layer")
            entries.append((key, layer - 1, x, y, cw, ch))
        small = sorted({e[1] for e in entries if max(e[4], e[5]) < _SINGLE_FILE_PX})
        cols = max(1, min(len(small), _MAX_SHEET_WIDTH // w))
        slot = {layer: n for n, layer in enumerate(small)}
        if small:
            rows = (len(small) + cols - 1) // cols
            sheet = Image.new("RGBA", (cols * w, rows * h), (0, 0, 0, 0))
            for layer, n in slot.items():
                sheet.paste(layers[layer], ((n % cols) * w, (n // cols) * h))
            sheet.save(dest / f"{stem}.png", compress_level=1)
        singles: dict[tuple, str] = {}
        for key, layer, x, y, cw, ch in entries:
            if layer in slot and max(cw, ch) < _SINGLE_FILE_PX:
                n = slot[layer]
                sprites[f"{base}|{key}"] = {"sheet": f"{stem}.png", "x": (n % cols) * w + x,
                                            "y": (n // cols) * h + y, "w": cw, "h": ch}
                continue
            name = singles.get((layer, x, y, cw, ch))
            if name is None:
                name = f"{stem}-{layer + 1}-{x}-{y}-{cw}-{ch}.png"
                layers[layer].crop((x, y, x + cw, y + ch)).save(dest / name, compress_level=1)
                singles[(layer, x, y, cw, ch)] = name
            sprites[f"{base}|{key}"] = {"sheet": name, "x": 0, "y": 0, "w": cw, "h": ch}
    images = {}
    for png in sorted(tree_dir.glob("*.png")):
        shutil.copyfile(png, dest / png.name)
        images[png.stem] = png.name
    (dest / "manifest.json").write_text(
        json.dumps({"sprites": sprites, "images": images}), encoding="utf-8")


def _remove_old(data_dir: Path, target: Path) -> None:
    now = time.time()
    for old in data_dir.glob("tree-assets-*"):
        if old == target or not old.is_dir():
            continue
        if ".partial" in old.name:
            try:
                if now - old.stat().st_mtime < _STALE_PARTIAL_SECONDS:
                    continue  # may belong to a live caller
            except OSError:
                continue
        shutil.rmtree(old, ignore_errors=True)


def prepare_tree_assets(runtime_dir: Path, pob_version: str, data_dir: Path) -> Path | None:
    if not re.fullmatch(r"[\w.\-]+", pob_version) or ".." in pob_version:
        log.error("bad pob version for tree assets: %r", pob_version)
        return None
    with _LOCK:
        target = data_dir / f"tree-assets-{pob_version}"
        if (target / READY).is_file():
            return target
        tmp = data_dir / f"tree-assets-{pob_version}.partial-{uuid.uuid4().hex}"
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            tmp.mkdir()
            _build(_latest_tree_dir(runtime_dir), tmp)
            (tmp / READY).write_text(pob_version, encoding="utf-8")
            if target.exists() and not (target / READY).is_file():
                shutil.rmtree(target, ignore_errors=True)  # unfinished leftovers
            try:
                tmp.rename(target)
            except OSError:
                if not (target / READY).is_file():
                    raise
                shutil.rmtree(tmp, ignore_errors=True)  # another process won
        except Exception:
            log.exception("tree art conversion failed")
            shutil.rmtree(tmp, ignore_errors=True)
            return None
        _remove_old(data_dir, target)
        return target
