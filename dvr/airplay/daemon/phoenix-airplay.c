/* phoenix-airplay: AirPlay screen-mirroring receiver for the Phoenix DVR.
 *
 * SPDX-License-Identifier: GPL-3.0-or-later
 * Copyright (C) 2026 Phoenix DVR contributors
 *
 * This program is free software: you can redistribute it and/or modify it under the terms
 * of the GNU General Public License as published by the Free Software Foundation, either
 * version 3 of the License, or (at your option) any later version. It is distributed in
 * the hope that it will be useful, but WITHOUT ANY WARRANTY; see uxplay-lib/
 * LICENSE-UxPlay-GPL-3.0 for the licence text.
 *
 * It is built from UxPlay's lib/ (uxplay-lib/, see UPSTREAM.txt), which includes the GPL-3
 * playfair FairPlay code, so this program must never link NEXUS, NxClient or any vendor
 * library. It does the network side only: mDNS advertising (UxPlay's own mdnsd, no Avahi),
 * pairing, FairPlay, decryption and NTP timing. Media leaves as plain bytes over a Unix
 * socket (protocol/phoenix-airplay-proto.h) to phoenix-mirror, which owns the decoders.
 *
 * Video: H.264 access units, Annex-B, unchanged. H.265 is not advertised (the DVR shows
 * 1080p). Audio: by default the AAC-ELD (mirroring) or ALAC/AAC (audio-only) frames are
 * decoded with FFmpeg (LGPL), resampled to 48 kHz and re-encoded as 192 kbit/s AC-3, which
 * the box's hardware decoder already plays for PCM and Dolby passthrough output alike.
 * `audio=raw` sends the sender's own frames instead (for a receiver that decodes them).
 *
 *   phoenix-airplay [-c CONFIG] [-n NAME] [-d]
 *
 * CONFIG (default /run/phoenix-airplay.conf, written by the menu from Settings > AirPlay)
 * holds key=value lines:
 *   name=Phoenix DVR      advertised name
 *   pin=                  empty: no PIN; "on": random 4-digit PIN shown on screen;
 *                         four digits: that fixed PIN
 *   socket=/tmp/phoenix-airplay.sock   status=/tmp/phoenix-airplay.json
 *   keyfile=/mnt/recording-disk/phoenix-pvr/settings/airplay/airplay.pem   clients=/mnt/recording-disk/phoenix-pvr/settings/airplay/clients
 *   interface=            network interface whose MAC is the AirPlay device ID
 *   mac=                  explicit device ID (aa:bb:cc:dd:ee:ff) instead of an interface MAC
 *   width=1920 height=1080 fps=30 refresh=60   audio=ac3|raw   log=info|debug
 *   audio_delay_ms=0      sound later (+) or earlier (-) than the picture, -2000..2000
 *   latency_ms=auto buffer_ms=80 tsm=1 sync_channel=
 *                         not used here: phoenix-mirror's settings (MIRROR_* variables)
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include <dirent.h>

#include "raop.h"
#include "dnssd.h"
#include "logger.h"
#include "stream.h"
#include "../protocol/phoenix-airplay-proto.h"

#include <libavcodec/avcodec.h>
#include <libavutil/audio_fifo.h>
#include <libavutil/channel_layout.h>
#include <libavutil/frame.h>
#include <libavutil/mem.h>
#include <libavutil/samplefmt.h>
#include <libswresample/swresample.h>

#define DAEMON_VERSION "1.0"
#define AC3_RATE 48000
#define AC3_FRAME 1536
#define AC3_BITRATE 192000

/* ---- Configuration ---- */
static struct {
    char name[64], pin[8], socket_path[108], status_path[256], keyfile[256], clients_path[256], iface[32], mac[24];
    int width, height, fps, refresh, audio_raw, debug, audio_delay_ms;
} cfg = { "Phoenix DVR", "", PHX_AP_DEFAULT_SOCKET, "/tmp/phoenix-airplay.json",
          "/mnt/recording-disk/phoenix-pvr/settings/airplay/airplay.pem", "/mnt/recording-disk/phoenix-pvr/settings/airplay/clients", "", "",
          1920, 1080, 30, 60, 0, 0, 0 };

static void copy_str(char *dst, size_t cap, const char *src)
{
    size_t n = strlen(src);
    if (n >= cap) n = cap - 1;
    memcpy(dst, src, n);
    dst[n] = 0;
}

