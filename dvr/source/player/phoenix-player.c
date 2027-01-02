/* phoenix-player: our own NxClient media player, replacing the vendor play app and the
 * three preloads that changed it at run time (player-controls.so, player-status.so,
 * player-livefile.so). Same command line subset and environment as the menu already uses:
 *
 *   phoenix-player [-once] [-gui off] [-timeshift] [-video PID] [-audio PID -audio_type NAME]
 *                  TARGET [INDEX]
 *
 * TARGET is a local MPEG-TS file (with its Broadcom NAV INDEX for trick modes; -timeshift
 * when the file is still growing) or an http://127.0.0.1:<port>/ URL (played through a
 * playpump, no trick modes, as before). Environment: PLAYER_START_MS (resume point),
 * PLAYER_PAUSE_AFTER_START=1 (pause once a picture is up), PLAYER_DURATION_MS (scrub
 * clamp), PLAYER_VOLUME_KEYS="up,down,mute" NEC words in hex, PLAYER_EOS_GAP_MS
 * (timeshift end-of-stream gap), PLAYER_FINISH_AT_END=1 (a recording: exit once playback
 * sits at the end of the index, even when the end-of-stream callback never comes).
 * PLAYER_START_PTS (45 kHz PTS of the picture frozen on screen at Pause on live TV): start
 * PLAYER_START_PTS_LEAD_MS (default 2000) before PLAYER_START_MS, keep the decoder from showing
 * anything before that picture and the sound muted until it is up, so live TV carries on
 * from the very picture it paused on; with PLAYER_PAUSE_AFTER_START it pauses on it.
 * PLAYER_SHARED_SURFACE_CLIENT optionally binds mapped playback to the live tuner's
 * retained window. This process never acquires or frees the owner's display lease.
 *
 * Writes /tmp/player-status twice a second, in the format the overlay reads:
 *   POS=<ms> STATE=<n> RATE=<n> BYTES=<n> TICK=<n> SCRUB=<ms|-1> VOL=<0..20> MUTE=<0|1> VTICK=<n>
 * Remote: OK/Play toggles pause; Up plays, Down pauses; Left/Right skip 30 s while playing
 * and move a scrub target while paused (OK/Play/Up seeks there, Back drops it); FF/RW step
 * x2 x5 x10 x20 x50 x80; Back/Stop end playback; volume keys change a 21-step
 * decoder volume kept in /tmp/player-volume across launches.
 *
 * Decoder setup follows the tuner manager's live decode: HDMI follows the saved PCM or
 * Dolby passthrough preference, and the server's audio decoder starts from
 * unity, unmuted matrices. All structure offsets come from nexus-abi.h, which
 * tools/nexus-abi.py generates from the target's own DWARF.
 */
/* Not _GNU_SOURCE: new glibc headers would then redirect scanf/strtol to C23 symbols the
 * vendor glibc 2.18 lacks. Numbers are parsed by hand below for the same reason. */
#define _DEFAULT_SOURCE
#define _LARGEFILE64_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <errno.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include "nexus-abi.h"
#include "audio-routing.h"
#include "audio-preference.h"
#include "audio-volume.h"

#if defined(__arm__)
_Static_assert(sizeof(time_t) == 4 && sizeof(void *) == 4, "Build for the vendor glibc 2.18 32-bit ABI");
#endif

typedef uint32_t U;
#define AT32(buf, off) (*(U *)((unsigned char *)(buf) + (off)))
#define AT8(buf, off) (*((unsigned char *)(buf) + (off)))
#define WORDS(name) (name##_SIZE / 4 + 16)
#define NEXUS_ANY_ID 0xfefefefeU   /* as the tuner manager's Recpump_Open */
/* NxClient_ConnectSettings.simpleVideoDecoder[0] {id, surfaceClientId, windowId} and the
 * NxClient_AllocResults array ids (arrays the generator does not flatten; same values as
 * the tuner manager's verified live decode). */
#define CONNECT_VIDEO_ID 0x0
#define CONNECT_VIDEO_SURFACE 0x4
#define CONNECT_VIDEO_WINDOW 0x8
#define RESULT_SURFACE_ID NxClient_AllocResults__surfaceClient
#define RESULT_VIDEO_ID NxClient_AllocResults__simpleVideoDecoder
#define RESULT_AUDIO_ID NxClient_AllocResults__simpleAudioDecoder__id
#define RESULT_INPUT_ID NxClient_AllocResults__inputClient
/* Three NEXUS_AudioDecoderSettings in NEXUS_SimpleAudioDecoderSettings: primary,
 * secondary, description (0x1c8 apart); volumeMatrix at +0xb0, muted at +0x1b0. */
#define ADEC_PART 0x1c8
#define ADEC_MATRIX NEXUS_SimpleAudioDecoderSettings__primary__volumeMatrix
#define ADEC_MUTED NEXUS_SimpleAudioDecoderSettings__primary__muted

/* ---- Vendor API (handles are opaque pointers; settings are byte buffers) ---- */
extern void NxClient_GetDefaultJoinSettings(void *);
extern int NxClient_Join(const void *);
extern void NxClient_Uninit(void);
extern void NxClient_GetDefaultAllocSettings(void *);
extern int NxClient_Alloc(const void *, void *);
extern void NxClient_Free(const void *);
extern void NxClient_GetDefaultConnectSettings(void *);
extern int NxClient_Connect(const void *, unsigned *);
extern int NxClient_GetAudioSettings(void *);
extern int NxClient_SetAudioSettings(const void *);
extern void NxClient_Disconnect(unsigned);
extern void *NEXUS_SurfaceClient_Acquire(unsigned);
extern void NEXUS_SurfaceClient_Release(void *);
extern void *NEXUS_SurfaceClient_AcquireVideoWindow(void *, unsigned);
extern void NEXUS_SurfaceClient_ReleaseVideoWindow(void *);
extern void *NEXUS_SimpleVideoDecoder_Acquire(unsigned);
extern void NEXUS_SimpleVideoDecoder_Release(void *);
extern void NEXUS_SimpleVideoDecoder_GetDefaultStartSettings(void *);
extern int NEXUS_SimpleVideoDecoder_Start(void *, const void *);
extern void NEXUS_SimpleVideoDecoder_Stop(void *);
extern int NEXUS_SimpleVideoDecoder_SetStcChannel(void *, void *);
extern void NEXUS_SimpleVideoDecoder_GetSettings(void *, void *);
extern int NEXUS_SimpleVideoDecoder_SetSettings(void *, const void *);
extern int NEXUS_SimpleVideoDecoder_GetStatus(void *, void *);
extern int NEXUS_SimpleVideoDecoder_SetStartPts(void *, U);
extern void *NEXUS_SimpleAudioDecoder_Acquire(unsigned);
extern void NEXUS_SimpleAudioDecoder_Release(void *);
extern void NEXUS_SimpleAudioDecoder_GetDefaultStartSettings(void *);
extern int NEXUS_SimpleAudioDecoder_Start(void *, const void *);
extern void NEXUS_SimpleAudioDecoder_Stop(void *);
extern int NEXUS_SimpleAudioDecoder_SetStcChannel(void *, void *);
extern void NEXUS_SimpleAudioDecoder_GetSettings(void *, void *);
extern int NEXUS_SimpleAudioDecoder_SetSettings(void *, const void *);
extern void *NEXUS_SimpleStcChannel_Create(const void *);
extern void NEXUS_SimpleStcChannel_Destroy(void *);
extern void NEXUS_SimpleStcChannel_GetSettings(void *, void *);
extern int NEXUS_SimpleStcChannel_SetSettings(void *, const void *);
extern int NEXUS_SimpleStcChannel_SetRate(void *, unsigned, unsigned);
extern void *NEXUS_Playpump_Open(unsigned, const void *);
extern void NEXUS_Playpump_Close(void *);
extern void NEXUS_Playpump_GetSettings(void *, void *);
extern int NEXUS_Playpump_SetSettings(void *, const void *);
extern void NEXUS_Playpump_GetDefaultOpenPidChannelSettings(void *);
extern void *NEXUS_Playpump_OpenPidChannel(void *, unsigned, const void *);
extern int NEXUS_Playpump_ClosePidChannel(void *, void *);
extern int NEXUS_Playpump_Start(void *);
extern void NEXUS_Playpump_Stop(void *);
extern int NEXUS_Playpump_GetBuffer(void *, void **, size_t *);
extern int NEXUS_Playpump_WriteComplete(void *, size_t, size_t);
extern void *NEXUS_Playback_Create(void);
extern void NEXUS_Playback_Destroy(void *);
extern void NEXUS_Playback_GetSettings(void *, void *);
extern int NEXUS_Playback_SetSettings(void *, const void *);
extern void NEXUS_Playback_GetDefaultPidChannelSettings(void *);
extern void *NEXUS_Playback_OpenPidChannel(void *, unsigned, const void *);
extern void NEXUS_Playback_CloseAllPidChannels(void *);
extern int NEXUS_Playback_Start(void *, void *, const void *);
extern void NEXUS_Playback_Stop(void *);
extern int NEXUS_Playback_GetStatus(void *, void *);
extern int NEXUS_Playback_Play(void *);
extern int NEXUS_Playback_Pause(void *);
extern int NEXUS_Playback_Seek(void *, U);
extern void NEXUS_Playback_GetDefaultTrickModeSettings(void *);
extern int NEXUS_Playback_TrickMode(void *, const void *);
extern void *NEXUS_FilePlay_OpenPosix(const char *, const char *);
extern void NEXUS_FilePlay_Close(void *);
extern void *NEXUS_InputClient_Acquire(unsigned);
extern void NEXUS_InputClient_Release(void *);
extern int NEXUS_InputClient_GetCodes(void *, void *, unsigned, unsigned *);

/* ---- State ---- */
static volatile sig_atomic_t stopping;
static volatile int end_of_stream;
struct media { unsigned vpid, vcodec, apid, acodec, arank, pcr; int found; };
static struct media av;
static void *pump, *playback, *file, *stc, *video, *audio, *input, *surface, *window;
static void *vpid_ch, *apid_ch, *pcr_ch;
static unsigned connect_id;
static int allocated, connected, vstarted, astarted, pump_started, playback_started;
static U alloc_results[WORDS(NxClient_AllocResults)];
static U extra_display[WORDS(NxClient_AllocResults)];
static int extra_display_allocated;
static int http_fd = -1, is_http, timeshift;
/* Standalone mapped-stream prototype only; the normal HTTP route is unchanged. */
static int http_mapped, http_reopen, http_target, http_origin_ms, http_starting, http_target_failed;
static int http_pending, http_requested, http_from, http_first, http_last;
static long http_due;
static const char *http_url;
static int http_wait_fresh;
static U http_decode_count;
static int http_live, http_buffering, http_meta_valid, http_edge, http_lag, http_audio_failed;
static long http_meta_at, http_buffer_since;
static const char *http_meta_path, *http_session;
static U http_generation;
static int http_scan_rate = 1000, http_scan_hold, http_scan_edge, http_scan_origin, http_at_live;
static long http_scan_at, http_scan_last;
static U http_command;
#define STREAM_MARGIN_MS 2000
#define STREAM_REFILL_MS 3000
#define STREAM_STARVE_MS 10000
static U http_origin_pts, http_bytes;
static const char *buffer_meta, *buffer_id;
static U buffer_first;
static unsigned audio_codec(const char *name);

static void stop_signal(int sig) { (void)sig; stopping = 1; }
static void on_end_of_stream(void *context, int param) { (void)context; (void)param; end_of_stream = 1; }

static long now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (long)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static void sleep_ms(long ms)
{
    struct timespec t = { ms / 1000, (ms % 1000) * 1000000 };
    nanosleep(&t, NULL);
}

/* Decimal, or hex after 0x. *end (optional) receives the first unparsed character. */
static long parse_uint(const char *s, const char **end)
{
    long v = 0;
    int hex = s[0] == '0' && (s[1] == 'x' || s[1] == 'X');
    if (hex) s += 2;
    for (; v < 100000000; s++) {
        int d = *s >= '0' && *s <= '9' ? *s - '0' : hex && *s >= 'a' && *s <= 'f' ? *s - 'a' + 10
              : hex && *s >= 'A' && *s <= 'F' ? *s - 'A' + 10 : -1;
        if (d < 0) break;
        v = v * (hex ? 16 : 10) + d;
    }
    if (end) *end = s;
    return v;
}

