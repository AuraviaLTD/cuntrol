"""Explicit local UI actions. No inference, shell text or credentials in HTTP."""
import subprocess
import threading
import time
import uuid
from urllib.parse import urlsplit


def public_actions(card, config):
    result = []
    for action_id in card.get('actions', []):
        if not isinstance(action_id, str):
            continue
        spec = config.get('actions', {}).get(action_id, {})
        kind = spec.get('kind')
        if kind not in {'unlock_bitwarden', 'open_url', 'open_task'}:
            continue
        action = {'id': action_id, 'kind': kind, 'label': spec.get('label', action_id)}
        if kind == 'open_url':
            url = urlsplit(spec.get('url', ''))
            if url.scheme != 'https' or not url.hostname or url.username or url.password:
                continue
            action['url'] = spec['url']
        result.append(action)
    return result


class LocalActions:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.state = None

    def poll(self):
        with self.lock:
            if self.process is None or self.process.poll() is None:
                return False
            ok = self.process.returncode == 0
            self.state = {**self.state, 'state': 'completed' if ok else 'cancelled', 'at': time.time(),
                          'message': 'Bitwarden wurde entsperrt.' if ok else 'Nicht entsperrt. Du kannst den Dialog erneut öffnen.'}
            self.process = None
            return True

    def unlock(self):
        self.poll()
        with self.lock:
            if self.process is not None:
                return dict(self.state)
            # rbw uses its configured native pinentry. Never pipe a password through this app.
            self.process = subprocess.Popen(['rbw', 'unlock'], stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.state = {'state': 'running', 'event_id':str(uuid.uuid4()), 'at': time.time(),
                          'message': 'Entsperrdialog auf dem Desktop geöffnet. Bitte dort fortfahren.'}
            return dict(self.state)

    def snapshot(self):
        with self.lock:
            return dict(self.state) if self.state else None

    def followed_up(self, result, event_id):
        with self.lock:
            if self.state and self.state.get('event_id') == event_id:
                self.state['follow_up'] = result
