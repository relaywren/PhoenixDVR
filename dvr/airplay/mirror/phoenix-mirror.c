/* phoenix-mirror: shows AirPlay screen mirroring from phoenix-airplay on the DVR.
 *
 * A separate NxClient program, like phoenix-player, so the player is unchanged. It reads
 * the daemon's Unix socket (../protocol/phoenix-airplay-proto.h), packs the H.264 access
 * units and AC-3 frames into a small MPEG-TS (video PID 0x100, audio PID 0x101) and feeds
 * that to a NEXUS playpump, the same route phoenix-player uses for HTTP streams. This
 * program contains no UxPlay code and links no GPL code: the GPL-3 daemon is a separate
 * process and the only contact is the socket.
 *
 *   phoenix-mirror [SOCKET]          (default /tmp/phoenix-airplay.sock)
 *
 * Timing: every message carries the time the phone wants it shown, on CLOCK_MONOTONIC
 * (the daemon converts the phone's NTP times). Both PIDs get PTS from that one timeline,
 * and the decoders share an STC that this program sets itself (host mode) to the PTS of
 * "now - latency", re-checked every second, so picture and sound line up with each other.
 * The latency is automatic by default: the phone stamps frames about 0.1 s after they
 * arrive, so instead of a fixed delay after that stamp this keeps the latest frame or
 * sound packet of the last few seconds MIRROR_BUFFER_MS (default 80) ahead of the STC
 * (MIRROR_LATENCY auto). MIRROR_LATENCY_MS=n fixes it at n ms after the stamp instead. The video
 * decoder runs in zero-delay output mode (no waiting for a full H.264 DPB, which is what
 * made the picture about a second late in the first box test). MIRROR_TSM=0 goes back
 * to showing everything on arrival; MIRROR_STC=auto lets NEXUS seed the STC instead.
 * Every 5 s MIRROR_SYNC logs how early or late each stream arrives and the decoders'
 * PTS/STC differences. The video window uses box content mode, so a portrait phone is
 * pillar-boxed; a rotation is just a new SPS to the decoder.
 *
 * Takeover: when the first picture or sound of a session arrives, it stops a running
 * phoenix-player (recording or paused buffer; the menu then returns to its list), asks the
 * tuner manager to release the live decoders (GET /decode/off on 127.0.0.1:9990), then
 * allocates its own decoders. When the session ends, Back/Stop is pressed or nothing
 * arrives for MIRROR_IDLE_MS (default 5000), it releases everything and asks for
 * /decode/on again if it had turned live decoding off, so live TV comes back.
 *
 * Sound: hardware AC-3 decode through the normal NxClient path. HDMI follows the saved
 * PCM/Dolby preference (/tmp/hdmi-audio) exactly as phoenix-player does; in PCM mode the
 * decoder volume matrix uses the shared DVR curve and /tmp/player-volume level, scaled by
 * the phone's AirPlay volume. NxClient server-wide gain (decibel mode) is never written.
 *
 * Writes /tmp/phoenix-mirror.json while it shows a session: {"active":1,"device":...}
 * (refreshed every second; the menu treats a stale file as inactive).
 */
#define _DEFAULT_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <errno.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>
#include <fcntl.h>
#include <poll.h>
#include <dirent.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include "../../source/player/nexus-abi.h"
#include "../../source/player/audio-routing.h"
#include "../../source/player/audio-preference.h"
#include "../../source/player/audio-volume.h"
#include "mirror-abi.h"
#include "../protocol/phoenix-airplay-proto.h"

#if defined(__arm__)
_Static_assert(sizeof(time_t) == 4 && sizeof(void *) == 4, "Build for the vendor glibc 2.18 32-bit ABI");
#endif

typedef uint32_t U;
#define AT32(buf, off) (*(U *)((unsigned char *)(buf) + (off)))
#define AT8(buf, off) (*((unsigned char *)(buf) + (off)))
#define WORDS(name) (name##_SIZE / 4 + 16)
#define NEXUS_ANY_ID 0xfefefefeU
#define CONNECT_VIDEO_ID 0x0
#define CONNECT_VIDEO_SURFACE 0x4
#define CONNECT_VIDEO_WINDOW 0x8
#define RESULT_SURFACE_ID NxClient_AllocResults__surfaceClient
#define RESULT_VIDEO_ID NxClient_AllocResults__simpleVideoDecoder
#define RESULT_AUDIO_ID NxClient_AllocResults__simpleAudioDecoder__id
#define RESULT_INPUT_ID NxClient_AllocResults__inputClient
#define ADEC_PART 0x1c8
#define ADEC_MATRIX NEXUS_SimpleAudioDecoderSettings__primary__volumeMatrix
#define ADEC_MUTED NEXUS_SimpleAudioDecoderSettings__primary__muted
#define VIDEO_PID 0x100
#define AUDIO_PID 0x101
#define MANAGER_PORT 9990
#define STATUS_FILE "/tmp/phoenix-mirror.json"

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
extern void NEXUS_SurfaceClient_GetSettings(void *, void *);
extern int NEXUS_SurfaceClient_SetSettings(void *, const void *);
extern void *NEXUS_SimpleVideoDecoder_Acquire(unsigned);
extern void NEXUS_SimpleVideoDecoder_Release(void *);
extern void NEXUS_SimpleVideoDecoder_GetDefaultStartSettings(void *);
extern int NEXUS_SimpleVideoDecoder_Start(void *, const void *);
extern void NEXUS_SimpleVideoDecoder_Stop(void *);
extern void NEXUS_SimpleVideoDecoder_Flush(void *);
extern int NEXUS_SimpleVideoDecoder_SetStcChannel(void *, void *);
extern void NEXUS_SimpleVideoDecoder_GetSettings(void *, void *);
extern int NEXUS_SimpleVideoDecoder_SetSettings(void *, const void *);
extern int NEXUS_SimpleVideoDecoder_GetStatus(void *, void *);
extern void NEXUS_SimpleVideoDecoder_GetExtendedSettings(void *, void *);
extern int NEXUS_SimpleVideoDecoder_SetExtendedSettings(void *, const void *);
extern int NEXUS_SimpleAudioDecoder_GetStatus(void *, void *);
extern int NEXUS_SimpleStcChannel_GetStc(void *, U *);
extern int NEXUS_SimpleStcChannel_SetStc(void *, U);
extern void *NEXUS_SimpleAudioDecoder_Acquire(unsigned);
extern void NEXUS_SimpleAudioDecoder_Release(void *);
extern void NEXUS_SimpleAudioDecoder_GetDefaultStartSettings(void *);
extern int NEXUS_SimpleAudioDecoder_Start(void *, const void *);
extern void NEXUS_SimpleAudioDecoder_Stop(void *);
extern void NEXUS_SimpleAudioDecoder_Flush(void *);
extern int NEXUS_SimpleAudioDecoder_SetStcChannel(void *, void *);
extern void NEXUS_SimpleAudioDecoder_GetSettings(void *, void *);
extern int NEXUS_SimpleAudioDecoder_SetSettings(void *, const void *);
extern void *NEXUS_SimpleStcChannel_Create(const void *);
extern void NEXUS_SimpleStcChannel_Destroy(void *);
extern void NEXUS_SimpleStcChannel_GetSettings(void *, void *);
extern int NEXUS_SimpleStcChannel_SetSettings(void *, const void *);
extern void *NEXUS_Playpump_Open(unsigned, const void *);
extern void NEXUS_Playpump_Close(void *);
extern void NEXUS_Playpump_GetSettings(void *, void *);
extern int NEXUS_Playpump_SetSettings(void *, const void *);
extern void NEXUS_Playpump_GetDefaultOpenPidChannelSettings(void *);
extern void *NEXUS_Playpump_OpenPidChannel(void *, unsigned, const void *);
extern int NEXUS_Playpump_ClosePidChannel(void *, void *);
extern int NEXUS_Playpump_Start(void *);
extern void NEXUS_Playpump_Stop(void *);
extern int NEXUS_Playpump_Flush(void *);
extern int NEXUS_Playpump_GetBuffer(void *, void **, size_t *);
extern int NEXUS_Playpump_WriteComplete(void *, size_t, size_t);
extern void *NEXUS_InputClient_Acquire(unsigned);
extern void NEXUS_InputClient_Release(void *);
extern int NEXUS_InputClient_GetCodes(void *, void *, unsigned, unsigned *);

