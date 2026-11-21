"""Three editable FanClave Telegram panels backed by team-safe Cuntrol cards."""
import argparse
import hashlib
import json
import sqlite3
import time
import uuid
import urllib.request
import urllib.error
from contextlib import closing
from pathlib import Path

from .telegram_groups import TelegramGroupStore
from .telegram_runtime import BotAPI, GroupRuntime, configured_codex_bridge
from .telegram_status import recent_commentary
from .telegram_runner import SECRET

SLOTS = ('blockers', 'decisions', 'latest')
MAX_AGE = 24 * 3600  # Rotate while the bot can still delete its own messages.


def choice_reply_id(callback_data):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'cuntrol-telegram-choice:' + callback_data))


def selected_answers(db, state, group_id, since):
    """Read the displayed selection's current receipt without dispatching it."""
    rows = [dict(row) for row in db.execute('''SELECT * FROM cuntrol_telegram_panel_delivery
        WHERE group_id=? AND at>? ORDER BY at DESC LIMIT 6''', (group_id, since))]
    if not rows:
        return rows
    path = (Path(state) / 'cuntrol.sqlite3').resolve()
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as replies:
            for row in rows:
                receipt = replies.execute('''SELECT state FROM replies
                    WHERE id=? AND card=? AND revision=? AND body=?''',
                    (choice_reply_id(row['callback_data']), row['card_id'], row['revision'], row['choice'])).fetchone()
                if receipt:
                    row['state'] = receipt[0]
    except sqlite3.Error:
        pass  # Keep the last known state when Cuntrol cannot be read.
    return rows


def init(db):
    db.executescript('''
      CREATE TABLE IF NOT EXISTS cuntrol_telegram_panel(
        slot TEXT PRIMARY KEY,group_id TEXT NOT NULL,revision INTEGER NOT NULL,
        chat_id INTEGER NOT NULL,message_id INTEGER,state TEXT NOT NULL,
        content_hash TEXT NOT NULL,sent_at REAL NOT NULL,pinned INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE IF NOT EXISTS cuntrol_telegram_panel_meta(
        group_id TEXT PRIMARY KEY,last_human_id INTEGER NOT NULL DEFAULT 0,
        last_pin_check REAL NOT NULL DEFAULT 0);
      CREATE TABLE IF NOT EXISTS cuntrol_telegram_panel_choices(
        callback_data TEXT PRIMARY KEY,card_id TEXT NOT NULL,revision TEXT NOT NULL,
        choice TEXT NOT NULL,answered_at REAL);
      CREATE TABLE IF NOT EXISTS cuntrol_telegram_panel_delivery(
        callback_data TEXT PRIMARY KEY,group_id TEXT NOT NULL,card_id TEXT NOT NULL,
        revision TEXT NOT NULL,choice TEXT NOT NULL,state TEXT NOT NULL,at REAL NOT NULL);
    ''')
    if 'pinned' not in {r[1] for r in db.execute('PRAGMA table_info(cuntrol_telegram_panel)')}:
        db.execute('ALTER TABLE cuntrol_telegram_panel ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0')
    if 'last_pin_check' not in {r[1] for r in db.execute('PRAGMA table_info(cuntrol_telegram_panel_meta)')}:
        db.execute('ALTER TABLE cuntrol_telegram_panel_meta ADD COLUMN last_pin_check REAL NOT NULL DEFAULT 0')
    if 'card_title' not in {r[1] for r in db.execute('PRAGMA table_info(cuntrol_telegram_panel_delivery)')}:
        db.execute("ALTER TABLE cuntrol_telegram_panel_delivery ADD COLUMN card_title TEXT NOT NULL DEFAULT ''")


def note_human(runtime, group, message):
    """Mark only received messages from provider-bound people in this exact group."""
    chat = message.get('chat') or {}
    sender = message.get('from') or {}
    message_id = message.get('message_id')
    content_fields = ('text', 'caption', 'photo', 'video', 'document', 'voice',
                      'audio', 'sticker', 'animation', 'poll', 'contact', 'location')
    if (chat.get('id') != group.get('telegram_chat_id') or type(message_id) is not int
            or message_id <= 0 or type(sender.get('id')) is not int or sender.get('is_bot') is True
            or sender['id'] not in (group.get('provider_verification') or {}).get('bound_member_ids', [])
            or not any(message.get(field) for field in content_fields)):
        return False
    with closing(runtime._db()) as db:
        init(db)
        db.execute('''INSERT INTO cuntrol_telegram_panel_meta(group_id,last_human_id) VALUES(?,?)
            ON CONFLICT(group_id) DO UPDATE SET last_human_id=MAX(last_human_id,excluded.last_human_id)''',
            (group['id'], message_id))
        db.commit()
    return True


