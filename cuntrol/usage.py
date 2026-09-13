"""Read a bounded, sanitized usage snapshot produced by the external watchdog."""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re


_ALIAS = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}\Z')
_STATE = re.compile(r'[a-z][a-z0-9_-]{0,63}\Z')
_DIGEST = re.compile(r'sha256:[0-9a-f]{64}\Z')
MAX_ACCOUNTS = 256


def _text(value, limit=100):
    return value if isinstance(value, str) and 0 < len(value) <= limit else None


def _alias(value):
    return value if isinstance(value, str) and _ALIAS.fullmatch(value) and '@' not in value else None


def _state(value):
    return value if isinstance(value, str) and _STATE.fullmatch(value) else 'unknown'


def _number(value, low=0, high=10**18, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < low or value > high:
        return None
    return int(value) if integer else float(value)


def _timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _bucket(raw):
    return dict(limit_id=_text(raw.get('limit_id'), 80),
                window=_text(raw.get('window'), 40),
                remaining_percent=_number(raw.get('remaining_percent'), high=100),
                window_minutes=_number(raw.get('window_minutes'), high=525600, integer=True),
                resets_at=_timestamp(raw.get('resets_at')),
                state=_state(raw.get('state')))


def _credits(raw):
    if not isinstance(raw, dict):
        return dict(available_count=None, credits=[], state='unknown')
    credits=[]
    for item in raw.get('credits', [])[:32] if isinstance(raw.get('credits'), list) else []:
        if not isinstance(item, dict):
            continue
        credits.append(dict(expires_at=_timestamp(item.get('expires_at')), status=_state(item.get('status'))))
    return dict(available_count=_number(raw.get('available_count'), high=1000, integer=True),
                credits=credits, state=_state(raw.get('state')))


def _account(raw):
    reference = _alias(raw.get('account_ref'))
    if not reference:
        return None
    provider = raw.get('provider_snapshot') if isinstance(raw.get('provider_snapshot'), dict) else {}
    buckets = [_bucket(item) for item in provider.get('buckets', [])[:16]
               if isinstance(item, dict) and _text(item.get('limit_id'), 80)] if isinstance(provider.get('buckets'), list) else []
    attribution = raw.get('attribution') if isinstance(raw.get('attribution'), dict) else {}
    return dict(account_ref=reference, identity_state=_state(raw.get('identity_state')),
                runtime_ref=_text(raw.get('runtime_ref'), 100),
                profile_state=_state(raw.get('profile_state')),
                profile_last_activity_at=_timestamp(raw.get('profile_last_activity_at')),
                provider_snapshot=dict(state=_state(provider.get('state')), observed_at=_timestamp(provider.get('observed_at')),
                                       buckets=buckets, reset_credits=_credits(provider.get('reset_credits'))),
                attribution=dict(state=_state(attribution.get('state'))))


def _history(raw):
    if not isinstance(raw, dict):
        return dict(available_ranges=[], buckets=[])
    ranges=[value for value in raw.get('available_ranges', []) if value in ('24h', '7d', '30d')]
    buckets=[]
    for item in raw.get('buckets', [])[:10000] if isinstance(raw.get('buckets'), list) else []:
        if not isinstance(item, dict):
            continue
        start, end, account = _timestamp(item.get('start_at')), _timestamp(item.get('end_at')), _alias(item.get('account_ref'))
        if not start or not end or not account:
            continue
        buckets.append(dict(start_at=start, end_at=end, account_ref=account,
            model=_text(item.get('model'), 100) or 'Unattributed', project=_text(item.get('project'), 100) or 'Unattributed',
            input_tokens=_number(item.get('input_tokens'), integer=True), output_tokens=_number(item.get('output_tokens'), integer=True),
            cached_input_tokens=_number(item.get('cached_input_tokens'), integer=True), total_tokens=_number(item.get('total_tokens'), integer=True),
            event_count=_number(item.get('event_count'), high=10**9, integer=True), attribution_state=_state(item.get('attribution_state'))))
    return dict(available_ranges=list(dict.fromkeys(ranges)), buckets=buckets)


def _runtimes(raw):
    if not isinstance(raw, list):
        return []
    result=[]
    for item in raw[:32]:
        if not isinstance(item, dict) or not _alias(item.get('runtime_ref')):
            continue
        digest=item.get('image_digest')
        result.append(dict(runtime_ref=item['runtime_ref'], state=_state(item.get('state')),
            project=_text(item.get('project'), 100), model=_text(item.get('model'), 100),
            account_attribution=_state(item.get('account_attribution')),
            evidence_state=_state(item.get('evidence_state')), checked_at=_timestamp(item.get('checked_at')),
            image_digest=digest if isinstance(digest, str) and _DIGEST.fullmatch(digest) else None))
    return result


def _account_policies(raw):
    if not isinstance(raw, list):
        return []
    result = []
    for item in raw[:MAX_ACCOUNTS]:
        if not isinstance(item, dict) or not _alias(item.get('runtime_ref')):
            continue
        candidates = []
        for candidate in item.get('switch_candidates', [])[:MAX_ACCOUNTS] if isinstance(item.get('switch_candidates'), list) else []:
            if not isinstance(candidate, dict) or not _alias(candidate.get('account_ref')) or not _alias(candidate.get('runtime_ref')):
                continue
            candidates.append(dict(account_ref=_alias(candidate.get('account_ref')),
                runtime_ref=_alias(candidate.get('runtime_ref')),
                remaining_percent=_number(candidate.get('remaining_percent'), high=100),
                observed_at=_timestamp(candidate.get('observed_at'))))
        result.append(dict(runtime_ref=_alias(item.get('runtime_ref')), account_ref=_alias(item.get('account_ref')),
            remaining_percent=_number(item.get('remaining_percent'), high=100), state=_state(item.get('state')),
            resets_consumed=_number(item.get('resets_consumed'), high=100000, integer=True),
            reset_state=_state(item.get('reset_state')), switch_state=_state(item.get('switch_state')),
            switch_candidates=candidates))
    return result


class UsageSnapshot:
    def __init__(self, config):
        self.enabled = bool(config.get('snapshot'))
        self.path = Path(config['snapshot']) if self.enabled else None
        self.interval = max(30, min(300, int(config.get('interval_seconds', 30))))

    def unavailable(self, code='snapshot_unavailable'):
        return dict(enabled=self.enabled, interval_seconds=self.interval, state='unavailable', schema_version=1,
                    generated_at=None, freshness=dict(state='unavailable', observed_at=None, max_age_seconds=None),
                    coverage=dict(accounts_expected=None, accounts_observed=None, attribution='unknown'),
                    policy=dict(mode='unknown', reserve_percent=None, actionable=False, active_account_ref=None, active_runtime=None,
                                authorized_account_ref=None, authorization_expires_at=None, trigger_remaining_percent=None),
                    accounts=[], runtime_observations=[], history=dict(available_ranges=[], buckets=[]),
                    telemetry=dict(events_state='unknown', known_account_events=None, unknown_historical_events=None,
                                   token_counts_state='unknown', cost_state='unknown'),
                    errors=[dict(scope='snapshot', code=code, observed_at=None)])

    def snapshot(self):
        if not self.enabled:
            return self.unavailable('not_configured') | {'enabled': False}
        try:
            stat = self.path.lstat()
            if self.path.is_symlink() or not self.path.is_file() or stat.st_size > 8 * 1024 * 1024:
                raise ValueError('unsafe_snapshot')
            raw = json.loads(self.path.read_text())
            if not isinstance(raw, dict) or raw.get('schema_version') != 1:
                raise ValueError('invalid_schema')
            generated = _timestamp(raw.get('generated_at'))
            freshness = raw.get('freshness') if isinstance(raw.get('freshness'), dict) else {}
            observed = _timestamp(freshness.get('observed_at'))
            maximum = _number(freshness.get('max_age_seconds'), low=15, high=86400, integer=True)
            fresh_state = _state(freshness.get('state'))
            if observed and maximum and (datetime.now(timezone.utc)-datetime.fromisoformat(observed.replace('Z','+00:00'))).total_seconds() > maximum:
                fresh_state = 'stale'
            coverage = raw.get('coverage') if isinstance(raw.get('coverage'), dict) else {}
            policy = raw.get('policy') if isinstance(raw.get('policy'), dict) else {}
            telemetry = raw.get('telemetry') if isinstance(raw.get('telemetry'), dict) else {}
            accounts=[account for account in (_account(item) for item in raw.get('accounts', [])[:MAX_ACCOUNTS]
                      if isinstance(item, dict)) if account] if isinstance(raw.get('accounts'), list) else []
            errors=[]
            for item in raw.get('errors', [])[:32] if isinstance(raw.get('errors'), list) else []:
                if isinstance(item, dict) and _text(item.get('code'), 100):
                    errors.append(dict(scope=_text(item.get('scope'), 80) or 'snapshot', code=item['code'], observed_at=_timestamp(item.get('observed_at'))))
            result=dict(enabled=True, interval_seconds=self.interval, state='stale' if fresh_state=='stale' else 'ok',
                schema_version=1, generated_at=generated,
                freshness=dict(state=fresh_state, observed_at=observed, max_age_seconds=maximum),
                coverage=dict(accounts_expected=_number(coverage.get('accounts_expected'), high=MAX_ACCOUNTS, integer=True),
                              accounts_observed=_number(coverage.get('accounts_observed'), high=MAX_ACCOUNTS, integer=True),
                              profiles_configured=_number(coverage.get('profiles_configured'), high=MAX_ACCOUNTS, integer=True),
                              attribution=_state(coverage.get('attribution'))),
                policy=dict(mode=_text(policy.get('mode'), 80) or 'unknown',
                            reserve_percent=_number(policy.get('reserve_percent'), high=100),
                            actionable=policy.get('actionable') is True,
                            active_account_ref=_alias(policy.get('active_account_ref')),
                            active_runtime=_text(policy.get('active_runtime'), 100),
                            reset_allowance=_number(policy.get('reset_allowance'), high=1000, integer=True),
                            resets_consumed=_number(policy.get('resets_consumed'), high=1000, integer=True),
                            reset_state=_state(policy.get('reset_state')),
                            reserve_state=_state(policy.get('reserve_state')),
                            switch_state=_state(policy.get('switch_state')),
                            account_policies=_account_policies(policy.get('account_policies')),
                            authorized_account_ref=_alias(policy.get('authorized_account_ref')),
                            authorization_expires_at=_timestamp(policy.get('authorization_expires_at')),
                            trigger_remaining_percent=_number(policy.get('trigger_remaining_percent'), high=100)),
                accounts=accounts, runtime_observations=_runtimes(raw.get('runtime_observations')), history=_history(raw.get('history')),
                telemetry=dict(events_state=_state(telemetry.get('events_state')),
                    known_account_events=_number(telemetry.get('known_account_events'), integer=True),
                    unknown_historical_events=_number(telemetry.get('unknown_historical_events'), integer=True),
                    token_counts_state=_state(telemetry.get('token_counts_state')), cost_state=_state(telemetry.get('cost_state'))),
                errors=errors)
            return result
        except Exception:
            return self.unavailable()