/* A 32-bit value (a 45 kHz PTS); 0 when absent or not a number. */
static U env_u32(const char *name)
{
    const char *s = getenv(name);
    uint64_t v = 0;
    if (!s || *s < '0' || *s > '9') return 0;
    for (; *s >= '0' && *s <= '9'; s++) { v = v * 10 + (unsigned)(*s - '0'); if (v > 0xffffffffu) return 0; }
    return *s ? 0 : (U)v;
}

static int env_int(const char *name, int dflt)
{
    const char *s = getenv(name);
    int v = 0;
    if (!s || *s < '0' || *s > '9') return dflt;
    while (*s >= '0' && *s <= '9' && v < 100000000) v = v * 10 + (*s++ - '0');
    return v;
}

/* ---- Stream probe: PAT -> first programme's PMT -> video/audio PIDs ---- */
/* Same choice as the tuner manager's live decode: AC-3+ > AC-3 > HE-AAC > AAC > MPEG,
 * and any main track over an audio-description track (ISO 639 audio_type 2/3). */
static void parse_pmt(const unsigned char *q, unsigned pmt, struct media *out)
{
    unsigned pid = ((unsigned)(q[1] & 31) << 8) | q[2], afc = (q[3] >> 4) & 3, at = 4;
    if (pid != pmt || !(q[1] & 0x40) || !(afc & 1)) return;
    if (afc & 2) at += 1u + q[4];
    if (at >= 188) return;
    at += 1u + q[at];
    if (at + 12 > 188 || q[at] != 2) return;
    unsigned len = ((unsigned)(q[at + 1] & 15) << 8) | q[at + 2], end = at + 3 + len - 4;
    if (end > 188) end = 188;
    struct media m = { 0, 0, 0, 0, 0, ((unsigned)(q[at + 8] & 31) << 8) | q[at + 9], 0 };
    unsigned j = at + 12 + (((unsigned)(q[at + 10] & 15) << 8) | q[at + 11]);
    while (j + 5 <= end) {
        unsigned type = q[j], es = ((unsigned)(q[j + 1] & 31) << 8) | q[j + 2];
        unsigned info = ((unsigned)(q[j + 3] & 15) << 8) | q[j + 4];
        unsigned vcodec = type == 0x02 ? NEXUS_VideoCodec_eMpeg2 : type == 0x1b ? NEXUS_VideoCodec_eH264
                        : type == 0x24 ? NEXUS_VideoCodec_eH265 : 0;
        unsigned acodec = 0, rank = 0;
        if (type == 0x87) { acodec = NEXUS_AudioCodec_eAc3Plus; rank = 5; }
        else if (type == 0x81) { acodec = NEXUS_AudioCodec_eAc3; rank = 4; }
        else if (type == 0x11) { acodec = NEXUS_AudioCodec_eAacPlusLoas; rank = 3; }
        else if (type == 0x0f) { acodec = NEXUS_AudioCodec_eAacAdts; rank = 2; }
        else if (type == 0x03 || type == 0x04) { acodec = NEXUS_AudioCodec_eMpeg; rank = 1; }
        else if (type == 0x06) {
            for (unsigned d = j + 5; d + 2 <= j + 5 + info && d + 2 <= end; d += 2u + q[d + 1]) {
                if (q[d] == 0x7a) { acodec = NEXUS_AudioCodec_eAc3Plus; rank = 5; }
                else if (q[d] == 0x6a && rank < 4) { acodec = NEXUS_AudioCodec_eAc3; rank = 4; }
                else if (q[d] == 0x7c && rank < 3) { acodec = NEXUS_AudioCodec_eAacPlusLoas; rank = 3; }
            }
        }
        if (acodec) {
            int described = 0;
            for (unsigned d = j + 5; d + 2 <= j + 5 + info && d + 2 <= end; d += 2u + q[d + 1])
                if (q[d] == 0x0a && q[d + 1] >= 4 && d + 6 <= end && (q[d + 5] == 2 || q[d + 5] == 3)) described = 1;
            rank += described ? 0 : 10;
        }
        if (vcodec && !m.vpid) { m.vpid = es; m.vcodec = vcodec; }
        if (acodec && rank > m.arank) { m.apid = es; m.acodec = acodec; m.arank = rank; }
        j += 5 + info;
    }
    if (m.vpid || m.apid) { m.found = 1; *out = m; }
}

/* Returns 1 once the PMT has been parsed. *pmt is 0 until the PAT is seen. */
static int probe_packet(const unsigned char *q, unsigned *pmt, struct media *out)
{
    unsigned pid = ((unsigned)(q[1] & 31) << 8) | q[2];
    if (q[0] != 0x47) return 0;
    if (pid == 0 && !*pmt && (q[1] & 0x40)) {
        unsigned afc = (q[3] >> 4) & 3, at = 4;
        if (!(afc & 1)) return 0;
        if (afc & 2) at += 1u + q[4];
        if (at >= 188) return 0;
        at += 1u + q[at];
        if (at + 8 > 188 || q[at] != 0) return 0;
        unsigned len = ((unsigned)(q[at + 1] & 15) << 8) | q[at + 2], end = at + 3 + len - 4;
        if (end > 188) end = 188;
        for (unsigned j = at + 8; j + 4 <= end; j += 4) {
            unsigned program = ((unsigned)q[j] << 8) | q[j + 1];
            if (program) { *pmt = ((unsigned)(q[j + 2] & 31) << 8) | q[j + 3]; break; }
        }
        return 0;
    }
    if (*pmt && pid == *pmt) parse_pmt(q, *pmt, out);
    return out->found;
}

static int probe_buffer(const unsigned char *b, size_t n, struct media *out)
{
    unsigned pmt = 0;
    size_t at = 0;
    while (at < n && b[at] != 0x47) at++;
    for (; at + 188 <= n; at += 188) {
        if (b[at] != 0x47) { while (at < n && b[at] != 0x47) at++; if (at + 188 > n) break; }
        if (probe_packet(b + at, &pmt, out)) return 1;
    }
    return 0;
}

static int probe_file(const char *path, struct media *out)
{
    static unsigned char b[4 * 1024 * 1024];
    int fd = open(path, O_RDONLY | O_LARGEFILE), waited = 0;
    size_t n = 0;
    if (fd < 0) return -1;
    /* Old captures have no sidecar. Skip reclaimed sparse extents rather than
     * probing zeroes. Round up to a complete TS packet before looking for PSI. */
    if (timeshift) {
        off64_t first = lseek64(fd, 0, 3); /* SEEK_DATA, Linux */
        if (first < 0) {
            /* Some filesystems cannot report sparse extents. The recent tail
             * still contains repeated PAT/PMT packets and has not been trimmed. */
            off64_t end = lseek64(fd, 0, SEEK_END);
            first = end > (off64_t)sizeof b ? end - (off64_t)sizeof b : 0;
        }
        lseek64(fd, (first + 187) / 188 * 188, SEEK_SET);
    }
    /* A growing file (live buffer, recording in progress) may not hold a PMT yet. */
    while (!stopping) {
        ssize_t r = read(fd, b + n, sizeof b - n);
        if (r > 0) n += (size_t)r;
        if (probe_buffer(b, n, out) || n == sizeof b) break;
        if (r <= 0) { if (!timeshift || waited >= 10000) break; sleep_ms(100); waited += 100; }
    }
    close(fd);
    return out->found ? 0 : -1;
}

/* The writer replaces this small sidecar atomically after each trim. A random
 * session id prevents metadata from a previous channel/capture being reused. */
static int metadata_number(const char *s, U *out)
{
    uint64_t n = 0;
    if (!s || !*s) return 0;
    for (; *s; s++) {
        if (*s < '0' || *s > '9') return 0;
        n = n * 10 + (unsigned)(*s - '0');
        if (n > INT32_MAX) return 0;
    }
    *out = (U)n;
    return 1;
}

static int load_buffer_metadata(struct media *out)
{
    char line[256], *save, *part[9];
    U vp, ap, pcr, first;
    if (!timeshift || !buffer_meta || !buffer_id) return 0;
    FILE *f = fopen(buffer_meta, "r");
    if (!f) return 0;
    int ok = fgets(line, sizeof line, f) != NULL;
    fclose(f);
    if (!ok || !strchr(line, '\n')) return 0;
    unsigned count = 0;
    for (char *p = strtok_r(line, " \r\n", &save); p && count < 9; p = strtok_r(NULL, " \r\n", &save))
        part[count++] = p;
    if (count != 8 || strcmp(part[0], "PHOENIX_TIMESHIFT_V1") || strcmp(part[1], buffer_id)
        || !metadata_number(part[2], &vp) || !metadata_number(part[4], &ap)
        || !metadata_number(part[6], &pcr) || !metadata_number(part[7], &first)
        || vp >= 8191 || ap >= 8191 || pcr >= 8191) return 0;
    unsigned vc = !strcmp(part[3], "mpeg2") ? NEXUS_VideoCodec_eMpeg2
        : !strcmp(part[3], "h264") ? NEXUS_VideoCodec_eH264
        : !strcmp(part[3], "h265") ? NEXUS_VideoCodec_eH265 : 0;
    unsigned ac = audio_codec(part[5]);
    if ((!vp && !ap) || (vp && !vc) || (ap && !ac)) return 0;
    if (first > buffer_first) buffer_first = first;
    if (out) {
        *out = (struct media){ .vpid = vp, .vcodec = vc, .apid = ap,
                              .acodec = ac, .pcr = pcr, .found = 1 };
    }
    return 1;
}

/* ---- HTTP (loopback only): GET the URL, return the socket after the headers ---- */
struct stream_plan { U target, anchor, anchor_pts, target_pts, first, last, edge; };

static int read_u32_field(const char **text, U *out, char separator)
{
    const char *p = *text;
    uint64_t value = 0;
    int digits = 0;
    while (*p >= '0' && *p <= '9') {
        value = value*10+(unsigned)(*p++ - '0');
        if (++digits > 10 || value > 0xffffffffu) return 0;
    }
    if (!digits || *p++ != separator) return 0;
    *out = (U)value;
    *text = p;
    return 1;
}

static int parse_stream_plan(const char *header, struct stream_plan *plan)
{
    const char *p = strstr(header, "\r\nX-Phoenix-Plan: ");
    U fields[7];
    if (!p) return 0;
    p += strlen("\r\nX-Phoenix-Plan: ");
    for (int i = 0; i < 7; i++)
        if (!read_u32_field(&p, fields+i, i == 6 ? '\r' : ' ')) return 0;
    *plan = (struct stream_plan){ fields[0], fields[1], fields[2], fields[3], fields[4], fields[5], fields[6] };
    return plan->first <= plan->anchor && plan->anchor <= plan->target &&
        plan->target <= plan->last && plan->last <= plan->edge && plan->edge <= 0x7fffffffu &&
        (!http_live || plan->edge-plan->last >= STREAM_REFILL_MS) &&
        plan->target-plan->anchor <= 5000 &&
        (int32_t)(plan->target_pts-plan->anchor_pts) >= 0 &&
        (U)(plan->target_pts-plan->anchor_pts) <= 5001u*45 &&
        llabs((int64_t)(U)(plan->target_pts-plan->anchor_pts)-(int64_t)(plan->target-plan->anchor)*45) <= 45;
}