def team_cards(state, thread_id, scope='task', include_done=False):
    path = Path(state) / 'cuntrol.sqlite3'
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        rows = db.execute('''SELECT c.body,c.revision,c.updated,EXISTS (
            SELECT 1 FROM replies r WHERE r.card=c.id AND r.revision=c.revision
                AND r.state IN ('sending','queued','unknown','delivered'))
            FROM cards c LEFT JOIN archived a
            ON a.card=c.id AND a.viewer='owner' WHERE a.card IS NULL''').fetchall()
    cards = []
    for body, revision, updated, submitted in rows:
        try:
            card = json.loads(body)
        except ValueError:
            continue
        if (card.get('visibility') != 'team' or str(card.get('project', '')).casefold() != 'fanclave'
                or (card.get('status') == 'Done' and not include_done)
                or (scope == 'task' and card.get('thread_id') != thread_id)):
            continue
        card['revision'] = revision
        card['record_updated'] = updated
        card['answer_submitted'] = bool(submitted)
        cards.append(card)
    return cards


def short(value, limit):
    text = ' '.join(str(value or '').split())
    return text[:limit - 1] + '…' if len(text) > limit else text


def panel_content(cards, commentary, answered=()):
    latest = commentary[-1][2] if commentary else 'No recent Codex message.'
    blockers = [c for c in cards if c.get('status') == 'BLOCKER'][:8]
    blocker_lines = ['BLOCKERS']
    for card in blockers:
        blocker_lines.append('• ' + short(card.get('title'), 110))
        if card.get('waiting_on'):
            blocker_lines.append('  Waiting on: ' + short(card['waiting_on'], 180))
    if not blockers:
        # A current, explicit Codex blocker is useful even before its card is
        # written. Do not infer one from tool logs or older project history.
        if any(term in latest.casefold() for term in ('blocked', 'cannot', 'failed', 'waiting for access')):
            blocker_lines.append('• From Codex: ' + short(latest, 320))
        else:
            blocker_lines.append('No current FanClave blocker recorded.')
    decisions = [c for c in cards if c.get('needs_owner') is True and c.get('choices') and not c.get('answer_submitted')
                 and (c.get('id'), c.get('revision')) not in answered][:6]
    decision_lines = ['DECISIONS']
    buttons = []
    mappings = []
    for number, card in enumerate(decisions, 1):
        decision_lines.append(f'{number}. ' + short(card.get('title'), 110))
        detail = card.get('waiting_on') or card.get('next') or ''
        if detail:
            decision_lines.append('   ' + short(detail, 240))
        row = []
        for index, choice in enumerate(card['choices'][:4]):
            if not isinstance(choice, str) or not choice.strip():
                continue
            callback = 'd:' + hashlib.sha256((card['id'] + ':' + card['revision'] + ':' + str(index)).encode()).hexdigest()[:28]
            row.append({'text': f'{number}: ' + short(choice, 42), 'callback_data': callback})
            mappings.append((callback, card['id'], card['revision'], choice))
        if row:
            buttons.append(row)
    if not decisions:
        decision_lines.append('No open FanClave decision recorded.')
    return {
        'blockers': ('\n'.join(blocker_lines)[:3900], None),
        'decisions': ('\n'.join(decision_lines)[:3900], {'inline_keyboard': buttons} if buttons else None),
        'latest': ('LATEST CODEX MESSAGE\n' + short(latest, 3500), None),
    }, mappings


def _exact_message(result, chat_id, bot_id):
    return (isinstance(result, dict) and type(result.get('message_id')) is int
            and result.get('chat', {}).get('id') == chat_id
            and result.get('from', {}).get('id') == bot_id)


