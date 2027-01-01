"""Assemble the optional, hash-pinned TVHeadend and boot-picture runtime assets."""
import argparse
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[1]


def build(package, previous, splash, output, theme_packs=()):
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
    output = Path(output)
    if output.exists(): raise ValueError('System bundle already exists')
    with output.open('wb') as raw, gzip.GzipFile(fileobj=raw, mode='wb', filename='', mtime=0) as zipped, tarfile.open(fileobj=zipped, mode='w', format=tarfile.GNU_FORMAT) as archive:
        for name, content in sorted(files.items()):
            member = tarfile.TarInfo('usr/local/sbin/'+name)
            member.size = len(content); member.mode = 0o644
            archive.addfile(member, io.BytesIO(content))
    return {'bundle_sha256': hashlib.sha256(output.read_bytes()).hexdigest(), **data}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('package', 'previous', 'splash', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--theme-pack', type=Path, action='append', default=[])
    args = parser.parse_args()
    print(json.dumps(build(args.package, args.previous, args.splash, args.output, args.theme_pack), indent=2))
