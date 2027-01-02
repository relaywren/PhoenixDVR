# Runtime design

Build69 restores direct-live tuning while the map builds in parallel, removing
the buffer-prefill startup delay. First resume stops the tuner decoder while
retaining its separately owned video window; mapped playback binds to that
window. The native player uses an owned display if the server refuses sharing.
Actual picture retention needs box acceptance. FF/RW reject stale loop clock
samples after key input, preventing unsigned elapsed-time underflow from jumping
to buffer boundaries. Menu/Guide retain buffered playback, with session-owned input focus and temporary
audio muting for opaque menus. Saved mute, volume and pause are unchanged by
menu focus. See MAPPED-STREAM-PROTOTYPE.md for the transport and native feature
requirements; hardware acceptance of this startup path is pending.

## Channel and playback configuration

Settings separates Channel Configuration, Live TV and Remote Control. Channel
enable changes use TVHeadend UUID updates and invalidate cached guide state.
The administration list requests `channel/grid` with `all=1`, including disabled
channels on every page and after toggling. Viewing lists retain their normal
enabled-channel filtering.

At the end of full, resumed or partial channel configuration, mapped channels
whose linked services are all identified as radio/audio-only are disabled by
default. The rule uses the broadcast service type or Tvheadend's Radio
classification, not station names or channel numbers. Mixed TV/radio links,
missing service metadata and channels from other networks are preserved. It
does not re-enable TV channels the owner disabled. Hidden channels remain in
Enable / Disable Channels for manual control; no channels or recordings are
deleted. Completion counts exclude newly hidden audio-only channels.

Configuration actions and manual enable/disable changes invalidate the frontend's
channel list and cached guide windows/events so hidden channels do not linger in
normal selection lists.
Rescanning checks recording conflicts and reuses the setup workflow. Stopped or
incomplete scans can map retained services; partial capacity approval includes
only successfully checked multiplexes.

Live capture policy is independent of playback visibility. Overlay defaults off;
menus mute/hide decoding while capture can continue. Stop temporarily hides an
enabled overlay. Resume-last-channel defaults on for new settings. Volume learning
uses non-repeat raw codes logged by the active player/tuner and saves only after
confirmation, retaining mute. Quick repeated Info shows available diagnostics.

Text toggles software subtitles over the video plane. A bounded basic-Latin
teletext decoder reads subtitle data units; optional FFmpeg supplies DVB bitmap
frames without transcoding AV. PCR-based positioning excludes reclaimed buffer
bytes and restarts after seeks. Missing bitmap decoder is reported in the UI.
Teletext selection uses the PMT language/type/page descriptors, preferring the
normal English subtitle track. PSI sections may span TS packets. Only the
selected PID/page contributes captions; other teletext pages cannot clear it.
Both subtitle and ordinary teletext units can carry rows for that selected page.
The Text notice identifies the selected language/page. Recordings and retained
buffers use the same selection path, reading PMT data after reclaimed bytes.
Caption text uses 44px white Arial/Helvetica/DejaVu Sans with black boxes behind
each line, preserving broadcast casing and line breaks. Captions rise above the
lower third while it is visible. Info carries the synopsis separately from the
programme title; the centre panel is hidden if the synopsis is missing or only
repeats that title. The second-press diagnostics remain available.
Full international teletext and hardware caption synchronization need further
acceptance. Startup repairs installer-owned TVHeadend LAN ACL entries.

## Experimental network player input

`source/frontend/network_player.py` is a standalone prototype, separate from menu
and peer discovery. `htsp.py` implements bounded synchronous HTSP v24 framing,
authentication, recording reads and byte seeks. Recording playback uses HTSP
fileRead; live TV requests a fresh HTSP ticket and receives a pass-profile MPEG-TS
stream over HTTP. Direct HTTP/HTTPS transport streams are also accepted. A private
loopback relay normalizes input for the existing NxClient hardware player, keeping
network protocols and credentials out of the vendor-ABI process. No tuner-manager
or Wayland changes are needed. Probe mode checks TS framing only, not codec support.

The prototype is opt-in and not shipped. Standalone playback
requires the normal frontend to be stopped first, and the native Phoenix player
installed and selected. Default --play uses `network_cache.py`: finished recordings
are downloaded completely and indexed before playback; live streams use a private
rolling TS/NAV buffer through the existing timeshift engine, with no tuner mapping.
Both use the native indexed-file controls (skip, scrub, FF/RW and pause), constrained
to available indexed content. The cache defaults to 8 GB, reserves free space and
owns a distinct chroot bind mount. Failure to stop/unmount retains private files.
--sequential preserves the earlier unindexed relay path. --prepare-only validates
recording staging/indexing without decoder allocation. No persistent resume or
watched-state changes are added. Full HTSP live subscriptions would
need elementary-stream/PES integration or a TS remuxer. See
`docs/NETWORK-PLAYER-PROTOTYPE.md` for source configurations and acceptance steps.
On-board transport, recording indexing and live-buffer indexing have been tested;
physical remote controls and on-screen playback remain to be accepted.

## Volume keys and direct live audio

Playback bind detection reads `/proc/self/mountinfo`, including same-filesystem
bind mounts that a stat-based mountpoint check can miss. A frontend restart reuses
existing binds instead of stacking another layer. Shutdown drains legacy media
bind stacks after services/decoders stop, using bounded normal unmounts. Busy
mounts still abort before storage is unmounted; no lazy or forced unmount is used.

Before activation, the RAM updater re-verifies the package checksum, signature
and payload hashes, then runs its data-stop shell helper from a private RAM
directory when supplied. Thus a new PC updater can stop an older core using
the corrected shutdown order before exchanging cores. Old packages without
that helper retain the installed-script path. All identity, staged-core,
credential and recording guards still precede shutdown. An older TV-menu
worker cannot gain this behavior until updated; affected old cores use the
new PC updater once. The helper is removed after shutdown or failure.

When settings/volume-keys is absent, playback uses the previously discovered NEC
mapping fd02fb04,fc03fb04,f609fb04 (up, down, mute). A valid override remains supported;
an empty file explicitly disables the DVR volume keys. Malformed/unreadable files
disable the keys. Startup writes the validated mapping into chroot /tmp/volume-keys
for the tuner manager. This mapping is specific to the previously tested remote's
TV programming; other programmed remotes need their actual NEC codes.

Settings > Remote Control > Configure Volume Buttons learns Volume UP, Volume
DOWN and MUTE in that order. Repeated or already learned codes are ignored;
three distinct buttons and explicit Save are required. Save replaces all three
mapping fields and synchronizes the live decoder mapping. Cancel, timeout and
incomplete tests preserve the existing mapping.
After the test receiver stops, its saved Mute state is cleared while preserving
the volume level. Save, Cancel and Retry retain this cleanup even if selected
before playback shutdown finishes. Ordinary user-muted playback is unchanged.

The live decoder allocates its own optional input client, handles only those volume
codes, and releases it with its decoder allocation before buffered playback takes
over. Missing input APIs do not prevent decoding. All live decoder settings changes
run on its worker thread. The player and manager share chroot /tmp/player-volume
as a level/mute pair: 0 through 20, 20 at unity and 0 silent. The shared curve uses
squared amplitude: level 10 is quarter amplitude (-12 dB), about 8 dB above the
original 2 dB-per-step curve. Low settings remain quiet, with finer steps at the
upper end. The native player, live decoder and fallback preload share the table. Up/down
clear mute. All three decoder matrices receive the selected diagonal gain and mute;
the NxClient server-wide decibel settings are never changed. A rejected live decoder
change preserves the previous logical/saved level. This is session state, shared
across channels and playback handovers, and resets when the chroot's tmp is cleared.

