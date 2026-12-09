"""What the owner can answer on a card, and where the answer goes.

Every open card should be answerable on the card itself, not only by opening
Gmail or Paperclip. The server publishes one offer per card in the snapshot
(`answer_offer`): the route, ready choices and whether free text is accepted.
The web, the Android app and the desktop notifiers render that offer; they do
not port the rules. The web (`/api/reply`) and the app's op ledger send a
choice by its id and `resolve` maps it back to the text and side effects here,
so one tap means the same thing everywhere.

Routes:

* ``codex``: the card's Codex task (mail triage, project work). Text is an
  instruction to that task. Gmail cards get three standing choices. None of
  them sends mail: "Antwort entwerfen" asks for a Gmail draft only.
* ``paperclip``: a native Paperclip answer (interaction response) or a comment
  on the issue (`paperclip_reply`).
* ``paperclip_issue``: an owner ticket (blocked or in review at the board).
  Free text is a comment; "Erledigt" and "Abbrechen" close the ticket with
  that comment, both behind a confirmation.
* ``paperclip_approval``: approve or reject a Paperclip approval (confirmed),
  free text is a comment on the approval.
* ``paperclip_decision``: decide a native Paperclip decision with one of its
  options (confirmed). Text typed with the option goes along as the decision's
  input; text alone has nowhere to go (a decision takes no comments).
* ``notify``: a `cuntrol notify` question. No agent is bound to the card, so
  the answer is stored on it; the asking session reads it with
  `cuntrol notify --answer KEY`.

Choice ids are stable for one card revision. A choice that changes something
outside Cuntrol beyond a plain answer carries ``confirm: True``.
"""
import re
from urllib.parse import urlsplit

from .questions import choice_tone, ordered_choices

OWNER_ISSUE = re.compile(r'^paperclip-attention-owner_issue-[0-9a-f-]{36}$')
APPROVAL = re.compile(r'^paperclip-attention-approval-[0-9a-f-]{36}$')
DECISION = re.compile(r'^paperclip-attention-decision-[0-9a-f-]{36}$')
DECISION_TONES = {'primary': 'positive', 'destructive': 'negative'}
INTERACTION = re.compile(r'^paperclip-attention-issue_thread_interaction-[0-9a-f-]{36}$')
ISSUE = re.compile(r'^paperclip-issue-[0-9a-f-]{36}$')
NOTIFY_PREFIX = 'notify-'

GMAIL_CHOICES = (
    ('gmail:done', 'Erledigt',
     'Erledigt: Ich habe das selbst erledigt. Bitte dazu nichts mehr unternehmen und die Karte als erledigt melden.'),
    ('gmail:draft', 'Antwort entwerfen (nur Entwurf)',
     'Bitte zu dieser Mail eine Antwort als Gmail-Entwurf anlegen, im Postfach, in dem die Mail liegt. '
     'Nur ein Entwurf: nichts senden, ich prüfe und sende selbst. Danach die Karte mit dem Entwurf aktualisieren.'),
    ('gmail:ignore', 'Ignorieren & archivieren',
     'Ignorieren: Zu dieser Mail ist keine Antwort und keine Aktion nötig. Ich archiviere die Karte in Cuntrol.'),
)
NOTIFY_DONE = ('notify:done', 'Erledigt', 'Erledigt.')
# What a notify card recommends: "Empfehlung: ja", "Empfehlung ja)", "Empfehlung: Knopf anbieten. (2) …".
RECOMMENDATION = re.compile(r'\bEmpfehlung\b\s*:?\s*(.+?)(?=\.\s|\.$|;|\n|\)|\s\(\d+\)|$)', re.I)
# Alerts from scripts: nothing reads an answer stored on these cards, so they only offer "Erledigt".
AUTOMATED_NOTIFY_SOURCES = {'outreach reply-alert', 'phantasia owner_bridge'}
ALERT_DONE_LABEL = 'Als erledigt ablegen'
CHOICE_LABEL_MAX = 60
OWNER_ISSUE_CHOICES = (
    ('issue:done', 'Erledigt – Ticket schließen', 'done', 'Erledigt. Ticket über Cuntrol geschlossen.'),
    ('issue:cancel', 'Nicht mehr nötig – Ticket abbrechen', 'cancelled', 'Nicht mehr nötig. Ticket über Cuntrol abgebrochen.'),
)
APPROVAL_CHOICES = (
    ('approval:approve', 'Freigeben', 'approve'),
    ('approval:reject', 'Ablehnen', 'reject'),
)


