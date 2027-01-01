"""Recording controls against TVH-shaped class/load responses; no device writes."""
import copy
import json
import unittest
from unittest.mock import patch

import test_frontend
from test_frontend import CHANNEL, RECORDING, FakeAPI, Menu
import html_frontend as hf

PROFILE, RULE = 'c' * 32, 'd' * 32


def prop(key, value=0, choices=None, **kw):
    return dict(id=key, value=value, **({'enum': choices} if choices is not None else {}), **kw)


class RecordingAPI(FakeAPI):
    def __init__(self):
        super().__init__()
        padding = [{'key': -1, 'val': 'Use DVR configuration'},
                   {'key': 0, 'val': 'No padding'}, {'key': 7, 'val': '7 minutes'}]
        self.profiles = [{'uuid': PROFILE, 'name': '', 'storage': '/recordings'}]
        self.existing = [dict(uuid=RECORDING, start=100, stop=200, title='Show', channel=CHANNEL)]
        self.rules = []
        self.props = {
            PROFILE: [prop(k, choices=[{'key': 0, 'val': 'Never'}, {'key': 37, 'val': 'Server choice'}])
                      for k, _ in test_frontend.controller.RecordingOptions.PROFILE],
            RECORDING: [prop(k, -1, padding) for k in ('start_extra', 'stop_extra')],
            RULE: [prop(k, -1, padding) for k in ('start_extra', 'stop_extra')] +
                  [prop('minseason'), prop('maxseason'),
                   prop('btype', choices=[{'key': 18, 'val': 'Any'},
                                         {'key': 29, 'val': 'New / premiere'},
                                         {'key': 31, 'val': 'New / premiere / unknown'}]),
                   prop('record', choices=[{'key': 51, 'val': 'Record all'},
                                          {'key': 61, 'val': 'Different episode number'}])]
        }
        self.reject = False

    def rows(self, path, **kwargs):
        if path == 'dvr/config/grid':
            return copy.deepcopy(self.profiles)
        if path == 'dvr/autorec/grid':
            return copy.deepcopy(self.rules)
        return super().rows(path, **kwargs)

    def call(self, path, params=None, post=False):
        self.calls.append((path, params, post))
        if path.endswith('/class'):
            return {'props': []}
        if path == 'idnode/load':
            return {'entries': [{'uuid': params['uuid'], 'params': copy.deepcopy(self.props[params['uuid']])}]}
        if path == 'idnode/save':
            if self.reject:
                return {'error': 'No access'}
            node = json.loads(params['node'])
            for row in self.existing:
                if row['uuid'] == node['uuid']: row.update({k:v for k,v in node.items() if k != 'uuid'})
            for p in self.props[node['uuid']]:
                if p['id'] in node:
                    p['value'] = node[p['id']]
            return {}
        if path == 'dvr/config/create':
            self.profiles.append({'uuid': PROFILE, 'name': params['name']})
            return {'uuid': PROFILE}
        if path == 'epg/events/load':
            return {'entries': [dict(seasonNumber=4)]}
        if self.reject:
            return {'error': 'No access'}
        if path == 'dvr/entry/cancel':
            self.existing = [r for r in self.existing if r['uuid'] != params['uuid']]
        if path == 'idnode/delete':
            self.rules = [r for r in self.rules if r['uuid'] != params['uuid']]
            self.existing = [r for r in self.existing if r.get('autorec') != params['uuid']]
        return {}


