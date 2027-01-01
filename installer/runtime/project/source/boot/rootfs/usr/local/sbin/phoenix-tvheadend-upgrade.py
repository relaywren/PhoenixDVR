#!/usr/bin/env python3
"""Change the Tvheadend package on an installed Phoenix DVR, with a rollback path.

Run on the DVR as root, from /run or the HDD:
  python3 -I -B tvheadend-upgrade.py status
  python3 -I -B tvheadend-upgrade.py install PACKAGE.apk --sha256 HEX \
    --rollback-package PREVIOUS.apk --rollback-sha256 HEX --expected-version VERSION

install also performs a rollback: give it the previous package file (for
example Alpine's own tvheadend-4.3_git20260214-r1.apk) and its SHA-256.
The package must be a local file; nothing is downloaded. The DVR must run
from its HDD root, which keeps installed packages across restarts.
"""
import argparse, gzip, hashlib, json, os, re, shutil, subprocess, sys, tarfile, tempfile, time, urllib.request, uuid
from pathlib import Path

DISK = Path('/mnt/recording-disk')
STORE = DISK/'phoenix-pvr'
CONFIG = STORE/'tvheadend/config'
BACKUPS = STORE/'backups/tvheadend'
INSTALLED_DB = Path('/lib/apk/db/installed')
ROOT_MODE = Path('/run/phoenix-root-mode')
LOCK = Path('/run/phoenix-tvheadend-upgrade.lock')
CORE_LOCK = Path('/run/phoenix-update.lock')
JOURNAL = BACKUPS/'transaction.json'
SBIN = Path('/usr/local/sbin')
BINARY = Path('/usr/bin/tvheadend')
NAME = 'tvheadend'
VERSION_PATTERN = re.compile(r'4\.3_git[0-9]{8}-r[0-9]+')


class Stop(Exception):
    pass


def run(command, check=True, timeout=600):
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            universal_newlines=True, timeout=timeout)
    if check and result.returncode:
        raise Stop('%s failed (%d): %s' % (command[0], result.returncode, result.stdout.strip()[-800:]))
    return result.stdout


def installed_version(db=INSTALLED_DB):
    """Version of the installed package from apk's installed database."""
    name = None
    for line in Path(db).read_text(errors='replace').splitlines():
        if line.startswith('P:'):
            name = line[2:]
        elif line.startswith('V:') and name == NAME:
            return line[2:]
        elif not line:
            name = None
    return None


def package_info(path):
    """Name, version and architecture from an apk v2 package's .PKGINFO."""
    with open(path, 'rb') as stream:
        if stream.read(2) != b'\x1f\x8b':
            raise Stop('Not an apk v2 package (expected gzip segments)')
    # apk v2 packages are concatenated gzip tar segments without end blocks.
    with gzip.open(path, 'rb') as stream, tarfile.open(fileobj=stream, mode='r|') as archive:
        for member in archive:
            if member.name == '.PKGINFO':
                text = archive.extractfile(member).read(65536).decode('utf-8', 'replace')
                fields = {}
                for line in text.splitlines():
                    if ' = ' in line:
                        key, value = line.split(' = ', 1)
                        fields.setdefault(key.strip(), value.strip())
                return {'name': fields.get('pkgname'), 'version': fields.get('pkgver'), 'arch': fields.get('arch')}
            if not member.name.startswith('.'):
                break
    raise Stop('Package has no .PKGINFO')


def version_key(version):
    match = re.fullmatch(r'4\.3_git([0-9]{8})-r([0-9]+)', version or '')
    if not match:
        raise Stop('Unexpected Tvheadend version: %r' % version)
    return int(match.group(1)), int(match.group(2))


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def api(path, timeout=10):
    config = json.loads((STORE/'settings/frontend.json').read_text())
    base = 'http://127.0.0.1:9981'  # never send backend credentials elsewhere
    manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    manager.add_password(None, base, config['username'], config['password'])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPDigestAuthHandler(manager))
    with opener.open(base+'/api/'+path, timeout=timeout) as response:
        data = response.read(4*1024*1024+1)
    if len(data) > 4*1024*1024:
        raise Stop('Backend response exceeds limit')
    return json.loads(data)


