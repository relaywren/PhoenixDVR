/* Host tests for phoenix-player.c: stream probe, number/URL parsing, remote handling and
 * trick-speed ladder, with the vendor API replaced by fakes. No hardware.
 *   gcc -std=c11 -Wall -Wextra -Werror -UNDEBUG -o test-phoenix-player test_phoenix_player.c && ./test-phoenix-player */
#define PHOENIX_PLAYER_HOST_TEST 1
#define PHOENIX_HDMI_AUDIO_FILE "test-hdmi-audio.txt"
#define main player_main
#include "phoenix-player.c"
#undef main
#ifdef NDEBUG
#error Host tests require assertions
#endif
#include <assert.h>
#include <sys/wait.h>

static U fake_pos, fake_first, fake_last, fake_state = NEXUS_PlaybackState_ePlaying;
static int fake_rate = 1000, seeks, last_seek = -1, tricks, last_trick, plays, pauses, reject_trick;
static int fake_seek_async;
static int fake_audio_reject, fake_audio_sets, fake_audio_start_error, fake_clock_error;
static U fake_ir_code;
static int display_disconnects, video_releases, pump_stops;
static int surface_allocs, surface_acquires, window_releases, allocation_frees, reject_shared;
static U connected_surface;
static U fake_audio[WORDS(NEXUS_SimpleAudioDecoderSettings)];
static U fake_route[NxClient_AudioSettings_SIZE / 4];
static int route_get_error, route_reject, route_sets, route_gets;

int NxClient_GetAudioSettings(void *p) {
    route_gets++;
    if (route_get_error) return route_get_error;
    memcpy(p, fake_route, sizeof fake_route); return 0;
}
int NxClient_SetAudioSettings(const void *p) {
    const U *settings = p;
    route_sets++;
    if (route_reject) { route_reject--; fake_route[0]++; return 33554432; }
    assert(settings[0] == fake_route[0]);
    for (unsigned i = 0; i < sizeof fake_route / sizeof *fake_route; i++)
        if (i != NxClient_AudioSettings__hdmi__outputMode / 4) assert(settings[i] == fake_route[i]);
    memcpy(fake_route, p, sizeof fake_route); fake_route[0]++;
    return 0;
}

