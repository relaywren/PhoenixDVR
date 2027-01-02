/* phoenix-airplay socket protocol, version 1.
 *
 * SPDX-License-Identifier: MIT
 * This header is deliberately MIT licensed and contains no code from UxPlay, so both the
 * GPL-3 daemon (phoenix-airplay) and the NEXUS-linked receiver (phoenix-mirror) can use it.
 * The two programs only exchange bytes over a Unix socket; neither links the other.
 *
 * Transport: a SOCK_STREAM Unix socket. The daemon listens (default
 * /tmp/phoenix-airplay.sock) and accepts one receiver at a time; a newer receiver replaces
 * an older one. Every message is a 16-byte header followed by `length` payload bytes:
 *
 *   offset 0  u8   type
 *   offset 1  u8   flags      (0; bit 0 of VIDEO_AU = contains an IDR picture)
 *   offset 2  u16  reserved   (0)
 *   offset 4  u32  length     payload bytes, at most PHX_AP_MAX_PAYLOAD
 *   offset 8  u64  time_us    media time in microseconds on the daemon's clock (0 for
 *                             control messages). Only differences are meaningful; audio and
 *                             video use the same clock, so they can be synchronised.
 * All integers are big-endian.
 *
 * Daemon -> receiver
 *   HELLO         "phoenix-airplay 1" (ASCII), sent on accept
 *   SESSION_START device name (UTF-8), '\n', device model; a sender has connected
 *   SESSION_END   (empty) the last sender connection closed
 *   VIDEO_FORMAT  u8 codec (1 = H.264), u8 0, u16 source width, u16 source height,
 *                 u16 x, u16 y, u16 width, u16 height (the picture area inside the source)
 *   VIDEO_AU      one H.264 access unit, Annex-B byte stream (00 00 00 01 start codes,
 *                 SPS/PPS in front of IDR pictures)
 *   VIDEO_STOP    (empty) screen mirroring stopped; the session (and audio) may continue
 *   AUDIO_FORMAT  u8 codec (PHX_AP_AUDIO_*), u8 channels, u16 0, u32 sample rate
 *   AUDIO_FRAME   one audio frame in that codec (AC-3 sync frame when transcoded)
 *   VOLUME        i32 sender volume in milli-dB: -30000..0, PHX_AP_VOLUME_MUTE = muted
 *   FLUSH         u8 what (1 video, 2 audio, 3 both): drop queued data (seek/pause)
 *   PIN           4 ASCII digits to show on screen, or empty to clear
 * Receiver -> daemon
 *   STOP          (empty) the viewer asked to stop: disconnect the sender
 */
#ifndef PHOENIX_AIRPLAY_PROTO_H
#define PHOENIX_AIRPLAY_PROTO_H
#include <stdint.h>

#define PHX_AP_HEADER 16
#define PHX_AP_MAX_PAYLOAD (4u * 1024u * 1024u)
#define PHX_AP_HELLO_TEXT "phoenix-airplay 1"
#define PHX_AP_DEFAULT_SOCKET "/tmp/phoenix-airplay.sock"

enum phx_ap_type {
    PHX_AP_HELLO = 0x01,
    PHX_AP_SESSION_START = 0x02,
    PHX_AP_SESSION_END = 0x03,
    PHX_AP_VIDEO_FORMAT = 0x04,
    PHX_AP_VIDEO_AU = 0x05,
    PHX_AP_VIDEO_STOP = 0x06,
    PHX_AP_AUDIO_FORMAT = 0x07,
    PHX_AP_AUDIO_FRAME = 0x08,
    PHX_AP_VOLUME = 0x09,
    PHX_AP_FLUSH = 0x0a,
    PHX_AP_PIN = 0x0b,
    PHX_AP_STOP = 0x81
};

enum phx_ap_audio_codec {
    PHX_AP_AUDIO_AC3 = 1,       /* transcoded by the daemon (default): plays on the hardware decoder */
    PHX_AP_AUDIO_ALAC = 2,      /* raw from the sender (audio=raw): AirPlay ct=2, 44.1 kHz */
    PHX_AP_AUDIO_AAC_LC = 4,    /* raw, ct=4 */
    PHX_AP_AUDIO_AAC_ELD = 8    /* raw, ct=8: screen mirroring sound, 480-sample frames */
};
#define PHX_AP_VIDEO_H264 1
#define PHX_AP_FLAG_IDR 0x01
#define PHX_AP_VOLUME_MUTE (-144000)

static inline void phx_ap_put16(unsigned char *p, uint32_t v) { p[0] = (unsigned char)(v >> 8); p[1] = (unsigned char)v; }
static inline void phx_ap_put32(unsigned char *p, uint32_t v)
{
    p[0] = (unsigned char)(v >> 24); p[1] = (unsigned char)(v >> 16); p[2] = (unsigned char)(v >> 8); p[3] = (unsigned char)v;
}
static inline void phx_ap_put64(unsigned char *p, uint64_t v) { phx_ap_put32(p, (uint32_t)(v >> 32)); phx_ap_put32(p + 4, (uint32_t)v); }
static inline uint32_t phx_ap_get16(const unsigned char *p) { return (uint32_t)p[0] << 8 | p[1]; }
static inline uint32_t phx_ap_get32(const unsigned char *p)
{
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}
static inline uint64_t phx_ap_get64(const unsigned char *p) { return (uint64_t)phx_ap_get32(p) << 32 | phx_ap_get32(p + 4); }

static inline void phx_ap_header(unsigned char *h, int type, int flags, uint32_t length, uint64_t time_us)
{
    h[0] = (unsigned char)type; h[1] = (unsigned char)flags; h[2] = h[3] = 0;
    phx_ap_put32(h + 4, length);
    phx_ap_put64(h + 8, time_us);
}
#endif