static char *trim(char *s)
{
    while (*s == ' ' || *s == '\t') s++;
    char *e = s + strlen(s);
    while (e > s && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\r' || e[-1] == '\n')) *--e = 0;
    return s;
}

static int load_config(const char *path)
{
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    char line[512];
    while (fgets(line, sizeof line, f)) {
        char *s = trim(line), *eq = strchr(s, '=');
        if (!*s || *s == '#' || !eq) continue;
        *eq = 0;
        char *k = trim(s), *v = trim(eq + 1);
        if (!strcmp(k, "name") && *v) copy_str(cfg.name, sizeof cfg.name, v);
        else if (!strcmp(k, "pin")) copy_str(cfg.pin, sizeof cfg.pin, v);
        else if (!strcmp(k, "socket") && *v) copy_str(cfg.socket_path, sizeof cfg.socket_path, v);
        else if (!strcmp(k, "status")) copy_str(cfg.status_path, sizeof cfg.status_path, v);
        else if (!strcmp(k, "keyfile")) copy_str(cfg.keyfile, sizeof cfg.keyfile, v);
        else if (!strcmp(k, "clients")) copy_str(cfg.clients_path, sizeof cfg.clients_path, v);
        else if (!strcmp(k, "interface")) copy_str(cfg.iface, sizeof cfg.iface, v);
        else if (!strcmp(k, "mac")) copy_str(cfg.mac, sizeof cfg.mac, v);
        else if (!strcmp(k, "width")) cfg.width = atoi(v);
        else if (!strcmp(k, "height")) cfg.height = atoi(v);
        else if (!strcmp(k, "fps")) cfg.fps = atoi(v);
        else if (!strcmp(k, "refresh")) cfg.refresh = atoi(v);
        else if (!strcmp(k, "audio")) cfg.audio_raw = !strcmp(v, "raw");
        else if (!strcmp(k, "log")) cfg.debug = !strcmp(v, "debug");
        else if (!strcmp(k, "audio_delay_ms")) {
            cfg.audio_delay_ms = atoi(v);
            if (cfg.audio_delay_ms < -2000) cfg.audio_delay_ms = -2000;
            if (cfg.audio_delay_ms > 2000) cfg.audio_delay_ms = 2000;
        }
        else if (!strcmp(k, "latency_ms") || !strcmp(k, "tsm") || !strcmp(k, "buffer_ms") || !strcmp(k, "sync_channel")) {}   /* phoenix-mirror's settings, not the daemon's */
        else fprintf(stderr, "AIRPLAY_CONFIG_UNKNOWN %s\n", k);
    }
    fclose(f);
    return 0;
}

/* ---- Shared state ---- */
static raop_t *raop;
static dnssd_t *dnssd;
static volatile sig_atomic_t stopping, reset_requested;
static pthread_mutex_t out_lock = PTHREAD_MUTEX_INITIALIZER;   /* client_fd and the cached state */
static int listen_fd = -1, client_fd = -1;
static int open_connections, session_active, mirroring;
static char device_name[128], device_model[64], shown_pin[8];
/* The pairing code stays on the TV until the phone is let in, a new code replaces it or
 * PIN_SHOW_US passes (the phone cancelled). It must not follow the connections: iOS closes
 * the one that asked for the code while the owner types it (1 Jan 2027 box test: prompt on
 * the phone, nothing on the TV, because the code was cleared within milliseconds). */
#define PIN_SHOW_US (90ull * 1000000ull)
static uint64_t pin_shown_at;
/* One code per pairing attempt, kept across the phone's retries: UxPlay makes a new random
 * code at every pair-pin-start and forgets it at the first pair-setup-pin. After one wrong
 * code, iOS retries at once (with the wrong code it remembers), which used up the code the
 * TV showed; the owner then typed that code on a new connection and got "no random pin
 * available" and "can't connect" (1 Jan 2027 box test). So the code shown is handed back to
 * UxPlay as a fixed code (10000 + code, which it does not forget) until it is cleared; after
 * PIN_MAX_FAILURES wrong answers a new code is made at the phone's next request. */
#define PIN_MAX_FAILURES 3
static int pin_failures;
static float current_volume = 0.0f;
static unsigned char video_format[14], audio_format[8];
static int have_video_format, have_audio_format;
static unsigned char *last_idr;
static uint32_t last_idr_len;
static uint64_t last_idr_us;

static uint64_t now_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000u + (uint64_t)ts.tv_nsec / 1000u;
}

/* UxPlay gives each frame the local time it is due (ntp_time_local, CLOCK_REALTIME ns).
 * Messages carry CLOCK_MONOTONIC us instead, so the receiver can compare them with its
 * own clock and a clock step during a session moves nothing. 0 (no sync yet) = now. */
static uint64_t media_time(uint64_t realtime_ns)
{
    if (!realtime_ns) return now_us();
    struct timespec rt, mt;
    clock_gettime(CLOCK_REALTIME, &rt);
    clock_gettime(CLOCK_MONOTONIC, &mt);
    int64_t rt_us = (int64_t)rt.tv_sec * 1000000 + rt.tv_nsec / 1000;
    int64_t mt_us = (int64_t)mt.tv_sec * 1000000 + mt.tv_nsec / 1000;
    return (uint64_t)((int64_t)(realtime_ns / 1000u) - (rt_us - mt_us));
}

/* Every 5 s while media flows: how far ahead of its due time each stream arrives, in ms
 * (min/avg/max; negative = late). Tells A/V-sync problems on the sender side apart from
 * those in the receiver. */
static struct { long n; int64_t sum, min, max; } timing[2];
static uint64_t timing_since;
static long audio_shifts, audio_restarts, audio_gaps, bad_times;   /* see audio_transcode, media_time_checked */

static void timing_add(int which, uint64_t due_us)
{
    uint64_t now = now_us();
    int64_t early = ((int64_t)due_us - (int64_t)now) / 1000;
    if (!timing[which].n || early < timing[which].min) timing[which].min = early;
    if (!timing[which].n || early > timing[which].max) timing[which].max = early;
    timing[which].sum += early;
    timing[which].n++;
    if (!timing_since) timing_since = now;
    if (now - timing_since >= 5000000u) {
        fprintf(stderr, "AIRPLAY_TIMING VIDEO_EARLY_MS=%lld/%lld/%lld N=%ld AUDIO_EARLY_MS=%lld/%lld/%lld N=%ld AUDIO_DELAY_MS=%d"
                " AUDIO_SHIFTS=%ld AUDIO_GAPS=%ld AUDIO_RESTARTS=%ld BAD_TIMES=%ld\n",
                (long long)timing[0].min, (long long)(timing[0].n ? timing[0].sum / timing[0].n : 0), (long long)timing[0].max,
                timing[0].n, (long long)timing[1].min, (long long)(timing[1].n ? timing[1].sum / timing[1].n : 0),
                (long long)timing[1].max, timing[1].n, cfg.audio_delay_ms, audio_shifts, audio_gaps, audio_restarts, bad_times);
        memset(timing, 0, sizeof timing);
        timing_since = now;
    }
}

/* A due time more than 3 s from now: the phone's clock is not synced yet (the first audio
 * packet of a session came stamped hours off in the 31 Dec log). */
static int bad_time(uint64_t t_us, const char *what)
{
    int64_t off = (int64_t)t_us - (int64_t)now_us();
    if (off <= 3000000 && off >= -3000000) return 0;
    if (!bad_times++ || !(bad_times % 100))
        fprintf(stderr, "AIRPLAY_BAD_TIME %s OFF_MS=%lld COUNT=%ld\n", what, (long long)(off / 1000), bad_times);
    return 1;
}

static void json_string(FILE *f, const char *s)
{
    fputc('"', f);
    for (; *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') fprintf(f, "\\%c", c);
        else if (c < 0x20) fprintf(f, "\\u%04x", c);
        else fputc(c, f);
    }
    fputc('"', f);
}

/* /tmp/phoenix-airplay.json, for the menu: {"state":"idle|connected|mirroring","device":..,"pin":..} */
static void write_status(void)
{
    if (!cfg.status_path[0]) return;
    char tmp[300];
    snprintf(tmp, sizeof tmp, "%s.new", cfg.status_path);
    FILE *f = fopen(tmp, "w");
    if (!f) return;
    fprintf(f, "{\"version\":1,\"name\":");
    json_string(f, cfg.name);
    fprintf(f, ",\"state\":\"%s\",\"device\":", mirroring ? "mirroring" : session_active ? "connected" : "idle");
    json_string(f, session_active ? device_name : "");
    fprintf(f, ",\"pin\":");
    json_string(f, shown_pin);
    fprintf(f, ",\"receiver\":%d,\"pid\":%d}\n", client_fd >= 0, (int)getpid());
    fclose(f);
    rename(tmp, cfg.status_path);
}

