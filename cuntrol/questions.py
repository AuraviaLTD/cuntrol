"""Open owner questions for desktop notifiers, read through the app interface.

Platform-neutral and standard library only, so a frontend can run under the
system Python (the GNOME one needs PyGObject, which the venv lacks). It gives:

* `Client`: login with the cockpit's access key, `GET /app/api/sync` with an ETag,
  and the op ledger (`POST /app/api/op`, `GET /app/api/op?id=`). Answers go through
  the ledger exactly like the Android app's: each op id acts at most once, and never
  onto a card or question instance that changed since the owner saw it.
* `questions_of`: every open owner question in one sync, by the Android app's rules
  (android/core/.../Questions.kt and Attention.kt, which port the cockpit's
  "Für mich" from web/app.js). Keep the three in step.
* `plan`: what to show and what to withdraw after a sync. A first run starts quiet.
* `answer_op`, `open_op`, `dismiss_op`: the ops a notifier sends.

Delivery words follow Cuntrol's rule: a request that never left may be sent again
with the same op id; one that may have arrived is only *asked about*, never resent
blindly; an unclear delivery stays unclear.
"""
import gzip
import hashlib
import http.client
import json
import re
import socket
import time
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

DEFAULT_URL = 'http://127.0.0.1:18882'
# Where a browser opens the cockpit: loopback has no browser login (Veit, 12.12.2026), so links go here.
OPEN_URL = 'https://cuntrol.lol'
DEFAULT_TOKEN = Path.home() / '.local/state/cuntrol/access-token'
PRIORITIES = ('urgent', 'normal', 'low')  # cuntrol/priority.py; this file also runs alone

SUPPORT, CLAUDE, COCKPIT = 'support', 'claude', 'cockpit'
PICTURES = ('image/png', 'image/jpeg', 'image/webp', 'image/gif')
VIDEOS = ('video/mp4', 'video/webm', 'video/quicktime')
MAX_MEDIA = 64 * 1024 * 1024


class Unreachable(Exception):
    """The request never reached Cuntrol: nothing happened, the same op may go again."""


class Unclear(Exception):
    """The request may have reached Cuntrol: ask the ledger before doing anything else."""


class LoginFailed(Exception):
    """The access key is missing or Cuntrol refused it."""


# ---------------------------------------------------------------- client

