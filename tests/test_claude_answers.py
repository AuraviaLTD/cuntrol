"""Answers on Claude cards: the Stop-hook waiter, the inbox hand-over and the feeder closing the card.

The waiter runs for real: `bin/cuntrol-claude-wait` as a child process with a
synthetic transcript, exactly as Claude Code starts it as an asyncRewake hook.
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cuntrol import claude_answers as ca
from cuntrol import inbox_feeder as feeder
from cuntrol import notify
from cuntrol.inbox import Inbox

REPO = Path(__file__).resolve().parents[1]
WRAPPER = REPO / 'bin/cuntrol-claude-wait'
CHAT = 'local_11111111-2222-3333-4444-555555555555'
TOOL = 'toolu_01ABCDEFGHijklmnop'


def event(kind, content, ts, **extra):
    return json.dumps({'type': kind, 'timestamp': ts, 'message': {'content': content}, **extra})


def wrap(tool_id, ts, ask, actions):
    data = {'recap': 'Synthetic recap.', 'ask': ask, 'actions': actions}
    return event('assistant', [{'type': 'tool_use', 'id': tool_id, 'name': 'mcp__ccd_turn__wrap_up', 'input': data}], ts)


def wake(text, ts):
    """The turn Claude Code starts for an asyncRewake hook (form seen in a stream-json session)."""
    body = ('<task-notification>\n<summary>Antwort aus Cuntrol</summary>\n</task-notification>\n'
            f'<system-reminder>\nAntwort aus Cuntrol: {text}\n</system-reminder>')
    return event('user', body, ts, turnOrigin='task_notification',
                 origin={'kind': 'task-notification', 'producer': 'session-task'})


def human(text, ts):
    return event('user', text, ts, turnOrigin='human', origin={'kind': 'human'})


def iso(at):
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(at)) + f'.{int(at * 1000) % 1000:03d}Z'


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.root = self.dir / 'claude'
        self.transcript = self.dir / 'chat.jsonl'
        self.notify = self.dir / 'notify'
        self.notify.mkdir()
        self.state = self.dir / 'state'
        self.state.mkdir()
        self.index = self.dir / 'index'
        self.index.mkdir()
        # The Desktop session index names cli-1 as this chat's own Claude session.
        (self.index / f'{CHAT}.json').write_text(json.dumps({'sessionId': CHAT, 'cliSessionId': 'cli-1'}))
        self.procs = []

    def tearDown(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream:
                    stream.close()
        self.tmp.cleanup()

    def write_transcript(self, *lines):
        self.transcript.write_text(''.join(line + '\n' for line in lines))

    def append(self, line):
        with open(self.transcript, 'a') as handle:
            handle.write(line + '\n')

    def start(self, chat=CHAT, event_name='Stop', session='cli-1'):
        env = dict(os.environ, CUNTROL_CLAUDE_ANSWERS=str(self.root), CUNTROL_CLAUDE_WAIT_TEST='1',
                   CUNTROL_NOTIFY_RECORDS=str(self.notify), CUNTROL_STATE=str(self.state),
                   CUNTROL_TREE=str(REPO), CUNTROL_PYTHON=sys.executable,
                   CUNTROL_CLAUDE_INDEX_GLOB=str(self.index / '{chat}.json'))
        env.pop('CLAUDE_CODE_HOST_SESSION_ID', None)
        if chat:
            env['CLAUDE_CODE_HOST_SESSION_ID'] = chat
        proc = subprocess.Popen([str(WRAPPER), '--interval', '0.1'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, text=True)
        proc.stdin.write(json.dumps({'session_id': session, 'transcript_path': str(self.transcript),
                                     'hook_event_name': event_name, 'stop_hook_active': False}))
        proc.stdin.close()
        self.procs.append(proc)
        return proc

    def assert_waits_without_waking(self, proc):
        """A later turn end waits (for messages from Cuntrol) but has nothing to deliver."""
        self.assertTrue(self.until(lambda: ca.waiter(self.root, CHAT)))
        time.sleep(0.5)
        self.assertIsNone(proc.poll(), 'a delivered answer is not delivered again')
        proc.kill()

    def until(self, check, seconds=30):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if check():
                return True
            time.sleep(0.05)
        return False

    def inbox(self):
        records = self.dir / 'records'
        records.mkdir(exist_ok=True)
        card = {'id': f'claude:{CHAT}:{TOOL}', 'kind': 'Execution', 'title': 'Mergen?', 'project': 'shop',
                'visibility': 'private', 'status': 'Waiting', 'needs_owner': True,
                'inbox': {'type': 'claude', 'chat': CHAT, 'chat_title': 'Shop', 'options': ['Ja, mergen', 'Nein'],
                          'asked_at': '2026-11-28T00:00:00Z'}}
        (records / 'claude.json').write_text(json.dumps(card))
        return Inbox({'state': str(self.dir / 'server'), 'records': str(records), 'claude_answers': str(self.root),
                      'claude_pickup_seconds': 5}), card['id']


class WaiterTests(Case):
    def test_an_answer_on_the_card_wakes_the_waiting_chat_once(self):
        self.write_transcript(wrap(TOOL, iso(time.time() - 5), 'Mergen?', [{'label': 'Ja, mergen'}, {'label': 'Nein'}]))
        proc = self.start()
        self.assertTrue(self.until(lambda: ca.waiter(self.root, CHAT)), 'the hook registers as the chat waiter')
        inbox, card = self.inbox()
        public = next(c for c in inbox.snapshot()['cards'] if c['id'] == card)
        self.assertTrue(public['answerable'])
        result = inbox.answer(card, option=0, text='und danach deployen', instance=public['instance_key'])
        self.assertEqual(result['result'], 'saved', result)
        self.assertEqual(proc.wait(30), 2, 'only a delivered answer exits 2, the code that wakes the chat')
        message = proc.stderr.read()
        # Claude Code shows a wake as a background notification, never as Veit's words:
        # it only points at the answer, which the chat fetches with `cuntrol notify --answer`.
        self.assertIn(ca.WAKE_MARK, message)
        self.assertIn('„Mergen?“', message)
        self.assertIn(f'cuntrol notify --answer {TOOL}', message)
        self.assertNotIn('deployen', message)
        with mock.patch.object(ca, 'ROOT', self.root):
            self.assertEqual(notify.answer(TOOL)['answer'], 'Ja, mergen\nund danach deployen')
            self.assertIsNone(notify.answer('toolu_01NOTANSWERED000'))
        self.assertIsNone(ca.waiter(self.root, CHAT))
        self.assertEqual(ca.delivered(self.root, TOOL)['text'], 'Ja, mergen\nund danach deployen')
        public = next(c for c in inbox.snapshot()['cards'] if c['id'] == card)
        self.assertFalse(public['answerable'])
        self.assertEqual(public['sent']['result'], 'saved')
        with self.assertRaises(ValueError):
            inbox.answer(card, text='nochmal', instance=public['instance_key'])
        # The next turn end: the delivered question is no longer waited for.
        again = self.start()
        self.assert_waits_without_waking(again)
        # The feeder closes the card with the delivered answer, also once the wake turn is in the transcript.
        questions, _ = feeder.chat_questions(self.transcript.read_text().splitlines())
        closed = feeder.close_delivered(questions, self.root)
        self.assertFalse(closed[0]['open'])
        self.assertEqual(closed[0]['answer'], 'Über Cuntrol: Ja, mergen und danach deployen')
        self.append(wake(message, iso(time.time() + 1)))
        questions, _ = feeder.chat_questions(self.transcript.read_text().splitlines())
        self.assertEqual(feeder.close_delivered(questions, self.root)[0]['answer'], 'Über Cuntrol: Ja, mergen und danach deployen')

    def inbox_with_session(self, cli='5a994196-d5bb-4b21-969a-198b6cc9a43b'):
        workdir = self.dir / 'project'
        workdir.mkdir(exist_ok=True)
        (self.index / f'{CHAT}.json').write_text(json.dumps({'sessionId': CHAT, 'cliSessionId': cli, 'cwd': str(workdir)}))
        inbox, card = self.inbox()
        inbox.claude_index = str(self.index / '{chat}.json')
        script = self.dir / 'fake-claude'
        script.write_text('#!/bin/sh\npwd > "$0.cwd"\nprintf "%s\\n" "$@" > "$0.args"\n')
        script.chmod(0o700)
        inbox.claude_command = [str(script)]
        return inbox, card, script, workdir, cli

    def test_without_a_waiter_a_finished_chat_is_resumed_with_the_answer(self):
        inbox, card, script, workdir, cli = self.inbox_with_session()
        public = next(c for c in inbox.snapshot()['cards'] if c['id'] == card)
        self.assertTrue(public['answerable'], 'a chat whose process is gone can still be answered')
        with mock.patch.object(ca, 'session_running', return_value=False):
            result = inbox.answer(card, option=0, text='und danach deployen', instance=public['instance_key'])
        self.assertEqual(result['result'], 'saved', result)
        self.assertTrue(self.until(lambda: Path(f'{script}.args').exists()))
        args = Path(f'{script}.args').read_text().splitlines()
        self.assertEqual(args[:3], ['-p', '--resume', cli])
        self.assertIn('„Mergen?“', '\n'.join(args[3:]))
        self.assertIn('Ja, mergen', '\n'.join(args[3:]))
        self.assertEqual(Path(f'{script}.cwd').read_text().strip(), str(workdir))
        self.assertEqual(ca.delivered(self.root, TOOL)['text'], 'Ja, mergen\nund danach deployen')
        with self.assertRaises(ValueError):
            inbox.answer(card, option=1, instance=public['instance_key'])  # once only

    def test_without_a_waiter_a_running_chat_gets_the_answer_at_its_next_stop(self):
        inbox, card, script, _, _ = self.inbox_with_session()
        public = next(c for c in inbox.snapshot()['cards'] if c['id'] == card)
        with mock.patch.object(ca, 'session_running', return_value=True):
            result = inbox.answer(card, option=1, instance=public['instance_key'])
        self.assertEqual(result['result'], 'sending', result)
        self.assertFalse(Path(f'{script}.args').exists(), 'a running chat is never resumed a second time')
        self.assertEqual(ca.pending_answer(self.root, TOOL)['text'], 'Nein')

    def test_a_chat_missing_from_the_index_stays_closed(self):
        inbox, card = self.inbox()
        inbox.claude_index = str(self.index / 'none-{chat}.json')
        public = next(c for c in inbox.snapshot()['cards'] if c['id'] == card)
        self.assertFalse(public['answerable'])
        with self.assertRaises(ValueError):
            inbox.answer(card, option=0, instance=public['instance_key'])

    def test_the_waiter_steps_aside_when_the_chat_moves_on(self):
        self.write_transcript(wrap(TOOL, iso(time.time() - 5), 'Mergen?', [{'label': 'Ja'}]))
        proc = self.start()
        self.assertTrue(self.until(lambda: ca.waiter(self.root, CHAT)))
        self.append(human('Ja, mach', iso(time.time() + 1)))
        self.assertEqual(proc.wait(30), 0)
        self.assertEqual(proc.stderr.read(), '')
        self.assertIsNone(ca.waiter(self.root, CHAT))
        inbox, card = self.inbox()
        with self.assertRaisesRegex(ValueError, 'findet Cuntrol in Claude Desktop nicht'):
            inbox.answer(card, text='zu spät')
        self.assertFalse(list((self.root / 'answers').glob('*.json')))

    def test_a_claude_started_from_the_chat_shell_never_waits_for_it(self):
        # A child `claude` inherits CLAUDE_CODE_HOST_SESSION_ID; the session index tells it apart.
        self.write_transcript(wrap(TOOL, iso(time.time() - 5), 'Mergen?', [{'label': 'Ja'}]))
        self.assertEqual(self.start(session='child-session').wait(30), 0)
        self.assertIsNone(ca.waiter(self.root, CHAT))

    def test_without_an_open_question_it_still_waits_for_messages(self):
        # Veit may write into any chat from Cuntrol (claude_chats), so every turn end waits.
        self.write_transcript(event('assistant', [{'type': 'tool_use', 'id': TOOL, 'name': 'mcp__ccd_turn__wrap_up',
                                                   'input': {'recap': 'Fertig.'}}], iso(time.time())))
        proc = self.start()
        self.assertTrue(self.until(lambda: ca.waiter(self.root, CHAT)))
        self.append(human('weiter', iso(time.time() + 1)))
        self.assertEqual(proc.wait(30), 0)

    def test_no_desktop_chat_exits_at_once(self):
        self.write_transcript(wrap(TOOL, iso(time.time()), 'Mergen?', [{'label': 'Ja'}]))
        self.assertEqual(self.start(chat=None).wait(30), 0)
        self.assertEqual(self.start(event_name="SubagentStop").wait(30), 0)
        self.assertFalse((self.root / 'waiters').exists() and list((self.root / 'waiters').glob('*.json')))

    def test_a_notify_answer_from_this_chat_wakes_it(self):
        now = time.time()
        self.write_transcript(event('assistant', [{'type': 'text', 'text': 'Frage gestellt.'}], iso(now - 60)))
        record = {'id': 'notify-shop-merge', 'title': 'Mergen? Empfehlung: ja', 'needs_owner': True, 'status': 'Waiting',
                  'verified_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 120)),
                  'evidence': f'Quelle: cuntrol notify; angelegt x; chat={CHAT}'}
        (self.notify / 'notify-shop-merge.json').write_text(json.dumps(record))
        other = dict(record, id='notify-other', evidence='Quelle: cuntrol notify; chat=local_99999999-2222-3333-4444-555555555555')
        (self.notify / 'notify-other.json').write_text(json.dumps(other))
        db = sqlite3.connect(self.state / 'cuntrol.sqlite3')
        db.execute('CREATE TABLE replies(id TEXT PRIMARY KEY, card TEXT, revision TEXT, body TEXT, state TEXT, receipt TEXT, at REAL)')
        db.commit()
        proc = self.start()
        self.assertTrue(self.until(lambda: ca.waiter(self.root, CHAT)))
        self.assertEqual([n['id'] for n in ca.waiter(self.root, CHAT)['notify']], ['notify-shop-merge'])
        db.execute("INSERT INTO replies VALUES ('r1','notify-other','x','falsch','delivered','',?)", (time.time(),))
        db.execute("INSERT INTO replies VALUES ('r2','notify-shop-merge','x','Ja, wie empfohlen','delivered','',?)", (time.time(),))
        db.commit()
        db.close()
        self.assertEqual(proc.wait(30), 2)
        message = proc.stderr.read()
        self.assertIn('cuntrol notify --answer notify-shop-merge', message)
        self.assertNotIn('wie empfohlen', message)
        self.assertNotIn('falsch', message)
        # Delivered once: the next turn end waits for a newer answer instead of repeating this one.
        again = self.start()
        self.assertTrue(self.until(lambda: ca.waiter(self.root, CHAT)))
        time.sleep(0.4)
        self.assertIsNone(again.poll())
        again.kill()

    def test_an_answer_the_chat_already_read_is_not_delivered_again(self):
        now = time.time()
        read = event('assistant', [{'type': 'tool_use', 'id': 'toolu_read0000001', 'name': 'Bash',
                                    'input': {'command': 'cuntrol notify --answer "shop-merge"'}}], iso(now - 10))
        self.write_transcript(read)
        record = {'id': 'notify-shop-merge', 'title': 'Mergen?', 'needs_owner': True, 'status': 'Waiting',
                  'verified_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 120)),
                  'evidence': f'Quelle: cuntrol notify; chat={CHAT}'}
        (self.notify / 'notify-shop-merge.json').write_text(json.dumps(record))
        db = sqlite3.connect(self.state / 'cuntrol.sqlite3')
        db.execute('CREATE TABLE replies(id TEXT PRIMARY KEY, card TEXT, revision TEXT, body TEXT, state TEXT, receipt TEXT, at REAL)')
        db.execute("INSERT INTO replies VALUES ('r1','notify-shop-merge','x','Ja','delivered','',?)", (now - 60,))
        db.commit()
        db.close()
        proc = self.start()
        self.assertTrue(self.until(lambda: ca.waiter(self.root, CHAT)))
        time.sleep(0.4)
        self.assertIsNone(proc.poll(), 'the answer read with --answer before the turn ended does not wake the chat')
        proc.kill()


class HelperTests(unittest.TestCase):
    def test_a_running_session_is_found_by_its_resume_argument(self):
        with tempfile.TemporaryDirectory() as tmp:
            for pid, args in (('101', ['claude', '--resume=aaaa']), ('102', ['claude', '-p', '--resume', 'bbbb']), ('x', ['n'])):
                (Path(tmp) / pid).mkdir()
                (Path(tmp) / pid / 'cmdline').write_bytes('\0'.join(args).encode() + b'\0')
            self.assertTrue(ca.session_running('aaaa', proc=tmp))
            self.assertTrue(ca.session_running('bbbb', proc=tmp))
            self.assertFalse(ca.session_running('cccc', proc=tmp))

    def test_app_actions_become_sentences_and_labels_stay(self):
        self.assertEqual(ca.answer_options([{'label': 'Ja, fix 1'}, {'action': 'commit', 'label': 'ignored'},
                                            {'action': 'new_session'}, 'x', {'label': ''}]),
                         ['Ja, fix 1', 'Ja, committen.'])

    def test_answers_need_a_private_folder_and_a_real_question(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'claude'
            with self.assertRaises(ValueError):
                ca.put_answer(base, CHAT, 'toolu_bad id', 'c', 'q', 'Ja')
            with self.assertRaises(ValueError):
                ca.put_answer(base, 'local_x', TOOL, 'c', 'q', 'Ja')
            ca.put_answer(base, CHAT, TOOL, 'c', 'q', 'Ja')
            self.assertEqual(os.stat(base / 'answers').st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(base / 'answers' / f'{TOOL}.json').st_mode & 0o777, 0o600)
            os.chmod(base / 'answers' / f'{TOOL}.json', 0o644)
            self.assertIsNone(ca.claim_answer(base, TOOL, CHAT), 'a file others can read is not trusted')
            os.chmod(base / 'answers' / f'{TOOL}.json', 0o600)
            self.assertIsNone(ca.claim_answer(base, TOOL, 'local_99999999-2222-3333-4444-555555555555'))
            self.assertEqual(ca.claim_answer(base, TOOL, CHAT)['text'], 'Ja')
            self.assertIsNone(ca.claim_answer(base, TOOL, CHAT), 'claimed exactly once')

    def test_a_dead_or_reused_pid_is_no_waiter(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = ca.ensure(Path(tmp) / 'claude')
            ca.register(base, CHAT, [{'tool_id': TOOL, 'question': 'q'}], [])
            self.assertIsNone(ca.waiter(base, CHAT), 'this test process is not a cuntrol.claude_wait process')
            entry = json.loads((base / 'waiters' / f'{CHAT}.json').read_text())
            entry['pid'] = 999999999
            ca.write_json(base / 'waiters' / f'{CHAT}.json', entry)
            self.assertIsNone(ca.waiter(base, CHAT))


class FeederTests(unittest.TestCase):
    def test_a_cuntrol_wake_closes_the_open_wrap_up_question(self):
        # The same question as a notify card and as a wrap_up box: an answer to either closes both.
        lines = [wrap(TOOL, '2026-11-28T00:00:00Z', 'Mergen?', [{'label': 'Ja'}]),
                 wake(f'{ca.WAKE_MARK}: Veit hat auf deine Cuntrol-Karte geantwortet.', '2026-11-28T00:05:00Z')]
        questions, _ = feeder.chat_questions(lines)
        self.assertEqual((questions[0]['open'], questions[0]['answer']), (False, feeder.WAKE_ANSWERED))
        other = event('user', '<task-notification><summary>Build fertig</summary></task-notification>',
                      '2026-11-28T00:06:00Z', turnOrigin='task_notification')
        questions, _ = feeder.chat_questions(lines[:1] + [other])
        self.assertTrue(questions[0]['open'], 'other background notifications are no answer')

    def test_wrap_up_app_actions_are_offered_as_sentences(self):
        lines = [wrap(TOOL, '2026-11-28T00:00:00Z', 'Committen?', [{'action': 'commit'}, {'label': 'Nicht jetzt'}])]
        questions, _ = feeder.chat_questions(lines)
        self.assertEqual(questions[0]['options'], ['Ja, committen.', 'Nicht jetzt'])


if __name__ == '__main__':
    unittest.main()
