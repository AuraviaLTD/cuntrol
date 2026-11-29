"""Take bot messages out of Telegram once they are answered or no longer current.

The same question can reach Veit and the group members on several channels: a
Cuntrol card, the app, Paperclip and the Telegram group itself. Once it is
answered anywhere, or a status message is overtaken, the bot's copy in the group
is clutter and can mislead. This sweep reads obsolescence from the source of
truth (outbox receipts, job states, the Paperclip conversation issue, the panel
maintainer). Only positive evidence removes a message; a failed read changes
nothing.

Removal ladder: unpin if pinned, then deleteMessage. A plain message older
than Telegram's 48-hour delete window is left as it is without any call, so
collaborators keep their history. When Telegram refuses for good (HTTP
400/403), a panel is edited to one line without buttons. A transient error
ends the pass and the message is tried again later.

The outbox `state` stays 'sent': settlement and the guard read it as the
delivery receipt. The sweep records its outcome in `cleared` instead.
Final answers, files, hand-offs, completion reports and rows with an unknown
send state are never touched.
"""
import json
import sys
import time
from contextlib import closing

TERMINAL_JOBS = ('completed', 'held', 'failed')
PENDING_SEND = ('queued', 'sending', 'edit_queued', 'editing', 'replacing')
INTERIM = ('running', 'waiting')
STUB = '☑ Closed: answered or no longer current. Open items are in Cuntrol.'
RATE_NOTICE_AGE = 3600
PAPERCLIP_RECHECK = 60
BACKFILL_RETRY = 600
PAPERCLIP_BUDGET = 5  # seconds of Paperclip reads per pass; the sweep runs in the worker loop
PASS_LIMIT = 3
DELETE_WINDOW = 47 * 3600  # Bot API deletes only messages younger than 48 hours.
TRANSPORT_MARKER = '[cuntrol-telegram:'  # a group message handed to the owner, not an answer


def ensure_schema(db):
    columns = {row[1] for row in db.execute('PRAGMA table_info(cuntrol_telegram_outbox)')}
    for name, kind in (('cleared', 'TEXT'), ('cleared_at', 'REAL'), ('reply_state', 'TEXT')):
        if name not in columns:
            db.execute('ALTER TABLE cuntrol_telegram_outbox ADD COLUMN ' + name + ' ' + kind)


def _definitive(exc):
    """Telegram refused for good. 400: too old, already gone or not modified;
    403: the bot left the chat. Recognised by name and code, not by class: the
    worker runs as `python -m cuntrol.telegram_runtime`, so its BotAPI raises
    `__main__.BotError`, a different class than `cuntrol.telegram_runtime.BotError`."""
    if type(exc).__name__ != 'BotError' or getattr(exc, 'code', 0) not in (400, 403):
        if type(exc).__name__ == 'BotError':
            # No content, only what failed (same shape as report_bot_error).
            print(f"Cuntrol Telegram cleanup method={getattr(exc, 'method', 'unknown')} "
                  f"code={getattr(exc, 'code', 0)} category={getattr(exc, 'category', 'api')}", file=sys.stderr)
        return False
    return True


def retire(api, chat_id, message_id, *, pinned=False, stub=False):
    """Remove one bot message. Returns 'deleted', 'stubbed', 'kept' (Telegram
    refuses and it is a plain message), 'gone' (refused and not editable) or
    None when the outcome is unknown and the message should be tried again."""
    target = {'chat_id': chat_id, 'message_id': message_id}
    if pinned:
        try:
            api.call('unpinChatMessage', dict(target))
        except Exception as exc:
            if not _definitive(exc):
                return None
    try:
        return 'deleted' if api.call('deleteMessage', dict(target)) is True else None
    except Exception as exc:
        if not _definitive(exc):
            return None
    if not stub:
        return 'kept'
    try:
        result = api.call('editMessageText', dict(target, text=STUB, reply_markup={'inline_keyboard': []}))
    except Exception as exc:
        return 'gone' if _definitive(exc) else None
    exact = (isinstance(result, dict) and result.get('message_id') == message_id
             and (result.get('chat') or {}).get('id') == chat_id)
    return 'stubbed' if exact else None


