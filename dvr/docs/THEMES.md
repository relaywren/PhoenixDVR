# Making a Phoenix menu theme

A theme changes the colours, fonts and pictures of the TV menu and web interface.
It does not change the layout. Select it on the TV or in web Settings > TV and web
themes: open web pages update within two seconds without losing their current
page, guide position or entered values. Start from `docs/themes/example/` (the
"Forest" theme), or download Starter theme.json from web Settings.

## What goes in a theme

A folder, uploaded as a `.zip` on the Phoenix web page (Settings > TV themes > Choose .zip):

| File | Needed | What it is |
| --- | --- | --- |
| `theme.json` | yes | Name, author, version, licence, description, colours, fonts |
| `theme.css` | no | Extra CSS rules, loaded after the menu's own styles |
| `web.css` | no | Extra CSS rules for the phone/computer web interface |
| `preview.png` | no | A 1280x720 screenshot, shown in the web page's theme list |
| `images/...` | no | Logo, background, or pictures that `theme.css` uses (.png, .jpg) |
| `fonts/...` | no | Fonts named in `theme.json` (.ttf, .otf, .woff) |
| `LICENSE` | for sharing | The terms people may use the theme under |

Limits: 8 MB zipped, 16 MB unpacked, 64 files. Only the file types above and plain text
files are accepted. File names use letters, digits, `_`, `-` and `.`, at most two folders
deep.

## theme.json

```json
{
  "id": "forest",
  "name": "Forest",
  "author": "Your name",
  "version": "1.0",
  "licence": "CC0-1.0",
  "description": "One sentence shown on the TV and the web page.",
  "tokens": { "panel": "#0f1d14", "focus_mid": "#3f9a3a", "font_regular": "Droid Sans",
              "logo": "images/logo.png", "background_image": "images/background.jpg" },
  "fonts": [ { "family": "Droid Sans", "file": "fonts/DroidSans.ttf" } ]
}
```

`id` uses lower-case letters, digits and dashes. Uploading a theme with the same id again
replaces it. The ids of the built-in themes (molten, sapphire, high-contrast,
mythcenter) cannot be used.

### Colour tokens

Each token takes a colour like `#1a2b3c`. A token you leave out keeps its Molten colour.
The web interface uses the same roles for its pages, guide, buttons and popups.
Existing themes inherit this automatically, even without a web.css file.

| Token | Molten | Used for |
| --- | --- | --- |
| background | #000000 | Page background behind everything |
| header | #2f1c13 | Top of the header fade, current guide row, schedule tabs |
| panel | #1d1310 | Side panel, guide cells, pairing box |
| panel_dim | #120b08 | Empty guide cells, no-video background |
| panel_now | #232220 | Guide cells for programmes on now |
| popup | #241c18 | Option popups |
| popup_border | #b98745 | Option popup border |
| text | #f6eee6 | Main text |
| text_2 | #c7b6a8 | Secondary text |
| text_3 | #97877b | Hints, numbers, page subtitles |
| text_4 | #78695f | Dim text, empty cells, muted volume |
| line | #3b2c25 | Rules, row lines, progress tracks, key caps |
| spinner | #594234 | Busy spinner track |
| focus_start | #b8320b | Selection bar, left end |
| focus_mid | #e8650f | Selection bar, middle |
| focus_end | #f5b42a | Selection bar, right end; pairing code |
| focus_text | #fffaf0 | Text on the selection bar |
| focus_shadow | #3c0f00 | Text shadow on the selection bar |
| accent | #f0a020 | Labels, volume bars, setup progress, scrub marker |
| recording | #e5302a | Recording dots and labels |
| live | #ff5a3c | LIVE tag on the playback bar |
| warning | #e78c21 | Warnings in the side panel |
| error | #ffa37b | Setup errors |
| key_red | #c62a22 | The red remote key in hints |

On the box, `phoenix-themes.py --roles` prints this list and `--template` prints a
theme.json with every token.

### Pictures for each page

`pages` puts a picture in the side panel, and `titles` puts one in the header in place of
the Phoenix logo. Each maps a page to a .png or .jpg in the theme. A key is a page
(`home`, `settings`, `live`, `guide`, `recordings`, `scheduled`, `network`, `themes` and
the other Settings pages), or `page:item` for the highlighted entry on that page, or `*`
for any page. The most specific key wins.

