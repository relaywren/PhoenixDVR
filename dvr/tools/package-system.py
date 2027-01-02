"""Assemble the optional, hash-pinned TVHeadend, boot-picture, theme and AirPlay runtime assets."""
import argparse
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[1]


AIRPLAY_FILES = ('phoenix-airplay', 'phoenix-mirror', 'phoenix-airplay-source.tar.gz')
BROWSER_VIDEO_FILES = ('phoenix-ffmpeg', 'phoenix-ffprobe', 'phoenix-browser-video-source.tar.gz')


def browser_video_files(dist):
    spec = importlib.util.spec_from_file_location('browser_video_record', ROOT/'tools/record-browser-video-build.py')
    record = importlib.util.module_from_spec(spec); spec.loader.exec_module(record)
    dist = Path(dist)
    lock = json.loads((dist/'browser-video-source-lock.json').read_text())
    if set(lock['inputs']) != set(record.INPUTS) or set(lock['outputs']) != set(record.OUTPUTS + record.NOTICES):
        raise ValueError('Browser video build receipt is incomplete')
    for name, expected in lock['inputs'].items():
        if record.digest(ROOT/name) != expected:
            raise ValueError('Browser video source differs from build: '+name)
    for name, expected in lock['outputs'].items():
        if record.digest(dist/name) != expected:
            raise ValueError('Browser video output differs from build: '+name)
    files = {name: (dist/name).read_bytes() for name in record.OUTPUTS}
    for content in files.values(): record.verify_static(content)
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode='wb', filename='', mtime=0) as zipped, tarfile.open(fileobj=zipped, mode='w') as archive:
        sources = {name: (ROOT/name).read_bytes() for name in record.INPUTS + ('airplay/build-deps.sh', 'LICENSE')}
        sources.update({name: (dist/name).read_bytes() for name in record.NOTICES})
        for name, content in sorted(sources.items()):
            member = tarfile.TarInfo('phoenix-browser-video-source/'+name)
            member.size = len(content); member.mode = 0o644
            archive.addfile(member, io.BytesIO(content))
    files[BROWSER_VIDEO_FILES[2]] = raw.getvalue()
    return files


def airplay_files(dist):
    """AirPlay outputs from airplay/build.sh, refused unless their lock matches this source.
    The GPL-3 daemon always travels with its complete corresponding source."""
    spec = importlib.util.spec_from_file_location('airplay_record', ROOT/'tools/record-airplay-build.py')
    record = importlib.util.module_from_spec(spec); spec.loader.exec_module(record)
    dist = Path(dist)
    lock = json.loads((dist/'airplay-source-lock.json').read_text())
    if set(lock['inputs']) != set(record.source_files()):
        raise ValueError('AirPlay source files differ from the build')
    for name, expected in lock['inputs'].items():
        if record.digest(ROOT/name) != expected:
            raise ValueError('AirPlay source differs from build: ' + name)
    verified = {row['file']: row for row in json.loads((dist/'verification.json').read_text())}
    for name in record.OUTPUTS:
        if record.digest(dist/name) != lock['outputs'].get(name):
            raise ValueError('AirPlay build receipt mismatch: ' + name)
    if verified.get('phoenix-mirror', {}).get('sha256') != lock['outputs']['phoenix-mirror'] or \
            not verified['phoenix-mirror'].get('release_metadata_verified'):
        raise ValueError('phoenix-mirror ARM verification missing')
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode='wb', filename='', mtime=0) as zipped, \
            tarfile.open(fileobj=zipped, mode='w', format=tarfile.GNU_FORMAT) as archive:
        for name in sorted(list(lock['inputs']) + ['LICENSE']):
            content = (ROOT/name).read_bytes()
            member = tarfile.TarInfo('phoenix-airplay-source/' + name)
            member.size, member.mode, member.mtime = len(content), 0o644, 0
            archive.addfile(member, io.BytesIO(content))
    return {'phoenix-airplay': (dist/'phoenix-airplay').read_bytes(), 'phoenix-mirror': (dist/'phoenix-mirror').read_bytes(),
            'phoenix-airplay-source.tar.gz': raw.getvalue()}


