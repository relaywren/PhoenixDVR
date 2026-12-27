/* Dedicated live tuner (tuner 4), included by manager.c. Added 14 Nov 2026.
 *
 * GET /live/<frequency>/<sid> uses the last tuner only. Like /stream it returns the
 * service as MPEG-TS (the HTML menu records it as the live pause buffer), and while the
 * connection is open it also decodes the service straight to the screen: tuner -> parser
 * band -> PID channels -> NEXUS simple video/audio decoders with a PCR STC, as the stock
 * UI's Ag_dvb_play did. GET /decode/off releases the decoders (so the vendor play app can
 * use them for the paused buffer) and /decode/on takes them back; both wait up to 3 s and
 * answer {"decoding":0|1}. /stream requests use tuners 1-3 only.
 *
 * Structure layouts are from the DWARF of the preserved play binary (7252 SDK 17.1):
 *   NxClient_AllocSettings 40 B: simpleVideoDecoder 0x0, simpleAudioDecoder 0x4, surfaceClient 0xc
 *   NxClient_AllocResults 332 B: surfaceClient[16].id 0x0, simpleVideoDecoder[16].id 0x40,
 *                                simpleAudioDecoder.id 0x80
 *   NxClient_ConnectSettings 1936 B: simpleVideoDecoder[0] {id 0x0, surfaceClientId 0x4,
 *                                windowId 0x8}, simpleAudioDecoder.id 0x500
 *   NEXUS_SimpleStcChannelSettings 64 B: mode 0x0 (ePcr 0), modeSettings.pcr.pidChannel 0x4
 *   NEXUS_SimpleVideoDecoderStartSettings 80 B: settings.pidChannel 0x0, settings.codec 0x8
 *   NEXUS_SimpleAudioDecoderStartSettings 136 B: primary.pidChannel 0x0, primary.codec 0x4
 *   NEXUS_VideoCodec: Mpeg2 2, H264 5, H265 19.  NEXUS_AudioCodec: Mpeg 1, AacAdts 3,
 *   AacPlusLoas 5, Ac3 7, Ac3Plus 8.
 * MPEG audio is chosen last: it plays silent through this box's HDMI path (ABC, 12 Nov).
 * The decoder functions are looked up at run time; when absent (host tests) the live
 * tuner still streams, it just does not decode.
 */
#define LIVE_SLOT (SLOTS - 1)
#include "../player/nexus-abi.h"
#include "../player/audio-routing.h"
#include "../player/audio-preference.h"
#include "../player/audio-volume.h"
static atomic_int live_want = 1;   /* decoders wanted on the live tuner */
static atomic_int live_decoding;   /* decoders currently running */

struct live_av { unsigned vpid, vcodec, apid, acodec, arank, pcr; int found; };

