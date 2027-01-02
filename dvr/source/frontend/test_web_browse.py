"""Web guide filters, favourites, resume positions, TMDB pictures and the browser player."""
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import guide
import html_frontend as hf
import test_web_interface as twi
from test_frontend import CHANNEL, RECORDING

web = twi.web


class ProgrammeKindTests(unittest.TestCase):
    def test_broadcast_genre_decides_first(self):
        self.assertEqual(guide.programme_kind({'genre': [0x20], 'episodeOnscreen': 'S1E1'}), 'news')
        self.assertEqual(guide.programme_kind({'genre': [0x43]}), 'sport')
        self.assertEqual(guide.programme_kind({'genre': [0x50]}), 'kids')
        self.assertEqual(guide.programme_kind({'genre': [0x10], 'start': 0, 'stop': 600}), 'movie')

    def test_the_tv_guide_window_keeps_kind_free(self):
        # guide.js treats any cell with 'kind' as a filler ("No information").
        class Api:
            def rows(self, path, **kw):
                if path == 'channel/grid':
                    return [{'uuid': CHANNEL, 'number': '1', 'name': 'One'}]
                return [{'channelUuid': CHANNEL, 'eventId': 7, 'start': 3600, 'stop': 7200,
                         'title': 'Film', 'genre': [0x10]}]
        g = guide.Guide(Api(), clock=lambda: 3600, offset=lambda now=None: 0)
        event = g.window(3600)['events'][CHANNEL][0]
        self.assertNotIn('kind', event)
        self.assertEqual(event['category'], 'movie')

    def test_episodes_are_series_and_long_programmes_movies(self):
        self.assertEqual(guide.programme_kind({'title': 'A', 'episodeOnscreen': 'S2E3'}), 'series')
        self.assertEqual(guide.programme_kind({'title': 'A', 'subtitle': 'Pilot'}), 'series')
        self.assertEqual(guide.programme_kind({'title': 'A', 'subtitle': 'A', 'start': 0, 'stop': 90 * 60}), 'movie')
        self.assertEqual(guide.programme_kind({'title': 'A', 'start': 0, 'stop': 30 * 60, 'genre': ['x']}), 'other')


class StoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_favourites_persist_and_are_checked(self):
        f = web.Favourites(self.folder/'f.json')
        f.set('a' * 32, True); f.set('b' * 32, True); f.set('b' * 32, False)
        self.assertEqual(web.Favourites(self.folder/'f.json').all(), {'a' * 32})
        for bad in (('x', True), ('a' * 32, 'yes')):
            with self.assertRaises(ValueError):
                f.set(*bad)

    def test_positions_skip_the_first_minute_and_the_end(self):
        p = web.Positions(self.folder/'p.json', clock=lambda: 100)
        p.set('a' * 32, 30, 1800)
        self.assertFalse((self.folder/'p.json').exists())
        p.set('a' * 32, 600, 1800)
        self.assertEqual(web.Positions(self.folder/'p.json').all(), {'a' * 32: 600})
        p.set('a' * 32, 1750, 1800)        # finished: forgotten
        self.assertEqual(web.Positions(self.folder/'p.json').all(), {})
        with self.assertRaises(ValueError):
            p.set('a' * 32, 'x', 1)


class FakeResponse(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): self.close()


class FakeOpener:
    def __init__(self, answers):
        self.answers, self.urls = answers, []

    def open(self, request, timeout=0):
        url = request.full_url
        self.urls.append((url, dict(request.headers)))
        for part, answer in self.answers.items():
            if part in url:
                if isinstance(answer, Exception):
                    raise answer
                return FakeResponse(answer if isinstance(answer, bytes) else json.dumps(answer).encode())
        raise urllib.error.URLError('offline')


JPEG = b'\xff\xd8\xff' + b'0' * 100


class ArtworkTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.opener = FakeOpener({
            'configuration': {'images': {}},
            'search/tv': {'results': [{'id': 7, 'name': 'Gardening Australia', 'poster_path': '/p.jpg',
                                       'backdrop_path': '/b.jpg', 'first_air_date': '1990-03-01', 'vote_average': 7.44,
                                       'vote_count': 20, 'overview': 'Plants.'}]},
            'image.tmdb.org': JPEG})
        self.art = web.Artwork(self.folder/'a.json', self.folder/'cache', opener=self.opener, clock=lambda: 1000)

    def test_titles_are_cleaned_for_the_search(self):
        self.assertEqual(web.art_title('New: Gardening Australia (R)'), 'Gardening Australia')
        self.assertEqual(web.art_title('Movie: Dune (2021)'), 'Dune')

    def test_nothing_is_asked_without_a_key_or_for_news(self):
        self.assertIsNone(self.art.lookup('Gardening Australia', 'series'))
        self.art.set_key('k' * 32)
        self.assertIsNone(self.art.lookup('ABC News', 'news'))
        self.assertEqual([u for u, _ in self.opener.urls if 'search' in u], [])

    def test_lookup_caches_the_answer_and_serves_pictures_from_the_box(self):
        self.art.set_key('k' * 32)
        art = self.art.lookup('Gardening Australia', 'series')
        self.assertEqual((art['year'], art['score'], art['link']), ('1990', 7.4, 'https://www.themoviedb.org/tv/7'))
        self.assertRegex(art['poster'], r'^/api/art/img/[0-9a-f]{40}\.jpg$')
        searches = len(self.opener.urls)
        self.assertEqual(web.Artwork(self.folder/'a.json', self.folder/'cache', opener=self.opener, clock=lambda: 2000)
                         .lookup('Gardening Australia', 'series'), art)
        self.assertEqual(len(self.opener.urls), searches)      # answered from the disk cache
        name, ext = web.ART_IMG.match(art['poster']).groups()
        self.assertEqual(self.art.image(name, ext), (JPEG, 'image/jpeg'))
        self.assertTrue((self.folder/'cache'/(name + '.jpg')).exists())
        self.assertNotIn('k' * 32, (self.folder/'cache'/'index.json').read_text())

    def test_only_an_exact_title_of_the_right_sort_is_taken(self):
        self.art.set_key('k' * 32)
        self.opener.answers['search/tv'] = {'results': [
            {'id': 1, 'name': 'Boris Becker - The Player', 'poster_path': '/x.jpg', 'vote_count': 900},
            {'id': 4477, 'name': 'Becker', 'poster_path': '/b.jpg', 'vote_count': 300},
            {'id': 9, 'name': 'Becker', 'poster_path': '/c.jpg', 'vote_count': 2}]}
        self.assertEqual(self.art.lookup('Becker', 'series')['link'], 'https://www.themoviedb.org/tv/4477')
        self.opener.answers['search/movie'] = {'results': [{'id': 5, 'title': 'Dune Drifter', 'poster_path': '/d.jpg'}]}
        self.assertIsNone(self.art.lookup('Dune', 'movie'))
        self.opener.answers['search/multi'] = {'results': [
            {'id': 6, 'media_type': 'person', 'name': 'The Chase', 'profile_path': '/p.jpg'},
            {'id': 8, 'media_type': 'tv', 'name': 'The Chase Australia', 'poster_path': '/e.jpg'}]}
        self.opener.answers['search/tv'] = {'results': [{'id': 3, 'name': 'Chase', 'poster_path': '/f.jpg'}]}
        self.assertEqual(self.art.lookup('The Chase', 'other')['link'], 'https://www.themoviedb.org/tv/3')

    def test_answers_from_older_matching_rules_are_dropped(self):
        self.art.set_key('k' * 32)
        (self.folder/'cache').mkdir()
        wrong = {'at': 999, 'art': {'title': 'Boris Becker - The Player', 'link': 'https://www.themoviedb.org/movie/1'}}
        (self.folder/'cache'/'index.json').write_text(json.dumps({'titles': {'tv|becker': wrong}, 'images': {}}))
        self.opener.answers['search/tv'] = {'results': [{'id': 4477, 'name': 'Becker', 'poster_path': '/b.jpg'}]}
        self.assertEqual(self.art.lookup('Becker', 'series')['link'], 'https://www.themoviedb.org/tv/4477')

    def test_a_comedy_series_is_not_a_film(self):
        self.assertEqual(guide.programme_kind({'title': 'Becker', 'genre': [0x14], 'episodeOnscreen': 'S05E09'}), 'series')
        self.assertEqual(guide.programme_kind({'title': 'Dune', 'genre': [0x10], 'start': 0, 'stop': 600}), 'movie')

    def test_a_bearer_token_goes_in_a_header(self):
        token = 'eyJ' + 'a' * 40
        self.art.set_key(token)
        url, headers = self.opener.urls[-1]
        self.assertNotIn(token, url)
        self.assertEqual(headers.get('Authorization'), 'Bearer ' + token)

    def test_a_refused_key_is_not_saved(self):
        self.opener.answers['configuration'] = urllib.error.HTTPError('u', 401, 'no', {}, None)
        with self.assertRaisesRegex(ValueError, 'did not accept'):
            self.art.set_key('k' * 32)
        self.assertFalse((self.folder/'a.json').exists())


