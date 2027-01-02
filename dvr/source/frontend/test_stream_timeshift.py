"""Synthetic TS fixtures, private-file publication and actual loopback HTTP reads."""
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from stream_timeshift import BufferError, CLOCK, GrowingRelay, KeyframeMap, MappedBuffer, LiveBounds, LIVE_MARGIN_MS, crc32, immediate_recovery
from stream_player import Capture, player_env


def section(kind, body):
    length = len(body)+4
    data = bytes((kind, 0xb0 | length >> 8, length & 255))+body
    return data+crc32(data).to_bytes(4, 'big')


def packet(pid, data, cc=0, start=True, discontinuity=False):
    assert len(data) <= 184
    header = bytes((0x47, (pid >> 8) | (0x40 if start else 0), pid & 255))
    if len(data) == 184 and not discontinuity:
        return header+bytes((0x10 | cc,))+data
    size = 183-len(data)
    assert size >= 1 or not discontinuity
    adaptation = bytes((size,))+(bytes((0x80 if discontinuity else 0,))+b'\xff'*(size-1) if size else b'')
    return header+bytes((0x30 | cc,))+adaptation+data


def pts(value):
    value %= CLOCK
    return bytes((0x21 | (value >> 30 & 7) << 1, value >> 22 & 255,
                  (value >> 15 & 127) << 1 | 1, value >> 7 & 255, (value & 127) << 1 | 1))


AVC_CONFIG = b'\x00\x00\x01\x67\x42\x00\x1e\x80\x00\x00\x01\x68\xce\x3c\x80'
MPEG_CONFIG = b'\x00\x00\x01\xb3\x2d\x02\x40\x33'