def build(package, previous, splash, output, theme_packs=(), airplay=None, browser_video=None):
    spec = importlib.util.spec_from_file_location('tvh_package', ROOT/'build/tvheadend/tvheadend-upgrade.py')
    helper = importlib.util.module_from_spec(spec); spec.loader.exec_module(helper)
    target = helper.package_info(package)
    old = helper.package_info(previous)
    if target != {'name': 'tvheadend', 'version': '4.3_git20260214-r101', 'arch': 'armv7'}:
        raise ValueError('Unexpected patched TVHeadend package')
    if old != {'name': 'tvheadend', 'version': '4.3_git20260214-r1', 'arch': 'armv7'}:
        raise ValueError('Unexpected previous TVHeadend package')
    if helper.sha256(previous) != '34c13df2f4ca13280eb6e4c7fd87c5699cc39e9a4ac0b266e7781e48c275e495':
        raise ValueError('Previous package differs from the retained Alpine build')
    picture = Path(splash).read_bytes()
    if len(picture) != 720*576*2:
        raise ValueError('Invalid boot picture size')
    data = {'version': target['version'], 'runtime_version': '4.3-20260214~5abbcda4d-phoenix1',
            'sha256': helper.sha256(package), 'previous_sha256': helper.sha256(previous),
            'retained_rollback_sha256': {'4.3_git20260214-r100':
                'bf87f3876bfa920e49c96b2b69e7db7c92c4fe429b4186615b9e2e06600b9253'}}
    files = {'phoenix-tvheadend.apk': Path(package).read_bytes(),
             'phoenix-tvheadend-previous.apk': Path(previous).read_bytes(),
             'phoenix-tvheadend-package.json': (json.dumps(data, sort_keys=True)+'\n').encode(),
             'phoenix-boot-splash.raw': picture}
    for pack in map(Path, theme_packs):
        import re
        if not re.fullmatch(r'phoenix-theme-[a-z0-9][a-z0-9-]{0,31}\.zip', pack.name):
            raise ValueError('Invalid theme pack name')
        theme_spec = importlib.util.spec_from_file_location('package_themes', ROOT/'source/boot/rootfs/usr/local/sbin/phoenix-themes.py')
        themes = importlib.util.module_from_spec(theme_spec); theme_spec.loader.exec_module(themes)
        content = pack.read_bytes()
        theme_id, _, _ = themes.unpack(content)
        if pack.name != 'phoenix-theme-'+theme_id+'.zip' or pack.name in files:
            raise ValueError('Theme pack identity differs')
        files[pack.name] = content
    if airplay is not None:
        files.update(airplay_files(airplay))
    if browser_video is not None:
        files.update(browser_video_files(browser_video))
    output = Path(output)
    if output.exists(): raise ValueError('System bundle already exists')
    with output.open('wb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', filename='', mtime=0) as zipped, tarfile.open(fileobj=zipped, mode='w', format=tarfile.GNU_FORMAT) as archive:
        for name, content in sorted(files.items()):
            member = tarfile.TarInfo('usr/local/sbin/'+name)
            member.size = len(content); member.mode = 0o755 if name in BROWSER_VIDEO_FILES[:2] else 0o644
            archive.addfile(member, io.BytesIO(content))
    result = {'bundle_sha256': hashlib.sha256(output.read_bytes()).hexdigest(), **data}
    if airplay is not None:
        result['airplay_sha256'] = {name: hashlib.sha256(files[name]).hexdigest() for name in AIRPLAY_FILES}
    if browser_video is not None:
        result['browser_video_sha256'] = {name: hashlib.sha256(files[name]).hexdigest() for name in BROWSER_VIDEO_FILES}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('package', 'previous', 'splash', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--theme-pack', type=Path, action='append', default=[])
    parser.add_argument('--airplay', type=Path, help='airplay/build.sh output (with airplay-source-lock.json)')
    parser.add_argument('--browser-video', type=Path, help='browser-video/build.sh output with matching source receipt')
    args = parser.parse_args()
    print(json.dumps(build(args.package, args.previous, args.splash, args.output, args.theme_pack, args.airplay, args.browser_video), indent=2))
