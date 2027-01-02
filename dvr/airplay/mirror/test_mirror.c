/* Host test for phoenix-mirror: MPEG-TS packing, PTS mapping and the protocol helpers,
 * with the NEXUS calls replaced by stubs. Run by airplay/build.sh before the ARM build. */
#define PHOENIX_MIRROR_HOST_TEST 1
#define main mirror_main
#include "phoenix-mirror.c"
#undef main
#include <assert.h>
#pragma GCC diagnostic ignored "-Wunused-parameter"

static unsigned char sink[188 * 2048];
static size_t sink_n, pump_room = sizeof sink;
static unsigned char pump_buf[188 * 4096];

#define STUB_V(name, ...) void name(__VA_ARGS__) {}
#define STUB_I(name, ...) int name(__VA_ARGS__) { return 0; }
#define STUB_P(name, ...) void *name(__VA_ARGS__) { return NULL; }
STUB_V(NxClient_GetDefaultJoinSettings, void *a) STUB_I(NxClient_Join, const void *a) STUB_V(NxClient_Uninit, void)
STUB_V(NxClient_GetDefaultAllocSettings, void *a) STUB_I(NxClient_Alloc, const void *a, void *b) STUB_V(NxClient_Free, const void *a)
STUB_V(NxClient_GetDefaultConnectSettings, void *a) STUB_I(NxClient_Connect, const void *a, unsigned *b)
STUB_I(NxClient_GetAudioSettings, void *a) STUB_I(NxClient_SetAudioSettings, const void *a) STUB_V(NxClient_Disconnect, unsigned a)
STUB_P(NEXUS_SurfaceClient_Acquire, unsigned a) STUB_V(NEXUS_SurfaceClient_Release, void *a)
STUB_P(NEXUS_SurfaceClient_AcquireVideoWindow, void *a, unsigned b) STUB_V(NEXUS_SurfaceClient_ReleaseVideoWindow, void *a)
STUB_V(NEXUS_SurfaceClient_GetSettings, void *a, void *b) STUB_I(NEXUS_SurfaceClient_SetSettings, void *a, const void *b)
STUB_P(NEXUS_SimpleVideoDecoder_Acquire, unsigned a) STUB_V(NEXUS_SimpleVideoDecoder_Release, void *a)
STUB_V(NEXUS_SimpleVideoDecoder_GetDefaultStartSettings, void *a) STUB_I(NEXUS_SimpleVideoDecoder_Start, void *a, const void *b)
STUB_V(NEXUS_SimpleVideoDecoder_Stop, void *a) STUB_V(NEXUS_SimpleVideoDecoder_Flush, void *a)
STUB_I(NEXUS_SimpleVideoDecoder_SetStcChannel, void *a, void *b) STUB_V(NEXUS_SimpleVideoDecoder_GetSettings, void *a, void *b)
STUB_I(NEXUS_SimpleVideoDecoder_SetSettings, void *a, const void *b) STUB_I(NEXUS_SimpleVideoDecoder_GetStatus, void *a, void *b)
STUB_P(NEXUS_SimpleAudioDecoder_Acquire, unsigned a) STUB_V(NEXUS_SimpleAudioDecoder_Release, void *a)
STUB_V(NEXUS_SimpleAudioDecoder_GetDefaultStartSettings, void *a) STUB_I(NEXUS_SimpleAudioDecoder_Start, void *a, const void *b)
STUB_V(NEXUS_SimpleAudioDecoder_Stop, void *a) STUB_V(NEXUS_SimpleAudioDecoder_Flush, void *a)
STUB_I(NEXUS_SimpleAudioDecoder_SetStcChannel, void *a, void *b) STUB_V(NEXUS_SimpleAudioDecoder_GetSettings, void *a, void *b)
STUB_I(NEXUS_SimpleAudioDecoder_SetSettings, void *a, const void *b)
STUB_P(NEXUS_SimpleStcChannel_Create, const void *a) STUB_V(NEXUS_SimpleStcChannel_Destroy, void *a)
STUB_V(NEXUS_SimpleStcChannel_GetSettings, void *a, void *b) STUB_I(NEXUS_SimpleStcChannel_SetSettings, void *a, const void *b)
STUB_P(NEXUS_Playpump_Open, unsigned a, const void *b) STUB_V(NEXUS_Playpump_Close, void *a)
STUB_V(NEXUS_Playpump_GetSettings, void *a, void *b) STUB_I(NEXUS_Playpump_SetSettings, void *a, const void *b)
STUB_V(NEXUS_Playpump_GetDefaultOpenPidChannelSettings, void *a) STUB_P(NEXUS_Playpump_OpenPidChannel, void *a, unsigned b, const void *c)
STUB_I(NEXUS_Playpump_ClosePidChannel, void *a, void *b) STUB_I(NEXUS_Playpump_Start, void *a) STUB_V(NEXUS_Playpump_Stop, void *a)
STUB_I(NEXUS_Playpump_Flush, void *a)
STUB_V(NEXUS_SimpleVideoDecoder_GetExtendedSettings, void *a, void *b) STUB_I(NEXUS_SimpleVideoDecoder_SetExtendedSettings, void *a, const void *b)
STUB_I(NEXUS_SimpleAudioDecoder_GetStatus, void *a, void *b) STUB_I(NEXUS_SimpleStcChannel_GetStc, void *a, U *b)
STUB_I(NEXUS_SimpleStcChannel_SetStc, void *a, U b)
STUB_P(NEXUS_InputClient_Acquire, unsigned a) STUB_V(NEXUS_InputClient_Release, void *a)
STUB_I(NEXUS_InputClient_GetCodes, void *a, void *b, unsigned c, unsigned *d)

