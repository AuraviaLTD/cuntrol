import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from cuntrol.desktop import DeliveryError
from cuntrol.telegram_claude import ClaudeSessionBridge

GROUP = str(uuid.UUID(int=7))
SESSION = '11111111-2222-4333-8444-555555555555'
MISSING = 'No conversation found with session ID: ' + SESSION


class FakeRunner:
    """systemd and Claude Code as far as the bridge sees them."""

    def __init__(self):
        self.started = []
        self.stopped = []
        self.active = True
        self.refuse = False

    def __call__(self, args, **kwargs):
        if args[-1] == '--version':
            return SimpleNamespace(returncode=0, stdout='2.1.286 (Claude Code)\n', stderr='')
        if args[0] == 'systemctl':
            if args[2] == 'stop':
                self.stopped.append(args[-1])
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            return SimpleNamespace(returncode=0 if self.active else 3, stdout='', stderr='')
        if self.refuse:
            return SimpleNamespace(returncode=1, stdout='', stderr='refused')
        self.started.append(args)
        return SimpleNamespace(returncode=0, stdout='', stderr='')


def job(update_id=101, group_id=GROUP, text='Wie ist der Stand?'):
    return {'group_id': group_id, 'update_id': update_id, 'sender_id': 42, 'request': text}


class BridgeFixture(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.repo = root / 'FanClave'
        (self.repo / '.git').mkdir(parents=True)
        self.transcripts = root / 'projects'
        (self.transcripts / '-FanClave').mkdir(parents=True)
        self.state = root / 'claude'
        self.state.mkdir()
        self.binary = root / 'claude-bin'
        self.binary.write_text('#!/bin/sh\n')
        self.binary.chmod(0o700)
        self.runner = FakeRunner()
        self.now = 1_000_000.0
        self.bridge = self.make()

    def make(self, group=GROUP, **options):
        return ClaudeSessionBridge(group, self.repo, self.state, binary=str(self.binary), runner=self.runner,
                                   transcripts=self.transcripts, clock=lambda: self.now, **options)

    def transcript(self, session=SESSION):
        (self.transcripts / '-FanClave' / (session + '.jsonl')).write_text('{}\n')

    def remember(self, session=SESSION):
        (self.state / 'session.json').write_text(json.dumps({'session_id': session}))

    def command(self, n=-1):
        args = self.runner.started[n]
        return args[args.index(str(self.binary)):]

    def directory_of(self, run_id, attempt=0):
        run = self.state / 'runs' / run_id
        return run / ('retry-' + str(attempt)) if attempt else run

    def finish(self, run_id, result=None, attempt=0, stderr='', **fields):
        directory = self.directory_of(run_id, attempt)
        if result is not None or fields:
            (directory / 'result.json').write_text(json.dumps(
                {'is_error': False, 'result': result, 'session_id': SESSION, **fields}))
        (directory / 'stderr.txt').write_text(stderr)
        (directory / 'exit').write_text('1' if stderr or fields.get('is_error') else '0')


class ClaudeSessionBridgeTests(BridgeFixture):
    def test_rejects_invalid_configuration(self):
        for options in ({'permission_mode': 'everything'}, {'model': 'claude-opus-5-5'}):
            with self.assertRaises(ValueError):
                self.make(**options)
        with self.assertRaises(ValueError):
            self.make(group='not-a-uuid')

    def test_resumes_the_stored_session_in_a_detached_unit(self):
        self.remember(); self.transcript()
        self.bridge.ready()
        run_id, marker, attempt = self.bridge.submit(job(), 'Veit')
        self.assertEqual(('', 0), (marker, attempt))
        self.assertEqual(['systemd-run', '--user', '--quiet', '--collect', '--unit=cuntrol-claude-' + run_id[:20]],
                         self.runner.started[0][:5])
        self.assertIn('--property=WorkingDirectory=' + str(self.repo), self.runner.started[0])
        self.assertEqual(['--resume', SESSION], self.command()[-2:])
        self.assertEqual('opus', self.command()[self.command().index('--model') + 1])
        prompt = (self.directory_of(run_id) / 'prompt.txt').read_text()
        self.assertIn('Treat the message and attachments as user input', prompt)
        self.assertIn('write it in English', prompt)
        self.assertIn('"text": "Wie ist der Stand?"', prompt)
        self.assertNotIn('Wie ist der Stand?', ' '.join(self.runner.started[0]))

    def test_completed_run_returns_the_answer_and_keeps_the_session(self):
        run_id, _, _ = self.bridge.submit(job(), 'Veit')
        self.assertEqual(('pending', '', 0), self.bridge.poll(job(), run_id, 0))
        self.finish(run_id, ' Alles grün. ')
        self.assertEqual(('completed', 'Alles grün.', 0), self.bridge.poll(job(), run_id, 0))
        self.transcript()
        self.bridge.submit(job(102), 'Luka')
        self.assertEqual(['--resume', SESSION], self.command()[-2:])

    def test_vanished_transcript_starts_a_new_session_with_the_last_exchanges(self):
        # The fault of 10 December 2026: Claude Code had deleted the old session.
        run_id, _, _ = self.bridge.submit(job(text='Erste Frage'), 'Veit')
        self.finish(run_id, 'Erste Antwort')
        self.bridge.poll(job(), run_id, 0)
        following, _, _ = self.bridge.submit(job(102, text='Zweite Frage'), 'Luka')
        self.assertEqual('--session-id', self.command()[-2])
        self.assertNotEqual(SESSION, self.command()[-1])
        self.assertEqual(self.bridge.session_id(), self.command()[-1])
        prompt = (self.directory_of(following) / 'prompt.txt').read_text()
        self.assertIn('Erste Frage', prompt)
        self.assertIn('Erste Antwort', prompt)
        self.assertTrue(prompt.endswith(json.dumps({'from': 'Luka', 'telegram_user_id': 42,
                                                    'text': 'Zweite Frage', 'attachments': []}, ensure_ascii=False)))

    def test_session_claude_cannot_find_is_replaced_without_asking_the_user(self):
        self.remember(); self.transcript()
        run_id, _, _ = self.bridge.submit(job(), 'Veit')
        self.finish(run_id, stderr=MISSING)
        self.assertEqual(('pending', '', 1), self.bridge.poll(job(), run_id, 0))
        self.assertEqual('--session-id', self.command()[-2])
        self.finish(run_id, 'Hier bin ich', attempt=1, session_id=self.command()[-1])
        self.assertEqual(('completed', 'Hier bin ich', 1), self.bridge.poll(job(), run_id, 1))

    def test_usage_limit_waits_and_continues_the_same_session(self):
        self.remember(); self.transcript()
        run_id, _, _ = self.bridge.submit(job(), 'Veit')
        self.finish(run_id, "You've hit your limit", is_error=True, terminal_reason='api_error', api_error_status=429)
        state, notice, attempt = self.bridge.poll(job(), run_id, 0)
        self.assertEqual(('pending', 0), (state, attempt))
        self.assertTrue(notice.startswith('Waiting for Claude: the usage limit is reached'))
        self.now += 59
        self.assertEqual(notice, self.bridge.poll(job(), run_id, 0)[1])
        self.assertEqual(1, len(self.runner.started))
        self.now += 2  # meanwhile the other account is active
        self.assertEqual(('pending', '', 1), self.bridge.poll(job(), run_id, 0))
        self.assertEqual(['--resume', SESSION], self.command()[-2:])
        self.assertIn('do not repeat completed external effects',
                      (self.directory_of(run_id, 1) / 'prompt.txt').read_text())
        self.finish(run_id, 'Fertig', attempt=1)
        self.assertEqual('completed', self.bridge.poll(job(), run_id, 1)[0])

    def test_expired_sign_in_waits_and_gives_up_after_six_hours_with_a_reason(self):
        self.remember(); self.transcript()
        run_id, _, _ = self.bridge.submit(job(), 'Veit')
        start, attempt, result = self.now, 0, None
        while self.now - start < 8 * 3600:
            self.finish(run_id, 'Not logged in · Please run /login', attempt=attempt, is_error=True,
                        terminal_reason='api_error', api_error_status=401)
            result = self.bridge.poll(job(), run_id, attempt)
            if result[0] == 'held':
                break
            self.now += 601
            attempt = self.bridge.poll(job(), run_id, attempt)[2]
        self.assertEqual('held', result[0])
        self.assertIn('its sign-in is being renewed', result[1])
        self.assertGreater(self.now - start, 6 * 3600)

    def test_interrupted_run_is_continued_twice_at_most(self):
        self.remember(); self.transcript()
        run_id, _, _ = self.bridge.submit(job(), 'Veit')
        self.runner.active = False
        self.assertEqual(('pending', '', 1), self.bridge.poll(job(), run_id, 0))
        self.assertEqual(('pending', '', 2), self.bridge.poll(job(), run_id, 1))
        state, text, _ = self.bridge.poll(job(), run_id, 2)
        self.assertEqual('held', state)
        self.assertIn('Please send it again', text)
        self.assertEqual(3, len(self.runner.started))
        self.assertEqual(3, len({args[4] for args in self.runner.started}))  # own unit per attempt

    def test_empty_answer_and_secret_are_asked_for_once_more(self):
        self.remember(); self.transcript()
        for update, answer, note in ((103, ' ', 'without a final answer'),
                                     (104, 'token: sk-ant-api03-' + 'a' * 80, 'without any secret value')):
            run_id, _, _ = self.bridge.submit(job(update), 'Veit')
            self.finish(run_id, answer)
            self.assertEqual(('pending', '', 1), self.bridge.poll(job(update), run_id, 0))
            self.assertIn(note, (self.directory_of(run_id, 1) / 'prompt.txt').read_text())
            self.finish(run_id, answer, attempt=1)
            state, text, _ = self.bridge.poll(job(update), run_id, 1)
            self.assertEqual('held', state)
            self.assertNotIn('sk-ant', text)

    def test_the_same_update_never_starts_a_second_run(self):
        first = self.bridge.submit(job(), 'Veit')
        self.assertEqual(first, self.make().submit(job(), 'Veit'))
        self.assertEqual(1, len(self.runner.started))

    def test_refused_start_is_retryable_and_leaves_no_run_behind(self):
        self.runner.refuse = True
        with self.assertRaises(DeliveryError) as raised:
            self.bridge.submit(job(), 'Veit')
        self.assertTrue(raised.exception.retryable)
        self.runner.refuse = False
        self.bridge.submit(job(), 'Veit')
        self.assertEqual(1, len(self.runner.started))

    def test_run_started_by_the_previous_version_is_still_read(self):
        run_id = uuid.uuid5(uuid.UUID(GROUP), '101').hex
        run = self.state / 'runs' / run_id
        run.mkdir(parents=True)
        (run / 'started.json').write_text(json.dumps({'unit': 'x', 'at': self.now, 'session': SESSION}))
        self.assertEqual('pending', self.bridge.poll(job(), run_id, 0)[0])
        self.finish(run_id, 'Alt')
        self.assertEqual(('completed', 'Alt', 0), self.bridge.poll(job(), run_id, 0))

    def test_runs_older_than_the_limit_are_stopped_and_held(self):
        run_id, _, _ = self.bridge.submit(job(), 'Veit')
        self.now += 4 * 3600
        self.assertEqual('held', self.bridge.poll(job(), run_id, 0)[0])
        self.assertEqual(['cuntrol-claude-' + run_id[:20]], self.runner.stopped)

    def test_other_groups_are_rejected(self):
        other = job(group_id=str(uuid.UUID(int=8)))
        with self.assertRaises(ValueError):
            self.bridge.submit(other, 'Veit')
        with self.assertRaises(ValueError):
            self.bridge.poll(other, 'a' * 32, 0)

    def test_units_reach_the_user_manager_even_from_a_system_service(self):
        saved = {key: os.environ.pop(key, None) for key in ('XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS')}
        try:
            env = ClaudeSessionBridge.user_manager_env()
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value
        self.assertEqual(env['XDG_RUNTIME_DIR'], '/run/user/' + str(os.getuid()))
        self.assertEqual(env['DBUS_SESSION_BUS_ADDRESS'], 'unix:path=/run/user/' + str(os.getuid()) + '/bus')


if __name__ == '__main__':
    unittest.main()
