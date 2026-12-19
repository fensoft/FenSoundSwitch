import ctypes
import json
import unittest
from unittest.mock import Mock, patch

import core_audio


class PeakTests(unittest.TestCase):
    def test_inactive_endpoint_is_unavailable_without_meter_activation(self):
        def method(pointer, index, result, args):
            self.assertEqual(index, 6)  # IMMDevice.GetState only
            def invoke(*values):
                values[-1]._obj.value = 2  # disabled
                return 0
            return invoke
        with patch.object(core_audio, '_Apartment'), patch.object(core_audio, '_device_for_id', return_value=10), \
             patch.object(core_audio, '_method', side_effect=method), patch.object(core_audio, '_release') as release:
            with self.assertRaises(core_audio.CoreAudioError):
                core_audio.read_endpoint_peak('fixture')
            self.assertIn(unittest.mock.call(10), release.call_args_list)

    def test_dynamic_default_change_invalidates_old_peak(self):
        reader = core_audio.EndpointPeakReader(core_audio.DEFAULT_ENDPOINT_ID, core_audio.E_RENDER)
        with patch.object(core_audio, '_default_audio_endpoint_id', side_effect=['old', 'new', 'new']), \
             patch.object(core_audio, 'read_endpoint_peak', return_value=.2) as read:
            self.assertEqual(reader(), .2)
            with self.assertRaises(core_audio.CoreAudioError):
                reader()
            self.assertEqual(reader(), .2)
            self.assertEqual([call.args for call in read.call_args_list], [('old',), ('new',)])

    def test_shutdown_during_read_drops_late_sample(self):
        from route_audio_level import AudioLevelSampler
        publish = Mock()
        sampler = AudioLevelSampler(lambda: (sampler.stop(0), .5)[1], publish)
        sampler.tick(0)
        publish.assert_not_called()

    def test_windows_providers_use_their_exact_configured_meter(self):
        from plugins.windows_soundcard_volume_plugin import WindowsSoundcardVolumePlugin
        from plugins.windows_microphone_gain_plugin import WindowsMicrophoneGainPlugin
        from plugins.windows_application_volume_plugin import WindowsApplicationVolumePlugin
        with patch.object(core_audio, 'read_endpoint_peak', return_value=.6) as read:
            for cls in (WindowsSoundcardVolumePlugin, WindowsMicrophoneGainPlugin):
                provider = cls({'endpoint_id': 'selected', 'display_name': 'Fixture'})
                self.assertEqual(provider.read_audio_peak(), .6)
                read.assert_called_with('selected')
        values = {'endpoint_id': 'selected', 'endpoint_name': 'Fixture', 'executable_path': 'C:/test.exe', 'process_name': 'test.exe', 'display_name': 'Test'}
        with patch.object(core_audio, 'read_application_session_peak', return_value=.7) as read:
            provider = WindowsApplicationVolumePlugin(values)
            self.assertEqual(provider.read_audio_peak(), .7)
            read.assert_called_once_with('selected', 'C:/test.exe')

    def test_sliding_max_expires_and_rejects_invalid_samples(self):
        from route_audio_level import RollingPeak
        peak = RollingPeak()
        self.assertEqual(peak.sample(0, .8), 80)
        self.assertEqual(peak.sample(9.9, .2), 80)
        self.assertEqual(peak.sample(10, .1), 20)
        self.assertEqual(peak.sample(20, 0), 0)
        for value in (float('nan'), float('inf'), -1, 1.1, True, None):
            with self.assertRaises(ValueError):
                peak.sample(21, value)

    def test_failure_clears_peak_and_recovery_does_not_restore_it(self):
        from route_audio_level import AudioLevelSampler
        read = Mock(side_effect=[.8, RuntimeError('missing'), .1])
        publish = Mock()
        sampler = AudioLevelSampler(read, publish)
        sampler.tick(0)
        sampler.tick(1)
        sampler.tick(2)
        self.assertEqual([call.args for call in publish.call_args_list], [(80.0,), (None,), (10.0,)])
        sampler.stop(0)
        sampler.tick(3)
        self.assertEqual(read.call_count, 3)

    def test_immediate_rise_and_transient_peak_held(self):
        from route_audio_level import AudioLevelSampler
        read = Mock(side_effect=[.1, .9, .1])
        publish = Mock()
        sampler = AudioLevelSampler(read, publish)
        sampler.tick(0)
        sampler.tick(.05)
        self.assertEqual(publish.call_args.args, (90,))
        sampler.tick(1)
        self.assertEqual([call.args for call in publish.call_args_list], [(10.0,), (90.0,)])

    def test_integer_rise_is_immediate_and_drop_requires_five_percent_relative(self):
        from route_audio_level import AudioLevelSampler
        publish = Mock()
        sampler = AudioLevelSampler(Mock(side_effect=[.401, .506, .49, .48, .481, .45]), publish)
        for now in (0, .05, 10.1, 20.2, 20.25, 30.3):
            sampler.tick(now)
        self.assertEqual([call.args[0] for call in publish.call_args_list], [40, 51, 51, 48, 45])
        self.assertTrue(all(type(call.args[0]) is int for call in publish.call_args_list))

    def test_small_decrease_heartbeat_keeps_last_sent_value_until_threshold(self):
        from route_audio_level import AudioLevelSampler
        publish = Mock()
        sampler = AudioLevelSampler(Mock(side_effect=[.8, .77, .77, .76]), publish)
        for now in (0, 10, 11, 21):
            sampler.tick(now)
        self.assertEqual([call.args[0] for call in publish.call_args_list], [80, 80, 80, 76])

    def test_failed_unavailable_callback_never_republishes_old_measurement(self):
        from route_audio_level import AudioLevelSampler
        publish = Mock(side_effect=[None, RuntimeError('publish failed'), None, None])
        sampler = AudioLevelSampler(Mock(side_effect=[.8, RuntimeError('missing'), RuntimeError('missing'), .1]), publish)
        for now in (0, 1, 2, 2.05):
            sampler.tick(now)
        self.assertEqual([call.args[0] for call in publish.call_args_list], [80, None, None, 10])

    def test_endpoint_meter_uses_read_only_interface_and_releases(self):
        def method(pointer, index, result, args):
            def invoke(*values):
                if index == 6 and pointer == 10:
                    values[-1]._obj.value = 1
                elif index == 3 and pointer == 10:  # IMMDevice.Activate
                    values[-1]._obj.value = 20
                else:
                    self.assertEqual((pointer.value, index), (20, 3))
                    values[-1]._obj.value = .25
                return 0
            return invoke
        with patch.object(core_audio, '_Apartment'), patch.object(core_audio, '_device_for_id', return_value=10), \
             patch.object(core_audio, '_method', side_effect=method), patch.object(core_audio, '_release') as release:
            self.assertEqual(core_audio.read_endpoint_peak('fixture'), .25)
        self.assertEqual([getattr(c.args[0], 'value', c.args[0]) for c in release.call_args_list], [20, 10])

    def test_application_meter_uses_unique_session_interface(self):
        with patch.object(core_audio, '_Apartment'), patch.object(core_audio, '_device_for_id', return_value=10), \
             patch.object(core_audio, '_session_controls', return_value=[11]), \
             patch.object(core_audio, '_session_identity', return_value=('C:/test.exe', 'test', 'test')), \
             patch.object(core_audio, '_query_interface', return_value=12) as query, \
             patch.object(core_audio, '_meter_peak', return_value=.4), patch.object(core_audio, '_release'):
            self.assertEqual(core_audio.read_application_session_peak('fixture', 'C:/test.exe'), .4)
            self.assertIs(query.call_args.args[1], core_audio.IID_IAUDIO_METER_INFORMATION)


