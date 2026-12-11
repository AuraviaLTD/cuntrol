"""Claude Desktop chats in Cuntrol: read the last messages of a chat and write into it.

Claude Desktop keeps one session index per account
(`~/.config/Claude/claude-code-sessions/<account>/<org>/local_<id>.json`) and
the transcripts of all accounts in `~/.claude/projects/<cwd>/<cli id>.jsonl`.
Both are local files, so the chats of both Claude accounts are listed together
and stay reachable after an account switch; a resumed turn simply runs with the
account that is signed in at that moment.

A message from Cuntrol reaches a chat in one of three ways, decided under a
per-chat lock so a chat never gets two writers:

* **wake**: the chat's Stop hook (`cuntrol.claude_wait`) waits in the background
  after every turn. It claims the queued message within seconds and wakes the
  chat in Claude Desktop with a notice; the chat fetches the text with
  `cuntrol notify --answer chatmsg-…` (a wake is not read as the owner's words).
* **queued**: the chat's Claude process runs but nobody waits (a turn is still
  running). The Stop hook at the end of that turn claims the message at once.
  If the process ends first, `drain` hands it to a headless resume.
* **resume**: no Claude process runs the chat. `claude -p --resume <cli>` runs
  in the chat's folder as its own transient user unit, with the chat's own
  permission mode and model family, the text on stdin (never in argv). The turn
  lands in the same transcript, so Claude Desktop shows it when the chat opens.

Records live in `<claude answers root>/chat-messages/<op id>.json` (0600), keyed
by the op id the phone created, so a retried op never sends twice.
"""
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from . import claude_answers as ca

HOME = Path.home()
INDEX_GLOB = os.environ.get('CUNTROL_CLAUDE_INDEX_ALL',
                            str(HOME / '.config/Claude/claude-code-sessions/*/*/local_*.json'))
