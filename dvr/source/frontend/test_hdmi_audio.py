"""Persistent HDMI audio choice, sidebar guidance and runtime synchronization."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import test_html_frontend as base
hf = base.hf


class HDMIAudio(base.Base):
    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.c.menu.viewing = hf.native.ViewingSettings(self.root/'viewing.json')
        patched = patch.object(hf, 'ROOT', self.root/'runtime'); patched.start(); self.addCleanup(patched.stop)

    def open_audio(self):
        menu = self.c.menu
        menu.enter('settings')
        menu.selection = next(i for i, row in enumerate(menu.items) if row[1] == 'hdmi-audio')
        return self.cmd('OK')

    def test_defaults_and_unknown_values_use_pcm(self):
        self.assertEqual(self.c.menu.viewing.hdmi_audio, 'pcm')
        self.c.menu.viewing.save(hdmi_audio='invalid')
        self.assertEqual(self.c.menu.viewing.hdmi_audio, 'pcm')

    def test_options_sidebar_save_reload_and_return_to_pcm(self):
        view = self.open_audio()
        self.assertEqual(view['page'], 'hdmi-audio')
        self.assertEqual(view['rows'], ['PCM [selected]', 'Dolby Passthrough'])
        view = self.cmd('DOWN')
        self.assertEqual(view['status'], 'Volume controlled by TV in this mode')
        self.assertEqual(self.c.menu.viewing.hdmi_audio, 'pcm')  # Focus is not a save.
        view = self.cmd('OK')
        self.assertEqual(self.c.menu.viewing.hdmi_audio, 'dolby')
        self.assertEqual((self.root/'runtime/tmp/hdmi-audio').read_text(), 'dolby\n')
        loaded = hf.native.ViewingSettings(self.root/'viewing.json')
        self.assertEqual(loaded.hdmi_audio, 'dolby')
        self.cmd('BACK'); view = self.open_audio()
        self.assertEqual(view['selected'], 1)
        self.cmd('UP'); self.cmd('OK')
        self.assertEqual((self.root/'runtime/tmp/hdmi-audio').read_text(), 'pcm\n')

    def test_failed_runtime_sync_keeps_previous_preference(self):
        self.open_audio(); self.cmd('DOWN')
        with patch.object(hf, 'sync_audio_mode', side_effect=OSError('unavailable')):
            view = self.cmd('OK')
        self.assertEqual(self.c.menu.viewing.hdmi_audio, 'pcm')
        self.assertEqual(hf.native.ViewingSettings(self.root/'viewing.json').hdmi_audio, 'pcm')
        self.assertIn('Error', view['status'])

    def test_startup_sync_uses_saved_mode(self):
        self.c.menu.viewing.save(hdmi_audio='dolby')
        hf.sync_audio_mode(self.c.menu.viewing, self.root/'runtime')
        self.assertEqual((self.root/'runtime/tmp/hdmi-audio').read_text(), 'dolby\n')
