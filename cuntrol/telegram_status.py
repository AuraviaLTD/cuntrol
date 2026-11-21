"""Bounded, team-safe progress digest for the pinned FanClave Codex task."""
import argparse
import hashlib
import json
import re
import time
from collections import deque
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .telegram_groups import TelegramGroupStore
from .telegram_runner import SECRET, execute
from .telegram_runtime import BotAPI, GroupRuntime, configured_codex_bridge

MAX_TAIL = 4 * 1024 * 1024
MAX_UPDATES = 18
MAX_AGE = 30 * 60
SENSITIVE = re.compile(r'https?://|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|'
                       r'\+?\d[\d\s().-]{8,}\d|[$€£]\s?\d|\b\d[\d.,]*\s?(?:EUR|USD|GBP)\b', re.I)


def recent_commentary(path, now=None, max_age=MAX_AGE, include_final=False):
    """Read assistant messages, never user input or raw tool output."""
    now = time.time() if now is None else now
    size = path.stat().st_size
    result = deque(maxlen=MAX_UPDATES)
    with path.open('rb') as stream:
        if size > MAX_TAIL:
            stream.seek(size - MAX_TAIL)
            stream.readline()  # Discard the partial first line.
        for line in stream:
            try:
                item = json.loads(line)
                payload = item.get('payload') or {}
                if (item.get('type') != 'response_item' or payload.get('type') != 'message'
                        or payload.get('role') != 'assistant' or payload.get('phase') not in
                        (('commentary', 'final_answer') if include_final else ('commentary',))):
                    continue
                stamp = datetime.fromisoformat(item['timestamp'].replace('Z', '+00:00')).timestamp()
                if stamp < now - max_age or stamp > now + 60:
                    continue
                parts = payload.get('content') or []
                body = ' '.join(p.get('text', '') for p in parts
                                if isinstance(p, dict) and p.get('type') == 'output_text').strip()
                body = ' '.join(body.split())[:700]
                if not body or SECRET.search(body) or SENSITIVE.search(body):
                    continue
                result.append((str(payload.get('id') or ''), stamp, body))
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
    return list(result)


def parse_summary(reply):
    try:
        value = json.loads(reply)
    except (ValueError, TypeError):
        return None
    if not isinstance(value, dict) or set(value) != {'status', 'detail', 'changed'} or type(value['changed']) is not bool:
        return None
    status, detail = value['status'], value['detail']
    if (not isinstance(status, str) or not isinstance(detail, str) or not status.strip()
            or not detail.strip() or len(status) > 90 or len(detail) > 230):
        return None
    if any(SECRET.search(v) or SENSITIVE.search(v) or '\n' in v for v in (status, detail)):
        return None
    return {'status': status.strip(), 'detail': detail.strip(), 'changed': value['changed']}


def capacity_green(path):
    try:
        status = json.loads(Path(path).read_text())
        checked = datetime.fromisoformat(status['checked_at']).timestamp()
        return status.get('level') == 'green' and 0 <= time.time() - checked <= 120
    except (OSError, ValueError, TypeError, KeyError):
        return False


