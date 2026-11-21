"""Forward visible Codex and owner messages from one verified task to FanClave."""
import argparse
import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .telegram_codex import MARKER
from .telegram_groups import TelegramGroupStore
from .telegram_runner import SECRET
from .telegram_runtime import BotAPI, BotError, GroupRuntime, configured_codex_bridge
from .telegram_format import formatted_chunks, image_references

CHUNK_SIZE = 3200
MAX_LINE = 2 * 1024 * 1024
KEEP_BOT_MESSAGES = 100
TELEGRAM_DELETE_WINDOW = 47 * 3600  # Bot API rejects messages after 48 hours.
MEDIA_ROOT = Path.home() / '.codex' / 'visualizations'


def visible_images(body, thread_id):
    images = []
    for path, caption in image_references(body):
        file = Path(path)
        if (file.is_absolute() and file.is_relative_to(MEDIA_ROOT) and thread_id in file.parts
                and file.resolve() == file and not file.is_symlink() and file.is_file()
                and file.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp', '.gif')
                and 0 < file.stat().st_size <= 20 * 1024 * 1024):
            if file not in [entry[0] for entry in images]:
                images.append((file, SECRET.sub('[redacted credential]', caption)))
    return images[:4]


def init(db):
    db.executescript('''
      CREATE TABLE IF NOT EXISTS cuntrol_telegram_stream_cursor(
        group_id TEXT PRIMARY KEY,rollout TEXT NOT NULL,inode INTEGER NOT NULL,
        offset INTEGER NOT NULL);
      CREATE TABLE IF NOT EXISTS cuntrol_telegram_stream_messages(
        id TEXT PRIMARY KEY,group_id TEXT NOT NULL,chat_id INTEGER NOT NULL,
        source_id TEXT NOT NULL,part INTEGER NOT NULL,message_id INTEGER,
        state TEXT NOT NULL,sent_at REAL NOT NULL);
    ''')


def chunks(text):
    # Telegram counts message length after entity parsing. Plain text under
    # 3200 code points leaves room for the label and UTF-16 differences.
    return [text[i:i + CHUNK_SIZE] for i in range(0, len(text), CHUNK_SIZE)]


def assistant_message(line, not_before=None):
    try:
        event = json.loads(line)
        if not_before is not None:
            stamp = event.get('timestamp')
            if not stamp or datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp() < not_before:
                return None
        payload = event.get('payload') or {}
        if event.get('type') != 'response_item' or payload.get('type') != 'message':
            return None
        role = payload.get('role')
        phase = payload.get('phase')
        if role == 'user':
            metadata = payload.get('internal_chat_message_metadata_passthrough') or {}
            if 'user.text' not in metadata.get('content_item_kinds', []):
                return None
            phase = 'user_message'
        elif role != 'assistant' or phase not in ('commentary', 'final_answer'):
            return None
        body = '\n'.join(part.get('text', '') for part in payload.get('content', [])
                         if isinstance(part, dict) and part.get('type') == ('input_text' if role == 'user' else 'output_text')).strip()
        if role == 'user':
            # Telegram/Cuntrol ingress is already visible to its sender. Never
            # echo the bridge wrapper or automatic Codex context as owner text.
            if (body.startswith(('Nachricht aus der verifizierten privaten FanClave-Telegram-Gruppe.',
                                 'Anweisung des Nutzers über Cuntrol:', '<codex_internal_context',
                                 '<environment_context>', '# AGENTS.md instructions'))
                    or MARKER.search(body)):
                return None
            body = re.sub(r'<in-app-browser-context\b[^>]*>[\s\S]*?</in-app-browser-context>\s*(?:## My request:\s*)?', '', body).strip()
        if not body:
            return None
        source_id = str(payload.get('id') or hashlib.sha256(line).hexdigest())
        if phase == 'final_answer' and MARKER.match(body):
            # The existing Telegram job delivers this final answer once and
            # associates it with the originating member. Avoid a second copy.
            if not image_references(body):
                return None
            phase = 'media_only'
        turn_id = (payload.get('internal_chat_message_metadata_passthrough') or {}).get('turn_id')
        return source_id, phase, SECRET.sub('[redacted credential]', body), turn_id
    except (ValueError, TypeError, AttributeError, KeyError):
        return None


def advance(runtime, group_id, inode, start, end):
    with closing(runtime._db()) as db:
        db.execute('''UPDATE cuntrol_telegram_stream_cursor SET offset=?
            WHERE group_id=? AND inode=? AND offset=?''', (end, group_id, inode, start))
        db.commit()


