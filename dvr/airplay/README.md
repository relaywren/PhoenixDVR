# AirPlay screen mirroring

Lets an iPhone, iPad or Mac mirror its screen and sound to the DVR with Control Centre >
Screen Mirroring. Switch it on in **Settings > AirPlay** on the TV or in the web interface's
Settings page (both use the same store). Phones list the box under the name chosen during
initial setup (its hostname). Box-tested with an iPhone (31 Dec 2026 to 1 Jan 2027, test
updates airplay-test1 to test4): picture, rotation, landscape video, lip sync, delay, Back
key, live TV returning, Wi-Fi, PCM and Dolby sound, a recording playing, reboot with AirPlay
on, the code on the TV including a wrong code first, and forgetting paired phones.

## In the normal build

* `airplay/build.sh` builds both programs, ARM-verifies phoenix-mirror with
  `tools/verify-arm.py --files phoenix-mirror` and records `airplay-source-lock.json`
  (`tools/record-airplay-build.py`: every source input and both outputs).
* `tools/package-system.py --airplay DIR` puts `phoenix-airplay`, `phoenix-mirror` and
  `phoenix-airplay-source.tar.gz` (the daemon's complete corresponding source, `dvr/airplay`
  plus the shared headers and LICENSE) into the optional system bundle, after checking the
  lock against the current source. Preparation accepts the three together or not at all.
  Updates carry them as flat `rootfs/usr/local/sbin/` targets that earlier updaters already
  accept (the two programs with mode 0755); no new update path is needed.
* The HTML menu (`html_frontend.py`, class `AirPlay`) starts them at boot when AirPlay is
  on, restarts them after a crash (at most every 10 s) or a change of setting or box name,
  and stops them before the menu exits (update, restart, power off). `html-control.sh stop`
  also ends any that are left. phoenix-mirror is copied to `/opt/airplay/` in the chroot,
  which cannot see `/usr/local`. Its key and paired phones are kept in
  `/mnt/recording-disk/phoenix-pvr/settings/airplay/`. On a box that ran the first test kit,
  its key and paired phones in `/data/phoenix-airplay/` are copied there once, so phones
  stay paired; that folder can then be deleted.
* Settings (viewing.json): `airplay_enabled` (off by default), `airplay_pin` (a code shown
  on the TV for a new phone), `airplay_picture` (`low` 40 / `balanced` 80 / `smooth` 200 ms
  buffer) and `airplay_audio_delay_ms` (−500..500, steps of 20 on the TV). Logs:
  `/var/log/phoenix-airplay.log` and `/var/log/phoenix-mirror.log` (and `.previous.log`).
* Phones that typed a code are kept in `settings/airplay/clients`, one line per phone (key,
  name and model, tab-separated; earlier lines hold the key alone). Settings > AirPlay >
  Forget paired phones (TV, with a confirmation; web, which also lists them by name) empties
  the list; the daemon reads it at every
  connection, so nothing restarts and each phone is asked for a new code next time. iOS has
  no way to forget a receiver from the phone's side.
* When a phone starts mirroring, the menu closes to Home and hides, so the phone's picture
  is visible and live TV (if it was playing) is shown without the menu when mirroring ends.
* The code on the TV (when "Ask for a code" is on) is one code per pairing, valid across the
  phone's retries and connections until the phone is let in, 90 s pass or three wrong codes
  are typed; the menu shows it over anything on screen, and on the AirPlay settings pages.

## How it fits together

```
iPhone ──AirPlay (mDNS, RTSP, FairPlay, RTP)──► phoenix-airplay ──Unix socket──► phoenix-mirror ──► NEXUS
                                                (GPL-3, static musl)            (NxClient, vendor glibc, in the chroot)
```

* **phoenix-airplay** (`daemon/`) is our own `main` around UxPlay's `lib/` (vendored, see
  `daemon/uxplay-lib/UPSTREAM.txt`). It advertises itself with UxPlay's built-in mDNS
  responder (no Avahi), handles pairing, decryption and the optional PIN, and writes H.264
  access units (Annex-B, SPS/PPS before each IDR) and audio to the socket. Screen-mirroring
  sound (AAC-ELD) and ALAC are decoded with FFmpeg, resampled to 48 kHz and re-encoded as
  AC-3 192 kbit/s, so the box's hardware audio decoder plays it on HDMI PCM and Dolby
  passthrough alike (`audio=raw` sends the original frames instead). H.265 is refused, so
  senders fall back to H.264. It is a static binary that links no NEXUS, NxClient or vendor
  library (build.sh checks).
