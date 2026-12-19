from __future__ import annotations

from diagnostics import logged_operation

import json
import os
import socket
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from plugin_api import PLUGIN_API_VERSION, HotkeySpec, PluginHostContext, plugin_ui_document, plugin_ui_result
from plugins.avr_base import AvrFeaturePlugin
from plugins.avr_profiles import AVR_FEATURES, AVR_MUTE_ACTION, AVR_INPUT_ACTION, AVR_POWER_OFF_ACTION, AVR_POWER_ON_ACTION, load_profiles, new_profile_id, profile_options, save_payload


CONFIG_SCHEMA_VERSION = 1
DEFAULT_PORT = 60128
CONNECT_TIMEOUT_SECONDS = 2.0
IO_TIMEOUT_SECONDS = 2.0
INPUT_NAMES_REFRESH_SECONDS = 5.0
MAX_PACKET_SIZE = 4096
MAX_NRI_PACKET_SIZE = 128 * 1024
INPUT_OPTIONS = (
    ("Do not change input", ""),
    ("Video 1 / VCR-DVR", "00"),
    ("Video 2 / CBL-SAT", "01"),
    ("Video 3 / Game-TV", "02"),
    ("Video 4 / AUX 1", "03"),
    ("Video 5 / AUX 2", "04"),
    ("Video 6 / PC", "05"),
    ("Video 7", "06"),
    ("Extra 1", "07"),
    ("Extra 2", "08"),
    ("Extra 3", "09"),
    ("BD/DVD", "10"),
    ("Tape / TV-Tape", "20"),
    ("Tape 2", "21"),
    ("Phono", "22"),
    ("CD", "23"),
    ("FM", "24"),
    ("AM", "25"),
    ("Tuner", "26"),
    ("Music Server / DLNA", "27"),
    ("Internet Radio", "28"),
    ("USB Front", "29"),
    ("USB Rear", "2A"),
    ("Network", "2B"),
    ("USB toggle", "2C"),
    ("AirPlay", "2D"),
    ("Bluetooth", "2E"),
    ("Multi Channel", "30"),
    ("XM", "31"),
    ("Sirius", "32"),
    ("DAB", "33"),
    ("Universal Port", "40"),
    ("Line", "41"),
    ("Line 2", "42"),
    ("Optical", "44"),
    ("Coaxial", "45"),
    ("HDMI 5", "55"),
    ("HDMI 6", "56"),
    ("HDMI 7", "57"),
    ("Source", "80"),
)
INPUT_VALUES = frozenset(value for _label, value in INPUT_OPTIONS)


class OnkyoError(RuntimeError):
    """The configured receiver did not provide a usable main-zone response."""


@dataclass(frozen=True)
class ReceiverConfig:
    host: str
    port: int = DEFAULT_PORT
    power_on: bool = False
    startup_input: str = ""


@dataclass(frozen=True)
class MainZoneVolumeProfile:
    """Generic eISCP main-zone scale, where 0x00 through 0x64 maps to 0-100%."""

    minimum: int = 0x00
    maximum: int = 0x64

    def to_percent(self, value: int) -> int:
        if not self.minimum <= value <= self.maximum:
            raise OnkyoError("The receiver returned an unsupported main-zone volume value.")
        return round((value - self.minimum) * 100 / (self.maximum - self.minimum))

    def from_percent(self, value: int) -> int:
        value = max(0, min(100, int(value)))
        return round(self.minimum + value * (self.maximum - self.minimum) / 100)


GENERAL_MAIN_ZONE_PROFILE = MainZoneVolumeProfile()


def encode_eiscp(payload: bytes) -> bytes:
    """Encode one eISCP payload, including its fixed 16-byte binary header."""

    if not isinstance(payload, bytes) or not payload:
        raise ValueError("An eISCP payload must be non-empty bytes.")
    return b"ISCP" + (16).to_bytes(4, "big") + len(payload).to_bytes(4, "big") + b"\x01\x00\x00\x00" + payload