class Client:
    def __init__(self, url=DEFAULT_URL, token_file=DEFAULT_TOKEN, timeout=20):
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.netloc or parts.path not in ('', '/'):
            raise ValueError('Die Cuntrol-Adresse muss eine genaue http(s)-Adresse ohne Pfad sein.')
        self.url = f'{parts.scheme}://{parts.netloc}'
        self.token_file = Path(token_file).expanduser()
        self.timeout = timeout
        self.cookie = None
        self.csrf = None
        self.etag = None
        self.data = None

    def _open(self, method, path, body=None, headers=None):
        """(status, headers, bytes). Unreachable if nothing left; Unclear for a POST that may have arrived."""
        h = {'Origin': self.url, 'Accept-Encoding': 'gzip', 'User-Agent': 'cuntrol-desktop/1'}
        if self.cookie:
            h['Cookie'] = self.cookie
        if body is not None:
            h['Content-Type'] = 'application/json'
        h.update(headers or {})
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        request = urllib.request.Request(self.url + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                if response.headers.get('Content-Encoding') == 'gzip':
                    raw = gzip.decompress(raw)
                return response.status, response.headers, raw
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
            finally:
                exc.close()
            return exc.code, exc.headers, raw
        except urllib.error.URLError as exc:
            # Refused, no route, unknown name: the request never reached Cuntrol.
            if isinstance(exc.reason, (ConnectionRefusedError, socket.gaierror, FileNotFoundError)) or method == 'GET':
                raise Unreachable(str(exc.reason)) from exc
            raise Unclear(str(exc.reason)) from exc
        except (TimeoutError, socket.timeout, http.client.HTTPException, ConnectionError, OSError) as exc:
            if method == 'GET':
                raise Unreachable(type(exc).__name__) from exc
            raise Unclear(type(exc).__name__) from exc

    @staticmethod
    def _json(raw):
        try:
            return json.loads(raw or b'{}')
        except ValueError:
            return {}

    def login(self):
        try:
            token = self.token_file.read_text().strip()
        except OSError as exc:
            raise LoginFailed(f'Der Zugangsschlüssel {self.token_file} ist nicht lesbar.') from exc
        self.cookie = None
        # /api/session only checks the key and sets a cookie: safe to repeat.
        try:
            status, headers, raw = self._open('POST', '/api/session', {'token': token})
        except Unclear as exc:
            raise Unreachable(str(exc)) from exc
        if status != 200:
            raise LoginFailed(self._json(raw).get('error') or f'Anmeldung abgelehnt (HTTP {status}).')
        for value in headers.get_all('Set-Cookie') or []:
            pair = value.split(';', 1)[0].strip()
            if pair.startswith('cuntrol='):
                self.cookie = pair
        if not self.cookie:
            raise LoginFailed('Cuntrol hat keine Sitzung gesetzt.')

    def _get(self, path, headers=None):
        if not self.cookie:
            self.login()
        status, h, raw = self._open('GET', path, headers=headers)
        if status == 401:
            self.login()
            status, h, raw = self._open('GET', path, headers=headers)
        return status, h, raw

    def fetch(self, url, limit=MAX_MEDIA):
        """The bytes of a card attachment of this cockpit (an absolute URL from `questions_of`), or None."""
        parts = urlsplit(url)
        if f'{parts.scheme}://{parts.netloc}' != self.url or not parts.path.startswith('/api/attachments/') or '..' in parts.path:
            return None
        status, _, raw = self._get(parts.path + ('?' + parts.query if parts.query else ''), {'Accept': '*/*'})
        return raw if status == 200 and 0 < len(raw) <= limit else None

    def sync(self):
        """(data, changed). Unchanged state costs one 304."""
        status, headers, raw = self._get('/app/api/sync', {'If-None-Match': self.etag} if self.etag and self.data else None)
        if status == 304 and self.data is not None:
            return self.data, False
        if status != 200:
            raise Unreachable(f'Sync: HTTP {status}')
        data = self._json(raw)
        if not isinstance(data.get('cockpit'), dict):
            raise Unreachable('Sync: unerwartete Antwort')
        self.data, self.etag = data, headers.get('ETag')
        self.csrf = data.get('csrf') or data['cockpit'].get('csrf')
        return data, True

    def counts(self):
        """Open inbox questions by kind (`/inbox/api/count`): a cheap check between full syncs."""
        status, _, raw = self._get('/inbox/api/count')
        if status == 404:
            return None  # this cockpit serves no inbox
        if status != 200:
            raise Unreachable(f'Zähler: HTTP {status}')
        return self._json(raw)

    def events(self, stop):
        """Yield once per cockpit revision (`/api/events`, server-sent events) until `stop` is set.

        The cockpit sends its current revision on connect, then one event per change of
        its cards and a heartbeat every 15 seconds. Inbox records are not part of it.
        """
        if not self.cookie:
            self.login()
        request = urllib.request.Request(self.url + '/api/events', headers={
            'Cookie': self.cookie, 'Origin': self.url, 'Accept': 'text/event-stream', 'User-Agent': 'cuntrol-desktop/1'})
        try:
            response = urllib.request.urlopen(request, timeout=60)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 401:
                self.cookie = None
            raise Unreachable(f'Ereignisse: HTTP {exc.code}') from exc
        except (urllib.error.URLError, OSError) as exc:
            raise Unreachable(str(exc)) from exc
        with response:
            while not stop.is_set():
                try:
                    line = response.readline()
                except (OSError, http.client.HTTPException) as exc:
                    raise Unreachable(type(exc).__name__) from exc
                if not line:
                    raise Unreachable('Ereignisse: Verbindung beendet')
                if line.startswith(b'data:'):
                    yield

    def refresh_csrf(self):
        status, _, raw = self._get('/app/api/session')
        if status != 200:
            raise Unreachable(f'Sitzung: HTTP {status}')
        self.csrf = self._json(raw).get('csrf')

    def submit(self, op):
        """The ledger's answer: state done, conflict, failed, retry or unknown.

        403/401 mean the cockpit refused before its ledger: nothing happened, so the
        same op goes once more with a fresh login or CSRF token.
        """
        if not self.cookie:
            self.login()
        if not self.csrf:
            self.refresh_csrf()
        for attempt in (1, 2):
            status, _, raw = self._open('POST', '/app/api/op', op, {'X-Cuntrol-CSRF': self.csrf or ''})
            body = self._json(raw)
            if status == 200:
                return body
            if attempt == 1 and status == 401:
                self.login()
                self.refresh_csrf()
                continue
            if attempt == 1 and status == 403 and body.get('code') == 'csrf_expired':
                self.refresh_csrf()
                continue
            # Refused by the cockpit itself (Host, Origin, size): never reached the ledger.
            return {'op_id': op['op_id'], 'state': 'failed', 'result': 'refused',
                    'message': body.get('error') or f'Cuntrol hat abgelehnt (HTTP {status}). Nichts gesendet.'}
        return {'op_id': op['op_id'], 'state': 'failed', 'result': 'refused', 'message': 'Anmeldung fehlgeschlagen. Nichts gesendet.'}

    def status(self, op_id):
        status, _, raw = self._get('/app/api/op?id=' + quote(op_id))
        if status != 200:
            raise Unreachable(f'Ledger: HTTP {status}')
        return self._json(raw)

    def deliver(self, op):
        """Submit once; after an unclear send only ask the ledger, and resend only an op it never saw."""
        try:
            return self.submit(op)
        except Unclear:
            pass
        try:
            seen = self.status(op['op_id'])
        except (Unreachable, LoginFailed):
            return {'op_id': op['op_id'], 'state': 'unknown', 'result': 'unknown',
                    'message': 'Die Verbindung brach ab. Unklar, ob die Antwort angekommen ist. Bitte im Cockpit prüfen.'}
        if seen.get('state') == 'unseen':
            return self.submit(op)  # the ledger never saw this op id: nothing happened
        if seen.get('state') == 'sending':
            seen = dict(seen, state='unknown', message='Cuntrol stellt die Antwort gerade zu. Bitte gleich im Cockpit prüfen.')
        return seen


# ---------------------------------------------------------------- rules

NEGATIVE = re.compile(
    r'^(nein\b|no\b|noch nicht\b|not now\b|nicht\b|ablehnen\b|decline\b|abbrechen\b|cancel\b|stoppen\b|stop\b)|'
    r'\b(?:brauche|benötige|nutze|möchte|will|need|use|want)\b.{0,48}\b(?:nicht|not)\b', re.I)
POSITIVE = re.compile(
    r'^(ja\b|yes\b|ok(?:ay)?\b|bestätig|confirm|freigeben|approve|genehmigen|sende|send\b|weiter|proceed|bezahlen|pay\b)|'
    r'^ich\s+(?:brauche|benötige|nutze|möchte|will)\b|^i\s+(?:need|use|want)\b', re.I)


def choice_tone(choice):
    text = choice.strip()
    if NEGATIVE.search(text):
        return 'negative'
    return 'positive' if POSITIVE.search(text) else 'neutral'


def ordered_choices(choices):
    rank = {'positive': 0, 'neutral': 1, 'negative': 2}
    return sorted(choices, key=lambda c: rank[choice_tone(c)])


def _strings(value):
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _text(card, key):
    value = card.get(key)
    return value if isinstance(value, str) else ''


class Attention:
    """The cockpit's "Für mich" rules (Attention.kt, from web/app.js)."""

    def __init__(self, cards, demo=False, today=None):
        self.all = cards
        self.demo = demo
        self.today = today or date.today()
        self.active_groups = {(c.get('attention_group'), c.get('visibility')) for c in cards
                              if isinstance(c.get('attention_group'), str) and self._state(c) == 'active'}

    @staticmethod
    def paperclip(c):
        return str(c.get('id', '')).startswith('paperclip-')

    def _runtime(self, c):
        r = c.get('codex')
        return r if isinstance(r, dict) and not self.paperclip(c) else None

    def _state(self, c):
        r = self._runtime(c)
        if r is None:
            return None
        return 'stale' if r.get('stale') is True else (r.get('state') if isinstance(r.get('state'), str) else 'unknown')

    def has_active_work(self, c):
        r, state = self._runtime(c), self._state(c)
        if r is not None and state == 'active' and r.get('active_for_card') is not False:
            return True
        group = c.get('attention_group')
        if not isinstance(group, str):
            return False
        # Another card of the same group and visibility at work (c itself is caught by state).
        return state == 'active' or (group, c.get('visibility')) in self.active_groups

    def has_runtime_request(self, c):
        r = self._runtime(c)
        if r is None or r.get('stale') is True or r.get('state') not in ('waiting_input', 'waiting_approval'):
            return False
        requests = [q for q in r.get('requests') or [] if isinstance(q, dict) and q.get('request_scope') != 'owner']
        return any(((q.get('response') or {}).get('state')) not in ('accepted', 'delivered', 'completed') for q in requests)

    def is_attention(self, c):
        if self.paperclip(c):
            return str(c['id']).startswith('paperclip-attention-') and c.get('needs_owner') is True and c.get('status') != 'Done'
        return not self.has_active_work(c) and (c.get('needs_owner') is True or self.has_runtime_request(c))

    @staticmethod
    def is_open(c):
        return c.get('status') != 'Done'

    @staticmethod
    def owner_unavailable(c):
        return c.get('owner_state') in ('archived', 'removed')

    @staticmethod
    def paperclip_form(c):
        return 'paperclip_questions' in c or 'paperclip_confirmation' in c

    @staticmethod
    def replies(c):
        return [r for r in c.get('replies') or [] if isinstance(r, dict)]

    def unresolved_native_reply(self, c):
        """An earlier answer to the same native Paperclip decision still on its way or unclear."""
        if str(c.get('id', '')).startswith('paperclip-attention-issue_thread_interaction-'):
            for r in self.replies(c):
                if r.get('state') in ('sending', 'queued', 'unknown'):
                    return r
        return None

    def current_reply(self, c):
        unresolved = self.unresolved_native_reply(c)
        if unresolved is not None:
            return unresolved
        return next((r for r in self.replies(c) if r.get('revision') == c.get('revision')), None)

    def paperclip_form_open(self, c):
        """The Paperclip form is offered (web: paperclipForm, Android: Attention.paperclipFormOpen)."""
        questions = c.get('paperclip_questions')
        return (self.paperclip_form(c) and not c.get('source_error')
                and (c.get('reply_delivery') or {}).get('available') is True
                and str(c.get('id', '')).startswith('paperclip-attention-') and c.get('needs_owner') is True
                and self.unresolved_native_reply(c) is None and not self.answer_was_submitted(c)
                and (isinstance(c.get('paperclip_confirmation'), dict) or (isinstance(questions, list) and bool(questions))))

    def is_answered(self, c):
        state = (self.current_reply(c) or {}).get('state')
        return state == 'delivered' or (self.demo and state == 'demo')

    def answer_is_pending(self, c):
        return (self.current_reply(c) or {}).get('state') in ('sending', 'queued')

    def answer_was_submitted(self, c):
        state = (self.current_reply(c) or {}).get('state')
        return state in ('sending', 'queued', 'unknown', 'delivered') or (self.demo and state == 'demo')

    @staticmethod
    def priority(c):
        """urgent, normal or low: the cockpit's `priority` (hand-set or from the source), else
        derived from `urgency` like cuntrol/priority.py does for an older cockpit."""
        if c.get('priority') in PRIORITIES:
            return c['priority']
        urgency = c.get('urgency')
        return 'urgent' if urgency in ('urgent', 'critical') else 'low' if urgency == 'low' else 'normal'

    def is_due_critical(self, c):
        if not self.is_open(c) or c.get('urgency') != 'critical' or self.priority(c) != 'urgent':
            return False
        try:
            if isinstance(c.get('due_at'), str):
                due = datetime.fromisoformat(c['due_at'].replace('Z', '+00:00')).astimezone().date()
            elif isinstance(c.get('due_on'), str):
                due = date.fromisoformat(c['due_on'])
            else:
                return False
        except ValueError:
            return False
        return not due > self.today

    def urgency_rank(self, c):
        """Sort key of "Für mich": 3 today critical, 2 critical, 1 urgent, 0 normal, -1 low."""
        if not self.is_open(c):
            return 0
        level = self.priority(c)
        if level == 'low':
            return -1
        if level == 'normal':
            return 0
        if self.is_due_critical(c):
            return 3
        return 2 if c.get('urgency') == 'critical' else 1

    @staticmethod
    def offer_choices(c):
        """The server's card choices (cuntrol/card_answers.py) a notification can send in one tap:
        [(label, id)]. A choice that needs a confirmation stays in the cockpit and the app."""
        offer = c.get('answer_offer')
        if not isinstance(offer, dict):
            return None
        return [(ch['label'], ch['id']) for ch in offer.get('choices') or []
                if isinstance(ch, dict) and isinstance(ch.get('label'), str) and isinstance(ch.get('id'), str)
                and ch.get('confirm') is not True]

    def card_choices(self, c):
        if not self.is_open(c) or self.owner_unavailable(c) or self.has_runtime_request(c) or self.answer_was_submitted(c):
            return []
        offered = self.offer_choices(c)
        if offered is not None:
            return [label for label, _ in offered] if c.get('needs_owner') is True else []
        if self.paperclip(c):
            return []
        if not isinstance(c.get('thread_id'), str) and not self.demo:
            return []
        return ordered_choices(_strings(c.get('choices'))) if c.get('needs_owner') is True else []

    def can_reply(self, c):
        """The Android detail view's rule for the answer field."""
        # A Paperclip form card takes free text as a comment on its task once the server offers it.
        return ((c.get('reply_delivery') or {}).get('available') is True and not self.owner_unavailable(c)
                and self.is_open(c) and not self.has_runtime_request(c)
                and (not self.paperclip_form(c) or isinstance(c.get('answer_offer'), dict)))

    def attention_key(self, c):
        """Cards with the same key are one decision: "Für mich" shows the first."""
        return ('private:' if c.get('visibility') == 'private' else 'team:') + (
            'codex:' + c['thread_id'] if self.has_runtime_request(c) and isinstance(c.get('thread_id'), str)
            else str(c.get('attention_group') or c.get('id')))

    def for_me(self, cards, locally_answered=()):
        """"Für mich" in three parts (Attention.forMe in Attention.kt, forMeSplit in web/app.js).

        (now, later, archived): `now` are the decisions not seen since they last
        changed, in attention_cards order, plus live Codex requests (a task is
        blocked on them, seen or not); `later` the rest once marked seen;
        `archived` the archived ones (tidy's parked ones too) that are not also
        open as an active card. Only `now` counts and rings; a new revision makes
        a card unread, so it moves back up by itself.
        """
        active = self.attention_cards([c for c in cards if c.get('archived') is not True], locally_answered)
        keys = {self.attention_key(c) for c in active}
        archived = [c for c in self.attention_cards([c for c in cards if c.get('archived') is True], locally_answered)
                    if self.attention_key(c) not in keys]
        now = [c for c in active if c.get('unread') is True or self.has_runtime_request(c)]
        return (now, [c for c in active if c not in now], archived)

    def attention_cards(self, cards, locally_answered=()):
        items = sorted((c for c in cards if (self.is_open(c) or self.has_runtime_request(c)) and self.is_attention(c)),
                       key=self.urgency_rank, reverse=True)  # stable, like sortedByDescending
        tasks = [t for t in items if t.get('kind') != 'Project']
        keys, out = set(), []
        for c in items:
            if ((self.is_answered(c) or self.answer_is_pending(c) or c.get('id') in locally_answered)
                    and not self.is_due_critical(c) and not self.has_runtime_request(c)):
                continue
            if c.get('kind') == 'Project' and any(
                    (t.get('visibility') == 'private') == (c.get('visibility') == 'private')
                    and ((t.get('thread_id') == c.get('thread_id') and t.get('project') == c.get('project'))
                         or (c.get('attention_group') is not None and t.get('attention_group') == c.get('attention_group')))
                    and (not self.is_due_critical(c) or self.is_due_critical(t)) for t in tasks):
                continue
            key = self.attention_key(c)
            if key in keys:
                continue
            keys.add(key)
            out.append(c)
        return out


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _when(value):
    """An ISO time or epoch seconds as local "11.12. 14:05", else ''."""
    from datetime import datetime
    try:
        if isinstance(value, (int, float)):
            moment = datetime.fromtimestamp(value)
        elif isinstance(value, str) and value:
            moment = datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone()
        else:
            return ''
    except (ValueError, OverflowError, OSError):
        return ''
    return moment.strftime('%d.%m.%Y %H:%M')


LOOPBACK = re.compile(r'^https?://(?:127\.0\.0\.1|localhost|\[::1\]):18882(?=/|$)')


def _absolute(base, url):
    """A link a browser can open: own paths on `base`, the cockpit's own loopback address moved to `base`."""
    if not isinstance(url, str) or not url:
        return ''
    if LOOPBACK.match(url):
        return LOOPBACK.sub(base, url)
    if url.startswith(('http://', 'https://', 'file://')):
        return url
    return base + url if url.startswith('/') and not url.startswith('//') else ''


def _info(*pairs, shown=()):
    """[label, text] rows for the detail window: empty ones and repeats of the question text left out."""
    seen = {s.strip() for s in shown if s}
    rows = []
    for label, text in pairs:
        text = text.strip() if isinstance(text, str) else ''
        if text and text not in seen:
            seen.add(text)
            rows.append([label, text])
    return rows


def _attachment_links(base, card):
    links = []
    for a in card.get('attachments') or []:
        if isinstance(a, dict):
            url = _absolute(base, a.get('url') or a.get('path') or a.get('href'))
            if url:
                links.append([_text(a, 'title') or _text(a, 'name') or {'image': 'Bild', 'video': 'Video'}.get(a.get('type'), 'Datei'), url])
    return links


def _media(base, card):
    """Pictures and videos the card asks to approve, for showing them inline: [{kind, url, name, mime}].
    By the type the cockpit checked, never by file name; only its own authenticated attachments."""
    out = []
    for a in card.get('attachments') or []:
        if not isinstance(a, dict) or not isinstance(a.get('url'), str) or not a['url'].startswith('/api/attachments/'):
            continue
        kind, mime = a.get('type'), a.get('mime') if isinstance(a.get('mime'), str) else ''
        if kind == 'image' or kind == 'file' and mime in PICTURES:
            media = 'image'
        elif kind == 'video' or kind == 'file' and mime in VIDEOS:
            media = 'video'
        else:
            continue
        out.append({'kind': media, 'url': base + a['url'], 'mime': mime or ('video/mp4' if media == 'video' else ''),
                    'name': _text(a, 'name') or _text(a, 'title') or _text(a, 'alt') or ('Video' if media == 'video' else 'Bild')})
    return out[:8]


def inbox_open(card):
    """The web inbox's rule: open, not hidden, and no answer recorded for this instance."""
    return (card.get('needs_owner') is True and card.get('dismissed') is not True and card.get('kind') != 'Project'
            and (card.get('sent') or {}).get('result') not in ('saved', 'unknown', 'closed', 'sending'))


def questions_of(data, base=DEFAULT_URL, answered_here=(), today=None, open_base=OPEN_URL):
    """Every open owner question in one sync, as dicts a frontend renders.

    `base` is where this notifier fetches (media); `open_base` where a browser opens
    the card and its links, so they land on an address with a browser login.

    `answered_here`: (card id, expected) pairs this notifier answered and the sync
    does not show yet; they stay out, like answers waiting in the phone's outbox.
    """
    base, media_base = (open_base or base).rstrip('/'), base.rstrip('/')
    answered_here = set(answered_here)
    out = []
    for c in ((data.get('inbox') or {}).get('cards') or []):
        if not isinstance(c, dict) or not isinstance(c.get('id'), str) or not inbox_open(c):
            continue
        kind, instance = c.get('type'), c.get('instance_key') or f"{c['id']}|{c.get('asked_at', '')}"
        if kind in ('claude-chat', 'sms_wait') or (c['id'], instance) in answered_here:
            continue
        case = c.get('case') if isinstance(c.get('case'), int) else '?'
        customer = f" · {c['customer']}" if _text(c, 'customer') else ''
        q = {'key': 'i:' + sha(instance), 'area': 'inbox', 'id': c['id'], 'expected': instance, 'known': [],
             'url': f"{base}/inbox/#{quote(c['id'], safe='')}", 'options': [], 'recommended': None,
             'urgent': False, 'answer': None, 'open_chat': False, 'dismiss': False}
        if kind == 'phantasia':
            q.update(channel=SUPPORT, title=f'NEBULITE Support · C{case}{customer}',
                     text=_text(c, 'question') or _text(c, 'title'), options=_strings(c.get('options')),
                     recommended=c.get('recommended') if isinstance(c.get('recommended'), int) else None,
                     urgent=c.get('urgency') in ('urgent', 'critical'), answer='support')
        elif kind == 'alarm':
            q.update(channel=SUPPORT, title='NEBULITE Support · Störung', urgent=True, dismiss=True,
                     text=_text(c, 'title') + (('\n' + _text(c, 'outcome')) if _text(c, 'outcome') else ''))
        elif kind == 'todo':
            q.update(channel=SUPPORT, title=f'To-do · C{case}{customer}', text=_text(c, 'title'), dismiss=True)
        elif kind == 'claude':
            # A chat that waits through the Cuntrol Stop hook takes the answer on the card (route "inbox").
            q.update(channel=CLAUDE, title='Claude · ' + (_text(c, 'chat_title') or _text(c, 'project')),
                     text=_text(c, 'title'), options=_strings(c.get('options')), open_chat=True,
                     answer='inbox' if c.get('answerable') is True else None)
        else:
            continue  # anything new: shown in the inbox, never rung
        chat = kind == 'claude'  # "next" and the chat name only repeat the window title and its chat button
        q['info'] = _info(('Frage', _text(c, 'title')), ('Stand', _text(c, 'outcome')),
                          ('Nächster Schritt', '' if chat else _text(c, 'next')), ('Projekt', _text(c, 'project')),
                          ('Gefragt', _when(c.get('asked_at'))), shown=[q['text'], q['title']])
        q['links'] = [[label, url] for label, url in (('Fall öffnen', _absolute(base, c.get('case_url'))),
                                                      ('Seite öffnen', _absolute(base, c.get('page_url')))) if url]
        out.append(q)
    cockpit = data.get('cockpit') or {}
    cards = [c for c in cockpit.get('cards') or [] if isinstance(c, dict) and isinstance(c.get('id'), str)]
    attention = Attention(cards, demo=cockpit.get('demo') is True, today=today)
    answered_cards = {card for card, _ in answered_here}
    # Only what is new for the owner rings: seen and archived decisions wait under "Für später".
    for c in attention.for_me(cards, answered_cards)[0]:
        if attention.priority(c) == 'low':
            continue  # priority "Egal": shown in "Für mich", never rung
        choices = attention.card_choices(c)
        ids = dict(attention.offer_choices(c) or [])
        private = c.get('visibility') == 'private'
        reply = attention.can_reply(c)
        out.append({
            # A reworded question (title, next step or choices) is a new question; a new outcome text is not.
            'key': 'c:' + sha('\0'.join([c['id'], _text(c, 'title'), _text(c, 'next'), '\1'.join(_strings(c.get('choices')))])),
            'area': 'cockpit', 'id': c['id'], 'expected': _text(c, 'revision'),
            'known': [r['id'] for r in attention.replies(c) if isinstance(r.get('id'), str)],
            'channel': COCKPIT, 'title': (_text(c, 'project') or 'Cuntrol') + (' · privat' if private else ''),
            'text': _text(c, 'title') + (('\n' + _text(c, 'next')) if _text(c, 'next') else ''),
            'options': choices if reply else [], 'recommended': None, 'urgent': attention.urgency_rank(c) > 0,
            'answer': 'reply' if reply else None, 'open_chat': False, 'dismiss': False,
            'url': f'{base}/?view=inbox' + ('&scope=private' if private else ''),
            'choice_ids': [ids.get(label) for label in choices] if reply and ids else [],
            'info': _info(('Stand', _text(c, 'outcome')), ('Details', _text(c, 'details')),
                          ('Mail', ' · '.join(filter(None, [_text(c, 'mail_subject'), _text(c, 'mail_from') and 'von ' + _text(c, 'mail_from')]))),
                          ('Mail-Auszug', _text(c, 'mail_preview')),
                          ('Wartet auf', _text(c, 'waiting_on')), ('Fällig', _text(c, 'due_on') or _when(c.get('due_at'))),
                          ('Bisherige Antworten', '\n'.join(_text(r, 'text') or _text(r, 'label') for r in attention.replies(c)[-3:])),
                          ('Quelle', _text(c, 'evidence')), ('Geändert', _when(c.get('changed_at'))),
                          shown=[_text(c, 'title'), _text(c, 'next')]),
            'links': [[label, url] for label, url in [['Quelle öffnen', _absolute(base, c.get('source_url'))]] if url]
                     + _attachment_links(base, c),
            'media': _media(media_base, c),
        })
    return out


def plan(previous, questions, first_run, now=None):
    """(post, withdraw, notified): new questions to show, keys no longer open, and the new memory.

    A first run starts quiet, like a newly subscribed browser. A question missing for a
    while (one feeder run) is remembered for two days and does not ring again.
    """
    now = int(now if now is not None else time.time())
    current = {q['key']: q for q in questions}
    post = [] if first_run else [q for q in questions if q['key'] not in previous]
    withdraw = {k for k in previous if k not in current}
    notified = {k: at for k, at in previous.items() if k in current or now - at < 2 * 86400}
    for k in current:
        notified[k] = now
    return post, withdraw, notified


# ---------------------------------------------------------------- ops

def _op(kind, q, **extra):
    return dict(op_id=str(uuid.uuid4()), kind=kind, card=q['id'], expected=q['expected'], known_replies=list(q['known']), **extra)


def answer_op(q, option=None, text=None):
    """The op for one answer: an option index or free text, never both."""
    if q.get('answer') not in ('support', 'inbox', 'reply'):
        raise ValueError('Diese Frage wird nicht hier beantwortet.')
    inbox = q['answer'] in ('support', 'inbox')
    text = text.strip() if isinstance(text, str) else ''
    if option is not None:
        if not isinstance(option, int) or isinstance(option, bool) or not 0 <= option < len(q['options']):
            raise ValueError('Diese Option gibt es nicht.')
        if inbox:
            return _op('inbox_answer', q, option=option)
        choice = (q.get('choice_ids') or [None] * len(q['options']))[option]
        if choice:  # a server choice: the cockpit maps its id to the text and side effects
            return _op('reply', q, text=q['options'][option], choice=choice)
        return _op('reply', q, text=q['options'][option])  # the cockpit answers a choice with its label
    limit, words = {'support': (2000, '2.000'), 'inbox': (4000, '4.000')}.get(q['answer'], (8000, '8.000'))
    if not 0 < len(text) <= limit:
        raise ValueError(f'Bitte eine Option wählen oder eine Antwort mit höchstens {words} Zeichen schreiben.')
    return _op('inbox_answer' if inbox else 'reply', q, text=text)


def open_op(q):
    if not q.get('open_chat'):
        raise ValueError('Zu dieser Frage gehört kein Claude-Chat.')
    return _op('inbox_open', q)


def dismiss_op(q):
    if not q.get('dismiss'):
        raise ValueError('Diese Frage lässt sich hier nicht ausblenden.')
    return _op('inbox_dismiss', q, flag=False)


def answer_label(q, option=None, text=None):
    if option is not None:
        return f'{option + 1}) {q["options"][option]}' if q.get('answer') == 'support' else q['options'][option]
    return (text or '').strip()


def main(argv=None):
    """`python3 -m cuntrol.questions --check`: log in, sync and count open questions (no content)."""
    import argparse
    from collections import Counter
    parser = argparse.ArgumentParser(prog='python3 -m cuntrol.questions')
    parser.add_argument('--check', action='store_true', required=True)
    parser.add_argument('--url', default=DEFAULT_URL)
    parser.add_argument('--token-file', default=str(DEFAULT_TOKEN))
    args = parser.parse_args(argv)
    client = Client(args.url, args.token_file)
    started = time.time()
    data, _ = client.sync()
    qs = questions_of(data, client.url)
    counts = Counter(q['channel'] for q in qs)
    answerable = sum(1 for q in qs if q['answer'])
    print(f'Cuntrol erreichbar ({time.time() - started:.2f} s). Offene Fragen: {len(qs)} '
          f'(Support {counts[SUPPORT]}, Claude {counts[CLAUDE]}, Für mich {counts[COCKPIT]}); '
          f'{answerable} direkt beantwortbar.')


if __name__ == '__main__':
    main()
