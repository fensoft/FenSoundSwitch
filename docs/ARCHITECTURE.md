# Architecture

This document describes FenSoundSwitch `1.4.0`. `FenSoundSwitch` uses a two-process presentation architecture: the primary process retains a withdrawn Tk coordination loop plus native Win32 controllers and hardware workers, while a local WebView2 child renders the complete HTML interface. They communicate only through an authenticated Windows named pipe; no HTTP server or TCP port exists.

There is no server-side tier. The project has no HTTP API, listening port, database, container, service, application account system, embedded broker, cron process, or telemetry client. The bundled Discord plugin is an OAuth client that can use Discord's local named pipe and HTTPS token endpoint; the optional MQTT input is a client of a user-configured broker. Packaged Windows releases also use bounded outbound HTTPS to check official GitHub release metadata and, after user acceptance, download the installer.

## High-level flow

1. The supported entrypoint, `app.py`, first recognizes the strictly validated internal elevated audio-rename request. Ordinary launches acquire a session-local named mutex; a duplicate broadcasts a restore request and exits before creating Tk or application subsystems.
2. The primary instance configures a rotating per-user diagnostic log, creates one withdrawn `tk.Tk`, constructs `gui.MonitorVolumeApp`, and enters `root.mainloop()` while retaining the mutex handle. The root remains the coordinator for queues, native controllers, plugins, and the focus-safe overlay, not a user-facing window.
3. `MonitorVolumeApp.__init__()` samples the Windows app-theme and High Contrast state, reads the optional current-user autostart value, and loads saved monitor selection and route settings from `settings.py`.
4. It starts a `PresentationController` that launches the same executable in strict internal child mode when a visible interface is required. The child authenticates before creating WebView2, loads packaged `web/` assets, and renders Routes, Actions, Appearance, Settings, Diagnostics, and declarative plugin forms. Presentation requests cross back into the Tk queue before touching authoritative state.
5. It dynamically imports `plugin_manager` only after the mutex/Tk boundary, directly imports first-party modules from the bundled `plugins` package, then loads adjacent `external-plugins\*.py` and per-user Python files in isolation, and starts the shared passive shortcut observer. After plugin initialization, the selected renderer-only bundled overlay creates the hidden, native-no-activate overlay on the Tk thread. The bundled package is never dynamically scanned. The bundled Discord plugin opens its app-owned setup modal only when Credential Manager has no valid configuration, then validates or creates its grant on a worker.
6. It starts a dedicated `DisplayChangeListener` hidden window for topology and live theme/system-color broadcasts. Failure leaves all monitor-volume writes disabled; the app can still enumerate and display status.
7. It independently starts the tray controller and low-level global media-volume hook. Tk publishes immutable menu snapshots to the tray, while tray Refresh/selection/restore/exit actions enqueue Tk callbacks. Volume Down/Up repeat as deltas; Mute dispatches once per physical press only when a ready routed provider advertises confirmed native mute. Their failures remain nonfatal to the other subsystems.
8. It schedules the recurring Tk queue poll and a one-shot initial monitor refresh after 50 ms. Numeric-version packaged Windows builds schedule an official latest-release check after five seconds and daily while open; source, `dev`, and non-Windows runs disable the updater.
9. The refresh worker enumerates DDC wrappers and Windows monitor identities, exact-matches the saved target, and reads its volume. With no saved selection, automatic selection occurs only when exactly one verifiable monitor exists.
10. The worker enqueues a tokened completion callback. The Tk queue poll applies the monitor list, selection, displayed volume, readiness, and status text.
11. After a successful exact selected-monitor read, a separate coalesced worker matches Windows render endpoints to the current monitor paths, makes the selected endpoint visible, hides positively matched other-screen endpoints, and requests the fixed FenSound rename when needed.
12. A volume request updates the UI optimistically, resolves the cursor's Windows display work area for the overlay with selected-display fallback, then a serialized worker reacquires all wrappers and exact-matches the identity before set/readback.
13. The readback becomes authoritative. A coalesced follow-up starts another worker and therefore performs another fresh discovery/match.
14. Display/device notifications invalidate a thread-safe topology generation immediately, release key consumption, clear pending writes and audio reconciliation, and schedule debounced discovery with bounded retries.
15. A 10-second watchdog fails a stalled DDC operation closed without releasing its serialization slot; when the worker eventually returns, its result is ignored and read-only rediscovery follows.
16. Shutdown cancels updater timers/download work, asks the presentation child to close within a bounded interval, then stops plugin shortcut observation, rejects new plugin triggers, signals Discord's one-second wait so restoration can finish within the shared two-second plugin budget, stops display/hook/tray loops, reports missed deadlines, closes the overlay, destroys Tk, closes diagnostics, and releases the mutex.

## Runtime process and thread ownership

Source and installed standalone execution use one interactive process per Windows session, enforced by `SingleInstanceGuard` and the named `Local\fensoundswitch-single-instance` mutex. The Nuitka executable runs directly from its installed directory and has no one-file bootstrap or runtime extraction phase.

| Thread | Lifetime | Owns or performs | Communication boundary |
| --- | --- | --- | --- |
| Tk main thread | Process lifetime | Widgets, state mutation, selection persistence, status, overlay, queue draining, diagnostic-handler lifecycle | Receives queued callables and key deltas every 50 ms |
| `display-change-listener` | Long-lived daemon | Hidden Win32 window, monitor device registration, display/device and theme/system-color message pump | Invalidates the topology generation or enqueues a live-theme refresh in Tk |
| `tray-icon` | Long-lived daemon | Hidden Win32 window, notification icon, live snapshot menu, message pump | Reads lock-protected immutable state; controller actions enqueue Tk work through `_post_to_ui()` |
| `volume-key-hook` | Long-lived daemon | `WH_KEYBOARD_LL` hook and message pump | Reads readiness through `should_consume()` and enqueues integer deltas |
| `plugin-hotkey-loop` | Long-lived daemon | `WH_KEYBOARD_LL` observer | Queues manager binding IDs and consumes only explicitly configured held action/route key pairs; never calls plugin or Tk code directly |
| `plugin-hotkey-dispatch` | Long-lived daemon | Dispatches queued shortcut binding IDs | Starts one manager-owned trigger worker only when that action is not already active |
| `plugin-<id>` | Short-lived daemon per accepted direct trigger | Runs trusted plugin trigger code | Reports status through the host context; never calls Tk directly |
| `plugin-signal-<id>` | Short-lived daemon per accepted action signal | Runs action and interruptible wait slots synchronously in persisted order | Stops on failure or shutdown; repeated runs of the same signal are suppressed |
| `discord-output-auth` | Short-lived daemon | Discord named-pipe authentication, consent-code exchange, and token reuse/refresh | Reports privacy-safe status through `_post_to_ui()`; Credential Manager holds secrets |
| `ddc-gui-worker` | One short-lived daemon per accepted refresh/selection read | Enumeration and selected-monitor volume reads | Enqueues success or failure callable |
| `ddc-volume-write` | One short-lived daemon at a time | Selected-monitor set followed by readback | Enqueues write success or failure callable |
| `audio-output-sync` | One short-lived daemon at a time | Monitor/endpoint metadata reads, fail-closed matching, endpoint visibility updates, and optional administrator-consent request | Enqueues a result/status callback; reads topology validity but never calls Tk |

`MonitorVolumeApp._result_queue` carries zero-argument callbacks into Tk. `_hotkey_delta_queue` carries signed step changes. `_poll_queues()` drains all result callbacks first, combines key deltas accumulated during the poll interval, then schedules itself again after 50 ms. Each callback and the combined adjustment are caught independently; a failure is reported through Tk's callback reporter, fails monitor control closed, and the next poll is scheduled from `finally`.

The `_busy` flag prevents a new refresh/selection worker while another general operation is active. Volume controls remain usable during a valid active volume write, but they update `_pending_target_volume` rather than starting another DDC worker. A token identifies the one application-issued DDC operation, and a Tk watchdog tracks it. A timeout disables controls and interception but deliberately retains the token and busy/write flags until the uncancellable worker returns. This is the application's serialization boundary; there is no separate DDC lock.

Display, tray, Volume-key hook, and plugin-hotkey startup readiness waits are bounded. Plugin shutdown has one shared two-second budget; registered shortcuts stop before plugin resources, and Discord receives an early stop signal so an active temporary route restores before pipe closure is used as fallback. Other native controllers retain their two-second joins. DDC and audio-output workers are daemon threads and are not cancelled or joined; `_closing` drops their callbacks, and topology invalidation blocks subsequent audio mutations at the next safety check. A native call already entered cannot be cancelled.

All Tk calls must remain on the Tk thread. A native or DDC thread must enqueue work rather than touching widgets. Queued callbacks must remain small and exception-safe even though the polling boundary now contains and reports their failures.

## Application entrypoints and composition

### Supported entrypoint: `app.py`

`app.main()` keeps the ordinary composition path small:

```text
SingleInstanceGuard -> configure logging -> tk.Tk -> MonitorVolumeApp -> Tk mainloop -> close logging -> release guard
```

The guard is acquired before logging or Tk and always closed in `finally`. This keeps a duplicate from opening the rotating log concurrently with the primary. `ERROR_ALREADY_EXISTS` makes the duplicate register and broadcast the restore message, then return `0` without reading settings, importing or discovering plugin code, reading credentials, or creating hooks, tray state, or DDC workers. `gui.py` deliberately imports `plugin_manager` inside post-Tk initialization so the module boundary preserves that rule. Both source execution and `build_exe.ps1` use `app.py` and therefore share the same mutex. An ordinary primary remains tray-first; `--foreground` completes the same acknowledged tray startup and then invokes the existing restore path before `mainloop()`. Configuration-triggered re-execution preserves that parameter.

