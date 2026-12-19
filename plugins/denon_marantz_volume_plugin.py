from __future__ import annotations

from diagnostics import logged_operation

import json
import os
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from plugin_api import PLUGIN_API_VERSION, HotkeySpec, PluginHostContext, plugin_ui_document, plugin_ui_result
from plugins.avr_base import AvrFeaturePlugin
from plugins.avr_profiles import AVR_FEATURES, AVR_MUTE_ACTION, AVR_INPUT_ACTION, AVR_POWER_OFF_ACTION, AVR_POWER_ON_ACTION, load_profiles, new_profile_id, profile_options, save_payload


CONFIG_SCHEMA_VERSION = 1
DEFAULT_PORT = 23
CONNECT_TIMEOUT_SECONDS = 2.0
IO_TIMEOUT_SECONDS = 2.0
MAX_LINE_SIZE = 256
INPUT_OPTIONS = (("Do not change input", ""),) + tuple((value.replace("/", " / ").title(), value) for value in (
    "PHONO", "CD", "TUNER", "DVD", "BD", "TV", "SAT/CBL", "DVR", "GAME", "GAME2", "V.AUX", "DOCK",
    "HDRADIO", "IPOD", "RHAPSODY", "NAPSTER", "PANDORA", "LASTFM", "FLICKR", "FAVORITES", "IRADIO",
    "SERVER", "USB DIRECT", "IPOD DIRECT", "USB", "IPD", "NET", "BT", "MPLAY", "AUX1", "AUX2", "AUX3",
    "AUX4", "AUX5", "AUX6", "AUX7", "QUICK1", "QUICK2", "QUICK3", "QUICK4", "QUICK5", "SMART1",
    "SMART2", "SMART3", "SMART4", "SMART5",
))
INPUT_VALUES = frozenset(value for _label, value in INPUT_OPTIONS)


class DenonMarantzError(RuntimeError):
    """The configured AVR did not provide a usable main-zone response."""


@dataclass(frozen=True)
class ReceiverConfig:
    host: str
    port: int = DEFAULT_PORT
    power_on: bool = False
    startup_input: str = ""


@dataclass(frozen=True)
class MainZoneVolumeProfile:
    """Generic AVR `MV` scale: native 0.0 through 99.5 in 0.5 dB steps."""

    minimum_half_steps: int = 0
    maximum_half_steps: int = 199

    def to_percent(self, half_steps: int) -> int:
        if not self.minimum_half_steps <= half_steps <= self.maximum_half_steps:
            raise DenonMarantzError("The receiver returned an unsupported main-zone volume value.")
        return round((half_steps - self.minimum_half_steps) * 100 / (self.maximum_half_steps - self.minimum_half_steps))

    def from_percent(self, value: int) -> int:
        value = max(0, min(100, int(value)))
        return round(self.minimum_half_steps + value * (self.maximum_half_steps - self.minimum_half_steps) / 100)


GENERAL_MAIN_ZONE_PROFILE = MainZoneVolumeProfile()