class MqttPeakTests(unittest.TestCase):
    def test_shutdown_rejects_callback_already_waiting_to_publish(self):
        from route_audio_level import AudioLevelSampler
        sync, client = self.make_sync()
        with patch.object(AudioLevelSampler, 'start'), patch.object(AudioLevelSampler, 'stop', return_value=True):
            sync.start()
            sync._on_connect(client, None, None, 0)
            client.published.clear()
            # Interleave a callback after shutdown's initial lock is released,
            # but before _client/_started are cleared (the waiting-callback gap).
            sync.publish_state = Mock(side_effect=lambda **kw: sync.publish_audio_level(88.0))
            sync.shutdown(.1)
            levels = [(topic, payload) for topic, payload, qos, retain in client.published if '/audio_level/' in topic]
            self.assertEqual(levels, [(sync._base_topic + '/audio_level/availability', 'offline')])

    def make_sync(self):
        from plugins.mqtt_input_plugin import MqttRouteInput, validate_parameters
        from test_mqtt_input_plugin import _Client
        client = _Client()
        client.will_set = Mock()
        sync = MqttRouteInput('route-fixture', validate_parameters({'host': 'fixture.invalid'}), lambda **kw: client)
        sync.sync_enabled = True
        sync.peak_reader = Mock(return_value=.5)
        return sync, client

    def test_metadata_roundtrip_and_validation(self):
        from plugins.mqtt_input_plugin import validate_parameters
        for source in ('auto', 'off', {'endpoint_id': 'fixture', 'display_name': 'HDMI'}):
            values = validate_parameters({'host': 'fixture.invalid', 'audio_level_source': source})
            self.assertEqual(values['audio_level_source'], source)
        for source in (None, '', True, {}, {'endpoint_id': '', 'display_name': 'bad'}):
            with self.assertRaises(ValueError):
                validate_parameters({'host': 'fixture.invalid', 'audio_level_source': source})

    def test_discovery_expiry_publish_and_stop(self):
        from route_audio_level import AudioLevelSampler
        sync, client = self.make_sync()
        with patch.object(AudioLevelSampler, 'start'), patch.object(AudioLevelSampler, 'stop', return_value=True):
            sync.start()
            sync._on_connect(client, None, None, 0)
            config = next(json.loads(p) for t, p, q, r in client.published if '/sensor/' in t and p)
            self.assertEqual(config['expire_after'], 3)
            self.assertEqual(config['unit_of_measurement'], '%')
            self.assertNotIn('command_topic', config)
            sync.publish_audio_level(75.5)
            self.assertIn((sync._base_topic + '/audio_level/state', '76', 0, False), client.published)
            sync.publish_audio_level(None)
            self.assertEqual(client.published[-1][1], 'offline')
            client.published.clear()
            sync._on_connect(client, None, None, 0)
            self.assertFalse(any(t.endswith('/audio_level/state') for t, p, q, r in client.published))
            sync.remove(.1)
            self.assertTrue(any('/sensor/' in t and p == '' for t, p, q, r in client.published))
            count = len(client.published)
            sync.publish_audio_level(99)
            self.assertEqual(len(client.published), count)

    def test_reader_selection_is_read_only_lazy_and_never_guesses(self):
        from route_audio_level import make_peak_reader
        self.assertIsNone(make_peak_reader('auto', object()))
        provider = Mock()
        reader = make_peak_reader('auto', provider)
        provider.read_audio_peak.assert_not_called()
        reader()
        provider.read_audio_peak.assert_called_once()
        self.assertIsNone(make_peak_reader('off', provider))
        with patch.object(core_audio, 'read_endpoint_peak', return_value=.3) as read:
            reader = make_peak_reader({'endpoint_id': 'fixture', 'display_name': 'HDMI'}, object())
            read.assert_not_called()
            self.assertEqual(reader(), .3)
            read.assert_called_once_with('fixture')