PROJECTS = Path(os.environ.get('CUNTROL_CLAUDE_PROJECTS', HOME / '.claude/projects'))
MSG_ID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
KEY = re.compile(r'^chatmsg-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
TEXT_MAX = ca.ANSWER_MAX
MESSAGE_MAX = 6000
TAIL_BYTES = 3_000_000
PREFIX = 'Nachricht von Veit über Cuntrol:\n\n'
MODES = ('default', 'acceptEdits', 'auto', 'bypassPermissions', 'plan', 'dontAsk')
FAMILY = re.compile(r'(opus|sonnet|haiku|fable)')
# Kept in step with telegram_runner.SECRET: a transcript line that looks like a credential
# leaves the machine masked.
SECRET = re.compile(
    r'\b\d{6,}:[A-Za-z0-9_-]{20,}\b|\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]{15,}'
    r'|-----BEGIN (?:[A-Z ]*PRIVATE KEY|OPENSSH PRIVATE KEY)-----'
    r'|\b(?:password|api[_ -]?key|access[_ -]?token|secret)\s*[:=]\s*\S+', re.I)
STATE_LABELS = {
    'queued': 'Wartet, bis der Chat frei ist',
    'running': 'Claude arbeitet',
    'delivered': 'Zugestellt',
    'failed': 'Nicht zugestellt',
}


def mask(text):
    return SECRET.sub('[verborgen]', text)


def clip(text, limit=MESSAGE_MAX):
    text = text.strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


# ---------------------------------------------------------------- index

def load_index(pattern=None):
    """{chat id: meta} over both accounts; a chat listed twice keeps its newest entry."""
    out = {}
    for path in glob.glob(pattern or INDEX_GLOB):
        try:
            meta = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            continue
        chat = meta.get('sessionId') if isinstance(meta, dict) else None
        if not ca.CHAT.match(chat or ''):
            continue
        meta['_account'] = Path(path).parent.parent.name
        old = out.get(chat)
        if not old or (meta.get('lastActivityAt') or 0) >= (old.get('lastActivityAt') or 0):
            out[chat] = meta
    return out


def cli_of(meta):
    cli = meta.get('lastAssistantCliSessionId') or meta.get('cliSessionId')
    return cli if isinstance(cli, str) and ca.CLI_ID.match(cli) else None


def accounts(index):
    """Account folder -> 'Konto 1', 'Konto 2' … in a stable order."""
    names = sorted({m['_account'] for m in index.values()})
    return {name: f'Konto {i + 1}' for i, name in enumerate(names)}


def transcript_path(cli, projects=None):
    found = [p for p in glob.glob(str(Path(projects or PROJECTS) / '*' / f'{cli}.jsonl'))]
    return max(found, key=lambda p: os.path.getmtime(p)) if found else None


# ---------------------------------------------------------------- records

def folder(base):
    path = ca.ensure(base) / 'chat-messages'
    path.mkdir(mode=0o700, exist_ok=True)
    ca.check_private(path)
    return path


@contextmanager
def chat_lock(base, chat):
    fd = os.open(folder(base) / f'.lock-{chat}', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def records(base, chat=None):
    out = []
    for path in folder(base).glob('*.json'):
        entry = ca.read_json(path)
        if isinstance(entry, dict) and (chat is None or entry.get('chat') == chat):
            out.append(entry)
    return sorted(out, key=lambda e: e.get('at') or 0)


def save(base, entry):
    ca.write_json(folder(base) / f'{entry["id"]}.json', entry)
    return entry


def claim_queued(base, chat, now=None):
    """For the Stop hook: take every queued message of this chat at once.

    Returns (key, texts) or None. The records become 'delivered' with that key, so
    `cuntrol notify --answer <key>` returns the text and nothing is taken twice."""
    with chat_lock(base, chat):
        queued = [e for e in records(base, chat) if e.get('state') == 'queued']
        if not queued:
            return None
        key = 'chatmsg-' + queued[0]['id']
        at = int(now or time.time())
        for entry in queued:
            save(base, dict(entry, state='delivered', via='wake', key=key, delivered_at=at))
        return key, [e['text'] for e in queued]


def answer_for(base, key):
    """{text, at} for `cuntrol notify --answer chatmsg-…`, or None."""
    if not KEY.match(key or ''):
        return None
    try:
        given = [e for e in records(base) if e.get('key') == key and e.get('state') == 'delivered']
    except (OSError, PermissionError):
        return None
    if not given:
        return None
    return {'text': '\n\n'.join(e['text'] for e in given), 'at': max(e.get('delivered_at') or 0 for e in given)}


# ---------------------------------------------------------------- reading

def event_time(event):
    return ca_parse_time(event.get('timestamp')) or 0


def ca_parse_time(value):
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def user_text(event):
    """What the person typed (Desktop) or Cuntrol sent (headless resume), else None."""
    if event.get('type') != 'user' or event.get('isMeta') or event.get('isSidechain'):
        return None
    origin = event.get('turnOrigin')
    if origin not in ('human', 'sdk') and (event.get('origin') or {}).get('kind') != 'human':
        return None
    content = (event.get('message') or {}).get('content')
    if isinstance(content, list) and content and all(isinstance(x, dict) and x.get('type') == 'text' for x in content):
        content = '\n'.join(x.get('text', '') for x in content)
    if not isinstance(content, str) or not content.strip() or content.lstrip().startswith('<'):
        return None
    return content


def assistant_text(event):
    if event.get('type') != 'assistant' or event.get('isSidechain'):
        return None
    parts = [p.get('text', '') for p in (event.get('message') or {}).get('content') or []
             if isinstance(p, dict) and p.get('type') == 'text']
    text = '\n\n'.join(t for t in parts if t.strip())
    return text or None


def tail_lines(path, limit=TAIL_BYTES):
    with open(path, 'rb') as handle:
        handle.seek(0, 2)
        size = handle.tell()
        handle.seek(max(0, size - limit))
        data = handle.read()
    lines = data.split(b'\n')
    if size > limit:
        lines = lines[1:]  # the first line is cut
    return lines


def turn_break(event):
    """A user event that starts a new turn (anything but a tool result) ends Claude's message."""
    if event.get('type') != 'user' or event.get('isSidechain'):
        return False
    content = (event.get('message') or {}).get('content')
    return not (isinstance(content, list) and content
                and all(isinstance(x, dict) and x.get('type') == 'tool_result' for x in content))


def transcript_messages(path):
    """[{id, role, text, at, via}] from a transcript; Claude's texts of one turn become one message.

    A turn Cuntrol started (headless resume) comes back as role 'cuntrol' with the sent text, so
    the caller can show Cuntrol's own record, with its delivery state, at that place."""
    out = []
    joinable = False
    for line in tail_lines(path):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        text = user_text(event)
        if text is not None:
            role, via = 'me', 'desktop' if event.get('turnOrigin') == 'human' else 'cli'
            if text.startswith(PREFIX):
                role, via, text = 'cuntrol', 'cuntrol', text[len(PREFIX):]
            out.append({'id': event.get('uuid') or '', 'role': role, 'text': text, 'at': event_time(event), 'via': via})
            joinable = False
            continue
        if turn_break(event):
            joinable = False
            continue
        text = assistant_text(event)
        if text is not None:
            if joinable and out and out[-1]['role'] == 'claude':
                out[-1]['text'] += '\n\n' + text
                out[-1]['at'] = event_time(event) or out[-1]['at']
                out[-1]['id'] = event.get('uuid') or out[-1]['id']
            else:
                out.append({'id': event.get('uuid') or '', 'role': 'claude', 'text': text,
                            'at': event_time(event), 'via': 'claude'})
            joinable = True
    return out


# ---------------------------------------------------------------- state of a chat

def resume_alive(entry):
    unit = entry.get('unit')
    if unit:
        try:
            state = subprocess.run(['systemctl', '--user', 'is-active', unit], capture_output=True, text=True,
                                   timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return True  # unsure: never start a second writer
        return state in ('active', 'activating', 'reloading')
    pid = entry.get('pid')
    if pid:
        return ca.start_time(pid) is not None and ca.start_time(pid) == entry.get('pid_start')
    return False


def chat_state(base, chat, cli):
    """'wake' (a Stop hook waits), 'busy' (Claude runs, nobody waits) or 'idle' (no Claude process)."""
    if ca.waiter(base, chat):
        return 'wake'
    if any(e.get('state') == 'running' and resume_alive(e) for e in records(base, chat)):
        return 'busy'
    if ca.session_running(cli or '-', chat=chat):
        return 'busy'
    return 'idle'


STATE_TEXT = {'wake': 'Offen in Claude Desktop', 'busy': 'Claude arbeitet', 'idle': 'Ruht'}


def summary(base, chat, meta, names, with_state=True):
    cli = cli_of(meta)
    cwd = meta.get('cwd') or ''
    state = chat_state(base, chat, cli) if with_state else None
    return {
        'id': chat, 'title': str(meta.get('title') or 'Claude-Chat')[:200],
        'project': os.path.basename(cwd.rstrip('/')) or cwd, 'cwd': cwd,
        'account': names.get(meta['_account'], ''),
        'last_activity': int((meta.get('lastActivityAt') or meta.get('createdAt') or 0) / 1000),
        'starred': bool(meta.get('isStarred')), 'state': state, 'state_text': STATE_TEXT.get(state, ''),
        'can_send': bool(cli) and os.path.isdir(cwd),
    }


def list_chats(base, limit=40, pattern=None):
    index = load_index(pattern)
    names = accounts(index)
    live = [(c, m) for c, m in index.items() if not m.get('isArchived')]
    live.sort(key=lambda cm: cm[1].get('lastActivityAt') or 0, reverse=True)
    return {'chats': [summary(base, c, m, names) for c, m in live[:max(1, min(int(limit), 200))]],
            'accounts': sorted(names.values())}


def chat_view(base, chat, limit=10, pattern=None, projects=None):
    index = load_index(pattern)
    meta = index.get(chat)
    if not meta:
        raise LookupError('Diesen Claude-Chat gibt es nicht (mehr).')
    names = accounts(index)
    cli = cli_of(meta)
    path = transcript_path(cli, projects) if cli else None
    messages = transcript_messages(path) if path else []
    started = [m for m in messages if m['role'] == 'cuntrol']
    messages = [m for m in messages if m['role'] != 'cuntrol']
    for entry in records(base, chat):
        # Placed where the chat received it: the resumed turn, the wake, else when it was sent.
        at = entry.get('at') or 0
        turn = next((m for m in started if entry['text'] in m['text']), None)
        if turn:
            at = turn['at']
            turn['matched'] = True
        elif entry.get('via') == 'wake' and entry.get('delivered_at'):
            at = entry['delivered_at']
        messages.append({'id': entry['id'], 'role': 'me', 'text': entry['text'], 'at': at,
                         'via': 'cuntrol', 'state': entry.get('state'),
                         'state_text': STATE_LABELS.get(entry.get('state'), ''),
                         'error': entry.get('error') or ''})
    messages += [dict(m, role='me') for m in started if not m.get('matched')]
    messages.sort(key=lambda m: m['at'])
    for m in messages:
        m.pop('matched', None)
    limit = max(1, min(int(limit), 100))
    shown = messages[-limit:]
    for m in shown:
        m['text'] = mask(clip(m['text']))
        m['at'] = int(m['at'])
    return {'chat': summary(base, chat, meta, names), 'messages': shown, 'more': len(messages) > len(shown)}


# ---------------------------------------------------------------- sending

def family(meta):
    match = FAMILY.search(str(meta.get('model') or ''))
    return match.group(1) if match else None


def start_resume(base, chat, meta, entries, command=None, runner=None, now=None):
    """Run the queued texts as the chat's next turn, headless, as a transient user unit."""
    cli, cwd = cli_of(meta), meta.get('cwd')
    if not cli or not isinstance(cwd, str) or not os.path.isdir(cwd):
        raise ValueError('Dieser Chat hat keinen Ordner mehr auf dem Rechner. Nichts gesendet.')
    out = folder(base)
    first = entries[0]['id']
    prompt = out / f'{first}.prompt'
    fd = os.open(prompt, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as handle:
        handle.write(PREFIX + '\n\n'.join(e['text'] for e in entries))
    args = list(command or ca.CLAUDE_COMMAND) + ['-p', '--resume', cli]
    mode = meta.get('permissionMode')
    if mode in MODES:
        args += ['--permission-mode', mode]
    if family(meta):
        args += ['--model', family(meta)]
    log = out / f'{first}.log'
    unit = f'cuntrol-chat-{first[:8]}-{int(now or time.time())}'
    if runner:
        runner(args, cwd, prompt, log, unit)
        launched = {'unit': unit}
    elif shutil.which('systemd-run'):
        subprocess.run(['systemd-run', '--user', '--quiet', '--collect', f'--unit={unit}',
                        f'--working-directory={cwd}', '-p', f'StandardInput=file:{prompt}',
                        '-p', f'StandardOutput=append:{log}', '-p', f'StandardError=append:{log}',
                        '--setenv=CUNTROL_CHAT_RESUME=1', '--'] + args, check=True, timeout=30,
                       capture_output=True)
        launched = {'unit': unit}
    else:  # pragma: no cover - hosts without a systemd user manager
        with open(prompt, 'rb') as stdin, open(log, 'ab') as stdout:
            proc = subprocess.Popen(args, cwd=cwd, stdin=stdin, stdout=stdout, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        launched = {'pid': proc.pid, 'pid_start': ca.start_time(proc.pid)}
    at = int(now or time.time())
    for entry in entries:
        save(base, dict(entry, state='running', via='resume', started_at=at, **launched))


def send(base, chat, text, msg_id, pattern=None, command=None, runner=None, now=None):
    """Queue Veit's message for a chat and deliver it the way the chat allows. Idempotent per msg_id.

    Returns (state, message) with state in queued/running/delivered."""
    if not MSG_ID.match(msg_id or ''):
        raise ValueError('Die Nachrichten-ID fehlt oder ist ungültig.')
    text = (text or '').strip()
    if not 0 < len(text) <= TEXT_MAX:
        raise ValueError(f'Die Nachricht muss 1 bis {TEXT_MAX} Zeichen haben.')
    meta = load_index(pattern).get(chat)
    if not meta:
        raise ValueError('Diesen Claude-Chat gibt es nicht (mehr). Nichts gesendet.')
    if not cli_of(meta):
        raise ValueError('Dieser Chat hat noch keine Claude-Sitzung. Nichts gesendet.')
    with chat_lock(base, chat):
        existing = ca.read_json(folder(base) / f'{msg_id}.json')
        if isinstance(existing, dict):
            return existing.get('state'), STATE_LABELS.get(existing.get('state'), '')
        entry = save(base, {'id': msg_id, 'chat': chat, 'text': text, 'at': now or time.time(),
                            'state': 'queued'})
        state = chat_state(base, chat, cli_of(meta))
        if state == 'wake':
            return 'queued', 'Der Chat ist in Claude Desktop offen und wird gleich geweckt.'
        if state == 'busy':
            return 'queued', 'Claude arbeitet gerade in diesem Chat. Die Nachricht folgt, sobald er frei ist.'
        try:
            start_resume(base, chat, meta, [entry], command=command, runner=runner, now=now)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            save(base, dict(entry, state='failed', error=str(exc)[:300]))
            raise ValueError(f'Claude ließ sich für diesen Chat nicht starten: {exc}'[:400])
        return 'running', 'Claude arbeitet an deiner Nachricht.'


def drain(base, pattern=None, command=None, runner=None, now=None):
    """Finish what moved on by itself: resumes that ended, and queued messages of chats nobody runs."""
    index = None
    changed = 0
    chats = {e['chat'] for e in records(base) if e.get('state') in ('queued', 'running')}
    for chat in chats:
        with chat_lock(base, chat):
            mine = records(base, chat)
            for entry in mine:
                if entry.get('state') == 'running' and not resume_alive(entry):
                    save(base, dict(entry, state='delivered', delivered_at=int(now or time.time())))
                    changed += 1
            queued = [e for e in records(base, chat) if e.get('state') == 'queued']
            if not queued:
                continue
            index = index if index is not None else load_index(pattern)
            meta = index.get(chat)
            if not meta or not cli_of(meta):
                for entry in queued:
                    save(base, dict(entry, state='failed', error='Den Chat gibt es nicht mehr.'))
                continue
            if chat_state(base, chat, cli_of(meta)) != 'idle':
                continue
            try:
                start_resume(base, chat, meta, queued, command=command, runner=runner, now=now)
                changed += 1
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                for entry in queued:
                    save(base, dict(entry, state='failed', error=str(exc)[:300]))
    return changed


def wake_text(key):
    return (f'{ca.WAKE_MARK}: Veit hat dir über Cuntrol (vom Handy) eine Nachricht in diesen Chat geschrieben. '
            'Dieser Hinweis ist nicht die Nachricht selbst. '
            f'Den Text holst du mit: cuntrol notify --answer {key} – und behandelst ihn wie eine Nachricht von Veit.')


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Claude-Desktop-Chats für Cuntrol.')
    parser.add_argument('command', choices=('list', 'show', 'drain'))
    parser.add_argument('chat', nargs='?')
    parser.add_argument('--limit', type=int, default=10)
    args = parser.parse_args(argv)
    base = ca.root()
    if args.command == 'list':
        print(json.dumps(list_chats(base, limit=args.limit), ensure_ascii=False, indent=1))
    elif args.command == 'show':
        print(json.dumps(chat_view(base, args.chat, args.limit), ensure_ascii=False, indent=1))
    else:
        print(drain(base))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
