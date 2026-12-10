import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cuntrol.telegram_guard import run

GROUP = '182296d9-522a-4443-8f78-b3116a00e70f'


class TelegramGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root/'state'
        self.state.mkdir()
        self.records = self.root/'records'
        self.config = self.root/'config.json'
        self.repo = self.root/'enchant.art'
        (self.repo/'.git').mkdir(parents=True)
        self.configure()
        self.capacity = self.root/'capacity.json'
        self.capacity.write_text('{"level":"green"}')
        self.now = time.time()
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute('CREATE TABLE cuntrol_telegram_meta (key TEXT PRIMARY KEY,value TEXT)')
            db.execute('CREATE TABLE cuntrol_telegram_jobs (update_id INTEGER PRIMARY KEY,group_id TEXT,state TEXT,created REAL,started REAL,finished REAL,outcome TEXT)')
            db.execute('CREATE TABLE cuntrol_telegram_outbox (group_id TEXT,state TEXT,created REAL,id TEXT,progress_stage TEXT)')
            db.execute('CREATE TABLE telegram_groups (id TEXT PRIMARY KEY,body TEXT,revision INTEGER DEFAULT 10)')
            db.execute('INSERT INTO telegram_groups(id,body) VALUES (?,?)',
                       (GROUP, json.dumps({'name': 'Enchant',
                           'active_state': 'active', 'active_profile': 'enchant_saas_brokered',
                           'project_allowlist': ['enchant.art'],
                           'telegram_chat_id': -1004324917222, 'binding_state': 'verified'})))
            db.executemany('INSERT INTO cuntrol_telegram_meta VALUES (?,?)',
                           [('last_poll_at', str(self.now)), ('last_worker_at', str(self.now))])

    def tearDown(self):
        self.tmp.cleanup()

    @patch('cuntrol.telegram_guard.provider_check', return_value=(None, []))
    @patch('cuntrol.telegram_guard.service_state', return_value=True)
    def test_healthy_check_does_not_create_noise(self, *_):
        self.assertEqual([], run(self.config, self.state, self.records, self.capacity, self.now))
        self.assertFalse((self.records/'enchant-telegram-health.json').exists())

    @patch('cuntrol.telegram_guard.subprocess.run')
    @patch('cuntrol.telegram_guard.provider_check', return_value=(None, []))
    @patch('cuntrol.telegram_guard.service_state')
    def test_system_worker_prevents_duplicate_user_worker(self, service, _provider, process):
        service.side_effect = lambda unit, *, user=True: True
        self.assertEqual([], run(self.config, self.state, self.records, self.capacity, self.now))
        process.assert_not_called()

    @patch('cuntrol.telegram_guard.provider_check', return_value=(None, []))
    @patch('cuntrol.telegram_guard.service_state', return_value=True)
    def test_stale_worker_and_uncertain_send_do_not_request_owner(self, *_):
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute("UPDATE cuntrol_telegram_meta SET value=? WHERE key='last_worker_at'",
                       (str(self.now-300),))
            db.execute('INSERT INTO cuntrol_telegram_outbox(group_id,state,created) VALUES (?,?,?)',
                       (GROUP, 'send_unknown', self.now-500))
        issues = run(self.config, self.state, self.records, self.capacity, self.now)
        self.assertEqual(2, len(issues))
        card = json.loads((self.records/'enchant-telegram-health.json').read_text())
        self.assertEqual('In Progress', card['status'])
        self.assertFalse(card['needs_owner'])
        self.assertEqual('private', card['visibility'])
        self.assertIn('1 Nachricht(en) ohne bestätigte Zustellung', card['outcome'])

    @patch('cuntrol.telegram_guard.provider_check', return_value=(None, ['Enchant']))
    @patch('cuntrol.telegram_guard.service_state', return_value=True)
    def test_removed_bot_requests_owner_action(self, *_):
        run(self.config, self.state, self.records, self.capacity, self.now)
        card = json.loads((self.records/'enchant-telegram-health.json').read_text())
        self.assertEqual('BLOCKER', card['status'])
        self.assertTrue(card['needs_owner'])

    @patch('cuntrol.telegram_guard.provider_check', return_value=(None, []))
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
    @patch('cuntrol.telegram_guard.provider_check', return_value=(None, []))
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
                patch('cuntrol.telegram_guard.provider_check', return_value=(None, [])), \
                patch('cuntrol.telegram_guard.service_state', side_effect=lambda unit, *, user=True: unit.endswith('receiver.service')):
            issues = run(self.config, self.state, self.records, self.capacity, self.now)
        self.assertIn('Telegram-Gruppen-Worker läuft nicht unter systemd.', issues)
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
    @patch('cuntrol.telegram_guard.provider_check', return_value=(None, []))
    @patch('cuntrol.telegram_guard.service_state')
    def test_capacity_hold_prevents_manager_lookup_and_worker_start(self, service, _provider, process):
        service.side_effect = lambda unit, *, user=True: unit.endswith('receiver.service')
        for level in ('yellow', 'red'):
            self.capacity.write_text(json.dumps({'level': level}))
            run(self.config, self.state, self.records, self.capacity, self.now)
        process.assert_not_called()

    def configure(self, *bridges):
        self.config.write_text(json.dumps({'telegram': {'token_file': '/unused', 'claude_session_bridges': [
            {'group_id': GROUP, 'repo': str(self.repo), 'binary': '/bin/true'}] if not bridges else list(bridges)}}))

    def job(self, state, age, outcome=None, **columns):
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            return db.execute('INSERT INTO cuntrol_telegram_jobs(group_id,state,created,started,finished,outcome) '
                              'VALUES(?,?,?,?,?,?)', (GROUP, state, self.now-age, self.now-age, self.now-age, outcome)).lastrowid

    def check(self):
        with patch('cuntrol.telegram_guard.provider_check', return_value=(None, [])), \
                patch('cuntrol.telegram_guard.service_state', return_value=True):
            return ' '.join(run(self.config, self.state, self.records, self.capacity, self.now))

    def group(self, **changes):
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            body = json.loads(db.execute('SELECT body FROM telegram_groups').fetchone()[0])
            db.execute('UPDATE telegram_groups SET body=?', (json.dumps({**body, **changes}),))

    def test_unanswered_last_message_is_a_fault_until_one_is_answered(self):
        # 10 December 2026: two messages failed and the guard still said healthy.
        self.job('held', 600, 'codex_unmatched')
        self.assertIn('Gruppe „Enchant“ letzte Nachricht blieb ohne Antwort', self.check())
        answered = self.job('completed', 60, 'codex_answered')
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:  # the time counts, not the id
            db.execute('UPDATE cuntrol_telegram_jobs SET update_id=-5 WHERE update_id=?', (answered,))
        self.assertEqual('', self.check())

    def test_long_wait_for_claude_is_told_a_short_one_is_not(self):
        job = self.job('codex_pending', 600, 'codex_delivered')
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute('INSERT INTO cuntrol_telegram_outbox VALUES(?,?,?,?,?)',
                       (GROUP, 'sent', self.now-600, 'progress:' + str(job), 'waiting'))
        self.job('queued', 500)  # waits behind the running session
        self.assertEqual('', self.check())
        self.now += 1800
        with sqlite3.connect(self.state/'telegram-groups.sqlite3') as db:
            db.execute('UPDATE cuntrol_telegram_meta SET value=?', (str(self.now),))
        self.assertIn('wartet seit über 30 Minuten auf Claude', self.check())

    def test_group_without_anybody_to_answer_is_a_fault(self):
        (self.repo/'.git').rmdir()
        self.assertIn('hat niemanden, der antwortet', self.check())
        # Without a session the project owner answers; a paused one does not.
        self.configure({'group_id': '00000000-0000-0000-0000-000000000001', 'repo': str(self.repo), 'binary': '/bin/true'})
        with patch('cuntrol.telegram_broker.EnchantBroker.ready', side_effect=ValueError('Projektverantwortlicher ist nicht bereit.')):
            self.assertIn('hat niemanden, der antwortet: Projektverantwortlicher', self.check())
        with patch('cuntrol.telegram_broker.EnchantBroker.ready', return_value=True):
            self.assertEqual('', self.check())

    def test_held_group_asks_the_owner_to_connect_it_again(self):
        self.group(active_state='held', binding_state='needs_reverify', hold_reason='Die Mitgliederzahl stimmt nicht.')
        self.assertIn('ist nicht mehr verbunden: Die Mitgliederzahl', self.check())
        card = json.loads((self.records/'enchant-telegram-health.json').read_text())
        self.assertTrue(card['needs_owner'])
        self.assertIn('„Enchant“ im Cockpit unter Telegram neu verbinden', card['waiting_on'])

    def test_draft_without_a_chat_is_not_checked(self):
        self.group(active_state='unbound', binding_state='draft', telegram_chat_id=None)
        self.assertEqual('', self.check())


if __name__ == '__main__':
    unittest.main()
