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

from worksignal.desktop import Desktop, DeliveryError
from worksignal.server import App, handler_for


OWNER = str(uuid.UUID(int=100))
UNKNOWN = str(uuid.UUID(int=101))


class Context:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


class LifecycleIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / 'records'
        self.source.mkdir()
        self.file = self.source / 'card.json'
        self.record = dict(id='task:synthetic-owner', title='Synthetic task', project='Test',
                           status='BLOCKER', outcome='A source checkpoint', next='Continue',
                           visibility='team', team_safe=True, thread_id=OWNER,
                           choices=['Continue'], actions=['unlock'])
        self.file.write_text(json.dumps(self.record))
        self.metadata = self.root / 'codex-state.sqlite3'
        with sqlite3.connect(self.metadata) as db:
            db.execute('CREATE TABLE threads(id TEXT PRIMARY KEY, archived INTEGER, archived_at INTEGER)')
            db.execute('INSERT INTO threads VALUES(?,0,NULL)', (OWNER,))
        config = dict(sources=[dict(path=str(self.source), visibility='team')],
                      desktop=dict(state_db=str(self.metadata)),
                      actions=dict(unlock=dict(kind='unlock_bitwarden', label='Entsperren')))
        self.app = App(config, self.root / 'worksignal-state')
        self.server = None

    def tearDown(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def state(self, archived, archived_at=None):
        with sqlite3.connect(self.metadata) as db:
            db.execute('UPDATE threads SET archived=?,archived_at=? WHERE id=?', (archived, archived_at, OWNER))

    def remove(self):
        with sqlite3.connect(self.metadata) as db:
            db.execute('DELETE FROM threads WHERE id=?', (OWNER,))

    def card(self):
        return self.app.snapshot()['cards'][0]

    def start_http(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def post(self, route, fields):
        current = self.app.store.snapshot()[0]
        body = dict(card=current['id'], revision=current['revision'], **fields)
        port = self.server.server_port
        headers = {'Origin': f'http://127.0.0.1:{port}', 'Cookie': 'worksignal=' + self.app.session,
                   'Content-Type': 'application/json', 'X-Worksignal-CSRF': self.app.csrf}
        connection = HTTPConnection('127.0.0.1', port, timeout=4)
        connection.request('POST', '/api/' + route, json.dumps(body), headers)
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    def test_state_db_without_desktop_socket_projects_and_publishes_lifecycle(self):
        self.assertIsNone(self.app.desktop)
        before = self.app.store.snapshot()[0]
        self.assertEqual('active', self.card()['owner_state'])
        self.assertFalse(self.card()['archived_manually'])
        version = self.app.version
        source = self.file.read_bytes()
        self.state(1, 12345)
        self.app.refresh()
        archived = self.card()
        self.assertGreater(self.app.version, version)
        self.assertEqual('archived', archived['owner_state'])
        self.assertFalse(archived['owner_state_stale'])
        self.assertTrue(archived['archived'])
        self.assertFalse(archived['archived_manually'])
        self.assertEqual([], archived['actions'])
        self.assertEqual([], archived['choices'])
        for key in ('id', 'revision', 'unread', 'status', 'thread_id'):
            self.assertEqual(before[key], archived[key])
        self.assertEqual(before, self.app.store.snapshot()[0])
        self.assertEqual(source, self.file.read_bytes())
        self.state(0)
        self.app.refresh()
        restored = self.card()
        self.assertFalse(restored['archived'])
        self.assertEqual('active', restored['owner_state'])
        self.assertEqual(['Continue'], restored['choices'])
        self.assertEqual('unlock', restored['actions'][0]['id'])

    def test_owner_restore_keeps_explicit_manual_card_archive(self):
        current = self.card()
        self.app.store.set_archived(current['id'], current['revision'], True)
        self.state(1, 12345)
        self.app.refresh()
        self.assertTrue(self.card()['archived_manually'])
        self.state(0)
        self.app.refresh()
        self.assertEqual('active', self.card()['owner_state'])
        self.assertTrue(self.card()['archived_manually'])
        self.assertTrue(self.card()['archived'])
        self.assertEqual(current['revision'], self.card()['revision'])

    def test_removed_owner_disappears_after_two_polls_without_deleting_card_history(self):
        before = self.app.store.snapshot()
        self.remove()
        self.app.refresh()
        self.assertEqual('active', self.card()['owner_state'])
        self.assertTrue(self.card()['owner_state_stale'])
        self.app.refresh()
        self.assertEqual([], self.app.snapshot()['cards'])
        self.assertEqual(before, self.app.store.snapshot())
        with self.assertRaises(DeliveryError) as error:
            self.app.require_owner(OWNER)
        self.assertFalse(error.exception.ambiguous)

    def test_unavailable_metadata_retains_cards_and_exposes_separate_thread_error(self):
        self.state(1, 12345)
        self.app.refresh()
        before = self.app.store.snapshot()
        self.metadata.rename(self.root / 'temporarily-unavailable.sqlite3')
        self.app.refresh()
        snapshot = self.app.snapshot()
        self.assertIsNone(snapshot['source_error'])
        self.assertTrue(snapshot['thread_error'])
        self.assertNotIn(str(self.root), snapshot['thread_error'])
        self.assertEqual('archived', snapshot['cards'][0]['owner_state'])
        self.assertTrue(snapshot['cards'][0]['owner_state_stale'])
        self.assertTrue(snapshot['cards'][0]['archived'])
        self.assertEqual(before, self.app.store.snapshot())
        with self.assertRaises(DeliveryError):
            self.app.require_owner(OWNER)

    def test_never_observed_owner_is_unknown_and_not_a_deleted_task(self):
        self.record['thread_id'] = UNKNOWN
        self.file.write_text(json.dumps(self.record))
        for _ in range(3):
            self.app.refresh()
        self.assertEqual('unknown', self.card()['owner_state'])
        self.assertFalse(self.card()['owner_state_stale'])
        self.assertFalse(self.card()['archived'])
        self.app.require_owner(UNKNOWN)
        self.assertEqual(['Continue'], self.card()['choices'])

    def test_saved_delivery_owner_is_guarded_after_source_owner_changes(self):
        # Durable action results retain their original owner after source changes.
        self.state(1, 12345)
        self.record['thread_id'] = UNKNOWN
        self.file.write_text(json.dumps(self.record))
        self.app.refresh()
        self.assertEqual(UNKNOWN, self.card()['thread_id'])
        self.assertEqual('unknown', self.card()['owner_state'])
        with self.assertRaises(DeliveryError) as error:
            self.app.require_owner(OWNER)
        self.assertFalse(error.exception.ambiguous)

    def test_previously_known_delivery_owner_stays_guarded_after_source_change_and_deletion(self):
        self.remove()
        self.record['thread_id'] = UNKNOWN
        self.file.write_text(json.dumps(self.record))
        self.app.refresh()
        self.app.refresh()
        with self.assertRaises(DeliveryError) as error:
            self.app.require_owner(OWNER)
        self.assertFalse(error.exception.ambiguous)

    def test_owner_updates_continue_when_card_source_is_temporarily_unreadable(self):
        before = self.app.store.snapshot()
        self.file.write_text('{incomplete source write')
        self.state(1, 12345)
        self.app.refresh()
        self.assertTrue(self.app.snapshot()['source_error'])
        self.assertIsNone(self.app.snapshot()['thread_error'])
        self.assertEqual('archived', self.card()['owner_state'])
        self.assertTrue(self.card()['archived'])
        self.assertEqual(before, self.app.store.snapshot())

    def test_archived_removed_and_stale_owner_guards_run_before_http_mutations(self):
        self.start_http()
        self.app.desktop = Mock()
        routes = dict(archive=dict(archived=False), action=dict(action='unlock', id=str(uuid.uuid4())),
                      **{'action-retry': dict(event_id=str(uuid.uuid4()))},
                      reply=dict(text='Synthetic request', id=str(uuid.uuid4())))
        for state in ('archived', 'removed', 'stale'):
            if state == 'archived':
                self.state(1, 12345)
            elif state == 'removed':
                self.remove()
            else:
                with sqlite3.connect(self.metadata) as db:
                    db.execute('INSERT INTO threads(id,archived) VALUES(?,0)', (OWNER,))
                self.app.refresh()
                self.metadata.rename(self.root / 'metadata-held.sqlite3')
            self.app.refresh()
            self.app.refresh()
            before = self.app.store.snapshot()
            with patch.object(self.app.store, 'set_archived') as archive, \
                    patch.object(self.app.store, 'mark_seen') as seen, \
                    patch.object(self.app.store, 'begin_reply') as reply, \
                    patch.object(self.app, 'run_action') as action, \
                    patch.object(self.app.action_events, 'retry') as retry:
                for route, fields in routes.items():
                    with self.subTest(state=state, route=route):
                        self.assertEqual(409, self.post(route, fields)[0])
                for mutation in (archive, seen, reply, action, retry):
                    mutation.assert_not_called()
            self.assertEqual(before, self.app.store.snapshot())
        self.assertEqual([], self.app.desktop.mock_calls)

    def test_archived_owner_allows_seen_acknowledgement_without_restoring(self):
        self.state(1, 12345)
        self.app.refresh()
        self.start_http()
        before = self.card()
        self.assertEqual(200, self.post('seen', {})[0])
        self.assertFalse(self.card()['unread'])
        self.assertEqual('archived', self.card()['owner_state'])
        self.assertTrue(self.card()['archived'])
        self.assertEqual(before['revision'], self.card()['revision'])

    def test_active_unknown_owner_keeps_normal_seen_and_archive_actions(self):
        self.record['thread_id'] = UNKNOWN
        self.file.write_text(json.dumps(self.record))
        self.app.refresh()
        self.start_http()
        self.assertEqual(200, self.post('seen', {})[0])
        self.assertFalse(self.card()['unread'])
        self.assertEqual(200, self.post('archive', {'archived': True})[0])
        self.assertTrue(self.card()['archived_manually'])
        self.assertEqual(200, self.post('archive', {'archived': False})[0])
        self.assertFalse(self.card()['archived'])

    def adapter(self):
        adapter = Desktop('unused', [OWNER])
        adapter.delivery_guard = self.app.require_owner
        return adapter

    def test_desktop_rejects_archived_owner_before_connect_or_automatic_open(self):
        adapter = self.adapter()
        self.state(1, 12345)
        with patch.object(adapter, 'connect') as connect, patch('worksignal.desktop.subprocess.run') as opened:
            with self.assertRaises(DeliveryError):
                adapter.send(OWNER, 'Synthetic request', str(uuid.uuid4()))
            connect.assert_not_called()
            opened.assert_not_called()

    def test_owner_archived_during_state_read_is_rejected_before_dispatch(self):
        adapter = self.adapter()
        def state(*_):
            self.state(1, 12345)
            return 'idle'
        with patch.object(adapter, 'connect', return_value=Context()), \
                patch.object(adapter, 'discover', return_value=('client', 'owner')), \
                patch.object(adapter, 'runtime_state', side_effect=state), \
                patch.object(adapter, 'request') as request:
            with self.assertRaises(DeliveryError) as error:
                adapter.send(OWNER, 'Synthetic request', str(uuid.uuid4()))
            self.assertFalse(error.exception.ambiguous)
            request.assert_not_called()

    def test_owner_archived_after_steer_rejection_is_not_started_again(self):
        adapter = self.adapter()
        def reject(*_):
            self.state(1, 12345)
            return {'resultType': 'error', 'error': f'Cannot steer conversation {OWNER} without an active turn id'}
        with patch.object(adapter, 'connect', return_value=Context()), \
                patch.object(adapter, 'discover', return_value=('client', 'owner')), \
                patch.object(adapter, 'runtime_state', return_value='active'), \
                patch.object(adapter, 'request', side_effect=reject) as request:
            with self.assertRaises(DeliveryError):
                adapter.send(OWNER, 'Synthetic request', str(uuid.uuid4()))
            self.assertEqual(1, request.call_count)
            self.assertEqual('thread-follower-steer-turn', request.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
