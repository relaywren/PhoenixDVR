"""Import the reviewed matching payload for the direct-connection installer."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile


def reviewed_payload_sha(pin_file=None):
    pin_file = Path(pin_file) if pin_file is not None else Path(__file__).resolve().parents[1]/'src/LearningRelease.cs'
    matches = re.findall(r'public\s+const\s+string\s+PayloadSha\s*=\s*"([^"]*)"\s*;', pin_file.read_text(encoding='utf-8'))
    if len(matches) != 1 or re.fullmatch('[0-9a-f]{64}', matches[0]) is None:
        raise ValueError('Expected exactly one reviewed payload hash in LearningRelease.cs')
    return matches[0]


PAYLOAD_SHA = reviewed_payload_sha()

def import_payload(archive, output):
    output = Path(output)
    if output.exists():
        raise ValueError('Output already exists; choose a new directory')
    with zipfile.ZipFile(archive) as source:
        matches = [n for n in source.namelist() if n.endswith('usb-payload/payload.json')]
        if len(matches) != 1:
            raise ValueError('Expected exactly one USB payload')
        name = matches[0]
        prefix = name[:-len('payload.json')]
        manifest = source.read(name)
        if hashlib.sha256(manifest).hexdigest() != PAYLOAD_SHA:
            raise ValueError('The reviewed companion payload is required')
        files = {'payload.json': manifest}
        for row in json.loads(manifest)['Files']:
            relative = row['Path']
            if relative.startswith('/') or '\\' in relative or ':' in relative or '..' in relative.split('/'):
                raise ValueError('Unsafe payload path')
            data = source.read(prefix+relative)
            if len(data) != row['Bytes'] or hashlib.sha256(data).hexdigest() != row['Sha256']:
                raise ValueError('Payload checksum differs: '+relative)
            files[relative] = data
    output.mkdir(parents=True)
    for relative, data in files.items():
        target = output/relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return {'files': len(files), 'reviewed_payload_unchanged': True}

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('build/usb-payload'))
    args = parser.parse_args()
    print(json.dumps(import_payload(args.archive, args.output)))