class AudioLevelEditorTests(unittest.TestCase):
    def test_source_field_preserves_missing_endpoint_and_parameters(self):
        from gui import MonitorVolumeApp
        app = MonitorVolumeApp.__new__(MonitorVolumeApp)
        app._plugin_manager = Mock()
        app._plugin_manager.mqtt_profile_options.return_value = []
        app._plugin_manager.validate_route_mqtt.side_effect = lambda value: value
        source = {'endpoint_id': 'missing', 'display_name': 'HDMI'}
        fields = app._route_mqtt_fields({'audio_level_source': source})
        field = next(field for field in fields if field['key'] == 'mqtt_audio_level_source')
        self.assertIn(source, [item['value'] for item in field['options']])
        values = app._route_mqtt_parameters({'mqtt_enabled': True, 'mqtt_audio_level_source': source})
        self.assertEqual(values['audio_level_source'], source)

    def test_source_discovery_runs_only_in_worker_and_returns_through_ui(self):
        from gui import MonitorVolumeApp
        app = MonitorVolumeApp.__new__(MonitorVolumeApp)
        app._closing = False
        queued = []
        app._post_to_ui = queued.append
        with patch('gui.threading.Thread') as thread, patch.object(core_audio, 'enumerate_render_endpoints', return_value=[core_audio.RenderEndpoint('fixture', 'HDMI')]) as enum:
            self.assertEqual(app._web_audio_level_sources(True)['state'], 'loading')
            enum.assert_not_called()
            thread.call_args.kwargs['target']()
            enum.assert_called_once()
            self.assertEqual(app._web_audio_level_sources(False)['state'], 'loading')
            queued.pop()()
            self.assertEqual(app._web_audio_level_sources(False)['options'][0]['value']['endpoint_id'], 'fixture')


if __name__ == '__main__':
    unittest.main()