enum { K_STOP = 0x32cd4664, K_BACK = 0x2ad54664 };

/* ---- Small helpers (no scanf/strtol: the vendor glibc 2.18 ABI, as phoenix-player) ---- */
static volatile sig_atomic_t stopping;
static void on_signal(int sig) { (void)sig; stopping = 1; }

static long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long)ts.tv_sec * 1000L + ts.tv_nsec / 1000000L;
}

static uint64_t mono_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000u + (uint64_t)ts.tv_nsec / 1000u;
}

static void sleep_ms(long ms)
{
    struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };
    while (nanosleep(&ts, &ts) && errno == EINTR) {}
}

static int env_int(const char *name, int dflt)
{
    const char *s = getenv(name);
    if (!s || !*s) return dflt;
    int neg = *s == '-', v = 0;
    if (neg) s++;
    for (; *s >= '0' && *s <= '9'; s++) v = v * 10 + (*s - '0');
    return neg ? -v : v;
}

static U hex_word(const char **s)
{
    U v = 0;
    for (;; (*s)++) {
        char c = **s;
        if (c >= '0' && c <= '9') v = v << 4 | (U)(c - '0');
        else if (c >= 'a' && c <= 'f') v = v << 4 | (U)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') v = v << 4 | (U)(c - 'A' + 10);
        else return v;
    }
}

/* ---- Takeover of the live decoders and the recording player ---- */
static int manager_get(const char *path, char *reply, size_t cap)
{
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    struct sockaddr_in a;
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons(MANAGER_PORT);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    struct timeval tv = { 5, 0 };   /* /decode/off waits up to 3 s */
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
    if (connect(fd, (struct sockaddr *)&a, sizeof a)) { close(fd); return -1; }
    char req[160];
    int n = snprintf(req, sizeof req, "GET %s HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n", path);
    if (write(fd, req, (size_t)n) != n) { close(fd); return -1; }
    size_t got = 0;
    for (;;) {
        ssize_t r = read(fd, reply + got, cap - 1 - got);
        if (r <= 0) break;
        got += (size_t)r;
        if (got >= cap - 1) break;
    }
    reply[got] = 0;
    close(fd);
    return (int)got;
}

static int live_was_off;   /* we sent /decode/off and owe a /decode/on */

static void live_release(void)
{
    char reply[512];
    int n = manager_get("/decode/off", reply, sizeof reply);
    live_was_off = n > 0;
    fprintf(stderr, "MIRROR_LIVE_DECODE_OFF OK=%d REPLY=%s\n", n > 0, n > 0 ? (strstr(reply, "\r\n\r\n") ? strstr(reply, "\r\n\r\n") + 4 : "?") : "-\n");
}

static void live_restore(void)
{
    if (!live_was_off) return;
    char reply[512];
    int n = manager_get("/decode/on", reply, sizeof reply);
    live_was_off = 0;
    fprintf(stderr, "MIRROR_LIVE_DECODE_ON OK=%d\n", n > 0);
}

/* Stop phoenix-player (recordings, paused live buffer): it owns the decoders. */
static void stop_players(void)
{
    if (!env_int("MIRROR_STOP_PLAYER", 1)) return;
    DIR *d = opendir("/proc");
    struct dirent *e;
    int pids[8], count = 0;
    while (d && (e = readdir(d)) && count < 8) {
        const char *s = e->d_name;
        int pid = 0;
        for (; *s >= '0' && *s <= '9'; s++) pid = pid * 10 + (*s - '0');
        if (*s || pid <= 1 || pid == (int)getpid()) continue;
        char path[64], comm[32] = {0};
        snprintf(path, sizeof path, "/proc/%d/comm", pid);
        FILE *f = fopen(path, "r");
        if (!f) continue;
        if (!fgets(comm, sizeof comm, f)) comm[0] = 0;
        fclose(f);
        if (!strcmp(comm, "phoenix-player\n") || !strcmp(comm, "play\n")) {
            kill(pid, SIGTERM);
            pids[count++] = pid;
            fprintf(stderr, "MIRROR_STOPPED_PLAYER PID=%d COMM=%.*s\n", pid, (int)strcspn(comm, "\n"), comm);
        }
    }
    if (d) closedir(d);
    for (int i = 0; i < 40 && count; i++) {   /* up to 2 s for them to free the decoders */
        int alive = 0;
        for (int k = 0; k < count; k++) if (pids[k] && !kill(pids[k], 0)) alive = 1; else pids[k] = 0;
        if (!alive) break;
        sleep_ms(50);
    }
}

