import json
import tempfile
import threading
import time
import unittest
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path

from cuntrol import questions as Q
from cuntrol.server import App, handler_for


def sync(inbox=(), cards=(), demo=False):
    return {'inbox': {'cards': list(inbox)}, 'cockpit': {'cards': list(cards), 'demo': demo}}


def support(id='phantasia:1:q', token='t1', **extra):
    card = {'id': id, 'type': 'phantasia', 'needs_owner': True, 'kind': 'Execution', 'title': 'Refund?',
            'question': 'Refund the order?', 'options': ['Refund', 'Decline'], 'recommended': 1, 'case': 12,
            'customer': 'Fictional Ltd', 'instance_key': 'inst-' + token, 'urgency': 'normal'}
    card.update(extra)
    return card


def cockpit(id='task:1', **extra):
    card = {'id': id, 'title': 'Ship it?', 'project': 'Demo', 'kind': 'Task', 'status': 'BLOCKER', 'next': 'Decide',
            'needs_owner': True, 'choices': ['Nein, warten', 'Ja, freigeben'], 'thread_id': 'thread-1',
            'visibility': 'team', 'revision': 'rev1', 'replies': [], 'reply_delivery': {'available': True}, 'unread': True}
    card.update(extra)
    return card


class RuleTests(unittest.TestCase):
    """The same open questions as the Android app (Questions.kt, Attention.kt)."""

    def test_support_question_is_answerable_with_its_options(self):
        [q] = Q.questions_of(sync([support()]), 'http://127.0.0.1:1')
        self.assertEqual(q['url'].split('/inbox/')[0], 'https://cuntrol.lol')  # loopback has no browser login
        [q] = Q.questions_of(sync([support()]), 'http://127.0.0.1:1', open_base='http://127.0.0.1:1')
        self.assertEqual((q['channel'], q['answer'], q['options'], q['recommended']), (Q.SUPPORT, 'support', ['Refund', 'Decline'], 1))
        self.assertEqual(q['title'], 'NEBULITE Support · C12 · Fictional Ltd')
        self.assertEqual(q['text'], 'Refund the order?')
        self.assertEqual(q['url'], 'http://127.0.0.1:1/inbox/#phantasia%3A1%3Aq')
        self.assertEqual(q['key'], 'i:' + Q.sha('inst-t1'))

    def test_answered_hidden_and_non_question_inbox_cards_stay_quiet(self):
        cards = [support('a', sent={'result': 'saved'}), support('b', dismissed=True), support('c', needs_owner=False),
                 support('d', kind='Project'), support('e', type='claude-chat'), support('f', type='sms_wait'),
                 support('g', type='something-new'), support('h', sent={'result': 'failed'})]
        self.assertEqual([q['id'] for q in Q.questions_of(sync(cards))], ['h'])  # a failed send is open again

    def test_claude_questions_open_the_chat_and_alarms_can_be_hidden(self):
        claude = {'id': 'claude:x', 'type': 'claude', 'needs_owner': True, 'title': 'Deploy?', 'chat_title': 'Chat',
                  'options': ['A', 'B'], 'instance_key': 'k'}
        alarm = {'id': 'alarm:1', 'type': 'alarm', 'needs_owner': True, 'title': 'Down', 'outcome': 'Since 10:00', 'instance_key': 'a'}
        c, a = Q.questions_of(sync([claude, alarm]))
        self.assertEqual((c['answer'], c['open_chat'], c['title'], c['options']), (None, True, 'Claude · Chat', ['A', 'B']))
        self.assertEqual((a['answer'], a['dismiss'], a['urgent'], a['text']), (None, True, True, 'Down\nSince 10:00'))

    def test_cockpit_decision_orders_choices_and_pins_the_revision(self):
        [q] = Q.questions_of(sync(cards=[cockpit(replies=[{'id': 'r0', 'revision': 'old', 'state': 'delivered'}])]))
        self.assertEqual((q['channel'], q['answer'], q['expected'], q['known']), (Q.COCKPIT, 'reply', 'rev1', ['r0']))
        self.assertEqual(q['options'], ['Ja, freigeben', 'Nein, warten'])  # positive first, as on the card
        self.assertEqual(q['text'], 'Ship it?\nDecide')

    def test_the_detail_window_gets_the_whole_card_not_the_banner_again(self):
        claude = {'id': 'claude:x', 'type': 'claude', 'needs_owner': True, 'title': 'Deploy?', 'chat_title': 'Chat',
                  'project': 'demo', 'outcome': 'Build is green, staging checked.', 'next': 'Im Chat beantworten.',
                  'instance_key': 'k', 'asked_at': '2026-12-10T07:07:43Z'}
        [c] = Q.questions_of(sync([claude]))
        info = dict(c['info'])
        self.assertEqual(info['Stand'], 'Build is green, staging checked.')
        self.assertNotIn('Frage', info)  # the question itself is already the window's text
        self.assertTrue(info['Gefragt'].startswith('10.12.2026'))
        card = cockpit(outcome='Ship it?', details='Asked in chat X.', evidence='Quelle: cuntrol notify',
                       source_url='https://example.test/thread', waiting_on='Veit',
                       attachments=[{'type': 'image', 'title': 'Shot', 'url': '/files/a.png'}, {'type': 'metrics'}])
        [q] = Q.questions_of(sync(cards=[card]), 'http://127.0.0.1:1', open_base='http://127.0.0.1:1')
        info = dict(q['info'])
        self.assertNotIn('Stand', info)  # same as the title
        self.assertEqual((info['Details'], info['Quelle'], info['Wartet auf']), ('Asked in chat X.', 'Quelle: cuntrol notify', 'Veit'))
        self.assertEqual(q['links'], [['Quelle öffnen', 'https://example.test/thread'], ['Shot', 'http://127.0.0.1:1/files/a.png']])

    def test_links_open_on_the_public_address_media_load_from_loopback(self):
        card = cockpit(source_url='http://127.0.0.1:18882/inbox/#x', attachments=[
            {'type': 'image', 'title': 'Shot', 'url': '/api/attachments/a'},
            {'type': 'file', 'title': 'Dev', 'url': 'http://127.0.0.1:8765/'},
            {'type': 'file', 'title': 'Fremd', 'url': '//evil.example/x'}])
        [q] = Q.questions_of(sync(cards=[card]), 'http://127.0.0.1:18882')
        self.assertTrue(q['url'].startswith('https://cuntrol.lol/?view=inbox'))
        self.assertEqual(q['links'], [['Quelle öffnen', 'https://cuntrol.lol/inbox/#x'],
                                      ['Shot', 'https://cuntrol.lol/api/attachments/a'], ['Dev', 'http://127.0.0.1:8765/']])
        self.assertEqual([m['url'] for m in q['media']], ['http://127.0.0.1:18882/api/attachments/a'])

    def test_pictures_and_videos_to_approve_come_as_media_by_their_checked_type(self):
        card = {'attachments': [
            {'type': 'image', 'url': '/api/attachments/a?scope=private', 'title': 'blatt.png'},
            {'type': 'file', 'url': '/api/attachments/b?scope=private', 'name': 'x.webp', 'mime': 'image/webp'},
            {'type': 'video', 'url': '/api/attachments/c?scope=private', 'alt': 'clip.mp4'},
            {'type': 'file', 'url': '/api/attachments/d?scope=private', 'name': 'take.mov', 'mime': 'video/quicktime'},
            {'type': 'file', 'url': '/api/attachments/e?scope=private', 'name': 'a.pdf', 'mime': 'application/pdf'},
            {'type': 'file', 'url': '/api/attachments/f?scope=private', 'name': 'x.svg.png', 'mime': 'image/svg+xml'},
            {'type': 'image', 'url': 'https://elsewhere.example/x.png'},
        ]}
        media = Q._media('http://127.0.0.1:18882', card)
        self.assertEqual([(m['kind'], m['name']) for m in media],
                         [('image', 'blatt.png'), ('image', 'x.webp'), ('video', 'clip.mp4'), ('video', 'take.mov')])
        self.assertEqual(media[2]['mime'], 'video/mp4')
        self.assertTrue(all(m['url'].startswith('http://127.0.0.1:18882/api/attachments/') for m in media))
        client = Q.Client('http://127.0.0.1:18882', '/nonexistent')
        self.assertIsNone(client.fetch('http://elsewhere.example/api/attachments/a'))
        self.assertIsNone(client.fetch('http://127.0.0.1:18882/app/api/sync'))

    def test_cockpit_cards_that_are_not_owner_questions(self):
        cards = [cockpit('done', status='Done'), cockpit('archived', archived=True),
                 cockpit('working', codex={'state': 'active'}),
                 cockpit('answered', replies=[{'id': 'r', 'revision': 'rev1', 'state': 'delivered'}]),
                 cockpit('pending', replies=[{'id': 'r', 'revision': 'rev1', 'state': 'queued'}]),
                 cockpit('normal', needs_owner=False)]
        self.assertEqual(Q.questions_of(sync(cards=cards)), [])

    def test_no_reply_route_or_paperclip_form_means_open_only(self):
        a, b = Q.questions_of(sync(cards=[cockpit('a', reply_delivery={'available': False}),
                                          cockpit('b', paperclip_questions=[{'id': 1}], attention_group='g2')]))
        self.assertEqual((a['answer'], a['options'], b['answer']), (None, [], None))

    def test_paperclip_form_is_offered_like_in_the_app(self):
        # Attention.paperclipFormOpen in Attention.kt; PaperclipFormTest covers the same cases.
        decision = 'paperclip-attention-issue_thread_interaction-11111111-2222-4333-8444-555555555555'
        form = {'paperclip_confirmation': {'prompt': 'Go?', 'accept': 'Yes', 'reject': 'No', 'reject_requires_reason': False}}
        a = Q.Attention([])
        reply = lambda state, revision='rev1': {'id': 'x', 'revision': revision, 'state': state}
        self.assertTrue(a.paperclip_form_open(cockpit(decision, **form)))
        self.assertFalse(a.paperclip_form_open(cockpit(decision, reply_delivery={'available': False}, **form)))
        self.assertFalse(a.paperclip_form_open(cockpit(decision, source_error='stale', **form)))
        self.assertFalse(a.paperclip_form_open(cockpit(decision, paperclip_questions=[])))
        self.assertFalse(a.paperclip_form_open(cockpit(decision)))
        self.assertFalse(a.paperclip_form_open(cockpit(decision, replies=[reply('delivered')], **form)))
        unclear = cockpit(decision, revision='rev2', replies=[reply('unknown')], **form)
        self.assertFalse(a.paperclip_form_open(unclear))
        self.assertIsNotNone(a.unresolved_native_reply(unclear))
        self.assertTrue(a.paperclip_form_open(cockpit(decision, replies=[reply('blocked')], **form)))
        # Rung but not answerable from the desktop: the answer field stays closed.
        self.assertFalse(a.can_reply(cockpit(decision, **form)))

    def test_for_me_puts_seen_and_archived_decisions_below_and_rings_only_new_ones(self):
        # Attention.forMe in Attention.kt and forMeSplit in web/app.js split the same way.
        new = cockpit('new', attention_group='g-new')
        seen = cockpit('seen', unread=False, attention_group='g-seen')
        parked = cockpit('parked', archived=True, unread=False, attention_group='g-parked',
                         parked={'state': 'parked', 'reason': 'seit 30 Tagen unverändert', 'at': 1})
        twin = cockpit('twin', archived=True, attention_group='g-new')  # the same decision, archived elsewhere
        done = cockpit('done', unread=False, status='Done', attention_group='g-done')
        cards = [seen, new, parked, twin, done]
        now, later, archived = Q.Attention(cards).for_me(cards)
        self.assertEqual(([c['id'] for c in now], [c['id'] for c in later], [c['id'] for c in archived]),
                         (['new'], ['seen'], ['parked']))
        self.assertEqual([q['id'] for q in Q.questions_of(sync(cards=cards))], ['new'])
        # A new revision from the writer makes the card unread again: it is back on top and rings.
        changed = dict(seen, unread=True, revision='rev2')
        now, later, _ = Q.Attention([changed, new]).for_me([changed, new])
        self.assertEqual(({c['id'] for c in now}, later), ({'new', 'seen'}, []))

    def test_for_me_keeps_a_seen_live_codex_request_on_top(self):
        # A Codex task blocked on Veit right now never hides under "Für später", seen or not.
        codex = {'state': 'waiting_input', 'requests': [{'id': 1}]}
        blocked = cockpit('blocked', unread=False, needs_owner=False, codex=codex, attention_group='g-blocked')
        seen = cockpit('seen', unread=False, attention_group='g-seen')
        now, later, _ = Q.Attention([blocked, seen]).for_me([blocked, seen])
        self.assertEqual(([c['id'] for c in now], [c['id'] for c in later]), (['blocked'], ['seen']))
        answered = dict(blocked, codex=dict(codex, requests=[{'id': 1, 'response': {'state': 'delivered'}}]))
        self.assertEqual(Q.Attention([answered]).for_me([answered])[0], [])

    def test_group_at_work_and_due_critical_ranking(self):
        cards = [cockpit('busy', attention_group='g'), cockpit('worker', needs_owner=False, attention_group='g', codex={'state': 'active'}),
                 cockpit('later', attention_group='g3'),
                 cockpit('due', urgency='critical', due_on='2026-01-01', attention_group='g4')]
        qs = Q.questions_of(sync(cards=cards), today=date(2026, 1, 2))
        self.assertEqual([q['id'] for q in qs], ['due', 'later'])
        self.assertTrue(qs[0]['urgent'])

    def test_answers_sent_from_here_stay_out_until_the_sync_shows_them(self):
        self.assertEqual(Q.questions_of(sync([support()], [cockpit()]), answered_here={('phantasia:1:q', 'inst-t1'), ('task:1', 'rev1')}), [])

    def test_choice_tone(self):
        self.assertEqual([Q.choice_tone(c) for c in ('Ja, bitte', 'Nein', 'Später', 'Ich brauche das nicht')],
                         ['positive', 'negative', 'neutral', 'negative'])


