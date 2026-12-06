"""Resolve a Claude model family to the newest model of that family.

Owner rule (2026-12-06, all projects): always use the newest model of the same
family automatically. A lane names a family (`anthropic/sonnet`) or an older
full id (`anthropic/claude-sonnet-4-6`); both resolve to the newest model the
lane's own opencode server lists for that provider, by release date. Lanes use
subscription logins and carry no API key, so the lane server's provider list
is the source here instead of the Models API. The answer is cached for six
hours; when the list cannot be read, the last known answer is kept, else the
configured id (or the pinned family default for a bare family). A lane with
`"pin_model": true` keeps its exact id; that is logged once.
"""
import logging
import re
import threading
import time

log = logging.getLogger('cuntrol.models')

TTL_SECONDS = 6 * 3600.0
FAMILY_DEFAULTS = {'opus': 'claude-opus-5-5', 'sonnet': 'claude-sonnet-5-5',
                   'haiku': 'claude-haiku-5-5', 'fable': 'claude-fable-5-2'}
_FAMILY = re.compile(r'^claude-(opus|sonnet|haiku|fable)(?:$|-)')
_DATED = re.compile(r'-\d{8}$')

_pins_logged = set()
_lock = threading.Lock()


def family_of(model_id):
    """`sonnet` for `sonnet`, `claude-sonnet` and `claude-sonnet-4-6`; else None."""
    value = str(model_id or '').strip().lower()
    if value in FAMILY_DEFAULTS:
        return value
    match = _FAMILY.match(value)
    return match.group(1) if match else None


def newest_in_family(models, family):
    """Newest `claude-<family>-*` id by release date.

    `models` maps id -> info (opencode's provider list) or is a list of dicts.
    On equal dates an undated alias beats a dated snapshot of the same model.
    """
    if isinstance(models, dict):
        items = [(key, value if isinstance(value, dict) else {}) for key, value in models.items()]
    else:
        items = [(str(item.get('id', '')), item) for item in models or [] if isinstance(item, dict)]
    prefix = f'claude-{family}-'
    best = None
    for model_id, info in items:
        if not model_id.startswith(prefix):
            continue
        released = str(info.get('release_date') or info.get('created_at') or '')
        key = (released, not _DATED.search(model_id), model_id)
        if best is None or key > best[0]:
            best = (key, model_id)
    return best[1] if best else None


class FamilyResolver:
    """Per-lane resolver with a six hour cache and safe fallbacks."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._cache = {}

    def resolve(self, provider, model_id, list_models, pin=False):
        """Return the model id to send. `list_models()` returns the provider's models."""
        if provider != 'anthropic':
            return model_id
        family = family_of(model_id)
        if not family:
            return model_id
        if pin:
            with _lock:
                if (provider, model_id) not in _pins_logged:
                    _pins_logged.add((provider, model_id))
                    log.info('model pinned explicitly: %s/%s', provider, model_id)
            return model_id
        now = self._clock()
        cached = self._cache.get(family)
        if cached and now - cached[1] < TTL_SECONDS:
            return cached[0]
        resolved = None
        try:
            resolved = newest_in_family(list_models(), family)
        except Exception as exc:  # a failed lookup never blocks a dispatch
            log.warning('model list failed for %s (%s); using last known', family, type(exc).__name__)
        if resolved:
            if not cached or cached[0] != resolved:
                log.info('model family %s resolves to %s', family, resolved)
            self._cache[family] = (resolved, now)
            return resolved
        if cached:
            self._cache[family] = (cached[0], now)
            return cached[0]
        # Nothing known yet: a full id from the config is known to work; a bare
        # family has no id of its own and falls back to the pinned default.
        if model_id.lower() in (family, f'claude-{family}'):
            return FAMILY_DEFAULTS[family]
        return model_id
