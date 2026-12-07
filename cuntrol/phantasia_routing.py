"""Phantasia owner routing: to-dos and level-B questions go to NEBULITE_Owner (Paperclip), not to Veit.

Phantasia (NEBULITE AI support, n8n workflow) leaves two kinds of owner work in Chatwoot:

- to-dos: label `veit-todo`, attribute `phantasia_todo`. A decision already made (by Veit or by the
  Regelwerk) that someone still has to carry out;
- open owner questions: label `veit-entscheidung`, attribute `phantasia_question`.

Both used to become Cuntrol cards with a push to Veit. The inbox feeder calls `tick()` once a minute:

- **To-dos** (`"todos": "live"`): one Paperclip issue per Chatwoot case, assigned to NEBULITE_Owner in
  project NEBULITE. A later to-do of the same case becomes a comment on its open issue; a closed issue
  gets a new one. Only to-dos with a confirmed issue id stop being owner cards (feeder and owner_bridge
  read `confirmed()`); if Paperclip fails, the card stays as before.
- **Questions** (`"b_questions"`): every open question is classified A (owner) or B (level B or A of
  the skill `autonomie-stufen`). `"shadow"` only logs what would be routed (`routing-shadow.jsonl`), and
  Veit still gets every question. `"live"` hands B questions to the case issue instead of Veit.
  Only money-free items qualify. A refund needs an explicit Regelwerk rule (`REFUND_RULES`), and there is
  none, so every refund stays A. When in doubt: A.
- **Answers** (`"answers": "live"`): a safety net. Veit answered a Phantasia question, but after
  `answer_grace` seconds Phantasia has neither acted on it nor stored it as a to-do. The answer then goes
  to the case issue like a to-do (comment, or a new issue). Until 05.12.2026 such answers vanished
  silently (Chatwoot rejected Phantasia's write, C3080/AUR-783). Only answers since `answers_since`.

Config `~/.config/phantasia-bridge/routing.json` (missing = everything as before), state in
`~/.local/state/phantasia-bridge/`. Stdlib only. Never writes to Chatwoot, never messages a customer,
never moves money: NEBULITE_Owner acts on the issue within its own skill.
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

HOME = Path.home()
CONFIG = HOME / '.config/phantasia-bridge/routing.json'
STATE_DIR = HOME / '.local/state/phantasia-bridge'
CASE_URL = 'https://support.nebulite.berlin/app/accounts/1/conversations/'
DECIDE = 'https://n8n.nebulite.io/webhook/phantasia-v2-decide'
CEO_BERICHT = '/home/veit/.local/share/paperclip-ceo-berichte/ceo_bericht.py'
DEFAULTS = {
    'todos': 'off',            # off | live
    'todos_since': None,       # epoch seconds: the switch time. A case with a to-do from then on goes over whole.
    'backfill': False,         # also cases whose open to-dos are all older, slowly (backfill_* limits)
    'b_questions': 'off',      # off | shadow | live
    'target': 'paperclip',     # paperclip | cuntrol: where to-dos, answers and card instructions go
    'paperclip_api': 'http://127.0.0.1:3100/api',
    'company_id': 'cdc74cb6-6a30-445d-a705-7ddc27cd22e0',
    'project_id': 'fda90781-7496-4077-ad0a-931b9cb7207d',   # NEBULITE
    'agent_id': '50f59294-3c68-4c37-bc18-dadc49b16611',     # NEBULITE_Owner
    'issue_status': 'todo',
    'max_new_issues_per_run': 20,   # flood guard only: Veit answers in bursts (27.11.: 17 to-dos in 20 min)
    'max_waiting_issues': 40,       # routed issues not yet started (backlog/todo); beyond that the card stays with Veit
    'backfill_max_new_per_run': 2,
    'backfill_max_waiting': 4,
    'answers': 'off',               # off | live: owner answers Phantasia did not act on go to the case issue
    'answers_since': None,          # epoch seconds; older answers were checked by hand
    'answer_grace': 1800,           # Phantasia's own chance first (it runs every 2 minutes)
    'answer_check_every': 300,
    'max_answer_issues_per_run': 3,
}
CLOSED = ('done', 'cancelled')
WAITING = ('backlog', 'todo')
STATUS_TTL = 600
SHADOW_KEEP = 30 * 86400
UUID_NS = uuid.UUID('6f1f6c1e-3c55-4b8e-9d7a-7a1f0e7b2c11')


# ---------------------------------------------------------------- config and state

def _paths(feeder_cfg):
    feeder_cfg = feeder_cfg or {}
    state_dir = Path(feeder_cfg.get('routing_state_dir', STATE_DIR))
    return Path(feeder_cfg.get('routing_config', CONFIG)), state_dir / 'routing-state.json', state_dir / 'routing-shadow.jsonl'


def load_config(path):
    try:
        raw = json.loads(Path(path).read_text())
    except FileNotFoundError:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError('routing.json ist kein Objekt')
    cfg = {**DEFAULTS, **raw}
    if cfg['todos'] not in ('off', 'live') or cfg['b_questions'] not in ('off', 'shadow', 'live') or cfg['answers'] not in ('off', 'live'):
        raise ValueError('routing.json: todos und answers müssen off|live sein, b_questions off|shadow|live')
    if cfg['target'] not in ('paperclip', 'cuntrol'):
        raise ValueError('routing.json: target muss paperclip|cuntrol sein')
    if cfg['target'] == 'cuntrol' and cfg['b_questions'] == 'live':
        raise ValueError('routing.json: Stufe-B-Fragen live gibt es nur mit target paperclip')
    return cfg


def client_for(cfg):
    """Where routed items go: Paperclip (NEBULITE_Owner) or, since 07.12.2026, one Cuntrol card per case."""
    if cfg['target'] == 'cuntrol':
        return CuntrolCards()
    return CLIENT(cfg['paperclip_api'], cfg['company_id'])


def load_state(path):
    try:
        state = json.loads(Path(path).read_text())
    except FileNotFoundError:
        state = {}
    state.setdefault('version', 1)
    state.setdefault('cases', {})
    state.setdefault('shadow', {})
    return state


def save_state(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.routing-', suffix='.part')
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(state, handle, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _case(state, cid):
    return state['cases'].setdefault(str(cid), {'issues': [], 'todos': {}, 'questions': {}})


class Routed:
    """What already lies with NEBULITE_Owner: {(cid, key): (identifier, routed_at)}."""

    def __init__(self, todos=None, questions=None, summary=None):
        self.todos, self.questions, self.summary = todos or {}, questions or {}, summary or {}


def confirmed(feeder_cfg=None):
    """Only items with a confirmed issue, and only while the matching switch is live. Never raises."""
    try:
        config_path, state_path, _ = _paths(feeder_cfg)
        cfg, state = load_config(config_path), load_state(state_path)
    except Exception:  # noqa: BLE001 - an unreadable state means: nothing is routed, cards stay
        return Routed()
    return _routed(cfg, state)


def _routed(cfg, state):
    todos, questions = {}, {}
    for cid, case in state['cases'].items():
        idents = {i['id']: i.get('identifier') or i['id'] for i in case.get('issues', [])}
        if cfg['todos'] == 'live':
            for key, rec in case.get('todos', {}).items():
                todos[(int(cid), key)] = (idents.get(rec.get('issue'), ''), rec.get('at', 0))
        if cfg['b_questions'] == 'live':
            for key, rec in case.get('questions', {}).items():
                questions[(int(cid), key)] = (idents.get(rec.get('issue'), ''), rec.get('at', 0))
    return Routed(todos, questions)


# ---------------------------------------------------------------- to-dos

def _js(item, key):
    """Like JavaScript's String(x[key]): health.js builds the same key as `x.id + ':' + x.at`."""
    if key not in item:
        return 'undefined'
    value = item[key]
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def todo_key(item):
    return _js(item, 'id') + ':' + _js(item, 'at')


