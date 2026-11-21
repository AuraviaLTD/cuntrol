import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cuntrol.proxy import LaneOrigin

SESSION = 'test-session-key'


class Upstream:
    """A stand-in opencode server that records what actually reached it."""

    def __init__(self):
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def do_GET(self):
                outer.seen.append(dict(path=self.path, headers=dict(self.headers)))
                body = json.dumps({'ok': True, 'path': self.path}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Content-Security-Policy', "default-src 'self'")
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeLane:
    def __init__(self, port):
        self.id = 'claude-sub'
        self.port = port

    def running(self):
        return True

    def health(self):
        return {}

    def authorization(self):
        return 'Basic lane-secret'


class ProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream = Upstream()
        cls.origin = LaneOrigin(FakeLane(cls.upstream.port), SESSION,
                                frame_origins=('https://box.example.ts.net',))
        cls.origin.start()

    @classmethod
    def tearDownClass(cls):
        cls.origin.close()
        cls.upstream.close()

    def fetch(self, path='/api/health', cookie=SESSION, headers=None):
        request = urllib.request.Request(self.origin.origin() + path)
        if cookie:
            request.add_header('Cookie', f'cuntrol={cookie}')
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def test_without_the_owner_session_nothing_reaches_the_lane(self):
        before = len(self.upstream.seen)
        status, _, _ = self.fetch(cookie=None)
        self.assertEqual(401, status)
        self.assertEqual(before, len(self.upstream.seen))

    def test_a_wrong_session_is_rejected(self):
        self.assertEqual(401, self.fetch(cookie='not-the-key')[0])

    def test_the_owner_session_reaches_the_lane(self):
        status, body, _ = self.fetch(headers={'Sec-Fetch-Site': 'same-origin'})
        self.assertEqual(200, status)
        self.assertTrue(json.loads(body)['ok'])

    def test_a_cross_site_request_is_refused_even_with_the_cookie(self):
        before = len(self.upstream.seen)
        status, _, _ = self.fetch(headers={'Sec-Fetch-Site': 'cross-site'})
        self.assertEqual(403, status)
        self.assertEqual(before, len(self.upstream.seen))

    def test_a_typed_navigation_is_allowed(self):
        self.assertEqual(200, self.fetch(headers={'Sec-Fetch-Site': 'none'})[0])

    def test_the_cockpit_cookie_is_never_forwarded_upstream(self):
        self.fetch(headers={'Sec-Fetch-Site': 'same-origin'})
        self.assertNotIn('Cookie', self.upstream.seen[-1]['headers'])

    def test_the_lane_credential_is_added_upstream(self):
        self.fetch(headers={'Sec-Fetch-Site': 'same-origin'})
        self.assertEqual('Basic lane-secret', self.upstream.seen[-1]['headers']['Authorization'])

    def test_only_the_cockpit_may_frame_the_lane(self):
        _, _, headers = self.fetch(headers={'Sec-Fetch-Site': 'same-origin'})
        self.assertEqual("frame-ancestors 'self' https://box.example.ts.net",
                         headers['Content-Security-Policy'])

    def test_the_embedded_view_offers_no_second_installable_app(self):
        before = len(self.upstream.seen)
        status, _, _ = self.fetch('/site.webmanifest', headers={'Sec-Fetch-Site': 'same-origin'})
        self.assertEqual(404, status)
        self.assertEqual(before, len(self.upstream.seen))


if __name__ == '__main__':
    unittest.main()
