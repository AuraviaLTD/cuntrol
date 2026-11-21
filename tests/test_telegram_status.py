import json
import sqlite3
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from cuntrol.telegram_codex import CodexThreadBridge
from cuntrol.telegram_groups import FANCLAVE_CODEX_CAPABILITIES, TelegramGroupStore
from cuntrol.telegram_runtime import GroupRuntime
from cuntrol.telegram_status import capacity_green, parse_summary, recent_commentary, run
from tests.test_telegram_codex import API, Desktop, THREAD


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        self.group_id = str(uuid.uuid4())
        self.rollout = self.state / ('rollout-' + THREAD + '.jsonl')
        self.rollout.write_text('')
        self.bridge = CodexThreadBridge('/tmp/unused', THREAD, self.group_id, self.rollout)
        self.bridge.desktop = Desktop()
        self.capacity = self.state / 'capacity.json'
        self.capacity.write_text(json.dumps({'level': 'green',
            'checked_at': datetime.now(timezone.utc).isoformat()}))
        self.config = {'capacity_status': str(self.capacity), 'owner_id': 100,
                       'bot_username': 'cuntrol_bot', 'bot_id': 300,
                       'claude_binary': '/tmp/claude', 'team_insights_checkout': '/tmp/repo',
                       'token_file': '/tmp/token'}
        self.api = API()
        store = TelegramGroupStore(self.state / 'telegram-groups.sqlite3')
        runtime = GroupRuntime(store, self.state, 'cuntrol_bot', 300, 100, codex_bridge=self.bridge)
        group = store.save({'id': self.group_id, 'name': 'FanClave',
            'members': [{'name': 'Veit', 'role': 'owner', 'telegram_username': '@veitos', 'telegram_user_id': '100'},
                        {'name': 'Luka', 'role': 'member', 'telegram_username': '@hufpuf', 'telegram_user_id': '200'}],
            'bot': {'name': 'Cuntrol', 'username': '@cuntrol_bot'},
            'project_allowlist': ['FanClave'],
            'trigger': {'mode': 'mention_only', 'respond_to_bots': False},
            'retention': {'mode': 'none', 'hours': 0},
            'capabilities': {key: True for key in FANCLAVE_CODEX_CAPABILITIES}})
        runtime.bind_group(self.api, group['id'], group['revision'], '-100')

    def tearDown(self):
        self.temp.cleanup()

    def commentary(self, identifier, body):
        self.rollout.write_text(self.rollout.read_text() + json.dumps({
            'timestamp': datetime.now(timezone.utc).isoformat(), 'type': 'response_item',
            'payload': {'type': 'message', 'id': identifier, 'role': 'assistant',
                        'phase': 'commentary', 'content': [{'type': 'output_text', 'text': body}]}}) + '\n')

    def test_only_recent_assistant_commentary_is_source(self):
        self.commentary('a', 'CI is running the API tests.')
        with self.rollout.open('a') as stream:
            stream.write(json.dumps({'timestamp': datetime.now(timezone.utc).isoformat(),
                'type': 'response_item', 'payload': {'type': 'message', 'id': 'b', 'role': 'user',
                'content': [{'type': 'output_text', 'text': 'secret user data'}]}}) + '\n')
        self.assertEqual(['a'], [row[0] for row in recent_commentary(self.rollout)])

    def test_summary_is_queued_once_and_skips_unchanged_or_red(self):
        self.commentary('a', 'CI is running the API build.')
        calls = []
        def model(*_args, **_kwargs):
            calls.append(1)
            return 'completed', json.dumps({'status': 'Building API',
                'detail': 'CI is running the API build.', 'changed': True}), 'completed'
        with patch('cuntrol.telegram_status.configured_codex_bridge', return_value=self.bridge), \
             patch('cuntrol.telegram_status.BotAPI', return_value=self.api):
            self.assertEqual('queued', run(self.config, self.state, model))
            self.assertEqual('unchanged_source', run(self.config, self.state, model))
            self.assertEqual(1, len(calls))
            self.commentary('b', 'The API build moved to the next validation step.')
            self.assertEqual('cooldown', run(self.config, self.state, model))
            self.assertEqual(1, len(calls))
            with sqlite3.connect(self.state / 'telegram-groups.sqlite3') as db:
                self.assertEqual(1, db.execute("SELECT count(*) FROM cuntrol_telegram_outbox WHERE id LIKE 'status:%'").fetchone()[0])
            self.capacity.write_text(json.dumps({'level': 'red',
                'checked_at': datetime.now(timezone.utc).isoformat()}))
            self.commentary('c', 'The build failed and is being repaired.')
            self.assertEqual('capacity', run(self.config, self.state, model))
            self.assertEqual(1, len(calls))

    def test_summary_validation_rejects_private_or_unstructured_output(self):
        self.assertIsNone(parse_summary('not JSON'))
        self.assertIsNone(parse_summary(json.dumps({'status': 'Email me at a@example.org',
            'detail': 'foo', 'changed': True})))
        self.assertFalse(capacity_green('/missing/status.json'))


if __name__ == '__main__':
    unittest.main()
