#!/usr/bin/env python3
"""Native NEXUS menu controller. No transcoding, shell interpolation or public listener."""
import argparse
import contextlib
import datetime as dt
import getpass
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import signal
import shutil
import socket
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from epg_settings import EPGSettings
from wifi_settings import WifiSettings
from network_settings import NetworkSettings
from update_settings import UpdateSettings

ROOT = Path('/data/nexus-loader-test-v1')
BASE = Path('/data/native-frontend')
STATE = ROOT/'opt/frontend/state'
VERSION_FILE = Path(__file__).with_name('version.txt')
UUID = re.compile(r'^[0-9a-f]{32}$')


def device_info():
    try:
        version = VERSION_FILE.read_text().strip() or 'Unknown'
    except OSError:
        version = 'Unknown'
    addresses = []
    try:
        result = subprocess.run(['ip', '-4', '-o', 'addr', 'show', 'dev', 'eth0'],
                                capture_output=True, text=True, timeout=2, check=True)
        addresses = list(dict.fromkeys(re.findall(r'\binet\s+([0-9.]+)/', result.stdout)))
    except (OSError, subprocess.SubprocessError):
        pass
    rows = [('Phoenix version: ' + version, None),
            ('IP address: ' + (', '.join(addresses) or 'Not connected'), None)]
    try:
        result = subprocess.run(['ip', '-4', '-o', 'addr', 'show', 'dev', 'wlan0'],
                                capture_output=True, text=True, timeout=2)
        wifi = list(dict.fromkeys(re.findall(r'\bwlan0\s+inet\s+([0-9.]+)/', result.stdout)))
    except (OSError, subprocess.SubprocessError):
        wifi = []
    if wifi:
        rows.append(('Wi-Fi address: ' + ', '.join(wifi), None))
    return rows

def system_power_off():
    """Full shutdown: init runs data-stop (menu, Tvheadend, tuners, display, disk) and halts."""
    subprocess.Popen(['poweroff'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)

def system_restart():
    """Restart: init runs data-stop (menu, Tvheadend, tuners, display, disk), then reboots
    from the USB stick as at power-on."""
    subprocess.Popen(['reboot'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)

def identifier(value):
    if not isinstance(value, str) or not UUID.fullmatch(value):
        raise ValueError('Invalid Tvheadend identifier')
    return value

def label(value):
    if isinstance(value, dict):
        return str(value.get('eng') or next(iter(value.values()), ''))
    return str(value or '')

def ascii_text(value, length=54):
    value = unicodedata.normalize('NFKD', label(value)).encode('ascii', 'ignore').decode().upper()
    return ''.join(c if c.isalnum() or c in " .,:!?/-+()'" else ' ' for c in value)[:length]

def local_zone():
    """Use the installation's IANA timezone, independent of the vendor chroot."""
    from zoneinfo import ZoneInfo
    name = os.environ.get('PHOENIX_TIMEZONE')
    if not name:
        try:
            name = Path('/mnt/recording-disk/phoenix-pvr/settings/timezone').read_text().strip()
        except OSError:
            name = 'UTC'
    return ZoneInfo(name)


def when(timestamp):
    return dt.datetime.fromtimestamp(int(timestamp), local_zone()).strftime('%a %d %H:%M')


AIRPLAY_DELAY_MAX = 500   # ms, sound later (+) or earlier (-) than the picture
AIRPLAY_DELAY_STEP = 20
AIRPLAY_PICTURES = (('low', 'Low delay'), ('balanced', 'Balanced'), ('smooth', 'Smooth (weak Wi-Fi)'))


def airplay_delay_text(ms):
    return '0 ms' if not ms else ('+' if ms > 0 else '-') + str(abs(ms)) + ' ms ' + ('later' if ms > 0 else 'earlier')


class ViewingSettings:
    """Small persistent viewing preference/session, outside the replaceable core."""
    def __init__(self, path=None):
        self.path = path or Path('/mnt/recording-disk/phoenix-pvr/settings/viewing.json')
        try:
            data = json.loads(self.path.read_text())
            self.data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self.data = {}

    def save(self, **values):
        data = dict(self.data, **values)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data) + '\n', encoding='utf-8')
        temporary.replace(self.path)
        self.data = data

    @property
    def hdmi_audio(self):
        return 'dolby' if self.data.get('hdmi_audio') == 'dolby' else 'pcm'

    @property
    def continuous_buffer(self):
        return self.data.get('timeshift_continuous') is True

    @property
    def menu_overlay(self):
        return self.data.get('menu_overlay') is True

    @property
    def resume_channel(self):
        return self.data.get('resume', True) is True

    @property
    def buffer_gb(self):
        value = self.data.get('timeshift_gb')
        return value if type(value) is int and value > 0 else None

    # AirPlay screen mirroring (Settings > AirPlay, and the web Settings page).
    @property
    def airplay_enabled(self):
        return self.data.get('airplay_enabled') is True

    @property
    def airplay_pin(self):
        return self.data.get('airplay_pin') is True

    @property
    def airplay_picture(self):
        value = self.data.get('airplay_picture')
        return value if value in ('low', 'balanced', 'smooth') else 'balanced'

    @property
    def airplay_audio_delay_ms(self):
        value = self.data.get('airplay_audio_delay_ms')
        return value if type(value) is int and -AIRPLAY_DELAY_MAX <= value <= AIRPLAY_DELAY_MAX else 0

    def max_buffer_gb(self):
        # Use currently available space, never the filesystem's total capacity.
        return shutil.disk_usage(self.path.parent).free * 9 // (10 * 10**9)


def episode_numbers(row):
    def number(key):
        try:
            return max(0, int(row.get(key) or 0))
        except (ValueError, TypeError):
            return 0
    season, episode = number('seasonNumber'), number('episodeNumber')
    display = label(row.get('episode_disp') or row.get('episode'))
    # DVR entries expose display text as well as (on some builds) numeric fields.
    compact = re.search(r'\bs(\d+)e(\d+)\b', display, re.I)
    if compact:
        return season or int(compact[1]), episode or int(compact[2])
    s = re.search(r'\b(?:s|season\s*)(\d+)\b', display, re.I)
    e = re.search(r'\b(?:e|ep(?:isode)?\s*)(\d+)\b', display, re.I)
    return season or (int(s[1]) if s else 0), episode or (int(e[1]) if e else 0)


