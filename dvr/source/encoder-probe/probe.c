/* Read-only check of the chip's hardware video encoder, for browser playback.
 * It joins the display server as its own client, asks for the encoder capabilities,
 * asks the server for one encoder, acquires it, reads its status and gives it back.
 * Nothing is started, so no picture, tuner or recording is touched.
 * Layouts come from the vendor player's DWARF (see source/player/nexus-abi.h):
 * NxClient_AllocSettings.simpleEncoder is at 0x14 and NxClient_AllocResults is
 * 332 bytes with simpleEncoder[] at 0x104 (id first). Structures whose layout is
 * not known are passed as large zeroed buffers and printed as words.
 * --layout also measures the encoder setting structures: each is filled with a
 * marker byte, the server writes its defaults, and the last changed byte gives the
 * size (checked on NEXUS_SimpleVideoDecoderStartSettings, 80 bytes by DWARF). It then
 * asks the server to connect a spare video decoder to the encoder (the
 * NxClient_ConnectSettings layout is from DWARF) and disconnects again at once. */
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#include <dlfcn.h>
typedef uint32_t U;
#define AT32(b,o) (*(U *)((unsigned char *)(b)+(o)))
#define AT8(b,o) (*((unsigned char *)(b)+(o)))
#define SYM(var,name) (*(void **)(&(var))=dlsym(RTLD_DEFAULT,name))
static void words(const char *label,const U *w,unsigned count) {
    unsigned last=0;for(unsigned i=0;i<count;i++)if(w[i])last=i+1;
    printf("%s WORDS=%u",label,last);
    for(unsigned i=0;i<last&&i<600;i++)printf(" %x",w[i]);
    printf("\n");fflush(NULL);
}
static unsigned char box[2][16384];
/* Size of what the server wrote: compare two fills, report the last byte either run changed. */
static unsigned measure(const char *label,void (*get)(void *),void (*get_h)(void *,void *),void *h) {
    unsigned last=0;
    for(int r=0;r<2;r++){
        memset(box[r],r?0x5a:0xa5,sizeof box[r]);
        alarm(10);if(get)get(box[r]);else get_h(h,box[r]);alarm(0);
        for(unsigned i=0;i<sizeof box[r];i++)if(box[r][i]!=(r?0x5a:0xa5)&&i+1>last)last=i+1;
    }
    last=(last+3)&~3u;
    printf("ENCODER_LAYOUT %s SIZE=%u\n",label,last);
    words("ENCODER_LAYOUT WORDS",(const U *)box[1],last/4);
    return last;
}
static void layout(void) {
    void (*vd_start)(void *);void (*se_start)(void *);void (*ve_start)(void *);void (*ve_set)(void *);
    void (*se_get)(void *,void *);void *(*acquire)(unsigned);void (*release)(void *);
    void (*alloc_defaults)(void *);int (*alloc)(const void *,void *);void (*nx_free)(const void *);
    void (*connect_defaults)(void *);int (*connect)(const void *,unsigned *);void (*disconnect)(unsigned);
    SYM(vd_start,"NEXUS_SimpleVideoDecoder_GetDefaultStartSettings");
    SYM(se_start,"NEXUS_SimpleEncoder_GetDefaultStartSettings");
    SYM(ve_start,"NEXUS_VideoEncoder_GetDefaultStartSettings");
    SYM(ve_set,"NEXUS_VideoEncoder_GetDefaultSettings");
    SYM(se_get,"NEXUS_SimpleEncoder_GetSettings");SYM(acquire,"NEXUS_SimpleEncoder_Acquire");
    SYM(release,"NEXUS_SimpleEncoder_Release");SYM(alloc_defaults,"NxClient_GetDefaultAllocSettings");
    SYM(alloc,"NxClient_Alloc");SYM(nx_free,"NxClient_Free");
    SYM(connect_defaults,"NxClient_GetDefaultConnectSettings");SYM(connect,"NxClient_Connect");
    SYM(disconnect,"NxClient_Disconnect");
    if(vd_start)measure("SIMPLE_VIDEO_DECODER_START CHECK=80",vd_start,NULL,NULL);
    if(se_start)measure("SIMPLE_ENCODER_START",se_start,NULL,NULL);
    if(ve_start)measure("VIDEO_ENCODER_START",ve_start,NULL,NULL);
    if(ve_set)measure("VIDEO_ENCODER_SETTINGS",ve_set,NULL,NULL);
    if(!alloc_defaults||!alloc||!nx_free||!connect_defaults||!connect||!disconnect){
        printf("ENCODER_LAYOUT CONNECT_API_MISSING\n");return;}
    U as[64/4],ar[1024/4];memset(as,0,sizeof as);memset(ar,0,sizeof ar);
    alloc_defaults(as);as[0]=1;as[0x14/4]=1;
    alarm(10);int rc=alloc(as,ar);alarm(0);
    U vid=ar[0x40/4],eid=ar[0x104/4];
    printf("ENCODER_LAYOUT ALLOC_DECODER_AND_ENCODER RC=%d DECODER_ID=%u ENCODER_ID=%u\n",rc,vid,eid);
    if(rc||!vid||!eid){if(!rc)nx_free(ar);return;}
    if(acquire&&se_get){void *h=acquire(eid);
        if(h){measure("SIMPLE_ENCODER_SETTINGS",NULL,se_get,h);if(release)release(h);}}
    static U cs[4096/4];memset(cs,0,sizeof cs);connect_defaults(cs);
    AT32(cs,0x0)=vid;AT32(cs,0x4)=0;AT32(cs,0x8)=0;AT8(cs,0x4d)=1;
    AT32(cs,0x610)=eid;AT8(cs,0x614)=0;
    unsigned cid=0;alarm(10);rc=connect(cs,&cid);alarm(0);
    printf("ENCODER_LAYOUT CONNECT_DECODER_TO_ENCODER RC=%d\n",rc);fflush(NULL);
    if(!rc){alarm(10);disconnect(cid);alarm(0);}
    nx_free(ar);
}

