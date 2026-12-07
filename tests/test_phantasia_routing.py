import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuntrol import inbox_feeder as feeder
from cuntrol import phantasia_routing as routing

FIXTURES = Path(__file__).parent / 'fixtures'
QUESTIONS = json.loads((FIXTURES / 'phantasia_owner_questions_20261128.json').read_text())['questions']
TODOS = json.loads((FIXTURES / 'phantasia_todos_20261128.json').read_text())['todos']
B_RULES = {'supplier_question', 'support_info', 'unsubscribe', 'order_change_same_price'}


def verdict(q):
    return routing.classify_question({'question': q['question'], 'options': q['options'], 'recommended': q['recommended']})


class ClassificationOnTheRealSample(unittest.TestCase):
    """89 Phantasia owner questions of 21.-28.11.2026, anonymized; `gold` was set by hand."""

    def test_no_question_that_needs_veit_is_routed(self):
        wrong = [(q['id'], verdict(q)['rule'], verdict(q)['rec']) for q in QUESTIONS if q['gold'] == 'A' and verdict(q)['cls'] == 'B']
        self.assertEqual(wrong, [])

    def test_most_level_b_questions_are_found(self):
        gold = [q for q in QUESTIONS if q['gold'] == 'B']
        found = [q['id'] for q in gold if verdict(q)['cls'] == 'B']
        self.assertEqual((len(QUESTIONS), len(gold)), (89, 18))
        self.assertGreaterEqual(len(found), 16, [q['id'] for q in gold if q['id'] not in found])
        self.assertTrue(all(verdict(q)['rule'] in B_RULES for q in gold if q['id'] in found))

    def test_launch_days_and_after(self):
        """For the expected effect: questions from 24.11. on (after the launch backlog of 21.-23.11.)."""
        later = [q for q in QUESTIONS if q['day'] >= '2026-11-24']
        self.assertEqual(len(later), 20)
        self.assertEqual(sum(verdict(q)['cls'] == 'B' for q in later), 2)

    def test_every_refund_stays_with_veit_while_the_regelwerk_has_no_refund_rule(self):
        self.assertEqual(routing.REFUND_RULES, ())
        q = {'question': 'Powerbank fehlte im Paket.', 'options': ['Erstattung 19,90 € für die Powerbank', 'Nichts tun']}
        self.assertEqual((verdict({**q, 'recommended': 0})['cls'], verdict({**q, 'recommended': 0})['rule']), ('A', 'refund_without_rule'))
        big = {'question': 'Rock kam nie an.', 'options': ['Erstattung 199 € ausführen', 'Nachforschung'], 'recommended': 0}
        self.assertEqual(verdict(big)['rule'], 'refund')

    def test_an_explicit_refund_rule_would_allow_only_up_to_50_eur(self):
        rule = {'name': 'test', 'pattern': re.compile('powerbank fehlte', re.I), 'max_eur': 50}
        with mock.patch.object(routing, 'REFUND_RULES', (rule,)):
            small = {'question': 'Powerbank fehlte im Paket.', 'options': ['Erstattung 19,90 € ausführen', 'Nichts'], 'recommended': 0}
            large = {'question': 'Powerbank fehlte im Paket.', 'options': ['Erstattung 59,90 € ausführen', 'Nichts'], 'recommended': 0}
            self.assertEqual(verdict(small)['cls'], 'B')
            self.assertEqual(verdict(large)['cls'], 'A')

    def test_money_goods_promises_and_owner_topics_stay_a(self):
        cases = [
            ('SMS nach Express-Preis fragen und den Aufpreis per Zahlungslink schicken', 'money_goods_commitment'),
            ('Bei SMS Sendungsnachweis anfordern und neues Paket nach Ort schicken lassen', 'money_goods_commitment'),
            ('Reconnect selbst durchführen und danach beim Lager nachhaken', 'owner_only'),
            ('Bei @handle nachfragen und den Kunden informieren', 'third_party'),
            ('Freundlich absagen', 'money_goods_commitment'),
        ]
        for option, rule in cases:
            self.assertEqual((verdict({'question': 'Wie weiter?', 'options': [option, 'Nichts'], 'recommended': 0})['rule']), rule, option)
        q = {'question': 'DHL-Nachforschung?', 'options': ['Nachforschung bei DHL über SMS starten', 'x'], 'recommended': 0}
        self.assertEqual(verdict(q)['cls'], 'B')
        self.assertEqual(routing.classify_question({**q, 'owner_action': 'refund_or_money'})['cls'], 'A')
        self.assertEqual(verdict({**q, 'question': 'Kunde droht mit Anwalt. DHL-Nachforschung?'})['rule'], 'legal')

    def test_the_recommended_option_is_judged_and_alternatives_are_recorded(self):
        q = {'question': 'Paket nicht angekommen.', 'options': ['Erstattung 205,90 €', 'Nachforschungsauftrag bei DHL über SMS starten'], 'recommended': 1}
        v = verdict(q)
        self.assertEqual((v['cls'], v['rec_index'], v['alt_money_goods']), ('B', 1, True))