static int http_open_plan(const char *url, unsigned char *body, size_t cap, size_t *got, struct stream_plan *plan)
{
    unsigned part[5];
    char path[256];
    const char *s = url + 7;
    for (int i = 0; i < 5; i++) {
        const char *e;
        if (*s < '0' || *s > '9') return -1;
        part[i] = (unsigned)parse_uint(s, &e);
        if (*e != (i < 3 ? '.' : i == 3 ? ':' : *e) || part[i] > (i < 4 ? 255u : 65535u)) return -1;
        s = i < 4 ? e + 1 : e;
    }
    unsigned a = part[0], b = part[1], c = part[2], d = part[3], port = part[4];
    if (a != 127 || !port) return -1;
    snprintf(path, sizeof path, "%s", *s == '/' ? s : "/");
    if (strpbrk(path, "\r\n ")) return -1;
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in to;
    memset(&to, 0, sizeof to);
    to.sin_family = AF_INET;
    to.sin_port = htons((unsigned short)port);
    to.sin_addr.s_addr = htonl((a << 24) | (b << 16) | (c << 8) | d);
    if (fd < 0 || connect(fd, (struct sockaddr *)&to, sizeof to)) { if (fd >= 0) close(fd); return -1; }
    if (plan) {
        /* A rejected/stalled seek must not strand the existing stream. */
        struct timeval timeout = { 1, 0 };
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout);
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof timeout);
    }
    char req[400];
    int n = snprintf(req, sizeof req, "GET %s HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n", path);
    if (send(fd, req, (size_t)n, MSG_NOSIGNAL) != n) { close(fd); return -1; }
    size_t have = 0;
    char *eoh = NULL;
    long deadline = plan ? now_ms()+1000 : 0;
    while (!stopping && have < cap - 1 && (!deadline || now_ms() < deadline)) {
        ssize_t r = recv(fd, body + have, cap - 1 - have, 0);
        if (r <= 0) break;
        have += (size_t)r;
        body[have] = 0;
        if ((eoh = strstr((char *)body, "\r\n\r\n"))) break;
    }
    if (!eoh || (strncmp((char *)body + 9, "200", 3) && strncmp((char *)body + 9, "206", 3))) {
        if (!plan) fprintf(stderr, "PLAYER_HTTP_FAILED\n");
        close(fd);
        return -1;
    }
    if (plan) {
        char saved = eoh[2];
        eoh[2] = 0;
        int valid = parse_stream_plan((char *)body, plan);
        eoh[2] = saved;
        if (!valid) { close(fd); return -1; }
    }
    size_t header = (size_t)(eoh + 4 - (char *)body);
    memmove(body, body + header, have - header);
    *got = have - header;
    return fd;
}

static int http_open(const char *url, unsigned char *body, size_t cap, size_t *got)
{
    return http_open_plan(url, body, cap, got, NULL);
}

/* ---- Volume: shared squared-amplitude curve, level 20 = unity (0x800000) ---- */
static const int volumes[21] = PHOENIX_VOLUME_TABLE;
static int vol_level = 20, vol_muted, vol_tick;
static int start_muted;   /* sound held back until the start picture is up (PLAYER_START_PTS) */
static int audio_last_rc;
static int audio_mode = NxClient_AudioOutputMode_ePcm;
static U vol_keys[3];
static const char *menu_focus_file;
static const char *remote_keys_file;
static long remote_keys_offset;
static int menu_mode, menu_seen;
static long menu_seen_at;

static void volume_load(void)
{
    FILE *f = fopen("/tmp/player-volume", "r");
    char line[32];
    if (f) {
        if (fgets(line, sizeof line, f) && line[0] >= '0' && line[0] <= '9') {
            const char *e;
            long v = parse_uint(line, &e);
            if (v <= 20) { vol_level = (int)v; vol_muted = e[0] == ' ' && e[1] == '1'; }
        }
        fclose(f);
    }
    const char *s = getenv("PLAYER_VOLUME_KEYS");
    for (int i = 0; s && *s && i < 3; s++) {
        char ch = *s;
        if (ch == ',') { i++; continue; }
        if (ch >= '0' && ch <= '9') vol_keys[i] = vol_keys[i] << 4 | (U)(ch - '0');
        else if (ch >= 'a' && ch <= 'f') vol_keys[i] = vol_keys[i] << 4 | (U)(ch - 'a' + 10);
        else if (ch >= 'A' && ch <= 'F') vol_keys[i] = vol_keys[i] << 4 | (U)(ch - 'A' + 10);
    }
}

static int volume_apply(void)
{
    static U st[WORDS(NEXUS_SimpleAudioDecoderSettings)];
    if (!audio) return -1;
    int pcm = audio_mode == NxClient_AudioOutputMode_ePcm;
    for (int attempt = 0; attempt < (http_mapped ? 3 : 1); attempt++) {
        memset(st, 0, sizeof st);
        NEXUS_SimpleAudioDecoder_GetSettings(audio, st);
        for (int part = 0; part < 3; part++) {
            int32_t *matrix = (int32_t *)((unsigned char *)st + part * ADEC_PART + ADEC_MATRIX);
            for (int i = 0; i < 8; i++) for (int j = 0; j < 8; j++) matrix[i * 8 + j] = i == j ? (pcm ? volumes[vol_level] : 0x800000) : 0;
            AT8(st, part * ADEC_PART + ADEC_MUTED) = (unsigned char)((pcm && vol_muted) || start_muted || menu_mode == 2);
        }
        audio_last_rc = NEXUS_SimpleAudioDecoder_SetSettings(audio, st);
        if (!audio_last_rc) break;
    }
    if (http_mapped) fprintf(stderr, "PLAYER_AUDIO_GAIN MUTED=%d RC=%d\n", start_muted || vol_muted || menu_mode == 2, audio_last_rc);
    return audio_last_rc;
}

static void volume_change(int dir)
{
    if (audio_mode != NxClient_AudioOutputMode_ePcm) return;
    int before = vol_level, was_muted = vol_muted;
    if (dir == 0) vol_muted = !vol_muted;
    else {
        vol_muted = 0;
        vol_level += dir > 0 ? 1 : -1;
        if (vol_level < 0) vol_level = 0;
        if (vol_level > 20) vol_level = 20;
    }
    int rc = volume_apply();
    if (rc) {
        vol_level = before; vol_muted = was_muted;
        fprintf(stderr, "PLAYER_VOLUME_FAILED RC=%d\n", rc);
        return;
    }
    FILE *f = fopen("/tmp/player-volume", "w");
    if (f) { fprintf(f, "%d %d\n", vol_level, vol_muted); fclose(f); }
    vol_tick++;
    fprintf(stderr, "PLAYER_VOLUME LEVEL=%d MUTE=%d RC=%d\n", vol_level, vol_muted, rc);
}

/* ---- Playback control (local files) ---- */
static const int ladder[] = { 2, 5, 10, 20, 50, 80 };
#define STEPS ((int)(sizeof ladder / sizeof ladder[0]))
static int initial_player_rate(void)
{
    const char *text = getenv("PLAYER_INITIAL_RATE"), *end;
    if (!text) return 1000;
    int sign = *text == '-' ? -1 : 1;
    if (sign < 0) text++;
    int rate = (int)parse_uint(text,&end);
    if (*end) return 1000;
    for (int i = 0; i < STEPS; i++) if (rate == ladder[i]*1000) return sign*rate;
    return 1000;
}
static int level;   /* 0 normal; +n FF step n; -n RW step n */
static int scrub_active, scrub_target, scrub_dir, scrub_run;
static long scrub_last;
static unsigned tick;
static int http_paused;
static int has_index, navigated, pause_after_start;
static int seek_pending, seek_queued, seek_target, seek_next, seek_rate = 1000, seek_seen;
static int seek_pts_known;
static U seek_expected_pts;
static long seek_since;
#define SEEK_SETTLE_MS 150
#define SEEK_TIMEOUT_MS 3000
#define SEEK_POSITION_MS 2000
static U video_pts(int *ok);
static void retarget_start_pts(int target);
static void service_seek(long now);
static int seek_request(int target, const char *why);


struct status { U pos, state, bytes, first, last; int rate; };
static int http_position(void)
{
    int ok = 0;
    U pts = video_pts(&ok);
    if (!ok || http_starting) return http_target;
    int64_t position = (int64_t)http_origin_ms + (int32_t)(pts-http_origin_pts)/45;
    return position < 0 ? 0 : position > 0x7fffffff ? 0x7fffffff : (int)position;
}

static int http_clock(void)
{
    int rc = NEXUS_SimpleStcChannel_SetRate(stc, http_paused || http_buffering || http_scan_hold ? 0 : 1, 0);
    if (rc) {
        fprintf(stderr, "PLAYER_STREAM_CLOCK_FAILED RC=%d\n", rc);
        http_target_failed = stopping = 1;
    }
    return rc;
}

/* Atomic local metadata avoids a blocking HTTP request in the feed loop. A stale
 * or changed writer cannot silently disable the live-edge protection. */
static int load_stream_bounds(long now)
{
    if (http_meta_at && (U)((U)now-(U)http_meta_at) < 100) return http_meta_valid;
    http_meta_at = now;
    http_meta_valid = 0;
    if (!http_meta_path || !http_session || strlen(http_session) != 32) return 0;
    int fd = open(http_meta_path, O_RDONLY | O_NONBLOCK | O_NOFOLLOW);
    if (fd < 0) return 0;
    char text[256];
    ssize_t count = read(fd, text, sizeof text-1);
    close(fd);
    if (count <= 0 || count >= (ssize_t)sizeof text-1) return 0;
    text[count] = 0;
    const char *prefix = "PHOENIX_STREAM_V3 ";
    if (strncmp(text, prefix, strlen(prefix))) return 0;
    const char *p = text+strlen(prefix);
    if (strlen(p) < 33 || strncmp(p, http_session, 32) || p[32] != ' ') return 0;
    p += 33;
    U fields[5];
    for (int i = 0; i < 5; i++)
        if (!read_u32_field(&p, fields+i, i == 4 ? '\n' : ' ')) return 0;
    int32_t age = (int32_t)((U)now-fields[4]);
    if (*p || fields[0] != http_generation || fields[1] > fields[2] ||
        fields[2] > fields[3] || fields[3] > 0x7fffffffu ||
        fields[3]-fields[2] < STREAM_REFILL_MS || age < -50 || age > 1000) return 0;
    http_first = (int)fields[1];
    http_last = (int)fields[2];
    http_edge = (int)fields[3];
    http_meta_valid = 1;
    return 1;
}

static void service_http_buffer(long now)
{
    if (!http_live || http_starting || stopping) return;
    int valid = load_stream_bounds(now), ok = 0;
    video_pts(&ok);
    valid = valid && ok;
    http_lag = valid ? http_edge-http_position() : -1;
    if (valid && http_position() < http_first && !http_pending) {
        http_requested = http_first;http_from = http_position();http_pending = 1;http_due = now;
        http_buffering = 1;http_buffer_since = now;http_clock();
    }
    if (!http_buffering && (!valid || http_lag <= STREAM_MARGIN_MS)) {
        http_buffering = 1;
        http_buffer_since = now;
        http_clock();
        fprintf(stderr, "PLAYER_STREAM_BUFFER HOLD=1 LAG=%d META=%d\n", http_lag, valid);
    }
    if (http_buffering && valid && http_position() >= http_first && http_lag >= STREAM_REFILL_MS) {
        http_buffering = 0;
        http_clock();
        fprintf(stderr, "PLAYER_STREAM_BUFFER HOLD=0 LAG=%d PAUSED=%d\n", http_lag, http_paused);
    } else if (http_buffering && !http_paused && (U)((U)now-(U)http_buffer_since) >= STREAM_STARVE_MS) {
        http_target_failed = stopping = 1;
        fprintf(stderr, "PLAYER_STREAM_BUFFER_FAILED META=%d LAG=%d\n", valid, http_lag);
    }
    http_at_live = valid && !http_paused && !http_buffering && http_scan_rate == 1000 &&
        http_last-http_position() <= (http_at_live ? 1500 : 750);
}

static int read_status(struct status *s)
{
    U st[WORDS(NEXUS_PlaybackStatus)];
    if (is_http && http_mapped) {
        *s = (struct status){ .pos = (U)http_position(), .state = http_paused || http_buffering ? 2u : 1u,
            .bytes = http_bytes, .rate = http_paused || http_buffering ? 0 : http_scan_rate,
            .first = (U)http_first, .last = (U)http_last };
        return 0;
    }
    if (!playback_started) return -1;
    memset(st, 0, sizeof st);
    if (NEXUS_Playback_GetStatus(playback, st)) return -1;
    s->pos = AT32(st, NEXUS_PlaybackStatus__position);
    s->state = AT32(st, NEXUS_PlaybackStatus__state);
    s->rate = (int)AT32(st, NEXUS_PlaybackStatus__trickModeSettings__rate);
    s->bytes = AT32(st, NEXUS_PlaybackStatus__bytesPlayed);
    s->first = AT32(st, NEXUS_PlaybackStatus__first);
    s->last = AT32(st, NEXUS_PlaybackStatus__last);
    load_buffer_metadata(NULL);
    if (timeshift && buffer_first > s->first) s->first = buffer_first;
    return 0;
}

