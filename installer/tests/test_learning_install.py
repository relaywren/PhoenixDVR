import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('learning_import', ROOT/'tools/import-learning-payload.py')
importer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(importer)

class LearningImportTests(unittest.TestCase):
    def test_importer_uses_the_same_reviewed_pin_as_the_client(self):
        self.assertEqual(importer.PAYLOAD_SHA, importer.reviewed_payload_sha(ROOT/'src/LearningRelease.cs'))

    def test_missing_malformed_and_duplicate_pins_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            pin = Path(folder)/'LearningRelease.cs'
            valid = 'public const string PayloadSha="'+'a'*64+'";'
            for contents in ('', 'public const string PayloadSha="invalid";', valid+'\n'+valid, valid+'\npublic const string PayloadSha="invalid";'):
                pin.write_text(contents, encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'exactly one reviewed'):
                    importer.reviewed_payload_sha(pin)

    def fixture(self, root, corrupt=False):
        data = b'pinned payload contents'
        manifest = json.dumps({'Files': [{'Path': 'phoenix/stage1.sh', 'Bytes': len(data),
                                         'Sha256': hashlib.sha256(data).hexdigest()}]}).encode()
        archive = root/'installer.zip'
        with zipfile.ZipFile(archive, 'w') as source:
            source.writestr('release/usb-payload/payload.json', manifest)
            source.writestr('release/usb-payload/phoenix/stage1.sh', b'changed' if corrupt else data)
        return archive, hashlib.sha256(manifest).hexdigest(), data

    def test_matching_payload_is_imported_without_rebuilding_or_rewriting(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive, pin, data = self.fixture(root)
            with patch.object(importer, 'PAYLOAD_SHA', pin):
                result = importer.import_payload(archive, root/'out')
            self.assertTrue(result['reviewed_payload_unchanged'])
            self.assertEqual((root/'out/phoenix/stage1.sh').read_bytes(), data)

    def test_wrong_release_is_refused_before_creating_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive, _, _ = self.fixture(root)
            with self.assertRaisesRegex(ValueError, 'reviewed companion'):
                importer.import_payload(archive, root/'out')
            self.assertFalse((root/'out').exists())

    def test_corrupt_member_is_refused_before_creating_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive, pin, _ = self.fixture(root, corrupt=True)
            with patch.object(importer, 'PAYLOAD_SHA', pin):
                with self.assertRaisesRegex(ValueError, 'checksum differs'):
                    importer.import_payload(archive, root/'out')
            self.assertFalse((root/'out').exists())