class FakePaperclip:
    def __init__(self, fail=False):
        self.issues, self.comments, self.fail = {}, [], fail

    def create_issue(self, body):
        if self.fail:
            raise routing.RoutingError('Paperclip nicht erreichbar (URLError)')
        key = body['idempotencyKey']
        for issue in self.issues.values():
            if issue['key'] == key:
                return issue
        n = len(self.issues) + 1
        issue = {'id': f'00000000-0000-0000-0000-{n:012d}', 'identifier': f'AUR-{900 + n}', 'status': body['status'], 'key': key, 'body': body}
        self.issues[issue['id']] = issue
        return issue

    def get_issue(self, issue_id):
        if self.fail:
            raise routing.RoutingError('down')
        return self.issues[issue_id]

    def comment(self, issue_id, body, request_key):
        if self.fail:
            raise routing.RoutingError('down')
        self.comments.append((issue_id, body))
        return {'id': f'c{len(self.comments)}'}


def conv(cid, todos, name='Ann Beispiel', email='ann@example.org'):
    return {'id': cid, 'meta': {'sender': {'name': name, 'email': email}}, 'labels': ['veit-todo'],
            'custom_attributes': {'phantasia_todo': json.dumps(todos)}}


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config_path = root / 'routing.json'
        self.cfg = {'routing_config': str(self.config_path), 'routing_state_dir': str(root / 'state')}
        self.now = 1_800_000_000
        self.write(todos='live', todos_since=self.now - 100, b_questions='shadow')

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, **values):
        self.config_path.write_text(json.dumps(values))

    def test_an_instruction_from_a_cuntrol_alert_card_reaches_nebulite_owner_once(self):
        pc = FakePaperclip()
        state_file = Path(self.cfg['routing_state_dir']) / 'routing-state.json'
        first = routing.owner_instruction(2989, 'Antwort in C2989 nicht zugestellt', 'fix das!', 'rid-1', now=self.now,
                                          client=pc, feeder_cfg=self.cfg)
        self.assertEqual(first, 'AUR-901')
        body = next(iter(pc.issues.values()))['body']
        self.assertIn('fix das!', body['description'])
        self.assertIn('Antwort in C2989 nicht zugestellt', body['description'])
        self.assertEqual(body['assigneeAgentId'], routing.DEFAULTS['agent_id'])
        again = routing.owner_instruction(2989, 'Antwort in C2989 nicht zugestellt', 'fix das!', 'rid-1', now=self.now,
                                          client=pc, feeder_cfg=self.cfg)
        self.assertEqual((again, len(pc.issues)), ('AUR-901', 1), 'the same request never makes a second issue')
        self.assertFalse(state_file.exists(), 'the feeder alone writes the routing state')

    def test_an_instruction_goes_onto_the_open_case_issue(self):
        pc = FakePaperclip()
        self.tick(pc, todo_convs=[conv(7, [{'id': 't1', 'text': 'Code schicken', 'at': self.now}])])
        issue = next(iter(pc.issues.values()))
        self.assertEqual(routing.owner_instruction(7, 'Phantasia bearbeitet C7 immer wieder', 'Label setzen', 'rid-2',
                                                   now=self.now, client=pc, feeder_cfg=self.cfg), issue['identifier'])
        self.assertEqual(len(pc.issues), 1)
        self.assertIn('Label setzen', pc.comments[-1][1])

    def tick(self, pc, questions=None, todo_convs=None, now=None):
        return routing.tick(self.cfg, questions, todo_convs, now or self.now, client=pc)

    def test_one_issue_per_case_later_todos_become_comments(self):
        pc = FakePaperclip()
        c = conv(7, [{'id': 'q1', 'kind': 'goods_or_shipping', 'text': 'Veit-Entscheidung umsetzen: Kabel für ann@example.org schicken',
                      'answer': '1) Kabel schicken', 'at': self.now - 10},
                     {'id': 'm1', 'kind': 'goods_or_shipping', 'text': 'Kabel an Ann, Musterstraße 4, 10115 Berlin, +49 170 1234567', 'at': self.now - 5}])
        routed = self.tick(pc, todo_convs=[c])
        self.assertEqual(len(pc.issues), 1)
        issue = next(iter(pc.issues.values()))
        self.assertEqual((issue['body']['assigneeAgentId'], issue['body']['projectId'], issue['body']['status']),
                         (routing.DEFAULTS['agent_id'], routing.DEFAULTS['project_id'], 'todo'))
        text = issue['body']['title'] + issue['body']['description']
        for secret in ('ann@example.org', 'Musterstraße', '10115', '1234567', 'Ann'):
            self.assertNotIn(secret, text)
        self.assertIn('veit-todo', text)
        self.assertEqual(set(routed.todos), {(7, 'q1:' + str(self.now - 10)), (7, 'm1:' + str(self.now - 5))})
        self.assertEqual(routed.todos[(7, 'm1:' + str(self.now - 5))][0], 'AUR-901')
        # same run again: nothing new
        self.tick(pc, todo_convs=[c])
        self.assertEqual((len(pc.issues), len(pc.comments)), (1, 0))
        # a later to-do in the same case: comment on the open issue
        c2 = conv(7, json.loads(c['custom_attributes']['phantasia_todo']) + [{'id': 'm2', 'text': 'Tracking nachreichen', 'at': self.now + 30}])
        self.tick(pc, todo_convs=[c2], now=self.now + 60)
        self.assertEqual((len(pc.issues), len(pc.comments)), (1, 1))
        # closed issue: the next to-do gets a new issue
        issue['status'] = 'done'
        c3 = conv(7, json.loads(c2['custom_attributes']['phantasia_todo']) + [{'id': 'm3', 'text': 'Noch etwas', 'at': self.now + 90}])
        self.tick(pc, todo_convs=[c3], now=self.now + 120)
        self.assertEqual(len(pc.issues), 2)

    def test_only_todos_since_the_switch_are_routed(self):
        pc = FakePaperclip()
        old = conv(8, [{'id': 'old', 'text': 'Alt', 'at': self.now - 10_000}])
        routed = self.tick(pc, todo_convs=[old])
        self.assertEqual((pc.issues, routed.todos), ({}, {}))
        self.write(todos='live', todos_since=self.now - 100, backfill=True)
        routed = self.tick(pc, todo_convs=[old])
        self.assertEqual(len(routed.todos), 1)

    def test_a_case_with_a_new_todo_goes_over_whole(self):
        pc = FakePaperclip()
        mixed = conv(30, [{'id': 'old', 'text': 'Alte Aufgabe', 'at': self.now - 10_000}, {'id': 'new', 'text': 'Neue Aufgabe', 'at': self.now - 1}])
        only_old = conv(31, [{'id': 'old', 'text': 'Alt', 'at': self.now - 10_000}])
        routed = self.tick(pc, todo_convs=[mixed, only_old])
        self.assertEqual(set(routed.todos), {(30, 'old:' + str(self.now - 10_000)), (30, 'new:' + str(self.now - 1))})
        body = next(iter(pc.issues.values()))['body']['description']
        self.assertIn('Alte Aufgabe', body)
        self.assertIn('Neue Aufgabe', body)

    def test_backfill_is_slow(self):
        self.write(todos='live', todos_since=self.now - 100, backfill=True)
        pc = FakePaperclip()
        convs = [conv(40 + i, [{'id': 'x', 'text': 'Alt', 'at': self.now - 10_000 - i}]) for i in range(6)]
        self.assertEqual(len(self.tick(pc, todo_convs=convs).todos), 2)
        self.assertEqual(len(self.tick(pc, todo_convs=convs).todos), 4)
        self.assertEqual(len(self.tick(pc, todo_convs=convs).todos), 4)   # 4 not started yet

    def test_a_burst_like_27_11_never_reaches_veit(self):
        """17 to-dos in 12 cases within 20 minutes; the agent starts one issue every 10 minutes."""
        pc = FakePaperclip()
        todos = [(i % 12, self.now + 70 * i) for i in range(17)]
        shown_to_veit = 0
        for minute in range(0, 40):
            t = self.now + 60 * minute
            convs = {}
            for case, at in todos:
                if at <= t:
                    convs.setdefault(case, []).append({'id': f'{case}-{at}', 'text': 'Tun', 'at': at})
            routed = self.tick(pc, todo_convs=[conv(500 + c, items) for c, items in convs.items()], now=t)
            shown_to_veit += sum((500 + c, routing.todo_key(i)) not in routed.todos for c, items in convs.items() for i in items)
            started = [i for i in pc.issues.values() if i['status'] == 'todo'][:1] if minute % 10 == 9 else []
            for issue in started:
                issue['status'] = 'in_progress'
        self.assertEqual(shown_to_veit, 0)
        self.assertEqual((len(pc.issues), len(routed.todos)), (12, 17))

    def test_paperclip_down_keeps_everything_with_veit(self):
        routed = self.tick(FakePaperclip(fail=True), todo_convs=[conv(9, [{'id': 'a', 'text': 'Tun', 'at': self.now}])])
        self.assertEqual(routed.todos, {})
        self.assertTrue(routed.summary['errors'])

    def test_pacing_limits_new_issues(self):
        self.write(todos='live', todos_since=None, max_new_issues_per_run=2, max_waiting_issues=3)
        pc = FakePaperclip()
        convs = [conv(10 + i, [{'id': 'x', 'text': 'Tun', 'at': self.now - i}]) for i in range(5)]
        self.assertEqual(len(self.tick(pc, todo_convs=convs).todos), 2)
        self.assertEqual(len(self.tick(pc, todo_convs=convs).todos), 3)   # 3 waiting now
        self.assertEqual(len(self.tick(pc, todo_convs=convs).todos), 3)
        for issue in pc.issues.values():
            issue['status'] = 'in_progress'
        self.assertEqual(len(self.tick(pc, todo_convs=convs, now=self.now + routing.STATUS_TTL).todos), 5)

    def test_the_real_todo_sample_gives_one_issue_per_case(self):
        self.write(todos='live', todos_since=None, max_new_issues_per_run=100, max_waiting_issues=100)
        by_case = {}
        for i, t in enumerate(TODOS):
            by_case.setdefault(t['case'], []).append({'id': t['id'], 'kind': t['kind'], 'text': 'Aufgabe ' + t['id'], 'at': self.now - 1000 + i})
        convs = [conv(1000 + n, items) for n, items in enumerate(by_case.values())]
        pc = FakePaperclip()
        routed = self.tick(pc, todo_convs=convs)
        self.assertEqual((len(TODOS), len(by_case), len(pc.issues), len(routed.todos)), (74, 51, 51, 74))

    def test_switch_off_is_the_rollback(self):
        pc = FakePaperclip()
        self.tick(pc, todo_convs=[conv(11, [{'id': 'a', 'text': 'Tun', 'at': self.now}])])
        self.assertEqual(len(routing.confirmed(self.cfg).todos), 1)
        self.write(todos='off', b_questions='off')
        self.assertEqual(routing.confirmed(self.cfg).todos, {})
        self.assertEqual(self.tick(pc, todo_convs=[]).todos, {})

    def test_shadow_logs_b_questions_and_routes_nothing(self):
        pc = FakePaperclip()
        q = {'id': 'k1', 'token': 'tok', 'question': 'Paket nicht angekommen', 'asked_at': self.now - 50,
             'options': ['Nachforschungsauftrag bei DHL über SMS starten und Kunden informieren', 'Erstattung 205,90 €'], 'recommended': 0}
        a = {'id': 'k2', 'token': 't2', 'question': 'Rock fehlt', 'options': ['Erstattung 199 €', 'Nichts'], 'recommended': 0}
        routed = self.tick(pc, questions=[(conv(12, []), q), (conv(13, []), a)])
        self.assertEqual((routed.questions, pc.issues, routed.summary['logged'], routed.summary['b_open']), ({}, {}, 2, 1))
        log = [json.loads(line) for line in (Path(self.cfg['routing_state_dir']) / 'routing-shadow.jsonl').read_text().splitlines()]
        self.assertEqual([(e['cid'], e['cls']) for e in log], [(12, 'B'), (13, 'A')])
        self.assertNotIn('tok', json.dumps(log))
        self.tick(pc, questions=[(conv(12, []), q)])
        self.assertEqual(len((Path(self.cfg['routing_state_dir']) / 'routing-shadow.jsonl').read_text().splitlines()), 2)

    def test_live_b_question_goes_to_the_case_issue(self):
        self.write(todos='live', todos_since=self.now - 100, b_questions='live')
        pc = FakePaperclip()
        q = {'id': 'k1', 'token': 'secrettoken42', 'question': 'Paket nicht angekommen',
             'options': ['Nachforschungsauftrag bei DHL über SMS starten und Kunden informieren', 'Erstattung 205,90 €'], 'recommended': 0}
        routed = self.tick(pc, questions=[(conv(14, []), q)])
        self.assertEqual(list(routed.questions), [(14, 'k1:secrettoken42')])
        body = next(iter(pc.issues.values()))['body']['description']
        self.assertNotIn('secrettoken42', body)
        self.assertIn('phantasia_question', body)
        self.assertIn('&text=Stufe%20B%20%28NEBULITE_Owner%29%3A%20', body)

    def test_a_level_b_decision_by_the_agent_is_not_called_veits(self):
        items = [{'key': 'a:1', 'text': 'Veit-Entscheidung umsetzen: Freitext: Stufe B (NEBULITE_Owner): SMS fragen', 'answer': '', 'at': None, 'kind': ''}]
        self.assertIn('nicht Veit', routing.issue_body(1, {'id': 1}, items))

    def test_compare_reads_the_owner_answer(self):
        entries = [{'cid': 1, 'logged_at': 100, 'asked_at': 90, 'rec_index': 0, 'cls': 'B', 'rule': 'r', 'rec': 'x'},
                   {'cid': 2, 'logged_at': 100, 'asked_at': 90, 'rec_index': 0, 'cls': 'B', 'rule': 'r', 'rec': 'x'},
                   {'cid': 3, 'logged_at': 100, 'asked_at': 90, 'rec_index': 1, 'cls': 'A', 'rule': 'r', 'rec': 'x'}]
        notes = {1: [{'private': True, 'content': 'Veit-Entscheidung: 1) Nachforschung', 'created_at': 120}],
                 2: [{'private': True, 'content': 'Veit-Entscheidung: Freitext: anders', 'created_at': 120}],
                 3: [{'private': False, 'content': 'Veit-Entscheidung: 2) x', 'created_at': 120}]}
        rows = routing.compare(entries, lambda cid: notes[cid])
        self.assertEqual([r['answer'] for r in rows], ['Empfehlung', 'Freitext', 'offen'])
        self.assertIn('Veit wählte 1× die Empfehlung', routing._report(rows))

    def test_a_name_opening_the_text_is_scrubbed_too(self):
        c = {'id': 5, 'meta': {'sender': {'name': 'cr4szz', 'email': 'cr4szz@example.org'}}}
        items = [{'key': 'a:1', 'text': 'Christian (cr4szz@example.org, #6939) meldet einen Fehler. Christian bitten, Details zu schicken.', 'answer': '', 'at': None, 'kind': ''}]
        text = routing.issue_title(5, c, items) + routing.issue_body(5, c, items)
        self.assertNotIn('Christian', text)
        self.assertNotIn('cr4szz', text)
        self.assertIn('#6939', text)
        shop = [{'key': 'b:1', 'text': 'Shopify-Bestellung #6932 (Kunde): Variante ändern', 'answer': '', 'at': None, 'kind': ''}]
        self.assertIn('Shopify-Bestellung', routing.issue_title(5, c, shop))

    def test_todo_key_matches_health_js(self):
        self.assertEqual(routing.todo_key({'id': 'C1-m2-v', 'at': 1764300000}), 'C1-m2-v:1764300000')
        self.assertEqual(routing.todo_key({'id': 'old'}), 'old:undefined')
        self.assertEqual(routing.todo_key({'id': None, 'at': 5.0}), 'null:5')


