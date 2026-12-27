"""Bounded synchronous HTSP transport for player recording input (protocol v24).

No subscriptions or asynchronous metadata are enabled on this connection. Each
playback owns its connection; catalogue/control sessions must use another one.
"""
import hashlib
import socket
import struct
import threading
import time

MAX_MESSAGE = 2 * 1024 * 1024
READ_SIZE = 188 * 256


class ProtocolError(OSError):
    pass


def encode(message, depth=0):
    if depth > 16:
        raise ProtocolError('HTSP nesting limit exceeded')
    fields = []
    items = message.items() if isinstance(message, dict) else (('', v) for v in message)
    for name, value in items:
        name = name.encode('utf-8')
        if len(name) > 255:
            raise ProtocolError('HTSP field name too long')
        if isinstance(value, bool):
            kind, data = 7, bytes([value])
        elif isinstance(value, int):
            if not -(1 << 63) <= value < (1 << 64):
                raise ProtocolError('HTSP integer out of range')
            number = value & ((1 << 64) - 1)
            kind, data = 2, number.to_bytes((number.bit_length() + 7) // 8, 'little')
        elif isinstance(value, str):
            kind, data = 3, value.encode('utf-8')
        elif isinstance(value, bytes):
            kind, data = 4, value
        elif isinstance(value, (dict, list)):
            kind, data = (1 if isinstance(value, dict) else 5), encode(value, depth + 1)
        else:
            raise ProtocolError('Unsupported HTSP value')
        fields.append(struct.pack('>BBI', kind, len(name), len(data)) + name + data)
    body = b''.join(fields)
    if len(body) > MAX_MESSAGE:
        raise ProtocolError('HTSP message too large')
    return body


def decode(body, depth=0, is_list=False):
    if depth > 16 or len(body) > MAX_MESSAGE:
        raise ProtocolError('HTSP message limit exceeded')
    result = [] if is_list else {}
    pos = count = 0
    while pos < len(body):
        count += 1
        if count > 4096 or len(body) - pos < 6:
            raise ProtocolError('Invalid HTSP field header')
        kind, namesize, size = struct.unpack_from('>BBI', body, pos)
        pos += 6
        end = pos + namesize + size
        if end > len(body):
            raise ProtocolError('Truncated HTSP field')
        try:
            name = body[pos:pos + namesize].decode('utf-8')
            data = body[pos + namesize:end]
            if kind in (1, 5):
                value = decode(data, depth + 1, kind == 5)
            elif kind == 2 and size <= 8:
                value = int.from_bytes(data, 'little', signed=size == 8)
            elif kind == 3:
                value = data.decode('utf-8')
            elif kind in (4, 8):
                value = data
            elif kind == 6 and size == 8:
                value = struct.unpack('<d', data)[0]
            elif kind == 7 and size == 1 and data[0] in (0, 1):
                value = bool(data[0])
            else:
                raise ProtocolError('Invalid HTSP field type or size')
        except UnicodeError as exc:
            raise ProtocolError('Invalid HTSP UTF-8') from exc
        if is_list:
            if name:
                raise ProtocolError('Named HTSP list member')
            result.append(value)
        else:
            if name in result:
                raise ProtocolError('Duplicate HTSP field')
            result[name] = value
        pos = end
    return result


class Client:
    def __init__(self, host, port=9982, username='', password='', timeout=10):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.timeout, self.seq = timeout, 0
        self.lock = threading.Lock()
        try:
            self.hello = self.call('hello', htspversion=24,
                                   clientname='Phoenix player', clientversion='1')
            version = self.hello.get('htspversion')
            challenge = self.hello.get('challenge')
            if not isinstance(version, int) or version < 8:
                raise ProtocolError('HTSP recording protocol unavailable')
            if not isinstance(challenge, bytes) or len(challenge) != 32:
                raise ProtocolError('Invalid HTSP authentication challenge')
            self.version = min(24, version)
            # Implement the established HTSP authentication exchange unchanged.
            digest = hashlib.sha1(password.encode('utf-8') + challenge).digest()
            self.call('authenticate', username=username, digest=digest)
        except BaseException:
            self.close()
            raise

    def _read(self, size, deadline):
        parts = bytearray()
        while len(parts) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('HTSP request timed out')
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(size - len(parts))
            if not chunk:
                raise ProtocolError('HTSP connection closed')
            parts.extend(chunk)
        return bytes(parts)

    def call(self, method, **fields):
        with self.lock:
            self.seq += 1
            body = encode(dict(fields, method=method, seq=self.seq))
            deadline = time.monotonic() + self.timeout
            try:
                self.sock.settimeout(self.timeout)
                self.sock.sendall(struct.pack('>I', len(body)) + body)
                for _ in range(64):
                    size = struct.unpack('>I', self._read(4, deadline))[0]
                    if size > MAX_MESSAGE:
                        raise ProtocolError('HTSP frame too large')
                    reply = decode(self._read(size, deadline))
                    if reply.get('seq') != self.seq:
                        if 'method' in reply and 'seq' not in reply:
                            continue
                        raise ProtocolError('HTSP reply sequence mismatch')
                    if reply.get('noaccess') or reply.get('error'):
                        # Server-provided error text may contain private paths.
                        raise ProtocolError('HTSP request denied or failed')
                    return reply
                raise ProtocolError('Too many unsolicited HTSP messages')
            except (OSError, ValueError):
                self.close()
                raise

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *unused):
        self.close()


class Recording:
    """File-like bounded reads and byte seeks; empty reads are temporary when growing.

    idle_timeout bounds waiting at a growing recording's current end. It is not a
    declaration that the source recording completed. No watched metadata is saved.
    """
    def __init__(self, client, recording_id, growing=False, idle_timeout=60):
        if type(recording_id) is not int or not 0 <= recording_id <= 0xffffffff:
            raise ValueError('Expected a numeric HTSP recording ID')
        opened = client.call('fileOpen', file='/dvrfile/' + str(recording_id))
        self.client, self.id = client, opened.get('id')
        self.expected_size = opened.get('size')
        if type(self.id) is not int or self.id < 0:
            raise ProtocolError('Missing HTSP file handle')
        self.growing, self.idle_timeout = growing, idle_timeout
        self.closed = threading.Event()

    def read(self, size=READ_SIZE):
        if not 0 < size <= READ_SIZE:
            raise ValueError('HTSP read size out of range')
        deadline = time.monotonic() + self.idle_timeout
        while not self.closed.is_set():
            data = self.client.call('fileRead', id=self.id, size=size).get('data')
            if not isinstance(data, bytes) or len(data) > size:
                raise ProtocolError('Invalid HTSP file data')
            if data or not self.growing or time.monotonic() >= deadline:
                return data
            self.closed.wait(min(0.25, max(0, deadline - time.monotonic())))
        return b''

    def seek(self, offset, whence=0):
        modes = {0: 'SEEK_SET', 1: 'SEEK_CUR', 2: 'SEEK_END'}
        if whence not in modes or type(offset) is not int:
            raise ValueError('Invalid HTSP seek')
        result = self.client.call('fileSeek', id=self.id, offset=offset, whence=modes[whence])
        position = result.get('offset')
        if type(position) is not int or position < 0:
            raise ProtocolError('Missing HTSP seek position')
        return position

    def close(self):
        self.closed.set()
        self.client.close()  # Closing the owned session also releases its file handles.

    def __enter__(self):
        return self

    def __exit__(self, *unused):
        self.close()
