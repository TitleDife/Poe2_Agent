# PoE2 Build Advisor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local second-screen dashboard that reads the player's character from Path of Building 2, runs what-if calculations in PoB2's own engine (supports, skill pairings, next passives) and shows 2–3 options with DPS/EHP deltas and Thai explanations written by Claude Code.

**Architecture:** A Python backend owns everything. PoB2's Lua engine runs in a separate worker process (Python `ctypes` loading PoB2's `lua51.dll`, running `bridge.lua`, which speaks JSON lines on stdin/stdout) so a hung calculation can be killed. An analyzer turns engine results into ranked options; an explainer calls `claude -p` asynchronously; a FastAPI server pushes state over a WebSocket to one static HTML page.

**Tech Stack:** Python 3.11, FastAPI + uvicorn (WebSocket), httpx (file fetch), pytest; Lua 5.1/LuaJIT via PoB2's `lua51.dll`; vanilla HTML/CSS/JS (no build step).

**Spec:** `docs/2026-12-22-poe2-advisor-design.md`

## Global Constraints

- Never read, copy or send PoB2 `Settings.xml` (holds OAuth tokens). The runtime copy must exclude it.
- Never write into the PoB2 install folder or the user's `Builds` folder. Read only.
- Never touch the game client or its memory.
- PoB2 version floor: `0.27.0`. Below it, or with a pending update in `<install>\Update\manifest.xml` newer than `<install>\manifest.xml`, show the warning `PoB2 มีอัปเดตค้าง — เปิด PoB2 แล้วกดอัปเดต` / `PoB2 เวอร์ชันเก่าเกินไป (ต้อง 0.27.0 ขึ้นไป)`.
- Headless files `HeadlessWrapper.lua` and `_SimpleGraphic.def.lua` come from `https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/v<version>/src/<file>`.
- Lua must have the global `arg = {}` before `HeadlessWrapper.lua` runs; `package.path` must include `./?.lua;./lua/?.lua;./lua/?/init.lua`, and `package.cpath` must include `./?.dll`.
- Engine command timeout: 5 s per command (startup: 120 s). On timeout, kill and restart the worker.
- Data sent to Claude: skill/gem/node names and numbers only. No account name, no character name.
- Recommendations come from engine numbers + game data only. No poe.ninja or popularity data.
- Numbers in explanations must come from the engine. The prompt forbids invented numbers.
- UI language Thai; game names (skills, gems, nodes) stay English.
- Default preset `boss` = PoB config `enemyIsBoss = "Boss"`; preset `mapping` = `enemyIsBoss = "None"`. Dashboard always shows the preset and the line `ตัวเลขใช้เทียบ ไม่ใช่ค่าจริง 100%`.
- App data folder: `%LOCALAPPDATA%\poe2-advisor\` (runtime copy, cache, config, hang blacklist).
- Real character data is a local test fixture only: tests read it from env var `POE2_FIXTURE` and skip when unset. It never goes into git.

## Review Focus

1. **PoB2 not installed / path not found** → dashboard shows `ไม่พบ Path of Building 2` with the path it looked in; the server still starts. Test in Task 1 (`test_discover_returns_none_when_missing`) and Task 10 (`test_state_reports_missing_pob`).
2. **Character file changes while an analysis is running** (player imports twice quickly) → the running analysis is abandoned, only the newest file's result is shown. Test in Task 10 (`test_newer_file_supersedes_running_analysis`).
3. **A support candidate hangs the engine** → that gem is skipped, added to the blacklist, worker restarts, the remaining candidates still get evaluated. Test in Task 3 (`test_timeout_restarts_worker`) and Task 6 (`test_hung_candidate_is_blacklisted_and_skipped`).
4. **`claude` missing, not logged in, slow or returning non-JSON** → numbers still shown, explanation area says `ยังไม่มีคำอธิบาย (Claude Code ไม่พร้อม)`. Test in Task 9 (`test_missing_cli_returns_unavailable`, `test_non_json_output_returns_unavailable`).
5. **Main skill has zero DPS** (buff/minion/meta gem) → percentage deltas don't divide by zero; options show absolute DPS and are marked `ไม่มีดาเมจตรง`. Test in Task 6 (`test_zero_base_dps_has_no_percent`).

---

## File Structure

```
pyproject.toml
start.bat                                  # launcher (Task 11)
src/poe2_advisor/
  __init__.py
  config.py        # AppConfig: paths, tier tables, timeouts (Task 1)
  paths.py         # discover PoB2 install/builds, versions (Task 1)
  runtime.py       # prepare engine copy + headless files (Task 2)
  models.py        # dataclasses shared by all layers (Task 3)
  engine/
    host.py        # worker entry: ctypes host running bridge.lua (Task 3)
    bridge.lua     # JSON-lines command loop inside PoB2 (Tasks 3,4,5,7,8)
    client.py      # EngineClient: spawn, request, timeout, restart (Task 3)
  analysis/
    supports.py    # support options (Task 6)
    passives.py    # passive options (Task 7)
    pairings.py    # skill pairing options (Task 8)
    service.py     # AnalysisService: orchestrates a full analysis (Task 10)
  explainer.py     # claude -p wrapper, cache, single in-flight (Task 9)
  watcher.py       # polls character/build files (Task 10)
  server.py        # FastAPI app, WebSocket, static files (Task 11)
  web/index.html, web/app.js, web/style.css   # dashboard (Task 11)
