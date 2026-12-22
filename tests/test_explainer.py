import json
import sys
import threading
from pathlib import Path

from poe2_advisor.config import AppConfig
from poe2_advisor.explainer import UNAVAILABLE_MSG, Explainer

REPLY = {"supports": [{"title": "Add X", "why": "w", "pros": ["p"], "cons": ["c"], "option_ref": 0}],
         "pairings": [], "passives": []}
ANALYSIS = {"character": {"name": "SecretChar", "class_name": "Witch", "ascendancy": None, "level": 80},
            "name": "SecretChar", "account": "SecretAcct", "preset": "boss",
            "supports": [{"gem_name": "Added Cold", "pct": 12.5}]}


def envelope(reply, is_error=False):
    text = reply if isinstance(reply, str) else json.dumps(reply)
    return json.dumps({"type": "result", "is_error": is_error, "result": text})


class FakeRunner:
    def __init__(self, stdout=None, code=0):
        self.stdout, self.code, self.calls = stdout, code, []

    def __call__(self, args, stdin_text, timeout):
        self.calls.append((args, stdin_text, timeout))
        return self.code, self.stdout


def make(tmp_path, runner, which=lambda n: "C:/bin/claude.cmd", **cfg):
    return Explainer(AppConfig(data_dir=tmp_path, **cfg), runner=runner, which=which)


def test_parses_cli_json_envelope(tmp_path):
    r = FakeRunner(envelope("```json\n" + json.dumps(REPLY) + "\n```"))
    exp = make(tmp_path, r, claude_model="m1").explain(ANALYSIS)
    assert exp.status == "ok"
    assert exp.sections["supports"][0]["option_ref"] == 0
    args, stdin, timeout = r.calls[0]
    assert args[:4] == ["C:/bin/claude.cmd", "-p", "--output-format", "json"]
    assert "--model" in args and "m1" in args
    assert timeout == 90.0 and stdin


def test_cli_runs_without_tools_sessions_or_mcp(tmp_path):
    r = FakeRunner(envelope(REPLY))
    make(tmp_path, r).explain(ANALYSIS)
    args = r.calls[0][0]
    assert args[args.index("--tools") + 1] == ""
    assert "--no-session-persistence" in args and "--strict-mcp-config" in args
    assert args[args.index("--output-format") + 1] == "json"


def test_default_runner_uses_an_empty_claude_folder(tmp_path):
    ex = Explainer(AppConfig(data_dir=tmp_path / "data"), which=lambda n: None)
    assert ex.runner.cwd == tmp_path / "data" / "claude"
    code, out = ex.runner([sys.executable, "-c", "import os; print(os.getcwd())"], "", 30)
    assert code == 0 and Path(out.strip()) == tmp_path / "data" / "claude"


def test_all_empty_reply_is_unavailable(tmp_path):
    empty = {"supports": [], "pairings": [], "passives": []}
    for reply in (empty, {}):
        exp = make(tmp_path, FakeRunner(envelope(reply))).explain(ANALYSIS)
        assert exp.status == "unavailable" and exp.message == UNAVAILABLE_MSG
    assert not list((tmp_path / "explain_cache").glob("*.json"))


def test_cached_reads_without_cli(tmp_path):
    r = FakeRunner(envelope(REPLY))
    ex = make(tmp_path, r)
    assert ex.cached(ANALYSIS) is None
    ex.explain(ANALYSIS)
    offline = make(tmp_path, FakeRunner(envelope(REPLY)), which=lambda n: None)
    assert offline.cached(ANALYSIS).status == "ok"


def test_cache_hit_skips_cli(tmp_path):
    r = FakeRunner(envelope(REPLY))
    ex = make(tmp_path, r)
    ex.explain(ANALYSIS)
    assert ex.explain(ANALYSIS).status == "ok"
    assert len(r.calls) == 1
    assert list((tmp_path / "explain_cache").glob("*.json"))


def test_missing_cli_returns_unavailable(tmp_path):
    r = FakeRunner(envelope(REPLY))
    ex = make(tmp_path, r, which=lambda n: None)
    assert ex.available() is False
    exp = ex.explain(ANALYSIS)
    assert exp.status == "unavailable" and exp.message == UNAVAILABLE_MSG
    assert r.calls == []


def test_non_json_output_returns_unavailable(tmp_path):
    for out, code in [("not json", 0), (envelope("sorry, plain text"), 0),
                      (envelope(REPLY, is_error=True), 0), (envelope(REPLY), 1)]:
        exp = make(tmp_path, FakeRunner(out, code)).explain(ANALYSIS)
        assert exp.status == "unavailable" and exp.message == UNAVAILABLE_MSG
    assert not (tmp_path / "explain_cache").exists()


def test_prompt_has_no_character_name(tmp_path):
    r = FakeRunner(envelope(REPLY))
    make(tmp_path, r).explain(ANALYSIS)
    prompt = r.calls[0][1]
    assert "SecretChar" not in prompt and "SecretAcct" not in prompt
    assert "Added Cold" in prompt and "Witch" in prompt


