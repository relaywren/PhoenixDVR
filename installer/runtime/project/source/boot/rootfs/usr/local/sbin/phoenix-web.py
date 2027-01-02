#!/usr/bin/env python3
"""Phoenix web interface on port 80, for phones, tablets and computers at home.

html_frontend.py loads this module into the TV menu process (start_web), so the web pages
share the menu's controller (remote buttons, playback, the pairing code on the TV) and its
Tvheadend login. Tvheadend's own pages stay on port 9981.

Pages: Remote, On now (watch on the TV, record), Guide (a week per channel, search, record
a programme or a series), Recordings (play on the TV, download, delete, upcoming and series
recordings), and Settings (status, tuners, disk, paired devices, apps for watching on the
phone or computer, VLC playlist). "Watch in VLC" links open one channel or recording in VLC.

Security on the home network:
- A phone pairs once with a six-digit code shown on the TV. It then holds a random device
  token in an HttpOnly, SameSite=Strict cookie; only its SHA-256 is stored on the disk.
- The Host header must be an IP address or the box's own name, which defeats DNS rebinding.
- Changes need POST with the X-Phoenix header, which other sites cannot send without a CORS
  preflight that this server never allows.
- VLC cannot keep cookies, so playlist and stream links carry a per-device media key.
  Forgetting the device revokes both.
The file lives in /usr/local/sbin because every Phoenix updater accepts root files there.
"""
import hashlib
import hmac
import html
import http.server
import collections
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

PORT = 80
SETTINGS = Path('/mnt/recording-disk/phoenix-pvr/settings')
DEVICES = SETTINGS/'web-devices.json'
FAVOURITES = SETTINGS/'web-favourites.json'
POSITIONS = SETTINGS/'web-positions.json'
ART_SETTINGS = SETTINGS/'web-artwork.json'
VIDEO_SETTINGS = SETTINGS/'web-video.json'
ART_CACHE = Path('/mnt/recording-disk/phoenix-pvr/cache/artwork')
DISK = Path('/mnt/recording-disk')
FRONTEND = Path('/data/native-frontend')
PAIR_SECONDS = 120        # how long a pairing code stays on the TV
PAIR_TRIES = 5            # wrong codes before the code is dropped
PAIR_GAP = 3.0            # seconds between two pairing requests
MAX_DEVICES = 20
SEEN_SECONDS = 3600       # how often a device's last-used time is written
COOKIE = 'phoenix_web'
MAX_BODY = 4096
CHUNK = 188 * 256
UUID = re.compile(r'^[0-9a-f]{32}$')
KEY = re.compile(r'^([0-9a-f]{12})\.([0-9a-f]{32})$')
IMG = re.compile(r'^/api/img/(\d{1,9})$')
ART_IMG = re.compile(r'^/api/art/img/([0-9a-f]{40})\.(jpg|png)$')
WEB_VIDEO = re.compile(r'^/media/web/(channels|recordings)/([0-9a-f]{32})\.mp4$')
MAX_POSITIONS = 2000
RECORDING_FILE = re.compile(r'^/media/recordings/([0-9a-f]{32})\.ts$')
CHANNEL_FILE = re.compile(r'^/media/channels/([0-9a-f]{32})\.ts$')
THEME_PREVIEW = re.compile(r'^/api/themes/preview/([a-z0-9][a-z0-9-]{0,31})\.png$')
MAX_THEME_UPLOAD = 8 * 1024 * 1024   # same limit as phoenix-themes.py
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f]')
LOCAL_SUFFIXES = ('', '.local', '.lan', '.home', '.localdomain', '.home.arpa')


def installed_version():
    """Read the installed build, independently of saved update transactions."""
    try:
        return (FRONTEND/'version.txt').read_text().strip()
    except OSError:
        return ''


def clean(value, length=120):
    if isinstance(value, dict):
        value = value.get('eng') or next(iter(value.values()), '')
    return CONTROL.sub(' ', str(value or '')).strip()[:length]


def number(value):
    text = clean(value, 12)
    return text[:-2] if text.endswith('.0') else text


class Devices:
    """Paired phones and computers. Tokens are stored only as SHA-256 digests."""

    def __init__(self, path=DEVICES, clock=time.time):
        self.path, self.clock = Path(path), clock
        self.lock = threading.Lock()
        self.data = None

    def _load(self):
        if self.data is None:
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                if not isinstance(data.get('devices'), list) or not re.fullmatch(r'[0-9a-f]{64}', str(data.get('secret', ''))):
                    raise ValueError('bad file')
            except FileNotFoundError:
                data = {'secret': secrets.token_hex(32), 'devices': []}
            except (OSError, ValueError) as exc:
                print('WEB_DEVICES_UNREADABLE', type(exc).__name__, flush=True)
                data = {'secret': secrets.token_hex(32), 'devices': []}
            self.data = data
        return self.data

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + '.new')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            json.dump(self.data, stream, indent=1)
            stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, self.path)

    def media_key(self, device):
        mac = hmac.new(bytes.fromhex(self._load()['secret']), device['id'].encode(), hashlib.sha256).hexdigest()
        return device['id'] + '.' + mac[:32]

    def add(self, name):
        token = secrets.token_hex(32)
        with self.lock:
            data = self._load()
            device = {'id': secrets.token_hex(6), 'name': clean(name, 40) or 'Web browser',
                      'token_sha256': hashlib.sha256(token.encode()).hexdigest(),
                      'created': int(self.clock()), 'seen': int(self.clock())}
            data['devices'] = (data['devices'] + [device])[-MAX_DEVICES:]
            self._save()
        return token, device

    def by_token(self, token):
        if not token or len(token) > 128:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.lock:
            data = self._load()
            for device in data['devices']:
                if hmac.compare_digest(device.get('token_sha256', ''), digest):
                    if self.clock() - device.get('seen', 0) > SEEN_SECONDS:
                        device['seen'] = int(self.clock())
                        try:
                            self._save()
                        except OSError:
                            pass
                    return dict(device)
        return None

    def by_media_key(self, key):
        match = KEY.fullmatch(key or '')
        if not match:
            return None
        with self.lock:
            for device in self._load()['devices']:
                if device['id'] == match.group(1) and hmac.compare_digest(self.media_key(device), key):
                    return dict(device)
        return None

    def listing(self):
        with self.lock:
            return [{'id': d['id'], 'name': d['name'], 'created': d['created'], 'seen': d.get('seen', 0)}
                    for d in self._load()['devices']]

    def forget(self, device_id):
        with self.lock:
            data = self._load()
            kept = [d for d in data['devices'] if d['id'] != device_id]
            if len(kept) == len(data['devices']):
                return False
            data['devices'] = kept
            self._save()
            return True


class Pairing:
    """One code at a time, shown on the TV by the controller."""

    def __init__(self, controller, clock=time.time):
        self.c, self.clock = controller, clock
        self.lock = threading.Lock()
        self.code, self.until, self.tries, self.last = '', 0.0, 0, 0.0

    def start(self):
        with self.lock:
            now = self.clock()
            if now - self.last < PAIR_GAP:
                return 'Wait a moment, then try again.'
            code = '%06d' % secrets.randbelow(1000000)
            if not self.c.show_pairing(code, PAIR_SECONDS):
                return 'The box is in standby. Turn it on with the remote first.'
            self.code, self.until, self.tries, self.last = code, now + PAIR_SECONDS, 0, now
            return ''

    def check(self, code):
        with self.lock:
            if not self.code or self.clock() >= self.until:
                return 'The code has expired. Ask for a new one.'
            if hmac.compare_digest(self.code, re.sub(r'\D', '', str(code))[:6]):
                self._clear()
                return ''
            self.tries += 1
            if self.tries >= PAIR_TRIES:
                self._clear()
                return 'Too many wrong codes. Ask for a new one.'
            return 'That code is not right. Check the TV and try again.'

    def _clear(self):
        self.code, self.until = '', 0.0
        try:
            self.c.show_pairing('', 0)
        except Exception:
            pass


def read_json(path, default):
    """A small settings file, or `default` when it is missing, unreadable or the wrong shape."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        print('WEB_FILE_UNREADABLE', Path(path).name, type(exc).__name__, flush=True)
        return default
    return data if isinstance(data, type(default)) else default


def write_json(path, data):
    """Replace a settings file atomically, readable by root only."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.new')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
        json.dump(data, stream, indent=1)
        stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
    os.replace(temporary, path)


class Favourites:
    """Favourite channels, shared by every paired device in the household."""
    LIMIT = 500

    def __init__(self, path=FAVOURITES):
        self.path, self.lock, self.data = Path(path), threading.Lock(), None

    def _load(self):
        if self.data is None:
            raw = read_json(self.path, {})
            self.data = {c for c in raw.get('channels', []) if isinstance(c, str) and UUID.fullmatch(c)}
        return self.data

    def all(self):
        with self.lock:
            return set(self._load())

    def set(self, uuid, favourite):
        if not isinstance(uuid, str) or not UUID.fullmatch(uuid):
            raise ValueError('Choose a channel')
        if type(favourite) is not bool:
            raise ValueError('Choose favourite or not')
        with self.lock:
            data = self._load()
            if favourite and uuid not in data and len(data) >= self.LIMIT:
                raise ValueError('Too many favourite channels')
            if (uuid in data) == favourite:
                return
            (data.add if favourite else data.discard)(uuid)
            write_json(self.path, {'channels': sorted(data)})


class Positions:
    """How far each recording was watched in a browser, in seconds, on the box for every device.
    Nothing is kept for the first minute or for the last two minutes of a recording."""

    def __init__(self, path=POSITIONS, clock=time.time):
        self.path, self.clock, self.lock, self.data = Path(path), clock, threading.Lock(), None

    def _load(self):
        if self.data is None:
            raw = read_json(self.path, {})
            self.data = {k: v for k, v in raw.get('recordings', {}).items()
                         if UUID.fullmatch(k) and isinstance(v, dict) and type(v.get('position')) is int}
        return self.data

    def all(self):
        with self.lock:
            return {k: v['position'] for k, v in self._load().items()}

    def set(self, uuid, position, duration):
        if not isinstance(uuid, str) or not UUID.fullmatch(uuid):
            raise ValueError('Choose a recording')
        if type(position) not in (int, float) or type(duration) not in (int, float) or position < 0 or duration < 0:
            raise ValueError('Bad position')
        position, duration = int(position), int(duration)
        with self.lock:
            data = self._load()
            before = data.get(uuid, {}).get('position')
            if position < 60 or (duration and position > duration - 120):
                if before is None:
                    return
                data.pop(uuid)
            else:
                data[uuid] = {'position': position, 'duration': duration, 'at': int(self.clock())}
                for old in sorted(data, key=lambda k: data[k].get('at', 0))[:max(0, len(data) - MAX_POSITIONS)]:
                    del data[old]
            write_json(self.path, {'recordings': data})

    def forget(self, uuid):
        with self.lock:
            if self._load().pop(uuid, None) is not None:
                write_json(self.path, {'recordings': self.data})


TMDB_API = 'https://api.themoviedb.org/3/'
TMDB_IMAGES = 'https://image.tmdb.org/t/p/'
TMDB_NOTICE = 'This product uses the TMDB API but is not endorsed or certified by TMDB.'
ART_MISS_SECONDS = 7 * 86400
ART_HIT_SECONDS = 60 * 86400
ART_ENTRIES = 3000
ART_MAX_IMAGE = 2 << 20
TMDB_PATH = re.compile(r'^/[A-Za-z0-9_-]{1,64}\.(jpg|png)$')


def art_title(title):
    """A guide title as TMDB knows it: without "New:", "(R)", a trailing year or "HD"."""
    text = clean(title, 100)
    text = re.sub(r'^(new|premiere|season premiere|final|return|movie)\s*[:\-]\s*', '', text, flags=re.I)
    text = re.sub(r'\s*\((?:r|rpt|repeat|new|hd|final|\d{4})\)\s*$', '', text, flags=re.I)
    return re.sub(r'\s+', ' ', text).strip()


ART_MATCHING = 2   # raise when the matching rules change: older cached answers are dropped


