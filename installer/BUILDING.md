# Building Phoenix Device Setup

## Required installer preparation gate

Before packaging, run the system-payload and bootstrap regressions and rehearse
the complete assembled USB payload. The rehearsal imports the RAM-staged modules
and uses the preparation module inside the clean-boot archive to validate and
stage every system asset, including optional themes, in temporary directories.

```powershell
python tools/check-install-preparation.py --payload path/to/usb-payload --report preparation.json
```

`tools/package-distribution.py` runs this check automatically and refuses to
create release ZIPs if it fails. Keep its `*-install-preparation.json` receipt.
Rerun against the final ZIP, using `--installer path/to/installer.zip` instead of
`--payload`, and verify the payload/package/system hashes match the receipt.
Never substitute a minimal bundle or omit optional assets for this check.
Run `tests/test_install_preparation_gate.py`, `tests/test_bootstrap_modules.py`
and the DVR source's `tests/test_system_payload.py`, then the full final-source
suites and boot-cache gates. Changes to bundle producers and validators must be
covered together. These host checks do not claim a physical installation test.

Build74 includes AirPlay, expandable web settings, recording controls and custom
XMLTV URLs. The system bundle includes AirPlay and its corresponding source.
It retains build72 web live-TV controls and matching native components. It retains build71 preparation corrections,
the RAM bootstrap correction and bottom scroll spacing. Prepare the USB again
with the matching installer and payload.

Release labels in the setup footer derive from `LearningRelease.Version`.
Packaging rejects mismatched project/pin versions and README update filenames or
bundled build labels. The binary hygiene gate rejects non-UTC ISO timestamps in
ELF/PE data, including wide strings, alongside its existing debug/path checks.
Run `test_distribution.py` and `test_release_hygiene.py` after gate changes.

The build76 test installer retains the classic formatting restored by build51-classic1. Magnified
view and the custom DPI/scaling layout remain removed.
Run the normal C# build checks and inspect `--screenshot-update <output.png>`
and `--screenshot-connect <output.png>`, with `--advanced` where appropriate.
A client-only package revision must preserve the existing signed DVR update
bytes and record new executable/ZIP digests separately.

Run commands from the repository root. All project paths below are relative to it.

## Unified installer

The build50-wifi1 Windows variant adds **My PC does not have ethernet** on Get
ready. This selects manual DVR settings through the household router and Wi-Fi;
it never enables the DHCP server on Wi-Fi. That historical variant reused its reviewed build50 companion. The current
installer uses the companion pinned in `src/LearningRelease.cs`. See docs/DESIGN.md for the router bridging
requirements and outstanding physical acceptance. Offline page previews are
`--screenshot-wifi-ready`, `--screenshot-wifi-connect` and
`--screenshot-wifi-settings`, each followed by an output PNG filename.

The Windows executable opens the complete home page with setup, updater and repair.
New-device setup defaults to automatic DHCP and the direct browser connection,
with the embedded bootstrap under `src/learning/`. The existing USB preparation
view is shared. The Connect page selects the Ethernet port; I'm Ready starts
services and opens the connection/status page. USB insertion confirmation precedes
boot settings, full USB verification and the reboot into the setup environment.
Use Legacy Installer on the preparation page selects the remote-control method.
Device setup uses the Phoenix brown, ember and gold palette and scalable line art.
The DVR uses Automatic/DHCP on the isolated cable. The hidden manual-address
flow remains available through `PhoenixSetup.exe --manual-network` for testing.
A current-session bootstrap attempt can identify an existing configured peer
without a fresh DHCP ACK, after selected-interface ARP/MAC verification; this is
recorded as an existing connection, not a successful DHCP lease.
The approved direct-Ethernet diagram is embedded losslessly in
`src/ConnectionDiagram.cs`, like the existing logo, so source-only exports can
reproduce it without external artwork files. It appears only on the default
Connect your DVR page.
The build76 test installer contains matching build76 DVR runtime/signed
update metadata, plus the tested drive-selection, XFS formatting and read-only
unmount flow. The owner confirmed physical drive formatting succeeds.
Visible UI names are version independent. Package validation still pins the
reviewed companion payload; accepting independently published future packages
without rebuilding the EXE requires a separate authenticated package contract.

For the combined installer, put this release's matching companion installer at
`inputs/installer.zip`, then use the dedicated importer to reproduce the reviewed USB payload exactly:

```powershell
python tools/import-learning-payload.py --archive inputs/installer.zip --output build/usb-payload
powershell -NoProfile -File tools/build.ps1 -Output build -Python python
node tests/learning-browser-checks.cjs
```