def prune_bot_messages(runtime, api, group, *, now=None):
    """Keep the newest 100 confirmed bot messages in this exact group.

    Telegram exposes no group-history listing to bots. We only delete messages
    whose IDs we persisted after provider-confirmed sends; human messages and
    unknown sends are deliberately excluded.
    """
    now = time.time() if now is None else now
    with closing(runtime._db()) as db:
        init(db)
        try:
            reserved = db.execute('''SELECT count(*) FROM cuntrol_telegram_panel
                WHERE group_id=? AND chat_id=? AND state='sent' AND message_id IS NOT NULL''',
                (group['id'], group['telegram_chat_id'])).fetchone()[0]
        except sqlite3.OperationalError:
            reserved = 0
        rows = db.execute('''
            SELECT 'stream' AS source,id,message_id,sent_at FROM cuntrol_telegram_stream_messages
             WHERE group_id=? AND chat_id=? AND state='sent' AND message_id IS NOT NULL
            UNION ALL
            SELECT 'outbox' AS source,id,message_id,sent_at FROM cuntrol_telegram_outbox
             WHERE group_id=? AND chat_id=? AND state='sent' AND message_id IS NOT NULL
            ORDER BY sent_at DESC,message_id DESC
        ''', (group['id'], group['telegram_chat_id'], group['id'], group['telegram_chat_id'])).fetchall()
    removed = 0
    for row in rows[max(0, KEEP_BOT_MESSAGES - reserved):]:
        if row['sent_at'] is None or not 0 <= now - row['sent_at'] < TELEGRAM_DELETE_WINDOW:
            continue
        if not runtime._revalidate(api, group):
            break
        try:
            deleted = api.call('deleteMessage', {'chat_id': group['telegram_chat_id'],
                                                 'message_id': row['message_id']})
        except BotError:
            continue
        except Exception:
            break  # Unknown provider outcome; don't claim deletion.
        if deleted is not True:
            continue
        table = ('cuntrol_telegram_stream_messages' if row['source'] == 'stream'
                 else 'cuntrol_telegram_outbox')
        with closing(runtime._db()) as db:
            db.execute(f"UPDATE {table} SET state='deleted' WHERE id=? AND state='sent'", (row['id'],))
            db.commit()
        removed += 1
        if removed >= 20:
            break
    return removed


