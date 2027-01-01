"""Seekable network cache, index admission, live buffering and launch lifecycle."""
import contextlib
import io
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

import network_cache as cachemod
import network_player as network
from test_network_player import TS, Peer, HttpPeer
import test_html_frontend as existing


def memory_source(data=TS, live=False, expected=None):
    @contextlib.contextmanager
    def opened():
        stream = io.BytesIO(data)
        stream.expected_size = expected
        yield stream
    return types.SimpleNamespace(is_live=live, config={}, open=opened)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.parent = self.root/'cache'

    def cache(self, size=16 << 20):
        return cachemod.Cache(self.parent, size)

    def test_http_full_stage_identical_and_private_cleanup(self):
        with HttpPeer() as peer, self.cache() as cache:
            directory = cache.directory
            source = network.Source({'type': 'http', 'url': peer.url})
            self.assertEqual(cache.download(source, network.read_probe, network.READ_SIZE), len(TS))
            self.assertEqual(cache.ts.read_bytes(), TS)
        self.assertFalse(directory.exists())

    def test_htsp_stage_and_source_handle_close(self):
        with Peer() as peer, self.cache() as cache:
            source = network.Source({'type': 'htsp-recording', 'host': '127.0.0.1',
                'port': peer.port, 'username': 'viewer', 'password': 'test-password', 'recording_id': 42})
            cache.download(source, network.read_probe, network.READ_SIZE)
            self.assertEqual(cache.ts.read_bytes(), TS)

    def test_reject_partial_packet_and_aligned_truncation(self):
        for source in (memory_source(TS[:-1]), memory_source(TS, expected=len(TS) + 188)):
            with self.subTest(), self.cache() as cache:
                with self.assertRaises(cachemod.CacheError):
                    cache.download(source, network.read_probe, network.READ_SIZE)

    def test_quota_and_disk_reserve(self):
        with self.cache() as cache:
            source = memory_source(TS, expected=17 << 20)
            with self.assertRaises(cachemod.CacheError):
                cache.download(source, network.read_probe, network.READ_SIZE)
            self.assertEqual(cache.ts.stat().st_size, 0)
        with self.cache() as cache:
            with patch.object(cachemod.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=0)):
                with self.assertRaises(cachemod.CacheError):
                    cache.download(memory_source(), network.read_probe, network.READ_SIZE)

    def test_cannot_treat_live_or_growing_input_as_finished(self):
        source = memory_source(live=True)
        with self.cache() as cache, self.assertRaises(cachemod.CacheError):
            cache.download(source, network.read_probe, network.READ_SIZE)
        source.is_live = False
        source.config['growing'] = True
        with self.cache() as cache, self.assertRaises(cachemod.CacheError):
            cache.download(source, network.read_probe, network.READ_SIZE)

    def frontend(self):
        return types.SimpleNamespace(ROOT=self.root, MKINDEX='/opt/frontend/mkindex',
            stop_group=Mock(), ChrootMounts=Mock(), PLAYER_AUDIO=['previous-audio'],
            PLAYER_EXTRA_ENV={'previous': 'value'}, file_audio_args=Mock(return_value=['-audio', '201']),
            player_launcher=Mock(), native=types.SimpleNamespace(terminate=Mock()))

    def test_native_index_command_and_failure_admission(self):
        with self.cache() as cache:
            cache.ts.write_bytes(TS)
            frontend = self.frontend()
            mounted = cachemod.MountedCache(frontend, cache)
            process = Mock(returncode=0)
            process.poll.return_value = 0

            def launch(command, **kwargs):
                self.assertIn('/opt/frontend/mkindex', command)
                self.assertEqual(command[-2:], [mounted.inside+'/stream.ts', mounted.inside+'/stream.nav'])
                self.assertTrue(kwargs['start_new_session'])
                cache.nav.write_bytes(b'nav-index')
                return process

            with patch.object(cachemod.subprocess, 'Popen', side_effect=launch):
                self.assertEqual(mounted.index_recording()[1], mounted.inside+'/stream.nav')
            cache.nav.unlink()
            with patch.object(cachemod.subprocess, 'Popen', return_value=process):
                with self.assertRaises(cachemod.CacheError):
                    mounted.index_recording()

    def test_mount_owns_its_target_and_never_reuses_existing(self):
        with self.cache() as cache:
            frontend = self.frontend()
            (self.root/'media').mkdir()
            with patch.object(cachemod.subprocess, 'run') as command:
                with cachemod.MountedCache(frontend, cache) as mounted:
                    self.assertTrue(mounted.target.is_dir())
                self.assertFalse(mounted.target.exists())
                self.assertEqual(command.call_args_list[0].args[0][:2], ['mount', '--bind'])
                self.assertEqual(command.call_args_list[-1].args[0][0], 'umount')
            mounted.target.mkdir()
            with self.assertRaises(cachemod.CacheError):
                with cachemod.MountedCache(frontend, cache):
                    pass

    def test_indexed_player_gets_seek_pause_and_index_then_restores_state(self):
        frontend = self.frontend()
        frontend.player_launcher.return_value.wait.return_value = 0

        class Mounted:
            def __init__(self, f, cache):
                self.cache = cache
            def __enter__(self):
                return self
            def __exit__(self, *unused):
                pass
            def index_recording(self):
                self.cache.nav.write_bytes(b'index')
                return '/media/test/stream.ts', '/media/test/stream.nav'

        def launch(target, active, index):
            self.assertEqual((target, active, index), ('/media/test/stream.ts', False, '/media/test/stream.nav'))
            self.assertEqual(frontend.PLAYER_EXTRA_ENV['PLAYER_START_MS'], '30000')
            self.assertEqual(frontend.PLAYER_EXTRA_ENV['PLAYER_PAUSE_AFTER_START'], '1')
            self.assertEqual(frontend.PLAYER_EXTRA_ENV['PLAYER_FINISH_AT_END'], '1')
            return process

        process = Mock()
        process.wait.return_value = 0
        frontend.player_launcher.side_effect = launch
        with patch.object(cachemod, 'MountedCache', Mounted):
            result = cachemod.play_indexed(memory_source(), frontend, self.parent, 16 << 20,
                network.read_probe, network.READ_SIZE, start_ms=30000, start_paused=True)
        self.assertEqual(result, 0)
        frontend.native.terminate.assert_called_once_with(process)
        frontend.ChrootMounts.return_value.cleanup.assert_called_once()
        self.assertEqual(frontend.PLAYER_EXTRA_ENV, {'previous': 'value'})
        self.assertEqual(frontend.PLAYER_AUDIO, ['previous-audio'])
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_prepare_only_does_not_launch_player(self):
        frontend = self.frontend()
        mounted = Mock()
        mounted.__enter__ = Mock(return_value=mounted)
        mounted.__exit__ = Mock(return_value=False)
        mounted.index_recording.return_value = ('ts', 'nav')
        with patch.object(cachemod, 'MountedCache', return_value=mounted):
            self.assertEqual(cachemod.play_indexed(memory_source(), frontend, self.parent, 16 << 20,
                network.read_probe, network.READ_SIZE, prepare_only=True), 0)
        frontend.player_launcher.assert_not_called()

    def test_unmount_failure_retains_private_files(self):
        directory = None
        with self.cache() as cache:
            directory = cache.directory
            cache.ts.write_bytes(TS)
            frontend = self.frontend()
            mounted = cachemod.MountedCache(frontend, cache)
            mounted.target.mkdir(parents=True)
            mounted.mounted = True
            with patch.object(cachemod.subprocess, 'run', side_effect=OSError('busy')):
                with self.assertRaises(cachemod.CacheError):
                    mounted.__exit__(None, None, None)
        self.assertTrue((directory/'stream.ts').is_file())

    def test_index_download_failure_cleans_mounts_without_starting_decoder(self):
        frontend = self.frontend()
        mounted = Mock()
        mounted.__enter__ = Mock(return_value=mounted)
        mounted.__exit__ = Mock(return_value=False)
        with patch.object(cachemod, 'MountedCache', return_value=mounted):
            with self.assertRaises(cachemod.CacheError):
                cachemod.play_indexed(memory_source(TS[:-1]), frontend, self.parent, 16 << 20,
                    network.read_probe, network.READ_SIZE)
        frontend.player_launcher.assert_not_called()
        mounted.__exit__.assert_called_once()
        frontend.ChrootMounts.return_value.cleanup.assert_called_once()
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_live_buffer_uses_source_not_local_tuner(self):
        hf = existing.hf
        frontend = self.frontend()
        frontend.TIMESHIFT_PUNCH_STEP = hf.TIMESHIFT_PUNCH_STEP
        with self.cache(256 << 20) as cache:
            class TestTimeshift(hf.Timeshift):
                def __init__(self, *args, **kwargs):
                    def index(ts, nav):
                        (cache.directory/'live.nav').write_bytes(b'index')
                        return None
                    kwargs.pop('launch_index', None)
                    super().__init__(*args, **kwargs, ready_bytes=188 * 5,
                                     lead_seconds=0, launch_index=index)

            frontend.Timeshift = TestTimeshift

            class Continuous:
                def read(self, size):
                    time.sleep(0.01)
                    return TS[:size]

            @contextlib.contextmanager
            def opened():
                yield Continuous()

            source = types.SimpleNamespace(open=opened)
            with patch.object(hf, 'live_tuner_url', side_effect=AssertionError('local tuner')), \
                    patch.object(hf, 'manager_decode', side_effect=AssertionError('local decoder')):
                mounted = cachemod.MountedCache(frontend, cache)
                paths = mounted.start_live(source, network.read_probe)
                self.assertTrue(paths[1].endswith('/live.nav'))
                self.assertLessEqual(cache.live.max_bytes, cache.budget)
                self.assertTrue(cache.live.stop())
                cache.live = None


if __name__ == '__main__':
    unittest.main()
