"""Three priorities (urgent, normal, low) and the owner's hand-set value.

The same rules exist in cuntrol/web/cardfilter.js (tests/cardfilter.cjs) and
android/core/Search.kt + Attention.kt (PrioritySearchTest.kt).
"""
import json
import tempfile
import threading
import unittest
import uuid
from datetime import date, datetime, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

from cuntrol import priority, tidy
from cuntrol import questions as Q
from cuntrol.app_api import AppApi
from cuntrol.server import App, handler_for
from cuntrol.sources import read_records
from cuntrol.store import Store


def card(**updates):
    return dict(dict(id='task:prio', title='Synthetic decision', project='Test', kind='Execution', status='Waiting',
                     outcome='Needs a choice', next='Choose', needs_owner=True, visibility='team', team_safe=True,
                     thread_id='synthetic-owner'), **updates)


class LevelTests(unittest.TestCase):
    def test_old_urgency_values_map_onto_three_levels(self):
        self.assertEqual([priority.source_level(u) for u in ('critical', 'urgent', 'normal', None, 'low', 'bogus')],
                         ['urgent', 'urgent', 'normal', 'normal', 'low', 'normal'])

    def test_hand_set_value_wins(self):
        self.assertEqual('low', priority.effective({'urgency': 'critical', 'priority_manual': 'low'}))
        self.assertEqual('urgent', priority.effective({'urgency': 'critical', 'priority_manual': None}))
        self.assertEqual('normal', priority.effective({'priority_manual': 'nonsense'}))
        self.assertTrue(priority.is_low({'urgency': 'low'}))

    def test_parse(self):
        self.assertEqual([priority.parse(v) for v in ('urgent', 'normal', 'low', None, '')], ['urgent', 'normal', 'low', None, None])
        for bad in ('critical', 'LOW', 1, True, [], {}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                priority.parse(bad)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'state.sqlite3'
        self.store = Store(self.path)
        self.source = card(urgency='urgent')
        self.store.import_cards([self.source, card(id='task:peer'), card(id='task:other')])
        self.revision = self.store.get('task:prio')[1]

    def tearDown(self):
        self.tmp.cleanup()

    def current(self, card_id='task:prio'):
        return next(c for c in self.store.snapshot() if c['id'] == card_id)

    def test_hand_set_priority_is_viewer_state_and_survives_source_rewrites(self):
        before = self.current()
        self.assertIsNone(before['priority_manual'])
        self.assertEqual(['task:prio'], self.store.set_priority('task:prio', self.revision, 'low'))
        lowered = self.current()
        self.assertEqual('low', lowered['priority_manual'])
        for key in ('revision', 'unread', 'changes', 'urgency', 'outcome'):
            self.assertEqual(before[key], lowered[key])
        self.assertEqual((self.source, self.revision), self.store.get('task:prio'))  # body untouched
        self.store.import_cards([dict(self.source, outcome='New evidence'), card(id='task:peer'), card(id='task:other')])
        reopened = Store(self.path)
        current = next(c for c in reopened.snapshot() if c['id'] == 'task:prio')
        self.assertEqual(('low', 'New evidence'), (current['priority_manual'], current['outcome']))
        with self.assertRaises(ValueError):  # the old revision is stale now
            reopened.set_priority('task:prio', self.revision, 'normal')

    def test_choosing_the_source_level_or_none_removes_the_hand_set_value(self):
        self.store.set_priority('task:prio', self.revision, 'normal')
        self.assertEqual('normal', self.current()['priority_manual'])
        self.store.set_priority('task:prio', self.revision, 'urgent')  # the source says urgent
        self.assertIsNone(self.current()['priority_manual'])
        self.store.set_priority('task:prio', self.revision, 'low')
        self.store.set_priority('task:prio', self.revision, None)
        self.assertIsNone(self.current()['priority_manual'])

    def test_group_members_follow_and_bad_requests_change_nothing(self):
        self.store.set_priority('task:prio', self.revision, 'low', also=['task:peer', 'task:missing'])
        self.assertEqual(('low', 'low', None), tuple(self.current(i)['priority_manual'] for i in ('task:prio', 'task:peer', 'task:other')))
        before = self.store.snapshot()
        for args in (('task:prio', 'stale', 'normal'), ('task:missing', self.revision, 'normal'), ('task:prio', self.revision, 'critical')):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.store.set_priority(*args)
        self.assertEqual(before, self.store.snapshot())


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        source = self.root / 'records'
        source.mkdir()
        for record in (card(urgency='critical'), card(id='task:twin'), card(id='task:other', urgency='low')):
            (source / (record['id'].replace(':', '-') + '.json')).write_text(json.dumps(record))
        self.app = App({'sources': [{'path': str(source), 'visibility': 'team'}],
                        'attention_groups': {'task:prio': 'same-decision', 'task:twin': 'same-decision'}}, self.root / 'state')
        self.app.desktop = Mock()
        self.app.desktop.allowed = set()  # no Codex owner needed: priority is viewer state like "seen"
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.app.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def cards(self):
        return {c['id']: c for c in self.app.snapshot()['cards']}

    def post(self, body, csrf=None):
        headers = {'Origin': self.origin, 'Cookie': f'cuntrol={self.app.session}', 'Content-Type': 'application/json',
                   'X-Cuntrol-CSRF': self.app.csrf if csrf is None else csrf}
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        connection.request('POST', '/api/priority', json.dumps(body), headers)
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    def test_snapshot_carries_effective_source_and_hand_set_priority(self):
        cards = self.cards()
        self.assertEqual(('urgent', 'urgent', None), tuple(cards['task:prio'][k] for k in ('priority', 'priority_source', 'priority_manual')))
        self.assertEqual(('normal', 'normal'), (cards['task:twin']['priority'], cards['task:twin']['urgency']))
        self.assertEqual('low', cards['task:other']['priority'])

    def test_setting_a_priority_applies_to_the_attention_group_and_publishes(self):
        before = self.cards()
        version = self.app.version
        status, data = self.post({'card': 'task:prio', 'revision': before['task:prio']['revision'], 'priority': 'low'})
        self.assertEqual((200, {'ok': True}), (status, data))
        self.assertEqual(version + 1, self.app.version)
        after = self.cards()
        self.assertEqual(('low', 'low'), (after['task:prio']['priority'], after['task:twin']['priority']))
        self.assertEqual('low', after['task:other']['priority'])  # not in the group: unchanged
        self.assertEqual(before['task:prio']['revision'], after['task:prio']['revision'])
        self.assertEqual('urgent', after['task:prio']['priority_source'])
        # Back to the source's level: the hand-set value is gone again, for the twin too.
        self.post({'card': 'task:twin', 'revision': after['task:twin']['revision'], 'priority': 'normal'})
        again = self.cards()
        self.assertEqual(('normal', 'normal'), (again['task:prio']['priority'], again['task:twin']['priority']))
        self.assertEqual(('normal', None), (again['task:prio']['priority_manual'], again['task:twin']['priority_manual']))

    def test_refusals(self):
        revision = self.cards()['task:prio']['revision']
        self.assertEqual(403, self.post({'card': 'task:prio', 'revision': revision, 'priority': 'low'}, csrf='')[0])
        for body in ({'card': 'task:prio', 'revision': 'stale', 'priority': 'low'},
                     {'card': 'task:prio', 'revision': revision},
                     {'card': 'task:prio', 'revision': revision, 'priority': 'critical'}):
            with self.subTest(body=body):
                self.assertEqual(409, self.post(body)[0])  # the cockpit answers ValueError with 409
        self.assertEqual('urgent', self.cards()['task:prio']['priority'])


class AppOpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'records').mkdir()
        (self.root / 'records' / 'a.json').write_text(json.dumps(card()))
        (self.root / 'records' / 'b.json').write_text(json.dumps(card(id='task:quiet', title='Unwichtig', urgency='low')))
        self.app = App({'sources': [{'path': str(self.root / 'records'), 'visibility': 'team'}]}, self.root / 'state')
        self.app.desktop = Mock()
        self.app.desktop.allowed = set()
        self.api = AppApi(self.app, start=False)
        self.revision = self.app.store.get('task:prio')[1]

    def tearDown(self):
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def op(self, **extra):
        return dict(op_id=str(uuid.uuid4()), kind='priority', card='task:prio', expected=self.revision, **extra)

    def manual(self):
        return next(c for c in self.app.store.snapshot() if c['id'] == 'task:prio')['priority_manual']

    def test_priority_op_carries_the_level_in_text(self):
        result = self.api.submit(self.op(text='low'))
        self.assertEqual(('done', 'low'), (result['state'], result['result']))
        self.assertEqual('low', self.manual())
        self.assertEqual('done', self.api.submit(self.op(text=''))['state'])  # "" = as the source says
        self.assertIsNone(self.manual())
        self.assertEqual('failed', self.api.submit(self.op(text='critical'))['state'])
        self.assertEqual('conflict', self.api.submit(dict(self.op(text='low'), expected='stale'))['state'])
        self.assertIsNone(self.manual())

    def test_same_op_id_with_another_level_is_refused(self):
        body = self.op(text='low')
        self.api.submit(body)
        self.assertEqual('mismatch', self.api.submit(dict(body, text='urgent'))['result'])
        self.assertEqual('low', self.manual())

    def test_low_cards_never_wake_the_phone(self):
        keys = self.api.push.open_questions()
        self.assertEqual(1, len(keys))
        self.app.store.set_priority('task:prio', self.revision, 'low')
        self.assertEqual(set(), self.api.push.open_questions())


