import json
from pathlib import Path
import tempfile
import unittest

from cuntrol.controller_health import controller_health


class ControllerHealthTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'health.json'
        self.config = {'paperclip_autonomy': {'health_path': str(self.path)}}

    def read(self, **fields):
        self.path.write_text(json.dumps(dict(checked_at=3000, state='ok', **fields)))
        return controller_health(self.config, now=3000)

    def test_current_success_is_quiet_and_error_never_exposes_details(self):
        self.assertEqual(self.read(), {'state': 'ok', 'message': ''})
        self.path.write_text(json.dumps(dict(checked_at=3000, state='error', error='private provider token')))
        result = controller_health(self.config, now=3000)
        self.assertEqual(result['state'], 'warning')
        self.assertIn('fehlgeschlagen', result['message'])
        self.assertNotIn('private', json.dumps(result))

    def test_stopped_timer_eventually_warns(self):
        self.path.write_text('{"checked_at": 899, "state": "ok"}')
        self.assertIn('überfällig', controller_health(self.config, now=3000)['message'])

    def test_corrupt_missing_oversized_symlink_and_special_files_warn(self):
        self.assertEqual(controller_health(self.config)['state'], 'warning')
        for content in ('{', '[]', 'null', 'x' * 4097):
            self.path.write_text(content)
            self.assertEqual(controller_health(self.config)['state'], 'warning')
        self.path.unlink()
        self.path.symlink_to('target')
        self.assertEqual(controller_health(self.config)['state'], 'warning')
        self.path.unlink()
        self.path.mkdir()
        self.assertEqual(controller_health(self.config)['state'], 'warning')

    def test_invalid_timestamp_state_and_settings_fail_closed(self):
        for checked in (True, 'secret', float('nan'), 3061):
            self.path.write_text(json.dumps({'checked_at': checked, 'state': 'ok'}))
            self.assertEqual(controller_health(self.config, now=3000)['state'], 'warning')
        self.path.write_text('{"checked_at": 3000, "state": "private"}')
        self.assertNotIn('private', json.dumps(controller_health(self.config, now=3000)))
        for limit in (True, 1199, 86401, 'secret'):
            self.config['paperclip_autonomy']['stale_seconds'] = limit
            self.assertEqual(controller_health(self.config, now=3000)['state'], 'warning')
        self.assertIsNone(controller_health({}))
