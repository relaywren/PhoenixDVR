import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'bootstrap'))
import boot_splash as splash

IMAGE_PATH = next((p for p in (ROOT/'artwork/boot-splash/phoenix-boot-splash.raw',
                             ROOT/'inputs/runtime/usb-payload/phoenix/boot-splash.raw') if p.is_file()), None)
IMAGE = IMAGE_PATH.read_bytes() if IMAGE_PATH else bytes([0x55])*splash.BYTES


def header():
    data = bytearray(splash.OFFSET)
    put = lambda at, value, size: data.__setitem__(slice(at, at+size), value.to_bytes(size, 'little'))
    put(56, splash.FIRST_SECTOR, 4); put(66, splash.WIDTH, 2); put(68, splash.HEIGHT, 2)
    put(70, splash.FORMAT_RGB565, 2); put(88, splash.BYTES, 4); data[100] = 7
    put(0, sum(data[4:128]), 4)
    return bytes(data)


def pixels(value):
    return bytes([value])*splash.BYTES


class BootSplashTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(); self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.target, self.original = root/'p3', root/'p4'
        self.stock = pixels(0x11)
        self.original.write_bytes(header()+self.stock+b'\0'*4096)
        self.target.write_bytes(header()+self.stock+b'\0'*4096)

    def install(self, image=IMAGE):
        with patch.object(splash, 'forget_cache', lambda path: None):
            return splash.install(image, self.target, self.original, block_devices=False)

    def shown(self):
        return splash.read(self.target, splash.OFFSET, splash.BYTES)

    def test_picture_file_matches_the_loader_format(self):
        if IMAGE_PATH is None:
            self.skipTest('Import the companion installer to verify its actual picture; safety tests use fixture pixels')
        self.assertEqual(len(IMAGE), 720*576*2)
        self.assertIn(hashlib.md5(IMAGE).hexdigest(), splash.PHOENIX_PICTURES)

    def test_replaces_original_picture_and_keeps_header_and_tail(self):
        before = self.target.read_bytes()
        self.assertEqual(self.install(), splash.WRITTEN)
        after = self.target.read_bytes()
        self.assertEqual(self.shown(), IMAGE)
        self.assertEqual(after[:splash.OFFSET], before[:splash.OFFSET])
        self.assertEqual(after[splash.OFFSET+splash.BYTES:], before[splash.OFFSET+splash.BYTES:])
        self.assertEqual(self.original.read_bytes()[splash.OFFSET:splash.OFFSET+splash.BYTES], self.stock)

    def test_second_run_changes_nothing(self):
        self.install()
        with patch.object(splash, 'write_pixels', side_effect=AssertionError('no write expected')):
            self.assertEqual(self.install(), splash.ALREADY)

    def test_replaces_known_freetvbox_picture(self):
        known = pixels(0x22)
        with patch.object(splash, 'COMPATIBLE_PICTURES', (hashlib.md5(known).hexdigest(),)):
            self.target.write_bytes(header()+known+b'\0'*4096)
            self.assertEqual(self.install(), splash.WRITTEN)
        self.assertEqual(self.shown(), IMAGE)

    def test_leaves_unknown_picture_alone(self):
        custom = pixels(0x33); self.target.write_bytes(header()+custom+b'\0'*4096)
        self.assertEqual(self.install(), splash.UNKNOWN)
        self.assertEqual(self.shown(), custom)

    def test_rejects_wrong_image_size_and_bad_headers(self):
        self.assertEqual(self.install(IMAGE[:-2]), splash.BAD_IMAGE)
        broken = bytearray(header()); broken[66] = 0
        self.original.write_bytes(bytes(broken)+self.stock)
        self.assertEqual(self.install(), splash.BAD_HEADER)
        self.assertEqual(self.shown(), self.stock)

    def test_short_partition_is_rejected(self):
        self.target.write_bytes(header()+self.stock[:-512])
        self.assertEqual(self.install(), splash.BAD_HEADER)

    def test_bad_readback_restores_original_picture(self):
        real = splash.write_pixels
        calls = []
        def flaky(path, data):
            calls.append(data)
            real(path, data[:-1]+b'\x99' if len(calls) == 1 else data)
        with patch.object(splash, 'write_pixels', flaky):
            self.assertEqual(self.install(), splash.RESTORED)
        self.assertEqual(self.shown(), self.stock)

    def test_write_error_restores_original_picture(self):
        real = splash.write_pixels
        calls = []
        def failing(path, data):
            calls.append(data)
            if len(calls) == 1: raise OSError('I/O error')
            real(path, data)
        with patch.object(splash, 'write_pixels', failing):
            self.assertEqual(self.install(), splash.RESTORED)
        self.assertEqual(self.shown(), self.stock)

    def test_failed_restore_is_reported(self):
        real = splash.write_pixels
        def broken(path, data):
            real(path, pixels(0x55)); raise OSError('I/O error')
        with patch.object(splash, 'write_pixels', broken):
            self.assertEqual(self.install(), splash.NOT_RESTORED)

    def test_write_that_never_started_leaves_original(self):
        with patch.object(splash, 'write_pixels', side_effect=OSError('I/O error')):
            self.assertEqual(self.install(), splash.RESTORED)
        self.assertEqual(self.shown(), self.stock)

    def run_with_backups(self, *folders):
        with patch.object(splash, 'forget_cache', lambda path: None):
            return splash.install(IMAGE, self.target, self.original, block_devices=False, backups=folders)

    def test_backs_up_both_pictures_before_writing(self):
        root = Path(self.folder.name); before = self.target.read_bytes()
        self.assertEqual(self.run_with_backups(root/'hdd', root/'usb'), splash.WRITTEN)
        for place in ('hdd', 'usb'):
            [saved] = list((root/place).glob('splash-*'))
            self.assertEqual((saved/'p3.bin').read_bytes(), before[:splash.OFFSET+splash.BYTES])
            self.assertEqual((saved/'p4.bin').read_bytes(), self.original.read_bytes()[:splash.OFFSET+splash.BYTES])
            self.assertEqual(splash.load_backup(saved)[1], self.stock)

    def test_later_backups_never_replace_earlier_ones(self):
        root = Path(self.folder.name)
        self.run_with_backups(root/'hdd')
        self.target.write_bytes(header()+self.stock+b'\0'*4096)
        self.run_with_backups(root/'hdd')
        self.assertEqual(len(list((root/'hdd').glob('splash-*'))), 2)

    def test_no_write_without_a_backup(self):
        blocker = Path(self.folder.name)/'file'; blocker.write_text('x')
        self.assertEqual(self.run_with_backups(blocker/'below'), splash.NO_BACKUP)
        self.assertEqual(self.shown(), self.stock)

    def test_one_failed_backup_place_is_enough_to_continue(self):
        root = Path(self.folder.name); blocker = root/'file'; blocker.write_text('x')
        self.assertEqual(self.run_with_backups(blocker/'below', root/'hdd'), splash.WRITTEN)


class UninstallTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(); self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.target, self.original = root/'p3', root/'p4'
        self.stock = pixels(0x11)
        self.original.write_bytes(header()+self.stock)
        self.target.write_bytes(header()+self.stock)
        self.cache = patch.object(splash, 'forget_cache', lambda path: None); self.cache.start(); self.addCleanup(self.cache.stop)

    def shown(self):
        return splash.read(self.target, splash.OFFSET, splash.BYTES)

    def restore(self, **kw):
        return splash.restore(self.target, self.original, block_devices=False, **kw)

    def test_restore_puts_original_back(self):
        splash.install(IMAGE, self.target, self.original, block_devices=False)
        self.assertEqual(splash.status(self.target, self.original, False)['picture'], 'phoenix' if IMAGE_PATH else 'custom')
        self.assertEqual(self.restore(), splash.RESTORED)
        self.assertEqual(self.shown(), self.stock)
        self.assertEqual(splash.status(self.target, self.original, False)['picture'], 'original')
        self.assertEqual(self.restore(), splash.ALREADY)

    def test_restore_from_backup_brings_back_earlier_picture(self):
        earlier = pixels(0x22); self.target.write_bytes(header()+earlier)
        root = Path(self.folder.name)
        with patch.object(splash, 'COMPATIBLE_PICTURES', (hashlib.md5(earlier).hexdigest(),)):
            splash.install(IMAGE, self.target, self.original, block_devices=False, backups=[root/'b'])
        [saved] = list((root/'b').glob('splash-*'))
        self.assertEqual(self.restore(backup_folder=saved), splash.RESTORED)
        self.assertEqual(self.shown(), earlier)

    def test_damaged_or_foreign_backup_is_refused(self):
        root = Path(self.folder.name)
        splash.install(IMAGE, self.target, self.original, block_devices=False, backups=[root/'b'])
        [saved] = list((root/'b').glob('splash-*'))
        data = bytearray((saved/'p3.bin').read_bytes()); data[-1] ^= 1; (saved/'p3.bin').write_bytes(bytes(data))
        self.assertEqual(self.restore(backup_folder=saved), splash.BAD_BACKUP)
        self.assertEqual(self.restore(backup_folder=root/'missing'), splash.BAD_BACKUP)
        self.assertEqual(self.shown(), IMAGE)

    def test_command_line_restore(self):
        import io, json
        splash.install(IMAGE, self.target, self.original, block_devices=False)
        out = io.StringIO()
        with patch.object(splash, 'TARGET', self.target), patch.object(splash, 'ORIGINAL', self.original), \
             patch.object(splash, 'check_partition', lambda path, block: True), patch('sys.stdout', out):
            code = splash.main(['restore'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['result'], splash.RESTORED)
        self.assertEqual(self.shown(), self.stock)

    def test_every_result_has_a_message(self):
        for result in (splash.ALREADY, splash.WRITTEN, splash.RESTORED, splash.BAD_IMAGE,
                       splash.BAD_HEADER, splash.UNKNOWN, splash.NOT_RESTORED):
            self.assertIn(result, splash.MESSAGES)


class InstallerSplashTests(unittest.TestCase):
    def test_installer_never_fails_on_splash_errors(self):
        import stage2
        with patch.object(stage2.boot_splash, 'install', side_effect=RuntimeError('boom')), patch.object(stage2, 'event'):
            self.assertEqual(stage2.install_splash(IMAGE), 'skipped: RuntimeError')
        self.assertEqual(stage2.install_splash(None), 'not-included')

    def test_installer_uses_only_a_checksummed_picture(self):
        import stage2
        with tempfile.TemporaryDirectory() as folder:
            usb = Path(folder); (usb/'phoenix').mkdir()
            (usb/'phoenix/boot-splash.raw').write_bytes(IMAGE)
            digest = hashlib.sha256(IMAGE).hexdigest()
            with patch.object(stage2, 'USB', usb):
                (usb/'phoenix/SHA256SUMS').write_text(digest+'  phoenix/boot-splash.raw\n')
                self.assertEqual(stage2.splash_image(), IMAGE)
                (usb/'phoenix/SHA256SUMS').write_text('0'*64+'  phoenix/boot-splash.raw\n')
                self.assertIsNone(stage2.splash_image())
                (usb/'phoenix/boot-splash.raw').unlink()
                self.assertIsNone(stage2.splash_image())


if __name__ == '__main__':
    unittest.main()