class FakeProcess:
    def __init__(self, cmd, **kwargs):
        self.cmd, self.stdin, self.stdout, self.killed = cmd, io.BytesIO(), io.BytesIO(b''), False
        self.stderr, self.order = io.BytesIO(b''), []

    def kill(self): self.killed = True; self.order.append('kill')
    def wait(self, timeout=None): return 0
    def poll(self): return 0 if self.killed else None


def ts_packet(pid, payload, start=False):
    body = payload[:184].ljust(184, b'\xff')
    return bytes([0x47, (0x40 if start else 0) | pid >> 8, pid & 255, 0x10]) + body


def section(data):
    return b'\x00' + data          # pointer field, then the table


def h264_ts(nal_types):
    """A tiny transport stream: PAT, PMT naming H.264 on PID 0x100, one PES per picture."""
    pat = section(bytes([0, 0xb0, 13, 0, 1, 0xc1, 0, 0, 0, 1, 0xe0, 0x20]) + b'\0\0\0\0')
    pmt = section(bytes([2, 0xb0, 18, 0, 1, 0xc1, 0, 0, 0xe1, 0, 0xf0, 0, 0x1b, 0xe1, 0, 0xf0, 0]) + b'\0\0\0\0')
    out = ts_packet(0, pat, True) + ts_packet(0x20, pmt, True)
    for t in nal_types:
        pes = b'\0\0\1\xe0\0\0\x80\0\0' + b'\0\0\0\1\x09\xf0' + b'\0\0\1' + bytes([t]) + b'\x88'
        out += ts_packet(0x100, pes, True)
    return out


