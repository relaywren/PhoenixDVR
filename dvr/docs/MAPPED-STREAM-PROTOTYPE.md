# Capture-time mapping and live playback

Normal Live TV starts directly on the reserved tuner while a managed rolling TS
capture builds its keyframe map. Tuning does not wait for buffer prefill. Pause
holds the live picture; Play/navigation switch to the mapped player once its safe
plan is ready. The manager stops the live decoder but retains a separate display
allocation and acquired video window. The player binds its decoder to that window
without acquiring/freeing the owner's display. The manager releases it on normal
decode-off or session cleanup, after the frontend stops the buffered player.
Channel selection still interrupts playback immediately; cancellation of the
capture owner waits only for the borrowed player to stop, preserving that order.
Servers that refuse a shared-window binding use an owned display fallback; the
brief blank may remain on that fallback. The existing source, cancellation, disk budgets
and recording protection remain in use. This replaces the live NAV-index dependency. Recording playback
keeps its existing indexed path. The new integration and scan controls require
physical acceptance in the next test build.

Menu/Guide keep that player and its window. A session-owned atomic focus file
blocks native transport keys while the menu handles them, including a short drain
for the key that closes the menu. Opaque menus temporarily mute audio without
changing the user's saved volume, mute or pause state. The new source requires
`mapped-stream-v4`, `live-menu-focus-v1` and (for a held-window handoff)
`shared-live-window-v1` from the native feature probe.
Web-remote transport keys are dispatched by the TV page in order to a loopback
controller endpoint. Revision and playback/menu state checks bind each accepted
key to the active session. The native player consumes its bounded append-only
queue once, retries partial records and gives Stop priority. Menu commands keep
their browser route; they cannot leak into playback.

The runtime is maintained in
`source/boot/rootfs/usr/local/sbin/phoenix-stream-runtime.py` and installed with
the signed boot/core scripts. `source/frontend/stream_timeshift.py` is a source-kit
import shim. This layout is accepted by older core workers without widening their
frontend allowlist. `stream_player.py` remains an explicit standalone diagnostic.

```mermaid
flowchart LR
  Input[Selected TS file or local channel] --> Capture[Bounded private capture]
  Capture --> TS[Growing TS file]
  Capture --> Map[PTS and keyframe map]
  Map --> Plan[Clamped playback checkpoint]
  Plan --> Relay[Private loopback stream]
  TS --> Relay
  Relay --> Player[Existing native hardware player]
```

The writer publishes map points only after bytes are flushed to the readable
file. It parses PAT/PMT, PES presentation timestamps and MPEG-2 I-picture, AVC
IDR or AVC immediate recovery-point I-picture start codes. Recovery checkpoints
require a complete recovery-point SEI before the picture, recovery_frame_cnt=0,
ordinary slice groups and validated intra slice headers. Both exact-match flag
values are supported; some broadcasts clear it. Delayed recovery, predictive
slices, malformed metadata and missing configuration are refused. Codec
configuration must be nearby. Map points include the
configuration/PES file offset and keyframe PTS; a plan preserves the requested
target PTS separately. No NAV indexer is launched. The map is in memory, bounded
to 16,384 points and a four-MiB PES accumulator; it does not survive a restart.

PTS wraps are unwrapped onto a media timeline. Packet loss, explicit transport
discontinuity, timestamp jumps or a changed video PID invalidate old playback
generations. Repeated packets/PMT counters do not cause false resets. Plans never
use reclaimed configuration. The current limits are eight MiB of configuration
preroll and five seconds from a checkpoint to the target. Unsupported or missing
checkpoints are refused instead of choosing an arbitrary byte offset.

The relay is loopback-only, uses a random per-playback capability, accepts one
initial reader and bounded replacement readers, checks Host/Origin and rejects
arbitrary byte ranges. It streams cached
PAT/PMT followed by aligned bytes from the plan, waiting on a condition at the
growing edge. Backpressure from Pause has no write expiry. Shutdown interrupts
blocked readers/writes. Replaced files, obsolete sessions and reclaimed ranges
are rejected. Capability URLs and source credentials are not logged.