/* Keep a seek target inside what the index covers. On the live buffer the end moves and
 * a seek past it is refused (RC=9 on the DVR, 24 Nov 2026), so stay 3 s short of it. */
static int clamp_target(const struct status *s, int target)
{
    if (s->last > s->first) {
        int lo = (int)s->first, hi = (int)s->last - (timeshift ? 3000 : 1000);
        if (hi < lo) hi = lo;
        if (target > hi) target = hi;
        if (target < lo) target = lo;
    }
    return target < 0 ? 0 : target;
}

static int seek_range(const struct status *s, int *lo, int *hi)
{
    if (s->last <= s->first) return !(has_index || timeshift);
    int margin = timeshift ? 3000 : 1000;
    if (timeshift && s->last - s->first <= (U)margin) return 0;
    *lo = (int)s->first; *hi = (int)s->last - margin;
    if (*hi < *lo) *hi = *lo;
    return 1;
}

static int safe_target(const struct status *s, int requested, int *target)
{
    int lo = 0, hi = 0x7fffffff;
    if (!seek_range(s, &lo, &hi)) return 0;
    *target = requested < lo ? lo : requested > hi ? hi : requested;
    return 1;
}

static int live_seek_controls(void) { return timeshift && buffer_meta && buffer_id; }

static int paused_now(const struct status *s) { return s->state == NEXUS_PlaybackState_ePaused || s->rate == 0; }

static void publish(void)
{
    struct status s;
    if (read_status(&s)) return;
    FILE *f = fopen("/tmp/player-status.new", "w");
    if (!f) return;
    fprintf(f, "POS=%u STATE=%u RATE=%d BYTES=%u TICK=%u SCRUB=%d VOL=%d MUTE=%d VTICK=%d FIRST=%u LAST=%u SEEKING=%d TARGET=%d NAVIGATED=%d REOPEN=%d BUFFERING=%d EDGE=%d LAG=%d AMUTE=%d AUDIO_RC=%d LIVE=%d\n",
            s.pos, s.state, s.rate, s.bytes, ++tick, scrub_active ? scrub_target : -1,
            audio_mode == NxClient_AudioOutputMode_ePcm ? vol_level : -1, vol_muted, vol_tick,
            s.first, s.last, seek_pending || seek_queued || (http_mapped && (http_pending || http_starting)),
            http_mapped && http_pending ? http_requested : http_mapped && http_starting ? http_target :
            http_reopen ? http_target : seek_queued ? seek_next : seek_pending ? seek_target : -1, navigated, http_reopen,
            http_buffering, http_edge, http_lag, start_muted, audio_last_rc, http_at_live);
    fclose(f);
    rename("/tmp/player-status.new", "/tmp/player-status");
}

static int trick(int rate)
{
    U t[WORDS(NEXUS_PlaybackTrickModeSettings)];
    memset(t, 0, sizeof t);
    NEXUS_Playback_GetDefaultTrickModeSettings(t);
    AT32(t, NEXUS_PlaybackTrickModeSettings__rate) = (U)rate;
    return NEXUS_Playback_TrickMode(playback, t);
}

static int send_seek(int target, const char *why, const struct status *s)
{
    int ok = 0;
    U pts = video_pts(&ok);
    int rc = NEXUS_Playback_Seek(playback, (U)target);
    fprintf(stderr, "PLAYER_SEEK REQUEST=%d FIRST=%u LAST=%u FROM=%u RC=%d REASON=%s\n",
            target, s->first, s->last, s->pos, rc, why);
    if (!rc && live_seek_controls()) {
        seek_pending = 1; seek_target = target; seek_since = now_ms(); seek_seen = 0;
        seek_pts_known = ok && strcmp(why, "START");
        seek_expected_pts = pts + (U)(((int64_t)target - s->pos) * 45);
    }
    return rc;
}

static int seek_request(int requested, const char *why)
{
    struct status s;
    int target;
    if (read_status(&s) || !safe_target(&s, requested, &target)) {
        fprintf(stderr, "PLAYER_SEEK_NOT_READY REQUEST=%d REASON=%s\n", requested, why);
        return -1;
    }
    fprintf(stderr, "PLAYER_SEEK_TARGET REQUEST=%d TARGET=%d FIRST=%u LAST=%u REASON=%s\n", requested, target, s.first, s.last, why);
    if (live_seek_controls() && seek_pending) {
        seek_next = target; seek_queued = target != seek_target;
        fprintf(stderr, "PLAYER_SEEK_QUEUED REQUEST=%d TARGET=%d FIRST=%u LAST=%u\n",
                requested, target, s.first, s.last);
        return 0;
    }
    if (live_seek_controls() && llabs((int64_t)target - s.pos) < 1000) {
        fprintf(stderr, "PLAYER_SEEK_LIMIT REQUEST=%d TARGET=%d FIRST=%u LAST=%u\n", requested, target, s.first, s.last);
        return 0;
    }
    if (strcmp(why, "START")) retarget_start_pts(target);
    return send_seek(target, why, &s);
}

static int user_paused;   /* paused by the viewer (not by reaching the end) */
static void play_normal(void) { level = 0; user_paused = 0; seek_rate = 1000; NEXUS_Playback_Play(playback); }

static void service_seek(long now)
{
    if (stopping) { seek_pending = seek_queued = 0; return; }
    if (!seek_pending) return;
    struct status s;
    if (read_status(&s)) return;
    int ok = 0;
    U pts = video_pts(&ok);
    int picture = user_paused || !seek_pts_known || (ok && llabs((int64_t)(int32_t)(pts-seek_expected_pts)) <= 3000*45);
    int near = llabs((int64_t)s.pos - seek_target) <= SEEK_POSITION_MS;
    seek_seen = now-seek_since >= SEEK_SETTLE_MS && near && picture ? seek_seen+1 : 0;
    if (seek_seen < 2 && now-seek_since < SEEK_TIMEOUT_MS) return;
    if (seek_seen < 2) {
        fprintf(stderr, "PLAYER_SEEK_TIMEOUT TARGET=%d POS=%u FIRST=%u LAST=%u\n", seek_target, s.pos, s.first, s.last);
        seek_pending = seek_queued = 0;
        if (user_paused) NEXUS_Playback_Pause(playback); else play_normal();
        return;
    }
    fprintf(stderr, "PLAYER_SEEK_SETTLED TARGET=%d POS=%u FIRST=%u LAST=%u\n", seek_target, s.pos, s.first, s.last);
    seek_pending = 0;
    if (seek_queued) {
        int target = seek_next; seek_queued = 0;
        if (seek_request(target, "QUEUED") || seek_pending) return;
    }
    if (seek_rate && seek_rate != 1000) trick(seek_rate);
    else if (user_paused) NEXUS_Playback_Pause(playback);
}

static void step_speed(int dir)
{
    int want = dir > 0 ? (level > 0 ? level + 1 : 1) : (level < 0 ? level - 1 : -1);
    if (want > STEPS) want = STEPS;
    if (want < -STEPS) want = -STEPS;
    int rate = (want > 0 ? 1 : -1) * ladder[(want > 0 ? want : -want) - 1] * 1000;
    if (live_seek_controls() && seek_pending) {
        level = want; seek_rate = rate; user_paused = 0;
        NEXUS_Playback_Play(playback);
        fprintf(stderr, "PLAYER_TRICK_QUEUED RATE=%d\n", rate);
        return;
    }
    int rc = trick(rate);
    if (!rc) { level = want; seek_rate = rate; user_paused = 0; }   /* rejected: the previous speed stays */
    fprintf(stderr, "PLAYER_TRICK SET=%d RC=%d\n", rate, rc);
}

static void skip(int delta)
{
    struct status s;
    if (read_status(&s)) return;
    int base = live_seek_controls() && seek_pending ? (seek_queued ? seek_next : seek_target) : (int)s.pos;
    int target = base + delta;
    int rc = seek_request(target, "SKIP");
    if (!paused_now(&s) && (s.rate != 1000 || seek_rate != 1000)) play_normal();   /* from FF/RW back to normal */
    fprintf(stderr, "PLAYER_SKIP FROM=%u REQUEST=%d RC=%d\n", s.pos, target, rc);
}

/* Paused: move the scrub target (quick presses in one direction: 30 s, then 1, 3, 5 min). */
static int scrub(int dir)
{
    struct status s;
    if (read_status(&s)) return 0;
    if (!scrub_active && !paused_now(&s)) return 0;
    long now = now_ms();
    int duration = env_int("PLAYER_DURATION_MS", 0);
    scrub_run = (scrub_active && dir == scrub_dir && now - scrub_last < 1200) ? scrub_run + 1 : 0;
    scrub_dir = dir;
    scrub_last = now;
    int step = live_seek_controls() ? 30000 : scrub_run < 4 ? 30000 : scrub_run < 8 ? 60000 : scrub_run < 14 ? 180000 : 300000;
    if (!scrub_active) scrub_target = live_seek_controls() && seek_pending ? (seek_queued ? seek_next : seek_target) : (int)s.pos;
    scrub_target += dir > 0 ? step : -step;
    if (scrub_target < 0) scrub_target = 0;
    if (duration > 0 && scrub_target > duration) scrub_target = duration;
    if (!safe_target(&s, scrub_target, &scrub_target)) return 1;
    scrub_active = 1;
    return 1;
}

static int scrub_commit(void)
{
    struct status s;
    if (!scrub_active) return 0;
    scrub_active = 0;
    if (!read_status(&s)) scrub_target = clamp_target(&s, scrub_target);   /* the live end may have moved */
    int rc = seek_request(scrub_target, "SCRUB");
    fprintf(stderr, "PLAYER_SCRUB_COMMIT TO=%d RC=%d\n", scrub_target, rc);
    return 1;
}

static int scrub_cancel(void) { int was = scrub_active; scrub_active = 0; return was; }

/* Fast-forward or rewind is running (any speed other than normal play or paused). */
static int in_trick(void)
{
    struct status s;
    if (level) return 1;
    return !read_status(&s) && !paused_now(&s) && s.rate != 1000;
}

static void toggle_pause(void)
{
    if (is_http) {
        if (http_mapped && http_starting) {
            pause_after_start = !pause_after_start;
            return;
        }
        http_paused = !http_paused;
        if (http_mapped) http_clock();
        else NEXUS_SimpleStcChannel_SetRate(stc, http_paused ? 0 : 1, 0);
        return;
    }
    struct status s;
    if (read_status(&s)) return;
    if (paused_now(&s)) play_normal();
    else { level = 0; seek_rate = 0; user_paused = 1; NEXUS_Playback_Pause(playback); }
}

/* The STB remote's NEC words (the same map player-controls.so translated from). */
enum { K_STOP = 0x32cd4664, K_BACK = 0x2ad54664, K_PLAY = 0x25da4664, K_OK = 0xc7384664, K_UP = 0x3dc24664,
       K_DOWN = 0x3bc44664, K_RIGHT = 0x3cc34664, K_LEFT = 0x3ec14664, K_FF = 0x33cc4664, K_RW = 0x22dd4664 };
#define SKIP_MS 30000

static void http_scan_stop(int paused)
{
    http_command++;
    http_scan_rate = 1000;http_scan_hold = http_scan_edge = level = 0;
    http_pending = 0;
    if (http_starting) { http_paused = 0;pause_after_start = paused; }
    else {
        http_paused = paused;
        start_muted = 0;
        if (audio && volume_apply()) { http_audio_failed = http_target_failed = stopping = 1; }
    }
    http_clock();
    fprintf(stderr,"PLAYER_STREAM_SCAN_END PAUSED=%d\n",paused);
}

