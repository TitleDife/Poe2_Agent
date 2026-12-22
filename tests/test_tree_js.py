"""Rules inside the tree tab's JS, run with Node (skipped when Node is missing)."""
import json
import shutil
import subprocess

import pytest

from poe2_advisor import server

NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")

_HARNESS = """
const src = require("fs").readFileSync(process.argv[1], "utf8");
global.document = { getElementById: () => null, createElement: () => ({}) };
global.window = { devicePixelRatio: 1 };
eval(src + "\\nglobal.PassiveTree = PassiveTree;");
const cases = JSON.parse(process.argv[2]);
console.log(JSON.stringify(cases.map((c) => PassiveTree._bitmapScale(c.file, c.manifest, c.w, c.h))));
"""


def _scales(cases):
    out = subprocess.run([NODE, "-e", _HARNESS, str(server.WEB_DIR / "tree.js"), json.dumps(cases)],
                         capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


def test_sprite_sheets_keep_full_resolution():
    sheet = "skills_128_128_BC1.png"
    manifest = {"images": {}, "sprites": {
        "skills|A": {"sheet": sheet, "x": 0, "y": 0, "w": 128, "h": 128},
        "skills|B": {"sheet": sheet, "x": 128, "y": 0, "w": 128, "h": 128},
        "one|C": {"sheet": "one_64.png", "x": 0, "y": 0, "w": 64, "h": 64},
        "bg|BGTree": {"sheet": "bg-2-0-0-3999-3999.png", "x": 0, "y": 0, "w": 3999, "h": 3999},
        "bg|Class": {"sheet": "bg-24-0-0-1500-1500.png", "x": 0, "y": 0, "w": 1500, "h": 1500},
    }}
    big_image = {"images": {"Big": "big.png"}, "sprites": {}}
    scales = _scales([
        {"file": sheet, "manifest": manifest, "w": 8192, "h": 1024},          # sheet: never reduced
        {"file": "one_64.png", "manifest": manifest, "w": 8192, "h": 64},     # one sprite, but a sheet
        {"file": "bg-2-0-0-3999-3999.png", "manifest": manifest, "w": 3999, "h": 3999},
        {"file": "bg-24-0-0-1500-1500.png", "manifest": manifest, "w": 1500, "h": 1500},
        {"file": "big.png", "manifest": big_image, "w": 4000, "h": 4000},
    ])
    assert scales[0] == 1 and scales[1] == 1
    assert scales[2] == pytest.approx(2048 / 3999)   # a single big image is reduced
    assert scales[3] == 1                            # small single image kept
    assert scales[4] == pytest.approx(2048 / 4000)


_KEYS = """
const src = require("fs").readFileSync(process.argv[1], "utf8");
global.document = { getElementById: () => null, createElement: () => ({}) };
global.window = { devicePixelRatio: 1 };
eval(src + "\\nglobal.PassiveTree = PassiveTree;");
const states = JSON.parse(process.argv[2]);
console.log(JSON.stringify(states.map((s) => [PassiveTree._keyOf(s), PassiveTree._stateHighlightKey(s)])));
"""


def _keys(states):
    out = subprocess.run([NODE, "-e", _KEYS, str(server.WEB_DIR / "tree.js"), json.dumps(states)],
                         capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


def _state(**tree):
    base = {"allocated": [1, 2], "granted": [], "class_start": 1, "ascendancy": None,
            "tree_version": "1_0", "assets": "ok", "summary": None}
    return {"status": "ready", "updated_at": "t0", "explanation": {"status": "pending"},
            "supports": [], "passives": [{"kind": "damage", "node_ids": [5, 6]}],
            "tree": dict(base, **tree)}


def test_layout_key_includes_tree_version():
    (new_layout, _), (old_layout, _) = _keys([_state(), _state(tree_version="0_5")])
    assert new_layout != old_layout


def test_highlights_rebuilt_only_for_tree_or_path_changes():
    same = _state()
    same.update(updated_at="t1", explanation={"status": "ok"}, supports=[{"gem_name": "X"}])
    same["tree"]["summary"] = "สรุป"
    other_paths = _state()
    other_paths["passives"] = [{"kind": "defence", "node_ids": [5, 6]}]
    keys = [k for _, k in _keys([_state(), same, _state(allocated=[1, 2, 3]),
                                 _state(tree_version="0_5"), _state(assets="fallback"),
                                 other_paths])]
    assert keys[1] == keys[0]
    assert len(set(keys[i] for i in (0, 2, 3, 4, 5))) == 5