/* ---- Decoders ---- */
static void *pump, *stc, *video, *audio, *input, *surface, *window, *vpid_ch, *apid_ch;
static unsigned connect_id;
static int joined, allocated, connected, vstarted, astarted, pump_started, active;
static U alloc_results[WORDS(NxClient_AllocResults)];
static int audio_mode = NxClient_AudioOutputMode_ePcm;
static const int volumes[21] = PHOENIX_VOLUME_TABLE;
static int vol_level = 20, vol_muted, phone_mdb, phone_muted;
static U vol_keys[3];
static long last_media_ms, last_status_ms, last_mode_ms;
static char device[160];

/* 10^(-dB/20) in Q16 for 0..30 dB: the phone's AirPlay volume (-30..0 dB) as a gain. */
static const U db_gain_q16[31] = { 65536, 58409, 52057, 46396, 41350, 36854, 32846, 29274, 26090, 23253,
    20724, 18471, 16462, 14672, 13076, 11654, 10387, 9257, 8250, 7353, 6554, 5841, 5206, 4640, 4135,
    3685, 3285, 2927, 2609, 2325, 2072 };

static void volume_load(void)
{
    FILE *f = fopen("/tmp/player-volume", "r");
    char line[32];
    if (f) {
        if (fgets(line, sizeof line, f) && line[0] >= '0' && line[0] <= '9') {
            int v = 0; const char *s = line;
            for (; *s >= '0' && *s <= '9'; s++) v = v * 10 + (*s - '0');
            if (v <= 20) { vol_level = v; vol_muted = s[0] == ' ' && s[1] == '1'; }
        }
        fclose(f);
    }
    const char *s = getenv("PLAYER_VOLUME_KEYS");
    for (int i = 0; s && *s && i < 3; i++) {
        vol_keys[i] = hex_word(&s);
        if (*s != ',') break;
        s++;
    }
}

static int volume_apply(void)
{
    static U st[WORDS(NEXUS_SimpleAudioDecoderSettings)];
    if (!audio) return -1;
    int pcm = audio_mode == NxClient_AudioOutputMode_ePcm;
    int db = -phone_mdb / 1000;
    if (db < 0) db = 0;
    if (db > 30) db = 30;
    U gain = (U)(((unsigned long long)(U)volumes[vol_level] * db_gain_q16[db]) >> 16);
    memset(st, 0, sizeof st);
    NEXUS_SimpleAudioDecoder_GetSettings(audio, st);
    for (int part = 0; part < 3; part++) {
        int32_t *matrix = (int32_t *)((unsigned char *)st + part * ADEC_PART + ADEC_MATRIX);
        for (int i = 0; i < 8; i++) for (int j = 0; j < 8; j++) matrix[i * 8 + j] = i == j ? (int32_t)(pcm ? gain : 0x800000) : 0;
        AT8(st, part * ADEC_PART + ADEC_MUTED) = (unsigned char)(pcm && (vol_muted || phone_muted));
    }
    int rc = NEXUS_SimpleAudioDecoder_SetSettings(audio, st);
    fprintf(stderr, "MIRROR_VOLUME LEVEL=%d MUTE=%d PHONE_DB=%d PHONE_MUTE=%d PCM=%d RC=%d\n", vol_level, vol_muted, -db,
            phone_muted, pcm, rc);
    return rc;
}

static void volume_change(int dir)
{
    if (audio_mode != NxClient_AudioOutputMode_ePcm) return;
    if (dir == 0) vol_muted = !vol_muted;
    else {
        vol_muted = 0;
        vol_level += dir > 0 ? 1 : -1;
        if (vol_level < 0) vol_level = 0;
        if (vol_level > 20) vol_level = 20;
    }
    volume_apply();
    FILE *f = fopen("/tmp/player-volume", "w");
    if (f) { fprintf(f, "%d %d\n", vol_level, vol_muted); fclose(f); }
}

static int stc_host, stc_set, latency_ms = 150;   /* see "Timing" at the top */
static int latency_auto = 1, buffer_ms = 80, latency_changes;
#define LATENCY_START_MS 150   /* auto mode, until a few seconds of arrivals are measured */
static void latency_reset(void);
static int latency_update(void);

static void write_status(int on)
{
    if (!on) { unlink(STATUS_FILE); return; }
    FILE *f = fopen(STATUS_FILE ".new", "w");
    if (!f) return;
    fputs("{\"active\":1,\"device\":\"", f);
    for (const char *s = device; *s && *s != '\n'; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') fprintf(f, "\\%c", c);
        else if (c >= 0x20) fputc(c, f);
    }
    fprintf(f, "\",\"pid\":%d}\n", (int)getpid());
    fclose(f);
    rename(STATUS_FILE ".new", STATUS_FILE);
}

static void release_decoders(const char *why)
{
    if (pump_started) NEXUS_Playpump_Stop(pump);
    if (astarted) NEXUS_SimpleAudioDecoder_Stop(audio);
    if (vstarted) NEXUS_SimpleVideoDecoder_Stop(video);
    if (stc) {
        if (audio) NEXUS_SimpleAudioDecoder_SetStcChannel(audio, NULL);
        if (video) NEXUS_SimpleVideoDecoder_SetStcChannel(video, NULL);
    }
    if (pump) {
        if (vpid_ch) NEXUS_Playpump_ClosePidChannel(pump, vpid_ch);
        if (apid_ch) NEXUS_Playpump_ClosePidChannel(pump, apid_ch);
        NEXUS_Playpump_Close(pump);
    }
    if (stc) NEXUS_SimpleStcChannel_Destroy(stc);
    if (audio) NEXUS_SimpleAudioDecoder_Release(audio);
    if (video) NEXUS_SimpleVideoDecoder_Release(video);
    if (input) NEXUS_InputClient_Release(input);
    if (connected) NxClient_Disconnect(connect_id);
    if (window) NEXUS_SurfaceClient_ReleaseVideoWindow(window);
    if (surface) NEXUS_SurfaceClient_Release(surface);
    if (allocated) NxClient_Free(alloc_results);
    pump = stc = video = audio = input = surface = window = vpid_ch = apid_ch = NULL;
    allocated = connected = vstarted = astarted = pump_started = 0;
    stc_set = 0;
    if (latency_auto) latency_ms = LATENCY_START_MS;
    latency_reset();
    if (active) {
        fprintf(stderr, "MIRROR_RELEASED WHY=%s\n", why);
        active = 0;
        write_status(0);
        live_restore();
    }
}

