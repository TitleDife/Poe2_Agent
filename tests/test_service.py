import contextlib
import json
import threading
import time

from pathlib import Path

import pytest

from conftest import write_manifest
from poe2_advisor.analysis import service as service_mod
from poe2_advisor.analysis.service import AnalysisService
from poe2_advisor.config import AppConfig
from poe2_advisor.engine.client import EngineError, EngineTimeout
from poe2_advisor.models import Explanation, PairingOption, PassiveOption, SupportOption
from poe2_advisor.watcher import FileWatcher

UNAVAILABLE = "ยังไม่มีคำอธิบาย (Claude Code ไม่พร้อม)"


def _gem(name, support=False):
    return {"name": name, "gem_id": "id_" + name, "is_support": support, "enabled": True,
            "tier": 1, "family": None}


def _groups(dps_a=100.0, dps_b=50.0):
    return [
        {"index": 1, "label": "Dagger Stab", "gems": [_gem("Dagger Stab")], "dps": 999.0,
         "support_slots": None},
        {"index": 2, "label": "Blade of Night", "gems": [_gem("Blade of Night"), _gem("Brutality", True)],
         "dps": dps_a, "support_slots": None},
        {"index": 3, "label": "Ice Strike", "gems": [_gem("Ice Strike")], "dps": dps_b,
         "support_slots": None},
    ]


def _stats(dps):
    return {"total_dps": dps, "combined_dps": dps, "total_ehp": 1000.0, "life": 500.0,
            "energy_shield": 0.0, "evasion": 300.0, "warnings": []}


class FakeEngine:
    """Answers the commands the service sends itself; analyzers are patched out."""

    def __init__(self, runtime_dir, config):
        self.runtime_dir = runtime_dir
        self.sent = []
        self.files = {}  # source path -> {"dps": float, "level": int, "gate": Event|None}
        self.loaded = []  # source paths, matched by content: the service sends a copy
        self.current = None
        self.started = False
        self.eval_gate = None  # Event: tree_eval waits on it (after eval_entered is set)
        self.tree_state_answer = {"allocated": [3, 1, 2], "granted": [], "points_used": 2,
                                  "allocated_notables": ["Heart of Ice"],
                                  "allocated_keystones": ["Chaos Inoculation"],
                                  "points_total": None, "class_start": 1, "ascendancy": None,
                                  "tree_version": "1_0"}
        self.layout_error = False
        self.eval_entered = threading.Event()

    def start(self):
        self.started = True
        return "0.27.0"

    def close(self):
        pass

    def exclusive(self):
        return contextlib.nullcontext()

    def request(self, cmd, timeout=None, **args):
        self.sent.append((cmd, args))
        if cmd in ("load_character", "load_build_xml"):
            source = self._source(args["path"])
            self.loaded.append(source)
            info = self.files.get(source, {"dps": 10.0, "level": 42})
            gate = info.get("gate")
            if gate is not None:
                gate.wait(5)
            self.current = info
            return {"class_name": "Shadow", "ascendancy": info.get("ascendancy"),
                    "level": info.get("level", 42)}
        if cmd == "list_skills":
            return _groups(self.current["dps"], self.current["dps"] / 2)
        if cmd == "stats":
            return _stats(self.current["dps"])
        if cmd in ("set_preset", "set_main_skill"):
            return {}
        if cmd == "tree_state":
            if "tree_state" in self.current:
                return self.current["tree_state"]
            return self.tree_state_answer
        if cmd == "tree_layout":
            if self.layout_error:
                raise EngineError("boom")
            version = self.current.get("tree_state", self.tree_state_answer)["tree_version"]
            return {"version": version, "ascendancy": self.current.get("ascendancy"), "nodes": [{"id": 1}], "connections": [], "groups": []}
        if cmd == "tree_eval":
            self.eval_entered.set()
            if self.eval_gate is not None:
                self.eval_gate.wait(5)
            if args["node_id"] == 404:
                raise EngineError("unknown passive node: 404")
            return {"node_id": args["node_id"], "status": "add", "points": 1,
                    "dps": self.current["dps"]}
        raise AssertionError(f"unexpected command {cmd}")

    def _source(self, path):
        body = Path(path).read_bytes()
        return next((p for p in self.files if Path(p).is_file() and Path(p).read_bytes() == body),
                    path)


