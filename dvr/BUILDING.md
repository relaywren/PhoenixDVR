# Building Phoenix DVR

Web settings changes require `test_web_settings`, the shared settings suites and
`test_web_layout.js`; run the full device-independent Python suite on Linux.
See `docs/WEB-SETTINGS.md` for reviewed TV-menu coverage and browser/device checks.
Keep phoenix-web.py and html_frontend.py synchronized into the installer runtime
and refresh its checksums before assembly. These settings changes do not alter
native player or tuner binaries.

Web browsing changes (guide filters, favourites, grouped recordings, resume, TMDB
pictures, Watch here) require `test_web_browse`, `test_web_interface` and
`test_web_layout.js`; synchronize `guide.py` and `phoenix-web.py` into the installer
runtime. Box checks are listed in `docs/BROWSER-VIDEO.md`.
Build `browser-video/build.sh` and pass its output as `--browser-video` to
`tools/package-system.py`. Run `test_browser_video_package.py` for the complete
command/source group, static ARM receipts and executable update modes. Ship the
pinned x264 source archive with FFmpeg and musl source beside the release.

Custom XMLTV feeds require `test_custom_xmltv`, `test_xmltv`, `test_web_settings`
and `test_web_layout.js`. Verify asynchronous success/failure, plain and gzip
responses, redirect handling, persisted URLs/mappings, same-URL reloads, preset
switching, and stale-download protection. Exercise Custom URL / Load feed and
manual mapping in desktop and phone browsers. Synchronize `xmltv.py` and
`epg_settings.py` as well as `phoenix-web.py` into the installer runtime.

## Required fresh-install preparation checks

Before preparing a release, run `python3 -B -m unittest discover -s tests -p
test_system_payload.py`. The complete optional system bundle, including theme
packs, must be accepted and copied byte-for-byte by the preparation code shipped
inside the final clean-boot archive. Missing core assets, duplicates, links,
unrelated paths, invalid themes and mismatched theme identities must be refused.
Do not use only the minimal four-file fixture as release evidence.

The companion Windows source includes `tools/check-install-preparation.py`.
Run it against the complete assembled USB payload and the final installer ZIP;
its receipt records package hashes and staged assets. Windows distribution
packaging enforces the rehearsal before creating ZIPs. Keep that receipt with
the release, alongside fresh-source Linux tests and the boot-cache gates.
The rehearsal uses temporary directories and does not establish physical
installation or cutover acceptance.

Mapped Live TV is documented in `docs/MAPPED-STREAM-PROTOTYPE.md`. Normal tuning
starts directly on the reserved live tuner while capture builds the rolling map.
It does not wait for buffer prefill before showing Live TV. First Pause/Play
hands off through the tuner's retained surface/window lease; the player borrows
that window and the manager retains ownership until session cleanup. Servers
that refuse the binding fall back to an owned player display. Pause/navigation use the managed rolling map,
without a live NAV indexer. Run `test_mapped_live` and
`test_stream_timeshift` with resource warnings enabled, then the full Linux suite,
seven JavaScript suites and a fresh complete native build. Box testing needs the
matching `mapped-stream-v4 live-menu-focus-v1 shared-live-window-v1` player,
tuner manager and signed runtime script.
Session-owned menu focus prevents menu navigation from seeking/stopping playback;
opaque menus mute temporarily while preserving user volume and pause state.
Scan timing uses signed wrap-aware intervals: a key can reset the scan clock
after the loop samples its time; that stale sample must not underflow and clamp
the target to a buffer boundary. Native tests cover both directions and clock wrap.
Test first and repeated Pause/Play after every channel change, rapid cancellation
during startup, transparent/opaque menus and Back from Home. New UI/scan acceptance
is not implied by host fixtures. Navigation tests cover retained native display/decoder
resources, refused/no-op replacement streams, fresh-picture gating and Stop.
The mapper tests also cover IDR-free AVC recovery-point I-pictures, both exact
match flags, malformed/delayed recovery refusal and fragmented headers.
Live inputs reserve three seconds at every target; native refill hysteresis and
audio error checks require a new complete ARM bundle. Test both edges, repeated
forward jumps, Pause/Play during automatic buffering, stalled writers and finite
file completion. An older private player must not be paired with this source.
FF/RW provide continuous muted frame-preview scans at 2x/5x/10x/20x/50x/80x;
Play returns to normal speed. This is not full-motion reverse. Test cadence on
hardware, both range boundaries, and the LIVE indicator at the safe live point.

Web live controls require a fresh matching player (`web-remote-v1`) and tuner manager,
plus html_frontend.py and phoenix-web.py. The Remote page has combined Play/Pause,
FF/RW, 30-second skips, Go Live and logical Volume +/- / Mute. Run test_web_transport,
test_web_interface, test_mapped_live and the JavaScript remote/layout suites, then
the complete Linux and native build gates. Native mocks cover the session key parser,
scan ladder, menu volume, failed gain rollback, worker-only direct-live volume and
HTTP acknowledgement/cancellation. Physical acceptance must cover rapid repeated
buttons during first handover, both buffer edges, Go Live from pause/scan, menus,
channel changes, freeze/mapped volume handover and PCM versus Dolby Passthrough.
Host tests and ARM linking do not establish actual picture/audio acceptance.

