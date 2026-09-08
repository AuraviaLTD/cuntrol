"""Project local Codex task lifecycle without reading history or writing its DB.

``refresh(cards)`` performs one bounded metadata read and returns whether the
projection changed. ``project(cards)`` returns shallow copies with owner_state,
owner_archived_at and owner_state_stale; source revisions and manual card archive
state are never changed. A missing, previously unknown task stays unknown. Only
two healthy reads missing a task observed in this same DB generation establish
``removed``. Database replacement or failed reads retain last-known state.

An optional cache stores only referenced task IDs and lifecycle metadata under
the application's own state directory. It is atomically written with mode 0600.
"""
import json
import os
import sqlite3
import stat
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path


MAX_OWNERS = 4096
QUERY_BATCH = 400
READ_TIMEOUT_SECONDS = 1.5
UNAVAILABLE = 'Der Aufgabenstatus ist vorübergehend nicht verfügbar. Der letzte bestätigte Stand bleibt erhalten.'


def _local_owner(card):
    if card.get('host_id', 'local') != 'local':
        return None
    value = card.get('thread_id')
    try:
        return value if isinstance(value, str) and str(uuid.UUID(value)) == value else None
    except (ValueError, AttributeError):
        return None


class ThreadLifecycle:
    def __init__(self, state_db=None, cache_path=None):
        self.path = Path(state_db).expanduser().absolute() if state_db else None
        self.cache_path = Path(cache_path) if cache_path else None
        self.available = None if self.path is None else False
        self.error = None
        self._database = None
        self._owners = {}
        self._fresh = set()
        self._load_cache()

    def _load_cache(self):
        if self.path is None or self.cache_path is None:
            return
        try:
            # Bound malformed or accidentally substituted cache files before decoding.
            if self.cache_path.stat().st_size > 2 * 1024 * 1024:
                return
            saved = json.loads(self.cache_path.read_text())
            database = saved.get('database')
            owners = saved.get('owners')
            if (saved.get('version') != 1 or not isinstance(database, dict)
                    or database.get('path') != str(self.path)
                    or type(database.get('device')) is not int or type(database.get('inode')) is not int
                    or not isinstance(owners, dict) or len(owners) > MAX_OWNERS):
                return
            clean = {}
            for key, item in owners.items():
                if (_local_owner({'thread_id': key}) is None or not isinstance(item, dict)
                        or item.get('state') not in ('active', 'archived', 'removed')
                        or type(item.get('observed')) is not bool
                        or type(item.get('missing')) is not int or not 0 <= item['missing'] <= 2):
                    return
                archived_at = item.get('archived_at')
                if archived_at is not None and (type(archived_at) not in (int, float) or not 0 <= archived_at <= 1e12):
                    return
                clean[key] = {k: item[k] for k in ('state', 'archived_at', 'observed', 'missing')}
            self._database, self._owners = database, clean
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            # An unavailable cache cannot turn an unknown owner into a deleted one.
            pass

    def _save_cache(self):
        if self.cache_path is None or self._database is None:
            return
        temporary = None
        try:
            payload = json.dumps(dict(version=1, database=self._database, owners=self._owners), sort_keys=True)
            # The caller supplies its existing private state directory; never create
            # a missing directory or substitute a Codex state location here.
            with tempfile.NamedTemporaryFile(mode='w', dir=self.cache_path.parent,
                                             prefix='.thread-lifecycle-', delete=False) as file:
                temporary = Path(file.name)
                os.fchmod(file.fileno(), 0o600)
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.cache_path)
            temporary = None
        except OSError:
            # Current verified metadata is still usable when optional persistence fails.
            pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def _identity(self):
        info = self.path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise OSError('State path is not a regular file')
        return dict(path=str(self.path), device=info.st_dev, inode=info.st_ino)

    def _read(self, wanted):
        database = self._identity()
        deadline = time.monotonic() + READ_TIMEOUT_SECONDS
        # mode=ro prevents creation and all SQL writes, while retaining live WAL
        # visibility. immutable=1 would incorrectly ignore current WAL changes.
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=0.2)) as db:
            db.execute('PRAGMA query_only=ON')
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            db.execute('BEGIN')
            rows = {}
            for start in range(0, len(wanted), QUERY_BATCH):
                if time.monotonic() >= deadline:
                    raise TimeoutError('Lifecycle read exceeded its budget')
                batch = wanted[start:start + QUERY_BATCH]
                result = db.execute('SELECT id, archived, archived_at FROM threads WHERE id IN ('
                                    + ','.join('?' for _ in batch) + ')', batch)
                for owner, archived, archived_at in result:
                    if type(archived) is not int or archived not in (0, 1):
                        raise ValueError('Invalid archive metadata')
                    if archived_at is not None and (type(archived_at) not in (int, float) or not 0 <= archived_at <= 1e12):
                        raise ValueError('Invalid archive time')
                    rows[owner] = dict(state='archived' if archived else 'active',
                                       archived_at=archived_at if archived else None)
        if self._identity() != database:
            raise OSError('State database was replaced during the read')
        return database, rows

    def _state(self, owner):
        known = self._owners.get(owner) if owner is not None and self.path is not None else None
        return dict(owner_state=known['state'] if known else 'unknown',
                    owner_archived_at=known['archived_at'] if known else None,
                    owner_state_stale=bool(owner and self.path is not None
                                          and (self.available is False or (known and owner not in self._fresh))))

    def project(self, cards):
        return [{**card, **self._state(_local_owner(card))} for card in cards]

    def refresh(self, cards):
        wanted = sorted({owner for card in cards if (owner := _local_owner(card)) is not None})
        before = {owner: self._state(owner) for owner in wanted}
        old_error = self.error
        if self.path is None:
            return False
        if not wanted:
            self.error = None
            return old_error is not None
        old_cache = (self._database, {owner: dict(value) for owner, value in self._owners.items()})
        try:
            if len(wanted) > MAX_OWNERS:
                raise ValueError('Too many referenced owners')
            database, rows = self._read(wanted)
            if database != self._database:
                # Keep old lifecycle state, but forget positive presence evidence:
                # an absent row in a replacement DB is never deletion evidence.
                for value in self._owners.values():
                    value.update(observed=False, missing=0)
                self._database = database
            self.available, self.error, self._fresh = True, None, set()
            for owner in wanted:
                if owner in rows:
                    self._owners[owner] = dict(rows[owner], observed=True, missing=0)
                    self._fresh.add(owner)
                elif owner in self._owners and self._owners[owner]['observed']:
                    item = self._owners[owner]
                    item['missing'] = min(2, item['missing'] + 1)
                    if item['missing'] == 2:
                        item.update(state='removed', archived_at=None)
                        self._fresh.add(owner)
            # Retain bounded presence evidence for original delivery targets
            # after their source cards are reassigned. Re-query only on demand.
            if len(self._owners) > MAX_OWNERS:
                keep = set(wanted).intersection(self._owners)
                slots = MAX_OWNERS - len(keep)
                older = [key for key in self._owners if key not in keep]
                keep.update(older[-slots:] if slots else [])
                self._owners = {key: value for key, value in self._owners.items() if key in keep}
            if old_cache != (self._database, self._owners):
                self._save_cache()
        except (OSError, sqlite3.Error, ValueError):
            self.available, self.error, self._fresh = False, UNAVAILABLE, set()
            for item in self._owners.values():
                if item['state'] != 'removed':
                    item['missing'] = 0
        return old_error != self.error or before != {owner: self._state(owner) for owner in wanted}
