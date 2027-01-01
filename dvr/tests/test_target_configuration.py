import importlib.util
from pathlib import Path
import tempfile
import unittest
import json
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('configuration_prepare', ROOT/'source/provision/prepare.py')
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


class ConfigurationPolicyTests(unittest.TestCase):
    def dependencies_fixture(self, root):
        package, vendor, fonts = root/'package', root/'vendor', root/'fonts'
        dependencies = package/'project/dependencies'
        dependencies.mkdir(parents=True)
        library = vendor/'lib/library.so'
        browser = vendor/'opt/chromium/bin/chrome.202612010000'
        resources = browser.parent/'resources.pak'
        maps = browser.parent/'irkeymap/remote.ini'
        font, module = fonts/'Texta.ttf', root/'modules/nexus.ko'
        for path in (library, browser, resources, maps, font, module):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'newer firmware file: '+path.name.encode())
        (dependencies/'vendor-files.sha256').write_text('0'*64+'  lib/library.so\n')
        (dependencies/'browser-files.sha256').write_text('0'*64+'  bin/chrome.202504071556\n'+'0'*64+'  bin/resources.pak\n')
        (dependencies/'catalog.json').write_text(json.dumps({'downloads':{'fonts':[{'name':'Texta.ttf','sha256':'0'*64}]},'target_firmware':{'module_sha256':'0'*64}}))
        return package, vendor, fonts, module, browser, (library, resources, font, module, maps)

    def test_preparation_accepts_versions_without_a_reference_hash_override(self):
        with tempfile.TemporaryDirectory() as directory:
            package, vendor, fonts, module, browser, files = self.dependencies_fixture(Path(directory))
            with patch.object(prepare, 'module', return_value=SimpleNamespace(newest=lambda candidates:browser)):
                native, browser_files, catalog = prepare.dependencies(package,vendor,fonts,module)
            self.assertEqual(len(native),1)
            self.assertEqual(len(browser_files),3)
            self.assertIn('bin/'+browser.name,[name for path,name in browser_files])

    def test_preparation_still_requires_each_dependency(self):
        with tempfile.TemporaryDirectory() as directory:
            package, vendor, fonts, module, browser, files = self.dependencies_fixture(Path(directory))
            for path in files:
                with self.subTest(path=path.name):
                    data=path.read_bytes();path.unlink()
                    try:
                        with patch.object(prepare, 'module', return_value=SimpleNamespace(newest=lambda candidates:browser)):
                            with self.assertRaisesRegex(ValueError,'(?i)missing|empty'):
                                prepare.dependencies(package,vendor,fonts,module)
                    finally:
                        path.write_bytes(data)

    def test_required_files_cannot_escape_the_approved_vendor_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);vendor=root/'vendor';vendor.mkdir()
            (root/'outside.so').write_bytes(b'not a dependency')
            manifest=root/'vendor-files.sha256';manifest.write_text('0'*64+'  ../outside.so\n')
            with self.assertRaisesRegex(ValueError,'escapes'):
                prepare.fingerprint_files(manifest,vendor)

    def test_corrupt_dependency_copy_is_rejected_without_reference_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.so';source.write_bytes(b'actual firmware')
            with patch.object(prepare.shutil,'copyfile',side_effect=lambda src,dst:Path(dst).write_bytes(b'corrupt copy')):
                with self.assertRaisesRegex(ValueError,'copy verification failed'):
                    prepare.copy_verified([(source,'library.so')],root/'copy')
    def test_target_configuration_presence_and_copy_integrity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            relative = 'home/hybroad/share/.DTV_frontend_config.cfg'
            config = root/'target'/relative
            config.parent.mkdir(parents=True)
            config.write_bytes(b'unit-specific settings')
            manifest = root/'vendor-files.sha256'
            manifest.write_text('PRESENT  '+relative+'  Required target configuration\n')
            files = prepare.fingerprint_files(manifest, root/'target')
            prepare.copy_verified(files, root/'copy')
            self.assertEqual((root/'copy'/relative).read_bytes(), config.read_bytes())
            config.unlink()
            with self.assertRaisesRegex(ValueError, 'missing'):
                prepare.fingerprint_files(manifest, root/'target')

    def test_native_firmware_variants_are_accepted_when_required_file_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'lib.so').write_bytes(b'unknown firmware')
            manifest = root/'vendor-files.sha256'
            manifest.write_text('0'*64+'  lib.so\n')
            files = prepare.fingerprint_files(manifest, root)
            self.assertEqual(files, [(root/'lib.so', 'lib.so')])