The only path before the guard is the app-generated `--internal-rename-audio-endpoint <validated-id>` execution mode. Shell32 launches it through `runas`; it writes the fixed `FenSound` alias through Core Audio and exits without logging, Tk, settings, hooks, tray state, or DDC work. It is deliberately not an installed or supported user CLI.

### Unsupported entrypoint: `main.py`

`main.py` prints `This launcher is no longer supported. Run: python app.py` to standard error and returns `1`. It is not listed in `[tool.setuptools].py-modules`. It is a compatibility signal, not an alternate composition root.

### No installed command or HTTP entrypoint

`pyproject.toml` has no `[project.scripts]` or `[project.gui-scripts]` entry and there is no supported command surface. The strict internal rename execution mode described above is not a general argument parser. There are no HTTP handlers, routes, sockets, or method/route semantics. The only user entry is process launch. Principal runtime inputs include GUI/native events, DDC results, monitor/audio endpoint metadata, Windows theme and system metrics, the current-user Run value, settings-path/environment resolution, settings contents, and tracked icon-file availability.

## Module responsibilities

| Module | Responsibility |
| --- | --- |
| `app.py` | Enforces the single-instance boundary, then creates and runs the application. |
| `audio_outputs.py` | Reads monitor/render endpoint identity, matches fail-closed, changes matched endpoint visibility, and implements the fixed-purpose FenSound rename helper. |
| `updater.py` | Checks official GitHub latest-stable metadata, validates numeric versions and the exact MSI asset, downloads to a unique OS temporary directory, verifies exact size/SHA-256, and hands the installer to Windows. |
| `bluetooth_audio.py` | Discovers physical paired Windows Bluetooth devices and resolves a configured device's active render endpoint when volume is used. |
| `autostart.py` | Quotes source/packaged launch commands and reads/writes the named current-user Run value. |
| `diagnostics.py` | Configures and closes the bounded per-user rotating log and provides component loggers. |
| `gui.py` | Coordinates Tk, monitor selection, readiness, DDC workers, rapid-write coalescing, live theme/DPI reflow, keyboard navigation, overlay targeting, persistence, tray lifecycle, and shutdown. |
| `localization.py` | Holds process-local native tray and overlay translations synchronized to the resolved UI language. |
| `ddc.py` | Defines `MonitorRef`, selection identity, monitor discovery, clamping, and DDC read/change/write wrappers. |
| `plugins/ddc_volume_plugin.py` | Bundled generic volume provider that owns DDC target configuration, fresh reads/writes, and active-only monitor audio policy. |
| `plugins/denon_marantz_volume_plugin.py` | Bundled Denon/Marantz AVR main-zone provider using bounded TCP power, input, and `MV` commands. |
| `plugins/discord_output_plugin.py` | Implements Discord local RPC, OAuth/token refresh, Credential Manager storage/migration, and exact temporary output restoration. |
| `plugins/audio_keepalive_plugin.py` | Configurable action plugin that renders silence to the active Windows default playback and/or communications endpoint. |
| `plugins/windows_default_device_plugin.py` | Provides four signal-only slots for active Windows playback, voice output, input, and microphone devices; each applies the next device only to its corresponding default roles. |
| `plugins/onkyo_volume_plugin.py` | Bundled main-zone Onkyo/Integra eISCP provider with bounded route-scoped power, input, and volume control. |
| `plugins/pioneer_elite_volume_plugin.py` | Bundled Pioneer/Elite main-zone provider using bounded TCP power, function, and volume control. |
| `plugins/sony_volume_plugin.py` | Bundled Sony network AVR main-zone provider using bounded system, AV-content, and audio JSON-RPC requests. |
| `plugins/yamaha_volume_plugin.py` | Bundled Yamaha main-zone provider using bounded TCP YNCA power, input, and volume commands. |
| `settings.py` | Atomically loads selected-monitor, legacy Change speed, and ordered route JSON settings. |
| `plugins/windows11_overlay_plugin.py` | Windows 11 renderer with typed current/all presentation settings and safe migration of the old global setting. |
| `plugins/macos_overlay_plugin.py`, `plugins/macos_overlay/assets/*.svg` | Distinct macOS-inspired renderer and plugin-owned packaged route-type/volume/status icon geometry sharing the focus-safe Windows presentation path. |
| `plugin_api.py` | Defines API version 4, `HotkeySpec`, `SlotAction`, optional input, volume-provider, signal-slot, and selectable overlay-renderer capabilities, plus a Tk-safe plugin text-overlay host callback. |
| `plugin_hotkeys.py` | Owns the native keyboard observer, off-thread dispatch queue, and explicit route-key consumption policy. |
| `plugins/keyboard_input_plugin.py` | Defines two route-scoped keys with a persisted forward/consume policy; duplicate combinations are rejected rather than broadcast. |
| `plugins/mqtt_input_plugin.py` | Persists reusable named broker profiles, creates one bounded client per configured route or automation trigger, routes callbacks through host dispatch boundaries, and publishes retained Home Assistant slider/button discovery. |
| `plugins/windows_application_volume_plugin.py` | Exact-executable Core Audio session volume and confirmed mute on one selected render endpoint. |
| `plugins/http_volume_plugin.py` | Strict bounded HTTP/HTTPS JSON volume provider with redirect rejection and confirmed readback. |
| `plugins/system_automation_plugin.py` | Exact-monitor DDC brightness/contrast, bounded HTTP, and confirmed Windows power-plan signal actions. |
| `plugins/windows_soundcard_volume_plugin.py` | Selects a stable Windows render endpoint and reads/writes normalized master volume through `core_audio.py` only in workers. |
| `plugins/windows_bluetooth_volume_plugin.py` | Selects a paired Bluetooth device while connected or disconnected, then resolves and reads/writes only its active endpoint in route workers. |
| `plugins/windows_microphone_gain_plugin.py` | Selects a stable Windows capture endpoint and reads/writes normalized gain through `core_audio.py` only in workers. |
| `plugins/ddc_input_source_plugin.py` | Discovers stable DDC monitor identities and advertised inputs off Tk, then provides a verified monitor-input automation action. |
| `core_audio.py` | Minimal ctypes Core Audio adapter for endpoint/session discovery, endpoint and exact-executable session volume/mute, explicit default-role changes, and silent shared-WASAPI playback; it never changes endpoint visibility or names. |
| `plugin_manager.py` | Discovers trusted bundled/external plugins, isolates failures, owns configuration UI, suppresses overlapping triggers, and coordinates shutdown. |
| `theme.py` | Reads Windows theme/High Contrast/DPI state, defines reversible ttk styling, applies DWM chrome, and resolves the icon. |
| `windows_platform.py` | Declares the Win32 ctypes ABI and implements the single-instance mutex/restore signal, monitor identity/EDID inventory, display work-area/window-DPI lookup, High Contrast query, no-activate overlay operations, display/theme notifications, snapshot-driven tray menu, keyboard hook, and DWM helpers. |
| `main.py` | Rejects the old launch path. |

`ddc.change_monitor_volume()` is an internal helper but is not used by the GUI. The GUI uses its own cached-target and serialized-write flow so rapid key events can be coalesced.

## Runtime plugins and Discord OAuth

`plugin_manager.discover_plugins()` directly imports API-v4 first-party modules from the bundled `plugins` package in deterministic platform-aware order. It includes overlays; Discord, DDC, system automation, and Windows audio/device actions; AVR and HTTP outputs; and Windows media-key, keyboard, MQTT, Bluetooth, soundcard, microphone, and application-session routes. It then scans sorted `external-plugins\*.py` beside the source/executable, sorted `%APPDATA%\fensoundswitch\plugins\*.py`, and the legacy trusted `%APPDATA%\windows-ddc\plugins\*.py` as a final read-only fallback. The bundled package is never dynamically scanned. Repeated physical external directories are collapsed. A candidate module must expose `PLUGIN_API_VERSION = 4` and `create_plugin()`; malformed objects, later duplicate IDs, import exceptions, and initialization exceptions become visible failure records. The host persists disabled action-plugin IDs in `%APPDATA%\fensoundswitch\plugin-settings\action-plugin-state.json`; a disabled action plugin stays visible but does not initialize or register shortcuts until enabled. There is no sandbox or runtime reload: every discovered external file is deliberately trusted and executes in-process at primary startup.

The host gives each loaded plugin a status/logging boundary, `_post_to_ui()` bridge, prepared Tk-parent/window callbacks, plugin-owned non-secret settings callbacks, and a volume-refresh callback. Plugin API v3 rejects older modules at discovery. The main window embeds shared manager-built Routes and action-only Plugins panels; endpoint editors, shortcut capture, Discord configuration, and typed overlay settings remain prepared modal dialogs. Overlay definitions are excluded from action plugins; the Routes Overlay section persists exactly one active renderer in `%APPDATA%\fensoundswitch\plugin-settings\active-overlay.json` and safely hands off the Tk renderer. The Windows 11 renderer owns current/all presentation and migrates the removed global `overlay_mode` into its own settings. Action plugins declare named `ShortcutAction` values; the manager persists bindings in `%APPDATA%\fensoundswitch\plugin-settings\shortcuts.json`, captures/configures them, detects conflicts, and dispatches `trigger_shortcut(action_id)` off Tk. Route plugins expose input/output factories: every schema-v6 route has a stable route ID plus independent `{plugin_id, parameters}` input and output endpoints. Parameters remain internal persistence data; the Routes panel uses definition-specific controls rather than raw JSON. The manager constructs a distinct output instance for every route, with no provider-global route configuration file; v4/v5 records are migrated on the next save and old files are retained. Blocking normalized `0`–`100` reads/writes remain worker-routed through the one serialized host lane. Bundled network providers make only bounded outbound requests and have no discovery, listener, or polling loop. `PluginHotkeyController` accepts any nonzero Windows keyboard virtual-key code with optional Ctrl/Alt/Shift/Win modifiers, detects duplicate in-process combinations, suppresses held-key repeats, and always calls the next hook so the foreground application receives the original input. Modifier keys act as capture prefixes rather than standalone trigger keys. It is independent of `GlobalVolumeKeyListener`.

