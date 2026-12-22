"""EngineClient: spawns the PoB2 worker, sends requests, enforces timeouts, restarts."""
from __future__ import annotations

import collections
import contextlib
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..config import AppConfig
from ..models import SkillGroup

# Commands replayed after a restart (besides the last load_*).
REPLAYED_SETTINGS = ("set_main_skill", "set_preset")
# list_skills recalculates once per skill group: its default timeout scales with the count
# (2 s a group leaves headroom when the game competes for the CPU).
LIST_SKILLS_PER_GROUP_S = 2.0
LIST_SKILLS_UNKNOWN_S = 30.0
# tree_layout serialises the whole tree (~2 s, ~3.7 MB on PoB2 0.27): too close to the 5 s default.
TREE_LAYOUT_S = 30.0
_EOF = object()
_DEFAULT_ATTACK_PREFIXES = ("Dagger Stab", "Default Attack")


def _is_default_attack(group: SkillGroup) -> bool:
    if group.label.startswith(_DEFAULT_ATTACK_PREFIXES):
        return True
    return any("PlayerDefault" in gem.gem_id for gem in group.gems if not gem.is_support)


def default_main_skill(groups: list[SkillGroup]) -> int:
    """Index (SkillGroup.index) of the highest-dps real skill; falls back to the highest dps."""
    real = [g for g in groups if not _is_default_attack(g)]
    return max(real or groups, key=lambda g: g.dps).index


class EngineError(Exception):
    """The worker answered ok:false, failed to start, or exited."""


class EngineTimeout(EngineError):
    """The worker did not answer in time; it has been restarted."""


class EngineClient:
    def __init__(self, runtime_dir: Path, config: AppConfig,
                 worker_cmd: list[str] | None = None) -> None:
        self.runtime_dir = Path(runtime_dir)
        self.config = config
        self.worker_cmd = worker_cmd or [
            sys.executable, "-m", "poe2_advisor.engine.host", str(self.runtime_dir)]
        self.version: str | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._lines: queue.Queue[Any] = queue.Queue()
        self._stderr: collections.deque[str] = collections.deque(maxlen=40)
        self._next_id = 0
        self._group_count: int | None = None  # from the last successful list_skills
        self._lock = threading.RLock()
        # Replay log: the last load_* and the settings sent after it, in order.
        self._load: tuple[str, dict[str, Any], float | None] | None = None
        self._settings: dict[str, tuple[dict[str, Any], float | None]] = {}

    # -- lifecycle -------------------------------------------------------

    def start(self) -> str:
        """Spawn the worker and wait for its ready line. Returns the PoB2 version."""
        with self._lock:
            self._kill()
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            proc = subprocess.Popen(
                self.worker_cmd, cwd=self.runtime_dir, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
            self._proc = proc
            self._lines = lines = queue.Queue()
            threading.Thread(target=self._read_stdout, args=(proc, lines), daemon=True).start()
            threading.Thread(target=self._read_stderr, args=(proc,), daemon=True).start()
            msg = self._wait(lines, self.config.engine_startup_timeout_s,
                             lambda m: m.get("ready") is True, "startup")
            self.version = str(msg.get("version"))
            return self.version

    def restart(self) -> str:
        """Start a fresh worker and replay the last load_* plus later settings."""
        with self._lock:
            version = self.start()
            if self._load is not None:
                cmd, args, timeout = self._load
                self._call(cmd, args, timeout)
            for cmd, (args, timeout) in list(self._settings.items()):
                self._call(cmd, args, timeout)
            return version

    def close(self) -> None:
        with self._lock:
            self._kill()

    # -- requests --------------------------------------------------------

    @contextlib.contextmanager
    def exclusive(self):
        """Hold the engine for several requests: other threads' requests wait until the
        block ends (for temporary settings that a later request switches back)."""
        with self._lock:
            yield

    def request(self, cmd: str, timeout: float | None = None, **args: Any) -> Any:
        """Run one bridge command. Raises EngineTimeout (worker restarted) or EngineError."""
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self.restart()
            try:
                result = self._call(cmd, args, timeout)
            except EngineTimeout:
                try:
                    self.restart()
                except EngineError:
                    self._kill()  # next request retries the start
                raise
            if cmd.startswith("load_"):
                self._load = (cmd, args, timeout)
                self._settings.clear()  # a load resets the build, including its config
            elif cmd in REPLAYED_SETTINGS:
                self._settings.pop(cmd, None)
                self._settings[cmd] = (args, timeout)
            elif cmd == "list_skills" and isinstance(result, list):
                self._group_count = len(result)
            return result

    def default_timeout(self, cmd: str) -> float:
        """Timeout used when request() gets timeout=None."""
        if cmd.startswith("load_"):
            return self.config.engine_startup_timeout_s
        if cmd == "list_skills":
            if self._group_count is None:
                return LIST_SKILLS_UNKNOWN_S
            return self.config.engine_timeout_s + LIST_SKILLS_PER_GROUP_S * self._group_count
        if cmd == "tree_layout":
            return TREE_LAYOUT_S
        return self.config.engine_timeout_s

    def _call(self, cmd: str, args: dict[str, Any], timeout: float | None) -> Any:
        assert self._proc is not None and self._proc.stdin is not None
        self._next_id += 1
        req_id = self._next_id
        line = json.dumps({"id": req_id, "cmd": cmd, "args": args}) + "\n"
        try:
            self._proc.stdin.write(line.encode("utf-8"))
            self._proc.stdin.flush()
        except OSError as exc:
            self._kill()
            raise EngineError(f"engine worker is not running ({exc})") from exc
        limit = self.default_timeout(cmd) if timeout is None else timeout
        msg = self._wait(self._lines, limit, lambda m: m.get("id") == req_id, cmd)
        if not msg.get("ok"):
            raise EngineError(str(msg.get("error") or "unknown engine error"))
        return msg.get("result")

    def _wait(self, lines: queue.Queue[Any], limit: float, match, what: str) -> dict[str, Any]:
        deadline = time.monotonic() + limit
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._kill()
                raise EngineTimeout(f"engine did not answer '{what}' within {limit:g}s")
            try:
                msg = lines.get(timeout=remaining)
            except queue.Empty:
                continue
            if msg is _EOF:
                self._kill()
                tail = "\n".join(list(self._stderr)[-5:])
                raise EngineError(f"engine worker exited during '{what}'\n{tail}".rstrip())
            if match(msg):
                return msg

    # -- internals -------------------------------------------------------

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass

    @staticmethod
    def _read_stdout(proc: subprocess.Popen[bytes], lines: queue.Queue[Any]) -> None:
        """Queue every JSON object line; anything else (console noise) is ignored."""
        try:
            for raw in proc.stdout:  # type: ignore[union-attr]
                try:
                    msg = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    lines.put(msg)
        except (OSError, ValueError):
            pass
        proc.stdout.close()  # type: ignore[union-attr]
        lines.put(_EOF)

    def _read_stderr(self, proc: subprocess.Popen[bytes]) -> None:
        try:
            for raw in proc.stderr:  # type: ignore[union-attr]
                self._stderr.append(raw.decode("utf-8", errors="replace").rstrip())
        except (OSError, ValueError):
            pass
        proc.stderr.close()  # type: ignore[union-attr]