The importer reads the reviewed payload.json hash from `src/LearningRelease.cs`,
so it uses the same pin as the client, and verifies every payload member. Source exports
include all learning C# sources and embedded HTML. The discovery network code is
derived from the hardware-tested stock connection prototype; its runtime is
limited to the selected PC address and DVR peer. A self-signed server certificate
is generated for learned names without modifying trust stores.

For runtime changes, use the development assembly commands below, regenerate all
nested checksums, and pin the reviewed payload/clean-boot SHA-256 in LearningRelease.cs
before building the combined installer. The importer uses that same payload pin. Native outputs
can be reused only when every native input/output hash matches its source lock.

## Requirements

For the manual-address factory test package, add `-FactoryTest` to `tools/build.ps1`.
This produces Windows revision `build44-ipfix1` (file version `2026.12.15.4402`)
and opens the factory installer by default. The stock-browser flow remains
available with `--learning`. Import the matching reviewed USB payload with the
dedicated importer above; do not rebuild DVR components for this Windows fix.

- 64-bit Windows with Windows PowerShell and .NET Framework 4.x build tools.
- Python 3.12 or later, available as `python`.
- Windows OpenSSH Client for key-generation tests.
- Git Bash for shell integration tests. It is discovered through PATH or Git.

## Runtime inputs

Target firmware policy is required-files, not reference-hash matching. Keep
missing-file, approved-source, browser/remote-map/font validation and source/copy
integrity errors. Remove no package checksums, update signatures, SSH identity,
firmware-slot/GPT or disk protections. The GUI must not expose a SHA override.
Protocol 2 still sends legacy ignore_sha_mismatches=true for older RAM installers;
new bootstrap always uses required-files even if a legacy client sends false.
Older saved connection flags cannot restore reference-hash gates.

Place a compatible installer archive at `inputs/installer.zip`, then import its
runtime dependencies:

```powershell
python tools/import-runtime.py --archive inputs/installer.zip
```

The importer verifies the asset hashes in `BASELINE.json` and writes them to
`inputs/runtime`. The `runtime/` directory contains the editable application and
provisioning source used when assembling those dependencies.

For native changes, synchronize `runtime/MANIFEST.json` with the verified native
output hashes. If the imported installer has older binaries, pass the complete
verified native directory to the payload builder with `--native-dir`. It must
include all seven binaries, verification.json and native-source-lock.json; each
hash must match the runtime manifest and both receipts. The builder refuses stale
native code instead of silently shipping an old tuner manager. Source exports
importing their matching final installer already contain the matching native bytes.

```powershell
python tools/build-from-baseline.py --output build/usb-payload --native-dir path/to/verified-native
```

Continuous timeshift requires the new tuner-manager `/buffer` endpoint, which
captures on tuner four without turning on the display/audio decoders. Keep native
and frontend changes together; record rebuilt versus reused components accurately.

## Build

Before every release, synchronize `runtime/` from maintained DVR source. In
particular, `runtime/prepare.py` must exclude `__pycache__`, `*.pyc` and `*.pyo`
from its overlay copy, and `runtime/project/source/boot/hdd/alpine-init` must tolerate real
cache directories in retained managed bin/sbin/lib paths while rejecting links.
The original build39 mirror/packages lack these fixes: importing old dependencies
must not restore their provisioning/boot code over corrected source.

Run the DVR preparation-cache and disk-root regressions and full Linux suite as
specified in the companion DVR `BUILDING.md`, including a changed-archive update
with existing caches. Repeat from the final DVR source export, verify assembled
runtime/source equality and cache-free overlays, then regenerate all nested hashes,
receipts and signed updates. Testing the Windows EXE alone is insufficient.
Use a new release identifier; do not redistribute original build39 as repaired.
Hardware acceptance includes a normal post-update boot from an existing affected
archive, with menu, pinned SSH and updater health confirmed and user state retained.

```powershell
python tools/build-from-baseline.py --output build/usb-payload
powershell -NoProfile -File tools/build.ps1 -Output build -Python python
```

The Windows executable is `build/PhoenixSetup.exe`. Its USB payload is under
`build/usb-payload`. The build script uses an optimized release configuration and
runs the C#, GUI and USB-formatting checks.

