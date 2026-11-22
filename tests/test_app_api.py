import json
import tempfile
import time
import unittest
import urllib.error
import uuid
from pathlib import Path
from unittest.mock import Mock

from cuntrol import webpush
from cuntrol.app_api import AppApi
from cuntrol.server import App


def op(kind, card, expected, **extra):
    return dict(op_id=str(uuid.uuid4()), kind=kind, card=card, expected=expected, **extra)


class AppApiTests(unittest.TestCase):
    """The app's op ledger: each op id acts at most once, and only on the card the owner saw."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'records').mkdir()
        (self.root / 'inbox-records').mkdir()
        self.card = dict(id='task:app', title='Synthetic decision', project='Test', status='BLOCKER', outcome='Waiting',
                         next='Choose', thread_id='owner', visibility='team', team_safe=True, needs_owner=True)
        self.write_card(self.card)
        self.write_phantasia('tokA')
        self.write_claude()
        self.fetched = []
        self.fetch_result = (200, 'Gespeichert ✓')
        self.app = App({'sources': [{'path': str(self.root / 'records'), 'visibility': 'team'}],
                        'inbox': {'state': str(self.root / 'inbox-state'), 'records': str(self.root / 'inbox-records'),
                                  'phantasia_decide_url': 'https://decide.example/hook', 'open_command': ['true'],
                                  '_fetch': self.fetch}},
                       self.root / 'state')
        self.app.desktop = Mock()
        self.app.desktop.allowed = {'owner'}
        self.app.desktop.send.return_value = '{"reply":{"result":{"turnId":"t1"}}}'
        self.api = AppApi(self.app, start=False)
        _, self.revision = self.app.store.get('task:app')

    def tearDown(self):
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def fetch(self, url):
        self.fetched.append(url)
        if isinstance(self.fetch_result, Exception):
            raise self.fetch_result
        return self.fetch_result

    def write_card(self, card):
        (self.root / 'records' / 'card.json').write_text(json.dumps(card))

    def write_phantasia(self, token, needs_owner=True):
        record = {'id': 'phantasia:7:q1', 'kind': 'Execution', 'title': 'Refund?', 'project': 'NEBULITE Support',
                  'visibility': 'private', 'status': 'Waiting', 'needs_owner': needs_owner,
                  'inbox': {'type': 'phantasia', 'case': 7, 'token': token, 'options': ['Yes', 'No'],
                            'question': 'Refund?', 'asked_at': '2026-01-01T10:00:00Z'}}
        (self.root / 'inbox-records' / 'phantasia.json').write_text(json.dumps(record))
        return record

    def write_claude(self, asked='2026-01-01T11:00:00Z', needs_owner=True):
        record = {'id': 'claude:local_00000000-0000-0000-0000-000000000001:toolu_1', 'kind': 'Execution',
                  'title': 'Deploy?', 'project': 'demo', 'visibility': 'private', 'status': 'Waiting', 'needs_owner': needs_owner,
                  'inbox': {'type': 'claude', 'chat': 'local_00000000-0000-0000-0000-000000000001', 'chat_title': 'Demo chat',
                            'asked_at': asked}}
        (self.root / 'inbox-records' / 'claude.json').write_text(json.dumps(record))
        return record

    def key(self, card_id):
        return self.app.inbox.instance_key(self.app.inbox.raw_cards()[card_id])

    def replies(self):
        with self.app.store.db() as db:
            return [dict(r) for r in db.execute("SELECT id,state FROM replies WHERE card='task:app'")]

    # ---------------------------------------------------------------- cockpit

    def test_reply_is_delivered_once_under_the_op_id(self):
        body = op('reply', 'task:app', self.revision, text='Bitte so', known_replies=[])
        first = self.api.submit(body)
        again = self.api.submit(body)
        self.assertEqual(first['state'], 'done')
        self.assertEqual(first['result'], 'delivered')
        self.assertEqual(again, first)
        self.assertEqual(self.app.desktop.send.call_count, 1)
        self.assertEqual(self.replies(), [{'id': body['op_id'], 'state': 'delivered'}])
        self.assertEqual(self.api.status(body['op_id'])['state'], 'done')

    def test_same_op_id_with_other_content_is_refused(self):
        body = op('reply', 'task:app', self.revision, text='Ja', known_replies=[])
        self.api.submit(body)
        other = self.api.submit(dict(body, text='Nein'))
        self.assertEqual(other['state'], 'failed')
        self.assertEqual(other['result'], 'mismatch')
        self.assertEqual(self.app.desktop.send.call_count, 1)

    def test_changed_card_is_a_conflict_and_nothing_is_sent(self):
        body = op('reply', 'task:app', self.revision, text='Ja', known_replies=[])
        self.write_card(dict(self.card, next='Something else now'))
        result = self.api.submit(body)
        self.assertEqual((result['state'], result['result']), ('conflict', 'changed'))
        self.assertEqual(self.app.desktop.send.call_count, 0)
        self.assertEqual(self.replies(), [])

    def test_reply_given_elsewhere_is_a_conflict(self):
        self.app.store.begin_reply(str(uuid.uuid4()), 'task:app', self.revision, 'from the desktop')
        result = self.api.submit(op('reply', 'task:app', self.revision, text='Ja', known_replies=[]))
        self.assertEqual((result['state'], result['result']), ('conflict', 'answered'))
        self.assertEqual(self.app.desktop.send.call_count, 0)

    def test_replies_the_owner_had_seen_do_not_block(self):
        earlier = str(uuid.uuid4())
        self.app.store.begin_reply(earlier, 'task:app', self.revision, 'earlier')
        self.app.store.finish_reply(earlier, 'delivered', '{}')
        result = self.api.submit(op('reply', 'task:app', self.revision, text='Noch etwas', known_replies=[earlier]))
        self.assertEqual(result['state'], 'done')

    def test_older_replies_outside_the_snapshot_window_do_not_conflict(self):
        ids = []
        for i in range(6):
            rid = str(uuid.uuid4())
            with self.app.store.db() as db:  # six delivered replies, oldest first
                db.execute('INSERT INTO replies VALUES(?,?,?,?,?,?,?)', (rid, 'task:app', 'old', f'r{i}', 'delivered', '{}', 100 + i))
            ids.append(rid)
        visible = [r['id'] for r in next(c for c in self.app.store.snapshot() if c['id'] == 'task:app')['replies']]
        self.assertEqual(len(visible), 5)
        self.assertNotIn(ids[0], visible)
        result = self.api.submit(op('reply', 'task:app', self.revision, text='Weiter so', known_replies=visible))
        self.assertEqual(result['state'], 'done', result)
        late = str(uuid.uuid4())
        with self.app.store.db() as db:
            db.execute('INSERT INTO replies VALUES(?,?,?,?,?,?,?)', (late, 'task:app', self.revision, 'desk', 'delivered', '{}', time.time() + 5))
        again = self.api.submit(op('reply', 'task:app', self.revision, text='Noch was', known_replies=visible))
        self.assertEqual((again['state'], again['result']), ('conflict', 'answered'))

    def test_paperclip_form_decisions_are_left_to_the_cockpit(self):
        card, revision = self.app.store.get('task:app')
        for field, value in (('paperclip_confirmation', {'prompt': 'Freigeben?', 'accept': 'Ja', 'reject': 'Nein'}),
                             ('paperclip_questions', [{'prompt': 'Welche?', 'options': [{'label': 'A'}]}])):
            with self.assertRaises(ValueError):
                self.api.execute_reply(str(uuid.uuid4()), 'task:app', dict(card, **{field: value}), revision, [], {'text': 'Ja'})
        self.assertEqual(self.app.desktop.send.call_count, 0)
        self.assertEqual(self.replies(), [])

    def test_unclear_codex_delivery_is_unknown_and_never_repeated(self):
        from cuntrol.desktop import DeliveryError
        self.app.desktop.send.side_effect = DeliveryError('Antwort nicht bestätigt', ambiguous=True)
        body = op('reply', 'task:app', self.revision, text='Ja', known_replies=[])
        self.assertEqual(self.api.submit(body)['state'], 'unknown')
        self.assertEqual(self.api.submit(body)['state'], 'unknown')
        self.assertEqual(self.app.desktop.send.call_count, 1)

    def test_archive_and_seen_check_the_revision(self):
        self.assertEqual(self.api.submit(op('seen', 'task:app', self.revision, flag=True))['state'], 'done')
        self.assertEqual(self.api.submit(op('archive', 'task:app', self.revision, flag=True))['state'], 'done')
        self.assertTrue(any(c['id'] == 'task:app' and c['archived'] for c in self.app.store.snapshot()))
        self.assertEqual(self.api.submit(op('archive', 'task:app', 'stale', flag=False))['state'], 'conflict')

    def test_restart_turns_an_interrupted_op_into_unknown(self):
        body = op('reply', 'task:app', self.revision, text='Ja', known_replies=[])
        with self.api.db() as db:
            db.execute("INSERT INTO ops VALUES(?,?,?,?,?,?,?,?,?)",
                       (body['op_id'], 'reply', 'task:app', 'x', 'sending', '', '', time.time(), None))
        restarted = AppApi(self.app, start=False)
        self.assertEqual(restarted.status(body['op_id'])['state'], 'unknown')
        self.assertEqual(restarted.status(str(uuid.uuid4()))['state'], 'unseen')

    def test_invalid_requests_are_refused_before_the_ledger(self):
        for bad in ({'op_id': 'x', 'kind': 'reply', 'card': 'task:app', 'expected': 'r'},
                    op('delete', 'task:app', self.revision), op('reply', '', self.revision)):
            with self.assertRaises(ValueError):
                self.api.submit(bad)

    # ---------------------------------------------------------------- inbox

    def test_phantasia_answer_goes_to_the_instance_the_owner_saw(self):
        seen = self.key('phantasia:7:q1')
        body = op('inbox_answer', 'phantasia:7:q1', seen, option=1)
        result = self.api.submit(body)
        self.assertEqual((result['state'], result['result']), ('done', 'saved'))
        self.assertEqual(len(self.fetched), 1)
        self.assertIn('a=1', self.fetched[0])
        self.api.submit(body)
        self.assertEqual(len(self.fetched), 1)

    def test_follow_up_with_the_same_id_is_a_conflict(self):
        seen = self.key('phantasia:7:q1')
        self.write_phantasia('tokB')  # Phantasia asked again: same id, new token
        result = self.api.submit(op('inbox_answer', 'phantasia:7:q1', seen, option=0))
        self.assertEqual((result['state'], result['result']), ('conflict', 'changed'))
        self.assertEqual(self.fetched, [])
        fresh = self.api.submit(op('inbox_answer', 'phantasia:7:q1', self.key('phantasia:7:q1'), option=0))
        self.assertEqual(fresh['state'], 'done')
        self.assertIn('t=tokB', self.fetched[0])

    def test_answer_given_elsewhere_is_a_conflict(self):
        seen = self.key('phantasia:7:q1')
        self.app.inbox.answer('phantasia:7:q1', 0, None)
        result = self.api.submit(op('inbox_answer', 'phantasia:7:q1', seen, text='Anders'))
        self.assertEqual((result['state'], result['result']), ('conflict', 'answered'))
        self.assertEqual(len(self.fetched), 1)

    def test_unclear_phantasia_result_is_never_sent_again(self):
        self.fetch_result = urllib.error.URLError('timeout')
        body = op('inbox_answer', 'phantasia:7:q1', self.key('phantasia:7:q1'), option=0)
        self.assertEqual(self.api.submit(body)['state'], 'unknown')
        self.assertEqual(self.api.submit(body)['state'], 'unknown')
        other = self.api.submit(op('inbox_answer', 'phantasia:7:q1', self.key('phantasia:7:q1'), option=1))
        self.assertEqual(other['state'], 'conflict')
        self.assertEqual(len(self.fetched), 1)

    def test_claude_question_open_and_hide(self):
        cid = 'claude:local_00000000-0000-0000-0000-000000000001:toolu_1'
        key = self.key(cid)
        self.assertEqual(self.api.submit(op('inbox_open', cid, key))['result'], 'opened')
        self.assertEqual(self.api.submit(op('inbox_dismiss', cid, key, flag=False))['result'], 'hidden')
        self.write_claude(asked='2026-01-02T09:00:00Z')  # asked again in the chat
        self.assertEqual(self.api.submit(op('inbox_dismiss', cid, key, flag=False))['state'], 'conflict')
        self.write_claude(needs_owner=False)
        self.assertEqual(self.api.submit(op('inbox_open', cid, self.key(cid)))['state'], 'conflict')

    def test_sync_carries_instance_keys_but_never_the_token(self):
        body = self.api.sync_payload()
        text = json.dumps(body)
        self.assertNotIn('tokA', text.replace('t=tokA', ''))  # only the decision link, as in the web inbox
        cards = {c['id']: c for c in body['inbox']['cards']}
        self.assertEqual(cards['phantasia:7:q1']['instance_key'], self.key('phantasia:7:q1'))
        self.assertTrue(body['outbox'])
        self.assertEqual(body['csrf'], self.app.csrf)
        self.assertEqual(self.api.sync_payload()['etag'], body['etag'])

    # ---------------------------------------------------------------- push

    def test_push_only_to_allowed_distributors_and_quiet_start(self):
        if not webpush.AVAILABLE:
            self.skipTest('cryptography not installed')
        sent = []
        self.api.push.sender = lambda sub, payload: (sent.append(payload), 'sent')[1]
        keys = {'p256dh': 'BA' + 'A' * 85, 'auth': 'A' * 22}
        with self.assertRaises(ValueError):
            self.api.push.register('https://evil.example/up', keys)
        self.assertTrue(self.api.push.register('https://ntfy.sh/upAbC?up=1', keys)['ok'])
        self.assertIsNone(self.api.push.tick())
        (self.root / 'records' / 'new.json').write_text(json.dumps(dict(self.card, id='task:new', title='Neue Frage')))
        self.app.refresh()
        payload = self.api.push.tick()
        self.assertEqual([n['target'] for n in payload['new']], ['cockpit:task:new'])
        self.assertIsNone(self.api.push.tick())
        self.write_phantasia('tokA', needs_owner=False)  # answered elsewhere: one silent sync
        self.assertEqual(self.api.push.tick()['new'], [])
        self.assertIsNone(self.api.push.tick())
        self.assertEqual(len(sent), 2)


if __name__ == '__main__':
    unittest.main()


class AppApiHttpTests(unittest.TestCase):
    """The cockpit routes /app/api/ after its own Host, Origin, login and CSRF checks."""

    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        from cuntrol.server import handler_for
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'records').mkdir()
        (root / 'records' / 'card.json').write_text(json.dumps(dict(
            id='task:http', title='HTTP decision', project='Test', status='BLOCKER', outcome='o', next='n',
            thread_id='owner', visibility='team', team_safe=True, needs_owner=True)))
        self.app = App({'demo': True, 'sources': [{'path': str(root / 'records'), 'visibility': 'team'}]}, root / 'state')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.app.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None, cookie=True):
        from http.client import HTTPConnection
        h = {'Origin': f'http://127.0.0.1:{self.port}', 'Content-Type': 'application/json'}
        if cookie:
            h['Cookie'] = f'cuntrol={self.app.session}'
        h.update(headers or {})
        conn = HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request(method, path, json.dumps(body) if body is not None else None, h)
        r = conn.getresponse()
        data, result = r.read(), (r.status, dict(r.getheaders()))
        conn.close()
        return result[0], result[1], data

    def test_sync_needs_login_and_answers_not_modified(self):
        import gzip
        self.assertEqual(self.request('GET', '/app/api/sync', cookie=False)[0], 401)
        status, headers, data = self.request('GET', '/app/api/sync', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Encoding'], 'gzip')
        body = json.loads(gzip.decompress(data))
        self.assertEqual(body['csrf'], self.app.csrf)
        self.assertEqual([c['id'] for c in body['cockpit']['cards']], ['task:http'])
        self.assertEqual(self.request('GET', '/app/api/sync', headers={'If-None-Match': headers['ETag']})[0], 304)

    def test_op_needs_csrf_and_runs_once(self):
        _, revision = self.app.store.get('task:http')
        body = op('reply', 'task:http', revision, text='Ja', known_replies=[])
        self.assertEqual(self.request('POST', '/app/api/op', body)[0], 403)
        self.assertEqual(self.request('POST', '/app/api/op', body, headers={'Origin': 'https://evil.example',
                                                                            'X-Cuntrol-CSRF': self.app.csrf})[0], 403)
        status, _, data = self.request('POST', '/app/api/op', body, headers={'X-Cuntrol-CSRF': self.app.csrf})
        self.assertEqual((status, json.loads(data)['state']), (200, 'done'))
        status, _, data = self.request('GET', '/app/api/op?id=' + body['op_id'])
        self.assertEqual(json.loads(data)['state'], 'done')
        status, _, data = self.request('POST', '/app/api/op', {'op_id': 'nope'}, headers={'X-Cuntrol-CSRF': self.app.csrf})
        self.assertEqual((status, json.loads(data)['state']), (200, 'failed'))
        self.assertEqual(self.request('GET', '/app/api/unknown')[0], 404)
