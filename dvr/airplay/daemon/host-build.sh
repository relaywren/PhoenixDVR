#!/bin/sh
# Build phoenix-airplay for the build PC itself (x86-64 Debian, system libraries) so the
# daemon can be smoke-tested without the DVR:
#   apt-get install libssl-dev libplist-dev libavcodec-dev libswresample-dev pkg-config
#   sh airplay/daemon/host-build.sh /tmp/phoenix-airplay-host
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out=${1:-/tmp/phoenix-airplay-host}
lib=$here/uxplay-lib
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
CFLAGS="-O1 -g -Wall -DSTANDALONE -D__STDC_CONSTANT_MACROS -D__STDC_LIMIT_MACROS -DTARGET_POSIX -D_LINUX -D_REENTRANT \
 -D_LARGEFILE64_SOURCE -D_FILE_OFFSET_BITS=64 -DNOHOLD -DOPENSSL_API_COMPAT=0x10101000L -DPLIST_210 -DPLIST_230 \
 -I$lib -I$lib/playfair -I$lib/fairplay_v2 -I$lib/llhttp -I$lib/mdnsd $(pkg-config --cflags libplist-2.0 libavcodec libswresample openssl)"
objs=""
for c in "$lib"/*.c "$lib"/playfair/*.c "$lib"/fairplay_v2/*.c "$lib"/llhttp/*.c "$lib"/mdnsd/*.c "$here/phoenix-airplay.c"; do
    o=$work/$(echo "$c" | sed "s|$here/||; s|/|_|g; s|\.c\$|.o|")
    case "$c" in *phoenix-airplay.c) extra="-Wextra -Werror" ;; *) extra="-w" ;; esac
    gcc $CFLAGS $extra -c "$c" -o "$o"
    objs="$objs $o"
done
gcc -o "$out" $objs $(pkg-config --libs libplist-2.0 libavcodec libswresample libavutil libcrypto) -lpthread -lm
echo "HOST_BUILD_DONE $out"
