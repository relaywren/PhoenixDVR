# Current clean installer companion

Build70 restores direct-live tuning and fixes stale scan-clock samples that could
underflow and clamp FF/RW to opposite buffer boundaries. First resume releases
the tuner decoder while retaining a separately owned display/window lease. The
buffered player binds to that window; if the server refuses, it uses an owned
display fallback. Picture retention needs box acceptance. Menu/Guide retain
buffered playback with session-owned native input focus;
opaque menus temporarily mute without changing saved user volume or pause state.
Web-remote transport keys are forwarded in order through a bounded per-session
queue; menu keys retain their browser route and late playback input is ignored.
The web guide keeps channel artwork until programme images load. Remote playback
links and app options are enabled; box and phone/computer acceptance are pending.

It retains tuner strength/quality reporting and clears the Mute state left by
remote button setup after the test receiver has exited, retaining its volume.
It preserves ordinary user-muted playback. The tuner manager reads optional
vendor signal functions on its own worker threads and publishes percentages.

It retains bind detection, drains stale playback mounts after services stop
and learns Mute alongside Volume Up/Down. The updater re-verifies the package
before running its authenticated shutdown helper from private RAM; old cores
can therefore be upgraded by this PC client without changing their installed
shutdown script first. Older TV-menu workers need a PC upgrade once if affected.

It retains TV menu themes with the mapped rolling live buffer, safe-edge
reserve, continuous frame-preview scan controls and LIVE indicator. Theme and
playback runtimes use existing core targets accepted by older updaters. The
system bundle retains the built-in MythCenter artwork/font pack from build69;
the complete native bundle is freshly rebuilt for build70 with verified source
locks, vendor inputs, ABI and ELF checks. The UTC
backend and black startup text are unchanged. Hardware acceptance is pending;
no published release is implied.
The payload importer reads its reviewed hash from `src/LearningRelease.cs`, the
same pin used by the Windows client, and continues to verify every member before
creating output. Missing, malformed or duplicate pin declarations are rejected.

# Boot and storage design

## Reinstall cleanup and mount transition

Confirmed reinstall cleanup unmounts the XFS `ro,norecovery` inspection mount
and opens a fresh `rw,noatime` mount after checking the selected drive again.
It verifies the mounted source/type/mode, checks nested mounts and confirmation
scope after log recovery, and restores `ro,norecovery` even when deletion fails.
It never tries a read-write remount of the inspection filesystem. If recovery
reveals additional Phoenix folders, their removal requires fresh confirmation.
Mount command failures retain stderr in the repair message. Updating the Windows
EXE alone does not replace code already loaded in a paused RAM installer; refresh
the USB payload and boot the setup environment again.

## Installer layout

The owner deferred magnification and requested the previous formatting. The
build51-classic1 client restores the earlier main/learning window sizes, header
placement, fixed content widths and default Windows display-scaling behavior.
Magnified view, font-scaling helpers and the custom update-page width adapter
are removed. Existing page scrolling remains as before. Functional installer
changes remain; the signed DVR update is retained byte-for-byte and does not
need reinstalling for this client-only revision.

## Unified installer entry and automatic setup

MainForm is the single normal entry point, retaining updater, repair and advanced
tools. New-device setup uses its illustrated readiness, existing USB preparation
and connection pages. The remote requirement is hidden in the automatic path;
the DVR is turned on at the last Connect step before services start. The shared adapter selector moves to Connect; I'm Ready validates
a wired selection and starts the existing learning engine embedded in the wizard.
No network service starts merely by opening a page. The legacy button preserves
the remote sequence and discovery path without requiring another package.

