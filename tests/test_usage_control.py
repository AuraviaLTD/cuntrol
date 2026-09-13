import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch
from cuntrol.usage_control import UsageControl, atomic


def auth(account):
    claims = {'https://api.openai.com/auth': {'chatgpt_account_id': account}}
    token = 'fake.' + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=') + '.fake'
    return {'tokens': {'account_id': account, 'access_token': token}}


class UsageControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / 'profile'
        self.home.mkdir()
        atomic(self.home / 'auth.json', auth('one'))
        self.config = self.root / 'config.json'
        atomic(self.config, {'accounts':[{'ref':'desktop-default', 'codex_home':str(self.home)}], 'identity_salt':'test-salt', 'mode':'reset-first'})
        self.snapshot = self.root / 'snapshot.json'
        now = datetime.now(timezone.utc)
        self.item = dict(runtime_ref='desktop-default', account_ref='account-public', identity_state='observed',
            account_binding=hmac.new(b'test-salt', b'one', hashlib.sha256).hexdigest(),
            provider_snapshot=dict(state='observed', observed_at=now.isoformat(), buckets=[dict(limit_id='codex', state='observed',
                remaining_percent=1, resets_at=(now+timedelta(days=2)).isoformat())],
                reset_credits=dict(state='observed', available_count=1)))
        self.save_snapshot()
        self.control = UsageControl({'control_config':str(self.config), 'snapshot':str(self.snapshot)})
        self.body = dict(action='confirm_reset', action_id=str(uuid.uuid4()), runtime_ref='desktop-default',
                         account_ref='account-public', confirm_one_credit=True)

    def tearDown(self):
        self.tmp.cleanup()

    def save_snapshot(self):
        atomic(self.snapshot, {'accounts':[self.item]})

    def test_single_credit_confirmation_is_idempotent_and_private(self):
        first = self.control.submit(self.body)
        self.assertEqual(first, self.control.submit(self.body))
        config = json.loads(self.config.read_text())
        self.assertEqual(1, config['reset_authorization']['credit_count'])
        self.assertNotIn('one', json.dumps(first))
        self.assertNotIn('access_token', json.dumps(self.control.snapshot()))
        self.assertEqual(0o600, self.config.stat().st_mode & 0o777)
        with self.assertRaises(ValueError):
            self.control.submit(dict(self.body, action_id=str(uuid.uuid4())))

    def test_confirmation_must_be_explicit_current_and_eligible(self):
        for mutation in ['missing_confirmation', 'high_remaining', 'stale', 'no_credit', 'changed_identity']:
            with self.subTest(mutation=mutation):
                body = dict(self.body)
                original = json.loads(json.dumps(self.item))
                if mutation == 'missing_confirmation': body['confirm_one_credit'] = False
                if mutation == 'high_remaining': self.item['provider_snapshot']['buckets'][0]['remaining_percent'] = 99
                if mutation == 'stale': self.item['provider_snapshot']['observed_at'] = (datetime.now(timezone.utc)-timedelta(minutes=3)).isoformat()
                if mutation == 'no_credit': self.item['provider_snapshot']['reset_credits']['available_count'] = 0
                if mutation == 'changed_identity': self.item['account_binding'] = 'different'
                self.save_snapshot()
                with self.assertRaises(ValueError): self.control.submit(body)
                self.item = original
        self.assertNotIn('reset_authorization', json.loads(self.config.read_text()))

    def test_third_and_fourth_profiles_keep_separate_private_caches(self):
        for number in range(2, 5):
            home = self.root / ('source'+str(number)); home.mkdir()
            atomic(home/'auth.json', auth(str(number)))
            body = dict(action='add_profile', action_id=str(uuid.uuid4()), ref='profile-'+str(number), codex_home=str(home))
            self.assertEqual('registered', self.control.submit(body)['state'])
            self.assertEqual('registered', self.control.submit(body)['state'])
        config = json.loads(self.config.read_text())
        self.assertEqual(4, len(config['accounts']))
        saved = Path(config['accounts'][1]['codex_home'])/'auth.json'
        self.assertEqual(0o600, saved.stat().st_mode & 0o777)
        self.assertFalse(saved.is_symlink())
        self.assertNotIn('access_token', json.dumps(self.control.snapshot()))

    def test_duplicate_account_and_symlink_and_public_cache_rejected(self):
        body = dict(action='add_profile', action_id=str(uuid.uuid4()), ref='new', codex_home=str(self.home))
        with self.assertRaises(ValueError): self.control.submit(body)
        (self.home/'auth.json').chmod(0o644)
        with self.assertRaises(ValueError): self.control.submit(body)
        (self.home/'auth.json').unlink()
        source = self.root/'secret.json'; atomic(source, auth('two'))
        (self.home/'auth.json').symlink_to(source)
        with self.assertRaises(OSError): self.control.submit(body)

    def test_reused_request_cannot_change_the_account(self):
        self.control.submit(self.body)
        with self.assertRaises(ValueError):
            self.control.submit(dict(self.body, account_ref='different'))

    def test_real_size_usage_snapshot_is_allowed_without_relaxing_auth_limit(self):
        atomic(self.snapshot, {'accounts':[self.item], 'history':{'padding':'x' * (2 * 1024 * 1024)}})
        self.assertEqual('confirmed', self.control.submit(self.body)['state'])
        oversized = auth('two'); oversized['padding'] = 'x' * (2 * 1024 * 1024)
        atomic(self.home/'auth.json', oversized)
        with self.assertRaises(ValueError):
            self.control.submit(dict(action='add_profile', action_id=str(uuid.uuid4()), ref='big', codex_home=str(self.home)))

    def test_registration_recovers_after_config_commit_failure(self):
        other = self.root/'other'; other.mkdir(); atomic(other/'auth.json', auth('two'))
        body = dict(action='add_profile', action_id=str(uuid.uuid4()), ref='second', codex_home=str(other))
        def fail_config(path, value):
            if path == self.config: raise OSError('simulated interrupted config write')
            return atomic(path, value)
        with patch('cuntrol.usage_control.atomic', side_effect=fail_config):
            with self.assertRaises(OSError): self.control.submit(body)
        self.assertEqual('registered', self.control.submit(body)['state'])
        self.assertEqual(2, len(json.loads(self.config.read_text())['accounts']))

    def test_orphan_registration_cannot_be_claimed_by_a_new_request(self):
        other = self.root/'other'; other.mkdir(); atomic(other/'auth.json', auth('two'))
        body = dict(action='add_profile', action_id=str(uuid.uuid4()), ref='second', codex_home=str(other))
        def fail_config(path, value):
            if path == self.config: raise OSError('simulated interrupted config write')
            return atomic(path, value)
        with patch('cuntrol.usage_control.atomic', side_effect=fail_config):
            with self.assertRaises(OSError): self.control.submit(body)
        with self.assertRaises(ValueError): self.control.submit(dict(body, action_id=str(uuid.uuid4())))
