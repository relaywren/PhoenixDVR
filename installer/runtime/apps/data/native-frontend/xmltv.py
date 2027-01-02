#!/usr/bin/env python3
"""Persistent XMLTV feed selection and bounded imports through Tvheadend's socket."""
import argparse
import gzip
import hashlib
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import socket
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BASE = Path('/mnt/recording-disk/phoenix-pvr/settings')
INDEX = 'https://i.mjh.nz/au/'
REGIONS = ('Adelaide', 'Brisbane', 'Canberra', 'Darwin', 'Hobart', 'Melbourne', 'Perth', 'Sydney', 'all')
MODES = ('off', 'supplement', 'only')
MODE_NAMES = {'off': 'Aerial EPG only', 'supplement': 'XMLTV + aerial fallback', 'only': 'XMLTV only'}
MAX_XML = 32 * 1024 * 1024
MAX_URL = 2048
XMLTV_NET_REGIONS = (
    ('Adelaide', 'Adelaide'), ('Albany', 'Albany'), ('Albury / Wodonga', 'Albury_Wodonga'),
    ('Ballarat', 'Ballarat'), ('Bendigo', 'Bendigo'), ('Brisbane', 'Brisbane'),
    ('Broken Hill', 'Broken_Hill'), ('Bunbury', 'Bunbury'), ('Cairns', 'Cairns'),
    ('Canberra', 'Canberra'), ('Central Coast NSW', 'Central_Coast'),
    ('Coffs Harbour', 'Coffs_Harbour'), ('Darwin', 'Darwin'), ('Geelong', 'Geelong'),
    ('Gippsland', 'Gippsland'), ('Gold Coast', 'Goldcoast'), ('Griffith', 'Griffith'),
    ('Hobart', 'Hobart'), ('Jurien Bay', 'Jurien_Bay'), ('Launceston', 'Launceston'),
    ('Lismore', 'Lismore'), ('Mackay', 'Mackay'), ('Mandurah', 'Mandurah'),
    ('Melbourne', 'Melbourne'), ('Mildura / Sunraysia', 'Mildura_Sunraysia'),
    ('Newcastle', 'Newcastle'), ('NSW Regional', 'Remote_Central'),
    ('NT Regional', 'NT_Regional'), ('Orange', 'Orange_Dubbo'), ('Perth', 'Perth'),
    ('Port Augusta', 'Port_Augusta'), ('Renmark', 'Renmark'), ('Riverland', 'Riverland'),
    ('QLD Regional', 'QLD_Regional'), ('Rockhampton', 'Rockhampton'),
    ('S.A. Regional', 'SA_Regional'), ('Shepparton', 'Shepparton'),
    ('South Coast NSW', 'South_Coast'), ('South East S.A.', 'South_East_SA'),
    ('Spencer Gulf', 'Spencer_Gulf'), ('Sunshine Coast', 'Sunshine_Coast'),
    ('Sydney', 'Sydney'), ('Tamworth', 'Tamworth'),
    ('Taree / Port Macquarie', 'Taree_Port_Macquarie'),
    ('Tasmania Regional', 'TAS_Regional'), ('Toowoomba', 'Toowoomba'),
    ('Townsville', 'Townsville'), ('W.A. Regional', 'WA_Regional'),
    ('Wagga Wagga', 'Wagga_Wagga'), ('Wide Bay', 'Wide_Bay'), ('Wollongong', 'Wollongong'))
EXTRA_FEEDS = {'xmltv-net-' + filename.casefold():
    (label + ' (XMLTV.net)', 'https://xmltv.net/xml_files/' + filename + '.xml')
    for label, filename in XMLTV_NET_REGIONS}
REGION_WORDS = {n.casefold() for n in REGIONS} | {'vic', 'victoria', 'nsw', 'qld',
    'queensland', 'sa', 'wa', 'nt', 'tas', 'tasmania', 'act', 'australia'}


def feed_label(address):
    for label, feed in EXTRA_FEEDS.values():
        if address == feed:
            return label
    if address.startswith(INDEX):
        return address[len(INDEX):].removesuffix('/epg.xml')
    return urllib.parse.urlsplit(address).hostname or 'Not selected'