Web recording transport uses the existing `web-remote-v1` and
`live-menu-focus-v1` player command files for completed and growing recordings.
Run `test_recording_web_transport`, `test_web_interface`, `test_html_frontend`,
`test_mapped_live`, and `test_web_layout.js`, then the full Linux Python suite and
the host `test_phoenix_player.c` harness. No production native code changes are
required for this wiring. The runner probes features, passes session-specific
command/focus files only during that launch and removes them after player stop.
Physical acceptance should cover repeated play/pause, FF/RW, paused scrub plus
Play, skips at both ends, PCM volume/mute, Dolby refusal, still-recording files,
Stop and replacement playback. A stream fallback without a local index reports
seeking unavailable; Go live remains limited to Live TV. Host tests do not verify
the actual television picture or sound.

Web themes share the selected TV theme's tokens/assets and optionally load its
web.css companion. Run test_themes and test_web_layout after theme changes; verify
initial page styling, TV/web selection, active replacement/deletion, asynchronous
refresh without losing forms, and local font/image requests. Rebuild the MythCenter
theme pack and system bundle when its companion changes. The complete-payload
preparation gate must stage that exact updated pack. Python/CSS-only theme changes
may reuse the native bundle only after its current source/output locks match.

Near-live seek regressions cover initial Left/Rewind intent, startup playing versus
an actual resume, in-flight seeks, bounded handover input and channel cancellation
in `source/frontend/test_html_frontend.py`. The native player host test simulates
asynchronous SDK seeks, coalescing, unknown/short index ranges, stop, timeout and
fixed live scrub steps. Run the full Linux Python suite, seven JavaScript suites
and a fresh complete native build with vendor hashes, ABI and source locks.
Physical acceptance must include Left/Rewind within the first ten seconds after
tuning, short/long pause, rapid alternating arrows, Play after rewind, both buffer
edges and channel changes during seeks. Host tests do not establish A/V acceptance.

Menu themes are covered by `source/frontend/test_themes.py` (palette roles, built-in
themes, upload checks, the TV Themes page and the web endpoints). Run it with the
full Linux suite; it needs no third-party packages. Theme packs: `python3 -B
tools/build-theme-packs.py` builds `assets/themes/phoenix-theme-<id>.zip` from
`assets/themes/<id>/` (a build output; git ignores .zip). Upload it on the web page, or
install it as `/usr/local/sbin/phoenix-theme-<id>.zip` for a built-in theme.
Release assembly includes these packs in `payload/system.tar.gz` using
`tools/package-system.py --theme-pack`. Source-only exports include the author
guide/example; import the matching installer first to supply pictures/fonts to
the theme tests through `inputs/runtime/phoenix-theme-<id>.zip`. Then run
`python3 -B tools/build-theme-packs.py`: it restores missing `assets/themes/<id>/`
folders from those packs and rebuilds the ZIPs, including MythCenter. Existing
author folders are preserved; an incomplete folder is reported for repair.
The importer verifies the companion archive before recovering those assets. Run
the importer before the frontend tests too; missing inputs produce an explicit
instruction rather than six unrelated theme failures. No images or
fonts are embedded in the source-only export or the runtime source mirror.

Tuner-manager host tests use bounded loopback TCP sockets and consuming reader
threads for active streams. Keep reading transport data while exercising decoder
controls: a client that stops reading is deliberately disconnected by the manager.
The separate abandoned-reader regression checks release without quarantine and
successful retuning. The live-capture assertion after decode-off remains required.
Run `sh source/tuner-manager/test.sh` repeatedly on Linux after manager changes.

Physical-box feedback regressions are in `source/frontend/test_box_feedback.py`
and `test_web_layout.js`. Run the full Linux suite and all seven JavaScript
suites after playback/web changes. The real Linux fdinfo probe is skipped on
WSL1, which lacks fdinfo; deterministic inode/position fixtures remain covered.
A read-only probe using the exact helper passed on the DVR kernel. Physical
FF/RW, resume, duration, touch zoom and A/V stability acceptance still require
the next test installer. The near-live seek follow-up changes the native player.


Frontend tests redirect default viewing settings to a new temporary directory
for each test before constructing a menu/controller. Explicit settings fixtures
keep their own paths. Tests must never read or update installed viewing settings;
retained resume state can otherwise change browser crash/relaunch behavior.

Remote volume learning is covered by `test_next_batch` and `test_resume_volume`.
Check the Up/Down/Mute prompt order, held/repeated buttons, incomplete-test
refusal, timeout/cancel preservation, all three saved fields, the live mapping
copy and the next player's mapping environment. Native players already consume
the three-field format; learning Mute does not change their ABI.

`test_chroot_mounts` checks kernel bind detection, escaped paths and repeated
frontend starts without stacking mounts. `tests/test_playback_shutdown.py` runs
the real shutdown cleanup against stacked/busy mount fixtures and its iteration
limit. Run these on Linux plus the boot-cache, changed-archive and full DVR gates
after mount/shutdown changes. On hardware, verify a clean restart and update from
an existing core with retained media binds, while preserving recording guards.
Updater tests also cover private-RAM execution of the re-verified package helper,
rejection of changed/unsigned packages, and the existing service-stop, recording
and exchange guards. Use the new PC updater for an old core whose installed
TV-menu worker still invokes the faulty shutdown script.

`tests/test_setup.py` covers default hiding of confirmed audio-only channels after
full and partial mapping, preservation of TV/mixed/unknown and other-network
channels, existing disabled preferences, idempotence and save verification.
Frontend `test_next_batch.py` covers channel/guide cache invalidation after setup
and manual enable/disable changes. Run these tests and the full Linux suite after
changing the channel configuration policy.

