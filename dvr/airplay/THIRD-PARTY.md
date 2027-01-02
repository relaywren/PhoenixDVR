# phoenix-airplay: third-party components and notices

`phoenix-airplay` is one static program. As a whole it is licensed under the GNU General
Public License version 3 or later (`daemon/uxplay-lib/LICENSE-UxPlay-GPL-3.0`), because
UxPlay's `playfair` code is GPL-3.0. Its complete corresponding source is
`phoenix-airplay-source.tar.gz`, installed beside the program as
`/usr/local/sbin/phoenix-airplay-source.tar.gz` and shipped with each release. It contains
this directory and the build scripts. The four libraries below are fetched by
`build-deps.sh` from the URLs listed, and checked against these SHA-256 values. Each
release also ships the four archives themselves, next to its source package.

`phoenix-mirror`, the socket protocol header (MIT) and the Phoenix menu contain no code from
these components. They talk to `phoenix-airplay` only over a Unix socket.

## Vendored in `daemon/uxplay-lib/` (UxPlay commit in `UPSTREAM.txt`, unchanged)

| component | licence | notice |
| --- | --- | --- |
| UxPlay / RPiPlay `lib/` (RAOP, pairing, mirroring) | LGPL-2.1-or-later (file headers) | copyright lines in each file |
| `playfair/` (FairPlay SAP) | GPL-3.0 | `playfair/LICENSE.md` |
| `fairplay_v2/` | LGPL-2.1-or-later | file headers |
| `mdnsd/` (built-in mDNS responder) | LGPL-2.1-or-later | file headers |
| `llhttp/` | MIT | `llhttp/LICENSE-MIT` |

## Linked statically, built by `build-deps.sh`

| component | licence | source archive | SHA-256 |
| --- | --- | --- | --- |
| musl 1.2.5 | MIT | https://musl.libc.org/releases/musl-1.2.5.tar.gz | a9a118bbe84d8764da0ea0d28b3ab3fae8477fc7e4085d90102b8596fc7c75e4 |
| OpenSSL 3.5.4 (libcrypto only) | Apache-2.0 | https://github.com/openssl/openssl/releases/download/openssl-3.5.4/openssl-3.5.4.tar.gz | 967311f84955316969bdb1d8d4b983718ef42338639c621ec4c34fddef355e99 |
| libplist 2.6.0 | LGPL-2.1-or-later | https://github.com/libimobiledevice/libplist/releases/download/2.6.0/libplist-2.6.0.tar.bz2 | 67be9ee3169366589c92dc7c22809b90f51911dd9de22520c39c9a64fb047c9c |
| FFmpeg 7.1.1 (libavcodec, libavutil, libswresample; AAC/ALAC decoders, AC-3 encoder; built without GPL or non-free parts) | LGPL-2.1-or-later | https://ffmpeg.org/releases/ffmpeg-7.1.1.tar.xz | 733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1 |

The exact configure options for each library are in `build-deps.sh`. To rebuild the
program from these sources, follow "Building" in `README.md`. Because the whole program's
source is provided, it can be relinked against modified versions of the LGPL libraries.

AirPlay is a trademark of Apple Inc. This receiver is not certified by Apple.
