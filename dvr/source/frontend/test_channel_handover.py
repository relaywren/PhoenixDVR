"""Channel changes preempt old capture, startup waits and transient tuner cleanup."""
import http.server
import io
import subprocess
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import test_frontend
import html_frontend as hf
from test_html_frontend import Base, pat_pmt

STREAM = '/stream/channel/' + test_frontend.CHANNEL + '?profile=pass'
OTHER = '/stream/channel/' + 'c' * 32 + '?profile=pass'


class CaptureTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.release = threading.Event()
        self.received = threading.Event()
        self.requests = []
        self.authorizations = []
        self.mode = 'body'
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.requests.append(self.path)
                owner.authorizations.append(self.headers.get('Authorization', ''))
                owner.received.set()
                if owner.mode == 'auth' and not self.headers.get('Authorization'):
                    self.send_response(401)
                    self.send_header('WWW-Authenticate', 'Digest realm="test", nonce="nonce", qop="auth", algorithm=MD5')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                if owner.mode == 'headers':
                    owner.release.wait(5)
                    return
                if owner.mode == 'busy' or owner.mode == 'busy_once' and len(owner.requests) == 1:
                    self.send_error(503, 'Previous live session is releasing')
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'video/mp2t')
                self.end_headers()
                try:
                    self.wfile.write(pat_pmt() + b'\x47' * (188 * 300))
                    self.wfile.flush()
                except OSError:
                    pass
                owner.release.wait(5)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.release.set)
        self.url = 'http://127.0.0.1:%d' % self.server.server_port
        self.ts = hf.Timeshift(None, folder=self.folder, launch_index=lambda *args: None)
        self.addCleanup(self.ts.stop)

    def wait_for(self, condition):
        deadline = time.monotonic() + 2
        while not condition() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(condition())

    def test_channel_cancel_interrupts_blocked_body_read_and_discards_old_files(self):
        self.assertTrue(self.ts.begin(STREAM, source=self.url+'/live/191625000/1'))
        self.wait_for(lambda: self.ts.written >= 188*256)
        time.sleep(.05)  # the writer is now waiting for its next body chunk
        started = time.monotonic()
        self.ts.cancel()
        self.assertTrue(self.ts.stop())
        self.assertLess(time.monotonic()-started, 1)
        self.assertIsNone(self.ts.error)   # deliberate cancellation is not a reception failure
        self.assertFalse((self.folder/'live.ts').exists())

    def test_channel_cancel_interrupts_response_headers_for_authenticated_api_transport(self):
        self.mode = 'headers'
        self.ts.api = hf.native.API({'url': self.url, 'username': 'viewer', 'password': 'test'})
        self.assertTrue(self.ts.begin(STREAM))
        self.assertTrue(self.received.wait(2))
        started = time.monotonic()
        self.ts.cancel()
        self.assertTrue(self.ts.stop())
        self.assertLess(time.monotonic()-started, 1)
        self.assertIsNone(self.ts.error)

    def test_transient_reserved_tuner_busy_retries_same_capture(self):
        self.mode = 'busy_once'
        self.assertTrue(self.ts.begin(STREAM, source=self.url+'/live/191625000/1'))
        self.wait_for(lambda: self.ts.written >= 188*256)
        self.assertEqual(len(self.requests), 2)
        self.assertIsNone(self.ts.error)
        self.assertEqual(self.ts.source, self.url+'/live/191625000/1')

    def test_capture_keeps_digest_auth_and_cancellation_does_not_close_other_requests(self):
        self.mode = 'auth'
        api = hf.native.API({'url': self.url, 'username': 'viewer', 'password': 'test'})
        shared_parent = api.auth.parent
        self.ts.api = api
        self.assertTrue(self.ts.begin(STREAM))
        self.wait_for(lambda: self.ts.written >= 188*256)
        with api.open('/unrelated-stream') as other:
            self.assertEqual(len(other.read(188)), 188)
            self.ts.cancel()
            self.assertTrue(self.ts.stop())
            self.assertEqual(len(other.read(188)), 188)
        self.assertIs(api.auth.parent, shared_parent)
        self.assertTrue(any(value.startswith('Digest ') for value in self.authorizations))

    def test_new_channel_cancels_busy_retry_without_waiting_for_retry_budget(self):
        self.mode = 'busy'
        self.ts.begin(STREAM, source=self.url+'/live/191625000/1')
        self.assertTrue(self.received.wait(2))
        started = time.monotonic()
        self.ts.cancel()
        self.assertTrue(self.ts.stop())
        self.assertLess(time.monotonic()-started, 1)
        self.assertLessEqual(len(self.requests), 2)

    def test_permanent_busy_has_bounded_retries(self):
        self.mode = 'busy'
        started = time.monotonic()
        self.ts.begin(STREAM, source=self.url+'/live/191625000/1')
        self.ts.writer.join(3.5)
        self.assertFalse(self.ts.writer.is_alive())
        self.assertLess(time.monotonic()-started, 3.5)
        self.assertEqual(self.ts.error.code, 503)
        self.assertGreater(len(self.requests), 1)

    def test_late_old_session_cannot_truncate_new_channel_or_metadata(self):
        target = self.folder/'live.ts'
        target.write_bytes(b'new channel')
        self.ts.session = 'new-session'
        self.ts.api = Mock()
        self.ts._record(STREAM, target, threading.Event(), session='old-session')
        self.ts.api.open.assert_not_called()
        self.assertEqual(target.read_bytes(), b'new channel')
        self.assertEqual(self.ts.written, 0)

    def test_data_returned_after_cancel_is_not_written(self):
        halt = threading.Event()

        class Late(io.BytesIO):
            def read(self, count):
                halt.set()
                return pat_pmt()

        self.ts.api = Mock()
        self.ts.api.open.return_value = Late()
        self.ts._record(STREAM, self.folder/'live.ts', halt)
        self.assertEqual(self.ts.written, 0)
        self.assertEqual((self.folder/'live.ts').read_bytes(), b'')

    def test_new_channel_interrupts_buffer_lead_and_never_returns_obsolete_playback(self):
        indexed = threading.Event()
        interrupt = threading.Event()

        def capture(stream, target, halt, *args):
            target.write_bytes(pat_pmt())
            self.ts.started_at, self.ts.written = time.time(), 188*256
            halt.wait(5)

        def index(*args):
            (self.folder/'live.nav').write_bytes(b'index')
            indexed.set()
            return None

        self.ts._record = capture
        self.ts.launch_index = index
        self.ts.ready_bytes = 188*256
        self.ts.lead_seconds = 30
        results = []
        with patch.object(self.ts, '_read_streams', return_value=[]):
            worker = threading.Thread(target=lambda: results.append(self.ts.start(
                STREAM, hf.PlaybackStop(threading.Event(), interrupt))))
            worker.start()
            self.assertTrue(indexed.wait(2))
            started = time.monotonic()
            interrupt.set()
            worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic()-started, 1)
        self.assertEqual(results, [None])
        self.assertFalse(self.ts.buffering)


