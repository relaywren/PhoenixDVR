/* Native Debian tests: no vendor libraries, no hardware, no eMMC access.
 * Build: gcc -DMUXES_FILE='"test-muxes.txt"' ... test-manager.c (see test.sh). */
#define PHOENIX_MOCK_TEST 1
#define PHOENIX_HDMI_AUDIO_FILE "test-hdmi-audio.txt"
#define LIVE_VOLUME_FILE "test-volume.txt"
#define LIVE_VOLUME_KEYS "test-volume-keys.txt"
#define LIVE_VOLUME_STATUS "test-live-volume.txt"
#include "manager.c"
#ifdef NDEBUG
#error Mock tests require assertions; compile with -UNDEBUG
#endif
#include <assert.h>
#include <stdatomic.h>
#include <netinet/tcp.h>
static atomic_int opened,closed,fail_open,pid_opens,pid_budget,locked_value=1;
static unsigned char fake_data[188*6];
static int fake_tune(void *m){(void)m;return 0;}
static int fake_lock(void *m){(void)m;return atomic_load(&locked_value);}
static atomic_int strength_value=623;
static int fake_strength(void *m){(void)m;return atomic_load(&strength_value);}
static int fake_quality(void *m){(void)m;return 480;}
static int fake_connect(void *m,void *p){(void)m;(void)p;return 0;}
static void fake_defaults(void *m){memset(m,0,64);}
static void fake_settings(void *p,void *m){(void)p;fake_defaults(m);}
static int fake_set(void *p,const void *m){(void)p;(void)m;return 0;}
static void *fake_open(U index,const void *m){
    (void)index;(void)m;
    if(atomic_exchange(&fail_open,0))return NULL;
    atomic_fetch_add(&opened,1);return (void *)1;
}
/* pid_budget > 0 makes NEXUS refuse PID channels after that many opens in a session. */
static void *fake_pid(void *p,unsigned short pid,const void *m){
    (void)p;(void)pid;(void)m;
    int n=atomic_fetch_add(&pid_opens,1)+1,b=atomic_load(&pid_budget);
    return b && n>b ? NULL : (void *)2;
}
static int fake_add(void *p,void *pid,const void *m){(void)p;(void)pid;(void)m;return 0;}
static int fake_start(void *p){(void)p;return 0;}
static void fake_destroy(void *p){(void)p;}
static void fake_close(void *p){(void)p;atomic_fetch_add(&closed,1);}
static int fake_get(void *p,const void **data,U *bytes){
    /* Exercise sustained streaming, including on hosts with large socket buffers. */
    (void)p;static _Thread_local unsigned char burst[sizeof fake_data*64];
    for(unsigned i=0;i<64;i++)memcpy(burst+i*sizeof fake_data,fake_data,sizeof fake_data);
    *data=burst;*bytes=sizeof burst;return 0;
}
static int fake_complete(void *p,U bytes){(void)p;(void)bytes;return 0;}

static void put_section(unsigned char *q,unsigned pid,const unsigned char *sec,size_t n){
    memset(q,0xff,188);q[0]=0x47;q[1]=(unsigned char)(0x40|(pid>>8));q[2]=(unsigned char)pid;q[3]=0x10;q[4]=0;
    memcpy(q+5,sec,n);
    q[6]=(unsigned char)((q[6]&0xf0)|((n-3)>>8));q[7]=(unsigned char)(n-3);
    U crc=crc32_mpeg(q+5,n-4);
    for(int i=0;i<4;i++)q[5+n-4+i]=(unsigned char)(crc>>(24-i*8));
}
/* A multiplex with two programs: 0x1234 (PMT 0x100: video 0x101 = PCR, AC-3 0x102)
 * and 0x1235 (PMT 0x110: video 0x111, MPEG audio 0x112). */
