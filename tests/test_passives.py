import pytest

from poe2_advisor.analysis.passives import analyze_passives
from poe2_advisor.models import Stats

BASE = Stats(total_dps=100.0, combined_dps=100.0, total_ehp=1000.0, life=500.0,
             energy_shield=50.0, evasion=300.0)


def stats(dps=100.0, ehp=1000.0, life=500.0, es=50.0, evasion=300.0):
    return {"total_dps": dps, "combined_dps": dps, "total_ehp": ehp, "life": life,
            "energy_shield": es, "evasion": evasion, "warnings": []}


def cand(name, ids):
    return {"target_id": ids[0], "target_name": name, "nodes": list(ids),
            "node_names": [f"{name} path {i}" for i in range(len(ids))], "points": len(ids)}


class FakeEngine:
    def __init__(self, candidates, results):
        self.candidates, self.results = candidates, results
        self.calls = []

    def request(self, cmd, timeout=None, **args):
        self.calls.append((cmd, args))
        if cmd == "passive_candidates":
            return self.candidates
        if cmd == "passive_eval":
            return self.results[tuple(args["nodes"])]
        raise AssertionError(cmd)


def test_ranks_by_gain_per_point():
    eng = FakeEngine([cand("Big", [1, 2, 3]), cand("Small", [4])],
                     {(1, 2, 3): stats(dps=112.0), (4,): stats(dps=105.0)})
    opts = analyze_passives(eng, BASE, max_points=3)
    damage = [o for o in opts if o.kind == "damage"]
    assert [o.target_name for o in damage] == ["Small", "Big"]
    assert damage[0].dps_pct == pytest.approx(5.0) and damage[0].points == 1
    assert damage[1].dps_pct == pytest.approx(12.0) and damage[1].points == 3
    assert ("passive_candidates", {"max_points": 3}) in eng.calls


def test_returns_damage_and_defence_options():
    eng = FakeEngine(
        [cand("Dmg1", [1]), cand("Dmg2", [2]), cand("Dmg3", [3]), cand("Def1", [4]),
         cand("Def2", [5, 6]), cand("Both", [7])],
        {(1,): stats(dps=110.0), (2,): stats(dps=104.0), (3,): stats(dps=101.0),
         (4,): stats(ehp=1100.0, life=560.0), (5, 6): stats(ehp=1150.0, es=90.0, evasion=350.0),
         (7,): stats(dps=120.0, ehp=1300.0)})
    opts = analyze_passives(eng, BASE)
    assert [(o.target_name, o.kind) for o in opts] == [
        ("Both", "damage"), ("Dmg1", "damage"), ("Def1", "defence")]
    both, _, def1 = opts
    assert both.ehp_pct == pytest.approx(30.0)
    assert def1.dps_pct == pytest.approx(0.0)
    assert def1.life_delta == pytest.approx(60.0)
    assert def1.node_names == ["Def1 path 0"]
    assert def1.es_delta == 0 and def1.evasion_delta == 0


def test_defence_ranked_per_point_and_no_gain_dropped():
    eng = FakeEngine([cand("Def2", [5, 6]), cand("Def1", [4]), cand("Nothing", [8])],
                     {(4,): stats(ehp=1050.0), (5, 6): stats(ehp=1080.0, es=90.0),
                      (8,): stats()})
    opts = analyze_passives(eng, BASE)
    assert [(o.target_name, o.kind) for o in opts] == [("Def1", "defence"), ("Def2", "defence")]
    assert opts[1].es_delta == pytest.approx(40.0)


def test_zero_base_has_no_percent():
    base = Stats(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    eng = FakeEngine([cand("A", [1])], {(1,): stats(dps=5.0, ehp=5.0)})
    assert analyze_passives(eng, base) == []


@pytest.mark.engine
def test_real_passives_nonempty(engine_client, fixture_character):
    from poe2_advisor.engine.client import default_main_skill
    from poe2_advisor.models import Gem, SkillGroup

    engine_client.request("load_character", path=str(fixture_character))
    groups = [SkillGroup(**{**g, "gems": [Gem(**x) for x in g["gems"]]})
              for g in engine_client.request("list_skills")]
    engine_client.request("set_main_skill", index=default_main_skill(groups))
    before = engine_client.request("stats")
    cands = engine_client.request("passive_candidates", max_points=3)
    assert cands and all(1 <= c["points"] <= 3 for c in cands)
    assert all(len(c["nodes"]) == c["points"] == len(c["node_names"]) for c in cands)
    opts = analyze_passives(engine_client, Stats(**before), max_points=3)
    assert opts
    assert all(o.points <= 3 for o in opts)
    assert engine_client.request("stats") == before  # passive_eval leaves the build untouched


def test_passive_options_carry_node_ids():
    eng = FakeEngine([cand("Big", [7, 8, 9]), cand("Def", [4])],
                     {(7, 8, 9): stats(dps=130.0), (4,): stats(ehp=1200.0)})
    opts = {o.target_name: o for o in analyze_passives(eng, BASE)}
    assert opts["Big"].node_ids == [7, 8, 9]
    assert opts["Def"].node_ids == [4]
    assert opts["Big"].to_dict()["node_ids"] == [7, 8, 9]
