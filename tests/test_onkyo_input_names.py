from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

from plugins import onkyo_volume_plugin as onkyo
from plugins.avr_actions import AvrActions
from test_onkyo_volume_plugin import FakeSocket


def nri(selectors: str) -> bytes:
    return ('!1NRI<?xml version="1.0" encoding="UTF-8"?><response><device><selectorlist>'
            + selectors + '</selectorlist></device></response>').encode('utf-8') + b'\x1a\r\n'


def configured():
    plugin = onkyo.OnkyoVolumePlugin()
    plugin._profiles = {
        'one': {'id': 'one', 'name': 'Living room', 'config': {'host': 'one.invalid', 'port': 60128}},
        'two': {'id': 'two', 'name': 'Bedroom', 'config': {'host': 'two.invalid', 'port': 60128}},
    }
    return plugin


class OnkyoInputNameTests(unittest.TestCase):
    def setUp(self):
        self.current_query = patch.object(onkyo, '_read_current_input', return_value=None)
        self.current_query.start()
        self.addCleanup(self.current_query.stop)

    def test_current_input_star_survives_unsupported_names_and_never_changes_selection(self):
        plugin = configured()
        facade = AvrActions(lambda: [(plugin.plugin_id, plugin.name, plugin)])
        with patch.object(onkyo, '_read_current_input', side_effect=['10', '02']), patch.object(onkyo, '_read_input_names', side_effect=TimeoutError):
            plugin.refresh_avr_input_names()
            plugin._input_names_worker.join(1)
        receiver = {'plugin_id': plugin.plugin_id, 'profile_id': 'one'}
        values = {'receiver': receiver, 'input': '01'}
        form = facade.get_slot_ui('set-input', values)
        marked = [o for o in form['fields'][1]['options'] if o['label'].endswith(' ★')]
        self.assertEqual([(o['when']['profile_id'], o['value']) for o in marked], [('one', '10'), ('two', '02')])
        self.assertEqual(form['fields'][1]['value'], '01')
        self.assertEqual(facade.invoke_slot_ui_action('set-input', 'save', values)['values'], values)
        self.assertNotIn('★', facade.slot_summary('set-input', values))
        with patch.object(onkyo, '_read_current_input', side_effect=TimeoutError), patch.object(onkyo, '_read_input_names', return_value={}):
            plugin.refresh_avr_input_names()
            plugin._input_names_worker.join(1)
        self.assertFalse(any(o['label'].endswith(' ★') for o in facade.get_slot_ui('set-input', values)['fields'][1]['options']))

    def test_current_input_query_is_read_only_fragmented_and_validated(self):
        self.current_query.stop()
        packet = onkyo.encode_eiscp(b'!1SLI10\x1a\r\n')
        fake = FakeSocket([onkyo.encode_eiscp(b'!1MVL32\r'), packet[:9], packet[9:]])
        with patch.object(onkyo.socket, 'create_connection', return_value=fake):
            self.assertEqual(onkyo._read_current_input(onkyo.ReceiverConfig('receiver.invalid'), threading.Event()), '10')
        self.assertEqual(fake.sent, [onkyo.encode_eiscp(b'!1SLIQSTN\r')])
        self.assertTrue(fake.closed)
        for value in (b'FF', b'10junk', b'N/A'):
            fake = FakeSocket([onkyo.encode_eiscp(b'!1SLI'+value+b'\r')])
            with patch.object(onkyo.socket, 'create_connection', return_value=fake):
                self.assertIsNone(onkyo._read_current_input(onkyo.ReceiverConfig('receiver.invalid'), threading.Event()))
            self.assertTrue(fake.closed)

    def test_reads_unicode_names_and_enabled_main_zone_known_ids_only(self):
        payload = nri('<selector id="10" name="Cinéma &amp; TV" value="1" zone="1"/>'
                      '<selector id="2b" name="Music" value="1" zone="3"/>'
                      '<selector id="01" name="Disabled" value="0" zone="1"/>'
                      '<selector id="02" name="Zone 2" value="1" zone="2"/>'
                      '<selector id="FF" name="Unknown" value="1" zone="1"/>'
                      '<selector id="03" name=" " value="1" zone="1"/>'
                      '<selector id="04" name="First" value="1" zone="1"/>'
                      '<selector id="04" name="Duplicate" value="1" zone="1"/>')
        self.assertEqual(onkyo._parse_input_names(payload), {'10': 'Cinéma & TV', '2B': 'Music'})

    def test_rejects_malformed_unsupported_oversized_and_entity_documents(self):
        for payload in (b'!1NRIN/A\x1a', b'!1NRI<broken>', b'!1NRI<!DOCTYPE x [<!ENTITY x "evil">]><response/>',
                        b'!1NRI' + b' ' * (onkyo.MAX_NRI_PACKET_SIZE + 1)):
            with self.subTest(payload=payload[:30]), self.assertRaises((ValueError, onkyo.OnkyoError)):
                onkyo._parse_input_names(payload)

    def test_query_handles_fragmented_large_packet_without_other_commands(self):
        payload = nri('<!--' + 'x' * 5000 + '--><selector id="10" name="Console" value="1" zone="1"/>')
        packet = onkyo.encode_eiscp(payload)
        fake = FakeSocket([onkyo.encode_eiscp(b'!1MVL32\r'), packet[:13], packet[13:2100], packet[2100:]])
        with patch.object(onkyo.socket, 'create_connection', return_value=fake) as connect:
            names = onkyo._read_input_names(onkyo.ReceiverConfig('receiver.invalid'), threading.Event())
        self.assertEqual(names, {'10': 'Console'})
        self.assertEqual(fake.sent, [onkyo.encode_eiscp(b'!1NRIQSTN\r')])
        self.assertTrue(fake.closed)
        connect.assert_called_once_with(('receiver.invalid', 60128), timeout=onkyo.CONNECT_TIMEOUT_SECONDS)

    def test_closed_connection_and_timeout_always_close_query_socket(self):
        for response in ('closed', 'timeout'):
            fake = FakeSocket([])
            with self.subTest(response=response), patch.object(onkyo.socket, 'create_connection', return_value=fake):
                if response == 'timeout':
                    with patch.object(fake, 'recv', side_effect=TimeoutError), self.assertRaises((OSError, onkyo.OnkyoError)):
                        onkyo._read_input_names(onkyo.ReceiverConfig('receiver.invalid'), threading.Event())
                else:
                    with self.assertRaises((OSError, onkyo.OnkyoError)):
                        onkyo._read_input_names(onkyo.ReceiverConfig('receiver.invalid'), threading.Event())
            self.assertTrue(fake.closed)

    def test_background_refresh_is_coalesced_scoped_and_falls_back(self):
        plugin = configured()
        entered, release = threading.Event(), threading.Event()
        calls = []
        def read(config, cancelled):
            calls.append((config.host, threading.current_thread()))
            entered.set()
            release.wait(1)
            if config.host == 'two.invalid':
                raise OSError('offline')
            return {'10': 'Console'}
        with patch.object(onkyo, '_read_input_names', side_effect=read):
            plugin.refresh_avr_input_names()
            self.assertTrue(entered.wait(1))
            self.assertTrue(plugin.avr_input_names_loading())
            plugin.refresh_avr_input_names()
            release.set()
            plugin._input_names_worker.join(1)
        self.assertFalse(plugin.avr_input_names_loading())
        self.assertEqual([host for host, _ in calls], ['one.invalid', 'two.invalid'])
        self.assertTrue(all(thread is not threading.current_thread() for _, thread in calls))
        self.assertIn(('Console', '10'), plugin.avr_input_options_for_profile('one'))
        self.assertIn(('BD/DVD', '10'), plugin.avr_input_options_for_profile('two'))
        plugin._profiles['one']['config']['host'] = 'edited.invalid'
        self.assertIn(('BD/DVD', '10'), plugin.avr_input_options_for_profile('one'))
        plugin._profiles.pop('one')
        self.assertEqual(plugin.avr_input_options_for_profile('one'), onkyo.INPUT_OPTIONS)

    def test_shutdown_discards_late_names(self):
        plugin = configured()
        entered, release = threading.Event(), threading.Event()
        def read(config, cancelled):
            entered.set()
            release.wait(1)
            return {'10': 'Late name'}
        with patch.object(onkyo, '_read_input_names', side_effect=read) as query:
            plugin.refresh_avr_input_names()
            self.assertTrue(entered.wait(1))
            plugin.shutdown(0)
            release.set()
            plugin._input_names_worker.join(1)
        self.assertEqual(plugin.avr_input_options_for_profile('one'), onkyo.INPUT_OPTIONS)
        self.assertEqual(query.call_count, 1)

    def test_stalled_query_releases_editor_and_discards_late_results(self):
        plugin = configured()
        entered, release = threading.Event(), threading.Event()
        def read(config, cancelled):
            entered.set()
            release.wait(1)
            return {'10': 'Too late'}
        facade = AvrActions(lambda: [(plugin.plugin_id, plugin.name, plugin)])
        with patch.object(onkyo.time, 'monotonic', return_value=100) as clock, patch.object(onkyo, '_read_input_names', side_effect=read) as query:
            plugin.refresh_avr_input_names()
            self.assertTrue(entered.wait(1))
            self.assertEqual(facade.get_slot_ui('set-input', {})['state'], 'loading')
            clock.return_value = 106
            self.assertEqual(facade.get_slot_ui('set-input', {}).get('state', 'ready'), 'ready')
            plugin.refresh_avr_input_names()  # No accumulating blocked workers.
            release.set()
            plugin._input_names_worker.join(1)
        self.assertEqual(query.call_count, 1)
        self.assertEqual(plugin.avr_input_options_for_profile('one'), onkyo.INPUT_OPTIONS)

    def test_grouped_form_uses_names_without_changing_persisted_ids(self):
        plugin = configured()
        facade = AvrActions(lambda: [(plugin.plugin_id, plugin.name, plugin)])
        with patch.object(onkyo, '_read_input_names', side_effect=lambda config, cancel: {'10': config.host}):
            facade.refresh_slot_ui('set-input', {})
            plugin._input_names_worker.join(1)
        receiver = {'plugin_id': plugin.plugin_id, 'profile_id': 'two'}
        values = {'receiver': receiver, 'input': '10'}
        form = facade.get_slot_ui('set-input', values)
        inputs = form['fields'][1]['options']
        self.assertIn({'label': 'two.invalid', 'value': '10', 'when': receiver}, inputs)
        self.assertEqual(facade.invoke_slot_ui_action('set-input', 'save', values)['values'], values)
        self.assertIn('two.invalid', facade.slot_summary('set-input', values))
        self.assertTrue(any(action['id'] == 'refresh-inputs' for action in form['actions']))
        with patch.object(onkyo, '_read_input_names') as query:
            facade.refresh_slot_ui('power-on', {})
            facade.get_slot_ui('set-input', values)
            query.assert_not_called()


if __name__ == '__main__':
    unittest.main()