Direct live publishes atomic, freshness-limited /tmp/live-volume feedback. The menu
keeps it separate from player position, preserving the LIVE programme bar and normal
fade. Volume feedback also refreshes with a menu overlay and resets its event counter
comparison when decoder ownership changes. The live worker reloads the saved volume
on every decoder acquisition, including return from pause/recording playback.

Host mocks and ARM linking validate the control path, not audible attenuation.
Hardware acceptance must confirm PCM volume on actual HDMI outputs and audio codecs;
see BUILDING.md. The frontend and rebuilt tuner manager must ship together.
The initial live hardware test confirmed Mute and indicator updates, while gain
steps remained inaudible. API success is not an attenuation acceptance criterion.
Additional source logging reads the matrix back through the same handle after
SetSettings to distinguish stored gain from audible output routing.

HDMI Auto mode can select Dolby passthrough even when the application starts only
the primary decoder with no encoder/secondary path. The audio server's actual
output status must be checked; decoder setup alone does not prove PCM output.
Settings > HDMI Audio offers PCM (default) and Dolby Passthrough. The selected mode
persists in viewing.json. Focusing Dolby Passthrough shows "Volume controlled by TV
in this mode" in the sidebar. The frontend atomically synchronizes the preference
to chroot /tmp/hdmi-audio on startup and save. Native clients check it while running,
so a menu-over-live mode change takes effect without a restart. The fallback player
receives the same preference in its launch environment.

The shared audio-routing helper selects PCM for DVR volume, or Auto for Dolby
Passthrough: supported Dolby formats pass through, while other formats retain the
server's safe PCM fallback. Passthrough disables DVR volume/mute keys and the DVR
indicator, and resets decoder gain/mute to unity/unmuted; the last PCM level/mute
is retained for switching back. The helper preserves gain, delay, channel and other
output fields. Settings
are read fresh before every write/retry: the first word is sequenceNumber, so a
stale whole-settings snapshot can be rejected. The settings offsets and output-mode
enums in audio-routing-abi.h are generated from the matching audio server's DWARF.

## Required target firmware files

Installation and display startup require the necessary target files and accept
firmware version variants without comparing them to the development box's hashes.
Harvest selects dependencies from approved read-only firmware roots, preserving
newest ARM browser/resource matching, complete remote maps, font validation and
mandatory per-device configuration. Missing files remain fatal. Preparation uses
the same policy and records REQUIRED_FIRMWARE_FILES_V1. Actual-copy checks and
package/update integrity remain enforced; kernel/memory/slot checks are retained.

## Configurable live timeshift

Settings > Live TV Timeshift Options selects Default (four hours, 24 GiB safety
cap) or a custom whole-GB rolling buffer, and one of two mutually exclusive modes.
Buffer only while watching is the default and retains the ten-minute menu timeout.
Continuous 24/7 capture retains the last channel through standby, menus and saved
recording playback. Tuning another live channel replaces the old buffer; returning
to the same channel reuses it. Shutdown still closes capture and the indexer before
mount cleanup. No standby restoration or unconditional live-channel display is added.

Custom GB means 1,000,000,000 bytes. Draft sizes clamp to floor(90% of free bytes /
GB), with a second check on save. Runtime caps the requested size against available
space, preserves a free-space reserve, and frees older TS blocks under size/time
or disk pressure. Player/index offsets stay fixed. Unsupported hole punching or
insufficient space stops capture safely instead of exceeding the limit. Index size
is included in the byte budget. Audio metadata is cached before old TS blocks are
reclaimed so a retained buffer can resume with the proper track.

Each capture also owns an atomically replaced `live.ts.meta` sidecar. It stores
video/audio PIDs and codec names, the separate PCR PID, a random capture-session
identifier and the oldest retained seek time. The native player accepts metadata
only for the session passed by its launcher, refreshes the lower seek bound while
playing, and moves a paused or rewinding viewer forward when capture overtakes
their position. Codec detection no longer depends on the reclaimed file header.
Old captures without metadata are probed at the first retained extent (or the
recent tail when extent discovery is unavailable). The scrub marker and time
label use the retained window's coordinates, matching the main buffer bar.

The tuner-manager `/buffer/<frequency>/<sid>[/bandwidth]` endpoint reserves tuner
four exactly as `/live` does but starts with video/audio decoding disabled. This
allows capture while the recording player owns the screen. `/decode/on` reattaches
without reopening the capture; the other three tuners remain reserved for Tvheadend.
The matching native manager and frontend must be assembled together. Published
hardware acceptance still requires long-running rollover/low-space tests.

## Channel-change priority

A different live channel cancels the old capture immediately, even in continuous
capture mode. CH+/CH-, numeric selection, guide/menu selection and web selection
use the same cancellation path. Old subtitles and pending pause handovers are
invalidated, and older digit/channel-preview timers are cleared so the latest
selection wins. Startup waits observe both application shutdown and a replacement
playback request; a cancelled startup cannot launch its old player afterwards.
A replacement live channel also shortens the display player's termination grace
to one second before killing that player if necessary; recording services are
not part of that process.

Each capture owns an HTTP transport that shuts down only its sockets on cancel,
including while waiting for response headers or stream data. The writer owns
closing the response; closing a buffered reader from the UI thread could itself
block on the reader's lock. Capture-specific Digest handlers preserve the normal
Tvheadend login without changing the shared API handler or other streams.

The writer checks its capture session and cancellation after each read. Stop
joins the writer for at most two seconds and does not reuse its files if it is
still alive. The old indexer is also stopped before files are removed. This keeps
late data or metadata from being written into the next channel's buffer.

A reserved-tuner HTTP 503 is retried within a two-second window, allowing the
previous manager session to finish releasing tuner four. If the direct tuner is
still unavailable, normal playback uses the live relay and captures in the
background, rather than waiting for the ten-second buffered-playback lead.
Changing channels overrides the development `live-start=buffer` switch as well.
That switch remains available for an initial buffered-start diagnostic session.
RF lock and decoder acquisition still take their normal time. The existing
CH+/CH- selection interval and numeric-entry interval are unchanged.

Choosing a recording, opening menus or standby can still retain the previous
live capture when continuous mode is enabled. Scheduled recordings on Tvheadend's
other three tuners are not stopped or retuned by live-channel cancellation.

## Smooth live pause and resume

Normal live capture uses MPEG-2/AVC checkpoints and a session-bound growing TS
relay with frame-targeted input through the native playpump. Direct tuner playback
still provides quick tuning. Pause/navigation hand over to the managed mapped
buffer, retaining rolling disk limits and cancellation, without a live NAV index.
Prototype v2 validates replacement streams before resetting the pump/clock in
the same native process, retaining decoder leases and the display. It holds the
last picture and gates fresh decoder PTS, preserves pause, coalesces navigation
and ignores unavailable or sub-second boundary jumps without closing playback.
Prototype v3 adds a three-second live reserve to startup, saved targets and seeks.
Atomic session/generation-bound metadata drives native A/V-clock holds at that
boundary, resuming with three seconds available. User pause remains independent;
stale data or an unrefilled playing source fail safely. Mapped audio operations
are checked and logged. Ordinary finite files retain their full end.
See `MAPPED-STREAM-PROTOTYPE.md` for protocol, constraints and acceptance steps.
The v4 player adds continuous frame-preview FF/RW speeds, preserving decoder and
display resources and muting audio through scans. Play cancels a pending preview
and returns to normal speed. At the oldest retained point reverse pauses; at the
safe live boundary forward returns to normal. The UI uses the native LIVE flag,
not a short-delay heuristic, and distinguishes pause from automatic buffering.
The canonical Python runtime is a signed boot/core script accepted by older
update workers; the frontend import shim is for source/standalone use.