def recording_items(rows, folder=None):
    """Show folders, optional season folders, then playable original DVR entries."""
    folder = folder or {}
    show = folder.get('show')
    if show is None:
        groups = {}
        for row in rows:
            title = label(row.get('disp_title') or row.get('title')).strip() or 'Unknown show'
            groups.setdefault(title.casefold(), (title, []))[1].append(row)
        ordered = sorted(groups.values(), key=lambda g: (
            not any(r.get('sched_status') == 'recording' for r in g[1]), g[0].casefold()))
        return [(('RECORDING NOW - ' if any(r.get('sched_status') == 'recording' for r in group) else '') +
                 title + f' ({len(group)})', {'_folder': True, 'show': title}) for title, group in ordered]
    rows = [r for r in rows if (label(r.get('disp_title') or r.get('title')).strip() or 'Unknown show').casefold() == show.casefold()]
    seasons = sorted({episode_numbers(r)[0] for r in rows if episode_numbers(r)[0]})
    items = []
    if 'season' not in folder and seasons:
        items = [(f'Season {n}', {'_folder': True, 'show': show, 'season': n}) for n in seasons]
        rows = [r for r in rows if not episode_numbers(r)[0]]
    elif 'season' in folder:
        rows = [r for r in rows if episode_numbers(r)[0] == folder['season']]
    rows = sorted(rows, key=lambda r: (r.get('sched_status') != 'recording',
                  episode_numbers(r)[1] or float('inf'), int(r.get('start', 0))))
    for row in rows:
        episode = episode_numbers(row)[1]
        subtitle = label(row.get('disp_subtitle') or row.get('subtitle'))
        name = (f'Episode {episode}' if episode else when(row['start']))
        if subtitle:
            name += ' - ' + subtitle
        if episode:
            name += ' - ' + when(row['start'])
        items.append((('RECORDING NOW - ' if row.get('sched_status') == 'recording' else '') + name, row))
    return items

class StreamRequest(urllib.request.HTTPHandler):
    """One capture's HTTP sockets, interrupted without closing a reader under its lock."""

    def __init__(self, halt):
        super().__init__()
        self.halt = halt
        self.lock = threading.Lock()
        self.sockets = []

    def cancel(self):
        self.halt.set()
        with self.lock:
            for sock in self.sockets:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def http_open(self, request):
        owner = self

        class Connection(http.client.HTTPConnection):
            def connect(self):
                if owner.halt.is_set():
                    raise InterruptedError('Capture cancelled')
                super().connect()
                with owner.lock:
                    owner.sockets.append(self.sock)
                    if owner.halt.is_set():
                        self.sock.shutdown(socket.SHUT_RDWR)
                        raise InterruptedError('Capture cancelled')

        return self.do_open(Connection, request)


class API:
    def __init__(self, config):
        self.base = config['url'].rstrip('/')
        parsed = urllib.parse.urlsplit(self.base)
        if parsed.scheme != 'http' or parsed.path or parsed.query or parsed.fragment or parsed.username:
            raise ValueError('Expected http://device-address:9981')
        manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, self.base, config['username'], config['password'])
        # Do not send local credentials through inherited HTTP proxies.
        self.auth = urllib.request.HTTPDigestAuthHandler(manager)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), self.auth)
        self.open_lock = threading.Lock()

    def open(self, path, data=None, headers=None, handler=None):
        request = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        # A capture owns its cancellation transport and auth handler. Do not replace
        # the shared handler's parent or change unrelated API/recording requests.
        auth = self.auth if handler is None else urllib.request.HTTPDigestAuthHandler(self.auth.passwd)
        opener = self.opener if handler is None else urllib.request.build_opener(
            urllib.request.ProxyHandler({}), auth, handler)
        with self.open_lock if handler is None else contextlib.nullcontext():
            # urllib leaves Digest retries set if an authenticated request raises
            # (for example an image 404). Keep the budget local to this request.
            auth.reset_retry_count()
            try:
                return opener.open(request, timeout=10)
            finally:
                auth.reset_retry_count()

    def call(self, path, params=None, post=False):
        encoded = urllib.parse.urlencode(params or {}).encode()
        with self.open('/api/' + path + ('' if post else '?' + encoded.decode()),
                       encoded if post else None) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError('API response exceeds limit')
        return json.loads(raw)

    def rows(self, path, **params):
        # Paginate rather than silently dropping channels/recordings after 50.
        rows = []
        for start in range(0, 10000, 200):
            page = self.call(path, dict(params, start=start, limit=200))
            entries = page.get('entries', [])
            rows.extend(entries)
            if len(entries) < 200 or len(rows) >= int(page.get('total', page.get('totalCount', 10000))):
                return rows
        raise ValueError('API list exceeds 10000 rows')

def refresh_recording(api, item):
    """Replace stale list metadata before opening a recording that may have started/ended."""
    uuid = identifier(item['uuid'])
    for endpoint in ('dvr/entry/grid_upcoming', 'dvr/entry/grid_finished'):
        current = next((r for r in api.rows(endpoint) if r.get('uuid') == uuid), None)
        if current is not None:
            item.update(current)
            item['sched_status'] = current.get('sched_status', 'completed' if endpoint.endswith('grid_finished') else 'scheduled')
            break
    else:
        if item.get('sched_status') == 'recording':
            item['sched_status'] = 'completed'
    return item


def cancel_recording(api, entry):
    """Keep a disabled series spawn so autorec remembers the viewer skipped it."""
    uuid = identifier(entry['uuid'])
    series = bool(entry.get('autorec') or entry.get('autorec_uuid'))
    if series:
        RecordingOptions.checked(api.call('idnode/save',
            {'node': json.dumps({'uuid': uuid, 'enabled': False})}, post=True))
    if not series or entry.get('sched_status') == 'recording':
        RecordingOptions.checked(api.call('dvr/entry/cancel', {'uuid': uuid}, post=True))