/* The pump hands out at most pump_room bytes at a time, in odd sizes, to exercise splitting. */
int NEXUS_Playpump_GetBuffer(void *p, void **buf, size_t *room)
{
    (void)p;
    size_t left = sizeof sink - sink_n;
    *buf = pump_buf;
    *room = left < pump_room ? left : pump_room;
    return 0;
}
int NEXUS_Playpump_WriteComplete(void *p, size_t skip, size_t n)
{
    (void)p; (void)skip;
    memcpy(sink + sink_n, pump_buf, n);
    sink_n += n;
    return 0;
}

/* Reassemble the PES carried on pid from the captured TS; checks packet structure. */
static size_t collect(unsigned pid, unsigned char *pes, size_t cap, int *starts, unsigned *cc_errors)
{
    size_t n = 0;
    int last_cc = -1;
    *starts = 0; *cc_errors = 0;
    assert(sink_n % 188 == 0);
    for (size_t o = 0; o < sink_n; o += 188) {
        const unsigned char *p = sink + o;
        assert(p[0] == 0x47);
        if ((((unsigned)p[1] & 0x1f) << 8 | p[2]) != pid) continue;
        int cc = p[3] & 0x0f, afc = (p[3] >> 4) & 3;
        if (last_cc >= 0 && cc != ((last_cc + 1) & 0x0f)) (*cc_errors)++;
        last_cc = cc;
        if (p[1] & 0x40) (*starts)++;
        size_t at = 4;
        if (afc & 2) at += 1u + p[4];
        assert(afc & 1);
        assert(at <= 188);
        memcpy(pes + n, p + at, 188 - at);
        n += 188 - at;
        assert(n < cap);
    }
    return n;
}

static uint64_t read_pts(const unsigned char *p)
{
    return ((uint64_t)(p[0] >> 1) & 7) << 30 | (uint64_t)p[1] << 22 | (uint64_t)(p[2] >> 1) << 15 | (uint64_t)p[3] << 7 | p[4] >> 1;
}

