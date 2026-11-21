import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from cuntrol.server import App, handler_for
from cuntrol.store import Store


def card(**updates):
    return dict(dict(id='task:archive', title='Synthetic task', project='Test',
                     status='BLOCKER', outcome='Needs a choice', next='Choose',
                     visibility='team', team_safe=True, thread_id='synthetic-owner'), **updates)


class ArchiveStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'state.sqlite3'
        self.store = Store(self.path)
        self.source = card()
        self.store.import_cards([self.source])
        self.revision = self.store.get(self.source['id'])[1]

    def tearDown(self):
        self.tmp.cleanup()

    def test_archive_restore_is_idempotent_and_does_not_resolve_or_mark_seen(self):
        before = self.store.snapshot()[0]
        self.assertIs(False, before['archived'])
        self.assertIsNone(before['archived_at'])
        with patch('cuntrol.store.time.time', return_value=1234):
            self.store.set_archived(self.source['id'], self.revision, True)
        archived = self.store.snapshot()[0]
        self.assertIs(True, archived['archived'])
        self.assertEqual(1234, archived['archived_at'])
        with patch('cuntrol.store.time.time', return_value=2345):
            self.store.set_archived(self.source['id'], self.revision, True)
        self.assertEqual(archived, self.store.snapshot()[0])
        self.assertEqual((self.source, self.revision), self.store.get(self.source['id']))
        for key in ('status', 'revision', 'unread', 'changes', 'replies'):
            self.assertEqual(before[key], archived[key])
        self.store.set_archived(self.source['id'], self.revision, False)
        self.store.set_archived(self.source['id'], self.revision, False)
        self.assertEqual(before, self.store.snapshot()[0])

    def test_archive_survives_reopen_and_changed_source(self):
        self.store.set_archived(self.source['id'], self.revision, True)
        archived_at = self.store.snapshot()[0]['archived_at']
        self.source['outcome'] = 'New evidence'
        self.store.import_cards([self.source])
        reopened = Store(self.path)
        current = reopened.snapshot()[0]
        self.assertTrue(current['archived'])
        self.assertEqual(archived_at, current['archived_at'])
        self.assertNotEqual(self.revision, current['revision'])
        self.assertEqual('New evidence', current['outcome'])
        with self.assertRaises(ValueError):
            reopened.set_archived(self.source['id'], self.revision, False)
        self.assertTrue(reopened.snapshot()[0]['archived'])
        reopened.set_archived(self.source['id'], current['revision'], False)
        self.assertFalse(reopened.snapshot()[0]['archived'])

    def test_stale_missing_or_malformed_archive_request_never_changes_state(self):
        before = self.store.snapshot()
        for archived in (True, False):
            with self.subTest(archived=archived), self.assertRaises(ValueError):
                self.store.set_archived(self.source['id'], 'stale', archived)
            with self.subTest(missing=True, archived=archived), self.assertRaises(ValueError):
                self.store.set_archived('missing', self.revision, archived)
        for archived in (None, 0, 1, 'true', 'false', [], {}):
            with self.subTest(archived=archived), self.assertRaises(ValueError):
                self.store.set_archived(self.source['id'], self.revision, archived)
        self.assertEqual(before, self.store.snapshot())

    def test_private_card_archive_is_viewer_scoped(self):
        self.source.update(visibility='private', team_safe=False)
        self.store.import_cards([self.source])
        revision = self.store.get(self.source['id'])[1]
        self.store.set_archived(self.source['id'], revision, True, viewer='alice')
        self.assertTrue(self.store.snapshot('alice')[0]['archived'])
        self.assertFalse(self.store.snapshot('bob')[0]['archived'])
        self.assertFalse(self.store.snapshot()[0]['archived'])
        self.store.set_archived(self.source['id'], revision, False, viewer='bob')
        self.assertTrue(self.store.snapshot('alice')[0]['archived'])
        self.store.set_archived(self.source['id'], revision, False, viewer='alice')
        self.assertFalse(self.store.snapshot('alice')[0]['archived'])

    def test_temporarily_missing_source_card_keeps_archive_preference(self):
        self.store.set_archived(self.source['id'], self.revision, True)
        self.store.import_cards([])
        self.assertEqual([], self.store.snapshot())
        self.store.import_cards([self.source])
        self.assertTrue(self.store.snapshot()[0]['archived'])


class ArchiveHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        source = self.root / 'records'
        source.mkdir()
        self.file = source / 'one.json'
        self.file.write_text(json.dumps(card()))
        self.app = App({'sources': [{'path': str(source), 'visibility': 'team'}]}, self.root / 'state')
        self.app.desktop = Mock()
        self.app.desktop.allowed = {'synthetic-owner'}
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.cookie = f'cuntrol={self.app.session}'
        current = self.app.store.snapshot()[0]
        self.body = dict(card=current['id'], revision=current['revision'], archived=True)

    def tearDown(self):
        self.app.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def request(self, body, headers=None):
        request_headers = dict(Origin=self.origin, Cookie=self.cookie)
        request_headers.update({'Content-Type': 'application/json', 'X-Cuntrol-CSRF': self.app.csrf})
        request_headers.update(headers or {})
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        connection.request('POST', '/api/archive', json.dumps(body), request_headers)
        response = connection.getresponse()
        status, data = response.status, json.loads(response.read())
        connection.close()
        return status, data

    def test_archive_and_restore_only_change_viewer_state_and_publish_version(self):
        source_bytes = self.file.read_bytes()
        before = self.app.store.snapshot()[0]
        version = self.app.version
        with patch.object(self.app, 'run_action') as run_action, patch.object(self.app, 'wake_deliveries') as wake:
            self.assertEqual((200, {'ok': True}), self.request(self.body))
            self.assertEqual(version + 1, self.app.version)
            archived = self.app.snapshot()['cards'][0]
            self.assertTrue(archived['archived'])
            self.assertIsInstance(archived['archived_at'], float)
            self.assertEqual(before['revision'], archived['revision'])
            self.assertEqual(before['status'], archived['status'])
            self.assertEqual(before['unread'], archived['unread'])
            self.assertEqual([], archived['replies'])
            self.assertEqual([], archived['action_results'])
            self.assertEqual(200, self.request({**self.body, 'archived': False})[0])
            self.assertEqual(version + 2, self.app.version)
            self.assertEqual(before, self.app.store.snapshot()[0])
            run_action.assert_not_called()
            wake.assert_not_called()
        self.assertEqual(source_bytes, self.file.read_bytes())
        self.assertEqual([], self.app.desktop.mock_calls)

    def test_auth_csrf_origin_host_and_body_size_guards(self):
        before = self.app.store.snapshot()
        version = self.app.version
        self.assertEqual(401, self.request(self.body, {'Cookie': ''})[0])
        for headers in ({'X-Cuntrol-CSRF': ''},
                        {'Origin': 'https://evil.invalid'}, {'Host': 'evil.invalid'}):
            with self.subTest(headers=headers):
                self.assertEqual(403, self.request(self.body, headers)[0])
        self.assertEqual(413, self.request({**self.body, 'padding': 'x' * 20000})[0])
        self.assertEqual(before, self.app.store.snapshot())
        self.assertEqual(version, self.app.version)
        self.assertEqual([], self.app.desktop.mock_calls)

    def test_boolean_card_and_revision_validation_does_not_mutate(self):
        before = self.app.store.snapshot()
        version = self.app.version
        invalid = [{k: v for k, v in self.body.items() if k != 'archived'}, [], None]
        invalid.extend({**self.body, 'archived': value} for value in (None, 0, 1, 'true', 'false', [], {}))
        invalid.extend({**self.body, **values} for values in (
            dict(card=None), dict(card=[]), dict(card='missing'), dict(revision=None),
            dict(revision=[]), dict(revision='stale'), dict(revision='', archived=False)))
        for body in invalid:
            with self.subTest(body=body):
                self.assertEqual(409, self.request(body)[0])
        self.assertEqual(before, self.app.store.snapshot())
        self.assertEqual(version, self.app.version)

    def test_source_failure_and_changed_revision_block_archive_and_restore(self):
        self.file.write_text('{malformed')
        self.assertEqual(409, self.request(self.body)[0])
        self.assertFalse(self.app.store.snapshot()[0]['archived'])
        changed = card(outcome='Updated source')
        self.file.write_text(json.dumps(changed))
        self.assertEqual(409, self.request(self.body)[0])
        self.assertFalse(self.app.store.snapshot()[0]['archived'])
        current = self.app.store.snapshot()[0]
        self.body['revision'] = current['revision']
        self.assertEqual(200, self.request(self.body)[0])
        self.file.write_text(json.dumps(card(outcome='Updated again')))
        self.assertEqual(409, self.request({**self.body, 'archived': False})[0])
        self.assertTrue(self.app.store.snapshot()[0]['archived'])
        self.assertEqual([], self.app.desktop.mock_calls)


if __name__ == '__main__':
    unittest.main()