Channel-change priority is covered by `test_channel_handover.py`: real loopback
HTTP stalls in headers and body, Digest handler isolation, transient/permanent
tuner-busy responses, cancelled buffer startup, late-session rejection, and
menu/web channel replacement without stopping recordings. Run it with
`python3 -B -W error::ResourceWarning -m unittest test_channel_handover
test_timeshift_options test_html_frontend test_web_interface` from
`source/frontend`, then the full Linux Python suite. Hardware acceptance must
check rapid repeated changes while live, frozen or buffered, changes during
startup, cross-multiplex tuning and active scheduled recordings. These frontend
changes require no additional native rebuild beyond the matching smooth-pause
player/tuner already required for current main.

The channel/remote/overlay/subtitle batch adds frontend tests `test_next_batch`
and `test_subtitles`, partial-scan tests in tuner `test_scan`, and LAN ACL tests
in project `test_lan`. Run `python3 -B tests/run-python.py` on Linux. Rebuild all
native components after changing raw tuner key logging. Bitmap captions require
the newly declared FFmpeg dependency in the root image; reusing an older root
image does not provide it. Device acceptance must include real subtitles,
weak-signal partial scans, remote learning and retained-buffer playback.

For rolling-buffer metadata and playback bounds, run from `source/frontend`:

```sh
python3 -B -W error::ResourceWarning -m unittest test_timeshift_options test_html_frontend test_resume_volume test_network_cache test_network_player
node test_menu_volume.js
```

The native tests in `source/player/build-mkindex.sh` cover metadata identity,
malformed metadata, sparse-header recovery, moving seek bounds and capture
overtaking paused/reverse playback. Rebuild the player with the matching vendor
libraries and run `tools/verify-arm.py`. Its `--probe-only -timeshift TS NAV`
mode detects the stream and exits before allocating decoder/display resources;
it does not verify picture, sound or physical remote controls. Hardware acceptance
must cover a buffer after rollover, video/PCR selection, rewind, paused scrubbing,
the oldest retained edge and the live edge. Run a fresh capture after deployment
to exercise writer-generated metadata as well as legacy-buffer recovery.

Live pause/resume (see DESIGN.md "Smooth live pause and resume") is covered by
`test_html_frontend` (freeze, short resume, handover on the frozen picture,
refused freeze, `live-min-lag`), the `start picture` player host test and the
tuner manager `test.sh` freeze test. `nexus-abi.h` now also carries
`NEXUS_VideoDecoderSettings`, `NEXUS_VideoDecoderStatus` and their enums;
regenerate it with `tools/nexus-abi.py` from the vendor `play` binary. Hardware
acceptance must check the `LIVE_FREEZE`, `LIVE_HOLD_MODE`, `PLAYER_HOLD_MODE` and
`PLAYER_START_PTS_REACHED ERROR_MS` log lines, a frozen picture with silent audio
(PCM and passthrough), the picture across the resume handover, and A/V sync.
The frontend regressions also cover an early Pause, refused thaw and refused
decoder release. The manager host test checks rollback after a refused mute.

For the standalone network-input prototype, run from `source/frontend`:

```sh
python3 -B -W error::ResourceWarning -m unittest test_network_player test_network_cache -v
```

These tests exercise real loopback HTSP/HTTP sockets, authentication, fragmented
messages, recording reads and byte seeks, live tickets, TS framing, URL handling,
relay byte identity, bounded TS/NAV caching, indexed launch, live buffering and
launcher cleanup. They require no external server or
native compilation. The existing ARM player is reused without binary changes.
See `docs/NETWORK-PLAYER-PROTOTYPE.md` before device playback; host tests do not
establish decoder or physical remote acceptance. On the configured test device,
local HTTP live/recording probes, HTSP authentication/read/byte-seek, finished
recording download/native indexing and ten-second live TS/NAV buffering passed
without taking over the display. On-screen seek/audio/video acceptance remains.
Release assembly must explicitly include all three Python runtime modules; no runtime
mirror or existing release has been modified for this prototype.

For setup/schedule changes, run frontend test_initial_setup.py, test_setup_series.py,
test_recording_options.py and tests/test_recording_default.py. Run all menu JavaScript
tests plus test_guide_focus.js with Node. On hardware, verify both schedule tabs,
episode versus series editing, a named series rule, profile duplicate choice and
active background-buffer focus in Live TV and the EPG. Test the post-scan XMLTV
choice with an isolated completed-scan fixture; do not rescan a configured DVR
merely to exercise the first-run screen. A new-install RF scan remains a separate
hardware acceptance check. Retain recordings and existing guide settings.

Run commands from the extracted source root. Project paths are relative to that
root; absolute Linux paths in runtime scripts refer to the DVR filesystem.

## Volume reactivation and live TV acceptance

HDMI must use decoded PCM for the DVR's gain controls. Auto can select Dolby
passthrough even without a secondary encoder, so verify actual output status:
NxClient_AudioStatus.hdmi.outputMode must be PCM (2), outputCodec PCM (18).
Settings > HDMI Audio selects PCM or Dolby Passthrough, saved across restarts.
The shared source/player/audio-routing.h helper applies the choice to direct live,
native recording/buffer playback and the fallback player, preserving other fields.
PCM enables DVR volume. Dolby Passthrough delegates volume/mute to the TV and hides
the DVR indicator; supported Dolby audio passes through, with PCM fallback for
other formats. Verify the exact sidebar text "Volume controlled by TV in this mode".
Change modes over live TV, then across pause/return, recordings and a reboot; verify
the last PCM level/mute is restored when switching back. Generate the ABI header from the
matching retained audio server (not the player binary):

```sh
python3 tools/nexus-abi.py --binary "$VENDOR_RUNTIME/usr/local/bin/nxserver/nxserver" --audio-routing --output source/player/audio-routing-abi.h
```

