"""Keep a failed checkpoint source from freezing unrelated sources."""
import time

from .sources import RecordFieldError


def source_identity(source):
    return source.get('name', 'Checkpoints'), source.get('visibility', 'team')


def card_source(card):
    return card.get('source', 'Checkpoints'), card.get('visibility', 'team')


class SourceSnapshots:
    def __init__(self, stored):
        # Persisted card bodies already carry their source name and visibility.
        # Never restore a private card into a team source, including at startup.
        self.stored = [{k: v for k, v in c.items() if k != 'archived'} for c in stored]
        self.entries = {}
        self.initialized = False

    def refresh(self, config, read, signature):
        sources = config.get('sources', [])
        identities = [source_identity(s) for s in sources]
        if len(set(identities)) != len(identities):
            raise ValueError('Datenquellen benötigen eindeutige Namen je Sichtbarkeit.')
        entries = {}
        changed = not self.initialized or set(identities) != set(self.entries)
        for source, key in zip(sources, identities):
            previous = self.entries.get(key)
            entry = previous or dict(cards=[c for c in self.stored if card_source(c) == key],
                                     attachments={}, signature=None, error=None)
            current = None
            try:
                single = dict(config, sources=[source])
                current = signature(single)
                if (current != entry['signature'] or current is None
                        or (entry['error'] and time.monotonic() >= entry.get('retry_at', 0))):
                    attachments = {}
                    cards = read(single, attachments)
                    entry = dict(cards=cards, attachments=attachments, error=None,
                                 signature=current if current == signature(single) else None)
            except (OSError, ValueError) as exc:
                error = str(exc) if isinstance(exc, RecordFieldError) else 'Quelle nicht lesbar; letzter bekannter Stand.'
                # Retry transient read failures even if filesystem metadata did
                # not change, without repeatedly decoding bad files each second.
                entry = dict(entry, signature=current, error=error, retry_at=time.monotonic() + 30)
            changed = changed or entry != previous
            entries[key] = entry
        cards = [c for entry in entries.values() for c in entry['cards']]
        # Conflicting identities can cross visibility boundaries. Retain the
        # entire prior snapshot and block writes rather than choosing a winner.
        if len({c['id'] for c in cards}) != len(cards):
            raise ValueError('Zwei Quellen verwenden dieselbe Karten-ID.')
        self.entries = entries
        self.initialized = True
        self.stored = []
        errors = {key: entry['error'] for key, entry in entries.items() if entry['error']}
        attachments = {key: asset for entry in entries.values() if not entry['error']
                       for key, asset in entry['attachments'].items()}
        return cards, attachments, errors, changed
