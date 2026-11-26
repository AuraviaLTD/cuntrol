"""Optional experimental adapter for an existing Codex Desktop owner.

Independent implementation of the locally observed IPC wire format. No app code
is bundled. Disabled without an explicit socket path and allowlisted task IDs.
Never spawn/resume a CLI agent, change permissions, or retry an ambiguous send.
"""
import json
import os
import socket
import stat
import struct
import subprocess
import threading
import time
import uuid
from pathlib import Path


# Match the local Desktop IPC frame limit. Long image-heavy conversations can
# exceed 32 MiB even when only their runtime status is needed.
MAX_FRAME_BYTES = 256 * 1024 * 1024
SNAPSHOT_TIMEOUT_SECONDS = 12


class DeliveryError(Exception):
    def __init__(self, message, ambiguous=False, retryable=False):
        super().__init__(message)
        self.ambiguous = ambiguous
        self.retryable = bool(retryable and not ambiguous)


class TransportUnavailable(DeliveryError, ConnectionRefusedError):
    """Nothing accepts connections on the configured Desktop socket.

    Raised before a single byte is written, so the input was certainly not
    sent and may be retried. Codex Desktop 26.1117 no longer hosts the local
    IPC router: its predecessor's socket file stays behind and every connect is
    refused, which used to read as a transient "Verbindung unterbrochen".
    Still an OSError, so callers that only catch transport errors keep working.
    """
    def __init__(self):
        super().__init__('Codex Desktop nimmt keine lokale Verbindung an: Die App läuft nicht, oder die '
                         'installierte Version bietet die Schnittstelle für Cuntrol nicht mehr an. '
                         'Die Antwort wurde nicht gesendet und bleibt gespeichert.', retryable=True)


