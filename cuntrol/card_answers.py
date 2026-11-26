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
NOTIFY_CHOICES = (
    ('notify:yes', 'Ja, wie empfohlen', 'Ja, wie empfohlen.'),
    ('notify:no', 'Nein', 'Nein.'),
    ('notify:done', 'Erledigt', 'Erledigt.'),
)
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
        if INTERACTION.match(card_id) or ISSUE.match(card_id):
            return 'paperclip'
        return None
    if card.get('thread_id'):
        return 'codex' if codex_available else None
    if is_notify(card):
        return 'notify'
    return 'codex' if demo else None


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


def offer(card, codex_available, demo=False):
    """The answer offer published as `answer_offer`, or None."""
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
    else:  # notify
        choices = [_choice(cid, label, tone='positive' if cid == 'notify:done' else None)
                   for cid, label, _ in NOTIFY_CHOICES] if needs else []
        key = str(card['id'])[len(NOTIFY_PREFIX):]
        target, placeholder = 'die fragende Session', 'Deine Antwort an die fragende Session …'
        note = (f'Wird auf der Karte gespeichert. Die fragende Session liest sie mit „cuntrol notify --answer {key}“. '
                'Es startet kein Agent von selbst.')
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
    """
    if not current_offer:
        raise AnswerError('Für diese Karte ist hier keine Antwort möglich.')
    where = current_offer['route']
    text = text.strip() if isinstance(text, str) else ''
    result = {'kind': 'reply' if where in ('codex', 'paperclip') else where, 'text': text, 'response': None,
              'archive': False, 'status': None, 'decision': None, 'choice': None}
    if choice_id is None:
        if not text:
            raise AnswerError('Bitte eine Antwort eingeben.')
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
    elif choice_id.startswith('notify:'):
        result['text'] = (next(body for cid, _, body in NOTIFY_CHOICES if cid == choice_id)
                          + (f'\n{text}' if text and text != label else ''))
        result['archive'] = choice_id == 'notify:done'
    elif choice_id.startswith('issue:'):
        _, _, status, body = next(c for c in OWNER_ISSUE_CHOICES if c[0] == choice_id)
        result.update(status=status, text=body + (f'\n\n{text}' if text and text != label else ''))
    elif choice_id.startswith('approval:'):
        decision = next(d for cid, _, d in APPROVAL_CHOICES if cid == choice_id)
        result.update(decision=decision, text=(text if text and text != label
                                                else ('Freigegeben' if decision == 'approve' else 'Abgelehnt') + ' über Cuntrol.'))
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
