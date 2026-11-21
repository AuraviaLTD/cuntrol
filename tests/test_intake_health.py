import json
import tempfile
import unittest
from pathlib import Path

from cuntrol.intake_health import intake_health


class IntakeHealthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'health.json'
        self.config = {'gmail_intake': {'health_path': str(self.path)}}
        self.health = dict(checked_at=1000, dispatch='awaiting_triage',
                           messages={'pending': 40, 'urgent': 2}, batches={'accepted': 1},
                           last_hook='private', latest_batch={'receipt': 'private'})

    def read(self):
        self.path.write_text(json.dumps(self.health))
        return intake_health(self.config, now=1000)

    def test_accepted_is_not_completed_and_counts_include_urgent(self):
        result = self.read()
        self.assertEqual(42, result['pending'])
        self.assertIn('Abschluss steht aus', result['message'])
        self.assertNotIn('private', json.dumps(result))

    def test_stale_even_when_previous_health_says_quiet(self):
        self.health.update(checked_at=879, dispatch='quiet')
        self.assertIn('veraltet', self.read()['message'])

    def test_future_and_malformed_timestamps_fail_closed(self):
        for checked in (1061, True, '1000', float('nan')):
            self.health['checked_at'] = checked
            self.assertEqual('warning', self.read()['state'])

    def test_held_and_ambiguous_batches_do_not_claim_progress(self):
        for dispatch, batches in [('held:ValueError', {}), ('unknown', {}), ('quiet', {'recovery_blocked': 1})]:
            self.health.update(dispatch=dispatch, batches=batches)
            self.assertIn('Zustellung muss geprüft', self.read()['message'])

    def test_missing_corrupt_oversized_and_symlink_are_warnings(self):
        self.assertEqual('warning', intake_health(self.config)['state'])
        for raw in ('{', 'x' * 65537, '[]'):
            self.path.write_text(raw)
            self.assertEqual('warning', intake_health(self.config)['state'])
        self.path.unlink()
        self.path.symlink_to(Path(self.temp.name) / 'target')
        self.assertEqual('warning', intake_health(self.config)['state'])

    def test_bad_counts_and_unrecognized_status_are_not_echoed(self):
        for key, value in [('messages', {'pending': -1}), ('messages', {'pending': True}), ('dispatch', 'secret provider error')]:
            original = self.health.copy()
            self.health[key] = value
            result = self.read()
            self.assertEqual('warning', result['state'])
            self.assertNotIn('secret', result['message'])
            self.health = original

    def test_disabled_and_normal_queue(self):
        self.assertIsNone(intake_health({}))
        self.health.update(dispatch='cooldown', batches={})
        self.assertIn('nächste', self.read()['message'])
        self.health['messages'] = {}
        self.assertIn('keinen offenen Rückstand', self.read()['message'])

    def test_fresh_status_does_not_hide_overdue_batch(self):
        self.config['gmail_intake']['stall_seconds'] = 600
        self.health['oldest_active_at'] = 401
        self.assertEqual('info', self.read()['state'])
        self.health['oldest_active_at'] = 400
        result = self.read()
        self.assertEqual('warning', result['state'])
        self.assertIn('10 Minuten', result['message'])
        self.assertIn('bestätigten Abschluss', result['message'])
        self.assertNotIn('private', json.dumps(result))
        self.health.update(dispatch='cooldown', batches={}, oldest_active_at=None)
        self.assertEqual('info', self.read()['state'])

    def test_invalid_batch_age_and_threshold_fail_closed(self):
        for value in (True, -1, 'secret timestamp', float('nan'), 1061):
            self.health['oldest_active_at'] = value
            result = self.read()
            self.assertEqual('warning', result['state'])
            self.assertNotIn('secret', result['message'])
        self.health['oldest_active_at'] = None
        for value in (True, 299, 86401, 'secret threshold'):
            self.config['gmail_intake']['stall_seconds'] = value
            self.assertEqual('warning', self.read()['state'])

    def test_pending_deadline_distinguishes_normal_wait_from_missed_dispatch(self):
        self.health.update(dispatch='cooldown', batches={}, pending_dispatch_due_at=881)
        self.assertEqual('info', self.read()['state'])
        self.health['pending_dispatch_due_at'] = 880
        result = self.read()
        self.assertEqual('warning', result['state'])
        self.assertIn('Einplanung ist überfällig', result['message'])
        self.assertIn('kein laufender Batch', result['message'])
        self.assertNotIn('private', json.dumps(result))
        self.health['pending_dispatch_due_at'] = 1300
        result = self.read()
        self.assertEqual('info', result['state'])
        self.assertEqual(1300, result['pending_dispatch_due_at'])
        self.health.update(dispatch='awaiting_triage', batches={'accepted': 1}, pending_dispatch_due_at=None)
        self.assertNotIn('pending_dispatch_due_at', self.read())

    def test_invalid_pending_deadline_never_claims_normal_wait(self):
        self.health.update(dispatch='cooldown', batches={})
        for value in (True, -1, 'secret deadline', float('nan'), 1e300):
            self.health['pending_dispatch_due_at'] = value
            result = self.read()
            self.assertEqual('warning', result['state'])
            self.assertNotIn('secret', result['message'])
        self.health.update(pending_dispatch_due_at=880, batches={'accepted': 1})
        self.assertEqual('warning', self.read()['state'])