int main(void)
{
    static unsigned char es[50000], pes[60000];
    for (size_t i = 0; i < sizeof es; i++) es[i] = (unsigned char)(i * 7 + 3);
    pump = (void *)1;
    /* Video: 50000-byte access unit, pump room 1000 bytes at a time. */
    pump_room = 1000;
    assert(send_pes(VIDEO_PID, 0xe0, es, sizeof es, 5000000) == 0);
    int starts; unsigned ccerr;
    size_t n = collect(VIDEO_PID, pes, sizeof pes, &starts, &ccerr);
    assert(starts == 1 && ccerr == 0);
    assert(pes[0] == 0 && pes[1] == 0 && pes[2] == 1 && pes[3] == 0xe0);
    assert(pes[4] == 0 && pes[5] == 0);          /* unbounded video PES */
    assert(pes[7] == 0x80 && pes[8] == 5);
    assert(read_pts(pes + 9) == 90000);          /* first timestamp maps to the 1 s head start */
    assert(n == 14 + sizeof es && !memcmp(pes + 14, es, sizeof es));
    /* Audio: a 768-byte AC-3 frame 32 ms later, exact PES length, PTS +2880 ticks. */
    sink_n = 0;
    pump_room = sizeof sink;
    assert(send_pes(AUDIO_PID, 0xbd, es, 768, 5032000) == 0);
    n = collect(AUDIO_PID, pes, sizeof pes, &starts, &ccerr);
    assert(starts == 1 && ccerr == 0 && sink_n == 188 * 5);
    assert(pes[3] == 0xbd && ((size_t)pes[4] << 8 | pes[5]) == 8 + 768u);
    assert(read_pts(pes + 9) == 90000 + 2880);
    assert(n == 14 + 768 && !memcmp(pes + 14, es, 768));
    /* A short payload that needs a one-byte adaptation field (183 payload bytes). */
    sink_n = 0;
    assert(send_pes(AUDIO_PID, 0xbd, es, 183 - 14, 5064000) == 0);
    assert(sink_n == 188 && sink[3] >> 4 == 3 && sink[4] == 0);
    n = collect(AUDIO_PID, pes, sizeof pes, &starts, &ccerr);
    assert(n == 183 && !memcmp(pes + 14, es, 183 - 14));
    /* PTS wraps at 33 bits; times before the base go backwards from the head start. */
    assert(to_pts(5000000 - 1000000) == 0);
    /* STC target: media due latency ago, in 45 kHz units on the same timeline. */
    latency_ms = 150;
    assert(stc_target(5000000 + 150000) == 45000);
    assert(stc_target(6000000 + 150000) == 45000 + 45000);
    /* Auto latency: frames arriving 100 ms before their stamp, buffer 80 ms. Down only on a
     * full 10 s window and after 20 s without a change, to -10 ms (10 ms headroom). */
    latency_auto = 1; buffer_ms = 80; latency_ms = 150; latency_reset();
    for (int i = 0; i < 19; i++) { win_min = 100; win_n = 1; assert(!latency_update() && latency_ms == 150); }
    win_min = 100; win_n = 1;
    assert(latency_update() && latency_ms == -10);
    assert(stc_target(5000000 - 10000) == 45000);   /* negative: STC runs ahead of the stamps */
    /* One late second (margin 30 ms < 40) changes nothing; a second one in three raises it. */
    win_min = 40; win_n = 1;
    assert(!latency_update() && latency_ms == -10);
    win_min = 100; win_n = 1;
    assert(!latency_update());
    win_min = 45; win_n = 1;
    assert(latency_update() && latency_ms == 80 + 20 - 40);
    /* A second with nothing arriving is not counted. */
    win_n = 0;
    assert(!latency_update() && latency_ms == 60);
    latency_auto = 0; latency_ms = 150;
    win_min = 500; win_n = 1;
    assert(!latency_update() && latency_ms == 150);   /* fixed latency_ms never moves */
    /* Protocol helpers. */
    unsigned char h[PHX_AP_HEADER];
    phx_ap_header(h, PHX_AP_VIDEO_AU, PHX_AP_FLAG_IDR, 123456, 0x0102030405060708ULL);
    assert(h[0] == PHX_AP_VIDEO_AU && h[1] == 1 && phx_ap_get32(h + 4) == 123456 && phx_ap_get64(h + 8) == 0x0102030405060708ULL);
    /* Phone volume gain table: 0 dB unity, -6 dB about half, -20 dB a tenth. */
    assert(db_gain_q16[0] == 65536 && db_gain_q16[6] > 32700 && db_gain_q16[6] < 32900 && db_gain_q16[20] == 6554);
    puts("MIRROR_HOST_TESTS_PASSED");
    return 0;
}
