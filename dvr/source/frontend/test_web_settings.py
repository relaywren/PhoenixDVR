"""Paired web settings against the shared controller and persistent stores."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import test_web_interface as wi
import test_recording_options as recordings
from xmltv import Store


class SettingsTests(wi.Base):
    req = wi.ServerTests.req
    pair = wi.ServerTests.pair

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.server = wi.web.WebServer(self.c, wi.hf.native, port=0,
            devices=wi.web.Devices(self.base/'devices.json'), address='127.0.0.1')
        self.server.names = {'phoenix'}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.cookie = ''
        self.c.menu.epg_settings.store = Store(self.base)
        self.pair()

    def post(self, section, body):
        return self.req('POST', '/api/settings/' + section, body)

    def get(self, section):
        return self.req('GET', '/api/settings/' + section)

    def test_pairing_host_and_post_guards_cover_new_settings(self):
        paired_cookie = self.cookie
        self.cookie = ''
        self.assertEqual(self.get('live')[0], 401)
        self.assertEqual(self.post('live', {'resume': False})[0], 401)
        self.cookie = paired_cookie
        self.assertEqual(self.req('POST', '/api/settings/live', {'resume': False}, host='attacker.example')[0], 403)
        self.assertEqual(self.req('POST', '/api/settings/live', {'resume': False}, headers={'X-Phoenix': ''})[0], 403)
        self.assertTrue(self.c.menu.viewing.resume_channel)

    def test_live_preferences_persist_without_navigating_tv(self):
        before = self.c.menu.page
        body = {'timeshift_gb': 2, 'timeshift_continuous': True, 'menu_overlay': True, 'resume': False}
        with patch.object(self.c.menu.viewing, 'max_buffer_gb', return_value=8):
            self.assertEqual(self.post('live', body)[0], 200)
            data = self.get('live')[1]
        self.assertEqual(data['timeshift_gb'], 2)
        self.assertTrue(data['menu_overlay'])
        self.assertFalse(data['resume'])
        self.assertEqual(self.c.menu.page, before)
        self.assertEqual(json.loads(self.c.menu.viewing.path.read_text())['timeshift_continuous'], True)

    def test_invalid_preferences_never_change_saved_values(self):
        for body in ({'resume': 1}, {'menu_overlay': 'false'}, {'timeshift_gb': True},
                     {'timeshift_gb': 9}, {'timeshift_gb': 0}, {'hdmi_audio': 'other'}, {'unknown': True}, {}):
            with self.subTest(body=body), patch.object(self.c.menu.viewing, 'max_buffer_gb', return_value=8):
                self.assertEqual(self.post('live', body)[0], 400)
        self.assertEqual(self.c.menu.viewing.data, {})

    def test_audio_uses_shared_runtime_file_and_rolls_back_on_failure(self):
        with patch.object(wi.hf, 'sync_audio_mode') as sync:
            self.assertEqual(self.post('live', {'hdmi_audio': 'dolby'})[0], 200)
            sync.assert_called_once_with(self.c.menu.viewing)
        with patch.object(wi.hf, 'sync_audio_mode', side_effect=OSError('read only')):
            self.assertEqual(self.post('live', {'hdmi_audio': 'pcm'})[0], 502)
        self.assertEqual(self.c.menu.viewing.hdmi_audio, 'dolby')

    def test_airplay_settings_share_the_tv_store(self):
        self.c.airplay = Mock()
        self.c.airplay.status.return_value = ('ready', '')
        self.c.airplay.paired.return_value = []
        with patch.object(wi.hf, 'airplay_name', return_value='phoenix'):
            data = self.get('airplay')[1]
            self.assertEqual((data['enabled'], data['picture'], data['name'], data['state']), (False, 'balanced', 'phoenix', 'ready'))
            body = {'airplay_enabled': True, 'airplay_pin': True, 'airplay_picture': 'low', 'airplay_audio_delay_ms': -80}
            self.assertEqual(self.post('airplay', body)[0], 200)
            data = self.get('airplay')[1]
        self.assertEqual((data['enabled'], data['pin'], data['picture'], data['audio_delay_ms']), (True, True, 'low', -80))
        self.assertTrue(self.c.menu.viewing.airplay_enabled)
        for body in ({'airplay_enabled': 1}, {'airplay_picture': 'fast'}, {'airplay_audio_delay_ms': 501},
                     {'airplay_audio_delay_ms': '10'}, {'name': 'x'}, {}):
            with self.subTest(body=body):
                self.assertEqual(self.post('airplay', body)[0], 400)
        self.assertEqual(self.c.menu.viewing.airplay_audio_delay_ms, -80)
        self.c.airplay.paired.return_value = [{'name': 'Test iPhone', 'model': 'iPhone15,2'}]
        self.assertEqual(self.get('airplay')[1]['paired'], [{'name': 'Test iPhone', 'model': 'iPhone15,2'}])
        self.c.airplay.forget_paired.return_value = 1
        status, reply = self.post('airplay', {'forget_paired': True})[:2]
        self.assertEqual((status, reply['message']), (200, 'Forgot 1 phone.'))
        self.c.airplay.forget_paired.assert_called_once_with()
        for body in ({'forget_paired': False}, {'forget_paired': True, 'airplay_pin': True}):
            with self.subTest(body=body):
                self.assertEqual(self.post('airplay', body)[0], 400)

    def test_channels_include_disabled_and_invalidate_tv_cache(self):
        channels = [{'uuid': wi.CHANNEL, 'name': 'Nine', 'number': 9, 'enabled': False}]
        original = self.api.rows
        def rows(path, **kw):
            if path == 'channel/grid':
                self.assertEqual(kw.get('all'), 1)
                return channels
            return original(path, **kw)
        with patch.object(self.api, 'rows', side_effect=rows), patch.object(self.c.menu, 'channel_changed') as changed:
            self.assertFalse(self.get('channels')[1]['channels'][0]['enabled'])
            self.assertEqual(self.post('channels', {'action': 'enable', 'uuid': wi.CHANNEL, 'enabled': True})[0], 200)
            changed.assert_called_once_with(wi.CHANNEL, True)
            self.assertEqual(self.post('channels', {'action': 'enable', 'uuid': wi.RECORDING, 'enabled': True})[0], 400)
            self.assertEqual(self.post('channels', {'action': 'enable', 'uuid': wi.CHANNEL, 'enabled': 'false'})[0], 400)
        node = json.loads(self.api.calls[-1][1]['node'])
        self.assertEqual(node, {'uuid': wi.CHANNEL, 'enabled': True})

    def test_backend_refusal_does_not_notify_channel_change(self):
        with patch.object(self.api, 'call', return_value={'error': 'denied'}), patch.object(self.c.menu, 'channel_changed') as changed:
            self.assertEqual(self.post('channels', {'action': 'enable', 'uuid': wi.CHANNEL, 'enabled': False})[0], 400)
            changed.assert_not_called()

    def test_rescan_requires_confirmation_and_preserves_recording_guard(self):
        self.c.setup = Mock()
        self.api.existing = [{'sched_status': 'recording', 'start': 1}]
        self.assertEqual(self.post('channels', {'action': 'scan'})[0], 400)
        self.assertEqual(self.post('channels', {'action': 'scan', 'confirm': True})[0], 400)
        self.c.setup.begin_rescan.assert_not_called()
        with patch.object(self.c.menu, 'scan_channels') as scan:
            self.assertEqual(self.post('channels', {'action': 'scan', 'confirm': True})[0], 200)
            scan.assert_called_once()
            self.c.scan_requested = True
            self.assertEqual(self.post('channels', {'action': 'scan', 'confirm': True})[0], 400)
            scan.assert_called_once()

    def test_scan_commands_refuse_stale_status_and_use_shared_setup(self):
        self.c.setup = Mock(rescan=True)
        self.c.setup.view.return_value = {'state': 'running'}
        self.assertEqual(self.post('channels', {'action': 'scan-done'})[0], 400)
        self.assertEqual(self.post('channels', {'action': 'scan-stop'})[0], 200)
        self.c.setup.action.assert_called_once_with('OK')

    def test_epg_feed_mode_interval_and_mapping_share_the_store(self):
        data = self.get('epg')[1]
        feed = data['feeds'][0]
        self.assertEqual(self.post('epg', {'feed': feed['id'], 'mode': 'supplement', 'hours': 6})[0], 200)
        store = self.c.menu.epg_settings.store
        self.assertEqual(store.config()['url'], feed['url'])
        (self.base/'xmltv-catalogue.json').write_text(json.dumps({'source.one': ['Nine']}))
        self.assertEqual(self.post('epg', {'channel': wi.CHANNEL, 'source': 'source.one'})[0], 200)
        self.assertEqual(store.config()['mapping'], {wi.CHANNEL: 'source.one'})
        self.assertEqual(self.post('epg', {'channel': wi.CHANNEL, 'source': None})[0], 200)
        self.assertEqual(store.config()['mapping'], {})
        self.assertEqual(self.post('epg', {'action': 'refresh'})[0], 200)
        self.assertTrue((self.base/'xmltv-request.json').exists())

    def test_epg_rejects_unlisted_feeds_modes_and_sources(self):
        for body in ({'feed': 'https://example.org/epg'}, {'mode': 'bad'}, {'hours': True},
                     {'hours': 1}, {'channel': wi.CHANNEL, 'source': 'unknown'}, {'mode': 'only'}):
            self.assertEqual(self.post('epg', body)[0], 400, body)
        self.assertFalse((self.base/'xmltv.json').exists())

    def test_recording_defaults_accept_only_advertised_editable_choices(self):
        api = recordings.RecordingAPI()
        self.server.api = self.c.menu.api = api
        data = self.get('recording')[1]
        self.assertEqual(len(data['fields']), 5)
        self.assertEqual(self.post('recording', {'pre-extra-time': 37})[0], 200)
        self.assertEqual(self.post('recording', {'pre-extra-time': 12345})[0], 400)
        self.assertEqual(self.post('recording', {'storage': '/tmp'})[0], 400)
        api.props[recordings.PROFILE][0]['rdonly'] = True
        self.assertEqual(self.post('recording', {'removal-days': 37})[0], 400)
        api.reject = True
        self.assertEqual(self.post('recording', {'pre-extra-time': 0})[0], 400)

    def test_network_uses_tool_validation_and_never_applies_failed_save(self):
        n = self.c.menu.network_settings
        with patch.object(n, 'saved', return_value={'ethernet': {'mode': 'dhcp'}, 'wifi': {'mode': 'dhcp'}}), \
             patch.object(n, 'tool', return_value={'ok': False, 'message': 'Invalid IP address'}) as tool, \
             patch.object(n, 'apply', return_value=True) as apply:
            body = {'interface': 'ethernet', 'settings': {'mode': 'static', 'address': 'bad'}}
            self.assertEqual(self.post('network', body)[0], 400)
            apply.assert_not_called()
            tool.return_value = {'ok': True}
            self.assertEqual(self.post('network', body)[0], 200)
            apply.assert_called_once_with('ethernet')
            saved = json.loads(tool.call_args.kwargs['data'])
            self.assertEqual(saved['wifi'], {'mode': 'dhcp'})
        self.assertEqual(self.post('network', {'interface': 'shell', 'settings': {}})[0], 400)

    def test_network_snapshot_filters_saved_secrets_and_wifi_failures_are_reported(self):
        n, w = self.c.menu.network_settings, self.c.menu.wifi_settings
        with patch.object(n, 'saved', return_value={'ethernet': {'mode': 'dhcp', 'password': 'secret'}}), \
             patch.object(n, 'status', return_value={}), patch.object(w, 'hardware', return_value=True), \
             patch.object(w, 'tool', side_effect=[{'ok': False, 'message': 'No saved Wi-Fi'}, {'ok': True}, {'ok': False}]):
            self.assertNotIn('secret', json.dumps(self.get('network')[1]))
            self.assertEqual(self.post('wifi', {'action': 'import'})[0], 400)
            self.assertEqual(self.post('wifi', {'action': 'on'})[0], 400)

    def test_updates_report_installed_build_independently_of_old_session(self):
        u = self.c.menu.update_settings
        u.phase, u.target = 'confirmed', '2026.12.31-build71'
        u.message = 'Phoenix 2026.12.31-build71 is installed and running.'
        u.rollback_available = True
        frontend = self.base/'frontend'
        frontend.mkdir()
        (frontend/'version.txt').write_text('2027.01.01-build74\n')
        with patch.object(wi.web, 'FRONTEND', frontend):
            data = self.get('updates')[1]
        self.assertEqual(data['installed'], '2027.01.01-build74')
        self.assertEqual(data['message'], 'Phoenix 2027.01.01-build74 is installed and running.')
        self.assertEqual(data['target'], '2026.12.31-build71')
        self.assertTrue(data['rollback'])
        with patch.object(wi.web, 'FRONTEND', frontend/'missing'):
            data = self.get('updates')[1]
        self.assertEqual(data['installed'], '')
        self.assertNotIn('build71', data['message'])

    def test_update_actions_preserve_phase_confirmation_and_worker(self):
        u = self.c.menu.update_settings
        with patch.object(u, 'start') as start:
            self.assertEqual(self.post('updates', {'action': 'download'})[0], 400)
            self.assertEqual(self.post('updates', {'action': 'check'})[0], 200)
            start.assert_called_with(u.check)
            u.phase = 'ready'
            self.assertEqual(self.post('updates', {'action': 'install'})[0], 400)
            self.assertEqual(self.post('updates', {'action': 'install', 'confirm': True})[0], 200)
            with patch.object(u, 'install') as install:
                start.call_args.args[0]()
                install.assert_called_once_with(False)
            u.busy = True
            self.assertEqual(self.post('updates', {'action': 'check'})[0], 400)
            self.assertTrue(self.get('updates')[1]['busy'])

    def test_power_is_confirmed_and_delayed_until_response(self):
        with patch.object(wi.web.threading, 'Timer') as timer, patch.object(self.c.menu, 'restart') as restart:
            self.assertEqual(self.post('power', {'action': 'restart'})[0], 400)
            self.assertEqual(self.post('power', {'action': 'restart', 'confirm': True})[0], 200)
            restart.assert_not_called()
            self.assertEqual(self.post('power', {'action': 'restart', 'confirm': True})[0], 400)
            timer.call_args.args[1]()
            restart.assert_called_once()
        self.assertEqual(self.post('remote-control', {'action': 'rebind'})[0], 400)


if __name__ == '__main__':
    unittest.main()
