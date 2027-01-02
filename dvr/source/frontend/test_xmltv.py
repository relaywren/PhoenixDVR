import copy
import gzip
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import test_frontend
import frontend
from epg_settings import EPGSettings
import xmltv

FEED = b'''<?xml version="1.0"?><!DOCTYPE tv SYSTEM "xmltv.dtd"><tv>
<channel id="one"><display-name>Channel One</display-name></channel>
<channel id="two"><display-name>Channel Two</display-name></channel>
<programme channel="one" start="20261123000000 +1100" stop="20261123010000 +1100"><title>News</title></programme>
<programme channel="two" start="20261123000000 +1100" stop="20261123010000 +1100"><title>Film</title></programme></tv>'''


class API:
    def __init__(self):
        self.nodes = {'external': {'type': 'External', 'name': 'XMLTV', 'enabled': False, 'priority': 3},
                      'eit': {'type': 'Over-the-air', 'name': 'EIT: DVB Grabber', 'enabled': True, 'priority': 1},
                      'other': {'type': 'Over-the-air', 'name': 'EIT other', 'enabled': False, 'priority': 2}}
        self.channels = [{'uuid': 'a'*32, 'name': 'Channel One', 'enabled': True,
                          'epgauto': True, 'epggrab': ['existing-source']},
                         {'uuid': 'b'*32, 'name': 'Different name', 'enabled': True,
                          'epgauto': True, 'epggrab': []}]
        self.sources = []
        self.sent = []
        self.saves = []

    def call(self, path, params=None, post=False):
        if path == 'epggrab/module/list':
            return {'entries': [{'uuid': key} for key in self.nodes]}
        if path == 'idnode/load':
            return {'entries': [{'params': [{'id': k, 'value': v} for k, v in self.nodes[params['uuid']].items()]}]}
        if path == 'idnode/save':
            node = json.loads(params['node'])
            self.saves.append(node)
            target = next((c for c in self.channels + self.sources if c['uuid'] == node['uuid']), None)
            if target is None:
                target = self.nodes[node['uuid']]
            target.update(node)
            return {}
        raise AssertionError(path)

    def rows(self, path):
        return copy.deepcopy(self.channels if path == 'channel/grid' else self.sources)

    def send(self, tree, path):
        self.sent.append(tree)
        for channel in tree.findall('channel'):
            if not any(s['id'] == channel.get('id') for s in self.sources):
                self.sources.append({'uuid': 'source-' + channel.get('id'), 'id': channel.get('id'),
                                     'modid': 'xmltv', 'enabled': True, 'update': ['update_chname']})


