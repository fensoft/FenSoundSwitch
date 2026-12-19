import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from unittest.mock import Mock
from types import SimpleNamespace

import settings
from plugins.mqtt_input_plugin import MqttRouteInput, validate_parameters
from test_mqtt_input_plugin import _Client
from test_route_instances import _Output, _record
from plugin_manager import PluginManager


class RouteSyncSettingsTests(unittest.TestCase):
    def test_empty_input_roundtrip_and_optional_sync(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(settings, 'SETTINGS_PATH', Path(directory) / 'settings.json'):
            raw = {'route_id': 'route-test', 'name': 'Room', 'input': {'plugin_id': '', 'parameters': {}},
                   'output': {'plugin_id': 'test-output', 'parameters': {}},
                   'mqtt_sync': {'profile_id': 'home', 'ha_id': 'room', 'ha_name': 'Room'}}
            normalized = settings._normalized_volume_routes([raw])
            self.assertIsNotNone(normalized)
            settings.save_input_routes(normalized)
            self.assertEqual(settings.load_input_routes(), normalized)
            self.assertEqual(json.loads(settings.SETTINGS_PATH.read_text())['schema_version'], settings.SCHEMA_VERSION)

    def test_old_mqtt_migrates_without_new_keyboard_or_write(self):
        for parameters in ({'profile_id': 'home', 'ha_id': 'room', 'ha_name': 'Room'},
                           {'host': 'broker.invalid', 'topic_prefix': 'existing', 'password': 'fixture'}):
            with tempfile.TemporaryDirectory() as directory, patch.object(settings, 'SETTINGS_PATH', Path(directory) / 'settings.json'):
                raw = {'schema_version': 12, 'volume_routes': [{'route_id': 'route-old', 'name': 'Old',
                    'input': {'plugin_id': 'mqtt', 'parameters': parameters},
                    'output': {'plugin_id': 'test-output', 'parameters': {}}}]}
                settings.SETTINGS_PATH.write_text(json.dumps(raw))
                before = settings.SETTINGS_PATH.read_bytes()
                route, = settings.load_input_routes()
                self.assertEqual(route.input_id, '')
                self.assertEqual(route.input.parameters, {})
                self.assertEqual(route.mqtt_sync, parameters)
                self.assertEqual(settings.SETTINGS_PATH.read_bytes(), before)

    def test_invalid_empty_input_does_not_hide_bad_parameters(self):
        for endpoint in ({'plugin_id': '', 'parameters': {'key': 'bad'}}, {'plugin_id': None}, None):
            raw = {'route_id': 'route-test', 'name': 'Room', 'input': endpoint,
                   'output': {'plugin_id': 'test-output', 'parameters': {}}}
            self.assertIsNone(settings._normalized_volume_routes([raw]))


class RouteSyncRuntimeTests(unittest.TestCase):
    def make_worker_app(self, volume=29):
        from test_resilience import DDCWatchdogTests
        from plugin_api import VolumeStatus
        app = DDCWatchdogTests().make_active_app()
        provider = Mock(supports_fast_volume_write=True)
        provider.is_volume_provider_available.return_value = (True, None)
        provider.read_volume.return_value = volume
        provider.write_volume.side_effect = lambda value: value
        app._plugin_manager = Mock()
        app._plugin_manager.relevant_volume_providers.return_value = ((SimpleNamespace(route_id='route-test'), provider),)
        app._busy = False
        app._active_ddc_operation_id = None
        app._ready_route_ids = {'route-test'}
        app._volume_statuses = {'route-test': VolumeStatus('route-test', 'Room', volume)}
        app._display_listener_available = lambda: True
        app._set_busy = Mock()
        app._post_to_ui = lambda callback: callback()
        app._finish_routed_volume_change = Mock()
        return app, provider

    def test_fast_boundary_requires_readback_before_confirmation(self):
        from test_hotkey_safety import ImmediateThread
        app, provider = self.make_worker_app(95)
        app._route_optimistic_targets = {'route-test': 100}
        with patch('gui.threading.Thread', ImmediateThread):
            app._route_volume_delta(('route-test',), 1, present=False)
        self.assertEqual(app._finish_routed_volume_change.call_args.args[0][0][2], 95)
        provider.read_volume.assert_called_once()

    def test_mqtt_delta_cap_applies_in_worker_without_lowering_higher_volume(self):
        from test_hotkey_safety import ImmediateThread
        for current, expected in ((29, 30), (40, 40)):
            app, provider = self.make_worker_app(current)
            with patch('gui.threading.Thread', ImmediateThread):
                app._route_volume_delta(('route-test',), 5, present=False, maximum=30)
            self.assertEqual(app._finish_routed_volume_change.call_args.args[0][0][2], expected)

    def test_timeout_marks_mqtt_offline(self):
        from test_resilience import DDCWatchdogTests
        app = DDCWatchdogTests().make_active_app()
        app._plugin_manager = Mock()
        app._plugin_manager.relevant_volume_provider_ids.return_value = ('route-test',)
        app._handle_ddc_operation_timeout(7)
        app._plugin_manager.publish_route_state.assert_called_once_with('route-test', available=False)

    def test_dead_display_listener_never_advertises_mqtt_online(self):
        app, provider = self.make_worker_app()
        app._plugin_manager.volume_provider_id.return_value = 'route-test'
        app._plugin_manager.relevant_volume_provider_ids.return_value = ('route-test',)
        app._display_listener_available = lambda: False
        app._publish_volume_status(provider, 29)
        app._plugin_manager.publish_route_state.assert_called_once_with('route-test', volume=29, available=False)

    def test_mqtt_command_queue_preserves_order_and_limits(self):
        import queue
        from gui import MonitorVolumeApp
        app = MonitorVolumeApp.__new__(MonitorVolumeApp)
        app._closing = app._busy = False
        app._route_mqtt_command_queue = queue.Queue(maxsize=128)
        self.assertTrue(callable(getattr(app, '_queue_route_mqtt_command', None)))
        app._queue_route_mqtt_command('route-test', 'delta', 1, 30)
        app._queue_route_mqtt_command('route-test', 'volume', 20, 30)
        app._route_volume_delta = Mock()
        app._drain_route_mqtt_command()
        app._drain_route_mqtt_command()
        self.assertEqual([call.kwargs for call in app._route_volume_delta.call_args_list], [
            {'present': False, 'maximum': 30}, {'absolute_target': 20, 'present': False}])

    def test_web_create_none_input_with_mqtt_and_disable_on_edit(self):
        from gui import MonitorVolumeApp
        app = MonitorVolumeApp.__new__(MonitorVolumeApp)
        manager = Mock()
        app._plugin_manager = manager
        record = _record(_Output(), output=True)
        record.initialized = True
        manager.records = [record]
        manager.input_routes = ()
        manager.validate_new_route_endpoint.side_effect = lambda _id, _kind, values: values
        manager.validate_route_mqtt.side_effect = lambda values: values
        values = {'name': 'Room', 'input_id': '', 'provider_id': record.plugin_id,
                  'mqtt_enabled': True, 'mqtt_profile_id': 'home', 'mqtt_ha_name': 'Room', 'mqtt_ha_id': 'room', 'mqtt_max_value': 100}
        app._dispatch_web_action('route.save', {'values': values})
        self.assertEqual(manager.add_route.call_args.args[0], '')
        self.assertEqual(manager.add_route.call_args.kwargs['mqtt_sync']['profile_id'], 'home')
        manager.input_routes = (settings.VolumeRoute('route-test', 'Room', settings.RouteEndpoint('', {}), settings.RouteEndpoint(record.plugin_id, {}), mqtt_sync={'profile_id': 'home'}),)
        manager.get_route_ui.return_value = None
        app._dispatch_web_action('route.save', {'id': 'route-test', 'values': {**values, 'mqtt_enabled': False}})
        self.assertIsNone(manager.update_route.call_args.kwargs['mqtt_sync'])

    def test_none_input_builds_output_and_no_keyboard(self):
        manager = PluginManager(Mock(), lambda callback: callback(), Mock(), hotkey_factory=Mock)
        record = _record(_Output(), output=True)
        record.initialized = True
        manager._records = [record]
        manager._records_by_id = {record.plugin_id: record}
        manager._input_routes = (settings.VolumeRoute('route-test', 'Room', settings.RouteEndpoint('', {}), settings.RouteEndpoint('test-output', {})),)
        manager._rebuild_route_instances()
        self.assertIn('route-test', manager._route_instances)
        self.assertEqual(manager._route_hotkeys, {})

    def make_sync(self, mute=True):
        client = _Client()
        client.will_set = Mock()
        calls = []
        instance = MqttRouteInput('route-test', validate_parameters({'host': 'broker.invalid'}), lambda **kw: client,
            dispatch_volume=lambda *args: calls.append(('volume', args)),
            dispatch_delta=lambda *args: calls.append(('delta', args)),
            dispatch_mute=lambda *args: calls.append(('mute', args)), sync_enabled=True, supports_mute=mute)
        instance.start()
        client.on_connect(client, None, None, 0)
        return instance, client, calls

    def test_commands_and_retained_rejection(self):
        instance, client, calls = self.make_sync()
        base = 'fensoundswitch/route-test'
        for suffix, payload in [('command', b'42'), ('volume_delta/set', b'up'), ('volume_delta/set', b'down'), ('mute/set', b'ON'), ('mute/set', b'OFF')]:
            message = SimpleNamespace(topic=f'{base}/{suffix}', payload=payload, retain=False)
            client.on_message(client, None, message)
            client.on_message(client, None, SimpleNamespace(**{**vars(message), 'retain': True}))
        self.assertEqual(calls, [('volume', ('route-test', 42)), ('delta', ('route-test', 1)), ('delta', ('route-test', -1)), ('mute', ('route-test', True)), ('mute', ('route-test', False))])
        for payload in (b'-1', b'101', b'garbage', b'9'*1000):
            client.on_message(client, None, SimpleNamespace(topic=f'{base}/command', payload=payload, retain=False))
        self.assertEqual(len(calls), 5)
        instance.shutdown(0.5)
        client.on_message(client, None, SimpleNamespace(topic=f'{base}/command', payload=b'12', retain=False))
        self.assertEqual(len(calls), 5)

    def test_confirmed_feedback_and_unavailable_mute(self):
        instance, client, calls = self.make_sync(mute=False)
        instance.publish_state(volume=37, available=True)
        self.assertIn(('fensoundswitch/route-test/volume/state', '37', 1, True), client.published)
        self.assertFalse(any('/switch/' in topic and payload for topic, payload, *_ in client.published))
        instance.publish_state(available=False)
        self.assertEqual(client.published[-1], ('fensoundswitch/route-test/availability', 'offline', 1, True))
        client.on_message(client, None, SimpleNamespace(topic='fensoundswitch/route-test/mute/set', payload=b'ON', retain=False))
        self.assertEqual(calls, [])
        instance.remove(0.5)
        self.assertTrue(any('/number/' in topic and payload == '' for topic, payload, *_ in client.published))

    def test_reconnect_resends_confirmed_state_but_not_commands(self):
        instance, client, calls = self.make_sync()
        instance.publish_state(volume=25, muted=True, available=True)
        client.on_disconnect(client, None, 1)
        instance.publish_state(volume=40, available=True)
        before = len(client.published)
        client.on_connect(client, None, None, 0)
        self.assertIn(('fensoundswitch/route-test/volume/state', '40', 1, True), client.published[before:])
        self.assertIn(('fensoundswitch/route-test/mute/state', 'ON', 1, True), client.published[before:])
        self.assertEqual(calls, [])
        instance.publish_state(available=False)
        instance.publish_state(muted=False, available=True)
        self.assertEqual(client.published[-1], ('fensoundswitch/route-test/availability', 'offline', 1, True))

    def test_sync_coexists_and_stale_callbacks_are_rejected(self):
        from plugins.mqtt_input_plugin import MqttInputPlugin
        from test_mqtt_input_plugin import _host, _profile
        from test_route_instances import _Input
        callbacks, volumes = [], []
        manager = PluginManager(Mock(), callbacks.append, Mock(), on_route_volume=lambda *values: volumes.append(values), hotkey_factory=Mock)
        mqtt = MqttInputPlugin()
        mqtt.initialize(_host({'profiles': [_profile()]}))
        records = [_record(_Output(), output=True), _record(_Input()), _record(mqtt)]
        for record in records:
            record.initialized = True
        manager._records = records
        manager._records_by_id = {record.plugin_id: record for record in records}
        sync = {'profile_id': 'living-room', 'ha_id': 'room', 'ha_name': 'Room'}
        manager._input_routes = (settings.VolumeRoute('route-test', 'Room', settings.RouteEndpoint('test-input', {}), settings.RouteEndpoint('test-output', {}), mqtt_sync=sync),)
        clients = []
        def factory(**kw):
            client = _Client(**kw)
            client.will_set = Mock()
            clients.append(client)
            return client
        with patch.object(mqtt, '_mqtt_client_factory', return_value=factory):
            manager._rebuild_route_instances()
            self.assertIn('route-test', manager._route_instances)
            first = manager._route_mqtt_instances['route-test']
            first.dispatch_volume('route-test', 12)
            manager._rebuild_route_instances()
            callbacks.pop(0)()
            self.assertEqual(volumes, [])
            manager._route_mqtt_instances['route-test'].dispatch_volume('route-test', 35)
            callbacks.pop(0)()
            self.assertEqual(volumes, [('route-test', 35)])
            manager._input_routes = ()
            manager._rebuild_route_instances()
            self.assertTrue(clients[-1].disconnected)


class RouteSyncMuteTests(unittest.TestCase):
    def test_stale_mute_worker_does_not_publish_to_replacement_route(self):
        from gui import MonitorVolumeApp
        app = MonitorVolumeApp.__new__(MonitorVolumeApp)
        app._closing = False
        app._accept_ddc_completion = lambda _id: True
        app._is_topology_generation_current = lambda _generation: True
        app._pending_target_volume = None
        app._plugin_manager = Mock()
        app._plugin_manager.volume_provider_id.return_value = None
        app._set_status = app._apply_control_state = app._show_plugin_overlay_text = Mock()
        old_provider = object()
        app._finish_routed_mute((('route-test', True, None),), 1, 2, providers={'route-test': old_provider})
        app._plugin_manager.publish_route_state.assert_not_called()

    def test_explicit_mute_uses_worker_and_reports_confirmed_state(self):
        import threading
        from gui import MonitorVolumeApp
        from test_hotkey_safety import ImmediateThread
        app = MonitorVolumeApp.__new__(MonitorVolumeApp)
        app._plugin_manager = Mock()
        route = SimpleNamespace(route_id='route-test')
        provider = Mock(supports_native_mute=True)
        provider.is_volume_provider_available.return_value = (True, None)
        provider.set_mute.return_value = True
        app._plugin_manager.relevant_volume_providers.return_value = ((route, provider),)
        app._ready_route_ids = {'route-test'}
        app._closing = app._busy = False
        app._display_listener_available = lambda: True
        app._topology_valid = threading.Event()
        app._topology_valid.set()
        app._current_topology_generation = lambda: 1
        app._begin_ddc_operation = lambda _kind: 2
        app._set_busy = Mock()
        app._post_to_ui = lambda callback: callback()
        app._finish_routed_mute = Mock()
        with patch('gui.threading.Thread', ImmediateThread):
            app._route_toggle_mute(('route-test',), target=True)
        provider.set_mute.assert_called_once_with(True)
        provider.toggle_mute.assert_not_called()
        self.assertEqual(app._finish_routed_mute.call_args.args[0], (('route-test', True, None),))

    def test_core_audio_explicit_mute_read_and_write(self):
        import core_audio
        state = [True]
        writes = []
        def method(_pointer, index, *_args):
            if index == core_audio.IAUDIO_ENDPOINT_VOLUME_GET_MUTE:
                def get(_pointer, result):
                    result._obj.value = state[0]
                    return 0
                return get
            def put(_pointer, value, _context):
                state[0] = bool(value)
                writes.append(bool(value))
                return 0
            return put
        self.assertTrue(callable(getattr(core_audio, 'read_endpoint_mute', None)))
        with patch.object(core_audio, '_Apartment'), patch.object(core_audio, '_device_for_id'), patch.object(core_audio, '_endpoint_volume'), patch.object(core_audio, '_release'), patch.object(core_audio, '_method', side_effect=method):
            self.assertTrue(core_audio.read_endpoint_mute('fixture'))
            self.assertEqual(writes, [])
            self.assertTrue(core_audio.set_endpoint_mute('fixture', True))
            self.assertFalse(core_audio.set_endpoint_mute('fixture', False))
            self.assertEqual(writes, [True, False])

    def test_avr_explicit_mute_readback_and_rejection(self):
        from plugins.onkyo_volume_plugin import OnkyoVolumePlugin
        from plugins.denon_marantz_volume_plugin import DenonMarantzVolumePlugin
        from plugins.pioneer_elite_volume_plugin import PioneerEliteVolumePlugin
        from plugins.yamaha_volume_plugin import YamahaVolumePlugin
        from plugins.sony_volume_plugin import SonyVolumePlugin
        for cls in (OnkyoVolumePlugin, DenonMarantzVolumePlugin, PioneerEliteVolumePlugin, YamahaVolumePlugin, SonyVolumePlugin):
            with self.subTest(provider=cls.__name__):
                provider = cls()
                self.assertTrue(callable(getattr(provider, 'set_mute', None)))
                reader_name = '_read_mute_locked' if cls is SonyVolumePlugin else '_request_mute_locked'
                with patch.object(provider, reader_name, return_value=True) as read, patch.object(provider, 'toggle_mute') as toggle:
                    with patch.object(provider, '_send_unconfirmed', create=True), patch.object(provider, '_request_locked', return_value=[], create=True):
                        self.assertTrue(provider.read_mute())
                        self.assertTrue(provider.set_mute(True))
                        with self.assertRaises(RuntimeError):
                            provider.set_mute(False)
                    toggle.assert_not_called()