def busy_recordings(rows, now):
    """Titles recording now or starting within ten minutes."""
    busy = []
    for row in rows:
        state = str(row.get('sched_status', row.get('state', ''))).lower()
        title = str(row.get('disp_title') or row.get('title') or 'Recording')[:120]
        start = int(row.get('start_real') or row.get('start') or 0)
        if state.startswith('recording') or (state in ('scheduled', 'pending') and now-60 <= start <= now+600):
            busy.append(title)
    return busy


def require_idle():
    rows = []
    for start in range(0, 10000, 200):
        page = api('dvr/entry/grid_upcoming?start=%d&limit=200' % start)
        entries = page.get('entries')
        if not isinstance(entries, list):
            raise Stop('Cannot read the recording list')
        rows.extend(entries)
        if len(entries) < 200:
            break
    else:
        raise Stop('Recording list exceeds limit; cannot establish idle state')
    busy = busy_recordings(rows, time.time())
    if busy:
        raise Stop('A recording is running or starts within ten minutes: ' + ', '.join(busy[:5]))


def wait_running(expected, seconds=120):
    deadline = time.time()+seconds
    last = ''
    while time.time() < deadline:
        try:
            info = api('serverinfo', timeout=5)
            version = str(info.get('sw_version', ''))
            if expected == version:
                return version
            last = 'running version ' + version
        except Exception as error:  # still starting
            last = str(error)
        time.sleep(3)
    raise Stop('Tvheadend did not come back with %s within %d s (%s)' % (expected, seconds, last))


def check_system():
    if os.geteuid() != 0:
        raise Stop('Run as root')
    mode = ROOT_MODE.read_text().strip() if ROOT_MODE.is_file() else ''
    if mode != 'PHOENIX_DISK_ROOT_V1':
        raise Stop('The DVR is not running from its HDD root; a package change would be lost at restart. Update Phoenix first.')
    if (Path('/run/alpine-data-status').read_text().strip() if Path('/run/alpine-data-status').is_file() else '') != 'DATA_MOUNTED_RW':
        raise Stop('Recording disk is not mounted read-write')
    if not CONFIG.is_dir() or CONFIG.is_symlink():
        raise Stop('Tvheadend configuration directory is missing')
    if STORE.is_symlink() or DISK.is_symlink():
        raise Stop('Unexpected recording storage link')


def backup(target, current):
    """Save the configuration and the installed package's files."""
    target.mkdir(parents=True, mode=0o700)
    with tarfile.open(str(target/'config.tar.gz'), 'w:gz') as archive:
        archive.add(str(CONFIG), arcname='config')
    files = []
    for line in run(['apk', 'info', '-L', NAME]).splitlines():
        line = line.strip()
        if line and not line.endswith(':') and ' ' not in line and (Path('/')/line).is_file():
            files.append(line)
    if 'usr/bin/tvheadend' not in files:
        raise Stop('Could not list the installed package files')
    with tarfile.open(str(target/'package-files.tar.gz'), 'w:gz') as archive:
        for name in files:
            archive.add('/'+name, arcname=name, recursive=False)
    receipt = {'utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'previous_version': current,
               'previous_binary_sha256': sha256(BINARY), 'files': len(files),
               'config_sha256': sha256(target/'config.tar.gz'),
               'package_files_sha256': sha256(target/'package-files.tar.gz')}
    (target/'backup.json').write_text(json.dumps(receipt, indent=2)+'\n')
    os.sync()
    return receipt


def stop_tvheadend():
    run(['/bin/sh', str(SBIN/'tvheadend-stop')], timeout=60)


def start_tvheadend():
    run(['/bin/sh', str(SBIN/'tvheadend-start')], timeout=60)


def apk_install(package, target_version, current):
    # The local exact version constrains downgrades too. Never remove first.
    run(['apk', 'add', '--no-network', '--allow-untrusted', NAME+'='+target_version, str(package)])
    if current == target_version:
        # add is a no-op for the installed package checksum, even if an interrupted
        # extraction damaged its files. Supply a private local repository to fix;
        # the known APK is the sole source and no persistent repository is added.
        with tempfile.TemporaryDirectory(prefix='apk-repair-', dir=Path(package).parent) as directory:
            repository = Path(directory)
            architecture = repository/'armv7'
            architecture.mkdir()
            local = architecture/(NAME+'-'+target_version+'.apk')
            shutil.copyfile(package, local)
            if sha256(local) != sha256(package):
                raise Stop('Repair package changed while copying')
            run(['apk', 'index', '--no-network', '--allow-untrusted', '-o',
                 str(architecture/'APKINDEX.tar.gz'), str(local)])
            run(['apk', 'fix', '--no-network', '--allow-untrusted', '--repository',
                 str(repository), '--reinstall', NAME])
    os.sync()


