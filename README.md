# FenSoundSwitch

## One set of volume keys. The sound you actually want.

`FenSoundSwitch` turns configured controls into a simple remote for your monitor, AV receiver, or both.

Build named routes for the rooms and devices you use. Choose a monitor or receiver for each route, then adjust them together from your keyboard. A tray-first WebView2 interface, configurable overlays, and optional Windows or Discord device switching keep control close without adding clutter. The interface is packaged locally and does not run a web server or load remote UI assets.

![FenSoundSwitch command center with example routes](docs/manual/command-center-routes.png)

## Why FenSoundSwitch

- Use Windows volume keys for a monitor, receiver, or several devices at once.
- Create clearly named routes such as `Desk monitor`, `Living room`, or `Movie night`.
- Control compatible displays, Windows applications and soundcards, Bluetooth audio devices, HTTP JSON devices, and popular network receivers.
- Optionally turn a configured receiver on and select its input when its route first activates.
- Reuse named MQTT/Home Assistant broker configurations across volume routes, button-triggered automations, and raw or Home Assistant-compatible publish steps.
- Choose **None** for a route's Input when no local keys should control it. Enable **MQTT sync** separately to share a route's volume and mute with MQTT/Home Assistant, with or without keyboard input. Existing MQTT-input routes migrate automatically without adding keyboard shortcuts.
- AVR automations offer **Set AVR input**, **Turn AVR on**, **Turn AVR off**, and **Mute AVR** once for all supported brands. Select a configured receiver profile; input choices follow that receiver. Mute explicitly keeps the receiver muted, while keyboard mute still toggles. Existing brand-specific saved actions remain supported.
- DDC input automation steps skip an absent selected monitor and continue with the following steps. Ambiguous monitor identities and DDC write/readback failures still stop the automation.
- Onkyo input actions fetch receiver-reported input names in the background when the editor opens. Renamed inputs appear when the receiver exposes them; otherwise standard names remain available. **Refresh input names** reloads names without changing receiver settings or saved input IDs.
- The Onkyo input picker marks the last confirmed active input with **★**, including on older receivers such as the TX-NR609. Opening or refreshing the editor reads the current input without switching it; an unavailable current-input query clears the marker.
- See a clean Windows 11 or macOS-style volume overlay.
- Keep the app quietly available in the notification area.
- Closing the window hides it to the tray; use **Exit** in the tray menu to quit.
- Build automations for monitor input, brightness, contrast, MQTT publishing, bounded HTTP requests, Windows power plans and audio devices, or optional Discord output switching. Run them when the app starts, from a keyboard shortcut, from a notification-area menu item, or from any combination of those triggers.
- Keep the Windows default playback and/or voice output active by rendering silence, continuously or after recent mouse movement.
- Start automatically with Windows.
- Export and restore configuration archives; protect exports because MQTT credentials are included.
- Follow the Windows language automatically or choose English, German, Spanish, French, or Italian for the command center.
- Check the exact release tag, or `dev` for source/local builds, on the About page.
- Accept an update notification to download and install the latest Windows release, or check from About.
- In About, **Download and install** is your confirmation: it starts the verified download and installer without a second app dialog. Windows may still request administrator approval; the app closes after installer handoff.

## Route audio activity (Windows)

The command center keeps its navigation on the left. In **Routes**, select a
route in the list to edit **Device & controls**, **Measured audio source**, and
**MQTT / Home Assistant** side by side or below; less-used settings are under
**Advanced options**. Drafts survive route/page navigation and live updates;
**Save changes** applies them, **Cancel** discards them, and **Duplicate** creates
an independent draft with a new Home Assistant identity.

In **Measured audio source**, **Audio level source (10 s peak)** selects
automatic metering, a Windows audio output, or Disabled. Automatic metering
supports Windows soundcard, microphone-gain and exact-application routes.
For DDC, AVR, Bluetooth or other routes, select the Windows output carrying
the sound; sound produced by a different device directly into an AVR cannot
be observed from Windows.

The selected source and local meter work independently of MQTT. Disabling MQTT
does not clear that source. Older routes without MQTT keep metering disabled;
existing MQTT sources migrate automatically when the configuration is next saved.

