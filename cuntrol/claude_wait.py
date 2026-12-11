"""Stop hook for Claude Desktop chats: wake the chat with an answer given on a Cuntrol card.

Runs as a Claude Code `Stop` hook with `asyncRewake` (see docs/inbox.md for the
settings entry), started by `bin/cuntrol-claude-wait`. After every turn it registers as the
chat's waiter (`cuntrol.claude_answers`) and waits in the background for an
answer to an open `wrap_up` question, an answer on one of the chat's open
`cuntrol notify` cards, or a message Veit writes into the chat from Cuntrol
(`cuntrol.claude_chats`). What arrives is claimed once, recorded as delivered and
announced on stderr, and the process exits with WAKE; the wrapper turns exactly
that code into 2, which wakes the chat with the notice as hook feedback. Every
other outcome, errors included, ends with 0 and wakes nobody.

It stops waiting without a word as soon as the chat moves on by itself (a new
message, another wake), when its Claude process is gone, or after `--max-hours`.
The next turn end starts a new waiter.
"""
import argparse
import glob
import json
import os
import re
import signal
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

from . import claude_answers as ca
from . import claude_chats as cc
from .inbox_feeder import chat_questions

WAKE = 42
HOME = Path.home()
NOTIFY_RECORDS = Path(os.environ.get('CUNTROL_NOTIFY_RECORDS', HOME / '.local/state/cuntrol-notify/records'))
COCKPIT_DB = Path(os.environ.get('CUNTROL_STATE', HOME / '.local/state/cuntrol')) / 'cuntrol.sqlite3'
PROJECTS = HOME / '.claude/projects'
SESSION_INDEX = os.environ.get('CUNTROL_CLAUDE_INDEX_GLOB', str(HOME / '.config/Claude/claude-code-sessions/*/*/{chat}.json'))
ANSWER_READ = re.compile(r'notify\b.*?--answer[ =]+("[^"]+"|\'[^\']+\'|\S+)')


def parse_time(value):
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def slug(text, limit=100):
    value = re.sub(r'[^a-z0-9]+', '-', str(text).lower()).strip('-')
    return value[:limit].strip('-') or 'karte'


def notify_reads(lines):
    """{card id: last time} at which this chat ran `cuntrol notify --answer KEY` itself."""
    out = {}
    for line in lines:
        if '--answer' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        at = parse_time(event.get('timestamp')) or 0
        for part in (event.get('message') or {}).get('content') or []:
            if isinstance(part, dict) and part.get('type') == 'tool_use' and part.get('name') == 'Bash':
                command = str((part.get('input') or {}).get('command') or '')
                for match in ANSWER_READ.finditer(command):
                    key = match.group(1).strip('"\'')
                    card = key if key.startswith('notify-') else 'notify-' + slug(key)
                    out[card] = max(out.get(card, 0), at)
    return out


def notify_cards(chat, records=NOTIFY_RECORDS):
    """Open `cuntrol notify` cards this chat asked: [{id, asked, question}]."""
    out = []
    try:
        files = list(Path(records).glob('notify-*.json'))
    except OSError:
        return out
    for path in files:
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        evidence = str(record.get('evidence') or '')
        if (not isinstance(record, dict) or f'chat={chat}' not in evidence or record.get('needs_owner') is not True
                or record.get('status') == 'Done' or not ca.NOTIFY_ID.match(str(record.get('id', '')))):
            continue
        out.append({'id': record['id'], 'asked': parse_time(record.get('verified_at')) or 0,
                    'question': str(record.get('title') or '')[:300]})
    return out


def newest_reply(db, card, since):
    try:
        with sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=2) as conn:
            row = conn.execute("SELECT body, at FROM replies WHERE card=? AND state='delivered' AND at>? "
                               "ORDER BY at DESC LIMIT 1", (card, since)).fetchone()
    except sqlite3.Error:
        return None
    return {'text': row[0], 'at': row[1]} if row and isinstance(row[0], str) and row[0].strip() else None


def claude_ancestor():
    """(pid, start time) of the Claude Code process this hook runs under, or None."""
    pid = os.getppid()
    for _ in range(6):
        if pid <= 1:
            return None
        try:
            name = Path(f'/proc/{pid}/comm').read_text().strip()
            stat_line = Path(f'/proc/{pid}/stat').read_text()
        except OSError:
            return None
        if name == 'claude':
            return pid, ca.start_time(pid)
        try:
            pid = int(stat_line[stat_line.rindex(')') + 2:].split()[1])
        except (ValueError, IndexError):
            return None
    return None


def moved_on(path, offset, since):
    """(moved, new offset): True once the transcript shows a new message after `since`."""
    try:
        with open(path, 'rb') as handle:
            handle.seek(offset)
            chunk = handle.read()
    except OSError:
        return False, offset
    complete = chunk.rfind(b'\n') + 1
    for line in chunk[:complete].splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get('type') in ('user', 'assistant') and (parse_time(event.get('timestamp')) or 0) > since:
            return True, offset + complete
    return False, offset + complete


def owns_chat(chat, session_id, index=SESSION_INDEX):
    """True when the Desktop session index names this hook's session as the chat's own.

    A `claude` started from a chat's shell inherits CLAUDE_CODE_HOST_SESSION_ID; it must
    never wait for, or take, that chat's answers."""
    if not isinstance(session_id, str) or not session_id:
        return False
    for path in glob.glob(index.format(chat=chat)):
        try:
            meta = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            continue
        if meta.get('sessionId') == chat and session_id in (meta.get('cliSessionId'), meta.get('lastAssistantCliSessionId')):
            return True
    return False