class AvrLineParser:
    """Incrementally extracts CR-terminated AVR commands from a TCP stream."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buffer.extend(data)
        lines: list[bytes] = []
        while True:
            marker = self._buffer.find(b"\r")
            if marker < 0:
                if len(self._buffer) > MAX_LINE_SIZE:
                    self._buffer.clear()
                break
            line = bytes(self._buffer[:marker])
            del self._buffer[: marker + 1]
            if line.endswith(b"\n"):
                line = line[:-1]
            if 0 < len(line) <= MAX_LINE_SIZE:
                lines.append(line)
        return lines


def _valid_config(value: object) -> ReceiverConfig | None:
    if not isinstance(value, dict) or value.get("schema_version") != CONFIG_SCHEMA_VERSION:
        return None
    if set(value) - {"schema_version", "host", "port", "power_on", "startup_input"}:
        return None
    host = value.get("host")
    port = value.get("port", DEFAULT_PORT)
    power_on = value.get("power_on", False)
    startup_input = value.get("startup_input", "")
    if not isinstance(host, str) or not (host := host.strip()) or len(host) > 253:
        return None
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return None
    if not isinstance(power_on, bool) or not isinstance(startup_input, str) or startup_input not in INPUT_VALUES:
        return None
    return ReceiverConfig(host, port, power_on, startup_input)


def _load_config(path: Path) -> ReceiverConfig | None:
    try:
        return _valid_config(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _save_config(path: Path, config: ReceiverConfig) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps({"schema_version": CONFIG_SCHEMA_VERSION, "host": config.host, "port": config.port, "power_on": config.power_on, "startup_input": config.startup_input}, indent=2)
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _main_zone_volume(line: bytes) -> int | None:
    if not line.startswith(b"MV"):
        return None
    value = line[2:]
    if len(value) == 2 and value.isdigit():
        return int(value) * 2
    if len(value) == 3 and value[:2].isdigit() and value[2:] in (b"0", b"5"):
        return int(value[:2]) * 2 + (value[2] - ord("0")) // 5
    return None


def _main_zone_mute(line: bytes) -> bool | None:
    if line == b"MUON":
        return True
    if line == b"MUOFF":
        return False
    return None


def _encode_main_zone_volume(half_steps: int) -> bytes:
    if not GENERAL_MAIN_ZONE_PROFILE.minimum_half_steps <= half_steps <= GENERAL_MAIN_ZONE_PROFILE.maximum_half_steps:
        raise DenonMarantzError("The main-zone volume is outside the supported generic AVR range.")
    whole, fraction = divmod(half_steps, 2)
    return f"MV{whole:02d}".encode("ascii") if not fraction else f"MV{whole:02d}5".encode("ascii")


class DenonMarantzVolumePlugin(AvrFeaturePlugin):
    avr_features = AVR_FEATURES
    avr_input_options = INPUT_OPTIONS
    plugin_id = "denon-marantz-volume"
    name = "Denon/Marantz AVR volume"
    description = "Controls a configured generic Denon/Marantz AVR Ethernet main zone using its documented MV protocol."
    provider_name = "Denon/Marantz AVR main-zone volume"
    supports_fast_volume_write = True
    supports_native_mute = True

    def __init__(self) -> None:
        self._host: PluginHostContext | None = None
        self._config: ReceiverConfig | None = None
        self._socket: socket.socket | None = None
        self._parser = AvrLineParser()
        self._lock = threading.Lock()
        self._activation_complete = False
        self._profiles: dict[str, dict[str, object]] = {}

    def initialize(self, host: PluginHostContext) -> None:
        self._host = host
        try:
            saved = host.load_plugin_settings()
            self._profiles = load_profiles(saved, lambda value: _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **value}) if isinstance(value, dict) else None)
            if self._profiles: self._config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **next(iter(self._profiles.values()))["config"]})
        except (OSError, ValueError, TypeError):
            self._config = None

    def create_output(self, parameters: object) -> "DenonMarantzVolumePlugin":
        if not isinstance(parameters, dict):
            raise ValueError("Denon/Marantz route parameters must be an object.")
        instance = DenonMarantzVolumePlugin()
        profile_id = parameters.get("profile_id")
        profile = self._profiles.get(profile_id) if isinstance(profile_id, str) else None
        legacy = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **parameters})
        instance._config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **profile["config"]}) if profile else (self._config if self._config is not None else legacy)
        return instance

    def route_output_form_values(self, parameters: dict[str, object]) -> dict[str, object]:
        config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **parameters})
        profile = self._profiles.get(parameters.get("profile_id")) if isinstance(parameters.get("profile_id"), str) else None
        if profile is not None:
            config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **profile["config"]})
        return {"host": config.host if config is not None else "", "port": str(config.port if config is not None else DEFAULT_PORT), "power_on": config.power_on if config is not None else False, "startup_input": config.startup_input if config is not None else ""}

    def get_plugin_ui(self) -> dict[str, object]:
        selected = next(iter(self._profiles), "")
        profile = self._profiles.get(selected)
        values = self.route_output_form_values(dict(profile["config"]) if profile else {})
        return plugin_ui_document("Configure Denon/Marantz AVR volume", [{"id": "profile_id", "type": "select", "label": "Profile", "value": selected, "options": profile_options(self._profiles, include_new=True)}, {"id": "name", "type": "text", "label": "Profile name", "value": str(profile["name"]) if profile else "", "required": True}, {"id": "host", "type": "text", "label": "Host or IP address", "value": values["host"], "required": True}, {"id": "port", "type": "integer", "label": "TCP port", "value": int(values["port"]), "minimum": 1, "maximum": 65535, "required": True}], [{"id": "save", "label": "Save", "kind": "submit", "async": False}, {"id": "delete", "label": "Delete profile", "kind": "action", "async": False}], "Configure named receivers once under AVR. Routes select a profile.")

    def invoke_plugin_ui_action(self, action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id == "delete":
            profile_id = values.get("profile_id")
            if not isinstance(profile_id, str) or profile_id not in self._profiles: raise ValueError("Select an AVR profile to delete.")
            self._profiles.pop(profile_id)
            if self._host is None: raise RuntimeError("Denon/Marantz integration is not initialized.")
            self._host.save_plugin_settings(save_payload(self._profiles))
            self._config = None if not self._profiles else _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **next(iter(self._profiles.values()))["config"]})
            return plugin_ui_result("complete", message="Denon/Marantz AVR profile deleted.")
        if action_id != "save": raise ValueError(f"Unknown Denon/Marantz integration action {action_id!r}.")
        profile_id = values.get("profile_id") if isinstance(values.get("profile_id"), str) else ""
        profile_id = profile_id or new_profile_id()
        name = str(values.get("name", "")).strip()
        config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, "host": str(values.get("host", "")), "port": _parse_port(str(values.get("port", "")))})
        if not name or config is None: raise ValueError("Enter a profile name, valid host, and TCP port.")
        self._profiles[profile_id] = {"id": profile_id, "name": name, "config": {"host": config.host, "port": config.port}}
        if self._host is None: raise RuntimeError("Denon/Marantz integration is not initialized.")
        self._host.save_plugin_settings(save_payload(self._profiles))
        self._config = config
        return plugin_ui_result("save", values={"profile_id": profile_id, "name": name, "host": config.host, "port": config.port}, message="Denon/Marantz AVR profile saved.")

    def validate_route_output_form(self, host: str, port: str, power_on: object = False, startup_input: object = "") -> dict[str, object]:
        config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, "host": host, "port": _parse_port(port), "power_on": power_on, "startup_input": startup_input})
        if config is None:
            raise ValueError("Enter a valid host, TCP port, power option, and Denon/Marantz input.")
        return {"host": config.host, "port": config.port, "power_on": config.power_on, "startup_input": config.startup_input}

    def get_route_output_ui(self, parameters: Mapping[str, object]) -> dict[str, object]:
        return plugin_ui_document("Configure Denon/Marantz AVR route", [{"id": "profile_id", "type": "select", "label": "AVR profile", "value": parameters.get("profile_id", ""), "options": profile_options(self._profiles), "required": True}], [{"id": "save", "label": "Save", "kind": "submit", "async": False}], "Select an AVR profile configured under Integrations.")

    def invoke_ui_action(self, action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id != "save":
            raise ValueError(f"Unknown Denon/Marantz UI action {action_id!r}.")
        profile_id = values.get("profile_id")
        if not isinstance(profile_id, str) or profile_id not in self._profiles: raise ValueError("Select a configured AVR profile.")
        return plugin_ui_result("save", values={"profile_id": profile_id})

    def route_output_summary(self, parameters: dict[str, object]) -> str:
        values = self.route_output_form_values(parameters)
        return f"Configured: {values['host']}:{values['port']}" if values["host"] else "Not configured."

    def get_hotkey(self) -> HotkeySpec | None:
        return None

    def trigger(self) -> None:
        return

    def is_volume_provider_available(self) -> tuple[bool, str | None]:
        if self._config is None:
            return False, "Configure a Denon/Marantz AVR in Integrations."
        return True, None

    @logged_operation
    def activate_volume_provider(self) -> None:
        return

    @logged_operation
    def deactivate_volume_provider(self) -> None:
        return

    def on_volume_topology_changed(self) -> None:
        return

    def _create_avr_action_output(self, config: Mapping[str, object]) -> "DenonMarantzVolumePlugin":
        instance = type(self)()
        instance._config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **config})
        return instance

    def _execute_avr_action(self, action_id: str, values: Mapping[str, object]) -> None:
        if action_id == AVR_INPUT_ACTION:
            self._send_unconfirmed_locked(f"SI{values['input']}\r".encode("ascii"))
        elif action_id == AVR_POWER_ON_ACTION:
            self._send_unconfirmed_locked(b"PWON\r")
        elif action_id == AVR_POWER_OFF_ACTION:
            self._send_unconfirmed_locked(b"PWOFF\r")
        elif action_id == AVR_MUTE_ACTION:
            if self._request_mute_locked(b"MUON\r") is not True:
                raise DenonMarantzError("The receiver did not confirm its main-zone mute state.")
        else:
            raise ValueError("That AVR feature is unavailable.")

    @logged_operation
    def read_volume(self) -> int:
        with self._lock:
            return GENERAL_MAIN_ZONE_PROFILE.to_percent(self._request_volume_locked(b"MV?\r"))

    @logged_operation
    def write_volume(self, target_volume: int) -> int:
        command = _encode_main_zone_volume(GENERAL_MAIN_ZONE_PROFILE.from_percent(target_volume)) + b"\r"
        with self._lock:
            return GENERAL_MAIN_ZONE_PROFILE.to_percent(self._request_volume_locked(command))

    @logged_operation
    def write_volume_fast(self, target_volume: int) -> None:
        command = _encode_main_zone_volume(GENERAL_MAIN_ZONE_PROFILE.from_percent(target_volume)) + b"\r"
        with self._lock:
            self._send_unconfirmed_locked(command)

    @logged_operation
    def read_mute(self) -> bool:
        with self._lock:
            return self._request_mute_locked(b"MU?\r")

    @logged_operation
    def set_mute(self, muted: bool) -> bool:
        if type(muted) is not bool:
            raise ValueError("Mute state must be boolean.")
        with self._lock:
            confirmed = self._request_mute_locked(b"MUON\r" if muted else b"MUOFF\r")
            if confirmed is not muted:
                raise RuntimeError("The receiver did not confirm its mute state.")
            return confirmed

    @logged_operation
    def toggle_mute(self) -> bool:
        with self._lock:
            muted = self._request_mute_locked(b"MU?\r")
            target = not muted
            confirmed = self._request_mute_locked(b"MUON\r" if target else b"MUOFF\r")
            if confirmed != target:
                raise DenonMarantzError("The AVR did not confirm its main-zone mute state.")
            return confirmed

    def shutdown(self, timeout: float) -> bool:
        with self._lock:
            self._close_transport_locked()
        return True

    def _request_volume_locked(self, command: bytes) -> int:
        try:
            connection = self._connection_locked()
            connection.sendall(command)
            deadline = time.monotonic() + IO_TIMEOUT_SECONDS
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DenonMarantzError("Timed out waiting for the AVR main-zone volume.")
                connection.settimeout(remaining)
                received = connection.recv(MAX_LINE_SIZE)
                if not received:
                    raise DenonMarantzError("The AVR closed the Ethernet connection.")
                for line in self._parser.feed(received):
                    volume = _main_zone_volume(line)
                    if volume is not None:
                        return volume
        except (OSError, socket.timeout, DenonMarantzError) as exc:
            self._close_transport_locked()
            if isinstance(exc, DenonMarantzError):
                raise
            raise DenonMarantzError(f"Could not communicate with the configured AVR: {exc}") from exc

    def _request_mute_locked(self, command: bytes) -> bool:
        try:
            connection = self._connection_locked()
            connection.sendall(command)
            deadline = time.monotonic() + IO_TIMEOUT_SECONDS
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DenonMarantzError("Timed out waiting for the AVR main-zone mute state.")
                connection.settimeout(remaining)
                received = connection.recv(MAX_LINE_SIZE)
                if not received:
                    raise DenonMarantzError("The AVR closed the Ethernet connection.")
                for line in self._parser.feed(received):
                    muted = _main_zone_mute(line)
                    if muted is not None:
                        return muted
        except (OSError, socket.timeout, DenonMarantzError) as exc:
            self._close_transport_locked()
            if isinstance(exc, DenonMarantzError):
                raise
            raise DenonMarantzError(f"Could not communicate with the configured AVR: {exc}") from exc

    def _send_unconfirmed_locked(self, *commands: bytes) -> None:
        # Use a short-lived connection so unsolicited set echoes cannot be read as
        # a later query response on the persistent confirmed-read connection.
        config = self._config
        if config is None:
            raise DenonMarantzError("Configure a Denon/Marantz AVR in Integrations.")
        try:
            connection = socket.create_connection((config.host, config.port), timeout=CONNECT_TIMEOUT_SECONDS)
            try:
                connection.settimeout(IO_TIMEOUT_SECONDS)
                for command in commands:
                    connection.sendall(command)
            finally:
                connection.close()
        except OSError as exc:
            raise DenonMarantzError(f"Could not communicate with the configured AVR: {exc}") from exc

    def _connection_locked(self) -> socket.socket:
        config = self._config
        if config is None:
            raise DenonMarantzError("Configure a Denon/Marantz AVR in Integrations.")
        if self._socket is None:
            self._socket = socket.create_connection((config.host, config.port), timeout=CONNECT_TIMEOUT_SECONDS)
            self._socket.settimeout(IO_TIMEOUT_SECONDS)
            self._parser = AvrLineParser()
        return self._socket

    def _close_transport_locked(self) -> None:
        connection, self._socket = self._socket, None
        self._parser = AvrLineParser()
        if connection is not None:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass

    def _require_host(self) -> PluginHostContext:
        if self._host is None:
            raise RuntimeError("Denon/Marantz AVR volume plugin is not initialized.")
        return self._host


def _parse_port(value: str) -> object:
    try:
        return int(value.strip(), 10)
    except (AttributeError, ValueError):
        return None


def create_plugin() -> DenonMarantzVolumePlugin:
    return DenonMarantzVolumePlugin()
