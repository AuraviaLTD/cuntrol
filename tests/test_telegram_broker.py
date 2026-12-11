import json
import sqlite3
import unittest
from contextlib import closing, contextmanager
from unittest.mock import patch

from cuntrol.telegram_broker import (EnchantBroker, COMPANY, OWNER, PROJECT, parse_action, public_health)
from cuntrol.telegram_groups import ENCHANT_SAAS_CAPABILITIES
from cuntrol.telegram_runtime import BotError
from tests.test_telegram_runtime import RuntimeTests, policy

SHA = 'a' * 40
REQUEST = 'tg-' + 'a' * 32
ISSUE = '11111111-1111-4111-8111-111111111111'


@contextmanager
def database(runtime):
    with closing(runtime._db()) as db:
        with db:
            yield db


class OwnerTransport:
    def __init__(self):
        self.calls = []
        self.issues = {}
        self.comments = []
        self.ambiguous = False

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == '/agents/' + OWNER:
            return dict(id=OWNER, companyId=COMPANY, name='Enchant_Owner', status='idle')
        if path == '/projects/' + PROJECT:
            return dict(id=PROJECT, companyId=COMPANY, name='Enchant')
        if method == 'POST':
            assert path == f'/companies/{COMPANY}/issues'
            value = dict(id=ISSUE, companyId=COMPANY, **body)
            self.issues[ISSUE] = value
            if self.ambiguous:
                raise TimeoutError('accepted but response lost')
            return value
        if path.endswith('/comments'):
            return self.comments
        if path == '/issues/' + ISSUE:
            return self.issues[ISSUE]
        if path.startswith(f'/companies/{COMPANY}/issues?'):
            return list(self.issues.values())
        raise AssertionError(path)


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.transport = OwnerTransport()
        self.broker = EnchantBroker(self.transport)

    def test_fixed_commands_reject_urls_commands_paths_and_other_components(self):
        for text in ('/deploy web latest', '/deploy db ' + SHA, '/health http://127.0.0.1:3100',
                     '/projekt-pr ../foo', '/app-kandidat $(id)', '/dm-status @outsider'):
            self.assertEqual('help', parse_action(text)['kind'])
        self.assertEqual({'kind': 'deploy', 'component': 'web', 'sha': SHA}, parse_action('/deploy web ' + SHA))
        with self.assertRaises(ValueError):
            self.broker.submit(REQUEST, {'kind': 'deploy', 'component': 'web', 'sha': SHA, 'url': 'x'})
        self.assertFalse(self.transport.calls)

    def test_public_network_denies_private_loopback_tailnet_multicast_and_rebinding(self):
        for address in ('127.0.0.1', '10.0.0.3', '100.64.2.3', '169.254.169.254', '::1', 'ff02::1'):
            with self.assertRaises(ValueError):
                public_health('api', resolver=lambda *a, **k: [(0,0,0,'',(address,443))])
        with self.assertRaises(ValueError):
            public_health('http://127.0.0.1')
        captured = []
        class Connection:
            def __init__(self, host, ip): captured.append((host, ip))
            def request(self, *args, **kwargs): captured.append(args)
            def getresponse(self): return type('Response', (), {'status': 302})()
            def close(self): pass
        result = public_health('web', resolver=lambda *a, **k: [(0,0,0,'',('8.8.8.8',443))], connection=Connection)
        self.assertEqual({'target': 'web', 'status': 302}, result)
        self.assertEqual(('enchant.art', '8.8.8.8'), captured[0])
        self.assertEqual(('HEAD', '/'), captured[1])
        public_health('api', resolver=lambda *a, **k: [(0,0,0,'',('8.8.8.8',443))], connection=Connection)
        self.assertEqual(('GET', '/healthz'), captured[3])

    def test_owner_handoff_has_real_consumer_and_requires_exact_owner_receipt(self):
        action = {'kind': 'deploy', 'component': 'api', 'sha': SHA}
        issue = self.broker.submit(REQUEST, action)
        self.assertEqual((PROJECT, OWNER, 'todo'), (issue['projectId'], issue['assigneeAgentId'], issue['status']))
        self.assertIn('--check ' + REQUEST, issue['description'])
        self.assertIn('https://github.com/AuraviaLTD/enchant.art', issue['description'])
        self.assertIn('GitHub repository ID 1244007284', issue['description'])
        self.assertNotIn('wallspell.io', issue['description'])
        self.assertEqual('accepted', self.broker.inspect(ISSUE, REQUEST, action))
        self.transport.issues[ISSUE]['status'] = 'done'
        self.assertEqual('evidence_missing', self.broker.inspect(ISSUE, REQUEST, action))
        receipt = dict(request_id=REQUEST, kind='deploy', sha=SHA, state='verified', evidence={
            'runtime_sha': SHA, 'component': 'api', 'image_digest': 'sha256:' + 'b' * 64, 'public_health': 'passed'})
        self.transport.comments = [dict(authorAgentId='outsider', body=json.dumps(receipt), createdAt='2026')]
        self.assertEqual('evidence_missing', self.broker.inspect(ISSUE, REQUEST, action))
        self.transport.comments[0]['authorAgentId'] = OWNER
        self.assertEqual('verified', self.broker.inspect(ISSUE, REQUEST, action))
        for malformed in (None, [], {}, 12):
            receipt['evidence']['image_digest'] = malformed
            self.transport.comments[0]['body'] = json.dumps(receipt)
            self.assertEqual('evidence_missing', self.broker.inspect(ISSUE, REQUEST, action))

    def test_receipt_urls_allow_only_canonical_and_exact_historical_repository(self):
        for kind, path, key in (('pull_request', '/pull/123', 'url'),
                                ('app_candidate', '/actions/runs/456', 'run_url')):
            action = {'kind': kind, 'sha': SHA}
            extra = {'artifact_sha256': 'b' * 64} if kind == 'app_candidate' else {}
            for repo in ('enchant.art', 'wallspell.io'):
                with self.subTest(kind=kind, repo=repo):
                    self.assertTrue(self.broker._evidence(action, {
                        key: 'https://github.com/AuraviaLTD/' + repo + path, **extra}))
            for base in ('https://github.com/AuraviaLTD/other',
                         'https://github.com/outsider/enchant.art',
                         'https://github.com/AuraviaLTD/enchantXart',
                         'https://github.com/AuraviaLTD/wallspellXio',
                         'https://github.com.evil/AuraviaLTD/enchant.art',
                         'https://github.com@evil/AuraviaLTD/enchant.art',
                         'http://github.com/AuraviaLTD/enchant.art',
                         'https://github.com/AuraviaLTD/enchant.art/../other'):
                with self.subTest(kind=kind, base=base):
                    self.assertFalse(self.broker._evidence(action, {key: base + path, **extra}))
            for suffix in ('?redirect=evil', '#other', '/extra', '\n'):
                self.assertFalse(self.broker._evidence(action, {
                    key: 'https://github.com/AuraviaLTD/enchant.art' + path + suffix, **extra}))


