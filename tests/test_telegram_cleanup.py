import json
import time
import unittest

from cuntrol import telegram_cleanup as cleanup
from cuntrol.telegram_broker import EnchantBroker, OWNER
from cuntrol.telegram_runtime import BotError
from tests.test_telegram_broker import ISSUE, database
# Imported as a module: a TestCase class in this namespace would run its tests again.
from tests import test_telegram_conversation as conversation_tests
from tests.test_telegram_conversation import ConversationTransport
from tests.test_telegram_runtime import FakeAPI


def own_tests_only(cls):
    """Reuse the runtime fixtures without running the parent classes' tests again."""
    for name in dir(cls):
        if name.startswith('test_') and name not in cls.__dict__:
            setattr(cls, name, None)
    return cls


class CleanupAPI(FakeAPI):
    """Telegram with real message ids, deletes, edits and pins."""

    def __init__(self):
        super().__init__()
        self.next_id = 500
        self.calls = []
        self.refuse_delete = set()   # e.g. older than 48 hours
        self.refuse_edit = set()
        self.transient = set()       # methods failing with a network error

    def call(self, method, params=None, **kwargs):
        params = params or {}
        if method in self.transient:
            raise BotError(0, method, 'network')
        if method == 'sendMessage':
            self.sent.append(params)
            self.next_id += 1
            return dict(message_id=self.next_id, chat=dict(id=params['chat_id'], type='supergroup'),
                        **{'from': dict(id=300, is_bot=True)}, text=params['text'])
        if method in ('deleteMessage', 'unpinChatMessage', 'editMessageText'):
            self.calls.append((method, params['message_id'], params))
            if method == 'deleteMessage' and params['message_id'] in self.refuse_delete:
                raise BotError(400, method, 'http')
            if method == 'editMessageText':
                if params['message_id'] in self.refuse_edit:
                    raise BotError(400, method, 'http')
                return dict(message_id=params['message_id'], chat=dict(id=params['chat_id']),
                            **{'from': dict(id=300, is_bot=True)}, text=params['text'])
            return True
        return super().call(method, params, **kwargs)

    def deleted(self):
        return [m for method, m, _ in self.calls if method == 'deleteMessage']


class CleanupTransport(ConversationTransport):
    """Paperclip as in production: a handed-over group message is a board
    comment (authorUserId local-board) with a real timestamp."""
    clock = '2026-11-29T09:00:00.000Z'

    def __call__(self, method, path, body=None):
        value = super().__call__(method, path, body)
        if method == 'POST' and path.endswith('/comments') and isinstance(value, dict):
            value.update(authorUserId='local-board', createdAt=self.clock)
        return value


class RetireTests(unittest.TestCase):
    def setUp(self):
        self.api = CleanupAPI()

    def test_delete_unpins_first(self):
        self.assertEqual('deleted', cleanup.retire(self.api, -100, 7, pinned=True))
        self.assertEqual(['unpinChatMessage', 'deleteMessage'], [c[0] for c in self.api.calls])

    def test_old_plain_message_is_kept_not_rewritten(self):
        self.api.refuse_delete.add(7)
        self.assertEqual('kept', cleanup.retire(self.api, -100, 7))
        self.assertNotIn('editMessageText', [c[0] for c in self.api.calls])

    def test_old_panel_becomes_one_line_without_buttons(self):
        self.api.refuse_delete.add(7)
        self.assertEqual('stubbed', cleanup.retire(self.api, -100, 7, stub=True))
        edit = self.api.calls[-1][2]
        self.assertEqual({'inline_keyboard': []}, edit['reply_markup'])
        self.assertEqual(cleanup.STUB, edit['text'])

    def test_not_editable_either_is_gone(self):
        self.api.refuse_delete.add(7)
        self.api.refuse_edit.add(7)
        self.assertEqual('gone', cleanup.retire(self.api, -100, 7, stub=True))

    def test_worker_bot_error_class_from_main_module_is_recognised(self):
        # The worker runs `python -m cuntrol.telegram_runtime`: its BotAPI raises
        # __main__.BotError, not the class this module could import.
        BotErrorFromMain = type('BotError', (Exception,), {})

        class WorkerAPI(CleanupAPI):
            def call(self, method, params=None, **kwargs):
                if method == 'deleteMessage':
                    error = BotErrorFromMain('Telegram API error 400')
                    error.code, error.method, error.category = 400, method, 'http'
                    raise error
                return super().call(method, params, **kwargs)
        self.assertEqual('stubbed', cleanup.retire(WorkerAPI(), -100, 7, stub=True))
        self.assertEqual('kept', cleanup.retire(WorkerAPI(), -100, 7))

    def test_transient_error_means_try_again(self):
        self.api.transient.add('deleteMessage')
        self.assertIsNone(cleanup.retire(self.api, -100, 7))

        class RateLimited(CleanupAPI):
            def call(self, method, params=None, **kwargs):
                if method == 'deleteMessage':
                    raise BotError(429, method, 'http')
                return super().call(method, params, **kwargs)
        self.assertIsNone(cleanup.retire(RateLimited(), -100, 7))