/* ---- Socket output ---- */
static int write_all(int fd, const unsigned char *p, size_t n)
{
    while (n) {
        ssize_t w = send(fd, p, n, MSG_NOSIGNAL);
        if (w > 0) { p += w; n -= (size_t)w; continue; }
        if (w < 0 && errno == EINTR) continue;
        if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            struct pollfd pfd = { fd, POLLOUT, 0 };
            if (poll(&pfd, 1, 500) > 0) continue;   /* a stalled receiver costs at most 0.5 s */
        }
        return -1;
    }
    return 0;
}

static void drop_client_locked(const char *why)
{
    if (client_fd < 0) return;
    fprintf(stderr, "AIRPLAY_RECEIVER_LOST WHY=%s\n", why);
    close(client_fd);
    client_fd = -1;
}

static void send_locked(int type, int flags, uint64_t t, const void *payload, uint32_t len)
{
    unsigned char h[PHX_AP_HEADER];
    if (client_fd < 0) return;
    phx_ap_header(h, type, flags, len, t);
    if (write_all(client_fd, h, sizeof h) || (len && write_all(client_fd, payload, len))) drop_client_locked("write");
}

static void send_msg(int type, int flags, uint64_t t, const void *payload, uint32_t len)
{
    pthread_mutex_lock(&out_lock);
    send_locked(type, flags, t, payload, len);
    pthread_mutex_unlock(&out_lock);
}

static void send_volume_locked(void)
{
    unsigned char v[4];
    int32_t mdb = current_volume <= -144.0f ? PHX_AP_VOLUME_MUTE : (int32_t)(current_volume * 1000.0f);
    phx_ap_put32(v, (uint32_t)mdb);
    send_locked(PHX_AP_VOLUME, 0, 0, v, 4);
}

static void send_session_start_locked(void)
{
    char text[200];
    int n = snprintf(text, sizeof text, "%s\n%s", device_name[0] ? device_name : "AirPlay device", device_model);
    send_locked(PHX_AP_SESSION_START, 0, 0, text, (uint32_t)(n < (int)sizeof text ? n : (int)sizeof text - 1));
}

static void session_begin(void)
{
    pthread_mutex_lock(&out_lock);
    if (!session_active) {
        session_active = 1;
        fprintf(stderr, "AIRPLAY_SESSION_START DEVICE=\"%s\" MODEL=\"%s\"\n", device_name, device_model);
        send_session_start_locked();
        send_volume_locked();
    }
    pthread_mutex_unlock(&out_lock);
    write_status();
}

static void session_end(void)
{
    pthread_mutex_lock(&out_lock);
    if (session_active) {
        fprintf(stderr, "AIRPLAY_SESSION_END DEVICE=\"%s\"\n", device_name);
        send_locked(PHX_AP_SESSION_END, 0, 0, NULL, 0);
    }
    session_active = mirroring = 0;
    have_video_format = have_audio_format = 0;
    free(last_idr); last_idr = NULL; last_idr_len = 0;
    device_name[0] = device_model[0] = 0;
    pthread_mutex_unlock(&out_lock);
    write_status();
}

/* Take the pairing code off the TV. why: paired, expired or stopping. */
static void pin_clear(const char *why)
{
    pthread_mutex_lock(&out_lock);
    int had = shown_pin[0] != 0;
    shown_pin[0] = 0;
    pin_shown_at = 0;
    pin_failures = 0;
    if (raop && !strcmp(cfg.pin, "on")) raop_set_plist(raop, "pin", 0);   /* next request: new code */
    if (had) send_locked(PHX_AP_PIN, 0, 0, "", 0);
    pthread_mutex_unlock(&out_lock);
    if (had) {
        fprintf(stderr, "AIRPLAY_PIN_CLEARED WHY=%s\n", why);
        write_status();
    }
}

/* ---- Audio: decode the sender's frames, resample to 48 kHz, encode AC-3 ---- */
static pthread_mutex_t audio_lock = PTHREAD_MUTEX_INITIALIZER;
static struct {
    int ct;                       /* AirPlay compression type: 2 ALAC, 4 AAC-LC, 8 AAC-ELD */
    AVCodecContext *dec, *enc;
    SwrContext *swr;
    AVAudioFifo *fifo;
    AVFrame *in, *out;
    AVPacket *pkt, *opkt;
    uint64_t base_us;             /* time of sample 0 of the current timeline */
    int64_t samples_out;          /* samples handed to the encoder since base_us */
    int64_t samples_in;           /* samples written to the fifo since base_us */
    int primed;
    uint8_t **conv;
    int conv_cap;
} ax;

static void audio_free(void)
{
    avcodec_free_context(&ax.dec);
    avcodec_free_context(&ax.enc);
    swr_free(&ax.swr);
    if (ax.fifo) av_audio_fifo_free(ax.fifo);
    ax.fifo = NULL;
    av_frame_free(&ax.in);
    av_frame_free(&ax.out);
    av_packet_free(&ax.pkt);
    av_packet_free(&ax.opkt);
    if (ax.conv) { av_freep(&ax.conv[0]); av_freep(&ax.conv); }
    ax.conv_cap = 0;
    ax.ct = 0;
    ax.primed = 0;
}

