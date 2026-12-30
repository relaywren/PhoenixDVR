#!/usr/bin/env python3
"""Build the theme packs: assets/themes/<id>/ -> assets/themes/phoenix-theme-<id>.zip.

A pack holds pictures and fonts, so it is a binary runtime input, kept out of source/
(the public source export accepts no images). On the box it goes in /usr/local/sbin
(installed updaters accept any file there, but no folder), where phoenix-themes.py reads
it in place as a built-in theme. The same .zip can also be uploaded on the web page.
The .zip is reproducible (sorted names, fixed times) and is a build output (git ignores
.zip files); test_themes.py builds it and checks it. Release assembly takes it from here.
"""
from pathlib import Path
import importlib.util
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT/'assets/themes'
TARGET = SOURCE
STAMP = (2026, 12, 30, 0, 0, 0)


def restore_sources(source=SOURCE, runtime=ROOT/'inputs/runtime'):
    """Restore missing folders from companion packs; preserve local author edits."""
    source, runtime = Path(source), Path(runtime)
    spec = importlib.util.spec_from_file_location('theme_pack_validation',
        ROOT/'source/boot/rootfs/usr/local/sbin/phoenix-themes.py')
    themes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(themes)
    for pack in sorted(runtime.glob('phoenix-theme-*.zip')):
        theme_id, files, _ = themes.unpack(pack.read_bytes())
        if pack.name != 'phoenix-theme-'+theme_id+'.zip':
            raise ValueError('Theme pack name does not match its id: '+pack.name)
        folder = source/theme_id
        if folder.exists():
            # A partial author folder must be repaired deliberately, never overwritten.
            missing = [name for name in files if not (folder/name).is_file()]
            if missing:
                raise ValueError('Incomplete theme source folder '+str(folder)+': missing '+', '.join(missing))
            continue
        source.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.theme-import-', dir=source) as tmp:
            stage = Path(tmp)/theme_id
            for name, data in files.items():
                target = stage/name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            stage.rename(folder)
    if not (source/'mythcenter/theme.json').is_file():
        raise ValueError('Missing MythCenter source assets. Run tools/import-runtime.py --archive '
                         '<matching-installer.zip> first; see BUILDING.md.')
    return source


def build(folder, target):
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in folder.rglob('*') if p.is_file()):
            info = zipfile.ZipInfo(path.relative_to(folder).as_posix(), STAMP)
            info.create_system = 0   # Match the original pack metadata on every host.
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())


def main():
    restore_sources()
    for folder in sorted(p for p in SOURCE.iterdir() if p.is_dir()):
        target = TARGET/('phoenix-theme-' + folder.name + '.zip')
        build(folder, target)
        print(target.relative_to(ROOT), target.stat().st_size, 'bytes')
    return 0


if __name__ == '__main__':
    sys.exit(main())