```json
"pages":  { "home:live": "images/tv.png", "home:settings": "images/setup.png",
            "settings:themes": "images/palette.png", "settings": "images/setup.png" },
"titles": { "home": "images/house.png", "*": "images/setup.png" }
```

Home entries are `live`, `guide`, `recordings`, `scheduled` and `settings`. Settings
entries are `device-info`, `epg-settings`, `network`, `restart`, `power-off`,
`channel-config`, `updates`, `timeshift-options`, `remote-control`,
`recording-options`, `hdmi-audio` and `themes`. Page pictures are 160x160 unless
theme.css sizes `#metaArt.on`; while one shows, the panel has the class `art`, so
`#meta.art #metaTitle { display: none; }` hides the text under it. The header picture's
box is `#brand.art`. `dvr/assets/themes/mythcenter` uses all of this.

### Font and picture tokens

- `font_regular`, `font_light`, `font_bold`: font family names in place of the menu's
  Texta Medium, Texta Light and Texta Bold. Add each font file to `fonts` in theme.json.
  Only include fonts whose licence lets you share them, such as Droid Sans (Apache 2.0)
  or GNU FreeFont (GPL with the font exception). The Texta fonts must not be put in a theme.
- `logo`: a .png or .jpg used in place of the Phoenix logo (shown at 47x46 and 140x137).
- `background_image`: a 1280x720 .png or .jpg behind the menu. It is not shown during
  playback.

## theme.css

Extra rules for anything the colour tokens do not cover, such as rounded corners or a
gradient background. The menu runs in Chromium 39: no CSS variables, no CSS grid and no
flex `gap`. Use `-webkit-` prefixes for filters and transforms. `url()` may only name the
theme's own images and fonts, by a path such as `images/glow.png`. `@import`, backslash
escapes and links to other sites are refused.

Useful selectors: `#header`, `#list li` and `#list li.sel` (menu rows and the selected
row), `#meta` (side panel), `#hints b` (key caps), `.gCell` and `.gCell.sel` (guide
cells), `#osd` and `#osdFill` (playback bar), `body.overlay` (menu over live TV),
`body.playback` (watching).

## Testing a theme

Upload it, then choose Use theme. Both the TV and web page change within a few seconds. If the TV becomes
hard to read, choose Molten on the web page, or go to Settings > Themes on the TV. A
theme that cannot be read falls back to Molten by itself.

## Web companion styles

The web interface inherits colour tokens, custom fonts, logo and background_image.
Its default fonts are the device's system fonts; TV-only Texta fonts are not copied
into a theme or downloaded to the browser. Background/font/logo URLs change with
the theme revision so replacing an active upload refreshes those assets too.

Keep TV layout rules in theme.css and web layout rules in optional web.css. The
files are independent: TV selectors such as #list or #meta do not style the web
interface. web.css follows the same size, UTF-8 and local-image/font URL rules as
theme.css, including refusal of external links, imports and script content. Web
browsers can use CSS variables such as var(--phoenix-panel),
var(--phoenix-focus-mid) and var(--phoenix-font-regular). Token names replace
underscores with dashes after the --phoenix- prefix.

Useful web selectors are header, nav, .card, .btn.hot, .pad .ok, .epg-event,
.epg-event.current, .epg-event:focus-visible and .sheet-box. The built-in MythCenter
pack includes a web.css companion for its blue backdrop and green glass controls.
Sapphire and High Contrast include corresponding web logo/contrast rules.

Switch themes while a guide, programme popup or form is open. The appearance and
current-theme indicators should change without closing the page or clearing input.
Also test replacing the active upload, deleting it (which returns to Molten), and
switching back from a theme with custom fonts/backgrounds to one without them.

## MythTV themes

MythTV themes are written for MythTV's own screens, so they cannot be loaded directly.
You can recreate one: take its colours from the `fontdef` and `shape` entries in its
`base.xml` and `menu-ui.xml`, and its background and selection pictures, then put them in
a Phoenix theme. Check the MythTV theme's licence before you share pictures from it.
