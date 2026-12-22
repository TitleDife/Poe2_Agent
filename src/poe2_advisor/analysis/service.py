"""AnalysisService: drives the engine through a full analysis and publishes AppState."""
from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..config import AppConfig
from ..engine.client import default_main_skill
from ..models import CharacterSummary, Explanation, Gem, SkillGroup, Stats
from ..paths import MIN_VERSION, PobInstall, character_file, discover_pob, version_ok
from ..runtime import prepare_runtime
from ..tree_assets import prepare_tree_assets
from ..watcher import FileWatcher
from .pairings import analyze_pairings
from .passives import analyze_passives
from .supports import Blacklist, analyze_supports

log = logging.getLogger(__name__)

PRESETS = ("boss", "mapping")
DEFAULT_PRESET = "boss"
EXPLAIN_GRACE_S = 30.0

# PoB2 is checked once at start: these tell the user to restart this app afterwards.
MSG_RESTART = " แล้วเปิดโปรแกรมนี้ใหม่"
MSG_NO_POB = "ไม่พบ Path of Building 2 ที่ {path}" + MSG_RESTART
MSG_PENDING_UPDATE = "PoB2 มีอัปเดตค้าง — เปิด PoB2 แล้วกดอัปเดต" + MSG_RESTART
MSG_OLD_POB = f"PoB2 เวอร์ชันเก่าเกินไป (ต้อง {MIN_VERSION} ขึ้นไป)" + MSG_RESTART
MSG_RUNTIME = "เตรียมไฟล์ PoB2 ไม่สำเร็จ (ครั้งแรกต้องต่ออินเทอร์เน็ต)"
MSG_ENGINE = "เปิด engine ของ PoB2 ไม่สำเร็จ"
MSG_NO_CHARACTER = "ไม่พบไฟล์ตัวละคร — เปิด PoB2 แล้ว import ตัวละครก่อน"
MSG_NO_BUILD = "ไม่พบไฟล์บิลด์ที่เลือก"
MSG_LOAD = {"character": "โหลดตัวละครไม่สำเร็จ", "build": "โหลดบิลด์ไม่สำเร็จ"}
MSG_SKILLS = "อ่านรายการสกิลไม่สำเร็จ"
MSG_STATS = "คำนวณตัวเลขไม่สำเร็จ"
MSG_SECTION = {
    "supports": "วิเคราะห์ Support ไม่สำเร็จ",
    "passives": "วิเคราะห์ Passive ไม่สำเร็จ",
    "pairings": "วิเคราะห์การจับคู่สกิลไม่สำเร็จ",
}
MSG_EXPLAIN_UNAVAILABLE = "ยังไม่มีคำอธิบาย (Claude Code ไม่พร้อม)"
MSG_HUNG_SKIPPED = "ข้าม support ที่คำนวณค้าง {n} ตัว"
MSG_TREE_FALLBACK = "แปลงรูปต้นไม้ไม่สำเร็จ — แสดงแบบเรียบ"
MSG_TREE_NOT_READY = "ยังวิเคราะห์ตัวละครไม่เสร็จ — ลองใหม่อีกครั้ง"
MSG_TREE_EVAL = "คำนวณ passive นี้ไม่สำเร็จ"
MSG_TREE_LAYOUT = "โหลดต้นไม้ไม่สำเร็จ"
SOURCE_COPY = "current_source"
# States whose character is the one loaded in the engine for the current generation.
_LOADED_STATUSES = ("analyzing", "ready")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _expected_pob_root(config: AppConfig) -> Path:
    if config.pob_install is not None:
        return config.pob_install
    return Path(os.environ.get("APPDATA", "")) / "Path of Building Community (PoE2)"


def _group(raw: dict[str, Any]) -> SkillGroup:
    return SkillGroup(**{**raw, "gems": [Gem(**g) for g in raw["gems"]]})


def _pending_explanation() -> dict[str, Any]:
    return Explanation(status="pending").to_dict()


