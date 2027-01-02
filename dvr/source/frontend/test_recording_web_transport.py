"""Web transport commands belong to the current recording's native player."""
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_web_interface as wi

hf = wi.hf
LOCAL = ('/media/recordings/show.ts', '/media/index/show.nav')
KEYS = tuple(k for k in hf.WEB_TRANSPORT_KEYS if k != 'LIVE')


class RecordingBase(wi.Base):
    def start_recording(self, active=False, local=LOCAL):
        with patch.object(hf, 'local_recording', return_value=local), \
             patch.object(hf, 'growing_recording', return_value=local):
            with self.c.lock:
                self.c._begin('/dvrfile/' + wi.RECORDING, {'title': 'Recorded show'}, active)

    def setUp(self):
        super().setUp()
        self.start_recording()

    def press(self, *keys):
        for key in keys:
            self.assertTrue(self.c.remote_press(key))


class RecordingTransport(RecordingBase):
    def test_transport_and_logical_volume_reach_recording_in_order(self):
        with tempfile.TemporaryDirectory() as folder, hf.LiveMenuFocus(self.c, folder) as focus:
            self.press(*KEYS)
            for _ in KEYS:
                self.c.service_web_transport()
            self.assertEqual(focus.keys.read_text(), ''.join(k + '\n' for k in KEYS))
            self.assertEqual(self.c.web_transport, [])
            self.assertFalse(self.c.live_return.is_set())

    def test_startup_keeps_commands_until_recording_player_is_ready(self):
        self.press('PLAY_PAUSE', 'PLAY_PAUSE', 'REWIND')
        self.c.service_web_transport()
        self.assertEqual(self.c.web_transport, ['PLAY_PAUSE', 'PLAY_PAUSE', 'REWIND'])
        with tempfile.TemporaryDirectory() as folder, hf.LiveMenuFocus(self.c, folder) as focus:
            for _ in range(3):
                self.c.service_web_transport()
            self.assertEqual(focus.keys.read_text(), 'PLAY_PAUSE\nPLAY_PAUSE\nREWIND\n')

    def test_go_live_is_refused_without_changing_recording(self):
        with self.assertRaisesRegex(ValueError, 'only during live TV'):
            self.press('LIVE')
        self.assertEqual(self.c.web_transport, [])
        self.assertFalse(self.c.interrupt.is_set())
        self.assertFalse(self.c.live_return.is_set())

    def test_http_fallback_explains_unavailable_seeking_but_allows_pause_and_volume(self):
        self.start_recording(local=None)
        for key in ('REWIND', 'FAST_FORWARD', 'SKIP_BACK', 'SKIP_FORWARD'):
            with self.assertRaisesRegex(ValueError, 'local playback index'):
                self.press(key)
        self.press('PLAY_PAUSE', 'MUTE')
        self.assertEqual(self.c.web_transport, ['PLAY_PAUSE', 'MUTE'])

    def test_old_player_refuses_new_input_and_discards_early_queued_input(self):
        self.press('PLAY_PAUSE')
        self.c.recording_transport = False
        with self.assertRaisesRegex(ValueError, 'current Phoenix player'):
            self.press('REWIND')
        self.c.service_web_transport()
        self.assertEqual(self.c.web_transport, [])
        self.assertIn('current Phoenix player', self.c.notice)

    def test_standby_overlay_passthrough_and_queue_limit_keep_their_guards(self):
        self.c.standby = True
        with self.assertRaisesRegex(ValueError, 'Start live TV or a recording'):
            self.press('PLAY_PAUSE')
        self.c.standby = False
        self.c.overlay = True
        with self.assertRaisesRegex(ValueError, 'Close the TV menu'):
            self.press('PLAY_PAUSE')
        self.press('VOL_UP')
        self.c.menu.viewing.save(hdmi_audio='dolby')
        with self.assertRaisesRegex(ValueError, 'Passthrough'):
            self.press('MUTE')
        self.c.menu.viewing.save(hdmi_audio='pcm')
        self.c.overlay = False
        self.press(*(['REWIND'] * (hf.REMOTE_QUEUE - 1)))
        with self.assertRaisesRegex(ValueError, 'busy'):
            self.press('REWIND')

    def test_stop_and_replacement_cannot_replay_commands_on_the_next_recording(self):
        with tempfile.TemporaryDirectory() as folder:
            with hf.LiveMenuFocus(self.c, folder) as previous:
                self.press('REWIND', 'MUTE')
                self.assertTrue(self.c.remote_press('STOP'))
                self.assertEqual(self.c.remote_wait(.01), [])
                self.c.service_web_transport()
                self.assertEqual(previous.keys.read_bytes(), b'')
                self.assertEqual(self.c.web_transport, [])
            self.c.interrupt.clear()
            self.start_recording()
            with hf.LiveMenuFocus(self.c, folder) as current:
                self.assertNotEqual(previous.keys, current.keys)
                self.assertFalse(previous.keys.exists())
                self.assertEqual(current.keys.read_bytes(), b'')
                self.press('PLAY_PAUSE')
                self.c.service_web_transport()
                self.assertEqual(current.keys.read_text(), 'PLAY_PAUSE\n')

    def test_recording_status_reports_pause_scan_and_player_volume(self):
        with tempfile.TemporaryDirectory() as folder, hf.LiveMenuFocus(self.c, folder):
            for native, expected in (({'state': 1, 'rate': 1000}, 'Playing'),
                                     ({'state': 2, 'rate': 0}, 'Paused'),
                                     ({'rate': -5000}, 'Rewind 5x'),
                                     ({'rate': 20000}, 'Fast forward 20x'),
                                     ({'buffering': 1}, 'Buffering')):
                with patch.object(hf, 'read_player_status', return_value=dict(native, vol=7, mute=1)):
                    playing = self.c.web_status()['playing']
                self.assertEqual(playing['state'], expected)
                self.assertEqual((playing['volume'], playing['muted'], playing['live']), (7, True, False))

    def test_unstarted_recording_does_not_show_stale_live_volume_or_live_state(self):
        with patch.object(hf, 'read_player_status', return_value={'vol': 19, 'mute': 1}) as read:
            playing = self.c.web_status()['playing']
        read.assert_not_called()
        self.assertEqual((playing['state'], playing['volume'], playing['muted']), ('Playing', -1, False))


