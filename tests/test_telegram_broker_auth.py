import json
import unittest
from unittest.mock import patch

from cuntrol import telegram_broker as module


class BrokerAuthTests(unittest.TestCase):
    credential = {'token': 'synthetic-board-key-not-a-secret', 'user_id': 'owner'}
    identity = {'source': 'board_key', 'userId': 'owner', 'companyIds': [module.COMPANY]}

    def test_bad_identity_stops_before_business_read_or_write(self):
        for identity in [dict(self.identity, userId='wrong'), dict(self.identity, source='agent_key'),
                         dict(self.identity, companyIds=[]), dict(self.identity, companyIds=module.COMPANY),
                         [], {}, None]:
            for method in ['GET', 'POST', 'PATCH']:
                with self.subTest(identity=identity, method=method), \
                     patch.object(module, 'load_board_credential', return_value=self.credential), \
                     patch.object(module.EnchantBroker, '_raw_transport', side_effect=[
                         {'deploymentExposure': 'private'}, identity]) as raw:
                    with self.assertRaisesRegex(ValueError, 'Firmenzugehörigkeit'):
                        module.EnchantBroker().transport(method, '/issues/synthetic', {})
                    self.assertEqual([c.args for c in raw.call_args_list],
                                     [('GET', '/health'), ('GET', '/cli-auth/me')])

    def test_bad_file_does_not_contact_server_or_fall_back(self):
        for error in [ValueError('do not log secret'), OSError('do not log path')]:
            with patch.object(module, 'load_board_credential', side_effect=error), \
                 patch.object(module.EnchantBroker, '_raw_transport') as raw:
                with self.assertRaises(ValueError) as caught:
                    module.EnchantBroker().transport('POST', '/synthetic', {})
                self.assertNotIn('do not log', str(caught.exception))
                raw.assert_not_called()

    def test_private_deployment_required_before_identity_or_mutation(self):
        for health in [{'deploymentExposure': 'public'}, {}, [], None]:
            with patch.object(module, 'load_board_credential', return_value=self.credential), \
                 patch.object(module.EnchantBroker, '_raw_transport', return_value=health) as raw:
                with self.assertRaisesRegex(ValueError, 'Private'):
                    module.EnchantBroker().transport('POST', '/synthetic', {})
                raw.assert_called_once_with('GET', '/health', credential=self.credential)

    def test_frozen_snapshot_per_call_and_rotation_next_call(self):
        second = dict(self.credential, token='synthetic-key-two-not-a-secret')
        with patch.object(module, 'load_board_credential', side_effect=[self.credential, second]) as load, \
             patch.object(module.EnchantBroker, '_raw_transport', side_effect=[
                 {'deploymentExposure':'private'}, self.identity, {'first':True},
                 {'deploymentExposure':'private'}, self.identity, {'second':True}]) as raw:
            broker = module.EnchantBroker()
            self.assertEqual(broker.transport('POST','/synthetic',{}), {'first':True})
            self.assertEqual(broker.transport('GET','/synthetic'), {'second':True})
            self.assertEqual(load.call_count,2)
            self.assertEqual([c.kwargs['credential'] for c in raw.call_args_list],
                             [self.credential]*3+[second]*3)

    def test_ambiguous_business_write_has_no_retry(self):
        with patch.object(module, 'load_board_credential', return_value=self.credential), \
             patch.object(module.EnchantBroker, '_raw_transport', side_effect=[
                 {'deploymentExposure':'private'}, self.identity, TimeoutError('unknown')]) as raw:
            with self.assertRaises(TimeoutError):
                module.EnchantBroker().transport('POST','/synthetic',{})
            self.assertEqual(len([c for c in raw.call_args_list if c.args[0]=='POST']),1)

    def test_unconfigured_mode_retains_legacy_one_call(self):
        with patch.object(module, 'load_board_credential', return_value=None), \
             patch.object(module.EnchantBroker, '_raw_transport', return_value=[]) as raw:
            self.assertEqual(module.EnchantBroker().transport('GET','/synthetic'), [])
            raw.assert_called_once_with('GET','/synthetic',None,credential=None)

    def test_bearer_is_header_only_with_no_proxy_or_redirect(self):
        with patch.object(module.urllib.request, 'build_opener') as opener:
            response=opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value=b'{"ok":true}'
            self.assertEqual(module.EnchantBroker._raw_transport('POST','/synthetic',{},
                             credential=self.credential), {'ok':True})
            proxy,redirect=opener.call_args.args
            self.assertEqual(proxy.proxies,{})
            self.assertIsNone(redirect.redirect_request())
            req=opener.return_value.open.call_args.args[0]
            self.assertEqual(req.get_header('Authorization'),'Bearer '+self.credential['token'])
            self.assertNotIn(self.credential['token'],req.full_url)
            self.assertEqual(json.loads(req.data),{})

    def test_oversized_receipt_never_becomes_success(self):
        with patch.object(module.urllib.request, 'build_opener') as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value=b' '*(1024*1024+1)
            with self.assertRaisesRegex(ValueError,'groß'):
                module.EnchantBroker._raw_transport('POST','/synthetic',{})
