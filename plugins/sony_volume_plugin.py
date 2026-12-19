from __future__ import annotations

from diagnostics import logged_operation

import http.client
import json
import os
import threading
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Mapping

from plugin_api import PLUGIN_API_VERSION, HotkeySpec, PluginHostContext, plugin_ui_document, plugin_ui_result
from plugins.avr_base import AvrFeaturePlugin
from plugins.avr_profiles import AVR_FEATURES, AVR_MUTE_ACTION, AVR_INPUT_ACTION, AVR_POWER_OFF_ACTION, AVR_POWER_ON_ACTION, load_profiles, new_profile_id, profile_options, save_payload


CONFIG_SCHEMA_VERSION = 1
DEFAULT_PORT = 10000
CONNECT_TIMEOUT_SECONDS = 2.0
IO_TIMEOUT_SECONDS = 2.0
MAX_RESPONSE_BYTES = 64 * 1024
MAIN_ZONE_OUTPUT = "extOutput:zone:1"
INPUT_OPTIONS = (
    ("Do not change input", ""),
    ("TV", "extInput:tv"),
    ("Bluetooth", "extInput:btAudio"),
    ("USB", "extInput:usb"),
    ("Network", "extInput:network"),
    ("Screen mirroring", "extInput:screenMirroring"),
    ("HDMI 1", "extInput:hdmi?port=1"),
    ("HDMI 2", "extInput:hdmi?port=2"),
    ("HDMI 3", "extInput:hdmi?port=3"),
    ("HDMI 4", "extInput:hdmi?port=4"),
    ("HDMI 5", "extInput:hdmi?port=5"),
    ("HDMI 6", "extInput:hdmi?port=6"),
    ("Video 1", "extInput:video?port=1"),
    ("Video 2", "extInput:video?port=2"),
    ("Component 1", "extInput:component?port=1"),
    ("Component 2", "extInput:component?port=2"),
    ("Composite 1", "extInput:composite?port=1"),
    ("Composite 2", "extInput:composite?port=2"),
    ("Line 1", "extInput:line?port=1"),
    ("Line 2", "extInput:line?port=2"),
    ("Optical 1", "extInput:optical?port=1"),
    ("Optical 2", "extInput:optical?port=2"),
    ("Coaxial 1", "extInput:coaxial?port=1"),
    ("Coaxial 2", "extInput:coaxial?port=2"),
)
INPUT_VALUES = frozenset(value for _label, value in INPUT_OPTIONS)


class SonyError(RuntimeError):
    """The configured Sony network receiver did not provide usable volume data."""


@dataclass(frozen=True)
class ReceiverConfig:
    host: str
    port: int = DEFAULT_PORT
    power_on: bool = False
    startup_input: str = ""


@dataclass(frozen=True)
class VolumeRange:
    minimum: Decimal
    maximum: Decimal

    def __post_init__(self) -> None:
        if not self.minimum < self.maximum or self.maximum - self.minimum > Decimal("1000"):
            raise SonyError("The receiver returned an unsupported main-zone volume range.")

    def to_percent(self, value: Decimal) -> int:
        if not self.minimum <= value <= self.maximum:
            raise SonyError("The receiver returned a main-zone volume outside its advertised range.")
        return int(((value - self.minimum) * 100 / (self.maximum - self.minimum)).quantize(Decimal("1"), ROUND_HALF_UP))

    def from_percent(self, value: int) -> Decimal:
        bounded = max(0, min(100, int(value)))
        return self.minimum + (self.maximum - self.minimum) * Decimal(bounded) / 100


def _valid_config(value: object) -> ReceiverConfig | None:
    if not isinstance(value, dict) or value.get("schema_version") != CONFIG_SCHEMA_VERSION:
        return None
    if set(value) - {"schema_version", "host", "port", "power_on", "startup_input"}:
        return None
    host = value.get("host")
    if "port" not in value:
        return None
    port = value.get("port")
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