class RecordingRunner(RecordingBase):
    def runner(self, launch, stop_player=None, **options):
        return hf.Runner(self.c, Mock(), launch, threading.Event(), {}, settle=0, overlay=True,
                         stop_player=stop_player or (lambda p: None), **options)

    def play(self, active=False, fail_launch=False, indexed=True):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        index = root/'index'; index.mkdir()
        local = LOCAL + ('follow',) if active else LOCAL
        self.start_recording(active=active, local=local)
        received, environments, stopped = [], [], []
        class Process:
            returncode = 0
            polls = 0
            def poll(process):
                process.polls += 1
                received.append(self.c.player_focus.keys.read_text())
                return None if process.polls <= len(KEYS) else 0
        def launch(*args):
            environments.append((args, dict(hf.PLAYER_EXTRA_ENV), self.c.player_focus))
            if fail_launch:
                raise OSError('Launch failed')
            self.press(*KEYS)
            return Process()
        def stop(process):
            if process is not None:
                stopped.append(self.c.player_focus.keys.exists())
        runner = self.runner(launch, stop, index_dir=index, launch_index=lambda *args: Mock())
        with patch.object(hf, 'ROOT', root/'chroot'), patch.object(hf, 'player_program', return_value='phoenix'), \
             patch.object(hf.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='live-menu-focus-v1 web-remote-v1')), \
             patch.object(hf, 'file_audio_args', return_value=[]), \
             patch.object(hf, 'wait_for_recording_index', return_value=indexed), patch.object(hf, 'stop_group'):
            if fail_launch:
                with self.assertRaisesRegex(OSError, 'Launch failed'):
                    runner.play('/dvrfile/' + wi.RECORDING, active, local)
            else:
                runner.play('/dvrfile/' + wi.RECORDING, active, local)
        self.assertIsNone(self.c.player_focus)
        self.assertIsNone(self.c.recording_transport)
        self.assertIsNone(self.c.pending)
        self.assertEqual(list((root/'chroot/tmp').glob('live-menu-*')), [])
        self.assertNotIn('PLAYER_KEYS_FILE', hf.PLAYER_EXTRA_ENV)
        return received, environments, stopped

    def test_completed_recording_launches_with_native_queue_and_cleans_it_after_stop(self):
        received, environments, stopped = self.play()
        args, env, focus = environments[0]
        self.assertEqual(args, (*LOCAL[:1], False, LOCAL[1]))
        self.assertEqual(env['PLAYER_KEYS_FILE'], '/tmp/' + focus.keys.name)
        self.assertEqual(env['PLAYER_MENU_FILE'], '/tmp/' + focus.path.name)
        self.assertEqual(received[-1], ''.join(k + '\n' for k in KEYS))
        self.assertEqual(stopped, [True])

    def test_growing_recording_uses_the_same_session_queue(self):
        received, environments, stopped = self.play(active=True)
        self.assertTrue(environments[0][0][1])
        self.assertEqual(received[-1], ''.join(k + '\n' for k in KEYS))
        self.assertEqual(stopped, [True])

    def test_launch_failure_cleans_native_queue_and_resets_controller(self):
        self.play(fail_launch=True)

    def test_index_failure_cleans_focus_without_launching_player(self):
        received, environments, stopped = self.play(active=True, indexed=False)
        self.assertEqual((received, environments, stopped), ([], [], []))

    def test_feature_probe_rejects_old_vendor_and_failed_players_without_blocking_playback(self):
        runner = self.runner(Mock())
        with patch.object(hf, 'player_program', return_value='vendor'), patch.object(hf.subprocess, 'run') as probe:
            self.assertFalse(runner._recording_transport_available())
            probe.assert_not_called()
        for answer in (SimpleNamespace(returncode=1, stdout=''),
                       SimpleNamespace(returncode=0, stdout='live-menu-focus-v1')):
            runner = self.runner(Mock())
            with patch.object(hf, 'player_program', return_value='phoenix'), patch.object(hf.subprocess, 'run', return_value=answer):
                self.assertFalse(runner._recording_transport_available())
        runner = self.runner(Mock())
        with patch.object(hf, 'player_program', return_value='phoenix'), \
             patch.object(hf.subprocess, 'run', side_effect=subprocess.TimeoutExpired('player', 3)):
            self.assertFalse(runner._recording_transport_available())

    def test_successful_feature_probe_is_cached(self):
        runner = self.runner(Mock())
        with patch.object(hf, 'player_program', return_value='phoenix'), \
             patch.object(hf.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='live-menu-focus-v1 web-remote-v1')) as probe:
            self.assertTrue(runner._recording_transport_available())
            self.assertTrue(runner._recording_transport_available())
            probe.assert_called_once()