/* Parse a PMT carried in one packet (true for every profile here). */
static void live_parse_pmt(const unsigned char *q, unsigned pmt, struct live_av *av) {
    unsigned pid = ((unsigned)(q[1] & 31) << 8) | q[2];
    if (pid != pmt || !(q[1] & 0x40)) return;
    unsigned afc = (q[3] >> 4) & 3, at = 4;
    if (!(afc & 1)) return;
    if (afc & 2) at += 1u + q[4];
    if (at >= 188) return;
    at += 1u + q[at];
    if (at + 12 > 188 || q[at] != 2) return;
    unsigned len = ((unsigned)(q[at + 1] & 15) << 8) | q[at + 2];
    unsigned end = at + 3 + len - 4;
    if (end > 188) end = 188;
    unsigned pcr = ((unsigned)(q[at + 8] & 31) << 8) | q[at + 9];
    unsigned j = at + 12 + (((unsigned)(q[at + 10] & 15) << 8) | q[at + 11]);
    struct live_av out = {0, 0, 0, 0, 0, pcr, 0};
    while (j + 5 <= end) {
        unsigned type = q[j], es = ((unsigned)(q[j + 1] & 31) << 8) | q[j + 2];
        unsigned info = ((unsigned)(q[j + 3] & 15) << 8) | q[j + 4];
        unsigned vcodec = type == 0x02 ? 2 : type == 0x1b ? 5 : type == 0x24 ? 19 : 0;
        unsigned acodec = 0, rank = 0;   /* higher rank preferred */
        if (type == 0x87) { acodec = 8; rank = 5; }
        else if (type == 0x81) { acodec = 7; rank = 4; }
        else if (type == 0x11) { acodec = 5; rank = 3; }
        else if (type == 0x0f) { acodec = 3; rank = 2; }
        else if (type == 0x03 || type == 0x04) { acodec = 1; rank = 1; }
        else if (type == 0x06) {
            for (unsigned d = j + 5; d + 2 <= j + 5 + info && d + 2 <= end; d += 2u + q[d + 1]) {
                if (q[d] == 0x7a) { acodec = 8; rank = 5; }
                else if (q[d] == 0x6a && rank < 4) { acodec = 7; rank = 4; }
                else if (q[d] == 0x7c && rank < 3) { acodec = 5; rank = 3; }
            }
        }
        /* ISO 639 descriptor audio_type 2/3 = hearing/visually impaired (audio description,
         * ABC HD's AAC and ABC SD's second MPEG track): any main track wins over them. */
        if (acodec) {
            int described = 0;
            for (unsigned d = j + 5; d + 2 <= j + 5 + info && d + 2 <= end; d += 2u + q[d + 1])
                if (q[d] == 0x0a && q[d + 1] >= 4 && d + 6 <= end && (q[d + 5] == 2 || q[d + 5] == 3)) described = 1;
            rank += described ? 0 : 10;
        }
        if (vcodec && !out.vpid) { out.vpid = es; out.vcodec = vcodec; }
        if (acodec && rank > out.arank) { out.apid = es; out.acodec = acodec; out.arank = rank; }
        j += 5 + info;
    }
    if (out.vpid) { out.found = 1; *av = out; }
}

/* Vendor decoder API, resolved once. */
static void (*nx_alloc_defaults)(void *), (*nx_connect_defaults)(void *), (*nx_free)(const void *);
static int (*nx_alloc)(const void *, void *), (*nx_connect)(const void *, unsigned *);
static void (*nx_disconnect)(unsigned);
static void *(*sc_acquire)(unsigned), *(*sc_window)(void *, unsigned);
static void (*sc_release)(void *), (*sc_release_window)(void *);
static void *(*vdec_acquire)(unsigned), *(*adec_acquire)(unsigned);
static void (*vdec_release)(void *), (*adec_release)(void *);
static void (*vdec_defaults)(void *), (*adec_defaults)(void *);
static int (*vdec_start)(void *, const void *), (*adec_start)(void *, const void *);
static void (*vdec_stop)(void *), (*adec_stop)(void *);
static int (*vdec_stc)(void *, void *), (*adec_stc)(void *, void *);
static void (*adec_get)(void *, void *);
static int (*adec_set)(void *, const void *);
static int (*nx_audio_get)(void *), (*nx_audio_set)(const void *);
static void *(*live_input_acquire)(unsigned);
static void (*live_input_release)(void *);
static int (*live_input_codes)(void *, void *, unsigned, unsigned *);
static void *(*stc_create)(const void *);
static void (*stc_destroy)(void *), (*stc_get)(void *, void *);
static int (*stc_set)(void *, const void *);
static int live_resolved;   /* 0 not tried, 1 ok, -1 unavailable */

#define LIVE_SYM(target, name) do { *(void **)(&(target)) = dlsym(RTLD_DEFAULT, name); \
    if (!(target)) { fprintf(stderr, "LIVE_MISSING %s\n", name); live_resolved = -1; return -1; } } while (0)