Include both audio-routing headers in native source locks. The first audio settings
word is sequenceNumber; always GetAudioSettings immediately before SetAudioSettings
and refresh on a sequence conflict. Never write it as an audio mode or mute flag.

The volume changes require both the frontend and a freshly compiled tuner manager.
Older build44/pre-release-45 native binaries do not contain live volume handling.
Run source/tuner-manager/test.sh, the player host tests in
source/player/build-mkindex.sh, and frontend test_resume_volume.py. Also run
test_menu_volume.js alongside the existing menu JavaScript regressions. Compile
with the normal ARM/time32 recipe and verify imports against the matching vendor
libraries with tools/verify-arm.py. Full release assembly must regenerate the native
source lock, synchronize the installer runtime mirror and pass the release gates.

Before a device test, retain its previous signed update and settings, check active
and imminent recordings, and arrange a quiet viewing period. Test the actual remote
first: LIVE_VOLUME_IR=ready confirms an acquired input client; volume presses should
log LIVE_VOLUME LEVEL=... MUTE=... RC=0. Missing key events require capturing the
remote's NEC codes and updating settings/volume-keys, then restarting the frontend.
An empty override disables both playback and direct-live volume handling.

With the TV/receiver volume held fixed, compare DVR levels 20, 15, 10 and 0, then
test mute/unmute and up/down clearing mute. Repeat for MPEG, AAC/HE-AAC and AC-3
services available locally. Verify live -> pause/buffer -> live, channel changes,
recording playback -> live, standby/wake, and the menu over live TV. Check the chosen
level/mute carries over, the indicator fades after three seconds, and direct-live
programme information still says LIVE and fades normally. Reboot and repeat audio
checks to detect any box-wide silence. Indicator changes and RC=0 alone do not prove
audible attenuation; if those work but sound does not change, inspect the active PCM
output path before altering any NxClient server-wide gain. No such gain writes are
part of this implementation.

## Linux build environment

Use a Debian or Ubuntu Linux machine, VM, or WSL2 distribution. Keep the working
tree on the Linux filesystem. Windows alone cannot run the ARM build recipe.
Install the host compiler, ARM hard-float cross tools and Python:

```sh
sudo apt-get update
sudo apt-get install build-essential gcc-arm-linux-gnueabihf binutils-arm-linux-gnueabihf python3 tzdata ca-certificates openssh-client
```

Confirm the tools are available:

```sh
python3 --version
gcc --version
arm-linux-gnueabihf-gcc --version
arm-linux-gnueabihf-readelf --version
```

Python 3.12 or later is required. No third-party Python modules are needed.

## Runtime inputs

Installation accepts target firmware variants when required files are present.
Reference digests in dependency catalogs are historical build-input information,
not installation eligibility gates. Keep required-file, approved-path, browser,
font and remote-map checks plus actual copy verification. Preparation and display
startup must not require a development-box fingerprint or a SHA override. Package
checksums/signatures and native build-input/ABI verification remain separate checks.

Place the compatible Phoenix installer archive at `inputs/installer.zip`:

```sh
python3 -B tools/import-runtime.py --archive inputs/installer.zip
```

The importer checks `INPUTS.json` and extracts only the base Alpine image, public
channel-icon payload and application logo into `inputs/runtime`. No vendor
libraries are included. It refuses an existing destination.

Obtain the matching vendor runtime from your own supported DVR. From a working
Phoenix installation, copy `/data/nexus-loader-test-v1` into
`inputs/vendor-runtime`. For example, substitute the DVR's actual address below:

```sh
mkdir -p inputs/vendor-runtime
scp -r root@DVR_ADDRESS:/data/nexus-loader-test-v1/. inputs/vendor-runtime/
```

Keep its layout intact. Native linking requires
`inputs/vendor-runtime/opt/playback-test/lib/` with `libnexus.so`, `libnxclient.so`, `libc.so.6`,
`ld-linux-armhf.so.3`, `libpthread.so.0`, `librt.so.1`, `libdl.so.2` and `libm.so.6`,
plus the matching dependency libraries. The ABI is ARMv7 hard-float, vendor glibc
2.18 with 32-bit time. Alpine musl libraries cannot replace these link inputs.
The Windows installer harvests target dependencies during installation; it does
not supply the vendor runtime needed for a development build.

## Test and compile

### Required boot-cache regression gate

The original build39 packages can stop at `BOOT_FAILED: managed-script` before
networking after Apply update. Preparation imports wrote `__pycache__` directories
into the copied boot overlay; a changed-archive merge rejected them. Preserve both
fixes: preparation excludes `__pycache__`/`*.pyc`/`*.pyo`, and boot init tolerates
real cache directories in retained managed bin/sbin/lib paths. Keep symlink
rejection and empty-directory handling. Testing only fresh boot misses this path.

Run on Linux from the source root before release assembly:

```sh
python3 -B -m unittest discover -s tests -p test_preparation_cache.py
python3 -B -m unittest discover -s tests -p test_disk_root.py
python3 -B tests/run-python.py
```

Repeat the full suite from the final source export. Synchronize the installer
runtime mirror, verify its preparation/init files equal maintained source, and
check the assembled overlay/archive excludes generated caches before regenerating
checksums and signing. `-B` is supplementary: the preparation test intentionally
enables cache creation. Old private archives still require the merge fix.
Use a new release identifier; original build39 artifacts remain affected.
Hardware acceptance must include a changed-archive update from a cache-containing
installation and a normal boot, with menu/network/backend health and preserved
user state. A manually repaired device does not validate the unmodified package.

### Frontend checks

Scheduled Recording Options and schedule editing use the running Tvheadend
class/idnode metadata for available values. Run these host checks from
`source/frontend`:

