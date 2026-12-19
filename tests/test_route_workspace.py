import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import settings
from plugin_manager import PluginManager


class RouteWorkspaceSettingsTests(unittest.TestCase):
    def test_migrates_embedded_source_and_keeps_it_without_mqtt(self):
        source = {'endpoint_id': 'fixture-hdmi', 'display_name': 'HDMI'}
        raw = {'route_id': 'route-room', 'name': 'Room', 'input': {'plugin_id': '', 'parameters': {}},
               'output': {'plugin_id': 'test-output', 'parameters': {}},
               'mqtt_sync': {'host': 'fixture.invalid', 'audio_level_source': source}}
        with tempfile.TemporaryDirectory() as directory, patch.object(settings, 'SETTINGS_PATH', Path(directory)/'settings.json'):
            settings.SETTINGS_PATH.write_text(json.dumps({'schema_version': 13, 'volume_routes': [raw]}))
            before = settings.SETTINGS_PATH.read_bytes()
            route, = settings.load_input_routes()
            self.assertEqual(route.audio_level_source, source)
            self.assertEqual(settings.SETTINGS_PATH.read_bytes(), before)
            from dataclasses import replace
            settings.save_input_routes((replace(route, mqtt_sync=None),))
            saved, = settings.load_input_routes()
            self.assertEqual(saved.audio_level_source, source)
            self.assertIsNone(saved.mqtt_sync)
            self.assertEqual(json.loads(settings.SETTINGS_PATH.read_text())['schema_version'], 14)

    def test_legacy_defaults_and_invalid_source(self):
        raw = {'route_id': 'route-room', 'name': 'Room', 'input': {'plugin_id': '', 'parameters': {}},
               'output': {'plugin_id': 'test-output', 'parameters': {}}}
        route, = settings._normalized_volume_routes([raw])
        self.assertEqual(route.audio_level_source, 'off')
        for value in (None, True, {}, {'endpoint_id': '', 'display_name': 'Bad'}):
            self.assertIsNone(settings._normalized_volume_routes([{**raw, 'audio_level_source': value}]))


class RouteWorkspaceMeterTests(unittest.TestCase):
    def test_local_measurement_without_mqtt_and_replaced_callback_ignored(self):
        from route_audio_level import AudioLevelSampler
        manager = PluginManager.__new__(PluginManager)
        manager._route_level_lock = threading.RLock()
        manager._route_level_instances = {}
        manager._route_levels = {}
        manager._route_mqtt_instances = {}
        provider = Mock()
        route = settings.VolumeRoute('route-room', 'Room', settings.RouteEndpoint('', {}), settings.RouteEndpoint('test-output', {}), audio_level_source='auto')
        with patch.object(AudioLevelSampler, 'start'):
            manager._start_route_audio_level(route, provider)
        sampler = manager._route_level_instances['route-room']
        sampler.publish(68.0)
        self.assertEqual(manager.route_audio_level('route-room')['value'], 68.0)
        sync = Mock()
        manager._route_mqtt_instances['route-room'] = sync
        sampler.publish(30.0)
        sync.publish_audio_level.assert_called_once_with(30.0)
        manager._stop_route_audio_levels(0)
        sampler.publish(99.0)
        self.assertIsNone(manager.route_audio_level('route-room')['value'])
        self.assertEqual(sync.publish_audio_level.call_count, 1)

    def test_meter_expiry_is_unavailable_not_silence(self):
        manager = PluginManager.__new__(PluginManager)
        manager._route_level_lock = threading.RLock()
        manager._route_levels = {'route-room': (68.0, 10.0)}
        with patch('plugin_manager.time.monotonic', return_value=14):
            self.assertEqual(manager.route_audio_level('route-room'), {'value': None, 'available': False})


class RouteWorkspaceSaveTests(unittest.TestCase):
    def test_native_duplicate_preserves_source_without_mqtt_or_with_stale_embedded_source(self):
        source = {'endpoint_id': 'selected', 'display_name': 'HDMI'}
        for sync in (None, {'ha_id': 'old', 'audio_level_source': 'off'}):
            manager = PluginManager.__new__(PluginManager)
            manager._input_routes = (settings.VolumeRoute('route-room', 'Room', settings.RouteEndpoint('', {}),
                                    settings.RouteEndpoint('test-output', {}), mqtt_sync=sync, audio_level_source=source),)
            manager.add_route = Mock(return_value=True)
            self.assertTrue(manager.duplicate_route('route-room'))
            self.assertEqual(manager.add_route.call_args.kwargs['audio_level_source'], source)
            if sync is None:
                self.assertIsNone(manager.add_route.call_args.kwargs['mqtt_sync'])
            else:
                self.assertNotEqual(manager.add_route.call_args.kwargs['mqtt_sync']['ha_id'], 'old')
                self.assertEqual(sync['ha_id'], 'old')

    def test_workspace_script_is_packaged_in_trusted_inline_document(self):
        import web_ui_host
        document = web_ui_host.render_document()
        self.assertIn('function renderRouteWorkspace()', document)
        self.assertNotIn('src="routes.js"', document)

    def test_explicit_endpoint_drafts_validate_new_output_and_empty_input(self):
        from gui import MonitorVolumeApp
        app = MonitorVolumeApp.__new__(MonitorVolumeApp)
        app._plugin_manager = manager = Mock()
        route = settings.VolumeRoute('route-room', 'Room', settings.RouteEndpoint('', {}), settings.RouteEndpoint('old-output', {}))
        manager.input_routes = (route,)
        manager.get_route_ui.return_value = None
        manager.validate_new_route_endpoint.side_effect = lambda _id, _kind, values: {**values, 'validated': True} if _id else {}
        source = {'endpoint_id': 'selected', 'display_name': 'HDMI'}
        values = {'name': 'Room', 'input_id': '', 'provider_id': 'new-output', 'input_parameters': {},
                  'output_parameters': {'endpoint': 'new-device'}, 'mqtt_enabled': False,
                  'mqtt_audio_level_source': source}
        app._dispatch_web_action('route.save', {'id': route.route_id, 'values': values})
        self.assertEqual(manager.update_route.call_args.args[5], {'endpoint': 'new-device', 'validated': True})
        self.assertEqual(manager.update_route.call_args.kwargs['audio_level_source'], source)
        self.assertIsNone(manager.update_route.call_args.kwargs['mqtt_sync'])


if __name__ == '__main__':
    unittest.main()