def checked_package(filename, digest):
    package = Path(filename).resolve()
    if not package.is_file():
        raise Stop('Package file not found')
    if not re.fullmatch('[0-9a-f]{64}', digest or '') or sha256(package) != digest:
        raise Stop('Package SHA-256 does not match')
    info = package_info(package)
    if info['name'] != NAME or info['arch'] != 'armv7' or not VERSION_PATTERN.fullmatch(info['version'] or ''):
        raise Stop('Not an armv7 Tvheadend package: %r' % info)
    return package, info


def atomic_receipt(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name+'.new')
    with temporary.open('w', encoding='utf-8', newline='\n') as stream:
        os.chmod(temporary, 0o600)
        json.dump(data, stream, indent=2)
        stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
    temporary.replace(path)
    os.sync()


def binary_version():
    result = run([str(BINARY), '--version']).strip().split()
    if not result:
        raise Stop('Tvheadend binary has no version')
    return result[-1]


def verify_installed(version, expected):
    if installed_version() != version or binary_version() != expected:
        raise Stop('Installed package or executable version differs')


def recover_pending():
    if not JOURNAL.is_file():
        return
    receipt = json.loads(JOURNAL.read_text())
    if receipt.get('phase') not in ('installing', 'awaiting-health'):
        return
    previous, info = checked_package(receipt['previous_package'], receipt['previous_sha256'])
    apk_install(previous, info['version'], installed_version())
    verify_installed(info['version'], receipt['previous_binary_version'])
    receipt['phase'] = 'recovered'
    atomic_receipt(JOURNAL, receipt)


def install(args, boot=False):
    check_system()
    package, info = checked_package(args.package, args.sha256)
    if boot:
        recover_pending()
    elif JOURNAL.is_file() and json.loads(JOURNAL.read_text()).get('phase') == 'installing':
        raise Stop('An interrupted package transaction needs recovery at the next boot')
    current = installed_version()
    if current == info['version'] and not args.reinstall:
        verify_installed(current, args.expected_version)
        print('ALREADY_INSTALLED', current)
        return
    previous, previous_info = checked_package(args.rollback_package, args.rollback_sha256)
    if previous_info['version'] != current:
        raise Stop('Rollback package must match the currently installed version')
    old_binary_version = binary_version()
    if not boot:
        require_idle()
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    target = BACKUPS/('tvheadend-'+stamp+'-'+uuid.uuid4().hex[:8])
    stopped = changed = False
    try:
        # stop can fail after requesting shutdown; restart the service then too.
        stopped = True
        stop_tvheadend()
        receipt = backup(target, current)
        for name, source, digest in (('previous.apk', previous, args.rollback_sha256),
                                     ('target.apk', package, args.sha256)):
            shutil.copyfile(source, target/name)
            if sha256(target/name) != digest:
                raise Stop('Package changed while copying to the private backup')
        receipt.update(phase='installing', previous_package=str(target/'previous.apk'),
                       previous_sha256=args.rollback_sha256, previous_binary_version=old_binary_version,
                       target_version=info['version'], expected_version=args.expected_version)
        atomic_receipt(JOURNAL, receipt)
        changed = True
        apk_install(target/'target.apk', info['version'], current)
        verify_installed(info['version'], args.expected_version)
        if not boot:
            start_tvheadend()
            wait_running(args.expected_version)
        receipt.update(phase='awaiting-health' if boot else 'installed', installed_version=info['version'], package_sha256=args.sha256)
        atomic_receipt(target/'backup.json', receipt)
        atomic_receipt(JOURNAL, receipt)
    except Exception as error:
        if changed:
            stop_tvheadend()
            apk_install(target/'previous.apk', current, installed_version())
            verify_installed(current, old_binary_version)
            receipt.update(phase='reverted', failure=str(error))
            atomic_receipt(JOURNAL, receipt)
        raise Stop('Install failed; previous package retained: '+str(error)) from error
    finally:
        if stopped and not boot:
            start_tvheadend()
    print('TVHEADEND_PACKAGE_INSTALLED', info['version'])


