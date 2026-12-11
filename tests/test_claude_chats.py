"""Claude Desktop chats in Cuntrol: list across both accounts, read the tail, send without a second writer."""
import json
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from cuntrol import claude_answers as ca
from cuntrol import claude_chats as cc
from cuntrol import notify

from tests.test_claude_answers import CHAT, Case, event, human, iso

OTHER = 'local_99999999-2222-3333-4444-555555555555'
CLI = '0a1b2c3d-1111-2222-3333-444455556666'
CLI2 = '0a1b2c3d-1111-2222-3333-777788889999'


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.base = ca.ensure(self.dir / 'answers')
        self.cwd = self.dir / 'repo'
        self.cwd.mkdir()
        self.projects = self.dir / 'projects'
        (self.projects / '-repo').mkdir(parents=True)
        now = time.time() * 1000
        # Two Claude accounts; the same org folder shows up under both.
        self.index(OTHER, 'acct-a', CLI2, 'Älter', now - 5000)
        self.index(CHAT, 'acct-a', CLI, 'Shop', now - 9000)
        self.index(CHAT, 'acct-b', CLI, 'Shop', now - 1000, permissionMode='auto', model='claude-opus-5-5')
        self.index('local_33333333-2222-3333-4444-555555555555', 'acct-b', CLI, 'Archiv', now, isArchived=True)
        self.pattern = str(self.dir / 'idx/*/*/local_*.json')
        self.started = []
        self.running = mock.Mock(return_value=False)  # does Claude Desktop run CHAT?
        self.busy = mock.patch.object(cc, 'running_snapshot',
                                      side_effect=lambda: ({CHAT} if self.running.return_value else set(), set()))
        self.busy.start()

    def tearDown(self):
        self.busy.stop()
        self.tmp.cleanup()

    def index(self, chat, account, cli, title, at, **extra):
        folder = self.dir / 'idx' / account / 'org'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{chat}.json').write_text(json.dumps(dict(
            {'sessionId': chat, 'cliSessionId': cli, 'cwd': str(self.cwd), 'title': title, 'lastActivityAt': at},
            **extra)))

    def transcript(self, *lines):
        (self.projects / '-repo' / f'{CLI}.jsonl').write_text(''.join(line + '\n' for line in lines))

    def answer_in_transcript(self, *pairs):
        at = time.time() + 1
        lines = []
        for i, (sent, reply) in enumerate(pairs):
            lines.append(event('user', cc.PREFIX + sent, iso(at + 2 * i), turnOrigin='sdk'))
            lines.append(event('assistant', [{'type': 'text', 'text': reply}], iso(at + 2 * i + 1)))
        self.transcript(*lines)

    def runner(self, args, cwd, prompt, log, unit):
        self.started.append({'args': args, 'cwd': cwd, 'prompt': Path(prompt).read_text(), 'unit': unit})

    def send(self, text, msg=None, now=None):
        return cc.send(self.base, CHAT, text, msg or str(uuid.uuid4()), pattern=self.pattern, runner=self.runner, now=now)


class ListTests(Fixture):
    def test_both_accounts_in_one_list_newest_first_without_archived(self):
        chats = cc.list_chats(self.base, pattern=self.pattern)
        self.assertEqual([c['id'] for c in chats['chats']], [CHAT, OTHER])
        self.assertEqual(chats['chats'][0]['account'], 'Konto 2', 'the newest index entry wins')
        self.assertEqual(chats['accounts'], ['Konto 1', 'Konto 2'])
        self.assertEqual(chats['chats'][0]['state'], 'idle')

    def test_the_tail_shows_human_and_claude_text_only(self):
        now = time.time()
        self.transcript(
            human('Bau das Feature', iso(now - 50)),
            event('assistant', [{'type': 'thinking', 'thinking': 'geheim'}], iso(now - 49)),
            event('assistant', [{'type': 'text', 'text': 'Ich schaue nach.'}], iso(now - 48)),
            event('assistant', [{'type': 'tool_use', 'id': 't', 'name': 'Bash', 'input': {}}], iso(now - 47)),
            event('user', [{'type': 'tool_result', 'tool_use_id': 't', 'content': 'out'}], iso(now - 46)),
            event('assistant', [{'type': 'text', 'text': 'Fertig, password=hunter2'}], iso(now - 45)),
            event('user', '<task-notification>x</task-notification>', iso(now - 44), turnOrigin='task_notification'),
            event('user', 'Nebenbei', iso(now - 43), isSidechain=True, turnOrigin='human'))
        view = cc.chat_view(self.base, CHAT, pattern=self.pattern, projects=self.projects)
        self.assertEqual([(m['role'], m['text']) for m in view['messages']],
                         [('me', 'Bau das Feature'), ('claude', 'Ich schaue nach.\n\nFertig, [verborgen]')])

    def test_limit_keeps_the_last_messages(self):
        now = time.time()
        self.transcript(*[human(f'n{i}', iso(now - 100 + i)) for i in range(15)])
        view = cc.chat_view(self.base, CHAT, limit=10, pattern=self.pattern, projects=self.projects)
        self.assertEqual([m['text'] for m in view['messages']], [f'n{i}' for i in range(5, 15)])
        self.assertTrue(view['more'])

    def test_reading_leaves_no_trace(self):
        cc.list_chats(self.base, pattern=self.pattern, projects=self.projects)
        cc.chat_view(self.base, CHAT, pattern=self.pattern, projects=self.projects)
        self.assertFalse((self.base / 'chat-messages').exists() and any((self.base / 'chat-messages').iterdir()))

    def test_unknown_chat(self):
        with self.assertRaises(LookupError):
            cc.chat_view(self.base, 'local_00000000-0000-0000-0000-000000000000', pattern=self.pattern)


