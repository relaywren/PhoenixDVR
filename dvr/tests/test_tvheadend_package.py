import gzip
import hashlib
import importlib.util
import io
import re
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT/'build/tvheadend'
spec = importlib.util.spec_from_file_location('tvheadend_upgrade', PACKAGE/'tvheadend-upgrade.py')
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)


def segment(members, end=False):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    data = raw.getvalue()
    if not end:
        data = data.rstrip(b'\0')
        data += b'\0'*(-len(data) % 512)
    return gzip.compress(data)


def fake_apk(path, name='tvheadend', version='4.3_git20260214-r100', arch='armv7'):
    info = ('pkgname = %s\npkgver = %s\narch = %s\n' % (name, version, arch)).encode()
    # Signature, control and data segments, as abuild writes them.
    data = segment([('.SIGN.RSA.key.rsa.pub', b'x')]) + segment([('.PKGINFO', info)]) + segment([('usr/bin/tvheadend', b'bin')], end=True)
    Path(path).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


class RecipeTests(unittest.TestCase):
    def test_apkbuild_lists_every_patch_with_its_checksum(self):
        text = (PACKAGE/'APKBUILD').read_text()
        patches = sorted(p.name for p in (PACKAGE/'patches').glob('*.patch'))
        self.assertEqual(len(patches), 19)
        source = text.split('source="', 1)[1].split('"', 1)[0].split()
        self.assertEqual(source[2:], patches)
        sums = dict(reversed(line.split('  ', 1)) for line in text.split('sha512sums="', 1)[1].split('"', 1)[0].strip().splitlines())
        for name in patches + ['tvheadend.initd']:
            self.assertEqual(sums[name], hashlib.sha512((PACKAGE/'patches'/name if name.endswith('.patch') else PACKAGE/name).read_bytes()).hexdigest(), name)

    def test_same_upstream_commit_and_a_release_above_alpine(self):
        text = (PACKAGE/'APKBUILD').read_text()
        self.assertIn('_commit=5abbcda4d8c82d2d4889452a7056a7bfcd728fc6', text)
        self.assertIn('pkgver=4.3_git20260214\n', text)
        self.assertGreater(int(re.search(r'^pkgrel=(\d+)$', text, re.M).group(1)), 2)
        self.assertIn('-phoenix1', text)
        catalog = (ROOT/'dependencies/catalog.json').read_text()
        self.assertIn('tvheadend-4.3_git20260214-r1', catalog)

    def test_patches_are_lf_mail_format(self):
        for path in (PACKAGE/'patches').glob('*.patch'):
            data = path.read_bytes()
            self.assertNotIn(b'\r\n', data, path.name)
            self.assertTrue(data.startswith(b'From '), path.name)


class SourceExportTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('package_source', ROOT/'tools/package-source.py')
        self.export = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.export)

    def test_public_source_carries_the_whole_recipe(self):
        files = self.export.entries(ROOT)
        names = {name for name in files if name.startswith('build/tvheadend/')}
        expected = {'build/tvheadend/'+p.relative_to(PACKAGE).as_posix() for p in PACKAGE.rglob('*')
                    if p.is_file() and '__pycache__' not in p.parts}
        self.assertEqual(names, expected)
        self.assertIn('build/tvheadend/APKBUILD', names)
        self.assertIn('docs/WEB-SETTINGS.md', files)

    def test_only_unchanged_upstream_patches_skip_the_naming_check(self):
        files = {name: data for name, data in self.export.entries(ROOT).items() if name.startswith('build/tvheadend/')}
        matches = self.export.audit(files)
        self.assertEqual(sorted(matches), sorted(self.export.THIRD_PARTY_NAMING_EXEMPT))
        name = sorted(self.export.THIRD_PARTY_NAMING_EXEMPT)[0]
        changed = dict(files)
        changed[name] = files[name] + b'\n'
        with self.assertRaisesRegex(ValueError, 'prohibited'):
            self.export.audit(changed)