The following indexed handover details describe the retained legacy fixture path
and recording player. The default mapped live path waits only for a usable
checkpoint and its three-second reserve, including short frozen resumes.

Near-live navigation preserves the initial Left/Right/Rewind/Forward action across
the tuner-to-buffer handover. Left/Right move thirty seconds (remaining paused
when the live picture was already frozen); rewind/forward start the selected trick
speed. Startup's temporary playing state is not a resume: automatic short-pause
return requires an observed pause, and ignores in-flight seeks and intentional
navigation. Explicit fast-forward can still catch up to live.

The native player waits up to five seconds for authoritative SDK indexed bounds,
clamps targets inside the retained range with a three-second live-edge margin,
and avoids repeated sub-second boundary seeks. Live seeks are serialized: later
arrows update one desired target, calculated from the pending target rather than
stale playback position. After position/picture settling, at most the latest
target is submitted with bounds checked again. A three-second timeout discards
queued work; Stop/channel replacement cancels it. Paused live scrubbing uses fixed
thirty-second steps. Status/logs expose indexed bounds, target and pending state.
These guards retain the existing NAV-based player and require box acceptance.

Pause on the live tuner no longer stops the decoder. The frontend asks the tuner
manager for `/decode/freeze`: the live video decoder holds its current picture
(`NEXUS_VideoDecoderSettings.freeze`), the live audio decoder is muted, and the
manager answers `{"decoding":1,"frozen":1,"pts":N}` with the PTS of the picture
on screen. The view mode is `frozen`; the overlay shows the paused position.
`/decode/thaw` undoes it. Both are optional: an older manager, a refused setting,
or `/data/native-frontend/live-freeze` containing `0` falls back to the old handover.
Freezing waits for an indexed buffer with a usable position; an early Pause is
clamped to its beginning. A refused audio mute rolls the freeze back. A failed
thaw retains the frozen state for retry, and buffered playback waits for the
manager to confirm it has released the decoder.

From the frozen picture, Play/OK resumes. If the buffer is less than the minimum
lag behind live, the manager simply thaws (no player start). Otherwise the
manager releases the decoder and phoenix-player starts on the buffer with
`PLAYER_START_MS` (the frozen position) and `PLAYER_START_PTS`. Left/Right/FF/RW
from the frozen picture start the buffer player paused on that picture. The
player seeks `PLAYER_START_PTS_LEAD_MS` (default 2000) earlier, calls
`NEXUS_SimpleVideoDecoder_SetStartPts`, and keeps the decoder muted until the
first picture at or past that PTS is shown (`PLAYER_START_PTS_REACHED`, or
`PLAYER_START_PTS_MISSED` after 5 s). `/decode/off` also reports the last shown
PTS, so the old handover lands on the right frame too.

Both decoders use `eHoldUntilFirstPicture` as their channel change mode
(`LIVE_HOLD_MODE`, `PLAYER_HOLD_MODE`), so a restart in the same process keeps
the last picture instead of blanking. Whether the hold survives the decoder
moving between the manager and the player processes is a box check; a single
decoder owner for live and buffer is the follow-up that removes that gap.

The minimum lag before the buffer player is used is 10 s. The 3 s setting in
build58/59 caused physical-box underruns after short pauses and has been reverted. A
`/data/native-frontend/live-min-lag` file with a millisecond value overrides it
(`10000` restores the old behaviour).

## Display state on startup (build42)

Every frontend startup starts awake, including normal reboot, update, rollback
and cold boot. Standby is held only in memory; the obsolete settings/standby file
is ignored and removed on startup, with cleanup failure leaving the display on.
Settings restart also clears standby before requesting reboot. Last-channel resume
remains a separate preference: show the menu when Off, or resume live TV when On.

## On-device GitHub updates (build39)

Settings > Check for Updates reads the latest 30 public releases from the fixed
`smd81734/PhoenixDVR` repository. Only published, non-draft, non-prerelease assets
named `phoenix-update-YYYY-MM-DD-buildNN.tar.gz` qualify. Versions compare numeric
date/build components against the installed version; equal and older packages
are never offered. Each release must attach its standalone signed update package.
Installer/source ZIPs are ignored. A missing package is reported as no newer
standalone update, rather than downloaded as an installer ZIP. Nothing is pushed
or published by checking or building Phoenix.

Checking, downloading, verification and staging run outside the menu lock. HTTPS
release discovery uses a ten-second network timeout, separate from download
timeouts. The update page polls and renders once a second even when the controller
revision is unchanged. Background jobs expose an immediate busy indicator; checks
show elapsed time and a slower-response message after eight seconds. Back stays
available and duplicate checks are ignored. Completion and retryable errors clear
the indicator without another key press.

HTTPS
uses normal certificate verification and permits redirects only to GitHub's API,
website and release CDN hosts. No GitHub credentials or inherited HTTP proxy
credentials are used. Metadata is capped at 2 MiB, downloads at 64 MiB and expanded
gzip contents at 128 MiB. Downloads stream to the verified system disk, with size,
optional GitHub SHA-256 digest and free-space checks. Filename/metadata are only
discovery hints: the installed Phoenix publisher key must verify the package's
signed manifest, file checksums, paths, platform and version. The signed version
must match the offered version and still be newer before staging. There is no
unsigned/custom-key override or key downloaded from GitHub in this flow.

The installed `data/phoenix/update.py` and its trusted public key are copied to a
private `/run` directory. The UI invokes the same isolated transaction worker used
by the Windows app: init, uploaded, stage, status and launch. It retains storage
identity checks, atomic exchange, free-space checks, credential preservation,
settings backup and the previous core. No firmware or persistent settings-schema
migration is added. The signed update allowlist and clean-boot frontend list must
both include update_settings.py.

After staging, Install update and restart opens a separate confirmation with Back
selected by default. The worker checks active/imminent recordings immediately
before queueing and again before service shutdown. Blocked/failed updates show a
message and retain their transaction evidence. A detached RAM worker applies the
update and requests the existing init-managed restart. The normal boot USB remains
required. Settings/online-update.json stores only the session and target version;
the next frontend polls health after reboot, using the existing UI/Tvheadend/
display/tuner checks before declaring success. Interrupted preparation is reported
for a fresh download. Restore previous version has its own confirmation and uses
the existing guarded rollback worker; it preserves current settings and recordings.

This feature needs one initial deployment with a compatible updater (build39's
Windows installer/helper or an equivalent supported installation). Afterwards,
published signed releases can be installed entirely from the TV remote. Hardware
tests must cover HTTPS/clock/network failures, stage/restart, post-boot confirmation,
recording races and rollback. Host tests do not establish on-device acceptance.

## Viewing and recording navigation (12 December 2026 development)

Record once books the highlighted/current EPG episode. Record again on that
scheduled episode creates a Tvheadend AutoRec rule. Broadcast series CRIDs use
`dvr/autorec/create_by_series`; feeds without a series link use an escaped,
anchored title rule limited to that channel via `dvr/autorec/create`. Existing
enabled matching rules are reused. The episode booking is retained. The guide
and live notices distinguish episode and series bookings.