tests/
  conftest.py      # fixtures: fake PoB tree in tmp_path, real-engine fixture gated by POE2_FIXTURE
  test_paths.py, test_runtime.py, test_engine.py, test_supports.py,
  test_passives.py, test_pairings.py, test_explainer.py, test_service.py, test_server.py
```

Tests needing the real engine are marked `@pytest.mark.engine` and skip unless PoB2 ≥ 0.27.0 is installed and `POE2_FIXTURE` points to a `poe_api_response.json` copy.

---

### Task 1: Project scaffold, config and PoB2 discovery

**Files:**
- Create: `pyproject.toml`, `src/poe2_advisor/__init__.py`, `src/poe2_advisor/config.py`, `src/poe2_advisor/paths.py`, `tests/conftest.py`, `tests/test_paths.py`

**Interfaces:**
- Produces:
  - `config.AppConfig` dataclass: `data_dir: Path` (default `%LOCALAPPDATA%\poe2-advisor`), `pob_install: Path | None`, `pob_builds: Path | None`, `support_tier_by_level: dict[int, int]` default `{1: 1, 16: 2, 33: 3, 45: 4, 55: 5}`, `skill_tier_by_level: dict[int, int]` default `{1: 1, 4: 2, 7: 3, 11: 4, 15: 5, 19: 6, 23: 7, 27: 8, 32: 9, 36: 10, 41: 11, 46: 12, 52: 13, 58: 14}`, `engine_timeout_s: float = 5.0`, `engine_startup_timeout_s: float = 120.0`, `claude_timeout_s: float = 90.0`, `port: int = 8765`. `AppConfig.load(path: Path | None = None) -> AppConfig` reads optional `config.json` in `data_dir` to override fields.
  - `config.max_tier(table: dict[int, int], level: int) -> int`: the value of the highest key ≤ level. Both tables map **area level** to the highest uncut gem level that drops there (PoE2 wiki drop levels, Dec 2026; skill entries 36–52 are interpolated). The character level is used as a stand-in for area level during the campaign. Gem data `Tier` is compared against the result; `Tier = 0` means not obtainable from uncut gems (skip for supports except lineage; skip for skills). Keep both tables overridable via `config.json`.
  - `paths.PobInstall` dataclass: `root: Path`, `version: str`, `pending_update: str | None`.
  - `paths.discover_pob(config: AppConfig) -> PobInstall | None`: uses `config.pob_install` or `%APPDATA%\Path of Building Community (PoE2)`; version from `<root>\manifest.xml` `<Version number=...>`; `pending_update` = version in `<root>\Update\manifest.xml` if greater.
  - `paths.discover_builds(config) -> Path | None`: `config.pob_builds` or `%USERPROFILE%\Documents\Path of Building (PoE2)\Builds`.
  - `paths.character_file(pob: PobInstall) -> Path`: `<root>\poe_api_response.json`.
  - `paths.version_ok(version: str) -> bool`: `>= 0.27.0`, numeric compare.

- [ ] **Step 1: Write failing tests** in `tests/test_paths.py`:
  `test_discover_reads_version` (fake root with `manifest.xml` containing `<Version platform="win32" number="0.27.0" branch="master"/>` → `version == "0.27.0"`, `pending_update is None`);
  `test_discover_detects_pending_update` (Update manifest `0.28.1` → `pending_update == "0.28.1"`; Update manifest `0.27.0` → `None`);
  `test_discover_returns_none_when_missing` (nonexistent path → `None`);
  `test_version_ok` (`"0.23.1"` False, `"0.27.0"` True, `"0.100.0"` True);
  `test_max_tier` (`max_tier({1:1,20:2,40:3}, 35) == 2`, level 1 → 1).
  `conftest.py` provides `fake_pob(tmp_path)` building that tree.
- [ ] **Step 2:** Run `pytest tests/test_paths.py -v` → FAIL (module missing).
- [ ] **Step 3:** Write `pyproject.toml` (package `poe2_advisor`, src layout, deps `fastapi`, `uvicorn[standard]`, `httpx`; dev `pytest`; pytest marker `engine`), then implement `config.py` and `paths.py` per Interfaces. Create `.venv` and `pip install -e .[dev]`.
- [ ] **Step 4:** Run `pytest tests/test_paths.py -v` → PASS.
- [ ] **Step 5:** Commit `feat: project scaffold and PoB2 discovery`.

---

### Task 2: Engine runtime copy

**Files:**
- Create: `src/poe2_advisor/runtime.py`, `tests/test_runtime.py`

**Interfaces:**
- Consumes: `PobInstall`, `AppConfig`.
- Produces: `runtime.prepare_runtime(pob: PobInstall, config: AppConfig, fetch: Callable[[str], bytes] = default_fetch) -> Path`. Returns `<data_dir>\pob-<version>`. If that folder already has a `.ready` marker, it returns it without copying. Otherwise it copies `pob.root` (skipping `Settings.xml`, `poe_api_response.json` and the `Update` folder), writes the two headless files fetched from the URL in Global Constraints, writes `.ready`, and deletes older `pob-*` folders. `default_fetch` uses httpx with 5 retries.

- [ ] **Step 1: Write failing tests:** `test_copy_excludes_secrets` (fake root containing `Settings.xml`, `poe_api_response.json`, `Update/x.lua`, `Launch.lua` → copy has `Launch.lua`, `HeadlessWrapper.lua`, `_SimpleGraphic.def.lua` and none of the excluded files); `test_fetch_urls_use_version_tag` (fake fetch records URLs: both contain `/v0.27.0/src/`); `test_reuses_ready_copy` (second call → fetch not called); `test_removes_old_versions` (existing `pob-0.26.0` removed).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement `prepare_runtime`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: prepare PoB2 runtime copy with headless files`.

