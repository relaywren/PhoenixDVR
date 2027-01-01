#!/usr/bin/env python3
"""Standalone, opt-in mapped-stream prototype for the Phoenix hardware player.

Stops at its private cache limit. Does not alter normal live-TV settings/routes.
Physical Left/Right/Rewind/Forward request 30-second keyframe-based seeks;
continuous trick-speed playback and seamless in-process seeks are not implemented.
"""
import argparse
import contextlib
import json
from pathlib import Path
import re
import signal
import subprocess
import os
import threading
import time

from network_cache import Cache, DEFAULT_PARENT
from stream_timeshift import BufferError, GrowingRelay, MappedBuffer, LiveBounds


class Capture:
    def __init__(self, buffer, open_source, halt, cancel=lambda: None, follow=False):
        self.buffer, self.open_source, self.halt = buffer, open_source, halt
        self.cancel, self.follow = cancel, follow
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        error = None
        try:
            with self.open_source() as stream:
                while not self.halt.is_set():
                    data = stream.read(188*256)
                    if self.halt.is_set():
                        break
                    if not data:
                        if self.follow:
                            self.halt.wait(.04)
                            continue
                        break
                    self.buffer.append(data)
        except Exception as exc:
            if not self.halt.is_set():
                error = exc
        finally:
            self.buffer.close(error)

    def stop(self):
        self.halt.set()
        self.cancel()
        self.thread.join(timeout=2)
        return not self.thread.is_alive()


def ready(buffer, halt, seconds):
    deadline = time.monotonic()+seconds
    while not halt.is_set():
        with buffer.condition:
            try:
                return buffer.plan()
            except BufferError:
                if buffer.closed or time.monotonic() >= deadline:
                    raise BufferError('No supported keyframe became ready')
                buffer.condition.wait(.04)
    raise BufferError('Prototype cancelled')


def player_env(plan, paused):
    env = {'PLAYER_STREAMED_TIMESHIFT': '1', 'PLAYER_START_MS': str(plan.target_ms),
           'PLAYER_START_PTS': str(plan.target_pts), 'PLAYER_STREAM_ANCHOR_MS': str(plan.anchor_ms),
           'PLAYER_STREAM_ANCHOR_PTS': str(plan.anchor_pts), 'PLAYER_STREAM_FIRST_MS': str(plan.first_ms),
           'PLAYER_STREAM_LAST_MS': str(plan.last_ms), 'PLAYER_STREAM_EDGE_MS': str(plan.edge_ms)}
    if paused:
        env['PLAYER_PAUSE_AFTER_START'] = '1'
    return env


def play(buffer, frontend, plan, halt, paused=False):
    mounts = frontend.ChrootMounts(recordings=None, timeshift=False)
    child = None
    original_env = dict(frontend.PLAYER_EXTRA_ENV)
    try:
        mounts.setup()
        with LiveBounds(buffer, plan, frontend.ROOT/'tmp') as bounds, GrowingRelay(buffer, plan) as relay:
            with contextlib.suppress(FileNotFoundError):
                frontend.PLAYER_STATUS.unlink()
            frontend.PLAYER_EXTRA_ENV.clear()
            frontend.PLAYER_EXTRA_ENV.update(player_env(plan, paused))
            frontend.PLAYER_EXTRA_ENV.update(bounds.env)
            frontend.PLAYER_EXTRA_ENV['PLAYER_STREAM_LIVE'] = str(int(buffer.live))
            print(f'STREAM_PLAN TARGET_MS={plan.target_ms} OFFSET={plan.offset} '
                  f'FIRST_MS={plan.first_ms} LAST_MS={plan.last_ms} EDGE_MS={plan.edge_ms}', flush=True)
            child = frontend.player_launcher(relay.url, False)
            result = child.wait()
            if halt.is_set():
                return 0
            if result or relay.failed.is_set():
                raise BufferError('Native mapped-stream playback failed')
            return 0
        return 0
    finally:
        frontend.PLAYER_EXTRA_ENV.clear()
        frontend.PLAYER_EXTRA_ENV.update(original_env)
        if child is not None:
            frontend.native.terminate(child)
        mounts.cleanup()