@own_tests_only
class ConversationCleanupTests(conversation_tests.ConversationRuntimeTests):
    def setUp(self):
        super().setUp()
        self.api = CleanupAPI()
        self.transport = CleanupTransport()
        self.runtime.broker = EnchantBroker(self.transport)

    def start(self, update=2, text='@cuntrol_bot Bitte prüfen', sender=200, at=None):
        if at:
            self.transport.clock = at
        self.runtime.receive(self.api, self.message(sender=sender, update=update, text=text))
        self.runtime.worker_once(self.api)
        self.deliver()
        with database(self.runtime) as db:
            return dict(db.execute('SELECT * FROM cuntrol_telegram_actions ORDER BY created DESC').fetchone())

    def deliver(self):
        while self.runtime.deliver_once(self.api):
            pass

    def reply(self, action, comment, state, text, at):
        self.transport.comments.append(dict(id=comment, authorAgentId=OWNER, createdAt=at, body=json.dumps(
            {'request_id': action['id'], 'kind': 'conversation', 'state': state, 'text': text, 'files': []})))
        with database(self.runtime) as db:
            db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
            actions = db.execute('SELECT count(*) FROM cuntrol_telegram_actions').fetchone()[0]
        for _ in range(actions):  # one action per poll
            self.runtime.poll_actions(self.api)
        self.deliver()
        time.sleep(.002)  # distinct sent_at

    def message_id(self, text):
        # Outbox texts are erased after sending; find our own sent message.
        for index, sent in enumerate(self.api.sent):
            if sent['text'] == text:
                return 501 + index
        raise AssertionError(text)

    def outbox(self, prefix):
        with database(self.runtime) as db:
            return [dict(r) for r in db.execute("SELECT * FROM cuntrol_telegram_outbox WHERE id LIKE ?",
                                                (prefix + '%',))]

    def sweep(self):
        self.runtime._cleanup_paperclip = {}
        return cleanup.sweep(self.runtime, self.api, limit=20)

    def conversation_sweep(self):
        return [o for o in self.sweep() if o['key'].startswith('conversation:')]

    def test_answered_question_and_ack_leave_the_group_final_answer_stays(self):
        self.saas()
        action = self.start()
        self.reply(action, 'c1', 'waiting', 'Welche Version nutzt du?', '2026-11-29T10:00:00.000Z')
        # The first reply overtakes "The reply will appear here"; the question is still open.
        self.assertEqual(['ack_answered'], [o['reason'] for o in self.sweep()])
        self.reply(action, 'c2', 'completed', 'Behoben in 0.7.288.', '2026-11-29T10:05:00.000Z')
        outcomes = self.sweep()
        self.assertEqual(['superseded'], [o['reason'] for o in outcomes])
        self.assertIn(self.message_id('Welche Version nutzt du?'), self.api.deleted())
        self.assertNotIn(self.message_id('Behoben in 0.7.288.'), self.api.deleted())
        # The delivery receipt stays for settlement and the guard.
        self.assertEqual({'sent'}, {r['state'] for r in self.outbox('conversation:')})
        self.assertEqual(['deleted'], [r['cleared'] for r in self.outbox('conversation:' + action['id'] + ':c1:')])
        self.assertEqual([], self.sweep())
        with database(self.runtime) as db:
            db.execute("UPDATE cuntrol_telegram_actions SET state='verified'")
        self.transport.issues[ISSUE]['status'] = 'in_progress'
        self.assertTrue(self.runtime.settle_conversations())
        self.assertEqual('done', self.transport.issues[ISSUE]['status'])

    def test_question_answered_on_another_channel_is_removed(self):
        self.saas()
        action = self.start()
        self.reply(action, 'c1', 'waiting', 'Darf ich deployen?', '2026-11-29T10:00:00.000Z')
        # A Paperclip system notice is no answer, nor another member's group message.
        self.start(update=3, text='@cuntrol_bot Anderes Thema', sender=100, at='2026-11-29T10:00:30.000Z')
        self.transport.comments.append(dict(id='sys', authorAgentId=None, authorUserId=None,
                                            createdAt='2026-11-29T10:01:00.000Z', body='needs a disposition'))
        self.assertEqual([], self.conversation_sweep())
        # A coordination note by the board credential is no answer either.
        self.transport.comments.append(dict(id='note', authorAgentId=None, authorUserId='local-board',
                                            createdAt='2026-11-29T10:01:30.000Z',
                                            body='ROOT COORDINATION — private execution evidence, not a Telegram reply.'))
        self.assertEqual([], self.conversation_sweep())
        # Veit answers on the Cuntrol card: a board comment whose id is Cuntrol's delivery receipt.
        self.transport.comments.append(dict(id='veit', authorAgentId=None, authorUserId='local-board',
                                            createdAt='2026-11-29T10:02:00.000Z', body='Ja, bitte.'))
        import sqlite3
        with sqlite3.connect(self.state / 'cuntrol.sqlite3') as db:
            db.execute('CREATE TABLE IF NOT EXISTS replies(id TEXT PRIMARY KEY, card TEXT, revision TEXT, '
                       'body TEXT, state TEXT, receipt TEXT, at REAL)')
            db.execute("INSERT INTO replies VALUES('r1','paperclip-issue-x','1','{}','delivered','veit',0)")
        self.assertEqual(['answered_in_cuntrol'], [o['reason'] for o in self.conversation_sweep()])
        self.assertIn(self.message_id('Darf ich deployen?'), self.api.deleted())

    def test_another_members_request_and_reply_leave_the_question_open(self):
        self.saas()
        naima = self.start()
        self.reply(naima, 'c1', 'waiting', 'Naima, welches Gerät?', '2026-11-29T10:00:00.000Z')
        veit = self.start(update=3, text='@cuntrol_bot Status bitte', sender=100, at='2026-11-29T10:30:00.000Z')
        self.reply(veit, 'c2', 'completed', 'Veit, alles läuft.', '2026-11-29T10:40:00.000Z')
        self.assertEqual([], self.conversation_sweep())
        self.assertNotIn(self.message_id('Naima, welches Gerät?'), self.api.deleted())
        # Naima answers in the group herself; once the owner replied to that, the question goes.
        again = self.start(update=4, text='@cuntrol_bot iPhone 15', at='2026-11-29T11:00:00.000Z')
        self.reply(again, 'c3', 'completed', 'Danke, behoben.', '2026-11-29T11:10:00.000Z')
        self.assertEqual([('c1', 'superseded')], [(o['key'].split(':')[2], o['reason'])
                                                   for o in self.conversation_sweep()])

    def test_old_plain_messages_stay_without_a_telegram_call(self):
        self.saas()
        action = self.start()
        self.reply(action, 'c1', 'waiting', 'Welche Version?', '2026-11-29T10:00:00.000Z')
        self.reply(action, 'c2', 'completed', 'Fertig.', '2026-11-29T10:05:00.000Z')
        with database(self.runtime) as db:
            db.execute('UPDATE cuntrol_telegram_outbox SET sent_at=sent_at-60*3600')
        outcomes = self.sweep()
        self.assertEqual({'kept'}, {o['outcome'] for o in outcomes})
        self.assertEqual([], self.api.calls)
        self.assertEqual([], self.sweep())  # decided once

    def test_closed_conversation_retires_its_open_question_not_its_interim(self):
        self.saas()
        first = self.start()
        self.reply(first, 'c1', 'running', 'Ich prüfe das.', '2026-11-29T10:00:00.000Z')
        second = self.start(update=3, text='@cuntrol_bot Noch etwas')
        self.reply(second, 'c2', 'waiting', 'Welches Gerät?', '2026-11-29T10:01:00.000Z')
        self.transport.issues[ISSUE]['status'] = 'done'
        reasons = {(o['key'].split(':')[2] if o['key'].startswith('conversation:') else o['key'], o['reason'])
                   for o in self.sweep()}
        # The interim reply of the first request is overtaken by the second's reply.
        self.assertIn(('c1', 'superseded'), reasons)
        self.assertIn(('c2', 'issue_closed'), reasons)

    def test_running_reply_stays_while_its_final_answer_is_not_delivered(self):
        self.saas()
        action = self.start()
        self.reply(action, 'c1', 'running', 'Danke, ich prüfe.', '2026-11-29T10:00:00.000Z')
        self.transport.issues[ISSUE]['status'] = 'done'
        self.assertNotIn(self.message_id('Danke, ich prüfe.'), [m for m in self.api.deleted()])
        self.assertEqual([], self.conversation_sweep())

    def test_older_question_survives_a_reply_to_a_newer_request_sent_before_it(self):
        self.saas()
        first = self.start()
        second = self.start(update=3, text='@cuntrol_bot Zweite Frage')
        self.reply(second, 'c1', 'completed', 'Zur zweiten Frage: erledigt.', '2026-11-29T10:00:00.000Z')
        self.reply(first, 'c2', 'waiting', 'Zur ersten: welche Datei?', '2026-11-29T10:01:00.000Z')
        self.assertNotIn(self.message_id('Zur ersten: welche Datei?'),
                         [m for o in self.sweep() for m in [o['message_id']]])

    def test_long_question_parts_do_not_supersede_each_other(self):
        self.saas()
        action = self.start()
        from cuntrol.telegram_runtime import MAX_REPLY
        self.reply(action, 'c1', 'waiting', 'x' * (MAX_REPLY + 10), '2026-11-29T10:00:00.000Z')
        self.assertEqual(2, len(self.outbox('conversation:')))
        self.assertEqual([], self.conversation_sweep())

    def test_paperclip_unreadable_changes_nothing(self):
        self.saas()
        action = self.start()
        self.reply(action, 'c1', 'waiting', 'Welche Version?', '2026-11-29T10:00:00.000Z')
        self.transport.issues[ISSUE]['status'] = 'done'
        original = self.transport.__class__.__call__

        def broken(transport, method, path, body=None):
            if method == 'GET' and path.startswith('/issues/'):
                raise TimeoutError('paperclip restarting')
            return original(transport, method, path, body)
        self.transport.__class__.__call__ = broken
        try:
            self.assertEqual([], self.conversation_sweep())
        finally:
            self.transport.__class__.__call__ = original

    def test_rows_from_before_the_column_are_backfilled_once(self):
        self.saas()
        action = self.start()
        self.reply(action, 'c1', 'waiting', 'Welche Version?', '2026-11-29T10:00:00.000Z')
        self.reply(action, 'c2', 'completed', 'Fertig.', '2026-11-29T10:05:00.000Z')
        with database(self.runtime) as db:
            db.execute('UPDATE cuntrol_telegram_outbox SET reply_state=NULL')
        self.assertEqual({'superseded', 'ack_answered'}, {o['reason'] for o in self.sweep()})
        with database(self.runtime) as db:
            self.assertEqual({('c1', 'waiting'), ('c2', 'completed')}, {
                (r['id'].split(':')[2], r['reply_state']) for r in
                db.execute("SELECT id,reply_state FROM cuntrol_telegram_outbox WHERE id LIKE 'conversation:%'")})

    def test_transient_telegram_error_keeps_the_row_for_the_next_pass(self):
        self.saas()
        action = self.start()
        self.reply(action, 'c1', 'waiting', 'Welche Version?', '2026-11-29T10:00:00.000Z')
        self.reply(action, 'c2', 'completed', 'Fertig.', '2026-11-29T10:05:00.000Z')
        self.api.transient.add('deleteMessage')
        self.assertEqual([None], [o['outcome'] for o in self.sweep()])  # the pass ends at once
        self.assertEqual({None}, {r['cleared'] for r in self.outbox('conversation:' + action['id'] + ':c1:')})
        self.api.transient.clear()
        self.assertEqual(2, len(self.sweep()))

    def test_other_chat_of_the_group_is_never_touched(self):
        self.saas()
        action = self.start()
        self.reply(action, 'c1', 'waiting', 'Welche Version?', '2026-11-29T10:00:00.000Z')
        self.reply(action, 'c2', 'completed', 'Fertig.', '2026-11-29T10:05:00.000Z')
        with database(self.runtime) as db:
            db.execute('UPDATE cuntrol_telegram_outbox SET chat_id=-5094599194')
        self.assertEqual([], self.sweep())


