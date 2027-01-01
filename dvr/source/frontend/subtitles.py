"""Source compatibility exports for captions embedded in the HTML controller.

Runtime packages use html_frontend.py directly, an existing build50 update target.
"""
from html_frontend import (HAMMING, MAX_PNG, PACKET, REVERSE, WRAP, Subtitles,
                           Teletext, nibble, pcr, read_png, seek_position,
                           teletext_tracks, shutil, threading)