```sh
python3 -B -m unittest test_recording_options test_resume_volume test_overlay_delete test_viewing
node test_menu_recordings.js
```

On hardware, check all four default-profile selectors, restart persistence, new
single/series bookings using the profile, and padding on actual recordings. Test
Red to cancel one episode or delete its series, including a series with no EPG
matches. OK (the middle remote button) edits a schedule; linked entries edit the
series rule. Check current/all seasons with XMLTV season numbers and missing OTA
metadata, plus new/all episodes and native duplicate handling. Backend versions
without minseason/maxseason cannot offer current-season filtering. TVH can still
match programmes whose season is unknown even when season bounds are set. Confirm
completed local playback updates playcount and that the chosen played-file delay
works; TVH keeps files whose effective retention is Forever. Existing recorded
files must survive schedule/series deletion. These host tests do not establish
on-device backend/browser acceptance.

Live TV Timeshift Options stores size/mode in the existing viewing settings.
Default is four hours with the existing 24 GiB safety cap; custom sizes use GB
(1,000,000,000 bytes) and a rolling byte window. Up/Down edits whole GB, OK commits,
Back cancels. Selection and commit must both respect 90% of currently free space.
Runtime rechecks capacity and protects free space as recordings grow. Continuous
mode captures the last channel during standby/recording playback and disables menu
idle expiry; default mode keeps the existing stop/ten-minute menu behavior.

This feature needs the matching tuner manager: `/buffer/<frequency>/<sid>[/bw]`
captures on the fourth tuner with decoding off. Reattaching enables decoding via
the existing API without discarding the retained buffer. Do not ship the Python
changes with an older manager. Run `test_timeshift_options`, tuner-manager native
mocks and the menu JavaScript regression; hardware must check pause/rewind after
standby/recording playback, size rollover, low disk space, all three recording
tuners and shutdown cleanup. Background capture must not take the screen/audio.

Update progress must appear immediately and refresh without another remote key.
Release metadata requests use a ten-second network timeout; package downloads
retain their separate timeout. Run the shipped menu polling/render regression
with Node.js as well as the Python suite:

```sh
node source/frontend/test_menu_updates.js
```

It exercises unchanged-revision progress, completion, download and timeout states.

Every device reboot and frontend service restart must show the display and set
the power LED to On. Standby is an in-memory remote-control state only. Startup
ignores/removes the legacy settings/standby marker; cleanup failure must not blank
the display. Test Settings restart, update/rollback restart and power cycles from
standby, with last-channel resume On and Off. A reboot must show either the menu
or the resumed channel. Do not restore persistent standby in future builds.

Viewing changes (12 December 2026) are Python/HTML frontend changes and need no
native rebuild. Focused host checks, from `source/frontend`, are:

```sh
python3 -B -m unittest test_frontend test_html_frontend test_overlay_delete test_remote_keys test_resume_volume test_viewing test_update_settings
```

The web interface (port 80, docs/DESIGN.md) has its own host checks, also from
`source/frontend`:

```sh
python3 -B -W error::ResourceWarning -m unittest test_web_interface test_tuner_signal
node test_menu_remote.js
```

On the DVR, check that html-frontend.log shows `WEB_INTERFACE_READY PORT=80`, pair a
phone from `http://<box address>/`, then try each remote button over the menu, the
guide and live TV, Play on TV for a channel and a recording, Record from the guide,
a download, the VLC playlist, and Forget this device.

On the DVR, verify Record twice in the guide and live TV, both with and without
series CRIDs; reopen the UI and ensure repeated Record does not duplicate rules.
Check Guide > Main Menu > Live TV > same channel retains rewind history,
Back/Stop from buffered playback retains history, and unattended menus stop the
buffer after ten minutes while active navigation/full-screen TV keep it alive.
Verify recording playback and standby stop the live writer/indexer, resume On/Off
across standby, restart and power cycles, and show/season folders with missing or
mixed metadata, playback/resume and individual red-button deletion. Normal release
assembly must synchronize the installer runtime mirror before packaging.

For on-device updates, attach the standalone signed
`phoenix-update-YYYY-MM-DD-buildNN.tar.gz` from release assembly to a published
stable GitHub release in smd81734/PhoenixDVR. The TV menu does not download installer
ZIPs or accept unsigned packages. Build39 first deploys the new frontend module
and compatible updater allowlist. Keep the installed public signing key and use
the existing private signing key only in the release signer, outside source
archives. A GitHub checksum is supplementary; the Phoenix signature is mandatory.
Test Settings > Check for Updates, download/stage progress, confirmation/cancel,
active/imminent recording refusal, internet loss, reboot status and rollback on
hardware before claiming acceptance. Source tests use mocked downloads/workers;
release checks verify the actual signed package and source/runtime equality.

Disk-root tests exercise first boot, repeat boot, changed boot archives,
package/configuration retention and interrupted extraction/merge. They also
cover import-generated Python caches in retained boot archives and empty managed
directories. Preparation tests verify that overlay copies exclude bytecode caches.
They check early boot against the verified stock BusyBox applets. The initramfs
provides sha1sum, not sha256sum; package signatures remain SHA-256 based.
Run the complete suite on Linux: existing Wi-Fi tests use PCI filenames with
colons. Git Bash can run the disk-root transaction tests on Windows.

Hardware acceptance should check XFS at `/` and `/mnt/recording-disk`, tmpfs at
`/run` and `/tmp`, an installed APK and app state across a normal reboot, and an
application update/rollback. Confirm PHOENIX_ROOT_READ_ONLY at init shutdown and
verify display, tuner startup and Wi-Fi file harvesting. An unplugged antenna
prevents reception but should not prevent the tuner manager or backend starting.
An incomplete `phoenix-user-system/root.preparing` must be inspected from
recovery before removing only that staging directory. Preserve root, recordings
and settings. Host tests do not prove power-loss durability on a physical HDD.