class RecordingOptions:
    """Edit only fields advertised by the connected Tvheadend instance."""
    PROFILE = [('removal-days', 'Recorded files retention period'),
               ('remove-after-playback', 'Automatically delete played recordings'),
               ('pre-extra-time', 'Pre-recording padding'),
               ('post-extra-time', 'Post-recording padding'),
               ('record', 'Series duplicate handling')]
    PADDING = [('start_extra', 'Start recording before programme'),
               ('stop_extra', 'End recording after programme')]

    def __init__(self):
        self.target, self.fields, self.values = '', {}, {}
        self.entry, self.series = {}, False

    @staticmethod
    def checked(result):
        if not isinstance(result, dict) or result.get('error') or result.get('success') is False:
            raise ValueError('Tvheadend rejected the change')
        return result

    def profile(self, menu):
        rows = menu.api.rows('dvr/config/grid')
        # Installation already seeds TVH's native default (whose name is blank).
        row = next((r for r in rows if r['uuid'] == menu.config_uuid), None)
        row = row or next((r for r in rows if r.get('name') in ('', 'default')), None)
        if row is None:
            self.checked(menu.api.call('dvr/config/create',
                         {'name': 'default', 'conf': json.dumps({'enabled': True,
                          'storage': '/mnt/recording-disk/phoenix-pvr/recordings', 'record': 14})}, post=True))
            row = next((r for r in menu.api.rows('dvr/config/grid') if r.get('name') == 'default'), None)
        if row is None:
            raise ValueError('Default DVR profile is unavailable')
        menu.config_uuid = identifier(row['uuid'])
        self.load(menu, row, 'dvr/config/class')

    def load(self, menu, row, endpoint):
        target = identifier(row['uuid'])
        schema = self.checked(menu.api.call(endpoint, {}))
        loaded = self.checked(menu.api.call('idnode/load', {'uuid': target, 'meta': 1}))
        nodes = loaded.get('entries', [])
        if not nodes:
            raise ValueError('Recording settings are no longer available')
        node = nodes[0]
        fields = {p['id']: p for p in schema.get('props', [])}
        fields.update({p['id']: p for p in node.get('params', [])})
        self.target, self.fields = target, fields
        self.values = dict(row)
        self.values.update({k: p['value'] for k, p in fields.items() if 'value' in p})

    def edit(self, menu, entry):
        series = entry.get('_autorec', False)
        row = entry
        self.load(menu, row, 'dvr/autorec/class' if series else 'dvr/entry/class')
        self.entry, self.series = entry, series
        menu.enter('recording-edit')

    def delete(self, menu, entry):
        menu.enter('recording-delete')
        menu.pending = entry
        menu.title = 'DELETE SCHEDULED RECORDING'
        menu.items = [('Cancel', 'back')]
        if not entry.get('_autorec'):
            episode_label = 'Skip this episode (keep series)' if entry.get('autorec') or entry.get('autorec_uuid') else 'Delete this scheduled recording'
            menu.items.append((episode_label, 'episode'))
        if entry.get('_autorec') or entry.get('autorec') or entry.get('autorec_uuid'):
            menu.items.append(('Delete series and all upcoming recordings', 'series'))
        menu.message = ('Deleting this entry stops the active recording. ' if
                        entry.get('sched_status') == 'recording' else '') + 'Existing recorded files are kept.'

    def choices(self, menu, field):
        prop = self.fields.get(field, {})
        if prop.get('rdonly') or prop.get('wronly'):
            return []
        options = prop.get('enum', [])
        if isinstance(options, dict) and options.get('type') == 'api':
            uri = options.get('uri', '')
            if not re.fullmatch(r'[a-zA-Z0-9_/-]+', uri):
                raise ValueError('Invalid recording option list')
            options = self.checked(menu.api.call(uri, options.get('params', {}))).get('entries', [])
        if not isinstance(options, list):
            return []
        return [(label(o.get('val')), o['key']) for o in options if isinstance(o, dict) and 'key' in o]

    def value_label(self, menu, field):
        value = self.values.get(field, self.fields.get(field, {}).get('default'))
        return next((name for name, key in self.choices(menu, field) if key == value),
                    str(value) if value is not None else 'Unavailable')

    def season(self, menu):
        episode = self.entry.get('_next_episode', self.entry)
        season = episode_numbers(episode)[0]
        if not season and episode.get('broadcast'):
            try:
                events = menu.api.call('epg/events/load', {'eventId': int(episode['broadcast'])}).get('entries', [])
            except (urllib.error.URLError, ValueError, TypeError):
                events = []  # An expired/missing broadcast must not block All seasons.
            if events:
                season = episode_numbers(events[0])[0]
        return season

    def refresh(self, menu):
        if menu.page == 'recording-options':
            self.profile(menu)
            menu.title = 'SCHEDULED RECORDING OPTIONS'
            rows = self.PROFILE
            menu.message = 'Default DVR profile. Changes apply to recordings using this profile.'
        elif menu.page == 'recording-edit':
            menu.title = 'EDIT SERIES RECORDING' if self.series else 'EDIT SCHEDULED RECORDING'
            rows = list(self.PADDING)
            if self.series:
                rows += [('season-settings', 'Season settings'), ('btype', 'Episode settings'),
                         ('record', 'Duplicate handling')]
            menu.message = ('Changes apply to the series rule and its upcoming recordings.' if self.series else
                            'Changes apply to this recording.')
        elif menu.page == 'recording-choice':
            return
        else:
            return
        menu.items = []
        for field, name in rows:
            if field == 'season-settings':
                low, high = self.values.get('minseason', 0), self.values.get('maxseason', 0)
                value = 'All seasons' if not low and not high else f'Seasons {low or "any"} to {high or "any"}'
            else:
                value = self.value_label(menu, field)
            menu.items.append((name + ': ' + value, field))
        menu.items.append(('Back', 'back'))

    def command(self, menu, cmd):
        if cmd != 'OK' or not menu.items:
            return
        field = menu.items[menu.selection][1]
        if field == 'back':
            menu.back()
            return
        if menu.page == 'recording-delete':
            entry = menu.pending
            if field == 'series':
                target = entry['uuid'] if entry.get('_autorec') else entry.get('autorec') or entry.get('autorec_uuid')
                # Validate the type before invoking the generic idnode deletion API.
                if not any(r['uuid'] == target for r in menu.api.rows('dvr/autorec/grid')):
                    raise ValueError('Series rule is no longer available')
                endpoint = 'idnode/delete'
                self.checked(menu.api.call(endpoint, {'uuid': identifier(target)}, post=True))
            else:
                cancel_recording(menu.api, entry)
            menu.booked.clear()
            menu.series_booked.clear()
            menu.back()
            menu.refresh()
            menu.message = ('Episode skipped; series kept' if entry.get('autorec') or entry.get('autorec_uuid') else
                            'Scheduled recording deleted') if field == 'episode' else 'Series recording deleted'
            return
        if menu.page == 'recording-choice':
            updates = field
            # Only submit the chosen fields, never round-trip a complete DVR node.
            self.checked(menu.api.call('idnode/save',
                         {'node': json.dumps(dict(updates, uuid=self.target))}, post=True))
            self.values.update(updates)
            menu.back()
            menu.refresh()
            menu.message = 'Recording options saved'
            return
        if field == 'season-settings':
            if not all(k in self.fields and not self.fields[k].get('rdonly') for k in ('minseason', 'maxseason')):
                menu.message = 'Season filtering is unavailable in this version of Tvheadend.'
                return
            season = self.season(menu)
            choices = [('Record all seasons', {'minseason': 0, 'maxseason': 0})]
            if season:
                choices.insert(0, (f'Record only current season (Season {season})',
                                   {'minseason': season, 'maxseason': season}))
            note = ('Season information comes from the EPG. Programmes without a season may still match.' if season else
                    'Current season is unavailable in the EPG. Only all seasons can be selected.')
        else:
            choices = []
            for name, value in self.choices(menu, field):
                if field == 'btype':
                    name = {'Any': 'Record all episodes', 'New / premiere': 'Record new episodes only'}.get(name, name)
                choices.append((name, {field: value}))
            note = self.fields.get(field, {}).get('description') or self.fields.get(field, {}).get('desc', '')
            if field == 'btype':
                note = 'New episodes depend on new/repeat flags in the EPG. ' + note
        if not choices:
            menu.message = 'This option is unavailable in this version of Tvheadend.'
            return
        title = next(name.split(': ')[0] for name, key in menu.items if key == field)
        menu.enter('recording-choice')
        menu.title, menu.items = title, choices + [('Cancel', 'back')]
        menu.selection = next((i for i, (_, values) in enumerate(choices)
                               if all(self.values.get(k) == v for k, v in values.items())), 0)
        menu.message = note


