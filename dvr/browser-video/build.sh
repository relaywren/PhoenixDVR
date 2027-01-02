#!/bin/sh
# Build the standalone GPL browser-video commands; no vendor or AirPlay code.
set -eu
repo=$(cd "$(dirname "$0")/.." && pwd)
work=${1:?working directory}; out=${2:?output directory}
deps=${DEPS:?directory prepared by airplay/build-deps.sh}
mkdir -p "$work" "$out"
work=$(cd "$work" && pwd); out=$(cd "$out" && pwd)
export PATH="$deps/sysroot/bin:$PATH"
jobs=${JOBS:-4}
x264=x264-b35605ace3ddf7c1a5d67a2eb553f034aef41d55
xsha=cd71a7515b0e9a012e1ac9b1f8415bebcaf6fc97d4db32286642ac4c0fbe24f9
if [ ! -f "$work/$x264.tar.gz" ]; then
 curl -fL "https://code.videolan.org/videolan/x264/-/archive/b35605ace3ddf7c1a5d67a2eb553f034aef41d55/$x264.tar.gz" -o "$work/$x264.tar.gz"
fi
echo "$xsha  $work/$x264.tar.gz" | sha256sum -c -
echo "733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1  $deps/dl/ffmpeg-7.1.1.tar.xz" | sha256sum -c -
echo "a9a118bbe84d8764da0ea0d28b3ab3fae8477fc7e4085d90102b8596fc7c75e4  $deps/dl/musl-1.2.5.tar.gz" | sha256sum -c -
cpu="-O2 -mcpu=cortex-a15 -mfpu=neon -mfloat-abi=hard -ffile-prefix-map=$work=. -fdebug-prefix-map=$work=."
tar -xzf "$work/$x264.tar.gz" -C "$work"
mkdir -p "$work/prefix"
(cd "$work/$x264" && if [ -f config.mak ]; then make distclean; fi
 CC=musl-gcc ./configure --host=arm-linux-gnueabihf --cross-prefix=arm-linux-gnueabihf- \
 --prefix="$work/prefix" --enable-static --disable-cli --disable-opencl --bit-depth=8 \
 --extra-cflags="$cpu" && make -j"$jobs" && make install-lib-static)
tar -xJf "$deps/dl/ffmpeg-7.1.1.tar.xz" -C "$work"
(cd "$work/ffmpeg-7.1.1" && PKG_CONFIG_PATH="$work/prefix/lib/pkgconfig" ./configure \
 --enable-cross-compile --arch=arm --cpu=cortex-a15 --target-os=linux --cc=musl-gcc \
 --ar=arm-linux-gnueabihf-ar --ranlib=arm-linux-gnueabihf-ranlib --strip=arm-linux-gnueabihf-strip \
 --extra-cflags="$cpu -I$work/prefix/include" --extra-ldflags="-static -L$work/prefix/lib" \
 --pkg-config-flags=--static --enable-static --disable-shared --disable-debug --disable-doc \
 --disable-everything --disable-autodetect --disable-network --disable-iconv --disable-avdevice \
 --disable-postproc --enable-ffmpeg --enable-ffprobe --disable-ffplay --enable-gpl --enable-libx264 \
 --enable-decoder=h264,hevc,mpeg2video,aac,aac_latm,ac3,eac3,mp2,mp3 \
 --enable-parser=h264,mpegvideo,aac,aac_latm,ac3,mpegaudio --enable-demuxer=mpegts \
 --enable-bsf=extract_extradata,aac_adtstoasc,h264_mp4toannexb \
 --enable-muxer=mp4 --enable-protocol=pipe,file --enable-encoder=aac,libx264 \
 --enable-filter=field,scale,setsar,yadif,aformat,aresample,format,null,anull \
 && make -j"$jobs" ffmpeg ffprobe)
for name in ffmpeg ffprobe; do
 arm-linux-gnueabihf-strip --strip-all "$work/ffmpeg-7.1.1/$name" -o "$out/phoenix-$name"
done
cp "$work/ffmpeg-7.1.1/COPYING.GPLv2" "$out/FFmpeg-COPYING.GPLv2"
cp "$work/ffmpeg-7.1.1/COPYING.LGPLv2.1" "$out/FFmpeg-COPYING.LGPLv2.1"
cp "$work/$x264/COPYING" "$out/x264-COPYING"
tar -xOzf "$deps/dl/musl-1.2.5.tar.gz" musl-1.2.5/COPYRIGHT > "$out/musl-COPYRIGHT"
python3 -B "$repo/tools/record-browser-video-build.py" "$out"