Menu, Guide and Back/Stop retain the current live tuner/relay and growing pause
buffer. From an open guide/submenu, Menu opens Home over the ongoing picture;
Menu at Home hides it. Leaving a pause-buffer player returns to live with Home
visible. Switching channel starts a new buffer; selecting a saved/in-progress
recording ends the live session. Standby ends it too. Ten minutes without remote
input while menus are visible ends live buffering; unattended full-screen TV is
unaffected. The timeout clears live resume eligibility.

Settings > Resume last channel on reboot defaults to Off. Persistent
`settings/viewing.json` records the preference, last channel UUID and whether
live TV was active. With the setting enabled, wake and normal/cold startup tune
that channel when the backend is available and initial setup is complete.
Standby and service shutdown preserve eligibility; watching a recording clears
it. Invalid/removed channels leave the menu available. This responds to the
Phoenix remote's screen standby control; it does not detect an independently
powered-off television or add HDMI-CEC sensing.

Recordings opens show folders (case-insensitive titles), then season folders
where numeric or TVH episode display metadata supplies a season. Unseasoned
episodes stay directly under the show. Episodes sort numerically, with broadcast
date/subtitle to distinguish copies; entries without episode metadata show date
and subtitle. Active recordings and their show folders appear first. Folders
cannot be deleted; playback, resume and red-button delete act on individual DVR
UUIDs. Back refreshes folder contents so deleted entries disappear from parents.
These are UI groups; recording files are not moved or renamed.

Host regressions cover this lifecycle. Native playback/remote routing, actual
series rules on the target backend, standby and power-cycle behavior still need
device acceptance. Source changes are not a deployed update.

## Runtime storage and services

New installations can place the entire system and persistent store on internal
SATA or external USB storage. The installer records the XFS UUID, transport,
model, serial, sizes and a random installation token. Early boot searches XFS
first partitions read-only without replay, matches the token, then checks the
recorded geometry and serial before writing. Duplicate matches stop boot. The
runtime storage service and update worker verify the mounted device against the
recorded policy, independent of Linux disk letters. Legacy policies continue to
require `/dev/sda1`. The existing boot stick remains required in its boot port;
external storage uses the other USB port. BOLT enumeration, USB storage through
reboot/update/shutdown and power-loss behavior need hardware acceptance.

The Windows installer's RAM bootstrap also supports explicit replacement-drive
preparation and an optional HDMI setup display before storage selection. See its
storage and setup-display design for erase safeguards and the opt-in USB keyboard
debug shell. These features do not change installed tuner or playback behavior.

The ARM tuner manager discovers services using PAT/PMT data rather than compiled
regional channel lists. On-device band sweeps discover multiplex frequencies;
capacity checks gate playlist publication before Tvheadend discovery and mapping.
Three tuner streams serve Tvheadend while one tuner is reserved for direct live
decoding. The tuner manager is a standalone NxClient program that loads the
vendor tuner library by name; no vendor program is patched or used as its host.
Tvheadend sees the tuners only as network streams, so it has no signal figures.
Each manager worker reads the vendor library's signal strength and quality
(optional DTV_frontend_GetStrength/GetQuality, 0-1000) after a lock and every 5
seconds while streaming, on its own thread. GET /status reports them per tuner as
percent (null without a reading) plus the raw values, /lock adds them for the
sweep log, and MANAGER_SIGNAL lines go to the manager log each minute. The web
Settings tuner cards and the TV Info diagnostics panel read them from /status.
Playback uses our own NxClient player (phoenix-player) for local files, the growing
live buffer and loopback HTTP; the vendor play app and its preloads remain only as a
fallback (/data/native-frontend/player containing 'vendor').
Australian and European DVB-T plans are search ranges, not preset
transmitter lists or support for other broadcast standards.

The frontend exposes Welcome, progress, retry and completion states.
After successful channel mapping, first-run setup asks whether to enable XMLTV
or use only the over the air guide. XMLTV opens all 51 provider regions and saves
the chosen feed in supplement mode through the existing persistent importer.
Aerial-only saves mode off. Up/Down select, Left/Right page the region list and
Back returns to the guide choice without repeating the scan. The choice and
region position survive restarts. Setup completes after the choice is saved;
guide downloads run in the background. Accepted installations are not prompted again.

Settings,
Tvheadend configuration, recordings and indexes live under
`/mnt/recording-disk/phoenix-pvr`. Replacing the core must preserve this store.
HDMI defaults to 1080p50 and Chromium uses a Phoenix profile. Stock browser
resources and remote maps are copied as directory trees without special-casing
individual map files.
The home menu opens Settings, then Device info. This read-only page shows the
installed frontend's `version.txt` and the current eth0 IPv4 address, refreshed
while open. It works without the Tvheadend backend and reports missing network
connectivity clearly. Back returns through Settings to the home selection.

Settings → EPG settings includes 51 XMLTV.net regions with HTTPS feed URLs and
lists regions from https://i.mjh.nz/au/ using only direct
child directory links. Cached choices and bundled defaults support offline
selection. The TV remote selects a region and mode without text entry. Selecting
a feed keeps the current mode; a new installation stays on aerial EPG until the
user enables XMLTV. Refresh intervals are 6, 12 or 24 hours (default 12), with a
manual refresh action. Region discovery runs daily independently of imports.

Web Settings also offers Custom URL beside EPG feed. A paired POST starts a single
background load using the shared HTTP/HTTPS downloader and plain/gzip XMLTV
parser. Only validated feeds replace the saved selection and populate the existing
mapping selectors; loading also works with XMLTV disabled so users can map before
enabling imports. The URL, mode, interval and mappings persist in the shared store.
New URLs clear old assignments; the same URL preserves them. A concurrent TV
settings change cancels the load's selection, and web EPG edits wait for the job.
The UI polls only while loading, then restores the form and mapping choices.
Feed errors are redacted rather than exposing query tokens.

The channel catalogue carries a hash of the feed URL and accepts older untagged
caches for installed-version compatibility. New readers hide a cache for another
URL, and workers reject publication after a feed change. Downloads interrupted by
a configuration change do not proceed to import the previous selection. The TV
mapping page uses the same catalogue reader as the web. URL input is limited to
2048 characters, with HTTP/HTTPS, valid ports and no embedded login or fragment.

The Tvheadend supervisor owns a separate Python XMLTV worker, including shutdown
and backend restart cleanup. It uses the existing local authenticated API and
external XMLTV Unix socket, without restarting Tvheadend or interrupting tuners.
Downloads and expanded gzip responses are capped at 32 MiB; malformed/empty feeds
and entity declarations are rejected before configuration changes. It imports
only channels matched by an explicit channel assignment, unique positive integer
LCN, or unique case-insensitive display name, in that order. If no LCN exists,
names can also match after punctuation and trailing region labels are removed;
HD markers remain significant. Duplicate LCNs require a distinguishing name or
manual assignment. Manual exclusions and missing manual source IDs never fall
back to automatic matching. The Channel mapping page lists the downloaded feed
catalogue and supports automatic matching and exclusion. Channel names, numbers
and icons are preserved. Feed selection resets manual assignments for the region.

