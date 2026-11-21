import json
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from cuntrol import discovery
from cuntrol.lanes import LaneRegistry
from cuntrol.opencode_runner import LanePool, OpencodeLane

PROFILE = '/private/profiles/claude-sub/data'
CLAUDE = {'id': 'claude-sub', 'platform': 'opencode', 'priority': 20, 'profile': PROFILE,
          'model': 'anthropic/claude-sonnet-4-6'}


class Server:
    """A stand-in opencode server, optionally password protected."""

    def __init__(self, locked=False, healthy=True, directory='/private/work'):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def do_GET(self):
                if outer.locked and not self.headers.get('Authorization'):
                    self.send_response(401)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                bodies = {
                    '/global/health': {'healthy': outer.healthy, 'version': '1.18.31'},
                    '/path': {'directory': outer.directory, 'worktree': outer.directory},
                    '/config/providers': {'providers': [{'id': 'anthropic'}, {'id': 'openai'}]},
                    '/session/status': {'ses_1': {'type': 'busy'}, 'ses_2': {'type': 'idle'}},
                }
                body = json.dumps(bodies.get(self.path, {})).encode()
                self.send_response(200 if self.path in bodies else 404)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.locked, self.healthy, self.directory = locked, healthy, directory
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class AddressTests(unittest.TestCase):
    def test_loopback_and_wildcard_binds_are_local(self):
        for address in (discovery.LOOPBACK_V4, discovery.ANY_V4, discovery.LOOPBACK_V6, discovery.ANY_V6):
            self.assertTrue(discovery._local(address))

    def test_an_external_address_is_not_local(self):
        self.assertFalse(discovery._local('0101A8C0'))

    def test_only_an_opencode_command_is_a_candidate(self):
        self.assertTrue(discovery.EXECUTABLE.search('/home/x/.opencode/bin/opencode'))
        self.assertTrue(discovery.EXECUTABLE.search('opencode'))
        self.assertFalse(discovery.EXECUTABLE.search('/usr/bin/opencode-proxy-tool'))


class InspectTests(unittest.TestCase):
    def test_a_healthy_server_reports_what_it_serves(self):
        server = Server()
        try:
            result = discovery.inspect(server.port)
            self.assertTrue(result['healthy'])
            self.assertEqual('/private/work', result['directory'])
            self.assertEqual(['anthropic', 'openai'], result['providers'])
            self.assertEqual(1, result['sessions'])
        finally:
            server.close()

    def test_a_protected_server_is_reported_as_locked_not_used(self):
        server = Server(locked=True)
        try:
            result = discovery.inspect(server.port)
            self.assertTrue(result['reachable'])
            self.assertTrue(result['locked'])
            self.assertFalse(result['healthy'])
        finally:
            server.close()

    def test_a_closed_port_is_simply_absent(self):
        server = Server()
        port = server.port
        server.close()
        result = discovery.inspect(port)
        self.assertFalse(result['reachable'])
        self.assertFalse(result['healthy'])

    def test_an_unhealthy_answer_is_not_usable(self):
        server = Server(healthy=False)
        try:
            self.assertFalse(discovery.inspect(server.port)['healthy'])
        finally:
            server.close()


class MatchTests(unittest.TestCase):
    def instance(self, **overrides):
        return {**dict(port=4096, pid=1, healthy=True, locked=False, profile=PROFILE), **overrides}

    def test_the_profile_decides_the_match(self):
        self.assertEqual(4096, discovery.match([self.instance()], PROFILE)['port'])
        self.assertIsNone(discovery.match([self.instance()], '/private/profiles/kimi/data'))

    def test_a_locked_or_unhealthy_instance_is_never_matched(self):
        self.assertIsNone(discovery.match([self.instance(locked=True)], PROFILE))
        self.assertIsNone(discovery.match([self.instance(healthy=False)], PROFILE))

    def test_a_different_working_directory_does_not_prevent_reuse(self):
        # A session names its own directory, so one server serves any target.
        instance = self.instance(directory='/somewhere/else')
        self.assertEqual(4096, discovery.match([instance], PROFILE)['port'])

    def test_without_a_profile_nothing_matches(self):
        self.assertIsNone(discovery.match([self.instance(profile='')], PROFILE))


class AttachTests(unittest.TestCase):
    def setUp(self):
        self.registry = LaneRegistry({'enabled': True, 'lanes': [CLAUDE]})
        self.spawned = []

    def pool(self, instances):
        def spawn(*args, **kwargs):
            self.spawned.append(args)
            raise AssertionError('a lane must not start a second server for a running profile')
        pool = LanePool(self.registry, executable_path='/bin/true', spawn=spawn)
        with patch.object(discovery, 'scan', return_value=instances), \
             patch('cuntrol.opencode_runner.scan', return_value=instances):
            pool.health()
        return pool

    def test_a_running_instance_is_adopted_instead_of_spawning(self):
        server = Server()
        try:
            instances = [dict(port=server.port, pid=42, healthy=True, locked=False,
                              profile=PROFILE, directory='/private/work',
                              providers=['anthropic'], sessions=0, version='1.18.31')]
            pool = self.pool(instances)
            lane = pool.get('claude-sub')
            self.assertTrue(lane.attached is not None)
            self.assertEqual(server.port, lane.port)
            self.assertIsNone(lane.process)
            self.assertEqual([], self.spawned)
        finally:
            server.close()

    def test_an_adopted_instance_is_never_shut_down(self):
        server = Server()
        try:
            instances = [dict(port=server.port, pid=42, healthy=True, locked=False,
                              profile=PROFILE, directory='/private/work',
                              providers=['anthropic'], sessions=0, version='1.18.31')]
            pool = self.pool(instances)
            pool.close()
            # The owner's server keeps answering after Cuntrol lets go of it.
            self.assertTrue(discovery.inspect(server.port)['healthy'])
        finally:
            server.close()

    def test_no_credential_is_added_to_a_server_cuntrol_did_not_start(self):
        lane = OpencodeLane(self.registry.get('claude-sub'), executable_path='/bin/true')
        self.assertIsNotNone(lane.authorization())
        lane.attach(dict(port=4096, pid=42))
        self.assertIsNone(lane.authorization())

    def test_a_locked_foreign_instance_is_not_adopted(self):
        instances = [dict(port=4096, pid=42, healthy=False, locked=True, profile=PROFILE)]
        lane = OpencodeLane(self.registry.get('claude-sub'), executable_path='/bin/true')
        self.assertIsNone(discovery.match(instances, PROFILE))
        self.assertIsNone(lane.attached)


class ScopeTests(unittest.TestCase):
    def test_the_working_directory_is_named_on_the_request(self):
        self.assertEqual('?directory=/private/work', OpencodeLane._scope('/private/work'))
        self.assertEqual('', OpencodeLane._scope(None))

    def test_a_directory_with_spaces_is_encoded(self):
        self.assertEqual('?directory=/private/my%20work', OpencodeLane._scope('/private/my work'))


if __name__ == '__main__':
    unittest.main()
