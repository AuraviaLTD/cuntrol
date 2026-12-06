"""Adapter for an existing opencode installation used as an execution lane.

One loopback `opencode serve` process per configured profile. Each profile
carries its own provider credentials, so an exhausted subscription on one
platform leaves the others working. No credential is read, copied or logged
here; the profile directory is passed to opencode unchanged.

The delivery contract matches `desktop.py` deliberately: one dispatch per
durable message ID, a receipt that names the exact accepted work handle, and
an ambiguous send that is never retried automatically. A lane server is a
local child process, not a scheduler: it starts turns only when this module is
explicitly asked to send, and never on a timer.
"""
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from base64 import b64encode
from urllib.parse import quote
from pathlib import Path

from .desktop import DeliveryError
from .discovery import match, scan
from .models import FamilyResolver

LISTENING = re.compile(r'listening on http://(127\.0\.0\.1|localhost):(\d+)')
START_TIMEOUT_SECONDS = 45
REQUEST_TIMEOUT_SECONDS = 30
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
# Provider answers that establish an exhausted or rejected subscription. Any
# other failure stays `unknown`, because a transient network error must not
# migrate work away from a healthy lane.
EXHAUSTED_STATUS = (402, 429)
EXHAUSTED_HINTS = ('rate limit', 'quota', 'insufficient', 'credit balance', 'usage limit',
                   'billing', 'exceeded your current')


def executable():
    for candidate in (Path.home() / '.opencode/bin/opencode', Path('/usr/local/bin/opencode')):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return 'opencode'


def _exhausted(status, body):
    text = (body or '').lower()
    return status in EXHAUSTED_STATUS or any(hint in text for hint in EXHAUSTED_HINTS)