* **phoenix-mirror** (`mirror/`) is a separate NxClient program, built like phoenix-player
  against the vendor runtime. It needs no GPL code. When the first picture or sound arrives it
  stops phoenix-player / play, asks the tuner manager to release live decoding
  (`GET 127.0.0.1:9990/decode/off`), joins NxClient, and feeds a TS stream it builds itself
  (PID 0x100 H.264, 0x101 AC-3) through a playpump. The video window uses box content mode,
  so portrait phones are pillar-boxed.
* **Sync and delay**: every message carries the time the phone wants it shown (UxPlay's
  `ntp_time_local`, moved by the daemon onto `CLOCK_MONOTONIC`). Both streams get PTS from
  that one timeline, and phoenix-mirror runs both decoders on an STC in host mode that it
  sets to the PTS due `latency` ago, checked every second. The latency is automatic: the phone
  stamps its frames about 0.1 s after they arrive, so phoenix-mirror keeps the latest-arriving
  frame or sound packet of the last 4 s `buffer_ms` (80) ahead of the STC, instead of a fixed
  150 ms after the stamp (0.2–0.25 s less delay; second box test, 31 Dec 2026). It raises the
  latency at once when packets come later, and lowers it after 4 s. The video decoder
  runs in zero-delay output mode: the phone's H.264 has no B-frames but does not say so, and
  by default the decoder waited to fill its whole picture buffer, which made the picture about
  a second later than the sound in the first box test (31 Dec 2026, TSM off). When the sender disconnects, stops sending for `MIRROR_IDLE_MS`
  (5000), or the viewer presses Back or Stop, it releases everything and calls `/decode/on`,
  so live TV comes back. A recording that was playing is stopped, not resumed.
* Volume follows the TV menu's own volume (`/tmp/player-volume`, the same decibel table as
  phoenix-player, set on the decoder's mixing matrix) times the phone's volume slider (0 to
  -30 dB, or mute). The remote's volume keys work while mirroring. It never touches the
  NxClient server-wide gain.
* **Menu**: `html_frontend.py` reads `/tmp/phoenix-mirror.json` (written each second by
  phoenix-mirror) and `/tmp/phoenix-airplay.json` (daemon status). While mirroring, the page
  turns transparent, shows "Mirroring from <device>" for six seconds, and ignores keys;
  when a PIN is needed it shows a large "AirPlay code" box. Without this change the opaque
  menu covers the phone's picture.

I chose a separate process instead of a mirror mode in phoenix-player: the player's
HTTP/timeshift code stays untouched, the mirror can be started and stopped on its own, and
a crash in one cannot take down the other.

## Configuration

