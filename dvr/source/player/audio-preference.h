#ifndef PHOENIX_AUDIO_PREFERENCE_H
#define PHOENIX_AUDIO_PREFERENCE_H
#include <stdio.h>
#include <string.h>
#include "audio-routing-abi.h"
#ifndef PHOENIX_HDMI_AUDIO_FILE
#define PHOENIX_HDMI_AUDIO_FILE "/tmp/hdmi-audio"
#endif
static int phoenix_audio_preference(void)
{
    char value[16] = {0};
    FILE *file = fopen(PHOENIX_HDMI_AUDIO_FILE, "r");
    if (file) { if (!fgets(value, sizeof value, file)) value[0] = 0; fclose(file); }
    /* Auto passes supported Dolby formats, with PCM fallback for other audio. */
    return !strcmp(value, "dolby\n") || !strcmp(value, "dolby") ? NxClient_AudioOutputMode_eAuto : NxClient_AudioOutputMode_ePcm;
}
#endif
