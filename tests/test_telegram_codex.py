import json
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from cuntrol.telegram_codex import CodexThreadBridge
from cuntrol.telegram_groups import FANCLAVE_CODEX_CAPABILITIES, TelegramGroupStore
from cuntrol.telegram_runtime import BotError, GroupRuntime


THREAD = '01a0de83-3809-79e1-8d27-1f9029f77275'


class API:
    def __init__(self):
        self.sent = []
        self.edited = []
        self.inline_answers = []

    def call(self, method, params=None, **_):
        params = params or {}
        if method == 'getMe':
            return {'id': 300, 'username': 'cuntrol_bot', 'is_bot': True}
        if method == 'getChat':
            return {'id': -100, 'title': 'FanClave', 'type': 'supergroup'}
        if method == 'getChatMemberCount':
            return 3
        if method == 'getChatMember':
            uid = params['user_id']
            return {'status': 'member', 'user': {'id': uid, 'is_bot': uid == 300}}
        if method == 'sendMessage':
            self.sent.append(params)
            return {'message_id': 77 + len(self.sent), 'chat': {'id': params['chat_id']},
                    'from': {'id': 300}, 'text': params['text']}
        if method == 'editMessageText':
            self.edited.append(params)
            return {'message_id': params['message_id'], 'chat': {'id': params['chat_id']},
                    'from': {'id': 300}, 'text': params['text']}
        if method == 'answerInlineQuery':
            self.inline_answers.append(params)
            return True
        raise AssertionError(method)


class Desktop:
    def __init__(self):
        self.calls = []
        self.state = 'inProgress'
        self.text = ''

    def send(self, thread, text, message_id, prefer_steer=False):
        self.calls.append((thread, text, message_id))
        return json.dumps({'reply': {'result': {'turnId': 'turn-1'}}})

    def connect(self):
        class Connection:
            def __enter__(self): return self
            def __exit__(self, *_): pass
        return Connection()

    def discover(self, *_):
        return 'client', 'owner'

class CodexBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.group_id = str(uuid.uuid4())
        self.rollout = Path(self.temp.name) / ('rollout-' + THREAD + '.jsonl')
        self.rollout.write_text('')
        self.bridge = CodexThreadBridge('/tmp/unused', THREAD, self.group_id, self.rollout)
        self.bridge.desktop = Desktop()
        self.store = TelegramGroupStore(Path(self.temp.name) / 'groups.sqlite3')
        self.api = API()
        self.runtime = GroupRuntime(self.store, self.temp.name, 'cuntrol_bot', 300, 100,
                                    codex_bridge=self.bridge)
        group = self.store.save({'id': self.group_id, 'name': 'FanClave',
            'members': [{'name': 'Veit', 'role': 'owner', 'telegram_username': '@veitos', 'telegram_user_id': '100'},
                        {'name': 'Luka', 'role': 'member', 'telegram_username': '@hufpuf', 'telegram_user_id': '200'}],
            'bot': {'name': 'Cuntrol', 'username': '@cuntrol_bot'},
            'project_allowlist': ['FanClave'],
            'trigger': {'mode': 'mention_only', 'respond_to_bots': False},
            'retention': {'mode': 'none', 'hours': 0},
            'capabilities': {key: True for key in FANCLAVE_CODEX_CAPABILITIES}})
        self.runtime.bind_group(self.api, group['id'], group['revision'], '-100')

    def tearDown(self):
        self.temp.cleanup()

    def test_bound_task_can_be_reopened_after_desktop_restart(self):
        bridge = CodexThreadBridge('/tmp/unused', THREAD, self.group_id, self.rollout)
        self.assertTrue(bridge.desktop.open_unloaded)
        self.assertEqual({THREAD}, bridge.desktop.allowed)
        responses = iter([
            {'result': {'clientId': 'client'}},
            {'resultType': 'error', 'error': 'no-client-found'},
            {'resultType': 'success', 'handledByClientId': 'owner'},
        ])
        with patch.object(bridge.desktop, 'connect') as connect, \
                patch.object(bridge.desktop, 'request', side_effect=lambda *a, **k: next(responses)), \
                patch.object(bridge.desktop, 'open_thread') as opened, \
                patch('cuntrol.desktop.time.sleep'):
            self.assertTrue(bridge.ready())
        opened.assert_called_once_with(THREAD)

    def test_unsent_outage_is_preserved_and_delivered_after_worker_restart(self):
        from cuntrol.desktop import DeliveryError
        self.runtime.receive(self.api, self.message(200, 90))
        with patch.object(self.bridge.desktop, 'send', side_effect=DeliveryError('offline', retryable=True)):
            self.assertTrue(self.runtime.worker_once(self.api))
        with sqlite3.connect(self.runtime.db_path) as db:
            state, text, count, due = db.execute(
                'SELECT state,request,retry_count,retry_at FROM cuntrol_telegram_jobs WHERE update_id=90').fetchone()
        self.assertEqual(('queued', 'Hallo', 1), (state, text, count))
        self.assertGreater(due, 0)
        self.assertFalse(self.runtime.worker_once(self.api))
        self.assertEqual([], self.bridge.desktop.calls)
        restarted = GroupRuntime(self.store, self.temp.name, 'cuntrol_bot', 300, 100, codex_bridge=self.bridge)
        restarted.recover_worker()
        with sqlite3.connect(self.runtime.db_path) as db:
            db.execute('UPDATE cuntrol_telegram_jobs SET retry_at=0 WHERE update_id=90')
        self.assertTrue(restarted.worker_once(self.api))
        self.assertEqual(1, len(self.bridge.desktop.calls))
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual(('codex_pending', ''), db.execute(
                'SELECT state,request FROM cuntrol_telegram_jobs WHERE update_id=90').fetchone())

    def test_ambiguous_delivery_never_requeues(self):
        from cuntrol.desktop import DeliveryError
        self.runtime.receive(self.api, self.message(200, 91))
        with patch.object(self.bridge.desktop, 'send', side_effect=DeliveryError('unknown', ambiguous=True, retryable=True)):
            self.runtime.worker_once(self.api)
        self.assertFalse(self.runtime.worker_once(self.api))
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual(('held', '', 'codex_delivery_unknown', 0), db.execute(
                'SELECT state,request,outcome,retry_count FROM cuntrol_telegram_jobs WHERE update_id=91').fetchone())

    def test_queued_retry_preserves_group_order_and_stops_on_changed_binding(self):
        from cuntrol.desktop import DeliveryError
        self.runtime.receive(self.api, self.message(200, 92))
        with patch.object(self.bridge.desktop, 'send', side_effect=DeliveryError('offline', retryable=True)):
            self.runtime.worker_once(self.api)
        self.runtime.receive(self.api, self.message(100, 93))
        self.assertFalse(self.runtime.worker_once(self.api))
        self.assertEqual([], self.bridge.desktop.calls)
        self.store.hold_binding(self.group_id, self.store.get(self.group_id)['revision'], 'changed')
        with sqlite3.connect(self.runtime.db_path) as db:
            db.execute('UPDATE cuntrol_telegram_jobs SET retry_at=0 WHERE update_id=92')
        self.runtime.worker_once(self.api)
        self.assertEqual([], self.bridge.desktop.calls)
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual(('held', ''), db.execute(
                'SELECT state,request FROM cuntrol_telegram_jobs WHERE update_id=92').fetchone())

    def test_backoff_and_waiting_status_are_quiet_until_state_changes(self):
        from cuntrol.desktop import DeliveryError
        self.runtime.receive(self.api, self.message(200, 94))
        for attempt in (1, 2):
            with sqlite3.connect(self.runtime.db_path) as db:
                db.execute('UPDATE cuntrol_telegram_jobs SET retry_at=0 WHERE update_id=94')
            with patch.object(self.bridge.desktop, 'send', side_effect=DeliveryError('offline', retryable=True)):
                self.runtime.worker_once(self.api)
            while self.runtime.deliver_once(self.api): pass
        self.assertEqual(1, len(self.api.sent))
        self.assertEqual([], self.api.edited)
        self.assertIn('saved', self.api.sent[0]['text'])
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual(2, db.execute('SELECT retry_count FROM cuntrol_telegram_jobs WHERE update_id=94').fetchone()[0])

    def message(self, sender, update):
        return {'update_id': update, 'message': {'message_id': update + 10,
            'text': '/ask@cuntrol_bot Hallo', 'from': {'id': sender, 'is_bot': False},
            'chat': {'id': -100, 'type': 'supergroup'}}}

    def append_final(self, text):
        with self.rollout.open('a') as file:
            file.write(json.dumps({'type': 'event_msg', 'payload': {'type': 'item_completed',
                'turn_id': 'turn-1', 'item': {'type': 'AgentMessage', 'phase': 'final_answer',
                'content': [{'type': 'Text', 'text': text}]}}}) + '\n')

    def test_both_members_send_to_exact_existing_task_and_receive_exact_reply(self):
        self.assertFalse(self.runtime.receive(self.api, self.message(999, 2)))
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 3)))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual(THREAD, self.bridge.desktop.calls[0][0])
        self.assertIn('Luka', self.bridge.desktop.calls[0][1])
        self.assertTrue(self.runtime.deliver_once(self.api))
        job = {'group_id': self.group_id, 'update_id': 3}
        self.append_final(self.bridge.marker(job) + '\nAntwort für Luka')
        self.assertTrue(self.runtime.poll_codex())
        while self.runtime.deliver_once(self.api):
            pass
        self.assertEqual('Antwort für Luka', self.api.edited[-1]['text'])
        self.assertEqual(self.api.sent[0]['chat_id'], self.api.edited[-1]['chat_id'])
        self.assertTrue(self.runtime.receive(self.api, self.message(100, 4)))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertIn('Veit', self.bridge.desktop.calls[1][1])

    def test_one_notice_is_edited_from_delivery_to_first_reply(self):
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 33)))
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.assertEqual('Delivering your message to Codex…', self.api.sent[0]['text'])
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.assertIn('Delivered to the existing', self.api.edited[0]['text'])
        self.assertEqual(1, len(self.api.sent))
        self.append_final(self.bridge.marker({'group_id': self.group_id, 'update_id': 33}) + '\n**Answer** for Luka')
        self.assertTrue(self.runtime.poll_codex())
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.assertEqual('Answer for Luka', self.api.edited[-1]['text'])
        self.assertEqual([{'type': 'bold', 'offset': 0, 'length': 15}], self.api.edited[-1]['entities'])
        self.assertEqual(self.api.edited[0]['message_id'], self.api.edited[-1]['message_id'])
        self.assertEqual(1, len(self.api.sent))

    def test_old_pending_turn_does_not_block_a_later_reply(self):
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 51)))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertTrue(self.runtime.receive(self.api, self.message(100, 52)))
        self.assertTrue(self.runtime.worker_once(self.api))
        with sqlite3.connect(self.runtime.db_path) as db:
            db.execute("UPDATE cuntrol_telegram_jobs SET state='codex_pending',codex_turn_id='stuck' WHERE update_id=51")
        def poll(job, turn_id, offset):
            return ('pending', '', offset) if job['update_id'] == 51 else ('completed', 'Reply to Veit', offset)
        with patch.object(self.bridge, 'poll', side_effect=poll):
            self.assertTrue(self.runtime.poll_codex())
        with sqlite3.connect(self.runtime.db_path) as db:
            states = db.execute('SELECT update_id,state FROM cuntrol_telegram_jobs ORDER BY update_id').fetchall()
        self.assertEqual([(51, 'codex_pending'), (52, 'completed')], states)

    def test_terminal_turn_without_matching_reply_is_held(self):
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 53)))
        self.assertTrue(self.runtime.worker_once(self.api))
        with self.rollout.open('a') as file:
            file.write(json.dumps({'type': 'event_msg', 'payload': {
                'type': 'task_complete', 'turn_id': 'turn-1'}}) + '\n')
        self.assertTrue(self.runtime.poll_codex())
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual('codex_unmatched', db.execute(
                'SELECT outcome FROM cuntrol_telegram_jobs WHERE update_id=53').fetchone()[0])

    def test_uncertain_first_reply_edit_is_not_sent_again(self):
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 34)))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.append_final(self.bridge.marker({'group_id': self.group_id, 'update_id': 34}) + '\nFinal answer')
        self.assertTrue(self.runtime.poll_codex())
        original = self.api.call
        def uncertain(method, params=None, **kwargs):
            if method == 'editMessageText':
                raise BotError(0)
            return original(method, params, **kwargs)
        self.api.call = uncertain
        self.assertFalse(self.runtime.deliver_once(self.api))
        self.assertFalse(self.runtime.deliver_once(self.api))
        self.assertEqual(1, len(self.api.sent))
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual('send_unknown', db.execute("SELECT state FROM cuntrol_telegram_outbox WHERE id='result:34:0000'").fetchone()[0])

    def test_unrelated_codex_answer_is_never_sent_to_telegram(self):
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 3)))
        self.runtime.worker_once(self.api)
        self.append_final('Unrelated private Codex result')
        with self.rollout.open('a') as file:
            file.write(json.dumps({'type': 'event_msg', 'payload': {
                'type': 'task_complete', 'turn_id': 'turn-1'}}) + '\n')
        self.assertTrue(self.runtime.poll_codex())
        with sqlite3.connect(self.runtime.db_path) as db:
            outcome = db.execute('SELECT outcome FROM cuntrol_telegram_jobs').fetchone()[0]
        self.assertEqual('codex_unmatched', outcome)
        while self.runtime.deliver_once(self.api):
            pass
        self.assertNotIn('Unrelated private', ' '.join(m['text'] for m in self.api.sent))

    def test_marked_reply_after_unrelated_final_is_delivered(self):
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 54)))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.append_final('Earlier answer for a different prompt')
        self.append_final(self.bridge.marker({'group_id': self.group_id, 'update_id': 54}) + '\nReply for Luka')
        self.assertTrue(self.runtime.poll_codex())
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual('completed', db.execute(
                'SELECT state FROM cuntrol_telegram_jobs WHERE update_id=54').fetchone()[0])

    def test_inline_query_yields_send_result_and_posted_result_reaches_codex(self):
        self.assertTrue(self.runtime.receive(self.api, {'update_id': 5, 'inline_query': {
            'id': 'inline-5', 'from': {'id': 200, 'is_bot': False},
            'chat_type': 'group', 'query': 'Wie steht FanClave?'}}))
        self.assertEqual('Send to FanClave Codex', self.api.inline_answers[-1]['results'][0]['title'])
        self.assertEqual('Wie steht FanClave?', self.api.inline_answers[-1]['results'][0]['input_message_content']['message_text'])
        update = self.message(200, 6)
        update['message']['text'] = 'Wie steht FanClave?'
        update['message']['via_bot'] = {'id': 300, 'is_bot': True}
        self.assertTrue(self.runtime.receive(self.api, update))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertIn('Wie steht FanClave?', self.bridge.desktop.calls[0][1])

    def test_yellow_capacity_forwards_to_existing_codex_task(self):
        capacity = Path(self.temp.name) / 'capacity.json'
        capacity.write_text(json.dumps({'level': 'yellow'}))
        self.runtime.capacity_status = capacity
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 7)))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.assertIn('Delivered', self.api.sent[-1]['text'])
        self.assertEqual(1, len(self.bridge.desktop.calls))

    def test_red_capacity_still_delivers_bridge_message(self):
        # A bridge message continues one existing session; holding it under memory
        # pressure made the group silent for days, so neither worker nor receipt holds it.
        capacity = Path(self.temp.name) / 'capacity.json'
        capacity.write_text(json.dumps({'level': 'red'}))
        self.runtime.capacity_status = capacity
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 7)))
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.assertNotIn('protection mode', self.api.sent[-1]['text'])
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual(1, len(self.bridge.desktop.calls))

    def test_followup_is_steered_into_busy_codex_turn(self):
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 7)))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertTrue(self.runtime.receive(self.api, self.message(100, 8)))
        self.assertTrue(self.runtime.worker_once(self.api))
        while self.runtime.deliver_once(self.api):
            pass
        self.assertIn('ongoing conversation', self.api.sent[-1]['text'])
        self.assertEqual(2, len(self.bridge.desktop.calls))
        with sqlite3.connect(self.runtime.db_path) as db:
            states = db.execute('SELECT update_id,state,outcome FROM cuntrol_telegram_jobs ORDER BY update_id').fetchall()
        self.assertEqual((7, 'held', 'codex_followup_merged'), states[0])
        self.assertEqual((8, 'codex_pending', 'codex_delivered'), states[1])
        self.append_final(self.bridge.marker({'group_id': self.group_id, 'update_id': 8}) + '\nAntwort auf Veit')
        self.assertTrue(self.runtime.poll_codex())
        while self.runtime.deliver_once(self.api):
            pass
        self.assertEqual('Antwort auf Veit', self.api.edited[-1]['text'])


if __name__ == '__main__':
    unittest.main()