static int acquire_decoders(void)
{
    U as[WORDS(NxClient_AllocSettings)], cs[WORDS(NxClient_ConnectSettings)], ss[WORDS(NEXUS_SimpleStcChannelSettings)];
    U ps[WORDS(NEXUS_PlaypumpSettings)], pc[WORDS(NEXUS_PlaypumpOpenPidChannelSettings)];
    U vs[WORDS(NEXUS_SimpleVideoDecoderStartSettings)], au[WORDS(NEXUS_SimpleAudioDecoderStartSettings)];
    U sc[WORDS(NEXUS_SurfaceClientSettings)];
    active = 1;
    stop_players();
    live_release();
    if (!joined) {
        U js[WORDS(NxClient_JoinSettings)];
        memset(js, 0, sizeof js);
        NxClient_GetDefaultJoinSettings(js);
        snprintf((char *)js + NxClient_JoinSettings__name, 32, "mirror");
        if (NxClient_Join(js)) return 1;
        joined = 1;
    }
    memset(as, 0, sizeof as);
    NxClient_GetDefaultAllocSettings(as);
    AT32(as, NxClient_AllocSettings__simpleVideoDecoder) = 1;
    AT32(as, NxClient_AllocSettings__simpleAudioDecoder) = 1;
    AT32(as, NxClient_AllocSettings__surfaceClient) = 1;
    AT32(as, NxClient_AllocSettings__inputClient) = 1;
    if (NxClient_Alloc(as, alloc_results)) return 2;
    allocated = 1;
    unsigned scid = AT32(alloc_results, RESULT_SURFACE_ID), vid = AT32(alloc_results, RESULT_VIDEO_ID);
    unsigned aid = AT32(alloc_results, RESULT_AUDIO_ID), iid = AT32(alloc_results, RESULT_INPUT_ID);
    if (!(surface = NEXUS_SurfaceClient_Acquire(scid))) return 3;
    window = NEXUS_SurfaceClient_AcquireVideoWindow(surface, 0);
    if (window) {   /* keep the picture's shape: a portrait phone gets side bars */
        memset(sc, 0, sizeof sc);
        NEXUS_SurfaceClient_GetSettings(window, sc);
        AT32(sc, NEXUS_SurfaceClientSettings__composition__contentMode) = NEXUS_VideoWindowContentMode_eBox;
        fprintf(stderr, "MIRROR_WINDOW_BOX RC=%d\n", NEXUS_SurfaceClient_SetSettings(window, sc));
    }
    memset(cs, 0, sizeof cs);
    NxClient_GetDefaultConnectSettings(cs);
    AT32(cs, CONNECT_VIDEO_ID) = vid;
    AT32(cs, CONNECT_VIDEO_SURFACE) = scid;
    AT32(cs, CONNECT_VIDEO_WINDOW) = 0;
    AT32(cs, NxClient_ConnectSettings__simpleAudioDecoder__id) = aid;
    if (NxClient_Connect(cs, &connect_id)) return 4;
    connected = 1;
    audio_mode = phoenix_audio_preference();
    fprintf(stderr, "MIRROR_AUDIO_MODE MODE=%d RC=%d\n", audio_mode,
            phoenix_audio_route(NxClient_GetAudioSettings, NxClient_SetAudioSettings, audio_mode));
    if (!(video = NEXUS_SimpleVideoDecoder_Acquire(vid))) return 5;
    audio = NEXUS_SimpleAudioDecoder_Acquire(aid);   /* no sound is not fatal */
    input = NEXUS_InputClient_Acquire(iid);
    if (env_int("MIRROR_TSM", 1)) {
        const char *m = getenv("MIRROR_STC");
        stc_host = !(m && !strcmp(m, "auto"));
        if (!(stc = NEXUS_SimpleStcChannel_Create(NULL))) return 6;
        memset(ss, 0, sizeof ss);
        NEXUS_SimpleStcChannel_GetSettings(stc, ss);
        if (stc_host) {
            AT32(ss, NEXUS_SimpleStcChannelSettings__mode) = NEXUS_StcChannelMode_eHost;
            AT32(ss, NEXUS_SimpleStcChannelSettings__modeSettings__host__transportType) = NEXUS_TransportType_eTs;
        } else {
            AT32(ss, NEXUS_SimpleStcChannelSettings__mode) = NEXUS_StcChannelMode_eAuto;
            AT32(ss, NEXUS_SimpleStcChannelSettings__modeSettings__Auto__transportType) = NEXUS_TransportType_eTs;
        }
        /* NEXUS SyncChannel lines up the audio and video output paths (it may hold video back
         * to match HDMI audio). MIRROR_SYNC_CHANNEL=0 turns it off, to measure what it adds. */
        int sync_mode = env_int("MIRROR_SYNC_CHANNEL", -1);
        if (sync_mode == 0) AT32(ss, NEXUS_SimpleStcChannelSettings__sync) = NEXUS_SimpleStcChannelSyncMode_eOff;
        int rc = NEXUS_SimpleStcChannel_SetSettings(stc, ss);
        fprintf(stderr, "MIRROR_STC MODE=%s LATENCY_MS=%d%s BUFFER_MS=%d SYNC_CHANNEL=%u RC=%d\n", stc_host ? "host" : "auto",
                latency_ms, latency_auto ? "(auto)" : "", buffer_ms, AT32(ss, NEXUS_SimpleStcChannelSettings__sync), rc);
        if (rc) return 7;
        if (NEXUS_SimpleVideoDecoder_SetStcChannel(video, stc)) return 8;
        if (audio && NEXUS_SimpleAudioDecoder_SetStcChannel(audio, stc)) { NEXUS_SimpleAudioDecoder_Release(audio); audio = NULL; }
    }
    if (!(pump = NEXUS_Playpump_Open(NEXUS_ANY_ID, NULL))) return 9;
    memset(ps, 0, sizeof ps);
    NEXUS_Playpump_GetSettings(pump, ps);
    AT32(ps, NEXUS_PlaypumpSettings__transportType) = NEXUS_TransportType_eTs;
    if (NEXUS_Playpump_SetSettings(pump, ps)) return 10;
    memset(pc, 0, sizeof pc);
    NEXUS_Playpump_GetDefaultOpenPidChannelSettings(pc);
    AT32(pc, NEXUS_PlaypumpOpenPidChannelSettings__pidType) = NEXUS_PidType_eVideo;
    if (!(vpid_ch = NEXUS_Playpump_OpenPidChannel(pump, VIDEO_PID, pc))) return 11;
    if (audio) {
        memset(pc, 0, sizeof pc);
        NEXUS_Playpump_GetDefaultOpenPidChannelSettings(pc);
        AT32(pc, NEXUS_PlaypumpOpenPidChannelSettings__pidType) = NEXUS_PidType_eAudio;
        AT32(pc, NEXUS_PlaypumpOpenPidChannelSettings__pidTypeSettings__audio__codec) = NEXUS_AudioCodec_eAc3;
        apid_ch = NEXUS_Playpump_OpenPidChannel(pump, AUDIO_PID, pc);
    }
    memset(vs, 0, sizeof vs);
    NEXUS_SimpleVideoDecoder_GetDefaultStartSettings(vs);
    AT32(vs, NEXUS_SimpleVideoDecoderStartSettings__settings__pidChannel) = (U)(uintptr_t)vpid_ch;
    AT32(vs, NEXUS_SimpleVideoDecoderStartSettings__settings__codec) = NEXUS_VideoCodec_eH264;
    AT8(vs, NEXUS_SimpleVideoDecoderStartSettings__smoothResolutionChange) = 1;
    if (env_int("MIRROR_ZERO_DELAY", 1)) {
        /* Show each picture as soon as it is decoded: the phone sends no B-frames, but its
         * SPS does not say so, so by default the decoder fills the whole DPB first. */
        U xs[WORDS(NEXUS_VideoDecoderExtendedSettings)];
        memset(xs, 0, sizeof xs);
        NEXUS_SimpleVideoDecoder_GetExtendedSettings(video, xs);
        AT8(xs, NEXUS_VideoDecoderExtendedSettings__zeroDelayOutputMode) = 1;
        AT8(xs, NEXUS_VideoDecoderExtendedSettings__ignoreDpbOutputDelaySyntax) = 1;
        fprintf(stderr, "MIRROR_ZERO_DELAY RC=%d\n", NEXUS_SimpleVideoDecoder_SetExtendedSettings(video, xs));
    }
    if (NEXUS_SimpleVideoDecoder_Start(video, vs)) return 12;
    vstarted = 1;
    if (audio && apid_ch) {
        volume_apply();
        memset(au, 0, sizeof au);
        NEXUS_SimpleAudioDecoder_GetDefaultStartSettings(au);
        AT32(au, NEXUS_SimpleAudioDecoderStartSettings__primary__pidChannel) = (U)(uintptr_t)apid_ch;
        AT32(au, NEXUS_SimpleAudioDecoderStartSettings__primary__codec) = NEXUS_AudioCodec_eAc3;
        int rc = NEXUS_SimpleAudioDecoder_Start(audio, au);
        astarted = !rc;
        if (astarted) volume_apply();
        fprintf(stderr, "MIRROR_AUDIO_START RC=%d\n", rc);
    }
    if (NEXUS_Playpump_Start(pump)) return 13;
    pump_started = 1;
    write_status(1);
    fprintf(stderr, "MIRROR_STARTED DEVICE=\"%.*s\" TSM=%d AUDIO=%d\n", (int)strcspn(device, "\n"), device, stc != NULL, astarted);
    return 0;
}

