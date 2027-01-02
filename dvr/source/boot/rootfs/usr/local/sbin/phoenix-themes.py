#!/usr/bin/env python3
"""Phoenix menu themes: colours, fonts, images and optional extra CSS for the TV menu.

html_frontend.py loads this module into the TV menu process (load_themes) and the web
interface (phoenix-web.py) uses the same ThemeStore through the menu's controller.

The menu (menu.html, guide.css) is written in the "Molten" palette. Its browser is
Chromium 39, which has no CSS variables, so a theme works by swapping colours: every
Molten colour has a role (ROLES), and a theme gives new values for any of those roles.
The menu server rewrites the colours, and the font names, as it sends the page, then adds
/theme.css with the theme's own extra rules. Molten itself changes nothing.

A theme is a folder (or a .zip of one, uploaded on the web page):
  theme.json   required: name, author, version, licence, description, tokens, fonts
  theme.css    optional: extra rules, loaded after the menu's own styles
  preview.png  optional: picture for the web page's theme list
  images/ ...  optional: logo, background and anything theme.css uses
  fonts/ ...   optional: .ttf/.otf/.woff files named in theme.json "fonts"
Built-in themes are kept in this file, or as theme packs beside it
(/usr/local/sbin/phoenix-theme-<id>.zip, for built-in themes with pictures: installed
updaters accept any file in /usr/local/sbin but no folder there). Uploaded themes are
kept on the recording disk.

Pictures for menu pages (theme.json "pages") show in the side panel; header pictures
(theme.json "titles") replace the Phoenix logo. Both are keyed by page or "page:item"
(the highlighted entry, such as "home:live" or "settings:themes"), with "*" for any page.

The file lives in /usr/local/sbin because every Phoenix updater accepts root files there.
"""
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import threading
import zipfile
import zlib

SETTINGS = Path('/mnt/recording-disk/phoenix-pvr/settings')
USER_DIR = Path('/mnt/recording-disk/phoenix-pvr/themes')
PACK_DIR = Path('/usr/local/sbin')          # built-in theme packs: phoenix-theme-<id>.zip
PACK_NAME = re.compile(r'^phoenix-theme-([a-z0-9][a-z0-9-]{0,31})\.zip$')
CHOICE = SETTINGS/'theme.json'
DEFAULT = 'molten'

MAX_ZIP = 8 * 1024 * 1024          # uploaded .zip
MAX_UNPACKED = 16 * 1024 * 1024    # all files in it, unpacked
MAX_FILES = 64
MAX_TEXT = 64 * 1024               # theme.json, theme.css
MAX_THEMES = 20                    # uploaded themes kept on the disk

# Every colour the menu uses, by role, with its Molten value. A theme's "tokens" give new
# values for any of these; a role it leaves out keeps the Molten colour.
ROLES = {
    'background':    ('#000000', 'Page background behind everything'),
    'header':        ('#2f1c13', 'Top of the header fade, current guide row, schedule tabs'),
    'panel':         ('#1d1310', 'Side panel, guide cells, pairing box'),
    'panel_dim':     ('#120b08', 'Empty guide cells, no-video background'),
    'panel_now':     ('#232220', 'Guide cells for programmes on now'),
    'popup':         ('#241c18', 'Option popups'),
    'popup_border':  ('#b98745', 'Option popup border'),
    'text':          ('#f6eee6', 'Main text'),
    'text_2':        ('#c7b6a8', 'Secondary text'),
    'text_3':        ('#97877b', 'Hints, numbers, page subtitles'),
    'text_4':        ('#78695f', 'Dim text, empty cells, muted volume'),
    'line':          ('#3b2c25', 'Rules, row lines, progress tracks, key caps'),
    'spinner':       ('#594234', 'Busy spinner track'),
    'focus_start':   ('#b8320b', 'Selection bar, left end'),
    'focus_mid':     ('#e8650f', 'Selection bar, middle'),
    'focus_end':     ('#f5b42a', 'Selection bar, right end; pairing code'),
    'focus_text':    ('#fffaf0', 'Text on the selection bar'),
    'focus_shadow':  ('#3c0f00', 'Text shadow on the selection bar'),
    'accent':        ('#f0a020', 'Labels, volume bars, setup progress, scrub marker'),
    'recording':     ('#e5302a', 'Recording dots and labels'),
    'live':          ('#ff5a3c', 'LIVE tag on the playback bar'),
    'warning':       ('#e78c21', 'Warnings in the side panel'),
    'error':         ('#ffa37b', 'Setup errors'),
    'key_red':       ('#c62a22', 'The red remote key in hints'),
}
# The menu's three font faces (menu.html, guide.css, guide.js), by role.
FONT_ROLES = {'font_regular': 'Texta Medium', 'font_light': 'Texta Light', 'font_bold': 'Texta Bold'}
IMAGE_ROLES = ('logo', 'background_image')

