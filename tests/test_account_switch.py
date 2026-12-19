"""Codex account activation: journalled login swap plus the owner's activation command."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

from cuntrol.lanes import LaneRegistry, eligible, project
from cuntrol.usage_control import UsageControl, atomic


def auth(account, refreshed='2026-12-01T00:00:00Z'):
    claims = {'https://api.openai.com/auth': {'chatgpt_account_id': account}}
    token = 'fake.' + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=') + '.fake'
    return {'tokens': {'account_id': account, 'access_token': token}, 'last_refresh': refreshed}


def bound(account):
    return hmac.new(b'test-salt', account.encode(), hashlib.sha256).hexdigest()


class AccountSwitchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runtime = self.root / 'codex'          # the live CODEX_HOME
        self.runtime.mkdir()
        atomic(self.runtime / 'auth.json', auth('one'))
        second = self.root / 'control' / 'accounts' / 'second'
        second.mkdir(parents=True, mode=0o700)
        (self.root / 'control' / 'accounts').chmod(0o700)
        atomic(second / 'auth.json', auth('two'))
        self.config = self.root / 'control' / 'config.json'
        atomic(self.config, {'identity_salt': 'test-salt', 'mode': 'reset-first', 'accounts': [
            {'ref': 'desktop-default', 'codex_home': str(self.runtime)},
            {'ref': 'second', 'codex_home': str(second)}]})
        self.snapshot = self.root / 'snapshot.json'
        self.percent = {'desktop-default': 0, 'second': 80}
        self.save_snapshot()
        self.marker = self.root / 'activated'
        self.control = self.make()

    def make(self, **extra):
        config = dict(control_config=str(self.config), snapshot=str(self.snapshot),
                      runtime_codex_home=str(self.runtime), auto_switch=True,
                      activation_command=[sys.executable, '-c',
                                          f'open({str(self.marker)!r}, "a").write("x")'])
        config.update(extra)
        return UsageControl(config)

    def tearDown(self):
        self.tmp.cleanup()

    def save_snapshot(self, observed=None):
        now = observed or datetime.now(timezone.utc)
        accounts = []
        for ref, account in (('desktop-default', 'one'), ('second', 'two')):
            accounts.append(dict(runtime_ref=ref, account_ref='alias-' + ref, identity_state='observed',
                account_binding=bound(account), provider_snapshot=dict(state='observed', observed_at=now.isoformat(),
                    buckets=[dict(limit_id='codex', state='observed', remaining_percent=self.percent[ref],
                                  resets_at=(now + timedelta(days=2)).isoformat())],
                    reset_credits=dict(state='observed', available_count=0))))
        atomic(self.snapshot, {'accounts': accounts})

    def runtime_account(self):
        return json.loads((self.runtime / 'auth.json').read_text())['tokens']['account_id']

    def saved(self):
        return json.loads(self.config.read_text())

    # ---- owner-triggered activation ----

    def test_owner_activation_swaps_login_preserves_outgoing_and_runs_command(self):
        body = dict(action='activate', action_id=str(uuid.uuid4()), ref='second')
        result = self.control.submit(body)
        self.assertEqual('active', result['state'])
        self.assertEqual('two', self.runtime_account())
        self.assertTrue(self.marker.exists())
        config = self.saved()
        original = next(p for p in config['accounts'] if p['ref'] == 'desktop-default')
        # The original runtime login now lives in its own private cache.
        self.assertNotEqual(str(self.runtime), original['codex_home'])
        self.assertEqual('one', json.loads((Path(original['codex_home']) / 'auth.json').read_text())['tokens']['account_id'])
        self.assertEqual(0o600, (Path(original['codex_home']) / 'auth.json').stat().st_mode & 0o777)
        self.assertEqual('second', self.control.snapshot()['active_ref'])
        self.assertEqual('active', self.control.lane_account()['state'])
        # Repeating the same request neither swaps nor restarts again.
        self.marker.unlink()
        self.assertEqual('active', self.control.submit(body)['state'])
        self.assertFalse(self.marker.exists())
        self.assertNotIn('access_token', json.dumps(self.control.snapshot()))

    def test_refreshed_runtime_token_is_written_back_before_switching_away(self):
        self.control.submit(dict(action='activate', action_id=str(uuid.uuid4()), ref='second'))
        atomic(self.runtime / 'auth.json', auth('two', refreshed='2026-12-10T00:00:00Z'))
        self.percent.update({'desktop-default': 90, 'second': 0})
        self.save_snapshot()
        self.control.submit(dict(action='activate', action_id=str(uuid.uuid4()), ref='desktop-default'))
        self.assertEqual('one', self.runtime_account())
        second = next(p for p in self.saved()['accounts'] if p['ref'] == 'second')
        self.assertEqual('2026-12-10T00:00:00Z',
                         json.loads((Path(second['codex_home']) / 'auth.json').read_text())['last_refresh'])

    def test_switch_needs_fresh_sufficient_target_and_full_setup(self):
        body = lambda: dict(action='activate', action_id=str(uuid.uuid4()), ref='second')
        self.percent['second'] = 5
        self.save_snapshot()
        with self.assertRaises(ValueError):
            self.control.submit(body())
        self.percent['second'] = 80
        self.save_snapshot(datetime.now(timezone.utc) - timedelta(minutes=5))
        with self.assertRaises(ValueError):
            self.control.submit(body())
        self.save_snapshot()
        with self.assertRaises(ValueError):
            self.make(activation_command=None).submit(body())
        self.assertFalse(self.make(activation_command=None).snapshot()['switch_ready'])
        self.assertEqual('one', self.runtime_account())
        self.assertFalse(self.marker.exists())

    def test_busy_runtime_defers_the_switch(self):
        self.control.guard = lambda: 'In Codex läuft gerade eine Aufgabe.'
        with self.assertRaises(ValueError) as caught:
            self.control.submit(dict(action='activate', action_id=str(uuid.uuid4()), ref='second'))
        self.assertIn('verschoben', str(caught.exception))
        self.assertIsNone(self.control.switch_if_exhausted(1))
        self.assertEqual('one', self.runtime_account())

    def test_failed_command_keeps_lane_offline_and_can_be_retried(self):
        failing = self.make(activation_command=[sys.executable, '-c', 'raise SystemExit(3)'])
        result = failing.submit(dict(action='activate', action_id=str(uuid.uuid4()), ref='second'))
        self.assertEqual('failed', result['state'])
        self.assertIn('Code 3', result['reason'])
        self.assertEqual('failed', failing.lane_account()['state'])
        retry = self.control.submit(dict(action='activate', action_id=str(uuid.uuid4()), ref='second'))
        self.assertEqual('active', retry['state'])
        self.assertEqual('desktop-default', retry['from_ref'])

    def test_unknown_runtime_login_is_never_overwritten(self):
        atomic(self.runtime / 'auth.json', auth('stranger'))
        result = self.control.submit(dict(action='activate', action_id=str(uuid.uuid4()), ref='second'))
        # Detaching preserved the stranger as desktop-default, so it is known now;
        # a login that matches no profile at all is refused before any write.
        self.assertEqual('active', result['state'])
        atomic(self.runtime / 'auth.json', auth('third'))
        self.percent.update({'desktop-default': 90})
        self.save_snapshot()
        with self.assertRaises(ValueError):
            self.control.submit(dict(action='activate', action_id=str(uuid.uuid4()), ref='desktop-default'))
        self.assertEqual('third', self.runtime_account())

    def test_interrupted_activation_is_resumed(self):
        with patch('cuntrol.usage_control.subprocess.run', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.control.submit(dict(action='activate', action_id=str(uuid.uuid4()), ref='second'))
        self.assertEqual('activating', self.saved()['activation']['state'])
        self.assertEqual('switching', self.control.lane_account()['state'])
        result = self.control.switch_if_exhausted(1)
        self.assertEqual('active', result['state'])
        self.assertTrue(self.marker.exists())

    # ---- orchestrator-triggered activation ----

    def test_orchestrator_switches_only_on_an_observed_limit(self):
        self.percent['desktop-default'] = 40
        self.save_snapshot()
        self.assertIsNone(self.control.switch_if_exhausted(1))
        self.percent['desktop-default'] = 0.5
        self.save_snapshot(datetime.now(timezone.utc) - timedelta(minutes=10))
        self.assertIsNone(self.control.switch_if_exhausted(1))
        self.save_snapshot()
        self.assertIsNone(self.make(auto_switch=False).switch_if_exhausted(1))
        result = self.control.switch_if_exhausted(1)
        self.assertEqual(('active', 'orchestrator', 'second'),
                         (result['state'], self.saved()['activation']['origin'], result['to_ref']))
        self.assertEqual('two', self.runtime_account())
        # The new account has quota: nothing more to do.
        self.assertIsNone(self.control.switch_if_exhausted(1))

    def test_no_fresh_target_means_no_switch(self):
        self.percent.update({'desktop-default': 0, 'second': 0})
        self.save_snapshot()
        self.assertIsNone(self.control.switch_if_exhausted(1))
        self.assertEqual('one', self.runtime_account())

    def test_codex_lane_follows_the_active_account(self):
        registry = LaneRegistry({'enabled': True, 'lanes': [
            {'id': 'codex', 'platform': 'codex', 'priority': 10, 'runtime_ref': 'desktop-default'},
            {'id': 'claude', 'platform': 'opencode', 'priority': 20, 'profile': '/tmp/c',
             'model': 'anthropic/claude-sonnet-4-6'}]})
        def usage():
            return dict(enabled=True, state='ok', freshness=dict(state='ok'), accounts=[
                dict(runtime_ref=ref, provider_snapshot=dict(state='observed', buckets=[
                    dict(limit_id='codex', state='observed', remaining_percent=value)]))
                for ref, value in self.percent.items()])
        health = {'claude': dict(checked_at=1, running=True, authenticated=True)}
        lanes = project(registry, usage(), health, self.control.lane_account())
        self.assertEqual('exhausted', lanes[0]['capacity']['state'])
        self.control.switch_if_exhausted(1)
        lanes = project(registry, usage(), health, self.control.lane_account())
        self.assertEqual(('available', 'second'), (lanes[0]['capacity']['state'], lanes[0]['capacity']['account_ref']))
        self.assertEqual('codex', eligible(lanes)[0]['id'])
        switching = project(registry, usage(), health, dict(state='switching', runtime_ref='second'))
        self.assertEqual('Kontowechsel läuft', switching[0]['capacity']['label'])
        self.assertEqual(['claude'], [lane['id'] for lane in eligible(switching)])


if __name__ == '__main__':
    unittest.main()
