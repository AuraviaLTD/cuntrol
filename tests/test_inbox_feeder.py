import json
import tempfile
import unittest
from pathlib import Path

from cuntrol import inbox_feeder as feeder
from cuntrol.sources import read_records

CHAT = 'local_11111111-2222-3333-4444-555555555555'
CLI = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'


def event(kind, content, ts, **extra):
    return json.dumps({'type': kind, 'timestamp': ts, 'message': {'content': content}, **extra})


def human(text, ts):
    return event('user', text, ts, turnOrigin='human', origin={'kind': 'human'})


def wrap(tool_id, ts, ask=None, labels=(), recap='Synthetic recap.'):
    data = {'recap': recap}
    if ask:
        data.update(ask=ask, actions=[{'label': label} for label in labels])
    return event('assistant', [{'type': 'tool_use', 'id': tool_id, 'name': 'mcp__ccd_turn__wrap_up', 'input': data}], ts)


def result(tool_id, text, ts):
    return event('user', [{'type': 'tool_result', 'tool_use_id': tool_id, 'content': text}], ts)


class ChatQuestionTests(unittest.TestCase):
    def test_wrap_up_question_stays_open_until_a_human_answers(self):
        lines = [wrap('t1', '2026-01-01T10:00:00Z', 'Ship it?', ['Yes', 'No']),
                 result('t1', 'Shown in the next-step box.', '2026-01-01T10:00:01Z')]
        questions, recap = feeder.chat_questions(lines)
        self.assertEqual(recap, 'Synthetic recap.')
        self.assertEqual([(q['question'], q['options'], q['open']) for q in questions], [('Ship it?', ['Yes', 'No'], True)])
        questions, _ = feeder.chat_questions(lines + [human('Yes', '2026-01-01T10:05:00Z')])
        self.assertFalse(questions[0]['open'])
        self.assertEqual(questions[0]['answer'], 'Yes')

    def test_injected_turns_and_recaps_do_not_close_a_question(self):
        lines = [wrap('t1', '2026-01-01T10:00:00Z', 'Ship it?'),
                 event('user', 'Another session says hi', '2026-01-01T10:01:00Z', turnOrigin='peer', origin={'kind': 'peer'}),
                 event('user', 'scheduled', '2026-01-01T10:02:00Z', turnOrigin='scheduled'),
                 wrap('t2', '2026-01-01T10:03:00Z')]
        questions, recap = feeder.chat_questions(lines)
        self.assertTrue(questions[0]['open'])

    def test_a_new_question_replaces_an_unanswered_one(self):
        questions, _ = feeder.chat_questions([wrap('t1', '2026-01-01T10:00:00Z', 'First?'),
                                              wrap('t2', '2026-01-01T10:01:00Z', 'Second?')])
        self.assertEqual([q['open'] for q in questions], [False, True])

    def test_each_ask_user_question_becomes_its_own_card(self):
        ask = event('assistant', [{'type': 'tool_use', 'id': 'q1', 'name': 'AskUserQuestion', 'input': {'questions': [
            {'question': 'Colour?', 'options': [{'label': 'Red'}, {'label': 'Blue'}]},
            {'question': 'Size?', 'options': [{'label': 'S'}]}]}}], '2026-01-01T10:00:00Z')
        questions, _ = feeder.chat_questions([ask, '{"partial'])
        self.assertEqual([(q['id'], q['open']) for q in questions], [('q1:0', True), ('q1:1', True)])
        questions, _ = feeder.chat_questions([ask, result('q1', 'Red, S', '2026-01-01T10:01:00Z')])
        self.assertEqual([q['open'] for q in questions], [False, False])


class FeederRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.index = root / 'index'
        self.projects = root / 'projects'
        (self.projects / '-work-shop').mkdir(parents=True)
        self.index.mkdir()
        self.now = 1_800_000_000
        (self.index / f'{CHAT}.json').write_text(json.dumps({
            'sessionId': CHAT, 'cliSessionId': CLI, 'cwd': '/work/shop', 'title': 'Shop chat',
            'lastActivityAt': (self.now - 60) * 1000, 'isArchived': False}))
        self.transcript = self.projects / '-work-shop' / f'{CLI}.jsonl'
        self.transcript.write_text('\n'.join([wrap('t1', '2026-01-01T10:00:00Z', 'Ship it?', ['Yes'])]) + '\n')
        self.bridge_state = root / 'bridge-state.json'
        self.bridge_state.write_text(json.dumps({'health_key': ''}))
        self.todos = []
        self.waiting = []
        self.config = {'records': str(root / 'records'), 'state': str(root / 'state'),
                       'claude': {'index_glob': str(self.index / 'local_*.json'), 'projects_dir': str(self.projects),
                                  'notify_records': str(root / 'notify')},
                       'phantasia': {'enabled': True, 'bridge_state': str(self.bridge_state)}}

    def tearDown(self):
        self.tmp.cleanup()

    def bridge(self, questions):
        todos = self.todos
        waiting = self.waiting

        class Bridge:
            CW = 'https://chatwoot.example'

            def admin_token(self):
                return 'x'

            def open_questions(self, token):
                if isinstance(questions, Exception):
                    raise questions
                return questions

            def http(self, method, url, headers=None, body=None):
                label = body['payload'][0]['values'][0]
                return {'payload': todos if label == 'veit-todo' else waiting if label == 'wartet-auf-sms' else []}
        return Bridge()

    def records(self):
        return {json.loads(p.read_text())['id']: json.loads(p.read_text()) for p in Path(self.config['records']).glob('*.json')}

    def test_writes_valid_private_cards_without_a_reply_route(self):
        question = {'id': 'k1', 'token': 'tok', 'question': 'Refund?', 'options': ['Yes', 'No'], 'recommended': 1}
        status = feeder.run(self.config, self.bridge([({'id': 7, 'meta': {'sender': {'name': 'Ann'}}}, question)]), self.now)
        self.assertEqual((status['claude_open'], status['phantasia_open'], status['errors']), (1, 1, []))
        records = self.records()
        self.assertEqual(set(records), {f'claude:{CHAT}', f'claude:{CHAT}:t1', 'phantasia:7:k1'})
        self.assertEqual(records['phantasia:7:k1']['inbox']['recommended'], 1)
        self.assertEqual(Path(self.config['records']).stat().st_mode & 0o777, 0o700)
        cards = read_records({'intake_thread': '01a05417-bc7e-7b83-80fd-d139198ba42b',
                              'sources': [{'path': self.config['records'], 'visibility': 'private', 'replies': False}]})
        self.assertEqual(len(cards), 3)
        self.assertFalse(any('thread_id' in c or c.get('choices') or 'inbox' in c for c in cards))

    def notify(self, name, at, chat=CHAT, title='Ship the release today? Recommendation: yes',
               status='Waiting', urgency=None):
        """A `cuntrol notify` record as cuntrol/notify.py writes it."""
        folder = Path(self.config['claude']['notify_records'])
        folder.mkdir(exist_ok=True)
        evidence = f'Quelle: cuntrol notify; angelegt {at}' + (f'; chat={chat}' if chat else '')
        record = {'id': f'notify-{name}', 'kind': 'Execution', 'title': title, 'outcome': title, 'status': status,
                  'needs_owner': status != 'Done', 'evidence': evidence, 'verified_at': at}
        if urgency:
            record['urgency'] = urgency
        (folder / f'notify-{name}.json').write_text(json.dumps(record))

    def test_a_question_also_sent_as_notify_gets_no_card(self):
        self.notify('ship', '2026-01-01T09:59:40Z')  # seconds before the question, as CLAUDE.md asks
        status = feeder.run(self.config, self.bridge([]), self.now)
        self.assertEqual((status['claude_open'], status['claude_as_notify']), (0, 1))
        self.assertNotIn(f'claude:{CHAT}:t1', self.records())

    def test_the_hidden_question_lends_its_buttons_to_the_notify_card(self):
        # 28.11.: "Empfehlung: nein, vorerst nicht" on the notify card, while the chat's own
        # buttons ("No, keep as is" / "Yes, plan tunnel") were hidden with its question.
        self.transcript.write_text(wrap('t1', '2026-01-01T10:00:00Z', 'Should veitos take prod jobs?',
                                        ['No, keep as is', 'Yes, plan tunnel']) + '\n')
        self.notify('veitos', '2026-01-01T09:59:40Z', title='Soll veitos Prod-Jobs übernehmen? Empfehlung: nein, vorerst nicht.')
        status = feeder.run(self.config, self.bridge([]), self.now)
        self.assertEqual(status['claude_as_notify'], 1)
        self.assertEqual(status['notify_options'], {'notify-veitos': ['No, keep as is', 'Yes, plan tunnel']})

    def test_a_notify_card_closed_later_keeps_the_question_hidden(self):
        # Answered on the notify card, the chat gets the answer as an injected turn: its own
        # question stays open in the transcript and must not come back after `--done`.
        self.notify('ship', '2026-01-01T09:59:50Z', status='Done')
        feeder.run(self.config, self.bridge([]), self.now)
        self.assertNotIn(f'claude:{CHAT}:t1', self.records())

    def test_within_two_hours_only_the_same_words_hide_a_question(self):
        self.transcript.write_text(wrap('t1', '2026-01-01T10:00:00Z', 'Soll ich die Stromdiagnose heute live deployen?',
                                        ['Ja']) + '\n')
        self.notify('other', '2026-01-01T08:30:00Z', title='Rotate the backup disk? Recommendation: yes')
        feeder.run(self.config, self.bridge([]), self.now)
        self.assertIn(f'claude:{CHAT}:t1', self.records())
        self.notify('deploy', '2026-01-01T08:40:00Z', status='Done',
                    title='Stromdiagnose ist fertig. Darf ich sie live deployen? Empfehlung: ja')
        feeder.run(self.config, self.bridge([]), self.now + 60)
        self.assertNotIn(f'claude:{CHAT}:t1', self.records())

    def test_other_chats_old_cards_and_result_messages_do_not_hide_a_question(self):
        self.notify('other', '2026-01-01T10:00:00Z', chat='local_99999999-2222-3333-4444-555555555555')
        self.notify('nochat', '2026-01-01T10:00:00Z', chat=None)
        self.notify('result', '2026-01-01T10:00:00Z', urgency='low', title='Done: released.')
        self.notify('old', '2026-01-01T07:00:00Z', status='Done')  # three hours before, closed
        self.notify('unrelated', '2026-01-01T06:00:00Z', title='Rotate the backup disk? Recommendation: yes')
        status = feeder.run(self.config, self.bridge([]), self.now)
        self.assertEqual((status['claude_open'], status['claude_as_notify']), (1, 0))
        self.assertIn(f'claude:{CHAT}:t1', self.records())

    def test_an_open_notify_card_with_the_same_words_hides_a_later_question(self):
        self.transcript.write_text(wrap('t1', '2026-01-01T10:00:00Z', 'Soll ich die Stromdiagnose heute live deployen?',
                                        ['Ja']) + '\n')
        self.notify('deploy', '2026-01-01T05:00:00Z',
                    title='Stromdiagnose ist fertig. Darf ich sie live deployen? Empfehlung: ja')
        feeder.run(self.config, self.bridge([]), self.now)
        self.assertNotIn(f'claude:{CHAT}:t1', self.records())
        self.notify('deploy', '2026-01-01T05:00:00Z', status='Done',
                    title='Stromdiagnose ist fertig. Darf ich sie live deployen? Empfehlung: ja')
        feeder.run(self.config, self.bridge([]), self.now + 60)
        self.assertIn(f'claude:{CHAT}:t1', self.records())  # closed hours apart: a new question

    def test_answered_phantasia_question_stays_one_day_and_failures_keep_cards(self):
        question = {'id': 'k1', 'token': 'tok', 'question': 'Refund?', 'options': ['Yes']}
        feeder.run(self.config, self.bridge([({'id': 7}, question)]), self.now)
        status = feeder.run(self.config, self.bridge(OSError('down')), self.now + 60)
        self.assertTrue(status['errors'])
        self.assertTrue(self.records()['phantasia:7:k1']['needs_owner'])
        feeder.run(self.config, self.bridge([]), self.now + 120)
        done = self.records()['phantasia:7:k1']
        self.assertEqual((done['status'], done['needs_owner'], done['inbox']['token']), ('Done', False, None))
        feeder.run(self.config, self.bridge([]), self.now + 120 + feeder.KEEP_ANSWERED + 1)
        self.assertNotIn('phantasia:7:k1', self.records())

    def test_missing_desktop_index_keeps_previous_cards(self):
        feeder.run(self.config, self.bridge([]), self.now)
        (self.index / f'{CHAT}.json').unlink()
        status = feeder.run(self.config, self.bridge([]), self.now + 60)
        self.assertTrue(any('Claude' in e for e in status['errors']))
        self.assertIn(f'claude:{CHAT}:t1', self.records())

    def test_a_chat_that_cannot_be_read_keeps_its_cards(self):
        feeder.run(self.config, self.bridge([]), self.now)
        self.transcript.unlink()
        feeder.run(self.config, self.bridge([]), self.now + 60)
        self.assertIn(f'claude:{CHAT}:t1', self.records())
        (self.index / f'{CHAT}.json').write_text('{broken')
        feeder.run(self.config, self.bridge([]), self.now + 120)
        self.assertIn(f'claude:{CHAT}:t1', self.records())

    def test_an_answer_in_a_later_transcript_closes_the_question(self):
        meta = json.loads((self.index / f'{CHAT}.json').read_text())
        later = 'ffffffff-bbbb-cccc-dddd-eeeeeeeeeeee'
        meta['lastAssistantCliSessionId'] = later
        (self.index / f'{CHAT}.json').write_text(json.dumps(meta))
        (self.projects / '-work-shop' / f'{later}.jsonl').write_text(human('Yes, ship', '2026-01-01T11:00:00Z') + '\n')
        status = feeder.run(self.config, self.bridge([]), self.now)
        self.assertEqual(status['claude_open'], 0)

    def test_todos_and_alerts_become_cards_and_close(self):
        self.todos.append({'id': 9, 'meta': {'sender': {'name': 'Ann'}}, 'custom_attributes': {'phantasia_todo': json.dumps(
            [{'id': 't1', 'kind': 'shipment', 'text': 'Send the top', 'answer': 'Yes', 'at': 1_799_000_000}])}})
        self.todos.append({'id': 10, 'custom_attributes': {'phantasia_todo': json.dumps({'id': 'old', 'question': 'Refund?', 'answer': '1) Yes'})}})
        self.bridge_state.write_text(json.dumps({'health_key': 'WhatsApp getrennt: neu koppeln|Phantasia lief nicht'}))
        status = feeder.run(self.config, self.bridge([]), self.now)
        self.assertEqual((status['todo_open'], status['alarm_open'], status['errors']), (2, 2, []))
        records = self.records()
        self.assertEqual(records['todo:9:t1']['inbox']['answer'], 'Yes')
        self.assertEqual(records['todo:10:old']['title'], 'Refund?')
        alarms = [r for r in records.values() if r['inbox']['type'] == 'alarm']
        self.assertEqual({a['urgency'] for a in alarms}, {'critical'})
        self.todos.clear()
        self.bridge_state.write_text(json.dumps({'health_key': ''}))
        feeder.run(self.config, self.bridge([]), self.now + 60)
        records = self.records()
        self.assertFalse(records['todo:9:t1']['needs_owner'])
        self.assertTrue(all(not r['needs_owner'] for r in records.values() if r['inbox']['type'] == 'alarm'))
        cards = read_records({'sources': [{'path': self.config['records'], 'visibility': 'private', 'replies': False}]})
        self.assertEqual(len(cards), len(records))

    def test_orders_waiting_for_sms_are_shown_but_never_need_the_owner(self):
        self.waiting.append({'id': 11, 'custom_attributes': {'phantasia_sms_text': '#6932: M -> L\nPlease change the existing order.'}})
        status = feeder.run(self.config, self.bridge([]), self.now)
        self.assertEqual((status['sms_waiting'], status['errors']), (1, []))
        card = self.records()['sms:11']
        self.assertEqual((card['title'], card['needs_owner'], card['inbox']['type']), ('#6932: M -> L', False, 'sms_wait'))
        self.waiting.clear()
        feeder.run(self.config, self.bridge([]), self.now + 60)
        self.assertEqual(self.records()['sms:11']['status'], 'Done')

    def test_unchanged_cards_are_not_rewritten(self):
        feeder.run(self.config, self.bridge([]), self.now)
        path = next(Path(self.config['records']).glob('claude_*t1.json'))
        before = path.stat().st_mtime_ns
        feeder.run(self.config, self.bridge([]), self.now + 5)
        self.assertEqual(path.stat().st_mtime_ns, before)


if __name__ == '__main__':
    unittest.main()


class NotifyMatchTests(unittest.TestCase):
    def test_two_cards_seconds_apart_take_the_question_that_shares_their_words(self):
        # 08.12.: shipment and energy label were sent 10 s apart; the shipment buttons landed on the label card.
        cards = [
            {'id': 'notify-label', 'open': True, 'at': 1010.0,
             'words': feeder.words('EU-Energielabel: Auravia in EPREL registrieren und Lichtstrom messen lassen?')},
            {'id': 'notify-shipment', 'open': True, 'at': 1000.0,
             'words': feeder.words('Shipment 3 bei Trustloops: Express nach Geroskipou buchen oder Spediteur anfragen?')},
        ]
        question = {'question': 'Shipment 3: Express buchen oder erst einen Spediteur anfragen?', 'asked_at': 1012.0}
        self.assertEqual(feeder.asked_as_notify(question, cards), 'notify-shipment')
