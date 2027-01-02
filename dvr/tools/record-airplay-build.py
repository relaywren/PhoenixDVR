#!/usr/bin/env python3
"""Record the AirPlay build: source inputs, dependency receipts and the two outputs.

airplay/build.sh writes airplay-source-lock.json beside phoenix-airplay and phoenix-mirror;
tools/package-system.py refuses AirPlay outputs whose lock differs from the current source.
"""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ('phoenix-airplay', 'phoenix-mirror')
EXTRA = ('source/player/nexus-abi.h', 'source/player/audio-routing.h', 'source/player/audio-preference.h',
         'source/player/audio-volume.h', 'source/player/audio-routing-abi.h', 'build/arm-relocations.ld',
         'tools/verify-arm.py', 'tools/record-airplay-build.py')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_files(root=ROOT):
    """Every file the AirPlay build reads: dvr/airplay (minus caches) and shared headers."""
    files = [p.relative_to(root).as_posix() for p in sorted((root/'airplay').rglob('*'))
             if p.is_file() and '__pycache__' not in p.parts and p.suffix not in ('.pyc', '.pyo')]
    return files + [name for name in EXTRA if (root/name).is_file()]


def record(dist, output, root=ROOT):
    dist = Path(dist)
    verified = {row['file']: row for row in json.loads((dist/'verification.json').read_text())}
    if verified.get('phoenix-mirror', {}).get('sha256') != digest(dist/'phoenix-mirror'):
        raise ValueError('phoenix-mirror verification report does not match the build')
    data = {'inputs': {name: digest(root/name) for name in source_files(root)},
            'outputs': {name: digest(dist/name) for name in OUTPUTS}}
    Path(output).write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8', newline='\n')
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--dist', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    record(args.dist, args.output)
    print('AIRPLAY_BUILD_RECORDED', args.output)