/* ---- MPEG-TS packing ---- */
static unsigned char ts_cc[2];
static uint64_t base_us;
static int have_base, need_idr = 1;
static long dropped;

/* Pump writes. With nothing attached to an STC the FIFO drains in real time; when it is
 * full the newest data wins only at the next IDR (need_idr), so latency cannot build up. */
static int pump_write(const unsigned char *data, size_t n)
{
    long start = now_ms();
    while (n && !stopping) {
        void *buf = NULL;
        size_t room = 0;
        if (NEXUS_Playpump_GetBuffer(pump, &buf, &room)) return -1;
        if (!room) {
            if (now_ms() - start > 80) return 1;
            sleep_ms(2);
            continue;
        }
        size_t put = n < room ? n : room;
        memcpy(buf, data, put);
        if (NEXUS_Playpump_WriteComplete(pump, 0, put)) return -1;
        data += put;
        n -= put;
    }
    return 0;
}

static uint64_t to_pts(uint64_t t_us)
{
    if (!have_base) { base_us = t_us; have_base = 1; }
    int64_t d = (int64_t)(t_us - base_us);
    return ((uint64_t)(90000 + d * 9 / 100)) & 0x1ffffffffULL;   /* 1 s head start, 33-bit wrap */
}

/* STC (45 kHz, as NEXUS reports PTS) that shows media due at now - latency right now. */
static U stc_target(uint64_t now)
{
    return (U)(to_pts((uint64_t)((int64_t)now - (int64_t)latency_ms * 1000)) >> 1);
}

/* Host mode: set the STC on the first media of a session, then keep it within 30 ms. */
static void stc_sync(int force)
{
    if (!stc || !stc_host || !have_base) return;
    if (stc_set && latency_update()) force = 1;
    U want = stc_target(mono_us()), now = 0;
    if (!force && stc_set) {
        if (NEXUS_SimpleStcChannel_GetStc(stc, &now)) return;
        int32_t off = (int32_t)(now - want);
        if (off > -1350 && off < 1350) return;
        fprintf(stderr, "MIRROR_STC_RESYNC OFF_MS=%d\n", off / 45);
    }
    int rc = NEXUS_SimpleStcChannel_SetStc(stc, want);
    if (!stc_set) fprintf(stderr, "MIRROR_STC_SET STC=%u RC=%d\n", want, rc);
    stc_set = !rc;
}

/* Arrival statistics for MIRROR_SYNC: how early (+) or late (-) each stream comes in. */
static struct { long n; int64_t sum, min, max; } lag[2];