def _decimal(value: object, field: str) -> Decimal:
    if not isinstance(value, str) or not value or len(value) > 32:
        raise SonyError(f"The receiver returned an invalid {field} value.")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise SonyError(f"The receiver returned an invalid {field} value.") from exc
    if not parsed.is_finite() or abs(parsed) > Decimal("1000"):
        raise SonyError(f"The receiver returned an invalid {field} value.")
    return parsed


def _format_volume(value: Decimal) -> str:
    result = format(value.normalize(), "f")
    return "0" if result in {"-0", ""} else result


class SonyVolumePlugin(AvrFeaturePlugin):
    avr_features = AVR_FEATURES
    avr_input_options = INPUT_OPTIONS
    plugin_id = "sony-volume"
    name = "Sony network AVR volume"
    description = (
        "Controls the generic Sony network-control API main zone. "
        "Protocol compatibility is not verified for any specific receiver model."
    )
    provider_name = "Sony network AVR main-zone volume"
    # A held repeat reuses the range confirmed by its initial normal write and
    # performs only the bounded JSON-RPC set request, never an extra readback.
    supports_fast_volume_write = True
    supports_native_mute = True

    def __init__(self) -> None:
        self._host: PluginHostContext | None = None
        self._config: ReceiverConfig | None = None
        self._lock = threading.Lock()
        self._next_request_id = 1
        self._volume_range: VolumeRange | None = None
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

    def create_output(self, parameters: object) -> "SonyVolumePlugin":
        if not isinstance(parameters, dict):
            raise ValueError("Sony route parameters must be an object.")
        instance = SonyVolumePlugin()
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
        return plugin_ui_document("Configure Sony AVR volume", [{"id": "profile_id", "type": "select", "label": "Profile", "value": selected, "options": profile_options(self._profiles, include_new=True)}, {"id": "name", "type": "text", "label": "Profile name", "value": str(profile["name"]) if profile else "", "required": True}, {"id": "host", "type": "text", "label": "Host or IP address", "value": values["host"], "required": True}, {"id": "port", "type": "integer", "label": "TCP port", "value": int(values["port"]), "minimum": 1, "maximum": 65535, "required": True}], [{"id": "save", "label": "Save", "kind": "submit", "async": False}, {"id": "delete", "label": "Delete profile", "kind": "action", "async": False}], "Configure named receivers once under AVR. Routes select a profile.")

    def invoke_plugin_ui_action(self, action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id == "delete":
            profile_id = values.get("profile_id")
            if not isinstance(profile_id, str) or profile_id not in self._profiles: raise ValueError("Select an AVR profile to delete.")
            self._profiles.pop(profile_id)
            if self._host is None: raise RuntimeError("Sony integration is not initialized.")
            self._host.save_plugin_settings(save_payload(self._profiles))
            self._config = None if not self._profiles else _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **next(iter(self._profiles.values()))["config"]})
            return plugin_ui_result("complete", message="Sony AVR profile deleted.")
        if action_id != "save": raise ValueError(f"Unknown Sony integration action {action_id!r}.")
        profile_id = values.get("profile_id") if isinstance(values.get("profile_id"), str) else ""
        profile_id = profile_id or new_profile_id()
        name = str(values.get("name", "")).strip()
        config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, "host": str(values.get("host", "")), "port": _parse_port(str(values.get("port", "")))})
        if not name or config is None: raise ValueError("Enter a profile name, valid host, and TCP port.")
        self._profiles[profile_id] = {"id": profile_id, "name": name, "config": {"host": config.host, "port": config.port}}
        if self._host is None: raise RuntimeError("Sony integration is not initialized.")
        self._host.save_plugin_settings(save_payload(self._profiles))
        self._config = config
        return plugin_ui_result("save", values={"profile_id": profile_id, "name": name, "host": config.host, "port": config.port}, message="Sony AVR profile saved.")

    def validate_route_output_form(self, host: str, port: str, power_on: object = False, startup_input: object = "") -> dict[str, object]:
        config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, "host": host, "port": _parse_port(port), "power_on": power_on, "startup_input": startup_input})
        if config is None:
            raise ValueError("Enter a valid host, TCP port, power option, and Sony input.")
        return {"host": config.host, "port": config.port, "power_on": config.power_on, "startup_input": config.startup_input}

    def get_route_output_ui(self, parameters: Mapping[str, object]) -> dict[str, object]:
        return plugin_ui_document("Configure Sony route", [{"id": "profile_id", "type": "select", "label": "AVR profile", "value": parameters.get("profile_id", ""), "options": profile_options(self._profiles), "required": True}], [{"id": "save", "label": "Save", "kind": "submit", "async": False}], "Select an AVR profile configured under Integrations.")

    def invoke_ui_action(self, action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id != "save":
            raise ValueError(f"Unknown Sony UI action {action_id!r}.")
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
            return False, "Configure a Sony network AVR in Integrations."
        return True, None

    @logged_operation
    def activate_volume_provider(self) -> None:
        return

    @logged_operation
    def deactivate_volume_provider(self) -> None:
        return

    def on_volume_topology_changed(self) -> None:
        return

    def _create_avr_action_output(self, config: Mapping[str, object]) -> "SonyVolumePlugin":
        instance = type(self)()
        instance._config = _valid_config({"schema_version": CONFIG_SCHEMA_VERSION, **config})
        return instance

    def _execute_avr_action(self, action_id: str, values: Mapping[str, object]) -> None:
        if action_id == AVR_INPUT_ACTION:
            result = self._request_locked("setInput", [{"uri": values["input"]}])
        elif action_id == AVR_POWER_ON_ACTION:
            result = self._request_locked("setPowerStatus", [{"status": "on"}])
        elif action_id == AVR_POWER_OFF_ACTION:
            result = self._request_locked("setPowerStatus", [{"status": "off"}])
        elif action_id == AVR_MUTE_ACTION:
            result = self._request_locked("setAudioMute", [{"output": MAIN_ZONE_OUTPUT, "mute": "on"}])
        else:
            raise ValueError("That AVR feature is unavailable.")
        if not isinstance(result, list):
            raise SonyError("The receiver returned an invalid automation response.")
        if action_id == AVR_MUTE_ACTION and self._read_mute_locked() is not True:
            raise SonyError("The receiver did not confirm its main-zone mute state.")

    @logged_operation
    def read_volume(self) -> int:
        with self._lock:
            value, volume_range = self._read_volume_locked()
            return volume_range.to_percent(value)

    @logged_operation
    def write_volume(self, target_volume: int) -> int:
        with self._lock:
            _, volume_range = self._read_volume_locked()
            result = self._request_locked("setAudioVolume", [{"output": MAIN_ZONE_OUTPUT, "volume": _format_volume(volume_range.from_percent(target_volume))}])
            if not isinstance(result, list):
                raise SonyError("The receiver returned an invalid set-volume response.")
            value, confirmed_range = self._read_volume_locked()
            return confirmed_range.to_percent(value)

    @logged_operation
    def write_volume_fast(self, target_volume: int) -> None:
        with self._lock:
            volume_range = self._volume_range
            if volume_range is None:
                raise SonyError("The receiver volume range has not been confirmed.")
            result = self._request_locked(
                "setAudioVolume",
                [{"output": MAIN_ZONE_OUTPUT, "volume": _format_volume(volume_range.from_percent(target_volume))}],
            )
            if not isinstance(result, list):
                raise SonyError("The receiver returned an invalid set-volume response.")

    @logged_operation
    def read_mute(self) -> bool:
        with self._lock:
            return self._read_mute_locked()

    @logged_operation
    def set_mute(self, muted: bool) -> bool:
        if type(muted) is not bool:
            raise ValueError("Mute state must be boolean.")
        with self._lock:
            result = self._request_locked("setAudioMute", [{"output": MAIN_ZONE_OUTPUT, "mute": "on" if muted else "off"}])
            if not isinstance(result, list):
                raise SonyError("The receiver returned an invalid set-mute response.")
            confirmed = self._read_mute_locked()
            if confirmed is not muted:
                raise SonyError("The receiver did not confirm its mute state.")
            return confirmed

    @logged_operation
    def toggle_mute(self) -> bool:
        with self._lock:
            muted = self._read_mute_locked()
            target = not muted
            result = self._request_locked("setAudioMute", [{"output": MAIN_ZONE_OUTPUT, "mute": "on" if target else "off"}])
            if not isinstance(result, list):
                raise SonyError("The receiver returned an invalid set-mute response.")
            confirmed = self._read_mute_locked()
            if confirmed != target:
                raise SonyError("The receiver did not confirm its main-zone mute state.")
            return confirmed

    def shutdown(self, timeout: float) -> bool:
        return True

    def _read_volume_locked(self) -> tuple[Decimal, VolumeRange]:
        result = self._request_locked("getVolumeInformation", [])
        if not isinstance(result, list):
            raise SonyError("The receiver returned an invalid volume-information response.")
        for item in result:
            if not isinstance(item, dict) or item.get("output") != MAIN_ZONE_OUTPUT:
                continue
            volume_range = VolumeRange(
                _decimal(item.get("minVolume"), "minimum volume"),
                _decimal(item.get("maxVolume"), "maximum volume"),
            )
            self._volume_range = volume_range
            return _decimal(item.get("volume"), "volume"), volume_range
        raise SonyError("The receiver did not return main-zone volume information.")

    def _read_mute_locked(self) -> bool:
        result = self._request_locked("getVolumeInformation", [])
        if not isinstance(result, list):
            raise SonyError("The receiver returned an invalid volume-information response.")
        for item in result:
            if not isinstance(item, dict) or item.get("output") != MAIN_ZONE_OUTPUT:
                continue
            muted = item.get("mute")
            if not isinstance(muted, str) or muted not in {"on", "off"}:
                raise SonyError("The receiver returned an invalid main-zone mute state.")
            return muted == "on"
        raise SonyError("The receiver did not return main-zone mute information.")

    def _request_locked(self, method: str, params: list[object], *, path: str = "/sony/audio") -> object:
        config = self._config
        if config is None:
            raise SonyError("Configure a Sony network AVR in Integrations.")
        request_id = self._next_request_id
        self._next_request_id += 1
        body = json.dumps({"method": method, "params": params, "id": request_id, "version": "1.0"}, separators=(",", ":")).encode("ascii")
        connection: http.client.HTTPConnection | None = None
        try:
            connection = http.client.HTTPConnection(config.host, config.port, timeout=CONNECT_TIMEOUT_SECONDS)
            connection.request("POST", path, body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
            response = connection.getresponse()
            if response.status != 200:
                raise SonyError(f"The receiver returned HTTP status {response.status}.")
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise SonyError("The receiver response was too large.")
            try:
                envelope = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SonyError("The receiver returned invalid JSON.") from exc
            if not isinstance(envelope, dict) or envelope.get("id") != request_id or "error" in envelope or "result" not in envelope:
                raise SonyError("The receiver returned an invalid JSON-RPC response.")
            return envelope["result"]
        except (OSError, http.client.HTTPException) as exc:
            raise SonyError(f"Could not communicate with the configured Sony receiver: {exc}") from exc
        finally:
            if connection is not None:
                connection.close()

    def _require_host(self) -> PluginHostContext:
        if self._host is None:
            raise RuntimeError("Sony volume plugin is not initialized.")
        return self._host


def _parse_port(value: str) -> object:
    try:
        return int(value.strip(), 10)
    except (AttributeError, ValueError):
        return None


def create_plugin() -> SonyVolumePlugin:
    return SonyVolumePlugin()