class FakeExplainer:
    def __init__(self, available=True, answer=True, cache=None, status="ok", tree_summary=None):
        self.tree_summary = tree_summary
        self._available = available
        self.answer = answer
        self.cache = cache
        self.status = status
        self.calls = []
        self.available_calls = 0

    def available(self):
        self.available_calls += 1
        return self._available

    def cached(self, analysis_dict):
        return self.cache

    def explain_async(self, analysis_dict, on_done):
        self.calls.append(analysis_dict)
        if self.answer:
            threading.Thread(target=on_done, args=(Explanation(status=self.status, sections={
                "supports": [], "pairings": [], "passives": []},
                tree_summary=self.tree_summary),), daemon=True).start()


def _all_keys(obj):
    if isinstance(obj, dict):
        return set(obj) | {k for v in obj.values() for k in _all_keys(v)}
    if isinstance(obj, list):
        return {k for v in obj for k in _all_keys(v)}
    return set()


def _support(name):
    return SupportOption("add", name, "id_" + name, 1, None, 100, 120, 20.0, None, None, False)


def _passive(name):
    return PassiveOption(name, [name], 1, 5.0, 0.0, 0, 0, 0, "damage")


def _pairing(label):
    return PairingOption(label, 10.0, ["Ice Strike"], True)


@pytest.fixture
def patched(monkeypatch):
    calls = []
    monkeypatch.setattr(service_mod, "analyze_supports",
                        lambda engine, groups, main, level, config, bl: calls.append("supports")
                        or [_support("Brutality"), _support("Martial Tempo")])
    monkeypatch.setattr(service_mod, "analyze_passives",
                        lambda engine, base: calls.append("passives") or [_passive("Heartstopping")])
    monkeypatch.setattr(service_mod, "analyze_pairings",
                        lambda engine, base, owned, level, config: calls.append("pairings")
                        or [_pairing("ศัตรูติด Freeze")])
    return calls