The menu writes `/run/phoenix-airplay.conf` (the daemon's default) from the settings above,
`key=value` lines; the rest keep their defaults. For development the daemon also runs by hand
with `-c FILE`:

| key | default | meaning |
| --- | --- | --- |
| `name` | `Phoenix DVR` | name shown on the phone |
| `pin` | empty (none) | `on` = a random 4-digit code per pairing, shown on the TV; or a fixed 4 digits |
| `audio` | `ac3` | `ac3` (transcode) or `raw` |
| `socket` | `/tmp/phoenix-airplay.sock` | the menu sets the path inside the chroot's `/tmp` |
| `status` | `/tmp/phoenix-airplay.json` | the menu sets the path inside the chroot's `/tmp` |
| `keyfile` | `/mnt/recording-disk/phoenix-pvr/settings/airplay/airplay.pem` | device identity; keep it so paired phones stay paired |
| `clients` | `/mnt/recording-disk/phoenix-pvr/settings/airplay/clients` | phones that typed a code |
| `interface` / `mac` | first of eth0, wlan0 | address used for the AirPlay device id |
| `width` `height` `fps` `refresh` | 1920 1080 30 60 | what the phone is told the screen can show |
| `log` | | `debug` for UxPlay's debug log |
| `audio_delay_ms` | 0 | sound later (+) or earlier (−) than the picture, −2000..2000 |
| `buffer_ms` | 80 | phoenix-mirror, from Settings > AirPlay > Picture (40 / 80 / 200): automatic latency: how far ahead of being shown the latest packet arrives; more = smoother on poor Wi-Fi |
| `latency_ms` | auto | a number fixes the delay at that many ms after the phone's stamp instead (0.2's fixed 150) |
| `tsm` | 1 | 0 = show everything on arrival, no sync (the first test build's behaviour) |
| `sync_channel` | | 0 = turn off NEXUS SyncChannel (audio/video output path matching), to measure it |

`buffer_ms`, `latency_ms`, `tsm` and `sync_channel` are phoenix-mirror's, passed in its
environment (`MIRROR_BUFFER_MS`, `MIRROR_LATENCY_MS`, `MIRROR_TSM`, `MIRROR_SYNC_CHANNEL`; also
`MIRROR_STC=auto`, `MIRROR_ZERO_DELAY=0` for tests); the menu sets the first three.

Where the delay behind the phone comes from (second box test: lip sync right, "a second or
so" behind): the phone's capture, encode and Wi-Fi (not in any log; UxPlay setups usually see
0.1–0.2 s); the wait between arrival and showing, which 0.2 made about 0.25 s (frames came
0.1 s before their stamp, plus the fixed 150 ms; 5–12 pictures queued in the decoder) and 0.3
makes about `buffer_ms`; decode and display, a few frames; and the TV. A TV outside game mode
adds 0.1 s or more; on an LG, Game Optimiser or the "Game" picture mode turns that off. To
measure it, mirror a stopwatch with hundredths and photograph the phone and the TV together.

Logs for sync: the daemon writes `AIRPLAY_TIMING` every 5 s (how many ms before its due time
each stream arrives, min/avg/max; negative = late; with `AUDIO_SHIFTS` (small clock
corrections), `AUDIO_GAPS` (pauses the phone left silent; the sound timeline moves on without
dropping the last partial frame), `AUDIO_RESTARTS` (jumps backwards) and `BAD_TIMES`, packets
stamped more than 3 s off and dropped); phoenix-mirror writes `MIRROR_SYNC` every 5 s (STC and wanted STC, each
decoder's PTS and PTS−STC in ms, queue/FIFO depths, pictures shown, `VDROP` decode/display drops
— display drops are pictures skipped because they came late or faster than the TV's refresh —
its own arrival min/avg/max, and `LATENCY_MS`), and `MIRROR_LATENCY` when the automatic latency
moves. It moves seldom: up only when packets came within half of `buffer_ms` of being late in
two of the last three seconds (20 ms headroom), down only when the last 10 s all had 50 ms or
more to spare and nothing changed for 20 s.

Daemon options: `-c FILE`, `-n NAME`, `-d` (debug), `--version`.

## Socket protocol

Defined in `protocol/phoenix-airplay-proto.h` (MIT, so both sides can use it). Stream Unix
socket; the daemon listens and keeps one receiver (a newer one replaces it). Every message is
a 16-byte big-endian header — `u8 type, u8 flags, u16 0, u32 length, u64 time_us` — then
`length` bytes (at most 4 MiB). `time_us` is media time on one clock for audio and video.

| type | dir | payload |
| --- | --- | --- |
| 0x01 HELLO | d→r | `phoenix-airplay 1` |
| 0x02 SESSION_START | d→r | device name `\n` model |
| 0x03 SESSION_END | d→r | — |
| 0x04 VIDEO_FORMAT | d→r | u8 codec (1 H.264), u8 0, u16 src w, src h, x, y, w, h |
| 0x05 VIDEO_AU | d→r | one Annex-B access unit; flags bit 0 = IDR |
| 0x06 VIDEO_STOP | d→r | — |
| 0x07 AUDIO_FORMAT | d→r | u8 codec (1 AC-3, 2 ALAC, 4 AAC-LC, 8 AAC-ELD), u8 channels, u16 0, u32 rate |
| 0x08 AUDIO_FRAME | d→r | one frame in that codec |
| 0x09 VOLUME | d→r | i32 milli-dB, -30000..0, -144000 = mute |
| 0x0a FLUSH | d→r | u8 1 video, 2 audio, 3 both |
| 0x0b PIN | d→r | 4 digits, or empty to clear |
| 0x81 STOP | r→d | — (disconnect the sender) |

A receiver that connects mid-session gets SESSION_START, VOLUME, PIN, both formats and the
last IDR picture straight away.

## Building (Debian on WSL1, from this PC)

WSL cannot follow the repository's network-share symlink; use a local worktree or copy `dvr/` in.

```sh
sh dvr/airplay/build-deps.sh                       # once: musl 1.2.5, OpenSSL 3.5.4 (libcrypto),
                                                   # libplist 2.6.0, FFmpeg 7.1.1 (aac/alac decoders,
                                                   # ac3 encoder, swresample) -> /root/airplay-deps
DEPS=/root/airplay-deps VENDOR_RUNTIME=/root/phoenix/inputs/vendor-runtime \
  OUT_DIR=/root/airplay-out sh dvr/airplay/build.sh
```

build-deps.sh checks the SHA-256 of every download. build.sh builds the daemon static
(`-mfpu=neon`, Cortex-A15), checks it is static with no NEXUS symbols, runs the mirror's host
test (TS packer, PTS, gain table), builds phoenix-mirror with the same start-up code and
glibc 2.18 symbol checks as phoenix-player, and writes `SHA256SUMS`.

`daemon/host-build.sh OUT` builds the daemon for the PC against system libraries
(`apt install libssl-dev libplist-dev libavcodec-dev libswresample-dev pkg-config`) for a
smoke test; qemu-arm does not run on WSL1. `python3 airplay/daemon/host-pin-test.py
/tmp/phoenix-airplay-host` checks that a pairing code survives the phone closing the
connection that asked for it (iOS does, while its owner types the code): the code stays in
the status file, and on the TV, until the phone is let in, 90 s pass or three wrong codes are
typed. The same code stays valid across the phone's retries (UxPlay forgets its random code at
the first attempt; after one wrong code iOS retries at once, so the code on the TV was refused);
the test pairs with a real SRP client: wrong code, then the right one on a new connection. Frontend tests:
`python3 -m unittest test_airplay_mirror` in `dvr/source/frontend`.