static int live_resolve(void) {
    if (live_resolved) return live_resolved > 0 ? 0 : -1;
    LIVE_SYM(nx_alloc_defaults, "NxClient_GetDefaultAllocSettings"); LIVE_SYM(nx_alloc, "NxClient_Alloc");
    LIVE_SYM(nx_free, "NxClient_Free"); LIVE_SYM(nx_connect_defaults, "NxClient_GetDefaultConnectSettings");
    LIVE_SYM(nx_connect, "NxClient_Connect"); LIVE_SYM(nx_disconnect, "NxClient_Disconnect");
    LIVE_SYM(sc_acquire, "NEXUS_SurfaceClient_Acquire"); LIVE_SYM(sc_release, "NEXUS_SurfaceClient_Release");
    LIVE_SYM(sc_window, "NEXUS_SurfaceClient_AcquireVideoWindow");
    LIVE_SYM(sc_release_window, "NEXUS_SurfaceClient_ReleaseVideoWindow");
    LIVE_SYM(vdec_acquire, "NEXUS_SimpleVideoDecoder_Acquire"); LIVE_SYM(vdec_release, "NEXUS_SimpleVideoDecoder_Release");
    LIVE_SYM(adec_acquire, "NEXUS_SimpleAudioDecoder_Acquire"); LIVE_SYM(adec_release, "NEXUS_SimpleAudioDecoder_Release");
    LIVE_SYM(vdec_defaults, "NEXUS_SimpleVideoDecoder_GetDefaultStartSettings");
    LIVE_SYM(adec_defaults, "NEXUS_SimpleAudioDecoder_GetDefaultStartSettings");
    LIVE_SYM(vdec_start, "NEXUS_SimpleVideoDecoder_Start"); LIVE_SYM(adec_start, "NEXUS_SimpleAudioDecoder_Start");
    LIVE_SYM(vdec_stop, "NEXUS_SimpleVideoDecoder_Stop"); LIVE_SYM(adec_stop, "NEXUS_SimpleAudioDecoder_Stop");
    LIVE_SYM(vdec_stc, "NEXUS_SimpleVideoDecoder_SetStcChannel"); LIVE_SYM(adec_stc, "NEXUS_SimpleAudioDecoder_SetStcChannel");
    LIVE_SYM(stc_create, "NEXUS_SimpleStcChannel_Create"); LIVE_SYM(stc_destroy, "NEXUS_SimpleStcChannel_Destroy");
    LIVE_SYM(stc_get, "NEXUS_SimpleStcChannel_GetSettings"); LIVE_SYM(stc_set, "NEXUS_SimpleStcChannel_SetSettings");
    LIVE_SYM(adec_get, "NEXUS_SimpleAudioDecoder_GetSettings"); LIVE_SYM(adec_set, "NEXUS_SimpleAudioDecoder_SetSettings");
    *(void **)(&nx_audio_get) = dlsym(RTLD_DEFAULT, "NxClient_GetAudioSettings");
    *(void **)(&nx_audio_set) = dlsym(RTLD_DEFAULT, "NxClient_SetAudioSettings");
    /* Optional: missing IR support must not prevent live TV or recordings. */
    *(void **)(&live_input_acquire) = dlsym(RTLD_DEFAULT, "NEXUS_InputClient_Acquire");
    *(void **)(&live_input_release) = dlsym(RTLD_DEFAULT, "NEXUS_InputClient_Release");
    *(void **)(&live_input_codes) = dlsym(RTLD_DEFAULT, "NEXUS_InputClient_GetCodes");
    live_resolved = 1;
    return 0;
}

struct live_dec {
    int allocated, connected, vstarted, astarted;
    unsigned connect;
    U alloc[332 / 4];
    void *video, *audio, *stc, *sc, *window, *input;
    int volume, muted;
    int audio_mode;
    U volume_keys[3];
    long volume_published;
};

#ifndef LIVE_VOLUME_FILE
#define LIVE_VOLUME_FILE "/tmp/player-volume"
#define LIVE_VOLUME_KEYS "/tmp/volume-keys"
#define LIVE_VOLUME_STATUS "/tmp/live-volume"
#endif
static const int live_volumes[21] = PHOENIX_VOLUME_TABLE;
static unsigned live_volume_tick;

