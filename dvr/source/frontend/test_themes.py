"""Menu themes (rootfs/usr/local/sbin/phoenix-themes.py), the TV menu's Themes page and the
web interface's theme list, upload, apply and delete."""
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch
import warnings
import zipfile

import test_web_interface as twi
from test_web_interface import hf, web

HERE = Path(__file__).resolve().parent
THEMES_FILE = HERE.parents[0]/'boot/rootfs/usr/local/sbin/phoenix-themes.py'
ASSETS = HERE.parents[1]/'assets/themes'   # theme pack folders (binary inputs, outside source/)
IMPORTED_ASSETS = tempfile.TemporaryDirectory()
spec = importlib.util.spec_from_file_location('phoenix_themes', THEMES_FILE)
themes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(themes)
builder_spec = importlib.util.spec_from_file_location('build_theme_packs', HERE.parents[1]/'tools/build-theme-packs.py')
builder = importlib.util.module_from_spec(builder_spec)
builder_spec.loader.exec_module(builder)
if not (ASSETS/'mythcenter/theme.json').is_file():
    # Use the same restoration path as the public source build command.
    ASSETS = builder.restore_sources(Path(IMPORTED_ASSETS.name), HERE.parents[1]/'inputs/runtime')
# Theme packs built fresh from assets/themes (the .zip files are build outputs, not in git).
PACK_DIR = tempfile.TemporaryDirectory()
PACKS = Path(PACK_DIR.name)
for _folder in sorted(p for p in ASSETS.iterdir() if p.is_dir()):
    builder.build(_folder, PACKS/('phoenix-theme-' + _folder.name + '.zip'))

MENU = (HERE/'menu.html').read_text(encoding='utf-8-sig')
GUIDE_CSS = (HERE/'guide.css').read_text(encoding='utf-8-sig')
GUIDE_JS = (HERE/'guide.js').read_text(encoding='utf-8-sig')


def tearDownModule():
    PACK_DIR.cleanup()
    IMPORTED_ASSETS.cleanup()

# Pages the menu can show (frontend.Menu), for checking theme picture keys.
MENU_PAGES = {'home', 'settings', 'live', 'guide', 'events', 'confirm', 'recordings', 'scheduled', 'setup',
              'device-info', 'network', 'net-iface', 'net-edit', 'wifi', 'updates', 'epg-settings',
              'timeshift-options', 'timeshift-size', 'timeshift-custom', 'remote-control', 'volume-config',
              'volume-result', 'recording-options', 'hdmi-audio', 'themes', 'channel-config',
              'channels-enabled', 'rescan-confirm', 'restart', 'power-off'}
NEUTRAL = {'#ffffff', '#fff', '#000'}   # left alone by every theme (white dots, caption boxes)


def make_zip(files, top=''):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as archive:
        for name, data in files.items():
            archive.writestr(top + name, data if isinstance(data, bytes) else data.encode())
    return out.getvalue()


def theme_json(**extra):
    meta = {'id': 'night', 'name': 'Night', 'author': 'Tester', 'version': '2', 'licence': 'CC0',
            'description': 'Dark test theme', 'tokens': {'panel': '#112233', 'accent': '#00ff00'}}
    meta.update(extra)
    return json.dumps(meta)


