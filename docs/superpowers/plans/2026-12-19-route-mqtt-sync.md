# Route MQTT Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Replace MQTT input with optional bidirectional route sync while allowing empty Input.

**Architecture:** Keep route output workers authoritative. Persist MQTT sync separately from input and have MQTT callbacks queue commands through the host. Publish only confirmed state from Tk-side completion handlers.

**Tech Stack:** Python 3.10+, unittest, existing paho-mqtt 2.1.0, Tk coordination, local HTML/JavaScript UI.

**Spec:** [Approved behavior and design](../specs/2026-12-19-route-mqtt-sync-design.md)

## Global Constraints

- No live MQTT, monitor, audio, credentials, or app startup in automated validation.
- Preserve existing topics, discovery identity, broker settings, and route IDs on migration.
- Empty input never binds keyboard shortcuts; output remains required.
- MQTT threads only enqueue commands; existing serialized workers perform hardware operations.
- Do not publish optimistic or failed operations as confirmed state.
- No new dependencies, branch, push, tag, or release.

## Review Focus

- Malformed endpoints must not silently become empty inputs (Task 1).
- Migrated inline broker configurations must not lose topic identity (Tasks 1–2).
- Retained commands and reconnects must not replay volume or mute actions (Task 2).
- Unsupported mute and failed readback must not advertise false success (Task 3).
- Deleting or editing a route must invalidate stale callbacks and discovery (Tasks 2–4).

### Task 1: Persist independent MQTT sync and empty input

**Files:** `settings.py`, `tests/test_identity_and_settings.py`, `tests/test_route_instances.py`.

**Interfaces:** Extend `VolumeRoute` with `mqtt_sync: dict[str, object] | None = None`; represent None input as `RouteEndpoint("", {})`, retaining `input_id: str`. Serialize schema 13 and accept schema 12 explicitly.

- [x] Add failing tests for None-input roundtrip, optional MQTT roundtrip, schema-12 MQTT migration, legacy inline credentials/topic preservation, malformed endpoints, and no eager write during load. Patch `SETTINGS_PATH` to a temporary path.
- [x] Run `.\.venv310\Scripts\python.exe -m unittest discover -s tests -p test_identity_and_settings.py -v`; confirm new assertions fail.
- [x] Implement normalization/serialization and migration without changing route IDs, output, or names. Distinguish an explicit empty endpoint from invalid/missing old endpoint data.
- [x] Run the settings tests and require PASS.

### Task 2: Decouple MQTT lifecycle and implement bidirectional topics

**Files:** `plugin_manager.py`, `plugin_api.py`, `plugins/mqtt_input_plugin.py`, `tests/test_mqtt_input_plugin.py`, `tests/test_route_instances.py`.

**Interfaces:** Extend `add_route`/`update_route` with optional MQTT parameters. Add `publish_route_state(route_id: str, *, volume: int | None = None, muted: bool | None = None, available: bool) -> None`. Add host queued explicit mute callback `dispatch_route_mute(route_id: str, muted: bool) -> None`; reuse delta and absolute-volume callbacks.

- [x] Add failing fake-client tests for preserved numeric command topic, separate up/down and mute command topics, bounded validated payloads, retained-command rejection, confirmed state, reconnect, per-route isolation, and discovery cleanup.
- [x] Add manager tests proving empty Input creates an output provider without hotkeys; keyboard and MQTT coexist; deleting/replacing a route rejects stale callbacks; unavailable MQTT does not disable keyboard output.
- [x] Run targeted MQTT and route-instance suites and confirm new tests fail.
- [x] Build optional MQTT runtime independently of input creation. Keep MQTT profile deletion protection and duplicate HA identity validation, now based on `mqtt_sync`. Preserve compatibility adapter for existing plugin-level tests/API callers, but remove MQTT from selectable route sources.
- [x] Publish discovery for volume, up/down buttons, capability-gated mute, and availability. Keep state/command topics disjoint. On reconnect publish cached confirmed state only when still valid. Clear discovery on removal, not on transient network failure.
- [x] Run targeted suites and require PASS.

### Task 3: Confirm route volume and explicit mute through the worker lane

