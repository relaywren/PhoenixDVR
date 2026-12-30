import http.client
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_frontend  # registers the controller module as 'frontend'
from test_frontend import FakeAPI, CHANNEL, RECORDING
import html_frontend as hf


class FakeProcess:
    count = 0

    def __init__(self, log, name, exits_after=None):
        FakeProcess.count += 1
        self.pid, self.log, self.name = FakeProcess.count, log, name
        self.returncode, self.polls, self.exits_after = None, 0, exits_after

    def poll(self):
        self.polls += 1
        if self.returncode is None and self.exits_after is not None and self.polls >= self.exits_after:
            self.returncode = 0
            self.log.append(self.name + ' exited')
        return self.returncode


class Base(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        for target in ('frontend.when', 'html_frontend.clock'):
            p = patch(target, lambda *a: 'MON 10 12:00')
            p.start(); self.addCleanup(p.stop)
        self.api = FakeAPI()
        self.c = hf.Controller(hf.native.Menu(self.api, 'c' * 32))

    def cmd(self, name):
        return self.c.command(self.c.revision, name)


class ControllerTests(Base):
    def test_update_progress_and_completion_are_available_without_another_keypress(self):
        updates = self.c.menu.update_settings
        self.c.menu.enter('updates')
        updates.busy, updates.job, updates.started_at = True, 'check', hf.time.monotonic()
        initial = self.c.view()
        self.assertTrue(initial['update_busy'])
        self.assertIn('Checking GitHub', initial['status'])
        updates.busy = False
        updates.set('current', 'No newer standalone update package found.')
        complete = self.c.view()
        self.assertEqual(complete['revision'], initial['revision'])
        self.assertFalse(complete['update_busy'])
        self.assertIn('No newer', complete['status'])
        self.assertIn('Check again', complete['rows'])

    def test_clock_and_startup_failure_are_visible_on_home(self):
        with patch.object(hf.Path, 'read_text', side_effect=OSError), patch.object(hf.time, 'time', return_value=10):
            self.assertIn('Clock not set', self.c.view()['status'])
        with patch.object(hf.Path, 'read_text', return_value='TUNER_START_FAILED\n'):
            self.assertIn('Tuner startup failed', self.c.view()['status'])
        with patch.object(hf.Path, 'read_text', side_effect=['RUNNING', 'APPROXIMATE']):
            self.assertIn('approximately', self.c.view()['status'])

    def test_device_info_view_refreshes_ip_after_network_changes(self):
        self.c.menu.enter('settings')
        with patch.object(hf.native, 'device_info', return_value=[('Phoenix version: test', None), ('IP address: 192.0.2.8', None)]) as info:
            view = self.cmd('OK')
            self.assertEqual(view['page'], 'device-info')
            self.assertEqual(view['rows'][1], 'IP address: 192.0.2.8')
            info.return_value = [('Phoenix version: test', None), ('IP address: 192.0.2.9', None)]
            self.assertEqual(self.c.view()['rows'][1], 'IP address: 192.0.2.9')
        self.assertIn('Back', view['status'])
        self.assertEqual(self.cmd('BACK')['page'], 'settings')

    def test_view_is_bounded_and_clean(self):
        self.c.menu.title = 'Title\nINJECT\x1b[2J'
        view = self.c.view()
        self.assertNotIn('\n', view['title']); self.assertNotIn('\x1b', view['title'])
        self.assertEqual(view['rows'][0], 'Live TV')
        self.assertLessEqual(len(view['rows']), hf.ROWS)
        json.dumps(view)

    def test_stale_revision_ignored(self):
        old = self.c.revision
        self.cmd('DOWN')
        self.c.command(old, 'DOWN')
        self.assertEqual(self.c.menu.selection, 1)

    def test_unknown_command_rejected(self):
        with self.assertRaises(ValueError):
            self.c.command(self.c.revision, 'SHUTDOWN')

    def test_live_selection_requests_playback_and_blocks_input(self):
        self.cmd('OK'); view = self.cmd('OK')
        self.assertTrue(view['playback'])
        self.assertEqual(self.c.take_playback(), ('/stream/channel/' + CHANNEL + '?profile=pass', False, None))
        self.assertTrue(self.c.wake.is_set())
        self.cmd('BACK')
        self.assertEqual(self.c.menu.page, 'live')
        self.c.finish_playback()
        view = self.c.view()
        self.assertFalse(view['playback']); self.assertEqual(view['status'], 'Playback finished')
        self.cmd('BACK'); self.assertEqual(self.c.menu.page, 'home')

    def test_action_error_reported_not_raised(self):
        self.api.rows = lambda *a, **k: (_ for _ in ()).throw(OSError('offline'))
        view = self.cmd('OK')
        self.assertIn('OSError', view['status']); self.assertEqual(view['page'], 'home')


class RunnerTests(Base):
    def make(self, player_exits=3, browser_exits=None):
        log, stop, tokens = [], threading.Event(), {}
        seen = {}

        def browser():
            log.append('browser start')
            return FakeProcess(log, 'browser', browser_exits)

        def player(url, active):
            path = url[len('http://127.0.0.1:9992'):]
            seen['stream'], seen['active'] = tokens[path], active
            log.append('player start')
            return FakeProcess(log, 'player', player_exits)

        def stop_browser(p):
            if p is not None:
                log.append('browser stop'); p.returncode = -15
            return p and p.returncode

        runner = hf.Runner(self.c, browser, player, stop, tokens, stop_browser=stop_browser,
                           stop_player=lambda p: None, settle=0)
        return runner, log, stop, tokens, seen

    def test_playback_hands_over_and_returns_to_menu(self):
        runner, log, stop, tokens, seen = self.make()
        self.c.menu.enter('recordings')
        self.c.menu.command('OK')  # open show folder
        self.cmd('OK')
        t = threading.Thread(target=runner.run); t.start()
        for _ in range(100):
            if log.count('browser start') == 2:
                break
            stop.wait(0.05)
        stop.set(); t.join(5)
        self.assertEqual(log[:5], ['browser start', 'browser stop', 'player start', 'player exited',
                                   'browser start'])
        self.assertEqual(seen['stream'], '/dvrfile/' + RECORDING)
        self.assertFalse(seen['active'])
        self.assertEqual(tokens, {})
        self.assertEqual(self.c.view()['status'], 'Playback finished')
        self.assertIsNone(self.c.take_playback())
        self.assertEqual(log[-1], 'browser stop')

    def test_browser_crash_relaunches_then_gives_up(self):
        runner, log, stop, *_ = self.make(browser_exits=1)
        with patch.object(stop, 'wait', lambda t=None: False):
            with self.assertRaises(RuntimeError):
                runner.run()
        self.assertEqual(log.count('browser start'), 4)


class ServerTests(Base):
    def setUp(self):
        super().setUp()
        self.server = hf.MenuServer(self.c, '<p>__MENU_TOKEN__</p>', port=0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close); self.addCleanup(self.server.shutdown)

    def req(self, method, path, body=None, token=None, host=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        headers = {'Host': host or f'127.0.0.1:{self.port}'}
        if token: headers['X-Menu-Token'] = token
        data = json.dumps(body).encode() if body is not None else None
        if data: headers['Content-Type'] = 'application/json'
        conn.request(method, path, data, headers)
        r = conn.getresponse(); out = r.status, r.read(); conn.close()
        return out

    def test_page_carries_token(self):
        status, body = self.req('GET', '/')
        self.assertEqual(status, 200); self.assertIn(self.c.token.encode(), body)

    def test_command_requires_token_and_host(self):
        body = {'revision': self.c.revision, 'command': 'DOWN'}
        self.assertEqual(self.req('POST', '/api/command', body)[0], 403)
        self.assertEqual(self.req('POST', '/api/command', body, 'x' * 32)[0], 403)
        self.assertEqual(self.req('POST', '/api/command', body, self.c.token, 'evil.example:80')[0], 403)
        self.assertEqual(self.c.menu.selection, 0)
        status, out = self.req('POST', '/api/command', body, self.c.token)
        self.assertEqual(status, 200); self.assertEqual(json.loads(out)['selected'], 1)

    def test_bad_body_rejected(self):
        self.assertEqual(self.req('POST', '/api/command', {'command': 'OK'}, self.c.token)[0], 400)
        self.assertEqual(self.req('POST', '/api/command', {'revision': 1, 'command': 'X'}, self.c.token)[0], 400)

    def test_key_log(self):
        with patch('builtins.print') as p:
            self.assertEqual(self.req('POST', '/api/key', {'code': 213, 'key': 'Go<Back>'}, self.c.token)[0], 200)
        p.assert_called_with('HTML_KEY CODE=213 KEY=GoBack', flush=True)

    def test_fonts_served_from_whitelist_only(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory/'Texta-Medium.ttf').write_bytes(b'font-route-fixture')
            with patch.object(hf, 'FONT_DIR', directory):
                status, body = self.req('GET', '/fonts/Texta-Medium.ttf')
                self.assertEqual(status, 200)
                self.assertEqual(body, (hf.FONT_DIR/'Texta-Medium.ttf').read_bytes())
                self.assertEqual(self.req('GET', '/fonts/../html_frontend.py')[0], 404)
                self.assertEqual(self.req('GET', '/fonts/Other.ttf')[0], 404)
                self.assertEqual(self.req('GET', '/fonts/Texta-Medium.ttf', host='evil.example:80')[0], 403)
    def test_phoenix_logo_served(self):
        read_bytes = Path.read_bytes
        def fixture(path):
            return b'\x89PNG\r\n\x1a\nlogo-route-fixture' if path.name == 'phoenix.png' else read_bytes(path)
        with patch.object(Path, 'read_bytes', fixture):
            status, body = self.req('GET', '/phoenix.png')
        self.assertEqual(status, 200)
        self.assertEqual(body[:8], b'\x89PNG\r\n\x1a\n')
        page = Path(hf.__file__).with_name('menu.html').read_text(encoding='utf-8')
        self.assertIn('src="/phoenix.png"', page)
        self.assertIn('#brand img { display: block; width: 47px; height: 46px; opacity: 0.75; }', page)


class IndexedPlaybackTests(Base):
    """Local indexed playback, the player status file and the background indexer."""

    def setUp(self):
        super().setUp()
        import os, tempfile, time
        from pathlib import Path
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, self.tmp, True)
        self.rec, self.idx = self.tmp/'recordings', self.tmp/'index'
        self.rec.mkdir(); self.idx.mkdir()
        for name, value in (('RECORDINGS', self.rec), ('INDEX_DIR', self.idx)):
            p = patch.object(hf, name, value); p.start(); self.addCleanup(p.stop)
        self.ts = self.rec/'Show One.ts'
        self.ts.write_bytes(b'\x47' * (2 << 20))
        old = time.time() - 3600
        os.utime(self.ts, (old, old))
        self.time, self.os = time, os

    def test_nav_name_is_flat_and_safe(self):
        sub = self.rec/'a b'/'c.ts'
        self.assertEqual(hf.nav_name(sub), 'a_b__c.ts.nav')

    def test_local_recording_needs_fresh_index(self):
        item = {'filename': str(self.ts)}
        self.assertIsNone(hf.local_recording(item))
        nav = self.idx/hf.nav_name(self.ts)
        nav.write_bytes(b'x')
        self.assertEqual(hf.local_recording(item),
                         ('/media/recordings/Show One.ts', '/media/index/' + nav.name))
        newer = self.time.time() + 60
        self.os.utime(self.ts, (newer, newer))      # recording changed after indexing
        self.assertIsNone(hf.local_recording(item))
        self.assertIsNone(hf.local_recording({'filename': '/etc/passwd'}))
        self.assertIsNone(hf.local_recording({}))

    def test_controller_queues_local_playback(self):
        nav = self.idx/hf.nav_name(self.ts); nav.write_bytes(b'x')
        self.api.rows_override = None
        self.c.menu.enter('recordings')
        self.c.menu.command('OK')  # open show folder
        self.c.menu.items[0][1]['filename'] = str(self.ts)
        self.c.menu.items[0][1]['stop'] = self.c.menu.items[0][1]['start'] + 1800
        self.cmd('OK')
        stream, active, local = self.c.take_playback()
        self.assertEqual(stream, '/dvrfile/' + RECORDING)
        self.assertFalse(active)
        self.assertEqual(local, ('/media/recordings/Show One.ts', '/media/index/' + nav.name))
        playing = self.c.view()['playing']
        self.assertEqual((playing['title'], playing['duration'], playing['indexed']), ('Recording', 0, True))

    def test_read_player_status(self):
        path = self.tmp/'player-status'
        self.assertIsNone(hf.read_player_status(path))
        path.write_text('POS=61000 STATE=2 RATE=0 BYTES=5 TICK=9\n')
        self.assertEqual(hf.read_player_status(path), {'pos': 61000, 'state': 2, 'rate': 0})
        old = self.time.time() - 60
        self.os.utime(path, (old, old))             # stale: player gone
        self.assertIsNone(hf.read_player_status(path))

    def test_indexer_indexes_once_and_skips_recent(self):
        calls = []

        def fake(ts, tmp):
            calls.append(ts.name); tmp.write_bytes(b'nav')
            return type('R', (), {'returncode': 0, 'stdout': ''})()
        fresh = self.rec/'Still recording.ts'
        fresh.write_bytes(b'\x47' * (2 << 20))
        ix = hf.Indexer(threading.Event(), run_index=fake)
        self.assertEqual([p.name for p in ix.pending()], ['Show One.ts'])
        with patch('builtins.print'):
            self.assertTrue(ix.index_one(self.ts))
        self.assertTrue((self.idx/hf.nav_name(self.ts)).is_file())
        self.assertEqual(ix.pending(), [])
        self.assertEqual(calls, ['Show One.ts'])

    def test_indexer_failure_not_retried(self):
        def fake(ts, tmp):
            return type('R', (), {'returncode': 1, 'stdout': 'MKINDEX_ERROR'})()
        ix = hf.Indexer(threading.Event(), run_index=fake)
        with patch('builtins.print'):
            self.assertFalse(ix.index_one(self.ts))
        self.assertEqual(ix.pending(), [])
        self.assertEqual(list(self.idx.iterdir()), [])

    def test_overlay_runner_keeps_browser_and_plays_local(self):
        log, stop, seen = [], threading.Event(), {}

        def browser():
            log.append('browser start'); return FakeProcess(log, 'browser')

        def player(target, active, index=None):
            seen['args'] = (target, active, index); log.append('player start')
            return FakeProcess(log, 'player', 3)

        def stop_browser(p):
            if p is not None:
                log.append('browser stop')
            return 0
        status = self.tmp/'player-status'; status.write_text('POS=1')
        runner = hf.Runner(self.c, browser, player, stop, {}, stop_browser=stop_browser,
                           stop_player=lambda p: None, settle=0, overlay=True, status_file=status)
        runner.browser = browser()
        with patch('builtins.print'):
            runner.play('/dvrfile/x', False, ('/media/recordings/a.ts', '/media/index/a.ts.nav'))
        self.assertEqual(seen['args'], ('/media/recordings/a.ts', False, '/media/index/a.ts.nav'))
        self.assertNotIn('browser stop', log)
        self.assertFalse(status.exists())

class GuideAPI(FakeAPI):
    """Channels plus a programme on now and one later, across all channels."""

    def __init__(self):
        super().__init__()
        import time
        now = int(time.time())
        self.grid_calls = []
        self.programmes = [
            {'eventId': 1, 'channelUuid': CHANNEL, 'start': now - 600, 'stop': now + 1200, 'title': 'On Now',
             'summary': 'Desc\x1b[2J', 'episodeOnscreen': 'S1E2', 'image': 'imagecache/42'},
            {'eventId': 2, 'channelUuid': CHANNEL, 'start': now + 1200, 'stop': now + 4800, 'title': 'Later',
             'dvrUuid': RECORDING, 'dvrState': 'scheduled'},
            {'eventId': 3, 'channelUuid': 'f' * 32, 'start': now, 'stop': now + 60, 'title': 'Unknown channel'},
            {'eventId': 4, 'channelUuid': CHANNEL, 'start': now + 86400, 'stop': now + 90000, 'title': 'Tomorrow'}]

    def rows(self, path, **kwargs):
        if path == 'channel/grid':
            return [{'uuid': CHANNEL, 'name': 'Nine', 'number': 9, 'icon_public_url': 'imagecache/7'},
                    {'uuid': 'not-a-uuid', 'name': 'Bad'}]
        if path == 'epg/events/grid' and 'channel' not in kwargs:
            self.grid_calls.append(kwargs)
            return self.programmes
        return super().rows(path, **kwargs)


class GuideTests(Base):
    def setUp(self):
        super().setUp()
        self.api = GuideAPI()
        self.c = hf.Controller(hf.native.Menu(self.api, 'c' * 32))
        self.c.guide.offset = lambda now=None: 36000
        self.cmd('DOWN'); self.cmd('OK')          # Home -> Programme guide

    def test_window_is_clean_bounded_and_cached(self):
        import time
        data = self.c.guide.window(0)              # clamped to the current slot
        self.assertEqual(data['start'], int(time.time()) // 1800 * 1800)
        self.assertEqual([c['uuid'] for c in data['channels']], [CHANNEL])
        self.assertEqual(data['channels'][0]['icon'], '/img/7')
        events = data['events'][CHANNEL]
        self.assertEqual([e['title'] for e in events], ['On Now', 'Later'])
        self.assertNotIn('\x1b', events[0]['desc'])
        self.assertEqual(events[0]['image'], '/img/42')
        self.assertEqual(events[0]['episode'], 'S1E2')
        self.assertTrue(events[1]['rec'])
        self.assertNotIn('f' * 32, data['events'])
        json.dumps(data)
        self.c.guide.window(data['start'])
        self.assertEqual(len(self.api.grid_calls), 1)
        self.assertIn('filter', self.api.grid_calls[0])

    def test_image_only_from_imagecache(self):
        self.assertEqual(hf.epg.image('imagecache/12'), '/img/12')
        self.assertEqual(hf.epg.image('http://evil.example/x.png'), '')
        self.assertEqual(hf.epg.image('imagecache/../x'), '')

    def test_select_airing_offers_watch_and_returns_to_guide(self):
        self.c.guide.window(0)
        view = self.c.guide_select(self.c.revision, CHANNEL, 1)
        self.assertEqual(view['page'], 'confirm')
        self.assertEqual(view['rows'], ['Watch now', 'Schedule this programme', 'Back'])
        with patch('builtins.print'):
            view = self.cmd('OK')
        self.assertTrue(view['playback'])
        self.assertEqual(self.c.pending[0], '/stream/channel/' + CHANNEL + '?profile=pass')
        self.assertEqual(self.c.playing['title'], 'On Now')
        self.assertEqual(self.c.playing['icon'], '/img/7')     # channel logo on the playback bar
        self.assertEqual(self.c.menu.page, 'guide')

    def test_live_list_and_playback_carry_channel_logo(self):
        self.cmd('BACK'); self.cmd('UP')
        view = self.cmd('OK')                      # Home -> Live TV
        self.assertEqual(view['page'], 'live')
        self.assertEqual(view['icons'], ['', '/img/7'])   # '' (no imagecache logo): number shown
        self.cmd('DOWN')
        with patch('builtins.print'):
            view = self.cmd('OK')
        self.assertTrue(view['playback'])
        self.assertEqual(view['playing']['icon'], '/img/7')

    def test_logo_bytes_cached_and_checked(self):
        opened = []

        class Response:
            def __init__(self, kind, data):
                self.headers, self.data = {'Content-Type': kind}, data
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return self.data[:n]

        def fake_open(path, *a, **k):
            opened.append(path)
            # Tvheadend may send no image Content-Type: the signature decides.
            return Response('application/octet-stream',
                            b'<html>' if path.endswith('/9') else b'\x89PNG\r\n\x1a\nDATA')
        png = (b'\x89PNG\r\n\x1a\nDATA', 'image/png')
        self.api.open = fake_open
        self.assertEqual(self.c.guide.image_bytes('7'), png)
        self.assertEqual(self.c.guide.image_bytes(7), png)
        self.assertEqual(opened, ['/imagecache/7'])
        with self.assertRaises(ValueError):
            self.c.guide.image_bytes(9)
        self.c.guide.channel_list()
        self.assertEqual(self.c.guide.icon(CHANNEL), '/img/7')
        self.assertEqual(self.c.guide.icon('f' * 32), '')

    def test_select_future_schedules(self):
        self.api.programmes[1]['dvrUuid'] = ''
        self.c.guide.window(0)
        view = self.c.guide_select(self.c.revision, CHANNEL, 2)
        self.assertEqual(view['rows'], ['Schedule this programme', 'Back'])
        self.cmd('OK')
        self.assertEqual(self.api.calls[-1][0], 'dvr/entry/create_by_event')
        self.assertEqual(self.api.calls[-1][1]['event_id'], 2)
        self.cmd('BACK')
        self.assertEqual(self.c.menu.page, 'guide')

    def test_select_rejects_stale_or_wrong_page(self):
        self.c.guide.window(0)
        old = self.c.revision
        self.cmd('BACK')
        self.assertEqual(self.c.guide_select(old, CHANNEL, 1)['page'], 'home')
        self.assertEqual(self.c.guide_select(self.c.revision, CHANNEL, 1)['page'], 'home')
        with self.assertRaises(ValueError):
            self.c.guide_select(self.c.revision, '../x', 1)

    def test_http_routes(self):
        server = hf.MenuServer(self.c, '<p>__MENU_TOKEN__</p>', port=0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)

        def req(method, path, body=None):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            headers = {'Host': '127.0.0.1:%d' % port, 'X-Menu-Token': self.c.token}
            data = json.dumps(body).encode() if body is not None else None
            if data:
                headers['Content-Type'] = 'application/json'
            conn.request(method, path, data, headers)
            r = conn.getresponse(); out = r.status, r.read(), r.getheader('Content-Type'); conn.close()
            return out
        status, body, _ = req('GET', '/api/epg?start=0')
        self.assertEqual(status, 200); self.assertIn(CHANNEL, json.loads(body)['events'])
        self.assertEqual(req('GET', '/api/epg?start=x')[0], 400)
        status, body, kind = req('GET', '/guide.js')
        self.assertEqual(status, 200); self.assertIn('javascript', kind)
        self.assertEqual(req('GET', '/guide.css')[0], 200)
        self.assertEqual(req('GET', '/img/abc')[0], 404)
        self.assertEqual(req('GET', '/img/5')[0], 404)    # the fake API has no image source
        status, body, _ = req('POST', '/api/guide', {'revision': self.c.revision, 'channel': CHANNEL, 'event': 1})
        self.assertEqual(status, 200); self.assertEqual(json.loads(body)['page'], 'confirm')
        self.assertEqual(req('POST', '/api/guide', {'revision': 1, 'channel': 'zz', 'event': 1})[0], 400)


def ts_packet(pid, payload):
    body = bytes([0x00]) + payload           # pointer field, then the section
    return bytes([0x47, 0x40 | pid >> 8, pid & 0xff, 0x10]) + body + b'\xff' * (184 - len(body))


def pat_pmt():
    pat = bytes([0x00, 0xb0, 13, 0, 1, 0xc1, 0, 0, 0, 1, 0xe0 | 0x00, 0x99]) + b'\0\0\0\0'
    es = (bytes([0x1b, 0xe1, 0xff, 0xf0, 0])                       # H.264 video 0x1ff
          + bytes([0x06, 0xe2, 0x89, 0xf0, 3, 0x6a, 1, 0])          # AC-3 (DVB descriptor) 0x289
          + bytes([0x03, 0xe2, 0x8a, 0xf0, 0]))                     # MPEG audio 0x28a
    length = 9 + len(es) + 4
    pmt = bytes([0x02, 0xb0, length, 0, 1, 0xc1, 0, 0, 0xe1, 0xff, 0xf0, 0]) + es + b'\0\0\0\0'
    return ts_packet(0, pat) + ts_packet(0x99, pmt)


class FakeStream:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        import time
        if not self.chunks:
            time.sleep(0.01)
            return b''
        return self.chunks.pop(0)


class TimeshiftTests(Base):
    """Live TV pause buffer and the growing index for recordings in progress."""

    def setUp(self):
        super().setUp()
        import tempfile
        from pathlib import Path
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, self.tmp, True)
        self.folder = self.tmp/'timeshift'
        self.folder.mkdir()
        self.opened = []
        api = self

        class StreamAPI:
            def open(self, path, data=None, headers=None):
                api.opened.append(path)
                return FakeStream([pat_pmt() + b'\x47' * (188 * 100)] * 40)
        self.stream_api = StreamAPI()

    def fake_index(self, ts, nav):
        self.index_args = (ts, nav)
        (self.folder/'live.nav').write_bytes(b'nav')
        return FakeProcess([], 'mkindex')

    def test_stream_pids_reads_pmt(self):
        self.assertEqual(hf.stream_pids(pat_pmt()), [(0x1ff, 'h264'), (0x289, 'ac3'), (0x28a, 'mpeg')])
        self.assertEqual(hf.stream_pids(b'\x00' * 400), [])

    def test_timeshift_buffers_indexes_and_cleans_up(self):
        t = hf.Timeshift(self.stream_api, folder=self.folder, launch_index=self.fake_index,
                         ready_bytes=188 * 300, timeout=5, lead_seconds=0)
        with patch('builtins.print'), patch.object(hf, 'stop_group', lambda p, grace=5: 0), patch.object(hf, 'index_caught_up', return_value=True):
            got = t.start('/stream/channel/' + CHANNEL + '?profile=pass', threading.Event())
            self.assertEqual(got, ('/media/timeshift/live.ts', '/media/timeshift/live.nav'))
            self.assertEqual(self.index_args, ('/media/timeshift/live.ts', '/media/timeshift/live.nav'))
            self.assertIsNotNone(t.buffered())
            self.assertTrue((self.folder/'live.ts').stat().st_size >= 188 * 300)
            t.stop()
        self.assertIsNone(t.buffered())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_timeshift_gives_up_when_stream_does_not_start(self):
        class Dead:
            def open(self, *a, **k):
                raise OSError('timed out')
        t = hf.Timeshift(Dead(), folder=self.folder, launch_index=self.fake_index, timeout=1)
        with patch('builtins.print'):
            self.assertIsNone(t.start('/stream/x', threading.Event()))
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_runner_plays_live_from_buffer_and_falls_back_to_relay(self):
        seen, stopped = [], []
        p = patch.object(hf, 'LIVE_DIRECT', False); p.start(); self.addCleanup(p.stop)
        p = patch.object(hf, 'tuning', lambda name, default: 'buffer' if name == 'live-start' else default)
        p.start(); self.addCleanup(p.stop)

        class FakeShift:
            def __init__(self, result):
                self.result = result

            def start(self, stream, stop):
                return self.result

            def stop(self):
                stopped.append(1)

        def player(target, active, index=None):
            seen.append((target, active, index))
            return FakeProcess([], 'player', 2)
        for result in (('/media/timeshift/live.ts', '/media/timeshift/live.nav'), None):
            tokens = {}
            runner = hf.Runner(self.c, lambda: None, player, threading.Event(), tokens,
                               stop_player=lambda p: None, settle=0, overlay=True,
                               timeshift=FakeShift(result))
            with patch('builtins.print'):
                runner.play('/stream/channel/' + CHANNEL + '?profile=pass', False, None)
        self.assertEqual(seen[0], ('/media/timeshift/live.ts', True, '/media/timeshift/live.nav'))
        self.assertTrue(seen[1][0].startswith('http://127.0.0.1:9992/'))   # relay fallback
        self.assertEqual(stopped, [1, 1])

    def test_growing_recording_indexed_while_playing(self):
        rec, idx = self.tmp/'recordings', self.tmp/'index'
        rec.mkdir(); idx.mkdir()
        for name, value in (('RECORDINGS', rec), ('INDEX_DIR', idx)):
            p = patch.object(hf, name, value); p.start(); self.addCleanup(p.stop)
        ts = rec/'Now.ts'; ts.write_bytes(b'\x47' * 188)
        local = hf.growing_recording({'filename': str(ts)})
        self.assertEqual(local, ('/media/recordings/Now.ts', '/media/index/Now.ts.nav.growing', 'follow'))
        self.assertIsNone(hf.growing_recording({'filename': '/etc/passwd'}))
        seen = []

        def index(t, n):
            seen.append(('index', t, n)); (idx/'Now.ts.nav.growing').write_bytes(b'nav')
            return FakeProcess([], 'mkindex')

        def player(target, active, index=None):
            seen.append(('play', target, active, index))
            return FakeProcess([], 'player', 2)
        runner = hf.Runner(self.c, lambda: None, player, threading.Event(), {}, stop_player=lambda p: None,
                           settle=0, overlay=True, launch_index=index)
        with patch('builtins.print'), patch.object(hf, 'stop_group', lambda p, grace=5: 0), patch.object(hf, 'index_caught_up', return_value=True):
            runner.play('/dvrfile/' + RECORDING, True, local)
        self.assertEqual(seen, [('index', '/media/recordings/Now.ts', '/media/index/Now.ts.nav.growing'),
                                ('play', '/media/recordings/Now.ts', True, '/media/index/Now.ts.nav.growing')])
        self.assertFalse((idx/'Now.ts.nav.growing').exists())

    def test_audio_prefers_ac3_then_aac_over_mpeg(self):
        self.assertEqual(hf.audio_args(hf.stream_pids(pat_pmt())), ['-audio', str(0x289), '-audio_type', 'ac3'])
        abc = [(0x910, 'h264'), (0x911, 'mpeg'), (0x975, 'aacplus'), (0x912, 'teletext')]
        self.assertEqual(hf.audio_args(abc), ['-audio', str(0x975), '-audio_type', 'aacplus'])
        self.assertEqual(hf.audio_args([(0x910, 'h264'), (0x911, 'mpeg')]), ['-audio', str(0x911), '-audio_type', 'mpeg'])
        # ABC SD: an audio-description MPEG track first, the main one second.
        self.assertEqual(hf.audio_args([(0x200, 'mpeg2'), (0x28a, 'mpeg-ad'), (0x2ee, 'mpeg')]),
                         ['-audio', str(0x2ee), '-audio_type', 'mpeg'])
        f = self.tmp/'a.ts'; f.write_bytes(pat_pmt())
        self.assertEqual(hf.file_audio_args(f)[1], str(0x289))
        self.assertEqual(hf.file_audio_args(self.tmp/'missing.ts'), [])

    def test_timeshift_frees_data_older_than_window(self):
        punched = []
        t = hf.Timeshift(self.stream_api, folder=self.folder, keep_seconds=100,
                         punch=lambda fd, n: punched.append(n) or True)
        step = hf.TIMESHIFT_PUNCH_STEP
        now = __import__('time').time()
        marks = [(now - 300, step + 5), (now - 200, 3 * step + 7), (now - 10, 5 * step)]
        with open(self.tmp/'x', 'wb') as out, patch('builtins.print'):
            t._trim(out, marks)
        self.assertEqual(punched, [3 * step])           # whole steps only, newest old mark
        self.assertEqual(t.freed, 3 * step)
        self.assertEqual(marks, [(now - 10, 5 * step)])
        t.started_at = now - 250
        self.assertEqual(t.buffer_from(), 150)

    def test_live_direct_switches_to_buffer_on_pause(self):
        seen = []
        p = patch.object(hf, 'tuning', lambda name, default: 'relay' if name == 'live-start' else default)
        p.start(); self.addCleanup(p.stop)

        class Shift:
            chroot_dir = '/media/timeshift'

            def begin(self, stream):
                return True

            def wait_streams(self, stop, seconds):
                return [(0x910, 'h264'), (0x911, 'mpeg'), (0x975, 'aacplus')]

            def index_ready(self):
                return True

            def position_ms(self, at=None):
                return 20000

            def stop(self):
                seen.append('buffer stopped')

        def player(target, active, index=None):
            seen.append((target.startswith('http://127.0.0.1:9992/') or target, active, index,
                         list(hf.PLAYER_AUDIO), dict(hf.PLAYER_EXTRA_ENV)))
            if len(seen) == 1:
                threading.Timer(0.3, self.c.live_pause).start()
                threading.Timer(1.5, runner.stop.set).start()   # stop after return to menu
                return FakeProcess([], 'relay')
            return FakeProcess([], 'buffer', 3)

        def stop_player(p):
            if p is not None and p.returncode is None:
                p.returncode = 0
        self.c.pending = ('/stream/channel/' + CHANNEL, False, None)
        runner = hf.Runner(self.c, lambda: None, player, threading.Event(), {}, stop_player=stop_player,
                           settle=0, overlay=True, timeshift=Shift())
        with patch('builtins.print'):
            runner.play('/stream/channel/' + CHANNEL + '?profile=pass', False, None)
        audio = ['-audio', str(0x975), '-audio_type', 'aacplus']
        self.assertEqual(seen[0], (True, False, None, audio, {}))
        self.assertEqual(seen[1], ('/media/timeshift/live.ts', True, '/media/timeshift/live.nav',
                                   audio,
                                   {'PLAYER_START_MS': '18500', 'PLAYER_START_PAUSED': '1', 'PLAYER_PAUSE_AFTER_START': '1'}))
        self.assertFalse(any(isinstance(x, tuple) and x[0] is True for x in seen[2:]))
        self.assertEqual(seen[-1], 'buffer stopped')
        self.assertIsNone(self.c.live_mode)
        self.assertEqual(hf.PLAYER_AUDIO, [])

    def test_live_tuner_url_maps_channel_to_manager_service(self):
        class MapAPI:
            def rows(self, path, **kw):
                return {'mpegts/mux/grid': [{'uuid': 'm1', 'iptv_url': 'http://127.0.0.1:9990/stream/177500000/1328'}],
                        'mpegts/service/grid': [{'uuid': 's1', 'multiplex_uuid': 'm1'}],
                        'channel/grid': [{'uuid': CHANNEL, 'services': ['s1']}]}[path]
        hf._TUNER_MAP.update(at=0, map={})
        with patch('builtins.print'):
            self.assertEqual(hf.live_tuner_url(MapAPI(), '/stream/channel/' + CHANNEL + '?profile=pass'),
                             'http://127.0.0.1:9990/live/177500000/1328')
            self.assertIsNone(hf.live_tuner_url(MapAPI(), '/stream/channel/' + 'f' * 32))
        self.assertIsNone(hf.live_tuner_url(MapAPI(), '/dvrfile/x'))
        hf._TUNER_MAP.update(at=0, map={})

    def test_live_tuner_url_maps_whole_multiplex_mux_with_service_sid(self):
        class MuxAPI:
            def rows(self, path, **kw):
                return {'mpegts/mux/grid': [{'uuid': 'm1', 'iptv_url': 'http://127.0.0.1:9990/mux/191625000/7?v=1'}],
                        'mpegts/service/grid': [{'uuid': 's1', 'multiplex_uuid': 'm1', 'sid': 1073},
                                                {'uuid': 's2', 'multiplex_uuid': 'm1', 'sid': 0}],
                        'channel/grid': [{'uuid': CHANNEL, 'services': ['s1']},
                                         {'uuid': 'e' * 32, 'services': ['s2']}]}[path]
        hf._TUNER_MAP.update(at=0, map={})
        with patch('builtins.print'):
            self.assertEqual(hf.live_tuner_url(MuxAPI(), '/stream/channel/' + CHANNEL),
                             'http://127.0.0.1:9990/live/191625000/1073/7')
            self.assertIsNone(hf.live_tuner_url(MuxAPI(), '/stream/channel/' + 'e' * 32))
        hf._TUNER_MAP.update(at=0, map={})

    def test_live_tuner_pause_switches_to_buffer_and_back_exits(self):
        seen, decode = [], []

        class Shift:
            chroot_dir = '/media/timeshift'
            api = None
            written = 188 * 100

            class writer:
                @staticmethod
                def is_alive():
                    return True

            def begin(self, stream, source=None):
                seen.append(('begin', source)); return True

            def wait_streams(self, stop, seconds):
                return [(0x341, 'h264'), (0x343, 'ac3')]

            def index_ready(self):
                return True

            def position_ms(self, at=None):
                return 30000

            def stop(self):
                seen.append('stopped')

        def player(target, active, index=None):
            seen.append(('play', target, active, index, list(hf.PLAYER_AUDIO), dict(hf.PLAYER_EXTRA_ENV)))
            return FakeProcess([], 'buffer', 3)
        for name, value in (('live_tuner_url', lambda api, stream: 'http://127.0.0.1:9990/live/1/2'),
                            ('manager_decode', lambda on: decode.append(on) or {'decoding': int(on)}),
                            ('manager_freeze', lambda on: None)):   # an older tuner manager
            p = patch.object(hf, name, value); p.start(); self.addCleanup(p.stop)
        self.c.pending = ('/stream/channel/' + CHANNEL, False, None)
        runner = hf.Runner(self.c, lambda: None, player, threading.Event(), {}, stop_player=lambda p: None,
                           settle=0, overlay=True, timeshift=Shift())
        threading.Timer(0.3, self.c.live_pause).start()
        threading.Timer(1.5, runner.stop.set).start()
        with patch('builtins.print'):
            runner.play('/stream/channel/' + CHANNEL + '?profile=pass', False, None)
        self.assertEqual(seen[0], ('begin', 'http://127.0.0.1:9990/live/1/2'))
        self.assertEqual(seen[1], ('play', '/media/timeshift/live.ts', True, '/media/timeshift/live.nav',
                                   ['-audio', str(0x343), '-audio_type', 'ac3'],
                                   {'PLAYER_START_MS': '28500', 'PLAYER_START_PAUSED': '1', 'PLAYER_PAUSE_AFTER_START': '1'}))
        self.assertEqual(decode, [False])  # Stop keeps AV off behind the menu; capture survives.
        self.assertEqual(seen[-1], 'stopped')
        self.assertIsNone(self.c.live_source)

        # Back while the tuner decodes ends live TV without any player.
        seen.clear()
        self.c.pending = ('/stream/channel/' + CHANNEL, False, None)
        runner = hf.Runner(self.c, lambda: None, player, threading.Event(), {}, stop_player=lambda p: None,
                           settle=0, overlay=True, timeshift=Shift())

        def back():
            self.c.live_exit()
        threading.Timer(0.3, back).start()
        threading.Timer(0.8, runner.stop.set).start()
        with patch('builtins.print'):
            runner.play('/stream/channel/' + CHANNEL + '?profile=pass', False, None)
        self.assertEqual([x for x in seen if isinstance(x, tuple) and x[0] == 'play'], [])
        self.assertEqual(seen[-1], 'stopped')

    def _frozen_runner(self, freeze_answer, clock, actions, stop_at, pause_position=30000, decode_confirm=True, first_action='pause'):
        """Runs the live tuner with a frozen-picture tuner manager; returns (seen, decode, freeze)."""
        seen, decode, freeze = [], [], []

        class Shift:
            chroot_dir = '/media/timeshift'
            api = None
            written = 188 * 100

            class writer:
                @staticmethod
                def is_alive():
                    return True

            def begin(self, stream, source=None):
                return True

            def wait_streams(self, stop, seconds):
                return [(0x341, 'h264'), (0x343, 'ac3')]

            def index_ready(self):
                return True

            def position_ms(self, at=None):
                return clock[0] if at is None else pause_position

            def stop(self):
                seen.append('stopped')

        def player(target, active, index=None):
            seen.append(('play', target, active, index, dict(hf.PLAYER_EXTRA_ENV)))
            return FakeProcess([], 'buffer')

        def frozen(on):
            freeze.append(on)
            return dict(freeze_answer, frozen=freeze_answer['frozen'] if on else 0)
        for name, value in (('live_tuner_url', lambda api, stream: 'http://127.0.0.1:9990/live/1/2'),
                            ('manager_decode', lambda on: decode.append(on) or
                             {'decoding': int(on or not decode_confirm), 'pts': 0}),
                            ('manager_freeze', frozen)):
            p = patch.object(hf, name, value); p.start(); self.addCleanup(p.stop)
        self.c.pending = ('/stream/channel/' + CHANNEL, False, None)
        runner = hf.Runner(self.c, lambda: None, player, threading.Event(), {}, stop_player=lambda p: None,
                           settle=0, overlay=True, timeshift=Shift())
        runner.status_file = Path('unused-player-status')
        threading.Timer(0.3, self.c.live_pause, args=(first_action,)).start()
        for at, action in actions:
            threading.Timer(at, self.c.live_pause, args=(action,)).start()
        threading.Timer(stop_at, runner.stop.set).start()
        with patch('builtins.print'):
            runner.play('/stream/channel/' + CHANNEL + '?profile=pass', False, None)
        return seen, decode, freeze

    def test_live_pause_freezes_picture_then_play_starts_buffer_on_it(self):
        views = []
        clock = [60000]
        threading.Timer(0.6, lambda: views.append((self.c.live_mode, self.c.view()))).start()
        seen, decode, freeze = self._frozen_runner({'decoding': 1, 'frozen': 1, 'pts': 4123456789},
                                                    clock, [(0.9, 'play')], 2.0)
        self.assertEqual(freeze[0], True)
        mode, view = views[0]
        playing = view['playing']
        self.assertEqual(mode, 'frozen')
        self.assertEqual((playing['player']['state'], playing['player']['pos']), (2, 28500))
        plays = [x for x in seen if isinstance(x, tuple)]
        self.assertEqual(plays, [('play', '/media/timeshift/live.ts', True, '/media/timeshift/live.nav',
                                  {'PLAYER_START_MS': '28500', 'PLAYER_START_PTS': '4123456789'})])
        self.assertEqual(decode[0], False)   # the live decoder hands over only on Play
        self.assertEqual(hf.PLAYER_EXTRA_ENV, {})

    def test_live_pause_short_play_carries_on_live_without_player(self):
        clock = [30000]   # Play 1.5 s behind live: under live_min_lag()
        seen, decode, freeze = self._frozen_runner({'decoding': 1, 'frozen': 1, 'pts': 77},
                                                    clock, [(0.9, 'play')], 1.6)
        self.assertEqual(freeze[:2], [True, False])
        self.assertEqual([x for x in seen if isinstance(x, tuple)], [])
        self.assertNotIn(False, decode)

    def test_eight_second_pause_resumes_live_without_starving_buffer_player(self):
        self.assertEqual(hf.LIVE_MIN_LAG_MS, 10000)
        seen, decode, freeze = self._frozen_runner({'decoding': 1, 'frozen': 1, 'pts': 77},
                                                    [36500], [(0.9, 'play')], 1.6)
        self.assertEqual(freeze[:2], [True, False])
        self.assertEqual([x for x in seen if isinstance(x, tuple)], [])
        self.assertNotIn(False, decode)

    def test_legacy_buffer_action_hands_over_paused_on_the_picture(self):
        clock = [30000]
        seen, decode, freeze = self._frozen_runner({'decoding': 1, 'frozen': 1, 'pts': 77},
                                                    clock, [(0.9, 'buffer')], 1.6)
        plays = [x for x in seen if isinstance(x, tuple)]
        self.assertEqual(plays[0][4], {'PLAYER_START_MS': '28500', 'PLAYER_START_PTS': '77',
                                       'PLAYER_START_PAUSED': '1', 'PLAYER_PAUSE_AFTER_START': '1'})

    def test_left_from_frozen_moves_target_and_preserves_pause(self):
        seen, decode, freeze = self._frozen_runner({'frozen': 1, 'pts': 4000000},
                                                 [100000], [(0.9, 'left')], 1.6, pause_position=90000)
        env = next(x[4] for x in seen if isinstance(x, tuple))
        self.assertEqual(env, {'PLAYER_NAVIGATED': '1', 'PLAYER_START_MS': '58500',
                              'PLAYER_START_PTS': str(4000000-30000*45),
                              'PLAYER_START_PAUSED': '1', 'PLAYER_PAUSE_AFTER_START': '1'})

    def test_live_pause_falls_back_to_handover_when_freeze_refused(self):
        clock = [30000]
        seen, decode, freeze = self._frozen_runner({'decoding': 1, 'frozen': 0, 'pts': 0}, clock, [], 1.2)
        plays = [x for x in seen if isinstance(x, tuple)]
        self.assertEqual(plays[0][4], {'PLAYER_START_MS': '28500', 'PLAYER_START_PAUSED': '1',
                                       'PLAYER_PAUSE_AFTER_START': '1'})
        self.assertEqual(decode[0], False)

    def test_initial_left_is_applied_when_starting_buffer(self):
        seen, decode, freeze = self._frozen_runner({'frozen': 1, 'pts': 4000000},
                                                 [70000], [], 1.4, pause_position=60000, first_action='left')
        env = next(x[4] for x in seen if isinstance(x, tuple))
        self.assertEqual(env, {'PLAYER_NAVIGATED': '1', 'PLAYER_START_MS': '28500',
                              'PLAYER_START_PTS': str(4000000-30000*45)})
        self.assertEqual(decode, [False])

    def test_initial_rewind_starts_reverse_instead_of_pausing(self):
        seen, decode, freeze = self._frozen_runner({'frozen': 1, 'pts': 4000000},
                                                 [70000], [], 1.4, pause_position=60000, first_action='rewind')
        env = next(x[4] for x in seen if isinstance(x, tuple))
        self.assertEqual(env, {'PLAYER_NAVIGATED': '1', 'PLAYER_INITIAL_RATE': '-2000',
                              'PLAYER_START_MS': '58500'})

    def test_startup_playing_state_does_not_count_as_resume(self):
        with patch.object(hf, 'read_player_status', return_value={'state': 1, 'rate': 1000, 'pos': 28500}):
            seen, decode, freeze = self._frozen_runner({'frozen': 1, 'pts': 77},
                                                     [30000], [(0.9, 'buffer')], 2.0)
        self.assertEqual(decode, [False])   # no premature switch back to tuner

    def test_seek_in_progress_does_not_count_as_resume(self):
        statuses = iter([{'state': 2, 'rate': 0, 'pos': 28500}])
        with patch.object(hf, 'read_player_status', side_effect=lambda path: next(statuses, {
                'state': 1, 'rate': 1000, 'pos': 28500, 'seeking': 1})):
            seen, decode, freeze = self._frozen_runner({'frozen': 1, 'pts': 77},
                                                     [30000], [(0.9, 'buffer')], 2.0)
        self.assertEqual(decode, [False])

    def test_intentional_navigation_and_reverse_do_not_auto_return_to_live(self):
        for rate in (1000, -2000):
            with self.subTest(rate=rate):
                statuses = iter([{'state': 2, 'rate': 0, 'pos': 28500}])
                with patch.object(hf, 'read_player_status', side_effect=lambda path: next(statuses, {
                        'state': 1, 'rate': rate, 'pos': 28500, 'navigated': 1})):
                    seen, decode, freeze = self._frozen_runner({'frozen': 1, 'pts': 77},
                                                             [30000], [(0.9, 'buffer')], 2.0)
                self.assertEqual(decode, [False])

    def test_pending_live_navigation_is_bounded_and_cancelled_on_channel_change(self):
        self.c.pending = ('/stream/channel/' + CHANNEL, False, None)
        self.c.live_mode = 'relay'
        for _ in range(12): self.assertTrue(self.c.live_pause('left'))
        self.assertEqual(self.c.live_navigation, ['left']*8)
        self.c._cancel_live_channel()
        self.assertEqual(self.c.live_navigation, [])

    def test_live_min_lag_tuning(self):
        with patch.object(hf, 'tuning', lambda name, default: '10000'):
            self.assertEqual(hf.live_min_lag(), 10000)
        with patch.object(hf, 'tuning', lambda name, default: 'x'):
            self.assertEqual(hf.live_min_lag(), hf.LIVE_MIN_LAG_MS)

    def test_live_pause_during_first_second_can_resume_from_the_buffer(self):
        seen, decode, freeze = self._frozen_runner({'decoding': 1, 'frozen': 1, 'pts': 77},
                                                 [60000], [(0.9, 'play')], 1.6, pause_position=500)
        plays = [x for x in seen if isinstance(x, tuple)]
        self.assertEqual(plays[0][4]['PLAYER_START_MS'], '1')
        self.assertEqual(plays[0][4]['PLAYER_START_PTS'], '77')

    def test_failed_thaw_keeps_the_frozen_position_for_retry(self):
        self.c.live_mode, self.c.live_frozen = 'frozen', {'pos': 1000, 'pts': 77}
        runner = hf.Runner(self.c, lambda: None, lambda *args: None, threading.Event(), {})
        for answer in (None, {'frozen': 1, 'decoding': 1}):
            with patch.object(hf, 'manager_freeze', return_value=answer):
                self.assertFalse(runner._thaw('TEST'))
            self.assertEqual(self.c.live_mode, 'frozen')
            self.assertEqual(self.c.live_frozen['pts'], 77)

    def test_successful_thaw_discards_pending_buffer_navigation(self):
        self.c.live_mode, self.c.live_frozen = 'frozen', {'pos': 1000, 'pts': 77}
        self.c.live_switch.set()
        self.c.live_navigation = ['left']
        runner = hf.Runner(self.c, lambda: None, lambda *args: None, threading.Event(), {})
        with patch.object(hf, 'manager_freeze', return_value={'frozen': 0}), patch('builtins.print'):
            self.assertTrue(runner._thaw('MENU'))
        self.assertFalse(self.c.live_switch.is_set())
        self.assertEqual(self.c.live_navigation, [])

    def test_frozen_handover_waits_for_decoder_release(self):
        seen, decode, freeze = self._frozen_runner({'decoding': 1, 'frozen': 1, 'pts': 77},
                                                 [60000], [(0.9, 'play')], 1.6, decode_confirm=False)
        self.assertIn(False, decode)
        self.assertEqual([x for x in seen if isinstance(x, tuple)], [])

    def test_view_reports_live_buffer(self):
        class Shift:
            def buffered(self):
                return 42

            def buffer_from(self):
                return 0
            buffering = True
        self.c.timeshift = Shift()
        self.c.menu.enter('live')
        self.cmd('OK')
        self.assertEqual(self.c.view()['playing']['buffer'], 42)
        self.assertTrue(self.c.view()['playing']['starting'])


if __name__ == '__main__':
    unittest.main()
