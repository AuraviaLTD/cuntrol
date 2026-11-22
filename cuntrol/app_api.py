"""The native app's interface to the cockpit, under /app/api/.

The Android app keeps every card on the phone and lets the owner answer without a
connection. This module gives it three things:

* `GET /app/api/sync`: cockpit snapshot and inbox in one gzip response with an
  ETag, so an unchanged state costs one round trip. Inbox cards carry
  `instance_key` (`Inbox.instance_key()`): the phone keys an offline answer to the
  question instance it saw, never to the reused question id.
* An op ledger (`POST /app/api/op`, `GET /app/api/op?id=`). The phone creates an op
  id when the owner taps. The ledger stores it before acting and executes each op
  id at most once, so the phone may ask again after a lost response without any
  risk of a second answer. Before acting it checks the card revision, the question
  instance and the replies the owner had seen. A change is a conflict: nothing is
  sent. Cuntrol's own rule stays: a delivery with an unclear result is recorded
  as unknown and never repeated.
* UnifiedPush (`/app/api/push/register`): Web Push encrypted (RFC 8291) to the
  phone's distributor (for example the ntfy app). The message only says which
  questions are new; the phone fetches them itself.

The cockpit has already checked Host, Origin, login and CSRF before these
handlers run, exactly as for its own routes.
"""
import gzip
import hashlib
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import webpush
from .desktop import DeliveryError
from .inbox import InstanceChanged
from .paperclip_reply import ReplyError as PaperclipReplyError, deliver as deliver_paperclip_reply, validate_local_card

KINDS = ('reply', 'archive', 'seen', 'inbox_answer', 'inbox_open', 'inbox_dismiss')
# Distributor hosts the phone may register. A stored endpoint can therefore never
# make this host call an arbitrary URL. Self-hosted ntfy goes into app.push_hosts.
DEFAULT_PUSH_HOSTS = ('ntfy.sh', 'updates.push.services.mozilla.com')
KEEP_OPS_DAYS = 30


class Conflict(Exception):
    def __init__(self, result, message):
        super().__init__(message)
        self.result = result


class Retry(Exception):
    """Nothing happened and the reason is temporary: the phone may send this op again."""


