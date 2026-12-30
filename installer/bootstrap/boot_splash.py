"""Phoenix boot splash on the DVR's internal splash partition.

The boot loader shows a picture stored on the splash partition (mmcblk0p3); an
untouched copy of the original picture lives on mmcblk0p4. Each partition starts
with a 256-sector header that describes the picture, followed by raw 720x576
RGB565 pixels. Only the pixel sectors are ever written; the header is checked
before and after, and the original picture is copied back if anything differs.

A picture is replaced only when it is the original one, a known compatible
picture using the same partition layout, or an earlier Phoenix splash.
Anything else is left alone. This step never stops an installation.

Before the first write, both partitions' picture areas (header and pixels) are
copied to every backup folder given, with a manifest of their MD5s. No write
happens unless at least one backup was saved and read back.

On an installed DVR (over SSH, as root):
  python3 -I boot_splash.py status
  python3 -I boot_splash.py restore                       # original picture from p4
  python3 -I boot_splash.py restore --backup DIR          # picture saved before Phoenix
"""
import argparse
import hashlib
import json
import os
import stat
import sys
import time
from pathlib import Path

TARGET = Path('/dev/mmcblk0p3')
ORIGINAL = Path('/dev/mmcblk0p4')
SECTOR = 512
FIRST_SECTOR = 256
WIDTH, HEIGHT, FORMAT_RGB565 = 720, 576, 2
BYTES = WIDTH*HEIGHT*2
OFFSET = FIRST_SECTOR*SECTOR
# MD5 of the pixel data of pictures this step may replace, besides the original.
PHOENIX_PICTURES = ('6bc41e1f0ce74886dc9dc4aa26d4ad53', '6dc923d2fc9024182a45a0c3ab1023ae')
COMPATIBLE_PICTURES = ('2d7e41c0008a3c658ef7da46073ff6c2', '03895a66c2f064756da3c7ca2313db2a',
                      '007b13edf1ca2f85d36f8a554499fa2e', '65ee795d5bd9cfe6a81142a753ff670f')

ALREADY, WRITTEN, RESTORED = 'already', 'written', 'restored'
BAD_IMAGE, BAD_HEADER, UNKNOWN, NOT_RESTORED = 'bad-image', 'bad-header', 'unknown-picture', 'restore-failed'
NO_BACKUP, BAD_BACKUP = 'backup-failed', 'bad-backup'
BACKUP_FORMAT = 'PHOENIX_SPLASH_BACKUP_V1'
SHOWN = (ALREADY, WRITTEN)


def md5(data):
    return hashlib.md5(data).hexdigest()


def read(path, offset, size):
    with open(path, 'rb', buffering=0) as stream:
        stream.seek(offset)
        data = b''
        while len(data) < size:
            chunk = stream.read(size-len(data))
            if not chunk: break
            data += chunk
        return data


def header_valid(header):
    """The loader's picture header: checksum plus the expected picture layout."""
    if len(header) < 128: return False
    u16 = lambda at: int.from_bytes(header[at:at+2], 'little')
    u32 = lambda at: int.from_bytes(header[at:at+4], 'little')
    return (u32(0) == sum(header[4:128]) and u16(66) == WIDTH and u16(68) == HEIGHT and
            u16(70) == FORMAT_RGB565 and u32(56) == FIRST_SECTOR and u32(88) == BYTES)


def size_of(path):
    with open(path, 'rb', buffering=0) as stream:
        return stream.seek(0, os.SEEK_END)


def check_partition(path, block_device):
    mode = os.stat(path).st_mode
    if block_device and not stat.S_ISBLK(mode): return False
    if size_of(path) < OFFSET+BYTES: return False
    return header_valid(read(path, 0, 128))


def forget_cache(path):
    # Read-back must come from flash, not from the page cache.
    try:
        with open(path, 'rb', buffering=0) as stream: os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    except (OSError, AttributeError): pass
    try: Path('/proc/sys/vm/drop_caches').write_text('3\n')
    except OSError: pass


def write_pixels(path, data):
    fd = os.open(path, os.O_WRONLY|getattr(os, 'O_BINARY', 0))
    try:
        if os.lseek(fd, OFFSET, os.SEEK_SET) != OFFSET: raise OSError('Cannot seek to the splash pixels')
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0: raise OSError('Short splash write')
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    getattr(os, 'sync', lambda: None)()
    forget_cache(path)


def write_file(path, data):
    temporary = path.with_name('.'+path.name+'.new')
    fd = os.open(temporary, os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os, 'O_BINARY', 0), 0o600)
    try:
        view = memoryview(data)
        while view: view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(temporary, path)
    if path.read_bytes() != data: raise OSError('Backup read-back differs: '+str(path))


def backup(folders, target=TARGET, original=ORIGINAL):
    """Save both picture areas into a new folder inside each of folders.

    Returns the backup folders that were written and verified. Earlier backups
    are never replaced, so the first one keeps the picture from before Phoenix."""
    areas = {'p3.bin': read(target, 0, OFFSET+BYTES), 'p4.bin': read(original, 0, OFFSET+BYTES)}
    manifest = {'format': BACKUP_FORMAT, 'created_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                'target': str(target), 'original': str(original), 'first_sector': FIRST_SECTOR, 'pixel_bytes': BYTES,
                'files': {name: {'md5': md5(data), 'pixels_md5': md5(data[OFFSET:])} for name, data in areas.items()}}
    saved = []
    stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime())
    for folder in folders:
        try:
            folder = Path(folder); folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            destination = folder/('splash-'+stamp)
            n = 1
            while destination.exists(): n += 1; destination = folder/('splash-'+stamp+'-'+str(n))
            destination.mkdir(mode=0o700)
            for name, data in areas.items(): write_file(destination/name, data)
            write_file(destination/'backup.json', (json.dumps(manifest, indent=2)+'\n').encode('ascii'))
            saved.append(destination)
        except OSError:
            continue
    return saved


