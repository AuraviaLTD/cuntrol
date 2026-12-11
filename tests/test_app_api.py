import json
import tempfile
import time
import unittest
import urllib.error
import uuid
from pathlib import Path
import unittest.mock
from unittest.mock import Mock

from cuntrol.app_api import CRYPTO, AppApi
from cuntrol.server import App


def op(kind, card, expected, **extra):
    return dict(op_id=str(uuid.uuid4()), kind=kind, card=card, expected=expected, **extra)


class AppApiTests(unittest.TestCase):
    """The app's op ledger: each op id acts at most once, and only on the card the owner saw."""

    def test_a_claude_message_goes_through_the_ledger_once(self):
        chat = 'local_11111111-2222-3333-4444-555555555555'
        body = op('claude_message', chat, '-', text='Bitte deployen')
        with unittest.mock.patch('cuntrol.claude_chats.send', return_value=('running', 'Claude arbeitet.')) as send:
            first = self.api.submit(body)
            again = self.api.submit(body)
        self.assertEqual((first['state'], first['result']), ('done', 'running'))
        self.assertEqual(again['state'], 'done')
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[1:], (chat, 'Bitte deployen', body['op_id']))
        bad = self.api.submit(op('claude_message', 'task:app', '-', text='x'))
        self.assertEqual(bad['state'], 'failed')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'records').mkdir()
        (self.root / 'inbox-records').mkdir()
        self.card = dict(id='task:app', title='Synthetic decision', project='Test', status='BLOCKER', outcome='Waiting',
                         next='Choose', thread_id='owner', visibility='team', team_safe=True, needs_owner=True)
        self.write_card(self.card)
        self.write_phantasia('tokA')
        self.write_claude()
        self.fetched = []
        self.fetch_result = (200, 'Gespeichert ✓')
        self.app = App({'sources': [{'path': str(self.root / 'records'), 'visibility': 'team'}],
                        'inbox': {'state': str(self.root / 'inbox-state'), 'records': str(self.root / 'inbox-records'),
                                  'phantasia_decide_url': 'https://decide.example/hook', 'open_command': ['true'],
                                  '_fetch': self.fetch}},
                       self.root / 'state')
        self.app.desktop = Mock()
        self.app.desktop.allowed = {'owner'}
        self.app.desktop.send.return_value = '{"reply":{"result":{"turnId":"t1"}}}'
        self.api = AppApi(self.app, start=False)
        _, self.revision = self.app.store.get('task:app')

    def tearDown(self):
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def fetch(self, url):
        self.fetched.append(url)
        if isinstance(self.fetch_result, Exception):
            raise self.fetch_result
        return self.fetch_result

    def write_card(self, card):
        (self.root / 'records' / 'card.json').write_text(json.dumps(card))

    def write_phantasia(self, token, needs_owner=True):
        record = {'id': 'phantasia:7:q1', 'kind': 'Execution', 'title': 'Refund?', 'project': 'NEBULITE Support',
                  'visibility': 'private', 'status': 'Waiting', 'needs_owner': needs_owner,
                  'inbox': {'type': 'phantasia', 'case': 7, 'token': token, 'options': ['Yes', 'No'],
                            'question': 'Refund?', 'asked_at': '2026-01-01T10:00:00Z'}}
        (self.root / 'inbox-records' / 'phantasia.json').write_text(json.dumps(record))
        return record

    def write_claude(self, asked='2026-01-01T11:00:00Z', needs_owner=True):
        record = {'id': 'claude:local_00000000-0000-0000-0000-000000000001:toolu_1', 'kind': 'Execution',
                  'title': 'Deploy?', 'project': 'demo', 'visibility': 'private', 'status': 'Waiting', 'needs_owner': needs_owner,
                  'inbox': {'type': 'claude', 'chat': 'local_00000000-0000-0000-0000-000000000001', 'chat_title': 'Demo chat',
                            'asked_at': asked}}
        (self.root / 'inbox-records' / 'claude.json').write_text(json.dumps(record))
        return record

    def key(self, card_id):
        return self.app.inbox.instance_key(self.app.inbox.raw_cards()[card_id])

    def replies(self):
        with self.app.store.db() as db:
            return [dict(r) for r in db.execute("SELECT id,state FROM replies WHERE card='task:app'")]

    # ---------------------------------------------------------------- cockpit

    def test_reply_is_delivered_once_under_the_op_id(self):
        body = op('reply', 'task:app', self.revision, text='Bitte so', known_replies=[])
        first = self.api.submit(body)
        again = self.api.submit(body)
        self.assertEqual(first['state'], 'done')
        self.assertEqual(first['result'], 'delivered')
        self.assertEqual(again, first)
        self.assertEqual(self.app.desktop.send.call_count, 1)
        self.assertEqual(self.replies(), [{'id': body['op_id'], 'state': 'delivered'}])
        self.assertEqual(self.api.status(body['op_id'])['state'], 'done')

    def test_same_op_id_with_other_content_is_refused(self):
        body = op('reply', 'task:app', self.revision, text='Ja', known_replies=[])
        self.api.submit(body)
        other = self.api.submit(dict(body, text='Nein'))
        self.assertEqual(other['state'], 'failed')
        self.assertEqual(other['result'], 'mismatch')
        self.assertEqual(self.app.desktop.send.call_count, 1)

    def test_changed_card_is_a_conflict_and_nothing_is_sent(self):
        body = op('reply', 'task:app', self.revision, text='Ja', known_replies=[])
        self.write_card(dict(self.card, next='Something else now'))
        result = self.api.submit(body)
        self.assertEqual((result['state'], result['result']), ('conflict', 'changed'))
        self.assertEqual(self.app.desktop.send.call_count, 0)
        self.assertEqual(self.replies(), [])

    def test_reply_given_elsewhere_is_a_conflict(self):
        self.app.store.begin_reply(str(uuid.uuid4()), 'task:app', self.revision, 'from the desktop')
        result = self.api.submit(op('reply', 'task:app', self.revision, text='Ja', known_replies=[]))
        self.assertEqual((result['state'], result['result']), ('conflict', 'answered'))
        self.assertEqual(self.app.desktop.send.call_count, 0)

    def test_replies_the_owner_had_seen_do_not_block(self):
        earlier = str(uuid.uuid4())
        self.app.store.begin_reply(earlier, 'task:app', self.revision, 'earlier')
        self.app.store.finish_reply(earlier, 'delivered', '{}')
        result = self.api.submit(op('reply', 'task:app', self.revision, text='Noch etwas', known_replies=[earlier]))
        self.assertEqual(result['state'], 'done')

    def test_older_replies_outside_the_snapshot_window_do_not_conflict(self):
        ids = []
        for i in range(6):
            rid = str(uuid.uuid4())
            with self.app.store.db() as db:  # six delivered replies, oldest first
                db.execute('INSERT INTO replies VALUES(?,?,?,?,?,?,?)', (rid, 'task:app', 'old', f'r{i}', 'delivered', '{}', 100 + i))
            ids.append(rid)
        visible = [r['id'] for r in next(c for c in self.app.store.snapshot() if c['id'] == 'task:app')['replies']]
        self.assertEqual(len(visible), 5)
        self.assertNotIn(ids[0], visible)
        result = self.api.submit(op('reply', 'task:app', self.revision, text='Weiter so', known_replies=visible))
        self.assertEqual(result['state'], 'done', result)
        late = str(uuid.uuid4())
        with self.app.store.db() as db:
            db.execute('INSERT INTO replies VALUES(?,?,?,?,?,?,?)', (late, 'task:app', self.revision, 'desk', 'delivered', '{}', time.time() + 5))
        again = self.api.submit(op('reply', 'task:app', self.revision, text='Noch was', known_replies=visible))
        self.assertEqual((again['state'], again['result']), ('conflict', 'answered'))

    def test_paperclip_form_decisions_are_left_to_the_cockpit(self):
        card, revision = self.app.store.get('task:app')
        for field, value in (('paperclip_confirmation', {'prompt': 'Freigeben?', 'accept': 'Ja', 'reject': 'Nein'}),
                             ('paperclip_questions', [{'prompt': 'Welche?', 'options': [{'label': 'A'}]}])):
            with self.assertRaises(ValueError):
                self.api.execute_reply(str(uuid.uuid4()), 'task:app', dict(card, **{field: value}), revision, [], {'text': 'Ja'})
        self.assertEqual(self.app.desktop.send.call_count, 0)
        self.assertEqual(self.replies(), [])

    # ---------------------------------------------------------------- paperclip form

    def paperclip_card(self, **form):
        """A private native Paperclip decision; [form] is paperclip_confirmation or paperclip_questions."""
        private = self.root / 'private-records'
        private.mkdir(exist_ok=True)
        if not any(s['path'] == str(private) for s in self.app.config['sources']):
            self.app.config['sources'].append({'path': str(private), 'visibility': 'private'})
        interaction, issue = '11111111-2222-4333-8444-555555555555', '99999999-2222-4333-8444-555555555555'
        record = dict(id='paperclip-attention-issue_thread_interaction-' + interaction, title='Paperclip decision',
                      project='Paperclip', kind='Execution', status='Waiting', outcome='Waiting', next='Decide',
                      visibility='private', team_safe=False, needs_owner=True,
                      source_url='https://paperclip.auravia.ltd/AUR/issues/AUR-1#interaction-' + interaction,
                      evidence=f'Paperclip issue={issue}; interaction/decision={interaction}; sourceKind=issue_thread_interaction',
                      **form)
        (private / 'decision.json').write_text(json.dumps(record))
        self.app.refresh()
        card, revision = self.app.store.get(record['id'])
        return card, revision

    def confirmation(self, requires_reason=True):
        return self.paperclip_card(paperclip_confirmation=dict(prompt='Continue?', accept='Yes', reject='No',
                                                               reject_requires_reason=requires_reason))

    def native_replies(self, card_id):
        with self.app.store.db() as db:
            return [dict(r) for r in db.execute('SELECT id,state FROM replies WHERE card=?', (card_id,))]

    def test_paperclip_answers_from_the_app_match_what_the_server_rebuilds(self):
        # android/core/.../PaperclipFormTest builds exactly these from the form inputs.
        fixture = Path(__file__).resolve().parents[1] / 'android/core/src/test/resources/paperclip-answers.json'
        from cuntrol.paperclip_response import validate_response
        checked = 0
        for case in json.loads(fixture.read_text())['cases']:
            if 'text' not in case:
                continue
            self.assertEqual(validate_response(case['card'], case['response'], case['text']), case['response'], case['name'])
            checked += 1
        self.assertEqual(checked, 6)

    def test_paperclip_form_answer_resolves_the_decision_once(self):
        card, revision = self.confirmation()
        body = op('reply', card['id'], revision, text='Continue?\nAntwort: Yes', known_replies=[],
                  paperclip_response={'decision': 'accept', 'reason': ''})
        with unittest.mock.patch('cuntrol.app_api.deliver_paperclip_reply', return_value='Paperclip-Entscheidung bestätigt') as deliver:
            first = self.api.submit(body)
            again = self.api.submit(body)
        self.assertEqual((first['state'], first['result']), ('done', 'delivered'), first)
        self.assertEqual(again, first)
        deliver.assert_called_once()
        self.assertEqual(deliver.call_args.kwargs['response'], {'decision': 'accept', 'reason': ''})
        self.assertEqual(self.native_replies(card['id']), [{'id': body['op_id'], 'state': 'delivered'}])
        saved = next(c for c in self.app.store.snapshot() if c['id'] == card['id'])['replies'][0]
        self.assertEqual(saved['paperclip_response'], {'decision': 'accept', 'reason': ''})

    def test_same_op_id_with_another_selection_is_refused(self):
        card, revision = self.confirmation(requires_reason=False)
        body = op('reply', card['id'], revision, text='Continue?\nAntwort: Yes', known_replies=[],
                  paperclip_response={'decision': 'accept', 'reason': ''})
        with unittest.mock.patch('cuntrol.app_api.deliver_paperclip_reply', return_value='ok') as deliver:
            self.api.submit(body)
            other = self.api.submit(dict(body, text='Continue?\nAntwort: No', paperclip_response={'decision': 'reject', 'reason': ''}))
        self.assertEqual((other['state'], other['result']), ('failed', 'mismatch'))
        deliver.assert_called_once()

    def test_plain_ops_keep_their_fingerprint(self):
        body = op('reply', 'task:app', self.revision, text='Bitte so', known_replies=[])
        self.api.submit(body)
        with self.api.db() as db:
            fingerprint = db.execute('SELECT fingerprint FROM ops WHERE id=?', (body['op_id'],)).fetchone()[0]
        self.assertNotIn('paperclip_response', fingerprint)

    def test_changed_decision_or_mismatched_text_sends_nothing(self):
        card, revision = self.confirmation()
        accept = {'decision': 'accept', 'reason': ''}
        with unittest.mock.patch('cuntrol.app_api.deliver_paperclip_reply', return_value='ok') as deliver:
            wrong = self.api.submit(op('reply', card['id'], revision, text='Continue?\nAntwort: No', known_replies=[],
                                       paperclip_response=accept))
            self.assertEqual((wrong['state'], wrong['result']), ('failed', 'rejected'), wrong)
            missing = self.api.submit(op('reply', card['id'], revision, text='Continue?\nAntwort: No', known_replies=[],
                                         paperclip_response={'decision': 'reject', 'reason': ''}))
            self.assertEqual(missing['state'], 'failed', 'the reason is required')
            bad = self.api.post('/app/api/op', op('reply', card['id'], revision, text='x', paperclip_response=['accept']))
            self.assertEqual((bad['state'], bad['result']), ('failed', 'invalid'))
            stale = op('reply', card['id'], revision, text='Continue?\nAntwort: Yes', known_replies=[], paperclip_response=accept)
            self.confirmation(requires_reason=False)  # Paperclip changed the decision meanwhile
            changed = self.api.submit(stale)
            self.assertEqual((changed['state'], changed['result']), ('conflict', 'changed'))
        deliver.assert_not_called()
        self.assertEqual(self.native_replies(card['id']), [])

    def test_paperclip_answer_given_elsewhere_is_a_conflict(self):
        card, revision = self.confirmation()
        self.app.store.begin_reply(str(uuid.uuid4()), card['id'], revision, 'Continue?\nAntwort: Yes',
                                   request={'decision': 'accept', 'reason': ''})
        with unittest.mock.patch('cuntrol.app_api.deliver_paperclip_reply', return_value='ok') as deliver:
            result = self.api.submit(op('reply', card['id'], revision, text='Continue?\nAntwort: Yes', known_replies=[],
                                        paperclip_response={'decision': 'accept', 'reason': ''}))
        self.assertEqual((result['state'], result['result']), ('conflict', 'answered'))
        deliver.assert_not_called()

    def test_unclear_paperclip_answer_is_never_sent_again(self):
        from cuntrol.paperclip_reply import ReplyError
        card, revision = self.paperclip_card(paperclip_questions=[
            {'prompt': 'Which?', 'required': True, 'options': [{'label': 'A'}, {'label': 'B', 'free_text': True}]}])
        response = {'answers': [{'selections': [{'option': 1, 'text': 'details'}], 'other': ''}]}
        body = op('reply', card['id'], revision, text='Which?\nAntwort: B: details', known_replies=[], paperclip_response=response)
        with unittest.mock.patch('cuntrol.app_api.deliver_paperclip_reply', side_effect=ReplyError('Timeout', True)) as deliver:
            first = self.api.submit(body)
            self.assertEqual((first['state'], first['result']), ('unknown', 'unknown'))
            self.assertEqual(self.api.submit(body)['state'], 'unknown')
            # A new op from the phone after a restart: still refused while the first may arrive.
            later = self.api.submit(dict(body, op_id=str(uuid.uuid4()), known_replies=[body['op_id']]))
            self.assertEqual((later['state'], later['result']), ('conflict', 'answered'), later)
        deliver.assert_called_once()

    def test_paperclip_card_is_archived_in_cuntrol_only(self):
        card, revision = self.confirmation()
        with unittest.mock.patch('cuntrol.app_api.deliver_paperclip_reply') as deliver:
            result = self.api.submit(op('archive', card['id'], revision, flag=True))
            self.assertEqual((result['state'], result['result']), ('done', 'archived'), result)
            self.assertTrue(next(c for c in self.app.store.snapshot() if c['id'] == card['id'])['archived'])
            restored = self.api.submit(op('archive', card['id'], revision, flag=False))
            self.assertEqual(restored['result'], 'restored')
        deliver.assert_not_called()

    def test_push_rings_only_for_decisions_not_yet_seen(self):
        keys = self.api.push.open_questions()
        self.assertTrue(any(k.startswith('c:') for k in keys))
        self.app.store.mark_seen('task:app', self.revision)
        self.assertFalse(any(k.startswith('c:') for k in self.api.push.open_questions()))
        self.write_card(dict(self.card, next='Choose again'))  # the writer changes it: new again
        self.app.refresh()
        self.assertTrue(any(k.startswith('c:') for k in self.api.push.open_questions()))

    def test_failure_after_dispatch_is_recorded_as_unknown(self):
        card, revision = self.confirmation()
        body = op('reply', card['id'], revision, text='Continue?\nAntwort: Yes', known_replies=[],
                  paperclip_response={'decision': 'accept', 'reason': ''})
        with unittest.mock.patch('cuntrol.app_api.deliver_paperclip_reply', side_effect=RuntimeError('socket closed')):
            result = self.api.submit(body)
        self.assertEqual(result['state'], 'unknown')
        self.assertEqual(self.native_replies(card['id']), [{'id': body['op_id'], 'state': 'unknown'}])

    def test_unclear_codex_delivery_is_unknown_and_never_repeated(self):
        from cuntrol.desktop import DeliveryError
        self.app.desktop.send.side_effect = DeliveryError('Antwort nicht bestätigt', ambiguous=True)
        body = op('reply', 'task:app', self.revision, text='Ja', known_replies=[])
        self.assertEqual(self.api.submit(body)['state'], 'unknown')
        self.assertEqual(self.api.submit(body)['state'], 'unknown')
        self.assertEqual(self.app.desktop.send.call_count, 1)

    def test_archive_and_seen_check_the_revision(self):
        self.assertEqual(self.api.submit(op('seen', 'task:app', self.revision, flag=True))['state'], 'done')
        self.assertEqual(self.api.submit(op('archive', 'task:app', self.revision, flag=True))['state'], 'done')
        self.assertTrue(any(c['id'] == 'task:app' and c['archived'] for c in self.app.store.snapshot()))
        self.assertEqual(self.api.submit(op('archive', 'task:app', 'stale', flag=False))['state'], 'conflict')

    def test_restart_turns_an_interrupted_op_into_unknown(self):
        body = op('reply', 'task:app', self.revision, text='Ja', known_replies=[])
        with self.api.db() as db:
            db.execute("INSERT INTO ops(id,kind,card,fingerprint,state,result,message,at,done_at) VALUES(?,?,?,?,?,?,?,?,?)",
                       (body['op_id'], 'reply', 'task:app', 'x', 'sending', '', '', time.time(), None))
        restarted = AppApi(self.app, start=False)
        self.assertEqual(restarted.status(body['op_id'])['state'], 'unknown')
        self.assertEqual(restarted.status(str(uuid.uuid4()))['state'], 'unseen')

    def test_ledger_from_before_the_client_column_keeps_its_ops(self):
        import sqlite3
        path = self.root / 'state' / 'app-ops.sqlite3'
        path.unlink()
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE ops(id TEXT PRIMARY KEY, kind TEXT, card TEXT, fingerprint TEXT, '
                   'state TEXT, result TEXT, message TEXT, at REAL, done_at REAL)')
        old = str(uuid.uuid4())
        db.execute('INSERT INTO ops VALUES(?,?,?,?,?,?,?,?,?)', (old, 'seen', 'task:app', 'x', 'done', 'seen', '', time.time(), time.time()))
        db.commit()
        db.close()
        api = AppApi(self.app, start=False)
        self.assertEqual(api.status(old)['state'], 'done')
        body = op('seen', 'task:app', self.revision, flag=True)
        self.assertEqual(api.submit(body, 'cuntrol-android/1')['state'], 'done')
        with api.db() as db:
            clients = dict(db.execute('SELECT id, client FROM ops'))
        self.assertEqual(clients, {old: '', body['op_id']: 'cuntrol-android/1'})

    def test_refused_op_leaves_a_trace_with_its_client(self):
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = self.api.post('/app/api/op', op('seen', '', self.revision), client='cuntrol-android/1 (Pixel)')
        self.assertEqual(result['result'], 'invalid')
        self.assertIn('client=cuntrol-android/1 kind=seen', err.getvalue())

    def test_invalid_requests_are_refused_before_the_ledger(self):
        for bad in ({'op_id': 'x', 'kind': 'reply', 'card': 'task:app', 'expected': 'r'},
                    op('delete', 'task:app', self.revision), op('reply', '', self.revision)):
            with self.assertRaises(ValueError):
                self.api.submit(bad)

    # ---------------------------------------------------------------- inbox

    def test_phantasia_answer_goes_to_the_instance_the_owner_saw(self):
        seen = self.key('phantasia:7:q1')
        body = op('inbox_answer', 'phantasia:7:q1', seen, option=1)
        result = self.api.submit(body)
        self.assertEqual((result['state'], result['result']), ('done', 'saved'))
        self.assertEqual(len(self.fetched), 1)
        self.assertIn('a=1', self.fetched[0])
        self.api.submit(body)
        self.assertEqual(len(self.fetched), 1)

    def test_follow_up_with_the_same_id_is_a_conflict(self):
        seen = self.key('phantasia:7:q1')
        self.write_phantasia('tokB')  # Phantasia asked again: same id, new token
        result = self.api.submit(op('inbox_answer', 'phantasia:7:q1', seen, option=0))
        self.assertEqual((result['state'], result['result']), ('conflict', 'changed'))
        self.assertEqual(self.fetched, [])
        fresh = self.api.submit(op('inbox_answer', 'phantasia:7:q1', self.key('phantasia:7:q1'), option=0))
        self.assertEqual(fresh['state'], 'done')
        self.assertIn('t=tokB', self.fetched[0])

    def test_answer_given_elsewhere_is_a_conflict(self):
        seen = self.key('phantasia:7:q1')
        self.app.inbox.answer('phantasia:7:q1', 0, None)
        result = self.api.submit(op('inbox_answer', 'phantasia:7:q1', seen, text='Anders'))
        self.assertEqual((result['state'], result['result']), ('conflict', 'answered'))
        self.assertEqual(len(self.fetched), 1)

    def test_unclear_phantasia_result_is_never_sent_again(self):
        self.fetch_result = urllib.error.URLError('timeout')
        body = op('inbox_answer', 'phantasia:7:q1', self.key('phantasia:7:q1'), option=0)
        self.assertEqual(self.api.submit(body)['state'], 'unknown')
        self.assertEqual(self.api.submit(body)['state'], 'unknown')
        other = self.api.submit(op('inbox_answer', 'phantasia:7:q1', self.key('phantasia:7:q1'), option=1))
        self.assertEqual(other['state'], 'conflict')
        self.assertEqual(len(self.fetched), 1)

    def test_claude_question_open_and_hide(self):
        cid = 'claude:local_00000000-0000-0000-0000-000000000001:toolu_1'
        key = self.key(cid)
        self.assertEqual(self.api.submit(op('inbox_open', cid, key))['result'], 'opened')
        self.assertEqual(self.api.submit(op('inbox_dismiss', cid, key, flag=False))['result'], 'hidden')
        self.write_claude(asked='2026-01-02T09:00:00Z')  # asked again in the chat
        self.assertEqual(self.api.submit(op('inbox_dismiss', cid, key, flag=False))['state'], 'conflict')
        self.write_claude(needs_owner=False)
        self.assertEqual(self.api.submit(op('inbox_open', cid, self.key(cid)))['state'], 'conflict')

    def test_sync_carries_instance_keys_but_never_the_token(self):
        body = self.api.sync_payload()
        text = json.dumps(body)
        self.assertNotIn('tokA', text.replace('t=tokA', ''))  # only the decision link, as in the web inbox
        cards = {c['id']: c for c in body['inbox']['cards']}
        self.assertEqual(cards['phantasia:7:q1']['instance_key'], self.key('phantasia:7:q1'))
        self.assertTrue(body['outbox'])
        self.assertEqual(body['csrf'], self.app.csrf)
        self.assertEqual(self.api.sync_payload()['etag'], body['etag'])

    # ---------------------------------------------------------------- push

    def firebase_files(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        folder = self.root / 'state' / 'firebase'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'google-services.json').write_text(json.dumps({
            'project_info': {'project_number': '123456789', 'project_id': 'cuntrol-test'},
            'client': [{'client_info': {'mobilesdk_app_id': '1:123456789:android:abc',
                                        'android_client_info': {'package_name': 'lol.cuntrol.app'}},
                        'api_key': [{'current_key': 'AIza-test'}]},
                       {'client_info': {'mobilesdk_app_id': '1:123456789:android:other',
                                        'android_client_info': {'package_name': 'com.example.other'}},
                        'api_key': [{'current_key': 'AIza-other'}]}]}))
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        (folder / 'service-account.json').write_text(json.dumps({
            'type': 'service_account', 'project_id': 'cuntrol-test', 'private_key': pem,
            'client_email': 'cuntrol-fcm@cuntrol-test.iam.gserviceaccount.com',
            'token_uri': 'https://evil.example/token'}))  # never used: the token URL is fixed
        return key.public_key()

    def fake_google(self, fcm_status=200, fcm_error=None, detail='type.googleapis.com/google.firebase.fcm.v1.FcmError'):
        import io
        calls = []

        class Response:
            def __init__(self, body):
                self.body, self.status = body, 200

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def urlopen(request, timeout=None):
            calls.append(request)
            if request.full_url == 'https://oauth2.googleapis.com/token':
                return Response(json.dumps({'access_token': 'ya29.test', 'expires_in': 3599}).encode())
            self.assertEqual(request.full_url, 'https://fcm.googleapis.com/v1/projects/cuntrol-test/messages:send')
            if fcm_status != 200:
                body = json.dumps({'error': {'code': fcm_status, 'status': fcm_error, 'message': 'from Google', 'details': [
                    {'@type': detail, 'errorCode': fcm_error}]}}).encode()
                raise urllib.error.HTTPError(request.full_url, fcm_status, 'err', {}, io.BytesIO(body))
            return Response(b'{"name": "projects/cuntrol-test/messages/1"}')
        return calls, urlopen

    def test_push_needs_the_firebase_files(self):
        self.assertFalse(self.api.sync_payload()['push']['available'])
        with self.assertRaises(ValueError):
            self.api.push.register('f' * 15)
        (self.root / 'state' / 'app-push.json').write_text(json.dumps({'subscriptions': [{'endpoint': 'https://ntfy.sh/x'}]}))
        self.assertEqual(AppApi(self.app, start=False).push.data['devices'], [])  # the UnifiedPush file of 1.0 still loads

    def test_push_says_nothing_about_the_question_and_starts_quiet(self):
        if not CRYPTO:
            self.skipTest('cryptography not installed')
        self.firebase_files()
        info = self.api.sync_payload()['push']
        self.assertTrue(info['available'])
        self.assertEqual(info['firebase'], {'project_id': 'cuntrol-test', 'sender_id': '123456789', 'apps': {
            'lol.cuntrol.app': {'app_id': '1:123456789:android:abc', 'api_key': 'AIza-test'}}})
        self.assertNotIn('private_key', json.dumps(info))
        sent = []
        self.api.push.sender = lambda token, payload, high: (sent.append((token, payload, high)), 'sent')[1]
        with self.assertRaises(ValueError):
            self.api.push.register('https://ntfy.sh/up')
        self.assertTrue(self.api.push.register('cAAAAAAAAAAAAAAAAAAAAA')['ok'])
        self.assertIsNone(self.api.push.tick())  # what was open before the device registered never rings
        (self.root / 'records' / 'new.json').write_text(json.dumps(dict(self.card, id='task:new', title='Geheime Kundenfrage',
                                                                        project='Kunde Meier')))
        self.app.refresh()
        self.assertEqual(self.api.push.tick(), {'type': 'sync', 'new': '1', 'open': '4'})
        self.assertIsNone(self.api.push.tick())
        self.write_phantasia('tokA', needs_owner=False)  # answered elsewhere: one quiet wake-up
        self.assertEqual(self.api.push.tick()['new'], '0')
        self.assertIsNone(self.api.push.tick())
        self.assertEqual([high for _, _, high in sent], [True, False])
        for text in ('Geheime', 'Meier', 'Refund', 'task:', 'phantasia'):
            self.assertNotIn(text, json.dumps(sent))

    def test_fcm_message_is_signed_data_only_and_dead_tokens_are_dropped(self):
        if not CRYPTO:
            self.skipTest('cryptography not installed')
        import base64
        from unittest.mock import patch
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        public = self.firebase_files()
        self.api.push.register('cAAAAAAAAAAAAAAAAAAAAA')
        self.api.push.register('dBBBBBBBBBBBBBBBBBBBBB')
        calls, urlopen = self.fake_google(404, 'UNREGISTERED')
        (self.root / 'records' / 'new.json').write_text(json.dumps(dict(self.card, id='task:new', title='Neu')))
        self.app.refresh()
        with patch('cuntrol.app_api.urllib.request.urlopen', urlopen):
            self.assertEqual(self.api.push.tick()['new'], '1')
        self.assertEqual(self.api.push.data['devices'], [])
        token_calls = [c for c in calls if 'oauth2' in c.full_url]
        self.assertEqual(len(token_calls), 1)  # the access token is reused
        assertion = dict(x.split('=', 1) for x in token_calls[0].data.decode().split('&'))['assertion']
        header, claims, signature = assertion.split('.')
        pad = lambda t: base64.urlsafe_b64decode(t + '=' * (-len(t) % 4))
        public.verify(pad(signature), f'{header}.{claims}'.encode(), padding.PKCS1v15(), hashes.SHA256())
        claims = json.loads(pad(claims))
        self.assertEqual((claims['iss'], claims['aud'], claims['scope']), (
            'cuntrol-fcm@cuntrol-test.iam.gserviceaccount.com', 'https://oauth2.googleapis.com/token',
            'https://www.googleapis.com/auth/firebase.messaging'))
        sends = [json.loads(c.data) for c in calls if 'fcm.googleapis' in c.full_url]
        self.assertEqual(len(sends), 2)
        message = sends[0]['message']
        self.assertEqual(message['fid'], 'cAAAAAAAAAAAAAAAAAAAAA')
        self.assertNotIn('token', message)
        self.assertNotIn('notification', message)
        self.assertEqual(message['data'], {'type': 'sync', 'new': '1', 'open': '4'})
        self.assertEqual(message['android'], {'priority': 'HIGH', 'ttl': '21600s', 'collapse_key': 'cuntrol-new'})
        self.assertFalse(sends[0]['validate_only'])
        self.assertEqual([c.headers['Authorization'] for c in calls if 'fcm.googleapis' in c.full_url], ['Bearer ya29.test'] * 2)
        # Closed elsewhere: normal priority under its own collapse key, so it cannot replace a waiting "new".
        self.api.push.register('cCCCCCCCCCCCCCCCCCCCCC')
        calls, urlopen = self.fake_google()
        (self.root / 'records' / 'new.json').unlink()
        self.app.refresh()
        with patch('cuntrol.app_api.urllib.request.urlopen', urlopen):
            self.assertEqual(self.api.push.tick()['new'], '0')
        closed = [json.loads(c.data)['message'] for c in calls if 'fcm.googleapis' in c.full_url]
        self.assertEqual([m['android'] for m in closed], [{'priority': 'NORMAL', 'ttl': '21600s', 'collapse_key': 'cuntrol-closed'}])

    def test_fcm_check_without_a_phone(self):
        if not CRYPTO:
            self.skipTest('cryptography not installed')
        from unittest.mock import patch
        self.assertIn('fehlen', self.api.push.firebase.check())
        self.firebase_files()
        calls, urlopen = self.fake_google(400, 'INVALID_ARGUMENT')
        with patch('cuntrol.app_api.urllib.request.urlopen', urlopen):
            self.assertTrue(self.api.push.firebase.check().startswith('FCM-Zugang funktioniert.'))
        self.assertTrue(json.loads(calls[-1].data)['validate_only'])
        # The same status for a request Google could not parse (say, an unknown field) is no success.
        calls, urlopen = self.fake_google(400, 'INVALID_ARGUMENT', detail='type.googleapis.com/google.rpc.BadRequest')
        with patch('cuntrol.app_api.urllib.request.urlopen', urlopen):
            self.assertIn('nicht angenommen', self.api.push.firebase.check())
        calls, urlopen = self.fake_google(404, 'UNREGISTERED')
        with patch('cuntrol.app_api.urllib.request.urlopen', urlopen):
            self.assertTrue(self.api.push.firebase.check().startswith('FCM-Zugang funktioniert.'))
        calls, urlopen = self.fake_google(403, 'PERMISSION_DENIED')  # a key without the FCM role
        with patch('cuntrol.app_api.urllib.request.urlopen', urlopen):
            self.assertIn('403', self.api.push.firebase.check())