class BrowserVideoTests(unittest.TestCase):
    def test_bundled_tools_work_without_system_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = web.BrowserVideo(root/'settings.json', which=lambda name: None)
            with patch.object(web, '__file__', str(root/'phoenix-web.py')):
                self.assertEqual(video.tools(), (None, None))
                for name in ('phoenix-ffmpeg', 'phoenix-ffprobe'):
                    (root/name).write_bytes(b'fixture'); (root/name).chmod(0o755)
                self.assertEqual(video.tools(), (str(root/'phoenix-ffmpeg'), str(root/'phoenix-ffprobe')))
                (root/'phoenix-ffprobe').unlink()
                self.assertEqual(video.tools(), (None, None))
            video.which = lambda name: '/usr/bin/'+name
            self.assertEqual(video.tools(), ('/usr/bin/ffmpeg', '/usr/bin/ffprobe'))

    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.video = web.BrowserVideo(Path(folder.name)/'v.json', which=lambda name: '/usr/bin/' + name, popen=FakeProcess)

    def info(self, codec='h264', height=1080, interlaced=True):
        return {'video': codec, 'height': height, 'interlaced': interlaced, 'unknown_order': False, 'audio': 'ac3'}

    def test_h264_is_copied_and_only_the_sound_converted(self):
        self.assertEqual(self.video.plan(self.info()), 'copy')
        cmd = self.video.command('copy', self.info())
        self.assertEqual(cmd[cmd.index('-c:v') + 1], 'copy')
        self.assertEqual(cmd[cmd.index('-c:a') + 1], 'aac')
        self.assertIn('frag_keyframe+empty_moov+default_base_moof', cmd)

    def test_mpeg2_needs_conversion_which_is_sd_only_and_opt_in(self):
        sd = self.info('mpeg2video', 576)
        with self.assertRaisesRegex(web.VideoRefused, 'does not play in browsers'):
            self.video.plan(sd)
        self.video.set_mode('convert')
        self.assertEqual(self.video.plan(sd), 'convert')
        self.assertIn('libx264', self.video.command('convert', sd))
        vf = self.video.command('convert', sd)[self.video.command('convert', sd).index('-vf') + 1]
        self.assertTrue(vf.startswith('field=top,scale=trunc(144*dar/2)*2:288'))
        with self.assertRaisesRegex(web.VideoRefused, 'too much'):
            self.video.plan(self.info('mpeg2video', 1080))
        self.video.set_mode('off')
        with self.assertRaisesRegex(web.VideoRefused, 'off'):
            self.video.plan(self.info())

    def test_one_stream_per_browser_two_in_all_and_one_conversion(self):
        first = self.video.start('a', 'copy', self.info())
        second = self.video.start('a', 'copy', self.info())      # a seek replaces it
        self.assertTrue(first.killed)
        self.assertEqual(second.cmd[:3], ['/usr/bin/nice', '-n', '10'])
        self.video.start('b', 'convert', self.info('mpeg2video', 576))
        with self.assertRaisesRegex(web.VideoRefused, 'Two browsers'):
            self.video.start('c', 'copy', self.info())
        self.video.finish('a', second)
        with self.assertRaisesRegex(web.VideoRefused, 'converted'):
            self.video.start('c', 'convert', self.info('mpeg2video', 576))


    def test_converted_recordings_are_paced_when_ffmpeg_can(self):
        sd = self.info('mpeg2video', 576)
        def helper(text):
            return lambda cmd, **_: type('R', (), {'stdout': text, 'stderr': b''})()
        self.video.run = helper(b'-readrate <speed>  read input\n-readrate_initial_burst <seconds>  burst\n')
        cmd = self.video.command('convert', sd, paced=True)
        self.assertLess(cmd.index('-readrate'), cmd.index('-i'))
        self.assertEqual(cmd[cmd.index('-readrate') + 1], '1.25')
        self.assertEqual(cmd[cmd.index('-readrate_initial_burst') + 1], '8')
        self.assertNotIn('-readrate', self.video.command('convert', sd))          # live channels
        self.assertNotIn('-readrate', self.video.command('copy', self.info(), paced=True))
        self.video.pacing, self.video.run = None, helper(b'-readrate <speed>  read input\n')
        cmd = self.video.command('convert', sd, paced=True)
        self.assertIn('-readrate', cmd)
        self.assertNotIn('-readrate_initial_burst', cmd)
        self.video.pacing, self.video.run = None, helper(b'-re  native rate\n')
        self.assertNotIn('-readrate', self.video.command('convert', sd, paced=True))
        def missing(cmd, **_):
            raise OSError('no ffmpeg')
        self.video.pacing, self.video.run = None, missing
        self.assertIn('libx264', self.video.command('convert', sd, paced=True))
        process = self.video.start('a', 'convert', sd, paced=True)
        self.assertIn('libx264', process.cmd)

    def test_quality_sets_the_converted_picture(self):
        sd = self.info('mpeg2video', 576)
        def vf(quality):
            self.video.set_mode('convert', quality)
            cmd = self.video.command('convert', sd)
            return cmd[cmd.index('-vf') + 1], cmd[cmd.index('-threads') + 1], cmd[cmd.index('-b:a') + 1]
        self.assertEqual(self.video.quality(), 'medium')
        self.assertEqual(vf('low'), ('field=top,scale=trunc(108*dar/2)*2:216:flags=bilinear,setsar=1', '1', '64k'))
        self.assertTrue(vf('medium')[0].startswith('field=top,scale=trunc(144*dar/2)*2:288'))
        self.assertTrue(vf('high')[0].startswith('yadif=0:-1:0,scale=trunc(432*dar/2)*2:432'))
        self.video.set_mode('direct')                       # changing the mode keeps the quality
        self.assertEqual(self.video.quality(), 'high')
        with self.assertRaises(ValueError):
            self.video.set_mode('convert', 'ultra')
        copy = self.video.command('copy', self.info())
        self.assertEqual(copy[copy.index('-b:a') + 1], '128k')

    def test_a_conversion_remembers_what_else_the_box_was_doing(self):
        self.video.start('a', 'convert', self.info('mpeg2video', 576), activity=['recording News'])
        status = self.video.status('a')
        self.assertEqual((status['method'], status['activity']), ('convert', ['recording News']))
        self.video.start('b', 'copy', self.info(), activity=['recording News'])
        self.assertEqual(self.video.status('b')['activity'], [])
        self.assertEqual(self.video.others('a'), 1)

    def test_stopping_kills_before_closing_the_pipes(self):
        process = self.video.start('a', 'copy', self.info())
        closed = []
        process.stdin = type('P', (), {'close': lambda _: closed.append(process.killed)})()
        self.video.finish('a', process)
        self.assertEqual(closed, [True])

    def test_copy_starts_at_the_first_idr_picture(self):
        data = h264_ts([0x01, 0x41, 0x65, 0x41])     # ordinary I/P slices, then an IDR
        at = web.h264_clean_start(data)
        self.assertEqual(at, 4 * 188)
        self.assertIsNone(web.h264_clean_start(h264_ts([0x01, 0x41, 0x41])))
        joined, found = web.WebServer.video_clean_start(data, io.BytesIO(b''))
        self.assertEqual(found, at)
        self.assertEqual(joined[:376], data[:376])          # the stream tables go in front
        self.assertEqual(joined[376:], data[at:])
        unchanged, none = web.WebServer.video_clean_start(h264_ts([1, 1]), io.BytesIO(b''))
        self.assertIsNone(none)


class CpuMonitorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.stat, self.now = self.base/'stat', [100000.0]
        self.write(1000, 800, 100)

    def write(self, total, idle, nice):
        # user nice system idle iowait irq softirq steal
        user = total - idle - nice
        self.stat.write_text('cpu  %d %d 0 %d 0 0 0 0 0 0\ncpu0 1 2 3 4\n' % (user, nice, idle))

    def monitor(self):
        return web.CpuMonitor(self.stat, self.base/'cpu.json', clock=lambda: self.now[0])

    def test_readings_give_busy_and_low_priority_shares(self):
        cpu = self.monitor()
        self.write(2000, 1300, 400)         # 1000 jiffies: 500 idle, 300 nice
        self.assertEqual(cpu.sample(), (50, 30))
        self.assertEqual(cpu.latest(), 50)
        self.write(3000, 2200, 400)
        view = cpu.view(history=True)
        self.assertEqual((view['busy'], view['nice']), (30, 15))    # since the last time it was asked
        self.assertEqual(view['history'], [[100000, 50, 30]])

    def test_history_survives_a_restart_through_run_and_drops_old_readings(self):
        cpu = self.monitor()
        self.write(2000, 1300, 400); cpu.sample()
        cpu.samples.appendleft([int(self.now[0]) - 90000, 10, 0])
        cpu.save()
        again = self.monitor()
        self.assertEqual(list(again.samples), [[100000, 50, 30]])
        self.assertEqual(len(web.CpuMonitor(self.base/'missing', None).samples), 0)

    def test_no_proc_stat_means_unavailable(self):
        cpu = web.CpuMonitor(self.base/'missing', self.base/'none.json')
        cpu.start()
        self.assertIsNone(cpu.thread)
        self.assertFalse(cpu.view()['available'])


