"""Tuner signal from the tuner manager's /status, for the TV diagnostics panel."""
import json
import unittest
from unittest.mock import patch

import test_frontend  # noqa: F401  (registers the controller module as 'frontend')
import html_frontend as hf


class Reply:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size):
        return self.body[:size]


STATUS = {'version': 1, 'slots': [
    {'tuner': 1, 'state': 'streaming', 'mode': 'mux', 'live': 0, 'strength': 90, 'quality': 80},
    {'tuner': 2, 'state': 'idle', 'mode': 'service', 'live': 0, 'strength': None, 'quality': None},
    {'tuner': 3, 'state': 'idle', 'mode': 'service', 'live': 0, 'strength': None, 'quality': None},
    {'tuner': 4, 'state': 'streaming', 'mode': 'service', 'live': 1, 'strength': 62, 'quality': 48}]}


class ManagerTunersTests(unittest.TestCase):
    def test_reads_slots_and_tolerates_a_missing_manager(self):
        with patch.object(hf, '_manager_open', return_value=Reply(json.dumps(STATUS).encode())) as opened:
            self.assertEqual(hf.manager_tuners()[3]['strength'], 62)
        self.assertEqual(opened.call_args[0][0], 'http://127.0.0.1:9990/status')
        self.assertEqual(opened.call_args[0][1], 1)
        with patch.object(hf, '_manager_open', side_effect=OSError):
            self.assertIsNone(hf.manager_tuners())
        with patch.object(hf, '_manager_open', return_value=Reply(b'[1]')):
            self.assertIsNone(hf.manager_tuners())


class DiagnosticsTests(unittest.TestCase):
    def controller(self):
        c = hf.Controller.__new__(hf.Controller)   # _diagnostics needs only timeshift
        c.timeshift = None
        return c

    def test_live_tuner_signal_is_shown_as_percent(self):
        c = self.controller()
        with patch.object(hf, 'manager_tuners', return_value=STATUS['slots']):
            c._diagnostics()
        self.assertEqual(c.diagnostics, {'strength': '62%', 'quality': '48%'})

    def test_no_live_tuner_or_no_reading_leaves_signal_unavailable(self):
        c = self.controller()
        idle = [dict(s, state='idle') if s['live'] else s for s in STATUS['slots']]
        for slots in (None, idle, [dict(STATUS['slots'][3], strength=None, quality=None)]):
            with patch.object(hf, 'manager_tuners', return_value=slots):
                c._diagnostics()
            self.assertEqual(c.diagnostics, {}, slots)

    def test_invalid_readings_are_unavailable_in_tv_and_web_views(self):
        c = self.controller()
        for value in (-1,101,True,'80'):
            slots = [dict(STATUS['slots'][3],strength=value,quality=value)]
            with patch.object(hf,'manager_tuners',return_value=slots):
                c._diagnostics();web=c.web_tuners()
            self.assertEqual(c.diagnostics,{})
            self.assertIsNone(web[0]['strength']);self.assertIsNone(web[0]['quality'])

    def test_web_labels_use_manager_tuner_ids(self):
        c = self.controller()
        with patch.object(hf,'manager_tuners',return_value=[STATUS['slots'][0],STATUS['slots'][3]]):
            rows=c.web_tuners()
        self.assertEqual(rows[0]['name'],'Tuner 1')
        self.assertEqual(rows[1]['name'],'Tuner 4 (live TV)')


if __name__ == '__main__':
    unittest.main()