Clock recovery host tests exercise DVB TDT parsing, saved-time recovery, RTC
commands and NTP failure fallback. Before release, test a cold boot with internet
blocked, a local NTP server, aerial time after channel discovery, and RTC retention
after removing power. Rebuild the tuner manager: broadcast fallback requires the
new PID 0x14 filter. Check PID capacity again on hardware. Host tests cannot prove
that the kernel exposes a working or battery-backed RTC.

XMLTV host tests cover provider index parsing, plain/gzip validation, remote feed
selection, channel assignments, failed imports and restoration of aerial settings.
On hardware, verify Settings â†’ EPG settings with a region from the live directory,
check the guide and an EPG recording, then test XMLTV only, aerial-only restoration,
network loss, reboot persistence and a refresh during an active recording. Mock
tests cannot establish acceptance by the target Tvheadend build. No native
recompilation is needed for the EPG importer itself; package the new frontend
modules and supervisor overlay together using the normal runtime assembly.

```sh
python3 -B tests/run-python.py
VENDOR_RUNTIME="$PWD/inputs/vendor-runtime" OUT_DIR="$PWD/dist/native" sh build/build-arm.sh
```

The aggregate build also runs the Python tests, tuner-manager hardware mocks and
player-control tests. It produces five release artifacts:

- `dist/native/tuner-manager`
- `dist/native/mkindex`
- `dist/native/phoenix-player`
- `dist/native/player-controls.so`
- `dist/native/player-status.so`
- `dist/native/player-livefile.so`

The tuner manager is a standalone program: it joins the NEXUS display server itself
and loads the vendor tuner library by name, so no vendor program is patched or used
as a host. It links against the vendor `libnexus.so`, `libnxclient.so` and glibc:

```sh
VENDOR_RUNTIME="$PWD/inputs/vendor-runtime" sh source/tuner-manager/build.sh
```

Native code addresses NEXUS settings structures through `source/player/nexus-abi.h`.
Regenerate it from a DWARF-bearing refsw binary for the target (the vendor player
ships with DWARF) when the vendor runtime changes; the build then sees any layout change:

```sh
python3 tools/nexus-abi.py --binary inputs/vendor-runtime/opt/playback-test/play --output source/player/nexus-abi.h
```

For a separate tuner-manager rebuild, the same verifier can check just that
component without requiring unrelated native outputs:

```sh
python3 -B tools/verify-arm.py --vendor-runtime inputs/vendor-runtime --dist dist/native --files tuner-manager --report dist/native/tuner-manager-verification.json
```

Component verification is not a complete native bundle receipt. Runtime assembly
still requires all seven binaries and the aggregate source lock. When rebuilding
only the tuner manager, verify the complete bundle and record which six components
were reused against unchanged source; do not claim those were recompiled.

It checks ARM ABI, imported symbols, vendor-library exports, glibc versions,
relocation layout and absence of debug sections or local build paths. Build
receipts and LF-only checksums are generated in `dist/native`.

Native builds use `-O2`, `-g0` and source-prefix maps. Preserve the time32,
hard-float, no-libc-linking and relocation flags. Do not strip symbols needed by
the runtime loader. All target binaries must pass `tools/verify-arm.py`.
The aggregate recipe removes only the non-loadable `.comment` compiler metadata
before verification, receipts and checksums. Keep dynamic symbols and relocation
tables; do not substitute a blanket symbol-strip step.

## Assemble the runtime

```sh
python3 -B tools/package-clean-boot.py --rootfs inputs/runtime/base-rootfs.tar.gz --icons inputs/runtime/channel-icons.tar.gz --logo inputs/runtime/phoenix.png --dist dist/native --output dist/runtime
```

This creates `dist/runtime/` and `dist/runtime.tar.gz`. It includes the current
application code, boot overlay, preparation tools, base image and icons. It
verifies native build receipts, public dependency hashes and the locked base
root account. It does not install anything or include vendor libraries,
passwords, keys, user preferences or recordings. Do not distribute any prepared
private device image.

To use this runtime with the Windows setup source, replace that project's
imported `inputs/runtime/usb-payload/phoenix/clean-boot-package.tar.gz` with
`dist/runtime.tar.gz`. Update only the matching runtime-package hash in its
`BASELINE.json`, then remove its generated `runtime/` source directory and export
the new package using `tools/runtime-source.py --archive inputs/runtime/usb-payload/phoenix/clean-boot-package.tar.gz --output runtime`.
Run its payload builder, executable build and release packaging checks as
described in its `BUILDING.md`. A firmware or base-image change needs separate
compatibility review; do not bypass input hashes or reuse stale source overlays.

## Optional public dependency rebuild

The imported base image is the normal build input. To rebuild it independently,
download the pinned public inputs:

```sh
python3 -B tools/download-public-inputs.py --output inputs/downloads
python3 -B tools/download-channel-icons.py --cache inputs/downloads --output inputs/channel-icons.tar.gz
```

Run `build/build-rootfs.sh` as root inside an **Alpine ARMv7** build VM or
container, with `apk-tools`, Python and CA certificates installed. An ARMv7 host
or an ARMv7 container with QEMU user emulation is required; the script rejects
other architectures. Mount this source and the input/output directories there:

```sh
mkdir -p dist/base
sh build/build-rootfs.sh inputs/downloads/alpine-minirootfs-3.24.3-armv7.tar.gz dist/base/base-rootfs.tar.gz
```

