import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cuntrol.access import deliver_action_results
from cuntrol.action_events import ActionEvents
from cuntrol.desktop import DeliveryError
from cuntrol.server import App, reply_progress
from cuntrol.store import Store


class ReplyQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        source = self.root / 'records'
        source.mkdir()
        self.card = dict(id='task:queue', title='Synthetic queue test', project='Test', status='BLOCKER',
                         outcome='Waiting', next='Continue', thread_id='owner', visibility='team', team_safe=True)
        (source / 'card.json').write_text(json.dumps(self.card))
        self.app = App(dict(sources=[dict(path=str(source), visibility='team')]), self.root / 'state')
        self.app.desktop = Mock()
        self.store = self.app.store
        self.card, self.revision = self.store.get(self.card['id'])

    def tearDown(self):
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def queue(self, reply_id='reply'):
        self.store.begin_reply(reply_id, self.card['id'], self.revision, 'A real instruction')
        failure = DeliveryError('Connection unavailable')
        failure.retryable = True
        self.app.desktop.send.side_effect = failure
        with patch('cuntrol.store.time.time', return_value=100):
            self.app.deliver_reply(self.card, self.revision, 'A real instruction', reply_id)

    def claim(self):
        with patch('cuntrol.store.time.time', return_value=1000):
            return self.store.claim_queued_reply()

    def test_known_predispatch_failure_waits_then_sends_same_id_once(self):
        self.queue()
        self.assertEqual('queued', self.store.snapshot()[0]['replies'][0]['state'])
        with patch('cuntrol.store.time.time', return_value=101):
            self.assertIsNone(self.store.claim_queued_reply())
        claimed = self.claim()
        self.assertEqual('reply', claimed['id'])
        self.assertIsNone(self.claim())
        self.app.desktop.send.side_effect = None
        self.app.desktop.send.return_value = 'confirmed'
        self.app.deliver_reply(claimed['source_card'], claimed['revision'], claimed['body'], claimed['id'])
        self.assertEqual('delivered', self.store.snapshot()[0]['replies'][0]['state'])
        self.assertEqual(['reply', 'reply'], [call.args[2] for call in self.app.desktop.send.call_args_list])
        self.assertIsNone(self.claim())
        self.assertEqual('BLOCKER', self.store.get(self.card['id'])[0]['status'])

    def test_ambiguous_failure_is_never_queued_even_if_flag_is_set(self):
        self.store.begin_reply('reply', self.card['id'], self.revision, 'Instruction')
        error = DeliveryError('Response lost', ambiguous=True)
        error.retryable = True
        self.app.desktop.send.side_effect = error
        self.app.deliver_reply(self.card, self.revision, 'Instruction', 'reply')
        self.assertEqual('unknown', self.store.snapshot()[0]['replies'][0]['state'])
        self.assertIsNone(self.claim())

    def test_queue_survives_restart_but_claimed_send_becomes_unknown(self):
        self.queue()
        restarted = Store(self.store.path)
        self.addCleanup(restarted.close)
        self.assertEqual('queued', restarted.snapshot()[0]['replies'][0]['state'])
        claimed = self.claim()
        self.assertEqual('reply', claimed['id'])
        second = Store(self.store.path)
        self.addCleanup(second.close)
        self.assertEqual('unknown', second.snapshot()[0]['replies'][0]['state'])
        self.assertIsNone(self.claim())

    def test_changed_revision_owner_or_manual_archive_prevents_deferred_send(self):
        for change in ('revision', 'owner', 'archive', 'remove'):
            with self.subTest(change=change):
                self.store.import_cards([self.card])
                self.store.set_archived(self.card['id'], self.revision, False)
                self.queue(change)
                if change == 'revision':
                    self.store.import_cards([dict(self.card, outcome='Newer context')])
                elif change == 'owner':
                    self.store.import_cards([dict(self.card, thread_id='other-owner')])
                elif change == 'archive':
                    self.store.set_archived(self.card['id'], self.revision, True)
                else:
                    self.store.import_cards([])
                self.assertEqual({'invalidated': True}, self.claim())
                self.assertIsNone(self.claim())

    def test_queued_reply_cannot_be_duplicated_with_new_id(self):
        self.queue()
        self.assertFalse(self.store.begin_reply('reply', self.card['id'], self.revision, 'A real instruction')[1])
        with self.assertRaises(ValueError):
            self.store.begin_reply('another', self.card['id'], self.revision, 'A real instruction')

    def test_opposite_choice_cannot_overtake_uncertain_reply(self):
        card = dict(self.card, needs_owner=True, choices=['Proceed', 'Stop'])
        self.store.import_cards([card])
        _, revision = self.store.get(card['id'])
        self.store.begin_reply('web', card['id'], revision, 'Stop')
        self.store.finish_reply('web', 'unknown', '')
        with self.assertRaises(ValueError):
            self.store.begin_reply('telegram', card['id'], revision, 'Proceed')
        self.store.finish_reply('web', 'blocked', '')
        self.assertTrue(self.store.begin_reply('telegram', card['id'], revision, 'Proceed')[1])
        with self.assertRaises(ValueError):
            self.store.begin_reply('web', card['id'], revision, 'Stop')

    def test_action_result_uses_same_safe_delayed_delivery_policy(self):
        events = self.app.action_events
        action = dict(id='unlock', kind='unlock_bitwarden', label='Unlock')
        events.begin('event', self.card, self.revision, action, [(self.card, self.revision, True)])
        events.finish('event', 'completed', 'Access confirmed')
        failure = DeliveryError('No connection')
        failure.retryable = True
        self.app.desktop.send.side_effect = failure
        with patch('cuntrol.action_events.time.time', return_value=100):
            self.assertEqual(1, deliver_action_results(events, self.app.desktop))
            self.assertEqual([], events.pending())
        self.assertEqual('queued', events.snapshot()[self.card['id']][0]['delivery_state'])
        self.app.desktop.send.side_effect = None
        self.app.desktop.send.return_value = 'confirmed'
        with patch('cuntrol.action_events.time.time', return_value=1000):
            self.assertEqual(1, deliver_action_results(events, self.app.desktop))
            self.assertEqual(0, deliver_action_results(events, self.app.desktop))
        self.assertEqual('delivered', events.snapshot()[self.card['id']][0]['delivery_state'])
        calls = self.app.desktop.send.call_args_list
        self.assertEqual(calls[0].args, calls[1].args)

    def test_reply_progress_requires_exact_correlated_live_turn(self):
        reply = dict(state='delivered', receipt=json.dumps({'reply': {'result': {'turnId': 'turn-a'}}}))
        self.assertEqual('accepted', reply_progress(reply, dict(turn_id='other', state='active'))['state'])
        self.assertEqual('accepted', reply_progress(reply, dict(turn_id='turn-a', state='active', stale=True))['state'])
        self.assertEqual('running', reply_progress(reply, dict(turn_id='turn-a', state='active'))['state'])
        self.assertEqual('completed', reply_progress(reply, dict(turn_id='turn-a', turn_status='completed'))['state'])
        self.assertIsNone(reply_progress(dict(reply, state='queued'), dict(state='active')))

    def test_queued_action_result_stops_after_revision_owner_archive_or_removal_change(self):
        events = self.app.action_events
        action = dict(id='unlock', kind='unlock_bitwarden', label='Unlock')
        for change in ('revision', 'owner', 'archive', 'remove'):
            with self.subTest(change=change):
                self.store.import_cards([self.card])
                self.store.set_archived(self.card['id'], self.revision, False)
                events.begin(change, self.card, self.revision, action, [(self.card, self.revision, True)])
                events.finish(change, 'completed', 'Access confirmed')
                self.app.desktop.reset_mock()
                self.app.desktop.send.side_effect = DeliveryError('No connection', retryable=True)
                with patch('cuntrol.action_events.time.time', return_value=100):
                    self.assertEqual(1, deliver_action_results(events, self.app.desktop))
                if change == 'revision':
                    self.store.import_cards([dict(self.card, outcome='Newer context')])
                elif change == 'owner':
                    self.store.import_cards([dict(self.card, thread_id='other-owner')])
                elif change == 'archive':
                    self.store.set_archived(self.card['id'], self.revision, True)
                else:
                    self.store.import_cards([])
                self.app.desktop.send.side_effect = None
                with patch('cuntrol.action_events.time.time', return_value=1000):
                    self.assertEqual(0, deliver_action_results(events, self.app.desktop))
                    self.assertEqual([], events.pending())
                self.app.desktop.send.assert_called_once()
                result = next(r for r in events.snapshot()[self.card['id']] if r['event_id'] == change)
                self.assertEqual('blocked', result['delivery_state'])
                with self.store.db() as db:
                    self.assertIsNone(db.execute('SELECT 1 FROM action_retry_queue WHERE event=?', (change,)).fetchone())

    def test_one_changed_sibling_blocks_the_entire_queued_owner_result(self):
        sibling = dict(self.card, id='task:sibling')
        self.store.import_cards([self.card, sibling])
        sibling_revision = self.store.get(sibling['id'])[1]
        events = self.app.action_events
        events.begin('event', self.card, self.revision, dict(id='unlock', kind='unlock_bitwarden', label='Unlock'),
                     [(self.card, self.revision, True), (sibling, sibling_revision, False)])
        events.finish('event', 'completed', 'Access confirmed')
        self.app.desktop.send.side_effect = DeliveryError('No connection', retryable=True)
        with patch('cuntrol.action_events.time.time', return_value=100):
            self.assertEqual(1, deliver_action_results(events, self.app.desktop))
        self.store.set_archived(sibling['id'], sibling_revision, True)
        self.app.desktop.send.side_effect = None
        with patch('cuntrol.action_events.time.time', return_value=1000):
            self.assertEqual(0, deliver_action_results(events, self.app.desktop))
        self.app.desktop.send.assert_called_once()
        self.assertEqual('blocked', events.snapshot()[self.card['id']][0]['delivery_state'])

    def test_unreadable_source_pauses_reply_and_action_delivery_workers(self):
        self.queue()
        events = self.app.action_events
        events.begin('event', self.card, self.revision, dict(id='unlock', kind='unlock_bitwarden', label='Unlock'),
                     [(self.card, self.revision, True)])
        events.finish('event', 'completed', 'Access confirmed')
        self.app.desktop.reset_mock()
        self.app.global_source_error = 'Synthetic unreadable source'
        with patch('cuntrol.server.threading.Thread') as thread:
            self.app.wake_replies()
            self.app.wake_deliveries()
            thread.assert_not_called()
        self.app.desktop.send.assert_not_called()
        self.assertEqual('queued', self.store.snapshot()[0]['replies'][0]['state'])
        self.assertEqual('pending', events.snapshot()[self.card['id']][0]['delivery_state'])
