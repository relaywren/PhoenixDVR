"""AirPlay mirroring: the service the menu runs, its settings page, and the mirror view."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import sys
import threading

import test_frontend  # noqa: F401  (registers the controller module as 'frontend')
import html_frontend as hf
from test_frontend import FakeAPI


class AirplayState(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.mirror = Path(self.dir.name)/'phoenix-mirror.json'
        self.airplay = Path(self.dir.name)/'phoenix-airplay.json'

    def tearDown(self):
        self.dir.cleanup()

    def state(self, now=None):
        return hf.airplay_state(self.mirror, self.airplay, now)

    def test_nothing_running(self):
        self.assertEqual(self.state(), (None, ''))

    def test_active_device_and_pin(self):
        self.mirror.write_text(json.dumps({'active': 1, 'device': "Test iPhone", 'pid': 9}))
        self.airplay.write_text(json.dumps({'state': 'mirroring', 'pin': '0427'}))
        self.assertEqual(self.state(), ("Test iPhone", '0427'))

    def test_stale_or_inactive_file_is_ignored(self):
        self.mirror.write_text(json.dumps({'active': 1, 'device': 'Phone'}))
        old = time.time() - hf.MIRROR_STALE_SECONDS - 5
        os.utime(self.mirror, (old, old))
        self.assertEqual(self.state()[0], None)
        self.mirror.write_text(json.dumps({'active': 0, 'device': 'Phone'}))
        self.assertEqual(self.state()[0], None)

    def test_bad_files(self):
        self.mirror.write_text('{not json')
        self.airplay.write_text(json.dumps({'pin': '12345'}))
        self.assertEqual(self.state(), (None, ''))
        self.mirror.write_text(json.dumps({'active': 1}))
        self.assertEqual(self.state()[0], 'AirPlay device')


class MirrorView(unittest.TestCase):
    def test_mirror_view_is_transparent_and_refuses_commands(self):
        controller = hf.Controller.__new__(hf.Controller)
        controller.revision = 7
        controller.mirror_device = 'iPad'   # already mirroring: no menu change
        with patch.object(hf, 'airplay_state', return_value=('iPad', '')):
            view = hf.Controller.view(controller)
        self.assertEqual(view['page'], 'mirror')
        self.assertTrue(view['playback'])
        self.assertFalse(view['overlay'])
        self.assertEqual(view['mirror'], 'iPad')
        self.assertNotEqual(view['revision'], 7)

    def test_pairing_code_rides_on_every_view(self):
        controller = hf.Controller.__new__(hf.Controller)
        controller.revision, controller.mirror_device, controller.lock = 7, None, hf.threading.Lock()
        controller.menu = hf.native.Menu(FakeAPI())
        for base in ({'page': 'home', 'playback': True, 'overlay': False},    # live TV, no menu
                     {'page': 'settings', 'playback': True, 'overlay': True},  # menu over live TV
                     {'page': 'home', 'playback': False}):                     # menu alone
            controller._view = lambda base=base: dict(base, revision=7)
            with patch.object(hf, 'airplay_state', return_value=(None, '4821')):
                self.assertEqual(hf.Controller.view(controller)['airplay_pin'], '4821')
            with patch.object(hf, 'airplay_state', return_value=(None, '')):
                self.assertNotIn('airplay_pin', hf.Controller.view(controller))


FAKE = """#!{python}
import os, signal, sys, time
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
open(os.environ.get('FAKE_LOG', '/dev/null'), 'a').write(' '.join(sys.argv[1:]) + '\\n')
while True: time.sleep(0.1)
"""


class Service(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        (self.base/'root/tmp').mkdir(parents=True)
        self.daemon, self.mirror = self.base/'phoenix-airplay', self.base/'phoenix-mirror'
        self.daemon.write_text(FAKE.format(python=sys.executable)); self.daemon.chmod(0o644)
        self.mirror.write_bytes(b'mirror v1')
        self.viewing = hf.native.ViewingSettings(self.base/'viewing.json')
        self.names = ['phoenix']
        self.service = hf.AirPlay(self.viewing, root=self.base/'root', daemon=self.daemon, mirror=self.mirror,
                                  settings=self.base/'settings', logs=self.base, name=lambda: self.names[0])
        self.started = []
        def fake_start(wanted):
            self.service._prepare(wanted)
            self.service.daemon = hf.subprocess.Popen([sys.executable, str(self.daemon), '-c'], start_new_session=True)
            self.service.mirror = hf.subprocess.Popen([sys.executable, str(self.daemon), 'mirror'], start_new_session=True)
            self.service.running_config = wanted
            self.started.append(wanted)
        self.service._start = fake_start
        self.addCleanup(self.service.stop)
        p = patch('builtins.print'); p.start(); self.addCleanup(p.stop)

    def test_off_by_default_and_missing_programs(self):
        self.service.check(now=100)
        self.assertEqual(self.started, [])
        self.assertEqual(self.service.status(), ('off', ''))
        self.viewing.save(airplay_enabled=True)
        self.mirror.unlink()
        self.service.check(now=100)
        self.assertEqual((self.started, self.service.status()), ([], ('missing', '')))

    def test_settings_name_and_crash_restart(self):
        self.viewing.save(airplay_enabled=True, airplay_picture='smooth', airplay_audio_delay_ms=-60)
        self.service.check(now=100)
        self.assertEqual(self.started, [{'name': 'phoenix', 'pin': False, 'buffer_ms': 200, 'audio_delay_ms': -60}])
        conf = (self.base/'root/tmp/phoenix-airplay.conf').read_text()
        self.assertIn('name=phoenix\n', conf)
        self.assertIn('pin=\n', conf)
        self.assertIn('audio_delay_ms=-60\n', conf)
        self.assertIn('keyfile=' + str(self.base/'settings/airplay.pem'), conf)
        self.assertEqual((self.base/'root/opt/airplay/phoenix-mirror').read_bytes(), b'mirror v1')
        self.service.check(now=101)
        self.assertEqual(len(self.started), 1)         # nothing changed
        self.names[0] = 'lounge'                       # box renamed: follows at once
        self.viewing.save(airplay_pin=True)
        self.service.check(now=102)
        self.assertEqual(self.started[-1]['name'], 'lounge')
        self.assertTrue(self.started[-1]['pin'])
        self.service.daemon.kill(); self.service.daemon.wait()
        self.service.check(now=105)                    # crashed: waits 10 s between starts
        self.assertEqual(len(self.started), 2)
        self.service.check(now=113)
        self.assertEqual(len(self.started), 3)
        self.viewing.save(airplay_enabled=False)
        self.service.check(now=200)
        self.assertIsNone(self.service.daemon)
        self.assertEqual(self.service.status(), ('off', ''))

    def test_stop_is_final(self):
        self.viewing.save(airplay_enabled=True)
        self.service.stop()
        self.service.check(now=100)
        self.assertEqual(self.started, [])

    def test_test_kit_identity_and_paired_phones_are_kept_once(self):
        kit = self.base/'kit'; kit.mkdir()
        (kit/'airplay.pem').write_text('KEY'); (kit/'clients').write_text('KITKEY\n')
        wanted = {'name': 'phoenix', 'pin': True, 'buffer_ms': 80, 'audio_delay_ms': 0}
        with patch.object(hf, 'AIRPLAY_KIT', kit):
            self.service._prepare(wanted)
            self.assertEqual(((self.base/'settings/airplay.pem').read_text(), len(self.service.paired())), ('KEY', 1))
            (kit/'clients').write_text('KITKEY\nOTHER\n')
            self.service._prepare(wanted)                      # only the first time
        self.assertEqual(len(self.service.paired()), 1)
        self.assertEqual((self.base/'settings/clients').stat().st_mode & 0o777, 0o600)

    def test_paired_phones_are_listed_and_forgotten(self):
        self.assertEqual(self.service.paired(), [])
        self.assertEqual(self.service.forget_paired(), 0)        # nothing to forget is fine
        (self.base/'settings').mkdir()
        (self.base/'settings/clients').write_text('OLDKEY\nNEWKEY\tTest iPhone\tiPhone15,2\n\n')
        self.assertEqual(self.service.paired(), [{'name': '', 'model': ''},
                                                 {'name': 'Test iPhone', 'model': 'iPhone15,2'}])
        self.assertEqual(self.service.forget_paired(), 2)
        self.assertEqual((self.base/'settings/clients').read_text(), '')
        kit = self.base/'kit'; kit.mkdir(); (kit/'clients').write_text('KITKEY\n')
        with patch.object(hf, 'AIRPLAY_KIT', kit):   # a forgotten list is not refilled from the test kit
            self.service._prepare({'name': 'phoenix', 'pin': True, 'buffer_ms': 80, 'audio_delay_ms': 0})
        self.assertEqual(self.service.paired(), [])
        self.assertEqual(self.service.paired(), [])

    def test_real_start_command_lines(self):
        service = hf.AirPlay(self.viewing, root=self.base/'root', daemon=self.daemon, mirror=self.mirror,
                             settings=self.base/'settings', logs=self.base, name=lambda: 'phoenix')
        calls = []
        class P:
            def __init__(self, args, **kw): calls.append((args, kw.get('env'))); self.pid = 0
            def poll(self): return None
        tools = self.base/'sbin'; tools.mkdir()
        (tools/'chroot').write_text('#!/bin/sh\n'); (tools/'chroot').chmod(0o755)
        # The box's menu runs with a PATH that has no sbin folder; chroot is in /usr/sbin.
        with patch.object(hf.subprocess, 'Popen', P), patch.object(hf, 'AIRPLAY_TOOL_DIRS', (str(tools),)), \
                patch.dict(hf.os.environ, {'PATH': str(self.base/'nothing'), 'SOME_VENDOR_SETTING': '1',
                                           'LD_PRELOAD': '/opt/frontend/frontend.so'}):
            service._start({'name': 'phoenix', 'pin': True, 'buffer_ms': 40, 'audio_delay_ms': 0})
        self.assertEqual(calls[0][0][1:], ['-c', str(self.base/'root/tmp/phoenix-airplay.conf')])
        self.assertTrue(self.daemon.stat().st_mode & 0o100)
        mirror_args, env = calls[1]
        self.assertEqual(mirror_args[:2], [str(tools/'chroot'), str(self.base/'root')])
        self.assertTrue(all(Path(a[0]).is_absolute() for a, _ in calls))   # no name left for a child PATH
        self.assertEqual(env['SOME_VENDOR_SETTING'], '1')                  # same environment as the player
        self.assertEqual(mirror_args[-2:], ['/opt/airplay/phoenix-mirror', '/tmp/phoenix-airplay.sock'])
        self.assertEqual((env['MIRROR_BUFFER_MS'], env['MIRROR_LATENCY_MS']), ('40', 'auto'))
        self.assertNotIn('LD_PRELOAD', env)


    def test_missing_command_is_named_in_the_log_and_settings(self):
        real = hf.AirPlay(self.viewing, root=self.base/'root', daemon=self.daemon, mirror=self.mirror,
                          settings=self.base/'settings', logs=self.base, name=lambda: 'phoenix')
        self.viewing.save(airplay_enabled=True)
        printed = []
        with patch.object(hf, 'AIRPLAY_TOOL_DIRS', (str(self.base/'none'),)), \
                patch.dict(hf.os.environ, {'PATH': str(self.base/'nothing')}), \
                patch('builtins.print', lambda *a, **k: printed.append(' '.join(map(str, a)))):
            real.check(now=100)
        self.assertIsNone(real.daemon)                    # nothing half-started
        state, reason = real.status()
        self.assertEqual(state, 'failed')
        self.assertIn('missing command chroot', reason)
        self.assertTrue(any(line.startswith('AIRPLAY_START_FAILED missing command chroot') for line in printed))
        menu = hf.native.Menu(FakeAPI())
        menu.airplay_status = real.status
        menu.page = 'airplay'; menu.refresh()
        self.assertIn('missing command chroot', menu.message)

    def test_missing_program_file_is_named(self):
        real = hf.AirPlay(self.viewing, root=self.base/'root', daemon=self.daemon, mirror=self.mirror,
                          settings=self.base/'settings', logs=self.base, name=lambda: 'phoenix')
        self.viewing.save(airplay_enabled=True)
        def fail(args, **kw):
            raise FileNotFoundError(2, 'No such file or directory', args[0])
        with patch.object(hf.subprocess, 'Popen', fail), patch('builtins.print'):
            real.check(now=100)
        self.assertEqual(real.status()[0], 'failed')
        self.assertIn('missing ' + str(self.daemon), real.status()[1])


    def test_code_shown_on_the_airplay_page_and_web_status(self):
        menu = hf.native.Menu(FakeAPI())
        menu.airplay_status = lambda: ('ready', '')
        menu.airplay_code = lambda: '0427'
        menu.page = 'airplay'; menu.refresh()
        self.assertIn('0427', menu.message)
        menu.airplay_code = lambda: ''
        menu.refresh()
        self.assertNotIn('0427', menu.message)


class MenuPage(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        self.menu = hf.native.Menu(FakeAPI())
        self.changed = []
        self.menu.airplay_changed = lambda: self.changed.append(dict(self.menu.viewing.data))
        self.menu.airplay_status = lambda: ('ready', '')
        self.menu.airplay_name = lambda: 'phoenix'
        self.menu.page = 'settings'; self.menu.refresh()
        self.menu.selection = [i for _, i in self.menu.items].index('airplay')
        self.menu.command('OK')

    def row(self, item):
        self.menu.selection = [i for _, i in self.menu.items].index(item)
        self.menu.refresh()

    def test_settings_entry_and_toggles(self):
        self.assertEqual(self.menu.title, 'AIRPLAY')
        self.assertTrue(self.menu.items[0][0].startswith('\u2610 AirPlay'))
        self.assertIn('"phoenix"', self.menu.message)
        self.row('airplay-on'); self.menu.command('OK')
        self.assertTrue(self.menu.viewing.airplay_enabled)
        self.row('airplay-pin'); self.menu.command('OK')
        self.assertTrue(self.menu.viewing.airplay_pin)
        self.row('airplay-picture'); self.menu.command('OK')
        self.assertEqual(self.menu.viewing.airplay_picture, 'smooth')
        self.menu.command('OK')
        self.assertEqual(self.menu.viewing.airplay_picture, 'low')
        self.assertEqual(len(self.changed), 4)

    def test_forget_paired_phones(self):
        phones = [2]
        self.menu.airplay_paired = lambda: phones[0]
        def forget():
            count, phones[0] = phones[0], 0
            return count
        self.menu.airplay_forget = forget
        self.menu.refresh()
        self.assertIn(('Forget paired phones (2)', 'airplay-forget'), self.menu.items)
        self.row('airplay-forget'); self.menu.command('OK')
        self.assertEqual((self.menu.page, self.menu.items[0][0]), ('airplay-forget', 'Forget 2 paired phones'))
        self.menu.selection = 1; self.menu.command('OK')          # Cancel keeps them
        self.assertEqual((self.menu.page, phones[0]), ('airplay', 2))
        self.row('airplay-forget'); self.menu.command('OK'); self.menu.command('OK')
        self.assertEqual((self.menu.page, phones[0]), ('airplay', 0))
        self.assertNotIn('airplay-forget', [i for _, i in self.menu.items])
        self.assertIn('Forgot 2 phones', self.menu.message)
        self.menu.refresh()                                        # the status poll keeps the notice
        self.assertIn('Forgot 2 phones', self.menu.message)
        self.menu.command('UP')
        self.assertNotIn('Forgot', self.menu.message)

    def test_sound_delay_page(self):
        self.row('airplay-delay'); self.menu.command('OK')
        self.assertEqual(self.menu.page, 'airplay-delay')
        for _ in range(3): self.menu.command('UP')
        self.menu.command('DOWN')
        self.assertIn('+40 ms later', self.menu.items[0][0])
        self.menu.command('OK')
        self.assertEqual((self.menu.page, self.menu.viewing.airplay_audio_delay_ms), ('airplay', 40))
        self.assertIn('+40 ms', dict((i, t) for t, i in self.menu.items)['airplay-delay'])
        self.menu.airplay_draft = 10000
        self.row('airplay-delay'); self.menu.command('OK'); self.menu.command('OK')
        self.assertEqual(self.menu.viewing.airplay_audio_delay_ms, 40)   # draft reloaded from settings
        self.menu.viewing.save(airplay_audio_delay_ms=9999)
        self.assertEqual(self.menu.viewing.airplay_audio_delay_ms, 0)    # out of range: ignored


class MirrorStart(unittest.TestCase):
    def test_menu_closes_when_a_phone_starts_mirroring(self):
        test_frontend.isolate_viewing(self)
        menu = hf.native.Menu(FakeAPI())
        c = hf.Controller(menu)
        menu.page = 'settings'; menu.refresh(); menu.enter('hdmi-audio')
        with patch('builtins.print'), patch.object(hf, 'airplay_state', return_value=('iPhone', '')):
            view = c.view()
        self.assertEqual(view['page'], 'mirror')
        self.assertEqual((menu.page, menu.stack, c.menu_hidden), ('home', [], True))
        menu.enter('settings')
        with patch.object(hf, 'airplay_state', return_value=('iPhone', '')):
            c.view()
        self.assertEqual(menu.page, 'settings')   # only on the start of mirroring
        with patch.object(hf, 'airplay_state', return_value=(None, '')):
            self.assertEqual(c.view()['page'], 'settings')


if __name__ == '__main__':
    unittest.main()
