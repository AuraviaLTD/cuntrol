import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cuntrol.server import App, handler_for


class CockpitServesInboxTests(unittest.TestCase):
    """The cockpit serves the inbox under /inbox/ with its own login and CSRF token."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'records').mkdir()
        (root / 'inbox-records').mkdir()
        record = {'id': 'phantasia:7:k1', 'kind': 'Execution', 'title': 'Refund?', 'project': 'NEBULITE Support',
                  'visibility': 'private', 'status': 'Waiting', 'needs_owner': True,
                  'inbox': {'type': 'phantasia', 'case': 7, 'token': 'secret-token', 'options': ['Yes', 'No'],
                            'question': 'Refund?', 'asked_at': '2026-01-01T10:00:00Z'}}
        (root / 'inbox-records' / 'phantasia_7_k1.json').write_text(json.dumps(record))
        self.fetched = []
        self.app = App({'demo': True, 'sources': [{'path': str(root / 'records'), 'visibility': 'team'}],
                        'inbox': {'state': str(root / 'inbox-state'), 'records': str(root / 'inbox-records'),
                                  'phantasia_decide_url': 'https://decide.example/hook',
                                  '_fetch': lambda url: (self.fetched.append(url), (200, 'Gespeichert ✓'))[1]}},
                       root / 'state')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        self.port = self.server.server_port
        self.origin = f'http://127.0.0.1:{self.port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.cookie = ''

    def tearDown(self):
        self.app.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def request(self, path, body=None, headers=None):
        h = {'Origin': self.origin, 'Cookie': self.cookie, 'Content-Type': 'application/json', 'X-Cuntrol-CSRF': self.app.csrf}
        h.update(headers or {})
        conn = HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('POST' if body is not None else 'GET', path, json.dumps(body) if body is not None else None, h)
        r = conn.getresponse()
        data = r.read()
        status, cookie, ctype = r.status, r.getheader('Set-Cookie'), r.getheader('Content-Type')
        conn.close()
        return status, (json.loads(data) if ctype and ctype.startswith('application/json') else data), cookie

    def test_page_is_public_data_needs_the_cockpit_login(self):
        status, page, _ = self.request('/inbox/')
        self.assertEqual(status, 200)
        self.assertIn(b'Posteingang', page)
        self.assertEqual(self.request('/inbox/sw.js')[0], 200)
        self.assertEqual(self.request('/inbox')[0], 303)
        self.assertEqual(self.request('/inbox/api/state')[0], 401)
        self.assertEqual(self.request('/inbox/api/count')[0], 401)
        status, _, cookie = self.request('/inbox/api/session', {'token': self.app.token})
        self.assertEqual(status, 200)
        self.cookie = cookie.split(';')[0]
        status, state, _ = self.request('/inbox/api/state')
        self.assertEqual((status, state['csrf']), (200, self.app.csrf))
        self.assertNotIn('secret-token', json.dumps([{k: v for k, v in c.items() if k != 'page_url'} for c in state['cards']]))
        self.assertEqual(self.request('/inbox/api/count')[1], {'open': 1, 'support': 1, 'claude': 0, 'todo': 0, 'alarm': 0})

    def test_answers_need_origin_and_the_cockpit_csrf_token(self):
        self.cookie = self.request('/api/session', {'token': self.app.token})[2].split(';')[0]
        body = {'id': 'phantasia:7:k1', 'option': 1}
        self.assertEqual(self.request('/inbox/api/answer', body, {'X-Cuntrol-CSRF': ''})[0], 403)
        self.assertEqual(self.request('/inbox/api/answer', body, {'Origin': 'https://evil.invalid'})[0], 403)
        self.assertEqual(self.fetched, [])
        status, result, _ = self.request('/inbox/api/answer', body)
        self.assertEqual((status, result['result']), (200, 'saved'))
        self.assertEqual(parse_qs(urlsplit(self.fetched[0]).query), {'c': ['7'], 't': ['secret-token'], 'a': ['1']})
        self.assertEqual(self.request('/inbox/api/answer', body)[0], 409)  # never twice
        self.assertEqual(self.request('/inbox/api/nope', body)[0], 404)

    def test_without_inbox_config_nothing_is_served(self):
        self.app.inbox = None
        self.assertNotEqual(self.request('/inbox/')[0], 200)
        self.cookie = self.request('/api/session', {'token': self.app.token})[2].split(';')[0]
        self.assertEqual(self.request('/inbox/')[0], 404)
        self.assertEqual(self.request('/inbox/api/count')[0], 404)  # the cockpit hides its inbox link


if __name__ == '__main__':
    unittest.main()