def todo_items(conv):
    """The entries of `phantasia_todo` (a JSON list; older cases hold a single object)."""
    try:
        items = json.loads((conv.get('custom_attributes') or {}).get('phantasia_todo') or '[]')
    except (TypeError, ValueError):
        items = []
    items = [items] if isinstance(items, dict) else items if isinstance(items, list) else []
    out = []
    for item in items:
        if isinstance(item, dict):
            at = item.get('at')
            out.append({'key': todo_key(item), 'kind': str(item.get('kind') or ''),
                        'text': str(item.get('text') or item.get('question') or ''), 'answer': str(item.get('answer') or ''),
                        'at': at if isinstance(at, (int, float)) else None})
    return out


# ---------------------------------------------------------------- classification of owner questions

MONEY = re.compile(r'€|\b(eur|usd|chf)\b|erstatt|rückzahl|überweis|gutschein|gutschrift|store.?credit|rabatt|kulanz|zahlung'
                   r'|bezahl|nachzahl|aufpreis|rechnung|kosten|gratis|kostenlos|umsonst|paypal|klarna|storn|rückbuchung'
                   r'|chargeback|preis|betrag|\bgeld\b|auszahl|provision|kommission', re.I)
GOODS = re.compile(r'ersatz|versend|versand|verschick|nachschick|rausschick|zuschick|schicken lassen|liefern lassen|nachliefer'
                   r'|neuversand|paket|etikett|label|retoure|rücksend|zurückschick|zurücksend|austausch|tausch|bestellen'
                   r'|bestellung|0-€|vorab|express', re.I)
COMMIT = re.compile(r'zusagen\b|zusichern|versprech|garantier|verbindlich|freigeb|genehmig|akzeptier|annehmen|gewähr'
                    r'|anbieten|angebot|zugangsdaten|passwort|login|vertrag|kündig|lösch|deinstall|einricht|anlegen'
                    r'|vormerk|absag|ablehn', re.I)
OWNER_ONLY = re.compile(r'\bselbst\b|persönlich|\bich (kläre|kümmere|prüfe|antworte|übernehme|melde)'
                        r'|veit (schreibt|antwortet|meldet|ruft|übernimmt)|anrufen|eigenen? prüfung', re.I)
HANDLE = re.compile(r'@\w')
LEGAL = re.compile(r'anwalt|klage|gericht|abmahnung|chargeback|rückbuchung|polizei|datenschutzbehörde|verbraucherzentrale'
                   r'|betrug|strafanzeige|gewährleistung|garantiefall|garantieanspruch', re.I)
REFUND_CONTEXT = re.compile(r'erstatt|rückzahl|storn|widerruf|rückbuchung|chargeback|geld zurück|refund|gutschein|rabatt', re.I)
SUPPLIER = re.compile(r'\b(SMS|DHL|DPD|UPS|GLS|Hermes|Carrier|Spedition|Lager|Fulfillment|Paketdienst|Zusteller)\b')
ASK_SUPPLIER = re.compile(r'frag|bitten|\bbitte\b|anforder|anfrag|prüfen lassen|nachforsch|nachhak|klären|bestätig|nennen'
                          r'|\bmelden\b|\bmeldet\b', re.I)
CUSTOMER_INFO = re.compile(r'zwischenstand|rückfrage|nach(zu)?reichen|ferndiagnose|rückmeldung geben|bescheid geben'
                           r'|link\b.{0,40}(schick|send|nenn|einfüg)'
                           r'|bitten,? .{0,80}(foto|video|details|angaben|bestellnummer|gerät|browser|screenshot)', re.I)