XMLTV has higher priority than aerial modules in supplement mode; Tvheadend
resolves overlapping programme data. XMLTV only disables all aerial EPG modules
after socket delivery succeeds, including for channels without an XMLTV match.
Previously collected guide events are not purged. Failed refreshes retain prior
guide data and retry after five minutes. A socket completion confirms delivery,
not the number of events accepted by Tvheadend. A persistent journal records
the previous module, channel and source options before changes; aerial-only mode
restores them. Supplement mode restores previous aerial module enable states even
when the selected feed is offline. Settings and status live in persistent
settings/xmltv*.json; the code overlay contains no user feed or channel choices.
Module snapshots retain type/name identity because grabber UUIDs change after
backend restarts. Legacy stale aerial snapshots without identity are archived in
xmltv-orphaned-modules.json; current module states are retained rather than
guessing the old mapping. The unique External/XMLTV module can be rebound safely.
Refresh status records the mapping method for every enabled channel and the
mapped/total count. Feed LCNs are used only for matching, never to renumber channels.

Required target configuration uses presence-only dependency entries because its
contents may vary by device. Source-to-copy hashes remain verified locally.
Firmware binaries and libraries retain their reference-hash checks.

Alpine uses the writable HDD directory `phoenix-user-system/root`, outside the
replaceable application core. Early boot verifies the installation disk, seeds
this directory from the private boot archive, bind-mounts it for switch_root and
retains the whole HDD at `/mnt/recording-disk`. Only `/run` (32 MiB) and `/tmp`
(64 MiB) use tmpfs. The compressed selector copy is removed before entering
Alpine; the complete filesystem is never expanded into RAM.

Stock initramfs BusyBox 1.21.1 provides sha1sum but not sha256sum. SHA-1 is used
only to detect changed private boot archives; signed package verification still
uses SHA-256. An unchanged boot reuses the HDD root. An archive change stages a
complete seed on HDD, then refreshes packaged local boot scripts and preserved
account/SSH identity, hostname and per-device firmware policy. Installed package
files, APK database and other configuration/data remain. Packaged local script
names are reserved; distribution/kernel upgrades need separate compatibility work.

Preparation excludes Python bytecode and cache directories from the boot overlay.
Existing private archives can contain caches created by preparation-time imports;
the changed-archive merge skips real `__pycache__` directories in managed bin,
sbin and lib directories. Symlinks remain rejected. This permits updates from
older archives without treating an import cache as a managed executable.

Root publication uses a synced directory rename. A complete staging seed can
resume an interrupted merge; incomplete extraction stops for recovery without
publishing a partial root. Managed path links and an unmarked existing root are
refused. Startup still harvests the device's stock Wi-Fi files before the stock
initramfs is discarded. Root and recordings share disk space without a quota.

Service stops retain the disk when it backs the live root. Core activation and
rollback request normal init shutdown. The init shutdown action stops remaining
user processes, syncs and remounts the backing XFS filesystem read-only. RAM
recovery keeps its original unmount lifecycle. Core rollback does not undo user
package changes; rollback to pre-disk-root boot code uses that older RAM mode
and leaves the HDD root intact. Initial installation refuses a leftover user root.

The signed stock kernel and vendor ARM/glibc libraries remain external
dependencies. The Windows installer preserves detected kernel/root selectors
and resolves stock-root partitions through verified GPT data. Native components
retain the vendor ABI and relocation requirements.

Provisioning prepares a candidate before activation. HDD identity, package
hashes and safe shutdown remain required. No build command writes to a DVR.
Windows updates use a separate RAM worker and an allowlisted code-only package.
The worker stages a clone beside the core, preserves the live password/SSH
identity in its boot archive, retains per-device code dependencies and leaves
`phoenix-pvr` in place. Activation checks active and imminent recordings again,
stops services, snapshots settings and atomically exchanges complete directories.
The boot path remains a complete directory across the exchange. The prior core
is retained; rollback refreshes its credentials from the current installation
and never restores an obsolete recording catalogue over newer user state.
Signed packages use a publisher RSA-3072/SHA-256 key; custom publisher keys are a
user choice. Unsigned packages require explicit approval outside the package.
Invalid signatures cannot use the unsigned fallback. Update format 1 allows no
settings-schema migrations, firmware changes or base-image replacement. Startup
confirmation is performed after reconnecting to the same SSH host identity.
The design does not claim recovery from every early boot/network failure.
Default Tvheadend access follows the runtime Ethernet IPv4 subnet, retaining
loopback and password authentication. Temporary link-local installer addresses
are never saved as LAN access. Only the marked automatic rule changes; explicit
`--allowed` networks and custom access entries remain fixed. The supervisor
updates the rule offline before launch; DHCP events update it through the API
while running, without restarting recordings.

DHCP runs independently of display startup and retries for late cable/router
availability. Time recovery restores the UTC hardware clock when exposed by the
kernel, then applies a saved last-known time as a lower bound. Saved time is
approximate: it cannot account for elapsed time while unplugged. NTP runs in
bounded attempts; settings/ntp-servers can name local servers (one per line), and
an empty file disables NTP. When NTP fails, the local tuner manager supplies DVB
TDT UTC from up to three discovered multiplexes. This requires an aerial signal,
completed channel discovery and a free streaming tuner. PID 0x14 is retained in
the manager's filtered streams. Successful sync saves time and attempts to write
the RTC; shutdown saves again. A missing/non-retaining RTC remains supported.
Tvheadend starts even with an unset clock; guide and recording schedules need
accurate time. The home screen reports an unset/approximate clock and startup
failures. Initial backend startup retries three times; native tuner initialization
retains its reboot-before-retry protection. The display server starts first, right
after the HDD data mount, and is ready when its socket appears (no fixed wait). The
UI then starts at once and shows a start-up screen until Tvheadend is RUNNING (at
most 10 minutes after boot; any key skips it), with its existing
unavailable-backend handling. Clock validity does not gate Tvheadend or its
supervisor. Time recovery records its current source in /run/phoenix-time-status
and logs attempts in /var/log/network-time.log.
Boot, RF capacity, playback and recovery changes require hardware validation;
host tests do not prove compatibility with every firmware version.

## Menu, playback and network (preview32)

- Recordings return to the menu at their end: phoenix-player gets
  PLAYER_FINISH_AT_END=1 for completed entries and exits once playback sits within 2 s of the index end
  for 3 s with no progress, unless the viewer paused or the index is still growing.
- Play/OK after FF/RW returns to normal speed (both phoenix-player and the vendor
  play preload); otherwise Play/OK toggles pause.
- Menu (KEY_MENU 1073742338) or Guide while watching live TV from the live tuner
  draws the menu over the picture with translucent panels (view `overlay`). Back
  from Home or Menu again hides it; choosing a channel or recording replaces live TV
  as a channel change does; Stop ends live TV. On the pause buffer, Menu/Guide
  return to the live tuner first, because the player owns the remote there. With
  nothing playing the menu is opaque.
- Standby (Power) interrupts playback, so the live session ends: the buffer writer,
  follow indexer and the live tuner stream stop and the buffer files are removed.
- Red (KEY_RED 403) on Recordings asks before deleting; an active recording is
  stopped first (dvr/entry/stop, then dvr/entry/remove). Its resume point and
  trick-play index are removed too.
- Settings > Network configuration (network_settings.py) edits Ethernet and Wi-Fi
  addressing: DHCP or static, subnet mask, gateway and up to two DNS servers, typed
  with the number keys. /usr/local/sbin/phoenix-network validates and saves
  phoenix-pvr/settings/network.json and applies it. A static address runs the DHCP
  event script with udhcpc's variables ("bound"), so routes, DNS, SSH and
  Tvheadend's LAN rule behave as with a lease; custom DNS with DHCP replaces the
  router's. The Wi-Fi network page moved under it. The installer writes the same
  file with the same validator.
- preview33: the guide over live TV hides the menu list behind it, and Settings >
  Restart (with confirmation) ends playback and runs an init-managed reboot (data-stop
  first), as Power off does for a shutdown.