# -- evidence --------------------------------------------------------------

def _parts(row_id):
    """conversation:<action>:<comment>:<n> -> (action, comment)."""
    pieces = row_id.split(':')
    return (pieces[1], pieces[2]) if len(pieces) == 4 else (None, None)


def _later_sent(db, prefix, row, other_than=None):
    """A row under `prefix` reached the chat after `row`; parts of the same
    reply (`other_than` prefix) do not count as a later reply."""
    other_than = other_than or row['id']
    return db.execute('''SELECT 1 FROM cuntrol_telegram_outbox WHERE substr(id,1,?)=? AND substr(id,1,?)!=?
        AND state='sent' AND message_id IS NOT NULL AND sent_at>? LIMIT 1''',
        (len(prefix), prefix, len(other_than), other_than, row['sent_at'] or 0)).fetchone() is not None


def _progress(db):
    rows = db.execute('''SELECT o.* FROM cuntrol_telegram_outbox o
        JOIN cuntrol_telegram_jobs j ON o.id='progress:'||j.update_id
        WHERE o.state='sent' AND o.cleared IS NULL AND o.message_id IS NOT NULL
          AND COALESCE(o.progress_stage,'')!='replied' AND j.state IN (?,?,?)''', TERMINAL_JOBS).fetchall()
    for row in rows:
        update_id = row['id'].split(':', 1)[1]
        # A queued first result still replaces this very message.
        if db.execute('SELECT 1 FROM cuntrol_telegram_outbox WHERE substr(id,1,?)=? AND state IN (?,?,?,?,?)',
                      (len('result:' + update_id), 'result:' + update_id, *PENDING_SEND)).fetchone():
            continue
        yield row, 'progress_finished'


def _acks(db):
    """'Your message reached the project owner. The reply will appear here.'"""
    rows = db.execute('''SELECT o.*, a.id AS action_id FROM cuntrol_telegram_outbox o
        JOIN cuntrol_telegram_jobs j ON o.id='result:'||j.update_id
        JOIN cuntrol_telegram_actions a ON a.group_id=j.group_id AND a.chat_id=j.chat_id AND a.message_id=j.message_id
        WHERE o.state='sent' AND o.cleared IS NULL AND o.message_id IS NOT NULL
          AND j.outcome LIKE 'owner\\_%' ESCAPE '\\' ''').fetchall()
    for row in rows:
        for prefix in ('conversation:', 'action:'):
            if _later_sent(db, prefix + row['action_id'] + ':', row):
                yield row, 'ack_answered'
                break


def _status_labels(db):
    for row in db.execute('''SELECT * FROM cuntrol_telegram_outbox WHERE id LIKE 'action:%'
            AND state='sent' AND cleared IS NULL AND message_id IS NOT NULL''').fetchall():
        action_id = row['id'].split(':')[1]
        if _later_sent(db, 'action:' + action_id + ':', row) or _later_sent(db, 'conversation:' + action_id + ':', row):
            yield row, 'status_superseded'


def _rate_notices(db, now):
    for row in db.execute('''SELECT * FROM cuntrol_telegram_outbox WHERE id LIKE 'rate:%'
            AND state='sent' AND cleared IS NULL AND message_id IS NOT NULL AND sent_at<?''',
            (now - RATE_NOTICE_AGE,)).fetchall():
        yield row, 'rate_notice_expired'


def _conversation_rows(db):
    return db.execute('''SELECT o.*, a.issue_id, a.created AS action_created, a.sender_id AS action_sender
        FROM cuntrol_telegram_outbox o
        JOIN cuntrol_telegram_actions a ON substr(o.id,1,length('conversation:'||a.id||':'))='conversation:'||a.id||':'
        WHERE o.id LIKE 'conversation:%' AND o.state='sent' AND o.cleared IS NULL
          AND o.message_id IS NOT NULL''').fetchall()