UNSUBSCRIBE = re.compile(r'abmeld|abbestell|austrag|unsubscribe|newsletter', re.I)
UNSHIPPED = re.compile(r'unfulfilled|unversendet|unversandt|nicht versendet|noch nicht (versendet|verschickt)', re.I)
SAME_PRICE = re.compile(r'gleiche[nrs]? preis|preisgleich|same price', re.I)
CHANGE = re.compile(r'ändern|umstellen', re.I)
OWNER_ACTIONS_A = ('refund_or_money', 'collaboration', 'legal')
# Explicit refund rules from the Regelwerk (prompt/system.md, support-policy.md, shop refund policy). Stand
# 28.11.2026: none. The refund policy only refunds an approved voluntary return after inspection, and that
# approval is a decision. A rule would look like {'name': ..., 'pattern': re.compile(...), 'max_eur': 50}.
REFUND_RULES = ()
EUR = re.compile(r'(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|eur\b)', re.I)


def _norm(text):
    return ' '.join(str(text or '').split())


def classify_question(q):
    """{'cls': 'A'|'B', 'rule', 'reason', 'rec', 'alt_money_goods'} for one Phantasia owner question.
    Judges the action that would be taken, i.e. the recommended option. Default: A."""
    options = [_norm(o) for o in q.get('options') or []]
    rec_index = q.get('recommended') if isinstance(q.get('recommended'), int) and 0 <= q.get('recommended', -1) < len(options) else 0
    rec = options[rec_index] if options else ''
    question = _norm(q.get('question'))
    alt = any(MONEY.search(o) or GOODS.search(o) or COMMIT.search(o) for i, o in enumerate(options) if i != rec_index)
    out = {'cls': 'A', 'rule': 'default', 'reason': 'Keine Stufe-B-Regel passt, bleibt bei Veit.', 'rec': rec,
           'rec_index': rec_index, 'alt_money_goods': bool(alt)}

    def a(rule, reason):
        out.update(rule=rule, reason=reason)
        return out

    def b(rule, reason):
        out.update(cls='B', rule=rule, reason=reason)
        return out

    if not rec:
        return a('no_options', 'Keine Optionen.')
    action = str(q.get('owner_action') or '')
    if action in OWNER_ACTIONS_A:
        return a('owner_action_' + action, f'Phantasia ordnet die Frage als {action} ein.')
    if re.search(r'erstatt|rückzahl|zurückzahl', rec, re.I):
        amounts = [float(x.replace(',', '.')) for x in EUR.findall(rec)]
        if amounts and max(amounts) <= 50:
            for rule in REFUND_RULES:
                if rule['pattern'].search(question + ' ' + rec) and max(amounts) <= rule['max_eur']:
                    return b('refund_rule_' + rule['name'], f"Erstattung bis {rule['max_eur']} € nach Regel {rule['name']}.")
            return a('refund_without_rule', 'Erstattung bis 50 €, aber keine ausdrückliche Regel im Regelwerk.')
        return a('refund', 'Erstattung über 50 € oder ohne Betrag.')
    if LEGAL.search(question) or LEGAL.search(rec):
        return a('legal', 'Rechtliches, Gewährleistung oder Rückbuchung.')
    if HANDLE.search(rec):
        return a('third_party', 'Kontakt zu einem Dritten außerhalb des Falls.')
    if OWNER_ONLY.search(rec):
        return a('owner_only', 'Die Empfehlung verlangt eine Handlung von Veit selbst.')
    money, goods, commit = MONEY.search(rec), GOODS.search(rec), COMMIT.search(rec)
    if UNSHIPPED.search(question) and SAME_PRICE.search(question) and CHANGE.search(rec) and not money \
            and not REFUND_CONTEXT.search(question):
        return b('order_change_same_price', 'Bestelländerung an unversendeter Bestellung zum gleichen Preis (Regelwerk 21.11.).')
    if money or goods or commit:
        hit = (money or goods or commit).group(0)
        return a('money_goods_commitment', f'Die Empfehlung enthält Geld, Ware oder eine Zusage („{hit}“).')
    if UNSUBSCRIBE.search(rec):
        return b('unsubscribe', 'Abmeldung genau wie gewünscht (Regelwerk).')
    if SUPPLIER.search(rec) and ASK_SUPPLIER.search(rec):
        return b('supplier_question', 'Rückfrage oder Auskunft an SMS bzw. Versanddienst ohne Zusage.')
    if CUSTOMER_INFO.search(rec) and not REFUND_CONTEXT.search(question):
        return b('support_info', 'Support-Antwort ohne Geld: Zwischenstand, Rückfrage, Diagnose oder Link.')
    return out


# ---------------------------------------------------------------- personal data out of issue texts

EMAIL = re.compile(r'[\w.+-]+@[\w-]+(\.[\w-]+)+')
PHONE = re.compile(r'\+?\d[\d /-]{8,}\d')
IBAN = re.compile(r'\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}\b')
STREET = re.compile(r'\b[A-ZÄÖÜ][\wäöüß-]*(straße|strasse|str\.|weg|allee|platz|gasse|ring|damm|ufer|veien)\s*\d+\w?\b', re.I)
POSTCODE = re.compile(r'\b(?!(?:19|20)\d{2}\b)\d{4,5}\s+[A-ZÄÖÜ][a-zäöüß]+')


def scrub(text, names=()):
    """Names of the contact, emails, long numbers (phone, tracking), IBANs and addresses out; order numbers stay."""
    text = EMAIL.sub('(E-Mail im Fall)', str(text or ''))
    text = IBAN.sub('(IBAN im Fall)', text)
    text = STREET.sub('(Adresse im Fall)', text)
    text = POSTCODE.sub('(Ort im Fall)', text)
    text = PHONE.sub(lambda m: m.group(0) if re.fullmatch(r'\d{4}-\d{2}-\d{2}', m.group(0)) else '(Nummer im Fall)', text)
    for name in sorted({n for n in names if len(n) >= 3}, key=len, reverse=True):
        text = re.sub(r'(?<!\w)' + re.escape(name) + r'(?!\w)', 'Kunde', text, flags=re.I)
    return text


