"""Read explicit, curated checkpoint records. Never read transcripts or credentials."""
import json
import hashlib
import uuid
from pathlib import Path

FIELDS = ('id', 'title', 'project', 'kind', 'status', 'outcome', 'next', 'waiting_on',
          'needs_owner', 'thread_id', 'verified_at', 'visibility', 'evidence', 'depends_on', 'choices', 'actions')
STATUSES = {'To-Do', 'In Progress', 'Waiting', 'BLOCKER', 'Done'}


def read_records(config):
    records = []
    for source in config['sources']:
        if not Path(source['path']).is_dir():
            raise OSError('Checkpoint source directory unavailable')
        visibility = source.get('visibility', 'team')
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
            hint = config.get('dependency_hints', {}).get(card['id'], {})
            waiting_hash = hashlib.sha256(str(raw.get('waiting_on', '')).encode()).hexdigest()
            if hint.get('waiting_sha256') == waiting_hash:
                existing = card.get('depends_on', [])
                card['depends_on'] = (existing if isinstance(existing, list) else []) + hint.get('ids', [])
            if 'depends_on' in card:
                deps = card['depends_on']
                card['depends_on'] = list(dict.fromkeys(d for d in deps if isinstance(d, str) and d and d != card['id']))[:50] if isinstance(deps, list) else []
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
            try:
                uuid.UUID(card.get('thread_id', ''))
            except (ValueError, TypeError, AttributeError):
                if config.get('intake_thread'):
                    card['thread_id'] = config['intake_thread']
            if not isinstance(card.get('choices', []), list):
                card['choices'] = []
            card['choices'] = [c for c in card.get('choices', []) if isinstance(c, str) and 0 < len(c) <= 160][:8]
            if 'actions' in card:
                card['actions'] = [a for a in card['actions'] if isinstance(a,str)][:8] if isinstance(card['actions'],list) else []
            records.append(card)
    if len({r['id'] for r in records}) != len(records):
        raise ValueError('Zwei Quellen verwenden dieselbe Karten-ID.')
    return records
