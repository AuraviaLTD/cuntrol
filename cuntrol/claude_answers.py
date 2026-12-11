"""Answers to Claude Desktop questions, given on a Cuntrol card.

Nothing outside Claude Desktop can type into a chat. A Claude Code Stop hook can
wake one, though: `cuntrol.claude_wait` runs as an `asyncRewake` Stop hook. When a
turn ends with an open `wrap_up` question (or with open `cuntrol notify` cards
from that chat), it registers here as the chat's *waiter* and waits in the
background. The inbox writes the owner's answer into this folder; the waiter
claims it, records the delivery and exits with code 2, which wakes the chat with
the answer as hook feedback.

The folder speaks with the owner's voice into Claude sessions, so it is private
(0700, files 0600, owned by this user) and only the inbox writes answers into it,
after its own login, CSRF and instance checks. Answers are passed as files,
never through a shell.

Layout under `root` (default `~/.local/state/cuntrol-inbox/claude`):

* `waiters/<chat>.json`: the live waiter of a chat (pid, its start time, the
  questions and notify cards it waits for). Alive only while that exact process
  runs; a stale file means "nobody waits".
* `answers/<tool_id>.json`: an answer not yet picked up.
* `delivered/<tool_id>.json`: an answer the waiter handed to the chat. The
  feeder closes the card with it; the inbox shows "Zugestellt".
* `delivered/notify-…json`: a notify answer the waiter handed to the chat, so it
  is not delivered twice.

Standard library only: the hook must start fast in any Python.
"""
import glob
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(os.environ.get('CUNTROL_CLAUDE_ANSWERS', Path.home() / '.local/state/cuntrol-inbox/claude'))
CHAT = re.compile(r'^local_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
TOOL = re.compile(r'^toolu_[A-Za-z0-9_-]{8,80}$')
NOTIFY_ID = re.compile(r'^notify-[a-z0-9-]{1,120}$')
WAITER_MARK = 'cuntrol.claude_wait'
# Opens every wake text. Claude Code shows a wake as a background notification, not as the
# owner's words, so the wake only points at the answer; the chat fetches it with
# `cuntrol notify --answer KEY`, the command Veit's own instructions name for his answers.
# The feeder treats a turn with this mark like an answer: it closes the open wrap_up questions.
WAKE_MARK = 'Neue Antwort in Cuntrol'
ANSWER_MAX = 4000
# Claude Desktop's session index: per chat its CLI session (`cliSessionId`) and folder (`cwd`).
SESSION_INDEX = os.environ.get('CUNTROL_CLAUDE_INDEX_GLOB',
                               str(Path.home() / '.config/Claude/claude-code-sessions/*/*/{chat}.json'))
CLI_ID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
CLAUDE_COMMAND = [str(Path.home() / '.local/bin/claude')]

# wrap_up buttons that are app actions carry no label; as an answer they become a sentence.
ACTION_ANSWERS = {
    'commit': 'Ja, committen.', 'create_pr': 'Ja, PR erstellen.', 'merge': 'Ja, mergen.',
    'verify': 'Ja, prüfen.', 'archive': 'Ja, archivieren.', 'fix_ci': 'Ja, CI reparieren.',
    'resolve_conflicts': 'Ja, Konflikte lösen.', 'address_comments': 'Ja, Kommentare bearbeiten.',
}


def root(path=None):
    return Path(path) if path else ROOT


def ensure(base):
    """Create the private folders; refuse a folder someone else owns or others can read."""
    base = Path(base)
    for sub in ('', 'waiters', 'answers', 'delivered'):
        folder = base / sub
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        check_private(folder)
    return base


def check_private(path):
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f'{path} ist nicht privat (Besitzer, Rechte oder Link).')


def write_json(path, data):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path):
    """A private JSON object this user wrote, or None."""
    try:
        check_private(path)
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def safe_name(text):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', str(text))[:160]


# ---------------------------------------------------------------- processes