Eligible storage drives require at least 250 GB and 512-byte logical sectors.
Prepared first partitions must use legacy XFS v4 compatible with Linux 4.1.
Development payload builders optionally import the reviewed, hash-pinned
`inputs/storage-tools.tar.gz` through `copy_storage_tools()` in build-payload.py.
Without that bundle, replacement drives must be prepared separately. With it,
the RAM installer offers explicit formatting after exact device-name approval
and a separate warning. Serial/WWID is optional; kernel identity and geometry
are rechecked. Read-only mounted drives require a separate unmount approval;
writable/system mounts, swap and active holders remain blocked.
The tools run with their isolated loader in RAM. Boot-stick FAT32 preparation
on the PC is unchanged. The owner confirmed physical formatting succeeds with the tested storage flow.
Host tests never write a physical disk; complete installation acceptance remains
separate.
The payload output must be a new directory.
The HDMI page offers F2/local confirmation to enable its USB-keyboard
root shell. Add `--local-terminal` to pre-enable it for a debug build, or
`--no-setup-hdmi` to disable HDMI entirely. These options
are included in the generated boot entries and payload checksums. Prepare the USB
again and use the matching new EXE (payload protocol 7); an old EXE rejects it.
Use `--output` for a separate build; released payloads must not be edited in place.

The RAM display also needs `local_keyboard.py` in the stage-1 script copy and
both payload builders. It reads Linux evdev keyboards outside Chromium and
reports detection/activity on HDMI. Stage 2 starts paired, key-only SSH before
storage review and reports its address/fingerprint to Connect a terminal on the
PC. Updating only the desktop EXE does not deploy either change: update USB and
boot the new RAM image once. Retain per-device `phoenix/setup-network.json` and
the original PC setup session when refreshing a paused installer stick; never
include that paired metadata in distributions.

C# builds use `/optimize+ /debug-`. Native builds use optimization, `-g0` and
compiler prefix maps for reproducible source paths; retain symbols required by
runtime loaders. Distribute release binaries without separate debug files.

## Test

```powershell
python -B -m unittest discover -s tests
```

The tests cover boot selection, dependency discovery, storage guards, transport
protocols and package validation. Hardware-dependent installation paths require
separate device testing.
Run the complete bootstrap Python suite on Linux, where the PTY/evdev, shell
integration and IANA timezone data are available. The Windows build separately
runs C# checks, GUI responsiveness and simulated boot-stick preparation checks.

## Package

```powershell
python tools/package-distribution.py --exe build/PhoenixSetup.exe --payload build/usb-payload --source . --upstream inputs/installer.zip --destination dist --name phoenix-setup
python tools/package-source.py --output dist/phoenix-source.zip --installer dist/phoenix-setup.zip
```

The distribution tool produces an installer ZIP and a separate source ZIP. Binary
dependencies are supplied separately from source. Package checks verify file
hashes and executable format metadata. Upstream artifact records are in
`tools/baseline-upstream-exceptions.json`.
Use `--update path/to/phoenix-update-VERSION.tar.gz` to include a signed update
beside the EXE for the guided update flow. The packager verifies its signature
against the project's public key before including it. Helper scripts in `scripts/`
are required application files and are included automatically.

The Phoenix DVR native and application sources are provided in the separate
`phoenix-dvr-source` archive. Its `BUILDING.md` covers the Linux cross-compilation
environment and rebuilding the runtime. This Windows project assembles runtime
inputs; it does not compile the DVR's native components.

## Apply updates to an installed device

Build39 adds Settings > Check for Updates on the DVR. Deploy that build once with
its matching updater/helper; future published standalone signed update assets can
be downloaded, verified and installed from the TV remote. The device checks only
stable releases in smd81734/PhoenixDVR and requires an attached
phoenix-update-YYYY-MM-DD-buildNN.tar.gz. It does not download the installer ZIP.
The Windows Apply update flow remains available for first deployment and recovery.

The **Apply update** tab uses the household LAN and the device's current IPv4
address. It looks for prior installation/update logs to recover the original SSH
key and host fingerprint. Installation transport addresses are not assumed to be
current LAN addresses. Users can enter an address and a root password/key
passphrase, or choose an OpenSSH private key. Passwords remain in memory and are
passed to OpenSSH through a private current-user pipe; they are not stored in
logs, command lines or session JSON.

Choose a Phoenix update `.tar.gz`, then **Connect and stage update**. The GUI pins
the SSH host identity before authentication. A custom publisher public key can be
selected explicitly; unsigned packages require a separate risk acknowledgement.
A failed signature is rejected. After staging, **Apply staged update** checks
Tvheadend and asks for confirmation. The device rechecks active/imminent
recordings immediately before shutdown and blocks activation if status is unknown.

