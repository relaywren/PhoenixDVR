"""Custom feeds load asynchronously before replacing the paired user's EPG feed."""
import gzip
import http.server
import json
from pathlib import Path
import tempfile
import threading
import time
import urllib.error
from unittest.mock import patch

import test_web_interface as wi
import test_xmltv as xt
import xmltv


class CustomFeedTests(wi.Base):
    req = wi.ServerTests.req
    pair = wi.ServerTests.pair

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.store = self.c.menu.epg_settings.store = xmltv.Store(self.base)
        self.server = wi.web.WebServer(self.c, wi.hf.native, port=0,
            devices=wi.web.Devices(self.base/'devices.json'), address='127.0.0.1')
        self.server.names = {'phoenix'}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close); self.addCleanup(self.server.shutdown)
        self.cookie = ''; self.pair()
        self.original = dict(self.store.config(), url=xmltv.INDEX+'all/epg.xml', mapping={wi.CHANNEL:'old'})
        self.store.save(self.original)
        self.store.cache_catalogue(self.original['url'], {'old':['Old feed']})

    def post(self, body):
        return self.req('POST', '/api/settings/epg', body)

    def wait_for_load(self):
        deadline = time.monotonic()+4
        while time.monotonic() < deadline:
            status, data, _ = self.req('GET', '/api/settings/epg')
            self.assertEqual(status, 200)
            if data['feed_load']['state'] != 'loading': return data
            time.sleep(.01)
        self.fail('Custom XMLTV load did not finish')

    def test_plain_and_gzip_feeds_load_while_aerial_only_and_use_existing_mapping(self):
        for i, payload in enumerate((xt.FEED, gzip.compress(xt.FEED))):
            address = 'https://guide.example/custom-%d.xml?token=private-test-token' % i
            with patch.object(xmltv, 'download', return_value=payload) as download:
                self.assertTrue(self.post({'action':'load','url':address})[1]['ok'])
                data = self.wait_for_load()
                download.assert_called_once_with(address, xmltv.MAX_XML)
            self.assertEqual(data['feed_load']['state'], 'ready')
            self.assertEqual(self.store.config()['url'], address)
            self.assertEqual(self.store.config()['mode'], 'off')
            self.assertEqual(self.store.config()['mapping'], {})
            self.assertEqual(data['catalogue'], {'one':['Channel One'],'two':['Channel Two']})
            self.assertEqual(self.post({'channel':wi.CHANNEL,'source':'two'})[0], 200)
            self.assertEqual(self.store.config()['mapping'], {wi.CHANNEL:'two'})
        self.assertEqual(self.c.menu.page, 'home')

    def test_custom_feed_can_be_enabled_and_persisted_then_replaced_by_a_preset(self):
        with patch.object(xmltv, 'download', return_value=xt.FEED):
            self.assertEqual(self.post({'action':'load','url':'https://guide.example/list.xml','mode':'supplement','hours':6})[0], 200)
            data = self.wait_for_load()
        self.assertEqual(data['feed_load']['state'], 'ready')
        reloaded = xmltv.Store(self.base)
        self.assertEqual((reloaded.config()['mode'],reloaded.config()['hours']), ('supplement',6))
        self.assertEqual(reloaded.catalogue()['one'], ['Channel One'])
        self.assertTrue((self.base/'xmltv-request.json').exists())
        preset = data['feeds'][0]
        self.assertEqual(self.post({'feed':preset['id']})[0], 200)
        current = self.req('GET','/api/settings/epg')[1]
        self.assertEqual(current['config']['url'], preset['url'])
        self.assertEqual(current['catalogue'], {})
        self.assertEqual(current['feed_load']['state'], 'idle')

    def test_same_url_reload_retains_manual_mappings(self):
        with patch.object(xmltv, 'download', return_value=xt.FEED):
            self.assertEqual(self.post({'action':'load','url':self.original['url']})[0], 200)
            self.assertEqual(self.wait_for_load()['feed_load']['state'], 'ready')
        self.assertEqual(self.store.config()['mapping'], self.original['mapping'])

    def test_invalid_urls_are_refused_before_starting_a_download(self):
        bad = [None, '', 3, 'file:///tmp/guide.xml', 'ftp://guide.example/guide.xml',
               'https://user:pass@guide.example/epg.xml', 'https://guide.example:bad/guide.xml',
               'https://guide.example:65536/guide.xml', 'https://guide.example:0/guide.xml',
               'https://guide.example/guide.xml#fragment', 'https://guide.example/\nsecret',
               'https://guide.example/'+'x'*2048]
        with patch.object(xmltv, 'download') as download:
            for address in bad:
                with self.subTest(address=address):
                    self.assertEqual(self.post({'action':'load','url':address})[0], 400)
            download.assert_not_called()
        self.assertEqual(self.store.config(), self.original)

    def test_failed_download_or_parse_preserves_current_feed_and_redacts_errors(self):
        for result in (b'<html/>', b'<tv/>', b'<tv',
                       urllib.error.URLError('https://guide.example/?token=do-not-echo')):
            kwargs = {'side_effect':result} if isinstance(result, Exception) else {'return_value':result}
            with patch.object(xmltv, 'download', **kwargs):
                self.assertEqual(self.post({'action':'load','url':'https://guide.example/new.xml'})[0], 200)
                data = self.wait_for_load()
            self.assertEqual(data['feed_load']['state'], 'error')
            self.assertNotIn('do-not-echo', data['feed_load']['message'])
            self.assertIn('previous feed was kept', data['feed_load']['message'])
            self.assertEqual(self.store.config(), self.original)
            self.assertEqual(self.store.catalogue(), {'old':['Old feed']})

    def test_background_load_does_not_block_requests_or_overwrite_new_tv_settings(self):
        entered, release = threading.Event(), threading.Event()
        def download(*args):
            entered.set(); release.wait(3); return xt.FEED
        with patch.object(xmltv, 'download', side_effect=download):
            self.assertEqual(self.post({'action':'load','url':'https://guide.example/new.xml'})[0], 200)
            self.assertTrue(entered.wait(1))
            try:
                self.assertEqual(self.req('GET','/api/settings/live')[0], 200)
                self.assertEqual(self.post({'action':'load','url':'https://guide.example/second.xml'})[0], 400)
                self.assertEqual(self.post({'hours':24})[0], 400)
                changed = dict(self.original, hours=24)
                self.store.save(changed)  # A concurrent change from the television.
            finally:
                release.set()
            data = self.wait_for_load()
        self.assertEqual(data['feed_load']['state'], 'error')
        self.assertIn('settings changed', data['feed_load']['message'])
        self.assertEqual(self.store.config(), changed)

    def test_custom_load_still_requires_pairing_and_post_guards(self):
        self.cookie = ''
        with patch.object(xmltv, 'download') as download:
            self.assertEqual(self.post({'action':'load','url':'https://guide.example/new.xml'})[0], 401)
            download.assert_not_called()

    def test_real_http_redirect_and_gzip_feed_load(self):
        payload = gzip.compress(xt.FEED)
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                if self.path == '/redirect':
                    self.send_response(302); self.send_header('Location','/guide.xml.gz'); self.end_headers()
                else:
                    self.send_response(200); self.send_header('Content-Length',str(len(payload))); self.end_headers(); self.wfile.write(payload)
        upstream = http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        threading.Thread(target=upstream.serve_forever,daemon=True).start()
        try:
            address = 'http://127.0.0.1:%d/redirect' % upstream.server_address[1]
            self.assertEqual(self.post({'action':'load','url':address,'mode':'supplement'})[0], 200)
            data = self.wait_for_load()
            self.assertEqual(data['feed_load']['state'], 'ready')
            self.assertEqual(set(data['catalogue']), {'one','two'})
        finally:
            upstream.shutdown(); upstream.server_close()
