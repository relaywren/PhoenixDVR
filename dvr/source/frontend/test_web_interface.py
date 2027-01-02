"""Web interface on port 80 (rootfs/usr/local/sbin/phoenix-web.py) and its controller hooks."""
import http.client
import importlib.util
import json
import tempfile
import threading
import time
from datetime import timezone
import unittest
from pathlib import Path
from unittest.mock import patch

import test_frontend  # registers the controller module as 'frontend'
from test_frontend import FakeAPI, CHANNEL, RECORDING
import html_frontend as hf

WEB_FILE = Path(__file__).resolve().parents[1]/'boot/rootfs/usr/local/sbin/phoenix-web.py'
spec = importlib.util.spec_from_file_location('phoenix_web', WEB_FILE)
web = importlib.util.module_from_spec(spec)
spec.loader.exec_module(web)


class WebAPI(FakeAPI):
    """FakeAPI plus the guide window, search and status calls the web pages use."""

    def __init__(self):
        super().__init__()
        now = int(time.time())
        self.event = {'eventId': 123, 'channelUuid': CHANNEL, 'start': now - 600, 'stop': now + 1200,
                      'title': 'News', 'summary': 'Tonight\x07 <b>', 'serieslinkUri': 'crid://news'}

    def rows(self, path, **kwargs):
        if path == 'epg/events/grid':
            return [self.event]
        return super().rows(path, **kwargs)

    def call(self, path, params=None, post=False):
        self.calls.append((path, params, post))
        if path in ('epg/events/grid', 'epg/events/load'):
            return {'entries': [self.event]}
        if path == 'status/inputs':
            return {'entries': [{'input': 'Tuner 1', 'stream': 'Nine', 'subs': 1, 'signal': 52428, 'signal_scale': 1}]}
        if path == 'status/subscriptions':
            return {'entries': []}
        return {'uuid': RECORDING}