def run(config, state, model=execute):
    if not capacity_green(config.get('capacity_status')):
        return 'capacity'
    bridge = configured_codex_bridge(config)
    if not bridge:
        return 'disabled'
    store = TelegramGroupStore(Path(state) / 'telegram-groups.sqlite3', config['owner_id'])
    runtime = GroupRuntime(store, state, config['bot_username'], config['bot_id'], config['owner_id'],
                           capacity_status=config['capacity_status'], codex_bridge=bridge)
    group = store.get(bridge.group_id)
    if not group or group.get('active_profile') != 'fanclave_codex_thread':
        return 'inactive'
    row = {'group_id': group['id'], 'revision': group['revision'],
           'chat_id': group['telegram_chat_id'], 'sender_id': None, 'message_id': 0}
    if not runtime._authorized(row) or not group['capabilities'].get('proactive_messages'):
        return 'inactive'
    updates = recent_commentary(bridge.rollout_path)
    if not updates:
        return 'no_recent_update'
    latest_id = updates[-1][0]
    if not latest_id:
        return 'no_recent_update'
    with closing(runtime._db()) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS cuntrol_telegram_status(
            group_id TEXT PRIMARY KEY,revision INTEGER NOT NULL,last_message_id TEXT NOT NULL,
            status TEXT NOT NULL,detail TEXT NOT NULL,sent_hash TEXT NOT NULL,
            checked REAL NOT NULL,sent_at REAL NOT NULL DEFAULT 0)''')
        if 'sent_at' not in {column[1] for column in db.execute('PRAGMA table_info(cuntrol_telegram_status)')}:
            db.execute('ALTER TABLE cuntrol_telegram_status ADD COLUMN sent_at REAL NOT NULL DEFAULT 0')
        db.execute('''UPDATE cuntrol_telegram_status SET sent_at=COALESCE((
            SELECT MAX(sent_at) FROM cuntrol_telegram_outbox
            WHERE id LIKE 'status:' || cuntrol_telegram_status.group_id || ':%' AND state='sent'), 0)
            WHERE sent_at=0''')
        prior = db.execute('SELECT * FROM cuntrol_telegram_status WHERE group_id=?', (group['id'],)).fetchone()
    if prior and prior['revision'] == group['revision'] and prior['last_message_id'] == latest_id:
        return 'unchanged_source'
    if prior and prior['revision'] == group['revision'] and time.time() - prior['sent_at'] < 300:
        return 'cooldown'
    previous = {'status': prior['status'], 'detail': prior['detail']} if prior and prior['revision'] == group['revision'] else None
    prompt = ('Summarize progress in a shared FanClave engineering task for its two verified group members. '
              'Use only the assistant progress updates below. Do not infer from absent tool logs or claim a '
              'deployment succeeded without an explicit update. Write plain technical English. Exclude names, '
              'contacts, credentials, financial amounts, URLs, customer details, and private data. '
              'Return only JSON with exactly {"status": string, "detail": string, "changed": boolean}. '
              'Status is the current phase, at most 90 characters. Detail is the newest meaningful result, '
              'blocker, or next action, at most 230 characters. Set changed=false if the situation is '
              'materially the same as the previous summary. Do not include Markdown.\n\n'
              + json.dumps({'previous': previous,
                            'updates': [body for _, _, body in updates]}, ensure_ascii=False))
    if len(prompt.encode()) > 16384 or SECRET.search(prompt):
        return 'unsafe_source'
    outcome, answer, _ = model(prompt, state, config.get('claude_binary'), config['team_insights_checkout'],
                               timeout=80, model=config.get('claude_model'))
    summary = parse_summary(answer) if outcome == 'completed' else None
    if not summary:
        return 'model_failed'
    content = 'Status: ' + summary['status'] + '\nDetail: ' + summary['detail']
    digest = hashlib.sha256(content.encode()).hexdigest()
    if not capacity_green(config.get('capacity_status')):
        return 'capacity'
    api = BotAPI(config['token_file'])
    if not runtime._revalidate(api, group):
        return 'inactive'
    with closing(runtime._db()) as db:
        db.execute('BEGIN IMMEDIATE')
        fresh = db.execute('SELECT * FROM cuntrol_telegram_status WHERE group_id=?', (group['id'],)).fetchone()
        if fresh and fresh['revision'] == group['revision'] and fresh['last_message_id'] == latest_id:
            db.commit(); return 'unchanged_source'
        should_send = summary['changed'] and (not fresh or fresh['revision'] != group['revision'] or fresh['sent_hash'] != digest)
        if should_send and not runtime._queue(db, 'status:' + group['id'] + ':' + latest_id, row, content, proactive=True):
            db.commit(); return 'inactive'
        db.execute('''INSERT INTO cuntrol_telegram_status
            (group_id,revision,last_message_id,status,detail,sent_hash,checked,sent_at)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(group_id) DO UPDATE SET
            revision=excluded.revision,last_message_id=excluded.last_message_id,
            status=excluded.status,detail=excluded.detail,sent_hash=excluded.sent_hash,
            checked=excluded.checked,sent_at=excluded.sent_at''',
            (group['id'], group['revision'], latest_id, summary['status'], summary['detail'],
             digest if should_send else (fresh['sent_hash'] if fresh else ''), time.time(),
             time.time() if should_send else (fresh['sent_at'] if fresh else 0)))
        db.commit()
    return 'queued' if should_send else 'no_meaningful_change'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())['telegram']
    if config.get('enabled'):
        print(run(config, args.state))


if __name__ == '__main__':
    main()
