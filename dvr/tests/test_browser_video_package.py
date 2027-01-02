"""Both browser commands and their build source survive fresh and signed updates."""
import io
import os
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest

from test_system_payload import load, ROOT, signer
import test_system_payload as payload

system = load('browser_system', ROOT/'tools/package-system.py')
record = load('browser_record', ROOT/'tools/record-browser-video-build.py')


def arm():
    return struct.pack('<16sHHIIIIIHHHHHH', b'\x7fELF\x01\x01'+b'\0'*10,
                       2, 40, 1, 0, 52, 0, 0x5000400, 52, 32, 0, 40, 0, 0)


class BrowserVideoPackageTests(unittest.TestCase):
    def test_receipt_requires_exact_sources_outputs_notices_and_static_arm(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            for name in record.OUTPUTS: (out/name).write_bytes(arm())
            for name in record.NOTICES: (out/name).write_text('Fixture notice')
            record.record(out)
            files = system.browser_video_files(out)
            self.assertEqual(set(files), set(system.BROWSER_VIDEO_FILES))
            with tarfile.open(fileobj=io.BytesIO(files[system.BROWSER_VIDEO_FILES[2]])) as archive:
                self.assertIn('phoenix-browser-video-source/browser-video/build.sh', archive.getnames())
                self.assertIn('phoenix-browser-video-source/FFmpeg-COPYING.GPLv2', archive.getnames())
            (out/record.OUTPUTS[0]).write_bytes(arm()+b'changed')
            with self.assertRaisesRegex(ValueError, 'output differs'):
                system.browser_video_files(out)
        with self.assertRaises(ValueError): record.verify_static(b'not ELF')
        data = bytearray(arm()); struct.pack_into('<H', data, 44, 1)
        data += struct.pack('<IIIIIIII', 3, 0, 0, 0, 0, 0, 0, 0)
        with self.assertRaisesRegex(ValueError, 'statically linked'): record.verify_static(data)

    def test_both_tools_and_source_are_required_and_executable_after_staging(self):
        assets = {'usr/local/sbin/'+name: b'fixture' for name in system.BROWSER_VIDEO_FILES}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); helper = payload.SystemPayloadTests()
            package, _ = helper.fixture(root, assets)
            prepare = load('browser_prepare', ROOT/'source/provision/prepare.py')
            target = root/'candidate'; target.mkdir()
            prepare.copy_system_payload(package, target)
            if os.name != 'nt':
                for name in system.BROWSER_VIDEO_FILES[:2]:
                    self.assertTrue((target/'usr/local/sbin'/name).stat().st_mode & 0o111)
            from test_system_payload import archive
            archive(root/'apps.tar.gz', {'data/native-frontend/version.txt': b'test\n', 'data/native-frontend/frontend.py': b'code'})
            archive(root/'runtime.tar.gz', {'runtime/payload/apps.tar.gz': (root/'apps.tar.gz').read_bytes(),
                    'runtime/MANIFEST.json': (package/'MANIFEST.json').read_bytes(),
                    'runtime/payload/system.tar.gz': (package/'payload/system.tar.gz').read_bytes()})
            signer.build(root/'runtime.tar.gz', None, root/'update.tar.gz')
            manifest, _ = signer.updater.package(root/'update.tar.gz', allow_unsigned=True)
            modes = {name: row['mode'] for name, row in manifest['files'].items()}
            self.assertEqual(modes['rootfs/usr/local/sbin/phoenix-ffmpeg'], 0o755)
            self.assertEqual(modes['rootfs/usr/local/sbin/phoenix-ffprobe'], 0o755)
            self.assertEqual(modes['rootfs/usr/local/sbin/phoenix-browser-video-source.tar.gz'], 0o644)
        for missing in assets:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory); package, _ = payload.SystemPayloadTests().fixture(root, {k: v for k, v in assets.items() if k != missing})
                with self.assertRaisesRegex(ValueError, 'Invalid system'):
                    prepare.copy_system_payload(package, root/'candidate')
