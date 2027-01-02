# Web settings

The web Settings tab groups the on-device settings into keyboard-accessible native
disclosure sections. Device information opens initially; other sections can be
expanded independently. Open sections survive page refresh actions and explicit
theme selection. Automatic theme observation changes styles without rebuilding
settings forms or losing entered values.

| On-device function | Web section and behavior |
| --- | --- |
| Device info | Device information and power: version, addresses, uptime and TV state; disk, tuner and stream information have their own sections. |
| Themes | Existing shared theme selection, upload and deletion, inside Themes. |
| Enable / disable channels | Channel enable / disable and scanning: includes disabled channels; changes update the TV channel/guide caches and stop a disabled current live channel. |
| Rescan channels | Confirmed start, progress refresh, stop, retry, save found channels and completion. Uses the shared setup workflow and refuses an active or imminent recording. |
| EPG settings | Preset or custom HTTP/HTTPS feed, source mode, refresh interval, refresh now and per-channel XMLTV mapping. A changed URL clears old mappings; loading the same URL retains them. |
| Live TV | Default/custom buffer size, menu overlay, last-channel resume and continuous buffering. Available space is checked again when saving. |
| Scheduled Recording Options | Retention, deletion after playback, pre/post padding and series duplicate handling from the default DVR profile. Only editable choices advertised by the connected backend are accepted. |
| HDMI Audio | PCM or Dolby Passthrough, using the same saved preference and runtime audio file as the TV menu. A failed runtime update restores the previous audio preference. |
| AirPlay | On/off, code on the TV for a new phone, picture (Low delay / Balanced / Smooth) and sound delay, using the same viewing settings as the TV page; shows the setup name, whether AirPlay is ready or mirroring (or what stopped it starting), a code a phone is waiting for, and the paired phones by name with Forget paired phones (confirmed; the TV page has the same with a count). |
| (web only) Watching in the browser | Off, H.264 only or H.264 plus SD conversion for Watch here; says when FFmpeg is missing and how many browsers are watching. See BROWSER-VIDEO.md. |
| (web only) Programme pictures (TMDB) | Check and save a TMDB key, or remove it. Only titles are sent; pictures are cached on the recording disk and served by the box. |
| Network configuration | Ethernet/Wi-Fi DHCP or static addresses, subnet mask, gateway and DNS. The existing network tool validates and saves before applying; the other interface is retained. |
| Wi-Fi network | Status, import the old firmware's saved network, on/off and forget. Passwords are not returned to the browser. Joining another network continues to use PhoenixSetup, as on the TV. |
| Check for Updates | Check, signed download/verification, confirmed install/restart and available rollback. Uses the shared updater's phases, signature verification and recording checks. |
| Restart / Power off | Explicit confirmation and delayed execution to return the browser response first. The page explains disconnection and that power off stops recording until switched on at the wall. |
| Remote Control / volume button configuration | Omitted: physical remote rebinding requires the television's remote. Logical web volume and mute remain on Remote. |

Paired-device management, app links, VLC playlists and the advanced backend link
remain available. No disk formatting or credential editor is added.

Software updates always shows the installed build read from the frontend's
version.txt, separately from any prepared update target. A saved, confirmed older
update transaction cannot override this build after a later PC-installed update.
If the installed version file cannot be read, the page reports it as unavailable.

Next to EPG feed, **Custom URL** opens a URL field and **Load feed**. The DVR
downloads and validates plain XML or gzip XMLTV in the background before selecting
the feed; unsuccessful downloads/parses preserve the previous feed and mappings.
The channel list then fills the existing mapping selectors, even with Aerial EPG
only selected. Choose XMLTV + aerial fallback or XMLTV only to import programmes.
Loading progress updates automatically; Refresh status and channels can retry a
status request. Changes to other EPG settings are disabled during the load, and a
concurrent change from the TV cancels selection instead of being overwritten.

The URL and mapping persist across restarts. Query parameters are supported;
embedded user/password credentials, fragments, malformed ports and non-HTTP
schemes are rejected. Feed URLs must be reachable by the DVR; a local network
server can use HTTP. Download/expanded size limits remain 32 MiB. Channel caches
are bound to the feed identity, so an older worker cannot publish another feed's
mapping choices. Saved mappings missing from a refreshed feed are labelled
unavailable rather than appearing automatic. Feed errors do not echo private
URL query tokens. Preset feeds remain available.

Paired GET/POST `/api/settings/<section>` routes use the existing Host, Origin,
custom-header and cookie checks. Writes are serialized, TV state changes take the
controller lock, and the TV's current page is left intact. Long Wi-Fi changes have
a longer request timeout; their section explains how to reconnect. Update and scan
progress have explicit refresh buttons, without periodic form replacement.

Run `python3 -B -m unittest test_custom_xmltv test_xmltv test_web_settings test_web_interface test_themes
test_web_transport test_network_settings test_wifi_settings test_recording_options
test_update_settings` and `node test_web_layout.js` from `source/frontend`, then
`python3 -B tests/run-python.py` from the DVR root. Wi-Fi filename and socket tests
require Linux. Browser acceptance should cover desktop and phone layouts, native
section expansion, successful and refused saves, theme changes, and form
preservation. Host tests use temporary stores and mocked device operations; they
do not establish physical network reconnection, scanning, audio or update/reboot
acceptance on the television.