def series_name(rule):
    name = label(rule.get('name')).strip()
    if name:
        return name
    pattern = rule.get('title') or ''
    if pattern.startswith('^') and pattern.endswith('$'):
        body = pattern[1:-1]
        literal = re.sub(r'\\(.)', r'\1', body)
        if re.escape(literal) == body:
            return literal
    return 'Series recording'


class Menu:
    def __init__(self, api, config_uuid=''):
        self.api, self.config_uuid = api, config_uuid
        self.page, self.selection = 'home', 0
        self.items, self.title = [], 'PHOENIX'
        self.stack = []
        self.message = ''
        self.pending = None
        self.booked = set()
        self.series_booked = set()
        self.schedule_tab = 0
        self.schedule_positions = [0, 0]
        self.buffer_channel = lambda: None
        self.guide_entry, self.guide_focus_channel = 0, None
        self.viewing = ViewingSettings()
        self.playback_active = False
        self.buffer_draft = 1
        self.scan_channels = lambda: None
        self.channel_changed = lambda uuid, enabled: None
        self.configure_volume = lambda action: None
        self.airplay_changed = lambda: None       # the HTML controller applies AirPlay settings
        self.airplay_status = lambda: ('missing', '')
        self.airplay_code = lambda: ''   # pairing code a phone is waiting for, if any
        self.airplay_paired = lambda: 0    # phones that typed a code
        self.airplay_forget = lambda: 0    # forgets them; returns how many
        self.airplay_notice = ''           # shown on the AirPlay page until the selection moves
        self.airplay_name = lambda: ''
        self.airplay_draft = 0
        self.epg_settings = EPGSettings()
        self.wifi_settings = WifiSettings()
        self.network_settings = NetworkSettings()
        self.update_settings = UpdateSettings()
        self.recording_options = RecordingOptions()
        self.themes = None   # ThemeStore (phoenix-themes.py) when the menu runs in the HTML frontend
        self.power_off = system_power_off   # replaced by the HTML controller (LED) and tests
        self.restart = system_restart
        self.refresh()

    def refresh(self):
        if self.page == 'home':
            self.title = 'PHOENIX'
            self.items = [('Live TV', 'live'), ('Programme guide', 'guide'),
                          ('Recordings', 'recordings'), ('Scheduled recordings', 'scheduled'),
                          ('Settings', 'settings')]
        elif self.page == 'settings':
            self.title = 'SETTINGS'
            self.items = [('Device info', 'device-info'), ('EPG settings', 'epg-settings'),
                          ('Network configuration', 'network'),
                          ('Restart', 'restart'), ('Power off', 'power-off'),
                          ('Channel Configuration', 'channel-config'),
                          ('Check for Updates', 'updates'),
                          ('Live TV', 'timeshift-options'), ('Remote Control', 'remote-control'),
                          ('Scheduled Recording Options', 'recording-options'), ('HDMI Audio', 'hdmi-audio'),
                          ('AirPlay', 'airplay')]
            if self.themes is not None:
                self.items.append(('Themes', 'themes'))
        elif self.page == 'themes':
            self.title = 'THEMES'
            themes = self.themes.listing() if self.themes is not None else []
            self.items = [(('\u2713 ' if t['current'] else '\u2610 ') + t['name'], t['id']) for t in themes]
            if themes:
                shown = themes[min(self.selection, len(themes) - 1)]
                by = ' By ' + shown['author'] + '.' if shown['author'] and not shown['builtin'] else ''
                self.message = (shown['description'] + by)[:120]
        elif self.page == 'channel-config':
            self.title = 'CHANNEL CONFIGURATION'
            self.items = [('Enable / Disable Channels', 'channels-enabled'), ('Rescan Channels', 'rescan-confirm')]
        elif self.page == 'channels-enabled':
            self.title = 'ENABLE / DISABLE CHANNELS'
            self.message = 'Select which channels should be enabled'
            # TVHeadend hides disabled channels unless its admin query requests all.
            channels = sorted(self.api.rows('channel/grid', all=1), key=lambda c: (float(c.get('number') or 0), label(c.get('name'))))
            self.items = [(('\u2713 ' if c.get('enabled', True) else '\u2610 ') + str(c.get('number') or '') + ' ' + label(c.get('name')), c) for c in channels]
        elif self.page == 'rescan-confirm':
            self.title = 'RESCAN CHANNELS'
            self.message = 'This will start a new channel scan, proceed?'
            self.items = [('Cancel', 'back'), ('Start scan', 'scan')]
        elif self.page == 'remote-control':
            self.title = 'REMOTE CONTROL'
            self.items = [('Configure Volume Buttons', 'volume-config')]
        elif self.page == 'volume-config':
            self.title = 'CONFIGURE VOLUME BUTTONS'
            self.message = ("This will configure the volume and mute buttons on your remote. When the test begins, the TV will begin playing a channel. Once it starts playing, press 'Volume UP', then 'Volume DOWN', then 'MUTE' without pressing any other buttons.")
            self.items = [('Begin test', 'begin'), ('Cancel', 'cancel')]
        elif self.page == 'volume-result':
            self.title = 'VOLUME BUTTON TEST'
            self.items = [('Save', 'save'), ('Retry', 'begin'), ('Cancel', 'cancel')]
        elif self.page == 'airplay':
            self.title = 'AIRPLAY'
            v = self.viewing
            picture = dict(AIRPLAY_PICTURES)[v.airplay_picture]
            self.items = [(('\u2713 ' if v.airplay_enabled else '\u2610 ') + 'AirPlay screen mirroring', 'airplay-on'),
                          (('\u2713 ' if v.airplay_pin else '\u2610 ') + 'Ask for a code shown on the TV', 'airplay-pin'),
                          ('Picture: ' + picture, 'airplay-picture'),
                          ('Sound delay: ' + airplay_delay_text(v.airplay_audio_delay_ms), 'airplay-delay')]
            paired = self.airplay_paired()
            if paired:
                self.items.append(('Forget paired phones (' + str(paired) + ')', 'airplay-forget'))
            self.items.append(('Back', 'back'))
            state, device = self.airplay_status()
            name = self.airplay_name()
            self.message = {
                'off': 'Off. Switch on to mirror an iPhone, iPad or Mac to the TV.',
                'missing': 'AirPlay is not installed on this box.',
                'starting': 'Starting...',
                'failed': 'AirPlay could not start' + (': ' + device if device else '') + '. It will try again.',
                'ready': 'Ready: choose "' + name + '" in Screen Mirroring on your iPhone or iPad.',
                'mirroring': 'Mirroring from ' + device + '.'}.get(state, '')
            code = self.airplay_code()
            if code:
                self.message = 'Type ' + code + ' on the phone to let it mirror.'
            item = self.items[min(self.selection, len(self.items) - 1)][1]
            self.selection = min(self.selection, len(self.items) - 1)
            if code:
                pass   # the code matters more than the row hint
            elif self.airplay_notice:
                self.message = self.airplay_notice
            elif item == 'airplay-picture':
                self.message = 'OK changes it. Low delay suits good Wi-Fi; Smooth hides stutter on weak Wi-Fi.'
            elif item == 'airplay-delay':
                self.message = 'If lips and sound do not match, move the sound later (+) or earlier (-).'
            elif item == 'airplay-pin':
                self.message = 'A new phone must type the code the TV shows before it can mirror.'
            elif item == 'airplay-forget':
                self.message = 'Phones that typed a code. Forgotten phones are asked for a new code.'
        elif self.page == 'airplay-forget':
            self.title = 'FORGET PAIRED PHONES'
            paired = self.airplay_paired()
            self.items = [('Forget ' + str(paired) + ' paired phone' + ('' if paired == 1 else 's'), 'forget'),
                          ('Cancel', 'back')]
            self.message = 'Each forgotten phone must type a new code shown on the TV next time.'
        elif self.page == 'airplay-delay':
            self.title = 'AIRPLAY SOUND DELAY'
            self.airplay_draft = max(-AIRPLAY_DELAY_MAX, min(AIRPLAY_DELAY_MAX, self.airplay_draft))
            self.items = [('Save sound delay: ' + airplay_delay_text(self.airplay_draft), 'save')]
            self.message = f'Up/Down: change by {AIRPLAY_DELAY_STEP} ms. OK: save. Back: cancel.'
        elif self.page == 'hdmi-audio':
            self.title = 'HDMI AUDIO'
            self.items = [('PCM' + (' [selected]' if self.viewing.hdmi_audio == 'pcm' else ''), 'pcm'),
                          ('Dolby Passthrough' + (' [selected]' if self.viewing.hdmi_audio == 'dolby' else ''), 'dolby')]
            self.message = ('Volume controlled by TV in this mode' if self.selection == 1 else
                            'Volume controlled by DVR in this mode')
        elif self.page in ('recording-options', 'recording-edit', 'recording-choice'):
            self.recording_options.refresh(self)
        elif self.page == 'timeshift-options':
            self.title = 'LIVE TV'
            size = str(self.viewing.buffer_gb) + ' GB' if self.viewing.buffer_gb else 'Default (4 hours)'
            continuous = self.viewing.continuous_buffer
            self.items = [('Size of buffer: ' + size, 'timeshift-size'),
                          (('\u2713 ' if self.viewing.menu_overlay else '\u2610 ') + 'Show menu overlay on top of live tv', 'menu-overlay'),
                          (('\u2713 ' if self.viewing.resume_channel else '\u2610 ') + 'Resume Last Channel on reboot', 'resume-channel'),
                          (('\u2713 ' if continuous else '\u2610 ') + 'Record live TV to buffer even when switched off', 'continuous'),
                          (('\u2713 ' if not continuous else '\u2610 ') + 'Record live TV to buffer only after selecting a channel', 'watching'),
                          ('Back', 'back')]
            self.message = ('Keeps the last channel buffering in standby and during recordings.' if continuous else
                            'Stops in standby/recording playback; menus time out after 10 minutes.')
        elif self.page == 'timeshift-size':
            self.title = 'SIZE OF BUFFER'
            self.items = [('Default (4 hours)', 'default'), ('Custom', 'custom'), ('Back', 'back')]
        elif self.page == 'timeshift-custom':
            self.title = 'CUSTOM BUFFER SIZE'
            try:
                maximum = self.viewing.max_buffer_gb()
            except OSError:
                maximum = 0
            if maximum < 1:
                self.items = [('Back', 'back')]
                self.message = 'Not enough available disk space for a 1 GB buffer.'
            else:
                self.buffer_draft = max(1, min(self.buffer_draft, maximum))
                self.items = [('Save buffer size: ' + str(self.buffer_draft) + ' GB', 'save')]
                self.message = f'Up/Down: change GB. OK: save. Back: cancel. Maximum: {maximum} GB.'
        elif self.page == 'power-off':
            self.title = 'POWER OFF'
            self.items = [('Back', 'back'), ('Power off now', 'confirm')]
            self.message = ('Recording and the guide stop until the box is switched on again at the wall. '
                            'For standby with recordings carrying on, use the Power button on the remote.')
        elif self.page == 'restart':
            self.title = 'RESTART'
            self.items = [('Back', 'back'), ('Restart now', 'confirm')]
            self.message = ('The box restarts and comes back to the menu in a few minutes. Live TV stops; '
                            'scheduled recordings carry on after the restart.')
        elif self.page == 'wifi':
            self.wifi_settings.refresh(self)
        elif self.page.startswith('updates'):
            self.update_settings.refresh(self)
        elif self.page in ('network', 'net-iface', 'net-edit'):
            self.network_settings.refresh(self)
        elif self.page.startswith('epg-'):
            self.epg_settings.refresh(self)
        elif self.page == 'device-info':
            self.title = 'DEVICE INFO'
            self.items = device_info()
        elif self.page in ('live', 'guide'):
            self.title = 'LIVE TV' if self.page == 'live' else 'GUIDE - SELECT CHANNEL'
            channels = self.api.rows('channel/grid')
            channels = [c for c in channels if c.get('enabled', True)]
            def order(c):
                try: return (float(c.get('number', 0) or 0), label(c.get('name')))
                except (ValueError, TypeError): return (0, label(c.get('name')))
            self.items = [(f"{c.get('number', '')} {label(c.get('name'))}", c) for c in sorted(channels, key=order)]
        elif self.page == 'events':
            channel = self.pending
            self.title = label(channel['name'])
            events = self.api.rows('epg/events/grid', channel=identifier(channel['uuid']), sort='start', dir='asc')
            self.items = [(f"{when(e['start'])} {label(e.get('title'))}", e) for e in events if int(e['stop']) > time.time()]
        elif self.page in ('recordings', 'scheduled'):
            finished = self.page == 'recordings'
            self.title = 'RECORDINGS' if finished else 'SCHEDULED RECORDINGS'
            endpoint = 'dvr/entry/grid_finished' if finished else 'dvr/entry/grid_upcoming'
            rows = self.api.rows(endpoint, sort='start', dir='desc' if finished else 'asc')
            if not finished:
                rows = [r for r in rows if r.get('enabled', True) or r.get('sched_status') == 'recording']
            if finished:
                active = [r for r in self.api.rows('dvr/entry/grid_upcoming')
                          if r.get('sched_status') == 'recording']
                active_ids = {r['uuid'] for r in active}
                rows = sorted(active, key=lambda r: int(r['start']), reverse=True) + [
                    r for r in rows if r['uuid'] not in active_ids]
            self.items = [(('RECORDING NOW - ' if r.get('sched_status') == 'recording' else '') +
                           f"{when(r['start'])} {label(r.get('disp_title') or r.get('title'))}", r) for r in rows]
            if finished:
                folder = self.pending if isinstance(self.pending, dict) and self.pending.get('_folder') else {}
                self.items = recording_items(rows, folder)
                self.title = folder.get('show', 'RECORDINGS')
                if 'season' in folder:
                    self.title += ' - Season ' + str(folder['season'])
            else:
                if self.schedule_tab == 1:
                    self.items = [(series_name(r), dict(r, _autorec=True, _next_episode=next(
                        (e for e in rows if (e.get('autorec') or e.get('autorec_uuid')) == r['uuid']), {})))
                                  for r in self.api.rows('dvr/autorec/grid')]
                    self.items.sort(key=lambda row: row[0].casefold())
        self.selection = min(self.selection, max(0, len(self.items)-1))

    def enter(self, page):
        self.stack.append((self.page, self.selection, self.items, self.title, self.pending))
        self.page, self.selection, self.message = page, 0, ''
        if page == 'hdmi-audio': self.selection = int(self.viewing.hdmi_audio == 'dolby')
        if page == 'scheduled':
            self.schedule_tab, self.schedule_positions = 0, [0, 0]
        self.refresh()
        if page in ('live', 'guide'):
            channel = self.buffer_channel()
            self.selection = next((i for i, row in enumerate(self.items)
                                   if row[1].get('uuid') == channel), self.selection)
            if page == 'guide':
                self.guide_entry += 1
                self.guide_focus_channel = channel

    def back(self):
        if self.stack:
            self.page, self.selection, self.items, self.title, self.pending = self.stack.pop()
            if self.page in ('recordings', 'scheduled'):
                self.refresh()
        self.message = ''

    def command(self, cmd):
        previous = (self.page,self.selection,self.items,self.title,self.pending,list(self.stack))
        tabs = self.schedule_tab, list(self.schedule_positions)
        try:
            return self._command(cmd)
        except Exception:
            self.page,self.selection,self.items,self.title,self.pending,self.stack=previous
            self.schedule_tab, self.schedule_positions = tabs
            raise

    def _command(self, cmd):
        self.message = ''
        if self.page == 'scheduled' and cmd in ('LEFT', 'RIGHT'):
            self.schedule_positions[self.schedule_tab] = self.selection
            self.schedule_tab = int(cmd == 'RIGHT')
            self.selection = self.schedule_positions[self.schedule_tab]
            self.refresh()
            return
        if self.page == 'hdmi-audio':
            if cmd in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                self.selection = 0 if cmd in ('UP', 'LEFT') else 1
                self.refresh()
                return
            if cmd == 'OK':
                self.viewing.save(hdmi_audio=self.items[self.selection][1])
                self.refresh()
                return
        if self.page == 'airplay-delay':
            if cmd in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
                self.airplay_draft += AIRPLAY_DELAY_STEP if cmd in ('UP', 'RIGHT') else -AIRPLAY_DELAY_STEP
                self.refresh()
                return
            if cmd == 'OK':
                self.viewing.save(airplay_audio_delay_ms=max(-AIRPLAY_DELAY_MAX, min(AIRPLAY_DELAY_MAX, self.airplay_draft)))
                self.airplay_changed()
                self.back()
                self.refresh()
                return
        if self.page == 'airplay-forget' and cmd == 'OK' and self.items:
            if self.items[self.selection][1] == 'forget':
                count = self.airplay_forget()
                self.back()
                self.airplay_notice = 'Forgot ' + str(count) + ' phone' + ('' if count == 1 else 's') + \
                                      '. They will be asked for a new code.'
                self.refresh()
            else:
                self.back()
            return
        if self.page == 'airplay' and cmd in ('UP', 'DOWN', 'LEFT', 'RIGHT') and self.items:
            self.selection = max(0, min(len(self.items) - 1, self.selection + (-1 if cmd in ('UP', 'LEFT') else 1)))
            self.airplay_notice = ''
            self.refresh()   # the hint below follows the selected row
            return
        if self.page == 'airplay' and cmd == 'OK' and self.items:
            item = self.items[self.selection][1]
            v = self.viewing
            self.airplay_notice = ''
            if item == 'back':
                self.back()
                return
            if item == 'airplay-on':
                v.save(airplay_enabled=not v.airplay_enabled)
            elif item == 'airplay-pin':
                v.save(airplay_pin=not v.airplay_pin)
            elif item == 'airplay-picture':
                order = [k for k, _ in AIRPLAY_PICTURES]
                v.save(airplay_picture=order[(order.index(v.airplay_picture) + 1) % len(order)])
            elif item == 'airplay-delay':
                self.airplay_draft = v.airplay_audio_delay_ms
                self.enter('airplay-delay')
                return
            elif item == 'airplay-forget':
                self.enter('airplay-forget')
                return
            self.airplay_changed()
            self.refresh()
            return
        if self.page == 'themes' and cmd in ('UP', 'DOWN', 'LEFT', 'RIGHT', 'OK') and self.items:
            if cmd == 'OK':
                self.themes.select(self.items[self.selection][1])
            else:
                step = {'UP': -1, 'DOWN': 1, 'LEFT': -6, 'RIGHT': 6}[cmd]
                self.selection = max(0, min(len(self.items) - 1, self.selection + step))
            self.refresh()
            return
        if self.page.startswith('timeshift-'):
            if self.page == 'timeshift-custom' and cmd in ('UP', 'DOWN'):
                self.buffer_draft += 1 if cmd == 'UP' else -1
                self.refresh()
                return
            if cmd == 'OK' and self.items:
                item = self.items[self.selection][1]
                if item == 'back':
                    self.back()
                elif item in ('continuous', 'watching'):
                    self.viewing.save(timeshift_continuous=item == 'continuous')
                    self.refresh()
                elif item == 'menu-overlay':
                    self.viewing.save(menu_overlay=not self.viewing.menu_overlay)
                    self.refresh()
                elif item == 'resume-channel':
                    self.viewing.save(resume=not self.viewing.resume_channel)
                    self.refresh()
                elif item == 'default':
                    self.viewing.save(timeshift_gb=None)
                    self.back()
                    self.refresh()
                elif item == 'custom':
                    self.buffer_draft = self.viewing.buffer_gb or 1
                    self.enter('timeshift-custom')
                elif item == 'save':
                    # Recheck at commit: recordings can consume space while editing.
                    maximum = self.viewing.max_buffer_gb()
                    if not 1 <= self.buffer_draft <= maximum:
                        raise ValueError('Available space changed. Reduce the buffer size and try again.')
                    self.viewing.save(timeshift_gb=self.buffer_draft)
                    self.back()
                    self.refresh()
                else:
                    self.enter(item)
                return
        if self.page == 'net-edit' and self.network_settings.command(self, cmd):
            return   # typing an address: digits, Left and Right edit it
        if cmd == 'BACK': self.back(); return
        if cmd in ('UP', 'DOWN', 'LEFT', 'RIGHT'):
            step = {'UP':-1,'DOWN':1,'LEFT':-6,'RIGHT':6}[cmd]
            self.selection = max(0, min(len(self.items)-1, self.selection+step))
            return
        if cmd != 'OK' or not self.items: return
        if self.page in ('recording-options', 'recording-edit', 'recording-choice', 'recording-delete'):
            self.recording_options.command(self, cmd)
            return
        if self.page.startswith('epg-') and self.epg_settings.command(self, cmd):
            return
        if self.page == 'wifi' and self.wifi_settings.command(self, cmd):
            return
        if self.page in ('network', 'net-iface') and self.network_settings.command(self, cmd):
            return
        if self.page.startswith('updates') and self.update_settings.command(self, cmd):
            return
        item = self.items[self.selection][1]
        if self.page in ('channel-config', 'remote-control'):
            self.enter(item)
            return
        if self.page == 'channels-enabled':
            enabled = not item.get('enabled', True)
            RecordingOptions.checked(self.api.call('idnode/save', {'node': json.dumps({
                'uuid': identifier(item['uuid']), 'enabled': enabled})}, post=True))
            self.channel_changed(item['uuid'], enabled)
            self.refresh()
            return
        if self.page == 'rescan-confirm':
            if item == 'back': self.back()
            else: self.scan_channels()
            return
        if self.page in ('volume-config', 'volume-result'):
            self.configure_volume(item)
            return
        if self.page in ('home', 'settings'):
            if item == 'resume-channel':
                self.viewing.save(resume=not self.viewing.data.get('resume', False))
                self.refresh()
            else:
                if item == 'recordings':
                    self.pending = None
                self.enter(item)
                if item == 'updates' and not self.update_settings.tracking and self.update_settings.phase != 'ready':
                    self.update_settings.start(self.update_settings.check)
                    self.refresh()
        elif self.page == 'guide':
            self.stack.append((self.page,self.selection,self.items,self.title,self.pending))
            self.pending = item
            self.page, self.selection = 'events', 0
            self.refresh()
        elif self.page == 'live':
            self.playback_active = False
            return '/stream/channel/' + identifier(item['uuid']) + '?profile=pass'
        elif self.page == 'recordings':
            if item.get('_folder'):
                self.stack.append((self.page, self.selection, self.items, self.title, self.pending))
                self.pending, self.selection = item, 0
                self.refresh()
                return
            # Recheck at selection time: the menu may have been open when the
            # recording finished. Future scheduled entries are never playable.
            refresh_recording(self.api, item)
            self.playback_active = item.get('sched_status') == 'recording'
            return '/dvrfile/' + identifier(item['uuid'])
        elif self.page == 'events':
            self.stack.append((self.page,self.selection,self.items,self.title,self.pending))
            self.pending = item
            self.page, self.selection = 'confirm', 0
            self.title = label(item.get('title'))
            self.items = [('Back', 'back'), ('Schedule this programme', 'record')]
            self.message = when(item['start']) + ' - ' + when(item['stop'])
        elif self.page == 'confirm':
            if item == 'back': self.back(); return
            self.message = self.book(self.pending)
            if self.message == 'RECORDING SCHEDULED':
                self.items = [('Record series', 'record'), ('Back', 'back')]
                self.selection = 0
        elif self.page == 'scheduled':
            self.recording_options.edit(self, item)
        elif self.page == 'restart':
            if item == 'back': self.back(); return
            self.items = []
            self.message = 'Restarting. Phoenix will be back in a few minutes.'
            self.restart()
        elif self.page == 'power-off':
            if item == 'back': self.back(); return
            self.items = []
            self.message = 'Powering off. To turn the box on again, switch it off and on at the wall.'
            self.power_off()

    def book(self, event):
        """Schedule a Tvheadend recording of an EPG event (the menu, the guide's Record key
        and Record while watching live TV). Returns the message to show."""
        eid = int(event['eventId'])
        if eid <= 0 or int(event['stop']) <= time.time(): raise ValueError('Programme has ended')
        # Recheck server to avoid duplicate bookings after reopening the UI.
        existing = self.api.rows('dvr/entry/grid_upcoming')
        skipped = next((r for r in existing if not r.get('enabled', True) and (
            r.get('uuid') == event.get('dvrUuid') or (int(r.get('start', 0)) == int(event['start']) and
            r.get('channel') == event.get('channelUuid')))), None)
        if skipped is not None:
            RecordingOptions.checked(self.api.call('idnode/save', {'node': json.dumps({
                'uuid': identifier(skipped['uuid']), 'enabled': True})}, post=True))
            self.booked.add(eid)
            return 'RECORDING SCHEDULED'
        if (event.get('dvrUuid') or eid in self.booked or any(
                int(r.get('start', 0)) == int(event['start']) and r.get('channel') == event.get('channelUuid') for r in existing)):
            return self.book_series(event)
        result = self.api.call('dvr/entry/create_by_event',
            {'event_id':eid, 'config_uuid':self.config_uuid}, post=True)
        if result.get('error'): raise ValueError('Tvheadend rejected recording')
        self.booked.add(eid)
        return 'RECORDING SCHEDULED'

    def book_series(self, event):
        channel = identifier(event['channelUuid'])
        title = label(event.get('title')).strip()
        if not title:
            raise ValueError('No show title available for series recording')
        key = (channel, event.get('serieslinkUri') or title.casefold())
        if key in self.series_booked:
            return 'SERIES ALREADY SCHEDULED'
        rules = self.api.rows('dvr/autorec/grid')
        pattern = '^' + re.escape(title) + '$'
        for rule in rules:
            matches = (rule['serieslink'] == event.get('serieslinkUri') if rule.get('serieslink') else
                       rule.get('title') in (pattern, re.escape(title)))
            if rule.get('enabled', True) and rule.get('channel') in ('', None, channel) and matches:
                self.series_booked.add(key)
                return 'SERIES ALREADY SCHEDULED'
        if event.get('serieslinkUri'):
            result = self.api.call('dvr/autorec/create_by_series',
                {'event_id': int(event['eventId']), 'config_uuid': self.config_uuid}, post=True)
        else:
            result = self.api.call('dvr/autorec/create', {'conf': json.dumps({
                'enabled': True, 'name': title, 'title': pattern, 'channel': channel,
                'config_name': self.config_uuid})}, post=True)
        if result.get('error') or not (result.get('uuid') or result.get('id')):
            raise ValueError('Tvheadend rejected series recording')
        if event.get('serieslinkUri'):
            created = result.get('uuid') or result.get('id')
            if isinstance(created, list) and len(created) == 1:
                created = created[0]
            RecordingOptions.checked(self.api.call('idnode/save',
                {'node': json.dumps({'uuid': identifier(created), 'name': title})}, post=True))
        self.series_booked.add(key)
        return 'SERIES RECORDING SCHEDULED'

    def screen(self, revision):
        start = self.selection // 6 * 6
        rows = [ascii_text(x[0], 51) for x in self.items[start:start+6]]
        rows += ['']*(6-len(rows))
        status = self.message or (f'{self.selection+1} OF {len(self.items)}' if self.items else 'NO ITEMS - BACK TO RETURN')
        return '\n'.join([str(revision), str(self.selection % 6), ascii_text(self.title, 40),
            *rows, ascii_text(status), 'UP DOWN SELECT  OK OPEN  BACK RETURN']) + '\n'