Live channel and followed-file plans reserve three seconds behind the newest
committed video PTS. Startup, explicit offsets, saved pause targets and every
navigation request use the same clamp. Insufficient live history is refused
until the reserve exists; it never falls back to the write edge. Ordinary finite
files retain their full playable end. `last_ms` is the safe playable end and
`edge_ms` is the raw committed video edge.

The native player advertises `mapped-stream-v4` through `--features`, before any
SDK allocation. The driver refuses a mismatched binary. The experimental path is
enabled only by `PLAYER_STREAMED_TIMESHIFT=1`; ordinary HTTP/file playback keeps
its existing controls. Streaming arms the existing 45-kHz target-picture gate
before feeding the playpump, holds audio until the target and optionally pauses
there. A missed target fails the prototype instead of accepting a different
picture. Status reports decoder-derived position. Left/Right request a fixed thirty-second step, preserving pause. Rewind/Forward cycle
2x, 5x, 10x, 20x, 50x and 80x continuous frame-preview scans. Navigation keeps the native
process, decoder leases, display/window and remote input open. A private
`?target=MS&from=MS` (with `&scan=1` for preview cadence) request validates the checkpoint before switching. The relay
returns an `X-Phoenix-Plan` header containing target milliseconds, anchor
milliseconds, anchor PTS, target PTS, first milliseconds, safe last milliseconds
and raw edge milliseconds.
The player validates these values and the replacement's media before changing
hardware. Boundary jumps under one second (100 ms for scans) return HTTP 204; unavailable or stale
checkpoints return 409. Both leave the existing reader and decoder alone.

Accepted jumps hold the last picture and mute audio while resetting only the
playpump and clock and restarting decode on the same acquired decoder. No display
or decoder resource is released. A fresh decoded-picture counter and bounded PTS
gate prevent the held picture from being mistaken for the target. Pause is
restored only after the target arrives. Rapid keys coalesce for 150 ms; Stop
cancels pending work. A replacement request has bounded socket waits. Physical
testing must establish whether this hardware retains the picture across reprime;
retaining the process alone does not prove a visually smooth result.

Live playback also watches a private atomic bounds file, published every 100 ms
under a temporary chroot directory. The native player validates session,
generation, timestamp freshness and the reserve. No HTTP polling blocks the
feed loop. If playback reaches two seconds from the committed edge, it holds the
shared A/V clock and stops feeding, preserving the picture. It resumes with three
seconds available, preserving a user pause. Play cannot bypass this hold. Stale
or invalid writer metadata also holds; failure to refill for ten seconds while
playing ends the private test. Finite files bypass this guard. Status exposes
`BUFFERING`, `EDGE`, `LAG`, audio gate mute and audio return code. Mapped audio
gain updates have bounded refresh/retries; PID/start/unmute errors are logged
and terminate the test instead of silently continuing without sound. The actual
cause of the earlier audible dropout remains for physical verification.

## Speeds and live indication

Scan scheduling uses signed wrap-aware elapsed intervals. A transport key can
reset its clock after the loop sampled time; the earlier sample must wait for a
fresh tick. Treating it as unsigned previously produced an interval near 2^32 ms,
immediately clamping FF/RW to opposite buffer boundaries. The loop now samples
time after polling keys, and the scheduler independently rejects stale samples.

FF/RW use a media-time scheduler and repeated frame-targeted seeks, keeping the
same native process, decoder leases and display. Preview cadence is bounded to
400 ms and decoder readiness; speed determines media-time movement, not an
unsupported fast-clock call. Audio stays muted through scanning. Play/OK returns
to normal speed, Down pauses, and direction changes restart at 2x. Reaching the
oldest point pauses there; catching the safe live boundary returns to normal
speed. This is continuous frame-preview scanning, not full-motion reverse video.
Actual smoothness and high-speed decoder cost need box testing.