Each receiver route may issue its configured power-on and input-selection commands once from `activate_volume_provider()` before its first availability/read probe. This happens on the serialized worker lane; definition-plugin `initialize()` never performs receiver network I/O. Missing parameters preserve the previous no-startup-action behavior.

Volume outputs may opt into native mute by declaring `supports_native_mute is True` and implementing `toggle_mute() -> bool`. The host requires a real boolean confirmation and runs mute through the same serialized provider-operation lane as volume. Providers without both declarations are never invoked for mute.

The active runtime contract is plugin API v4. Any older v3 wording in historical design descriptions is obsolete.

Schema-v11 action signals compose declared `SlotAction` values with ordered waits and app-start, keyboard, tray, and/or plugin-owned triggers. Slot declarations carry an optional chooser description while remaining source-compatible with two-argument API-v4 declarations. The web editor uses documented modal choosers for triggers and actions, includes Wait in the action chooser, keeps inserted action types fixed, and rejects duplicate trigger types before mapping trigger rows back to the compatible fields. MQTT trigger records reference one reusable profile and carry per-automation Home Assistant names and IDs. The composition root dispatches app-start signals once, after plugin and renderer initialization; duplicate processes never reach this boundary. One `plugin-signal-<id>` worker executes each accepted run synchronously through `run_slot(action_id, parameters)`, suppresses another run of that same signal, stops on the first raised slot failure, and uses the manager shutdown event for interruptible waits. Discord and Windows device switching expose slots only; obsolete direct shortcut records are ignored rather than converted into automations.

The DDC monitor-input plugin exposes one independently configurable `select-input` slot and no Integrations-page form. Opening the action-step editor immediately starts a daemon discovery worker and returns a loading document that the WebView polls until stable monitor/input choices are ready; the editor also owns the explicit refresh command. No discovery work runs on Tk. Windows discovery acquires each physical DDC handle and its `\\.\DISPLAYn` identity inside the same `EnumDisplayMonitors` callback, then constructs the pinned monitorcontrol wrapper around that owned handle. It never correlates independently ordered lists or descriptions. The editor persists only one stable `SavedMonitorSelection` and one advertised numeric input value in each slot's parameters. Dependent select fields keep input choices scoped to that slot's selected monitor. A slot run freshly enumerates monitors, exact-matches the saved identity, rereads capabilities, writes VCP input-source code `0x60` once, and verifies the readback. Missing identities, ambiguous matches, removed inputs, and uncertain readbacks fail without fallback or retry.

The current composition extends that original Routes/Plugins ownership: the manager builds the Routes, Actions, and Appearance pages, while `gui.py` owns Settings, Diagnostics, and the version-backed About page. Routes and Actions use bounded scrollable card lists. The route wizard renders endpoint action metadata, retains replacement documents returned by those actions, and automatically invokes only actions that explicitly declare `auto: true`; Bluetooth discovery uses this opt-in behavior. Routes and Appearance register synchronized views of the one persisted overlay renderer, and every visible Start with Windows control is refreshed from the same GUI-owned state after a mutation.

Host-published `VolumeStatus` snapshots carry the configured route type alongside the route name and confirmed volume. The macOS renderer maps every supported type (`voice`, `headset`, `headphones`, `earbuds`, `speakers`, `soundbar`, `tv`, `avr`, `amplifier`, `microphone`, `line-in`, `line-out`, `mixer`, `monitor`, and `other`) to a plugin-owned SVG instead of inferring device semantics from user-defined names.

Keyboard route bindings retain an explicit `forward_keys` policy in their input parameters. Action-plugin shortcuts persist the same policy in `shortcuts.json`; legacy bindings migrate to `true`. An action or route with `forward_keys: false` consumes only its configured non-modifier key down/repeats and the matching held key up; modifier and unrelated input always call the next hook. Rebinding, route removal, hook errors, and shutdown release held keys immediately.

The Discord plugin reads and writes a generic current-user Credential Manager target named `fensoundswitch/plugins/discord-output/oauth-rpc`. Valid older `windows-ddc/plugins/discord-output/oauth-rpc` and `windows-ddc/test-discord/oauth-rpc` values are copied without deletion only when no current value exists. The blob contains Application ID, client secret, redirect URI, access/refresh tokens, and expiry. With no saved configuration, Tk opens the Developer Portal and one modal that asks for the reset secret before the public Application ID and explains the exact `https://127.0.0.1` redirect and restricted scopes. The worker exchanges the local RPC `AUTHORIZE` code at Discord's HTTPS OAuth endpoint; the first Discord consent cannot be automated away. Valid access tokens authenticate locally, expired tokens refresh silently, and revoked grants fail only this plugin until explicit reauthorization.

On a registered press, the manager rejects overlap and starts `plugin-discord-output`. It authenticates a fresh named-pipe client, captures `GET_VOICE_SETTINGS.output.device_id`, chooses the first different available ID other than Discord's dynamic `default`, verifies the temporary `SET_VOICE_SETTINGS`, waits one second, and verifies restoration in `finally`. Closing the pipe is the last restoration fallback. No Discord or RPC worker calls Tk.

## Monitor model and DDC/CI boundary

### Dependency boundary

`ddc.py` imports `monitorcontrol.get_monitors` and `monitorcontrol.vcp.VCPError`. An unavailable dependency is captured at import time so the GUI can start far enough to report a `DDCError` during discovery rather than failing the module import immediately.

The pinned `monitorcontrol==4.2.0` library maps `get_volume()` / `set_volume()` to MCCS VCP sound-volume code `0x62`. Inside that dependency—not in application code—the Windows backend enumerates with `EnumDisplayMonitors`, `GetNumberOfPhysicalMonitorsFromHMONITOR`, and `GetPhysicalMonitorsFromHMONITOR`; reads with `GetVCPFeatureAndVCPFeatureReply`; writes with `SetVCPFeature`; and ultimately releases handles with `DestroyPhysicalMonitor`. The application treats the library's monitor wrapper as the external hardware boundary and always enters it as a context manager:

```python
with monitor_ref.monitor:
    # get_volume() and/or set_volume(...)
```

Application code never touches a raw physical-monitor handle; the dependency owns the wrapper and handle lifetime. Keep application calls inside the existing context-manager boundary, but do not assume that leaving the context itself destroys the pinned Windows backend's retained handle.

### Independent route audio activity metering

Schema 14 persists route-owned `audio_level_source`: `"auto"`, `"off"`, or
`{"endpoint_id": "...", "display_name": "HDMI"}`. Older records inherit the
embedded `mqtt_sync.audio_level_source` (or `"auto"` for enabled MQTT); routes
without MQTT default to `"off"`. Loading never rewrites settings. The next save
upgrades the schema; disabling MQTT preserves the source. Legacy MQTT topics
remain unchanged. GUI source enumeration uses a read-only background worker and
returns via the Tk queue. Missing saved sources remain selectable.

`route_audio_level.py` owns a monotonic 10-second rolling sampled maximum and
a cancellable `route-audio-level` daemon for each supported route, even without MQTT.
The manager owns the sampler, caches its percentage with a three-second expiry,
and forwards the same sample to optional MQTT sync (no duplicate sampler).
Rebuild/shutdown detach sampler identities before stopping workers so late
callbacks cannot update a replacement route. It samples about every 50 ms and
rounds percentages to integers (half up). Increases publish immediately;
decreases publish only when `new * 100 <= last_sent * 95`. Other changes hold
the last accepted value. A one-second heartbeat repeats that held value so
the three-second UI/HA expiry still detects stopped workers. Availability
changes bypass the filter, and recovery starts with a fresh measurement.
Errors clear history and publish unavailability; shutdown cancels before MQTT
teardown. This worker never enters the DDC/control slot and never writes audio.
Core Audio `IAudioMeterInformation` is activated on the exact endpoint, or
queried on the exact unique application session. Windows soundcard and capture
providers resolve their own fixed/default/voice endpoint; a changed default
invalidates the previous peak. Other providers require an explicit render
endpoint rather than guessing a default or treating configured volume as sound.

The sensor uses `<route-base>/audio_level/state` (0–100 percent, QoS 0,
unretained) and `<route-base>/audio_level/availability` (QoS 1, retained).
Home Assistant sensor discovery is retained with `expire_after: 3`; it is
removed with route discovery or when disabled. Reconnect starts unavailable
until a new sample publication, not a replay of a cached value. No extra
command topic exists and sensor availability is independent of control readiness.
Samples are not logged individually; availability transitions are logged.

The reading is digital peak amplitude, not RMS, LUFS or acoustic dB SPL.
Windows endpoint metering precedes master attenuation, software metering cannot
observe exclusive-mode streams, and periodic sampling can miss brief peaks.
All automated tests mock COM, endpoint enumeration, timers and MQTT clients.

