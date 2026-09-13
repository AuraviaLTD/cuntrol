import json
import copy
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cuntrol.usage import UsageSnapshot


class UsageSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'snapshot.json'
        now = datetime.now(timezone.utc)
        self.fixture = dict(schema_version=1, generated_at=now.isoformat(),
            freshness=dict(state='fresh', observed_at=now.isoformat(), max_age_seconds=1800),
            coverage=dict(accounts_expected=2, accounts_observed=1, profiles_configured=1,
                          attribution='known_account_and_unknown_historical'),
            policy=dict(mode='reset-first', reserve_percent=20, reserve_state='not_enforced', actionable=False,
                        active_account_ref='desktop-default', active_runtime='desktop-default',
                        authorized_account_ref='desktop-default',
                        authorization_expires_at=(now+timedelta(days=1)).isoformat(), trigger_remaining_percent=1,
                        reset_allowance=1, resets_consumed=0, reset_state='armed_no_trigger',
                        switch_state='unsupported_no_safe_activation'),
            accounts=[dict(account_ref='desktop-default', identity_state='observed', runtime_ref='desktop-default',
                profile_state='active', profile_last_activity_at=now.isoformat(), secret='discard me',
                provider_snapshot=dict(state='observed', observed_at=now.isoformat(),
                    buckets=[dict(limit_id='codex', window='primary', remaining_percent=39,
                                  window_minutes=10080, resets_at=(now+timedelta(days=7)).isoformat(), state='observed')],
                    reset_credits=dict(available_count=2, state='observed', credits=[
                        dict(expires_at=(now+timedelta(days=20)).isoformat(), status='available', id='opaque')
                    ])), attribution=dict(state='known_account_only'))],
            history=dict(available_ranges=['provider-daily-account-aggregate'], buckets=[dict(
                start_at=(now-timedelta(days=1)).isoformat(), end_at=now.isoformat(), account_ref='desktop-default',
                model=None, project=None, input_tokens=None, output_tokens=None, cached_input_tokens=None,
                total_tokens=1234, event_count=None, attribution_state='provider_account_daily_aggregate')]),
            telemetry=dict(events_state='account_daily_activity_only', known_account_events=0,
                           unknown_historical_events=None, token_counts_state='provider_daily_aggregate_not_project_attributed',
                           cost_state='unknown'),
            runtime_observations=[dict(runtime_ref='ovh-lazyhome-worker', state='inactive', project='LazyHome',
                model='unknown', account_attribution='unknown', evidence_state='infrastructure_read_only',
                checked_at=now.isoformat(), image_digest='sha256:'+'a'*64, secret='discard me')],
            errors=[dict(scope='account-secondary', code='profile_not_observed', observed_at=now.isoformat())])

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, value=None):
        self.path.write_text(json.dumps(value or self.fixture))

    def test_valid_snapshot_is_bounded_and_discards_identity_material(self):
        self.write()
        result = UsageSnapshot(dict(snapshot=str(self.path), interval_seconds=10)).snapshot()
        self.assertEqual('ok', result['state'])
        self.assertEqual(30, result['interval_seconds'])
        self.assertEqual(2, result['coverage']['accounts_expected'])
        self.assertEqual('desktop-default', result['policy']['active_account_ref'])
        self.assertEqual(1, result['policy']['trigger_remaining_percent'])
        self.assertEqual('desktop-default', result['policy']['authorized_account_ref'])
        self.assertIsNotNone(result['policy']['authorization_expires_at'])
        self.assertEqual(39, result['accounts'][0]['provider_snapshot']['buckets'][0]['remaining_percent'])
        self.assertEqual(2, result['accounts'][0]['provider_snapshot']['reset_credits']['available_count'])
        self.assertEqual('desktop-default', result['accounts'][0]['runtime_ref'])
        self.assertEqual('active', result['accounts'][0]['profile_state'])
        self.assertIsNotNone(result['accounts'][0]['profile_last_activity_at'])
        self.assertEqual('ovh-lazyhome-worker', result['runtime_observations'][0]['runtime_ref'])
        self.assertEqual('sha256:'+'a'*64, result['runtime_observations'][0]['image_digest'])
        self.assertEqual('Unattributed', result['history']['buckets'][0]['model'])
        self.assertNotIn('secret', json.dumps(result))
        self.assertNotIn('opaque', json.dumps(result))

    def test_missing_stale_invalid_and_symlink_snapshots_fail_closed(self):
        reader = UsageSnapshot(dict(snapshot=str(self.path)))
        self.assertEqual('unavailable', reader.snapshot()['state'])
        self.fixture['freshness']['observed_at'] = (datetime.now(timezone.utc)-timedelta(hours=2)).isoformat()
        self.write();self.assertEqual('stale', reader.snapshot()['freshness']['state'])
        self.path.write_text('{broken');self.assertEqual('unavailable', reader.snapshot()['state'])
        target=Path(self.tmp.name)/'target.json';target.write_text(json.dumps(self.fixture));self.path.unlink();self.path.symlink_to(target)
        self.assertEqual('unavailable', reader.snapshot()['state'])

    def test_account_alias_cannot_be_an_email(self):
        self.fixture['accounts'][0]['account_ref']='owner@example.test'
        self.write()
        self.assertEqual([],UsageSnapshot(dict(snapshot=str(self.path))).snapshot()['accounts'])

    def test_more_than_eight_accounts_and_per_account_decisions_remain_private(self):
        template = self.fixture['accounts'][0]
        self.fixture['accounts'] = [dict(copy.deepcopy(template), account_ref=f'account-{i}', runtime_ref=f'profile-{i}') for i in range(12)]
        self.fixture['coverage'].update(accounts_expected=12, accounts_observed=12, profiles_configured=12)
        self.fixture['policy']['account_policies'] = [dict(runtime_ref='profile-11', account_ref='account-11',
            remaining_percent=1, state='reset_confirmation_required', reset_state='not_authorized',
            switch_state='unsupported_no_safe_activation', account_binding='PRIVATE_BINDING', token='PRIVATE_TOKEN',
            switch_candidates=[dict(account_ref='account-2', runtime_ref='profile-2', remaining_percent=75,
                observed_at=self.fixture['generated_at'], token='PRIVATE_TOKEN')])]
        self.write()
        result = UsageSnapshot(dict(snapshot=str(self.path))).snapshot()
        self.assertEqual(12, len(result['accounts']))
        self.assertEqual(12, result['coverage']['accounts_expected'])
        policy = result['policy']['account_policies'][0]
        self.assertEqual('reset_confirmation_required', policy['state'])
        self.assertEqual('profile-2', policy['switch_candidates'][0]['runtime_ref'])
        self.assertEqual(75, policy['switch_candidates'][0]['remaining_percent'])
        self.assertNotIn('PRIVATE_', json.dumps(result))

    def test_account_policy_invalid_values_are_not_actionable_numbers(self):
        self.fixture['policy']['account_policies'] = [dict(runtime_ref='profile-1', account_ref='owner@example.test',
            remaining_percent=True, switch_candidates=[dict(account_ref='account-2', runtime_ref='profile-2',
                remaining_percent=float('inf'), observed_at='bad', private_path='/private/auth.json')])]
        self.write()
        result = UsageSnapshot(dict(snapshot=str(self.path))).snapshot()['policy']['account_policies'][0]
        self.assertIsNone(result['account_ref'])
        self.assertIsNone(result['remaining_percent'])
        self.assertIsNone(result['switch_candidates'][0]['remaining_percent'])
        self.assertIsNone(result['switch_candidates'][0]['observed_at'])
        self.assertNotIn('private_path', result['switch_candidates'][0])
