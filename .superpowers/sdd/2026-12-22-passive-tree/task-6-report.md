# Task 6 report
- Names come from the bridge: `tree_state` now returns sorted `allocated_notables`/`allocated_keystones` (engine/bridge.lua; no extra request, no layout dependency, first numbers unchanged).
- explainer: `tree` input key adds TREE_RULE to the prompt; `_parse_reply` returns (sections, tree_summary), bad/missing summary -> None; `Explanation.tree_summary`; cache key covers the tree data.
- service: `_explain_input(..., tree)` adds `tree` (notables, keystones, class, ascendancy, level; no names); `_publish_explanation` copies summary to `state.tree.summary` (also for cached hits).
- UI: tree.js already rendered `state.tree.summary` via textContent (hidden when null); unchanged.
- Tests: test_explainer, test_service new tests; engine tree_state test extended (ran with fixture, passed). Full non-engine suite run.
