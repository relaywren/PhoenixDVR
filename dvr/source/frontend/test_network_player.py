"""Wire/loopback tests for network input; no decoder hardware or external server."""
import contextlib
import hashlib
import http.server
import io
import socket
import struct
import threading
import tempfile
from pathlib import Path
import json
import types
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

import htsp
import network_player as network

TS = (b'\x47' + b'\0' * 187) * 300


class Peer:
    """Actual TCP peer: fragment replies and serve authenticated file RPCs."""
    def __init__(self, deny=False, growing=False, badseq=False, oversized=False):
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.requests, self.errors = [], []
        self.deny, self.growing = deny, growing
        self.badseq, self.oversized = badseq, oversized
        self.position, self.reads = 0, 0
        self.sock = None
        self.thread = threading.Thread(target=self.run, daemon=True)

    def exact(self, size):
        data = bytearray()
        while len(data) < size:
            part = self.sock.recv(size - len(data))
            if not part:
                raise EOFError
            data.extend(part)
        return bytes(data)

    def run(self):
        try:
            self.sock, _ = self.listener.accept()
            self.sock.settimeout(3)
            # Keep deliberately small loopback fragments independent of delayed ACKs.
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            while True:
                size = struct.unpack('>I', self.exact(4))[0]
                request = htsp.decode(self.exact(size))
                self.requests.append(request)
                method = request['method']
                if method == 'hello':
                    reply = {'htspversion': 43, 'challenge': b'x' * 32}
                elif method == 'authenticate':
                    if (request['username'] != 'viewer' or request['digest'] !=
                            hashlib.sha1(b'test-password' + b'x' * 32).digest()):
                        raise AssertionError('Authentication bytes differ')
                    reply = {'noaccess': 1} if self.deny else {}
                elif method == 'fileOpen':
                    if request['file'] != '/dvrfile/42':
                        raise AssertionError('Wrong DVR file selector')
                    reply = {'id': 9, 'size': len(TS)}
                elif method == 'fileRead':
                    self.reads += 1
                    data = TS[self.position:self.position + min(request['size'], 1024)]
                    if self.growing and self.reads == 1:
                        data = b''
                    self.position += len(data)
                    reply = {'data': data}
                elif method == 'fileSeek':
                    base = {'SEEK_SET': 0, 'SEEK_CUR': self.position, 'SEEK_END': len(TS)}
                    self.position = base[request['whence']] + request['offset']
                    reply = {'offset': self.position}
                elif method == 'getTicket':
                    reply = {'path': '/stream/channelid/7', 'ticket': 'private-ticket'}
                else:
                    raise AssertionError('Unexpected RPC')
                reply['seq'] = request['seq'] + (1 if self.badseq else 0)
                body = htsp.encode(reply)
                frame = struct.pack('>I', htsp.MAX_MESSAGE + 1 if self.oversized else len(body)) + body
                for offset in range(0, len(frame), 37):
                    self.sock.sendall(frame[offset:offset + 37])
        except (EOFError, ConnectionError, OSError):
            pass
        except BaseException as exc:
            self.errors.append(exc)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *unused):
        if self.sock:
            with contextlib.suppress(OSError):
                self.sock.shutdown(socket.SHUT_RDWR)
            self.sock.close()
        self.listener.close()
        self.thread.join(timeout=4)
        if self.errors:
            raise self.errors[0]

    def client(self):
        return htsp.Client('127.0.0.1', self.port, 'viewer', 'test-password', timeout=2)