---

### Task 3: Engine worker, bridge protocol, client

**Files:**
- Create: `src/poe2_advisor/models.py`, `src/poe2_advisor/engine/__init__.py`, `engine/host.py`, `engine/bridge.lua`, `engine/client.py`, `tests/test_engine.py`

**Interfaces:**
- Produces (`models.py`, all dataclasses with `to_dict()`):
  - `Gem(name: str, gem_id: str, is_support: bool, enabled: bool, tier: int | None, family: str | None)`
  - `SkillGroup(index: int, label: str, gems: list[Gem], dps: float, support_slots: int | None)`. `label` = active gem names joined by ` + `. `support_slots` = number of support sockets if PoB2 exposes it, else `None`.
  - `Stats(total_dps: float, combined_dps: float, total_ehp: float, life: float, energy_shield: float, evasion: float, warnings: list[str])`. `combined_dps` is the ranking DPS everywhere.
  - `CharacterSummary(class_name: str, ascendancy: str | None, level: int)`. No character name.
- Protocol: worker prints `{"ready": true, "version": "<pob version>"}` once initialized. Requests are `{"id": int, "cmd": str, "args": {}}`. Responses are `{"id": int, "ok": bool, "result": any, "error": str | null}`, one line each, flushed. Lua errors in a command become `ok: false`, and the loop continues.
- `host.py`: `python -m poe2_advisor.engine.host <runtime_dir>` runs `chdir(runtime_dir)`, `os.add_dll_directory`, loads `lua51.dll` via ctypes (as in the spike: `luaL_newstate`, `luaL_openlibs`, `luaL_loadfile`, `lua_pcall`, `lua_tolstring`), then runs `bridge.lua` from the package directory.
- `bridge.lua` commands in this task:
  - `load_character {path}` → `CharacterSummary` dict. Decodes JSON with `dkjson`; uses `.character` if present; `newBuild()`, then `importTab:ImportPassiveTreeAndJewels(char)`, `calcsTab:BuildOutput()`, `importTab:ImportItemsAndSkills(char)`, `OnFrame`.
  - `load_build_xml {path}` → `CharacterSummary` via `loadBuildFromXML`.
  - `list_skills` → `[SkillGroup]`. The DPS of each group is computed by temporarily setting `build.mainSocketGroup`; the main group is restored afterwards.
  - `set_main_skill {index}` → `{}`.
  - `stats` → `Stats` from `calcsTab.mainOutput` (`TotalDPS`, `CombinedDPS`, `TotalEHP`, `Life`, `EnergyShield`, `Evasion`), with warnings from `build.controls.warnings`/calc warnings when present (empty list otherwise).
  - Every recalculation goes through one Lua helper `recalc()`: `build.buildFlag = true; calcsTab:BuildOutput(); runCallback("OnFrame")`.