## Licences

* **phoenix-airplay is GPL-3.0-or-later** because UxPlay's `lib/playfair` is GPL-3.0. Any
  release that ships the binary must ship (or offer) its complete source: `dvr/airplay/`
  (daemon, vendored lib, protocol header, build scripts) plus the exact dependency versions
  pinned in build-deps.sh (see `THIRD-PARTY.md`). It must stay a separate program that talks over the socket; it
  must never link NEXUS, NxClient or vendor libraries.
* Statically linked into the daemon: UxPlay/RPiPlay lib (LGPL-2.1+ and GPL-3.0 parts),
  mdnsd (LGPL-2.1+), llhttp (MIT), FFmpeg 7.1.1 (LGPL-2.1+, built without GPL parts),
  OpenSSL 3.5.4 (Apache-2.0), libplist 2.6.0 (LGPL-2.1+), musl 1.2.5 (MIT). Their notices
  go with the binary in `THIRD-PARTY.md`, inside `phoenix-airplay-source.tar.gz`.
* phoenix-mirror, the protocol header and the frontend changes contain no GPL code.
* The system bundle and therefore every install and update carries
  `phoenix-airplay-source.tar.gz` beside the binary; the DVR source ZIP also contains
  `dvr/airplay`. The dependency sources are fetched by build-deps.sh from the upstream URLs
  in `THIRD-PARTY.md`, checked against the SHA-256 recorded there. A release also copies
  those four archives into its release folder, next to the source package.
* AirPlay is Apple's trademark; the device should not be marketed as "AirPlay certified".

## On-box test checklist

With a test or release update installed and Settings > AirPlay switched on:

1. The status says Ready with the setup name; the name appears in Screen Mirroring.
2. Mirror over Ethernet and over Wi-Fi: picture and sound in sync, live TV stops; the
   menu closes if it was open; rotate the phone (portrait pillar-boxed, landscape full).
3. Phone volume slider and the remote's Vol+/-/Mute work; HDMI audio on PCM and on Dolby.
4. Stop on the phone, or press Back on the remote: live TV comes back with sound.
5. With "Ask for a code" on and phones forgotten: the code shows on the TV (with and without
   the menu); one wrong code, then the right one, lets the phone in; it is not asked again.
6. During a recording playback: mirroring takes over; afterwards live TV returns.
7. Reboot with AirPlay on: Ready again without opening the menu.
8. `/var/log/phoenix-airplay.log` and `/var/log/phoenix-mirror.log` show no
   `MIRROR_BACKLOG_DROP` storms or protocol errors.