The script installs signed public packages and locks the distributed root
account. Repository package versions can change, so a rebuilt image is not
promised to match the imported image byte-for-byte. Review its package list,
verify it and update the corresponding hash in `INPUTS.json` deliberately before
packaging. Apply the same process to a changed icon payload.

## AirPlay screen mirroring

Build on Debian/Ubuntu with the ARM cross toolchain (see `airplay/README.md`):

```sh
sh airplay/build-deps.sh /root/airplay-deps     # once; every download is SHA-256 pinned
DEPS=/root/airplay-deps VENDOR_RUNTIME="$PWD/inputs/vendor-runtime" OUT_DIR="$PWD/dist/airplay" sh airplay/build.sh
```

It runs the mirror's host tests, checks the daemon is static with no NEXUS code, ARM-verifies
phoenix-mirror and writes `dist/airplay/airplay-source-lock.json`. Add it to the system bundle
with `tools/package-system.py ... --airplay dist/airplay`; the packager refuses outputs whose
lock differs from the source and adds the daemon's GPL source archive
(`phoenix-airplay-source.tar.gz`, with `airplay/THIRD-PARTY.md` listing every component,
licence, source URL and SHA-256). For a release, also copy the four archives that
build-deps.sh downloaded (`/root/airplay-deps/dl/`: musl, OpenSSL, libplist, FFmpeg) into
the release folder next to the source package. Host checks:
`python3 -B -m unittest test_airplay_mirror test_web_settings` in `source/frontend`,
`tests/test_system_payload.py`, `node test_web_layout.js` and `node test_menu_volume.js`;
`sh airplay/daemon/host-build.sh OUT` then `python3 airplay/daemon/host-pin-test.py OUT`
checks code pairing with a real SRP client.

The Windows installer's runtime copies (`windows-setup/runtime/`) of the frontend files,
`prepare.py` and `phoenix-web.py` are kept in sync with `dvr/source`; a fresh install gets
AirPlay once the release's system bundle, pinned in `windows-setup/runtime/MANIFEST.json`,
is built with `--airplay`.

## Patched Tvheadend package

`build/tvheadend/` builds Alpine's Tvheadend commit (`4.3_git20260214`) with 18
fixes as `tvheadend-4.3_git20260214-r100`; see its README for the patch list. Build
it on Alpine 3.24 armv7 with `build-apk.sh OUTPUT`, or on an installed DVR with
`build-on-dvr.sh`, which uses a separate root on the HDD. WSL1 cannot emulate ARM.
`tvheadend-upgrade.py install PACKAGE --sha256 HEX` changes the package on a DVR
that runs from its HDD root, after checking recordings and saving the config and
package files; the same command with the previous package rolls back. The base
image still installs Alpine's `-r1` until the patched build passes on hardware.
Two unchanged upstream patches match the naming rule in their commit text; source
export exempts them only while their pinned SHA-256 matches and reports them.
`tests/test_tvheadend_package.py` covers the recipe, export and upgrade logic.

## Build an update package

Updates replace customized application/native code and the boot script overlay
on the supported installed base. They do not replace firmware, the base Alpine
image, device credentials or persistent settings. Format 1 requires no settings
schema migration. Use the Windows installer's **Apply update** tab for delivery,
recording checks, confirmation, restart and startup verification. Existing devices
can use this path without reinstalling or preparing new USB media.

Generate your own publisher key with Windows PowerShell or PowerShell 7:

```powershell
powershell -NoProfile -File tools/new-update-signing-key.ps1 -PrivateKey ../phoenix-release-keys/private-release-key.json -PublicKey ../phoenix-release-keys/publisher-public-key.json
```

Keep the private key outside source trees and release archives. Give recipients
only the public key; they can select it explicitly in Apply update. Any publisher
can build and sign their own packages without the project's private key.

Build from an assembled runtime, including the intended `version.txt`:

```sh
python3 -B tools/package-update.py --runtime dist/runtime.tar.gz --signing-key ../phoenix-release-keys/private-release-key.json --public-key ../phoenix-release-keys/publisher-public-key.json --output dist/phoenix-update.tar.gz
```

For a deliberately unsigned build, use `--unsigned` instead of `--signing-key`.
The installer requires explicit risk acknowledgement for unsigned packages;
invalid signatures are rejected. Both modes retain checksum, path, compatibility,
free-space and recording checks. Signing and verification operate offline.

The updater verifies atomic directory exchange on the target filesystem before
staging. It retains the previous core and snapshots settings after clean service
shutdown. Staging and activation workers run independently of the PC from RAM.
The box must restart; the boot USB stays connected. Startup confirmation requires
the new version, UI, Tvheadend, display and tuner manager. The GUI can reconnect
or roll back the retained core while SSH remains available. Early boot hangs and
loss of network still need recovery; this is not an automatic bootloader fallback.

## Export source archives

```sh
python3 -B tools/package-source.py --output dist/phoenix-dvr-source.zip --installer dist/phoenix-setup.zip
```

The source ZIP contains text source and build instructions, with normalized
archive metadata and `SHA256SUMS`. It excludes runtime inputs, generated files,
local instructions, reports and images. Device scripts use UTF-8/LF; checksum
files use ASCII/LF without a byte-order mark.

## Release packaging checks