class OpencodeLane:
    """One opencode server bound to one credential profile."""

    def __init__(self, lane, executable_path=None, spawn=subprocess.Popen):
        self.lane = lane
        self.id = lane['id']
        self.profile = Path(lane['profile'])
        self.directory = lane.get('directory') or str(Path.cwd())
        self.executable = executable_path or executable()
        self._spawn = spawn
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self.process = None
        self.port = None
        # An attached instance was started by the owner, not by Cuntrol. It is
        # used but never owned: it is not stopped, and its credential is not
        # taken from its process.
        self.attached = None
        # The lane password stays in this process. The browser reaches opencode
        # only through Cuntrol's authenticated proxy, never with this secret.
        self.password = secrets.token_urlsafe(32)
        self._health = dict(checked_at=None, running=False, authenticated=False, reason='', state='unknown')
        self._dispatched = set()
        self._families = FamilyResolver()

    def model_ref(self):
        """(provider, model) to send: a family or older Claude id resolves to the newest."""
        provider, model = self.lane['model'].split('/', 1)

        def listed():
            data = self.call('GET', '/config/providers', timeout=15) or {}
            for item in data.get('providers', []):
                if isinstance(item, dict) and item.get('id') == provider:
                    return item.get('models') or {}
            return {}

        return provider, self._families.resolve(provider, model, listed, pin=bool(self.lane.get('pin_model')))

    # ---- process lifecycle -------------------------------------------------

    def _private_profile(self):
        info = self.profile.lstat()
        if not self.profile.is_dir() or info.st_uid != os.getuid():
            raise DeliveryError(f'Das opencode-Profil der Lane {self.id} gehört nicht diesem Benutzer.')

    def attach(self, instance):
        """Use a server the owner already runs for this profile.

        Starting a second server against one profile would put two processes on
        the same database, so an existing healthy instance always wins over
        spawning. Cuntrol adds no password to a server it did not start.
        """
        with self._lock:
            if self.process and self.process.poll() is None:
                return self.port
            self.attached = dict(instance)
            self.port = instance['port']
            return self.port

    def detach(self):
        if self.attached is not None:
            self.attached, self.port = None, None

    def start(self):
        with self._lock:
            if self.attached is not None:
                return self.port
            if self.process and self.process.poll() is None:
                return self.port
            self._private_profile()
            environment = dict(os.environ, XDG_DATA_HOME=str(self.profile),
                               OPENCODE_SERVER_PASSWORD=self.password)
            # A lane must not inherit an interactive terminal session or a
            # different profile's cache through the ambient environment.
            environment.pop('OPENCODE_CONFIG', None)
            self.process = self._spawn(
                [self.executable, 'serve', '--port', '0', '--hostname', '127.0.0.1'],
                cwd=self.directory, env=environment, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, start_new_session=True)
            self.port = self._await_port()
            return self.port

    def _await_port(self):
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            line = self.process.stdout.readline()
            if not line:
                break
            match = LISTENING.search(line)
            if match:
                port = int(match.group(2))
                # Keep draining, otherwise the pipe fills and the lane stalls.
                threading.Thread(target=self._drain, daemon=True).start()
                return port
        self.stop()
        raise DeliveryError(f'Der opencode-Server der Lane {self.id} ist nicht gestartet.', retryable=True)

    def _drain(self):
        try:
            for _ in self.process.stdout:
                pass
        except (ValueError, OSError):
            pass

    def running(self):
        if self.attached is not None:
            return bool(self.port)
        return bool(self.process and self.process.poll() is None and self.port)

    def stop(self):
        with self._lock:
            if self.attached is not None:
                # Never shut down a server this process did not start.
                self.attached, self.port = None, None
                return
            process, self.process, self.port = self.process, None, None
        if not process or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()

    # ---- transport ---------------------------------------------------------

    def url(self, route):
        return f'http://127.0.0.1:{self.port}{route}'

    def authorization(self):
        # An attached server carries the owner's own protection, if any. Cuntrol
        # holds a credential only for the servers it started itself.
        if self.attached is not None:
            return None
        return 'Basic ' + b64encode(f'opencode:{self.password}'.encode()).decode()

    def call(self, method, route, body=None, timeout=REQUEST_TIMEOUT_SECONDS):
        if not self.running():
            raise DeliveryError(f'Die Lane {self.id} ist gerade nicht erreichbar.', retryable=True)
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        request = urllib.request.Request(self.url(route), data=data, method=method)
        authorization = self.authorization()
        if authorization:
            request.add_header('Authorization', authorization)
        if data is not None:
            request.add_header('Content-Type', 'application/json')
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES)
        except urllib.error.HTTPError as exc:
            detail = exc.read(64 * 1024).decode('utf-8', 'replace')
            raise LaneError(exc.code, detail) from exc
        except (urllib.error.URLError, OSError, socket.timeout) as exc:
            raise LaneError(None, str(exc)) from exc
        return json.loads(raw) if raw else None

    # ---- observation -------------------------------------------------------

    def health(self, instances=None):
        """Check reachability and provider authentication without sending work.

        A server the owner already runs for this profile is adopted before any
        new one is started, so Cuntrol never puts a second process on the same
        profile database.
        """
        state = dict(checked_at=time.time(), running=False, authenticated=False, reason='', state='unknown')
        try:
            if not self.running():
                existing = match(instances or [], self.lane['profile'])
                if existing:
                    self.attach(existing)
                else:
                    self.start()
            self.call('GET', '/global/health', timeout=10)
            state['running'] = True
            providers = self.call('GET', '/config/providers', timeout=15) or {}
            available = {item.get('id') for item in providers.get('providers', []) if isinstance(item, dict)}
            wanted = self.lane.get('provider')
            state['authenticated'] = wanted in available
            state['providers'] = sorted(p for p in available if isinstance(p, str))
            if not state['authenticated']:
                state['reason'] = f'Für {wanted} ist in diesem Profil keine Anmeldung hinterlegt.'
            else:
                origin = ('laufende Instanz übernommen' if self.attached is not None
                          else 'eigener Lane-Server')
                state['reason'] = f'{wanted} angemeldet, {origin}.'
                state['state'] = 'ready'
            state['attached'] = self.attached is not None
            state['pid'] = (self.attached or {}).get('pid')
        except (LaneError, DeliveryError, ValueError, OSError) as exc:
            state['reason'] = 'Der Lane-Server antwortet nicht.' if isinstance(exc, (LaneError, OSError)) else str(exc)
        previous = self._health
        # A subscription observed as exhausted stays exhausted until a later
        # successful dispatch clears it; reachability alone is not new credit.
        if previous.get('state') == 'exhausted' and state.get('state') == 'ready':
            state.update(state='exhausted', reason=previous.get('reason', ''))
        self._health = state
        return state

    def mark_exhausted(self, reason):
        self._health = dict(self._health, state='exhausted', reason=reason, checked_at=time.time())

    def mark_working(self):
        if self._health.get('state') == 'exhausted':
            self._health = dict(self._health, state='ready', reason='Zustellung wieder angenommen.',
                                checked_at=time.time())

    def snapshot(self):
        return dict(self._health, port=self.port, running=self.running())

    def session_state(self, session_id):
        """Return the lane's own view of one session: idle, busy or retrying."""
        try:
            status = self.call('GET', '/session/status', timeout=10) or {}
        except (LaneError, DeliveryError):
            return dict(state='unknown', detail='Der Lane-Zustand ist gerade nicht abrufbar.')
        item = status.get(session_id)
        if not isinstance(item, dict):
            return dict(state='idle', detail='')
        kind = item.get('type')
        if kind == 'retry':
            action = item.get('action') if isinstance(item.get('action'), dict) else {}
            reason = action.get('reason') or item.get('message') or ''
            if _exhausted(None, reason) or action.get('reason') == 'usage':
                self.mark_exhausted(f'Der Anbieter meldet: {reason[:200]}')
            return dict(state='retry', detail=reason[:500])
        return dict(state='busy' if kind == 'busy' else 'idle', detail='')

    def message_state(self, session_id, message_id):
        """Report the outcome of exactly one dispatched instruction.

        A session returns to idle after every turn, so idleness alone proves
        nothing about our package. The answer to our own message ID does: it
        carries its own completion time and its own error.
        """
        try:
            messages = self.call('GET', f'/session/{session_id}/message', timeout=15)
        except (LaneError, DeliveryError):
            return dict(state='unknown', detail='Der Lane-Zustand ist gerade nicht abrufbar.')
        if not isinstance(messages, list):
            return dict(state='unknown', detail='')
        ours = None
        for item in messages:
            info = item.get('info') if isinstance(item, dict) and isinstance(item.get('info'), dict) else item
            if not isinstance(info, dict):
                continue
            if info.get('id') == message_id:
                ours = info
                continue
            if ours is None or info.get('role') != 'assistant':
                continue
            error = info.get('error')
            if error:
                detail = error.get('message') if isinstance(error, dict) else str(error)
                if _exhausted(None, str(detail)):
                    self.mark_exhausted(f'Der Anbieter meldet: {str(detail)[:200]}')
                return dict(state='failed', detail=str(detail)[:500])
            time_info = info.get('time') if isinstance(info.get('time'), dict) else {}
            if time_info.get('completed'):
                return dict(state='completed', detail='')
            return dict(state='running', detail='')
        # Our instruction is recorded but has no answer yet, or the lane has not
        # persisted it at all. Neither is evidence that the work is over.
        return dict(state='running' if ours is not None else 'unknown', detail='')

    # ---- delivery ----------------------------------------------------------

    @staticmethod
    def _scope(directory):
        """Name the working directory on the request itself.

        A session carries its own directory, so a reused server does not have to
        have been started in the right tree. Relying on a server's own working
        directory would silently work in the wrong checkout.
        """
        return f'?directory={quote(directory, safe="/")}' if directory else ''

    def open_session(self, title, directory=None):
        model = self.model_ref()
        body = dict(title=title[:200], model=dict(providerID=model[0], id=model[1]))
        if self.lane.get('agent'):
            body['agent'] = self.lane['agent']
        # The lane's standing autonomy is granted once, when the session is
        # created. Without it the lane stops at every command and cannot take
        # over work unattended.
        if self.lane.get('permissions'):
            body['permission'] = self.lane['permissions']
        try:
            session = self.call('POST', '/session' + self._scope(directory), body)
        except LaneError as exc:
            raise self._delivery_error(exc, dispatched=False) from exc
        if not isinstance(session, dict) or not isinstance(session.get('id'), str):
            raise DeliveryError(f'Die Lane {self.id} hat keine Sitzung bestätigt.', retryable=True)
        return session['id']

    def send(self, session_id, text, message_id, directory=None):
        """Submit exactly one instruction and return its durable receipt.

        A second call with the same message ID never reaches the provider. A
        failure after the request left this process stays ambiguous: the turn
        may be running, so it is reported, not repeated.
        """
        key = (session_id, message_id)
        with self._send_lock:
            if key in self._dispatched:
                raise DeliveryError('Diese Anweisung wurde für diese Lane bereits abgeschickt.')
            provider, model = self.model_ref()
            body = dict(messageID=message_id, model=dict(providerID=provider, modelID=model),
                        parts=[dict(type='text', text=text)])
            if self.lane.get('agent'):
                body['agent'] = self.lane['agent']
            self._dispatched.add(key)
            try:
                self.call('POST', f'/session/{session_id}/prompt_async' + self._scope(directory), body)
            except LaneError as exc:
                raise self._delivery_error(exc, dispatched=True) from exc
            self.mark_working()
            return json.dumps(dict(platform='opencode', lane=self.id, session=session_id,
                                   message=message_id, model=f'{provider}/{model}',
                                   directory=directory, attached=self.attached is not None,
                                   accepted_at=time.time()), ensure_ascii=False)

    def _delivery_error(self, exc, dispatched):
        if _exhausted(exc.status, exc.detail):
            self.mark_exhausted(f'Der Anbieter hat die Anfrage abgelehnt: {exc.detail[:200]}')
            return DeliveryError(f'Das Kontingent der Lane {self.id} ist erschöpft. Es wurde keine Arbeit gestartet.')
        if exc.status is None:
            # No HTTP status means the answer never arrived. Before dispatch
            # that is safely retryable; afterwards the turn may exist.
            return DeliveryError(f'Die Verbindung zur Lane {self.id} ist unterbrochen.',
                                 ambiguous=dispatched, retryable=not dispatched)
        return DeliveryError(f'Die Lane {self.id} hat die Zustellung nicht bestätigt.', ambiguous=dispatched)

    def abort(self, session_id):
        try:
            self.call('POST', f'/session/{session_id}/abort', {})
            return True
        except (LaneError, DeliveryError):
            return False

    # ---- owner decisions ---------------------------------------------------

    def pending_requests(self, session_id):
        """Questions and permission requests this lane is waiting on."""
        requests = []
        for route, kind in (('/question', 'question'), ('/permission', 'permission')):
            try:
                items = self.call('GET', route, timeout=10) or []
            except (LaneError, DeliveryError):
                continue
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict) or (session_id and item.get('sessionID') != session_id):
                    continue
                identifier = item.get('id') or item.get('requestID')
                if not isinstance(identifier, str):
                    continue
                requests.append(dict(id=identifier, kind=kind, lane=self.id,
                                     session=item.get('sessionID'),
                                     title=str(item.get('title') or item.get('question') or '')[:300],
                                     detail=str(item.get('description') or item.get('detail') or '')[:2000],
                                     options=[str(o)[:120] for o in item.get('options', [])[:8]]
                                     if isinstance(item.get('options'), list) else []))
        return requests

    def reply_request(self, kind, request_id, answer):
        route = f'/{"question" if kind == "question" else "permission"}/{request_id}/reply'
        try:
            self.call('POST', route, answer)
        except LaneError as exc:
            raise self._delivery_error(exc, dispatched=True) from exc
        return json.dumps(dict(lane=self.id, kind=kind, request=request_id), ensure_ascii=False)


