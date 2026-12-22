import contextlib
import threading
import time

import pytest

from poe2_advisor.analysis.pairings import CONDITIONS, analyze_pairings
from poe2_advisor.config import AppConfig
from poe2_advisor.engine.client import EngineTimeout
from poe2_advisor.models import Gem, SkillGroup, Stats

BASE = Stats(total_dps=100.0, combined_dps=100.0, total_ehp=1000.0, life=500.0,
             energy_shield=50.0, evasion=300.0)


def stats(dps):
    return {"total_dps": dps, "combined_dps": dps, "total_ehp": 1000.0, "life": 500.0,
            "energy_shield": 50.0, "evasion": 300.0, "warnings": []}


def gem(gid, name, tier, tags):
    return {"gem_id": gid, "name": name, "tier": tier, "tags": sorted(tags)}


GEMS = [gem("sp", "Spark", 1, ["lightning", "spell"]),
        gem("ar", "Arc", 3, ["lightning", "spell"]),
        gem("ci", "Chain Lightning", 5, ["lightning", "spell"]),
        gem("hi", "Highest", 14, ["lightning", "spell"]),
        gem("fb", "Fireball", 1, ["fire", "spell"]),
        gem("ib", "Ice Bolt", 1, ["cold", "spell"])]


class FakeEngine:
    def __init__(self, gains, gems=GEMS, fail_on=None):
        self.gains, self.gems, self.fail_on = gains, gems, fail_on
        self.calls = []

    def exclusive(self):
        return contextlib.nullcontext()

    def request(self, cmd, timeout=None, **args):
        self.calls.append((cmd, args))
        if cmd == "set_condition":
            if args["value"] and args["var"] == self.fail_on:
                raise RuntimeError("boom")
            return stats(100.0 + (self.gains.get(args["var"], 0.0) if args["value"] else 0.0))
        if cmd == "skill_gems":
            return self.gems
        raise AssertionError(cmd)


def owned(*names_ids):
    gems = [Gem(n, i, False, True, 1, None) for n, i in names_ids]
    gems.append(Gem("Support", "sup", True, True, 1, None))
    return [SkillGroup(1, "x", gems, 100.0, None)]


def test_condition_reset_after_measure():
    eng = FakeEngine({"conditionEnemyShocked": 20.0})
    analyze_pairings(eng, BASE, [], 100, AppConfig())
    sets = [(a["var"], a["value"]) for c, a in eng.calls if c == "set_condition"]
    assert len(sets) == 2 * len(CONDITIONS)
    for i in range(0, len(sets), 2):
        assert sets[i][1] is True and sets[i + 1] == (sets[i][0], False)


def test_condition_reset_even_on_error():
    eng = FakeEngine({}, fail_on="conditionEnemyChilled")
    with pytest.raises(RuntimeError):
        analyze_pairings(eng, BASE, [], 100, AppConfig())
    assert eng.calls[-1][1] == {"var": "conditionEnemyChilled", "value": False}


def test_owned_skills_listed_first():
    eng = FakeEngine({"conditionEnemyShocked": 20.0})
    opts = analyze_pairings(eng, BASE, owned(("Highest", "hi")), 100, AppConfig())
    assert len(opts) == 1 and opts[0].measured
    assert opts[0].condition_label == "ศัตรูติด Shock"
    assert opts[0].dps_pct == pytest.approx(20.0)
    assert opts[0].candidate_skills == ["(มีแล้ว) Highest", "Chain Lightning", "Arc", "Spark"]


def test_candidates_capped_and_tier_limited():
    many = [gem(f"g{i}", f"G{i}", 1, ["lightning"]) for i in range(8)]
    eng = FakeEngine({"conditionEnemyShocked": 20.0}, gems=GEMS + many)
    opts = analyze_pairings(eng, BASE, owned(("Highest", "hi")), 1, AppConfig())
    cands = opts[0].candidate_skills
    assert len(cands) == 5 and cands[0] == "(มีแล้ว) Highest"
    assert "Arc" not in cands and "Chain Lightning" not in cands  # tier above level-1 cap