static int audio_open(int ct)
{
    static const uint8_t eld[] = { 0xf8, 0xe8, 0x50, 0x00 };   /* AAC-ELD 44.1 kHz stereo, 480 */
    static const uint8_t lc[] = { 0x12, 0x10 };                 /* AAC-LC 44.1 kHz stereo */
    static const uint8_t alac[] = {                             /* ALAC 44100/16/2, 352 */
        0x00, 0x00, 0x00, 0x24, 0x61, 0x6c, 0x61, 0x63, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x60,
        0x00, 0x10, 0x28, 0x0a, 0x0e, 0x02, 0x00, 0xff, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0xac, 0x44 };
    const uint8_t *extra = ct == 2 ? alac : ct == 4 ? lc : eld;
    size_t extra_n = ct == 2 ? sizeof alac : ct == 4 ? sizeof lc : sizeof eld;
    AVChannelLayout stereo = AV_CHANNEL_LAYOUT_STEREO;
    audio_free();
    const AVCodec *dc = avcodec_find_decoder(ct == 2 ? AV_CODEC_ID_ALAC : AV_CODEC_ID_AAC);
    const AVCodec *ec = avcodec_find_encoder(AV_CODEC_ID_AC3);
    if (!dc || !ec) return -1;
    ax.dec = avcodec_alloc_context3(dc);
    ax.enc = avcodec_alloc_context3(ec);
    if (!ax.dec || !ax.enc) return -2;
    ax.dec->sample_rate = 44100;
    av_channel_layout_copy(&ax.dec->ch_layout, &stereo);
    ax.dec->extradata = av_mallocz(extra_n + AV_INPUT_BUFFER_PADDING_SIZE);
    if (!ax.dec->extradata) return -3;
    memcpy(ax.dec->extradata, extra, extra_n);
    ax.dec->extradata_size = (int)extra_n;
    if (avcodec_open2(ax.dec, dc, NULL) < 0) return -4;
    ax.enc->sample_fmt = AV_SAMPLE_FMT_FLTP;
    ax.enc->sample_rate = AC3_RATE;
    ax.enc->bit_rate = AC3_BITRATE;
    ax.enc->time_base = (AVRational){ 1, AC3_RATE };
    av_channel_layout_copy(&ax.enc->ch_layout, &stereo);
    if (avcodec_open2(ax.enc, ec, NULL) < 0) return -5;
    ax.fifo = av_audio_fifo_alloc(AV_SAMPLE_FMT_FLTP, 2, AC3_FRAME * 4);
    ax.in = av_frame_alloc();
    ax.out = av_frame_alloc();
    ax.pkt = av_packet_alloc();
    ax.opkt = av_packet_alloc();
    if (!ax.fifo || !ax.in || !ax.out || !ax.pkt || !ax.opkt) return -6;
    ax.ct = ct;
    return 0;
}

static void audio_encode_ready(void)
{
    while (av_audio_fifo_size(ax.fifo) >= AC3_FRAME) {
        av_frame_unref(ax.out);
        ax.out->nb_samples = AC3_FRAME;
        ax.out->format = AV_SAMPLE_FMT_FLTP;
        ax.out->sample_rate = AC3_RATE;
        av_channel_layout_copy(&ax.out->ch_layout, &ax.enc->ch_layout);
        if (av_frame_get_buffer(ax.out, 0) < 0) return;
        if (av_audio_fifo_read(ax.fifo, (void **)ax.out->data, AC3_FRAME) < AC3_FRAME) return;
        ax.out->pts = ax.samples_out;
        ax.samples_out += AC3_FRAME;
        if (avcodec_send_frame(ax.enc, ax.out) < 0) return;
        while (avcodec_receive_packet(ax.enc, ax.opkt) == 0) {
            uint64_t t = (uint64_t)((int64_t)ax.base_us + (int64_t)ax.opkt->pts * 1000000 / AC3_RATE);
            send_msg(PHX_AP_AUDIO_FRAME, 0, t, ax.opkt->data, (uint32_t)ax.opkt->size);
            av_packet_unref(ax.opkt);
        }
    }
}

static void audio_transcode(const unsigned char *data, int len, uint64_t t_us)
{
    if (!ax.dec) return;
    ax.pkt->data = (uint8_t *)data;
    ax.pkt->size = len;
    if (avcodec_send_packet(ax.dec, ax.pkt) < 0) return;
    while (avcodec_receive_frame(ax.dec, ax.in) == 0) {
        if (!ax.swr) {
            if (swr_alloc_set_opts2(&ax.swr, &ax.enc->ch_layout, AV_SAMPLE_FMT_FLTP, AC3_RATE,
                                    &ax.in->ch_layout, (enum AVSampleFormat)ax.in->format, ax.in->sample_rate, 0, NULL) < 0
                || swr_init(ax.swr) < 0) {
                fprintf(stderr, "AIRPLAY_AUDIO_RESAMPLER_FAILED\n");
                swr_free(&ax.swr);
                av_frame_unref(ax.in);
                return;
            }
        }
        int need = swr_get_out_samples(ax.swr, ax.in->nb_samples);
        if (need > ax.conv_cap) {
            if (ax.conv) { av_freep(&ax.conv[0]); av_freep(&ax.conv); }
            if (av_samples_alloc_array_and_samples(&ax.conv, NULL, 2, need, AV_SAMPLE_FMT_FLTP, 0) < 0) { ax.conv_cap = 0; return; }
            ax.conv_cap = need;
        }
        int got = swr_convert(ax.swr, ax.conv, need, (const uint8_t **)ax.in->extended_data, ax.in->nb_samples);
        /* Each packet's own time is checked against the sample count. The phone stops
         * sending during silence; after such a gap the timeline moves forward but keeps the
         * encoder and the unfinished frame, so the last sound before the pause still plays,
         * just ahead of the next (31 Dec log: 43 restarts in a few minutes, each dropping
         * up to 32 ms, which could clip a word). Small differences (clock drift) shift the
         * timeline too; only a jump backwards restarts it. Silence is not filled in: by the
         * time the next packet shows the gap, frames for it would already be late. */
        int64_t drift = ax.primed ? (int64_t)t_us - ((int64_t)ax.base_us + ax.samples_in * 1000000 / AC3_RATE) : 0;
        if (!ax.primed || drift < -200000) {
            if (ax.primed) audio_restarts++;
            av_audio_fifo_reset(ax.fifo);
            ax.base_us = t_us;
            ax.samples_out = ax.samples_in = 0;
            ax.primed = 1;
        } else if (drift > 20000 || drift < -20000) {
            ax.base_us = (uint64_t)((int64_t)ax.base_us + drift);
            if (drift > 200000) audio_gaps++; else audio_shifts++;
        }
        if (got > 0) { ax.samples_in += got; t_us += (uint64_t)got * 1000000u / AC3_RATE; }   /* next frame of this packet */
        if (got > 0 && av_audio_fifo_write(ax.fifo, (void **)ax.conv, got) < got) ax.primed = 0;
        av_frame_unref(ax.in);
        audio_encode_ready();
    }
}

/* ---- Paired clients (PIN mode): one line per phone, "base64 key<TAB>name<TAB>model"
 * (earlier lines hold the key alone). The menu counts and forgets them; the file is read
 * at every connection, so a forgotten phone is asked for a code at once. */
