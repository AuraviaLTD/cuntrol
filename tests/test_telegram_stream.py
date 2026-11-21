import json
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from cuntrol.telegram_codex import CodexThreadBridge
from cuntrol.telegram_groups import FANCLAVE_CODEX_CAPABILITIES, TelegramGroupStore
from cuntrol.telegram_runtime import GroupRuntime
from cuntrol.telegram_stream import assistant_message, chunks, run_once, prune_bot_messages
from tests.test_telegram_codex import API, Desktop, THREAD


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        self.group_id = str(uuid.uuid4())
        self.rollout = self.state / ('rollout-' + THREAD + '.jsonl')
        self.rollout.write_text('')
        self.bridge = CodexThreadBridge('/tmp/unused', THREAD, self.group_id, self.rollout)
        self.bridge.desktop = Desktop()
        self.store = TelegramGroupStore(self.state / 'telegram-groups.sqlite3')
        self.api = API()
        self.runtime = GroupRuntime(self.store, self.state, 'cuntrol_bot', 300, 100,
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
        self.config = {'owner_id': 100, 'bot_username': 'cuntrol_bot', 'bot_id': 300,
                       'token_file': '/tmp/unused'}

    def tearDown(self):
        self.temp.cleanup()

    def event(self, role, phase, body, identifier=None, turn_id=None, kinds=None):
        with self.rollout.open('a') as file:
            file.write(json.dumps({'type': 'response_item', 'payload': {'type': 'message',
                'id': identifier or str(uuid.uuid4()), 'role': role, 'phase': phase,
                'internal_chat_message_metadata_passthrough': {'turn_id': turn_id,
                    'content_item_kinds': kinds if kinds is not None else ['user.text'] if role == 'user' else []},
                'content': [{'type': 'input_text' if role == 'user' else 'output_text', 'text': body}]}}) + '\n')

    def run_stream(self):
        with patch('cuntrol.telegram_stream.configured_codex_bridge', return_value=self.bridge):
            return run_once(self.config, self.state, self.api)

    def test_forwards_new_assistant_messages_once_without_replaying_history(self):
        self.event('assistant', 'commentary', 'Old progress')
        self.assertEqual('initialized', self.run_stream())
        self.event('user', None, 'Private owner message')
        self.event('assistant', 'commentary', 'Checking CI now.')
        self.event('assistant', 'final_answer', 'CI passed.')
        self.run_stream()
        self.assertEqual(['Veit\nPrivate owner message', 'Codex · progress\nChecking CI now.', 'Codex · final\nCI passed.'],
                         [m['text'] for m in self.api.sent])
        self.assertEqual('idle', self.run_stream())
        self.assertEqual(3, len(self.api.sent))

    def test_owner_context_removed_and_telegram_ingress_not_echoed(self):
        self.assertEqual('initialized', self.run_stream())
        self.event('user', None, '<in-app-browser-context source="ambient-ui-state">Private browser state</in-app-browser-context>\n\n## My request:\nPlease check staging.')
        self.event('user', None, 'Nachricht aus der verifizierten privaten FanClave-Telegram-Gruppe. Bridge wrapper')
        self.event('user', None, '<codex_internal_context>Continue the goal</codex_internal_context>', kinds=['goal.internal_context'])
        self.event('user', None, '<external_codex_apps_open_page>{}</external_codex_apps_open_page>', kinds=['additional_content.codex_apps_open_page'])
        self.run_stream()
        self.assertEqual(['Veit\nPlease check staging.'], [m['text'] for m in self.api.sent])

    def test_local_image_sent_as_verified_attachment_without_citations_or_paths(self):
        self.assertEqual('initialized', self.run_stream())
        file = self.state / THREAD / 'image.jpg'
        file.parent.mkdir(); file.write_bytes(b'example image')
        uploaded = []
        def send_file(params, path):
            uploaded.append((params, path))
            return {'message_id': 99, 'chat': {'id': -100}, 'from': {'id': 300},
                    'document': {'file_size': path.stat().st_size}}
        self.api.send_file = send_file
        self.event('assistant', 'final_answer', f'![Current staging canary]({file})\n<oai-mem-citation>Private memory</oai-mem-citation>')
        with patch('cuntrol.telegram_stream.MEDIA_ROOT', self.state):
            self.run_stream(); self.run_stream()
        self.assertEqual(1, len(uploaded))
        self.assertEqual(file, uploaded[0][1])
        self.assertEqual('Codex · image 2/2\nCurrent staging canary', uploaded[0][0]['caption'])
        self.assertNotIn(str(file), self.api.sent[0]['text'])
        self.assertNotIn('Private memory', self.api.sent[0]['text'])

    def test_marked_final_sends_only_its_image_and_rejects_other_thread_files(self):
        self.assertEqual('initialized', self.run_stream())
        file = self.state / THREAD / 'image.jpg'
        file.parent.mkdir(); file.write_bytes(b'image')
        foreign = self.state / 'other-thread' / 'private.jpg'
        foreign.parent.mkdir(); foreign.write_bytes(b'private image')
        uploaded = []
        def send_file(params, path):
            uploaded.append(path)
            return {'message_id': 99, 'chat': {'id': -100}, 'from': {'id': 300},
                    'document': {'file_size': path.stat().st_size}}
        self.api.send_file = send_file
        marker = self.bridge.marker({'group_id': self.group_id, 'update_id': 9})
        self.event('assistant', 'final_answer', f'{marker}\nReply handled by the outbox\n![Image]({file})\n![Other]({foreign})')
        with patch('cuntrol.telegram_stream.MEDIA_ROOT', self.state):
            self.run_stream()
        self.assertEqual([file], uploaded)
        self.assertEqual([], self.api.sent)

    def test_oversized_tool_event_does_not_strand_mirror_cursor(self):
        self.assertEqual('initialized', self.run_stream())
        with self.rollout.open('a') as file:
            file.write(json.dumps({'type': 'event_msg', 'payload': {'type': 'tool_output',
                'body': 'x' * (2 * 1024 * 1024 + 100)}}) + '\n')
        self.event('assistant', 'commentary', 'The next visible update')
        self.run_stream()
        self.assertEqual(['Codex · progress\nThe next visible update'],
                         [m['text'] for m in self.api.sent])

    def test_telegram_reply_marker_is_not_mirrored_twice(self):
        self.assertEqual('initialized', self.run_stream())
        job = {'group_id': self.group_id, 'update_id': 9}
        self.event('assistant', 'final_answer', self.bridge.marker(job) + '\nAnswered for Luka')
        self.run_stream()
        self.assertEqual([], self.api.sent)

    def test_redacts_credential_pattern_and_splits_long_messages(self):
        self.assertEqual('initialized', self.run_stream())
        self.event('assistant', 'commentary', 'Here is sk-' + 'a' * 24 + '. ' + 'x' * 6700)
        self.run_stream()
        self.assertEqual(3, len(self.api.sent))
        self.assertTrue(all('sk-' not in m['text'] for m in self.api.sent))
        self.assertTrue(all(len(m['text']) < 3300 for m in self.api.sent))

    def test_first_codex_progress_replaces_notice_and_preserves_inline_bold(self):
        self.assertEqual('initialized', self.run_stream())
        update = {'update_id': 41, 'message': {'message_id': 51,
            'text': '/ask@cuntrol_bot Check CI', 'from': {'id': 200, 'is_bot': False},
            'chat': {'id': -100, 'type': 'supergroup'}}}
        self.assertTrue(self.runtime.receive(self.api, update))
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.event('assistant', 'commentary', 'CI is **green** 🚀', turn_id='turn-1')
        self.run_stream()
        self.assertEqual(1, len(self.api.sent))
        self.assertEqual('Codex · progress\nCI is green 🚀', self.api.edited[-1]['text'])
        self.assertEqual([{'type': 'bold', 'offset': 23, 'length': 5}], self.api.edited[-1]['entities'])
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual('replied', db.execute("SELECT progress_stage FROM cuntrol_telegram_outbox WHERE id='progress:41'").fetchone()[0])

    def test_retention_deletes_only_confirmed_old_bot_messages(self):
        self.assertEqual('initialized', self.run_stream())
        for number in range(101):
            self.event('assistant', 'commentary', f'Update {number}')
        self.run_stream()
        self.assertEqual(101, len(self.api.sent))
        group = self.store.get(self.group_id)
        self.api.deleted = []
        original = self.api.call
        def call(method, params=None, **kwargs):
            if method == 'deleteMessage':
                self.api.deleted.append(params['message_id'])
                return True
            return original(method, params, **kwargs)
        with patch.object(self.api, 'call', side_effect=call):
            self.assertEqual(1, prune_bot_messages(self.runtime, self.api, group))
        self.assertEqual([78], self.api.deleted)


if __name__ == '__main__':
    unittest.main()
