#!/usr/bin/env python3
"""Experimental network TS input for the existing Phoenix hardware player.

Run with a private JSON source config and --probe, --relay-only or --play.
HTSP recordings use fileRead; live TV uses getTicket plus an HTTP TS stream.
This is a standalone prototype, not a menu or peer-discovery implementation.
"""
import argparse
import contextlib
import http.server
import json
import math
from pathlib import Path
import secrets
import signal
import threading
import urllib.parse
import urllib.request

from htsp import Client, Recording, ProtocolError, READ_SIZE


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ProtocolError('Stream redirects require an explicitly configured destination')


def http_open(url, config):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
            or parsed.password or parsed.fragment or any(c in url for c in '\r\n')):
        raise ValueError('Expected an HTTP/HTTPS URL without embedded credentials')
    manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    manager.add_password(None, url, config.get('username', ''), config.get('password', ''))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                        urllib.request.HTTPDigestAuthHandler(manager))
    response = opener.open(urllib.request.Request(url, headers={'Accept': 'video/mp2t'}),
                           timeout=10)
    if response.status != 200:
        response.close()
        raise ProtocolError('Stream server did not return a complete response')
    return response


class Source:
    def __init__(self, config):
        self.config = dict(config)
        self.kind = config.get('type')
        if self.kind not in ('http', 'htsp-recording', 'htsp-live'):
            raise ValueError('Unknown network source type')
        if type(config.get('live', False)) is not bool:
            raise ValueError('Expected a boolean live flag')
        self.is_live = self.kind == 'htsp-live' or config.get('live', False)

    @contextlib.contextmanager
    def open(self):
        c = self.config
        if self.kind == 'http':
            with http_open(c['url'], c) as stream:
                yield stream
            return
        with Client(c['host'], c.get('port', 9982), c.get('username', ''),
                    c.get('password', '')) as client:
            if self.kind == 'htsp-recording':
                growing = c.get('growing', False)
                idle = c.get('idle_timeout', 60)
                if type(growing) is not bool or not isinstance(idle, (int, float)) or not 0 <= idle <= 300:
                    raise ValueError('Invalid growing-recording options')
                with Recording(client, c['recording_id'], growing, idle) as stream:
                    yield stream
            else:
                channel = c['channel_id']
                if type(channel) is not int or not 0 <= channel <= 0xffffffff:
                    raise ValueError('Expected a numeric HTSP channel ID')
                reply = client.call('getTicket', channelId=channel)
                path, ticket = reply.get('path'), reply.get('ticket')
                parsed = urllib.parse.urlsplit(path) if isinstance(path, str) else None
                if (not parsed or parsed.scheme or parsed.netloc or not path.startswith('/')
                        or path.startswith('//') or parsed.query or parsed.fragment
                        or not isinstance(ticket, str) or not ticket):
                    raise ProtocolError('Invalid HTSP stream ticket')
                # Keep the destination pinned to the configured peer, never a server URL.
                host = c['host']
                if ':' in host and not host.startswith('['):
                    host = '[' + host + ']'
                port = c.get('http_port', 9981)
                if type(port) is not int or not 1 <= port <= 65535:
                    raise ValueError('Invalid peer HTTP port')
                query = urllib.parse.urlencode({'ticket': ticket, 'profile': 'pass'})
                url = f'http://{host}:{port}{path}?{query}'
                with http_open(url, {}) as stream:
                    yield stream


def read_probe(stream):
    """Require aligned 188-byte MPEG-TS, not HTML, an HLS manifest or MP4."""
    data = bytearray()
    while len(data) < 188 * 5:
        chunk = stream.read(188 * 5 - len(data))
        if not chunk:
            raise ProtocolError('Stream ended before the TS probe completed')
        data.extend(chunk)
    if any(data[pos] != 0x47 for pos in range(0, len(data), 188)):
        raise ProtocolError('Source is not an aligned MPEG transport stream')
    return bytes(data)


class Relay(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, source):
        self.source = source
        self.path = '/' + secrets.token_hex(24) + '.ts'
        self.consumer = threading.Lock()
        self.active = None
        self.stopping = threading.Event()
        self.failed = threading.Event()
        super().__init__(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server_port}{self.path}'

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *unused):
        self.stopping.set()
        if self.active is not None:
            with contextlib.suppress(OSError):
                self.active.close()
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=2)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *unused):
        pass  # Neither source URLs, credentials nor local capability tokens are logged.

    def do_HEAD(self):
        self.transfer(False)

    def do_GET(self):
        self.transfer(True)

    def transfer(self, body):
        relay = self.server
        if not secrets.compare_digest(self.path, relay.path):
            self.send_error(404)
            return
        if self.headers.get('Range'):
            self.send_error(501, 'Byte range playback is not enabled')
            return
        if not body:
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp2t')
            self.send_header('Connection', 'close')
            self.end_headers()
            return
        if not relay.consumer.acquire(blocking=False):
            self.send_error(409)
            return
        started = False
        try:
            with relay.source.open() as stream:
                relay.active = stream
                first = read_probe(stream)
                self.send_response(200)
                self.send_header('Content-Type', 'video/mp2t')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Connection', 'close')
                self.end_headers()
                started = True
                self.wfile.write(first)
                while not relay.stopping.is_set():
                    data = stream.read(READ_SIZE)
                    if not data:
                        break
                    self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            relay.failed.set()
            if not started:
                self.send_error(502, 'Network stream unavailable or incompatible')
        finally:
            relay.active = None
            relay.consumer.release()
            self.close_connection = True


