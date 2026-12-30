"""Regressions from physical build59 feedback; no device changes."""
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_html_frontend as base
from test_frontend import CHANNEL, RECORDING
import html_frontend as hf
import test_resume_volume as resume
import test_web_interface as webtests
web = webtests.web


def pes(pts, pid=511):
    pts %= 1 << 33
    q = bytes((0x21 | ((pts >> 30 & 7) << 1), pts >> 22 & 255,
               ((pts >> 15 & 127) << 1) | 1, pts >> 7 & 255, ((pts & 127) << 1) | 1))
    return (bytes((0x47, 0x40 | pid >> 8, pid & 255, 0x10)) +
            b"\x00\x00\x01\xe0\x00\x00\x80\x80\x05" + q).ljust(188, b"\xff")


class DurationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name); self.ts = self.root/'partial.ts'
        p = patch.object(hf, 'RECORDINGS', self.root); p.start(); self.addCleanup(p.stop)
        self.item = {'filename': str(self.ts), 'start': 0, 'stop': 3600}

    def write(self, first, last):
        self.ts.write_bytes(base.pat_pmt() + pes(first) + pes(last))

    def test_partial_episode_uses_recorded_pts_not_guide_or_file_timestamp(self):
        self.write(60*90000, 180*90000)
        self.assertEqual(hf.recording_duration(self.item), 120)

    def test_pts_wrap_and_unrelated_audio_do_not_change_video_duration(self):
        self.write((1 << 33)-30*90000, 90*90000)
        with self.ts.open('ab') as f: f.write(pes(0, pid=650))
        self.assertEqual(hf.recording_duration(self.item), 120)

    def test_unknown_corrupt_and_outside_paths_do_not_show_scheduled_length(self):
        self.ts.write_bytes(b'not a transport stream')
        self.assertEqual(hf.recording_duration(self.item), 0)
        self.assertEqual(hf.recording_duration(dict(self.item, filename=str(self.root.parent/'missing.ts'))), 0)

    def test_file_growth_invalidates_finished_duration_cache(self):
        self.write(0, 60*90000)
        self.assertEqual(hf.recording_duration(self.item), 60)
        with self.ts.open('ab') as f: f.write(pes(120*90000))
        self.assertEqual(hf.recording_duration(self.item), 120)

    def test_sparse_large_file_reads_only_the_edges(self):
        with self.ts.open('wb') as f:
            f.write(base.pat_pmt()+pes(0)); f.seek(188*100000); f.write(pes(180*90000))
        self.assertEqual(hf.recording_duration(self.item), 180)


class GrowingResumeTests(resume.Fixture):
    setUp = resume.ResumeTests.setUp
    play_to = resume.ResumeTests.play_to

    def test_in_progress_position_is_kept_even_near_its_current_end(self):
        self.api.existing = [dict(self.c.menu.items[0][1], sched_status='recording')]
        self.play_to(3590000)
        self.assertEqual(hf.load_positions(self.c.positions_file)[RECORDING]['pos'], 3590000)
        self.assertFalse(any(path == 'idnode/save' for path,_,_ in self.api.calls))
        with patch('builtins.print'):
            self.cmd('OK')
            self.assertEqual(self.c.menu.page, 'resume')
            self.cmd('OK')
        self.assertTrue(self.c.pending[1])
        self.assertEqual(len(self.c.pending[2]), 3)
        self.assertEqual(hf.PLAYER_EXTRA_ENV['PLAYER_START_MS'], '3590000')
        self.assertNotIn('PLAYER_FINISH_AT_END', hf.PLAYER_EXTRA_ENV)

    def test_short_visit_to_active_recording_offers_resume(self):
        self.api.existing = [dict(self.c.menu.items[0][1], sched_status='recording')]
        self.play_to(15000)
        self.assertEqual(hf.load_positions(self.c.positions_file)[RECORDING]['pos'],15000)
        with patch('builtins.print'): self.cmd('OK')
        self.assertEqual(self.c.menu.page,'resume')

    def test_active_recording_refreshes_stale_filename_before_launch(self):
        self.api.existing = [dict(self.c.menu.items[0][1], sched_status='recording')]
        self.c.menu.items[0][1]['filename'] = ''
        with patch('builtins.print'): self.cmd('OK')
        self.assertEqual(self.c.pending[2][0], '/media/recordings/Show One.ts')


