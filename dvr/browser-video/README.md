# Browser video tools

The release includes static ARM hard-float `phoenix-ffmpeg` and `phoenix-ffprobe`
for Watch here. They use FFmpeg 7.1.1, x264 at commit
`b35605ace3ddf7c1a5d67a2eb553f034aef41d55` and musl 1.2.5. They link no vendor
libraries and do not replace the operating system's shared libraries.

Build on Linux with the ARM hard-float GCC/binutils toolchain and the musl
sysroot built by `airplay/build-deps.sh`. Run `sh browser-video/build.sh WORK OUT`
with `DEPS` pointing to that dependency directory. The script checks the source
archives, records all configure options here, strips both outputs and writes a
source/output receipt. MPEG transport-stream input, H.264/MPEG-2 video,
broadcast audio, AAC output, x264 SD conversion and fragmented MP4 are enabled.
HEVC decoding is compiled to supply the shared film-grain cleanup code required
by this FFmpeg version; the web player continues to accept H.264 and SD MPEG-2.

The combined programs are GPL-2.0-or-later (FFmpeg configured with `--enable-gpl`,
x264 GPL-2.0-or-later, musl MIT). Preserve their original notices. Each release
provides the exact FFmpeg, x264 and musl source archives alongside its source
downloads. `phoenix-browser-video-source.tar.gz` contains these build instructions,
the build script and the license texts from those archives. It is used together
with the three matching source archives; upstream URLs alone are not the release
source distribution. Both programs can be rebuilt and modified independently of
the Phoenix web application. No hardware encoder is used.