def sync_pins(runtime, api, group, force=False):
    """Silently pin the two navigational panels only with confirmed bot rights."""
    with closing(runtime._db()) as db:
        init(db)
        pending = db.execute('''SELECT slot,message_id FROM cuntrol_telegram_panel
            WHERE group_id=? AND slot IN ('blockers','decisions') AND state='sent'
            AND pinned=0 ORDER BY slot''', (group['id'],)).fetchall()
        meta = db.execute('SELECT last_pin_check FROM cuntrol_telegram_panel_meta WHERE group_id=?',
                          (group['id'],)).fetchone()
        if not pending or (not force and meta and time.time() - meta['last_pin_check'] < 60):
            return 'unchanged'
        db.execute('''INSERT INTO cuntrol_telegram_panel_meta(group_id,last_pin_check) VALUES(?,?)
            ON CONFLICT(group_id) DO UPDATE SET last_pin_check=excluded.last_pin_check''',
            (group['id'], time.time()))
        db.commit()
    member = api.call('getChatMember', {'chat_id': group['telegram_chat_id'], 'user_id': runtime.bot_id})
    if (not isinstance(member, dict) or member.get('user', {}).get('id') != runtime.bot_id
            or member.get('status') not in ('administrator', 'creator')
            or member.get('can_pin_messages') is not True):
        return 'no_pin_rights'
    for row in pending:
        if api.call('pinChatMessage', {'chat_id': group['telegram_chat_id'],
                                     'message_id': row['message_id'],
                                     'disable_notification': True}) is not True:
            return 'pin_unknown'
        with closing(runtime._db()) as db:
            db.execute('''UPDATE cuntrol_telegram_panel SET pinned=1
                WHERE slot=? AND group_id=? AND message_id=?''',
                (row['slot'], group['id'], row['message_id']))
            db.commit()
    return 'pinned'


def deliver_choices(state, port=18882):
    """Use Cuntrol's existing revision/owner-checked reply path for every card."""
    db_path = Path(state) / 'telegram-groups.sqlite3'
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        init(db)
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT * FROM cuntrol_telegram_panel_delivery WHERE state='queued' ORDER BY at LIMIT 1").fetchone()
        if row:
            db.execute("UPDATE cuntrol_telegram_panel_delivery SET state='sending' WHERE callback_data=?", (row['callback_data'],))
        db.commit()
    if not row:
        return 'idle'
    # Cuntrol's local session and CSRF belong to this service account. Never
    # expose them in Telegram messages, panel state, or exception text.
    origin = f'http://127.0.0.1:{port}'
    try:
        session = (Path(state) / 'session-key').read_text().strip()
        headers = {'Cookie': 'cuntrol=' + session}
        request = urllib.request.Request(origin + '/api/snapshot', headers=headers)
        with urllib.request.urlopen(request, timeout=10) as response:
            snapshot = json.load(response)
        card = next((c for c in snapshot.get('cards', []) if c.get('id') == row['card_id']), None)
        if (not card or card.get('archived') or card.get('revision') != row['revision']
                or card.get('visibility') != 'team' or str(card.get('project', '')).casefold() != 'fanclave'
                or card.get('needs_owner') is not True or row['choice'] not in card.get('choices', [])):
            outcome = 'stale'
        else:
            reply_id = choice_reply_id(row['callback_data'])
            body = {'id': reply_id, 'card': row['card_id'], 'revision': row['revision'],
                    'text': row['choice']}
            request = urllib.request.Request(origin + '/api/reply',
                data=json.dumps(body, ensure_ascii=False).encode(), method='POST',
                headers={**headers, 'Origin': origin, 'Content-Type': 'application/json',
                         'X-Cuntrol-CSRF': snapshot['csrf']})
            with urllib.request.urlopen(request, timeout=30) as response:
                if response.status != 200:
                    raise OSError('Cuntrol did not accept the decision.')
                json.load(response)
            # A 200 acknowledges storage, not necessarily Codex delivery.
            with closing(sqlite3.connect(Path(state) / 'cuntrol.sqlite3')) as db:
                reply = db.execute('SELECT state FROM replies WHERE id=?', (reply_id,)).fetchone()
            outcome = reply[0] if reply else 'unknown'
    except urllib.error.HTTPError as exc:
        outcome = 'blocked' if exc.code in (400, 403, 404, 409) else 'unknown'
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        # A lost reply after dispatch is ambiguous; never retry it blindly.
        outcome = 'unknown'
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("UPDATE cuntrol_telegram_panel_delivery SET state=? WHERE callback_data=? AND state='sending'",
                   (outcome, row['callback_data']))
        db.commit()
    return outcome