The native LIVE flag identifies normal, unpaused playback at the safe live point.
It is suppressed during seek, scan, pause or automatic buffering. The UI shows
LIVE on catch-up and uses the buffer timeline for a genuine delay. The three-second
reserve remains: LIVE does not mean reading at the writer's latest byte. Menu or
Guide can still return the screen to the direct live tuner.

Rolling storage pruning removes checkpoints before reclaimed bytes. Reads and
punching are synchronized, and an overtaken paused reader reopens at the oldest
remaining checkpoint without reading punched holes. Metadata identity changes
fail safely rather than mixing channel sessions.

## Host checks

From `source/frontend`:

```sh
python3 -B -W error::ResourceWarning -m unittest test_stream_timeshift -q
```

Tests use synthetic transport packets and actual loopback sockets. They cover
MPEG-2/AVC, IDR-free immediate recovery sequences, delayed/malformed recovery
refusal, fragmented input/start codes, CRC/PTS validation, bounded memory,
configuration readiness, complete-PES publication, PTS wrap, discontinuity,
PID changes, retention, capability checks, growing reads, paused backpressure,
capture cancellation, overlapping replacement streams, boundary no-ops, refused
gap/stale seeks and the no-hardware standalone command. Native host tests use real
loopback responses for accepted/refused navigation, retained decoder/display
resources, fresh-picture gating, paused seeks, bursts, PTS wrap and Stop priority.
Live-edge tests cover startup and repeated forward clamping, short-buffer
refusal, saved targets, atomic metadata, refill hysteresis, stale identity,
clock/source failure, user-pause preservation and audio error handling.
Run the complete Linux Python suite
and a fresh seven-output native build with vendor/ABI/source-lock checks after
native changes. The source exporter includes this document and the prototype.

An explicitly selected local TS file can be mapped on a PC without the SDK or
display access. The cache parent's parent directory must already exist:

```sh
python3 -B source/frontend/stream_player.py --input /tmp/example.ts \
  --cache-parent /tmp/phoenix-map-cache --map-only --max-mib 512
```

The driver creates/removes only its private session cache. It stops at the byte
budget and retains the existing disk-space reserve policy. Cancellation wakes
owned local HTTP reads and waits for the writer; a writer that cannot stop causes
its cache to be retained. The standalone diagnostic has no rolling disk reclamation; normal Live TV uses
the managed rolling capture.

## Later box testing

Use the matching complete native bundle and stage the standalone source and its
`network_cache`, `network_player`, `htsp` and frontend dependencies in a private
test directory, including the canonical runtime or the complete source-kit
layout required by the import shim. Existing build62 lacks the native feature and cannot be used for
`--play`. Keep any earlier private prototype installation for diagnosis;
source and native feature versions must match.
Keep the normal foreground frontend stopped through its usual control process
for explicit standalone hardware tests. The prototype checks its PID markers;
it does not stop the backend, tuner manager or recordings.

With the standalone files available, initial commands are:

```sh
python3 -B stream_player.py --local-channel CHANNEL_UUID --map-only --prime-seconds 5
python3 -B stream_player.py --local-channel CHANNEL_UUID --play --wait-seconds 60 --pause-seconds 1
```

Check one-, three- and five-second delayed starts; physical Pause/Play; single and
repeated thirty-second steps; sound/picture sync; the growing edge; cancellation;
codec changes; and cache-limit refusal. Record plan/target/PTS errors and CPU use.
An on-screen timing result cannot be established by synthetic host tests.

## Remaining milestones

HEVC and split-table player probing are deliberately unsupported. The prototype
has no full-motion reverse or a new recording player. Navigation reprimes decode;
hardware scan cadence and integrated handover still require physical acceptance.
The standalone diagnostic cache remains bounded; normal Live TV uses the managed
rolling capture and its configured retention.