def channel_number(value):
    value = str(value)
    if re.fullmatch(r'[0-9]+(?:\.0+)?', value):
        number = int(value.split('.')[0])
        return str(number) if number > 0 else None
    return None


def channel_name(value):
    words = re.findall(r'[^\W_]+', value.casefold())
    while words and words[-1] in REGION_WORDS:
        words.pop()
    return ''.join(words)


def match_channels(channels, tree, catalogue, manual):
    numbers, names, normalized = {}, {}, {}
    for element in tree.findall('channel'):
        key = element.get('id')
        for lcn in element.findall('lcn'):
            number = channel_number(lcn.text)
            if number:
                numbers.setdefault(number, set()).add(key)
        for name in catalogue[key]:
            names.setdefault(name.casefold(), set()).add(key)
            normalized.setdefault(channel_name(name), set()).add(key)
    chosen, details = {}, {}
    for channel in channels:
        if not channel.get('enabled', True):
            continue
        uuid = channel['uuid']
        key, method = manual.get(uuid), 'manual'
        if key is None:
            candidates = numbers.get(channel_number(channel.get('number')), set())
            key, method = None, 'unmatched'
            if len(candidates) == 1:
                key, method = next(iter(candidates)), 'lcn'
            else:
                for lookup, name, kind in ((names, channel.get('name', '').casefold(), 'name'),
                        (normalized, channel_name(channel.get('name', '')), 'normalized_name')):
                    matches = lookup.get(name, set())
                    if candidates:
                        matches = matches & candidates
                    if len(matches) == 1:
                        key, method = next(iter(matches)), kind
                        break
                    if matches:
                        method = 'ambiguous'
                if not key and len(candidates) > 1:
                    method = 'ambiguous'
        elif key == '':
            method = 'excluded'
        elif key not in catalogue:
            method = 'manual_missing'
        if key in catalogue:
            chosen[uuid] = key
        details[uuid] = {'name': channel.get('name', ''), 'number': channel.get('number'),
                         'source': chosen.get(uuid), 'method': method}
    return chosen, details


def read(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', dir=path.parent,
                                         prefix='.'+path.name+'.', suffix='.new', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(value, ensure_ascii=True) + '\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def url(value):
    if not isinstance(value, str) or not value or len(value) > MAX_URL:
        raise ValueError('Expected an HTTP or HTTPS XMLTV URL')
    try:
        parsed = urllib.parse.urlsplit(value)
        invalid = (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
                   or parsed.password or parsed.fragment or parsed.port == 0
                   or any(ord(c) <= 32 or ord(c) == 127 for c in value))
    except ValueError:
        invalid = True
    if invalid:
        raise ValueError('Expected an HTTP or HTTPS XMLTV URL')
    return value


def download(address, limit):
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, request, fp, code, msg, headers, newurl):
            url(newurl)
            return super().redirect_request(request, fp, code, msg, headers, newurl)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), Redirect())
    with opener.open(urllib.request.Request(url(address), headers={
            'User-Agent': 'Phoenix-DVR-XMLTV/1', 'Accept-Encoding': 'identity'}), timeout=30) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Feed exceeds size limit')
    return data


class RegionIndex(HTMLParser):
    def __init__(self):
        super().__init__()
        self.regions = set()

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get('href', '')
        # Only direct child directories; never follow arbitrary index links.
        if tag == 'a' and re.fullmatch(r'[A-Za-z0-9_-]+/', href):
            self.regions.add(href[:-1])


def discover():
    parser = RegionIndex()
    parser.feed(download(INDEX, 256 * 1024).decode('utf-8'))
    if not parser.regions:
        raise ValueError('No regions found in feed index')
    return sorted(parser.regions, key=str.casefold)