class AppApi:
    def __init__(self, app, start=True):
        self.app = app
        cfg = app.config.get('app') or {}
        self.path = str(app.state / 'app-ops.sqlite3')
        self.card_locks = {}
        self.locks_lock = threading.Lock()
        with self.db() as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS ops(id TEXT PRIMARY KEY, kind TEXT, card TEXT, fingerprint TEXT,
                state TEXT, result TEXT, message TEXT, at REAL, done_at REAL);
              CREATE INDEX IF NOT EXISTS ops_at ON ops(at);
            ''')
            # Interrupted by a restart while acting: it may have reached Codex or
            # Phantasia. Never act again on it; report it as unclear.
            db.execute("UPDATE ops SET state='unknown', message=? WHERE state='sending'",
                       ('Cuntrol wurde während der Zustellung neu gestartet. Bitte den Stand prüfen.',))
            db.execute('DELETE FROM ops WHERE at < ?', (time.time() - KEEP_OPS_DAYS * 86400,))
        os.chmod(self.path, 0o600)
        self.push = AppPush(app, Path(app.state), cfg.get('push_hosts', DEFAULT_PUSH_HOSTS))
        if start:
            threading.Thread(target=self.push.loop, daemon=True).start()

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def lock_for(self, card):
        with self.locks_lock:
            return self.card_locks.setdefault(card, threading.Lock())

    # ------------------------------------------------------------ routes

    def get(self, handler, route):
        """Answer a GET under /app/api/. Returns False for an unknown route."""
        if route == '/app/api/session':
            handler.json(200, {'ok': True, 'csrf': self.app.csrf})
            return True
        if route == '/app/api/op':
            op_id = (parse_qs(urlsplit(handler.path).query).get('id') or [''])[0]
            handler.json(200, self.status(op_id))
            return True
        if route == '/app/api/sync':
            body = self.sync_payload()
            etag = f'"{body["etag"]}"'
            if handler.headers.get('If-None-Match') == etag:
                handler.send_response(304)
                handler.send_header('ETag', etag)
                handler.send_header('Content-Length', '0')
                handler.security_headers()
                handler.end_headers()
                return True
            data = json.dumps(body, ensure_ascii=False).encode()
            packed = 'gzip' in handler.headers.get('Accept-Encoding', '')
            if packed:
                data = gzip.compress(data, 6)
            handler.send_response(200)
            handler.send_header('Content-Type', 'application/json; charset=utf-8')
            handler.send_header('Content-Length', str(len(data)))
            handler.send_header('ETag', etag)
            if packed:
                handler.send_header('Content-Encoding', 'gzip')
            handler.security_headers()
            handler.end_headers()
            handler.wfile.write(data)
            return True
        return False

    def post(self, route, body):
        """Answer a POST under /app/api/. Raises LookupError for an unknown route."""
        if route == '/app/api/op':
            try:
                return self.submit(body)
            except ValueError as exc:  # refused before the ledger: nothing happened, and resending will not help
                return {'op_id': str(body.get('op_id', ''))[:64], 'state': 'failed', 'result': 'invalid', 'message': str(exc)}
        if route == '/app/api/push/register':
            return self.push.register(body.get('endpoint'), body.get('keys'))
        if route == '/app/api/push/unregister':
            return self.push.unregister(body.get('endpoint'))
        raise LookupError(route)

    # ------------------------------------------------------------ sync

    def sync_payload(self):
        cockpit = self.app.snapshot()
        inbox = None
        if self.app.inbox:
            inbox = self.app.inbox.snapshot(csrf=self.app.csrf)  # cards carry instance_key
        with self.db() as db:
            ops = [dict(r) for r in db.execute('SELECT id,kind,card,state,result,message,at,done_at FROM ops '
                                               'ORDER BY at DESC LIMIT 200')]
        push = {'available': bool(self.push.vapid), 'key': self.push.vapid.public_key if self.push.vapid else None,
                'hosts': list(self.push.hosts)}
        body = {'outbox': True, 'csrf': self.app.csrf, 'cockpit': cockpit, 'inbox': inbox, 'ops': ops, 'push': push}
        # The inbox clock ticks every second; it must not make every sync look new.
        stable = dict(body, inbox=dict(inbox, now=0) if inbox else None)
        body['etag'] = hashlib.sha256(json.dumps(stable, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:32]
        return body

    # ------------------------------------------------------------ ledger

    def status(self, op_id):
        with self.db() as db:
            row = db.execute('SELECT * FROM ops WHERE id=?', (op_id,)).fetchone()
        if not row:
            return {'op_id': op_id, 'state': 'unseen'}
        return {'op_id': op_id, 'state': row['state'], 'result': row['result'] or '', 'message': row['message'] or ''}

    def submit(self, body):
        try:
            op_id = str(uuid.UUID(str(body.get('op_id', ''))))
        except ValueError:
            raise ValueError('Die Op-ID fehlt oder ist ungültig.')
        kind, card, expected = body.get('kind'), body.get('card'), body.get('expected')
        known = body.get('known_replies') or []
        if (kind not in KINDS or not isinstance(card, str) or not 0 < len(card) <= 512
                or not isinstance(expected, str) or not 0 < len(expected) <= 200
                or not isinstance(known, list) or len(known) > 500 or not all(isinstance(k, str) for k in known)):
            raise ValueError('Ungültige Anfrage.')
        fingerprint = json.dumps({'kind': kind, 'card': card, 'expected': expected, 'known': sorted(known),
                                  'text': body.get('text'), 'option': body.get('option'), 'flag': body.get('flag')},
                                 sort_keys=True, ensure_ascii=False)
        with self.lock_for(card):
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT * FROM ops WHERE id=?', (op_id,)).fetchone()
                if row:
                    if row['fingerprint'] != fingerprint:
                        return {'op_id': op_id, 'state': 'failed', 'result': 'mismatch',
                                'message': 'Diese Op-ID gehört zu einer anderen Antwort. Nichts gesendet.'}
                    return {'op_id': op_id, 'state': row['state'], 'result': row['result'] or '', 'message': row['message'] or ''}
                db.execute('INSERT INTO ops VALUES(?,?,?,?,?,?,?,?,?)',
                           (op_id, kind, card, fingerprint, 'sending', '', '', time.time(), None))
            try:
                state, result, message = self.execute(op_id, kind, card, expected, known, body)
            except Conflict as exc:
                state, result, message = 'conflict', exc.result, str(exc)
            except Retry as exc:
                # Nothing happened: forget the op so the phone can send it again later.
                with self.db() as db:
                    db.execute('DELETE FROM ops WHERE id=?', (op_id,))
                return {'op_id': op_id, 'state': 'retry', 'result': 'temporary', 'message': str(exc)}
            except (ValueError, TypeError, DeliveryError) as exc:
                state, result, message = 'failed', 'rejected', str(exc) if not isinstance(exc, TypeError) else 'Ungültige Anfrage.'
            except Exception:
                state, result, message = 'unknown', 'unknown', 'Cuntrol konnte die Zustellung nicht bestätigen. Bitte den Stand prüfen.'
            with self.db() as db:
                db.execute('UPDATE ops SET state=?,result=?,message=?,done_at=? WHERE id=?',
                           (state, result, message, time.time(), op_id))
        return {'op_id': op_id, 'state': state, 'result': result, 'message': message}

    def execute(self, op_id, kind, card_id, expected, known, body):
        if kind.startswith('inbox_'):
            return self.execute_inbox(op_id, kind, card_id, expected, body)
        app = self.app
        app.refresh()  # a changed source file must invalidate the old revision first
        try:
            card, revision = app.store.get(card_id)
        except ValueError:
            raise Conflict('gone', 'Diese Karte gibt es nicht mehr. Die Antwort wurde nicht gesendet.')
        if app.source_error_for(card):
            raise Retry('Diese Quelle ist gerade nicht lesbar. Die Antwort wartet auf aktuelle Daten.')
        if revision != expected:
            raise Conflict('changed', 'Die Karte hat sich geändert, seit du sie gesehen hast. Nichts gesendet.')
        if kind == 'seen':
            (app.store.mark_seen if body.get('flag', True) is not False else app.store.unmark_seen)(card_id, expected)
            app.changed()
            return 'done', 'seen', 'Als gesehen markiert.'
        if not card_id.startswith('paperclip-'):
            app.require_owner(card.get('thread_id'))
        if kind == 'archive':
            archived = body.get('flag')
            if not isinstance(archived, bool):
                raise ValueError('Der Archivstatus muss wahr oder falsch sein.')
            app.store.set_archived(card_id, expected, archived)
            app.changed()
            return 'done', 'archived' if archived else 'restored', 'Archiviert.' if archived else 'Wiederhergestellt.'
        return self.execute_reply(op_id, card_id, card, expected, known, body)

    def execute_reply(self, op_id, card_id, card, expected, known, body):
        app = self.app
        text = body.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 8000:
            raise ValueError('Bitte eine Antwort mit höchstens 8.000 Zeichen eingeben.')
        text = text.strip()
        if self.answered_elsewhere(card_id, known, op_id):
            raise Conflict('answered', 'Diese Karte wurde inzwischen anderswo beantwortet. Deine Antwort wurde nicht gesendet.')
        if card.get('paperclip_questions') or card.get('paperclip_confirmation'):
            # The cockpit answers these with a structured form; free text would not resolve them.
            raise ValueError('Diese Paperclip-Entscheidung beantwortest du im Cockpit mit dem Formular.')
        if card_id.startswith('paperclip-'):
            if app.config.get('demo'):
                raise ValueError('Demo: keine Paperclip-Zustellung.')
            try:
                validate_local_card(card)
            except PaperclipReplyError as exc:
                raise ValueError(str(exc))
            self._begin(op_id, card_id, expected, text)
            try:
                receipt = deliver_paperclip_reply(card, op_id, text, response=None)
            except PaperclipReplyError as exc:
                app.store.finish_reply(op_id, 'unknown' if exc.ambiguous else 'blocked', str(exc))
                app.changed()
                return ('unknown', 'unknown', str(exc)) if exc.ambiguous else ('failed', 'blocked', str(exc))
            app.store.finish_reply(op_id, 'delivered', receipt)
            app.changed()
            return 'done', 'delivered', 'An Paperclip zugestellt.'
        if not app.desktop and not app.config.get('demo'):
            raise ValueError('Für diesen Arbeitsraum ist noch keine Zustellung eingerichtet.')
        if not app.reply_delivery(card)['available']:
            raise ValueError(app.reply_delivery(card)['message'] or 'Direkte Antworten sind für diese Karte noch nicht eingerichtet.')
        if self._begin(op_id, card_id, expected, text):
            if app.config.get('demo'):
                app.store.finish_reply(op_id, 'demo', 'Demo: lokal gespeichert. Es läuft kein Agent.')
            else:
                app.deliver_reply(card, expected, text, op_id)
            app.changed()
        with app.store.db() as db:
            row = db.execute('SELECT state,receipt FROM replies WHERE id=?', (op_id,)).fetchone()
        state = row['state'] if row else 'unknown'
        receipt = row['receipt'] if row else ''
        if state in ('delivered', 'demo'):
            return 'done', state, 'Von Codex angenommen.' if state == 'delivered' else receipt
        if state == 'queued':
            return 'done', 'queued', receipt or 'Cuntrol stellt die Antwort zu, sobald Codex erreichbar ist.'
        if state == 'blocked':
            return 'failed', 'blocked', receipt or 'Nicht zugestellt.'
        return 'unknown', 'unknown', receipt or 'Zustellung unklar. Bitte die Aufgabe prüfen.'

    def answered_elsewhere(self, card_id, known, op_id):
        """A reply the owner had not seen when answering: newer than every reply the phone knew.

        The snapshot shows only the five newest replies of a card, so older ones are
        never in `known`. Anything created after the owner's view is newer than all of
        them; a card whose replies the phone saw none of had none (blocked ones aside).
        """
        with self.app.store.db() as db:
            rows = [dict(r) for r in db.execute('SELECT id,state,at FROM replies WHERE card=?', (card_id,))]
        seen = [r['at'] for r in rows if r['id'] in known]
        since = max(seen) if seen else None
        return any(r['state'] != 'blocked' and r['id'] not in known and r['id'] != op_id
                   and (since is None or r['at'] > since) for r in rows)

    def _begin(self, op_id, card_id, expected, text):
        try:
            _, fresh = self.app.store.begin_reply(op_id, card_id, expected, text)
        except ValueError as exc:
            # The store refuses a second answer to an exclusive decision or a changed card.
            raise Conflict('answered', str(exc))
        return fresh

    def execute_inbox(self, op_id, kind, card_id, expected, body):
        inbox = self.app.inbox
        if not inbox:
            raise ValueError('Der Posteingang ist auf diesem Rechner nicht eingerichtet.')
        record = inbox.raw_cards().get(card_id)
        if not record:
            raise Conflict('gone', 'Diese Frage gibt es nicht mehr. Nichts gesendet.')
        if inbox.instance_key(record) != expected and kind != 'inbox_open':
            raise Conflict('changed', 'Inzwischen wurde neu gefragt. Deine Antwort galt der früheren Frage und wurde nicht gesendet.')
        sent = inbox.sent_for(record) or {}
        if kind == 'inbox_dismiss':
            undo = body.get('flag') is True
            try:
                inbox.dismiss(card_id, undo, instance=expected)
            except InstanceChanged as exc:
                raise Conflict('changed', str(exc))
            return 'done', 'shown' if undo else 'hidden', 'Wieder angezeigt.' if undo else 'Ausgeblendet.'
        if not record.get('needs_owner') or sent.get('result') in ('sending', 'saved', 'unknown', 'closed'):
            raise Conflict('answered', 'Diese Frage wurde inzwischen beantwortet oder geschlossen. Nichts gesendet.')
        if kind == 'inbox_open':
            result = inbox.open_chat(card_id)
            return ('done', 'opened', result['message']) if result.get('ok') else ('failed', 'not_opened', result['message'])
        try:
            # The inbox checks the instance again inside its lock, right before calling Phantasia.
            result = inbox.answer(card_id, body.get('option'), body.get('text'), instance=expected, op=op_id)
        except InstanceChanged as exc:
            raise Conflict('changed', str(exc))
        # Any other ValueError: the inbox refused before calling Phantasia, nothing was sent.
        word = result.get('result')
        if word == 'saved':
            return 'done', 'saved', result['message']
        if word == 'closed':
            return 'conflict', 'closed', result['message']
        if word == 'failed':
            return 'failed', 'failed', result['message']
        return 'unknown', 'unknown', result['message']


class AppPush:
    """UnifiedPush to the app: tells the phone which questions are new. The phone fetches the rest."""

    def __init__(self, app, state, hosts):
        self.app = app
        self.file = state / 'app-push.json'
        self.hosts = tuple(h.lower() for h in hosts)
        self.lock = threading.Lock()
        try:
            self.data = json.loads(self.file.read_text())
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault('subscriptions', [])
        self.data.setdefault('notified', {})
        self.vapid = None
        if webpush.AVAILABLE:
            inbox = getattr(app, 'inbox', None)
            self.vapid = inbox.vapid if inbox and inbox.vapid else webpush.Vapid(state / 'app-vapid.pem', 'https://cuntrol.lol')
        self.sender = self._send
        self.last_open = None

    def save(self):
        tmp = self.file.with_name('.' + self.file.name + '.part')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as handle:
            json.dump(self.data, handle)
        os.replace(tmp, self.file)

    def allowed(self, endpoint):
        try:
            parts = urlsplit(endpoint)
        except ValueError:
            return False
        host = (parts.hostname or '').lower()
        return (parts.scheme == 'https' and not parts.username and not parts.password and parts.port in (None, 443)
                and host in self.hosts and len(endpoint) <= 1000)

    def register(self, endpoint, keys):
        if not self.vapid:
            raise ValueError('Push ist auf diesem Rechner nicht verfügbar.')
        keys = keys or {}
        if not isinstance(endpoint, str) or not self.allowed(endpoint):
            raise ValueError('Dieser Push-Dienst ist nicht freigegeben. Erlaubt: ' + ', '.join(self.hosts))
        if not all(isinstance(keys.get(k), str) and 0 < len(keys[k]) < 200 for k in ('p256dh', 'auth')):
            raise ValueError('Das Push-Abonnement ist unvollständig.')
        with self.lock:
            subs = [s for s in self.data['subscriptions'] if s['endpoint'] != endpoint]
            subs.append({'endpoint': endpoint, 'keys': {'p256dh': keys['p256dh'], 'auth': keys['auth']}, 'at': int(time.time())})
            self.data['subscriptions'] = subs[-5:]
            now = int(time.time())
            for key in self.open_questions():  # a new device starts quiet
                self.data['notified'].setdefault(key, now)
            self.save()
        return {'ok': True, 'key': self.vapid.public_key}

    def unregister(self, endpoint):
        with self.lock:
            self.data['subscriptions'] = [s for s in self.data['subscriptions'] if s['endpoint'] != endpoint]
            self.save()
        return {'ok': True}

    def open_questions(self):
        """Key to a short label for every open question. Close to the app's own rules; it only triggers a sync."""
        out = {}
        inbox = getattr(self.app, 'inbox', None)
        if inbox:
            for rid, record in inbox.raw_cards().items():
                if inbox.is_open(record):
                    message = inbox.message(record)  # the same titles as the browser push
                    out['i:' + inbox.instance_key(record)] = {'target': 'inbox:' + rid, 'title': message['title'][:80],
                                                              'body': message['body'][:160]}
        for card in self.app.store.snapshot():
            if (card.get('needs_owner') is not True or card.get('status') == 'Done' or card.get('archived')
                    or any(r['revision'] == card['revision'] and r['state'] in ('delivered', 'sending', 'queued', 'demo')
                           for r in card.get('replies', []))):
                continue
            key = 'c:' + hashlib.sha256('\0'.join([card['id'], card.get('title', ''), card.get('next', ''),
                                                    '\1'.join(card.get('choices') or [])]).encode()).hexdigest()[:32]
            out[key] = {'target': 'cockpit:' + card['id'], 'title': card.get('project', 'Cuntrol')[:80], 'body': card.get('title', '')[:160]}
        return out

    def tick(self, now=None):
        now = now or time.time()
        with self.lock:
            if not self.vapid or not self.data['subscriptions']:
                return None
            current = self.open_questions()
            notified = self.data['notified']
            fresh = [k for k in current if k not in notified]
            # A question closed elsewhere: one silent push lets the phone remove its notification.
            closed = [k for k in (self.last_open or ()) if k not in current]
            self.last_open = set(current)
            for k in current:
                notified[k] = int(now)
            # Remember closed questions for two days so a card missing for one feeder run does not ring again.
            self.data['notified'] = {k: v for k, v in notified.items() if k in current or now - v < 2 * 86400}
            self.save()
            subs = list(self.data['subscriptions'])
        if not fresh and not closed:
            return None
        payload = {'type': 'sync', 'count': len(current), 'new': [current[k] for k in fresh[:3]], 'more': max(0, len(fresh) - 3)}
        gone = [s['endpoint'] for s in subs if self.sender(s, payload) == 'gone']
        if gone:
            with self.lock:
                self.data['subscriptions'] = [s for s in self.data['subscriptions'] if s['endpoint'] not in gone]
                self.save()
        return payload

    def _send(self, subscription, payload):
        endpoint = subscription.get('endpoint', '')
        if not self.allowed(endpoint):
            return 'gone'
        data = json.dumps(payload, ensure_ascii=False).encode()
        while len(data) > 3000 and payload['new']:  # one aes128gcm record
            payload = dict(payload, new=payload['new'][:-1], more=payload['more'] + 1)
            data = json.dumps(payload, ensure_ascii=False).encode()
        keys = subscription.get('keys') or {}
        body = webpush.encrypt(data, keys.get('p256dh', ''), keys.get('auth', ''))
        request = urllib.request.Request(endpoint, data=body, method='POST', headers={
            'Authorization': self.vapid.header(endpoint), 'Content-Encoding': 'aes128gcm',
            'Content-Type': 'application/octet-stream', 'TTL': str(6 * 3600), 'Urgency': 'high'})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return 'sent' if 200 <= response.status < 300 else 'failed'
        except urllib.error.HTTPError as exc:
            return 'gone' if exc.code in (404, 410) else 'failed'
        except (urllib.error.URLError, OSError, TimeoutError):
            return 'failed'

    def loop(self, interval=15):
        # The first pass only learns what is open now, so a restart does not ring for old questions.
        first = True
        while not self.app.closed.wait(interval):
            try:
                if first:
                    with self.lock:
                        now = int(time.time())
                        current = self.open_questions()
                        for key in current:
                            self.data['notified'].setdefault(key, now)
                        self.last_open = set(current)
                        self.save()
                    first = False
                else:
                    self.tick()
            except Exception as exc:  # never stop the loop
                print(f'app push: {type(exc).__name__}', flush=True)