### Shared AVR automation features

`plugins/avr_base.py` defines `AvrFeaturePlugin`, the abstract feature contract
implemented by Denon/Marantz, Onkyo/Integra, Pioneer/Elite, Sony and Yamaha.
Each declares `avr_features` and `avr_input_options`, constructs an action output
from an exact configuration snapshot, and implements `_execute_avr_action`.
The base owns slot configuration, validation, summaries and execution lifetime.
Each execution uses a separate output instance under its own lock, then closes
it in `finally`; it never swaps a live route's configuration or cached connection.
Mute sends explicit mute-on and requires confirmation; existing route mute
toggles and volume behavior are unchanged.

Onkyo input forms optionally query `NRIQSTN` on a separate short-lived TCP
connection from the `onkyo-input-names` daemon, never from Tk or startup.
The worker first reads `SLIQSTN` independently of NRI and caches its validated
known input ID by profile/host/port. The grouped picker alone decorates that ID
with a star; summaries, selected values and persistence stay unchanged. Refresh
clears previous current-input observations so failed reads cannot retain a stale star.
Time and response size are bounded; XML entities/DTDs are rejected. Only
enabled main-zone names for existing supported input IDs become display labels.
The in-memory cache is scoped by profile ID and host/port, with standard-label
fallback on unavailable metadata. The shared facade polls the existing loading
form state and exposes Refresh input names. Saved IDs and execution validation
do not depend on receiver labels. The editor falls back after five seconds even
if OS hostname resolution stalls; the occupied worker slot prevents overlapping
queries, and late metadata is discarded. Shutdown cancels discovery and discards late results.

`plugins/avr_actions.py` provides the manager-owned `avr-actions` facade, not a
discovered plugin; its ID is reserved during external discovery. The action chooser lists each supported feature once. Its
receiver selector stores the exact `{plugin_id, profile_id}` pair, preventing
same-ID profiles on different brands from colliding. Input options depend on
that selector, and both saving and dispatch revalidate the selected capability,
profile and input before any I/O. It uses the existing signal worker.
Legacy brand-specific slots still execute directly; the GUI projects them to
grouped slots for editing without rewriting settings at startup. Saving that
editor persists the grouped representation within the existing slot schema.

### `MonitorRef` and selection identity

Each immutable `MonitorRef` retains the transient index, monitorcontrol wrapper, description/ordinal, short GDI display name, and optional `MonitorIdentity`. The combobox adds `S/N <serial>` when usable, otherwise the short `DISPLAYn` name; the full device-interface path remains internal.

`enumerate_monitors()` takes a Windows identity snapshot before and after `get_monitors()`. Identity enumeration follows the same `EnumDisplayMonitors` traversal, maps a one-physical-monitor/one-active-interface logical display, reads EDID through SetupAPI, and returns no identity for ambiguous mappings. A changed snapshot or wrapper/identity count mismatch rejects the discovery.

Stable matching follows these rules:

1. A unique normalized EDID manufacturer/product/serial tuple matches across device-path changes.
2. Duplicate serial tuples require an exact case-insensitive saved device path.
3. A monitor without a usable serial requires its exact saved device path.
4. Missing, ambiguous, and unverifiable targets never fall back to another monitor.
5. With no saved target, only one verifiable monitor can be selected automatically.

Legacy description/ordinal settings are loaded, but the ordinal is not trusted after topology changes. A legacy description promotes only when exactly one verifiable current monitor has that description. Selection is persisted only after a successful volume read.

### Read and write semantics

All volume targets and readbacks exposed by `ddc.py` are clamped to `0`–`100`.

- `read_monitor_volume()` opens the monitor context, calls `get_volume()`, and clamps the result.
- `set_monitor_volume()` opens one context, writes the clamped target, immediately reads it back, and returns the clamped readback.
- `change_monitor_volume()` reads, adds the requested delta, clamps the resulting target, writes only when the value changes, then reads back.
- `enumerate_monitor_inputs()` reads and normalizes the input values advertised for VCP code `0x60`.
- `set_monitor_input()` rechecks the advertised values, writes one selected input, and requires a matching readback without retrying an uncertain write. `set_monitor_input_if_needed()` exposes whether a write occurred so an already-active automation step remains silent.

A process-wide DDC operation lock prevents capability, input, and volume operations from entering monitorcontrol concurrently across route and automation workers.

DDC input automation treats an exact selection match of `MISSING` as a skipped
step: it reports the skip, performs no write or success overlay, releases the
plugin operation lock and returns so the next slot runs. Other non-found match
states, enumeration errors, write errors and unconfirmed readback still raise
and stop the sequence. No alternate monitor is selected and no write is retried.

The set/readback sequence is not a transaction and has no rollback. A write can reach the monitor before readback or topology validation fails. The GUI then marks volume unknown, disables control, reports uncertainty in the overlay/status, and performs read-only rediscovery without retrying the write.

Application clamping defines the UI range; it does not prove that every device accepts every target. For example, the pinned dependency can raise `ValueError` when a monitor reports a maximum below the requested value. Such non-`VCPError` exceptions cross the generic GUI worker boundary and their message is shown in the status bar.

Discovery catches `NotImplementedError` and `VCPError` as a detection error. Individual DDC operations translate `VCPError` to `DDCError`. The GUI worker boundary catches other exceptions and exposes their message in the status bar.

## Volume request and concurrency flow

The GUI maintains both confirmed and requested state:

- `current_volume`: last successful read or write readback;
- `target_volume`: latest UI target;
- `_volume_write_inflight`: whether a DDC write worker owns the operation slot;
- `_pending_target_volume`: the newest target requested during that write.

A request follows this sequence:

1. `_request_volume_target()` clamps and stores the target.
2. The scale/text are updated optimistically and the overlay is shown immediately.
3. If a write is active, only `_pending_target_volume` is replaced.
4. Otherwise `_start_volume_write()` marks the app busy and launches `ddc-volume-write`.
5. The worker calls `enumerate_monitors()`, exact-matches the saved identity, and checks its captured topology generation immediately before the write.
6. `set_monitor_volume()` performs set/readback only through the newly acquired wrapper and inside one context.
7. Success is accepted only if the generation remains current. A distinct pending target starts another worker and another discovery/match.
8. When no follow-up remains, confirmed readback is displayed and readiness is restored.
9. Missing/ambiguous identity, DDC failure, or a stale generation clears pending state, marks volume unknown, releases interception, shows an unavailable overlay, and schedules read-only rediscovery.
10. If the 10-second watchdog fires first, the operation token remains active and no new worker can start. The late completion is non-authoritative; only after it arrives is the slot released and a read-only refresh scheduled.

This last-target-wins design limits DDC traffic while ensuring every actual hardware write—not every key-repeat message—uses fresh handles. An in-flight native DDC call cannot be cancelled; generation checks reduce but cannot remove the final check-to-write race.

Routed inputs use the same single operation lane with separate Tk-owned presentation state. Each accepted Windows-volume delta, keyboard-route repeat, or absolute route target updates `_route_presentation_targets` and refreshes an ephemeral overlay snapshot on the next 50 ms queue poll. These requested values never enter `_volume_statuses`, the tray snapshot, or plugin status callbacks, which remain authoritative read/readback state. While a provider is busy, deltas accumulate per route and absolute inputs collapse to the latest target; completion clears only the presentation target it fulfilled, so an older readback cannot visually overwrite newer queued intent. Fast receiver writes retain their optimistic baseline until key-release reconciliation. Topology invalidation, route cancellation, failure without newer intent, and authoritative reconciliation discard transient presentation state.

The watchdog bounds how long readiness remains trusted; it does not cancel or terminate the native DDC call.

## Global keyboard event flow

`windows_platform.GlobalVolumeKeyListener` installs a `WH_KEYBOARD_LL` hook with thread ID `0`. Its ctypes callback is kept alive in `_hook_callback` for the controller's lifetime.

The callback passes unrelated keys directly to `CallNextHookEx`. It recognizes only:

- `VK_VOLUME_DOWN` (`0xAE`)
- `VK_VOLUME_UP` (`0xAF`)

When `MonitorVolumeApp._should_consume_volume_keys()` is false, Volume Down/Up pass onward. Mute uses a separate readiness check and passes onward unless at least one ready Windows-media-key route has a provider with `supports_native_mute is True` and callable `toggle_mute()`. If a previously configured target is unavailable, the first volume key-down in that invalid period also queues an error overlay without consuming the event. The notice is latched until readiness is restored or a new invalidation begins. On a consumed press, matching key-up retains the initial consume decision; readiness loss does not split a press between the app and Windows. Volume Down/Up repeat as deltas, while Mute toggles only on the first key-down. The hook's numeric step is updated through a lock-protected setter when Tk handles the persistent Slow (`+1`), Medium (`+2`), or Fast (`+3`) Change speed event, so the native thread never reads Tk state.

The callback does not inspect the `KBDLLHOOKSTRUCT.flags` injection bits. Synthesized Volume Down/Up events are therefore handled like physical-key events.

`_update_hotkey_state()` computes the key-consumption state as:

```text
`_hotkeys_ready` is true
AND app not closing
AND the display-change listener is live
AND the topology generation is valid
AND the listener exists and its native hook is active
AND selected key exists
AND confirmed current volume exists
```

`_hotkeys_ready` is application/DDC state set after successful selected-volume reads or write readbacks. Native hook liveness is tracked independently by `GlobalVolumeKeyListener.is_active`; `_should_consume_volume_keys()` rechecks both the computed state and live listener state at callback time.

