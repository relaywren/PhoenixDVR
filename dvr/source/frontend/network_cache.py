"""Private bounded TS/NAV staging for seekable network playback.

Finished inputs are downloaded completely before indexing. Live inputs reuse the
existing timeshift engine, without any tuner-manager mapping or control calls.
"""
import contextlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time

DEFAULT_PARENT = Path('/mnt/recording-disk/phoenix-pvr/network-player-cache')


class CacheError(RuntimeError):
    pass


class InputAPI:
    def __init__(self, source, probe):
        self.source, self.probe = source, probe

    @contextlib.contextmanager
    def open(self, path):
        if path != '/network':
            raise ValueError('Unexpected network buffer path')
        with self.source.open() as stream:
            first = self.probe(stream)

            class Prefixed:
                def read(self, size):
                    nonlocal first
                    if first:
                        result, first = first[:size], first[size:]
                        return result
                    return stream.read(size)

            yield Prefixed()


class Cache:
    def __init__(self, parent=DEFAULT_PARENT, max_bytes=8 << 30):
        self.parent = Path(parent)
        self.max_bytes = max_bytes
        self.directory = None
        self.live = None
        self.retain = False

    def __enter__(self):
        if type(self.max_bytes) is not int or self.max_bytes < 16 << 20:
            raise ValueError('Cache limit must be at least 16 MiB')
        # Never create an apparent recording disk beneath a missing data mount.
        if not self.parent.parent.is_dir():
            raise CacheError('Recording storage is unavailable')
        self.parent.mkdir(mode=0o700, exist_ok=True)
        self.directory = Path(tempfile.mkdtemp(prefix='session-', dir=self.parent))
        free = shutil.disk_usage(self.directory).free
        self.reserve = free // 10
        self.budget = min(self.max_bytes, free - self.reserve)
        self.ts, self.nav = self.directory/'stream.ts', self.directory/'stream.nav'
        if self.budget < 16 << 20:
            self.__exit__(None, None, None)
            raise CacheError('Insufficient cache space')
        return self

    def __exit__(self, *unused):
        if self.live is not None and self.live.stop() is False:
            self.retain = True
            raise CacheError('Buffer still stopping; its private cache was retained')
        if self.retain:
            return
        if self.directory is not None:
            shutil.rmtree(self.directory)
            self.directory = None

    def check_space(self, incoming=0):
        held = sum(p.stat().st_size for p in self.directory.iterdir() if p.is_file())
        if held + incoming > self.budget or shutil.disk_usage(self.directory).free < self.reserve + incoming:
            raise CacheError('Network cache space limit reached')

    def download(self, source, probe, read_size):
        """Stage unchanged bytes; never silently play a truncated recording."""
        if source.is_live or source.config.get('growing'):
            raise CacheError('Only finished inputs can be downloaded as complete recordings')
        count = 0
        with source.open() as stream, self.ts.open('xb') as target:
            expected = getattr(stream, 'expected_size', None)
            headers = getattr(stream, 'headers', {})
            length = headers.get('Content-Length')
            if length is not None:
                if not length.isdecimal():
                    raise CacheError('Invalid recording length')
                expected = int(length)
            if expected is not None and (type(expected) is not int or expected < 0):
                raise CacheError('Invalid recording size')
            if expected is not None and expected > self.budget * 95 // 100:
                raise CacheError('Recording exceeds the network cache limit')
            data = probe(stream)
            while data:
                # Leave 5% of the quota for the NAV index and accounting overhead.
                if count + len(data) > self.budget * 95 // 100:
                    raise CacheError('Recording exceeds the network cache limit')
                self.check_space(len(data))
                target.write(data)
                target.flush()
                count += len(data)
                data = stream.read(read_size)
        if expected is not None and count != expected:
            raise CacheError('Recording stream ended before its advertised size')
        if count % 188:
            raise CacheError('Recording ended with an incomplete TS packet')
        return count