class XMLTVTests(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = xmltv.Store(Path(self.temporary.name))
        self.api = API()
        self.worker = xmltv.Importer(self.api, self.store, retrieve=lambda *args: FEED, sender=self.api.send)

    def enable(self, mode='supplement', **values):
        config = dict(self.store.config(), mode=mode, url=xmltv.INDEX + 'all/epg.xml', **values)
        self.store.save(config)

    def test_index_includes_new_regions_and_rejects_other_links(self):
        with patch.object(xmltv, 'download', return_value=b'<a href="Known_Region/">K</a><a href="New_Region/">N</a><a href="../">up</a><a href="https://evil/">x</a><a href="epg.xml">x</a>'):
            self.assertEqual(xmltv.discover(), ['Known_Region', 'New_Region'])

    def test_plain_and_gzip_xmltv_and_external_dtd(self):
        for data in (FEED, gzip.compress(FEED)):
            tree, channels = xmltv.parse_feed(data)
            self.assertEqual(channels['one'], ['Channel One'])
            self.assertEqual(len(tree.findall('programme')), 2)

    def test_catalogue_is_bound_to_the_selected_url_and_keeps_tokens_out_of_the_cache(self):
        address = 'https://guide.example/custom.xml?token=private-test-token'
        self.store.save(dict(self.store.config(), url=address))
        self.assertTrue(self.store.cache_catalogue(address, {'one':['Channel One']}))
        self.assertEqual(self.store.catalogue(), {'one':['Channel One']})
        self.assertNotIn('private-test-token', (self.store.base/'xmltv-catalogue.json').read_text())
        newer = 'http://192.0.2.12/other.xml.gz'
        self.store.save(dict(self.store.config(), url=newer))
        self.assertEqual(self.store.catalogue(), {})
        self.assertFalse(self.store.cache_catalogue(address, {'old':['Old channel']}))
        self.assertTrue(self.store.cache_catalogue(newer, {'new':['New channel']}))
        self.assertEqual(self.store.catalogue(), {'new':['New channel']})

    @unittest.skipIf(os.name == 'nt', 'Concurrent rename semantics are verified on the Linux DVR platform')
    def test_concurrent_cache_writers_use_independent_atomic_temporary_files(self):
        barrier = threading.Barrier(2)
        original = json.dumps
        def encode(value, **kwargs):
            barrier.wait(timeout=3)
            return original(value, **kwargs)
        errors = []
        target = self.store.base/'atomic.json'
        def writer(value):
            try: xmltv.write(target, value)
            except Exception as exc: errors.append(exc)
        with patch.object(xmltv.json, 'dumps', side_effect=encode):
            writers = [threading.Thread(target=writer,args=({'writer':i},)) for i in range(2)]
            for thread in writers: thread.start()
            for thread in writers: thread.join(4)
        self.assertEqual(errors, [])
        self.assertIn(xmltv.read(target, {}), ({'writer':0},{'writer':1}))
        self.assertEqual(list(self.store.base.glob('*.new')), [])

    def test_legacy_catalogue_and_tv_mapping_page_remain_compatible(self):
        xmltv.write(self.store.base/'xmltv-catalogue.json', {'one':['Channel One']})
        self.assertEqual(self.store.catalogue(), {'one':['Channel One']})
        self.store.cache_catalogue('', {'two':['Channel Two']})
        menu = frontend.Menu(self.api)
        menu.epg_settings = EPGSettings(self.store)
        menu.epg_settings.channel = self.api.channels[0]
        menu.enter('epg-source')
        self.assertIn(('Channel Two (two)', 'two'), menu.items)

    def test_feed_changed_during_download_is_not_imported_or_published(self):
        self.enable('only')
        def retrieve(*args):
            self.store.save(dict(self.store.config(), url='https://guide.example/new.xml'))
            self.store.cache_catalogue('https://guide.example/new.xml', {'new':['New channel']})
            return FEED
        self.worker.retrieve = retrieve
        result = self.worker.run_once()
        self.assertIn('settings changed', result['message'])
        self.assertEqual(self.api.saves, [])
        self.assertEqual(self.api.sent, [])
        self.assertEqual(self.store.catalogue(), {'new':['New channel']})

    def test_rejects_html_entities_empty_and_bomb_without_api_mutations(self):
        self.enable('only')
        for bad in (b'<html/>', b'<tv/>', b'<!DOCTYPE tv [<!ENTITY x "bad">]><tv/>', gzip.compress(b'x'*100)):
            with patch.object(xmltv, 'MAX_XML', 80):
                self.worker.retrieve = lambda *args: bad
                with self.assertRaises((ValueError, xmltv.ET.ParseError)):
                    self.worker.run_once()
            self.assertEqual(self.api.saves, [])

    def test_supplement_maps_only_exact_names_and_preserves_channel_metadata(self):
        self.enable()
        before = copy.deepcopy(self.api.channels)
        result = self.worker.run_once()
        self.assertEqual(result['mapped'], 1)
        self.assertTrue(self.api.nodes['eit']['enabled'])
        self.assertFalse(self.api.nodes['other']['enabled'])
        self.assertGreater(self.api.nodes['external']['priority'], 2)
        self.assertEqual(self.api.channels[0]['epggrab'], ['existing-source', 'source-one'])
        self.assertEqual(self.api.channels[1], before[1])
        self.assertEqual(self.api.sources[0]['update'], [])
        self.assertEqual([p.get('channel') for p in self.api.sent[-1].findall('programme')], ['one'])
        self.assertFalse(any('name' in c or 'icon' in c or 'number' in c for c in self.api.saves))

    def test_only_supplement_and_off_restore_original_settings_across_restart(self):
        before = copy.deepcopy(self.api.channels)
        self.enable('only')
        self.worker.run_once()
        self.assertFalse(self.api.nodes['eit']['enabled'])
        config = self.store.config()
        config['mode'] = 'supplement'
        self.store.save(config)
        # Even an offline feed must restore aerial updates when fallback is requested.
        self.worker.retrieve = lambda *args: (_ for _ in ()).throw(OSError('offline'))
        with self.assertRaises(OSError):
            self.worker.run_once()
        self.assertTrue(self.api.nodes['eit']['enabled'])
        config['mode'] = 'off'
        self.store.save(config)
        xmltv.Importer(self.api, self.store).run_once()
        self.assertEqual(self.api.channels, before)
        self.assertFalse(self.api.nodes['external']['enabled'])
        self.assertEqual(self.api.nodes['external']['priority'], 3)
        self.assertFalse(self.api.nodes['other']['enabled'])
        self.assertFalse(self.worker.journal.exists())

    def test_manual_mapping_and_unmapping(self):
        self.enable(mapping={'b'*32: 'two'})
        self.assertEqual(self.worker.run_once()['mapped'], 2)
        config = self.store.config()
        config['mapping']['b'*32] = ''
        self.store.save(config)
        self.assertEqual(self.worker.run_once()['mapped'], 1)
        self.assertTrue(self.api.channels[1]['epgauto'])
        self.assertEqual(self.api.channels[1]['epggrab'], [])

    def test_ambiguous_name_requires_mapping_and_populates_catalogue(self):
        self.enable()
        self.worker.retrieve = lambda *args: FEED.replace(b'Channel Two', b'Channel One')
        with self.assertRaisesRegex(ValueError, 'No matching'):
            self.worker.run_once()
        self.assertTrue((self.store.base/'xmltv-catalogue.json').exists())
        self.assertTrue(self.api.nodes['eit']['enabled'])

    def test_failed_socket_does_not_disable_aerial_modules_and_can_restore(self):
        self.enable('only')
        self.worker.sender = lambda *args: (_ for _ in ()).throw(OSError('socket'))
        with self.assertRaises(OSError):
            self.worker.run_once()
        self.assertTrue(self.api.nodes['eit']['enabled'])
        config = self.store.config()
        config['mode'] = 'off'
        self.store.save(config)
        self.worker.run_once()
        self.assertFalse(self.api.nodes['external']['enabled'])

    def test_excluding_last_channel_removes_previous_xmltv_assignment(self):
        before = copy.deepcopy(self.api.channels)
        self.enable('only')
        self.worker.run_once()
        config = self.store.config()
        config['mapping']['a'*32] = ''
        self.store.save(config)
        with self.assertRaisesRegex(ValueError, 'No matching'):
            self.worker.run_once()
        self.assertEqual(self.api.channels, before)
        self.assertTrue(self.api.nodes['eit']['enabled'])

    def test_remote_can_select_region_mode_interval_and_mapping_without_typing(self):
        menu = frontend.Menu(self.api)
        menu.epg_settings = EPGSettings(self.store)
        menu.enter('settings')
        menu.command('DOWN'); menu.command('OK')
        self.assertEqual(menu.page, 'epg-settings')
        menu.command('OK')
        self.assertEqual(menu.page, 'epg-feeds')
        menu.selection = [item[1] for item in menu.items].index('all')
        menu.command('OK')
        self.assertEqual(self.store.config()['url'], xmltv.INDEX + 'all/epg.xml')
        self.assertEqual(self.store.config()['mode'], 'off')
        menu.command('DOWN'); menu.command('OK')
        menu.command('DOWN'); menu.command('OK')
        self.assertEqual(self.store.config()['mode'], 'supplement')
        self.worker.run_once()
        menu.selection = 4; menu.command('OK')
        menu.selection = 1; menu.command('OK')
        self.assertEqual(menu.page, 'epg-source')
        menu.selection = [item[1] for item in menu.items].index('two')
        menu.command('OK')
        self.assertEqual(self.store.config()['mapping']['b'*32], 'two')

    def test_defaults_do_not_enable_network_epg_or_mutate_tvheadend(self):
        self.assertEqual(self.store.config()['mode'], 'off')
        self.worker.run_once()
        self.assertEqual(self.api.saves, [])

    def test_lcn_mapping_preserves_manual_choices_and_channel_metadata(self):
        self.enable(mapping={'b'*32: ''})
        self.api.channels[0].update(number='10.0', name='Different broadcast label')
        self.api.channels[1]['number'] = 20
        self.worker.retrieve = lambda *args: FEED.replace(b'<display-name>Channel One',
            b'<lcn>10</lcn><display-name>Channel One').replace(b'<display-name>Channel Two',
            b'<lcn>20</lcn><display-name>Channel Two')
        before = copy.deepcopy(self.api.channels)
        result = self.worker.run_once()
        self.assertEqual(result['mapped'], 1)
        self.assertEqual(result['channel_mappings']['a'*32]['method'], 'lcn')
        self.assertEqual(result['channel_mappings']['b'*32]['method'], 'excluded')
        for old, new in zip(before, self.api.channels):
            self.assertEqual((old['name'], old['number']), (new['name'], new['number']))
        for sent in self.api.sent:
            self.assertEqual(sent.findall('channel/lcn'), [])

    def test_ambiguous_lcn_needs_name_or_manual_selection(self):
        tree, catalogue = xmltv.parse_feed(FEED.replace(b'<display-name>', b'<lcn>22</lcn><display-name>'))
        channel = {'uuid': 'a', 'number': 22, 'name': 'Unrelated'}
        self.assertEqual(xmltv.match_channels([channel], tree, catalogue, {})[0], {})
        channel['name'] = 'Channel Two'
        self.assertEqual(xmltv.match_channels([channel], tree, catalogue, {})[0], {'a': 'two'})
        self.assertEqual(xmltv.match_channels([channel], tree, catalogue, {'a': 'one'})[0], {'a': 'one'})
        self.assertEqual(xmltv.match_channels([channel], tree, catalogue, {'a': 'missing'})[0], {})

    def test_alias_names_and_duplicate_broadcast_channels_share_guide(self):
        tree, catalogue = xmltv.parse_feed(FEED.replace(b'Channel One', b'7Bravo VIC'))
        channels = [{'uuid': 'a', 'name': '7Bravo Melbourne', 'number': 75},
                    {'uuid': 'b', 'name': '7Bravo VIC', 'number': 65}]
        chosen, details = xmltv.match_channels(channels, tree, catalogue, {})
        self.assertEqual(chosen, {'a': 'one', 'b': 'one'})
        self.assertEqual(details['a']['method'], 'normalized_name')
        catalogue['two'] = ['7Bravo Victoria']
        self.assertNotIn('a', xmltv.match_channels(channels, tree, catalogue, {})[0])
        self.assertNotEqual(xmltv.channel_name('9Gem HD'), xmltv.channel_name('9Gem'))
        for invalid in (0, None, True, '10.1', -1):
            self.assertIsNone(xmltv.channel_number(invalid))

    def test_module_ids_can_change_while_only_mode_preserves_original_states(self):
        self.enable('only')
        self.worker.run_once()
        self.api.nodes = {'new-' + key: value for key, value in self.api.nodes.items()}
        self.api.saves.clear()
        self.enable('supplement')
        self.worker.run_once()
        self.assertTrue(self.api.nodes['new-eit']['enabled'])
        self.assertFalse(self.api.nodes['new-other']['enabled'])
        self.assertFalse(any(n['uuid'] in ('external', 'eit', 'other') for n in self.api.saves))
        self.enable('off')
        self.worker.run_once()
        self.assertFalse(self.api.nodes['new-external']['enabled'])
        self.assertEqual(self.api.nodes['new-external']['priority'], 3)

    def test_legacy_missing_module_ids_are_archived_without_guessing_ota_states(self):
        self.enable()
        self.worker.run_once()
        state = xmltv.read(self.worker.journal, {})
        for node in state['ota'] + [state['xmltv']]:
            node.pop('module_type'); node.pop('module_name')
        xmltv.write(self.worker.journal, state)
        self.api.nodes = {'new-' + key: value for key, value in self.api.nodes.items()}
        self.api.saves.clear()
        self.worker.run_once()
        self.assertTrue(self.api.nodes['new-eit']['enabled'])
        self.assertFalse(self.api.nodes['new-other']['enabled'])
        archive = xmltv.read(self.store.base/'xmltv-orphaned-modules.json', [])
        self.assertEqual({n['uuid'] for n in archive}, {'eit', 'other'})
        self.enable('off')
        self.worker.run_once()
        self.assertFalse(self.api.nodes['new-external']['enabled'])
        self.assertEqual(self.api.nodes['new-external']['priority'], 3)

    def test_remote_selects_alternative_feed_and_displays_safe_label(self):
        menu = frontend.Menu(self.api)
        menu.epg_settings = EPGSettings(self.store)
        menu.enter('epg-feeds')
        menu.selection = [item[1] for item in menu.items].index('xmltv-net-melbourne')
        menu.command('OK')
        self.assertEqual(self.store.config()['url'], xmltv.EXTRA_FEEDS['xmltv-net-melbourne'][1])
        self.assertEqual(self.store.config()['mode'], 'off')
        menu.enter('epg-settings')
        self.assertEqual(menu.items[0][0], 'Feed: Melbourne (XMLTV.net)')
        self.assertEqual(xmltv.feed_label('https://example.org/private?token=secret'), 'example.org')

    def test_full_provider_region_catalogue_retains_special_filenames(self):
        self.assertEqual(len(xmltv.EXTRA_FEEDS), 51)
        for label, filename in xmltv.XMLTV_NET_REGIONS:
            address = 'https://xmltv.net/xml_files/' + filename + '.xml'
            self.assertEqual(xmltv.EXTRA_FEEDS['xmltv-net-' + filename.casefold()],
                             (label + ' (XMLTV.net)', address))
        self.assertIn('xmltv-net-remote_central', xmltv.EXTRA_FEEDS)
        self.assertIn('xmltv-net-goldcoast', xmltv.EXTRA_FEEDS)


if __name__ == '__main__':
    unittest.main()
