"""Optional system assets survive install staging and legacy signed updates."""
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


prepare = load('system_prepare', ROOT/'source/provision/prepare.py')
signer = load('system_signer', ROOT/'tools/package-update.py')


def archive(path, files, link=False):
    with tarfile.open(path, 'w:gz') as bundle:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            if link:
                member.type = tarfile.SYMTYPE; member.linkname = '/etc/shadow'
                bundle.addfile(member)
            else:
                member.size = len(data); bundle.addfile(member, io.BytesIO(data))


class SystemPayloadTests(unittest.TestCase):
    def fixture(self, root, extra=None, link=False):
        package = root/'package'; (package/'payload').mkdir(parents=True)
        files = {'usr/local/sbin/'+name: b'fixture' for name in
            ('phoenix-tvheadend.apk', 'phoenix-tvheadend-previous.apk',
             'phoenix-tvheadend-package.json', 'phoenix-boot-splash.raw')}
        files.update(extra or {})
        archive(package/'payload/system.tar.gz', files, link=link)
        digest = hashlib.sha256((package/'payload/system.tar.gz').read_bytes()).hexdigest()
        (package/'MANIFEST.json').write_text(json.dumps({'system_payload_sha256': digest}))
        validator = package/'project/source/boot/rootfs/usr/local/sbin/phoenix-themes.py'
        validator.parent.mkdir(parents=True)
        validator.write_bytes((ROOT/'source/boot/rootfs/usr/local/sbin/phoenix-themes.py').read_bytes())
        return package, files

    def theme(self, identity='mythcenter', extra=None):
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as bundle:
            bundle.writestr('theme.json', json.dumps({'id': identity, 'name': 'Test theme', 'author': 'Tester',
                                                    'version': '1', 'licence': 'CC0', 'description': 'Test theme', 'tokens': {}}))
            for name, data in (extra or {}).items():
                bundle.writestr(name, data)
        return output.getvalue()

    def test_preparation_accepts_and_preserves_valid_theme_packs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package, files = self.fixture(root, {'usr/local/sbin/phoenix-theme-mythcenter.zip': self.theme()})
            prepare.copy_system_payload(package, root/'candidate')
            self.assertEqual({name: (root/'candidate'/name).read_bytes() for name in files}, files)

    def test_invalid_theme_contents_and_identity_are_refused_before_any_copy(self):
        for content in (b'not a zip', self.theme('another'), self.theme(extra={'../escape.txt': b'bad'})):
            with self.subTest(content_size=len(content)), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                package, _ = self.fixture(root, {'usr/local/sbin/phoenix-theme-mythcenter.zip': content})
                with self.assertRaises(ValueError):
                    prepare.copy_system_payload(package, root/'candidate')
                self.assertFalse((root/'candidate').exists())

    def test_missing_required_asset_and_duplicate_tar_members_are_refused(self):
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); package, files = self.fixture(root)
                items = list(files.items())
                items = items + items[:1] if duplicate else items[1:]
                with tarfile.open(package/'payload/system.tar.gz', 'w:gz') as bundle:
                    for name, data in items:
                        member = tarfile.TarInfo(name); member.size = len(data)
                        bundle.addfile(member, io.BytesIO(data))
                (package/'MANIFEST.json').write_text(json.dumps({'system_payload_sha256': prepare.sha(package/'payload/system.tar.gz')}))
                with self.assertRaisesRegex(ValueError, 'Invalid system'):
                    prepare.copy_system_payload(package, root/'candidate')
                self.assertFalse((root/'candidate').exists())

    def test_preparation_copies_assets_without_installing_on_the_running_system(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); package, files = self.fixture(root)
            prepare.copy_system_payload(package, root/'candidate')
            self.assertEqual({name: (root/'candidate'/name).read_bytes() for name in files}, files)

    def test_unlisted_paths_and_links_are_refused_before_copy(self):
        for extra, link in (({'etc/shadow': b'bad'}, False), ({}, True)):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory); package, _ = self.fixture(root, extra, link)
                with self.assertRaisesRegex(ValueError, 'Invalid system'):
                    prepare.copy_system_payload(package, root/'candidate')
                self.assertFalse((root/'candidate').exists())

    def test_corrupted_bundle_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); package, _ = self.fixture(root)
            (package/'payload/system.tar.gz').write_bytes(b'bad')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                prepare.copy_system_payload(package, root/'candidate')

    def test_system_assets_are_in_the_signed_manifest_using_existing_boot_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); package, files = self.fixture(root)
            apps = root/'apps.tar.gz'
            archive(apps, {'data/native-frontend/version.txt': b'test\n', 'data/native-frontend/frontend.py': b'code'})
            runtime = root/'runtime.tar.gz'
            archive(runtime, {'runtime/payload/apps.tar.gz': apps.read_bytes(),
                              'runtime/MANIFEST.json': (package/'MANIFEST.json').read_bytes(),
                              'runtime/payload/system.tar.gz': (package/'payload/system.tar.gz').read_bytes()})
            target = root/'update.tar.gz'
            signer.build(runtime, None, target)
            manifest, result = signer.updater.package(target, allow_unsigned=True)
            for name, data in files.items():
                self.assertEqual(result['rootfs/'+name], data)
                self.assertEqual(manifest['files']['rootfs/'+name]['sha256'], hashlib.sha256(data).hexdigest())

    AIRPLAY = {'usr/local/sbin/phoenix-airplay': b'daemon', 'usr/local/sbin/phoenix-mirror': b'mirror',
               'usr/local/sbin/phoenix-airplay-source.tar.gz': b'source'}

    def test_airplay_is_all_or_nothing_and_executable_after_update(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); package, files = self.fixture(root, dict(self.AIRPLAY))
            prepare.copy_system_payload(package, root/'candidate')
            self.assertEqual((root/'candidate/usr/local/sbin/phoenix-mirror').read_bytes(), b'mirror')
            apps = root/'apps.tar.gz'
            archive(apps, {'data/native-frontend/version.txt': b'test\n', 'data/native-frontend/frontend.py': b'code'})
            runtime = root/'runtime.tar.gz'
            archive(runtime, {'runtime/payload/apps.tar.gz': apps.read_bytes(),
                              'runtime/MANIFEST.json': (package/'MANIFEST.json').read_bytes(),
                              'runtime/payload/system.tar.gz': (package/'payload/system.tar.gz').read_bytes()})
            signer.build(runtime, None, root/'update.tar.gz')
            manifest, _ = signer.updater.package(root/'update.tar.gz', allow_unsigned=True)
            modes = {name: row['mode'] for name, row in manifest['files'].items() if 'airplay' in name or 'mirror' in name}
            self.assertEqual(modes, {'rootfs/usr/local/sbin/phoenix-airplay': 0o755, 'rootfs/usr/local/sbin/phoenix-mirror': 0o755,
                                     'rootfs/usr/local/sbin/phoenix-airplay-source.tar.gz': 0o644})
        for missing in self.AIRPLAY:
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                package, _ = self.fixture(root, {k: v for k, v in self.AIRPLAY.items() if k != missing})
                with self.assertRaisesRegex(ValueError, 'Invalid system'):
                    prepare.copy_system_payload(package, root/'candidate')

    def test_airplay_bundle_requires_a_matching_build_lock_and_ships_source(self):
        system = load('system_packager', ROOT/'tools/package-system.py')
        record = load('airplay_record', ROOT/'tools/record-airplay-build.py')
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory)
            (dist/'phoenix-airplay').write_bytes(b'daemon'); (dist/'phoenix-mirror').write_bytes(b'mirror')
            (dist/'verification.json').write_text(json.dumps([{'file': 'phoenix-mirror', 'release_metadata_verified': True,
                                                              'sha256': hashlib.sha256(b'mirror').hexdigest()}]))
            record.record(dist, dist/'airplay-source-lock.json')
            files = system.airplay_files(dist)
            self.assertEqual(files['phoenix-airplay'], b'daemon')
            with tarfile.open(fileobj=io.BytesIO(files['phoenix-airplay-source.tar.gz'])) as source:
                names = source.getnames()
            self.assertIn('phoenix-airplay-source/airplay/daemon/phoenix-airplay.c', names)
            self.assertIn('phoenix-airplay-source/airplay/daemon/uxplay-lib/LICENSE-UxPlay-GPL-3.0', names)
            self.assertIn('phoenix-airplay-source/LICENSE', names)
            self.assertFalse(any('__pycache__' in n for n in names))
            (dist/'phoenix-airplay').write_bytes(b'other')
            with self.assertRaisesRegex(ValueError, 'receipt'):
                system.airplay_files(dist)
            (dist/'phoenix-airplay').write_bytes(b'daemon')
            lock = json.loads((dist/'airplay-source-lock.json').read_text())
            lock['inputs']['airplay/build.sh'] = '0' * 64
            (dist/'airplay-source-lock.json').write_text(json.dumps(lock))
            with self.assertRaisesRegex(ValueError, 'source differs'):
                system.airplay_files(dist)


if __name__ == '__main__':
    unittest.main()
