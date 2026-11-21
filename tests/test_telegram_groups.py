import tempfile
import unittest
from pathlib import Path

from cuntrol.telegram_groups import TelegramGroupStore


def policy(**changes):
    value = {
        'name': 'Berlin Shared Apartment — Veit, Max & AI',
        'members': [
            {'name': 'Veit', 'role': 'owner', 'telegram_username': '', 'telegram_user_id': ''},
            {'name': 'Max', 'role': 'member', 'telegram_username': '', 'telegram_user_id': ''},
        ],
        'bot': {'name': 'Veit Codex Orchestrator', 'username': '@veit_codex_orchestrator_bot'},
        'project_allowlist': ['Berlin-Shared-Apartment'],
        'trigger': {'mode': 'mention_only', 'respond_to_bots': False},
        'retention': {'mode': 'hours', 'hours': 720},
        'capabilities': {'read_messages': True, 'reply_in_group': True},
        'notes': 'Provider binding is deliberately pending.',
    }
    value.update(changes)
    return value


class TelegramGroupStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = TelegramGroupStore(Path(self.directory.name) / 'groups.sqlite3')

    def tearDown(self):
        self.directory.cleanup()

    def test_safe_draft_is_normalized_and_audited(self):
        saved = self.store.save(policy())
        self.assertEqual(1, saved['revision'])
        self.assertEqual('unbound', saved['active_state'])
        self.assertEqual('manual_provider_required', saved['provisioning'])
        self.assertEqual(['Berlin-Shared-Apartment'], saved['project_allowlist'])
        self.assertTrue(saved['capabilities']['read_messages'])
        self.assertTrue(saved['capabilities']['reply_in_group'])
        for key in ('system_commands', 'shell_commands', 'network_access', 'plugin_app_access',
                    'filesystem_read', 'filesystem_write', 'external_writes', 'deployments', 'payments'):
            self.assertFalse(saved['capabilities'][key])
        current = self.store.snapshot()[0]
        self.assertEqual([1], [entry['revision'] for entry in current['audit']])

    def test_update_requires_exact_revision_and_keeps_history(self):
        first = self.store.save(policy())
        changed = policy(id=first['id'], notes='Reviewed again.')
        second = self.store.save(changed, 1)
        self.assertEqual(2, second['revision'])
        self.assertEqual([2, 1], [entry['revision'] for entry in self.store.snapshot()[0]['audit']])
        with self.assertRaisesRegex(ValueError, 'inzwischen geändert'):
            self.store.save(changed, 1)

    def test_only_unbound_draft_can_be_deleted(self):
        saved = self.store.save(policy())
        with self.assertRaisesRegex(ValueError, 'inzwischen geändert'):
            self.store.delete_draft(saved['id'], 0)
        self.store.delete_draft(saved['id'], saved['revision'])
        self.assertEqual([], self.store.snapshot())
        self.assertEqual(saved['id'], self.store.deleted_drafts()[0]['id'])
        with self.assertRaisesRegex(ValueError, 'inzwischen geändert'):
            self.store.delete_draft(saved['id'], saved['revision'])
        restored = self.store.restore_draft(saved['id'])
        self.assertEqual(saved['id'], restored['id'])
        self.assertEqual([], self.store.deleted_drafts())

    def test_wildcards_and_implicit_boolean_values_are_rejected(self):
        with self.assertRaisesRegex(ValueError, r'\* ist nicht erlaubt'):
            self.store.save(policy(project_allowlist=['*']))
        with self.assertRaisesRegex(ValueError, 'ausdrücklich'):
            self.store.save(policy(trigger={'mode': 'mention_only', 'respond_to_bots': 'false'}))
        with self.assertRaisesRegex(ValueError, 'nur für private'):
            self.store.save(policy(privacy='public'))

    def test_unknown_capabilities_and_invalid_identities_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'unbekannte Felder'):
            self.store.save(policy(capabilities={'arbitrary_command': True}))
        bad_members = [{'name': 'Max', 'role': 'member', 'telegram_username': '@x', 'telegram_user_id': 'abc'}]
        with self.assertRaisesRegex(ValueError, 'Telegram-Benutzername'):
            self.store.save(policy(members=bad_members))
        without_owner = [{'name': 'Max', 'role': 'member', 'telegram_username': '', 'telegram_user_id': ''}]
        with self.assertRaisesRegex(ValueError, 'mindestens eine verantwortliche Person'):
            self.store.save(policy(members=without_owner))


if __name__ == '__main__':
    unittest.main()