static void live_volume_load(struct live_dec *d) {
    d->volume = 20; d->muted = 0;
    FILE *f = fopen(LIVE_VOLUME_FILE, "r");
    int level, mute;
    if (f) {
        char saved[64];
        if (fgets(saved, sizeof saved, f) && legacy_sscanf(saved, "%d %d", &level, &mute) == 2 &&
            level >= 0 && level <= 20 && (mute == 0 || mute == 1)) {
            d->volume = level; d->muted = mute;
        }
        fclose(f);
    }
    char mapping[64] = "fd02fb04,fc03fb04,f609fb04";
    f = fopen(LIVE_VOLUME_KEYS, "r");
    if (f) {
        mapping[0] = 0;
        if (!fgets(mapping, sizeof mapping, f)) mapping[0] = 0;
        fclose(f);
    }
    memset(d->volume_keys, 0, sizeof d->volume_keys);
    int key = 0, digits = 0, invalid = 0;
    for (const char *s = mapping; *s && *s != '\n' && key < 3; s++) {
        unsigned digit;
        if (*s == ',') { key++; digits = 0; continue; }
        if (*s >= '0' && *s <= '9') digit = (unsigned)(*s - '0');
        else if (*s >= 'a' && *s <= 'f') digit = (unsigned)(*s - 'a' + 10);
        else if (*s >= 'A' && *s <= 'F') digit = (unsigned)(*s - 'A' + 10);
        else { invalid = 1; break; }
        if (++digits > 8) { invalid = 1; break; }
        d->volume_keys[key] = d->volume_keys[key] << 4 | digit;
    }
    if (invalid || key != 2) memset(d->volume_keys, 0, sizeof d->volume_keys);
}

static void live_volume_publish(struct live_dec *d) {
    FILE *f = fopen(LIVE_VOLUME_STATUS ".new", "w");
    if (f) {
        fprintf(f, "POS=0 STATE=0 RATE=1000 SCRUB=-1 VOL=%d MUTE=%d VTICK=%u\n",
                d->audio_mode == NxClient_AudioOutputMode_ePcm ? d->volume : -1, d->muted, live_volume_tick);
        if (!fclose(f)) rename(LIVE_VOLUME_STATUS ".new", LIVE_VOLUME_STATUS);
    }
    d->volume_published = tick();
}

/* All decoder operations stay on the live worker, never the HTTP/control thread. */
static int live_volume_apply(struct live_dec *d) {
    U st[NEXUS_SimpleAudioDecoderSettings_SIZE / 4 + 8];
    static const unsigned part[3] = {0, 0x1c8, 0x390};
    if (!d->audio) return -1;
    memset(st, 0, sizeof st);
    adec_get(d->audio, st);
    int pcm = d->audio_mode == NxClient_AudioOutputMode_ePcm;
    int gain = pcm ? live_volumes[d->volume] : 0x800000;
    for (int k = 0; k < 3; k++) {
        int32_t *matrix = (int32_t *)((unsigned char *)st + part[k] + 0xb0);
        for (int i = 0; i < 8; i++) for (int j = 0; j < 8; j++)
            matrix[i * 8 + j] = i == j ? gain : 0;
        ((unsigned char *)st)[part[k] + 0x1b0] = (unsigned char)(pcm && d->muted);
    }
    int rc = adec_set(d->audio, st);
    if (!rc) {
        /* Acceptance alone does not prove audible attenuation. Read back through
         * the same decoder handle used for the write. */
        memset(st, 0, sizeof st);
        adec_get(d->audio, st);
        fprintf(stderr, "LIVE_VOLUME_READBACK WANT=%08x PRIMARY=%08x SECONDARY=%08x DESCRIPTION=%08x MUTE=%u\n",
                gain, st[0xb0 / 4], st[(0x1c8 + 0xb0) / 4],
                st[(0x390 + 0xb0) / 4], ((unsigned char *)st)[0x1b0]);
    }
    return rc;
}

static void live_volume_key(struct live_dec *d, U code) {
    int dir;
    if (!code || !d->audio || !d->astarted || d->audio_mode != NxClient_AudioOutputMode_ePcm) return;
    if (code == d->volume_keys[0]) dir = 1;
    else if (code == d->volume_keys[1]) dir = -1;
    else if (code == d->volume_keys[2]) dir = 0;
    else return;
    int before = d->volume, was_muted = d->muted;
    if (!dir) d->muted = !d->muted;
    else {
        d->muted = 0; d->volume += dir;
        if (d->volume < 0) d->volume = 0;
        if (d->volume > 20) d->volume = 20;
    }
    int rc = live_volume_apply(d);
    if (rc) { d->volume = before; d->muted = was_muted; }
    else {
        FILE *f = fopen(LIVE_VOLUME_FILE ".new", "w");
        if (f) {
            fprintf(f, "%d %d\n", d->volume, d->muted);
            if (!fclose(f)) rename(LIVE_VOLUME_FILE ".new", LIVE_VOLUME_FILE);
        }
        live_volume_tick++;
        live_volume_publish(d);
    }
    fprintf(stderr, "LIVE_VOLUME LEVEL=%d MUTE=%d RC=%d\n", d->volume, d->muted, rc);
}