def _unavailable_explanation() -> dict[str, Any]:
    return Explanation(status="unavailable", message=MSG_EXPLAIN_UNAVAILABLE).to_dict()


class _Superseded(BaseException):
    """A newer trigger arrived; this analysis' results are dropped.

    A BaseException so that analyzers' and sections' `except Exception` never turn it
    into a warning: it always unwinds straight to the worker loop.
    """


class _GenerationEngine:
    """Engine proxy for one analysis: every request first checks the generation, so a
    newer trigger interrupts a long section after at most one engine request."""

    def __init__(self, service: AnalysisService, gen: int, engine: Any) -> None:
        self._service, self._gen, self._engine = service, gen, engine

    def request(self, cmd: str, timeout: float | None = None, **args: Any) -> Any:
        self._service._check(self._gen)
        return self._engine.request(cmd, timeout, **args)

    def exclusive(self) -> Any:
        """Hold the engine across several requests (see EngineClient.exclusive)."""
        return self._engine.exclusive()


class _Failed(Exception):
    """A load/skills/stats step failed; carries the Thai message for the UI."""


class AnalysisService:
    """Publishes AppState dicts (JSON-ready; dataclasses as dicts).

    `source` is "character" or "build:<file name>". All engine work runs on one worker
    thread; every trigger bumps a generation and results from older generations are dropped.
    """

    def __init__(self, config: AppConfig, engine_factory: Callable[[Path, AppConfig], Any],
                 explainer: Any, publish: Callable[[dict[str, Any]], None], *,
                 prepare: Callable[[PobInstall, AppConfig], Path] = prepare_runtime,
                 prepare_assets: Callable[[Path, str, Path], Path | None] = prepare_tree_assets,
                 watch_interval_s: float = 1.0) -> None:
        self.config = config
        self.engine_factory = engine_factory
        self.explainer = explainer
        self.publish = publish
        self.prepare = prepare
        self.prepare_assets = prepare_assets
        self.watch_interval_s = watch_interval_s
        self.blacklist: Blacklist | None = None  # needs the PoB2 version: made in start()
        self.prefs_path = config.data_dir / "prefs.json"

        self._lock = threading.RLock()
        self._wake = threading.Condition(self._lock)
        self._gen = 0
        self._ran_gen = 0
        self._busy = False
        self._stopping = False
        self._worker: threading.Thread | None = None
        self._watcher: FileWatcher | None = None
        self._explain_timer: threading.Timer | None = None
        self._engine: Any = None
        self._pob: PobInstall | None = None
        self._source_kind = "character"
        self._source_path: Path | None = None
        self._preset = DEFAULT_PRESET
        self._claude_ok: bool | None = None  # cached explainer.available(); None: check
        self._runtime: Path | None = None
        self._assets_thread: threading.Thread | None = None
        self._assets_status = "pending"  # "pending" | "ok" | "fallback"
        self._assets_dir: Path | None = None
        self._assets_version: str | None = None  # PoB2 version of the converted art (cache key)
        # Only the latest layout: {key: layout}. A failure is kept as {key: None} until
        # the next generation, so the page gets an error instead of retrying for ever.
        self._layout_cache: dict[tuple[Any, ...], dict[str, Any] | None] = {}
        self._layout_failed_gen: int | None = None
        self._eval_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._state: dict[str, Any] = self._blank_state("starting")

    # -- public API ------------------------------------------------------

    def state(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)

    def start(self) -> None:
        self._update(status="starting")
        pob = discover_pob(self.config)
        if pob is None:
            self._update(status="no_pob",
                         warnings=[MSG_NO_POB.format(path=_expected_pob_root(self.config))])
            return
        if not version_ok(pob.version):
            self._update(status="outdated_pob", warnings=[MSG_OLD_POB])
            return
        if pob.pending_update is not None:
            self._update(status="outdated_pob", warnings=[MSG_PENDING_UPDATE])
            return
        self._pob = pob
        self.blacklist = Blacklist(self.config.data_dir / "hang_blacklist.json", pob.version)
        with self._lock:
            self._source_path = character_file(pob)
            self._worker = threading.Thread(target=self._run, name="analysis", daemon=True)
            self._worker.start()
        self._rewatch()
        self._trigger(announce=False)

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            self._gen += 1
            self._wake.notify_all()
            worker, watcher, timer = self._worker, self._watcher, self._explain_timer
            self._worker = self._watcher = self._explain_timer = None
        if watcher:
            watcher.stop()
        if timer:
            timer.cancel()
        if worker:
            worker.join(timeout=10)
        if self._engine is not None:
            try:
                self._engine.close()
            except Exception:
                log.exception("engine close failed")
            self._engine = None

    def select_source(self, kind: str, path: Path | None) -> None:
        if kind == "character":
            if self._pob is None:
                return
            source = character_file(self._pob)
        elif kind == "build":
            if path is None:
                raise ValueError("a build source needs a path")
            source = Path(path)
        else:
            raise ValueError(f"unknown source kind: {kind}")
        with self._lock:
            self._source_kind, self._source_path = kind, source
        self._rewatch()
        self._trigger(source=self._source_label())

    def set_main_skill(self, index: int) -> None:
        with self._lock:
            character = self._state["character"]
            group = next((g for g in self._state["skills"] if g["index"] == index), None)
        if character is None or group is None:
            log.warning("set_main_skill(%s) ignored: no such skill group", index)
            return
        prefs = self._load_prefs()
        prefs[self._pref_key(CharacterSummary(**character))] = {
            "index": index, "label": group["label"]}
        self.prefs_path.parent.mkdir(parents=True, exist_ok=True)
        self.prefs_path.write_text(json.dumps(prefs, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
        self._trigger(main_skill=index)

    def set_preset(self, name: str) -> None:
        if name not in PRESETS:
            raise ValueError(f"unknown preset: {name}")
        with self._lock:
            self._preset = name
        self._trigger(preset=name)

    def wait_idle(self, timeout: float | None = None) -> bool:
        """True once no trigger is pending or running (used by tests)."""
        with self._wake:
            return self._wake.wait_for(
                lambda: not self._busy and self._ran_gen == self._gen, timeout)

    # -- passive tree ----------------------------------------------------

    def tree_assets_dir(self) -> Path | None:
        """Folder of the converted tree art (manifest.json + PNGs); None until ready."""
        with self._lock:
            return self._assets_dir

    def _loaded(self) -> tuple[Any, int, dict[str, Any]] | None:
        """(engine, generation, {character, preset, main_skill}) when the engine holds
        the current state's character; the dict is a copy."""
        with self._lock:
            state = self._state
            if (self._engine is None or self._stopping or state["character"] is None
                    or state["status"] not in _LOADED_STATUSES):
                return None
            current = {"character": dict(state["character"]), "preset": state["preset"],
                       "main_skill": state["main_skill"],
                       "tree_version": state["tree"].get("tree_version")}
            return self._engine, self._gen, current

    def tree_layout(self) -> dict[str, Any] | None:
        """PoB2's tree layout for the current character; None until the engine is ready,
        {"error": <Thai>} when the engine could not build it (retried next generation).

        Called from request threads: the engine client serialises requests, so this only
        waits for the worker's current request. The latest (PoB2 version, tree version,
        class, ascendancy) is cached.
        """
        loaded = self._loaded()
        if loaded is None:
            return None
        engine, gen, current = loaded
        character = current["character"]
        key = (self._pob.version if self._pob else None, current["tree_version"],
               character["class_name"], character["ascendancy"])
        with self._lock:
            if key in self._layout_cache:
                cached = self._layout_cache[key]
                if cached is not None:
                    return cached
                if self._layout_failed_gen == gen:
                    return {"error": MSG_TREE_LAYOUT}
        try:
            layout = engine.request("tree_layout")
        except Exception:
            log.exception("tree_layout failed")
            layout = None
        with self._lock:
            if gen != self._gen:
                return None  # the engine may have loaded another character meanwhile
            self._layout_cache = {key: layout}
            if layout is None:
                self._layout_failed_gen = gen
                return {"error": MSG_TREE_LAYOUT}
        return layout

    def tree_eval(self, node_id: int) -> dict[str, Any]:
        """PoB2's numbers for allocating (or removing) one node, from the calling thread.

        Never goes through _GenerationEngine: a newer trigger makes the answer
        {"stale": True} instead of interrupting anything. Cached per generation.
        """
        loaded = self._loaded()
        if loaded is None:
            return {"error": MSG_TREE_NOT_READY}
        engine, gen, current = loaded
        key = (gen, current["preset"], current["main_skill"], node_id)
        with self._lock:
            cached = self._eval_cache.get(key)
        if cached is not None:
            return copy.deepcopy(cached)
        try:
            result = engine.request("tree_eval", node_id=node_id)
        except Exception:
            log.exception("tree_eval %s failed", node_id)
            result = None
        with self._lock:
            if gen != self._gen or self._stopping:
                return {"stale": True}
            if result is None:
                return {"error": MSG_TREE_EVAL}
            self._eval_cache = {k: v for k, v in self._eval_cache.items() if k[0] == gen}
            self._eval_cache[key] = result
        return copy.deepcopy(result)

    def _start_assets(self) -> None:
        """Convert the tree art once per PoB2 version, on its own thread."""
        with self._lock:
            if self._assets_thread is not None or self._runtime is None or self._pob is None:
                return
            self._assets_thread = threading.Thread(
                target=self._prepare_assets, args=(self._runtime, self._pob.version),
                name="tree-assets", daemon=True)
            thread = self._assets_thread
        thread.start()

    def _prepare_assets(self, runtime: Path, version: str) -> None:
        try:
            folder = self.prepare_assets(runtime, version, self.config.data_dir)
        except Exception:
            log.exception("tree asset preparation failed")
            folder = None
        with self._lock:
            self._assets_dir = folder
            self._assets_status = "ok" if folder is not None else "fallback"
            self._assets_version = version if folder is not None else None
            if self._stopping:
                return
            # _emit adds the fallback warning
            self._update(tree=dict(self._state["tree"], assets=self._assets_status,
                                   assets_version=self._assets_version))

    # -- triggers --------------------------------------------------------

    def _trigger(self, announce: bool = True, **changes: Any) -> None:
        """Start a new generation. With announce, publish status "loading" (plus the
        changed preset/source/main skill) at once, so the UI shows the request landed."""
        with self._wake:
            if self._worker is None:
                return  # no worker (no/outdated PoB2, or stopped): keep the current state
            self._gen += 1
            self._wake.notify_all()
            if announce and not self._stopping:
                self._update(status="loading", **changes)

    def _rewatch(self) -> None:
        if self._pob is None:
            return
        with self._lock:
            paths = [character_file(self._pob)]
            if self._source_kind == "build" and self._source_path is not None:
                paths.append(self._source_path)
            old = self._watcher
            if self._stopping:
                return
            self._watcher = FileWatcher(paths, self._on_file_change, self.watch_interval_s)
            self._watcher.start()
        if old:
            old.stop()

    def _on_file_change(self, path: Path) -> None:
        with self._lock:
            current = self._source_path
        if current is not None and Path(path) == current:
            log.info("source changed: %s", path)
            self._trigger()

    # -- worker ----------------------------------------------------------

    def _run(self) -> None:
        while True:
            with self._wake:
                self._wake.wait_for(lambda: self._stopping or self._gen != self._ran_gen)
                if self._stopping:
                    return
                gen = self._ran_gen = self._gen
                self._busy = True
            try:
                if self._engine is None and not self._boot(gen):
                    continue
                self._analyze(gen)
            except _Superseded:
                pass
            except Exception:
                log.exception("analysis failed")
                self._update(gen, status="error", warnings=["วิเคราะห์ไม่สำเร็จ"])
            finally:
                with self._wake:
                    self._busy = False
                    self._wake.notify_all()

    def _boot(self, gen: int) -> bool:
        assert self._pob is not None
        try:
            runtime = self.prepare(self._pob, self.config)
        except Exception:
            log.exception("prepare_runtime failed")
            self._update(gen, status="error", warnings=[MSG_RUNTIME])
            return False
        engine = self.engine_factory(runtime, self.config)
        try:
            engine.start()
        except Exception:
            log.exception("engine start failed")
            try:
                engine.close()
            except Exception:
                pass
            self._update(gen, status="error", warnings=[MSG_ENGINE])
            return False
        self._engine = engine
        self._runtime = runtime
        return True

    def _check(self, gen: int) -> None:
        with self._lock:
            if gen != self._gen or self._stopping:
                raise _Superseded()

    def _step(self, gen: int, message: str, fn: Callable[[], Any]) -> Any:
        try:
            result = fn()
        except Exception as exc:
            log.exception("%s", message)
            self._check(gen)
            raise _Failed(message) from exc
        self._check(gen)
        return result

    def _analyze(self, gen: int) -> None:
        with self._lock:
            kind, path, preset = self._source_kind, self._source_path, self._preset
        assert path is not None
        source = "character" if kind == "character" else f"build:{path.name}"
        with self._lock:  # the blank tree carries the current assets status
            fresh = self._blank_state("loading")
            fresh.update(source=source, preset=preset)
            self._replace(gen, fresh)
        engine = _GenerationEngine(self, gen, self._engine)
        try:
            if not path.is_file():
                raise _Failed(MSG_NO_CHARACTER if kind == "character" else MSG_NO_BUILD)
            snapshot = self._snapshot(path, kind)
            cmd = "load_character" if kind == "character" else "load_build_xml"
            raw = self._step(gen, MSG_LOAD[kind], lambda: engine.request(cmd, path=str(snapshot)))
            character = CharacterSummary(raw["class_name"], raw.get("ascendancy"), int(raw["level"]))
            # A load resets the engine config and the client's replay log.
            self._step(gen, MSG_LOAD[kind], lambda: engine.request("set_preset", preset=preset))
            groups = self._step(gen, MSG_SKILLS, lambda: [
                _group(g) for g in engine.request("list_skills")])
            if not groups:
                raise _Failed(MSG_SKILLS)
            main = self._main_skill(character, groups)
            self._step(gen, MSG_SKILLS, lambda: engine.request("set_main_skill", index=main))
            stats = self._step(gen, MSG_STATS, lambda: Stats(**engine.request("stats")))
        except _Failed as exc:
            self._update(gen, status="error", warnings=[str(exc)])
            return
        tree = self._tree_state(gen, engine)
        with self._lock:  # the asset thread may have finished meanwhile
            tree["assets"] = self._assets_status
            tree["assets_version"] = self._assets_version
            self._update(gen, status="analyzing", character=character.to_dict(),
                         main_skill=main, skills=[g.to_dict() for g in groups],
                         stats=stats.to_dict(), tree=tree)
        self._start_assets()  # after the first numbers: the conversion never delays them

        level = character.level
        blacklist = self.blacklist
        assert blacklist is not None
        blacklist.skipped.clear()
        sections: dict[str, Callable[[], list[Any]]] = {
            "supports": lambda: analyze_supports(engine, groups, main, level, self.config,
                                                 blacklist),
            "passives": lambda: analyze_passives(engine, stats),
            "pairings": lambda: analyze_pairings(engine, stats, groups, level, self.config),
        }
        results: dict[str, list[Any]] = {}
        for name, run in sections.items():
            try:
                options = list(run())
            except Exception:
                log.exception("section %s failed", name)
                self._check(gen)
                with self._lock:
                    warnings = self._state["warnings"] + [MSG_SECTION[name]]
                self._update(gen, warnings=warnings)
                options = []
            self._check(gen)
            if name == "supports" and blacklist.skipped:
                with self._lock:
                    warnings = self._state["warnings"] + [
                        MSG_HUNG_SKIPPED.format(n=len(blacklist.skipped))]
                self._update(gen, warnings=warnings)
            results[name] = options
            with self._lock:
                best = dict(self._state["best"], **{name: 0 if options else None})
            self._update(gen, **{name: [o.to_dict() for o in options]}, best=best)

        self._update(gen, status="ready")
        analysis = self._explain_input(character, preset, groups, main, stats, results, tree)
        self._explain(gen, analysis)

    def _tree_state(self, gen: int, engine: Any) -> dict[str, Any]:
        """The allocated passives; on failure the tree stays empty (the analysis goes on)."""
        with self._lock:
            tree = dict(self._state["tree"])
        try:
            raw = engine.request("tree_state")
        except Exception:
            log.exception("tree_state failed")
            self._check(gen)
            return tree
        self._check(gen)
        if not isinstance(raw, dict):
            log.error("tree_state answered %r", type(raw).__name__)
            return tree
        tree.update({k: raw.get(k) for k in (
            "allocated", "granted", "points_used", "points_total", "class_start", "ascendancy",
            "allocated_notables", "allocated_keystones", "tree_version")})
        for key in ("allocated_notables", "allocated_keystones"):
            tree[key] = [n for n in (tree[key] or []) if isinstance(n, str)]
        tree["allocated"] = list(tree["allocated"] or [])
        tree["granted"] = list(tree["granted"] or [])
        return tree

    def _snapshot(self, path: Path, kind: str) -> Path:
        """Copy the source to an ASCII path for the engine (Lua's io.open cannot open
        non-ASCII Windows paths); the copy is also a stable snapshot of the file."""
        suffix = ".json" if kind == "character" else ".xml"
        folder = self.config.data_dir
        if not str(folder).isascii():
            folder = Path(tempfile.gettempdir()) / "poe2-advisor"
            if not str(folder).isascii():
                log.warning("no ASCII folder for the source copy: %s", folder)
        target = folder / (SOURCE_COPY + suffix)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        except OSError as exc:
            log.exception("copying %s failed", path)
            raise _Failed(MSG_LOAD[kind]) from exc
        return target

    # -- main skill prefs ------------------------------------------------

    @staticmethod
    def _pref_key(character: CharacterSummary) -> str:
        return f"{character.class_name}|{character.ascendancy}|{character.level // 10}"

    def _load_prefs(self) -> dict[str, Any]:
        try:
            data = json.loads(self.prefs_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _main_skill(self, character: CharacterSummary, groups: list[SkillGroup]) -> int:
        pref = self._load_prefs().get(self._pref_key(character))
        if isinstance(pref, dict):
            match = next((g for g in groups if g.index == pref.get("index")), None)
            if match is not None and match.label == pref.get("label"):
                return match.index
        return default_main_skill(groups)

    # -- explanation -----------------------------------------------------

    @staticmethod
    def _explain_input(character: CharacterSummary, preset: str, groups: list[SkillGroup],
                       main: int, stats: Stats, results: dict[str, list[Any]],
                       tree: dict[str, Any] | None = None) -> dict[str, Any]:
        """Class/level, game names and engine numbers only: no character, account or file name."""
        numbers = stats.to_dict()
        numbers.pop("warnings", None)
        data = {
            "character": character.to_dict(),
            "preset": preset,
            "main_skill": next(g.label for g in groups if g.index == main),
            "stats": numbers,
            **{name: [o.to_dict() for o in options] for name, options in results.items()},
        }
        notables = list((tree or {}).get("allocated_notables") or [])
        keystones = list((tree or {}).get("allocated_keystones") or [])
        if notables or keystones:  # also part of the explanation cache key
            data["tree"] = {"allocated_notables": notables, "allocated_keystones": keystones,
                            "class": character.class_name, "ascendancy": character.ascendancy,
                            "level": character.level}
        return data

    def _publish_explanation(self, gen: int, exp: Explanation) -> None:
        with self._lock:  # held across read and update: no other tree change lost between
            tree = dict(self._state["tree"], summary=exp.tree_summary)
            self._update(gen, explanation=exp.to_dict(), tree=tree)

    def _claude_available(self) -> bool:
        """explainer.available() once (it runs `claude --version`); re-checked only
        after an explanation fails."""
        if self._claude_ok is None:
            try:
                self._claude_ok = bool(self.explainer.available())
            except Exception:
                log.exception("explainer.available failed")
                self._claude_ok = False
        return self._claude_ok

    def _explain(self, gen: int, analysis: dict[str, Any]) -> None:
        try:
            cached = self.explainer.cached(analysis)
        except Exception:
            log.exception("explainer.cached failed")
            cached = None
        self._check(gen)
        if cached is not None:
            self._publish_explanation(gen, cached)
            return
        if not self._claude_available():
            self._update(gen, explanation=_unavailable_explanation())
            return

        def on_done(exp: Explanation) -> None:
            if exp.status != "ok":
                self._claude_ok = None  # a failed call: check availability again next time
            self._publish_explanation(gen, exp)

        def on_timeout() -> None:
            with self._lock:
                pending = gen == self._gen and self._state["explanation"]["status"] == "pending"
            if pending:
                log.warning("no explanation within the time limit")
                self._update(gen, explanation=_unavailable_explanation())

        timer = threading.Timer(max(0.0, self.config.claude_timeout_s + EXPLAIN_GRACE_S), on_timeout)
        timer.daemon = True
        with self._lock:
            old, self._explain_timer = self._explain_timer, timer
        if old:
            old.cancel()
        try:
            self.explainer.explain_async(analysis, on_done)
        except Exception:
            log.exception("explain_async failed")
            timer.cancel()
            self._update(gen, explanation=_unavailable_explanation())
            return
        timer.start()

    # -- state -----------------------------------------------------------

    def _blank_state(self, status: str) -> dict[str, Any]:
        return {
            "status": status, "warnings": [], "source": self._source_label(),
            "updated_at": _now(), "preset": self._preset,
            "character": None, "main_skill": None, "skills": [], "stats": None,
            "supports": [], "pairings": [], "passives": [],
            "best": {"supports": None, "pairings": None, "passives": None},
            "explanation": _pending_explanation(),
            "tree": {"allocated": [], "granted": [], "points_used": None, "points_total": None,
                     "class_start": None, "ascendancy": None, "assets": self._assets_status,
                     "assets_version": self._assets_version, "summary": None,
                     "allocated_notables": [], "allocated_keystones": [], "tree_version": None},
        }

    def _source_label(self) -> str:
        kind, path = self._source_kind, self._source_path
        return "character" if kind == "character" or path is None else f"build:{path.name}"

    def _replace(self, gen: int, state: dict[str, Any]) -> None:
        with self._lock:
            if gen != self._gen:
                raise _Superseded()
            self._state = state
            self._emit()

    def _update(self, gen: int | None = None, **changes: Any) -> None:
        """Apply changes and publish; changes from an older generation are dropped."""
        with self._lock:
            if gen is not None and gen != self._gen:
                return
            self._state.update(changes)
            self._emit()

    def _emit(self) -> None:
        self._state["updated_at"] = _now()
        warnings = self._state["warnings"]
        if self._assets_status == "fallback" and MSG_TREE_FALLBACK not in warnings:
            self._state["warnings"] = warnings + [MSG_TREE_FALLBACK]
        snapshot = copy.deepcopy(self._state)
        try:
            self.publish(snapshot)
        except Exception:
            log.exception("publish failed")