static void http_scan_step(int direction)
{
    http_command++;
    int next = http_scan_rate != 1000 && level*direction > 0 ? abs(level)+1 : 1;
    if (next > STEPS) next = STEPS;
    level = next*direction;
    http_scan_rate = direction*ladder[next-1]*1000;
    http_scan_origin = http_position();http_scan_at = http_scan_last = now_ms();
    http_scan_edge = http_pending = http_paused = pause_after_start = 0;
    http_scan_hold = !http_starting;
    http_at_live = 0;navigated = 1;start_muted = 1;
    if (audio && volume_apply()) { http_audio_failed = http_target_failed = stopping = 1; }
    http_clock();
    fprintf(stderr,"PLAYER_STREAM_SCAN RATE=%d FROM=%d\n",http_scan_rate,http_scan_origin);
}

static void service_http_scan(long now)
{
    if (http_scan_rate == 1000 || http_starting || http_pending || http_buffering || http_paused || stopping ||
        (int32_t)((U)now-(U)http_scan_last) < 400) return;
    int32_t elapsed = (int32_t)((U)now-(U)http_scan_at);
    if (elapsed < 0) return;   /* A key may have armed the scan after this loop sampled now. */
    if (http_live && !load_stream_bounds(now)) return;
    int64_t desired = http_scan_origin+(int64_t)elapsed*http_scan_rate/1000;
    int target = desired < http_first ? http_first : desired > http_last ? http_last : (int)desired;
    http_scan_edge = http_scan_rate > 0 && desired >= http_last ? 1 :
                     http_scan_rate < 0 && desired <= http_first ? -1 : 0;
    http_requested = target;http_from = http_position();http_pending = 1;
    http_due = now;http_scan_last = now;
}

static void http_step(int direction)
{
    http_command++;
    if (http_scan_rate != 1000) http_scan_stop(0);
    int from = http_position();
    int64_t target = (int64_t)(http_pending ? http_requested : from) + direction*SKIP_MS;
    http_requested = target < 0 ? 0 : target > 0x7fffffff ? 0x7fffffff : (int)target;
    http_from = from;
    http_pending = 1;
    http_due = now_ms()+150;   /* Coalesce a burst before touching the decoder. */
    fprintf(stderr, "PLAYER_STREAM_STEP FROM=%d TARGET=%d PAUSED=%d\n", from, http_requested, http_paused);
}

static void poll_menu_focus(long now)
{
    if (!menu_focus_file) return;
    int mode = 0;
    FILE *f = fopen(menu_focus_file, "r");
    if (f) {
        char state[4] = {0};
        mode = 2;   /* Invalid state cannot leak menu navigation into playback. */
        if (fgets(state,sizeof state,f) && state[0] >= '0' && state[0] <= '2' &&
            state[1] == '\n' && !state[2] && fgetc(f) == EOF) mode = state[0]-'0';
        fclose(f);
    }
    if (mode) { menu_seen = 1; menu_seen_at = now; }
    if (mode != menu_mode) {
        int was_opaque = menu_mode == 2;
        menu_mode = mode;
        if (audio && (was_opaque || mode == 2) && volume_apply()) {
            http_audio_failed = stopping = 1;
            fprintf(stderr,"PLAYER_MENU_AUDIO_FAILED\n");
        }
        fprintf(stderr,"PLAYER_MENU_FOCUS MODE=%d\n",mode);
    }
}

static int menu_blocks_keys(long now)
{
    /* Drain the closing Back/OK press even if the menu clears its flag first. */
    return menu_focus_file && (menu_mode || (menu_seen && (U)((U)now-(U)menu_seen_at) < 200));
}

static void handle_key_from(U code, int remote)
{
    if (code && code == vol_keys[0]) { volume_change(1); return; }
    if (code && code == vol_keys[1]) { volume_change(-1); return; }
    if (code && code == vol_keys[2]) { volume_change(0); return; }
    if (menu_mode || (!remote && menu_blocks_keys(now_ms()))) return;
    if (code != K_STOP && code != K_BACK) service_seek(now_ms());
    if (!is_http && (code == K_LEFT || code == K_RIGHT || code == K_RW || code == K_FF)) navigated = 1;
    /* A new playback command supersedes the automatic startup pause. */
    if (!(is_http && http_mapped) && (code == K_PLAY || code == K_OK || code == K_UP || code == K_DOWN ||
        code == K_LEFT || code == K_RIGHT || code == K_RW || code == K_FF))
        pause_after_start = 0;
    switch (code) {
    case K_STOP: http_pending = http_reopen = http_scan_hold = http_scan_edge = 0;http_scan_rate = 1000; seek_pending = seek_queued = 0; scrub_cancel(); stopping = 1; break;
    case K_BACK: if (!scrub_cancel()) { http_pending = http_reopen = http_scan_hold = http_scan_edge = 0;http_scan_rate = 1000; seek_pending = seek_queued = 0; stopping = 1; } break;
    case K_PLAY: case K_OK:
        /* After FF/RW, Play/OK goes back to normal speed instead of pausing. */
        if (is_http && http_mapped && http_scan_rate != 1000) http_scan_stop(0);
        else if (!is_http && (scrub_commit() || in_trick())) play_normal(); else toggle_pause();
        break;
    case K_UP:
        if (is_http && http_mapped && http_scan_rate != 1000) { http_scan_stop(0);break; }
        if (is_http && http_mapped && http_starting) { pause_after_start = 0; break; }
        if (is_http) { if (http_paused) toggle_pause(); break; }
        scrub_commit(); play_normal(); break;
    case K_DOWN:
        if (is_http && http_mapped && http_scan_rate != 1000) { http_scan_stop(1);break; }
        if (is_http && http_mapped && http_starting) { pause_after_start = 1; break; }
        if (is_http) { if (!http_paused) toggle_pause(); break; }
        level = 0; seek_rate = 0; user_paused = 1; NEXUS_Playback_Pause(playback); break;
    case K_RIGHT: case K_LEFT:
        if (is_http) { if (http_mapped) http_step(code == K_RIGHT ? 1 : -1); break; }
        if (!scrub(code == K_RIGHT ? 1 : -1)) skip(code == K_RIGHT ? SKIP_MS : -SKIP_MS);
        break;
    case K_FF: case K_RW:
        if (is_http) { if (http_mapped) http_scan_step(code == K_FF ? 1 : -1); break; }
        scrub_cancel(); step_speed(code == K_FF ? 1 : -1); break;
    default: return;
    }
    fprintf(stderr, "PLAYER_KEY CODE=%08x\n", code);
}

static void handle_key(U code) { handle_key_from(code,0); }

static void poll_remote_keys(void)
{
    if (!remote_keys_file) return;
    FILE *f = fopen(remote_keys_file,"r");
    if (!f) return;
    if (fseek(f,remote_keys_offset,SEEK_SET)) { fclose(f);return; }
    for (int budget=0;budget<16 && !stopping;budget++) {
        char line[16];
        if (!fgets(line,sizeof line,f) || !strchr(line,'\n')) break; /* Retry a partial append next tick. */
        remote_keys_offset=ftell(f);
        U key=0;
        if (!strcmp(line,"UP\n")) key=K_UP;
        else if (!strcmp(line,"DOWN\n")) key=K_DOWN;
        else if (!strcmp(line,"LEFT\n")) key=K_LEFT;
        else if (!strcmp(line,"RIGHT\n")) key=K_RIGHT;
        else if (!strcmp(line,"OK\n")) key=K_OK;
        else if (!strcmp(line,"BACK\n")) key=K_BACK;
        else if (!strcmp(line,"STOP\n")) key=K_STOP;
        else if (!strcmp(line,"PAUSE\n") || !strcmp(line,"PLAY\n") || !strcmp(line,"PLAY_PAUSE\n")) key=K_PLAY;
        else if (!strcmp(line,"REWIND\n")) key=K_RW;
        else if (!strcmp(line,"FAST_FORWARD\n")) key=K_FF;
        else if (!strcmp(line,"SKIP_BACK\n")) key=K_LEFT;
        else if (!strcmp(line,"SKIP_FORWARD\n")) key=K_RIGHT;
        /* Logical web volume is independent of the learned physical IR codes and
         * remains available over menus. volume_change enforces HDMI audio mode. */
        else if (!strcmp(line,"VOL_UP\n")) volume_change(1);
        else if (!strcmp(line,"VOL_DOWN\n")) volume_change(-1);
        else if (!strcmp(line,"MUTE\n")) volume_change(0);
        if (key) handle_key_from(key,1);
    }
    fclose(f);
}

static void poll_keys(void)
{
    static long mode_checked;
    long mode_now = now_ms();
    poll_menu_focus(mode_now);
    poll_remote_keys();
    if (stopping) return;
    if (mode_now - mode_checked >= 500) {
        mode_checked = mode_now;
        int mode = phoenix_audio_preference();
        if (mode != audio_mode) {
            int rc = phoenix_audio_route(NxClient_GetAudioSettings, NxClient_SetAudioSettings, mode);
            if (!rc) { audio_mode = mode; volume_apply(); publish(); }
            fprintf(stderr, "PLAYER_AUDIO_MODE MODE=%d RC=%d\n", mode, rc);
        }
    }
    U codes[WORDS(NEXUS_InputRouterCode)];
    unsigned count = 0;
    if (!input) return;
    for (int guard = 0; guard < 8; guard++) {
        memset(codes, 0, sizeof codes);
        if (NEXUS_InputClient_GetCodes(input, codes, 1, &count) || !count) return;
        if (AT32(codes, NEXUS_InputRouterCode__deviceType) != NEXUS_InputRouterDevice_eIrInput) continue;
        if (AT32(codes, NEXUS_InputRouterCode__data__irInput__mode) != 16) continue;
        if (AT8(codes, NEXUS_InputRouterCode__data__irInput__repeat)) continue;   /* releases and repeats */
        U code = AT32(codes, NEXUS_InputRouterCode__data__irInput__code);
        fprintf(stderr, "PLAYER_IR CODE=%08x\n", code);
        handle_key(code);
        publish();
    }
}

static void enforce_buffer_window(void)
{
    struct status s;
    if (!timeshift || read_status(&s) || s.first >= s.last || s.pos >= s.first) return;
    int paused = paused_now(&s);
    seek_pending = seek_queued = 0;
    retarget_start_pts((int)s.first);
    if (s.rate < 0) { trick(1000); level = 0; }
    int rc = NEXUS_Playback_Seek(playback, (U)clamp_target(&s, (int)s.first));
    if (paused) NEXUS_Playback_Pause(playback);
    fprintf(stderr, "PLAYER_BUFFER_OVERTAKEN TO=%u RC=%d\n", s.first, rc);
}

/* ---- Start on one picture (PLAYER_START_PTS) ---- */
static U start_pts;          /* picture to start on, 0 none */
static int start_pts_position;
static long start_pts_since; /* when the wait began, 0 when not waiting */
static int start_pts_missed;

/* 45 kHz PTS of the picture on screen; *ok is 0 when the decoder has none yet. */
static U video_pts(int *ok)
{
    U st[WORDS(NEXUS_VideoDecoderStatus)];
    *ok = 0;
    if (!video || !vstarted) return 0;
    memset(st, 0, sizeof st);
    if (NEXUS_SimpleVideoDecoder_GetStatus(video, st) || !AT8(st, NEXUS_VideoDecoderStatus__started)) return 0;
    if (http_mapped && http_wait_fresh) {
        U count = AT32(st, NEXUS_VideoDecoderStatus__numDecoded);
        if (!count || count == http_decode_count) return 0;
        http_wait_fresh = 0;
    }
    if (AT32(st, NEXUS_VideoDecoderStatus__ptsType) == NEXUS_PtsType_eInterpolatedFromInvalidPTS) return 0;
    *ok = 1;
    return AT32(st, NEXUS_VideoDecoderStatus__pts);
}

/* Hold the last picture when the source changes (seek, stop), as the live decode does. */
static int hold_last_picture(void)
{
    U vs[WORDS(NEXUS_VideoDecoderSettings)];
    if (!video) return -1;
    memset(vs, 0, sizeof vs);
    NEXUS_SimpleVideoDecoder_GetSettings(video, vs);
    AT32(vs, NEXUS_VideoDecoderSettings__channelChangeMode) = NEXUS_VideoDecoder_ChannelChangeMode_eHoldUntilFirstPicture;
    AT8(vs, NEXUS_VideoDecoderSettings__freeze) = 0;
    return NEXUS_SimpleVideoDecoder_SetSettings(video, vs);
}