NOT_A_NAME = {'Shopify', 'Bestellung', 'Kunde', 'Kundin', 'Veit', 'NEBULITE', 'Phantasia', 'SMS', 'DHL', 'DPD', 'UPS',
              'Instagram', 'Affiliate', 'Interner', 'Testkontakt', 'Update', 'Zu', 'Bei', 'Die', 'Der', 'Das'}
LEADING_NAME = re.compile(r'\s*([A-ZÄÖÜ][a-zäöüß]+(?:\s+[A-ZÄÖÜ][a-zäöüß]+){0,2})\s*\(')


def contact_names(conv, *texts):
    """Name parts of the contact, plus a name that opens a Phantasia text as in "Vorname Nachname (#1234 …)"."""
    sender = ((conv.get('meta') or {}).get('sender') or {})
    parts = re.split(r'[\s,()/._-]+', str(sender.get('name') or ''))
    parts.append(str(sender.get('email') or '').split('@')[0])
    for text in texts:
        m = LEADING_NAME.match(str(text or ''))
        if m and not set(m.group(1).split()) & NOT_A_NAME:
            parts += m.group(1).split()
    return [p for p in parts if p]


def clip(text, limit):
    text = _norm(text)
    return text if len(text) <= limit else text[:limit - 1] + '…'


# ---------------------------------------------------------------- Paperclip