def test_small_gains_dropped_and_top_four():
    gains = {"conditionEnemyShocked": 0.5, "conditionEnemyChilled": 10.0,
             "conditionEnemyIgnited": 30.0, "conditionEnemyPoisoned": 5.0,
             "conditionEnemyBleeding": 4.0, "conditionEnemyDazed": 3.0}
    opts = analyze_pairings(FakeEngine(gains), BASE, [], 100, AppConfig())
    assert [o.condition_label for o in opts] == [
        "ศัตรูติด Ignite", "ศัตรูติด Chill", "ศัตรูติด Poison", "ศัตรูติด Bleed"]


def test_empty_tags_condition_kept_without_candidates():
    opts = analyze_pairings(FakeEngine({"conditionEnemyBlinded": 15.0}), BASE, [], 100, AppConfig())
    assert [(o.condition_label, o.candidate_skills) for o in opts] == [("ศัตรูติด Blind", [])]


@pytest.mark.engine
def test_real_skill_gems_and_pairings(engine_client, fixture_character):
    from poe2_advisor.engine.client import default_main_skill

    engine_client.request("load_character", path=str(fixture_character))
    groups = [SkillGroup(**{**g, "gems": [Gem(**x) for x in g["gems"]]})
              for g in engine_client.request("list_skills")]
    engine_client.request("set_main_skill", index=default_main_skill(groups))
    gems = engine_client.request("skill_gems", max_tier=99)
    assert gems and all(g["tier"] >= 1 and "support" not in g["tags"] for g in gems)
    assert all(g["tags"] == sorted(g["tags"]) for g in gems)
    before = engine_client.request("stats")
    opts = analyze_pairings(engine_client, Stats(**before), groups, 100, AppConfig())
    assert all(o.measured and o.dps_pct > 1 for o in opts)
    assert engine_client.request("stats") == before  # conditions left switched off


class LockingEngine(FakeEngine):
    """Serialises requests like EngineClient; another thread probes the engine while
    the first condition is switched on."""

    def __init__(self, gains):
        super().__init__(gains)
        self._lock = threading.RLock()
        self.conditions = set()
        self.seen = []
        self.probe = None

    def exclusive(self):
        return self._lock

    def request(self, cmd, timeout=None, **args):
        with self._lock:
            if cmd == "probe":
                self.calls.append((cmd, args))
                self.seen.append(set(self.conditions))
                return {}
            if cmd == "set_condition":
                (self.conditions.add if args["value"] else self.conditions.discard)(args["var"])
                if args["value"] and self.probe is None:
                    self.probe = threading.Thread(target=self.request, args=("probe",))
                    self.probe.start()
                    time.sleep(0.1)  # the probe would run now if the lock were free
            return super().request(cmd, timeout, **args)


def test_other_threads_wait_until_the_condition_is_restored():
    eng = LockingEngine({})
    analyze_pairings(eng, BASE, [], 100, AppConfig())
    eng.probe.join(5)
    assert eng.seen == [set()]
    first = next(i for i, (c, _) in enumerate(eng.calls) if c == "set_condition")
    assert eng.calls[first + 1][0] == "set_condition"  # nothing slipped in between


class TimeoutEngine(FakeEngine):
    """The condition request times out `timeouts` times (the client restarts the worker)."""

    def __init__(self, gains, timeouts, on_var="conditionEnemyShocked"):
        super().__init__(gains)
        self.timeouts, self.on_var = timeouts, on_var

    def request(self, cmd, timeout=None, **args):
        if cmd == "set_condition" and args["value"] and args["var"] == self.on_var \
                and self.timeouts > 0:
            self.timeouts -= 1
            self.calls.append((cmd, args))
            raise EngineTimeout("slow")
        return super().request(cmd, timeout, **args)


def test_one_timeout_is_retried():
    eng = TimeoutEngine({"conditionEnemyShocked": 20.0}, timeouts=1)
    opts = analyze_pairings(eng, BASE, [], 100, AppConfig())
    assert [o.condition_label for o in opts] == ["ศัตรูติด Shock"]
    shocked = [a["value"] for c, a in eng.calls
               if c == "set_condition" and a["var"] == "conditionEnemyShocked"]
    assert shocked == [True, False, True, False]  # whole on/off pair again


def test_second_timeout_propagates():
    eng = TimeoutEngine({}, timeouts=2)
    with pytest.raises(EngineTimeout):
        analyze_pairings(eng, BASE, [], 100, AppConfig())
    assert eng.calls[-1] == ("set_condition", {"var": "conditionEnemyShocked", "value": False})
