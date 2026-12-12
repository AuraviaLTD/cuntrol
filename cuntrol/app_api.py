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
  A `reply` op may carry `paperclip_response`: the cockpit form's structured answer
  to a native Paperclip decision, bound to the receipt in `text` and sent to
  Paperclip itself (`execute_paperclip_answer`).
* Push through Google FCM (`/app/api/push/register`): a wake-up without
  content. It says how many questions are new, never which; the phone syncs and
  builds the notification itself. The Firebase project comes from two files the
  owner puts into `<state>/firebase/` (see `Firebase`).

The cockpit has already checked Host, Origin, login and CSRF before these
handlers run, exactly as for its own routes.
"""
import base64
import gzip
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    CRYPTO = True
except ImportError:  # pragma: no cover - depends on the host
    CRYPTO = False

from . import card_text, claude_answers, claude_chats, priority
from .desktop import DeliveryError
from .inbox import InstanceChanged
from .paperclip_reply import ReplyError as PaperclipReplyError, deliver as deliver_paperclip_reply, validate_local_card
from .paperclip_response import validate_response
from .users import OWNER
validate_paperclip_response = validate_response

KINDS = ('reply', 'archive', 'seen', 'priority', 'inbox_answer', 'inbox_open', 'inbox_dismiss', 'claude_message')
# A member (Luka) acts on cockpit cards only: no Posteingang, no Claude Desktop chats.
MEMBER_KINDS = ('reply', 'archive', 'seen', 'priority')
# Push goes only to these fixed Google endpoints, whatever the stored files say.
GOOGLE_TOKEN_URL = 'https://oauth2.googleapis.com/token'
FCM_SEND_URL = 'https://fcm.googleapis.com/v1/projects/{}/messages:send'
FCM_SCOPE = 'https://www.googleapis.com/auth/firebase.messaging'
# A Firebase Installation ID (FID); FCM's registration tokens are deprecated.
FCM_TOKEN = re.compile(r'[A-Za-z0-9_:\-]{20,4096}\Z')
APP_PACKAGES = ('lol.cuntrol.app', 'lol.cuntrol.app.debug')
KEEP_OPS_DAYS = 30


def client_of(user_agent):
    """Which program sent an op, from its User-Agent: 'cuntrol-android/1' (the phone),
    'cuntrol-desktop/1' (the GNOME notifier), else the browser's first token. Kept in the
    ledger so a missing "Gesehen" from the phone can be told from one that never left it."""
    first = (user_agent or '').strip().split(' ')[0]
    return re.sub(r'[^A-Za-z0-9._/-]', '', first)[:40]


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
            columns = {r[1] for r in db.execute('PRAGMA table_info(ops)')}
            if 'client' not in columns:
                db.execute("ALTER TABLE ops ADD COLUMN client TEXT NOT NULL DEFAULT ''")
            if 'user' not in columns:
                db.execute("ALTER TABLE ops ADD COLUMN user TEXT NOT NULL DEFAULT 'owner'")
            # Interrupted by a restart while acting: it may have reached Codex or
            # Phantasia. Never act again on it; report it as unclear.
            db.execute("UPDATE ops SET state='unknown', message=? WHERE state='sending'",
                       ('Cuntrol wurde während der Zustellung neu gestartet. Bitte den Stand prüfen.',))
            db.execute('DELETE FROM ops WHERE at < ?', (time.time() - KEEP_OPS_DAYS * 86400,))
        os.chmod(self.path, 0o600)
        self.push = AppPush(app, Path(app.state), Path(cfg.get('firebase_dir') or Path(app.state) / 'firebase'))
        # The newest APK for the app's self-update (tools/publish-android-update.sh writes it).
        self.update_dir = Path(cfg.get('update_dir') or Path(app.state) / 'app-update')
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

    def get(self, handler, route, user=OWNER):
        """Answer a GET under /app/api/. Returns False for an unknown route."""
        if route == '/app/api/session':
            handler.json(200, {'ok': True, 'csrf': self.csrf(user)})
            return True
        if route == '/app/api/op':
            op_id = (parse_qs(urlsplit(handler.path).query).get('id') or [''])[0]
            handler.json(200, self.status(op_id, user))
            return True
        if route == '/app/api/update.apk':
            data = self.update_apk()
            if data is None:
                handler.json(404, {'error': 'Kein App-Update veröffentlicht.'})
                return True
            handler.send_response(200)
            handler.send_header('Content-Type', 'application/vnd.android.package-archive')
            handler.send_header('Content-Length', str(len(data)))
            handler.security_headers()
            handler.end_headers()
            handler.wfile.write(data)
            return True
        if route in ('/app/api/claude/chats', '/app/api/claude/chat'):
            if not user.owner:
                return False
            query = parse_qs(urlsplit(handler.path).query)
            base = claude_answers.root()
            try:
                claude_chats.drain(base)
            except Exception as exc:  # a stuck drain must not hide the chats
                print(f'claude_chats.drain: {type(exc).__name__}: {exc}', file=sys.stderr)
            try:
                limit = int((query.get('limit') or ['40' if route.endswith('chats') else '10'])[0])
                if route.endswith('chats'):
                    handler.json(200, claude_chats.list_chats(base, limit=limit))
                else:
                    handler.json(200, claude_chats.chat_view(base, (query.get('id') or [''])[0], limit=limit))
            except LookupError as exc:
                handler.json(404, {'error': str(exc)})
            except ValueError:
                handler.json(400, {'error': 'Ungültige Anfrage.'})
            return True
        if route == '/app/api/sync':
            body = self.sync_payload(user)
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

    def csrf(self, user):
        return self.app.csrf if user.owner else self.app.members.csrf[user.id]

    def post(self, route, body, client='', user=OWNER, device=None):
        """Answer a POST under /app/api/. Raises LookupError for an unknown route."""
        if route == '/app/api/op':
            try:
                return self.submit(body, client, user)
            except ValueError as exc:  # refused before the ledger: nothing happened, and resending will not help
                # Leave a trace: the ledger never sees it, the phone only shows it in its outbox.
                print(f'app op refused before the ledger: client={client_of(client) or "?"} kind={str(body.get("kind"))[:20]} '
                      f'card={str(body.get("card"))[:80]} reason={exc}', file=sys.stderr, flush=True)
                return {'op_id': str(body.get('op_id', ''))[:64], 'state': 'failed', 'result': 'invalid', 'message': str(exc)}
        if route == '/app/api/push/register':
            return self.push.register(body.get('fid'), user, device)
        if route == '/app/api/push/unregister':
            return self.push.unregister(body.get('fid'), user)
        raise LookupError(route)

    # ------------------------------------------------------------ sync

    def sync_payload(self, user=OWNER):
        cockpit = self.app.snapshot() if user.owner else self.app.snapshot(user)
        inbox = None
        if self.app.inbox and user.owner:
            inbox = self.app.inbox.snapshot(csrf=self.app.csrf)  # cards carry instance_key
        with self.db() as db:
            ops = [dict(r) for r in db.execute('SELECT id,kind,card,state,result,message,at,done_at FROM ops '
                                               'WHERE user=? ORDER BY at DESC LIMIT 200', (user.id,))]
        body = {'outbox': True, 'csrf': self.csrf(user), 'cockpit': cockpit, 'inbox': inbox, 'ops': ops,
                'push': self.push.info(), 'app_update': self.update_info()}
        # The inbox clock ticks every second; it must not make every sync look new.
        stable = dict(body, inbox=dict(inbox, now=0) if inbox else None)
        body['etag'] = hashlib.sha256(json.dumps(stable, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:32]
        return body

    # ------------------------------------------------------------ self-update

    def update_info(self):
        """The newest published APK: {version_code, version_name, size, sha256}, or None."""
        try:
            meta = json.loads((self.update_dir / 'latest.json').read_text())
            name = meta['file']
            if not isinstance(name, str) or not re.fullmatch(r'[\w.-]+\.apk', name):
                return None
            apk = self.update_dir / name
            code = int(meta['version_code'])
            sha = str(meta['sha256'])
            if not re.fullmatch(r'[0-9a-f]{64}', sha) or not apk.is_file():
                return None
            return {'version_code': code, 'version_name': str(meta.get('version_name') or code),
                    'size': apk.stat().st_size, 'sha256': sha}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def update_apk(self):
        """The bytes of the published APK, or None."""
        info = self.update_info()
        if not info:
            return None
        meta = json.loads((self.update_dir / 'latest.json').read_text())
        data = (self.update_dir / meta['file']).read_bytes()
        return data if hashlib.sha256(data).hexdigest() == info['sha256'] else None

    # ------------------------------------------------------------ ledger

    def status(self, op_id, user=OWNER):
        with self.db() as db:
            row = db.execute('SELECT * FROM ops WHERE id=?', (op_id,)).fetchone()
        if not row or row['user'] != user.id:
            return {'op_id': op_id, 'state': 'unseen'}
        return {'op_id': op_id, 'state': row['state'], 'result': row['result'] or '', 'message': row['message'] or ''}

    def submit(self, body, client='', user=OWNER):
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
        if not user.owner and kind not in MEMBER_KINDS:
            raise ValueError('Das darf in Cuntrol nur Veit.')
        response = body.get('paperclip_response')
        if response is not None and (kind != 'reply' or not isinstance(response, dict)
                                     or len(json.dumps(response, ensure_ascii=False)) > 20000
                                     or body.get('choice') is not None):
            # One answer per op: a form answer (app 1.5) or a card choice (card_answers), never both.
            raise ValueError('Ungültige Anfrage.')
        fields = {'kind': kind, 'card': card, 'expected': expected, 'known': sorted(known),
                  'text': body.get('text'), 'option': body.get('option'), 'flag': body.get('flag')}
        # Only ops that carry them: older ops keep the fingerprint they always had.
        if response is not None:
            fields['paperclip_response'] = response
        if body.get('choice') is not None:
            fields['choice'] = body.get('choice')
        fingerprint = json.dumps(fields, sort_keys=True, ensure_ascii=False)
        with self.lock_for(card):
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT * FROM ops WHERE id=?', (op_id,)).fetchone()
                if row:
                    if row['fingerprint'] != fingerprint or row['user'] != user.id:
                        return {'op_id': op_id, 'state': 'failed', 'result': 'mismatch',
                                'message': 'Diese Op-ID gehört zu einer anderen Antwort. Nichts gesendet.'}
                    return {'op_id': op_id, 'state': row['state'], 'result': row['result'] or '', 'message': row['message'] or ''}
                db.execute('INSERT INTO ops(id,kind,card,fingerprint,state,result,message,at,done_at,client,user) '
                           'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                           (op_id, kind, card, fingerprint, 'sending', '', '', time.time(), None, client_of(client), user.id))
            try:
                state, result, message = self.execute(op_id, kind, card, expected, known, body, user)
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

    def execute(self, op_id, kind, card_id, expected, known, body, user=OWNER):
        if kind.startswith('inbox_'):
            return self.execute_inbox(op_id, kind, card_id, expected, body)
        if kind == 'claude_message':
            # card = the Desktop chat (local_…); the op id keys the message, so a retry never sends twice.
            if not claude_answers.CHAT.match(card_id):
                raise ValueError('Das ist kein Claude-Desktop-Chat.')
            state, message = claude_chats.send(claude_answers.root(), card_id, body.get('text'), op_id)
            return ('done' if state in ('queued', 'running', 'delivered') else 'failed'), state or 'failed', message
        app = self.app
        app.refresh()  # a changed source file must invalidate the old revision first
        try:
            card, revision = app.store.get(card_id)
            if not app.can_see(user, card):
                raise ValueError('not in this viewer\'s areas')  # the same answer as a missing card
        except ValueError:
            raise Conflict('gone', 'Diese Karte gibt es nicht mehr. Die Antwort wurde nicht gesendet.')
        viewer = {} if user.owner else {'viewer': user.id}
        if app.source_error_for(card):
            raise Retry('Diese Quelle ist gerade nicht lesbar. Die Antwort wartet auf aktuelle Daten.')
        if revision != expected:
            raise Conflict('changed', 'Die Karte hat sich geändert, seit du sie gesehen hast. Nichts gesendet.')
        if kind == 'seen':
            # The whole attention group: "Für mich" shows it as one decision.
            (app.store.mark_seen if body.get('flag', True) is not False else app.store.unmark_seen)(
                card_id, expected, also=app.attention_peers(card_id, archived=True, user=user), **viewer)
            app.changed()
            return 'done', 'seen', 'Als gesehen markiert.'
        if kind == 'priority':
            # The level travels in `text` (covered by the op fingerprint); "" = as the source says.
            level = priority.parse(body.get('text'))
            app.store.set_priority(card_id, expected, level, also=app.attention_peers(card_id, user=user), **viewer)
            app.changed()
            return 'done', level or 'source', 'Priorität: ' + priority.LABELS[level] if level else 'Priorität wie die Quelle.'
        if not card_id.startswith('paperclip-'):
            app.require_owner(card.get('thread_id'))
        if kind == 'archive':
            archived = body.get('flag')
            if not isinstance(archived, bool):
                raise ValueError('Der Archivstatus muss wahr oder falsch sein.')
            app.store.set_archived(card_id, expected, archived, also=app.archive_peers(card_id, archived, user=user), **viewer)
            app.changed()
            return 'done', 'archived' if archived else 'restored', 'Archiviert.' if archived else 'Wiederhergestellt.'
        return self.execute_reply(op_id, card_id, card, expected, known, body, user)

    def execute_reply(self, op_id, card_id, card, expected, known, body, user=OWNER):
        app = self.app
        text = body.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 8000:
            raise ValueError('Bitte eine Antwort mit höchstens 8.000 Zeichen eingeben.')
        response = body.get('paperclip_response')
        if response is not None and not user.owner:
            raise ValueError('Diese Entscheidung trifft Veit.')
        if response is not None:
            return self.execute_paperclip_answer(op_id, card_id, card, expected, known, text, response)
        text = text.strip()
        if self.answered_elsewhere(card_id, known, op_id):
            raise Conflict('answered', 'Diese Karte wurde inzwischen anderswo beantwortet. Deine Antwort wurde nicht gesendet.')
        # A card choice (cuntrol/card_answers.py) means the same here as in the cockpit.
        resolved, response = app.resolve_answer(card, body.get('choice'), text)
        archive_after = False
        if not user.owner:
            # Same rule as the cockpit (server.py): structured decisions are the owner's; text names its author.
            if resolved and (resolved['kind'] in ('paperclip_decision', 'paperclip_approval') or resolved.get('status')):
                raise ValueError('Diese Entscheidung trifft Veit.')
            if resolved:
                resolved['text'] = f'Antwort von {user.name}: {resolved["text"]}'
            else:
                text = f'Antwort von {user.name}: {text}'
        if resolved:
            if resolved['kind'] != 'reply':
                state, message = app.deliver_answer(card, expected, op_id, resolved, user=user)
                if state == 'delivered':
                    return 'done', 'delivered', message
                return ('unknown', 'unknown', message) if state == 'unknown' else ('failed', state, message)
            text, archive_after = resolved['text'], resolved['archive']
        if not card_id.startswith('paperclip-') and (card.get('paperclip_questions') or card.get('paperclip_confirmation')):
            # Form fields on a card that is not a Paperclip one: nothing here would resolve them.
            raise ValueError('Diese Entscheidung beantwortest du mit dem Formular auf der Karte.')
        if card_id.startswith('paperclip-'):
            if app.config.get('demo'):
                raise ValueError('Demo: keine Zustellung.')
            try:
                validate_local_card(card)
            except PaperclipReplyError as exc:
                raise ValueError(str(exc))
            if response is not None:
                try:
                    response = validate_response(card, response, text)
                except PaperclipReplyError as exc:
                    raise ValueError(str(exc))
            # Free text on a Paperclip question goes as a comment on its task, as in the cockpit.
            self._begin(op_id, card_id, expected, text, request=response)
            try:
                receipt = deliver_paperclip_reply(card, op_id, text, response=response)
            except PaperclipReplyError as exc:
                app.store.finish_reply(op_id, 'unknown' if exc.ambiguous else 'blocked', str(exc))
                app.changed()
                return ('unknown', 'unknown', str(exc)) if exc.ambiguous else ('failed', 'blocked', str(exc))
            app.store.finish_reply(op_id, 'delivered', receipt)
            app.changed()
            return 'done', 'delivered', 'Beim Agenten zugestellt.'
        if not app.desktop and not app.config.get('demo'):
            raise ValueError('Für diesen Arbeitsraum ist noch keine Zustellung eingerichtet.')
        if not app.reply_delivery(card)['available']:
            raise ValueError(app.reply_delivery(card)['message'] or 'Direkte Antworten sind für diese Karte noch nicht eingerichtet.')
        if self._begin(op_id, card_id, expected, text):
            if app.config.get('demo'):
                app.store.finish_reply(op_id, 'demo', 'Demo: lokal gespeichert. Es läuft kein Agent.')
            else:
                app.deliver_reply(card, expected, text, op_id)
            if archive_after and app.store.reply_state(op_id) == 'delivered':
                app.archive_after_answer(card_id, expected, viewer=user.id)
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

    def execute_paperclip_answer(self, op_id, card_id, card, expected, known, text, response):
        """The cockpit form's answer to a native Paperclip decision (server.py, /api/reply with paperclip_response).

        It resolves the interaction in Paperclip itself. The selection is bound to the
        exact receipt text the owner confirmed, checked against a fresh read of the
        interaction, and a POST with an unclear result is never sent again.
        """
        app = self.app
        if not (card.get('paperclip_questions') or card.get('paperclip_confirmation')):
            raise ValueError('Diese Karte hat kein Antwortformular.')
        if card.get('needs_owner') is not True or card.get('status') == 'Done':
            raise Conflict('answered', 'Diese Entscheidung ist nicht mehr offen. Nichts gesendet.')
        if app.config.get('demo'):
            raise ValueError('Demo: keine Zustellung.')
        try:
            validate_local_card(card)
            response = validate_paperclip_response(card, response, text)
        except PaperclipReplyError as exc:
            raise ValueError(str(exc))
        if self.answered_elsewhere(card_id, known, op_id):
            raise Conflict('answered', 'Diese Entscheidung wurde inzwischen anderswo beantwortet. Deine Antwort wurde nicht gesendet.')
        try:
            existing, fresh = app.store.begin_reply(op_id, card_id, expected, text, request=response)
        except ValueError as exc:
            # A second answer to the same decision, or an earlier one still unclear.
            raise Conflict('answered', str(exc))
        if not fresh:
            # The native POST carries no request id: never send it twice.
            state = (existing or {}).get('state')
            if state == 'delivered':
                return 'done', 'delivered', 'Deine Entscheidung ist übernommen.'
            return 'unknown', 'unknown', (existing or {}).get('receipt') or 'Zustellung unklar. Die Karte zeigt den Stand nach dem nächsten Abgleich.'
        try:
            receipt = deliver_paperclip_reply(card, op_id, text, response=response)
        except PaperclipReplyError as exc:
            app.store.finish_reply(op_id, 'unknown' if exc.ambiguous else 'blocked', str(exc))
            app.changed()
            return ('unknown', 'unknown', str(exc)) if exc.ambiguous else ('failed', 'blocked', str(exc))
        except Exception:
            message = 'Zustellung unklar. Die Karte zeigt den Stand nach dem nächsten Abgleich.'
            app.store.finish_reply(op_id, 'unknown', message)
            app.changed()
            return 'unknown', 'unknown', message
        app.store.finish_reply(op_id, 'delivered', receipt)
        app.changed()
        return 'done', 'delivered', 'Deine Entscheidung ist übernommen.'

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

    def _begin(self, op_id, card_id, expected, text, request=None):
        try:
            _, fresh = self.app.store.begin_reply(op_id, card_id, expected, text, request=request)
        except ValueError as exc:
            # The store refuses a second answer to an exclusive decision or a changed card.
            raise Conflict('answered', str(exc))
        return fresh

    def execute_inbox(self, op_id, kind, card_id, expected, body):
        inbox = self.app.inbox
        if not inbox:
            raise ValueError('Der Posteingang ist auf diesem Rechner nicht eingerichtet.')
        record = inbox.raw_cards().get(card_id)
        if not record and kind == 'inbox_open':
            # "Auf srv0 öffnen" on a cockpit card a Claude chat sent with `cuntrol notify`.
            try:
                chat = card_text.notify_chat(self.app.store.get(card_id)[0])
            except ValueError:
                chat = None
            if not chat:
                raise Conflict('gone', 'Zu dieser Karte gehört kein Claude-Chat.')
            result = inbox.open_chat_id(chat)
            return ('done', 'opened', result['message']) if result.get('ok') else ('failed', 'not_opened', result['message'])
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


class Firebase:
    """The Firebase project app pushes go through.

    The owner drops two files into one folder (default `<state>/firebase/`):
    `google-services.json` (the app's Firebase config, handed to the phone in the
    sync so the APK carries no project) and `service-account.json` (a key that may
    send FCM messages). They are read again when they change, so no restart is
    needed. Only Google's fixed token and FCM endpoints are ever called.
    """

    FILES = ('google-services.json', 'service-account.json')

    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = threading.Lock()
        self.stamp = None
        self.loaded = None
        self.access = None  # (token, expires at)
        self.last_error = ''
        self.last_fcm = False  # the last error came from FCM itself (an FcmError detail), not from the request format

    def _load(self):
        paths = [self.folder / name for name in self.FILES]
        try:
            stamp = tuple(p.stat().st_mtime_ns for p in paths)
        except OSError:
            self.stamp, self.loaded, self.access = None, None, None
            return None
        if stamp == self.stamp:
            return self.loaded
        loaded = None
        try:
            if not CRYPTO:
                raise RuntimeError('cryptography missing')
            services = json.loads(paths[0].read_text())
            account = json.loads(paths[1].read_text())
            info = services['project_info']
            apps = {}
            for client in services.get('client') or []:
                package = client['client_info']['android_client_info']['package_name']
                if package in APP_PACKAGES:
                    apps[package] = {'app_id': client['client_info']['mobilesdk_app_id'],
                                     'api_key': client['api_key'][0]['current_key']}
            if account.get('type') != 'service_account' or account.get('project_id') != info['project_id']:
                raise ValueError('service account of another project')
            if not apps:
                raise ValueError('no client for ' + ', '.join(APP_PACKAGES))
            key = serialization.load_pem_private_key(account['private_key'].encode(), password=None)
            loaded = {'config': {'project_id': info['project_id'], 'sender_id': str(info['project_number']), 'apps': apps},
                      'email': account['client_email'], 'key': key}
        except Exception as exc:  # never print the files: they hold a private key
            print(f'app push: firebase files in {self.folder} unusable ({type(exc).__name__})', flush=True)
        self.stamp, self.loaded, self.access = stamp, loaded, None
        return loaded

    def config(self):
        """What the phone needs to start Firebase: project, sender and per-package app id and API key."""
        with self.lock:
            loaded = self._load()
        return loaded['config'] if loaded else None

    def _jwt(self, loaded, now):
        header = _b64u(json.dumps({'alg': 'RS256', 'typ': 'JWT'}).encode())
        claims = _b64u(json.dumps({'iss': loaded['email'], 'scope': FCM_SCOPE, 'aud': GOOGLE_TOKEN_URL,
                                   'iat': now, 'exp': now + 3600}).encode())
        signature = loaded['key'].sign(f'{header}.{claims}'.encode(), padding.PKCS1v15(), hashes.SHA256())
        return f'{header}.{claims}.{_b64u(signature)}'

    def _access_token(self, loaded):
        now = int(time.time())
        if self.access and self.access[1] > now + 60:
            return self.access[0]
        form = urlencode({'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer',
                          'assertion': self._jwt(loaded, now)}).encode()
        request = urllib.request.Request(GOOGLE_TOKEN_URL, data=form, method='POST',
                                         headers={'Content-Type': 'application/x-www-form-urlencoded'})
        with urllib.request.urlopen(request, timeout=15) as response:
            body = json.loads(response.read())
        self.access = (body['access_token'], now + int(body.get('expires_in', 3600)))
        return self.access[0]

    def send(self, device, data, high, validate_only=False):
        """sent, gone (the token is dead: forget the device), invalid or failed. Network calls run outside the lock."""
        with self.lock:
            loaded = self._load()
        if not loaded:
            self.last_error = 'no files'
            return 'failed'
        message = {'fid': device, 'data': data,
                   # Data only: Android must never show a notification by itself, so a tap opens the card.
                   # Two keys: a later "closed" must never replace a "new" still waiting for the phone.
                   'android': {'priority': 'HIGH' if high else 'NORMAL', 'ttl': '21600s',
                               'collapse_key': 'cuntrol-new' if high else 'cuntrol-closed'}}
        body = json.dumps({'message': message, 'validate_only': validate_only}).encode()
        for attempt in (1, 2):
            try:
                access = self._access_token(loaded)
            except urllib.error.HTTPError as exc:
                self.last_error = f'token HTTP {exc.code} {_fcm_error(exc)[0]}'.strip()
                return 'failed'
            except (urllib.error.URLError, OSError, TimeoutError, ValueError, KeyError) as exc:
                self.last_error = f'token {type(exc).__name__}'
                return 'failed'
            request = urllib.request.Request(FCM_SEND_URL.format(loaded['config']['project_id']), data=body, method='POST',
                                             headers={'Authorization': 'Bearer ' + access, 'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(request, timeout=15):
                    return 'sent'
            except urllib.error.HTTPError as exc:
                error, fcm, text = _fcm_error(exc)
                self.last_error = f'FCM HTTP {exc.code} {error}: {text}'.strip(': ')
                self.last_fcm = fcm
                if exc.code == 401 and attempt == 1:
                    self.access = None
                    continue
                if exc.code == 404 or error in ('UNREGISTERED', 'SENDER_ID_MISMATCH'):
                    return 'gone'
                return 'invalid' if error == 'INVALID_ARGUMENT' and fcm else 'failed'
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                self.last_error = f'FCM {type(exc).__name__}'
                return 'failed'
        return 'failed'

    def check(self):
        """For the owner after setting up the project: are the files usable and may they send?"""
        if not self.config():
            return f'Firebase-Dateien in {self.folder} fehlen oder sind unbrauchbar.'
        # A made-up FID with validate_only: Google checks the key first, then refuses the target.
        result = self.send('cuntrol-check-' + 'x' * 20, {'type': 'check'}, False, validate_only=True)
        # FCM's own INVALID_ARGUMENT or a 404: the key and the message format were accepted, only the target was not.
        if result == 'invalid' or self.last_error.startswith('FCM HTTP 404'):
            return f'FCM-Zugang funktioniert. (Google: {self.last_error})'
        return f'FCM hat die Nachricht nicht angenommen: {self.last_error}'


def _b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _fcm_error(exc):
    """(code, from FCM itself, Google's message) from a Google API error body.

    FCM puts its own code into details[] as an FcmError; a request Google could not
    even parse (an unknown field, say) has the same status but no FcmError. OAuth
    errors are a plain string.
    """
    try:
        error = json.loads(exc.read()).get('error') or {}
    except (ValueError, OSError, AttributeError):
        return '', False, ''
    finally:
        exc.close()
    if not isinstance(error, dict):
        return str(error)[:60], False, ''
    text = str(error.get('message', ''))[:200]
    for detail in error.get('details') or []:
        if isinstance(detail, dict) and str(detail.get('@type', '')).endswith('google.firebase.fcm.v1.FcmError'):
            return str(detail.get('errorCode', '')), True, text
    return str(error.get('status', '')), False, text


class AppPush:
    """Push to the app through FCM: a wake-up without content.

    A message says only how many questions are new and open. Google sees that a
    message arrived, never which question: the phone syncs and builds the
    notification itself. New questions go out with high priority, a question
    closed elsewhere with normal priority, so the phone can remove its notification.
    """

    def __init__(self, app, state, folder):
        self.app = app
        self.file = state / 'app-push.json'
        self.firebase = Firebase(folder)
        self.lock = threading.Lock()
        try:
            self.data = json.loads(self.file.read_text())
        except (OSError, ValueError):
            self.data = {}
        self.data.pop('subscriptions', None)  # UnifiedPush, before FCM
        self.data.setdefault('devices', [])
        self.data.setdefault('notified', {})
        # Members' devices (Luka): each user rings for the open questions in their own areas only.
        self.data.setdefault('notified_by', {})
        self.sender = self._send
        self.last_open = None
        self.last_open_by = {}

    def save(self):
        tmp = self.file.with_name('.' + self.file.name + '.part')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as handle:
            json.dump(self.data, handle)
        os.replace(tmp, self.file)

    def info(self):
        config = self.firebase.config()
        return {'available': bool(config), 'kind': 'fcm', 'firebase': config}

    def register(self, token, user=OWNER, device=None):
        if not self.firebase.config():
            raise ValueError('Auf srv0 ist noch kein Firebase-Projekt eingerichtet.')
        if not isinstance(token, str) or not FCM_TOKEN.match(token):
            raise ValueError('Die Firebase-Installations-ID ist ungültig.')
        with self.lock:
            devices = [d for d in self.data['devices'] if d['token'] != token]
            # session: the signed-in device (cuntrol/devices.py), so revoking it also stops its pushes.
            session = {'session': device} if device else {}
            if user.owner:
                devices.append({'token': token, 'at': int(time.time()), **session})
                owner = [d for d in devices if not d.get('user')][-5:]
                self.data['devices'] = owner + [d for d in devices if d.get('user')]
            else:
                devices.append({'token': token, 'at': int(time.time()), 'user': user.id, **session})
                mine = [d for d in devices if d.get('user') == user.id][-5:]
                self.data['devices'] = [d for d in devices if d.get('user') != user.id] + mine
            now = int(time.time())
            for key in self.open_questions(user):  # a new device starts quiet
                self.notified(user.id).setdefault(key, now)
            self.save()
        return {'ok': True}

    def unregister(self, token, user=OWNER):
        with self.lock:
            # Only one's own device: a member cannot silence the owner's phone.
            self.data['devices'] = [d for d in self.data['devices']
                                    if d['token'] != token or (d.get('user') or 'owner') != user.id]
            self.save()
        return {'ok': True}

    def forget_devices(self, sessions):
        """Drops the push registrations of revoked devices."""
        with self.lock:
            kept = [d for d in self.data['devices'] if d.get('session') not in sessions]
            if len(kept) != len(self.data['devices']):
                self.data['devices'] = kept
                self.save()

    def forget_user(self, uid):
        """Drops every push registration of a member, also those from before device sessions."""
        with self.lock:
            kept = [d for d in self.data['devices'] if d.get('user') != uid]
            if len(kept) != len(self.data['devices']):
                self.data['devices'] = kept
                self.save()

    def notified(self, uid):
        if uid == 'owner':
            return self.data['notified']
        return self.data['notified_by'].setdefault(uid, {})

    def open_questions(self, user=OWNER):
        """A key for every open question. Close to the app's own rules; it only triggers a sync."""
        out = set()
        inbox = getattr(self.app, 'inbox', None)
        if inbox and user.owner:
            for record in inbox.raw_cards().values():
                if inbox.is_open(record):
                    out.add('i:' + inbox.instance_key(record))
        cards = self.app.store.snapshot() if user.owner else [
            c for c in self.app.store.snapshot(viewer=user.id) if self.app.can_see(user, c)]
        for card in cards:
            # Seen or archived decisions wait under "Für später" and ring nobody (Attention.forMe);
            # priority "Egal" (low) is shown in the app but never rings either.
            if (card.get('needs_owner') is not True or card.get('status') == 'Done' or card.get('archived')
                    or card.get('unread') is not True or priority.is_low(card)
                    or any(r['revision'] == card['revision'] and r['state'] in ('delivered', 'sending', 'queued', 'demo')
                           for r in card.get('replies', []))):
                continue
            out.add('c:' + hashlib.sha256('\0'.join([card['id'], card.get('title', ''), card.get('next', ''),
                                                       '\1'.join(card.get('choices') or [])]).encode()).hexdigest()[:32])
        return out

    def tick(self, now=None):
        now = now or time.time()
        members = getattr(getattr(self.app, 'members', None), 'by_id', {})
        for uid in {d['user'] for d in self.data['devices'] if d.get('user') in members}:
            self.tick_member(members[uid], now)
        with self.lock:
            if not [d for d in self.data['devices'] if not d.get('user')]:
                return None
            current = self.open_questions()
            notified = self.data['notified']
            fresh = [k for k in current if k not in notified]
            # A question closed elsewhere: one quiet push lets the phone remove its notification.
            closed = [k for k in (self.last_open or ()) if k not in current]
            self.last_open = set(current)
            for k in current:
                notified[k] = int(now)
            # Remember closed questions for two days so a card missing for one feeder run does not ring again.
            self.data['notified'] = {k: v for k, v in notified.items() if k in current or now - v < 2 * 86400}
            self.save()
            devices = [d['token'] for d in self.data['devices'] if not d.get('user')]
        if not fresh and not closed:
            return None
        payload = {'type': 'sync', 'new': str(len(fresh)), 'open': str(len(current))}  # FCM data values are strings
        results = {t: self.sender(t, payload, bool(fresh)) for t in devices}
        for result in set(results.values()) - {'sent', 'gone'}:
            print(f'app push: {result} ({self.firebase.last_error})', flush=True)  # no question content in here
        gone = [t for t, result in results.items() if result == 'gone']
        if gone:
            with self.lock:
                self.data['devices'] = [d for d in self.data['devices'] if d['token'] not in gone]
                self.save()
        return payload

    def tick_member(self, user, now):
        """The owner's tick for one member: their areas, their devices, their own memory of what rang."""
        with self.lock:
            current = self.open_questions(user)
            notified = self.notified(user.id)
            previous = self.last_open_by.get(user.id)
            if previous is None:  # first pass after a start: learn, do not ring
                previous = set(current)
                for k in current:
                    notified.setdefault(k, int(now))
            fresh = [k for k in current if k not in notified]
            closed = [k for k in previous if k not in current]
            self.last_open_by[user.id] = set(current)
            for k in current:
                notified[k] = int(now)
            self.data['notified_by'][user.id] = {k: v for k, v in notified.items() if k in current or now - v < 2 * 86400}
            self.save()
            devices = [d['token'] for d in self.data['devices'] if d.get('user') == user.id]
        if not fresh and not closed:
            return None
        payload = {'type': 'sync', 'new': str(len(fresh)), 'open': str(len(current))}
        results = {t: self.sender(t, payload, bool(fresh)) for t in devices}
        gone = [t for t, result in results.items() if result == 'gone']
        if gone:
            with self.lock:
                self.data['devices'] = [d for d in self.data['devices'] if d['token'] not in gone]
                self.save()
        return payload

    def _send(self, token, payload, high):
        return self.firebase.send(token, payload, high)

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


def main(argv=None):
    """`python -m cuntrol.app_api check-fcm --state DIR`: test the Firebase files without a phone."""
    import argparse
    parser = argparse.ArgumentParser(prog='python -m cuntrol.app_api')
    parser.add_argument('command', choices=['check-fcm'])
    parser.add_argument('--state', default=str(Path.home() / '.local/state/cuntrol'))
    parser.add_argument('--folder', help='folder with the two Firebase files (default: <state>/firebase)')
    args = parser.parse_args(argv)
    print(Firebase(args.folder or Path(args.state) / 'firebase').check())


if __name__ == '__main__':
    main()