class UpgradeTests(unittest.TestCase):
    def test_boot_rollback_selects_only_the_exact_saved_installed_package(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); backups=root/'backups'; saved=backups/'tvheadend-fixture/target.apk'
            saved.parent.mkdir(parents=True)
            bundled=root/'phoenix-tvheadend-previous.apk'; old=fake_apk(bundled,version='4.3_git20260214-r1')
            digest=fake_apk(saved)
            data={'version':'4.3_git20260214-r101','previous_sha256':old,
                  'retained_rollback_sha256':{'4.3_git20260214-r100':digest}}
            with mock.patch.object(upgrade,'SBIN',root),mock.patch.object(upgrade,'BACKUPS',backups):
                self.assertEqual(upgrade.boot_rollback(data,'4.3_git20260214-r1'),(bundled,old))
                self.assertEqual(upgrade.boot_rollback(data,'4.3_git20260214-r100'),(saved,digest))
                saved.write_bytes(saved.read_bytes()+b'changed')
                with self.assertRaisesRegex(upgrade.Stop,'No verified rollback APK'):
                    upgrade.boot_rollback(data,'4.3_git20260214-r100')
                self.assertEqual(upgrade.boot_rollback(data,'4.3_git20260214-r101'),(bundled,old))

    def test_reads_installed_version_from_apk_database(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory)/'installed'
            db.write_text('P:python3\nV:3.14.10-r1\n\nP:tvheadend\nV:4.3_git20260214-r1\nA:armv7\n\n')
            self.assertEqual(upgrade.installed_version(db), '4.3_git20260214-r1')
            db.write_text('P:python3\nV:3.14.10-r1\n\n')
            self.assertIsNone(upgrade.installed_version(db))

    def test_reads_package_metadata_from_v2_segments(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'tvheadend.apk'
            fake_apk(path)
            self.assertEqual(upgrade.package_info(path), {'name': 'tvheadend', 'version': '4.3_git20260214-r100', 'arch': 'armv7'})
            path.write_bytes(b'ADB.xxxx')
            with self.assertRaises(upgrade.Stop):
                upgrade.package_info(path)

    def test_version_order_detects_rollback(self):
        self.assertLess(upgrade.version_key('4.3_git20260214-r1'), upgrade.version_key('4.3_git20260214-r100'))
        self.assertLess(upgrade.version_key('4.3_git20260214-r100'), upgrade.version_key('4.3_git20261227-r1'))
        with self.assertRaises(upgrade.Stop):
            upgrade.version_key('5.0-r0')

    def test_recordings_now_or_within_ten_minutes_block_the_change(self):
        now = 1_800_000_000
        rows = [{'sched_status': 'recording', 'disp_title': 'News'},
                {'sched_status': 'scheduled', 'start_real': now+300, 'disp_title': 'Soon'},
                {'sched_status': 'scheduled', 'start_real': now+3600, 'disp_title': 'Later'}]
        self.assertEqual(upgrade.busy_recordings(rows, now), ['News', 'Soon'])
        self.assertEqual(upgrade.busy_recordings(rows[2:], now), [])

    def test_refuses_ram_root_because_the_package_would_be_lost(self):
        with tempfile.TemporaryDirectory() as directory:
            mode = Path(directory)/'mode'
            mode.write_text('PHOENIX_RAM_ROOT\n')
            with mock.patch.object(upgrade, 'ROOT_MODE', mode), mock.patch('os.geteuid', return_value=0, create=True):
                with self.assertRaisesRegex(upgrade.Stop, 'HDD root'):
                    upgrade.check_system()

    def test_install_checks_hash_before_touching_the_service(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'tvheadend.apk'
            fake_apk(path)
            args = mock.Mock(package=str(path), sha256='0'*64, reinstall=False, skip_recording_check=False)
            with mock.patch.object(upgrade, 'check_system'), mock.patch.object(upgrade, 'stop_tvheadend') as stop:
                with self.assertRaisesRegex(upgrade.Stop, 'SHA-256'):
                    upgrade.install(args)
                stop.assert_not_called()

    def test_install_refuses_another_package_or_architecture(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'other.apk'
            for name, arch in (('ffmpeg', 'armv7'), ('tvheadend', 'x86_64')):
                digest = fake_apk(path, name=name, arch=arch)
                args = mock.Mock(package=str(path), sha256=digest, reinstall=False, skip_recording_check=False)
                with mock.patch.object(upgrade, 'check_system'), mock.patch.object(upgrade, 'stop_tvheadend') as stop:
                    with self.assertRaisesRegex(upgrade.Stop, 'Not an armv7'):
                        upgrade.install(args)
                    stop.assert_not_called()

    def test_downgrade_is_one_exact_version_transaction_without_removal(self):
        calls = []
        with mock.patch.object(upgrade, 'run', side_effect=lambda command, **kw: calls.append(command) or ''), mock.patch('os.sync', create=True):
            upgrade.apk_install(Path('/x/old.apk'), '4.3_git20260214-r1', '4.3_git20260214-r100')
            self.assertEqual([c[:2] for c in calls], [['apk', 'add']])
            self.assertIn('tvheadend=4.3_git20260214-r1', calls[0])
            calls.clear()
            upgrade.apk_install(Path('/x/new.apk'), '4.3_git20260214-r100', '4.3_git20260214-r1')
            self.assertEqual([c[:2] for c in calls], [['apk', 'add']])
            self.assertIn('--no-network', calls[0])

    def test_pagination_limit_does_not_silently_allow_recordings(self):
        with mock.patch.object(upgrade, 'api', return_value={'entries': [{}]*200}):
            with self.assertRaisesRegex(upgrade.Stop, 'exceeds limit'):
                upgrade.require_idle()

    def test_same_version_recovery_uses_verified_offline_fix_not_add_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory)/'previous.apk'; fake_apk(package, version='4.3_git20260214-r1')
            with mock.patch.object(upgrade, 'run', return_value='') as run, mock.patch('os.sync', create=True):
                upgrade.apk_install(package, '4.3_git20260214-r1', '4.3_git20260214-r1')
                commands = [call.args[0] for call in run.call_args_list]
                self.assertEqual([c[:2] for c in commands], [['apk','add'], ['apk','index'], ['apk','fix']])
                self.assertIn('--no-network', commands[-1]); self.assertIn('--reinstall', commands[-1])
                self.assertEqual(commands[-1][-1], 'tvheadend')
                self.assertIn('tvheadend=4.3_git20260214-r1', commands[0])

    def test_file_only_recovery_cannot_leave_apk_database_inconsistent(self):
        with self.assertRaisesRegex(upgrade.Stop, 'APK database'):
            upgrade.restore_files('/unused')

    def test_manual_install_does_not_recover_a_live_interrupted_transaction(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory)/'transaction.json'
            journal.write_text(json.dumps({'phase': 'installing'}))
            with mock.patch.object(upgrade, 'JOURNAL', journal), mock.patch.object(upgrade, 'check_system'), \
                 mock.patch.object(upgrade, 'checked_package', return_value=(Path('/unused'), {})), \
                 mock.patch.object(upgrade, 'apk_install') as apk:
                with self.assertRaisesRegex(upgrade.Stop, 'next boot'):
                    upgrade.install(mock.Mock())
                apk.assert_not_called()

    def test_failed_backup_restarts_the_backend_without_changing_packages(self):
        with self.transaction() as (args, calls, state):
            with mock.patch.object(upgrade, 'backup', side_effect=OSError('disk full')):
                with self.assertRaisesRegex(upgrade.Stop, 'disk full'):
                    upgrade.install(args)
            self.assertEqual(calls, ['stop', 'start'])

    def test_failed_health_restores_the_previous_apk_and_database(self):
        with self.transaction() as (args, calls, state):
            with mock.patch.object(upgrade, 'wait_running', side_effect=upgrade.Stop('unhealthy')):
                with self.assertRaisesRegex(upgrade.Stop, 'unhealthy'):
                    upgrade.install(args)
            self.assertEqual(state['version'], '4.3_git20260214-r1')
            self.assertEqual(calls, ['stop', 'apk:r100', 'start', 'stop', 'apk:r1', 'start'])
            import json
            self.assertEqual(json.loads(upgrade.JOURNAL.read_text())['phase'], 'reverted')

    def test_boot_transaction_waits_for_real_backend_health_and_recovers_after_power_loss(self):
        with self.transaction() as (args, calls, state):
            upgrade.install(args, boot=True)
            self.assertEqual(calls, ['stop', 'apk:r100'])
            import json
            self.assertEqual(json.loads(upgrade.JOURNAL.read_text())['phase'], 'awaiting-health')
            upgrade.recover_pending()
            self.assertEqual(state['version'], '4.3_git20260214-r1')
            self.assertEqual(json.loads(upgrade.JOURNAL.read_text())['phase'], 'recovered')

    def test_runtime_helpers_equal_the_reviewed_sources(self):
        boot = ROOT/'source/boot/rootfs/usr/local/sbin'
        self.assertEqual((boot/'phoenix-tvheadend-upgrade.py').read_bytes(), (PACKAGE/'tvheadend-upgrade.py').read_bytes())
        sibling = ROOT.parent/'windows-setup/bootstrap/boot_splash.py'
        if sibling.exists():
            self.assertEqual((boot/'phoenix-boot-splash.py').read_bytes(), sibling.read_bytes())

    def test_boot_entry_cannot_bypass_recording_guard_on_a_running_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory); (folder/'phoenix-tvheadend-package.json').write_text('{}')
            with mock.patch.object(upgrade, 'SBIN', folder), mock.patch.object(upgrade, 'run', return_value='123'), \
                 mock.patch.object(upgrade, 'install') as install:
                with self.assertRaisesRegex(upgrade.Stop, 'running DVR'):
                    upgrade.boot_install()
                install.assert_not_called()

    import contextlib
    @contextlib.contextmanager
    def transaction(self):
        import argparse
        import contextlib
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            directory = Path(directory)
            new, old = directory/'new.apk', directory/'old.apk'
            new_sha = fake_apk(new)
            old_sha = fake_apk(old, version='4.3_git20260214-r1')
            args = argparse.Namespace(package=str(new), sha256=new_sha, rollback_package=str(old),
                rollback_sha256=old_sha, expected_version='new', reinstall=False)
            calls, state = [], {'version': '4.3_git20260214-r1'}
            def apk(path, version, current):
                calls.append('apk:'+version.rsplit('-',1)[1]); state['version'] = version
            def backup(path, current):
                path.mkdir(parents=True)
                return {}
            replacements = {'check_system': lambda: None, 'require_idle': lambda: None,
                'stop_tvheadend': lambda: calls.append('stop'), 'start_tvheadend': lambda: calls.append('start'),
                'backup': backup, 'installed_version': lambda: state['version'], 'apk_install': apk,
                'binary_version': lambda: 'new' if state['version'].endswith('r100') else 'old',
                'wait_running': lambda expected: expected, 'BACKUPS': directory/'backups',
                'JOURNAL': directory/'backups/transaction.json'}
            for name, value in replacements.items(): stack.enter_context(mock.patch.object(upgrade, name, value))
            stack.enter_context(mock.patch('os.sync', create=True))
            yield args, calls, state


if __name__ == '__main__':
    unittest.main()