class WireTests(unittest.TestCase):
    def test_independent_wire_vectors(self):
        # Fixed bytes: type S64, one-byte name, two-byte little-endian integer.
        vector = bytes.fromhex('02 01 00000002 6e 3412')
        self.assertEqual(htsp.decode(vector), {'n': 0x1234})
        self.assertEqual(htsp.encode({'n': 0x1234}), vector)
        self.assertEqual(htsp.decode(bytes.fromhex('03 01 00000002 73 6869')), {'s': 'hi'})
        self.assertEqual(htsp.decode(bytes.fromhex('02 01 00000000 7a')), {'z': 0})
        self.assertEqual(htsp.decode(bytes.fromhex('02 01 00000008 6e ffffffffffffffff')), {'n': -1})

    def test_nested_and_binary_values(self):
        message = {'unicode': 'Télé', 'bytes': b'\0\xff', 'nested': [{'n': -9}, 0, True]}
        self.assertEqual(htsp.decode(htsp.encode(message)), message)

    def test_reject_malformed_fields(self):
        bad = [b'\x01', bytes.fromhex('03 04 000000ff'),
               bytes.fromhex('02 00 00000009') + b'\0' * 9,
               bytes.fromhex('03 01 00000001 6e ff'),
               bytes.fromhex('07 01 00000001 6e 02')]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(htsp.ProtocolError):
                htsp.decode(body)
        with self.assertRaises(htsp.ProtocolError):
            htsp.decode(htsp.encode({'x': 1}) * 2)

    def test_nesting_limit(self):
        nested = {}
        for _ in range(18):
            nested = {'x': nested}
        with self.assertRaises(htsp.ProtocolError):
            htsp.encode(nested)

    def test_recording_fragmented_rpc_and_signed_seek(self):
        with Peer() as peer, peer.client() as client:
            self.assertEqual(client.version, 24)
            with htsp.Recording(client, 42) as recording:
                self.assertEqual(recording.read(188), TS[:188])
                self.assertEqual(recording.seek(-188, 2), len(TS) - 188)
                self.assertEqual(recording.read(188), TS[-188:])
                self.assertEqual(recording.read(188), b'')

    def test_growing_file_retries_current_end(self):
        with Peer(growing=True) as peer, peer.client() as client:
            with htsp.Recording(client, 42, growing=True, idle_timeout=1) as recording:
                self.assertEqual(recording.read(188), TS[:188])
                self.assertEqual(peer.reads, 2)

    def test_auth_denied(self):
        with Peer(deny=True) as peer, self.assertRaises(htsp.ProtocolError):
            peer.client()

    def test_bad_sequence_and_oversize(self):
        for options in ({'badseq': True}, {'oversized': True}):
            with self.subTest(options=options), Peer(**options) as peer:
                with self.assertRaises(htsp.ProtocolError):
                    peer.client()

    def test_disconnect_unblocks_reader(self):
        with Peer() as peer:
            client = peer.client()
            client.close()
            with self.assertRaises(OSError):
                client.call('fileStat', id=9)


class HttpPeer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, data=TS, redirect=None):
        self.data, self.redirect, self.paths = data, redirect, []
        super().__init__(('127.0.0.1', 0), HttpHandler)
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server_port}/video.ts'

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *unused):
        self.shutdown()
        self.server_close()
        self.thread.join()


class HttpHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *unused):
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        if self.server.redirect:
            self.send_response(302)
            self.send_header('Location', self.server.redirect)
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header('Content-Length', str(len(self.server.data)))
            self.end_headers()
            self.wfile.write(self.server.data)


