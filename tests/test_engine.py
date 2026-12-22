import json
import math
import os
import sys
import textwrap
from pathlib import Path

import pytest

from poe2_advisor.config import AppConfig
from poe2_advisor.engine.client import EngineClient, EngineError, EngineTimeout, default_main_skill
from poe2_advisor.models import Gem, SkillGroup

FAKE_WORKER = textwrap.dedent('''
    import json, sys, time
    print("some PoB console noise")
    print(json.dumps({"ready": True, "version": "9.9.9"}), flush=True)
    for line in sys.stdin:
        req = json.loads(line)
        cmd, args = req["cmd"], req["args"]
        print("noise before reply", flush=True)
        if cmd == "hang":
            time.sleep(60)
        time.sleep(args.get("sleep", 0))
        if cmd == "fail":
            resp = {"id": req["id"], "ok": False, "result": None, "error": "boom"}
        else:
            result = args["result"] if "result" in args else {"cmd": cmd, "args": args}
            resp = {"id": req["id"], "ok": True, "result": result, "error": None}
        print(json.dumps(resp), flush=True)
''')


@pytest.fixture
def fake_client(tmp_path):
    script = tmp_path / "fake_worker.py"
    script.write_text(FAKE_WORKER, encoding="utf-8")
    config = AppConfig(data_dir=tmp_path, engine_timeout_s=1.0, engine_startup_timeout_s=10.0)
    client = EngineClient(tmp_path, config, worker_cmd=[sys.executable, "-u", str(script)])
    yield client
    client.close()


def test_start_returns_version_and_ignores_noise(fake_client):
    assert fake_client.start() == "9.9.9"
    assert fake_client.request("ping") == {"cmd": "ping", "args": {}}


def test_timeout_restarts_worker(fake_client):
    fake_client.start()
    with pytest.raises(EngineTimeout):
        fake_client.request("hang")
    assert fake_client.request("ping") == {"cmd": "ping", "args": {}}


def test_engine_error_keeps_worker(fake_client):
    fake_client.start()
    with pytest.raises(EngineError, match="boom"):
        fake_client.request("fail")
    assert fake_client.request("ping", x=1) == {"cmd": "ping", "args": {"x": 1}}


def test_restart_replays_load_and_settings(fake_client, tmp_path):
    fake_client.start()
    fake_client.request("set_main_skill", index=9)  # before any load: dropped by the load
    fake_client.request("load_character", path="a.json")
    fake_client.request("set_main_skill", index=2)
    fake_client.request("set_main_skill", index=3)
    sent = []
    original = fake_client._call
    fake_client._call = lambda cmd, args, timeout: sent.append((cmd, args)) or original(cmd, args, timeout)
    fake_client.restart()
    assert sent == [("load_character", {"path": "a.json"}), ("set_main_skill", {"index": 3})]


def test_default_timeouts_per_command(fake_client):
    fake_client.start()  # fixture config: engine_timeout_s=1.0, startup 10.0
    assert fake_client.default_timeout("ping") == 1.0
    assert fake_client.default_timeout("load_character") == 10.0
    assert fake_client.default_timeout("load_build_xml") == 10.0
    assert fake_client.default_timeout("list_skills") == 30.0  # group count unknown
    assert fake_client.default_timeout("tree_layout") == 30.0
    assert fake_client.default_timeout("tree_eval") == 1.0
    fake_client.request("list_skills", result=[{}, {}, {}])
    assert fake_client.default_timeout("list_skills") == 7.0  # 1.0 + 2.0 * 3 groups


def test_slow_commands_use_their_default_timeouts(fake_client):
    fake_client.start()
    assert fake_client.request("load_character", sleep=1.5) == {"cmd": "load_character", "args": {"sleep": 1.5}}
    assert fake_client.request("list_skills", sleep=1.5, result=[{}]) == [{}]
    assert fake_client.request("list_skills", sleep=1.5, result=[{}]) == [{}]  # 1.0 + 2.0 * 1 group
    with pytest.raises(EngineTimeout):
        fake_client.request("ping", sleep=1.5)
    assert fake_client.request("ping", sleep=1.5, timeout=5.0) == {"cmd": "ping", "args": {"sleep": 1.5}}