class Harness:
    def __init__(self, tmp_path, explainer=None, version="0.27.0", prepare_assets=None, **cfg):
        self.root = tmp_path / "pob"
        write_manifest(self.root, version)
        (self.root / "poe_api_response.json").write_text("{}", encoding="utf-8")
        self.config = AppConfig(data_dir=tmp_path / "data", pob_install=self.root,
                                pob_builds=tmp_path / "builds", **cfg)
        self.published = []
        self.engines = []
        self.explainer = explainer or FakeExplainer()

        def factory(runtime_dir, config):
            eng = FakeEngine(runtime_dir, config)
            eng.files.update(self.files)
            self.engines.append(eng)
            return eng

        self.files = {str(self.root / "poe_api_response.json"): {"dps": 100.0, "level": 42}}
        self.assets_calls = []

        def assets(runtime, pob_version, data_dir):
            self.assets_calls.append((runtime, pob_version, data_dir))
            return tmp_path / "assets"

        self.service = AnalysisService(self.config, factory, self.explainer, self.published.append,
                                       prepare=lambda pob, config: tmp_path / "runtime",
                                       prepare_assets=prepare_assets or assets,
                                       watch_interval_s=0.05)

    @property
    def engine(self):
        return self.engines[0]

    def last(self):
        return self.published[-1]

    def wait(self, pred, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.published and pred(self.published[-1]):
                return self.published[-1]
            time.sleep(0.01)
        raise AssertionError(f"condition not reached; last state: {self.published[-1:]}")


@pytest.fixture
def harness(tmp_path, patched):
    made = []

    def make(**kw):
        h = Harness(tmp_path, **kw)
        made.append(h)
        return h

    yield make
    for h in made:
        h.service.stop()


def test_state_reports_missing_pob(tmp_path):
    missing = tmp_path / "nowhere"
    published = []
    svc = AnalysisService(AppConfig(data_dir=tmp_path / "d", pob_install=missing),
                          lambda *a: pytest.fail("engine must not start"), FakeExplainer(),
                          published.append)
    svc.start()
    svc.stop()
    assert published[-1]["status"] == "no_pob"
    assert published[-1]["warnings"] == [
        f"ไม่พบ Path of Building 2 ที่ {missing} แล้วเปิดโปรแกรมนี้ใหม่"]


def test_state_reports_outdated_pob(tmp_path):
    root = tmp_path / "pob"
    write_manifest(root, "0.26.3")
    published = []
    svc = AnalysisService(AppConfig(data_dir=tmp_path / "d", pob_install=root),
                          lambda *a: pytest.fail("engine must not start"), FakeExplainer(),
                          published.append)
    svc.start()
    svc.set_preset("mapping")
    svc.set_main_skill(1)
    svc.select_source("build", tmp_path / "x.xml")
    svc.stop()
    assert published[-1]["status"] == "outdated_pob"
    assert all(s["status"] != "loading" for s in published)
    assert published[-1]["warnings"] == [
        "PoB2 เวอร์ชันเก่าเกินไป (ต้อง 0.27.0 ขึ้นไป) แล้วเปิดโปรแกรมนี้ใหม่"]


def test_triggers_without_pob_keep_the_error(tmp_path):
    missing = tmp_path / "nowhere"
    published = []
    svc = AnalysisService(AppConfig(data_dir=tmp_path / "d", pob_install=missing),
                          lambda *a: pytest.fail("engine must not start"), FakeExplainer(),
                          published.append)
    svc.start()
    svc.set_preset("mapping")
    svc.select_source("build", tmp_path / "x.xml")
    assert svc.wait_idle(1)
    svc.stop()
    assert [s["status"] for s in published] == ["starting", "no_pob"]


def test_pending_update_says_restart(tmp_path):
    root = tmp_path / "pob"
    write_manifest(root, "0.27.0")
    write_manifest(root / "Update", "0.28.0")
    published = []
    svc = AnalysisService(AppConfig(data_dir=tmp_path / "d", pob_install=root),
                          lambda *a: pytest.fail("engine must not start"), FakeExplainer(),
                          published.append)
    svc.start()
    svc.stop()
    assert published[-1]["warnings"] == [
        "PoB2 มีอัปเดตค้าง — เปิด PoB2 แล้วกดอัปเดต แล้วเปิดโปรแกรมนี้ใหม่"]


def test_numbers_published_before_explanation(harness, patched):
    h = harness()
    h.service.start()
    final = h.wait(lambda s: s["explanation"]["status"] == "ok")
    states = h.published
    first_numbers = next(i for i, s in enumerate(states) if s["stats"] is not None)
    first_supports = next(i for i, s in enumerate(states) if s["supports"])
    first_passives = next(i for i, s in enumerate(states) if s["passives"])
    first_pairings = next(i for i, s in enumerate(states) if s["pairings"])
    first_ok = next(i for i, s in enumerate(states) if s["explanation"]["status"] == "ok")
    assert first_numbers < first_supports < first_passives < first_pairings < first_ok
    assert states[first_numbers]["supports"] == []
    assert states[first_numbers]["explanation"]["status"] == "pending"
    assert patched == ["supports", "passives", "pairings"]
    assert final["status"] == "ready"
    assert final["stats"]["combined_dps"] == 100.0
    assert final["main_skill"] == 2  # default: highest real skill, not Dagger Stab
    assert final["character"] == {"class_name": "Shadow", "ascendancy": None, "level": 42}
    assert final["source"] == "character"

    cmds = [c for c, _ in h.engine.sent]
    assert cmds[:5] == ["load_character", "set_preset", "list_skills", "set_main_skill", "stats"]
    assert h.engine.sent[1] == ("set_preset", {"preset": "boss"})
    assert h.engine.sent[3] == ("set_main_skill", {"index": 2})

    analysis = h.explainer.calls[0]
    assert "poe_api_response" not in json.dumps(analysis, ensure_ascii=False)
    assert "name" not in _all_keys(analysis) and "source" not in analysis
    assert analysis["character"] == {"class_name": "Shadow", "ascendancy": None, "level": 42}
    assert analysis["main_skill"] == "Blade of Night"


def test_newer_file_supersedes_running_analysis(harness, tmp_path):
    a, b = tmp_path / "a.xml", tmp_path / "b.xml"
    a.write_text("<a/>", encoding="utf-8")
    b.write_text("<b/>", encoding="utf-8")
    gate = threading.Event()
    h = harness()
    h.files[str(a)] = {"dps": 111.0, "level": 30, "gate": gate}
    h.files[str(b)] = {"dps": 222.0, "level": 31}
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    h.service.select_source("build", a)
    deadline = time.monotonic() + 5
    while str(a) not in h.engine.loaded:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    h.service.select_source("build", b)  # while a's load is still running
    gate.set()
    final = h.wait(lambda s: s["status"] == "ready" and s["stats"]
                   and s["stats"]["combined_dps"] == 222.0
                   and s["explanation"]["status"] == "ok")
    assert h.service.wait_idle(5)
    assert final["source"] == "build:b.xml"
    assert final["character"]["level"] == 31
    assert all(not s["stats"] or s["stats"]["combined_dps"] != 111.0 for s in h.published)
    assert h.last()["stats"]["combined_dps"] == 222.0


def test_watcher_waits_for_stable_file(tmp_path):
    f = tmp_path / "c.json"
    fired = []
    w = FileWatcher([f], fired.append, interval_s=10)
    w.poll()
    assert fired == []  # missing file: nothing to report
    f.write_text("{", encoding="utf-8")
    w.poll()
    assert fired == []  # first sighting of a new value
    with f.open("a", encoding="utf-8") as fh:
        fh.write('"a": 1')  # still being written
    w.poll()
    assert fired == []
    w.poll()
    assert fired == [f]  # unchanged for two polls
    w.poll()
    w.poll()
    assert fired == [f]  # fires once per change


def test_watcher_ignores_baseline(tmp_path):
    f = tmp_path / "c.json"
    f.write_text("{}", encoding="utf-8")
    fired = []
    w = FileWatcher([f], fired.append)
    w.poll()
    w.poll()
    assert fired == []


def test_character_file_change_triggers_analysis(harness):
    h = harness()
    h.service.start()
    h.wait(lambda s: s["status"] == "ready" and s["explanation"]["status"] == "ok")
    char = h.root / "poe_api_response.json"
    h.engine.files[str(char)] = {"dps": 300.0, "level": 43}
    char.write_text('{"changed": true}', encoding="utf-8")
    final = h.wait(lambda s: s["status"] == "ready" and s["stats"]["combined_dps"] == 300.0)
    assert final["character"]["level"] == 43


def test_best_is_first_option(harness, monkeypatch):
    h = harness()
    h.service.start()
    final = h.wait(lambda s: s["status"] == "ready")
    assert final["best"] == {"supports": 0, "pairings": 0, "passives": 0}
    assert final["supports"][0]["gem_name"] == "Brutality"

    monkeypatch.setattr(service_mod, "analyze_supports", lambda *a: [])
    monkeypatch.setattr(service_mod, "analyze_passives", lambda *a: [])
    monkeypatch.setattr(service_mod, "analyze_pairings", lambda *a: [])
    h.service.set_preset("mapping")
    final = h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping")
    assert final["best"] == {"supports": None, "pairings": None, "passives": None}


def test_trigger_interrupts_a_running_section(harness, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    real = service_mod.analyze_supports

    def slow_supports(engine, groups, main, level, config, bl):
        entered.set()
        while not release.is_set():  # a long section: one engine request after another
            engine.request("stats")
            time.sleep(0.01)
        return real(engine, groups, main, level, config, bl)

    monkeypatch.setattr(service_mod, "analyze_supports", slow_supports)
    h = harness()
    h.service.start()
    assert entered.wait(5)
    h.service.set_preset("mapping")
    shown = h.last()  # published synchronously by set_preset
    assert shown["status"] == "loading" and shown["preset"] == "mapping"
    try:
        deadline = time.monotonic() + 5
        while [c for c, _ in h.engine.sent].count("load_character") < 2:
            assert time.monotonic() < deadline, "next run waited for the section to finish"
            time.sleep(0.01)
        assert not release.is_set()
        assert h.engine.sent[[i for i, (c, _) in enumerate(h.engine.sent)
                              if c == "load_character"][1] + 1] == ("set_preset", {"preset": "mapping"})
    finally:
        release.set()
    final = h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping")
    assert all("วิเคราะห์ Support ไม่สำเร็จ" not in s["warnings"] for s in h.published)
    assert final["warnings"] == []


def test_user_triggers_are_announced_at_once(harness, tmp_path):
    h = harness()
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    h.service.wait_idle(5)
    build = tmp_path / "x.xml"
    build.write_text("<x/>", encoding="utf-8")
    h.service.select_source("build", build)
    assert h.last()["status"] == "loading" and h.last()["source"] == "build:x.xml"
    h.wait(lambda s: s["status"] == "ready")
    h.service.wait_idle(5)
    h.service.set_main_skill(3)
    assert h.last()["status"] == "loading" and h.last()["main_skill"] == 3


def test_failed_section_is_a_warning(harness, monkeypatch):
    def boom(*a):
        raise EngineTimeout("hung")

    monkeypatch.setattr(service_mod, "analyze_supports", boom)
    h = harness()
    h.service.start()
    final = h.wait(lambda s: s["status"] == "ready")
    assert final["warnings"] == ["วิเคราะห์ Support ไม่สำเร็จ"]
    assert final["supports"] == [] and final["best"]["supports"] is None
    assert final["passives"] and final["pairings"]


def test_load_failure_sets_error(harness):
    h = harness()
    (h.root / "poe_api_response.json").unlink()
    h.service.start()
    final = h.wait(lambda s: s["status"] == "error")
    assert final["warnings"] and final["stats"] is None


def test_main_skill_is_remembered_per_level_band(harness, tmp_path):
    h = harness()
    h.service.start()
    h.wait(lambda s: s["status"] == "ready" and s["main_skill"] == 2)
    h.service.set_main_skill(3)
    final = h.wait(lambda s: s["status"] == "ready" and s["main_skill"] == 3)
    assert ("set_main_skill", {"index": 3}) in h.engine.sent
    prefs = json.loads((h.config.data_dir / "prefs.json").read_text(encoding="utf-8"))
    assert prefs == {"Shadow|None|4": {"index": 3, "label": "Ice Strike"}}
    assert final["main_skill"] == 3

    # A changed label at that index is not reused.
    prefs["Shadow|None|4"]["label"] = "Something Else"
    (h.config.data_dir / "prefs.json").write_text(json.dumps(prefs), encoding="utf-8")
    h.service.set_preset("boss")
    final = h.wait(lambda s: s["status"] == "ready" and s["main_skill"] == 2)


def test_preset_sent_after_every_load(harness):
    h = harness()
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    h.service.set_preset("mapping")
    h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping")
    loads = [i for i, (c, _) in enumerate(h.engine.sent) if c.startswith("load_")]
    assert len(loads) == 2
    assert h.engine.sent[loads[1] + 1] == ("set_preset", {"preset": "mapping"})
    with pytest.raises(ValueError):
        h.service.set_preset("nope")


def test_explainer_unavailable_is_published(harness):
    h = harness(explainer=FakeExplainer(available=False))
    h.service.start()
    final = h.wait(lambda s: s["explanation"]["status"] == "unavailable")
    assert final["explanation"]["message"] == UNAVAILABLE
    assert h.explainer.calls == []


def test_cached_explanation_shown_even_when_claude_is_unavailable(harness):
    cached = Explanation(status="ok", sections={"supports": [{"title": "t"}]})
    h = harness(explainer=FakeExplainer(available=False, cache=cached))
    h.service.start()
    final = h.wait(lambda s: s["explanation"]["status"] == "ok")
    assert final["explanation"]["sections"] == {"supports": [{"title": "t"}]}
    assert h.explainer.available_calls == 0 and h.explainer.calls == []


def test_claude_availability_checked_once_until_a_call_fails(harness):
    h = harness()
    h.service.start()
    h.wait(lambda s: s["status"] == "ready" and s["explanation"]["status"] == "ok")
    h.service.set_preset("mapping")
    h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping" and s["explanation"]["status"] == "ok")
    assert h.explainer.available_calls == 1 and len(h.explainer.calls) == 2
    h.explainer.status = "unavailable"
    h.service.set_preset("boss")
    h.wait(lambda s: s["status"] == "ready" and s["preset"] == "boss" and s["explanation"]["status"] == "unavailable")
    h.explainer.status = "ok"
    h.service.set_preset("mapping")
    h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping" and s["explanation"]["status"] == "ok")
    assert h.explainer.available_calls == 2  # re-checked after the failed call


def test_engine_gets_an_ascii_copy_of_a_thai_named_source(harness, tmp_path):
    h = harness()
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    h.service.wait_idle(5)
    build = tmp_path / "บิลด์ทดสอบ" / "ชาโดว์.xml"
    build.parent.mkdir()
    build.write_text("<thai/>", encoding="utf-8")
    h.files[str(build)] = {"dps": 77.0, "level": 40}
    h.engine.files[str(build)] = h.files[str(build)]
    h.service.select_source("build", build)
    final = h.wait(lambda s: s["status"] == "ready" and s["stats"]["combined_dps"] == 77.0)
    assert final["source"] == "build:ชาโดว์.xml"
    sent = [a["path"] for c, a in h.engine.sent if c == "load_build_xml"]
    assert sent == [str(h.config.data_dir / "current_source.xml")] and sent[0].isascii()
    chars = [a["path"] for c, a in h.engine.sent if c == "load_character"]
    assert chars and set(chars) == {str(h.config.data_dir / "current_source.json")}
    assert (h.config.data_dir / "current_source.xml").read_text(encoding="utf-8") == "<thai/>"


def test_hung_supports_are_reported(harness, monkeypatch):
    def hanging_supports(engine, groups, main, level, config, bl):
        bl.skipped.update({"id_A", "id_B"})
        return []

    monkeypatch.setattr(service_mod, "analyze_supports", hanging_supports)
    h = harness()
    h.service.start()
    final = h.wait(lambda s: s["status"] == "ready")
    assert final["warnings"] == ["ข้าม support ที่คำนวณค้าง 2 ตัว"]
    assert h.service.blacklist.version == "0.27.0"


def test_silent_explainer_times_out(harness):
    h = harness(explainer=FakeExplainer(answer=False), claude_timeout_s=-29.8)
    h.service.start()
    final = h.wait(lambda s: s["explanation"]["status"] == "unavailable")
    assert final["explanation"]["message"] == UNAVAILABLE
    assert len(h.explainer.calls) == 1


@pytest.mark.engine
def test_real_service_end_to_end(fixture_character, tmp_path):
    import shutil

    from poe2_advisor.engine.client import EngineClient
    from poe2_advisor.paths import discover_pob, version_ok
    from poe2_advisor.runtime import prepare_runtime

    real = AppConfig()
    pob = discover_pob(real)
    if pob is None or not version_ok(pob.version):
        pytest.skip("PoB2 >= 0.27.0 not installed")
    runtime = prepare_runtime(pob, real)
    root = tmp_path / "pob"  # stand-in install: real version, fixture as the character file
    write_manifest(root, pob.version)
    shutil.copyfile(fixture_character, root / "poe_api_response.json")
    published = []
    svc = AnalysisService(AppConfig(data_dir=tmp_path / "data", pob_install=root),
                          EngineClient, FakeExplainer(), published.append,
                          prepare=lambda p, c: runtime, prepare_assets=lambda r, v, d: None)
    try:
        svc.start()
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            if published and (published[-1]["status"] == "error"
                              or published[-1]["explanation"]["status"] == "ok"):
                break
            time.sleep(0.5)
        final = published[-1]
        assert final["status"] == "ready", final["warnings"]
        assert final["stats"]["combined_dps"] > 0
        assert final["character"]["class_name"] == "Shadow"
        assert final["main_skill"] is not None
        assert final["tree"]["allocated"] and final["tree"]["class_start"] is not None
        layout = svc.tree_layout()
        assert layout is not None and len(layout["nodes"]) > 1000
        result = svc.tree_eval(final["tree"]["allocated"][-1])
        assert result.get("status") in ("allocated", "granted"), result
        assert svc.tree_eval(-12345) == {"error": service_mod.MSG_TREE_EVAL}
    finally:
        svc.stop()


# -- passive tree ---------------------------------------------------------

def _wait_until(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.01)


def test_tree_state_is_published_with_first_numbers(harness, tmp_path):
    h = harness()
    h.service.start()
    final = h.wait(lambda s: s["status"] == "ready")
    first = next(s for s in h.published if s["stats"] is not None)
    assert first["tree"]["allocated"] == [3, 1, 2]
    assert first["tree"]["points_used"] == 2 and first["tree"]["class_start"] == 1
    assert first["tree"]["summary"] is None
    cmds = [c for c, _ in h.engine.sent]
    assert cmds[cmds.index("stats") + 1] == "tree_state"
    assert first["tree"]["assets_version"] is None  # nothing converted yet
    _wait_until(lambda: h.last()["tree"]["assets"] == "ok")
    # the art's cache key: the PoB2 version the art was converted from
    assert h.last()["tree"]["assets_version"] == "0.27.0"
    assert h.service.tree_assets_dir() == tmp_path / "assets"
    assert h.assets_calls == [(tmp_path / "runtime", "0.27.0", h.config.data_dir)]
    assert final["warnings"] == []
    # a second analysis neither converts again nor loses the assets status
    h.service.set_preset("mapping")
    again = h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping")
    assert again["tree"]["assets"] == "ok" and len(h.assets_calls) == 1
    assert again["tree"]["assets_version"] == "0.27.0"
    assert all(s["tree"]["assets_version"] == "0.27.0" for s in h.published
               if s["preset"] == "mapping")


def test_tree_assets_fallback_warning(harness):
    h = harness(prepare_assets=lambda runtime, version, data_dir: None)
    h.service.start()
    state = h.wait(lambda s: s["tree"]["assets"] == "fallback")
    assert service_mod.MSG_TREE_FALLBACK in state["warnings"]
    assert h.service.tree_assets_dir() is None
    h.service.set_preset("mapping")  # a new analysis keeps the warning
    again = h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping")
    assert again["warnings"] == [service_mod.MSG_TREE_FALLBACK]
    assert again["tree"]["assets"] == "fallback"


def test_tree_assets_never_delay_numbers(harness, tmp_path):
    release = threading.Event()

    def slow_assets(runtime, version, data_dir):
        release.wait(5)
        return tmp_path / "assets"

    h = harness(prepare_assets=slow_assets)
    h.service.start()
    try:
        ready = h.wait(lambda s: s["status"] == "ready")
        assert ready["tree"]["assets"] == "pending" and ready["supports"]
        h.service.set_preset("mapping")  # later triggers are not held up either
        h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping")
    finally:
        release.set()
    h.wait(lambda s: s["tree"]["assets"] == "ok")


def test_tree_layout_none_before_ready_then_cached(harness):
    h = harness()
    assert h.service.tree_layout() is None  # no engine yet
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    first = h.service.tree_layout()
    assert first["version"] == "1_0"
    assert h.service.tree_layout() is first
    assert [c for c, _ in h.engine.sent].count("tree_layout") == 1


def test_tree_eval_is_cached_per_generation(harness):
    h = harness()
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    a = h.service.tree_eval(7)
    b = h.service.tree_eval(7)
    assert a == b == {"node_id": 7, "status": "add", "points": 1, "dps": 100.0}
    assert [c for c, _ in h.engine.sent].count("tree_eval") == 1
    h.service.set_preset("mapping")  # new generation: asked again
    h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping")
    h.service.tree_eval(7)
    assert [c for c, _ in h.engine.sent].count("tree_eval") == 2


def test_tree_eval_errors_are_thai(harness):
    h = harness()
    assert h.service.tree_eval(7) == {"error": service_mod.MSG_TREE_NOT_READY}
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    assert h.service.tree_eval(404) == {"error": service_mod.MSG_TREE_EVAL}


def test_tree_eval_stale_when_a_trigger_lands_mid_eval(harness):
    h = harness()
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    h.engine.eval_gate = threading.Event()
    out = {}
    t = threading.Thread(target=lambda: out.update(r=h.service.tree_eval(9)))
    t.start()
    assert h.engine.eval_entered.wait(5)
    h.service.set_preset("mapping")
    h.engine.eval_gate.set()
    t.join(5)
    assert out["r"] == {"stale": True}
    h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping")
    h.engine.eval_gate = None
    assert h.service.tree_eval(9)["node_id"] == 9  # the stale answer was not cached


def test_tree_eval_during_analysis_keeps_results(harness, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def slow_supports(engine, groups, main, level, config, bl):
        entered.set()
        release.wait(5)
        engine.request("stats")
        return [_support("Brutality")]

    monkeypatch.setattr(service_mod, "analyze_supports", slow_supports)
    h = harness()
    h.service.start()
    assert entered.wait(5)
    assert h.last()["status"] == "analyzing"
    result = h.service.tree_eval(5)
    assert result == {"node_id": 5, "status": "add", "points": 1, "dps": 100.0}
    release.set()
    final = h.wait(lambda s: s["status"] == "ready")
    assert [o["gem_name"] for o in final["supports"]] == ["Brutality"]
    assert final["passives"] and final["pairings"] and final["warnings"] == []


def test_tree_layout_keeps_only_the_latest_entry(harness, tmp_path):
    b = tmp_path / "b.xml"
    b.write_text("<b/>", encoding="utf-8")
    h = harness()
    h.files[str(b)] = {"dps": 50.0, "level": 30, "ascendancy": "Assassin"}
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    assert h.service.tree_layout()["ascendancy"] is None
    h.service.select_source("build", b)
    h.wait(lambda s: s["status"] == "ready" and s["source"] == "build:b.xml")
    assert h.service.tree_layout()["ascendancy"] == "Assassin"
    assert len(h.service._layout_cache) == 1
    h.service.select_source("character", None)
    h.wait(lambda s: s["status"] == "ready" and s["source"] == "character")
    assert h.service.tree_layout()["ascendancy"] is None
    assert [c for c, _ in h.engine.sent].count("tree_layout") == 3


def test_tree_layout_cache_is_per_tree_version(harness, tmp_path):
    old = tmp_path / "old.xml"
    old.write_text("<old/>", encoding="utf-8")
    h = harness()
    h.files[str(old)] = {"dps": 50.0, "level": 30, "tree_state": {
        "allocated": [1], "granted": [], "points_used": 0, "points_total": None,
        "class_start": 1, "ascendancy": None, "tree_version": "0_5"}}
    h.service.start()
    first = h.wait(lambda s: s["status"] == "ready")
    assert first["tree"]["tree_version"] == "1_0"
    assert h.service.tree_layout()["version"] == "1_0"
    h.service.select_source("build", old)  # same class and ascendancy, older tree
    state = h.wait(lambda s: s["status"] == "ready" and s["source"] == "build:old.xml")
    assert state["tree"]["tree_version"] == "0_5"
    assert h.service.tree_layout()["version"] == "0_5"
    assert [c for c, _ in h.engine.sent].count("tree_layout") == 2


def test_tree_layout_failure_is_cached_and_reported(harness):
    h = harness()
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    h.engine.layout_error = True
    assert h.service.tree_layout() == {"error": service_mod.MSG_TREE_LAYOUT}
    assert h.service.tree_layout() == {"error": service_mod.MSG_TREE_LAYOUT}
    assert [c for c, _ in h.engine.sent].count("tree_layout") == 1
    h.engine.layout_error = False
    h.service.set_preset("mapping")  # a new analysis tries again
    h.wait(lambda s: s["status"] == "ready" and s["preset"] == "mapping")
    assert h.service.tree_layout()["version"] == "1_0"


def test_fallback_warning_kept_on_error_states(harness, tmp_path):
    h = harness(prepare_assets=lambda runtime, version, data_dir: None)
    h.service.start()
    h.wait(lambda s: s["tree"]["assets"] == "fallback")
    h.service.select_source("build", tmp_path / "missing.xml")
    err = h.wait(lambda s: s["status"] == "error")
    assert err["warnings"] == ["ไม่พบไฟล์บิลด์ที่เลือก", service_mod.MSG_TREE_FALLBACK]


@pytest.mark.parametrize("answer", [None, [1, 2], "x"])
def test_odd_tree_state_answer_keeps_tree_empty(harness, answer):
    h = harness()
    h.files[str(h.root / "poe_api_response.json")]["tree_state"] = answer
    h.service.start()
    final = h.wait(lambda s: s["status"] == "ready")
    assert final["tree"]["allocated"] == [] and final["tree"]["class_start"] is None
    assert final["supports"] and final["warnings"] == []


def test_tree_summary_goes_into_state_and_input_has_tree_names(harness):
    ex = FakeExplainer(tree_summary="กำลังไปทางน้ำแข็ง")
    h = harness(explainer=ex)
    h.service.start()
    final = h.wait(lambda s: s["explanation"]["status"] == "ok")
    assert final["tree"]["summary"] == "กำลังไปทางน้ำแข็ง"
    assert ex.calls[0]["tree"] == {"allocated_notables": ["Heart of Ice"],
                                   "allocated_keystones": ["Chaos Inoculation"],
                                   "class": "Shadow", "ascendancy": None, "level": 42}


def test_cached_tree_summary_is_published(harness):
    cached = Explanation(status="ok", sections={"supports": [{"title": "t"}]}, tree_summary="สรุป")
    h = harness(explainer=FakeExplainer(available=False, cache=cached))
    h.service.start()
    assert h.wait(lambda s: s["explanation"]["status"] == "ok")["tree"]["summary"] == "สรุป"


def test_explanation_publish_keeps_concurrent_tree_change(harness):
    h = harness(explainer=FakeExplainer(available=False))
    h.service.start()
    h.wait(lambda s: s["status"] == "ready")
    svc = h.service
    original = svc._update

    def assets_done():  # as _prepare_assets does: read and update under the lock
        with svc._lock:
            original(tree=dict(svc._state["tree"], assets_version="raced"))

    def racing_update(gen=None, **changes):
        if "explanation" in changes:  # the asset thread lands between read and update
            other = threading.Thread(target=assets_done)
            other.start()
            other.join(0.2)
        original(gen, **changes)

    svc._update = racing_update
    with svc._lock:
        gen = svc._gen
    svc._publish_explanation(gen, Explanation(status="ok", tree_summary="สรุป"))
    svc._update = original
    h.wait(lambda s: s["tree"]["assets_version"] == "raced")
    tree = svc.state()["tree"]
    assert tree["summary"] == "สรุป" and tree["assets_version"] == "raced"