There is no user preference to disable the hook while leaving the app running. Display invalidation or write failure clears readiness so subsequent physical presses pass through until exact-match rediscovery and a successful read. A hook failure disables only global interception; a display-listener failure disables all monitor-volume writes.

## Display and theme event flow

`DisplayChangeListener` owns a separate hidden window registered for `GUID_DEVINTERFACE_MONITOR`. `WM_DISPLAYCHANGE` and relevant `WM_DEVICECHANGE` messages synchronously clear a thread-safe topology-valid event and increment a generation before posting Tk work. Tk then clears cached/pending volume state and schedules a 500 ms debounced refresh; transient automatic failures retry after 1, 2, and 4 seconds.

The same listener routes `WM_SETTINGCHANGE`, `WM_SYSCOLORCHANGE`, and `WM_THEMECHANGED` through `_post_to_ui()`. Tk debounces those broadcasts for 100 ms, rereads app-theme and High Contrast state, reapplies reversible widget/overlay palettes and DWM chrome, and reflows the control window. Native callbacks do no blocking discovery or Tk work on the listener thread.

## Windows sound-output reconciliation

The selected DDC monitor and its Windows render endpoint come from separate inventories. `audio_outputs.py` joins them without persisting endpoint IDs:

1. The successful DDC refresh supplies every current monitor interface path and the exact selected path.
2. Read-only `HKLM\SYSTEM\CurrentControlSet\Enum` lookups resolve each monitor's container ID.
3. Read-only `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render` and endpoint-PnP lookups enumerate only currently active or audio-policy-hidden render endpoints, their descriptions, adapter names, container IDs, and visibility.
4. Unique container IDs produce direct monitor/endpoint matches. Duplicate containers are not accepted.
5. After direct matches, exactly one unmatched monitor may be paired with exactly one unmatched same-adapter endpoint only when that endpoint has no usable container ID. More than one candidate, or a conflicting non-placeholder container ID, is never guessed.
6. If the selected path is still unmatched, reconciliation raises `AudioOutputMatchError` before any output mutation. Non-display endpoints and unmatched endpoints are never included in the hide plan.

`gui.py` coalesces requests into at most one `audio-output-sync` worker plus the latest pending topology. The worker checks the generation and thread-safe topology-valid event before its first mutation and between endpoint changes. It first re-enables the selected endpoint through private `IPolicyConfig::SetEndpointVisibility`, then hides only visible endpoints mapped to other current monitors. These Windows policy changes outlive the application. The interface is not a documented public Windows contract, so failures are nonfatal and surfaced in the status bar while DDC control remains ready.

If the selected endpoint's device description is not `FenSound`, the worker asks Shell32 to start the strict internal helper with administrator consent. The helper validates the render endpoint ID again, accepts no caller-supplied alias, opens that endpoint with `IMMDevice::OpenPropertyStore(STGM_READWRITE)`, writes `PKEY_Device_DeviceDesc`, commits, and exits. A successful launch is asynchronous; the primary does not assume the property write completed. Each endpoint is attempted at most once per primary-process session, including cancellation/failure, to prevent repeated consent prompts. Once the persisted alias is visible on a later refresh or restart, no helper is requested.

The public Core Audio endpoint-property contract supports reading but makes the non-administrator property store read-only; that is why the normal process never attempts the rename directly. The Windows application-volume provider changes only an exact executable's active session volume/mute on its configured endpoint and never changes endpoint visibility, names, or defaults. Relevant Microsoft contracts are [audio endpoint properties](https://learn.microsoft.com/en-us/windows/win32/coreaudio/device-properties), [`IMMDevice::OpenPropertyStore`](https://learn.microsoft.com/en-us/windows/win32/api/mmdeviceapi/nf-mmdeviceapi-immdevice-openpropertystore), and [audio endpoint container IDs](https://learn.microsoft.com/en-us/windows-hardware/drivers/audio/audio-endpoint-container-id).

## Tray and window event flow

`TrayIconController` creates a per-process hidden Win32 window named with the process ID and controller identity. Its message loop handles private show/hide/exit messages, the registered `TaskbarCreated` broadcast, `Shell_NotifyIconW` callbacks, and a native popup menu.

- Icon ID: `1`
- Tooltip: `FenSoundSwitch`
- Double-click: Restore
- Context menu status: routing enabled/disabled
- Context menu actions: Restore (`1001`), Exit (`1002`), Refresh (`1003`), and up to 100 configured automation commands starting at `3000`

Tk builds `TrayMenuState` from `_hotkeys_enabled` and configured tray-triggered automations, then replaces the controller's snapshot under a lock whenever those values change. The tray thread copies the snapshot when the popup opens, so a returned automation command maps to the snapshot that created the menu. Labels normalize whitespace, escape Win32 mnemonic ampersands, and are bounded to 96 characters.

Refresh and automation callbacks never invoke Tk directly. The controller calls closures that enqueue `refresh_configured_routes()` or automation dispatch through `_post_to_ui()`. Routing reflects the same `_hotkeys_enabled` state used by the native hook.

The controller tries to load `FenSoundSwitch.ico` at the Windows small-icon dimensions and falls back to `IDI_APPLICATION`. The main Tk window also tries the same tracked icon; icon failure is nonfatal.

The tray's native window is created synchronously from the caller's perspective because `start()` waits up to two seconds for `_ready`. `show()` creates a per-request completion event, posts `WM_TRAY_SHOW`, and waits up to two seconds for the tray thread's actual `Shell_NotifyIconW` result. `MonitorVolumeApp.minimize_to_tray()` withdraws Tk only after that acknowledgement. A native failure, stopped controller, post failure, or timeout keeps/restores and normalizes the main window, hides any late icon best-effort, and reports the error in the visible status bar.

The controller registers the shell's `TaskbarCreated` message and the app's stable duplicate-launch restore message during construction. A restore broadcast invokes the normal tray-to-Tk restore callback. When Explorer recreates the taskbar, a previously visible icon is re-added with `NIM_ADD` and its notification version is restored. If re-registration fails, the error crosses the queue boundary and Tk restores the main window instead of leaving the process unreachable.

Minimizing a visible Tk window schedules an idle check and withdraws it only if the state is `iconic`. Restoring keeps the tray icon available while normalizing/lifting/focusing the Tk window and reapplying dark title-bar chrome. Closing the visible window follows the full shutdown path rather than minimizing.

## Frontend and overlay

Operational diagnostics use a shared `logged_operation` wrapper at I/O and
lifecycle boundaries. Each invocation logs a correlation ID, operation name,
elapsed time, completion/failure, and result type/count, without serializing
arguments, returned objects, or exception messages. Additional DDC logs include
transient display index, target/readback values, input IDs, and selection status;
monitor serials, raw capability strings, credentials and HTTP bodies are excluded.
Tracing does not perform additional hardware reads, retry failed operations, or
log idle GUI/message-loop ticks. Rotating-file retention remains bounded to the
existing 512 KiB active file and two backups.

The control window is vertically resizable with a DPI-scaled 900-logical-pixel minimum width. Its persistent sidebar switches among Routes, Automations, Integrations, Appearance, Settings, Diagnostics, and About. Routes presents live route cards and the route wizard with optional MQTT sync. Automations owns trigger and ordered-step composition. Integrations owns reusable MQTT profiles and plugin-wide setup. Appearance owns overlay preview, renderer selection, and renderer settings; its Test action sends two synthetic `VolumeStatus` rows at 30% and 70% through the same selection and `show_statuses` path as live routed updates. Settings owns startup, language, and configuration archives. The packaged `web/i18n.js` catalog provides English, German, Spanish, French, and Italian command-center text with English fallback; hardware names, user text, raw diagnostics, and unknown external-plugin strings remain opaque. Unmapped pages do not participate in keyboard traversal. Tray Refresh remains the explicit status rediscovery action; the main window has no Refresh button.

Widget state derives from `_busy`, monitor availability, confirmed volume, display-listener liveness, and topology validity. During a valid active write the volume controls remain enabled so a new last target can be queued.

All interactive widgets participate explicitly in `Tab`/`Shift+Tab` traversal. `Escape` minimizes to the tray; removed root actions no longer reserve `Alt+R`, `Ctrl+R`, `F5`, `Alt+P`, or `Alt+U`. The embedded action list opens a selected plugin's configuration on double-click, while the Routes panel exposes its Add, Edit, Duplicate, and Remove actions directly. Disabled shortcut targets are ignored.

`VolumeOverlay` is a borderless tool `Toplevel` with a live palette. Normal mode shows percentage/progress and hides after 1.4 seconds. Error mode shows an `Unavailable` heading plus wrapped reason text, hides the progress bar, and remains for 2.8 seconds. Alpha is `0.96` in dark mode, `0.97` in light mode, and `1.0` in High Contrast; Tk's tool-window attribute remains best-effort.

Every presentation takes a fresh `GetCursorPos` reading and current `MONITORINFOEXW` snapshots. The display containing the cursor wins. If the cursor cannot be resolved to an enumerated display, the selected `MonitorRef.display_device_name` is used, with the primary or first enumerated display as the final fallback. Geometry is bottom-centered inside `rcWork`, supports negative virtual-screen coordinates, scales the side/top/bottom margins with `GetScaleFactorForMonitor`, and clamps oversized content inside the available work area.

Focus safety is fail-closed. The native top-level HWND must accept the preserved extended styles plus `WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` before Tk deiconifies it. `SetWindowPos(HWND_TOPMOST, ..., SWP_NOACTIVATE | SWP_SHOWWINDOW)` then positions and reveals it without a Tk `lift()` or focus call. A style or native-show failure withdraws the overlay instead of allowing an activating fallback.

