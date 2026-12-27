"""Bounded software DVB/teletext subtitles over the hardware video plane.

Teletext uses the bounded text decoder below; FFmpeg supplies DVB bitmap
decoding. Audio/video are never transcoded. The
input is positioned by transport PCR, so seeks and a reclaimed TS header do not
require rescanning the complete recording. Bitmap frames retain their alpha.
"""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import threading
import time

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
