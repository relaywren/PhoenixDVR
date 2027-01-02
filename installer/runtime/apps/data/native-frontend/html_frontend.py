#!/usr/bin/env python3
"""Chromium HTML menu controller for the STB.

Reuses frontend.py for the Tvheadend API, menu model, token relay (127.0.0.1:9992)
and vendor player options. The HTML page is served on 127.0.0.1:9993 only.
Chromium renders the menu and playback overlay above the vendor video plane.
The controller also owns recording indexes, timeshift and the dedicated live tuner.
"""
import argparse
import contextlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import struct
import subprocess
import sys
import threading
import time
import urllib.parse


def startup_notice():
    try:
        service = Path('/run/tvheadend-status').read_text().strip()
    except OSError:
        service = ''
    messages = {
        'TUNER_START_FAILED': 'Tuner startup failed. Restart the box; see Device info for its IP.',
        'START_FAILED': 'Tvheadend startup failed. See Settings for device info.',
        'START_RETRY': 'Tvheadend is retrying startup.',
        'RESTART_LIMIT_REACHED': 'Tvheadend stopped after repeated failures. Restart the box.',
    }
    if service in messages:
        return messages[service]
    if time.time() < 1767225600:
        return 'Clock not set: trying network or aerial time. Check Settings for device info.'
    try:
        source = Path('/run/phoenix-time-status').read_text().strip()
    except OSError:
        source = ''
    if source in ('RESTORED_APPROXIMATE', 'APPROXIMATE'):
        return 'Clock restored approximately; waiting for network or aerial time.'
    return ''


BOOT_SPLASH_SECONDS = 600   # never keep the start-up screen longer than this after boot


def boot_splash(status=Path('/run/tvheadend-status'), uptime=Path('/proc/uptime'),
                display=Path('/run/nexus-display-status')):
    """Start-up screen text while the TV backend is still starting after boot, else ''.
    The menu starts as soon as the display is up, before Tvheadend."""
    if not display.exists():
        return ''   # not on the DVR (host tests, desktop preview)
    try:
        service = status.read_text().strip()
    except OSError:
        service = ''
    if service not in ('', 'START_RETRY'):
        return ''
    try:
        if float(uptime.read_text().split()[0]) > BOOT_SPLASH_SECONDS:
            return ''
    except (OSError, ValueError, IndexError):
        return ''
    return 'Starting TV services...'