static void live_volume_poll(struct live_dec *d) {
    if (tick() != d->volume_published) {
        int mode = phoenix_audio_preference();
        if (mode != d->audio_mode) {
            int rc = phoenix_audio_route(nx_audio_get, nx_audio_set, mode);
            if (!rc) { d->audio_mode = mode; live_volume_apply(d); }
            fprintf(stderr, "LIVE_AUDIO_MODE MODE=%d RC=%d\n", mode, rc);
        }
    }
    if (d->input && live_input_codes) {
        U codes[NEXUS_InputRouterCode_SIZE / 4];
        for (int guard = 0; guard < 8; guard++) {
            unsigned count = 0;
            memset(codes, 0, sizeof codes);
            if (live_input_codes(d->input, codes, 1, &count) || !count) break;
            if (codes[NEXUS_InputRouterCode__deviceType / 4] != NEXUS_InputRouterDevice_eIrInput ||
                codes[NEXUS_InputRouterCode__data__irInput__mode / 4] != 16 ||
                ((unsigned char *)codes)[NEXUS_InputRouterCode__data__irInput__repeat]) continue;
            U code = codes[NEXUS_InputRouterCode__data__irInput__code / 4];
            fprintf(stderr, "LIVE_IR CODE=%08x\n", code);
            live_volume_key(d, code);
        }
    }
    if (tick() != d->volume_published) live_volume_publish(d);
}

static void live_stop(struct live_dec *d) {
    if (d->input && live_input_release) live_input_release(d->input);
    unlink(LIVE_VOLUME_STATUS);
    if (d->astarted) adec_stop(d->audio);
    if (d->vstarted) vdec_stop(d->video);
    if (d->audio) adec_stc(d->audio, NULL);
    if (d->video) vdec_stc(d->video, NULL);
    if (d->stc) stc_destroy(d->stc);
    if (d->audio) adec_release(d->audio);
    if (d->video) vdec_release(d->video);
    if (d->connected) nx_disconnect(d->connect);
    if (d->window) sc_release_window(d->window);
    if (d->sc) sc_release(d->sc);
    if (d->allocated) nx_free(d->alloc);
    memset(d, 0, sizeof *d);
    atomic_store(&live_decoding, 0);
    fprintf(stderr, "LIVE_DECODE_STOPPED\n");
}