The embedded engine retains DHCP interface/MAC checks, current-session browser
reports, root/board/CID/environment checks, boot backup/readback, USB integrity,
one reboot and the established storage/account prompts. A deliberate USB insertion
confirmation precedes boot preparation. Only milestone messages and file counts
are shown; detailed messages remain in the session log. Parent navigation is
locked while the engine owns resources. Stop cancels work, waits for it to finish,
then releases services, firewall rules and PC address before allowing another run.
Closing during work requests that cleanup; close again once it has stopped.
SetupArt displays embedded PNG illustrations from SetupArtData. The direct-cable image remains ConnectionDiagram.

## Learning connection handoff

### Wi-Fi-only PC through a household router

The Get ready checkbox **My PC does not have ethernet** selects a manual-network
variant of the embedded engine. Connect steps 3–5 ask for the DVR cable to be
disconnected, normal power-on and wired/manual configuration using the same
NetworkSettings formatter as the earlier static-IP screen. TV/remote are required.
Step 6 reconnects the DVR to the router shared by the PC's connected Wi-Fi.
Saved DVR Wi-Fi must be disabled; temporarily disconnecting WAN while keeping
the router running is the fallback when Configure Network is unavailable.

The displayed address plan is kept through BeginEmbedded. It uses an unused
private subnet and adds a temporary PC alias on Wi-Fi, preserving the PC's normal
addresses. Both DVR gateway and DNS point at that alias. PC internet sharing or
network bridging must be off. DHCP construction is explicitly refused for Wi-Fi;
the one-client DHCP implementation and broadcast rules remain direct-cable only.
Firewall/listener peer restrictions remain in effect. Router-mode probing also
requires a current-session bootstrap attempted report before stock verification.

The existing token/CID-paired 169.254 /30 RAM handoff and saved adapter ID/MAC
reconnect checks remain unchanged. EthernetAdapter and TemporaryIPv4 already
support wireless interfaces for the legacy router path. This requires the access
point to bridge private-subnet and link-local traffic between its wired and Wi-Fi
clients; guest/client isolation is unsuitable. No household DHCP or router setting
is changed by Setup. Closing removes owned aliases and rules. Stock manual network
settings remain on an abandoned installation and need restoring by the user.
Acceptance still requires Configure Network/save with the cable unplugged, real
Wi-Fi alias activation, cold stock connection, RAM reboot, interrupted-install
reconnect and completion through a physical router. Host/UI checks do not establish
that hardware acceptance. That historical variant retained its build50 payload;
the current companion is identified by `src/LearningRelease.cs`.

The current default test flow adds a one-client DHCP service on UDP 67. It offers
the selected plan's DVR address with the PC as router and DNS. The original manual
address screen is retained behind `--manual-network`; learning4 artifacts remain
available. The DVR must be in Automatic/DHCP mode, with a normal restart if needed.

The receive socket binds ANY because initial DHCP is broadcast. Windows packet
information supplies the incoming interface index, which is checked before any
MAC is recorded or any reply generated. Outgoing IPv4 traffic is pinned using
IP_UNICAST_IF (network-byte-order interface index). Replies use broadcast UDP 68
so an unconfigured client can receive them. Only Ethernet, no-relay, client-port-68
messages on the selected interface are accepted. The PC's own MAC is ignored.
One candidate MAC is pinned for the lifetime of the service; offers alone do not
activate a lease. ACK, renewal, cached-address NAK, release and decline are handled.
A decline blocks reuse until a deliberate service restart. DHCP fields and option
lengths are bounded and checked; unsupported option-overload packets are ignored.

The extra firewall rule permits this executable's LAN DHCP requests from UDP 68
to UDP 67, including 0.0.0.0/broadcast; software arrival-interface filtering provides
the port selection. Existing DNS/web firewall rules remain address/peer scoped.
Startup failure cleans up owned resources. Socket failure or lease loss prevents
boot preparation. Stop/close disposes DHCP before deleting its rules and PC alias.