static void build_mux(void){
    static const unsigned char pat[]={0x00,0xb0,17,0x00,0x07,0xc1,0,0, 0,0,0xe0,0x10, 0x12,0x34,0xe1,0x00, 0x12,0x35,0xe1,0x10, 0,0,0,0};
    static const unsigned char pmt1[]={0x02,0xb0,23,0x12,0x34,0xc1,0,0,0xe1,0x01,0xf0,0x00,
        0x1b,0xe1,0x01,0xf0,0x00, 0x06,0xe1,0x02,0xf0,0x03,0x6a,0x01,0x00, 0,0,0,0};
    static const unsigned char pmt2[]={0x02,0xb0,18,0x12,0x35,0xc1,0,0,0xe1,0x11,0xf0,0x00,
        0x02,0xe1,0x11,0xf0,0x00, 0x03,0xe1,0x12,0xf0,0x00, 0,0,0,0};
    put_section(fake_data,0,pat,sizeof pat);
    put_section(fake_data+188,0x100,pmt1,sizeof pmt1);
    put_section(fake_data+376,0x110,pmt2,sizeof pmt2);
    for(unsigned at=564;at<sizeof fake_data;at+=188){
        memset(fake_data+at,0xff,188);fake_data[at]=0x47;fake_data[at+1]=0x01;fake_data[at+2]=0x01;fake_data[at+3]=0x10;
    }
}
static int request_path(const char *path) {
    /* Match the real TCP transport: WSL1 Unix sockets ignore send-buffer limits. */
    int listener=socket(AF_INET,SOCK_STREAM,0);assert(listener>=0);
    struct sockaddr_in addr={0};addr.sin_family=AF_INET;addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    assert(!bind(listener,(struct sockaddr *)&addr,sizeof addr));assert(!listen(listener,1));
    socklen_t length=sizeof addr;
    assert(!getsockname(listener,(struct sockaddr *)&addr,&length));
    int pair[2];pair[0]=socket(AF_INET,SOCK_STREAM,0);assert(pair[0]>=0);
    assert(!connect(pair[0],(struct sockaddr *)&addr,sizeof addr));
    pair[1]=accept(listener,NULL,NULL);assert(pair[1]>=0);close(listener);
    int no_delay=1;
    assert(!setsockopt(pair[1],IPPROTO_TCP,TCP_NODELAY,&no_delay,sizeof no_delay));
    int capacity=65536;
    assert(!setsockopt(pair[1],SOL_SOCKET,SO_SNDBUF,&capacity,sizeof capacity));
    char r[200];int n=snprintf(r,sizeof r,"GET %s HTTP/1.1\r\nHost: localhost\r\n\r\n",path);
    assert(write(pair[0],r,(size_t)n)==n);handle_request(pair[1]);return pair[0];
}
static void expect_http(int fd,const char *status){
    char b[4096];size_t used=0;long deadline=tick()+10;b[0]=0;
    while(used<sizeof b-1 && tick()<deadline){
        struct pollfd q={fd,POLLIN,0};
        if(poll(&q,1,100)<=0)continue;
        ssize_t n=recv(fd,b+used,sizeof b-1-used,0);if(n<=0)break;
        used+=(size_t)n;b[used]=0;
        if(strstr(b,status))return;
    }
    fprintf(stderr,"expected %s got:\n%s\n",status,b);assert(0);
}
struct stream_client {int fd;pthread_t reader;};
static void *consume_stream(void *arg){
    struct stream_client *client=arg;char data[16384];
    while(1){
        ssize_t n=recv(client->fd,data,sizeof data,0);
        if(n>0 || (n<0 && errno==EINTR))continue;
        break;
    }
    return NULL;
}
static void stream_open(struct stream_client *client,const char *path){
    client->fd=request_path(path);expect_http(client->fd,"200 OK");
    assert(!pthread_create(&client->reader,NULL,consume_stream,client));
}
static void stream_close(struct stream_client *client){
    shutdown(client->fd,SHUT_RDWR);
    assert(!pthread_join(client->reader,NULL));close(client->fd);
}
static void wait_idle(void) {
    for(int attempts=0;attempts<1000;attempts++){
        int active=0;pthread_mutex_lock(&mu);
        for(int i=0;i<SLOTS;i++)active+=slots[i].state>=1&&slots[i].state<=3;
        pthread_mutex_unlock(&mu);if(!active)return;pause_ms(10);
    }
    assert(!"slots failed to release");
}
static void wait_streaming(int slot){
    for(int a=0;a<1000;a++){pthread_mutex_lock(&mu);int st=slots[slot].state;pthread_mutex_unlock(&mu);if(st==2)return;pause_ms(10);}
    assert(!"slot never streamed");
}
static unsigned slot_pids(int slot){pthread_mutex_lock(&mu);unsigned n=slots[slot].prof.count;pthread_mutex_unlock(&mu);return n;}

static int led_calls[8][2],led_count;
static int fake_gpio(int pin,int level){if(led_count<8){led_calls[led_count][0]=pin;led_calls[led_count][1]=level;}led_count++;return 0;}
static void test_leds(void){
    gpio_set=NULL;expect_http(request_path("/led/power/on"),"503");
    gpio_set=fake_gpio;led_count=0;
    expect_http(request_path("/led/power/standby"),"200");
    assert(led_count==2 && led_calls[0][0]==4001 && led_calls[0][1]==0 && led_calls[1][0]==4000 && led_calls[1][1]==1);
    led_count=0;expect_http(request_path("/led/power/on"),"200");
    assert(led_calls[0][0]==4000 && led_calls[0][1]==0 && led_calls[1][0]==4001 && led_calls[1][1]==1);
    led_count=0;expect_http(request_path("/led/internet/off"),"200");assert(led_count==2 && led_calls[1][1]==0);
    led_count=0;expect_http(request_path("/gpio/38/1"),"200");assert(led_count==1 && led_calls[0][0]==38);
    led_count=0;expect_http(request_path("/gpio/39/1"),"404");expect_http(request_path("/gpio/38/2"),"404");
    expect_http(request_path("/led/power/blink"),"404");assert(led_count==0);
    gpio_set=NULL;
    puts("PASS front-panel LED and GPIO endpoints");
}