def run_once(config, state, api=None):
    bridge = configured_codex_bridge(config)
    if not bridge:
        return 'disabled'
    store = TelegramGroupStore(Path(state) / 'telegram-groups.sqlite3', config['owner_id'])
    runtime = GroupRuntime(store, state, config['bot_username'], config['bot_id'], config['owner_id'],
                           codex_bridge=bridge)
    group = store.get(bridge.group_id)
    if not group or group.get('active_profile') != 'fanclave_codex_thread':
        return 'inactive'
    row = {'group_id': group['id'], 'revision': group['revision'],
           'chat_id': group['telegram_chat_id'], 'sender_id': None, 'message_id': 0}
    if not runtime._authorized(row) or not group['capabilities'].get('proactive_messages'):
        return 'inactive'
    scope = config.get('panel_scope', 'project')
    if scope not in ('task', 'project'):
        return 'invalid_scope'
    cards = team_cards(state, bridge.thread_id, scope)
    commentary = recent_commentary(bridge.rollout_path, max_age=7 * 86400, include_final=True)
    with closing(runtime._db()) as db:
        init(db)
        rows = {r['slot']: r for r in db.execute('SELECT * FROM cuntrol_telegram_panel WHERE group_id=?', (group['id'],))}
        human = db.execute('SELECT last_human_id FROM cuntrol_telegram_panel_meta WHERE group_id=?',
                           (group['id'],)).fetchone()
        answered = {(r['card_id'], r['revision']) for r in db.execute('''SELECT card_id,revision FROM cuntrol_telegram_panel_delivery
            WHERE group_id=?''', (group['id'],))}
    desired, mappings = panel_content(cards, commentary, answered)
    if any(SECRET.search(text) for text, _ in desired.values()):
        return 'unsafe_content'
    rotate = bool(rows) and (any(r['revision'] != group['revision'] or time.time() - r['sent_at'] >= MAX_AGE
                                 for r in rows.values())
                             or bool(human and max((r['message_id'] or 0 for r in rows.values()), default=0)
                                     < human['last_human_id']))
    changed = rotate or any(slot not in rows or rows[slot]['content_hash'] != hashlib.sha256(
        json.dumps(desired[slot], sort_keys=True, ensure_ascii=False).encode()).hexdigest() for slot in SLOTS)
    api = api or BotAPI(config['token_file'])
    if not changed:
        return 'pinned' if sync_pins(runtime, api, group) == 'pinned' else 'unchanged'
    if not runtime._revalidate(api, group):
        return 'inactive'
    if not rows:
        # Retire the old periodic summaries when the live panel first appears.
        with closing(runtime._db()) as db:
            old_summaries = db.execute('''SELECT id,message_id FROM cuntrol_telegram_outbox
                WHERE group_id=? AND id LIKE 'status:%' AND state='sent' AND message_id IS NOT NULL''',
                (group['id'],)).fetchall()
        for old_summary in old_summaries:
            if api.call('deleteMessage', {'chat_id': group['telegram_chat_id'],
                                         'message_id': old_summary['message_id']}) is not True:
                return 'delete_unknown'
            with closing(runtime._db()) as db:
                db.execute("UPDATE cuntrol_telegram_outbox SET state='retired' WHERE id=?", (old_summary['id'],))
                db.commit()
    if rotate:
        for slot in reversed(SLOTS):
            old = rows.get(slot)
            if not old or old['state'] != 'sent':
                continue
            if api.call('deleteMessage', {'chat_id': group['telegram_chat_id'], 'message_id': old['message_id']}) is not True:
                return 'delete_unknown'
            with closing(runtime._db()) as db:
                db.execute('DELETE FROM cuntrol_telegram_panel WHERE slot=? AND message_id=?', (slot, old['message_id']))
                db.commit()
        rows = {}
    for slot in SLOTS:
        content, markup = desired[slot]
        digest = hashlib.sha256(json.dumps(desired[slot], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        old = rows.get(slot)
        if old and old['content_hash'] == digest:
            continue
        params = {'chat_id': group['telegram_chat_id'], 'text': content}
        if markup:
            params['reply_markup'] = markup
        if old and old['state'] == 'sent':
            params['message_id'] = old['message_id']
            result = api.call('editMessageText', params)
            if not _exact_message(result, group['telegram_chat_id'], config['bot_id']):
                return 'edit_unknown'
            message_id, sent_at = old['message_id'], old['sent_at']
        else:
            result = api.call('sendMessage', params)
            if not _exact_message(result, group['telegram_chat_id'], config['bot_id']):
                return 'send_unknown'
            message_id, sent_at = result['message_id'], time.time()
        with closing(runtime._db()) as db:
            db.execute('''INSERT OR REPLACE INTO cuntrol_telegram_panel
                (slot,group_id,revision,chat_id,message_id,state,content_hash,sent_at,pinned)
                VALUES(?,?,?,?,?,?,?,?,?)''', (slot, group['id'], group['revision'],
                group['telegram_chat_id'], message_id, 'sent', digest, sent_at,
                old['pinned'] if old and old['message_id'] == message_id else 0))
            db.commit()
    with closing(runtime._db()) as db:
        db.execute('DELETE FROM cuntrol_telegram_panel_choices WHERE answered_at IS NULL')
        db.executemany('''INSERT OR REPLACE INTO cuntrol_telegram_panel_choices
            (callback_data,card_id,revision,choice,answered_at) VALUES(?,?,?,?,NULL)''', mappings)
        db.commit()
    sync_pins(runtime, api, group, force=True)
    return 'updated'


def answer_decision(runtime, api, update):
    query = update.get('callback_query') or {}
    sender = query.get('from') or {}
    origin = query.get('message') or {}
    chat = origin.get('chat') or {}
    data = query.get('data')
    bridge = runtime.codex_bridge
    group = runtime.store.get(bridge.group_id) if bridge else None
    if (not group or chat.get('id') != group.get('telegram_chat_id')
            or type(sender.get('id')) is not int
            or sender['id'] not in (group.get('provider_verification') or {}).get('bound_member_ids', [])
            or not isinstance(data, str) or not data.startswith('d:')):
        return False
    with closing(runtime._db()) as db:
        init(db)
        choice = db.execute('SELECT * FROM cuntrol_telegram_panel_choices WHERE callback_data=?', (data,)).fetchone()
        panel = db.execute("SELECT * FROM cuntrol_telegram_panel WHERE slot='decisions'").fetchone()
    if (not choice or choice['answered_at'] or not panel or panel['message_id'] != origin.get('message_id')
            or panel['revision'] != group['revision']):
        api.call('answerCallbackQuery', {'callback_query_id': query['id'], 'text': 'This decision is no longer open.'})
        return True
    cards = team_cards(runtime.state, bridge.thread_id, 'project')
    card = next((c for c in cards if c['id'] == choice['card_id'] and c.get('revision') == choice['revision']
                 and c.get('needs_owner') is True and not c.get('answer_submitted')
                 and choice['choice'] in c.get('choices', [])), None)
    if not card or not runtime._revalidate(api, group):
        api.call('answerCallbackQuery', {'callback_query_id': query['id'], 'text': 'This decision has changed.'})
        return True
    request = 'Decision on FanClave card "' + short(card['title'], 100) + '": ' + choice['choice']
    if SECRET.search(request):
        api.call('answerCallbackQuery', {'callback_query_id': query['id'], 'text': 'This choice cannot be sent safely.'})
        return True
    with closing(runtime._db()) as db:
        db.execute('BEGIN IMMEDIATE')
        prior = db.execute('''SELECT 1 FROM cuntrol_telegram_panel_delivery
            WHERE card_id=? AND revision=? LIMIT 1''', (card['id'], card['revision'])).fetchone()
        claimed = 0 if prior else db.execute('''UPDATE cuntrol_telegram_panel_choices SET answered_at=?
            WHERE callback_data=? AND answered_at IS NULL''', (time.time(), data)).rowcount
        if claimed:
            db.execute('''INSERT INTO cuntrol_telegram_panel_delivery
                (callback_data,group_id,card_id,revision,choice,state,at,card_title)
                VALUES(?,?,?,?,?,'queued',?,?)''',
                (data, group['id'], card['id'], card['revision'], choice['choice'], time.time(), card['title']))
        db.commit()
    api.call('answerCallbackQuery', {'callback_query_id': query['id'],
             'text': 'Decision queued for its FanClave task.' if claimed else 'Already queued.'})
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())['telegram']
    if not config.get('enabled'):
        return
    # A prior process may have died after Cuntrol accepted a reply. Never
    # resend that decision without reconciling its recorded receipt.
    with closing(sqlite3.connect(args.state / 'telegram-groups.sqlite3')) as db:
        init(db)
        db.execute("UPDATE cuntrol_telegram_panel_delivery SET state='unknown' WHERE state='sending'")
        db.commit()
    api = BotAPI(config['token_file'])
    while True:
        try:
            deliver_choices(args.state)
            run_once(config, args.state, api)
        except (OSError, sqlite3.Error, ValueError):
            pass
        time.sleep(5)


if __name__ == '__main__':
    main()