class Proxy(http.server.ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, api):
        self.api, self.tokens = api, {}
        super().__init__(('127.0.0.1', 9992), ProxyHandler)

class ProxyHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args): pass  # URLs may contain short-lived playback tokens.
    def do_HEAD(self): self.transfer(False)
    def do_GET(self): self.transfer(True)
    def transfer(self, body):
        path = self.server.tokens.get(self.path)
        if not path:
            print('PLAYBACK_PROXY_UNKNOWN_REQUEST METHOD='+self.command,flush=True)
            self.send_error(404); return
        print('PLAYBACK_PROXY_REQUEST', 'GET' if body else 'HEAD', 'RANGE='+str(self.headers.get('Range','none')),flush=True)
        sent=0
        headers = {}
        if self.headers.get('Range'):
            if not re.fullmatch(r'bytes=\d*-\d*', self.headers['Range']): self.send_error(400); return
            headers['Range'] = self.headers['Range']
        try:
            with self.server.api.open(path, headers=headers) as upstream:
                print('PLAYBACK_UPSTREAM',upstream.status,'TYPE='+str(upstream.headers.get('Content-Type')),
                      'LENGTH='+str(upstream.headers.get('Content-Length')),flush=True)
                self.send_response(upstream.status)
                for name in ('Content-Type','Content-Length','Content-Range','Accept-Ranges'):
                    if name in upstream.headers: self.send_header(name, upstream.headers[name])
                self.send_header('Connection','close'); self.end_headers()
                if body:
                    while self.path in self.server.tokens:
                        data = upstream.read(188*128)
                        if not data: break
                        self.wfile.write(data)
                        sent += len(data)
        except (BrokenPipeError, ConnectionResetError): pass
        except Exception as exc:
            print('PLAYBACK_PROXY_ERROR',type(exc).__name__,'HTTP='+str(getattr(exc,'code','none')),flush=True)
            self.close_connection = True
        finally:
            print('PLAYBACK_PROXY_CLOSED BYTES='+str(sent),flush=True)

