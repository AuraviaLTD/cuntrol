"""Optional experimental adapter for an existing Codex Desktop owner.

Independent implementation of the locally observed IPC wire format. No app code
is bundled. Disabled without an explicit socket path and allowlisted task IDs.
Never spawn/resume a CLI agent, change permissions, or retry an ambiguous send.
"""
import json
import os
import re
import socket
import stat
import struct
import subprocess
import time
import uuid
from pathlib import Path


class DeliveryError(Exception):
    def __init__(self, message, ambiguous=False):
        super().__init__(message)
        self.ambiguous = ambiguous


class Desktop:
    def __init__(self, path, allowed, open_unloaded=False):
        self.path = path
        self.allowed = set(allowed)
        self.open_unloaded = open_unloaded

    def open_thread(self, thread_id):
        # Load the existing Desktop task through its registered link handler.
        # No prompt, credentials, CLI agent, or permission settings are passed.
        if thread_id not in self.allowed or str(uuid.UUID(thread_id)) != thread_id:
            raise DeliveryError('Diese Aufgabe darf nicht automatisch geöffnet werden.')
        subprocess.run(['xdg-open', f'codex://threads/{thread_id}'], check=True,
                       timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def connect(self):
        for path, directory in [(Path(self.path), False), (Path(self.path).parent, True)]:
            info = path.lstat()
            if info.st_uid != os.getuid() or info.st_mode & 0o022 or (directory and not stat.S_ISDIR(info.st_mode)) or (not directory and not stat.S_ISSOCK(info.st_mode)):
                raise DeliveryError('Die lokale Verbindung hat unsichere Dateirechte.')
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(18)
        s.connect(self.path)
        return s

    @staticmethod
    def request(s, method, params, client='initializing-client', version=0, target=None):
        rid = str(uuid.uuid4())
        msg = dict(type='request', requestId=rid, sourceClientId=client, version=version,
                   method=method, params=params, timeoutMs=15000)
        if target:
            msg['targetClientId'] = target
        data = json.dumps(msg).encode()
        s.sendall(struct.pack('<I', len(data)) + data)
        def read(n):
            data = b''
            while len(data) < n:
                part = s.recv(n - len(data))
                if not part:
                    raise ConnectionError('Connection closed')
                data += part
            return data
        while True:
            size = struct.unpack('<I', read(4))[0]
            if size > 32 * 1024 * 1024:
                raise ConnectionError('Frame too large')
            result = json.loads(read(size))
            if result.get('requestId') == rid:
                return result

    def discover(self, thread_id, s):
        if thread_id not in self.allowed:
            raise DeliveryError('Für diese Aufgabe ist noch keine Zustellung eingerichtet.')
        # Keep the established wire identifier; the public package is cuntrol.
        init = self.request(s, 'initialize', {'clientType': 'worksignal'})
        client = init.get('result', {}).get('clientId')
        if not client:
            raise DeliveryError('Codex Desktop hat die Verbindung nicht angenommen.')
        owner = self.request(s, 'thread-owner-discovery', {'hostId': 'local', 'conversationId': thread_id}, client, 1)
        if owner.get('error') == 'no-client-found' and self.open_unloaded:
            self.open_thread(thread_id)
            for delay in (0.3, 0.7, 1, 2, 3):
                time.sleep(delay)
                owner = self.request(s, 'thread-owner-discovery', {'hostId': 'local', 'conversationId': thread_id}, client, 1)
                if owner.get('resultType') == 'success' or owner.get('error') != 'no-client-found':
                    break
        if owner.get('resultType') != 'success':
            raise DeliveryError('Die zuständige Aufgabe ist in Codex Desktop nicht erreichbar. Bitte dort öffnen; die Antwort bleibt hier erhalten.')
        return client, owner['handledByClientId']

    def send(self, thread_id, text, message_id, mode='steer'):
        dispatched = False
        try:
            with self.connect() as s:
                client, target = self.discover(thread_id, s)
                user_input = [{'type': 'text', 'text': text, 'text_elements': []}]
                if mode == 'steer':
                    method, version = 'thread-follower-steer-turn', 1
                    params = dict(conversationId=thread_id, input=user_input, clientUserMessageId=message_id,
                                  restoreMessage={'context': {}, 'text': text})
                else:
                    method, version = 'thread-follower-start-turn', 2
                    params = dict(conversationId=thread_id, turnStart={'request': {'threadId': thread_id,
                        'input': user_input, 'clientUserMessageId': message_id}, 'context': {'inheritThreadSettings': True}})
                dispatched = True
                response = self.request(s, method, params, client, version, target)
                # Only this exact pre-submission rejection permits a start in the same owner.
                # All other failures remain ambiguous and are never retried.
                inactive = response.get('error', '')
                if mode == 'steer' and isinstance(inactive, str) and re.fullmatch(r'Cannot steer conversation [0-9a-f-]+ because its active turn already ended', inactive):
                    method = 'thread-follower-start-turn'
                    params = dict(conversationId=thread_id, turnStart={'request': {'threadId': thread_id,
                        'input': user_input, 'clientUserMessageId': message_id}, 'context': {'inheritThreadSettings': True}})
                    response = self.request(s, method, params, client, 2, target)
                if response.get('resultType') != 'success':
                    # No automatic fallback; a failed IPC response can follow a committed turn.
                    raise DeliveryError('Codex hat die Zustellung nicht bestätigt. Prüfe die Aufgabe vor einem erneuten Versuch.', ambiguous=True)
                receipt = response.get('result', {}).get('result', {})
                if not isinstance(receipt, dict) or not (receipt.get('turnId') or receipt.get('turn', {}).get('id')):
                    raise DeliveryError('Codex hat keinen eindeutigen Empfangsnachweis geliefert. Bitte die Aufgabe prüfen.', ambiguous=True)
                return json.dumps({'method': method, 'reply': response.get('result')}, ensure_ascii=False)
        except DeliveryError:
            raise
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise DeliveryError('Die Verbindung zu Codex Desktop ist unterbrochen. Die Antwort bleibt gespeichert.', ambiguous=dispatched) from exc
