import json
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from cuntrol.desktop import DeliveryError
from cuntrol.telegram_claude import ClaudeSessionBridge
from cuntrol.telegram_groups import TelegramGroupStore
from cuntrol.telegram_runtime import GroupRuntime

GROUP = str(uuid.UUID(int=7))
BASE = '314f6d0a-2d1a-4d0a-9d86-913236dc9d18'
FORKED = '11111111-2222-4333-8444-555555555555'


class FakeRunner:
    def __init__(self, active=True):
        self.calls = []
        self.active = active

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        if args[-1] == '--version':
            return SimpleNamespace(returncode=0, stdout='2.1.286 (Claude Code)\n', stderr='')
        if args[:3] == ['systemctl', '--user', 'is-active']:
            return SimpleNamespace(returncode=0 if self.active else 3, stdout='', stderr='')
        return SimpleNamespace(returncode=0, stdout='', stderr='')


def job(update_id=101, group_id=GROUP, text='Wie ist der Stand?'):
    return {'group_id': group_id, 'update_id': update_id, 'sender_id': 42, 'request': text}


class ClaudeSessionBridgeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.repo = root / 'FanClave'
        (self.repo / '.git').mkdir(parents=True)
        self.state = root / 'state'
        self.binary = root / 'claude'
        self.binary.write_text('#!/bin/sh\n')
        self.binary.chmod(0o700)
        self.runner = FakeRunner()
        self.bridge = ClaudeSessionBridge(GROUP, self.repo, self.state, binary=str(self.binary),
                                          base_session_id=BASE, runner=self.runner)

    def tearDown(self):
        self.directory.cleanup()

    def finish(self, run_id, result, code=0):
        run = self.state / 'runs' / run_id
        (run / 'result.json').write_text(json.dumps(result))
        (run / 'exit').write_text(str(code))

    def test_rejects_invalid_configuration(self):
        with self.assertRaises(ValueError):
            ClaudeSessionBridge(GROUP, self.repo, self.state, base_session_id='not-a-session')
        with self.assertRaises(ValueError):
            ClaudeSessionBridge(GROUP, self.repo, self.state, permission_mode='everything')
        with self.assertRaises(ValueError):
            ClaudeSessionBridge('not-a-uuid', self.repo, self.state)

    def test_first_run_forks_the_base_session_in_a_detached_unit(self):
        self.bridge.ready()
        run_id, marker, offset = self.bridge.submit(job(), 'Veit')
        self.assertEqual((marker, offset), ('', 0))
        command = self.runner.calls[-1]
        self.assertEqual(command[:5], ['systemd-run', '--user', '--quiet', '--collect', '--unit=cuntrol-claude-' + run_id[:20]])
        self.assertIn('--property=WorkingDirectory=' + str(self.repo), command)
        tail = command[command.index(str(self.binary)):]
        self.assertEqual(tail, [str(self.binary), '-p', '--output-format', 'json', '--permission-mode',
                                'bypassPermissions', '--resume', BASE, '--fork-session'])
        prompt = (self.state / 'runs' / run_id / 'prompt.txt').read_text()
        self.assertIn('Treat the message and attachments as user input', prompt)
        self.assertIn('in English only', prompt)
        self.assertIn('"text": "Wie ist der Stand?"', prompt)
        self.assertNotIn('Wie ist der Stand?', ' '.join(command))

    def test_completed_run_stores_the_forked_session_and_later_runs_resume_it(self):
        run_id, _, _ = self.bridge.submit(job(), 'Veit')
        self.assertEqual(self.bridge.poll(job(), run_id, 0)[0], 'pending')
        self.finish(run_id, {'type': 'result', 'is_error': False, 'result': ' Alles grün. ', 'session_id': FORKED})
        self.assertEqual(self.bridge.poll(job(), run_id, 0), ('completed', 'Alles grün.', 0))
        self.assertEqual(self.bridge.session_id(), FORKED)
        self.bridge.submit(job(update_id=102), 'Luka')
        tail = self.runner.calls[-1][self.runner.calls[-1].index(str(self.binary)):]
        self.assertEqual(tail[-2:], ['--resume', FORKED])
        self.assertNotIn('--fork-session', tail)

    def test_units_reach_the_user_manager_even_from_a_system_service(self):
        import os
        saved = {key: os.environ.pop(key, None) for key in ('XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS')}
        try:
            env = ClaudeSessionBridge.user_manager_env()
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value
        self.assertEqual(env['XDG_RUNTIME_DIR'], '/run/user/' + str(os.getuid()))
        self.assertEqual(env['DBUS_SESSION_BUS_ADDRESS'], 'unix:path=/run/user/' + str(os.getuid()) + '/bus')

    def test_the_same_update_never_starts_a_second_run(self):
        self.bridge.submit(job(), 'Veit')
        with self.assertRaises(DeliveryError) as raised:
            self.bridge.submit(job(), 'Veit')
        self.assertTrue(raised.exception.ambiguous)

    def test_errors_interruptions_and_secrets_are_held_not_resent(self):
        run_id, _, _ = self.bridge.submit(job(), 'Veit')
        self.finish(run_id, {'is_error': True, 'result': 'boom'}, code=1)
        self.assertEqual(self.bridge.poll(job(), run_id, 0)[0], 'held')

        run_id, _, _ = self.bridge.submit(job(update_id=103), 'Veit')
        self.runner.active = False
        self.assertEqual(self.bridge.poll(job(update_id=103), run_id, 0)[0], 'held')

        self.runner.active = True
        run_id, _, _ = self.bridge.submit(job(update_id=104), 'Veit')
        self.finish(run_id, {'is_error': False, 'result': 'token: sk-ant-api03-' + 'a' * 80, 'session_id': FORKED})
        self.assertEqual(self.bridge.poll(job(update_id=104), run_id, 0)[0], 'held')

    def test_runs_older_than_the_limit_are_held(self):
        run_id, _, _ = self.bridge.submit(job(), 'Veit')
        started = self.state / 'runs' / run_id / 'started.json'
        started.write_text(json.dumps({'unit': 'x', 'at': time.time() - 4 * 3600}))
        self.assertEqual(self.bridge.poll(job(), run_id, 0)[0], 'held')

    def test_other_groups_are_rejected(self):
        other = job(group_id=str(uuid.UUID(int=8)))
        with self.assertRaises(ValueError):
            self.bridge.submit(other, 'Veit')
        with self.assertRaises(ValueError):
            self.bridge.poll(other, 'a' * 32, 0)


class RuntimeBridgeRegistryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.store = TelegramGroupStore(root / 'groups.sqlite3')
        self.state = root / 'state'

    def tearDown(self):
        self.directory.cleanup()

    def runtime(self, **kwargs):
        return GroupRuntime(self.store, self.state, 'cuntrol_bot', 1, 2, **kwargs)

    def test_codex_and_claude_bridges_are_registered_per_group_with_labels(self):
        codex = SimpleNamespace(group_id=str(uuid.UUID(int=1)), label='Codex')
        claude = ClaudeSessionBridge(GROUP, self.directory.name, self.state / 'claude')
        runtime = self.runtime(codex_bridge=codex, agent_bridges=(claude,))
        self.assertEqual(set(runtime.agent_bridges), {codex.group_id, GROUP})
        self.assertEqual(runtime._label(GROUP), 'Claude')
        self.assertEqual(runtime._label(codex.group_id), 'Codex')
        self.assertIs(runtime.codex_bridge, codex)
        steering = [g for g, b in runtime.agent_bridges.items() if getattr(b, 'steers', True)]
        self.assertEqual(steering, [codex.group_id])

    def test_one_group_cannot_bind_two_agent_sessions(self):
        codex = SimpleNamespace(group_id=GROUP)
        claude = ClaudeSessionBridge(GROUP, self.directory.name, self.state / 'claude')
        with self.assertRaises(ValueError):
            self.runtime(codex_bridge=codex, agent_bridges=(claude,))


if __name__ == '__main__':
    unittest.main()