def renderer():
    env = dict(os.environ, LD_PRELOAD='/opt/frontend/frontend.so')
    return subprocess.Popen(['chroot',str(ROOT),'/lib/ld-linux-armhf.so.3',
        '--library-path','/opt/blit/lib:/lib','/opt/screen-test/screen-client','-timeout','86400'],
        env=env,stdin=subprocess.DEVNULL)

def terminate(child, grace=10):
    if child and child.poll() is None:
        child.terminate()
        try: child.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            child.kill(); child.wait(timeout=5)

def player_options(active):
    return ['-once', '-gui', 'off'] + (['-timeshift'] if active else [])

def serve(config):
    api = API(config)
    menu = Menu(api, config.get('dvr_config_uuid',''))
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    fifo = STATE/'commands'
    if fifo.exists():
        import stat
        if not stat.S_ISFIFO(fifo.stat().st_mode): raise ValueError('Unexpected commands file')
        fifo.unlink()
    os.mkfifo(fifo,0o600)
    fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    proxy = Proxy(api)
    threading.Thread(target=proxy.serve_forever,daemon=True).start()
    child = None
    stop = threading.Event()
    signal.signal(signal.SIGTERM,lambda *_:stop.set())
    signal.signal(signal.SIGINT,lambda *_:stop.set())
    revision = 0
    def publish():
        nonlocal revision
        revision += 1
        temp = STATE/'view.new'
        temp.write_text(menu.screen(revision),encoding='ascii')
        temp.replace(STATE/'view')
    publish()
    child = renderer()
    buffer = b''
    try:
        while not stop.is_set():
            if child.poll() is not None:
                raise RuntimeError('Native renderer exited; inspect frontend log')
            try: buffer += os.read(fd,4096)
            except BlockingIOError: pass
            if len(buffer) > 8192: buffer = b''
            while b'\n' in buffer:
                line,buffer = buffer.split(b'\n',1)
                parts = line.decode('ascii',errors='ignore').split()
                if len(parts)!=2 or not parts[0].isdigit() or int(parts[0])!=revision: continue
                try:
                    stream = menu.command(parts[1])
                    if stream:
                        print('PLAYBACK_START KIND='+('LIVE' if stream.startswith('/stream/') else 'RECORDING'),flush=True)
                        terminate(child)
                        print('MENU_HANDOVER_EXIT STATUS='+str(child.returncode),flush=True)
                        # Vendor player may select its input handler from the URL suffix.
                        token = '/'+secrets.token_hex(24)+'.ts'
                        proxy.tokens[token] = stream
                        child = subprocess.Popen(['chroot',str(ROOT),'/lib/ld-linux-armhf.so.3',
                            '--library-path','/opt/playback-test/lib:/lib','/opt/playback-test/play',
                            *player_options(menu.playback_active),'http://127.0.0.1:9992'+token],stdin=subprocess.DEVNULL,
                            env=dict({k:v for k,v in os.environ.items() if k not in ('LD_PRELOAD','LD_LIBRARY_PATH')},
                                     LD_PRELOAD='/opt/frontend/player-controls.so'))
                        print('PLAYBACK_GROWING_RECORDING='+str(int(menu.playback_active)),flush=True)
                        while child.poll() is None and not stop.wait(0.2): pass
                        terminate(child)
                        print('PLAYBACK_EXIT STATUS='+str(child.returncode),flush=True)
                        proxy.tokens.pop(token,None)
                        if stop.is_set(): break
                        # Discard held-key input from the previous menu.
                        try:
                            while os.read(fd,4096): pass
                        except BlockingIOError: pass
                        buffer=b''
                        menu.message='PLAYBACK FINISHED'
                        publish()
                        child=renderer()
                    else: publish()
                except Exception as exc:
                    menu.message = 'ERROR '+type(exc).__name__+' - CHECK LOG'
                    print('FRONTEND_ACTION_ERROR',type(exc).__name__,str(exc),flush=True)
                    publish()
            stop.wait(0.1)
    finally:
        terminate(child)
        proxy.tokens.clear(); proxy.shutdown(); proxy.server_close()
        os.close(fd); fifo.unlink(missing_ok=True)