def load_native():
    # Load frontend.py explicitly: the ARM renderer preload is also named frontend.so.
    existing = sys.modules.get('frontend')
    if existing is not None and hasattr(existing, 'Menu'):
        return existing
    spec = importlib.util.spec_from_file_location('frontend', Path(__file__).with_name('frontend.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules['frontend'] = module
    spec.loader.exec_module(module)
    return module


def load_stream_runtime():
    name = 'phoenix_stream_runtime'
    module = sys.modules.get(name)
    if module is None:
        candidates = (Path(__file__).resolve().parents[1]/'boot/rootfs/usr/local/sbin/phoenix-stream-runtime.py',
                      Path(__file__).with_name('stream_timeshift.py'),
                      Path('/usr/local/sbin/phoenix-stream-runtime.py'))
        source = next((path for path in candidates if path.is_file()), None)
        if source is None:
            raise RuntimeError('The live buffer runtime is missing')
        spec = importlib.util.spec_from_file_location(name, source)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    if getattr(module, 'STREAM_PROTOCOL', None) != 4:
        raise RuntimeError('The live buffer runtime version does not match')
    return module


native = load_native()
sys.path.insert(0, str(Path(__file__).parent))
from initial_setup import InitialSetup
from browser import select as select_browser
import guide as epg  # noqa: E402  (grid guide data; needs 'frontend' registered first)

ROOT = native.ROOT
BASE = native.BASE
# Keep captions in this existing update target so build50 can install new releases.
# This implementation is also re-exported by the source-only subtitles module.
PACKET = 188
WRAP = 1 << 33
MAX_PNG = 8 << 20
HAMMING = (0x15,0x02,0x49,0x5e,0x64,0x73,0x38,0x2f,0xd0,0xc7,0x8c,0x9b,0xa1,0xb6,0xfd,0xea)
REVERSE = bytes(int(format(n,'08b')[::-1],2) for n in range(256))


def teletext_tracks(data):
    """Subtitle pages advertised by PAT/PMT, including fragmented PSI sections."""
    buffers={};pmts=set();tracks=[]
    def sections(pid,payload,start):
        if start:
            if not payload:return []
            pointer=payload[0]
            if pointer+1>len(payload):return []
            prior=buffers.pop(pid,bytearray())
            prior.extend(payload[1:1+pointer])
            pending=[prior,bytearray(payload[1+pointer:])]
        else:
            if pid not in buffers:return []
            prior=buffers.pop(pid);prior.extend(payload);pending=[prior]
        out=[]
        for index,value in enumerate(pending):
            while value and value[0]!=0xff:
                if len(value)<3:break
                size=3+((value[1]&15)<<8|value[2])
                if not 8<=size<=1024:value.clear();break
                if len(value)<size:break
                out.append(bytes(value[:size]));del value[:size]
            if index==len(pending)-1 and value and value[0]!=0xff:buffers[pid]=value
        return out
    for at in range(0,len(data)-187,188):
        packet=data[at:at+188]
        if packet[0]!=0x47 or packet[1]&0x80:continue
        pid=(packet[1]&31)<<8|packet[2]
        if pid!=0 and pid not in pmts:continue
        if not packet[3]&0x10:continue
        offset=4+(1+packet[4] if packet[3]&0x20 else 0)
        if offset>=188:continue
        for section in sections(pid,packet[offset:],bool(packet[1]&0x40)):
            if pid==0 and section[0]==0:
                for n in range(8,len(section)-7,4):
                    if section[n:n+2]!=b'\0\0':pmts.add((section[n+2]&31)<<8|section[n+3])
            elif pid in pmts and section[0]==2 and len(section)>=16:
                end=len(section)-4;n=12+((section[10]&15)<<8|section[11])
                while n+5<=end:
                    es=(section[n+1]&31)<<8|section[n+2]
                    stop=n+5+((section[n+3]&15)<<8|section[n+4])
                    if stop>end:break
                    d=n+5
                    while d+2<=stop:
                        size=section[d+1];value=section[d+2:d+2+size]
                        if d+2+size>stop:break
                        if section[d]==0x56:
                            for k in range(0,len(value)-4,5):
                                language=value[k:k+3].decode('ascii',errors='replace')
                                kind=value[k+3]>>3;magazine=value[k+3]&7 or 8;page=value[k+4]
                                if kind in (2,5) and page&15<=9 and page>>4<=9:
                                    track={'pid':es,'language':language,'type':kind,'page':magazine<<8|page}
                                    if track not in tracks:tracks.append(track)
                        d+=2+size
                    n=stop
    return tracks


def nibble(value):
    matches=[i for i,code in enumerate(HAMMING) if (value^code).bit_count() <= 1]
    return matches[0] if len(matches)==1 else None


class Teletext:
    """ETSI EN 300 472 subtitle data units, level-one text and erase-page."""
    def __init__(self, pids, pages=None):
        self.pids=set(pages if pages else pids);self.pes={};self.rows={};self.pages={};self.text=''
        self.targets=dict(pages or {})

    def units(self, payload, pid=None):
        if not payload or not 0x10 <= payload[0] <= 0x1f:return None
        if pid is None:pid=next(iter(self.pids),0)
        if pid not in self.pids:return None
        at=1;changed=False
        while at+2<=len(payload):
            kind,size=payload[at:at+2];at+=2
            unit=payload[at:at+size];at+=size
            if kind not in (2,3) or len(unit)!=44:continue
            data=bytes(REVERSE[b] for b in unit[2:])
            a,b=nibble(data[0]),nibble(data[1])
            if a is None or b is None:continue
            address=a|b<<4;magazine=address&7;row=address>>3
            if row==0:
                head=[nibble(b) for b in data[2:10]]
                if any(b is None for b in head):continue
                page=head[0]|head[1]<<4
                self.pages[pid,magazine]=page
                full=(magazine or 8)<<8|page
                if pid not in self.targets and kind==3 and page&15<=9 and page>>4<=9:
                    self.targets[pid]=full
                if self.targets.get(pid)==full and head[3]&8:
                    self.rows={key:value for key,value in self.rows.items() if key[:2]!=(pid,magazine)}
                    changed=True
            elif 1<=row<=24 and (pid,magazine) in self.pages:
                full=(magazine or 8)<<8|self.pages[pid,magazine]
                if self.targets.get(pid)!=full:continue
                # Controls, mosaics and parity are not captions. The default
                # Latin alphabet covers local English broadcast subtitles.
                value=''.join(chr(b&127) if 32 <= b&127 < 127 else ' ' for b in data[2:42]).strip()
                self.rows[pid,magazine,row]=value;changed=True
        if changed:
            self.text='\n'.join(value for _,value in sorted(self.rows.items()) if value)[-1200:]
            return self.text
        return None

    def feed(self, packet):
        if len(packet)!=188 or packet[0]!=0x47 or packet[1]&0x80:return None
        pid=(packet[1]&31)<<8|packet[2]
        if pid not in self.pids or not packet[3]&0x10:return None
        offset=4+(1+packet[4] if packet[3]&0x20 else 0)
        if offset>=188:return None
        if packet[1]&0x40:self.pes[pid]=bytearray()
        data=self.pes.get(pid)
        if data is None:return None
        data.extend(packet[offset:])
        if len(data)>65541:self.pes.pop(pid,None);return None
        if len(data)<9:return None
        size=int.from_bytes(data[4:6],'big')+6
        if size<9 or len(data)<size:return None
        self.pes.pop(pid,None)
        if data[:3]!=b'\0\0\1':return None
        return self.units(data[9+data[8]:size],pid)


def pcr(data):
    for at in range(0, len(data)-PACKET+1, PACKET):
        q = data[at:at+PACKET]
        if q[0] != 0x47 or not q[3] & 0x20 or q[4] < 7 or not q[5] & 0x10:
            continue
        value = q[6]<<25 | q[7]<<17 | q[8]<<9 | q[9]<<1 | q[10]>>7
        return at, value
    return None


def seek_position(stream, first_byte, seconds):
    """Locate a recent PCR at/before the target using bounded reads."""
    first_byte = (first_byte + PACKET-1)//PACKET*PACKET
    stream.seek(first_byte)
    initial = pcr(stream.read(256 << 10))
    if initial is None: return first_byte
    first_byte += initial[0]
    base = initial[1]
    target = max(0, seconds-1)*90000
    lo, hi, best = first_byte, os.fstat(stream.fileno()).st_size, first_byte
    # A retained window shorter than one PCR wrap is sufficient for broadcast
    # pause buffers; recordings longer than a wrap retain sequential fallback.
    for _ in range(24):
        if hi-lo < 256 << 10: break
        mid = (lo+(hi-lo)//2)//PACKET*PACKET
        stream.seek(mid)
        found = pcr(stream.read(256 << 10))
        if found is None: hi = mid; continue
        offset, stamp = mid+found[0], found[1]
        elapsed = (stamp-base) % WRAP
        if elapsed <= target: best, lo = offset, offset+PACKET
        else: hi = mid
    return best


def read_png(stream):
    signature = stream.read(8)
    if not signature: return None
    if signature != b'\x89PNG\r\n\x1a\n': raise ValueError('Invalid subtitle frame')
    result = bytearray(signature)
    while len(result) < MAX_PNG:
        head = stream.read(8)
        if len(head) != 8: raise ValueError('Truncated subtitle frame')
        size = struct.unpack('>I', head[:4])[0]
        if size > MAX_PNG-len(result)-12: raise ValueError('Subtitle frame is too large')
        data = stream.read(size+4)
        if len(data) != size+4: raise ValueError('Truncated subtitle frame')
        result.extend(head); result.extend(data)
        if head[4:] == b'IEND': return bytes(result)
    raise ValueError('Subtitle frame is too large')


class Subtitles:
    def __init__(self, context, executable=None):
        self.context = context
        self.executable = executable
        self.enabled = False
        self.frame = b''
        self.text = ''
        self.revision = 0
        self.message = ''
        self.process = None
        self.worker = None
        self.generation = 0
        self.lock = threading.Lock()

    def stop(self):
        with self.lock:
            self.enabled = False
            self.generation += 1
            self.frame = b''; self.revision += 1
            self.text = ''
            process = self.process
        if process is not None:
            try: process.terminate()
            except ProcessLookupError: pass

    def toggle(self):
        if self.enabled:
            self.stop(); self.message = 'Subtitles off'; return
        context = self.context()
        if context and context.get('teletext_pids'):
            try:
                with open(context['path'],'rb') as stream:
                    stream.seek((context.get('first_byte',0)+187)//188*188)
                    tracks=[t for t in teletext_tracks(stream.read(2<<20)) if t['pid'] in context['teletext_pids']]
            except OSError:
                self.message='Subtitles are unavailable for this playback source.';return
            track=min(tracks,key=lambda t:(t['language']!='eng',t['type']!=2,t['pid'],t['page'])) if tracks else None
            pages={track['pid']:track['page']} if track else None
            self.enabled=True;self.message='Subtitles on';self.generation+=1
            if track:self.message+=' ('+track['language']+', page '+format(track['page'],'x')+')'
            self.worker=threading.Thread(target=self._run_teletext,args=(self.generation,pages),daemon=True)
            self.worker.start();return
        executable = self.executable or shutil.which('ffmpeg')
        if not executable:
            self.message = 'The subtitle decoder is not installed. This feature needs the updated system image.'
            return
        context = self.context()
        if not context or not Path(context['path']).is_file():
            self.message = 'Subtitles are unavailable for this playback source.'
            return
        self.enabled = True; self.message = 'Subtitles on'
        self.generation += 1
        generation = self.generation
        self.worker = threading.Thread(target=self._run, args=(generation, executable), daemon=True)
        self.worker.start()

    def _run_teletext(self,generation,pages=None):
        try:
            while self.enabled and generation==self.generation:
                context=self.context()
                if not context:break
                decoder=Teletext(pages.keys() if pages else context['teletext_pids'],pages)
                with open(context['path'],'rb') as stream:
                    first=(context.get('first_byte',0)+187)//188*188
                    stream.seek(first);initial=pcr(stream.read(256<<10))
                    if initial is None:raise ValueError('No transport clock')
                    origin=initial[1]
                    stream.seek(seek_position(stream,first,context['position']-context.get('first_second',0)))
                    while self.enabled and generation==self.generation:
                        current=self.context()
                        if not current or current['path']!=context['path']:break
                        if current.get('paused'):time.sleep(.1);continue
                        packet=stream.read(188)
                        if len(packet)!=188:time.sleep(.2);continue
                        clock=pcr(packet)
                        if clock is not None:
                            at=context.get('first_second',0)+(clock[1]-origin)%WRAP/90000
                            if abs(at-current['position'])>4:break
                            while at>current['position']+.2 and self.enabled and generation==self.generation:
                                time.sleep(.05);current=self.context()
                                if not current or abs(at-current['position'])>4:break
                            if not current or abs(at-current['position'])>4:break
                        value=decoder.feed(packet)
                        if value is not None:
                            with self.lock:
                                if generation!=self.generation:break
                                self.text=value;self.revision+=1
                time.sleep(.1)
        except (OSError,ValueError):
            self.message='Subtitles could not be read from this stream.'
        finally:
            if generation==self.generation:
                self.enabled=False;self.text='';self.revision+=1

    def _run(self, generation, executable):
        try:
            while self.enabled and generation == self.generation:
                context = self.context()
                if not context: break
                with open(context['path'], 'rb') as source:
                    offset = seek_position(source, context.get('first_byte', 0),
                                           context['position']-context.get('first_second', 0))
                    source.seek(offset)
                    command = [executable, '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-probesize', '262144', '-analyzeduration', '1000000', '-re', '-i', 'pipe:0',
                        '-filter_complex', '[0:s:0]fps=4,format=rgba[sub]', '-map', '[sub]',
                        '-an', '-sn', '-c:v', 'png', '-threads', '1', '-f', 'image2pipe', 'pipe:1']
                    process = subprocess.Popen(command, stdin=source, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, start_new_session=True)
                    with self.lock:
                        if generation != self.generation:
                            process.terminate()
                        self.process = process
                    started, base_position = time.monotonic(), context['position']
                    restart = threading.Event()
                    done = threading.Event()
                    had_frame = False
                    def monitor():
                        while not done.wait(.2):
                            current = self.context()
                            moved = (not current or current.get('path') != context['path'] or
                                     current.get('paused') or
                                     abs(current['position']-base_position-(time.monotonic()-started)) > 3)
                            if generation != self.generation or not self.enabled or moved:
                                restart.set()
                                try: process.terminate()
                                except ProcessLookupError: pass
                                break
                    watcher = threading.Thread(target=monitor, daemon=True)
                    watcher.start()
                    try:
                        while self.enabled and generation == self.generation:
                            current = self.context()
                            if not current: break
                            if current.get('paused'):
                                # Restart after resume, so queued frames cannot advance
                                # beyond a paused hardware decoder.
                                break
                            if abs(current['position']-base_position-(time.monotonic()-started)) > 3:
                                break
                            try: frame = read_png(process.stdout)
                            except ValueError:
                                if restart.is_set(): break
                                raise
                            if frame is None: break
                            with self.lock:
                                if generation != self.generation: break
                                self.frame = frame; self.revision += 1
                                had_frame = True
                    finally:
                        done.set()
                        if process.poll() is None: process.terminate()
                        try: process.wait(timeout=2)
                        except subprocess.TimeoutExpired: process.kill(); process.wait()
                        process.stdout.close()
                        watcher.join(1)
                        with self.lock:
                            if self.process is process: self.process = None
                    if not had_frame and process.returncode and not restart.is_set():
                        self.message = 'No supported subtitle stream was found.'
                        break
                time.sleep(.2)
        except (OSError, ValueError):
            self.message = 'Subtitles could not be decoded for this stream.'
        finally:
            if generation == self.generation:
                self.enabled = False
                self.frame = b''; self.revision += 1

PORT = 9993
ROWS = 6
COMMANDS = ('UP', 'DOWN', 'LEFT', 'RIGHT', 'OK', 'BACK') + tuple('D' + str(n) for n in range(10))
# Remote keys handled while something plays (the page sends them to /api/live-key).
LIVE_KEYS = ('CH_UP', 'CH_DOWN', 'RECORD', 'INFO') + tuple('D' + str(n) for n in range(10))
# Buttons of the web interface's remote (phoenix-web.py). The page in Chromium takes them
# from /api/remote and handles them exactly like the same keys on the real remote.
REMOTE_KEYS = ('UP', 'DOWN', 'LEFT', 'RIGHT', 'OK', 'BACK', 'MENU', 'GUIDE', 'CH_UP', 'CH_DOWN',
               'RECORD', 'INFO', 'RED', 'STOP', 'PAUSE', 'PLAY', 'TEXT', 'POWER') + tuple('D' + str(n) for n in range(10))
REMOTE_QUEUE = 16          # presses waiting for the page; older ones are dropped
WEB_TRANSPORT_KEYS = ('PLAY_PAUSE', 'REWIND', 'FAST_FORWARD', 'SKIP_BACK', 'SKIP_FORWARD',
                      'LIVE', 'VOL_UP', 'VOL_DOWN', 'MUTE')
REMOTE_WAIT = 20.0         # seconds the page's long poll for remote presses may wait
# Web interface on port 80 for phones and computers on the home network. It lives in a
# root-file update target so that older TV-menu updaters accept it.
WEB_MODULE = Path('/usr/local/sbin/phoenix-web.py')
# Menu themes (colours, fonts, images); same root-file target. Without it the menu is Molten.
THEMES_MODULE = Path('/usr/local/sbin/phoenix-themes.py')
THEME_FILE = re.compile(r'^/theme/([A-Za-z0-9_][A-Za-z0-9_./-]{0,190})$')
DIGIT_WAIT = 2.0          # seconds after the last number key before changing channel
CHANNEL_WAIT = 1.5        # seconds after the last CH+/CH- before tuning (lets the viewer step through)
NOTICE_SECONDS = 4        # overlay notices ("Recording ...", "No channel 47")
POWER_QUIET_SECONDS = 1.0  # held-key repeats must stop before another toggle
PROGRAMME_SECONDS = 300   # now/next cache per channel (refreshed sooner when a programme ends)
MENU_IDLE_SECONDS = 600
# Legacy persistent marker is removed on startup; standby never survives a reboot.
STANDBY_FILE = Path('/mnt/recording-disk/phoenix-pvr/settings/standby')
CHANNEL_PATH = re.compile(r'^/stream/channel/([0-9a-f]{32})')
# Texta fonts copied from the stock UI release; served read-only to the menu page.
FONTS = {'/fonts/' + n: n for n in ('Texta-Medium.ttf', 'Texta-Light.ttf', 'Texta-Bold.ttf')}
FONT_DIR = Path(__file__).with_name('fonts')
# Grid guide script and styles (guide.js / guide.css beside menu.html).
ASSETS = {'/guide.js': ('guide.js', 'application/javascript; charset=utf-8'),
          '/guide.css': ('guide.css', 'text/css; charset=utf-8'),
          '/phoenix.png': ('phoenix.png', 'image/png')}   # header logo
IMG_PATH = re.compile(r'^/img/(\d{1,9})$')
# TMDB pictures for the guide, from the web interface's key and cache (phoenix-web.py).
ART_PATH = re.compile(r'^/art/img/([0-9a-f]{40})\.(jpg|png)$')
# Finished recordings play from local disk with a Broadcom NAV index (made by mkindex), which
# gives the vendor player real FF/RW/seek. Both folders are bound into the vendor chroot.
RECORDINGS = Path('/mnt/recording-disk/phoenix-pvr/recordings')
INDEX_DIR = Path('/mnt/recording-disk/phoenix-pvr/index')
CHROOT_RECORDINGS = '/media/recordings'
CHROOT_INDEX = '/media/index'
MKINDEX = '/opt/frontend/mkindex'
STATUS_PRELOAD = '/opt/frontend/player-status.so'
PLAYER_STATUS = ROOT/'tmp/player-status'   # written once a second by player-status.so
# AirPlay screen mirroring (dvr/airplay): phoenix-mirror refreshes MIRROR_STATUS every
# second while it shows a phone; the daemon publishes its state and pairing PIN in AIRPLAY_STATUS.
MIRROR_STATUS = ROOT/'tmp/phoenix-mirror.json'
AIRPLAY_STATUS = ROOT/'tmp/phoenix-airplay.json'
MIRROR_STALE_SECONDS = 5


def airplay_state(mirror=None, airplay=None, now=None):
    """(device being mirrored or None, PIN to show or ''). Missing/stale files mean neither."""
    device, pin = None, ''
    try:
        path = mirror or MIRROR_STATUS
        if (now or time.time()) - path.stat().st_mtime <= MIRROR_STALE_SECONDS:
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict) and data.get('active'):
                device = str(data.get('device') or '') or 'AirPlay device'
    except (OSError, ValueError):
        pass
    try:
        path = airplay or AIRPLAY_STATUS
        path.stat()  # missing file: skip the read (other code mocks Path.read_text in tests)
        data = json.loads(path.read_text(encoding='utf-8'))
        value = str(data.get('pin') or '') if isinstance(data, dict) else ''
        pin = value if len(value) == 4 and value.isdigit() else ''
    except (OSError, ValueError):
        pass
    return device, pin
AIRPLAY_DAEMON = Path('/usr/local/sbin/phoenix-airplay')     # static, runs outside the chroot
AIRPLAY_MIRROR = Path('/usr/local/sbin/phoenix-mirror')      # NxClient side, copied into the chroot
AIRPLAY_SETTINGS = Path('/mnt/recording-disk/phoenix-pvr/settings/airplay')   # key, paired phones
AIRPLAY_KIT = Path('/data/phoenix-airplay')   # the first test kit's identity and paired phones, kept on first start
AIRPLAY_PICTURE = {'low': 40, 'balanced': 80, 'smooth': 200}   # buffer_ms for phoenix-mirror


AIRPLAY_TOOL_DIRS = ('/usr/sbin', '/usr/bin', '/sbin', '/bin')   # Alpine keeps chroot in /usr/sbin


class MissingTool(OSError):
    pass


def system_tool(name, path=None):
    """Absolute path of a system command: the menu's own PATH, then the usual system folders.
    Children get their own environment, so a bare name would be looked up in that instead."""
    found = shutil.which(name, path=os.pathsep.join(
        [d for d in (os.environ.get('PATH', '') if path is None else path).split(os.pathsep) if d] + list(AIRPLAY_TOOL_DIRS)))
    if not found:
        raise MissingTool('missing command ' + name + ' (looked in PATH and ' + ', '.join(AIRPLAY_TOOL_DIRS) + ')')
    return found


def airplay_name():
    """The name chosen in initial setup (the box's hostname), as phones list it."""
    try:
        name = Path('/etc/hostname').read_text(encoding='utf-8').strip()
    except OSError:
        name = ''
    import socket
    name = CONTROL.sub('', name or socket.gethostname() or 'Phoenix')[:60].strip()
    return name or 'Phoenix'


class AirPlay:
    """Runs phoenix-airplay and phoenix-mirror while AirPlay is switched on in Settings.

    Started by the menu at boot, so it follows the menu's lifetime: the menu stops it before
    an update or shutdown. Settings live in viewing.json beside the other TV preferences.
    The two programs restart after a crash (at most every 10 s) and after any change of
    setting or box name."""
    def __init__(self, viewing, root=None, daemon=AIRPLAY_DAEMON, mirror=AIRPLAY_MIRROR,
                 settings=AIRPLAY_SETTINGS, logs=Path('/var/log'), name=airplay_name):
        self.viewing, self.root = viewing, root or ROOT
        self.daemon_file, self.mirror_file, self.settings, self.logs = daemon, mirror, settings, logs
        self.name = name
        self.lock = threading.Lock()
        self.daemon = self.mirror = None
        self.running_config = None
        self.last_start = 0.0
        self.error = ''
        self.closed = False

    def installed(self):
        return self.daemon_file.is_file() and self.mirror_file.is_file()

    def wanted(self):
        """Settings for the programs, or None when AirPlay is off or not installed."""
        v = self.viewing
        if not v.airplay_enabled or not self.installed():
            return None
        return {'name': self.name(), 'pin': v.airplay_pin, 'buffer_ms': AIRPLAY_PICTURE[v.airplay_picture],
                'audio_delay_ms': v.airplay_audio_delay_ms}

    def status(self):
        """'off', 'missing', 'starting', 'ready', 'mirroring' or 'failed', and the device
        (when mirroring) or the reason (when failed)."""
        if not self.viewing.airplay_enabled:
            return 'off', ''
        if not self.installed():
            return 'missing', ''
        with self.lock:
            alive = self.daemon is not None and self.daemon.poll() is None
        if not alive:
            return ('failed', self.error) if self.error else ('starting', '')
        device, _ = airplay_state()
        if device is not None:
            return 'mirroring', device
        try:
            data = json.loads((self.root/'tmp/phoenix-airplay.json').read_text(encoding='utf-8'))
            return ('ready' if isinstance(data, dict) else 'starting'), ''
        except (OSError, ValueError):
            return 'starting', ''

    def paired(self):
        """Phones that typed a code, as the daemon records them: [{'name', 'model'}]."""
        try:
            lines = (self.settings/'clients').read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            return []
        phones = []
        for line in lines:
            parts = line.split('\t')
            if parts[0].strip():
                phones.append({'name': CONTROL.sub('', parts[1] if len(parts) > 1 else '')[:60].strip(),
                               'model': CONTROL.sub('', parts[2] if len(parts) > 2 else '')[:40].strip()})
        return phones

    def forget_paired(self):
        """Forget every paired phone. The daemon reads the list at each connection, so each
        is asked for a new code next time; nothing needs restarting."""
        count = len(self.paired())
        # Emptied, not deleted: an empty list also stops the test kit's list being copied again.
        clients = self.settings/'clients'
        if clients.exists():
            temporary = clients.with_name('clients.new')
            temporary.write_text('', encoding='utf-8'); os.chmod(temporary, 0o600); temporary.replace(clients)
        print('AIRPLAY_PHONES_FORGOTTEN COUNT=' + str(count), flush=True)
        return count

    def config_text(self, wanted):
        tmp = self.root/'tmp'
        return ''.join(k + '=' + str(v) + '\n' for k, v in (
            ('name', wanted['name']), ('pin', 'on' if wanted['pin'] else ''), ('audio', 'ac3'),
            ('socket', tmp/'phoenix-airplay.sock'), ('status', tmp/'phoenix-airplay.json'),
            ('keyfile', self.settings/'airplay.pem'), ('clients', self.settings/'clients'),
            ('audio_delay_ms', wanted['audio_delay_ms'])))

    def _prepare(self, wanted):
        self.settings.mkdir(parents=True, exist_ok=True)
        for name in ('airplay.pem', 'clients'):   # phones paired with the test kit stay paired
            kept, old = self.settings/name, AIRPLAY_KIT/name
            if not kept.exists() and old.is_file():
                shutil.copyfile(old, kept)
                os.chmod(kept, 0o600)
        config = Path('/run/phoenix-airplay.conf') if self.root == ROOT else self.root/'tmp/phoenix-airplay.conf'
        config.write_text(self.config_text(wanted), encoding='utf-8')
        # The chroot cannot see /usr/local; keep a copy of phoenix-mirror inside it.
        target = self.root/'opt/airplay/phoenix-mirror'
        data = self.mirror_file.read_bytes()
        if not target.is_file() or target.read_bytes() != data:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name('phoenix-mirror.new')
            temporary.write_bytes(data); temporary.chmod(0o755); temporary.replace(target)
        return config

    def _log(self, name):
        path = self.logs/name
        with contextlib.suppress(OSError):
            path.replace(path.with_name(path.stem + '.previous.log'))
        return path.open('ab')

    def _start(self, wanted):
        chroot = system_tool('chroot')   # before anything starts, so a missing one is reported alone
        config = self._prepare(wanted)
        self.daemon_file.chmod(0o755)   # updates install system files as 0644
        with self._log('phoenix-airplay.log') as log:
            self.daemon = subprocess.Popen([str(self.daemon_file), '-c', str(config)], stdin=subprocess.DEVNULL, cwd='/',
                                           stdout=log, stderr=log, start_new_session=True)
        # The same environment as phoenix-player gets, with the mirror's own settings.
        env = dict({k: v for k, v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')},
                   PLAYER_VOLUME_KEYS=volume_keys(), MIRROR_LATENCY_MS='auto',
                   MIRROR_BUFFER_MS=str(wanted['buffer_ms']), MIRROR_TSM='1')
        with self._log('phoenix-mirror.log') as log:
            self.mirror = subprocess.Popen([chroot, str(self.root), '/lib/ld-linux-armhf.so.3', '--library-path',
                                            '/opt/playback-test/lib:/lib', '/opt/airplay/phoenix-mirror',
                                            '/tmp/phoenix-airplay.sock'], env=env, stdin=subprocess.DEVNULL, cwd='/',
                                           stdout=log, stderr=log, start_new_session=True)
        self.running_config = wanted
        print('AIRPLAY_STARTED NAME=' + json.dumps(wanted['name']) + ' PIN=' + ('on' if wanted['pin'] else 'off'), flush=True)

    def stop(self):
        with self.lock:
            self.closed = True
            self._stop()

    def _stop(self):
        # The mirror first: it gives the decoders back and asks for live TV again.
        for attr in ('mirror', 'daemon'):
            process = getattr(self, attr)
            if process is not None:
                with contextlib.suppress(Exception):
                    stop_group(process, grace=4)
                setattr(self, attr, None)
        if self.running_config is not None:
            print('AIRPLAY_STOPPED', flush=True)
        self.running_config = None
        with contextlib.suppress(OSError):
            (self.root/'tmp/phoenix-airplay.json').unlink()

    def check(self, now=None):
        """Bring the programs in line with the settings. Called every few seconds."""
        now = time.monotonic() if now is None else now
        wanted = self.wanted()
        with self.lock:
            if self.closed:
                return
            dead = any(p is not None and p.poll() is not None for p in (self.daemon, self.mirror))
            if wanted == self.running_config and not dead:
                return
            if wanted is not None and (dead or self.running_config is None) and now - self.last_start < 10:
                return   # crash loop guard
            self._stop()
            if wanted is None:
                self.error = ''
                return
            self.last_start = now
            try:
                self._start(wanted)
                self.error = ''
            except (OSError, subprocess.SubprocessError) as exc:
                missing = getattr(exc, 'filename', None)
                self.error = (str(exc) if isinstance(exc, MissingTool) or not missing
                              else 'missing ' + str(missing) + ' (' + (exc.strerror or str(exc)) + ')')[:160]
                print('AIRPLAY_START_FAILED', self.error, flush=True)
                self._stop()
            if dead:
                print('AIRPLAY_RESTARTED', flush=True)

    def run(self, stop):
        while not stop.wait(3):
            with contextlib.suppress(Exception):
                self.check()


# Keep Chromium on screen (transparent) while the vendor player runs, so the page can draw
# the playback bar over the video. Verified on the DVR, 11 Nov 2026.
OVERLAY = True
PROBE_DIR = re.compile(r'^/opt/chromium$')
CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f]')


def text(value, length=80):
    return CONTROL.sub(' ', native.label(value))[:length]


def clock():
    # Configured local time, as in frontend.py; the chroot browser has no tz data.
    # A missing zone must not break the menu, so the clock is simply left blank.
    import datetime as dt
    try:
        return dt.datetime.now(native.local_zone()).strftime('%a %d %b  %H:%M')
    except Exception:
        return ''


def hhmm(when):
    """Local HH:MM for an epoch time ('' when the zone is missing)."""
    import datetime as dt
    try:
        return dt.datetime.fromtimestamp(int(when), native.local_zone()).strftime('%H:%M')
    except Exception:
        return ''


def nav_name(ts):
    """Index file name for a recording path relative to RECORDINGS."""
    rel = ts.relative_to(RECORDINGS).as_posix()
    return re.sub(r'[^A-Za-z0-9._-]', '_', rel.replace('/', '__')) + '.nav'


_recorded_lengths = {}
_recorded_lengths_lock = threading.Lock()


def recording_duration(item):
    """Measure recorded video PTS, not the programme's scheduled duration. Bounded I/O."""
    try:
        path = Path(str(item.get('filename') or '')).resolve()
        path.relative_to(RECORDINGS.resolve())
        st = path.stat()
        if path.suffix != '.ts' or not path.is_file():
            return 0
        key = (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        with _recorded_lengths_lock:
            hit = _recorded_lengths.get(str(path))
        if hit and (hit[0] == key or (item.get('sched_status') == 'recording' and time.monotonic()-hit[2] < 5)):
            return hit[1]
        chunk = 188 * 8192
        with path.open('rb') as stream:
            head = stream.read(chunk)
            stream.seek(max(0, (st.st_size-chunk)//188*188))
            tail = stream.read(chunk+188)
        streams = stream_pids(head)
        video = next((pid for pid, kind in streams if kind in ('mpeg2', 'h264', 'h265')), None)

        def timestamps(data):
            for i in range(0, len(data)-187, 188):
                p = data[i:i+188]
                if (p[0] != 0x47 or p[1] & 0x80 or not p[1] & 0x40 or
                        ((p[1] & 0x1f) << 8 | p[2]) != video or not p[3] & 0x10):
                    continue
                off = 4 + (1+p[4] if p[3] & 0x20 else 0)
                if off+14 > 188 or p[off:off+3] != b'\x00\x00\x01' or not p[off+7] & 0x80:
                    continue
                q = p[off+9:off+14]
                if q[0] & 1 and q[2] & 1 and q[4] & 1:
                    yield ((q[0] >> 1 & 7) << 30 | q[1] << 22 | (q[2] >> 1) << 15 |
                           q[3] << 7 | q[4] >> 1)
        def bounds(values):
            offset, previous, out = 0, None, []
            for value in values:
                if previous is not None:
                    if value-previous < -(1 << 32): offset += 1 << 33
                    elif value-previous > 1 << 32: offset -= 1 << 33
                out.append(value+offset); previous = value
            return (min(out), max(out)) if out else None
        first, last = bounds(timestamps(head)), bounds(timestamps(tail))
        seconds = ((last[1]-first[0]) % (1 << 33))/90000 if first and last else 0
        duration = round(seconds, 3) if 0 < seconds < 24*3600 else 0
        with _recorded_lengths_lock:
            if len(_recorded_lengths) >= 128:
                _recorded_lengths.pop(next(iter(_recorded_lengths)))
            _recorded_lengths[str(path)] = (key, duration, time.monotonic())
        return duration
    except (OSError, ValueError):
        return 0


def local_recording(item):
    """Chroot paths (ts, nav) for a finished Tvheadend entry with a ready index, else None."""
    try:
        ts = Path(str(item.get('filename') or ''))
        if not ts.is_absolute() or ts.suffix != '.ts':
            return None
        ts = ts.resolve()
        rel = ts.relative_to(RECORDINGS)  # ValueError outside the recordings folder
        nav = INDEX_DIR/nav_name(ts)
        if not ts.is_file() or not nav.is_file() or nav.stat().st_mtime < ts.stat().st_mtime:
            return None
        return (CHROOT_RECORDINGS + '/' + rel.as_posix(), CHROOT_INDEX + '/' + nav.name)
    except (OSError, ValueError):
        return None


def growing_recording(item):
    """Chroot paths (ts, nav, 'follow') for a recording still being written, so it can be
    indexed while it grows (mkindex -follow) and played with trick modes; else None."""
    try:
        ts = Path(str(item.get('filename') or ''))
        if not ts.is_absolute() or ts.suffix != '.ts':
            return None
        ts = ts.resolve()
        rel = ts.relative_to(RECORDINGS)
        if not ts.is_file():
            return None
        return (CHROOT_RECORDINGS + '/' + rel.as_posix(), CHROOT_INDEX + '/' + nav_name(ts) + '.growing', 'follow')
    except (OSError, ValueError):
        return None


def read_player_status(path=PLAYER_STATUS, max_age=5):
    """Latest line from player-status.so, as ints: pos (ms), state (1 play, 2 pause), rate,
    and when present scrub (paused scrub target in ms, -1 none), vol (0-20, -1 unknown),
    mute and vtick (changes on each volume key)."""
    try:
        if time.time() - path.stat().st_mtime > max_age:
            return None
        fields = dict(x.split('=', 1) for x in path.read_text().split() if '=' in x)
        return {k.lower(): int(fields[k]) for k in ('POS', 'STATE', 'RATE', 'SCRUB', 'VOL', 'MUTE', 'VTICK', 'FIRST', 'LAST', 'SEEKING', 'TARGET', 'NAVIGATED', 'BUFFERING', 'EDGE', 'LAG', 'AMUTE', 'AUDIO_RC', 'LIVE')
                if k in fields}
    except (OSError, ValueError):
        return None


# ---- Resume positions and extra player settings ----
# Where finished, locally indexed recordings were stopped: {uuid: {'pos': ms, 'at': unix time}}.
POSITIONS = Path('/mnt/recording-disk/phoenix-pvr/settings/positions.json')
POSITIONS_KEEP = 300
GROWING_RESUME_MIN_MS = 5000   # keep short visits to an in-progress recording
RESUME_MIN_MS = 30000          # closer to the start than this: start from the beginning
RESUME_END_MS = 60000          # closer to the end than this: treat as watched
# Remote volume key NEC words, "up,down,mute" in hex as logged by PLAYER_IR CODE=.
VOLUME_KEYS = Path('/mnt/recording-disk/phoenix-pvr/settings/volume-keys')
DEFAULT_VOLUME_KEYS = 'fd02fb04,fc03fb04,f609fb04'
VOLUME_TEST_BUTTONS = ('Volume UP', 'Volume DOWN', 'MUTE')
VOLUME_TEST_ERROR = 'Could not detect three different buttons (Volume UP, Volume DOWN and MUTE). Select Retry to begin again.'
VOLUME_KEYS_FORMAT = re.compile(r'^[0-9A-Fa-f]{0,8},[0-9A-Fa-f]{0,8},[0-9A-Fa-f]{0,8}$')
# Settings for the next player launch (resume point, duration), set by the Controller.
PLAYER_EXTRA_ENV = {}
# Audio track override for the next player launch (set by Runner.play from the PMT).
PLAYER_AUDIO = []


def hms_text(ms):
    seconds = max(0, int(ms) // 1000)
    return f'{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}'


def load_positions(path=None):
    try:
        data = json.loads((path or POSITIONS).read_text())
        return {k: v for k, v in data.items() if native.UUID.fullmatch(str(k)) and isinstance(v, dict)
                and isinstance(v.get('pos'), int)} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_positions(data, path=None):
    path = path or POSITIONS
    keep = dict(sorted(data.items(), key=lambda kv: kv[1].get('at', 0))[-POSITIONS_KEEP:])
    tmp = path.with_name(path.name + '.tmp')
    try:
        tmp.write_text(json.dumps(keep))
        os.replace(tmp, path)
    except OSError as exc:
        print('POSITION_SAVE_FAILED', type(exc).__name__, flush=True)


def volume_keys(path=None):
    try:
        value = (path or VOLUME_KEYS).read_text().strip()
    except FileNotFoundError:
        return DEFAULT_VOLUME_KEYS
    except OSError:
        return ''
    return value if VOLUME_KEYS_FORMAT.fullmatch(value) else ''


def sync_volume_keys(root=None):
    """Give the live decoder the same validated mapping as the recording player."""
    path = (root or ROOT)/'tmp/volume-keys'
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.new')
    temporary.write_text(volume_keys() + '\n')
    temporary.replace(path)


def unmute_saved_volume(root=None):
    """Clear the learned Mute press after the test receiver exits, retaining its level."""
    path = (root or ROOT)/'tmp/player-volume'
    try:
        fields = path.read_text(encoding='ascii').split()
    except FileNotFoundError:
        return   # Native defaults are already unmuted.
    if len(fields) != 2 or not fields[0].isdigit() or fields[1] not in ('0', '1') or not 0 <= int(fields[0]) <= 20:
        raise ValueError('Invalid saved volume state')
    if fields[1] == '1':
        temporary = path.with_suffix('.new')
        temporary.write_text(str(int(fields[0])) + ' 0\n', encoding='ascii')
        temporary.replace(path)


def sync_audio_mode(settings, root=None):
    path = (root or ROOT)/'tmp/hdmi-audio'
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.new')
    temporary.write_text(settings.hdmi_audio + '\n')
    temporary.replace(path)


def player_audio_mode():
    try:
        return 'dolby' if (ROOT/'tmp/hdmi-audio').read_text().strip() == 'dolby' else 'pcm'
    except OSError:
        return 'pcm'


class LiveMenuFocus:
    """Session-owned native input focus; opaque menus mute without changing user volume."""
    KEYS = ('UP','DOWN','LEFT','RIGHT','OK','BACK','STOP','PAUSE','PLAY') + WEB_TRANSPORT_KEYS
    def __init__(self, controller, folder):
        self.c, self.folder, self.mode = controller, Path(folder), None
        self.path = self.folder/('live-menu-' + secrets.token_hex(8))
        self.keys = self.path.with_suffix('.keys')

    def press(self, key):
        if key not in self.KEYS: raise ValueError('Unknown playback key')
        data = (key+'\n').encode('ascii')
        if self.keys.stat().st_size + len(data) > 1 << 20: raise ValueError('Playback key queue is full. Please reselect the channel.')
        with self.keys.open('ab') as stream: stream.write(data)

    def update(self):
        mode = 0 if not self.c.overlay else 1 if self.c.menu.viewing.menu_overlay and not self.c.menu_hidden else 2
        if mode != self.mode:
            temporary = self.path.with_suffix('.new')
            temporary.write_text(str(mode)+'\n', encoding='ascii')
            temporary.replace(self.path)
            self.mode = mode

    def __enter__(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        with self.c.lock:
            self.keys.write_bytes(b'')
            self.update()
            self.c.player_focus = self
        return self

    def __exit__(self, *unused):
        with self.c.lock:
            if self.c.player_focus is self: self.c.player_focus = None
            self.path.unlink(missing_ok=True)
            self.path.with_suffix('.new').unlink(missing_ok=True)
            self.keys.unlink(missing_ok=True)


class Controller:
    """Thread-safe bridge between HTTP requests, the menu model and the runner."""

    recording_duration = staticmethod(recording_duration)

    def __init__(self, menu):
        self.menu = menu
        self.setup = None
        self.lock = threading.Lock()
        self.revision = 1
        self.token = secrets.token_hex(16)
        self.pending = None
        self.wake = threading.Event()
        self.key_logs = 0
        self.playing = None   # title/duration of the item being played, for the overlay
        self.timeshift = None  # Timeshift, when live TV is buffered to disk (set by serve)
        # Instant live TV: 'relay' (direct live feed) or 'buffer' (playing the pause buffer).
        # 'frozen': Pause on the live tuner holds its picture; nothing else plays yet.
        self.live_mode = None
        self.player_focus = None
        self.recording_transport = None   # None while preparing; False for an unsupported player.
        self.live_shared_window = False
        self.live_switch = threading.Event()   # set by the page on Pause/Left during 'relay'/'frozen'
        self.live_switch_at = None
        self.live_navigation = []
        self.web_transport = []
        self.live_action = 'pause'              # 'pause', or while frozen 'play' / 'buffer'
        self.live_frozen = None                 # {'pos': buffer ms, 'pts': 45 kHz PTS} while frozen
        self.live_source = None                 # 'tuner' (dedicated live tuner) or 'relay'
        self.live_stop = threading.Event()      # Back pressed while no player owns the keys
        self.live_return = threading.Event()    # Menu/Guide while on the pause buffer: back to live
        # Menu over live TV: the page draws the menu slightly transparent while the live
        # tuner keeps decoding behind it. Off whenever nothing plays (opaque menu).
        self.overlay = False
        self.menu_hidden = False
        self.scan_requested = False
        self.info_mode, self.info_at, self.diagnostics = 0, 0, {}
        self.volume_test = None
        self.volume_unmute_pending = False
        self.subtitle_path = None
        self.subtitle_tracks = []
        self.subtitles = Subtitles(self._subtitle_context)
        self.subtitle_message = ''
        self.menu_activity = time.monotonic()
        self.resume_due = bool(menu.viewing.data.get('channel'))
        self.resume_retry = 0.0
        self.guide = epg.Guide(menu.api)
        self.themes = None   # ThemeStore from phoenix-themes.py (set by serve); None: Molten only
        self.menu.buffer_channel = self._buffer_channel
        self.positions_file = None   # resume positions (None: POSITIONS)
        self.resume_ms = 0           # start point chosen on the resume page
        self.last_status = None      # last player status seen, saved as the resume point
        # Remote keys during playback, channel changes and standby.
        self.interrupt = threading.Event()  # ends the current playback (channel change, standby)
        self.next_play = None        # (stream, item) to start as soon as the current one ends
        self.digits, self.digits_at, self.digit_timer = '', 0.0, None
        self.channel_pick, self.channel_pick_at, self.channel_timer = None, 0.0, None
        self.after_play = None       # 'guide': open the guide when playback ends (Guide key)
        self.notice, self.notice_until = '', 0.0
        self.osd_seq = 0             # bumped when the overlay should show (Info, channel change)
        self.programmes = {}         # channel uuid -> (loaded_at, [now, next] events)
        self.programmes_loading = set()
        self.standby_file = STANDBY_FILE
        self.standby = False
        self.power_key_at = None
        self.led = manager_led       # front-panel LED setter (replaced in tests)
        # Web interface: remote presses for the page and the pairing code shown on the TV.
        self.remote_keys = []
        self.remote_ready = threading.Condition(threading.Lock())
        self.pairing_code, self.pairing_until = '', 0.0
        menu.power_off = self._power_off
        menu.restart = self._restart
        menu.scan_channels = self._request_scan
        menu.channel_changed = self._channel_changed
        menu.configure_volume = self._configure_volume
        self.airplay = None          # AirPlay service (serve); None in tests and without it
        self.mirror_device = None    # device being mirrored at the last view()
        menu.airplay_changed = self._airplay_changed
        menu.airplay_status = lambda: self.airplay.status() if self.airplay is not None else ('missing', '')
        menu.airplay_code = lambda: airplay_state()[1] if self.airplay is not None else ''
        menu.airplay_paired = lambda: len(self.airplay.paired()) if self.airplay is not None else 0
        menu.airplay_forget = lambda: self.airplay.forget_paired() if self.airplay is not None else 0
        menu.airplay_name = airplay_name

    def web_viewing_settings(self, values):
        """Save shared TV preferences without navigating or interrupting the TV menu."""
        with self.lock:
            allowed = {'timeshift_gb', 'timeshift_continuous', 'menu_overlay', 'resume', 'hdmi_audio'}
            if not values or set(values) - allowed:
                raise ValueError('Unknown viewing setting')
            for name in ('timeshift_continuous', 'menu_overlay', 'resume'):
                if name in values and type(values[name]) is not bool:
                    raise ValueError('Choose on or off')
            if 'hdmi_audio' in values and values['hdmi_audio'] not in ('pcm', 'dolby'):
                raise ValueError('Choose PCM or Dolby Passthrough')
            settings = self.menu.viewing
            if 'timeshift_gb' in values:
                gb = values['timeshift_gb']
                if gb is not None and (type(gb) is not int or not 1 <= gb <= settings.max_buffer_gb()):
                    raise ValueError('Available space changed. Reduce the buffer size and try again.')
            before = settings.hdmi_audio
            settings.save(**values)
            if settings.hdmi_audio != before:
                try:
                    sync_audio_mode(settings)
                except OSError:
                    settings.save(hdmi_audio=before)
                    raise
            if self.menu.page == 'hdmi-audio' or self.menu.page.startswith('timeshift-'):
                self.menu.refresh()
            self.revision += 1

    def _channel_changed(self, uuid, enabled):
        self._invalidate_channels()
        self.programmes.pop(uuid, None)
        if not enabled and (self.menu.viewing.data.get('channel') == uuid or (self.playing or {}).get('channel') == uuid):
            self._remember_viewing(channel=None, live=False)
            if (self.playing or {}).get('live'):
                self.next_play = None
                self.interrupt.set()
            if isinstance(self.timeshift, Timeshift): self.timeshift.halt.set()

    def _invalidate_channels(self):
        self.guide.channels = None
        with self.guide.lock:
            self.guide.windows.clear()
            self.guide.events.clear()

    def _request_scan(self):
        if self.setup is None: raise ValueError('Channel scanning is unavailable')
        now = time.time()
        if any(r.get('sched_status') == 'recording' or 0 <= int(r.get('start', 0)) - now < 600
               for r in self.menu.api.rows('dvr/entry/grid_upcoming')):
            raise ValueError('A recording is active or starts soon. Try scanning later.')
        self.setup.begin_rescan()
        self.scan_requested = True
        self.resume_due, self.next_play = False, None
        if self.pending is not None: self.interrupt.set()
        def start():
            deadline = time.monotonic() + 25
            while self.pending is not None and time.monotonic() < deadline: time.sleep(.1)
            try:
                if self.pending is not None: raise ValueError('Playback did not stop. Please retry the scan.')
                if self.timeshift is not None and self.timeshift.stop() is False:
                    raise ValueError('Buffer capture is still stopping. Please retry.')
                self.setup.action('OK')
            except Exception as exc:
                self.setup.status.write_text(json.dumps({'state':'error', 'message':str(exc)}))
            finally:
                self.scan_requested = False
        threading.Thread(target=start, daemon=True).start()

    def _subtitle_context(self):
        if self.pending is None or self.subtitle_path is None: return None
        ts = self.timeshift
        live = bool((self.playing or {}).get('live'))
        status = read_player_status() or {}
        frozen = self.live_frozen if live and self.live_mode == 'frozen' else None
        position = (frozen['pos']/1000 if frozen else
                    ts.position_ms()/1000 if live and self.live_mode == 'relay' and ts else status.get('pos', 0)/1000)
        return {'path':self.subtitle_path, 'position':position,
                'paused':bool(frozen) or bool(status.get('state') == 2 and self.live_mode not in ('relay', 'frozen')),
                'first_byte':ts.freed if live and ts else 0,
                'first_second':(ts.buffer_from() or 0) if live and ts else 0,
                'teletext_pids':[pid for pid,kind in (ts.streams if live and ts else self.subtitle_tracks) if kind=='teletext']}

    def subtitle_key(self):
        with self.lock:
            if self.pending is not None and not self.overlay:
                self.subtitles.toggle()
                self.notice, self.notice_until = self.subtitles.message, time.time()+6
            return self._view()

    def _configure_volume(self, action):
        if action == 'cancel':
            if self.volume_unmute_pending:
                self.next_play = None
            if self.volume_unmute_pending and self.pending is not None:
                self.interrupt.set()
            elif self.volume_unmute_pending:
                self._unmute_volume_test()
            self.volume_test = None
            self.menu.page, self.menu.selection = 'remote-control', 0
            self.menu.message = ''
            self.menu.refresh()
            return
        if action == 'save':
            codes = self.volume_test.get('codes', []) if self.volume_test else []
            if (not self.volume_test or self.volume_test.get('state') != 'confirmed'
                    or len(codes) != len(VOLUME_TEST_BUTTONS) or len(set(codes)) != len(codes)):
                raise ValueError('Complete the button test first')
            if self.volume_unmute_pending and self.pending is None:
                self._unmute_volume_test()
            value = ','.join(codes)
            VOLUME_KEYS.parent.mkdir(parents=True, exist_ok=True)
            temp = VOLUME_KEYS.with_suffix('.new')
            temp.write_text(value + '\n'); temp.replace(VOLUME_KEYS)
            sync_volume_keys()
            self.volume_test = None
            self.menu.page, self.menu.selection = 'remote-control', 0
            self.menu.refresh(); self.menu.message = 'Volume buttons saved.'
            return
        channels = [c for c in self.menu.api.rows('channel/grid') if c.get('enabled', True)]
        if not channels: raise ValueError('Enable or scan a channel before configuring the remote.')
        channel = next((c for c in channels if c['uuid'] == self.menu.viewing.data.get('channel')), channels[0])
        logs = [BASE/'html-frontend.log', Path('/data/nexus-tuner-manager/service.log')]
        self.volume_test = {'state':'listening', 'codes':[], 'deadline':time.monotonic()+45,
                            'armed_at':time.monotonic()+1,
                            'offsets':{str(p):p.stat().st_size if p.exists() else 0 for p in logs}}
        self.volume_unmute_pending = True
        self.overlay, self.menu_hidden = False, False
        stream = '/stream/channel/' + native.identifier(channel['uuid']) + '?profile=pass'
        if self.pending:
            self.next_play = (stream, channel, False); self.interrupt.set()
        else:
            self._begin(stream, channel, False); self._player_env()

    def _unmute_volume_test(self):
        try:
            unmute_saved_volume()
        except (OSError, ValueError) as exc:
            print('VOLUME_TEST_UNMUTE_FAILED '+type(exc).__name__, flush=True)
            raise ValueError('Could not restore unmuted audio after the button test. Please retry.') from exc
        self.volume_unmute_pending = False

    def _volume_tick(self):
        with self.lock:
            self._volume_tick_locked()

    def _volume_tick_locked(self):
        test = self.volume_test
        if not test or test.get('state') != 'listening': return
        for name, offset in list(test['offsets'].items()):
            try:
                with open(name) as f:
                    if os.fstat(f.fileno()).st_size < offset: offset = 0
                    f.seek(offset); data = f.read(65536); test['offsets'][name] = f.tell()
            except OSError: continue
            if time.monotonic() < test.get('armed_at', 0): continue
            for code in re.findall(r'(?:PLAYER_IR|LIVE_IR) CODE=([0-9a-fA-F]{8})', data):
                code = code.lower()
                if code in ('00000000','32cd4664','2ad54664','25da4664','c7384664','3dc24664','3ec14664','3cc34664','22dd4664','33cc4664'):
                    test['state'] = 'error'
                    break
                if code in test['codes']: continue
                test['codes'].append(code)
                if len(test['codes']) == len(VOLUME_TEST_BUTTONS):
                    test['state'] = 'confirmed'
                    break
            if test['state'] != 'listening': break
        if time.monotonic() >= test['deadline'] and test['state'] == 'listening': test['state'] = 'error'
        if test['state'] != 'listening':
            self.next_play = None
            self.interrupt.set()
            self.menu.page, self.menu.selection = 'volume-result', 0
            self.menu.refresh()
            self.menu.message = ('Buttons confirmed, shall I update the configuration?' if test['state'] == 'confirmed'
                                 else VOLUME_TEST_ERROR)
            if test['state'] == 'error': self.menu.items = [('Retry', 'begin'), ('Cancel', 'cancel')]
            self.revision += 1

    def _diagnostics(self):
        values = {}
        ts = self.timeshift
        if ts is not None:
            match = re.search(r'/(\d+)/(\d+)(?:/([678]))?$', ts.source or '')
            if match: values.update(frequency=str(int(match[1])/1000000)+' MHz', bandwidth=(match[3] or '7')+' MHz')
            values['streams'] = ', '.join(kind + ' (PID ' + str(pid) + ')' for pid, kind in ts.streams)
        # Tvheadend only sees network streams, so the signal comes from the tuner manager's
        # reserved live tuner (watched live TV, or its background buffer).
        live = [t for t in manager_tuners() or () if t.get('live') and t.get('state') == 'streaming']
        live.sort(key=lambda t: t.get('live') != 1)
        if live:
            for field in ('strength', 'quality'):
                value = signal_percent(live[0].get(field))
                if value is not None: values[field] = '%d%%' % value
        self.diagnostics = values

    def wake_on_startup(self):
        """Every boot/service restart is visible, including updates and rollback."""
        self.standby = False
        try:
            self.standby_file.unlink(missing_ok=True)
        except OSError:
            # Ignore obsolete state even when its cleanup fails.
            print('LEGACY_STANDBY_CLEANUP_FAILED', flush=True)
        self._set_led('power', 'on')

    def _power_off(self):
        """Settings > Power off (lock held): LEDs off, then a full shutdown."""
        print('POWER_OFF_REQUESTED', flush=True)
        for name in ('recording', 'internet', 'power'):
            self.led(name, 'off')
        native.system_power_off()

    def _restart(self):
        """Settings > Restart (lock held): stop playback, then an init-managed reboot."""
        print('RESTART_REQUESTED', flush=True)
        self.wake_on_startup()
        if self.pending is not None:
            self.next_play = None
            self.interrupt.set()
        native.system_restart()

    def _set_led(self, name, state):
        threading.Thread(target=self.led, args=(name, state), daemon=True).start()

    # ---- Power ----
    def power(self):
        """Power key: standby stops playback, blanks the screen and sets the power LED to its
        standby colour; recordings carry on. Wake can resume the previous live channel."""
        with self.lock:
            now = time.monotonic()
            previous = self.power_key_at
            self.power_key_at = now
            if previous is not None and now - previous < POWER_QUIET_SECONDS:
                return self._view()
            self.standby = not self.standby
            self.next_play, self.after_play = None, None
            self.overlay = False
            self._clear_digits()
            self._clear_pick()
            if self.standby and self.pending is not None:
                self.interrupt.set()
            if not self.standby:
                self.menu.message = ''
                self.resume_due = bool(self.menu.viewing.data.get('live'))
            self._set_led('power', 'standby' if self.standby else 'on')
            print('STANDBY ' + ('ENTER' if self.standby else 'EXIT'), flush=True)
            self.revision += 1
            return self._view()

    def _remember_viewing(self, **values):
        try:
            self.menu.viewing.save(**values)
        except OSError as exc:
            print('VIEWING_SAVE_FAILED', type(exc).__name__, flush=True)

    def maintenance(self):
        """Runner tick: expire unattended menus and resume after backend startup/wake."""
        self.menu.update_settings.tick()
        self._volume_tick()
        if self.subtitles.message != self.subtitle_message:
            self.subtitle_message = self.subtitles.message
            self.notice, self.notice_until = self.subtitle_message, time.time()+6
        if self.timeshift is not None and hasattr(self.timeshift, 'configure'):
            self.timeshift.configure(self.menu.viewing)
        with self.lock:
            if (not self.resume_due or self.standby or self.pending is not None or
                    time.monotonic() < self.resume_retry):
                return
            if not self.menu.viewing.resume_channel:
                self.resume_due = False
                return
            if self.setup is not None and self.setup.view() is not None:
                return
            self.resume_retry = time.monotonic() + 5
            try:
                uuid = native.identifier(self.menu.viewing.data.get('channel'))
                channels = self.menu.api.rows('channel/grid')
                channel = next((c for c in channels if c.get('uuid') == uuid and c.get('enabled', True)), None)
                if channel is None:
                    # Empty lists are normal while TVH is starting.
                    if channels:
                        self.resume_due = False
                    return
                self.resume_due = False
                self._begin('/stream/channel/' + uuid + '?profile=pass', channel, False)
                self._player_env()
                self.revision += 1
            except Exception as exc:
                print('CHANNEL_RESUME_WAIT', type(exc).__name__, flush=True)

    # ---- Remote keys while watching ----
    def live_key(self, key):
        """CH+/CH-, number keys, Record and Info while something plays. Channel keys and
        Record act on live TV only; Info shows the overlay for anything."""
        if key not in LIVE_KEYS:
            raise ValueError('Unknown key')
        with self.lock:
            self.menu_activity = time.monotonic()
            if self.standby or self.pending is None:
                return self._view()
            playing = self.playing or {}
            channel = playing.get('channel') if playing.get('live') else None
            if key == 'INFO':
                now = time.monotonic()
                self.info_mode = 2 if self.info_mode == 1 and now - self.info_at < 1.5 else 0 if self.info_mode else 1
                self.info_at = now
                if self.info_mode == 2: threading.Thread(target=self._diagnostics, daemon=True).start()
                self.osd_seq += 1
            elif channel is None:
                pass
            elif key in ('CH_UP', 'CH_DOWN'):
                self._clear_digits()
                self._pick_channel(channel, 1 if key == 'CH_UP' else -1)
            elif key == 'RECORD':
                self._clear_digits()
                self._clear_pick()
                self._record_live(channel)
            else:
                self._clear_pick()
                self._digit(key[1])
            return self._view()

    def _pick_channel(self, current, step):
        """CH+/CH- step through channels on the overlay; tune CHANNEL_WAIT s after the last press."""
        base = self.channel_pick['uuid'] if self.channel_pick else current
        target = self._step_channel(base, step)
        if target is None:
            return
        self.channel_pick, self.channel_pick_at = target, time.monotonic()
        self.notice = (self._number(target.get('number')) + '  ' + str(target.get('name', ''))).strip()
        self.notice_until = time.time() + CHANNEL_WAIT + 1
        self.osd_seq += 1
        if self.channel_timer is not None:
            self.channel_timer.cancel()
        self.channel_timer = threading.Timer(CHANNEL_WAIT, self._channel_due)
        self.channel_timer.daemon = True
        self.channel_timer.start()

    def _clear_pick(self):
        self.channel_pick = None
        if self.channel_timer is not None:
            self.channel_timer.cancel()
            self.channel_timer = None

    def _channel_due(self, force=False):
        with self.lock:
            target = self.channel_pick
            if target is None or (not force and time.monotonic() - self.channel_pick_at < CHANNEL_WAIT - 0.1):
                return
            self._clear_pick()
            if self.pending is not None and (self.playing or {}).get('live') and not self.standby:
                self.notice_until = 0
                self._zap(target)
                self.revision += 1

    def guide_key(self):
        """Open the guide over live TV; leave recording playback first."""
        with self.lock:
            self.menu_activity = time.monotonic()
            if self.standby or self.setup is not None and self.setup.view() is not None:
                return self._view()
            self._clear_digits(); self._clear_pick()
            if self.pending is not None and self._can_overlay():
                self._show_overlay()
                self._open_guide()
            elif self.pending is not None:
                self.next_play, self.after_play = None, 'guide'
                self.interrupt.set()
            else:
                self._open_guide()
            self.revision += 1
            return self._view()

    def menu_key(self):
        """Show menus over live TV, go Home from a submenu, then hide Home on Menu.
        Recording playback ends before returning to menus."""
        with self.lock:
            self.menu_activity = time.monotonic()
            if self.standby or self.setup is not None and self.setup.view() is not None:
                return self._view()
            self._clear_digits(); self._clear_pick()
            m = self.menu
            if self.pending is not None and self.overlay:
                if m.page == 'home':
                    self.overlay = False
                    self.menu_hidden = False
                else:
                    m.stack, m.page, m.pending, m.message, m.selection = [], 'home', None, '', 0
                    m.refresh()
            elif self.pending is not None and self._can_overlay():
                self._show_overlay()
                m.message = ''
                if m.page in ('live', 'recordings', 'scheduled'):
                    m.refresh()
            elif self.pending is not None:
                self.next_play, self.after_play = None, None
                self.interrupt.set()
            else:
                m.stack, m.page, m.pending, m.message, m.selection = [], 'home', None, '', 0
                m.refresh()
            self.revision += 1
            return self._view()

    def _can_overlay(self):
        """Keep the live tuner/relay and its buffer while browsing menus.
        On the pause buffer, Menu/Guide return to the live picture first."""
        return (self.pending is not None and bool((self.playing or {}).get('live'))
                and self.live_source in ('tuner', 'relay', 'mapped'))

    def _show_overlay(self):
        self.web_transport = [key for key in self.web_transport if key in ('VOL_UP', 'VOL_DOWN', 'MUTE')]
        self.overlay = True
        self.menu_activity = time.monotonic()
        if self.live_mode in ('buffer', 'frozen') and self.live_source != 'mapped':
            self.live_return.set()
        print('MENU_OVERLAY ON', flush=True)

    # ---- Delete a recording (red button) ----
    def delete_key(self, revision):
        """Red button on the recordings page: ask before deleting the selected recording."""
        with self.lock:
            m = self.menu
            if (self.standby or revision != self.revision or (self.pending is not None and not self.overlay)
                    or m.page not in ('recordings', 'scheduled') or not m.items):
                return self._view()
            item = m.items[m.selection][1]
            if not isinstance(item, dict) or not native.UUID.fullmatch(str(item.get('uuid', ''))):
                return self._view()
            if m.page == 'scheduled':
                m.recording_options.delete(m, item)
                self.revision += 1
                return self._view()
            if self.pending is not None and self.pending[0] == '/dvrfile/' + item['uuid']:
                m.message = 'Stop playback first to delete this recording'
                self.revision += 1
                return self._view()
            m.stack.append((m.page, m.selection, m.items, m.title, m.pending))
            m.pending = item
            m.page, m.selection = 'delete-recording', 0
            m.title = native.label(item.get('disp_title') or item.get('title'))
            m.items = [('Cancel', 'back'), ('Delete recording', 'delete')]
            m.message = ('This recording is still in progress. Deleting it stops the recording. '
                         if item.get('sched_status') == 'recording' else '') + 'This cannot be undone.'
            self.revision += 1
            return self._view()

    def _delete(self, cmd):
        """OK on the delete confirmation (lock held). True when handled."""
        m = self.menu
        if m.page != 'delete-recording' or cmd != 'OK' or not m.items:
            return False
        choice, item = m.items[m.selection][1], m.pending
        m.back()
        if choice != 'delete':
            return True
        uuid = native.identifier(item['uuid'])
        try:
            if item.get('sched_status') == 'recording':
                m.api.call('dvr/entry/stop', {'uuid': uuid}, post=True)
            result = m.api.call('dvr/entry/remove', {'uuid': uuid}, post=True)
            if isinstance(result, dict) and result.get('error'):
                raise ValueError('rejected')
        except Exception as exc:
            print('RECORDING_DELETE_ERROR', type(exc).__name__, flush=True)
            m.message = 'Could not delete the recording'
            return True
        self._forget_recording(item)
        print('RECORDING_DELETED', flush=True)
        m.refresh()
        m.message = 'Recording deleted'
        return True

    def _forget_recording(self, item):
        """Drop the deleted recording's resume point and trick-play index."""
        try:
            data = load_positions(self.positions_file)
            if data.pop(item['uuid'], None) is not None:
                save_positions(data, self.positions_file)
        except Exception as exc:
            print('POSITION_FORGET_ERROR', type(exc).__name__, flush=True)
        try:
            ts = Path(str(item.get('filename') or ''))
            if ts.is_absolute() and ts.suffix == '.ts':
                (INDEX_DIR/nav_name(ts)).unlink(missing_ok=True)
        except (OSError, ValueError):
            pass

    def _open_guide(self):
        m = self.menu
        m.stack, m.page, m.pending, m.message = [], 'home', None, ''
        m.refresh()
        m.selection = next((i for i, row in enumerate(m.items) if row[1] == 'guide'), 0)
        m.enter('guide')

    def _buffer_channel(self):
        ts = self.timeshift
        stream = getattr(ts, 'stream', None)
        if stream and ts.running(stream):
            match = CHANNEL_PATH.match(stream)
            if match:
                return match.group(1)
        return None

    def _channels(self):
        try:
            return self.guide.channel_list()
        except Exception as exc:
            print('CHANNEL_LIST_ERROR', type(exc).__name__, flush=True)
            return []

    def _step_channel(self, uuid, step):
        channels = self._channels()
        if not channels:
            return None
        at = next((i for i, c in enumerate(channels) if c['uuid'] == uuid), -1)
        return channels[(at + step) % len(channels)] if at >= 0 else channels[0]

    @staticmethod
    def _number(value):
        """Channel number as typed on the remote: '7', '20' ('7.0' -> '7'), or ''."""
        text_value = str(value or '').strip()
        if text_value.endswith('.0'):
            text_value = text_value[:-2]
        return text_value if text_value.isdigit() else ''

    def _clear_digits(self):
        self.digits = ''
        if self.digit_timer is not None:
            self.digit_timer.cancel()
            self.digit_timer = None

    def _digit(self, d):
        self.digits = (self.digits + d)[-3:]
        self.digits_at = time.monotonic()
        self.osd_seq += 1
        typed = str(int(self.digits))
        numbers = [self._number(c.get('number')) for c in self._channels()]
        longer = [n for n in numbers if n.startswith(typed) and n != typed]
        if len(self.digits) >= 3 or not longer:
            self._commit_digits()
            return
        if self.digit_timer is not None:
            self.digit_timer.cancel()
        self.digit_timer = threading.Timer(DIGIT_WAIT, self._digits_due)
        self.digit_timer.daemon = True
        self.digit_timer.start()

    def _digits_due(self):
        with self.lock:
            if self.digits and time.monotonic() - self.digits_at >= DIGIT_WAIT - 0.1:
                self._commit_digits()
                self.revision += 1

    def _commit_digits(self):
        typed = str(int(self.digits)) if self.digits else ''
        self._clear_digits()
        if not typed or self.pending is None or not (self.playing or {}).get('live'):
            return
        target = next((c for c in self._channels() if self._number(c.get('number')) == typed), None)
        if target is None:
            self._notify('No channel ' + typed)
        else:
            self._zap(target)

    def _notify(self, message):
        self.notice, self.notice_until = message, time.time() + NOTICE_SECONDS
        self.osd_seq += 1

    def _zap(self, channel):
        """Change live channel without going back to the menu: the runner ends the current
        session (and its pause buffer) and starts the new channel on the live tuner."""
        if channel['uuid'] == (self.playing or {}).get('channel') and self.next_play is None:
            return
        self.next_play = ('/stream/channel/' + channel['uuid'] + '?profile=pass',
                          {'name': channel.get('name', ''), 'channelUuid': channel['uuid']})
        self.interrupt.set()
        self._cancel_live_channel()
        self.osd_seq += 1
        print('LIVE_ZAP NUMBER=' + re.sub(r'[^0-9.]', '', str(channel.get('number', ''))), flush=True)

    def _cancel_live_channel(self):
        """A new live channel supersedes capture and pending pause work on the old one."""
        self._clear_digits()
        self._clear_pick()
        self.live_switch.clear()
        self.live_navigation = []
        self.web_transport = []
        self.live_return.clear()
        self.subtitles.stop()
        if isinstance(self.timeshift, Timeshift) and not self.live_shared_window:
            self.timeshift.cancel()

    def _record_live(self, uuid):
        """Record the programme on air now on the channel being watched."""
        try:
            now = time.time()
            event = next((e for e in self._load_programmes(uuid)
                          if int(e['start']) <= now < int(e['stop'])), None)
            if event is None:
                self._notify('No programme information to record')
                return
            message = self.menu.book(dict(event, channelUuid=uuid))
            self.programmes.pop(uuid, None)   # pick up the new recording state
            self._notify(('Recording ' + text(event.get('title'), 60)) if message == 'RECORDING SCHEDULED'
                         else message.capitalize())
        except Exception as exc:
            print('LIVE_RECORD_ERROR', type(exc).__name__, str(exc)[:120], flush=True)
            self._notify('Could not schedule the recording')

    def _load_programmes(self, uuid):
        """Now and next on a channel straight from Tvheadend (blocking)."""
        now = time.time()
        flt = json.dumps([{'field': 'stop', 'type': 'numeric', 'value': int(now), 'comparison': 'gt'}])
        rows = self.menu.api.call('epg/events/grid', {'channel': uuid, 'filter': flt, 'sort': 'start',
                                                      'dir': 'asc', 'start': 0, 'limit': 3}).get('entries', [])
        out = []
        for e in rows:
            try:
                if e.get('channelUuid', uuid) == uuid and int(e['stop']) > now:
                    int(e['start'])
                    out.append(e)
            except (KeyError, TypeError, ValueError):
                continue
        out = sorted(out, key=lambda e: int(e['start']))[:2]
        self.programmes[uuid] = (time.time(), out)
        return out

    def _programmes_async(self, uuid):
        """Cached now/next for the overlay; refreshed in the background, never in the view."""
        hit = self.programmes.get(uuid)
        now = time.time()
        stale = hit is None or now - hit[0] > PROGRAMME_SECONDS or bool(hit[1] and int(hit[1][0]['stop']) <= now)
        if stale and uuid not in self.programmes_loading:
            self.programmes_loading.add(uuid)

            def load():
                try:
                    self._load_programmes(uuid)
                except Exception as exc:
                    print('PROGRAMME_LOAD_ERROR', type(exc).__name__, flush=True)
                    self.programmes[uuid] = (time.time(), hit[1] if hit else [])
                finally:
                    self.programmes_loading.discard(uuid)
            threading.Thread(target=load, daemon=True).start()
        return [e for e in (hit[1] if hit else []) if int(e['stop']) > now]

    def _live_details(self, playing):
        """Channel number/name and the programme now and next, for the live overlay."""
        uuid = playing.get('channel')
        out = {}
        channel = next((c for c in (self.guide.channels or ()) if c['uuid'] == uuid), None)
        if channel:
            out['number'], out['channel_name'] = channel['number'], channel['name']
        events = self._programmes_async(uuid) if uuid else []
        now = time.time()
        shown = [{'title': text(e.get('title'), 80) or 'Untitled', 'start': int(e['start']),
                  'description': text(e.get('description') or e.get('summary'), 800),
                  'stop': int(e['stop']), 'start_time': hhmm(e['start']),
                  'times': hhmm(e['start']) + ' – ' + hhmm(e['stop']),
                  'rec': bool(e.get('dvrUuid')) and str(e.get('dvrState', '')) not in ('', 'missed')}
                 for e in events]
        if shown and shown[0]['start'] <= now:
            out['now'] = shown.pop(0)
        if shown:
            out['next'] = shown[0]
        return out

    def guide_select(self, revision, channel, event_id):
        """OK on a grid cell: open the programme's options (watch if on now, schedule)."""
        channel = native.identifier(channel)
        event = self.guide.event(channel, int(event_id))   # outside the lock: may call Tvheadend
        with self.lock:
            m = self.menu
            if ((self.pending and not self.overlay) or revision != self.revision or m.page != 'guide'
                    or event is None):
                return self._view()
            now = time.time()
            airing = int(event['start']) <= now < int(event['stop'])
            m.stack.append((m.page, m.selection, m.items, m.title, m.pending))
            m.pending = dict(event, channelUuid=channel)
            m.page, m.selection, m.message = 'confirm', 0, ''
            m.title = native.label(event.get('title'))
            m.items = ([('Watch now', 'watch')] if airing else []) + [
                ('Schedule this programme', 'record'), ('Back', 'back')]
            m.message = native.when(event['start']) + ' - ' + native.when(event['stop'])
            self.revision += 1
            return self._view()

    def view(self):
        device, pin = airplay_state()
        if device is not None and self.mirror_device is None:
            self._mirror_started()
        self.mirror_device = device
        if device is None and self.menu.page == 'airplay':
            with self.lock:   # keep the AirPlay page's status line current
                before = self.menu.message
                self.menu.refresh()
                if self.menu.message != before:
                    self.revision += 1
        if device is not None:
            # The phone's picture is under the page: keep it transparent. The distinct
            # revision makes the page redraw on start/end and refuses menu commands meanwhile.
            return {'revision': -1 - self.revision, 'page': 'mirror', 'title': '', 'rows': [], 'selected': 0,
                    'status': text('Mirroring from ' + device), 'playback': True, 'overlay': False,
                    'mirror': text(device, 60), 'clock': clock()}
        with self.lock:
            view = self._view()
        if pin:
            view['airplay_pin'] = pin
        return view

    def _mirror_started(self):
        """A phone started mirroring: close the menu so its picture is not hidden behind it
        and the TV shows the phone, or live TV, when mirroring ends."""
        with self.lock:
            self.menu_hidden = True
            self.menu.stack, self.menu.page, self.menu.pending, self.menu.selection = [], 'home', None, 0
            self.menu.message = ''
            with contextlib.suppress(Exception):
                self.menu.refresh()
            self.revision += 1
        print('AIRPLAY_MENU_CLOSED', flush=True)

    def web_airplay_settings(self, values):
        """Web Settings > AirPlay: the same settings as the TV menu's AirPlay page."""
        with self.lock:
            if values == {'forget_paired': True}:
                count = self.airplay.forget_paired() if self.airplay is not None else 0
                if self.menu.page == 'airplay':
                    self.menu.refresh()
                self.revision += 1
                return {'forgotten': count}
            allowed = {'airplay_enabled', 'airplay_pin', 'airplay_picture', 'airplay_audio_delay_ms'}
            if not values or set(values) - allowed:
                raise ValueError('Unknown AirPlay setting')
            for name in ('airplay_enabled', 'airplay_pin'):
                if name in values and type(values[name]) is not bool:
                    raise ValueError('Choose on or off')
            if 'airplay_picture' in values and values['airplay_picture'] not in AIRPLAY_PICTURE:
                raise ValueError('Choose Low delay, Balanced or Smooth')
            delay = values.get('airplay_audio_delay_ms', 0)
            if type(delay) is not int or not -native.AIRPLAY_DELAY_MAX <= delay <= native.AIRPLAY_DELAY_MAX:
                raise ValueError('Sound delay must be between -%d and %d ms' % (native.AIRPLAY_DELAY_MAX, native.AIRPLAY_DELAY_MAX))
            self.menu.viewing.save(**values)
            if self.menu.page in ('airplay', 'airplay-delay'):
                self.menu.refresh()
            self.revision += 1
        self._airplay_changed()

    def _airplay_changed(self):
        if self.airplay is not None:
            threading.Thread(target=self.airplay.check, daemon=True).start()

    def airplay_view(self):
        v = self.menu.viewing
        state, device = self.airplay.status() if self.airplay is not None else ('missing', '')
        return {'enabled': v.airplay_enabled, 'pin': v.airplay_pin, 'picture': v.airplay_picture,
                'audio_delay_ms': v.airplay_audio_delay_ms, 'delay_max': native.AIRPLAY_DELAY_MAX,
                'delay_step': native.AIRPLAY_DELAY_STEP, 'name': airplay_name(), 'state': state,
                'device': device if state == 'mirroring' else '', 'error': device if state == 'failed' else '',
                'code': airplay_state()[1] if state == 'ready' else '',
                'paired': self.airplay.paired() if self.airplay is not None else [],
                'pictures': [{'id': k, 'name': n} for k, n in native.AIRPLAY_PICTURES]}

    def _view(self):
        if self.player_focus is not None:
            self.player_focus.update()
        if self.setup is not None:
            setup = self.setup.view()
            if setup is not None:
                if self.scan_requested:
                    setup = dict(setup,state='running',heading='Preparing channel scan',
                                 message='Stopping playback and buffer capture...',button='',choices=[])
                return {'revision':self.revision, 'page':'setup', 'title':'Welcome', 'rows':[],
                        'selected':0, 'status':setup.get('message', ''), 'playback':False,
                        'clock':clock(), 'setup':setup}
        m = self.menu
        if m.page in ('device-info', 'epg-settings', 'wifi', 'network', 'themes') or m.page.startswith(('updates', 'timeshift-')):
            m.refresh()
        start = m.selection // ROWS * ROWS
        if self.pending and not self.overlay:
            status = 'Starting playback...'
        elif m.message:
            status = m.message
        elif m.page == 'device-info':
            status = 'Press Back to return to Settings.'
        elif m.page == 'home' and (notice := startup_notice()):
            status = notice
        elif m.items:
            status = f'{m.selection + 1} of {len(m.items)}'
        else:
            status = 'No items. Press Back to return.'
        view = {'revision': self.revision, 'page': m.page, 'title': text(m.title, 60),
                'rows': [text(x[0]) for x in m.items[start:start + ROWS]],
                'selected': m.selection - start, 'status': text(status),
                'playback': self.pending is not None, 'clock': clock()}
        theme = theme_key(self.themes)
        if theme:
            view['theme'] = theme   # the page reloads when this changes
            if m.items and isinstance(m.items[m.selection][1], str):
                view['item'] = m.items[m.selection][1]   # for a theme's page pictures
        if m.page == 'scheduled':
            view['schedule_tabs'] = ['Upcoming Recordings', 'Series Recordings']
            view['schedule_tab'] = m.schedule_tab
        if m.page == 'guide':
            view['guide_channel'] = m.guide_focus_channel
            view['guide_entry'] = m.guide_entry
        if m.page.startswith('recording-'):
            view['status'] = text(status, 240)
        if m.page in ('volume-config', 'volume-result'):
            view['status'] = text(status, 650)
        if m.page == 'recording-choice':
            view['choice_position'], view['choice_count'] = m.selection + 1, len(m.items)
        if m.page == 'updates':
            view['update_busy'] = m.update_settings.is_active()
        if self.pending is not None and self.overlay:
            view['overlay'] = True
            view['menu_video'] = self.menu.viewing.menu_overlay and not self.menu_hidden
        if m.page == 'live':
            # Channel logos for the visible rows ('' = show the number), via /img/<n>.
            view['icons'] = [epg.image(x[1].get('icon_public_url') or x[1].get('icon'))
                             if isinstance(x[1], dict) else '' for x in m.items[start:start + ROWS]]
        if self.pending is not None:
            direct_tuner = self.live_source == 'tuner' and self.live_mode in ('relay', 'frozen')
            status = None if direct_tuner else read_player_status()
            if direct_tuner and self.live_mode == 'frozen' and self.live_frozen:
                # Paused on the live tuner's frozen picture: no player runs yet.
                status = {'pos': self.live_frozen['pos'], 'state': 2, 'rate': 0, 'scrub': -1}
            if status and status.get('state') in (1, 2):
                self.last_status = status
            if self.playing and self.playing.get('recording_item'):
                self.playing['duration'] = recording_duration(self.playing['recording_item'])
            view['playing'] = dict(self.playing or {}, player=status,
                                   indexed=self.pending[2] is not None)
            if direct_tuner:
                view['playing']['volume'] = read_player_status(ROOT/'tmp/live-volume')
            if self.timeshift is not None and view['playing'].get('live'):
                # Seconds of live TV in the pause buffer (None until it has started).
                view['playing']['buffer'] = self.timeshift.buffered()
                view['playing']['buffer_from'] = self.timeshift.buffer_from()
                view['playing']['starting'] = bool(getattr(self.timeshift, 'buffering', False))
                view['playing']['mode'] = self.live_mode
                view['playing']['source'] = self.live_source
                view['playing']['at_live'] = bool(self.live_mode == 'relay' or status and status.get('live')
                    and status.get('state') == 1 and status.get('rate') == 1000 and not status.get('buffering') and not status.get('seeking'))
            if view['playing'].get('live') and view['playing'].get('channel'):
                view['playing'].update(self._live_details(view['playing']))
            view['playing']['digits'] = self.digits
            view['playing']['notice'] = self.notice if time.time() < self.notice_until else ''
            view['playing']['osd'] = self.osd_seq
            view['playing']['info_mode'] = self.info_mode
            view['playing']['diagnostics'] = self.diagnostics
            view['playing']['subtitles'] = self.subtitles.enabled
            view['playing']['subtitle_revision'] = self.subtitles.revision
            view['playing']['subtitle_text'] = self.subtitles.text
            view['playing']['subtitle_bitmap'] = bool(self.subtitles.frame)
            if self.volume_test and self.volume_test.get('state') == 'listening':
                view['playing']['notice'] = 'Press ' + VOLUME_TEST_BUTTONS[len(self.volume_test['codes'])]
        if self.pairing_code and time.time() < self.pairing_until and not self.standby:
            view['pairing'] = {'code': self.pairing_code, 'seconds': max(1, int(self.pairing_until - time.time()))}
        if self.standby:
            view['standby'] = True
        elif self.pending is None and (splash := boot_splash()):
            view['booting'] = splash
        return view

    def command(self, revision, cmd):
        if cmd not in COMMANDS:
            raise ValueError('Unknown command')
        with self.lock:
            # Ignore stale keys from an old view and any input during handover. Over live
            # TV (overlay) the menu works as usual.
            if (self.pending and not self.overlay) or self.standby or revision != self.revision:
                return self._view()
            self.menu_activity = time.monotonic()
            if self.overlay and cmd == 'BACK' and self.menu.page == 'home' and not self.menu.stack:
                self.overlay = False   # Back from Home: just the picture again
                self.menu_hidden = False
                self.revision += 1
                return self._view()
            if self.setup is not None and self.setup.view() is not None:
                if not self.scan_requested:
                    self.setup.action(cmd)
                    self._invalidate_channels()
                    self.programmes.clear()
                self.revision += 1
                return self._view()
            watch, replaced = None, False
            audio_before = self.menu.viewing.hdmi_audio
            schedule_change = self.menu.page == 'recording-delete'
            try:
                if self._delete(cmd):
                    self.revision += 1
                    return self._view()
                watch = self._guide_watch(cmd) or self._resume(cmd)
                stream = watch[0] if watch else self.menu.command(cmd)
                if schedule_change:
                    with self.guide.lock: self.guide.windows.clear()
                if self.menu.viewing.hdmi_audio != audio_before:
                    try:
                        sync_audio_mode(self.menu.viewing)
                    except OSError:
                        self.menu.viewing.save(hdmi_audio=audio_before)
                        self.menu.refresh()
                        raise
            except Exception as exc:
                self.menu.message = (str(exc) if self.menu.page.startswith(('epg-', 'timeshift-', 'recording-')) and isinstance(exc, ValueError)
                                     else 'Error ' + type(exc).__name__ + ' - check log')
                print('FRONTEND_ACTION_ERROR', type(exc).__name__, str(exc), flush=True)
            else:
                if stream:
                    item = watch[1] if watch else (
                        self.menu.items[self.menu.selection][1] if self.menu.items else {})
                    item = item if isinstance(item, dict) else {}
                    if self.pending is not None:
                        replaced = True
                        self._replace_playback(stream, item, bool(self.menu.playback_active))
                    else:
                        self._begin(stream, item, bool(self.menu.playback_active))
            if not replaced and not self.overlay:
                self._player_env()   # (finish_playback prepares a replacement's launch)
            self.revision += 1
            return self._view()

    def _replace_playback(self, stream, item, active):
        """Something chosen in the menu over live TV: the same channel just hides the menu;
        anything else ends live TV and starts at once (as a channel change)."""
        self.overlay = False
        match = CHANNEL_PATH.match(stream)
        if match and match.group(1) == (self.playing or {}).get('channel') and self.next_play is None:
            self.resume_ms = 0
            return
        self.next_play = (stream, item, active)
        self.interrupt.set()
        if match:
            self._cancel_live_channel()
        print('MENU_OVERLAY PLAY KIND=' + ('LIVE' if stream.startswith('/stream/') else 'RECORDING'), flush=True)

    def _begin(self, stream, item, active):
        """Hand a stream to the runner (lock held)."""
        self.web_transport = []
        self.recording_transport = None
        if (stream.startswith('/stream/') and isinstance(self.timeshift, Timeshift)
                and self.timeshift.stream != stream):
            self._cancel_live_channel()
        local = None if not stream.startswith('/dvrfile/') else (
            growing_recording(item) if active else (local_recording(item) or growing_recording(item)))
        self.pending = (stream, active, local)
        self.menu_hidden = False
        self.subtitles.stop()
        self.subtitle_path = None
        self.info_mode, self.diagnostics = 0, {}
        self.resume_due = False
        match = CHANNEL_PATH.match(stream)
        self._remember_viewing(**({'channel': match.group(1), 'live': True} if match else {'live': False}))
        title = item.get('disp_title') or item.get('title') or item.get('name') or ''
        duration = recording_duration(item) if stream.startswith('/dvrfile/') else 0
        self.playing = {'title': text(title, 80), 'duration': duration,
                        'description': text(item.get('description') or item.get('summary'), 800),
                        'live': stream.startswith('/stream/')}
        if stream.startswith('/dvrfile/'):
            self.playing['recording_item'] = dict(item)
            self.playing['growing'] = active
        if stream.startswith('/stream/'):
            icon = epg.image(item.get('icon_public_url') or item.get('icon'))
            match = CHANNEL_PATH.match(stream)
            if match:
                self.playing['channel'] = match.group(1)
                self._channels()   # numbers and names for the overlay (cached list)
            if not icon and (item.get('channelUuid') or match):
                icon = self.guide.icon(item.get('channelUuid') or match.group(1))
            self.playing['icon'] = icon
        print('PLAYBACK_INDEXED=' + str(int(local is not None)), flush=True)
        print('PLAYBACK_START KIND=' + ('LIVE' if stream.startswith('/stream/') else 'RECORDING'),
              flush=True)
        self.wake.set()

    def guide_record(self, revision, channel, event_id):
        """Record key on a guide cell: book that programme straight away."""
        channel = native.identifier(channel)
        event = self.guide.event(channel, int(event_id))   # outside the lock: may call Tvheadend
        with self.lock:
            if ((self.pending and not self.overlay) or self.standby or revision != self.revision
                    or self.menu.page != 'guide'):
                return {'ok': False, 'message': ''}
            self.menu_activity = time.monotonic()
            if event is None:
                return {'ok': False, 'message': 'Programme not found'}
            try:
                message = self.menu.book(dict(event, channelUuid=channel))
            except ValueError as exc:
                return {'ok': False, 'message': str(exc)}
            except Exception as exc:
                print('GUIDE_RECORD_ERROR', type(exc).__name__, flush=True)
                return {'ok': False, 'message': 'Could not schedule the recording'}
            with self.guide.lock:
                self.guide.windows.clear()     # the next window shows the recording badge
            return {'ok': True, 'scheduled': True, 'message': message.capitalize()}

    # ---- Resume ----
    def _resume(self, cmd):
        """OK on a local recording with a saved position opens a resume page
        ('Resume from H:MM:SS' / 'Start from beginning'); OK there starts playback."""
        m = self.menu
        if cmd != 'OK' or not m.items:
            return None
        if m.page == 'resume':
            choice, info = m.items[m.selection][1], m.pending
            m.back()
            self.resume_ms = info['pos'] if choice == 'resume' else 0
            current = native.refresh_recording(m.api, info['item'])
            m.playback_active = current.get('sched_status') == 'recording'
            return '/dvrfile/' + native.identifier(current['uuid']), current
        item = m.items[m.selection][1]
        if m.page != 'recordings' or not isinstance(item, dict) or item.get('_folder'):
            return None
        native.refresh_recording(m.api, item)
        uuid = item.get('uuid')
        saved = load_positions(self.positions_file).get(uuid) if isinstance(uuid, str) else None
        minimum = GROWING_RESUME_MIN_MS if item.get('sched_status') == 'recording' else RESUME_MIN_MS
        if not saved or saved['pos'] < minimum or (local_recording(item) or growing_recording(item)) is None:
            return None
        m.stack.append((m.page, m.selection, m.items, m.title, m.pending))
        m.pending = {'item': item, 'pos': saved['pos']}
        m.page, m.selection = 'resume', 0
        m.title = native.label(item.get('disp_title') or item.get('title'))
        m.items = [('Resume from ' + hms_text(saved['pos']), 'resume'), ('Start from beginning', 'start')]
        m.message = 'Stopped at ' + hms_text(saved['pos'])
        return '', None   # page changed, no playback

    def _player_env(self):
        """Resume point and duration for the player launch that is about to happen."""
        PLAYER_EXTRA_ENV.clear()
        if self.pending is None:
            return
        if self.resume_ms > 0:
            PLAYER_EXTRA_ENV['PLAYER_START_MS'] = str(int(self.resume_ms))
        if self.pending[0].startswith('/dvrfile/') and not self.pending[1]:
            # Recordings return to the menu at their end (phoenix-player otherwise could
            # replay the last second at the end of a recording that had been growing).
            PLAYER_EXTRA_ENV['PLAYER_FINISH_AT_END'] = '1'
        duration = (self.playing or {}).get('duration') or 0
        if duration and self.pending[2] is not None and not self.pending[1]:
            PLAYER_EXTRA_ENV['PLAYER_DURATION_MS'] = str(int(duration) * 1000)
        self.resume_ms = 0
        self.last_status = None

    def _save_position(self):
        """Remember local recording positions, including recordings still in progress."""
        pending, playing = self.pending, self.playing or {}
        if not pending or not pending[0].startswith('/dvrfile/') or not pending[2]:
            return
        uuid = pending[0][len('/dvrfile/'):]
        status = read_player_status(max_age=30) or self.last_status
        if not native.UUID.fullmatch(uuid) or not status or 'pos' not in status:
            return
        pos, duration = status['pos'], int(playing.get('duration') or 0) * 1000
        finished = not pending[1]
        if finished and duration and pos >= RESUME_MIN_MS and pos > duration - RESUME_END_MS:
            # Local indexed playback bypasses TVH's HTTP playback tracking.
            # Its playcount setter arms the profile's played-file removal timer.
            try:
                entry = next((r for r in self.menu.api.rows('dvr/entry/grid_finished') if r['uuid'] == uuid), None)
                if entry is not None:
                    native.RecordingOptions.checked(self.menu.api.call('idnode/save', {'node': json.dumps({
                        'uuid': uuid, 'playcount': int(entry.get('playcount') or 0) + 1})}, post=True))
            except Exception as exc:
                print('RECORDING_WATCHED_ERROR', type(exc).__name__, flush=True)
        data = load_positions(self.positions_file)
        minimum = RESUME_MIN_MS if finished else GROWING_RESUME_MIN_MS
        if pos < minimum or (finished and duration and pos > duration - RESUME_END_MS):
            if data.pop(uuid, None) is None:
                return
        else:
            data[uuid] = {'pos': int(pos), 'at': int(time.time())}
        save_positions(data, self.positions_file)
        print('POSITION_SAVED MS=' + str(int(pos)) + ' KEPT=' + str(int(uuid in data)), flush=True)

    def _guide_watch(self, cmd):
        """'Watch now' on a guide programme: live stream of its channel, back to the grid after."""
        m = self.menu
        if cmd != 'OK' or m.page != 'confirm' or not m.items or m.items[m.selection][1] != 'watch':
            return None
        event = m.pending
        stream = '/stream/channel/' + native.identifier(event['channelUuid']) + '?profile=pass'
        m.playback_active = False
        m.back()
        return stream, {'title': event.get('title'), 'start': event.get('start'), 'stop': event.get('stop'),
                        'channelUuid': event['channelUuid']}

    def take_playback(self):
        with self.lock:
            return self.pending

    def live_pause(self, action='pause'):
        """Queue pause or navigation at the current live position. Keep navigation
        intent across decoder handover; legacy 'buffer' requests still hand over paused.
        True when the request was taken."""
        with self.lock:
            if self.pending is None or self.live_mode not in ('relay', 'frozen') or self.overlay:
                return False
            navigation = action in ('left', 'right', 'rewind', 'forward')
            if action not in ('pause', 'play', 'buffer', 'left', 'right', 'rewind', 'forward'):
                raise ValueError('Unknown live action')
            if self.live_mode == 'relay' and action == 'play': action = 'pause'
            if self.live_mode == 'frozen' and action == 'pause': action = 'play'
            if self.live_switch.is_set():
                if navigation:
                    if len(self.live_navigation) < 8: self.live_navigation.append(action)
                    self.live_action = action
            else:
                self.live_action = action
                self.live_navigation = [action] if navigation else []
                self.live_switch_at = time.time()
                self.live_switch.set()
            return True

    def live_exit(self):
        """Back/Stop returns to Home over the ongoing live session."""
        with self.lock:
            if (self.pending is None or self.live_source not in ('tuner', 'relay')
                    or self.live_mode not in ('relay', 'frozen')):
                return False
            self._show_overlay()
            self.menu_hidden = True
            self.menu.stack, self.menu.page, self.menu.pending, self.menu.selection = [], 'home', None, 0
            self.menu.refresh()
            self.revision += 1
            return True

    # --- Web interface (phoenix-web.py) -------------------------------------------------

    def remote_press(self, key):
        """Queue menu keys for the page and transport keys for the current playback."""
        if key == 'STOP':
            with self.lock:
                if not self.standby and self.pending is not None and self.pending[0].startswith('/dvrfile/'):
                    return self._web_stop_locked()
        if key in WEB_TRANSPORT_KEYS:
            with self.lock:
                recording = self.pending is not None and self.pending[0].startswith('/dvrfile/')
                if (self.standby or self.pending is None or self.interrupt.is_set()
                        or not (recording or (self.playing or {}).get('live'))):
                    raise ValueError('Start live TV or a recording on the television first.')
                if recording:
                    if key == 'LIVE':
                        raise ValueError('Go live is available only during live TV.')
                    if self.recording_transport is False:
                        raise ValueError('Web playback controls require the current Phoenix player.')
                    if key in ('REWIND', 'FAST_FORWARD', 'SKIP_BACK', 'SKIP_FORWARD') and self.pending[2] is None:
                        raise ValueError('Seeking is unavailable until this recording has a local playback index.')
                if self.overlay and key not in ('VOL_UP', 'VOL_DOWN', 'MUTE'):
                    raise ValueError('Close the TV menu before using playback controls.')
                if key in ('VOL_UP', 'VOL_DOWN', 'MUTE') and self.menu.viewing.hdmi_audio == 'dolby':
                    raise ValueError('Volume is controlled by the TV in Dolby Passthrough mode.')
                if len(self.web_transport) >= REMOTE_QUEUE:
                    raise ValueError('Playback controls are busy. Please try again shortly.')
                self.web_transport.append(key)
                self.menu_activity = time.monotonic()
            return True
        if key not in REMOTE_KEYS:
            raise ValueError('Unknown key')
        with self.remote_ready:
            self.remote_keys = (self.remote_keys + [key])[-REMOTE_QUEUE:]
            self.remote_ready.notify_all()
        return True

    def service_web_transport(self):
        """Runner-owned dispatch: keep ordered input through decoder handover.

        One direct-live action per loop lets its freeze/handover complete before
        the following toggle. Buffered/recording commands use the native queue.
        """
        with self.lock:
            if self.standby or self.pending is None or self.interrupt.is_set():
                self.web_transport = []
                return
            if not self.web_transport:
                return
            key = self.web_transport[0]
            volume = key in ('VOL_UP', 'VOL_DOWN', 'MUTE')
            if self.overlay and not volume:
                self.web_transport.pop(0)
                return
            if self.pending[0].startswith('/dvrfile/'):
                if self.recording_transport is False:
                    self.web_transport = []
                    self._notify('Web playback controls require the current Phoenix player.')
                    return
                if self.player_focus is None:
                    return   # Keep ordered commands while the recording/index starts.
                self.web_transport.pop(0)
                try:
                    self.player_focus.press(key)
                except (OSError, ValueError):
                    self._notify('Playback control is unavailable. Please reopen the recording.')
                self.osd_seq += 1
                return
            if self.live_source == 'mapped' and self.player_focus is not None:
                self.web_transport.pop(0)
                if key == 'LIVE':
                    self.live_return.set()
                else:
                    try:
                        self.player_focus.press(key)
                    except (OSError, ValueError):
                        self._notify('Playback control is unavailable. Please reselect the channel.')
                self.osd_seq += 1
                return
            if self.live_source == 'relay':
                self.web_transport.pop(0)
                self._notify('Live playback controls are unavailable for this stream. Please reselect the channel.')
                return
            if self.live_source != 'tuner' or self.live_mode not in ('relay', 'frozen') or self.live_switch.is_set():
                return   # Startup/handover owns the decoder; keep this session's input.
            self.web_transport.pop(0)
            if volume:
                answer = manager_volume(key)
                if not answer or not answer.get('ok'):
                    self._notify('Volume control is unavailable. Check HDMI audio settings.')
            elif key == 'LIVE':
                if self.live_mode == 'frozen': self.live_return.set()
            elif key == 'PLAY_PAUSE':
                self.live_action = 'play' if self.live_mode == 'frozen' else 'pause'
                self.live_navigation = []
                self.live_switch_at = time.time()
                self.live_switch.set()
            elif self.live_mode == 'frozen' or key in ('REWIND', 'SKIP_BACK'):
                self.live_action = {'REWIND':'rewind', 'FAST_FORWARD':'forward',
                                    'SKIP_BACK':'left', 'SKIP_FORWARD':'right'}[key]
                self.live_navigation = [self.live_action]
                self.live_switch_at = time.time()
                self.live_switch.set()
            self.osd_seq += 1

    def player_key(self, revision, key):
        """Ordered web-remote transport input for this mapped playback session only."""
        with self.lock:
            if (revision != self.revision or self.standby or self.overlay or self.pending is None
                    or self.live_source != 'mapped' or self.player_focus is None):
                return False
            self.player_focus.press(key)
            self.osd_seq += 1
            return True

    def remote_wait(self, timeout=REMOTE_WAIT):
        """Presses waiting for the page (long poll); [] when none came within the timeout."""
        deadline = time.monotonic() + timeout
        with self.remote_ready:
            while not self.remote_keys:
                left = deadline - time.monotonic()
                if left <= 0:
                    return []
                self.remote_ready.wait(left)
            keys, self.remote_keys = self.remote_keys, []
            return keys

    def show_pairing(self, code, seconds):
        """Show a web pairing code on the TV ('' hides it). False while the box is asleep."""
        with self.lock:
            if code and self.standby:
                return False
            self.pairing_code = code
            self.pairing_until = time.time() + seconds if code else 0.0
            self.revision += 1
            return True

    def pairing(self):
        with self.lock:
            return self.pairing_code if time.time() < self.pairing_until else ''

    def web_status(self):
        """What the TV is doing, for the web interface."""
        with self.lock:
            playing = dict(self.playing or {}) if self.pending is not None else None
            out = {'standby': self.standby, 'page': self.menu.page, 'playing': None}
            if playing:
                out['playing'] = {'title': playing.get('title', ''), 'live': bool(playing.get('live')),
                                  'channel': playing.get('channel', ''), 'mode': self.live_mode or ''}
                recording = self.pending[0].startswith('/dvrfile/')
                native_status = self.live_source == 'mapped' or (recording and self.player_focus is not None)
                status = (read_player_status() or {}) if native_status else {}
                rate = status.get('rate', 1000)
                if status.get('buffering'): state = 'Buffering'
                elif self.live_mode == 'frozen' or status.get('state') == 2: state = 'Paused'
                elif abs(rate) > 1000: state = ('Rewind ' if rate < 0 else 'Fast forward ') + str(abs(rate) // 1000) + 'x'
                else: state = 'Playing' if recording or self.live_mode == 'buffer' else 'Live TV'
                out['playing']['state'] = state
                if native_status: volume = status
                elif recording: volume = {}
                else: volume = read_player_status(ROOT/'tmp/live-volume') or {}
                out['playing']['volume'] = volume.get('vol', -1)
                out['playing']['muted'] = bool(volume.get('mute'))
            out['notice'] = self.notice if time.time() < self.notice_until else ''
            return out

    def web_tuners(self):
        """Each tuner's use and signal for the web interface, from the tuner manager, or None."""
        slots = manager_tuners()
        if slots is None:
            return None
        uses = {'mux': 'Recording or streaming', 'service': 'Recording or streaming', 'lock': 'Channel scan'}
        out = []
        for i, slot in enumerate(slots[:8]):
            live = slot.get('live')
            frequency = slot.get('frequency')
            tuner = slot.get('tuner')
            if type(tuner) is not int or not 1 <= tuner <= 8: tuner = i + 1
            out.append({'name': 'Tuner %d' % tuner + (' (live TV)' if i == len(slots) - 1 else ''),
                        'state': str(slot.get('state') or ''),
                        'use': 'Live TV' if live == 1 else 'Live TV buffer' if live == 2 else uses.get(slot.get('mode'), ''),
                        'frequency': frequency / 1000000 if isinstance(frequency, int) and frequency else None,
                        'strength': signal_percent(slot.get('strength')),
                        'quality': signal_percent(slot.get('quality'))})
        return out

    def web_watch(self, stream, item):
        """Play a channel (/stream/channel/...) or a recording (/dvrfile/...) on the TV, as if
        chosen in the menu. Returns a short message for the web page."""
        match = CHANNEL_PATH.match(stream)
        if not match and not re.fullmatch(r'/dvrfile/[0-9a-f]{32}', stream):
            raise ValueError('Unknown stream')
        active = False
        if not match:
            uuid = stream.rsplit('/', 1)[1]
            active = any(r.get('uuid') == uuid and r.get('sched_status') == 'recording'
                         for r in self.menu.api.rows('dvr/entry/grid_upcoming'))
        with self.lock:
            if self.standby:
                return 'The box is in standby. Turn it on first.'
            if self.setup is not None and self.setup.view() is not None:
                return 'Finish setting up the box on the TV first.'
            self.menu_activity = time.monotonic()
            playing = self.playing or {}
            if self.pending is not None and match and playing.get('live') and not self.overlay:
                channel = next((c for c in self._channels() if c['uuid'] == match.group(1)), None)
                self._zap(channel or {'uuid': match.group(1), 'name': item.get('name', '')})
            elif self.pending is not None:
                self._replace_playback(stream, item, active)
            else:
                m = self.menu
                m.stack, m.page, m.pending, m.message, m.selection = [], 'home', None, '', 0
                m.refresh()
                self.resume_ms = 0
                self._begin(stream, item, active)
                self._player_env()
            self.revision += 1
            print('WEB_WATCH KIND=' + ('LIVE' if match else 'RECORDING'), flush=True)
            return 'Playing on the TV'

    def web_stop(self):
        """Stop whatever is playing and go back to the menu."""
        with self.lock:
            return self._web_stop_locked()

    def _web_stop_locked(self):
        if self.pending is None:
            return False
        self.web_transport = []
        self.next_play, self.after_play = None, None
        self.overlay = False
        self._clear_digits()
        self._clear_pick()
        self.interrupt.set()
        self.revision += 1
        print('WEB_STOP', flush=True)
        return True

    def finish_playback(self, preserve_viewing=False):
        self.subtitles.stop()
        with self.lock:
            self.web_transport = []
            self.recording_transport = None
            try:
                self._save_position()
            except Exception as exc:   # never block the return to the menu
                print('POSITION_SAVE_ERROR', type(exc).__name__, flush=True)
            PLAYER_EXTRA_ENV.clear()
            self.pending = None
            self.playing = None
            unmute_error = ''
            if self.volume_unmute_pending:
                try:
                    self._unmute_volume_test()
                except ValueError as exc:
                    unmute_error = str(exc)
            self.overlay = False
            self.interrupt.clear()
            self.live_return.clear()
            self.revision += 1
            if self.next_play is not None and not self.standby:
                stream, item, active = (tuple(self.next_play) + (False,))[:3]
                self.next_play = None
                self._begin(stream, item, active)   # channel change: straight to the next one
                self._player_env()
                if self.volume_test and self.volume_test.get('state') == 'listening':
                    self.volume_unmute_pending = True
                return
            self.next_play = None
            if not self.standby and not self.resume_due and not preserve_viewing:
                self._remember_viewing(live=False)
            if self.volume_test and self.volume_test.get('state') in ('confirmed', 'error'):
                self.menu.message = ('Buttons confirmed, shall I update the configuration?' if self.volume_test['state'] == 'confirmed'
                                     else VOLUME_TEST_ERROR)
            else:
                self.menu.message = '' if self.standby else 'Playback finished'
            if unmute_error:
                self.menu.message = unmute_error
            if self.after_play == 'guide' and not self.standby:
                try:
                    self._open_guide()
                except Exception as exc:
                    print('GUIDE_OPEN_ERROR', type(exc).__name__, flush=True)
            self.after_play = None
            self.wake.clear()

    def log_key(self, code, key):
        # Records the JavaScript key values the STB remote produces (first-run discovery).
        with self.lock:
            self.menu_activity = time.monotonic()
            if self.key_logs >= 200:
                return
            self.key_logs += 1
        print('HTML_KEY CODE=' + str(int(code)) + ' KEY=' + re.sub(r'[^A-Za-z0-9_]', '', str(key))[:24],
              flush=True)


class MenuServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, controller, page, port=PORT):
        self.controller, self.page = controller, page
        super().__init__(('127.0.0.1', port), MenuHandler)
        self.hosts = {f'127.0.0.1:{self.server_address[1]}', f'localhost:{self.server_address[1]}'}


class MenuHandler(http.server.BaseHTTPRequestHandler):
    server_version = 'StbMenu'
    sys_version = ''

    def log_message(self, *args):
        pass

    def send(self, status, body, kind='application/json', cache=False):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'max-age=3600' if cache else 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if kind.startswith('text/html'):
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self' 'unsafe-inline'; "
                             "style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self'; "
                             "connect-src 'self'")
        self.end_headers()
        self.wfile.write(data)

    def allowed(self, post):
        # Host check defeats DNS rebinding; the custom header forces a CORS preflight
        # that this server never answers, so other origins cannot issue commands.
        if self.headers.get('Host') not in self.server.hosts:
            self.send(403, {'error': 'host'}); return False
        if post and not secrets.compare_digest(self.headers.get('X-Menu-Token', ''),
                                               self.server.controller.token):
            self.send(403, {'error': 'token'}); return False
        return True

    def do_GET(self):
        if not self.allowed(False):
            return
        if self.path == '/':
            page = themed_page(self.server.page, self.server.controller.themes)
            page = page.replace('__MENU_TOKEN__', self.server.controller.token)
            self.send(200, page.encode(), 'text/html; charset=utf-8')
        elif self.path.startswith('/theme.css'):
            self.send(200, theme_css(self.server.controller.themes).encode(), 'text/css; charset=utf-8')
        elif THEME_FILE.match(self.path):
            themes = self.server.controller.themes
            found = themes.asset(THEME_FILE.match(self.path).group(1)) if themes else None
            if found: self.send(200, found[0], found[1])
            else: self.send(404, {'error': 'missing'})
        elif self.path == '/phoenix.png' and theme_logo(self.server.controller.themes):
            self.send(200, *theme_logo(self.server.controller.themes))
        elif self.path == '/api/view':
            self.send(200, self.server.controller.view())
        elif self.path == '/api/remote':
            self.send(200, {'keys': self.server.controller.remote_wait()})
        elif self.path.startswith('/api/subtitle.png?'):
            frame = self.server.controller.subtitles.frame
            if frame: self.send(200, frame, 'image/png')
            else: self.send(404, {'error':'no subtitle frame'})
        elif self.path.startswith('/api/epg?'):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                start = int(query.get('start', ['0'])[0])
            except ValueError:
                self.send(400, {'error': 'bad request'}); return
            try:
                self.send(200, self.server.controller.guide.window(start))
            except Exception as exc:
                print('GUIDE_ERROR', type(exc).__name__, flush=True)
                self.send(502, {'error': 'guide unavailable'})
        elif self.path.startswith('/api/art?'):
            self.send(200, {'picture': guide_art(self.server.controller, self.path)})
        elif ART_PATH.match(self.path):
            web = getattr(self.server.controller, 'web', None)
            try:
                data, kind = web.artwork.image(*ART_PATH.match(self.path).groups())
            except (AttributeError, OSError, ValueError):
                self.send(404, {'error': 'no picture'})
            else:
                self.send(200, data, kind)
        elif self.path in ASSETS:
            name, kind = ASSETS[self.path]
            try:
                data = Path(__file__).with_name(name).read_bytes()
            except OSError:
                self.send(404, {'error': 'missing'})
            else:
                if name in ('guide.css', 'guide.js'):
                    data = themed_text(data.decode('utf-8-sig'), self.server.controller.themes).encode()
                self.send(200, data, kind)
        elif IMG_PATH.match(self.path):
            try:
                data, kind = self.server.controller.guide.image_bytes(IMG_PATH.match(self.path).group(1))
            except Exception:
                self.send(404, {'error': 'no image'})   # page falls back to text
            else:
                self.send(200, data, kind, cache=True)
        elif self.path in FONTS:
            try:
                data = (FONT_DIR/FONTS[self.path]).read_bytes()
            except OSError:
                self.send(404, {'error': 'font missing'})  # page falls back to system fonts
            else:
                self.send(200, data, 'font/ttf')
        else:
            self.send(404, {'error': 'not found'})

    def do_POST(self):
        if not self.allowed(True):
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 1024:
                raise ValueError('length')
            body = json.loads(self.rfile.read(length))
            if self.path == '/api/command':
                self.send(200, self.server.controller.command(int(body['revision']), str(body['command'])))
            elif self.path == '/api/guide':
                self.send(200, self.server.controller.guide_select(
                    int(body['revision']), str(body['channel']), int(body['event'])))
            elif self.path == '/api/key':
                self.server.controller.log_key(body.get('code', 0), body.get('key', ''))
                self.send(200, {'ok': True})
            elif self.path == '/api/live-pause':
                self.send(200, {'ok': self.server.controller.live_pause(str(body.get('action', 'pause')))})
            elif self.path == '/api/player-key':
                self.send(200, {'ok': self.server.controller.player_key(int(body['revision']),str(body['key']))})
            elif self.path == '/api/subtitle':
                self.send(200, self.server.controller.subtitle_key())
            elif self.path == '/api/live-stop':
                self.send(200, {'ok': self.server.controller.live_exit()})
            elif self.path == '/api/live-key':
                self.send(200, self.server.controller.live_key(str(body['key'])))
            elif self.path == '/api/guide-key':
                self.send(200, self.server.controller.guide_key())
            elif self.path == '/api/menu-key':
                self.send(200, self.server.controller.menu_key())
            elif self.path == '/api/delete-key':
                self.send(200, self.server.controller.delete_key(int(body['revision'])))
            elif self.path == '/api/power':
                self.send(200, self.server.controller.power())
            elif self.path == '/api/guide-record':
                self.send(200, self.server.controller.guide_record(
                    int(body['revision']), str(body['channel']), int(body['event'])))
            else:
                self.send(404, {'error': 'not found'})
        except (ValueError, KeyError, TypeError):
            self.send(400, {'error': 'bad request'})


def stop_group(process, grace=5):
    """Stop a process started with start_new_session=True, including its children."""
    if process is None:
        return None
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            continue
    return process.wait(timeout=5)


class PlaybackStop:
    """Startup waits must respond to a new channel as well as application shutdown."""
    def __init__(self, *events):
        self.events = events

    def is_set(self):
        return any(event.is_set() for event in self.events)

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        while not self.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                break
            self.events[0].wait(min(left, .05))
        return self.is_set()


class Runner:
    """Owns the screen. With overlay=True Chromium stays up (transparent) above the vendor
    player; otherwise Chromium is stopped for playback and relaunched afterwards."""

    def __init__(self, controller, launch_browser, launch_player, stop, proxy_tokens,
                 stop_browser=stop_group, stop_player=native.terminate, settle=1.0, overlay=False,
                 status_file=None, timeshift=None, launch_index=None, index_dir=None):
        self.c, self.launch_browser, self.launch_player = controller, launch_browser, launch_player
        self.stop, self.tokens = stop, proxy_tokens
        self.play_stop = PlaybackStop(stop, controller.interrupt)
        self.stop_browser, self.stop_player, self.settle = stop_browser, stop_player, settle
        self.overlay, self.status_file = overlay, status_file
        self.timeshift = timeshift                     # live TV pause buffer, or None
        self.launch_index = launch_index or follow_index
        self.index_dir = index_dir
        self.browser = None
        self.buffer_retry_at = 0.0
        self.last_live_stream = None

    def _background_buffer(self):
        """Keep capture independent of the screen and the recording player."""
        ts = self.timeshift
        if ts is None or not isinstance(ts, Timeshift):
            return
        settings = self.c.menu.viewing
        if self.c.scan_requested or self.c.setup is not None and self.c.setup.view() is not None:
            return
        ts.configure(settings)
        watching = bool((self.c.playing or {}).get('live')) and not self.c.standby
        if watching:
            return  # The live playback path owns tuning and decoder switches.
        if not settings.continuous_buffer:
            if ts.writer is not None:
                ts.stop()
            self.buffer_retry_at = 0.0
            return
        channel = settings.data.get('channel')
        if not isinstance(channel, str) or not native.UUID.fullmatch(channel):
            return
        stream = '/stream/channel/' + channel + '?profile=pass'
        if ts.running(stream) or time.monotonic() < self.buffer_retry_at:
            return
        self.buffer_retry_at = time.monotonic() + 30
        source = live_tuner_url(ts.api, stream)
        if source:
            source = source.replace('/live/', '/buffer/', 1)
        if ts.begin(stream, source=source, background=True):
            print('TIMESHIFT_BACKGROUND CHANNEL=' + channel, flush=True)

    def play(self, stream, active, local=None):
        self._handoff_surface = None
        self.c.live_shared_window = False
        changing_channel = stream.startswith('/stream/') and (
            self.last_live_stream is not None and self.last_live_stream != stream or
            isinstance(self.timeshift, Timeshift) and self.timeshift.stream is not None
            and self.timeshift.stream != stream)
        if stream.startswith('/stream/'):
            self.last_live_stream = stream
        if isinstance(self.timeshift, Timeshift):
            self.timeshift.configure(self.c.menu.viewing)
        if not stream.startswith('/stream/'):
            self._background_buffer()
        if not self.overlay:
            status = self.stop_browser(self.browser)
            self.browser = None
            print('MENU_HANDOVER_EXIT STATUS=' + str(status), flush=True)
            self.stop.wait(self.settle)  # let nxserver release the browser's graphics/IR clients
        if self.status_file is not None:
            try:
                self.status_file.unlink()   # never show the previous programme's position
            except OSError:
                pass
        token = '/' + secrets.token_hex(24) + '.ts'  # player may pick its input handler by suffix
        player = growing = grown_nav = None
        recording_stack = contextlib.ExitStack()
        self._recording_focus = None
        startup_error = None
        live = False
        PLAYER_AUDIO[:] = []
        try:
            if stream.startswith('/dvrfile/'):
                supported = self._recording_transport_available()
                with self.c.lock:
                    self.c.recording_transport = supported
                if supported:
                    self._recording_focus = recording_stack.enter_context(LiveMenuFocus(self.c, ROOT/'tmp'))
            if local:
                PLAYER_AUDIO[:] = file_audio_args(RECORDINGS/local[0][len(CHROOT_RECORDINGS) + 1:])
            if local and len(local) > 2:
                # Recording in progress: index it as it grows, play it with -timeshift.
                grown_nav = Path(self.index_dir or INDEX_DIR)/local[1].rsplit('/', 1)[-1]
                try:
                    grown_nav.unlink()
                except OSError:
                    pass
                growing = self.launch_index(local[0], local[1])
                source_path = RECORDINGS/local[0][len(CHROOT_RECORDINGS) + 1:]
                ok = wait_for_recording_index(grown_nav, growing, source_path, self.play_stop, 60)
                print('PLAYBACK_GROWING_INDEX=' + str(int(ok)), flush=True)
                if not ok:
                    if not self.play_stop.is_set():
                        startup_error = 'The recording index is not ready. Please try playback again shortly.'
                    return _Finished()
                player = self._launch(local[0], active, local[1])
            elif local:
                player = self._launch(local[0], False, local[1])
            else:
                buffered = None
                mode = tuning('live-start', 'tuner')
                if getattr(self.timeshift, 'mapped', False):
                    mode = 'tuner'
                if changing_channel:
                    mode = 'tuner'   # a new channel supersedes even an explicit buffered startup
                if self.timeshift is not None and stream.startswith('/stream/') and mode == 'tuner':
                    player = self._live_tuner(stream)
                    live = player is not None
                if live:
                    pass
                elif (self.timeshift is not None and stream.startswith('/stream/') and LIVE_DIRECT
                        and mode in ('tuner', 'relay') and not self.play_stop.is_set()):
                    player = self._live_direct(stream, token)
                    live = player is not None
                if live:
                    pass
                elif (self.timeshift is not None and stream.startswith('/stream/') and mode == 'buffer'
                      and not self.play_stop.is_set()):
                    try:
                        self.timeshift.lead_seconds = float(tuning('live-lead', str(TIMESHIFT_LEAD)))
                    except ValueError:
                        self.timeshift.lead_seconds = TIMESHIFT_LEAD
                    buffered = self.timeshift.start(stream, self.play_stop)
                if live:
                    pass
                elif buffered:
                    # Live TV from the on-disk pause buffer: pause/rewind/FF via its growing index.
                    live = True
                    PLAYER_AUDIO[:] = audio_args(getattr(self.timeshift, 'streams', []))
                    player = self._launch(buffered[0], True, buffered[1])
                elif not self.play_stop.is_set():
                    self.tokens[token] = stream
                    launch = self._launch if stream.startswith('/dvrfile/') else self.launch_player
                    player = launch('http://127.0.0.1:9992' + token, active)
            print('PLAYBACK_GROWING_RECORDING=' + str(int(active)) + ' LOCAL_INDEX=' + str(int(bool(local))) +
                  ' TIMESHIFT=' + str(int(live)) + ' AUDIO=' + (' '.join(PLAYER_AUDIO) or 'probe'), flush=True)
            while (player is not None and player.poll() is None and not self.stop.wait(0.2)
                   and not self.c.interrupt.is_set()):
                self.c.service_web_transport()
                self.c.maintenance()
                self._background_buffer()
        finally:
            self._stop_player(player)
            if getattr(self, '_current', None) is not None and self._current is not player:
                self._stop_player(self._current)
            self._current = None
            recording_stack.close()
            self._recording_focus = None
            self.c.live_shared_window = False   # All borrowers have exited before capture teardown.
            if getattr(self.c, 'volume_unmute_pending', False):
                # Retire the live IR receiver before clearing its last persisted Mute press.
                manager_decode(False)
            self.c.live_mode = None
            self.c.live_frozen = None
            self.c.live_source = None
            self.c.live_switch.clear()
            self.c.live_stop.clear()
            self.tokens.pop(token, None)
            PLAYER_AUDIO[:] = []
            if growing is not None:
                stop_group(growing, grace=2)
            if grown_nav is not None:
                try:
                    grown_nav.unlink()
                except OSError:
                    pass
            if self.timeshift is not None and stream.startswith("/stream/"):
                keep = self.c.menu.viewing.continuous_buffer and not self.stop.is_set()
                if self.c.next_play is not None and self.c.next_play[0].startswith('/stream/'):
                    keep = False   # a replacement channel invalidates this capture even in 24/7 mode
                if keep:
                    if getattr(self.timeshift, 'source', None):
                        manager_decode(False)
                else:
                    self.timeshift.stop()
            print('PLAYBACK_EXIT STATUS=' + str(player.returncode if player else 'none'), flush=True)
            self.c.finish_playback(preserve_viewing=self.stop.is_set())
            if startup_error:
                with self.c.lock:
                    if self.c.pending is None:
                        self.c.menu.message = startup_error
                        self.c.revision += 1

    def _stop_player(self, player):
        replacement = self.c.next_play
        if (replacement is not None and replacement[0].startswith('/stream/')
                and self.stop_player is native.terminate):
            native.terminate(player, grace=1)
        else:
            self.stop_player(player)
        if player is not None and player is getattr(self, '_mapped_player', None):
            stack, self._mapped_stack = self._mapped_stack, None
            self._mapped_player = None
            stack.close()
            with self.c.lock:
                shared = self.c.live_shared_window
                self.c.live_shared_window = False
            if shared and self.c.interrupt.is_set() and isinstance(self.timeshift,Timeshift):
                self.timeshift.cancel()

    def _recording_transport_available(self):
        """Old/vendor players can still play; only advertise commands they understand."""
        if player_program() != 'phoenix':
            return False
        features = getattr(self, '_recording_features', None)
        if features is None:
            try:
                probe = subprocess.run(['chroot', str(ROOT), '/lib/ld-linux-armhf.so.3',
                    '--library-path', '/opt/playback-test/lib:/lib', PHOENIX_PLAYER, '--features'],
                    capture_output=True, text=True, timeout=3,
                    env={k:v for k,v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')})
                if probe.returncode:
                    return False
                features = self._recording_features = set(probe.stdout.split())
            except (OSError, subprocess.TimeoutExpired):
                return False
        return {'live-menu-focus-v1', 'web-remote-v1'} <= features

    def _launch(self, *args):
        if getattr(self, 'play_stop', None) is not None and self.play_stop.is_set():
            return _Finished()
        ts = self.timeshift
        if hasattr(self, 'c') and args and args[0].startswith('/'):
            self.c.subtitle_path = str(ROOT) + args[0]
            try:
                with open(self.c.subtitle_path,'rb') as f:self.c.subtitle_tracks=stream_pids(f.read(2<<20))
            except OSError:self.c.subtitle_tracks=[]
        metadata = ts.playback_env() if (isinstance(ts, Timeshift) and args and
                                        args[0] == getattr(ts, 'chroot_dir', CHROOT_TIMESHIFT) + '/live.ts') else {}
        focus = getattr(self, '_recording_focus', None)
        if focus is not None:
            metadata.update(PLAYER_MENU_FILE='/tmp/'+focus.path.name,
                            PLAYER_KEYS_FILE='/tmp/'+focus.keys.name)
        PLAYER_EXTRA_ENV.update(metadata)
        try:
            if getattr(self, 'play_stop', None) is not None and self.play_stop.is_set():
                return _Finished()
            self._current = self.launch_player(*args)
        finally:
            for key in metadata:
                PLAYER_EXTRA_ENV.pop(key, None)
        return self._current

    def _relay(self, stream, token):
        self.tokens[token] = stream
        self.c.live_mode = 'relay'
        self.c.live_source = 'relay'
        return self._launch('http://127.0.0.1:9992' + token, False)

    def _thaw(self, why):
        """Back to the running live picture from a frozen one (Pause at live)."""
        c = self.c
        answer = manager_freeze(False)
        if not answer or answer.get('frozen') != 0:
            return False
        with c.lock:
            c.live_mode, c.live_frozen = 'relay', None
            c.live_navigation = []
            c.live_switch.clear()
        print('LIVE_THAW ' + why, flush=True)
        return True

    def _buffer_player(self, start, pts, paused, audio, navigation=()):
        """Start the player on the pause buffer at `start` ms. With the PTS of the picture that
        was on screen it starts on exactly that picture; paused, it stops there."""
        c = self.c
        if self.status_file is not None:
            try:
                self.status_file.unlink()
            except OSError:
                pass
        original = start
        rate, level = (0 if paused else 1000), 0
        for action in navigation:
            if action in ('left', 'right'):
                start += -30000 if action == 'left' else 30000
                if rate: rate, level = 1000, 0
            else:
                direction = -1 if action == 'rewind' else 1
                level = direction * (min(6, abs(level)+1) if level*direction > 0 else 1)
                rate = direction * (2, 5, 10, 20, 50, 80)[abs(level)-1] * 1000
                paused = False
        start = max(0, start)
        if getattr(self.timeshift, 'mapped', False):
            runtime = self.timeshift.map_runtime
            mapping = self.timeshift.mapped_buffer
            if mapping is None or self.play_stop.is_set():
                return _Finished()
            try:
                plan = mapping.plan(target_pts45=pts) if pts is not None and not navigation else mapping.plan(target_ms=start)
                if not getattr(self, '_mapped_feature', False):
                    probe = subprocess.run(['chroot',str(ROOT),'/lib/ld-linux-armhf.so.3',
                        '--library-path','/opt/playback-test/lib:/lib',PHOENIX_PLAYER,'--features'],
                        capture_output=True,text=True,timeout=3,
                        env={k:v for k,v in os.environ.items() if k not in ('LD_PRELOAD','LD_LIBRARY_PATH')})
                    if probe.returncode or not {'mapped-stream-v4', 'live-menu-focus-v1', 'web-remote-v1'} <= set(probe.stdout.split()):
                        raise RuntimeError('The live buffer player version does not match')
                    self._mapped_features = set(probe.stdout.split())
                    self._mapped_feature = True
                shared = getattr(self,'_handoff_surface',None)
                if shared is not None and 'shared-live-window-v1' not in getattr(self,'_mapped_features',set()):
                    raise RuntimeError('The live handoff player version does not match')
                stack = contextlib.ExitStack()
                try:
                    bounds = stack.enter_context(runtime.LiveBounds(mapping,plan,ROOT/'tmp'))
                    relay = stack.enter_context(runtime.GrowingRelay(mapping,plan))
                    focus = stack.enter_context(LiveMenuFocus(c,ROOT/'tmp'))
                    env = {'PLAYER_STREAMED_TIMESHIFT':'1','PLAYER_STREAM_LIVE':'1',
                           'PLAYER_MENU_FILE':'/tmp/'+focus.path.name,
                           'PLAYER_KEYS_FILE':'/tmp/'+focus.keys.name,
                           'PLAYER_START_MS':str(plan.target_ms),'PLAYER_START_PTS':str(plan.target_pts),
                           'PLAYER_STREAM_ANCHOR_MS':str(plan.anchor_ms),'PLAYER_STREAM_ANCHOR_PTS':str(plan.anchor_pts),
                           'PLAYER_STREAM_FIRST_MS':str(plan.first_ms),'PLAYER_STREAM_LAST_MS':str(plan.last_ms),
                           'PLAYER_STREAM_EDGE_MS':str(plan.edge_ms),'PLAYER_INITIAL_RATE':str(rate),
                           'PLAYER_NAVIGATED':str(int(bool(navigation))),**bounds.env}
                    if paused:env['PLAYER_PAUSE_AFTER_START']='1'
                    if shared is not None:env['PLAYER_SHARED_SURFACE_CLIENT']=str(shared)
                    previous = dict(PLAYER_EXTRA_ENV)
                    try:
                        PLAYER_EXTRA_ENV.update(env)
                        player = self._launch(relay.url,False)
                    finally:
                        PLAYER_EXTRA_ENV.clear();PLAYER_EXTRA_ENV.update(previous)
                    if self.play_stop.is_set():
                        self.stop_player(player);stack.close();return _Finished()
                    self._mapped_stack,self._mapped_player = stack,player
                    self.c.live_source = 'mapped'
                    print('LIVE_MAPPED TARGET_MS='+str(plan.target_ms)+' EDGE_MS='+str(plan.edge_ms),flush=True)
                    return player
                except BaseException:
                    stack.close()
                    raise
            except (runtime.BufferError,RuntimeError,OSError,subprocess.TimeoutExpired) as exc:
                print('LIVE_MAPPED_UNAVAILABLE '+type(exc).__name__,flush=True)
                failed = _Finished();failed.returncode = 1
                return failed
        if navigation:
            pts = (pts + (start-original)*45) & 0xffffffff if pts and start else 0
            if abs(rate) > 1000: pts = 0
            PLAYER_EXTRA_ENV['PLAYER_NAVIGATED'] = '1'
            if abs(rate) > 1000: PLAYER_EXTRA_ENV['PLAYER_INITIAL_RATE'] = str(rate)
            print('LIVE_NAVIGATION ACTIONS=' + ','.join(navigation) + ' REQUEST_MS=' + str(original) +
                  ' TARGET_MS=' + str(start) + ' RATE=' + str(rate), flush=True)
        PLAYER_EXTRA_ENV['PLAYER_START_MS'] = str(start)
        if pts:
            PLAYER_EXTRA_ENV['PLAYER_START_PTS'] = str(pts)
        if paused:
            PLAYER_EXTRA_ENV['PLAYER_START_PAUSED'] = '1'
            # Play, then pause once a picture is up (-startPaused showed black).
            PLAYER_EXTRA_ENV['PLAYER_PAUSE_AFTER_START'] = '1'
            if c.volume_test and c.volume_test.get('state') == 'listening':
                PLAYER_EXTRA_ENV.pop('PLAYER_PAUSE_AFTER_START', None)
                PLAYER_EXTRA_ENV['PLAYER_START_PAUSED'] = '0'
        PLAYER_AUDIO[:] = audio
        try:
            return self._launch(self.timeshift.chroot_dir + '/live.ts', True, self.timeshift.chroot_dir + '/live.nav')
        finally:
            PLAYER_AUDIO[:] = audio
            for key in ('PLAYER_START_MS', 'PLAYER_START_PTS', 'PLAYER_START_PAUSED', 'PLAYER_PAUSE_AFTER_START', 'PLAYER_INITIAL_RATE', 'PLAYER_NAVIGATED'):
                PLAYER_EXTRA_ENV.pop(key, None)

    def _live_tuner(self, stream):
        """Live TV on the dedicated live tuner: the tuner manager decodes the channel straight
        to the screen (tuner 4) and streams the same service, which becomes the pause buffer.
        Pause/Left freezes the tuner's picture where it is (the buffer keeps growing); Play then
        hands over to the player on the buffer, starting on that very picture, or carries on
        live after a pause shorter than live_min_lag(). Navigation hands over with its
        requested position/speed, preserving pause for Left/Right on a frozen picture.
        Without the freeze, Pause hands over at once (manager decoders off, player on, paused).
        Playing back within LIVE_RETURN_MS of live switches back to the tuner. Returns the
        last player (or a finished stand-in), or None when the live tuner is unavailable."""
        ts, c = self.timeshift, self.c
        source = live_tuner_url(ts.api, stream)
        retained = isinstance(ts, Timeshift) and ts.running(stream)
        if source is None or not ts.begin(stream, source=source):
            return None
        deadline = time.monotonic() + 8
        while ts.written < 188 * 64 and time.monotonic() < deadline and not self.play_stop.is_set():
            if ts.writer is None or not ts.writer.is_alive():
                break
            self.play_stop.wait(0.1)
        if ts.written < 188 * 64:
            print('LIVE_TUNER_UNAVAILABLE BYTES=' + str(ts.written), flush=True)
            ts.stop()
            return None
        if retained:
            manager_decode(True)  # The background session is now open; its startup cannot undo this.
        full = audio_args(ts.wait_streams(self.play_stop, 3))
        if self.play_stop.is_set():
            return _Finished()
        c.subtitle_path = str(ts.folder/'live.ts') if isinstance(ts, Timeshift) else None
        c.live_switch.clear()
        c.live_stop.clear()
        c.live_mode, c.live_source = 'relay', 'tuner'
        print('LIVE_TUNER SOURCE=' + source.rsplit('/live/', 1)[-1], flush=True)
        player, near, was_paused, resumed, navigated = None, 0, False, False, False
        decoding = True
        while not self.stop.wait(0.2):
            c.service_web_transport()
            c.maintenance()
            if ts.writer is None or not ts.writer.is_alive():
                print('LIVE_TUNER_STREAM_ENDED', flush=True)
                break
            if c.interrupt.is_set():
                break   # channel change or standby
            if c.live_mode == 'frozen':
                frozen = c.live_frozen or {'pos': 0, 'pts': 0}
                if c.live_return.is_set() or c.overlay or c.live_stop.is_set():
                    # Menu/Guide/Back over the frozen picture: live TV runs on behind them.
                    c.live_return.clear()
                    self._thaw('MENU')
                    continue
                if not c.live_switch.is_set():
                    continue
                action = c.live_action
                lag = ts.position_ms() - frozen['pos']
                if action == 'play' and lag < live_min_lag() and not getattr(ts,'mapped',False):
                    if self._thaw('SHORT_PAUSE LAG_MS=' + str(lag)):
                        c.live_switch.clear()
                    continue
                if not ts.index_ready() or frozen['pos'] <= 0 and not getattr(ts,'mapped',False):
                    continue   # buffer index not there yet: hand over as soon as it is
                if getattr(ts,'mapped',False) and action == 'play' and not c.live_navigation:
                    if not ts.resume_ready(frozen['pts']):
                        continue
                answer = self._hold_live_picture()
                if not answer or answer.get('decoding') != 0:
                    continue   # the live decoder still owns the picture; retry the handover
                with c.lock:
                    action = c.live_action
                    navigation = tuple(c.live_navigation)
                    c.live_navigation = []
                    c.live_switch.clear()
                    c.live_mode = 'buffer'
                decoding = False
                paused = frozen.get('paused', True) if navigation else action != 'play'
                player = self._buffer_player(frozen['pos'], frozen['pts'], paused, full, navigation)
                c.live_mode, c.live_frozen, near = 'buffer', None, 0
                was_paused, resumed, navigated = False, action == 'play', bool(navigation)
                c.live_return.clear()
                print('LIVE_SWITCH TO=BUFFER FROM=FROZEN START_MS=' + str(frozen['pos']) + ' PTS=' +
                      str(frozen['pts']) + ' PLAY=' + str(int(action == 'play')), flush=True)
            elif c.live_mode == 'relay':
                visible = not c.overlay or (c.menu.viewing.menu_overlay and not c.menu_hidden)
                if visible != decoding:
                    manager_decode(visible)
                    decoding = visible
                if c.live_stop.is_set():
                    c.live_stop.clear()
                    c.live_exit()
                if not c.live_switch.is_set():
                    continue
                start = max(0 if getattr(ts,'mapped',False) else 1,
                            ts.position_ms(c.live_switch_at) - (0 if getattr(ts,'mapped',False) else LIVE_SWITCH_BACK_MS))
                if not getattr(ts,'mapped',False) and (not ts.index_ready() or ts.position_ms() <= 0):
                    continue   # do not freeze without a usable buffer position to resume from
                if decoding and tuning('live-freeze', '1') != '0':
                    # Pause holds the live picture where it is: instant, nothing goes black,
                    # and the tuner keeps filling the buffer. The player starts only on Play.
                    answer = manager_freeze(True)
                    if answer and answer.get('frozen'):
                        with c.lock:
                            if not c.live_navigation: c.live_switch.clear()
                            c.live_frozen = {'pos': start, 'pts': int(answer.get('pts') or 0),
                                             'paused': not bool(c.live_navigation)}
                            c.live_mode = 'frozen'
                        print('LIVE_FROZEN POS_MS=' + str(start) + ' PTS=' + str(c.live_frozen['pts']), flush=True)
                        continue
                if not ts.index_ready() or start <= 0:
                    continue
                answer = self._hold_live_picture()
                if not answer or answer.get('decoding') != 0: continue
                with c.lock:
                    navigation = tuple(c.live_navigation)
                    c.live_navigation = []
                    c.live_switch.clear()
                    c.live_mode = 'buffer'
                decoding = False
                pts = int(answer.get('pts') or 0)
                player = self._buffer_player(start, pts, not bool(navigation), full, navigation)
                c.live_mode, near, was_paused, resumed, navigated = 'buffer', 0, False, False, bool(navigation)
                c.live_return.clear()
                print('LIVE_SWITCH TO=BUFFER START_MS=' + str(start), flush=True)
            else:
                if player.poll() is not None:
                    if getattr(ts,'mapped',False):self._stop_player(player)
                    if player.returncode != 0:
                        manager_decode(True)
                        decoding = True
                        player = None
                        c.live_mode, c.live_frozen = 'relay', None
                        c.live_source = 'tuner'
                        c.notice, c.notice_until = 'Buffer is not ready yet. Please try rewind again shortly.', time.time()+5
                        print('LIVE_BUFFER_RECOVERY TO=TUNER', flush=True)
                        continue
                    # Return to menus without releasing the tuner or growing buffer.
                    player = None
                    c.live_mode = 'relay'
                    c.live_source = 'tuner'
                    c.live_exit()
                    continue
                st = read_player_status(self.status_file) if self.status_file is not None else None
                if getattr(ts,'mapped',False):
                    if c.live_return.is_set():
                        c.live_return.clear();self._stop_player(player);player = None
                        manager_decode(True);decoding = True;c.live_mode,c.live_source = 'relay','tuner'
                    continue   # The mapped player owns catch-up, buffering and speed controls.
                lag = ts.position_ms() - st.get('pos', 0) if st else None
                navigated = navigated or bool(st and st.get('navigated'))
                go_live = False
                if st and st.get('state') == 2:
                    was_paused, resumed = True, False
                elif st and not st.get('seeking') and was_paused and not resumed and st.get('state') == 1 and st.get('rate', 1000) == 1000:
                    # Play after a pause. The buffer only plays smoothly about 10 s or more
                    # behind live (13 Nov 2026), so a short pause resumes at live instead.
                    resumed = True
                    go_live = not navigated and lag is not None and lag < live_min_lag()
                if c.live_return.is_set():
                    c.live_return.clear()
                    go_live = True   # Menu/Guide pressed: the menu is drawn over live TV
                fast = bool(st) and st.get('rate', 1000) > 1000
                # Otherwise back to live only when FF reaches the live edge (or playback
                # drifts within 2.5 s of it after an ordinary pause/resume).
                close = lag is not None and lag < (LIVE_RETURN_MS if fast else 2500)
                near = near + 1 if st and not st.get('seeking') and st.get('state') == 1 and close and (fast or was_paused and not navigated and st.get('rate', 1000) == 1000) else 0
                if go_live or near >= 3:
                    self.stop_player(player)
                    player = None
                    manager_decode(True)
                    decoding = True
                    c.live_mode, near = 'relay', 0
                    print('LIVE_SWITCH TO=TUNER', flush=True)
        if player is None:
            player = _Finished()
        return player

    def _hold_live_picture(self):
        self._handoff_surface = None
        if getattr(self.timeshift,'mapped',False):
            answer = manager_hold()
            if answer and answer.get('decoding') == 0 and answer.get('held') == 1:
                surface = answer.get('surface')
                if type(surface) is int and 0 <= surface <= 65535:
                    self._handoff_surface = surface
                    with self.c.lock:self.c.live_shared_window = True
                    return answer
        return manager_decode(False)   # Older managers keep the previous working handoff.

    def _live_direct(self, stream, token):
        """Instant live TV, as the stock UI: watch the live feed through the relay while
        the pause buffer records alongside. Pause/Left (reported by the page) switches to
        the buffer, paused where it was pressed; catching up to within LIVE_RETURN_MS of
        live while playing switches back to the live feed. Returns the last player, or None
        when the buffer could not start (the caller then uses the old paths)."""
        ts, c = self.timeshift, self.c
        if not ts.begin(stream):
            return None
        full = audio_args(ts.wait_streams(self.play_stop, 3))
        if self.play_stop.is_set():
            return _Finished()
        c.subtitle_path = str(ts.folder/'live.ts') if isinstance(ts, Timeshift) else None
        relay_audio = relay_audio_args(full) + relay_options()
        PLAYER_AUDIO[:] = relay_audio
        c.live_switch.clear()
        player = self._relay(stream, token)
        print('LIVE_DIRECT AUDIO=' + (' '.join(PLAYER_AUDIO) or 'probe'), flush=True)
        near, was_paused, resumed, navigated = 0, False, False, False
        while not self.stop.wait(0.2) and not c.interrupt.is_set():
            c.service_web_transport()
            c.maintenance()
            if c.interrupt.is_set():
                break
            if c.live_mode == 'relay' and c.overlay and (not c.menu.viewing.menu_overlay or c.menu_hidden):
                if player is not None:
                    self.stop_player(player)
                    player = None
                continue
            if player is None:
                PLAYER_AUDIO[:] = relay_audio
                player = self._relay(stream, token)
            if player.poll() is not None:
                if getattr(ts,'mapped',False):self._stop_player(player)
                if player.returncode != 0:
                    break
                PLAYER_AUDIO[:] = relay_audio
                player = None
                c.live_mode = 'relay'
                c.live_exit()
                continue
            if c.live_mode == 'relay' and c.live_switch.is_set():
                start = ts.position_ms(c.live_switch_at) - LIVE_SWITCH_BACK_MS
                if not ts.index_ready() or start <= 0:
                    continue   # buffer index not there yet: switch as soon as it is
                self.stop_player(player)
                self.tokens.pop(token, None)
                if self.status_file is not None:
                    try:
                        self.status_file.unlink()
                    except OSError:
                        pass
                with c.lock:
                    navigation = tuple(c.live_navigation)
                    c.live_navigation = []
                    c.live_switch.clear()
                    c.live_mode = 'buffer'
                player = self._buffer_player(start, None if getattr(ts,'mapped',False) else 0, not bool(navigation), full, navigation)
                c.live_mode, near, was_paused, resumed, navigated = 'buffer', 0, False, False, bool(navigation)
                print('LIVE_SWITCH TO=BUFFER START_MS=' + str(start), flush=True)
            elif c.live_mode == 'buffer':
                st = read_player_status(self.status_file) if self.status_file is not None else None
                if getattr(ts,'mapped',False):
                    if c.live_return.is_set():
                        c.live_return.clear();self._stop_player(player)
                        PLAYER_AUDIO[:] = relay_audio
                        player = self._relay(stream,token)
                    continue
                playing = st and not st.get('seeking') and st.get('state') == 1 and st.get('rate') == 1000
                navigated = navigated or bool(st and st.get('navigated'))
                go_live = False
                if st and st.get('state') == 2:
                    was_paused, resumed = True, False
                elif playing and was_paused and not resumed:
                    resumed = True
                    go_live = not navigated and ts.position_ms() - st.get('pos', 0) < live_min_lag()
                # Only after the viewer has really paused: a buffer that failed to pause must not
                # bounce straight back to live (14 Nov 2026).
                fast = st and st.get('rate', 1000) > 1000
                near = near + 1 if st and not st.get('seeking') and st.get('state') == 1 and (fast or was_paused and playing and not navigated) and ts.position_ms() - st.get('pos', 0) < LIVE_RETURN_MS else 0
                if go_live or near >= 5 or c.live_return.is_set():
                    c.live_return.clear()
                    self.stop_player(player)
                    PLAYER_AUDIO[:] = relay_audio
                    player = self._relay(stream, token)
                    near = 0
                    print('LIVE_SWITCH TO=LIVE', flush=True)
        return player if player is not None else _Finished()

    def run(self):
        crashes = []
        try:
            self.browser = self.launch_browser()
            print('BROWSER_STARTED', flush=True)
            while not self.stop.is_set():
                self.c.wake.wait(0.2)
                self.c.maintenance()
                self._background_buffer()
                pending = self.c.take_playback()
                if pending:
                    self.play(*pending)
                    if self.stop.is_set():
                        break
                    if self.browser is None:
                        self.browser = self.launch_browser()
                        print('BROWSER_STARTED AFTER_PLAYBACK', flush=True)
                elif self.browser.poll() is not None:
                    print('BROWSER_EXIT STATUS=' + str(self.browser.returncode), flush=True)
                    now = time.monotonic()
                    crashes = [t for t in crashes if now - t < 120] + [now]
                    if len(crashes) > 3:
                        raise RuntimeError('Chromium exited repeatedly; inspect log')
                    if self.stop.wait(2):
                        break
                    self.browser = self.launch_browser()
                    print('BROWSER_STARTED AFTER_EXIT', flush=True)
        finally:
            if self.timeshift is not None:
                self.timeshift.stop()
            self.stop_browser(self.browser)
            self.browser = None


def default_route(path='/proc/net/route'):
    """True when some interface has a default route (Ethernet or Wi-Fi)."""
    try:
        lines = Path(path).read_text().splitlines()[1:]
    except OSError:
        return False
    return any(len(f) > 3 and f[1] == '00000000' and int(f[3], 16) & 1 for f in (x.split() for x in lines))


class LedMonitor:
    """Recording LED while Tvheadend records, Internet LED while there is a default route."""

    def __init__(self, stop, api, led, interval=20, route=default_route):
        self.stop, self.api, self.led, self.interval, self.route = stop, api, led, interval, route
        self.state = {}

    def check(self):
        try:
            recording = any(r.get('sched_status') == 'recording' for r in self.api.rows('dvr/entry/grid_upcoming'))
        except Exception:
            recording = self.state.get('recording') == 'on'
        for name, value in (('recording', 'on' if recording else 'off'),
                            ('internet', 'on' if self.route() else 'off')):
            if self.state.get(name) != value:
                self.state[name] = value
                self.led(name, value)

    def run(self):
        self.check()
        while not self.stop.wait(self.interval):
            self.check()


def mount_present(path, table=Path('/proc/self/mountinfo')):
    """Kernel mount entries include same-filesystem bind mounts missed by stat checks."""
    target = os.path.abspath(path)
    try:
        rows = table.read_text(encoding='utf-8').splitlines()
    except OSError as exc:
        raise RuntimeError('Cannot inspect the playback mount table') from exc
    for row in rows:
        fields = row.split()
        if len(fields) < 6:
            continue
        mounted = re.sub(r'\\(040|011|012|134)', lambda m: chr(int(m[1], 8)), fields[4])
        if mounted == target:
            return True
    return False


class ChrootMounts:
    """The same /dev/null, /proc and /dev/shm provisioning the Chromium probe used."""

    def __init__(self, root=ROOT, recordings=RECORDINGS, index=INDEX_DIR, timeshift=None):
        self.root, self.undo = Path(root), []
        self.recordings, self.index = recordings, index
        self.timeshift = TIMESHIFT_DIR if timeshift is None else timeshift

    def setup(self):
        null = self.root/'dev/null'
        if not null.exists() and not null.is_symlink():
            os.mknod(null, stat.S_IFCHR | 0o666, os.stat('/dev/null').st_rdev)
            os.chmod(null, 0o666)
            self.undo.append(('rm', null))
        info = os.lstat(null)
        if not stat.S_ISCHR(info.st_mode) or info.st_rdev != os.stat('/dev/null').st_rdev:
            raise RuntimeError('Unexpected device at ' + str(null))
        for path in (self.root/'proc', self.root/'dev/shm'):
            path.mkdir(parents=True, exist_ok=True)
        if not (self.root/'proc/self/status').exists():
            subprocess.run(['mount', '-t', 'proc', '-o', 'nosuid,nodev,noexec', 'proc',
                            str(self.root/'proc')], check=True)
            self.undo.append(('umount', self.root/'proc'))
        fs = subprocess.run(['stat', '-f', '-c', '%T', str(self.root/'dev/shm')],
                            capture_output=True, text=True, check=True).stdout.strip()
        if fs != 'tmpfs':
            subprocess.run(['mount', '-t', 'tmpfs', '-o', 'size=64m,mode=1777,nosuid,nodev,noexec', 'tmpfs',
                            str(self.root/'dev/shm')], check=True)
            self.undo.append(('umount', self.root/'dev/shm'))
        # Recordings (read-only) and their NAV indexes, for indexed local playback.
        if self.recordings is not None:
            self.index.mkdir(parents=True, exist_ok=True)
            for source, inside, readonly in ((self.recordings, CHROOT_RECORDINGS, True),
                                             (self.index, CHROOT_INDEX, False)):
                target = self.root/inside.lstrip('/')
                target.mkdir(parents=True, exist_ok=True)
                if not source.is_dir() or mount_present(target):
                    continue
                subprocess.run(['mount', '--bind', str(source), str(target)], check=True)
                self.undo.append(('umount', target))
                if readonly:
                    subprocess.run(['mount', '-o', 'remount,bind,ro', str(target)], check=True)
        # Live TV pause buffer (read-write), only when the recording disk is mounted.
        if self.timeshift and self.timeshift.parent.is_dir():
            self.timeshift.mkdir(exist_ok=True)
            target = self.root/CHROOT_TIMESHIFT.lstrip('/')
            target.mkdir(parents=True, exist_ok=True)
            if not mount_present(target):
                subprocess.run(['mount', '--bind', str(self.timeshift), str(target)], check=True)
                self.undo.append(('umount', target))

    def cleanup(self):
        while self.undo:
            action, path = self.undo.pop()
            if action == 'rm':
                path.unlink(missing_ok=True)
            elif subprocess.run(['umount', str(path)]).returncode:
                print('CHROOT_UMOUNT_FAILED ' + str(path), flush=True)


class Indexer:
    """Builds NAV indexes for finished recordings in the background with the vendor
    indexer (mkindex), one at a time at low priority, and never during playback."""

    def __init__(self, stop, controller=None, run_index=None, settle_seconds=180, interval=60):
        self.stop, self.c = stop, controller
        self.run_index = run_index or self.mkindex
        self.settle_seconds, self.interval = settle_seconds, interval
        self.failed = set()

    @staticmethod
    def mkindex(ts, nav_tmp):
        rel = ts.relative_to(RECORDINGS).as_posix()
        return subprocess.run(['nice', '-n', '10', 'chroot', str(ROOT), '/lib/ld-linux-armhf.so.3',
            '--library-path', '/opt/playback-test/lib:/lib', MKINDEX,
            CHROOT_RECORDINGS + '/' + rel, CHROOT_INDEX + '/' + nav_tmp.name],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3600,
            env={k: v for k, v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')})

    def busy(self):
        return self.c is not None and self.c.take_playback() is not None

    def pending(self):
        now = time.time()
        todo = []
        for ts in sorted(RECORDINGS.rglob('*.ts')):
            try:
                st = ts.stat()
                nav = INDEX_DIR/nav_name(ts)
                if now - st.st_mtime < self.settle_seconds or st.st_size < 1 << 20:
                    continue   # probably still recording, or too small to matter
                if (str(ts), st.st_mtime) in self.failed:
                    continue
                if nav.is_file() and nav.stat().st_mtime >= st.st_mtime:
                    continue
                todo.append(ts)
            except (OSError, ValueError):
                continue
        return todo

    def index_one(self, ts):
        nav = INDEX_DIR/nav_name(ts)
        tmp = nav.with_name(nav.name + '.tmp')
        started = time.monotonic()
        try:
            result = self.run_index(ts, tmp)
            ok = result.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0
        except (OSError, subprocess.SubprocessError) as exc:
            ok, result = False, exc
        if ok:
            os.replace(tmp, nav)
            print(f'INDEX_DONE SECONDS={time.monotonic() - started:.0f} NAV={nav.name}', flush=True)
        else:
            tmp.unlink(missing_ok=True)
            self.failed.add((str(ts), ts.stat().st_mtime))
            detail = getattr(result, 'stdout', '') or str(result)
            print('INDEX_FAILED NAV=' + nav.name + ' ' + CONTROL.sub(' ', str(detail))[:200], flush=True)
        return ok

    def run(self):
        if not os.access(str(ROOT) + MKINDEX, os.X_OK):
            print('INDEX_DISABLED mkindex not installed', flush=True)
            return
        while not self.stop.wait(15):
            try:
                for ts in self.pending():
                    if self.stop.is_set():
                        return
                    while self.busy() and not self.stop.wait(5):
                        pass
                    self.index_one(ts)
            except Exception as exc:
                print('INDEX_ERROR', type(exc).__name__, flush=True)
            if self.stop.wait(self.interval):
                return


# ---- Live TV timeshift (pause / rewind / FF) ----
# Live TV is written to disk from Tvheadend and indexed as it grows by `mkindex -follow`;
# the vendor player then plays the local file with its NAV index and -timeshift ("wait at
# end of file for more data"), exactly as indexed recordings play. Nothing is kept: the
# buffer is deleted when playback ends or the channel changes.
TIMESHIFT_DIR = Path('/mnt/recording-disk/phoenix-pvr/timeshift')
CHROOT_TIMESHIFT = '/media/timeshift'
TIMESHIFT_LEAD = 10                # seconds behind live when live TV starts (LIVE_DIRECT off)
# Instant live TV (stock UI behaviour): watch the live feed, use the buffer only after Pause.
LIVE_DIRECT = True   # allowed, but only used when /data/native-frontend/live-start says 'relay':
# the direct feed's sound comes and goes (vendor player network mode, 13 Nov 2026), so live
# TV starts on the buffer TIMESHIFT_LEAD s behind live by default.
LIVE_SWITCH_BACK_MS = 1500         # paused picture this far before the moment Pause was pressed
LIVE_RETURN_MS = 5000              # back to the live feed when playing this close to live
# Short pauses resume the live decoder. The index/player needs ten seconds of
# headroom; three seconds caused repeated underruns on the physical DVR.
LIVE_MIN_LAG_MS = 10000


def live_min_lag():
    value = tuning('live-min-lag', '')
    return int(value) if value.isdigit() else LIVE_MIN_LAG_MS
TIMESHIFT_MAX_BYTES = 24 << 30    # safety stop, only if the disk cannot free old data
# Rolling window, as the stock UI (pltv BUFFER_LENGTH = 4 h): data older than this is freed
# with fallocate(PUNCH_HOLE) so disk use stays at about 4 h of TV (~8 GB HD) however long the
# box is left on. File offsets do not change, so the player and its index keep working.
TIMESHIFT_KEEP_SECONDS = 4 * 3600
TIMESHIFT_PUNCH_STEP = 64 << 20   # free old data in steps of this size


def punch_hole(fd, length):
    """Free the first `length` bytes of a file without changing its size or offsets.
    Returns True on success (XFS supports it; tmpfs/test systems may not)."""
    import ctypes
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fallocate = libc.fallocate
    except Exception:
        return False
    fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong]
    return fallocate(fd, 0x03, 0, length) == 0   # FALLOC_FL_KEEP_SIZE | FALLOC_FL_PUNCH_HOLE
STREAM_TYPES = {0x02: 'mpeg2', 0x1b: 'h264', 0x24: 'h265', 0x03: 'mpeg', 0x04: 'mpeg', 0x0f: 'aac',
                0x11: 'aacplus', 0x81: 'ac3', 0x87: 'ac3plus'}
AUDIO_DESCRIPTORS = {0x6a: 'ac3', 0x7a: 'ac3plus', 0x7c: 'aacplus'}   # DVB private (type 0x06) audio


def stream_pids(data, metadata=False):
    """Elementary streams [(pid, kind)] from the first PAT/PMT in TS bytes, for the log."""
    pmt, found = None, []
    for i in range(0, len(data) - 187, 188):
        p = data[i:i + 188]
        if p[0] != 0x47 or not p[1] & 0x40:
            continue
        pid = (p[1] & 0x1f) << 8 | p[2]
        off = 4 + (1 + p[4] if p[3] & 0x20 else 0)
        if off >= 188:
            continue
        off += 1 + p[off]
        if off + 12 > 188:
            continue
        end = min(188, off + 3 + ((p[off + 1] & 0x0f) << 8 | p[off + 2]) - 4)
        if pid == 0 and p[off] == 0 and pmt is None:
            for j in range(off + 8, end - 3, 4):
                if p[j] << 8 | p[j + 1]:
                    pmt = (p[j + 2] & 0x1f) << 8 | p[j + 3]
                    break
        elif pmt is not None and pid == pmt and p[off] == 2:
            j = off + 12 + ((p[off + 10] & 0x0f) << 8 | p[off + 11])
            while j + 5 <= end:
                kind, es = STREAM_TYPES.get(p[j], 'type%02x' % p[j]), (p[j + 1] & 0x1f) << 8 | p[j + 2]
                info = (p[j + 3] & 0x0f) << 8 | p[j + 4]
                described = False
                d = j + 5
                while d + 2 <= min(end, j + 5 + info):
                    if p[j] == 0x06 and p[d] in AUDIO_DESCRIPTORS:
                        kind = AUDIO_DESCRIPTORS[p[d]]
                    elif p[j] == 0x06 and p[d] == 0x56:
                        kind = 'teletext'
                    elif p[j] == 0x06 and p[d] == 0x59:
                        kind = 'dvb-subtitles'
                    elif p[d] == 0x0a and p[d + 1] >= 4 and d + 6 <= end and p[d + 5] in (2, 3):
                        described = True   # ISO 639 audio_type: audio description track
                    d += 2 + p[d + 1]
                if described:
                    kind += '-ad'
                found.append((es, kind))
                j += 5 + info
            return (found, (p[off + 8] & 0x1f) << 8 | p[off + 9]) if metadata else found
    return (found, 0) if metadata else found


# The box's HDMI audio plays AC3 (passed to the TV) and AAC/HE-AAC, but MPEG Layer 2 gave
# silence (ABC, verified 12 Nov 2026), and the player's probe picks the first track, which on
# ABC is MPEG. So name the track explicitly: first match in this order.
AUDIO_PREFERENCE = ('ac3plus', 'ac3', 'aacplus', 'aac', 'mpeg')   # '-ad' tracks never chosen


def audio_args(streams):
    """['-audio', pid, '-audio_type', name] for the preferred audio track, or [] to let the
    player's probe decide (no preferred track found)."""
    for kind in AUDIO_PREFERENCE:
        for pid, found in streams:
            if found == kind:
                return ['-audio', str(pid), '-audio_type', kind]
    return []


# Track choice on the direct live feed (13 Nov 2026: every channel was silent there with
# -audio/-audio_type, while the same choice works on the buffer). The file
# /data/native-frontend/live-audio may say 'full' (default), 'pid' (-audio only) or 'off'
# (player's own probe), so each can be tried on the box without a reinstall.
def tuning(name, default):
    """Box-side test switch: the first word of /data/native-frontend/<name>, else default.
    live-start: tuner (default) | buffer | relay   live-lead: seconds   eos-gap: ms (see player-status.c)
    live-freeze: 1 (default) | 0   live-min-lag: ms (default 10000)"""
    try:
        return ((BASE/name).read_text().split() or [default])[0].lower()
    except OSError:
        return default


RELAY_OPTION = re.compile(r'^-[a-z_]+$|^[a-z0-9_.,]+$')


def relay_options():
    """Extra player options for the direct live feed from /data/native-frontend/relay-opts
    (box-side test switch, e.g. '-pacing'); only simple words are passed through."""
    try:
        words = (BASE/'relay-opts').read_text().split()
    except OSError:
        return []
    return [w for w in words[:8] if RELAY_OPTION.match(w)]


MANAGER = 'http://127.0.0.1:9990'
MANAGER_URL = re.compile(r':9990/stream/(\d{6,10})/(\d{1,5})$')
# Region-free muxes carry a whole multiplex; the service ID then comes from Tvheadend.
MANAGER_MUX_URL = re.compile(r':9990/mux/(\d{6,10})(?:/([678]))?(?:\?.*)?$')
_TUNER_MAP = {'at': 0, 'map': {}}


class _Finished:
    """Stands in for a player when live TV ended without one (live tuner only)."""
    returncode = 0

    def poll(self):
        return 0


def _manager_open(url, timeout=10, handler=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), *([handler] if handler else []))
    return opener.open(url, timeout=timeout)


def manager_led(name, state):
    """Set a front-panel LED through the tuner manager (it owns the vendor GPIO helper)."""
    try:
        with _manager_open(MANAGER + '/led/' + name + '/' + state, 4) as r:
            print('LED ' + name.upper() + '=' + state.upper() + ' ' +
                  r.read(32).decode('ascii', 'replace').strip(), flush=True)
    except Exception as exc:
        print('LED_ERROR ' + name.upper() + ' ' + type(exc).__name__, flush=True)


def _manager_json(path, label):
    try:
        with _manager_open(MANAGER + path, 6) as r:
            text = r.read(160).decode('ascii', 'replace').strip()
        print(label + ' ' + text, flush=True)
        answer = json.loads(text)
        return answer if isinstance(answer, dict) else None
    except Exception as exc:
        print(label.split(' ')[0] + '_ERROR', type(exc).__name__, flush=True)
        return None


def signal_percent(value):
    return value if type(value) is int and 0 <= value <= 100 else None


def manager_tuners():
    """The tuner manager's slots (GET /status): state, use and signal of each tuner, or None.
    strength and quality are percent while a tuner holds a lock, else null."""
    try:
        with _manager_open(MANAGER + '/status', 1) as r:
            answer = json.loads(r.read(16384))
        slots = answer.get('slots') if isinstance(answer, dict) else None
        return [s for s in slots if isinstance(s, dict)] if isinstance(slots, list) else None
    except Exception as exc:
        print('MANAGER_STATUS_ERROR', type(exc).__name__, flush=True)
        return None


def manager_decode(on):
    """Tell the tuner manager to start/stop decoding the live tuner; waits for it. Returns its
    answer ({"decoding":0|1,"pts":N}, pts = the picture on screen when it stopped) or None."""
    return _manager_json('/decode/on' if on else '/decode/off', 'LIVE_DECODE ' + ('ON' if on else 'OFF'))


def manager_freeze(on):
    """Freeze (Pause at live) or release the live tuner's picture; the tuner keeps decoding.
    Returns {"decoding":0|1,"frozen":0|1,"pts":N} or None (an older tuner manager)."""
    return _manager_json('/decode/freeze' if on else '/decode/thaw', 'LIVE_FREEZE ' + ('ON' if on else 'OFF'))


def manager_hold():
    """Stop live decode while its owning process retains the displayed video window."""
    return _manager_json('/decode/hold','LIVE_PICTURE_HOLD')


def manager_volume(key):
    action = {'VOL_UP':'up', 'VOL_DOWN':'down', 'MUTE':'mute'}[key]
    return _manager_json('/decode/volume/' + action, 'LIVE_WEB_VOLUME')


def live_tuner_url(api, stream):
    """Manager /live URL for a Tvheadend /stream/channel/<uuid> path, from the channel's
    service -> mux IPTV URL (http://127.0.0.1:9990/stream/<frequency>/<sid>). None when the
    channel is not on the tuner manager. The mapping is cached for 10 minutes."""
    match = re.match(r'^/stream/channel/([0-9a-f]{32})', stream)
    if not match:
        return None
    if time.time() - _TUNER_MAP['at'] > 600 or match.group(1) not in _TUNER_MAP['map']:
        try:
            muxes = {}
            for mux in api.rows('mpegts/mux/grid'):
                for value in mux.values():
                    if isinstance(value, str):
                        m = MANAGER_URL.search(value)
                        if m:
                            muxes[mux.get('uuid')] = (m.group(1), m.group(2), None)
                            break
                        m = MANAGER_MUX_URL.search(value)
                        if m:
                            muxes[mux.get('uuid')] = (m.group(1), None, m.group(2) or '7')
                            break
            services = {}
            for svc in api.rows('mpegts/service/grid'):
                mux = muxes.get(svc.get('multiplex_uuid') or svc.get('mux_uuid') or svc.get('multiplex'))
                if mux and mux[1] is None:
                    sid = svc.get('sid')
                    mux = (mux[0], str(sid), mux[2]) if isinstance(sid, int) and 0 < sid < 65536 else None
                if mux:
                    services[svc.get('uuid')] = mux
            mapping = {}
            for ch in api.rows('channel/grid'):
                for svc in ch.get('services') or []:
                    if svc in services:
                        mapping[ch.get('uuid')] = services[svc]
                        break
            _TUNER_MAP.update(at=time.time(), map=mapping)
            print('LIVE_TUNER_MAP CHANNELS=' + str(len(mapping)), flush=True)
        except Exception as exc:
            print('LIVE_TUNER_MAP_ERROR', type(exc).__name__, flush=True)
            return None
    found = _TUNER_MAP['map'].get(match.group(1))
    return MANAGER + '/live/' + found[0] + '/' + found[1] + ('/' + found[2] if found[2] else '') if found else None


def relay_audio_args(full, path=None):
    try:
        mode = (path or BASE/'live-audio').read_text().strip().lower()
    except OSError:
        mode = 'full'
    if mode == 'off':
        return []
    if mode == 'pid':
        return full[:2]
    return list(full)


def file_audio_args(path, size=4 << 20):
    try:
        with open(path, 'rb') as f:
            return audio_args(stream_pids(f.read(size)))
    except OSError:
        return []


def follow_index(ts, nav):
    """Start `mkindex -follow ts nav` (chroot paths) in its own process group."""
    log = open(BASE/'mkindex-follow.log', 'ab')
    try:
        return subprocess.Popen(['nice', '-n', '5', 'chroot', str(ROOT), '/lib/ld-linux-armhf.so.3',
            '--library-path', '/opt/playback-test/lib:/lib', MKINDEX, '-follow', ts, nav],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
            env={k: v for k, v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')})
    finally:
        log.close()


def wait_for_data(path, process, stop, seconds):
    """Wait until path has data, the process exits or stop is set. True when data arrived."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not stop.is_set():
        try:
            if path.stat().st_size > 0:
                return True
        except OSError:
            pass
        if process is not None and process.poll() is not None:
            return False
        stop.wait(0.1)
    return False


def index_caught_up(process, source, target, proc=Path('/proc')):
    """The indexer must have consumed the existing recording, not just written a header."""
    if not getattr(process, 'pid', None):
        return False
    try:
        expected = source.stat()
        for fd in (proc/str(process.pid)/'fd').iterdir():
            try:
                current = fd.stat()
                if (current.st_dev, current.st_ino) != (expected.st_dev, expected.st_ino):
                    continue
                info = (fd.parent.parent/'fdinfo'/fd.name).read_text()
                pos = next(int(line.split()[1]) for line in info.splitlines() if line.startswith('pos:'))
                return pos >= target - target % 188
            except (OSError, ValueError, StopIteration):
                continue
    except OSError:
        pass
    return False


def wait_for_recording_index(nav, process, source, stop, seconds):
    target = source.stat().st_size
    deadline, ready = time.monotonic()+seconds, False
    while time.monotonic() < deadline and not stop.is_set():
        try:
            caught = nav.stat().st_size > 0 and index_caught_up(process, source, target)
            if caught and ready:
                return True
            ready = caught
        except OSError:
            ready = False
        if process is not None and process.poll() is not None:
            return ready
        stop.wait(0.1)
    return False


class Timeshift:
    """On-disk pause buffer for one live channel at a time."""

    def __init__(self, api, folder=TIMESHIFT_DIR, launch_index=None, ready_bytes=2 << 20, timeout=20,
                 max_bytes=TIMESHIFT_MAX_BYTES, chroot_dir=CHROOT_TIMESHIFT, lead_seconds=TIMESHIFT_LEAD,
                 keep_seconds=TIMESHIFT_KEEP_SECONDS, punch=punch_hole, mapped=False):
        self.api, self.folder, self.chroot_dir = api, Path(folder), chroot_dir
        self.launch_index = launch_index or follow_index
        self.ready_bytes, self.timeout, self.max_bytes = ready_bytes, timeout, max_bytes
        self.lead_seconds = lead_seconds
        self.keep_seconds, self.punch = keep_seconds, punch
        self.halt = threading.Event()
        self.writer = self.indexer = None
        self.buffering = False   # True while live TV waits for its lead (page shows Please wait)
        self.started_at = None
        self.freed = 0           # bytes at the start of the file already given back to the disk
        self.written = 0
        self.error = None
        self.streams = []
        self.stream, self.source = None, None
        self.settings, self.settings_key = None, None
        self.reserve_bytes, self.index_bytes = 0, 0
        self.freed_at = None
        self.session = secrets.token_hex(16)
        self.pcr = 0
        self.metadata_lock = threading.RLock()
        self.capture_lock = threading.Lock()
        self.capture_request = None
        self.mapped = bool(mapped)
        self.mapped_buffer = None
        self.map_runtime = load_stream_runtime() if mapped else None

    def cancel(self):
        """Nonblocking: invalidate this session and wake its HTTP read/header wait."""
        self.halt.set()
        with self.capture_lock:
            if self.capture_request is not None:
                self.capture_request.cancel()

    def _metadata(self):
        """Atomic, session-bound stream description and retained seek boundary."""
        if self.mapped:
            return
        with self.metadata_lock:
            self._write_metadata()

    def _write_metadata(self):
        if not self.streams:
            return
        video = next(((pid, kind) for pid, kind in self.streams
                      if kind in ('mpeg2', 'h264', 'h265')), (0, 'none'))
        audio = audio_args(self.streams)
        apid, akind = (int(audio[1]), audio[3]) if audio else (0, 'none')
        # A boundary inside a TS block need not start on a decodable frame.
        first = (self.buffer_from() or 0) * 1000 + (3000 if self.freed else 0)
        value = 'PHOENIX_TIMESHIFT_V1 %s %d %s %d %s %d %d\n' % (
            self.session, video[0], video[1], apid, akind, self.pcr, first)
        tmp = self.folder/'live.ts.meta.new'
        tmp.write_text(value, encoding='ascii')
        os.replace(tmp, self.folder/'live.ts.meta')

    def _read_streams(self):
        # Also recovers metadata for an already rolled buffer without reading holes.
        with open(self.folder/'live.ts', 'rb') as f:
            offset = (self.freed + 187) // 188 * 188
            f.seek(offset)
            streams, pcr = stream_pids(f.read(2 << 20), metadata=True)
        if streams:
            self.streams, self.pcr = streams, pcr
            self._metadata()
        return self.streams

    def playback_env(self):
        if not self.streams or not self.pcr:
            self._read_streams()
        self._metadata()
        return {'PLAYER_BUFFER_META': self.chroot_dir + '/live.ts.meta',
                'PLAYER_BUFFER_ID': self.session}

    def configure(self, settings, new_session=False):
        self.settings = settings
        key = (settings.buffer_gb, settings.continuous_buffer)
        if key == self.settings_key and not new_session:
            return
        try:
            available = shutil.disk_usage(self.folder).free
        except OSError:
            self.max_bytes = 0
            return
        held = max(0, self.written - self.freed) if self.writer is not None else 0
        budget = available * 9 // 10 + held
        self.max_bytes = min(settings.buffer_gb * 10**9 if settings.buffer_gb else TIMESHIFT_MAX_BYTES, budget)
        self.keep_seconds = None if settings.buffer_gb else TIMESHIFT_KEEP_SECONDS
        self.reserve_bytes = available // 10
        self.settings_key = key

    def running(self, stream):
        return (self.stream == stream and self.writer is not None and self.writer.is_alive()
                and not self.halt.is_set())

    def buffered(self):
        """Seconds of live TV since the buffer started, for the overlay; None when not running."""
        if self.mapped_buffer is not None:
            with self.mapped_buffer.condition:
                m = self.mapped_buffer.map
                return None if m.latest is None or m.origin is None else max(0, (m.latest-m.origin)/90000)
        at = self.started_at
        return None if at is None else max(0, int(time.time() - at))

    def buffer_from(self):
        """Earliest second still held (rolling window), on the same scale as buffered()."""
        if self.mapped_buffer is not None:
            with self.mapped_buffer.condition:
                m = self.mapped_buffer.map
                return (m.points[0].pts-m.origin)/90000 if m.points and m.origin is not None else None
        total = self.buffered()
        if total is None:
            return None
        earliest = max(0, int((self.freed_at or self.started_at) - self.started_at))
        return max(earliest, total - self.keep_seconds) if self.keep_seconds is not None else earliest

    def _trim(self, out, marks, required=0, pressure=0):
        """Keep a rolling time/byte window without changing player/index offsets."""
        limit = time.time() - self.keep_seconds if self.keep_seconds is not None else None
        upto = 0
        for stamp, size in marks:
            if limit is not None and stamp < limit:
                upto = size
        upto -= upto % TIMESHIFT_PUNCH_STEP
        budget = max(0, self.max_bytes - self.index_bytes)
        need = max(0, self.written + required - budget, self.freed + pressure if pressure else 0)
        if need:
            target = (need + TIMESHIFT_PUNCH_STEP - 1) // TIMESHIFT_PUNCH_STEP * TIMESHIFT_PUNCH_STEP
            upto = max(upto, min(target, self.written // TIMESHIFT_PUNCH_STEP * TIMESHIFT_PUNCH_STEP))
        if upto > self.freed:
            mapping = self.mapped_buffer
            with mapping.condition if mapping is not None else contextlib.nullcontext():
                punched = self.punch(out.fileno(), upto)
                if punched and mapping is not None:
                    mapping.map.prune(upto)
                    mapping.condition.notify_all()
            if punched:
                self.freed = upto
                if marks:
                    self.freed_at = next((stamp for stamp, size in marks if size >= upto), marks[-1][0])
                while marks and (marks[0][1] <= upto or (limit is not None and marks[0][0] < limit)):
                    marks.pop(0)
                self._metadata()
                print('TIMESHIFT_TRIMMED FREED=' + str(upto), flush=True)
            else:
                print('TIMESHIFT_TRIM_UNSUPPORTED', flush=True)
                self.punch = lambda fd, length: False

    def _record(self, stream, ts, halt, source=None, background=False, session=None):
        session = self.session if session is None else session
        request = native.StreamRequest(halt)
        with self.capture_lock:
            if halt.is_set() or session != self.session:
                return
            self.capture_request = request
        mapping = None
        try:
            marks, mark_at, space_at = [], 0, -1
            retry_until = time.monotonic() + 2
            while True:
                if halt.is_set() or session != self.session:
                    return
                try:
                    upstream_cm = (_manager_open(source, handler=request) if source else
                                   self.api.open(stream, handler=request) if isinstance(self.api, native.API) else
                                   self.api.open(stream))
                    break
                except urllib.error.HTTPError as exc:
                    code = exc.code
                    exc.close()
                    if not source or code != 503 or time.monotonic() >= retry_until:
                        raise
                    print('LIVE_TUNER_RETRY HTTP=503', flush=True)
                    if halt.wait(.1):
                        return
            if halt.is_set() or session != self.session:
                upstream_cm.close()
                return
            with upstream_cm as upstream, open(ts, 'wb') as out:
                if self.mapped:
                    mapping = self.map_runtime.MappedBuffer.observe(ts)
                    self.mapped_buffer = mapping
                if source and background:
                    manager_decode(False)  # Capture stays on tuner 4; the screen/player is independent.
                while not halt.is_set():
                    data = upstream.read(188 * 256)
                    if halt.is_set() or session != self.session:
                        break   # a late read belongs to the discarded channel, not its successor
                    if not data:
                        print('TIMESHIFT_UPSTREAM_ENDED', flush=True)
                        break
                    if self.started_at is None:
                        self.started_at = time.time()
                    pressure = 0
                    if (self.settings is not None and self.written - space_at >= (8 << 20)) or space_at == -1:
                        if self.settings is not None:
                            self.configure(self.settings)
                            try:
                                self.index_bytes = (self.folder/'live.nav').stat().st_size
                            except OSError:
                                self.index_bytes = 0
                            free = shutil.disk_usage(self.folder).free
                            pressure = max(0, self.reserve_bytes + len(data) - free)
                        space_at = self.written
                    if self.written - self.freed + len(data) + self.index_bytes > self.max_bytes or pressure:
                        self._trim(out, marks, required=len(data), pressure=pressure)
                        free = shutil.disk_usage(self.folder).free if self.settings is not None else len(data)
                        if (self.written - self.freed + len(data) + self.index_bytes > self.max_bytes or
                                free < self.reserve_bytes + len(data)):
                            print('TIMESHIFT_SPACE_LIMIT', flush=True)
                            break
                    out.write(data)
                    out.flush()
                    self.written += len(data)
                    if mapping is not None:
                        mapping.publish(data)
                    if not self.streams and 188 * 64 <= self.written <= (2 << 20):
                        self._read_streams()
                    if self.written - mark_at >= TIMESHIFT_PUNCH_STEP:
                        mark_at = self.written
                        marks.append((time.time(), self.written))
                        self._trim(out, marks)
        except Exception as exc:
            if not halt.is_set() and session == self.session:
                self.error = exc
                print('TIMESHIFT_RECORD_ERROR', type(exc).__name__, 'HTTP=' + str(getattr(exc, 'code', 'none')),
                      flush=True)
        finally:
            if mapping is not None:
                mapping.close(self.error if not halt.is_set() else None)
            with self.capture_lock:
                if self.capture_request is request:
                    self.capture_request = None

    def start(self, stream, stop):
        """Start buffering a /stream/ path. Returns (ts, nav or None) chroot paths once enough
        is on disk, or None if the stream did not start (the caller falls back to the relay)."""
        if self.running(stream):
            return self.chroot_dir + '/live.ts', self.chroot_dir + '/live.nav' if self.index_ready() else None
        if self.stop() is False:
            return None
        if self.settings is not None:
            self.configure(self.settings, new_session=True)
        if self.max_bytes < 2 * TIMESHIFT_PUNCH_STEP:
            return None
        if not self.folder.is_dir():
            print('TIMESHIFT_UNAVAILABLE no buffer folder', flush=True)
            return None
        ts, nav = self.folder/'live.ts', self.folder/'live.nav'
        self._remove()
        self.halt = threading.Event()
        stop = PlaybackStop(stop, self.halt)
        self.written, self.error, self.started_at, self.freed = 0, None, None, 0
        self.stream, self.source, self.freed_at, self.index_bytes = stream, None, None, 0
        self.streams = []
        self.session, self.pcr = secrets.token_hex(16), 0
        self.buffering = True
        self.writer = threading.Thread(target=self._record,
                                       args=(stream, ts, self.halt, None, False, self.session), daemon=True)
        self.writer.start()
        deadline = time.monotonic() + self.timeout
        while (self.written < self.ready_bytes and self.writer.is_alive() and not stop.is_set()
               and time.monotonic() < deadline):
            stop.wait(0.1)
        if self.written < self.ready_bytes or stop.is_set():
            self.buffering = False
            print('TIMESHIFT_NOT_READY BYTES=' + str(self.written), flush=True)
            self.stop()
            return None
        try:
            streams = self._read_streams()
            print('TIMESHIFT_STREAMS ' + ' '.join('0x%x:%s' % s for s in streams), flush=True)
        except OSError:
            pass
        index = None
        try:
            self.indexer = self.launch_index(self.chroot_dir + '/live.ts', self.chroot_dir + '/live.nav')
            if wait_for_data(nav, self.indexer, stop, 10):
                index = self.chroot_dir + '/live.nav'
        except OSError as exc:
            print('TIMESHIFT_INDEX_ERROR', type(exc).__name__, flush=True)
        if stop.is_set():
            self.buffering = False
            self.stop()
            return None
        # Start this far behind live. At the end of a growing file the vendor player only
        # retrieves again once about 4 s of new data has arrived (the DVR, 12 Nov 2026: fed
        # bytes rose in ~1.8 MB steps every 4-5 s); a start only ~5 s behind ran dry before
        # each retrieve and stuttered every ~4 s.
        until = (self.started_at or time.time()) + self.lead_seconds
        while time.time() < until and self.writer.is_alive() and not stop.is_set():
            stop.wait(0.1)
        self.buffering = False
        if stop.is_set():
            self.stop()
            return None
        print('TIMESHIFT_READY BYTES=' + str(self.written) + ' INDEX=' + str(int(index is not None)) +
              ' LEAD=' + str(self.buffered()), flush=True)
        return self.chroot_dir + '/live.ts', index

    def begin(self, stream, source=None, background=False):
        """Start the buffer without waiting (instant live TV). The follow indexer starts at
        once and waits for the file itself. False when there is no buffer folder."""
        if self.running(stream):
            return True
        if self.stop() is False:
            return False
        if self.settings is not None:
            self.configure(self.settings, new_session=True)
        if self.max_bytes < 2 * TIMESHIFT_PUNCH_STEP:
            return False
        if not self.folder.is_dir():
            print('TIMESHIFT_UNAVAILABLE no buffer folder', flush=True)
            return False
        self._remove()
        self.halt = threading.Event()
        self.written, self.error, self.started_at, self.freed = 0, None, None, 0
        self.stream, self.source, self.freed_at, self.index_bytes = stream, source, None, 0
        self.streams, self.buffering = [], False
        self.mapped_buffer = None
        self.session, self.pcr = secrets.token_hex(16), 0
        self.writer = threading.Thread(target=self._record,
                                       args=(stream, self.folder/'live.ts', self.halt, source, background, self.session), daemon=True)
        self.writer.start()
        if not self.mapped:
            try:
                self.indexer = self.launch_index(self.chroot_dir + '/live.ts', self.chroot_dir + '/live.nav')
            except OSError as exc:
                print('TIMESHIFT_INDEX_ERROR', type(exc).__name__, flush=True)
        print('TIMESHIFT_BEGIN', flush=True)
        return True

    def wait_streams(self, stop, seconds):
        """Elementary streams from the buffer's first PMT, waiting up to `seconds`."""
        if self.streams:
            return self.streams
        deadline = time.monotonic() + seconds
        while not stop.is_set() and time.monotonic() < deadline:
            if self.written >= 64 << 10:
                try:
                    streams = self._read_streams()
                except OSError:
                    streams = []
                if any(k in AUDIO_PREFERENCE or k == 'mpeg' for _, k in streams):
                    self.streams = streams
                    break
            if self.writer is None or not self.writer.is_alive():
                break
            stop.wait(0.1)
        print('TIMESHIFT_STREAMS ' + ' '.join('0x%x:%s' % x for x in self.streams), flush=True)
        return self.streams

    def position_ms(self, at=None):
        """Player position (ms from the start of the buffer) matching wall-clock time `at`."""
        if self.mapped_buffer is not None:
            total = self.buffered()
            return max(0, int((total or 0)*1000 - (max(0, time.time()-at)*1000 if at else 0)))
        if self.started_at is None:
            return 0
        return int(((at or time.time()) - self.started_at) * 1000)

    def index_ready(self):
        if self.mapped:
            try:
                return self.mapped_buffer is not None and self.mapped_buffer.plan() is not None
            except self.map_runtime.BufferError:
                return False
        try:
            return (self.folder/'live.nav').stat().st_size > 0
        except OSError:
            return False

    def resume_ready(self, pts):
        if not self.mapped or self.mapped_buffer is None:
            return False
        try:
            plan = self.mapped_buffer.plan(target_pts45=pts)
            difference = ((plan.target_pts-pts+(1<<31)) % (1<<32))-(1<<31)
            return difference >= 0
        except self.map_runtime.BufferError:
            return False

    def _remove(self):
        for name in ('live.ts', 'live.nav', 'live.ts.meta', 'live.ts.meta.new'):
            try:
                (self.folder/name).unlink()
            except OSError:
                pass

    def stop(self):
        self.cancel()
        if self.indexer is not None:
            stop_group(self.indexer, grace=2)
            self.indexer = None
        if self.writer is not None:
            self.writer.join(2)
            if self.writer.is_alive():
                print('TIMESHIFT_WRITER_STILL_STOPPING', flush=True)
                return False
            self.writer = None
        if self.started_at is not None:
            print('TIMESHIFT_STOPPED BYTES=' + str(self.written), flush=True)
        self.started_at = None
        self.stream, self.source = None, None
        self.mapped_buffer = None
        self._remove()
        return True


def browser_launcher(probe, port=PORT):
    if not PROBE_DIR.fullmatch(probe):
        raise ValueError('Expected /opt/chromium')
    binary = probe + '/bin/' + select_browser(Path(str(ROOT) + probe)).name
    if not os.access(str(ROOT) + binary, os.X_OK):
        raise ValueError('Chromium binary missing at ' + binary)
    inside = probe + '/html-menu'
    work = Path(str(ROOT) + inside)
    work.mkdir(mode=0o700, exist_ok=True)
    (work/'fonts.conf').write_text(
        f'<?xml version="1.0"?>\n<fontconfig>\n <dir>{probe}/share/fonts</dir>\n'
        f' <cachedir>{inside}/font-cache</cachedir>\n</fontconfig>\n')
    base_env = {k: v for k, v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')}
    env = dict(base_env, B_REFSW_BOXMODE='2', LD_LIBRARY_PATH=f'{probe}/lib:/lib:/opt/blit/lib:/opt/tuner-libs',
               LIBV3D_PATH=f'{probe}/lib/libv3ddriver.so', FONTCONFIG_FILE=f'{inside}/fonts.conf',
               XDG_CONFIG_HOME=f'{inside}/xdg', HOME=inside,
               WEBKITGL_KEYMAP_FILE_PATH=f'{probe}/bin/irkeymap/',
               # As the stock webkitGl39/start script: full 1280x720 window with no 30x20
               # safe-area margin, and transparent page backgrounds so the vendor player's
               # video can show through an overlay (verified on the DVR, 11 Nov 2026).
               WEBKITGL_TRANSPARENT_BACKGROUND='y', WEBKITGL_CHROME_MARGIN_X='0',
               WEBKITGL_CHROME_MARGIN_Y='0')

    def launch():
        # Fresh profile each launch: a killed browser must not offer session restore.
        shutil.rmtree(work/'profile', ignore_errors=True)
        # The vendor ChromeOS build maps login-profile=phoenix to u-phoenix.
        profile = work/'profile'/'u-phoenix'
        profile.mkdir(parents=True, mode=0o700)
        (work/'profile'/'Local State').write_text(json.dumps({'profile': {
            'last_used': 'u-phoenix', 'last_active_profiles': ['u-phoenix'],
            'info_cache': {'u-phoenix': {'name': 'phoenix', 'is_using_default_name': False}}
        }}))
        (profile/'Preferences').write_text(json.dumps({'profile': {'name': 'phoenix'}}))
        log = open(BASE/'chromium.log', 'ab')
        try:
            return subprocess.Popen(
                ['chroot', str(ROOT), binary, '--kiosk', '--no-sandbox', '--in-process-gpu',
                 '--disable-background-networking', '--no-first-run', '--noerrdialogs',
                 '--disable-session-crashed-bubble', '--disable-translate', '--display-size=1280x720',
                 f'--user-data-dir={inside}/profile', '--login-profile=phoenix',
                 f'http://127.0.0.1:{port}/'],
                env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        finally:
            log.close()
    return launch


PHOENIX_PLAYER = '/opt/frontend/phoenix-player'


def player_program():
    """'phoenix' (our own player, default when installed) or 'vendor' (the vendor play app
    with its preloads). /data/native-frontend/player may say 'vendor' to switch back."""
    if tuning('player', 'phoenix') != 'vendor' and os.path.exists(str(ROOT) + PHOENIX_PLAYER):
        return 'phoenix'
    return 'vendor'


def player_launcher(target, active, index=None):
    # Same options as frontend.py's native handover (play OPTIONS stream_url [indexfile]).
    # Our own player understands the same options and environment, writes the overlay
    # status itself and reads the remote itself, so it needs no preloads.
    if player_program() == 'phoenix':
        return subprocess.Popen(['chroot', str(ROOT), '/lib/ld-linux-armhf.so.3',
            '--library-path', '/opt/playback-test/lib:/lib', PHOENIX_PLAYER,
            *native.player_options(active), *PLAYER_AUDIO, target, *([index] if index else [])],
            stdin=subprocess.DEVNULL,
            env=dict({k: v for k, v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')},
                     PLAYER_VOLUME_KEYS=volume_keys(), PLAYER_HDMI_AUDIO=player_audio_mode(), **PLAYER_EXTRA_ENV, **eos_gap_env(target)))
    preload = '/opt/frontend/player-controls.so'
    if os.path.exists(str(ROOT) + STATUS_PRELOAD):
        preload += ' ' + STATUS_PRELOAD
    if target.startswith(CHROOT_TIMESHIFT + '/') and os.path.exists(str(ROOT) + LIVEFILE_PRELOAD):
        preload += ' ' + LIVEFILE_PRELOAD
    return subprocess.Popen(['chroot', str(ROOT), '/lib/ld-linux-armhf.so.3',
        '--library-path', '/opt/playback-test/lib:/lib', '/opt/playback-test/play',
        *native.player_options(active), *PLAYER_AUDIO, target, *([index] if index else [])],
        stdin=subprocess.DEVNULL,
        env=dict({k: v for k, v in os.environ.items() if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH')},
                 LD_PRELOAD=preload, PLAYER_VOLUME_KEYS=volume_keys(), PLAYER_HDMI_AUDIO=player_audio_mode(), **PLAYER_EXTRA_ENV, **eos_gap_env(target)))


LIVEFILE_PRELOAD = '/opt/frontend/player-livefile.so'


def eos_gap_env(target):
    """Settings for live-buffer playback: player-livefile.so waits at the end of the growing
    file (live-block, default 0; live-wait ms; nav-extra bytes) and PLAYER_EOS_GAP_MS when
    /data/native-frontend/eos-gap is set."""
    if not target.startswith(CHROOT_TIMESHIFT + '/'):
        return {}
    # Waiting at end of file made it worse (the player reads the index in ~2 s blocks and
    # froze ~5 s per block, 14 Nov 2026), so it is off unless live-block says 1.
    env = {'PLAYER_LIVE_BLOCK': '1' if tuning('live-block', '0') == '1' else '0'}
    for name, key in (('eos-gap', 'PLAYER_EOS_GAP_MS'), ('live-wait', 'PLAYER_LIVE_WAIT_MS'),
                      ('nav-extra', 'PLAYER_LIVE_NAV_EXTRA')):
        value = tuning(name, '')
        if value.isdigit():
            env[key] = value
    return env


def load_themes(module=THEMES_MODULE):
    """The theme store from phoenix-themes.py, or None (the menu stays Molten)."""
    if not module.is_file():
        print('THEMES_MISSING', flush=True)
        return None
    try:
        spec = importlib.util.spec_from_file_location('phoenix_themes', module)
        themes = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(themes)
        store = themes.ThemeStore()
        print('THEMES_READY THEME=' + store.current_id(), flush=True)
        return store
    except Exception as exc:
        print('THEMES_UNAVAILABLE', type(exc).__name__, str(exc)[:120], flush=True)
        return None


# A broken theme must never stop the menu: each helper falls back to the page as written.
def theme_key(themes):
    try:
        return themes.key() if themes else ''
    except Exception as exc:
        print('THEME_ERROR', type(exc).__name__, flush=True)
        return ''


def themed_text(text, themes):
    try:
        return themes.restyle(text) if themes else text
    except Exception as exc:
        print('THEME_ERROR', type(exc).__name__, flush=True)
        return text


def themed_page(page, themes):
    """menu.html in the chosen theme's colours, with /theme.css after its own styles."""
    key = theme_key(themes)
    if not key or '</head>' not in page:
        return page
    key = re.sub(r'[^a-z0-9.-]', '', key)
    try:
        art = json.dumps(themes.art()).replace('<', '\\u003c')
    except Exception as exc:
        print('THEME_ERROR', type(exc).__name__, flush=True)
        art = '{}'
    head = ('<link rel="stylesheet" href="/theme.css?k=%s">\n'
            '<script>window.PHOENIX_THEME = "%s"; window.PHOENIX_ART = %s;</script>\n</head>' % (key, key, art))
    return themed_text(page, themes).replace('</head>', head, 1)


def theme_css(themes):
    try:
        return themes.extra_css() if themes else ''
    except Exception as exc:
        print('THEME_ERROR', type(exc).__name__, flush=True)
        return ''


def theme_logo(themes):
    try:
        return themes.logo() if themes else None
    except Exception:
        return None


def guide_art(controller, path):
    """A TMDB backdrop or poster for a guide programme, as a page-local URL, or ''.

    Uses the web interface's Artwork (same key, cache and rate limit); nothing is asked
    when the web interface is not running or no key is set."""
    web = getattr(controller, 'web', None)
    if web is None or not hasattr(web, 'artwork'):
        return ''
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
    title = epg.clean(query.get('title', [''])[0], 100)
    kind = epg.clean(query.get('kind', [''])[0], 12)
    try:
        art = web.artwork.lookup(title, kind) or {}
    except Exception as exc:
        print('GUIDE_ART_ERROR', type(exc).__name__, flush=True)
        return ''
    picture = art.get('backdrop') or art.get('poster') or ''
    return picture.replace('/api/art/img/', '/art/img/') if picture.startswith('/api/art/img/') else ''


def start_web(controller, module=WEB_MODULE):
    """Start the web interface (port 80) if its module is installed. Never stops the menu."""
    if not module.is_file():
        print('WEB_INTERFACE_MISSING', flush=True)
        return None
    try:
        spec = importlib.util.spec_from_file_location('phoenix_web', module)
        web = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(web)
        server = web.WebServer(controller, native)
        controller.web = server   # the TV guide borrows its TMDB pictures
    except Exception as exc:
        print('WEB_INTERFACE_UNAVAILABLE', type(exc).__name__, str(exc)[:120], flush=True)
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print('WEB_INTERFACE_READY PORT=' + str(server.server_address[1]), flush=True)
    return server


def serve(config, probe):
    api = native.API(config)
    controller = Controller(native.Menu(api, config.get('dvr_config_uuid', '')))
    controller.setup = InitialSetup()
    controller.themes = controller.menu.themes = load_themes()
    controller.wake_on_startup()
    page = Path(__file__).with_name('menu.html').read_text(encoding='utf-8-sig')
    launch_browser = browser_launcher(probe)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    mounts = ChrootMounts()
    timeshift = Timeshift(api, mapped=True)
    controller.timeshift = timeshift
    proxy = native.Proxy(api)  # binds 9992, so this cannot run beside the native frontend
    server = MenuServer(controller, page)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    web = None
    try:
        mounts.setup()
        sync_volume_keys()
        sync_audio_mode(controller.menu.viewing)
        print('HTML_MENU_READY PORT=' + str(PORT), flush=True)
        airplay = controller.airplay = AirPlay(controller.menu.viewing)
        threading.Thread(target=airplay.check, daemon=True).start()
        threading.Thread(target=airplay.run, args=(stop,), daemon=True).start()
        web = start_web(controller)
        indexer = Indexer(stop, controller)
        threading.Thread(target=indexer.run, daemon=True).start()
        threading.Thread(target=LedMonitor(stop, api, controller.led).run, daemon=True).start()
        Runner(controller, launch_browser, player_launcher, stop, proxy.tokens,
               overlay=OVERLAY, status_file=PLAYER_STATUS, timeshift=timeshift).run()
    finally:
        if controller.airplay is not None:
            controller.airplay.stop()
        proxy.tokens.clear()
        for s in (server, proxy):
            s.shutdown(); s.server_close()
        if web is not None:
            web.shutdown(); web.server_close()
        mounts.cleanup()
        print('HTML_MENU_STOPPED', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, default=Path('/mnt/recording-disk/phoenix-pvr/settings/frontend.json'))
    parser.add_argument('--browser-dir', default='/opt/chromium', help='/opt/chromium inside the chroot')
    args = parser.parse_args()
    serve(json.loads(args.config.read_text()), args.browser_dir)
