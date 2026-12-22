import json

import pytest

from poe2_advisor.analysis.supports import Blacklist, analyze_supports
from poe2_advisor.config import AppConfig
from poe2_advisor.engine.client import EngineTimeout
from poe2_advisor.models import Gem, SkillGroup


def gem(name, support=True, family=None, tier=1):
    return Gem(name, "id_" + name, support, True, tier, family)


def group(index, label, gems, slots=None):
    return SkillGroup(index, label, gems, 100.0, slots)


class FakeEngine:
    def __init__(self, base=100.0, removes=None, adds=None, candidates=(), group_dps=None,
                 hang=()):
        self.base, self.removes, self.adds = base, removes or {}, adds or {}
        self.candidates, self.gdps, self.hang = list(candidates), group_dps or {}, set(hang)
        self.calls = []

    def request(self, cmd, timeout=None, **args):
        self.calls.append((cmd, args))
        if cmd == "group_dps":
            return self.gdps.get(args["group"], self.base)
        if cmd == "support_candidates":
            return self.candidates
        if cmd == "support_remove":
            return {"combined_dps": self.removes[(args["group"], args["gem_index"])]}
        if cmd == "support_add":
            if args["gem_id"] in self.hang:
                raise EngineTimeout("hang")
            return {"combined_dps": self.adds[args["gem_id"]]}
        raise AssertionError(cmd)


def cand(name, family=None, tier=1, lineage=False):
    return {"gem_id": "id_" + name, "name": name, "tier": tier, "family": family,
            "lineage": lineage}


@pytest.fixture
def bl(tmp_path):
    return Blacklist(tmp_path / "hang_blacklist.json")


def run(engine, groups, bl, level=50):
    return analyze_supports(engine, groups, 1, level, AppConfig(), bl)


def test_conflict_flagged_when_removal_raises_dps(bl):
    g = group(1, "Fireball", [gem("Fireball", False), gem("Bad")])
    eng = FakeEngine(removes={(1, 2): 120.0})
    opts = run(eng, [g], bl)
    assert len(opts) == 1 and opts[0].kind == "remove" and opts[0].conflict
    assert opts[0].pct == pytest.approx(20.0)


def test_zero_base_dps_has_no_percent(bl):
    g = group(1, "Fireball", [gem("Fireball", False), gem("Bad")])
    eng = FakeEngine(base=0.0, removes={(1, 2): 10.0}, candidates=[cand("New")],
                     adds={"id_New": 5.0})
    opts = run(eng, [g], bl)
    assert opts and all(o.pct is None for o in opts)


def test_hung_candidate_is_blacklisted_and_skipped(bl, tmp_path):
    g = group(1, "Fireball", [gem("Fireball", False)])
    eng = FakeEngine(candidates=[cand("Hang"), cand("Good")], adds={"id_Good": 150.0},
                     hang=["id_Hang"])
    opts = run(eng, [g], bl)
    assert [o.gem_name for o in opts] == ["Good"]
    assert "id_Hang" in json.loads((tmp_path / "hang_blacklist.json").read_text())
    eng2 = FakeEngine(candidates=[cand("Hang"), cand("Good")], adds={"id_Good": 150.0},
                      hang=["id_Hang"])
    run(eng2, [g], Blacklist(tmp_path / "hang_blacklist.json"))
    assert not any(c[0] == "support_add" and c[1]["gem_id"] == "id_Hang" for c in eng2.calls)


def test_move_from_reported_for_same_family(bl):
    main = group(1, "Fireball", [gem("Fireball", False)])
    other = group(2, "Spark", [gem("Spark", False), gem("Chain", family="chain")])
    eng = FakeEngine(candidates=[cand("Chain", family="chain")], adds={"id_Chain": 130.0},
                     group_dps={2: 200.0}, removes={(2, 2): 150.0})
    opts = run(eng, [main, other], bl)
    assert opts[0].move_from == "Spark"
    assert opts[0].move_from_loss_pct == pytest.approx(25.0)


def test_swap_when_slots_full(bl):
    sup = [gem(f"S{i}", family=f"f{i}") for i in range(1, 6)]
    g = group(1, "Fireball", [gem("Fireball", False)] + sup)
    removes = {(1, p): 100.0 - p for p in range(2, 7)}  # removing S1 (pos 2) costs least
    eng = FakeEngine(removes=removes, candidates=[cand("New", family="n")],
                     adds={"id_New": 140.0})
    opts = run(eng, [g], bl)
    assert opts[0].kind == "swap" and opts[0].replaces == "S1"
    assert ("support_add", {"group": 1, "gem_id": "id_New", "replace_index": 2}) in eng.calls


def test_same_family_forces_swap_even_with_free_slot(bl):
    g = group(1, "Fireball", [gem("Fireball", False), gem("Brutality II", family="brut")])
    eng = FakeEngine(removes={(1, 2): 90.0}, candidates=[cand("Brutality I", family="brut")],
                     adds={"id_Brutality I": 120.0})
    opts = run(eng, [g], bl)
    assert opts[0].kind == "swap" and opts[0].replaces == "Brutality II"


def test_tier_limit_passed_to_engine(bl):
    g = group(1, "Fireball", [gem("Fireball", False)])
    eng = FakeEngine()
    run(eng, [g], bl, level=35)
    # default table {16: 2, 33: 3}: level 35 -> 3 (the brief's "2" disagrees with the table)
    assert ("support_candidates", {"group": 1, "max_tier": 3}) in eng.calls
    eng = FakeEngine()
    run(eng, [g], bl, level=20)
    assert ("support_candidates", {"group": 1, "max_tier": 2}) in eng.calls
