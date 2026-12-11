import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import priority

REPLY_QUEUE_GIVE_UP = 24 * 3600  # seconds after the answer


def revision(record):
    return hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def receipt_turn(receipt):
    """Return only the exact acknowledged turn, never infer one from message text."""
    try:
        value = json.loads(receipt)
        result = value.get('reply', {}).get('result', {})
        turn = result.get('turnId') or result.get('turn', {}).get('id')
        return turn if isinstance(turn, str) and turn else None
    except (ValueError, TypeError, AttributeError):
        return None


class Store:
    def __init__(self, path):
        self.path = str(path)
        with self.db() as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY, revision TEXT, body TEXT, updated REAL);
              CREATE TABLE IF NOT EXISTS changes(seq INTEGER PRIMARY KEY AUTOINCREMENT, card TEXT, revision TEXT, body TEXT, at REAL);
              CREATE TABLE IF NOT EXISTS seen(viewer TEXT, card TEXT, revision TEXT, seq INTEGER, PRIMARY KEY(viewer,card));
              CREATE TABLE IF NOT EXISTS archived(viewer TEXT, card TEXT, at REAL, PRIMARY KEY(viewer,card));
              CREATE TABLE IF NOT EXISTS parked(viewer TEXT, card TEXT, fingerprint TEXT, state TEXT, reason TEXT, at REAL, PRIMARY KEY(viewer,card));
              CREATE TABLE IF NOT EXISTS priority(viewer TEXT, card TEXT, level TEXT, at REAL, PRIMARY KEY(viewer,card));
              CREATE TABLE IF NOT EXISTS replies(id TEXT PRIMARY KEY, card TEXT, revision TEXT, body TEXT, state TEXT, receipt TEXT, at REAL);
              CREATE TABLE IF NOT EXISTS reply_requests(id TEXT PRIMARY KEY, body TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS reply_queue(id TEXT PRIMARY KEY, thread TEXT, attempts INTEGER, next_at REAL);
              CREATE INDEX IF NOT EXISTS changes_card_seq ON changes(card,seq DESC);
              CREATE INDEX IF NOT EXISTS replies_card_at ON replies(card,at DESC);
            ''')
            # A crash after dispatch is ambiguous. Never resend automatically.
            db.execute("UPDATE replies SET state='unknown',receipt=? WHERE state='sending'", ('Verbindung unterbrochen. Vor erneutem Senden die Aufgabe prüfen.',))
        # data_version is meaningful only across reads on the same connection.
        # This observer never writes or holds a read transaction between checks.
        self._observer_lock = threading.Lock()
        self._observer = sqlite3.connect(Path(self.path).resolve().as_uri() + '?mode=ro', uri=True,
                                         timeout=1, check_same_thread=False)
        self._observed_version = self._observer.execute('PRAGMA data_version').fetchone()[0]

    def consume_changes(self):
        """Notice commits from every other connection, including external tools."""
        with self._observer_lock:
            if self._observer is None:
                return False
            try:
                current = self._observer.execute('PRAGMA data_version').fetchone()[0]
            except sqlite3.Error:
                # An external exclusive transaction may temporarily prevent a
                # read; retain the baseline and notice its commit next time.
                return False
            changed = current != self._observed_version
            self._observed_version = current
            return changed

    def close(self):
        with self._observer_lock:
            if self._observer is not None:
                self._observer.close()
                self._observer = None

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def import_cards(self, cards):
        changed = False
        with self.db() as db:
            for card in cards:
                rev = revision(card)
                old = db.execute('SELECT revision FROM cards WHERE id=?', (card['id'],)).fetchone()
                if old and old['revision'] == rev:
                    continue
                now = time.time()
                body = json.dumps(card, ensure_ascii=False)
                db.execute('INSERT OR REPLACE INTO cards VALUES(?,?,?,?)', (card['id'], rev, body, now))
                db.execute('INSERT INTO changes(card,revision,body,at) VALUES(?,?,?,?)', (card['id'], rev, body, now))
                changed = True
            ids = {c['id'] for c in cards}
            for row in db.execute('SELECT id FROM cards').fetchall():
                if row['id'] not in ids:
                    db.execute('DELETE FROM cards WHERE id=?', (row['id'],))
                    changed = True
        return changed

    def runtime_cards(self, viewer='owner'):
        """Runtime subscriptions need ownership and archives, not reply/history rendering."""
        with self.db() as db:
            rows = db.execute('''SELECT c.body,a.at AS archived_at FROM cards c
                LEFT JOIN archived a ON a.card=c.id AND a.viewer=?''', (viewer,)).fetchall()
        return [{**json.loads(row['body']), 'archived': row['archived_at'] is not None} for row in rows]

    def snapshot(self, viewer='owner'):
        with self.db() as db:
            rows = db.execute('''SELECT c.*,s.revision AS seen_revision,s.seq AS seen_seq,a.at AS archived_at,p.level AS priority_level FROM cards c
                LEFT JOIN seen s ON s.card=c.id AND s.viewer=?
                LEFT JOIN archived a ON a.card=c.id AND a.viewer=?
                LEFT JOIN priority p ON p.card=c.id AND p.viewer=?''', (viewer, viewer, viewer)).fetchall()
            cards = []
            for row in rows:
                card = json.loads(row['body'])
                # changed_at: when Cuntrol last saw this card change (its sources' own times vary).
                card.update(revision=row['revision'], unread=row['revision'] != row['seen_revision'], changed_at=row['updated'],
                            archived=row['archived_at'] is not None, archived_at=row['archived_at'],
                            priority_manual=row['priority_level'] if row['priority_level'] in priority.LEVELS else None)
                changes = db.execute('SELECT body,at FROM changes WHERE card=? AND seq>? ORDER BY seq DESC LIMIT 8',
                                     (card['id'], row['seen_seq'] or 0)).fetchall()
                card['changes'] = [dict(summary=json.loads(c['body']).get('outcome', ''), at=c['at']) for c in changes]
                card['replies'] = [dict(r) for r in db.execute('''SELECT r.id,r.revision,r.body,r.state,r.receipt,r.at,q.body AS paperclip_response
                    FROM replies r LEFT JOIN reply_requests q ON q.id=r.id
                    WHERE r.card=? ORDER BY r.at DESC LIMIT 5''', (card['id'],))]
                for reply in card['replies']:
                    request = reply.pop('paperclip_response')
                    if request:
                        reply['paperclip_response'] = json.loads(request)
                cards.append(card)
            return cards

    def get(self, card_id):
        with self.db() as db:
            r = db.execute('SELECT * FROM cards WHERE id=?', (card_id,)).fetchone()
            if not r:
                raise ValueError('Diese Karte existiert nicht mehr.')
            return json.loads(r['body']), r['revision']

    def feedback_turns(self):
        """Bind feedback to cards using durable acknowledgements, not shared owners.

        Reply history is intentionally not limited to the five visible receipts:
        a long active turn can keep handling the same earlier instruction.
        """
        bindings = {}
        with self.db() as db:
            for row in db.execute("SELECT r.card,r.receipt FROM replies r JOIN cards c ON c.id=r.card WHERE r.state='delivered'"):
                turn = receipt_turn(row['receipt'])
                if turn:
                    bindings.setdefault(row['card'], set()).add(turn)
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if {'action_targets', 'action_deliveries', 'action_events'} <= tables:
                rows = db.execute("SELECT t.card,t.thread,d.receipt,c.body FROM action_targets t "
                                  "JOIN action_deliveries d ON d.event=t.event AND d.thread=t.thread "
                                  "JOIN action_events e ON e.id=t.event "
                                  "JOIN cards c ON c.id=t.card WHERE d.state='delivered' "
                                  "AND (t.origin=1 OR e.state='completed')")
                for row in rows:
                    card = json.loads(row['body'])
                    if card.get('thread_id') != row['thread'] or card.get('host_id', 'local') != 'local':
                        continue
                    turn = receipt_turn(row['receipt'])
                    if turn:
                        bindings.setdefault(row['card'], set()).add(turn)
        return bindings

    def mark_seen(self, card_id, expected, viewer='owner', also=()):
        """Mark the card seen at `expected`, and `also` (its duplicates in one attention
        group, see App.attention_peers) at their current revision: "Für mich" shows the
        group as one decision, so seeing one of them must not leave a twin on top."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            r = db.execute('SELECT revision FROM cards WHERE id=?', (card_id,)).fetchone()
            if not r or r['revision'] != expected:
                raise ValueError('Die Karte hat sich geändert. Bitte den neuen Stand lesen.')
            for target in dict.fromkeys([card_id, *also]):
                row = db.execute('SELECT revision FROM cards WHERE id=?', (target,)).fetchone()
                if not row:
                    continue
                seq = db.execute('SELECT MAX(seq) FROM changes WHERE card=?', (target,)).fetchone()[0]
                db.execute('INSERT OR REPLACE INTO seen VALUES(?,?,?,?)', (viewer, target, row['revision'], seq))

    def unmark_seen(self, card_id, expected, viewer='owner', also=()):
        """Restore the unread state (for `also` too) without changing the card or its history."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            r = db.execute('SELECT revision FROM cards WHERE id=?', (card_id,)).fetchone()
            if not r or r['revision'] != expected:
                raise ValueError('Die Karte hat sich geändert. Bitte den neuen Stand lesen.')
            for target in dict.fromkeys([card_id, *also]):
                db.execute('DELETE FROM seen WHERE viewer=? AND card=?', (viewer, target))

    def set_archived(self, card_id, expected, archived, viewer='owner', also=()):
        """Archive or restore the card, and `also` (its duplicates in one attention group):
        "Für mich" shows them as one decision, so archiving one must not bring up a twin."""
        if not isinstance(archived, bool):
            raise ValueError('Der Archivstatus muss wahr oder falsch sein.')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT revision FROM cards WHERE id=?', (card_id,)).fetchone()
            if not current or current['revision'] != expected:
                raise ValueError('Die Karte hat sich geändert. Bitte den neuen Stand lesen.')
            for target in dict.fromkeys([card_id, *also]):
                if target != card_id and not db.execute('SELECT 1 FROM cards WHERE id=?', (target,)).fetchone():
                    continue
                if archived:
                    # Repeated clicks keep the first archive time and do not change source history.
                    db.execute('INSERT OR IGNORE INTO archived VALUES(?,?,?)', (viewer, target, time.time()))
                    # Archived by hand: permanent, never brought back by the tidy rule.
                    db.execute('DELETE FROM parked WHERE viewer=? AND card=?', (viewer, target))
                else:
                    db.execute('DELETE FROM archived WHERE viewer=? AND card=?', (viewer, target))
                    # Restored after the tidy rule parked it: stays until its writer changes it.
                    db.execute("UPDATE parked SET state='kept' WHERE viewer=? AND card=? AND state='parked'", (viewer, target))

    def set_priority(self, card_id, expected, level, also=(), viewer='owner'):
        """Set the owner's priority for a card (and for `also`, its duplicates in one attention
        group). None, or the level its source already gives, removes the hand-set value.
        Viewer state like archived: the card body, its revision and history stay untouched."""
        level = priority.parse(level)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT revision FROM cards WHERE id=?', (card_id,)).fetchone()
            if not current or current['revision'] != expected:
                raise ValueError('Die Karte hat sich geändert. Bitte den neuen Stand lesen.')
            changed = []
            for target in dict.fromkeys([card_id, *also]):
                row = db.execute('SELECT body FROM cards WHERE id=?', (target,)).fetchone()
                if not row:
                    continue
                source = priority.source_level(json.loads(row['body']).get('urgency'))
                if level is None or level == source:
                    db.execute('DELETE FROM priority WHERE viewer=? AND card=?', (viewer, target))
                else:
                    db.execute('INSERT OR REPLACE INTO priority VALUES(?,?,?,?)', (viewer, target, level, time.time()))
                changed.append(target)
            return changed

    # The tidy rule (cuntrol/tidy.py) parks a card as a real archive row, so every
    # client shows it in the archive, plus a `parked` row that remembers what the
    # writer last said. 'parked': archived by the rule; 'kept': restored by the owner;
    # 'returned': the writer changed it since, and `at` is when that was noticed (the
    # rule counts from there, so a reworded request does not vanish again at once).

    def seed_viewer(self, viewer, source='owner'):
        """A new viewer starts where `source` stands: the same cards seen, archived and parked.
        Without it a new member would find every card ever written open and unread.
        Does nothing once the viewer has any state of its own."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if any(db.execute(f'SELECT 1 FROM {table} WHERE viewer=? LIMIT 1', (viewer,)).fetchone()
                   for table in ('seen', 'archived', 'parked', 'priority')):
                return False
            db.execute('INSERT INTO seen SELECT ?,card,revision,seq FROM seen WHERE viewer=?', (viewer, source))
            db.execute('INSERT INTO archived SELECT ?,card,at FROM archived WHERE viewer=?', (viewer, source))
            db.execute('INSERT INTO parked SELECT ?,card,fingerprint,state,reason,at FROM parked WHERE viewer=?',
                       (viewer, source))
            return True

    def parked(self, viewer='owner'):
        with self.db() as db:
            return {r['card']: dict(r) for r in db.execute('SELECT * FROM parked WHERE viewer=?', (viewer,))}

    def bodies(self):
        """Every card as its source wrote it, without viewer state."""
        with self.db() as db:
            return {r['id']: json.loads(r['body']) for r in db.execute('SELECT id,body FROM cards')}

    def content_since(self, card_id, key):
        """When the card's current content first appeared: the oldest change in the newest
        run of changes whose `key` equals the current one. Rewrites without a difference
        (same key) do not move it."""
        with self.db() as db:
            current = db.execute('SELECT body FROM cards WHERE id=?', (card_id,)).fetchone()
            if not current:
                return None
            wanted, since = key(json.loads(current['body'])), None
            for row in db.execute('SELECT body,at FROM changes WHERE card=? ORDER BY seq DESC', (card_id,)):
                if key(json.loads(row['body'])) != wanted:
                    break
                since = row['at']
            return since

    def park(self, card_id, expected, fingerprint, reason, viewer='owner'):
        """Archive one unchanged, not yet archived card for the tidy rule. True when it did."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT revision FROM cards WHERE id=?', (card_id,)).fetchone()
            if (not current or current['revision'] != expected
                    or db.execute('SELECT 1 FROM archived WHERE viewer=? AND card=?', (viewer, card_id)).fetchone()
                    or db.execute("SELECT 1 FROM parked WHERE viewer=? AND card=? AND state IN ('parked','kept')",
                                  (viewer, card_id)).fetchone()):
                return False
            now = time.time()
            db.execute('INSERT INTO archived VALUES(?,?,?)', (viewer, card_id, now))
            db.execute('INSERT OR REPLACE INTO parked VALUES(?,?,?,?,?,?)', (viewer, card_id, fingerprint, 'parked', reason, now))
            return True

    def unpark(self, card_id, fingerprint, viewer='owner'):
        """The writer changed the card: show it again unless the owner archived it by hand."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT state FROM parked WHERE viewer=? AND card=?', (viewer, card_id)).fetchone()
            if not row:
                return
            if row['state'] == 'parked':
                db.execute('DELETE FROM archived WHERE viewer=? AND card=?', (viewer, card_id))
            db.execute("UPDATE parked SET state='returned',fingerprint=?,at=? WHERE viewer=? AND card=?",
                       (fingerprint, time.time(), viewer, card_id))

    def begin_reply(self, reply_id, card_id, expected, text, request=None):
        encoded = json.dumps(request, sort_keys=True, ensure_ascii=False, allow_nan=False) if request is not None else None
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT revision,body FROM cards WHERE id=?', (card_id,)).fetchone()
            card = json.loads(current['body']) if current and current['revision'] == expected else {}
            exclusive = request is not None or (card.get('needs_owner') is True and bool(card.get('choices')))
            existing = db.execute('SELECT * FROM replies WHERE id=?', (reply_id,)).fetchone()
            if existing:
                saved = db.execute('SELECT body FROM reply_requests WHERE id=?', (reply_id,)).fetchone()
                if ((existing['card'], existing['revision'], existing['body']) != (card_id, expected, text)
                        or (saved['body'] if saved else None) != encoded):
                    raise ValueError('Diese Antwort-ID wurde schon für einen anderen Inhalt verwendet.')
                if existing['state'] != 'blocked':
                    return dict(existing), False
            # The interaction UUID identifies one native question across source
            # revisions. Updated context must not authorize another dispatch
            # while its earlier answer may still arrive.
            if card_id.startswith('paperclip-attention-issue_thread_interaction-'):
                unresolved = db.execute("""SELECT id FROM replies WHERE card=?
                    AND state IN ('sending','queued','unknown') LIMIT 1""", (card_id,)).fetchone()
                if unresolved:
                    raise ValueError('Für diese Rückfrage ist eine frühere Zustellung noch ungeklärt. Eine zweite Antwort geht erst, wenn sie geklärt ist.')
            duplicate = db.execute("""SELECT id FROM replies WHERE card=? AND revision=?
                AND (? OR body=?) AND state IN ('sending','queued','unknown','delivered')""",
                (card_id, expected, exclusive, text)).fetchone()
            if duplicate:
                raise ValueError('Diese Antwort wurde bereits gesendet oder die Zustellung ist noch unklar. Bitte zuerst die Aufgabe prüfen.')
            if not current or current['revision'] != expected:
                raise ValueError('Die Karte hat sich geändert. Bitte vor dem Antworten neu prüfen.')
            if existing:
                db.execute("UPDATE replies SET state='sending',receipt='',at=? WHERE id=?", (time.time(), reply_id))
                return dict(existing), True
            db.execute('INSERT INTO replies VALUES(?,?,?,?,?,?,?)', (reply_id, card_id, expected, text, 'sending', '', time.time()))
            if encoded is not None:
                db.execute('INSERT INTO reply_requests VALUES(?,?)', (reply_id, encoded))
            return None, True

    def reply_state(self, reply_id):
        with self.db() as db:
            row = db.execute('SELECT state FROM replies WHERE id=?', (reply_id,)).fetchone()
        return row['state'] if row else None

    def finish_reply(self, reply_id, state, receipt):
        with self.db() as db:
            db.execute('UPDATE replies SET state=?,receipt=? WHERE id=?', (state, receipt, reply_id))
            db.execute('DELETE FROM reply_queue WHERE id=?', (reply_id,))

    def queue_reply(self, reply_id, thread, message):
        """Retry only transport failures proven to precede input dispatch. A day after the answer it stops:
        Codex Desktop lost the interface on 22.11.2026, and answers then sat in this queue for weeks while
        the card said they would arrive (05.12.2026). Blocked is visible; the owner passes it on himself."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM reply_queue WHERE id=?', (reply_id,)).fetchone()
            if row and row['thread'] != thread:
                raise ValueError('Die gespeicherte Antwort gehört zu einer anderen Aufgabe.')
            answered = db.execute('SELECT at FROM replies WHERE id=?', (reply_id,)).fetchone()
            if answered and time.time() - answered['at'] > REPLY_QUEUE_GIVE_UP:
                db.execute("UPDATE replies SET state='blocked',receipt=? WHERE id=?",
                           (message + ' Seit über einem Tag nicht zustellbar, deshalb nicht angekommen. '
                            'Bitte die Antwort direkt in der Aufgabe geben.', reply_id))
                db.execute('DELETE FROM reply_queue WHERE id=?', (reply_id,))
                return
            attempts = row['attempts'] + 1 if row else 1
            delay = min(300, 5 * 2 ** min(attempts - 1, 6))
            db.execute('INSERT OR REPLACE INTO reply_queue VALUES(?,?,?,?)',
                       (reply_id, thread, attempts, time.time() + delay))
            db.execute("UPDATE replies SET state='queued',receipt=? WHERE id=?",
                       (message + ' Cuntrol stellt die gespeicherte Antwort automatisch zu, sobald die Verbindung wieder verfügbar ist.', reply_id))

    def claim_queued_reply(self, exclude_cards=()):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            excluded = tuple(exclude_cards)
            available = ' AND r.card NOT IN (' + ','.join('?' for _ in excluded) + ')' if excluded else ''
            row = db.execute("SELECT r.*,q.thread FROM replies r JOIN reply_queue q ON q.id=r.id "
                             "WHERE r.state='queued' AND q.next_at<=?" + available + " ORDER BY r.at LIMIT 1",
                             (time.time(), *excluded)).fetchone()
            if not row:
                return None
            current = db.execute('SELECT * FROM cards WHERE id=?', (row['card'],)).fetchone()
            archived = db.execute('SELECT 1 FROM archived WHERE card=? AND viewer=?', (row['card'], 'owner')).fetchone()
            card = json.loads(current['body']) if current else {}
            if (not current or archived or current['revision'] != row['revision']
                    or card.get('thread_id') != row['thread'] or card.get('host_id', 'local') != 'local'):
                db.execute("UPDATE replies SET state='blocked',receipt=? WHERE id=?",
                           ('Die Karte oder ihre Zuständigkeit hat sich geändert. Die gespeicherte Antwort wurde nicht automatisch gesendet.', row['id']))
                db.execute('DELETE FROM reply_queue WHERE id=?', (row['id'],))
                return {'invalidated': True}
            db.execute("UPDATE replies SET state='sending',receipt='' WHERE id=?", (row['id'],))
            return dict(row, source_card=card)
