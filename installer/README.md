# Phoenix Windows Device Setup

Build70 retains build69 playback and corrects the release tests and source-build
workflow. Tuner tests now consume active streams and check abandoned-reader cleanup
separately. Source builders can restore MythCenter artwork/fonts from the verified
companion installer with `tools/build-theme-packs.py`. Hygiene fixtures use synthetic
timestamps while keeping non-UTC binary rejection covered.

It retains fast direct-live tuning while the pause buffer builds in parallel,
and the FF/RW clock fix that prevents jumps straight to a buffer boundary.
First resume keeps the tuner's video window allocated while the buffered player
takes over; servers that refuse window sharing fall back to an owned display.
Picture retention needs box acceptance. Menu/Guide retain buffered playback with
separate menu key focus and temporary muting for opaque menus. The web remote
forwards buffered playback keys to the native player in order.

It includes programme-image fallback to channel artwork in the web guide and
enables Watch in VLC, playback app links and the channel playlist. Playback on
phones/computers needs testing with the relevant app installed.

It retains tuner Signal Strength and Quality percentages in TV diagnostics and
web Settings. The volume button tester now automatically unmutes after it stops,
preserving the volume level. It handles Save, Cancel and Retry without allowing
the test receiver to save a muted state afterward. Ordinary user Mute is preserved.

It retains playback mount cleanup and the remote volume configuration test
(Volume UP, Volume DOWN, then MUTE). The PC updater
uses the shutdown helper from the authenticated signed package, allowing older
cores with the shutdown bug to upgrade. An older TV-menu updater may need this
PC update once; subsequent TV-menu and PC updates use the corrected shutdown path.

It includes the TV menu themes and mapped live-pause buffer, the three-second
live-edge reserve, checked audio operations and a clear LIVE indicator. FF/RW cycle
2x/5x/10x/20x/50x/80x muted frame-preview scans; Play returns to normal speed.
These scans are not full-motion reverse video. Physical acceptance of the new
integration and scan controls is pending. Settings > Themes offers Molten, Sapphire,
High Contrast and MythCenter. Paired web Settings also manages themes and uploads.
All seven native ARM components are freshly rebuilt for build70. The UTC
Tvheadend r101 package and black text startup screen are retained from build69.

For an existing DVR, extract the complete ZIP, run `PhoenixSetup.exe` and choose
**Update my DVR** with the bundled build70 signed update. A fresh installation or
drive format is not required. Keep the normal boot USB connected through reboot.

Use this kit's updated setup USB and restart the setup environment to load it;
an already paused RAM process continues using its old code. Source builds import
the matching payload using the same reviewed hash as the compiled installer.

The verified Alpine base is unchanged: teletext captions are supported; DVB
bitmap captions need a separately updated base decoder. Existing DVRs can use
the signed update without a fresh installation.

## Current installation

One download contains new-device setup, signed updates, repair/recovery, Utilities
and Advanced view. Choose **Set up a new DVR** for the automatic direct-Ethernet
method. **Use Legacy Installer** on the preparation page switches to the preserved
remote-control method; no separate download is needed.

1. **Get ready**: grab a USB stick and an Ethernet cable, then press **I've got
   everything**. The USB stays in the DVR afterwards.
2. **USB stick**: select and prepare the stick on the PC. Erasing asks for
   confirmation. The existing preparation and Advanced controls remain available.
3. **Connect**: keep the DVR powered off and the USB out. Connect the DVR directly
   to the PC, as illustrated. Turn on the DVR, leave the USB out and wait a few
   seconds for the Ethernet connection. Select that PC Ethernet port and press
   **I'm Ready**.
   The PC starts the isolated automatic-network and setup services at this point.
4. **Install**: keep the DVR powered on. Setup shows connection/checking
   progress, then asks you to insert the prepared stick into the rear USB port.
   Original boot settings are backed up, both copies are verified, and the entire
   USB payload is checked before one reboot into the setup environment.
5. Choose storage and account details when prompted. Progress uses file counts.
   Storage needs a compatible XFS partition. Builds with the optional reviewed
   formatting tools can prepare an eligible replacement disk after confirmation.
   Leave the boot USB in the DVR. Power off, connect TV and aerial, then power on
   to scan channels. Removing the USB restores the original-software boot route.

The DVR and PC must be the only devices on the direct cable. Automatic setup
requires a wired Ethernet port and does not use a router or Npcap. The DVR should
use automatic network settings; a supported existing direct connection can also
be detected and verified. No certificate is installed on either device.
Keep the PC session logs and recovery keys if setup is interrupted. **Update my
DVR** and **Fix a problem** remain on the home page. Advanced view retains the
technical controls and logs. The hidden manual-address test screen remains
available with `--manual-network`; `--legacy` opens the full interface with the
remote-control method selected.