static bool check_register(void *cls, const char *pk)
{
    (void)cls;
    FILE *f = cfg.clients_path[0] ? fopen(cfg.clients_path, "r") : NULL;
    char line[512];
    bool ok = false;
    while (f && !ok && fgets(line, sizeof line, f)) {
        char *tab = strchr(line, '\t');
        if (tab) *tab = 0;
        ok = !strcmp(trim(line), pk);
    }
    if (f) fclose(f);
    return ok;
}

static void register_client(void *cls, const char *device_id, const char *pk, const char *name)
{
    (void)cls;
    if (!cfg.clients_path[0] || check_register(NULL, pk)) return;
    char label[2][96];
    const char *from[2] = { name ? name : "", device_model };
    for (int i = 0; i < 2; i++) {   /* one line per phone: no tabs or line breaks in the labels */
        copy_str(label[i], sizeof label[i], from[i]);
        for (char *c = label[i]; *c; c++) if ((unsigned char)*c < 0x20 || *c == 0x7f) *c = ' ';
    }
    FILE *f = fopen(cfg.clients_path, "a");
    if (f) { fprintf(f, "%s\t%s\t%s\n", pk, label[0], label[1]); fclose(f); }
    fprintf(stderr, "AIRPLAY_CLIENT_REGISTERED ID=%s NAME=\"%s\"\n", device_id ? device_id : "", name ? name : "");
}

/* ---- RAOP callbacks ---- */
static void conn_init(void *cls) { (void)cls; open_connections++; }
static void conn_destroy(void *cls)
{
    (void)cls;
    if (--open_connections <= 0) { open_connections = 0; session_end(); }
}
static void conn_reset(void *cls, int reason)
{
    (void)cls;
    fprintf(stderr, "AIRPLAY_CONNECTION_RESET REASON=%d\n", reason);
    reset_requested = 1;
}
static void conn_feedback(void *cls) { (void)cls; }

static void report_client_request(void *cls, char *deviceid, char *model, char *name, bool *admit)
{
    (void)cls;
    *admit = true;
    pthread_mutex_lock(&out_lock);
    copy_str(device_name, sizeof device_name, name ? name : "");
    copy_str(device_model, sizeof device_model, model ? model : "");
    pthread_mutex_unlock(&out_lock);
    fprintf(stderr, "AIRPLAY_CLIENT DEVICE=\"%s\" MODEL=\"%s\" ID=%s\n", name ? name : "", model ? model : "", deviceid ? deviceid : "-");
    pin_clear("paired");   /* SETUP comes only after a completed (PIN) pair-verify */
    session_begin();
}

static int video_set_codec_and_size(void *cls, video_codec_t codec, unsigned short ws, unsigned short hs,
                                    unsigned short x, unsigned short y, unsigned short w, unsigned short h)
{
    (void)cls;
    fprintf(stderr, "AIRPLAY_VIDEO_FORMAT CODEC=%s SOURCE=%ux%u AREA=%u,%u,%ux%u\n",
            codec == VIDEO_CODEC_H265 ? "h265" : "h264", ws, hs, x, y, w, h);
    if (codec == VIDEO_CODEC_H265) return -1;   /* never advertised */
    session_begin();
    pthread_mutex_lock(&out_lock);
    unsigned char *p = video_format;
    p[0] = PHX_AP_VIDEO_H264; p[1] = 0;
    phx_ap_put16(p + 2, ws); phx_ap_put16(p + 4, hs); phx_ap_put16(p + 6, x); phx_ap_put16(p + 8, y);
    phx_ap_put16(p + 10, w); phx_ap_put16(p + 12, h);
    have_video_format = 1;
    send_locked(PHX_AP_VIDEO_FORMAT, 0, 0, video_format, sizeof video_format);
    pthread_mutex_unlock(&out_lock);
    return 0;
}

static int has_idr(const unsigned char *d, int n)
{
    for (int i = 0; i + 4 < n; i++)
        if (d[i] == 0 && d[i + 1] == 0 && d[i + 2] == 1 && (d[i + 3] & 0x1f) == 5) return 1;
    return 0;
}

static void video_process(void *cls, raop_ntp_t *ntp, video_decode_struct *data)
{
    (void)cls; (void)ntp;
    if (data->is_h265 || data->data_len <= 0) return;
    uint64_t t = media_time(data->ntp_time_local);
    if (bad_time(t, "VIDEO")) t = now_us();
    int idr = has_idr(data->data, data->data_len);
    if (!mirroring) { mirroring = 1; session_begin(); write_status(); }
    pthread_mutex_lock(&out_lock);
    timing_add(0, t);
    if (idr) {   /* kept so a receiver that (re)connects mid-session can start at once */
        unsigned char *copy = realloc(last_idr, (size_t)data->data_len);
        if (copy) { last_idr = copy; memcpy(last_idr, data->data, (size_t)data->data_len); last_idr_len = (uint32_t)data->data_len; last_idr_us = t; }
    }
    send_locked(PHX_AP_VIDEO_AU, idr ? PHX_AP_FLAG_IDR : 0, t, data->data, (uint32_t)data->data_len);
    pthread_mutex_unlock(&out_lock);
}

static void video_reset(void *cls, reset_type_t type)
{
    (void)cls;
    fprintf(stderr, "AIRPLAY_VIDEO_RESET TYPE=%d\n", (int)type);
    if (type == RESET_TYPE_ON_VIDEO_PLAY) return;
    mirroring = 0;
    pthread_mutex_lock(&out_lock);
    free(last_idr); last_idr = NULL; last_idr_len = 0;
    have_video_format = 0;
    send_locked(PHX_AP_VIDEO_STOP, 0, 0, NULL, 0);
    pthread_mutex_unlock(&out_lock);
    write_status();
}

static void audio_get_format(void *cls, unsigned char *ct, unsigned short *spf, bool *using_screen, bool *is_media,
                             uint64_t *format)
{
    (void)cls;
    fprintf(stderr, "AIRPLAY_AUDIO_FORMAT CT=%d SPF=%d SCREEN=%d MEDIA=%d FORMAT=0x%llx\n", *ct, *spf, *using_screen,
            *is_media, (unsigned long long)*format);
    session_begin();
    unsigned char codec = cfg.audio_raw ? (unsigned char)(*ct == 2 ? PHX_AP_AUDIO_ALAC : *ct == 4 ? PHX_AP_AUDIO_AAC_LC
                                                           : PHX_AP_AUDIO_AAC_ELD) : PHX_AP_AUDIO_AC3;
    if (!cfg.audio_raw) {
        pthread_mutex_lock(&audio_lock);
        int rc = audio_open(*ct);
        pthread_mutex_unlock(&audio_lock);
        if (rc) fprintf(stderr, "AIRPLAY_AUDIO_CODEC_FAILED CT=%d RC=%d\n", *ct, rc);
    }
    pthread_mutex_lock(&out_lock);
    audio_format[0] = codec; audio_format[1] = 2; audio_format[2] = audio_format[3] = 0;
    phx_ap_put32(audio_format + 4, cfg.audio_raw ? 44100 : AC3_RATE);
    have_audio_format = 1;
    send_locked(PHX_AP_AUDIO_FORMAT, 0, 0, audio_format, sizeof audio_format);
    pthread_mutex_unlock(&out_lock);
}