class MountedCache:
    """Own a distinct bind mount; never reuse the frontend's live-buffer mount."""
    def __init__(self, frontend, cache):
        self.frontend, self.cache = frontend, cache
        self.inside = '/media/network-' + cache.directory.name
        self.target = frontend.ROOT/self.inside.lstrip('/')
        self.mounted = False

    def __enter__(self):
        if self.target.exists() or os.path.ismount(self.target):
            raise CacheError('Network cache mount target already exists')
        self.target.mkdir(mode=0o700)
        try:
            subprocess.run(['mount', '--bind', str(self.cache.directory), str(self.target)], check=True)
            self.mounted = True
        except BaseException:
            self.target.rmdir()
            raise
        return self

    def __exit__(self, *unused):
        if self.mounted:
            try:
                subprocess.run(['umount', str(self.target)], check=True)
            except (OSError, subprocess.CalledProcessError) as exc:
                self.cache.retain = True
                raise CacheError('Network cache is still mounted; its private files were retained') from exc
            self.mounted = False
        self.target.rmdir()

    def index_recording(self):
        f, c = self.frontend, self.cache
        with (c.directory/'index.log').open('wb') as log:
            process = subprocess.Popen(['nice', '-n', '10', 'chroot', str(f.ROOT),
                '/lib/ld-linux-armhf.so.3', '--library-path', '/opt/playback-test/lib:/lib',
                f.MKINDEX, self.inside+'/stream.ts', self.inside+'/stream.nav'],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                env={k: v for k, v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')})
            deadline = time.monotonic() + 3600
            try:
                while process.poll() is None:
                    c.check_space()
                    if time.monotonic() >= deadline:
                        raise CacheError('Network recording index timed out')
                    time.sleep(0.2)
                c.check_space()
                if process.returncode or not c.nav.is_file() or not c.nav.stat().st_size:
                    raise CacheError('Network recording has no usable NAV index')
            finally:
                if process.poll() is None:
                    f.stop_group(process, grace=2)
        return self.inside+'/stream.ts', self.inside+'/stream.nav'

    def start_live(self, source, probe):
        f, c = self.frontend, self.cache
        if c.budget < 2 * f.TIMESHIFT_PUNCH_STEP:
            raise CacheError('Live seeking requires at least 128 MiB of cache space')
        class LimitedTimeshift(f.Timeshift):
            def configure(self, settings, new_session=False):
                super().configure(settings, new_session)
                self.max_bytes = min(self.max_bytes, c.budget)

        c.live = LimitedTimeshift(InputAPI(source, probe), folder=c.directory,
            max_bytes=c.budget, chroot_dir=self.inside, launch_index=self.follow_index)
        # A private settings value applies existing disk-pressure checks, without
        # changing the user's saved live-buffer size or background-buffer policy.
        class Settings:
            buffer_gb = 0
            continuous_buffer = False

        c.live.configure(Settings())
        paths = c.live.start('/network', threading.Event())
        if paths is None or paths[1] is None:
            raise CacheError('Live network buffer has no usable NAV index')
        if c.live.error is not None or c.live.writer is None or not c.live.writer.is_alive():
            raise CacheError('Live network input stopped before playback')
        return paths

    def follow_index(self, ts, nav):
        f = self.frontend
        with (self.cache.directory/'index.log').open('ab') as log:
            return subprocess.Popen(['nice', '-n', '10', 'chroot', str(f.ROOT),
                '/lib/ld-linux-armhf.so.3', '--library-path', '/opt/playback-test/lib:/lib',
                f.MKINDEX, '-follow', ts, nav], stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, start_new_session=True,
                env={k: v for k, v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')})


def play_indexed(source, frontend, parent, max_bytes, probe, read_size,
                 prepare_only=False, start_ms=0, start_paused=False):
    if source.config.get('growing'):
        raise CacheError('Seekable growing recordings are not enabled in this prototype')
    if prepare_only and source.is_live:
        raise CacheError('Prepare-only requires a finished recording')
    mounts = frontend.ChrootMounts(recordings=None, timeshift=False)
    player = None
    old_audio = list(frontend.PLAYER_AUDIO)
    old_env = dict(frontend.PLAYER_EXTRA_ENV)
    try:
        mounts.setup()
        with Cache(parent, max_bytes) as cache:
            # Unmount before deleting the private files. Stop the live writer
            # before unmounting, including when startup or playback is interrupted.
            with MountedCache(frontend, cache) as mounted:
                try:
                    if source.is_live:
                        target, index = mounted.start_live(source, probe)
                    else:
                        count = cache.download(source, probe, read_size)
                        print('NETWORK_CACHE_DOWNLOADED BYTES=' + str(count), flush=True)
                        target, index = mounted.index_recording()
                    print('NETWORK_SEEK_READY LIVE=' + str(int(source.is_live)), flush=True)
                    if prepare_only:
                        return 0
                    path = cache.directory/('live.ts' if source.is_live else 'stream.ts')
                    frontend.PLAYER_AUDIO[:] = frontend.file_audio_args(path)
                    frontend.PLAYER_EXTRA_ENV.clear()
                    frontend.PLAYER_EXTRA_ENV['PLAYER_START_MS'] = str(start_ms)
                    if source.is_live:
                        frontend.PLAYER_EXTRA_ENV.update(cache.live.playback_env())
                    if start_paused:
                        frontend.PLAYER_EXTRA_ENV['PLAYER_PAUSE_AFTER_START'] = '1'
                    if not source.is_live:
                        frontend.PLAYER_EXTRA_ENV['PLAYER_FINISH_AT_END'] = '1'
                    player = frontend.player_launcher(target, source.is_live, index)
                    if source.is_live:
                        while player.poll() is None:
                            if (cache.live.error is not None or cache.live.writer is None
                                    or not cache.live.writer.is_alive()):
                                raise CacheError('Live network input stopped during playback')
                            time.sleep(0.2)
                    return player.wait()
                finally:
                    if player is not None:
                        frontend.native.terminate(player)
                    if cache.live is not None:
                        if cache.live.stop() is False:
                            raise CacheError('Live buffer has not stopped')
                        cache.live = None
    finally:
        frontend.PLAYER_AUDIO[:] = old_audio
        frontend.PLAYER_EXTRA_ENV.clear()
        frontend.PLAYER_EXTRA_ENV.update(old_env)
        mounts.cleanup()