## PC with Wi-Fi only (experimental)

On **Get ready**, tick **My PC does not have ethernet** below **A network cable**.
You also need the TV and DVR remote. The Connect page then asks you to disconnect
the DVR's Ethernet cable, power it on, and enter the displayed wired/manual IPv4
settings in **Configure Network**. Disable any saved DVR Wi-Fi connection first.
If Configure Network is unavailable, temporarily unplug the router's internet/WAN
cable, leaving the router powered on and the PC connected to its Wi-Fi.

Save the settings and connect the DVR by Ethernet to that same router. Select the
PC's connected Wi-Fi adapter and press **I'm Ready**. Restart the DVR normally if
it does not connect. Leave its USB out until requested. Use the main LAN with
Wi-Fi client isolation disabled. Keep the PC on the same Wi-Fi throughout setup
and recovery; turn off PC internet connection sharing/network bridging.

Setup adds temporary private IPv4 addresses to the selected Wi-Fi adapter and
uses the PC as the DVR's gateway and DNS. It does not run DHCP on the household
network. The router's local bridge must carry both the private setup subnet and
the temporary installer's link-local subnet between Wi-Fi and wired ports.
Complete setup and recovery through a physical router still require acceptance
testing. If setup is abandoned, restore the DVR's original network settings.
Reconnect the router's WAN cable if it was unplugged.

## Preserved tools and remote-control method

A Windows application for preparing a Phoenix USB stick and installing Phoenix
on a supported DVR. Direct Ethernet access is the default connection method;
UART/BOLT is available under Advanced. The Utilities tab provides terminal
access and diagnostic boot without installing software.

## Build from source

See [BUILDING.md](BUILDING.md) for prerequisites, runtime input import, build,
test and packaging commands. Images and compiled runtime dependencies are
supplied in a separate installer archive. Editable runtime source is under
`runtime/`; imported dependencies are under `inputs/runtime`.

## Installation

