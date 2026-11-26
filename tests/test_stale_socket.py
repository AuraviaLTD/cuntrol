"""An orphaned Desktop socket must read as "not connected", not as a glitch.

Codex Desktop 26.1117 (22 Nov 2026) no longer hosts the local IPC router. The
socket file of the previous version stays behind, every connect is refused,
and Cuntrol showed "Verbindung unterbrochen" plus runtime "unknown" for days.
These tests rebuild that exact state with a real socket file nobody listens on.
"""
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

from cuntrol.desktop import Desktop, DeliveryError, TransportUnavailable
from cuntrol.runtime import RuntimeObserver
from cuntrol.server import App

THREAD = str(uuid.UUID(int=301))


def orphan_socket(path):
    """Leave a socket file behind the way a quit Desktop process does."""
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.close()
    os.chmod(path, 0o600)


class StaleSocketTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ipc = Path(self.tmp.name) / 'ipc'
        self.ipc.mkdir(mode=0o700)
        self.path = self.ipc / 'ipc.sock'

    def tearDown(self):
        self.tmp.cleanup()

    def wait_for(self, observer, state, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if observer.snapshot(THREAD)['state'] == state:
                return observer.snapshot(THREAD)
            time.sleep(0.02)
        self.fail(f'runtime never became {state}: {observer.snapshot(THREAD)}')

    def test_refused_and_missing_socket_are_a_retryable_unavailable_transport(self):
        desktop = Desktop(str(self.path), [THREAD])
        with self.assertRaises(TransportUnavailable) as missing:
            desktop.connect()
        orphan_socket(self.path)
        with self.assertRaises(TransportUnavailable) as refused:
            desktop.connect()
        for error in (missing.exception, refused.exception):
            self.assertTrue(error.retryable)
            self.assertFalse(error.ambiguous)
            # Callers that only catch transport errors (Telegram worker) keep working.
            self.assertIsInstance(error, OSError)
            self.assertIn('nimmt keine lokale Verbindung an', str(error))
            self.assertNotIn(str(self.path), str(error))

    def test_send_stops_before_dispatch_and_says_why(self):
        orphan_socket(self.path)
        desktop = Desktop(str(self.path), [THREAD])
        guarded = []
        desktop.delivery_guard = guarded.append
        with self.assertRaises(DeliveryError) as raised:
            desktop.send(THREAD, 'Antwort', 'reply-id')
        self.assertIsInstance(raised.exception, TransportUnavailable)
        self.assertTrue(raised.exception.retryable)
        self.assertFalse(raised.exception.ambiguous)
        self.assertEqual([THREAD], guarded)

    def test_queued_reply_waits_with_the_real_reason_and_is_never_marked_unknown(self):
        orphan_socket(self.path)
        source = Path(self.tmp.name) / 'records'
        source.mkdir()
        card = dict(id='task:stale-socket', title='Synthetic stale socket', project='Test', status='BLOCKER',
                    outcome='Waiting', next='Continue', thread_id=THREAD, visibility='team', team_safe=True)
        (source / 'card.json').write_text(json.dumps(card))
        app = App(dict(sources=[dict(path=str(source), visibility='team')]), Path(self.tmp.name) / 'state')
        try:
            app.desktop = Desktop(str(self.path), [THREAD])
            card, revision = app.store.get(card['id'])
            app.store.begin_reply('reply', card['id'], revision, 'Bitte weitermachen')
            app.deliver_reply(card, revision, 'Bitte weitermachen', 'reply')
            reply = app.store.snapshot()[0]['replies'][0]
            self.assertEqual('queued', reply['state'])
            self.assertIn('nimmt keine lokale Verbindung an', reply['receipt'])
            self.assertNotIn('unterbrochen', reply['receipt'])
        finally:
            app.close()
            app.instance_lock.close()

    def test_runtime_reports_unavailable_and_recovers_when_a_router_listens_again(self):
        orphan_socket(self.path)
        desktop = Desktop(str(self.path), [THREAD])
        observer = RuntimeObserver(desktop, autostart=False)
        observer.set_cards([dict(id='card', thread_id=THREAD, visibility='team')])
        worker = threading.Thread(target=observer._run, daemon=True)
        worker.start()
        router = None
        try:
            view = self.wait_for(observer, 'unavailable')
            self.assertTrue(view['stale'])
            self.assertIsNone(view['observed_at'])
            self.assertIn('nimmt keine lokale Verbindung an', view['reason'])
            self.assertEqual('unavailable', observer.project([dict(id='card', thread_id=THREAD)])[0]['codex']['state'])

            # A router appears on the same path: the explicit state is dropped as
            # soon as Desktop accepts the client, before any owner is known.
            self.path.unlink()
            router = socket.socket(socket.AF_UNIX)
            router.bind(str(self.path))
            os.chmod(self.path, 0o600)
            router.listen(1)
            served = threading.Event()

            def serve():
                connection, _ = router.accept()
                with connection:
                    while True:
                        header = connection.recv(4)
                        if len(header) < 4:
                            return
                        body = json.loads(connection.recv(struct.unpack('<I', header)[0]))
                        if body.get('method') == 'initialize':
                            reply = dict(type='response', requestId=body['requestId'], resultType='success',
                                         result=dict(clientId='observer'))
                        else:
                            reply = dict(type='response', requestId=body['requestId'], resultType='error',
                                         error='no-client-found')
                            served.set()
                        data = json.dumps(reply).encode()
                        connection.sendall(struct.pack('<I', len(data)) + data)
            threading.Thread(target=serve, daemon=True).start()
            self.assertTrue(served.wait(8))
            self.assertEqual('unknown', self.wait_for(observer, 'unknown')['state'])
        finally:
            observer.close()
            worker.join(3)
            if router:
                router.close()


if __name__ == '__main__':
    unittest.main()
