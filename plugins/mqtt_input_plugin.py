from __future__ import annotations

from diagnostics import logged_operation

import json
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from plugin_api import PLUGIN_API_VERSION, PluginHostContext, SlotAction, plugin_ui_document, plugin_ui_result
from route_audio_level import AudioLevelSampler, validate_source


DEFAULT_PORT = 1883
DEFAULT_DISCOVERY_PREFIX = "homeassistant"
DEFAULT_TOPIC_PREFIX = "fensoundswitch"
MAX_PROFILES = 32
MQTT_SLOT_ACTION_ID = "publish"
MQTT_OPERATION_TIMEOUT = 5.0
MAX_PUBLISH_PAYLOAD = 65536
_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
_TOPIC_PART = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PROFILE_FIELDS = (
    "profile_id",
    "name",
    "host",
    "port",
    "username",
    "password",
    "discovery_prefix",
    "topic_prefix",
)


def _text(value: object, label: str, *, required: bool = True, maximum: int = 255) -> str:
    if not isinstance(value, str):
        raise ValueError(f"MQTT {label} must be text.")
    result = value.strip()
    if required and not result:
        raise ValueError(f"MQTT {label} is required.")
    if len(result) > maximum:
        raise ValueError(f"MQTT {label} is too long.")
    return result


def _topic(value: object, label: str) -> str:
    result = _text(value, label).strip("/")
    if not result or "\0" in result or "+" in result or "#" in result or any(not part for part in result.split("/")):
        raise ValueError(f"MQTT {label} must be a concrete topic path.")
    return result


def _integer(value: object, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, str):
        try:
            value = int(value)
        except ValueError as exc:
            raise ValueError(f"MQTT {label} must be from {minimum} to {maximum}.") from exc
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"MQTT {label} must be from {minimum} to {maximum}.")
    return value


def _boolean(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"MQTT {label} must be true or false.")
    return value


