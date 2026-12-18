from __future__ import annotations

import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from plugins import denon_marantz_volume_plugin as denon
from plugins import onkyo_volume_plugin as onkyo
from plugins import pioneer_elite_volume_plugin as pioneer
from plugins import sony_volume_plugin as sony
from plugins import yamaha_volume_plugin as yamaha
from plugins.avr_base import AvrFeaturePlugin
from plugin_manager import PluginManager, PluginRecord
from plugin_api import ActionHotkeyBinding
from settings import ActionSignal, ActionSlot


BRANDS = (
    (denon, denon.DenonMarantzVolumePlugin),
    (onkyo, onkyo.OnkyoVolumePlugin),
    (pioneer, pioneer.PioneerEliteVolumePlugin),
    (sony, sony.SonyVolumePlugin),
    (yamaha, yamaha.YamahaVolumePlugin),
)


def configured(cls):
    plugin = cls()
    plugin._profiles = {
        "one": {"id": "one", "name": "Living room", "config": {"host": "one.invalid", "port": 1234}},
        "two": {"id": "two", "name": "Bedroom", "config": {"host": "two.invalid", "port": 1234}},
    }
    return plugin


class AvrFeaturesTests(unittest.TestCase):
    def test_base_is_abstract_and_all_brands_declare_features(self):
        with self.assertRaises(TypeError):
            AvrFeaturePlugin()
        for module, cls in BRANDS:
            with self.subTest(brand=cls.__name__):
                plugin = configured(cls)
                self.assertIsInstance(plugin, AvrFeaturePlugin)
                self.assertEqual({a.action_id for a in plugin.get_slot_actions()}, {"set-input", "power-on", "power-off", "mute"})
                self.assertEqual(plugin.avr_features, frozenset({"set-input", "power-on", "power-off", "mute"}))

    def test_each_action_uses_exact_profile_fresh_instance_and_closes_it(self):
        for module, cls in BRANDS:
            with self.subTest(brand=cls.__name__):
                plugin = configured(cls)
                original_config = module.ReceiverConfig("original.invalid")
                plugin._config = original_config
                seen = []
                closed = []
                def execute(instance, action, values):
                    seen.append((instance, instance._config.host, action))
                    self.assertTrue(instance._lock.locked())
                def shutdown(instance, timeout):
                    self.assertFalse(instance._lock.locked())
                    closed.append(instance)
                    return True
                with patch.object(cls, "_execute_avr_action", execute), patch.object(cls, "shutdown", shutdown):
                    plugin.run_slot("power-on", {"profile_id": "one"})
                    plugin.run_slot("power-off", {"profile_id": "two"})
                self.assertEqual([item[1:] for item in seen], [("one.invalid", "power-on"), ("two.invalid", "power-off")])
                self.assertIsNot(seen[0][0], seen[1][0])
                self.assertEqual(closed, [item[0] for item in seen])
                self.assertIs(plugin._config, original_config)

    def test_rejects_invalid_selection_and_feature_before_creating_output(self):
        for module, cls in BRANDS:
            plugin = configured(cls)
            with patch.object(plugin, "_create_avr_action_output") as create:
                for action, parameters in (("mute", {}), ("power-off", {"profile_id": "deleted"}),
                                           ("unknown", {"profile_id": "one"}), ("set-input", {"profile_id": "one", "input": "invalid"})):
                    with self.subTest(brand=cls.__name__, action=action), self.assertRaises(ValueError):
                        plugin.run_slot(action, parameters)
                plugin.avr_features = frozenset({"power-on"})
                with self.assertRaises(ValueError):
                    plugin.run_slot("mute", {"profile_id": "one"})
                create.assert_not_called()

    def test_execution_failure_still_closes_instance(self):
        for module, cls in BRANDS:
            plugin = configured(cls)
            with patch.object(cls, "_execute_avr_action", side_effect=RuntimeError("failed")), patch.object(cls, "shutdown") as close:
                with self.assertRaisesRegex(RuntimeError, "failed"):
                    plugin.run_slot("mute", {"profile_id": "one"})
                close.assert_called_once()

    def test_profile_deleted_after_validation_never_uses_default_receiver(self):
        for module, cls in BRANDS:
            plugin = configured(cls)
            plugin._config = module.ReceiverConfig("wrong.invalid")
            normalize = plugin.normalize_avr_parameters
            def delete_after_validation(action, parameters):
                values = normalize(action, parameters)
                plugin._profiles.pop("two")
                return values
            with patch.object(plugin, "normalize_avr_parameters", delete_after_validation), patch.object(cls, "_execute_avr_action") as execute:
                with self.assertRaises(ValueError):
                    plugin.run_slot("mute", {"profile_id": "two"})
                execute.assert_not_called()

    def test_mute_is_explicit_and_confirmation_is_required(self):
        commands = ((denon.DenonMarantzVolumePlugin, b"MUON\r"),
                    (onkyo.OnkyoVolumePlugin, b"!1AMT01\r"),
                    (pioneer.PioneerEliteVolumePlugin, b"MO\r"))
        for cls, command in commands:
            plugin = configured(cls)
            with self.subTest(brand=cls.__name__), patch.object(cls, "_request_mute_locked", return_value=True) as request:
                plugin.run_slot("mute", {"profile_id": "one"})
                plugin.run_slot("mute", {"profile_id": "one"})
                self.assertEqual([c.args for c in request.call_args_list], [(command,), (command,)])
            with patch.object(cls, "_request_mute_locked", return_value=False), self.assertRaises(RuntimeError):
                plugin.run_slot("mute", {"profile_id": "one"})
        plugin = configured(sony.SonyVolumePlugin)
        with patch.object(sony.SonyVolumePlugin, "_request_locked", return_value=[]) as request, patch.object(sony.SonyVolumePlugin, "_read_mute_locked", return_value=True):
            plugin.run_slot("mute", {"profile_id": "one"})
            request.assert_called_once_with("setAudioMute", [{"output": sony.MAIN_ZONE_OUTPUT, "mute": "on"}])
        with patch.object(sony.SonyVolumePlugin, "_request_locked", return_value=[]), patch.object(sony.SonyVolumePlugin, "_read_mute_locked", return_value=False), self.assertRaises(RuntimeError):
            plugin.run_slot("mute", {"profile_id": "one"})
        plugin = configured(yamaha.YamahaVolumePlugin)
        with patch.object(yamaha.YamahaVolumePlugin, "_send_unconfirmed") as send, patch.object(yamaha.YamahaVolumePlugin, "_request_mute_locked", return_value=True) as read:
            plugin.run_slot("mute", {"profile_id": "one"})
            send.assert_called_once_with(b"@MAIN:MUTE=On\r\n")
            read.assert_called_once_with((b"@MAIN:MUTE=?\r\n",))
        with patch.object(yamaha.YamahaVolumePlugin, "_send_unconfirmed"), patch.object(yamaha.YamahaVolumePlugin, "_request_mute_locked", return_value=False), self.assertRaises(RuntimeError):
            plugin.run_slot("mute", {"profile_id": "one"})


class GroupedAvrTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.notices = []
        self.manager = PluginManager(None, lambda callback: callback(), self.notices.append,
                                     external_directories=[], shortcut_path=root / "shortcuts.json",
                                     plugin_settings_path=root / "plugins", action_plugin_state_path_override=root / "state.json")
        for module, cls in BRANDS:
            plugin = configured(cls)
            record = PluginRecord(key=plugin.plugin_id, source="Test", plugin_id=plugin.plugin_id,
                                  name=plugin.name, plugin=plugin, initialized=True,
                                  slot_actions=tuple(plugin.get_slot_actions()), is_volume_provider=True)
            self.manager._records.append(record)
            self.manager._records_by_id[record.plugin_id] = record

    def test_picker_has_four_actions_once_and_keeps_non_avr_actions(self):
        options = self.manager.signal_action_options()
        self.assertEqual({o["value"] for o in options}, {"avr-actions/" + feature for feature in ("set-input", "power-on", "power-off", "mute")})
        self.assertEqual(len(options), 4)
        from plugin_api import SlotAction
        record = PluginRecord(key="other", source="Test", plugin_id="other", name="Other", initialized=True, slot_actions=(SlotAction("run", "Run"),))
        self.manager._records.append(record)
        self.assertIn("other/run", {o["value"] for o in self.manager.signal_action_options()})

    def test_receiver_choices_are_qualified_and_inputs_depend_on_receiver(self):
        form = self.manager.get_slot_ui("avr-actions", "set-input", {})
        receivers, inputs = form["fields"]
        self.assertEqual(len([o for o in receivers["options"] if o["value"] is not None]), 10)
        self.assertEqual(inputs["depends_on"], "receiver")
        for module, cls in BRANDS:
            receiver = {"plugin_id": cls.plugin_id, "profile_id": "one"}
            self.assertIn(receiver, [o["value"] for o in receivers["options"]])
            self.assertEqual({o["value"] for o in inputs["options"] if o["when"] == receiver and o["value"]}, {value for _, value in module.INPUT_OPTIONS if value})

    def test_editor_missing_receiver_requires_explicit_selection(self):
        parameters = {"receiver": {"plugin_id": onkyo.OnkyoVolumePlugin.plugin_id, "profile_id": "deleted"}}
        receiver = self.manager.get_slot_ui("avr-actions", "mute", parameters)["fields"][0]
        self.assertIsNone(receiver["value"])
        self.assertIsNone(receiver["options"][0]["value"])
        with self.assertRaises(ValueError):
            self.manager.invoke_slot_ui_action("avr-actions", "mute", "save", {"receiver": receiver["value"]})

    def test_editor_canonicalizes_receiver_order_and_does_not_replace_invalid_input(self):
        parameters = {"receiver": {"profile_id": "two", "plugin_id": onkyo.OnkyoVolumePlugin.plugin_id}, "input": "invalid"}
        receiver, inputs = self.manager.get_slot_ui("avr-actions", "set-input", parameters)["fields"]
        option = next(option for option in receiver["options"] if option["value"] == parameters["receiver"])
        self.assertEqual(list(receiver["value"]), list(option["value"]))
        self.assertEqual(inputs["value"], "")
        self.assertEqual(next(option for option in inputs["options"] if option["when"] == receiver["value"])["value"], "")

    def test_capability_filter_and_deleted_profile_fail_closed(self):
        for record in self.manager.records:
            record.plugin.avr_features = frozenset({"power-on"})
        self.assertEqual([o["value"] for o in self.manager.signal_action_options()], ["avr-actions/power-on"])
        receiver = {"plugin_id": denon.DenonMarantzVolumePlugin.plugin_id, "profile_id": "one"}
        with self.assertRaises(ValueError):
            self.manager.invoke_slot_ui_action("avr-actions", "mute", "save", {"receiver": receiver})
        self.manager._records_by_id[receiver["plugin_id"]].plugin._profiles.clear()
        with self.assertRaises(ValueError):
            self.manager.invoke_slot_ui_action("avr-actions", "power-on", "save", {"receiver": receiver})

    def test_save_and_dispatch_select_exact_brand_profile(self):
        receiver = {"plugin_id": onkyo.OnkyoVolumePlugin.plugin_id, "profile_id": "one"}
        result = self.manager.invoke_slot_ui_action("avr-actions", "mute", "save", {"receiver": receiver})
        self.assertEqual(result["values"], {"receiver": receiver})
        signal = ActionSignal("test", "Test", ActionHotkeyBinding(None), "Test",
                              (ActionSlot("avr-actions", "mute", result["values"]),))
        with patch.object(onkyo.OnkyoVolumePlugin, "_request_mute_locked", return_value=True) as request:
            self.manager._run_action_signal(signal, "test")
        request.assert_called_once_with(b"!1AMT01\r")
        self.assertEqual(self.notices, [])
        self.assertIn("Living room", self.manager.slot_summary("avr-actions", "mute", result["values"]))

    def test_legacy_slots_project_for_editor_without_changing_original_and_still_run(self):
        original = ActionSlot(denon.DenonMarantzVolumePlugin.plugin_id, "power-on", {"profile_id": "two"})
        projected = self.manager.present_action_slot(original)
        self.assertEqual(projected.plugin_id, "avr-actions")
        self.assertEqual(projected.parameters, {"receiver": {"plugin_id": original.plugin_id, "profile_id": "two"}})
        self.assertEqual(original.parameters, {"profile_id": "two"})
        with patch.object(denon.DenonMarantzVolumePlugin, "_send_unconfirmed_locked") as send:
            self.manager._run_action_signal(ActionSignal("test", "Test", ActionHotkeyBinding(None), "Test", (original,)), "test")
        send.assert_called_once_with(b"PWON\r")
        self.assertEqual(self.notices, [])

    def test_grouped_save_revalidates_parameters_without_opening_editor(self):
        with patch.object(self.manager, "_save_action_signals", return_value=True) as save:
            self.assertFalse(self.manager.save_action_signal(None, "Test", None, True, None,
                             [{"kind": "action", "target": "avr-actions/mute", "parameters": {}}]))
            save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
