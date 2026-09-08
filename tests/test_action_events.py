import tempfile
import unittest
from pathlib import Path

from worksignal.action_events import ActionEvents
from worksignal.store import Store


class ActionEventPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.sqlite3')
        self.origin = dict(id='origin', title='Origin', status='BLOCKER', thread_id='owner-a')
        self.dependent = dict(id='dependent', title='Dependent', status='BLOCKER', thread_id='owner-b')
        self.store.import_cards([self.origin, self.dependent])
        self.events = ActionEvents(self.store)
        self.action = dict(id='unlock', kind='unlock_bitwarden', label='Entsperren')
        self.revision = self.store.get('origin')[1]

    def begin(self, request='event'):
        return self.events.begin(request, self.origin, self.revision, self.action,
                                 [(self.origin, self.revision, True),
                                  (self.dependent, self.store.get('dependent')[1], False)])

    def restart(self):
        self.events = ActionEvents(Store(self.store.path))

    def test_completed_pending_result_survives_restart(self):
        self.begin()
        self.assertEqual([], self.events.pending())
        self.assertEqual('awaiting_result', self.events.snapshot()['origin'][0]['delivery_state'])
        self.assertNotIn('dependent', self.events.snapshot())
        self.events.finish('event', 'completed', 'Confirmed unlock.')
        before = self.events.pending()
        self.restart()
        self.assertEqual(before, self.events.pending())
        self.assertEqual({'owner-a', 'owner-b'}, {e['thread'] for e in before})

    def test_restart_turns_running_action_into_unknown_for_origin_only(self):
        self.begin()
        self.restart()
        pending = self.events.pending()
        self.assertEqual(1, len(pending))
        self.assertEqual(('event', 'owner-a', 'unknown'),
                         tuple(pending[0][key] for key in ('event_id', 'thread', 'state')))
        self.assertEqual({'origin'}, set(self.events.snapshot()))
        lookup = self.events.lookup('event', 'origin', self.revision, 'unlock')
        self.assertEqual('unknown', lookup['state'])

    def test_crash_after_claim_stays_unknown_and_never_reclaims(self):
        self.begin()
        self.events.finish('event', 'completed', 'Confirmed unlock.')
        self.assertTrue(self.events.claim('event', 'owner-a'))
        self.assertFalse(self.events.claim('event', 'owner-a'))
        self.restart()
        self.assertFalse(self.events.claim('event', 'owner-a'))
        self.assertEqual(['owner-b'], [e['thread'] for e in self.events.pending()])
        receipt = self.events.snapshot()['origin'][0]
        self.assertEqual('unknown', receipt['delivery_state'])
        self.assertTrue(receipt['delivery_receipt'])

    def test_shared_running_event_preserves_both_explicit_origins(self):
        self.begin()
        other_revision = self.store.get('dependent')[1]
        event = self.events.begin('second-click', self.dependent, other_revision, self.action,
                                  [(self.dependent, other_revision, True)], shared_event='event')
        self.assertEqual('event', event)
        lookup = self.events.lookup('second-click', 'dependent', other_revision, 'unlock')
        self.assertEqual('event', lookup['event_id'])
        self.events.finish('event', 'cancelled', 'Dialog cancelled.')
        self.assertEqual({'owner-a', 'owner-b'}, {e['thread'] for e in self.events.pending()})
        self.assertEqual({'origin', 'dependent'}, set(self.events.snapshot()))

    def test_request_identity_is_bound_to_card_revision_and_action(self):
        self.assertIsNone(self.events.lookup('missing', 'origin', self.revision, 'unlock'))
        self.begin()
        self.assertEqual('event', self.events.lookup('event', 'origin', self.revision, 'unlock')['event_id'])
        for card, revision, action in [('different', self.revision, 'unlock'),
                                       ('origin', 'old-revision', 'unlock'),
                                       ('origin', self.revision, 'other-action')]:
            with self.subTest(card=card, revision=revision, action=action):
                with self.assertRaises(ValueError):
                    self.events.lookup('event', card, revision, action)

    def test_result_context_retains_owner_and_revision_captured_at_start(self):
        self.begin()
        changed = {**self.origin, 'thread_id': 'different-owner', 'title': 'Updated title'}
        self.store.import_cards([changed, self.dependent])
        self.events.finish('event', 'completed', 'Confirmed unlock.')
        origin_result = next(e for e in self.events.pending() if e['thread'] == 'owner-a')
        self.assertEqual([dict(card_id='origin', title='Origin', revision=self.revision)],
                         origin_result['cards'])
        self.assertNotIn('different-owner', {e['thread'] for e in self.events.pending()})

    def test_explicit_retry_reopens_only_blocked_receipt_for_its_original_owner(self):
        self.begin()
        self.events.finish('event', 'completed', 'Confirmed unlock.')
        for thread, state in [('owner-a', 'blocked'), ('owner-b', 'delivered')]:
            self.events.claim('event', thread)
            self.events.delivered('event', thread, state, 'Saved receipt')
        self.assertEqual([], self.events.pending())
        with self.assertRaises(ValueError):
            self.events.retry('event', 'missing-card', 'owner-a')
        with self.assertRaises(ValueError):
            self.events.retry('event', 'origin', 'changed-owner')
        self.assertEqual('blocked', self.events.snapshot()['origin'][0]['delivery_state'])

        self.events.retry('event', 'origin', 'owner-a')
        self.assertEqual(['owner-a'], [e['thread'] for e in self.events.pending()])
        self.assertEqual('delivered', self.events.snapshot()['dependent'][0]['delivery_state'])
        self.assertEqual('completed', self.events.snapshot()['origin'][0]['state'])
        self.assertTrue(self.events.claim('event', 'owner-a'))

    def test_explicit_retry_cannot_reopen_sending_delivered_or_unknown_receipts(self):
        for state in ('sending', 'delivered', 'unknown'):
            with self.subTest(state=state):
                self.begin(state)
                self.events.finish(state, 'completed', 'Confirmed unlock.')
                self.events.claim(state, 'owner-a')
                self.events.delivered(state, 'owner-a', state, 'Saved receipt')
                with self.assertRaises(ValueError):
                    self.events.retry(state, 'origin', 'owner-a')
                self.assertFalse(self.events.claim(state, 'owner-a'))