class Base(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        for target in ('frontend.when', 'html_frontend.clock'):
            p = patch(target, lambda *a: 'MON 10 12:00')
            p.start(); self.addCleanup(p.stop)
        zone = patch.object(hf.native, 'local_zone', lambda: timezone.utc)   # no tzdata needed
        zone.start(); self.addCleanup(zone.stop)
        self.api = WebAPI()
        self.c = hf.Controller(hf.native.Menu(self.api, 'c' * 32))


class ControllerHookTests(Base):
    def test_remote_presses_queue_for_the_page_and_unknown_keys_are_refused(self):
        self.assertEqual(self.c.remote_wait(0.01), [])
        self.c.remote_press('UP'); self.c.remote_press('D7')
        self.assertEqual(self.c.remote_wait(0.01), ['UP', 'D7'])
        with self.assertRaises(ValueError):
            self.c.remote_press('SHUTDOWN')
        for _ in range(hf.REMOTE_QUEUE + 5):
            self.c.remote_press('DOWN')
        self.assertEqual(len(self.c.remote_wait(0.01)), hf.REMOTE_QUEUE)

    def test_remote_wait_wakes_on_a_press(self):
        got = []
        waiter = threading.Thread(target=lambda: got.extend(self.c.remote_wait(5)))
        waiter.start()
        time.sleep(0.05)
        self.c.remote_press('OK')
        waiter.join(2)
        self.assertEqual(got, ['OK'])

    def test_pairing_code_shows_in_the_view_but_not_in_standby(self):
        revision = self.c.revision
        self.assertTrue(self.c.show_pairing('123456', 60))
        self.assertGreater(self.c.revision, revision)
        self.assertEqual(self.c.view()['pairing']['code'], '123456')
        self.c.show_pairing('', 0)
        self.assertNotIn('pairing', self.c.view())
        self.c.standby = True
        self.assertFalse(self.c.show_pairing('123456', 60))
        self.assertNotIn('pairing', self.c.view())

    def test_watch_from_the_menu_starts_the_channel(self):
        self.c.menu.enter('settings')
        self.assertEqual(self.c.web_watch('/stream/channel/' + CHANNEL + '?profile=pass', {'channelUuid': CHANNEL}),
                         'Playing on the TV')
        self.assertEqual(self.c.take_playback(), ('/stream/channel/' + CHANNEL + '?profile=pass', False, None))
        self.assertEqual(self.c.menu.page, 'home')

    def test_watch_while_watching_live_changes_channel(self):
        other = 'd' * 32
        self.c.web_watch('/stream/channel/' + CHANNEL + '?profile=pass', {'channelUuid': CHANNEL})
        self.c.web_watch('/stream/channel/' + other + '?profile=pass', {'channelUuid': other})
        self.assertTrue(self.c.interrupt.is_set())
        self.assertEqual(self.c.next_play[0], '/stream/channel/' + other + '?profile=pass')

    def test_watch_a_recording_and_stop(self):
        self.c.web_watch('/dvrfile/' + RECORDING, {'uuid': RECORDING, 'title': 'Recording'})
        self.assertEqual(self.c.take_playback()[0], '/dvrfile/' + RECORDING)
        self.assertTrue(self.c.web_stop())
        self.assertTrue(self.c.interrupt.is_set())
        self.c.finish_playback()
        self.assertFalse(self.c.web_stop())

    def test_watch_refuses_standby_and_odd_streams(self):
        with self.assertRaises(ValueError):
            self.c.web_watch('/stream/../../etc', {})
        self.c.standby = True
        self.assertIn('standby', self.c.web_watch('/stream/channel/' + CHANNEL + '?profile=pass', {}))
        self.assertIsNone(self.c.take_playback())

    def test_missing_module_does_not_stop_the_menu(self):
        self.assertIsNone(hf.start_web(self.c, Path(tempfile.gettempdir())/'no-such-phoenix-web.py'))


class HostTests(unittest.TestCase):
    def test_only_addresses_and_the_box_name_are_accepted(self):
        names = {'phoenix', 'phoenix.local'}
        for host in ('192.168.1.20', '192.168.1.20:80', '[fe80::1]:80', 'phoenix', 'PHOENIX.local:80'):
            self.assertTrue(web.host_allowed(host, names), host)
        for host in ('', 'evil.example', 'phoenix.evil.example', 'localhost.evil', None):
            self.assertFalse(web.host_allowed(host, names), host)


class ServerTests(Base):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.devices = web.Devices(Path(folder.name)/'web-devices.json')
        self.server = web.WebServer(self.c, hf.native, port=0, devices=self.devices, address='127.0.0.1')
        self.server.names = {'phoenix'}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.cookie = ''

    def req(self, method, path, body=None, host='192.0.2.5', headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_address[1], timeout=5)
        sent = {'Host': host}
        if body is not None:
            sent.update({'Content-Type': 'application/json', 'X-Phoenix': '1'})
        if self.cookie:
            sent['Cookie'] = 'phoenix_web=' + self.cookie
        sent.update(headers or {})
        conn.request(method, path, None if body is None else json.dumps(body), sent)
        reply = conn.getresponse()
        data = reply.read()
        conn.close()
        try:
            data = json.loads(data)
        except ValueError:
            pass
        return reply.status, data, reply

    def pair(self):
        self.assertTrue(self.req('POST', '/api/pair/start', {})[1]['ok'])
        code = self.c.pairing()
        self.assertRegex(code, r'^\d{6}$')
        status, data, reply = self.req('POST', '/api/pair', {'code': code, 'name': 'Test phone'})
        self.assertTrue(data['ok'])
        cookie = reply.getheader('Set-Cookie')
        self.assertIn('HttpOnly', cookie); self.assertIn('SameSite=Strict', cookie)
        self.cookie = cookie.split(';')[0].split('=', 1)[1]
        self.assertEqual(self.c.pairing(), '')   # the code leaves the TV once used

    def test_missing_picture_is_404_not_a_service_error(self):
        import urllib.error
        self.pair()
        def gone(number):
            raise urllib.error.HTTPError('/imagecache/' + number, 404, 'Not Found', {}, None)
        with patch.object(self.c.guide, 'image_bytes', gone):
            status, data, _ = self.req('GET', '/api/img/96')
        self.assertEqual(status, 404)
        self.assertEqual(data['message'], 'No picture')

    def test_page_is_served_but_data_needs_pairing(self):
        status, page, reply = self.req('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn(b'Show a code on the TV', page)
        self.assertIn("frame-ancestors 'none'", reply.getheader('Content-Security-Policy'))
        self.assertEqual(self.req('GET', '/api/session')[1]['paired'], False)
        for path in ('/api/now', '/api/recordings', '/api/status', '/media/playlist.m3u'):
            self.assertEqual(self.req('GET', path)[0], 401, path)
        self.assertEqual(self.req('POST', '/api/key', {'key': 'UP'})[0], 401)
        self.assertEqual(self.c.remote_wait(0.01), [])

    def test_dns_rebinding_and_cross_site_posts_are_refused(self):
        self.assertEqual(self.req('GET', '/', host='evil.example')[0], 403)
        self.assertEqual(self.req('POST', '/api/pair/start', {}, host='evil.example')[0], 403)
        self.pair()
        conn_headers = {'X-Phoenix': ''}
        self.assertEqual(self.req('POST', '/api/key', {'key': 'UP'}, headers=conn_headers)[0], 403)
        self.assertEqual(self.req('POST', '/api/key', {'key': 'UP'}, headers={'Origin': 'http://evil.example'})[0], 403)
        self.assertEqual(self.c.remote_wait(0.01), [])

    def test_wrong_codes_run_out(self):
        self.req('POST', '/api/pair/start', {})
        code = self.c.pairing()
        wrong = '%06d' % ((int(code) + 1) % 1000000)
        for _ in range(web.PAIR_TRIES):
            self.assertFalse(self.req('POST', '/api/pair', {'code': wrong})[1]['ok'])
        self.assertFalse(self.req('POST', '/api/pair', {'code': code})[1]['ok'])
        self.assertEqual(self.c.pairing(), '')

    def test_paired_device_uses_remote_guide_and_recordings(self):
        self.pair()
        self.assertTrue(self.req('GET', '/api/session')[1]['paired'])
        self.assertTrue(self.req('POST', '/api/key', {'key': 'MENU'})[1]['ok'])
        self.assertEqual(self.c.remote_wait(0.01), ['MENU'])
        self.assertEqual(self.req('POST', '/api/key', {'key': 'REBOOT'})[0], 400)
        now = self.req('GET', '/api/now')[1]
        self.assertEqual(now['channels'][0]['number'], '9')
        self.assertEqual(now['channels'][0]['now']['title'], 'News')
        self.assertNotIn('\x07', now['channels'][0]['now']['desc'])
        guide = self.req('GET', '/api/guide?channel=' + CHANNEL + '&day=1')[1]
        self.assertEqual(guide['events'][0]['id'], 123)
        self.assertEqual(self.req('GET', '/api/guide?channel=../x&day=1')[0], 400)
        found = self.req('GET', '/api/search?q=News')[1]
        self.assertEqual(found['events'][0]['channel_name'], 'Nine')
        recordings = self.req('GET', '/api/recordings')[1]
        self.assertEqual(recordings['finished'][0]['uuid'], RECORDING)
        slots = [{'tuner': 1, 'state': 'streaming', 'mode': 'mux', 'live': 0, 'frequency': 191625000,
                  'strength': 62, 'quality': 48}, {'tuner': 2, 'state': 'idle', 'mode': 'service', 'live': 0,
                  'frequency': 0, 'strength': None, 'quality': None}]
        with patch.object(hf, 'manager_tuners', return_value=slots):
            status = self.req('GET', '/api/status')[1]
        self.assertEqual(status['tuners'][0], {'name': 'Tuner 1', 'state': 'streaming', 'use': 'Recording or streaming',
                                               'frequency': 191.625, 'strength': 62, 'quality': 48})
        self.assertEqual(status['tuners'][1]['name'], 'Tuner 2 (live TV)')
        self.assertIsNone(status['tuners'][1]['strength'])
        with patch.object(hf, 'manager_tuners', return_value=None):
            self.assertIsNone(self.req('GET', '/api/status')[1]['tuners'])
        self.assertFalse(status['tv']['standby'])

    def test_live_transport_uses_pairing_and_queues_on_the_current_session(self):
        self.assertEqual(self.req('POST', '/api/key', {'key':'MUTE'})[0], 401)
        self.pair()
        self.assertEqual(self.req('POST', '/api/key', {'key':'PLAY_PAUSE'})[0], 400)
        self.c.web_watch('/stream/channel/' + CHANNEL + '?profile=pass', {'name':'News'})
        for key in hf.WEB_TRANSPORT_KEYS:
            self.assertTrue(self.req('POST', '/api/key', {'key':key})[1]['ok'])
        self.assertEqual(self.c.web_transport, list(hf.WEB_TRANSPORT_KEYS))
        self.assertEqual(self.c.remote_wait(0.01), [])
        self.c.menu.viewing.save(hdmi_audio='dolby')
        code, data, _ = self.req('POST', '/api/key', {'key':'MUTE'})
        self.assertEqual(code, 400)
        self.assertIn('Passthrough', data['message'])

    def test_recording_transport_is_paired_and_accepts_all_controls_except_go_live(self):
        self.assertEqual(self.req('POST', '/api/key', {'key': 'PLAY_PAUSE'})[0], 401)
        self.pair()
        local = ('/media/recordings/show.ts', '/media/index/show.nav')
        with patch.object(hf, 'local_recording', return_value=local):
            self.c.web_watch('/dvrfile/' + RECORDING, {})
        keys = [k for k in hf.WEB_TRANSPORT_KEYS if k != 'LIVE']
        for key in keys:
            self.assertTrue(self.req('POST', '/api/key', {'key': key})[1]['ok'])
        self.assertEqual(self.c.web_transport, keys)
        self.assertEqual(self.c.remote_wait(0.01), [])
        code, data, _ = self.req('POST', '/api/key', {'key': 'LIVE'})
        self.assertEqual(code, 400)
        self.assertIn('only during live TV', data['message'])
        self.assertTrue(self.req('POST', '/api/key', {'key': 'STOP'})[1]['ok'])
        self.assertEqual(self.c.web_transport, [])
        self.assertEqual(self.req('POST', '/api/key', {'key': 'PLAY_PAUSE'})[0], 400)

    def test_record_and_watch_from_the_web(self):
        self.pair()
        self.api.event['start'] = int(time.time()) + 60
        data = self.req('POST', '/api/record', {'channel': CHANNEL, 'event': 123})[1]
        self.assertEqual(data['message'], 'Recording scheduled')
        self.assertIn(('dvr/entry/create_by_event', {'event_id': 123, 'config_uuid': 'c' * 32}, True), self.api.calls)
        self.assertTrue(self.req('POST', '/api/watch', {'channel': CHANNEL})[1]['ok'])
        self.assertEqual(self.c.take_playback()[0], '/stream/channel/' + CHANNEL + '?profile=pass')

    def test_delete_refuses_the_recording_playing_on_the_tv(self):
        self.pair()
        self.c.web_watch('/dvrfile/' + RECORDING, {'uuid': RECORDING})
        data = self.req('POST', '/api/recordings/delete', {'uuid': RECORDING})[1]
        self.assertFalse(data['ok'])
        self.assertNotIn('dvr/entry/remove', [c[0] for c in self.api.calls])
        self.c.finish_playback()
        self.assertTrue(self.req('POST', '/api/recordings/delete', {'uuid': RECORDING})[1]['ok'])
        self.assertIn('dvr/entry/remove', [c[0] for c in self.api.calls])

    def test_playlist_media_key_and_forgetting_a_device(self):
        self.pair()
        status, playlist, reply = self.req('GET', '/media/playlist.m3u')
        text = playlist.decode() if isinstance(playlist, bytes) else playlist
        self.assertTrue(text.startswith('#EXTM3U'))
        link = next(line for line in text.splitlines() if line.startswith('http://'))
        self.assertIn('/media/channels/' + CHANNEL + '.ts?k=', link)
        key = link.split('?k=')[1]
        cookie, self.cookie = self.cookie, ''
        self.assertEqual(self.req('GET', '/media/playlist.m3u?k=' + key)[0], 200)
        self.assertEqual(self.req('GET', '/media/playlist.m3u?k=' + key[:-1] + 'x')[0], 401)
        self.assertEqual(self.req('GET', '/api/status?k=' + key)[0], 401)   # media keys are for media only
        self.cookie = cookie
        stored = Path(self.devices.path).read_text()
        self.assertNotIn(self.cookie, stored)
        self.assertTrue(self.req('POST', '/api/devices/forget', {})[1]['ok'])
        self.assertEqual(self.req('GET', '/api/status')[0], 401)
        self.cookie = ''
        self.assertEqual(self.req('GET', '/media/playlist.m3u?k=' + key)[0], 401)

    def test_watch_in_vlc_links_carry_the_media_key(self):
        self.assertEqual(self.req('GET', '/api/session')[1]['media_key'], '')
        self.assertEqual(self.req('GET', '/media/watch.m3u?channel=' + CHANNEL)[0], 401)
        self.pair()
        key = self.req('GET', '/api/session')[1]['media_key']
        self.assertTrue(key)
        status, body, reply = self.req('GET', '/media/watch.m3u?channel=' + CHANNEL + '&title=9%20Nine%2C%20HD')
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertEqual(text.splitlines()[1], '#EXTINF:-1,9 Nine  HD')
        self.assertEqual(text.splitlines()[2].split('?k=')[1], key)
        self.assertIn('/media/channels/' + CHANNEL + '.ts', text)
        self.assertIn('attachment; filename="9 Nine  HD.m3u"', reply.getheader('Content-Disposition'))
        text = self.req('GET', '/media/watch.m3u?recording=' + 'c' * 32)[1].decode()
        self.assertIn('/media/recordings/' + 'c' * 32 + '.ts?k=' + key, text)
        self.assertEqual(self.req('GET', '/media/watch.m3u?channel=../x')[0], 400)

    def test_delete_refuses_a_recording_queued_to_play_on_the_tv(self):
        self.pair()
        self.c.web_watch('/stream/channel/' + CHANNEL + '?profile=pass', {'channelUuid': CHANNEL})
        self.c.web_watch('/dvrfile/' + RECORDING, {'uuid': RECORDING})
        self.assertEqual(self.c.next_play[0], '/dvrfile/' + RECORDING)
        data = self.req('POST', '/api/recordings/delete', {'uuid': RECORDING})[1]
        self.assertFalse(data['ok'])
        self.assertNotIn('dvr/entry/remove', [c[0] for c in self.api.calls])


class PageTests(unittest.TestCase):
    def test_menu_page_takes_web_remote_keys_and_shows_the_code(self):
        page = (Path(__file__).with_name('menu.html')).read_text(encoding='utf-8')
        self.assertIn("xhr.open('GET', '/api/remote', true);", page)
        self.assertIn('window.setTimeout(pollRemote, 500);', page)
        self.assertIn('renderPair(view);', page)
        self.assertIn("document.addEventListener('keydown', onKey, true);", page)
        for name in hf.REMOTE_KEYS:
            if not name.startswith('D'):
                self.assertIn(name + ':', page, name)

    def test_web_page_names_only_known_remote_keys(self):
        import re
        names = set(re.findall(r"k\('([A-Z0-9_]+)'", web.PAGE)) - {'D'}   # digits are built as 'D' + n
        self.assertTrue(names)
        self.assertLessEqual(names, set(hf.REMOTE_KEYS + hf.WEB_TRANSPORT_KEYS))


if __name__ == '__main__':
    unittest.main()
