"""Platform-neutral execution lanes and their observed capacity.

A lane is one existing authenticated execution capacity: the local Codex
Desktop owner, or an opencode profile that holds its own provider credentials.
Lanes exist so that an exhausted subscription on one platform cannot stop the
whole portfolio.

Capacity is classified from evidence that already exists — the usage watchdog
snapshot for Codex, the lane server's own provider list for opencode. Nothing
here invokes a model, starts a turn, spends credit or decides policy.

Missing evidence is `unknown`, never `exhausted`. An unreadable snapshot must
not move work away from a healthy owner; only an observed limit does that.
"""
import re

LANE_ID = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}\Z')
PLATFORMS = ('codex', 'opencode')
CAPABILITIES = ('read', 'write')
MAX_LANES = 16
MAX_RULES = 64
DEFAULT_LOW_PERCENT = 10
DEFAULT_EXHAUSTED_PERCENT = 1
PERMISSION_ACTIONS = ('allow', 'ask', 'deny')
PERMISSION_NAME = re.compile(r'[a-z][a-z0-9_]{0,39}\Z')
# Ranked worst-to-best. Routing prefers a better state and never selects a
# state below `unknown`; see `eligible`.
ORDER = ('offline', 'switching', 'exhausted', 'unknown', 'low', 'available')

LABELS = {
    'available': 'Verfügbar',
    'low': 'Wenig Rest',
    'exhausted': 'Kontingent aufgebraucht',
    'unknown': 'Kein aktueller Messwert',
    'offline': 'Nicht erreichbar',
    'switching': 'Kontowechsel läuft',
}

# States that never receive new work. `switching` is not a reason to move work
# that is already out with the lane: the switch waits for that turn to end.
UNUSABLE = ('exhausted', 'offline', 'switching')


class LaneConfigError(ValueError):
    pass


def read_permissions(raw, lane_id):
    """Validate one lane's standing permission ruleset.

    A lane that must ask before every step cannot take over unattended work,
    which is the whole point of a second platform. So the owner grants a lane a
    bounded, explicit autonomy once, instead of answering the same question per
    command.

    Two spellings are accepted: a compact map for the common case, and the
    exact rule list when a pattern matters. Both become the same ordered
    ruleset. Nothing is granted by default — an unconfigured lane keeps
    opencode's own behaviour of asking.
    """
    if raw is None:
        return []
    rules = []
    if isinstance(raw, dict):
        for name, action in raw.items():
            if not isinstance(name, str) or not PERMISSION_NAME.fullmatch(name):
                raise LaneConfigError(f'Die Lane {lane_id} hat eine ungültige Berechtigung "{name}".')
            if action not in PERMISSION_ACTIONS:
                raise LaneConfigError(f'Die Berechtigung {name} der Lane {lane_id} braucht allow, ask oder deny.')
            rules.append(dict(permission=name, pattern='*', action=action))
        # A map has no order of its own; keep it stable across restarts.
        rules.sort(key=lambda rule: rule['permission'])
        return rules
    if not isinstance(raw, list):
        raise LaneConfigError(f'Die Berechtigungen der Lane {lane_id} müssen eine Liste oder ein Objekt sein.')
    if len(raw) > MAX_RULES:
        raise LaneConfigError(f'Die Lane {lane_id} hat zu viele Berechtigungsregeln.')
    for item in raw:
        if not isinstance(item, dict):
            raise LaneConfigError(f'Eine Berechtigungsregel der Lane {lane_id} ist kein Objekt.')
        name, pattern, action = item.get('permission'), item.get('pattern', '*'), item.get('action')
        if not isinstance(name, str) or not PERMISSION_NAME.fullmatch(name):
            raise LaneConfigError(f'Die Lane {lane_id} hat eine ungültige Berechtigung "{name}".')
        if not isinstance(pattern, str) or not 0 < len(pattern) <= 200:
            raise LaneConfigError(f'Die Regel {name} der Lane {lane_id} hat ein ungültiges Muster.')
        if action not in PERMISSION_ACTIONS:
            raise LaneConfigError(f'Die Regel {name} der Lane {lane_id} braucht allow, ask oder deny.')
        # Explicit rules keep the owner's order: a narrow exception is written
        # before the broad grant it must override.
        rules.append(dict(permission=name, pattern=pattern, action=action))
    return rules