class IndexReadinessTests(unittest.TestCase):
    def test_input_identity_and_position_are_both_required(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/'recording.ts'; source.write_bytes(b'x'*18800)
            proc=root/'proc'; fd=proc/'123/fd'; info=proc/'123/fdinfo'
            fd.mkdir(parents=True); info.mkdir()
            os.link(source, fd/'3'); (info/'3').write_text('pos: 188\n')
            process=SimpleNamespace(pid=123)
            self.assertFalse(hf.index_caught_up(process,source,18800,proc))
            (info/'3').write_text('pos: 18800\n')
            self.assertTrue(hf.index_caught_up(process,source,18800,proc))
            (info/'3').unlink()
            self.assertFalse(hf.index_caught_up(process,source,18800,proc))

    def test_nav_header_alone_does_not_make_recording_seekable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); source = root/'recording.ts'; nav = root/'recording.nav'
            source.write_bytes(b'x'*188*100); nav.write_bytes(b'header')
            stop = threading.Event(); process = SimpleNamespace(pid=123, poll=lambda: None)
            with patch.object(hf, 'index_caught_up', return_value=False):
                self.assertFalse(hf.wait_for_recording_index(nav, process, source, stop, .02))
            with patch.object(hf, 'index_caught_up', return_value=True):
                self.assertTrue(hf.wait_for_recording_index(nav, process, source, stop, .5))
            stop.set()
            self.assertFalse(hf.wait_for_recording_index(nav, process, source, stop, 60))

    @unittest.skipUnless(sys.platform == 'linux' and Path('/proc/self/fdinfo').exists(), 'Kernel fdinfo support required; unavailable on WSL1')
    def test_real_input_fd_must_reach_existing_recording_end(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); source = root/'recording.ts'; mark = root/'read'
            source.write_bytes(b'x'*188*100)
            code = ('import sys,time;from pathlib import Path;'
                    'f=open(sys.argv[1],"rb",buffering=0);Path(sys.argv[2]).touch();'
                    'time.sleep(.4);f.read();time.sleep(3)')
            process = subprocess.Popen([sys.executable,'-c',code,str(source),str(mark)])
            try:
                deadline = time.monotonic()+2
                while not mark.exists() and time.monotonic()<deadline: time.sleep(.01)
                self.assertFalse(hf.index_caught_up(process, source, source.stat().st_size))
                time.sleep(.5)
                self.assertTrue(hf.index_caught_up(process, source, source.stat().st_size))
            finally:
                process.terminate(); process.wait(timeout=3)


class RelayResumeTests(base.Base):
    def test_eight_second_relay_pause_also_returns_to_live(self):
        calls=[]
        class Shift:
            chroot_dir='/media/timeshift'
            def begin(self,stream): return True
            def wait_streams(self,*a): return []
            def index_ready(self): return True
            def position_ms(self,at=None): return 9000 if at is None else 2500
            def stop(self): pass
        def launch(target,active,index=None):
            calls.append((target,active,index))
            if len(calls)==1:
                self.c.live_switch_at=time.time(); self.c.live_switch.set()
            elif len(calls)==3:
                runner.stop.set()
            return base.FakeProcess([],str(len(calls)))
        runner=hf.Runner(self.c,lambda:None,launch,threading.Event(),{},
            stop_player=lambda p:None,settle=0,overlay=True,timeshift=Shift(),status_file=Path('unused'))
        self.c.pending=('/stream/channel/'+CHANNEL,False,None)
        statuses=iter([{'state':2,'rate':0,'pos':1000}])
        def status(*a,**kw): return next(statuses,{'state':1,'rate':1000,'pos':1000})
        timer=threading.Timer(2,runner.stop.set);timer.start()
        try:
            with patch.object(hf,'tuning',lambda name,default:'relay' if name=='live-start' else default), patch.object(hf,'read_player_status',status), patch('builtins.print'):
                runner.play('/stream/channel/'+CHANNEL,False,None)
        finally:
            timer.cancel(); timer.join()
        self.assertEqual(len(calls),3)
        self.assertEqual(calls[1][0],'/media/timeshift/live.ts')
        self.assertTrue(calls[2][0].startswith('http://127.0.0.1:9992/'))


class RecordingStartupTests(base.Base):
    def test_index_failure_returns_retry_instead_of_silently_losing_trick_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/'recording.ts'; source.write_bytes(b'x'*18800)
            local=('/media/recordings/recording.ts','/media/index/recording.nav.growing','follow')
            player=unittest.mock.Mock()
            runner=hf.Runner(self.c,lambda:None,player,threading.Event(),{},
                stop_player=lambda p:None,settle=0,overlay=True,launch_index=lambda *a:None,index_dir=root)
            with patch.object(hf,'RECORDINGS',root), patch.object(hf,'wait_for_recording_index',return_value=False), patch('builtins.print'):
                runner.play('/dvrfile/'+RECORDING,True,local)
            player.assert_not_called()
            self.assertIn('index is not ready',self.c.menu.message)


class BrowserFeedbackTests(webtests.Base):
    req = webtests.ServerTests.req
    pair = webtests.ServerTests.pair

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.devices = web.Devices(Path(folder.name)/'web-devices.json')
        self.server = web.WebServer(self.c, hf.native, port=0, devices=self.devices, address='127.0.0.1')
        self.server.names = {'phoenix'}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close); self.addCleanup(self.server.shutdown)
        self.cookie = ''

    def test_all_channel_grid_and_window_bounds(self):
        self.pair()
        status, grid, _ = self.req('GET','/api/guide/grid?start='+str(int(time.time())))
        self.assertEqual(status,200)
        self.assertEqual(grid['span'],7200)
        self.assertEqual(grid['channels'][0]['events'][0]['channel'],CHANNEL)
        self.assertEqual(self.req('GET','/api/guide/grid?start=0')[0],400)

    def test_cancel_series_episode_retains_disabled_backend_entry(self):
        self.pair()
        self.api.existing = [dict(uuid=RECORDING, autorec='d'*32, sched_status='scheduled')]
        self.assertTrue(self.req('POST','/api/cancel',{'uuid':RECORDING})[1]['ok'])
        saves = [json.loads(p['node']) for path,p,_ in self.api.calls if path=='idnode/save']
        self.assertEqual(saves[-1], {'uuid':RECORDING,'enabled':False})
        self.assertFalse(any(path=='dvr/entry/cancel' for path,_,_ in self.api.calls))


if __name__ == '__main__': unittest.main()
