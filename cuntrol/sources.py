"""Read explicit, curated checkpoint records. Never read transcripts or credentials."""
import json
import hashlib
import re

from .areas import AREAS
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from .attachments import normalize_attachments

FIELDS = ('id', 'title', 'project', 'kind', 'status', 'outcome', 'next', 'waiting_on',
          'needs_owner', 'thread_id', 'paperclip_issue_id', 'paperclip_owner_agent_id', 'verified_at', 'visibility', 'evidence', 'depends_on', 'parent_id', 'choices', 'actions', 'attachments',
          'urgency', 'due_at', 'due_on', 'source_url', 'details', 'mail_preview', 'mail_from', 'mail_to', 'mail_subject', 'mail_status',
          'paperclip_confirmation', 'paperclip_questions', 'paperclip_execution', 'paperclip_decision', 'area')
STATUSES = {'To-Do', 'In Progress', 'Waiting', 'BLOCKER', 'Done', 'Failed'}
URGENCIES = {'normal', 'urgent', 'critical', 'low'}
MAIL_STATUSES = {'draft', 'approved', 'sending', 'sent', 'failed', 'unknown'}
DUE_PATTERN = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})$')


class RecordFieldError(ValueError):
    """A user-facing field error containing no source paths or record contents."""


DECISION_STYLES = ('primary', 'default', 'destructive')


def normalize_paperclip_decision(card):
    """The options (and at most one text input) of a native Paperclip decision."""
    value = card.get('paperclip_decision')
    if (card.get('visibility') != 'private' or not str(card.get('id', '')).startswith('paperclip-attention-decision-')
            or not isinstance(value, dict) or not isinstance(value.get('options'), list) or not 0 < len(value['options']) <= 8):
        raise RecordFieldError('Die Paperclip-Entscheidung ist ungültig.')
    options, seen = [], set()
    for option in value['options']:
        if not isinstance(option, dict) or not isinstance(option.get('id'), str) or not 0 < len(option['id']) <= 120 or option['id'] in seen:
            raise RecordFieldError('Eine Option der Paperclip-Entscheidung ist ungültig.')
        seen.add(option['id'])
        options.append({'id': option['id'], 'label': normalize_plain_text(option.get('label'), 'label', 240),
                        'style': option.get('style') if option.get('style') in DECISION_STYLES else 'default'})
    field = value.get('input')
    clean = None
    if field is not None:
        if not isinstance(field, dict) or not isinstance(field.get('id'), str) or not 0 < len(field['id']) <= 120:
            raise RecordFieldError('Das Eingabefeld der Paperclip-Entscheidung ist ungültig.')
        limit = field.get('max_length')
        clean = {'id': field['id'], 'label': normalize_plain_text(field.get('label'), 'label', 240),
                 'required': field.get('required') is True,
                 'max_length': limit if isinstance(limit, int) and not isinstance(limit, bool) and 0 < limit <= 20000 else 20000}
    return {'options': options, 'input': clean}


def normalize_source_url(value):
    if not isinstance(value, str) or not 0 < len(value) <= 2000 or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise RecordFieldError('Der Quelllink source_url muss eine gültige HTTPS-Adresse sein.')
    url = urlsplit(value)
    if url.scheme != 'https' or not url.hostname or url.username or url.password:
        raise RecordFieldError('Der Quelllink source_url muss eine gültige HTTPS-Adresse sein.')
    return value


def normalize_plain_text(value, field, limit, multiline=False):
    if not isinstance(value, str):
        raise RecordFieldError(f'Das Feld {field} muss Klartext enthalten.')
    value = value.strip()
    allowed = '\n\t' if multiline else ''
    if not 0 < len(value) <= limit or any(ord(char) < 32 and char not in allowed for char in value):
        raise RecordFieldError(f'Das Feld {field} muss zwischen 1 und {limit:,} Zeichen lang sein.'.replace(',', '.'))
    return value


def normalize_due_on(value):
    try:
        if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
            raise ValueError()
        day = date.fromisoformat(value)
        if not 1970 <= day.year < 2100:
            raise ValueError()
    except ValueError as exc:
        raise RecordFieldError('Die Frist due_on muss ein gültiges Datum zwischen 1970 und 2100 sein.') from exc
    return value


def normalize_due_at(value):
    if not isinstance(value, str) or len(value) > 40 or not DUE_PATTERN.fullmatch(value):
        raise RecordFieldError('Die Frist due_at benötigt Datum, Uhrzeit und Zeitzone, z. B. 2026-09-08T18:00:00+03:00.')
    try:
        instant = datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)
        if not datetime(1970, 1, 1, tzinfo=timezone.utc) <= instant < datetime(2101, 1, 1, tzinfo=timezone.utc):
            raise ValueError('Outside supported timestamp range')
    except (ValueError, OverflowError) as exc:
        raise RecordFieldError('Die Frist due_at muss ein gültiger Zeitpunkt zwischen 1970 und 2100 sein.') from exc
    return instant.isoformat().replace('+00:00', 'Z')


