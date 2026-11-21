import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from cuntrol import telegram_runner as runner


class ClaudeRunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.binary = root / 'claude'
        self.binary.write_text('#!/bin/sh\n')
        self.binary.chmod(0o700)
        self.repo = root / 'enchant-naima-telegram'
        (self.repo / '.git').mkdir(parents=True)
        self.calls = []
        self.result = {'type': 'result', 'is_error': False, 'result': ' Hallo Gruppe '}
        self.returncode = 0

    def tearDown(self):
        self.tmp.cleanup()

    def fake(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if args[1:] == ['--version']:
            return SimpleNamespace(returncode=0, stdout='2.1.319 (Claude Code)\n')
        if args[0] == 'git':
            return SimpleNamespace(returncode=0, stdout=str(self.repo / '.git') + '\n')
        if args[0] == 'systemd-run':
            if self.result == 'timeout':
                raise subprocess.TimeoutExpired(args, 1)
            return SimpleNamespace(returncode=self.returncode, stdout=json.dumps(self.result).encode())
        return SimpleNamespace(returncode=0, stdout=b'')

    def test_read_only_profile_has_no_tools_sessions_or_settings(self):
        args = runner.command(self.binary, self.repo, runner=self.fake)
        self.assertEqual(str(self.binary), args[0])
        self.assertEqual('', args[args.index('--tools') + 1])
        self.assertEqual('', args[args.index('--setting-sources') + 1])
        for flag in ('-p', '--no-session-persistence', '--strict-mcp-config'):
            self.assertIn(flag, args)
        self.assertNotIn('--permission-mode', args)

    def test_local_code_profile_is_limited_to_file_tools_in_the_collaborator_checkout(self):
        args = runner.command(self.binary, self.repo, read_only=False, runner=self.fake)
        self.assertEqual('Read,Edit,Write,Glob,Grep', args[args.index('--tools') + 1])
        self.assertNotIn('Bash', ' '.join(args))
        other = Path(self.tmp.name) / 'other'
        (other / '.git').mkdir(parents=True)
        self.repo = other
        with self.assertRaises(ValueError):
            runner.command(self.binary, other, read_only=False, runner=self.fake)

    def test_execute_runs_in_the_user_manager_and_returns_the_final_answer(self):
        self.assertEqual(('completed', 'Hallo Gruppe', 'completed'),
                         runner.execute('Frage', None, self.binary, self.repo, runner=self.fake))
        args, kwargs = self.calls[-1]
        self.assertEqual(['systemd-run', '--user', '--wait', '--pipe'], args[:4])
        self.assertIn('--property=WorkingDirectory=' + str(self.repo), args)
        self.assertEqual(b'Frage', kwargs['input'])
        self.assertIn('XDG_RUNTIME_DIR', kwargs['env'])

    def test_failures_are_held_and_never_reported_as_success(self):
        self.result = {'type': 'result', 'is_error': True, 'result': 'x'}
        self.assertEqual('incomplete', runner.execute('Frage', None, self.binary, self.repo, runner=self.fake)[2])
        self.result, self.returncode = {'type': 'result', 'is_error': False, 'result': 'x'}, 1
        self.assertEqual('incomplete', runner.execute('Frage', None, self.binary, self.repo, runner=self.fake)[2])
        self.returncode = 0
        self.result = {'type': 'result', 'is_error': False, 'result': 'password: hunter2hunter2'}
        self.assertEqual('sensitive_reply', runner.execute('Frage', None, self.binary, self.repo, runner=self.fake)[2])
        self.result = 'timeout'
        self.assertEqual(('held', '', 'timeout'), runner.execute('Frage', None, self.binary, self.repo, runner=self.fake))
        self.assertEqual(['systemctl', '--user', 'stop'], self.calls[-1][0][:3])

    def test_missing_cli_or_secret_prompt_starts_nothing(self):
        self.assertEqual(('held', '', 'model_unavailable'),
                         runner.execute('Frage', None, self.binary.with_name('absent'), self.repo, runner=self.fake))
        self.assertEqual(('held', '', 'invalid_or_sensitive_request'),
                         runner.execute('api_key=abcdefabcdef', None, self.binary, self.repo, runner=self.fake))
        self.assertFalse([c for c in self.calls if c[0][0] == 'systemd-run'])


if __name__ == '__main__':
    unittest.main()
