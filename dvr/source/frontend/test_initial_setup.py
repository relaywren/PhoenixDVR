import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
import test_frontend
import html_frontend as hf
from initial_setup import InitialSetup

class WelcomeTests(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name);(self.base/'firstboot-pending').touch()
        self.process=Mock();self.process.poll.return_value=None
        self.launch=Mock(return_value=self.process)
        self.gate=InitialSetup(self.base,self.launch)
        self.gate.stop=Mock()
    def state(self,**fields):
        (self.base/'setup-status.json').write_text(json.dumps(fields))
    def test_view_does_not_start_any_scan(self):
        for _ in range(3):self.assertEqual(self.gate.view()['button'],'Start')
        self.launch.assert_not_called()
    def test_explicit_start_is_idempotent_while_running(self):
        self.gate.action();self.gate.action()
        self.launch.assert_called_once();self.assertEqual(self.gate.view()['state'],'running')
    def test_running_scan_has_only_the_bottom_stop_action(self):
        self.gate.action()
        view=self.gate.view()
        self.assertEqual(view['button'],'Stop scan')
        self.assertEqual(view['choices'],[])

    def test_complete_requires_ok_and_stays_complete_after_restart(self):
        self.state(state='complete',mapped_count=12)
        (self.base/'firstboot-pending').unlink()
        self.assertEqual(self.gate.view()['button'],'OK')
        restarted=InitialSetup(self.base,self.launch)
        self.assertEqual(restarted.view()['state'],'epg-choice')
        restarted.action('DOWN'); restarted.action()
        self.assertEqual(restarted.view()['heading'],'Configuration is complete !')
        restarted.action();self.assertIsNone(InitialSetup(self.base,self.launch).view())
        self.launch.assert_not_called()
    def test_interrupted_work_shows_retry_and_can_be_started_again(self):
        self.state(state='running',pid=99999999,message='Scanning')
        self.assertEqual(self.gate.view()['button'],'Retry')
        self.gate.action();self.launch.assert_called_once()
    def test_failed_launch_has_visible_retry(self):
        self.launch.side_effect=OSError('unavailable')
        self.gate.action();self.assertEqual(self.gate.view()['state'],'error')
        self.assertEqual(self.gate.view()['button'],'Retry')
    def test_back_cannot_bypass_the_gate_or_start_scanning(self):
        c=hf.Controller(hf.native.Menu(test_frontend.FakeAPI()))
        c.setup=self.gate
        self.assertEqual(c.command(c.revision,'BACK')['page'],'setup')
        self.launch.assert_not_called()
        self.assertEqual(c.command(c.revision,'OK')['setup']['state'],'running')
    def test_configured_installations_keep_the_normal_main_menu(self):
        (self.base/'firstboot-pending').unlink()
        self.assertIsNone(self.gate.view())

    def test_region_choice_survives_restart_and_configures_existing_importer(self):
        self.state(state='complete', mapped_count=26)
        (self.base/'firstboot-pending').unlink()
        self.gate.action()
        self.assertEqual(self.gate.view()['stage'], 'regions')
        self.assertEqual(self.gate.view()['count'], 51)
        from xmltv import EXTRA_FEEDS, Store
        at = list(EXTRA_FEEDS).index('xmltv-net-melbourne')
        for _ in range(at): self.gate.action('DOWN')
        restarted = InitialSetup(self.base, self.launch)
        self.assertEqual(restarted.view()['choices'][restarted.view()['selected']], 'Melbourne (XMLTV.net)')
        restarted.action()
        config = Store(self.base).config()
        self.assertEqual(config['mode'], 'supplement')
        self.assertEqual(config['url'], EXTRA_FEEDS['xmltv-net-melbourne'][1])
        self.assertTrue((self.base/'xmltv-request.json').exists())
        self.assertEqual(restarted.view()['state'], 'complete')
        restarted.action()
        self.assertIsNone(InitialSetup(self.base, self.launch).view())
        self.launch.assert_not_called()

    def test_region_back_keeps_gate_and_does_not_restart_scanning(self):
        self.state(state='complete')
        (self.base/'firstboot-pending').unlink()
        self.gate.action(); self.gate.action('DOWN'); self.gate.action('BACK')
        self.assertEqual(self.gate.view()['stage'], 'choice')
        self.assertFalse((self.base/'xmltv.json').exists())
        self.launch.assert_not_called()

if __name__=='__main__':unittest.main()
