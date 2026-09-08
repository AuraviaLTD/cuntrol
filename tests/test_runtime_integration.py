import json
import sqlite3
import tempfile
import threading
import unittest
import uuid
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from cuntrol.desktop import DeliveryError
from cuntrol.runtime import RuntimeObserver
from cuntrol.server import App, handler_for


OWNER = str(uuid.UUID(int=201))
PRIVATE_OWNER = str(uuid.UUID(int=202))
REQUEST_REVISION = 'a' * 64


def native_request(private=False):
    return dict(id='approval-1', revision=REQUEST_REVISION, kind='command_approval',
                title='Private native question' if private else 'Run a synthetic check',
                details='PRIVATE-RUNTIME-DETAIL' if private else 'Synthetic command', questions=[],
                choices=[dict(value='accept', label='Erlauben'), dict(value='decline', label='Ablehnen')],
                can_respond=True)


class RuntimeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = {}
        self.records = {}
        for visibility, ids, owner in (('team', ['team-main', 'team-sibling'], OWNER),
                                       ('private', ['private-card'], PRIVATE_OWNER)):
            directory = self.root / visibility
            directory.mkdir()
            for card_id in ids:
                record = dict(id=card_id, title='Synthetic ' + card_id, project='Test',
                              status='Waiting', outcome='Existing source checkpoint', next='Continue',
                              kind='Task', visibility=visibility, team_safe=visibility == 'team', thread_id=owner)
                path = directory / (card_id + '.json')
                path.write_text(json.dumps(record))
                self.paths[card_id], self.records[card_id] = path, record
        self.metadata = self.root / 'codex-state.sqlite3'
        with sqlite3.connect(self.metadata) as db:
            db.execute('CREATE TABLE threads(id TEXT PRIMARY KEY, archived INTEGER, archived_at INTEGER)')
            db.executemany('INSERT INTO threads VALUES(?,0,NULL)', [(OWNER,), (PRIVATE_OWNER,)])
        self.states = {
            owner: dict(state='waiting_input', label='Rückfrage', stale=False, requests=[native_request(private)],
                        observed_at=12345, active_turn_id='synthetic-turn')
            for owner, private in ((OWNER, False), (PRIVATE_OWNER, True))}
        self.desktop = Mock()
        self.desktop.respond.return_value = {'confirmed': True}
        self.desktop.allowed = {OWNER, PRIVATE_OWNER}
        self.runtime = RuntimeObserver(self.desktop, autostart=False)
        self.runtime.set_cards = Mock(wraps=self.runtime.set_cards)
        config = dict(sources=[dict(path=str(self.root / visibility), visibility=visibility) for visibility in ('team', 'private')],
                      desktop=dict(socket='synthetic-only', state_db=str(self.metadata),
                                   allowed_threads=[OWNER, PRIVATE_OWNER]))
        with patch('cuntrol.server.Desktop', return_value=self.desktop), \
                patch('cuntrol.server.RuntimeObserver', return_value=self.runtime):
            self.app = App(config, self.root / 'cuntrol-state')
        with self.runtime._lock:
            self.runtime._views.update(self.states)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def card(self, card_id='team-main'):
        return next(c for c in self.app.snapshot()['cards'] if c['id'] == card_id)

    def payload(self, card_id='team-main', **updates):
        card = next(c for c in self.app.store.snapshot() if c['id'] == card_id)
        return dict(dict(card=card_id, revision=card['revision'], id=str(uuid.uuid4()),
                         request_id='approval-1', request_revision=REQUEST_REVISION,
                         answer={'decision': 'accept'}), **updates)

    def post(self, body=None, headers=None):
        port = self.server.server_port
        request_headers = {'Origin': f'http://127.0.0.1:{port}', 'Cookie': 'cuntrol=' + self.app.session,
                           'Content-Type': 'application/json', 'X-Cuntrol-CSRF': self.app.csrf}
        request_headers.update(headers or {})
        connection = HTTPConnection('127.0.0.1', port, timeout=4)
        connection.request('POST', '/api/codex-request', json.dumps(body if body is not None else self.payload()), request_headers)
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    def ledger(self):
        with self.app.store.db() as db:
            return [dict(row) for row in db.execute('SELECT id,card,thread,request,revision,state FROM codex_responses')]

    def test_runtime_is_mapped_to_exact_owner_without_rewriting_source_status(self):
        before = self.app.store.snapshot()
        snapshot = self.app.snapshot()['cards']
        public = [c for c in snapshot if c['visibility'] == 'team']
        private = next(c for c in snapshot if c['visibility'] == 'private')
        self.assertTrue(all(c['codex']['requests'][0]['title'] == 'Run a synthetic check' for c in public))
        self.assertEqual('Private native question', private['codex']['requests'][0]['title'])
        self.assertNotIn('PRIVATE-RUNTIME-DETAIL', json.dumps(public))
        self.assertTrue(all(c['status'] == 'Waiting' for c in snapshot))
        self.assertEqual(before, self.app.store.snapshot())
        observed = self.runtime.set_cards.call_args.args[0]
        self.assertEqual({'team-main', 'team-sibling', 'private-card'}, {c['id'] for c in observed})
        self.desktop.send.assert_not_called()
        self.desktop.open_thread.assert_not_called()
        self.desktop.respond.assert_not_called()

    def test_archived_cards_and_owner_lifecycle_are_not_observed(self):
        private = self.card('private-card')
        self.app.store.set_archived(private['id'], private['revision'], True)
        with sqlite3.connect(self.metadata) as db:
            db.execute('UPDATE threads SET archived=1,archived_at=12345 WHERE id=?', (OWNER,))
        self.app.refresh()
        self.assertEqual({'team-main', 'team-sibling', 'private-card'},
                         {c['id'] for c in self.runtime.set_cards.call_args.args[0]})
        self.assertEqual(set(), self.runtime._wanted)
        self.assertTrue(all(not c.get('codex') for c in self.app.snapshot()['cards']))
        self.desktop.respond.assert_not_called()

    def test_private_owner_details_stay_private_even_when_private_card_is_archived(self):
        self.records['team-main']['thread_id'] = PRIVATE_OWNER
        self.paths['team-main'].write_text(json.dumps(self.records['team-main']))
        self.app.refresh()
        public = self.card()
        self.assertTrue(public['codex']['private_details'])
        self.assertNotIn('requests', public['codex'])
        self.assertNotIn('PRIVATE-RUNTIME-DETAIL', json.dumps(public))
        self.assertEqual('Private native question', self.card('private-card')['codex']['requests'][0]['title'])
        private = self.card('private-card')
        self.app.store.set_archived(private['id'], private['revision'], True)
        self.app.refresh()
        public = self.card()
        self.assertTrue(public['codex']['private_details'])
        self.assertNotIn('requests', public['codex'])
        self.assertNotIn('PRIVATE-RUNTIME-DETAIL', json.dumps(public))
        self.assertIn(PRIVATE_OWNER, self.runtime._wanted)
        self.desktop.send.assert_not_called()
        self.desktop.open_thread.assert_not_called()

    def test_native_response_requires_auth_csrf_origin_and_valid_body(self):
        for headers in ({'Cookie': ''}, {'X-Cuntrol-CSRF': ''}, {'Origin': 'https://invalid.example'}, {'Host': 'invalid.example'}):
            with self.subTest(headers=headers):
                self.assertEqual(403, self.post(headers=headers)[0])
        invalid = [dict(id='not-a-uuid'), dict(request_id=''), dict(request_id='x' * 513),
                   dict(request_revision='not-a-hash'), dict(request_revision=12),
                   dict(answer='accept'), dict(answer={'value': 'x' * 10001})]
        for updates in invalid:
            with self.subTest(updates=updates):
                self.assertEqual(409, self.post(self.payload(**updates))[0])
        self.desktop.respond.assert_not_called()
        self.assertEqual([], self.ledger())

    def test_changed_card_or_reassigned_owner_invalidates_old_request_context(self):
        old = self.payload()
        self.records['team-main']['thread_id'] = PRIVATE_OWNER
        self.paths['team-main'].write_text(json.dumps(self.records['team-main']))
        self.assertEqual(409, self.post(old)[0])
        self.desktop.respond.assert_not_called()
        self.assertEqual([], self.ledger())
        self.assertEqual(PRIVATE_OWNER, self.card()['thread_id'])

    def test_archived_and_removed_owner_reject_before_native_response_or_ledger_write(self):
        with sqlite3.connect(self.metadata) as db:
            db.execute('UPDATE threads SET archived=1,archived_at=12345 WHERE id=?', (OWNER,))
        self.assertEqual(409, self.post()[0])
        with sqlite3.connect(self.metadata) as db:
            db.execute('DELETE FROM threads WHERE id=?', (OWNER,))
        self.app.refresh()
        self.app.refresh()
        self.assertEqual(409, self.post()[0])
        self.desktop.respond.assert_not_called()
        self.assertEqual([], self.ledger())

    def test_same_native_response_across_sibling_cards_is_delivered_once(self):
        before = self.app.store.snapshot()
        body = self.payload()
        code, accepted = self.post(body)
        self.assertEqual(200, code)
        self.assertEqual('delivered', accepted['state'])
        self.assertEqual('delivered', self.post(body)[1]['state'])
        sibling = self.payload('team-sibling')
        self.assertEqual('delivered', self.post(sibling)[1]['state'])
        self.desktop.respond.assert_called_once_with(OWNER, 'approval-1', {'decision': 'accept'}, REQUEST_REVISION)
        self.assertEqual(1, len(self.ledger()))
        self.assertEqual(body['id'], self.ledger()[0]['id'])
        self.assertEqual(before, self.app.store.snapshot())
        for card_id in ('team-main', 'team-sibling'):
            current = self.card(card_id)
            self.assertEqual('Waiting', current['status'])
            request = current['codex']['requests'][0]
            self.assertEqual('delivered', request['response']['state'])
            self.assertFalse(request['can_respond'])
            self.assertNotIn('answer', request['response'])
        other = self.card('private-card')['codex']['requests'][0]
        self.assertNotIn('response', other)
        self.assertTrue(other['can_respond'])
        self.desktop.send.assert_not_called()
        self.desktop.open_thread.assert_not_called()

    def test_different_answer_cannot_replace_an_accepted_request(self):
        body = self.payload()
        self.assertEqual(200, self.post(body)[0])
        self.assertEqual(409, self.post({**body, 'answer': {'decision': 'decline'}})[0])
        self.assertEqual(409, self.post(self.payload(answer={'decision': 'decline'}))[0])
        self.desktop.respond.assert_called_once()
        self.assertEqual(1, len(self.ledger()))

    def test_ambiguous_response_is_not_resent_with_same_or_new_client_id(self):
        self.desktop.respond.side_effect = DeliveryError('Synthetic unconfirmed receipt', ambiguous=True)
        body = self.payload()
        self.assertEqual('unknown', self.post(body)[1]['state'])
        self.assertEqual('unknown', self.post(body)[1]['state'])
        self.assertEqual('unknown', self.post(self.payload('team-sibling'))[1]['state'])
        self.desktop.respond.assert_called_once()
        self.assertEqual('unknown', self.ledger()[0]['state'])
        self.assertFalse(self.card()['codex']['requests'][0]['can_respond'])
        self.assertEqual('Waiting', self.card()['status'])

    def test_confirmed_pre_dispatch_block_can_retry_without_an_extra_ledger_entry(self):
        self.desktop.respond.side_effect = DeliveryError('Synthetic task not loaded')
        body = self.payload()
        self.assertEqual('blocked', self.post(body)[1]['state'])
        self.assertTrue(self.card()['codex']['requests'][0]['can_respond'])
        self.desktop.respond.side_effect = None
        self.assertEqual('delivered', self.post(self.payload('team-sibling'))[1]['state'])
        self.assertEqual(2, self.desktop.respond.call_count)
        self.assertEqual(1, len(self.ledger()))
        self.assertEqual(body['id'], self.ledger()[0]['id'])

    def test_identical_native_request_ids_on_other_owners_remain_independent(self):
        self.assertEqual('delivered', self.post()[1]['state'])
        self.assertEqual('delivered', self.post(self.payload('private-card', answer={'decision': 'decline'}))[1]['state'])
        self.assertEqual(2, self.desktop.respond.call_count)
        self.assertEqual({OWNER, PRIVATE_OWNER}, {row['thread'] for row in self.ledger()})
        public = [c for c in self.app.snapshot()['cards'] if c['visibility'] == 'team']
        self.assertNotIn('PRIVATE-RUNTIME-DETAIL', json.dumps(public))
        self.assertEqual('Waiting', self.card('private-card')['status'])

    def test_confirmed_pre_dispatch_rejection_allows_a_corrected_native_answer(self):
        self.desktop.respond.side_effect = DeliveryError('Synthetic invalid choice rejected before dispatch')
        original = self.payload(answer={})
        self.assertEqual('blocked', self.post(original)[1]['state'])
        self.desktop.respond.side_effect = None
        corrected = self.payload('team-sibling', answer={'decision': 'accept'})
        self.assertEqual('delivered', self.post(corrected)[1]['state'])
        self.assertEqual(2, self.desktop.respond.call_count)
        self.desktop.respond.assert_called_with(OWNER, 'approval-1', {'decision': 'accept'}, REQUEST_REVISION)
        self.assertEqual(1, len(self.ledger()))
        self.assertEqual(original['id'], self.ledger()[0]['id'])
        self.assertEqual('delivered', self.post(corrected)[1]['state'])
        self.assertEqual(2, self.desktop.respond.call_count)
        self.assertEqual(409, self.post(original)[0])


if __name__ == '__main__':
    unittest.main()