When MQTT sync is enabled, Home Assistant discovers a read-only **audio level (10 s peak)** sensor in
percent, rounded to a whole number. It tracks the largest sampled digital peak
in the last 10 seconds: increases are sent immediately (at the next sample),
decreases only when at least 5% below the last sent value (80 → 76, for example).
A one-second heartbeat repeats the last accepted value to keep it fresh.
It is not an average or acoustic loudness in dB SPL, and
endpoint metering is before master-volume attenuation. Software meters cannot
observe exclusive-mode audio and may report zero in that mode. Sampling can
miss sounds shorter than the polling interval. No audio is recorded.
Missing/failed sources are unavailable rather than zero; sensor readings expire
after three seconds without an update. This feature does not change volume,
mute, the Windows default device, or endpoint visibility.

## Platform Support

Windows 10 and Windows 11 support the complete current feature set, including DDC/CI monitor control, global media-volume key interception, tray operation, Windows endpoint automation, and Start with Windows.

macOS uses the local pywebview Cocoa/WebKit command center as its primary UI, with the existing Tk renderer kept hidden solely for the volume overlay. It supports the route editor, network receiver outputs, MQTT/Home Assistant routes, and configuration archives. Global shortcuts, monitor DDC control, menu-bar operation, Discord output switching, Windows endpoint automation, and Windows audio plugins are intentionally unavailable. The **Start at Login** toggle writes a current-user launchd agent.

## Get Started

1. Download `FenSoundSwitch.msi` from [GitHub Releases](https://github.com/fensoft/FenSoundSwitch/releases) and install it.
2. Launch **FenSoundSwitch** from the Start Menu and open the window from the notification area if needed.
3. Select **New route**, give it a name and informational type, select **Windows media keys** as the input, and choose an output.
4. Configure the output, then press Volume Up or Volume Down at a safe listening level.

Pass `--foreground` when launching the executable, or run `python app.py --foreground` from source, to open the command center immediately instead of starting in the notification area.

Windows requires the [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/#download-section), which is included with current Windows installations. On macOS, install a Python distribution that includes Tk and pywebview's Cocoa/WebKit dependencies, then run `python app.py --foreground`. Compatible monitor control requires DDC/CI enabled in the monitor menu and is currently Windows-only. Receiver control requires a supported receiver on your home network.

## Updates

Packaged Windows releases check [GitHub Releases](https://github.com/fensoft/FenSoundSwitch/releases) five seconds after startup and once daily while open. A newer stable release opens a confirmation notification. Accept it to download `FenSoundSwitch.msi`; declining downloads nothing. **About** also lets you check for updates and retry an installation. Source runs, `dev` builds, and macOS do not check automatically or install Windows updates.

The app verifies the download's size and GitHub-provided SHA-256 digest before opening the normal Windows Installer interface. Windows may request administrator permission. After handing off to the background update helper, FenSoundSwitch closes cleanly. The helper waits for Windows Installer and reopens the updated app on success, without elevating the app. Cancelling, failing, or requiring a reboot leaves the app closed; you can open it later from Start. Check, download, or helper-launch failures leave the app running and preserve your configuration. Failed or cooperatively cancelled downloads are removed. Shutdown signals cancellation without waiting for the network; exiting before the worker returns can leave a temporary file for OS cleanup. An installer handed to Windows also remains in the operating system's temporary directory for installation and later OS cleanup. Releases remain unsigned.

For Homebrew Python 3.12, install its separate Tk binding before creating the virtual environment:

```zsh
brew install python@3.12 python-tk@3.12
/opt/homebrew/opt/python@3.12/bin/python3.12 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python app.py --foreground
```

## Default Configuration

On first launch, FenSoundSwitch creates `%APPDATA%\fensoundswitch\configurations\default.fsc` from its bundled `default.py` definition. The **Default** button imports this ready-to-use Windows audio configuration:

- Volume Up and Volume Down control the default output route named **Output**.
- `Ctrl + Alt + F9` and `Ctrl + Alt + F10` control the default voice-output route named **Voice**.
- The Discord action is disabled.
- Audio keep-alive is enabled for both the default playback and voice outputs. It remains active while the mouse is moving and for 60 seconds afterward.

Default device automations:

- To cycle playback devices, press `Ctrl + Alt + F11`.
- To cycle recording devices, press `Ctrl + Alt + F7`.

> [!IMPORTANT]
> Once a route is ready, Volume Up and Volume Down control your configured route instead of Windows system volume. Mute is intercepted only when at least one ready routed output explicitly supports confirmed native mute; unsupported outputs, including DDC monitors, are left unchanged.

## User Documentation

- [Complete user manual](docs/MANUAL.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [What changed](CHANGELOG.md)

## For Developers

- [Build instructions](BUILD.md)
- [Technical documentation](docs/TECHNICAL.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Repository rules](AGENTS.md)
