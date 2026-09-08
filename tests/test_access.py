import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from worksignal.access import deliver_action_results
from worksignal.action_events import ActionEvents
from worksignal.desktop import DeliveryError
from worksignal.store import Store


class ActionResultDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.sqlite3')
        self.cards = [dict(id=card, title=title, project='Demo', status='BLOCKER',
                           thread_id=owner, visibility=visibility)
                      for card, title, owner, visibility in [
                          ('origin', 'Private origin title', 'owner-a', 'private'),
                          ('same-owner', 'Related private title', 'owner-a', 'private'),
                          ('other-owner', 'Team dependency title', 'owner-b', 'team')]]
        self.store.import_cards(self.cards)
        self.events = ActionEvents(self.store)
        self.action = dict(id='unlock', kind='unlock_bitwarden', label='Entsperren')
        self.desktop = Mock()
        self.desktop.send.return_value = 'confirmed turn'

    def begin(self, event_id='event', state='completed', action=None):
        targets = [(card, self.store.get(card['id'])[1], i == 0)
                   for i, card in enumerate(self.cards)]
        self.events.begin(event_id, self.cards[0], targets[0][1],
                          action or self.action, targets)
        self.events.finish(event_id, state, 'Synthetic action result.')

    def test_previous_answer_does_not_suppress_results_and_origin_fanout_share_one_send(self):
        revision = self.store.get('origin')[1]
        self.store.begin_reply('ordinary-answer', 'origin', revision, 'Already authorized work.')
        self.store.finish_reply('ordinary-answer', 'delivered', 'ordinary receipt')
        before = self.store.snapshot()
        self.begin()

        self.assertEqual(2, deliver_action_results(self.events, self.desktop))
        self.assertEqual(2, self.desktop.send.call_count)
        self.assertEqual({'owner-a', 'owner-b'},
                         {call.args[0] for call in self.desktop.send.call_args_list})
        self.assertTrue(all(items[0]['delivery_state'] == 'delivered'
                            for items in self.events.snapshot().values()))
        self.assertEqual(before, self.store.snapshot())

        self.assertEqual(0, deliver_action_results(self.events, self.desktop))
        self.events = ActionEvents(Store(self.store.path))
        self.assertEqual(0, deliver_action_results(self.events, self.desktop))
        self.begin('new-explicit-event')
        self.assertEqual(2, deliver_action_results(self.events, self.desktop))
        message_ids = [call.args[2] for call in self.desktop.send.call_args_list]
        self.assertEqual(4, len(set(message_ids)))

    def test_each_owner_receives_only_its_own_card_context(self):
        self.begin()
        deliver_action_results(self.events, self.desktop)
        calls = {call.args[0]: call.args[1] for call in self.desktop.send.call_args_list}
        context_a = json.loads(calls['owner-a'].rsplit('\n', 1)[1])
        context_b = json.loads(calls['owner-b'].rsplit('\n', 1)[1])
        self.assertEqual({'origin', 'same-owner'}, {c['card_id'] for c in context_a['cards']})
        self.assertEqual({'other-owner'}, {c['card_id'] for c in context_b['cards']})
        self.assertNotIn('Private origin title', calls['owner-b'])
        self.assertNotIn('Related private title', calls['owner-b'])
        self.assertNotIn('Team dependency title', calls['owner-a'])
        self.assertTrue(all(set(card) == {'card_id', 'title', 'revision'}
                            for event in (context_a, context_b) for card in event['cards']))

    def test_cancelled_result_goes_only_to_origin_without_success_instruction(self):
        self.begin(state='cancelled')
        self.assertEqual(1, deliver_action_results(self.events, self.desktop))
        self.desktop.send.assert_called_once()
        thread, prompt, _ = self.desktop.send.call_args.args
        self.assertEqual('owner-a', thread)
        data = json.loads(prompt.rsplit('\n', 1)[1])
        self.assertEqual(['origin'], [card['card_id'] for card in data['cards']])
        self.assertEqual('cancelled', data['state'])
        self.assertIn('keinen bestätigten Erfolg', prompt)
        self.assertIn('nicht selbst erneut', prompt)
        self.assertEqual({'origin'}, set(self.events.snapshot()))

    def test_opened_result_does_not_claim_login_or_task_completion(self):
        for kind in ('open_url', 'open_task'):
            with self.subTest(kind=kind):
                self.begin(kind, 'opened', dict(id=kind, kind=kind, label='Öffnen'))
                self.assertEqual(1, deliver_action_results(self.events, self.desktop))
                prompt = self.desktop.send.call_args.args[1]
                data = json.loads(prompt.rsplit('\n', 1)[1])
                self.assertEqual('opened', data['state'])
                self.assertEqual(kind, data['kind'])
                self.assertIn('weder eine erfolgreiche Anmeldung', prompt)
                self.assertIn('noch den Abschluss einer Aufgabe', prompt)

    def test_delivery_failures_are_recorded_without_retry_after_restart(self):
        failures = [(DeliveryError('uncertain', ambiguous=True), 'unknown'),
                    (DeliveryError('not connected'), 'blocked'),
                    (RuntimeError('unexpected adapter failure'), 'unknown')]
        for index, (failure, expected) in enumerate(failures):
            with self.subTest(state=expected, failure=type(failure).__name__):
                event_id = 'failure-' + str(index)
                self.begin(event_id)
                self.desktop.send.side_effect = failure
                self.assertEqual(2, deliver_action_results(self.events, self.desktop))
                count = self.desktop.send.call_count
                self.events = ActionEvents(Store(self.store.path))
                self.assertEqual(0, deliver_action_results(self.events, self.desktop))
                self.assertEqual(count, self.desktop.send.call_count)
                for items in self.events.snapshot().values():
                    result = next(item for item in items if item['event_id'] == event_id)
                    self.assertEqual(expected, result['delivery_state'])

    def test_concurrent_pollers_claim_each_event_owner_only_once(self):
        self.begin()
        pending = self.events.pending
        barrier = threading.Barrier(2)

        def simultaneous_pending():
            results = pending()
            barrier.wait(timeout=5)
            return results

        with patch.object(self.events, 'pending', side_effect=simultaneous_pending):
            with ThreadPoolExecutor(max_workers=2) as pool:
                attempts = list(pool.map(lambda _: deliver_action_results(self.events, self.desktop), range(2)))
        self.assertEqual(2, sum(attempts))
        self.assertEqual(2, self.desktop.send.call_count)
        self.assertEqual(0, deliver_action_results(self.events, self.desktop))