class Store(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = themes.ThemeStore(self.root/'themes', self.root/'settings'/'theme.json', PACKS)


class PaletteTests(unittest.TestCase):
    def test_every_menu_colour_has_a_role(self):
        """New colours in menu.html or guide.css need a role, or themes would miss them."""
        known = {value for value, _ in themes.ROLES.values()}
        for name, text in (('menu.html', MENU), ('guide.css', GUIDE_CSS)):
            for colour in re.findall(r'#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b', text):
                self.assertIn(colour.lower(), known | NEUTRAL, name + ' ' + colour)
            for r, g, b in re.findall(r'rgba\((\d+),\s*(\d+),\s*(\d+),', text):
                rgb = '#%02x%02x%02x' % (int(r), int(g), int(b))
                self.assertIn(rgb, known | {'#000000'}, name + ' rgba ' + rgb)

    def test_role_values_are_unique(self):
        values = [value for value, _ in themes.ROLES.values()]
        self.assertEqual(len(values), len(set(values)))

    def test_fonts_in_the_menu_are_the_font_roles(self):
        for family in themes.FONT_ROLES.values():
            self.assertIn('"' + family + '"', MENU)


class PackTests(Store):
    def test_source_export_restores_missing_folder_and_rebuilds_the_pack(self):
        runtime=self.root/'runtime';runtime.mkdir()
        original=PACKS/'phoenix-theme-mythcenter.zip'
        (runtime/original.name).write_bytes(original.read_bytes())
        destination=self.root/'assets'
        (destination/'another-theme').mkdir(parents=True)
        builder.restore_sources(destination,runtime)
        rebuilt=self.root/'rebuilt.zip'
        builder.build(destination/'mythcenter',rebuilt)
        self.assertEqual(rebuilt.read_bytes(),original.read_bytes())
        # Local edits are preserved; incomplete folders are diagnosed rather than overwritten.
        css=destination/'mythcenter/theme.css';css.write_text('/* author edit */')
        builder.restore_sources(destination,runtime)
        self.assertEqual(css.read_text(),'/* author edit */')
        css.unlink()
        with self.assertRaisesRegex(ValueError,'Incomplete theme source folder'):
            builder.restore_sources(destination,runtime)

    def test_missing_companion_has_an_actionable_error(self):
        with self.assertRaisesRegex(ValueError,'import-runtime.py'):
            builder.restore_sources(self.root/'assets',self.root/'no-runtime')

    def test_invalid_companion_pack_cannot_write_outside_the_source_folder(self):
        runtime=self.root/'runtime';runtime.mkdir()
        (runtime/'phoenix-theme-mythcenter.zip').write_bytes(make_zip({
            'theme.json':theme_json(id='mythcenter'),'../escape.png':b'bad'}))
        with self.assertRaisesRegex(ValueError,'path|name|folder|allowed'):
            builder.restore_sources(self.root/'assets',runtime)
        self.assertFalse((self.root/'escape.png').exists())

    def test_packs_are_reproducible_and_hold_their_folders(self):
        folders = sorted(p for p in ASSETS.iterdir() if p.is_dir())
        self.assertTrue(folders)
        for folder in folders:
            again = self.root/('again-' + folder.name + '.zip')
            builder.build(folder, again)
            built = PACKS/('phoenix-theme-' + folder.name + '.zip')
            self.assertEqual(again.read_bytes(), built.read_bytes(), folder.name)
            with zipfile.ZipFile(built) as archive:
                packed = {name: archive.read(name) for name in archive.namelist()}
            expected = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob('*') if p.is_file()}
            self.assertEqual(packed, expected, folder.name)

    def test_a_pack_also_installs_as_an_upload(self):
        raw = (PACKS/'phoenix-theme-mythcenter.zip').read_bytes()
        store = themes.ThemeStore(self.root/'themes', self.root/'theme.json', self.root/'no-packs')
        self.assertEqual(store.install(raw)['id'], 'mythcenter')
        self.assertEqual([t['id'] for t in store.listing()], list(themes.ORDER))
        self.assertFalse(store.get('mythcenter')['builtin'])

    def test_mythcenter_pack_is_built_in_with_pictures(self):
        theme = self.store.get('mythcenter')
        self.assertTrue(theme['builtin'])
        self.assertEqual(theme['tokens']['background_image'], 'images/background.png')
        art = self.store.art(theme)
        self.assertEqual(art['pages']['settings:themes'], '/theme/images/pages/appearance.png')
        self.assertEqual(art['titles']['home'], '/theme/images/titles/main.png')
        self.store.select('mythcenter')
        self.assertTrue(self.store.key().startswith('mythcenter.'))
        data, kind = self.store.asset('images/pages/setup.png')
        self.assertEqual((data[:4], kind), (b'\x89PNG', 'image/png'))
        self.assertTrue(self.store.preview('mythcenter').startswith(b'\x89PNG'))
        self.assertIn('@font-face { font-family: "Droid Sans Bold"', self.store.extra_css())
        self.assertIn('url("/theme/images/button_on.png")', self.store.extra_css())
        with self.assertRaises(themes.ThemeError):
            self.store.delete('mythcenter')
        with self.assertRaises(themes.ThemeError):   # an upload cannot replace a built-in pack
            self.store.install(make_zip({'theme.json': theme_json(id='mythcenter')}))
        for key in theme['pages']:   # every picture key names a menu page
            self.assertIn(key.split(':')[0], MENU_PAGES, key)

    def test_store_without_packs_lists_the_css_themes(self):
        store = themes.ThemeStore(self.root/'themes', self.root/'theme.json', self.root/'no-packs')
        self.assertEqual([t['id'] for t in store.listing()], list(themes.ORDER[:3]))
        (self.root/'theme.json').write_text('{"theme": "mythcenter"}')
        self.assertEqual(store.current_id(), 'molten')

    def test_page_pictures_are_checked(self):
        for pages in ({'Home!': 'a.png'}, {'home': 'missing.png'}, {'home': 'theme.css'}, {'home:x:y': 'a.png'}):
            with self.assertRaises(themes.ThemeError, msg=str(pages)):
                self.store.install(make_zip({'theme.json': theme_json(pages=pages), 'a.png': b'P', 'theme.css': ''}))
        self.store.install(make_zip({'theme.json': theme_json(pages={'home:live': 'a.png', '*': 'a.png'},
                                                              titles={'settings': 'a.png'}), 'a.png': b'P'}))
        self.assertEqual(self.store.art(self.store.get('night')),
                         {'pages': {'home:live': '/theme/a.png', '*': '/theme/a.png'}, 'titles': {'settings': '/theme/a.png'}})