class AnswerError(ValueError):
    """The choice does not fit the card as the owner saw it."""


def is_gmail(card):
    try:
        return urlsplit(card.get('source_url') or '').hostname == 'mail.google.com'
    except ValueError:
        return False


def is_notify(card):
    return str(card.get('id', '')).startswith(NOTIFY_PREFIX) and not card.get('thread_id')


CASE_LINK = re.compile(r'/conversations/(\d{1,9})(?:[/?#]|$)')


def phantasia_case(card):
    """The Chatwoot case of a Phantasia alert card (owner_bridge), or None."""
    if not is_notify(card) or notify_source(card) != 'phantasia owner_bridge':
        return None
    match = CASE_LINK.search(str(card.get('source_url') or ''))
    return int(match.group(1)) if match else None


def notify_source(card):
    match = re.match(r'Quelle:\s*([^;]+)', str(card.get('evidence') or ''))
    return match.group(1).strip() if match else ''


RECOMMENDATION_EN = re.compile(r'\bRecommendation\b\s*:?\s*(.+?)(?=\.\s|\.$|;|\n|\)|\s\(\d+\)|$)', re.I)
# "anlassen (Empfehlung) oder aus": the marker names the option in front of it.
MARKED = re.compile(r'([^\s,:;()][^,:;()]*?)\s*\((?:Empfehlung|empfohlen|recommended)\)', re.I)


def recommendations(card):
    """The recommendations a notify question states, in order, without parentheses."""
    text = str(card.get('outcome') or card.get('title') or '')
    out = []
    for match in MARKED.finditer(text):
        out.append(match.group(1).strip().split(' ')[-1] if len(match.group(1)) > 40 else match.group(1).strip())
    text = MARKED.sub(lambda m: m.group(1), text)
    # Asides in parentheses go, except a recommendation written as one: "freigeben (Empfehlung ja)".
    text = re.sub(r'\(([^()]*)\)', lambda m: f'; {m.group(1)};' if re.search(r'\b(?:Empfehlung|Recommendation)\b', m.group(1), re.I) else '', text)
    for match in list(RECOMMENDATION.finditer(text)) + list(RECOMMENDATION_EN.finditer(text)):
        rec = re.sub(r'\s+', ' ', match.group(1)).strip(' ,:-–;')
        if rec.casefold() in ('yes', 'no'):
            rec = {'yes': 'ja', 'no': 'nein'}[rec.casefold()]
        if re.search(r'\w', rec) and rec.casefold() not in {r.casefold() for r in out}:
            out.append(rec)
    return out


LETTERED = re.compile(r'(?:(?:(?<=\s)|^|\()([A-D])\)|\(([a-d])\)|\b(?:Option|Variante?)\s+([A-D])\s*:)\s+')
# "(1) … (2) …" or "1) … 2) …": several decisions on one card, each with its own recommendation.
NUMBERED = re.compile(r'(?:(?<=\s)|^|\()([1-9])\)\s')
ALT_LIMIT = 70


def _plain(text):
    """An option without asides in parentheses, quotes or a trailing question mark."""
    text = re.sub(r'\s*\([^()]*\)', '', text)
    return re.sub(r'\s+', ' ', text).strip(' ,;:.?!–-„“"\'')