def read_records(config, attachments=None):
    records = []
    for source in config['sources']:
        if not Path(source['path']).is_dir():
            raise OSError('Checkpoint source directory unavailable')
        visibility = source.get('visibility', 'team')
        if visibility not in ('team', 'private'):
            raise ValueError('Eine Quelle muss team oder private als Sichtbarkeit verwenden.')
        for path in sorted(Path(source['path']).glob('*.json')):
            if path.is_symlink():
                continue
            raw = json.loads(path.read_text())
            if not isinstance(raw, dict) or not raw.get('id') or not raw.get('title'):
                raise ValueError('Eine Quelldatei ist kein gültiger Projektstand.')
            # Visibility is enforced at the source boundary, not just by a UI filter.
            if raw.get('visibility') != visibility:
                raise ValueError('Die Sichtbarkeit einer Quelldatei stimmt nicht mit der Quelle überein.')
            if visibility == 'team' and raw.get('team_safe') is not True:
                continue
            if source.get('kinds') and raw.get('kind') not in source['kinds']:
                continue
            card = {k: raw[k] for k in FIELDS if k in raw}
            if 'area' in card and card['area'] not in AREAS:
                raise RecordFieldError('Der Bereich area muss veit, auravia oder projekte sein.')
            if 'urgency' in card and (not isinstance(card['urgency'], str) or card['urgency'] not in URGENCIES):
                raise RecordFieldError('Die Dringlichkeit urgency muss normal, urgent, critical oder low sein.')
            # Omitted urgency stays absent in storage, preserving existing revisions/read state.
            # Read bounded legacy dates without inventing a time or overriding canonical fields.
            if card.get('due_at') is None and card.get('due_on') is None and raw.get('due') is not None:
                legacy = raw['due']
                try:
                    if isinstance(legacy, str) and len(legacy) == 10:
                        card['due_on'] = normalize_due_on(legacy)
                    else:
                        card['due_at'] = normalize_due_at(legacy)
                except RecordFieldError:
                    pass  # Previously ignored legacy text is not an authoritative deadline.
            if card.get('due_on') is not None:
                card['due_on'] = normalize_due_on(card['due_on'])
            else:
                card.pop('due_on', None)
            if card.get('due_at') is not None:
                card['due_at'] = normalize_due_at(card['due_at'])
            else:
                card.pop('due_at', None)
            if card.get('source_url') is not None:
                card['source_url'] = normalize_source_url(card['source_url'])
            else:
                card.pop('source_url', None)
            if isinstance(card.get('details'), str):
                card['details'] = normalize_plain_text(card['details'], 'details', 12000, True)
            else:
                # Existing object-shaped technical evidence remains private and
                # intentionally does not become arbitrary UI JSON.
                card.pop('details', None)
            if 'paperclip_execution' in card:
                if card.get('visibility') != 'private' or not card.get('id', '').startswith('paperclip-issue-') or card['paperclip_execution'] not in ('running', 'queued', 'idle', 'unknown'):
                    raise RecordFieldError('Der Paperclip-Ausführungsstatus ist ungültig.')
            if 'paperclip_confirmation' in card or 'paperclip_questions' in card:
                if visibility != 'private' or not card['id'].startswith('paperclip-attention-issue_thread_interaction-'):
                    raise RecordFieldError('Paperclip-Antwortfelder sind nur auf privaten Entscheidungskarten erlaubt.')
                confirmation = card.get('paperclip_confirmation')
                questions = card.get('paperclip_questions')
                if confirmation is not None:
                    if not isinstance(confirmation, dict) or questions is not None:
                        raise RecordFieldError('Die Paperclip-Bestätigung ist ungültig.')
                    card['paperclip_confirmation'] = {key: normalize_plain_text(confirmation.get(key), key, 4000 if key == 'prompt' else 500, True)
                        for key in ('prompt', 'accept', 'reject')}
                    card['paperclip_confirmation']['reject_requires_reason'] = confirmation.get('reject_requires_reason') is True
                if questions is not None:
                    if not isinstance(questions, list) or not 0 < len(questions) <= 8:
                        raise RecordFieldError('Die Paperclip-Fragen sind ungültig.')
                    clean = []
                    for question in questions:
                        if not isinstance(question, dict) or not isinstance(question.get('options'), list) or len(question['options']) > 8:
                            raise RecordFieldError('Eine Paperclip-Frage ist ungültig.')
                        options = []
                        for option in question['options']:
                            if not isinstance(option, dict):
                                raise RecordFieldError('Eine Paperclip-Option ist ungültig.')
                            options.append({'label': normalize_plain_text(option.get('label'), 'label', 300),
                                            'free_text': option.get('free_text') is True})
                        clean.append({'prompt': normalize_plain_text(question.get('prompt'), 'prompt', 2000, True),
                                      'required': question.get('required') is True,
                                      'help_text': normalize_plain_text(question['help_text'], 'help_text', 1200, True) if question.get('help_text') else '',
                                      'allow_other': question.get('allow_other') is True,
                                      'selection_mode': question.get('selection_mode') if question.get('selection_mode') in ('single', 'multiple') else 'single',
                                      'options': options})
                    card['paperclip_questions'] = clean
            if 'paperclip_decision' in card:
                card['paperclip_decision'] = normalize_paperclip_decision(card)
            if card.get('mail_preview') is not None:
                if card.get('kind') != 'Mail':
                    raise RecordFieldError('Die Mailvorschau mail_preview ist nur für Karten vom Typ Mail erlaubt.')
                card['mail_preview'] = normalize_plain_text(card['mail_preview'], 'mail_preview', 12000, True)
            else:
                card.pop('mail_preview', None)
            mail_fields = ('mail_from', 'mail_to', 'mail_subject', 'mail_status')
            if any(field in card for field in mail_fields):
                if card.get('kind') != 'Mail' or not all(field in card for field in mail_fields) or 'mail_preview' not in card:
                    raise RecordFieldError('Ein strukturierter Mailentwurf benötigt mail_from, mail_to, mail_subject, mail_status und mail_preview bei kind Mail.')
                card['mail_from'] = normalize_plain_text(card['mail_from'], 'mail_from', 500)
                card['mail_to'] = normalize_plain_text(card['mail_to'], 'mail_to', 1000)
                card['mail_subject'] = normalize_plain_text(card['mail_subject'], 'mail_subject', 500)
                if not isinstance(card['mail_status'], str) or card['mail_status'] not in MAIL_STATUSES:
                    raise RecordFieldError('Der Versandstatus mail_status muss draft, approved, sending, sent, failed oder unknown sein.')
            hint = config.get('dependency_hints', {}).get(card['id'], {})
            waiting_hash = hashlib.sha256(str(raw.get('waiting_on', '')).encode()).hexdigest()
            if hint.get('waiting_sha256') == waiting_hash:
                existing = card.get('depends_on', [])
                card['depends_on'] = (existing if isinstance(existing, list) else []) + hint.get('ids', [])
            if 'depends_on' in card:
                deps = card['depends_on']
                card['depends_on'] = list(dict.fromkeys(d for d in deps if isinstance(d, str) and d and d != card['id']))[:50] if isinstance(deps, list) else []
            parent = card.get('parent_id') or config.get('parent_hints', {}).get(card['id'])
            if isinstance(parent, str) and 0 < len(parent) <= 200 and parent != card['id']:
                card['parent_id'] = parent
            else:
                card.pop('parent_id', None)
            if card.get('status') not in STATUSES:
                card['status'] = 'To-Do'
            presentation = config.get('presentation', {}).get(card['id'], {})
            source_hash = hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if presentation.get('source_hash') == source_hash:
                card['original'] = {k: card.get(k, '') for k in ('title', 'outcome', 'next', 'waiting_on')}
                for key in ('title', 'outcome', 'next', 'waiting_on', 'choices'):
                    if key in presentation:
                        card[key] = presentation[key]
            card['project'] = config.get('project_names', {}).get(card.get('project'), card.get('project'))
            card['source'] = source.get('name', 'Checkpoints')
            card['host_id'] = config.get('host_id', 'local')
            if card['id'].startswith('paperclip-') or card.get('paperclip_issue_id'):
                # Paperclip-owned follow-up work must never route replies to
                # the retired Codex intake, even when a historical thread is
                # still present in the source record.
                card.pop('thread_id', None)
            else:
                try:
                    uuid.UUID(card.get('thread_id', ''))
                except (ValueError, TypeError, AttributeError):
                    if config.get('intake_thread'):
                        card['thread_id'] = config['intake_thread']
            if source.get('replies') is False:
                # Sources without a reply route (for example the inbox feeder)
                # must never inherit the Codex intake thread or send choices.
                card.pop('thread_id', None)
                card['choices'] = []
            if not isinstance(card.get('choices', []), list):
                card['choices'] = []
            card['choices'] = [c for c in card.get('choices', []) if isinstance(c, str) and 0 < len(c) <= 160][:8]
            # Choices are executable owner decisions, not historical prose.  A
            # completed card or a card that no longer needs the owner must not
            # expose stale source choices while its outcome catches up.
            if card.get('status') == 'Done' or card.get('needs_owner') is not True:
                card['choices'] = []
            if 'actions' in card:
                card['actions'] = [a for a in card['actions'] if isinstance(a,str)][:8] if isinstance(card['actions'],list) else []
            if 'attachments' in card:
                card['attachments'] = normalize_attachments(card['attachments'], source['path'], card['id'], visibility, attachments)
            records.append(card)
    if len({r['id'] for r in records}) != len(records):
        raise ValueError('Zwei Quellen verwenden dieselbe Karten-ID.')
    return records
