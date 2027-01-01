/* Shared DVR volume curve: squared amplitude, level 0 silent and 20 unity.
 * Level 10 is quarter amplitude (-12 dB), about 8 dB above the old curve.
 * The low end retains quiet settings; upper levels use finer gain steps. */
#ifndef PHOENIX_AUDIO_VOLUME_H
#define PHOENIX_AUDIO_VOLUME_H
#define PHOENIX_VOLUME_TABLE { 0, 20972, 83886, 188744, 335544, 524288, 754975, 1027604, 1342177, 1698693, 2097152, 2537554, 3019899, 3544187, 4110418, 4718592, 5368709, 6060769, 6794772, 7570719, 8388608 }
#endif