class HandoverTests(Base):
    def setUp(self):
        super().setUp()
        self.ts = Mock(spec=hf.Timeshift)
        self.ts.stream = STREAM
        self.ts.source = hf.MANAGER+'/live/191625000/1'
        self.c.timeshift = self.ts
        self.c.pending = (STREAM, False, None)
        self.c.playing = {'live': True, 'channel': test_frontend.CHANNEL}

    def test_zap_cancels_capture_and_pause_without_touching_recordings(self):
        self.c.live_switch.set()
        self.c._zap({'uuid': 'c'*32, 'name': 'Other'})
        self.ts.cancel.assert_called_once()
        self.assertTrue(self.c.interrupt.is_set())
        self.assertFalse(self.c.live_switch.is_set())
        self.assertEqual(self.c.next_play[0], OTHER)
        self.assertFalse(any(post for _, _, post in self.api.calls))

    def test_menu_or_guide_replacement_cancels_old_capture(self):
        self.c._replace_playback(OTHER, {'name': 'Other'}, False)
        self.ts.cancel.assert_called_once()
        self.assertEqual(self.c.next_play[0], OTHER)

    def test_latest_channel_selection_supersedes_an_earlier_queued_channel(self):
        self.c._replace_playback(OTHER, {}, False)
        self.c._replace_playback(STREAM, {}, False)
        self.assertEqual(self.c.next_play[0], STREAM)

    def test_shared_window_channel_change_stops_borrower_before_capture_owner(self):
        self.c.live_shared_window=True
        self.c._zap({'uuid':'c'*32})
        self.assertTrue(self.c.interrupt.is_set());self.ts.cancel.assert_not_called()
        events=[];runner=self.runner();player=object()
        runner._mapped_player=player;runner._mapped_stack=Mock()
        runner.stop_player=lambda p:events.append('player stopped')
        self.ts.cancel.side_effect=lambda:events.append('capture cancelled')
        runner._stop_player(player)
        self.assertEqual(events,['player stopped','capture cancelled'])
        self.assertFalse(self.c.live_shared_window)

    def test_web_channel_selection_uses_the_same_cancellation(self):
        self.c.web_watch(OTHER, {'channelUuid': 'c'*32})
        self.ts.cancel.assert_called_once()
        self.assertEqual(self.c.next_play[0], OTHER)

    def test_new_web_selection_cancels_older_channel_preview_and_digit_timers(self):
        digit_timer, channel_timer = Mock(), Mock()
        self.c.digits, self.c.digit_timer = '7', digit_timer
        self.c.channel_pick, self.c.channel_timer = {'uuid': 'd'*32}, channel_timer
        self.c.web_watch(OTHER, {'channelUuid': 'c'*32})
        self.assertEqual(self.c.digits, '')
        self.assertIsNone(self.c.channel_pick)
        digit_timer.cancel.assert_called_once()
        channel_timer.cancel.assert_called_once()
        self.c._channel_due(force=True)  # a timer already dispatched cannot replace this selection
        self.assertEqual(self.c.next_play[0], OTHER)

    def test_recording_selection_preserves_continuous_live_capture(self):
        self.c._replace_playback('/dvrfile/' + test_frontend.RECORDING, {}, False)
        self.ts.cancel.assert_not_called()

    def runner(self):
        return hf.Runner(self.c, lambda: None, Mock(return_value=hf._Finished()), threading.Event(), {},
                         timeshift=self.ts, overlay=True, stop_player=lambda *args: None)

    def test_direct_tuner_fallback_does_not_wait_for_buffer_lead(self):
        runner = self.runner()
        with patch.object(runner, '_live_tuner', return_value=None), \
                patch.object(runner, '_live_direct', return_value=hf._Finished()) as relay:
            runner.play(STREAM, False)
        relay.assert_called_once()
        self.ts.start.assert_not_called()

    def test_channel_change_overrides_explicit_buffer_start_mode(self):
        runner = self.runner()
        runner.last_live_stream = STREAM
        with patch.object(hf, 'tuning', return_value='buffer'), \
                patch.object(runner, '_live_tuner', return_value=hf._Finished()) as direct:
            runner.play(OTHER, False)
        direct.assert_called_once_with(OTHER)
        self.ts.start.assert_not_called()

    def test_channel_change_during_startup_does_not_launch_old_fallback(self):
        runner = self.runner()
        def pending_change(stream):
            self.c._zap({'uuid': 'c'*32})
            return None
        with patch.object(runner, '_live_tuner', side_effect=pending_change), \
                patch.object(runner, '_live_direct') as relay:
            runner.play(STREAM, False)
        relay.assert_not_called()
        runner.launch_player.assert_not_called()
        self.ts.start.assert_not_called()
        self.assertEqual(self.c.pending[0], OTHER)

    def test_channel_handover_discards_buffer_even_with_continuous_capture(self):
        self.c.menu.viewing.save(timeshift_continuous=True)
        self.c._zap({'uuid': 'c'*32})
        runner = self.runner()
        with patch.object(runner, '_live_tuner', return_value=hf._Finished()), \
                patch.object(hf, 'manager_decode') as decode:
            runner.play(STREAM, False)
        self.ts.stop.assert_called_once()
        decode.assert_not_called()

    def test_channel_handover_shortens_only_the_display_player_termination_grace(self):
        runner = self.runner()
        runner.stop_player = hf.native.terminate
        self.c.next_play = (OTHER, {}, False)
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired('display-player', 1), 0]
        runner._stop_player(child)
        self.assertEqual(child.wait.call_args_list[0].kwargs, {'timeout': 1})
        child.terminate.assert_called_once()
        child.kill.assert_called_once()
        self.assertFalse(any(post for _, _, post in self.api.calls))


if __name__ == '__main__':
    unittest.main()