A current-session token-authenticated bootstrap `attempted` report gates stock
shell probing. If no fresh DHCP ACK was seen but the DVR already reaches the PC
using the selected plan's address, resolve its MAC using SendARP with the selected
PC source address, verify adapter identity, and pin the same candidate MAC. This
marks an observed existing connection, not a synthetic lease. An existing DHCP
candidate cannot be replaced; wrong/own/multicast MACs and declared address
conflicts are refused. Release/Decline/NAK revoke this observed state. The UI reports
existing settings rather than waiting for a new lease; verified step 3 status is
not overwritten by DHCP's earlier waiting message. Socket faults still block boot
preparation. A few ignored DHCP datagrams log interface/port/size metadata for
diagnostics without retaining packet bodies.
Those are discovery signals; the existing root, board, firmware, CID, slot and
full environment checks still precede boot writes. No transparent interception,
DHCP client OS reconfiguration, router, ICS, or third-party packet driver is added.
The RAM setup bridge and pinned USB payload are unchanged.

Protocol references: [DHCP](https://www.rfc-editor.org/rfc/rfc2131),
[DHCP options](https://www.rfc-editor.org/rfc/rfc2132), and
[Windows IP socket options](https://learn.microsoft.com/en-us/windows/win32/winsock/ipproto-ip-socket-options).

The default Windows flow replaces factory discovery with isolated direct-cable
stock access. A temporary PC alias and scoped firewall rules serve catch-all DNS,
HTTP and HTTPS. DNS names, TLS SNI and Host supply the certificate names and SUI
origin. The direct browser command starts the stock Telnet shell on 2323; no USB
event is required to connect. Factory/UART paths remain in the full interface and legacy method.

Inspection checks UID 0, stock runlevel 1, board, kernel/architecture, memory,
the eMMC CID and agreement of both checksum-validated environment copies. The
running slots must match the saved selection. The original environment bytes
are saved before writes. A private resume token, paired PC adapter identity and
RAM-network addresses are saved durably before STARTUP is selected. RUNLEVEL,
KERNEL, ROOTFS and every unrelated environment field remain unchanged. Both full
environment maps are compared after the write; utility success text is insufficient.

Step 3 asks for the prepared stick before boot preparation; Continue runs the remaining handoff automatically. After boot-setting readback, Verifiers are
copied to RAM and checked in bounded octal chunks before execution. The checksum
list is pinned to the PC payload, every listed USB member is verified, and the
network pairing metadata is written and read back privately. A final environment
check precedes the one reboot request. No eMMC partition is formatted or used to
stage payloads. The authenticated RAM bridge, retry, storage and configuration
code is unchanged. The reviewed companion payload is pinned by SHA-256; its setup-display scripts
include the terminal fixes and tested build55 DVR application code.

Cancellation before reboot leaves stock running with the reviewed USB route
selected. Cancellation after reboot stops PC monitoring and preserves the saved
Alpine session; it must not launch a second worker. Reconnect resolves the saved
adapter ID/MAC and uses the existing token, device/slot and SSH checks.

Firmware dependency selection uses required files from approved read-only source
trees, not fingerprints of the development box. Newer Chrome/native library/module
versions are accepted automatically; missing dependencies still stop installation.
The newest supported ARM Chrome must have its required companion resources and
remote maps. Fonts retain format checks. Actual selected file hashes are captured
for copy readback only; installer payload hashes and signed updates remain enforced.

The SHA override checkbox/prompts are removed. Protocol 2 retains a constant true
legacy ignore_sha_mismatches field for interoperability with older RAM installers;
new bootstrap cannot re-enable reference checks from an old false policy or saved
connection. Direct preparation and display startup follow the same required-file
policy. Factory utility presence is required; its dev-box digest is not a gate.
Firmware-slot/readback/CRC, kernel, memory layout and storage safeguards remain.

The source archive contains the Windows installer, target bootstrap, build tools
and tests. Runtime images and compiled applications are supplied separately.
Project paths in this document are relative to the source archive root.

Provisioning imports can generate Python bytecode before copying the boot overlay.
Exclude `__pycache__`, `*.pyc` and `*.pyo` from that copy. Existing private boot
archives may already contain caches, so the DVR changed-archive merge must also
tolerate real cache directories in managed bin/sbin/lib paths, retaining symlink
rejection. Build39 demonstrated that an unchanged/fresh boot can work while an
update fails before networking with `BOOT_FAILED: managed-script`. Both fixes
must be synchronized into the installer runtime and verified in final artifacts;
see `BUILDING.md` for the required regression and hardware acceptance checks.

SSH host discovery uses Windows ssh.exe with Curve25519 key exchange and an
Ed25519 host key. Windows ssh-keyscan builds can advertise an unsupported hybrid
key exchange and fail before authentication. The probe disables credential
authentication, agents, forwarding and remote sessions, and records only the
public host key in a disposable known-hosts file. That discovery file is not a
trusted device identity: updates still compare the fingerprint with the saved
identity or request explicit first-use trust, then connect with strict host-key
checking. Recovery compares the saved fingerprint. Probe files are removed on
success, failure and cancellation; user SSH configuration and known_hosts stay
unchanged.

- Import hash-pinned runtime assets from `inputs/installer.zip` into
  `inputs/runtime` with `tools/import-runtime.py`.
- Preserve the DVR's selected kernel and root slots throughout installer boot,
  dependency harvesting and normal Phoenix boot. Support slots 0 and 1 while
  retaining kernel-version, memory-layout and module-version validation.
- Resolve the selected stock root using verified GPT labels and kernel partition
  geometry. Mount eMMC filesystems read-only without journal replay.
- Use the prepared first FAT32 USB partition for BOLT entry scripts. Run the
  initial Linux environment from RAM. Preserve the original kernel/root selectors
  and verify normal RUNLEVEL before enabling the Phoenix USB boot route.
- Review the selected SATA or external USB storage read-only. Existing Phoenix
  folders require an explicit reinstall choice and a separate deletion warning.
  Only the approved Phoenix root folders are removed; unrelated files remain.
  Optional isolated formatting tools permit a separately confirmed disk erase.
  New installation requires configuration approval.
- Keep TV preferences and recordings on the HDD independently of core upgrades.
- Provide UART terminal handoff and direct Ethernet factory-terminal access.
  Exiting factory mode changes RUNLEVEL only and verifies both environment copies.
- Existing-installation SSH access uses the bundled server in RAM with key-only
  authentication. Private keys and per-device logs stay in the operator's local
  session directory and must never enter release archives.
- Save direct-link addresses, device identity, firmware review and a session token
  locally before changing the boot hook. Reconnect restores the PC address and
  authenticates against the same device. The RAM bridge owns one installer child,
  keeps its input open across disconnects and replays status without retaining
  credential input. It remains available while the RAM environment is powered on.
- Reopening an existing-installation SSH session uses its original key and checks
  the saved host fingerprint. Existing PC addresses are reused only on the saved
  interface and subnet; borrowed addresses are not removed by cleanup.
- Copy dependency trees and manifest entries generically. No individual remote
  map filename is special-cased by the Windows source.
- Required target configuration uses presence-only manifest entries. Its actual
  source/copy hashes are verified locally; firmware and libraries retain their
  reference-hash checks.
- Validate generated payload checksums using LF-only checksum files. Build with
  debug generation disabled and audit new binaries before distribution.
- Repair checkpoints retry only a named operation. USB, network, free-space and
  busy-mount failures pause for a nonce-bound user decision over UART or Ethernet.
  The bridge retains pending repair prompts across reconnects. Existing folders
  must pass the same read-only guard after operator maintenance; never bypass it.
- Once cutover commits the core, repairs only finish boot files, receipts and
  unmounts. Never retry the complete installer after a write-phase failure.
  UART entries explicitly select UART regardless of old network metadata.

During fresh setup, Connect asks the user to leave the Phoenix USB stick out.
After factory discovery and device verification, Find DVR prompts for insertion
while the DVR stays powered on. This prevents an already selected USB boot hook
from interrupting factory-mode discovery. Reconnect does not show this prompt.

Install includes **Connect a terminal** in both new and recovery setup flows,
including paused checkpoints. Its read-only instructions dialog keeps the
installer transport active. Confirmed maintenance SSH access with the original
private key provides a copyable PowerShell command and expected fingerprint.
Paths are quoted for PowerShell, identity selection is explicit, and host-key
checking remains enabled with a session-local known-hosts file. Without confirmed
SSH access, the dialog explains the HDMI F2/F2 terminal and F3 return to status.
After initial firmware and network validation, stage 2 requests the paired PC's
maintenance public key and starts RAM-only, key-only SSH before any storage
selection. Its address and host fingerprint are reported to the PC and retained
by the reconnect bridge. Storage-review errors therefore leave both the installer
and SSH available. SSH failure is reported without bypassing storage checks or
ending the paired installer. This does not release the UART connection.

Temporary Alpine reconnect resolves the saved PC adapter by both its interface
ID and MAC address, independently of the Find DVR dropdown. Renaming the port or
changing its interface index does not change its identity. Missing, changed or
ambiguous adapters are refused. Rebooting loses RAM checkpoints; reconnecting to
a fresh temporary Alpine boot repeats validation using the retained USB network
metadata and saved PC session.

Storage-review failures
return the PC to **Ready to install** while retaining the same RAM installer,
paired connection, firmware review and harvested dependencies. Clicking
**Install Phoenix** acknowledges a nonce-bound checkpoint and performs fresh USB,
disk and filesystem checks. It does not boot Linux again. A read-only mount from
the previous review is released before scanning, even if that disk was detached
and prepared elsewhere. Formatting is offered only when the reviewed isolated
tools bundle is present and the selected drive passes the kernel identity checks.
Cancelling a storage/configuration dialog returns to Ready.

Unexpected errors after installation writes keep the session paused for recovery;
they never replay staging or cutover. Even an exited installer child leaves the
Ethernet bridge connected and its failure checkpoint available. Only explicit
Stop ends a paused session; it sends a negative checkpoint decision and records a
stopped event. Reconnect retains pending checkpoint IDs, policy and device identity.
Completed sessions retain their normal completion behavior. Powering off the DVR
necessarily loses the temporary RAM environment.

Removing USB provides stock fallback only if the original firmware selection is
usable and normal RUNLEVEL is selected. Discovery retries and terminal utilities
are recovery aids; they are not a universal recovery guarantee. Slot-1 installation
and the newest terminal handoffs still require hardware validation.

## Replacement and external storage

The RAM installer offers eligible internal SATA and external USB disks separately
from the installer stick. The selected disk holds the complete Phoenix system,
applications, settings and recordings. An internal SATA disk is not required when
external USB storage is selected. Connect the boot stick to its original boot
port and the external HDD to the other USB port; retain both for normal boot.
BOLT still requires the boot stick at its existing `usbdisk0` route, so port and
controller enumeration require hardware acceptance.

Eligible disks have at least 250 GB and 512-byte logical sectors. A first XFS
partition can be used without erasing unrelated files. A blank/replacement drive
needs an aligned GPT first partition with legacy XFS v4
compatible with the DVR's Linux 4.1 kernel. Modern XFS defaults may enable
unsupported features; NTFS, exFAT and FAT32 storage partitions are unsuitable.
The disk-selection dialog can offer initialization when the reviewed tools
bundle is present. It requires the exact phrase `ERASE /dev/sdX` for the selected
device, a separate warning and a fresh request ID. A serial or WWID is optional;
available identifiers, sysfs path/inode, major/minor, capacity and optional disk
generation are rechecked. The opened block device identity and size are checked
before GPT writes. RAM guards reject the installer USB, eMMC and active devices.
Formatting creates GPT and legacy XFS v4 using an isolated tools loader.

Selection is bound to a fresh request ID. The installer excludes its own USB
parent disk, eMMC, writable mounts, swap and active device holders. It rechecks
the transport, model, available serial/WWID, geometry and block identity before
using the drive. Read-only mounts are listed and require a separate unmount
checkbox before continuing, including formatting. Only the selected drive mounts
are released, deepest first, after checking the mount snapshot again. System
mounts are protected; ordinary unmount failure stops the operation without force
or lazy unmount. UUID and installation identity checks remain. Stock firmware slots and eMMC remain protected.

New installations record the XFS UUID, physical identity and a random installation
token. Boot searches read-only without journal replay for the matching token;
the RAM selector additionally checks model, serial and geometry before mounting
the system drive. Duplicate matching tokens stop boot. Normal runtime and update
checks verify the mounted drive's UUID and physical policy. Linux disk letters can
change across boots. Existing installations without this policy retain their
original `/dev/sda1` restriction. Moving an installed system to a different disk
is not an automatic migration feature.

Identity-bound installations reject legacy updates that would restore sda-only
boot or runtime scripts. New signed update manifests declare `storage_policy`
`identity-v1` and include the storage helper, resolver, mount service and boot init.
This compatibility check runs before staging or service shutdown.

The installed Alpine root lives in `phoenix-user-system/root` on the existing HDD.
The initial installer runs in RAM; only explicitly approved replacement preparation
repartitions a disk. User APKs
and their state remain across boots and code updates. Keep the matching update.py
helper beside the EXE: HDD-root updates retain the backing mount and request an
init-managed reboot, while RAM recovery can unmount the HDD. A leftover user-root
directory blocks an initial install rather than silently adopting old state.

## Setup HDMI and local terminal

After verifying the payload and selected firmware dependencies, setup attempts to
start the existing NEXUS display server and vendor browser from a verified RAM
copy. This happens before storage selection and works without an internal HDD.
The screen shows setup status, failures and the current IPv4 addresses. UART setup
obtains DHCP before storage selection; Ethernet setup retains its PC direct link.
An address shown during setup may belong to that temporary link.

The HDMI worker runs independently; its failures are logged while setup continues.
It needs the target's own
compatible display module, runtime and browser, so it cannot show errors before
dependency verification or a failed first-stage boot. RAM capacity is checked
before copying display dependencies. Logs are in
`/var/lib/phoenix/display/setup-hdmi.log` and `/var/log/nexus-display.log`;
the latest safe status is `/run/phoenix-setup-status.json`. Passwords and
configuration bodies are excluded. `phoenix.setup_hdmi=0` disables the attempt.

The HDMI page always shows **Enable local terminal (F2)**, fixed at the bottom
so a long error cannot hide it. F2/the button first shows an on-screen root-access
notice; pressing F2/confirming again enables the shell. F3 returns to setup status
without stopping the installer. No special boot flag is needed. The optional
`phoenix.local_terminal=1` flag pre-enables it for deliberate debug builds.
Keyboard input nodes are available to the page before shell activation, but no
PTY shell is spawned until the user opens it. The terminal runs in temporary RAM, separately from
the installer input. The page's API listens only on `127.0.0.1:19982`, checks Host
and requires an unpredictable token for enabling the shell and sending input. This is a basic PTY debug shell,
not a full terminal emulator. A Linux evdev reader now handles physical keyboards
independently of the vendor browser, including hotplug. It identifies keyboard
key capabilities and exclusively grabs matching event nodes to avoid duplicate
browser input; IR receivers and mice are excluded. F2 needs two separate presses
before root activation (autorepeat cannot confirm); F3 returns to status without
ending the shell or installer. Basic US keys, Shift/Caps Lock, Ctrl combinations
and navigation are translated to PTY bytes. The page polls the same terminal
view state and reports keyboard detection and time since input, never typed text
in diagnostics. Browser key/mouse handlers remain a fallback. Linux HID/evdev
availability and device input still need hardware acceptance. With both USB ports occupied by storage,
a keyboard requires a compatible powered hub.

## USB boot entry and stick tools (preview32)

After a successful install the USB holds the Phoenix boot entry (phoenix/boot.txt
and the bKR.txt named by STARTUP) plus its own copy in phoenix/phoenix-boot/. The
installation receipt carries the entry, so Setup saves it on the PC under
%LOCALAPPDATA%\Phoenix\UsbBoot (latest and dated copies). Fix a problem offers
Create a new USB stick (the verified payload, then the saved entry) and Change
bootup: recovery writes the payload's own temporary-Alpine entries back (after
keeping the Phoenix entry on the stick and the PC); Boot Phoenix restores the kept
entry. Optional network settings from the configuration dialog are validated by
the package's phoenix-network and written as phoenix-pvr/settings/network.json.
The completion page shows SSH, Tvheadend and viewing-app details for the address.

preview33: USB sticks are listed through WMI inside the app (System.Management) rather
than a PowerShell child. Formatting still uses PowerShell's Storage module, with the
readable script sent on standard input instead of an encoded command line. The DVR
source receipt (INPUTS.json) pins the clean-boot package exactly as shipped in the
companion installer's payload (the payload builder repacks it from runtime/ source).


## Release review corrections (29 November 2026)

Source exports bind input receipts to an explicitly supplied final installer ZIP;
maintained upstream receipts stay unchanged. Both source import paths are release
gates. Runtime rollback now separates directory exchange from successful boot:
it records the activation boot ID and target version, waits for the expected core
and a new boot, then verifies application health before reporting success. Legacy
rollback states without boot evidence remain unconfirmed. Rebuild the EXE, helper,
runtime and signed update together to deliver this change.

preview34: Npcap's wpcap.dll is linked by name with System32\Npcap added to the DLL
search path (no LoadLibrary/GetProcAddress lookups), and the application manifest
requests administrator, so Phoenix Setup never restarts itself with runas. The build
compiles a second asInvoker copy (PhoenixSetup-checks.exe) only to run the self-tests
without an elevation prompt, then deletes it.

## Bootstrap source loading (preview35)

Stage 2 explicitly loads packaged Python source, including extensionless commands
such as phoenix-network. Network validation initializes in temporary Alpine after
package verification, before storage selection, configuration approval or
HDD writes. The host regression tests import the packaged validator and exercise
valid and invalid network settings; device installation still needs hardware testing.

## Legacy manual Ethernet address

Automatic factory discovery retains the range derived from the inspected firmware.
Manual IPv4 entry uses canonical dotted-decimal validation without that range
restriction. A targeted ARP probe accepts only the entered sender address and
retains the normal Ethernet/ARP structure, destination and self-reply checks.
Connection inspection accepts the same IPv4 targets and still verifies the factory
runlevel, supported board, device identity and saved firmware environments.

## USB discovery

Discovery queries MSFT_Disk, MSFT_Partition and MSFT_Volume directly in
root/Microsoft/Windows/Storage using System.Management; it does not launch
PowerShell or traverse legacy partition associations. Enumeration uses a shared
30-second query budget and checks cancellation between provider operations and
rows. Provider calls may remain blocked until their enumeration timeout.

Boot, system, offline, read-only and oversized disks are excluded. Legacy
Win32_DiskDrive USB identity and size are retained for the existing formatter's
independent identity checks; disagreeing disk numbers are never remapped. RAW,
MBR and GPT media without drive letters remain selectable for explicit formatting.
Failed device queries skip that device and record full exception details in
events.log; missing volume details leave the filesystem unknown. Formatting
still requires its existing identity checks and a verified MBR/FAT32 first
partition. Tests exercise the discovery policy with injected provider results,
including identity mismatches, unlettered media, protected disks and query failures.
Physical USB discovery and preparation require Windows hardware validation.

## Setup HDMI shell rendering

The local PTY has a bounded 100-column, 24-row plain-text VT screen. It answers
cursor-position queries and interprets cursor movement, carriage return, backspace
and erase operations used by the shell line editor. UTF-8 decoding carries state
between reads. Colours/modes and OSC titles are consumed without HTML rendering.
Scrollback is bounded; this is a setup/debug shell, not a full xterm implementation.
PTY dimensions match the renderer and replies use the same serialized input lock
as keyboard input. Root access confirmation and local-only HTTP guards remain.

## Connection diagram

The default DHCP connection page shows the user-approved DVR/PC rear-view image
with a blue direct Ethernet cable and a crossed-out router. The exact approved PNG
is stored in `ConnectionDiagram.cs` as lossless base64, alongside the existing
logo pattern, and the raw artwork is kept in the maintained project. Source-only
exports include the C# data and do not need binary image inputs. A zoomed picture
box preserves its aspect ratio and owns an image disposed with the form. The
manual-address fallback keeps its settings display rather than this diagram.

## Setup progress wording

The default connection page gives four ordered steps: power off, leave USB out,
connect the cable, then power on before pressing I'm Ready. User-facing connection statuses do not name the original
vendor software. Dependency discovery computes one total covering native files,
per-device configuration, fonts and remote maps, then emits Verifying file X of Y.
Copy/readback emits Copying file X of Y and Verifying file X of Y. Detailed paths
remain in target-harvest.json and failures for diagnostics. No integrity, presence
or readback check is removed. DVR slot identities remain structured event fields
without showing device paths in routine progress.

The current diagram uses the user-supplied replacement artwork. Identifying PNG
metadata chunks are omitted from the embedded copy; IHDR and compressed IDAT bytes
are unchanged, preserving the exact visible pixels. The original input is untouched. Model-specific marketing
labels are omitted from installer UI/demo screens and authored review summaries.
Board/kernel/slot/identity compatibility checks remain unchanged.

## Hardware names and compatibility

Descriptive text uses DVR or BCM9725. DeviceReview.RequiredBoard retains one exact
internal board identifier for the existing allowlist; SupportedBoard is reused by
normal, factory and saved-review checks. Private raw hardware reports and test
fixtures use that value where validation requires it. A short family label is not
sufficient evidence of compatibility. Vendor ABI names, numeric hardware IDs and
firmware layout checks remain functional inputs and are not generalized.

PNG setup illustrations are reproducible with `tools/render-setup-art.ps1`.
The tool generates shaded assets and embeds their pixel-only PNG bytes into
`src/SetupArtData.cs`; source exports therefore need no external image files.
`tools/audit-png.py` validates chunk CRCs and permits only IHDR, IDAT and IEND
for these RGB/RGBA assets. Run it on the embedded data and preview screenshots;
use `--strip` on new PNG files before distributing them. No metadata, timestamps,
text chunks, EXIF, profiles or provenance payloads are retained. The shared wizard
footer owns the only Stop button in the automatic installation flow.

Current artwork placement: keep the USB/cable illustrations on Before you start
and the supplied connection diagram on Connect. The USB preparation and automatic
Install pages show no illustration. Done shows only the green checkmark.

Connect now asks the user to turn on the DVR before pressing I'm Ready so
Windows can activate the Ethernet port before configuring the temporary address.
HDMI is optional when a TV or monitor is nearby. The following page says
Connecting to your DVR and does not ask for power-on again.

Build50 TV-menu compatibility: captions live in the existing `html_frontend.py`
update target. The source-only `subtitles.py` re-export is not installed or sent
as an update target. Existing signature and target allowlist checks remain.
Release assembly verifies the real archived build50 worker accepts the signed
package, the old TV-menu preparation path accepts it, and the signed version
matches the published asset filename. No intermediate update is required.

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