/* --encode IN OUT SECONDS: plays IN (a transport stream) on a spare decoder connected to
 * a hardware encoder and writes the encoder's H.264 transport stream to OUT (video only),
 * then the same with the sound as well to OUT with "-av" before ".ts".
 * NEXUS_SimpleEncoderStartSettings (240 bytes) handle fields, from the vendor nexus.ko
 * server's handle table _objects_NEXUS_SimpleEncoder_Start (artifacts/vendor): input.video
 * at word 1, input.audio 2, transcode.display 3, recpump 7, then
 * NEXUS_VideoEncoderStartSettings at word 8 (its input display 8, window 9, stcChannel
 * 26; codec word 12, 5 = H.264), video keyslot 42, audio keyslot 47, transport at word 48
 * (TS, PCR 0x15, PMT 0x55, as the box's defaults show), passthrough 52-59. */
#include "nexus-abi.h"
struct av { unsigned vpid,vcodec,apid,acodec; };
static int find_av(const char *path,struct av *m) {
    FILE *f=fopen(path,"rb");if(!f)return 1;
    unsigned char q[188];unsigned pmt=0;memset(m,0,sizeof *m);
    for(int n=0;n<200000&&!m->vpid&&fread(q,188,1,f)==1;n++){
        if(q[0]!=0x47||!(q[1]&0x40))continue;
        unsigned p=((q[1]&0x1f)<<8)|q[2],o=4;
        if(q[3]&0x20)o+=1+q[4];
        if(o>=188)continue;
        o+=1+q[o];                                  /* pointer field */
        if(o+12>188)continue;
        unsigned len=((q[o+1]&0xf)<<8)|q[o+2],end=o+3+len-4;if(end>188)end=188;
        if(p==0&&q[o]==0){for(unsigned i=o+8;i+4<=end;i+=4){unsigned prog=(q[i]<<8)|q[i+1];
            if(prog){pmt=((q[i+2]&0x1f)<<8)|q[i+3];break;}}}
        else if(pmt&&p==pmt&&q[o]==2){
            unsigned i=o+12+(((q[o+10]&0xf)<<8)|q[o+11]);
            for(;i+5<=end;i+=5+(((q[i+3]&0xf)<<8)|q[i+4])){
                unsigned type=q[i],es=((q[i+1]&0x1f)<<8)|q[i+2],info=((q[i+3]&0xf)<<8)|q[i+4];
                unsigned vc=type==2?NEXUS_VideoCodec_eMpeg2:type==0x1b?5:0,ac=0;
                if(type==3||type==4)ac=NEXUS_AudioCodec_eMpeg;
                else if(type==0x0f)ac=NEXUS_AudioCodec_eAacAdts;
                else if(type==0x11)ac=NEXUS_AudioCodec_eAacPlusLoas;
                else if(type==0x81)ac=NEXUS_AudioCodec_eAc3;
                else if(type==0x87)ac=NEXUS_AudioCodec_eAc3Plus;
                else if(type==6)for(unsigned d=i+5;d+2<=i+5+info&&d+2<=end;d+=2+q[d+1]){
                    if(q[d]==0x6a)ac=NEXUS_AudioCodec_eAc3;else if(q[d]==0x7a)ac=NEXUS_AudioCodec_eAc3Plus;}
                if(vc&&!m->vpid){m->vpid=es;m->vcodec=vc;}
                if(ac&&!m->apid){m->apid=es;m->acodec=ac;}
            }
        }
    }
    fclose(f);return m->vpid?0:2;
}
static void data_ready(void *context,int param){(void)context;(void)param;}
static int encode(const char *in,const char *out,int seconds,int with_audio) {
    void *(*vd_acquire)(unsigned);void (*vd_release)(void *);void (*vd_start_defaults)(void *);
    int (*vd_start)(void *,const void *);void (*vd_stop)(void *);int (*vd_stc)(void *,void *);int (*vd_status)(void *,void *);
    void *(*ad_acquire)(unsigned);void (*ad_release)(void *);void (*ad_start_defaults)(void *);
    int (*ad_start)(void *,const void *);void (*ad_stop)(void *);int (*ad_stc)(void *,void *);
    void *(*stc_create)(const void *);void (*stc_destroy)(void *);void (*stc_get)(void *,void *);int (*stc_set)(void *,const void *);
    void *(*pp_open)(unsigned,const void *);void (*pp_close)(void *);
    void *(*pb_create)(void);void (*pb_destroy)(void *);void (*pb_get)(void *,void *);int (*pb_set)(void *,const void *);
    void (*pb_pid_defaults)(void *);void *(*pb_pid_open)(void *,unsigned,const void *);void (*pb_close_pids)(void *);
    int (*pb_start)(void *,void *,const void *);void (*pb_stop)(void *);
    void *(*file_open)(const char *,const char *);void (*file_close)(void *);
    void *(*rp_open)(unsigned,const void *);void (*rp_close)(void *);int (*rp_start)(void *);void (*rp_stop)(void *);
    int (*rp_data)(void *,const void **,U *);int (*rp_done)(void *,U);
    void (*rp_get)(void *,void *);int (*rp_set)(void *,const void *);
    void *(*se_acquire)(unsigned);void (*se_release)(void *);void (*se_defaults)(void *);
    int (*se_start)(void *,const void *);void (*se_stop)(void *);int (*se_status)(void *,void *);
    void (*se_get)(void *,void *);int (*se_set)(void *,const void *);
    void (*alloc_defaults)(void *);int (*alloc)(const void *,void *);void (*nx_free)(const void *);
    void (*connect_defaults)(void *);int (*connect)(const void *,unsigned *);void (*disconnect)(unsigned);
    int ok=SYM(vd_acquire,"NEXUS_SimpleVideoDecoder_Acquire")&&SYM(vd_release,"NEXUS_SimpleVideoDecoder_Release")&&
        SYM(vd_start_defaults,"NEXUS_SimpleVideoDecoder_GetDefaultStartSettings")&&SYM(vd_start,"NEXUS_SimpleVideoDecoder_Start")&&
        SYM(vd_stop,"NEXUS_SimpleVideoDecoder_Stop")&&SYM(vd_stc,"NEXUS_SimpleVideoDecoder_SetStcChannel")&&
        SYM(vd_status,"NEXUS_SimpleVideoDecoder_GetStatus")&&
        SYM(ad_acquire,"NEXUS_SimpleAudioDecoder_Acquire")&&SYM(ad_release,"NEXUS_SimpleAudioDecoder_Release")&&
        SYM(ad_start_defaults,"NEXUS_SimpleAudioDecoder_GetDefaultStartSettings")&&SYM(ad_start,"NEXUS_SimpleAudioDecoder_Start")&&
        SYM(ad_stop,"NEXUS_SimpleAudioDecoder_Stop")&&SYM(ad_stc,"NEXUS_SimpleAudioDecoder_SetStcChannel")&&
        SYM(stc_create,"NEXUS_SimpleStcChannel_Create")&&SYM(stc_destroy,"NEXUS_SimpleStcChannel_Destroy")&&
        SYM(stc_get,"NEXUS_SimpleStcChannel_GetSettings")&&SYM(stc_set,"NEXUS_SimpleStcChannel_SetSettings")&&
        SYM(pp_open,"NEXUS_Playpump_Open")&&SYM(pp_close,"NEXUS_Playpump_Close")&&
        SYM(pb_create,"NEXUS_Playback_Create")&&SYM(pb_destroy,"NEXUS_Playback_Destroy")&&
        SYM(pb_get,"NEXUS_Playback_GetSettings")&&SYM(pb_set,"NEXUS_Playback_SetSettings")&&
        SYM(pb_pid_defaults,"NEXUS_Playback_GetDefaultPidChannelSettings")&&SYM(pb_pid_open,"NEXUS_Playback_OpenPidChannel")&&
        SYM(pb_close_pids,"NEXUS_Playback_CloseAllPidChannels")&&SYM(pb_start,"NEXUS_Playback_Start")&&SYM(pb_stop,"NEXUS_Playback_Stop")&&
        SYM(file_open,"NEXUS_FilePlay_OpenPosix")&&SYM(file_close,"NEXUS_FilePlay_Close")&&
        SYM(rp_open,"NEXUS_Recpump_Open")&&SYM(rp_close,"NEXUS_Recpump_Close")&&SYM(rp_start,"NEXUS_Recpump_Start")&&
        SYM(rp_stop,"NEXUS_Recpump_Stop")&&SYM(rp_data,"NEXUS_Recpump_GetDataBuffer")&&SYM(rp_done,"NEXUS_Recpump_DataReadComplete")&&
        SYM(rp_get,"NEXUS_Recpump_GetSettings")&&SYM(rp_set,"NEXUS_Recpump_SetSettings")&&
        SYM(se_acquire,"NEXUS_SimpleEncoder_Acquire")&&SYM(se_release,"NEXUS_SimpleEncoder_Release")&&
        SYM(se_defaults,"NEXUS_SimpleEncoder_GetDefaultStartSettings")&&SYM(se_start,"NEXUS_SimpleEncoder_Start")&&
        SYM(se_stop,"NEXUS_SimpleEncoder_Stop")&&SYM(se_status,"NEXUS_SimpleEncoder_GetStatus")&&
        SYM(se_get,"NEXUS_SimpleEncoder_GetSettings")&&SYM(se_set,"NEXUS_SimpleEncoder_SetSettings")&&
        SYM(alloc_defaults,"NxClient_GetDefaultAllocSettings")&&SYM(alloc,"NxClient_Alloc")&&SYM(nx_free,"NxClient_Free")&&
        SYM(connect_defaults,"NxClient_GetDefaultConnectSettings")&&SYM(connect,"NxClient_Connect")&&SYM(disconnect,"NxClient_Disconnect");
    const char *tag=with_audio?"ENCODE_AV":"ENCODE";
    if(!ok){printf("%s API_MISSING\n",tag);return 10;}
    struct av m;
    if(find_av(in,&m)){printf("%s NO_VIDEO_IN_INPUT\n",tag);return 11;}
    printf("%s INPUT VIDEO_PID=%u CODEC=%s AUDIO_PID=%u AUDIO_CODEC=%u\n",tag,m.vpid,m.vcodec==5?"h264":"mpeg2",m.apid,m.acodec);
    fflush(NULL);
    if(with_audio&&!m.apid){printf("%s NO_AUDIO_IN_INPUT\n",tag);return 11;}
    FILE *o=fopen(out,"wb");if(!o){printf("%s CANNOT_WRITE_OUTPUT\n",tag);return 12;}
    int rc=0,result=20,connected=0,vstarted=0,astarted=0,pstarted=0,estarted=0,rstarted=0;unsigned cid=0;
    void *video=NULL,*audio=NULL,*enc=NULL,*stc=NULL,*pump=NULL,*pb=NULL,*file=NULL,*rec=NULL,*ach=NULL;
    U as[64/4],ar[1024/4];memset(as,0,sizeof as);memset(ar,0,sizeof ar);
    alloc_defaults(as);as[0]=1;as[1]=with_audio?1:0;as[0x14/4]=1;
    alarm(10);rc=alloc(as,ar);alarm(0);
    U vid=ar[0x40/4],aid=ar[0x80/4],eid=ar[0x104/4];
    printf("%s ALLOC RC=%d DECODER_ID=%u AUDIO_ID=%u ENCODER_ID=%u\n",tag,rc,vid,aid,eid);fflush(NULL);
    if(rc||!vid||!eid||(with_audio&&!aid)){fclose(o);if(!rc)nx_free(ar);return 21;}
    static U cs[4096/4];memset(cs,0,sizeof cs);connect_defaults(cs);
    AT32(cs,0x0)=vid;AT32(cs,0x4)=0;AT32(cs,0x8)=0;AT8(cs,0x4d)=1;AT32(cs,0x610)=eid;AT8(cs,0x614)=0;
    if(with_audio){AT32(cs,NxClient_ConnectSettings__simpleAudioDecoder__id)=aid;
        AT8(cs,NxClient_ConnectSettings__simpleAudioDecoder__decoderCapabilities__encoder)=1;}
    alarm(10);rc=connect(cs,&cid);alarm(0);
    printf("%s CONNECT RC=%d\n",tag,rc);fflush(NULL);
    if(rc){result=22;goto done;}
    connected=1;
    if(!(video=vd_acquire(vid))||!(enc=se_acquire(eid))||(with_audio&&!(audio=ad_acquire(aid)))){
        printf("%s ACQUIRE_FAILED\n",tag);result=23;goto done;}
    static U ss[256/4];memset(ss,0,sizeof ss);
    if(!(stc=stc_create(NULL))){result=24;goto done;}
    stc_get(stc,ss);AT32(ss,NEXUS_SimpleStcChannelSettings__mode)=NEXUS_StcChannelMode_eAuto;
    AT32(ss,NEXUS_SimpleStcChannelSettings__modeSettings__Auto__transportType)=NEXUS_TransportType_eTs;
    if(stc_set(stc,ss)||vd_stc(video,stc)||(audio&&ad_stc(audio,stc))){result=24;goto done;}
    if(!(pump=pp_open(0xfefefefeU,NULL))||!(pb=pb_create())||!(file=file_open(in,NULL))){printf("%s PLAYBACK_OPEN_FAILED\n",tag);result=25;goto done;}
    static U ps[1024/4],pc[512/4],vs[512/4],au[512/4];memset(ps,0,sizeof ps);
    pb_get(pb,ps);AT32(ps,NEXUS_PlaybackSettings__playpump)=(U)(uintptr_t)pump;
    AT32(ps,NEXUS_PlaybackSettings__simpleStcChannel)=(U)(uintptr_t)stc;
    AT32(ps,NEXUS_PlaybackSettings__playpumpSettings__transportType)=NEXUS_TransportType_eTs;
    AT8(ps,NEXUS_PlaybackSettings__stcTrick)=1;
    AT32(ps,NEXUS_PlaybackSettings__endOfStreamAction)=NEXUS_PlaybackLoopMode_ePause;
    if(pb_set(pb,ps)){result=25;goto done;}
    memset(pc,0,sizeof pc);pb_pid_defaults(pc);
    AT32(pc,NEXUS_PlaybackPidChannelSettings__pidSettings__pidType)=NEXUS_PidType_eVideo;
    AT32(pc,NEXUS_PlaybackPidChannelSettings__pidTypeSettings__video__simpleDecoder)=(U)(uintptr_t)video;
    AT32(pc,NEXUS_PlaybackPidChannelSettings__pidTypeSettings__video__codec)=m.vcodec;
    void *vch=pb_pid_open(pb,m.vpid,pc);if(!vch){result=25;goto done;}
    if(audio){memset(pc,0,sizeof pc);pb_pid_defaults(pc);
        AT32(pc,NEXUS_PlaybackPidChannelSettings__pidSettings__pidType)=NEXUS_PidType_eAudio;
        AT32(pc,NEXUS_PlaybackPidChannelSettings__pidTypeSettings__audio__simpleDecoder)=(U)(uintptr_t)audio;
        if(!(ach=pb_pid_open(pb,m.apid,pc))){result=25;goto done;}}
    memset(vs,0,sizeof vs);vd_start_defaults(vs);
    AT32(vs,NEXUS_SimpleVideoDecoderStartSettings__settings__pidChannel)=(U)(uintptr_t)vch;
    AT32(vs,NEXUS_SimpleVideoDecoderStartSettings__settings__codec)=m.vcodec;
    memset(au,0,sizeof au);ad_start_defaults(au);
    AT32(au,NEXUS_SimpleAudioDecoderStartSettings__primary__pidChannel)=(U)(uintptr_t)ach;
    AT32(au,NEXUS_SimpleAudioDecoderStartSettings__primary__codec)=m.acodec;
    if(!(rec=rp_open(0xfefefefeU,NULL))){printf("%s RECPUMP_OPEN_FAILED\n",tag);result=27;goto done;}
    /* NEXUS_Recpump_P_Start in nexus.ko refuses (invalid parameter) a recpump without a
     * data-ready callback: NEXUS_RecpumpSettings word 1, as the tuner manager sets it. */
    {static U rs[1024/4];memset(rs,0,sizeof rs);rp_get(rec,rs);rs[1]=(U)(uintptr_t)data_ready;rs[2]=0;rs[3]=0;
     rc=rp_set(rec,rs);printf("%s RECPUMP_SETTINGS RC=%d\n",tag,rc);fflush(NULL);}
    static U es[512/4];memset(es,0,sizeof es);se_defaults(es);
    es[1]=(U)(uintptr_t)video;es[2]=(U)(uintptr_t)audio;es[7]=(U)(uintptr_t)rec;
    /* The encoder must start first: NEXUS_SimpleEncoder_Start hands the decoder its
     * encoder display and window (nexus.ko nexus_simplevideodecoder_p_add_encoder only
     * stores them), and a decoder picks them up when it starts. Started the other way
     * round, the first box run encoded black pictures and silence. */
    if(with_audio){
        /* NEXUS_SimpleEncoderSettings (148 bytes on the box): word 3 60000 looks like the
         * display refresh in mHz and word 13 = 5 the frame rate (NEXUS_VideoFrameRate
         * e30); Australian TV is 50 Hz, 25 frames. Tried on this pass only. */
        static U st[1024/4];memset(st,0,sizeof st);se_get(enc,st);
        printf("%s ENCODER_SETTINGS REFRESH=%u FRAMERATE=%u\n",tag,st[3],st[13]);
        st[3]=50000;st[13]=3;rc=se_set(enc,st);printf("%s ENCODER_SETTINGS_25 RC=%d\n",tag,rc);
        memset(st,0,sizeof st);se_get(enc,st);printf("%s ENCODER_SETTINGS REFRESH=%u FRAMERATE=%u\n",tag,st[3],st[13]);
    }
    rc=se_start(enc,es);printf("%s ENCODER_START BEFORE_DECODERS RC=%d\n",tag,rc);fflush(NULL);
    if(!rc){
        estarted=1;
        rc=vd_start(video,vs);printf("%s DECODER_START RC=%d\n",tag,rc);if(!rc)vstarted=1;
        if(audio){rc=ad_start(audio,au);printf("%s AUDIO_DECODER_START RC=%d\n",tag,rc);if(!rc)astarted=1;}
    }
    fflush(NULL);
    if(!estarted){result=28;goto done;}
    if(!vstarted){result=26;goto done;}
    /* The encoder adds its output PIDs to the recpump only once the stream mux starts,
     * which waits for the first decoded pictures (nexus.ko: nexus_simpleencoder_p_start
     * from the decoder's start path). Until then Recpump_Start refuses, so it is retried
     * every tenth of a second below. */
    rc=rp_start(rec);printf("%s RECPUMP_START RC=%d\n",tag,rc);fflush(NULL);
    if(!rc)rstarted=1;
    rc=pb_start(pb,file,NULL);printf("%s PLAYBACK_START RC=%d\n",tag,rc);fflush(NULL);
    if(rc){result=29;goto done;}
    pstarted=1;
    unsigned long long total=0;unsigned pids[8]={0},counts[8]={0};
    alarm((unsigned)seconds+30);   /* the whole run; SIGALRM ends the process, and the
                                    * display server then frees what it held */
    for(int tick=0;tick<seconds*10;tick++){
        const void *buf;U n;
        if(!rstarted){int r=rp_start(rec);
            if(!r||tick%10==9)printf("%s RECPUMP_START TICK=%d RC=%d\n",tag,tick,r);
            if(!r)rstarted=1;}
        if(tick%10==9){n=0;int r=rp_data(rec,&buf,&n);printf("%s RECPUMP_DATA RC=%d BYTES=%u\n",tag,r,n);}
        while(rstarted&&!rp_data(rec,&buf,&n)&&n){
            n-=n%188;if(!n)break;
            fwrite(buf,1,n,o);total+=n;
            for(U i=0;i+188<=n;i+=188){const unsigned char *q=(const unsigned char *)buf+i;
                if(q[0]!=0x47){continue;}
                unsigned p=((q[1]&0x1f)<<8)|q[2];
                for(int j=0;j<8;j++){if(counts[j]&&pids[j]!=p)continue;pids[j]=p;counts[j]++;break;}}
            if(rp_done(rec,n))break;
        }
        if(tick%10==9){static U st[1024/4];memset(st,0,sizeof st);alarm(5);vd_status(video,st);alarm(0);
            /* Safety: a decoder that has shown nothing after three seconds ends the run. */
            if(tick>=29&&!AT32(st,NEXUS_VideoDecoderStatus__numDecoded)){
                printf("%s STOPPED NOTHING_DECODED\n",tag);fflush(NULL);result=31;goto done;}
            printf("%s SECOND=%d BYTES=%llu DECODED=%u SOURCE=%ux%u%s\n",tag,tick/10+1,total,
                   AT32(st,NEXUS_VideoDecoderStatus__numDecoded),AT32(st,NEXUS_VideoDecoderStatus__source__width),
                   AT32(st,NEXUS_VideoDecoderStatus__source__height),AT8(st,NEXUS_VideoDecoderStatus__interlaced)?"i":"p");
            if(tick==9||tick==seconds*10-1){static U es2[4096/4];memset(es2,0,sizeof es2);
                int src=se_status(enc,es2);printf("%s ENCODER_STATUS RC=%d\n",tag,src);words("ENCODER_STATUS",es2,256);}
            fflush(NULL);}
        struct timespec pause={0,100000000};nanosleep(&pause,NULL);
    }
    alarm(0);
    printf("%s OUTPUT BYTES=%llu PIDS",tag,total);
    for(int j=0;j<8&&counts[j];j++)printf(" %u:%u",pids[j],counts[j]);
    printf("\n");
    result=total?0:30;
done:
    alarm(30);   /* clean-up must not hang either */
    if(estarted)se_stop(enc);
    if(pstarted)pb_stop(pb);
    if(astarted)ad_stop(audio);
    if(vstarted)vd_stop(video);
    if(rstarted)rp_stop(rec);
    if(pb){pb_close_pids(pb);pb_destroy(pb);}
    if(file)file_close(file);
    if(pump)pp_close(pump);
    if(rec)rp_close(rec);
    if(enc)se_release(enc);
    if(audio)ad_release(audio);
    if(video)vd_release(video);
    if(stc)stc_destroy(stc);
    if(connected)disconnect(cid);
    nx_free(ar);fclose(o);
    alarm(0);
    printf("%s DONE RESULT=%s STATUS=%d\n",tag,result?"FAILED":"ENCODED",result);fflush(NULL);
    return result;
}
int main(int argc,char **argv) {
    int want_layout=argc==2&&!strcmp(argv[1],"--layout");
    int want_encode=argc==5&&!strcmp(argv[1],"--encode");
    int seconds=want_encode?atoi(argv[4]):0;
    if((argc>1&&!want_layout&&!want_encode)||(want_encode&&(seconds<1||seconds>120))){
        printf("Usage: encoder-probe [--layout | --encode IN.ts OUT.ts SECONDS]\n");return 64;}
    void (*join_defaults)(void *);int (*join)(const void *);void (*uninit)(void);
    void (*alloc_defaults)(void *);int (*alloc)(const void *,void *);void (*nx_free)(const void *);
    void (*enc_caps)(void *);void *(*acquire)(unsigned);void (*release)(void *);
    int (*enc_status)(void *,void *);
    if(!SYM(join_defaults,"NxClient_GetDefaultJoinSettings")||!SYM(join,"NxClient_Join")||
       !SYM(uninit,"NxClient_Uninit")||!SYM(alloc_defaults,"NxClient_GetDefaultAllocSettings")||
       !SYM(alloc,"NxClient_Alloc")||!SYM(nx_free,"NxClient_Free")){
        printf("ENCODER_PROBE NXCLIENT_API_MISSING\n");return 2;}
    SYM(enc_caps,"NEXUS_GetVideoEncoderCapabilities");SYM(acquire,"NEXUS_SimpleEncoder_Acquire");
    SYM(release,"NEXUS_SimpleEncoder_Release");SYM(enc_status,"NEXUS_SimpleEncoder_GetStatus");
    printf("ENCODER_PROBE START VERSION=8 API_CAPS=%d API_ACQUIRE=%d API_STATUS=%d\n",!!enc_caps,!!acquire,!!enc_status);
    fflush(NULL);
    U js[512/4];memset(js,0,sizeof js);join_defaults(js);snprintf((char *)js,32,"encoder-probe");
    alarm(20);int rc=join(js);alarm(0);
    if(rc){printf("ENCODER_PROBE JOIN_FAILED RC=%d\n",rc);return 3;}
    printf("ENCODER_PROBE JOINED\n");fflush(NULL);
    if(enc_caps){
        static U caps[8192/4];memset(caps,0,sizeof caps);
        alarm(10);enc_caps(caps);alarm(0);words("ENCODER_PROBE CAPS",caps,sizeof caps/4);
    }
    U as[64/4],ar[1024/4];memset(as,0,sizeof as);memset(ar,0,sizeof ar);
    alloc_defaults(as);as[0x14/4]=1;
    alarm(10);rc=alloc(as,ar);alarm(0);
    U id=ar[0x104/4];
    printf("ENCODER_PROBE ALLOC RC=%d ENCODER_ID=%u\n",rc,id);fflush(NULL);
    int status=0;
    if(!rc&&id&&acquire){
        void *h=acquire(id);
        printf("ENCODER_PROBE ACQUIRE OK=%d\n",!!h);fflush(NULL);
        if(h&&enc_status){
            static U st[4096/4];memset(st,0,sizeof st);
            int src=enc_status(h,st);printf("ENCODER_PROBE STATUS RC=%d\n",src);
            words("ENCODER_PROBE STATUS",st,sizeof st/4);
        }
        if(h&&release)release(h);
        status=h?0:5;
    } else status=4;
    if(!rc)nx_free(ar);
    if(want_layout)layout();
    if(want_encode&&!status){
        status=encode(argv[2],argv[3],seconds,0);
        char av[512];size_t n=strlen(argv[3]);
        if(n>3&&n<sizeof av-4&&!strcmp(argv[3]+n-3,".ts")){
            memcpy(av,argv[3],n-3);strcpy(av+n-3,"-av.ts");
            int with_sound=encode(argv[2],av,seconds,1);
            printf("ENCODER_PROBE WITH_SOUND RESULT=%s\n",with_sound?"FAILED":"ENCODED");
        }
    }
    alarm(20);uninit();alarm(0);
    printf("ENCODER_PROBE DONE RESULT=%s\n",status==0?"ENCODER_AVAILABLE":status<10?"NO_ENCODER":"ENCODE_FAILED");fflush(NULL);
    return status;
}
/* Entry without Debian crt files, as in source/tuner-manager/manager.c. */
__asm__(".text\n.global _start\n.type _start,%function\n_start:\n"
        "  mov fp, #0\n  mov lr, #0\n  pop {r1}\n  mov r2, sp\n"
        "  push {r2}\n  push {r0}\n  mov ip, #0\n  push {ip}\n"
        "  mov r3, #0\n  ldr r0, =main\n  bl __libc_start_main\n  b .\n  .ltorg\n");
