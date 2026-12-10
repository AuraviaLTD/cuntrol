"""Groups with a Claude session, from the Telegram update to the delivered answer."""
import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cuntrol.telegram_groups import (ENCHANT_SAAS_CAPABILITIES, FANCLAVE_CODEX_CAPABILITIES,
                                     FANCLAVE_OWNER_CAPABILITIES, TelegramGroupStore)
from cuntrol.telegram_runtime import BotError, GroupRuntime, split_reply
from tests import test_telegram_claude as bridge_tests
from tests.test_telegram_broker import database


class API:
    def __init__(self):
        self.sent, self.edited, self.inline, self.files, self.deleted = [], [], [], [], []
        self.fail = {}       # method -> list of errors raised once each
        self.members = {100, 200}
        self.chats = {-100}

    def call(self, method, params=None, **_):
        params = params or {}
        if self.fail.get(method):
            raise self.fail[method].pop(0)
        if params.get('chat_id', -100) not in self.chats:
            raise BotError(403, method, 'http')
        if method == 'getMe':
            return {'id': 300, 'username': 'cuntrol_bot', 'is_bot': True}
        if method == 'getChat':
            return {'id': params['chat_id'], 'title': 'Group', 'type': 'supergroup'}
        if method == 'getChatMemberCount':
            return len(self.members) + 1
        if method == 'getChatMember':
            uid = params['user_id']
            return {'status': 'member' if uid in self.members | {300} else 'left', 'user': {'id': uid, 'is_bot': uid == 300}}
        if method == 'sendMessage':
            self.sent.append(params)
            return {'message_id': 77 + len(self.sent), 'chat': {'id': params['chat_id']},
                    'from': {'id': 300}, 'text': params['text'].strip()}
        if method == 'editMessageText':
            self.edited.append(params)
            return {'message_id': params['message_id'], 'chat': {'id': params['chat_id']},
                    'from': {'id': 300}, 'text': params['text']}
        if method == 'deleteMessage':
            self.deleted.append(params['message_id'])
            return True
        if method == 'answerInlineQuery':
            self.inline.append(params)
            return True
        raise AssertionError(method)

    def send_file(self, params, path):
        self.files.append((params, path))
        return {'message_id': 900 + len(self.files), 'chat': {'id': params['chat_id']}, 'from': {'id': 300},
                'document': {'file_size': path.stat().st_size}}