/* Fakes for every vendor function the player links against. */
void NxClient_GetDefaultJoinSettings(void *p) { memset(p, 0, NxClient_JoinSettings_SIZE); }
int NxClient_Join(const void *p) { (void)p; return 0; }
void NxClient_Uninit(void) {}
void NxClient_GetDefaultAllocSettings(void *p) { memset(p, 0, NxClient_AllocSettings_SIZE); }
int NxClient_Alloc(const void *a, void *r) {
    memset(r,0xff,NxClient_AllocResults_SIZE);
    if(AT32(a,NxClient_AllocSettings__surfaceClient)){AT32(r,RESULT_SURFACE_ID)=0;surface_allocs++;}
    if(AT32(a,NxClient_AllocSettings__simpleVideoDecoder))AT32(r,RESULT_VIDEO_ID)=0;
    if(AT32(a,NxClient_AllocSettings__simpleAudioDecoder))AT32(r,RESULT_AUDIO_ID)=0;
    if(AT32(a,NxClient_AllocSettings__inputClient))AT32(r,RESULT_INPUT_ID)=0;
    return 0;
}
void NxClient_Free(const void *p) { assert(AT32(p,RESULT_SURFACE_ID)!=9);allocation_frees++; }
void NxClient_GetDefaultConnectSettings(void *p) { memset(p, 0, NxClient_ConnectSettings_SIZE); }
int NxClient_Connect(const void *p, unsigned *id) {
    connected_surface=AT32(p,CONNECT_VIDEO_SURFACE);
    if(reject_shared && connected_surface==9)return 3;
    *id=1;return 0;
}
void NxClient_Disconnect(unsigned id) { (void)id; display_disconnects++; }
void *NEXUS_SurfaceClient_Acquire(unsigned id) { (void)id;surface_acquires++;return (void *)1; }
void NEXUS_SurfaceClient_Release(void *p) { (void)p; }
void *NEXUS_SurfaceClient_AcquireVideoWindow(void *p, unsigned i) { (void)p; (void)i; return (void *)1; }
void NEXUS_SurfaceClient_ReleaseVideoWindow(void *p) { (void)p;window_releases++; }
void *NEXUS_SimpleVideoDecoder_Acquire(unsigned id) { (void)id; return (void *)1; }
void NEXUS_SimpleVideoDecoder_Release(void *p) { (void)p; video_releases++; }
void NEXUS_SimpleVideoDecoder_GetDefaultStartSettings(void *p) { memset(p, 0, NEXUS_SimpleVideoDecoderStartSettings_SIZE); }
int NEXUS_SimpleVideoDecoder_Start(void *p, const void *s) { (void)p; (void)s; return 0; }
void NEXUS_SimpleVideoDecoder_Stop(void *p) { (void)p; }
int NEXUS_SimpleVideoDecoder_SetStcChannel(void *p, void *s) { (void)p; (void)s; return 0; }
static U fake_vsettings[WORDS(NEXUS_VideoDecoderSettings)];
static U fake_vpts, fake_start_pts, fake_vdecoded;
static int fake_vstarted = 1, start_pts_sets;
void NEXUS_SimpleVideoDecoder_GetSettings(void *p, void *s) { (void)p; memcpy(s, fake_vsettings, NEXUS_VideoDecoderSettings_SIZE); }
int NEXUS_SimpleVideoDecoder_SetSettings(void *p, const void *s) { (void)p; memcpy(fake_vsettings, s, NEXUS_VideoDecoderSettings_SIZE); return 0; }
int NEXUS_SimpleVideoDecoder_GetStatus(void *p, void *s)
{
    (void)p;
    memset(s, 0, NEXUS_VideoDecoderStatus_SIZE);
    AT8(s, NEXUS_VideoDecoderStatus__started) = (unsigned char)fake_vstarted;
    AT32(s, NEXUS_VideoDecoderStatus__pts) = fake_vpts;
    AT32(s, NEXUS_VideoDecoderStatus__numDecoded) = fake_vdecoded;
    return 0;
}
int NEXUS_SimpleVideoDecoder_SetStartPts(void *p, U pts) { (void)p; start_pts_sets++; fake_start_pts = pts; return 0; }
void *NEXUS_SimpleAudioDecoder_Acquire(unsigned id) { (void)id; return (void *)1; }
void NEXUS_SimpleAudioDecoder_Release(void *p) { (void)p; }
void NEXUS_SimpleAudioDecoder_GetDefaultStartSettings(void *p) { memset(p, 0, NEXUS_SimpleAudioDecoderStartSettings_SIZE); }
int NEXUS_SimpleAudioDecoder_Start(void *p, const void *s) { (void)p; (void)s; return fake_audio_start_error; }
void NEXUS_SimpleAudioDecoder_Stop(void *p) { (void)p; }
int NEXUS_SimpleAudioDecoder_SetStcChannel(void *p, void *s) { (void)p; (void)s; return 0; }
void NEXUS_SimpleAudioDecoder_GetSettings(void *p, void *s) { (void)p; memcpy(s, fake_audio, NEXUS_SimpleAudioDecoderSettings_SIZE); }
int NEXUS_SimpleAudioDecoder_SetSettings(void *p, const void *s) {
    (void)p; fake_audio_sets++;
    if (fake_audio_reject) { fake_audio_reject--; return 7; }
    memcpy(fake_audio, s, NEXUS_SimpleAudioDecoderSettings_SIZE); return 0;
}
void *NEXUS_SimpleStcChannel_Create(const void *p) { (void)p; return (void *)1; }
void NEXUS_SimpleStcChannel_Destroy(void *p) { (void)p; }
void NEXUS_SimpleStcChannel_GetSettings(void *p, void *s) { (void)p; memset(s, 0, NEXUS_SimpleStcChannelSettings_SIZE); }
int NEXUS_SimpleStcChannel_SetSettings(void *p, const void *s) { (void)p; (void)s; return 0; }
static unsigned last_stc_rate = 1;
int NEXUS_SimpleStcChannel_SetRate(void *p, unsigned a, unsigned b) {
    (void)p; (void)b;
    if (fake_clock_error) return fake_clock_error;
    last_stc_rate = a; return 0;
}
void *NEXUS_Playpump_Open(unsigned i, const void *s) { (void)i; (void)s; return (void *)1; }
void NEXUS_Playpump_Close(void *p) { (void)p; }
void NEXUS_Playpump_GetSettings(void *p, void *s) { (void)p; memset(s, 0, NEXUS_PlaypumpSettings_SIZE); }
int NEXUS_Playpump_SetSettings(void *p, const void *s) { (void)p; (void)s; return 0; }
void NEXUS_Playpump_GetDefaultOpenPidChannelSettings(void *s) { memset(s, 0, NEXUS_PlaypumpOpenPidChannelSettings_SIZE); }
void *NEXUS_Playpump_OpenPidChannel(void *p, unsigned pid, const void *s) { (void)p; (void)pid; (void)s; return (void *)1; }
int NEXUS_Playpump_ClosePidChannel(void *p, void *c) { (void)p; (void)c; return 0; }
int NEXUS_Playpump_Start(void *p) { (void)p; return 0; }
void NEXUS_Playpump_Stop(void *p) { (void)p; pump_stops++; }
int NEXUS_Playpump_GetBuffer(void *p, void **b, size_t *n) { (void)p; *b = NULL; *n = 0; return 0; }
int NEXUS_Playpump_WriteComplete(void *p, size_t a, size_t b) { (void)p; (void)a; (void)b; return 0; }
void *NEXUS_Playback_Create(void) { return (void *)1; }
void NEXUS_Playback_Destroy(void *p) { (void)p; }
void NEXUS_Playback_GetSettings(void *p, void *s) { (void)p; memset(s, 0, NEXUS_PlaybackSettings_SIZE); }
int NEXUS_Playback_SetSettings(void *p, const void *s) { (void)p; (void)s; return 0; }
void NEXUS_Playback_GetDefaultPidChannelSettings(void *s) { memset(s, 0, NEXUS_PlaybackPidChannelSettings_SIZE); }
void *NEXUS_Playback_OpenPidChannel(void *p, unsigned pid, const void *s) { (void)p; (void)pid; (void)s; return (void *)1; }
void NEXUS_Playback_CloseAllPidChannels(void *p) { (void)p; }
int NEXUS_Playback_Start(void *p, void *f, const void *s) { (void)p; (void)f; (void)s; return 0; }
void NEXUS_Playback_Stop(void *p) { (void)p; }
int NEXUS_Playback_GetStatus(void *p, void *s)
{
    (void)p;
    memset(s, 0, NEXUS_PlaybackStatus_SIZE);
    AT32(s, NEXUS_PlaybackStatus__position) = fake_pos;
    AT32(s, NEXUS_PlaybackStatus__state) = fake_state;
    AT32(s, NEXUS_PlaybackStatus__trickModeSettings__rate) = (U)fake_rate;
    AT32(s, NEXUS_PlaybackStatus__first) = fake_first;
    AT32(s, NEXUS_PlaybackStatus__last) = fake_last;
    return 0;
}
int NEXUS_Playback_Play(void *p) { (void)p; plays++; fake_rate = 1000; fake_state = NEXUS_PlaybackState_ePlaying; return 0; }
int NEXUS_Playback_Pause(void *p) { (void)p; pauses++; fake_rate = 0; fake_state = NEXUS_PlaybackState_ePaused; return 0; }
int NEXUS_Playback_Seek(void *p, U pos) { (void)p; seeks++; last_seek = (int)pos; if (!fake_seek_async) fake_pos = pos; return 0; }
void NEXUS_Playback_GetDefaultTrickModeSettings(void *s) { memset(s, 0, NEXUS_PlaybackTrickModeSettings_SIZE); }
int NEXUS_Playback_TrickMode(void *p, const void *s)
{
    (void)p;
    int rate = (int)AT32(s, NEXUS_PlaybackTrickModeSettings__rate);
    if (reject_trick && (rate > 20000 || rate < -20000)) return 1;
    tricks++; last_trick = rate; fake_rate = rate; fake_state = NEXUS_PlaybackState_eTrickMode;
    return 0;
}
void *NEXUS_FilePlay_OpenPosix(const char *a, const char *b) { (void)a; (void)b; return (void *)1; }
void NEXUS_FilePlay_Close(void *p) { (void)p; }
void *NEXUS_InputClient_Acquire(unsigned id) { (void)id; return NULL; }
void NEXUS_InputClient_Release(void *p) { (void)p; }
int NEXUS_InputClient_GetCodes(void *p, void *c, unsigned n, unsigned *got) {
    (void)p;(void)n;*got=0;
    if (fake_ir_code) {
        memset(c,0,NEXUS_InputRouterCode_SIZE);
        AT32(c,NEXUS_InputRouterCode__deviceType)=NEXUS_InputRouterDevice_eIrInput;
        AT32(c,NEXUS_InputRouterCode__data__irInput__mode)=16;
        AT32(c,NEXUS_InputRouterCode__data__irInput__code)=fake_ir_code;
        fake_ir_code=0;*got=1;
    }
    return 0;
}

static void put_section(unsigned char *q, unsigned pid, const unsigned char *sec, size_t n)
{
    memset(q, 0xff, 188);
    q[0] = 0x47; q[1] = (unsigned char)(0x40 | (pid >> 8)); q[2] = (unsigned char)pid; q[3] = 0x10; q[4] = 0;
    memcpy(q + 5, sec, n);
    q[6] = (unsigned char)((q[6] & 0xf0) | ((n - 3) >> 8)); q[7] = (unsigned char)(n - 3);
}

/* A real loopback response exercises refusal without mocking the seek service. */
static pid_t seek_reply(const char *response, const unsigned char *data, size_t size)
{
    int listener = socket(AF_INET, SOCK_STREAM, 0); assert(listener >= 0);
    struct sockaddr_in address = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    assert(!bind(listener, (struct sockaddr *)&address, sizeof address));
    assert(!listen(listener, 1));
    socklen_t length = sizeof address;
    assert(!getsockname(listener, (struct sockaddr *)&address, &length));
    static char url[128];
    snprintf(url, sizeof url, "http://127.0.0.1:%u/test.ts", ntohs(address.sin_port));
    http_url = url;
    pid_t pid = fork(); assert(pid >= 0);
    if (!pid) {
        int fd = accept(listener, NULL, NULL);
        if (fd < 0) _exit(1);
        char request[1024];
        if (recv(fd, request, sizeof request, 0) <= 0) _exit(2);
        if (send(fd, response, strlen(response), MSG_NOSIGNAL) != (ssize_t)strlen(response)) _exit(3);
        if (size && send(fd, data, size, MSG_NOSIGNAL) != (ssize_t)size) _exit(4);
        close(fd); close(listener); _exit(0);
    }
    close(listener);
    return pid;
}