class RoutingError(Exception):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Paperclip:
    """The local Paperclip API (deployment local_trusted on 127.0.0.1, no key). Three calls only."""

    def __init__(self, api, company):
        self.api, self.company = api.rstrip('/'), company
        self.opener = build_opener(ProxyHandler({}), _NoRedirect())

    def _call(self, method, path, body=None):
        request = Request(self.api + path, method=method, data=None if body is None else json.dumps(body).encode(),
                          headers={'Accept': 'application/json', 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=20) as response:
                return response.status, json.loads(response.read(2_000_001) or b'null')
        except HTTPError as exc:
            raise RoutingError(f'Paperclip HTTP {exc.code} bei {method} {path.split("?")[0]}') from None
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise RoutingError(f'Paperclip nicht erreichbar ({type(exc).__name__})') from None

    def create_issue(self, body):
        status, issue = self._call('POST', f'/companies/{self.company}/issues', body)
        if status not in (200, 201) or not isinstance(issue, dict) or not issue.get('id'):
            raise RoutingError(f'Paperclip hat das Issue nicht bestätigt (HTTP {status})')
        return issue

    def get_issue(self, issue_id):
        status, issue = self._call('GET', f'/issues/{issue_id}')
        if status != 200 or not isinstance(issue, dict) or issue.get('id') != issue_id:
            raise RoutingError(f'Paperclip-Issue nicht lesbar (HTTP {status})')
        return issue

    def comment(self, issue_id, body, request_key):
        status, comment = self._call('POST', f'/issues/{issue_id}/comments',
                                     {'body': body, 'clientRequestId': str(uuid.uuid5(UUID_NS, request_key))})
        if status not in (200, 201) or not isinstance(comment, dict) or not comment.get('id'):
            raise RoutingError(f'Paperclip hat den Kommentar nicht bestätigt (HTTP {status})')
        return comment


CLIENT = Paperclip  # tests replace it


class CuntrolCards:
    """The Paperclip calls above, served by Cuntrol notify cards: one card per Chatwoot case.

    Since 07.12.2026 NEBULITE runs in a Claude Desktop session instead of Paperclip's NEBULITE_Owner
    (paused). The card has priority low (Egal: collapsed, no push): it is work for that session, not a
    question for Veit. Whoever finishes the case closes it with `cuntrol notify --done <key>`; a later
    to-do of the same case then opens it again with the new text."""

    LEAD = ('Für die Claude-Desktop-Session NEBULITE (Commerce-Lead), nicht für Veit. Arbeitsliste: '
            '~/git/portfolio-ops/nebulite/claude-worklist.md. Fertig: Beleg als private Notiz im Fall, '
            'Label veit-todo entfernen, diese Karte mit „cuntrol notify --done {key}“ schließen.')

    def __init__(self, records_dir=None):
        from . import notify
        self.notify, self.records_dir = notify, records_dir

    def _path(self, card_id):
        return Path(self.records_dir or self.notify.RECORDS) / (card_id + '.json')

    def create_issue(self, body):
        match = re.match(r'phantasia-route:C(\d+):', body.get('idempotencyKey') or '')
        if not match:
            raise RoutingError('Cuntrol-Karte ohne Fallnummer')
        key = f'phantasia-C{match.group(1)}'
        details = self.LEAD.format(key=key) + '\n\n' + (body.get('description') or '')
        record = self.notify.build('NEBULITE', body.get('title') or f'Phantasia-Fall C{match.group(1)}', CASE_URL + match.group(1),
                                   details, key, 'low', 'Fall lesen, umsetzen, Beleg in Chatwoot, dann Karte schließen.',
                                   source='phantasia_routing')
        try:
            self.notify.save(record, self.records_dir)
        except (ValueError, OSError) as exc:
            raise RoutingError(f'Cuntrol-Karte nicht gespeichert ({type(exc).__name__})') from None
        return {'id': record['id'], 'identifier': record['id'], 'status': 'todo'}

    def get_issue(self, issue_id):
        """Open card: todo. Done, gone, or an older Paperclip issue id: done, so the next item makes a new card."""
        try:
            record = json.loads(self._path(issue_id).read_text()) if str(issue_id).startswith(self.notify.PREFIX) else None
        except (OSError, ValueError):
            record = None
        status = 'todo' if record and record.get('status') != 'Done' else 'done'
        return {'id': issue_id, 'identifier': issue_id, 'status': status}

    def comment(self, issue_id, body, request_key):
        try:
            record = json.loads(self._path(issue_id).read_text())
        except (OSError, ValueError):
            raise RoutingError('Cuntrol-Karte nicht lesbar') from None
        marker = f'[{request_key}]'
        if marker not in record.get('details', ''):
            text = record.get('details', '') + f'\n\n---\n{marker} ' + body
            record['details'] = text if len(text) <= 9000 else text[:3000] + '\n…\n' + text[-5900:]
            record.update(status='Waiting', needs_owner=True, verified_at=self.notify.now_iso())
            try:
                self.notify.save(record, self.records_dir)
            except (ValueError, OSError) as exc:
                raise RoutingError(f'Cuntrol-Karte nicht gespeichert ({type(exc).__name__})') from None
        return {'id': request_key}


# ---------------------------------------------------------------- issue texts

def _strip_prefix(text):
    return re.sub(r'^Veit-Entscheidung( vom [\d.]+)? umsetzen:\s*', '', _norm(text))


def todo_block(items, names):
    lines = []
    for item in items:
        when = time.strftime('%d.%m.%Y %H:%M', time.localtime(item['at'])) if item.get('at') else 'ohne Datum'
        lines.append(f"- **{scrub(clip(_strip_prefix(item['text']), 600), names)}**")
        answer = _norm(item.get('answer'))
        if answer and answer not in _norm(item['text']):
            lines.append(f"  Entscheidung: {scrub(clip(answer, 400), names)}")
        if 'Stufe B (NEBULITE_Owner)' in item['text'] + answer:
            lines.append("  Achtung: Diese Entscheidung traf NEBULITE_Owner nach Stufe B, nicht Veit. "
                         "Sie deckt nur eine Umsetzung ohne Geld, Ware und Zusage.")
        kind = item.get('kind') if item.get('kind') not in (None, '', 'none', 'other') else 'ohne Einordnung'
        lines.append(f"  Art: {kind} · angelegt {when}")
    return '\n'.join(lines)


def question_block(cid, q, verdict, names):
    options = '\n'.join(f"  {i + 1}) {scrub(_norm(o), names)}" + (' (Empfehlung)' if i == verdict['rec_index'] else '')
                        for i, o in enumerate(q.get('options') or []))
    text = quote('Stufe B (NEBULITE_Owner): ')
    return (f"Phantasia hat eine Frage gestellt, die nach `autonomie-stufen` Stufe B ist ({verdict['reason']}). "
            f"Sie geht an dich statt an Veit.\n\n> {scrub(clip(q.get('question'), 1200), names)}\n\n{options}\n\n"
            "Antworte nur, wenn die Antwort ohne Geld, Ware und Zusage auskommt. Rufe dazu den Entscheidungslink auf: "
            f"`{DECIDE}?c={cid}&t=<token>&text={text}<deine Antwort>`. Das Token steht im Chatwoot-Fall im Attribut "
            "`phantasia_question` (Feld `token`); es gehört nicht in Issues oder Kommentare. "
            "Die Notiz im Fall lautet dann „Veit-Entscheidung: Freitext: Stufe B (NEBULITE_Owner): …“, "
            "so erkennt Phantasia sie, und man sieht, dass du entschieden hast. Phantasia setzt sie danach im Fall um. "
            "Braucht die richtige Antwort doch Geld, Ware oder eine Zusage, antworte nicht über den Link, sondern "
            "geh nach Stufe C des Skills vor und vermerke das hier.")


HOW_TO = (
    "## So gehst du vor\n"
    "1. Fall lesen: Verlauf, private Notizen „Veit-Entscheidung: …“ und das Attribut `phantasia_todo`. "
    "In Shopify und bei SMS (Chatwoot-Thread C3032) prüfen, ob es schon erledigt ist.\n"
    "2. Ausführen nach dem Skill `autonomie-stufen`. Veits Entscheidung im Fall deckt genau die beschriebene "
    "Aktion. Weicht die Ausführung ab (anderer Betrag, anderer Empfänger, neue Kosten), ist es Stufe C. "
    "Was nur Veit kann (Überweisung, sein eigener Login, physische Arbeit), ist Stufe D. "
    f"Stufe-B-Aktionen protokollierst du mit `python3 {CEO_BERICHT} stufe-b …`.\n"
    "3. Kunden schreibt Phantasia. Du schreibst dem Kunden nur, wenn die Aufgabe selbst es verlangt (etwa einen "
    "Code oder eine Sendungsnummer mitteilen), einmal, im Fall in Chatwoot. Alles Weitere beantwortet Phantasia.\n"
    "4. Fertig: Beleg ins Issue (Shopify-ID, SMS-Mail, Notiz). Das Label `veit-todo` gilt für den ganzen Fall: "
    "Entferne es erst, wenn alle offenen Aufgaben im Attribut `phantasia_todo` erledigt oder überholt sind, "
    "dann das Issue auf `done` setzen.\n"
    "5. Personendaten bleiben in Chatwoot und Shopify. Hier stehen nur Fall- und Bestellnummern.")


def _names(conv, items=(), question=None):
    # `asked`: the Phantasia question behind an answer item; it opens with the customer's name like a to-do text.
    return contact_names(conv, *[i['text'] for i in items], *[i.get('asked') for i in items], (question or {}).get('question'))


def issue_body(cid, conv, items=(), question=None, verdict=None, lead=None):
    names = _names(conv, items, question)
    parts = [f"Phantasia (NEBULITE KI-Support) hat im Chatwoot-Fall C{cid} Arbeit für das Team hinterlegt. "
             "Bisher landete sie als Karte bei Veit, seit 28.11.2026 bist du zuständig. Es gibt ein Issue pro Fall: "
             "Neue Aufgaben dieses Falls kommen als Kommentar dazu.", f"Fall: {CASE_URL}{cid}"]
    if lead:
        parts.append(lead)
    if items:
        parts.append('## Offen\n' + todo_block(items, names))
    if question is not None:
        parts.append('## Frage von Phantasia\n' + question_block(cid, question, verdict, names))
    parts.append(HOW_TO)
    return '\n\n'.join(parts)


def issue_title(cid, conv, items=(), question=None):
    names = _names(conv, items, question)
    if items:
        return f"Phantasia-To-do C{cid}: " + scrub(clip(_strip_prefix(items[0]['text']), 110), names)
    return f"Phantasia-Frage C{cid}: " + scrub(clip((question or {}).get('question'), 110), names)


def comment_body(cid, conv, items=(), question=None, verdict=None, lead=None):
    names = _names(conv, items, question)
    if items:
        head = f"{lead}\n\n" if lead else f"Neue Aufgabe aus Phantasia im Fall C{cid} ({CASE_URL}{cid}):\n\n"
        return head + todo_block(items, names) + '\n\nVorgehen wie in der Beschreibung.'
    return f"Neue Frage von Phantasia im Fall C{cid}:\n\n" + question_block(cid, question, verdict, names)


# ---------------------------------------------------------------- routing

def _issue_status(pc, issue, now, fresh=False):
    if fresh or now - issue.get('checked_at', 0) >= STATUS_TTL or issue.get('status') not in CLOSED + WAITING + ('in_progress', 'in_review', 'blocked'):
        got = pc.get_issue(issue['id'])
        issue.update(status=got.get('status'), identifier=got.get('identifier') or issue.get('identifier'), checked_at=now)
    return issue.get('status')


def _deliver(pc, cfg, state, cid, conv, now, items=(), question=None, verdict=None, budget=None, lead=None):
    """Comment on the case's open issue or create a new one. Returns the issue record, or None if paced."""
    case = _case(state, cid)
    current = case['issues'][-1] if case['issues'] else None
    key = items[0]['key'] if items else f"q:{question.get('id')}:{question.get('token')}"
    if current and _issue_status(pc, current, now, fresh=True) not in CLOSED:
        pc.comment(current['id'], comment_body(cid, conv, items, question, verdict, lead), f"phantasia-C{cid}-{key}")
        return current
    if budget is not None and not budget():
        return None
    issue = pc.create_issue({
        'title': issue_title(cid, conv, items, question), 'description': issue_body(cid, conv, items, question, verdict, lead),
        'status': cfg['issue_status'], 'priority': 'medium', 'projectId': cfg['project_id'],
        'assigneeAgentId': cfg['agent_id'], 'idempotencyKey': f"phantasia-route:C{cid}:{key}"[:255]})
    record = {'id': issue['id'], 'identifier': issue.get('identifier'), 'status': issue.get('status'),
              'created_at': now, 'checked_at': now}
    case['issues'].append(record)
    return record


def route_todos(pc, cfg, state, todo_convs, now, summary):
    """A case with a to-do since the switch goes over whole, older open to-dos included: the label veit-todo is
    per case, so the agent must see everything it would close. Cases with only older to-dos wait for the backfill."""
    since = cfg.get('todos_since')
    forward, backfill = [], []
    for conv in todo_convs or []:
        cid = int(conv['id'])
        case = state['cases'].get(str(cid)) or {}
        open_items = [i for i in todo_items(conv) if i['key'] not in case.get('todos', {})]
        if not open_items:
            continue
        fresh = [i for i in open_items if since is None or (i['at'] is not None and i['at'] >= since)]
        if fresh:
            forward.append((min(i['at'] or 0 for i in fresh), cid, conv, open_items))
        elif cfg.get('backfill'):
            backfill.append((min(i['at'] or 0 for i in open_items), cid, conv, open_items))
    if not forward and not backfill:
        return
    waiting = 0
    for issue in [i for c in state['cases'].values() for i in c.get('issues', [])]:
        if issue.get('status') not in CLOSED:
            try:
                waiting += _issue_status(pc, issue, now) in WAITING
            except RoutingError:
                waiting += 1  # unknown counts as waiting: pace rather than flood
    made = {'all': 0, 'forward': 0, 'backfill': 0}

    def budget_for(kind, max_new, max_waiting):
        def budget():
            if made[kind] >= max_new or waiting + made['all'] >= max_waiting:
                summary[kind + '_paced'] = summary.get(kind + '_paced', 0) + 1
                return False
            made[kind] += 1
            made['all'] += 1
            return True
        return budget

    plans = [(sorted(forward, key=lambda p: p[0]), budget_for('forward', cfg['max_new_issues_per_run'], cfg['max_waiting_issues'])),
             (sorted(backfill, key=lambda p: p[0]), budget_for('backfill', cfg['backfill_max_new_per_run'], cfg['backfill_max_waiting']))]
    for pending, budget in plans:
        for _, cid, conv, items in pending:
            try:
                issue = _deliver(pc, cfg, state, cid, conv, now, items=items, budget=budget)
            except RoutingError as exc:
                summary.setdefault('errors', []).append(f'C{cid}: {exc}')
                continue
            if issue:
                for item in items:
                    _case(state, cid)['todos'][item['key']] = {'issue': issue['id'], 'at': now}
                summary['todos_routed'] = summary.get('todos_routed', 0) + len(items)


def handle_questions(pc, cfg, state, questions, now, shadow_path, summary):
    lines = []
    for conv, q in questions or []:
        cid = int(conv['id'])
        qkey = f"{q.get('id')}:{q.get('token')}"
        verdict = classify_question(q)
        seen = f"{cid}|{qkey}"
        if seen not in state['shadow']:
            state['shadow'][seen] = now
            names = contact_names(conv, q.get('question'))
            lines.append(json.dumps({
                'logged_at': now, 'mode': cfg['b_questions'], 'cid': cid, 'question_id': q.get('id'),
                'asked_at': q.get('asked_at'), 'owner_action': q.get('owner_action'), 'cls': verdict['cls'],
                'rule': verdict['rule'], 'reason': verdict['reason'], 'rec_index': verdict['rec_index'],
                'rec': clip(scrub(verdict['rec'], names), 300), 'alt_money_goods': verdict['alt_money_goods'],
                'question': clip(scrub(q.get('question'), names), 400)}, ensure_ascii=False))
            summary['logged'] = summary.get('logged', 0) + 1
        if verdict['cls'] == 'B':
            summary['b_open'] = summary.get('b_open', 0) + 1
        if cfg['b_questions'] != 'live' or verdict['cls'] != 'B' or qkey in _case(state, cid)['questions']:
            continue
        try:
            issue = _deliver(pc, cfg, state, cid, conv, now, question=q, verdict=verdict)
        except RoutingError as exc:
            summary.setdefault('errors', []).append(f'C{cid}: {exc}')
            continue
        _case(state, cid)['questions'][qkey] = {'issue': issue['id'], 'at': now}
        summary['questions_routed'] = summary.get('questions_routed', 0) + 1
    if lines:
        shadow_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(shadow_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a') as handle:
            handle.write('\n'.join(lines) + '\n')
    state['shadow'] = {k: v for k, v in state['shadow'].items() if now - v < SHADOW_KEEP}


def _int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def stuck_answer(conv, now, since, grace):
    """Veit's answer to a Phantasia question that Phantasia has not acted on after `grace` seconds, as a to-do
    item for `_deliver`; else None. Phantasia clears `phantasia_owner_answer` when it acts, and stores the
    decision as a to-do whose id is the question id: then `route_todos` carries it, not this."""
    ca = conv.get('custom_attributes') or {}
    answer, at = _norm(ca.get('phantasia_owner_answer')), _int(ca.get('phantasia_owner_answer_at'))
    if not answer or not at or since is None or at < since or now - at < grace or _int(ca.get('phantasia_done_at')) >= at:
        return None
    try:
        question = json.loads(ca.get('phantasia_question') or 'null')
    except (TypeError, ValueError):
        question = None
    question = question if isinstance(question, dict) else {}
    qid = str(question.get('id') or f'C{conv["id"]}')
    if any(item['key'].startswith(qid + ':') for item in todo_items(conv)):
        return None
    asked = clip(_norm(question.get('question')), 300)
    return {'key': f'answer:{qid}:{at}', 'qid': qid, 'kind': str(question.get('owner_action') or ''), 'at': at, 'answer': answer,
            'asked': _norm(question.get('question')),
            'text': f'Veit-Entscheidung umsetzen: {answer}' + (f' (Frage: {asked})' if asked else '')}


def answer_lead(cid, item, now):
    when = time.strftime('%d.%m.%Y %H:%M', time.localtime(item['at']))
    return (f"**Eine Entscheidung, die Phantasia nicht umgesetzt hat** (Fall C{cid}, {CASE_URL}{cid}): Phantasias Frage an "
            f"Veit wurde am {when} über den Entscheidungslink beantwortet (von Veit, außer die Antwort beginnt mit "
            f"„Stufe B (NEBULITE_Owner)“). {max(1, (now - item['at']) // 60)} Minuten später hatte Phantasia sie weder "
            "umgesetzt noch als Aufgabe gespeichert, deshalb kommt sie direkt zu dir. Lies vor dem Ausführen den Fall: Hat "
            "Phantasia oder jemand anderes es inzwischen erledigt, nichts doppelt tun, nur den Beleg hier eintragen.")


def route_answers(pc, cfg, state, answer_convs, now, summary):
    made = 0
    for conv in answer_convs or []:
        cid = int(conv['id'])
        item = stuck_answer(conv, now, cfg.get('answers_since'), cfg['answer_grace'])
        if not item:
            continue
        case = _case(state, cid)
        answers = case.setdefault('answers', {})
        if item['key'] in answers or any(k.startswith(item['qid'] + ':') for k in case.get('todos', {})):
            continue
        if made >= cfg['max_answer_issues_per_run']:
            summary['answers_paced'] = summary.get('answers_paced', 0) + 1
            continue
        try:
            issue = _deliver(pc, cfg, state, cid, conv, now, items=[item], lead=answer_lead(cid, item, now))
        except RoutingError as exc:
            summary.setdefault('errors', []).append(f'C{cid}: {exc}')
            continue
        answers[item['key']] = {'issue': issue['id'], 'at': now}
        made += 1
        summary['answers_routed'] = summary.get('answers_routed', 0) + 1


def tick(feeder_cfg, questions, todo_convs, now=None, client=None, answer_source=None):
    """One feeder run. Returns Routed with everything confirmed at NEBULITE_Owner plus a summary.
    Paperclip failures go into summary['errors'] and leave the cards where they were.
    `answer_source()` returns recent conversations for the answer safety net; it is called only when due."""
    now = int(now or time.time())
    config_path, state_path, shadow_path = _paths(feeder_cfg)
    cfg = load_config(config_path)
    state = load_state(state_path)
    summary = {'todos': cfg['todos'], 'b_questions': cfg['b_questions'], 'answers': cfg['answers']}
    if cfg['todos'] == 'off' and cfg['b_questions'] == 'off' and cfg['answers'] == 'off':
        return Routed(summary=summary)
    pc = client or client_for(cfg)
    if cfg['todos'] == 'live' and todo_convs is not None:
        route_todos(pc, cfg, state, todo_convs, now, summary)
    if cfg['b_questions'] != 'off' and questions is not None:
        handle_questions(pc, cfg, state, questions, now, shadow_path, summary)
    if cfg['answers'] == 'live' and now - _int(state.get('answers_checked_at')) >= cfg['answer_check_every']:
        convs = {int(c['id']): c for c in (todo_convs or [])}
        try:
            convs.update({int(c['id']): c for c in (answer_source() if answer_source else [])})
        except Exception as exc:  # noqa: BLE001 - Chatwoot unreadable: try again next time
            summary.setdefault('errors', []).append(f'Antworten nicht lesbar: {type(exc).__name__}')
        else:
            route_answers(pc, cfg, state, list(convs.values()), now, summary)
            state['answers_checked_at'] = now
    save_state(state_path, state)
    routed = _routed(cfg, state)
    routed.summary = summary
    return routed


# ---------------------------------------------------------------- an instruction from a Cuntrol card

def owner_instruction(cid, title, text, request_id, now=None, client=None, feeder_cfg=None):
    """Veit wrote on a Phantasia alert card in Cuntrol ("Antwort in C2989 nicht zugestellt", "Phantasia
    bearbeitet C… immer wieder"). The text goes to NEBULITE_Owner like a to-do: a comment on the case's
    open issue, else a new issue. Idempotent per `request_id`. Reads the routing state, never writes it
    (the feeder owns it). Returns the issue identifier; raises RoutingError."""
    now = int(now or time.time())
    cid = int(cid)
    config_path, state_path, _ = _paths(feeder_cfg)
    cfg = load_config(config_path)
    state = load_state(state_path)
    pc = client or client_for(cfg)
    item = {'key': f'cuntrol:{request_id}', 'kind': 'Veit-Anweisung', 'at': now, 'text': f'Veit-Entscheidung umsetzen: {text}'}
    lead = (f"**Anweisung von Veit aus Cuntrol** zur Meldung „{clip(title, 200)}“ (Fall C{cid}, {CASE_URL}{cid}). "
            "Die Meldung kam vom Phantasia-Wächter (owner_bridge). Erst den Fall lesen, dann umsetzen; was "
            "Phantasia oder jemand anderes schon erledigt hat, nicht doppelt tun.")
    view = {'cases': {str(cid): json.loads(json.dumps(_case(state, cid)))}}  # a copy: the state stays unwritten
    issue = _deliver(pc, cfg, view, cid, {'id': cid}, now, items=[item], lead=lead)
    return issue.get('identifier') or issue['id']


# ---------------------------------------------------------------- shadow comparison

OWNER_NOTE = re.compile(r'^(Veit-Entscheidung|Entscheidung von Veit|Veit:)\s*:?\s*', re.I)


def answer_kind(text, rec_index):
    body = OWNER_NOTE.sub('', str(text or '').strip())
    if body.lower().startswith('freitext:'):
        return 'Freitext'
    m = re.match(r'(\d)\)', body)
    if m:
        return 'Empfehlung' if int(m.group(1)) - 1 == rec_index else 'andere Option'
    return 'Freitext'


def compare(entries, fetch_messages):
    """Each logged question with the owner's actual answer: the first owner note after it was asked."""
    rows = []
    for e in entries:
        notes = [m for m in fetch_messages(e['cid']) if m.get('private') and OWNER_NOTE.match(str(m.get('content') or '').strip())
                 and m.get('created_at', 0) > (e.get('asked_at') or e['logged_at']) - 5]
        notes.sort(key=lambda m: m.get('created_at', 0))
        kind = answer_kind(notes[0]['content'], e.get('rec_index', 0)) if notes else 'offen'
        rows.append({**e, 'answer': kind})
    return rows


def _report(rows):
    out = ['| Fall | gefragt | Klasse | Regel | Empfehlung | Veits Antwort |', '|---|---|---|---|---|---|']
    for r in rows:
        asked = time.strftime('%d.%m. %H:%M', time.localtime(r.get('asked_at') or r['logged_at']))
        out.append(f"| C{r['cid']} | {asked} | {r['cls']} | {r['rule']} | {clip(r['rec'], 70)} | {r['answer']} |")
    b = [r for r in rows if r['cls'] == 'B' and r['answer'] != 'offen']
    same = sum(r['answer'] == 'Empfehlung' for r in b)
    out.append('')
    out.append(f"Stufe B: {sum(r['cls'] == 'B' for r in rows)} von {len(rows)} Fragen, davon {len(b)} beantwortet; "
               f"Veit wählte {same}× die Empfehlung, {sum(r['answer'] == 'andere Option' for r in b)}× eine andere Option, "
               f"{sum(r['answer'] == 'Freitext' for r in b)}× Freitext.")
    return '\n'.join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Phantasia-Weiterleitung an NEBULITE_Owner')
    sub = parser.add_subparsers(dest='cmd', required=True)
    cmp_ = sub.add_parser('compare', help='Schattenprotokoll gegen Veits echte Antworten (liest Chatwoot)')
    cmp_.add_argument('--days', type=float, default=3)
    cmp_.add_argument('--bridge', default=str(HOME / 'git/portfolio-ops/nebulite/phantasia/owner_bridge.py'))
    sub.add_parser('status', help='Schalter und Stand der Weiterleitung')
    args = parser.parse_args(argv)
    config_path, state_path, shadow_path = _paths({})
    if args.cmd == 'status':
        cfg, state = load_config(config_path), load_state(state_path)
        issues = [i for c in state['cases'].values() for i in c['issues']]
        print(json.dumps({'todos': cfg['todos'], 'todos_since': cfg['todos_since'], 'b_questions': cfg['b_questions'],
                          'cases': len(state['cases']), 'issues': [(i.get('identifier'), i.get('status')) for i in issues],
                          'todos_routed': sum(len(c['todos']) for c in state['cases'].values()),
                          'questions_routed': sum(len(c['questions']) for c in state['cases'].values()),
                          'shadow_logged': len(state['shadow'])}, ensure_ascii=False, indent=1))
        return 0
    from .inbox_feeder import load_bridge
    bridge = load_bridge(args.bridge)
    tok = bridge.admin_token()
    since = time.time() - args.days * 86400
    entries = [json.loads(line) for line in shadow_path.read_text().splitlines() if line.strip()] if shadow_path.exists() else []
    entries = [e for e in entries if e['logged_at'] >= since]
    cache = {}

    def fetch(cid):
        if cid not in cache:
            out, before = [], None
            for _ in range(15):
                r = bridge.http('GET', bridge.CW + f'/api/v1/accounts/1/conversations/{cid}/messages' + (f'?before={before}' if before else ''),
                                {'api_access_token': tok})
                page = (r or {}).get('payload') or []
                if not page:
                    break
                out, before = page + out, page[0]['id']
                if len(page) < 20 or page[0].get('created_at', 0) < since - 86400:
                    break
            cache[cid] = out
        return cache[cid]
    print(_report(compare(entries, fetch)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