/* Show nothing before start_pts; sound stays muted until it is up. */
static void arm_start_pts(const char *when)
{
    if ((!start_pts && !http_mapped) || !video) return;
    start_pts_missed = 0;
    int rc = NEXUS_SimpleVideoDecoder_SetStartPts(video, start_pts);
    if (!start_muted && audio) {
        start_muted = 1;
        if (volume_apply() && http_mapped) http_audio_failed = 1;
    }
    start_pts_since = now_ms();
    fprintf(stderr, "PLAYER_START_PTS PTS=%u WHEN=%s RC=%d\n", start_pts, when, rc);
}

static void retarget_start_pts(int target)
{
    if (!start_pts_since || !start_pts) return;
    start_pts += (U)(((int64_t)target-start_pts_position)*45);
    start_pts_position = target;
    arm_start_pts("NEW_TARGET");
}

/* Called from the main loop: 1 once the start picture is up (or the wait gave up). */
#define START_PTS_WAIT_MS 5000
static int start_pts_settled(long now)
{
    int ok = 0;
    if (!start_pts_since) return 0;
    U pts = video_pts(&ok);
    int32_t delta = (int32_t)(pts-start_pts);
    int reached = ok && delta >= 0 && (!http_mapped || delta <= 2000*45);
    if (!reached && now - start_pts_since < START_PTS_WAIT_MS) return 0;
    fprintf(stderr, "PLAYER_START_PTS_%s WAITED_MS=%ld PTS=%u TARGET=%u ERROR_MS=%d\n", reached ? "REACHED" : "MISSED",
            now - start_pts_since, pts, start_pts, ok ? (int)((int32_t)(pts - start_pts) / 45) : 0);
    start_pts_since = 0;
    start_pts_missed = !reached;
    if (start_muted && (reached || !http_mapped) && (!http_mapped || http_scan_rate == 1000)) {
        start_muted = 0;
        int rc = volume_apply();
        if (http_mapped && rc) {
            start_muted = 1;
            http_audio_failed = 1;
            fprintf(stderr, "PLAYER_STREAM_AUDIO_UNMUTE_FAILED RC=%d\n", rc);
        }
    }
    return 1;
}

static void service_http_start(long now)
{
    if (!http_mapped) return;
    int starting = http_starting;
    int ready = start_pts_since ? start_pts_settled(now) : http_bytes != 0;
    if (ready && (start_pts_missed || http_audio_failed)) {
        http_target_failed = stopping = 1;
        fprintf(stderr, "PLAYER_STREAM_TARGET_FAILED\n");
        return;
    }
    if (ready) http_starting = 0;
    if (ready && starting && http_scan_rate != 1000) {
        http_scan_hold = 1;http_clock();
        if (http_scan_edge) http_scan_stop(http_scan_edge < 0);
    }
    if (ready && pause_after_start) {
        pause_after_start = 0;
        http_paused = 1;
        http_clock();
        fprintf(stderr, "PLAYER_STREAM_PAUSED POS=%d\n", http_position());
    }
}

/* ---- Set-up and tear-down ---- */
static void cleanup(void)
{
    if (playback_started) NEXUS_Playback_Stop(playback);
    if (pump_started) NEXUS_Playpump_Stop(pump);
    if (astarted) NEXUS_SimpleAudioDecoder_Stop(audio);
    if (vstarted) NEXUS_SimpleVideoDecoder_Stop(video);
    if (audio) NEXUS_SimpleAudioDecoder_SetStcChannel(audio, NULL);
    if (video) NEXUS_SimpleVideoDecoder_SetStcChannel(video, NULL);
    if (playback) { NEXUS_Playback_CloseAllPidChannels(playback); NEXUS_Playback_Destroy(playback); }
    else if (pump) {
        if (vpid_ch) NEXUS_Playpump_ClosePidChannel(pump, vpid_ch);
        if (apid_ch) NEXUS_Playpump_ClosePidChannel(pump, apid_ch);
        if (pcr_ch) NEXUS_Playpump_ClosePidChannel(pump, pcr_ch);
    }
    if (file) NEXUS_FilePlay_Close(file);
    if (pump) NEXUS_Playpump_Close(pump);
    if (stc) NEXUS_SimpleStcChannel_Destroy(stc);
    if (audio) NEXUS_SimpleAudioDecoder_Release(audio);
    if (video) NEXUS_SimpleVideoDecoder_Release(video);
    if (input) NEXUS_InputClient_Release(input);
    if (connected) NxClient_Disconnect(connect_id);
    if (window) NEXUS_SurfaceClient_ReleaseVideoWindow(window);
    if (surface) NEXUS_SurfaceClient_Release(surface);
    if (extra_display_allocated) NxClient_Free(extra_display);
    if (allocated) NxClient_Free(alloc_results);
    if (http_fd >= 0) close(http_fd);
}

static int decoders(void)
{
    U as[WORDS(NxClient_AllocSettings)], cs[WORDS(NxClient_ConnectSettings)], ss[WORDS(NEXUS_SimpleStcChannelSettings)];
    memset(as, 0, sizeof as);
    NxClient_GetDefaultAllocSettings(as);
    AT32(as, NxClient_AllocSettings__simpleVideoDecoder) = av.vpid ? 1 : 0;
    AT32(as, NxClient_AllocSettings__simpleAudioDecoder) = av.apid ? 1 : 0;
    int shared = http_mapped ? env_int("PLAYER_SHARED_SURFACE_CLIENT",-1) : -1;
    if (shared < 0 || shared > 65535) shared=-1;
    AT32(as, NxClient_AllocSettings__surfaceClient) = shared < 0 ? 1 : 0;
    AT32(as, NxClient_AllocSettings__inputClient) = 1;
    if (NxClient_Alloc(as, alloc_results)) return 1;
    allocated = 1;
    unsigned scid = shared < 0 ? AT32(alloc_results, RESULT_SURFACE_ID) : (unsigned)shared;
    unsigned vid = AT32(alloc_results, RESULT_VIDEO_ID);
    unsigned aid = AT32(alloc_results, RESULT_AUDIO_ID), iid = AT32(alloc_results, RESULT_INPUT_ID);
    if (shared < 0) {
        surface = NEXUS_SurfaceClient_Acquire(scid);
        if (!surface) return 2;
        window = NEXUS_SurfaceClient_AcquireVideoWindow(surface, 0);
    }   /* A shared window remains acquired and owned by the live tuner. */
    memset(cs, 0, sizeof cs);
    NxClient_GetDefaultConnectSettings(cs);   /* no audio encoder, no secondary output */
    if (av.vpid) {
        AT32(cs, CONNECT_VIDEO_ID) = vid;
        AT32(cs, CONNECT_VIDEO_SURFACE) = scid;
        AT32(cs, CONNECT_VIDEO_WINDOW) = 0;
    }
    if (av.apid) AT32(cs, NxClient_ConnectSettings__simpleAudioDecoder__id) = aid;
    int connect_rc=NxClient_Connect(cs, &connect_id);
    if (connect_rc && shared >= 0) {
        /* Older servers may refuse a cross-client window. Preserve playback with
         * an owned display instead; the ordinary short handoff blank may remain. */
        U display_as[WORDS(NxClient_AllocSettings)];memset(display_as,0,sizeof display_as);
        NxClient_GetDefaultAllocSettings(display_as);
        AT32(display_as,NxClient_AllocSettings__surfaceClient)=1;
        if(NxClient_Alloc(display_as,extra_display))return 2;
        extra_display_allocated=1;
        scid=AT32(extra_display,RESULT_SURFACE_ID);
        surface=NEXUS_SurfaceClient_Acquire(scid);if(!surface)return 2;
        window=NEXUS_SurfaceClient_AcquireVideoWindow(surface,0);
        AT32(cs,CONNECT_VIDEO_SURFACE)=scid;
        connect_rc=NxClient_Connect(cs,&connect_id);
        fprintf(stderr,"PLAYER_SHARED_WINDOW_FALLBACK RC=%d\n",connect_rc);
    } else if(shared >= 0 && !connect_rc) fprintf(stderr,"PLAYER_SHARED_WINDOW SURFACE=%u\n",scid);
    if (connect_rc) return 3;
    connected = 1;
    audio_mode = phoenix_audio_preference();
    fprintf(stderr, "PLAYER_AUDIO_MODE MODE=%d RC=%d\n", audio_mode, phoenix_audio_route(NxClient_GetAudioSettings, NxClient_SetAudioSettings, audio_mode));
    if (av.vpid && !(video = NEXUS_SimpleVideoDecoder_Acquire(vid))) return 4;
    if (video) fprintf(stderr, "PLAYER_HOLD_MODE RC=%d\n", hold_last_picture());
    if (av.apid && !(audio = NEXUS_SimpleAudioDecoder_Acquire(aid))) av.apid = 0;
    input = NEXUS_InputClient_Acquire(iid);   /* no remote: playback still works */
    stc = NEXUS_SimpleStcChannel_Create(NULL);
    if (!stc) return 5;
    memset(ss, 0, sizeof ss);
    NEXUS_SimpleStcChannel_GetSettings(stc, ss);
    AT32(ss, NEXUS_SimpleStcChannelSettings__mode) = NEXUS_StcChannelMode_eAuto;
    AT32(ss, NEXUS_SimpleStcChannelSettings__modeSettings__Auto__transportType) = NEXUS_TransportType_eTs;
    if (NEXUS_SimpleStcChannel_SetSettings(stc, ss)) return 6;
    if (video && NEXUS_SimpleVideoDecoder_SetStcChannel(video, stc)) return 7;
    if (audio && NEXUS_SimpleAudioDecoder_SetStcChannel(audio, stc)) { NEXUS_SimpleAudioDecoder_Release(audio); audio = NULL; av.apid = 0; }
    return 0;
}

static int start_decoders(void)
{
    U vs[WORDS(NEXUS_SimpleVideoDecoderStartSettings)], au[WORDS(NEXUS_SimpleAudioDecoderStartSettings)];
    if (video) {
        memset(vs, 0, sizeof vs);
        NEXUS_SimpleVideoDecoder_GetDefaultStartSettings(vs);
        AT32(vs, NEXUS_SimpleVideoDecoderStartSettings__settings__pidChannel) = (U)(uintptr_t)vpid_ch;
        AT32(vs, NEXUS_SimpleVideoDecoderStartSettings__settings__codec) = av.vcodec;
        if (NEXUS_SimpleVideoDecoder_Start(video, vs)) return 10;
        vstarted = 1;
    }
    if (audio && apid_ch) {
        int gain_rc = volume_apply();   /* unity/unmuted base, then the saved level */
        if (http_mapped && gain_rc) return 41;
        memset(au, 0, sizeof au);
        NEXUS_SimpleAudioDecoder_GetDefaultStartSettings(au);
        AT32(au, NEXUS_SimpleAudioDecoderStartSettings__primary__pidChannel) = (U)(uintptr_t)apid_ch;
        AT32(au, NEXUS_SimpleAudioDecoderStartSettings__primary__codec) = av.acodec;
        int audio_rc = NEXUS_SimpleAudioDecoder_Start(audio, au);
        if (http_mapped) fprintf(stderr, "PLAYER_AUDIO_START RC=%d\n", audio_rc);
        if (!audio_rc) {
            astarted = 1;
            if (http_mapped && volume_apply()) return 41;
        }
        else if (http_mapped) return 42;
    }
    return 0;
}