def require_idle_player(frontend):
    if any(Path(path).exists() for path in ('/run/html-frontend.pid', '/run/native-frontend.pid')):
        raise RuntimeError('Stop the frontend normally before standalone playback')
    if frontend.player_program() != 'phoenix':
        raise RuntimeError('The Phoenix hardware player must be installed and selected')


def interrupted(signum, frame):
    raise KeyboardInterrupt


def local_source(recording=None, channel=None):
    import re
    value = recording or channel
    if not value or not re.fullmatch('[0-9a-f]{32}', value):
        raise ValueError('Expected a local Tvheadend UUID')
    identity = json.loads(Path('/mnt/recording-disk/phoenix-pvr/settings/frontend.json').read_text())
    path = '/dvrfile/' + value if recording else '/stream/channel/' + value + '?profile=pass'
    return Source({'type': 'http', 'url': 'http://127.0.0.1:9981' + path,
                   'username': identity['username'], 'password': identity['password'],
                   'live': bool(channel)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument('--config', type=Path)
    sources.add_argument('--local-recording', metavar='UUID', help='Use on-board Tvheadend credentials')
    sources.add_argument('--local-channel', metavar='UUID', help='Buffer on-board live TV over HTTP')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--probe', action='store_true', help='Check input without acquiring hardware')
    mode.add_argument('--relay-only', action='store_true', help='Print a local player input URL')
    mode.add_argument('--play', action='store_true', help='Play through a seekable TS/NAV cache')
    mode.add_argument('--prepare-only', action='store_true', help='Download/index a recording without displaying it')
    parser.add_argument('--sequential', action='store_true', help='Use the old unindexed HTTP input with --play')
    parser.add_argument('--cache-gb', type=float, default=8, help='Maximum private cache size, default 8 GB')
    parser.add_argument('--start-ms', type=int, default=0, help='Initial seek position in milliseconds')
    parser.add_argument('--start-paused', action='store_true', help='Pause after the first decoded picture')
    args = parser.parse_args()
    previous_term = signal.signal(signal.SIGTERM, interrupted)
    try:
        if not math.isfinite(args.cache_gb) or not 0.0168 <= args.cache_gb <= 64:
            raise ValueError('Cache size must be between 0.0168 and 64 GB')
        if not 0 <= args.start_ms <= 0x7fffffff:
            raise ValueError('Initial seek position is out of range')
        if args.sequential and (not args.play or args.start_ms or args.start_paused):
            raise ValueError('Sequential playback does not support seek options')
        source = (Source(json.loads(args.config.read_text(encoding='utf-8'))) if args.config else
                  local_source(args.local_recording, args.local_channel))
        if args.probe:
            with source.open() as stream:
                read_probe(stream)
            print('NETWORK_TS_PROBE_OK (transport only; codec support is not verified)')
            return 0
        if args.prepare_only or (args.play and not args.sequential):
            import html_frontend as frontend
            from network_cache import DEFAULT_PARENT, play_indexed
            if args.play:
                require_idle_player(frontend)
            return play_indexed(source, frontend, DEFAULT_PARENT, int(args.cache_gb * 10**9),
                                read_probe, READ_SIZE, args.prepare_only, args.start_ms, args.start_paused)
        with Relay(source) as relay:
            if args.relay_only:
                print(relay.url, flush=True)
                threading.Event().wait()
            else:
                # Import only for actual playback: the probe and relay run on a PC.
                import html_frontend as frontend
                require_idle_player(frontend)
                mounts = frontend.ChrootMounts(recordings=None, timeshift=False)
                player = None
                try:
                    mounts.setup()
                    player = frontend.player_launcher(relay.url, False)
                    result = player.wait()
                    return result or (1 if relay.failed.is_set() else 0)
                finally:
                    if player is not None:
                        frontend.native.terminate(player)
                    mounts.cleanup()
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        # urllib exceptions can contain the complete URL; expose the class only.
        from network_cache import CacheError
        print('NETWORK_PLAYER_FAILED ' + (str(exc) if isinstance(exc, CacheError) else type(exc).__name__))
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_term)


if __name__ == '__main__':
    raise SystemExit(main())
