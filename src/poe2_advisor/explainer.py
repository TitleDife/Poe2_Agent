"""Thai explanations via the local `claude -p` CLI.

Cancellation design: a generation counter. `explain_async` bumps it and calls
`runner.kill()` (if the runner has one) to terminate the older subprocess; the
older job finishes (killed -> non-zero exit) but sees it is superseded and
never calls its `on_done`. Test fakes may implement `kill()` to unblock.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .config import AppConfig
from .models import Explanation

UNAVAILABLE_MSG = "ยังไม่มีคำอธิบาย (Claude Code ไม่พร้อม)"
SECTIONS = ("supports", "pairings", "passives")
_ACCOUNT_KEY = re.compile(r"account|email|password|token|session", re.I)

Runner = Callable[[list[str], str, float], tuple[int, str]]


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    """Kill the process and its children (claude.cmd shims spawn node as a grandchild)."""
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _reap(proc: subprocess.Popen[str]) -> None:
    """Collect a killed process without letting a stuck pipe holder block us."""
    try:
        proc.communicate(timeout=5)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        for f in (proc.stdin, proc.stdout):
            try:
                if f:
                    f.close()
            except (OSError, ValueError):
                pass


class SubprocessRunner:
    """Default runner: Popen so `kill()` can terminate in-flight processes.

    `cwd` (created if missing) keeps `claude` out of the repo / launch folder.
    """

    def __init__(self, cwd: Path | None = None) -> None:
        self.cwd = Path(cwd) if cwd is not None else None
        self._procs: set[subprocess.Popen[str]] = set()
        self._lock = threading.Lock()

    def __call__(self, args: list[str], stdin_text: str, timeout: float) -> tuple[int, str]:
        try:
            if self.cwd is not None:
                self.cwd.mkdir(parents=True, exist_ok=True)
            proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                    cwd=self.cwd)
        except OSError:
            return 127, ""
        with self._lock:
            self._procs.add(proc)
        try:
            out, _ = proc.communicate(stdin_text, timeout=timeout)
            return proc.returncode, out or ""
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            _reap(proc)
            return 124, ""
        finally:
            with self._lock:
                self._procs.discard(proc)

    def kill(self) -> None:
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            _kill_tree(p)


def sanitize(obj: Any) -> Any:
    """Drop account-like keys everywhere; drop `name` at the top level and in `character`."""
    if isinstance(obj, dict):
        return {k: sanitize(v) for k, v in obj.items() if not _ACCOUNT_KEY.search(str(k))}
    if isinstance(obj, list):
        return [sanitize(v) for v in obj]
    return obj


def _strip_names(analysis: dict[str, Any]) -> dict[str, Any]:
    data = sanitize(analysis)
    data.pop("name", None)
    if isinstance(data.get("character"), dict):
        data["character"].pop("name", None)
    return data


TREE_RULE = (
    'ถ้ามี "tree" ให้เพิ่ม "tree_summary": สรุปภาษาไทย 1-2 ประโยคว่าต้นไม้พาสซีฟของผู้เล่น'
    "ตอนนี้กำลังไปทางไหน (จาก allocated_notables/allocated_keystones เท่านั้น)\n")


def build_prompt(data: dict[str, Any]) -> str:
    return (
        "คุณเป็นผู้ช่วยอธิบายบิลด์ Path of Exile 2 ตอบเป็นภาษาไทย "
        "ส่วนชื่อสกิล/เจม/โหนดให้คงเป็นภาษาอังกฤษ\n"
        "กติกา:\n"
        "- แต่ละหมวด (supports, pairings, passives) ให้เลือก 2-3 ตัวเลือก จากตัวเลือกที่ให้มาเท่านั้น\n"
        "- ใช้เฉพาะตัวเลขที่ให้มา ห้ามคิดตัวเลขเอง\n"
        "- อธิบายกลไกเกมที่อยู่เบื้องหลังแต่ละตัวเลือก\n"
        "- ตอบเป็น JSON เท่านั้น ไม่มีข้อความอื่น ตามรูปแบบนี้:\n"
        '{"supports":[{"title":"","why":"","pros":[""],"cons":[""],"option_ref":0}],'
        '"pairings":[...],"passives":[...]'
        + (',"tree_summary":""' if "tree" in data else "") + "}\n"
        "option_ref คือ index (เริ่มที่ 0) ของตัวเลือกในลิสต์ของหมวดนั้น\n"
        + (TREE_RULE if "tree" in data else "") + "\n"
        "ข้อมูลวิเคราะห์:\n" + json.dumps(data, ensure_ascii=False, sort_keys=True)
    )


def _parse_reply(text: str) -> tuple[dict[str, list[dict[str, Any]]], str | None] | None:
    """(sections, tree_summary); a missing or invalid tree_summary never fails the rest."""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    sections: dict[str, list[dict[str, Any]]] = {}
    for key in SECTIONS:
        items = obj.get(key, [])
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            return None
        sections[key] = items
    if not any(sections.values()):
        return None  # nothing explained: treat like no reply
    summary = obj.get("tree_summary")
    summary = summary.strip() if isinstance(summary, str) and summary.strip() else None
    return sections, summary


class Explainer:
    def __init__(self, config: AppConfig, runner: Runner | None = None,
                 which: Callable[[str], str | None] = shutil.which) -> None:
        self.config = config
        self.runner: Runner = runner if runner is not None else SubprocessRunner(
            cwd=config.data_dir / "claude")
        self._which = which
        self._lock = threading.Lock()
        self._gen = 0
        self._thread: threading.Thread | None = None

    def _cli(self) -> str | None:
        return self._which("claude")

    def available(self) -> bool:
        cli = self._cli()
        if not cli:
            return False
        try:
            code, _ = self.runner([cli, "--version"], "", 15.0)
        except Exception:
            return False
        return code == 0

    def _unavailable(self) -> Explanation:
        return Explanation(status="unavailable", sections={}, message=UNAVAILABLE_MSG)

    def _cache_file(self, data: dict[str, Any]) -> Path:
        canonical = json.dumps(data, ensure_ascii=False, sort_keys=True)
        key = hashlib.sha256((canonical + "|" + (self.config.claude_model or "")).encode("utf-8")).hexdigest()
        return self.config.data_dir / "explain_cache" / f"{key}.json"

    def cached(self, analysis_dict: dict[str, Any]) -> Explanation | None:
        """The cached explanation for this analysis, without running the CLI."""
        cache_file = self._cache_file(_strip_names(analysis_dict))
        if not cache_file.is_file():
            return None
        try:
            return Explanation(**json.loads(cache_file.read_text(encoding="utf-8")))
        except (ValueError, TypeError, OSError):
            return None

    def explain(self, analysis_dict: dict[str, Any]) -> Explanation:
        hit = self.cached(analysis_dict)
        if hit is not None:
            return hit
        data = _strip_names(analysis_dict)
        cache_file = self._cache_file(data)
        cli = self._cli()
        if not cli:
            return self._unavailable()
        # No tools, no MCP servers, no saved session: the prompt only needs text back.
        args = [cli, "-p", "--output-format", "json", "--tools", "",
                "--no-session-persistence", "--strict-mcp-config"]
        if self.config.claude_model:
            args += ["--model", self.config.claude_model]
        try:
            code, out = self.runner(args, build_prompt(data), self.config.claude_timeout_s)
        except Exception:
            return self._unavailable()
        if code != 0:
            return self._unavailable()
        try:
            env = json.loads(out)
        except ValueError:
            return self._unavailable()
        if not isinstance(env, dict) or env.get("is_error") or not isinstance(env.get("result"), str):
            return self._unavailable()
        parsed = _parse_reply(env["result"])
        if parsed is None:
            return self._unavailable()
        exp = Explanation(status="ok", sections=parsed[0], message=None, tree_summary=parsed[1])
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(exp.to_dict(), ensure_ascii=False), encoding="utf-8")
        return exp

    def explain_async(self, analysis_dict: dict[str, Any], on_done: Callable[[Explanation], None]) -> None:
        with self._lock:
            self._gen += 1
            gen = self._gen
            running = self._thread is not None and self._thread.is_alive()
            kill = getattr(self.runner, "kill", None)
        if running and callable(kill):
            kill()

        def job() -> None:
            exp = self.explain(analysis_dict)
            with self._lock:
                superseded = gen != self._gen
            if not superseded:
                on_done(exp)

        t = threading.Thread(target=job, daemon=True)
        self._thread = t
        t.start()

    def join(self, timeout: float | None = None) -> None:
        """Wait for the latest async job (used by tests)."""
        t = self._thread
        if t:
            t.join(timeout)