class PlanTests(unittest.TestCase):
    def q(self, key):
        return {'key': key}

    def test_first_run_is_quiet_then_new_questions_ring(self):
        post, withdraw, notified = Q.plan({}, [self.q('a')], first_run=True, now=100)
        self.assertEqual((post, withdraw, notified), ([], set(), {'a': 100}))
        post, withdraw, notified = Q.plan(notified, [self.q('a'), self.q('b')], first_run=False, now=200)
        self.assertEqual(([q['key'] for q in post], withdraw, notified), (['b'], set(), {'a': 200, 'b': 200}))

    def test_closed_questions_are_withdrawn_and_remembered_for_two_days(self):
        post, withdraw, notified = Q.plan({'a': 100, 'b': 100}, [self.q('b')], first_run=False, now=200)
        self.assertEqual((post, withdraw, notified), ([], {'a'}, {'a': 100, 'b': 200}))
        post, _, _ = Q.plan(notified, [self.q('a'), self.q('b')], first_run=False, now=300)
        self.assertEqual(post, [])  # back after one missing feeder run: no second ring
        _, _, notified = Q.plan(notified, [self.q('b')], first_run=False, now=100 + 2 * 86400 + 1)
        self.assertEqual(set(notified), {'b'})


class OpTests(unittest.TestCase):
    def test_support_answer_by_option_or_text(self):
        [q] = Q.questions_of(sync([support()]))
        op = Q.answer_op(q, option=1)
        self.assertEqual((op['kind'], op['card'], op['expected'], op['option'], op['known_replies']),
                         ('inbox_answer', 'phantasia:1:q', 'inst-t1', 1, []))
        self.assertEqual(Q.answer_op(q, text='  Ask for a photo ')['text'], 'Ask for a photo')
        self.assertEqual(Q.answer_label(q, option=1), '2) Decline')
        for bad in (dict(option=2), dict(option=True), dict(text=''), dict(text='x' * 2001)):
            with self.assertRaises(ValueError):
                Q.answer_op(q, **bad)

    def test_cockpit_choice_is_sent_as_its_label(self):
        [q] = Q.questions_of(sync(cards=[cockpit()]))
        op = Q.answer_op(q, option=0)
        self.assertEqual((op['kind'], op['text'], op['expected']), ('reply', 'Ja, freigeben', 'rev1'))
        self.assertNotEqual(op['op_id'], Q.answer_op(q, option=0)['op_id'])

    def test_open_and_dismiss_only_where_offered(self):
        [q] = Q.questions_of(sync([support()]))
        for make in (Q.open_op, Q.dismiss_op):
            with self.assertRaises(ValueError):
                make(q)