def test_newer_job_cancels_older(tmp_path):
    """Runner exposes kill(); the older job is killed and its on_done never fires."""
    started, release = threading.Event(), threading.Event()
    killed = []

    class Blocking:
        def __init__(self):
            self.n = 0

        def __call__(self, args, stdin_text, timeout):
            self.n += 1
            if self.n == 1:
                started.set()
                release.wait(5)
                return 1, ""  # what a killed process yields
            return 0, envelope(REPLY)

        def kill(self):
            killed.append(True)
            release.set()

    ex = make(tmp_path, Blocking())
    done = []
    ev1, ev2 = threading.Event(), threading.Event()
    ex.explain_async(ANALYSIS, lambda e: (done.append(("old", e)), ev1.set()))
    assert started.wait(5)
    ex.explain_async({**ANALYSIS, "preset": "mapping"}, lambda e: (done.append(("new", e)), ev2.set()))
    assert ev2.wait(5)
    ex.join(5)
    assert killed
    assert [d[0] for d in done] == ["new"] and done[0][1].status == "ok"
    assert not ev1.is_set()


# --- SubprocessRunner (real child processes) ---
import subprocess as _sp
import sys
import time

from poe2_advisor.explainer import SubprocessRunner

_GRANDCHILD = (
    "import subprocess,sys,time;"
    "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
    "time.sleep(60)"
)


def test_runner_utf8_roundtrip():
    code, out = SubprocessRunner()(
        [sys.executable, "-c", "import sys;sys.stdout.buffer.write(sys.stdin.buffer.read())"],
        "สวัสดี ตัวเลข 12.5", 20)
    assert code == 0 and out == "สวัสดี ตัวเลข 12.5"


def test_runner_timeout_returns_124_promptly_even_with_grandchild():
    t0 = time.monotonic()
    code, _ = SubprocessRunner()([sys.executable, "-c", _GRANDCHILD], "", 1.0)
    assert code == 124
    assert time.monotonic() - t0 < 15


def test_runner_kill_returns_promptly_with_grandchild():
    runner = SubprocessRunner()
    result = []
    t = threading.Thread(target=lambda: result.append(runner([sys.executable, "-c", _GRANDCHILD], "", 60)))
    t.start()
    for _ in range(100):
        if runner._procs:
            break
        time.sleep(0.05)
    time.sleep(0.5)  # let the grandchild spawn
    t0 = time.monotonic()
    runner.kill()
    t.join(15)
    assert not t.is_alive() and time.monotonic() - t0 < 15
    assert result and result[0][0] != 0


TREE = {"allocated_notables": ["Heart of Ice"], "allocated_keystones": ["Chaos Inoculation"],
        "class": "Witch", "ascendancy": None, "level": 80}


def test_prompt_has_tree_names_and_no_character_name(tmp_path):
    r = FakeRunner(envelope(REPLY))
    make(tmp_path, r).explain(dict(ANALYSIS, tree=TREE))
    prompt = r.calls[0][1]
    assert "Heart of Ice" in prompt and "Chaos Inoculation" in prompt and "tree_summary" in prompt
    assert "SecretChar" not in prompt and "SecretAcct" not in prompt


def test_tree_summary_parsed_and_cached(tmp_path):
    r = FakeRunner(envelope(dict(REPLY, tree_summary="  กำลังไปทางน้ำแข็ง  ")))
    ex = make(tmp_path, r)
    exp = ex.explain(dict(ANALYSIS, tree=TREE))
    assert exp.tree_summary == "กำลังไปทางน้ำแข็ง"
    assert ex.cached(dict(ANALYSIS, tree=TREE)).tree_summary == "กำลังไปทางน้ำแข็ง"


def test_reply_without_or_with_bad_tree_summary_still_ok(tmp_path):
    for reply in (REPLY, dict(REPLY, tree_summary=5), dict(REPLY, tree_summary=" ")):
        exp = make(tmp_path / str(id(reply)), FakeRunner(envelope(reply))).explain(ANALYSIS)
        assert exp.status == "ok" and exp.tree_summary is None
        assert exp.sections["supports"][0]["option_ref"] == 0


def test_cache_key_includes_allocated_set(tmp_path):
    r = FakeRunner(envelope(dict(REPLY, tree_summary="x")))
    ex = make(tmp_path, r)
    ex.explain(dict(ANALYSIS, tree=TREE))
    other = dict(TREE, allocated_notables=["Heart of Ice", "Other"])
    assert ex.cached(dict(ANALYSIS, tree=other)) is None
    assert ex.cached(dict(ANALYSIS, tree=TREE)) is not None


def test_prompt_example_has_tree_summary_only_with_tree():
    from poe2_advisor.explainer import build_prompt
    with_tree = build_prompt({"tree": {"allocated_notables": ["Heart of Ice"]}, "supports": []})
    assert '"passives":[...],"tree_summary":""}' in with_tree
    without = build_prompt({"supports": []})
    assert "tree_summary" not in without and '"passives":[...]}' in without