## Scheduled recording controls

Settings > Scheduled Recording Options edits the installation's default DVR
profile. The native TVH default already exists after provisioning and has a blank
name; reuse its configured UUID rather than create a competing recording profile.
If no default/configured profile is available, create a named `default` profile
with Phoenix's recordings directory. Settings remain in TVH's persistent store.
The controls map to `record` (series duplicate handling), `removal-days` (file retention, distinct from recording
log retention), `remove-after-playback`, `pre-extra-time` and `post-extra-time`.
Class metadata and `idnode/load?meta=1` supply the available enum keys, labels,
current values and read-only state. Popups send only the selected field through
`idnode/save`; Back/Cancel performs no write. Unsupported fields are explained.

Scheduled recordings has Upcoming Recordings and Series Recordings tabs; Left/Right
switch tabs and retain each list position. Upcoming contains individual scheduled
episodes, including series matches. Series contains every autorec definition,
including rules with no upcoming matches. OK on an upcoming episode edits that
episode's padding. OK on a series rule edits its `start_extra`/`stop_extra`, `btype` and `record` duplicate
handling. The new/all episode labels use the server's broadcast-type enum keys,
and retain its other choices including unknown/repeat handling. Newness depends
on EPG flags, independently of duplicate detection. Series rules without upcoming
matches remain in the series tab. Season controls require writable `minseason` and
`maxseason`: current season sets both to the selected programme's EPG season;
all seasons clears both. Season metadata is read from numeric fields, episode
display text or the associated EPG broadcast. No season is inferred from titles.
The UI explains missing metadata and TVH's allowance for unknown-season events.

Red opens a confirmation with Cancel selected. One booking uses
`dvr/entry/cancel`; deleting a series validates its UUID against the autorec grid
and uses `idnode/delete`, removing future matches while retaining recorded files.
Active-entry cancellation is described as stopping that recording. Both booking
caches are cleared after cancellation so a subsequent booking can be made again.
Existing revision, standby and playback guards also apply on the scheduled page.

New series rules store the show title in Name and retain the separate escaped
matching expression or broadcast series link. Lists prefer Name; old unnamed
literal-title rules are displayed as readable titles without modifying their
match expressions. New default DVR profiles use duplicate handling 14, the
backend's "All: Record if EPG/XMLTV indicates it is a unique programme" choice.
Series rules continue to inherit the profile unless explicitly overridden.

Opening Live TV or the EPG focuses the channel whose pause-buffer writer is
currently running, including a background capture while menus are open. No tuner
change occurs until the user selects playback. The grid carries the opening focus
through asynchronous loading and cached windows; subsequent navigation and returns
from programme details retain the user's position. Dead/stopped buffers do not
override selection.

Finished indexed local playback reports an incremented TVH `playcount` when its
position is within the existing end-of-recording threshold. Partial playback and
active recordings are excluded. This enables TVH's own played-file removal timer
for local playback; its Forever retention protection remains authoritative.

API reference: https://docs.tvheadend.org/documentation/development/json-api/api-description/dvr
and https://docs.tvheadend.org/documentation/development/json-api/api-description/idnode.

## Frontend Digest authentication recovery

The frontend resets the urllib Digest retry budget around each top-level HTTP
request while holding its existing opener lock. Authenticated error responses
(such as missing channel images or rejected settings saves) can otherwise leave
that counter set until valid later requests fail with `digest auth failed`.
The request is not replayed, and authentication failures remain bounded.


## Release review corrections (29 November 2026)

Source exports bind input receipts to an explicitly supplied final installer ZIP;
maintained upstream receipts stay unchanged. Both source import paths are release
gates. Runtime rollback now separates directory exchange from successful boot:
it records the activation boot ID and target version, waits for the expected core
and a new boot, then verifies application health before reporting success. Legacy
rollback states without boot evidence remain unconfirmed. Rebuild the EXE, helper,
runtime and signed update together to deliver this change.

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

## Signed optional system assets

Build57 extends the clean-boot runtime with `payload/system.tar.gz`, pinned by
`MANIFEST.json.system_payload_sha256`. It carries only the patched ARMv7
TVHeadend APK, its stock rollback APK, package metadata and approved boot pixels.
Preparation validates a fixed member set and copies these into the candidate
boot overlay. It does not change the currently running package.

The signed update contains the same assets under existing flat
`rootfs/usr/local/sbin/` targets, plus the reviewed startup helpers. The original
build50 worker can validate and stage these paths without executing downloaded
code before its signature check. Both UI and PC activation use the normal core
transaction, recording guard, retained identity and reboot. Startup performs the
backend package change before tuner/backend autostart, with no network use.

The backend helper shares the core update lock and has a process-lifetime flock.
It retains the configuration and exact previous APK, records a durable journal,
uses one exact-version APK transaction for upgrades and downgrades, and verifies
the binary and authenticated server version. Install or health failure reinstalls
the previous package; a power interruption triggers recovery at the next boot.
The updated health worker will not confirm a mismatched backend. Configuration
and recording media are never reset. A core rollback retains packages in the
persistent HDD root; intentional backend rollback is a separate package action.

The boot picture remains optional. Startup uses the same reviewed splash helper
as the installer, preserves headers/custom images and requires a verified HDD
backup before writing pixels. It records successful image identity so a later
owner-requested restoration persists across restarts. Picture failure cannot
prevent backend startup. The PC Advanced page retains the original-image restore.

## AirPlay screen mirroring (1 January 2027 development)

`dvr/airplay/` adds two programs: phoenix-airplay, a static GPL-3 receiver around UxPlay's
library (no NEXUS or vendor code), and phoenix-mirror, an NxClient program like
phoenix-player that turns the received H.264 and AC-3 into a playpump stream on a host-mode
STC paced by the phone's timestamps. They talk only over a Unix socket in the chroot's
`/tmp`. The HTML menu runs them while Settings > AirPlay is on and closes its menu when a
phone starts mirroring; phoenix-mirror itself stops phoenix-player, asks the tuner manager
to release live decoding and gives it back afterwards. They ship in the optional system
bundle with the daemon's complete source and third-party notices (`airplay/THIRD-PARTY.md`);
see `airplay/README.md` for the build, settings, timing design and logs.

Settings > AirPlay (TV) and the web Settings AirPlay section share viewing.json: on/off
(off by default), a code on the TV for new phones, picture buffer (Low delay / Balanced /
Smooth) and sound delay, plus Forget paired phones. The name is the setup hostname. A code
is kept for one pairing across the phone's retries (UxPlay would otherwise forget it at the
first attempt, which after one wrong code locked the phone out) until the phone is let in,
90 s pass or three wrong codes are typed; the menu shows it over anything on screen.
Paired phones are one line each (key, name, model) in
`/mnt/recording-disk/phoenix-pvr/settings/airplay/clients`, read at every connection, so
forgetting them needs no restart.

## Menu themes (30 December 2026 development)

Settings > Themes on the TV and the TV themes section of the web interface's Settings
tab choose how the TV menu and web interface look. Built-in themes: Molten (the menu as written, and
the default), Sapphire (Molten in blue), High Contrast (white on black and dark greys)
are drawn in CSS. MythCenter is a theme pack with pictures: MythTV's MythCenter-wide
backdrop, green glass selection bar, a picture per menu page and page icons in the
header, with Droid Sans (Apache 2.0). Its pictures come from MythCenter-wide, whose
README says "the contents may be freely distributed and changed"; the pack keeps
that README and a LICENSE note. The web page uploads a theme .zip, applies or deletes
a theme and offers a starter theme.json.

