import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import test_frontend
import html_frontend as hf
from initial_setup import InitialSetup


class BatchTests(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.menu=hf.native.Menu(test_frontend.FakeAPI())
        self.menu.viewing=hf.native.ViewingSettings(self.root/'viewing.json')
        self.controller=hf.Controller(self.menu)

    def test_live_preferences_default_to_hidden_menu_and_resume_enabled(self):
        self.assertFalse(self.menu.viewing.menu_overlay)
        self.assertTrue(self.menu.viewing.resume_channel)
        self.menu.enter('timeshift-options')
        for item,field in [('menu-overlay','menu_overlay'),('resume-channel','resume')]:
            self.menu.selection=next(i for i,row in enumerate(self.menu.items) if row[1]==item)
            self.menu.command('OK')
            self.assertEqual(self.menu.viewing.data[field],item=='menu-overlay')

    def test_boot_resume_uses_last_channel_even_when_previous_session_was_in_menu(self):
        self.menu.viewing.save(channel=test_frontend.CHANNEL,live=False)
        c=hf.Controller(self.menu)
        self.assertTrue(c.resume_due)
        c.maintenance()
        self.assertIsNotNone(c.pending)

    def test_channel_toggle_sends_only_selected_uuid_and_enabled_field(self):
        channel={'uuid':'a'*32,'number':1,'name':'Example','enabled':True}
        self.menu.api.rows=Mock(return_value=[channel])
        def save(endpoint,params,post):
            self.assertEqual(endpoint,'idnode/save');self.assertTrue(post)
            self.assertEqual(json.loads(params['node']),{'uuid':'a'*32,'enabled':False})
            channel['enabled']=False
            return {}
        self.menu.api.call=save
        self.menu.enter('channels-enabled')
        self.assertTrue(self.menu.items[0][0].startswith('\u2713'))
        self.menu.command('OK')
        self.assertTrue(self.menu.items[0][0].startswith('\u2610'))

    def test_channel_toggle_invalidates_cached_guide_windows_and_events(self):
        guide = self.controller.guide
        guide.channels = [{'uuid':test_frontend.CHANNEL}]
        guide.windows[0] = (0, {'channels':guide.channels})
        guide.events[(test_frontend.CHANNEL, 1)] = {'eventId':1}
        self.controller._channel_changed(test_frontend.CHANNEL, False)
        self.assertIsNone(guide.channels)
        self.assertEqual(guide.windows, {})
        self.assertEqual(guide.events, {})

    def test_setup_action_refreshes_channel_and_guide_caches(self):
        controller = self.controller
        controller.setup = Mock()
        controller.setup.view.return_value = {'state':'complete'}
        controller.guide.channels = [{'uuid':'old channel'}]
        controller.guide.windows[0] = (0, {'channels':controller.guide.channels})
        controller.programmes['old channel'] = []
        controller.command(controller.revision, 'OK')
        controller.setup.action.assert_called_once_with('OK')
        self.assertIsNone(controller.guide.channels)
        self.assertEqual(controller.guide.windows, {})
        self.assertEqual(controller.programmes, {})

    def test_channel_configuration_includes_disabled_channels_across_pages_and_after_toggling(self):
        channels=[{'uuid':format(i+1,'032x'),'number':i+1,'name':'Channel '+str(i+1),
                   'enabled':i%2==0} for i in range(201)]
        queries=[]
        def backend(path,params,post=False):
            if path=='channel/grid':
                queries.append(dict(params))
                visible=channels if params.get('all')==1 else [c for c in channels if c['enabled']]
                start=params['start']
                return {'entries':visible[start:start+params['limit']],'total':len(visible)}
            self.assertEqual(path,'idnode/save');self.assertTrue(post)
            change=json.loads(params['node'])
            self.assertEqual(set(change),{'uuid','enabled'})
            next(c for c in channels if c['uuid']==change['uuid'])['enabled']=change['enabled']
            return {}
        api=object.__new__(hf.native.API);api.call=backend
        self.menu.api=api
        self.menu.enter('channels-enabled')
        self.assertEqual(len(self.menu.items),201)
        self.assertTrue(self.menu.items[1][0].startswith('\u2610'))
        self.menu.selection=1;self.menu.command('OK')
        self.assertTrue(self.menu.items[1][0].startswith('\u2713'))
        self.menu.selection=0;self.menu.command('OK')
        self.assertEqual(len(self.menu.items),201)
        self.assertTrue(self.menu.items[0][0].startswith('\u2610'))
        self.assertTrue(all(q.get('all')==1 for q in queries))
        self.assertEqual([q['start'] for q in queries],[0,200]*3)

    def watch(self):
        c=self.controller;c.pending=('/stream/channel/'+'a'*32,False,None)
        c.playing={'live':True,'channel':'a'*32};c.live_mode='relay';c.live_source='tuner'

    def test_hidden_menu_and_stop_preserve_capture_session(self):
        self.watch();c=self.controller;pending=c.pending
        self.assertFalse(c.menu_key()['menu_video'])
        self.assertEqual(c.pending,pending);self.assertFalse(c.interrupt.is_set())
        c.menu_key();self.menu.viewing.save(menu_overlay=True)
        self.assertTrue(c.menu_key()['menu_video'])
        c.live_exit();self.assertFalse(c._view()['menu_video'])
        c.menu_key();self.assertFalse(c.menu_hidden)

    def test_info_second_press_shows_diagnostics_and_third_hides(self):
        self.watch();c=self.controller
        with patch.object(hf.threading,'Thread'),patch.object(hf.time,'monotonic',return_value=10) as clock:
            c.live_key('INFO');self.assertEqual(c.info_mode,1)
            clock.return_value=10.5;c.live_key('INFO');self.assertEqual(c.info_mode,2)
            c.live_key('INFO');self.assertEqual(c.info_mode,0)

    def test_live_info_includes_synopsis_separately_from_lower_third_title(self):
        now=time.time()
        event={'title':'Programme title','description':{'eng':'The actual programme synopsis.'},
               'start':int(now)-60,'stop':int(now)+60}
        with patch.object(self.controller,'_programmes_async',return_value=[event]):
            details=self.controller._live_details({'channel':'a'*32})
        self.assertEqual(details['now']['title'],'Programme title')
        self.assertEqual(details['now']['description'],'The actual programme synopsis.')

    def test_disabling_selected_channel_invalidates_guide_and_stops_its_capture(self):
        self.watch();c=self.controller
        c.menu.viewing.save(channel='a'*32,live=True)
        c.guide.channels=[{'uuid':'a'*32}]
        c._channel_changed('a'*32,False)
        self.assertIsNone(c.guide.channels);self.assertTrue(c.interrupt.is_set())
        self.assertIsNone(c.menu.viewing.data['channel'])

    def test_volume_learning_debounces_repeats_and_requires_save(self):
        path=self.root/'ir.log';path.write_text('',encoding='utf-8')
        self.watch()
        c=self.controller;c.volume_test={'state':'listening','codes':[],
            'offsets':{str(path):0},'deadline':time.monotonic()+10}
        keys=self.root/'volume-keys';keys.write_text('11111111,22222222,33333333\n')
        root=self.root/'player-root'
        (root/'opt/frontend').mkdir(parents=True)
        (root/'opt/frontend/phoenix-player').touch()
        def press(*codes):
            with path.open('a',encoding='utf-8') as log:
                for code in codes:log.write('LIVE_IR CODE='+code+'\n')
            c._volume_tick()
        with patch.object(hf,'VOLUME_KEYS',keys),patch.object(hf,'ROOT',root):
            self.assertEqual(c._view()['playing']['notice'],'Press Volume UP')
            press('ABCD1234','abcd1234')
            self.assertEqual(c._view()['playing']['notice'],'Press Volume DOWN')
            press('abcd5678','abcd5678')
            self.assertEqual(c.volume_test['codes'],['abcd1234','abcd5678'])
            self.assertEqual(c.volume_test['state'],'listening')
            self.assertFalse(c.interrupt.is_set())
            self.assertEqual(c._view()['playing']['notice'],'Press MUTE')
            with self.assertRaises(ValueError):c._configure_volume('save')
            press('abcd1234','abcd5678')   # already learned buttons cannot stand in for Mute
            self.assertEqual(c.volume_test['state'],'listening')
            press('abcd9abc')
            self.assertEqual(c.volume_test['state'],'confirmed')
            self.assertTrue(c.interrupt.is_set())
            self.assertEqual(keys.read_text(),'11111111,22222222,33333333\n')
            c._configure_volume('save')
            self.assertEqual(keys.read_text(),'abcd1234,abcd5678,abcd9abc\n')
            self.assertEqual((root/'tmp/volume-keys').read_text(),keys.read_text())
            with patch.object(hf.subprocess,'Popen') as launch,patch.dict(hf.PLAYER_EXTRA_ENV,{},clear=True):
                hf.player_launcher('/media/recordings/example.ts',False,'/media/index/example.nav')
            self.assertEqual(launch.call_args.kwargs['env']['PLAYER_VOLUME_KEYS'],'abcd1234,abcd5678,abcd9abc')

    def test_volume_learning_without_mute_times_out_without_changing_mapping(self):
        path=self.root/'ir.log';path.write_text('PLAYER_IR CODE=abcd1234\nPLAYER_IR CODE=abcd5678\n')
        c=self.controller;c.volume_test={'state':'listening','codes':[],
            'offsets':{str(path):0},'deadline':time.monotonic()-1}
        keys=self.root/'volume-keys';original='11111111,22222222,33333333\n';keys.write_text(original)
        with patch.object(hf,'VOLUME_KEYS',keys):
            c._volume_tick()
            self.assertEqual(c.volume_test['state'],'error')
            self.assertIn('three different buttons',self.menu.message)
            self.assertNotIn('save',[row[1] for row in self.menu.items])
            with self.assertRaises(ValueError):c._configure_volume('save')
            c._configure_volume('cancel')
            self.assertEqual(keys.read_text(),original)
            self.assertIsNone(c.volume_test)

    def test_volume_setup_instructions_include_mute(self):
        self.menu.enter('volume-config')
        self.assertLess(self.menu.message.index('Volume UP'),self.menu.message.index('Volume DOWN'))
        self.assertLess(self.menu.message.index('Volume DOWN'),self.menu.message.index('MUTE'))

    def test_volume_test_unmutes_after_receiver_exit_without_changing_level(self):
        c=self.controller
        state=self.root/'tmp/player-volume';state.parent.mkdir()
        for level in (0,9,20):
            self.watch();c.volume_unmute_pending=True
            c.volume_test={'state':'confirmed','codes':['11111111','22222222','33333333']}
            state.write_text(str(level)+' 1\n')
            with patch.object(hf,'ROOT',self.root):c.finish_playback()
            self.assertEqual(state.read_text(),str(level)+' 0\n')
            self.assertFalse(c.volume_unmute_pending)

    def test_cancel_waits_for_receiver_exit_before_unmuting(self):
        self.watch();c=self.controller;c.volume_unmute_pending=True
        c.volume_test={'state':'confirmed','codes':['11111111','22222222','33333333']}
        state=self.root/'tmp/player-volume';state.parent.mkdir();state.write_text('12 1\n')
        with patch.object(hf,'ROOT',self.root):
            c._configure_volume('cancel')
            self.assertEqual(state.read_text(),'12 1\n')
            self.assertTrue(c.interrupt.is_set())
            c.finish_playback()
        self.assertEqual(state.read_text(),'12 0\n')

    def test_normal_playback_finish_keeps_user_mute(self):
        self.watch();state=self.root/'tmp/player-volume';state.parent.mkdir();state.write_text('9 1\n')
        with patch.object(hf,'ROOT',self.root):self.controller.finish_playback()
        self.assertEqual(state.read_text(),'9 1\n')

    def test_volume_unmute_refuses_invalid_state_and_reports_failure(self):
        c=self.controller;c.volume_unmute_pending=True
        state=self.root/'tmp/player-volume';state.parent.mkdir();state.write_text('invalid\n')
        with patch.object(hf,'ROOT',self.root):c.finish_playback()
        self.assertEqual(state.read_text(),'invalid\n')
        self.assertTrue(c.volume_unmute_pending)
        self.assertIn('Could not restore unmuted audio',self.menu.message)

    def test_begin_volume_test_arms_audio_cleanup(self):
        with patch.object(self.controller,'_player_env'):
            self.controller._configure_volume('begin')
        self.assertTrue(self.controller.volume_unmute_pending)

    def test_retry_rearms_audio_cleanup_for_the_next_test(self):
        self.watch();c=self.controller;c.volume_unmute_pending=True
        state=self.root/'tmp/player-volume';state.parent.mkdir();state.write_text('8 1\n')
        with patch.object(hf,'ROOT',self.root),patch.object(c,'_player_env'):
            c._configure_volume('begin')
            c.finish_playback()
            self.assertEqual(state.read_text(),'8 0\n')
            self.assertTrue(c.volume_unmute_pending)
            state.write_text('8 1\n')
            c.next_play=None;c.volume_test['state']='confirmed'
            c.finish_playback()
        self.assertEqual(state.read_text(),'8 0\n')

    def test_volume_learning_navigation_key_is_rejected(self):
        path=self.root/'ir.log';path.write_text('PLAYER_IR CODE=c7384664\n')
        c=self.controller;c.volume_test={'state':'listening','codes':[],
            'offsets':{str(path):0},'deadline':time.monotonic()+10}
        c._volume_tick();self.assertEqual(c.volume_test['state'],'error')
        self.assertNotIn('save',[row[1] for row in self.menu.items])

    def test_failed_scan_can_finish_found_results_and_rescan_keeps_welcome_separate(self):
        gate=InitialSetup(self.root,Mock())
        found=[{'frequency':177500000,'bandwidth':7,'name':'Example mux'}]
        gate.pending.touch();gate.status.write_text(json.dumps({'state':'error','stage':'sweep','channels':['Example'],'found_muxes':found}))
        gate.action('DOWN');gate.action('OK')
        self.assertTrue(gate.finishing);gate.launcher.assert_called_once()
        self.assertEqual(json.loads(gate.status.read_text())['found_muxes'],found)
        gate.process=None;gate.accepted.touch();gate.pending.unlink()
        gate.status.write_text(json.dumps({'state':'complete'}))
        gate.begin_rescan();self.assertTrue(gate.rescan)
        self.assertEqual(gate.view()['state'],'waiting')

    def test_running_scan_has_explicit_stop_action(self):
        gate=InitialSetup(self.root,Mock());gate.pending.touch()
        gate.process=Mock();gate.process.poll.return_value=None
        gate.status.write_text(json.dumps({'state':'running'}))
        gate.stop=Mock()
        self.assertEqual(gate.view()['button'],'Stop scan')
        gate.action('OK');gate.stop.assert_called_once()
