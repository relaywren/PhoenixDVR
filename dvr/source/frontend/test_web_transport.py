"""Web live controls remain ordered across direct/frozen/mapped decoder ownership."""
import tempfile
from unittest.mock import patch

from test_web_interface import Base, hf, CHANNEL


class WebTransport(Base):
    def setUp(self):
        super().setUp()
        self.c.web_watch('/stream/channel/' + CHANNEL + '?profile=pass', {'name':'News'})
        self.c.live_source, self.c.live_mode = 'tuner', 'relay'

    def press(self, *keys):
        for key in keys: self.assertTrue(self.c.remote_press(key))

    def test_toggle_is_ordered_across_freeze_and_handover(self):
        self.press('PLAY_PAUSE', 'PLAY_PAUSE', 'REWIND')
        self.c.service_web_transport()
        self.assertEqual(self.c.live_action, 'pause')
        self.assertTrue(self.c.live_switch.is_set())
        self.c.service_web_transport()
        self.assertEqual(self.c.web_transport, ['PLAY_PAUSE', 'REWIND'])
        # The runner freezes, then hands off after the second toggle.
        self.c.live_mode = 'frozen'; self.c.live_switch.clear()
        self.c.service_web_transport()
        self.assertEqual(self.c.live_action, 'play')
        self.c.live_mode = 'buffer'; self.c.live_switch.clear()
        self.c.service_web_transport()
        self.assertEqual(self.c.web_transport, ['REWIND'])
        with tempfile.TemporaryDirectory() as folder, hf.LiveMenuFocus(self.c, folder) as focus:
            self.c.live_source = 'mapped'
            self.c.service_web_transport()
            self.assertEqual(focus.keys.read_text(), 'REWIND\n')
        self.assertEqual(self.c.web_transport, [])

    def test_first_rewind_and_skips_preserve_handover_intent(self):
        for key, action in (('REWIND','rewind'), ('SKIP_BACK','left')):
            self.c.live_mode = 'relay'; self.c.live_switch.clear()
            self.press(key); self.c.service_web_transport()
            self.assertEqual(self.c.live_navigation, [action])
        for key in ('FAST_FORWARD', 'SKIP_FORWARD', 'LIVE'):
            self.c.live_switch.clear()
            self.press(key); self.c.service_web_transport()
            self.assertFalse(self.c.live_switch.is_set())  # Already at live.
        for key, action in (('FAST_FORWARD','forward'), ('SKIP_FORWARD','right')):
            self.c.live_mode = 'frozen'; self.c.live_switch.clear()
            self.press(key); self.c.service_web_transport()
            self.assertEqual(self.c.live_navigation, [action])

    def test_native_commands_and_volume_are_session_owned(self):
        self.c.live_source, self.c.live_mode = 'mapped', 'buffer'
        with tempfile.TemporaryDirectory() as folder, hf.LiveMenuFocus(self.c, folder) as focus:
            keys = tuple(k for k in hf.WEB_TRANSPORT_KEYS if k != 'LIVE')
            self.press(*keys)
            for _ in keys: self.c.service_web_transport()
            self.assertEqual(focus.keys.read_text(), ''.join(k+'\n' for k in keys))
            self.press('LIVE'); self.c.service_web_transport()
            self.assertTrue(self.c.live_return.is_set())
            self.c._show_overlay()
            with self.assertRaisesRegex(ValueError, 'Close the TV menu'): self.press('REWIND')
            self.press('MUTE'); self.c.service_web_transport()
            self.assertTrue(focus.keys.read_text().endswith('MUTE\n'))

    def test_direct_volume_uses_manager_without_learned_ir_codes(self):
        with patch.object(hf, 'manager_volume', return_value={'ok':True}) as volume:
            self.press('VOL_DOWN', 'MUTE', 'VOL_UP')
            for _ in range(3): self.c.service_web_transport()
        self.assertEqual([c.args[0] for c in volume.call_args_list], ['VOL_DOWN','MUTE','VOL_UP'])
        with patch.object(hf, 'manager_volume', return_value={'ok':False}):
            self.press('MUTE'); self.c.service_web_transport()
        self.assertIn('unavailable', self.c.notice)
        with patch.object(hf, '_manager_json', return_value={'ok':True}) as request:
            hf.manager_volume('VOL_UP')
            self.assertEqual(request.call_args.args[0], '/decode/volume/up')

    def test_passthrough_standby_recordings_and_overflow_are_reported(self):
        self.c.menu.viewing.save(hdmi_audio='dolby')
        with self.assertRaisesRegex(ValueError, 'Passthrough'): self.press('MUTE')
        self.c.menu.viewing.save(hdmi_audio='pcm')
        self.press(*(['REWIND'] * hf.REMOTE_QUEUE))
        with self.assertRaisesRegex(ValueError, 'busy'): self.press('REWIND')
        self.c._cancel_live_channel(); self.assertEqual(self.c.web_transport, [])
        self.c.standby = True
        with self.assertRaisesRegex(ValueError, 'Start live TV'): self.press('PLAY_PAUSE')
        self.c.standby = False; self.c.playing['live'] = False
        with self.assertRaisesRegex(ValueError, 'Start live TV'): self.press('PLAY_PAUSE')

    def test_menu_and_channel_changes_discard_pending_navigation(self):
        self.press('REWIND', 'MUTE'); self.c._show_overlay()
        self.assertEqual(self.c.web_transport, ['MUTE'])
        self.c.overlay = False
        self.press('PLAY_PAUSE'); self.c.interrupt.set(); self.c.service_web_transport()
        self.assertEqual(self.c.web_transport, [])

    def test_web_status_reports_pause_speed_volume_and_buffering(self):
        self.c.live_mode = 'frozen'
        with patch.object(hf, 'read_player_status', return_value={'vol':8,'mute':1}):
            p = self.c.web_status()['playing']
        self.assertEqual((p['state'],p['volume'],p['muted']), ('Paused',8,True))
        self.c.live_source, self.c.live_mode = 'mapped', 'buffer'
        for status, state in (({'rate':-5000},'Rewind 5x'), ({'rate':2000},'Fast forward 2x'),
                              ({'state':2},'Paused'), ({'buffering':1},'Buffering')):
            with patch.object(hf, 'read_player_status', return_value=status):
                self.assertEqual(self.c.web_status()['playing']['state'], state)
