"""FanClave Telegram backlog and actionable blocker/decision notices."""
import argparse
import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .telegram_groups import TelegramGroupStore
from .telegram_panel import init, short, team_cards, panel_content, deliver_choices, _exact_message, selected_answers
from .telegram_runner import SECRET
from .telegram_runtime import BotAPI, BotError, GroupRuntime, configured_codex_bridge

SLOTS = ('backlog', 'blockers', 'decisions')
HISTORY_AGE = 48 * 3600


def _status(card):
    status = str(card.get('status') or '').casefold()
    if status in ('done', 'complete', 'completed'):
        return '☑ done'
    if status in ('failed', 'error'):
        return '✖ failed'
    if status in ('blocker', 'blocked'):
        return '⛔ blocked'
    if status in ('in progress', 'working'):
        return '🔄 in progress'
    return '☐ ' + (status or 'open')


def backlog_content(cards, environments=(), now=None, selections=()):
    now = time.time() if now is None else now
    lines = ['FANCLAVE BACKLOG']
    titles = {card['id']: card.get('title') for card in cards}
    recent = [row for row in selections if now - row['at'] < HISTORY_AGE][:6]
    if recent:
        lines.extend(['', 'SELECTED ANSWERS'])
        labels = {'queued': '⏳ queued', 'sending': '⏳ sending', 'delivered': '✓ delivered to Codex',
                  'blocked': '⚠ not delivered — review in Cuntrol', 'unknown': '⚠ delivery unconfirmed',
                  'superseded': '↪ replaced by a later answer',
                  'stale': '⚠ card changed; not sent'}
        for row in recent:
            lines.append('• ' + short(row.get('card_title') or titles.get(row['card_id']) or 'Earlier decision', 100))
            lines.append('  ☑ ' + short(row['choice'], 220))
            lines.append('  ' + labels.get(row['state'], '⚠ delivery unconfirmed'))
        lines.extend(['', 'TASKS'])
    visible = [c for c in cards if not (
        str(c.get('status', '')).casefold() in ('done', 'complete', 'completed', 'failed', 'error')
        and isinstance(c.get('record_updated'), (int, float))
        and now - c['record_updated'] >= HISTORY_AGE)]
    visible.sort(key=lambda c: (str(c.get('status', '')).casefold() in ('done', 'failed'),
                                str(c.get('title', '')).casefold()))
    for card in visible[:30]:
        lines.append(f"{_status(card)} · {short(card.get('title'), 120)}")
        lines.append('   ☐ prod  ☐ staging · task deployment unverified')
    if len(visible) > 30:
        lines.append(f'…and {len(visible) - 30} more in Cuntrol')
    if not visible:
        lines.append('No current team-visible FanClave cards.')
    lines.append('')
    lines.append('Deployment readback')
    for env in environments:
        # A CI success is not proof that an individual backlog item is live.
        lines.append(f"☐ {short(env.get('name'), 45)} · "
                     + ('receipt available' if env.get('receipt_path') and Path(env['receipt_path']).is_file()
                        else 'not verified'))
    if not environments:
        lines.append('☐ prod · not verified   ☐ staging · not verified')
    return '\n'.join(lines)[:3900]


def configured_environments(path):
    try:
        config = json.loads(Path(path).read_text())
    except (OSError, ValueError, TypeError):
        return ()
    for row in config.get('environments', []):
        if str(row.get('repository', '')).casefold().endswith('/fanclave'):
            return tuple(row.get('items', ()))
    return ()


def _desired(cards, answered, environments, now, selections=()):
    active_cards = [c for c in cards if str(c.get('status', '')).casefold()
                    not in ('done', 'complete', 'completed', 'failed', 'error')]
    old, mappings = panel_content(active_cards, [], answered)
    blockers = [c for c in active_cards if str(c.get('status', '')).casefold() in ('blocker', 'blocked')]
    decisions = [c for c in active_cards if c.get('needs_owner') is True and c.get('choices') and not c.get('answer_submitted')
                 and (c.get('id'), c.get('revision')) not in answered]
    return {
        'backlog': (backlog_content(cards, environments, now, selections), None),
        'blockers': old['blockers'] if blockers else None,
        'decisions': old['decisions'] if decisions else None,
    }, mappings