- `client.EngineClient(runtime_dir: Path, config: AppConfig)`: `start() -> str` (returns version, waits for ready line within startup timeout), `request(cmd: str, timeout: float | None = None, **args) -> Any` (raises `EngineTimeout` after the timeout and restarts the worker; raises `EngineError(message)` on `ok: false`), `close()`. `restart()` re-runs `start()` and replays the last `load_*` command and the last `set_main_skill`/`set_preset`, so state survives restarts. stdout/stderr are read on threads; non-JSON lines (PoB console prints) are ignored.

- [ ] **Step 1: Write failing tests:** `test_timeout_restarts_worker` uses a fake worker script (a tiny Python process speaking the protocol that sleeps on cmd `hang`) injected via `EngineClient(..., worker_cmd=[...])`. It asserts `EngineTimeout` is raised, then a following `request("ping")` succeeds. `test_engine_error_keeps_worker` (fake replies `ok:false` → `EngineError`, next request works). `@pytest.mark.engine test_real_engine_lists_shadow_skills`: real runtime + `POE2_FIXTURE` → `load_character` returns `class_name == "Shadow"` and the level from the fixture; `list_skills` has ≥ 1 group with `dps > 0`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement `models.py`, `host.py`, `bridge.lua` (commands above plus `ping`), `client.py` with optional `worker_cmd` for tests.
- [ ] **Step 4:** Run `pytest tests/test_engine.py -v` → PASS (the engine test passes when the fixture is set, skips otherwise).
- [ ] **Step 5:** Commit `feat: PoB2 engine worker and client`.

---

### Task 4: Presets and main-skill default

**Files:**
- Modify: `engine/bridge.lua`, `tests/test_engine.py`

