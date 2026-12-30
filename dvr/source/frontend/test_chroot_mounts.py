"""Playback bind mounts survive frontend restarts without being stacked."""
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import html_frontend as hf


class Mounts(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.table = self.folder/'mountinfo'; self.table.write_text('', encoding='utf-8')

    def row(self, target):
        escaped = str(target).replace('\\', r'\134').replace(' ', r'\040')
        return '26 23 8:1 /phoenix-pvr/recordings '+escaped+' ro - xfs /dev/sda1 rw\n'

    def test_kernel_bind_entry_is_detected_even_when_stat_mount_check_is_false(self):
        target = self.folder/'recordings'
        self.table.write_text(self.row(target), encoding='utf-8')
        with patch.object(hf.os.path, 'ismount', return_value=False):
            self.assertTrue(hf.mount_present(target, self.table))
        self.assertFalse(hf.mount_present(self.folder/'other', self.table))

    def test_escaped_mount_paths_match_exactly(self):
        target = self.folder/'directory with spaces'
        self.table.write_text(self.row(target), encoding='utf-8')
        self.assertTrue(hf.mount_present(target, self.table))
        self.assertFalse(hf.mount_present(str(target)+'-other', self.table))

    def test_missing_mount_table_refuses_to_guess(self):
        with self.assertRaisesRegex(RuntimeError, 'mount table'):
            hf.mount_present(self.folder, self.folder/'missing')

    @unittest.skipUnless(os.name == 'posix', 'Linux device fixture')
    def test_repeated_setup_reuses_binds_and_only_the_owner_unmounts_them(self):
        root = self.folder/'root'
        (root/'dev').mkdir(parents=True); (root/'dev/null').touch()
        (root/'proc/self').mkdir(parents=True); (root/'proc/self/status').touch()
        recordings = self.folder/'recordings'; recordings.mkdir()
        index = self.folder/'index'; index.mkdir()
        timeshift = self.folder/'timeshift'
        first = hf.ChrootMounts(root, recordings, index, timeshift)
        second = hf.ChrootMounts(root, recordings, index, timeshift)
        mounts = set(); commands = []
        original_lstat = os.lstat; null_stat = os.stat('/dev/null')
        def lstat(path, *args, **kwargs):
            return null_stat if Path(path) == root/'dev/null' else original_lstat(path, *args, **kwargs)
        def run(command, **kwargs):
            commands.append(command)
            if command[:2] == ['mount', '--bind']:
                self.assertNotIn(command[-1], mounts); mounts.add(command[-1])
            elif command[0] == 'umount':
                mounts.remove(command[-1])
            self.table.write_text(''.join(self.row(m) for m in mounts), encoding='utf-8')
            return SimpleNamespace(returncode=0, stdout='tmpfs\n')
        inspect = hf.mount_present
        with patch.object(hf.os, 'lstat', lstat), patch.object(hf.subprocess, 'run', run), \
                patch.object(hf, 'mount_present', lambda target: inspect(target, self.table)):
            first.setup(); second.setup()
            self.assertEqual(sum(c[:2] == ['mount','--bind'] for c in commands), 3)
            self.assertEqual(second.undo, [])
            second.cleanup(); self.assertEqual(len(mounts), 3)
            first.cleanup(); self.assertEqual(mounts, set())


if __name__ == '__main__':
    unittest.main()