Extract the whole Phoenix Setup ZIP into one folder and run `PhoenixSetup.exe`
from there. The helper scripts in `scripts\` (USB formatting and the DVR-side
update worker) must stay next to the EXE; the EXE checks their SHA-256 and
refuses a changed or missing copy.

Phoenix Setup opens on one question: **Set up a new DVR**, **Update my DVR** or
**Fix a problem**. Each path uses plain language and one main button per screen.
Switch on **Advanced view** (top right) to show the technical controls on every
screen: USB payload folder, UART/BOLT connection, discovery options, separate
root and Tvheadend passwords, band plan, SSH keys, publisher keys,
rollback, Utilities and the technical log.

Installation requires the firmware files Phoenix uses to be present, but accepts
different file versions from newer firmware automatically. There is no SHA mismatch
override to select. Installer/update integrity and copy readback remain checked.

The following sequence applies after selecting **Use Legacy Installer**.

1. **Get ready**: a USB stick up to the 64 GB class, a network cable, the remote.
2. **USB stick**: choose the stick and prepare it. Erasing asks for confirmation.
   The list refreshes when a stick is plugged in.
3. **Connect**: DVR off, HDMI to the TV (the aerial can wait), leave the Phoenix
   USB stick out, cable from the DVR straight to this PC, DVR on. A PC with only
   Wi-Fi can instead use the household router: plug the DVR into the router
   that the PC's Wi-Fi uses (not a guest network, and with Wi-Fi client
   isolation off), then choose the Wi-Fi connection on the Find DVR page.
4. **Find DVR**: press Up, Down, Left, Right, 6, 9, 1, 5, Red within 14 seconds.
   On compact remotes, cover the infrared transmitter for every 123 press.
   Factory-mode HDMI output may remain blank. Ethernet discovery requires Npcap;
   the page offers its download link when it is missing. The DVR restarts after
   the sequence; wait at least 2 minutes before searching. Over Wi-Fi the
   search sends probes more slowly and takes about 10 minutes. In Advanced
   view, **I know the DVR's setup address** skips the search: type the IPv4
   address shown on the DVR setup screen or found by an earlier search (Setup
   keeps the last one). Manual entry accepts addresses outside the factory scan
   range. After discovery
   and verification, insert the prepared USB into the rear port when prompted;
   keep the DVR powered on.
5. **Install**: storage must already have an XFS first partition compatible with
   Linux 4.1 (legacy XFS v4), on an internal SATA or external USB drive of at least
   250 GB with 512-byte logical sectors. Builds with formatting tools offer an
   explicit erase option for eligible drives. Read-only mounted partitions require
   separate approval to unmount first; a busy unmount stops formatting. Install Phoenix asks for a DVR name and
   one password (used for both root and Tvheadend unless "Use a different
   password for Tvheadend" is ticked; Advanced view always asks for both). The time zone comes from Windows. The DVR restarts during this
   step. If the prepared stick isn't found in the DVR's rear USB port, Setup
   pauses so it can be plugged in, then rescans and carries on (nothing has been
   written at that point).
   Storage/configuration errors return to Ready with temporary Alpine connected.
   **Connect a terminal** provides copyable SSH commands after paired key-only
   SSH starts, before storage review. HDMI shows keyboard detection; press F2,
   release, then F2 again to confirm the local root shell, or F3 for status.
6. **Done**: leave the USB stick in, power off, move the cable to the household
   router, plug in the TV and aerial, power on and finish channel setup on the TV
   with the remote.

The application saves per-device logs and maintenance keys in its local session
folder. Existing installations are not overwritten; the connection panel offers
SSH details when its temporary maintenance server is available.

## Reconnect to temporary Alpine

Choose **Fix a problem**, then **Setup stopped partway** to resume the newest saved session. In Advanced view the same page offers both actions below with a file picker. Reconnect automatically matches the saved Ethernet adapter ID and MAC; selecting it on Find DVR is unnecessary. The separate Restore SSH action uses that page's selected port. Keep the DVR powered on, its USB
inserted and the direct Ethernet cable connected. Do not repeat the remote sequence.

- **Reconnect to temporary Alpine** opens the original session's
  `ethernet-device/resume.json`, restores the PC address and resumes monitoring
  the same installation process. A pending configuration prompt is shown again.
  Ready-to-install repair checkpoints rescan storage and request fresh setup
  details. A DVR reboot loses RAM state and repeats validation. Completed or failed sessions report
  their saved status without starting a second installation.
- **Restore temporary Alpine SSH access** opens the original session's
  `recovery-connection.txt`, restores the PC address and verifies the SSH host
  fingerprint. This also supports older sessions that stopped at an existing
  installation and started the recovery SSH server.

Keep the original setup log folder: it contains the private reconnect token and
maintenance key. Those files must not be published. The reconnectable bridge
requires newly prepared USB media. Older environments whose bridge has stopped
and which have no running SSH service require the existing recovery methods.
Reconnect does not restart a failed installer or make a power interruption safe.

## Repair and retry

After Alpine starts, setup pauses with a repair dialog for missing USB media,
USB verification problems, HDD availability or mount errors, insufficient free
space, Ethernet/DHCP problems and busy disk/USB mounts. Correct the issue and
press **Retry** to repeat that check. Rejected configuration can be entered again.

Existing installation folders remain protected. A paused check offers maintenance
SSH details when available; resolve the folders yourself, return the HDD mount to
read-only and Retry. No existing files are removed automatically.

Retries after HDD commit finish the verified USB boot files, receipts and clean
unmounts. They never rerun installation cutover. Unsupported hardware, changed
disk identity and firmware integrity failures remain blocked. Ethernet reconnect
preserves pending repair prompts. Use the complete current USB payload.

UART boot uses an explicit transport flag, so stale Ethernet setup metadata on
the USB cannot select Ethernet mode.

## Terminal utilities

- Capture BOLT captures the bootloader, then releases the serial port for a
  terminal application.
- Boot diagnostic Linux starts the USB environment in RAM without installing
  software or mounting internal disks. UART uses 115200 8N1 without flow control.
- Factory terminal discovers the direct-link address and hands off Telnet
  access. Keep the application open to retain the temporary PC address.
- Exit factory mode resets RUNLEVEL to 1, verifies both environment copies and
  preserves STARTUP. Reboot is optional.

## Compatibility and recovery

Supported firmware selectors are KERNEL and ROOTFS slots 0 or 1. Installation
preserves those selectors and checks the signed kernel, version `4.1.20-1.9`,
ARMv7 architecture, memory layout and Nexus module compatibility. The selected
stock root is resolved through verified GPT data and mounted read-only.

The HDD must use the supported non-removable SATA/XFS layout with sufficient
free space. Normal upgrades preserve the HDD. Preferences and recordings remain on
the HDD independently of core software upgrades.

The USB stick is required for Phoenix boot. Removing it provides stock fallback
only when the original firmware selection is usable and RUNLEVEL is normal.
Ethernet discovery and terminal utilities are recovery aids, not a guaranteed
replacement for UART recovery. Use UART/BOLT for installation until Ethernet
recovery is validated for the target device. Slot-1 installation, the integrated
Ethernet installation flow and the latest terminal handoffs require further
hardware validation. Offline tests do not establish device compatibility.

See [docs/DESIGN.md](docs/DESIGN.md) for boot and storage constraints.

The build70 distribution uses `phoenix-update-2026-12-30-build70.tar.gz`
with matching signed metadata, runtime version and release filename. The earlier
renamed-only archive is superseded for TV-menu updates.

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