def answered(cid, answer, at, qid='C1-m5-v', todos=None, done_at=0, name='Ann Beispiel'):
    attrs = {'phantasia_owner_answer': answer, 'phantasia_owner_answer_at': at, 'phantasia_done_at': done_at,
             'phantasia_question': json.dumps({'id': qid, 'token': 'secret-token', 'question': f'{name} wartet auf die Rechnung. Wie weiter?',
                                               'options': ['A', 'B'], 'owner_action': 'promise_followup', 'asked_at': at - 600})}
    if todos is not None:
        attrs['phantasia_todo'] = json.dumps(todos)
    return {'id': cid, 'meta': {'sender': {'name': name, 'email': 'ann@example.org'}}, 'labels': ['veit-entscheidung'], 'custom_attributes': attrs}


class AnswerSafetyNet(RoutingTests):
    """05.12.2026, C3080/AUR-783: Veit answered, Phantasia's write failed, the answer reached nobody."""

    def setUp(self):
        super().setUp()
        self.write(todos='live', todos_since=self.now - 100, b_questions='shadow', answers='live', answers_since=self.now - 10_000)

    def tick_answers(self, pc, convs, now=None, todo_convs=None):
        calls = []

        def source():
            calls.append(1)
            return convs
        routed = routing.tick(self.cfg, None, todo_convs, now or self.now, client=pc, answer_source=source)
        return routed, len(calls)

    def test_an_unhandled_answer_reaches_nebulite_owner_once(self):
        pc = FakePaperclip()
        c = answered(31, '1) Neue Rechnung nur an die Bestell-E-Mail senden', self.now - 2000)
        routed, _ = self.tick_answers(pc, [c])
        self.assertEqual(routed.summary.get('answers_routed'), 1)
        issue = next(iter(pc.issues.values()))
        text = issue['body']['title'] + issue['body']['description']
        self.assertIn('Neue Rechnung nur an die Bestell-E-Mail senden', text)
        self.assertIn('nicht umgesetzt', text)
        for secret in ('Ann', 'ann@example.org', 'secret-token'):
            self.assertNotIn(secret, text)
        # later runs: nothing twice
        self.tick_answers(pc, [c], now=self.now + 400)
        self.tick_answers(pc, [c], now=self.now + 800)
        self.assertEqual((len(pc.issues), len(pc.comments)), (1, 0))

    def test_a_name_opening_the_question_is_scrubbed(self):
        pc = FakePaperclip()
        c = answered(38, '1) Ja', self.now - 2000, name='insta_handle_38')
        q = json.loads(c['custom_attributes']['phantasia_question'])
        q['question'] = 'Kathrin (#6875, Instagram C38) will die Tasche tauschen. Wie weiter?'
        c['custom_attributes']['phantasia_question'] = json.dumps(q)
        self.tick_answers(pc, [c])
        issue = next(iter(pc.issues.values()))
        self.assertNotIn('Kathrin', issue['body']['title'] + issue['body']['description'])
        self.assertIn('#6875', issue['body']['description'])

    def test_an_open_case_issue_gets_a_comment(self):
        pc = FakePaperclip()
        self.tick(pc, todo_convs=[conv(32, [{'id': 'm1', 'text': 'Rechnung schicken', 'at': self.now - 50}])], now=self.now - 1000)
        self.assertEqual(len(pc.issues), 1)
        self.tick_answers(pc, [answered(32, '1) Ja', self.now - 1900)])
        self.assertEqual((len(pc.issues), len(pc.comments)), (1, 1))
        self.assertIn('nicht umgesetzt', pc.comments[0][1])

    def test_phantasias_own_chance_first(self):
        pc = FakePaperclip()
        routed, _ = self.tick_answers(pc, [answered(33, '1) Ja', self.now - 600)])
        self.assertEqual(len(pc.issues), 0)
        # 30 minutes after the answer it goes over
        self.tick_answers(pc, [answered(33, '1) Ja', self.now - 600)], now=self.now + 1300)
        self.assertEqual(len(pc.issues), 1)

    def test_answers_before_the_cutoff_or_already_handled_stay_put(self):
        pc = FakePaperclip()
        old = answered(34, '1) Ja', self.now - 20_000)
        acted = answered(35, '1) Ja', self.now - 5000, done_at=self.now - 4000)
        as_todo = answered(36, '1) Ja', self.now - 5000, qid='C36-m9-v', todos=[{'id': 'C36-m9-v', 'text': 'Veit-Entscheidung umsetzen: 1) Ja', 'at': self.now - 4900}])
        self.tick_answers(pc, [old, acted, as_todo])
        self.assertEqual(len(pc.issues), 0)

    def test_checked_every_few_minutes_and_off_is_off(self):
        pc = FakePaperclip()
        _, n1 = self.tick_answers(pc, [])
        _, n2 = self.tick_answers(pc, [], now=self.now + 60)
        _, n3 = self.tick_answers(pc, [], now=self.now + 400)
        self.assertEqual((n1, n2, n3), (1, 0, 1))
        self.write(todos='live', todos_since=self.now - 100, b_questions='shadow', answers='off')
        _, n4 = self.tick_answers(pc, [answered(37, '1) Ja', self.now - 5000)], now=self.now + 2000)
        self.assertEqual((n4, len(pc.issues)), (0, 0))

    def test_chatwoot_down_is_retried(self):
        pc = FakePaperclip()

        def broken():
            raise OSError('down')
        routed = routing.tick(self.cfg, None, None, self.now, client=pc, answer_source=broken)
        self.assertTrue(routed.summary.get('errors'))
        _, n = self.tick_answers(pc, [], now=self.now + 60)
        self.assertEqual(n, 1)


class FeederIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.now = 1_800_000_000
        (root / 'routing.json').write_text(json.dumps({'todos': 'live', 'todos_since': self.now - 100, 'b_questions': 'shadow'}))
        self.config = {'records': str(root / 'records'), 'state': str(root / 'feeder'), 'claude': {'enabled': False},
                       'phantasia': {'enabled': True, 'bridge_state': str(root / 'bridge.json'), 'sms_wait': False, 'alerts': False,
                                     'routing_config': str(root / 'routing.json'), 'routing_state_dir': str(root / 'state')}}
        self.todos = []
        self.questions = []

    def tearDown(self):
        self.tmp.cleanup()

    def bridge(self):
        test = self

        class Bridge:
            CW = 'https://chatwoot.example'

            def admin_token(self):
                return 'x'

            def open_questions(self, token):
                return test.questions

            def http(self, method, url, headers=None, body=None):
                return {'payload': test.todos if body['payload'][0]['values'][0] == 'veit-todo' else []}
        return Bridge()

    def records(self):
        return {json.loads(p.read_text())['id']: json.loads(p.read_text()) for p in Path(self.config['records']).glob('*.json')}

    def test_a_routed_todo_never_becomes_an_owner_card(self):
        self.todos.append(conv(20, [{'id': 'new', 'text': 'Tun', 'at': self.now - 1}, {'id': 'old', 'text': 'Alt', 'at': self.now - 10_000}]))
        self.todos.append(conv(25, [{'id': 'old', 'text': 'Alt', 'at': self.now - 10_000}]))
        pc = FakePaperclip()
        with mock.patch.object(routing, 'CLIENT', lambda api, company: pc):
            status = feeder.run(self.config, self.bridge(), self.now)
        self.assertEqual((status['errors'], status['todo_open'], len(pc.issues)), ([], 1, 1))
        # case 20 has a new to-do and goes over whole; case 25 only has an old one and waits for the backfill
        self.assertEqual(set(self.records()), {'todo:25:old'})

    def test_paperclip_down_keeps_the_card(self):
        self.todos.append(conv(21, [{'id': 'new', 'text': 'Tun', 'at': self.now - 1}]))
        with mock.patch.object(routing, 'CLIENT', lambda api, company: FakePaperclip(fail=True)):
            status = feeder.run(self.config, self.bridge(), self.now)
        self.assertEqual((status['errors'], status['todo_open']), ([], 1))
        self.assertTrue(status['routing']['errors'])
        self.assertTrue(self.records()['todo:21:new']['needs_owner'])

    def test_an_open_card_routed_later_shows_one_day_as_handed_over(self):
        self.todos.append(conv(22, [{'id': 'a', 'text': 'Tun', 'at': self.now - 10_000}]))
        pc = FakePaperclip()
        with mock.patch.object(routing, 'CLIENT', lambda api, company: pc):
            feeder.run(self.config, self.bridge(), self.now)
            self.assertTrue(self.records()['todo:22:a']['needs_owner'])
            Path(self.config['phantasia']['routing_config']).write_text(json.dumps({'todos': 'live', 'todos_since': None}))
            feeder.run(self.config, self.bridge(), self.now + 60)
            card = self.records()['todo:22:a']
            self.assertEqual((card['status'], card['needs_owner'], card['next']), ('Done', False, 'An NEBULITE_Owner übergeben (AUR-901).'))
            feeder.run(self.config, self.bridge(), self.now + 60 + feeder.KEEP_ANSWERED + 1)
        self.assertNotIn('todo:22:a', self.records())

    def test_shadow_mode_keeps_b_questions_with_veit(self):
        q = {'id': 'k1', 'token': 'tok', 'question': 'Paket nicht angekommen', 'options': ['Nachforschungsauftrag bei DHL über SMS starten', 'x'], 'recommended': 0}
        self.questions.append(({'id': 23}, q))
        with mock.patch.object(routing, 'CLIENT', lambda api, company: FakePaperclip()):
            status = feeder.run(self.config, self.bridge(), self.now)
            self.assertEqual((status['phantasia_open'], status['routing']['b_open']), (1, 1))
            Path(self.config['phantasia']['routing_config']).write_text(json.dumps({'todos': 'live', 'b_questions': 'live'}))
            status = feeder.run(self.config, self.bridge(), self.now + 60)
        self.assertEqual(status['phantasia_open'], 0)
        self.assertEqual(self.records()['phantasia:23:k1']['status'], 'Done')

    def test_without_routing_config_nothing_changes(self):
        del self.config['phantasia']['routing_config']
        self.todos.append(conv(24, [{'id': 'new', 'text': 'Tun', 'at': self.now - 1}]))
        status = feeder.run(self.config, self.bridge(), self.now)
        self.assertEqual((status['todo_open'], 'routing' in status), (1, False))