**Interfaces:**
- Produces bridge commands:
  - `set_preset {preset: "boss"|"mapping"}` sets `configTab.input.enemyIsBoss` to `"Boss"` or `"None"`, calls `configTab:BuildModList()`, then `recalc()`.
  - `set_condition {var: str, value: bool}` → `Stats` after recalculation. The value is left set; the caller resets it.
- Python helper `client.default_main_skill(groups: list[SkillGroup]) -> int`: the highest-`dps` group whose label is not a default attack (labels starting with `Dagger Stab`, `Default Attack`, or matching a gem whose `gem_id` contains `PlayerDefault`). Falls back to the highest `dps`.

- [ ] **Step 1: Write failing tests:** `test_default_main_skill_skips_default_attack` (pure: groups Dagger Stab 205 / Blade of Night 88 → index of Blade of Night). `@engine test_preset_changes_dps` (boss vs mapping `combined_dps` differ). `@engine test_condition_roundtrip` (set `conditionEnemyShocked` true then false → final stats equal the original).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: presets, conditions and default main skill`.

---

### Task 5: Support what-if commands (bridge)

**Files:**
- Modify: `engine/bridge.lua`, `tests/test_engine.py`

**Interfaces:**
- Produces bridge commands (group = 1-based socket group index):
  - `support_candidates {group, max_tier}` → `[{gem_id, name, tier, family, lineage}]`. Includes support gems (`gemData.tags.support`) that `calcLib.canGrantedEffectSupportActiveSkill(gemData.grantedEffect, <that group's active skill>)` accepts. The active skill comes from `calcsTab.mainEnv.player.activeSkillList` entry whose `socketGroup` is the group. Non-lineage gems need `Tier <= max_tier`. Lineage gems (`tags.lineage`) are always included, flagged `lineage: true`. Gems already in the group are excluded.
  - `support_remove {group, gem_index}` → `Stats` with that gem disabled. It restores the gem afterwards (`ProcessSocketGroup` + `recalc()` before returning).
  - `support_add {group, gem_id, replace_index: int | null}` → `Stats` with the gem appended, or put in place of `replace_index`, at level 1, quality 0. It restores afterwards.
  - `group_dps {group}` → `combined_dps` of that group as main skill. Used to measure the loss in the group a gem would move from.

- [ ] **Step 1: Write failing tests (@engine):** `test_candidates_exclude_incompatible` (Blade of Night group candidates do not contain `Heavy Swing`); `test_remove_brutality_raises_dps` (fixture Blade of Night group, remove `Brutality II` → `combined_dps` higher than base; this is the conflict the spike found); `test_add_then_state_restored` (after `support_add`, `stats` equals the pre-call stats).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: support what-if commands`.

---

### Task 6: Support analysis

**Files:**
- Create: `src/poe2_advisor/analysis/__init__.py`, `analysis/supports.py`, `tests/test_supports.py`

**Interfaces:**
- Consumes: `EngineClient.request`, `SkillGroup`, `AppConfig`, `max_tier`.
- Produces:
  - `models.SupportOption(kind: "remove"|"add"|"swap", gem_name: str, gem_id: str, tier: int | None, replaces: str | None, dps_before: float, dps_after: float, pct: float | None, move_from: str | None, move_from_loss_pct: float | None, conflict: bool, lineage: bool)` (add it to `models.py`).
  - `supports.analyze_supports(engine, groups: list[SkillGroup], main_index: int, level: int, config: AppConfig, blacklist: Blacklist) -> list[SupportOption]`, sorted by `dps_after` descending.
  - `supports.Blacklist(path: Path)`: `contains(gem_id) -> bool`, `add(gem_id)`, persisted as JSON in `data_dir\hang_blacklist.json`.
- Rules:
  - `pct = (after - before) / before * 100`, or `None` when `before == 0`.
  - A `remove` whose `pct > 0.5` has `conflict = True`.
  - Candidates come from `support_candidates` with `max_tier(config.support_tier_by_level, level)`.
  - If the group has a free support slot, the option is `add`. Otherwise it is `swap` against the existing support whose removal costs least (`replaces` = its name).
  - If any other group has a gem with the same `family`, set `move_from` to that group's label and `move_from_loss_pct` to the loss from `group_dps` with that gem removed (`support_remove` on that group).
  - `EngineTimeout` on a candidate → `blacklist.add(gem_id)`, skip, continue. Blacklisted gems are never tried.
  - Keep options with `dps_after > dps_before * 1.005`, plus all conflicts. Cap at 8 non-lineage and 3 lineage.
  - Free slot count = `SkillGroup.support_slots`; `None` is treated as "has a free slot" if the group has fewer than 5 supports.

- [ ] **Step 1: Write failing tests** with a fake engine object (dict-driven responses): `test_conflict_flagged_when_removal_raises_dps`; `test_zero_base_dps_has_no_percent` (`pct is None`, no ZeroDivisionError); `test_hung_candidate_is_blacklisted_and_skipped` (fake raises `EngineTimeout` for one gem → it is in the blacklist file, the other candidates are returned, and a second run never requests it); `test_move_from_reported_for_same_family`; `test_swap_when_slots_full`; `test_tier_limit_passed_to_engine` (level 35 → `max_tier` 2 sent).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: support gem analysis`.

---

### Task 7: Passive analysis

**Files:**
- Modify: `engine/bridge.lua`
- Create: `analysis/passives.py`, `tests/test_passives.py`

**Interfaces:**
- Bridge `passive_candidates {max_points}` → `[{target_id, target_name, nodes: [id...], node_names: [...], points}]`. Covers unallocated, non-ascendancy nodes in `build.spec.nodes` with `pathDist <= max_points`. `nodes` is `node.path` (ids). Only "notable", "keystone" or stat nodes count as targets; travel nodes are not targets.
- Bridge `passive_eval {nodes}` → `Stats`, using `calcFunc, base = calcsTab:GetMiscCalculator()` and `calcFunc({ addNodes = { [nodeObj] = true, ... } })`.
- Produces `models.PassiveOption(target_name: str, node_names: list[str], points: int, dps_pct: float | None, ehp_pct: float | None, life_delta: float, es_delta: float, evasion_delta: float, kind: "damage"|"defence")`.
- `passives.analyze_passives(engine, base: Stats, max_points: int = 3) -> list[PassiveOption]`. The options are the top 2 by `dps_pct / points` (kind `damage`) and the top 2 by `ehp_pct / points` (kind `defence`, EHP primary as in spec 6.1). An option that is in both lists appears once, as damage.

- [ ] **Step 1: Write failing tests:** fake-engine `test_ranks_by_gain_per_point` (a 1-point +5% beats a 3-point +12%); `test_returns_damage_and_defence_options`; `@engine test_real_passives_nonempty` (fixture → at least one option).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: passive node analysis`.

---

### Task 8: Skill pairing analysis

**Files:**
- Modify: `engine/bridge.lua`
- Create: `analysis/pairings.py`, `tests/test_pairings.py`

**Interfaces:**
- Bridge `skill_gems {max_tier}` → `[{gem_id, name, tier, tags: [str]}]` for active (non-support) gems with `Tier <= max_tier`.
- `pairings.CONDITIONS: list[tuple[var, label_th, tags]]`. Exact values:
  `("conditionEnemyShocked","ศัตรูติด Shock",["lightning"])`, `("conditionEnemyElectrocuted","ศัตรูติด Electrocute",["lightning"])`, `("conditionEnemyChilled","ศัตรูติด Chill",["cold"])`, `("conditionEnemyFrozen","ศัตรูติด Freeze",["cold"])`, `("conditionEnemyIgnited","ศัตรูติด Ignite",["fire"])`, `("conditionEnemyPoisoned","ศัตรูติด Poison",["chaos"])`, `("conditionEnemyBleeding","ศัตรูติด Bleed",["physical"])`, `("conditionEnemyArmourBroken","เกราะศัตรูแตก",["physical"])`, `("conditionEnemyDazed","ศัตรูติด Daze",["physical"])`, `("conditionEnemyPinned","ศัตรูติด Pin",["physical"])`, `("conditionEnemyCursed","ศัตรูโดน Curse",["curse"])`, `("conditionEnemyBlinded","ศัตรูติด Blind",[])`.
- Produces `models.PairingOption(condition_label: str, dps_pct: float | None, candidate_skills: list[str], measured: bool)`.
- `pairings.analyze_pairings(engine, base: Stats, owned: list[SkillGroup], level: int, config) -> list[PairingOption]`. For each condition: `set_condition` true, then false. Keep conditions with gain > 1%, top 4. `candidate_skills` = owned active skills whose tags match first (prefixed `(มีแล้ว) `), then obtainable skill gems with matching tags, at most 5 in total. A condition with an empty tag list is kept with `candidate_skills = []`. `measured = True` for all engine-measured ones. Claude may add mechanic-only pairings later, which have `measured = False`.

- [ ] **Step 1: Write failing tests:** fake-engine `test_condition_reset_after_measure` (every true is followed by false); `test_owned_skills_listed_first`; `test_small_gains_dropped`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: skill pairing analysis`.

---

### Task 9: Explainer via Claude Code CLI

**Files:**
- Create: `src/poe2_advisor/explainer.py`, `tests/test_explainer.py`

**Interfaces:**
- Produces:
  - `models.Explanation(status: "ok"|"pending"|"unavailable", sections: dict[str, list[dict]], message: str | None)`. The `sections` keys are `supports`, `pairings`, `passives`. Each item is `{title, why, pros, cons, option_ref}`, where `option_ref` is the index into the analysis list.
  - `explainer.Explainer(config, runner: Callable[[list[str], str, float], tuple[int, str]] = subprocess_runner)`: `available() -> bool` (`claude --version` exits 0); `explain(analysis_dict: dict) -> Explanation` (sync, cached by sha256 of the canonical JSON in `data_dir\explain_cache\`); `explain_async(analysis_dict, on_done: Callable[[Explanation], None]) -> None`. Only one job runs at a time: a newer call cancels the older one, and the older one's subprocess is killed.
- Command: `claude -p --output-format json` with the prompt on stdin. The model is left to the CLI default unless `config.claude_model` is set. The CLI's JSON envelope holds the reply text. The reply itself must be JSON matching `sections`; parse it. On a non-zero exit, a timeout (`claude_timeout_s`) or unparseable output, return `unavailable` with message `ยังไม่มีคำอธิบาย (Claude Code ไม่พร้อม)`.
- Prompt (Thai output) must state: give 2–3 options per section from the given options only; use only the numbers provided; explain the game mechanic behind each; output only JSON in the given schema. The input strips any `name`/account fields (assert in test).

- [ ] **Step 1: Write failing tests** with a fake runner: `test_parses_cli_json_envelope`; `test_cache_hit_skips_cli`; `test_missing_cli_returns_unavailable`; `test_non_json_output_returns_unavailable`; `test_prompt_has_no_character_name`; `test_newer_job_cancels_older`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: Claude Code explainer`.

---

### Task 10: Watcher and analysis service

**Files:**
- Create: `src/poe2_advisor/watcher.py`, `analysis/service.py`, `tests/test_service.py`

**Interfaces:**
- `watcher.FileWatcher(paths: list[Path], on_change: Callable[[Path], None], interval_s: float = 1.0)`: `start()`, `stop()`. Polls mtime+size and fires after the value has been stable for two polls, so a file mid-write is not read.
- `service.AppState` dict published to the UI:
  `{status: "starting"|"no_pob"|"outdated_pob"|"loading"|"analyzing"|"ready"|"error", warnings: [str], source: str, updated_at: iso, preset, character: CharacterSummary|None, main_skill: int|None, skills: [SkillGroup], stats: Stats|None, supports: [SupportOption], pairings: [PairingOption], passives: [PassiveOption], best: {supports: int|None, pairings: int|None, passives: int|None}, explanation: Explanation}`.
  `best` is index 0 of each list (the "เฉลยเลย" answer, no Claude call).
- `service.AnalysisService(config, engine_factory, explainer, publish: Callable[[dict], None])`:
  - `start()`: discover PoB2 → status `no_pob` (warning `ไม่พบ Path of Building 2 ที่ <path>`) or `outdated_pob`. Otherwise prepare the runtime and start the engine; watch `character_file` plus the selected build file.
  - `select_source(kind: "character"|"build", path: Path | None)`.
  - `set_main_skill(index)` (remembered per `class+ascendancy+level-band` in `data_dir\prefs.json`).
  - `set_preset(name)`.
  - Each change runs `analyze()` on one worker thread. A generation counter is bumped per trigger, and results from an older generation are dropped. Order: load → skills → stats → publish (numbers first) → supports → publish → passives → publish → pairings → publish → `explain_async` → publish on done.

- [ ] **Step 1: Write failing tests** (fake engine + fake explainer + collected publishes): `test_state_reports_missing_pob`; `test_numbers_published_before_explanation`; `test_newer_file_supersedes_running_analysis` (a second trigger during a slow fake analysis → the final published state comes from the second file only); `test_watcher_waits_for_stable_file`; `test_best_is_first_option`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: file watcher and analysis service`.

---

### Task 11: Web server, dashboard, launcher

**Files:**
- Create: `src/poe2_advisor/server.py`, `src/poe2_advisor/__main__.py`, `web/index.html`, `web/app.js`, `web/style.css`, `start.bat`, `tests/test_server.py`
- Modify: `README.md` (run instructions in Thai)

**Interfaces:**
- `server.create_app(service: AnalysisService) -> FastAPI`, bound to `127.0.0.1` only:
  - `GET /` serves the dashboard.
  - `GET /api/state` returns the current `AppState`.
  - `WS /ws` pushes `AppState` on every publish.
  - `POST /api/main-skill {index}`, `POST /api/preset {preset}`, `POST /api/source {kind, path}`, `GET /api/builds` (lists `*.xml` names in the builds folder).
- `python -m poe2_advisor` starts the service and uvicorn on `config.port`, then opens the browser at `http://127.0.0.1:<port>`.
- `start.bat` activates `.venv` and runs that.
- Dashboard layout follows spec §5.6:
  - Header: class/ascendancy/level, last update time, preset toggle (`บอสเนื้อเรื่อง` / `เคลียร์ม็อบ`), the comparison disclaimer, warning banner.
  - Left: skill list with DPS. Clicking a skill sets the main skill.
  - Right: three cards `Support`, `สกิลคู่`, `Passive ถัดไป`. Each card shows 2–3 options (title, DPS before→after, % change, explanation why/pros/cons when available, labels `ต้องใช้ Uncut Support tier X`, `ย้ายมาจาก X (-Y%)`, `ขัดกัน`, `ถ้าเจอ` for lineage, `ไม่มีตัวเลข` when unmeasured) and a `เฉลยเลย` button that highlights the `best` option.
  - Status line `กำลังคำนวณ…` while analyzing.
  - Dark theme, base font ≥ 18px.

- [ ] **Step 1: Write failing tests** (FastAPI `TestClient`, fake service): `test_state_endpoint`; `test_ws_pushes_on_publish`; `test_server_binds_localhost_only` (`create_app` config / `__main__` host is `127.0.0.1`); `test_main_skill_post_calls_service`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement server, `__main__`, dashboard files, `start.bat`, README. **Step 4:** Run `pytest -v` (whole suite) → PASS.
- [ ] **Step 5: Manual end-to-end check:** run `start.bat`, then import the character in PoB2. Within ~60 s of first start (and ~10 s afterwards) the dashboard shows the Shadow's skills with DPS, a Brutality II conflict option on Blade of Night, passive options, pairing options. Then an explanation appears or the unavailable message. Record the result in the commit message.
- [ ] **Step 6:** Commit `feat: dashboard, server and launcher` and push to `origin main`.