/* Auto latency: the earliest-due arrival of each second, kept for LATENCY_SECONDS.
 * Each change moves the STC and so skips or repeats a little picture and sound, so it
 * changes seldom: up only when packets came close to late (under half of buffer_ms to
 * spare) in two of the last three seconds, with 20 ms headroom; down only when a full
 * window shows 50 ms or more to spare and the last change is LATENCY_HOLD_S old. A single
 * Wi-Fi hiccup therefore changes nothing (its one late frame is skipped either way). */
#define LATENCY_SECONDS 10
#define LATENCY_HOLD_S 20
static int64_t win_min, hist[LATENCY_SECONDS];
static int win_n, hist_n, hist_pos, since_change;

static void latency_reset(void)
{
    win_n = hist_n = hist_pos = 0;
    since_change = 0;
}

static int64_t hist_at(int back)   /* 0 = the newest second */
{
    return hist[(hist_pos - 1 - back + 2 * LATENCY_SECONDS) % LATENCY_SECONDS];
}

/* Once a second. Returns 1 when the latency changed. */
static int latency_update(void)
{
    if (!latency_auto) return 0;
    if (!win_n) return 0;   /* nothing arrived: keep everything */
    hist[hist_pos] = win_min;
    hist_pos = (hist_pos + 1) % LATENCY_SECONDS;
    if (hist_n < LATENCY_SECONDS) hist_n++;
    win_n = 0;
    since_change++;
    int64_t least = hist_at(0), recent = hist_at(0);
    for (int i = 1; i < hist_n; i++) if (hist_at(i) < least) least = hist_at(i);
    int tight = 0;
    for (int i = 0; i < hist_n && i < 3; i++) {
        if (hist_at(i) < recent) recent = hist_at(i);
        if (hist_at(i) + latency_ms < buffer_ms / 2) tight++;
    }
    int64_t want = latency_ms;
    if (tight >= 2) want = (int64_t)buffer_ms + 20 - recent;
    else if (hist_n == LATENCY_SECONDS && since_change >= LATENCY_HOLD_S && (int64_t)buffer_ms - least < latency_ms - 50)
        want = (int64_t)buffer_ms + 10 - least;
    if (want < -1000) want = -1000;
    if (want > 2000) want = 2000;
    if (want == latency_ms) return 0;
    fprintf(stderr, "MIRROR_LATENCY FROM_MS=%d TO_MS=%d LATEST_EARLY_MS=%lld BUFFER_MS=%d\n", latency_ms, (int)want,
            (long long)(want > latency_ms ? recent : least), buffer_ms);
    latency_ms = (int)want;
    latency_changes++;
    since_change = 0;
    return 1;
}

static void lag_add(int which, uint64_t t)
{
    int64_t early = (int64_t)(t - mono_us()) / 1000;
    if (!win_n || early < win_min) win_min = early;
    win_n++;
    if (!lag[which].n || early < lag[which].min) lag[which].min = early;
    if (!lag[which].n || early > lag[which].max) lag[which].max = early;
    lag[which].sum += early;
    lag[which].n++;
}

static void sync_report(void)
{
    U vst[WORDS(NEXUS_VideoDecoderStatus)], ast[WORDS(NEXUS_AudioDecoderStatus)], now = 0;
    memset(vst, 0, sizeof vst);
    memset(ast, 0, sizeof ast);
    if (video) NEXUS_SimpleVideoDecoder_GetStatus(video, vst);
    if (audio && astarted) NEXUS_SimpleAudioDecoder_GetStatus(audio, ast);
    if (stc) NEXUS_SimpleStcChannel_GetStc(stc, &now);
    fprintf(stderr, "MIRROR_SYNC STC=%u WANT=%u VPTS=%u VDIFF_MS=%d VQ=%u VFIFO=%u SHOWN=%u VDROP=%u/%u "
            "APTS=%u ADIFF_MS=%d AFIFO=%u AQ=%u V_EARLY_MS=%lld/%lld/%lld A_EARLY_MS=%lld/%lld/%lld "
            "LATENCY_MS=%d%s CHANGES=%d DISPLAYED=%u RECEIVED=%u\n",
            now, have_base ? stc_target(mono_us()) : 0,
            AT32(vst, NEXUS_VideoDecoderStatus__pts), (int)AT32(vst, NEXUS_VideoDecoderStatus__ptsStcDifference) / 45,
            AT32(vst, NEXUS_VideoDecoderStatus__queueDepth), AT32(vst, NEXUS_VideoDecoderStatus__fifoDepth),
            AT32(vst, NEXUS_VideoDecoderStatus__numDisplayed), AT32(vst, NEXUS_VideoDecoderStatus__numDecodeDrops),
            AT32(vst, NEXUS_VideoDecoderStatus__numDisplayDrops),
            AT32(ast, NEXUS_AudioDecoderStatus__pts), (int)AT32(ast, NEXUS_AudioDecoderStatus__ptsStcDifference) / 45,
            AT32(ast, NEXUS_AudioDecoderStatus__fifoDepth), AT32(ast, NEXUS_AudioDecoderStatus__queuedFrames),
            (long long)lag[0].min, (long long)(lag[0].n ? lag[0].sum / lag[0].n : 0), (long long)lag[0].max,
            (long long)lag[1].min, (long long)(lag[1].n ? lag[1].sum / lag[1].n : 0), (long long)lag[1].max,
            latency_ms, latency_auto ? "(auto)" : "", latency_changes,
            AT32(vst, NEXUS_VideoDecoderStatus__numDisplayed), AT32(vst, NEXUS_VideoDecoderStatus__numPicturesReceived));
    memset(lag, 0, sizeof lag);
}

static void put_pts(unsigned char *p, int marker, uint64_t pts)
{
    p[0] = (unsigned char)(marker << 4 | ((pts >> 29) & 0x0e) | 1);
    p[1] = (unsigned char)(pts >> 22);
    p[2] = (unsigned char)(((pts >> 14) & 0xfe) | 1);
    p[3] = (unsigned char)(pts >> 7);
    p[4] = (unsigned char)(((pts << 1) & 0xfe) | 1);
}

