import sqlite3
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cuntrol.telegram_backlog import backlog_content, run_once
from cuntrol.telegram_panel import choice_reply_id, init, selected_answers
from tests.test_telegram_panel import PanelTests


class BacklogTests(unittest.TestCase):
    setUp = PanelTests.setUp
    tearDown = PanelTests.tearDown
    card = PanelTests.card
    def run_backlog(self, now=None):
        with patch('cuntrol.telegram_backlog.configured_codex_bridge', return_value=self.bridge):
            return run_once(self.config, self.state, self.api, now=now,
                            deployment_config=self.state / 'missing-deployments.json')

    def test_backlog_status_48_hour_expiry_and_priority_pin(self):
        self.card('Build running', status='In Progress')
        self.card('Old completion', status='Done')
        with sqlite3.connect(self.state / 'cuntrol.sqlite3') as db:
            db.execute('UPDATE cards SET updated=? WHERE id=?', (time.time() - 49 * 3600, 'Old completion'))
        self.api.admin = True
        self.assertEqual('updated', self.run_backlog())
        self.assertEqual(1, len(self.api.sent))
        self.assertIn('🔄 in progress', self.api.sent[0]['text'])
        self.assertNotIn('Old completion', self.api.sent[0]['text'])
        self.assertEqual(1, len(self.api.pins))
        self.assertEqual('unchanged', self.run_backlog())
        self.card('CI blocked', status='BLOCKER')
        self.assertEqual('updated', self.run_backlog())
        self.assertEqual('blockers', self._pinned_slot())
        self.card('Decision needed', status='Waiting', choices=('Yes', 'No'))
        self.assertEqual('updated', self.run_backlog())
        self.assertEqual('decisions', self._pinned_slot())
        self.assertTrue(any('reply_markup' in sent for sent in self.api.sent))

    def test_panel_older_than_delete_window_is_closed_not_blocking(self):
        from cuntrol.telegram_cleanup import STUB
        from cuntrol.telegram_runtime import BotError
        self.card('Decision needed', status='Waiting', choices=('Yes', 'No'))
        self.assertEqual('updated', self.run_backlog())
        with sqlite3.connect(self.runtime.db_path) as db:
            old = {'id': db.execute("SELECT message_id FROM cuntrol_telegram_panel WHERE slot='decisions'").fetchone()[0]}
        call = self.api.call

        def refuse_old(method, params=None, **kwargs):
            if method == 'deleteMessage' and params['message_id'] == old['id']:
                raise BotError(400, method, 'http')  # older than 48 hours
            return call(method, params, **kwargs)
        self.api.call = refuse_old
        self.card('Second decision', status='Waiting', choices=('A', 'B'))
        self.assertEqual('updated', self.run_backlog())  # previously: 'delete_unknown' forever
        stub = [e for e in self.api.edited if e['message_id'] == old['id']]
        self.assertEqual([STUB], [e['text'] for e in stub])
        self.assertEqual({'inline_keyboard': []}, stub[0]['reply_markup'])
        self.assertIn('Second decision', self.api.sent[-1]['text'])

    def _pinned_slot(self):
        with sqlite3.connect(self.runtime.db_path) as db:
            return db.execute('SELECT slot FROM cuntrol_telegram_panel WHERE pinned=1').fetchone()[0]

    def test_own_pin_service_notice_is_removed(self):
        self.api.admin = True
        self.assertEqual('updated', self.run_backlog())
        with sqlite3.connect(self.runtime.db_path) as db:
            pinned_id = db.execute('SELECT message_id FROM cuntrol_telegram_panel WHERE pinned=1').fetchone()[0]
        update = {'update_id': 951, 'message': {'message_id': 952,
            'chat': {'id': -100}, 'from': {'id': 300, 'is_bot': True},
            'pinned_message': {'message_id': pinned_id, 'from': {'id': 300, 'is_bot': True}}}}
        self.runtime.process_update(self.api, update)
        self.assertEqual([952], self.api.deleted)

    def test_selected_answer_survives_card_revision_and_expires_after_48_hours(self):
        now = time.time()
        receipt = dict(card_id='decision', card_title='Deploy staging?', revision='old',
                       choice='Yes, deploy staging.', state='delivered', at=now)
        text = backlog_content([dict(id='decision', title='Staging deployed', status='Done',
                                     revision='new', record_updated=now)], now=now, selections=[receipt])
        self.assertIn('Deploy staging?', text)
        self.assertIn('☑ Yes, deploy staging.', text)
        self.assertIn('✓ delivered to Codex', text)
        self.assertNotIn('SELECTED ANSWERS', backlog_content([], now=now+49*3600, selections=[receipt]))
        receipt['state'] = 'blocked'
        self.assertIn('⚠ not delivered', backlog_content([], now=now, selections=[receipt]))

    def test_selected_answers_reconcile_only_exact_receipts_in_the_group(self):
        now = time.time()
        with sqlite3.connect(self.runtime.db_path) as db, sqlite3.connect(self.state / 'cuntrol.sqlite3') as replies:
            db.row_factory = sqlite3.Row
            init(db)
            for callback, group, state in [('exact', 'mine', 'queued'), ('mismatch', 'mine', 'unknown'),
                                           ('foreign', 'other', 'unknown')]:
                db.execute('''INSERT INTO cuntrol_telegram_panel_delivery
                    (callback_data,group_id,card_id,revision,choice,state,at) VALUES(?,?,?,?,?,?,?)''',
                    (callback, group, callback, 'rev', 'Yes', state, now))
                replies.execute('INSERT INTO replies(id,card,revision,body,state) VALUES(?,?,?,?,?)',
                                (choice_reply_id(callback), callback, 'rev',
                                 'Different answer' if callback == 'mismatch' else 'Yes', 'delivered'))
            replies.commit()
            rows = selected_answers(db, self.state, 'mine', now - 1)
            self.assertEqual({'exact': 'delivered', 'mismatch': 'unknown'},
                             {r['callback_data']: r['state'] for r in rows})
            self.assertEqual('queued', db.execute('SELECT state FROM cuntrol_telegram_panel_delivery '
                                                 'WHERE callback_data=?', ('exact',)).fetchone()[0])


if __name__ == '__main__':
    unittest.main()
