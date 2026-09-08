import json
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from worksignal.server import App, FRONTEND_ASSETS, handler_for


class LiveUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / 'records'
        self.source.mkdir()
        self.card = dict(id='task:fixture', title='Fixture', project='Demo', status='BLOCKER',
                         outcome='Before', next='Choose', visibility='team', team_safe=True, thread_id='fixture')
        self.record = self.source / 'record.json'
        self.record.write_text(json.dumps(self.card))
        self.config = dict(demo=True, sources=[dict(path=str(self.source), visibility='team')])
        self.app = App(self.config, self.root / 'state')

    def tearDown(self):
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def test_restart_changes_instance_even_when_integer_version_repeats(self):
        before = self.app.snapshot()
        self.app.close()
        self.app.instance_lock.close()
        self.app = App(self.config, self.root / 'state')
        self.app.changed()
        after = self.app.snapshot()
        self.assertEqual(before['version'], after['version'])
        self.assertNotEqual(before['instance_id'], after['instance_id'])
        self.assertEqual(before['frontend_version'], after['frontend_version'])

    def test_external_sqlite_archive_and_receipt_commits_publish_once(self):
        current = self.app.store.snapshot()[0]
        before = self.app.version
        with sqlite3.connect(self.app.store.path) as external:
            external.execute('INSERT INTO archived VALUES(?,?,?)', ('owner', current['id'], time.time()))
            external.execute('INSERT INTO replies VALUES(?,?,?,?,?,?,?)',
                             ('external-receipt', current['id'], current['revision'], 'Synthetic reply',
                              'delivered', 'Synthetic receipt', time.time()))
        self.assertEqual(before, self.app.version, 'External writes do not have an App callback')
        self.app.poll_store()
        self.assertEqual(before + 1, self.app.version)
        after = self.app.snapshot()['cards'][0]
        self.assertTrue(after['archived'])
        self.assertEqual('delivered', after['replies'][0]['state'])
        self.app.poll_store()
        self.assertEqual(before + 1, self.app.version, 'Unchanged observer must remain quiet')

    def test_external_wal_commit_is_detected_and_rollback_is_not(self):
        self.app.store.consume_changes()
        before = self.app.version
        with sqlite3.connect(self.app.store.path) as external:
            external.execute('PRAGMA journal_mode=WAL')
            external.execute('INSERT INTO archived VALUES(?,?,?)', ('owner', self.card['id'], time.time()))
        self.app.poll_store()
        self.assertEqual(before + 1, self.app.version)
        before = self.app.version
        with sqlite3.connect(self.app.store.path) as external:
            external.execute('DELETE FROM archived')
            external.rollback()
        self.app.poll_store()
        self.assertEqual(before, self.app.version)

    def test_known_changes_do_not_publish_twice_and_reads_are_quiet(self):
        card = self.app.store.snapshot()[0]
        before = self.app.version
        self.app.store.mark_seen(card['id'], card['revision'])
        self.app.changed()
        self.app.poll_store()
        self.app.refresh()
        self.app.snapshot()
        self.app.poll_store()
        self.assertEqual(before + 1, self.app.version)

    def test_snapshot_cannot_label_old_content_with_a_new_revision(self):
        before = self.app.version
        original = self.app.store.snapshot

        def concurrent_commit():
            old_cards = original()
            self.app.store.set_archived(old_cards[0]['id'], old_cards[0]['revision'], True)
            self.app.changed()
            return old_cards

        with patch.object(self.app.store, 'snapshot', side_effect=concurrent_commit):
            response = self.app.snapshot()
        self.assertFalse(response['cards'][0]['archived'])
        self.assertEqual(before, response['version'])
        self.assertEqual(before + 1, self.app.revision()['version'])
        self.assertTrue(self.app.snapshot()['cards'][0]['archived'])

    def test_all_waiters_wake_and_heartbeat_wait_is_bounded(self):
        previous = self.app.revision()
        ready = threading.Barrier(3)

        def wait():
            ready.wait(timeout=2)
            return self.app.wait_for_revision(previous, timeout=5)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(wait), pool.submit(wait)
            ready.wait(timeout=2)
            self.app.changed()
            self.assertEqual(self.app.revision(), first.result(timeout=1))
            self.assertEqual(self.app.revision(), second.result(timeout=1))
        current = self.app.revision()
        started = time.monotonic()
        self.assertEqual(current, self.app.wait_for_revision(current, timeout=.03))
        self.assertLess(time.monotonic() - started, .5)

    def test_sse_sends_epoch_and_wakes_without_polling_delay(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        connection = HTTPConnection('127.0.0.1', server.server_port, timeout=2)
        try:
            connection.request('GET', '/api/events', headers={'Cookie': f'worksignal={self.app.session}',
                               'Last-Event-ID': 'previous-process:1'})
            response = connection.getresponse()
            self.assertEqual(200, response.status)
            self.assertEqual('text/event-stream', response.getheader('Content-Type'))

            def event():
                event_id = response.readline().decode().strip().removeprefix('id: ')
                data = json.loads(response.readline().decode().removeprefix('data: '))
                self.assertEqual(b'\n', response.readline())
                return event_id, data

            first_id, first = event()
            self.assertEqual(self.app.revision(), first)
            self.assertEqual(f'{first["instance_id"]}:{first["version"]}', first_id)
            with ThreadPoolExecutor(max_workers=1) as pool:
                next_event = pool.submit(event)
                self.app.changed()
                next_id, updated = next_event.result(timeout=1)
            self.assertEqual(first['version'] + 1, updated['version'])
            self.assertNotEqual(first_id, next_id)
        finally:
            self.app.close()
            connection.close()
            server.shutdown()
            server.server_close()

    def test_source_deletion_publishes_and_source_error_recovery_is_visible(self):
        before = self.app.version
        self.record.write_text('{broken')
        self.app.refresh()
        self.assertIsNotNone(self.app.snapshot()['source_error'])
        self.assertEqual(before + 1, self.app.version)
        self.record.unlink()
        self.app.refresh()
        self.assertEqual([], self.app.snapshot()['cards'])
        self.assertIsNone(self.app.snapshot()['source_error'])
        self.assertEqual(before + 2, self.app.version)

    def test_frontend_digest_only_changes_after_complete_assets_settle(self):
        web = self.root / 'web'
        web.mkdir()
        for name in FRONTEND_ASSETS:
            (web / name).write_text('initial ' + name)
        with patch('worksignal.server.WEB', web):
            self.app._asset_signature = self.app.asset_signature()
            self.app.frontend_version = self.app.asset_digest()
            before = self.app.snapshot()
            asset = web / 'app.js'
            asset.write_text('new JavaScript')
            with patch('worksignal.server.time.monotonic', return_value=10): self.app.poll_assets()
            with patch('worksignal.server.time.monotonic', return_value=12.9): self.app.poll_assets()
            self.assertEqual(before['frontend_version'], self.app.frontend_version)
            self.assertEqual(before['version'], self.app.version)
            asset.write_text('finished JavaScript')
            with patch('worksignal.server.time.monotonic', return_value=13): self.app.poll_assets()
            with patch('worksignal.server.time.monotonic', return_value=15.9): self.app.poll_assets()
            self.assertEqual(before['version'], self.app.version)
            with patch('worksignal.server.time.monotonic', return_value=16): self.app.poll_assets()
            self.assertNotEqual(before['frontend_version'], self.app.frontend_version)
            self.assertEqual(before['version'] + 1, self.app.version)
            self.app.poll_assets()
            self.assertEqual(before['version'] + 1, self.app.version)
            # A missing asset must never publish a partial deployment digest.
            (web / 'style.css').unlink()
            self.app.poll_assets()
            self.assertEqual(before['version'] + 1, self.app.version)


if __name__ == '__main__':
    unittest.main()