if __name__ == '__main__':
    unittest.main()


class CuntrolTargetTests(unittest.TestCase):
    """Since 07.12.2026: target cuntrol, one low-priority notify card per case instead of a Paperclip issue."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.records = root / 'records'
        self.config_path = root / 'routing.json'
        self.cfg = {'routing_config': str(self.config_path), 'routing_state_dir': str(root / 'state')}
        self.now = 1_800_000_000
        self.config_path.write_text(json.dumps({'todos': 'live', 'todos_since': self.now - 100, 'b_questions': 'shadow',
                                                'answers': 'off', 'target': 'cuntrol'}))
        patcher = mock.patch.object(routing, 'client_for', lambda cfg: routing.CuntrolCards(self.records))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def card(self, cid):
        return json.loads((self.records / f'notify-phantasia-c{cid}.json').read_text())

    def test_a_todo_becomes_one_quiet_card_and_no_paperclip_call(self):
        with mock.patch.object(routing, 'CLIENT', side_effect=AssertionError('no Paperclip')):
            routed = routing.tick(self.cfg, None, [conv(7, [{'id': 't1', 'text': 'Code schicken', 'at': self.now}])], self.now)
        card = self.card(7)
        self.assertEqual((card['urgency'], card['status'], card['project']), ('low', 'Waiting', 'NEBULITE'))
        self.assertIn('Code schicken', card['details'])
        self.assertIn('cuntrol notify --done phantasia-C7', card['details'])
        self.assertTrue(card['source_url'].endswith('/conversations/7'))
        self.assertEqual(list(routed.todos.values())[0][0], 'notify-phantasia-c7')

    def test_a_later_todo_is_added_to_the_open_card_once(self):
        routing.tick(self.cfg, None, [conv(7, [{'id': 't1', 'text': 'Code schicken', 'at': self.now}])], self.now)
        todos = [{'id': 't1', 'text': 'Code schicken', 'at': self.now}, {'id': 't2', 'text': 'Label drucken', 'at': self.now + 5}]
        routing.tick(self.cfg, None, [conv(7, todos)], self.now + 10)
        routing.tick(self.cfg, None, [conv(7, todos)], self.now + 20)
        details = self.card(7)['details']
        self.assertEqual(details.count('Label drucken'), 1)
        self.assertEqual(len(list(self.records.glob('*.json'))), 1)

    def test_a_done_card_is_opened_again_by_a_new_todo(self):
        from cuntrol import notify
        routing.tick(self.cfg, None, [conv(7, [{'id': 't1', 'text': 'Code schicken', 'at': self.now}])], self.now)
        notify.done('phantasia-C7', self.records)
        routing.tick(self.cfg, None, [conv(7, [{'id': 't2', 'text': 'Neu: Tracking senden', 'at': self.now + 700}])], self.now + 700)
        card = self.card(7)
        self.assertEqual(card['status'], 'Waiting')
        self.assertIn('Tracking senden', card['details'])

    def test_an_old_paperclip_issue_in_the_state_does_not_block_a_card(self):
        state_dir = Path(self.cfg['routing_state_dir'])
        state_dir.mkdir(parents=True)
        (state_dir / 'routing-state.json').write_text(json.dumps({'version': 1, 'shadow': {}, 'cases': {'7': {
            'issues': [{'id': 'b0a1c2d3-0000-4000-8000-000000000000', 'identifier': 'AUR-1', 'status': 'blocked'}],
            'todos': {}, 'questions': {}}}}))
        routing.tick(self.cfg, None, [conv(7, [{'id': 't1', 'text': 'Code schicken', 'at': self.now}])], self.now)
        self.assertIn('Code schicken', self.card(7)['details'])

    def test_a_cuntrol_card_instruction_lands_on_the_case_card(self):
        ident = routing.owner_instruction(2989, 'Antwort in C2989 nicht zugestellt', 'fix das!', 'rid-1', now=self.now,
                                          feeder_cfg=self.cfg)
        self.assertEqual(ident, 'notify-phantasia-c2989')
        self.assertIn('fix das!', self.card(2989)['details'])

    def test_b_questions_live_needs_paperclip(self):
        self.config_path.write_text(json.dumps({'target': 'cuntrol', 'b_questions': 'live'}))
        with self.assertRaises(ValueError):
            routing.load_config(self.config_path)