HEX = re.compile(r'^#[0-9a-fA-F]{6}$')
FAMILY = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 _-]{0,39}$')
THEME_ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,31}$')
PAGE_KEY = re.compile(r'^(\*|[a-z0-9][a-z0-9-]{0,40})(:[a-z0-9][a-z0-9-]{0,40})?$')
MAX_PICTURES = 80
PART = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$')
CSS_HEX = re.compile(r'#[0-9a-fA-F]{6}(?![0-9a-zA-Z_-])')
CSS_RGBA = re.compile(r'rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*([0-9.]+)\s*\)')
CSS_URL = re.compile(r'url\(\s*([\'"]?)(.*?)\1\s*\)', re.S)
TYPES = {'.css': 'text/css; charset=utf-8', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
         '.ttf': 'font/ttf', '.otf': 'font/otf', '.woff': 'font/woff', '.json': 'application/json',
         '.txt': 'text/plain; charset=utf-8', '.md': 'text/plain; charset=utf-8'}
FONT_TYPES = ('.ttf', '.otf', '.woff')
IMAGE_TYPES = ('.png', '.jpg', '.jpeg')
PLAIN_NAMES = ('LICENSE', 'LICENCE', 'README', 'NOTICE', 'COPYING')


class ThemeError(ValueError):
    """A theme that cannot be installed or used. The message is shown to the person."""


def _hex_rgb(value):
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def sanitise_css(text):
    """Extra CSS from a theme: no imports, no escapes, and url() only to the theme's own files
    (rewritten to /theme/<file>). The menu's Content-Security-Policy blocks other sites too."""
    if len(text) > MAX_TEXT:
        raise ThemeError('theme.css is too large (64 KB at most).')
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.S)   # comments are dropped, not checked
    lowered = text.lower()
    for word in ('@import', 'expression', 'javascript:', 'behavior', '-moz-binding', '\\', '<'):
        if word in lowered:
            raise ThemeError('theme.css may not use ' + repr(word) + '.')

    def local(match):
        target = match.group(2).strip()
        _check_path(target, 'theme.css url()')
        if PurePosixPath(target).suffix.lower() not in IMAGE_TYPES + FONT_TYPES:
            raise ThemeError('theme.css may only link to the theme\'s images and fonts.')
        return 'url("/theme/' + target + '")'
    return CSS_URL.sub(local, text)


def _check_path(name, what='file'):
    parts = name.split('/')
    if not name or len(parts) > 3 or not all(PART.match(p) and p not in ('.', '..') for p in parts):
        raise ThemeError(what + ' "' + name[:60] + '" is not a plain file name inside the theme.')
    return name