def alternatives(card):
    """The options a notify question asks to choose between, as [(label, answer)], or [].

    Read from "(A) … (B) …" when the question picks between letters, from
    "X oder Y?" and from "Welches … (X, Y oder Z)?". The recommended option comes first."""
    text = ' '.join(str(card.get('outcome') or card.get('title') or '').split())
    recs = recommendations(card)
    found = []
    if len({m.group(1) for m in NUMBERED.finditer(text)}) >= 2:
        return []
    letters = [((m.group(1) or m.group(2) or m.group(3)).upper(), m.start(), m.end()) for m in LETTERED.finditer(text)]
    names = [l for l, _, _ in letters]
    if len(letters) >= 2 and names == sorted(set(names)) and names[0] == 'A':
        picks = any(re.search(rf'(?<![\w-]){l}(?![\w-])', r) for r in recs for l in names) \
            or re.search(r'\b[A-D]\s*(?:oder|or|/)\s*[A-D]\b|\b(?:Welche|Welcher|Which|Optionen|Options)\b', text) \
            or '?' in text[:letters[0][1]]
        if picks:
            for i, (letter, _, end) in enumerate(letters):
                stop = letters[i + 1][1] if i + 1 < len(letters) else len(text)
                body = re.split(r'\s(?:Empfehlung|Recommendation)\b|(?<=[.?!])\s', text[end:stop])[0]
                body = _plain(body.rstrip(' ;,('))
                if body:
                    found.append((letter, body))
            if len(found) >= 2:
                out = [(f'{l}: {b}', f'{l}: {b}') for l, b in found]
                return _recommended_first(out, recs, letters=True)
    from .card_text import split_sentences
    questions = [q for q in split_sentences(text) if q.endswith('?')]
    for q in questions:
        listed = re.search(r'\(([^()]+?(?:,\s*[^()]+?)*\s(?:oder|or)\s[^()]+?)\)\s*\?$', q.strip())
        if listed and re.match(r'\s*(?:Welche|Welcher|Welches|Which|What)\b', q):
            parts = [p.strip() for p in re.split(r',\s*|\s(?:oder|or)\s', listed.group(1)) if p.strip()]
            if 2 <= len(parts) <= 5 and all(len(p) <= ALT_LIMIT for p in parts):
                return _recommended_first([(p, p) for p in parts], recs)
        plain = _plain(q)
        halves = re.split(r',?\s(?:oder|or)\s', plain)
        if len(halves) != 2:
            continue
        first = re.split(r'[:;]\s+', halves[0])[-1].strip()
        second = halves[1].strip()
        first, second = _parallel(first, second)
        if first and second and len(first) <= ALT_LIMIT and len(second) <= ALT_LIMIT and len(first.split()) <= 12:
            options = [(first[0].upper() + first[1:], first), (second[0].upper() + second[1:], second)]
            # A recommendation that names neither side answers another question on the card.
            if recs and not any(_names(label, rec) for rec in recs for label, _ in options):
                return []
            return _recommended_first(options, recs)
    return []


def _names(label, rec):
    """Whether a recommendation names this option: the option itself or a long word of it."""
    label, rec = label.casefold(), rec.casefold()
    if label in rec or rec in label:
        return True
    return bool({w for w in re.findall(r'\w{5,}', label)} & {w for w in re.findall(r'\w{5,}', rec)})


# "Hast du dich", "Soll ich", "Willst du es": the question's lead, shared by both options.
QUESTION_LEAD = re.compile(r'^(?:\w+\s+(?:du|ich|wir|ihr|sie|er|es|man|Sie)(?:\s+(?:dich|mich|sich|uns|euch|es|ihn|sie|das))?)\s+(?=\S)')
PRONOUN_LEAD = re.compile(r'^\w+\s+(?:du|ich|wir|ihr|sie|er|es|man|Sie)\b')


def _parallel(first, second):
    """Both sides of "Hast du dich im Windows-Chrome oder am Handy angemeldet?" as options:
    the lead ("Hast du dich") goes, the verb at the end ("angemeldet") belongs to both."""
    lead = QUESTION_LEAD.match(first)
    if not lead or PRONOUN_LEAD.match(second):
        return first, second  # no shared lead, or the second side is a question of its own
    core = first[lead.end():].strip()
    words = second.split()
    tail = words[-1] if len(words) >= 2 and words[-1][:1].islower() and words[-1] not in core.split() else ''
    if not core:
        return first, second
    return (f'{core} {tail}' if tail else core), second


def _recommended_first(options, recs, letters=False):
    """Options with the one the recommendation names first, marked "(empfohlen)"."""
    def letter_at(label, rec):
        match = re.search(rf'(?<![\w-]){re.escape(label[0])}(?![\w-])', rec)
        return match.start() if match else None
    for rec in recs:
        if letters:
            spots = [(letter_at(label, rec), i) for i, (label, _) in enumerate(options)]
            spots = [spot for spot in spots if spot[0] is not None]
            hits = [min(spots)[1]] if spots else []
        else:
            hits = [i for i, (label, _) in enumerate(options) if _names(label, rec)]
        if len(hits) == 1:
            i = hits[0]
            label, answer = options[i]
            if not _names(answer, rec) or len(rec) > len(answer) + 3:
                answer = f'{answer} (wie empfohlen: {rec})'
            return [(label + ' (empfohlen)', answer)] + options[:i] + options[i + 1:]
    return options