`theme.is_windows_dark_mode_enabled()` reads the current user's:

```text
HKCU\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize\AppsUseLightTheme
```

Only a DWORD value of `0` selects dark mode. `SystemParametersInfoW(SPI_GETHIGHCONTRAST)` supplies the live High Contrast state; High Contrast suppresses the custom dark palette and uses Windows system color names throughout the Tk window and opaque overlay. Dark mode creates a custom ttk theme, while light/High Contrast prefers `vista`, `xpnative`, then `winnative` when available. Named Fluent styles provide the shared sidebar, card, navigation, dialog, field, button, and tree hierarchy without changing the Tk plugin UI contract. DWM attributes `20` then `19` are applied in both directions so a live transition also clears dark title chrome. These lookups are read-only.

`GetDpiForWindow` supplies the restored control window's current DPI with a 96-DPI fallback. Shell padding, sidebar width, status metrics, and minimum width scale from logical values, and a debounced top-level `<Configure>` callback reapplies them only when the window DPI changes. Overlay geometry separately retains its per-destination-screen scale lookup.

The manually maintained real-device captures are tracked at `docs/app.png` (452×203) and `docs/overlay.png` (210×122). They predate the route-page navigation, Fluent visual system, live theme/scaling behavior, and current error presentation. The user manual also contains scrubbed reference images rendered from the current packaged front end with fictional snapshot data. There is no automated screenshot workflow; replacing the real-device captures still requires real scrubbed application captures.

## Persistent data, registry, and filesystem ownership

The intended app-owned durable state is the main settings file, plugin-settings JSON, bounded diagnostic logs, an optional named current-user Run value, and Discord OAuth data in current-user Credential Manager. Windows separately persists the render-endpoint visibility and FenSound description changed through Core Audio; the app does not copy endpoint IDs into its JSON. The normal settings path is:

```text
%APPDATA%\fensoundswitch\settings.json
```

If `APPDATA` is unset or empty, `settings.SETTINGS_PATH` uses:

```text
<home>\fensoundswitch\settings.json
```

It inherits the current user's filesystem permissions. The schema is:

```json
{
  "schema_version": 14,
  "ui_language": "auto",
  "change_speed": "medium",
  "selected_monitor": {
    "description": "physical monitor description",
    "identity": {
      "device_path": "Windows monitor interface path",
      "manufacturer_id": "DEL",
      "product_code": 4660,
      "serial_number": "EXAMPLE-SERIAL"
    }
  }
}
```

`save_selected_monitor_key()` requires a stable identity and preserves a valid Change speed. `save_change_speed()` normalizes its value and preserves current schema-v2 or legacy monitor-selection data. Both create the parent directories, write indented UTF-8 JSON to sibling `settings.tmp`, and replace `settings.json`. This reduces exposure to a partial destination but provides no file lock. The session mutex prevents ordinary project instances in one Windows session from racing, but separate sessions and external tools are not coordinated. Persistence failure is not visible in the status bar.

The monitor-selection loader accepts the old unversioned description/ordinal shape for safe one-time promotion, rejects boolean ordinals, and treats missing files, I/O failures, invalid JSON, non-object roots, unknown versions, and invalid nested data as no selection. Change speed is an independent top-level preference: missing or invalid values default to `slow`, and valid values are `slow`, `medium`, and `fast`.

Route, signal, and language persistence uses schema version 14. `ui_language` stores `auto`, `en`, `de`, `es`, `fr`, or `it`; automatic mode resolves the Windows user locale's primary language and falls back to English. Each ordered `volume_routes` record has a stable `route_id`, a validated user-defined `name`, a presentation-only type enum, and JSON input/output endpoints. Older records default safely to `other`. Each ordered `action_signals` record has a stable ID, validated name, app-start/keyboard/tray/plugin triggers, and one to 32 ordered plugin-action or bounded wait slots. MQTT profiles are plugin-owned JSON and are referenced by stable IDs from routes and triggers. Schema-v6 route records are read safely with a deterministic `<input ID> to <output ID>` name and are upgraded only when settings are next saved, preserving unrelated settings. Route names identify independent output instances in the Routes table, status messages, and all overlay rows.

The monitor's actual volume is external mutable hardware state, not app storage. The app reads it after discovery or selection and never backs it up or restores it on exit.

Plugin-owned settings live under `%APPDATA%\fensoundswitch\plugin-settings`; MQTT profiles may contain broker credentials, while Discord OAuth client configuration and tokens remain Credential Manager-only. First-party executable code lives in the bundled `plugins` package and is imported directly. External executable code is discovered separately under `external-plugins` beside the source/executable and `%APPDATA%\windows-ddc\plugins`.

`diagnostics.LOG_PATH` normally resolves to `%LOCALAPPDATA%\fensoundswitch\fensoundswitch.log`, falling back to `APPDATA` and then the home directory. `RotatingFileHandler` caps the current log at 512 KiB and retains two backups. Handler creation failure installs a managed `NullHandler`, so an unwritable diagnostic location never blocks application startup. Routine GUI messages log operation classes rather than monitor descriptions, identities, or device paths; unexpected top-level tracebacks can still contain local source paths.

`autostart.py` treats `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\FenSoundSwitch` as the Start with Windows source of truth. A legacy `windows-ddc` value is read for compatibility; only an explicit checkbox change writes the new value and removes the legacy value. A packaged launch quotes the installed standalone executable path from `sys.argv[0]`; a source launch quotes a sibling `pythonw.exe` when available plus the repository `app.py`. The helper rejects commands longer than the Windows Run-key limit of 260 characters. Registry errors restore the prior checkbox value, update status, and emit a privacy-safe diagnostic. Moving the registered target can leave a stale value until the user disables or replaces it.

### Backup and restore format

The main-window Export action opens a save dialog in `%APPDATA%\fensoundswitch\configurations` with a timestamped `.fsc` filename by default. The ZIP-compressed archive contains `settings.json` plus flat `plugin-settings/*.json` files, all validated as JSON objects before import. Every export is copied into that default directory for the import history. On first primary launch, `default.py` creates `default.fsc` in the same directory without overwriting an existing archive. Archives deliberately exclude Credential Manager OAuth secrets, executable plugins, logs, audio-endpoint state, and hardware state. The Import down-arrow shows the five newest non-default archives and waits for the user to select one. Every import requires confirmation that the app will restart, replaces saved main and plugin settings only after archive validation, shuts down through the normal controller lifecycle, and re-executes the app. The Default action reads this generated archive. There is no database dump, encryption, or integrity signature.

Tests must replace settings/plugin paths and diagnostic destinations with unique temporary paths and mock `autostart.winreg`. Audio-output tests mock registry enumeration, COM visibility, and elevation. Discord tests mock Credential Manager, browser, named-pipe, and HTTPS boundaries. Automated tests must not read, redirect, mutate, or delete live app-data, credentials, Run values, audio endpoints, Discord settings, or grants.

## Authentication and security boundaries

There is no FenSoundSwitch account model because there is no remote or multi-user application interface. The primary process runs unelevated in the launching user's interactive session. There is no elevation manifest; a narrowly scoped helper process is launched through `runas` only when the selected endpoint needs the fixed FenSound description. Discord independently controls its OAuth consent and restricted RPC scopes.

The security-relevant boundaries are local:

1. **Global input hook.** The low-level hook receives desktop keyboard callbacks, acts only on Volume Down/Up, does not persist events, and can suppress those keys globally while ready.
2. **Physical hardware writes.** DDC/CI writes change monitor state and may produce an audible volume change. They are neither transactional nor rolled back.
3. **Native ABI.** Incorrect ctypes structures, argument types, callback signatures, or callback lifetimes can corrupt or crash the process.
4. **Cross-thread UI.** Tk is not thread-safe; queues are the required ownership boundary.
5. **Per-user files.** Settings and diagnostics are user-writable and unencrypted. Settings contain monitor identity metadata; routine diagnostics avoid it, although unexpected tracebacks can contain local paths. A device-interface path is machine-specific but is not a credential.
6. **Current-user autostart.** The opt-in Run value stores an absolute local command and executes it at sign-in. It requires no administrator access, but moving the target can leave stale machine-specific path data.
7. **Windows audio policy.** The primary reads machine endpoint metadata and uses a private Windows COM interface to persist visibility for positively matched display-audio endpoints. A topology race can occur after a validity check; the next successful refresh repairs the selected endpoint first. Unmatched outputs are never hidden.
8. **Elevated rename helper.** The helper accepts only a syntactically valid render endpoint ID and a code-fixed alias, performs one endpoint property write, and exits before ordinary app initialization. Windows administrator consent remains the authority boundary, and cancellation is nonfatal.
9. **Trusted external plugins.** Every discovered Python file executes unsandboxed in the primary process with current-user access. Folder placement is the opt-in boundary; there is no permissions mediation.
10. **Discord credentials and network.** Client configuration and tokens stay in current-user Credential Manager and are excluded from deliberate logs. OAuth token/refresh exchanges use Discord HTTPS; voice-setting commands use Discord's local named pipe. The app does not host a callback server.

External plugins can use arbitrary network paths. The bundled Discord plugin contacts Discord's OAuth token endpoint and local RPC pipe. The updater checks `https://api.github.com/repos/fensoft/FenSoundSwitch/releases/latest` and downloads only the validated official release MSI after acceptance. Dependency installation and Nuitka's `--assume-yes-for-downloads` can also contact package/toolchain servers during development or build.