class LaneError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail or ''


class LanePool:
    """Every configured opencode lane, started on demand and stopped together."""

    def __init__(self, registry, executable_path=None, spawn=subprocess.Popen):
        self.lanes = {lane['id']: OpencodeLane(lane, executable_path, spawn)
                      for lane in registry.opencode_lanes()}
        self.instances = []

    def get(self, lane_id):
        return self.lanes.get(lane_id)

    def health(self):
        """Look at what is actually running before starting anything."""
        known = {lane.port: lane.authorization() for lane in self.lanes.values()
                 if lane.port and lane.authorization()}
        try:
            self.instances = scan(known)
        except OSError:
            # Without process evidence a lane may still start its own server;
            # it must not be reported as broken because /proc was unreadable.
            self.instances = []
        return {lane_id: lane.health(self.instances) for lane_id, lane in self.lanes.items()}

    def snapshot(self):
        return {lane_id: lane.snapshot() for lane_id, lane in self.lanes.items()}

    def instance_snapshot(self):
        """Every running instance, including those no lane uses."""
        used = {lane.port for lane in self.lanes.values() if lane.port}
        profiles = {}
        for lane_id, lane in self.lanes.items():
            profiles.setdefault(str(Path(lane.lane['profile']).absolute()), lane_id)
        result = []
        for instance in self.instances:
            profile = str(Path(instance['profile']).absolute()) if instance.get('profile') else ''
            result.append(dict(port=instance['port'], pid=instance['pid'],
                               healthy=instance.get('healthy', False), locked=instance.get('locked', False),
                               directory=instance.get('directory'), providers=instance.get('providers', []),
                               busy_sessions=instance.get('sessions'), version=instance.get('version'),
                               lane=profiles.get(profile), used=instance['port'] in used))
        return result

    def close(self):
        for lane in self.lanes.values():
            lane.stop()