@pytest.mark.engine
def test_real_engine_lists_shadow_skills(engine_client, fixture_character):
    level = json.loads(fixture_character.read_text(encoding="utf-8"))["character"]["level"]
    summary = engine_client.request("load_character", path=str(fixture_character))
    assert summary["class_name"] == "Shadow"
    assert summary["level"] == level
    assert "name" not in summary
    groups = engine_client.request("list_skills")
    assert any(g["dps"] > 0 for g in groups)
    gem = groups[0]["gems"][0]
    assert set(gem) == {"name", "gem_id", "is_support", "enabled", "tier", "family"}
    stats = engine_client.request("stats")
    assert stats["life"] > 0
    assert isinstance(stats["warnings"], list)
    best = max(groups, key=lambda g: g["dps"])
    assert engine_client.request("set_main_skill", index=best["index"]) == {}
    assert engine_client.request("stats")["combined_dps"] == pytest.approx(best["dps"])
    with pytest.raises(EngineError):
        engine_client.request("set_main_skill", index=999)
    assert engine_client.request("ping") == "pong"


def _group(index, label, dps, gem_id="Metadata/Items/Gem/SkillGem"):
    gem = Gem(name=label, gem_id=gem_id, is_support=False, enabled=True, tier=None, family=None)
    return SkillGroup(index=index, label=label, gems=[gem], dps=dps, support_slots=None)


def test_default_main_skill_skips_default_attack():
    groups = [_group(1, "Dagger Stab", 205), _group(2, "Blade of Night", 88)]
    assert default_main_skill(groups) == 2
    by_gem = [_group(1, "Strike", 300, "Metadata/Items/Gem/SkillGemPlayerDefault"), _group(2, "Bolt", 10)]
    assert default_main_skill(by_gem) == 2
    only_default = [_group(1, "Default Attack", 5), _group(2, "Dagger Stab", 9)]
    assert default_main_skill(only_default) == 2  # fallback: highest dps