def load_backup(folder):
    """Return the pixels of p3 as saved in a backup folder, after checking it."""
    folder = Path(folder)
    manifest = json.loads((folder/'backup.json').read_text())
    if manifest.get('format') != BACKUP_FORMAT or manifest.get('pixel_bytes') != BYTES: raise ValueError('Not a splash backup')
    data = (folder/'p3.bin').read_bytes()
    if len(data) != OFFSET+BYTES or md5(data) != manifest['files']['p3.bin']['md5'] or not header_valid(data[:128]):
        raise ValueError('Splash backup is damaged')
    return data[:OFFSET], data[OFFSET:]


def install(image, target=TARGET, original=ORIGINAL, block_devices=True, backups=()):
    """Show image (bytes) at boot. Returns one of the result names above.

    backups: folders for the automatic backup; when given, at least one must succeed."""
    if not isinstance(image, (bytes, bytearray)) or len(image) != BYTES: return BAD_IMAGE
    if not check_partition(target, block_devices) or not check_partition(original, block_devices): return BAD_HEADER
    wanted = md5(image)
    current = md5(read(target, OFFSET, BYTES))
    if current == wanted: return ALREADY
    stock = read(original, OFFSET, BYTES)
    if current != md5(stock) and current not in COMPATIBLE_PICTURES+PHOENIX_PICTURES: return UNKNOWN
    header = read(target, 0, OFFSET)
    if backups and not backup(backups, target, original): return NO_BACKUP
    try:
        write_pixels(target, bytes(image))
        if md5(read(target, OFFSET, BYTES)) == wanted and read(target, 0, OFFSET) == header: return WRITTEN
    except OSError:
        pass
    result = restore(target, original, header, stock, block_devices)
    return RESTORED if result == ALREADY else result


def restore(target=TARGET, original=ORIGINAL, header=None, stock=None, block_devices=True, backup_folder=None):
    """Copy the original picture back (or the picture saved in backup_folder).

    Returns ALREADY, RESTORED, NOT_RESTORED, BAD_HEADER or BAD_BACKUP."""
    if backup_folder is not None:
        try: saved_header, stock = load_backup(backup_folder)
        except (OSError, ValueError, KeyError): return BAD_BACKUP
        if not check_partition(target, block_devices): return BAD_HEADER
        # The picture header never changes; a backup from another box would not match.
        if read(target, 0, OFFSET) != saved_header: return BAD_BACKUP
    try:
        if stock is None:
            if not check_partition(target, block_devices) or not check_partition(original, block_devices): return BAD_HEADER
            stock = read(original, OFFSET, BYTES)
        if header is None: header = read(target, 0, OFFSET)
        if read(target, OFFSET, BYTES) == stock: return ALREADY
        write_pixels(target, stock)
        if read(target, OFFSET, BYTES) == stock and read(target, 0, OFFSET) == header: return RESTORED
    except OSError:
        pass
    return NOT_RESTORED


MESSAGES = {
    ALREADY: 'The Phoenix start-up picture is already shown',
    WRITTEN: 'Phoenix start-up picture installed and verified',
    RESTORED: 'The start-up picture could not be verified, so the original picture was put back',
    BAD_IMAGE: 'This setup USB has no valid start-up picture; the current picture is kept',
    BAD_HEADER: 'The start-up picture area was not recognised; it was left unchanged',
    UNKNOWN: 'The DVR shows a custom start-up picture; it was left unchanged',
    NOT_RESTORED: 'The start-up picture could not be verified or put back. The DVR still works; run setup again to retry',
    NO_BACKUP: 'The start-up picture could not be backed up, so it was left unchanged',
    BAD_BACKUP: 'That start-up picture backup is damaged or from another DVR; nothing was changed',
}

RESTORE_MESSAGES = dict(MESSAGES, **{
    ALREADY: 'The original start-up picture is already shown',
    RESTORED: 'The original start-up picture was put back and verified',
    BAD_HEADER: 'The start-up picture area was not recognised; nothing was changed',
})


def status(target=TARGET, original=ORIGINAL, block_devices=True):
    if not check_partition(target, block_devices) or not check_partition(original, block_devices):
        return {'picture': 'unrecognised'}
    current = md5(read(target, OFFSET, BYTES))
    if current == md5(read(original, OFFSET, BYTES)): picture = 'original'
    elif current in PHOENIX_PICTURES: picture = 'phoenix'
    elif current in COMPATIBLE_PICTURES: picture = 'compatible'
    else: picture = 'custom'
    return {'picture': picture, 'pixels_md5': current}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Phoenix boot splash')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('status')
    restore_command = commands.add_parser('restore')
    restore_command.add_argument('--backup', type=Path, help='backup folder to restore instead of the original picture')
    commands.add_parser('backups').add_argument('folder', type=Path)
    args = parser.parse_args(argv)
    if args.command == 'status': result = status(TARGET, ORIGINAL)
    elif args.command == 'backups':
        folders = sorted(p for p in args.folder.glob('splash-*') if (p/'backup.json').is_file()) if args.folder.is_dir() else []
        result = {'backups': [str(p) for p in folders]}
    else:
        name = restore(TARGET, ORIGINAL, backup_folder=args.backup)
        result = {'result': name, 'message': RESTORE_MESSAGES[name], 'ok': name in (ALREADY, RESTORED)}
    # Always exit 0: PhoenixSetup reads the result from the JSON line.
    print(json.dumps(result))
    return 0


if __name__ == '__main__': sys.exit(main())
