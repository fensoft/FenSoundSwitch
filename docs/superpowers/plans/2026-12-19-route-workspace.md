# Route Workspace Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans for inline execution and final fresh-context review.

**Goal:** Implement approved route list + B detail blocks in the real command center.
**Architecture:** Route-owned source/settings and meter lifecycle; primary snapshot exposes cached measurements; isolated routes.js manages per-route drafts and inline declarative forms.
**Tech Stack:** Python 3.10, existing Tk workers and MQTT, plain HTML/CSS/JavaScript.
**Spec:** [Approved design](../specs/2026-12-19-route-workspace-design.md)

## Global constraints

Current branch per user request, preserve prior uncommitted changes. No commit/push requested. No live hardware, broker, user settings or app validation. Keep volume writes serialized and metering read-only/off Tk. No dependency additions.

## Review focus

- Refresh must not erase edits, collapse advanced sections or move focus.
- Out-of-order endpoint and source discovery cannot mutate another route.
- Empty input and changed output must validate correct provider parameters.
- Disabled MQTT must not lose source selection or require broker fields.
- Meter samples from replaced runtimes must not reach UI or MQTT.

## Task 1 — Route audio ownership and primary API

Files: settings.py, plugin_manager.py, gui.py, tests/test_route_workspace.py.
- [x] Test schema-13 source migration, schema-14 roundtrip in temp settings, invalid sources and old defaults.
- [x] Add independent source field, move manager-created route sampler out of MQTT runtime, expose bounded cached level snapshots with expiry and identity checks.
- [x] Test stopped/replaced sampling, MQTT independence, saving changed output and duplication identities. Preserve existing modal/native compatibility.

## Task 2 — Inline workspace

Files: web/routes.js, web/app.js, web/app.css, web/index.html, web/i18n.js.
- [x] Add failing hardware-free regressions for field grouping, draft preservation, endpoint request identity, empty input, save/new/duplicate behavior and live-only updates.
- [x] Implement list + grid detail forms with endpoint-specific controls/actions and source selector. Reuse existing validation and rendering utilities.
- [x] Match approved shell spacing/theme, preserve other pages and native focus; translate user-visible labels.

## Task 3 — Validate and review

- [x] Mocked browser preview with real application assets (not app launch); check selection, edits across polling, disabled MQTT, layout, save/retry and source refresh.
- [x] Full Python suite, compileall, pip check, build-script parse only, JS tests/syntax and diff checks.
- [x] Update README, architecture, AGENTS and changelog; fresh-context reviewer; fix important findings test-first.

## Execution record

Design approved and user said go. Existing source selection was nested in mqtt_sync; separating ownership is necessary to preserve it when MQTT is disabled. Prior modal wizard retained as compatibility code; primary route entry points will use the workspace.


Completed on 2026-12-19 without launching the application or touching live devices.

- Python: 642 tests executed, 640 passed and 2 skipped. The asset-coverage test
  now reads both app.js and the extracted routes.js module.
- JavaScript: route_workspace, route_audio_level, route_mqtt_sync and
  slot_editor_refresh regression suites passed; all changed scripts parsed.
- Browser with real packaged assets and a fake bridge: 14 checks passed,
  including draft/focus preservation, navigation, empty input, independent
  source, frozen-save controls and retry, endpoint ordering/automatic discovery,
  duplication and post-save refresh failure, missing-meter state.
- Layout inspected in light and dark schemes; 640px view has no horizontal
  overflow; forced-colors selection has an explicit Highlight border.
- compileall, pip check, build-script parser-only checks and both git whitespace
  checks passed. No standalone/installer build was run. No lint/type-check
  configuration exists. Live hardware/OS manual validation remains unperformed.
- Final fresh-context review reported two important issues: edits during save
  and native duplication of independent source. Both fixed and regression-tested.
  The minor automatic endpoint discovery issue was also fixed and browser-tested.
- Review exclusions accepted: live operations forbidden; earlier diagnostics/MQTT
  outside workspace integration already reviewed; final docs and full validation
  completed by the coordinator. No commit, push or tag created.