@own_tests_only
class ProgressAndPanelCleanupTests(conversation_tests.ConversationRuntimeTests):
    def setUp(self):
        super().setUp()
        self.api = CleanupAPI()

    def row(self, db, identifier, message_id, **extra):
        group = self.store.snapshot()[0]
        values = dict(id=identifier, group_id=group['id'], revision=group['revision'], chat_id=-100,
                      reply_to=0, text='', state='sent', created=time.time(), message_id=message_id,
                      sent_at=time.time() - 3600)
        values.update(extra)
        db.execute('INSERT INTO cuntrol_telegram_outbox(' + ','.join(values) + ') VALUES(' +
                   ','.join('?' * len(values)) + ')', tuple(values.values()))

    def job(self, db, update_id, state):
        group = self.store.snapshot()[0]
        db.execute('''INSERT INTO cuntrol_telegram_jobs(update_id,group_id,revision,chat_id,message_id,sender_id,
            request,state,created) VALUES(?,?,?,?,?,?,?,?,?)''',
            (update_id, group['id'], group['revision'], -100, update_id + 10, 200, '', state, time.time()))

    def test_status_of_a_finished_job_goes_its_reply_stays(self):
        self.saas()
        with database(self.runtime) as db:
            self.job(db, 40, 'held')
            self.row(db, 'progress:40', 900, progress_stage='failed')
            self.job(db, 41, 'completed')
            self.row(db, 'progress:41', 901, progress_stage='replied')  # now the first reply
            self.job(db, 42, 'running')
            self.row(db, 'progress:42', 902, progress_stage='delivered')
            self.job(db, 43, 'completed')
            self.row(db, 'progress:43', 903, progress_stage='delivered')
            self.row(db, 'result:43:0000', None, state='queued')  # will still replace it
        self.assertEqual([900], [o['message_id'] for o in cleanup.sweep(self.runtime, self.api)])

    def test_orphaned_panel_is_unpinned_and_closed(self):
        self.saas()
        group = self.store.snapshot()[0]
        from cuntrol.telegram_panel import init
        with database(self.runtime) as db:
            init(db)
            db.execute('''INSERT INTO cuntrol_telegram_panel(slot,group_id,revision,chat_id,message_id,state,
                content_hash,sent_at,pinned) VALUES('decisions',?,?,-100,2732,'sent','h',?,1)''',
                (group['id'], group['revision'] - 2, time.time() - 50 * 86400))
        self.api.refuse_delete.add(2732)
        self.assertIsNone(self.runtime.codex_bridge)
        self.assertEqual(['stubbed'], [o['outcome'] for o in cleanup.sweep(self.runtime, self.api)])
        self.assertEqual(['unpinChatMessage', 'deleteMessage', 'editMessageText'], [c[0] for c in self.api.calls])
        with database(self.runtime) as db:
            self.assertEqual(0, db.execute('SELECT count(*) FROM cuntrol_telegram_panel').fetchone()[0])

    def test_maintained_panel_is_left_to_its_maintainer(self):
        self.saas()
        group = self.store.snapshot()[0]

        class Bridge:
            group_id = group['id']
        self.runtime.codex_bridge = Bridge()
        self.store.get = (lambda original: lambda gid: dict(original(gid), active_profile='fanclave_codex_thread')
                          )(self.store.get)
        from cuntrol.telegram_panel import init
        with database(self.runtime) as db:
            init(db)
            db.execute('''INSERT INTO cuntrol_telegram_panel(slot,group_id,revision,chat_id,message_id,state,
                content_hash,sent_at,pinned) VALUES('decisions',?,?,-100,2732,'sent','h',?,1)''',
                (group['id'], group['revision'], time.time()))
        self.assertEqual([], cleanup.candidates(self.runtime))

    def test_worker_sweep_runs_at_most_every_interval_and_never_raises(self):
        self.saas()
        calls = []
        original = cleanup.sweep
        cleanup.sweep = lambda *args, **kwargs: calls.append(1) or (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            self.assertEqual([], self.runtime.sweep_obsolete(self.api))
            self.assertEqual([], self.runtime.sweep_obsolete(self.api))
        finally:
            cleanup.sweep = original
        self.assertEqual(1, len(calls))


if __name__ == '__main__':
    unittest.main()
