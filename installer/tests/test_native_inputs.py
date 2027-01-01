"""Native replacements require matching manifest, build lock and ABI verification."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('native_runtime_source', ROOT/'tools/runtime-source.py')
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


class NativeInputsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.expected, self.files = {}, {}
        rows = []
        for name, target in runtime.NATIVE_PATHS.items():
            data = b'\x7fELF' + name.encode()
            (self.root/name).write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            self.expected[name] = digest
            self.files[target] = data
            rows.append({'file': name, 'sha256': digest, 'release_metadata_verified': True,
                         'imports_satisfied_by_vendor_libraries': True})
        self.rows = rows
        (self.root/'verification.json').write_text(json.dumps(rows))
        (self.root/'native-source-lock.json').write_text(json.dumps({'outputs': self.expected}))

    def test_matching_complete_native_bundle_is_accepted(self):
        self.assertEqual(runtime.native_files(self.root, self.expected), self.files)

    def test_changed_binary_is_rejected(self):
        (self.root/'tuner-manager').write_bytes(b'\x7fELFchanged')
        with self.assertRaisesRegex(ValueError, 'receipt mismatch'):
            runtime.native_files(self.root, self.expected)

    def test_manifest_mismatch_is_rejected(self):
        expected = dict(self.expected, **{'tuner-manager': '0'*64})
        with self.assertRaisesRegex(ValueError, 'receipt mismatch'):
            runtime.native_files(self.root, expected)

    def test_incomplete_or_unverified_build_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            runtime.native_files(self.root, {'tuner-manager': self.expected['tuner-manager']})
        self.rows[0]['release_metadata_verified'] = False
        (self.root/'verification.json').write_text(json.dumps(self.rows))
        with self.assertRaisesRegex(ValueError, 'receipt mismatch'):
            runtime.native_files(self.root, self.expected)

    def package(self, path, files):
        with tarfile.open(path, 'w:gz') as archive:
            for name, data in files.items():
                member = tarfile.TarInfo('runtime/'+name); member.size = len(data)
                archive.addfile(member, io.BytesIO(data))

    def test_stale_runtime_cannot_silently_ship_an_old_native_component(self):
        apps = io.BytesIO()
        with tarfile.open(fileobj=apps, mode='w:gz') as archive:
            for name, data in self.files.items():
                member = tarfile.TarInfo(name); member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        expected = dict(self.expected, **{'tuner-manager': '0'*64})
        original, output = self.root/'input.tar.gz', self.root/'output.tar.gz'
        self.package(original, {'MANIFEST.json': json.dumps({'id': 'runtime', 'native': expected}).encode(),
                               'payload/apps.tar.gz': apps.getvalue()})
        with self.assertRaisesRegex(ValueError, 'provide matching --native-dir'):
            runtime.repack(original, output)
        self.assertFalse(output.exists())

    def test_verified_bundle_can_replace_only_expected_native_components(self):
        apps = io.BytesIO()
        with tarfile.open(fileobj=apps, mode='w:gz') as archive:
            for name, data in self.files.items():
                raw = b'\x7fELFold' if name.endswith('/tuner-manager') else data
                member = tarfile.TarInfo(name); member.size = len(raw)
                archive.addfile(member, io.BytesIO(raw))
        result = runtime.pack_apps(apps.getvalue(), native=self.root, expected=self.expected)
        self.assertEqual(runtime.app_members(result)[0], self.files)


if __name__ == '__main__':
    unittest.main()
