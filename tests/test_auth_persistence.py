import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path

from cuntrol.server import App, handler_for


class AuthPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        source = self.root / 'records'
        source.mkdir()
        self.source = source / 'synthetic.json'
        self.source.write_text(json.dumps(dict(id='synthetic', title='Synthetic auth check', project='Test',
                                               status='Waiting', outcome='Synthetic checkpoint', next='Continue',
                                               visibility='team', team_safe=True)))
        self.config = dict(sources=[dict(path=str(source), visibility='team')], demo=True,
                           remote_origin='https://synthetic-auth.example.ts.net')
        self.app = self.server = self.server_thread = None
        self.start()

    def start(self):
        self.app = App(self.config, self.root / 'state')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server_thread.join(timeout=2)
            self.server = self.server_thread = None
        if self.app:
            self.app.close()
            self.app.instance_lock.close()
            self.app = None

    def tearDown(self):
        self.stop()
        self.tmp.cleanup()

    def request(self, path, body=None, *, cookie='', csrf=None, remote=False, headers=None, cookie_headers=False):
        port = self.server.server_port
        host = 'synthetic-auth.example.ts.net' if remote else f'127.0.0.1:{port}'
        origin = self.config['remote_origin'] if remote else f'http://{host}'
        request_headers = {'Host': host, 'Origin': origin, 'Cookie': cookie,
                           'X-Cuntrol-CSRF': self.app.csrf if csrf is None else csrf,
                           'Content-Type': 'application/json'}
        request_headers.update(headers or {})
        connection = HTTPConnection('127.0.0.1', port, timeout=3)
        connection.request('POST' if body is not None else 'GET', path,
                           json.dumps(body) if body is not None else None, request_headers)
        response = connection.getresponse()
        response_cookies = [value for name, value in response.getheaders() if name.lower() == 'set-cookie']
        result = response.status, json.loads(response.read()), response_cookies if cookie_headers else response.getheader('Set-Cookie')
        connection.close()
        return result

    def login(self, remote=False):
        code, _, cookie = self.request('/api/session', {'token': self.app.token}, remote=remote)
        self.assertEqual(200, code)
        self.assertTrue(bool(cookie), 'Successful login did not set a cookie')
        return cookie.split(';')[0]

    def credentials(self):
        return {name: (self.root / 'state' / name).read_bytes() for name in ('access-token', 'session-key')}

    def archive_body(self):
        card = self.app.store.snapshot()[0]
        return dict(card=card['id'], revision=card['revision'], archived=True)

    def assert_cookie_flags(self, header, remote=False, expected=None):
        self.assertTrue(bool(header), 'Authenticated snapshot did not renew the cookie')
        cookies = SimpleCookie()
        cookies.load(header)
        self.assertEqual({'cuntrol'}, set(cookies))
        cookie = cookies['cuntrol']
        # Each device has a session of its own (cuntrol/devices.py); renewal keeps it.
        found = self.app.devices.lookup(cookie.value)
        self.assertTrue(found and found[1] == 'owner', 'Snapshot did not renew an owner device session')
        if expected is not None:
            self.assertTrue(cookie.value == expected.split('=', 1)[1], 'Snapshot rotated the device session')
        self.assertTrue(cookie['httponly'])
        self.assertEqual('Strict', cookie['samesite'])
        self.assertEqual('2592000', cookie['max-age'])
        self.assertEqual('/', cookie['path'])
        self.assertEqual(remote, bool(cookie['secure']))

    def test_restart_preserves_cookie_and_credentials_but_requires_current_csrf(self):
        cookie = self.login()
        previous_credentials = self.credentials()
        previous_csrf = self.app.csrf
        body = self.archive_body()
        source_bytes = self.source.read_bytes()
        self.stop()
        self.start()
        self.assertTrue(previous_credentials == self.credentials(), 'A restart changed persistent credentials')
        self.assertTrue(previous_csrf != self.app.csrf, 'CSRF was not refreshed at startup')
        code, snapshot, renewed = self.request('/api/snapshot', cookie=cookie)
        self.assertEqual(200, code)
        self.assert_cookie_flags(renewed, expected=cookie)
        before = self.app.store.snapshot()
        code, rejected, renewal = self.request('/api/archive', body, cookie=cookie, csrf=previous_csrf)
        self.assertEqual(403, code)
        self.assertEqual('csrf_expired', rejected['code'])
        self.assertIsNone(renewal)
        self.assertEqual(before, self.app.store.snapshot())
        self.assertTrue(source_bytes == self.source.read_bytes(), 'Rejected mutation changed the source')
        code, accepted, _ = self.request('/api/archive', body, cookie=cookie, csrf=snapshot['csrf'])
        self.assertEqual(200, code)
        self.assertTrue(accepted['ok'])
        self.assertTrue(self.app.store.snapshot()[0]['archived'])
        self.assertTrue(previous_credentials == self.credentials(), 'CSRF recovery rotated persistent credentials')

    def test_authenticated_snapshots_renew_local_and_remote_cookie_lifetime(self):
        for remote in (False, True):
            with self.subTest(remote=remote):
                cookie = self.login(remote=remote)
                credentials = self.credentials()
                for _ in range(2):
                    code, _, renewed = self.request('/api/snapshot', cookie=cookie, remote=remote)
                    self.assertEqual(200, code)
                    self.assert_cookie_flags(renewed, remote=remote, expected=cookie)
                self.assertTrue(credentials == self.credentials(), 'Sliding renewal changed persistent credentials')

    def test_unauthenticated_requests_do_not_set_a_cookie_or_mutate_storage(self):
        before = self.app.store.snapshot()
        body = self.archive_body()
        for cookie in ('', 'cuntrol=not-a-valid-session'):
            with self.subTest(cookie_present=bool(cookie)):
                for route in ('/api/snapshot', '/api/machines', '/api/events'):
                    code, _, renewed = self.request(route, cookie=cookie)
                    self.assertEqual(401, code)
                    self.assertIsNone(renewed)
                for route in ('/api/archive', '/api/seen', '/api/reply', '/api/codex-request'):
                    code, response, renewed = self.request(route, body, cookie=cookie)
                    self.assertEqual(401, code)
                    self.assertEqual('session_required', response['code'])
                    self.assertIsNone(renewed)
        code, _, renewed = self.request('/api/session', {'token': 'invalid-token'})
        self.assertEqual(401, code)
        self.assertIsNone(renewed)
        self.assertEqual(before, self.app.store.snapshot())

    def test_origin_is_rejected_before_session_or_csrf_recovery(self):
        before = self.app.store.snapshot()
        for cookie in ('', self.login()):
            code, _, renewed = self.request('/api/archive', self.archive_body(), cookie=cookie, csrf='old-csrf',
                                            headers={'Origin': 'https://unrelated.invalid'})
            self.assertEqual(403, code)
            self.assertIsNone(renewed)
        self.assertEqual(before, self.app.store.snapshot())

    def test_another_device_login_does_not_invalidate_existing_device_cookies(self):
        first_device = self.login()
        credentials = self.credentials()
        second_device = self.login(remote=True)
        self.login(remote=True)
        for cookie, remote in ((first_device, False), (second_device, True)):
            code, snapshot, renewed = self.request('/api/snapshot', cookie=cookie, remote=remote)
            self.assertEqual(200, code)
            self.assert_cookie_flags(renewed, remote=remote, expected=cookie)
            card = snapshot['cards'][0]
            code, result, _ = self.request('/api/seen', dict(card=card['id'], revision=card['revision']),
                                            cookie=cookie, csrf=snapshot['csrf'], remote=remote)
            self.assertEqual(200, code)
            self.assertTrue(result['ok'])
        self.assertTrue(credentials == self.credentials(), 'Another device login changed persistent credentials')

    def test_valid_legacy_cookie_migrates_with_separate_set_cookie_headers(self):
        credentials = self.credentials()
        legacy_cookie = 'worksignal=' + self.app.session
        for remote in (False, True):
            with self.subTest(remote=remote):
                code, _, headers = self.request('/api/snapshot', cookie=legacy_cookie, remote=remote, cookie_headers=True)
                self.assertEqual(200, code)
                self.assertEqual(2, len(headers))
                parsed = {}
                for header in headers:
                    jar = SimpleCookie()
                    jar.load(header)
                    self.assertEqual(1, len(jar))
                    parsed.update(jar)
                self.assertEqual({'cuntrol', 'worksignal'}, set(parsed))
                self.assert_cookie_flags(next(header for header in headers if header.startswith('cuntrol=')), remote=remote)
                expired = parsed['worksignal']
                self.assertEqual('', expired.value)
                self.assertEqual('0', expired['max-age'])
                self.assertEqual('/', expired['path'])
                self.assertEqual(remote, bool(expired['secure']))
                migrated_cookie = 'cuntrol=' + parsed['cuntrol'].value
                self.assertEqual(200, self.request('/api/snapshot', cookie=migrated_cookie, remote=remote)[0])
        self.assertTrue(credentials == self.credentials(), 'Cookie-name migration changed persistent credentials')

    def test_invalid_legacy_cookie_is_not_migrated_or_authenticated(self):
        before = self.app.store.snapshot()
        for remote in (False, True):
            with self.subTest(remote=remote):
                code, _, headers = self.request('/api/snapshot', cookie='worksignal=invalid-session',
                                                remote=remote, cookie_headers=True)
                self.assertEqual(401, code)
                self.assertEqual([], headers)
                code, body, headers = self.request('/api/archive', self.archive_body(), cookie='worksignal=invalid-session',
                                                   remote=remote, cookie_headers=True)
                self.assertEqual(401, code)
                self.assertEqual('session_required', body['code'])
                self.assertEqual([], headers)
        self.assertEqual(before, self.app.store.snapshot())


if __name__ == '__main__':
    unittest.main()