static int start_file(const char *path, const char *index)
{
    U ps[WORDS(NEXUS_PlaybackSettings)], pc[WORDS(NEXUS_PlaybackPidChannelSettings)];
    if (!(pump = NEXUS_Playpump_Open(NEXUS_ANY_ID, NULL))) return 20;
    if (!(playback = NEXUS_Playback_Create())) return 21;
    if (!(file = NEXUS_FilePlay_OpenPosix(path, index))) return 22;
    memset(ps, 0, sizeof ps);
    NEXUS_Playback_GetSettings(playback, ps);
    AT32(ps, NEXUS_PlaybackSettings__playpump) = (U)(uintptr_t)pump;
    AT32(ps, NEXUS_PlaybackSettings__simpleStcChannel) = (U)(uintptr_t)stc;
    AT32(ps, NEXUS_PlaybackSettings__playpumpSettings__transportType) = NEXUS_TransportType_eTs;
    AT8(ps, NEXUS_PlaybackSettings__stcTrick) = 1;
    AT8(ps, NEXUS_PlaybackSettings__timeshifting) = (unsigned char)timeshift;
    /* A finished file ends playback (play -once); a growing one waits for more data. */
    AT32(ps, NEXUS_PlaybackSettings__endOfStreamAction) = timeshift ? NEXUS_PlaybackLoopMode_ePlay : NEXUS_PlaybackLoopMode_ePause;
    AT32(ps, NEXUS_PlaybackSettings__beginningOfStreamAction) = NEXUS_PlaybackLoopMode_ePlay;
    AT32(ps, NEXUS_PlaybackSettings__endOfStreamCallback__callback) = (U)(uintptr_t)on_end_of_stream;
    if (timeshift && getenv("PLAYER_EOS_GAP_MS"))
        AT32(ps, NEXUS_PlaybackSettings__timeshiftingSettings__endOfStreamGap) = (U)env_int("PLAYER_EOS_GAP_MS", 0);
    if (NEXUS_Playback_SetSettings(playback, ps)) return 23;
    if (video) {
        memset(pc, 0, sizeof pc);
        NEXUS_Playback_GetDefaultPidChannelSettings(pc);
        AT32(pc, NEXUS_PlaybackPidChannelSettings__pidSettings__pidType) = NEXUS_PidType_eVideo;
        AT32(pc, NEXUS_PlaybackPidChannelSettings__pidTypeSettings__video__simpleDecoder) = (U)(uintptr_t)video;
        AT32(pc, NEXUS_PlaybackPidChannelSettings__pidTypeSettings__video__codec) = av.vcodec;
        AT8(pc, NEXUS_PlaybackPidChannelSettings__pidTypeSettings__video__index) = index ? 1 : 0;
        if (!(vpid_ch = NEXUS_Playback_OpenPidChannel(playback, av.vpid, pc))) return 24;
    }
    if (audio) {
        memset(pc, 0, sizeof pc);
        NEXUS_Playback_GetDefaultPidChannelSettings(pc);
        AT32(pc, NEXUS_PlaybackPidChannelSettings__pidSettings__pidType) = NEXUS_PidType_eAudio;
        AT32(pc, NEXUS_PlaybackPidChannelSettings__pidTypeSettings__audio__simpleDecoder) = (U)(uintptr_t)audio;
        apid_ch = NEXUS_Playback_OpenPidChannel(playback, av.apid, pc);
    }
    int rc = start_decoders();
    if (rc) return rc;
    /* Only with a start point to seek to: from the file's start the wait could be long. */
    start_pts = video && env_int("PLAYER_START_MS", 0) > 0 ? env_u32("PLAYER_START_PTS") : 0;
    arm_start_pts("START");   /* before any data, so the file's first picture never shows */
    if (NEXUS_Playback_Start(playback, file, NULL)) return 25;
    playback_started = 1;
    int requested = env_int("PLAYER_START_MS", 0), target = requested, start;
    has_index = index != NULL;
    struct status bounds;
    long deadline = now_ms()+5000;
    while (has_index && (read_status(&bounds) || !safe_target(&bounds, requested, &target))) {
        if (stopping) return 0;
        if (now_ms() >= deadline) {
            fprintf(stderr, "PLAYER_INDEX_NOT_READY REQUEST=%d\n", requested);
            return 26;
        }
        poll_keys(); sleep_ms(20);
    }
    if (has_index) fprintf(stderr, "PLAYER_INDEX_BOUNDS REQUEST=%d TARGET=%d FIRST=%u LAST=%u\n", requested, target, bounds.first, bounds.last);
    start_pts_position = target;
    if (start_pts && target != requested) {
        start_pts += (U)(((int64_t)target-requested)*45);
        arm_start_pts("CLAMP");
    }
    start = target - (start_pts ? env_int("PLAYER_START_PTS_LEAD_MS", 2000) : 0);
    if (has_index && !safe_target(&bounds, start, &start)) return 26;
    if (start > 0) {
        int rc = seek_request(start, "START");
        fprintf(stderr, "PLAYER_RESUME TO=%d RC=%d\n", start, rc);
        if (rc) return 27;
        arm_start_pts("SEEK");
    }
    int initial_rate = initial_player_rate();
    navigated = env_int("PLAYER_NAVIGATED", 0) == 1;
    for (int i = 0; i < STEPS; i++) if (initial_rate == ladder[i]*1000 || initial_rate == -ladder[i]*1000) {
        level = (initial_rate > 0 ? 1 : -1)*(i+1); seek_rate = initial_rate; user_paused = 0;
        if (!seek_pending) trick(initial_rate);
    }
    return 0;
}

static int open_http_pump(void)
{
    U ps[WORDS(NEXUS_PlaypumpSettings)], pc[WORDS(NEXUS_PlaypumpOpenPidChannelSettings)];
    if (!(pump = NEXUS_Playpump_Open(NEXUS_ANY_ID, NULL))) return 30;
    memset(ps, 0, sizeof ps);
    NEXUS_Playpump_GetSettings(pump, ps);
    AT32(ps, NEXUS_PlaypumpSettings__transportType) = NEXUS_TransportType_eTs;
    if (NEXUS_Playpump_SetSettings(pump, ps)) return 31;
    if (video) {
        memset(pc, 0, sizeof pc);
        NEXUS_Playpump_GetDefaultOpenPidChannelSettings(pc);
        AT32(pc, NEXUS_PlaypumpOpenPidChannelSettings__pidType) = NEXUS_PidType_eVideo;
        if (!(vpid_ch = NEXUS_Playpump_OpenPidChannel(pump, av.vpid, pc))) return 32;
    }
    if (audio) {
        memset(pc, 0, sizeof pc);
        NEXUS_Playpump_GetDefaultOpenPidChannelSettings(pc);
        AT32(pc, NEXUS_PlaypumpOpenPidChannelSettings__pidType) = NEXUS_PidType_eAudio;
        AT32(pc, NEXUS_PlaypumpOpenPidChannelSettings__pidTypeSettings__audio__codec) = av.acodec;
        apid_ch = NEXUS_Playpump_OpenPidChannel(pump, av.apid, pc);
        if (!apid_ch && http_mapped) {
            fprintf(stderr, "PLAYER_AUDIO_PID_FAILED\n");
            return 44;
        }
    }
    return 0;
}

/* Retain decoder leases, input, surface, window and NxClient connection. Holding
 * the last picture spans the pump/clock reset until the new target is decoded. */
static int switch_http_stream(const struct stream_plan *plan)
{
    int paused = http_paused || pause_after_start;
    if (video && hold_last_picture()) return 37;
    start_muted = 1;
    if (audio && volume_apply()) return 41;
    if (pump_started) { NEXUS_Playpump_Stop(pump); pump_started = 0; }
    if (astarted) { NEXUS_SimpleAudioDecoder_Stop(audio); astarted = 0; }
    if (vstarted) { NEXUS_SimpleVideoDecoder_Stop(video); vstarted = 0; }
    if (audio) NEXUS_SimpleAudioDecoder_SetStcChannel(audio, NULL);
    if (video) NEXUS_SimpleVideoDecoder_SetStcChannel(video, NULL);
    if (vpid_ch) NEXUS_Playpump_ClosePidChannel(pump, vpid_ch);
    if (apid_ch) NEXUS_Playpump_ClosePidChannel(pump, apid_ch);
    if (pcr_ch) NEXUS_Playpump_ClosePidChannel(pump, pcr_ch);
    vpid_ch = apid_ch = pcr_ch = NULL;
    if (pump) { NEXUS_Playpump_Close(pump); pump = NULL; }
    if (stc) { NEXUS_SimpleStcChannel_Destroy(stc); stc = NULL; }
    stc = NEXUS_SimpleStcChannel_Create(NULL);
    if (!stc) return 38;
    U ss[WORDS(NEXUS_SimpleStcChannelSettings)];
    memset(ss, 0, sizeof ss);
    NEXUS_SimpleStcChannel_GetSettings(stc, ss);
    AT32(ss, NEXUS_SimpleStcChannelSettings__mode) = NEXUS_StcChannelMode_eAuto;
    AT32(ss, NEXUS_SimpleStcChannelSettings__modeSettings__Auto__transportType) = NEXUS_TransportType_eTs;
    if (NEXUS_SimpleStcChannel_SetSettings(stc, ss) ||
        (video && NEXUS_SimpleVideoDecoder_SetStcChannel(video, stc)) ||
        (audio && NEXUS_SimpleAudioDecoder_SetStcChannel(audio, stc))) return 39;
    int rc = open_http_pump();
    if (rc) return rc;
    rc = start_decoders();
    if (rc) return rc;
    if (video) {
        U status[WORDS(NEXUS_VideoDecoderStatus)];
        memset(status, 0, sizeof status);
        NEXUS_SimpleVideoDecoder_GetStatus(video, status);
        http_decode_count = AT32(status, NEXUS_VideoDecoderStatus__numDecoded);
        http_wait_fresh = 1;
    }
    http_origin_ms = (int)plan->anchor;
    http_origin_pts = plan->anchor_pts;
    http_target = (int)plan->target;
    http_first = (int)plan->first;
    http_last = (int)plan->last;
    http_edge = (int)plan->edge;
    http_starting = 1;
    http_at_live = 0;
    http_scan_hold = 0;
    http_buffering = 0;
    http_meta_at = 0;
    http_paused = 0;   /* Feed to the new target before restoring the pause. */
    pause_after_start = paused;
    start_pts = plan->target_pts;
    arm_start_pts("STREAM_SEEK");
    if (NEXUS_Playpump_Start(pump)) return 33;
    pump_started = 1;
    navigated = 1;
    return 0;
}

/* 0: unchanged, 1: switched, negative: hardware failure. A map gap/no-op never
 * tears down the current stream. Probe the replacement before changing hardware. */
static int service_http_seek(unsigned char *head, size_t *n)
{
    if (!http_pending || stopping || http_starting || now_ms() < http_due) return 0;
    http_pending = 0;
    U intent = http_command;
    char url[512];
    if (!http_url || strlen(http_url) > 255) return 0;
    snprintf(url, sizeof url, "%s?target=%d&from=%d%s", http_url, http_requested, http_from,
             http_scan_rate == 1000 ? "" : "&scan=1");
    static unsigned char replacement[64*1024];
    struct stream_plan plan;
    size_t got = 0;
    int fd = http_open_plan(url, replacement, sizeof replacement, &got, &plan);
    if (fd < 0) {
        fprintf(stderr, "PLAYER_STREAM_SEEK_UNCHANGED TARGET=%d\n", http_requested);
        if (http_scan_edge && (http_scan_edge > 0 ? http_from >= http_last-100 : http_from <= http_first+100))
            http_scan_stop(http_scan_edge < 0);
        return 0;
    }
    struct media candidate = {0};
    long deadline = now_ms()+1000;
    while (!stopping && !probe_buffer(replacement, got, &candidate) && got < sizeof replacement && now_ms() < deadline) {
        ssize_t count = recv(fd, replacement+got, sizeof replacement-got, 0);
        if (count <= 0) break;
        got += (size_t)count;
    }
    /* Drain pending remote codes before committing: Stop wins over any seek. */
    poll_keys();
    if (stopping || http_pending || intent != http_command || !candidate.found || candidate.vpid != av.vpid ||
        candidate.vcodec != av.vcodec || candidate.apid != av.apid || candidate.acodec != av.acodec) {
        close(fd);
        fprintf(stderr, "PLAYER_STREAM_SEEK_UNCHANGED TARGET=%d\n", http_requested);
        return 0;
    }
    int rc = switch_http_stream(&plan);
    if (rc) { close(fd); return -rc; }
    if (http_fd >= 0) close(http_fd);
    http_fd = fd;
    memcpy(head, replacement, got);
    *n = got;
    fprintf(stderr, "PLAYER_STREAM_SEEK TARGET=%u FIRST=%u LAST=%u PROCESS=%ld\n",
            plan.target, plan.first, plan.last, (long)getpid());
    return 1;
}