def run_once(config, state, api=None, *, now=None, deployment_config=None):
    bridge = configured_codex_bridge(config)
    if not bridge:
        return 'disabled'
    state = Path(state)
    store = TelegramGroupStore(state / 'telegram-groups.sqlite3', config['owner_id'])
    runtime = GroupRuntime(store, state, config['bot_username'], config['bot_id'], config['owner_id'],
                           codex_bridge=bridge)
    group = store.get(bridge.group_id)
    if not group or group.get('active_profile') != 'fanclave_codex_thread':
        return 'inactive'
    gate = {'group_id': group['id'], 'revision': group['revision'],
            'chat_id': group['telegram_chat_id'], 'sender_id': None}
    if not runtime._authorized(gate) or not group['capabilities'].get('proactive_messages'):
        return 'inactive'
    now = time.time() if now is None else now
    cards = team_cards(state, bridge.thread_id, 'project', include_done=True)
    environments = configured_environments(deployment_config or
        Path.home() / '.config/cuntrol/deployments.json')
    with closing(runtime._db()) as db:
        init(db)
        rows = {r['slot']: r for r in db.execute('''SELECT * FROM cuntrol_telegram_panel
            WHERE group_id=? AND slot IN ('backlog','blockers','decisions')''', (group['id'],))}
        answered = {(r['card_id'], r['revision']) for r in db.execute('''SELECT card_id,revision FROM cuntrol_telegram_panel_delivery
            WHERE group_id=?''', (group['id'],))}
        selections = selected_answers(db, state, group['id'], now - HISTORY_AGE)
    desired, mappings = _desired(cards, answered, environments, now, selections)
    if any(value and SECRET.search(value[0]) for value in desired.values()):
        return 'unsafe_content'
    api = api or BotAPI(config['token_file'])
    changes = 0
    for slot in SLOTS:
        value = desired[slot]
        old = rows.get(slot)
        digest = hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if value and old and old['state'] == 'sent' and old['content_hash'] == digest:
            continue
        if old and old['state'] == 'sending':
            return 'delivery_unknown'
        if not value and not old:
            continue
        if not runtime._revalidate(api, group):
            return 'inactive'
        if old and old['message_id'] and old['state'] == 'sent':
            if old['pinned']:
                try:
                    api.call('unpinChatMessage', {'chat_id': group['telegram_chat_id'],
                                                  'message_id': old['message_id']})
                except BotError:
                    pass
            try:
                deleted = api.call('deleteMessage', {'chat_id': group['telegram_chat_id'],
                                                     'message_id': old['message_id']})
            except BotError:
                deleted = False
            if deleted is not True:
                return 'delete_unknown'
            with closing(runtime._db()) as db:
                db.execute('DELETE FROM cuntrol_telegram_panel WHERE slot=? AND group_id=?',
                           (slot, group['id']))
                db.commit()
        if value:
            text, markup = value
            params = {'chat_id': group['telegram_chat_id'], 'text': text}
            if markup:
                params['reply_markup'] = markup
            with closing(runtime._db()) as db:
                db.execute('''INSERT OR REPLACE INTO cuntrol_telegram_panel
                    (slot,group_id,revision,chat_id,message_id,state,content_hash,sent_at,pinned)
                    VALUES(?,?,?,?,NULL,'sending',?,?,0)''', (slot, group['id'], group['revision'],
                    group['telegram_chat_id'], digest, now))
                db.commit()
            result = api.call('sendMessage', params)
            if not _exact_message(result, group['telegram_chat_id'], config['bot_id']):
                return 'send_unknown'
            with closing(runtime._db()) as db:
                db.execute('''INSERT OR REPLACE INTO cuntrol_telegram_panel
                    (slot,group_id,revision,chat_id,message_id,state,content_hash,sent_at,pinned)
                    VALUES(?,?,?,?,?,'sent',?,?,0)''', (slot, group['id'], group['revision'],
                    group['telegram_chat_id'], result['message_id'], digest, now))
                db.commit()
        changes += 1
    with closing(runtime._db()) as db:
        db.execute('DELETE FROM cuntrol_telegram_panel_choices WHERE answered_at IS NULL')
        db.executemany('''INSERT OR REPLACE INTO cuntrol_telegram_panel_choices
            (callback_data,card_id,revision,choice,answered_at) VALUES(?,?,?,?,NULL)''', mappings)
        db.commit()
    # Only one navigation message is pinned: decisions first, then blockers.
    with closing(runtime._db()) as db:
        rows = {r['slot']: r for r in db.execute('''SELECT * FROM cuntrol_telegram_panel
            WHERE group_id=? AND state='sent' AND slot IN ('backlog','blockers','decisions')''', (group['id'],))}
    target = next((slot for slot in ('decisions', 'blockers', 'backlog') if slot in rows), None)
    for slot, row in rows.items():
        if row['pinned'] and slot != target:
            if api.call('unpinChatMessage', {'chat_id': group['telegram_chat_id'],
                                             'message_id': row['message_id']}) is True:
                with closing(runtime._db()) as db:
                    db.execute('UPDATE cuntrol_telegram_panel SET pinned=0 WHERE slot=? AND group_id=?',
                               (slot, group['id']))
                    db.commit()
    if target and not rows[target]['pinned']:
        member = api.call('getChatMember', {'chat_id': group['telegram_chat_id'], 'user_id': runtime.bot_id})
        if (isinstance(member, dict) and member.get('status') in ('administrator', 'creator')
                and member.get('can_pin_messages') is True):
            if api.call('pinChatMessage', {'chat_id': group['telegram_chat_id'],
                                           'message_id': rows[target]['message_id'],
                                           'disable_notification': True}) is True:
                with closing(runtime._db()) as db:
                    db.execute('UPDATE cuntrol_telegram_panel SET pinned=1 WHERE slot=? AND group_id=?',
                               (target, group['id']))
                    db.commit()
    return 'updated' if changes else 'unchanged'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--deployments', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())['telegram']
    if not config.get('enabled'):
        return
    api = BotAPI(config['token_file'])
    while True:
        try:
            deliver_choices(args.state)
            run_once(config, args.state, api, deployment_config=args.deployments)
        except (OSError, sqlite3.Error, ValueError, BotError):
            pass
        time.sleep(5)


if __name__ == '__main__':
    main()
