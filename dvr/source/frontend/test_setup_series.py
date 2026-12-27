import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_frontend import FakeAPI, Menu, CHANNEL, RECORDING, isolate_viewing
from test_recording_options import RecordingAPI, RULE, PROFILE
import frontend
import html_frontend as hf


class SeriesAndFocusTests(unittest.TestCase):
    def setUp(self):
        isolate_viewing(self)
        clock = patch.object(frontend, 'when', lambda value: 'MON 01 12:00')
        clock.start(); self.addCleanup(clock.stop)

    def test_new_rule_has_plain_name_and_escaped_title(self):
        api = FakeAPI()
        menu = Menu(api, PROFILE)
        event = dict(api.event, title='Show (2026): A+B?')
        menu.book_series(event)
        conf = json.loads(api.calls[-1][1]['conf'])
        self.assertEqual(conf['name'], event['title'])
        self.assertEqual(frontend.series_name(conf), event['title'])
        self.assertTrue(conf['title'].startswith('^'))

    def test_broadcast_series_link_is_kept_and_new_rule_is_named(self):
        api = FakeAPI()
        api.call = lambda path, params, post=False: (api.calls.append((path, params, post)) or
            ({'uuid': [RECORDING]} if path.endswith('create_by_series') else {}))
        Menu(api, PROFILE).book_series(dict(api.event, serieslinkUri='crid://example.org/series/123'))
        self.assertEqual(api.calls[0][0], 'dvr/autorec/create_by_series')
        self.assertEqual(json.loads(api.calls[1][1]['node']), {'uuid': RECORDING, 'name': 'News'})

    def test_tabs_include_all_rules_and_only_episodes_in_upcoming(self):
        api = RecordingAPI()
        api.rules = [{'uuid': RULE, 'title': r'^Show\ \(2026\)$'},
                     {'uuid': 'e'*32, 'title': '^Missing$', 'name': 'Custom display name'}]
        api.existing[0]['autorec'] = RULE
        menu = Menu(api, PROFILE)
        menu.enter('scheduled')
        self.assertEqual([r[1]['uuid'] for r in menu.items], [RECORDING])
        menu.command('OK')
        self.assertFalse(menu.recording_options.series)
        menu.command('BACK'); menu.command('RIGHT')
        self.assertEqual([r[0] for r in menu.items], ['Custom display name', 'Show (2026)'])
        menu.command('DOWN'); menu.command('OK')
        self.assertTrue(menu.recording_options.series)
        menu.command('BACK'); menu.command('LEFT'); menu.command('RIGHT')
        self.assertEqual(menu.selection, 1)
        controller = hf.Controller(menu)
        view = controller.view()
        self.assertEqual(view['schedule_tabs'], ['Upcoming Recordings', 'Series Recordings'])
        self.assertEqual(view['schedule_tab'], 1)

    def test_tab_failure_retains_previous_tab_and_rows(self):
        api = RecordingAPI()
        menu = Menu(api)
        menu.enter('scheduled')
        before = list(menu.items)
        with patch.object(api, 'rows', side_effect=OSError('offline')):
            with self.assertRaises(OSError): menu.command('RIGHT')
        self.assertEqual(menu.schedule_tab, 0)
        self.assertEqual(menu.items, before)

    def test_live_and_guide_focus_running_background_buffer_without_retuning(self):
        api = FakeAPI()
        original = api.rows
        channels = [{'uuid': 'd'*32, 'number': 1, 'name': 'First'},
                    {'uuid': CHANNEL, 'number': 9, 'name': 'Buffered'}]
        api.rows = lambda path, **kw: channels if path == 'channel/grid' else original(path, **kw)
        menu = Menu(api)
        controller = hf.Controller(menu)
        stream = '/stream/channel/' + CHANNEL + '?profile=pass'
        controller.timeshift = SimpleNamespace(stream=stream, running=lambda value: value == stream)
        menu.enter('live')
        self.assertEqual(menu.items[menu.selection][1]['uuid'], CHANNEL)
        controller._open_guide()
        view = controller.view()
        self.assertEqual(view['guide_channel'], CHANNEL)
        self.assertEqual(view['guide_entry'], 1)
        self.assertIsNone(controller.pending)
        controller.timeshift.running = lambda value: False
        menu.enter('live')
        self.assertEqual(menu.selection, 0)
        controller._open_guide()
        self.assertIsNone(controller.view()['guide_channel'])
        self.assertEqual(api.calls, [])


if __name__ == '__main__':
    unittest.main()