def _conversation(db, rows, paperclip):
    """Interim replies and questions of the project owner in a brokered group.

    Superseded (running or waiting): a later reply of the same request, or a
    reply to a newer request of the same person in the same conversation,
    reached the group. Another member's request does not answer this one.
    Answered (waiting): Cuntrol delivered a card answer to the issue after the
    question (its receipt is that comment), or the conversation issue is closed.
    Other board comments do not count: coordination notes, handed-over group
    messages and Paperclip answers all write as local-board. A Paperclip answer
    is still covered by the owner's follow-up reply.
    """
    for row in rows:
        if row['reply_state'] not in INTERIM:
            continue
        action_id, comment_id = _parts(row['id'])
        prefix = 'conversation:' + action_id + ':'
        if _later_sent(db, prefix, row, other_than=prefix + comment_id + ':'):
            yield row, 'superseded'
            continue
        newer = db.execute('''SELECT 1 FROM cuntrol_telegram_actions a WHERE a.issue_id=? AND a.created>?
            AND a.sender_id=? AND EXISTS (SELECT 1 FROM cuntrol_telegram_outbox o WHERE substr(o.id,1,length('conversation:'||a.id||':'))
                        ='conversation:'||a.id||':' AND o.state='sent' AND o.message_id IS NOT NULL
                        AND o.sent_at>?) LIMIT 1''',
            (row['issue_id'], row['action_created'], row['action_sender'], row['sent_at'] or 0)).fetchone()
        if newer:
            yield row, 'superseded'
            continue
        if row['reply_state'] != 'waiting' or not row['issue_id']:
            continue
        facts = paperclip(row['issue_id'])
        if not facts:
            continue
        if facts['status'] in ('done', 'cancelled'):
            yield row, 'issue_closed'
            continue
        asked = facts['comments'].get(comment_id)
        if asked and any(at > asked for at in facts['cuntrol_answers']):
            yield row, 'answered_in_cuntrol'


def _panels(runtime, db):
    from .telegram_panel import init
    init(db)
    bridge = runtime.codex_bridge
    for row in db.execute('''SELECT * FROM cuntrol_telegram_panel WHERE state='sent'
            AND message_id IS NOT NULL''').fetchall():
        group = runtime.store.get(row['group_id'])
        maintained = (bridge is not None and bridge.group_id == row['group_id'] and group
                      and group.get('active_profile') == 'fanclave_codex_thread')
        if not maintained:
            yield row, 'panel_orphaned'


# -- Paperclip reads -------------------------------------------------------

def _paperclip_due(runtime):
    """False once this pass has spent its Paperclip time (a slow Paperclip
    must not hold up Telegram jobs). No deadline: the dry run reads all."""
    deadline = getattr(runtime, '_cleanup_deadline', None)
    return deadline is None or time.monotonic() < deadline


class PaperclipFacts:
    """Read-only, cached per pass and re-read at most once a minute per issue."""

    def __init__(self, runtime, now):
        self.runtime, self.now = runtime, now
        self.cache = getattr(runtime, '_cleanup_paperclip', None)
        if self.cache is None:
            self.cache = runtime._cleanup_paperclip = {}

    def cuntrol_receipts(self, comment_ids):
        """Comment ids Cuntrol delivered as card answers (replies.receipt)."""
        if not comment_ids:
            return set()
        import sqlite3
        path = self.runtime.state / 'cuntrol.sqlite3'
        try:
            with closing(sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)) as db:
                marks = ','.join('?' * len(comment_ids))
                return {r[0] for r in db.execute("SELECT receipt FROM replies WHERE state='delivered' "
                                                  'AND receipt IN (' + marks + ')', comment_ids)}
        except sqlite3.Error:
            return set()  # unreadable: no evidence

    def __call__(self, issue_id):
        cached = self.cache.get(issue_id)
        if cached and self.now - cached[0] < PAPERCLIP_RECHECK:
            return cached[1]
        transport = self.runtime.broker.transport if self.runtime.broker else None
        if not transport or not _paperclip_due(self.runtime):
            return None  # not read: no change this pass
        facts = None
        if transport:
            try:
                issue = transport('GET', '/issues/' + issue_id)
                comments = transport('GET', '/issues/' + issue_id + '/comments')
                if isinstance(issue, dict) and isinstance(comments, list) and issue.get('status'):
                    people = {c.get('id'): c.get('createdAt') or '' for c in comments
                              if isinstance(c.get('id'), str) and not c.get('authorAgentId') and c.get('authorUserId')
                              and not str(c.get('body') or '').lstrip().startswith(TRANSPORT_MARKER)}
                    delivered = self.cuntrol_receipts(list(people))
                    facts = {'status': issue['status'],
                             'comments': {c.get('id'): c.get('createdAt') or '' for c in comments},
                             'cuntrol_answers': [at for cid, at in people.items() if cid in delivered]}
            except Exception:
                facts = None
        self.cache[issue_id] = (self.now, facts)
        return facts