class SessionGroupTests(bridge_tests.BridgeFixture):
    capabilities, project = FANCLAVE_CODEX_CAPABILITIES, 'FanClave'

    def setUp(self):
        super().setUp()
        self.root = Path(self.directory.name) / 'cuntrol'
        self.root.mkdir()
        self.store = TelegramGroupStore(self.root / 'telegram-groups.sqlite3')
        self.api = API()
        self.remember(); self.transcript()
        self.connect(self.capabilities, self.project)

    def connect(self, capabilities, project):
        group = self.store.save({'name': 'Group',
            'members': [{'name': 'Veit', 'role': 'owner', 'telegram_username': '@veitos', 'telegram_user_id': '100'},
                        {'name': 'Luka', 'role': 'member', 'telegram_username': '@hufpuf', 'telegram_user_id': '200'}],
            'bot': {'name': 'Cuntrol', 'username': '@cuntrol_bot'}, 'project_allowlist': [project],
            'trigger': {'mode': 'mention_only', 'respond_to_bots': False}, 'retention': {'mode': 'none', 'hours': 0},
            'capabilities': {key: True for key in capabilities}})
        self.group_id = group['id']
        self.bridge = self.make(group=self.group_id, project=project)
        self.runtime = self.restart()
        self.runtime.bind_group(self.api, group['id'], group['revision'], '-100')

    def restart(self):
        return GroupRuntime(self.store, self.root, 'cuntrol_bot', 300, 100, agent_bridges=(self.bridge,))

    def message(self, sender, update, text='/ask@cuntrol_bot Hallo', **extra):
        return {'update_id': update, 'message': {'message_id': update + 10, 'text': text,
            'from': {'id': sender, 'is_bot': False}, 'chat': {'id': -100, 'type': 'supergroup'}, **extra}}

    def deliver(self):
        while self.runtime.deliver_once(self.api):
            pass

    def poll(self):
        self.runtime._last_bridge_poll = -60
        return self.runtime.poll_bridges()

    def jobs(self, columns='state,outcome'):
        with database(self.runtime) as db:
            return [tuple(r) for r in db.execute('SELECT ' + columns + ' FROM cuntrol_telegram_jobs ORDER BY update_id')]

    def run_id(self):
        with database(self.runtime) as db:
            return db.execute("SELECT codex_turn_id FROM cuntrol_telegram_jobs WHERE state='codex_pending'").fetchone()[0]

    def ask(self, update=3, sender=200):
        self.assertTrue(self.runtime.receive(self.api, self.message(sender, update)))
        self.assertTrue(self.runtime.worker_once(self.api))
        return self.run_id()

    # -- the normal way ----------------------------------------------------

    def test_question_of_a_member_is_answered_in_one_message(self):
        self.assertFalse(self.runtime.receive(self.api, self.message(999, 2)))
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 3)))
        self.deliver()
        self.assertEqual('Delivering your message to Claude…', self.api.sent[0]['text'])
        self.assertTrue(self.runtime.worker_once(self.api))
        self.deliver()
        self.assertIn('Claude is working on your message', self.api.edited[0]['text'])
        run_id = self.run_id()
        self.assertIn('"from": "Luka"', (self.directory_of(run_id) / 'prompt.txt').read_text())
        self.finish(run_id, '**Answer** for Luka')
        self.assertTrue(self.poll())
        self.deliver()
        self.assertEqual('Answer for Luka', self.api.edited[-1]['text'])
        self.assertEqual([{'type': 'bold', 'offset': 0, 'length': 6}], self.api.edited[-1]['entities'])
        self.assertEqual(1, len(self.api.sent))
        self.assertEqual([('completed', 'codex_answered')], self.jobs())

    def test_late_answer_is_a_new_message_so_the_phone_notifies(self):
        run_id = self.ask()
        self.deliver()
        with database(self.runtime) as db:
            db.execute("UPDATE cuntrol_telegram_outbox SET created=created-300")
        self.finish(run_id, 'Late answer')
        self.poll(); self.deliver()
        self.assertEqual('Late answer', self.api.sent[-1]['text'])
        self.assertEqual(13, self.api.sent[-1]['reply_parameters']['message_id'])
        self.runtime.sweep_obsolete(self.api)
        self.assertEqual([78], self.api.deleted)  # the status message is gone, the answer stays

    def test_every_profile_with_a_session_uses_it(self):
        for capabilities, project in ((ENCHANT_SAAS_CAPABILITIES, 'enchant.art'), (FANCLAVE_OWNER_CAPABILITIES, 'FanClave')):
            with self.subTest(project=project):
                self.setUp()
                self.store.hold_binding(self.group_id, self.store.get(self.group_id)['revision'], 'test')
                with database(self.runtime) as db:
                    db.execute('DELETE FROM telegram_groups')
                self.connect(capabilities, project)
                for update, text in ((4, '/ask@cuntrol_bot Was ist offen?'), (5, '/status@cuntrol_bot')):
                    self.assertTrue(self.runtime.receive(self.api, self.message(200, update, text)))
                    self.assertTrue(self.runtime.worker_once(self.api))
                    run_id = self.run_id()
                    self.finish(run_id, 'Nichts')
                    self.poll()
                self.deliver()
                self.assertEqual([('completed', 'codex_answered')] * 2, self.jobs())

    def test_help_needs_no_model_run(self):
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 6, '/help@cuntrol_bot')))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.deliver()
        self.assertIn('You can work on FanClave here', self.api.edited[-1]['text'])
        self.assertEqual([], self.runner.started)

    def test_messages_of_one_group_are_answered_one_after_the_other(self):
        run_id = self.ask(7)
        self.runtime.receive(self.api, self.message(100, 8))
        self.assertFalse(self.runtime.worker_once(self.api))
        self.finish(run_id, 'Erste')
        self.poll()
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual(2, len(self.runner.started))

    def test_memory_pressure_never_holds_a_session_message(self):
        capacity = self.root / 'capacity.json'
        capacity.write_text('{"level": "red"}')
        self.runtime.capacity_status = capacity
        self.ask()

    def test_inline_result_reaches_the_session(self):
        self.assertTrue(self.runtime.receive(self.api, {'update_id': 5, 'inline_query': {
            'id': 'inline-5', 'from': {'id': 200, 'is_bot': False}, 'chat_type': 'group', 'query': 'Stand?'}}))
        self.assertEqual('Send to Claude', self.api.inline[-1]['results'][0]['title'])
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 6, 'Stand?', via_bot={'id': 300, 'is_bot': True})))

    def test_files_of_the_session_are_attached(self):
        run_id = self.ask()
        out = next((self.root / 'telegram-media').glob('tg-*/out'))
        self.assertIn(str(out), (self.directory_of(run_id) / 'prompt.txt').read_text())
        (out / 'shot.png').write_bytes(b'png')
        (out / 'script.sh').write_text('no')
        self.finish(run_id, 'Siehe Bild')
        with patch('cuntrol.telegram_conversation.MEDIA_ROOT', self.root / 'telegram-media'):
            self.poll(); self.deliver()
        self.assertEqual(['shot.png'], [path.name for _, path in self.api.files])
        self.assertIn('1 file(s) could not be attached', self.api.edited[-1]['text'])

    # -- when something is in the way --------------------------------------

    def test_waiting_for_claude_is_shown_and_ends_with_the_answer(self):
        run_id = self.ask()
        self.deliver()
        self.finish(run_id, 'limit', is_error=True, api_error_status=429)
        self.poll(); self.deliver()
        self.assertIn('Waiting for Claude: the usage limit is reached', self.api.edited[-1]['text'])
        self.poll(); self.deliver()
        self.assertEqual(1, len(self.api.edited))  # an unchanged wait is told once
        self.now += 61
        self.poll(); self.deliver()
        self.assertIn('is working on your message', self.api.edited[-1]['text'])
        self.finish(run_id, 'Da', attempt=1)
        self.poll(); self.deliver()
        self.assertEqual('Da', self.api.edited[-1]['text'])

    def test_worker_restart_neither_loses_nor_doubles_a_message(self):
        self.runtime.receive(self.api, self.message(200, 3))
        original = self.bridge.submit

        def crash(*args):
            original(*args)
            raise KeyboardInterrupt
        with patch.object(self.bridge, 'submit', crash), self.assertRaises(KeyboardInterrupt):
            self.runtime.worker_once(self.api)
        self.runtime = self.restart()
        self.runtime.recover_worker()
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual(1, len(self.runner.started))
        self.assertEqual([('codex_pending', 'codex_delivered')], self.jobs())

    def test_message_that_keeps_stopping_the_worker_is_given_up(self):
        self.runtime.receive(self.api, self.message(200, 3))
        for _ in range(4):
            with patch.object(self.bridge, 'submit', side_effect=RuntimeError('bug')), self.assertRaises(RuntimeError):
                self.runtime.worker_once(self.api)
            self.runtime.recover_worker()
        self.assertEqual([('held', 'interrupted')], self.jobs())
        self.deliver()
        self.assertIn('could not be processed', self.api.edited[-1]['text'])

    def test_refused_start_keeps_the_message_and_retries(self):
        self.runner.refuse = True
        self.runtime.receive(self.api, self.message(200, 3))
        self.runtime.worker_once(self.api)
        self.assertEqual([('queued', 'Hallo', 1)], self.jobs('state,request,retry_count'))
        self.assertFalse(self.runtime.worker_once(self.api))
        self.deliver()
        self.assertIn('Your message is saved', self.api.sent[-1]['text'])
        self.runner.refuse = False
        with database(self.runtime) as db:
            db.execute('UPDATE cuntrol_telegram_jobs SET retry_at=0')
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual('codex_pending', self.jobs()[0][0])

    def test_failed_run_is_told_in_the_group(self):
        run_id = self.ask()
        self.deliver()
        for attempt in range(3):
            self.finish(run_id, stderr='boom', attempt=attempt)
            self.poll()
            self.now += 31
            self.poll()
        self.deliver()
        self.assertIn('Please send it again', self.api.edited[-1]['text'])
        self.assertEqual([('held', 'codex_unmatched')], self.jobs())

    def test_message_with_a_credential_is_refused_aloud(self):
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 3, '/ask@cuntrol_bot password: hunter22')))
        self.deliver()
        self.assertIn('looks like it contains a credential', self.api.sent[-1]['text'])
        self.assertEqual([], self.jobs())

    # -- Telegram itself ---------------------------------------------------

    def answered(self, text='Answer'):
        run_id = self.ask()
        self.deliver()
        self.finish(run_id, text)
        self.poll()

    def due(self):
        with database(self.runtime) as db:
            db.execute('UPDATE cuntrol_telegram_outbox SET retry_at=0')

    def test_uncertain_edit_is_repeated_not_dropped(self):
        self.answered()
        self.api.fail['editMessageText'] = [BotError(0, 'editMessageText', 'timeout')]
        self.deliver()
        self.assertEqual([], self.api.edited)
        self.due(); self.deliver()
        self.assertEqual('Answer', self.api.edited[-1]['text'])
        self.assertEqual(1, len(self.api.sent))

    def test_answer_is_sent_when_the_status_message_is_gone_or_unknown(self):
        self.answered()
        self.api.fail['editMessageText'] = [BotError(400, 'editMessageText', 'http')]
        self.deliver()
        self.assertEqual('Answer', self.api.sent[-1]['text'])

        self.api.fail['sendMessage'] = [BotError(0, 'sendMessage', 'timeout')]
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 30)))
        self.deliver()  # the status message itself is uncertain
        self.runtime.worker_once(self.api)
        self.finish(self.run_id(), 'Second answer')
        self.poll(); self.deliver()
        self.assertEqual('Second answer', self.api.sent[-1]['text'])

    def test_rate_limited_or_offline_send_is_retried_in_order(self):
        self.answered('A' * 3000 + '\n' + 'B' * 3000)
        with database(self.runtime) as db:
            db.execute("UPDATE cuntrol_telegram_outbox SET created=created-300 WHERE id LIKE 'progress:%'")
        limited, offline = BotError(429, 'sendMessage', 'http'), BotError(0, 'sendMessage', 'network')
        limited.retry_after, offline.unsent = 40, True
        self.api.fail['sendMessage'] = [limited, offline]
        before = len(self.api.sent)
        self.deliver()
        self.deliver()  # the second part must not overtake the first
        self.assertEqual(before, len(self.api.sent))
        with database(self.runtime) as db:
            self.assertGreater(db.execute('SELECT max(retry_at) FROM cuntrol_telegram_outbox').fetchone()[0], time.time() + 35)
        self.due(); self.deliver(); self.due(); self.deliver()
        self.assertEqual(['A', 'B'], [p['text'][0] for p in self.api.sent[before:]])

    def test_group_telegram_refuses_is_held_without_stopping_the_others(self):
        self.answered()
        self.api.chats = {-999}
        self.deliver()
        self.assertEqual('held', self.store.get(self.group_id)['active_state'])

    def test_admin_change_keeps_the_group_a_new_member_holds_it(self):
        change = {'update_id': 50, 'chat_member': {'chat': {'id': -100, 'type': 'supergroup'},
                  'new_chat_member': {'user': {'id': 200, 'is_bot': False}}}}
        self.runtime.receive(self.api, change)
        self.assertEqual('active', self.store.get(self.group_id)['active_state'])
        self.api.members.add(555)
        self.runtime.receive(self.api, dict(change, update_id=51))
        self.assertEqual('held', self.store.get(self.group_id)['active_state'])

    def test_group_that_became_a_supergroup_is_followed_after_verification(self):
        self.api.chats.add(-1001)
        self.assertTrue(self.runtime.receive(self.api, self.message(200, 60, migrate_to_chat_id=-1001)))
        group = self.store.get(self.group_id)
        self.assertEqual((-1001, 'active'), (group['telegram_chat_id'], group['active_state']))

    def test_diagnosis_says_why_a_message_was_not_taken(self):
        for update, message in ((70, self.message(200, 70, 'Hallo zusammen')), (71, self.message(999, 71)), (72, self.message(200, 72))):
            self.runtime.process_update(self.api, message)
        with database(self.runtime) as db:
            self.assertEqual(['not_addressed', 'unverified_sender', 'accepted'], [r[0] for r in db.execute(
                'SELECT reason FROM cuntrol_telegram_codex_diagnostics ORDER BY update_id')])


class SplitReplyTests(unittest.TestCase):
    def test_splits_at_line_ends_and_loses_nothing(self):
        text = '\n'.join('Line %d with some words' % n for n in range(400))
        parts = split_reply(text)
        self.assertTrue(all(0 < len(part) <= 3500 for part in parts))
        self.assertEqual(text.split(), ' '.join(parts).split())
        self.assertEqual(text, '\n'.join(parts))
        self.assertEqual([], split_reply('  \n'))
        self.assertEqual(2, len(split_reply('x' * 3501)))

    def test_two_sessions_for_one_group_are_refused(self):
        import tempfile
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as root:
            store = TelegramGroupStore(Path(root) / 'telegram-groups.sqlite3')
            bridge = SimpleNamespace(group_id='one')
            with self.assertRaises(ValueError):
                GroupRuntime(store, root, 'cuntrol_bot', 1, 2, agent_bridges=(bridge, bridge))


if __name__ == '__main__':
    unittest.main()
