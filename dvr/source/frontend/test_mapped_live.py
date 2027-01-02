"""Normal Live TV uses managed mapped capture and owns its playback resources."""
import contextlib
import io
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

import test_frontend
import html_frontend as hf
from test_stream_timeshift import Transport,recovery_sei

STREAM='/stream/channel/'+'a'*32+'?profile=pass'


class ManagedLive(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);self.folder=self.root/'buffer';self.folder.mkdir()
        self.t=Transport()
        self.data=self.t.tables+b''.join(self.t.frame(n*90000,key=False,prefix=recovery_sei()) for n in range(1,81))
        self.api=SimpleNamespace(open=lambda stream:io.BytesIO(self.data))
        self.index=Mock(side_effect=AssertionError('Live capture must not launch the NAV indexer'))
        self.ts=hf.Timeshift(self.api,folder=self.folder,launch_index=self.index,mapped=True)
        self.addCleanup(self.ts.stop)

    def capture(self):
        self.assertTrue(self.ts.begin(STREAM));self.ts.writer.join(2)
        self.assertFalse(self.ts.writer.is_alive())
        self.assertIsNone(self.ts.error)
        return self.ts.mapped_buffer

    def test_capture_publishes_the_managed_file_without_starting_nav(self):
        buffer=self.capture()
        self.assertEqual((self.folder/'live.ts').read_bytes(),self.data)
        self.assertEqual(buffer.written,len(self.data));self.assertEqual(len(buffer.map.points),80)
        self.index.assert_not_called();self.assertFalse((self.folder/'live.nav').exists())
        self.assertEqual(self.ts.buffered(),79)
        self.assertTrue(self.ts.index_ready())
        self.assertEqual(buffer.plan().edge_ms-buffer.plan().target_ms,3000)

    def test_rollover_prunes_unreadable_checkpoints_and_retains_media_timeline(self):
        buffer=self.capture();old=buffer.plan(target_ms=0)
        self.ts.max_bytes=188*15;self.ts.keep_seconds=None;self.ts.punch=Mock(return_value=True)
        with patch.object(hf,'TIMESHIFT_PUNCH_STEP',188*4),open(self.folder/'live.ts','r+b') as out:
            self.ts._trim(out,[])
        self.assertGreater(self.ts.freed,0)
        self.assertTrue(all(point.offset>=self.ts.freed for point in buffer.map.points))
        self.assertEqual(self.ts.buffer_from(),buffer.plan(target_ms=0).first_ms/1000)
        self.assertEqual(self.ts.buffered(),79)
        with self.assertRaises(self.ts.map_runtime.BufferError):next(buffer.chunks(old,threading.Event()))

    def test_cancel_discards_a_late_packet_before_publication(self):
        entered,released=threading.Event(),threading.Event()
        class Late:
            def read(inner,size):entered.set();released.wait(2);return self.data
        self.api.open=lambda stream:contextlib.nullcontext(Late())
        self.assertTrue(self.ts.begin(STREAM));self.assertTrue(entered.wait(1))
        self.ts.cancel();released.set();self.ts.writer.join(2)
        self.assertEqual(self.ts.written,0);self.assertEqual(self.ts.mapped_buffer.written,0)
        self.index.assert_not_called()

    def test_short_frozen_resume_waits_for_the_same_frame_reserve(self):
        runtime=self.ts.map_runtime
        buffer=runtime.MappedBuffer(self.root/'short.ts',1<<20,live=True);self.addCleanup(buffer.close)
        self.ts.mapped_buffer=buffer
        buffer.append(self.t.tables+b''.join(self.t.frame(n*90000) for n in range(1,6)))
        frozen=buffer.map.latest//2
        self.assertFalse(self.ts.resume_ready(frozen))
        buffer.append(b''.join(self.t.frame(n*90000) for n in range(6,10)))
        self.assertTrue(self.ts.resume_ready(frozen))
        self.assertEqual(buffer.plan(target_pts45=frozen).target_pts,frozen)

    def runner(self,launch):
        menu=hf.native.Menu(test_frontend.FakeAPI());controller=hf.Controller(menu)
        controller.next_play=None
        runner=hf.Runner(controller,Mock(),launch,threading.Event(),{},timeshift=self.ts,
                         stop_player=lambda p:setattr(p,'returncode',0),status_file=self.root/'status')
        self.root.joinpath('chroot/tmp').mkdir(parents=True,exist_ok=True)
        return runner

    def test_player_handover_preserves_target_and_owns_relay_metadata_cleanup(self):
        buffer=self.capture();seen=[]
        process=SimpleNamespace(returncode=None,poll=lambda:None)
        def launch(*args):seen.append((args,dict(hf.PLAYER_EXTRA_ENV)));return process
        runner=self.runner(launch);saved=buffer.plan(target_ms=20000)
        before=dict(hf.PLAYER_EXTRA_ENV)
        with patch.object(hf,'ROOT',self.root/'chroot'),patch.object(hf.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='mapped-stream-v4 live-menu-focus-v1 web-remote-v1')):
            player=runner._buffer_player(5000,saved.target_pts,True,[])
            self.assertIs(player,process)
            self.assertTrue(seen[0][0][0].startswith('http://127.0.0.1:'))
            env=seen[0][1]
            self.assertEqual(env['PLAYER_START_PTS'],str(saved.target_pts))
            self.assertEqual(env['PLAYER_PAUSE_AFTER_START'],'1')
            self.assertEqual(env['PLAYER_STREAM_LIVE'],'1')
            self.assertEqual(int(env['PLAYER_STREAM_EDGE_MS'])-int(env['PLAYER_STREAM_LAST_MS']),3000)
            self.assertEqual(hf.PLAYER_EXTRA_ENV,before)
            runner._stop_player(player)
        self.assertEqual(list((self.root/'chroot/tmp').iterdir()),[])
        self.assertEqual((self.folder/'live.ts').read_bytes(),self.data)

    def test_direction_and_speed_at_initial_handover_are_kept(self):
        self.capture();seen=[]
        process=SimpleNamespace(returncode=None,poll=lambda:None)
        runner=self.runner(lambda *args:(seen.append(dict(hf.PLAYER_EXTRA_ENV)) or process))
        with patch.object(hf,'ROOT',self.root/'chroot'),patch.object(hf.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='mapped-stream-v4 live-menu-focus-v1 web-remote-v1')):
            player=runner._buffer_player(60000,0,False,[],('rewind','rewind'))
            self.assertEqual(seen[0]['PLAYER_INITIAL_RATE'],'-5000')
            self.assertNotIn('PLAYER_PAUSE_AFTER_START',seen[0])
            runner._stop_player(player)

    def test_failed_handover_cleans_helpers_without_stopping_capture(self):
        self.capture();runner=self.runner(Mock(side_effect=OSError('launcher failed')))
        with patch.object(hf,'ROOT',self.root/'chroot'),patch.object(hf.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='mapped-stream-v4 live-menu-focus-v1 web-remote-v1')):
            player=runner._buffer_player(20000,0,False,[])
        self.assertEqual(player.returncode,1)
        self.assertEqual(list((self.root/'chroot/tmp').iterdir()),[])
        self.assertTrue((self.folder/'live.ts').exists())

    def test_older_native_feature_refuses_before_launching_new_stream(self):
        self.capture();launch=Mock();runner=self.runner(launch)
        with patch.object(hf,'ROOT',self.root/'chroot'),patch.object(hf.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='mapped-stream-v3')):
            self.assertEqual(runner._buffer_player(20000,0,False,[]).returncode,1)
        launch.assert_not_called()

    def test_player_without_menu_focus_support_is_refused(self):
        self.capture();launch=Mock();runner=self.runner(launch)
        with patch.object(hf,'ROOT',self.root/'chroot'),patch.object(hf.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='mapped-stream-v4')):
            self.assertEqual(runner._buffer_player(20000,None,False,[]).returncode,1)
        launch.assert_not_called()

    def test_player_without_web_transport_support_is_refused(self):
        self.capture();launch=Mock();runner=self.runner(launch)
        with patch.object(hf,'ROOT',self.root/'chroot'),patch.object(hf.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='mapped-stream-v4 live-menu-focus-v1')):
            self.assertEqual(runner._buffer_player(20000,None,False,[]).returncode,1)
        launch.assert_not_called()

    def test_menu_keeps_mapped_player_and_publishes_focus_without_retuning(self):
        self.capture();process=SimpleNamespace(returncode=None,poll=lambda:None)
        runner=self.runner(lambda *args:process);c=runner.c
        c.pending=(STREAM,False,None);c.playing={'live':True};c.live_mode='buffer';c.live_source='mapped'
        with patch.object(hf,'ROOT',self.root/'chroot'), \
             patch.object(hf.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='mapped-stream-v4 live-menu-focus-v1 web-remote-v1')):
            player=runner._buffer_player(20000,None,False,[])
            focus=c.player_focus;self.assertEqual(focus.path.read_text(),'0\n')
            for key in ('PAUSE','PLAY','LEFT'):
                self.assertTrue(c.player_key(c.revision,key))
            self.assertEqual(focus.keys.read_text(),'PAUSE\nPLAY\nLEFT\n')
            self.assertFalse(c.player_key(c.revision-1,'STOP'))
            with self.assertRaises(ValueError):c.player_key(c.revision,'POWER')
            self.assertTrue(c._can_overlay())
            c._show_overlay();c.view()
            self.assertFalse(c.player_key(c.revision,'STOP'))
            self.assertEqual(focus.keys.read_text(),'PAUSE\nPLAY\nLEFT\n')
            self.assertFalse(c.live_return.is_set());self.assertFalse(c.interrupt.is_set())
            self.assertEqual(focus.path.read_text(),'1\n' if c.menu.viewing.menu_overlay else '2\n')
            c.menu_hidden=True;c.view();self.assertEqual(focus.path.read_text(),'2\n')
            c.overlay=False;c.view();self.assertEqual(focus.path.read_text(),'0\n')
            runner._stop_player(player)
            self.assertIsNone(c.player_focus);self.assertFalse(focus.path.exists())
            self.assertFalse(focus.keys.exists())

    def test_view_marks_live_only_when_playing_at_the_safe_boundary(self):
        self.capture();runner=self.runner(Mock());c=runner.c
        c.timeshift=self.ts;c.pending=(STREAM,False,None);c.playing={'live':True,'title':'Live TV'}
        c.live_mode='buffer';c.live_source='mapped'
        base={'state':1,'rate':1000,'pos':76000,'live':1,'buffering':0}
        for changes,expected in (({},True),({'state':2,'rate':0},False),
                                 ({'buffering':1},False),({'rate':5000},False),({'live':0},False),({'seeking':1},False)):
            with patch.object(hf,'read_player_status',return_value={**base,**changes}):
                self.assertEqual(c.view()['playing']['at_live'],expected)

    def test_default_mapped_tuning_uses_direct_live_without_waiting_for_buffer(self):
        runner=self.runner(Mock());runner.overlay=True
        with patch.object(runner,'_live_tuner',return_value=hf._Finished()) as direct, \
             patch.object(self.ts,'index_ready',side_effect=AssertionError('No buffer prefill')) as buffered:
            runner.play(STREAM,False)
        direct.assert_called_once_with(STREAM);buffered.assert_not_called()

    def test_handoff_keeps_surface_zero_and_passes_only_a_matching_native_player(self):
        self.capture();seen=[];process=SimpleNamespace(returncode=None,poll=lambda:None)
        runner=self.runner(lambda *args:(seen.append(dict(hf.PLAYER_EXTRA_ENV)) or process))
        with patch.object(hf,'manager_hold',return_value={'decoding':0,'held':1,'surface':0,'pts':123}) as hold, \
             patch.object(hf,'manager_decode') as decode:
            self.assertEqual(runner._hold_live_picture()['pts'],123)
            self.assertEqual(runner._handoff_surface,0);decode.assert_not_called()
        with patch.object(hf,'ROOT',self.root/'chroot'), \
             patch.object(hf.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='mapped-stream-v4 live-menu-focus-v1 web-remote-v1 shared-live-window-v1')):
            player=runner._buffer_player(20000,None,False,[])
            self.assertEqual(seen[0]['PLAYER_SHARED_SURFACE_CLIENT'],'0')
            runner._stop_player(player)

    def test_older_manager_uses_previous_decoder_handoff(self):
        runner=self.runner(Mock())
        with patch.object(hf,'manager_hold',return_value=None),patch.object(hf,'manager_decode',return_value={'decoding':0}) as decode:
            self.assertEqual(runner._hold_live_picture(),{'decoding':0})
        decode.assert_called_once_with(False);self.assertIsNone(runner._handoff_surface)

    def test_zero_pts_is_a_valid_frozen_frame_at_wrap(self):
        runtime=self.ts.map_runtime
        buffer=runtime.MappedBuffer(self.root/'wrap.ts',1<<20,live=True);self.addCleanup(buffer.close)
        stamps=(1<<33)-90000,0,90000,180000,270000,360000
        buffer.append(self.t.tables+b''.join(self.t.frame(n) for n in stamps));buffer.close()
        self.ts.mapped_buffer=buffer;seen=[]
        process=SimpleNamespace(returncode=None,poll=lambda:None)
        runner=self.runner(lambda *args:(seen.append(dict(hf.PLAYER_EXTRA_ENV)) or process))
        with patch.object(hf,'ROOT',self.root/'chroot'),patch.object(hf.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='mapped-stream-v4 live-menu-focus-v1 web-remote-v1')):
            player=runner._buffer_player(5000,0,True,[])
            self.assertEqual(seen[0]['PLAYER_START_PTS'],'0')
            self.assertEqual(seen[0]['PLAYER_START_MS'],'1000')
            runner._stop_player(player)


if __name__=='__main__':unittest.main()
