# Route Audio Level Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Publish real measured route audio activity to MQTT as a rolling 10-second peak.
**Architecture:** Core Audio read-only peak adapters; an independent cancellable sampler attached to each MQTT runtime; declarative source selection in route MQTT fields.
**Tech Stack:** Python 3.10, ctypes Core Audio, standard-library threading/deque, existing paho MQTT and web forms.
**Spec:** [Approved design](../specs/2026-12-19-route-audio-level-design.md)

## Global Constraints

No live hardware, broker, user settings or app launch in validation. No new dependencies. Preserve empty Input, existing topics, Tk affinity, serialized control writes and settings schema 13. Stay on the current branch per user request; leave changes uncommitted.

## Review Focus

- Missing sources must be unavailable, never reported silent.
- Expired peaks and failed reads must not survive recovery or source replacement.
- Reconnect must not replay old retained activity.
- Shutdown must prevent late sampler publications and stay bounded.
- Source discovery must not enumerate endpoints on Tk.

## Task 1: Meter and rolling sampler

Files: core_audio.py, new route_audio_level.py, pyproject.toml, tests/test_route_audio_level.py.
Interfaces: read_endpoint_peak(endpoint_id)->float and read_application_session_peak(endpoint_id, executable_path)->float, normalized 0..1. RollingPeak.sample(now, value)->float. AudioLevelSampler(read, publish).start()/stop(timeout).
- [x] Write and run failing tests for window expiry, invalid values, failure reset, cancellation and COM activation/query/release with fake boundaries.
- [x] Implement read-only meter adapters, 50ms sampling and one-second publication. Preserve application exact unique identity checks. Test returned percentages, errors and resource release.

## Task 2: MQTT and route integration

Files: plugins/mqtt_input_plugin.py, plugin_manager.py, Windows audio provider modules, tests/test_route_audio_level.py.
Interfaces: optional provider read_audio_peak()->float; MQTT runtime peak_reader callback; mqtt_sync audio_level_source = auto/off/explicit endpoint object.
- [x] Add failing tests for metadata normalization, automatic/explicit source selection, sensor discovery/state/expiry, cleanup and reconnect.
- [x] Implement source resolution without reads on Tk, independent sampling and MQTT sensor lifecycle. Disable unavailable/unsupported sources without affecting volume sync.

## Task 3: Editor and validation

Files: gui.py, web/app.js, tests/route_mqtt_sync.cjs, README.md, docs/ARCHITECTURE.md, CHANGELOG.md, AGENTS.md.
- [x] Add source picker using an asynchronous endpoint-list action, preserve saved selection across create/edit/back navigation. Test UI payload and persistence.
- [x] Document sampled digital peak semantics, topic, unavailable/expiry and exclusive-mode limitations.
- [x] Run targeted tests then full hardware-free suite, compileall, pip check, build-script parse-only checks, JS regressions and diff checks.
- [x] Perform fresh-context final review and resolve important findings; report actual evidence and no live test claim.

## Execution record

Approved in chat. Existing MQTT sync/diagnostics edits are preserved. No commits requested for this feature.

Implemented inline on the existing branch. Core meters, rolling-window expiry, failure recovery, lazy source resolution, MQTT discovery/expiry/reconnect/removal, source editor and cancellation are covered by isolated regressions. Fresh-context review found a shutdown publication race; a failing regression reproduced it and an atomic publication cutoff fixed it. Dynamic default changes and inactive endpoints invalidate measurements. No live/manual testing or commits. Final validation results follow.

Final validation: 635 unittest cases run, 633 passed and 2 skipped; three JavaScript regressions and app/i18n syntax checks passed. Compileall, pip check, both PowerShell build-script parse-only checks, and git diff checks passed. No hardware, broker, app launch, installer build or user-state access.
