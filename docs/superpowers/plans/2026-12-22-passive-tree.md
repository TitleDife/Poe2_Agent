# Uncut-only Supports + Passive Tree View Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Drop lineage supports from advice, and add a full-screen `ต้นไม้` tab that draws the user's real PoE2 passive tree with PoB2's own art, highlights allocated nodes and recommended paths, and evaluates any clicked node with PoB2's calculator.

**Architecture:** A converter turns PoB2's `*.dds.zst` texture arrays into PNG sprite sheets in the user's data dir. New bridge commands export the tree layout (positions/connections computed by PoB2), the allocated state, and a per-node evaluation (PoB path + misc calculator). The service caches layout, exposes eval through the thread-safe engine client with a generation check, and the dashboard renders the tree on a canvas with pan/zoom/LOD.

**Tech Stack:** Python 3.11, FastAPI, PoB2 Lua via existing bridge, `zstandard` + `Pillow`, vanilla JS canvas.

**Spec:** `docs/2026-12-22-passive-tree-design.md` (extends `docs/2026-12-22-poe2-advisor-design.md`).

## Global Constraints

- Every v1 constraint still holds: never read/copy/send PoB2 `Settings.xml`; never write into the PoB2 install or the user's Builds folder; no character/account names to Claude; real character fixture never in git; server bound to 127.0.0.1 with the existing Host/Origin guard.
- Converted art lives only in `<data_dir>/tree-assets-<pob_version>/` (outside the repo); never committed or sent anywhere.
- Numbers shown for a clicked node come from PoB2's calculator (`GetMiscCalculator`, same as `passive_eval`) and PoB2's own path (`node.path`/`node.pathDist`).
- Support advice: no gem with `tags.lineage`, no Tier 0, no tier above the area-level max tier. Gems already socketed may still be analysed for removal/swap-out.
- UI Thai, game names English, game text inserted with textContent only. Exact strings: tab `ต้นไม้`, main tab `หน้าหลัก`, card button `ดูบนต้นไม้`, unreachable `เดินไปไม่ถึงจากต้นไม้ตอนนี้`, fallback warning `แปลงรูปต้นไม้ไม่สำเร็จ — แสดงแบบเรียบ`, recenter `กลับไปตำแหน่งตัวละคร`, busy `กำลังคำนวณ…`.
- Colours: damage path orange, defence path blue, clicked-node path white. Side panel font ≥ 18px.
- Engine requests keep the 5 s default timeout; the tree must never break or restart the running analysis.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. No push from implementers.

## Review Focus

1. Import a new character while a node eval is in flight → the stale answer is dropped (generation check), the panel shows the new state.
2. Conversion fails (missing/unknown DDS format) → the tab still works in plain circle/line mode with the fallback warning; the rest of the app is unaffected.
3. Clicking an allocated node, an unreachable node (other class ascendancy, no path) or a class-start node → sensible panel, no engine error surfaced raw.
4. PoB2 version changes → assets regenerate under the new version folder; old version folders are removed.
5. Path traversal on `/tree-assets/...` (`..`, absolute, encoded) → 404, never a file outside the assets folder.

---

### Task 1: Uncut-only supports

**Files:**
- Modify: `src/poe2_advisor/engine/bridge.lua` (`commands.support_candidates`)
- Modify: `src/poe2_advisor/analysis/supports.py` (drop lineage grouping, `MAX_LINEAGE`)
- Modify: `src/poe2_advisor/models.py` (`SupportOption.lineage` removed)
- Modify: `src/poe2_advisor/web/app.js` (remove `lineage` label)
- Test: `tests/test_engine.py`, `tests/test_supports.py`, `tests/test_server.py` if it references lineage

**Interfaces:**
- Produces: `support_candidates` items `{gem_id, name, tier, family}` (no `lineage` key); every item has `1 <= tier <= max_tier`.