class Desktop:
    def __init__(self, path, allowed, open_unloaded=False):
        self.path = path
        self.allowed = set(allowed)
        self.open_unloaded = open_unloaded
        self.delivery_guard = None
        self._send_locks = {thread: threading.Lock() for thread in self.allowed}
        self._answered_requests = set()
        self._open_requests = {}

    def open_thread(self, thread_id):
        # Load the existing Desktop task through its registered link handler.
        # No prompt, credentials, CLI agent, or permission settings are passed.
        if thread_id not in self.allowed or str(uuid.UUID(thread_id)) != thread_id:
            raise DeliveryError('Diese Aufgabe darf nicht automatisch geöffnet werden.')
        if self.delivery_guard:
            self.delivery_guard(thread_id)
        # The same unloaded history may take longer than one discovery window.
        # Do not keep activating its window on every queued retry. A replaced
        # Desktop socket invalidates the throttle after an actual restart.
        info = Path(self.path).stat()
        identity = (info.st_ino, info.st_mtime_ns)
        now = time.monotonic()
        previous = self._open_requests.get(thread_id)
        if previous and previous[0] == identity and now - previous[1] < 120:
            return
        self._open_requests[thread_id] = (identity, now)
        command = ['xdg-open', f'codex://threads/{thread_id}?hostId=local']
        if not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'):
            # The Telegram system worker has a read-only home and no graphical
            # session environment. Let the user's manager invoke the registered
            # handler in the desktop session, outside the worker's namespace.
            command = ['systemd-run', '--user', '--quiet', '--collect', '--wait',
                       '--property=Type=exec', '--', *command]
        subprocess.run(command, check=True,
                       timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def connect(self):
        for path, directory in [(Path(self.path), False), (Path(self.path).parent, True)]:
            try:
                info = path.lstat()
            except FileNotFoundError as exc:
                raise TransportUnavailable() from exc
            if info.st_uid != os.getuid() or info.st_mode & 0o022 or (directory and not stat.S_ISDIR(info.st_mode)) or (not directory and not stat.S_ISSOCK(info.st_mode)):
                raise DeliveryError('Die lokale Verbindung hat unsichere Dateirechte.')
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(18)
        try:
            s.connect(self.path)
        except (ConnectionRefusedError, FileNotFoundError) as exc:
            s.close()
            raise TransportUnavailable() from exc
        except OSError:
            s.close()
            raise
        return s

    @staticmethod
    def write(s, msg):
        data = json.dumps(msg).encode()
        s.sendall(struct.pack('<I', len(data)) + data)

    @staticmethod
    def read(s, deadline=None):
        def read(n):
            data = bytearray()
            while len(data) < n:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('Snapshot deadline exceeded')
                    s.settimeout(remaining)
                part = s.recv(min(n - len(data), 64 * 1024))
                if not part:
                    raise ConnectionError('Connection closed')
                data.extend(part)
            return data
        size = struct.unpack('<I', read(4))[0]
        if size > MAX_FRAME_BYTES:
            raise ConnectionError('Frame too large')
        result = json.loads(read(size))
        if not isinstance(result, dict):
            raise ValueError('Invalid IPC envelope')
        return result

    @staticmethod
    def request(s, method, params, client='initializing-client', version=0, target=None):
        rid = str(uuid.uuid4())
        msg = dict(type='request', requestId=rid, sourceClientId=client, version=version,
                   method=method, params=params, timeoutMs=15000)
        if target:
            msg['targetClientId'] = target
        previous_timeout = s.gettimeout()
        deadline = time.monotonic() + 18
        try:
            s.settimeout(18)
            Desktop.write(s, msg)
            while True:
                result = Desktop.read(s, deadline)
                if result.get('requestId') == rid:
                    return result
        finally:
            s.settimeout(previous_timeout)

    def owner_snapshot(self, s, thread_id, client, target):
        """Read the discovered owner's current state without submitting input.

        Renderer turn history can retain a pending turn with no ID after the
        runtime is idle. The runtime status in an owner snapshot is authoritative
        for choosing start versus steer; failure to read it stops before sending.
        """
        message = dict(type='broadcast', method='thread-stream-following-changed',
                       version=1, sourceClientId=client, targetClientIds=[target],
                       params=dict(conversationId=thread_id, hostId='local', following=True))
        previous_timeout = s.gettimeout()
        subscribed = False
        try:
            s.settimeout(SNAPSHOT_TIMEOUT_SECONDS)
            self.write(s, message)
            subscribed = True
            deadline = time.monotonic() + SNAPSHOT_TIMEOUT_SECONDS
            while True:
                event = self.read(s, deadline)
                if (event.get('type') != 'broadcast' or event.get('version') != 11
                        or event.get('method') != 'thread-stream-state-changed'
                        or event.get('sourceClientId') != target):
                    continue
                params = event.get('params')
                if not isinstance(params, dict) or params.get('conversationId') != thread_id or params.get('hostId') != 'local':
                    continue
                change = params.get('change')
                if not isinstance(change, dict) or change.get('type') != 'snapshot':
                    continue
                state = change.get('conversationState')
                if (not isinstance(state, dict) or state.get('id') != thread_id
                        or state.get('hostId') != 'local' or state.get('resumeState') != 'resumed'):
                    raise ValueError('Invalid owner snapshot')
                return state
        except (OSError, ValueError) as exc:
            raise DeliveryError('Der Zustand der Codex-Aufgabe ist gerade nicht abrufbar. Die Antwort wurde noch nicht gesendet und bleibt gespeichert.', retryable=True) from exc
        finally:
            try:
                if subscribed:
                    message['params']['following'] = False
                    s.settimeout(1)
                    self.write(s, message)
            except OSError:
                # Closing the connection also removes the temporary subscriber.
                pass
            finally:
                s.settimeout(previous_timeout)

    def runtime_state(self, s, thread_id, client, target):
        state = self.owner_snapshot(s, thread_id, client, target)
        status = state.get('threadRuntimeStatus')
        # systemError describes an inactive failed run, not a refusal of new
        # user input. The app accepts a fresh turn in this state. Dispatch only
        # once and still require a turn receipt; never replay the failed run.
        if not isinstance(status, dict) or status.get('type') not in ('idle', 'active', 'systemError'):
            raise DeliveryError('Der Zustand der Codex-Aufgabe ist gerade nicht abrufbar. Die Antwort wurde noch nicht gesendet und bleibt gespeichert.', retryable=True)
        return status['type']

    def discover(self, thread_id, s):
        if thread_id not in self.allowed:
            raise DeliveryError('Für diese Aufgabe ist noch keine Zustellung eingerichtet.')
        init = self.request(s, 'initialize', {'clientType': 'cuntrol'})
        client = init.get('result', {}).get('clientId')
        if not client:
            raise DeliveryError('Codex Desktop hat die Verbindung nicht angenommen.', retryable=True)
        owner = self.request(s, 'thread-owner-discovery', {'hostId': 'local', 'conversationId': thread_id}, client, 1)
        if owner.get('error') == 'no-client-found' and self.open_unloaded:
            self.open_thread(thread_id)
            for delay in (0.3, 0.7, 1, 2, 3):
                time.sleep(delay)
                owner = self.request(s, 'thread-owner-discovery', {'hostId': 'local', 'conversationId': thread_id}, client, 1)
                if owner.get('resultType') == 'success' or owner.get('error') != 'no-client-found':
                    break
        if owner.get('resultType') != 'success':
            raise DeliveryError('Die zuständige Aufgabe ist in Codex Desktop noch nicht erreichbar. Die Antwort bleibt gespeichert und wartet auf die Verbindung.', retryable=True)
        return client, owner['handledByClientId']

    def respond(self, thread_id, request_id, answer, request_revision):
        """Answer only the exact fresh pending native request; never retry a dispatch."""
        from .runtime import response_parameters
        if thread_id not in self.allowed or not isinstance(request_id, str) or not isinstance(request_revision, str):
            raise DeliveryError('Diese Rückfrage darf nicht beantwortet werden.')
        key = (thread_id, request_id, request_revision)
        dispatched = False
        with self._send_locks[thread_id]:
            try:
                if key in self._answered_requests:
                    raise DeliveryError('Diese Rückfrage wurde bereits beantwortet oder die Zustellung ist noch unklar.')
                if self.delivery_guard:
                    self.delivery_guard(thread_id)
                with self.connect() as s:
                    client, target = self.discover(thread_id, s)
                    state = self.owner_snapshot(s, thread_id, client, target)
                    pending = state.get('requests')
                    request = next((r for r in pending if isinstance(r, dict) and str(r.get('id')) == request_id), None) if isinstance(pending, list) else None
                    request_params = request.get('params') if request else None
                    identifiers = [request_params[k] for k in ('threadId', 'conversationId') if k in request_params] if isinstance(request_params, dict) else []
                    if request is None or not identifiers or any(value != thread_id for value in identifiers):
                        raise DeliveryError('Diese Rückfrage ist nicht mehr offen. Der aktuelle Stand wird neu geladen.')
                    method, params = response_parameters(request, answer, request_revision)
                    if self.delivery_guard:
                        self.delivery_guard(thread_id)
                    params['conversationId'] = thread_id
                    self._answered_requests.add(key)
                    dispatched = True
                    response = self.request(s, method, params, client, 1, target)
                    receipt = response.get('result')
                    if response.get('resultType') != 'success' or not isinstance(receipt, dict) or receipt.get('ok') is not True:
                        raise DeliveryError('Codex hat den Empfang dieser Antwort nicht bestätigt. Es wird nicht erneut gesendet.', ambiguous=True)
                    return json.dumps(dict(method=method, request_id=request_id, request_revision=request_revision, reply=receipt), ensure_ascii=False)
            except DeliveryError:
                raise
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
                raise DeliveryError('Die Verbindung zu Codex ist unterbrochen. Die Antwort bleibt gespeichert.',
                                    ambiguous=dispatched, retryable=not dispatched) from exc

    def send(self, thread_id, text, message_id, prefer_steer=False):
        if thread_id not in self.allowed:
            raise DeliveryError('Für diese Aufgabe ist noch keine Zustellung eingerichtet.')
        # Manual replies and action results share one ordered channel per owner.
        with self._send_locks[thread_id]:
            if self.delivery_guard:
                self.delivery_guard(thread_id)
            return self._send_locked(thread_id, text, message_id, prefer_steer)

    def _send_locked(self, thread_id, text, message_id, prefer_steer=False):
        dispatched = False
        try:
            with self.connect() as s:
                client, target = self.discover(thread_id, s)
                # Very long Desktop tasks can exceed a practical snapshot size.
                # A steer attempt has an exact pre-submission rejection when no
                # turn is active; only that rejection permits a start fallback.
                mode = 'steer' if prefer_steer or self.runtime_state(s, thread_id, client, target) == 'active' else 'start'
                user_input = [{'type': 'text', 'text': text, 'text_elements': []}]
                if mode == 'steer':
                    method, version = 'thread-follower-steer-turn', 1
                    params = dict(conversationId=thread_id, input=user_input, clientUserMessageId=message_id,
                                  restoreMessage={'context': {}, 'text': text})
                else:
                    method, version = 'thread-follower-start-turn', 2
                    params = dict(conversationId=thread_id, turnStart={'request': {'threadId': thread_id,
                        'input': user_input, 'clientUserMessageId': message_id}, 'context': {'inheritThreadSettings': True}})
                if self.delivery_guard:
                    self.delivery_guard(thread_id)
                dispatched = True
                response = self.request(s, method, params, client, version, target)
                # Only these exact pre-submission rejections permit a start in the same owner.
                # All other failures remain ambiguous and are never retried.
                inactive = response.get('error', '')
                inactive_errors = (f'Cannot steer conversation {thread_id} because its active turn already ended',
                                   f'Cannot steer conversation {thread_id} without an active turn id')
                if mode == 'steer' and response.get('resultType') == 'error' and inactive in inactive_errors:
                    if self.delivery_guard:
                        self.delivery_guard(thread_id)
                    method = 'thread-follower-start-turn'
                    params = dict(conversationId=thread_id, turnStart={'request': {'threadId': thread_id,
                        'input': user_input, 'clientUserMessageId': message_id}, 'context': {'inheritThreadSettings': True}})
                    response = self.request(s, method, params, client, 2, target)
                if response.get('resultType') != 'success':
                    # No automatic fallback; a failed IPC response can follow a committed turn.
                    raise DeliveryError('Codex hat die Zustellung nicht bestätigt. Prüfe die Aufgabe vor einem erneuten Versuch.', ambiguous=True)
                envelope = response.get('result')
                receipt = envelope.get('result') if isinstance(envelope, dict) else None
                turn = receipt.get('turn') if isinstance(receipt, dict) else None
                turn_id = (receipt.get('turnId') or (turn.get('id') if isinstance(turn, dict) else None)) if isinstance(receipt, dict) else None
                if not isinstance(turn_id, str) or not turn_id.strip():
                    raise DeliveryError('Codex hat keinen eindeutigen Empfangsnachweis geliefert. Bitte die Aufgabe prüfen.', ambiguous=True)
                return json.dumps({'method': method, 'reply': response.get('result')}, ensure_ascii=False)
        except DeliveryError:
            raise
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise DeliveryError('Die Verbindung zu Codex Desktop ist unterbrochen. Die Antwort bleibt gespeichert.', ambiguous=dispatched, retryable=not dispatched) from exc
