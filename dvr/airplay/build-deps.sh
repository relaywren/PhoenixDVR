#!/bin/sh
# Build the static ARM (armv7 hard-float, musl) dependencies of the phoenix-airplay
# daemon on a Debian/Ubuntu x86-64 host with gcc-arm-linux-gnueabihf installed:
#   musl libc, OpenSSL libcrypto, libplist, FFmpeg (libavcodec + libswresample, LGPL).
# Nothing here links or touches NEXUS, NxClient or any vendor library: the daemon is GPL-3
# (UxPlay's lib/playfair) and must stay a separate program.
#
#   sh airplay/build-deps.sh [WORK_DIR]        (default /root/airplay-deps)
#
# Downloads are pinned by SHA-256 (recorded from the first download, 31 Dec 2026). Output:
#   $WORK/sysroot/{bin/musl-gcc,lib,include}   used by airplay/build.sh
set -eu
work=${1:-/root/airplay-deps}
jobs=${JOBS:-8}
mkdir -p "$work/dl" "$work/src" "$work/sysroot"
work=$(cd "$work" && pwd)
root=$work/sysroot
command -v arm-linux-gnueabihf-gcc >/dev/null

MUSL=musl-1.2.5;        MUSL_URL=https://musl.libc.org/releases/$MUSL.tar.gz
MUSL_SHA=a9a118bbe84d8764da0ea0d28b3ab3fae8477fc7e4085d90102b8596fc7c75e4
OPENSSL=openssl-3.5.4;  OPENSSL_URL=https://github.com/openssl/openssl/releases/download/$OPENSSL/$OPENSSL.tar.gz
OPENSSL_SHA=967311f84955316969bdb1d8d4b983718ef42338639c621ec4c34fddef355e99
PLIST=libplist-2.6.0;   PLIST_URL=https://github.com/libimobiledevice/libplist/releases/download/2.6.0/$PLIST.tar.bz2
PLIST_SHA=67be9ee3169366589c92dc7c22809b90f51911dd9de22520c39c9a64fb047c9c
FFMPEG=ffmpeg-7.1.1;    FFMPEG_URL=https://ffmpeg.org/releases/$FFMPEG.tar.xz
FFMPEG_SHA=733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1

get_source() {   # name url sha
    f=$work/dl/$(basename "$2")
    if [ ! -s "$f" ]; then curl -fsSL --retry 3 -o "$f.part" "$2"; mv "$f.part" "$f"; fi
    got=$(sha256sum "$f" | cut -d' ' -f1)
    if [ -n "$3" ] && [ "$got" != "$3" ]; then echo "SHA256 MISMATCH $f $got" >&2; exit 1; fi
    echo "FETCHED $1 $got"
    [ -n "$3" ] || echo "UNPINNED $1: add its SHA-256 to this script" >&2
}
unpack() { [ -d "$work/src/$1" ] || tar -xf "$work/dl/$2" -C "$work/src"; }

get_source musl "$MUSL_URL" "$MUSL_SHA"
get_source openssl "$OPENSSL_URL" "$OPENSSL_SHA"
get_source plist "$PLIST_URL" "$PLIST_SHA"
get_source ffmpeg "$FFMPEG_URL" "$FFMPEG_SHA"

CPU="-marm -march=armv7-a -mfpu=neon -mfloat-abi=hard -O2"

# --- musl (static only) and its gcc wrapper ---
if [ ! -x "$root/bin/musl-gcc" ]; then
    unpack $MUSL $MUSL.tar.gz
    (cd "$work/src/$MUSL" && CFLAGS="$CPU" ./configure --target=arm-linux-gnueabihf \
        CROSS_COMPILE=arm-linux-gnueabihf- --prefix="$root" --syslibdir="$root/lib" --disable-shared \
        && make -j"$jobs" && make install)
fi
# musl-gcc uses only musl's headers; OpenSSL and FFmpeg also need the kernel UAPI headers.
for d in linux asm asm-generic mtd; do
    [ -d "$root/include/$d" ] || cp -r "/usr/arm-linux-gnueabihf/include/$d" "$root/include/$d"
done
CC="$root/bin/musl-gcc"
export REALGCC=arm-linux-gnueabihf-gcc

# --- OpenSSL: libcrypto only (UxPlay uses EVP/AES/SHA/ed25519/x25519/RAND) ---
if [ ! -f "$root/lib/libcrypto.a" ]; then
    unpack $OPENSSL $OPENSSL.tar.gz
    (cd "$work/src/$OPENSSL" && CC="$CC" AR=arm-linux-gnueabihf-ar RANLIB=arm-linux-gnueabihf-ranlib \
        ./Configure linux-armv4 no-shared no-tests no-apps no-docs no-engine no-dso no-async \
        no-ui-console no-afalgeng -static $CPU --prefix="$root" --libdir=lib \
        && make -j"$jobs" build_libs && make install_dev)
fi

# --- libplist: plain C core compiled directly (its configure wants a C++ compiler) ---
if [ ! -f "$root/lib/libplist-2.0.a" ]; then
    unpack $PLIST $PLIST.tar.bz2
    p=$work/src/$PLIST
    mkdir -p "$p/static"
    cat > "$p/static/config.h" <<'EOF'
#define HAVE_STRNDUP 1
#define HAVE_STRDUP 1
#define HAVE_GMTIME_R 1
#define HAVE_LOCALTIME_R 1
#define HAVE_TIMEGM 1
#define HAVE_STRPTIME 1
#define HAVE_VASPRINTF 1
#define HAVE_ASPRINTF 1
#define PACKAGE_VERSION "2.6.0"
#define PACKAGE_STRING "libplist 2.6.0"
EOF
    objs=""
    for c in "$p"/src/*.c "$p"/libcnary/*.c; do
        o=$p/static/$(basename "$c" .c).o
        "$CC" $CPU -std=gnu11 -DHAVE_CONFIG_H -D_GNU_SOURCE -I"$p/static" -I"$p/include" -I"$p/src" \
            -I"$p/libcnary/include" -c "$c" -o "$o"
        objs="$objs $o"
    done
    arm-linux-gnueabihf-ar rcs "$root/lib/libplist-2.0.a" $objs
    mkdir -p "$root/include/plist"
    cp "$p"/include/plist/*.h "$root/include/plist/"
fi

# --- FFmpeg: AAC (incl. AAC-ELD) and ALAC decoders, AC-3 encoder, resampler. LGPL. ---
if [ ! -f "$root/lib/libavcodec.a" ]; then
    unpack $FFMPEG $FFMPEG.tar.xz
    (cd "$work/src/$FFMPEG" && ./configure --prefix="$root" --enable-cross-compile --arch=arm --cpu=cortex-a15 \
        --target-os=linux --cc="$CC" --ar=arm-linux-gnueabihf-ar --ranlib=arm-linux-gnueabihf-ranlib \
        --nm=arm-linux-gnueabihf-nm --strip=arm-linux-gnueabihf-strip --extra-cflags="$CPU" \
        --enable-static --disable-shared --disable-programs --disable-doc --disable-everything \
        --disable-avformat --disable-avdevice --disable-avfilter --disable-swscale --disable-network \
        --disable-iconv --disable-autodetect --enable-swresample \
        --enable-decoder=aac,aac_latm,alac --enable-encoder=ac3 \
        && make -j"$jobs" && make install)
fi
echo "AIRPLAY_DEPS_READY $root"