def _short(text, limit=CHOICE_LABEL_MAX):
    if len(text) <= limit:
        return text
    cut = text[:limit - 1].rsplit(' ', 1)[0].rstrip(' ,;:-–')
    return (cut or text[:limit - 1]) + '…'


def _notify_choices(card):
    """(id, label, stored answer): "Wie empfohlen" only names what the card recommends.
    A recommended yes gets "Nein" beside it, a recommended no gets "Ja"."""
    alts = alternatives(card)
    if alts:
        mark = ' (empfohlen)'

        def shown(label):
            if label.endswith(mark):
                return _short(label[:-len(mark)], CHOICE_LABEL_MAX - len(mark)) + mark
            return _short(label)
        return [(f'notify:alt:{i}', shown(label), f'{answer}.' if not answer.endswith(('.', '?', '!')) else answer)
                for i, (label, answer) in enumerate(alts)][:5] + [NOTIFY_DONE]
    recs = recommendations(card)
    out = []
    if len(recs) == 1:
        rec = recs[0]
        key = rec.casefold().rstrip('.!')
        if key == 'ja':
            out.append(('notify:yes', 'Ja (empfohlen)', 'Ja, wie empfohlen.'))
        elif key == 'nein':
            out.append(('notify:yes', 'Nein (empfohlen)', 'Nein, wie empfohlen.'))
        elif re.match(r'nein\b', key):
            out.append(('notify:yes', _short('Wie empfohlen: ' + rec), f'Wie empfohlen: {rec}.'))
        else:
            out.append(('notify:yes', _short('Wie empfohlen: ' + rec), f'Ja, wie empfohlen: {rec}.'))
        if re.match(r'ja\b', key):
            out.append(('notify:no', 'Nein', 'Nein.'))
        elif re.match(r'nein\b', key):
            # "Empfehlung: nein, vorerst nicht" offered only the no (28.11., veitos question).
            out.append(('notify:other', 'Ja', 'Ja, entgegen der Empfehlung.'))
    elif recs:
        out.append(('notify:yes', 'Beides wie empfohlen' if len(recs) == 2 else f'Alle {len(recs)} wie empfohlen',
                    'Ja, alles wie empfohlen:\n' + '\n'.join(f'- {rec}' for rec in recs)))
    out.append(NOTIFY_DONE)
    return out


def route(card, codex_available, demo=False):
    """Where an answer to this card goes, or None when nothing on this host can take it."""
    card_id = str(card.get('id', ''))
    if card_id.startswith('paperclip-'):
        if demo:
            return None
        if OWNER_ISSUE.match(card_id):
            return 'paperclip_issue'
        if APPROVAL.match(card_id):
            return 'paperclip_approval'
        if DECISION.match(card_id) and decision_options(card):
            return 'paperclip_decision'
        if INTERACTION.match(card_id) or ISSUE.match(card_id):
            return 'paperclip'
        return None
    if card.get('thread_id'):
        return 'codex' if codex_available else None
    if is_notify(card):
        return 'notify'
    return 'codex' if demo else None


def decision_options(card):
    """The options of a projected Paperclip decision: [(index, option)]."""
    projected = card.get('paperclip_decision')
    options = projected.get('options') if isinstance(projected, dict) else None
    if not isinstance(options, list):
        return []
    return [(i, o) for i, o in enumerate(options)
            if isinstance(o, dict) and isinstance(o.get('id'), str) and isinstance(o.get('label'), str) and o['label'].strip()]


def decision_input(card):
    projected = card.get('paperclip_decision')
    value = projected.get('input') if isinstance(projected, dict) else None
    return value if isinstance(value, dict) and isinstance(value.get('id'), str) else None


def _choice(cid, label, confirm=False, tone=None):
    return {'id': cid, 'label': label, 'tone': tone or choice_tone(label), 'confirm': confirm}


def _own_choices(card):
    labels = [c for c in card.get('choices') or [] if isinstance(c, str) and c.strip()]
    index = {label: i for i, label in reversed(list(enumerate(labels)))}
    return [_choice(f'own:{index[label]}', label) for label in ordered_choices(labels)]