## Build and deployment architecture

`pyproject.toml` uses `setuptools.build_meta` as its PEP 517 backend, with unpinned `setuptools` and `wheel` build-system requirements. It declares project version `1.4.0`, Python `>=3.10,<3.11`, and explicit flat modules:

```text
app, app_version, audio_outputs, bluetooth_audio, core_audio, config_archive, default, autostart, diagnostics, gui, localization, ddc, settings, theme, updater, plugin_api, plugin_hotkeys, plugin_manager, native_platform, macos_platform, macos_plugin_hotkeys, windows_platform, web_presentation, web_ui_host
```

Direct runtime dependencies pin `Pillow==10.1.0`, `monitorcontrol==4.2.0`, `paho-mqtt==2.1.0`, `pywebview==6.1`, and `pythonnet==3.0.5`. Pillow supersamples the strict packaged `plugins/macos_overlay/assets/*.svg` icon geometry and overlay text before Lanczos downsampling; pywebview and pythonnet host the local Windows WebView2 presentation child. Setuptools package data and the Nuitka build both include that plugin-owned asset directory. The `build` extra pins `Nuitka==4.2`. There is no lockfile; build-system requirements and transitive build dependencies are not fully pinned.

`gui.py`'s function-local import is still a direct Python import, and `plugin_manager.py` directly imports every bundled provider from `plugins`; `build_exe.ps1` also passes `--include-package=plugins`, so Nuitka embeds the bundled framework/plugins. Files discovered from adjacent `external-plugins`, per-user `%APPDATA%\fensoundswitch\plugins`, or the legacy trusted `%APPDATA%\windows-ddc\plugins` fallback are deliberately not build inputs or embedded data; the executable imports them from disk after restart.

`build_exe.ps1` resolves a 64-bit `python`, changes to its own repository directory, checks `app.py` and `FenSoundSwitch.ico`, then creates a temporary ignored `fensoundswitch-version.txt` build resource and invokes Nuitka. The default build version is `dev`. Tag publication accepts `major.minor` or `major.minor.patch` with an optional leading `v` and passes the exact `github.ref_name`; `app_version.py` reads that bundled resource for the About page, while source execution falls back to `dev`. Numeric tag components are padded for Windows file/product metadata and normalized to three fields for MSI upgrades. The temporary resource is removed in `finally`. The MSI uses the same icon for Add/Remove Programs and explicitly assigns it to the advertised Start Menu shortcut.

- `--standalone` so the installed executable has no self-extracting bootstrap
- `--windows-console-mode=disable`
- `--enable-plugins=tk-inter`
- `--include-package=plugins`
- `--windows-icon-from-ico=FenSoundSwitch.ico`
- `--include-data-files=FenSoundSwitch.ico=FenSoundSwitch.ico`
- `--output-dir=dist`
- `--output-filename=FenSoundSwitch.exe`
- `--remove-output`
- `--assume-yes-for-downloads`
- entrypoint `app.py`

The runtime data copy of the icon is essential because `theme.APP_ICON_PATH` resolves a file beside `theme.py`; an embedded PE icon alone does not satisfy that lookup.