def restore_files(target):
    raise Stop('File-only restore cannot repair the APK database. Install the saved previous.apk with its recorded SHA-256 instead.')


def boot_rollback(data, current):
    """Use a hash-pinned private APK when upgrading an earlier patched package."""
    bundled = SBIN/'phoenix-tvheadend-previous.apk'
    if current == data['version'] or package_info(bundled)['version'] == current:
        return bundled, data['previous_sha256']
    digest = data.get('retained_rollback_sha256', {}).get(current)
    if digest:
        for candidate in sorted(BACKUPS.glob('tvheadend-*/*.apk'), reverse=True):
            if candidate.is_symlink() or not candidate.resolve().is_relative_to(BACKUPS.resolve()):
                continue
            try:
                _, info = checked_package(candidate, digest)
                if info['version'] == current:
                    return candidate, digest
            except (Stop, OSError, ValueError):
                continue
    raise Stop('No verified rollback APK for the installed Tvheadend version; package unchanged')


def boot_install():
    descriptor = SBIN/'phoenix-tvheadend-package.json'
    if not descriptor.is_file():
        return
    if Path('/run/tvh-supervisor.pid').exists() or run(['pidof', NAME], check=False).strip():
        raise Stop('Automatic package installation requires the backend to be stopped; use install for a running DVR')
    data = json.loads(descriptor.read_text())
    recover_pending()
    previous, previous_sha = boot_rollback(data, installed_version())
    # Called before the backend starts: no API or recording check is needed.
    args = argparse.Namespace(package=str(SBIN/'phoenix-tvheadend.apk'), sha256=data['sha256'],
        rollback_package=str(previous), rollback_sha256=previous_sha,
        expected_version=data['runtime_version'], reinstall=False)
    install(args, boot=True)


def boot_verify():
    data = json.loads((SBIN/'phoenix-tvheadend-package.json').read_text())
    try:
        wait_running(data['runtime_version'])
    except Stop:
        receipt = json.loads(JOURNAL.read_text()) if JOURNAL.is_file() else {}
        if receipt.get('phase') == 'awaiting-health':
            stop_tvheadend()
            try:
                recover_pending()
            finally:
                start_tvheadend()
        raise
    if JOURNAL.is_file():
        receipt = json.loads(JOURNAL.read_text())
        if receipt.get('phase') == 'awaiting-health':
            receipt['phase'] = 'installed'
            atomic_receipt(JOURNAL, receipt)


def status(args):
    mode = ROOT_MODE.read_text().strip() if ROOT_MODE.is_file() else 'unknown'
    print('ROOT_MODE', mode)
    print('INSTALLED', installed_version())
    if BINARY.is_file():
        print('BINARY', run([str(BINARY), '--version'], check=False).strip())
    if BACKUPS.is_dir():
        for path in sorted(BACKUPS.iterdir()):
            print('BACKUP', path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command')
    commands.add_parser('status')
    commands.add_parser('boot')
    commands.add_parser('verify-boot')
    add = commands.add_parser('install')
    add.add_argument('package')
    add.add_argument('--sha256', required=True)
    add.add_argument('--reinstall', action='store_true')
    add.add_argument('--rollback-package', required=True)
    add.add_argument('--rollback-sha256', required=True)
    add.add_argument('--expected-version', required=True)
    restore = commands.add_parser('restore-files')
    restore.add_argument('backup')
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    import fcntl
    os.umask(0o077)
    with CORE_LOCK.open('a') as core_lock, LOCK.open('a') as lock:
      try:
        fcntl.flock(core_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == 'status':
            status(args)
        elif args.command == 'boot':
            boot_install()
        elif args.command == 'verify-boot':
            boot_verify()
        elif args.command == 'install':
            install(args)
        else:
            restore_files(args.backup)
        return 0
      except (Stop, OSError, ValueError, subprocess.SubprocessError) as error:
        print('STOP:', error)
        return 1


if __name__ == '__main__':
    sys.exit(main())