static void audio_process(void *cls, raop_ntp_t *ntp, audio_decode_struct *data)
{
    (void)cls; (void)ntp;
    if (data->data_len <= 0) return;
    /* audio_delay_ms (airplay.conf) moves sound later (+) or earlier (-) against the picture. */
    uint64_t t = media_time(data->ntp_time_local);
    if (bad_time(t, "AUDIO")) return;
    t += (uint64_t)((int64_t)cfg.audio_delay_ms * 1000);
    pthread_mutex_lock(&out_lock);
    timing_add(1, t);
    pthread_mutex_unlock(&out_lock);
    if (cfg.audio_raw) { send_msg(PHX_AP_AUDIO_FRAME, 0, t, data->data, (uint32_t)data->data_len); return; }
    pthread_mutex_lock(&audio_lock);
    audio_transcode(data->data, data->data_len, t);
    pthread_mutex_unlock(&audio_lock);
}

static void audio_flush(void *cls)
{
    (void)cls;
    pthread_mutex_lock(&audio_lock);
    if (ax.fifo) av_audio_fifo_reset(ax.fifo);
    if (ax.dec) avcodec_flush_buffers(ax.dec);
    ax.primed = 0;
    pthread_mutex_unlock(&audio_lock);
    unsigned char what = 2;
    send_msg(PHX_AP_FLUSH, 0, 0, &what, 1);
}

static void video_flush(void *cls) { (void)cls; unsigned char what = 1; send_msg(PHX_AP_FLUSH, 0, 0, &what, 1); }
static double audio_set_client_volume(void *cls) { (void)cls; return current_volume; }
static void audio_set_volume(void *cls, float volume)
{
    (void)cls;
    current_volume = volume < -30.0f && volume > -144.0f ? -30.0f : volume > 0.0f ? 0.0f : volume;
    fprintf(stderr, "AIRPLAY_VOLUME DB=%.1f\n", (double)current_volume);
    pthread_mutex_lock(&out_lock);
    send_volume_locked();
    pthread_mutex_unlock(&out_lock);
}

static void display_pin(void *cls, char *pin)
{
    (void)cls;
    pthread_mutex_lock(&out_lock);
    copy_str(shown_pin, sizeof shown_pin, pin ? pin : "");
    if (strlen(shown_pin) > 4) shown_pin[4] = 0;   /* password mode passes "1234" + NUL + device id */
    int same = shown_pin[0] && pin_shown_at;   /* the phone asked again for the code it has */
    pin_shown_at = shown_pin[0] ? now_us() : 0;
    if (!same) pin_failures = 0;
    if (shown_pin[0] && !strcmp(cfg.pin, "on")) raop_set_plist(raop, "pin", 10000 + atoi(shown_pin));
    send_locked(PHX_AP_PIN, 0, 0, shown_pin, (uint32_t)strlen(shown_pin));
    pthread_mutex_unlock(&out_lock);
    fprintf(stderr, "AIRPLAY_PIN %s\n", shown_pin);
    write_status();
}

static const char *passwd(void *cls, int *len)
{
    (void)cls;
    *len = cfg.pin[0] ? -2 : 0;   /* -2: the on-screen PIN replaces a password */
    return NULL;
}

static void noop_cls(void *cls) { (void)cls; }
static void noop_buffer(void *cls, const void *b, int n) { (void)cls; (void)b; (void)n; }
static void noop_progress(void *cls, uint32_t *a, uint32_t *b, uint32_t *c) { (void)cls; (void)a; (void)b; (void)c; }
static void noop_dacp(void *cls, const char *a, const char *b) { (void)cls; (void)a; (void)b; }
static void noop_running(void *cls, bool on) { (void)cls; (void)on; }

static void log_callback(void *cls, int level, const char *msg)
{
    (void)cls;
    if (level <= LOGGER_INFO || cfg.debug) fprintf(stderr, "UXPLAY[%d] %s\n", level, msg);
    /* UxPlay reports a wrong code only in its log: count them for the code on the TV. */
    if (shown_pin[0] && (strstr(msg, "client proof not validated") || strstr(msg, "pair-pin-setup (step 3): client authentication failed"))) {
        if (++pin_failures >= PIN_MAX_FAILURES) pin_clear("wrong-codes");
        else fprintf(stderr, "AIRPLAY_PIN_WRONG COUNT=%d OF=%d\n", pin_failures, PIN_MAX_FAILURES);
    }
}

/* ---- Receiver socket ---- */
static int open_listener(void)
{
    struct sockaddr_un a;
    memset(&a, 0, sizeof a);
    a.sun_family = AF_UNIX;
    copy_str(a.sun_path, sizeof a.sun_path, cfg.socket_path);
    unlink(cfg.socket_path);
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    if (bind(fd, (struct sockaddr *)&a, sizeof a) || listen(fd, 2)) { close(fd); return -1; }
    chmod(cfg.socket_path, 0600);
    return fd;
}

static void accept_receiver(void)
{
    int fd = accept4(listen_fd, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
    if (fd < 0) return;
    int buf = 2 * 1024 * 1024;
    setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &buf, sizeof buf);
    pthread_mutex_lock(&out_lock);
    drop_client_locked("replaced");
    client_fd = fd;
    fprintf(stderr, "AIRPLAY_RECEIVER_CONNECTED\n");
    send_locked(PHX_AP_HELLO, 0, 0, PHX_AP_HELLO_TEXT, (uint32_t)strlen(PHX_AP_HELLO_TEXT));
    if (session_active) {   /* catch a late receiver up with the session so far */
        send_session_start_locked();
        send_volume_locked();
        if (shown_pin[0]) send_locked(PHX_AP_PIN, 0, 0, shown_pin, (uint32_t)strlen(shown_pin));
        if (have_video_format) send_locked(PHX_AP_VIDEO_FORMAT, 0, 0, video_format, sizeof video_format);
        if (have_audio_format) send_locked(PHX_AP_AUDIO_FORMAT, 0, 0, audio_format, sizeof audio_format);
        if (last_idr) send_locked(PHX_AP_VIDEO_AU, PHX_AP_FLAG_IDR, last_idr_us, last_idr, last_idr_len);
    }
    pthread_mutex_unlock(&out_lock);
    write_status();
}