def _check_meta(meta, files):
    """Validate theme.json against the files in the theme. Returns the cleaned metadata."""
    if not isinstance(meta, dict):
        raise ThemeError('theme.json must hold an object.')
    out = {}
    for key, length in (('name', 40), ('author', 60), ('version', 16), ('licence', 60), ('description', 200)):
        value = meta.get(key, meta.get('license') if key == 'licence' else '')
        if not isinstance(value, (str, int, float)):
            raise ThemeError('theme.json "' + key + '" must be text.')
        value = re.sub(r'[\x00-\x1f\x7f-\x9f]', '', str(value)).strip()[:length]
        out[key] = value
    if not out['name']:
        raise ThemeError('theme.json needs a "name".')
    tokens = meta.get('tokens', {})
    if not isinstance(tokens, dict):
        raise ThemeError('theme.json "tokens" must be an object.')
    clean = {}
    for role, value in tokens.items():
        if role in ROLES:
            if not isinstance(value, str) or not HEX.match(value):
                raise ThemeError('Token "' + role + '" must be a colour like #1a2b3c.')
            clean[role] = value.lower()
        elif role in FONT_ROLES:
            if not isinstance(value, str) or not FAMILY.match(value):
                raise ThemeError('Token "' + role + '" must be a font name.')
            clean[role] = value
        elif role in IMAGE_ROLES:
            if not isinstance(value, str) or PurePosixPath(value).suffix.lower() not in IMAGE_TYPES:
                raise ThemeError('Token "' + role + '" must be a .png or .jpg in the theme.')
            if _check_path(value, role) not in files:
                raise ThemeError('Token "' + role + '" names ' + value + ', which is not in the theme.')
            clean[role] = value
        else:
            raise ThemeError('Unknown token "' + str(role)[:40] + '".')
    out['tokens'] = clean
    fonts = meta.get('fonts', [])
    if not isinstance(fonts, list) or len(fonts) > 6:
        raise ThemeError('theme.json "fonts" must be a list of up to 6 fonts.')
    out['fonts'] = []
    for font in fonts:
        if not isinstance(font, dict) or not FAMILY.match(str(font.get('family', ''))):
            raise ThemeError('Each font needs a "family" name.')
        path = _check_path(str(font.get('file', '')), 'Font file')
        if PurePosixPath(path).suffix.lower() not in FONT_TYPES or path not in files:
            raise ThemeError('Font file ' + path + ' must be a .ttf, .otf or .woff in the theme.')
        out['fonts'].append({'family': font['family'], 'file': path})
    for group in ('pages', 'titles'):
        pictures = meta.get(group, {})
        if not isinstance(pictures, dict) or len(pictures) > MAX_PICTURES:
            raise ThemeError('theme.json "' + group + '" must map pages to pictures (' + str(MAX_PICTURES) + ' at most).')
        out[group] = {}
        for key, value in pictures.items():
            if not isinstance(key, str) or not PAGE_KEY.match(key):
                raise ThemeError('"' + str(key)[:40] + '" in "' + group + '" is not a page name.')
            if (not isinstance(value, str) or PurePosixPath(value).suffix.lower() not in IMAGE_TYPES
                    or _check_path(value, group) not in files):
                raise ThemeError('"' + group + '" picture for ' + key + ' must be a .png or .jpg in the theme.')
            out[group][key] = value
    return out


def _builtin(name, description, tokens, css='', web_css=''):
    return {'name': name, 'author': 'Phoenix', 'version': '1.0', 'licence': 'Part of Phoenix',
            'description': description, 'tokens': tokens, 'fonts': [], 'css': css, 'builtin': True,
            'pages': {}, 'titles': {}, 'web_css': web_css}


# Built-in themes. Molten is the menu as written. Sapphire and High Contrast are drawn in
# CSS only. MythCenter (with pictures) is a theme pack, phoenix-theme-mythcenter.zip
# (dvr/assets/themes), listed fourth when installed beside this file or uploaded.
BUILTIN = {
    'molten': _builtin('Molten', 'Ember red flowing into gold, on warm black. The original look.', {}),
    'sapphire': _builtin('Sapphire', 'Molten in blue: sapphire flowing into ice blue, on cool greys.', {
        'header': '#13203a', 'panel': '#101828', 'panel_dim': '#080d16', 'panel_now': '#1c2230',
        'popup': '#18202e', 'popup_border': '#4f7fb8',
        'text': '#eef2f8', 'text_2': '#b0bccc', 'text_3': '#7f8b9b', 'text_4': '#637080',
        'line': '#253244', 'spinner': '#34465e',
        'focus_start': '#0b3fb8', 'focus_mid': '#1f6fe8', 'focus_end': '#5fb4f5',
        'focus_text': '#f5faff', 'focus_shadow': '#001030', 'accent': '#3fa0f0',
    }, css='#brand img, #bootLogo { -webkit-filter: hue-rotate(190deg) saturate(1.2); filter: hue-rotate(190deg) saturate(1.2); }\n',
       web_css='#webLogo, #pairLogo { filter: hue-rotate(190deg) saturate(1.2); }\n'),
    'high-contrast': _builtin('High Contrast', 'White on black and dark greys, with a white selection bar.', {
        'header': '#262626', 'panel': '#1a1a1a', 'panel_dim': '#0d0d0d', 'panel_now': '#2a2a2a',
        'popup': '#1f1f1f', 'popup_border': '#ffffff',
        'text': '#ffffff', 'text_2': '#e0e0e0', 'text_3': '#c2c2c2', 'text_4': '#9e9e9e',
        'line': '#5c5c5c', 'spinner': '#4a4a4a',
        'focus_start': '#ffffff', 'focus_mid': '#ffffff', 'focus_end': '#ffffff',
        'focus_text': '#000000', 'focus_shadow': '#ffffff', 'accent': '#ffffff',
    }, css=('#brand img, #bootLogo { -webkit-filter: grayscale(1) brightness(1.5); filter: grayscale(1) brightness(1.5); }\n'
            '#list li.sel .dot, .gCell.sel .gDot { background: #e5302a; }\n'
            '.gCell.sel .gArrL, .gCell.sel .gArrR { color: #000000; }\n'
            '#list li.sel, .gCell.sel { text-shadow: none; }\n'
            '#scheduleTabs span.active { color: #000000; }\n'
            '#setupChoices div.selected { color: #000000; }\n'
            '#osdTarget { border-color: #000000; }\n'),
       web_css=('#webLogo, #pairLogo { filter: grayscale(1) brightness(1.5); }\n'
                '.btn.hot, .pad .ok, .epg-event:hover, .epg-event:focus-visible { text-shadow: none; }\n')),
}
ORDER = ('molten', 'sapphire', 'high-contrast', 'mythcenter')   # built-ins first, in this order


