"""Record and validate the two static ARM browser-video programs."""
import hashlib
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ('phoenix-ffmpeg', 'phoenix-ffprobe')
NOTICES = ('FFmpeg-COPYING.GPLv2', 'FFmpeg-COPYING.LGPLv2.1', 'x264-COPYING', 'musl-COPYRIGHT')
INPUTS = ('browser-video/build.sh', 'browser-video/README.md', 'tools/record-browser-video-build.py')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_static(data):
    if len(data) < 52 or data[:6] != b'\x7fELF\x01\x01':
        raise ValueError('Browser video tool must be a 32-bit little-endian ELF')
    h = struct.unpack_from('<16sHHIIIIIHHHHHH', data)
    if h[2] != 40 or not h[7] & 0x400:
        raise ValueError('Browser video tool must use ARM hard-float ABI')
    for i in range(h[10]):
        kind = struct.unpack_from('<I', data, h[5] + i*h[9])[0]
        if kind in (2, 3):
            raise ValueError('Browser video tool must be statically linked')


def record(out):
    out = Path(out)
    for name in OUTPUTS:
        verify_static((out/name).read_bytes())
    result = {'inputs': {name: digest(ROOT/name) for name in INPUTS},
              'outputs': {name: digest(out/name) for name in OUTPUTS + NOTICES}}
    (out/'browser-video-source-lock.json').write_text(json.dumps(result, indent=2)+'\n')
    return result


if __name__ == '__main__':
    print(json.dumps(record(sys.argv[1]), indent=2))