- [ ] **Step 1: Failing tests.** Engine: `test_support_candidates_exclude_lineage` — on the fixture at max_tier 5, `set(c) == {"gem_id","name","tier","family"}`, all tiers in 1..5, and no candidate name in `{"Zerphi's Infamy","Uul-Netol's Embrace"}`. Update existing `test_support_candidates*` key-set assertions. Fake-engine: `test_no_lineage_section` — `analyze_supports` returns at most `MAX_PLAIN` add/swap options plus removals and `SupportOption` has no `lineage` attribute.
- [ ] **Step 2: Run** `.venv/Scripts/python -m pytest tests/test_supports.py -q` and engine test (env `POE2_FIXTURE`, `-m engine`) → FAIL.
- [ ] **Step 3: Implement.** Bridge condition becomes `not lineage and tier and tier >= 1 and tier <= maxTier`. Remove lineage from candidate dicts, `SupportOption`, `analyze_supports` result assembly, and the UI label code/`T.lineage`.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat: recommend only supports from uncut support gems`.

### Task 2: Tree art converter

**Files:**
- Create: `src/poe2_advisor/tree_assets.py`
- Modify: `pyproject.toml` (add `zstandard`, `Pillow` to dependencies)
- Test: `tests/test_tree_assets.py`

**Interfaces:**
- Produces: `prepare_tree_assets(runtime_dir: Path, pob_version: str, data_dir: Path) -> Path | None` — returns `<data_dir>/tree-assets-<pob_version>` containing PNG sprite sheets and `manifest.json`; returns None (and logs) on any failure. Idempotent: returns the existing folder when its `.ready` marker exists. Builds in `<name>.partial`, writes `.ready`, renames; deletes other `tree-assets-*` folders after success.
- `manifest.json`: `{"sprites": {"<icon key>": {"sheet": "<file>.png", "x": int, "y": int, "w": int, "h": int}}, "images": {"<asset name>": "<file>.png"}}`. Icon keys are exactly the keys of `ddsCoords[file]` in `TreeData/<latest>/tree.lua` (parse `tree.json` in the same folder rather than Lua). Duplicated keys across files (e.g. `skills` vs `skills-disabled`) are disambiguated by prefixing the source base name: `"<base>|<key>"` where base is the file name up to the first `_<digits>` (e.g. `skills`, `skills-disabled`, `group-background`); the JS side looks up `"skills|<icon>"` for active and `"skills-disabled|<icon>"` for inactive.
- `images` copies every PNG in the tree data folder (orbit art etc.) keyed by file stem.

**Decoding (proved by spike):** zstd-decompress; DDS header at 0..128, DX10 header at 128..148 (`dxgi, dim, misc, arraySize, misc2`); BC1/BC1_SRGB (71/72) 8 bytes per 4×4 block, else 16 (BC7 98/99 etc.); layer size = sum over mips of `ceil(w/4)*ceil(h/4)*bpb`; layer i (0-based; `ddsCoords` values are 1-based) starts at `148 + i*layer`; build a single-layer single-mip DDS (copy header, set mipMapCount=1 at offset 28, clear DDSD_MIPMAPCOUNT 0x20000 in flags at offset 8, DX10 arraySize=1) with that layer's top mip and open it with Pillow.

- [ ] **Step 1: Failing tests.** Build in the test a synthetic `skills_4_4_BC1.dds.zst` with 3 layers (BC1 block with color0=red 0xF800, color1=0, indices 0 → solid red; layer 2 blue 0x001F), a `tree.json` with `ddsCoords: {"skills_4_4_BC1.dds.zst": {"A": 1, "B": 2}}`, and one `x.png`. Tests: `test_converts_layers_to_sprites` (manifest has `skills|A`,`skills|B`, pixel at sprite B is blue), `test_ready_folder_is_reused` (second call does not rewrite; mtime unchanged), `test_old_versions_removed`, `test_bad_file_returns_none` (garbage .zst → None, no `.partial` left), `test_images_copied`. Engine-marked: `test_real_tree_assets` converts the real runtime (`%LOCALAPPDATA%/poe2-advisor/pob-*`), asserts > 1000 sprites and a known icon key from the fixture's allocated notable exists.
- [ ] **Step 2: Run** → FAIL. **Step 3:** implement. **Step 4:** run → PASS; record conversion time and output size of the real run in the report.
- [ ] **Step 5: Commit** `feat: convert PoB2 tree art to PNG sprite sheets`.

### Task 3: Bridge tree commands

**Files:**
- Modify: `src/poe2_advisor/engine/bridge.lua`
- Modify: `src/poe2_advisor/models.py` (`PassiveOption.node_ids`), `src/poe2_advisor/analysis/passives.py`
- Test: `tests/test_engine.py`, `tests/test_passives.py`

Read PoB2's own drawing code first (`Classes/PassiveTreeView.lua`, `Classes/PassiveTree.lua` in the runtime copy) and mirror how it decides node type, icon, frame overlay, group background, and straight vs orbit-arc connectors.

**Interfaces (Produces):**
- `tree_layout` → `{"version": str, "bounds": {"min_x","min_y","max_x","max_y"}, "orbit_radii": [number...], "nodes": [{"id","x","y","name","type","icon","stats":[str],"group","orbit","orbit_index","ascendancy":str|null,"class_start":bool}], "connections": [{"a","b","arc": null | {"cx","cy","r","start","end"}}], "groups": [{"id","x","y","background":str|null}]}` — `type` ∈ `normal|notable|keystone|jewel|attribute|class_start|ascendancy_start|ascendancy`. Includes every non-ascendancy node plus only the current character's ascendancy nodes. Arc angles in radians in the canvas coordinate system the JS uses (document the convention in a comment and in the report).
- `tree_state` → `{"allocated": [id...], "points_used": int, "points_total": int|null, "class_start": id|null, "ascendancy": str|null}`. `points_total` only if PoB2 computes it; otherwise null.
- `tree_eval {node_id}` → `{"node_id", "status": "add"|"allocated"|"unreachable", "points": int, "path_ids": [id...], "path_names": [str...], "before": Stats, "after": Stats|null}` — path in tree→target order; for `allocated`, `after` = stats with that node removed via misc calculator `removeNodes` if PoB2 supports it, else null; `unreachable` when no `node.path`.
- `passive_candidates` items gain `nodes` already (ids); `PassiveOption` gains `node_ids: list[int]` (same order as `node_names`, target first), filled by `analyze_passives`.

- [ ] **Step 1: Failing tests** (engine, fixture): `test_tree_layout_shape` (> 1000 nodes, every connection endpoint exists in nodes, no other-class ascendancy nodes, bounds contain all nodes); `test_tree_state_matches_character` (allocated non-empty, includes class_start); `test_tree_eval_add_matches_passive_eval` (pick a candidate from `passive_candidates(max_points=3)`; `tree_eval(target)` path == reversed candidate nodes and `after.combined_dps` equals `passive_eval(nodes)` within 1e-6; build stats unchanged afterwards); `test_tree_eval_allocated_and_unreachable`; `test_tree_eval_unknown_node_errors`. Fake-engine: `test_passive_options_carry_node_ids`.
- [ ] **Step 2: Run** → FAIL. **Step 3:** implement. **Step 4:** run → PASS; report `tree_layout` JSON size and time.
- [ ] **Step 5: Commit** `feat: export passive tree layout, state and node evaluation from PoB2`.

### Task 4: Service and server for the tree

**Files:**
- Modify: `src/poe2_advisor/analysis/service.py`, `src/poe2_advisor/server.py`
- Test: `tests/test_service.py`, `tests/test_server.py`

**Interfaces:**
- Consumes: Task 2 `prepare_tree_assets`, Task 3 commands.
- Produces:
  - AppState gains `"tree": {"allocated": [...], "points_used", "points_total", "class_start", "ascendancy", "assets": "ok"|"fallback"|"pending", "summary": str|null}` (summary filled by Task 6; null until then). `tree_state` is requested in `_analyze` right after `stats`. Asset preparation runs once per PoB version on the worker after the first numbers are published (never delaying them); on None → `assets: "fallback"` and the Thai fallback warning in `warnings`.
  - `AnalysisService.tree_layout() -> dict | None` — cached per (pob version, ascendancy/class); fetched via the engine on first use; None before the engine is ready.
  - `AnalysisService.tree_eval(node_id: int) -> dict` — runs `tree_eval` through the engine client from the calling thread (EngineClient is lock-protected), records the generation before and returns `{"stale": true}` if it changed; cached per (gen, preset, main skill, node_id). Engine errors → `{"error": "<Thai message>"}`.
  - Routes: `GET /api/tree/layout` (503 until ready), `POST /api/tree/eval {node_id:int}`, `GET /tree-assets/{path}` serving only files inside the current assets folder (resolve and check containment; 404 otherwise), `GET /tree-assets/manifest.json` included.
- [ ] **Step 1: Failing tests:** fake engine — tree state in published state; assets fallback warning; eval cache hit (one engine call for two evals); stale result when a trigger happens mid-eval; eval while analysis is running returns without corrupting the analysis result; server — traversal attempts (`../x`, `%2e%2e/`, absolute) → 404; layout 503 before ready.
- [ ] **Step 2–4:** run FAIL → implement → PASS (full suite).
- [ ] **Step 5: Commit** `feat: serve passive tree layout, art and node evaluation`.

### Task 5: Tree tab in the dashboard

**Files:**
- Create: `src/poe2_advisor/web/tree.js`
- Modify: `src/poe2_advisor/web/index.html`, `src/poe2_advisor/web/app.js`, `src/poe2_advisor/web/style.css`
- Test: `tests/test_server.py` (static checks)

**Interfaces:** Consumes Task 4 routes/state. `app.js` exposes `window.showTreePath(nodeIds)` used by the passive cards' `ดูบนต้นไม้` button (switch tab, fit view to those nodes).

Behaviour (spec §5.5): tabs `หน้าหลัก`/`ต้นไม้`; canvas fills the tab, side panel right; wheel zoom around cursor, drag pan; first open fits to allocated nodes; `กลับไปตำแหน่งตัวละคร` button; toggle for recommended paths; draw group backgrounds, connections (straight/arc; allocated-to-allocated bright, others dim), node icons from sprites (`skills|` active for allocated, `skills-disabled|` otherwise) with frames; LOD — below a zoom threshold draw normal nodes as dots and skip their icons; damage paths orange, defence blue, clicked path white; hover tooltip (name + stats); click → POST eval → panel shows name, stats, points, path names, DPS/EHP/Life before→after and %, `เดินไปไม่ถึงจากต้นไม้ตอนนี้`, or `กำลังคำนวณ…`; panel also lists the 4 recommended paths with `ดู`. Fallback mode (assets "fallback" or sprite load error): circles/lines sized by type. Re-render when state.tree.allocated changes. Target smooth pan/zoom (draw only nodes in view; redraw via requestAnimationFrame).
- [ ] **Step 1: Failing tests:** page contains both tabs, the canvas, panel, recenter button text; `tree.js` served; no `innerHTML` in tree.js/app.js (grep test).
- [ ] **Step 2–4:** FAIL → implement → PASS; `node --check` on JS if node exists.
- [ ] **Step 5:** Manual check against the real app with `POE2_ADVISOR_NO_BROWSER=1`: fetch layout, manifest and a few sprite PNGs over HTTP; record sizes and timings. (Visual browser check is done by the controller.)
- [ ] **Step 6: Commit** `feat: passive tree tab with PoB2 art, paths and click-to-evaluate`.

### Task 6: "Where you are" summary from Claude

**Files:**
- Modify: `src/poe2_advisor/explainer.py`, `src/poe2_advisor/analysis/service.py`, `src/poe2_advisor/web/tree.js` (or app.js)
- Test: `tests/test_explainer.py`, `tests/test_service.py`

**Interfaces:**
- Explainer prompt gains input key `tree` = `{"allocated_notables": [names], "allocated_keystones": [names], "class": ..., "ascendancy": ..., "level": ...}` (game names only) and output key `tree_summary` (Thai, 1–2 sentences). `_parse_reply` accepts a missing/invalid `tree_summary` without failing the other sections. `Explanation` gains `tree_summary: str | None`.
- Service copies `explanation.tree_summary` into `state.tree.summary`. Notable/keystone names come from `tree_state` + layout (Task 3 may add `allocated_notables`/`allocated_keystones` name lists to `tree_state` instead; implementer's call, document it).
- [ ] **Step 1: Failing tests:** prompt contains notable names and no character/account name; reply with `tree_summary` parsed; reply without it still ok; service puts it in `state.tree.summary`; cache key includes the allocated set.
- [ ] **Step 2–4:** FAIL → implement → PASS.
- [ ] **Step 5: Commit** `feat: Claude summary of where the passive tree is heading`.
