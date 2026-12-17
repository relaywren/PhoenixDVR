"""Import the unchanged build44 payload for the learning-connection installer."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

PAYLOAD_SHA = 'e2fa7544c5ecce5aab8e81a354d57c17634baa3fbb604f99dc34af0004f076e5'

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
            raise ValueError('The original build44 payload is required')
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
    return {'files': len(files), 'build44_payload_unchanged': True}

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('build/usb-payload'))
    args = parser.parse_args()
    print(json.dumps(import_payload(args.archive, args.output)))