def require_mapped_player(frontend):
    result = subprocess.run(['chroot', str(frontend.ROOT), '/lib/ld-linux-armhf.so.3',
        '--library-path', '/opt/playback-test/lib:/lib', frontend.PHOENIX_PLAYER, '--features'],
        capture_output=True, text=True, timeout=5,
        env={k: v for k, v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')})
    if result.returncode or 'mapped-stream-v4' not in result.stdout.split():
        raise BufferError('Install the matching mapped-stream prototype native bundle first')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--input', type=Path, help='An explicitly selected local transport stream')
    source.add_argument('--local-channel', metavar='UUID', help='Use on-board Tvheadend credentials')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--map-only', action='store_true', help='Capture/map only; no display allocation')
    mode.add_argument('--relay-only', action='store_true', help='Print a temporary loopback player URL')
    mode.add_argument('--play', action='store_true', help='Use the matching experimental native player')
    parser.add_argument('--follow', action='store_true', help='Wait at EOF of a growing --input file')
    parser.add_argument('--cache-parent', type=Path, default=DEFAULT_PARENT)
    parser.add_argument('--max-mib', type=int, default=512)
    parser.add_argument('--wait-seconds', type=float, default=20)
    parser.add_argument('--prime-seconds', type=float, default=0)
    parser.add_argument('--pause-seconds', type=float, default=0, help='Save the target, then keep capturing before playback')
    parser.add_argument('--start-ms', type=int)
    args = parser.parse_args()
    if (not 16 <= args.max_mib <= 4096 or not 0 < args.wait_seconds <= 60
            or not 0 <= args.prime_seconds <= 300 or not 0 <= args.pause_seconds <= 300
            or args.start_ms is not None and not 0 <= args.start_ms <= 0x7fffffff
            or args.follow and not args.input):
        parser.error('Invalid prototype limits')
    halt = threading.Event()
    def interrupted(*unused):
        halt.set()
        raise KeyboardInterrupt
    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        cancel = lambda: None
        if args.local_channel:
            if not re.fullmatch('[0-9a-f]{32}', args.local_channel):
                raise BufferError('Expected a channel UUID')
            import html_frontend as frontend
            config = json.loads(Path('/mnt/recording-disk/phoenix-pvr/settings/frontend.json').read_text())
            config['url'] = 'http://127.0.0.1:9981'
            api = frontend.native.API(config)
            request = frontend.native.StreamRequest(halt)
            cancel = request.cancel
            open_source = lambda: api.open('/stream/channel/'+args.local_channel+'?profile=pass', handler=request)
        else:
            open_source = lambda: args.input.open('rb')
        if args.play:
            import html_frontend as frontend
            from network_player import require_idle_player
            require_idle_player(frontend)
            require_mapped_player(frontend)
        with Cache(args.cache_parent, args.max_mib << 20) as cache:
            buffer = MappedBuffer(cache.ts, cache.budget, cache.check_space, live=bool(args.local_channel or args.follow))
            capture = Capture(buffer, open_source, halt, cancel, args.follow)
            cache.live = capture
            capture.thread.start()
            ready(buffer, halt, args.wait_seconds)
            if halt.wait(args.prime_seconds):
                return 0
            plan = buffer.plan(target_ms=args.start_ms)
            if args.pause_seconds:
                if halt.wait(args.pause_seconds):
                    return 0
                plan = buffer.plan(target_pts45=plan.target_pts)
            if args.map_only:
                print(json.dumps({'bytes': buffer.written, 'points': len(buffer.map.points),
                                  'codec': buffer.map.codec, 'first_ms': plan.first_ms, 'last_ms': plan.last_ms,
                                  'target_ms': plan.target_ms, 'generation': plan.generation, 'nav_used': False}))
                return 0
            if args.relay_only:
                with GrowingRelay(buffer, plan) as relay:
                    print(relay.url, flush=True)
                    halt.wait()
                return 0
            return play(buffer, frontend, plan, halt)
    except KeyboardInterrupt:
        halt.set()
        return 0
    except Exception as exc:
        # Upstream URLs and exceptions may contain credentials/capabilities.
        print('STREAM_PROTOTYPE_FAILED '+(str(exc) if isinstance(exc, BufferError) else type(exc).__name__))
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    raise SystemExit(main())