class ClientTests(unittest.TestCase):
    """The client against a real cockpit with fictional data and a stubbed decision page."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.root = Path(self.tmp.name)
        (root / 'records').mkdir()
        (root / 'inbox-records').mkdir()
        (root / 'records' / 'card.json').write_text(json.dumps(dict(
            id='task:desk', title='Desktop decision', project='Test', status='BLOCKER', outcome='o', next='Choose',
            thread_id='owner', visibility='team', team_safe=True, needs_owner=True, choices=['Ja', 'Nein'])))
        self.write_support('tokA')
        self.fetched = []
        self.app = App({'demo': True, 'sources': [{'path': str(root / 'records'), 'visibility': 'team'}],
                        'inbox': {'state': str(root / 'inbox-state'), 'records': str(root / 'inbox-records'),
                                  'phantasia_decide_url': 'https://decide.example/hook', 'open_command': ['true'],
                                  '_fetch': self.fetch}}, root / 'state')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.client = Q.Client(self.url, root / 'state' / 'access-token', timeout=5)

    def tearDown(self):
        self.app.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def fetch(self, url):
        self.fetched.append(url)
        return 200, 'Gespeichert ✓'

    def write_support(self, token):
        (self.root / 'inbox-records' / 'support.json').write_text(json.dumps({
            'id': 'phantasia:9:q1', 'kind': 'Execution', 'title': 'Refund?', 'project': 'NEBULITE Support',
            'visibility': 'private', 'status': 'Waiting', 'needs_owner': True,
            'inbox': {'type': 'phantasia', 'case': 9, 'token': token, 'options': ['Yes', 'No'],
                      'question': 'Refund the fictional order?', 'asked_at': '2026-01-01T10:00:00Z'}}))

    def questions(self):
        data, _ = self.client.sync()
        return {q['id']: q for q in Q.questions_of(data, self.client.url)}

    def test_login_sync_and_not_modified(self):
        data, changed = self.client.sync()
        self.assertTrue(changed)
        self.assertEqual(self.client.csrf, self.app.csrf)
        self.assertEqual(self.client.sync(), (data, False))
        qs = self.questions()
        self.assertEqual(set(qs), {'task:desk', 'phantasia:9:q1'})

    def test_support_answer_goes_once_through_the_ledger(self):
        q = self.questions()['phantasia:9:q1']
        op = Q.answer_op(q, option=0)
        self.assertEqual(self.client.deliver(op)['state'], 'done')
        self.assertEqual(self.client.deliver(op)['state'], 'done')  # same op id: the ledger answers, nothing new
        self.assertEqual(len(self.fetched), 1)
        self.assertIn('a=0', self.fetched[0])
        self.assertNotIn('phantasia:9:q1', self.questions())

    def test_follow_up_question_refuses_the_old_answer(self):
        q = self.questions()['phantasia:9:q1']
        self.write_support('tokB')  # Phantasia asks again under the same id
        result = self.client.deliver(Q.answer_op(q, option=1))
        self.assertEqual((result['state'], result['result']), ('conflict', 'changed'))
        self.assertEqual(self.fetched, [])

    def test_cockpit_reply_and_stale_csrf(self):
        q = self.questions()['task:desk']
        self.client.csrf = 'stale'
        result = self.client.deliver(Q.answer_op(q, option=0))
        self.assertEqual((result['state'], result['result']), ('done', 'demo'))
        self.assertEqual(self.client.csrf, self.app.csrf)
        self.assertNotIn('task:desk', self.questions())

    def test_lost_response_asks_the_ledger_instead_of_sending_again(self):
        q = self.questions()['phantasia:9:q1']
        op = Q.answer_op(q, option=0)
        real = self.client._open

        def lose(method, path, body=None, headers=None):
            result = real(method, path, body, headers)
            if path == '/app/api/op':
                raise Q.Unclear('timeout')  # it arrived; only the answer was lost
            return result
        self.client._open = lose
        result = self.client.deliver(op)
        self.assertEqual(result['state'], 'done')
        self.assertEqual(len(self.fetched), 1)

    def test_unseen_op_after_a_lost_request_goes_again(self):
        q = self.questions()['phantasia:9:q1']
        op = Q.answer_op(q, option=0)
        real, calls = self.client._open, []

        def drop(method, path, body=None, headers=None):
            if path == '/app/api/op' and not calls:
                calls.append(1)
                raise Q.Unclear('reset')  # never reached the ledger
            return real(method, path, body, headers)
        self.client._open = drop
        self.assertEqual(self.client.deliver(op)['state'], 'done')
        self.assertEqual(len(self.fetched), 1)

    def test_inbox_counts_and_cockpit_events(self):
        self.assertEqual(self.client.counts()['open'], 1)
        stop, seen = threading.Event(), []

        def listen():
            for _ in self.client.events(stop):
                seen.append(time.time())
                if len(seen) == 2:
                    stop.set()
        thread = threading.Thread(target=listen, daemon=True)
        thread.start()
        deadline = time.time() + 5
        while not seen and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(seen), 1)  # the current revision on connect
        self.app.changed()  # a cockpit card changed
        thread.join(5)
        self.assertEqual(len(seen), 2)

    def test_wrong_key_and_closed_port(self):
        (self.root / 'wrong').write_text('nope')
        with self.assertRaises(Q.LoginFailed):
            Q.Client(self.url, self.root / 'wrong').sync()
        with self.assertRaises(Q.LoginFailed):
            Q.Client(self.url, self.root / 'missing').sync()
        with self.assertRaises(Q.Unreachable):
            Q.Client('http://127.0.0.1:9', self.root / 'state' / 'access-token', timeout=2).sync()


if __name__ == '__main__':
    unittest.main()