def _single_question(questions):
    """The index of the one question a single tap can answer completely, or None."""
    if not isinstance(questions, list) or not questions:
        return None
    required = [i for i, q in enumerate(questions) if isinstance(q, dict) and q.get('required')]
    target = required[0] if len(required) == 1 else (0 if len(questions) == 1 else None)
    if target is None or questions[target].get('selection_mode') != 'single':
        return None
    return target


def _paperclip_choices(card):
    confirmation = card.get('paperclip_confirmation')
    if isinstance(confirmation, dict):
        out = [_choice('pc:accept', confirmation.get('accept') or 'Annehmen', confirm=True, tone='positive')]
        if not confirmation.get('reject_requires_reason'):
            out.append(_choice('pc:reject', confirmation.get('reject') or 'Ablehnen', confirm=True, tone='negative'))
        return out
    questions = card.get('paperclip_questions')
    target = _single_question(questions)
    if target is None:
        return []
    return [_choice(f'pc:q{target}:{i}', option.get('label', ''))
            for i, option in enumerate(questions[target].get('options') or [])
            if isinstance(option, dict) and option.get('label') and not option.get('free_text')]


def _chat_choices(options):
    """The buttons of the chat question a notify card stands for: (id, label, stored answer)."""
    return [(f'chat:{i}', _short(text), text) for i, text in enumerate(options or [])
            if isinstance(text, str) and text.strip()][:6]