def start_time(pid):
    """The process start time in clock ticks (field 22 of /proc/<pid>/stat), or None."""
    try:
        raw = Path(f'/proc/{int(pid)}/stat').read_text()
    except (OSError, ValueError, TypeError):
        return None
    try:
        return int(raw[raw.rindex(')') + 2:].split()[19])
    except (ValueError, IndexError):
        return None


def is_waiter_process(pid, started):
    """True when `pid` is still the very waiter that registered (not a reused pid)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or start_time(pid) != started:
        return False
    try:
        cmdline = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
    except OSError:
        return False
    return WAITER_MARK in cmdline


# ---------------------------------------------------------------- waiters

def register(base, chat, questions, notify, pid=None, cli=None, now=None, messages=False):
    """Write this process as the chat's waiter. `questions`: [{tool_id, question}], `notify`: [{id, asked, question}].
    `messages`: it also takes messages written from Cuntrol (cuntrol.claude_chats); older waiters do not."""
    pid = pid or os.getpid()
    entry = {'chat': chat, 'pid': pid, 'started': start_time(pid), 'cli': cli, 'since': int(now or time.time()),
             'questions': questions, 'notify': notify, 'messages': bool(messages)}
    write_json(Path(base) / 'waiters' / f'{chat}.json', entry)
    return entry


def unregister(base, chat, pid=None):
    path = Path(base) / 'waiters' / f'{chat}.json'
    entry = read_json(path)
    if entry and entry.get('pid') == (pid or os.getpid()):
        try:
            path.unlink()
        except OSError:
            pass


def waiter(base, chat):
    """The chat's live waiter entry, or None when nobody waits."""
    if not isinstance(chat, str) or not CHAT.match(chat):
        return None
    entry = read_json(Path(base) / 'waiters' / f'{chat}.json')
    if not entry or not is_waiter_process(entry.get('pid'), entry.get('started')):
        return None
    return entry


def waits_for(base, chat, tool_id):
    entry = waiter(base, chat)
    return bool(entry) and any(isinstance(q, dict) and q.get('tool_id') == tool_id for q in entry.get('questions') or [])


# ---------------------------------------------------------------- answers

def put_answer(base, chat, tool_id, card, question, text, now=None):
    """Store the owner's answer for the waiter. Raises ValueError for anything malformed."""
    if not CHAT.match(chat or '') or not TOOL.match(tool_id or ''):
        raise ValueError('Diese Karte gehört zu keiner Frage aus einem Claude-Chat.')
    text = (text or '').strip()
    if not 0 < len(text) <= ANSWER_MAX:
        raise ValueError(f'Die Antwort muss 1 bis {ANSWER_MAX} Zeichen haben.')
    base = ensure(base)
    entry = {'chat': chat, 'tool_id': tool_id, 'card': card, 'question': question, 'text': text,
             'at': int(now or time.time())}
    write_json(base / 'answers' / f'{tool_id}.json', entry)
    return entry


def pending_answer(base, tool_id):
    return read_json(Path(base) / 'answers' / f'{tool_id}.json') if TOOL.match(tool_id or '') else None


def claim_answer(base, tool_id, chat):
    """Take the stored answer for delivery, exactly once: (entry) or None."""
    path = Path(base) / 'answers' / f'{tool_id}.json'
    entry = read_json(path)
    if not entry or entry.get('chat') != chat or entry.get('tool_id') != tool_id:
        return None
    claimed = path.with_name(f'.{path.name}.{os.getpid()}.claimed')
    try:
        os.rename(path, claimed)  # atomic: a second waiter finds nothing
    except OSError:
        return None
    try:
        claimed.unlink()
    except OSError:
        pass
    return entry


def mark_delivered(base, name, entry, now=None):
    data = dict(entry, delivered_at=int(now or time.time()), pid=os.getpid())
    write_json(Path(base) / 'delivered' / f'{safe_name(name)}.json', data)
    return data


