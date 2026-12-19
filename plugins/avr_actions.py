from __future__ import annotations

from diagnostics import logged_operation

from collections.abc import Callable, Iterable, Mapping

from plugin_api import SlotAction, plugin_ui_document, plugin_ui_result
from plugins.avr_base import AvrFeaturePlugin
from plugins.avr_profiles import AVR_INPUT_ACTION, slot_actions


class AvrActions:
    """Manager-owned facade; not a discovered plugin or a second profile store."""

    plugin_id = "avr-actions"
    name = "AVR"

    def __init__(self, providers: Callable[[], Iterable[tuple[str, str, AvrFeaturePlugin]]]) -> None:
        self._providers = providers

    def get_slot_actions(self) -> list[SlotAction]:
        features = {feature for _, _, plugin in self._providers() for feature in plugin.avr_features}
        return [action for action in slot_actions() if action.action_id in features]

    def refresh_slot_ui(self, action_id: str, parameters: Mapping[str, object]) -> None:
        if action_id == AVR_INPUT_ACTION:
            for _, _, plugin in self._providers():
                if action_id in plugin.avr_features and plugin.supports_avr_input_name_refresh:
                    plugin.refresh_avr_input_names()

    def _resolve(self, action_id: str, values: Mapping[str, object]) -> tuple[AvrFeaturePlugin, dict[str, object]]:
        receiver = values.get("receiver")
        if not isinstance(receiver, dict) or set(receiver) != {"plugin_id", "profile_id"}:
            raise ValueError("Select a configured AVR profile.")
        plugin_id, profile_id = receiver["plugin_id"], receiver["profile_id"]
        if not isinstance(plugin_id, str) or not isinstance(profile_id, str):
            raise ValueError("Select a configured AVR profile.")
        plugin = next((plugin for identifier, _, plugin in self._providers() if identifier == plugin_id), None)
        if plugin is None:
            raise ValueError("That AVR integration is unavailable.")
        parameters = {"profile_id": profile_id}
        if action_id == AVR_INPUT_ACTION:
            parameters["input"] = values.get("input")
        return plugin, plugin.normalize_avr_parameters(action_id, parameters)

    def get_slot_ui(self, action_id: str, parameters: Mapping[str, object]) -> dict[str, object]:
        if not any(action.action_id == action_id for action in self.get_slot_actions()):
            raise ValueError("That AVR feature is unavailable.")
        receivers = [{"label": "Select a configured AVR profile.", "value": None}]
        inputs = []
        for plugin_id, name, plugin in self._providers():
            if action_id not in plugin.avr_features:
                continue
            for profile_id, profile in plugin._profiles.items():
                receiver = {"plugin_id": plugin_id, "profile_id": profile_id}
                receivers.append({"label": f"{profile['name']} ({name})", "value": receiver})
                if action_id == AVR_INPUT_ACTION:
                    current_input = plugin.avr_current_input_for_profile(profile_id)
                    inputs.append({"label": "Select a valid AVR input.", "value": "", "when": receiver})
                    inputs.extend({"label": label + (" ★" if value == current_input else ""), "value": value, "when": receiver}
                                  for label, value in plugin.avr_input_options_for_profile(profile_id) if value)
        # The renderer compares JSON-encoded option values. Canonicalize key
        # order and keep stale selections empty instead of selecting another AVR.
        selected = next((option["value"] for option in receivers
                         if option["value"] == parameters.get("receiver")), None)
        fields = [{"id": "receiver", "type": "select", "label": "AVR profile",
                   "value": selected, "options": receivers, "required": True}]
        if action_id == AVR_INPUT_ACTION:
            selected_input = next((option["value"] for option in inputs
                                   if option["when"] == selected and option["value"] == parameters.get("input")), "")
            fields.append({"id": "input", "type": "select", "label": "Input", "value": selected_input,
                           "options": inputs, "depends_on": "receiver", "required": True})
        actions = [{"id": "save", "label": "Save", "kind": "submit", "async": False}]
        refreshable = [plugin for _, _, plugin in self._providers()
                       if action_id == AVR_INPUT_ACTION and action_id in plugin.avr_features and plugin.supports_avr_input_name_refresh]
        if refreshable:
            actions.append({"id": "refresh-inputs", "label": "Refresh input names", "kind": "action", "async": False})
        document = plugin_ui_document("Configure AVR action", fields, actions,
                                      "Select an AVR profile configured under Integrations.")
        if any(plugin.avr_input_names_loading() for plugin in refreshable):
            document["state"] = "loading"
        return document

    def invoke_slot_ui_action(self, action_id: str, ui_action_id: str, values: Mapping[str, object]) -> dict[str, object]:
        if action_id == AVR_INPUT_ACTION and ui_action_id == "refresh-inputs":
            self.refresh_slot_ui(action_id, values)
            return plugin_ui_result("update", document=self.get_slot_ui(action_id, values))
        if ui_action_id != "save":
            raise ValueError("Unknown AVR action configuration action.")
        _, parameters = self._resolve(action_id, values)
        normalized = {"receiver": dict(values["receiver"])}
        if action_id == AVR_INPUT_ACTION:
            normalized["input"] = parameters["input"]
        return plugin_ui_result("save", values=normalized)

    def slot_summary(self, action_id: str, parameters: Mapping[str, object]) -> str:
        try:
            plugin, values = self._resolve(action_id, parameters)
        except ValueError:
            return "Not configured"
        return f"{plugin.slot_summary(action_id, values)} ({plugin.name})"

    @logged_operation
    def run_slot(self, action_id: str, parameters: Mapping[str, object]) -> None:
        plugin, values = self._resolve(action_id, parameters)
        plugin.run_slot(action_id, values)
