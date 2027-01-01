"""Timeshift preferences, safe sizing and capture independent of playback."""
import io
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_frontend
import html_frontend as hf

CHANNEL = test_frontend.CHANNEL
STREAM = '/stream/channel/' + CHANNEL + '?profile=pass'
GB = 10**9


class OptionsTests(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.menu = hf.native.Menu(test_frontend.FakeAPI())
        self.menu.viewing = hf.native.ViewingSettings(self.root/'viewing.json')
        self.settings = self.menu.viewing
        self.controller = hf.Controller(self.menu)
        self.controller.led = lambda *a: None
        self.controller.standby_file = self.root/'standby'

    def test_default_and_selected_modes_persist(self):
        self.menu.enter('settings')
        self.menu.selection = next(i for i, row in enumerate(self.menu.items) if row[1] == 'timeshift-options')
        self.menu.command('OK')
        self.assertIn('Default (4 hours)', self.menu.items[0][0])
        self.assertTrue(self.menu.items[4][0].startswith('\u2713'))
        self.menu.selection = 3; self.menu.command('OK')
        self.assertTrue(self.settings.continuous_buffer)
        self.assertTrue(self.menu.items[3][0].startswith('\u2713'))
        self.assertFalse(self.menu.items[4][0].startswith('\u2713'))
        self.assertTrue(hf.native.ViewingSettings(self.settings.path).continuous_buffer)
        self.menu.command('DOWN'); self.menu.command('OK')
        self.assertFalse(self.settings.continuous_buffer)

    def test_limit_uses_ninety_percent_of_free_not_total_space(self):
        with patch.object(hf.native.shutil, 'disk_usage', return_value=SimpleNamespace(total=1000*GB, free=10*GB+123)):
            self.assertEqual(self.settings.max_buffer_gb(), 9)

    def test_custom_size_arrows_clamp_and_ok_saves(self):
        with patch.object(self.settings, 'max_buffer_gb', return_value=3):
            self.menu.enter('timeshift-size'); self.menu.command('DOWN'); self.menu.command('OK')
            for _ in range(10): self.menu.command('UP')
            self.assertEqual(self.menu.buffer_draft, 3)
            self.assertIsNone(self.settings.buffer_gb)
            self.menu.command('DOWN')
            self.menu.command('OK')
        self.assertEqual(self.settings.buffer_gb, 2)
        self.assertEqual(hf.native.ViewingSettings(self.settings.path).buffer_gb, 2)

    def test_custom_cancel_preserves_previous_size(self):
        self.settings.save(timeshift_gb=2)
        with patch.object(self.settings, 'max_buffer_gb', return_value=10):
            self.menu.enter('timeshift-size'); self.menu.command('DOWN'); self.menu.command('OK')
            self.menu.command('UP'); self.menu.command('BACK')
        self.assertEqual(self.settings.buffer_gb, 2)
        self.menu.selection = 0; self.menu.command('OK')
        self.assertIsNone(self.settings.buffer_gb)

    def test_disk_space_is_rechecked_when_saving(self):
        self.menu.buffer_draft = 5
        with patch.object(self.settings, 'max_buffer_gb', return_value=5):
            self.menu.enter('timeshift-custom')
        with patch.object(self.settings, 'max_buffer_gb', return_value=4):
            with self.assertRaisesRegex(ValueError, 'space changed'):
                self.menu.command('OK')
        self.assertIsNone(self.settings.buffer_gb)

    def test_no_space_or_missing_disk_disables_custom_save(self):
        for result in (0, OSError('disk absent')):
            with self.subTest(result=result), patch.object(self.settings, 'max_buffer_gb') as limit:
                if isinstance(result, Exception): limit.side_effect = result
                else: limit.return_value = result
                self.menu.enter('timeshift-custom')
                self.assertEqual(self.menu.items, [('Back', 'back')])
                self.assertIn('Not enough', self.menu.message)

    def test_invalid_saved_values_fall_back_to_default(self):
        for value in (True, -1, 0, '10', [], 1.5):
            self.settings.data['timeshift_gb'] = value
            self.assertIsNone(self.settings.buffer_gb)
        self.settings.data['timeshift_continuous'] = 'yes'
        self.assertFalse(self.settings.continuous_buffer)

    def test_continuous_overrides_idle_timeout(self):
        self.settings.save(timeshift_continuous=True)
        c = self.controller
        c.pending = (STREAM, False, None)
        c.playing = {'live': True, 'channel': CHANNEL}
        c.overlay = True
        c.menu_activity = time.monotonic() - 700
        c.maintenance()
        self.assertFalse(c.interrupt.is_set())
        self.settings.save(timeshift_continuous=False)
        c.maintenance()
        self.assertFalse(c.interrupt.is_set())

    def shift(self):
        ts = Mock(spec=hf.Timeshift)
        ts.stream = STREAM
        ts.source = hf.MANAGER + '/live/191625000/1'
        ts.api = self.menu.api
        ts.running.return_value = True
        ts.writer = Mock()
        return ts

    def runner(self, ts, stop=None):
        return hf.Runner(self.controller, lambda: None, lambda *a: hf._Finished(), stop or threading.Event(), {},
                         timeshift=ts, overlay=True, stop_player=lambda player: None)

    def test_standby_keeps_buffer_but_default_and_shutdown_stop_it(self):
        for continuous, shutdown in ((True, False), (False, False), (True, True)):
            with self.subTest(continuous=continuous, shutdown=shutdown):
                self.settings.save(timeshift_continuous=continuous)
                ts = self.shift(); runner = self.runner(ts)
                self.controller.standby = True
                self.controller.pending = (STREAM, False, None)
                self.controller.playing = {'live': True}
                self.controller.interrupt.set()
                if shutdown: runner.stop.set()
                with patch.object(runner, '_live_tuner', return_value=hf._Finished()), patch.object(hf, 'manager_decode') as decode:
                    runner.play(STREAM, False)
                self.assertEqual(ts.stop.called, not continuous or shutdown)
                if continuous and not shutdown: decode.assert_called_once_with(False)

    def test_recording_playback_keeps_existing_continuous_buffer(self):
        self.settings.save(timeshift_continuous=True, channel=CHANNEL)
        ts = self.shift(); runner = self.runner(ts)
        self.controller.pending = ('/dvrfile/' + 'b'*32, False, None)
        self.controller.playing = {'live': False}
        with patch.object(hf, 'file_audio_args', return_value=[]):
            runner.play('/dvrfile/' + 'b'*32, False, ('/media/recordings/saved.ts', '/media/index/saved.nav'))
        ts.stop.assert_not_called()
        ts.begin.assert_not_called()

    def test_background_capture_uses_reserved_tuner_without_decoding(self):
        self.settings.save(timeshift_continuous=True, channel=CHANNEL)
        ts = self.shift(); ts.running.return_value = False
        runner = self.runner(ts)
        with patch.object(hf, 'live_tuner_url', return_value=hf.MANAGER + '/live/191625000/1/7'):
            runner._background_buffer()
            runner._background_buffer()  # Retry throttling prevents repeated tune requests.
        ts.begin.assert_called_once_with(STREAM, source=hf.MANAGER + '/buffer/191625000/1/7', background=True)

    def test_default_stops_background_capture_without_tuning(self):
        ts = self.shift(); runner = self.runner(ts)
        runner._background_buffer()
        ts.stop.assert_called_once()
        ts.begin.assert_not_called()


class BufferTests(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_custom_and_default_capacity_are_runtime_clamped(self):
        settings = hf.native.ViewingSettings(self.root/'viewing.json')
        settings.save(timeshift_gb=10)
        ts = hf.Timeshift(None, folder=self.root)
        with patch.object(hf.shutil, 'disk_usage', return_value=SimpleNamespace(free=5*GB)):
            ts.configure(settings)
        self.assertEqual(ts.max_bytes, 45*GB//10)
        self.assertIsNone(ts.keep_seconds)
        self.assertEqual(ts.reserve_bytes, GB//2)
        settings.save(timeshift_gb=None)
        with patch.object(hf.shutil, 'disk_usage', return_value=SimpleNamespace(free=100*GB)):
            ts.configure(settings)
        self.assertEqual(ts.max_bytes, hf.TIMESHIFT_MAX_BYTES)
        self.assertEqual(ts.keep_seconds, 4*3600)

    def test_same_channel_reattaches_without_deleting_buffer(self):
        ts = hf.Timeshift(None, folder=self.root)
        ts.stream = STREAM; ts.writer = Mock()
        ts.writer.is_alive.return_value = True
        (self.root/'live.ts').write_bytes(b'buffer history')
        ts.written = 14
        with patch.object(ts, 'stop') as stop:
            self.assertTrue(ts.begin(STREAM))
        stop.assert_not_called()
        self.assertEqual((self.root/'live.ts').read_bytes(), b'buffer history')

    def test_rolling_byte_limit_keeps_recording_beyond_capacity(self):
        # Make each upstream read a fixed small chunk, independent of requested size.
        api = SimpleNamespace(open=lambda stream: SimpleNamespace())
        class Stream(io.BytesIO):
            def read(self, n): return super().read(16)
        api.open = lambda stream: Stream(b'x'*320)
        ts = hf.Timeshift(api, folder=self.root, max_bytes=64, keep_seconds=None, punch=lambda fd, length: True)
        with patch.object(hf, 'TIMESHIFT_PUNCH_STEP', 16):
            ts._record(STREAM, self.root/'live.ts', threading.Event())
        self.assertEqual(ts.written, 320)
        self.assertLessEqual(ts.written-ts.freed, 64)

    def test_unsupported_hole_punch_stops_before_exceeding_size(self):
        class Stream(io.BytesIO):
            def read(self, n): return super().read(16)
        api = SimpleNamespace(open=lambda stream: Stream(b'x'*320))
        ts = hf.Timeshift(api, folder=self.root, max_bytes=64, keep_seconds=None, punch=lambda fd, length: False)
        with patch.object(hf, 'TIMESHIFT_PUNCH_STEP', 16):
            ts._record(STREAM, self.root/'live.ts', threading.Event())
        self.assertEqual(ts.written, 64)
        self.assertEqual((self.root/'live.ts').stat().st_size, 64)

    def test_low_space_stops_before_writing(self):
        api = SimpleNamespace(open=lambda stream: io.BytesIO(b'packet'))
        ts = hf.Timeshift(api, folder=self.root)
        ts.settings = Mock(); ts.configure = Mock(); ts.reserve_bytes = 100
        with patch.object(hf.shutil, 'disk_usage', return_value=SimpleNamespace(free=0)):
            ts._record(STREAM, self.root/'live.ts', threading.Event())
        self.assertEqual(ts.written, 0)

    def test_still_stopping_writer_prevents_start_of_another_capture(self):
        ts = hf.Timeshift(None, folder=self.root)
        ts.writer = Mock(); ts.writer.is_alive.return_value = True
        self.assertFalse(ts.begin(STREAM))
        ts.writer.join.assert_called_once_with(2)

    def test_changing_channel_releases_old_capture_before_starting_new_one(self):
        ts = hf.Timeshift(None, folder=self.root, launch_index=lambda *a: None)
        old = Mock(); old.is_alive.return_value = False
        ts.writer, ts.stream = old, STREAM
        (self.root/'live.ts').write_bytes(b'old channel')
        other = '/stream/channel/' + 'b'*32 + '?profile=pass'
        with patch.object(hf.threading, 'Thread') as thread:
            self.assertTrue(ts.begin(other))
        old.join.assert_called_once_with(2)
        thread.return_value.start.assert_called_once()
        self.assertEqual(ts.stream, other)
        self.assertFalse((self.root/'live.ts').exists())

    def test_background_audio_metadata_survives_reclaiming_start_of_file(self):
        from test_html_frontend import pat_pmt
        data = pat_pmt() + b'\x47' * (188*100)
        api = SimpleNamespace(open=lambda stream: io.BytesIO(data))
        ts = hf.Timeshift(api, folder=self.root)
        ts._record(STREAM, self.root/'live.ts', threading.Event())
        self.assertTrue(ts.streams)
        (self.root/'live.ts').write_bytes(b'\x00' * len(data))
        self.assertEqual(hf.audio_args(ts.wait_streams(threading.Event(), 0)),
                         ['-audio', str(0x289), '-audio_type', 'ac3'])

    def test_sidecar_retains_video_pcr_and_tracks_rolling_window(self):
        from test_html_frontend import pat_pmt
        ts = hf.Timeshift(None, folder=self.root)
        ts.started_at = time.time() - 3 * 86400
        data = bytearray(pat_pmt())
        data[188 + 5 + 8:188 + 5 + 10] = bytes([0xe0, 135])
        ts.streams, ts.pcr = hf.stream_pids(data, metadata=True)
        ts.freed, ts.freed_at = 64 << 20, ts.started_at + 3 * 86400 - 14400
        env = ts.playback_env()
        fields = (self.root/'live.ts.meta').read_text().split()
        self.assertEqual(fields[:2], ['PHOENIX_TIMESHIFT_V1', env['PLAYER_BUFFER_ID']])
        self.assertEqual(fields[2:7], ['511', 'h264', '649', 'ac3', '135'])
        self.assertEqual(int(fields[7]), (3 * 86400 - 14400) * 1000 + 3000)
        self.assertFalse((self.root/'live.ts.meta.new').exists())
        ts._remove()
        self.assertFalse((self.root/'live.ts.meta').exists())

    def test_metadata_recovery_reads_retained_packets_after_reclaimed_header(self):
        from test_html_frontend import pat_pmt
        ts = hf.Timeshift(None, folder=self.root)
        ts.started_at = time.time() - 20000
        ts.freed = 188 * 100
        (self.root/'live.ts').write_bytes(b'\0' * ts.freed + pat_pmt())
        ts.playback_env()
        self.assertIn((511, 'h264'), ts.streams)
        self.assertEqual(ts.pcr, 511)

    def test_channel_change_discards_sidecar_and_changes_session(self):
        ts = hf.Timeshift(None, folder=self.root, launch_index=lambda *a: None)
        ts.streams, ts.pcr = [(519, 'mpeg2'), (720, 'mpeg')], 135
        ts._metadata()
        old_session = ts.session
        self.assertTrue((self.root/'live.ts.meta').exists())
        with patch.object(hf.threading, 'Thread'):
            self.assertTrue(ts.begin(STREAM))
        self.assertNotEqual(ts.session, old_session)
        self.assertFalse((self.root/'live.ts.meta').exists())

    def test_launch_passes_metadata_only_for_current_buffer(self):
        from test_html_frontend import pat_pmt
        ts = hf.Timeshift(None, folder=self.root)
        ts.streams, ts.pcr = hf.stream_pids(pat_pmt(), metadata=True)
        seen = []
        runner = hf.Runner.__new__(hf.Runner)
        runner.timeshift = ts
        runner.launch_player = lambda *args: seen.append(dict(hf.PLAYER_EXTRA_ENV))
        runner._launch(ts.chroot_dir + '/live.ts', True, ts.chroot_dir + '/live.nav')
        self.assertEqual(seen[0]['PLAYER_BUFFER_ID'], ts.session)
        self.assertNotIn('PLAYER_BUFFER_ID', hf.PLAYER_EXTRA_ENV)
        runner._launch('/media/recordings/test.ts', False, None)
        self.assertNotIn('PLAYER_BUFFER_ID', seen[1])


if __name__ == '__main__':
    unittest.main()
