"""`cuntrol notify`: put one question for the owner into Cuntrol and ring the phone.

    cuntrol notify -t <Projekt> -p <Frage> [--url https://…] [--details TEXT] [--key KEY] [--priority urgent|normal|low]
                   [--area veit|auravia|projekte]
    cuntrol notify --done KEY
    cuntrol notify --answer KEY
    cuntrol notify --list

Writes one private checkpoint record into the notify source (a folder that
Cuntrol's config lists with `"replies": false`, so a card never inherits the
Codex intake thread). The cockpit imports it within a second; its FCM loop then
wakes the Android app, which shows the card under "Für mich" and opens exactly
this card on a tap. No content goes through Google.

Unlike `happy notify`, it reports failure: the record is checked alone with the
cockpit's own reader before it is written (one invalid file would stop the whole
source), it is written atomically, and by default the command waits until the
cockpit has imported the card and its push loop has taken it up. Exit codes:
0 delivered to the cockpit and push loop, 1 error (nothing written), 3 written
but not confirmed in time (the card stays; check `systemctl --user status cuntrol`).

`--key` makes a card idempotent: the same key updates the same card, and only a
changed question rings again. Without a key every call is a new card.

`--priority` sets one of Cuntrol's three levels: `urgent` (Dringend, on top),
`normal` (the default) or `low` (Egal: folded away at the bottom of "Für mich",
not counted and never rung). A low card therefore waits only for the import, not
for a push. `--urgency` stays for older callers and also accepts `critical`.

Runs with the cockpit's venv; standard library plus `cuntrol.sources`.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
TREE = Path(os.environ.get('CUNTROL_TREE', HOME / 'git/cuntrol'))
RECORDS = Path(os.environ.get('CUNTROL_NOTIFY_RECORDS', HOME / '.local/state/cuntrol-notify/records'))
STATE = Path(os.environ.get('CUNTROL_STATE', HOME / '.local/state/cuntrol'))
PREFIX = 'notify-'
KEEP_DONE_DAYS = 7
URGENCIES = ('normal', 'urgent', 'critical', 'low')
PRIORITIES = ('urgent', 'normal', 'low')

try:
    from cuntrol.sources import read_records
except ImportError:  # installed as a single file next to the live tree
    sys.path.insert(0, str(TREE))
    from cuntrol.sources import read_records
from cuntrol.attachments import FILE_TYPES, MAX_FILE_BYTES, normalize_attachments
from cuntrol import claude_answers, claude_chats


def now_iso(ts=None):
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def slug(text, limit=60):
    value = re.sub(r'[^a-z0-9]+', '-', str(text).lower()).strip('-')
    return value[:limit].strip('-') or 'karte'


def clip(text, limit):
    text = str(text or '').strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def one_line(text, limit):
    return clip(' '.join(str(text or '').split()), limit)


def card_id(key=None, project='', at=None):
    if key:
        return PREFIX + slug(key, 100)
    stamp = datetime.fromtimestamp(at or time.time(), timezone.utc).strftime('%Y%m%d-%H%M%S')
    return f'{PREFIX}{slug(project, 30)}-{stamp}-{secrets.token_hex(2)}'


def claude_chat():
    """The Claude Desktop chat this command runs in, if any: (id, title)."""
    chat = os.environ.get('CLAUDE_CODE_HOST_SESSION_ID', '')
    if not re.fullmatch(r'local_[0-9a-f-]{36}', chat):
        return None, None
    for meta in HOME.glob(f'.config/Claude/claude-code-sessions/*/*/{chat}.json'):
        try:
            return chat, one_line(json.loads(meta.read_text()).get('title'), 120) or None
        except (OSError, ValueError):
            break
    return chat, None


def build(project, question, url=None, details=None, key=None, urgency='normal', next_step=None,
          source='cuntrol notify', at=None):
    at = at or time.time()
    chat, chat_title = claude_chat() if source == 'cuntrol notify' else (None, None)
    lines = [clip(details, 9000)] if details else []
    if chat:
        lines.append(f'Gefragt im Claude-Desktop-Chat „{chat_title or chat}“ ({chat}). '
                     'Antwort im Chat geben; im Posteingang öffnet „Auf srv0 öffnen“ ihn auf srv0.')
    record = {
        'id': card_id(key, project, at), 'kind': 'Execution', 'visibility': 'private',
        'title': one_line(question, 200), 'project': one_line(project, 80) or 'Cuntrol',
        'status': 'Waiting', 'needs_owner': True,
        'outcome': clip(question, 4000),
        'waiting_on': 'Veit',
        'next': one_line(next_step, 300) if next_step else ('Link öffnen und dort antworten.' if url else
                                                           'Im Chat antworten; danach diese Karte archivieren.' if chat else
                                                           'Ansehen, erledigen, dann archivieren.'),
        'verified_at': now_iso(at),
        'evidence': f'Quelle: {one_line(source, 80)}; angelegt {now_iso(at)}' + (f'; chat={chat}' if chat else ''),
    }
    if url:
        record['source_url'] = url
    if lines:
        record['details'] = '\n\n'.join(lines)
    if urgency and urgency != 'normal':
        record['urgency'] = urgency
    return record


MAX_FILES = 8
# A file named in the question ("Vorschau: ~/Documents/x/contact-sheet.jpg", "output/angebot.pdf").
FILE_IN_TEXT = re.compile(r'(?:^|(?<=[\s„"\'`(\[<]))((?:~|\.{1,2})?/?[^\s"\'`<>()\[\]„“*|]+\.(?:'
                          + '|'.join(sorted(e[1:] for e in FILE_TYPES)) + r'))(?=$|[\s"\'`<>()\[\]„“.,;:!?])', re.I)
PRIVATE_PART = re.compile(r'^\.(?:ssh|gnupg|password-store|aws|kube)$|secret|token|passw|credential|\.env$', re.I)


def named_files(texts, cwd=None):
    """Files the question names that exist on this machine, in order, at most eight."""
    cwd = Path(cwd or os.getcwd())
    found = []
    for text in texts:
        for match in FILE_IN_TEXT.finditer(text or ''):
            token = match.group(1)
            if '://' in token or token.startswith('www.'):
                continue
            path = Path(token).expanduser()
            if not path.is_absolute():
                path = cwd / path
            if path not in found:
                found.append(path)
    return [p for p in found if usable(p)][:MAX_FILES]


def usable(path):
    try:
        path = Path(path).resolve()
        return (path.is_file() and path.suffix.lower() in FILE_TYPES and 0 < path.stat().st_size <= MAX_FILE_BYTES
                and not any(PRIVATE_PART.search(part) for part in path.parts[1:]))
    except OSError:
        return False


def attach(record, files, records_dir=None):
    """Copy FILES next to the card (records/assets/<id>/) and list them as its attachments:
    pictures show on the card, everything else opens from it. Unchanged copies stay as they are,
    so the links of a card that is sent again keep working."""
    records_dir = Path(records_dir or RECORDS)
    folder = records_dir / 'assets' / record['id']
    items, keep = [], set()
    for index, source in enumerate(files[:MAX_FILES]):
        source = Path(source).expanduser().resolve()
        if not usable(source):
            raise ValueError(f'Datei nicht anhängbar: {source.name} (fehlt, zu groß oder Typ nicht erlaubt).')
        name = re.sub(r'[^\w.+-]+', '-', source.name).strip('-.') or f'datei{source.suffix.lower()}'
        target = folder / f'{index + 1}-{name}'
        keep.add(target.name)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not (target.is_file() and target.stat().st_size == source.stat().st_size and target.read_bytes() == source.read_bytes()):
            tmp = folder / f'.{target.name}.part'
            shutil.copyfile(source, tmp)
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        relative = f'assets/{record["id"]}/{target.name}'
        title = source.name[:120]
        for kind in ('image', 'video', 'file') if source.suffix.lower() in ('.png', '.jpg', '.jpeg') else \
                (('video', 'file') if source.suffix.lower() == '.mp4' else ('file',)):
            item = {'type': kind, 'title': title, 'path': relative}
            if kind in ('image', 'video'):
                item['alt'] = title
            else:
                item['name'] = source.name[:160]
            try:  # a picture the cockpit cannot show inline (too big, unusual PNG) still opens as a file
                normalize_attachments([item], str(records_dir), record['id'], 'private', None)
            except (OSError, ValueError):
                continue
            items.append(item)
            break
    if folder.is_dir():
        for old in folder.iterdir():
            if old.name not in keep:
                old.unlink(missing_ok=True)
    if items:
        record['attachments'] = items
    else:
        record.pop('attachments', None)
    return record


def check(record, records_dir=None):
    """The cockpit rejects a whole source for one bad record: check this one alone first."""
    if not record.get('id', '').startswith(PREFIX):
        raise ValueError('Eine Notify-Karte braucht eine ID mit dem Präfix notify-.')
    files = record.get('attachments')
    if files:  # they live next to the real records, not in the temporary folder
        normalize_attachments(files, str(Path(records_dir or RECORDS)), record['id'], 'private', None)
        record = {k: v for k, v in record.items() if k != 'attachments'}
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, 'r.json').write_text(json.dumps(record, ensure_ascii=False))
        cards = read_records({'sources': [{'name': 'check', 'path': tmp, 'visibility': 'private', 'replies': False}]})
    if len(cards) != 1 or cards[0].get('thread_id') or cards[0].get('choices'):
        raise ValueError('Die Karte würde nicht als reine Meldung ankommen.')
    return cards[0]


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.tmp-', suffix='.part')  # not *.json: never read half-written
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def log(action, record):
    entry = {'at': now_iso(), 'action': action, 'id': record['id'], 'project': record.get('project')}
    try:
        with open(RECORDS.parent / 'log.jsonl', 'a') as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + '\n')
    except OSError:
        pass


def tidy(records_dir, now=None):
    """Drop done cards after a week, so the folder stays small."""
    now = now or time.time()
    for path in records_dir.glob(PREFIX + '*.json'):
        try:
            record = json.loads(path.read_text())
            if record.get('status') == 'Done' and now - path.stat().st_mtime > KEEP_DONE_DAYS * 86400:
                path.unlink()
                shutil.rmtree(records_dir / 'assets' / record['id'], ignore_errors=True)
        except (OSError, ValueError):
            continue


def save(record, records_dir=None):
    records_dir = Path(records_dir or RECORDS)
    check(record, records_dir)
    path = records_dir / (record['id'] + '.json')
    data = json.dumps(record, ensure_ascii=False, indent=1, sort_keys=True)
    try:
        if path.read_text() == data:
            return path, False
    except OSError:
        pass
    write_atomic(path, data)
    os.chmod(records_dir, 0o700)
    tidy(records_dir)
    return path, True


def resolve(key, records_dir=None):
    """Card id for KEY: the -k key the card was made with, or the card id itself.

    card_id() always adds the prefix, so a key that already starts with "notify-" made a card
    "notify-notify-…". Look that card up first, or --answer and --done never find it.
    """
    records_dir = Path(records_dir or RECORDS)
    made = card_id(key)
    if not key.startswith(PREFIX) or (records_dir / (made + '.json')).exists():
        return made
    return key


def done(key, records_dir=None, outcome=None):
    records_dir = Path(records_dir or RECORDS)
    rid = resolve(key, records_dir)
    path = records_dir / (rid + '.json')
    record = json.loads(path.read_text())
    record.update(status='Done', needs_owner=False, next='Erledigt.', verified_at=now_iso())
    if outcome:
        record['outcome'] = clip(outcome, 4000)
    save(record, records_dir)
    return record


def answer(key, state=None):
    """Veit's newest answer on the card, given on the card in Cuntrol (web or app), or None.

    The cockpit stores it like any reply (cuntrol/card_answers.py, route "notify"); this
    reads the cockpit database read-only, like `confirm`. A `toolu_…` key is a Claude
    chat's wrap_up question answered on its Claude card (cuntrol.claude_answers).
    """
    if claude_answers.TOOL.match(key):
        # A wrap_up question answered on its Claude card (cuntrol.claude_wait woke the chat for it).
        given = claude_answers.delivered(claude_answers.ROOT, key)
        if not given or not isinstance(given.get('text'), str):
            return None
        return {'id': key, 'answer': given['text'], 'at': now_iso(given.get('delivered_at') or given.get('at'))}
    if claude_chats.KEY.match(key):
        # A message Veit wrote into this chat from Cuntrol; the Stop hook woke the chat for it.
        given = claude_chats.answer_for(claude_answers.ROOT, key)
        return {'id': key, 'answer': given['text'], 'at': now_iso(given['at'])} if given else None
    rid = resolve(key)
    state = Path(state or STATE)
    with sqlite3.connect(f'file:{state / "cuntrol.sqlite3"}?mode=ro', uri=True, timeout=5) as db:
        row = db.execute("SELECT body,at FROM replies WHERE card=? AND state IN ('delivered','demo') "
                         "ORDER BY at DESC LIMIT 1", (rid,)).fetchone()
    return {'id': rid, 'answer': row[0], 'at': now_iso(row[1])} if row else None


def push_key(card):
    """The key Cuntrol's FCM loop uses for an open cockpit question (app_api.AppPush.open_questions)."""
    return 'c:' + hashlib.sha256('\0'.join([card['id'], card.get('title', ''), card.get('next', ''),
                                             '\1'.join(card.get('choices') or [])]).encode()).hexdigest()[:32]