class AuthorDocsTests(Store):
    DOCS = HERE.parents[1]/'docs'

    def test_the_example_theme_installs(self):
        folder = self.DOCS/'themes'/'example'
        raw = make_zip({p.name: p.read_bytes() for p in folder.iterdir()}, top='example/')
        self.assertEqual(self.store.install(raw)['id'], 'forest')

    def test_the_guide_lists_every_role(self):
        guide = (self.DOCS/'THEMES.md').read_text(encoding='utf-8')
        for role, (value, note) in themes.ROLES.items():
            self.assertIn('| %s | %s | %s |' % (role, value, note), guide)


class RestyleTests(Store):
    def test_molten_changes_nothing(self):
        molten = self.store.get('molten')
        for text in (MENU, GUIDE_CSS, GUIDE_JS):
            self.assertEqual(self.store.restyle(text, molten), text)
        self.assertEqual(self.store.current_id(), 'molten')

    def test_built_in_themes_replace_every_colour_they_name(self):
        for theme_id in themes.ORDER[1:]:
            theme = self.store.get(theme_id)
            self.assertIsNotNone(theme, theme_id)
            out = self.store.restyle(MENU + GUIDE_CSS, theme)
            for role, value in theme['tokens'].items():
                if role not in themes.ROLES:
                    continue
                self.assertNotIn(themes.ROLES[role][0], out.lower(), theme_id + ' ' + role)
                rgb = 'rgba(%d,%d,%d,' % themes._hex_rgb(value)
                self.assertTrue(value in out.lower() or rgb in out, theme_id + ' ' + role)
            if theme_id in themes.BUILTIN:   # CSS-only built-ins pass the upload rules as written
                self.assertEqual(themes.sanitise_css(theme['css']), theme['css'])

    def test_rgba_keeps_alpha_and_black_overlays_stay_black(self):
        theme = {'tokens': {'header': '#102030', 'background': '#050505'}, 'fonts': []}
        out = self.store.restyle('a{background:rgba(47,28,19,0.88)} b{background:rgba(0,0,0,0.55);color:#000000}', theme)
        self.assertIn('rgba(16,32,48,0.88)', out)
        self.assertIn('rgba(0,0,0,0.55)', out)
        self.assertIn('#050505', out)

    def test_longer_hex_like_words_are_left_alone(self):
        theme = {'tokens': {'panel': '#102030'}, 'fonts': []}
        self.assertEqual(self.store.restyle('#1d1310aa #1d1310-x', theme), '#1d1310aa #1d1310-x')

    def test_fonts_are_swapped_by_name(self):
        theme = {'tokens': {'font_light': 'Droid Sans'}, 'fonts': [{'family': 'Droid Sans', 'file': 'fonts/d.ttf'}],
                 'name': 'T', 'css': ''}
        self.assertIn('"Droid Sans"', self.store.restyle(GUIDE_CSS, theme))
        self.assertNotIn('"Texta Light"', self.store.restyle(MENU, theme))
        self.assertIn('@font-face { font-family: "Droid Sans"; src: url("/theme/fonts/d.ttf"); }',
                      self.store.extra_css(theme))


