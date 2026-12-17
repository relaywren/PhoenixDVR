import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_bootstrap
import harvest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('config_prepare', ROOT/'runtime/prepare.py')
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)
CONFIG = 'home/hybroad/share/.DTV_frontend_config.cfg'


class ConfigurationPolicyTests(unittest.TestCase):
    def fixture(self, root):
        rows = test_bootstrap.FontPolicyTests().fixture(root)
        config = root/'stock'/CONFIG
        config.parent.mkdir(parents=True)
        config.write_bytes(b'target-specific tuner settings')
        return rows+[('PRESENT', 'runtime/'+CONFIG)], config

    def test_different_configuration_is_accepted_and_copy_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows, config = self.fixture(root)
            report = []
            progress = []
            with patch.object(harvest, 'requirements', return_value=rows):
                selected, found = harvest.check(root, [root/'stock'], progress=progress.append, selection_report=report)
            self.assertEqual(progress, ['Verifying file %d of %d'%(n,len(selected)) for n in range(1,len(selected)+1)])
            self.assertIn((harvest.sha(config), 'runtime/'+CONFIG), selected)
            row = next(r for r in report if r['destination'] == 'runtime/'+CONFIG)
            self.assertIsNone(row['expected_sha256'])
            copied = []
            harvest.copy(selected, found, root/'output', progress=copied.append)
            self.assertEqual(copied, [message for n in range(1,len(selected)+1) for message in
                             ('Copying file %d of %d'%(n,len(selected)), 'Verifying file %d of %d'%(n,len(selected)))])
            self.assertEqual((root/'output/runtime'/CONFIG).read_bytes(), config.read_bytes())
            config.write_bytes(b'another supported unit')
            with self.assertRaisesRegex(ValueError, 'copy verification'):
                harvest.copy(selected, found, root/'corrupted')

    def test_missing_configuration_is_not_substituted_by_an_unrelated_same_name(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows, config = self.fixture(root)
            config.unlink()
            (root/'stock'/config.name).write_bytes(b'wrong location')
            with patch.object(harvest, 'requirements', return_value=rows):
                with self.assertRaisesRegex(ValueError, 'configuration is missing'):
                    harvest.check(root, [root/'stock'])

    def test_native_firmware_variants_are_accepted_and_copy_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows, config = self.fixture(root)
            (root/'stock/lib/libnative.so').write_bytes(b'newer native firmware')
            with patch.object(harvest, 'requirements', return_value=rows):
                selected, found = harvest.check(root, [root/'stock'])
            digest = next(h for h, name in selected if name == 'runtime/lib/libnative.so')
            self.assertEqual(found[digest].read_bytes(), b'newer native firmware')
            harvest.copy(selected, found, root/'copy')
            self.assertEqual((root/'copy/runtime/lib/libnative.so').read_bytes(), b'newer native firmware')

    def test_manifest_supports_presence_marker_and_standalone_preparation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root/CONFIG
            config.parent.mkdir(parents=True)
            config.write_bytes(b'per-device settings')
            manifest = root/'vendor-files.sha256'
            manifest.write_text('PRESENT  '+CONFIG+'  Required target configuration\n')
            self.assertEqual(harvest.manifest(manifest), [('PRESENT', CONFIG)])
            self.assertEqual(prepare.fingerprint_files(manifest, root), [(config, CONFIG)])
            config.unlink()
            with self.assertRaisesRegex(ValueError, 'missing'):
                prepare.fingerprint_files(manifest, root)
