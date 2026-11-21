import unittest
from cuntrol.lanes import (LaneConfigError, LaneRegistry, codex_capacity, eligible,
                          opencode_capacity, project)


CODEX = {'id': 'codex', 'platform': 'codex', 'priority': 10, 'label': 'Codex Desktop',
         'runtime_ref': 'primary'}
CLAUDE = {'id': 'claude-sub', 'platform': 'opencode', 'priority': 20, 'profile': '/tmp/claude',
          'model': 'anthropic/claude-sonnet-4-6'}
ROUTER = {'id': 'kimi', 'platform': 'opencode', 'priority': 30, 'profile': '/tmp/kimi',
          'model': 'openrouter/moonshotai/kimi-k2', 'capabilities': ['read']}


def usage(percent, state='observed', snapshot_state='ok', runtime='primary', fresh='ok'):
    return dict(enabled=True, state=snapshot_state, freshness=dict(state=fresh),
                accounts=[dict(runtime_ref=runtime, provider_snapshot=dict(
                    state='observed', buckets=[dict(limit_id='codex', state=state,
                                                    remaining_percent=percent,
                                                    resets_at='2026-09-17T00:00:00Z')]))])


class LaneConfigTests(unittest.TestCase):
    def test_lanes_are_ordered_by_priority_then_id(self):
        registry = LaneRegistry({'enabled': True, 'lanes': [ROUTER, CODEX, CLAUDE]})
        self.assertEqual(['codex', 'claude-sub', 'kimi'], [lane['id'] for lane in registry])

    def test_duplicate_lane_id_is_rejected(self):
        with self.assertRaises(LaneConfigError):
            LaneRegistry({'enabled': True, 'lanes': [CODEX, dict(CODEX)]})

    def test_opencode_lane_requires_profile_and_qualified_model(self):
        for broken in ({**CLAUDE, 'profile': 'relative/path'}, {**CLAUDE, 'model': 'sonnet'}):
            with self.assertRaises(LaneConfigError):
                LaneRegistry({'enabled': True, 'lanes': [broken]})

    def test_provider_is_derived_from_the_model(self):
        registry = LaneRegistry({'enabled': True, 'lanes': [CLAUDE]})
        self.assertEqual('anthropic', registry.get('claude-sub')['provider'])

    def test_registry_without_lanes_is_disabled(self):
        self.assertFalse(LaneRegistry({'enabled': True, 'lanes': []}).enabled)
        self.assertFalse(LaneRegistry({'lanes': [CODEX]}).enabled)

    def test_exhausted_threshold_cannot_exceed_low_threshold(self):
        with self.assertRaises(LaneConfigError):
            LaneRegistry({'enabled': True, 'lanes': [CODEX], 'low_percent': 5, 'exhausted_percent': 40})


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.registry = LaneRegistry({'enabled': True, 'lanes': [CODEX, CLAUDE]})

    def test_observed_remaining_quota_classifies_the_codex_lane(self):
        lane = self.registry.get('codex')
        self.assertEqual('available', codex_capacity(usage(64), lane, 10, 1)['state'])
        self.assertEqual('low', codex_capacity(usage(7), lane, 10, 1)['state'])
        self.assertEqual('exhausted', codex_capacity(usage(0.5), lane, 10, 1)['state'])

    def test_stale_or_unreadable_usage_is_unknown_not_exhausted(self):
        lane = self.registry.get('codex')
        self.assertEqual('unknown', codex_capacity(usage(0, fresh='stale'), lane, 10, 1)['state'])
        self.assertEqual('unknown', codex_capacity(usage(0, snapshot_state='unavailable'), lane, 10, 1)['state'])
        self.assertEqual('unknown', codex_capacity({}, lane, 10, 1)['state'])

    def test_unobserved_bucket_does_not_report_a_limit(self):
        lane = self.registry.get('codex')
        self.assertEqual('unknown', codex_capacity(usage(0, state='reported'), lane, 10, 1)['state'])

    def test_another_runtime_does_not_describe_this_lane(self):
        lane = self.registry.get('codex')
        self.assertEqual('unknown', codex_capacity(usage(0, runtime='other'), lane, 10, 1)['state'])

    def test_opencode_capacity_follows_reachability_and_login(self):
        self.assertEqual('unknown', opencode_capacity(None)['state'])
        self.assertEqual('offline', opencode_capacity(dict(checked_at=1, running=False))['state'])
        self.assertEqual('offline', opencode_capacity(dict(checked_at=1, running=True, authenticated=False))['state'])
        self.assertEqual('available', opencode_capacity(dict(checked_at=1, running=True, authenticated=True))['state'])
        self.assertEqual('exhausted', opencode_capacity(
            dict(checked_at=1, running=True, authenticated=True, state='exhausted'))['state'])