def message_for_question(q, tool_id):
    return (f'{ca.WAKE_MARK}: Veit hat auf der Cuntrol-Karte zu deiner Frage „{q}“ geantwortet. '
            'Diese Nachricht ist nur der Hinweis darauf, nicht die Antwort selbst. '
            f'Die Antwort holst du mit: cuntrol notify --answer {tool_id}')


def message_for_notify(card):
    return (f'{ca.WAKE_MARK}: Veit hat auf deine Cuntrol-Karte „{card["question"]}“ ({card["id"]}) geantwortet. '
            'Diese Nachricht ist nur der Hinweis darauf, nicht die Antwort selbst. '
            f'Die Antwort holst du mit: cuntrol notify --answer {card["id"]}')


class Log:
    def __init__(self, base):
        self.path = Path(base) / 'wait.log'

    def __call__(self, chat, text):
        try:
            if self.path.exists() and self.path.stat().st_size > 1_000_000:
                os.replace(self.path, self.path.with_suffix('.log.1'))
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, 'a') as handle:
                handle.write(f'{time.strftime("%Y-%m-%dT%H:%M:%S")} {os.getpid()} {chat} {text}\n')
        except OSError:
            pass


def wait(hook, chat, base, max_hours=96.0, interval=2.0, records=NOTIFY_RECORDS, db=COCKPIT_DB, ancestor=None,
         now=time.time, sleep=time.sleep, out=sys.stderr):
    """Wait for one answer for this chat. Returns WAKE after printing it, else 0."""
    log = Log(base)
    transcript = Path(str(hook.get('transcript_path') or ''))
    try:
        transcript.resolve().relative_to(PROJECTS.resolve())
    except ValueError:
        if 'CUNTROL_CLAUDE_WAIT_TEST' not in os.environ:
            return 0
    try:
        size = transcript.stat().st_size
        lines = transcript.read_text(errors='replace').splitlines()
    except OSError:
        return 0
    start = now()
    questions = [q for q in chat_questions(lines)[0]
                 if q['open'] and q['kind'] == 'wrap' and ca.TOOL.match(q['tool_id'])
                 and not ca.delivered(base, q['tool_id'])]
    reads = notify_reads(lines)
    cards = [dict(c, since=max(c['asked'], reads.get(c['id'], 0))) for c in notify_cards(chat, records)]
    # Always wait, also without an open question: Veit may write into this chat from Cuntrol
    # (cuntrol.claude_chats), and only a waiting hook can wake an idle chat in Claude Desktop.
    ca.register(base, chat, [{'tool_id': q['tool_id'], 'question': q['question']} for q in questions],
                [{'id': c['id'], 'question': c['question']} for c in cards], cli=hook.get('session_id'), now=start,
                messages=True)
    log(chat, f'wartet auf {len(questions)} Frage(n), {len(cards)} Karte(n) und Nachrichten')
    offset, db_seen, reason = size, None, 'Zeit abgelaufen'
    try:
        while now() - start < max_hours * 3600:
            message = cc.claim_queued(base, chat)
            if message:
                log(chat, f'zugestellt: Nachricht {message[0]}')
                reason = None
                print(cc.wake_text(message[0]), file=out)
                return WAKE
            for q in questions:
                entry = ca.claim_answer(base, q['tool_id'], chat)
                if entry:
                    ca.mark_delivered(base, q['tool_id'], entry)
                    log(chat, f'zugestellt: Frage {q["tool_id"]}')
                    reason = None
                    print(message_for_question(q['question'], q['tool_id']), file=out)
                    return WAKE
            try:
                stamp = max(os.stat(p).st_mtime_ns for p in (db, Path(str(db) + '-wal')) if os.path.exists(p))
            except (OSError, ValueError):
                stamp = None
            if cards and stamp != db_seen:
                db_seen = stamp
                for card in cards:
                    reply = newest_reply(db, card['id'], card['since'])
                    name = ca.notify_delivered_name(card['id'], reply['at']) if reply else None
                    if reply and not ca.delivered(base, name):
                        ca.mark_delivered(base, name, {'chat': chat, 'card': card['id'], 'text': reply['text']})
                        log(chat, f'zugestellt: Karte {card["id"]}')
                        reason = None
                        print(message_for_notify(card), file=out)
                        return WAKE
            moved, offset = moved_on(transcript, offset, start)
            if moved:
                reason = 'Chat geht weiter'
                break
            if ancestor and ca.start_time(ancestor[0]) != ancestor[1]:
                reason = 'Claude-Prozess beendet'
                break
            sleep(interval)
        return 0
    finally:
        ca.unregister(base, chat)
        if reason:
            log(chat, f'Ende ohne Zustellung: {reason}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', help='Ordner für Warteliste und Antworten (Standard ~/.local/state/cuntrol-inbox/claude)')
    parser.add_argument('--max-hours', type=float, default=96.0)
    parser.add_argument('--interval', type=float, default=2.0, help='Sekunden zwischen zwei Blicken auf Antworten')
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 0
    chat = os.environ.get('CLAUDE_CODE_HOST_SESSION_ID', '')
    if not ca.CHAT.match(chat):
        return 0
    try:
        hook = json.loads(sys.stdin.read() or '{}')
    except ValueError:
        return 0
    if not isinstance(hook, dict) or hook.get('hook_event_name') not in (None, 'Stop'):
        return 0
    if not owns_chat(chat, hook.get('session_id')):
        return 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    try:
        base = ca.ensure(ca.root(args.root))
        return wait(hook, chat, base, max_hours=args.max_hours, interval=max(0.1, args.interval), ancestor=claude_ancestor())
    except Exception as exc:  # never wake a chat with an error
        try:
            Log(ca.root(args.root))(chat, f'Fehler: {type(exc).__name__}: {exc}')
        except Exception:
            pass
        return 0


if __name__ == '__main__':
    sys.exit(main())