class EiscpParser:
    """Incrementally extracts payloads from a TCP eISCP byte stream."""

    def __init__(self, max_packet_size: int = MAX_PACKET_SIZE) -> None:
        self._buffer = bytearray()
        self._max_packet_size = max_packet_size

    def feed(self, data: bytes) -> list[bytes]:
        self._buffer.extend(data)
        messages: list[bytes] = []
        while True:
            if len(self._buffer) < 16:
                break
            if self._buffer[:4] != b"ISCP":
                marker = self._buffer.find(b"ISCP", 1)
                if marker < 0:
                    del self._buffer[:-3]
                else:
                    del self._buffer[:marker]
                continue
            header_size = int.from_bytes(self._buffer[4:8], "big")
            data_size = int.from_bytes(self._buffer[8:12], "big")
            if header_size < 16 or header_size > self._max_packet_size or data_size > self._max_packet_size:
                del self._buffer[:4]
                continue
            packet_size = header_size + data_size
            if len(self._buffer) < packet_size:
                break
            messages.append(bytes(self._buffer[header_size:packet_size]))
            del self._buffer[:packet_size]
        return messages


def _parse_input_names(payload: bytes) -> dict[str, str]:
    """NRI labels are display metadata, never a source of new command IDs."""
    message = "The receiver returned invalid input-name information."
    if not payload.startswith(b"!1NRI") or len(payload) > MAX_NRI_PACKET_SIZE:
        raise OnkyoError(message)
    try:
        xml = payload[5:].rstrip(b"\x1a\r\n").decode("utf-8")
        if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper() or "\x00" in xml:
            raise ValueError(message)
        root = ET.fromstring(xml)
    except (UnicodeError, ValueError, ET.ParseError) as exc:
        raise OnkyoError(message) from exc
    if root.tag != "response":
        raise OnkyoError(message)
    names: dict[str, str] = {}
    seen: set[str] = set()
    duplicates: set[str] = set()
    for selector in root.findall("./device/selectorlist/selector"):
        input_id = selector.get("id", "").upper()
        if not input_id or input_id not in INPUT_VALUES:
            continue
        if input_id in seen:
            duplicates.add(input_id)
        seen.add(input_id)
        try:
            main_zone = bool(int(selector.get("zone", "1"), 16) & 1)
        except ValueError:
            continue
        name = selector.get("name", "").strip()
        if selector.get("value", "1") != "1" or not main_zone or not name or len(name) > 128:
            continue
        if any(ord(char) < 32 or ord(char) == 127 for char in name):
            continue
        names[input_id] = name
    return {key: value for key, value in names.items() if key not in duplicates}


def _read_current_input(config: ReceiverConfig, cancelled: threading.Event) -> str | None:
    """Query the active input without switching it; works independently of NRI."""
    if cancelled.is_set():
        return None
    connection = socket.create_connection((config.host, config.port), timeout=CONNECT_TIMEOUT_SECONDS)
    try:
        if cancelled.is_set():
            return None
        connection.settimeout(IO_TIMEOUT_SECONDS)
        connection.sendall(encode_eiscp(b"!1SLIQSTN\r"))
        parser = EiscpParser()
        deadline = time.monotonic() + IO_TIMEOUT_SECONDS
        received = 0
        while not cancelled.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            connection.settimeout(remaining)
            data = connection.recv(MAX_PACKET_SIZE)
            received += len(data)
            if not data or received > MAX_PACKET_SIZE * 4:
                return None
            for payload in parser.feed(data):
                if payload.startswith(b"!1SLI"):
                    value = payload[5:].rstrip(b"\x1a\r\n").decode("ascii", errors="replace")
                    return value if value and value in INPUT_VALUES else None
    finally:
        connection.close()
    return None


