import unittest

from cuntrol import models
from cuntrol.models import FamilyResolver, family_of, newest_in_family

CATALOG = {
    'claude-sonnet-4-6': {'release_date': '2026-02-01'},
    'claude-sonnet-5-5': {'release_date': '2026-10-01'},
    'claude-sonnet-5-5-20261001': {'release_date': '2026-10-01'},
    'claude-opus-5-5': {'release_date': '2026-10-02'},
}


class FamilyTests(unittest.TestCase):
    def test_family_of_accepts_aliases_and_ids(self):
        self.assertEqual('sonnet', family_of('sonnet'))
        self.assertEqual('sonnet', family_of('claude-sonnet'))
        self.assertEqual('sonnet', family_of('claude-sonnet-4-6'))
        self.assertIsNone(family_of('kimi-k2'))

    def test_newest_by_release_date_prefers_the_undated_alias(self):
        self.assertEqual('claude-sonnet-5-5', newest_in_family(CATALOG, 'sonnet'))
        self.assertIsNone(newest_in_family(CATALOG, 'fable'))


class ResolverTests(unittest.TestCase):
    def test_resolves_once_and_caches(self):
        calls = []
        resolver = FamilyResolver(clock=lambda: 0.0)

        def listed():
            calls.append(1)
            return CATALOG

        self.assertEqual('claude-sonnet-5-5', resolver.resolve('anthropic', 'claude-sonnet-4-6', listed))
        self.assertEqual('claude-sonnet-5-5', resolver.resolve('anthropic', 'sonnet', listed))
        self.assertEqual(1, len(calls))

    def test_newer_model_after_the_cache_expires(self):
        now = [0.0]
        catalog = dict(CATALOG)
        resolver = FamilyResolver(clock=lambda: now[0])
        self.assertEqual('claude-sonnet-5-5', resolver.resolve('anthropic', 'sonnet', lambda: catalog))
        catalog['claude-sonnet-6'] = {'release_date': '2027-03-01'}
        now[0] += models.TTL_SECONDS + 1
        self.assertEqual('claude-sonnet-6', resolver.resolve('anthropic', 'sonnet', lambda: catalog))

    def test_failure_keeps_last_known_then_configured_id_then_default(self):
        now = [0.0]
        resolver = FamilyResolver(clock=lambda: now[0])

        def boom():
            raise RuntimeError('down')

        self.assertEqual('claude-sonnet-4-6', resolver.resolve('anthropic', 'claude-sonnet-4-6', boom))
        self.assertEqual('claude-haiku-5-5', resolver.resolve('anthropic', 'haiku', boom))
        self.assertEqual('claude-sonnet-5-5', resolver.resolve('anthropic', 'sonnet', lambda: CATALOG))
        now[0] += models.TTL_SECONDS + 1
        self.assertEqual('claude-sonnet-5-5', resolver.resolve('anthropic', 'sonnet', boom))

    def test_pin_and_other_providers_are_untouched(self):
        resolver = FamilyResolver()
        self.assertEqual('claude-sonnet-4-6', resolver.resolve('anthropic', 'claude-sonnet-4-6', lambda: CATALOG, pin=True))
        self.assertEqual('moonshotai/kimi-k2', resolver.resolve('openrouter', 'moonshotai/kimi-k2', lambda: CATALOG))


if __name__ == '__main__':
    unittest.main()
