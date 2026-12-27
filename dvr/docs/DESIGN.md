# Runtime design

## Channel and playback configuration

Settings separates Channel Configuration, Live TV and Remote Control. Channel
enable changes use TVHeadend UUID updates and invalidate cached guide state.
The administration list requests `channel/grid` with `all=1`, including disabled
channels on every page and after toggling. Viewing lists retain their normal
enabled-channel filtering.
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

When settings/volume-keys is absent, playback uses the previously discovered NEC
mapping fd02fb04,fc03fb04,f609fb04 (up, down, mute). A valid override remains supported;
an empty file explicitly disables the DVR volume keys. Malformed/unreadable files
disable the keys. Startup writes the validated mapping into chroot /tmp/volume-keys
for the tuner manager. This mapping is specific to the previously tested remote's
TV programming; other programmed remotes need their actual NEC codes.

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
  PLAYER_FINISH_AT_END=1 and exits once playback sits within 2 s of the index end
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
