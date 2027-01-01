import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('recording_setup', Path(__file__).resolve().parents[1]/'source/tvheadend/setup.py')
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class DefaultRecordingTests(unittest.TestCase):
    def test_seed_sets_unique_programme_detection_on_default_profile_only(self):
        class API:
            calls = []
            def wait(self): pass
            def grid(self, endpoint):
                return {'passwd/entry/grid': [{'username': 'owner'}],
                        'access/entry/grid': [{'username': 'owner'}],
                        'dvr/config/grid': [{'uuid': 'default-profile', 'name': ''},
                                            {'uuid': 'custom-profile', 'name': 'Custom'}],
                        'mpegts/network/grid': [{'networkname': setup.NETWORK_NAME}]}[endpoint]
            def call(self, endpoint, **params):
                self.calls.append((endpoint, params))
        api = API()
        setup.seed(api, 'owner', 'unused', '127.0.0.1')
        writes = [params['node'] for endpoint, params in api.calls if endpoint == 'idnode/save']
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]['uuid'], 'default-profile')
        self.assertEqual(writes[0]['record'], 14)
        self.assertEqual(writes[0]['storage'], setup.RECORDINGS)


if __name__ == '__main__':
    unittest.main()
