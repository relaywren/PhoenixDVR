#!/bin/sh
# Build AirPlay screen mirroring for the DVR (ARMv7 hard-float) on Debian/Ubuntu.
#
#   sh airplay/build-deps.sh /root/airplay-deps          # once: musl, OpenSSL, libplist, FFmpeg
#   DEPS=/root/airplay-deps VENDOR_RUNTIME=$PWD/inputs/vendor-runtime OUT_DIR=$PWD/dist/airplay \
#       sh airplay/build.sh
#
# Two programs, deliberately separate:
#   phoenix-airplay  GPL-3 daemon (UxPlay lib incl. playfair). Static musl binary; links
#                    OpenSSL, libplist, FFmpeg (LGPL) - never NEXUS/NxClient/vendor libraries.
#   phoenix-mirror   NxClient receiver. Built exactly like phoenix-player against the vendor
#                    glibc 2.18 runtime; contains no UxPlay code.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
dvr=$(cd "$here/.." && pwd)
deps=${DEPS:-/root/airplay-deps}
root=$deps/sysroot
out=${OUT_DIR:-$dvr/dist/airplay}
mkdir -p "$out"
out=$(cd "$out" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/phoenix-airplay.XXXXXX")
trap 'rm -rf "$work"' EXIT

# ---- phoenix-airplay (GPL-3) ----
[ -x "$root/bin/musl-gcc" ] || { echo "Run airplay/build-deps.sh first (DEPS=$deps)" >&2; exit 1; }
export REALGCC=arm-linux-gnueabihf-gcc
lib=$here/daemon/uxplay-lib
CFLAGS="-marm -march=armv7-a -mfpu=neon -mfloat-abi=hard -O2 -g0 -Wall -ffile-prefix-map=$dvr=/src \
 -DSTANDALONE -D__STDC_CONSTANT_MACROS -D__STDC_LIMIT_MACROS -DTARGET_POSIX -D_LINUX -D_REENTRANT \
 -D_LARGEFILE64_SOURCE -D_FILE_OFFSET_BITS=64 -DNOHOLD -DOPENSSL_API_COMPAT=0x10101000L -DPLIST_210 -DPLIST_230 \
 -I$lib -I$lib/playfair -I$lib/fairplay_v2 -I$lib/llhttp -I$lib/mdnsd -I$root/include"
objs=""
for c in "$lib"/*.c "$lib"/playfair/*.c "$lib"/fairplay_v2/*.c "$lib"/llhttp/*.c "$lib"/mdnsd/*.c "$here/daemon/phoenix-airplay.c"; do
    o=$work/$(echo "$c" | sed "s|$here/||; s|/|_|g; s|\.c\$|.o|")
    # UxPlay's own warnings are upstream's; only our file must be warning-free.
    case "$c" in *phoenix-airplay.c) extra="-Wextra -Werror" ;; *) extra="-w" ;; esac
    "$root/bin/musl-gcc" $CFLAGS $extra -c "$c" -o "$o"
    objs="$objs $o"
done
"$root/bin/musl-gcc" -static -marm -march=armv7-a -mfpu=neon -mfloat-abi=hard -o "$out/phoenix-airplay" $objs \
    "$root/lib/libplist-2.0.a" "$root/lib/libavcodec.a" "$root/lib/libswresample.a" "$root/lib/libavutil.a" \
    "$root/lib/libcrypto.a" -lpthread -lm
arm-linux-gnueabihf-strip "$out/phoenix-airplay"
if arm-linux-gnueabihf-readelf -d "$out/phoenix-airplay" 2>/dev/null | grep -q NEEDED; then
    echo "phoenix-airplay must be static" >&2; exit 1
fi
if arm-linux-gnueabihf-nm "$out/phoenix-airplay" 2>/dev/null | grep -qiE 'NEXUS_|NxClient_'; then
    echo "phoenix-airplay must not contain NEXUS/NxClient code" >&2; exit 1
fi

# ---- phoenix-mirror (NxClient, vendor glibc 2.18) ----
runtime=${VENDOR_RUNTIME:?Set VENDOR_RUNTIME to the harvested vendor runtime (see BUILDING.md)}
v=$(cd "$runtime" && pwd)/opt/playback-test/lib
for name in libnexus.so libnxclient.so libc.so.6 ld-linux-armhf.so.3 libpthread.so.0 librt.so.1 libdl.so.2; do
    [ -f "$v/$name" ] || { echo "missing $v/$name" >&2; exit 1; }
done
# Host build of the TS packer/protocol code first (catches mistakes without hardware).
gcc -g0 -O1 -std=c11 -Wall -Wextra -Werror -UNDEBUG -o "$work/test-mirror" "$here/mirror/test_mirror.c"
"$work/test-mirror"
cd "$here/mirror"
arm-linux-gnueabihf-gcc -g0 -ffile-prefix-map="$dvr"=/src -fdebug-prefix-map="$dvr"=/src -fmacro-prefix-map="$dvr"=/src \
    -U_TIME_BITS -D_TIME_BITS=32 -std=c11 -Wall -Wextra -Werror -O2 -nostdlib -fno-builtin -fno-stack-protector \
    -fno-unwind-tables -fno-asynchronous-unwind-tables -fno-pie -no-pie -marm -march=armv7-a -mfpu=vfpv3-d16 -mfloat-abi=hard \
    -Wl,--dynamic-linker=/lib/ld-linux-armhf.so.3 -Wl,--build-id=none -Wl,--no-as-needed -Wl,-T,"$dvr/build/arm-relocations.ld" \
    -Wl,-rpath-link,"$v" -o "$out/phoenix-mirror" phoenix-mirror.c \
    "$v/libnexus.so" "$v/libnxclient.so" "$v/libpthread.so.0" "$v/librt.so.1" "$v/libdl.so.2" "$v/libc.so.6" -lgcc
arm-linux-gnueabihf-objcopy --remove-section .comment "$out/phoenix-mirror"
if arm-linux-gnueabihf-nm -D --undefined-only "$out/phoenix-mirror" | grep -E '__isoc23|@GLIBC_2\.(19|2[0-9]|3[0-9])|__[[:alnum:]_]*64($|@)'; then
    echo INCOMPATIBLE_GLIBC_SYMBOL; exit 1
fi
for sym in $(arm-linux-gnueabihf-nm -D --undefined-only "$out/phoenix-mirror" | awk '{print $2}' | sed 's/@.*//' | grep -E '^(NEXUS|NxClient)_'); do
    arm-linux-gnueabihf-nm -D --defined-only "$v/libnexus.so" "$v/libnxclient.so" | grep -qw "$sym" || { echo "vendor libs lack $sym" >&2; exit 1; }
done
python3 -B "$dvr/tools/verify-arm.py" --vendor-runtime "$runtime" --dist "$out" --files phoenix-mirror --report "$out/verification.json"
python3 -B "$dvr/tools/record-airplay-build.py" --dist "$out" --output "$out/airplay-source-lock.json"
(cd "$out" && sha256sum phoenix-airplay phoenix-mirror > SHA256SUMS)
echo "AIRPLAY_BUILD_DONE $out"