def configure(path):
    url=input('Tvheadend URL [http://127.0.0.1:9981]: ').strip() or 'http://127.0.0.1:9981'
    username=input('Tvheadend username [admin]: ').strip() or 'admin'
    config={'url':url,'username':username,'password':getpass.getpass('Tvheadend password: ')}
    api=API(config)
    channels=api.rows('channel/grid')
    profiles=api.rows('dvr/config/grid')
    defaults=[p for p in profiles if p.get('name','')=='']
    if len(defaults)!=1: raise ValueError('Expected one default DVR configuration')
    config['dvr_config_uuid']=identifier(defaults[0]['uuid'])
    path.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    os.fchmod(fd,0o600)
    with os.fdopen(fd,'w') as f: json.dump(config,f)
    print('AUTHENTICATION_OK CHANNELS='+str(len(channels)))

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--configure',action='store_true')
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--config',type=Path,default=Path('/mnt/recording-disk/phoenix-pvr/settings/frontend.json'))
    args=parser.parse_args()
    if args.configure: configure(args.config)
    else:
        config=json.loads(args.config.read_text())
        if args.check:
            menu=Menu(API(config),config.get('dvr_config_uuid',''))
            for page in ('live','guide','recordings','scheduled'):
                menu.page=page;menu.refresh();print(page,len(menu.items))
        else: serve(config)