static int start_http(unsigned char *head, size_t n)
{
    if (http_mapped) {
        start_muted = 1;
        http_origin_ms = env_int("PLAYER_STREAM_ANCHOR_MS", 0);
        http_origin_pts = env_u32("PLAYER_STREAM_ANCHOR_PTS");
        http_target = env_int("PLAYER_START_MS", http_origin_ms);
        http_first = env_int("PLAYER_STREAM_FIRST_MS", 0);
        http_last = env_int("PLAYER_STREAM_LAST_MS", 0);
        http_edge = env_int("PLAYER_STREAM_EDGE_MS", 0);
        if (http_live && (http_first > http_target || http_target > http_last ||
            http_last > http_edge || http_edge-http_last < STREAM_REFILL_MS || !load_stream_bounds(now_ms()))) return 43;
    }
    int rc = open_http_pump();
    if (rc) return rc;
    rc = start_decoders();
    if (rc) return rc;
    if (http_mapped) {
        http_starting = 1;
        start_pts = env_u32("PLAYER_START_PTS");
        arm_start_pts("STREAM_START");
        navigated = env_int("PLAYER_NAVIGATED",0) == 1;
        int rate = initial_player_rate();
        for (int i = 0; i < STEPS; i++) if (rate == ladder[i]*1000 || rate == -ladder[i]*1000) {
            level = (rate < 0 ? -1 : 1)*i;
            http_scan_step(rate < 0 ? -1 : 1);
            break;
        }
    }
    if (NEXUS_Playpump_Start(pump)) return 33;
    pump_started = 1;
    /* Feed what the probe already read, then the socket, as space appears in the FIFO. */
    size_t done = 0, empty = 0;
    int eof = 0;
    long drained = 0, keys_at = 0, status_at = 0;
    while (!stopping) {
        if (http_mapped) {
            long now = now_ms();
            poll_keys();
            if (stopping) break;
            service_http_scan(now_ms());
            int switched = service_http_seek(head, &n);
            if (switched < 0) return -switched;
            if (switched) { done = empty = 0; eof = 0; drained = 0; }
            service_http_start(now);
            service_http_buffer(now_ms());
            if (stopping) break;
            if (now-status_at >= 200) { status_at = now; publish(); }
        }
        void *buf = NULL;
        size_t room = 0;
        if (NEXUS_Playpump_GetBuffer(pump, &buf, &room)) return 34;
        if (room > empty) empty = room;
        if (http_paused || http_buffering || http_scan_hold || !room) { poll_keys(); sleep_ms(20); continue; }
        size_t put = 0;
        if (done < n) {
            put = n - done < room ? n - done : room;
            memcpy(buf, head + done, put);
            done += put;
        } else if (!eof) {
            ssize_t r = recv(http_fd, buf, room, MSG_DONTWAIT);
            if (r > 0) put = (size_t)r;
            else if (r == 0 || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) eof = 1;
        }
        if (put) {
            if (NEXUS_Playpump_WriteComplete(pump, 0, put)) return 35;
            http_bytes += (U)put;
            if (now_ms() - keys_at >= 20) { keys_at = now_ms(); poll_keys(); }
            continue;
        }
        if (eof) {   /* end of the stream: finish when the FIFO has drained */
            if (room >= empty) { if (!drained) drained = now_ms(); else if (now_ms() - drained > 2000) break; }
            else drained = 0;
        }
        poll_keys();
        sleep_ms(10);
    }
    return http_target_failed ? 36 : 0;
}

/* A recording has finished when playback sits within END_NEAR_MS of the end of its index
 * for END_HOLD_MS while that end stays put and the position makes no real progress. At the
 * end of a recording, playback on the DVR replayed its last second over and over instead of
 * returning to the menu (Nov 2026). A recording still being written moves the index end, so
 * it carries on, and a pause by the viewer is left alone. */
#define END_NEAR_MS 2000
#define END_HOLD_MS 3000
static U end_last, end_pos;
static long end_since;

static int at_end(const struct status *s, long now)
{
    if (user_paused || s->last <= s->first || s->pos + END_NEAR_MS < s->last) { end_since = 0; return 0; }
    if (!end_since || s->last != end_last || s->pos > end_pos + 1000) {
        end_since = now; end_last = s->last; end_pos = s->pos;
        return 0;
    }
    return now - end_since >= END_HOLD_MS;
}

static unsigned audio_codec(const char *name)
{
    static const struct { const char *name; unsigned codec; } map[] = {
        { "mpeg", NEXUS_AudioCodec_eMpeg }, { "mp3", NEXUS_AudioCodec_eMp3 }, { "aac", NEXUS_AudioCodec_eAacAdts },
        { "aacplus", NEXUS_AudioCodec_eAacPlusLoas }, { "ac3", NEXUS_AudioCodec_eAc3 }, { "ac3plus", NEXUS_AudioCodec_eAc3Plus } };
    for (unsigned i = 0; i < sizeof map / sizeof map[0]; i++) if (!strcmp(name, map[i].name)) return map[i].codec;
    return 0;
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "--features")) {
        puts("PHOENIX_PLAYER_FEATURES mapped-stream-v4 live-menu-focus-v1 shared-live-window-v1 web-remote-v1");
        return 0;
    }
    const char *target = NULL, *index = NULL;
    int probe_only = 0;
    int force_vpid = -1, force_apid = -1;
    unsigned force_acodec = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "-timeshift")) timeshift = 1;
        else if (!strcmp(argv[i], "--probe-only")) probe_only = 1;
        else if (!strcmp(argv[i], "-once")) continue;
        else if (!strcmp(argv[i], "-gui") && i + 1 < argc) i++;
        else if (!strcmp(argv[i], "-video") && i + 1 < argc) force_vpid = (int)parse_uint(argv[++i], NULL);
        else if (!strcmp(argv[i], "-audio") && i + 1 < argc) force_apid = (int)parse_uint(argv[++i], NULL);
        else if (!strcmp(argv[i], "-audio_type") && i + 1 < argc) force_acodec = audio_codec(argv[++i]);
        else if (argv[i][0] == '-') { fprintf(stderr, "PLAYER_OPTION_IGNORED %s\n", argv[i]); }
        else if (!target) target = argv[i];
        else if (!index) index = argv[i];
    }
    if (!target) { fprintf(stderr, "Usage: phoenix-player [-timeshift] [-audio PID -audio_type NAME] TARGET [INDEX]\n"); return 64; }
    signal(SIGTERM, stop_signal);
    signal(SIGINT, stop_signal);
    signal(SIGPIPE, SIG_IGN);
    is_http = !strncmp(target, "http://", 7);
    http_mapped = is_http && env_int("PLAYER_STREAMED_TIMESHIFT", 0) == 1;
    http_live = http_mapped && env_int("PLAYER_STREAM_LIVE", 0) == 1;
    http_meta_path = getenv("PLAYER_STREAM_META");
    http_session = getenv("PLAYER_STREAM_SESSION");
    http_generation = env_u32("PLAYER_STREAM_GENERATION");
    http_url = http_mapped ? target : NULL;
    static unsigned char head[2 * 1024 * 1024];
    size_t head_n = 0;
    int rc = 0;
    if (is_http) {
        http_fd = http_open(target, head, sizeof head, &head_n);
        if (http_fd < 0) return 2;
        while (!stopping && !probe_buffer(head, head_n, &av) && head_n < sizeof head) {
            ssize_t r = recv(http_fd, head + head_n, sizeof head - head_n, 0);
            if (r <= 0) break;
            head_n += (size_t)r;
        }
        av.found = av.found || probe_buffer(head, head_n, &av);
    } else {
        buffer_meta = getenv("PLAYER_BUFFER_META");
        buffer_id = getenv("PLAYER_BUFFER_ID");
        buffer_first = 0;
        if (!load_buffer_metadata(&av)) probe_file(target, &av);
    }
    if (force_vpid > 0) { av.vpid = (unsigned)force_vpid; if (!av.vcodec) av.vcodec = NEXUS_VideoCodec_eMpeg2; }
    if (force_apid > 0) { av.apid = (unsigned)force_apid; if (force_acodec) av.acodec = force_acodec; }
    if (!av.vpid && !av.apid) { fprintf(stderr, "PLAYER_NO_PROGRAM\n"); if (http_fd >= 0) close(http_fd); return 3; }
    fprintf(stderr, "PLAYER_MEDIA VIDEO=%u/%u AUDIO=%u/%u PCR=%u HTTP=%d TIMESHIFT=%d INDEX=%d\n",
            av.vpid, av.vcodec, av.apid, av.acodec, av.pcr, is_http, timeshift, index != NULL);
    if (probe_only) { if (http_fd >= 0) close(http_fd); return 0; }
    volume_load();
    menu_focus_file = getenv("PLAYER_MENU_FILE");
    remote_keys_file = getenv("PLAYER_KEYS_FILE");
    U js[WORDS(NxClient_JoinSettings)];
    memset(js, 0, sizeof js);
    NxClient_GetDefaultJoinSettings(js);
    snprintf((char *)js + NxClient_JoinSettings__name, 32, "player");
    if (NxClient_Join(js)) { fprintf(stderr, "PLAYER_JOIN_FAILED\n"); if (http_fd >= 0) close(http_fd); return 4; }
    pause_after_start = env_int("PLAYER_PAUSE_AFTER_START", 0) == 1;
    rc = decoders();
    if (!rc) rc = is_http ? start_http(head, head_n) : start_file(target, index);
    if (rc) fprintf(stderr, "PLAYER_START_FAILED STEP=%d\n", rc);
    int playing_seen = 0;
    int finish_at_end = env_int("PLAYER_FINISH_AT_END", 0) == 1, ended = 0;
    long last = 0;
    while (!rc && !is_http && !stopping && !ended && !(end_of_stream && !timeshift)) {
        service_seek(now_ms());
        poll_keys();
        long now = now_ms();
        if (now - last >= 500) {
            last = now;
            publish();
            struct status s;
            /* The writer can overtake a paused viewer or reverse playback.
             * Never continue reading an extent that has been reclaimed. */
            enforce_buffer_window();
            if (finish_at_end && !scrub_active && !read_status(&s) && at_end(&s, now)) {
                ended = 1;
                fprintf(stderr, "PLAYER_END_REACHED POS=%u LAST=%u\n", s.pos, s.last);
            }
            /* With a start picture the pause comes when that picture is up (below). */
            if (pause_after_start && !seek_pending && !seek_queued && !start_pts_since && !read_status(&s)) {
                playing_seen = s.state == NEXUS_PlaybackState_ePlaying && s.rate == 1000 ? playing_seen + 1 : 0;
                if (playing_seen >= 2) {
                    pause_after_start = 0;
                    fprintf(stderr, "PLAYER_PAUSE_AFTER_START POS=%u RC=%d\n", s.pos, NEXUS_Playback_Pause(playback));
                }
            }
        }
        if (start_pts_since && start_pts_settled(now_ms()) && pause_after_start && !seek_pending && !seek_queued) {
            pause_after_start = 0;
            level = 0;
            fprintf(stderr, "PLAYER_PAUSE_AFTER_START AT=START_PTS RC=%d\n", NEXUS_Playback_Pause(playback));
            publish();
        }
        sleep_ms(20);
    }
    fprintf(stderr, "PLAYER_EXIT STOP=%d END=%d RC=%d\n", (int)stopping, end_of_stream || ended, rc);
    cleanup();
    NxClient_Uninit();
    return rc ? 1 : http_reopen ? 75 : 0;
}

#ifndef PHOENIX_PLAYER_HOST_TEST
/* Entry without Debian crt files, as the tuner manager: the stock glibc 2.18 start-up
 * path with no init/fini. r0 holds rtld_fini from the loader. */
__asm__(".text\n.global _start\n.type _start,%function\n_start:\n"
        "  mov fp, #0\n  mov lr, #0\n  pop {r1}\n  mov r2, sp\n"
        "  push {r2}\n  push {r0}\n  mov ip, #0\n  push {ip}\n"
        "  mov r3, #0\n  ldr r0, =main\n  bl __libc_start_main\n  b .\n  .ltorg\n");
#endif