**Files:** `gui.py`, `plugin_api.py`, mute-capable provider modules under `plugins/`, `core_audio.py`, existing provider tests and `tests/test_route_instances.py`.

**Interfaces:** Optional provider `read_mute() -> bool` and `set_mute(muted: bool) -> bool`; a queued explicit mute request separate from keyboard toggle. `PluginManager.publish_route_state` consumes confirmed worker completions.

- [x] Add failing mocked tests for explicit mute idempotency, mute/unmute readback, unsupported capability, failure/unavailable feedback, stale topology completion, and optimistic-volume suppression.
- [x] Run targeted tests to confirm failures.
- [x] Implement explicit mute using each provider's established protocol where supported, with bounded operations and confirmed readback. Do not emulate explicit state using a blind toggle.
- [x] Publish volume from accepted status/refresh completions and mute from accepted read/set/toggle completions. Invalidate state on failures and route replacement. Use existing worker serialization for commands and initial reads.
- [x] Run provider and route suites and require PASS.

### Task 4: Route UI, documentation, and full validation

**Files:** `gui.py`, `plugin_manager.py` native fallback editor, `web/app.js`, `web/i18n.js`, `localization.py`, `tests/test_web_presentation.py`, `tests/test_route_instances.py`, a focused route-editor JavaScript regression, `README.md`, `docs/ARCHITECTURE.md`, `AGENTS.md`, `CHANGELOG.md`.

**Interfaces:** Route forms use empty string for None Input and a separate MQTT enabled/profile/identity configuration; native actions validate input and MQTT independently before persisting.

- [x] Add failing tests for creating and editing a route with empty Input, selecting keyboard plus MQTT, disabling MQTT without altering output/input, and preserving unsaved form values.
- [x] Add None to the input selector; hide MQTT input. Skip input configuration for None. Add MQTT sync fields to both new-route and existing-route flows, backed by saved broker profiles. Preserve sync on duplicate/edit in native fallback too.
- [x] Update localized labels and documentation, schema examples, migration behavior, topics, capability limitations, and changelog.
- [x] Run focused JavaScript regression and syntax checks, then full unittest discovery, required compileall, pip check, build-script parse-only checks, and git diff checks from AGENTS.md.
- [x] Review the final diff for topic compatibility, thread affinity, stale callbacks, credential handling, and accidental hotkey registration. Report actual checks and lack of live hardware coverage. Leave changes uncommitted unless requested.


## Execution record

- Settings migration, empty input, independent MQTT lifecycle, command/state protocol,
  explicit provider mute, and both editors implemented.
- Ruling: MQTT dispatch uses manager-owned callbacks instead of expanding PluginHostContext;
  the manager already owns runtime identity and can reject stale callbacks at the Tk boundary.
- Ruling: Retain the old MQTT input factory as an internal compatibility adapter; MQTT is
  removed from user-selectable inputs. This avoids breaking old plugin-level callers.
- Ruling: Work stays on the current branch and uncommitted as requested; hardware-free
  checks replace live GUI/broker testing, which was not authorized.
- Test-first checks observed: migration/empty input, MQTT commands and feedback, explicit
  AVR/Core Audio mute, GUI mute worker, None-input web save, wizard step/draft behavior,
  reconnect invalidation, and stale mute completion.
- Python verification so far: 611 tests, 2 skipped. Both JavaScript regressions and syntax
  checks pass. A read-only reviewer subsequently identified the issues recorded below.

- Final review: three Important findings fixed with failing-then-passing regressions:
  optimistic boundary confirmation, MQTT relative-command maximum bypass, and
  availability after watchdog timeout/dead display listener.
- Ruling: Treat the command reordering finding as Important, not cosmetic: a later
  absolute command must not be modified by an earlier queued increase. Use a bounded
  MQTT FIFO; its regression passed after first failing for the missing queue.
- Ruling: Broker delivery of discovery removals cannot be guaranteed while disconnected.
  Keep bounded best-effort cleanup and document manual removal of stale HA entities.
- Final full suite: 616 run, 614 passed, 2 skipped. JavaScript wizard and editor
  regressions, syntax checks, compilation, pip check, build-script parsing, and
  whitespace checks passed. No live hardware, broker, GUI or packaged build tested.
- All four implementation tasks complete. Changes remain uncommitted.