class SendTests(Fixture):
    def test_an_idle_chat_is_resumed_headless_with_its_own_mode_and_family(self):
        state, _ = self.send('Mach weiter')
        self.assertEqual(state, 'running')
        run = self.started[0]
        self.assertEqual(run['args'][-7:], ['-p', '--resume', CLI, '--permission-mode', 'auto', '--model', 'opus'])
        self.assertEqual(run['cwd'], str(self.cwd))
        self.assertEqual(run['prompt'], cc.PREFIX + 'Mach weiter')
        self.assertNotIn('Mach weiter', ' '.join(run['args']), 'the text goes over stdin, never argv')

    def test_the_same_op_never_sends_twice(self):
        msg = str(uuid.uuid4())
        self.send('Einmal', msg)
        self.send('Einmal', msg)
        self.assertEqual(len(self.started), 1)

    def test_a_running_chat_queues_and_its_stop_hook_takes_it(self):
        self.running.return_value = True
        state, _ = self.send('Danach bitte deployen')
        self.assertEqual(state, 'queued')
        self.assertEqual(self.started, [])
        self.send('und testen')
        key, texts = cc.claim_queued(self.base, CHAT)
        self.assertEqual(texts, ['Danach bitte deployen', 'und testen'])
        self.assertIsNone(cc.claim_queued(self.base, CHAT), 'claimed once')
        self.assertEqual(cc.answer_for(self.base, key)['text'], 'Danach bitte deployen\n\nund testen')

    def test_a_queued_message_goes_to_a_resume_once_the_process_is_gone(self):
        self.running.return_value = True
        self.send('Später')
        self.assertEqual(cc.drain(self.base, pattern=self.pattern, runner=self.runner), 0)
        self.running.return_value = False
        self.assertEqual(cc.drain(self.base, pattern=self.pattern, runner=self.runner, projects=self.projects), 1)
        self.assertEqual(self.started[0]['prompt'], cc.PREFIX + 'Später')

    def test_a_running_resume_blocks_a_second_writer(self):
        self.send('Eins')
        with mock.patch.object(cc, 'resume_alive', return_value=True):
            self.assertEqual(self.send('Zwei')[0], 'queued')
        self.assertEqual(len(self.started), 1)
        self.answer_in_transcript(('Eins', 'Antwort'))
        with mock.patch.object(cc, 'resume_alive', return_value=False):
            cc.drain(self.base, pattern=self.pattern, runner=self.runner, projects=self.projects)
        self.assertEqual(len(self.started), 2)
        states = {e['text']: e['state'] for e in cc.records(self.base, CHAT)}
        self.assertEqual(states, {'Eins': 'delivered', 'Zwei': 'running'})

    def test_sent_messages_show_with_their_state_and_without_the_prefix_copy(self):
        self.send('Hallo')
        self.transcript(event('user', cc.PREFIX + 'Hallo', iso(time.time() + 1), turnOrigin='sdk'),
                        event('assistant', [{'type': 'text', 'text': 'Hi'}], iso(time.time() + 2)))
        view = cc.chat_view(self.base, CHAT, pattern=self.pattern, projects=self.projects)
        self.assertEqual([(m['role'], m['text'], m.get('state')) for m in view['messages']],
                         [('me', 'Hallo', 'running'), ('claude', 'Hi', None)])

    def test_each_resumed_turn_shows_in_order_with_its_own_answer(self):
        self.running.return_value = True  # both wait, then one resume takes them in turn
        now = time.time()
        self.send('Eins', str(uuid.uuid4()))
        self.send('Zwei', str(uuid.uuid4()))
        self.transcript(event('user', cc.PREFIX + 'Eins', iso(now + 10), turnOrigin='sdk'),
                        event('assistant', [{'type': 'text', 'text': 'A1'}], iso(now + 11)),
                        event('user', cc.PREFIX + 'Zwei', iso(now + 20), turnOrigin='sdk'),
                        event('assistant', [{'type': 'text', 'text': 'A2'}], iso(now + 21)),
                        event('user', '<task-notification>x</task-notification>', iso(now + 30), turnOrigin='task_notification'),
                        event('assistant', [{'type': 'text', 'text': 'A3'}], iso(now + 31)))
        view = cc.chat_view(self.base, CHAT, pattern=self.pattern, projects=self.projects)
        self.assertEqual([m['text'] for m in view['messages']], ['Eins', 'A1', 'Zwei', 'A2', 'A3'])

    def test_a_resume_without_an_answer_is_reported_not_delivered(self):
        self.send('Eins')
        log = cc.folder(self.base, CHAT) / f'{cc.records(self.base, CHAT)[0]["id"]}.log'
        log.write_text('Error: Not logged in. Please run /login\n')
        with mock.patch.object(cc, 'resume_alive', return_value=False):
            cc.drain(self.base, pattern=self.pattern, runner=self.runner, projects=self.projects)
        entry = cc.records(self.base, CHAT)[0]
        self.assertEqual(entry['state'], 'failed')
        self.assertIn('Not logged in', entry['error'])

    def test_a_queued_message_expires_instead_of_acting_days_later(self):
        self.running.return_value = True
        self.send('Alt', now=time.time() - (cc.QUEUE_HOURS + 1) * 3600)
        self.assertIsNone(cc.claim_queued(self.base, CHAT))
        self.assertEqual(cc.records(self.base, CHAT)[0]['state'], 'failed')

    def test_a_waiter_from_before_messages_counts_as_open_not_wake(self):
        with mock.patch.object(ca, 'waiter', return_value={'messages': False}):
            self.assertEqual(cc.chat_state(self.base, CHAT, CLI, (set(), set())), 'open')
            self.assertEqual(self.send('Hallo')[0], 'queued')
        with mock.patch.object(ca, 'waiter', return_value={'messages': True}):
            self.assertEqual(cc.chat_state(self.base, CHAT, CLI, (set(), set())), 'wake')
        self.assertEqual(self.started, [])

    def test_claude_keeps_the_end_of_a_long_turn(self):
        self.assertTrue(cc.clip('a' * 7000 + 'FAZIT', keep_end=True).endswith('FAZIT'))
        self.assertTrue(cc.clip('ANFANG' + 'a' * 7000).startswith('ANFANG'))

    def test_refuses_bad_input(self):
        for text, chat, msg in (('', CHAT, str(uuid.uuid4())), ('x' * 5000, CHAT, str(uuid.uuid4())),
                                ('x', CHAT, 'nope'), ('x', 'local_00000000-0000-0000-0000-000000000000', str(uuid.uuid4()))):
            with self.assertRaises(ValueError):
                cc.send(self.base, chat, text, msg, pattern=self.pattern, runner=self.runner)


class WakeTests(Case):
    def test_a_message_from_cuntrol_wakes_the_open_chat(self):
        self.write_transcript(event('assistant', [{'type': 'text', 'text': 'Fertig.'}], iso(time.time() - 5)))
        proc = self.start()
        self.assertTrue(self.until(lambda: ca.waiter(self.root, CHAT)))
        msg = str(uuid.uuid4())
        with cc.chat_lock(self.root, CHAT):
            cc.save(self.root, {'id': msg, 'chat': CHAT, 'text': 'Bitte auch deployen', 'at': int(time.time()),
                                'state': 'queued'})
        self.assertEqual(proc.wait(30), 2)
        notice = proc.stderr.read()
        self.assertIn(ca.WAKE_MARK, notice)
        self.assertIn(f'cuntrol notify --answer chatmsg-{msg}', notice)
        self.assertNotIn('Bitte auch deployen', notice, 'the wake only points at the message')
        with mock.patch.object(ca, 'ROOT', self.root):
            self.assertEqual(notify.answer(f'chatmsg-{msg}')['answer'], 'Bitte auch deployen')


if __name__ == '__main__':
    unittest.main()