def confirm(card, timeout=45, state=None, push=True):
    """Wait until the cockpit imported the card and its push loop noted it. Returns (imported, pushed).
    With push=False (priority low: never rung) it waits for the import only; pushed is then False."""
    state = Path(state or STATE)
    key = push_key(card)
    imported = pushed = False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not imported:
            try:
                with sqlite3.connect(f'file:{state / "cuntrol.sqlite3"}?mode=ro', uri=True, timeout=2) as db:
                    imported = db.execute('SELECT 1 FROM cards WHERE id=?', (card['id'],)).fetchone() is not None
            except sqlite3.Error:
                pass
        if imported and not push:
            return True, False
        if imported and not pushed:
            try:
                data = json.loads((state / 'app-push.json').read_text())
                pushed = key in data.get('notified', {})
                if not data.get('devices'):
                    return imported, None  # no phone registered: nothing to push to
            except (OSError, ValueError):
                pass
        if imported and pushed:
            break
        time.sleep(1)
    return imported, pushed


def push_errors(since):
    """FCM failures the cockpit logged since `since` (it logs only failures, never content)."""
    import subprocess
    try:
        out = subprocess.run(['journalctl', '--user', '-u', 'cuntrol.service', '--since', f'@{int(since)}', '-o', 'cat',
                              '--no-pager'], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [line for line in out.splitlines() if line.startswith('app push:')]


def main(argv=None):
    parser = argparse.ArgumentParser(prog='cuntrol notify', description=__doc__.splitlines()[0])
    parser.add_argument('-t', '--project', help='Projekt, z. B. helio-web')
    parser.add_argument('-p', '--question', help='die konkrete Frage samt Empfehlung')
    parser.add_argument('-u', '--url', help='HTTPS-Link, den die Karte als „Quelle öffnen“ zeigt')
    parser.add_argument('-d', '--details', help='längerer Text auf der Karte; "-" liest von stdin')
    parser.add_argument('-f', '--file', action='append', default=[], metavar='PFAD',
                        help='Datei zur Abnahme anhängen (Bild, PDF, Video …); mehrfach möglich. '
                             'Pfade, die in Frage oder Details stehen, werden auch erkannt.')
    parser.add_argument('-k', '--key', help='feste Kennung: dieselbe Kennung aktualisiert dieselbe Karte')
    parser.add_argument('-n', '--next', dest='next_step', help='nächster Schritt (Standard passend zum Link)')
    parser.add_argument('--priority', '--prio', choices=PRIORITIES,
                        help='urgent (Dringend), normal (Standard) oder low (Egal: eingeklappt, kein Push)')
    parser.add_argument('--urgency', choices=URGENCIES, help='älterer Name; critical = dringend mit Frist')
    parser.add_argument('--area', choices=('veit', 'auravia', 'projekte'),
                        help='wer die Karte sieht: veit (nur Veit), auravia (Finanzen/Recht, nur Veit), '
                             'projekte (auch Luka). Ohne Angabe ordnen Regeln zu; privat geht immer vor.')
    parser.add_argument('--source', default='cuntrol notify', help='wer die Karte anlegt (für den Nachweis)')
    parser.add_argument('--done', metavar='KEY', help='Karte mit dieser Kennung (oder ID) als erledigt markieren')
    parser.add_argument('--answer', metavar='KEY', help='Veits Antwort auf diese Karte ausgeben (Exit 2: noch keine); '
                                                         'auch toolu_… für eine Frage, die auf ihrer Claude-Karte beantwortet wurde')
    parser.add_argument('--list', action='store_true', help='offene Notify-Karten zeigen')
    parser.add_argument('--no-wait', action='store_true', help='nicht auf Cockpit und Push warten')
    parser.add_argument('--json', action='store_true', help='Ergebnis als JSON ausgeben')
    args = parser.parse_args(argv)

    if args.list:
        for path in sorted(RECORDS.glob(PREFIX + '*.json')):
            try:
                record = json.loads(path.read_text())
            except (OSError, ValueError):
                print(f'{path.name}: nicht lesbar', file=sys.stderr)
                continue
            if record.get('status') != 'Done':
                print(f"{record['id']}\t{record.get('project')}\t{record.get('title')}")
        return 0
    if args.answer:
        try:
            given = answer(args.answer)
        except sqlite3.Error as exc:
            print(f'cuntrol notify: Cuntrol-Datenbank nicht lesbar: {exc}', file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(given or {'id': args.answer, 'answer': None}, ensure_ascii=False))
        elif given:
            print(given['answer'])
        else:
            print(f'Noch keine Antwort auf {args.answer}.', file=sys.stderr)
        return 0 if given else 2
    try:
        if args.done:
            record = done(args.done)
            log('done', record)
            print(f"Erledigt: {record['id']}")
            return 0
        if not args.project or not args.question:
            parser.error('-t/--project und -p/--question sind nötig.')
        if args.priority and args.urgency and args.urgency != args.priority:
            parser.error('--priority und --urgency widersprechen sich; bitte nur eins angeben.')
        urgency = args.priority or args.urgency or 'normal'
        details = sys.stdin.read() if args.details == '-' else args.details
        record = build(args.project, args.question, args.url, details, args.key, urgency, args.next_step, args.source)
        if args.area:
            record['area'] = args.area
        files = [Path(f).expanduser() for f in args.file]
        for f in files:
            if not usable(f):
                raise ValueError(f'Datei nicht anhängbar: {f} (fehlt, zu groß oder Typ nicht erlaubt).')
        files += [f for f in named_files([args.question, details]) if f.resolve() not in {g.resolve() for g in files}]
        attach(record, files)
        _, changed = save(record)
    except (ValueError, OSError) as exc:
        print(f'cuntrol notify: nicht angelegt: {exc}', file=sys.stderr)
        return 1
    log('notify' if changed else 'unchanged', record)
    started = time.time() - 2
    quiet = urgency == 'low'
    imported, pushed = (None, None) if args.no_wait or not changed else confirm(record, push=not quiet)
    errors = push_errors(started) if pushed else []
    if errors:
        pushed = False
    level = 'urgent' if urgency in ('urgent', 'critical') else urgency
    result = {'id': record['id'], 'written': changed, 'imported': imported, 'pushed': pushed, 'push_errors': errors,
              'priority': level}
    if args.json:
        print(json.dumps(result))
    elif not changed:
        print(f"Unverändert: {record['id']} (kein neuer Push)")
    elif args.no_wait:
        print(f"Angelegt: {record['id']}")
    elif quiet and imported:
        print(f"Im Cockpit, Priorität Egal (kein Push): {record['id']}")
    elif imported and pushed:
        print(f"Zugestellt an Cuntrol, Push ausgelöst: {record['id']}")
    elif imported and pushed is None:
        print(f"Im Cockpit, aber kein Telefon registriert: {record['id']}", file=sys.stderr)
        return 3
    else:
        print(f"Angelegt, aber nicht bestätigt (Cockpit {'ja' if imported else 'nein'}, Push nein): {record['id']}"
              + (f" · {'; '.join(errors)}" if errors else ''), file=sys.stderr)
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
