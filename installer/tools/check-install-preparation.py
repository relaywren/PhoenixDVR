"""Rehearse shipped installer imports and system-asset staging in temporary folders.

No device, root privileges, credentials, installation writes or cutover are used.
This checks the assembled payload, including optional theme packs, rather than
substituting a minimal system bundle or the maintained preparation module.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def relative(name):
    path = PurePosixPath(name)
    if not name or not path.parts or ':' in name or '\\' in name or path.is_absolute() or '..' in path.parts:
        raise ValueError('Unsafe installer preparation path')
    return Path(*path.parts)


def check(payload):
    payload = Path(payload)
    manifest = json.loads((payload/'payload.json').read_text())
    for entry in manifest['Files']:
        path = payload/relative(entry['Path'])
        if path.is_symlink() or path.stat().st_size != entry['Bytes'] or sha(path) != entry['Sha256']:
            raise ValueError('Installer preparation payload checksum differs: '+entry['Path'])
    with tempfile.TemporaryDirectory(prefix='phoenix-install-check-') as directory:
        temporary = Path(directory)
        ram = temporary/'ram'; ram.mkdir()
        for line in (payload/'phoenix/stage1.sh').read_text().splitlines():
            args = shlex.split(line)
            if len(args) > 3 and args[:2] == ['$BB', 'cp'] and '$ROOT/var/lib/phoenix/' in args:
                for source in args[2:args.index('$ROOT/var/lib/phoenix/')]:
                    if source.startswith('$USB/phoenix/') and source.endswith('.py'):
                        name = source.removeprefix('$USB/')
                        shutil.copyfile(payload/relative(name), ram/Path(name).name)
        imported = subprocess.run([sys.executable, '-I', '-B', '-c',
                                  'import runpy,sys; runpy.run_path(sys.argv[1], run_name="startup_check")',
                                  str(ram/'stage2.py')], cwd=ram, capture_output=True, text=True)
        if imported.returncode:
            raise ValueError('Shipped RAM installer import failed: '+imported.stderr)
        archive_path = payload/'phoenix/clean-boot-package.tar.gz'
        unpacked = temporary/'package'; unpacked.mkdir()
        with tarfile.open(archive_path, 'r:gz') as archive:
            members = archive.getmembers()
            names = [relative(member.name) for member in members]
            roots = {name.parts[0] for name in names}
            if len(roots) != 1 or len(names) != len(set(names)) or any(not (m.isfile() or m.isdir()) for m in members):
                raise ValueError('Unsafe or duplicate clean-boot package members')
            for member, name in zip(members, names):
                target = unpacked/name
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(member) as source, target.open('wb') as destination:
                        shutil.copyfileobj(source, destination)
        package = unpacked/roots.pop()
        metadata = json.loads((package/'MANIFEST.json').read_text())
        if metadata['id'] != package.name or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', package.name):
            raise ValueError('Clean-boot package root differs from manifest id')
        base = payload/'phoenix/base-rootfs.tar.gz'
        if sha(base) != metadata['rootfs_sha256']:
            raise ValueError('Shared base rootfs checksum differs')
        target = package/'payload/base-rootfs.tar.gz'
        if target.exists():
            if sha(target) != metadata['rootfs_sha256']:
                raise ValueError('Embedded base rootfs checksum differs')
        else:
            target.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(base, target)
        spec = importlib.util.spec_from_file_location('shipped_install_preparation', package/'prepare.py')
        preparation = importlib.util.module_from_spec(spec); spec.loader.exec_module(preparation)
        preparation.verify_package(package)
        staged = temporary/'candidate-rootfs'
        preparation.copy_system_payload(package, staged)
        names = []
        system = package/'payload/system.tar.gz'
        if metadata.get('system_payload_sha256'):
            with tarfile.open(system, 'r:gz') as archive:
                for member in archive:
                    name = relative(member.name)
                    if not member.isfile() or not (staged/name).is_file():
                        raise ValueError('System asset was not staged: '+member.name)
                    if (staged/name).read_bytes() != archive.extractfile(member).read():
                        raise ValueError('Staged system asset differs: '+member.name)
                    names.append(member.name)
        return {'passed': True, 'payload_sha256': sha(payload/'payload.json'),
                'clean_boot_sha256': sha(archive_path), 'system_bundle_sha256': metadata.get('system_payload_sha256'),
                'ram_modules': sorted(path.name for path in ram.glob('*.py')),
                'staged_system_assets': sorted(names),
                'theme_packs': sorted(Path(name).name for name in names if Path(name).name.startswith('phoenix-theme-')),
                'device_operations': False}


def check_installer(installer):
    with tempfile.TemporaryDirectory(prefix='phoenix-final-install-check-') as directory:
        payload = Path(directory)/'usb-payload'
        with zipfile.ZipFile(installer) as archive:
            names = [name for name in archive.namelist() if name.startswith('usb-payload/') and not name.endswith('/')]
            if len(names) != len(set(names)):
                raise ValueError('Duplicate installer payload members')
            for name in names:
                target = Path(directory)/relative(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(name))
        return check(payload)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--payload', type=Path)
    inputs.add_argument('--installer', type=Path)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    result = check(args.payload) if args.payload else check_installer(args.installer)
    text = json.dumps(result, indent=2)+'\n'
    if args.report:
        args.report.write_text(text, encoding='utf-8', newline='\n')
    print(text, end='')