Nuitka compiler intermediates are isolated in a unique system temporary directory to avoid synchronized-folder and antivirus file locks. Only after compilation succeeds does Windows `robocopy /MIR` synchronize the completed tree into ignored `dist\FenSoundSwitch\`, avoiding delete failures from synchronized-folder directory handles. `build_installer.ps1` uses pinned WiX 6.0.2 and `installer\FenSoundSwitch.wxs` to harvest that standalone tree into `dist\FenSoundSwitch.msi`, then runs Windows Installer ICE validation. The native per-machine MSI installs under Program Files, creates an all-users Start Menu shortcut, supports major and same-version replacement through a stable UpgradeCode, and removes application files without deleting per-user settings or credentials. It cannot safely remove each profile's optional HKCU autostart value, so users should disable Start with Windows before uninstalling. It has no executable installer bootstrap. The Release workflow verifies a `dev` MSI for `master` pushes without uploading it; a pushed version tag embeds that tag and publishes the MSI to the matching GitHub release. Releases remain unsigned.

The setuptools configuration defines no package-data rule for `FenSoundSwitch.ico`; generated `SOURCES.txt` also omits it. An ordinary wheel/non-editable source install therefore falls back to default icons at runtime. Editable source execution sees the repository file, while the Nuitka build explicitly includes it.

Ignored `fensoundswitch.egg-info\` is setuptools-generated residue, not source of truth, and can lag behind `README.md` or `pyproject.toml`. Ignored `__pycache__\` and `dist\` are also generated. None should be hand-maintained or committed.

### Accepted release updates

The primary GUI owns updater state only after the single-instance/Tk boundary. Eligible builds are packaged Windows executables with numeric release versions; source execution, `dev`, and macOS do not perform checks or launch the Windows installer. Background workers fetch bounded latest-release metadata from the fixed public `fensoft/FenSoundSwitch` GitHub repository and accept only a newer stable numeric version with the exact `FenSoundSwitch.msi` asset. Worker results enter Tk through `_post_to_ui()`; workers never call Tk. About exposes an explicit check and installation retry.

Explicit acceptance is required before any package download. Automatic offers use a Tk confirmation; the WebView Download and install action passes primary-owned acceptance directly, avoiding a second dialog behind WebView. The download still starts after the queued action returns, and duplicate clicks and shutdown remain guarded. Declining leaves the package undownloaded. Acceptance starts a bounded download into a unique OS temporary directory and requires the GitHub asset's exact declared size and SHA-256 digest to match before Windows Installer can open. Missing metadata, an invalid version or URL, a size/hash mismatch, download failure, cancellation, or failed installer launch prevents installation and leaves the application running with unchanged settings. Failed or cooperatively cancelled downloads are removed. Shutdown cancels pending timers and signals network workers without waiting for them. If the process exits before a daemon worker returns, its temporary files remain for OS cleanup; startup does not scan user temporary directories.

Only successful installer handoff requests the existing clean application shutdown, including plugin restoration and native-controller teardown. Windows Installer retains its normal visible interface and administrator-consent path. A hidden, profile-free system PowerShell helper runs in the original process user context and waits for visible Windows Installer completion. Only exit code 0 launches the same application path with --foreground; cancellation, failure, and reboot-required outcomes leave it closed. The helper does not request elevation for the application. MSI major upgrades use afterInstallExecute to preserve shared component ownership and the existing Start menu shortcut; component key paths and generated GUID inputs must remain stable. An MSI handed to Windows remains in OS temporary storage so installation can read it, with later cleanup left to the OS. GitHub's digest verifies download integrity; the releases remain unsigned. This updater does not publish a release or change the tag-only release-publication workflow.

## Background activity and absent subsystems

Display, tray, Volume-key-hook, and plugin-hotkey message pumps are event loops, while DDC, audio reconciliation, plugin actions, and updater network operations use background workers. There is no periodic monitor, volume, or audio-endpoint poll. The updater's Tk timers schedule its first check after five seconds and subsequent checks daily while an eligible packaged Windows release remains open. The Discord configuration window polls in-memory status every 200 ms only while that modal exists. Display notifications schedule a 500 ms debounced refresh and at most three retry timers; tray Refresh and every actual write also perform discovery. Successful selected-monitor reads schedule coalesced audio reconciliation. There are no durable events, job queues, or cron-style tasks.

There is likewise no web frontend/backend split, database schema, migration command, health endpoint, readiness probe, or liveness probe. Discord OAuth and local RPC are a client integration rather than an operated backend.

## Health and failure behavior

The status bar is the immediate health surface:

- startup begins at `Searching for monitors...`;
- successful initial read reports Ready, monitor count, and selected description;
- empty discovery reports `No DDC/CI monitors found.`;
- monitor, hook, tray, and autostart-update exceptions are formatted into status text.
- inconclusive or failed sound-output matching is reported without disabling otherwise-ready monitor-volume control.

The packaged executable disables its console. `diagnostics.py` retains lifecycle, thread/component, native-subsystem, settings-save, autostart-update, DDC watchdog, refresh/write, queued-callback, shutdown, and top-level failure records in a bounded per-user log. Tray failures still restore the main window so an immediate status remains visible.

Volume-control readiness requires a live display listener, valid topology generation, unique selected identity, and confirmed volume. Key-consumption readiness additionally requires an active keyboard hook. Refresh clears readiness while it runs and restores it only after an exact match and successful read. Topology and write failures trigger bounded automatic rediscovery; external OSD/tool volume changes are not reconciled automatically.

Known failure-state caveats include:

- an in-flight native DDC call cannot be cancelled, so a topology event can race with the final pre-write generation check;
- a DDC call that never returns keeps monitor control disabled until the application is restarted; the worker stays daemonized and no concurrent replacement call is started;
- if Windows emits no notification before a first post-change press, that press can be consumed while asynchronous revalidation rejects the write; subsequent presses pass through;
- a set may succeed before its readback fails;
- duplicate restoration is a best-effort broadcast and can be missed during the primary instance's very early startup or shutdown;
- diagnostic-handler creation is deliberately nonfatal, so an unwritable log location leaves only the status bar (and standard error in source runs).
- the private endpoint-visibility interface is Windows-version dependent, and an elevated rename request can be cancelled; both failures leave DDC volume control available;
- a topology event can race with an already-entered endpoint-policy call, so a newly selected endpoint may remain hidden until the next successful revalidation makes it visible first.

## Development and testing

The standard-library test suite covers fail-safe Volume hotkeys, passive forwarding plugin shortcuts, deterministic discovery/failure isolation, Discord credential migration/OAuth helpers/output restoration, EDID parsing, stable identity/settings, Change speed, autostart and diagnostics, topology generations, display/theme routing, fresh-wrapper writes, fail-closed audio endpoint matching, strict helper dispatch, single-instance composition, tray snapshots, overlay placement/no-activate behavior, live accessibility/scaling, queue containment, DDC watchdogs, native lifecycle waits, CI safety, and shutdown diagnostics. It has no third-party test framework, linter, formatter, or type checker.

`.github/workflows/ci.yml` runs on `windows-latest` for pushes, pull requests, and manual dispatches with Python 3.10. It installs the runtime project, runs the unit suite, compiles runtime modules including `updater.py`, checks installed dependencies, parses both build scripts and the WiX source without executing them, checks tracked/staged whitespace, and requires a clean repository state. It neither starts `app.py` nor invokes hardware tools, live audio enumeration/mutation, monitor enumeration, live updater checks/downloads/installer launch, installer builds, publishing, or deployment. `.github/workflows/release.yml` builds and verifies the standalone application and MSI on `master`, publishing the MSI only for pushed tags. `tests/test_ci_workflow.py` locks down both workflow contracts.

Do not use application launch as a routine smoke test. It reads and writes user settings, starts a global hook, creates native tray state, and contacts physical monitor hardware. `build_exe.ps1` also writes ignored artifacts and may download tooling.

An authorized manual Windows/hardware pass is required for changes to plugin discovery/shortcuts, Discord RPC/OAuth, monitor discovery/selection/DDC, audio endpoint policy/rename, key interception, autostart, tray lifecycle, theme/accessibility/scaling, overlay, or shutdown. Settings use temporary paths; autostart/audio/Discord tests mock registry, native, credential, and network boundaries. Pure DDC wrapper tests use fake context-manager monitor objects.

Updater tests mock HTTPS, release metadata, downloads, and Windows Installer launch, with isolated temporary paths. Test accepted/declined notifications, version/platform/build gating, malformed or missing release assets, size/hash failures, shutdown cancellation, retry, and successful handoff before app shutdown. Installing an update requires separate explicit authorization; neither unit tests nor routine GUI validation may perform a real download or installer launch.

## Things to preserve

- Keep `app.py` as the single supported composition root and `main.py` as an explicit unsupported stub unless compatibility policy changes.
- Acquire and retain `SingleInstanceGuard` before creating Tk; duplicate launches must remain side-effect-free apart from the best-effort restore broadcast.
- Keep plugin imports/discovery and Credential Manager reads after the primary-instance/Tk boundary. Bundled plugins are direct package imports; trusted external plugins are auto-loaded from adjacent `external-plugins\` and per-user `plugins\`; isolate each failure.
- Keep plugin shortcut observation independent from the low-level Volume hook. Action shortcuts and routes may consume only configured held non-modifier key pairs; modifiers and unrelated input must forward. Dispatch away from the native thread, suppress held-key repeats and same-plugin overlap, and stop the observer before plugin shutdown.
- Keep Discord secrets and tokens out of JSON and diagnostics. Preserve first-consent honesty, silent reuse/refresh, concrete alternative selection, restoration in `finally`, and pipe close as fallback.
- Keep all Tk access on the main thread; use `_result_queue`, `_hotkey_delta_queue`, and `_post_to_ui()` at cross-thread boundaries.
- Route live theme broadcasts through `_post_to_ui()` and preserve debouncing, reversible light/dark chrome, Windows system colors in High Contrast, and current-window DPI reflow.
- Keep DDC work off Tk and serialize/coalesce writes. Do not start one hardware worker per key event.
- Keep audio-output work off Tk and coalesced. Preserve exact container matching, the single placeholder-container inference, selected-visible-first order, topology checks, non-display/unmatched exclusion, and one rename attempt per endpoint per process session.
- Keep the internal elevated helper before the mutex/logging boundary, strictly validate its endpoint ID, keep the alias code-fixed, and do not broaden it into a general privileged command surface.
- Keep monitorcontrol operations inside the monitor context manager and clamp all public volume results/targets to `0`–`100`.
- Preserve system key pass-through until a selected monitor has a successful volume read, and clear/pass through safely on loss of readiness.
- Keep native ctypes callbacks strongly referenced and stop display/hook/tray loops before destroying Tk.
- Keep tray state immutable and lock-protected, and keep the menu-open snapshot paired with its automation command IDs. Tray actions must enter Tk through `_post_to_ui()`.
- Do not use the displayed index or description ordinal as current persistent identity. Preserve version-2 matching and backward-compatible legacy loading.
- Never touch live per-user settings or diagnostics in automated work; use temporary paths.
- Never touch the live Run value in automated work. Preserve current-user-only opt-in writes, Windows quoting, the command-length check, source `pythonw.exe` preference, and installed standalone executable path.
- Never enumerate or mutate live audio endpoint state during automated work; mock registry/COM/ShellExecute boundaries. Manual audio validation must identify the exact endpoints and preserve unrelated outputs.
- Treat physical monitor volume and global keyboard handling as safety-sensitive side effects.
- Keep `[tool.setuptools].py-modules` synchronized when distributable runtime modules are added, renamed, or removed.
- Keep `FenSoundSwitch.ico`, `theme.APP_ICON_PATH`, and both Nuitka icon flags synchronized.
- Do not treat generated egg-info, `dist\`, or `__pycache__\` as authoritative source.
- Do not document APIs, services, authentication, databases, health probes, hotplug polling, machine-wide startup, signing, or deployment automation unless they are actually implemented.


### Independent route MQTT sync (schema 13)

A route may use `{"plugin_id": "", "parameters": {}}` as its input, meaning no
local input binding, while its output remains mandatory. Optional `mqtt_sync`
contains the existing MQTT route parameters (`profile_id`, `ha_name`, `ha_id`,
`max_value`). Old `input.plugin_id == "mqtt"` routes migrate to empty input and
`mqtt_sync` on load, without writing the file until an explicit save. Older inline
broker parameters remain supported and retain their route-derived topic identity.

For example, a route can persist:

```json
{
  "route_id": "route-room",
  "name": "Room",
  "route_type": "avr",
  "input": {"plugin_id": "", "parameters": {}},
  "output": {"plugin_id": "onkyo-volume", "parameters": {"profile_id": "receiver"}},
  "mqtt_sync": {"profile_id": "home", "ha_name": "Room", "ha_id": "room", "max_value": 100}
}
```

The manager owns an independent MQTT instance per route. Callback delivery checks
instance identity on Tk before queueing work; route rebuilds discard pending route
commands. Broker failures do not remove the output provider or keyboard input.
All hardware commands run on the existing serialized route worker. Explicit mute
uses optional `read_mute()` / `set_mute(bool)` capabilities and validates readback;
keyboard toggle remains a separate operation. DDC and other outputs without reliable
mute do not advertise an MQTT mute switch.

For base `<topic_prefix>/<ha_id>` (legacy inline routes use the route token):

| Topic suffix | Direction | Payload |
| --- | --- | --- |
| `/command` | To route | Integer volume, 0 through configured maximum |
| `/volume_delta/set` | To route | `up` or `down` (one percentage point) |
| `/mute/set` | To route | `ON` or `OFF`, when supported |
| `/volume/state` | From route | Confirmed integer volume |
| `/mute/state` | From route | Confirmed `ON` or `OFF` |
| `/availability` | From route | `online` or `offline` |
| `/mute/availability` | From route | Whether mute state is known |

Discovery and state are retained; commands must not be retained. Unsupported,
malformed, oversized and retained commands are ignored. Separate command/state
topics prevent feedback loops. An offline Last Will handles lost connections.
Reconnect republishes still-valid confirmed state; failures invalidate the cache.
No continuous device polling is added: feedback reflects application reads and
confirmed actions, not immediate detection of changes made by another controller.

MQTT commands use a bounded FIFO shared across volume, delta and mute so arrival
order is retained. Relative increases obey the MQTT maximum in the serialized
worker without lowering an already higher volume. Watchdog timeouts mark MQTT
unavailable immediately, and fast-write estimates require readback before they
can be published as confirmed state. Discovery removal is best effort when a
broker is disconnected; stale Home Assistant entities may require manual removal.

### Route list/detail workspace

`web/routes.js` is packaged and inlined alongside `i18n.js` and `app.js` by
`web_ui_host.py`; the child still has no direct hardware access or HTTP server.
Drafts are keyed by saved route ID or a temporary creation ID. Polled snapshots
update list/status/meter nodes without remounting an active form. Endpoint
requests carry per-draft revision guards; stale/disposed replies are ignored.
Save validates both endpoint parameter sets through the primary and freezes
that draft's controls until completion. A failed post-save snapshot never turns
a successful creation back into an unsaved draft. The local meter reads only
cached manager samples, not COM from Tk or JavaScript.

Hardware-free browser checks: create a preview copy of `web/index.html` under
`work/`, point its asset paths to `../web/`, and load
`../tests/route_workspace_browser.js` before the application scripts. In that
mock-only page, run `runRouteWorkspaceChecks()` to check draft persistence,
empty input, MQTT-independent sources, save retries/frozen controls, stale
endpoint responses, duplication and missing-meter state. Never inject this
fixture into a live application session.

Window-close requests now use the primary tray-confirmation path rather than shutdown. The child cancels the close event and hides only after confirmation; bridge-triggered destruction bypasses this interception during real shutdown. Tray Exit and updater/restart shutdown remain unchanged.