static U volume_settings[NEXUS_SimpleAudioDecoderSettings_SIZE / 4 + 8];
static int volume_result;
static void fake_audio_get(void *audio, void *settings) {
    (void)audio; memcpy(settings, volume_settings, sizeof volume_settings);
}
static int fake_audio_set(void *audio, const void *settings) {
    (void)audio;
    if (!volume_result) memcpy(volume_settings, settings, sizeof volume_settings);
    return volume_result;
}
static int volume_ir_at, volume_ir_released;
static int fake_volume_codes(void *input, void *buffer, unsigned maximum, unsigned *count) {
    (void)input; assert(maximum == 1);
    U *code = buffer;
    *count = volume_ir_at < 5 ? 1 : 0;
    if (!*count) return 0;
    code[NEXUS_InputRouterCode__deviceType / 4] = volume_ir_at == 1 ? 1 : 0;
    code[NEXUS_InputRouterCode__data__irInput__code / 4] = volume_ir_at == 4 ? 0x1234 : 0xfc03fb04;
    code[NEXUS_InputRouterCode__data__irInput__mode / 4] = volume_ir_at == 2 ? 0 : 16;
    ((unsigned char *)code)[NEXUS_InputRouterCode__data__irInput__repeat] = volume_ir_at == 3;
    volume_ir_at++;
    return 0;
}
static void fake_volume_release(void *input) { assert(input == (void *)2); volume_ir_released++; }
static void test_live_volume(void) {
    unlink(PHOENIX_HDMI_AUDIO_FILE);
    unlink(LIVE_VOLUME_FILE); unlink(LIVE_VOLUME_KEYS); unlink(LIVE_VOLUME_STATUS);
    struct live_dec d = {0};
    d.audio_mode = NxClient_AudioOutputMode_ePcm;
    live_volume_load(&d);
    assert(d.volume == 20 && !d.muted && d.volume_keys[0] == 0xfd02fb04);
    d.audio = (void *)1; d.astarted = 1;
    adec_get = fake_audio_get; adec_set = fake_audio_set;
    live_volume_key(&d, 0xfc03fb04);
    assert(d.volume == 19 && !d.muted);
    for (int part = 0; part < 3; part++) {
        int32_t *matrix = (int32_t *)((unsigned char *)volume_settings + part * 0x1c8 + 0xb0);
        assert(matrix[0] == live_volumes[19] && matrix[1] == 0 && matrix[9] == live_volumes[19]);
    }
    live_volume_key(&d, 0xf609fb04);
    assert(d.muted && ((unsigned char *)volume_settings)[0x1b0] == 1);
    struct live_dec next = {0}; live_volume_load(&next);
    assert(next.volume == 19 && next.muted);  /* channel change / return from playback */
    unsigned before = live_volume_tick;
    volume_result = 7;
    live_volume_key(&d, 0xfd02fb04);
    assert(d.volume == 19 && d.muted && live_volume_tick == before);
    volume_result = 0;
    live_volume_key(&d, 0xfd02fb04);
    assert(d.volume == 20 && !d.muted);
    live_volume_key(&d, 0xfd02fb04); assert(d.volume == 20);
    d.volume = 0;
    live_volume_key(&d, 0xfc03fb04); assert(d.volume == 0);
    FILE *f = fopen(LIVE_VOLUME_STATUS, "r"); char line[160];
    assert(f && fgets(line, sizeof line, f)); fclose(f);
    assert(strstr(line, "VOL=0 MUTE=0 VTICK="));
    before = live_volume_tick;
    live_volume_key(&d, 0x1234); assert(live_volume_tick == before);
    d.volume = 20; d.input = (void *)2;
    live_input_codes = fake_volume_codes;
    live_volume_poll(&d);
    assert(d.volume == 19 && live_volume_tick == before + 1);  /* only one real NEC press */
    d.audio_mode = NxClient_AudioOutputMode_eAuto;
    before = live_volume_tick;
    live_volume_key(&d, 0xfd02fb04);
    assert(d.volume == 19 && live_volume_tick == before);
    assert(!live_volume_apply(&d) && volume_settings[0xb0 / 4] == 0x800000);
    d.audio_mode = NxClient_AudioOutputMode_ePcm;
    d.audio = NULL; d.astarted = 0;
    live_input_release = fake_volume_release;
    live_stop(&d);
    assert(volume_ir_released == 1 && !d.input && access(LIVE_VOLUME_STATUS, F_OK));
    live_input_codes = NULL; live_input_release = NULL;
    f = fopen(LIVE_VOLUME_KEYS, "w"); assert(f); fputs("\n", f); fclose(f);
    live_volume_load(&d); assert(!d.volume_keys[0] && !d.volume_keys[1] && !d.volume_keys[2]);
    f = fopen(LIVE_VOLUME_FILE, "w"); assert(f); fputs("99 1\n", f); fclose(f);
    live_volume_load(&d); assert(d.volume == 20 && !d.muted);
    f = fopen(LIVE_VOLUME_KEYS, "w"); assert(f); fputs("11,,33\n", f); fclose(f);
    live_volume_load(&d); assert(d.volume_keys[0] == 0x11 && !d.volume_keys[1] && d.volume_keys[2] == 0x33);
    f = fopen(LIVE_VOLUME_KEYS, "w"); assert(f); fputs("123456789,22,33\n", f); fclose(f);
    live_volume_load(&d); assert(!d.volume_keys[0] && !d.volume_keys[1] && !d.volume_keys[2]);
    unlink(LIVE_VOLUME_FILE); unlink(LIVE_VOLUME_KEYS); unlink(LIVE_VOLUME_STATUS);
    adec_get = NULL; adec_set = NULL;
    puts("PASS live volume: decoder matrices, mute, limits, handover, opt-out, failed saves");
}
static void *web_volume_worker(void *arg) {
    for (int i=0;i<200;i++) {
        int pending=atomic_load(&live_volume_command);
        if (pending>=1 && pending<=3) break;
        pause_ms(10);
    }
    assert(atomic_load(&live_volume_command)>=1 && atomic_load(&live_volume_command)<=3);
    live_volume_poll(arg);
    return NULL;
}
static void test_web_volume(void) {
    unlink(PHOENIX_HDMI_AUDIO_FILE);
    struct live_dec d={0};d.audio=(void *)1;d.astarted=1;d.volume=10;
    d.audio_mode=NxClient_AudioOutputMode_ePcm;
    adec_get=fake_audio_get;adec_set=fake_audio_set;volume_result=0;
    atomic_store(&live_decoding,1);atomic_store(&live_want,1);
    const char *paths[]={"/decode/volume/down","/decode/volume/mute","/decode/volume/up"};
    for (unsigned i=0;i<3;i++) {
        pthread_t worker_thread;assert(!pthread_create(&worker_thread,NULL,web_volume_worker,&d));
        int fd=request_path(paths[i]);expect_http(fd,"{\"ok\":true}");close(fd);
        assert(!pthread_join(worker_thread,NULL));
        assert(d.volume==(i==2?10:9) && d.muted==(i==1));
    }
    unsigned before=live_volume_tick;volume_result=7;
    pthread_t worker_thread;assert(!pthread_create(&worker_thread,NULL,web_volume_worker,&d));
    int fd=request_path("/decode/volume/up");expect_http(fd,"{\"ok\":false}");close(fd);
    assert(!pthread_join(worker_thread,NULL));
    assert(d.volume==10 && !d.muted && live_volume_tick==before);
    volume_result=0;atomic_store(&live_decoding,0);
    fd=request_path("/decode/volume/mute");expect_http(fd,"{\"ok\":false}");close(fd);
    assert(!atomic_load(&live_volume_command));
    atomic_store(&live_decoding,1);atomic_store(&live_volume_command,-1);
    fd=request_path("/decode/volume/up");expect_http(fd,"{\"ok\":false}");close(fd);
    assert(atomic_load(&live_volume_command)==-1); /* A slow prior call is never overwritten. */
    atomic_store(&live_volume_command,0);
    fd=request_path("/decode/volume/up");expect_http(fd,"{\"ok\":false}");close(fd);
    assert(!atomic_load(&live_volume_command)); /* Timed-out unclaimed work is cancelled. */
    atomic_store(&live_decoding,0);
    fd=request_path("/decode/volume/invalid");expect_http(fd,"404");close(fd);
    adec_get=NULL;adec_set=NULL;
    unlink(LIVE_VOLUME_FILE);unlink(LIVE_VOLUME_STATUS);
    puts("PASS web live volume HTTP: worker-only SDK updates, logical keys, ordered mute/unmute, failure acknowledgement and stopped-session rejection");
}
static U video_settings[NEXUS_VideoDecoderSettings_SIZE / 4 + 8];
static int video_set_result, video_sets;
static U video_status_pts = 0x123456, video_status_type = NEXUS_PtsType_eCoded;
static void fake_video_get(void *video, void *settings) {
    (void)video; memcpy(settings, video_settings, sizeof video_settings);
}
static int fake_video_set(void *video, const void *settings) {
    (void)video; video_sets++;
    if (!video_set_result) memcpy(video_settings, settings, sizeof video_settings);
    return video_set_result;
}
static int fake_video_status(void *video, void *status) {
    U *st = status;
    (void)video;
    memset(st, 0, NEXUS_VideoDecoderStatus_SIZE);
    ((unsigned char *)st)[NEXUS_VideoDecoderStatus__started] = 1;
    st[NEXUS_VideoDecoderStatus__pts / 4] = video_status_pts;
    st[NEXUS_VideoDecoderStatus__ptsType / 4] = video_status_type;
    return 0;
}
static void test_live_freeze(void) {
    unlink(PHOENIX_HDMI_AUDIO_FILE);
    struct live_dec d = {0};
    d.audio_mode = NxClient_AudioOutputMode_ePcm; d.volume = 20;
    d.video = (void *)1; d.vstarted = 1; d.audio = (void *)1; d.astarted = 1;
    adec_get = fake_audio_get; adec_set = fake_audio_set; volume_result = 0;
    vdec_get_settings = fake_video_get; vdec_set_settings = fake_video_set; vdec_get_status = fake_video_status;
    /* Hold mode is set on its own and the picture is not frozen. */
    assert(!live_video_settings(&d, 0));
    assert(video_settings[NEXUS_VideoDecoderSettings__channelChangeMode / 4] == NEXUS_VideoDecoder_ChannelChangeMode_eHoldUntilFirstPicture);
    assert(!((unsigned char *)video_settings)[NEXUS_VideoDecoderSettings__freeze]);
    /* Pause at live: frozen picture, muted sound, the PTS on screen kept. */
    atomic_store(&live_freeze_want, 1);
    live_freeze(&d, 1);
    assert(d.frozen && atomic_load(&live_frozen) == 1 && atomic_load(&live_shown_pts) == 0x123456);
    assert(((unsigned char *)video_settings)[NEXUS_VideoDecoderSettings__freeze] == 1);
    for (int part = 0; part < 3; part++) assert(((unsigned char *)volume_settings)[part * 0x1c8 + 0x1b0] == 1);
    /* The picture moves on while frozen; the frozen PTS stays. */
    video_status_pts = 0x200000;
    live_freeze(&d, 0);
    assert(!d.frozen && !atomic_load(&live_frozen) && !((unsigned char *)video_settings)[NEXUS_VideoDecoderSettings__freeze]);
    assert(!((unsigned char *)volume_settings)[0x1b0] && atomic_load(&live_shown_pts) == 0x123456);
    /* A refused freeze withdraws the request so the menu falls back at once. */
    video_set_result = 5; atomic_store(&live_freeze_want, 1);
    live_freeze(&d, 1);
    assert(!d.frozen && !atomic_load(&live_freeze_want) && !atomic_load(&live_frozen));
    video_set_result = 0;
    /* A refused mute rolls back the picture and lets the frontend hand over instead. */
    volume_result = 5; atomic_store(&live_freeze_want, 1);
    live_freeze(&d, 1);
    assert(!d.frozen && !atomic_load(&live_freeze_want) && !atomic_load(&live_frozen));
    assert(!((unsigned char *)video_settings)[NEXUS_VideoDecoderSettings__freeze]);
    volume_result = 0;
    /* An interpolated PTS from an invalid one is not a picture position. */
    video_status_type = NEXUS_PtsType_eInterpolatedFromInvalidPTS;
    assert(live_picture_pts(&d) == 0);
    video_status_type = NEXUS_PtsType_eCoded;
    /* Without the optional calls nothing is frozen and nothing breaks. */
    vdec_set_settings = NULL; atomic_store(&live_freeze_want, 1);
    live_freeze(&d, 1); assert(!d.frozen && !atomic_load(&live_freeze_want));
    vdec_get_settings = NULL; vdec_get_status = NULL; adec_get = NULL; adec_set = NULL;
    unlink(LIVE_VOLUME_STATUS);
    puts("PASS live freeze: hold mode, frozen picture and muted sound, PTS kept, refusal falls back");
}
static int display_releases,live_frees;
static void fake_display_release(void *p){(void)p;display_releases++;}
static void fake_live_free(const void *p){(void)p;live_frees++;}
static void fake_live_disconnect(unsigned id){(void)id;}
static void test_live_window_hold(void) {
    struct live_dec d={0};d.allocated=d.display_allocated=d.connected=1;
    d.sc=(void *)1;d.window=(void *)2;d.display_alloc[0]=9;
    nx_free=fake_live_free;nx_disconnect=fake_live_disconnect;
    sc_release=sc_release_window=fake_display_release;
    live_stop_picture(&d,1);
    assert(!d.allocated && d.display_allocated && d.window==(void *)2);
    assert(live_frees==1 && !display_releases && atomic_load(&live_picture_held));
    assert(atomic_load(&live_surface_id)==9 && !atomic_load(&live_decoding));
    atomic_store(&live_want,0);atomic_store(&live_hold_want,0);
    struct live_av av={0};struct profile p={0};void *extra=NULL;int failures=0;
    live_apply(&d,&av,&p,NULL,&extra,NULL,NULL,&failures);
    assert(!d.display_allocated && !atomic_load(&live_picture_held));
    assert(live_frees==2 && display_releases==2);
    atomic_store(&live_want,1);
    puts("PASS live display hold: window lease survives decoder handoff; ordinary off releases it");
}
int main(void) {
    test_live_volume();
    test_web_volume();
    test_live_freeze();
    test_live_window_hold();
    /* PAT rewrite for one service keeps TSID and gets a valid CRC. */
    struct profile one={191625000,0x1234,0x100,0,{0}};
    unsigned char q[188];memset(q,0xff,sizeof q);
    q[0]=0x47;q[1]=0x40;q[2]=0;q[3]=0x10;q[4]=0;
    unsigned char original[8]={0,0xb0,13,0x12,0x34,0xc1,0,0};memcpy(q+5,original,8);
    unsigned cc=0;assert(filter_pat(q,&one,&cc)==1);
    assert(crc32_mpeg(q+5,16)==0 && q[8]==0x12 && q[9]==0x34);
    assert((((unsigned)q[13]<<8)|q[14])==one.sid);
    assert((((unsigned)(q[15]&31)<<8)|q[16])==one.pmt);
    q[1]=0;assert(filter_pat(q,&one,&cc)==0);
    puts("PASS PAT CRC, service, PMT, TSID and continuation filtering");
    test_leds();

    /* PSI discovery from packets, including a PMT section split over two packets. */
    build_mux();
    static struct psi_state st;memset(&st,0,sizeof st);
    for(int i=0;i<3;i++)psi_packet(&st,fake_data+188*i,0);
    assert(st.pat_done && st.programs==2 && psi_all_pmts(&st));
    assert(st.prog[0].sid==0x1234 && st.prog[0].pmt==0x100 && st.prog[0].pcr==0x101 && st.prog[0].count==2 && st.prog[0].es[1]==0x102);
    assert(st.prog[1].sid==0x1235 && st.prog[1].es[0]==0x111);
    memset(&st,0,sizeof st);psi_packet(&st,fake_data,0x1235);assert(st.programs==1 && st.prog[0].pmt==0x110);
    {
        unsigned char sec[300];memset(sec,0,sizeof sec);
        unsigned len=12+5*40+4;      /* 40 ES entries: spans two packets */
        sec[0]=2;sec[1]=0xb0|(unsigned char)((len-3)>>8);sec[2]=(unsigned char)(len-3);sec[3]=0x12;sec[4]=0x34;sec[5]=0xc1;
        sec[8]=0xe1;sec[9]=0x01;sec[10]=0xf0;
        for(unsigned e=0;e<40;e++){unsigned char *x=sec+12+5*e;x[0]=0x06;x[1]=0xe2;x[2]=(unsigned char)e;x[3]=0xf0;}
        U crc=crc32_mpeg(sec,len-4);for(int i=0;i<4;i++)sec[len-4+i]=(unsigned char)(crc>>(24-i*8));
        unsigned char a[188],b[188];memset(a,0xff,188);memset(b,0xff,188);
        a[0]=b[0]=0x47;a[1]=0x41;a[2]=b[2]=0x00;b[1]=0x01;a[3]=0x10;b[3]=0x11;a[4]=0;
        memcpy(a+5,sec,183);memcpy(b+4,sec+183,len-183);
        struct psi_section s;memset(&s,0,sizeof s);
        assert(psi_feed(&s,a)==0 && psi_feed(&s,b)==1 && s.want==len);
        struct psi_state oversized;memset(&oversized,0,sizeof oversized);
        psi_packet(&oversized,fake_data,0x1234);psi_packet(&oversized,a,0x1234);psi_packet(&oversized,b,0x1234);
        assert(oversized.error && !psi_all_pmts(&oversized));
        sec[20]^=1;memcpy(a+5,sec,183);memset(&s,0,sizeof s);psi_feed(&s,a);assert(psi_feed(&s,b)==0);
    }
    puts("PASS PAT/PMT discovery, single-service selection, split sections and CRC rejection");

    frontend_tune=fake_tune;frontend_lock=fake_lock;parser_connect=fake_connect;
    frontend_strength=fake_strength;frontend_quality=fake_quality;
    open_defaults=pid_defaults=add_defaults=fake_defaults;get_settings=fake_settings;set_settings=fake_set;
    pump_open=fake_open;pid_open=fake_pid;add_pid=fake_add;pump_start=fake_start;
    pump_stop=remove_all=pid_close=fake_destroy;pump_close=fake_close;get_data=fake_get;read_complete=fake_complete;
    U modules[4][64]={{0}};
    for(int i=0;i<4;i++){
        modules[i][0x2c/4]=1;slots[i].module=modules[i];slots[i].id=i;slots[i].fd=-1;slots[i].strength=slots[i].quality=-1;
        assert(pthread_create(&slots[i].thread,NULL,worker,&slots[i])==0);
    }
    struct stream_client clients[4];
    stream_open(&clients[0],"/stream/191625000/4660");
    wait_streaming(0);assert(slot_pids(0)==8);           /* 0,16,17,18,20 + PMT + video/PCR + audio */
    stream_open(&clients[1],"/mux/191625000/7");
    wait_streaming(1);assert(slot_pids(1)==11);          /* 0,16,17,18,20 + 2 PMTs + 4 ES */
    stream_open(&clients[2],"/mux/177500000");
    int busy=request_path("/mux/226500000");expect_http(busy,"503");close(busy);
    stream_open(&clients[3],"/live/191625000/4661");
    pthread_mutex_lock(&mu);assert(slots[3].live==1&&slots[3].fd>=0);pthread_mutex_unlock(&mu);
    wait_streaming(3);pthread_mutex_lock(&mu);assert(slots[3].prof.pmt==0x110);pthread_mutex_unlock(&mu);
    busy=request_path("/live/191625000/4661");expect_http(busy,"503");close(busy);
    busy=request_path("/decode/freeze");expect_http(busy,"\"frozen\":0");close(busy);  /* nothing decodes in mocks */
    assert(atomic_load(&live_freeze_want)==0);
    busy=request_path("/decode/thaw");expect_http(busy,"\"frozen\":0");close(busy);
    busy=request_path("/decode/off");expect_http(busy,"\"pts\":");close(busy);
    assert(atomic_load(&live_want)==0);
    busy=request_path("/status");expect_http(busy,"\"live\":1,\"frequency\":191625000");close(busy);
    busy=request_path("/decode/on");close(busy);
    busy=request_path("/status");expect_http(busy,"\"mode\":\"mux\"");close(busy);
    busy=request_path("/status");expect_http(busy,"\"live\":1,\"frequency\":191625000");close(busy);
    busy=request_path("/status");expect_http(busy,"\"strength\":62,\"quality\":48,\"strength_raw\":623,\"quality_raw\":480");close(busy);
    puts("PASS service and whole-multiplex streams, three Tvheadend tuners, reserved live tuner, status");
    for(int i=0;i<4;i++){stream_close(&clients[i]);}
    wait_idle();
    busy=request_path("/status");expect_http(busy,"\"strength\":null,\"quality\":null,\"strength_raw\":-1");close(busy);
    puts("PASS signal strength and quality while streaming, cleared when the tuner is released");
    assert(atomic_load(&opened)==4&&atomic_load(&closed)==4);

    struct stream_client background;
    stream_open(&background,"/buffer/191625000/4661");
    wait_streaming(3);
    pthread_mutex_lock(&mu);assert(slots[3].live==2);pthread_mutex_unlock(&mu);
    assert(atomic_load(&live_want)==0);
    busy=request_path("/decode/on");close(busy);
    assert(atomic_load(&live_want)==1);  /* Reattach to the retained buffer. */
    stream_close(&background);wait_idle();
    stream_open(&background,"/buffer/610166000/4660/8");
    wait_streaming(3);assert(atomic_load(&live_want)==0);
    stream_close(&background);wait_idle();
    puts("PASS background buffer on reserved tuner, decoding off, reattach and bandwidth");

    /* An abandoned reader must release capture rather than block a tuner forever. */
    int abandoned=request_path("/live/191625000/4661");expect_http(abandoned,"200 OK");
    wait_idle();close(abandoned);
    pthread_mutex_lock(&mu);assert(slots[3].state==0);pthread_mutex_unlock(&mu);
    stream_open(&background,"/live/191625000/4661");wait_streaming(3);
    stream_close(&background);wait_idle();
    puts("PASS slow reader releases the live tuner without quarantine; a new reader can retune");

    int fd=request_path("/lock/191625000/7");expect_http(fd,"\"locked\":1,\"strength\":62,\"quality\":48}");close(fd);wait_idle();
    atomic_store(&strength_value,4000);frontend_quality=NULL;   /* out-of-range reading and a missing vendor call */
    fd=request_path("/lock/191625000/7");expect_http(fd,"\"strength\":null,\"quality\":null}");close(fd);wait_idle();
    atomic_store(&strength_value,623);frontend_quality=fake_quality;
    atomic_store(&locked_value,0);
    fd=request_path("/lock/205500000");expect_http(fd,"\"locked\":0,\"strength\":null");close(fd);wait_idle();
    fd=request_path("/mux/205500000");expect_http(fd,"503");close(fd);wait_idle();
    pthread_mutex_lock(&mu);assert(slots[0].state==0);pthread_mutex_unlock(&mu);   /* no lock is not a fault */
    atomic_store(&locked_value,1);
    fd=request_path("/stream/191625000/999");expect_http(fd,"503");close(fd);wait_idle();
    pthread_mutex_lock(&mu);assert(slots[0].state==0);pthread_mutex_unlock(&mu);   /* unknown service: retryable */
    for(const char *bad[]={"/mux/12","/mux/191625500","/mux/191625000/9","/stream/191625000/0","/nope",NULL},**b=bad;*b;b++){
        fd=request_path(*b);expect_http(fd,"404");close(fd);
    }
    puts("PASS lock probe, no-lock and unknown-service without quarantine, input validation");

    atomic_store(&pid_opens,0);atomic_store(&pid_budget,8);
    fd=request_path("/mux/191625000");expect_http(fd,"503");wait_idle();
    pthread_mutex_lock(&mu);assert(slots[0].pid_limit==8 && slots[0].state==0);pthread_mutex_unlock(&mu);
    close(fd);wait_idle();
    atomic_store(&pid_opens,0);
    fd=request_path("/stream/191625000/4661");expect_http(fd,"200 OK");close(fd);wait_idle();   /* 8 PIDs including DVB time fit */
    atomic_store(&pid_opens,0);atomic_store(&pid_budget,5);
    fd=request_path("/stream/191625000/4660");expect_http(fd,"503");close(fd);wait_idle();
    pthread_mutex_lock(&mu);int quarantined=-1;for(int i=0;i<3;i++)if(slots[i].state==4)quarantined=i;pthread_mutex_unlock(&mu);
    assert(quarantined>=0);atomic_store(&pid_budget,0);
    puts("PASS PID-channel limit: incomplete multiplex rejected, a service that cannot fit is quarantined");

    fd=request_path("/live/610166000/4660/8");expect_http(fd,"200 OK");wait_streaming(3);
    assert(modules[3][0x40/4]==8);close(fd);wait_idle();
    FILE *m=fopen("test-muxes.txt","w");assert(m);
    fputs("# sweep 2026-11-15\n191625000 7 VHF 8 Nine\n177500000 7 ABC, \"quoted\"\n12 7 bad\n226500000 9 badbw\n529500000 8\n",m);fclose(m);
    fd=request_path("/muxes.m3u");expect_http(fd,"503");close(fd);
    { char snapshot[512];FILE *in=fopen("test-muxes.txt","r");assert(in);
      size_t bytes=fread(snapshot,1,sizeof snapshot,in);fclose(in);
      FILE *ready=fopen("test-muxes.txt.ready","w");assert(ready);
      fprintf(ready,"%08x\n",crc32_mpeg((unsigned char *)snapshot,bytes));fclose(ready); }
    fd=request_path("/muxes.m3u?v=3");
    char b[4096];struct pollfd pq={fd,POLLIN,0};assert(poll(&pq,1,5000)>0);
    ssize_t n=recv(fd,b,sizeof b-1,0);assert(n>0);b[n]=0;close(fd);
    assert(strstr(b,"#EXTINF:-1 tvg-id=\"mux-191625000\",VHF 8 Nine\nhttp://127.0.0.1:9990/mux/191625000/7\n"));
    assert(strstr(b,",ABC quoted\n") && strstr(b,",529.500 MHz\nhttp://127.0.0.1:9990/mux/529500000/8\n"));
    assert(!strstr(b,"/mux/12/") && !strstr(b,"226500000"));
    remove("test-muxes.txt");remove("test-muxes.txt.ready");
    fd=request_path("/muxes.m3u");expect_http(fd,"503");close(fd);
    fd=request_path("/playlist.m3u");expect_http(fd,"404");close(fd);
    puts("PASS playlist built from the sweep file, bad lines skipped, query ignored; missing list = 503; obsolete URL = 404");

    stopping=1;pthread_mutex_lock(&mu);pthread_cond_broadcast(&changed);pthread_mutex_unlock(&mu);
    for(int i=0;i<4;i++)pthread_join(slots[i].thread,NULL);
    {
        unsigned char k[188];memset(k,0xff,sizeof k);
        static const unsigned char pmt[]={0x47,0x41,0x07,0x10,0x00, 0x02,0xb0,0x24,0x00,0x01,0xc1,0x00,0x00,0xe3,0x41,0xf0,0x00,
            0x1b,0xe3,0x41,0xf0,0x00, 0x03,0xe3,0x42,0xf0,0x00, 0x06,0xe3,0x43,0xf0,0x03,0x6a,0x01,0x00,
            0x11,0xe3,0x44,0xf0,0x00, 0,0,0,0};
        memcpy(k,pmt,sizeof pmt);struct live_av got;memset(&got,0,sizeof got);
        live_parse_pmt(k,0x107,&got);
        assert(got.found&&got.vpid==0x341&&got.vcodec==5&&got.apid==0x343&&got.acodec==7&&got.pcr==0x341);
        puts("PASS live PMT parse prefers AC-3 over HE-AAC and MPEG audio");
    }
    puts("MANAGER_MOCK_TESTS_PASSED");return 0;
}