class ServerTests(twi.ServerTests):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.server.favourites = web.Favourites(base/'f.json')
        self.server.positions = web.Positions(base/'p.json')
        self.server.video = web.BrowserVideo(base/'v.json', which=lambda name: None)
        self.server.artwork = web.Artwork(base/'a.json', base/'cache', opener=FakeOpener({}))

    def test_favourites_show_in_the_channel_list(self):
        self.pair()
        self.assertEqual(self.req('POST', '/api/favourite', {'channel': CHANNEL, 'favourite': True})[0], 200)
        channels = self.req('GET', '/api/channels')[1]['channels']
        self.assertTrue(next(c for c in channels if c['uuid'] == CHANNEL)['favourite'])
        self.assertEqual(self.req('POST', '/api/favourite', {'channel': 'nope', 'favourite': True})[0], 400)

    def test_recordings_carry_their_resume_position(self):
        self.pair()
        self.assertEqual(self.req('POST', '/api/position', {'uuid': RECORDING, 'position': 600, 'duration': 1800})[0], 200)
        with patch.object(self.c, 'recording_duration', lambda r: 1800):
            finished = self.req('GET', '/api/recordings')[1]['finished']
        self.assertEqual(next(r for r in finished if r['uuid'] == RECORDING)['position'], 600)

    def test_browser_video_needs_pairing_and_ffmpeg(self):
        path = '/media/web/recordings/' + RECORDING + '.mp4'
        self.assertEqual(self.req('GET', path)[0], 401)
        self.pair()
        self.assertEqual(self.req('GET', path)[0], 501)
        self.assertIn('FFmpeg', self.req('GET', '/api/video/status')[1]['message'])
        settings = self.req('GET', '/api/settings/video')[1]
        self.assertFalse(settings['available'])
        self.assertEqual(self.req('POST', '/api/settings/video', {'mode': 'convert'})[1]['ok'], True)
        self.assertEqual(self.server.video.mode(), 'convert')

    def test_processor_use_and_what_a_conversion_competes_with(self):
        self.assertEqual(self.req('GET', '/api/cpu')[0], 401)
        self.pair()
        cpu = self.req('GET', '/api/cpu?history=1')[1]
        self.assertIn('available', cpu)
        self.assertIsInstance(cpu['history'], list)
        now = int(__import__('time').time())
        self.server.api.existing = [{'uuid': 'a' * 32, 'disp_title': 'News', 'sched_status': 'recording', 'start': now - 60, 'stop': now + 600},
                                    {'uuid': 'b' * 32, 'disp_title': 'Film', 'start': now + 300, 'stop': now + 6000},
                                    {'uuid': 'c' * 32, 'disp_title': 'Later', 'start': now + 7200, 'stop': now + 9000}]
        self.server.cpu = type('C', (), {'latest': lambda _: 75})()
        found = self.server.video_activity('me')
        self.assertIn('recording News', found)
        self.assertIn('about to record Film (in 5 min)', found)
        self.assertIn('already 75% busy', found)
        self.assertFalse(any('Later' in f for f in found))
        self.assertEqual(self.req('POST', '/api/settings/video', {'mode': 'convert', 'quality': 'low'})[1]['ok'], True)
        self.assertEqual(self.server.video.quality(), 'low')
        self.assertEqual(self.req('POST', '/api/settings/video', {'quality': 'low'})[0], 400)

    def test_pictures_need_a_key_and_the_page_allows_video(self):
        self.pair()
        self.assertEqual(self.req('GET', '/api/art?title=Gardening&kind=series')[1]['art'], None)
        self.assertEqual(self.req('GET', '/api/art/img/' + 'a' * 40 + '.jpg')[0], 404)
        reply = self.req('GET', '/')[2]
        self.assertIn("media-src 'self'", reply.getheader('Content-Security-Policy'))


def load_tests(loader, tests, pattern):
    """Only this file's tests: ServerTests borrows the web server set-up, not its tests."""
    suite = unittest.TestSuite()
    for case in (ProgrammeKindTests, StoreTests, ArtworkTests, BrowserVideoTests, CpuMonitorTests, TvGuideArtTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    suite.addTests(ServerTests(name) for name in ServerTests.__dict__ if name.startswith('test_'))
    return suite


class TvGuideArtTests(unittest.TestCase):
    def test_the_tv_guide_borrows_the_web_pictures(self):
        class Art:
            asked = []
            def lookup(self, title, kind):
                self.asked.append((title, kind))
                return {'poster': '/api/art/img/' + 'a' * 40 + '.jpg', 'backdrop': ''}
        class Web:
            artwork = Art()
        class Controller:
            web = Web()
        self.assertEqual(hf.guide_art(Controller(), '/api/art?title=Film%0A&kind=movie'), '/art/img/' + 'a' * 40 + '.jpg')
        self.assertEqual(Art.asked, [('Film', 'movie')])
        self.assertEqual(hf.guide_art(object(), '/api/art?title=Film'), '')   # no web interface
        self.assertTrue(hf.ART_PATH.match('/art/img/' + 'b' * 40 + '.png'))
        self.assertFalse(hf.ART_PATH.match('/art/img/../x.png'))


if __name__ == '__main__':
    unittest.main()
