import copy
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from cuntrol import paperclip_reply as transport
from cuntrol.paperclip_response import validate_response
from cuntrol.store import Store


ISSUE, INTERACTION = str(uuid.uuid4()), str(uuid.uuid4())
RID = str(uuid.uuid4())


class NativeReplyTests(unittest.TestCase):
    def setUp(self):
        self.card = dict(id='paperclip-attention-issue_thread_interaction-' + INTERACTION,
                         visibility='private', source_url=transport.ORIGIN + '/AUR/issues/AUR-1#interaction-' + INTERACTION,
                         evidence=f'Paperclip issue={ISSUE}; interaction/decision={INTERACTION}; sourceKind=issue_thread_interaction',
                         paperclip_confirmation=dict(prompt='Continue?', accept='Yes', reject='No', reject_requires_reason=True))
        self.current = dict(id=INTERACTION, issueId=ISSUE, companyId=transport.COMPANY, status='pending',
                            effectiveResolverPolicy='human_only', kind='request_confirmation',
                            payload=dict(prompt='Continue?', acceptLabel='Yes', rejectLabel='No', rejectRequiresReason=True))
        self.issue = dict(id=ISSUE, companyId=transport.COMPANY, identifier='AUR-1', status='in_review')
        self.calls = []

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == 'GET' and path == f'/issues/{ISSUE}':
            return self.issue
        if method == 'GET' and path == f'/issues/{ISSUE}/interactions':
            return [copy.deepcopy(self.current)]
        if method == 'POST':
            action = path.rsplit('/', 1)[1]
            self.current.update(status={'accept': 'accepted', 'reject': 'rejected', 'respond': 'answered'}[action],
                                resolvedByUserId='local-board', resolvedAt='2026-11-05T05:00:00Z',
                                result={'answers': [{k: v for k, v in a.items() if v is not None}
                                                    for a in body['answers']]} if action == 'respond' else {
                                                        'outcome': 'accepted' if action == 'accept' else 'rejected',
                                                        'reason': body.get('reason')})
            return copy.deepcopy(self.current)
        self.fail('Unexpected path: ' + path)

    def deliver(self, text='Continue?\nAntwort: Yes', response=None):
        if response is None:
            response = {'decision': 'accept', 'reason': ''}
        with patch.object(transport, '_request', side_effect=self.request):
            return transport.deliver(self.card, RID, text, response=response)

    def test_accept_is_explicit_and_has_independent_readback(self):
        self.assertIn(INTERACTION, self.deliver())
        posts = [c for c in self.calls if c[0] == 'POST']
        self.assertEqual([('POST', f'/issues/{ISSUE}/interactions/{INTERACTION}/accept', {})], posts)
        self.assertEqual('GET', self.calls[-1][0])

    def test_anyone_question_is_answerable_by_the_owner(self):
        self.current['effectiveResolverPolicy'] = 'anyone'
        self.assertIn(INTERACTION, self.deliver())
        self.assertEqual([('POST', f'/issues/{ISSUE}/interactions/{INTERACTION}/accept', {})],
                         [c for c in self.calls if c[0] == 'POST'])

    def test_anyone_question_addressed_to_an_agent_stays_blocked(self):
        self.current.update(effectiveResolverPolicy='anyone', addresseeAgentId='agent')
        with self.assertRaises(transport.ReplyError):
            self.deliver()
        self.assertFalse(any(c[0] == 'POST' for c in self.calls))

    def test_reject_requires_reason_and_sends_it(self):
        with self.assertRaises(transport.ReplyError):
            self.deliver('Continue?\nAntwort: No', {'decision': 'reject', 'reason': ''})
        self.assertFalse(any(c[0] == 'POST' for c in self.calls))
        self.deliver('Continue?\nAntwort: No\nBegründung / Alternative: Wait', {'decision': 'reject', 'reason': 'Wait'})
        self.assertEqual({'reason': 'Wait'}, [c[2] for c in self.calls if c[0] == 'POST'][0])

    def questions(self):
        self.card.pop('paperclip_confirmation')
        self.card['paperclip_questions'] = [dict(prompt='Balance?', help_text='', required=True,
             selection_mode='single', allow_other=False,
             options=[dict(label='Zero', free_text=False), dict(label='Remaining', free_text=True)]),
             dict(prompt='Anything else?', help_text='', required=False, selection_mode='multiple', allow_other=True, options=[])]
        self.current['kind'] = 'ask_user_questions'
        self.current['payload'] = {'questions': [dict(id='balance', prompt='Balance?', required=True, selectionMode='single',
                 allowOther=False, options=[dict(id='zero', label='Zero'), dict(id='remaining', label='Remaining', freeText=True)]),
                 dict(id='additional', prompt='Anything else?', required=False, selectionMode='multiple', allowOther=True, options=[])]}
        return {'answers': [{'selections': [{'option': 1, 'text': '12.40'}], 'other': ''}, {'selections': [], 'other': ''}]}

    def test_native_question_and_option_ids_come_from_fresh_read(self):
        response = self.questions()
        self.deliver('Balance?\nAntwort: Remaining: 12.40', response)
        body = [c[2] for c in self.calls if c[0] == 'POST'][0]
        self.assertEqual({'questionId': 'balance', 'optionIds': ['remaining'], 'otherText': 'Remaining: 12.40'}, body['answers'][0])
        self.assertEqual('answered', self.current['status'])

    def test_multiple_choices_and_other_text(self):
        response = self.questions()
        self.card['paperclip_questions'][0].update(selection_mode='multiple', allow_other=True)
        self.current['payload']['questions'][0].update(selectionMode='multiple', allowOther=True)
        response['answers'][0] = {'selections': [{'option': 0, 'text': ''}, {'option': 1, 'text': '12'}], 'other': 'check'}
        self.deliver('Balance?\nAntwort: Zero; Remaining: 12; check', response)
        self.assertEqual(['zero', 'remaining'], self.current['result']['answers'][0]['optionIds'])

    def test_invalid_or_changed_selection_never_dispatches(self):
        for mutation in ('label', 'policy', 'company', 'agent', 'resolved', 'tool', 'text', 'details'):
            with self.subTest(mutation=mutation):
                self.setUp()
                text = 'Continue?\nAntwort: Yes'
                if mutation == 'label': self.current['payload']['acceptLabel'] = 'Different approval'
                if mutation == 'policy': self.current['effectiveResolverPolicy'] = 'any_agent'
                if mutation == 'company': self.current['companyId'] = 'foreign'
                if mutation == 'agent': self.current['addresseeAgentId'] = 'agent'
                if mutation == 'resolved': self.current['status'] = 'accepted'
                if mutation == 'tool': self.current['payload']['toolAction'] = {'type': 'unseen'}
                if mutation == 'text': text = 'Continue?\nAntwort: No'
                if mutation == 'details': self.current['payload']['detailsMarkdown'] = 'Changed approval scope'
                with self.assertRaises(transport.ReplyError): self.deliver(text)
                self.assertFalse(any(c[0] == 'POST' for c in self.calls))

    def test_unseen_questions_options_and_invalid_indices_are_blocked(self):
        for mutation in ('extra_question', 'extra_option', 'bad_index', 'multi_single', 'missing_extra', 'other_disallowed'):
            with self.subTest(mutation=mutation):
                self.setUp()
                response = self.questions()
                if mutation == 'extra_question': self.current['payload']['questions'].append({'id': 'hidden'})
                if mutation == 'extra_option': self.current['payload']['questions'][0]['options'].append({'id': 'hidden'})
                if mutation == 'bad_index': response['answers'][0]['selections'][0]['option'] = -1
                if mutation == 'multi_single': response['answers'][0]['selections'].append({'option': 0, 'text': ''})
                if mutation == 'missing_extra': response['answers'][0]['selections'][0]['text'] = ''
                if mutation == 'other_disallowed': response['answers'][0]['other'] = 'hidden'
                with self.assertRaises(transport.ReplyError): self.deliver('Balance?\nAntwort: Remaining: 12.40', response)
                self.assertFalse(any(c[0] == 'POST' for c in self.calls))

    def test_ambiguous_post_is_never_replayed(self):
        original = self.request
        def request(method, path, body=None):
            result = original(method, path, body)
            if method == 'POST':
                raise transport.ReplyError('Timeout after dispatch', True)
            return result
        with patch.object(transport, '_request', side_effect=request):
            with self.assertRaises(transport.ReplyError) as error:
                transport.deliver(self.card, RID, 'Continue?\nAntwort: Yes', response={'decision': 'accept', 'reason': ''})
        self.assertTrue(error.exception.ambiguous)
        self.assertEqual(1, sum(c[0] == 'POST' for c in self.calls))

    def test_wrong_readback_is_unknown_not_delivered(self):
        original = self.request
        def request(method, path, body=None):
            result = original(method, path, body)
            if method == 'POST':
                self.current['resolvedByUserId'] = 'other-user'
            return result
        with patch.object(transport, '_request', side_effect=request):
            with self.assertRaises(transport.ReplyError) as error:
                transport.deliver(self.card, RID, 'Continue?\nAntwort: Yes', response={'decision': 'accept', 'reason': ''})
        self.assertTrue(error.exception.ambiguous)
        self.assertEqual(1, sum(c[0] == 'POST' for c in self.calls))

    def test_request_paths_remain_narrow(self):
        for method, path in [('POST', f'/issues/{ISSUE}'), ('POST', f'/issues/{ISSUE}/interactions'),
                             ('GET', f'/issues/{ISSUE}/interactions/{INTERACTION}/accept'),
                             ('POST', f'/issues/{ISSUE}/interactions/{INTERACTION}/cancel')]:
            with self.assertRaises(transport.ReplyError): transport._request(method, path, {})

    def test_durable_intent_identity_and_unknown_no_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.sqlite3'
            store = Store(path)
            store.import_cards([self.card])
            _, revision = store.get(self.card['id'])
            response = {'decision': 'accept', 'reason': ''}
            store.begin_reply(RID, self.card['id'], revision, 'Continue?', request=response)
            self.assertEqual(response, store.snapshot()[0]['replies'][0]['paperclip_response'])
            self.assertFalse(store.begin_reply(RID, self.card['id'], revision, 'Continue?', request=response)[1])
            for other in (None, {'decision': 'reject', 'reason': ''}):
                with self.assertRaises(ValueError): store.begin_reply(RID, self.card['id'], revision, 'Continue?', request=other)
            store.close()
            restarted = Store(path)
            self.assertEqual('unknown', restarted.snapshot()[0]['replies'][0]['state'])
            self.assertFalse(restarted.begin_reply(RID, self.card['id'], revision, 'Continue?', request=response)[1])
            restarted.close()