The web interface now renders the selected theme on its first response and polls a
lightweight /api/theme snapshot every two seconds, including before pairing and
when returning from a hidden tab. The key and rendered theme come from one snapshot
so a concurrent selection cannot stamp old CSS with the new key. CSS variables map
every web panel/button/guide role to the shared palette; uploaded fonts, background
and logo use revision-stamped local assets. Applying a theme updates the stylesheet,
logo, browser colour and current-theme indicators without rebuilding the page or
clearing input. Out-of-order polls cannot restore an older selection.

TV theme.css and optional web.css are independent. Both are validated with the same
local-asset/UTF-8/size checks; the web CSP permits local fonts only. Public theme
appearance/assets support the pairing page, while guide/recording/control endpoints
keep their existing pairing checks. Missing/broken theme support falls back to the
default appearance. MythCenter 1.1 includes its web companion; built-in Sapphire and
High Contrast include web-specific logo/contrast rules. Replacing or deleting an
active theme refreshes web assets or resets the appearance without a page reload.

Theme packs: a theme with pictures is binary, so its source folder and built .zip live
in `dvr/assets/themes/` (outside `source/`, which the public source export keeps
image-free). `tools/build-theme-packs.py` builds `phoenix-theme-<id>.zip`
reproducibly (a build output, not in git); `test_themes` builds and checks it. On the box a pack in
`/usr/local/sbin/phoenix-theme-<id>.zip` is a built-in theme, read in place (updaters
accept files there, no folders). Release assembly does not place packs yet; until it
does, upload the .zip on the web page (it installs as an ordinary theme).

The code is `/usr/local/sbin/phoenix-themes.py` (source
`source/boot/rootfs/usr/local/sbin/`), a root-file update target like the web
interface, so installed updaters accept it. html_frontend.py loads it (`load_themes`,
logs `THEMES_READY THEME=<id>`, `THEMES_MISSING` or `THEMES_UNAVAILABLE`); without it
the menu is Molten and has no Themes entry.

Chromium 39 has no CSS variables, so a theme swaps colours. Every colour in menu.html
and guide.css has a role (`ROLES`, each with its Molten value; `test_themes` fails if
a new colour has none). The menu server rewrites the colours (hex and the rgb part of
rgba, keeping alpha; black overlays stay black) and the Texta font names in menu.html
and guide.css as it sends them, then adds `/theme.css` after the menu's styles with
the theme's @font-face rules, background image and own rules. Molten changes nothing.
`/api/view` carries `theme` (theme id and a file signature) and `item` (the highlighted
entry's id, for page pictures); menu.html reloads when the theme changes, so a theme chosen on the web shows within a few seconds. Any theme error
falls back to the page as written and logs `THEME_ERROR`.

A theme is a folder: `theme.json` (id, name, author, version, licence, description,
`tokens` for any role, font role or `logo` / `background_image`, `fonts`, and `pages` /
`titles` pictures keyed by page, "page:item" for the highlighted entry, or "*"), optional
`theme.css`, `preview.png`, images and fonts. `phoenix-themes.py --template` prints a
theme.json with every token at its Molten value; `--roles` lists the roles. Uploaded
themes live in `/mnt/recording-disk/phoenix-pvr/themes/<id>/`; the choice is
`settings/theme.json`. A missing or broken theme falls back to Molten.

Upload checks (`POST /api/themes/upload`, body is the .zip, paired device and
X-Phoenix header as for other changes): 8 MB zip, 16 MB unpacked, 64 files, 20 themes;
only .json, .css, .png, .jpg, .ttf/.otf/.woff and text files; plain names, no links,
no paths outside the theme; built-in ids refused; tokens must be colours, font names
or files in the theme; theme.css may not use @import, escapes or url() other than the
theme's own images and fonts (served from `/theme/<file>`). The menu's CSP already
limits styles, images and fonts to the menu server.

Page pictures show in `#metaArt` in the side panel (`#meta.art` while shown, so a theme
can hide the panel's text); header pictures replace the logo (`#brand.art`). Both come
from `window.PHOENIX_ART`, written into the page with the theme.

Not done yet: placing theme packs in release assembly, a theme gallery (download from a GitHub index), USB loading, theming
the web interface itself, and a PC-side importer that drafts a theme from a MythTV
theme's colours and images.

## Web interface on port 80 (29 December 2026 development)

Phones, tablets and computers on the home network open `http://<box address>/`.
Tvheadend's own pages stay on port 9981. The interface is
`/usr/local/sbin/phoenix-web.py` (source `source/boot/rootfs/usr/local/sbin/`): a
root-file update target, which every installed TV-menu updater accepts, unlike a new
`data/native-frontend/` file. html_frontend.py loads it into the menu process
(`start_web`), so it shares the controller and the Tvheadend login. If the module is
missing or port 80 cannot be bound the menu carries on and logs
`WEB_INTERFACE_MISSING` / `WEB_INTERFACE_UNAVAILABLE`; `WEB_INTERFACE_READY PORT=80`
means it is up.

Pages: Remote (all remote buttons, keyboard arrows on a computer), On now (watch on
the TV or in VLC, record), Guide (an all-channel grid laid out like the TV guide that
fills a computer screen, plus eight days per channel and search; a programme opens an
overlay with watch, record and record-series), Recordings (play on the TV or in VLC,
download the .ts, delete; cancel scheduled and series recordings), Settings (version,
addresses, uptime, disk, tuners and signal, streams in use, Open Tvheadend, paired
devices, and "How to watch shows on this device": store links for TVHClient, TVHPlayer
and VLC chosen for the phone or computer, plus the all-channel VLC playlist).

The Settings page uses native expanding sections, with open sections remembered
while navigating or applying a theme. New sections load independently on demand;
a failed backend does not hide the other settings. Paired devices can change the
same channel, EPG, viewing, network, recording-default and audio settings as the
TV. Direct settings calls do not navigate the television's menu. See
[Web settings](WEB-SETTINGS.md) for the reviewed menu coverage and checks.

Remote streaming controls are enabled in current source with
`REMOTE_STREAMING = true`: Watch in VLC links, app-store links and the channel
playlist are shown in build68. Phone/computer playback acceptance remains pending.
The build66 package predates this change and retains its disabled controls.

Programme overlays show the channel logo or number immediately. Programme
artwork replaces it only after the image loads successfully; unavailable images
return 404 and retain the fallback. A late image load cannot replace the artwork
in a newer programme overlay.

Watch in VLC (29 December 2026): Android gets an `intent://` link for
`org.videolan.vlc` that falls back to Google Play; iPhone and iPad get
`vlc-x-callback://x-callback-url/stream?url=`; a computer downloads a one-entry
`/media/watch.m3u?channel=|recording=` playlist. The page reads the device's media key
from `/api/session`. TVHClient and TVHPlayer cannot be told to open a particular
channel or recording (TVHClient's `tvhclient://` link only opens the app; TVHPlayer
takes no item on its command line and registers no link type), so they are offered
only as store links.

Remote buttons are queued in the controller; menu.html long-polls `GET /api/remote`
on 9993 and passes each press through the same key handler as the box's remote
(`onKey`). Queued presses wait for the previous request to return its updated
revision, including timeout/error recovery. Menus, guide, live TV channel keys,
Record, Info, Power and frozen-live resume use that handler. While a recording
plays without the menu overlay the native player owns pause/seek; the web remote
cannot drive those yet (it can stop
playback). Play on TV uses `Controller.web_watch` (channel change while watching
live, otherwise as if chosen in the menu); deleting a recording playing or queued
to play on the TV is refused.

Live TV transport buttons use a separate bounded, session-owned controller queue:
combined Play/Pause, Rewind, Fast Forward, 30-second skips, Go Live, Volume +/- and
Mute. The paired web page serializes HTTP sends without retrying toggles. The live
runner dispatches one command per loop using current decoder ownership, keeping
later input through startup, freeze and mapped-player handover. Direct-live forward
actions stay at live; backward navigation carries its target/speed into the buffer.
Mapped playback uses the native session key file. Play/Pause restores normal speed
after a scan. Go Live resumes direct-live decoding. Buffer boundaries and the safe
live reserve remain enforced by the existing mapper/player.

Volume commands use logical actions rather than learned IR words. Direct and frozen
live post /decode/volume/up, /down or /mute to the tuner manager; its decoder worker
applies and acknowledges each change. Unclaimed timed-out commands are cancelled;
an in-flight SDK call cannot acknowledge or be overwritten by a newer request.
Mapped playback applies volume through the session key file, including over menus.
Both paths retain the shared level/mute state, freeze/menu muting and HDMI
passthrough policy. Failed gain changes preserve the previous saved state.
Menu/Guide discard pending web navigation; channel changes, playback replacement,
standby and session cleanup discard pending session commands. Playback controls
are refused while a TV menu is open, with volume/mute still available when a native
decoder is active. External VLC streams retain their existing controls.
The web remote refreshes playback state, scan speed, volume/mute and notices every
two seconds. The native player must advertise `web-remote-v1` alongside the existing
mapped/menu features; older players are refused before a buffered handover.

Recording playback also receives a session-owned command/focus file. The runner
probes `live-menu-focus-v1 web-remote-v1`, passes the file paths only in that
recording player's launch environment, and retires them after the player stops,
including failed launches and growing-index failures. Ordered web commands wait
during startup; Stop, replacement and cleanup discard them. Completed and growing
local recordings use the native player's existing play/pause, speed ladder,
30-second skips (paused scrub followed by Play commits the target), volume and
mute. The web status reads that player's pause/rate/volume state. Go live is
refused and its button disabled for recordings. HTTP fallback without a local
index reports seeking unavailable; an old/vendor player continues to play with
its physical controls and reports web transport unavailable.

Security: a device pairs once with a six-digit code shown on the TV (two minutes,
five tries, not in standby). It then holds a 256-bit token in an HttpOnly,
SameSite=Strict cookie; `settings/web-devices.json` (0600) stores only SHA-256
digests. The Host header must be an IP address or the box's own name (DNS
rebinding). POSTs need `X-Phoenix: 1` and a matching Origin. VLC playlist, stream,
download and logo links accept a per-device HMAC media key (`?k=`) instead of the
cookie; forgetting the device on the Settings page revokes both. Streams pass through
Tvheadend with the menu's login and are subject to its stream limit.

## Web browsing, pictures and browser playback (1 January 2027 development)

Branch `web-browse`. The guide grid, channel list, search and On now share two
filters: programme type and favourite channels. `guide.programme_kind` sets each
event's type from the broadcast content genre (movie, news, sport, children),
otherwise series when an episode number, episode title or series link is present,
otherwise movie when 75 minutes or longer. Favourite channels are shared by every
paired device (`settings/web-favourites.json`) and are starred on On now or in a
programme's details; the TV menu is unchanged.

Recordings open grouped by show (one card per title, newest first inside), with
a Newest first view and the free disk space. Browser resume positions are kept in
`settings/web-positions.json` (not the first minute or last two minutes, at most
2000), shown as a bar and offered when Watch here opens a recording again.

Programme pictures are optional. With the household's own TMDB key (API key or
read access token, in `settings/web-artwork.json`, mode 0600) the box searches TMDB
by programme title (news and sport are skipped), caches answers for 60 days (misses
for 7) and pictures under `phoenix-pvr/cache/artwork`, and serves them itself, so
the page's `img-src 'self'` policy stands. The page credits TMDB as its terms ask.

