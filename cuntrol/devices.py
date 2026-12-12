"""Signed-in devices: one session per device, each revocable on its own.

Every sign-in (access key, device link, invite link, launch link) creates a device
with a session value of its own. Only its SHA-256 is stored, in state/devices.json
(0600), with who it belongs to ('owner' or a member id), a label from the browser or
app and when it was last used. Revoking a device removes it; its cookie then opens
nothing, immediately and without a restart.

The shared sessions from before (state/session-key for the owner, the member's
session in state/users/<id>.json) still sign in, so no device is logged out by the
update. A device that comes with one is moved to a session of its own on its next
snapshot or sync. Once every device shows up in the list, the owner ends the shared
sessions ("Alte gemeinsame Anmeldung beenden"); devices that were not moved by then
have to sign in again.

The file is re-read when it changes on disk, so `python -m cuntrol.users revoke`
takes effect while the service runs.
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

DEVICE_DAYS = 30           # same as the cookie: a device unused for longer is gone
SEEN_WRITE_SECONDS = 600   # last use is kept in memory and written at most this often
MAX_PER_USER = 40          # oldest-used devices beyond this are dropped


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def label_of(user_agent):
    """A short, human name for a device from its User-Agent. Never the full string."""
    ua = user_agent or ''
    if ua.startswith('cuntrol-desktop/'):
        return 'GNOME-Benachrichtigung'
    if ua.startswith('cuntrol-android/') or 'lol.cuntrol' in ua or ua.startswith('okhttp'):
        return 'Android-App'
    system = next((name for key, name in (('Android', 'Android'), ('iPhone', 'iPhone'), ('iPad', 'iPad'),
                                          ('Windows', 'Windows'), ('Mac OS X', 'Mac'), ('CrOS', 'ChromeOS'),
                                          ('Linux', 'Linux')) if key in ua), '')
    browser = next((name for key, name in (('Edg/', 'Edge'), ('Firefox/', 'Firefox'), ('Chrome/', 'Chrome'),
                                           ('Safari/', 'Safari')) if key in ua), '')
    label = ' · '.join(part for part in (browser, system) if part)
    return label or (re.sub(r'[^\w./ -]', '', ua.split(' ')[0])[:40] or 'Unbekanntes Gerät')


class Devices:
    def __init__(self, state):
        self.file = Path(state) / 'devices.json'
        self.lock = threading.Lock()
        self.data = {}
        self.stamp = None
        self.seen = {}  # device id -> last use not yet written
        self._load()

    # ------------------------------------------------------------ storage

    def _load(self):
        try:
            stat = self.file.stat()
        except FileNotFoundError:
            self.data, self.stamp = {}, None
            return
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp == self.stamp:
            return
        try:
            loaded = json.loads(self.file.read_text())
            self.data = {k: v for k, v in (loaded.get('devices') or {}).items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            self.data = {}  # unreadable: fail closed, every device signs in again
        self.stamp = stamp

    def _save(self):
        self.file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.file.with_name(f'.{self.file.name}.{os.getpid()}.{threading.get_ident()}.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as handle:
            json.dump({'devices': self.data}, handle)
        os.replace(tmp, self.file)
        stat = self.file.stat()
        self.stamp = (stat.st_mtime_ns, stat.st_size)

    def _prune(self, now):
        horizon = now - DEVICE_DAYS * 86400
        self.data = {k: v for k, v in self.data.items() if self._last(k, v) >= horizon}
        by_user = {}
        for k, v in self.data.items():
            by_user.setdefault(v.get('user'), []).append(k)
        for ids in by_user.values():
            for k in sorted(ids, key=lambda k: self._last(k, self.data[k]))[:-MAX_PER_USER]:
                del self.data[k]

    def _last(self, device_id, device):
        return max(self.seen.get(device_id, 0), device.get('last_seen', 0), device.get('created', 0))

    # ------------------------------------------------------------ API

    def create(self, user_id, user_agent='', via=''):
        """A new device for the user: (device id, session value for its cookie)."""
        value = secrets.token_urlsafe(32)
        device_id = secrets.token_hex(8)
        now = time.time()
        with self.lock:
            self._load()
            self.data[device_id] = {'user': user_id, 'hash': _digest(value), 'label': label_of(user_agent),
                                    'via': via, 'created': now, 'last_seen': now}
            self._prune(now)
            self._save()
        return device_id, value

    def lookup(self, value):
        """(device id, user id) for a cookie value, or None. Notes the use."""
        if not value:
            return None
        digest = _digest(value)
        now = time.time()
        with self.lock:
            self._load()
            # The stored value is a hash of a 256-bit secret: a dict lookup leaks nothing useful.
            match = next(((k, v) for k, v in self.data.items() if v.get('hash') == digest), None)
            if not match:
                return None
            device_id, device = match
            if self._last(device_id, device) < now - DEVICE_DAYS * 86400:
                return None
            self.seen[device_id] = now
            if now - device.get('last_seen', 0) > SEEN_WRITE_SECONDS:
                device['last_seen'] = now
                self.seen.pop(device_id, None)
                self._save()
            return device_id, device['user']

    def user_of(self, device_id):
        with self.lock:
            self._load()
            device = self.data.get(device_id)
            return device and device.get('user')

    def listing(self, user_id=None, current=None):
        """Devices, most recently used first; only the user's own when user_id is given."""
        with self.lock:
            self._load()
            rows = [dict(id=k, user=v.get('user'), label=v.get('label') or 'Gerät', via=v.get('via') or '',
                         created=int(v.get('created', 0)), last_seen=int(self._last(k, v)), current=k == current)
                    for k, v in self.data.items() if user_id is None or v.get('user') == user_id]
        return sorted(rows, key=lambda row: (not row['current'], -row['last_seen']))

    def rename(self, device_id, label):
        label = ' '.join(str(label or '').split())[:60]
        if not label:
            raise ValueError('Bitte einen Namen eingeben.')
        with self.lock:
            self._load()
            if device_id not in self.data:
                return False
            self.data[device_id]['label'] = label
            self._save()
        return True

    def revoke(self, device_id):
        with self.lock:
            self._load()
            if self.data.pop(device_id, None) is None:
                return False
            self.seen.pop(device_id, None)
            self._save()
        return True

    def revoke_user(self, user_id):
        """Removes every device of the user. Returns their ids."""
        with self.lock:
            self._load()
            gone = [k for k, v in self.data.items() if v.get('user') == user_id]
            for k in gone:
                del self.data[k]
                self.seen.pop(k, None)
            if gone:
                self._save()
        return gone
