# Shared AVR Features Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement task-by-task.

**Goal:** Four capability-filtered AVR automation actions shared across brands.
**Architecture:** Abstract receiver slot base, brand command implementations,
manager-owned grouped adapter, editor-only projection of legacy slots.
**Tech Stack:** Python 3.10, unittest, existing declarative UI.
**Spec:** [Design](../specs/2026-12-18-shared-avr-features-design.md)

## Global constraints

No live hardware, credentials, settings, app startup or network validation.
Preserve routes and existing persisted actions; no schema bump or dependencies.

## Review focus

- Same profile ID across brands must resolve to the exact selected receiver.
- Missing/deleted profiles and unsupported capabilities must fail before I/O.
- Repeated mute must never unmute; failed confirmation must propagate.
- Actions for different profiles must not reuse a connection to another host.
- Existing saved actions must remain executable and editable.

## Task 1: Shared receiver feature contract

- [x] Add failing tests in tests/test_avr_features.py for abstract contract,
  per-brand actions/mute confirmation, isolation, cleanup and invalid parameters.
- [x] Run python -m unittest discover -s tests -p test_avr_features.py -v (RED).
- [x] Add plugins/avr_base.py and migrate five AVR classes to it; add explicit
  mute to plugins/avr_profiles.py. Each class implements
  _execute_avr_action(action_id, values) under its instance lock.
- [x] Run new tests and existing receiver suites (GREEN).

## Task 2: Grouped actions and compatibility

- [x] Add failing tests for grouped choices, dependent input options, validation,
  same-ID profiles and legacy editing/execution.
- [x] Add plugins/avr_actions.py with AvrActions, backed by an initialized AVR
  provider callback. Integrate PluginManager._slot_record and
  present_action_slot; project legacy slots in gui.py.
- [x] Run targeted suites (GREEN).

## Task 3: Documentation and final verification

- [x] Update README, architecture, changelog and repository instructions.
- [x] Run full unittest suite, compileall, pip check, build-script parse checks,
  git diff --check and git diff --cached --check.
- [x] Review changes and record actual results. Leave changes for user review;
  do not publish or build installers.

## Progress / rulings

- Worktree move skipped by user; working in place on shared-avr-features.
- Mute means explicit mute-on, not toggle; keyboard behavior stays unchanged.
- New modules live inside the already packaged plugins package; no flat
  py-modules entry is appropriate.

- Task 1: complete. New base/brand tests failed before implementation, then passed.
- Task 2: complete. Grouped options, dispatch, feature filtering and compatibility
  tests failed before implementation, then passed.
- Ruling: action creation uses an exact config snapshot factory rather than the
  route factory, because its legacy fallback could retarget a concurrently deleted
  profile. Regression test reproduced the issue and now fails closed.
- Read-only review found deleted/reordered receiver selections could silently
  default to another receiver in the existing renderer. Added canonical selection
  values and explicit empty receiver/input choices; regression tests pass.
- Review minor: lifecycle methods now abstract and profile/lock obligations
  documented. The facade ID is reserved against external-plugin collisions.
- Baseline: 571 tests, 2 skipped. Final checks use the repository .venv310 Python
  because python is not on PATH. No app launch, live receivers, or hardware checks.
- Existing screenshots inspected; unchanged because no authorized app capture.
- Changes remain uncommitted on shared-avr-features for user review.
- Final validation: 586 tests run, OK with 2 skipped; compileall, pip check,
  both build-script syntax parses and both Git whitespace checks passed.