class NetworkTests(unittest.TestCase):
    def test_http_relay_preserves_all_bytes_without_chunk_framing(self):
        with HttpPeer() as upstream:
            source = network.Source({'type': 'http', 'url': upstream.url})
            with network.Relay(source) as relay:
                with urllib.request.urlopen(relay.url, timeout=3) as reply:
                    self.assertEqual(reply.read(), TS)
                    self.assertEqual(reply.headers['Content-Type'], 'video/mp2t')
                    self.assertIsNone(reply.headers.get('Transfer-Encoding'))

    def test_real_htsp_recording_through_relay(self):
        with Peer() as peer:
            source = network.Source({'type': 'htsp-recording', 'host': '127.0.0.1',
                'port': peer.port, 'username': 'viewer', 'password': 'test-password', 'recording_id': 42})
            with network.Relay(source) as relay:
                with urllib.request.urlopen(relay.url, timeout=3) as reply:
                    self.assertEqual(reply.read(), TS)

    def test_live_ticket_http_path(self):
        with Peer() as peer, HttpPeer() as upstream:
            source = network.Source({'type': 'htsp-live', 'host': '127.0.0.1', 'port': peer.port,
                'http_port': upstream.server_port, 'username': 'viewer', 'password': 'test-password',
                'channel_id': 7})
            with source.open() as stream:
                self.assertEqual(stream.read(188), TS[:188])
            self.assertEqual(upstream.paths, ['/stream/channelid/7?ticket=private-ticket&profile=pass'])

    def test_relay_rejects_unknown_token_range_and_does_not_open_on_head(self):
        source = network.Source({'type': 'http', 'url': 'http://unused.invalid/stream'})
        with network.Relay(source) as relay, patch.object(source, 'open') as opened:
            req = urllib.request.Request(relay.url, method='HEAD')
            with urllib.request.urlopen(req, timeout=2) as reply:
                self.assertEqual(reply.status, 200)
            for url, headers, status in ((relay.url + 'x', {}, 404),
                                         (relay.url, {'Range': 'bytes=1-'}, 501)):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=2)
                self.assertEqual(error.exception.code, status)
                error.exception.close()
            opened.assert_not_called()

    def test_wrong_content_is_rejected_before_200(self):
        with HttpPeer(b'<!doctype html>' * 100) as upstream:
            source = network.Source({'type': 'http', 'url': upstream.url})
            with network.Relay(source) as relay:
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(relay.url, timeout=2)
                self.assertEqual(error.exception.code, 502)
                error.exception.close()
                self.assertTrue(relay.failed.is_set())

    def test_no_proxy_or_redirect_or_embedded_credentials(self):
        with HttpPeer(redirect='http://unused.invalid/') as upstream:
            with self.assertRaises(htsp.ProtocolError):
                network.http_open(upstream.url, {})
        for url in ('http://user:secret@example.invalid/x', 'file:///x', 'http://host/x\r\nY: z'):
            with self.assertRaises(ValueError):
                network.http_open(url, {})
        with HttpPeer() as upstream, patch.dict('os.environ', {'http_proxy': 'http://unused.invalid:1'}):
            with network.http_open(upstream.url, {}) as stream:
                self.assertEqual(network.read_probe(stream), TS[:188 * 5])

    def test_probe_fragmented_and_short_input(self):
        class ShortReads(io.BytesIO):
            def read(self, size=-1):
                return super().read(min(size, 17))
        self.assertEqual(network.read_probe(ShortReads(TS)), TS[:188 * 5])
        with self.assertRaises(htsp.ProtocolError):
            network.read_probe(io.BytesIO(TS[:188]))

    def test_standalone_play_launch_and_cleanup(self):
        fake = types.SimpleNamespace(ChrootMounts=Mock(), player_launcher=Mock(),
                                     native=types.SimpleNamespace(terminate=Mock()))
        fake.player_launcher.return_value.wait.return_value = 0
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder)/'source.json'
            config.write_text(json.dumps({'type': 'http', 'url': 'http://unused.invalid/video.ts'}))
            with patch('sys.argv', ['network_player.py', '--config', str(config), '--play', '--sequential']), \
                    patch.dict('sys.modules', {'html_frontend': fake}), \
                    patch.object(network, 'require_idle_player'):
                self.assertEqual(network.main(), 0)
        mounts = fake.ChrootMounts.return_value
        mounts.setup.assert_called_once()
        mounts.cleanup.assert_called_once()
        fake.native.terminate.assert_called_once_with(fake.player_launcher.return_value)
        target, active = fake.player_launcher.call_args.args
        self.assertTrue(target.startswith('http://127.0.0.1:'))
        self.assertFalse(active)

    def test_player_guard_and_failure_cleanup(self):
        with patch.object(network.Path, 'exists', return_value=True):
            with self.assertRaises(RuntimeError):
                network.require_idle_player(Mock())
        fake = Mock()
        fake.player_program.return_value = 'vendor'
        with patch.object(network.Path, 'exists', return_value=False):
            with self.assertRaises(RuntimeError):
                network.require_idle_player(fake)

    def test_cli_probe_never_imports_hardware_and_errors_redact_url(self):
        with tempfile.TemporaryDirectory() as folder, HttpPeer() as upstream:
            config = Path(folder)/'source.json'
            config.write_text(json.dumps({'type': 'http', 'url': upstream.url}))
            with patch('sys.argv', ['network_player.py', '--config', str(config), '--probe']), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(network.main(), 0)
                self.assertIn('NETWORK_TS_PROBE_OK', output.getvalue())
            config.write_text(json.dumps({'type': 'http', 'url': 'http://private:secret@invalid/x'}))
            with patch('sys.argv', ['network_player.py', '--config', str(config), '--probe']), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(network.main(), 1)
                self.assertNotIn('secret', output.getvalue())

    def test_local_source_uses_loopback_and_private_identity(self):
        identity = json.dumps({'username': 'local-user', 'password': 'local-password'})
        with patch.object(network.Path, 'read_text', return_value=identity):
            recording = network.local_source(recording='a' * 32)
            live = network.local_source(channel='b' * 32)
        self.assertEqual(recording.config['url'], 'http://127.0.0.1:9981/dvrfile/' + 'a' * 32)
        self.assertFalse(recording.is_live)
        self.assertTrue(live.is_live)
        self.assertIn('?profile=pass', live.config['url'])
        self.assertEqual(live.config['username'], 'local-user')
        with self.assertRaises(ValueError):
            network.local_source(recording='../bad')


if __name__ == '__main__':
    unittest.main()