def offer(card, codex_available, demo=False, chat_options=None):
    """The answer offer published as `answer_offer`, or None.

    `chat_options`: for a notify card, the buttons of the chat question the inbox feeder
    hid behind it (the chat asked both ways). They replace the choices read from the
    recommendation, because they name every alternative."""
    if card.get('status') == 'Done' or card.get('source_error') or card.get('owner_state') in ('archived', 'removed'):
        return None
    where = route(card, codex_available, demo)
    if not where:
        return None
    needs = card.get('needs_owner') is True
    choices = []
    if where == 'codex':
        choices = _own_choices(card) if needs else []
        if needs and is_gmail(card):
            known = {c['label'].casefold() for c in choices}
            choices += [_choice(cid, label, tone={'gmail:done': 'positive', 'gmail:draft': 'neutral'}.get(cid))
                        for cid, label, _ in GMAIL_CHOICES if label.casefold() not in known]
        target, placeholder = 'die zuständige Codex-Aufgabe', 'Anweisung an die zuständige Aufgabe …'
        note = ('Geht als Anweisung an die Mail-Assistenz. Es wird keine Mail gesendet, '
                'auch „Antwort entwerfen“ legt nur einen Entwurf an.' if is_gmail(card)
                else 'Geht als Anweisung an die zuständige Codex-Aufgabe.')
        delivered = 'Von Codex angenommen'
    elif where == 'paperclip':
        choices = _paperclip_choices(card) if needs else []
        target, placeholder = 'Paperclip', 'Kommentar an die Paperclip-Aufgabe …'
        note = ('Eine Auswahl beantwortet die Rückfrage direkt in Paperclip. '
                'Freitext geht als Kommentar an die Aufgabe.') if choices or card.get('paperclip_questions') or card.get('paperclip_confirmation') \
            else 'Geht als Kommentar an die Paperclip-Aufgabe.'
        delivered = 'An Paperclip zugestellt'
    elif where == 'paperclip_issue':
        choices = [_choice(cid, label, confirm=True, tone='positive' if status == 'done' else 'negative')
                   for cid, label, status, _ in OWNER_ISSUE_CHOICES] if needs else []
        target, placeholder = 'Paperclip', 'Kommentar an das Ticket …'
        note = ('Freitext geht als Kommentar an das Ticket; es bleibt bei dir. '
                '„Erledigt“ und „Abbrechen“ schließen das Ticket in Paperclip.')
        delivered = 'An Paperclip zugestellt'
    elif where == 'paperclip_approval':
        choices = [_choice(cid, label, confirm=True, tone='positive' if decision == 'approve' else 'negative')
                   for cid, label, decision in APPROVAL_CHOICES] if needs else []
        target, placeholder = 'Paperclip', 'Kommentar zur Freigabe …'
        note = ('„Freigeben“ und „Ablehnen“ entscheiden die Freigabe in Paperclip, ein Text dazu wird die Begründung. '
                'Nur Text geht als Kommentar an die Freigabe.')
        delivered = 'In Paperclip entschieden'
    elif where == 'paperclip_decision':
        choices = [_choice(f'decision:{i}', _short(o['label']), confirm=True, tone=DECISION_TONES.get(o.get('style')))
                   for i, o in decision_options(card)] if needs else []
        field = decision_input(card)
        target = 'Paperclip'
        placeholder = (field.get('label') or 'Angabe zur Entscheidung …') if field else ''
        note = ('Eine Option entscheidet in Paperclip und setzt die Aufgabe fort. '
                + (f'Ein Text dazu geht als „{field.get("label") or "Angabe"}“ mit.' if field else 'Diese Entscheidung nimmt keinen Text an.'))
        delivered = 'In Paperclip entschieden'
        return {'route': where, 'target': target, 'choices': choices, 'free_text': bool(field),
                'placeholder': placeholder, 'note': note, 'delivered_label': delivered}
    else:  # notify
        source = notify_source(card)
        own = _chat_choices(chat_options) if source not in AUTOMATED_NOTIFY_SOURCES else []
        if needs and own:
            choices = [_choice(cid, label, tone='positive' if i == 0 else None) for i, (cid, label, _) in enumerate(own)]
            choices.append(_choice(NOTIFY_DONE[0], NOTIFY_DONE[1], tone='neutral'))
            for choice, (_, _, text) in zip(choices, own):
                choice['answer'] = text
        else:
            choices = [_choice(cid, label, tone='positive' if label.endswith('(empfohlen)') and cid.startswith('notify:alt:')
                               else {'notify:done': 'positive', 'notify:no': 'negative'}.get(cid))
                       for cid, label, _ in _notify_choices(card)] if needs else []
        case = phantasia_case(card)
        if case:
            # A Phantasia alert about one case: text is an instruction for whoever works NEBULITE's cases
            # (since 07.12. the NEBULITE session in Claude, phantasia_routing target "cuntrol").
            choices = [dict(c, label=ALERT_DONE_LABEL) if c['id'] == 'notify:done' else c for c in choices]
            return {'route': 'phantasia_case', 'target': 'die NEBULITE-Session', 'choices': choices, 'free_text': True,
                    'placeholder': f'Anweisung zu C{case} …',
                    'note': (f'Text geht als Anweisung zum Fall C{case} an die NEBULITE-Session. '
                             f'„{ALERT_DONE_LABEL}“ allein schließt nur die Karte.'),
                    'delivered_label': 'An die NEBULITE-Session übergeben'}
        if source in AUTOMATED_NOTIFY_SOURCES:
            # The only choice: read as a plain "Erledigt" with a check mark it looked like the card's status (29.11.).
            choices = [dict(c, label=ALERT_DONE_LABEL) if c['id'] == 'notify:done' else c for c in choices]
            return {'route': where, 'target': 'diese Karte', 'choices': choices, 'free_text': False, 'placeholder': '',
                    'note': (f'Automatische Meldung ({source}): Eine Antwort hier liest niemand. '
                             + ('Selbst antworten geht über den Link der Karte. ' if card.get('source_url') else '')
                             + f'„{ALERT_DONE_LABEL}“ schließt die Karte.'),
                    'delivered_label': 'Erledigt'}
        target, placeholder = 'die fragende Session', 'Deine Antwort an die fragende Session …'
        note = 'Die Session, die gefragt hat, holt die Antwort hier ab.'
        delivered = 'Gespeichert für die fragende Session'
    return {'route': where, 'target': target, 'choices': choices, 'free_text': True,
            'placeholder': placeholder, 'note': note, 'delivered_label': delivered}