def art_key(title):
    """A title reduced for comparison: case, punctuation, "&" and a leading "The"."""
    text = clean(title, 100).casefold().replace('&', ' and ')
    text = re.sub(r"[^\w\s]", ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text[4:] if text.startswith('the ') else text


class Artwork:
    """Posters and show details from TMDB, with the household's own key. Only programme titles are
    sent; answers and pictures are cached on the recording disk and served from this box, so the
    browser never contacts TMDB itself."""

    def __init__(self, settings=ART_SETTINGS, cache=ART_CACHE, opener=None, clock=time.time):
        self.settings, self.cache, self.clock = Path(settings), Path(cache), clock
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.lock, self.request_lock = threading.Lock(), threading.Lock()
        self.index, self.backoff = None, 0.0

    # --- key ---
    def key(self):
        key = read_json(self.settings, {}).get('key', '')
        return key if isinstance(key, str) else ''

    def view(self):
        return {'configured': bool(self.key()), 'notice': TMDB_NOTICE}

    def set_key(self, key):
        key = str(key or '').strip()
        if not re.fullmatch(r'[A-Za-z0-9._-]{16,400}', key):
            raise ValueError('Paste the API key or the API read access token from your TMDB account')
        try:
            self._get('configuration', key=key)
        except urllib.error.HTTPError as exc:
            raise ValueError('TMDB did not accept that key' if exc.code in (401, 403) else 'TMDB did not answer. Try again later') from None
        except (OSError, ValueError):
            raise ValueError('TMDB did not answer. Check that the box can reach the internet') from None
        write_json(self.settings, {'key': key})
        self.backoff = 0.0

    def forget(self):
        self.settings.unlink(missing_ok=True)

    # --- TMDB ---
    def _get(self, path, key=None, **params):
        key = key or self.key()
        headers = {'Accept': 'application/json'}
        if key.startswith('eyJ'):
            headers['Authorization'] = 'Bearer ' + key
        else:
            params['api_key'] = key
        request = urllib.request.Request(TMDB_API + path + '?' + urllib.parse.urlencode(params), headers=headers)
        with self.opener.open(request, timeout=8) as response:
            data = json.loads(response.read(1 << 20))
        if not isinstance(data, dict):
            raise ValueError('answer')
        return data

    def _load(self):
        if self.index is None:
            raw = read_json(self.cache/'index.json', {})
            current = raw.get('matching') == ART_MATCHING
            self.index = {'matching': ART_MATCHING,
                          'titles': raw.get('titles', {}) if current and isinstance(raw.get('titles'), dict) else {},
                          'images': raw.get('images', {}) if isinstance(raw.get('images'), dict) else {}}
        return self.index

    def _save(self):
        titles = self.index['titles']
        for old in sorted(titles, key=lambda k: titles[k].get('at', 0))[:max(0, len(titles) - ART_ENTRIES)]:
            del titles[old]
        wanted = {p for e in titles.values() for p in ((e.get('art') or {}).get('poster'), (e.get('art') or {}).get('backdrop')) if p}
        self.index['images'] = {k: v for k, v in self.index['images'].items() if '/api/art/img/' + k + '.' + v.rsplit('.', 1)[-1] in wanted}
        write_json(self.cache/'index.json', self.index)

    def _image(self, size, path):
        if not isinstance(path, str) or not TMDB_PATH.fullmatch(path):
            return ''
        name = hashlib.sha1((size + path).encode()).hexdigest()
        self.index['images'][name] = size + path
        return '/api/art/img/' + name + '.' + path.rsplit('.', 1)[-1]

    def lookup(self, title, kind=''):
        """{title, year, score, overview, link, poster, backdrop} or None."""
        if kind in ('news', 'sport') or not self.key():
            return None
        name = art_title(title)
        if len(name) < 2:
            return None
        group = 'movie' if kind == 'movie' else 'tv' if kind in ('series', 'kids') else 'multi'
        cache_key = group + '|' + name.casefold()
        now = self.clock()
        with self.lock:
            hit = self._load()['titles'].get(cache_key)
        if hit and now - hit.get('at', 0) < (ART_HIT_SECONDS if hit.get('art') else ART_MISS_SECONDS):
            return hit.get('art')
        if now < self.backoff:
            return hit.get('art') if hit else None
        # Only a title that matches exactly (after art_key) is taken: no details is better
        # than another show's. A series is looked for among TV shows only and a film among
        # films only; the rest may be either. Of several exact matches the best known wins.
        want = art_key(name)
        allowed = {'movie': ('movie',), 'tv': ('tv',)}.get(group, ('movie', 'tv'))

        def matches(results, media):
            out = []
            for r in results if isinstance(results, list) else ():
                if not isinstance(r, dict) or (r.get('media_type') or media) not in allowed:
                    continue
                names = (r.get('title'), r.get('name'), r.get('original_title'), r.get('original_name'))
                if want and any(art_key(n) == want for n in names if n) and (r.get('poster_path') or r.get('backdrop_path')):
                    out.append(r)
            return out
        with self.request_lock:
            try:
                found = matches(self._get('search/' + group, query=name, include_adult='false').get('results'),
                                group if group != 'multi' else '')
                if not found and group == 'multi':
                    for media in ('tv', 'movie'):
                        found = found or matches(self._get('search/' + media, query=name, include_adult='false')
                                                 .get('results'), media)
            except urllib.error.HTTPError as exc:
                self.backoff = now + (3600 if exc.code in (401, 403) else 60)
                return hit.get('art') if hit else None
            except (OSError, ValueError):
                self.backoff = now + 60
                return hit.get('art') if hit else None

        def standing(r):
            try:
                return (float(r.get('vote_count') or 0), float(r.get('popularity') or 0))
            except (TypeError, ValueError):
                return (0.0, 0.0)
        best = max(found, key=standing) if found else None
        with self.lock:
            self._load()
            art = None
            if best:
                media = best.get('media_type') or ('movie' if group == 'movie' or best.get('title') else 'tv')
                date = str(best.get('release_date') or best.get('first_air_date') or '')
                votes = best.get('vote_count') or 0
                art = {'title': clean(best.get('title') or best.get('name'), 100), 'year': date[:4] if date[:4].isdigit() else '',
                       'score': round(float(best.get('vote_average') or 0), 1) if votes >= 5 else None,
                       'overview': clean(best.get('overview'), 800),
                       'link': 'https://www.themoviedb.org/%s/%d' % (media, int(best.get('id') or 0)),
                       'poster': self._image('w342', best.get('poster_path')),
                       'backdrop': self._image('w780', best.get('backdrop_path'))}
            self.index['titles'][cache_key] = {'at': int(now), 'art': art}
            try:
                self._save()
            except OSError as exc:
                print('WEB_ART_CACHE_ERROR', type(exc).__name__, flush=True)
        return art

    def image(self, name, extension):
        """(bytes, type) of a cached TMDB picture, loaded on first use."""
        path = self.cache/(name + '.' + extension)
        kind = 'image/png' if extension == 'png' else 'image/jpeg'
        try:
            return path.read_bytes(), kind
        except FileNotFoundError:
            pass
        with self.lock:
            source = self._load()['images'].get(name)
        if not source:
            raise ValueError('Unknown picture')
        with self.opener.open(urllib.request.Request(TMDB_IMAGES + source), timeout=10) as response:
            data = response.read(ART_MAX_IMAGE + 1)
        if len(data) > ART_MAX_IMAGE or not (data[:3] == b'\xff\xd8\xff' or data[:8] == b'\x89PNG\r\n\x1a\n'):
            raise ValueError('Not a picture')
        self.cache.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.new')
        temporary.write_bytes(data)
        os.replace(temporary, path)
        return data, kind


class VideoRefused(Exception):
    """Why a channel or recording cannot play in a browser, in words for the person."""


WEB_STREAMS = 2          # browsers watching at once
PROBE_BYTES = 1536 * 1024
IDR_SEARCH_BYTES = 6 * 1024 * 1024   # how far to look for a clean H.264 starting picture
CONVERT_HEIGHT = 288     # converted SD at medium quality: one field of the picture
# Converted SD quality: lines, one field or the whole deinterlaced picture, x264 quality,
# sound bit rate and encoder threads. Medium is what the first box runs settled on.
QUALITIES = {
    'low': {'name': 'Low: 216 lines (about 30% of the processor)', 'height': 216, 'field': True, 'crf': '28', 'audio': '64k', 'threads': '1'},
    'medium': {'name': 'Medium: 288 lines, recommended (about 35 to 40%)', 'height': CONVERT_HEIGHT, 'field': True, 'crf': '26', 'audio': '96k', 'threads': '2'},
    'high': {'name': 'High: 432 lines, deinterlaced (about 85%)', 'height': 432, 'field': False, 'crf': '23', 'audio': '128k', 'threads': '2'},
}
BUSY_CPU = 60            # % of the processor in use before a conversion counts as competing
SOON_SECONDS = 15 * 60   # a recording starting this soon counts as activity
CPU_STAT = Path('/proc/stat')
CPU_HISTORY = Path('/run/phoenix-web-cpu.json')   # memory-backed: survives a menu restart, not a reboot
CPU_INTERVAL = 30
CPU_SAMPLES = 24 * 3600 // CPU_INTERVAL
CONVERT_PACE = '1.25'    # converted recordings read at this multiple of playing speed
CONVERT_BURST = '8'      # seconds read at full speed after each start or seek
TS_PACKET = 188
H264_NAL = re.compile(rb'\x00\x00\x01(.)', re.S)


def h264_clean_start(data):
    """Byte offset of the first TS packet that starts an H.264 IDR picture, or None.

    Broadcast H.264 often starts each group of pictures with an ordinary I picture whose
    neighbours refer to pictures before it. FFmpeg copies from the first such picture, and
    Chrome's decoder stops on the first picture it cannot complete (checked on the PC with
    box recordings: the same stream plays when it starts at an IDR picture). Some channels
    send no IDR pictures at all; those are copied from the start and usually play."""
    pmt = video = start = None
    pes = b''
    for i in range(0, len(data) - TS_PACKET + 1, TS_PACKET):
        q = data[i:i + TS_PACKET]
        if q[0] != 0x47:
            continue
        pid, pusi, afc = ((q[1] & 31) << 8) | q[2], q[1] & 0x40, (q[3] >> 4) & 3
        o = 4 + (1 + q[4] if afc & 2 else 0)
        if not afc & 1 or o >= TS_PACKET:
            continue
        payload = q[o:]
        try:
            if pid == 0 and pusi and pmt is None:
                t = payload[1 + payload[0]:]
                pmt = ((t[10] & 31) << 8) | t[11]
            elif pid == pmt and pusi and video is None:
                t = payload[1 + payload[0]:]
                end = 3 + (((t[1] & 15) << 8) | t[2]) - 4
                j = 12 + (((t[10] & 15) << 8) | t[11])
                while j + 5 <= end:
                    if t[j] == 0x1b:
                        video = ((t[j + 1] & 31) << 8) | t[j + 2]
                        break
                    j += 5 + (((t[j + 3] & 15) << 8) | t[j + 4])
            elif pid == video and video is not None:
                if pusi:
                    if start is not None and any(m.group(1)[0] & 31 == 5 for m in H264_NAL.finditer(pes)):
                        return start
                    start, pes = i, payload
                elif start is not None and len(pes) < 65536:
                    pes += payload
        except IndexError:
            continue
    return None


def stream_tables(data, before):
    """The first PAT and PMT packets before an offset, so FFmpeg knows the streams at once."""
    tables, pmt = b'', None
    for i in range(0, before - TS_PACKET + 1, TS_PACKET):
        q = data[i:i + TS_PACKET]
        pid = ((q[1] & 31) << 8) | q[2]
        if pid == 0 and pmt is None and q[1] & 0x40:
            o = 4 + (1 + q[4] if (q[3] >> 4) & 2 else 0)
            t = q[o + 1 + q[o]:]
            pmt = ((t[10] & 31) << 8) | t[11]
            tables += q
        elif pmt is not None and pid == pmt and q[1] & 0x40:
            return tables + q
    return b''


class BrowserVideo:
    """Repackages a channel or recording as fragmented MP4 for a <video> element.

    H.264 video is copied as it is; only the sound is converted, to AAC. MPEG-2 video needs
    real conversion in software, which is allowed only for standard definition, one stream at a
    time and only when switched on in Settings. Interlaced HD plays in Chrome once the copy
    starts at an IDR picture (h264_clean_start); if a browser still refuses, the page shows
    its error and FFmpeg's, and offers VLC."""
    MODES = {'off': 'Off: use VLC or an app', 'direct': 'H.264 channels only (no video conversion)',
             'convert': 'H.264 channels, and convert standard-definition MPEG-2 channels'}

    def __init__(self, settings=VIDEO_SETTINGS, which=shutil.which, run=subprocess.run, popen=subprocess.Popen):
        self.settings, self.which, self.run, self.popen = Path(settings), which, run, popen
        self.lock = threading.Lock()
        self.active = {}        # device id -> (process, converting)
        self.last = {}          # device id -> last refusal, for the page
        self.errors = {}        # device id -> FFmpeg's last error line
        self.pacing = None      # FFmpeg's reading-speed options, checked once
        self.methods = {}       # device id -> (copy or convert, what else the box was doing)

    def mode(self):
        mode = read_json(self.settings, {}).get('mode', 'direct')
        return mode if mode in self.MODES else 'direct'

    def quality(self):
        quality = read_json(self.settings, {}).get('quality', 'medium')
        return quality if quality in QUALITIES else 'medium'

    def set_mode(self, mode, quality=None):
        if mode not in self.MODES or (quality is not None and quality not in QUALITIES):
            raise ValueError('Choose a listed option')
        write_json(self.settings, {'mode': mode, 'quality': quality or self.quality()})

    def tools(self):
        installed = self.which('ffmpeg'), self.which('ffprobe')
        if all(installed):
            return installed
        bundled = tuple(Path(__file__).with_name('phoenix-'+name) for name in ('ffmpeg', 'ffprobe'))
        if all(path.is_file() and os.access(path, os.X_OK) for path in bundled):
            return tuple(str(path) for path in bundled)
        return installed

    def view(self):
        ffmpeg, ffprobe = self.tools()
        with self.lock:
            watching = len(self.active)
        return {'mode': self.mode(), 'modes': [{'id': k, 'name': v} for k, v in self.MODES.items()],
                'quality': self.quality(), 'qualities': [{'id': k, 'name': q['name']} for k, q in QUALITIES.items()],
                'available': bool(ffmpeg and ffprobe), 'watching': watching,
                'message': '' if ffmpeg and ffprobe else 'FFmpeg is not installed on this box, so only VLC and apps can play video.'}

    def probe(self, data):
        """{video, interlaced, height, audio} of the start of a transport stream."""
        _, ffprobe = self.tools()
        try:
            result = self.run([ffprobe, '-v', 'error', '-f', 'mpegts', '-i', 'pipe:0', '-show_streams', '-of', 'json'],
                              input=data, capture_output=True, timeout=15)
            streams = json.loads(result.stdout or b'{}').get('streams') or []
        except (OSError, subprocess.SubprocessError, ValueError):
            raise VideoRefused('The box could not read this stream yet. Try again in a moment.') from None
        video = next((s for s in streams if s.get('codec_type') == 'video'), None)
        audio = next((s for s in streams if s.get('codec_type') == 'audio'), None)
        if video is None:
            raise VideoRefused('There is no picture in this stream (it may be a radio station).')
        order = str(video.get('field_order') or '')
        return {'video': str(video.get('codec_name') or ''), 'height': int(video.get('height') or 0),
                'interlaced': order not in ('', 'progressive'), 'unknown_order': not order,
                'audio': str(audio.get('codec_name') or '') if audio else ''}

    def plan(self, info):
        """'copy' or 'convert', or VideoRefused."""
        mode = self.mode()
        if mode == 'off':
            raise VideoRefused('Watching in the browser is off. Turn it on in Settings, or use Watch in VLC.')
        if info['video'] == 'h264':
            return 'copy'
        if mode == 'convert' and info['height'] and info['height'] <= 576:
            return 'convert'
        name = 'MPEG-2' if info['video'] == 'mpeg2video' else info['video'].upper() or 'This'
        if mode == 'convert':
            raise VideoRefused(name + ' video in high definition is too much for the box to convert. Use Watch in VLC.')
        raise VideoRefused(name + ' video does not play in browsers. Use Watch in VLC, or turn on conversion of '
                           'standard-definition channels in Settings.')

    def pace_options(self):
        """Input options that hold a converted recording to a little over playing speed.

        A recording arrives as fast as Tvheadend can read the disk, so without them FFmpeg
        converts flat out until the browser's buffer is full. The burst gives each start or
        seek a few seconds at full speed. An FFmpeg without the options (before 5.0, or
        before 6.1 for the burst) gets what it has, or runs unpaced as before."""
        if self.pacing is None:
            ffmpeg, _ = self.tools()
            try:
                result = self.run([ffmpeg, '-hide_banner', '-h', 'long'], capture_output=True, timeout=15)
                text = (result.stdout or b'') + (result.stderr or b'')
            except (OSError, subprocess.SubprocessError, ValueError, TypeError):
                text = b''
            options = []
            if b'-readrate ' in text:
                options = ['-readrate', CONVERT_PACE]
                if b'-readrate_initial_burst' in text:
                    options += ['-readrate_initial_burst', CONVERT_BURST]
            self.pacing = options
        return list(self.pacing)

    def command(self, method, info, paced=False):
        ffmpeg, _ = self.tools()
        cmd = [ffmpeg, '-hide_banner', '-nostdin', '-loglevel', 'error', '-fflags', '+genpts+discardcorrupt']
        if paced and method == 'convert':
            cmd += self.pace_options()
        cmd += ['-f', 'mpegts', '-i', 'pipe:0', '-map', '0:v:0', '-map', '0:a:0?', '-sn', '-dn']
        if method == 'copy':
            cmd += ['-c:v', 'copy']
        else:
            q = QUALITIES[self.quality()]
            height = q['height']
            # Low and medium keep one of an interlaced picture's two fields, which halves the
            # lines without deinterlacing work (measured: about half the video time of yadif
            # at 432 lines). The field filter doubles the display shape, hence half the height.
            if info['interlaced'] or info['unknown_order']:
                if q['field']:
                    vf = 'field=top,scale=trunc(%d*dar/2)*2:%d:flags=bilinear,setsar=1' % (height // 2, height)
                else:
                    vf = 'yadif=0:-1:0,scale=trunc(%d*dar/2)*2:%d:flags=bilinear,setsar=1' % (height, height)
            else:
                vf = 'scale=trunc(%d*dar/2)*2:%d:flags=bilinear,setsar=1' % (height, height)
            cmd += ['-vf', vf,
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency', '-crf', q['crf'],
                    '-maxrate', '2500k', '-bufsize', '5000k', '-g', '50', '-threads', q['threads'], '-pix_fmt', 'yuv420p']
        cmd += ['-c:a', 'aac', '-b:a', QUALITIES[self.quality()]['audio'] if method == 'convert' else '128k', '-ac', '2',
                '-f', 'mp4', '-movflags', 'frag_keyframe+empty_moov+default_base_moof', 'pipe:1']
        return cmd

    def start(self, device_id, method, info, paced=False, activity=()):
        with self.lock:
            old = self.active.pop(device_id, None)
            if old:
                self._stop(old[0])     # a seek or another programme replaces this browser's stream
            for other in [d for d, (p, _) in self.active.items() if p.poll() is not None]:
                del self.active[other]  # finished on its own
            if len(self.active) >= WEB_STREAMS:
                raise VideoRefused('Two browsers are already watching. Close one first.')
            if method == 'convert' and any(converting for _, converting in self.active.values()):
                raise VideoRefused('Another browser is already watching a converted channel, which is all the box '
                                   'can do at once. Use Watch in VLC.')
            nice = self.which('nice')   # below recordings, the menu and the player
            process = self.popen(([nice, '-n', '10'] if nice else []) + self.command(method, info, paced),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.active[device_id] = (process, method == 'convert')
            self.methods[device_id] = (method, list(activity) if method == 'convert' else [])
            self.last.pop(device_id, None)
        threading.Thread(target=self._errors, args=(device_id, process), daemon=True).start()
        return process

    def _errors(self, device_id, process):
        """Keep FFmpeg's last error line, so the page can show why a picture stopped."""
        line = b''
        try:
            for raw in process.stderr:
                if raw.strip():
                    line = raw.strip()
        except (OSError, ValueError, AttributeError):
            pass
        if line:
            with self.lock:
                self.errors[device_id] = line.decode('utf-8', 'replace')[-200:]

    @staticmethod
    def _stop(process):
        # Kill first: closing a pipe another thread is blocked on waits for that thread,
        # which is how stopped browsers left FFmpeg processes running on the box.
        try:
            process.kill()
        except (OSError, AttributeError):
            pass
        for stream in (process.stdin, process.stdout):
            try:
                stream.close()
            except (OSError, ValueError, AttributeError):
                pass
        try:
            process.wait(5)
        except (OSError, subprocess.SubprocessError):
            pass

    def finish(self, device_id, process):
        with self.lock:
            if self.active.get(device_id, (None,))[0] is process:
                del self.active[device_id]
        self._stop(process)

    def refuse(self, device_id, message):
        with self.lock:
            self.last[device_id] = message

    def status(self, device_id):
        with self.lock:
            method, activity = self.methods.get(device_id, ('', []))
            return {'message': self.last.get(device_id, ''), 'watching': device_id in self.active,
                    'ffmpeg': self.errors.get(device_id, ''), 'method': method, 'activity': activity,
                    'quality': self.quality()}

    def others(self, device_id):
        """How many other browsers are watching."""
        with self.lock:
            return sum(1 for d, (p, _) in self.active.items() if d != device_id and p.poll() is None)

    def note(self, device_id, text):
        """What the page's player reports (the browser's own media error), for the box log."""
        print('WEB_VIDEO_ERROR', device_id[:8], clean(text, 200), flush=True)


class CpuMonitor:
    """The box's processor use: now, and one reading every 30 seconds for the last 24 hours.

    Readings stay in memory and are copied every five minutes to /run, which is memory too,
    so the disk is never written and a menu restart keeps the graph. Time spent by low-priority
    work (nice), which is what the browser video conversion runs as, is kept separately."""

    def __init__(self, stat=CPU_STAT, history=CPU_HISTORY, clock=time.time, interval=CPU_INTERVAL):
        self.stat, self.history = Path(stat), Path(history) if history else None
        self.clock, self.interval = clock, interval
        self.lock = threading.Lock()
        self.samples = collections.deque(maxlen=CPU_SAMPLES)
        self.sampled = self.read()      # counters at the last 30-second reading
        self.asked = self.sampled       # counters at the last request for the current use
        self.thread = None
        saved = read_json(self.history, {}).get('samples') if self.history else None
        if isinstance(saved, list):
            now = self.clock()
            self.samples.extend(s for s in saved if isinstance(s, list) and len(s) == 3 and now - 86400 <= s[0] <= now)

    def read(self):
        """(total, idle, nice) jiffies of all cores, or None off Linux."""
        try:
            first = self.stat.read_text().split('\n', 1)[0].split()
            values = [int(v) for v in first[1:9]]
        except (OSError, ValueError, IndexError):
            return None
        if first[0] != 'cpu' or len(values) < 5:
            return None
        return sum(values), values[3] + values[4], values[1]

    @staticmethod
    def share(before, after):
        """(busy %, of which low priority %) between two readings."""
        if not before or not after or after[0] <= before[0]:
            return None
        total = after[0] - before[0]
        busy = total - (after[1] - before[1])
        return round(100 * busy / total), round(100 * (after[2] - before[2]) / total)

    def start(self):
        if self.sampled is None or self.thread:
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        count = 0
        while True:
            time.sleep(self.interval)
            self.sample()
            count += 1
            if count % 10 == 0:
                self.save()

    def sample(self):
        now = self.read()
        with self.lock:
            use = self.share(self.sampled, now)
            self.sampled = now
            if use:
                self.samples.append([int(self.clock()), use[0], use[1]])
        return use

    def save(self):
        if not self.history:
            return
        with self.lock:
            data = {'samples': list(self.samples)}
        try:
            write_json(self.history, data)
        except OSError:
            pass

    def latest(self):
        """Busy % from the last reading, for deciding whether a conversion would compete."""
        with self.lock:
            return self.samples[-1][1] if self.samples else None

    def view(self, history=False):
        now = self.read()
        with self.lock:
            use = self.share(self.asked, now)
            if use is None and self.samples:
                use = tuple(self.samples[-1][1:])
            self.asked = now
            out = {'available': now is not None, 'busy': use[0] if use else None,
                   'nice': use[1] if use else None, 'interval': self.interval, 'now': int(self.clock())}
            if history:
                out['history'] = list(self.samples)
        return out


def local_names():
    name = socket.gethostname().lower()
    return {name + suffix for suffix in LOCAL_SUFFIXES}


def host_allowed(host, names):
    """IP addresses and the box's own name only; anything else may be DNS rebinding."""
    host = (host or '').strip().lower()
    if host.startswith('['):
        address = host[1:].split(']', 1)[0]
    else:
        address = host.rsplit(':', 1)[0] if host.count(':') == 1 else host
    if not address:
        return False
    try:
        ipaddress.ip_address(address)
        return True
    except ValueError:
        return address in names


def programme_kind(e):
    from guide import programme_kind as kind   # the menu process has guide.py on its path
    return kind(e)


def event_json(e, channels):
    try:
        start, stop, eid = int(e['start']), int(e['stop']), int(e['eventId'])
    except (KeyError, TypeError, ValueError):
        return None
    channel = channels.get(e.get('channelUuid'), {})
    subtitle = clean(e.get('subtitle'), 100)
    title = clean(e.get('title'), 100) or 'Untitled'
    return {'id': eid, 'channel': e.get('channelUuid', ''), 'channel_name': channel.get('name', clean(e.get('channelName'), 40)),
            'number': channel.get('number', ''), 'start': start, 'stop': stop, 'title': title,
            'subtitle': subtitle if subtitle != title else '', 'episode': clean(e.get('episodeOnscreen'), 24),
            'desc': clean(e.get('summary') or e.get('description'), 600),
            'rec': bool(e.get('dvrUuid')) and str(e.get('dvrState', '')) not in ('', 'missed'),
            'series': bool(e.get('serieslinkUri')), 'kind': programme_kind(e)}


def recording_json(r):
    try:
        start, stop = int(r.get('start_real') or r['start']), int(r.get('stop_real') or r['stop'])
    except (KeyError, TypeError, ValueError):
        start = stop = 0
    title = clean(r.get('disp_title') or r.get('title'), 100) or 'Unknown show'
    subtitle = clean(r.get('disp_subtitle') or r.get('subtitle'), 100)
    episode = clean(r.get('episode_disp') or r.get('episode'), 24)
    kind = programme_kind({'genre': r.get('genre'), 'title': title, 'subtitle': subtitle, 'episodeOnscreen': episode,
                           'start': start, 'stop': stop})
    return {'uuid': r.get('uuid', ''), 'title': title, 'subtitle': subtitle if subtitle != title else '', 'kind': kind,
            'episode': episode, 'channel_name': clean(r.get('channelname'), 40),
            'start': start, 'stop': stop, 'duration': r.get('_recorded_duration', 0), 'size': int(r.get('filesize') or 0),
            'recording': r.get('sched_status') == 'recording',
            'problem': clean(r.get('status'), 60) if r.get('errors') or r.get('data_errors') else '',
            'desc': clean(r.get('disp_description') or r.get('description'), 600)}


class ThemesUnavailable(Exception):
    pass


class WebServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, controller, native, port=PORT, devices=None, address='', favourites=None, positions=None,
                 artwork=None, video=None, cpu=None):
        self.c, self.native = controller, native
        self.api = controller.menu.api
        self.devices = devices or Devices()
        self.favourites = favourites or Favourites()
        self.positions = positions or Positions()
        self.artwork = artwork or Artwork()
        self.video = video or BrowserVideo()
        self.cpu = cpu or CpuMonitor()
        self.cpu.start()
        self.pairing = Pairing(controller)
        self.names = local_names()
        self.settings_lock = threading.RLock()
        self.epg_load = {'state': 'idle', 'message': ''}
        self.power_pending = False
        super().__init__((address, port), WebHandler)

    # --- Tvheadend data -------------------------------------------------------------

    def load_epg_feed(self, body):
        """Validate a custom feed off the HTTP/controller threads before selecting it."""
        from xmltv import MAX_XML, MODES, download, parse_feed, url
        if set(body) - {'action', 'url', 'mode', 'hours'}:
            raise ValueError('Unknown EPG setting')
        address = url(body.get('url'))
        store = self.c.menu.epg_settings.store
        original = store.config()
        mode, hours = body.get('mode', original['mode']), body.get('hours', original['hours'])
        if mode not in MODES or type(hours) is not int or hours not in (6, 12, 24):
            raise ValueError('Choose a listed EPG mode and refresh interval')
        if self.epg_load['state'] == 'loading':
            raise ValueError('An XMLTV feed is already loading')
        job = {'id': secrets.token_hex(8), 'state': 'loading', 'url': address,
               'message': 'Loading and checking the XMLTV feed...'}
        self.epg_load = job

        def load():
            try:
                _, catalogue = parse_feed(download(address, MAX_XML))
                with self.settings_lock, self.c.lock:
                    if store.config() != original:
                        raise ValueError('EPG settings changed while loading. Please try again.')
                    config = dict(original, url=address, mode=mode, hours=hours)
                    if address != original['url']:
                        config['mapping'] = {}
                    store.save(config)
                    store.cache_catalogue(address, catalogue)
                    if self.c.menu.page.startswith('epg-'):
                        self.c.menu.refresh()
                    self.c.revision += 1
                    job.update(state='ready', message='XMLTV feed loaded: %d channels. Map channels below%s.' % (
                        len(catalogue), ' and choose an XMLTV guide source to enable it' if mode == 'off' else ' if needed'))
            except Exception as exc:
                # Download errors may contain private query tokens; never echo/log them.
                safe = {'Expected an HTTP or HTTPS XMLTV URL', 'Feed exceeds size limit',
                        'Expanded XMLTV exceeds size limit', 'XML entities are not supported',
                        'Expected an XMLTV tv document', 'Missing or duplicate XMLTV channel ID',
                        'Feed has no channels or programmes', 'Programme is missing its channel or times',
                        'EPG settings changed while loading. Please try again.'}
                message = str(exc) if isinstance(exc, ValueError) and str(exc) in safe else 'Check that the URL supplies a readable XMLTV file'
                with self.settings_lock:
                    try: unchanged = store.config() == original
                    except (OSError, ValueError): unchanged = False
                    ending = ' The previous feed was kept.' if unchanged else ' Refresh this section to check the current feed settings.'
                    job.update(state='error', message='Could not load the XMLTV feed. ' + message.rstrip('.') + '.' + ending)
        threading.Thread(target=load, daemon=True).start()
        return {'ok': True, 'message': job['message'], 'id': job['id']}

    def recording_defaults(self):
        options = self.native.RecordingOptions()
        rows = self.api.rows('dvr/config/grid')
        row = next((r for r in rows if r.get('uuid') == self.c.menu.config_uuid), None)
        row = row or next((r for r in rows if r.get('name') in ('', 'default')), None)
        if row is None:
            raise ValueError('Default DVR profile is unavailable')
        options.load(self.c.menu, row, 'dvr/config/class')
        return options

    def settings_data(self, section):
        """Paired settings, using the same stores and schema as the television."""
        menu = self.c.menu
        if section == 'network':
            network, wifi = menu.network_settings, menu.wifi_settings
            saved = network.saved()
            # Do not expose unrelated saved fields or Wi-Fi credentials.
            fields = ('mode', 'address', 'netmask', 'gateway', 'dns')
            return {'saved': {name: {k: v for k, v in (saved.get(name) or {}).items() if k in fields}
                              for name in ('ethernet', 'wifi')},
                    'live': network.status(), 'wifi': dict(wifi.state(), hardware=wifi.hardware())}
        if section == 'updates':
            u = menu.update_settings
            installed = installed_version()
            with u.lock:
                message = u.message
                if u.phase == 'confirmed':
                    message = ('Phoenix ' + installed + ' is installed and running.' if installed else
                               'Installed build unavailable.')
                return {'phase': u.phase, 'message': message, 'busy': u.busy or u.tracking,
                        'rollback': u.rollback_available, 'target': u.target, 'installed': installed}
        if section == 'airplay':
            return self.c.airplay_view()
        if section == 'video':
            return self.video.view()
        if section == 'artwork':
            return self.artwork.view()
        with self.c.lock:
            if section == 'live':
                v = menu.viewing
                try: maximum = v.max_buffer_gb()
                except OSError: maximum = 0
                return {'timeshift_gb': v.buffer_gb, 'maximum_gb': maximum,
                        'timeshift_continuous': v.continuous_buffer, 'menu_overlay': v.menu_overlay,
                        'resume': v.resume_channel, 'hdmi_audio': v.hdmi_audio}
            if section == 'channels':
                channels = sorted(self.api.rows('channel/grid', all=1),
                                  key=lambda c: (float(c.get('number') or 0), clean(c.get('name'))))
                setup = self.c.setup.view() if self.c.setup else None
                return {'channels': [{'uuid': c['uuid'], 'name': clean(c.get('name')), 'number': number(c.get('number')),
                                      'enabled': c.get('enabled', True)} for c in channels],
                        'scan': {k: setup[k] for k in ('state', 'heading', 'message', 'current', 'total', 'button')
                                 if k in setup} if setup else None}
            if section == 'epg':
                from xmltv import EXTRA_FEEDS, INDEX, MODES, MODE_NAMES
                store = menu.epg_settings.store
                feeds = [{'id': k, 'name': name, 'url': url} for k, (name, url) in EXTRA_FEEDS.items()]
                feeds += [{'id': r, 'name': r + ' (i.mjh.nz)', 'url': INDEX + r + '/epg.xml'} for r in store.regions()]
                return {'config': store.config(), 'status': store.status(), 'feeds': feeds,
                        'modes': [{'id': m, 'name': MODE_NAMES[m]} for m in MODES],
                        'catalogue': store.catalogue(), 'feed_load': dict(self.epg_load),
                        'channels': [{'uuid': c['uuid'], 'name': clean(c.get('name'))}
                                     for c in self.api.rows('channel/grid') if c.get('enabled', True)]}
            if section == 'recording':
                options = self.recording_defaults()
                return {'fields': [{'id': field, 'name': name, 'value': options.values.get(field),
                                    'choices': [{'name': label, 'value': value} for label, value in options.choices(menu, field)]}
                                   for field, name in options.PROFILE]}
        raise ValueError('Unknown settings section')

    def change_settings(self, section, body):
        if not isinstance(body, dict):
            raise ValueError('Bad settings')
        with self.settings_lock:
            return self._change_settings(section, body)

    def _change_settings(self, section, body):
        menu = self.c.menu
        if section == 'live':
            self.c.web_viewing_settings(body)
        elif section == 'video':
            if 'mode' not in body or set(body) - {'mode', 'quality'}: raise ValueError('Unknown video setting')
            self.video.set_mode(body['mode'], body.get('quality'))
        elif section == 'artwork':
            if body.get('action') == 'forget':
                self.artwork.forget()
                return {'ok': True, 'message': 'TMDB key removed. Pictures already saved stay until they expire.'}
            if set(body) != {'key'}: raise ValueError('Unknown picture setting')
            self.artwork.set_key(body['key'])
            return {'ok': True, 'message': 'TMDB key saved. Pictures appear as programmes are opened.'}
        elif section == 'airplay':
            result = self.c.web_airplay_settings(body)
            if result and 'forgotten' in result:
                count = result['forgotten']
                return {'ok': True, 'message': 'Forgot %d phone%s.' % (count, '' if count == 1 else 's')}
        elif section == 'channels':
            with self.c.lock:
                action = body.get('action')
                if action == 'enable':
                    uuid = self.native.identifier(body.get('uuid'))
                    if type(body.get('enabled')) is not bool:
                        raise ValueError('Choose enabled or disabled')
                    if not any(c['uuid'] == uuid for c in self.api.rows('channel/grid', all=1)):
                        raise ValueError('Channel no longer exists')
                    self.native.RecordingOptions.checked(self.api.call('idnode/save',
                        {'node': json.dumps({'uuid': uuid, 'enabled': body['enabled']})}, post=True))
                    menu.channel_changed(uuid, body['enabled'])
                elif action == 'scan':
                    if body.get('confirm') is not True: raise ValueError('Confirm the channel scan')
                    if self.c.scan_requested: raise ValueError('A channel scan is already starting')
                    menu.scan_channels()   # preserves imminent/active recording guards
                elif action in ('scan-stop', 'scan-done', 'scan-retry', 'scan-keep'):
                    setup = self.c.setup
                    state = setup.view() if setup else None
                    if not state or not setup.rescan: raise ValueError('No channel rescan is active')
                    expected = {'scan-stop': 'running', 'scan-done': 'complete', 'scan-retry': 'error', 'scan-keep': 'error'}[action]
                    if state['state'] != expected: raise ValueError('Scan status changed. Refresh and try again')
                    setup.selection = int(action == 'scan-keep')
                    setup.action('OK')
                    self.c._invalidate_channels()
                else: raise ValueError('Unknown channel action')
                if menu.page == 'channels-enabled': menu.refresh()
                self.c.revision += 1
        elif section == 'epg':
            from xmltv import EXTRA_FEEDS, INDEX, MODES
            if body.get('action') == 'load':
                return self.load_epg_feed(body)
            if self.epg_load['state'] == 'loading':
                raise ValueError('Wait for the XMLTV feed to finish loading')
            with self.c.lock:
                store = menu.epg_settings.store
                config = store.config()
                if body.get('action') == 'refresh':
                    store.refresh()
                else:
                    if not body or set(body) - {'feed', 'mode', 'hours', 'channel', 'source'}:
                        raise ValueError('Unknown EPG setting')
                    if 'feed' in body:
                        feeds = {k: url for k, (_, url) in EXTRA_FEEDS.items()}
                        feeds.update({r: INDEX + r + '/epg.xml' for r in store.regions()})
                        if body['feed'] not in feeds: raise ValueError('Choose a listed EPG feed')
                        address = feeds[body['feed']]
                        if address != config['url']: config.update(url=address, mapping={})
                    if 'mode' in body:
                        if body['mode'] not in MODES: raise ValueError('Choose a listed EPG mode')
                        config['mode'] = body['mode']
                    if 'hours' in body:
                        if type(body['hours']) is not int or body['hours'] not in (6, 12, 24):
                            raise ValueError('Choose 6, 12 or 24 hours')
                        config['hours'] = body['hours']
                    if 'channel' in body or 'source' in body:
                        uuid = self.native.identifier(body.get('channel'))
                        if not any(c['uuid'] == uuid for c in self.api.rows('channel/grid')):
                            raise ValueError('Channel no longer exists')
                        source = body.get('source')
                        if source is not None and source != '' and source not in store.catalogue():
                            raise ValueError('Choose a listed XMLTV channel')
                        if source is None: config['mapping'].pop(uuid, None)
                        else: config['mapping'][uuid] = source
                    changed = config['url'] != store.config()['url']
                    store.save(config)
                    if changed: (store.base/'xmltv-catalogue.json').unlink(missing_ok=True)
                    self.epg_load = {'state': 'idle', 'message': ''}
                if menu.page.startswith('epg-'): menu.refresh()
                self.c.revision += 1
        elif section == 'recording':
            with self.c.lock:
                options = self.recording_defaults()
                allowed = {field for field, _ in options.PROFILE}
                if not body or set(body) - allowed: raise ValueError('Unknown recording option')
                for field, value in body.items():
                    if not any(type(value) is type(key) and value == key for _, key in options.choices(menu, field)):
                        raise ValueError('Choose an available recording option')
                options.checked(self.api.call('idnode/save', {'node': json.dumps(dict(body, uuid=options.target))}, post=True))
                if menu.page == 'recording-options': menu.refresh()
                self.c.revision += 1
        elif section == 'network':
            name, value = body.get('interface'), body.get('settings')
            if name not in ('ethernet', 'wifi') or not isinstance(value, dict): raise ValueError('Choose a network interface')
            if name == 'wifi' and not menu.wifi_settings.hardware(): raise ValueError('This box has no Wi-Fi')
            if set(value) - {'mode', 'address', 'netmask', 'gateway', 'dns'}: raise ValueError('Unknown network setting')
            network = menu.network_settings
            saved = network.saved()
            saved = {k: saved[k] for k in ('ethernet', 'wifi') if isinstance(saved.get(k), dict)}
            saved[name] = value
            reply = network.tool('set', data=json.dumps(saved))
            if not reply.get('ok'): raise ValueError(str(reply.get('message') or 'Network settings were not accepted'))
            applied = network.apply(name)
            return {'ok': True, 'message': ('Saved. Reconnect at the new address if this page disconnects.' if applied else
                                            'Saved. The change applies after a restart.')}
        elif section == 'wifi':
            wifi = menu.wifi_settings
            if not wifi.hardware(): raise ValueError('This box has no Wi-Fi')
            action = body.get('action')
            commands = {'on': 'enable', 'off': 'disable', 'import': 'import-stock', 'forget': 'forget'}
            if action not in commands: raise ValueError('Unknown Wi-Fi action')
            reply = wifi.tool(commands[action])
            if not reply.get('ok'): raise ValueError(str(reply.get('message') or 'Wi-Fi change failed'))
            if action in ('on', 'import', 'off'):
                reply = wifi.tool('stop' if action == 'off' else 'restart', timeout=60)
                if not reply.get('ok'): raise ValueError('Saved, but Wi-Fi could not restart. Check its status')
            return {'ok': True, 'message': 'Wi-Fi changed. Reconnect if this page disconnects.'}
        elif section == 'updates':
            u, action = menu.update_settings, body.get('action')
            with u.lock:
                if u.busy or u.tracking: raise ValueError('An update operation is already running')
                if action == 'download' and u.phase != 'available': raise ValueError('Check for updates first')
                if action == 'install' and u.phase != 'ready': raise ValueError('Download and verify the update first')
                if action == 'rollback' and not u.rollback_available: raise ValueError('No rollback is available')
            if action == 'check': job = u.check
            elif action == 'download': job = u.download
            elif action in ('install', 'rollback'):
                if body.get('confirm') is not True: raise ValueError('Confirm the restart')
                job = lambda: u.install(action == 'rollback')
            else: raise ValueError('Unknown update action')
            u.start(job)   # signed download, staging and recording guards stay in the updater
            return {'ok': True, 'message': 'Update operation started. Refresh this section for progress.'}
        elif section == 'power':
            action = body.get('action')
            if action not in ('restart', 'power-off') or body.get('confirm') is not True:
                raise ValueError('Confirm restart or power off')
            if self.power_pending: raise ValueError('A power operation is already queued')
            self.power_pending = True
            def power():
                try:
                    with self.c.lock:
                        (menu.restart if action == 'restart' else menu.power_off)()
                finally: self.power_pending = False
            timer = threading.Timer(1, power)
            timer.daemon = True
            timer.start()
            return {'ok': True, 'message': 'Restarting. Reconnect in a few minutes.' if action == 'restart' else
                    'Powering off. Switch the box on at the wall to use it again.'}
        else:
            raise ValueError('Unknown settings section')
        return {'ok': True, 'message': 'Settings saved'}

    def themes(self):
        store = getattr(self.c, 'themes', None)
        if store is None:
            raise ThemesUnavailable('Themes are not available on this box yet. Update Phoenix first.')
        return store

    def web_theme(self):
        try:
            return self.themes().web_state()
        except Exception as exc:
            print('WEB_THEME_UNAVAILABLE', type(exc).__name__, flush=True)
            return {'key': '', 'id': 'molten', 'name': 'Molten', 'css': '',
                    'logo': '/phoenix.png', 'color': '#120b08'}

    def themed_page(self):
        theme = self.web_theme()
        return (PAGE.replace('<style id="webTheme"></style>', '<style id="webTheme">' + theme['css'] + '</style>')
                .replace('let currentThemeKey = \"\";', 'let currentThemeKey = ' + json.dumps(theme['key']) + ';')
                .replace('id="themeColor" content="#120b08"', 'id="themeColor" content="' + html.escape(theme['color'], quote=True) + '"')
                .replace('id="webLogo" src="/phoenix.png"', 'id="webLogo" src="' + html.escape(theme['logo'], quote=True) + '"'))

    def channels(self):
        return {c['uuid']: c for c in self.c.guide.channel_list()}

    def channel_rows(self):
        favourites = self.favourites.all()
        return [dict(c, number=number(c['number']), icon=c['icon'].replace('/img/', '/api/img/'),
                     favourite=c['uuid'] in favourites) for c in self.c.guide.channel_list()]

    def on_now(self):
        now = time.time()
        window = self.c.guide.window(now)
        favourites = self.favourites.all()
        out = []
        for channel in window['channels']:
            events = sorted(window['events'].get(channel['uuid'], []), key=lambda e: e['start'])
            current = next((e for e in events if e['start'] <= now < e['stop']), None)
            upcoming = next((e for e in events if e['start'] >= now), None)
            row = {'uuid': channel['uuid'], 'number': number(channel['number']), 'name': channel['name'],
                   'icon': channel['icon'].replace('/img/', '/api/img/') if channel['icon'] else '',
                   'favourite': channel['uuid'] in favourites}
            for key, e in (('now', current), ('next', upcoming)):
                row[key] = ({'id': e['id'], 'title': e['title'], 'start': e['start'], 'stop': e['stop'],
                             'desc': e['desc'], 'rec': e['rec'], 'kind': e.get('category', 'other'),
                             'image': (e.get('image') or '').replace('/img/', '/api/img/')} if e else None)
            out.append(row)
        return {'now': int(now), 'channels': out}

    def guide_day(self, uuid, day):
        zone = self.native.local_zone()
        import datetime as dt
        today = dt.datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0)
        start = int((today + dt.timedelta(days=day)).timestamp())
        stop = int((today + dt.timedelta(days=day + 1)).timestamp())
        start = max(start, int(time.time()) - 3 * 3600) if day == 0 else start
        flt = json.dumps([{'field': 'start', 'type': 'numeric', 'value': stop, 'comparison': 'lt'},
                          {'field': 'stop', 'type': 'numeric', 'value': start, 'comparison': 'gt'}])
        rows = self.api.rows('epg/events/grid', channel=uuid, filter=flt, sort='start', dir='asc')
        channels = self.channels()
        events = [event_json(e, channels) for e in rows if e.get('channelUuid', uuid) == uuid]
        return {'channel': uuid, 'day': day, 'events': [e for e in events if e]}

    def guide_grid(self, start):
        now = int(time.time())
        if not now-3*3600 <= start <= now+8*86400:
            raise ValueError('Guide window is outside the available dates')
        data = self.c.guide.window(start)
        favourites = self.favourites.all()
        rows = []
        for channel in data['channels']:
            events = [dict(e, channel=channel['uuid'], channel_name=channel['name'], subtitle='', series=False,
                           kind=e.get('category', 'other'))
                      for e in data['events'].get(channel['uuid'], [])]
            for e in events:
                e['image'] = (e.get('image') or '').replace('/img/', '/api/img/')
            rows.append(dict(channel, number=number(channel['number']), events=events,
                             favourite=channel['uuid'] in favourites,
                             icon=channel['icon'].replace('/img/', '/api/img/') if channel['icon'] else ''))
        return {'start': data['start'], 'span': data['span'], 'now': now, 'channels': rows}

    def search(self, query):
        flt = json.dumps([{'field': 'stop', 'type': 'numeric', 'value': int(time.time()), 'comparison': 'gt'}])
        rows = self.api.call('epg/events/grid', {'title': re.escape(query), 'filter': flt, 'sort': 'start',
                                                 'dir': 'asc', 'start': 0, 'limit': 100}).get('entries', [])
        channels = self.channels()
        events = [event_json(e, channels) for e in rows if e.get('channelUuid') in channels]
        return {'query': query, 'events': [e for e in events if e]}

    def record(self, channel, event_id, series):
        channel = self.native.identifier(channel)
        event = self.c.guide.event(channel, int(event_id))
        if event is None:
            return {'ok': False, 'message': 'That programme is no longer in the guide.'}
        with self.c.lock:
            menu = self.c.menu
            message = (menu.book_series if series else menu.book)(dict(event, channelUuid=channel))
            with self.c.guide.lock:
                self.c.guide.windows.clear()
            self.c.programmes.pop(channel, None)
            if menu.page in ('recordings', 'scheduled'):
                menu.refresh()
                self.c.revision += 1
        print('WEB_RECORD SERIES=' + str(int(bool(series))), flush=True)
        return {'ok': True, 'message': message.capitalize()}

    def recordings(self):
        finished = self.api.rows('dvr/entry/grid_finished', sort='start', dir='desc')
        upcoming = self.api.rows('dvr/entry/grid_upcoming', sort='start', dir='asc')
        rules = self.api.rows('dvr/autorec/grid')
        for r in finished + upcoming:
            if r.get('filename'):
                r['_recorded_duration'] = self.c.recording_duration(r)
        now_recording = [recording_json(r) for r in upcoming if r.get('sched_status') == 'recording']
        names = {c['uuid']: c['name'] for c in self.c.guide.channel_list()}
        positions = self.positions.all()
        done = now_recording + [recording_json(r) for r in finished]
        for r in done:
            r['position'] = positions.get(r['uuid'], 0)
        try:
            usage = shutil.disk_usage(DISK)
            disk = {'total': usage.total, 'free': usage.free}
        except OSError:
            disk = None
        return {'finished': done, 'disk': disk,
                'upcoming': [recording_json(r) for r in upcoming if r.get('sched_status') != 'recording' and r.get('enabled', True)],
                'series': sorted(({'uuid': r.get('uuid', ''), 'name': clean(self.native.series_name(r), 80),
                                   'enabled': bool(r.get('enabled', True)),
                                   'channel_name': names.get(r.get('channel'), 'Any channel')} for r in rules),
                                 key=lambda r: r['name'].casefold())}

    def delete_recording(self, uuid):
        uuid = self.native.identifier(uuid)
        upcoming = self.api.rows('dvr/entry/grid_upcoming')
        item = next((r for r in upcoming if r.get('uuid') == uuid and r.get('sched_status') == 'recording'), None)
        if item is None:
            item = next((r for r in self.api.rows('dvr/entry/grid_finished') if r.get('uuid') == uuid), None)
        if item is None:
            return {'ok': False, 'message': 'That recording is no longer on the box.'}
        with self.c.lock:
            path = '/dvrfile/' + uuid
            if ((self.c.pending is not None and self.c.pending[0] == path) or
                    (self.c.next_play is not None and self.c.next_play[0] == path)):
                return {'ok': False, 'message': 'That recording is playing on the TV. Stop it first.'}
            if item.get('sched_status') == 'recording':
                self.api.call('dvr/entry/stop', {'uuid': uuid}, post=True)
            result = self.api.call('dvr/entry/remove', {'uuid': uuid}, post=True)
            if isinstance(result, dict) and result.get('error'):
                return {'ok': False, 'message': 'Tvheadend could not delete the recording.'}
            self.c._forget_recording(item)
            self._refresh_menu()
        self.positions.forget(uuid)
        print('WEB_RECORDING_DELETED', flush=True)
        return {'ok': True, 'message': 'Recording deleted'}

    def cancel(self, uuid, series):
        uuid = self.native.identifier(uuid)
        if series:
            if not any(r.get('uuid') == uuid for r in self.api.rows('dvr/autorec/grid')):
                return {'ok': False, 'message': 'That series recording is no longer set.'}
            endpoint = 'idnode/delete'
        else:
            entry = next((r for r in self.api.rows('dvr/entry/grid_upcoming') if r.get('uuid') == uuid), None)
            if entry is None:
                return {'ok': False, 'message': 'That recording is no longer scheduled.'}
            endpoint = 'dvr/entry/cancel'
        with self.c.lock:
            result = (self.api.call(endpoint, {'uuid': uuid}, post=True) if series else
                      self.native.cancel_recording(self.api, entry))
            if isinstance(result, dict) and result.get('error'):
                return {'ok': False, 'message': 'Tvheadend refused the change.'}
            self.c.menu.booked.clear()
            self.c.menu.series_booked.clear()
            self._refresh_menu()
        print('WEB_CANCEL SERIES=' + str(int(bool(series))), flush=True)
        return {'ok': True, 'message': 'Series recording deleted' if series else 'Scheduled recording cancelled'}

    def _refresh_menu(self):
        """Lock held: bring the TV's recording lists up to date."""
        with self.c.guide.lock:
            self.c.guide.windows.clear()
        if self.c.menu.page in ('recordings', 'scheduled'):
            try:
                self.c.menu.refresh()
            except Exception as exc:
                print('WEB_MENU_REFRESH_ERROR', type(exc).__name__, flush=True)
        self.c.revision += 1

    def watch(self, body):
        if body.get('channel'):
            uuid = self.native.identifier(body['channel'])
            channel = self.channels().get(uuid, {})
            return self.c.web_watch('/stream/channel/' + uuid + '?profile=pass',
                                    {'name': channel.get('name', ''), 'channelUuid': uuid})
        uuid = self.native.identifier(body.get('recording'))
        item = next((r for r in self.api.rows('dvr/entry/grid_finished') if r.get('uuid') == uuid), None) or next(
            (r for r in self.api.rows('dvr/entry/grid_upcoming')
             if r.get('uuid') == uuid and r.get('sched_status') == 'recording'), None)
        if item is None:
            raise ValueError('Recording not found')
        return self.c.web_watch('/dvrfile/' + uuid, item)

    def video_source(self, kind, uuid, start):
        """(Tvheadend path, request headers, seconds skipped) for the browser player. A recording
        starts at the byte that far through it, on a transport packet boundary."""
        if kind == 'channels':
            if uuid not in self.channels():
                raise ValueError('Channel not found')
            return '/stream/channel/' + uuid + '?profile=pass', {}, 0
        item = next((r for r in self.api.rows('dvr/entry/grid_finished') if r.get('uuid') == uuid), None) or next(
            (r for r in self.api.rows('dvr/entry/grid_upcoming')
             if r.get('uuid') == uuid and r.get('sched_status') == 'recording'), None)
        if item is None:
            raise ValueError('Recording not found')
        size = int(item.get('filesize') or 0)
        duration = self.c.recording_duration(item) if item.get('filename') else 0
        if start <= 0 or not size or not duration or item.get('sched_status') == 'recording':
            return '/dvrfile/' + uuid, {}, 0
        start = min(start, max(0, duration - 5))
        offset = int(size * start / duration) // 188 * 188
        return '/dvrfile/' + uuid, {'Range': 'bytes=%d-' % offset}, start

    @staticmethod
    def video_clean_start(head, upstream, limit=IDR_SEARCH_BYTES):
        """(data to copy, offset) starting at the first H.264 IDR picture within the limit, with
        the stream tables put in front; the data unchanged and None if there is none."""
        while True:
            at = h264_clean_start(head)
            if at is not None:
                return stream_tables(head, at) + head[at:], at
            if len(head) >= limit:
                return head, None
            data = upstream.read(min(CHUNK, limit - len(head)))
            if not data:
                return head, None
            head += data

    def video_activity(self, device_id):
        """What else the box is doing that a software conversion could slow down, in words."""
        found, now = [], time.time()
        try:
            for r in self.api.rows('dvr/entry/grid_upcoming'):
                item = recording_json(r)
                if r.get('sched_status') == 'recording':
                    found.append('recording ' + item['title'])
                elif r.get('enabled', True) and 0 <= item['start'] - now <= SOON_SECONDS:
                    found.append('about to record ' + item['title'] + ' (in %d min)' % max(1, round((item['start'] - now) / 60)))
        except Exception:
            pass
        try:
            tv = self.c.web_status()
            if tv.get('playing') and not tv.get('standby'):
                found.append(('showing ' if tv['playing'].get('live') else 'playing ') + (tv['playing'].get('title') or 'something') + ' on the TV')
        except Exception:
            pass
        others = self.video.others(device_id)
        if others:
            found.append('streaming to %d other browser%s' % (others, '' if others == 1 else 's'))
        busy = self.cpu.latest()
        if busy is not None and busy >= BUSY_CPU:
            found.append('already %d%% busy' % busy)
        return found[:6]

    def status(self):
        out = {'version': installed_version(), 'name': socket.gethostname(), 'addresses': [], 'tv': self.c.web_status()}
        try:
            out['uptime'] = int(float(Path('/proc/uptime').read_text().split()[0]))
        except (OSError, ValueError, IndexError):
            out['uptime'] = 0
        try:
            usage = shutil.disk_usage(DISK)
            out['disk'] = {'total': usage.total, 'free': usage.free}
        except OSError:
            out['disk'] = None
        for row, _ in self.native.device_info()[1:]:
            out['addresses'].append(clean(row, 80))
        # Tvheadend sees the tuners only as network streams, so tuner use and signal come
        # from the tuner manager (all four tuners, including the one kept for live TV).
        out['tuners'] = self.c.web_tuners() if hasattr(self.c, 'web_tuners') else None
        try:
            subs = self.api.call('status/subscriptions').get('entries', [])
            out['subscriptions'] = [{'channel': clean(s.get('channel'), 40), 'client': clean(s.get('title') or s.get('client'), 40),
                                     'host': clean(s.get('hostname'), 40), 'state': clean(s.get('state'), 20),
                                     'start': int(s.get('start') or 0)} for s in subs]
        except Exception as exc:
            print('WEB_STATUS_ERROR', type(exc).__name__, flush=True)
            out['subscriptions'] = None
        return out


class WebHandler(http.server.BaseHTTPRequestHandler):
    server_version = 'Phoenix'
    sys_version = ''
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass   # paths can carry media keys

    # --- responses -----------------------------------------------------------------

    def send(self, status, body, kind='application/json', headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        if kind.startswith('text/html'):
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; media-src 'self'; connect-src 'self'; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def fail(self, status, message):
        self.send(status, {'ok': False, 'message': message})

    # --- request checks ------------------------------------------------------------

    def cookie_token(self):
        for part in (self.headers.get('Cookie') or '').split(';'):
            name, _, value = part.strip().partition('=')
            if name == COOKIE:
                return value
        return ''

    def device(self, media=False):
        device = self.server.devices.by_token(self.cookie_token())
        if device is None and media:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            device = self.server.devices.by_media_key(query.get('k', [''])[0])
        return device

    def host_ok(self):
        if not host_allowed(self.headers.get('Host'), self.server.names):
            self.fail(403, 'Open this page with the box\'s address.')
            return False
        return True

    def body(self):
        if self.headers.get('X-Phoenix') != '1':
            raise PermissionError('header')
        origin = self.headers.get('Origin')
        if origin and origin != 'http://' + self.headers.get('Host', ''):
            raise PermissionError('origin')
        length = int(self.headers.get('Content-Length') or 0)
        if not 0 <= length <= MAX_BODY:
            raise ValueError('length')
        data = json.loads(self.rfile.read(length) or b'{}')
        if not isinstance(data, dict):
            raise ValueError('body')
        return data

    def theme_upload(self):
        """POST /api/themes/upload: the .zip itself is the body (not JSON)."""
        if self.headers.get('X-Phoenix') != '1':
            raise PermissionError('header')
        origin = self.headers.get('Origin')
        if origin and origin != 'http://' + self.headers.get('Host', ''):
            raise PermissionError('origin')
        if self.device() is None:
            self.fail(401, 'Pair this device first.'); return
        length = int(self.headers.get('Content-Length') or 0)
        if length > MAX_THEME_UPLOAD:
            self.close_connection = True
            self.fail(413, 'The theme .zip is too large (8 MB at most).'); return
        if length <= 0:
            raise ValueError('Choose a theme .zip first.')
        raw = self.rfile.read(length)
        result = self.server.themes().install(raw)
        print('WEB_THEME_INSTALLED', flush=True)
        self.send(200, {'ok': True, 'message': 'Installed ' + result['name'] + '.', 'id': result['id']})

    # --- GET -----------------------------------------------------------------------

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self.host_ok():
            return
        path = urllib.parse.urlsplit(self.path).path
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if path in ('/', '/index.html'):
            self.send(200, self.server.themed_page().encode(), 'text/html; charset=utf-8')
            return
        if path == '/api/theme':
            self.send(200, self.server.web_theme())
            return
        if path.startswith('/theme/'):
            try:
                found = self.server.themes().asset(path[len('/theme/'):])
            except Exception:
                found = None
            if found: self.send(200, found[0], found[1])
            else: self.fail(404, 'No theme asset')
            return
        if path == '/phoenix.png':
            try:
                self.send(200, (FRONTEND/'phoenix.png').read_bytes(), 'image/png')
            except OSError:
                self.fail(404, 'missing')
            return
        if path == '/manifest.json':
            self.send(200, MANIFEST, 'application/manifest+json')
            return
        if path == '/api/session':
            device = self.device()
            self.send(200, {'paired': device is not None, 'name': device['name'] if device else '',
                            'box': socket.gethostname(),
                            # For "Watch in VLC" links: VLC cannot send this page's cookie.
                            'media_key': self.server.devices.media_key(device) if device else ''})
            return
        media = path.startswith('/media/') or IMG.match(path) is not None
        device = self.device(media)
        if device is None:
            self.fail(401, 'Pair this device first.')
            return
        try:
            s = self.server
            if path == '/api/now':
                self.send(200, s.on_now())
            elif path == '/api/channels':
                self.send(200, {'channels': s.channel_rows()})
            elif path == '/api/art':
                art = s.artwork.lookup(clean(query.get('title', [''])[0], 100), clean(query.get('kind', [''])[0], 12))
                self.send(200, {'art': art, 'notice': TMDB_NOTICE if art else ''})
            elif ART_IMG.match(path):
                try:
                    data, kind = s.artwork.image(*ART_IMG.match(path).groups())
                except (OSError, ValueError):
                    self.fail(404, 'No picture')
                else:
                    self.send(200, data, kind, headers=(('Cache-Control', 'max-age=604800'),))
            elif path == '/api/video/status':
                self.send(200, s.video.status(device['id']))
            elif path == '/api/cpu':
                self.send(200, s.cpu.view(history=query.get('history', ['0'])[0] == '1'))
            elif WEB_VIDEO.match(path):
                kind, uuid = WEB_VIDEO.match(path).groups()
                start = int(float(query.get('t', ['0'])[0] or 0))
                if not 0 <= start <= 86400:
                    raise ValueError('time')
                self.web_video(device, kind, uuid, start)
            elif path == '/api/guide/grid':
                self.send(200, s.guide_grid(int(query.get('start', [str(int(time.time()))])[0])))
            elif path == '/api/guide':
                day = int(query.get('day', ['0'])[0])
                if not 0 <= day <= 7:
                    raise ValueError('day')
                self.send(200, s.guide_day(s.native.identifier(query.get('channel', [''])[0]), day))
            elif path == '/api/search':
                text = clean(query.get('q', [''])[0], 60)
                if len(text) < 2:
                    raise ValueError('query')
                self.send(200, s.search(text))
            elif path == '/api/recordings':
                self.send(200, s.recordings())
            elif path == '/api/status':
                self.send(200, s.status())
            elif path.startswith('/api/settings/'):
                with s.settings_lock:
                    self.send(200, s.settings_data(path[len('/api/settings/'):]))
            elif path == '/api/devices':
                self.send(200, {'devices': [dict(d, this=d['id'] == device['id']) for d in s.devices.listing()]})
            elif path == '/api/themes':
                self.send(200, {'themes': s.themes().listing()})
            elif path == '/api/themes/template.json':
                self.send(200, json.dumps(s.themes().template(), indent=2).encode() + b'\n', 'application/json',
                          headers=(('Content-Disposition', 'attachment; filename="theme.json"'),))
            elif THEME_PREVIEW.match(path):
                data = s.themes().preview(THEME_PREVIEW.match(path).group(1))
                if data: self.send(200, data, 'image/png')
                else: self.fail(404, 'No preview')
            elif IMG.match(path):
                try:
                    data, kind = s.c.guide.image_bytes(IMG.match(path).group(1))
                except (OSError, ValueError) as exc:   # Tvheadend has no copy yet, or it is not a picture
                    print('WEB_IMG_MISSING', path, type(exc).__name__, str(exc)[:80], flush=True)
                    self.fail(404, 'No picture')
                else:
                    self.send(200, data, kind, headers=(('Cache-Control', 'max-age=86400'),))
            elif path == '/media/playlist.m3u':
                self.playlist(device)
            elif path == '/media/watch.m3u':
                self.watch_playlist(device, query)
            elif RECORDING_FILE.match(path):
                uuid = RECORDING_FILE.match(path).group(1)
                self.stream('/dvrfile/' + uuid, 'download' in query, uuid + '.ts')
            elif CHANNEL_FILE.match(path):
                self.stream('/stream/channel/' + CHANNEL_FILE.match(path).group(1) + '?profile=pass', False, '')
            else:
                self.fail(404, 'Not found')
        except ThemesUnavailable as exc:
            self.fail(503, str(exc))
        except (ValueError, KeyError, TypeError):
            self.fail(400, 'Bad request')
        except Exception as exc:
            print('WEB_GET_ERROR', type(exc).__name__, str(exc)[:80], flush=True)
            self.fail(502, 'The TV service did not answer. Try again in a moment.')

    def playlist(self, device):
        host = self.headers.get('Host')
        key = urllib.parse.quote(self.server.devices.media_key(device))
        lines = ['#EXTM3U']
        for c in self.server.c.guide.channel_list():
            logo = ' tvg-logo="http://%s%s?k=%s"' % (host, c['icon'].replace('/img/', '/api/img/'), key) if c['icon'] else ''
            name = clean(c['name'], 40).replace(',', ' ')
            lines.append('#EXTINF:-1 tvg-chno="%s"%s,%s' % (number(c['number']), logo, name))
            lines.append('http://%s/media/channels/%s.ts?k=%s' % (host, c['uuid'], key))
        self.send(200, ('\n'.join(lines) + '\n').encode(), 'audio/x-mpegurl; charset=utf-8',
                  headers=(('Content-Disposition', 'attachment; filename="phoenix.m3u"'),))

    def watch_playlist(self, device, query):
        """A one-entry playlist that opens a channel or recording in VLC on a computer."""
        host = self.headers.get('Host')
        key = urllib.parse.quote(self.server.devices.media_key(device))
        channel, recording = query.get('channel', [''])[0], query.get('recording', [''])[0]
        if UUID.match(channel):
            url = 'http://%s/media/channels/%s.ts?k=%s' % (host, channel, key)
        elif UUID.match(recording):
            url = 'http://%s/media/recordings/%s.ts?k=%s' % (host, recording, key)
        else:
            raise ValueError('item')
        title = clean(query.get('title', [''])[0], 60).replace(',', ' ') or 'Phoenix'
        name = re.sub(r'[^A-Za-z0-9 ._-]+', '', title).strip()[:40] or 'Phoenix'
        body = '#EXTM3U\n#EXTINF:-1,%s\n%s\n' % (title, url)
        self.send(200, body.encode(), 'audio/x-mpegurl; charset=utf-8',
                  headers=(('Content-Disposition', 'attachment; filename="%s.m3u"' % name),))

    def web_video(self, device, kind, uuid, start):
        """A channel or recording as fragmented MP4 for the page's own player."""
        video = self.server.video
        if not all(video.tools()):
            video.refuse(device['id'], 'FFmpeg is not installed on this box, so use Watch in VLC.')
            self.fail(501, 'FFmpeg is not installed'); return
        path, headers, skipped = self.server.video_source(kind, uuid, start)
        try:
            upstream = self.server.api.open(path, headers=headers)
        except Exception as exc:
            code = getattr(exc, 'code', 0)
            video.refuse(device['id'], 'No tuner is free.' if code == 503 else 'That is not available now.')
            self.fail(503 if code == 503 else 404, 'Not available.'); return
        process = None
        try:
            head = b''
            while len(head) < PROBE_BYTES:
                data = upstream.read(PROBE_BYTES - len(head))
                if not data:
                    break
                head += data
            try:
                info = video.probe(head)
                method = video.plan(info)
                if method == 'copy':
                    head, clean_start = self.server.video_clean_start(head, upstream)
                else:
                    clean_start = None
                activity = self.server.video_activity(device['id']) if method == 'convert' else []
                process = video.start(device['id'], method, info, paced=kind != 'channels', activity=activity)
            except VideoRefused as exc:
                video.refuse(device['id'], str(exc))
                self.fail(415, str(exc)); return
            print('WEB_VIDEO', kind.upper(), method.upper(), info['video'], 'I' if info['interlaced'] else 'P',
                  'IDR' if clean_start is not None else 'NO_IDR', flush=True)
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Phoenix-Start', str(skipped))
            self.send_header('X-Phoenix-Method', method)
            self.send_header('Connection', 'close')
            self.close_connection = True
            self.end_headers()
            if self.command == 'HEAD':
                return

            def feed():
                try:
                    process.stdin.write(head)
                    while True:
                        data = upstream.read(CHUNK)
                        if not data:
                            break
                        process.stdin.write(data)
                except (OSError, ValueError):
                    pass
                finally:
                    try: process.stdin.close()
                    except (OSError, ValueError): pass
            threading.Thread(target=feed, daemon=True).start()
            while True:
                data = process.stdout.read(CHUNK)
                if not data:
                    break
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            pass
        finally:
            if process is not None:
                video.finish(device['id'], process)
            try: upstream.close()
            except Exception: pass

    def stream(self, upstream_path, download, filename):
        """Pass a Tvheadend stream or recording through, with ranges for recordings."""
        headers = {}
        if self.headers.get('Range'):
            if not re.fullmatch(r'bytes=\d*-\d*', self.headers['Range']):
                self.fail(400, 'Bad range'); return
            headers['Range'] = self.headers['Range']
        try:
            upstream = self.server.api.open(upstream_path, headers=headers)
        except Exception as exc:
            code = getattr(exc, 'code', 0)
            print('WEB_STREAM_UNAVAILABLE HTTP=' + str(code), flush=True)
            self.fail(404 if code == 404 else 503, 'No tuner is free.' if code == 503 else 'Not available.')
            return
        with upstream:
            self.send_response(upstream.status)
            for name in ('Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges'):
                if name in upstream.headers:
                    self.send_header(name, upstream.headers[name])
            if download and filename:
                self.send_header('Content-Disposition', 'attachment; filename="%s"' % filename)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.close_connection = True
            self.end_headers()
            if self.command == 'HEAD':
                return
            try:
                while True:
                    data = upstream.read(CHUNK)
                    if not data:
                        break
                    self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    # --- POST ----------------------------------------------------------------------

    def do_POST(self):
        if not self.host_ok():
            return
        path = urllib.parse.urlsplit(self.path).path
        s = self.server
        try:
            if path == '/api/themes/upload':
                self.theme_upload()
                return
            body = self.body()
            if path == '/api/pair/start':
                message = s.pairing.start()
                self.send(200, {'ok': not message, 'message': message or 'The code is on the TV now.'})
                return
            if path == '/api/pair':
                message = s.pairing.check(body.get('code', ''))
                if message:
                    self.send(200, {'ok': False, 'message': message}); return
                token, device = s.devices.add(body.get('name', ''))
                print('WEB_PAIRED', flush=True)
                self.send(200, {'ok': True, 'name': device['name']}, headers=(
                    ('Set-Cookie', '%s=%s; Max-Age=315360000; Path=/; HttpOnly; SameSite=Strict' % (COOKIE, token)),))
                return
            device = self.device()
            if device is None:
                self.fail(401, 'Pair this device first.'); return
            if path == '/api/key':
                self.send(200, {'ok': s.c.remote_press(str(body.get('key', '')))})
            elif path.startswith('/api/settings/'):
                self.send(200, s.change_settings(path[len('/api/settings/'):], body))
            elif path == '/api/watch':
                self.send(200, {'ok': True, 'message': s.watch(body)})
            elif path == '/api/video/error':
                s.video.note(device['id'], str(body.get('error', '')))
                self.send(200, {'ok': True})
            elif path == '/api/stop':
                stopped = s.c.web_stop()
                self.send(200, {'ok': stopped, 'message': 'Stopped' if stopped else 'Nothing is playing.'})
            elif path == '/api/record':
                self.send(200, s.record(body.get('channel'), body.get('event'), bool(body.get('series'))))
            elif path == '/api/favourite':
                s.favourites.set(body.get('channel'), body.get('favourite'))
                self.send(200, {'ok': True})
            elif path == '/api/position':
                s.positions.set(body.get('uuid'), body.get('position'), body.get('duration', 0))
                self.send(200, {'ok': True})
            elif path == '/api/recordings/delete':
                self.send(200, s.delete_recording(body.get('uuid')))
            elif path == '/api/cancel':
                self.send(200, s.cancel(body.get('uuid'), bool(body.get('series'))))
            elif path == '/api/themes/apply':
                theme = s.themes().select(str(body.get('id', '')))
                self.send(200, {'ok': True, 'message': 'The TV and web interface are changing to the new theme.', 'id': theme})
            elif path == '/api/themes/delete':
                s.themes().delete(str(body.get('id', '')))
                self.send(200, {'ok': True, 'message': 'Theme deleted.'})
            elif path == '/api/devices/forget':
                target = str(body.get('id', '')) or device['id']
                forgotten = s.devices.forget(target)
                headers = (('Set-Cookie', COOKIE + '=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict'),) if target == device['id'] else ()
                self.send(200, {'ok': forgotten}, headers=headers)
            else:
                self.fail(404, 'Not found')
        except PermissionError:
            self.fail(403, 'Refused')
        except ThemesUnavailable as exc:
            self.fail(503, str(exc))
        except ValueError as exc:
            # ThemeError (phoenix-themes.py) messages are written for the person.
            theme = type(exc).__name__ == 'ThemeError'
            self.fail(400, str(exc) if theme or str(exc)[:1].isupper() else 'Bad request')
        except (KeyError, TypeError) as exc:
            self.fail(400, str(exc) if str(exc)[:1].isupper() else 'Bad request')
        except Exception as exc:
            print('WEB_POST_ERROR', type(exc).__name__, str(exc)[:80], flush=True)
            self.fail(502, 'The TV service did not answer. Try again in a moment.')


MANIFEST = json.dumps({'name': 'Phoenix', 'short_name': 'Phoenix', 'start_url': '/', 'display': 'standalone',
                       'background_color': '#120b08', 'theme_color': '#120b08',
                       'icons': [{'src': '/phoenix.png', 'sizes': '140x137', 'type': 'image/png'}]}).encode()

PAGE = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" id="themeColor" content="#120b08">
<meta name="apple-mobile-web-app-capable" content="yes">
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" href="/phoenix.png">
<title>Phoenix</title>
<style>
/* "Molten" palette: ember var(--phoenix-focus-start, #b8320b) > var(--phoenix-focus-mid, #e8650f) > gold var(--phoenix-focus-end, #f5b42a); warm greys F6EEE6 / C7B6A8 / 97877B / 3B2C25. */
* { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
html, body { margin: 0; background: var(--phoenix-background, #120b08); color: var(--phoenix-text, #f6eee6); font: 16px/1.4 var(--phoenix-font-regular, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif); }
body { padding-bottom: calc(68px + env(safe-area-inset-bottom)); }
header { position: sticky; top: 0; z-index: 5; display: flex; align-items: center; gap: 12px; padding: 10px 16px;
         background: linear-gradient(to bottom, var(--phoenix-header, #2f1c13), var(--phoenix-panel-dim, #120b08)); }
header img { width: 34px; height: 33px; }
header h1 { flex: 1; min-width:0; margin: 0; font-size: 20px; font-weight: 600; }
header .tv { font-size: 13px; color: var(--phoenix-text-2, #c7b6a8); text-align: right; max-width: 55%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
main { max-width: 720px; margin: 0 auto; padding: 8px 16px 24px; }
nav { position: fixed; left: 0; right: 0; bottom: 0; z-index: 6; display: flex; background: var(--phoenix-panel, #1d1310); border-top: 1px solid var(--phoenix-line, #3b2c25);
      padding-bottom: env(safe-area-inset-bottom); }
nav button { flex: 1; padding: 10px 0 12px; background: none; border: 0; color: var(--phoenix-text-3, #97877b); font-size: 12px; }
nav button b { display: block; font-size: 20px; line-height: 24px; font-weight: 400; }
nav button.on { color: var(--phoenix-focus-end, #f5b42a); }
h2 { font-size: 15px; font-weight: 600; color: var(--phoenix-text-2, #c7b6a8); margin: 20px 0 8px; text-transform: uppercase; letter-spacing: .06em; }
.btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-height: 40px; padding: 8px 14px;
       border: 1px solid var(--phoenix-line, #3b2c25); border-radius: 10px; background: var(--phoenix-popup, #2a1c16); color: var(--phoenix-text, #f6eee6); font: inherit; text-decoration: none; cursor: pointer; }
.btn:active { background: var(--phoenix-line, #3b2c25); }
.btn.hot { border: 0; background: linear-gradient(to right, var(--phoenix-focus-start, #b8320b), var(--phoenix-focus-mid, #e8650f) 45%, var(--phoenix-focus-end, #f5b42a)); color: var(--phoenix-focus-text, #fffaf0); font-weight: 600;
           text-shadow: 0 1px 2px rgba(var(--phoenix-focus-shadow-rgb, 60,15,0),.5); }
.btn.small { min-height: 32px; padding: 4px 10px; font-size: 14px; }
.btn.danger { color: var(--phoenix-error, #ff9a8a); }
input, select { width: 100%; min-height: 44px; padding: 8px 12px; border: 1px solid var(--phoenix-line, #3b2c25); border-radius: 10px;
                background: var(--phoenix-panel, #1d1310); color: var(--phoenix-text, #f6eee6); font: inherit; }
.card { padding: 12px 14px; margin-bottom: 8px; border-radius: 12px; background: var(--phoenix-panel, #1d1310); border: 1px solid var(--phoenix-popup, #2a1c16); }
.settings-section { margin-bottom: 12px; border: 1px solid var(--phoenix-line, #3b2c25); border-radius: 12px; background: var(--phoenix-panel, #1d1310); }
.settings-section > summary { cursor: pointer; padding: 16px 42px 16px 16px; font-weight: bold; min-height: 48px; position: relative; list-style: none; }
.settings-section > summary::-webkit-details-marker { display: none; }
.settings-chevron { position: absolute; right: 16px; top: 16px; }
.settings-section[open] > summary .settings-chevron { transform: rotate(90deg); }
.settings-section > summary:focus-visible { outline: 2px solid var(--phoenix-accent, #ff9d45); }
.settings-content { padding: 0 14px 14px; }
.setting-field { display: block; margin: 12px 0; }
.setting-field input, .setting-field select { margin-top: 6px; }
.epg-feed-row { display: flex; align-items: center; gap: 8px; }
.epg-feed-row select { flex: 1; min-width: 0; }
.epg-feed-row button { flex-shrink: 0; }
.setting-check { display: flex; align-items: center; gap: 12px; min-height: 48px; }
.setting-check input { width: 22px; min-height: 22px; flex: 0 0 22px; }
.row { display: flex; align-items: center; gap: 12px; }
.grow { flex: 1; min-width: 0; }
.muted { color: var(--phoenix-text-3, #97877b); font-size: 14px; }
.title { font-weight: 600; overflow: hidden; text-overflow: ellipsis; }
.rec { display: inline-block; width: 9px; height: 9px; border-radius: 5px; background: var(--phoenix-recording, #e5302a); margin-right: 6px; }
.logo { width: 56px; height: 36px; flex: none; display: flex; align-items: center; justify-content: center;
        color: var(--phoenix-text-2, #c7b6a8); font-weight: 600; background: var(--phoenix-panel-dim, #120b08); border-radius: 6px; overflow: hidden; }
.logo img { max-width: 100%; max-height: 100%; }
.bar { height: 3px; margin-top: 6px; background: var(--phoenix-line, #3b2c25); border-radius: 2px; overflow: hidden; }
.bar i { display: block; height: 100%; background: linear-gradient(to right, var(--phoenix-focus-start, #b8320b), var(--phoenix-focus-end, #f5b42a)); }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.theme.current { border-color: var(--phoenix-focus-end, #f5b42a); }
.theme .preview { display: block; width: 100%; aspect-ratio: 16 / 9; object-fit: cover; border-radius: 8px; margin-bottom: 8px; background: #000; }
.tag { display: inline-block; margin-left: 6px; padding: 1px 8px; border-radius: 8px; background: var(--phoenix-line, #3b2c25); color: var(--phoenix-focus-end, #f5b42a); font-size: 12px; font-weight: 600; vertical-align: middle; }
label.btn input[type=file] { display: none; }
.tabs { display: flex; gap: 6px; margin: 8px 0 12px; overflow-x: auto; }
.tabs button { flex: none; padding: 7px 12px; border-radius: 20px; border: 1px solid var(--phoenix-line, #3b2c25); background: none; color: var(--phoenix-text-2, #c7b6a8); font: inherit; font-size: 14px; }
.tabs button.on { background: var(--phoenix-accent, #f0a020); border-color: var(--phoenix-accent, #f0a020); color: var(--phoenix-panel-dim, #120b08); font-weight: 600; }
.toast { position: fixed; left: 50%; bottom: calc(84px + env(safe-area-inset-bottom)); transform: translateX(-50%); z-index: 9;
         max-width: 90%; padding: 10px 16px; border-radius: 10px; background: var(--phoenix-text, #f6eee6); color: var(--phoenix-panel-dim, #120b08); font-weight: 600;
         opacity: 0; transition: opacity .25s; pointer-events: none; }
.toast.show { opacity: 1; }
details summary { cursor: pointer; list-style: none; }
.desc { margin-top: 8px; color: var(--phoenix-text-2, #c7b6a8); font-size: 14px; }
button, a, summary { touch-action: manipulation; }
/* Remote */
.remote-top { display:flex; justify-content:space-between; align-items:center; gap:14px; }
#remotePower { width:44px; height:44px; padding:0; border:1px solid var(--phoenix-popup-border, #684038); border-radius:8px; background:var(--phoenix-popup, #2a1915); color:var(--phoenix-error, #ff9a8a); font-size:24px; }
.remote-top .keys { flex:1; grid-template-columns:repeat(2,1fr); }
.remote .delete-keys { display:flex; justify-content:center; border-top:1px solid var(--phoenix-line, #483027); padding-top:14px; }
.delete-keys button { width:120px; }
/* Guide grid, laid out like the TV guide (guide.css): channel column, 30-minute slots,
   flat panels with gaps, warmer cells on now, a now line, a red dot for recordings. */
body.wide main { max-width: none; padding: 8px 24px 8px; }
.guide-bar { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:4px 0 10px; }
.guide-bar select { width:auto; min-height:32px; padding:4px 10px; font-size:14px; }
.epg-scroll { overflow:auto; height:calc(100vh - 190px - env(safe-area-inset-bottom)); min-height:260px; background:var(--phoenix-panel-dim, #120b08); }
.epg-grid { min-width:760px; }
.epg-row { display:flex; height:52px; margin-bottom:4px; }
.epg-channel { position:sticky; left:0; z-index:2; flex:none; width:176px; margin-right:4px; display:flex; align-items:center; gap:10px;
               padding:0 12px; background:var(--phoenix-panel, #1d1310); overflow:hidden; white-space:nowrap; }
.epg-channel img { max-width:64px; max-height:36px; }
.epg-channel b { font-size:18px; color:var(--phoenix-text, #f6eee6); }
.epg-channel span { min-width:0; color:var(--phoenix-text-2, #c7b6a8); font-size:14px; overflow:hidden; text-overflow:ellipsis; }
.epg-track { position:relative; flex:1; }
.epg-event { position:absolute; top:0; bottom:0; overflow:hidden; white-space:nowrap; text-align:left; padding:6px 12px; border:0; border-radius:0;
             background:var(--phoenix-panel, #1d1310); color:var(--phoenix-text-2, #c7b6a8); font:inherit; font-size:15px; cursor:pointer; }
.epg-event b { display:block; font-weight:400; overflow:hidden; text-overflow:ellipsis; }
.epg-event small { display:block; color:var(--phoenix-text-3, #97877b); font-size:12px; overflow:hidden; text-overflow:ellipsis; }
.epg-event.current { background:var(--phoenix-panel-now, #232220); color:var(--phoenix-text, #f6eee6); }
.epg-event:hover, .epg-event:focus-visible { outline:0; background:linear-gradient(to right, var(--phoenix-focus-start, #b8320b), var(--phoenix-focus-mid, #e8650f) 45%, var(--phoenix-focus-end, #f5b42a)); color:var(--phoenix-focus-text, #fffaf0);
                                              text-shadow:0 1px 2px rgba(var(--phoenix-focus-shadow-rgb, 60,15,0),.6); }
.epg-event:hover small, .epg-event:focus-visible small { color:var(--phoenix-focus-text, #fffaf0); }
.epg-event .dot { position:absolute; right:10px; top:9px; width:10px; height:10px; border-radius:5px; background:var(--phoenix-recording, #e5302a); }
.epg-event b:not(:last-child) { padding-right:0; }
.epg-times { position:sticky; top:0; z-index:3; height:36px; background:var(--phoenix-panel-dim, #120b08); }
.epg-times .epg-channel { z-index:4; background:var(--phoenix-panel-dim, #120b08); color:var(--phoenix-text, #f6eee6); font-size:17px; }
.epg-times span { position:absolute; top:0; height:36px; line-height:36px; padding-left:10px; border-left:2px solid var(--phoenix-line, #3b2c25);
                  color:var(--phoenix-text-2, #c7b6a8); font-size:16px; white-space:nowrap; }
.epg-now { position:absolute; top:-4px; bottom:-4px; width:2px; margin-left:-1px; background:var(--phoenix-text, #f6eee6); z-index:1; pointer-events:none; }
@media (max-width: 700px) {
  .epg-channel { width:92px; padding:0 8px; } .epg-channel span { display:none; } .epg-grid { min-width:680px; }
  .epg-scroll { height:calc(100vh - 220px - env(safe-area-inset-bottom)); }
}
.event-row { display:block; width:100%; text-align:left; color:inherit; font:inherit; cursor:pointer; }
/* Programme details overlay (like the TV guide's info panel). */
.sheet { position:fixed; left:0; top:0; right:0; bottom:0; z-index:8; display:flex; align-items:center; justify-content:center;
         padding:16px; background:rgba(var(--phoenix-popup-rgb, 8,4,2),.72); }
.sheet-box { position:relative; display:flex; width:100%; max-width:780px; max-height:88vh; overflow:auto; background:var(--phoenix-panel, #1d1310);
             border:1px solid var(--phoenix-line, #3b2c25); border-radius:14px; }
#sheetBody { display:flex; flex:1; min-width:0; }
.sheet-pic { flex:none; width:260px; min-height:170px; display:flex; flex-direction:column; align-items:center; justify-content:center;
             background:var(--phoenix-header, #2f1c13) center / cover no-repeat; color:var(--phoenix-text-4, #78695f); }
.sheet-pic img { max-width:70%; max-height:90px; }
.sheet-pic b { font-size:48px; line-height:56px; }
.sheet-pic span { color:var(--phoenix-text-3, #97877b); font-size:18px; }
.sheet-text { flex:1; min-width:0; padding:18px 20px 16px; }
.sheet-title { padding-right:40px; font-size:24px; line-height:30px; font-weight:600; color:var(--phoenix-text, #f6eee6); }
.badge { display:inline-block; margin-left:10px; padding:0 8px; border-radius:4px; font-size:13px; line-height:22px; vertical-align:3px;
         background:var(--phoenix-line, #3b2c25); color:var(--phoenix-text, #f6eee6); font-weight:600; }
.badge.rec { background:var(--phoenix-recording, #e5302a); }
.sheet-episode { margin-top:2px; color:var(--phoenix-text-2, #c7b6a8); }
.sheet-when { margin-top:8px; color:var(--phoenix-text-3, #97877b); font-size:14px; }
.sheet-when b { color:var(--phoenix-text, #f6eee6); font-weight:500; }
.sheet-close { position:absolute; right:8px; top:8px; z-index:1; width:36px; height:36px; border:0; border-radius:18px;
               background:var(--phoenix-popup, #2a1c16); color:var(--phoenix-text, #f6eee6); font-size:20px; cursor:pointer; }
@media (max-width: 600px) {
  .sheet { align-items:flex-end; padding:0; }
  #sheetBody { flex-direction:column; }
  .sheet-box { flex-direction:column; max-height:90vh; border-radius:14px 14px 0 0; padding-bottom:env(safe-area-inset-bottom); }
  .sheet-pic { width:auto; min-height:120px; }
}
.app { display:flex; gap:12px; align-items:flex-start; }
.app .grow .actions { margin-top:8px; }
.remote { max-width: 360px; margin: 8px auto; display: grid; gap: 14px; }
.keys { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.keys button, .pad button { min-height: 54px; border-radius: 14px; border: 1px solid var(--phoenix-line, #3b2c25); background: var(--phoenix-popup, #2a1c16); color: var(--phoenix-text, #f6eee6); font: inherit; font-size: 15px; }
.keys button:active, .pad button:active { background: var(--phoenix-line, #3b2c25); }
.keys .power { color: var(--phoenix-error, #ff9a8a); }
.keys .red { color: var(--phoenix-error, #ff6f5e); }
.pad { position: relative; width: 240px; height: 240px; margin: 0 auto; }
.pad button { position: absolute; width: 80px; height: 80px; font-size: 24px; }
.pad .up { left: 80px; top: 0; border-radius: 40px 40px 14px 14px; }
.pad .down { left: 80px; bottom: 0; border-radius: 14px 14px 40px 40px; }
.pad .left { left: 0; top: 80px; border-radius: 40px 14px 14px 40px; }
.pad .right { right: 0; top: 80px; border-radius: 14px 40px 40px 14px; }
.pad .ok { left: 84px; top: 84px; width: 72px; height: 72px; border-radius: 36px; border: 0; font-size: 17px; font-weight: 600;
           background: linear-gradient(135deg, var(--phoenix-focus-start, #b8320b), var(--phoenix-focus-mid, #e8650f) 50%, var(--phoenix-focus-end, #f5b42a)); color: var(--phoenix-focus-text, #fffaf0); }
.digits { grid-template-columns: repeat(3, 1fr); }
.pair { max-width: 420px; margin: 40px auto; text-align: center; }
.pair img { width: 80px; }
.pair input { text-align: center; font-size: 28px; letter-spacing: 8px; margin: 12px 0; }
.hide { display: none !important; }
body { min-height: 100vh; }
/* Favourites, filters, grouped recordings, posters and the page's own player */
.star { flex:none; width:36px; height:36px; border:0; border-radius:18px; background:none; color:var(--phoenix-text-3, #97877b); font-size:22px; line-height:36px; cursor:pointer; }
.star.on { color:var(--phoenix-focus-end, #f5b42a); }
.check { display:inline-flex; align-items:center; gap:6px; font-size:14px; color:var(--phoenix-text-2, #c7b6a8); }
.check input { width:18px; min-height:18px; }
.epg-event.dim { opacity:.35; }
.poster { flex:none; width:54px; height:80px; border-radius:6px; background:var(--phoenix-panel-dim, #120b08) center / cover no-repeat; }
.group > summary { gap:12px; }
.group .card { margin:8px 0 0; background:var(--phoenix-panel-dim, #120b08); }
.watched { height:3px; margin-top:6px; background:var(--phoenix-line, #3b2c25); border-radius:2px; overflow:hidden; }
.watched i { display:block; height:100%; background:var(--phoenix-text-2, #c7b6a8); }
.art-info { margin-top:8px; font-size:14px; color:var(--phoenix-text-2, #c7b6a8); }
.art-info a { color:var(--phoenix-focus-end, #f5b42a); }
.player { flex:1; min-width:0; padding:18px 20px 16px; }
.player-title { padding-right:40px; font-size:20px; font-weight:600; margin-bottom:10px; }
.player video { display:block; width:100%; aspect-ratio:16 / 9; background:#000; border-radius:8px; }
.player-seek { display:flex; align-items:center; gap:8px; margin-top:10px; }
.player-seek input { flex:1; min-height:32px; padding:0; }
.notice { font-size:12px; color:var(--phoenix-text-3, #97877b); }
.warn { color: var(--phoenix-accent, #ff9d45); }
.cpu-graph { width: 100%; height: auto; margin-top: 10px; display: block; }
.cpu-graph path { fill: none; stroke-width: 1.5; stroke-linejoin: round; }
.cpu-graph path.all { stroke: var(--phoenix-accent, #f0a020); }
.cpu-graph path.low { stroke: var(--phoenix-text-3, #97877b); }
.cpu-graph line.grid { stroke: var(--phoenix-line, #3b2c25); stroke-width: 1; }
.cpu-graph text { fill: var(--phoenix-text-3, #97877b); font-size: 11px; }
header h1, h2, .title, .sheet-title { font-family: var(--phoenix-font-bold, inherit); }
.muted, .desc, .sheet-episode, header .tv { font-family: var(--phoenix-font-light, inherit); }
</style>
<style id="webTheme"></style>
</head>
<body>
<header><img id="webLogo" src="/phoenix.png" alt=""><h1 id="heading">Phoenix</h1><div class="tv" id="tv"></div><button id="remotePower" class="hide" aria-label="Power" title="Power">&#9211;</button></header>
<main id="main"></main>
<nav id="nav" class="hide">
  <button data-page="remote"><b>&#9673;</b>Remote</button>
  <button data-page="now"><b>&#9655;</b>On now</button>
  <button data-page="guide"><b>&#9776;</b>Guide</button>
  <button data-page="recordings"><b>&#9679;</b>Recordings</button>
  <button data-page="settings"><b>&#9881;</b>Settings</button>
</nav>
<div class="sheet hide" id="sheet"><div class="sheet-box" role="dialog" aria-modal="true"><button class="sheet-close" id="sheetClose" aria-label="Close">&#10005;</button><div id="sheetBody"></div></div></div>
<div class="toast" id="toast"></div>
<script>
'use strict';
const $ = (id) => document.getElementById(id);
const main = $('main');
let page = '', guideState = { channel: '', day: 0, query: '', mode: 'grid', start: 0, kind: 'all', favs: false }, recTab = 'finished', timer = null, channelsCache = null;
let recView = 'show', videoOn = false, artOn = false, player = null;
const KINDS = { all: 'All programmes', movie: 'Movies', series: 'Series', news: 'News', sport: 'Sport', kids: 'Kids', other: 'Other' };
const artCache = new Map();
let currentThemeKey = "";
let currentThemeLogo = '/phoenix.png', themeRequest = 0, themeLoading = false, webPaired = false;

function applyWebTheme(data) {
  if (!data || typeof data.key !== 'string' || typeof data.css !== 'string') return;
  if (data.key !== currentThemeKey) {
    $('webTheme').textContent = data.css;
    $('themeColor').content = data.color || '#120b08';
    currentThemeKey = data.key;
  }
  const logo = data.logo || '/phoenix.png';
  if (logo !== currentThemeLogo) {
    currentThemeLogo = logo;
    for (const id of ['webLogo', 'pairLogo']) {
      const img = $(id);
      if (img) { img.onerror = () => { img.onerror = null; img.src = '/phoenix.png'; }; img.src = logo; }
    }
  }
  main.querySelectorAll('[data-theme-card]').forEach(card => card.classList.toggle('current', card.dataset.themeCard === data.id));
  main.querySelectorAll('[data-theme-current]').forEach(tag => tag.classList.toggle('hide', tag.dataset.themeCurrent !== data.id));
  main.querySelectorAll('[data-theme]').forEach(button => button.classList.toggle('hide', button.dataset.theme === data.id));
}
async function refreshWebTheme(force = false) {
  if (themeLoading && !force) return;
  const request = ++themeRequest;
  themeLoading = true;
  try {
    const r = await http('/api/theme');
    if (request === themeRequest && r.status === 200) applyWebTheme(r.data);
  } catch (e) { /* Keep the current appearance during a temporary disconnect. */ }
  finally { if (request === themeRequest) themeLoading = false; }
}

function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function hm(t) { return new Date(t * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); }
function day(t) { return new Date(t * 1000).toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' }); }
function size(b) { return b > 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.round(b / 1e6) + ' MB'; }
function length(a, b) { const m = Math.round((b - a) / 60); return m >= 60 ? Math.floor(m / 60) + ' h ' + (m % 60) + ' min' : m + ' min'; }
function toast(text) { const t = $('toast'); t.textContent = text; t.classList.add('show'); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove('show'), 2600); }

function http(path, body) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open(body === undefined ? 'GET' : 'POST', path, true);
    if (body !== undefined) { xhr.setRequestHeader('Content-Type', 'application/json'); xhr.setRequestHeader('X-Phoenix', '1'); }
    xhr.timeout = /^\/api\/settings\/(network|wifi)$/.test(path) && body !== undefined ? 150000 : 20000;
    xhr.onload = () => { let data = {}; try { data = JSON.parse(xhr.responseText); } catch (e) {} resolve({ status: xhr.status, data }); };
    xhr.onerror = xhr.ontimeout = () => resolve({ status: 0, data: {} });
    xhr.send(body === undefined ? null : JSON.stringify(body));
  });
}
async function api(path, body) {
  const { status, data } = await http(path, body);
  if (status === 0) throw new Error('The box is not answering. Is this device on the home network?');
  if (status === 401) { showPairing(); throw new Error(data.message || 'Pair this device first.'); }
  if (status < 200 || status > 299) throw new Error(data.message || ('Error ' + status));
  return data;
}
async function act(path, body, after) {
  try { const r = await api(path, body); if (r.message) toast(r.message); if (after) after(r); return r; }
  catch (e) { toast(e.message); }
}
/* ---------- Apps and "Watch in VLC" ---------- */
// Show the paired device's playback links and app options.
const REMOTE_STREAMING = true;
let mediaKey = '';
const UA = String(navigator.userAgent || '');
const PLATFORM = /iPhone|iPad|iPod/.test(UA) || (/Macintosh/.test(UA) && navigator.maxTouchPoints > 1) ? 'ios'
               : /Android/.test(UA) ? 'android' : /Linux|CrOS/.test(UA) ? 'linux' : 'pc';
const STORE = {
  tvhclient: { android: 'https://play.google.com/store/apps/details?id=org.tvheadend.tvhclient', ios: 'https://apps.apple.com/app/tvhclient/id638900112' },
  tvhplayer: { pc: 'https://github.com/mfat/tvhplayer/releases/latest', linux: 'https://flathub.org/apps/io.github.mfat.tvhplayer' },
  vlc: { android: 'https://play.google.com/store/apps/details?id=org.videolan.vlc', ios: 'https://apps.apple.com/app/vlc-media-player/id650377962',
         pc: 'https://www.videolan.org/vlc/', linux: 'https://www.videolan.org/vlc/' },
};
function vlcHref(kind, uuid, title) {
  const path = '/media/' + (kind === 'channel' ? 'channels/' : 'recordings/') + uuid + '.ts?k=' + encodeURIComponent(mediaKey);
  if (PLATFORM === 'android')   // opens VLC with the stream, or Google Play when VLC is missing
    return 'intent://' + location.host + path + '#Intent;scheme=http;type=video/mp2t;package=org.videolan.vlc;S.browser_fallback_url=' +
           encodeURIComponent(STORE.vlc.android) + ';end';
  if (PLATFORM === 'ios') return 'vlc-x-callback://x-callback-url/stream?url=' + encodeURIComponent('http://' + location.host + path);
  return '/media/watch.m3u?' + kind + '=' + uuid + '&title=' + encodeURIComponent(title || '');   // a computer opens it with VLC
}
function vlcButton(kind, uuid, title) { return REMOTE_STREAMING ? '<a class="btn small" href="' + esc(vlcHref(kind, uuid, title)) + '">&#9655; Watch in VLC</a>' : ''; }
function clock(t) { t = Math.max(0, Math.floor(t)); const h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), s = t % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s).padStart(2, '0'); }
function hereButton(kind, uuid, title, duration, position) {
  return videoOn ? '<button class="btn small" data-here="' + [kind, uuid, Math.floor(duration || 0), Math.floor(position || 0), encodeURIComponent(title || '')].join('|') +
    '">&#9655; Watch here</button>' : '';
}
function starButton(c) {
  return '<button class="star' + (c.favourite ? ' on' : '') + '" data-fav="' + c.uuid + '" aria-pressed="' + !!c.favourite +
    '" aria-label="Favourite channel" title="Favourite channel">' + (c.favourite ? '&#9733;' : '&#9734;') + '</button>';
}
function kindMatch(e) { return guideState.kind === 'all' || (e && e.kind) === guideState.kind; }
function isFavourite(uuid) { const c = (channelsCache || []).find(x => x.uuid === uuid); return !!(c && c.favourite); }
function filterBar() {
  return '<select id="kindFilter" aria-label="Programme type">' + Object.entries(KINDS).map(([k, v]) => '<option value="' + k + '"' + (k === guideState.kind ? ' selected' : '') + '>' + v + '</option>').join('') + '</select>' +
    '<label class="check"><input type="checkbox" id="favOnly"' + (guideState.favs ? ' checked' : '') + '> Favourites only</label>';
}
function bindFilters(redraw) {
  if ($('kindFilter')) $('kindFilter').onchange = () => { guideState.kind = $('kindFilter').value; redraw(); };
  if ($('favOnly')) $('favOnly').onchange = () => { guideState.favs = $('favOnly').checked; redraw(); };
}
/* TMDB pictures are requested individually and cached by the DVR. */
let artQueue = Promise.resolve();
function artFor(title, kind) {
  if (!artOn || kind === 'news' || kind === 'sport' || !title) return Promise.resolve(null);
  const key = (kind || '') + '|' + title;
  if (!artCache.has(key)) artCache.set(key, artQueue = artQueue.then(() => api('/api/art?title=' + encodeURIComponent(title) + '&kind=' + encodeURIComponent(kind || ''))
    .then(r => r.art || null, () => null)));
  return artCache.get(key);
}
function fillPosters(root) {
  (root || main).querySelectorAll('[data-art]').forEach(el => {
    const [kind, title] = el.dataset.art.split('|');
    artFor(decodeURIComponent(title || ''), kind).then(a => { if (a && a.poster && el.style) el.style.backgroundImage = 'url("' + a.poster + '")'; });
  });
}
function closeSheet() { stopPlayer(); $('sheet').classList.add('hide'); $('sheetBody').innerHTML = ''; }
function openSheet(html) { $('sheetBody').innerHTML = html; $('sheet').classList.remove('hide'); bindCommon($('sheetBody')); $('sheetClose').focus(); }
$('sheetClose').onclick = closeSheet;
$('sheet').onclick = (e) => { if (e.target === $('sheet')) closeSheet(); };
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('sheet').classList.contains('hide')) { e.preventDefault(); closeSheet(); } });

/* ---------- Watching in this browser ---------- */
const START_BUFFER = 3;   // seconds of picture to hold before playing
function openPlayer(kind, uuid, title, duration, saved) {
  const rec = kind === 'recordings';
  openSheet('<div class="player"><div class="player-title">' + esc(title) + '</div><video id="video" playsinline controls preload="auto"></video>' +
    (rec && duration ? '<div class="player-seek"><button class="btn small" id="vBack">&minus;30 s</button><input type="range" id="vSeek" min="0" max="' + duration +
      '" value="0" aria-label="Position"><button class="btn small" id="vFwd">+30 s</button><span class="muted" id="vTime"></span></div>' : '') +
    '<p class="muted" id="vNote" role="status">Starting…</p>' +
    (rec && saved > 60 ? '<div class="actions" id="vResume"><button class="btn small hot" id="vFrom">Resume from ' + clock(saved) + '</button>' +
      '<button class="btn small" id="vStart">From the beginning</button></div>' : '') +
    '<div class="actions">' + vlcButton(rec ? 'recording' : 'channel', uuid, title) + '</div></div>');
  player = { kind, uuid, duration, offset: 0, saved: 0, started: 0, dragging: false, watchdog: null, retries: 0 };
  const v = $('video');
  v.onplaying = () => {
    if (!player) return; clearTimeout(player.watchdog);
    const first = !player.playing; player.playing = true;
    if ($('vNote')) $('vNote').textContent = rec ? '' : 'Live';
    if (first) videoActivity(player.started);
  };
  v.onerror = () => videoProblem();
  v.ontimeupdate = () => {
    if (!player || !rec) return;
    const at = player.offset + v.currentTime;
    if ($('vSeek') && !player.dragging) $('vSeek').value = Math.floor(at);
    if ($('vTime')) $('vTime').textContent = clock(at) + ' / ' + clock(duration);
    if (Math.abs(at - player.saved) >= 15) savePosition(at);
  };
  if ($('vSeek')) {
    $('vSeek').oninput = () => { player.dragging = true; $('vTime').textContent = clock(+$('vSeek').value) + ' / ' + clock(duration); };
    $('vSeek').onchange = () => { player.dragging = false; playFrom(+$('vSeek').value); };
    $('vBack').onclick = () => playFrom(player.offset + v.currentTime - 30);
    $('vFwd').onclick = () => playFrom(player.offset + v.currentTime + 30);
  }
  if ($('vResume')) {
    $('vNote').textContent = 'You watched this before.';
    $('vFrom').onclick = () => { $('vResume').remove(); playFrom(saved); };
    $('vStart').onclick = () => { $('vResume').remove(); playFrom(0); };
  } else playFrom(0);
}
function playFrom(at) {
  if (!player) return;
  const v = $('video');
  at = Math.max(0, Math.min(Math.floor(at), player.duration ? player.duration - 5 : at));
  player.offset = at; player.started = Date.now(); player.playing = false;
  if ($('vNote')) $('vNote').textContent = 'Starting…';
  v.src = '/media/web/' + player.kind + '/' + player.uuid + '.mp4?t=' + at;
  // Start once a few seconds are in hand, or the first seconds stutter while the box's
  // conversion warms up; after 8 s it starts with whatever has arrived.
  const token = player.started, begin = () => {
    if (!player || player.started !== token || player.playing || !v.paused) return true;
    const ahead = v.buffered.length ? v.buffered.end(v.buffered.length - 1) - v.currentTime : 0;
    if (ahead < START_BUFFER && Date.now() - token < 8000) return false;
    const p = v.play(); if (p && p.catch) p.catch(() => {});
    return true;
  };
  const wait = setInterval(() => { if (begin()) clearInterval(wait); }, 250);
  clearTimeout(player.watchdog);
  player.watchdog = setTimeout(() => { if (player && v.readyState < 2) videoProblem(true); }, 20000);
}
async function videoProblem(stalled) {
  if (!player) return;
  clearTimeout(player.watchdog);
  const v = $('video');
  const error = stalled ? 'nothing arrived in 20 s' : (v.error ? 'code ' + v.error.code + ': ' + (v.error.message || '') : 'unknown');
  api('/api/video/error', { error }).catch(() => {});
  // A damaged picture from the aerial stops the browser's decoder; start again just past it.
  if (!stalled && player.playing && player.retries < 3) {
    player.retries++;
    if ($('vNote')) $('vNote').textContent = 'The picture broke up. Starting again…';
    playFrom(player.kind === 'recordings' ? player.offset + v.currentTime + 2 : 0);
    return;
  }
  let status = {};
  try { status = await api('/api/video/status'); } catch (e) {}
  let message = status.message || (stalled ? 'Nothing has arrived yet. This browser may not play this picture. Use Watch in VLC.'
                                           : 'This browser could not play the picture. Use Watch in VLC.');
  const detail = [error && 'Browser: ' + error, status.ffmpeg && 'Box: ' + status.ffmpeg].filter(Boolean).join(' · ');
  if ($('vNote')) $('vNote').innerHTML = esc(message) + (detail ? '<br><small>' + esc(detail) + '</small>' : '');
}
// A software conversion runs at low priority, but on a busy box it can still slow a
// recording or the TV, so say what else is happening and let the viewer decide.
async function videoActivity(token) {
  let status = {};
  try { status = await api('/api/video/status'); } catch (e) { return; }
  if (!player || player.started !== token || status.method !== 'convert' || !(status.activity || []).length || !$('vNote')) return;
  $('vNote').innerHTML = '<span class="warn">The box is converting this picture while it is ' + esc(status.activity.join(', ')) +
    '. If a recording or the TV stutters, stop here or use Watch in VLC.</span> <button class="btn small" id="vStop">Stop watching here</button>';
  $('vStop').onclick = closeSheet;
}
function savePosition(at) {
  if (!player || player.kind !== 'recordings') return;
  player.saved = at;
  api('/api/position', { uuid: player.uuid, position: Math.floor(at), duration: player.duration }).catch(() => {});
}
function stopPlayer() {
  if (!player) return;
  const v = $('video');
  clearTimeout(player.watchdog);
  if (v && player.kind === 'recordings' && v.currentTime > 0) savePosition(player.offset + v.currentTime);
  if (v) { v.pause(); v.removeAttribute('src'); v.load(); }
  player = null;
}

function loading() { main.innerHTML = '<p class="muted">Loading…</p>'; }
function failed(e) { main.innerHTML = '<div class="card">' + esc(e.message) + '</div>'; }

/* ---------- Pairing ---------- */
function showPairing() {
  webPaired = false;
  $('nav').classList.add('hide'); $('heading').textContent = 'Phoenix'; page = 'pair';
  main.innerHTML = '<div class="pair"><img id="pairLogo" src="' + esc(currentThemeLogo) + '" alt=""><h2>Connect this device</h2>' +
    '<p class="muted">Pair once to use this phone or computer as a remote, browse the guide and manage recordings.</p>' +
    '<p><button class="btn hot" id="ask">Show a code on the TV</button></p>' +
    '<input id="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="000000">' +
    '<input id="dname" maxlength="40" placeholder="Name for this device (optional)">' +
    '<p><button class="btn" id="pairBtn">Pair</button></p><p class="muted" id="pairNote"></p></div>';
  $('dname').value = /iPhone|iPad/.test(navigator.userAgent) ? 'iPhone or iPad' : /Android/.test(navigator.userAgent) ? 'Android phone' : 'Computer';
  $('ask').onclick = () => act('/api/pair/start', {}, () => $('code').focus());
  $('pairBtn').onclick = async () => {
    try {
      const r = await api('/api/pair', { code: $('code').value, name: $('dname').value });
      if (!r.ok) { $('pairNote').textContent = r.message; return; }
      toast('Paired'); start();
    } catch (e) { $('pairNote').textContent = e.message; }
  };
}

/* ---------- Remote ---------- */
let remoteSend = Promise.resolve();
function key(name) {
  if (navigator.vibrate) navigator.vibrate(12);
  remoteSend = remoteSend.then(() => api('/api/key', { key: name })).then(r => {
    if (r.ok === false) toast(r.message || 'That control is unavailable.');
  }).catch(e => toast(e.message));
  return remoteSend;
}
$('remotePower').onclick = () => key('POWER');
function remotePage() {
  const k = (name, label, cls) => '<button data-key="' + name + '" class="' + (cls || '') + '">' + label + '</button>';
  main.innerHTML = '<div class="remote">' +
    '<div class="remote-top"><div class="keys">' + k('MENU', 'Menu') + k('GUIDE', 'Guide') + '</div></div>' +
    '<div class="pad">' + k('UP', '&#9650;', 'up') + k('LEFT', '&#9664;', 'left') + k('OK', 'OK', 'ok') + k('RIGHT', '&#9654;', 'right') + k('DOWN', '&#9660;', 'down') + '</div>' +
    '<div class="keys">' + k('BACK', '&#8617; Back') + k('INFO', 'Info') + k('TEXT', 'Subtitles') + '</div>' +
    '<div class="keys">' + k('CH_UP', 'CH +') + k('RECORD', '&#9679; Rec', 'red') + k('LIVE', 'Go live') +
                           k('CH_DOWN', 'CH &minus;') + '<span></span>' + k('STOP', '&#9632; Stop') + '</div>' +
    '<div class="keys">' + k('REWIND', '&#9664;&#9664; Rewind') + k('PLAY_PAUSE', '&#9654; / &#10073;&#10073; Play/Pause') + k('FAST_FORWARD', 'Fast forward &#9654;&#9654;') +
                           k('SKIP_BACK', '&#8617; 30 sec') + '<span></span>' + k('SKIP_FORWARD', '30 sec &#8618;') + '</div>' +
    '<div class="keys">' + k('VOL_DOWN', 'Volume &minus;') + k('MUTE', 'Mute') + k('VOL_UP', 'Volume +') + '</div>' +
    '<p id="remoteState" class="muted" aria-live="polite"></p>' +
    '<div class="keys delete-keys">' + k('RED', 'Delete', 'red') + '</div>' +
    '<div class="keys digits">' + [1,2,3,4,5,6,7,8,9].map(n => k('D' + n, n)).join('') + '<span></span>' + k('D0', '0') + '<span></span></div>' +
    '<p class="muted">Playback and volume buttons control live TV and recordings on the television. Repeated FF/Rewind presses increase scan speed; Play/Pause returns to normal playback. Skips stay within the recording or available live buffer. Go live applies only to live TV. <a href="#" id="stopNow" style="color:#f5b42a">Stop playback</a>.</p></div>';
  main.querySelectorAll('[data-key]').forEach(b => b.addEventListener('click', () => key(b.dataset.key)));
  $('stopNow').onclick = (e) => { e.preventDefault(); act('/api/stop', {}); };
  refreshTv();
}
document.addEventListener('dblclick', (e) => {
  if (e.target.closest && e.target.closest('button')) e.preventDefault();
});

document.addEventListener('keydown', (e) => {
  if (page !== 'remote' || e.target.tagName === 'INPUT') return;
  const map = { ArrowUp: 'UP', ArrowDown: 'DOWN', ArrowLeft: 'LEFT', ArrowRight: 'RIGHT', Enter: 'OK', Backspace: 'BACK', Escape: 'BACK',
                PageUp: 'CH_UP', PageDown: 'CH_DOWN', m: 'MENU', g: 'GUIDE', i: 'INFO', r: 'RECORD',
                ' ': 'PLAY_PAUSE', MediaPlayPause: 'PLAY_PAUSE', MediaRewind: 'REWIND', MediaFastForward: 'FAST_FORWARD',
                '[': 'SKIP_BACK', ']': 'SKIP_FORWARD', '-': 'VOL_DOWN', '+': 'VOL_UP', '=': 'VOL_UP',
                AudioVolumeMute: 'MUTE', AudioVolumeUp: 'VOL_UP', AudioVolumeDown: 'VOL_DOWN' };
  const name = map[e.key] || (/^[0-9]$/.test(e.key) ? 'D' + e.key : '');
  if (name) { e.preventDefault(); key(name); }
});

/* ---------- On now ---------- */
function logo(c) {
  return '<div class="logo">' + (c.icon ? '<img src="' + esc(c.icon) + '" alt="' + esc(c.number) + '">' : esc(c.number)) + '</div>';
}
function progress(e, now) { return e ? '<div class="bar"><i style="width:' + Math.max(0, Math.min(100, 100 * (now - e.start) / (e.stop - e.start))) + '%"></i></div>' : ''; }
async function nowPage() {
  loading();
  try {
    const d = await api('/api/now');
    if (page !== 'now') return;
    const shown = d.channels.filter(c => (!guideState.favs || c.favourite) && (guideState.kind === 'all' || kindMatch(c.now)));
    main.innerHTML = '<div class="guide-bar">' + filterBar() + '</div>' + (shown.map(c =>
      '<details class="card"><summary class="row">' + logo(c) + '<div class="grow"><div class="title">' +
      (c.now && c.now.rec ? '<span class="rec"></span>' : '') + esc(c.now ? c.now.title : c.name) + '</div>' +
      '<div class="muted">' + esc(c.number + ' ' + c.name) + (c.now ? ' · until ' + hm(c.now.stop) : '') +
      (c.next ? ' · then ' + esc(c.next.title) : '') + '</div>' + progress(c.now, d.now) + '</div>' + starButton(c) + '</summary>' +
      (c.now && c.now.desc ? '<div class="desc">' + esc(c.now.desc) + '</div>' : '') +
      '<div class="actions"><button class="btn hot small" data-watch="' + c.uuid + '">&#9655; Watch on TV</button>' +
      hereButton('channels', c.uuid, c.number + ' ' + c.name) + vlcButton('channel', c.uuid, c.number + ' ' + c.name) +
      (c.now ? '<button class="btn small" data-rec="' + c.uuid + ':' + c.now.id + '">&#9679; Record</button>' : '') +
      '</div></details>').join('') ||
      '<div class="card">' + (d.channels.length ? 'Nothing matches. Change the choices above.' : 'No channels yet. Scan for channels on the TV.') + '</div>');
    bindFilters(nowPage);
    bindCommon();
  } catch (e) { failed(e); }
}

/* ---------- Guide ---------- */
async function guidePage() {
  if (!channelsCache) { loading(); try { channelsCache = (await api('/api/channels')).channels; } catch (e) { failed(e); return; } }
  if (page !== 'guide') return;
  const grid = guideState.mode === 'grid' && !guideState.query;
  document.body.classList.toggle('wide', grid);
  if (grid) { await guideGridPage(); return; }
  if (!guideState.channel && channelsCache.length) guideState.channel = channelsCache[0].uuid;
  const days = [...Array(8).keys()].map(i => '<button data-day="' + i + '" class="' + (i === guideState.day && !guideState.query ? 'on' : '') + '">' +
    (i === 0 ? 'Today' : i === 1 ? 'Tomorrow' : day(Date.now() / 1000 + i * 86400)) + '</button>').join('');
  main.innerHTML = '<button class="btn small" id="allChannels">All channels</button><form id="searchForm" class="row" style="margin:8px 0"><input id="q" type="search" placeholder="Search programmes" value="' + esc(guideState.query) + '">' +
    '<button class="btn">Search</button></form>' +
    '<select id="chan">' + channelsCache.filter(c => !guideState.favs || c.favourite || c.uuid === guideState.channel).map(c => '<option value="' + c.uuid + '"' + (c.uuid === guideState.channel ? ' selected' : '') + '>' +
      esc(c.number + '  ' + c.name) + '</option>').join('') + '</select>' +
    '<div class="tabs">' + days + '</div><div class="guide-bar">' + filterBar() + '</div><div id="events"><p class="muted">Loading…</p></div>';
  bindFilters(guidePage);
  $('allChannels').onclick = () => { guideState.mode = 'grid'; guideState.query = ''; guidePage(); };
  $('chan').onchange = () => { guideState.channel = $('chan').value; guideState.query = ''; guidePage(); };
  main.querySelectorAll('[data-day]').forEach(b => b.onclick = () => { guideState.day = +b.dataset.day; guideState.query = ''; guidePage(); });
  $('searchForm').onsubmit = (e) => { e.preventDefault(); guideState.query = $('q').value.trim(); guidePage(); };
  try {
    const d = guideState.query ? await api('/api/search?q=' + encodeURIComponent(guideState.query))
                               : await api('/api/guide?channel=' + guideState.channel + '&day=' + guideState.day);
    if (page !== 'guide') return;
    const now = Date.now() / 1000;
    const keep = e => kindMatch(e) && (!guideState.query || !guideState.favs || isFavourite(e.channel));
    $('events').innerHTML = d.events.map((e, i) => keep(e) ? eventCard(e, i, now, !!guideState.query) : '').join('') ||
      '<div class="card">' + (guideState.query ? 'Nothing found in the next week.' : 'No guide information for this day.') + '</div>';
    main.querySelectorAll('[data-event]').forEach(b => b.onclick = () => {
      const e = d.events[+b.dataset.event];
      showEvent(e, channelsCache.find(c => c.uuid === e.channel));
    });
  } catch (e) { $('events').innerHTML = '<div class="card">' + esc(e.message) + '</div>'; }
}
async function guideGridPage() {
  loading();
  const request = guideState.start || Math.floor(Date.now()/1800000)*1800;
  try {
    const d = await api('/api/guide/grid?start=' + request);
    if (page !== 'guide' || guideState.mode !== 'grid') return;
    guideState.start = d.start;
    const dates = [...Array(8).keys()].map(i => '<option value="' + i + '">' + (i === 0 ? 'Today' : i === 1 ? 'Tomorrow' : day(Date.now()/1000+i*86400)) + '</option>').join('');
    const slots = Math.max(1, Math.round(d.span / 1800));
    const times = [...Array(slots).keys()].map(i => '<span style="left:' + (100*i/slots) + '%">' + hm(d.start + i*d.span/slots) + '</span>').join('');
    const nowLine = d.now >= d.start && d.now < d.start + d.span ? '<i class="epg-now" style="left:' + (100*(d.now-d.start)/d.span) + '%"></i>' : '';
    main.innerHTML = '<div class="guide-bar"><button class="btn small" id="epgPrev">&#9664; Earlier</button>' +
      '<button class="btn small" id="epgNow">Now</button><button class="btn small" id="epgNext">Later &#9654;</button>' +
      '<select id="gridDay" aria-label="Day">' + dates + '</select>' +
      '<button class="btn small" id="channelList">Channel list and search</button>' + filterBar() + '</div>' +
      '<div class="epg-scroll"><div class="epg-grid"><div class="epg-row epg-times"><div class="epg-channel">' + esc(day(d.start)) + '</div>' +
      '<div class="epg-track">' + times + '</div></div>' + d.channels.map((c, ci) => (guideState.favs && !c.favourite) ||
        (guideState.kind !== 'all' && !c.events.some(kindMatch)) ? '' :
        '<div class="epg-row"><div class="epg-channel" title="' + esc(c.number + ' ' + c.name) + '">' +
        (c.icon ? '<img src="' + esc(c.icon) + '" alt=""><b>' + esc(c.number) + '</b>' : '<b>' + esc(c.number) + '</b><span>' + esc(c.name) + '</span>') +
        '</div><div class="epg-track">' + nowLine +
        c.events.map((e, ei) => {
          const left = Math.max(0, (e.start-d.start)/d.span*100), right = Math.min(100, (e.stop-d.start)/d.span*100);
          return right <= left ? '' : '<button class="epg-event' + (e.start <= d.now && d.now < e.stop ? ' current' : '') + (kindMatch(e) ? '' : ' dim') +
            '" data-cell="' + ci + ':' + ei + '" title="' + esc(e.title) + '" style="left:' + left + '%;width:calc(' + (right-left) + '% - 4px)">' +
            '<b>' + esc(e.title) + '</b><small>' + hm(e.start) + '–' + hm(e.stop) + '</small>' + (e.rec ? '<i class="dot"></i>' : '') + '</button>';
        }).join('') + '</div></div>').join('') + '</div></div>' +
      (guideState.favs && !d.channels.some(c => c.favourite) ? '<div class="card">No favourite channels yet. Star them under On now, or in a programme\'s details.</div>' : '');
    bindFilters(guidePage);
    $('gridDay').value = Math.max(0, Math.round((new Date(d.start*1000).setHours(0,0,0,0)-new Date().setHours(0,0,0,0))/86400000));
    $('gridDay').onchange = () => { const at = new Date(d.start*1000), date = new Date(); date.setDate(date.getDate()+Number($('gridDay').value)); date.setHours(at.getHours(),at.getMinutes(),0,0); guideState.start = Math.max(Math.floor(Date.now()/1800000)*1800, date.getTime()/1000); guidePage(); };
    $('epgPrev').disabled = d.start-d.span < Math.floor(Date.now()/1800000)*1800;
    $('epgNext').disabled = d.start+d.span > Date.now()/1000+8*86400;
    $('epgPrev').onclick = () => { guideState.start = d.start-d.span; guidePage(); };
    $('epgNext').onclick = () => { guideState.start = d.start+d.span; guidePage(); };
    $('epgNow').onclick = () => { guideState.start = 0; guidePage(); };
    $('channelList').onclick = () => { guideState.mode = 'list'; guidePage(); };
    main.querySelectorAll('[data-cell]').forEach(b => b.onclick = () => {
      const [ci, ei] = b.dataset.cell.split(':').map(Number);
      showEvent(d.channels[ci].events[ei], d.channels[ci]);
    });
  } catch(e) { failed(e); }
}

function eventCard(e, i, now, showChannel) {
  const on = e.start <= now && now < e.stop;
  return '<button class="card event-row" data-event="' + i + '"><div class="title">' + (e.rec ? '<span class="rec"></span>' : '') + esc(e.title) + '</div>' +
    '<div class="muted">' + (showChannel ? esc(e.channel_name) + ' · ' + day(e.start) + ' ' : '') + hm(e.start) + '–' + hm(e.stop) +
    (e.episode ? ' · ' + esc(e.episode) : '') + (e.subtitle ? ' · ' + esc(e.subtitle) : '') + '</div>' + (on ? progress(e, now) : '') + '</button>';
}

function showEvent(e, c) {
  const now = Date.now() / 1000, on = e.start <= now && now < e.stop;
  // The channel logo (or number) shows first; the show's picture replaces it only once it has loaded.
  const pic = '<div class="sheet-pic" id="sheetPic">' + (c && c.icon ? '<img src="' + esc(c.icon) + '" alt="">' : '<b>' + esc(c ? c.number : '') + '</b><span>' + esc(e.channel_name) + '</span>') + '</div>';
  const episode = [e.episode, e.subtitle].filter(Boolean).join(' · ');
  openSheet(pic + '<div class="sheet-text"><div class="sheet-title">' + esc(e.title) +
    (e.rec ? '<span class="badge rec">RECORDING</span>' : on ? '<span class="badge">ON NOW</span>' : '') + '</div>' +
    (episode ? '<div class="sheet-episode">' + esc(episode) + '</div>' : '') + (on ? progress(e, now) : '') +
    (e.desc ? '<div class="desc">' + esc(e.desc) + '</div>' : '') +
    '<div class="sheet-when"><b>' + esc(e.channel_name) + '</b> · ' + day(e.start) + ' ' + hm(e.start) + '–' + hm(e.stop) + ' (' + length(e.start, e.stop) + ')</div>' +
    '<div id="sheetArt"></div>' +
    '<div class="actions">' + (on ? '<button class="btn hot small" data-watch="' + e.channel + '">&#9655; Watch on TV</button>' +
      hereButton('channels', e.channel, e.channel_name) + vlcButton('channel', e.channel, e.channel_name) : '') +
    '<button class="btn small" data-rec="' + e.channel + ':' + e.id + '">&#9679; Record</button>' +
    '<button class="btn small" data-series="' + e.channel + ':' + e.id + '">Record series</button>' +
    (c ? starButton(Object.assign({}, c, { favourite: c.favourite || isFavourite(c.uuid) })) : '') + '</div></div>');
  // The guide's own picture wins when it loads; otherwise TMDB's backdrop, then its poster.
  const box = $('sheetPic');
  let own = 'none', art = [];
  const paint = url => { if ($('sheetPic') === box) { box.innerHTML = ''; box.style.backgroundImage = 'url("' + url + '")'; } };
  const tryArt = () => {
    if (own === 'pending' || own === 'shown' || !art.length) return;
    const url = art.shift(), img = new Image();
    img.onload = () => { if (own !== 'shown') paint(url); };
    img.onerror = tryArt;
    img.src = url;
  };
  if (/^\/api\/img\/\d+$/.test(e.image || '')) {
    own = 'pending';
    const img = new Image();
    img.onload = () => { own = 'shown'; paint(e.image); };
    img.onerror = () => { own = 'failed'; tryArt(); };
    img.src = e.image;
  }
  showArt(e.title, e.kind, box, pics => { art = pics; tryArt(); }, !e.desc);
}
function showArt(title, kind, box, picture, overview) {
  artFor(title, kind).then(a => {
    if (!a || $('sheetPic') !== box) return;
    picture([a.backdrop, a.poster].filter(Boolean));
    $('sheetArt').innerHTML = '<div class="art-info">' + [a.score != null ? '&#9733; ' + esc(a.score) : '', esc(a.year),
      '<a href="' + esc(a.link) + '" target="_blank" rel="noopener noreferrer">' + esc(a.title) + ' on TMDB</a>'].filter(Boolean).join(' · ') + '</div>' +
      (overview && a.overview ? '<div class="desc">' + esc(a.overview) + '</div>' : '') + '<div class="notice">Pictures and details from TMDB.</div>';
  });
}

/* ---------- Recordings ---------- */
async function recordingsPage() {
  loading();
  try {
    const d = await api('/api/recordings');
    if (page !== 'recordings') return;
    const tabs = [['finished', 'Recorded (' + d.finished.length + ')'], ['upcoming', 'Scheduled (' + d.upcoming.length + ')'], ['series', 'Series (' + d.series.length + ')']];
    let html = '<div class="tabs">' + tabs.map(t => '<button data-tab="' + t[0] + '" class="' + (t[0] === recTab ? 'on' : '') + '">' + t[1] + '</button>').join('') + '</div>';
    if (recTab === 'finished') {
      html += (d.disk ? '<p class="muted">' + size(d.disk.free) + ' free of ' + size(d.disk.total) + '</p>' : '') +
        '<div class="tabs"><button data-view="show" class="' + (recView === 'show' ? 'on' : '') + '">By show</button>' +
        '<button data-view="date" class="' + (recView === 'date' ? 'on' : '') + '">Newest first</button></div>';
      if (!d.finished.length) html += '<div class="card">No recordings yet.</div>';
      else if (recView === 'date') html += d.finished.map(r => recordingCard(r, true)).join('');
      else {
        const groups = new Map();
        for (const r of d.finished) { const k = r.title.toLowerCase(); if (!groups.has(k)) groups.set(k, []); groups.get(k).push(r); }
        html += [...groups.values()].map(list => list.length === 1 ? recordingCard(list[0], true) :
          '<details class="card group"><summary class="row"><div class="poster" data-art="' + esc(list[0].kind) + '|' + encodeURIComponent(list[0].title) + '"></div>' +
          '<div class="grow"><div class="title">' + (list.some(r => r.recording) ? '<span class="rec"></span>' : '') + esc(list[0].title) + '</div>' +
          '<div class="muted">' + list.length + ' recordings · ' + size(list.reduce((a, r) => a + r.size, 0)) + ' · newest ' + day(list[0].start) + '</div></div></summary>' +
          list.map(r => recordingCard(r, false)).join('') + '</details>').join('');
      }
    } else if (recTab === 'upcoming') {
      html += d.upcoming.map(r => '<div class="card row"><div class="grow"><div class="title">' + esc(r.title) + '</div><div class="muted">' + day(r.start) + ' ' +
        hm(r.start) + '–' + hm(r.stop) + ' · ' + esc(r.channel_name) + '</div></div><button class="btn small danger" data-cancel="' + r.uuid + '">Cancel</button></div>').join('') ||
        '<div class="card">Nothing scheduled. Find something in the guide.</div>';
    } else {
      html += d.series.map(r => '<div class="card row"><div class="grow"><div class="title">' + esc(r.name) + '</div><div class="muted">' + esc(r.channel_name) +
        (r.enabled ? '' : ' · paused') + '</div></div><button class="btn small danger" data-unseries="' + r.uuid + '">Delete</button></div>').join('') ||
        '<div class="card">No series recordings.</div>';
    }
    main.innerHTML = html;
    main.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { recTab = b.dataset.tab; recordingsPage(); });
    main.querySelectorAll('[data-view]').forEach(b => b.onclick = () => { recView = b.dataset.view; recordingsPage(); });
    bindCommon();
    fillPosters();
  } catch (e) { failed(e); }
}

function recordingCard(r, poster) {
  const watched = r.position && r.duration ? '<div class="watched" title="Watched ' + clock(r.position) + '"><i style="width:' + Math.min(100, 100 * r.position / r.duration) + '%"></i></div>' : '';
  return '<details class="card"><summary class="row">' + (poster ? '<div class="poster" data-art="' + esc(r.kind) + '|' + encodeURIComponent(r.title) + '"></div>' : '') +
    '<div class="grow"><div class="title">' + (r.recording ? '<span class="rec"></span>' : '') + esc(r.title) + '</div>' +
    '<div class="muted">' + esc([r.episode, r.subtitle].filter(Boolean).join(' · ')) + '</div><div class="muted">' + day(r.start) + ' ' + hm(r.start) +
    ' · ' + esc(r.channel_name) + ' · ' + (r.duration ? length(0, r.duration) : 'Length unavailable') + (r.size ? ' · ' + size(r.size) : '') + (r.recording ? ' · recording now' : '') +
    (r.problem ? ' · ' + esc(r.problem) : '') + '</div>' + watched + '</div></summary>' + (r.desc ? '<div class="desc">' + esc(r.desc) + '</div>' : '') +
    '<div class="actions"><button class="btn hot small" data-play="' + r.uuid + '">&#9655; Play on TV</button>' +
    hereButton('recordings', r.uuid, r.title, r.recording ? 0 : r.duration, r.position) + vlcButton('recording', r.uuid, r.title) +
    '<a class="btn small" href="/media/recordings/' + r.uuid + '.ts?download=1">Download</a>' +
    '<button class="btn small danger" data-delete="' + r.uuid + '">Delete</button></div></details>';
}

/* ---------- Settings ---------- */
const settingsOpen = new Set(['box']);
let cpuTimer = null, cpuHistory = [], cpuHistoryAt = 0;
async function cpuWatch() {
  clearTimeout(cpuTimer);
  if (page !== 'settings' || !$('cpuCard')) return;
  try {
    const full = Date.now() - cpuHistoryAt > 60000;
    const c = await api('/api/cpu' + (full ? '?history=1' : ''));
    if (full) { cpuHistory = c.history || []; cpuHistoryAt = Date.now(); }
    if ($('cpuCard')) $('cpuCard').innerHTML = cpuCard(c);
  } catch (e) {}
  cpuTimer = setTimeout(cpuWatch, 5000);
}
function cpuCard(c) {
  if (!c.available) return '<span class="muted">This box does not report its processor use.</span>';
  const now = c.busy === null ? '…' : c.busy + '%';
  const low = c.nice ? ' · ' + c.nice + '% of it low-priority work, such as converting video for a browser' : '';
  return '<div class="title">' + now + ' in use</div><div class="bar"><i style="width:' + (c.busy || 0) + '%"></i></div>' +
    '<div class="muted">' + esc('Both cores, over the last few seconds' + low) + '</div>' + cpuGraph(cpuHistory, c.now);
}
// The last 24 hours, one reading every 30 seconds: total use, with low-priority work beneath.
function cpuGraph(history, now) {
  if (history.length < 2) return '<p class="muted">The 24-hour graph fills in as readings arrive, every 30 seconds.</p>';
  const W = 600, H = 90, from = now - 86400, x = t => ((t - from) / 86400 * W).toFixed(1), y = v => (H - v / 100 * H).toFixed(1);
  const line = (i) => { let d = '', last = 0;
    for (const p of history) { d += (p[0] - last > 90 ? 'M' : 'L') + x(p[0]) + ' ' + y(p[i]) + ' '; last = p[0]; }
    return d; };
  const hours = [0, 6, 12, 18, 24].map(h => '<text x="' + (h / 24 * W).toFixed(0) + '" y="' + (H + 14) + '" text-anchor="' + (h === 0 ? 'start' : h === 24 ? 'end' : 'middle') + '">' +
    (h === 24 ? 'now' : '−' + (24 - h) + ' h') + '</text>').join('');
  const peak = Math.max(...history.map(p => p[1]));
  const mean = Math.round(history.reduce((a, p) => a + p[1], 0) / history.length);
  return '<svg class="cpu-graph" viewBox="0 0 ' + W + ' ' + (H + 18) + '" role="img" aria-label="Processor use over the last 24 hours">' +
    '<line x1="0" x2="' + W + '" y1="' + y(50) + '" y2="' + y(50) + '" class="grid"/><line x1="0" x2="' + W + '" y1="' + H + '" y2="' + H + '" class="grid"/>' +
    '<path d="' + line(2) + '" class="low"/><path d="' + line(1) + '" class="all"/>' + hours + '</svg>' +
    '<div class="muted">Last 24 hours: average ' + mean + '%, peak ' + peak + '%. The lower line is low-priority work. Readings restart when the box restarts.</div>';
}
function settingsSection(id, title, content, lazy) {
  return '<details class="settings-section" data-section="' + id + '"' + (settingsOpen.has(id) ? ' open' : '') +
    (lazy ? ' data-load="' + lazy + '"' : '') + '><summary>' + esc(title) + '<span class="settings-chevron" aria-hidden="true">&#9656;</span></summary><div class="settings-content" id="settings-' + id + '">' + content + '</div></details>';
}
function settingsOptions(choices, selected) {
  return choices.map((c, i) => '<option value="' + i + '"' + (JSON.stringify(c.value) === JSON.stringify(selected) ? ' selected' : '') + (c.disabled ? ' disabled' : '') + '>' + esc(c.name) + '</option>').join('');
}
function settingField(label, control) { return '<label class="setting-field">' + esc(label) + control + '</label>'; }
function settingCheck(id, label, checked) {
  return '<label class="setting-check"><input type="checkbox" id="' + id + '"' + (checked ? ' checked' : '') + '>' + esc(label) + '</label>';
}
async function saveSettings(section, body, button, reload) {
  if (button) button.disabled = true;
  try {
    const r = await api('/api/settings/' + section, body);
    if (!r.ok) throw new Error(r.message || 'The change was refused.');
    toast(r.message || 'Settings saved');
    if (section === 'channels') channelsCache = null;
    if (reload !== false) await loadSettingsSection(section === 'wifi' ? 'network' : section);
    return true;
  } catch (e) { toast(e.message); return false; }
  finally { if (button) button.disabled = false; }
}
async function loadSettingsSection(section) {
  const root = $('settings-' + section);
  if (!root || page !== 'settings') return;
  const request = {};
  root.request = request;
  root.innerHTML = '<p class="muted">Loading…</p>';
  try {
    const s = await api('/api/settings/' + (section === 'audio' ? 'live' : section));
    if (page !== 'settings' || $('settings-' + section) !== root || root.request !== request) return;
    renderSettingsSection(section, s, root);
  } catch (e) {
    if (page === 'settings' && $('settings-' + section) === root && root.request === request) {
      root.innerHTML = '<p class="muted">' + esc(e.message) + '</p><button class="btn small" data-retry>Retry</button>';
      root.querySelector('[data-retry]').onclick = () => loadSettingsSection(section);
    }
  }
}
function renderSettingsSection(section, s, root) {
  if (section === 'live') {
    root.innerHTML = '<form id="liveForm">' +
      settingField('Buffer size (GB; leave blank for the default 4 hours)', '<input id="bufferGb" type="number" min="1" max="' + s.maximum_gb + '" step="1" value="' + (s.timeshift_gb || '') + '">') +
      '<p class="muted">Available buffer limit: ' + s.maximum_gb + ' GB. Recording space is checked again when saving.</p>' +
      settingCheck('menuOverlay', 'Show the menu over Live TV', s.menu_overlay) +
      settingCheck('resumeChannel', 'Resume the last channel after reboot', s.resume) +
      settingCheck('continuousBuffer', 'Keep the last channel buffering in standby and during recording playback', s.timeshift_continuous) +
      '<p class="muted">When off, buffering starts after choosing a channel and stops in standby or recording playback.</p><button class="btn small">Save Live TV settings</button></form>';
    $('liveForm').onsubmit = e => { e.preventDefault(); saveSettings('live', {timeshift_gb: $('bufferGb').value === '' ? null : Number($('bufferGb').value),
      menu_overlay: $('menuOverlay').checked, resume: $('resumeChannel').checked, timeshift_continuous: $('continuousBuffer').checked}, e.submitter); };
  } else if (section === 'audio') {
    root.innerHTML = '<form id="audioForm">' + settingField('HDMI audio', '<select id="audioMode"><option value="pcm"' + (s.hdmi_audio === 'pcm' ? ' selected' : '') + '>PCM</option><option value="dolby"' + (s.hdmi_audio === 'dolby' ? ' selected' : '') + '>Dolby Passthrough</option></select>') +
      '<p class="muted">PCM uses DVR volume. With Dolby Passthrough, use the TV or receiver volume controls.</p><button class="btn small">Save audio settings</button></form>';
    $('audioForm').onsubmit = async e => { e.preventDefault(); if (await saveSettings('live', {hdmi_audio: $('audioMode').value}, e.submitter, false)) loadSettingsSection('audio'); };
  } else if (section === 'airplay') {
    const states = {off: 'Off', missing: 'Not installed on this box', starting: 'Starting', failed: 'Could not start' + (s.error ? ' (' + s.error + ')' : '') + '; retrying',
                    ready: 'Ready', mirroring: 'Mirroring from ' + s.device};
    root.innerHTML = '<form id="airplayForm"><p class="muted">Status: ' + esc(states[s.state] || s.state) +
      '. Phones list this box as <b>' + esc(s.name) + '</b> (the name chosen during setup).</p>' +
      (s.code ? '<p>Code for the phone: <b class="airplay-code">' + esc(s.code) + '</b> (also on the TV)</p>' : '') +
      settingCheck('airplayOn', 'AirPlay screen mirroring from iPhone, iPad or Mac', s.enabled) +
      settingCheck('airplayPin', 'Ask a new phone for a code shown on the TV', s.pin) +
      settingField('Picture', '<select id="airplayPicture">' + s.pictures.map(p => '<option value="' + esc(p.id) + '"' + (p.id === s.picture ? ' selected' : '') + '>' + esc(p.name) + '</option>').join('') + '</select>') +
      settingField('Sound delay (ms; + later, - earlier)', '<input id="airplayDelay" type="number" min="' + (-s.delay_max) + '" max="' + s.delay_max + '" step="' + s.delay_step + '" value="' + s.audio_delay_ms + '">') +
      '<p class="muted">Low delay suits good Wi-Fi; Smooth hides stutter on weak Wi-Fi. Change the sound delay only if lips and sound do not match.</p><button class="btn small">Save AirPlay settings</button></form>' +
      '<div id="airplayPaired"><p class="muted">Paired phones (typed a code): ' + (s.paired || []).length +
      ((s.paired || []).length ? ' &mdash; ' + (s.paired || []).map(p => esc(p.name || 'Phone paired before names were kept') + (p.model ? ' (' + esc(p.model) + ')' : '')).join(', ') : '') + '</p>' +
      ((s.paired || []).length ? '<button class="btn small" id="airplayForget">Forget paired phones</button>' : '') + '</div>';
    if ($('airplayForget')) $('airplayForget').onclick = async e => {
      if (!window.confirm('Forget all paired phones? Each one must type a new code shown on the TV next time.')) return;
      if (await saveSettings('airplay', {forget_paired: true}, e.target, false)) loadSettingsSection('airplay'); };
    $('airplayForm').onsubmit = e => { e.preventDefault(); saveSettings('airplay', {airplay_enabled: $('airplayOn').checked, airplay_pin: $('airplayPin').checked,
      airplay_picture: $('airplayPicture').value, airplay_audio_delay_ms: Math.round(Number($('airplayDelay').value) || 0)}, e.submitter); };
  } else if (section === 'channels') {
    root.innerHTML = '<p class="muted">Choose the channels shown in Live TV and the guide. Disabling the current channel stops its playback.</p>' +
      s.channels.map(c => '<label class="setting-check"><input type="checkbox" data-channel="' + c.uuid + '"' + (c.enabled ? ' checked' : '') + '>' + esc(c.number + ' ' + c.name) + '</label>').join('') +
      '<div class="actions"><button class="btn small" data-scan="scan">Rescan channels</button><button class="btn small" data-scan-refresh>Refresh scan status</button></div>' +
      (s.scan ? '<p role="status">' + esc([s.scan.heading, s.scan.message, s.scan.total ? s.scan.current + ' / ' + s.scan.total : ''].filter(Boolean).join(' · ')) + '</p>' +
        (s.scan.state === 'running' ? '<button class="btn small" data-scan="scan-stop">Stop scan</button>' :
         s.scan.state === 'complete' ? '<button class="btn small" data-scan="scan-done">Done</button>' :
         s.scan.state === 'error' ? '<button class="btn small" data-scan="scan-retry">Retry scan</button> <button class="btn small" data-scan="scan-keep">Save found channels and exit</button>' : '') : '');
    root.querySelectorAll('[data-channel]').forEach(b => b.onchange = async () => {
      const enabled = b.checked;
      if (!await saveSettings('channels', {action:'enable', uuid:b.dataset.channel, enabled}, b, false)) b.checked = !enabled;
    });
    root.querySelector('[data-scan-refresh]').onclick = () => loadSettingsSection('channels');
    root.querySelectorAll('[data-scan]').forEach(b => b.onclick = () => {
      if (b.dataset.scan === 'scan' && !confirm('Rescan channels? Live TV stops. Scanning is refused while a recording is active or starts within 10 minutes.')) return;
      saveSettings('channels', {action:b.dataset.scan, confirm:true}, b);
    });
  } else if (section === 'epg') {
    const load = s.feed_load || {state:'idle',message:''};
    const loading = load.state === 'loading';
    const customDraft = ['loading','error'].includes(load.state) && load.url;
    const preset = s.feeds.find(f => f.url === s.config.url);
    const custom = !!customDraft || !!(s.config.url && !preset);
    const feedChoices = [{name:'Select a feed',value:''}].concat(s.feeds.map(f => ({name:f.name,value:f.id})), [{name:'Custom XMLTV URL',value:'custom'}]);
    const feed = custom ? 'custom' : (preset || {}).id || '';
    const modes = s.modes.map(m => ({name:m.name,value:m.id}));
    const intervals = [6,12,24].map(h => ({name:h + ' hours',value:h}));
    const sources = [{name:'Automatic number/name match',value:null},{name:'No XMLTV',value:''}].concat(Object.entries(s.catalogue).map(([id,names]) => ({name:names.join(' / ') + ' (' + id + ')',value:id})));
    for (const id of new Set(Object.values(s.config.mapping))) {
      if (id && !sources.some(source => source.value === id)) sources.push({name:'Unavailable in this feed: ' + id,value:id,disabled:true});
    }
    root.innerHTML = '<form id="epgForm"><div class="setting-field"><label for="epgFeed">EPG feed</label><div class="epg-feed-row"><select id="epgFeed">' + settingsOptions(feedChoices, feed) + '</select>' +
      '<button class="btn small" type="button" id="epgCustom" aria-controls="epgCustomFields" aria-expanded="' + custom + '">Custom URL</button></div></div>' +
      '<div id="epgCustomFields"' + (custom ? '' : ' hidden') + '>' +
      settingField('XMLTV feed URL', '<input id="epgUrl" type="url" maxlength="2048" placeholder="https://example.org/guide.xml.gz" autocomplete="off" spellcheck="false" value="' + esc(customDraft || (custom ? s.config.url : '')) + '"' + (custom ? ' required' : ' disabled') + '>') +
      '<p class="muted">Use a direct HTTP or HTTPS link to an XMLTV file (.xml or gzip). The DVR must be able to reach it. Loading checks the feed before replacing your current selection.</p>' +
      '<button class="btn small" type="button" id="epgLoad">Load feed</button></div>' +
      settingField('Guide source', '<select id="epgMode">' + settingsOptions(modes, s.config.mode) + '</select>') +
      settingField('Refresh interval', '<select id="epgHours">' + settingsOptions(intervals, s.config.hours) + '</select>') +
      '<p class="muted">XMLTV only disables aerial guide updates. Changing feed clears manual channel mappings.</p><button class="btn small">Save EPG settings</button></form>' +
      '<p role="status" id="epgLoadStatus">' + esc(load.message) + '</p><p role="status">' + esc(s.status.message || '') + '</p>' +
      '<div class="actions"><button class="btn small" id="epgRefresh">Refresh EPG now</button><button class="btn small" id="epgStatusRefresh">Refresh status and channels</button></div>' +
      '<h3>Channel mapping</h3><p class="muted">Custom feeds load their channel list before selection. Automatic matching uses channel numbers and names; choose a feed channel below if needed. Each mapping is saved separately. Aerial EPG only keeps XMLTV disabled.</p>' +
      s.channels.map(c => settingField(c.name, '<select data-mapping="' + c.uuid + '">' + settingsOptions(sources, Object.prototype.hasOwnProperty.call(s.config.mapping,c.uuid) ? s.config.mapping[c.uuid] : null) + '</select>')).join('');
    const useCustom = () => feedChoices[$('epgFeed').value].value === 'custom';
    const updateFeedInput = () => {
      const enabled = useCustom();
      $('epgCustomFields').hidden = !enabled;
      $('epgUrl').disabled = !enabled;
      $('epgUrl').required = enabled;
      $('epgCustom').setAttribute('aria-expanded', String(enabled));
    };
    $('epgCustom').onclick = () => { $('epgFeed').value = String(feedChoices.length - 1); updateFeedInput(); $('epgUrl').focus(); };
    $('epgFeed').onchange = updateFeedInput;
    const loadFeed = button => {
      if (!$('epgUrl').reportValidity()) return;
      return saveSettings('epg', {action:'load',url:$('epgUrl').value.trim(),mode:modes[$('epgMode').value].value,hours:intervals[$('epgHours').value].value}, button);
    };
    $('epgLoad').onclick = e => loadFeed(e.target);
    $('epgForm').onsubmit = e => {
      e.preventDefault(); const body = {mode:modes[$('epgMode').value].value, hours:intervals[$('epgHours').value].value};
      if (useCustom()) {
        if ($('epgUrl').value.trim() !== s.config.url) { loadFeed(e.submitter); return; }
      } else if (feedChoices[$('epgFeed').value].value) body.feed = feedChoices[$('epgFeed').value].value;
      saveSettings('epg', body, e.submitter);
    };
    $('epgRefresh').onclick = e => saveSettings('epg', {action:'refresh'}, e.target);
    $('epgStatusRefresh').onclick = () => loadSettingsSection('epg');
    root.querySelectorAll('[data-mapping]').forEach(b => b.onchange = async () => {
      if (!await saveSettings('epg', {channel:b.dataset.mapping, source:sources[b.value].value}, b, false)) {
        b.value = sources.findIndex(x => x.value === (Object.prototype.hasOwnProperty.call(s.config.mapping,b.dataset.mapping) ? s.config.mapping[b.dataset.mapping] : null));
      } else s.config.mapping[b.dataset.mapping] = sources[b.value].value;
    });
    if (loading) {
      root.querySelectorAll('input,select,button').forEach(field => { if (field.id !== 'epgStatusRefresh') field.disabled = true; });
      pollEpgFeed(root, load.id);
    }
  } else if (section === 'recording') {
    root.innerHTML = '<p class="muted">Default DVR profile. Changes apply to recordings using this profile.</p>' + s.fields.map((f, i) =>
      f.choices.length ? '<form data-recording="' + i + '">' + settingField(f.name, '<select>' + settingsOptions(f.choices, f.value) + '</select>') +
        '<button class="btn small">Save</button></form>' : '<p class="muted">' + esc(f.name) + ': unavailable in this backend version.</p>').join('');
    root.querySelectorAll('[data-recording]').forEach(form => form.onsubmit = e => {
      e.preventDefault(); const f = s.fields[form.dataset.recording];
      saveSettings('recording', {[f.id]:f.choices[form.querySelector('select').value].value}, e.submitter);
    });
  } else if (section === 'network') {
    root.innerHTML = '<p class="muted">Saving network settings can disconnect this page. Reconnect at the new address. Ethernet is preferred when connected.</p>' +
      ['ethernet','wifi'].filter(n => n !== 'wifi' || s.wifi.hardware).map(n => {
        const v = s.saved[n] || {}, live = s.live[n] || {}, dns = v.dns || [];
        return '<form data-network="' + n + '"><h3>' + (n === 'wifi' ? 'Wi-Fi address' : 'Ethernet') + '</h3><p class="muted">Current address: ' + esc(live.address || 'Not connected') + '</p>' +
          settingField('Addressing', '<select name="mode"><option value="dhcp">Automatic (DHCP)</option><option value="static"' + (v.mode === 'static' ? ' selected' : '') + '>Manual (static)</option></select>') +
          [['address','IP address'],['netmask','Subnet mask'],['gateway','Gateway'],['dns0','DNS server 1'],['dns1','DNS server 2']].map(([key,label]) =>
            settingField(label, '<input name="' + key + '" inputmode="decimal" autocomplete="off" value="' + esc(key.startsWith('dns') ? dns[Number(key.slice(-1))] || '' : v[key] || '') + '">')).join('') +
          '<button class="btn small">Save and apply ' + (n === 'wifi' ? 'Wi-Fi address' : 'Ethernet') + '</button></form>';
      }).join('') + '<h3>Wi-Fi network</h3>' + (s.wifi.hardware ? '<p class="muted">' + esc([s.wifi.ssid || 'Not set up', s.wifi.state, s.wifi.message].filter(Boolean).join(' · ')) + '</p><p class="muted">Use PhoenixSetup on your PC to join another network.</p>' +
        '<div class="actions"><button class="btn small" data-wifi="import">Use network saved by the old firmware</button>' +
        (s.wifi.configured ? '<button class="btn small" data-wifi="' + (s.wifi.enabled ? 'off' : 'on') + '">Turn Wi-Fi ' + (s.wifi.enabled ? 'off' : 'on') + '</button><button class="btn small danger" data-wifi="forget">Forget network</button>' : '') + '</div>' : '<p class="muted">This box has no Wi-Fi.</p>');
    root.querySelectorAll('[data-network]').forEach(form => form.onsubmit = e => {
      e.preventDefault(); if (!confirm('Apply network settings? This page may disconnect.')) return;
      const field = name => form.elements.namedItem(name).value.trim(), value = {mode:field('mode'),dns:[field('dns0'),field('dns1')].filter(Boolean)};
      if (value.mode === 'static') for (const name of ['address','netmask','gateway']) value[name] = field(name);
      saveSettings('network', {interface:form.dataset.network,settings:value}, e.submitter);
    });
    root.querySelectorAll('[data-wifi]').forEach(b => b.onclick = () => {
      if (confirm('Change the Wi-Fi network? This page may disconnect.' + (b.dataset.wifi === 'forget' ? ' The saved network will be removed.' : '')))
        saveSettings('wifi', {action:b.dataset.wifi}, b);
    });
  } else if (section === 'video') {
    root.innerHTML = '<form id="videoForm">' + (s.available ? '' : '<p role="status">' + esc(s.message) + '</p>') +
      settingField('Watch here (in this browser)', '<select id="videoMode">' + s.modes.map(m => '<option value="' + m.id + '"' + (m.id === s.mode ? ' selected' : '') + '>' + esc(m.name) + '</option>').join('') + '</select>') +
      settingField('Converted picture quality', '<select id="videoQuality">' + s.qualities.map(m => '<option value="' + m.id + '"' + (m.id === s.quality ? ' selected' : '') + '>' + esc(m.name) + '</option>').join('') + '</select>') +
      '<p class="muted">The box repackages H.264 channels and recordings for the browser without changing the picture, starting at a clean picture so Chrome can show HD. VLC stays available. ' +
      'Converting an MPEG-2 channel is done by the box\'s processor, so it is limited to one standard-definition stream at a time. The quality sets how much of the processor it takes; ' +
      'measured on the first box while playing a recording. Recordings and the TV come first, and the player says when they are busy.</p>' +
      '<p class="muted">Watching now: ' + s.watching + '</p><button class="btn small">Save</button></form>';
    $('videoForm').onsubmit = async e => { e.preventDefault(); if (await saveSettings('video', {mode: $('videoMode').value, quality: $('videoQuality').value}, e.submitter)) loadFlags(); };
  } else if (section === 'artwork') {
    root.innerHTML = (s.configured ? '<p>A TMDB key is saved. Posters, scores and details appear in the guide and recordings.</p><button class="btn small danger" id="artForget">Remove the key</button>' :
      '<form id="artForm"><p class="muted">Get a free key from your TMDB account (Settings, API). Either the API key or the API read access token works.</p>' +
      settingField('TMDB key', '<input id="artKey" autocomplete="off" spellcheck="false" maxlength="400">') + '<button class="btn small">Check and save</button></form>') +
      '<p class="muted">Only programme titles are sent to TMDB. Pictures are saved on the recording disk. News and sport are not looked up.</p><p class="notice">' + esc(s.notice) + '</p>';
    if ($('artForm')) $('artForm').onsubmit = async e => { e.preventDefault(); if (await saveSettings('artwork', {key: $('artKey').value.trim()}, e.submitter)) loadFlags(); };
    if ($('artForget')) $('artForget').onclick = async e => { if (confirm('Remove the TMDB key?') && await saveSettings('artwork', {action: 'forget'}, e.target)) { artCache.clear(); loadFlags(); } };
  } else if (section === 'updates') {
    const actions = s.busy ? [] : [['check','Check for updates']].concat(s.phase === 'available' ? [['download','Download and verify']] : s.phase === 'ready' ? [['install','Install update and restart']] : [], s.rollback && ['confirmed','current','available','error'].includes(s.phase) ? [['rollback','Restore previous version']] : []);
    root.innerHTML = '<p>' + (s.installed ? 'Installed: Phoenix ' + esc(s.installed) : 'Installed build unavailable.') + '</p>' +
      (s.phase === 'confirmed' ? '' : '<p role="status">' + esc(s.message) + '</p>') + '<p class="muted">Updates are checked against the Phoenix publisher signature. Installation and rollback restart the box and retain recordings and settings.</p><div class="actions">' +
      actions.map(([action,label]) => '<button class="btn small" data-update="' + action + '">' + label + '</button>').join('') + '<button class="btn small" id="updateRefresh">Refresh update status</button></div>';
    root.querySelectorAll('[data-update]').forEach(b => b.onclick = () => {
      if (['install','rollback'].includes(b.dataset.update) && !confirm('Restart to ' + (b.dataset.update === 'install' ? 'install the verified update' : 'restore the previous version') + '? Keep power and the normal boot USB connected.')) return;
      saveSettings('updates', {action:b.dataset.update,confirm:true}, b);
    });
    $('updateRefresh').onclick = () => loadSettingsSection('updates');
  }
}
function pollEpgFeed(root, id) {
  setTimeout(async () => {
    if (page !== 'settings' || $('settings-epg') !== root) return;
    try {
      const next = await api('/api/settings/epg');
      if (page !== 'settings' || $('settings-epg') !== root) return;
      if (next.feed_load && next.feed_load.state === 'loading' && next.feed_load.id === id) {
        $('epgLoadStatus').textContent = next.feed_load.message;
        pollEpgFeed(root, id);
      } else renderSettingsSection('epg', next, root);
    } catch (e) {
      if (page === 'settings' && $('settings-epg') === root && $('epgLoadStatus'))
        $('epgLoadStatus').textContent = e.message + ' Use Refresh status and channels to retry.';
    }
  }, 1000);
}
function ago(t) { const s = Date.now() / 1000 - t; return s < 3600 ? 'just now' : s < 86400 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago'; }
function tunerLine(t) {
  if (t.state === 'idle') return 'Idle';
  if (t.state === 'quarantined') return 'Unavailable until the DVR restarts';
  return [t.use || 'In use', t.frequency ? t.frequency.toFixed(3) + ' MHz' : '',
    t.strength != null ? 'Signal ' + t.strength + '%' : '', t.quality != null ? 'Quality ' + t.quality + '%' : ''].filter(Boolean).join(' · ');
}
function appCard(name, about, links, elsewhere, extra) {
  const here = links[PLATFORM];
  const label = PLATFORM === 'android' ? 'Get it on Google Play' : PLATFORM === 'ios' ? 'Get it on the App Store' : 'Download';
  return '<div class="card"><div class="title">' + name + '</div><div class="muted">' + about + '</div><div class="actions">' +
    (here ? '<a class="btn hot small" href="' + esc(here) + '" target="_blank" rel="noopener">' + label + '</a>'
          : '<span class="muted">' + elsewhere + '</span>') + (extra || '') + '</div></div>';
}
function appsSection() {
  if (!REMOTE_STREAMING) return '';
  const host = esc(location.hostname);
  return '<h2>How to watch shows on this device</h2><p class="muted">Use one of the options below to watch shows directly on this device.</p>' +
    appCard('TVHClient', 'Live TV, the guide and recordings in an app. Add the server <b>' + host + '</b> with your Tvheadend user name and password.',
            STORE.tvhclient, 'For Android phones and iPhone or iPad.') +
    appCard('TVHPlayer', 'A computer app for live TV and recordings. Add the server <b>' + host + '</b> with your Tvheadend user name and password.',
            STORE.tvhplayer, 'For Windows, Mac and Linux computers.') +
    appCard('VLC', 'Plays a channel or recording when you press Watch in VLC on this site' +
            (PLATFORM === 'pc' || PLATFORM === 'linux' ? ' (open the downloaded file with VLC).' : '.') + ' The playlist has every channel.',
            STORE.vlc, '', '<a class="btn small" href="/media/playlist.m3u">Download channel playlist</a>');
}
async function settingsPage() {
  loading();
  try {
    const [s, d, t] = await Promise.all([api('/api/status'), api('/api/devices'), api('/api/themes').catch(e => ({ error: e.message }))]);
    if (page !== 'settings') return;
    const tv = s.tv.standby ? 'Standby' : s.tv.playing ? (s.tv.playing.live ? 'Watching ' : 'Playing ') + s.tv.playing.title : 'Menu';
    const used = s.disk ? (s.disk.total - s.disk.free) / s.disk.total * 100 : 0;
    const up = Math.floor(s.uptime / 86400) + ' days ' + Math.floor(s.uptime % 86400 / 3600) + ' h';
    main.innerHTML = settingsSection('box', 'Device information and power', '<div class="card"><div class="title">' + esc(s.name) + '</div><div class="muted">Version ' + esc(s.version) + ' · up ' + up + '</div>' +
      s.addresses.map(a => '<div class="muted">' + esc(a) + '</div>').join('') + '<div class="muted">TV: ' + esc(tv) + '</div>' +
      '<div class="actions"><button class="btn small" data-key="POWER">&#9211; Standby / wake</button>' +
      (s.tv.playing ? '<button class="btn small" id="stopTv">&#9632; Stop playback</button>' : '') +
      '<button class="btn small" data-power="restart">Restart</button><button class="btn small danger" data-power="power-off">Power off</button>' +
      '<a class="btn small" href="http://' + esc(location.hostname) + ':9981/" target="_blank" rel="noopener">Open Tvheadend</a></div></div>') +
      settingsSection('cpu', 'Processor', '<div class="card" id="cpuCard"><span class="muted">Reading…</span></div>') +
      (s.disk ? settingsSection('disk', 'Hard drive', '<div class="card">' + size(s.disk.free) + ' free of ' + size(s.disk.total) + '<div class="bar"><i style="width:' + used + '%"></i></div></div>') : '') +
      settingsSection('tuners', 'Tuners and streams', (s.tuners ? s.tuners.map(t => '<div class="card"><div class="title">' + esc(t.name) + '</div><div class="muted">' +
        esc(tunerLine(t)) + '</div></div>').join('') : '<div class="card">The tuner manager is not answering.</div>') +
      (s.subscriptions && s.subscriptions.length ? '<h2>Streaming now</h2>' + s.subscriptions.map(x => '<div class="card"><div class="title">' + esc(x.channel) + '</div><div class="muted">' +
        esc([x.client, x.host, x.state].filter(Boolean).join(' · ')) + '</div></div>').join('') : '')) +
      settingsSection('themes', 'Themes', themesSection(t)) +
      [['channels','Channel enable / disable and scanning'],['epg','Programme guide (EPG)'],['live','Live TV and buffer'],['recording','Scheduled recording defaults'],['audio','HDMI audio'],['airplay','AirPlay'],['video','Watching in the browser'],['artwork','Programme pictures (TMDB)'],['network','Network and Wi-Fi'],['updates','Software updates']].map(([id,title]) => settingsSection(id,title,'',id)).join('') +
      (REMOTE_STREAMING ? settingsSection('apps', 'Watch on this device', appsSection()) : '') +
      settingsSection('devices', 'Paired devices', d.devices.map(x => '<div class="card row"><div class="grow"><div class="title">' + esc(x.name) + (x.this ? ' (this device)' : '') + '</div>' +
        '<div class="muted">Paired ' + day(x.created) + ' · used ' + ago(x.seen) + '</div></div><button class="btn small danger" data-forget="' + x.id + '">Forget</button></div>').join('')) +
      '<div class="actions"><button class="btn small" id="refresh">Refresh</button></div>';
    bindCommon();
    main.querySelectorAll('[data-key]').forEach(b => b.onclick = () => { key(b.dataset.key); setTimeout(settingsPage, 1500); });
    if ($('stopTv')) $('stopTv').onclick = () => act('/api/stop', {}, () => setTimeout(settingsPage, 1500));
    $('refresh').onclick = settingsPage;
    cpuWatch();
    main.querySelectorAll('[data-section]').forEach(details => {
      details.ontoggle = () => {
        if (details.open) {
          settingsOpen.add(details.dataset.section);
          if (details.dataset.load && !$('settings-' + details.dataset.section).innerHTML) loadSettingsSection(details.dataset.load);
        } else settingsOpen.delete(details.dataset.section);
      };
      if (details.open && details.dataset.load) loadSettingsSection(details.dataset.load);
    });
    main.querySelectorAll('[data-power]').forEach(b => b.onclick = () => {
      if (confirm(b.dataset.power === 'restart' ? 'Restart the DVR? Live TV and active recordings stop until it returns.' :
          'Power off the DVR? Recordings and guide updates stop. You must switch the box on again at the wall.'))
        saveSettings('power', {action:b.dataset.power,confirm:true}, b, false);
    });
    bindThemes();
    main.querySelectorAll('[data-forget]').forEach(b => b.onclick = () => {
      const self = d.devices.find(x => x.id === b.dataset.forget && x.this);
      if (!confirm(self ? 'Forget this device? You will need a new code from the TV to use it again.' : 'Forget this device?')) return;
      act('/api/devices/forget', { id: b.dataset.forget }, () => self ? showPairing() : settingsPage());
    });
  } catch (e) { failed(e); }
}

/* ---------- Themes (TV menu look) ---------- */
function themesSection(t) {
  if (t.error) return '<h2>TV and web themes</h2><div class="card muted">' + esc(t.error) + '</div>';
  return '<h2>TV and web themes</h2>' + t.themes.map(x => '<div data-theme-card="' + esc(x.id) + '" class="card theme' + (x.current ? ' current' : '') + '">' +
      (x.preview ? '<img class="preview" src="/api/themes/preview/' + esc(x.id) + '.png" alt="">' : '') +
      '<div class="title">' + esc(x.name) + ' <span data-theme-current="' + esc(x.id) + '" class="tag' + (x.current ? '' : ' hide') + '">In use</span></div>' +
      '<div class="muted">' + esc(x.description) + '</div>' +
      '<div class="muted">' + esc([x.author && 'By ' + x.author, x.version && 'Version ' + x.version, !x.builtin && x.licence].filter(Boolean).join(' · ')) + '</div>' +
      '<div class="actions"><button class="btn small' + (x.current ? ' hide' : '') + '" data-theme="' + esc(x.id) + '">Use theme</button>' +
      (x.builtin ? '' : '<button class="btn small danger" data-untheme="' + esc(x.id) + '">Delete</button>') + '</div></div>').join('') +
    '<div class="card"><div class="title">Add a theme</div>' +
    '<div class="muted">Upload a theme .zip made for Phoenix. It holds a theme.json with the colours, and can add images, fonts and a theme.css.</div>' +
    '<div class="actions"><label class="btn small">Choose .zip<input type="file" id="themeFile" accept=".zip,application/zip" hidden></label>' +
    '<a class="btn small" href="/api/themes/template.json" download="theme.json">Starter theme.json</a></div>' +
    '<p class="muted" id="themeNote"></p></div>';
}
function bindThemes() {
  main.querySelectorAll('[data-theme]').forEach(b => b.onclick = () => act('/api/themes/apply', { id: b.dataset.theme }, async () => { await refreshWebTheme(true); settingsPage(); }));
  main.querySelectorAll('[data-untheme]').forEach(b => b.onclick = () => {
    if (confirm('Delete this theme from the box?')) act('/api/themes/delete', { id: b.dataset.untheme }, settingsPage);
  });
  const file = $('themeFile');
  if (!file) return;
  file.onchange = () => {
    const f = file.files[0];
    if (!f) return;
    if (f.size > 8 * 1024 * 1024) { $('themeNote').textContent = 'That file is too large (8 MB at most).'; return; }
    $('themeNote').textContent = 'Uploading ' + f.name + '…';
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/themes/upload', true);
    xhr.setRequestHeader('Content-Type', 'application/zip'); xhr.setRequestHeader('X-Phoenix', '1');
    xhr.timeout = 60000;
    xhr.onload = () => {
      let r = {}; try { r = JSON.parse(xhr.responseText); } catch (e) {}
      if (xhr.status === 200 && r.ok) { toast(r.message); settingsPage(); }
      else $('themeNote').textContent = r.message || ('Upload failed (error ' + xhr.status + ').');
    };
    xhr.onerror = xhr.ontimeout = () => { $('themeNote').textContent = 'The box is not answering.'; };
    xhr.send(f);
  };
}

/* ---------- Shared buttons ---------- */
function bindCommon(root) {
  root = root || main;
  root.querySelectorAll('[data-watch]').forEach(b => b.onclick = () => act('/api/watch', { channel: b.dataset.watch }, refreshTv));
  root.querySelectorAll('[data-play]').forEach(b => b.onclick = () => act('/api/watch', { recording: b.dataset.play }, refreshTv));
  root.querySelectorAll('[data-rec],[data-series]').forEach(b => b.onclick = () => {
    const [channel, event] = (b.dataset.rec || b.dataset.series).split(':');
    act('/api/record', { channel, event: +event, series: !!b.dataset.series }, () => { b.disabled = true; });
  });
  root.querySelectorAll('[data-here]').forEach(b => b.onclick = () => {
    const [kind, uuid, duration, position, title] = b.dataset.here.split('|');
    openPlayer(kind, uuid, decodeURIComponent(title || ''), +duration, +position);
  });
  root.querySelectorAll('[data-fav]').forEach(b => b.onclick = async (e) => {
    if (e && e.preventDefault) { e.preventDefault(); e.stopPropagation(); }
    const on = !(b.classList && b.classList.contains ? b.classList.contains('on') : false);
    try {
      await api('/api/favourite', { channel: b.dataset.fav, favourite: on });
      const c = (channelsCache || []).find(x => x.uuid === b.dataset.fav); if (c) c.favourite = on;
      if (b.classList && b.classList.toggle) b.classList.toggle('on', on);
      b.innerHTML = on ? '&#9733;' : '&#9734;';
      if (b.setAttribute) b.setAttribute('aria-pressed', String(on));
      toast(on ? 'Added to favourites' : 'Removed from favourites');
    } catch (err) { toast(err.message); }
  });
  root.querySelectorAll('[data-delete]').forEach(b => b.onclick = () => {
    if (confirm('Delete this recording for good?')) act('/api/recordings/delete', { uuid: b.dataset.delete }, recordingsPage);
  });
  root.querySelectorAll('[data-cancel]').forEach(b => b.onclick = () => {
    if (confirm('Cancel this scheduled recording?')) act('/api/cancel', { uuid: b.dataset.cancel }, recordingsPage);
  });
  root.querySelectorAll('[data-unseries]').forEach(b => b.onclick = () => {
    if (confirm('Delete this series recording? Recordings already made are kept.')) act('/api/cancel', { uuid: b.dataset.unseries, series: true }, recordingsPage);
  });
}

/* ---------- Navigation ---------- */
const PAGES = { remote: ['Remote', remotePage], now: ['On now', nowPage], guide: ['Guide', guidePage], recordings: ['Recordings', recordingsPage], settings: ['Settings', settingsPage] };
function go(name) {
  if (name === 'box') name = 'settings';   // old bookmarks
  if (!PAGES[name]) name = 'remote';
  closeSheet(); document.body.classList.remove('wide');
  $('remotePower').classList.toggle('hide', name !== 'remote');
  page = name; location.hash = name; $('heading').textContent = PAGES[name][0];
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('on', b.dataset.page === name));
  PAGES[name][1]();
}
async function refreshTv() {
  try {
    const s = await api('/api/status');
    $('tv').textContent = s.tv.standby ? 'TV: standby' : s.tv.playing ? (s.tv.playing.live ? 'TV: ' : 'TV: ▶ ') + s.tv.playing.title : 'TV: menu';
    if (page === 'remote' && $('remoteState')) {
      const p = s.tv.playing;
      $('remoteState').textContent = s.tv.notice || (p ? (p.state || (p.live ? 'Live TV' : 'Playing')) +
        (p.volume >= 0 ? ' · ' + (p.muted ? 'Muted' : 'Volume ' + p.volume + '/20') : '') :
        'Start live TV or a recording on the television to use playback controls.');
      main.querySelectorAll('[data-key]').forEach(b => {
        if (b.dataset.key === 'LIVE') {
          b.disabled = !!(p && !p.live);
          b.title = b.disabled ? 'Go live applies only to live TV.' : '';
        }
      });
    }
  } catch (e) { $('tv').textContent = ''; }
}
document.querySelectorAll('nav button').forEach(b => b.onclick = () => go(b.dataset.page));
async function loadFlags() {
  const [v, a] = await Promise.all([api('/api/settings/video').catch(() => null), api('/api/settings/artwork').catch(() => null)]);
  videoOn = !!(v && v.available && v.mode !== 'off');
  artOn = !!(a && a.configured);
}
async function start() {
  refreshWebTheme();
  clearInterval(timer); timer = setInterval(() => {
    if (!document.hidden) { refreshWebTheme(); if (webPaired) refreshTv(); }
  }, 2000);
  const { status, data } = await http('/api/session');
  if (status !== 200) { failed(new Error('The box is not answering.')); return; }
  if (!data.paired) { showPairing(); return; }
  webPaired = true;
  mediaKey = data.media_key || '';
  await loadFlags();
  $('nav').classList.remove('hide');
  go(location.hash.slice(1));
  refreshTv();
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshWebTheme(true); });
start();
</script>
</body>
</html>
'''


if __name__ == '__main__':
    print('Loaded by html_frontend.py; not run on its own.')
