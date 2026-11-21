import json
import sqlite3
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from cuntrol.telegram_codex import CodexThreadBridge
from cuntrol.telegram_groups import FANCLAVE_CODEX_CAPABILITIES, TelegramGroupStore
from cuntrol.telegram_panel import answer_decision, deliver_choices, note_human, panel_content, run_once, sync_pins, team_cards
from cuntrol.telegram_runtime import GroupRuntime
from tests.test_telegram_codex import API, Desktop, THREAD


class PanelAPI(API):
    def __init__(self):
        super().__init__()
        self.edited = []
        self.deleted = []
        self.callbacks = []
        self.pins = []
        self.admin = False

    def call(self, method, params=None, **kwargs):
        if method == 'editMessageText':
            self.edited.append(params)
            return {'message_id': params['message_id'], 'chat': {'id': params['chat_id']},
                    'from': {'id': 300}, 'text': params['text']}
        if method == 'deleteMessage':
            self.deleted.append(params['message_id'])
            return True
        if method == 'answerCallbackQuery':
            self.callbacks.append(params)
            return True
        if method == 'getChatMember' and params['user_id'] == 300 and self.admin:
            return {'status': 'administrator', 'user': {'id': 300, 'is_bot': True},
                    'can_pin_messages': True}
        if method == 'pinChatMessage':
            self.pins.append(params)
            return True
        if method == 'unpinChatMessage':
            return True
        return super().call(method, params, **kwargs)


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        self.group_id = str(uuid.uuid4())
        self.rollout = self.state / ('rollout-' + THREAD + '.jsonl')
        self.rollout.write_text('')
        self.bridge = CodexThreadBridge('/tmp/unused', THREAD, self.group_id, self.rollout)
        self.bridge.desktop = Desktop()
        self.store = TelegramGroupStore(self.state / 'telegram-groups.sqlite3')
        self.api = PanelAPI()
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
        with sqlite3.connect(self.state / 'cuntrol.sqlite3') as db:
            db.executescript('''CREATE TABLE cards(id TEXT PRIMARY KEY,revision TEXT,body TEXT,updated REAL);
                              CREATE TABLE archived(viewer TEXT,card TEXT,at REAL);
                              CREATE TABLE replies(id TEXT PRIMARY KEY,card TEXT,revision TEXT,body TEXT,state TEXT);''')

    def tearDown(self):
        self.temp.cleanup()

    def card(self, identifier, *, visibility='team', thread=THREAD, status='BLOCKER', choices=()):
        body = {'id': identifier, 'project': 'FanClave', 'title': identifier,
                'visibility': visibility, 'thread_id': thread, 'status': status,
                'waiting_on': 'CI result', 'needs_owner': bool(choices), 'choices': list(choices)}
        with sqlite3.connect(self.state / 'cuntrol.sqlite3') as db:
            db.execute('INSERT OR REPLACE INTO cards VALUES(?,?,?,0)', (identifier, 'rev1', json.dumps(body)))

    def commentary(self, body):
        with self.rollout.open('a') as stream:
            stream.write(json.dumps({'timestamp': datetime.now(timezone.utc).isoformat(),
                'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
                'phase': 'commentary', 'id': str(uuid.uuid4()),
                'content': [{'type': 'output_text', 'text': body}]}}) + '\n')

    def run_panel(self):
        with patch('cuntrol.telegram_panel.configured_codex_bridge', return_value=self.bridge):
            return run_once(self.config, self.state, self.api)

    def test_three_messages_edit_then_move_after_human_message(self):
        self.card('CI blocked')
        self.commentary('The CI runner is checking the API tests.')
        self.assertEqual('updated', self.run_panel())
        self.assertEqual(3, len(self.api.sent))
        self.assertTrue(self.api.sent[0]['text'].startswith('BLOCKERS'))
        self.assertTrue(self.api.sent[1]['text'].startswith('DECISIONS'))
        self.assertTrue(self.api.sent[2]['text'].startswith('LATEST CODEX MESSAGE'))
        self.assertEqual('unchanged', self.run_panel())
        self.commentary('The API build failed because a dependency is missing.')
        self.assertEqual('updated', self.run_panel())
        self.assertTrue(self.api.edited)
        self.assertEqual(3, len(self.api.sent))
        group = self.store.get(self.group_id)
        self.assertFalse(note_human(self.runtime, group, {'chat': {'id': -100},
            'from': {'id': 100, 'is_bot': False}, 'message_id': 999,
            'pinned_message': {'message_id': 78}}))
        self.assertTrue(note_human(self.runtime, group, {'chat': {'id': -100},
            'from': {'id': 200, 'is_bot': False}, 'message_id': 1000, 'text': 'hi'}))
        self.assertEqual('updated', self.run_panel())
        self.assertEqual(3, len(self.api.deleted))
        self.assertEqual(6, len(self.api.sent))

    def test_only_blockers_and_decisions_are_silently_pinned(self):
        self.assertEqual('updated', self.run_panel())
        self.assertFalse(self.api.pins)
        self.api.admin = True
        self.assertEqual('pinned', sync_pins(self.runtime, self.api, self.store.get(self.group_id), force=True))
        self.assertEqual([78, 79], sorted(p['message_id'] for p in self.api.pins))
        self.assertTrue(all(p['disable_notification'] for p in self.api.pins))
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual([('blockers', 1), ('decisions', 1), ('latest', 0)],
                list(db.execute('SELECT slot,pinned FROM cuntrol_telegram_panel ORDER BY slot')))

    def test_all_team_fanclave_cards_but_no_private_cards_enter_panel(self):
        self.card('private', visibility='private', choices=('Yes', 'No'))
        self.card('other-task', thread=str(uuid.uuid4()), choices=('Yes', 'No'))
        self.card('current-task', status='Waiting', choices=('Continue', 'Pause'))
        cards = team_cards(self.state, THREAD, 'project')
        self.assertEqual(['other-task', 'current-task'], [c['id'] for c in cards])
        content, mappings = panel_content(cards, [], ())
        self.assertEqual(4, len(mappings))
        self.assertEqual(2, len(content['decisions'][1]['inline_keyboard'][0]))

    def test_decision_button_is_queued_for_its_own_card_once(self):
        self.card('release decision', status='Waiting', choices=('Continue', 'Pause'))
        self.assertEqual('updated', self.run_panel())
        with sqlite3.connect(self.runtime.db_path) as db:
            callback, = db.execute('SELECT callback_data FROM cuntrol_telegram_panel_choices ORDER BY choice LIMIT 1').fetchone()
            panel_id, = db.execute("SELECT message_id FROM cuntrol_telegram_panel WHERE slot='decisions'").fetchone()
        update = {'update_id': 44, 'callback_query': {'id': 'query-1', 'data': callback,
            'from': {'id': 200}, 'message': {'message_id': panel_id, 'chat': {'id': -100}}}}
        with sqlite3.connect(self.state / 'cuntrol.sqlite3') as db:
            db.execute("INSERT INTO replies VALUES('web','release decision','rev1','Pause','queued')")
        self.assertTrue(answer_decision(self.runtime, self.api, update))
        self.assertIn('changed', self.api.callbacks[-1]['text'])
        self.assertFalse(panel_content(team_cards(self.state, THREAD, 'project'), [], ())[1])
        with sqlite3.connect(self.state / 'cuntrol.sqlite3') as db:
            db.execute("UPDATE replies SET state='blocked' WHERE id='web'")
        self.assertTrue(answer_decision(self.runtime, self.api, update))
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual(1, db.execute('SELECT count(*) FROM cuntrol_telegram_panel_delivery WHERE card_id=? AND state=?',
                                           ('release decision', 'queued')).fetchone()[0])
            self.assertEqual(0, db.execute('SELECT count(*) FROM cuntrol_telegram_jobs WHERE update_id=44').fetchone()[0])
        self.assertTrue(answer_decision(self.runtime, self.api, update))
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual(1, db.execute('SELECT count(*) FROM cuntrol_telegram_panel_delivery').fetchone()[0])

    def test_other_task_decision_uses_card_reply_route(self):
        other = str(uuid.uuid4())
        self.card('another FanClave decision', thread=other, status='Waiting', choices=('Proceed', 'Stop'))
        self.assertEqual('updated', self.run_panel())
        with sqlite3.connect(self.runtime.db_path) as db:
            callback, = db.execute('SELECT callback_data FROM cuntrol_telegram_panel_choices ORDER BY choice LIMIT 1').fetchone()
            panel_id, = db.execute("SELECT message_id FROM cuntrol_telegram_panel WHERE slot='decisions'").fetchone()
        self.assertTrue(answer_decision(self.runtime, self.api, {'update_id': 45, 'callback_query':
            {'id': 'query-2', 'data': callback, 'from': {'id': 200},
             'message': {'message_id': panel_id, 'chat': {'id': -100}}}}))
        (self.state / 'session-key').write_text('local-session')
        class Response:
            status = 200
            def __init__(self, body): self.body = body
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read(self, *_): return json.dumps(self.body).encode()

        seen = []
        def urlopen(request, timeout):
            if request.full_url.endswith('/api/snapshot'):
                return Response({'csrf': 'local-csrf', 'cards': [{**team_cards(self.state, THREAD, 'project')[0],
                    'archived': False}]})
            body = json.loads(request.data)
            seen.append(body)
            with sqlite3.connect(self.state / 'cuntrol.sqlite3') as db:
                db.execute('INSERT INTO replies VALUES(?,?,?,?,?)',
                           (body['id'], body['card'], body['revision'], body['text'], 'delivered'))
            return Response({'ok': True})
        with patch('cuntrol.telegram_panel.urllib.request.urlopen', side_effect=urlopen):
            self.assertEqual('delivered', deliver_choices(self.state))
        self.assertEqual('another FanClave decision', seen[0]['card'])
        self.assertEqual('rev1', seen[0]['revision'])
        self.assertEqual([], self.bridge.desktop.calls)


if __name__ == '__main__':
    unittest.main()