def delivered(base, tool_id):
    return read_json(Path(base) / 'delivered' / f'{safe_name(tool_id)}.json') if tool_id else None


def notify_delivered_name(card_id, reply_at):
    return f'{card_id}-{int(reply_at)}'


def answer_options(actions):
    """The wrap_up buttons as answer texts: a reply label as is, an app action as a sentence, else nothing."""
    out = []
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        label = action.get('label') if isinstance(action.get('label'), str) else ''
        text = label.strip() if label.strip() and not action.get('action') else ACTION_ANSWERS.get(action.get('action'), '')
        if text:
            out.append(text)
    return out


# ---------------------------------------------------------------- a chat nobody waits in

def chat_session(chat, index=None):
    """(CLI session id, folder) of a Desktop chat from the app's session index, or None."""
    if not CHAT.match(chat or ''):
        return None
    for path in glob.glob((index or SESSION_INDEX).format(chat=chat)):
        try:
            meta = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            continue
        cli = meta.get('lastAssistantCliSessionId') or meta.get('cliSessionId')
        cwd = meta.get('cwd')
        if meta.get('sessionId') == chat and isinstance(cli, str) and CLI_ID.match(cli) \
                and isinstance(cwd, str) and os.path.isdir(cwd):
            return cli, cwd
    return None


def session_running(cli, proc='/proc', chat=None):
    """True while a claude process runs this CLI session or this Desktop chat.

    Desktop resumes a chat with --resume=<id>, but starts a new one without it; every claude
    process it starts carries CLAUDE_CODE_HOST_SESSION_ID=<chat>. A claude started from the
    chat's own shell inherits that variable too, which errs on the safe side (no second writer)."""
    host = f'CLAUDE_CODE_HOST_SESSION_ID={chat}'.encode() if chat else None
    for entry in os.scandir(proc):
        if not entry.name.isdigit():
            continue
        try:
            with open(os.path.join(entry.path, 'cmdline'), 'rb') as handle:
                args = handle.read().decode(errors='replace').split('\0')
        except OSError:
            continue
        if host and args and os.path.basename(args[0]) == 'claude':
            try:
                with open(os.path.join(entry.path, 'environ'), 'rb') as handle:
                    if host in handle.read().split(b'\0'):
                        return True
            except OSError:
                pass
        for i, arg in enumerate(args):
            if arg in (f'--resume={cli}', f'--session-id={cli}') or (
                    arg in ('--resume', '-r', '--session-id') and i + 1 < len(args) and args[i + 1] == cli):
                return True
    return False


def resume_text(question, text):
    return f'Antwort von Veit über Cuntrol auf deine Frage „{question}“:\n\n{text}'


def resume(base, chat, tool_id, card, question, text, cli, cwd, command=None, now=None):
    """Continue a chat whose Claude process is gone: `claude -p --resume <cli>` with the answer as
    the next message, in the chat's folder, in the background. Records the delivery like a waiter."""
    if not CHAT.match(chat or '') or not TOOL.match(tool_id or '') or not CLI_ID.match(cli or ''):
        raise ValueError('Diese Karte gehört zu keiner Frage aus einem Claude-Chat.')
    text = (text or '').strip()
    if not 0 < len(text) <= ANSWER_MAX:
        raise ValueError(f'Die Antwort muss 1 bis {ANSWER_MAX} Zeichen haben.')
    base = ensure(base)
    logs = base / 'resumed'
    logs.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(logs / f'{tool_id}.log', os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, 'ab') as log:
        proc = subprocess.Popen(list(command or CLAUDE_COMMAND) + ['-p', '--resume', cli, resume_text(question, text)],
                                cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
    entry = {'chat': chat, 'tool_id': tool_id, 'card': card, 'question': question, 'text': text,
             'at': int(now or time.time()), 'via': 'resume', 'resume_pid': proc.pid}
    return mark_delivered(base, tool_id, entry, now)