static void reply_finished(pid_t pid)
{
    int status;
    assert(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0);
}

static void write_stream_meta(const char *path, U first, U last, U edge, U tick_now)
{
    FILE *f = fopen(path,"w"); assert(f);
    fprintf(f,"PHOENIX_STREAM_V3 %s %u %u %u %u %u\n",http_session,http_generation,first,last,edge,tick_now);
    fclose(f);
    http_meta_at = 0;
}

int main(void)
{
    unlink(PHOENIX_HDMI_AUDIO_FILE);
    assert(phoenix_audio_preference() == NxClient_AudioOutputMode_ePcm);
    FILE *mode_file = fopen(PHOENIX_HDMI_AUDIO_FILE, "w"); assert(mode_file);
    fputs("dolby\n", mode_file); fclose(mode_file);
    assert(phoenix_audio_preference() == NxClient_AudioOutputMode_eAuto);
    unlink(PHOENIX_HDMI_AUDIO_FILE);
    assert(volumes[0] == 0 && volumes[1] == 20972 && volumes[10] == 2097152);
    assert(volumes[15] == 4718592 && volumes[20] == 0x800000);
    for (unsigned i = 0; i < sizeof fake_route / sizeof *fake_route; i++) fake_route[i] = i + 1;
    fake_route[NxClient_AudioSettings__hdmi__outputMode / 4] = NxClient_AudioOutputMode_eAuto;
    route_reject = 1;
    assert(!phoenix_audio_route(NxClient_GetAudioSettings, NxClient_SetAudioSettings, NxClient_AudioOutputMode_ePcm));
    assert(route_sets == 2 && fake_route[NxClient_AudioSettings__hdmi__outputMode / 4] == NxClient_AudioOutputMode_ePcm);
    assert(!phoenix_audio_route(NxClient_GetAudioSettings, NxClient_SetAudioSettings, NxClient_AudioOutputMode_ePcm) && route_sets == 2);
    route_get_error = 7;
    assert(phoenix_audio_route(NxClient_GetAudioSettings, NxClient_SetAudioSettings, NxClient_AudioOutputMode_ePcm) == 7 && route_sets == 2);
    route_get_error = 0;
    assert(phoenix_audio_route(NULL, NxClient_SetAudioSettings, NxClient_AudioOutputMode_ePcm) == -1);
    fake_route[NxClient_AudioSettings__hdmi__outputMode / 4] = NxClient_AudioOutputMode_eAuto;
    route_reject = 3;
    assert(phoenix_audio_route(NxClient_GetAudioSettings, NxClient_SetAudioSettings, NxClient_AudioOutputMode_ePcm) == 33554432);
    assert(route_sets == 5);
    fake_route[NxClient_AudioSettings__hdmi__outputMode / 4] = NxClient_AudioOutputMode_ePcm;
    assert(!phoenix_audio_route(NxClient_GetAudioSettings, NxClient_SetAudioSettings, NxClient_AudioOutputMode_eAuto));
    assert(fake_route[NxClient_AudioSettings__hdmi__outputMode / 4] == NxClient_AudioOutputMode_eAuto);
    puts("PASS HDMI PCM routing: preserves gain/other outputs, retries sequence races, bounds errors");
    /* Probe: PAT -> PMT 0x100: H.264 0x101, MPEG 0x102, AC-3 audio description 0x103. */
    static unsigned char ts[188 * 4];
    static const unsigned char pat[] = { 0x00, 0xb0, 13, 0, 1, 0xc1, 0, 0, 0x12, 0x34, 0xe1, 0x00, 0, 0, 0, 0 };
    static const unsigned char pmt[] = { 0x02, 0xb0, 0, 0x12, 0x34, 0xc1, 0, 0, 0xe1, 0x01, 0xf0, 0x00,
        0x1b, 0xe1, 0x01, 0xf0, 0x00,
        0x03, 0xe1, 0x02, 0xf0, 0x00,
        0x06, 0xe1, 0x03, 0xf0, 0x09, 0x6a, 0x01, 0x00, 0x0a, 0x04, 'e', 'n', 'g', 0x03,
        0, 0, 0, 0 };
    memset(ts, 0xff, sizeof ts);
    put_section(ts, 0, pat, sizeof pat);
    put_section(ts + 188, 0x100, pmt, sizeof pmt);
    struct media m;
    memset(&m, 0, sizeof m);
    assert(probe_buffer(ts, sizeof ts, &m) == 1);
    assert(m.vpid == 0x101 && m.vcodec == NEXUS_VideoCodec_eH264 && m.pcr == 0x101);
    assert(m.apid == 0x102 && m.acodec == NEXUS_AudioCodec_eMpeg);   /* main track beats described AC-3 */
    memset(&m, 0, sizeof m);
    assert(probe_buffer(ts + 188, 188, &m) == 0);   /* no PAT: nothing chosen */
    puts("PASS probe: PAT/PMT, main audio over audio description");

    const char *end;
    assert(parse_uint("0x1fF", &end) == 0x1ff && *end == 0);
    assert(parse_uint("1234 1", &end) == 1234 && *end == ' ');
    assert(audio_codec("ac3plus") == NEXUS_AudioCodec_eAc3Plus && audio_codec("aacplus") == NEXUS_AudioCodec_eAacPlusLoas);
    unsigned char body[64];
    size_t got;
    assert(http_open("http://10.0.0.1:9992/x.ts", body, sizeof body, &got) == -1);   /* loopback only */
    assert(http_open("http://127.0.0.1:99999/x.ts", body, sizeof body, &got) == -1);
    assert(http_open("http://127.0.0.1:9992/a b", body, sizeof body, &got) == -1);
    puts("PASS parsing: numbers, audio names, loopback-only URLs");

    playback = (void *)1; playback_started = 1;
    handle_key(K_FF); assert(last_trick == 2000);
    handle_key(K_FF); assert(last_trick == 5000);
    handle_key(K_RW); assert(last_trick == -2000);   /* direction change restarts at x2 */
    for (int i = 0; i < 8; i++) handle_key(K_RW);
    assert(last_trick == -80000 && level == -STEPS);
    handle_key(K_PLAY); assert(fake_rate == 1000 && level == 0);   /* Play after RW plays, not pause */
    handle_key(K_PLAY); assert(fake_state == NEXUS_PlaybackState_ePaused);   /* then toggles */
    handle_key(K_PLAY); assert(fake_rate == 1000 && fake_state == NEXUS_PlaybackState_ePlaying);
    handle_key(K_FF); handle_key(K_OK); assert(fake_rate == 1000 && level == 0);   /* OK after FF too */
    reject_trick = 1;
    for (int i = 0; i < 5; i++) handle_key(K_FF);
    assert(last_trick == 20000 && level == 4);   /* x50 rejected: stays at x20 */
    reject_trick = 0;
    puts("PASS trick ladder x2..x80, direction change, rejected speed kept");

    fake_pos = 100000;
    handle_key(K_RIGHT); assert(last_seek == 130000 && fake_rate == 1000);   /* skip ends FF */
    handle_key(K_LEFT); assert(last_seek == 100000);
    fake_pos = 10000; handle_key(K_LEFT); assert(last_seek == 0);
    puts("PASS Left/Right skip 30 s while playing, clamped at 0, back to normal speed");

    fake_pos = 600000; handle_key(K_DOWN); assert(fake_state == NEXUS_PlaybackState_ePaused);
    int before = seeks;
    handle_key(K_RIGHT); handle_key(K_RIGHT);
    assert(scrub_active && scrub_target == 660000 && seeks == before);   /* paused: target only */
    handle_key(K_BACK); assert(!scrub_active && !stopping);               /* Back drops the target */
    handle_key(K_LEFT); handle_key(K_OK);
    assert(last_seek == 570000 && fake_state == NEXUS_PlaybackState_ePlaying);
    handle_key(K_BACK); assert(stopping);
    puts("PASS paused scrub: move, cancel with Back, commit with OK; Back stops");

    stopping = 0;
    /* The same web command file drives completed/growing local recordings. */
    remote_keys_file = "test-recording-remote.keys"; remote_keys_offset = 0;
    play_normal(); fake_pos = 600000;
    FILE *recording_remote = fopen(remote_keys_file,"w"); assert(recording_remote);
    fputs("PLAY_PAUSE\n",recording_remote); fclose(recording_remote);
    poll_remote_keys(); assert(fake_state == NEXUS_PlaybackState_ePaused);
    recording_remote = fopen(remote_keys_file,"a"); assert(recording_remote);
    fputs("PLAY_PAUSE\nREWIND\nREWIND\n",recording_remote); fclose(recording_remote);
    poll_remote_keys(); assert(fake_rate == -5000 && fake_state == NEXUS_PlaybackState_eTrickMode);
    recording_remote = fopen(remote_keys_file,"a"); assert(recording_remote);
    fputs("PLAY_PAUSE\nFAST_FORWARD\nFAST_FORWARD\n",recording_remote); fclose(recording_remote);
    poll_remote_keys(); assert(fake_rate == 5000);
    recording_remote = fopen(remote_keys_file,"a"); assert(recording_remote);
    fputs("PLAY_PAUSE\nSKIP_BACK\nSKIP_FORWARD\n",recording_remote); fclose(recording_remote);
    poll_remote_keys(); assert(fake_rate == 1000 && last_seek == 600000);
    recording_remote = fopen(remote_keys_file,"a"); assert(recording_remote);
    fputs("PLAY_PAUSE\nSKIP_BACK\n",recording_remote); fclose(recording_remote);
    poll_remote_keys(); assert(scrub_active && scrub_target == 570000);
    recording_remote = fopen(remote_keys_file,"a"); assert(recording_remote);
    fputs("PLAY_PAUSE\n",recording_remote); fclose(recording_remote);
    poll_remote_keys(); assert(!scrub_active && last_seek == 570000 && fake_state == NEXUS_PlaybackState_ePlaying);
    menu_mode = 1;
    recording_remote = fopen(remote_keys_file,"a"); assert(recording_remote);
    fputs("REWIND\n",recording_remote); fclose(recording_remote);
    poll_remote_keys(); assert(fake_rate == 1000);
    menu_mode = 0;
    recording_remote = fopen(remote_keys_file,"a"); assert(recording_remote);
    fputs("STOP\nPLAY_PAUSE\n",recording_remote); fclose(recording_remote);
    poll_remote_keys(); assert(stopping);
    unlink(remote_keys_file); remote_keys_file = NULL; remote_keys_offset = 0; stopping = 0;
    puts("PASS recording web commands: play/pause, FF/RW, skips, paused scrub, menu guard and Stop priority");
    /* Live buffer: targets stay 3 s inside the buffered range, so the seek is not refused. */
    timeshift = 1; fake_first = 20000; fake_last = 100000; fake_pos = 90000;
    handle_key(K_DOWN); handle_key(K_RIGHT); assert(scrub_target == 97000);
    handle_key(K_OK); assert(last_seek == 97000);
    fake_pos = 40000; handle_key(K_LEFT); assert(last_seek == 20000);
    timeshift = 0; fake_first = fake_last = 0;
    puts("PASS live buffer: scrub and skip clamped to the buffered range");

    /* Real seeks are asynchronous: repeated arrows use the desired position, not
     * the stale SDK position, and only one SDK seek may be outstanding. */
    timeshift = has_index = fake_seek_async = 1;
    buffer_meta = "/nonexistent-buffer-meta"; buffer_id = "seek-test";
    fake_first = 10000; fake_last = 200000; fake_pos = 150000;
    fake_rate = 1000; fake_state = NEXUS_PlaybackState_ePlaying;
    user_paused = seek_pending = seek_queued = level = 0; seek_rate = 1000;
    before = seeks;
    handle_key(K_LEFT); handle_key(K_LEFT); handle_key(K_LEFT);
    assert(seeks == before+1 && last_seek == 120000 && seek_next == 60000);
    service_seek(seek_since+500); assert(seeks == before+1);
    fake_pos = 120000;
    service_seek(seek_since+500); service_seek(seek_since+520);
    assert(seeks == before+2 && last_seek == 60000 && seek_pending && !seek_queued);
    fake_pos = 60000;
    service_seek(seek_since+500); service_seek(seek_since+520);
    assert(!seek_pending);
    pause_after_start = 1;
    handle_key(K_RW);
    assert(!pause_after_start && fake_rate == -2000);
    play_normal();
    handle_key(K_LEFT); handle_key(K_LEFT); handle_key(K_LEFT);
    assert(seek_next == 10000);   /* clamp to oldest indexed picture */
    before = seeks; handle_key(K_STOP);
    service_seek(seek_since+4000);
    assert(stopping && !seek_pending && !seek_queued && seeks == before);
    stopping = 0;

    fake_first = fake_last = 0; before = seeks;
    assert(seek_request(20000, "TEST") == -1 && seeks == before);
    fake_last = 2000;
    assert(seek_request(20000, "TEST") == -1 && seeks == before);
    fake_last = 100000; fake_pos = 50000;
    assert(!seek_request(999999, "TEST") && last_seek == 97000);
    seek_request(10000, "TEST");
    service_seek(seek_since+SEEK_TIMEOUT_MS);
    assert(!seek_pending && !seek_queued && seeks == before+1);

    /* Position alone can update before the decoder picture catches up. */
    fake_pos = 90000; fake_last = 200000;
    video = (void *)1; vstarted = 1; fake_vpts = 90000*45;
    assert(!seek_request(60000, "TEST"));
    fake_pos = 60000;
    service_seek(seek_since+200); service_seek(seek_since+220);
    assert(seek_pending);   /* stale picture cannot release queued work */
    handle_key(K_RW); assert(seek_rate == -2000 && fake_rate == 1000);
    fake_vpts = 60000*45;
    service_seek(seek_since+240); service_seek(seek_since+260);
    assert(!seek_pending && fake_rate == -2000);
    video = NULL; vstarted = 0; play_normal();

    fake_pos = 900000; fake_last = 1000000;
    handle_key(K_DOWN);
    for (int i = 0; i < 10; i++) handle_key(K_LEFT);
    assert(scrub_target == 600000);   /* fixed 30 s, never accelerated */
    scrub_cancel(); play_normal();
    timeshift = has_index = fake_seek_async = navigated = 0;
    buffer_meta = buffer_id = NULL; fake_first = fake_last = 0;
    puts("PASS live seek bounds, asynchronous coalescing, cancellation, timeout and fixed scrub steps");

    /* Metadata survives a sparse/reclaimed TS header and is session-bound. */
    char meta_path[] = "/tmp/phoenix-buffer-meta-XXXXXX";
    int meta_fd = mkstemp(meta_path); assert(meta_fd >= 0);
    FILE *meta_file = fdopen(meta_fd, "w"); assert(meta_file);
    fputs("PHOENIX_TIMESHIFT_V1 session-a 519 mpeg2 720 mpeg 519 244803000\n", meta_file);
    fclose(meta_file);
    timeshift = 1; buffer_meta = meta_path; buffer_id = "session-a"; buffer_first = 0;
    assert(load_buffer_metadata(&m));
    assert(m.vpid == 519 && m.vcodec == NEXUS_VideoCodec_eMpeg2 && m.pcr == 519);
    assert(m.apid == 720 && m.acodec == NEXUS_AudioCodec_eMpeg);
    fake_first = 0; fake_last = 259200000; fake_pos = 245000000;
    struct status retained;
    assert(!read_status(&retained) && retained.first == 244803000);
    assert(clamp_target(&retained, 1000) == 244803000);
    buffer_id = "session-b"; buffer_first = 0;
    assert(!load_buffer_metadata(&m) && buffer_first == 0);
    buffer_id = "session-a";
    meta_file = fopen(meta_path, "w"); assert(meta_file);
    fputs("PHOENIX_TIMESHIFT_V1 session-a 519 mpeg2 720 mpeg 519 245003000\n", meta_file);
    fclose(meta_file);
    assert(!read_status(&retained) && retained.first == 245003000);
    assert(clamp_target(&retained, 244803000) == 245003000);
    fake_pos = 244000000; fake_state = NEXUS_PlaybackState_ePaused; fake_rate = 0;
    enforce_buffer_window();
    assert(last_seek == 245003000 && fake_state == NEXUS_PlaybackState_ePaused);
    fake_pos = 244000000; fake_state = NEXUS_PlaybackState_ePlaying; fake_rate = -2000; level = -1;
    enforce_buffer_window();
    assert(last_seek == 245003000 && fake_rate == 1000 && level == 0);
    meta_file = fopen(meta_path, "w"); assert(meta_file);
    fputs("PHOENIX_TIMESHIFT_V1 session-a 519 unknown 720 mpeg 519 99999999999999999999\n", meta_file);
    fclose(meta_file);
    assert(!load_buffer_metadata(&m) && buffer_first == 245003000);
    unlink(meta_path); buffer_meta = buffer_id = NULL; buffer_first = 0;
    timeshift = 0; fake_first = fake_last = 0;
    puts("PASS session metadata: video/PCR, stale or malformed rejection, moving retained bounds");

    /* Compatibility with old captures: seek over an actual sparse hole. */
    char sparse_path[] = "/tmp/phoenix-buffer-sparse-XXXXXX";
    int sparse_fd = mkstemp(sparse_path); assert(sparse_fd >= 0);
    off64_t sparse_start = ((8 << 20) + 187) / 188 * 188;
    assert(lseek64(sparse_fd, sparse_start, SEEK_SET) == sparse_start);
    assert(write(sparse_fd, ts, sizeof ts) == sizeof ts);
    close(sparse_fd);
    memset(&m, 0, sizeof m); timeshift = 1; stopping = 0;
    assert(probe_file(sparse_path, &m) == 0);
    assert(m.vpid == 0x101 && m.pcr == 0x101);
    unlink(sparse_path); timeshift = 0;
    puts("PASS legacy sparse buffer: video probe skips reclaimed header");

    audio = (void *)1;
    vol_keys[0] = 0x11; vol_keys[1] = 0x12; vol_keys[2] = 0x13;
    vol_level = 20;
    handle_key(0x12); handle_key(0x12);
    int32_t *matrix = (int32_t *)((unsigned char *)fake_audio + ADEC_MATRIX);
    assert(vol_level == 18 && matrix[0] == volumes[18] && matrix[1] == 0 && matrix[9] == volumes[18]);
    handle_key(0x13); assert(vol_muted && AT8(fake_audio, ADEC_MUTED) == 1 && AT8(fake_audio, ADEC_PART + ADEC_MUTED) == 1);
    handle_key(0x11); assert(!vol_muted && vol_level == 19);
    puts("PASS volume keys: shared curve on all decoder outputs, mute toggle");
    int saved_volume = vol_level, saved_tick = vol_tick;
    audio_mode = NxClient_AudioOutputMode_eAuto;
    volume_change(-1);
    assert(vol_level == saved_volume && vol_tick == saved_tick);
    assert(!volume_apply() && fake_audio[ADEC_MATRIX / 4] == 0x800000 && !AT8(fake_audio, ADEC_MUTED));
    audio_mode = NxClient_AudioOutputMode_ePcm;
    puts("PASS passthrough: TV owns volume, PCM level retained, decoder unity/unmuted");

    /* End of a recording: looping over the last second still finishes after END_HOLD_MS. */
    struct status es = { .pos = 99000, .first = 0, .last = 100000 };
    user_paused = 0; end_since = 0;
    assert(!at_end(&es, 10000));
    es.pos = 99800; assert(!at_end(&es, 11000));
    es.pos = 99100; assert(!at_end(&es, 12500));
    es.pos = 99600; assert(at_end(&es, 13000));
    end_since = 0; es.pos = 50000; assert(!at_end(&es, 20000)); assert(!at_end(&es, 30000));   /* mid-way */
    es.pos = 99000; assert(!at_end(&es, 31000));
    es.last = 101000; assert(!at_end(&es, 33000));   /* still recording: the index end moves */
    es.last = 102000; es.pos = 100500; assert(!at_end(&es, 36500));
    user_paused = 1; end_since = 0; es.pos = 101500;
    assert(!at_end(&es, 40000)); assert(!at_end(&es, 50000));   /* the viewer paused near the end */
    user_paused = 0;
    puts("PASS end of recording: a replayed last second ends playback, growing or paused does not");
    /* Pause on live TV: the buffer starts on the picture that was frozen on screen. */
    video = (void *)1; vstarted = 1; audio = (void *)1; vol_muted = 0;
    assert(!hold_last_picture());
    assert(AT32(fake_vsettings, NEXUS_VideoDecoderSettings__channelChangeMode) == NEXUS_VideoDecoder_ChannelChangeMode_eHoldUntilFirstPicture);
    setenv("PLAYER_START_PTS", "4294000000", 1);
    assert(env_u32("PLAYER_START_PTS") == 4294000000u);
    setenv("PLAYER_START_PTS", "4294967296", 1); assert(env_u32("PLAYER_START_PTS") == 0);   /* over 32 bits */
    setenv("PLAYER_START_PTS", "12x", 1); assert(env_u32("PLAYER_START_PTS") == 0);
    unsetenv("PLAYER_START_PTS");
    start_pts = 4294966000u;   /* just before the 32-bit wrap */
    arm_start_pts("SEEK");
    assert(fake_start_pts == start_pts && start_muted && AT8(fake_audio, ADEC_MUTED) == 1);
    start_pts_position = 60000;
    retarget_start_pts(30000);
    assert(start_pts_position == 30000 && fake_start_pts == 4294966000u-30000*45);
    retarget_start_pts(60000);
    assert(fake_start_pts == 4294966000u);
    fake_vpts = 4294960000u;
    assert(!start_pts_settled(start_pts_since + 100));          /* earlier picture: keep waiting */
    fake_vpts = 500;                                            /* wrapped past the target */
    assert(start_pts_settled(start_pts_since + 200));
    assert(!start_muted && !AT8(fake_audio, ADEC_MUTED) && !start_pts_since);
    arm_start_pts("SEEK"); fake_vstarted = 0;
    assert(!start_pts_settled(start_pts_since + 1000));
    assert(start_pts_settled(start_pts_since + START_PTS_WAIT_MS));   /* gives up and unmutes */
    assert(!start_muted && !start_pts_since);
    start_pts = 0; before = start_pts_sets;
    arm_start_pts("SEEK"); assert(start_pts_sets == before && !start_pts_since);   /* nothing armed */
    fake_vstarted = 1; video = NULL; vstarted = 0; audio = NULL;
    puts("PASS start picture: hold mode, PTS parsing, muted until the picture is up, wrap, give-up");

    char *feature_args[] = { "phoenix-player", "--features" };
    assert(player_main(2, feature_args) == 0);   /* exits before SDK allocation */
    is_http = http_mapped = 1; stopping = http_reopen = http_paused = 0;
    video = (void *)1; vstarted = fake_vstarted = 1;
    http_origin_ms = 1000; http_origin_pts = 4294900000u;
    fake_vpts = http_origin_pts+45000u;
    assert(http_position() == 2000);   /* also works across the 32-bit PTS wrap */
    http_target = 5000; http_starting = 1;
    start_pts = http_origin_pts+180000u; arm_start_pts("STREAM_TEST");
    pause_after_start = 1; http_bytes = 1880;
    service_http_start(start_pts_since+100);
    assert(!http_paused && http_starting && http_position() == 5000);
    fake_vpts = start_pts;
    service_http_start(start_pts_since+200);
    assert(http_paused && !http_starting && !pause_after_start && last_stc_rate == 0);
    handle_key(K_PLAY); assert(!http_paused && last_stc_rate == 1);
    http_origin_ms = 60000; http_origin_pts = fake_vpts;
    handle_key(K_LEFT);
    assert(http_pending && !http_reopen && !stopping && http_requested == 30000);
    handle_key(K_LEFT); assert(http_requested == 0);   /* coalesce a burst */
    handle_key(K_STOP); assert(!http_pending && !http_reopen);
    stopping = 0; http_paused = 1;
    handle_key(K_RW);
    assert(!http_pending && !http_reopen && !stopping && !http_paused && http_scan_rate == -2000);
    handle_key(K_STOP);
    struct stream_plan plan;
    assert(parse_stream_plan("HTTP/1.0 200 OK\r\nX-Phoenix-Plan: 30000 29000 4294930000 7704 0 60000 60000\r\n\r\n", &plan));
    assert(!parse_stream_plan("HTTP/1.0 200 OK\r\nX-Phoenix-Plan: 30000 20000 1 450001 0 60000 60000\r\n\r\n", &plan));
    assert(!parse_stream_plan("HTTP/1.0 200 OK\r\nX-Phoenix-Plan: 30000 29000 1 45001 0 99999999999 60000\r\n\r\n", &plan));
    stopping = http_starting = 0; http_due = 0;
    unsigned char seek_head[1024]; size_t seek_n = 0;
    int old_stops = pump_stops, old_disconnects = display_disconnects, old_releases = video_releases;
    for (int status = 0; status < 2; status++) {
        pid_t server = seek_reply(status ? "HTTP/1.0 204 No Content\r\n\r\n" : "HTTP/1.0 409 Conflict\r\n\r\n", NULL, 0);
        http_pending = 1;
        assert(service_http_seek(seek_head, &seek_n) == 0);
        assert(!http_pending && !stopping && pump_stops == old_stops);
        reply_finished(server);
    }
    assert(probe_buffer(ts, sizeof ts, &av));
    pump = stc = video = audio = (void *)1; pump_started = vstarted = astarted = 1;
    http_fd = -1; http_paused = 1; http_pending = 1;
    pid_t server = seek_reply("HTTP/1.0 200 OK\r\nX-Phoenix-Plan: 30000 29000 1000000 1045000 0 60000 60000\r\n\r\n", ts, sizeof ts);
    assert(service_http_seek(seek_head, &seek_n) == 1);
    reply_finished(server);
    assert(http_starting && !http_paused && pause_after_start && http_target == 30000);
    handle_key(K_PLAY); assert(!pause_after_start && !http_paused);
    handle_key(K_PLAY); assert(pause_after_start && !http_paused);
    handle_key(K_UP); assert(!pause_after_start);
    handle_key(K_DOWN); assert(pause_after_start);
    assert(display_disconnects == old_disconnects && video_releases == old_releases);
    assert(pump_stops == old_stops+1 && seek_n == sizeof ts && !memcmp(seek_head, ts, sizeof ts));
    assert(AT32(fake_vsettings, NEXUS_VideoDecoderSettings__channelChangeMode) == NEXUS_VideoDecoder_ChannelChangeMode_eHoldUntilFirstPicture);
    fake_vpts = start_pts;
    service_http_start(start_pts_since+50);
    assert(http_wait_fresh && http_starting && !http_paused && start_muted);
    fake_vdecoded++;
    service_http_start(start_pts_since+100);
    assert(http_paused && !http_starting && last_stc_rate == 0);
    close(http_fd); http_fd = -1;
    pump = stc = NULL; pump_started = astarted = 0;
    http_pending = 1; handle_key(K_STOP);
    assert(!http_pending && stopping);
    stopping = 0; http_paused = 0; fake_vstarted = 0;
    audio = (void *)1;
    start_pts = 1000; arm_start_pts("STREAM_TIMEOUT_TEST");
    service_http_start(start_pts_since+START_PTS_WAIT_MS);
    assert(http_target_failed && stopping && !http_paused && start_muted);
    http_target_failed = start_pts_missed = 0; fake_vstarted = 1;
    start_pts = 0; fake_vpts = 0xffffffffu; arm_start_pts("STREAM_ZERO_TEST");
    service_http_start(start_pts_since+100); assert(start_pts_since);
    fake_vpts = 0;
    service_http_start(start_pts_since+200); assert(!start_pts_since && !start_muted);
    stopping = http_mapped = 0;
    handle_key(K_LEFT); assert(!http_reopen && !stopping);   /* default HTTP is unchanged */
    is_http = http_paused = http_starting = pause_after_start = 0;
    video = audio = NULL; vstarted = 0; start_pts = 0;
    puts("PASS opt-in mapped HTTP: feature, PTS gate, in-process seek, retained display, refused/no-op seek, burst and stop priority");

    {
    is_http=http_mapped=1;http_live=http_starting=http_buffering=http_paused=stopping=0;
    http_audio_failed=http_target_failed=http_wait_fresh=http_pending=0;
    video=audio=stc=(void *)1;vstarted=fake_vstarted=1;
    http_origin_ms=0;http_origin_pts=0;fake_vpts=20000*45;
    http_first=0;http_last=60000;http_scan_rate=1000;level=0;
    handle_key(K_FF);assert(http_scan_rate==2000 && http_scan_hold && start_muted && last_stc_rate==0);
    service_http_scan(http_scan_at-1);assert(!http_pending);   /* Loop time precedes the key's clock sample. */
    service_http_scan(http_scan_at+400);
    assert(http_pending && http_requested==20800);   /* continuous media-time speed */
    handle_key(K_FF);assert(http_scan_rate==5000 && !http_pending);
    service_http_scan(http_scan_at-1);assert(!http_pending);   /* Rate change must not jump to the live edge. */
    service_http_scan(http_scan_at+400);assert(http_requested==22000);
    handle_key(K_FF);assert(http_scan_rate==10000);
    handle_key(K_RW);assert(http_scan_rate==-2000);
    service_http_scan(http_scan_at-1);assert(!http_pending);   /* Rewind must not underflow to the oldest frame. */
    service_http_scan(http_scan_at+400);assert(http_requested==19200);
    http_pending=0;http_scan_at=http_scan_last=(long)0xfffffff0u;
    service_http_scan((long)0x180);assert(http_pending && http_requested==19200);   /* Real clock wrap still advances. */
    handle_key(K_PLAY);assert(http_scan_rate==1000 && !http_scan_hold && !start_muted && last_stc_rate==1 && !http_pending);
    handle_key(K_RW);handle_key(K_RW);assert(http_scan_rate==-5000);
    http_pending=0;http_starting=1;http_target=19000;start_pts=19000*45;fake_vpts=start_pts;
    arm_start_pts("SCAN_FRAME");service_http_start(start_pts_since+100);
    assert(!http_starting && http_scan_hold && start_muted && last_stc_rate==0);
    http_starting=1;http_scan_edge=1;http_target=60000;start_pts=60000*45;fake_vpts=start_pts;
    arm_start_pts("SCAN_LIVE_END");service_http_start(start_pts_since+100);
    assert(http_scan_rate==1000 && !http_paused && !start_muted && last_stc_rate==1);
    handle_key(K_RW);http_starting=1;http_scan_edge=-1;http_target=0;start_pts=0;fake_vpts=0;
    arm_start_pts("SCAN_OLDEST");service_http_start(start_pts_since+100);
    assert(http_scan_rate==1000 && http_paused && !http_scan_hold && last_stc_rate==0);
    handle_key(K_FF);http_pending=1;http_due=0;http_starting=0;input=(void *)1;fake_ir_code=K_PLAY;
    int before_stops=pump_stops;
    pid_t server=seek_reply("HTTP/1.0 200 OK\r\nX-Phoenix-Plan: 30000 29000 1000000 1045000 0 60000 60000\r\n\r\n",ts,sizeof ts);
    assert(service_http_seek(seek_head,&seek_n)==0);reply_finished(server);
    assert(http_scan_rate==1000 && !http_pending && pump_stops==before_stops);   /* Play supersedes in-flight preview */
    input=NULL;
    setenv("PLAYER_INITIAL_RATE","-5000",1);assert(initial_player_rate()==-5000);
    setenv("PLAYER_INITIAL_RATE","invalid",1);assert(initial_player_rate()==1000);unsetenv("PLAYER_INITIAL_RATE");
    handle_key(K_FF);handle_key(K_STOP);assert(stopping && !http_pending && !http_scan_hold && http_scan_rate==1000);
    stopping=http_paused=http_starting=0;start_muted=0;
    puts("PASS mapped scans: rate ladder, timed cadence, direction, held muted preview, Play, oldest/live edges and cancellation");
    }

    {
    is_http = http_mapped = http_live = 1;
    stopping = http_starting = http_buffering = http_paused = 0;
    http_target_failed = http_audio_failed = http_wait_fresh = 0;
    assert(!parse_stream_plan("HTTP/1.0 200 OK\r\nX-Phoenix-Plan: 30000 29000 1000000 1045000 0 60000 60000\r\n\r\n", &plan));
    assert(parse_stream_plan("HTTP/1.0 200 OK\r\nX-Phoenix-Plan: 30000 29000 1000000 1045000 0 60000 63000\r\n\r\n", &plan));
    char meta_path[] = "/tmp/player-stream-meta.XXXXXX";
    int meta_fd = mkstemp(meta_path); assert(meta_fd >= 0); close(meta_fd);
    http_meta_path = meta_path;
    http_session = "0123456789abcdef0123456789abcdef";
    http_generation = 2;
    video = audio = stc = (void *)1; vstarted = fake_vstarted = 1;
    http_origin_ms = 0; http_origin_pts = 0; fake_vpts = 10000*45;
    last_stc_rate = 1;
    write_stream_meta(meta_path,0,11000,14000,10000);
    service_http_buffer(10000);
    assert(!http_buffering && last_stc_rate == 1 && http_lag == 4000);
    write_stream_meta(meta_path,0,9000,12000,10100);
    service_http_buffer(10100);
    assert(http_buffering && !http_paused && last_stc_rate == 0);
    write_stream_meta(meta_path,0,9500,12500,10200);
    service_http_buffer(10200);
    assert(http_buffering && last_stc_rate == 0);   /* hysteresis: do not chatter */
    write_stream_meta(meta_path,0,10000,13000,10300);
    service_http_buffer(10300);
    assert(!http_buffering && last_stc_rate == 1 && http_lag == 3000);
    assert(http_at_live);
    write_stream_meta(meta_path,0,9000,12000,10400);
    service_http_buffer(10400);
    handle_key(K_PLAY); assert(http_paused && http_buffering && last_stc_rate == 0);
    write_stream_meta(meta_path,0,11000,14000,10500);
    service_http_buffer(10500);
    assert(http_paused && !http_buffering && last_stc_rate == 0);   /* preserve user pause */
    assert(!http_at_live);
    handle_key(K_PLAY); assert(!http_paused && last_stc_rate == 1);
    write_stream_meta(meta_path,0,9000,12000,10600);
    service_http_buffer(10600);
    handle_key(K_PLAY);handle_key(K_PLAY);
    assert(!http_paused && http_buffering && last_stc_rate == 0);   /* Play cannot bypass reserve */
    write_stream_meta(meta_path,0,11000,14000,10700);
    service_http_buffer(10700);assert(!http_buffering && last_stc_rate == 1);
    write_stream_meta(meta_path,0,11000,14000,10000);
    service_http_buffer(12000);assert(http_buffering && !http_meta_valid && last_stc_rate == 0);
    http_generation++;
    http_meta_at = 0;assert(!load_stream_bounds(10000));   /* changed writer identity */
    http_generation--;
    write_stream_meta(meta_path,0,11000,14000,0xfffffff0u);
    assert(load_stream_bounds(32));   /* monotonic tick wrap */
    write_stream_meta(meta_path,0,11000,14000,11049);
    assert(load_stream_bounds(11000));   /* writer sampled just after caller */
    write_stream_meta(meta_path,0,11000,14000,13000);
    assert(!load_stream_bounds(11000));
    http_buffering = 0;
    write_stream_meta(meta_path,0,8900,11900,20000);
    service_http_buffer(20000);assert(http_buffering);
    write_stream_meta(meta_path,0,8900,11900,30100);
    service_http_buffer(30100);assert(stopping && http_target_failed);   /* source never refills */
    stopping = http_target_failed = http_buffering = 0;
    fake_clock_error = 9;
    write_stream_meta(meta_path,0,8900,11900,40000);
    service_http_buffer(40000);assert(stopping && http_target_failed);
    fake_clock_error = 0;
    stopping = http_target_failed = http_buffering = http_live = 0;
    http_live=1;write_stream_meta(meta_path,11000,12000,15000,41000);
    service_http_buffer(41000);
    assert(http_pending && http_requested==11000 && http_buffering && last_stc_rate==0);
    handle_key(K_STOP);assert(!http_pending);
    stopping=http_target_failed=http_buffering=http_live=0;
    unlink(meta_path);
    http_meta_path = http_session = NULL;
    puts("PASS live reserve: header enforcement, current bounds, refill hysteresis, pause/Play safety, stale metadata, clock failure and stalled capture");

    int audio_before = fake_audio_sets;
    fake_audio_reject = 2;
    assert(!volume_apply() && fake_audio_sets == audio_before+3);   /* refresh/retry gain */
    fake_audio_start_error = 8; apid_ch = (void *)1; astarted = 0;
    assert(start_decoders() == 42 && !astarted);   /* never silently lose audio */
    fake_audio_start_error = 0;
    http_audio_failed = 0; start_muted = 0; start_pts = 2000; fake_vpts = 2000;
    arm_start_pts("AUDIO_FAIL_TEST");
    fake_audio_reject = 3;
    service_http_start(start_pts_since+100);
    assert(http_audio_failed && stopping && start_muted && audio_last_rc == 7);
    fake_audio_reject = http_audio_failed = http_target_failed = stopping = 0;
    /* Initial live playback and later pauses use the same decoder/display lease. */
    http_starting = http_buffering = http_paused = start_muted = vol_muted = 0;
    http_scan_rate = 1000;vol_keys[0]=vol_keys[1]=vol_keys[2]=0;
    int pause_disconnects=display_disconnects,pause_releases=video_releases;
    for (int cycle=0;cycle<3;cycle++) {
        handle_key(K_PLAY);assert(http_paused);
        handle_key(K_PLAY);assert(!http_paused);
    }
    assert(display_disconnects==pause_disconnects && video_releases==pause_releases);
    menu_focus_file="test-menu-focus.txt";
    FILE *menu=fopen(menu_focus_file,"w");assert(menu);fputs("1\n",menu);fclose(menu);
    poll_menu_focus(now_ms());
    http_pending=stopping=0;
    handle_key(K_PLAY);handle_key(K_RIGHT);handle_key(K_BACK);handle_key(K_STOP);
    assert(!http_paused && !http_pending && !stopping);
    menu=fopen(menu_focus_file,"w");assert(menu);fputs("2\n",menu);fclose(menu);
    poll_menu_focus(now_ms());
    assert(AT8(fake_audio,ADEC_MUTED) && !vol_muted);
    http_paused=1;
    menu=fopen(menu_focus_file,"w");assert(menu);fputs("0\n",menu);fclose(menu);
    poll_menu_focus(now_ms());handle_key(K_BACK);
    assert(!AT8(fake_audio,ADEC_MUTED) && http_paused && !stopping);
    assert(menu_blocks_keys(menu_seen_at+199) && !menu_blocks_keys(menu_seen_at+200));
    menu_seen_at=now_ms()-201;
    handle_key(K_PLAY);assert(!http_paused);
    vol_muted=1;
    menu=fopen(menu_focus_file,"w");assert(menu);fputs("1\nbad",menu);fclose(menu);
    poll_menu_focus(now_ms());assert(menu_mode==2 && menu_blocks_keys(now_ms()));
    unlink(menu_focus_file);poll_menu_focus(now_ms());
    assert(menu_mode==0 && vol_muted && AT8(fake_audio,ADEC_MUTED));
    assert(display_disconnects==pause_disconnects && video_releases==pause_releases);
    menu_focus_file=NULL;menu_mode=menu_seen=vol_muted=0;
    remote_keys_file="test-remote-keys.txt";remote_keys_offset=0;
    FILE *remote=fopen(remote_keys_file,"w");assert(remote);fputs("PAUSE\nPLAY\nPAU",remote);fclose(remote);
    poll_remote_keys();assert(!http_paused && remote_keys_offset==11);
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("SE\n",remote);fclose(remote);
    poll_remote_keys();assert(http_paused && remote_keys_offset==17);
    poll_remote_keys();assert(http_paused);   /* Consumed commands are not replayed. */
    menu_mode=1;
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("STOP\n",remote);fclose(remote);
    poll_remote_keys();assert(!stopping);   /* A late command cannot act on an open menu. */
    menu_mode=0;menu_seen=1;menu_seen_at=now_ms();
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("PLAY\nSTOP\nPLAY\n",remote);fclose(remote);
    poll_remote_keys();assert(!http_paused && stopping);   /* Ordered commands; Stop wins. */
    stopping=0;http_pending=0;http_scan_rate=1000;
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("REWIND\nREWIND\n",remote);fclose(remote);
    poll_remote_keys();assert(http_scan_rate==-5000);
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("PLAY_PAUSE\n",remote);fclose(remote);
    poll_remote_keys();assert(http_scan_rate==1000 && !http_paused);
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("FAST_FORWARD\n",remote);fclose(remote);
    poll_remote_keys();assert(http_scan_rate==2000);
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("PLAY_PAUSE\nSKIP_BACK\nSKIP_FORWARD\n",remote);fclose(remote);
    poll_remote_keys();assert(http_scan_rate==1000 && http_pending);
    http_pending=0;
    /* Logical volume works without physical IR mappings, including menu overlays. */
    memset(vol_keys,0,sizeof vol_keys);vol_level=10;vol_muted=0;menu_mode=2;
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("VOL_UP\nVOL_DOWN\nMUTE\n",remote);fclose(remote);
    poll_remote_keys();assert(vol_level==10 && vol_muted && AT8(fake_audio,ADEC_MUTED));
    int web_tick=vol_tick;
    audio_mode=NxClient_AudioOutputMode_eAuto;
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("VOL_DOWN\nMUTE\n",remote);fclose(remote);
    poll_remote_keys();assert(vol_level==10 && vol_muted && vol_tick==web_tick);
    audio_mode=NxClient_AudioOutputMode_ePcm;fake_audio_reject=3;
    remote=fopen(remote_keys_file,"a");assert(remote);fputs("VOL_UP\n",remote);fclose(remote);
    poll_remote_keys();assert(vol_level==10 && vol_muted && vol_tick==web_tick);
    menu_mode=vol_muted=0;
    puts("PASS web transport: scan speeds, combined play/pause, skips, logical menu volume, passthrough and failed gain rollback");
    assert(display_disconnects==pause_disconnects && video_releases==pause_releases);
    unlink(remote_keys_file);remote_keys_file=NULL;remote_keys_offset=0;menu_seen=stopping=0;
    puts("PASS single-player live pause, menu input focus, closing-key drain, opaque-menu audio and preserved user pause/mute");
    http_mapped = is_http = http_paused = http_buffering = http_starting = 0;
    video = audio = stc = apid_ch = NULL; vstarted = astarted = 0;
    puts("PASS mapped audio: gain retry, checked decoder start and failed unmute ends test with diagnostics");
    }
    /* The live tuner owns the shared window; playback binds to it without freeing it. */
    video=audio=input=surface=window=stc=pump=playback=file=vpid_ch=apid_ch=pcr_ch=NULL;
    allocated=connected=extra_display_allocated=vstarted=astarted=pump_started=playback_started=0;
    http_fd=-1;is_http=http_mapped=1;memset(&av,0,sizeof av);av.vpid=101;av.vcodec=5;
    setenv("PLAYER_SHARED_SURFACE_CLIENT","9",1);
    int old_allocs=surface_allocs,old_acquires=surface_acquires,old_windows=window_releases,old_frees=allocation_frees;
    assert(!decoders() && connected_surface==9 && !surface && !window);
    assert(surface_allocs==old_allocs && surface_acquires==old_acquires);
    cleanup();assert(window_releases==old_windows && allocation_frees==old_frees+1);
    video=audio=input=surface=window=stc=NULL;allocated=connected=0;
    reject_shared=1;
    assert(!decoders() && connected_surface==0 && extra_display_allocated);
    assert(surface_allocs==old_allocs+1 && surface_acquires==old_acquires+1);
    cleanup();assert(window_releases==old_windows+1 && allocation_frees==old_frees+3);
    unsetenv("PLAYER_SHARED_SURFACE_CLIENT");reject_shared=0;
    puts("PASS shared live window: no display allocation/acquire/release by borrower; owned-display fallback cleans up");
    puts("PHOENIX_PLAYER_HOST_TESTS_PASSED");
    return 0;
}