class SaasRuntimeTests(RuntimeTests):
    def setUp(self):
        super().setUp()
        self.transport = OwnerTransport()
        self.runtime.broker = EnchantBroker(self.transport)

    def saas(self):
        saved = self.store.save(policy(capabilities={key: True for key in ENCHANT_SAAS_CAPABILITIES}))
        self.activate(saved)
        self.assertEqual('enchant_saas_brokered', self.store.get(saved['id'])['active_profile'])
        return saved

    # Parent test deliberately exercises a runtime with no broker.
    def test_enchant_requested_rights_require_loaded_broker_without_downgrade(self):
        self.runtime.broker = None
        super().test_enchant_requested_rights_require_loaded_broker_without_downgrade()

    def test_same_owner_id_cannot_hide_unregistered_third_member(self):
        raw = policy()
        raw['members'][0]['telegram_user_id'] = ''
        raw['members'][1]['telegram_user_id'] = '100'
        saved = self.store.save(raw)
        self.activate(saved)
        current = self.store.get(saved['id'])
        self.assertEqual('unbound', current['active_state'])
        self.assertEqual('pending_identity', current['binding_state'])
        self.assertEqual([], current['active_capabilities'])

    def test_receiver_checks_membership_before_queue(self):
        self.saas()
        self.api.members.remove(200)
        self.assertFalse(self.runtime.receive(self.api, self.message()))
        with database(self.runtime) as db:
            self.assertEqual(0, db.execute('SELECT count(*) FROM cuntrol_telegram_jobs').fetchone()[0])

    def test_addressed_help_delivered_once_without_ai_at_yellow(self):
        self.saas()
        self.runtime.capacity_status = self.state / 'capacity.json'
        self.runtime.capacity_status.write_text(json.dumps({'level': 'yellow'}))
        update = self.message(text='/hilfe@cuntrol_bot')
        self.assertTrue(self.runtime.receive(self.api, update))
        self.runtime.receive(self.api, update)  # no second job for the same update
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual([], self.runs)
        while self.runtime.deliver_once(self.api): pass
        answers = [x for x in self.api.sent if '/ask@cuntrol_bot' in x['text']]
        self.assertEqual(1, len(answers))
        with database(self.runtime) as db:
            self.assertEqual([('completed', 'help')], [tuple(r) for r in db.execute(
                'SELECT state,outcome FROM cuntrol_telegram_jobs')])

    def test_owner_outage_does_not_discard_help_or_block_delivery(self):
        self.saas()
        with patch.object(self.runtime.broker, 'ready', side_effect=TimeoutError('owner restarting')):
            self.assertTrue(self.runtime.receive(self.api, self.message(text='/hilfe@cuntrol_bot')))
            self.assertTrue(self.runtime.worker_once(self.api))
            self.assertTrue(self.runtime.deliver_once(self.api))
        self.assertEqual([], self.runs)
        self.assertIn('/ask@cuntrol_bot', self.api.sent[-1]['text'])

    def test_guest_mention_uses_one_guest_response_and_deduplicates_query(self):
        self.saas()
        normal = self.message(text='@cuntrol_bot /hilfe')
        message = normal.pop('message')
        message.update(guest_query_id='guest-test-query')
        message['chat']['title'] = 'Enchant'
        update = {**normal, 'guest_message': message}
        self.assertTrue(self.runtime.receive(self.api, update))
        self.assertTrue(self.runtime.receive(self.api, {**update, 'update_id': 3}))
        self.assertTrue(self.runtime.worker_once(self.api))
        calls = []
        original = self.api.call
        def send(method, params=None, **kwargs):
            if method == 'answerGuestQuery':
                calls.append(params)
                return {'inline_message_id': 'verified-inline-receipt'}
            return original(method, params, **kwargs)
        self.api.call = send
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.assertFalse(self.runtime.deliver_once(self.api))
        self.assertEqual(1, len(calls))
        self.assertEqual([], self.api.sent)
        self.assertEqual('guest-test-query', calls[0]['guest_query_id'])
        self.assertIn('/ask@cuntrol_bot', calls[0]['result']['input_message_content']['message_text'])
        with database(self.runtime) as db:
            self.assertEqual(1, db.execute('SELECT count(*) FROM cuntrol_telegram_jobs').fetchone()[0])
            self.assertIsNone(db.execute('SELECT guest_query_id FROM cuntrol_telegram_jobs').fetchone()[0])
            self.assertEqual(('sent', None, 'verified-inline-receipt'), tuple(db.execute(
                'SELECT state,guest_query_id,inline_message_id FROM cuntrol_telegram_outbox').fetchone()))

    def test_guest_cannot_bind_unknown_chats_or_impersonate_members(self):
        self.saas()
        for change in ('unknown_chat', 'private_scope', 'other_title', 'outsider'):
            update = self.message(text='@cuntrol_bot /hilfe')
            message = update.pop('message')
            message.update(guest_query_id='guest-test-query')
            message['chat']['title'] = 'Enchant'
            if change == 'unknown_chat': message['chat']['id'] = -999
            if change == 'private_scope': message['chat']['type'] = 'private'
            if change == 'other_title': message['chat']['title'] = 'Other'
            if change == 'outsider': message['from']['id'] = 999
            self.assertFalse(self.runtime.receive(self.api, {**update, 'guest_message': message}))
        self.assertEqual([], self.runs)
        self.assertEqual([], self.api.sent)

    def test_memory_pressure_does_not_silence_the_brokered_enchant_group(self):
        # The hand-off to the owner agent starts no model run in this worker.
        # Holding it under host pressure left the group unanswered for days.
        self.saas()
        self.runtime.capacity_status = self.state / 'capacity.json'
        for level, text in [('yellow', '/ask@cuntrol_bot Bitte den Fehler beheben'), ('red', '/hilfe@cuntrol_bot'),
                            ('unknown', '@cuntrol_bot Bitte den Scan-Fehler beheben')]:
            with self.subTest(level=level):
                with database(self.runtime) as db:
                    db.execute('DELETE FROM cuntrol_telegram_jobs')
                if level == 'unknown':
                    self.runtime.capacity_status.unlink()
                else:
                    self.runtime.capacity_status.write_text(json.dumps({'level': level}))
                self.runtime.receive(self.api, self.message(text=text))
                self.assertTrue(self.runtime.worker_once(self.api))
                with database(self.runtime) as db:
                    self.assertNotEqual('queued', db.execute('SELECT state FROM cuntrol_telegram_jobs').fetchone()[0])
        self.assertEqual([], self.runs)

    def test_natural_request_bypasses_local_runner_and_clears_local_text(self):
        self.saas()
        self.runtime.runner = lambda *args: ('failed', '', 'test')
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot Bitte den Scan-Fehler beheben'))
        self.runtime.worker_once(self.api)
        while self.runtime.deliver_once(self.api): pass
        self.assertEqual(1, len(self.api.sent))
        self.assertEqual([], self.runs)
        self.assertIn('project owner', self.api.sent[0]['text'])
        with database(self.runtime) as db:
            self.assertEqual(('', ''), tuple(db.execute('SELECT request,reply FROM cuntrol_telegram_jobs').fetchone()))
            self.assertTrue(all(row[0] == '' for row in db.execute('SELECT text FROM cuntrol_telegram_outbox')))

    def test_dm_requires_prior_contact_and_is_confined_to_sender(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /dm-status'))
        self.runtime.worker_once(self.api)
        self.runtime.deliver_once(self.api)
        self.assertEqual(-100, self.api.sent[-1]['chat_id'])
        self.assertIn('/start', self.api.sent[-1]['text'])
        self.runtime.receive(self.api, dict(update_id=3, message=dict(message_id=3, text='/start',
            **{'from': dict(id=200, is_bot=False)}, chat=dict(id=200, type='private'))))
        self.runtime.receive(self.api, self.message(update=4, text='@cuntrol_bot /dm-status'))
        self.runtime.worker_once(self.api)
        self.runtime.deliver_once(self.api)
        self.assertEqual(200, self.api.sent[-1]['chat_id'])
        self.assertNotIn('reply_parameters', self.api.sent[-1])
        # A tampered recipient is held, not redirected to another group member.
        with database(self.runtime) as db:
            db.execute("UPDATE cuntrol_telegram_outbox SET state='queued',target_id=100,text='x' WHERE id='dm:4'")
        self.runtime.deliver_once(self.api)  # regular group result before tampered row
        self.runtime.deliver_once(self.api)
        self.assertNotIn(100, [row['chat_id'] for row in self.api.sent])

    def test_revision_revocation_blocks_queued_work_and_outbox(self):
        saved = self.saas()
        self.runtime.receive(self.api, self.message())
        self.runtime.worker_once(self.api)
        current = self.store.get(saved['id'])
        self.store.save(current, current['revision'])
        before = len(self.api.sent)
        self.runtime.deliver_once(self.api)
        self.runtime.deliver_once(self.api)
        self.assertEqual(before, len(self.api.sent))
        with database(self.runtime) as db:
            self.assertTrue(all(row[0] == '' for row in db.execute('SELECT text FROM cuntrol_telegram_outbox')))

    def test_membership_revocation_before_delivery(self):
        self.saas()
        self.runtime.receive(self.api, self.message())
        self.runtime.worker_once(self.api)
        self.api.members.remove(200)
        self.runtime.deliver_once(self.api)
        self.assertFalse(self.api.sent)

    def test_ambiguous_send_never_retries(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /hilfe'))
        self.runtime.worker_once(self.api)
        original = self.api.call
        def ambiguous(method, params=None, **kwargs):
            result = original(method, params, **kwargs)
            if method == 'sendMessage': raise TimeoutError()
            return result
        self.api.call = ambiguous
        self.assertFalse(self.runtime.deliver_once(self.api))
        self.runtime.recover()
        self.assertFalse(self.runtime.deliver_once(self.api))
        self.assertEqual(1, len(self.api.sent))

    def test_ambiguous_action_reconciles_without_duplicate_post(self):
        self.saas()
        self.transport.ambiguous = True
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + SHA))
        self.runtime.worker_once(self.api)
        with database(self.runtime) as db:
            self.assertEqual('unknown', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])
            db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
        self.runtime.poll_actions(self.api)
        with database(self.runtime) as db:
            self.assertEqual('accepted', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + SHA))
        self.assertFalse(self.runtime.worker_once(self.api))
        self.assertEqual(1, sum(method == 'POST' for method, *_ in self.transport.calls))

    def test_same_typed_action_with_new_update_is_not_submitted_again(self):
        self.saas()
        for update in (2, 3):
            self.runtime.receive(self.api, self.message(update=update, text='@cuntrol_bot /deploy api ' + SHA))
            self.runtime.worker_once(self.api)
        self.assertEqual(1, sum(method == 'POST' for method, *_ in self.transport.calls))

    def test_recovery_dispatch_and_requested_windows_reconcile_without_submit(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + SHA))
        self.runtime.worker_once(self.api)
        for state in ('dispatching', 'requested'):
            with database(self.runtime) as db:
                db.execute('UPDATE cuntrol_telegram_actions SET state=?,issue_id=NULL,checked=99999999999', (state,))
            self.runtime.recover_worker()
            self.assertTrue(self.runtime.poll_actions(self.api))
            with database(self.runtime) as db:
                self.assertEqual('accepted', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])
        self.assertEqual(1, sum(method == 'POST' for method, *_ in self.transport.calls))

    def test_owner_action_stops_after_policy_revocation(self):
        saved = self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /app-kandidat ' + SHA))
        self.runtime.worker_once(self.api)
        with database(self.runtime) as db:
            identifier = db.execute('SELECT id FROM cuntrol_telegram_actions').fetchone()[0]
            db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
        current = self.store.get(saved['id'])
        self.store.save(current, current['revision'])
        self.assertFalse(self.runtime.authorize_action(self.api, identifier))
        self.runtime.poll_actions(self.api)
        with database(self.runtime) as db:
            self.assertEqual('held', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])

    def test_owner_verified_transition_creates_one_event_and_revalidation_can_revoke(self):
        saved = self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /projekt-pr ' + SHA))
        self.runtime.worker_once(self.api)
        with database(self.runtime) as db:
            row = db.execute('SELECT * FROM cuntrol_telegram_actions').fetchone()
        self.assertTrue(self.runtime.authorize_action(self.api, row['id']))
        self.transport.issues[ISSUE]['status'] = 'done'
        with database(self.runtime) as db: db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
        self.runtime.poll_actions(self.api)
        with database(self.runtime) as db:
            self.assertEqual('evidence_missing', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])
        self.assertFalse(self.runtime.authorize_action(self.api, row['id']))
        self.transport.comments = [dict(authorAgentId=OWNER, createdAt='2026', body=json.dumps(dict(
            request_id=row['id'], kind='pull_request', sha=SHA, state='verified',
            evidence={'url': 'https://github.com/AuraviaLTD/wallspell.io/pull/123'})))]
        for _ in range(2):
            with database(self.runtime) as db: db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
            self.runtime.poll_actions(self.api)
        with database(self.runtime) as db:
            self.assertEqual('verified', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])
            self.assertEqual(1, db.execute("SELECT count(*) FROM cuntrol_telegram_outbox WHERE id LIKE 'action:%:verified'").fetchone()[0])
        self.assertFalse(self.runtime.authorize_action(self.api, row['id']))

    def test_heartbeat_continues_during_work_and_stops_with_worker(self):
        import time
        def stamp():
            with database(self.runtime) as db:
                return float(db.execute("SELECT value FROM cuntrol_telegram_meta WHERE key='last_worker_at'").fetchone()[0])
        with self.runtime.worker_heartbeat(interval=.01):
            first = stamp()
            # Under load the beat thread may be late; wait for it instead of a fixed sleep.
            deadline = time.time() + 5
            while stamp() <= first and time.time() < deadline:
                time.sleep(.01)
            self.assertGreater(stamp(), first)
        last = stamp()
        time.sleep(.03)
        self.assertEqual(last, stamp())

    def test_recovery_is_per_mode_and_cleans_ephemeral_artifacts(self):
        self.saas()
        self.runtime.receive(self.api, self.message())
        with database(self.runtime) as db:
            db.execute("UPDATE cuntrol_telegram_jobs SET state='running'")
        orphan = self.state / 'telegram-run-orphan'; orphan.mkdir()
        (orphan / 'transcript.json').write_text('private prompt')
        self.runtime.recover()  # receiver must not stop a running worker or clear its HOME
        self.assertTrue(orphan.exists())
        with database(self.runtime) as db:
            self.assertEqual('running', db.execute('SELECT state FROM cuntrol_telegram_jobs').fetchone()[0])
        self.runtime.recover_worker()
        self.assertFalse(orphan.exists())
        with database(self.runtime) as db:
            self.assertEqual(('held', ''), tuple(db.execute('SELECT state,request FROM cuntrol_telegram_jobs').fetchone()))

    def test_poisoned_update_advances_once_but_provider_outage_does_not(self):
        self.saas()
        with patch.object(self.runtime, 'receive', side_effect=TypeError('bad update, potentially private')):
            self.runtime.process_update(self.api, self.message(update=12))
        self.assertEqual(13, self.runtime.offset())
        with patch.object(self.runtime, 'receive', side_effect=BotError(0)):
            with self.assertRaises(BotError): self.runtime.process_update(self.api, self.message(update=13))
        self.assertEqual(13, self.runtime.offset())
        with database(self.runtime) as db:
            self.assertNotIn('private', db.execute('SELECT reason FROM cuntrol_telegram_rejections').fetchone()[0])


if __name__ == '__main__':
    unittest.main()