/* One PES (stream_id) split into 188-byte packets on pid, padded with adaptation stuffing. */
static int send_pes(unsigned pid, unsigned stream_id, const unsigned char *es, size_t n, uint64_t t_us)
{
    static unsigned char out[188 * 512];
    unsigned char pes[19];
    uint64_t pts = to_pts(t_us);
    size_t hl = 14, pes_len = 8 + n;
    pes[0] = 0; pes[1] = 0; pes[2] = 1; pes[3] = (unsigned char)stream_id;
    if (stream_id == 0xe0 || pes_len > 0xffff) pes_len = 0;   /* video: unbounded */
    pes[4] = (unsigned char)(pes_len >> 8); pes[5] = (unsigned char)pes_len;
    pes[6] = 0x84;   /* data alignment */
    pes[7] = 0x80;   /* PTS only */
    pes[8] = 5;
    put_pts(pes + 9, 2, pts);
    size_t total = hl + n, done = 0, o = 0;
    int first = 1;
    unsigned char *cc = &ts_cc[pid == VIDEO_PID ? 0 : 1];
    while (done < total) {
        unsigned char *p = out + o;
        size_t left = total - done, payload = left < 184 ? left : 184;
        p[0] = 0x47;
        p[1] = (unsigned char)((first ? 0x40 : 0) | (pid >> 8));
        p[2] = (unsigned char)pid;
        size_t at = 4;
        if (payload < 184) {   /* stuffing in an adaptation field */
            size_t af = 184 - payload;   /* bytes for the field including its length byte */
            p[3] = (unsigned char)(0x30 | (*cc & 0x0f));
            p[4] = (unsigned char)(af - 1);
            if (af > 1) { p[5] = 0; memset(p + 6, 0xff, af - 2); }
            at = 4 + af;
        } else p[3] = (unsigned char)(0x10 | (*cc & 0x0f));
        *cc = (unsigned char)((*cc + 1) & 0x0f);
        for (size_t k = 0; k < payload; k++, done++) p[at + k] = done < hl ? pes[done] : es[done - hl];
        o += 188;
        first = 0;
        if (o == sizeof out || done == total) {
            int rc = pump_write(out, o);
            if (rc) return rc;
            o = 0;
        }
    }
    return 0;
}

/* ---- Remote ---- */
static int poll_keys(void)
{
    U codes[WORDS(NEXUS_InputRouterCode)];
    unsigned count = 0;
    if (!input) return 0;
    for (int guard = 0; guard < 8; guard++) {
        memset(codes, 0, sizeof codes);
        if (NEXUS_InputClient_GetCodes(input, codes, 1, &count) || !count) return 0;
        if (AT32(codes, NEXUS_InputRouterCode__deviceType) != NEXUS_InputRouterDevice_eIrInput) continue;
        if (AT32(codes, NEXUS_InputRouterCode__data__irInput__mode) != 16) continue;
        if (AT8(codes, NEXUS_InputRouterCode__data__irInput__repeat)) continue;
        U code = AT32(codes, NEXUS_InputRouterCode__data__irInput__code);
        fprintf(stderr, "MIRROR_IR CODE=%08x\n", code);
        if (code == K_BACK || code == K_STOP) return 1;
        if (vol_keys[0] && code == vol_keys[0]) volume_change(1);
        else if (vol_keys[1] && code == vol_keys[1]) volume_change(-1);
        else if (vol_keys[2] && code == vol_keys[2]) volume_change(0);
    }
    return 0;
}

/* ---- Socket ---- */
static int connect_daemon(const char *path)
{
    struct sockaddr_un a;
    memset(&a, 0, sizeof a);
    a.sun_family = AF_UNIX;
    snprintf(a.sun_path, sizeof a.sun_path, "%s", path);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    if (connect(fd, (struct sockaddr *)&a, sizeof a)) { close(fd); return -1; }
    int buf = 2 * 1024 * 1024;
    setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &buf, sizeof buf);
    return fd;
}

static int read_full(int fd, unsigned char *p, size_t n)
{
    while (n) {
        ssize_t r = read(fd, p, n);
        if (r > 0) { p += r; n -= (size_t)r; continue; }
        if (r < 0 && errno == EINTR) { if (stopping) return -1; continue; }
        return -1;
    }
    return 0;
}

static void send_stop(int fd)
{
    unsigned char h[PHX_AP_HEADER];
    phx_ap_header(h, PHX_AP_STOP, 0, 0, 0);
    if (write(fd, h, sizeof h) != (ssize_t)sizeof h) fprintf(stderr, "MIRROR_STOP_SEND_FAILED\n");
}

static int audio_ac3;   /* the session's audio is AC-3 (the only codec this receiver plays) */
static int refused;     /* takeover failed for this session: do not retry on every frame */

