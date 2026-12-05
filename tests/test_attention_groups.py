"""One decision, several cards: "seen" acts on the whole attention group, archive on identical requests.

"Für mich" shows the cards of one attention group (configured, or identical Paperclip
requests from tidy.duplicate_groups) as one decision. Marking one of them seen must take
the twins along, or the decision comes back on top as soon as the list picks the twin to
show (Veit, 5 Dec 2026: "als gesehen markiert, verschwinden aber nicht"). Priority
already worked this way (tests/test_priority.py). Archive takes identical Paperclip
requests along; configured groups stay card by card.
"""
import json
import tempfile
import threading
import unittest
import uuid
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

from cuntrol import questions as Q
from cuntrol.app_api import AppApi
from cuntrol.server import App, handler_for
from cuntrol.store import Store


def card(**updates):
    return dict(dict(id='task:one', title='Synthetic decision', project='Test', kind='Execution', status='Waiting',
                     outcome='Needs a choice', next='Choose', needs_owner=True, visibility='team', team_safe=True,
                     thread_id='synthetic-owner'), **updates)


def paperclip(suffix, **updates):
    return dict(dict(id='paperclip-attention-issue_thread_interaction-' + suffix, title='Connect Anthropic',
                     project='Paperclip', kind='Execution', status='Waiting', outcome='Connect Anthropic',
                     needs_owner=True, visibility='private'), **updates)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'state.sqlite3')
        self.store.import_cards([card(), card(id='task:twin', outcome='Other text'), card(id='task:other')])
        self.revision = self.store.get('task:one')[1]

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, key):
        return {c['id']: c[key] for c in self.store.snapshot()}

    def test_seen_takes_the_twins_at_their_own_revision(self):
        self.store.mark_seen('task:one', self.revision, also=['task:twin', 'task:missing'])
        self.assertEqual({'task:one': False, 'task:twin': False, 'task:other': True}, self.state('unread'))
        self.store.unmark_seen('task:one', self.revision, also=['task:twin'])
        self.assertEqual({'task:one': True, 'task:twin': True, 'task:other': True}, self.state('unread'))

    def test_a_twin_that_changes_later_is_new_again(self):
        self.store.mark_seen('task:one', self.revision, also=['task:twin'])
        self.store.import_cards([card(), card(id='task:twin', outcome='Changed since'), card(id='task:other')])
        self.assertEqual({'task:one': False, 'task:twin': True, 'task:other': True}, self.state('unread'))

    def test_archive_and_restore_take_the_twins(self):
        self.store.set_archived('task:one', self.revision, True, also=['task:twin', 'task:missing'])
        self.assertEqual({'task:one': True, 'task:twin': True, 'task:other': False}, self.state('archived'))
        self.store.set_archived('task:one', self.revision, False, also=['task:twin'])
        self.assertEqual({'task:one': False, 'task:twin': False, 'task:other': False}, self.state('archived'))

    def test_the_card_itself_must_still_have_the_revision_seen(self):
        before = self.store.snapshot()
        for call in (lambda: self.store.mark_seen('task:one', 'stale', also=['task:twin']),
                     lambda: self.store.set_archived('task:one', 'stale', True, also=['task:twin'])):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(before, self.store.snapshot())

    def test_snapshot_says_when_the_card_last_changed(self):
        first = self.state('changed_at')['task:one']
        self.assertIsInstance(first, float)
        self.store.import_cards([card(), card(id='task:twin', outcome='Other text'), card(id='task:other')])
        self.assertEqual(first, self.state('changed_at')['task:one'])  # same revision: same time
        self.store.import_cards([card(outcome='New'), card(id='task:twin', outcome='Other text'), card(id='task:other')])
        self.assertGreaterEqual(self.state('changed_at')['task:one'], first)


class Server(unittest.TestCase):
    records = ()
    groups = {}
    visibility = 'team'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'records').mkdir()
        for record in self.records:
            (self.root / 'records' / (record['id'].replace(':', '-') + '.json')).write_text(json.dumps(record))
        self.app = App({'sources': [{'path': str(self.root / 'records'), 'visibility': self.visibility}],
                        'attention_groups': self.groups}, self.root / 'state')
        self.app.desktop = Mock()
        self.app.desktop.allowed = {'synthetic-owner'}

    def tearDown(self):
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def cards(self):
        return {c['id']: c for c in self.app.snapshot()['cards']}

    def for_me(self):
        cards = list(self.cards().values())
        now, later, archived = Q.Attention(cards).for_me(cards)
        return [c['id'] for c in now], [c['id'] for c in later], [c['id'] for c in archived]


