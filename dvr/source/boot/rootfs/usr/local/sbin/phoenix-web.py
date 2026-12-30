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
import http.server
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import threading
import time
import urllib.parse

PORT = 80
SETTINGS = Path('/mnt/recording-disk/phoenix-pvr/settings')
DEVICES = SETTINGS/'web-devices.json'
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
RECORDING_FILE = re.compile(r'^/media/recordings/([0-9a-f]{32})\.ts$')
CHANNEL_FILE = re.compile(r'^/media/channels/([0-9a-f]{32})\.ts$')
THEME_PREVIEW = re.compile(r'^/api/themes/preview/([a-z0-9][a-z0-9-]{0,31})\.png$')
MAX_THEME_UPLOAD = 8 * 1024 * 1024   # same limit as phoenix-themes.py
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f]')
LOCAL_SUFFIXES = ('', '.local', '.lan', '.home', '.localdomain', '.home.arpa')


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
            'series': bool(e.get('serieslinkUri'))}


def recording_json(r):
    try:
        start, stop = int(r.get('start_real') or r['start']), int(r.get('stop_real') or r['stop'])
    except (KeyError, TypeError, ValueError):
        start = stop = 0
    title = clean(r.get('disp_title') or r.get('title'), 100) or 'Unknown show'
    subtitle = clean(r.get('disp_subtitle') or r.get('subtitle'), 100)
    return {'uuid': r.get('uuid', ''), 'title': title, 'subtitle': subtitle if subtitle != title else '',
            'episode': clean(r.get('episode_disp') or r.get('episode'), 24), 'channel_name': clean(r.get('channelname'), 40),
            'start': start, 'stop': stop, 'duration': r.get('_recorded_duration', 0), 'size': int(r.get('filesize') or 0),
            'recording': r.get('sched_status') == 'recording',
            'problem': clean(r.get('status'), 60) if r.get('errors') or r.get('data_errors') else '',
            'desc': clean(r.get('disp_description') or r.get('description'), 600)}


class ThemesUnavailable(Exception):
    pass


class WebServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, controller, native, port=PORT, devices=None, address=''):
        self.c, self.native = controller, native
        self.api = controller.menu.api
        self.devices = devices or Devices()
        self.pairing = Pairing(controller)
        self.names = local_names()
        super().__init__((address, port), WebHandler)

    # --- Tvheadend data -------------------------------------------------------------

    def themes(self):
        store = getattr(self.c, 'themes', None)
        if store is None:
            raise ThemesUnavailable('Themes are not available on this box yet. Update Phoenix first.')
        return store

    def channels(self):
        return {c['uuid']: c for c in self.c.guide.channel_list()}

    def on_now(self):
        now = time.time()
        window = self.c.guide.window(now)
        out = []
        for channel in window['channels']:
            events = sorted(window['events'].get(channel['uuid'], []), key=lambda e: e['start'])
            current = next((e for e in events if e['start'] <= now < e['stop']), None)
            upcoming = next((e for e in events if e['start'] >= now), None)
            row = {'uuid': channel['uuid'], 'number': number(channel['number']), 'name': channel['name'],
                   'icon': channel['icon'].replace('/img/', '/api/img/') if channel['icon'] else ''}
            for key, e in (('now', current), ('next', upcoming)):
                row[key] = ({'id': e['id'], 'title': e['title'], 'start': e['start'], 'stop': e['stop'],
                             'desc': e['desc'], 'rec': e['rec']} if e else None)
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
        rows = []
        for channel in data['channels']:
            events = [dict(e, channel=channel['uuid'], channel_name=channel['name'], subtitle='', series=False)
                      for e in data['events'].get(channel['uuid'], [])]
            for e in events:
                e['image'] = (e.get('image') or '').replace('/img/', '/api/img/')
            rows.append(dict(channel, number=number(channel['number']), events=events,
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
        return {'finished': now_recording + [recording_json(r) for r in finished],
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

    def status(self):
        out = {'version': '', 'name': socket.gethostname(), 'addresses': [], 'tv': self.c.web_status()}
        try:
            out['version'] = (FRONTEND/'version.txt').read_text().strip()
        except OSError:
            pass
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
                             "style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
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
            self.send(200, PAGE.encode(), 'text/html; charset=utf-8')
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
                self.send(200, {'channels': [dict(c, number=number(c['number']),
                                                  icon=c['icon'].replace('/img/', '/api/img/'))
                                             for c in s.c.guide.channel_list()]})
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
            elif path == '/api/watch':
                self.send(200, {'ok': True, 'message': s.watch(body)})
            elif path == '/api/stop':
                stopped = s.c.web_stop()
                self.send(200, {'ok': stopped, 'message': 'Stopped' if stopped else 'Nothing is playing.'})
            elif path == '/api/record':
                self.send(200, s.record(body.get('channel'), body.get('event'), bool(body.get('series'))))
            elif path == '/api/recordings/delete':
                self.send(200, s.delete_recording(body.get('uuid')))
            elif path == '/api/cancel':
                self.send(200, s.cancel(body.get('uuid'), bool(body.get('series'))))
            elif path == '/api/themes/apply':
                theme = s.themes().select(str(body.get('id', '')))
                self.send(200, {'ok': True, 'message': 'The TV is changing to the new theme.', 'id': theme})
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
<meta name="theme-color" content="#120b08">
<meta name="apple-mobile-web-app-capable" content="yes">
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" href="/phoenix.png">
<title>Phoenix</title>
<style>
/* "Molten" palette: ember #b8320b > #e8650f > gold #f5b42a; warm greys F6EEE6 / C7B6A8 / 97877B / 3B2C25. */
* { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
html, body { margin: 0; background: #120b08; color: #f6eee6; font: 16px/1.4 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
body { padding-bottom: calc(68px + env(safe-area-inset-bottom)); }
header { position: sticky; top: 0; z-index: 5; display: flex; align-items: center; gap: 12px; padding: 10px 16px;
         background: linear-gradient(to bottom, #2f1c13, #120b08); }
header img { width: 34px; height: 33px; }
header h1 { flex: 1; min-width:0; margin: 0; font-size: 20px; font-weight: 600; }
header .tv { font-size: 13px; color: #c7b6a8; text-align: right; max-width: 55%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
main { max-width: 720px; margin: 0 auto; padding: 8px 16px 24px; }
nav { position: fixed; left: 0; right: 0; bottom: 0; z-index: 6; display: flex; background: #1d1310; border-top: 1px solid #3b2c25;
      padding-bottom: env(safe-area-inset-bottom); }
nav button { flex: 1; padding: 10px 0 12px; background: none; border: 0; color: #97877b; font-size: 12px; }
nav button b { display: block; font-size: 20px; line-height: 24px; font-weight: 400; }
nav button.on { color: #f5b42a; }
h2 { font-size: 15px; font-weight: 600; color: #c7b6a8; margin: 20px 0 8px; text-transform: uppercase; letter-spacing: .06em; }
.btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-height: 40px; padding: 8px 14px;
       border: 1px solid #3b2c25; border-radius: 10px; background: #2a1c16; color: #f6eee6; font: inherit; text-decoration: none; cursor: pointer; }
.btn:active { background: #3b2c25; }
.btn.hot { border: 0; background: linear-gradient(to right, #b8320b, #e8650f 45%, #f5b42a); color: #fffaf0; font-weight: 600;
           text-shadow: 0 1px 2px rgba(60,15,0,.5); }
.btn.small { min-height: 32px; padding: 4px 10px; font-size: 14px; }
.btn.danger { color: #ff9a8a; }
input, select { width: 100%; min-height: 44px; padding: 8px 12px; border: 1px solid #3b2c25; border-radius: 10px;
                background: #1d1310; color: #f6eee6; font: inherit; }
.card { padding: 12px 14px; margin-bottom: 8px; border-radius: 12px; background: #1d1310; border: 1px solid #2a1c16; }
.row { display: flex; align-items: center; gap: 12px; }
.grow { flex: 1; min-width: 0; }
.muted { color: #97877b; font-size: 14px; }
.title { font-weight: 600; overflow: hidden; text-overflow: ellipsis; }
.rec { display: inline-block; width: 9px; height: 9px; border-radius: 5px; background: #e5302a; margin-right: 6px; }
.logo { width: 56px; height: 36px; flex: none; display: flex; align-items: center; justify-content: center;
        color: #c7b6a8; font-weight: 600; background: #120b08; border-radius: 6px; overflow: hidden; }
.logo img { max-width: 100%; max-height: 100%; }
.bar { height: 3px; margin-top: 6px; background: #3b2c25; border-radius: 2px; overflow: hidden; }
.bar i { display: block; height: 100%; background: linear-gradient(to right, #b8320b, #f5b42a); }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.theme.current { border-color: #f5b42a; }
.theme .preview { display: block; width: 100%; aspect-ratio: 16 / 9; object-fit: cover; border-radius: 8px; margin-bottom: 8px; background: #000; }
.tag { display: inline-block; margin-left: 6px; padding: 1px 8px; border-radius: 8px; background: #3b2c25; color: #f5b42a; font-size: 12px; font-weight: 600; vertical-align: middle; }
label.btn input[type=file] { display: none; }
.tabs { display: flex; gap: 6px; margin: 8px 0 12px; overflow-x: auto; }
.tabs button { flex: none; padding: 7px 12px; border-radius: 20px; border: 1px solid #3b2c25; background: none; color: #c7b6a8; font: inherit; font-size: 14px; }
.tabs button.on { background: #f0a020; border-color: #f0a020; color: #120b08; font-weight: 600; }
.toast { position: fixed; left: 50%; bottom: calc(84px + env(safe-area-inset-bottom)); transform: translateX(-50%); z-index: 9;
         max-width: 90%; padding: 10px 16px; border-radius: 10px; background: #f6eee6; color: #120b08; font-weight: 600;
         opacity: 0; transition: opacity .25s; pointer-events: none; }
.toast.show { opacity: 1; }
details summary { cursor: pointer; list-style: none; }
.desc { margin-top: 8px; color: #c7b6a8; font-size: 14px; }
button, a, summary { touch-action: manipulation; }
/* Remote */
.remote-top { display:flex; justify-content:space-between; align-items:center; gap:14px; }
#remotePower { width:44px; height:44px; padding:0; border:1px solid #684038; border-radius:8px; background:#2a1915; color:#ff9a8a; font-size:24px; }
.remote-top .keys { flex:1; grid-template-columns:repeat(2,1fr); }
.remote .delete-keys { display:flex; justify-content:center; border-top:1px solid #483027; padding-top:14px; }
.delete-keys button { width:120px; }
/* Guide grid, laid out like the TV guide (guide.css): channel column, 30-minute slots,
   flat panels with gaps, warmer cells on now, a now line, a red dot for recordings. */
body.wide main { max-width: none; padding: 8px 24px 8px; }
.guide-bar { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:4px 0 10px; }
.guide-bar select { width:auto; min-height:32px; padding:4px 10px; font-size:14px; }
.epg-scroll { overflow:auto; height:calc(100vh - 190px - env(safe-area-inset-bottom)); min-height:260px; background:#120b08; }
.epg-grid { min-width:760px; }
.epg-row { display:flex; height:52px; margin-bottom:4px; }
.epg-channel { position:sticky; left:0; z-index:2; flex:none; width:176px; margin-right:4px; display:flex; align-items:center; gap:10px;
               padding:0 12px; background:#1d1310; overflow:hidden; white-space:nowrap; }
.epg-channel img { max-width:64px; max-height:36px; }
.epg-channel b { font-size:18px; color:#f6eee6; }
.epg-channel span { min-width:0; color:#c7b6a8; font-size:14px; overflow:hidden; text-overflow:ellipsis; }
.epg-track { position:relative; flex:1; }
.epg-event { position:absolute; top:0; bottom:0; overflow:hidden; white-space:nowrap; text-align:left; padding:6px 12px; border:0; border-radius:0;
             background:#1d1310; color:#c7b6a8; font:inherit; font-size:15px; cursor:pointer; }
.epg-event b { display:block; font-weight:400; overflow:hidden; text-overflow:ellipsis; }
.epg-event small { display:block; color:#97877b; font-size:12px; overflow:hidden; text-overflow:ellipsis; }
.epg-event.current { background:#232220; color:#f6eee6; }
.epg-event:hover, .epg-event:focus-visible { outline:0; background:linear-gradient(to right, #b8320b, #e8650f 45%, #f5b42a); color:#fffaf0;
                                              text-shadow:0 1px 2px rgba(60,15,0,.6); }
.epg-event:hover small, .epg-event:focus-visible small { color:#fffaf0; }
.epg-event .dot { position:absolute; right:10px; top:9px; width:10px; height:10px; border-radius:5px; background:#e5302a; }
.epg-event b:not(:last-child) { padding-right:0; }
.epg-times { position:sticky; top:0; z-index:3; height:36px; background:#120b08; }
.epg-times .epg-channel { z-index:4; background:#120b08; color:#f6eee6; font-size:17px; }
.epg-times span { position:absolute; top:0; height:36px; line-height:36px; padding-left:10px; border-left:2px solid #3b2c25;
                  color:#c7b6a8; font-size:16px; white-space:nowrap; }
.epg-now { position:absolute; top:-4px; bottom:-4px; width:2px; margin-left:-1px; background:#f6eee6; z-index:1; pointer-events:none; }
@media (max-width: 700px) {
  .epg-channel { width:92px; padding:0 8px; } .epg-channel span { display:none; } .epg-grid { min-width:680px; }
  .epg-scroll { height:calc(100vh - 220px - env(safe-area-inset-bottom)); }
}
.event-row { display:block; width:100%; text-align:left; color:inherit; font:inherit; cursor:pointer; }
/* Programme details overlay (like the TV guide's info panel). */
.sheet { position:fixed; left:0; top:0; right:0; bottom:0; z-index:8; display:flex; align-items:center; justify-content:center;
         padding:16px; background:rgba(8,4,2,.72); }
.sheet-box { position:relative; display:flex; width:100%; max-width:780px; max-height:88vh; overflow:auto; background:#1d1310;
             border:1px solid #3b2c25; border-radius:14px; }
#sheetBody { display:flex; flex:1; min-width:0; }
.sheet-pic { flex:none; width:260px; min-height:170px; display:flex; flex-direction:column; align-items:center; justify-content:center;
             background:#2f1c13 center / cover no-repeat; color:#78695f; }
.sheet-pic img { max-width:70%; max-height:90px; }
.sheet-pic b { font-size:48px; line-height:56px; }
.sheet-pic span { color:#97877b; font-size:18px; }
.sheet-text { flex:1; min-width:0; padding:18px 20px 16px; }
.sheet-title { padding-right:40px; font-size:24px; line-height:30px; font-weight:600; color:#f6eee6; }
.badge { display:inline-block; margin-left:10px; padding:0 8px; border-radius:4px; font-size:13px; line-height:22px; vertical-align:3px;
         background:#3b2c25; color:#f6eee6; font-weight:600; }
.badge.rec { background:#e5302a; }
.sheet-episode { margin-top:2px; color:#c7b6a8; }
.sheet-when { margin-top:8px; color:#97877b; font-size:14px; }
.sheet-when b { color:#f6eee6; font-weight:500; }
.sheet-close { position:absolute; right:8px; top:8px; z-index:1; width:36px; height:36px; border:0; border-radius:18px;
               background:#2a1c16; color:#f6eee6; font-size:20px; cursor:pointer; }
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
.keys button, .pad button { min-height: 54px; border-radius: 14px; border: 1px solid #3b2c25; background: #2a1c16; color: #f6eee6; font: inherit; font-size: 15px; }
.keys button:active, .pad button:active { background: #3b2c25; }
.keys .power { color: #ff9a8a; }
.keys .red { color: #ff6f5e; }
.pad { position: relative; width: 240px; height: 240px; margin: 0 auto; }
.pad button { position: absolute; width: 80px; height: 80px; font-size: 24px; }
.pad .up { left: 80px; top: 0; border-radius: 40px 40px 14px 14px; }
.pad .down { left: 80px; bottom: 0; border-radius: 14px 14px 40px 40px; }
.pad .left { left: 0; top: 80px; border-radius: 40px 14px 14px 40px; }
.pad .right { right: 0; top: 80px; border-radius: 14px 40px 40px 14px; }
.pad .ok { left: 84px; top: 84px; width: 72px; height: 72px; border-radius: 36px; border: 0; font-size: 17px; font-weight: 600;
           background: linear-gradient(135deg, #b8320b, #e8650f 50%, #f5b42a); color: #fffaf0; }
.digits { grid-template-columns: repeat(3, 1fr); }
.pair { max-width: 420px; margin: 40px auto; text-align: center; }
.pair img { width: 80px; }
.pair input { text-align: center; font-size: 28px; letter-spacing: 8px; margin: 12px 0; }
.hide { display: none !important; }
</style>
</head>
<body>
<header><img src="/phoenix.png" alt=""><h1 id="heading">Phoenix</h1><div class="tv" id="tv"></div><button id="remotePower" class="hide" aria-label="Power" title="Power">&#9211;</button></header>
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
let page = '', guideState = { channel: '', day: 0, query: '', mode: 'grid', start: 0 }, recTab = 'finished', timer = null, channelsCache = null;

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
    xhr.timeout = 20000;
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
function closeSheet() { $('sheet').classList.add('hide'); $('sheetBody').innerHTML = ''; }
function openSheet(html) { $('sheetBody').innerHTML = html; $('sheet').classList.remove('hide'); bindCommon($('sheetBody')); $('sheetClose').focus(); }
$('sheetClose').onclick = closeSheet;
$('sheet').onclick = (e) => { if (e.target === $('sheet')) closeSheet(); };
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('sheet').classList.contains('hide')) { e.preventDefault(); closeSheet(); } });

function loading() { main.innerHTML = '<p class="muted">Loading…</p>'; }
function failed(e) { main.innerHTML = '<div class="card">' + esc(e.message) + '</div>'; }

/* ---------- Pairing ---------- */
function showPairing() {
  clearInterval(timer); $('nav').classList.add('hide'); $('heading').textContent = 'Phoenix'; page = 'pair';
  main.innerHTML = '<div class="pair"><img src="/phoenix.png" alt=""><h2>Connect this device</h2>' +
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
function key(name) { if (navigator.vibrate) navigator.vibrate(12); api('/api/key', { key: name }).catch(e => toast(e.message)); }
$('remotePower').onclick = () => key('POWER');
function remotePage() {
  const k = (name, label, cls) => '<button data-key="' + name + '" class="' + (cls || '') + '">' + label + '</button>';
  main.innerHTML = '<div class="remote">' +
    '<div class="remote-top"><div class="keys">' + k('MENU', 'Menu') + k('GUIDE', 'Guide') + '</div></div>' +
    '<div class="pad">' + k('UP', '&#9650;', 'up') + k('LEFT', '&#9664;', 'left') + k('OK', 'OK', 'ok') + k('RIGHT', '&#9654;', 'right') + k('DOWN', '&#9660;', 'down') + '</div>' +
    '<div class="keys">' + k('BACK', '&#8617; Back') + k('INFO', 'Info') + k('TEXT', 'Subtitles') + '</div>' +
    '<div class="keys">' + k('CH_UP', 'CH +') + k('RECORD', '&#9679; Rec', 'red') + k('PAUSE', '&#10073;&#10073; Pause') +
                           k('CH_DOWN', 'CH &minus;') + '<span></span>' + k('STOP', '&#9632; Stop') + '</div>' +
    '<div class="keys delete-keys">' + k('RED', 'Delete', 'red') + '</div>' +
    '<div class="keys digits">' + [1,2,3,4,5,6,7,8,9].map(n => k('D' + n, n)).join('') + '<span></span>' + k('D0', '0') + '<span></span></div>' +
    '<p class="muted">Buttons act on the TV menu and live TV. While a recording plays, use the box\'s remote to pause or skip, or <a href="#" id="stopNow" style="color:#f5b42a">stop playback</a>.</p></div>';
  main.querySelectorAll('[data-key]').forEach(b => b.addEventListener('click', () => key(b.dataset.key)));
  $('stopNow').onclick = (e) => { e.preventDefault(); act('/api/stop', {}); };
}
document.addEventListener('dblclick', (e) => {
  if (e.target.closest && e.target.closest('button')) e.preventDefault();
});

document.addEventListener('keydown', (e) => {
  if (page !== 'remote' || e.target.tagName === 'INPUT') return;
  const map = { ArrowUp: 'UP', ArrowDown: 'DOWN', ArrowLeft: 'LEFT', ArrowRight: 'RIGHT', Enter: 'OK', Backspace: 'BACK', Escape: 'BACK',
                PageUp: 'CH_UP', PageDown: 'CH_DOWN', m: 'MENU', g: 'GUIDE', i: 'INFO', r: 'RECORD' };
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
    main.innerHTML = d.channels.map(c =>
      '<details class="card"><summary class="row">' + logo(c) + '<div class="grow"><div class="title">' +
      (c.now && c.now.rec ? '<span class="rec"></span>' : '') + esc(c.now ? c.now.title : c.name) + '</div>' +
      '<div class="muted">' + esc(c.number + ' ' + c.name) + (c.now ? ' · until ' + hm(c.now.stop) : '') +
      (c.next ? ' · then ' + esc(c.next.title) : '') + '</div>' + progress(c.now, d.now) + '</div></summary>' +
      (c.now && c.now.desc ? '<div class="desc">' + esc(c.now.desc) + '</div>' : '') +
      '<div class="actions"><button class="btn hot small" data-watch="' + c.uuid + '">&#9655; Watch on TV</button>' +
      vlcButton('channel', c.uuid, c.number + ' ' + c.name) + (c.now ? '<button class="btn small" data-rec="' + c.uuid + ':' + c.now.id + '">&#9679; Record</button>' : '') +
      '</div></details>').join('') ||
      '<div class="card">No channels yet. Scan for channels on the TV.</div>';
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
    '<select id="chan">' + channelsCache.map(c => '<option value="' + c.uuid + '"' + (c.uuid === guideState.channel ? ' selected' : '') + '>' +
      esc(c.number + '  ' + c.name) + '</option>').join('') + '</select>' +
    '<div class="tabs">' + days + '</div><div id="events"><p class="muted">Loading…</p></div>';
  $('allChannels').onclick = () => { guideState.mode = 'grid'; guideState.query = ''; guidePage(); };
  $('chan').onchange = () => { guideState.channel = $('chan').value; guideState.query = ''; guidePage(); };
  main.querySelectorAll('[data-day]').forEach(b => b.onclick = () => { guideState.day = +b.dataset.day; guideState.query = ''; guidePage(); });
  $('searchForm').onsubmit = (e) => { e.preventDefault(); guideState.query = $('q').value.trim(); guidePage(); };
  try {
    const d = guideState.query ? await api('/api/search?q=' + encodeURIComponent(guideState.query))
                               : await api('/api/guide?channel=' + guideState.channel + '&day=' + guideState.day);
    if (page !== 'guide') return;
    const now = Date.now() / 1000;
    $('events').innerHTML = d.events.map((e, i) => eventCard(e, i, now, !!guideState.query)).join('') ||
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
      '<button class="btn small" id="channelList">Channel list and search</button></div>' +
      '<div class="epg-scroll"><div class="epg-grid"><div class="epg-row epg-times"><div class="epg-channel">' + esc(day(d.start)) + '</div>' +
      '<div class="epg-track">' + times + '</div></div>' + d.channels.map((c, ci) =>
        '<div class="epg-row"><div class="epg-channel" title="' + esc(c.number + ' ' + c.name) + '">' +
        (c.icon ? '<img src="' + esc(c.icon) + '" alt=""><b>' + esc(c.number) + '</b>' : '<b>' + esc(c.number) + '</b><span>' + esc(c.name) + '</span>') +
        '</div><div class="epg-track">' + nowLine +
        c.events.map((e, ei) => {
          const left = Math.max(0, (e.start-d.start)/d.span*100), right = Math.min(100, (e.stop-d.start)/d.span*100);
          return right <= left ? '' : '<button class="epg-event' + (e.start <= d.now && d.now < e.stop ? ' current' : '') +
            '" data-cell="' + ci + ':' + ei + '" title="' + esc(e.title) + '" style="left:' + left + '%;width:calc(' + (right-left) + '% - 4px)">' +
            '<b>' + esc(e.title) + '</b><small>' + hm(e.start) + '–' + hm(e.stop) + '</small>' + (e.rec ? '<i class="dot"></i>' : '') + '</button>';
        }).join('') + '</div></div>').join('') + '</div></div>';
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
    '<div class="actions">' + (on ? '<button class="btn hot small" data-watch="' + e.channel + '">&#9655; Watch on TV</button>' + vlcButton('channel', e.channel, e.channel_name) : '') +
    '<button class="btn small" data-rec="' + e.channel + ':' + e.id + '">&#9679; Record</button>' +
    '<button class="btn small" data-series="' + e.channel + ':' + e.id + '">Record series</button></div></div>');
  if (/^\/api\/img\/\d+$/.test(e.image || '')) {
    const box = $('sheetPic'), img = new Image();
    img.onload = () => { if ($('sheetPic') === box) { box.innerHTML = ''; box.style.backgroundImage = 'url("' + e.image + '")'; } };
    img.src = e.image;
  }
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
      html += d.finished.map(r => '<details class="card"><summary><div class="title">' + (r.recording ? '<span class="rec"></span>' : '') + esc(r.title) + '</div>' +
        '<div class="muted">' + esc([r.episode, r.subtitle].filter(Boolean).join(' · ')) + '</div><div class="muted">' + day(r.start) + ' ' + hm(r.start) +
        ' · ' + esc(r.channel_name) + ' · ' + (r.duration ? length(0, r.duration) : 'Length unavailable') + (r.size ? ' · ' + size(r.size) : '') + (r.recording ? ' · recording now' : '') +
        (r.problem ? ' · ' + esc(r.problem) : '') + '</div></summary>' + (r.desc ? '<div class="desc">' + esc(r.desc) + '</div>' : '') +
        '<div class="actions"><button class="btn hot small" data-play="' + r.uuid + '">&#9655; Play on TV</button>' + vlcButton('recording', r.uuid, r.title) +
        '<a class="btn small" href="/media/recordings/' + r.uuid + '.ts?download=1">Download</a>' +
        '<button class="btn small danger" data-delete="' + r.uuid + '">Delete</button></div></details>').join('') || '<div class="card">No recordings yet.</div>';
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
    bindCommon();
  } catch (e) { failed(e); }
}

/* ---------- Settings ---------- */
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
    main.innerHTML = '<h2>Box</h2><div class="card"><div class="title">' + esc(s.name) + '</div><div class="muted">Version ' + esc(s.version) + ' · up ' + up + '</div>' +
      s.addresses.map(a => '<div class="muted">' + esc(a) + '</div>').join('') + '<div class="muted">TV: ' + esc(tv) + '</div>' +
      '<div class="actions"><button class="btn small" data-key="POWER">&#9211; Standby / wake</button>' +
      (s.tv.playing ? '<button class="btn small" id="stopTv">&#9632; Stop playback</button>' : '') +
      '<a class="btn small" href="http://' + esc(location.hostname) + ':9981/" target="_blank" rel="noopener">Open Tvheadend</a></div></div>' +
      (s.disk ? '<h2>Hard drive</h2><div class="card">' + size(s.disk.free) + ' free of ' + size(s.disk.total) + '<div class="bar"><i style="width:' + used + '%"></i></div></div>' : '') +
      '<h2>Tuners</h2>' + (s.tuners ? s.tuners.map(t => '<div class="card"><div class="title">' + esc(t.name) + '</div><div class="muted">' +
        esc(tunerLine(t)) + '</div></div>').join('') : '<div class="card">The tuner manager is not answering.</div>') +
      (s.subscriptions && s.subscriptions.length ? '<h2>Streaming now</h2>' + s.subscriptions.map(x => '<div class="card"><div class="title">' + esc(x.channel) + '</div><div class="muted">' +
        esc([x.client, x.host, x.state].filter(Boolean).join(' · ')) + '</div></div>').join('') : '') +
      appsSection() +
      themesSection(t) +
      '<h2>Paired devices</h2>' + d.devices.map(x => '<div class="card row"><div class="grow"><div class="title">' + esc(x.name) + (x.this ? ' (this device)' : '') + '</div>' +
        '<div class="muted">Paired ' + day(x.created) + ' · used ' + ago(x.seen) + '</div></div><button class="btn small danger" data-forget="' + x.id + '">Forget</button></div>').join('') +
      '<div class="actions"><button class="btn small" id="refresh">Refresh</button></div>';
    bindCommon();
    main.querySelectorAll('[data-key]').forEach(b => b.onclick = () => { key(b.dataset.key); setTimeout(settingsPage, 1500); });
    if ($('stopTv')) $('stopTv').onclick = () => act('/api/stop', {}, () => setTimeout(settingsPage, 1500));
    $('refresh').onclick = settingsPage;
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
  if (t.error) return '<h2>TV themes</h2><div class="card muted">' + esc(t.error) + '</div>';
  return '<h2>TV themes</h2>' + t.themes.map(x => '<div class="card theme' + (x.current ? ' current' : '') + '">' +
      (x.preview ? '<img class="preview" src="/api/themes/preview/' + esc(x.id) + '.png" alt="">' : '') +
      '<div class="title">' + esc(x.name) + (x.current ? ' <span class="tag">In use</span>' : '') + '</div>' +
      '<div class="muted">' + esc(x.description) + '</div>' +
      '<div class="muted">' + esc([x.author && 'By ' + x.author, x.version && 'Version ' + x.version, !x.builtin && x.licence].filter(Boolean).join(' · ')) + '</div>' +
      '<div class="actions">' + (x.current ? '' : '<button class="btn small" data-theme="' + esc(x.id) + '">Use on TV</button>') +
      (x.builtin ? '' : '<button class="btn small danger" data-untheme="' + esc(x.id) + '">Delete</button>') + '</div></div>').join('') +
    '<div class="card"><div class="title">Add a theme</div>' +
    '<div class="muted">Upload a theme .zip made for Phoenix. It holds a theme.json with the colours, and can add images, fonts and a theme.css.</div>' +
    '<div class="actions"><label class="btn small">Choose .zip<input type="file" id="themeFile" accept=".zip,application/zip" hidden></label>' +
    '<a class="btn small" href="/api/themes/template.json" download="theme.json">Starter theme.json</a></div>' +
    '<p class="muted" id="themeNote"></p></div>';
}
function bindThemes() {
  main.querySelectorAll('[data-theme]').forEach(b => b.onclick = () => act('/api/themes/apply', { id: b.dataset.theme }, settingsPage));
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
  } catch (e) { $('tv').textContent = ''; }
}
document.querySelectorAll('nav button').forEach(b => b.onclick = () => go(b.dataset.page));
async function start() {
  const { status, data } = await http('/api/session');
  if (status !== 200) { failed(new Error('The box is not answering.')); return; }
  if (!data.paired) { showPairing(); return; }
  mediaKey = data.media_key || '';
  $('nav').classList.remove('hide');
  go(location.hash.slice(1));
  refreshTv(); clearInterval(timer); timer = setInterval(() => { if (!document.hidden) refreshTv(); }, 15000);
}
start();
</script>
</body>
</html>
'''


if __name__ == '__main__':
    print('Loaded by html_frontend.py; not run on its own.')
