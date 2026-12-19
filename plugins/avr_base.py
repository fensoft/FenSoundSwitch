from __future__ import annotations

from diagnostics import logged_operation

from abc import ABC, abstractmethod
from typing import Mapping

from plugin_api import SlotAction, plugin_ui_result
from plugins.avr_profiles import AVR_INPUT_ACTION, normalize_slot_parameters, slot_actions, slot_summary, slot_ui


class AvrFeaturePlugin(ABC):
    """Shared, capability-based automation contract for receiver plugins.

    Actions use a dedicated output instance so a profile selection never changes
    the configuration or cached connection used by another route or action.
    Protocol hooks run under that instance's lock, on the signal worker.

    Implementations own a `_profiles` mapping of profile IDs to name/config
    records and an instance `_lock` context manager. Constructors must be inert;
    connection work belongs only in the locked protocol hooks.
    """

    _profiles: dict[str, dict[str, object]]
    supports_avr_input_name_refresh = False

    def avr_input_options_for_profile(self, profile_id: object) -> tuple[tuple[str, str], ...]:
        return self.avr_input_options

    def refresh_avr_input_names(self) -> None:
        """Optionally schedule background, read-only receiver label discovery."""

    def avr_current_input_for_profile(self, profile_id: object) -> str | None:
        """Last observed active input, for picker decoration only."""
        return None

    def avr_input_names_loading(self) -> bool:
        return False

    @abstractmethod
    def is_volume_provider_available(self) -> tuple[bool, str | None]:
        """Validate local configuration without performing receiver I/O."""

    @abstractmethod
    def shutdown(self, timeout: float) -> bool:
        """Close instance-owned transport resources without receiver writes."""

    @property
    @abstractmethod
    def avr_features(self) -> frozenset[str]:
        """Supported automation action IDs, explicitly declared by the brand."""

    @property
    @abstractmethod
    def avr_input_options(self) -> tuple[tuple[str, str], ...]:
        """Brand-specific input labels and protocol values."""

    @abstractmethod
    def _create_avr_action_output(self, config: Mapping[str, object]) -> AvrFeaturePlugin:
        """Create an independent receiver from a config snapshot, without fallback."""

    @abstractmethod
    def _execute_avr_action(self, action_id: str, values: Mapping[str, object]) -> None:
        """Execute a validated feature using this instance's configured receiver."""

    def get_slot_actions(self) -> list[SlotAction]:
        return [action for action in slot_actions() if action.action_id in self.avr_features]

    def _require_feature(self, action_id: str) -> None:
        if action_id not in self.avr_features:
            raise ValueError("That AVR feature is unavailable.")

    def normalize_avr_parameters(self, action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        self._require_feature(action_id)
        return normalize_slot_parameters(action_id, values, self._profiles, {value for _, value in self.avr_input_options if value})

    def get_slot_ui(self, action_id: str, parameters: Mapping[str, object]) -> dict[str, object]:
        self._require_feature(action_id)
        return slot_ui(action_id, parameters, self._profiles,
                       [{"label": label, "value": value} for label, value in self.avr_input_options if value])

    def invoke_slot_ui_action(self, action_id: str, ui_action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if ui_action_id != "save":
            raise ValueError("Unknown AVR action configuration action.")
        return plugin_ui_result("save", values=self.normalize_avr_parameters(action_id, values))

    def slot_summary(self, action_id: str, parameters: Mapping[str, object]) -> str:
        self._require_feature(action_id)
        if action_id == AVR_INPUT_ACTION:
            profile_id = parameters.get("profile_id")
            profile = self._profiles.get(profile_id) if isinstance(profile_id, str) else None
            if profile is not None:
                label = next((label for label, value in self.avr_input_options_for_profile(profile_id)
                              if value and value == parameters.get("input")), parameters.get("input", "Not configured"))
                return f"{profile['name']} / {label}"
        return slot_summary(action_id, parameters, self._profiles)

    @logged_operation
    def run_slot(self, action_id: str, parameters: Mapping[str, object]) -> None:
        values = self.normalize_avr_parameters(action_id, parameters)
        profile = self._profiles.get(values["profile_id"])
        if profile is None or not isinstance(profile.get("config"), dict):
            raise ValueError("Select a configured AVR profile.")
        instance = self._create_avr_action_output(dict(profile["config"]))
        try:
            available, reason = instance.is_volume_provider_available()
            if not available:
                raise ValueError(reason or "That AVR profile is unavailable.")
            with instance._lock:
                instance._execute_avr_action(action_id, values)
        finally:
            instance.shutdown(0.0)