def _read_input_names(config: ReceiverConfig, cancelled: threading.Event) -> dict[str, str]:
    """Bounded read-only query on a connection independent of routed volume."""
    if cancelled.is_set():
        return {}
    connection = socket.create_connection((config.host, config.port), timeout=CONNECT_TIMEOUT_SECONDS)
    try:
        if cancelled.is_set():
            return {}
        connection.settimeout(IO_TIMEOUT_SECONDS)
        connection.sendall(encode_eiscp(b"!1NRIQSTN\r"))
        parser = EiscpParser(MAX_NRI_PACKET_SIZE)
        deadline = time.monotonic() + IO_TIMEOUT_SECONDS
        received_size = 0
        while not cancelled.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OnkyoError("Timed out waiting for receiver input names.")
            connection.settimeout(remaining)
            data = connection.recv(MAX_PACKET_SIZE)
            if not data:
                raise OnkyoError("The receiver closed the eISCP connection.")
            received_size += len(data)
            if received_size > MAX_NRI_PACKET_SIZE * 2:
                raise OnkyoError("The receiver returned invalid input-name information.")
            for payload in parser.feed(data):
                if payload.startswith(b"!1NRI"):
                    return _parse_input_names(payload)
        return {}
    finally:
        connection.close()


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
    payload = json.dumps(
        {"schema_version": CONFIG_SCHEMA_VERSION, "host": config.host, "port": config.port, "power_on": config.power_on, "startup_input": config.startup_input},
        indent=2,
    )
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _main_zone_volume(payload: bytes) -> int | None:
    if not payload.startswith(b"!1MVL"):
        return None
    # eISCP receivers commonly terminate payloads with EOF (0x1A)
    # before CR/LF, including the NR696 main-zone response.
    value = payload[5:].rstrip(b"\x1a\r\n")
    if len(value) != 2:
        return None
    try:
        return int(value, 16)
    except ValueError:
        return None


def _main_zone_mute(payload: bytes) -> bool | None:
    value = payload.rstrip(b"\x1a\r\n")
    if value == b"!1AMT01":
        return True
    if value == b"!1AMT00":
        return False
    return None