def parse_feed(data):
    if data.startswith(b'\x1f\x8b'):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
            data = compressed.read(MAX_XML + 1)
    if len(data) > MAX_XML:
        raise ValueError('Expanded XMLTV exceeds size limit')
    # XMLTV's external DTD declaration is common; ElementTree does not load it.
    # Reject entity declarations, including UTF-16 representations.
    if b'<!ENTITY' in data.replace(b'\x00', b'').upper():
        raise ValueError('XML entities are not supported')
    tree = ET.fromstring(data)
    if tree.tag != 'tv':
        raise ValueError('Expected an XMLTV tv document')
    channels = {}
    for element in tree.findall('channel'):
        key = element.get('id', '')
        if not key or key in channels:
            raise ValueError('Missing or duplicate XMLTV channel ID')
        channels[key] = [n.text.strip() for n in element.findall('display-name') if n.text and n.text.strip()]
    programmes = tree.findall('programme')
    if not channels or not programmes:
        raise ValueError('Feed has no channels or programmes')
    if any(p.get('channel') not in channels or not p.get('start') or not p.get('stop') for p in programmes):
        raise ValueError('Programme is missing its channel or times')
    return tree, channels


def send_xml(tree, path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.settimeout(30)
        stream.connect(str(path))
        stream.sendall(ET.tostring(tree, encoding='utf-8', xml_declaration=True))
        stream.shutdown(socket.SHUT_WR)
        # EOF means the external parser has finished handling this connection.
        while stream.recv(1024):
            pass


class Store:
    def __init__(self, base=BASE):
        self.base = Path(base)

    def config(self):
        value = read(self.base/'xmltv.json', {'mode': 'off', 'url': '', 'hours': 12, 'mapping': {}})
        if value.get('mode') not in MODES or value.get('hours') not in (6, 12, 24):
            raise ValueError('Invalid XMLTV settings')
        if value.get('url'):
            url(value['url'])
        if not isinstance(value.get('mapping'), dict):
            raise ValueError('Invalid channel mapping')
        return value

    def save(self, value):
        if value.get('url'):
            url(value['url'])
        if value['mode'] != 'off' and not value.get('url'):
            raise ValueError('Select a feed first')
        write(self.base/'xmltv.json', value)
        self.refresh()

    def refresh(self):
        write(self.base/'xmltv-request.json', time.time_ns())

    def regions(self):
        return read(self.base/'xmltv-regions.json', {}).get('regions', list(REGIONS))

    def status(self):
        return read(self.base/'xmltv-status.json', {})

    def catalogue(self):
        """Hide a previous feed's channels, while accepting older installed caches."""
        cached = read(self.base/'xmltv-catalogue.json', {})
        if not isinstance(cached, dict):
            return {}
        if cached.get('version') == 1 and isinstance(cached.get('channels'), dict):
            key = hashlib.sha256(self.config()['url'].encode('utf-8')).hexdigest()
            return cached['channels'] if cached.get('feed') == key else {}
        return cached

    def cache_catalogue(self, address, channels):
        if self.config()['url'] != address:
            return False
        write(self.base/'xmltv-catalogue.json', {'version': 1,
              'feed': hashlib.sha256(address.encode('utf-8')).hexdigest(), 'channels': channels})
        return True


class Importer:
    def __init__(self, api, store, socket_path=None, retrieve=download, sender=send_xml):
        self.api, self.store, self.retrieve, self.sender = api, store, retrieve, sender
        self.socket_path = socket_path or store.base.parent/'tvheadend/config/epggrab/xmltv.sock'
        self.journal = store.base/'xmltv-managed.json'

    def save_node(self, **node):
        node.pop('module_type', None)
        node.pop('module_name', None)
        result = self.api.call('idnode/save', {'node': json.dumps(node)}, post=True)
        if result.get('error'):
            raise RuntimeError('Tvheadend rejected EPG configuration')

    def modules(self):
        result = []
        for module in self.api.call('epggrab/module/list')['entries']:
            entry = self.api.call('idnode/load', {'uuid': module['uuid']})['entries'][0]
            values = {p['id']: p.get('value', p.get('default')) for p in entry['params']}
            result.append(dict(values, uuid=module['uuid']))
        return result

    @staticmethod
    def module_snapshot(module, fields):
        return dict({k: module[k] for k in fields}, module_type=module['type'],
                    module_name=module['name'])

    def reconcile_modules(self, state, modules):
        """Module UUIDs change on backend restart; match stable type/name instead."""
        current = {m['uuid']: m for m in modules}
        orphaned = []

        def rebind(node, external=False):
            identity = (node.get('module_type'), node.get('module_name'))
            matches = [m for m in modules if (m.get('type'), m.get('name')) == identity]
            if identity == (None, None):
                matches = [current[node['uuid']]] if node['uuid'] in current else []
                if external and not matches:
                    matches = [m for m in modules if m.get('type') == 'External' and m.get('name') == 'XMLTV']
            if len(matches) != 1:
                orphaned.append(node)
                return None
            module = matches[0]
            return dict(node, uuid=module['uuid'], module_type=module['type'], module_name=module['name'])

        state['ota'] = [result for node in state.get('ota', []) if (result := rebind(node))]
        if state.get('xmltv'):
            state['xmltv'] = rebind(state['xmltv'], external=True)
        known = {n['uuid'] for n in state['ota']}
        state['ota'] += [self.module_snapshot(m, ('uuid', 'enabled')) for m in modules
                         if m.get('type') == 'Over-the-air' and m['uuid'] not in known]
        if orphaned:
            path = self.store.base/'xmltv-orphaned-modules.json'
            archive = read(path, [])
            for node in orphaned:
                if node not in archive:
                    archive.append(node)
            write(path, archive)
        write(self.journal, state)

    def restore(self, state, channels=True):
        for node in state.get('ota', []):
            self.save_node(**node)
        if channels:
            current = {c['uuid'] for c in self.api.rows('channel/grid')}
            for node in state.get('channels', []):
                if node['uuid'] in current:
                    self.save_node(**node)
            sources = {c['uuid'] for c in self.api.rows('epggrab/channel/grid')}
            for node in state.get('sources', []):
                if node['uuid'] in sources:
                    self.save_node(**node)
            if state.get('xmltv'):
                self.save_node(**state['xmltv'])

    def run_once(self):
        config = self.store.config()
        state = read(self.journal, {})
        modules = self.modules() if state or config['mode'] != 'off' else []
        if state:
            self.reconcile_modules(state, modules)
        if config['mode'] == 'off':
            if state:
                self.restore(state)
                self.journal.unlink(missing_ok=True)
            return {'message': 'Aerial EPG only', 'mapped': 0}
        if config['mode'] == 'supplement' and state:
            self.restore(state, channels=False)
        # Validate the complete response before changing the working EPG configuration.
        tree, catalogue = parse_feed(self.retrieve(config['url'], MAX_XML))
        if self.store.config() != config:
            return {'message': 'EPG settings changed; waiting to refresh the selected feed.', 'mapped': 0}
        external = next((m for m in modules if m.get('type') == 'External' and m.get('name') == 'XMLTV'), None)
        if not external:
            raise RuntimeError('External XMLTV grabber is unavailable')
        if not state:
            state = {'xmltv': self.module_snapshot(external, ('uuid', 'enabled', 'priority')),
                     'ota': [self.module_snapshot(m, ('uuid', 'enabled')) for m in modules
                             if m.get('type') == 'Over-the-air'], 'channels': [], 'sources': []}
            write(self.journal, state)  # Persist restoration data before any mutation.
        priority = max([int(m.get('priority', 0)) for m in modules if m.get('type') == 'Over-the-air'] + [0]) + 1
        self.save_node(uuid=external['uuid'], enabled=True, priority=priority)
        channels = self.api.rows('channel/grid')
        chosen, details = match_channels(channels, tree, catalogue, config['mapping'])
        selected = set(chosen.values())
        has_programmes = any(p.get('channel') in selected for p in tree.findall('programme'))
        if not chosen or not has_programmes:
            self.restore(state)
            self.journal.unlink(missing_ok=True)
            self.store.cache_catalogue(config['url'], catalogue)
            raise ValueError('No matching channels. Open Channel mapping.')
        # Bootstrap source IDs with private labels to avoid automatic name matching.
        bootstrap = ET.Element('tv')
        for key in set(chosen.values()):
            element = ET.SubElement(bootstrap, 'channel', id=key)
            ET.SubElement(element, 'display-name').text = 'Phoenix XMLTV ' + key
        self.sender(bootstrap, self.socket_path)
        sources = {c['id']: c for c in self.api.rows('epggrab/channel/grid') if c.get('modid') == 'xmltv'}
        if any(key.replace('/', '#') not in sources for key in chosen.values()):
            raise RuntimeError('Tvheadend did not register XMLTV channels')
        saved = {c['uuid'] for c in state['channels']}
        # Restore channels no longer selected (changed feed, mapping, or a new scan).
        current = {c['uuid'] for c in channels}
        for node in state['channels']:
            if node['uuid'] not in chosen and node['uuid'] in current:
                self.save_node(**node)
        for channel in channels:
            key = chosen.get(channel['uuid'])
            if key is None:
                continue
            if channel['uuid'] not in saved:
                state['channels'].append({k: channel.get(k, True if k == 'epgauto' else [])
                                          for k in ('uuid', 'epgauto', 'epggrab')})
                write(self.journal, state)
            source = sources[key.replace('/', '#')]
            if source['uuid'] not in {s['uuid'] for s in state.get('sources', [])}:
                state.setdefault('sources', []).append({k: source.get(k, [] if k == 'update' else True)
                                                       for k in ('uuid', 'enabled', 'update')})
                write(self.journal, state)
            self.save_node(uuid=source['uuid'], enabled=True, update=[])
            original = next(c for c in state['channels'] if c['uuid'] == channel['uuid'])
            xmltv_ids = {c['uuid'] for c in sources.values()}
            links = [v for v in original['epggrab'] if v not in xmltv_ids]
            self.save_node(uuid=channel['uuid'], epgauto=False, epggrab=links + [source['uuid']])
        # Import only selected sources and programmes. Do not import provider icons or LCNs.
        filtered = ET.Element('tv')
        for key in selected:
            element = ET.SubElement(filtered, 'channel', id=key)
            ET.SubElement(element, 'display-name').text = 'Phoenix XMLTV ' + key
        for programme in tree.findall('programme'):
            if programme.get('channel') in selected:
                filtered.append(programme)
        self.sender(filtered, self.socket_path)
        if config['mode'] == 'only':
            if not state['ota']:
                raise RuntimeError('Cannot identify aerial EPG modules')
            for node in state['ota']:
                self.save_node(uuid=node['uuid'], enabled=False)
        else:
            self.restore(state, channels=False)
        self.store.cache_catalogue(config['url'], catalogue)
        return {'message': 'XMLTV refreshed: %d/%d channels mapped' % (len(chosen), len(details)),
                'mapped': len(chosen), 'total_channels': len(details), 'channel_mappings': details,
                'feed_channels': len(catalogue),
                'last_success': time.time(), 'url': config['url']}

    def loop(self, stop):
        last, request, next_run, next_index = None, None, 0, 0
        while not stop.is_set():
            now = time.time()
            if now >= next_index:
                try:
                    write(self.store.base/'xmltv-regions.json', {'regions': discover(), 'updated': now})
                except Exception:
                    pass  # Keep cached/bundled choices; importing can still work.
                next_index = now + 86400
            try:
                config = self.store.config()
                wanted = read(self.store.base/'xmltv-request.json', None)
                if config != last or wanted != request or now >= next_run:
                    previous = self.store.status()
                    write(self.store.base/'xmltv-status.json', dict(previous, message='Refreshing EPG...'))
                    try:
                        result = self.run_once()
                        write(self.store.base/'xmltv-status.json', result)
                        next_run = now + config['hours'] * 3600
                    except Exception as exc:
                        # Never log URLs (which may include private feed tokens).
                        message = str(exc) if isinstance(exc, ValueError) else 'Feed refresh failed; retrying in 5 minutes'
                        write(self.store.base/'xmltv-status.json', dict(previous, message=message[:160], error=True))
                        next_run = now + 300
                    last, request = config, wanted
            except Exception:
                next_run = now + 300
            stop.wait(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    # Import by path because a native renderer preload can also be called frontend.so.
    import importlib.util
    spec = importlib.util.spec_from_file_location('xmltv_frontend', Path(__file__).with_name('frontend.py'))
    frontend = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(frontend)
    api = frontend.API(read(BASE/'frontend.json', {}))
    worker = Importer(api, Store())
    if args.once:
        worker.run_once()
    else:
        stop = threading.Event()
        worker.loop(stop)


if __name__ == '__main__':
    main()
