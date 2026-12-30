"""Execute the shutdown mount cleanup with stacked/busy fixture mounts."""
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PlaybackShutdown(unittest.TestCase):
    def run_cleanup(self, layers, busy=False):
        if not shutil.which('sh') or not shutil.which('awk'):
            self.skipTest('POSIX shell and awk required')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); table = root/'mountinfo'; log = root/'unmount.log'
            targets = [str(root/'runtime/media'/name) for name in ('timeshift','index','recordings')]
            table.write_text(''.join('26 23 8:1 /recordings '+p+' rw - xfs /dev/sda1 rw\n'
                                     for p in targets for _ in range(layers)), encoding='utf-8')
            source = (ROOT/'source/boot/rootfs/usr/local/sbin/data-stop').read_text(encoding='utf-8')
            self.assertLess(source.index('nexus-display-stop'), source.index('# Drain legacy'))
            code = source[source.index('# Drain legacy'):source.index('\nsync\n')]
            code = code.replace('/data/nexus-loader-test-v1', str(root/'runtime'))
            code = code.replace('/proc/self/mountinfo', str(table))
            prefix = 'set -eu\nTABLE='+shlex.quote(str(table))+'\nLOG='+shlex.quote(str(log))+'\n'
            prefix += '''umount() {
 printf '%s\\n' "$*" >> "$LOG"
'''
            if busy:prefix += ' return 1\n'
            else:prefix += ''' awk -v p="$1" '$5==p && !done {done=1; next} {print}' "$TABLE" > "$TABLE.new"
 mv "$TABLE.new" "$TABLE"
'''
            prefix += '}\n'
            result = subprocess.run(['sh','-c',prefix+code], capture_output=True, text=True)
            return result, log.read_text().splitlines() if log.exists() else [], table.read_text()

    def test_stale_stacks_are_drained_with_normal_unmounts(self):
        result, calls, remaining = self.run_cleanup(10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 30)
        self.assertEqual(remaining, '')
        self.assertTrue(all('/runtime/media/' in path and not path.startswith('-') for path in calls))

    def test_busy_mount_stops_before_storage_can_be_unmounted(self):
        result, calls, remaining = self.run_cleanup(2, busy=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(calls), 1)
        self.assertTrue(remaining)
        self.assertIn('keeping storage mounted', result.stderr)

    def test_cleanup_is_bounded(self):
        result, calls, remaining = self.run_cleanup(65)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(calls), 64)
        self.assertTrue(remaining)
        self.assertIn('too many playback mounts', result.stderr)


if __name__ == '__main__':
    unittest.main()