if __name__ == '__main__':
    unittest.main()


    def test_a_published_apk_is_offered_in_the_sync_and_served_whole(self):
        import hashlib
        self.assertIsNone(self.api.sync_payload()['app_update'])
        folder = self.api.update_dir
        folder.mkdir(parents=True, exist_ok=True)
        data = b'PK\x03\x04 apk bytes'
        (folder / 'cuntrol-1.11.apk').write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        (folder / 'latest.json').write_text(json.dumps({'version_code': 14, 'version_name': '1.11',
                                                        'file': 'cuntrol-1.11.apk', 'sha256': sha}))
        self.assertEqual(self.api.sync_payload()['app_update'],
                         {'version_code': 14, 'version_name': '1.11', 'size': len(data), 'sha256': sha})
        self.assertEqual(self.api.update_apk(), data)
        # A changed file or a path outside the folder is never served.
        (folder / 'cuntrol-1.11.apk').write_bytes(b'other')
        self.assertIsNone(self.api.update_apk())
        (folder / 'latest.json').write_text(json.dumps({'version_code': 14, 'file': '../x.apk', 'sha256': sha}))
        self.assertIsNone(self.api.update_info())


class AppApiHttpTests(unittest.TestCase):
    """The cockpit routes /app/api/ after its own Host, Origin, login and CSRF checks."""

    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        from cuntrol.server import handler_for
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'records').mkdir()
        (root / 'records' / 'card.json').write_text(json.dumps(dict(
            id='task:http', title='HTTP decision', project='Test', status='BLOCKER', outcome='o', next='n',
            thread_id='owner', visibility='team', team_safe=True, needs_owner=True)))
        self.app = App({'demo': True, 'sources': [{'path': str(root / 'records'), 'visibility': 'team'}]}, root / 'state')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.app.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None, cookie=True):
        from http.client import HTTPConnection
        h = {'Origin': f'http://127.0.0.1:{self.port}', 'Content-Type': 'application/json'}
        if cookie:
            h['Cookie'] = f'cuntrol={self.app.session}'
        h.update(headers or {})
        conn = HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request(method, path, json.dumps(body) if body is not None else None, h)
        r = conn.getresponse()
        data, result = r.read(), (r.status, dict(r.getheaders()))
        conn.close()
        return result[0], result[1], data

    def test_sync_needs_login_and_answers_not_modified(self):
        import gzip
        self.assertEqual(self.request('GET', '/app/api/sync', cookie=False)[0], 401)
        status, headers, data = self.request('GET', '/app/api/sync', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Encoding'], 'gzip')
        body = json.loads(gzip.decompress(data))
        self.assertEqual(body['csrf'], self.app.csrf)
        self.assertEqual([c['id'] for c in body['cockpit']['cards']], ['task:http'])
        self.assertEqual(self.request('GET', '/app/api/sync', headers={'If-None-Match': headers['ETag']})[0], 304)

    def test_claude_desktop_chats_need_login_and_answer(self):
        self.assertEqual(self.request('GET', '/app/api/claude/chats', cookie=False)[0], 401)
        listing = {'chats': [{'id': 'local_x'}], 'accounts': []}
        with unittest.mock.patch('cuntrol.claude_chats.list_chats', return_value=listing) as chats, \
                unittest.mock.patch('cuntrol.claude_chats.drain', return_value=0):
            status, _, data = self.request('GET', '/app/api/claude/chats?limit=5')
        self.assertEqual((status, json.loads(data)), (200, listing))
        self.assertEqual(chats.call_args.kwargs['limit'], 5)
        with unittest.mock.patch('cuntrol.claude_chats.chat_view', side_effect=LookupError('weg')), \
                unittest.mock.patch('cuntrol.claude_chats.drain', return_value=0):
            self.assertEqual(self.request('GET', '/app/api/claude/chat?id=local_x')[0], 404)

    def test_op_needs_csrf_and_runs_once(self):
        _, revision = self.app.store.get('task:http')
        body = op('reply', 'task:http', revision, text='Ja', known_replies=[])
        self.assertEqual(self.request('POST', '/app/api/op', body)[0], 403)
        self.assertEqual(self.request('POST', '/app/api/op', body, headers={'Origin': 'https://evil.example',
                                                                            'X-Cuntrol-CSRF': self.app.csrf})[0], 403)
        status, _, data = self.request('POST', '/app/api/op', body, headers={'X-Cuntrol-CSRF': self.app.csrf})
        self.assertEqual((status, json.loads(data)['state']), (200, 'done'))
        status, _, data = self.request('GET', '/app/api/op?id=' + body['op_id'])
        self.assertEqual(json.loads(data)['state'], 'done')
        with self.app.app_api.db() as db:  # which program sent it: the phone, the desktop or a browser
            self.assertEqual(db.execute('SELECT client FROM ops WHERE id=?', (body['op_id'],)).fetchone()[0], '')
        phone = op('seen', 'task:http', revision, flag=True)
        status, _, data = self.request('POST', '/app/api/op', phone, headers={'X-Cuntrol-CSRF': self.app.csrf,
                                                                            'User-Agent': 'cuntrol-android/1'})
        self.assertEqual((status, json.loads(data)['state']), (200, 'done'))
        with self.app.app_api.db() as db:
            self.assertEqual(db.execute('SELECT client FROM ops WHERE id=?', (phone['op_id'],)).fetchone()[0], 'cuntrol-android/1')
        status, _, data = self.request('POST', '/app/api/op', {'op_id': 'nope'}, headers={'X-Cuntrol-CSRF': self.app.csrf})
        self.assertEqual((status, json.loads(data)['state']), (200, 'failed'))
        self.assertEqual(self.request('GET', '/app/api/unknown')[0], 404)