def unpack(raw, reserved=()):
    """Check a theme .zip. Returns (theme id, {path: bytes}, metadata). Ids in BUILTIN and
    in reserved (the built-in packs) are refused, so an upload cannot replace them."""
    if len(raw) > MAX_ZIP:
        raise ThemeError('The theme .zip is too large (8 MB at most).')
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        entries = [e for e in archive.infolist() if not e.is_dir()]
    except (zipfile.BadZipFile, ValueError):
        raise ThemeError('That file is not a .zip.') from None
    if not entries or len(entries) > MAX_FILES:
        raise ThemeError('A theme .zip holds 1 to ' + str(MAX_FILES) + ' files.')
    names = [e.filename.replace('\\', '/') for e in entries]
    # A single top folder (as made by "Compress folder") is dropped.
    tops = {n.split('/', 1)[0] for n in names}
    prefix = tops.pop() + '/' if len(tops) == 1 and all('/' in n for n in names) else ''
    files, total = {}, 0
    for entry, name in zip(entries, names):
        if (entry.external_attr >> 16) & 0o170000 == 0o120000:
            raise ThemeError('Links are not allowed in a theme.')
        if entry.flag_bits & 0x1:
            raise ThemeError('Password-protected files are not allowed in a theme.')
        name = _check_path(name[len(prefix):])
        if name in files:
            raise ThemeError('Duplicate file in the theme: ' + name)
        suffix = PurePosixPath(name).suffix.lower()
        if suffix not in TYPES and PurePosixPath(name).stem.upper() not in PLAIN_NAMES:
            raise ThemeError(name + ': only .json, .css, .png, .jpg, fonts and text files are allowed.')
        total += entry.file_size
        if total > MAX_UNPACKED:
            raise ThemeError('The theme is too large unpacked (16 MB at most).')
        with archive.open(entry) as stream:
            data = stream.read(entry.file_size + 1)
        if len(data) != entry.file_size:
            raise ThemeError('The .zip is damaged.')
        files[name] = data
    if 'theme.json' not in files:
        raise ThemeError('The .zip needs a theme.json.')
    if len(files['theme.json']) > MAX_TEXT:
        raise ThemeError('theme.json is too large.')
    try:
        meta = json.loads(files['theme.json'].decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError):
        raise ThemeError('theme.json is not valid JSON.') from None
    clean = _check_meta(meta, files)
    for name in ('theme.css', 'web.css'):
        if name in files:
            try:
                sanitise_css(files[name].decode('utf-8-sig'))
            except UnicodeDecodeError:
                raise ThemeError(name + ' must be UTF-8 text.') from None
    theme_id = str(meta.get('id') or re.sub(r'[^a-z0-9]+', '-', clean['name'].lower()).strip('-'))[:32]
    if not THEME_ID.match(theme_id):
        raise ThemeError('The theme needs an "id" of lower-case letters, digits and dashes.')
    if theme_id in BUILTIN or theme_id in reserved:
        raise ThemeError('"' + theme_id + '" is a built-in theme. Give the theme another id.')
    return theme_id, files, clean


