import json
import unittest
from contextlib import closing
from unittest.mock import patch

from cuntrol.telegram_runtime import BotError, parse_chat_reference, public_status
from cuntrol.telegram_groups import ENCHANT_SAAS_CAPABILITIES
from tests.test_telegram_runtime import RuntimeTests, FakeAPI, policy
from tests.test_telegram_broker import OwnerTransport
from cuntrol.telegram_broker import EnchantBroker
from tests.test_app import HTTPTests


class MembersAPI(FakeAPI):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.missing_errors = {}

    def call(self, method, params=None, **kwargs):
        params = params or {}
        self.calls.append((method, params))
        if method == 'getChatAdministrators':
            return [dict(status='creator', user=dict(id=100, is_bot=False, first_name='Veit', username='veitos'))]
        if method == 'getChatMember' and params['user_id'] in self.missing_errors:
            raise BotError(self.missing_errors[params['user_id']])
        result = super().call(method, params, **kwargs)
        if method == 'getChatMember' and params['user_id'] != 300:
            result['user']['first_name'] = 'Veit' if params['user_id'] == 100 else 'N'
        return result


class ConnectionTests(RuntimeTests):
    def setUp(self):
        super().setUp()
        self.api = MembersAPI()

    def test_direct_binding_is_idempotent_revision_scoped_and_sends_nothing(self):
        saved = self.store.save(policy())
        result = self.runtime.bind_group(self.api, saved['id'], saved['revision'], 'https://web.telegram.org/k/#-100')
        self.assertEqual('active', result['active_state'])
        again = self.runtime.bind_group(self.api, result['id'], result['revision'], -100)
        self.assertEqual(result['revision'], again['revision'])
        self.assertEqual([], self.api.sent)
        before = len(self.api.calls)
        with self.assertRaisesRegex(ValueError, 'inzwischen geändert'):
            self.runtime.bind_group(self.api, saved['id'], saved['revision'], -100)
        self.assertEqual(before, len(self.api.calls))

    def test_wrong_draft_bot_and_duplicate_mapping_are_rejected(self):
        wrong = self.store.save(policy(bot=dict(name='Other', username='other_bot')))
        with self.assertRaisesRegex(ValueError, 'Bot im Entwurf'):
            self.runtime.bind_group(self.api, wrong['id'], wrong['revision'], -100)
        saved = self.store.save(policy())
        self.runtime.bind_group(self.api, saved['id'], saved['revision'], -100)
        duplicate = self.store.save(policy(name='Other draft'))
        with self.assertRaisesRegex(ValueError, 'anderen Entwurf'):
            self.runtime.bind_group(self.api, duplicate['id'], duplicate['revision'], -100)
        self.assertEqual([], self.api.sent)

    def test_chat_reference_parser_is_offline_and_rejects_invites_or_arbitrary_urls(self):
        self.assertEqual(-5503701965, parse_chat_reference('-5503701965'))
        self.assertEqual(-1001234567, parse_chat_reference('https://t.me/c/1234567/89'))
        for ref in (100, True, 'https://evil/k/#-100', 'https://web.telegram.org.evil/k/#-100',
                    'https://web.telegram.org/k/?x=1#-100', 'https://t.me/+secret',
                    'https://web.telegram.org@evil/k/#-100', '-9007199254740992'):
            with self.subTest(ref=ref), self.assertRaises(ValueError): parse_chat_reference(ref)

    def test_observed_candidate_keeps_only_private_metadata_and_numeric_ids(self):
        update = self.message(text='sensitive conversation text')
        self.assertFalse(self.runtime.receive(self.api, update))
        settings = dict(enabled=True, bot_id=300, owner_id=100, bot_username='cuntrol_bot')
        snapshot = public_status(self.state, settings)
        self.assertEqual([-100], [c['chat_id'] for c in snapshot['candidates']])
        with closing(self.runtime._db()) as db:
            candidate = dict(db.execute('SELECT * FROM cuntrol_telegram_candidates').fetchone())
            self.assertNotIn('sensitive', json.dumps(candidate))
            self.assertEqual([200], [row[0] for row in db.execute('SELECT user_id FROM cuntrol_telegram_observed_members')])
        self.api.members.remove(100)
        self.assertFalse(self.runtime.observe_candidate(self.api, dict(id=-100, type='group'), force=True))
        self.assertEqual([], public_status(self.state, settings)['candidates'])

    def test_complete_import_preserves_alias_and_forces_primary_owner(self):
        saved = self.store.save(policy())
        report = self.runtime.group_members(self.api, saved, -100)
        self.assertTrue(report['complete'])
        self.assertEqual(0, report['missing_count'])
        self.assertEqual(['Veit', 'Naima'], [m['name'] for m in report['members']])
        self.assertEqual(['Veit', 'N'], [m['provider_name'] for m in report['members']])
        self.assertEqual(['100', '200'], [m['telegram_user_id'] for m in report['members']])
        self.assertEqual(['owner', 'member'], [m['role'] for m in report['members']])
        self.assertEqual([], self.api.sent)

    def test_partial_import_and_stale_id_do_not_claim_completeness(self):
        self.api.members.add(400)
        saved = self.store.save(policy())
        self.api.missing_errors[999] = 400
        report = self.runtime.group_members(self.api, saved, -100, [999])
        self.assertFalse(report['complete']); self.assertEqual(1, report['missing_count'])
        complete = self.runtime.group_members(self.api, saved, -100, [400, 999])
        self.assertTrue(complete['complete'])
        self.api.missing_errors[999] = 403
        with self.assertRaises(BotError): self.runtime.group_members(self.api, saved, -100, [999])

    def test_multiple_roles_roundtrip_preserves_rights_and_binding(self):
        self.runtime.broker = EnchantBroker(OwnerTransport())
        raw = policy(capabilities={key: True for key in ENCHANT_SAAS_CAPABILITIES})
        saved = self.store.save(raw)
        bound = self.runtime.bind_group(self.api, saved['id'], saved['revision'], -100)
        same = self.store.save(bound, bound['revision'])
        self.assertEqual('active', same['active_state'])
        members = self.runtime.group_members(self.api, same, -100)['members']
        members[0]['role'] = 'member'  # The primary owner is fixed by numeric ID.
        members[1]['role'] = 'owner'
        edited = {**same, 'members': members}
        changed = self.store.save(edited, same['revision'])
        self.assertEqual(['owner', 'owner'], [row['role'] for row in changed['members']])
        self.assertEqual('unbound', changed['active_state'])
        rebound = self.runtime.bind_group(self.api, changed['id'], changed['revision'], -100)
        self.assertEqual('active', rebound['active_state'])
        self.assertEqual(10, len(rebound['active_capabilities']))
        self.assertEqual(raw['trigger'], rebound['trigger'])
        self.assertEqual(raw['retention'], rebound['retention'])
        self.assertEqual([], self.api.sent)

    def test_additional_verified_human_with_owner_role_can_bind(self):
        self.api.members.add(400)
        raw = policy()
        raw['members'].append(dict(name='Third', role='owner', telegram_user_id='400', telegram_username=''))
        saved = self.store.save(raw)
        bound = self.runtime.bind_group(self.api, saved['id'], saved['revision'], -100)
        self.assertEqual('active', bound['active_state'])
        self.assertEqual([100,200,400], bound['provider_verification']['bound_member_ids'])
        without_primary = {**bound, 'members': bound['members'][1:]}
        with self.assertRaisesRegex(ValueError, 'primäre Owner'):
            self.store.save(without_primary, bound['revision'])


class ConnectionHTTPTests(HTTPTests):
    def test_connect_and_member_endpoints_require_session_csrf_and_preserve_payload(self):
        self.app.config['demo'] = False
        payload = dict(id='draft', expected_revision=7, chat_reference='-100')
        for endpoint, helper in (('/api/telegram-groups/connect','connect_configured_group'),
                                 ('/api/telegram-groups/members','configured_members')):
            with patch('cuntrol.server.' + helper, return_value={'id':'draft'}) as dispatch:
                self.cookie = ''
                self.assertEqual(401, self.request(endpoint,payload)[0]); dispatch.assert_not_called()
                self.login()
                self.assertEqual(403, self.request(endpoint,payload,{'X-Cuntrol-CSRF':'wrong'})[0]); dispatch.assert_not_called()
                self.assertEqual(200, self.request(endpoint,payload)[0])
                self.assertEqual(payload, dispatch.call_args.args[-1])


if __name__ == '__main__': unittest.main()