def backfill_reply_states(runtime, db, limit=1, now=None):
    """Rows queued before reply_state existed: read each request's replies once.
    A request whose read fails is tried again after BACKFILL_RETRY seconds."""
    from .telegram_conversation import inspect
    now = time.time() if now is None else now
    tried = getattr(runtime, '_cleanup_backfill', None)
    if tried is None:
        tried = runtime._cleanup_backfill = {}
    rows = db.execute('''SELECT o.id, a.id AS action_id, a.issue_id, a.action, a.group_id
        FROM cuntrol_telegram_outbox o JOIN cuntrol_telegram_actions a
          ON substr(o.id,1,length('conversation:'||a.id||':'))='conversation:'||a.id||':'
        WHERE o.id LIKE 'conversation:%' AND o.reply_state IS NULL AND o.state='sent'
          AND a.issue_id IS NOT NULL''').fetchall()
    actions = {}
    for row in rows:
        actions.setdefault(row['action_id'], row)
    filled = 0
    due = [(a, r) for a, r in actions.items() if now - tried.get(a, 0) >= BACKFILL_RETRY]
    for action_id, row in due[:limit]:
        if not _paperclip_due(runtime):
            break
        tried[action_id] = now
        group = runtime.store.get(row['group_id'])
        broker = runtime.brokers.get(group.get('active_profile')) if group else None
        if not broker:
            continue
        try:
            _, replies = inspect(broker, row['issue_id'], action_id, json.loads(row['action']))
        except Exception:
            continue
        states = {reply['id']: reply['state'] for reply in replies}
        for item in db.execute("SELECT id FROM cuntrol_telegram_outbox WHERE substr(id,1,?)=? AND reply_state IS NULL",
                               (len('conversation:' + action_id + ':'), 'conversation:' + action_id + ':')).fetchall():
            db.execute('UPDATE cuntrol_telegram_outbox SET reply_state=? WHERE id=? AND reply_state IS NULL',
                       (states.get(_parts(item['id'])[1], 'unknown'), item['id']))
        filled += 1
    db.commit()
    return filled


def candidates(runtime, now=None):
    """Everything that is obsolete now, with its reason; reads only."""
    now = time.time() if now is None else now
    paperclip = PaperclipFacts(runtime, now)
    found = []
    with closing(runtime._db()) as db:
        ensure_schema(db)
        for row, reason in _progress(db):
            found.append(('outbox', row, reason, False))
        for row, reason in _acks(db):
            found.append(('outbox', row, reason, False))
        for row, reason in _status_labels(db):
            found.append(('outbox', row, reason, False))
        for row, reason in _rate_notices(db, now):
            found.append(('outbox', row, reason, False))
        for row, reason in _conversation(db, _conversation_rows(db), paperclip):
            found.append(('outbox', row, reason, False))
        for row, reason in _panels(runtime, db):
            found.append(('panel', row, reason, True))
    result, seen = [], set()
    for kind, row, reason, stub in found:
        key = (kind, row['id'] if kind == 'outbox' else row['group_id'] + ':' + row['slot'])
        if key in seen:
            continue
        seen.add(key)
        group = runtime.store.get(row['group_id'])
        # Only the chat the group is bound to now; never a migrated or foreign chat.
        if not group or group.get('telegram_chat_id') != row['chat_id']:
            continue
        result.append({'kind': kind, 'key': key[1], 'group_id': row['group_id'], 'chat_id': row['chat_id'],
                       'message_id': row['message_id'], 'sent_at': row['sent_at'], 'reason': reason,
                       'pinned': bool(kind == 'panel' and row['pinned']), 'stub': stub,
                       'slot': row['slot'] if kind == 'panel' else None})
    # Newest first: Telegram deletes only for 48 hours, older ones rarely succeed.
    result.sort(key=lambda item: item['sent_at'] or 0, reverse=True)
    return result