def resolve(card, current_offer, choice_id, text):
    """Map a choice id (or free text) to what is delivered.

    Returns dict(kind, text, response, archive, status, decision):
    * kind 'reply': the existing transport (Codex instruction or Paperclip comment/response).
    * kind 'notify': store the answer on the card.
    * kind 'paperclip_issue': comment, and with `status` close the ticket.
    * kind 'paperclip_approval': with `decision` approve/reject, else comment.
    * kind 'paperclip_decision': `decision` is the option id, `input` the typed text.
    """
    if not current_offer:
        raise AnswerError('Für diese Karte ist hier keine Antwort möglich.')
    where = current_offer['route']
    text = text.strip() if isinstance(text, str) else ''
    result = {'kind': 'reply' if where in ('codex', 'paperclip') else where, 'text': text, 'response': None,
              'archive': False, 'status': None, 'decision': None, 'choice': None, 'input': ''}
    if choice_id is None:
        if where == 'paperclip_decision':
            raise AnswerError('Bitte eine Option wählen. Ein Text geht nur zusammen mit einer Option an Paperclip.')
        if not text:
            raise AnswerError('Bitte eine Antwort eingeben.')
        if current_offer.get('free_text') is False:
            raise AnswerError('Auf dieser Karte geht nur die Auswahl, ein Text käme nirgends an.')
        return result
    if not isinstance(choice_id, str) or not any(c['id'] == choice_id for c in current_offer['choices']):
        raise AnswerError('Diese Auswahl gibt es auf der Karte nicht mehr. Bitte den neuen Stand lesen.')
    result['choice'] = choice_id
    label = next(c['label'] for c in current_offer['choices'] if c['id'] == choice_id)
    if choice_id.startswith('own:'):
        result['text'] = card['choices'][int(choice_id[4:])]
    elif choice_id.startswith('gmail:'):
        # Text typed with the choice (detail view) goes along, e.g. what the draft should say.
        result['text'] = (next(body for cid, _, body in GMAIL_CHOICES if cid == choice_id)
                          + (f'\n\nDazu von mir: {text}' if text and text != label else ''))
        result['archive'] = choice_id == 'gmail:ignore'
    elif choice_id.startswith('chat:'):
        chosen = next(c for c in current_offer['choices'] if c['id'] == choice_id)
        result['text'] = (chosen.get('answer') or label) + (f'\n{text}' if text and text != label else '')
    elif choice_id.startswith('notify:'):
        result['text'] = (next(body for cid, _, body in _notify_choices(card) if cid == choice_id)
                          + (f'\n{text}' if text and text != label and current_offer.get('free_text') is not False else ''))
        result['archive'] = choice_id == 'notify:done'
        if where == 'phantasia_case' and not (text and text != label):
            result['kind'] = 'notify'  # "Erledigt" alone: nothing for NEBULITE_Owner, the card closes
    elif choice_id.startswith('issue:'):
        _, _, status, body = next(c for c in OWNER_ISSUE_CHOICES if c[0] == choice_id)
        result.update(status=status, text=body + (f'\n\n{text}' if text and text != label else ''))
    elif choice_id.startswith('approval:'):
        decision = next(d for cid, _, d in APPROVAL_CHOICES if cid == choice_id)
        result.update(decision=decision, text=(text if text and text != label
                                                else ('Freigegeben' if decision == 'approve' else 'Abgelehnt') + ' über Cuntrol.'))
    elif choice_id.startswith('decision:'):
        index = int(choice_id[len('decision:'):])
        option = dict(decision_options(card))[index]
        typed = text if text and text != label else ''
        # The log text names the option; only what the owner typed becomes the decision's input.
        result.update(decision=option['id'], input=typed,
                      text=f"Entschieden über Cuntrol: {option['label']}" + (f'\n{typed}' if typed else ''))
    elif choice_id in ('pc:accept', 'pc:reject'):
        confirmation = card['paperclip_confirmation']
        decision = 'accept' if choice_id == 'pc:accept' else 'reject'
        result.update(text=f"{confirmation['prompt']}\nAntwort: {confirmation[decision]}",
                      response={'decision': decision, 'reason': ''})
    elif choice_id.startswith('pc:q'):
        q, option = (int(x) for x in choice_id[4:].split(':'))
        questions = card['paperclip_questions']
        answers = [{'selections': [], 'other': ''} for _ in questions]
        answers[q]['selections'] = [{'option': option, 'text': ''}]
        result.update(text=f"{questions[q]['prompt']}\nAntwort: {questions[q]['options'][option]['label']}",
                      response={'answers': answers})
    else:
        raise AnswerError('Diese Auswahl gibt es auf der Karte nicht mehr. Bitte den neuen Stand lesen.')
    return result