Watch here plays in the page through `/media/web/...mp4`; see
`docs/BROWSER-VIDEO.md` for codecs, limits, the hardware encoder evidence and the
box checks. Settings > Watching in the browser chooses off, H.264 only (default)
or H.264 plus software conversion of SD MPEG-2. The page's content policy adds
`media-src 'self'`.

The TV guide borrows TMDB pictures from the web interface: `html_frontend.py` keeps the
running `WebServer` as `controller.web`, `/api/art?title=&kind=` returns its backdrop or
poster as `/art/img/<sha1>.<ext>`, and `guide.js` asks once the cursor rests for half a
second, only for programmes without a working guide still. Guide window events carry
the programme type as `category`; `kind` is reserved in `guide.js` for filler cells.

## Physical-box feedback after build59

The raw boot picture and the menu's backend-startup screen use a black background
with only "Phoenix is starting up, please wait". The splash remains RGB565 at
720x576, rendered in display aspect ratio by the existing artwork tool. Keep the
picture backup/custom-picture/update safeguards. The next release must rebuild
the optional system bundle with these pixels and retain the reviewed TVHeadend
APKs; copying the old system bundle would retain the previous splash.

Scan progress has one Stop scan action at the bottom; the duplicate choice row
is removed. Error and region selection lists retain their choices.

Skipping an upcoming series episode saves enabled=false on that DVR entry rather
than deleting it. TVHeadend's autorec duplicate check and rule rebuild preserve
that disabled spawn, preventing the rule from recreating it. Normal upcoming
lists omit disabled entries. The remaining series rule and recorded files stay
intact. Explicit Record on the same programme re-enables its entry. Single manual
bookings and stopping an active entry retain their cancellation path.

Recording selection refreshes its metadata before launch, including its active
state and filename. Finished files without an index and growing files use an
on-demand follow index. Playback waits for the indexer to consume the existing
file, determined by matching its input inode and /proc file position, rather than
accepting a nonempty NAV header. Startup remains cancellable and bounded; failure
returns a clear retry message instead of silently launching without trick modes.
Resume positions are saved/offered for growing recordings as well as completed
ones. Near-end positions on active recordings are retained and they are not marked
watched or given the completed-file exit flag.

Displayed recording length comes from video PTS at the recorded file's beginning
and end, with bounded reads, wrap handling and a file-identity/change cache. This
covers late starts and partial recordings without substituting scheduled EPG
length. Missing/unusable media reports unknown length. Growing durations refresh;
completed lengths and player seek limits use the measured duration.

The browser remote places Delete in its own row above the digits and Power as a
small icon button at the top right of the header. touch-action:manipulation and a
button double-click guard prevent repeated taps invoking double-tap zoom while
retaining pinch zoom. The default guide is an all-channel two-hour time grid,
sharing the TV guide's data/cache, with earlier/later/now and day navigation.
Selecting a cell opens programme details and recording actions. The channel/day
list and search remain available. Open stream links are removed from On now;
stream playback in mobile/desktop browsers is deferred, with existing media
endpoints and paired-device protections retained.

A separate report of build56 live freezing/pixelation that disappears on reverting
to build50 is still under investigation. This is not yet
attributed to RF reception or claimed fixed by the short-pause margin change.
The owner believes it occurred during ordinary live TV; affected channels and
region are unknown. Build50 source already uses the same default live-tuner route
and ten-second short-pause margin. A same-channel mode/log comparison is needed
to distinguish this report from the build58/59 three-second pause regression.
