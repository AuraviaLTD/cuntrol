"""Durable receipts for explicit actions, separate from answers and card status."""
import json
import time


class ActionEvents:
    def __init__(self, store):
        self.store = store
        with store.db() as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS action_events(id TEXT PRIMARY KEY, body TEXT, state TEXT, message TEXT, at REAL);
              CREATE TABLE IF NOT EXISTS action_requests(id TEXT PRIMARY KEY, event TEXT, card TEXT, revision TEXT, action TEXT);
              CREATE TABLE IF NOT EXISTS action_targets(event TEXT, card TEXT, thread TEXT, body TEXT, origin INTEGER, PRIMARY KEY(event,card));
              CREATE TABLE IF NOT EXISTS action_deliveries(event TEXT, thread TEXT, state TEXT, receipt TEXT, PRIMARY KEY(event,thread));
              CREATE TABLE IF NOT EXISTS action_retry_queue(event TEXT, thread TEXT, attempts INTEGER, next_at REAL, PRIMARY KEY(event,thread));
            ''')
            # A restart never repeats a native action or an ambiguous message dispatch.
            db.execute("UPDATE action_events SET state='unknown',message=? WHERE state='running'",
                       ('Cuntrol wurde während der Aktion neu gestartet. Das Ergebnis ist nicht bestätigt.',))
            db.execute("UPDATE action_deliveries SET state='unknown',receipt=? WHERE state='sending'",
                       ('Zustellung beim Neustart nicht bestätigt. Vor erneutem Senden die Aufgabe prüfen.',))

    def lookup(self, request_id, card_id, revision, action_id):
        with self.store.db() as db:
            row = db.execute('SELECT * FROM action_requests WHERE id=?', (request_id,)).fetchone()
            if not row:
                return None
            if (row['card'], row['revision'], row['action']) != (card_id, revision, action_id):
                raise ValueError('Diese Aktions-ID wurde bereits für eine andere Aktion verwendet.')
            event = db.execute('SELECT * FROM action_events WHERE id=?', (row['event'],)).fetchone()
            return dict(event_id=event['id'], state=event['state'], message=event['message'], at=event['at'])

    def begin(self, request_id, card, revision, action, targets, shared_event=None):
        event_id = shared_event or request_id
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not shared_event:
                body = {k: action[k] for k in ('kind', 'label')}
                body['action_id'] = action['id']
                db.execute('INSERT INTO action_events VALUES(?,?,?,?,?)',
                           (event_id, json.dumps(body, ensure_ascii=False), 'running', 'Aktion gestartet.', time.time()))
            db.execute('INSERT INTO action_requests VALUES(?,?,?,?,?)', (request_id, event_id, card['id'], revision, action['id']))
            for target, rev, origin in targets:
                context = json.dumps(dict(card_id=target['id'], title=target['title'], revision=rev), ensure_ascii=False)
                db.execute('''INSERT INTO action_targets VALUES(?,?,?,?,?) ON CONFLICT(event,card)
                    DO UPDATE SET origin=MAX(origin,excluded.origin)''',
                    (event_id, target['id'], target.get('thread_id') or '', context, int(origin)))
        return event_id

    def finish(self, event_id, state, message):
        with self.store.db() as db:
            db.execute('UPDATE action_events SET state=?,message=?,at=? WHERE id=?', (state, message, time.time(), event_id))

    def pending(self):
        with self.store.db() as db:
            rows = db.execute('''SELECT e.*,t.thread,t.body AS context,t.origin FROM action_events e
                JOIN action_targets t ON t.event=e.id
                LEFT JOIN action_deliveries d ON d.event=e.id AND d.thread=t.thread
                LEFT JOIN action_retry_queue q ON q.event=e.id AND q.thread=t.thread
                WHERE e.state!='running' AND (d.event IS NULL OR (d.state='queued' AND q.next_at<=?))
                AND (t.origin=1 OR e.state='completed') ORDER BY e.at''', (time.time(),)).fetchall()
        groups = {}
        for row in rows:
            key = (row['id'], row['thread'])
            group = groups.setdefault(key, dict(event_id=row['id'], thread=row['thread'], state=row['state'],
                message=row['message'], at=row['at'], **json.loads(row['body']), cards=[]))
            group['cards'].append(json.loads(row['context']))
        return list(groups.values())

    def claim(self, event_id, thread):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("INSERT OR IGNORE INTO action_deliveries VALUES(?,?,'sending','')", (event_id, thread)).rowcount == 1:
                return True
            queued = db.execute("SELECT 1 FROM action_deliveries d JOIN action_retry_queue q "
                                "ON q.event=d.event AND q.thread=d.thread WHERE d.event=? AND d.thread=? "
                                "AND d.state='queued' AND q.next_at<=?", (event_id, thread, time.time())).fetchone()
            if not queued:
                return False
            targets = db.execute('''SELECT t.body AS context,c.revision,c.body,a.at AS archived_at
                FROM action_targets t LEFT JOIN cards c ON c.id=t.card
                LEFT JOIN archived a ON a.card=t.card AND a.viewer='owner'
                WHERE t.event=? AND t.thread=?''', (event_id, thread)).fetchall()
            valid = bool(targets)
            for target in targets:
                try:
                    context = json.loads(target['context'])
                    card = json.loads(target['body']) if target['body'] else {}
                    valid = valid and (target['revision'] == context['revision'] and target['archived_at'] is None
                                       and card.get('thread_id') == thread and card.get('host_id', 'local') == 'local')
                except (ValueError, KeyError, TypeError, AttributeError):
                    valid = False
            if not valid:
                db.execute("UPDATE action_deliveries SET state='blocked',receipt=? WHERE event=? AND thread=?",
                           ('Eine zugehörige Karte oder ihre Zuständigkeit hat sich geändert. Das gespeicherte Ergebnis wurde nicht automatisch gesendet.',
                            event_id, thread))
                db.execute('DELETE FROM action_retry_queue WHERE event=? AND thread=?', (event_id, thread))
                return False
            return db.execute("UPDATE action_deliveries SET state='sending',receipt='' WHERE event=? AND thread=? AND state='queued' "
                              "AND EXISTS(SELECT 1 FROM action_retry_queue q WHERE q.event=? AND q.thread=? AND q.next_at<=?)",
                              (event_id, thread, event_id, thread, time.time())).rowcount == 1

    def defer(self, event_id, thread, receipt):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT attempts FROM action_retry_queue WHERE event=? AND thread=?', (event_id, thread)).fetchone()
            attempts = row['attempts'] + 1 if row else 1
            db.execute('INSERT OR REPLACE INTO action_retry_queue VALUES(?,?,?,?)',
                       (event_id, thread, attempts, time.time() + min(300, 5 * 2 ** min(attempts - 1, 6))))
            db.execute("UPDATE action_deliveries SET state='queued',receipt=? WHERE event=? AND thread=?",
                       (receipt + ' Cuntrol stellt das Ergebnis automatisch zu, sobald die Verbindung wieder verfügbar ist.', event_id, thread))

    def delivered(self, event_id, thread, state, receipt):
        with self.store.db() as db:
            db.execute('UPDATE action_deliveries SET state=?,receipt=? WHERE event=? AND thread=?', (state, receipt, event_id, thread))
            db.execute('DELETE FROM action_retry_queue WHERE event=? AND thread=?', (event_id, thread))

    def retry(self, event_id, card_id, thread):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            target = db.execute('SELECT thread FROM action_targets WHERE event=? AND card=?', (event_id, card_id)).fetchone()
            if not target or target['thread'] != thread:
                raise ValueError('Dieses Ergebnis gehört nicht zur zuständigen Aufgabe dieser Karte.')
            if not db.execute("DELETE FROM action_deliveries WHERE event=? AND thread=? AND state='blocked'", (event_id, thread)).rowcount:
                raise ValueError('Nur eine sicher nicht zugestellte Rückmeldung kann erneut gesendet werden.')

    def snapshot(self):
        with self.store.db() as db:
            rows = db.execute('''SELECT e.*,t.card,t.origin,d.state AS delivery_state,d.receipt AS delivery_receipt
                FROM action_events e JOIN action_targets t ON t.event=e.id
                LEFT JOIN action_deliveries d ON d.event=e.id AND d.thread=t.thread ORDER BY e.at DESC''').fetchall()
        result = {}
        for row in rows:
            # Shared dependents only see a confirmed successful unlock, not someone else's dialog.
            if not row['origin'] and row['state'] != 'completed':
                continue
            items = result.setdefault(row['card'], [])
            if len(items) < 5:
                items.append(dict(event_id=row['id'], state=row['state'], message=row['message'], at=row['at'],
                    delivery_state=row['delivery_state'] or ('awaiting_result' if row['state']=='running' else 'pending'),
                    delivery_receipt=row['delivery_receipt'] or '', **json.loads(row['body'])))
        return result