Include the project LICENSE in every source archive. Exporters must reject a
project tree whose LICENSE is missing or empty. Do not publish internal handovers,
private keys, device sessions, input images or native build receipts as source.
Use the current release identifier consistently in the frontend, installer,
project metadata and runtime manifest. A repacked clean-boot tar must use its
MANIFEST.json id as its single top-level directory, not a previous input name.
After changing runtime metadata, regenerate the inner SHA256SUMS, USB SHA256SUMS,
payload.json, exported source input receipts, source SHA256SUMS and ZIP sidecars.
Pin exported INPUTS.json/BASELINE.json to the final companion installer; preserve
the maintained original input receipt used to import the upstream build assets.
Check all nested hashes and source/runtime comparisons from fresh ZIP reads.
Verify the signed update against the shipped public key. Keep its bytes unchanged
when only packaging/catalog documentation changes; sign again only if signed
update content changes. Keep source/development aliases byte-identical.

The tuner manager is a standalone Phoenix NxClient program; there is no
blit_client patch recipe in the current runtime. The dependency manifest still
harvests and verifies the original blit_client unchanged. Vendor libraries remain
required. The HTML frontend defaults to phoenix-player; stock play and preloads
remain available as a fallback. Do not describe this as removing all vendor code.

## Source receipts and rollback acceptance (29 November 2026)

Export source only after the final companion installer ZIP exists. Pass that ZIP
with `--installer`; the source exporter requires it when an input receipt exists.
It computes the exported receipt hashes from the ZIP and never rewrites the
maintained import receipt. The Windows distribution packager passes its newly
built installer automatically. Always check BOTH exported receipts: Windows
`BASELINE.json` and DVR `INPUTS.json`. Reopen the exports, verify SHA256SUMS and
sidecars, and run their importers against the final installer into fresh temporary
directories. Copy the Windows source/development alias byte-for-byte and generate
its filename-specific sidecar. A source ZIP's own checksums cannot detect stale
companion hashes.

After changing the updater, synchronize the DVR provision worker, Windows helper
and runtime mirror; rebuild the EXE to pin the helper's new hash, rebuild the
runtime, and sign the changed update with the existing publisher key. A source
correction alone does not update an already shipped EXE or signed tarball.

Rollback must remain `rollback-awaiting-reboot` until a different activation boot
ID is observed, the retained release/version is running, and the same UI,
Tvheadend, display-startup and tuner-manager checks used for forward activation
pass. Record the boot ID immediately before activation, not at upload time.
Only then persist `rolled-back` with `rollback_confirmed=true`. An old worker's
unverified `rolled-back` state is not success; missing activation identity needs
manual recovery verification. Test failed services after SSH returns, a wrong
running version, no reboot, and preservation of credentials and recordings.

The preview33 Defender detection remains unresolved. Do not describe source
review, helper hash checks or update signing as antivirus clearance or Windows
Authenticode signing. Keep build/test evidence separate from device acceptance.

## Release filenames

Release archive names use phoenix-dvr-YYYY-MM-DD-buildNN, with no preview label.
The base .zip is the complete Windows installer and USB payload. The
-windows-source.zip and -development.zip are byte-identical Windows source
exports; -source.zip is the separate DVR source export. Signed updates use
phoenix-update-YYYY-MM-DD-buildNN.tar.gz. Publish filename-specific SHA-256
sidecars for every archive. Release/version metadata must identify the same build.

## Required naming gate

Prohibited product/model names defined in the internal build policy must never
appear in Phoenix-authored code, documentation, UI or generated release content.
Source export and recursive package inspection enforce this rule; executable wide
strings and nested authored files are included. Do not put prohibited literals
into shipped tests or policy text.

Unchanged third-party libraries and OS dependencies are explicitly exempt from
this naming rule. Preserve their original bytes, including upstream wording and
API symbols. Keep release-audit exceptions hash-verified and report upstream
matches separately. The exception does not cover Phoenix-authored wrappers,
documentation or UI, and does not waive integrity, signature or other release
checks.
Release versions and package names use build50 without editorial suffixes.

Build50 TV-menu compatibility: captions live in the existing `html_frontend.py`
update target. The source-only `subtitles.py` re-export is not installed or sent
as an update target. Existing signature and target allowlist checks remain.
Release assembly verifies the real archived build50 worker accepts the signed
package, the old TV-menu preparation path accepts it, and the signed version
matches the published asset filename. No intermediate update is required.

The power key toggles immediately, then requires one second without another
power signal before it can toggle again. Held-key repeat signals extend that
quiet interval. The controller enforces this with a monotonic in-memory timer;
other keys remain responsive and standby is never restored across startup.

## Optional system package bundle (build57)

The release carries the patched Alpine ARMv7 TVHeadend APK, its retained stock
rollback APK and the approved raw boot picture in `payload/system.tar.gz` inside
the clean-boot package. Its SHA-256 is recorded in `MANIFEST.json`. Binary assets
are imported from the exact companion installer; they are excluded from source
exports. The signed updater maps these assets to existing permitted boot targets,
so build50 and later TV-menu workers can stage them. New and existing installers
use the same boot-time transaction and health checks.

Run `test_tvheadend_package.py`, `test_system_payload.py`, `test_updates.py` and
the required boot-cache/full-source suites. The Windows suite additionally covers
splash safeguards, source import and runtime assembly. Hardware acceptance must
check both update routes, patched backend identity, recording preservation,
normal reboot and intentional package rollback; host checks do not establish it.

Build the APK with `build/tvheadend/build-apk.sh` on Alpine 3.24 ARMv7 (native
or in an isolated VM). Build the optional bundle with `tools/package-system.py
--package PATCHED.apk --previous STOCK.apk --splash boot-splash.raw --output
system.tar.gz`, then pass `--system-bundle system.tar.gz` to
`tools/package-clean-boot.py`. The source importer retains the exact bundle as
`inputs/runtime/system.tar.gz` when it is present in the companion installer.