class HTTPTests(Server):
    records = (card(), card(id='task:twin', outcome='Other text'), card(id='task:other', title='Another decision'))
    groups = {'task:one': 'same-decision', 'task:twin': 'same-decision'}

    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def post(self, route, body):
        headers = {'Origin': self.origin, 'Cookie': f'cuntrol={self.app.session}', 'Content-Type': 'application/json',
                   'X-Cuntrol-CSRF': self.app.csrf}
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        connection.request('POST', route, json.dumps(body), headers)
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    def test_seen_on_one_card_moves_the_whole_decision_below(self):
        shown = self.for_me()[0]
        self.assertEqual(2, len(shown))  # the group and the other decision
        group_card = next(i for i in shown if i in ('task:one', 'task:twin'))
        twin = 'task:twin' if group_card == 'task:one' else 'task:one'
        # Seeing the twin (as the cockpit list or an older client may show it) is enough.
        self.assertEqual(200, self.post('/api/seen', {'card': twin, 'revision': self.cards()[twin]['revision']})[0])
        self.assertEqual({'task:one': False, 'task:twin': False, 'task:other': True},
                         {i: c['unread'] for i, c in self.cards().items()})
        now, later, _ = self.for_me()
        self.assertEqual(['task:other'], now)
        self.assertEqual(1, len(later))
        self.assertEqual(200, self.post('/api/seen', {'card': twin, 'revision': self.cards()[twin]['revision'], 'seen': False})[0])
        self.assertTrue(self.cards()['task:one']['unread'] and self.cards()['task:twin']['unread'])

    def test_archive_leaves_a_configured_group_card_by_card(self):
        # A configured group may join a project card and its task: archiving one must not
        # archive the other by hand (it would leave "Alle" for good). Only identical
        # Paperclip requests go along (AppOpTests).
        revision = self.cards()['task:one']['revision']
        self.assertEqual(200, self.post('/api/archive', {'card': 'task:one', 'revision': revision, 'archived': True})[0])
        self.assertEqual({'task:one': True, 'task:twin': False, 'task:other': False},
                         {i: c['archived'] for i, c in self.cards().items()})
        self.assertEqual(200, self.post('/api/archive', {'card': 'task:one', 'revision': revision, 'archived': False})[0])
        self.assertFalse(any(c['archived'] for c in self.cards().values()))


class AppOpTests(Server):
    """The phone's ops: identical Paperclip requests are grouped without any configuration."""
    records = (paperclip('9455e92f'), paperclip('e729775a'), paperclip('other', title='Something else', outcome='Else'))
    visibility = 'private'

    def setUp(self):
        super().setUp()
        self.api = AppApi(self.app, start=False)
        self.ids = sorted(self.cards())

    def submit(self, kind, card_id, **extra):
        body = dict(op_id=str(uuid.uuid4()), kind=kind, card=card_id, expected=self.cards()[card_id]['revision'], **extra)
        return self.api.submit(body)

    def test_seen_op_marks_the_identical_request_too(self):
        one, two = (i for i in self.ids if 'other' not in i)
        self.assertEqual('done', self.submit('seen', one, flag=True)['state'])
        unread = {i: c['unread'] for i, c in self.cards().items()}
        self.assertEqual((False, False), (unread[one], unread[two]))
        self.assertTrue(next(v for k, v in unread.items() if 'other' in k))
        self.assertEqual(1, len(self.for_me()[0]))  # only the other decision stays on top

    def test_archive_op_takes_the_identical_request_too(self):
        one, two = (i for i in self.ids if 'other' not in i)
        self.assertEqual('done', self.submit('archive', two, flag=True)['state'])
        archived = {i: c['archived'] for i, c in self.cards().items()}
        self.assertEqual((True, True), (archived[one], archived[two]))
        self.assertEqual('done', self.submit('archive', two, flag=False)['state'])
        self.assertFalse(any(c['archived'] for c in self.cards().values()))


if __name__ == '__main__':
    unittest.main()