class RecordingOptionsTests(unittest.TestCase):
    def setUp(self):
        test_frontend.isolate_viewing(self)
        self.api = RecordingAPI()
        self.menu = Menu(self.api, PROFILE)
        p = patch.object(test_frontend.controller, 'when', lambda t: str(t))
        p.start(); self.addCleanup(p.stop)

    def choose(self, key):
        self.menu.selection = next(i for i, row in enumerate(self.menu.items) if row[1] == key)
        self.menu.command('OK')

    def save(self, values):
        self.choose(values)
        return json.loads([p['node'] for path, p, _ in self.api.calls if path == 'idnode/save'][-1])

    def series(self, **extra):
        self.api.rules = [dict(uuid=RULE, title='^Show$', enabled=True)]
        self.api.existing[0].update(autorec=RULE, **extra)
        self.menu.enter('scheduled')
        self.menu.command('RIGHT')
        self.menu.command('OK')

    def test_profile_reuses_seeded_default_and_all_four_fields(self):
        self.menu.enter('recording-options')
        self.assertEqual([k for _, k in self.menu.items[:-1]], [k for k, _ in self.menu.recording_options.PROFILE])
        for field, _ in self.menu.recording_options.PROFILE:
            self.choose(field)
            self.assertEqual(self.menu.page, 'recording-choice')
            self.assertEqual(self.save({field: 37}), {'uuid': PROFILE, field: 37})
        self.assertFalse(any(path == 'dvr/config/create' for path, _, _ in self.api.calls))

    def test_missing_profile_created_once_with_recording_storage(self):
        self.api.profiles = []
        self.menu.enter('recording-options')
        self.menu.refresh()
        creates = [p for path, p, _ in self.api.calls if path == 'dvr/config/create']
        self.assertEqual(len(creates), 1)
        self.assertEqual(creates[0]['name'], 'default')
        self.assertTrue(json.loads(creates[0]['conf'])['storage'].endswith('/recordings'))

    def test_single_padding_uses_server_key_and_only_selected_field(self):
        self.menu.enter('scheduled'); self.menu.command('OK')
        self.assertEqual(self.menu.page, 'recording-edit')
        self.choose('start_extra')
        self.assertEqual(self.save({'start_extra': 7}), {'uuid': RECORDING, 'start_extra': 7})

    def test_back_and_cancel_never_write(self):
        self.menu.enter('recording-options'); self.choose('removal-days')
        self.menu.command('BACK')
        self.choose('pre-extra-time'); self.choose('back')
        self.assertFalse(any(post for _, _, post in self.api.calls))

    def test_rejected_save_stays_in_selector_and_preserves_value(self):
        self.menu.enter('recording-options'); self.choose('removal-days')
        self.api.reject = True
        with self.assertRaisesRegex(ValueError, 'rejected'):
            self.save({'removal-days': 37})
        self.assertEqual(self.menu.page, 'recording-choice')
        self.assertEqual(self.menu.recording_options.values['removal-days'], 0)

    def test_series_padding_targets_rule(self):
        self.series(); self.choose('stop_extra')
        self.assertEqual(self.save({'stop_extra': 7}), {'uuid': RULE, 'stop_extra': 7})

    def test_current_season_sets_both_bounds_and_all_seasons_clears_them(self):
        self.series(episode_disp='S03E07'); self.choose('season-settings')
        self.assertIn('Season 3', self.menu.items[0][0])
        self.assertEqual(self.save({'minseason': 3, 'maxseason': 3}),
                         {'uuid': RULE, 'minseason': 3, 'maxseason': 3})
        self.choose('season-settings'); self.save({'minseason': 0, 'maxseason': 0})

    def test_season_from_broadcast_epg(self):
        self.series(broadcast=123); self.choose('season-settings')
        self.assertIn('Season 4', self.menu.items[0][0])

    def test_missing_epg_season_does_not_offer_current_season(self):
        self.series(); self.choose('season-settings')
        self.assertEqual(self.menu.items[0][0], 'Record all seasons')
        self.assertIn('unavailable in the EPG', self.menu.message)

    def test_expired_broadcast_still_allows_all_seasons(self):
        import urllib.error
        self.series(broadcast=123)
        original = self.api.call
        def expired(path, *args, **kw):
            if path == 'epg/events/load':
                raise urllib.error.HTTPError('http://localhost/', 404, 'Gone', {}, None)
            return original(path, *args, **kw)
        self.api.call = expired
        self.choose('season-settings')
        self.assertEqual(self.menu.items[0][0], 'Record all seasons')

    def test_backend_without_season_filter_is_explained(self):
        self.api.props[RULE] = [p for p in self.api.props[RULE] if p['id'] != 'maxseason']
        self.series(seasonNumber=2); self.choose('season-settings')
        self.assertEqual(self.menu.page, 'recording-edit')
        self.assertIn('unavailable', self.menu.message)

    def test_episode_labels_keep_server_values_and_unknown_choice(self):
        self.series(); self.choose('btype')
        self.assertEqual([name for name, _ in self.menu.items[:3]],
                         ['Record all episodes', 'Record new episodes only', 'New / premiere / unknown'])
        self.assertEqual(self.save({'btype': 29}), {'uuid': RULE, 'btype': 29})

    def test_duplicate_handling_uses_server_options(self):
        self.series(); self.choose('record')
        self.save({'record': 61})

    def test_missing_or_readonly_option_cannot_be_changed(self):
        self.api.props[PROFILE][0]['rdonly'] = True
        self.api.props[PROFILE] = self.api.props[PROFILE][:1]
        self.menu.enter('recording-options')
        for field in ('removal-days', 'remove-after-playback'):
            self.choose(field)
            self.assertEqual(self.menu.page, 'recording-options')
            self.assertIn('unavailable', self.menu.message)

    def test_series_rule_with_no_upcoming_events_remains_manageable(self):
        self.api.existing = []
        self.api.rules = [dict(uuid=RULE, title='^Show$')]
        self.menu.enter('scheduled')
        self.assertEqual(self.menu.items, [])
        self.menu.command('RIGHT')
        self.assertEqual(len(self.menu.items), 1)
        self.menu.command('OK')
        self.assertTrue(self.menu.recording_options.series)

    def test_red_is_revision_guarded_and_cancel_is_safe(self):
        self.menu.enter('scheduled')
        c = hf.Controller(self.menu)
        c.delete_key(c.revision - 1)
        self.assertEqual(self.menu.page, 'scheduled')
        c.delete_key(c.revision)
        self.assertEqual(self.menu.page, 'recording-delete')
        c.command(c.revision, 'OK')
        self.assertEqual(self.menu.page, 'scheduled')
        self.assertFalse(any(post for _, _, post in self.api.calls))

    def test_skip_one_series_episode_keeps_disabled_spawn_and_rule(self):
        self.series(); self.menu.command('BACK')
        self.menu.command('LEFT')
        self.menu.recording_options.delete(self.menu, self.menu.items[0][1])
        self.choose('episode')
        saves = [json.loads(p['node']) for path,p,_ in self.api.calls if path == 'idnode/save']
        self.assertEqual(saves[-1], {'uuid': RECORDING, 'enabled': False})
        self.assertFalse(self.api.existing[0]['enabled'])
        self.assertFalse(any(path == 'dvr/entry/cancel' for path,_,_ in self.api.calls))
        self.assertEqual(self.menu.items, [])
        self.assertEqual(len(self.api.rules), 1)
        self.assertEqual(self.menu.page, 'scheduled')

    def test_explicit_record_reenables_a_skipped_episode_without_a_second_rule(self):
        self.api.existing[0].update(enabled=False, autorec=RULE, start=self.api.event['start'], channel=CHANNEL)
        self.assertEqual(self.menu.book(self.api.event), 'RECORDING SCHEDULED')
        self.assertTrue(self.api.existing[0]['enabled'])
        self.assertFalse(any(path in ('dvr/entry/create_by_event','dvr/autorec/create') for path,_,_ in self.api.calls))

    def test_delete_series_targets_only_autorec_and_clears_booking_cache(self):
        self.series(); self.menu.command('BACK')
        self.menu.booked.add(123); self.menu.series_booked.add('show')
        self.menu.recording_options.delete(self.menu, self.menu.items[0][1])
        self.choose('series')
        self.assertIn(('idnode/delete', {'uuid': RULE}, True), self.api.calls)
        self.assertEqual(self.menu.items, [])
        self.assertFalse(self.menu.booked or self.menu.series_booked)

    def test_rejected_delete_keeps_confirmation(self):
        self.menu.enter('scheduled')
        self.menu.recording_options.delete(self.menu, self.menu.items[0][1])
        self.api.reject = True
        with self.assertRaises(ValueError):
            self.choose('episode')
        self.assertEqual(self.menu.page, 'recording-delete')


if __name__ == '__main__':
    unittest.main()