class EligibilityTests(unittest.TestCase):
    def setUp(self):
        self.registry = LaneRegistry({'enabled': True, 'lanes': [CODEX, CLAUDE, ROUTER]})

    def lanes(self, codex_state, claude_state='available', router_state='available'):
        health = {'claude-sub': dict(checked_at=1, running=True, authenticated=claude_state == 'available',
                                     state='exhausted' if claude_state == 'exhausted' else 'ready'),
                  'kimi': dict(checked_at=1, running=True, authenticated=router_state == 'available',
                               state='exhausted' if router_state == 'exhausted' else 'ready')}
        percent = {'available': 60, 'low': 6, 'exhausted': 0.2}.get(codex_state)
        snapshot = usage(percent) if percent is not None else {}
        return project(self.registry, snapshot, health)

    def test_exhausted_lane_is_never_selected(self):
        ranked = eligible(self.lanes('exhausted'))
        self.assertEqual(['claude-sub'], [lane['id'] for lane in ranked])

    def test_failover_target_is_the_next_configured_lane(self):
        ranked = eligible(self.lanes('exhausted'), 'write', current='codex')
        self.assertEqual('claude-sub', ranked[0]['id'])

    def test_read_only_lane_is_excluded_from_write_work(self):
        self.assertNotIn('kimi', [lane['id'] for lane in eligible(self.lanes('available'), 'write')])
        self.assertIn('kimi', [lane['id'] for lane in eligible(self.lanes('available'), 'read')])

    def test_better_capacity_outranks_configured_priority(self):
        ranked = eligible(self.lanes('low'))
        self.assertEqual('claude-sub', ranked[0]['id'])

    def test_unknown_capacity_remains_usable_but_ranks_below_available(self):
        ranked = eligible(self.lanes(None))
        self.assertEqual(['claude-sub', 'codex'], [lane['id'] for lane in ranked])

    def test_the_holding_lane_keeps_its_place_on_a_tie(self):
        ranked = eligible(self.lanes('available'), 'write', current='claude-sub')
        self.assertEqual('claude-sub', ranked[0]['id'])


if __name__ == '__main__':
    unittest.main()


class PermissionTests(unittest.TestCase):
    """A lane's autonomy is explicit, bounded and never granted by default."""

    def lane(self, permissions):
        registry = LaneRegistry({'enabled': True, 'lanes': [{**CLAUDE, 'permissions': permissions}]})
        return registry.get('claude-sub')['permissions']

    def test_an_unconfigured_lane_grants_nothing(self):
        self.assertEqual([], LaneRegistry({'enabled': True, 'lanes': [CLAUDE]}).get('claude-sub')['permissions'])

    def test_the_compact_map_becomes_a_stable_ruleset(self):
        rules = self.lane({'bash': 'allow', 'edit': 'allow', 'webfetch': 'ask'})
        self.assertEqual([('bash', '*', 'allow'), ('edit', '*', 'allow'), ('webfetch', '*', 'ask')],
                         [(r['permission'], r['pattern'], r['action']) for r in rules])

    def test_explicit_rules_keep_the_owners_order(self):
        rules = self.lane([{'permission': 'bash', 'pattern': 'git push *', 'action': 'ask'},
                           {'permission': 'bash', 'pattern': '*', 'action': 'allow'}])
        self.assertEqual([('git push *', 'ask'), ('*', 'allow')],
                         [(r['pattern'], r['action']) for r in rules])

    def test_an_unknown_action_is_refused(self):
        for broken in ({'bash': 'yes'}, [{'permission': 'bash', 'pattern': '*', 'action': 'maybe'}]):
            with self.assertRaises(LaneConfigError):
                self.lane(broken)

    def test_a_malformed_rule_is_refused(self):
        for broken in ([{'permission': 'Bash!', 'pattern': '*', 'action': 'allow'}],
                       [{'permission': 'bash', 'pattern': '', 'action': 'allow'}],
                       ['bash'], 'bash'):
            with self.assertRaises(LaneConfigError):
                self.lane(broken)

    def test_too_many_rules_are_refused(self):
        with self.assertRaises(LaneConfigError):
            self.lane([{'permission': 'bash', 'pattern': f'cmd{i} *', 'action': 'allow'} for i in range(65)])
