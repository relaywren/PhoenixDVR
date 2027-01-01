"""Packaging must execute the assembled preparation path, not a source substitute."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


gate = load('preparation_gate_test', ROOT/'tools/check-install-preparation.py')
distribution = load('preparation_distribution_test', ROOT/'tools/package-distribution.py')


def tar_bytes(files, prefix=''):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w:gz') as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(prefix+name); member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


class InstallPreparationGateTests(unittest.TestCase):
    def fixture(self, root, rejected=False):
        payload = root/'usb-payload'; phoenix = payload/'phoenix'; phoenix.mkdir(parents=True)
        for path in (ROOT/'bootstrap').iterdir():
            if path.suffix == '.py' or path.name == 'stage1.sh':
                (phoenix/path.name).write_bytes(path.read_bytes())
        theme = io.BytesIO()
        with zipfile.ZipFile(theme, 'w') as archive:
            archive.writestr('theme.json', json.dumps({'id': 'mythcenter', 'name': 'Test', 'licence': 'CC0'}))
        assets = {'usr/local/sbin/'+name: b'fixture' for name in
                  ('phoenix-tvheadend.apk', 'phoenix-tvheadend-previous.apk',
                   'phoenix-tvheadend-package.json', 'phoenix-boot-splash.raw')}
        assets['usr/local/sbin/phoenix-theme-mythcenter.zip'] = theme.getvalue()
        system = tar_bytes(assets)
        base = b'synthetic shared rootfs'
        metadata = {'id': 'synthetic', 'system_payload_sha256': hashlib.sha256(system).hexdigest(),
                    'rootfs_sha256': hashlib.sha256(base).hexdigest()}
        preparation = (ROOT/'runtime/prepare.py').read_bytes()
        if rejected:
            preparation = b'def verify_package(package): pass\ndef copy_system_payload(package, root): raise ValueError("shipped validator rejected bundle")\n'
        files = {'prepare.py': preparation, 'MANIFEST.json': json.dumps(metadata).encode(),
                 'payload/system.tar.gz': system,
                 'project/source/boot/rootfs/usr/local/sbin/phoenix-themes.py':
                 (ROOT/'runtime/project/source/boot/rootfs/usr/local/sbin/phoenix-themes.py').read_bytes()}
        sums = dict(files, **{'payload/base-rootfs.tar.gz': base})
        files['SHA256SUMS'] = ''.join(hashlib.sha256(data).hexdigest()+'  '+name+'\n' for name, data in sorted(sums.items())).encode()
        (phoenix/'base-rootfs.tar.gz').write_bytes(base)
        (phoenix/'clean-boot-package.tar.gz').write_bytes(tar_bytes(files, 'synthetic/'))
        self.manifest(payload)
        return payload

    def manifest(self, payload):
        files = sorted(path for path in payload.rglob('*') if path.is_file() and path.name != 'payload.json')
        rows = [{'Path': path.relative_to(payload).as_posix(), 'Bytes': path.stat().st_size,
                 'Sha256': gate.sha(path)} for path in files]
        (payload/'payload.json').write_text(json.dumps({'Files': rows}))

    def test_shipped_preparation_stages_every_theme_bundle_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            report = gate.check(self.fixture(Path(directory)))
            self.assertTrue(report['passed'])
            self.assertEqual(report['theme_packs'], ['phoenix-theme-mythcenter.zip'])
            self.assertEqual(len(report['staged_system_assets']), 5)
            self.assertIn('boot_splash.py', report['ram_modules'])

    def test_missing_ram_import_cannot_pass_with_a_valid_payload_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = self.fixture(Path(directory))
            stage1 = payload/'phoenix/stage1.sh'
            stage1.write_text(stage1.read_text().replace('"$USB/phoenix/boot_splash.py" ', ''))
            self.manifest(payload)
            with self.assertRaisesRegex(ValueError, 'RAM installer import failed'):
                gate.check(payload)

    def test_distribution_stops_before_output_when_shipped_validator_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); payload = self.fixture(root, rejected=True)
            with self.assertRaisesRegex(ValueError, 'shipped validator rejected'):
                distribution.publish(root/'missing.exe', payload, ROOT, root/'unused.zip', root/'release', 'synthetic')
            self.assertFalse((root/'release').exists())

    def test_final_installer_archive_uses_the_same_rehearsal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); payload = self.fixture(root); installer = root/'installer.zip'
            with zipfile.ZipFile(installer, 'w') as archive:
                for path in payload.rglob('*'):
                    if path.is_file(): archive.write(path, 'usb-payload/'+path.relative_to(payload).as_posix())
            self.assertEqual(gate.check_installer(installer)['theme_packs'], ['phoenix-theme-mythcenter.zip'])


if __name__ == '__main__':
    unittest.main()