def _publish_parameters(parameters: Mapping[str, object]) -> dict[str, object]:
    allowed = {"profile_id", "mode", "topic", "payload", "qos", "retain"}
    if set(parameters) != allowed:
        raise ValueError("MQTT publish settings are invalid.")
    profile_id = parameters.get("profile_id")
    if not isinstance(profile_id, str) or _ID_PATTERN.fullmatch(profile_id) is None:
        raise ValueError("MQTT profile ID is invalid.")
    mode = parameters.get("mode")
    if mode not in {"raw", "home-assistant"}:
        raise ValueError("MQTT publish mode is invalid.")
    topic = _topic(parameters.get("topic"), "publish topic")
    payload = parameters.get("payload")
    if not isinstance(payload, str) or len(payload.encode("utf-8")) > MAX_PUBLISH_PAYLOAD:
        raise ValueError("MQTT publish payload must be text up to 65536 UTF-8 bytes.")
    if mode == "home-assistant":
        try:
            decoded = json.loads(payload)
        except (TypeError, ValueError) as exc:
            raise ValueError("MQTT Home Assistant payload must be valid JSON.") from exc
        if not isinstance(decoded, dict):
            raise ValueError("MQTT Home Assistant payload must be a JSON object.")
        try:
            payload = json.dumps(decoded, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("MQTT Home Assistant payload contains an invalid JSON value.") from exc
    return {
        "profile_id": profile_id,
        "mode": mode,
        "topic": topic,
        "payload": payload,
        "qos": _integer(parameters.get("qos"), "publish QoS", 0, 2),
        "retain": _boolean(parameters.get("retain"), "publish retain setting"),
    }


def _ha_metadata(parameters: Mapping[str, object]) -> tuple[str, str]:
    name = _text(parameters.get("ha_name"), "Home Assistant name", maximum=80)
    ha_id = _text(parameters.get("ha_id"), "Home Assistant ID", maximum=64)
    if _TOPIC_PART.fullmatch(ha_id) is None:
        raise ValueError("MQTT Home Assistant ID may contain only letters, numbers, underscores, and hyphens.")
    return name, ha_id


def _normalize_profile(values: Mapping[str, object], *, profile_id: str | None = None) -> dict[str, object]:
    if set(values) - set(_PROFILE_FIELDS):
        raise ValueError("MQTT profile has unknown settings.")
    selected_id = profile_id if profile_id is not None else values.get("profile_id")
    if not isinstance(selected_id, str) or _ID_PATTERN.fullmatch(selected_id) is None:
        raise ValueError("MQTT profile ID must match [a-z][a-z0-9-]{0,63}.")
    return {
        "profile_id": selected_id,
        "name": _text(values.get("name"), "profile name", maximum=80),
        "host": _text(values.get("host"), "broker host"),
        "port": _integer(values.get("port", DEFAULT_PORT), "broker port", 1, 65535),
        "username": _text(values.get("username", ""), "username", required=False),
        "password": _text(values.get("password", ""), "password", required=False),
        "discovery_prefix": _topic(values.get("discovery_prefix", DEFAULT_DISCOVERY_PREFIX), "discovery prefix"),
        "topic_prefix": _topic(values.get("topic_prefix", DEFAULT_TOPIC_PREFIX), "topic prefix"),
    }


def validate_parameters(parameters: object) -> dict[str, object]:
    if not isinstance(parameters, dict):
        raise ValueError("MQTT input settings must be an object.")
    if 'audio_level_source' in parameters:
        source = validate_source(parameters['audio_level_source'])
        return {**validate_parameters({key: value for key, value in parameters.items() if key != 'audio_level_source'}),
                'audio_level_source': source}
    if "profile_id" in parameters:
        allowed = {"profile_id", "ha_name", "ha_id", "max_value"}
        if set(parameters) - allowed:
            raise ValueError("MQTT input has unknown settings.")
        profile_id = parameters.get("profile_id")
        if not isinstance(profile_id, str) or _ID_PATTERN.fullmatch(profile_id) is None:
            raise ValueError("MQTT profile ID is invalid.")
        ha_name, ha_id = _ha_metadata(parameters)
        return {
            "profile_id": profile_id,
            "ha_name": ha_name,
            "ha_id": ha_id,
            "max_value": _integer(parameters.get("max_value", 100), "maximum volume", 1, 100),
        }

    allowed = {"host", "port", "username", "password", "discovery_prefix", "topic_prefix", "max_value", "button_step"}
    if set(parameters) - allowed:
        raise ValueError("MQTT input has unknown settings.")
    return {
        "host": _text(parameters.get("host"), "broker host"),
        "port": _integer(parameters.get("port", DEFAULT_PORT), "broker port", 1, 65535),
        "username": _text(parameters.get("username", ""), "username", required=False),
        "password": _text(parameters.get("password", ""), "password", required=False),
        "discovery_prefix": _topic(parameters.get("discovery_prefix", DEFAULT_DISCOVERY_PREFIX), "discovery prefix"),
        "topic_prefix": _topic(parameters.get("topic_prefix", DEFAULT_TOPIC_PREFIX), "topic prefix"),
        "max_value": _integer(parameters.get("max_value", 100), "maximum volume", 1, 100),
    }


def _route_token(value: str) -> str:
    token = re.sub(r"[^a-z0-9_-]", "_", value.casefold())
    return token[:64] or "route"


def _shutdown_client(client: Any, timeout: float) -> bool:
    completed = threading.Event()
    failed: list[bool] = []

    def stop() -> None:
        try:
            client.disconnect()
            client.loop_stop()
        except Exception:
            failed.append(True)
        finally:
            completed.set()

    threading.Thread(target=stop, name="mqtt-client-stop", daemon=True).start()
    return completed.wait(max(0.0, timeout)) and not failed


@dataclass
class MqttRouteInput:
    route_id: str
    parameters: dict[str, object]
    client_factory: Callable[..., Any]
    logger: logging.Logger = logging.getLogger(__name__)
    dispatch_volume: Callable[[str, int], None] = lambda _route_id, _volume: None
    dispatch_delta: Callable[[str, int], None] = lambda _route_id, _delta: None
    dispatch_mute: Callable[[str, bool], None] = lambda _route_id, _muted: None
    sync_enabled: bool = False
    supports_mute: bool = False
    peak_reader: Callable[[], float] | None = None

    def __post_init__(self) -> None:
        self._client: Any | None = None
        self._started = False
        self._token = _route_token(self.route_id)
        entity_token = _route_token(str(self.parameters.get("profile_id", self.route_id)))
        ha_id = self.parameters.get("ha_id")
        self._entity_token = f"{entity_token}_{ha_id}" if isinstance(ha_id, str) else self._token
        command_token = ha_id if isinstance(ha_id, str) else self._token
        self._command_topic = f"{self.parameters['topic_prefix']}/{command_token}/command"
        self._base_topic = self._command_topic.rsplit('/', 1)[0]
        self._state_lock = threading.RLock()
        self._volume: int | None = None
        self._muted: bool | None = None
        self._available = False
        self._connected = False
        self._last_logged_state: tuple[object, ...] | None = None
        self._level_sampler: AudioLevelSampler | None = None
        self._level_stopping = False

    def publish_audio_level(self, value: float | None) -> None:
        with self._state_lock:
            if not self.sync_enabled or not self._started or not self._connected or self._client is None:
                return
            if self._level_stopping and value is not None:
                return
            if value is not None:
                self._client.publish(f'{self._base_topic}/audio_level/state', str(int(value + .5)), qos=0, retain=False)
            self._client.publish(f'{self._base_topic}/audio_level/availability', 'online' if value is not None else 'offline', qos=1, retain=True)

    def _publish_level_discovery(self, client: Any, *, remove: bool = False) -> None:
        unique_id = f'fensoundswitch_{self._entity_token}_audio_level'
        topic = f"{self.parameters['discovery_prefix']}/sensor/{unique_id}/config"
        if remove or self.parameters.get('audio_level_source', 'auto') == 'off':
            client.publish(topic, '', qos=1, retain=True)
            return
        payload = {'name': f"{self.parameters.get('ha_name', 'Route')} audio level (10 s peak)",
                   'unique_id': unique_id, 'state_topic': f'{self._base_topic}/audio_level/state',
                   'availability_topic': f'{self._base_topic}/audio_level/availability',
                   'unit_of_measurement': '%', 'state_class': 'measurement', 'expire_after': 3,
                   'icon': 'mdi:waveform', 'device': {'identifiers': [f'fensoundswitch_{self._entity_token}']}}
        client.publish(topic, json.dumps(payload, separators=(',', ':')), qos=1, retain=True)

    def publish_state(self, *, volume: int | None = None, muted: bool | None = None, available: bool) -> None:
        """Publish confirmed state only; unknown mute has its own availability."""
        with self._state_lock:
            self._available = available
            if not available:
                self._volume = None
                self._muted = None
            else:
                if type(volume) is int and 0 <= volume <= 100:
                    self._volume = volume
                if type(muted) is bool:
                    self._muted = muted
            client = self._client
            state = (self._available, self._volume, self._muted, self._connected)
            if self.sync_enabled and state != self._last_logged_state:
                self.logger.info('MQTT state update: route=%s available=%s volume=%s muted=%s connected=%s.',
                                 self.route_id, *state)
                self._last_logged_state = state
            if not self.sync_enabled or not self._started or not self._connected or client is None:
                return
            if self._volume is not None:
                client.publish(f'{self._base_topic}/volume/state', str(self._volume), qos=1, retain=True)
            if self.supports_mute:
                if self._muted is not None:
                    client.publish(f'{self._base_topic}/mute/state', 'ON' if self._muted else 'OFF', qos=1, retain=True)
                client.publish(f'{self._base_topic}/mute/availability', 'online' if available and self._muted is not None else 'offline', qos=1, retain=True)
            client.publish(f'{self._base_topic}/availability', 'online' if available and self._volume is not None else 'offline', qos=1, retain=True)

    def start(self) -> None:
        if self._started:
            return
        self._level_stopping = False
        client = self.client_factory(client_id=f"fensoundswitch-{self._token}")
        username = str(self.parameters["username"])
        if username:
            client.username_pw_set(username, str(self.parameters["password"]))
        client.on_connect = self._on_connect
        client.on_connect_fail = self._on_connect_fail
        client.on_message = self._on_message
        if self.sync_enabled:
            client.will_set(f'{self._base_topic}/availability', 'offline', qos=1, retain=True)
            client.on_disconnect = self._on_disconnect
        self._client = client
        self._started = True
        self.logger.info('MQTT connection starting: route=%s port=%s authentication=%s sync=%s mute=%s maximum=%s.',
                         self.route_id, self.parameters['port'], bool(username), self.sync_enabled, self.supports_mute, self.parameters['max_value'])
        try:
            client.connect_async(str(self.parameters["host"]), int(self.parameters["port"]), keepalive=30)
            client.loop_start()
            if self.sync_enabled and callable(self.peak_reader) and self.parameters.get('audio_level_source', 'auto') != 'off':
                self._level_sampler = AudioLevelSampler(self.peak_reader, self.publish_audio_level)
                self._level_sampler.start()
        except Exception as exc:
            self.logger.error('MQTT connection startup failed: route=%s error=%s.', self.route_id, type(exc).__name__)
            self._client = None
            self._started = False
            raise

    def _on_connect(self, client: Any, _userdata: Any, _flags: Any, result_code: int, *_args: Any) -> None:
        if not self._started or client is not self._client:
            return
        if result_code != 0:
            self.logger.warning("MQTT route input connection refused: route=%s result=%s.", self.route_id, result_code)
            return
        client.subscribe(self._command_topic, qos=1)
        self._connected = True
        self.logger.info('MQTT connected: route=%s; subscribing to volume commands.', self.route_id)
        if "ha_id" not in self.parameters:
            self._clear_button_discovery(client)
        self._publish_volume_discovery(client)
        if self.sync_enabled:
            client.subscribe(f'{self._base_topic}/volume_delta/set', qos=1)
            if self.supports_mute:
                client.subscribe(f'{self._base_topic}/mute/set', qos=1)
            self._publish_sync_discovery(client)
            self.logger.info('MQTT subscriptions requested: route=%s volume=True delta=True mute=%s.', self.route_id, self.supports_mute)
            self.publish_state(available=self._available)
            self._publish_level_discovery(client)
            # A reconnect must wait for a fresh measurement, never replay a cached peak.
            self.publish_audio_level(None)

    def _on_disconnect(self, client: Any, *_args: Any) -> None:
        if client is self._client:
            self._connected = False
            self.logger.warning('MQTT disconnected: route=%s; automatic reconnect remains enabled while running.', self.route_id)

    def _on_connect_fail(self, client: Any, _userdata: Any) -> None:
        if self._started and client is self._client:
            self.logger.warning('MQTT connection attempt failed: route=%s; retrying automatically.', self.route_id)

    def _publish_sync_discovery(self, client: Any, *, remove: bool = False) -> None:
        self.logger.info('MQTT discovery requested: route=%s remove=%s mute=%s.', self.route_id, remove, self.supports_mute)
        for component, suffix in (('button', 'up'), ('button', 'down'), ('switch', 'mute')):
            unique_id = f'fensoundswitch_{self._entity_token}_{suffix}'
            topic = f"{self.parameters['discovery_prefix']}/{component}/{unique_id}/config"
            if remove or (suffix == 'mute' and not self.supports_mute):
                client.publish(topic, '', qos=1, retain=True)
                continue
            payload = {
                'name': f"{self.parameters.get('ha_name', 'Volume')} {suffix}",
                'unique_id': unique_id,
                'command_topic': f"{self._base_topic}/{'mute' if suffix == 'mute' else 'volume_delta'}/set",
                'availability_topic': f'{self._base_topic}/availability',
                'device': {'identifiers': [f'fensoundswitch_{self._entity_token}']},
            }
            if suffix == 'mute':
                payload.update(state_topic=f'{self._base_topic}/mute/state', payload_on='ON', payload_off='OFF',
                    availability=[{'topic': f'{self._base_topic}/availability'}, {'topic': f'{self._base_topic}/mute/availability'}], availability_mode='all')
                payload.pop('availability_topic')
            else:
                payload['payload_press'] = suffix
            client.publish(topic, json.dumps(payload, separators=(',', ':')), qos=1, retain=True)

    def _clear_button_discovery(self, client: Any) -> None:
        prefix = str(self.parameters["discovery_prefix"])
        for action in ("up", "down"):
            for suffix in (action, f"01_{action}" if action == "up" else f"02_{action}"):
                client.publish(f"{prefix}/button/fensoundswitch_{self._token}_{suffix}/config", "", qos=1, retain=True)

    def _publish_volume_discovery(self, client: Any) -> None:
        unique_id = f"fensoundswitch_{self._entity_token}_volume"
        name = str(self.parameters.get("ha_name", "Volume"))
        payload = {
            "name": name,
            "unique_id": unique_id,
            "command_topic": self._command_topic,
            "min": 0,
            "max": self.parameters["max_value"],
            "step": 1,
            "mode": "slider",
            "device": {
                "identifiers": [f"fensoundswitch_{self._entity_token}"],
                "name": name if "ha_name" in self.parameters else f"FenSoundSwitch {self._token}",
                "manufacturer": "FenSoundSwitch",
                "model": "MQTT route input",
            },
        }
        topic = f"{self.parameters['discovery_prefix']}/number/{unique_id}/config"
        if self.sync_enabled:
            payload.update(state_topic=f'{self._base_topic}/volume/state', availability_topic=f'{self._base_topic}/availability')
        client.publish(topic, json.dumps(payload, separators=(",", ":")), qos=1, retain=True)
        self.logger.info('MQTT volume discovery requested: route=%s maximum=%s state_feedback=%s.', self.route_id, self.parameters['max_value'], self.sync_enabled)

    def _on_message(self, client: Any, _userdata: Any, message: Any) -> None:
        if not self._started or client is not self._client:
            self.logger.info('MQTT command ignored: route=%s inactive or replaced client.', self.route_id)
            return
        topic = getattr(message, 'topic', None)
        if self.sync_enabled and getattr(message, 'retain', False):
            self.logger.info('MQTT retained command ignored: route=%s.', self.route_id)
            return
        payload = getattr(message, "payload", b"")
        if not isinstance(payload, (str, bytes)) or len(payload) > 32:
            self.logger.warning('MQTT command ignored: route=%s invalid payload type or length.', self.route_id)
            return
        if isinstance(payload, bytes):
            try:
                payload = payload.decode('utf-8')
            except UnicodeDecodeError:
                self.logger.warning('MQTT command ignored: route=%s invalid UTF-8.', self.route_id)
                return
        if self.sync_enabled and topic == f'{self._base_topic}/volume_delta/set':
            if payload in ('up', 'down'):
                self.logger.info('MQTT command accepted: route=%s delta=%s.', self.route_id, 1 if payload == 'up' else -1)
                self.dispatch_delta(self.route_id, 1 if payload == 'up' else -1)
            else:
                self.logger.warning('MQTT delta command ignored: route=%s invalid direction.', self.route_id)
            return
        if self.sync_enabled and topic == f'{self._base_topic}/mute/set':
            if self.supports_mute and payload in ('ON', 'OFF'):
                self.logger.info('MQTT command accepted: route=%s muted=%s.', self.route_id, payload == 'ON')
                self.dispatch_mute(self.route_id, payload == 'ON')
            else:
                self.logger.warning('MQTT mute command ignored: route=%s supported=%s invalid or unsupported command.', self.route_id, self.supports_mute)
            return
        if topic != self._command_topic:
            self.logger.info('MQTT command ignored: route=%s unexpected topic.', self.route_id)
            return
        try:
            volume = int(str(payload).strip())
        except ValueError:
            volume = -1
        if 0 <= volume <= int(self.parameters["max_value"]):
            self.logger.info('MQTT command accepted: route=%s volume=%d.', self.route_id, volume)
            self.dispatch_volume(self.route_id, volume)
        else:
            self.logger.warning("MQTT route command ignored: route=%s unsupported payload.", self.route_id)

    def shutdown(self, timeout: float) -> bool:
        self.logger.info('MQTT shutdown requested: route=%s budget_seconds=%.2f.', self.route_id, timeout)
        deadline = time.monotonic() + max(0.0, timeout)
        with self._state_lock:
            self._level_stopping = True
            try:
                self.publish_audio_level(None)
            except Exception:
                pass
            sampler, self._level_sampler = self._level_sampler, None
            if sampler is not None:
                sampler.stopped.set()
        if self.sync_enabled:
            try:
                self.publish_state(available=False)
            except Exception:
                pass
        with self._state_lock:
            client, self._client = self._client, None
            self._started = False
        stopped = sampler.stop(min(.2, max(0.0, deadline - time.monotonic()))) if sampler is not None else True
        if client is None:
            return stopped
        if _shutdown_client(client, max(0.0, deadline - time.monotonic())) and stopped:
            self.logger.info('MQTT shutdown completed: route=%s.', self.route_id)
            return True
        self.logger.warning("MQTT route input shutdown did not complete: route=%s.", self.route_id)
        return False

    def remove(self, timeout: float) -> bool:
        self.logger.info('MQTT route removal: route=%s connected=%s discovery_cleanup=best-effort.', self.route_id, self._connected)
        client = self._client
        if client is not None and self._started:
            topic = f"{self.parameters['discovery_prefix']}/number/fensoundswitch_{self._entity_token}_volume/config"
            try:
                if self.sync_enabled:
                    self._publish_sync_discovery(client, remove=True)
                    self._publish_level_discovery(client, remove=True)
                client.publish(topic, "", qos=1, retain=True)
            except Exception:
                pass
        return self.shutdown(timeout)


@dataclass
class MqttSignalTrigger:
    signal_id: str
    parameters: dict[str, object]
    client_factory: Callable[..., Any]
    dispatch: Callable[[str], None]
    logger: logging.Logger = logging.getLogger(__name__)

    def __post_init__(self) -> None:
        self._client: Any | None = None
        self._started = False
        self._signal_token = _route_token(self.signal_id)
        self._profile_token = _route_token(str(self.parameters["profile_id"]))
        self._ha_id = str(self.parameters["ha_id"])
        self._command_topic = f"{self.parameters['topic_prefix']}/automation/{self._ha_id}/command"

    def start(self) -> None:
        if self._started:
            return
        client = self.client_factory(client_id=f"fensoundswitch-signal-{self._signal_token}")
        username = str(self.parameters["username"])
        if username:
            client.username_pw_set(username, str(self.parameters["password"]))
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        self._client = client
        self._started = True
        try:
            client.connect_async(str(self.parameters["host"]), int(self.parameters["port"]), keepalive=30)
            client.loop_start()
        except Exception:
            self._client = None
            self._started = False
            raise

    def _on_connect(self, client: Any, _userdata: Any, _flags: Any, result_code: int, *_args: Any) -> None:
        if not self._started or client is not self._client or result_code != 0:
            return
        client.subscribe(self._command_topic, qos=1)
        unique_id = f"fensoundswitch_{self._profile_token}_{self._ha_id}"
        topic = f"{self.parameters['discovery_prefix']}/button/{unique_id}/config"
        payload = {"name": self.parameters["ha_name"], "unique_id": unique_id, "command_topic": self._command_topic, "payload_press": "PRESS"}
        client.publish(topic, json.dumps(payload, separators=(",", ":")), qos=1, retain=True)

    def _on_message(self, client: Any, _userdata: Any, message: Any) -> None:
        if not self._started or client is not self._client or getattr(message, "topic", None) != self._command_topic:
            return
        payload = getattr(message, "payload", b"")
        if isinstance(payload, bytes):
            try:
                payload = payload.decode("utf-8")
            except UnicodeDecodeError:
                return
        if payload == "PRESS":
            self.dispatch(self.signal_id)

    def shutdown(self, timeout: float) -> bool:
        client, self._client = self._client, None
        self._started = False
        if client is None:
            return True
        if _shutdown_client(client, timeout):
            return True
        self.logger.warning("MQTT signal trigger shutdown did not complete: signal=%s.", self.signal_id)
        return False

    def remove(self, timeout: float) -> bool:
        """Remove retained discovery before permanently replacing this trigger."""
        client = self._client
        if client is not None and self._started:
            unique_id = f"fensoundswitch_{self._profile_token}_{self._ha_id}"
            topic = f"{self.parameters['discovery_prefix']}/button/{unique_id}/config"
            try:
                client.publish(topic, "", qos=1, retain=True)
            except Exception:
                pass
        return self.shutdown(timeout)


class MqttInputPlugin:
    plugin_id = "mqtt-input"
    name = "MQTT input"
    description = "Receives MQTT volume commands and Home Assistant automation button presses through reusable broker profiles."
    input_id = "mqtt"
    input_name = "MQTT / Home Assistant"

    def __init__(self) -> None:
        self._host: PluginHostContext | None = None
        self._profiles: list[dict[str, object]] = []

    def initialize(self, host: PluginHostContext) -> None:
        settings = host.load_plugin_settings()
        profiles = settings.get("profiles", []) if isinstance(settings, dict) else []
        if not isinstance(profiles, list) or len(profiles) > MAX_PROFILES:
            raise ValueError("MQTT profiles settings are invalid.")
        normalized: list[dict[str, object]] = []
        seen: set[str] = set()
        seen_names: set[str] = set()
        for profile in profiles:
            if not isinstance(profile, dict):
                raise ValueError("MQTT profile must be an object.")
            value = _normalize_profile(profile)
            profile_id = str(value["profile_id"])
            if profile_id in seen:
                raise ValueError("MQTT profile IDs must be unique.")
            profile_name = str(value["name"]).casefold()
            if profile_name in seen_names:
                raise ValueError("MQTT profile names must be unique.")
            seen.add(profile_id)
            seen_names.add(profile_name)
            normalized.append(value)
        self._host = host
        self._profiles = normalized

    def _require_host(self) -> PluginHostContext:
        if self._host is None:
            raise RuntimeError("MQTT input plugin has not been initialized.")
        return self._host

    def _save_profiles(self) -> None:
        self._require_host().save_plugin_settings({"schema_version": 1, "profiles": [dict(profile) for profile in self._profiles]})

    def _profile(self, profile_id: object) -> dict[str, object]:
        if not isinstance(profile_id, str) or _ID_PATTERN.fullmatch(profile_id) is None:
            raise ValueError("MQTT profile ID is invalid.")
        profile = next((item for item in self._profiles if item["profile_id"] == profile_id), None)
        if profile is None:
            raise ValueError("The selected MQTT profile does not exist.")
        return profile

    def list_mqtt_profiles(self) -> tuple[dict[str, object], ...]:
        return tuple(dict(profile) for profile in self._profiles)

    def mqtt_profile_options(self) -> tuple[dict[str, str], ...]:
        return tuple({"label": str(profile["name"]), "value": str(profile["profile_id"])} for profile in self._profiles)

    def get_mqtt_profile_ui(self, profile_id: str | None) -> dict[str, object]:
        profile = self._profile(profile_id) if profile_id is not None else {
            "name": "", "host": "", "port": DEFAULT_PORT, "username": "", "password": "",
            "discovery_prefix": DEFAULT_DISCOVERY_PREFIX, "topic_prefix": DEFAULT_TOPIC_PREFIX,
        }
        editing = profile_id is not None
        fields = [
            {"id": "name", "type": "text", "label": "Profile name", "value": profile["name"], "required": True},
            {"id": "host", "type": "text", "label": "Broker host", "value": profile["host"], "required": True},
            {"id": "port", "type": "integer", "label": "Broker port", "value": profile["port"], "minimum": 1, "maximum": 65535},
            {"id": "username", "type": "text", "label": "Username", "value": profile["username"]},
            {"id": "password", "type": "password", "label": "Password", "value": "" if editing else profile["password"], "write_only": editing},
            {"id": "discovery_prefix", "type": "text", "label": "Discovery prefix", "value": profile["discovery_prefix"], "required": True},
            {"id": "topic_prefix", "type": "text", "label": "Topic prefix", "value": profile["topic_prefix"], "required": True},
        ]
        if editing:
            fields.insert(5, {"id": "clear_password", "type": "boolean", "label": "Clear saved password", "value": False})
        return plugin_ui_document("Edit MQTT profile" if editing else "Add MQTT profile", fields, [{"id": "save", "label": "Save", "kind": "submit", "async": False}])

    def invoke_mqtt_profile_ui(self, profile_id: str | None, action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id != "save":
            raise ValueError(f"Unknown MQTT profile UI action {action_id!r}.")
        if profile_id is None and len(self._profiles) >= MAX_PROFILES:
            raise ValueError(f"MQTT supports at most {MAX_PROFILES} profiles.")
        existing = self._profile(profile_id) if profile_id is not None else None
        raw = dict(values)
        clear_password = raw.pop("clear_password", False)
        if not isinstance(clear_password, bool):
            raise ValueError("MQTT clear-password setting must be true or false.")
        if clear_password:
            raw["password"] = ""
        elif existing is not None and not str(raw.get("password", "")).strip():
            raw["password"] = existing["password"]
        selected_id = profile_id or f"p-{uuid.uuid4().hex}"
        raw["profile_id"] = selected_id
        normalized = _normalize_profile(raw, profile_id=selected_id)
        if any(item is not existing and str(item["name"]).casefold() == str(normalized["name"]).casefold() for item in self._profiles):
            raise ValueError("MQTT profile names must be unique.")
        updated = list(self._profiles)
        if existing is None:
            if any(item["profile_id"] == selected_id for item in updated):
                raise ValueError("MQTT profile IDs must be unique.")
            updated.append(normalized)
        else:
            updated[updated.index(existing)] = normalized
        previous, self._profiles = self._profiles, updated
        try:
            self._save_profiles()
        except Exception:
            self._profiles = previous
            raise
        return plugin_ui_result("save", values=normalized)

    def remove_mqtt_profile(self, profile_id: str) -> bool:
        profile = next((item for item in self._profiles if item["profile_id"] == profile_id), None)
        if profile is None:
            return False
        previous = self._profiles
        self._profiles = [item for item in self._profiles if item is not profile]
        try:
            self._save_profiles()
        except Exception:
            self._profiles = previous
            raise
        return True

    def create_input(self, parameters: object) -> object:
        return validate_parameters(parameters)

    def _runtime_route_parameters(self, parameters: object) -> dict[str, object]:
        values = validate_parameters(parameters)
        if "profile_id" not in values:
            return values
        profile = self._profile(values["profile_id"])
        return {**profile, **values}

    @staticmethod
    def _mqtt_client_factory() -> Callable[..., Any]:
        try:
            import paho.mqtt.client as mqtt
        except ImportError as exc:
            raise ValueError("MQTT support is not installed.") from exc
        return mqtt.Client

    def create_route_input(self, route_id: str, parameters: object) -> MqttRouteInput:
        if not isinstance(route_id, str) or not route_id:
            raise ValueError("MQTT route ID is invalid.")
        host = self._require_host()
        return MqttRouteInput(route_id, self._runtime_route_parameters(parameters), self._mqtt_client_factory(), host.logger, host.dispatch_route_volume)

    def create_signal_trigger(self, signal_id: str, parameters: object, dispatch: Callable[[str], None]) -> MqttSignalTrigger:
        if not isinstance(signal_id, str) or not signal_id or not callable(dispatch):
            raise ValueError("MQTT signal trigger is invalid.")
        if not isinstance(parameters, dict) or set(parameters) != {"profile_id", "ha_name", "ha_id"}:
            raise ValueError("MQTT signal trigger settings are invalid.")
        profile = self._profile(parameters.get("profile_id"))
        ha_name, ha_id = _ha_metadata(parameters)
        runtime = {**profile, "ha_name": ha_name, "ha_id": ha_id}
        return MqttSignalTrigger(signal_id, runtime, self._mqtt_client_factory(), dispatch, self._require_host().logger)

    def get_slot_actions(self) -> list[SlotAction]:
        return [SlotAction(
            MQTT_SLOT_ACTION_ID,
            "Publish MQTT message",
            "Publishes one bounded message through an existing MQTT profile.",
        )]

    def get_slot_ui(self, action_id: str, parameters: Mapping[str, object]) -> dict[str, object]:
        if action_id != MQTT_SLOT_ACTION_ID:
            raise ValueError(f"Unknown MQTT signal action {action_id!r}.")
        fields = [
            {"id": "profile_id", "type": "choice", "label": "MQTT profile", "value": parameters.get("profile_id", ""), "options": list(self.mqtt_profile_options()), "required": True},
            {"id": "mode", "type": "choice", "label": "Message format", "value": parameters.get("mode", "raw"), "options": [{"label": "Raw MQTT", "value": "raw"}, {"label": "Home Assistant JSON", "value": "home-assistant"}], "required": True},
            {"id": "topic", "type": "text", "label": "Topic", "value": parameters.get("topic", ""), "required": True},
            {"id": "payload", "type": "text", "label": "Payload", "value": parameters.get("payload", ""), "description": "Home Assistant mode requires a JSON object."},
            {"id": "qos", "type": "integer", "label": "QoS", "value": parameters.get("qos", 1), "minimum": 0, "maximum": 2},
            {"id": "retain", "type": "boolean", "label": "Retain message", "value": parameters.get("retain", False)},
        ]
        return plugin_ui_document("Configure MQTT publish", fields, [{"id": "save", "label": "Save", "kind": "submit", "async": False}], "Uses a saved broker profile. Passwords are never included in signal parameters or summaries.")

    def invoke_slot_ui_action(self, action_id: str, ui_action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id != MQTT_SLOT_ACTION_ID or ui_action_id != "save":
            raise ValueError("Unknown MQTT publish step configuration action.")
        normalized = _publish_parameters(values)
        self._profile(normalized["profile_id"])
        return plugin_ui_result("save", values=normalized, message="MQTT publish step configured.")

    def slot_summary(self, action_id: str, parameters: Mapping[str, object]) -> str:
        if action_id != MQTT_SLOT_ACTION_ID:
            return ""
        try:
            values = _publish_parameters(parameters)
            profile = self._profile(values["profile_id"])
        except ValueError:
            return "Not configured"
        return f"{profile['name']} / {values['topic']}"

    @logged_operation
    def run_slot(self, action_id: str, parameters: Mapping[str, object]) -> None:
        if action_id != MQTT_SLOT_ACTION_ID:
            raise ValueError(f"Unknown MQTT signal action {action_id!r}.")
        values = _publish_parameters(parameters)
        profile = self._profile(values["profile_id"])
        client = self._mqtt_client_factory()(client_id=f"fensoundswitch-publish-{uuid.uuid4().hex}")
        username = str(profile["username"])
        if username:
            client.username_pw_set(username, str(profile["password"]))
        connected = threading.Event()
        connection_result: list[int] = []

        def on_connect(_client: Any, _userdata: Any, _flags: Any, reason_code: Any, *_args: Any) -> None:
            try:
                connection_result.append(int(getattr(reason_code, "value", reason_code)))
            except (TypeError, ValueError):
                connection_result.append(-1)
            connected.set()

        client.on_connect = on_connect
        try:
            client.connect_async(str(profile["host"]), int(profile["port"]), keepalive=10)
            client.loop_start()
            if not connected.wait(MQTT_OPERATION_TIMEOUT):
                raise TimeoutError("MQTT broker connection timed out.")
            if connection_result != [0]:
                result = connection_result[0] if connection_result else -1
                raise RuntimeError(f"MQTT broker connection failed with result {result}.")
            published = client.publish(str(values["topic"]), str(values["payload"]), qos=int(values["qos"]), retain=bool(values["retain"]))
            completed = published.wait_for_publish(timeout=MQTT_OPERATION_TIMEOUT)
            result_code = getattr(published, "rc", 0)
            if result_code != 0:
                raise RuntimeError(f"MQTT publish failed with result {result_code}.")
            if completed is False or not bool(published.is_published()):
                raise TimeoutError("MQTT publish was not acknowledged before the timeout.")
        finally:
            _shutdown_client(client, MQTT_OPERATION_TIMEOUT)

    def route_input_summary(self, parameters: dict[str, object]) -> str:
        try:
            values = validate_parameters(parameters)
            if "profile_id" in values:
                profile = self._profile(values["profile_id"])
                return f"Profile: {profile['name']}; Home Assistant: {values['ha_name']}; slider max: {values['max_value']}."
        except ValueError:
            return "Choose an MQTT profile and Home Assistant identity."
        return f"Broker: {values['host']}:{values['port']}; Home Assistant discovery: {values['discovery_prefix']}; slider max: {values['max_value']}."

    def get_route_input_ui(self, parameters: Mapping[str, object]) -> dict[str, object]:
        fields = [
            {"id": "profile_id", "type": "choice", "label": "MQTT profile", "value": parameters.get("profile_id", ""), "options": list(self.mqtt_profile_options()), "required": True},
            {"id": "ha_name", "type": "text", "label": "Home Assistant name", "value": parameters.get("ha_name", ""), "required": True},
            {"id": "ha_id", "type": "text", "label": "Home Assistant ID", "value": parameters.get("ha_id", ""), "required": True},
            {"id": "max_value", "type": "integer", "label": "Slider maximum", "value": parameters.get("max_value", 100), "minimum": 1, "maximum": 100},
        ]
        return plugin_ui_document("Configure MQTT route", fields, [{"id": "save", "label": "Save", "kind": "submit", "async": False}], "Reuse a broker profile and give this route its own Home Assistant identity.")

    def invoke_ui_action(self, action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id != "save":
            raise ValueError(f"Unknown MQTT UI action {action_id!r}.")
        return plugin_ui_result("save", values=validate_parameters(dict(values)))

    def get_shortcut_actions(self) -> list[object]:
        return []

    def trigger_shortcut(self, action_id: str) -> None:
        raise ValueError("MQTT input does not expose shortcut actions.")

    def shutdown(self, timeout: float) -> bool:
        return True


def create_plugin() -> MqttInputPlugin:
    return MqttInputPlugin()
