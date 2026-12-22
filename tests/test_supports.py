import json

import pytest

from poe2_advisor.analysis.supports import MAX_PLAIN, Blacklist, analyze_supports
from poe2_advisor.config import AppConfig
from poe2_advisor.engine.client import EngineError, EngineTimeout
from poe2_advisor.models import Gem, SkillGroup, SupportOption


def gem(name, support=True, family=None, tier=1):
    return Gem(name, "id_" + name, support, True, tier, family)


def group(index, label, gems, slots=None):
    return SkillGroup(index, label, gems, 100.0, slots)


class FakeEngine:
    def __init__(self, base=100.0, removes=None, adds=None, candidates=(), group_dps=None,
                 hang=(), fail=()):
        self.base, self.removes, self.adds = base, removes or {}, adds or {}
        self.candidates, self.gdps, self.hang = list(candidates), group_dps or {}, set(hang)
        self.fail = set(fail)  # (cmd, group) pairs that answer ok:false
        self.calls = []

    def request(self, cmd, timeout=None, **args):
        self.calls.append((cmd, args))
        if (cmd, args.get("group")) in self.fail:
            raise EngineError("boom")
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


def cand(name, family=None, tier=1):
    return {"gem_id": "id_" + name, "name": name, "tier": tier, "family": family}


@pytest.fixture
def bl(tmp_path):
    return Blacklist(tmp_path / "hang_blacklist.json", "0.27.0")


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


def test_hung_candidate_is_skipped_after_two_timeouts_per_version(bl, tmp_path):
    path = tmp_path / "hang_blacklist.json"
    g = group(1, "Fireball", [gem("Fireball", False)])

    def engine():
        return FakeEngine(candidates=[cand("Hang"), cand("Good")], adds={"id_Good": 150.0},
                          hang=["id_Hang"])

    def tried(eng):
        return any(c[0] == "support_add" and c[1]["gem_id"] == "id_Hang" for c in eng.calls)

    opts = run(engine(), [g], bl)
    assert [o.gem_name for o in opts] == ["Good"] and bl.skipped == {"id_Hang"}
    assert json.loads(path.read_text()) == {"0.27.0": {"id_Hang": 1}}
    eng = engine()
    run(eng, [g], Blacklist(path, "0.27.0"))  # one timeout: tried again
    assert tried(eng)
    assert json.loads(path.read_text()) == {"0.27.0": {"id_Hang": 2}}
    eng, again = engine(), Blacklist(path, "0.27.0")
    assert [o.gem_name for o in run(eng, [g], again)] == ["Good"]
    assert not tried(eng) and again.skipped == {"id_Hang"}
    eng = engine()
    run(eng, [g], Blacklist(path, "0.28.0"))  # another PoB2 version: clean slate
    assert tried(eng)


def test_old_list_format_blacklist_is_ignored(tmp_path):
    path = tmp_path / "hang_blacklist.json"
    path.write_text('["id_Hang"]', encoding="utf-8")
    old = Blacklist(path, "0.27.0")
    assert not old.contains("id_Hang")
    old.add("id_Hang")
    old.add("id_Hang")
    assert Blacklist(path, "0.27.0").contains("id_Hang")


def test_full_known_sockets_give_swaps_only(bl):
    sup = [gem(f"S{i}", family=f"f{i}") for i in range(1, 4)]
    g = group(1, "Blade of Night", [gem("Blade of Night", False)] + sup, slots=3)
    removes = {(1, p): 100.0 - p for p in range(2, 5)}
    eng = FakeEngine(removes=removes, candidates=[cand("New", family="n"), cand("Other")],
                     adds={"id_New": 140.0, "id_Other": 130.0})
    opts = run(eng, [g], bl)
    assert [o.kind for o in opts] == ["swap", "swap"]
    assert all(o.replaces == "S1" and not o.needs_socket for o in opts)
    assert not any(c[0] == "support_add" and c[1]["replace_index"] is None for c in eng.calls)


def test_free_known_socket_adds_without_jewellers_note(bl):
    g = group(1, "Fireball", [gem("Fireball", False), gem("S1", family="f1")], slots=2)
    eng = FakeEngine(removes={(1, 2): 90.0}, candidates=[cand("New")], adds={"id_New": 140.0})
    opts = run(eng, [g], bl)
    assert opts[0].kind == "add" and not opts[0].needs_socket


def test_unknown_sockets_mark_adds_as_needing_a_socket(bl):
    g = group(1, "Fireball", [gem("Fireball", False)])  # slots=None: build XML source
    eng = FakeEngine(candidates=[cand("New")], adds={"id_New": 140.0})
    opts = run(eng, [g], bl)
    assert opts[0].kind == "add" and opts[0].needs_socket


def test_engine_errors_skip_only_that_piece(bl):
    main = group(1, "Fireball", [gem("Fireball", False), gem("Bad"), gem("Ok")])
    other = group(2, "Spark", [gem("Spark", False), gem("Chain", family="chain")])
    eng = FakeEngine(removes={(1, 2): 120.0, (1, 3): 90.0},
                     candidates=[cand("Chain", family="chain")], adds={"id_Chain": 130.0},
                     fail={("group_dps", 2)})
    opts = run(eng, [main, other], bl)
    added = next(o for o in opts if o.gem_name == "Chain")
    assert added.move_from is None and added.move_from_loss_pct is None

    class FailingRemove(FakeEngine):
        def request(self, cmd, timeout=None, **args):
            if cmd == "support_remove" and args["gem_index"] == 2:
                raise EngineTimeout("hung")
            return super().request(cmd, timeout, **args)

    eng = FailingRemove(removes={(1, 3): 120.0}, candidates=[cand("New")], adds={"id_New": 130.0})
    opts = run(eng, [main], bl)
    assert [(o.kind, o.gem_name) for o in opts] == [("add", "New"), ("remove", "Ok")]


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


def test_no_lineage_section(bl):
    g = group(1, "Fireball", [gem("Fireball", False), gem("Bad")])
    names = [f"C{i}" for i in range(MAX_PLAIN + 4)]
    eng = FakeEngine(removes={(1, 2): 120.0}, candidates=[cand(n) for n in names],
                     adds={f"id_{n}": 200.0 + i for i, n in enumerate(names)})
    opts = run(eng, [g], bl)
    assert len([o for o in opts if o.kind != "remove"]) == MAX_PLAIN
    assert any(o.kind == "remove" for o in opts)
    assert not hasattr(opts[0], "lineage")
    assert "lineage" not in SupportOption.__dataclass_fields__


def test_socketed_lineage_gem_still_gets_a_remove_option(bl):
    # support_candidates never offers lineage gems, but a socketed one is still measured.
    lineage = Gem("Rakiata's Flow", "Metadata/Items/Gems/SupportGemRakiatasFlow", True, True,
                  None, "RakiatasFlow")
    g = group(1, "Fireball", [gem("Fireball", False), lineage], slots=1)
    eng = FakeEngine(removes={(1, 2): 130.0}, candidates=[cand("Good")], adds={"id_Good": 140.0})
    opts = run(eng, [g], bl)
    remove = next(o for o in opts if o.kind == "remove")
    assert remove.gem_name == "Rakiata's Flow" and remove.conflict
    assert remove.pct == pytest.approx(30.0)
    swap = next(o for o in opts if o.kind == "swap")  # also the gem to swap out
    assert swap.gem_name == "Good" and swap.replaces == "Rakiata's Flow"