The worker is shipped in `scripts/update.py` beside the EXE and checked against
its compiled SHA-256 before use; an existing installation does not need a
previously installed updater. Keep the complete extracted ZIP together, including
both helper scripts. SSH transfer uses standard input, so the box does
not need an SFTP server. The signed package is built using the separate DVR source
project's `tools/package-update.py`. Base-image/firmware updates and settings-schema
migrations are outside update format 1.

Keep the device powered and its normal boot USB connected. Detached staging and
activation continue after PC disconnects. Reopen the saved session using **Load
previous installation details**, then **Check update status**. Settings snapshots
and the previous core stay privately on the HDD; rollback retains current
recordings, settings and credentials. Rollback requires SSH access; an early boot
failure or unreachable device still needs recovery. No hardware-proof or automatic
watchdog recovery is implied by host tests.

## Runtime file formats

Device scripts use UTF-8 and LF line endings. `SHA256SUMS` uses ASCII, LF endings
and no byte-order mark. The build tools generate these files automatically.
Linux runtime paths are absolute where required by the DVR's operating system.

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

## Bootstrap source loading (preview35)

Stage 2 explicitly loads packaged Python source, including extensionless commands
such as phoenix-network. Network validation initializes in temporary Alpine after
package verification, before storage selection, configuration approval or
HDD writes. The host regression tests import the packaged validator and exercise
valid and invalid network settings; device installation still needs hardware testing.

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

## Release filenames

Release archive names use phoenix-dvr-YYYY-MM-DD-buildNN, with no preview label.
The base .zip is the complete Windows installer and USB payload. The
-windows-source.zip and -development.zip are byte-identical Windows source
exports; -source.zip is the separate DVR source export. Signed updates use
phoenix-update-YYYY-MM-DD-buildNN.tar.gz. Publish filename-specific SHA-256
sidecars for every archive. Installer and payload metadata identify the installer
build; unchanged runtime/update metadata retain their original DVR build.

The DHCP4 setup payload includes count-only dependency verification/copy progress.
Prepare the USB with this companion package to receive the new on-device scripts;
previous DHCP1-3 sticks retain their older messages and do not match this payload
pin. Current DVR application images are build56. Detailed dependency selections remain
in the diagnostic report; normal progress uses file X of Y.

The DHCP6 companion carries the neutral-text runtime revision. Native binaries
are reused unchanged; native C edits are comments only and checked by comparing
preprocessed output. The Wi-Fi module/help text is generic. BCM9725 is a display
family label; the exact board allowlist remains centralized in DeviceReview and
must not be replaced by a family-prefix check. Fresh USB preparation is required
for this changed runtime archive. The bundled signed update uses the existing key.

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
Installer versions and package names use build60 without editorial suffixes;
the bundled DVR runtime, signed metadata and update filename also use build60.

Build with `tools/build.ps1` for the single combined installer. Its home page
retains setup, updater and repair. New-device setup defaults to the automatic
isolated Ethernet method; **Use Legacy Installer** on the preparation page selects
the preserved remote-control flow. Publish one installer ZIP, with its source
companions and signed update, rather than separate standard/legacy downloads.
This test release bundles build60 DVR code with the combined Windows UI.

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

The build60 distribution uses `phoenix-update-2026-12-29-build60.tar.gz`
with matching signed metadata, runtime version and release filename. The earlier
renamed-only archive is superseded for TV-menu updates.

Build50 TV-menu compatibility: captions live in the existing `html_frontend.py`
update target. The source-only `subtitles.py` re-export is not installed or sent
as an update target. Existing signature and target allowlist checks remain.
Release assembly verifies the real archived build50 worker accepts the signed
package, the old TV-menu preparation path accepts it, and the signed version
matches the published asset filename. No intermediate update is required.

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

For a newly built system bundle, pass `--system-bundle system.tar.gz` to
`tools/build-from-baseline.py`. After importing a matching released installer,
the bundle is retained automatically from its clean-boot archive. The boot picture
is imported and checksum-pinned separately, so the source build requires no local
artwork directory. Source/development aliases must remain byte-identical.

## Startup picture

The maintained artwork is now a black screen with the startup text. Render with
`artwork/boot-splash/make-boot-splash.py` using Pillow and NumPy. Both protected
picture helpers recognize the previous and new Phoenix pixel identities; keep
custom-picture, backup and read-back checks. Run `test_boot_splash.py` against
the actual new picture. For the next release rebuild the optional system bundle
from the retained reviewed APKs and this picture, then synchronize runtime and
regenerate all nested hashes/signatures. Do not overwrite build60 artifacts or
reuse its old system payload as if it contained the new pixels.
