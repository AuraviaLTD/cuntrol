import copy
import unittest
from unittest.mock import patch

from cuntrol import paperclip_reply as transport
from tests import test_paperclip_reply as fixtures

ISSUE, RID = fixtures.ISSUE, fixtures.RID


class AuthenticatedReplyTests(fixtures.NativeReplyTests):
    def setUp(self):
        super().setUp()
        self.credential = {'token': 'synthetic-board-token-123456789', 'user_id': 'synthetic-owner'}
        self.loader = patch.object(transport, 'load_board_credential', return_value=self.credential)
        self.loader.start()
        self.addCleanup(self.loader.stop)
        self.current['addresseeUserId'] = 'synthetic-owner'
        self.identity = {'source': 'board_key', 'userId': 'synthetic-owner', 'companyIds': [transport.COMPANY]}

    def request(self, method, path, body=None):
        if path == '/health':
            self.calls.append((method, path, body))
            return {'deploymentMode': 'authenticated', 'deploymentExposure': 'private'}
        if path == '/cli-auth/me':
            self.calls.append((method, path, body))
            return self.identity
        result = super().request(method, path, body)
        if method == 'POST':
            self.current['resolvedByUserId'] = 'synthetic-owner'
            result = copy.deepcopy(self.current)
        return result

    def test_other_identity_never_posts(self):
        for identity in ({**self.identity, 'userId': 'someone-else'}, {**self.identity, 'source': 'agent'}, {**self.identity, 'companyIds': []}):
            with self.subTest(identity=identity):
                self.identity = identity
                with self.assertRaises(transport.ReplyError):
                    self.deliver()
                self.assertFalse(any(c[0] == 'POST' for c in self.calls))
                self.assertIsNone(transport._CREDENTIAL.get())

    def test_old_local_account_receipt_prevents_duplicate(self):
        card = dict(id='paperclip-issue-' + ISSUE, visibility='private', source_url=transport.ORIGIN + '/AUR/issues/AUR-1')
        def request(method, path, body=None):
            self.assertNotEqual(method, 'POST')
            if path.endswith('/comments'):
                return [{'id': 'old-comment', 'clientRequestId': RID, 'authorUserId': 'local-board'}]
            return self.request(method, path, body)
        with patch.object(transport, '_request', side_effect=request):
            with self.assertRaises(transport.ReplyError) as error:
                transport.deliver(card, RID, 'Synthetic comment')
        self.assertTrue(error.exception.ambiguous)
        self.assertIsNone(transport._CREDENTIAL.get())

    def test_current_board_comment_is_verified_and_reused(self):
        card = dict(id='paperclip-issue-' + ISSUE, visibility='private', source_url=transport.ORIGIN + '/AUR/issues/AUR-1')
        def request(method, path, body=None):
            self.assertNotEqual(method, 'POST')
            if path.endswith('/comments'):
                return [{'id': 'new-comment', 'clientRequestId': RID, 'authorUserId': 'synthetic-owner'}]
            return self.request(method, path, body)
        with patch.object(transport, '_request', side_effect=request):
            self.assertEqual(transport.deliver(card, RID, 'Synthetic comment'), 'new-comment')
        self.assertIsNone(transport._CREDENTIAL.get())

    def test_bearer_header_is_private_to_delivery_context(self):
        with patch.object(transport, 'build_opener') as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{}'
            context = transport._CREDENTIAL.set(self.credential)
            try:
                transport._request('GET', '/cli-auth/me')
                self.assertEqual(opener.return_value.open.call_args.args[0].get_header('Authorization'), 'Bearer ' + self.credential['token'])
            finally:
                transport._CREDENTIAL.reset(context)
            transport._request('GET', '/health')
            self.assertIsNone(opener.return_value.open.call_args.args[0].get_header('Authorization'))