/* Read receiver messages; only STOP is defined. */
static void read_receiver(void)
{
    static unsigned char hdr[PHX_AP_HEADER];
    static size_t have;
    pthread_mutex_lock(&out_lock);
    int fd = client_fd;
    pthread_mutex_unlock(&out_lock);
    if (fd < 0) return;
    for (;;) {
        ssize_t r = recv(fd, hdr + have, sizeof hdr - have, MSG_DONTWAIT);
        if (r == 0 || (r < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) {
            pthread_mutex_lock(&out_lock);
            if (client_fd == fd) drop_client_locked("closed");
            pthread_mutex_unlock(&out_lock);
            have = 0;
            write_status();
            return;
        }
        if (r < 0) return;
        have += (size_t)r;
        if (have < sizeof hdr) continue;
        have = 0;
        if (hdr[0] == PHX_AP_STOP) {
            fprintf(stderr, "AIRPLAY_STOP_REQUESTED\n");
            reset_requested = 2;
        }
        /* payloads are not defined for receiver messages; a bad length closes the link */
        if (phx_ap_get32(hdr + 4)) {
            pthread_mutex_lock(&out_lock);
            if (client_fd == fd) drop_client_locked("protocol");
            pthread_mutex_unlock(&out_lock);
            return;
        }
    }
}

/* ---- Device identity ---- */
static int read_mac(char *text, size_t cap, unsigned char mac[6])
{
    const char *names[] = { cfg.iface, "eth0", "wlan0", NULL };
    char path[300], line[64];
    DIR *dir = NULL;
    struct dirent *e = NULL;
    unsigned v[6];
    if (cfg.mac[0] && sscanf(cfg.mac, "%x:%x:%x:%x:%x:%x", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]) == 6) {
        for (int k = 0; k < 6; k++) mac[k] = (unsigned char)v[k];
        snprintf(text, cap, "%02x:%02x:%02x:%02x:%02x:%02x", v[0], v[1], v[2], v[3], v[4], v[5]);
        return 0;
    }
    for (int i = 0;; i++) {
        const char *n = NULL;
        if (i < 3) { n = names[i]; if (!n || !n[0]) continue; }
        else {
            if (!dir && !(dir = opendir("/sys/class/net"))) break;
            if (!(e = readdir(dir))) break;
            n = e->d_name;
            if (n[0] == '.' || !strcmp(n, "lo")) continue;
        }
        snprintf(path, sizeof path, "/sys/class/net/%s/address", n);
        FILE *f = fopen(path, "r");
        if (!f) continue;
        int ok = fgets(line, sizeof line, f) != NULL;
        fclose(f);
        if (ok && sscanf(line, "%x:%x:%x:%x:%x:%x", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]) == 6 && (v[0] | v[1] | v[2] | v[3] | v[4] | v[5])) {
            for (int k = 0; k < 6; k++) mac[k] = (unsigned char)v[k];
            snprintf(text, cap, "%02x:%02x:%02x:%02x:%02x:%02x", v[0], v[1], v[2], v[3], v[4], v[5]);
            fprintf(stderr, "AIRPLAY_DEVICE_ID IFACE=%s\n", n);
            if (dir) closedir(dir);
            return 0;
        }
    }
    if (dir) closedir(dir);
    return -1;
}

/* Features as UxPlay sets them for mirroring + audio with HLS and H.265 off. */
static void set_features(void)
{
    static const signed char bits[] = {
        0, 0, 1, 1, 2, 1, 3, 0, 4, 0, 5, 1, 6, 1, 7, 1, 8, 0, 9, 1, 10, 1, 11, 1, 12, 1, 13, 1, 14, 1, 15, 1,
        16, 1, 17, 1, 18, 1, 19, 1, 20, 1, 21, 1, 22, 1, 23, 0, 24, 0, 25, 1, 26, 0, 28, 1, 29, 0, 30, 1, 31, 0,
        32, 0, 33, 0, 34, 0, 35, 0, 36, 0, 37, 0, 38, 0, 39, 0, 40, 0, 41, 0, 42, 0, 43, 0, 44, 0, 45, 0,
        46, 0, 47, 0, 48, 0, 49, 0, 50, 0, 51, 0, 52, 0, 53, 0, 54, 0, 55, 0, 56, 0, 57, 0, 58, 0, 59, 0,
        60, 0, 61, 0 };
    for (size_t i = 0; i + 1 < sizeof bits; i += 2) dnssd_set_airplay_features(dnssd, bits[i], bits[i + 1]);
    dnssd_set_airplay_features(dnssd, 27, cfg.pin[0] ? 1 : 0);   /* legacy pairing, needed for PIN mode */
}

static void on_signal(int sig) { (void)sig; stopping = 1; }

