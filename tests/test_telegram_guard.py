import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cuntrol.telegram_guard import run, snapshot, conversation_health
from cuntrol.telegram_broker import OWNER, COMPANY, PROJECT


class TelegramGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root/'state'
        self.state.mkdir()
        self.records = self.root/'records'
        self.config = self.root/'config.json'
        self.config.write_text(json.dumps({'telegram': {'token_file': '/unused'}}))
        self.capacity = self.root/'capacity.json'
        self.capacity.write_text('{"level":"green"}')
        self.now = time.time()
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute('CREATE TABLE cuntrol_telegram_meta (key TEXT PRIMARY KEY,value TEXT)')
            db.execute('CREATE TABLE cuntrol_telegram_jobs (group_id TEXT,state TEXT,created REAL)')
            db.execute('CREATE TABLE cuntrol_telegram_outbox (group_id TEXT,state TEXT,created REAL,id TEXT)')
            db.execute('CREATE TABLE cuntrol_telegram_actions (id TEXT,group_id TEXT,revision INTEGER,chat_id INTEGER,sender_id INTEGER,message_id INTEGER,action TEXT,state TEXT,issue_id TEXT,created REAL)')
            db.execute('CREATE TABLE telegram_groups (id TEXT PRIMARY KEY,body TEXT,revision INTEGER DEFAULT 10)')
            db.execute('INSERT INTO telegram_groups(id,body) VALUES (?,?)',
                       ('182296d9-522a-4443-8f78-b3116a00e70f', json.dumps({
                           'active_state': 'active', 'active_profile': 'enchant_saas_brokered',
                           'project_allowlist': ['enchant.art'],
                           'telegram_chat_id': -1004324917222, 'binding_state': 'verified'})))
            db.execute('ALTER TABLE cuntrol_telegram_jobs ADD COLUMN started REAL')
            db.executemany('INSERT INTO cuntrol_telegram_meta VALUES (?,?)',
                           [('last_poll_at', str(self.now)), ('last_worker_at', str(self.now))])

    def tearDown(self):
        self.tmp.cleanup()

    @patch('cuntrol.telegram_guard.provider_check', return_value=None)
    @patch('cuntrol.telegram_guard.service_state', return_value=True)
    def test_healthy_check_does_not_create_noise(self, *_):
        self.assertEqual([], run(self.config, self.state, self.records, self.capacity, self.now))
        self.assertFalse((self.records/'enchant-telegram-health.json').exists())

    @patch('cuntrol.telegram_guard.subprocess.run')
    @patch('cuntrol.telegram_guard.provider_check', return_value=None)
    @patch('cuntrol.telegram_guard.service_state')
    def test_system_worker_prevents_duplicate_user_worker(self, service, _provider, process):
        service.side_effect = lambda unit, *, user=True: True
        self.assertEqual([], run(self.config, self.state, self.records, self.capacity, self.now))
        process.assert_not_called()

    @patch('cuntrol.telegram_guard.provider_check', return_value=None)
    @patch('cuntrol.telegram_guard.service_state', return_value=True)
    def test_stale_worker_and_uncertain_send_do_not_request_owner(self, *_):
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute("UPDATE cuntrol_telegram_meta SET value=? WHERE key='last_worker_at'",
                       (str(self.now-300),))
            db.execute('INSERT INTO cuntrol_telegram_outbox(group_id,state,created) VALUES (?,?,?)',
                       ('182296d9-522a-4443-8f78-b3116a00e70f', 'send_unknown', self.now-500))
        issues = run(self.config, self.state, self.records, self.capacity, self.now)
        self.assertEqual(2, len(issues))
        card = json.loads((self.records/'enchant-telegram-health.json').read_text())
        self.assertEqual('In Progress', card['status'])
        self.assertFalse(card['needs_owner'])
        self.assertEqual('private', card['visibility'])
        self.assertIn('kein automatischer Wiederholversand', card['outcome'])

    @patch('cuntrol.telegram_guard.provider_check', return_value='Bot ist nicht mehr Mitglied der Enchant-Gruppe.')
    @patch('cuntrol.telegram_guard.service_state', return_value=True)
    def test_removed_bot_requests_owner_action(self, *_):
        run(self.config, self.state, self.records, self.capacity, self.now)
        card = json.loads((self.records/'enchant-telegram-health.json').read_text())
        self.assertEqual('BLOCKER', card['status'])
        self.assertTrue(card['needs_owner'])

    @patch('cuntrol.telegram_guard.provider_check', return_value=None)
    @patch('cuntrol.telegram_guard.service_state', return_value=True)
    def test_recovery_closes_existing_blocker_once(self, *_):
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute("UPDATE cuntrol_telegram_meta SET value=? WHERE key='last_poll_at'",
                       (str(self.now-300),))
        run(self.config, self.state, self.records, self.capacity, self.now)
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute("UPDATE cuntrol_telegram_meta SET value=? WHERE key='last_poll_at'",
                       (str(self.now),))
        self.assertEqual([], run(self.config, self.state, self.records, self.capacity, self.now))
        path = self.records/'enchant-telegram-health.json'
        self.assertEqual('Done', json.loads(path.read_text())['status'])
        mtime = path.stat().st_mtime_ns
        self.assertEqual([], run(self.config, self.state, self.records, self.capacity, self.now+1))
        self.assertEqual(mtime, path.stat().st_mtime_ns)

    @patch('cuntrol.telegram_guard.subprocess.run')
    @patch('cuntrol.telegram_guard.provider_check', return_value=None)
    @patch('cuntrol.telegram_guard.service_state')
    def test_active_user_worker_is_retained_even_when_system_manager_exists(self, service, _provider, process):
        service.side_effect = lambda unit, *, user=True: user
        self.assertEqual([], run(self.config, self.state, self.records, self.capacity, self.now))
        process.assert_not_called()

    def recovery(self, metadata, *, metadata_status=0, start_status=0, metadata_error=None):
        from subprocess import CompletedProcess
        def execute(args, **kwargs):
            if 'show' in args:
                if metadata_error:
                    raise metadata_error
                return CompletedProcess(args, metadata_status, metadata, '')
            return CompletedProcess(args, start_status, '', '')
        with patch('cuntrol.telegram_guard.subprocess.run', side_effect=execute) as process, \
                patch('cuntrol.telegram_guard.provider_check', return_value=None), \
                patch('cuntrol.telegram_guard.service_state', side_effect=lambda unit, *, user=True: unit.endswith('receiver.service')):
            issues = run(self.config, self.state, self.records, self.capacity, self.now)
        self.assertIn('Enchant-Gruppen-Worker läuft nicht unter systemd.', issues)
        return [call.args[0] for call in process.call_args_list if 'start' in call.args[0]]

    def test_installed_inactive_system_worker_recovers_in_system_manager(self):
        self.assertEqual([['systemctl', '--no-ask-password', 'start', 'cuntrol-telegram-worker.service']],
            self.recovery('LoadState=loaded\nFragmentPath=/etc/systemd/system/cuntrol-telegram-worker.service\n'))

    def test_denied_system_start_never_falls_back_to_user_manager(self):
        for status in (1, 4):
            self.assertEqual([['systemctl', '--no-ask-password', 'start', 'cuntrol-telegram-worker.service']],
                self.recovery('LoadState=loaded\nFragmentPath=/etc/systemd/system/cuntrol-telegram-worker.service\n', start_status=status))

    def test_masked_or_broken_installed_system_unit_never_chooses_user_manager(self):
        for metadata in ('LoadState=masked\nFragmentPath=/dev/null\n',
                         'LoadState=error\nFragmentPath=/etc/systemd/system/cuntrol-telegram-worker.service\n'):
            self.assertEqual([['systemctl', '--no-ask-password', 'start', 'cuntrol-telegram-worker.service']],
                self.recovery(metadata, start_status=1))

    def test_hosts_without_system_unit_keep_existing_user_manager_recovery(self):
        self.assertEqual([['systemctl', '--user', 'start', 'cuntrol-telegram-worker.service']],
            self.recovery('LoadState=not-found\nFragmentPath=\n'))

    def test_ambiguous_or_failed_manager_lookup_never_guesses_user_manager(self):
        import subprocess
        self.assertEqual([], self.recovery('', metadata_status=1))
        self.assertEqual([], self.recovery('LoadState=unknown\nFragmentPath=\n'))
        self.assertEqual([], self.recovery('', metadata_error=OSError('lookup unavailable')))
        self.assertEqual([], self.recovery('', metadata_error=subprocess.TimeoutExpired('systemctl', 8)))

    @patch('cuntrol.telegram_guard.subprocess.run')
    @patch('cuntrol.telegram_guard.provider_check', return_value=None)
    @patch('cuntrol.telegram_guard.service_state')
    def test_capacity_hold_prevents_manager_lookup_and_worker_start(self, service, _provider, process):
        service.side_effect = lambda unit, *, user=True: unit.endswith('receiver.service')
        for level in ('yellow', 'red'):
            self.capacity.write_text(json.dumps({'level': level}))
            run(self.config, self.state, self.records, self.capacity, self.now)
        process.assert_not_called()

    def pending(self, request='tg-test-request', group='182296d9-522a-4443-8f78-b3116a00e70f', age=3600):
        action = {'kind': 'conversation', 'session': 'tgs-'+'a'*32, 'sender': 6701582046, 'message': 33}
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute('INSERT INTO cuntrol_telegram_actions VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (request,group,10,-1004324917222,6701582046,33,json.dumps(action),'running','11111111-1111-4111-8111-111111111111',self.now-age))
        return action

    def broker(self, status='error', active=None, replies=None):
        class Fake:
            def __init__(inner): inner.calls = []
            def _scope(inner, issue):
                return issue['companyId'] == COMPANY and issue['projectId'] == PROJECT and issue['assigneeAgentId'] == OWNER
            def transport(inner, method, path):
                self.assertEqual('GET', method)
                inner.calls.append(path)
                if path == '/agents/'+OWNER: return {'id': OWNER, 'status': status}
                if path.endswith('/comments'): return replies or []
                return {'id':'11111111-1111-4111-8111-111111111111','companyId':COMPANY,'projectId':PROJECT,'assigneeAgentId':OWNER,
                        'title':'Enchant ['+'tgs-'+'a'*32+']','status':'in_progress','executionRunId':active}
        return Fake()

    def answer(self, state='completed', author=OWNER, text='Antwort', request='tg-test-request'):
        return {'id':'reply-1','createdAt':'2026-10-26T00:00:00Z','authorAgentId':author,
                'body':json.dumps({'request_id':request,'kind':'conversation','state':state,'text':text,'files':[]})}

    def delivered(self, request='tg-test-request', state='sent', suffix='0'):
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute('INSERT INTO cuntrol_telegram_outbox VALUES (?,?,?,?)',
                       ('182296d9-522a-4443-8f78-b3116a00e70f',state,self.now-300,'conversation:'+request+':reply-1:'+suffix))

    def test_acknowledged_jobs_do_not_hide_owner_error_and_unanswered_requests(self):
        self.pending()
        self.pending('tg-second-request')
        broker = self.broker()
        issues = conversation_health(self.state/'telegram-groups.sqlite3',self.now,broker)
        self.assertEqual(1,len(issues))
        self.assertIn('2 Enchant-Anfrage(n)',issues[0])
        self.assertIn('Antwortdienst meldet einen Fehler',issues[0])
        self.assertNotIn('6701582046',str(issues))
        self.assertNotIn('tg-test-request',str(issues))
        self.assertEqual(3,len(broker.calls))

    def test_real_active_run_has_bounded_response_window(self):
        self.pending(age=300)
        self.assertEqual([],conversation_health(self.state/'telegram-groups.sqlite3',self.now,self.broker('running','active-run')))
        self.assertTrue(conversation_health(self.state/'telegram-groups.sqlite3',self.now+1600,self.broker('running','active-run')))

    def test_label_in_progress_without_execution_is_not_an_answer(self):
        self.pending(age=300)
        self.assertTrue(conversation_health(self.state/'telegram-groups.sqlite3',self.now,self.broker('idle')))

    def test_verified_answer_needs_all_confirmed_delivery_chunks(self):
        self.pending()
        broker=self.broker(replies=[self.answer(text='a'*3600)])
        self.delivered()
        issues=conversation_health(self.state/'telegram-groups.sqlite3',self.now,broker)
        self.assertIn('ohne bestätigte Telegram-Zustellung',str(issues))
        self.delivered(suffix='1')
        self.assertEqual([],conversation_health(self.state/'telegram-groups.sqlite3',self.now,broker))

    def test_waiting_question_delivered_to_user_is_not_an_unanswered_request(self):
        self.pending()
        self.delivered()
        self.assertEqual([],conversation_health(self.state/'telegram-groups.sqlite3',self.now,self.broker(replies=[self.answer('waiting')])) )

    def test_wrong_author_and_plain_internal_error_are_not_owner_answers(self):
        self.pending()
        self.delivered()
        for replies in [[self.answer(author='another-agent')],[{'id':'reply-1','authorAgentId':OWNER,'body':'Internal error'}]]:
            self.assertIn('ohne bestätigte Antwort',str(conversation_health(self.state/'telegram-groups.sqlite3',self.now,self.broker(replies=replies))))

    def test_ambiguous_delivery_is_reported_but_never_resent(self):
        self.pending()
        self.delivered(state='send_unknown')
        broker=self.broker(replies=[self.answer()])
        self.assertIn('kein automatischer Wiederholversand',str(conversation_health(self.state/'telegram-groups.sqlite3',self.now,broker)))
        self.assertTrue(all(path.startswith(('/agents/','/issues/')) for path in broker.calls))
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            self.assertEqual('send_unknown',db.execute('SELECT state FROM cuntrol_telegram_outbox').fetchone()[0])

    def test_stale_running_progress_cannot_hide_missing_execution(self):
        self.pending()
        self.delivered()
        answer=self.answer('running')
        from datetime import datetime, timezone
        answer['createdAt']=datetime.fromtimestamp(self.now-3600,timezone.utc).isoformat()
        issues=conversation_health(self.state/'telegram-groups.sqlite3',self.now,self.broker('idle',replies=[answer]))
        self.assertIn('ohne bestätigte Antwort',str(issues))

    def test_conflicting_persistent_owner_issues_fail_closed_without_api_reads(self):
        self.pending()
        self.pending('tg-conflict')
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute("UPDATE cuntrol_telegram_actions SET issue_id=? WHERE id=?",('22222222-2222-4222-8222-222222222222','tg-conflict'))
        broker=self.broker()
        self.assertIn('nicht eindeutig',str(conversation_health(self.state/'telegram-groups.sqlite3',self.now,broker)))
        self.assertEqual([],broker.calls)

    def test_other_group_does_not_query_owner_or_include_its_messages(self):
        self.pending(group='foreign-group')
        broker=self.broker()
        self.assertEqual([],conversation_health(self.state/'telegram-groups.sqlite3',self.now,broker))
        self.assertEqual([],broker.calls)

    def test_broker_failure_creates_private_nonrepeating_alert_and_recovery_clears_it(self):
        self.pending()
        with patch('cuntrol.telegram_guard.provider_check',return_value=None), patch('cuntrol.telegram_guard.service_state',return_value=True), patch('cuntrol.telegram_broker.EnchantBroker') as constructor:
            constructor.return_value.transport.side_effect=OSError('private-error-canary')
            issues=run(self.config,self.state,self.records,self.capacity,self.now)
            self.assertTrue(issues)
            path=self.records/'enchant-telegram-health.json'
            card=json.loads(path.read_text());self.assertEqual('private',card['visibility']);self.assertNotIn('private-error-canary',path.read_text())
            mtime=path.stat().st_mtime_ns
            run(self.config,self.state,self.records,self.capacity,self.now+1)
            self.assertEqual(mtime,path.stat().st_mtime_ns)
            constructor.return_value=self.broker(replies=[self.answer()])
            self.delivered()
            self.assertEqual([],run(self.config,self.state,self.records,self.capacity,self.now+2))
            self.assertEqual('Done',json.loads(path.read_text())['status'])


if __name__ == '__main__':
    unittest.main()