class InstallTests(Store):
    def test_replacing_the_selected_theme_invalidates_same_second_cache(self):
        self.store.install(make_zip({'theme.json': theme_json(tokens={'panel':'#112233'})}))
        self.store.select('night')
        path = self.store.user_dir/'night/theme.json'
        stamp = int(path.stat().st_mtime)
        os.utime(path, (stamp, stamp))
        self.assertEqual(self.store.current()['tokens']['panel'], '#112233')
        before = self.store.key()
        self.store.install(make_zip({'theme.json': theme_json(tokens={'panel':'#445566'})}))
        os.utime(path, (stamp, stamp))
        self.assertNotEqual(self.store.key(), before)
        self.assertEqual(self.store.current()['tokens']['panel'], '#445566')

    def test_failed_replacement_restores_the_selected_theme(self):
        self.store.install(make_zip({'theme.json': theme_json()}))
        self.store.select('night')
        rename = Path.rename
        def fail_staging(path, target):
            if path.name.startswith('.upload-'):
                raise OSError('replacement failed')
            return rename(path, target)
        with patch.object(Path, 'rename', fail_staging), self.assertRaises(OSError):
            self.store.install(make_zip({'theme.json': theme_json(version='3')}))
        self.assertEqual(self.store.current()['version'], '2')
        self.assertEqual([p.name for p in self.store.user_dir.iterdir()], ['night'])

    def test_duplicate_zip_paths_are_refused(self):
        raw = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with zipfile.ZipFile(raw, 'w') as archive:
                archive.writestr('theme.json', theme_json())
                archive.writestr('theme.json', theme_json(version='3'))
        with self.assertRaisesRegex(themes.ThemeError, 'Duplicate'):
            self.store.install(raw.getvalue())

    def test_install_select_serve_and_delete(self):
        raw = make_zip({'theme.json': theme_json(tokens={'panel': '#112233', 'logo': 'images/logo.png',
                                                          'background_image': 'images/bg.jpg'}),
                        'theme.css': '#meta { background: url(images/bg.jpg); }',
                        'images/logo.png': b'PNG', 'images/bg.jpg': b'JPG', 'preview.png': b'PRE',
                        'LICENSE': 'CC0'}, top='Night/')
        self.assertEqual(self.store.install(raw), {'id': 'night', 'name': 'Night'})
        listing = {t['id']: t for t in self.store.listing()}
        self.assertEqual(list(listing)[:4], list(themes.ORDER))
        self.assertTrue(listing['night']['preview'])
        self.assertFalse(listing['night']['builtin'])
        before = self.store.key()
        self.store.select('night')
        self.assertNotEqual(self.store.key(), before)
        self.assertTrue(self.store.key().startswith('night.'))
        self.assertIn('#112233', self.store.restyle(GUIDE_CSS))
        css = self.store.extra_css()
        self.assertIn('url("/theme/images/bg.jpg")', css)
        self.assertEqual(self.store.asset('images/logo.png'), (b'PNG', 'image/png'))
        self.assertEqual(self.store.logo(), (b'PNG', 'image/png'))
        self.assertIsNone(self.store.asset('theme.json'))
        self.assertIsNone(self.store.asset('../settings/theme.json'))
        self.assertEqual(self.store.preview('night'), b'PRE')
        # Replacing it with a new version keeps one copy.
        self.store.install(make_zip({'theme.json': theme_json(version='3')}))
        self.assertEqual(self.store.get('night')['version'], '3')
        self.assertEqual([p.name for p in (self.root/'themes').iterdir()], ['night'])
        # Deleting the theme in use goes back to Molten.
        self.assertTrue(self.store.delete('night'))
        self.assertEqual(self.store.current_id(), 'molten')
        with self.assertRaises(themes.ThemeError):
            self.store.delete('molten')

    def test_a_broken_theme_falls_back_to_molten(self):
        self.store.install(make_zip({'theme.json': theme_json()}))
        self.store.select('night')
        (self.root/'themes'/'night'/'theme.json').write_text('{broken')
        self.assertEqual(self.store.current()['name'], 'Molten')
        (self.root/'settings'/'theme.json').write_text('{"theme": "../../etc"}')
        self.assertEqual(self.store.current_id(), 'molten')
        (self.root/'settings'/'theme.json').write_text('{"theme": []}')
        self.assertEqual(self.store.current_id(), 'molten')

    def test_bad_uploads_are_refused(self):
        good = {'theme.json': theme_json()}
        cases = {
            'not a zip': b'hello',
            'no theme.json': make_zip({'readme.txt': 'x'}),
            'bad json': make_zip({'theme.json': '{'}),
            'escape': make_zip(dict(good, **{'../evil.png': b'x'})),
            'script': make_zip(dict(good, **{'menu.js': 'alert(1)'})),
            'html': make_zip(dict(good, **{'index.html': '<p>'})),
            'builtin id': make_zip({'theme.json': theme_json(id='molten')}),
            'bad id': make_zip({'theme.json': theme_json(id='Bad Id!')}),
            'bad colour': make_zip({'theme.json': theme_json(tokens={'panel': 'red; x: y'})}),
            'unknown token': make_zip({'theme.json': theme_json(tokens={'cursor': '#000000'})}),
            'missing logo': make_zip({'theme.json': theme_json(tokens={'logo': 'logo.png'})}),
            'font name': make_zip({'theme.json': theme_json(tokens={'font_bold': '"x";}'})}),
            'import': make_zip(dict(good, **{'theme.css': '@import url(x.css);'})),
            'remote url': make_zip(dict(good, **{'theme.css': 'a{background:url(http://example.com/x.png)}'})),
            'root url': make_zip(dict(good, **{'theme.css': 'a{background:url(/api/view)}'})),
            'escapes': make_zip(dict(good, **{'theme.css': 'a{background:u\\72l(x.png)}'})),
            'too large': b'PK' + b'\0' * (themes.MAX_ZIP + 1),
        }
        for name, raw in cases.items():
            with self.assertRaises(themes.ThemeError, msg=name):
                self.store.install(raw)
        self.assertEqual(self.store._user_ids(), [])

    def test_links_in_the_zip_are_refused(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as archive:
            archive.writestr('theme.json', theme_json())
            link = zipfile.ZipInfo('images/logo.png')
            link.external_attr = 0o120777 << 16
            archive.writestr(link, '/etc/passwd')
        with self.assertRaises(themes.ThemeError):
            self.store.install(out.getvalue())

    def test_template_lists_every_role_and_installs(self):
        template = themes.template()
        self.assertEqual(set(template['tokens']), set(themes.ROLES) | set(themes.FONT_ROLES))
        self.store.install(make_zip({'theme.json': json.dumps(template)}))
        self.assertEqual(self.store.get('my-theme')['name'], 'My Theme')
        # Molten values in a theme reproduce Molten.
        self.assertEqual(self.store.restyle(MENU, self.store.get('my-theme')), MENU)


class MenuTests(twi.Base):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.store = themes.ThemeStore(Path(folder.name)/'themes', Path(folder.name)/'theme.json', PACKS)

    def test_themes_page_needs_the_theme_store(self):
        self.c.menu.enter('settings')
        self.assertNotIn('themes', [item for _, item in self.c.menu.items])
        self.c.menu.back()
        self.c.themes = self.c.menu.themes = self.store
        self.c.menu.enter('settings')
        self.assertIn(('Themes', 'themes'), self.c.menu.items)

    def test_choose_a_theme_on_the_tv(self):
        self.c.themes = self.c.menu.themes = self.store
        self.c.menu.enter('settings')
        self.c.menu.enter('themes')
        view = self.c.view()
        self.assertEqual(view['page'], 'themes')
        self.assertTrue(view['theme'].startswith('molten.'))
        self.assertEqual(view['rows'][0], '\u2713 Molten')
        self.assertEqual(view['item'], 'molten')
        self.assertIn('Ember red', view['status'])
        self.c.menu.command('DOWN')
        self.assertIn('blue', self.c.view()['status'])
        self.c.menu.command('OK')
        view = self.c.view()
        self.assertEqual(self.store.current_id(), 'sapphire')
        self.assertTrue(view['theme'].startswith('sapphire.'))
        self.assertEqual(view['rows'][:2], ['\u2610 Molten', '\u2713 Sapphire'])
        self.c.menu.command('BACK')
        self.assertEqual(self.c.menu.page, 'settings')

    def test_no_store_means_no_theme_in_the_view(self):
        self.assertNotIn('theme', self.c.view())
        self.assertEqual(hf.themed_page(MENU, None), MENU)

    def test_page_and_styles_are_served_in_the_theme(self):
        self.c.themes = self.store
        self.store.install(make_zip({'theme.json': theme_json(tokens={'panel': '#112233', 'logo': 'logo.png'}),
                                     'logo.png': b'LOGO', 'theme.css': '#title { color: #abcdef; }'}))
        self.store.select('night')
        server = hf.MenuServer(self.c, MENU, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        port = server.server_address[1]

        def get(path):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            conn.request('GET', path, headers={'Host': '127.0.0.1:%d' % port})
            reply = conn.getresponse()
            data = reply.read(); conn.close()
            return reply.status, data, reply.getheader('Content-Type')
        status, page, _ = get('/')
        page = page.decode()
        self.assertEqual(status, 200)
        key = self.store.key()
        self.assertIn('<link rel="stylesheet" href="/theme.css?k=%s">' % key, page)
        self.assertIn('window.PHOENIX_THEME = "%s"; window.PHOENIX_ART = {"pages": {}, "titles": {}};' % key, page)
        self.assertLess(page.index('/guide.css'), page.index('/theme.css'))
        self.assertIn('#112233', page)
        self.assertNotIn('#1d1310', page)
        self.assertIn(b'#112233', get('/guide.css')[1])
        self.assertIn(b'#abcdef', get('/theme.css?k=' + key)[1])
        self.assertEqual(get('/theme/logo.png')[:2], (200, b'LOGO'))
        self.assertEqual(get('/phoenix.png')[1], b'LOGO')
        self.assertEqual(get('/theme/theme.json')[0], 404)
        self.assertEqual(get('/theme/../theme.json')[0], 404)

    def test_menu_reloads_when_the_theme_changes(self):
        self.assertIn('function themeChanged(data)', MENU)
        self.assertIn('if (busy || themeChanged(data)) { return; }', MENU)
        self.assertIn('if (themeChanged(next)) { return; }', MENU)
        self.assertIn('<img id="metaArt" alt="">', MENU)
        self.assertIn('renderArt(view);', MENU)

    def test_loader_tolerates_a_missing_or_broken_module(self):
        missing = Path(tempfile.gettempdir())/'no-such-phoenix-themes.py'
        self.assertIsNone(hf.load_themes(missing))
        with tempfile.TemporaryDirectory() as folder:
            broken = Path(folder)/'phoenix-themes.py'
            broken.write_text('raise RuntimeError("boom")\n')
            self.assertIsNone(hf.load_themes(broken))
        self.assertIsNotNone(hf.load_themes(THEMES_FILE))

    def test_a_failing_store_never_breaks_the_page(self):
        class Broken:
            def key(self): raise OSError('disk')
            def restyle(self, text): raise OSError('disk')
            def extra_css(self): raise OSError('disk')
            def logo(self): raise OSError('disk')
        self.assertEqual(hf.themed_page(MENU, Broken()), MENU)
        self.assertEqual(hf.themed_text(GUIDE_CSS, Broken()), GUIDE_CSS)
        self.assertEqual(hf.theme_css(Broken()), '')
        self.assertIsNone(hf.theme_logo(Broken()))


class WebTests(twi.Base):
    req = twi.ServerTests.req
    pair = twi.ServerTests.pair

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.store = themes.ThemeStore(Path(folder.name)/'themes', Path(folder.name)/'theme.json', PACKS)
        self.c.themes = self.c.menu.themes = self.store
        self.devices = web.Devices(Path(folder.name)/'web-devices.json')
        self.server = web.WebServer(self.c, hf.native, port=0, devices=self.devices, address='127.0.0.1')
        self.server.names = {'phoenix'}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.cookie = ''

    def upload(self, raw, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_address[1], timeout=5)
        sent = {'Host': '192.0.2.5', 'Content-Type': 'application/zip', 'X-Phoenix': '1'}
        if self.cookie:
            sent['Cookie'] = 'phoenix_web=' + self.cookie
        sent.update(headers or {})
        conn.request('POST', '/api/themes/upload', raw, sent)
        reply = conn.getresponse()
        data = json.loads(reply.read()); conn.close()
        return reply.status, data

    def test_themes_need_pairing(self):
        self.assertEqual(self.req('GET', '/api/themes')[0], 401)
        self.assertEqual(self.upload(make_zip({'theme.json': theme_json()}))[0], 401)
        self.assertEqual(self.req('POST', '/api/themes/apply', {'id': 'sapphire'})[0], 401)
        self.assertEqual(self.store.current_id(), 'molten')

    def test_selected_theme_styles_the_initial_web_page_and_public_assets(self):
        self.store.install(make_zip({'theme.json':theme_json(tokens={'panel':'#112233', 'logo':'images/logo.png',
            'background_image':'images/bg.png','font_regular':'Custom Font'}, fonts=[{'family':'Custom Font','file':'fonts/test.woff'}]),
            'images/logo.png':b'LOGO','images/bg.png':b'BG','fonts/test.woff':b'FONT',
            'theme.css':'#list { color: #123456; }', 'web.css':'.card { background-image:url(images/bg.png); }'}))
        self.store.select('night')
        status, state, reply = self.req('GET','/api/theme')
        self.assertEqual(status,200)
        self.assertEqual(state['key'],self.store.key())
        self.assertIn('--phoenix-panel: #112233;',state['css'])
        self.assertIn('--phoenix-font-regular: "Custom Font"',state['css'])
        self.assertIn('font-display: swap',state['css'])
        self.assertIn('/theme/images/bg.png?k='+state['key'],state['css'])
        self.assertNotIn('#list',state['css'])
        self.assertNotIn('.card',self.store.extra_css())
        self.assertEqual(reply.getheader('Cache-Control'),'no-store')
        status, page, reply = self.req('GET','/')
        self.assertEqual(status,200)
        self.assertIn(state['css'].encode(),page)
        self.assertIn(('let currentThemeKey = "'+state['key']+'";').encode(),page)
        self.assertIn(b'font-src \'self\'',reply.getheader('Content-Security-Policy').encode())
        for path, data in (('/theme/images/logo.png',b'LOGO'),('/theme/images/bg.png',b'BG'),('/theme/fonts/test.woff',b'FONT')):
            self.assertEqual(self.req('GET',path+'?k='+state['key'])[:2],(200,data))
        for path in ('/theme/../theme.json','/theme/theme.json','/theme/web.css','/theme/missing.png'):
            self.assertEqual(self.req('GET',path)[0],404)
        self.assertEqual(self.req('GET','/api/recordings')[0],401)
        self.assertEqual(self.req('GET','/api/theme',host='evil.example')[0],403)

    def test_tv_selection_replacement_and_deletion_change_the_web_theme_key(self):
        original = self.req('GET','/api/theme')[1]
        self.c.menu.enter('themes');self.c.menu.command('DOWN');self.c.menu.command('OK')
        selected = self.req('GET','/api/theme')[1]
        self.assertEqual(selected['id'],'sapphire')
        self.assertNotEqual(original['key'],selected['key'])
        self.assertIn('--phoenix-panel: #101828;',selected['css'])
        for colour in ('#123456','#234567'):
            self.store.install(make_zip({'theme.json':theme_json(tokens={'panel':colour}), 'web.css':'.card { border-radius:2px; }'}))
            self.store.select('night')
            latest = self.req('GET','/api/theme')[1]
            self.assertNotEqual(selected['key'],latest['key'])
            selected = latest
        self.store.delete('night')
        reset = self.req('GET','/api/theme')[1]
        self.assertEqual(reset['id'],'molten')
        self.assertNotIn('border-radius:2px',reset['css'])

    def test_all_builtins_supply_web_palettes_and_mythcenter_web_assets(self):
        for theme_id in themes.ORDER:
            self.store.select(theme_id)
            state = self.req('GET','/api/theme')[1]
            self.assertEqual(state['id'],theme_id)
            self.assertIn('--phoenix-focus-mid:',state['css'])
        self.assertIn('Droid Sans',state['css'])
        self.assertIn('/theme/images/button_on.png?k=',state['css'])
        self.assertIn('/theme/images/background.png?k=',state['css'])
        self.assertNotIn('#list li',state['css'])

    def test_web_css_is_validated_without_weakening_theme_rules(self):
        for css in ('@import url(x.css);','a{background:url(http://example.com/x.png)}',
                    'a{background:url(../outside.png)}','</style><script>bad</script>',b'\xff'):
            with self.assertRaises(themes.ThemeError):
                self.store.install(make_zip({'theme.json':theme_json(),'web.css':css}))

    def test_theme_switch_during_render_cannot_stamp_old_css_with_the_new_key(self):
        self.store.install(make_zip({'theme.json':theme_json(tokens={'panel':'#123456'})}))
        self.store.select('night')
        original = self.store.get
        def change_while_reading(theme_id):
            theme = original(theme_id)
            self.store.choice.write_text(json.dumps({'theme':'sapphire'}))
            return theme
        with patch.object(self.store,'get',side_effect=change_while_reading):
            old = self.store.web_state()
        new = self.store.web_state()
        self.assertTrue(old['key'].startswith('night.'))
        self.assertIn('--phoenix-panel: #123456;',old['css'])
        self.assertTrue(new['key'].startswith('sapphire.'))
        self.assertIn('--phoenix-panel: #101828;',new['css'])

    def test_unavailable_themes_leave_a_working_default_web_page(self):
        self.c.themes = None
        self.assertEqual(self.req('GET','/api/theme')[1]['id'],'molten')
        self.assertIn(b'id="webTheme"',self.req('GET','/')[1])

    def test_list_upload_apply_and_delete(self):
        self.pair()
        listing = self.req('GET', '/api/themes')[1]['themes']
        self.assertEqual([t['id'] for t in listing], list(themes.ORDER))
        self.assertTrue(listing[0]['current'])
        status, data = self.upload(make_zip({'theme.json': theme_json(), 'preview.png': b'PRE'}))
        self.assertEqual((status, data['ok'], data['id']), (200, True, 'night'))
        self.assertEqual(self.req('GET', '/api/themes/preview/night.png')[1], b'PRE')
        self.assertEqual(self.req('GET', '/api/themes/preview/molten.png')[0], 404)
        self.assertTrue(self.req('POST', '/api/themes/apply', {'id': 'night'})[1]['ok'])
        self.assertEqual(self.store.current_id(), 'night')
        self.assertTrue(self.c.view()['theme'].startswith('night.'))
        self.assertTrue(self.req('POST', '/api/themes/delete', {'id': 'night'})[1]['ok'])
        self.assertEqual(self.store.current_id(), 'molten')
        status, data, _ = self.req('POST', '/api/themes/delete', {'id': 'molten'})
        self.assertEqual((status, data['message']), (400, 'Built-in themes cannot be deleted.'))

    def test_bad_uploads_show_their_reason(self):
        self.pair()
        status, data = self.upload(make_zip({'theme.json': theme_json(), 'x.js': '1'}))
        self.assertEqual(status, 400)
        self.assertIn('only .json, .css', data['message'])
        status, data = self.upload(make_zip({'theme.json': theme_json()}), headers={'X-Phoenix': ''})
        self.assertEqual(status, 403)
        status, data = self.upload(make_zip({'theme.json': theme_json()}), headers={'Origin': 'http://evil.example'})
        self.assertEqual(status, 403)
        status, data = self.upload(b'x' * 10, headers={'Content-Length': str(web.MAX_THEME_UPLOAD + 1)})
        self.assertEqual(status, 413)
        self.assertEqual(self.store._user_ids(), [])

    def test_template_download(self):
        self.pair()
        status, data, reply = self.req('GET', '/api/themes/template.json')
        self.assertEqual(status, 200)
        self.assertIn('attachment', reply.getheader('Content-Disposition'))
        self.assertEqual(data['tokens']['focus_mid'], '#e8650f')

    def test_box_without_themes_says_so(self):
        self.pair()
        self.c.themes = None
        status, data, _ = self.req('GET', '/api/themes')
        self.assertEqual(status, 503)
        self.assertIn('Update Phoenix', data['message'])

    def test_settings_page_has_the_themes_section(self):
        for text in ('function themesSection(t)', "api('/api/themes')", '/api/themes/upload', 'Starter theme.json'):
            self.assertIn(text, web.PAGE)


if __name__ == '__main__':
    unittest.main()