static int start_server(void)
{
    raop_callbacks_t cb;
    memset(&cb, 0, sizeof cb);
    cb.conn_init = conn_init;
    cb.conn_destroy = conn_destroy;
    cb.conn_reset = conn_reset;
    cb.conn_feedback = conn_feedback;
    cb.audio_process = audio_process;
    cb.video_process = video_process;
    cb.audio_flush = audio_flush;
    cb.video_flush = video_flush;
    cb.video_pause = noop_cls;
    cb.video_resume = noop_cls;
    cb.audio_set_client_volume = audio_set_client_volume;
    cb.audio_set_volume = audio_set_volume;
    cb.audio_get_format = audio_get_format;
    cb.audio_set_metadata = noop_buffer;
    cb.audio_set_coverart = noop_buffer;
    cb.audio_stop_coverart_rendering = noop_cls;
    cb.audio_set_progress = noop_progress;
    cb.audio_remote_control_id = noop_dacp;
    cb.export_dacp = noop_dacp;
    cb.mirror_video_running = noop_running;
    cb.report_client_request = report_client_request;
    cb.display_pin = display_pin;
    cb.register_client = register_client;
    cb.check_register = check_register;
    cb.passwd = passwd;
    cb.video_reset = video_reset;
    cb.video_set_codec_and_size = video_set_codec_and_size;

    char mac_text[32];
    unsigned char mac[6];
    if (read_mac(mac_text, sizeof mac_text, mac)) { fprintf(stderr, "AIRPLAY_NO_MAC\n"); return 2; }
    int err = 0;
    unsigned char pin_pw = cfg.pin[0] ? 1 : 0;
    dnssd = dnssd_init(cfg.name, (int)strlen(cfg.name), (const char *)mac, 6, pin_pw, &err);
    if (err || !dnssd) { fprintf(stderr, "AIRPLAY_DNSSD_INIT_FAILED ERR=%d\n", err); return 3; }
    set_features();

    raop = raop_init(&cb);
    if (!raop) return 4;
    raop_set_log_callback(raop, log_callback, NULL);
    raop_set_log_level(raop, cfg.debug ? LOGGER_DEBUG : LOGGER_INFO);
    const char *key = cfg.keyfile;
    char dir[256];
    copy_str(dir, sizeof dir, cfg.keyfile);
    char *slash = strrchr(dir, '/');
    if (slash && slash != dir) { *slash = 0; mkdir(dir, 0700); }
    if (key[0] && access(dir, W_OK)) { fprintf(stderr, "AIRPLAY_KEYFILE_UNAVAILABLE %s\n", key); key = ""; }
    if (raop_init2(raop, 1, mac_text, key)) { fprintf(stderr, "AIRPLAY_RAOP_INIT_FAILED\n"); return 5; }
    raop_set_plist(raop, "width", cfg.width);
    raop_set_plist(raop, "height", cfg.height);
    raop_set_plist(raop, "refreshRate", cfg.refresh);
    raop_set_plist(raop, "maxFPS", cfg.fps);
    if (cfg.pin[0] && strcmp(cfg.pin, "on")) raop_set_plist(raop, "pin", 10000 + (atoi(cfg.pin) % 10000));
    else if (cfg.pin[0]) raop_set_plist(raop, "pin", 0);
    unsigned short tcp[3] = { 0, 0, 0 }, udp[3] = { 0, 0, 0 };
    raop_set_tcp_ports(raop, tcp);
    raop_set_udp_ports(raop, udp);
    unsigned short port = raop_get_port(raop);
    if (raop_start_httpd(raop, &port) < 0) { fprintf(stderr, "AIRPLAY_HTTPD_FAILED\n"); return 6; }
    raop_set_port(raop, port);
    raop_set_dnssd(raop, dnssd);
    if (dnssd_register_raop(dnssd, port) || dnssd_register_airplay(dnssd, port)) {
        fprintf(stderr, "AIRPLAY_MDNS_FAILED (UDP 5353 busy or no multicast?)\n");
        return 7;
    }
    fprintf(stderr, "AIRPLAY_READY NAME=\"%s\" PORT=%u PIN=%s AUDIO=%s AUDIO_DELAY_MS=%d SOCKET=%s\n", cfg.name, port,
            cfg.pin[0] ? "on" : "off", cfg.audio_raw ? "raw" : "ac3", cfg.audio_delay_ms, cfg.socket_path);
    return 0;
}

/* Disconnect every sender (viewer pressed Back, or the library asked for a reset). */
static void reset_server(void)
{
    unsigned short port = raop_get_port(raop);
    raop_stop_httpd(raop);
    raop_remove_known_connections(raop);
    open_connections = 0;
    session_end();
    if (raop_start_httpd(raop, &port) >= 0) raop_set_port(raop, port);
    fprintf(stderr, "AIRPLAY_RESET PORT=%u\n", port);
}

int main(int argc, char **argv)
{
    const char *config = "/run/phoenix-airplay.conf", *name = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "-c") && i + 1 < argc) config = argv[++i];
        else if (!strcmp(argv[i], "-n") && i + 1 < argc) name = argv[++i];
        else if (!strcmp(argv[i], "-d")) cfg.debug = 1;
        else if (!strcmp(argv[i], "--version")) { puts("phoenix-airplay " DAEMON_VERSION " (UxPlay lib, GPL-3.0-or-later)"); return 0; }
        else { fprintf(stderr, "Usage: phoenix-airplay [-c CONFIG] [-n NAME] [-d]\n"); return 64; }
    }
    if (load_config(config)) fprintf(stderr, "AIRPLAY_CONFIG_DEFAULTS (no %s)\n", config);
    if (name) copy_str(cfg.name, sizeof cfg.name, name);
    if (cfg.pin[0] && strcmp(cfg.pin, "on") && (strlen(cfg.pin) != 4 || strspn(cfg.pin, "0123456789") != 4)) {
        fprintf(stderr, "AIRPLAY_BAD_PIN (use on, or four digits)\n");
        return 64;
    }
    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    av_log_set_level(cfg.debug ? AV_LOG_INFO : AV_LOG_ERROR);
    ntp_global_init();
    listen_fd = open_listener();
    if (listen_fd < 0) { fprintf(stderr, "AIRPLAY_SOCKET_FAILED %s: %s\n", cfg.socket_path, strerror(errno)); return 1; }
    int rc = start_server();
    if (rc) { unlink(cfg.socket_path); return rc; }
    write_status();
    while (!stopping) {
        struct pollfd p[2] = { { listen_fd, POLLIN, 0 }, { -1, POLLIN, 0 } };
        pthread_mutex_lock(&out_lock);
        p[1].fd = client_fd;
        pthread_mutex_unlock(&out_lock);
        int n = poll(p, p[1].fd >= 0 ? 2 : 1, 250);
        if (n > 0 && (p[0].revents & POLLIN)) accept_receiver();
        if (n > 0 && p[1].fd >= 0 && (p[1].revents & (POLLIN | POLLHUP | POLLERR))) read_receiver();
        if (reset_requested) { reset_requested = 0; reset_server(); }
        pthread_mutex_lock(&out_lock);
        int expired = pin_shown_at && now_us() - pin_shown_at > PIN_SHOW_US;
        pthread_mutex_unlock(&out_lock);
        if (expired) pin_clear("expired");
    }
    fprintf(stderr, "AIRPLAY_STOPPING\n");
    session_end();
    pin_clear("stopping");
    dnssd_unregister_raop(dnssd);
    dnssd_unregister_airplay(dnssd);
    raop_destroy(raop);
    dnssd_destroy(dnssd);
    pthread_mutex_lock(&audio_lock);
    audio_free();
    pthread_mutex_unlock(&audio_lock);
    close(listen_fd);
    unlink(cfg.socket_path);
    if (cfg.status_path[0]) unlink(cfg.status_path);
    return 0;
}