def recovery_sei(count=0, exact=False, group=0):
    binary = bin(count+1)[2:]
    bits = '0'*(len(binary)-1)+binary+str(int(exact))+'0'+format(group, '02b')+'1'
    bits += '0'*(-len(bits)%8)
    payload = int(bits, 2).to_bytes(len(bits)//8, 'big')
    return b'\x00\x00\x01\x06\x06'+bytes((len(payload),))+payload+b'\x80'


class Transport:
    def __init__(self, codec=0x1b, video_pid=0x101):
        self.codec, self.cc, self.video_pid = codec, 0, video_pid
        pat = section(0, b'\x00\x01\xc1\x00\x00\x00\x01\xe1\x00')
        es_pid = bytes((0xe0 | video_pid >> 8, video_pid & 255))
        pmt = section(2, b'\x00\x01\xc1\x00\x00'+es_pid+b'\xf0\x00'+bytes((codec,))+es_pid+b'\xf0\x00')
        self.tables = packet(0, b'\x00'+pat)+packet(0x100, b'\x00'+pmt)

    def frame(self, stamp, key=True, config=True, prefix=b''):
        if self.codec == 0x1b:
            es = prefix+(AVC_CONFIG if config else b'')+b'\x00\x00\x01'+bytes((0x65 if key else 0x41,))+b'\x88\x80'
        else:
            es = prefix+(MPEG_CONFIG if config else b'')+b'\x00\x00\x01\x00\x00'+bytes((8 if key else 16,))+b'\x80'
        payload = b'\x00\x00\x01\xe0'+(8+len(es)).to_bytes(2, 'big')+b'\x80\x80\x05'+pts(stamp)+es
        packets = []
        for at in range(0, len(payload), 184):
            packets.append(packet(self.video_pid, payload[at:at+184], self.cc, at == 0))
            self.cc = (self.cc+1) % 16
        return b''.join(packets)


class MapTests(unittest.TestCase):
    def mapped(self, codec=0x1b, stamps=(90000, 180000, 270000, 360000), **limits):
        source, mapped = Transport(codec), KeyframeMap(**limits)
        data = source.tables+b''.join(source.frame(stamp) for stamp in stamps)
        mapped.feed(data)
        mapped.finish()
        return mapped, data

    def test_avc_and_mpeg_targets_clamp_to_complete_keyframes(self):
        for codec in (0x1b, 2):
            mapped, data = self.mapped(codec)
            self.assertEqual(mapped.plan(target_ms=1500).anchor_ms, 1000)
            self.assertEqual(mapped.plan(target_ms=1500).target_ms, 1500)
            self.assertEqual(mapped.plan(target_ms=999999).target_ms, 3000)
            self.assertEqual(mapped.plan(target_ms=-1).target_ms, 0)
            plan = mapped.plan(target_ms=1500)
            self.assertEqual(plan.target_pts, 112500)
            self.assertEqual(plan.bootstrap[:188], data[:188])
            self.assertEqual(plan.offset % 188, 0)

    def test_every_input_fragment_size_and_split_start_codes(self):
        source = Transport()
        data = source.tables+source.frame(90000, prefix=b'\x00\x00\x01\x0c'+b'\xff'*164)+source.frame(180000)
        for size in (1, 7, 187, 188, 189, 4096):
            mapped = KeyframeMap()
            for at in range(0, len(data), size):
                mapped.feed(data[at:at+size])
            mapped.finish()
            self.assertEqual(len(mapped.points), 2, size)

    def test_no_checkpoint_until_the_keyframe_pes_is_complete(self):
        source, mapped = Transport(), KeyframeMap()
        mapped.feed(source.tables+source.frame(90000))
        with self.assertRaises(BufferError): mapped.plan()
        mapped.feed(source.frame(180000, key=False, config=False))
        self.assertEqual(len(mapped.points), 1)

    def test_missing_configuration_non_idr_and_unsupported_codec_are_not_seekable(self):
        for codec, key, config in ((0x1b, True, False), (2, True, False), (0x1b, False, True), (0x24, True, True)):
            t, mapped = Transport(codec), KeyframeMap()
            mapped.feed(t.tables+t.frame(90000, key, config))
            mapped.finish()
            with self.assertRaises(BufferError): mapped.plan()

    def test_broadcast_immediate_recovery_intra_pictures_fill_non_idr_gaps(self):
        for exact in (False, True):
            t, mapped = Transport(), KeyframeMap()
            mapped.feed(t.tables+b''.join(t.frame(n*90000, key=False, prefix=recovery_sei(exact=exact)) for n in range(1, 81)))
            mapped.finish()
            self.assertEqual(len(mapped.points), 80)
            for target in (30000, 43520, 50040, 53480, 60000):
                plan = mapped.plan(target_ms=target)
                self.assertEqual(plan.target_ms, target)
                self.assertLess(target-plan.anchor_ms, 1000)

    def test_delayed_recovery_and_changed_slice_groups_are_not_checkpoints(self):
        for sei in (recovery_sei(count=1), recovery_sei(count=50), recovery_sei(group=1)):
            t, mapped = Transport(), KeyframeMap()
            mapped.feed(t.tables+t.frame(90000, key=False, prefix=sei));mapped.finish()
            with self.assertRaises(BufferError):mapped.plan()

    def test_recovery_still_requires_configuration_and_intra_coded_picture(self):
        t, mapped = Transport(), KeyframeMap()
        mapped.feed(t.tables+t.frame(90000, key=False, config=False, prefix=recovery_sei()));mapped.finish()
        with self.assertRaises(BufferError):mapped.plan()
        t, mapped = Transport(), KeyframeMap()
        data=t.frame(90000, key=False, prefix=recovery_sei()).replace(b'\x01\x41\x88\x80', b'\x01\x41\xe0\x80')
        mapped.feed(t.tables+data);mapped.finish()
        with self.assertRaises(BufferError):mapped.plan()

    def test_malformed_truncated_or_oversized_recovery_metadata_is_refused(self):
        for data in (b'', b'\x06\x04\x80', b'\x06\x01\x00\x80', b'\x06\x01\x00\x00\x03\x04', b'\xff'*65537):
            self.assertFalse(immediate_recovery(data))
        self.assertTrue(immediate_recovery(b'\x01\x01\x00'+recovery_sei()[4:]))

    def test_fragmented_recovery_metadata_and_slice_headers_are_supported(self):
        t=Transport();data=t.tables+t.frame(90000,key=False,prefix=recovery_sei())+t.frame(180000,key=False,prefix=recovery_sei())
        for size in (1,7,187,189):
            mapped=KeyframeMap()
            for at in range(0,len(data),size):mapped.feed(data[at:at+size])
            mapped.finish()
            self.assertEqual(len(mapped.points),2)

    def test_wrapped_pts_and_saved_45khz_pause_target(self):
        mapped, data = self.mapped(stamps=(CLOCK-180000, CLOCK-90000, 0, 90000))
        plan = mapped.plan(target_ms=2500)
        self.assertEqual((plan.target_ms, plan.anchor_ms), (2500, 2000))
        self.assertEqual(mapped.plan(target_pts45=plan.target_pts).target_ms, 2500)

    def test_continuity_and_timestamp_discontinuities_invalidate_old_plans(self):
        t, mapped = Transport(), KeyframeMap()
        mapped.feed(t.tables+t.frame(90000)+t.frame(180000))
        old = mapped.plan()
        t.cc = (t.cc+3) % 16
        mapped.feed(t.frame(270000)+t.frame(360000))
        self.assertGreater(mapped.generation, old.generation)
        generation = mapped.generation
        mapped.feed(t.frame(9000000)+t.frame(9090000))
        self.assertGreater(mapped.generation, generation)
        self.assertEqual(mapped.plan().target_ms, 0)

    def test_duplicate_packets_and_pmt_counter_changes_do_not_reset_map(self):
        t, mapped = Transport(), KeyframeMap()
        first = t.frame(90000)
        mapped.feed(t.tables+first+first+t.frame(180000))
        generation = mapped.generation
        repeated = bytearray(t.tables[188:]);repeated[3] = (repeated[3] & 0xf0) | 1
        mapped.feed(repeated)
        self.assertEqual(mapped.generation, generation)
        self.assertEqual(len(mapped.points), 1)

    def test_map_limits_and_reclaimed_configuration_are_respected(self):
        mapped, _ = self.mapped(max_points=2)
        self.assertEqual(len(mapped.points), 2)
        self.assertEqual(mapped.plan(target_ms=0).first_ms, 2000)
        first = mapped.points[-1].offset
        mapped.prune(first)
        self.assertEqual(mapped.plan(target_ms=0).first_ms, 3000)
        mapped.prune(first+188)
        with self.assertRaises(BufferError): mapped.plan()

    def test_stale_keyframe_and_changed_video_pid_are_not_reused(self):
        t, mapped = Transport(), KeyframeMap()
        mapped.feed(t.tables+t.frame(90000)+t.frame(180000, key=False, config=False)+t.frame(720000, key=False, config=False))
        mapped.finish()
        with self.assertRaisesRegex(BufferError, 'nearby'): mapped.plan()
        generation = mapped.generation
        other = Transport(2, 0x111)
        mapped.feed(other.tables+other.frame(810000)+other.frame(900000))
        self.assertGreater(mapped.generation, generation)
        self.assertEqual((mapped.video_pid, mapped.codec), (0x111, 2))
        self.assertEqual(mapped.plan().target_ms, 0)

    def test_bad_crc_invalid_pts_truncation_and_oversized_pes(self):
        t = Transport();bad = bytearray(t.tables);bad[187] ^= 1
        mapped = KeyframeMap();mapped.feed(bad+t.frame(90000));mapped.finish()
        with self.assertRaises(BufferError): mapped.plan()
        t = Transport();bad = bytearray(t.frame(90000));at = 5+bad[4]
        bad[at+11] &= 0xfe
        mapped = KeyframeMap();mapped.feed(t.tables+bad);mapped.finish()
        with self.assertRaises(BufferError): mapped.plan()
        mapped = KeyframeMap();mapped.feed(t.tables+b'\x47')
        with self.assertRaises(BufferError): mapped.finish()
        with self.assertRaises(BufferError): KeyframeMap().feed(b'\x00'*188)
        t = Transport();mapped = KeyframeMap(max_pes=188)
        mapped.feed(t.tables+t.frame(90000, prefix=b'x'*1000)+t.frame(180000, config=False))
        mapped.finish()
        with self.assertRaises(BufferError): mapped.plan()


class BufferTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory();self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)/'capture.ts'
        self.buffer = MappedBuffer(self.path, 1 << 20)
        self.addCleanup(self.buffer.close)
        self.t = Transport()

    def seed(self):
        data = self.t.tables+self.t.frame(90000)+self.t.frame(180000)
        self.buffer.append(data)
        return data

    def live_seed(self):
        self.buffer.live = True
        self.buffer.append(self.t.tables+b''.join(self.t.frame(n*90000) for n in range(1, 9)))

    def test_live_start_seek_and_saved_pause_keep_three_seconds_of_headroom(self):
        self.live_seed()
        for options in ({}, {'target_ms':0x7fffffff}, {'target_ms':50000},
                        {'target_pts45':self.buffer.map.latest//2}):
            plan=self.buffer.plan(**options)
            self.assertEqual(plan.edge_ms-plan.last_ms,LIVE_MARGIN_MS)
            self.assertLessEqual(plan.target_ms,plan.last_ms)
        saved=self.buffer.plan().target_pts
        self.buffer.append(self.t.frame(810000))
        self.assertEqual(self.buffer.plan(target_pts45=saved).target_pts,saved)

    def test_short_live_buffer_waits_for_margin_without_relaxing_at_eof(self):
        self.buffer.live=True
        self.seed()
        with self.assertRaisesRegex(BufferError,'margin'):self.buffer.plan()
        self.buffer.close()
        with self.assertRaisesRegex(BufferError,'margin'):self.buffer.plan()

    def test_completed_finite_input_retains_its_full_playable_end(self):
        self.seed();self.buffer.append(self.t.frame(270000));self.buffer.close()
        plan=self.buffer.plan(target_ms=0x7fffffff)
        self.assertEqual((plan.target_ms,plan.last_ms,plan.edge_ms),(2000,2000,2000))

    def test_repeated_live_forward_requests_never_select_the_writer_edge(self):
        self.live_seed()
        chunks = self.buffer.chunks
        def committed_chunks(plan, stop):
            # This test exercises seek headroom, not a persistent reader. Send
            # real bootstrap/committed bytes and finish so every response can
            # reach EOF and release its slot before the next request. A sleep
            # after client close cannot guarantee server teardown on a live file.
            with contextlib.closing(chunks(plan, stop)) as stream:
                yield next(stream)
                yield next(stream)
        with patch.object(self.buffer, 'chunks', side_effect=committed_chunks), \
             GrowingRelay(self.buffer,self.buffer.plan(target_ms=0)) as relay:
            for n in range(3):
                with urllib.request.urlopen(relay.url+'?target=2147483647&from=0',timeout=2) as response:
                    fields=list(map(int,response.headers['X-Phoenix-Plan'].split()))
                    self.assertEqual(len(fields),7)
                    self.assertLessEqual(fields[0],fields[5])
                    self.assertEqual(fields[6]-fields[5],LIVE_MARGIN_MS)
                    self.assertTrue(response.read(376))
                    response.read()  # EOF follows the handler's slot release.
                self.buffer.append(self.t.frame((9+n)*90000))

    def test_margin_survives_pts_wrap(self):
        self.buffer.live=True
        stamps=(CLOCK-180000,CLOCK-90000,0,90000,180000)
        self.buffer.append(self.t.tables+b''.join(self.t.frame(n) for n in stamps))
        self.buffer.close()
        plan=self.buffer.plan(target_ms=0x7fffffff)
        self.assertEqual((plan.target_ms,plan.last_ms,plan.edge_ms),(1000,1000,4000))

    def test_live_bounds_publish_current_safe_range_identity_and_cleanup(self):
        self.live_seed()
        directory=Path(self.folder.name)/'tmp';directory.mkdir()
        with LiveBounds(self.buffer,self.buffer.plan(),directory) as bounds:
            path=Path(bounds.folder.name)/'bounds'
            fields=path.read_text().split()
            self.assertEqual(fields[:3],['PHOENIX_STREAM_V3',self.buffer.map.session,str(self.buffer.map.generation)])
            self.assertEqual(int(fields[5])-int(fields[4]),LIVE_MARGIN_MS)
            self.assertTrue(bounds.env['PLAYER_STREAM_META'].startswith('/tmp/phoenix-stream-'))
            before=int(fields[5]);self.buffer.append(self.t.frame(810000))
            deadline=time.monotonic()+2
            while int(path.read_text().split()[5])<=before and time.monotonic()<deadline:time.sleep(.02)
            self.assertGreater(int(path.read_text().split()[5]),before)
            with self.buffer.condition:self.buffer.map.reset()
            bounds.publish()
            self.assertEqual(path.read_text(),'INVALID\n')
        self.assertEqual(list(directory.iterdir()),[])

    def test_finite_input_needs_no_live_metadata_directory(self):
        self.seed()
        with LiveBounds(self.buffer,self.buffer.plan(),Path(self.folder.name)/'absent') as bounds:
            self.assertEqual(bounds.env,{})

    def test_scan_preview_allows_small_steps_without_relaxing_the_edge_margin(self):
        self.live_seed()
        with GrowingRelay(self.buffer,self.buffer.plan(target_ms=0)) as relay:
            with urllib.request.urlopen(relay.url+'?target=500&from=0',timeout=2) as normal:
                self.assertEqual(normal.status,204)
            with urllib.request.urlopen(relay.url+'?target=500&from=0&scan=1',timeout=2) as scan:
                fields=list(map(int,scan.headers['X-Phoenix-Plan'].split()))
                self.assertEqual(fields[0],500)
                self.assertEqual(fields[6]-fields[5],3000)
                self.assertTrue(scan.read(376))

    def test_committed_bytes_stream_from_checkpoint_without_a_nav(self):
        data = self.seed();self.buffer.append(self.t.frame(270000));self.buffer.close()
        plan = self.buffer.plan(target_ms=0)
        self.assertEqual(b''.join(self.buffer.chunks(plan, threading.Event())), plan.bootstrap+self.path.read_bytes()[plan.offset:])
        self.assertFalse(list(Path(self.folder.name).glob('*.nav')))

    def test_private_path_is_exclusive_and_limit_checks_precede_writes(self):
        with self.assertRaises(FileExistsError): MappedBuffer(self.path, 1 << 20)
        self.buffer.max_bytes = 10
        with self.assertRaises(BufferError): self.buffer.append(b'\x47'*188)
        self.assertEqual(self.path.stat().st_size, 0)

    def test_old_session_generation_and_file_replacement_are_refused(self):
        self.seed();plan = self.buffer.plan()
        with self.buffer.condition: self.buffer.map.reset()
        with self.assertRaises(BufferError): next(self.buffer.chunks(plan, threading.Event()))
        self.buffer.close();self.path.unlink();self.path.write_bytes(b'wrong')
        with self.assertRaises(BufferError): next(self.buffer.chunks(plan, threading.Event()))

    def test_growing_http_reader_waits_at_edge_and_continues_on_append(self):
        initial = self.seed();plan = self.buffer.plan(target_ms=0)
        with GrowingRelay(self.buffer, plan) as relay:
            with urllib.request.urlopen(relay.url, timeout=3) as response:
                expected = plan.bootstrap+initial[plan.offset:]
                self.assertEqual(response.read(len(expected)), expected)
                extra = self.t.frame(270000)
                timer = threading.Timer(.05, self.buffer.append, args=(extra,));timer.start()
                self.assertEqual(response.read(len(extra)), extra)
                timer.join()
                self.buffer.close()
                self.assertEqual(response.read(), b'')

    def test_loopback_capability_host_origin_and_byte_ranges_are_checked(self):
        self.seed();self.buffer.close()
        with GrowingRelay(self.buffer, self.buffer.plan()) as relay:
            for url, headers, code in ((relay.url+'wrong', {}, 404), (relay.url, {'Host':'untrusted.invalid'}, 403),
                                       (relay.url, {'Origin':'http://untrusted.invalid'}, 403), (relay.url, {'Range':'bytes=0-'}, 501)):
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=2)
                self.assertEqual(raised.exception.code, code)
                raised.exception.close()

    def test_seek_replaces_a_stream_without_closing_the_current_reader(self):
        self.buffer.append(self.t.tables+b''.join(self.t.frame(n*90000) for n in range(1, 76)))
        with GrowingRelay(self.buffer, self.buffer.plan(target_ms=0)) as relay:
            with urllib.request.urlopen(relay.url, timeout=2) as current:
                self.assertTrue(current.read(188))
                with urllib.request.urlopen(relay.url+'?target=30000&from=65000', timeout=2) as replacement:
                    fields = list(map(int, replacement.headers['X-Phoenix-Plan'].split()))
                    self.assertEqual(fields[0], 30000)
                    self.assertTrue(replacement.read(376))
                    with urllib.request.urlopen(relay.url+'?target=60000&from=30000', timeout=2) as second:
                        self.assertEqual(int(second.headers['X-Phoenix-Plan'].split()[0]), 60000)
                        self.assertTrue(second.read(376))
                    self.assertTrue(replacement.read(188))
                self.assertTrue(current.read(188))
                self.assertFalse(relay.failed.is_set())

    def test_buffer_edge_noop_and_bad_seek_leave_current_reader_alive(self):
        self.seed()
        with GrowingRelay(self.buffer, self.buffer.plan(target_ms=0)) as relay:
            with urllib.request.urlopen(relay.url, timeout=2) as current:
                with urllib.request.urlopen(relay.url+'?target=0&from=500', timeout=2) as no_op:
                    self.assertEqual(no_op.status, 204)
                for query in ('target=-1&from=500', 'target=2147483648&from=500', 'target=1&from=2&extra=3'):
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        urllib.request.urlopen(relay.url+'?'+query, timeout=2)
                    self.assertEqual(error.exception.code, 400)
                    error.exception.close()
                self.assertEqual(current.read(188), self.buffer.plan(target_ms=0).bootstrap[:188])
                self.assertFalse(relay.failed.is_set())

    def test_checkpoint_gap_refuses_seek_without_ending_playback(self):
        self.seed()
        self.buffer.append(b''.join(self.t.frame(n*90000, key=False, config=False) for n in range(3, 23)))
        with GrowingRelay(self.buffer, self.buffer.plan(target_ms=0)) as relay:
            with urllib.request.urlopen(relay.url, timeout=2) as current:
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(relay.url+'?target=19000&from=0', timeout=2)
                self.assertEqual(error.exception.code, 409)
                error.exception.close()
                self.assertTrue(current.read(188))
                self.assertFalse(relay.failed.is_set())

    def test_seek_cannot_cross_a_replaced_capture_generation(self):
        self.seed()
        with GrowingRelay(self.buffer, self.buffer.plan(target_ms=0)) as relay:
            with self.buffer.condition: self.buffer.map.reset()
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(relay.url+'?target=0&from=10000', timeout=2)
            self.assertEqual(error.exception.code, 409)
            error.exception.close()

    def test_paused_client_backpressure_does_not_expire_and_shutdown_unblocks_it(self):
        initial = self.seed();plan = self.buffer.plan(target_ms=0)
        relay = GrowingRelay(self.buffer, plan)
        relay.__enter__()
        response = urllib.request.urlopen(relay.url, timeout=3)
        try:
            response.read(len(plan.bootstrap)+len(initial)-plan.offset)
            with relay.connection_lock:
                connection = next(iter(relay.connections))
            self.assertIsNone(connection.gettimeout())
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            self.buffer.max_bytes = 3 << 20
            self.buffer.append(packet(0x1fff, b'\xff'*184)*8192)
            threading.Event().wait(2.1)
            self.assertFalse(relay.failed.is_set())
            started = time.monotonic()
            relay.__exit__(None, None, None)
            self.assertLess(time.monotonic()-started, 2)
        finally:
            response.close()
            if relay.thread.is_alive():relay.__exit__(None, None, None)

    def test_capture_cancellation_discards_a_late_read_before_publication(self):
        entered, released, halt = threading.Event(), threading.Event(), threading.Event()
        class Late:
            def read(self, size):
                entered.set();released.wait(3);return b'late data'
        capture = Capture(self.buffer, lambda: contextlib.nullcontext(Late()), halt, released.set)
        capture.thread.start();self.assertTrue(entered.wait(1))
        self.assertTrue(capture.stop())
        self.assertEqual(self.buffer.written, 0)
        self.assertTrue(self.buffer.closed)

    def test_saved_short_pause_pts_and_player_pause_configuration(self):
        self.seed();plan = self.buffer.plan()
        frozen = plan.target_pts
        self.buffer.append(self.t.frame(270000)+self.t.frame(360000))
        resumed = self.buffer.plan(target_pts45=frozen)
        self.assertEqual(resumed.target_pts, frozen)
        self.assertEqual(player_env(resumed, True)['PLAYER_PAUSE_AFTER_START'], '1')

    def test_standalone_map_probe_uses_a_private_cache_and_no_native_player(self):
        clip = Path(self.folder.name)/'input.ts'
        clip.write_bytes(self.t.tables+b''.join(self.t.frame(t*90000) for t in range(1, 5)))
        cache = Path(self.folder.name)/'cache'
        result = subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('stream_player.py')),
            '--input', str(clip), '--cache-parent', str(cache), '--map-only', '--max-mib', '16',
            '--pause-seconds', '.05'], cwd=self.folder.name, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['points'], 4)
        self.assertFalse(report['nav_used'])
        self.assertEqual(list(cache.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
