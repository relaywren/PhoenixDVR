/* HDMI volume requires decoded PCM. Do not change global gain or other outputs. */
#ifndef PHOENIX_AUDIO_ROUTING_H
#define PHOENIX_AUDIO_ROUTING_H
#include <stdint.h>
#include "audio-routing-abi.h"

static int phoenix_audio_route(int (*get)(void *), int (*set)(const void *), int mode)
{
    uint32_t settings[NxClient_AudioSettings_SIZE / 4];
    int rc = -1;
    if (!get || !set) return rc;
    for (int attempt = 0; attempt < 3; attempt++) {
        rc = get(settings);
        if (rc) return rc;
        if (settings[NxClient_AudioSettings__hdmi__outputMode / 4] == (uint32_t)mode) return 0;
        settings[NxClient_AudioSettings__hdmi__outputMode / 4] = (uint32_t)mode;
        rc = set(settings);
        /* sequenceNumber is optimistic concurrency control. Refresh before retry. */
    }
    if (!rc) {
        rc = get(settings);
        if (!rc && settings[NxClient_AudioSettings__hdmi__outputMode / 4] != (uint32_t)mode) rc = -1;
    }
    return rc;
}
#endif