static void handle(int fd, const unsigned char *h, const unsigned char *body, uint32_t len)
{
    uint64_t t = phx_ap_get64(h + 8);
    int type = h[0];
    switch (type) {
    case PHX_AP_HELLO:
        fprintf(stderr, "MIRROR_DAEMON %.*s\n", (int)len, body);
        break;
    case PHX_AP_SESSION_START:
        snprintf(device, sizeof device, "%.*s", (int)len, body);
        refused = 0;
        fprintf(stderr, "MIRROR_SESSION_START DEVICE=\"%.*s\"\n", (int)strcspn(device, "\n"), device);
        break;
    case PHX_AP_SESSION_END:
        release_decoders("session-end");
        refused = 0;
        have_base = 0;
        need_idr = 1;
        break;
    case PHX_AP_VIDEO_FORMAT:
        if (len >= 14)
            fprintf(stderr, "MIRROR_VIDEO_FORMAT SOURCE=%ux%u AREA=%ux%u\n", phx_ap_get16(body + 2), phx_ap_get16(body + 4),
                    phx_ap_get16(body + 10), phx_ap_get16(body + 12));
        break;
    case PHX_AP_AUDIO_FORMAT:
        audio_ac3 = len >= 1 && body[0] == PHX_AP_AUDIO_AC3;
        if (!audio_ac3) fprintf(stderr, "MIRROR_AUDIO_UNSUPPORTED CODEC=%d (set audio=ac3 in airplay.conf)\n", len ? body[0] : -1);
        break;
    case PHX_AP_VIDEO_AU:
    case PHX_AP_AUDIO_FRAME:
        if (type == PHX_AP_AUDIO_FRAME && !audio_ac3) break;
        if (!active && !refused) {
            int rc = acquire_decoders();
            if (rc) {
                fprintf(stderr, "MIRROR_START_FAILED STEP=%d\n", rc);
                release_decoders("start-failed");
                refused = 1;
                send_stop(fd);
            }
            need_idr = 1;
        }
        if (!active) break;
        last_media_ms = now_ms();
        {   /* a time more than 3 s off (the phone's clock not synced yet) would wreck the timeline */
            int64_t off = (int64_t)(t - mono_us());
            if (off > 3000000 || off < -3000000) {
                static long bad;
                if (!bad++ || !(bad % 100)) fprintf(stderr, "MIRROR_BAD_TIME TYPE=%d OFF_MS=%lld COUNT=%ld\n", type, (long long)(off / 1000), bad);
                if (type == PHX_AP_AUDIO_FRAME) break;
                t = mono_us();
            }
        }
        if (type == PHX_AP_VIDEO_AU) {
            if (need_idr && !(h[1] & PHX_AP_FLAG_IDR)) { dropped++; break; }
            need_idr = 0;
            lag_add(0, t);
            int rc = send_pes(VIDEO_PID, 0xe0, body, len, t);
            if (!stc_set) stc_sync(1);
            if (rc > 0) { need_idr = 1; fprintf(stderr, "MIRROR_BACKLOG_DROP VIDEO DROPPED=%ld\n", ++dropped); }
        } else if (apid_ch && astarted) {
            lag_add(1, t);
            if (send_pes(AUDIO_PID, 0xbd, body, len, t) > 0) dropped++;
            if (!stc_set) stc_sync(1);
        }
        break;
    case PHX_AP_VIDEO_STOP:
        if (active) release_decoders("video-stop");
        have_base = 0;
        need_idr = 1;
        break;
    case PHX_AP_VOLUME:
        if (len >= 4) {
            int32_t mdb = (int32_t)phx_ap_get32(body);
            phone_muted = mdb <= PHX_AP_VOLUME_MUTE;
            phone_mdb = phone_muted ? 0 : mdb;
            if (astarted) volume_apply();
        }
        break;
    case PHX_AP_FLUSH:
        if (active && len >= 1) {
            if ((body[0] & 1) && video) { NEXUS_SimpleVideoDecoder_Flush(video); need_idr = 1; }
            if ((body[0] & 2) && audio && astarted) NEXUS_SimpleAudioDecoder_Flush(audio);
        }
        break;
    case PHX_AP_PIN:
        fprintf(stderr, "MIRROR_PIN %.*s\n", (int)len, body);
        break;
    default:
        break;
    }
}

int main(int argc, char **argv)
{
    const char *path = argc > 1 ? argv[1] : PHX_AP_DEFAULT_SOCKET;
    if (argc > 1 && !strcmp(argv[1], "--version")) { puts("phoenix-mirror 1.0"); return 0; }
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    signal(SIGPIPE, SIG_IGN);
    volume_load();
    int idle_ms = env_int("MIRROR_IDLE_MS", 5000);
    long last_sync_ms = 0;
    const char *lat = getenv("MIRROR_LATENCY_MS");
    latency_auto = !lat || !*lat || !strcmp(lat, "auto");
    latency_ms = latency_auto ? LATENCY_START_MS : env_int("MIRROR_LATENCY_MS", 150);
    if (latency_ms < 0) latency_ms = 0;
    if (latency_ms > 2000) latency_ms = 2000;
    buffer_ms = env_int("MIRROR_BUFFER_MS", 80);
    if (buffer_ms < 0) buffer_ms = 0;
    if (buffer_ms > 2000) buffer_ms = 2000;
    static unsigned char body[PHX_AP_MAX_PAYLOAD];
    fprintf(stderr, "MIRROR_READY SOCKET=%s TSM=%d LATENCY_MS=%s BUFFER_MS=%d ZERO_DELAY=%d\n", path, env_int("MIRROR_TSM", 1),
            latency_auto ? "auto" : lat, buffer_ms, env_int("MIRROR_ZERO_DELAY", 1));
    while (!stopping) {
        int fd = connect_daemon(path);
        if (fd < 0) { sleep_ms(1000); continue; }
        fprintf(stderr, "MIRROR_CONNECTED\n");
        while (!stopping) {
            struct pollfd p = { fd, POLLIN, 0 };
            int n = poll(&p, 1, 20);
            long now = now_ms();
            if (active) {
                if (poll_keys()) { fprintf(stderr, "MIRROR_STOP_KEY\n"); send_stop(fd); release_decoders("key"); refused = 1; }
                else if (now - last_media_ms > idle_ms) release_decoders("idle");
                if (active && now - last_status_ms >= 1000) { last_status_ms = now; write_status(1); stc_sync(0); }
                if (active && now - last_sync_ms >= 5000) { last_sync_ms = now; sync_report(); }
                if (active && now - last_mode_ms >= 500) {
                    last_mode_ms = now;
                    int mode = phoenix_audio_preference();
                    if (mode != audio_mode && !phoenix_audio_route(NxClient_GetAudioSettings, NxClient_SetAudioSettings, mode)) {
                        audio_mode = mode;
                        volume_apply();
                    }
                }
            }
            if (n < 0 && errno != EINTR) break;
            if (n <= 0) continue;
            unsigned char h[PHX_AP_HEADER];
            if (read_full(fd, h, sizeof h)) break;
            uint32_t len = phx_ap_get32(h + 4);
            if (len > PHX_AP_MAX_PAYLOAD) { fprintf(stderr, "MIRROR_PROTOCOL_ERROR LEN=%u\n", len); break; }
            if (len && read_full(fd, body, len)) break;
            handle(fd, h, body, len);
        }
        close(fd);
        release_decoders("daemon-gone");
        fprintf(stderr, "MIRROR_DISCONNECTED\n");
        if (!stopping) sleep_ms(1000);
    }
    release_decoders("exit");
    if (joined) NxClient_Uninit();
    return 0;
}

#ifndef PHOENIX_MIRROR_HOST_TEST
/* Entry without Debian crt files, as phoenix-player: the vendor glibc 2.18 start-up path. */
__asm__(".text\n.global _start\n.type _start,%function\n_start:\n"
        "  mov fp, #0\n  mov lr, #0\n  pop {r1}\n  mov r2, sp\n"
        "  push {r2}\n  push {r0}\n  mov ip, #0\n  push {ip}\n"
        "  mov r3, #0\n  ldr r0, =main\n  bl __libc_start_main\n  b .\n  .ltorg\n");
#endif