def _percent(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
        return None
    return float(value)


def read_lane(raw, seen):
    if not isinstance(raw, dict):
        raise LaneConfigError('Eine Lane muss ein Objekt sein.')
    lane_id = raw.get('id')
    if not isinstance(lane_id, str) or not LANE_ID.fullmatch(lane_id):
        raise LaneConfigError('Eine Lane braucht eine ID aus Kleinbuchstaben, Ziffern, Punkt, Strich oder Unterstrich.')
    if lane_id in seen:
        raise LaneConfigError(f'Die Lane-ID {lane_id} ist doppelt vergeben.')
    platform = raw.get('platform')
    if platform not in PLATFORMS:
        raise LaneConfigError(f'Die Lane {lane_id} braucht platform "codex" oder "opencode".')
    capabilities = raw.get('capabilities', ['write'])
    if (not isinstance(capabilities, list) or not capabilities
            or any(item not in CAPABILITIES for item in capabilities)):
        raise LaneConfigError(f'Die Lane {lane_id} braucht capabilities aus "read" und "write".')
    priority = raw.get('priority', 100)
    if isinstance(priority, bool) or not isinstance(priority, int) or not 0 <= priority <= 10000:
        raise LaneConfigError(f'Die Lane {lane_id} braucht eine Priorität zwischen 0 und 10000.')
    lane = dict(id=lane_id, platform=platform, priority=priority,
                capabilities=sorted(set(capabilities)),
                label=raw['label'][:80] if isinstance(raw.get('label'), str) and raw['label'].strip() else lane_id)
    if platform == 'codex':
        # The Codex lane reuses the already configured Desktop adapter. It never
        # carries its own credentials; `runtime_ref` only selects which watchdog
        # runtime observation describes this lane's remaining quota.
        runtime = raw.get('runtime_ref')
        if runtime is not None and (not isinstance(runtime, str) or not 0 < len(runtime) <= 100):
            raise LaneConfigError(f'Die Lane {lane_id} hat einen ungültigen runtime_ref.')
        lane['runtime_ref'] = runtime
        lane['limit_id'] = raw.get('limit_id') if isinstance(raw.get('limit_id'), str) else 'codex'
    else:
        profile = raw.get('profile')
        if not isinstance(profile, str) or not profile.startswith('/'):
            raise LaneConfigError(f'Die Lane {lane_id} braucht den vollständigen Pfad ihres opencode-Profils.')
        model = raw.get('model')
        if not isinstance(model, str) or model.count('/') < 1 or not 0 < len(model) <= 120:
            raise LaneConfigError(f'Die Lane {lane_id} braucht ein Modell als "provider/modell".')
        directory = raw.get('directory')
        if directory is not None and (not isinstance(directory, str) or not directory.startswith('/')):
            raise LaneConfigError(f'Die Lane {lane_id} hat ein ungültiges Arbeitsverzeichnis.')
        lane.update(profile=profile, model=model, provider=model.split('/', 1)[0], directory=directory,
                    pin_model=raw.get('pin_model') is True,
                    agent=raw['agent'] if isinstance(raw.get('agent'), str) and raw['agent'] else None,
                    permissions=read_permissions(raw.get('permissions'), lane_id))
    return lane


class LaneRegistry:
    """The configured lanes in a stable, validated order."""

    def __init__(self, config=None):
        config = config if isinstance(config, dict) else {}
        raw = config.get('lanes')
        if raw is not None and not isinstance(raw, list):
            raise LaneConfigError('lanes muss eine Liste sein.')
        raw = raw or []
        if len(raw) > MAX_LANES:
            raise LaneConfigError(f'Es sind höchstens {MAX_LANES} Lanes vorgesehen.')
        lanes, seen = [], set()
        for item in raw:
            lane = read_lane(item, seen)
            seen.add(lane['id'])
            lanes.append(lane)
        self.enabled = bool(config.get('enabled')) and bool(lanes)
        self.low_percent = _percent(config.get('low_percent')) or DEFAULT_LOW_PERCENT
        self.exhausted_percent = _percent(config.get('exhausted_percent'))
        if self.exhausted_percent is None:
            self.exhausted_percent = DEFAULT_EXHAUSTED_PERCENT
        if self.exhausted_percent > self.low_percent:
            raise LaneConfigError('exhausted_percent darf nicht größer als low_percent sein.')
        # Deterministic order: priority first, then ID. Two lanes never race for
        # the same rank, so routing stays reproducible across restarts.
        self._lanes = sorted(lanes, key=lambda lane: (lane['priority'], lane['id']))

    def __iter__(self):
        return iter(self._lanes)

    def __len__(self):
        return len(self._lanes)

    def get(self, lane_id):
        return next((lane for lane in self._lanes if lane['id'] == lane_id), None)

    def codex_lane(self):
        return next((lane for lane in self._lanes if lane['platform'] == 'codex'), None)

    def opencode_lanes(self):
        return [lane for lane in self._lanes if lane['platform'] == 'opencode']


def codex_capacity(usage, lane, low_percent, exhausted_percent):
    """Classify the Codex subscription from the existing watchdog snapshot.

    Only an observed, fresh bucket may report a limit. A stale, unavailable or
    unattributed snapshot stays `unknown` so that work is never migrated away
    from a working owner because a reader failed.
    """
    if not isinstance(usage, dict) or not usage.get('enabled'):
        return dict(state='unknown', reason='Keine Nutzungsdaten angebunden.', remaining_percent=None)
    if usage.get('state') != 'ok' or usage.get('freshness', {}).get('state') == 'stale':
        return dict(state='unknown', reason='Die Nutzungsdaten sind gerade nicht aktuell.', remaining_percent=None)
    wanted = lane.get('runtime_ref')
    values, resets = [], []
    for account in usage.get('accounts', []):
        if wanted and account.get('runtime_ref') != wanted:
            continue
        provider = account.get('provider_snapshot') or {}
        if provider.get('state') != 'observed':
            continue
        for bucket in provider.get('buckets', []):
            if bucket.get('limit_id') != lane.get('limit_id', 'codex') or bucket.get('state') != 'observed':
                continue
            percent = _percent(bucket.get('remaining_percent'))
            if percent is not None:
                values.append(percent)
                if bucket.get('resets_at'):
                    resets.append(bucket['resets_at'])
    if not values:
        return dict(state='unknown', reason='Für diese Lane liegt kein beobachteter Grenzwert vor.', remaining_percent=None)
    remaining = min(values)
    if remaining <= exhausted_percent:
        state, reason = 'exhausted', f'Nur noch {remaining:.0f} % Kontingent.'
    elif remaining <= low_percent:
        state, reason = 'low', f'Noch {remaining:.0f} % Kontingent.'
    else:
        state, reason = 'available', f'Noch {remaining:.0f} % Kontingent.'
    return dict(state=state, reason=reason, remaining_percent=remaining,
                resets_at=min(resets) if resets else None)


def opencode_capacity(health):
    """Classify an opencode lane from its own server health and provider list.

    An opencode subscription exposes no remaining-quota number, so capacity is
    binary: the lane server answers and its provider is authenticated, or it is
    not usable. A provider error observed during dispatch marks it exhausted.
    """
    if not isinstance(health, dict) or not health.get('checked_at'):
        return dict(state='unknown', reason='Die Lane wurde noch nicht geprüft.', remaining_percent=None)
    if health.get('state') == 'exhausted':
        return dict(state='exhausted', remaining_percent=None,
                    reason=health.get('reason') or 'Der Anbieter hat ein erschöpftes Kontingent gemeldet.')
    if not health.get('running'):
        return dict(state='offline', remaining_percent=None,
                    reason=health.get('reason') or 'Der Lane-Server läuft nicht.')
    if not health.get('authenticated'):
        return dict(state='offline', remaining_percent=None,
                    reason=health.get('reason') or 'Für diese Lane ist kein Anbieter angemeldet.')
    return dict(state='available', remaining_percent=None,
                reason=health.get('reason') or 'Angemeldet und erreichbar.')


def account_capacity(usage, lane, account, low_percent, exhausted_percent):
    """Codex capacity of the account the runtime currently works for.

    With account switching the lane keeps its identity while the login behind
    it changes, so the quota is read for the active profile instead of a fixed
    `runtime_ref`. An open switch is its own state: no new work, no failover.
    """
    if not isinstance(account, dict):
        return codex_capacity(usage, lane, low_percent, exhausted_percent)
    if account.get('state') == 'switching':
        return dict(state='switching', reason=account.get('reason') or LABELS['switching'], remaining_percent=None)
    if account.get('state') == 'failed':
        return dict(state='offline', reason=account.get('reason') or LABELS['offline'], remaining_percent=None)
    if not account.get('runtime_ref'):
        return codex_capacity(usage, lane, low_percent, exhausted_percent)
    capacity = codex_capacity(usage, dict(lane, runtime_ref=account['runtime_ref']), low_percent, exhausted_percent)
    return dict(capacity, account_ref=account['runtime_ref'])


def project(registry, usage=None, health=None, codex_account=None):
    """Return every lane with its current capacity, ready for API and graph."""
    health = health if isinstance(health, dict) else {}
    result = []
    for lane in registry:
        if lane['platform'] == 'codex':
            capacity = account_capacity(usage, lane, codex_account, registry.low_percent, registry.exhausted_percent)
        else:
            capacity = opencode_capacity(health.get(lane['id']))
        item = dict(id=lane['id'], label=lane['label'], platform=lane['platform'],
                    priority=lane['priority'], capabilities=lane['capabilities'],
                    model=lane.get('model'), provider=lane.get('provider'),
                    capacity=dict(capacity, label=LABELS[capacity['state']]))
        result.append(item)
    return result


def eligible(lanes, capability='write', current=None):
    """Rank lanes that may accept work now, best capacity first.

    `exhausted`, `offline` and `switching` lanes are never returned: an observed limit is
    the only reason to route elsewhere, and a dead server cannot accept work.
    `unknown` remains selectable so that a missing reading degrades to the
    configured order instead of stopping the portfolio. The lane currently
    holding the package keeps its rank on a tie, so an unchanged situation
    never produces a pointless handover.
    """
    usable = [lane for lane in lanes
              if capability in lane['capabilities'] and lane['capacity']['state'] not in UNUSABLE]
    return sorted(usable, key=lambda lane: (-ORDER.index(lane['capacity']['state']),
                                            lane['id'] != current, lane['priority'], lane['id']))
