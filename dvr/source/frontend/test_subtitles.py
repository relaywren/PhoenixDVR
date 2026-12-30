import io
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import test_frontend  # register the controller before importing the HTML frontend
import subtitles


def packet(stamp):
    p=bytearray(b'\xff'*188);p[:6]=bytes([0x47,0,100,0x20,183,0x10])
    p[6:12]=bytes([(stamp>>25)&255,(stamp>>17)&255,(stamp>>9)&255,(stamp>>1)&255,(stamp&1)<<7,0])
    return p


def text_unit(row,text='',page=0x801,kind=3,erase=False):
    address=(page>>8&7)|row<<3
    raw=bytes([subtitles.HAMMING[address&15],subtitles.HAMMING[address>>4]])
    if row==0:
        values=[page&15,page>>4&15,0,8 if erase else 0,0,8,0,0]
        raw+=bytes(subtitles.HAMMING[n] for n in values)+bytes(32)
    else:raw+=text.encode('ascii').ljust(40,b' ')
    return bytes([kind,44])+b'\0\xe4'+bytes(subtitles.REVERSE[n] for n in raw)


def transport_section(pid,section):
    payload=b'\0'+section;out=b'';counter=0
    while payload:
        chunk,payload=payload[:184],payload[184:]
        out+=bytes([0x47,(pid>>8)|(0x40 if counter==0 else 0),pid&255,0x10|(counter&15)])+chunk.ljust(184,b'\xff')
        counter+=1
    return out


def subtitle_tables():
    pat=b'\x00\xb0\x0d\x00\x01\xc1\0\0\0\x01\xe1\0'+bytes(4)
    desc=b'\x56\x0a'+b'fra\x10\x88'+b'eng\x10\x01'
    pmt=bytearray(b'\x02\xb0\0\0\x01\xc1\0\0\xe1\x01\xf0\xa0'+bytes(160)+b'\x06\xe1\x02\xf0'+bytes([len(desc)])+desc+bytes(4))
    length=len(pmt)-3;pmt[1]|=length>>8;pmt[2]=length&255
    return transport_section(0,pat)+transport_section(256,pmt)


class SubtitleTests(unittest.TestCase):
    def test_runtime_imports_without_a_separate_subtitle_update_target(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)
            for source in Path(__file__).parent.glob('*.py'):
                if source.name != 'subtitles.py' and not source.name.startswith('test'):
                    shutil.copyfile(source, target/source.name)
            result = subprocess.run([sys.executable, '-I', '-B', '-c',
                'import sys; sys.path.insert(0,sys.argv[1]); import html_frontend as h; '
                'assert h.Subtitles.__module__ == "html_frontend"; assert "subtitles" not in sys.modules',
                str(target)],capture_output=True,text=True,timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_pmt_subtitle_page_descriptors_survive_fragmented_sections(self):
        tracks=subtitles.teletext_tracks(subtitle_tables())
        self.assertEqual(tracks,[{'pid':258,'language':'fra','type':2,'page':0x888},
                                 {'pid':258,'language':'eng','type':2,'page':0x801}])

    def test_selected_caption_page_survives_other_teletext_pages_and_accepts_both_unit_types(self):
        decoder=subtitles.Teletext([100,101],{100:0x801})
        caption=b'\x10'+text_unit(0,erase=True)+text_unit(23,'Selected caption',kind=2)
        self.assertEqual(decoder.units(caption,100),'Selected caption')
        other=b'\x10'+text_unit(0,page=0x888,erase=True)+text_unit(23,'Other page',page=0x888)
        self.assertIsNone(decoder.units(other,100))
        self.assertEqual(decoder.text,'Selected caption')
        self.assertIsNone(decoder.units(caption,101))
        self.assertEqual(decoder.units(b'\x10'+text_unit(0,erase=True),100),'')

    def test_text_selects_advertised_english_page_instead_of_generic_teletext_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'live.ts';path.write_bytes(bytes(188*5)+subtitle_tables())
            engine=subtitles.Subtitles(lambda:{'path':str(path),'position':0,'first_byte':188*5,'teletext_pids':[258]})
            with patch.object(subtitles.threading,'Thread') as thread:engine.toggle()
            self.assertTrue(engine.enabled)
            self.assertIn('eng, page 801',engine.message)
            self.assertEqual(thread.call_args.kwargs['args'][1],{258:0x801})

    def test_teletext_subtitle_rows_and_erase_page(self):
        def unit(row,text='',erase=False):
            address=1|row<<3
            data=bytes([subtitles.HAMMING[address&15],subtitles.HAMMING[address>>4]])
            if row==0:
                h=[0,0,0,8 if erase else 0,0,8,0,0]
                data+=bytes(subtitles.HAMMING[n] for n in h)+bytes(32)
            else:data+=text.encode().ljust(40,b' ')
            value=b'\0\xe4'+bytes(subtitles.REVERSE[n] for n in data)
            return bytes([3,44])+value
        decoder=subtitles.Teletext([100])
        payload=b'\x10'+unit(0)+unit(23,'Caption test')
        self.assertEqual(decoder.units(payload),'Caption test')
        self.assertEqual(decoder.units(b'\x10'+unit(0,erase=True)),'')
        pes=b'\0\0\1\xbd'+(len(payload)+3).to_bytes(2,'big')+b'\x80\0\0'+payload
        ts=bytes([0x47,0x40,100,0x10])+pes
        self.assertEqual(subtitles.Teletext([100]).feed(ts.ljust(188,b'\xff')),'Caption test')
        self.assertIsNone(subtitles.Teletext([101]).feed(ts.ljust(188,b'\xff')))

    def test_pcr_and_wrap_are_read_from_transport(self):
        for stamp in (0,90000,(1<<33)-1):self.assertEqual(subtitles.pcr(packet(stamp)),(0,stamp))
        self.assertIsNone(subtitles.pcr(bytes(188)))

    def test_reclaimed_header_is_excluded_from_seek_search(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'live.ts'
            with p.open('wb') as f:
                f.write(bytes(188*2000))
                for second in range(30):f.write(packet(second*90000)*2000)
            with p.open('rb') as f:
                found=subtitles.seek_position(f,188*2000,20)
                self.assertGreater(found,188*2000)
                f.seek(found);stamp=subtitles.pcr(f.read(188))[1]/90000
                self.assertLessEqual(stamp,20);self.assertGreater(stamp,15)

    def test_png_reader_bounds_and_truncation(self):
        raw=b'\x89PNG\r\n\x1a\n'+struct.pack('>I4sI',0,b'IEND',0)
        self.assertEqual(subtitles.read_png(io.BytesIO(raw)),raw)
        for bad in (b'not a png',raw[:-2],b'\x89PNG\r\n\x1a\n'+struct.pack('>I4s',subtitles.MAX_PNG,b'IDAT')):
            with self.assertRaises(ValueError):subtitles.read_png(io.BytesIO(bad))

    def test_missing_decoder_has_visible_message_without_starting_worker(self):
        engine=subtitles.Subtitles(lambda:{'path':'unused','position':0})
        with patch.object(subtitles.shutil,'which',return_value=None):engine.toggle()
        self.assertFalse(engine.enabled);self.assertIn('not installed',engine.message)

    def test_off_invalidates_queued_frames(self):
        engine=subtitles.Subtitles(lambda:None)
        engine.enabled=True;engine.frame=b'old frame';before=engine.generation
        engine.toggle()
        self.assertFalse(engine.enabled);self.assertEqual(engine.frame,b'')
        self.assertGreater(engine.generation,before)
