"""Experimental capture-time TS keyframe map and growing loopback playback source.

No NAV files, SDK calls or menu integration. Only MPEG-2 and AVC checkpoints
with nearby codec configuration are accepted. Discontinuities invalidate readers.
"""
from collections import deque
from dataclasses import dataclass
import http.server
import os
from pathlib import Path
import re
import secrets
import threading
import tempfile
import time

PACKET = 188
CLOCK = 1 << 33
LIVE_MARGIN_MS = 3000
STREAM_PROTOCOL = 4
START_CODES = re.compile(b'\x00\x00\x01(.)', re.DOTALL)


class BufferError(RuntimeError):
    pass


class RetainedRangeError(BufferError):
    pass


def rbsp(data):
    """Remove AVC emulation prevention, refusing malformed escape sequences."""
    output = bytearray()
    zeros = 0
    for at, value in enumerate(data):
        if zeros >= 2 and value == 3:
            if at+1 >= len(data) or data[at+1] > 3:
                raise ValueError('Invalid AVC escape')
            zeros = 0
            continue
        output.append(value)
        zeros = zeros+1 if value == 0 else 0
    return bytes(output)


def ue(data, at=0):
    """Bounded unsigned Exp-Golomb field, returning value and bit position."""
    def bit(position):
        if position >= len(data)*8:
            raise ValueError('Truncated AVC field')
        return data[position//8] >> (7-position%8) & 1
    zeros = 0
    while not bit(at):
        zeros += 1
        at += 1
        if zeros > 31:
            raise ValueError('Oversized AVC field')
    at += 1
    value = 1
    for _ in range(zeros):
        value = value*2+bit(at)
        at += 1
    return value-1, at


def immediate_recovery(data):
    """Accept complete immediate recovery metadata; an intra picture is also required."""
    if len(data) > 65536:
        return False
    try:
        data = rbsp(data)
        at = 0
        while at < len(data) and data[at] != 0x80:
            kind = size = 0
            while at < len(data) and data[at] == 255:
                kind += 255
                at += 1
            if at >= len(data):return False
            kind += data[at]
            at += 1
            while at < len(data) and data[at] == 255:
                size += 255
                at += 1
            if at >= len(data):return False
            size += data[at]
            at += 1
            if at+size > len(data):return False
            if kind == 6:
                payload = data[at:at+size]
                count, bit = ue(payload)
                if bit+4 > len(payload)*8:return False
                flags = sum(((payload[(bit+i)//8] >> (7-(bit+i)%8)) & 1) << (3-i) for i in range(4))
                # Broadcasts may clear exact_match_flag. Accept only immediate
                # recovery with ordinary slice groups, and validate I slices below.
                if count == 0 and not flags & 3:
                    return True
            at += size
    except ValueError:
        pass
    return False


def intra_slice(data, first=True):
    try:
        data = rbsp(data[:32])
        first_mb, at = ue(data)
        kind, _ = ue(data, at)
        return (not first or first_mb == 0) and kind in (2, 7)
    except ValueError:
        return False


def start_code_units(data):
    previous = None
    for found in START_CODES.finditer(data):
        if previous is not None:
            yield previous, found.start()
        previous = found
    if previous is not None:
        yield previous, len(data)


def crc32(data):
    crc = 0xffffffff
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ (0x04c11db7 if crc & 0x80000000 else 0)) & 0xffffffff
    return crc


class Section:
    def __init__(self):
        self.data, self.packets = bytearray(), []

    def feed(self, payload, start, packet):
        if start:
            if not payload or payload[0]+1 >= len(payload):
                return None
            self.data = bytearray(payload[1+payload[0]:])
            self.packets = [packet]
        elif self.data:
            self.data.extend(payload)
            self.packets.append(packet)
        if len(self.data) < 3:
            return None
        length = 3 + ((self.data[1] & 15) << 8 | self.data[2])
        if length > 1024 or len(self.packets) > 8:
            self.data.clear()
            return None
        if len(self.data) < length:
            return None
        data, packets = bytes(self.data[:length]), b''.join(self.packets)
        self.data.clear()
        return (data, packets) if crc32(data) == 0 else None


@dataclass(frozen=True)
class Point:
    pts: int
    offset: int
    end: int
    key_offset: int


@dataclass(frozen=True)
class Plan:
    session: str
    generation: int
    offset: int
    target_ms: int
    target_pts: int
    anchor_ms: int
    anchor_pts: int
    first_ms: int
    last_ms: int
    bootstrap: bytes
    edge_ms: int


class KeyframeMap:
    def __init__(self, max_points=16384, max_pes=4 << 20, max_preroll=8 << 20):
        if max_points < 2 or max_pes < PACKET or max_preroll < PACKET:
            raise ValueError('Invalid map limits')
        self.session = secrets.token_hex(16)
        self.generation = 0
        self.points = deque(maxlen=max_points)
        self.max_pes, self.max_preroll = max_pes, max_preroll
        self.tail = bytearray()
        self.consumed = self.retained = 0
        self.pat = self.pmt = b''
        self.pmt_pid = self.video_pid = self.codec = None
        self.sections = {}
        self.cc = {}
        self.origin = self.latest = self.previous = None
        self.config = self.sps = self.pps = None
        self.pes = bytearray()
        self.pes_at = 0
        self.pes_pts = None

    def reset(self, tables=False):
        self.generation += 1
        self.points.clear()
        self.origin = self.latest = self.previous = None
        self.config = self.sps = self.pps = None
        self.pes.clear()
        self.pes_pts = None
        self.cc.clear()
        self.sections = {pid: value for pid, value in self.sections.items() if pid == -1}
        if tables:
            self.pat = self.pmt = b''
            self.pmt_pid = self.video_pid = self.codec = None
            self.sections.clear()

    def feed(self, data):
        self.tail.extend(data)
        whole = len(self.tail)//PACKET*PACKET
        for at in range(0, whole, PACKET):
            packet = bytes(self.tail[at:at+PACKET])
            self._packet(packet, self.consumed)
            self.consumed += PACKET
        del self.tail[:whole]

    def _packet(self, packet, offset):
        if packet[0] != 0x47:
            self.reset(tables=True)
            raise BufferError('Transport packet alignment lost')
        pid = (packet[1] & 31) << 8 | packet[2]
        if pid not in (0, self.pmt_pid, self.video_pid):
            return
        if packet[1] & 0x80 or packet[3] & 0xc0:
            self.reset()
            return
        mode = packet[3] >> 4 & 3
        at = 4
        if mode & 2:
            if packet[4] > 183:
                self.reset()
                return
            if packet[4] and packet[5] & 0x80:
                self.reset()
            at += 1 + packet[4]
        if not mode & 1 or at >= PACKET:
            return
        cc = packet[3] & 15
        previous = self.cc.get(pid)
        if previous:
            old_cc, old_packet = previous
            if cc == old_cc and packet == old_packet:
                return
            if cc != (old_cc+1) % 16:
                self.reset()
        self.cc[pid] = cc, packet
        payload, start = packet[at:], bool(packet[1] & 0x40)
        if pid in (0, self.pmt_pid):
            result = self.sections.setdefault(pid, Section()).feed(payload, start, packet)
            if result:
                self._table(pid, *result)
            return
        if start:
            self._finish(offset)
            self.pes_at, self.pes_pts = offset, None
            self.pes.clear()
        if start or self.pes:
            self.pes.extend(payload)
            if len(self.pes) > self.max_pes:
                self.pes.clear()
                self.config = self.sps = self.pps = None

    def _table(self, pid, section, packets):
        if len(section) < 12 or not section[5] & 1:
            return
        if pid == 0 and section[0] == 0:
            programs = [((section[i] << 8 | section[i+1]), (section[i+2] & 31) << 8 | section[i+3])
                        for i in range(8, len(section)-7, 4)]
            chosen = next((p for number, p in programs if number), None)
            if chosen != self.pmt_pid:
                self.reset(tables=True)
                self.pmt_pid = chosen
            self.pat = packets
        elif pid == self.pmt_pid and section[0] == 2:
            at = 12 + ((section[10] & 15) << 8 | section[11])
            video = None
            while at+5 <= len(section)-4:
                kind, candidate = section[at], (section[at+1] & 31) << 8 | section[at+2]
                size = 5 + ((section[at+3] & 15) << 8 | section[at+4])
                if at+size > len(section)-4:
                    return
                if video is None and kind in (2, 0x1b):
                    video = candidate, kind
                at += size
            if video != (self.video_pid, self.codec) or self.pmt and packets != self.pmt:
                # Ignore continuity-counter-only changes to a repeated PMT.
                old = self.sections.get(-1)
                if old != section:
                    self.reset()
                self.video_pid, self.codec = video if video else (None, None)
            self.sections[-1] = section
            self.pmt = packets

    def _finish(self, end):
        pes = bytes(self.pes)
        if len(pes) < 14 or pes[:3] != b'\x00\x00\x01' or not 0xe0 <= pes[3] <= 0xef or not pes[7] & 0x80:
            return
        start = 9 + pes[8]
        if start > len(pes) or pes[8] < 5:
            return
        declared = pes[4] << 8 | pes[5]
        if declared:
            if len(pes) < 6+declared or 6+declared < start:
                return
            pes = pes[:6+declared]
        q = pes[9:14]
        if q[0] & 0xf0 not in (0x20, 0x30) or not all(q[i] & 1 for i in (0, 2, 4)):
            return
        raw = ((q[0] >> 1 & 7) << 30 | q[1] << 22 | (q[2] >> 1) << 15 | q[3] << 7 | q[4] >> 1)
        pts = raw if self.previous is None else self.previous + ((raw-self.previous+CLOCK//2) % CLOCK-CLOCK//2)
        if self.previous is not None and not -90000 <= pts-self.previous <= 900000:
            self.reset()
            pts = raw
        self.previous = pts
        if self.origin is None:
            self.origin = pts
        self.latest = max(pts, self.latest if self.latest is not None else pts)
        # Read flags before resetting a PES; configuration must precede the first picture.
        data = bytes(pes[start:])
        key, picture, recovery, recovery_key = False, False, False, False
        for found, end_at in start_code_units(data):
            code, at = found[1][0], found.end()
            if self.codec == 0x1b:
                kind = code & 31
                if code & 0x80:
                    key = False
                    break
                if kind == 6 and not picture:
                    recovery = recovery or immediate_recovery(data[at:end_at])
                if kind == 7 and not picture:
                    self.sps, self.pps, self.config = self.pes_at, None, None
                elif kind == 8 and self.sps is not None and not picture:
                    self.pps = self.pes_at
                    self.config = min(self.sps, self.pps)
                elif kind in (1, 5) and not picture:
                    key, picture = kind == 5 or recovery and intra_slice(data[at:end_at]), True
                    recovery_key = key and kind == 1
                elif kind in (1, 5) and recovery_key and not intra_slice(data[at:end_at], first=False):
                    key = False
            else:
                if code == 0xb3 and not picture:
                    self.config = self.pes_at
                elif code == 0 and at+2 <= len(data) and not picture:
                    key, picture = (data[at+1] >> 3 & 7) == 1, True
        if key and self.config is not None:
            offset = min(self.config, self.pes_at)
            if (offset >= self.retained and self.pes_at-offset <= self.max_preroll and self.pat and self.pmt
                    and (not self.points or pts > self.points[-1].pts)):
                self.points.append(Point(pts, offset, end, self.pes_at))

    def finish(self):
        if self.tail:
            raise BufferError('Capture ended with a partial transport packet')
        self._finish(self.consumed)
        self.pes.clear()

    def prune(self, first_byte):
        self.retained = max(self.retained, first_byte)
        while self.points and self.points[0].offset < self.retained:
            self.points.popleft()

    def bounds(self, margin_ms=0):
        if not self.points or self.origin is None or self.latest is None:
            raise BufferError('No decodable keyframe is ready')
        if not 0 <= margin_ms <= 60000:
            raise ValueError('Invalid live margin')
        first, last = self.points[0].pts, self.latest-margin_ms*90
        if last < first:
            raise BufferError('Live buffer safety margin is not ready')
        return first, last, self.latest

    def plan(self, target_ms=None, target_pts45=None, margin_ms=0):
        first, last, edge = self.bounds(margin_ms)
        if len(self.pat) != PACKET or len(self.pmt) != PACKET:
            raise BufferError('Split-table player probing is not supported by this prototype')
        if target_pts45 is not None:
            raw = (int(target_pts45) * 2) % CLOCK
            target = self.latest + ((raw-self.latest+CLOCK//2) % CLOCK-CLOCK//2)
        else:
            target = self.latest if target_ms is None else self.origin+max(0, int(target_ms))*90
        target = max(first, min(target, last))
        point = next(p for p in reversed(self.points) if p.pts <= target)
        if target-point.pts > 5*90000:
            raise BufferError('No nearby decodable keyframe is ready')
        ms = lambda pts: max(0, (pts-self.origin)//90)
        return Plan(self.session, self.generation, point.offset, ms(target), target//2 & 0xffffffff,
                    ms(point.pts), point.pts//2 & 0xffffffff, ms(first), ms(last), self.pat+self.pmt, ms(edge))


class MappedBuffer:
    """One private, bounded capture. Append commits bytes before publishing map entries."""
    def __init__(self, path, max_bytes, check_space=lambda size: None, live=False):
        self.path, self.max_bytes = Path(path), max_bytes
        self.live = bool(live)
        self.check_space = check_space
        self.map = KeyframeMap()
        self.condition = threading.Condition()
        self.written = 0
        self.closed = False
        self.error = None
        self.output = self.path.open('xb')
        st = os.fstat(self.output.fileno())
        self.identity = st.st_dev, st.st_ino

    @classmethod
    def observe(cls, path, live=True):
        """Map a managed writer after it flushes; that writer owns storage/rolling."""
        self = cls.__new__(cls)
        self.path, self.live = Path(path), bool(live)
        self.map = KeyframeMap()
        self.max_bytes, self.check_space = 0, lambda size: None
        self.condition = threading.Condition()
        self.written, self.closed, self.error = 0, False, None
        self.output = None
        st = self.path.stat()
        self.identity = st.st_dev, st.st_ino
        return self

    def publish(self, data):
        with self.condition:
            if self.closed:
                raise BufferError('Capture is closed')
            self.written += len(data)
            self.map.feed(data)
            self.condition.notify_all()

    def append(self, data):
        with self.condition:
            if self.closed:
                raise BufferError('Capture is closed')
            if self.written+len(data) > self.max_bytes:
                raise BufferError('Prototype cache limit reached')
            self.check_space(len(data))
            self.output.write(data)
            self.output.flush()
            self.written += len(data)
            self.map.feed(data)
            self.condition.notify_all()

    def close(self, error=None):
        with self.condition:
            if self.closed:
                return
            try:
                if error is None:
                    self.map.finish()
            except BufferError as exc:
                error = exc
            self.error, self.closed = error, True
            if self.output is not None:
                self.output.close()
            self.condition.notify_all()

    def plan(self, **options):
        with self.condition:
            if self.error:
                raise BufferError('Capture failed or its cache limit was reached')
            return self.map.plan(**options, margin_ms=LIVE_MARGIN_MS if self.live else 0)

    def bounds(self):
        with self.condition:
            if self.error:
                raise BufferError('Capture failed')
            first, last, edge = self.map.bounds(LIVE_MARGIN_MS if self.live else 0)
            ms = lambda pts: max(0, (pts-self.map.origin)//90)
            return self.map.session, self.map.generation, ms(first), ms(last), ms(edge)

    def chunks(self, plan, stop):
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        with os.fdopen(os.open(self.path, flags), 'rb') as stream:
            st = os.fstat(stream.fileno())
            if (st.st_dev, st.st_ino) != self.identity:
                raise BufferError('Capture file was replaced')
            offset = plan.offset
            with self.condition:
                if plan.session != self.map.session or plan.generation != self.map.generation or offset < self.map.retained:
                    raise BufferError('Playback belongs to an obsolete buffer range')
            yield plan.bootstrap
            while not stop.is_set():
                with self.condition:
                    if (plan.session != self.map.session or plan.generation != self.map.generation
                            or offset < self.map.retained):
                        raise RetainedRangeError('Playback belongs to an obsolete buffer range')
                    available = (self.written-offset)//PACKET*PACKET
                    if not available:
                        if self.closed:
                            if self.error:
                                raise BufferError('Capture did not complete normally')
                            break
                        self.condition.wait(.04)
                        continue
                    size = min(available, PACKET*256)
                    stream.seek(offset)
                    data = stream.read(size)
                    if len(data) != size:
                        raise BufferError('Committed capture bytes are unavailable')
                    offset += size
                yield data


class LiveBounds:
    """Private atomic live bounds for a native player, without HTTP polling stalls."""
    def __init__(self, buffer, plan, directory):
        self.buffer, self.plan, self.directory = buffer, plan, Path(directory)
        self.stopping = threading.Event()
        self.thread = None
        self.folder = None
        self.env = {}

    def publish(self):
        try:
            session, generation, first, last, edge = self.buffer.bounds()
            if session != self.plan.session or generation != self.plan.generation:
                raise BufferError('Live capture changed')
            tick = int(time.monotonic()*1000) & 0xffffffff
            text = f'PHOENIX_STREAM_V3 {session} {generation} {first} {last} {edge} {tick}\n'
        except BufferError:
            text = 'INVALID\n'
        path = Path(self.folder.name)/'bounds'
        temporary = path.with_suffix('.new')
        temporary.write_text(text, encoding='ascii')
        temporary.replace(path)

    def run(self):
        while not self.stopping.wait(.1):
            try:
                self.publish()
            except OSError:
                # A stale file makes the native side hold, then end the test.
                return

    def __enter__(self):
        if self.buffer.live:
            self.folder = tempfile.TemporaryDirectory(prefix='phoenix-stream-', dir=self.directory)
            self.env = {'PLAYER_STREAM_META': '/tmp/'+Path(self.folder.name).name+'/bounds',
                        'PLAYER_STREAM_SESSION': self.plan.session,
                        'PLAYER_STREAM_GENERATION': str(self.plan.generation)}
            try:
                self.publish()
                self.thread = threading.Thread(target=self.run, daemon=True)
                self.thread.start()
            except BaseException:
                self.folder.cleanup()
                raise
        return self

    def __exit__(self, *unused):
        self.stopping.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
            if self.thread.is_alive():
                raise BufferError('Live metadata writer did not stop')
        if self.folder is not None:
            self.folder.cleanup()


class GrowingRelay(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, buffer, plan):
        self.buffer, self.plan = buffer, plan
        self.path = '/'+secrets.token_hex(24)+'.ts'
        self.stopping = threading.Event()
        self.failed = threading.Event()
        self.consumer = threading.Lock()
        # Current stream plus one validated replacement; a third request is refused.
        self.seek_consumer = threading.BoundedSemaphore(2)
        self.connections = set()
        self.connection_lock = threading.Lock()
        super().__init__(('127.0.0.1', 0), GrowingHandler)
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server_port}{self.path}'

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *unused):
        self.stopping.set()
        with self.buffer.condition:
            self.buffer.condition.notify_all()
        import socket
        with self.connection_lock:
            for connection in self.connections:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=2)


class GrowingHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *unused):
        pass

    def do_GET(self):
        relay = self.server
        if (self.headers.get('Origin') or self.headers.get('Host') not in
                ('127.0.0.1', f'127.0.0.1:{relay.server_port}', f'localhost:{relay.server_port}')):
            self.send_error(403)
            return
        path, separator, query = self.path.partition('?')
        if not path.isascii() or not secrets.compare_digest(path, relay.path):
            self.send_error(404)
            return
        if self.headers.get('Range'):
            self.send_error(501)
            return
        plan = relay.plan
        consumer = relay.consumer
        if separator:
            fields = re.fullmatch(r'target=(\d{1,10})&from=(\d{1,10})(?:&scan=1)?', query, re.ASCII)
            if not fields or any(int(value) > 0x7fffffff for value in fields.groups()):
                self.send_error(400)
                return
            target, position = map(int, fields.groups())
            try:
                with relay.buffer.condition:
                    if (relay.plan.session != relay.buffer.map.session or
                            relay.plan.generation != relay.buffer.map.generation):
                        raise BufferError('Playback generation changed')
                    plan = relay.buffer.plan(target_ms=target)
            except BufferError:
                # The existing reader/decoder remains valid. A map gap is not EOF.
                self.send_error(409)
                return
            if abs(plan.target_ms-position) < (100 if query.endswith('&scan=1') else 1000):
                self.send_response(204)
                self.send_header('Connection', 'close')
                self.end_headers()
                return
            consumer = relay.seek_consumer
        if not consumer.acquire(blocking=False):
            self.send_error(409)
            return
        try:
            with relay.connection_lock:
                relay.connections.add(self.connection)
            # Backpressure during Pause is expected. Explicit relay shutdown wakes
            # blocked writes; a write timeout would silently truncate long pauses.
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp2t')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.send_header('X-Phoenix-Plan', ' '.join(str(value) for value in
                (plan.target_ms, plan.anchor_ms, plan.anchor_pts, plan.target_pts,
                 plan.first_ms, plan.last_ms, plan.edge_ms)))
            self.end_headers()
            for data in relay.buffer.chunks(plan, relay.stopping):
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except RetainedRangeError:
            pass   # The native range guard can reopen at the oldest retained point.
        except (BufferError, OSError):
            relay.failed.set()
        finally:
            with relay.connection_lock:
                relay.connections.discard(self.connection)
            consumer.release()
            self.close_connection = True