/* vpid/apid/pcr are PID channel handles; apid may be NULL (no usable audio). */
static int live_start(struct live_dec *d, const struct live_av *av, void *vpid, void *apid, void *pcr) {
    U as[40 / 4], cs[1936 / 4], ss[64 / 4], vs[80 / 4], au[136 / 4];
    int step = 0;
    if (live_resolve()) return -1;
    memset(d, 0, sizeof *d);
    live_volume_load(d);
    d->audio_mode = phoenix_audio_preference();
    nx_alloc_defaults(as); as[0] = 1; as[1] = apid ? 1 : 0; as[3] = 1;
    int have_ir = live_input_acquire && live_input_release && live_input_codes;
    have_ir = have_ir && (d->volume_keys[0] || d->volume_keys[1] || d->volume_keys[2]);
    if (have_ir) as[NxClient_AllocSettings__inputClient / 4] = 1;
    step = 1; if (nx_alloc(as, d->alloc)) goto fail;
    d->allocated = 1;
    unsigned scid = d->alloc[0], vid = d->alloc[0x40 / 4], aid = d->alloc[0x80 / 4];
    step = 2; d->sc = sc_acquire(scid); if (!d->sc) goto fail;
    d->window = sc_window(d->sc, 0);
    nx_connect_defaults(cs); cs[0] = vid; cs[1] = scid; cs[2] = 0; if (apid) cs[0x500 / 4] = aid;
    step = 3; if (nx_connect(cs, &d->connect)) goto fail;
    d->connected = 1;
    fprintf(stderr, "LIVE_AUDIO_MODE MODE=%d RC=%d\n", d->audio_mode, phoenix_audio_route(nx_audio_get, nx_audio_set, d->audio_mode));
    step = 4; d->video = vdec_acquire(vid); if (!d->video) goto fail;
    if (apid) { d->audio = adec_acquire(aid); if (!d->audio) apid = NULL; else fprintf(stderr, "LIVE_AUDIO_DEFAULTS RC=%d\n", live_volume_apply(d)); }
    if (have_ir) d->input = live_input_acquire(d->alloc[NxClient_AllocResults__inputClient / 4]);
    fprintf(stderr, "LIVE_VOLUME_IR=%s\n", d->input ? "ready" : "unavailable");
    step = 5; d->stc = stc_create(NULL); if (!d->stc) goto fail;
    stc_get(d->stc, ss); ss[0] = 0; ss[1] = (U)(uintptr_t)pcr;
    step = 6; if (stc_set(d->stc, ss)) goto fail;
    step = 7; if (vdec_stc(d->video, d->stc)) goto fail;
    if (d->audio && adec_stc(d->audio, d->stc)) apid = NULL;
    vdec_defaults(vs); vs[0] = (U)(uintptr_t)vpid; vs[2] = av->vcodec;
    step = 8; if (vdec_start(d->video, vs)) goto fail;
    d->vstarted = 1;
    if (apid && d->audio) {
        adec_defaults(au); au[0] = (U)(uintptr_t)apid; au[1] = av->acodec;
        if (!adec_start(d->audio, au)) d->astarted = 1;
    }
    atomic_store(&live_decoding, 1);
    live_volume_publish(d);
    fprintf(stderr, "LIVE_DECODE_STARTED VIDEO=%u/%u AUDIO=%u/%u STARTED=%d PCR=%u\n",
            av->vpid, av->vcodec, av->apid, av->acodec, d->astarted, av->pcr);
    return 0;
fail:
    fprintf(stderr, "LIVE_DECODE_FAILED STEP=%d\n", step);
    live_stop(d);
    return -1;
}

/* Find the PID channel opened for `pid` among the session's channels. */
static void *live_channel(const struct profile *p, void *const *pid, unsigned want) {
    for (unsigned i = 0; i < p->count; i++) if (p->pids[i] == want) return pid[i];
    return NULL;
}

/* Called from the live session loop after each batch: bring the decoders in line with
 * live_want. Returns 0; decoder trouble never stops the buffer stream. */
static int live_apply(struct live_dec *d, const struct live_av *av, const struct profile *p, void *const *pid,
                      void **extra_pcr, void *parser, const void *pid_settings, int *failures) {
    int want = atomic_load(&live_want);
    int on = d->vstarted;
    if (want && !on && av->found && *failures < 3) {
        void *v = live_channel(p, pid, av->vpid), *a = av->apid ? live_channel(p, pid, av->apid) : NULL;
        void *pcr = live_channel(p, pid, av->pcr);
        if (!pcr && !*extra_pcr && av->pcr && av->pcr < 0x1fff) *extra_pcr = pid_open(parser, (unsigned short)av->pcr, pid_settings);
        if (!pcr) pcr = *extra_pcr;
        if (!v || !pcr) { (*failures)++; fprintf(stderr, "LIVE_NO_PID_CHANNEL VIDEO=%u PCR=%u\n", av->vpid, av->pcr); return 0; }
        if (live_start(d, av, v, a, pcr)) (*failures)++;
    } else if (!want && on) {
        live_stop(d);
    }
    if (d->vstarted) live_volume_poll(d);
    return 0;
}

static void live_decode_request(int fd, int want) {
    atomic_store(&live_want, want);
    for (int i = 0; i < 60 && !stopping && atomic_load(&live_decoding) != want; i++) pause_ms(50);
    char b[64];
    int n = snprintf(b, sizeof b, "{\"decoding\":%d}\n", atomic_load(&live_decoding));
    reply(fd, 200, "application/json", b, (size_t)n);
    close(fd);
}