class ThemeStore:
    """Built-in and uploaded themes, the chosen theme, and the CSS rewriting for the menu."""

    def __init__(self, user_dir=USER_DIR, choice=CHOICE, pack_dir=PACK_DIR):
        self.user_dir, self.choice, self.pack_dir = Path(user_dir), Path(choice), Path(pack_dir)
        self.lock = threading.Lock()
        self._cache = None   # (theme id, signature, theme) of the current theme
        self._loaded = {}    # pack path -> (signature, theme)

    def _packs(self):
        """Built-in theme packs beside this file: {theme id: path}."""
        try:
            found = {PACK_NAME.match(p.name).group(1): p for p in self.pack_dir.iterdir()
                     if PACK_NAME.match(p.name) and p.is_file()}
        except OSError:
            return {}
        return {theme_id: path for theme_id, path in found.items() if theme_id not in BUILTIN}

    def _pack(self, theme_id, path):
        signature = self._file_signature(path)
        with self.lock:
            if path in self._loaded and self._loaded[path][0] == signature:
                return self._loaded[path][1]
        found_id, files, meta = unpack(path.read_bytes())
        if found_id != theme_id:
            raise ThemeError(path.name + ' holds theme "' + found_id + '".')
        css = files.get('theme.css', b'').decode('utf-8-sig')
        theme = dict(meta, css=sanitise_css(css) if css else '', builtin=True, files=files,
                     preview='preview.png' in files)
        theme['web_css'] = sanitise_css(files.get('web.css', b'').decode('utf-8-sig'))
        with self.lock:
            self._loaded[path] = (signature, theme)
        return theme

    @staticmethod
    def _file_signature(path):
        info = path.stat()
        return ':'.join(map(str, (info.st_mtime_ns, info.st_size, info.st_ino)))

    # --- themes on the box ------------------------------------------------------------

    def _user(self, theme_id):
        folder = self.user_dir/theme_id
        meta = json.loads((folder/'theme.json').read_text(encoding='utf-8-sig'))
        files = {str(p.relative_to(folder)).replace(os.sep, '/'): None
                 for p in folder.rglob('*') if p.is_file()}
        theme = _check_meta(meta, files)
        css = folder/'theme.css'
        theme['css'] = sanitise_css(css.read_text(encoding='utf-8-sig')) if css.is_file() else ''
        web = folder/'web.css'
        theme['web_css'] = sanitise_css(web.read_text(encoding='utf-8-sig')) if web.is_file() else ''
        theme.update(builtin=False, folder=folder, preview=(folder/'preview.png').is_file())
        return theme

    def _user_ids(self):
        try:
            packs = self._packs()
            return sorted(p.name for p in self.user_dir.iterdir()
                          if p.is_dir() and THEME_ID.match(p.name) and p.name not in BUILTIN and p.name not in packs)
        except OSError:
            return []

    def get(self, theme_id):
        """A theme by id, or None if it is missing or broken."""
        if theme_id in BUILTIN:
            return dict(BUILTIN[theme_id], id=theme_id, preview=False)
        if not isinstance(theme_id, str) or not THEME_ID.match(theme_id):
            return None
        try:
            packs = self._packs()
            if theme_id in packs:
                return dict(self._pack(theme_id, packs[theme_id]), id=theme_id)
            return dict(self._user(theme_id), id=theme_id)
        except (OSError, ValueError, ThemeError):
            return None

    def listing(self):
        current = self.current_id()
        out = []
        order = list(ORDER) + sorted(set(self._packs()) - set(ORDER))
        order += [theme_id for theme_id in self._user_ids() if theme_id not in order]
        for theme_id in order:
            theme = self.get(theme_id)
            if theme is not None:
                out.append({'id': theme_id, 'name': theme['name'], 'author': theme['author'],
                            'version': theme['version'], 'licence': theme['licence'],
                            'description': theme['description'], 'builtin': theme['builtin'],
                            'preview': bool(theme.get('preview')), 'current': theme_id == current})
        return out

    def current_id(self):
        try:
            chosen = json.loads(self.choice.read_text()).get('theme', DEFAULT)
        except (OSError, ValueError, AttributeError):
            chosen = DEFAULT
        if not isinstance(chosen, str) or not THEME_ID.match(chosen):
            return DEFAULT
        if chosen in BUILTIN:
            return chosen
        return chosen if chosen in self._packs() or (self.user_dir/chosen/'theme.json').is_file() else DEFAULT

    def current(self):
        """The chosen theme; Molten if it is missing or broken."""
        return self._current_snapshot()[2]

    def _current_snapshot(self):
        """Keep the identity/signature paired with the exact theme being rendered."""
        theme_id = self.current_id()
        signature = self._signature(theme_id)
        with self.lock:
            if self._cache and self._cache[:2] == (theme_id, signature):
                return self._cache
        theme = self.get(theme_id) or self.get(DEFAULT)
        with self.lock:
            self._cache = (theme_id, signature, theme)
        return theme_id, signature, theme

    def _signature(self, theme_id):
        if theme_id in BUILTIN:
            return ''
        try:
            packs = self._packs()
            if theme_id in packs:
                return 'pack:' + self._file_signature(packs[theme_id])
            folder = self.user_dir/theme_id
            return str(folder.stat().st_ino) + ',' + ','.join(
                p.relative_to(folder).as_posix() + ':' + self._file_signature(p)
                for p in sorted(folder.rglob('*')) if p.is_file())
        except OSError:
            return 'missing'

    def key(self):
        """Changes whenever the menu must reload to show a different theme."""
        theme_id = self.current_id()
        return theme_id + '.' + format(zlib.crc32(self._signature(theme_id).encode()), 'x')

    def select(self, theme_id):
        if self.get(theme_id) is None:
            raise ThemeError('That theme is not installed.')
        self.choice.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.choice.with_name(self.choice.name + '.new')
        temporary.write_text(json.dumps({'theme': theme_id}) + '\n')
        temporary.replace(self.choice)
        return theme_id

    def install(self, raw):
        """Install an uploaded .zip. Replaces an uploaded theme with the same id."""
        theme_id, files, meta = unpack(raw, reserved=self._packs())
        if theme_id not in self._user_ids() and len(self._user_ids()) >= MAX_THEMES:
            raise ThemeError('There are already ' + str(MAX_THEMES) + ' uploaded themes. Delete one first.')
        self.user_dir.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix='.upload-', dir=self.user_dir))
        try:
            for name, data in files.items():
                target = staging.joinpath(*name.split('/'))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            final = self.user_dir/theme_id
            if final.exists():
                old = self.user_dir/('.old-' + theme_id)
                shutil.rmtree(old, ignore_errors=True)
                final.rename(old)
                try:
                    staging.rename(final)
                except OSError:
                    old.rename(final)
                    raise
                shutil.rmtree(old, ignore_errors=True)
            else:
                staging.rename(final)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return {'id': theme_id, 'name': meta['name']}

    def delete(self, theme_id):
        if theme_id in BUILTIN or theme_id in self._packs():
            raise ThemeError('Built-in themes cannot be deleted.')
        if theme_id not in self._user_ids():
            raise ThemeError('That theme is not installed.')
        if self.current_id() == theme_id:
            self.select(DEFAULT)
        shutil.rmtree(self.user_dir/theme_id)
        return True

    # --- what the menu server sends ---------------------------------------------------

    def restyle(self, text, theme=None):
        """Rewrite Molten colours and font names in menu.html, guide.css or guide.js."""
        theme = theme or self.current()
        tokens = theme['tokens']
        if not tokens and not theme.get('fonts'):
            return text
        by_hex = {ROLES[r][0]: v for r, v in tokens.items() if r in ROLES}
        by_rgb = {_hex_rgb(ROLES[r][0]): _hex_rgb(v) for r, v in tokens.items() if r in ROLES and r != 'background'}

        def hex_colour(match):
            return by_hex.get(match.group(0).lower(), match.group(0))

        def rgba(match):
            rgb = by_rgb.get(tuple(int(match.group(i)) for i in (1, 2, 3)))
            return match.group(0) if rgb is None else 'rgba(%d,%d,%d,%s)' % (rgb + (match.group(4),))
        text = CSS_RGBA.sub(rgba, CSS_HEX.sub(hex_colour, text))
        for role, family in FONT_ROLES.items():
            if role in tokens:
                text = text.replace('"' + family + '"', '"' + tokens[role] + '"')
        return text

    def extra_css(self, theme=None):
        """/theme.css: the theme's fonts, background image and its own rules."""
        theme = theme or self.current()
        out = ['/* Phoenix theme: ' + re.sub(r'[^A-Za-z0-9 ._-]', '', theme['name']) + ' */\n']
        for font in theme.get('fonts', []):
            out.append('@font-face { font-family: "%s"; src: url("/theme/%s"); }\n' % (font['family'], font['file']))
        image = theme['tokens'].get('background_image')
        if image:
            out.append('body:not(.playback):not(.standby) { background-image: url("/theme/%s"); '
                       'background-size: cover; background-position: center; }\n' % image)
        out.append(theme.get('css', ''))
        return ''.join(out)

    def asset(self, name, theme=None):
        """A file of the current uploaded theme for /theme/<name>, as (bytes, type) or None."""
        theme = theme or self.current()
        try:
            name = _check_path(name)
        except ThemeError:
            return None

        kind = TYPES.get(PurePosixPath(name).suffix.lower())
        if kind is None or name.endswith(('.json', '.css', '.txt', '.md')):
            return None
        if theme.get('files') is not None:
            data = theme['files'].get(name)
            return (data, kind) if data is not None else None
        if theme.get('folder') is None:
            return None
        try:
            return (theme['folder']/name).read_bytes(), kind
        except OSError:
            return None

    def web_state(self):
        """Shared tokens/assets and web-only rules; TV layout CSS stays on the TV."""
        theme_id, signature, theme = self._current_snapshot()
        key = theme_id + '.' + format(zlib.crc32(signature.encode()), 'x')
        tokens = theme['tokens']
        colours = {role: tokens.get(role, value) for role, (value, _) in ROLES.items()}
        out = [':root {\n']
        out += ['  --phoenix-%s: %s;\n' % (role.replace('_', '-'), value)
                for role, value in colours.items()]
        out.append('  --phoenix-focus-shadow-rgb: %d,%d,%d;\n' % _hex_rgb(colours['focus_shadow']))
        out.append('  --phoenix-popup-rgb: %d,%d,%d;\n' % _hex_rgb(colours['popup']))
        for role, original in FONT_ROLES.items():
            family = tokens.get(role)
            value = '"%s", system-ui, sans-serif' % family if family and family != original else 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'
            out.append('  --phoenix-%s: %s;\n' % (role.replace('_', '-'), value))
        out.append('}\n')
        for font in theme.get('fonts', []):
            out.append('@font-face { font-family: "%s"; src: url("/theme/%s"); font-display: swap; }\n' % (font['family'], font['file']))
        image = tokens.get('background_image')
        if image:
            out.append('body { background-image: url("/theme/%s"); background-size: cover; '
                       'background-position: center; background-attachment: fixed; }\n' % image)
        out.append(theme.get('web_css', ''))
        # The same asset names in a replacement theme must load new bytes.
        css = CSS_URL.sub(lambda m: 'url("%s?k=%s")' % (m.group(2), key), ''.join(out))
        logo = '/theme/' + tokens['logo'] + '?k=' + key if tokens.get('logo') else '/phoenix.png'
        return {'key': key, 'id': theme['id'], 'name': theme['name'], 'css': css,
                'logo': logo, 'color': colours['panel_dim']}

    def preview(self, theme_id):
        theme = self.get(theme_id)
        if theme is None or not theme.get('preview'):
            return None
        found = self.asset('preview.png', theme)
        return found[0] if found else None

    def art(self, theme=None):
        """Page and header pictures for menu.html: {'pages': {key: url}, 'titles': {key: url}}."""
        theme = theme or self.current()
        return {group: {key: '/theme/' + name for key, name in theme.get(group, {}).items()}
                for group in ('pages', 'titles')}

    def logo(self, theme=None):
        """The theme's logo in place of phoenix.png, as (bytes, type), or None."""
        theme = theme or self.current()
        name = theme['tokens'].get('logo')
        return self.asset(name, theme) if name else None


def template():
    """A starting theme.json listing every token with its Molten value (for theme authors)."""
    tokens = {role: value for role, (value, _) in ROLES.items()}
    tokens.update(FONT_ROLES)
    return {'id': 'my-theme', 'name': 'My Theme', 'author': '', 'version': '1.0', 'licence': 'CC-BY-4.0',
            'description': 'Describe the theme in a sentence.', 'tokens': tokens, 'fonts': []}


ThemeStore.template = staticmethod(template)


if __name__ == '__main__':
    import sys
    if sys.argv[1:] == ['--template']:
        print(json.dumps(template(), indent=2))
    elif sys.argv[1:] == ['--roles']:
        for role, (value, note) in ROLES.items():
            print('%-14s %s  %s' % (role, value, note))
    else:
        print('Usage: phoenix-themes.py --template | --roles')
