import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from cuntrol.paperclip_health import projection_health


class ProjectionHealthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'health.json'
        self.config = {'paperclip_projection': {'health_path': str(self.path)}}

    def read(self, age=0, **fields):
        health = dict(state='ok', at=datetime.fromtimestamp(1000-age, timezone.utc).isoformat())
        health.update(fields)
        self.path.write_text(json.dumps(health))
        return projection_health(self.config, now=1000)

    def test_fresh_only_until_two_minutes_and_bounded_clock_skew(self):
        self.assertIsNone(self.read(120))
        self.assertIsNotNone(self.read(121))
        self.assertIsNone(self.read(-60))
        self.assertIsNotNone(self.read(-61))
        self.assertIsNotNone(self.read(at='1970-01-01T00:16:40'))

    def test_explicit_failure_and_invalid_status_never_echo_raw_data(self):
        for fields in ({'state':'stale', 'reason':'private provider trace'}, {'state':'ok','at':True}, {'state':'ok','at':'private timestamp'}):
            result = self.read(**fields)
            self.assertEqual('warning', result['state'])
            self.assertNotIn('private', json.dumps(result))

    def test_missing_corrupt_oversize_and_symlink_fail_closed(self):
        self.assertIsNotNone(projection_health(self.config))
        for body in ('[]', '{', 'x'*65537):
            self.path.write_text(body)
            self.assertIsNotNone(projection_health(self.config))
        self.path.unlink()
        self.path.symlink_to(Path(self.temp.name)/'target')
        self.assertIsNotNone(projection_health(self.config))

    def test_disabled_is_compatible(self):
        self.assertIsNone(projection_health({}))