@pytest.mark.engine
def test_preset_changes_dps(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    groups = engine_client.request("list_skills")
    best = max(groups, key=lambda g: g["dps"] if not g["label"].startswith("Dagger Stab") else -1)
    engine_client.request("set_main_skill", index=best["index"])
    engine_client.request("set_preset", preset="boss")
    boss = engine_client.request("stats")["combined_dps"]
    engine_client.request("set_preset", preset="mapping")
    mapping = engine_client.request("stats")["combined_dps"]
    assert boss != mapping
    with pytest.raises(EngineError):
        engine_client.request("set_preset", preset="nope")
    engine_client.request("set_preset", preset="boss")


@pytest.mark.engine
def test_condition_roundtrip(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    original = engine_client.request("stats")
    engine_client.request("set_condition", var="conditionEnemyShocked", value=True)
    engine_client.request("set_condition", var="conditionEnemyShocked", value=False)
    assert engine_client.request("stats") == original
    with pytest.raises(EngineError):
        engine_client.request("set_condition", var="noSuchOption", value=True)


def _blade_of_night(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    groups = engine_client.request("list_skills")
    group = next(g for g in groups if "Blade of Night" in g["label"])
    return group, groups


def _gem_lists(groups):
    return [[(gem["gem_id"], gem["enabled"]) for gem in g["gems"]] for g in groups]


@pytest.mark.engine
def test_candidates_exclude_incompatible(engine_client, fixture_character):
    group, _ = _blade_of_night(engine_client, fixture_character)
    candidates = engine_client.request("support_candidates", group=group["index"], max_tier=5)
    names = {c["name"] for c in candidates}
    # Blade of Night is a melee attack: spell-only / minion-only supports (tier 1-5) cannot support it.
    # (Heavy Swing requires only SkillType.Melee, so PoB data rates it compatible with Blade of Night.)
    assert candidates and not names & {"Arcane Surge", "Rapid Casting I", "Minion Mastery"}
    assert set(candidates[0]) == {"gem_id", "name", "tier", "family"}
    have = {gem["gem_id"] for gem in group["gems"]}
    assert not have & {c["gem_id"] for c in candidates}
    for c in candidates:
        assert c["tier"] is not None and 1 <= c["tier"] <= 5
    low = engine_client.request("support_candidates", group=group["index"], max_tier=1)
    assert all(c["tier"] == 1 for c in low)
    assert len(low) < len(candidates)


@pytest.mark.engine
def test_support_candidates_exclude_lineage(engine_client, fixture_character):
    group, _ = _blade_of_night(engine_client, fixture_character)
    candidates = engine_client.request("support_candidates", group=group["index"], max_tier=5)
    assert candidates
    for c in candidates:
        assert set(c) == {"gem_id", "name", "tier", "family"}
        assert 1 <= c["tier"] <= 5
    assert not {c["name"] for c in candidates} & {"Zerphi's Infamy", "Uul-Netol's Embrace"}


@pytest.mark.engine
def test_remove_brutality_raises_dps(engine_client, fixture_character):
    group, groups = _blade_of_night(engine_client, fixture_character)
    engine_client.request("set_main_skill", index=1)
    before = engine_client.request("stats")
    gem_index = next(i for i, gem in enumerate(group["gems"], 1) if gem["name"] == "Brutality II")
    after = engine_client.request("support_remove", group=group["index"], gem_index=gem_index)
    assert after["combined_dps"] > group["dps"]
    assert engine_client.request("group_dps", group=group["index"]) == pytest.approx(group["dps"])
    assert engine_client.request("stats") == before
    assert _gem_lists(engine_client.request("list_skills")) == _gem_lists(groups)
    with pytest.raises(EngineError):
        engine_client.request("support_remove", group=group["index"], gem_index=99)


@pytest.mark.engine
def test_add_then_state_restored(engine_client, fixture_character):
    group, groups = _blade_of_night(engine_client, fixture_character)
    before = engine_client.request("stats")
    candidate = engine_client.request("support_candidates", group=group["index"], max_tier=5)[0]
    added = engine_client.request("support_add", group=group["index"], gem_id=candidate["gem_id"],
                                  replace_index=None)
    assert added["combined_dps"] >= 0
    assert engine_client.request("stats") == before
    replace = next(i for i, gem in enumerate(group["gems"], 1) if gem["is_support"])
    engine_client.request("support_add", group=group["index"], gem_id=candidate["gem_id"],
                          replace_index=replace)
    assert engine_client.request("stats") == before
    assert _gem_lists(engine_client.request("list_skills")) == _gem_lists(groups)
    with pytest.raises(EngineError):
        engine_client.request("support_add", group=group["index"], gem_id="no/such/gem", replace_index=None)
    assert engine_client.request("stats") == before


# Supports whose what-if hung PoB on the fixture (see the user's hang blacklist).
_HANGS = {"MorrigansInsight", "RapidAttacks", "VarashtasBlessing"}


def _safe_candidates(engine_client, group):
    candidates = engine_client.request("support_candidates", group=group["index"], max_tier=5)
    return [c for c in candidates if not any(h in c["gem_id"] for h in _HANGS)]


@pytest.mark.engine
def test_add_changes_dps_for_damage_support(engine_client, fixture_character):
    group, _ = _blade_of_night(engine_client, fixture_character)
    base = engine_client.request("group_dps", group=group["index"])
    assert base == pytest.approx(group["dps"])
    changed = None
    for candidate in _safe_candidates(engine_client, group)[:40]:
        added = engine_client.request("support_add", group=group["index"],
                                      gem_id=candidate["gem_id"], replace_index=None)
        if added["combined_dps"] > base * 1.005:
            changed = added
            break
    assert changed is not None and changed["combined_dps"] != base


@pytest.mark.engine
def test_group_dps_matches_list_skills_for_every_group(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    groups = engine_client.request("list_skills")
    before = engine_client.request("stats")
    for g in groups:
        assert engine_client.request("group_dps", group=g["index"]) == pytest.approx(g["dps"], rel=0.01)
    assert engine_client.request("stats") == before
    assert _gem_lists(engine_client.request("list_skills")) == _gem_lists(groups)


@pytest.mark.engine
def test_support_add_is_fast(engine_client, fixture_character):
    import time

    group, _ = _blade_of_night(engine_client, fixture_character)
    engine_client.request("set_main_skill", index=group["index"])
    candidates = _safe_candidates(engine_client, group)[:20]
    assert len(candidates) == 20
    start = time.perf_counter()
    for candidate in candidates:
        engine_client.request("support_add", group=group["index"], gem_id=candidate["gem_id"],
                              replace_index=None)
    assert (time.perf_counter() - start) / 20 < 0.3


@pytest.mark.engine
def test_character_groups_carry_support_socket_counts(engine_client, fixture_character):
    group, groups = _blade_of_night(engine_client, fixture_character)
    assert group["support_slots"] == 3  # 3 sockets on the gem, 3 supports socketed
    assert sum(1 for gem in group["gems"] if gem["is_support"]) == 3
    assert any(g["support_slots"] is not None for g in groups if g["index"] != group["index"])


TREE_TYPES = {"normal", "notable", "keystone", "jewel", "attribute", "class_start",
              "ascendancy_start", "ascendancy"}
SPRITE_KEYS = {"icon_active", "icon_inactive", "frame_unalloc", "frame_alloc", "frame_path"}


@pytest.mark.engine
def test_tree_layout_shape(engine_client, fixture_character):
    summary = engine_client.request("load_character", path=str(fixture_character))
    layout = engine_client.request("tree_layout")
    nodes = {n["id"]: n for n in layout["nodes"]}
    assert len(nodes) > 1000
    assert isinstance(layout["version"], str) and layout["orbit_radii"]
    for c in layout["connections"]:
        assert c["a"] in nodes and c["b"] in nodes
        if c["arc"] is not None:
            arc = c["arc"]
            assert set(arc) == {"cx", "cy", "r", "start", "end"} and arc["r"] > 0
            assert 0 < arc["end"] - arc["start"] <= math.pi + 1e-5  # canvas arc, clockwise
            for nid, angle in ((c["a"], arc["start"]), (c["b"], arc["end"])):
                ends = [(arc["cx"] + arc["r"] * math.cos(angle), arc["cy"] + arc["r"] * math.sin(angle))]
                ends.append((arc["cx"] + arc["r"] * math.cos(arc["start"] + arc["end"] - angle),
                             arc["cy"] + arc["r"] * math.sin(arc["start"] + arc["end"] - angle)))
                assert min(math.hypot(nodes[nid]["x"] - x, nodes[nid]["y"] - y) for x, y in ends) < 1
    assert any(c["arc"] for c in layout["connections"])
    assert {n["ascendancy"] for n in nodes.values()} <= {None, summary["ascendancy"]}
    b = layout["bounds"]
    for n in nodes.values():
        assert b["min_x"] <= n["x"] <= b["max_x"] and b["min_y"] <= n["y"] <= b["max_y"]
        assert n["type"] in TREE_TYPES
        assert set(n["sprites"]) == SPRITE_KEYS
        assert isinstance(n["stats"], list)
    assert sum(n["class_start"] for n in nodes.values()) >= 1
    notable = next(n for n in nodes.values() if n["type"] == "notable" and n["ascendancy"] is None)
    assert notable["sprites"]["icon_active"] == "skills|" + notable["icon"]
    assert notable["sprites"]["icon_inactive"] == "skills-disabled|" + notable["icon"]
    assert notable["sprites"]["frame_alloc"].endswith("|NotableFrameAllocated")
    groups = {g["id"] for g in layout["groups"]}
    assert {n["group"] for n in nodes.values()} <= groups


@pytest.mark.engine
def test_tree_state_matches_character(engine_client, fixture_character):
    summary = engine_client.request("load_character", path=str(fixture_character))
    state = engine_client.request("tree_state")
    assert state["allocated"] and state["class_start"] in state["allocated"]
    assert state["ascendancy"] == summary["ascendancy"]
    assert 0 < state["points_used"] <= len(state["allocated"])
    assert state["points_total"] is None or state["points_total"] >= state["points_used"]
    for key in ("allocated_notables", "allocated_keystones"):
        assert all(isinstance(n, str) and n for n in state[key])
    assert state["allocated_notables"] == sorted(state["allocated_notables"])
    assert state["tree_version"] == "1_0"
    assert engine_client.request("tree_layout")["version"] == state["tree_version"]


@pytest.mark.engine
def test_tree_eval_add_matches_passive_eval(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    before = engine_client.request("stats")
    cand = max(engine_client.request("passive_candidates", max_points=3), key=lambda c: c["points"])
    result = engine_client.request("tree_eval", node_id=cand["target_id"])
    assert result["status"] == "add" and result["node_id"] == cand["target_id"]
    assert result["path_ids"] == list(reversed(cand["nodes"]))
    assert result["path_names"] == list(reversed(cand["node_names"]))
    assert result["points"] == cand["points"]
    assert result["before"] == before
    expected = engine_client.request("passive_eval", nodes=cand["nodes"])
    assert result["after"]["combined_dps"] == pytest.approx(expected["combined_dps"], abs=1e-6)
    assert engine_client.request("stats") == before


@pytest.mark.engine
def test_tree_eval_allocated_and_unreachable(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    before = engine_client.request("stats")
    state = engine_client.request("tree_state")
    layout = engine_client.request("tree_layout")
    types = {n["id"]: n["type"] for n in layout["nodes"]}
    picked = next(i for i in state["allocated"] if types.get(i) in ("normal", "notable"))
    alloc = engine_client.request("tree_eval", node_id=picked)
    assert alloc["status"] == "allocated" and alloc["path_ids"] == [] and alloc["points"] == 0
    assert alloc["after"] is not None and alloc["before"] == before
    start = engine_client.request("tree_eval", node_id=state["class_start"])
    assert start["status"] == "allocated" and start["after"] is None
    tree = json.loads((engine_client.runtime_dir / "TreeData" / layout["version"] / "tree.json")
                      .read_text(encoding="utf-8"))
    other = next(int(i) for i, n in tree["nodes"].items()
                 if n.get("ascendancyName") and int(i) not in types)
    far = engine_client.request("tree_eval", node_id=other)
    assert far["status"] == "unreachable" and far["after"] is None and far["path_ids"] == []
    assert far["before"] == before
    assert engine_client.request("stats") == before


@pytest.mark.engine
def test_tree_eval_unknown_node_errors(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    with pytest.raises(EngineError, match="unknown passive node"):
        engine_client.request("tree_eval", node_id=999999999)
    with pytest.raises(EngineError):
        engine_client.request("tree_eval")
    assert engine_client.request("ping") == "pong"


def _runtime_tree(engine_client, layout):
    path = engine_client.runtime_dir / "TreeData" / layout["version"] / "tree.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.engine
def test_tree_eval_allocated_reports_dependents(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    before = engine_client.request("stats")
    state = engine_client.request("tree_state")
    types = {n["id"]: n["type"] for n in engine_client.request("tree_layout")["nodes"]}
    allocated = set(state["allocated"])
    leaf = None
    mid = None
    for node_id in state["allocated"]:
        if types.get(node_id) not in ("normal", "attribute", "notable"):
            continue
        result = engine_client.request("tree_eval", node_id=node_id)
        assert result["status"] == "allocated"
        assert node_id not in result["depends_ids"] and set(result["depends_ids"]) <= allocated
        if result["depends_ids"] and mid is None:
            mid = result
        if not result["depends_ids"] and leaf is None:
            leaf = result
        if mid and leaf:
            break
    assert mid is not None and leaf is not None
    assert mid["after_with_dependents"] is not None
    assert set(mid["after_with_dependents"]) == set(before)
    assert leaf["after_with_dependents"] is None
    assert engine_client.request("stats") == before


@pytest.mark.engine
def test_tree_eval_granted_passives(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    granted = engine_client.request("tree_state")["granted"]
    if not granted:
        pytest.skip("fixture has no item-granted passives (code-level guard only)")
    result = engine_client.request("tree_eval", node_id=granted[0])
    assert result["status"] == "granted" and result["after"] is not None


@pytest.mark.engine
def test_tree_layout_class_art(engine_client, fixture_character):
    import re

    engine_client.request("load_character", path=str(fixture_character))
    layout = engine_client.request("tree_layout")
    tree = _runtime_tree(engine_client, layout)
    keys = set()
    for file, coords in tree["ddsCoords"].items():
        base = re.split(r"_\d", file, maxsplit=1)[0]
        keys.update(f"{base}|{name}" for name in coords)
    art = layout["class_art"]
    assert len(art) >= 2  # class background + tree centre, plus the ascendancy's
    for a in art:
        assert set(a) == {"key", "x", "y", "w", "h"} and a["w"] > 0 and a["h"] > 0
        assert a["key"] in keys
    assert "ascendancy-background|ClassesAssassin" in {a["key"] for a in art}


@pytest.mark.engine
def test_tree_layout_arc_centres_follow_pob(engine_client, fixture_character):
    engine_client.request("load_character", path=str(fixture_character))
    layout = engine_client.request("tree_layout")
    tree = _runtime_tree(engine_client, layout)
    orbit_of = {(int(i), c["id"]): c["orbit"] for i, n in tree["nodes"].items()
                for c in n.get("connections", [])}
    nodes = {n["id"]: n for n in layout["nodes"]}
    groups = {g["id"]: g for g in layout["groups"]}
    same, cross = 0, 0
    for c in layout["connections"]:
        arc, a, b = c["arc"], nodes[c["a"]], nodes[c["b"]]
        orbit = orbit_of.get((c["a"], c["b"]))
        if arc is None or orbit is None:
            continue
        if orbit == 0:
            assert a["group"] == b["group"] and a["orbit"] == b["orbit"]
            g = groups[a["group"]]
            assert abs(arc["cx"] - g["x"]) < 1e-6 and abs(arc["cy"] - g["y"]) < 1e-6
            same += 1
        else:
            dx, dy = b["x"] - a["x"], b["y"] - a["y"]
            mx, my = a["x"] + dx / 2, a["y"] + dy / 2
            side = (arc["cx"] - mx) * dy - (arc["cy"] - my) * dx
            assert side * orbit > 0  # PoB: centre = mid + perp * (dy, -dx) / dist, sign(perp) = sign(orbit)
            cross += 1
    assert same > 100 and cross > 100
