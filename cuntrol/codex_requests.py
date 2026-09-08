"""Durable, idempotent replies to native Codex questions and approvals."""
import json
import time

from .desktop import DeliveryError


class NativeResponses:
    def __init__(self, store):
        self.store = store
        with store.db() as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS codex_responses(
                id TEXT PRIMARY KEY, card TEXT, thread TEXT, request TEXT,
                revision TEXT, answer TEXT, state TEXT, receipt TEXT, at REAL,
                UNIQUE(thread,request,revision));
            ''')
            db.execute("UPDATE codex_responses SET state='unknown',receipt=? WHERE state='sending'",
                       ('Die Bestätigung wurde beim Neustart unterbrochen. Den aktuellen Codex-Stand prüfen.',))

    def submit(self, desktop, card, response_id, request_id, request_revision, answer):
        thread = card.get('thread_id')
        encoded = json.dumps(answer, sort_keys=True, ensure_ascii=False)
        key = str(request_id)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM codex_responses WHERE id=? OR '
                                  '(thread=? AND request=? AND revision=?)',
                                  (response_id, thread, key, request_revision)).fetchall()
            for row in existing:
                if (row['thread'], row['request'], row['revision']) != (thread, key, request_revision):
                    raise ValueError('Für diese Rückfrage wurde bereits eine andere Antwort gespeichert.')
                if row['answer'] != encoded and row['state'] != 'blocked':
                    raise ValueError('Für diese Rückfrage wurde bereits eine andere Antwort gespeichert.')
                if row['state'] != 'blocked':
                    return dict(id=row['id'], state=row['state'], message=row['receipt'])
                # Only a confirmed pre-dispatch rejection can be attempted again.
                response_id = row['id']
            if existing:
                db.execute("UPDATE codex_responses SET state='sending',receipt='',answer=?,at=? WHERE id=?",
                           (encoded, time.time(), response_id))
            else:
                db.execute('INSERT INTO codex_responses VALUES(?,?,?,?,?,?,?,?,?)',
                           (response_id, card['id'], thread, key, request_revision, encoded, 'sending', '', time.time()))
        try:
            desktop.respond(thread, request_id, answer, request_revision)
            state, message = 'delivered', 'Codex hat deine Antwort bestätigt.'
        except DeliveryError as exc:
            state, message = ('unknown' if exc.ambiguous else 'blocked'), str(exc)
        except Exception:
            state, message = 'unknown', 'Codex hat die Antwort nicht bestätigt. Bitte den aktuellen Stand prüfen.'
        with self.store.db() as db:
            db.execute('UPDATE codex_responses SET state=?,receipt=? WHERE id=?', (state, message, response_id))
        return dict(id=response_id, state=state, message=message)

    def snapshot(self):
        with self.store.db() as db:
            rows = db.execute('SELECT thread,request,revision,state,receipt,at FROM codex_responses ORDER BY at DESC').fetchall()
        # Request status only: selected values and private answer text stay out
        # of other cards that happen to have the same owner.
        return {(r['thread'], r['request'], r['revision']): dict(state=r['state'], message=r['receipt'], at=r['at'])
                for r in rows}