def run_once(config, state, api=None, max_lines=2000):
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
    api = api or BotAPI(config['token_file'])
    prune_bot_messages(runtime, api, group)
    path = bridge.rollout_path
    info = path.stat()
    with closing(runtime._db()) as db:
        init(db)
        cursor = db.execute('SELECT * FROM cuntrol_telegram_stream_cursor WHERE group_id=?',
                            (group['id'],)).fetchone()
        if cursor is None:
            # Start at the current tail. Old task history must not flood the
            # group or disclose material written before mirroring was enabled.
            db.execute('INSERT INTO cuntrol_telegram_stream_cursor VALUES(?,?,?,?)',
                       (group['id'], str(path), info.st_ino, info.st_size))
            db.commit()
            return 'initialized'
        if cursor['rollout'] != str(path) or cursor['inode'] != info.st_ino or cursor['offset'] > info.st_size:
            return 'source_changed'
        offset = cursor['offset']
    if offset == info.st_size:
        return 'idle'
    # A long outage can leave hundreds of stale progress events. Resume the
    # live mirror without flooding the group or evicting its recent messages.
    recovery_not_before = time.time() - 15 * 60 if info.st_size - offset > 16 * 1024 * 1024 else None
    with path.open('rb') as stream:
        stream.seek(offset)
        for _ in range(max_lines):
            start = stream.tell()
            line = stream.readline(MAX_LINE + 1)
            if not line:
                return 'idle'
            if len(line) > MAX_LINE:
                # Tool results can exceed the bounded event size. Consume the
                # complete JSONL record before advancing; otherwise the same
                # first fragment strands the mirror at this offset forever.
                while line and not line.endswith(b'\n'):
                    line = stream.readline(MAX_LINE + 1)
                if not line:
                    return 'idle'
                message = None
            else:
                if not line.endswith(b'\n'):
                    return 'idle'
                message = assistant_message(line, recovery_not_before)
            end = stream.tell()
            if message:
                source_id, phase, body, turn_id = message
                if not runtime._revalidate(api, group):
                    return 'inactive'
                images = visible_images(body, bridge.thread_id) if phase != 'user_message' else []
                parts = [] if phase == 'media_only' else [(text, entities, None, '') for text, entities in
                    formatted_chunks(body, final=phase == 'final_answer', size=CHUNK_SIZE)]
                parts.extend(('', [], file, caption) for file, caption in images)
                uncertain = False
                for index, (part, entities, media, caption) in enumerate(parts):
                    label = 'Veit' if phase == 'user_message' else 'Codex · final' if phase == 'final_answer' else 'Codex · progress'
                    if media:
                        label = 'Codex · image'
                    if len(parts) > 1:
                        label += f' {index + 1}/{len(parts)}'
                    text = label + '\n' + part
                    if phase == 'final_answer':
                        entities = [{'type': 'bold', 'offset': 0,
                                     'length': len(text.encode('utf-16-le')) // 2}]
                    else:
                        entities = [{**entity, 'offset': entity['offset'] + len(label) + 1}
                                    for entity in entities]
                        if phase == 'user_message':
                            entities.insert(0, {'type': 'bold', 'offset': 0, 'length': len(label)})
                    key = hashlib.sha256((group['id'] + ':' + source_id + ':' + str(index)).encode()).hexdigest()
                    with closing(runtime._db()) as db:
                        prior = db.execute('SELECT state FROM cuntrol_telegram_stream_messages WHERE id=?',
                                           (key,)).fetchone()
                        if prior:
                            if prior['state'] not in ('sent', 'replaced'):
                                db.execute("UPDATE cuntrol_telegram_stream_messages SET state='unknown' WHERE id=? AND state='sending'", (key,))
                                db.commit()
                                uncertain = True
                                break
                            continue
                        db.execute('''INSERT INTO cuntrol_telegram_stream_messages
                            VALUES(?,?,?,?,?,NULL,'sending',?)''',
                            (key, group['id'], group['telegram_chat_id'], source_id, index, time.time()))
                        db.commit()
                    if index == 0 and turn_id and phase != 'user_message' and not media:
                        with closing(runtime._db()) as db:
                            job = db.execute('''SELECT update_id FROM cuntrol_telegram_jobs
                                WHERE group_id=? AND codex_turn_id=? AND state IN ('codex_pending','completed')
                                ORDER BY created DESC LIMIT 1''', (group['id'], turn_id)).fetchone()
                        if job:
                            status, progress_id = runtime.replace_progress(api, group, job['update_id'],
                                                                            text, entities)
                            if status == 'busy':
                                with closing(runtime._db()) as db:
                                    db.execute("DELETE FROM cuntrol_telegram_stream_messages WHERE id=? AND state='sending'", (key,))
                                    db.commit()
                                return 'progress_busy'
                            if status == 'replaced':
                                with closing(runtime._db()) as db:
                                    db.execute("UPDATE cuntrol_telegram_stream_messages SET state='replaced',message_id=? WHERE id=?",
                                               (progress_id, key))
                                    db.commit()
                                continue
                            if status == 'unknown':
                                with closing(runtime._db()) as db:
                                    db.execute("UPDATE cuntrol_telegram_stream_messages SET state='unknown' WHERE id=?", (key,))
                                    db.commit()
                                advance(runtime, group['id'], info.st_ino, start, end)
                                return 'delivery_unknown'
                    try:
                        params = {'chat_id': group['telegram_chat_id'], 'text': text}
                        if entities:
                            params['entities'] = entities
                        if media:
                            params = {'chat_id': group['telegram_chat_id'], 'caption': label + '\n' + caption[:900]}
                            result = api.send_file(params, media)
                        else:
                            result = api.call('sendMessage', params)
                    except BotError as exc:
                        if exc.code == 0 or exc.code >= 500:
                            with closing(runtime._db()) as db:
                                db.execute("UPDATE cuntrol_telegram_stream_messages SET state='unknown' WHERE id=?", (key,))
                                db.commit()
                            advance(runtime, group['id'], info.st_ino, start, end)
                            return 'delivery_unknown'
                        # An explicit HTTP rejection precedes Telegram delivery.
                        with closing(runtime._db()) as db:
                            db.execute('DELETE FROM cuntrol_telegram_stream_messages WHERE id=? AND state=?',
                                       (key, 'sending'))
                            db.commit()
                        return 'provider_rejected'
                    except Exception:
                        with closing(runtime._db()) as db:
                            db.execute("UPDATE cuntrol_telegram_stream_messages SET state='unknown' WHERE id=?", (key,))
                            db.commit()
                        advance(runtime, group['id'], info.st_ino, start, end)
                        return 'delivery_unknown'
                    exact = (isinstance(result, dict) and type(result.get('message_id')) is int
                             and result.get('chat', {}).get('id') == group['telegram_chat_id']
                             and result.get('from', {}).get('id') == config['bot_id']
                             and (result.get('document', {}).get('file_size') == media.stat().st_size
                                  if media else result.get('text') == text))
                    with closing(runtime._db()) as db:
                        db.execute('''UPDATE cuntrol_telegram_stream_messages SET state=?,message_id=?
                            WHERE id=?''', ('sent' if exact else 'unknown',
                                          result.get('message_id') if exact else None, key))
                        db.commit()
                    if not exact:
                        advance(runtime, group['id'], info.st_ino, start, end)
                        return 'delivery_unknown'
                if uncertain:
                    advance(runtime, group['id'], info.st_ino, start, end)
                    return 'delivery_unknown'
            advance(runtime, group['id'], info.st_ino, start, end)
            offset = end
    return 'more'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())['telegram']
    if not config.get('enabled'):
        return
    api = BotAPI(config['token_file'])
    while True:
        try:
            run_once(config, args.state, api)
        except (OSError, sqlite3.Error, ValueError, BotError):
            pass
        time.sleep(1)


if __name__ == '__main__':
    main()
