"""Private inbox: every open owner question as one card, with push notifications.

A separate small server next to the Cuntrol cockpit. It reads the records the
inbox feeder writes and adds three things the cockpit cannot do safely:

* Phantasia decisions are answered on the card. The server calls the existing
  decision page with the token it stored for that card; a client never sends a
  URL or token. No retry after an unclear result.
* Claude Desktop questions get "Auf srv0 öffnen": the host opens that exact chat
  in Claude Desktop. A `wrap_up` question whose chat waits through the Cuntrol
  Stop hook (`cuntrol.claude_wait`) is also answered on the card: the answer is
  handed to that waiter, which wakes the chat with it (`cuntrol.claude_answers`).
* Web Push to the browsers the owner subscribed (Windows, Android).

Everything is under /inbox/, so a tunnel can expose this server and nothing else.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from . import claude_answers, webpush

WEB = Path(__file__).with_name('web')
STATIC = {
    '/inbox/': ('inbox/index.html', 'text/html'), '/inbox/app.js': ('inbox/app.js', 'text/javascript'),
    '/inbox/cardfilter.js': ('cardfilter.js', 'text/javascript'),  # search, shared with the cockpit
    '/inbox/style.css': ('inbox/style.css', 'text/css'), '/inbox/sw.js': ('inbox/sw.js', 'text/javascript'),
    '/inbox/manifest.webmanifest': ('inbox/manifest.webmanifest', 'application/manifest+json'),
    '/inbox/icon-192.png': ('icon-192.png', 'image/png'), '/inbox/icon-512.png': ('icon-512.png', 'image/png'),
}
LOCAL_ID = re.compile(r'^local_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
# xdg-open did not reach the running app in tests; its own launcher hands the link over.
OPEN_COMMAND = ['systemd-run', '--user', '--collect', '--quiet', '--wait', 'claude-desktop']
COOKIE = 'cuntrol_inbox'
PUBLIC_FIELDS = ('id', 'title', 'project', 'kind', 'status', 'needs_owner', 'outcome', 'next', 'urgency', 'parent_id')
PUBLIC_INBOX = ('type', 'chat', 'chat_title', 'options', 'recommended', 'customer', 'question', 'case',
                'asked_at', 'answered_at', 'answer', 'last_activity', 'todo_kind')
CLAUDE_QUESTION = re.compile(r'^claude:(local_[0-9a-f-]{36}):(toolu_[A-Za-z0-9_-]{8,80})$')  # a wrap_up question
CLAUDE_PICKUP_SECONDS = 8


def secret_file(path, size=32):
    try:
        value = path.read_text().strip()
        if value:
            return value
    except OSError:
        pass
    value = secrets.token_urlsafe(size)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as handle:
        handle.write(value)
    return value


def write_json(path, data):
    tmp = path.with_name('.' + path.name + '.part')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(tmp, path)


CLAUDE_QUEUED = ('Gespeichert: Der Chat arbeitet gerade. Er bekommt deine Antwort, sobald sein aktueller '
                 'Schritt endet.')
CLAUDE_RESUMED = 'Zugestellt: Der Chat läuft auf srv0 mit deiner Antwort weiter.'
CLAUDE_DELIVERED = 'Zugestellt: Der wartende Chat wurde geweckt und holt deine Antwort ab.'
CLAUDE_UNCLAIMED = ('Übergeben, aber der Chat hat sie noch nicht abgeholt. Sie geht an ihn, sobald er wieder '
                    'auf diese Frage wartet; sonst bitte im Chat antworten.')


class InstanceChanged(ValueError):
    """The card now holds a different question than the one the answer was written for."""


class Inbox:
    def __init__(self, cfg):
        self.port = int(cfg.get('port', 18890))
        self.state = Path(cfg['state'])
        self.state.mkdir(parents=True, exist_ok=True)
        os.chmod(self.state, 0o700)
        self.records = Path(cfg['records'])
        self.feeder_status = Path(cfg['feeder_status']) if cfg.get('feeder_status') else None
        self.token = secret_file(self.state / 'access-token')
        self.session = secret_file(self.state / 'session-secret')
        self.csrf = secrets.token_urlsafe(24)
        origins = [o.rstrip('/') for o in cfg.get('origins', [])]
        for origin in origins:
            parts = urlsplit(origin)
            if parts.scheme != 'https' or not parts.hostname or parts.path or parts.query or parts.username:
                raise ValueError('Jede zusätzliche Adresse in origins muss eine genaue HTTPS-Adresse ohne Pfad sein.')
        origins += [f'http://127.0.0.1:{self.port}', f'http://localhost:{self.port}']
        self.origins = {urlsplit(o).netloc: o for o in origins}
        self.decide_url = cfg.get('phantasia_decide_url', '')
        if self.decide_url and urlsplit(self.decide_url).scheme != 'https':
            raise ValueError('phantasia_decide_url muss HTTPS verwenden.')
        self.case_url = cfg.get('chatwoot_case_url', '')
        self.open_command = list(cfg.get('open_command', OPEN_COMMAND))
        self.remind = {k: float(v) for k, v in (cfg.get('remind_hours') or {}).items()}
        self.quiet_hours = tuple(cfg.get('quiet_hours', (23, 8)))
        self.fetch = cfg.get('_fetch') or self._fetch
        self.claude_root = Path(cfg.get('claude_answers') or claude_answers.ROOT)
        self.pickup_seconds = float(cfg.get('claude_pickup_seconds', CLAUDE_PICKUP_SECONDS))
        self.claude_command = list(cfg.get('claude_command') or claude_answers.CLAUDE_COMMAND)
        self.claude_index = cfg.get('claude_index')
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.data_file = self.state / 'inbox.json'
        try:
            self.data = json.loads(self.data_file.read_text())
        except (OSError, ValueError):
            self.data = {}
        for key in ('dismissed', 'sent', 'pushed'):
            self.data.setdefault(key, {})
        self.data.setdefault('subscriptions', [])
        for sent in self.data['sent'].values():
            if sent.get('result') == 'sending' and sent.get('route') == 'claude':
                sent.update(result='unknown', message=CLAUDE_UNCLAIMED)
            elif sent.get('result') == 'sending':  # interrupted by a restart: may have reached n8n
                sent.update(result='unknown', message='Unklar, ob die Antwort angekommen ist. Bitte auf der Entscheidungsseite prüfen.')
        self.vapid = webpush.Vapid(self.state / 'vapid.pem', cfg.get('vapid_subject', 'https://cuntrol.lol')) if webpush.AVAILABLE else None
        self.sender = cfg.get('_send') or (lambda sub, payload: webpush.send(self.vapid, sub, payload))

    def save(self):
        write_json(self.data_file, self.data)

    # ------------------------------------------------------------ records

    def raw_cards(self):
        cards = {}
        for path in sorted(self.records.glob('*.json')):
            try:
                record = json.loads(path.read_text())
            except (OSError, ValueError):
                continue  # the feeder writes atomically; skip anything else
            if isinstance(record, dict) and isinstance(record.get('id'), str) and isinstance(record.get('inbox'), dict):
                cards[record['id']] = record
        return cards

    # Phantasia reuses a case's question id when it asks a follow-up after an owner
    # answer; only the token changes. Sent, dismissed and pushed state therefore belong
    # to one question instance, never to the id alone (21 Nov 2026: four follow-ups
    # were hidden as "already answered").

    @staticmethod
    def instance(record):
        info = record.get('inbox') or {}
        return f"{record['id']}|{info.get('token') or info.get('asked_at') or ''}"

    def _applies(self, entry, record):
        if not entry:
            return False
        if isinstance(entry, dict) and entry.get('instance'):
            return entry['instance'] == self.instance(record)
        # Entries stored before instances existed: valid unless the question was asked again later.
        at = entry.get('at') if isinstance(entry, dict) else entry
        try:
            asked = datetime.fromisoformat(str((record.get('inbox') or {}).get('asked_at')).replace('Z', '+00:00')).timestamp()
        except ValueError:
            return True
        return not (isinstance(at, (int, float)) and asked > at)

    def sent_for(self, record):
        entry = self.data['sent'].get(record['id'])
        return entry if self._applies(entry, record) else None

    def instance_key(self, record):
        """A public handle for one question instance: a hash, never the Phantasia token."""
        return hashlib.sha256(self.instance(record).encode()).hexdigest()

    def _check_instance(self, record, instance):
        # Inside the lock: a client that answered (possibly offline) one question must
        # never land on the follow-up that the feeder has put on the same card since.
        if instance is not None and instance != self.instance_key(record):
            raise InstanceChanged('Die Frage auf dieser Karte hat sich inzwischen geändert. Nichts gesendet.')

    def dismissed_for(self, record):
        return self._applies(self.data['dismissed'].get(record['id']), record)

    def public(self, record):
        card = {k: record[k] for k in PUBLIC_FIELDS if k in record}
        info = record['inbox']
        card.update({k: info[k] for k in PUBLIC_INBOX if k in info})
        sent = self.sent_for(record)
        if sent:
            card['sent'] = sent
        else:
            earlier = self.data['sent'].get(record['id'])
            if earlier and earlier.get('result') == 'saved':
                card['previous_answer'] = earlier.get('answer', '')
        card['dismissed'] = self.dismissed_for(record)
        card['instance_key'] = self.instance_key(record)
        if info.get('type') == 'claude':
            card['answerable'] = self.claude_answerable(record)
            if record.get('needs_owner') is True and not card['answerable'] and not sent:
                card['answer_note'] = ('Antwort nur im Chat: Diese Frage hält den Chat mitten im Ablauf an.'
                                       if not self.claude_question(record) else
                                       'Antwort nur im Chat: Der Chat wartet gerade nicht über Cuntrol auf eine Antwort.')
        if info.get('type') in ('phantasia', 'todo', 'sms_wait') and self.case_url and isinstance(info.get('case'), int):
            card['case_url'] = f"{self.case_url}{info['case']}"
        if info.get('type') == 'phantasia':
            if self.decide_url and info.get('token') and record.get('needs_owner'):
                card['page_url'] = self.decide_url + '?' + urlencode({'c': info['case'], 't': info['token']})
        return card

    # ------------------------------------------------------------ Claude answers

    @staticmethod
    def claude_question(record):
        """(chat, tool id) of a wrap_up question card, else None (AskUserQuestion blocks mid-turn)."""
        match = CLAUDE_QUESTION.match(str(record.get('id', '')))
        if not match or (record.get('inbox') or {}).get('type') != 'claude':
            return None
        return match.group(1), match.group(2)

    def claude_answerable(self, record):
        """True for an open question nothing was sent for, in a chat Cuntrol can reach: its waiter
        waits, its Claude process still runs (the answer waits for its next stop), or the process
        is gone and the chat can be resumed with the answer."""
        found = self.claude_question(record)
        if not found or record.get('needs_owner') is not True or self.sent_for(record):
            return False
        return claude_answers.waits_for(self.claude_root, *found) or bool(claude_answers.chat_session(found[0], self.claude_index))

    def _settle_claude(self, record):
        """Inside the lock: a handed-over answer the waiter has delivered since reads as delivered."""
        sent = self.sent_for(record)
        found = self.claude_question(record)
        if not found or not sent or sent.get('route') != 'claude' or sent.get('result') not in ('sending', 'unknown'):
            return False
        if not claude_answers.delivered(self.claude_root, found[1]):
            return False
        sent.update(result='saved', message=CLAUDE_DELIVERED)
        return True

    def answer_claude(self, card_id, option=None, text=None, instance=None, op=None):
        """Hand an answer to the chat's waiter and wait briefly until it confirms the pickup."""
        with self.lock:
            record = self.raw_cards().get(card_id)
            found = self.claude_question(record or {})
            if not record or not found or record.get('needs_owner') is not True:
                raise ValueError('Diese Frage ist nicht mehr offen.')
            self._check_instance(record, instance)
            if (self.sent_for(record) or {}).get('result') in ('sending', 'saved', 'unknown', 'closed'):
                raise ValueError('Für diese Frage wurde schon eine Antwort gesendet.')
            options = (record['inbox'].get('options') or [])
            if isinstance(option, int) and not isinstance(option, bool) and 0 <= option < len(options):
                answer = str(options[option])
                if isinstance(text, str) and text.strip() and text.strip() != answer:
                    answer = f'{answer}\n{text.strip()}'
            elif isinstance(text, str) and 0 < len(text.strip()) <= claude_answers.ANSWER_MAX:
                answer = text.strip()
            else:
                raise ValueError('Bitte eine Option wählen oder eine Antwort schreiben.')
            if not claude_answers.waits_for(self.claude_root, *found):
                session = claude_answers.chat_session(found[0], self.claude_index)
                if not session:
                    raise ValueError('Diesen Chat findet Cuntrol in Claude Desktop nicht mehr. '
                                     'Bitte im Chat antworten („Auf srv0 öffnen“). Nichts gesendet.')
                return self._answer_claude_without_waiter(card_id, record, found, answer, session, op)
            claude_answers.put_answer(self.claude_root, found[0], found[1], card_id, record.get('title', ''), answer)
            self.data['sent'][card_id] = {'at': int(time.time()), 'answer': answer[:300], 'result': 'sending',
                                          'route': 'claude', 'instance': self.instance(record),
                                          'message': 'An den wartenden Chat übergeben …'}
            if isinstance(op, str) and 0 < len(op) <= 128:
                self.data['sent'][card_id]['op'] = op
            self.save()
        deadline = time.time() + self.pickup_seconds
        while not claude_answers.delivered(self.claude_root, found[1]) and time.time() < deadline:
            time.sleep(0.25)
        with self.lock:
            entry = self.data['sent'][card_id]
            if claude_answers.delivered(self.claude_root, found[1]):
                entry.update(result='saved', message=CLAUDE_DELIVERED)
            else:
                entry.update(result='unknown', message=CLAUDE_UNCLAIMED)
            self.save()
            return {'ok': entry['result'] == 'saved', 'result': entry['result'], 'message': entry['message']}

    def _answer_claude_without_waiter(self, card_id, record, found, answer, session, op):
        """Inside the lock. A running chat gets the answer at its next stop (its waiter claims it
        from the answers folder); a chat whose process is gone is resumed with it now."""
        cli, cwd = session
        sent = {'at': int(time.time()), 'answer': answer[:300], 'route': 'claude', 'instance': self.instance(record)}
        if isinstance(op, str) and 0 < len(op) <= 128:
            sent['op'] = op
        if claude_answers.session_running(cli, chat=found[0]):
            claude_answers.put_answer(self.claude_root, found[0], found[1], card_id, record.get('title', ''), answer)
            sent.update(result='sending', message=CLAUDE_QUEUED)
        else:
            try:
                claude_answers.resume(self.claude_root, found[0], found[1], card_id, record.get('title', ''), answer,
                                      cli, cwd, command=self.claude_command)
            except OSError:
                raise ValueError('Der Chat ließ sich auf srv0 nicht fortsetzen. Nichts gesendet.')
            sent.update(result='saved', message=CLAUDE_RESUMED)
        self.data['sent'][card_id] = sent
        self.save()
        return {'ok': sent['result'] == 'saved', 'result': sent['result'], 'message': sent['message']}

    def notify_options(self):
        """{notify card id: [option]}: the buttons of a chat question the feeder hid behind that
        notify card (`notify_options` in its status). Read again only when the file changed."""
        if not self.feeder_status:
            return {}
        try:
            stamp = self.feeder_status.stat().st_mtime_ns
        except OSError:
            return {}
        cached = getattr(self, '_notify_options', None)
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            found = json.loads(self.feeder_status.read_text()).get('notify_options')
        except (OSError, ValueError, AttributeError):
            found = None
        options = {k: [o for o in v if isinstance(o, str) and o.strip()][:6]
                   for k, v in (found or {}).items() if isinstance(k, str) and isinstance(v, list)} if isinstance(found, dict) else {}
        self._notify_options = (stamp, options)
        return options

    def is_open(self, record):
        sent = self.sent_for(record) or {}
        return (record.get('needs_owner') is True and record.get('kind') != 'Project'
                and not self.dismissed_for(record) and sent.get('result') not in ('saved', 'unknown', 'closed'))

    def snapshot(self, csrf=None):
        """Everything the page needs. `csrf` is the host's token when the cockpit serves the inbox."""
        try:
            feeder = json.loads(self.feeder_status.read_text()) if self.feeder_status else None
        except (OSError, ValueError):
            feeder = {'errors': ['Der Status des Feeders ist nicht lesbar.']}
        with self.lock:
            records = list(self.raw_cards().values())
            if any([self._settle_claude(r) for r in records]):
                self.save()
            cards = [self.public(r) for r in records]
            subs = len(self.data['subscriptions'])
        return {'csrf': csrf or self.csrf, 'now': int(time.time()), 'feeder': feeder, 'cards': cards,
                'push': {'available': bool(self.vapid), 'key': self.vapid.public_key if self.vapid else None, 'subscriptions': subs}}

    def counts(self):
        """Open questions by kind, for the cockpit's navigation badge."""
        with self.lock:
            cards = [r for r in self.raw_cards().values() if self.is_open(r)]
        kinds = [r['inbox'].get('type') for r in cards]
        return {'open': len(cards), 'support': kinds.count('phantasia'), 'claude': kinds.count('claude'),
                'todo': kinds.count('todo'), 'alarm': kinds.count('alarm')}

    def api_post(self, route, body):
        """The inbox's actions. The caller has already checked login, origin and CSRF."""
        card = body.get('id') if isinstance(body.get('id'), str) else ''
        if route == '/inbox/api/answer':
            return self.answer(card, body.get('option'), body.get('text'), instance=self._opt(body, 'instance'))
        if route == '/inbox/api/open':
            return self.open_chat(card)
        if route == '/inbox/api/dismiss':
            return self.dismiss(card, body.get('undo') is True, instance=self._opt(body, 'instance'))
        if route == '/inbox/api/push/subscribe':
            return self.subscribe(body.get('subscription'))
        if route == '/inbox/api/push/unsubscribe':
            return self.unsubscribe(body.get('endpoint'))
        if route == '/inbox/api/push/test':
            return self.test_push()
        raise LookupError(route)

    # ------------------------------------------------------------ actions

    def _fetch(self, url):
        request = urllib.request.Request(url, headers={'User-Agent': 'cuntrol-inbox/1', 'Accept': 'text/html'})
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read(200_000).decode('utf-8', 'replace')

    @staticmethod
    def _opt(body, key, limit=128):
        value = body.get(key)
        return value if isinstance(value, str) and 0 < len(value) <= limit else None

    def answer(self, card_id, option=None, text=None, instance=None, op=None):
        """Answer a Phantasia question once. `instance` (from `instance_key`) pins the answer to
        the question the person saw; `op` is the caller's own id, stored with the result.
        A Claude card goes to `answer_claude`."""
        if self.claude_question(self.raw_cards().get(card_id) or {}):
            return self.answer_claude(card_id, option, text, instance=instance, op=op)
        if not self.decide_url:
            raise ValueError('Für Phantasia ist keine Entscheidungsseite eingerichtet.')
        with self.lock:
            record = self.raw_cards().get(card_id)
            info = (record or {}).get('inbox') or {}
            if not record or info.get('type') != 'phantasia' or not record.get('needs_owner') or not info.get('token'):
                raise ValueError('Diese Frage ist nicht mehr offen.')
            self._check_instance(record, instance)
            if (self.sent_for(record) or {}).get('result') in ('sending', 'saved', 'unknown', 'closed'):
                raise ValueError('Für diese Frage wurde schon eine Antwort gesendet.')
            query = {'c': info['case'], 't': info['token']}
            if isinstance(option, int) and not isinstance(option, bool) and 0 <= option < len(info.get('options') or []):
                query['a'] = option
                label = f"{option + 1}) {info['options'][option]}"
            elif isinstance(text, str) and 0 < len(text.strip()) <= 2000:
                query['text'] = text.strip()
                label = text.strip()
            else:
                raise ValueError('Bitte eine Option wählen oder eine Anweisung schreiben.')
            self.data['sent'][card_id] = {'at': int(time.time()), 'answer': label[:300], 'result': 'sending',
                                          'instance': self.instance(record)}
            if isinstance(op, str) and 0 < len(op) <= 128:
                self.data['sent'][card_id]['op'] = op
            self.save()
        try:
            status, body = self.fetch(self.decide_url + '?' + urlencode(query))
            if status == 200 and 'Gespeichert' in body:
                result, message = 'saved', 'Gespeichert. Phantasia setzt es jetzt um.'
            elif status == 200 and 'schon beantwortet' in body:
                result, message = 'closed', 'Diese Frage war schon beantwortet oder ist nicht mehr gültig.'
            else:
                result, message = 'failed', f'Die Entscheidungsseite hat nicht bestätigt (HTTP {status}). Nichts gespeichert.'
        except urllib.error.HTTPError as exc:
            result, message = 'failed', f'Die Entscheidungsseite hat abgelehnt (HTTP {exc.code}). Nichts gespeichert.'
        except (urllib.error.URLError, OSError, TimeoutError):
            # The request may have reached n8n. Never send it again automatically.
            result, message = 'unknown', 'Unklar, ob die Antwort angekommen ist. Bitte auf der Entscheidungsseite prüfen.'
        with self.lock:
            self.data['sent'][card_id].update(result=result, message=message)
            self.save()
        return {'ok': result == 'saved', 'result': result, 'message': message}

    def open_chat(self, card_id):
        with self.lock:
            record = self.raw_cards().get(card_id) or {}
        chat = (record.get('inbox') or {}).get('chat', '')
        if (record.get('inbox') or {}).get('type') not in ('claude', 'claude-chat') or not LOCAL_ID.match(chat):
            raise ValueError('Zu dieser Karte gehört kein Claude-Chat.')
        return self.open_chat_id(chat)

    def open_chat_id(self, chat):
        """Open one Claude Desktop chat on this host (also for a `cuntrol notify` card the chat sent)."""
        if not LOCAL_ID.match(chat or ''):
            raise ValueError('Zu dieser Karte gehört kein Claude-Chat.')
        link = f'claude://claude.ai/epitaxy/{chat}'
        try:
            done = subprocess.run(self.open_command + [link], timeout=15, capture_output=True, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return {'ok': False, 'message': 'Claude Desktop konnte auf diesem Rechner nicht geöffnet werden.'}
        if done.returncode != 0:
            return {'ok': False, 'message': 'Claude Desktop konnte auf diesem Rechner nicht geöffnet werden.'}
        return {'ok': True, 'message': 'Der Chat ist in Claude Desktop auf srv0 geöffnet. Antworte dort.'}

    def dismiss(self, card_id, undo=False, instance=None):
        with self.lock:
            cards = self.raw_cards()
            if card_id in cards:
                self._check_instance(cards[card_id], instance)
            if undo:
                self.data['dismissed'].pop(card_id, None)
            elif card_id in cards:
                self.data['dismissed'][card_id] = {'at': int(time.time()), 'instance': self.instance(cards[card_id])}
            else:
                raise ValueError('Diese Karte gibt es nicht mehr.')
            self.save()
        return {'ok': True}

    def subscribe(self, subscription):
        if not self.vapid:
            raise ValueError('Push ist auf diesem Rechner nicht verfügbar.')
        endpoint = (subscription or {}).get('endpoint')
        keys = (subscription or {}).get('keys') or {}
        if not isinstance(endpoint, str) or not webpush.allowed_endpoint(endpoint) or len(endpoint) > 1000:
            raise ValueError('Dieser Push-Dienst wird nicht unterstützt.')
        if not all(isinstance(keys.get(k), str) and 0 < len(keys[k]) < 200 for k in ('p256dh', 'auth')):
            raise ValueError('Das Push-Abonnement ist unvollständig.')
        with self.lock:
            subs = [s for s in self.data['subscriptions'] if s['endpoint'] != endpoint]
            subs.append({'endpoint': endpoint, 'keys': {'p256dh': keys['p256dh'], 'auth': keys['auth']}, 'at': int(time.time())})
            self.data['subscriptions'] = subs[-10:]
            # A new device starts quiet: only questions that appear from now on are pushed.
            now = int(time.time())
            for rid, record in self.raw_cards().items():
                if self.is_open(record):
                    self.data['pushed'].setdefault(self.instance(record), now)
            self.save()
        return {'ok': True}

    def unsubscribe(self, endpoint):
        with self.lock:
            self.data['subscriptions'] = [s for s in self.data['subscriptions'] if s['endpoint'] != endpoint]
            self.save()
        return {'ok': True}

    def send_all(self, payload):
        with self.lock:
            subs = list(self.data['subscriptions'])
        results = {}
        for sub in subs:
            results[sub['endpoint']] = self.sender(sub, payload)
        gone = [e for e, r in results.items() if r == 'gone']
        if gone:
            with self.lock:
                self.data['subscriptions'] = [s for s in self.data['subscriptions'] if s['endpoint'] not in gone]
                self.save()
        return results

    def test_push(self):
        if not self.data['subscriptions']:
            raise ValueError('Auf keinem Gerät sind Benachrichtigungen aktiviert.')
        results = self.send_all({'title': 'Posteingang · Test', 'body': 'So sehen neue Fragen aus. Tippen öffnet den Posteingang.',
                                 'tag': 'inbox-test', 'url': '/inbox/'})
        sent = sum(r == 'sent' for r in results.values())
        return {'ok': sent > 0, 'message': f'An {sent} von {len(results)} Gerät(en) gesendet.'}

    # ------------------------------------------------------------ push loop

    @staticmethod
    def message(record, reminder=False):
        info = record['inbox']
        if info.get('type') == 'phantasia':
            title = f"NEBULITE Support · C{info.get('case')}"
        elif info.get('type') == 'alarm':
            title = 'NEBULITE Support · Störung'
        elif info.get('type') == 'todo':
            title = f"To-do · C{info.get('case')}"
        else:
            title = f"Claude · {info.get('chat_title', '')}"[:80]
        return {'title': ('Erinnerung · ' if reminder else '') + title, 'body': record.get('title', '')[:180],
                'tag': record['id'][:120], 'url': '/inbox/#' + record['id']}

    def push_tick(self, now=None):
        now = now or time.time()
        with self.lock:
            if not self.vapid or not self.data['subscriptions']:
                return []
            cards = self.raw_cards()
            open_cards = {rid: r for rid, r in cards.items() if self.is_open(r)}
            pushed = self.data['pushed']
            fresh = [r for r in open_cards.values() if self.instance(r) not in pushed]
            hour = datetime.fromtimestamp(now).hour
            start, end = self.quiet_hours
            quiet = (hour >= start or hour < end) if start > end else (start <= hour < end)
            due = [] if quiet else [r for r in open_cards.values() if self.instance(r) in pushed
                                    and self.remind.get(r['inbox'].get('type'))
                                    and now - pushed[self.instance(r)] > self.remind[r['inbox']['type']] * 3600]
            for r in fresh + due:
                pushed[self.instance(r)] = int(now)
            # Keep pushed instances for two days after a card disappears, so a card that
            # is missing for one feeder run does not notify again when it returns.
            live = {self.instance(r) for r in open_cards.values()}
            self.data['pushed'] = {k: v for k, v in pushed.items() if k in live or now - v < 2 * 86400}
            self.save()
        messages = []
        if len(fresh) > 3:
            messages.append({'title': f'{len(fresh)} neue Fragen', 'body': '; '.join(r.get('title', '')[:60] for r in fresh[:3]) + ' …',
                             'tag': 'inbox-batch', 'url': '/inbox/'})
        else:
            messages += [self.message(r) for r in fresh]
        if due:
            messages.append(self.message(due[0], True) if len(due) == 1 else
                            {'title': f'Erinnerung · {len(due)} Fragen warten', 'body': due[0].get('title', '')[:160],
                             'tag': 'inbox-reminder', 'url': '/inbox/'})
        for payload in messages:
            self.send_all(payload)
        return messages

    def push_loop(self, interval=15):
        while not self.closed.wait(interval):
            try:
                self.push_tick()
            except Exception as exc:  # never stop the loop
                print(f'push: {type(exc).__name__}', file=sys.stderr)

    # ------------------------------------------------------------ pairing

    # Pairing tickets live in their own file: `--pair` runs in a second process
    # and must never rewrite the server's state.

    def _tickets(self):
        try:
            return {k: v for k, v in json.loads((self.state / 'pairing.json').read_text()).items() if v > time.time()}
        except (OSError, ValueError, AttributeError):
            return {}

    def pair_link(self, origin):
        nonce = secrets.token_urlsafe(24)
        with self.lock:
            tickets = self._tickets()
            tickets[hashlib.sha256(nonce.encode()).hexdigest()] = time.time() + 15 * 60
            write_json(self.state / 'pairing.json', tickets)
        return origin.rstrip('/') + '/inbox/pair/' + nonce

    def use_pairing(self, nonce):
        with self.lock:
            tickets = self._tickets()
            expires = tickets.pop(hashlib.sha256(nonce.encode()).hexdigest(), 0)
            write_json(self.state / 'pairing.json', tickets)
        return expires > time.time()


def handler_for(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *_):
            pass  # questions and answers are private

        def origin(self):
            return app.origins.get(self.headers.get('Host', ''))

        def headers_common(self):
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                             "connect-src 'self'; worker-src 'self'; manifest-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")

        def cookie(self):
            secure = '; Secure' if self.origin().startswith('https://') else ''
            return f'{COOKIE}={app.session}; HttpOnly; SameSite=Lax; Max-Age=2592000; Path=/inbox{secure}'

        def authorized(self):
            return any(hmac.compare_digest(c.strip(), f'{COOKIE}={app.session}') for c in self.headers.get('Cookie', '').split(';'))

        def json(self, status, body, cookie=None):
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.headers_common()
            if cookie:
                self.send_header('Set-Cookie', cookie)
            self.end_headers()
            self.wfile.write(data)

        def redirect(self, location, cookie=None):
            self.send_response(303)
            self.send_header('Location', location)
            self.send_header('Content-Length', '0')
            self.headers_common()
            if cookie:
                self.send_header('Set-Cookie', cookie)
            self.end_headers()

        def do_GET(self):
            if not self.origin():
                return self.json(403, {'error': 'Ungültiger Host.'})
            route = urlsplit(self.path).path
            if route in ('/', '/inbox'):
                return self.redirect('/inbox/')
            if route in STATIC:
                name, mime = STATIC[route]
                data = (WEB / name).read_bytes()
                self.send_response(200)
                self.send_header('Content-Type', mime + ('' if mime.startswith('image/') else '; charset=utf-8'))
                self.send_header('Content-Length', str(len(data)))
                self.headers_common()
                self.end_headers()
                self.wfile.write(data)
                return
            if route.startswith('/inbox/pair/'):
                if app.use_pairing(route.removeprefix('/inbox/pair/')):
                    return self.redirect('/inbox/', self.cookie())
                return self.json(403, {'error': 'Dieser Zugangslink ist abgelaufen oder wurde schon benutzt.'})
            if route == '/inbox/health':
                return self.json(200, {'ok': True})
            if not self.authorized():
                return self.json(401, {'error': 'Bitte anmelden.', 'code': 'session_required'})
            if route == '/inbox/api/state':
                return self.json(200, app.snapshot())
            if route == '/inbox/api/count':
                return self.json(200, app.counts())
            return self.json(404, {'error': 'Nicht gefunden.'})

        def do_POST(self):
            origin = self.origin()
            if not origin or self.headers.get('Origin') != origin:
                return self.json(403, {'error': 'Diese Anfrage kommt nicht vom Posteingang.'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 20000:
                    return self.json(413, {'error': 'Die Anfrage ist zu groß oder leer.'})
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('Ungültige Anfrage.')
                route = urlsplit(self.path).path
                if route == '/inbox/api/session':
                    if not isinstance(body.get('token'), str) or not hmac.compare_digest(body['token'], app.token):
                        time.sleep(1)
                        return self.json(401, {'error': 'Dieser Zugangsschlüssel ist ungültig.'})
                    return self.json(200, {'ok': True}, self.cookie())
                if not self.authorized():
                    return self.json(401, {'error': 'Bitte anmelden.', 'code': 'session_required'})
                if not hmac.compare_digest(self.headers.get('X-Inbox-CSRF', ''), app.csrf):
                    return self.json(403, {'error': 'Die Seite wird aktualisiert. Bitte noch einmal tippen.', 'code': 'csrf_expired'})
                try:
                    return self.json(200, app.api_post(route, body))
                except LookupError:
                    return self.json(404, {'error': 'Nicht gefunden.'})
            except ValueError as exc:
                return self.json(400, {'error': str(exc)})

    return Handler


def main():
    parser = argparse.ArgumentParser(description='Private inbox for owner questions')
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--pair', metavar='ORIGIN', help='print a one-time login link for ORIGIN and exit')
    parser.add_argument('--show-token', action='store_true', help='print the access key and exit')
    args = parser.parse_args()
    app = Inbox(json.loads(args.config.read_text())['server'])
    if args.pair:
        if args.pair.rstrip('/') not in app.origins.values():
            parser.error('ORIGIN muss eine konfigurierte Adresse des Posteingangs sein.')
        print(app.pair_link(args.pair))
        return 0
    if args.show_token:
        print(app.token)
        return 0
    server = ThreadingHTTPServer(('127.0.0.1', app.port), handler_for(app))
    server.daemon_threads = True
    threading.Thread(target=app.push_loop, daemon=True).start()
    print(f'Posteingang auf http://127.0.0.1:{app.port}/inbox/ (Push {"an" if app.vapid else "nicht verfügbar"})', flush=True)
    try:
        server.serve_forever()
    finally:
        app.closed.set()
    return 0


if __name__ == '__main__':
    sys.exit(main())
