"""Write inbox records: one card per open owner question, from Claude Desktop chats and Phantasia.

Each record is a valid Cuntrol checkpoint record (private source) plus an `inbox`
object that only the inbox server reads. Cuntrol's importer drops that object.

Claude Desktop: reads the app's local session index and the chat transcripts
(both undocumented formats). Every `wrap_up` question and every
`AskUserQuestion` question becomes its own card; a later human message or the
tool's answer closes it. A question the same chat also sent as `cuntrol notify`
(within five minutes, or within two hours or still open with the same words)
gets no card: the notify card has the key and the recommendation.

Phantasia: reads open owner questions from Chatwoot through the existing owner
bridge, without changing anything there.

A failing reader never reads as "everything answered": its previous cards stay
and the status file reports the error.
"""
import argparse
import glob
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import claude_answers, phantasia_routing
from .sources import read_records

HOME = Path.home()
LOCAL_ID = re.compile(r'^local_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
KEEP_ANSWERED = 24 * 3600
PARSER_VERSION = 5  # bump when chat_questions changes, so cached transcripts are read again
# A chat question that the same chat also sent as `cuntrol notify` (as ~/.claude/CLAUDE.md asks)
# gets no card of its own: the notify card in "Für mich" has the key and the recommendation,
# and an answer on it wakes the chat too (claude_wait).
NOTIFY_RECORDS = HOME / '.local/state/cuntrol-notify/records'
# Measured 21-28 Nov: of 49 such pairs within five minutes, 48 came within one; questions 5 to
# 120 minutes from a notify card were mostly other questions, so there the words must match too.
NOTIFY_SAME = 5 * 60
NOTIFY_WINDOW = 2 * 3600
NOTIFY_CHAT = re.compile(r'chat=(local_[0-9a-f-]{36})')
NOTIFY_AT = re.compile(r'angelegt (\S+?)(?:;|$)')
STOPWORDS = frozenset('''soll sollen ich du wir das die der den dem des und oder mit auf für von vom zum zur ein eine
    einen einem einer nicht noch auch dann wenn damit dass also schon jetzt heute bitte darf kann will wird werden
    sind ist hat haben gibt alle allen beim nach über unter this that with your should then into from have will
    what which shall'''.split())


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_time(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e12 else float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
        except ValueError:
            return None
    return None


def clip(text, limit):
    text = ' '.join(str(text or '').split()) if limit <= 300 else str(text or '').strip()
    return text if len(text) <= limit else text[:limit - 1] + '…'


def file_name(record_id):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', record_id) + '.json'


# ---------------------------------------------------------------- Claude Desktop

def human_text(event):
    """The text of a message the person typed, or None for tool results and injected turns."""
    if event.get('type') != 'user' or event.get('isMeta') or event.get('isSidechain'):
        return None
    if event.get('turnOrigin') != 'human' and (event.get('origin') or {}).get('kind') != 'human':
        return None
    content = (event.get('message') or {}).get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content and all(isinstance(x, dict) and x.get('type') == 'text' for x in content):
        return ' '.join(x.get('text', '') for x in content)
    return None


WAKE_ANSWERED = 'Über Cuntrol beantwortet.'


def is_cuntrol_wake(event):
    """The turn the Cuntrol Stop hook starts with its notice (claude_wait, WAKE_MARK)."""
    if event.get('type') != 'user' or event.get('turnOrigin') != 'task_notification':
        return False
    content = (event.get('message') or {}).get('content')
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return claude_answers.WAKE_MARK in text


def chat_questions(lines):
    """Return (questions, last_recap) from transcript lines. Each question is a dict."""
    questions, last_recap, seen = [], '', set()

    def close(match, outcome, at):
        for q in questions:
            if q['open'] and match(q):
                q.update(open=False, answer=outcome, answered_at=at)

    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue  # a line still being written
        if event.get('type') not in ('assistant', 'user'):
            continue
        at = parse_time(event.get('timestamp')) or time.time()
        text = human_text(event)
        if text is not None:
            close(lambda q: True, clip(text, 300), at)
            continue
        if is_cuntrol_wake(event):
            # Veit answered on a Cuntrol card and the chat was woken for it: like an answer in the chat.
            close(lambda q: q['kind'] == 'wrap', WAKE_ANSWERED, at)
            continue
        content = (event.get('message') or {}).get('content')
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict):
                continue
            if part.get('type') == 'tool_result' and part.get('tool_use_id'):
                result = part.get('content')
                result = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
                # Only AskUserQuestion results carry an answer; wrap_up's result is a UI receipt.
                close(lambda q: q['kind'] == 'ask' and q['tool_id'] == part['tool_use_id'], clip(result, 300), at)
                continue
            if part.get('type') != 'tool_use' or part.get('id') in seen:
                continue
            seen.add(part.get('id'))
            data = part.get('input') if isinstance(part.get('input'), dict) else {}
            if part.get('name') == 'mcp__ccd_turn__wrap_up':
                last_recap = clip(data.get('recap'), 2000)
                if data.get('ask'):
                    # A new question replaces an unanswered earlier one; a plain recap does not.
                    close(lambda q: q['kind'] == 'wrap', 'Durch eine spätere Frage ersetzt.', at)
                    # As answer texts: an app action (commit, create_pr …) becomes a sentence, see claude_answers.
                    options = claude_answers.answer_options(data.get('actions'))
                    questions.append({'kind': 'wrap', 'id': part['id'], 'tool_id': part['id'], 'question': clip(data['ask'], 300),
                                      'options': [clip(o, 120) for o in options][:8], 'context': last_recap,
                                      'asked_at': at, 'open': True})
            elif part.get('name') == 'AskUserQuestion':
                for index, q in enumerate(data.get('questions') or []):
                    if not isinstance(q, dict) or not q.get('question'):
                        continue
                    options = [o.get('label') for o in q.get('options') or [] if isinstance(o, dict) and o.get('label')]
                    questions.append({'kind': 'ask', 'id': f"{part['id']}:{index}", 'tool_id': part['id'],
                                      'question': clip(q['question'], 300), 'options': [clip(o, 120) for o in options][:8],
                                      'context': last_recap, 'asked_at': at, 'open': True})
    return questions, last_recap


def close_delivered(questions, answers):
    """An answer from a Cuntrol card that the chat's waiter delivered closes its question."""
    out = []
    for q in questions:
        given = (claude_answers.delivered(answers, q.get('tool_id'))
                 if q['kind'] == 'wrap' and (q['open'] or q.get('answer') == WAKE_ANSWERED) else None)
        if given and isinstance(given.get('text'), str):
            q = dict(q, open=False, answer=clip('Über Cuntrol: ' + given['text'], 300),
                     answered_at=given.get('delivered_at') or time.time())
        out.append(q)
    return out


def words(text):
    """The content words of a text, for comparing a chat question with a notify card."""
    return {w for w in re.findall(r'[^\W_][\w./-]{3,}', str(text or '').lower()) if w not in STOPWORDS}


def notify_questions(path):
    """{chat: [card]}: the `cuntrol notify` cards each chat sent, in any state, except
    `--priority low` result messages (they ask nothing). A card: {id, at, open, words}."""
    out = {}
    try:
        files = list(Path(path).glob('notify-*.json'))
    except OSError:
        return out
    for file in files:
        try:
            record = json.loads(file.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get('urgency') == 'low':
            continue
        evidence = str(record.get('evidence') or '')
        chat, at = NOTIFY_CHAT.search(evidence), NOTIFY_AT.search(evidence)
        if not chat:
            continue
        out.setdefault(chat.group(1), []).append({
            'id': record.get('id'), 'open': record.get('status') != 'Done',
            'at': parse_time(at.group(1)) if at else parse_time(record.get('verified_at')),
            'words': words(f"{record.get('title') or ''} {record.get('outcome') or ''}")})
    return out


def asked_as_notify(question, cards, same=NOTIFY_SAME, window=NOTIFY_WINDOW):
    """The id of the chat's notify card this question repeats, or None.

    A card of the same chat created within `same` of the question, in any state: a card
    closed with `--done` while the chat question is still open must not bring that
    question back. Within `window` also, when it carries most of the question's words.
    Later, only an open card that carries them.
    """
    asked = words(question.get('question'))

    def worded(card, least):
        common = asked & card['words']
        return len(common) >= least and len(common) >= 0.6 * len(asked)

    # Several cards within `same` (a chat that asks two things at once, 08.12.: shipment and
    # energy label 10 s apart): the one that shares the most words with the question.
    close = [card for card in cards if card['at'] and abs(card['at'] - question['asked_at']) <= same]
    if close:
        return max(close, key=lambda card: (len(asked & card['words']), -abs(card['at'] - question['asked_at'])))['id']
    for card in cards:
        apart = abs(card['at'] - question['asked_at']) if card['at'] else None
        if apart is not None and apart <= window and worded(card, 2):
            return card['id']
    for card in cards:
        if card['open'] and worded(card, 3):
            return card['id']
    return None


def project_name(cwd):
    if '/scratch-workspaces/' in cwd or not cwd:
        return 'Claude · ohne Projekt'
    return os.path.basename(cwd.rstrip('/')) or 'Claude'


def claude_records(cfg, cache, now, previous=None, stats=None):
    """Cards for all recent chats. A chat that cannot be read keeps its previous cards.

    A question the chat also sent as `cuntrol notify` gets no card (asked_as_notify);
    `stats['hidden']` counts the open ones.
    """
    index_glob = cfg.get('index_glob', str(HOME / '.config/Claude/claude-code-sessions/*/*/local_*.json'))
    projects = Path(cfg.get('projects_dir', HOME / '.claude/projects'))
    metas = glob.glob(index_glob)
    if not metas:
        raise RuntimeError('Der Sitzungsindex von Claude Desktop wurde nicht gefunden.')
    days = float(cfg.get('days', 14))
    answers = Path(cfg.get('answers', claude_answers.ROOT))
    notified = notify_questions(cfg.get('notify_records', NOTIFY_RECORDS))
    same = float(cfg.get('notify_same_minutes', NOTIFY_SAME / 60)) * 60
    window = float(cfg.get('notify_window_minutes', NOTIFY_WINDOW / 60)) * 60
    stats = {} if stats is None else stats
    stats['hidden'] = 0
    options_by_notify = {}
    records, new_cache, unreadable = [], {}, set()
    for meta_file in metas:
        try:
            meta = json.loads(Path(meta_file).read_text())
        except (OSError, ValueError):
            unreadable.add(Path(meta_file).stem)  # the file is named after the chat
            continue
        chat = meta.get('sessionId', '')
        last = parse_time(meta.get('lastActivityAt')) or 0
        if not LOCAL_ID.match(chat) or meta.get('isArchived') or now - last > days * 86400:
            continue
        cli_ids = list(dict.fromkeys(i for i in (meta.get('cliSessionId'), meta.get('lastAssistantCliSessionId'))
                                     if isinstance(i, str) and re.fullmatch(r'[0-9a-f-]{36}', i)))
        paths = sorted((p for cli in cli_ids for p in projects.glob(f'*/{cli}.jsonl')), key=lambda p: p.stat().st_mtime_ns)
        if not paths:
            unreadable.add(chat)
            continue
        stamp = [[str(p), p.stat().st_mtime_ns, p.stat().st_size] for p in paths]
        cached = cache.get(chat)
        if cached and cached.get('stamp') == stamp and cached.get('parser') == PARSER_VERSION:
            questions, recap = cached['questions'], cached['recap']
        else:
            try:
                # One pass over all of a chat's transcripts, oldest first, so an
                # answer in a later file closes a question from an earlier one.
                lines = [line for path in paths for line in path.read_text(errors='replace').splitlines()]
            except OSError:
                unreadable.add(chat)
                continue
            questions, recap = chat_questions(lines)
        new_cache[chat] = {'stamp': stamp, 'parser': PARSER_VERSION, 'questions': questions, 'recap': recap}
        questions = close_delivered(questions, answers)
        # After the cache: notify cards change without the transcript changing.
        doubled = []
        for q in questions:
            notify_id = asked_as_notify(q, notified.get(chat, ()), same, window)
            if not notify_id:
                continue
            doubled.append(q)
            # The hidden question's own buttons go to the notify card that stands for it: a notify
            # question only names its recommendation, so the alternative was missing (28.11.).
            if q['open'] and q['kind'] == 'wrap' and q.get('options'):
                known = options_by_notify.get(notify_id)
                if not known or known['asked_at'] <= q['asked_at']:
                    options_by_notify[notify_id] = {'options': q['options'], 'asked_at': q['asked_at']}
        stats['hidden'] += sum(q['open'] for q in doubled)
        questions = [q for q in questions if q not in doubled]
        title = clip(meta.get('title') or project_name(meta.get('cwd', '')), 200)
        project = project_name(meta.get('cwd', ''))
        parent_id = f'claude:{chat}'
        kept = [q for q in questions if q['open'] or now - q.get('answered_at', now) < KEEP_ANSWERED]
        if not kept:
            continue
        open_count = sum(q['open'] for q in kept)
        records.append({
            'id': parent_id, 'kind': 'Project', 'title': title, 'project': project, 'visibility': 'private',
            'status': 'Waiting' if open_count else 'In Progress', 'needs_owner': bool(open_count),
            'outcome': recap or 'Noch keine Zusammenfassung.',
            'next': f'{open_count} offene Frage(n) in diesem Chat.' if open_count else 'Keine offene Frage.',
            'inbox': {'type': 'claude-chat', 'chat': chat, 'chat_title': title, 'last_activity': iso(last)}})
        for q in kept:
            records.append({
                'id': f"{parent_id}:{q['id']}", 'kind': 'Execution', 'title': q['question'], 'project': project,
                'visibility': 'private', 'parent_id': parent_id,
                'status': 'Waiting' if q['open'] else 'Done', 'needs_owner': q['open'],
                'outcome': (q['context'] if q['open'] else q.get('answer')) or 'Frage im Chat.',
                'next': f'Im Chat „{title}“ beantworten.' if q['open'] else 'Beantwortet.',
                'inbox': {'type': 'claude', 'chat': chat, 'chat_title': title, 'options': q['options'],
                          'asked_at': iso(q['asked_at']), 'answered_at': iso(q['answered_at']) if not q['open'] else None,
                          'answer': q.get('answer') if not q['open'] else None}})
    for record in (previous or {}).values():
        if (record.get('inbox') or {}).get('chat') in unreadable:
            records.append(record)
    stats['notify_options'] = {nid: entry['options'] for nid, entry in options_by_notify.items()}
    return records, new_cache


# ---------------------------------------------------------------- Phantasia

def load_bridge(path):
    spec = importlib.util.spec_from_file_location('phantasia_owner_bridge', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def keep_done(records, current, previous, now, next_text, outcome=None):
    """Cards that left their source stay one day as done, then disappear."""
    for rid, old in previous.items():
        if rid in current:
            continue
        info = old.get('inbox') or {}
        answered = parse_time(info.get('answered_at')) or now
        if now - answered < KEEP_ANSWERED:
            info = {**info, 'answered_at': iso(answered), 'token': None}
            done = {**old, 'status': 'Done', 'needs_owner': False, 'next': next_text, 'inbox': info}
            if outcome:
                done['outcome'] = outcome
            records.append(done)
    return records


def chatwoot_label(bridge, tok, label):
    out, page = [], 1
    while page < 10:
        r = bridge.http('POST', bridge.CW + f'/api/v1/accounts/1/conversations/filter?page={page}', {'api_access_token': tok},
                        {'payload': [{'attribute_key': 'labels', 'filter_operator': 'equal_to', 'values': [label], 'query_operator': None}]})
        part = (r or {}).get('payload') or []
        out += part
        if len(part) < 25:
            break
        page += 1
    return out


def recent_conversations(bridge, tok, pages=(('open', 1), ('open', 2), ('open', 3), ('pending', 1))):
    """The most recently active cases. An owner answer is a private note and moves its case to the top,
    so an answer Phantasia left unhandled is among these (answer safety net, phantasia_routing)."""
    out = []
    for status, page in pages:
        r = bridge.http('GET', bridge.CW + f'/api/v1/accounts/1/conversations?status={status}&assignee_type=all'
                        f'&sort_by=last_activity_at_desc&page={page}', {'api_access_token': tok})
        out += ((r or {}).get('data') or {}).get('payload') or []
    return out


def handed_over(old, handed):
    """A card that was open before its item went to NEBULITE_Owner: one day as done, then gone."""
    ident, at = handed
    info = {**(old.get('inbox') or {}), 'answered_at': iso(at), 'token': None}
    return {**old, 'status': 'Done', 'needs_owner': False, 'inbox': info,
            'next': (f'An die Claude-Session NEBULITE übergeben ({ident}).' if str(ident).startswith('notify-') else
                     f'An NEBULITE_Owner übergeben ({ident}).' if ident else 'An NEBULITE_Owner übergeben.')}


def todo_records(previous, now, bridge, tok, convs=None, routed=None):
    """Decided but not yet carried out: Chatwoot label veit-todo, attribute phantasia_todo
    (a JSON list of {id, kind, text, answer, at}; older cases hold a single object).
    A to-do with a confirmed NEBULITE_Owner issue (`routed`, see phantasia_routing) is no owner card."""
    records, current, routed = [], set(), routed or {}
    for conv in chatwoot_label(bridge, tok, 'veit-todo') if convs is None else convs:
        cid = int(conv['id'])
        try:
            items = json.loads((conv.get('custom_attributes') or {}).get('phantasia_todo') or '[]')
        except (TypeError, ValueError):
            items = []
        items = [items] if isinstance(items, dict) else items if isinstance(items, list) else []
        sender = ((conv.get('meta') or {}).get('sender') or {})
        customer = clip(sender.get('name') or sender.get('email') or f'Fall C{cid}', 120)
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            rid = f"todo:{cid}:{clip(item.get('id') or index, 80)}"
            handed = routed.get((cid, phantasia_routing.todo_key(item)))
            if handed:
                if rid in previous and now - handed[1] < KEEP_ANSWERED:
                    current.add(rid)
                    records.append(handed_over(previous[rid], handed))
                continue
            current.add(rid)
            text = clip(item.get('text') or item.get('question') or 'Aufgabe im Fall', 300)
            answer = clip(item.get('answer'), 300)
            records.append({
                'id': rid, 'kind': 'Execution', 'title': text, 'project': 'NEBULITE Support', 'visibility': 'private',
                'status': 'Waiting', 'needs_owner': True,
                'outcome': f'Entschieden: {answer}' if answer else 'Entschieden, Ausführung offen.',
                'next': 'Ausführen; erledigt, sobald das Label veit-todo im Fall entfernt ist.',
                'inbox': {'type': 'todo', 'case': cid, 'customer': customer, 'todo_kind': clip(item.get('kind'), 60),
                          'answer': answer, 'asked_at': iso(parse_time(item.get('at')) or now)}})
    return keep_done(records, current, previous, now, 'Erledigt.')


def sms_wait_records(previous, now, bridge, tok):
    """Order changes Phantasia sent to SMS Fulfillment, waiting for their confirmation
    (label wartet-auf-sms, attribute phantasia_sms_text). Information only: no push."""
    records, current = [], set()
    for conv in chatwoot_label(bridge, tok, 'wartet-auf-sms'):
        cid = int(conv['id'])
        rid = f'sms:{cid}'
        current.add(rid)
        text = str((conv.get('custom_attributes') or {}).get('phantasia_sms_text') or '').strip()
        sender = ((conv.get('meta') or {}).get('sender') or {})
        records.append({
            'id': rid, 'kind': 'Execution', 'title': clip(text.splitlines()[0] if text else 'Änderung an SMS gemeldet', 300),
            'project': 'NEBULITE Support', 'visibility': 'private', 'status': 'Waiting', 'needs_owner': False,
            'outcome': clip(text, 2000) or 'An SMS Fulfillment gemeldet.', 'next': 'Wartet auf die Bestätigung von SMS.',
            'inbox': {'type': 'sms_wait', 'case': cid, 'customer': clip(sender.get('name') or sender.get('email') or f'Fall C{cid}', 120),
                      'asked_at': iso(parse_time(conv.get('last_activity_at')) or now)}})
    return keep_done(records, current, previous, now, 'Von SMS bestätigt.')


def alert_records(cfg, previous, now):
    """Current problems from the support monitor (owner_bridge state, field health_key)."""
    path = Path(cfg.get('bridge_state', HOME / '.local/state/phantasia-bridge/state.json'))
    state = json.loads(path.read_text())
    records, current = [], set()
    for problem in (state.get('health_key') or '').split('|'):
        problem = clip(problem, 300)
        if not problem:
            continue
        rid = 'alarm:' + hashlib.sha1(problem.encode()).hexdigest()[:12]
        current.add(rid)
        first = ((previous.get(rid) or {}).get('inbox') or {}).get('asked_at') or iso(now)
        records.append({
            'id': rid, 'kind': 'Execution', 'title': problem, 'project': 'NEBULITE Support', 'visibility': 'private',
            'status': 'BLOCKER', 'needs_owner': True, 'urgency': 'critical',
            'outcome': 'Gemeldet von der Support-Überwachung.', 'next': 'Prüfen und beheben.',
            'inbox': {'type': 'alarm', 'asked_at': first}})
    return keep_done(records, current, previous, now, 'Behoben.', 'Die Überwachung meldet das nicht mehr.')


def phantasia_records(cfg, previous, now, bridge=None, tok=None, questions=None, routed=None):
    if questions is None:
        bridge = bridge or load_bridge(cfg['bridge'])
        questions = bridge.open_questions(tok or bridge.admin_token())
    records, current, routed = [], set(), routed or {}
    for conv, q in questions:
        cid = int(conv['id'])
        rid = f"phantasia:{cid}:{clip(q.get('id'), 80)}"
        handed = routed.get((cid, f"{q.get('id')}:{q.get('token')}"))  # level B, live: NEBULITE_Owner answers
        if handed:
            if rid in previous and now - handed[1] < KEEP_ANSWERED:
                current.add(rid)
                records.append(handed_over(previous[rid], handed))
            continue
        current.add(rid)
        options = [clip(o, 200) for o in q.get('options') or []][:8]
        rec = q.get('recommended', 0) if isinstance(q.get('recommended'), int) and 0 <= q.get('recommended', 0) < len(options) else None
        sender = ((conv.get('meta') or {}).get('sender') or {})
        customer = clip(sender.get('name') or sender.get('email') or f'Fall C{cid}', 120)
        asked = parse_time(q.get('asked_at')) or parse_time(conv.get('created_at')) or now
        records.append({
            'id': rid, 'kind': 'Execution', 'title': clip(q.get('question'), 300), 'project': 'NEBULITE Support',
            'visibility': 'private', 'status': 'Waiting', 'needs_owner': True, 'urgency': 'urgent',
            'outcome': f'Kunde: {customer}.' + (f' Empfehlung: {options[rec]}' if rec is not None else ''),
            'next': 'Entscheidung im Posteingang oder auf der Entscheidungsseite treffen.',
            'inbox': {'type': 'phantasia', 'case': cid, 'question_id': clip(q.get('id'), 80), 'token': q.get('token'),
                      'options': options, 'recommended': rec, 'customer': customer,
                      'question': clip(q.get('question'), 2000), 'asked_at': iso(asked)}})
    return keep_done(records, current, previous, now, 'Entschieden.')


# ---------------------------------------------------------------- writing

def valid(record):
    """Cuntrol's importer rejects a whole source for one bad record, so check each one alone."""
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, 'r.json').write_text(json.dumps(record, ensure_ascii=False))
        try:
            read_records({'sources': [{'name': 'check', 'path': tmp, 'visibility': 'private', 'replies': False}]})
            return True
        except (ValueError, OSError):
            return False


def write_atomic(path, data, mode=0o600):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.tmp-', suffix='.part')
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def existing(records_dir, prefix):
    out = {}
    for path in records_dir.glob(prefix + '*.json'):
        try:
            record = json.loads(path.read_text())
            out[record['id']] = record
        except (OSError, ValueError, KeyError):
            continue
    return out


def sync(records_dir, prefix, records, errors):
    """Make the files with this prefix match `records`; write only what changed."""
    wanted = {}
    for record in records:
        if valid(record):
            wanted[file_name(record['id'])] = json.dumps(record, ensure_ascii=False, indent=1, sort_keys=True)
        else:
            errors.append(f"Karte {record['id'][:60]} wurde nicht übernommen (ungültig).")
    for name, data in wanted.items():
        path = records_dir / name
        try:
            if path.read_text() == data:
                continue
        except OSError:
            pass
        write_atomic(path, data)
    for path in records_dir.glob(prefix + '*.json'):
        if path.name not in wanted:
            path.unlink(missing_ok=True)


def run(config, bridge=None, now=None):
    now = now or time.time()
    records_dir = Path(config['records'])
    state_dir = Path(config['state'])
    for directory in (records_dir, state_dir):
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
    cache_file = state_dir / 'claude-cache.json'
    try:
        cache = json.loads(cache_file.read_text())
    except (OSError, ValueError):
        cache = {}
    status = {'at': iso(now), 'errors': [], 'claude_open': None, 'phantasia_open': None, 'todo_open': None, 'alarm_open': None}
    if config.get('claude', {}).get('enabled', True):
        try:
            stats = {}
            records, cache = claude_records(config.get('claude', {}), cache, now, existing(records_dir, 'claude_'), stats)
            sync(records_dir, 'claude_', records, status['errors'])
            write_atomic(cache_file, json.dumps(cache))
            status['claude_open'] = sum(1 for r in records if r['kind'] != 'Project' and r['needs_owner'])
            status['claude_as_notify'] = stats['hidden']
            # {notify card id: [option]}: the cockpit offers them on that card (card_answers.offer).
            status['notify_options'] = stats['notify_options']
        except Exception as exc:  # keep the previous cards
            status['errors'].append(f'Claude-Chats nicht lesbar: {type(exc).__name__}: {clip(exc, 160)}')
    if config.get('phantasia', {}).get('enabled'):
        # Each source keeps its own previous cards when it fails.
        tok = questions = todo_convs = None
        try:
            bridge = bridge or load_bridge(config['phantasia']['bridge'])
            tok = bridge.admin_token()
            questions = bridge.open_questions(tok)
        except Exception as exc:
            status['errors'].append(f'Phantasia nicht lesbar: {type(exc).__name__}: {clip(exc, 160)}')
        if tok and config['phantasia'].get('todos', True):
            try:
                todo_convs = chatwoot_label(bridge, tok, 'veit-todo')
            except Exception as exc:
                status['errors'].append(f'To-dos nicht lesbar: {type(exc).__name__}: {clip(exc, 160)}')
        # To-dos and level-B questions to NEBULITE_Owner (switch: routing.json). A routing failure keeps the cards.
        routed = phantasia_routing.Routed()
        if tok and config['phantasia'].get('routing_config'):
            try:
                routed = phantasia_routing.tick(config['phantasia'], questions, todo_convs, now,
                                                answer_source=lambda: recent_conversations(bridge, tok))
                status['routing'] = routed.summary
            except Exception as exc:
                routed = phantasia_routing.confirmed(config['phantasia'])
                status['routing'] = {'errors': [f'{type(exc).__name__}: {clip(exc, 160)}']}
        if questions is not None:
            try:
                records = phantasia_records(config['phantasia'], existing(records_dir, 'phantasia_'), now,
                                            questions=questions, routed=routed.questions)
                sync(records_dir, 'phantasia_', records, status['errors'])
                status['phantasia_open'] = sum(1 for r in records if r['needs_owner'])
            except Exception as exc:
                status['errors'].append(f'Phantasia nicht lesbar: {type(exc).__name__}: {clip(exc, 160)}')
        if todo_convs is not None:
            try:
                records = todo_records(existing(records_dir, 'todo_'), now, bridge, tok, todo_convs, routed.todos)
                sync(records_dir, 'todo_', records, status['errors'])
                status['todo_open'] = sum(1 for r in records if r['needs_owner'])
            except Exception as exc:
                status['errors'].append(f'To-dos nicht lesbar: {type(exc).__name__}: {clip(exc, 160)}')
        if tok and config['phantasia'].get('sms_wait', True):
            try:
                records = sms_wait_records(existing(records_dir, 'sms_'), now, bridge, tok)
                sync(records_dir, 'sms_', records, status['errors'])
                status['sms_waiting'] = sum(1 for r in records if r['status'] != 'Done')
            except Exception as exc:
                status['errors'].append(f'SMS-Wartefälle nicht lesbar: {type(exc).__name__}: {clip(exc, 160)}')
        if config['phantasia'].get('alerts', True):
            try:
                records = alert_records(config['phantasia'], existing(records_dir, 'alarm_'), now)
                sync(records_dir, 'alarm_', records, status['errors'])
                status['alarm_open'] = sum(1 for r in records if r['needs_owner'])
            except Exception as exc:
                status['errors'].append(f'Support-Störungen nicht lesbar: {type(exc).__name__}: {clip(exc, 160)}')
    write_atomic(state_dir / 'status.json', json.dumps(status, ensure_ascii=False))
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--config', required=True, type=Path)
    args = parser.parse_args()
    status = run(json.loads(args.config.read_text()).get('feeder', {}))
    print(json.dumps({k: v for k, v in status.items() if k != 'errors'} | {'errors': len(status['errors'])}))
    for error in status['errors']:
        print(error, file=sys.stderr)
    return 1 if status['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