class OnkyoVolumePlugin(AvrFeaturePlugin):
    avr_features = AVR_FEATURES
    avr_input_options = INPUT_OPTIONS
    supports_avr_input_name_refresh = True
    plugin_id = "onkyo-volume"
    name = "Onkyo eISCP volume"
    description = (
        "Controls a configured Onkyo/Integra eISCP receiver main zone. "
        "The NR696 is protocol-compatible, but is not automatically verified."
    )
    provider_name = "Onkyo eISCP main-zone volume"
    supports_fast_volume_write = True
    supports_native_mute = True

    def __init__(self) -> None:
        self._host: PluginHostContext | None = None
        self._config: ReceiverConfig | None = None
        self._socket: socket.socket | None = None
        self._parser = EiscpParser()
        self._lock = threading.Lock()
        self._activation_complete = False
        self._profiles: dict[str, dict[str, object]] = {}
        self._input_names_lock = threading.Lock()
        self._input_names: dict[tuple[str, str, int], dict[str, str]] = {}
        self._current_inputs: dict[tuple[str, str, int], str] = {}
        self._input_names_loading = False
        self._input_names_deadline = 0.0
        self._input_names_worker: threading.Thread | None = None
        self._input_names_cancelled = threading.Event()

    def _input_name_config(self, profile_id: object) -> ReceiverConfig | None:
        profile = self._profiles.get(profile_id) if isinstance(profile_id, str) else None
        config = profile.get("config") if isinstance(profile, dict) else None
        return _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **config}) if isinstance(config, dict) else None

    def avr_input_options_for_profile(self, profile_id: object) -> tuple[tuple[str, str], ...]:
        config = self._input_name_config(profile_id)
        if config is None:
            return INPUT_OPTIONS
        with self._input_names_lock:
            names = self._input_names.get((profile_id, config.host, config.port), {})
        return tuple((names.get(value, label), value) for label, value in INPUT_OPTIONS)

    def avr_input_names_loading(self) -> bool:
        with self._input_names_lock:
            # DNS resolution cannot be interrupted by a socket timeout. Stop
            # blocking the editor independently; keep the worker slot occupied
            # until it returns, and discard metadata arriving after this limit.
            return self._input_names_loading and time.monotonic() < self._input_names_deadline

    def avr_current_input_for_profile(self, profile_id: object) -> str | None:
        config = self._input_name_config(profile_id)
        if config is None:
            return None
        with self._input_names_lock:
            return self._current_inputs.get((profile_id, config.host, config.port))

    def refresh_avr_input_names(self) -> None:
        # Called on Tk; copy configs before handing immutable identities to I/O.
        profiles = tuple((profile_id, config) for profile_id in self._profiles
                         if (config := self._input_name_config(profile_id)) is not None)
        with self._input_names_lock:
            if self._input_names_loading or self._input_names_cancelled.is_set() or not profiles:
                return
            current_keys = {(profile_id, config.host, config.port) for profile_id, config in profiles}
            self._input_names = {key: names for key, names in self._input_names.items() if key in current_keys}
            self._current_inputs.clear()
            self._input_names_loading = True
            self._input_names_deadline = time.monotonic() + INPUT_NAMES_REFRESH_SECONDS
            worker = threading.Thread(target=self._refresh_input_names_worker, args=(profiles,),
                                      name="onkyo-input-names", daemon=True)
            self._input_names_worker = worker
        try:
            worker.start()
        except RuntimeError:
            with self._input_names_lock:
                self._input_names_loading = False
                self._input_names_worker = None

    def _refresh_input_names_worker(self, profiles: tuple[tuple[str, ReceiverConfig], ...]) -> None:
        try:
            for profile_id, config in profiles:
                if self._input_names_cancelled.is_set() or time.monotonic() >= self._input_names_deadline:
                    break
                try:
                    current = _read_current_input(config, self._input_names_cancelled)
                except Exception:
                    current = None
                with self._input_names_lock:
                    if current and not self._input_names_cancelled.is_set() and time.monotonic() < self._input_names_deadline:
                        self._current_inputs[(profile_id, config.host, config.port)] = current
                if self._input_names_cancelled.is_set() or time.monotonic() >= self._input_names_deadline:
                    break
                try:
                    names = _read_input_names(config, self._input_names_cancelled)
                except Exception as exc:
                    if self._host is not None:
                        self._host.logger.debug("Onkyo input names unavailable (%s); keeping fallback labels.", exc.__class__.__name__)
                    continue
                with self._input_names_lock:
                    if not self._input_names_cancelled.is_set() and time.monotonic() < self._input_names_deadline:
                        self._input_names[(profile_id, config.host, config.port)] = names
        finally:
            with self._input_names_lock:
                self._input_names_loading = False

    def initialize(self, host: PluginHostContext) -> None:
        self._host = host
        try:
            saved = host.load_plugin_settings()
            self._profiles = load_profiles(saved, lambda value: _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **value}) if isinstance(value, dict) else None)
            if self._profiles:
                self._config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **next(iter(self._profiles.values()))["config"]})
        except (OSError, ValueError, TypeError):
            self._config = None

    def create_output(self, parameters: object) -> "OnkyoVolumePlugin":
        if not isinstance(parameters, dict):
            raise ValueError("Onkyo route parameters must be an object.")
        instance = OnkyoVolumePlugin()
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
        return {
            "host": config.host if config is not None else "",
            "port": str(config.port if config is not None else DEFAULT_PORT),
            "power_on": config.power_on if config is not None else False,
            "startup_input": config.startup_input if config is not None else "",
        }

    def get_plugin_ui(self) -> dict[str, object]:
        selected = next(iter(self._profiles), "")
        profile = self._profiles.get(selected)
        values = self.route_output_form_values(dict(profile["config"]) if profile else {})
        return plugin_ui_document("Configure Onkyo eISCP volume", [
            {"id": "profile_id", "type": "select", "label": "Profile", "value": selected, "options": profile_options(self._profiles, include_new=True)},
            {"id": "name", "type": "text", "label": "Profile name", "value": str(profile["name"]) if profile else "", "required": True},
            {"id": "host", "type": "text", "label": "Host or IP address", "value": values["host"], "required": True},
            {"id": "port", "type": "integer", "label": "TCP port", "value": int(values["port"]), "minimum": 1, "maximum": 65535, "required": True},
        ], [{"id": "save", "label": "Save", "kind": "submit", "async": False}, {"id": "delete", "label": "Delete profile", "kind": "action", "async": False}], "Configure named receivers once under AVR. Routes select a profile.")

    def invoke_plugin_ui_action(self, action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id == "delete":
            profile_id = values.get("profile_id")
            if not isinstance(profile_id, str) or profile_id not in self._profiles: raise ValueError("Select an AVR profile to delete.")
            self._profiles.pop(profile_id)
            if self._host is None: raise RuntimeError("Onkyo integration is not initialized.")
            self._host.save_plugin_settings(save_payload(self._profiles))
            self._config = None if not self._profiles else _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **next(iter(self._profiles.values()))["config"]})
            return plugin_ui_result("complete", message="Onkyo AVR profile deleted.")
        if action_id != "save": raise ValueError(f"Unknown Onkyo integration action {action_id!r}.")
        profile_id = values.get("profile_id") if isinstance(values.get("profile_id"), str) else ""
        profile_id = profile_id or new_profile_id()
        name = str(values.get("name", "")).strip()
        config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, "host": str(values.get("host", "")), "port": _parse_port(str(values.get("port", "")))})
        if not name or config is None: raise ValueError("Enter a profile name, valid host, and TCP port.")
        self._profiles[profile_id] = {"id": profile_id, "name": name, "config": {"host": config.host, "port": config.port}}
        if self._host is None: raise RuntimeError("Onkyo integration is not initialized.")
        self._host.save_plugin_settings(save_payload(self._profiles))
        self._config = config
        return plugin_ui_result("save", values={"profile_id": profile_id, "name": name, "host": config.host, "port": config.port}, message="Onkyo AVR profile saved.")

    def validate_route_output_form(self, host: str, port: str, power_on: object = False, startup_input: object = "") -> dict[str, object]:
        config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, "host": host, "port": _parse_port(port), "power_on": power_on, "startup_input": startup_input})
        if config is None:
            raise ValueError("Enter a valid host, TCP port, power option, and Onkyo input.")
        return {"host": config.host, "port": config.port, "power_on": config.power_on, "startup_input": config.startup_input}

    def get_route_output_ui(self, parameters: Mapping[str, object]) -> dict[str, object]:
        values = self.route_output_form_values(dict(parameters))
        return plugin_ui_document("Configure Onkyo eISCP route", [{"id": "profile_id", "type": "select", "label": "AVR profile", "value": parameters.get("profile_id", ""), "options": profile_options(self._profiles), "required": True}], [{"id": "save", "label": "Save", "kind": "submit", "async": False}], "Select an AVR profile configured under Integrations.")

    def invoke_ui_action(self, action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id != "save":
            raise ValueError(f"Unknown Onkyo UI action {action_id!r}.")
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
            return False, "Configure an Onkyo eISCP receiver in Integrations."
        return True, None

    @logged_operation
    def activate_volume_provider(self) -> None:
        return

    @logged_operation
    def deactivate_volume_provider(self) -> None:
        return

    def on_volume_topology_changed(self) -> None:
        return

    def _create_avr_action_output(self, config: Mapping[str, object]) -> "OnkyoVolumePlugin":
        instance = type(self)()
        instance._config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **config})
        return instance

    def _execute_avr_action(self, action_id: str, values: Mapping[str, object]) -> None:
        if action_id == AVR_INPUT_ACTION:
            self._send_unconfirmed_locked(f"!1SLI{values['input']}\r".encode("ascii"))
        elif action_id == AVR_POWER_ON_ACTION:
            self._send_unconfirmed_locked(b"!1PWR01\r")
        elif action_id == AVR_POWER_OFF_ACTION:
            self._send_unconfirmed_locked(b"!1PWR00\r")
        elif action_id == AVR_MUTE_ACTION:
            if self._request_mute_locked(b"!1AMT01\r") is not True:
                raise OnkyoError("The receiver did not confirm its main-zone mute state.")
        else:
            raise ValueError("That AVR feature is unavailable.")

    @logged_operation
    def read_volume(self) -> int:
        with self._lock:
            return GENERAL_MAIN_ZONE_PROFILE.to_percent(self._request_volume_locked(b"!1MVLQSTN\r"))

    @logged_operation
    def write_volume(self, target_volume: int) -> int:
        raw_value = GENERAL_MAIN_ZONE_PROFILE.from_percent(target_volume)
        with self._lock:
            response = self._request_volume_locked(f"!1MVL{raw_value:02X}\r".encode("ascii"))
            return GENERAL_MAIN_ZONE_PROFILE.to_percent(response)

    @logged_operation
    def write_volume_fast(self, target_volume: int) -> None:
        raw_value = GENERAL_MAIN_ZONE_PROFILE.from_percent(target_volume)
        with self._lock:
            self._send_unconfirmed_locked(f"!1MVL{raw_value:02X}\r".encode("ascii"))

    @logged_operation
    def read_mute(self) -> bool:
        with self._lock:
            return self._request_mute_locked(b"!1AMTQSTN\r")

    @logged_operation
    def set_mute(self, muted: bool) -> bool:
        if type(muted) is not bool:
            raise ValueError("Mute state must be boolean.")
        with self._lock:
            confirmed = self._request_mute_locked(b"!1AMT01\r" if muted else b"!1AMT00\r")
            if confirmed is not muted:
                raise RuntimeError("The receiver did not confirm its mute state.")
            return confirmed

    @logged_operation
    def toggle_mute(self) -> bool:
        with self._lock:
            return self._request_mute_locked(b"!1AMTTG\r")

    def shutdown(self, timeout: float) -> bool:
        self._input_names_cancelled.set()
        with self._lock:
            self._close_transport_locked()
        worker = self._input_names_worker
        if worker is not None and worker.is_alive():
            worker.join(max(0.0, timeout))
        return worker is None or not worker.is_alive()

    def _request_volume_locked(self, command: bytes) -> int:
        try:
            connection = self._connection_locked()
            connection.sendall(encode_eiscp(command))
            deadline = time.monotonic() + IO_TIMEOUT_SECONDS
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OnkyoError("Timed out waiting for the receiver main-zone volume.")
                connection.settimeout(remaining)
                received = connection.recv(MAX_PACKET_SIZE)
                if not received:
                    raise OnkyoError("The receiver closed the eISCP connection.")
                for payload in self._parser.feed(received):
                    volume = _main_zone_volume(payload)
                    if volume is not None:
                        return volume
        except (OSError, socket.timeout, OnkyoError) as exc:
            self._close_transport_locked()
            if isinstance(exc, OnkyoError):
                raise
            raise OnkyoError(f"Could not communicate with the configured Onkyo receiver: {exc}") from exc

    def _request_mute_locked(self, command: bytes) -> bool:
        try:
            connection = self._connection_locked()
            connection.sendall(encode_eiscp(command))
            deadline = time.monotonic() + IO_TIMEOUT_SECONDS
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OnkyoError("Timed out waiting for the receiver main-zone mute state.")
                connection.settimeout(remaining)
                received = connection.recv(MAX_PACKET_SIZE)
                if not received:
                    raise OnkyoError("The receiver closed the eISCP connection.")
                for payload in self._parser.feed(received):
                    muted = _main_zone_mute(payload)
                    if muted is not None:
                        return muted
        except (OSError, socket.timeout, OnkyoError) as exc:
            self._close_transport_locked()
            if isinstance(exc, OnkyoError):
                raise
            raise OnkyoError(f"Could not communicate with the configured Onkyo receiver: {exc}") from exc

    def _connection_locked(self) -> socket.socket:
        config = self._config
        if config is None:
            raise OnkyoError("Configure an Onkyo eISCP receiver in Integrations.")
        if self._socket is None:
            self._socket = socket.create_connection((config.host, config.port), timeout=CONNECT_TIMEOUT_SECONDS)
            self._socket.settimeout(IO_TIMEOUT_SECONDS)
            self._parser = EiscpParser()
        return self._socket

    def _send_unconfirmed_locked(self, *commands: bytes) -> None:
        config = self._config
        if config is None:
            raise OnkyoError("Configure an Onkyo eISCP receiver in Integrations.")
        try:
            # Keep the eISCP connection open for rapid volume changes. Opening
            # and closing a TCP connection for every held-key tick makes the
            # receiver appear to update roughly once per second.
            connection = self._connection_locked()
            for command in commands:
                connection.sendall(encode_eiscp(command))
        except OSError as exc:
            self._close_transport_locked()
            raise OnkyoError(f"Could not communicate with the configured Onkyo receiver: {exc}") from exc

    def _close_transport_locked(self) -> None:
        connection, self._socket = self._socket, None
        self._parser = EiscpParser()
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass

    def _require_host(self) -> PluginHostContext:
        if self._host is None:
            raise RuntimeError("Onkyo volume plugin is not initialized.")
        return self._host


def _parse_port(value: str) -> object:
    try:
        return int(value.strip(), 10)
    except (AttributeError, ValueError):
        return None


def create_plugin() -> OnkyoVolumePlugin:
    return OnkyoVolumePlugin()