class DesktopQuestionTests(unittest.TestCase):
    """cuntrol/questions.py, the GNOME port of "Für mich"."""

    def cockpit(self, id, **extra):
        return dict({'id': id, 'title': 'Ship it?', 'project': 'Demo', 'kind': 'Task', 'status': 'BLOCKER', 'next': 'Decide',
                     'needs_owner': True, 'choices': [], 'thread_id': 'thread-1', 'visibility': 'team', 'revision': 'r1',
                     'replies': [], 'reply_delivery': {'available': True}, 'unread': True}, **extra)  # unread: only new ones ring

    def test_rank_and_low_cards_never_ring(self):
        today = date(2026, 11, 25)
        due = self.cockpit('due', urgency='critical', due_on='2026-11-25', attention_group='g1')
        calmed = self.cockpit('calmed', urgency='critical', due_on='2026-11-25', priority='normal', attention_group='g2')
        raised = self.cockpit('raised', priority='urgent', attention_group='g3')
        low = self.cockpit('low', urgency='low', attention_group='g4')
        hushed = self.cockpit('hushed', priority='low', attention_group='g5')
        attention = Q.Attention([due, calmed, raised, low, hushed], today=today)
        self.assertEqual([3, 0, 1, -1, -1], [attention.urgency_rank(c) for c in (due, calmed, raised, low, hushed)])
        self.assertFalse(attention.is_due_critical(calmed))
        data = {'inbox': {'cards': []}, 'cockpit': {'cards': [low, calmed, hushed, raised, due]}}
        self.assertEqual(['due', 'raised', 'calmed'], [q['id'] for q in Q.questions_of(data, today=today)])


class SourceAndTidyTests(unittest.TestCase):
    def test_sources_accept_low(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'a.json').write_text(json.dumps(card(urgency='low')))
            [read] = read_records({'sources': [{'name': 'x', 'path': tmp, 'visibility': 'team'}]})
            self.assertEqual('low', read['urgency'])
            Path(tmp, 'a.json').write_text(json.dumps(card(urgency='egal')))
            with self.assertRaisesRegex(ValueError, 'low'):
                read_records({'sources': [{'name': 'x', 'path': tmp, 'visibility': 'team'}]})

    def test_a_card_marked_urgent_by_hand_is_never_parked(self):
        now = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
        old = card(id='gmail:old', verified_at='2026-09-15T08:00:00Z', visibility='private')
        self.assertIsNotNone(tidy.stale_reason(old, now, 30))
        self.assertIsNone(tidy.stale_reason(dict(old, priority_manual='urgent'), now, 30))
        self.assertIsNotNone(tidy.stale_reason(dict(old, urgency='urgent', priority_manual='low'), now, 30))


if __name__ == '__main__':
    unittest.main()