def sweep(runtime, api, now=None, limit=PASS_LIMIT):
    """One pass: remove up to `limit` obsolete messages through Telegram (old
    plain messages are only marked kept, without a call). Returns the outcomes."""
    now = time.time() if now is None else now
    runtime._cleanup_deadline = time.monotonic() + PAPERCLIP_BUDGET
    with closing(runtime._db()) as db:
        ensure_schema(db)
        # The worker is the only sweeper; a 'retiring' row is from an interrupted pass.
        db.execute("UPDATE cuntrol_telegram_outbox SET cleared=NULL WHERE cleared='retiring'")
        db.commit()
        backfill_reply_states(runtime, db, now=now)
    done, calls = [], 0
    for item in candidates(runtime, now):
        local = not item['stub'] and now - (item['sent_at'] or 0) >= DELETE_WINDOW
        if not local and calls >= limit:
            continue
        with closing(runtime._db()) as db:
            if item['kind'] == 'outbox':
                claimed = db.execute('''UPDATE cuntrol_telegram_outbox SET cleared='retiring'
                    WHERE id=? AND state='sent' AND cleared IS NULL''', (item['key'],)).rowcount
            else:
                claimed = db.execute('''UPDATE cuntrol_telegram_panel SET state='retiring'
                    WHERE group_id=? AND slot=? AND state='sent' AND message_id=?''',
                    (item['group_id'], item['slot'], item['message_id'])).rowcount
            db.commit()
        if not claimed:
            continue
        if local:
            outcome = 'kept'  # history; Telegram would refuse the delete anyway
        else:
            calls += 1
            outcome = retire(api, item['chat_id'], item['message_id'], pinned=item['pinned'], stub=item['stub'])
        with closing(runtime._db()) as db:
            if item['kind'] == 'outbox':
                db.execute("UPDATE cuntrol_telegram_outbox SET cleared=?,cleared_at=? WHERE id=? AND cleared='retiring'",
                           (outcome, now if outcome else None, item['key']))
            elif outcome:
                # Same as the panel maintainer does after removing its message.
                db.execute("DELETE FROM cuntrol_telegram_panel WHERE group_id=? AND slot=? AND state='retiring'",
                           (item['group_id'], item['slot']))
            else:
                db.execute("UPDATE cuntrol_telegram_panel SET state='sent' WHERE group_id=? AND slot=? AND state='retiring'",
                           (item['group_id'], item['slot']))
            db.commit()
        done.append(dict(item, outcome=outcome))
        if outcome is None:
            break  # Telegram is slow or rate limiting: next pass.
    return done


def main():
    """Dry run: list what the worker's sweep would take out of Telegram now.
    Works on a private copy of the Telegram database; sends nothing."""
    import argparse
    import sqlite3
    import tempfile
    from pathlib import Path
    from .telegram_groups import TelegramGroupStore
    from .telegram_runtime import GroupRuntime, configured_codex_bridge
    from .telegram_broker import EnchantBroker
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())['telegram']
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / 'telegram-groups.sqlite3'
        with closing(sqlite3.connect(f"file:{args.state / 'telegram-groups.sqlite3'}?mode=ro", uri=True)) as live, \
                closing(sqlite3.connect(copy)) as target:
            live.backup(target)
        store = TelegramGroupStore(copy, config['owner_id'])
        runtime = GroupRuntime(store, Path(temp), config['bot_username'], config['bot_id'], config['owner_id'],
                               broker=EnchantBroker(), codex_bridge=configured_codex_bridge(config))
        now = time.time()
        with closing(runtime._db()) as db:
            backfill_reply_states(runtime, db, limit=1000, now=now)
        for item in candidates(runtime, now):
            age = (now - item['sent_at']) / 3600 if item['sent_at'] else float('nan')
            print(f"{item['chat_id']} message {item['message_id']} · {item['reason']} · {item['key'][:60]} · "
                  f"{age:.0f} h old" + (' · pinned' if item['pinned'] else ''))


if __name__ == '__main__':
    main()
