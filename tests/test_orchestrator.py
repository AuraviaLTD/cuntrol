import tempfile
import unittest
import uuid
from pathlib import Path

from cuntrol.desktop import DeliveryError
from cuntrol.lanes import LaneRegistry, project
from cuntrol.orchestrator import Orchestrator
from cuntrol.store import Store

CODEX = {'id': 'codex', 'platform': 'codex', 'priority': 10, 'runtime_ref': 'primary'}
CLAUDE = {'id': 'claude-sub', 'platform': 'opencode', 'priority': 20, 'profile': '/tmp/claude',
          'model': 'anthropic/claude-sonnet-4-6'}


def usage(percent):
    return dict(enabled=True, state='ok', freshness=dict(state='ok'),
                accounts=[dict(runtime_ref='primary', provider_snapshot=dict(
                    state='observed', buckets=[dict(limit_id='codex', state='observed',
                                                    remaining_percent=percent,
                                                    resets_at='2026-09-17T00:00:00Z')]))])


class FakeRunner:
    """Records dispatches and returns the states the test prescribes."""

    def __init__(self):
        self.dispatched = []
        self.fail = {}
        self.states = {}

    def dispatch(self, lane_id, package):
        self.dispatched.append((lane_id, package['id'], package['attempt']))
        if lane_id in self.fail:
            raise self.fail[lane_id]
        return dict(handle=f'handle-{lane_id}-{package["attempt"]}', receipt='{}')

    def observe(self, lane_id, handle, target=None):
        return self.states.get(lane_id, dict(state='running', detail=''))


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'state.sqlite3')
        self.registry = LaneRegistry({'enabled': True, 'lanes': [CODEX, CLAUDE]})
        self.runner = FakeRunner()
        self.orchestrator = Orchestrator(self.store, self.runner)
        self.package = str(uuid.uuid4())

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def lanes(self, percent=60, claude=True):
        health = {'claude-sub': dict(checked_at=1, running=True, authenticated=claude, state='ready')}
        return project(self.registry, usage(percent), health)

    def submit(self, package_id=None, target='/repo/one', capability='write'):
        return self.orchestrator.submit(package_id or self.package, target, 'Titel',
                                        'Bitte die Sache erledigen.', capability)

    def state(self, package_id=None):
        packages = self.orchestrator.snapshot()['packages']
        return next(p for p in packages if p['id'] == (package_id or self.package))

    # ---- registration ----

    def test_resubmitting_the_same_id_never_forks_work(self):
        self.submit()
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.assertEqual(1, len(self.runner.dispatched))

    def test_the_same_id_cannot_be_reused_for_other_work(self):
        self.submit()
        with self.assertRaises(ValueError):
            self.orchestrator.submit(self.package, '/repo/two', 'Anders', 'Andere Anweisung.')

    # ---- routing ----

    def test_work_goes_to_the_highest_ranked_lane(self):
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.assertEqual([('codex', self.package, 1)], self.runner.dispatched)
        self.assertEqual('running', self.state()['state'])

    def test_exhausted_codex_sends_new_work_to_opencode(self):
        self.submit()
        self.orchestrator.tick(self.lanes(percent=0.2))
        self.assertEqual('claude-sub', self.runner.dispatched[0][0])

    def test_a_running_package_is_not_dispatched_again(self):
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.orchestrator.tick(self.lanes())
        self.assertEqual(1, len(self.runner.dispatched))

    def test_without_any_eligible_lane_the_package_is_blocked_not_sent(self):
        self.submit()
        self.orchestrator.tick(self.lanes(percent=0.2, claude=False))
        self.assertEqual([], self.runner.dispatched)
        self.assertEqual('blocked', self.state()['state'])

    # ---- one writer per target ----

    def test_a_second_package_waits_for_the_same_target(self):
        second = str(uuid.uuid4())
        self.submit()
        self.submit(second, target='/repo/one')
        self.orchestrator.tick(self.lanes())
        self.orchestrator.tick(self.lanes())
        self.assertEqual(1, len(self.runner.dispatched))
        self.assertEqual('queued', self.state(second)['state'])

    def test_a_different_target_runs_in_parallel(self):
        second = str(uuid.uuid4())
        self.submit()
        self.submit(second, target='/repo/two')
        self.orchestrator.tick(self.lanes())
        self.orchestrator.tick(self.lanes())
        self.assertEqual(2, len(self.runner.dispatched))

    # ---- automatic failover ----

    def test_exhaustion_moves_a_finished_turn_to_the_next_lane(self):
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.runner.states['codex'] = dict(state='idle', detail='')
        self.orchestrator.tick(self.lanes(percent=0.2))
        self.assertEqual('claude-sub', self.runner.dispatched[-1][0])
        self.assertEqual('claude-sub', self.state()['lane'])

    def test_exhaustion_never_starts_a_second_writer_on_a_live_turn(self):
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.runner.states['codex'] = dict(state='running', detail='')
        self.orchestrator.tick(self.lanes(percent=0.2))
        self.assertEqual(1, len(self.runner.dispatched))
        self.assertEqual('needs_reconcile', self.state()['state'])

    def test_an_unreadable_previous_lane_stops_the_handover(self):
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.runner.states['codex'] = dict(state='unknown', detail='')
        self.orchestrator.tick(self.lanes(percent=0.2))
        self.assertEqual(1, len(self.runner.dispatched))
        self.assertEqual('needs_reconcile', self.state()['state'])

    # ---- ambiguity ----

    def test_an_ambiguous_send_is_never_repeated(self):
        self.runner.fail['codex'] = DeliveryError('Keine Bestätigung.', ambiguous=True)
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.orchestrator.tick(self.lanes())
        self.assertEqual(1, len(self.runner.dispatched))
        self.assertEqual('needs_reconcile', self.state()['state'])

    def test_a_refused_send_frees_the_target_for_the_next_lane(self):
        self.runner.fail['codex'] = DeliveryError('Kontingent erschöpft.')
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.assertEqual('queued', self.state()['state'])
        del self.runner.fail['codex']
        self.orchestrator.tick(self.lanes(percent=0.2))
        self.assertEqual('claude-sub', self.runner.dispatched[-1][0])

    def test_a_dispatch_without_a_work_handle_is_not_treated_as_started(self):
        self.runner.dispatch = lambda lane_id, package: dict(handle=None, receipt='{}')
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.assertEqual('needs_reconcile', self.state()['state'])

    def test_the_owner_resolves_an_ambiguous_dispatch(self):
        self.runner.fail['codex'] = DeliveryError('Keine Bestätigung.', ambiguous=True)
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.orchestrator.reconciled(self.package, 'resume')
        self.assertEqual('queued', self.state()['state'])
        del self.runner.fail['codex']
        self.orchestrator.tick(self.lanes())
        self.assertEqual(2, len(self.runner.dispatched))

    def test_the_owner_can_close_an_ambiguous_dispatch_as_done(self):
        self.runner.fail['codex'] = DeliveryError('Keine Bestätigung.', ambiguous=True)
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.orchestrator.reconciled(self.package, 'completed')
        self.assertEqual('done', self.state()['state'])

    def test_reconciling_an_unaffected_package_is_refused(self):
        self.submit()
        self.orchestrator.tick(self.lanes())
        with self.assertRaises(ValueError):
            self.orchestrator.reconciled(self.package, 'resume')

    # ---- completion and restart ----

    def test_a_completed_turn_finishes_the_package_and_frees_the_target(self):
        self.submit()
        self.orchestrator.tick(self.lanes())
        self.runner.states['codex'] = dict(state='completed', detail='Fertig.')
        self.orchestrator.observe(self.lanes())
        self.assertEqual('done', self.state()['state'])
        self.assertEqual([], self.orchestrator.snapshot()['leases'])

    def test_an_interrupted_dispatch_becomes_ambiguous_after_a_restart(self):
        self.submit()
        with self.store.db() as db:
            db.execute('INSERT INTO dispatches VALUES(?,?,?,?,?,?,?,?,?)',
                       (str(uuid.uuid4()), self.package, 'codex', 1, 'sending', '', '', '', 0))
        restarted = Orchestrator(self.store, self.runner)
        self.assertEqual('needs_reconcile', self.state()['state'])
        restarted.tick(self.lanes())
        self.assertEqual([], self.runner.dispatched)

    def test_the_overview_never_exposes_the_instruction_text(self):
        self.submit()
        self.assertNotIn('instruction', self.state())

    # ---- hierarchy ----

    def test_a_package_keeps_its_project_for_the_overview(self):
        self.orchestrator.submit(self.package, '/repo/one', 'Titel', 'Anweisung.', project='NEBULITE')
        self.assertEqual('NEBULITE', self.state()['project'])

    def test_a_package_without_a_project_is_still_accepted(self):
        self.submit()
        self.assertEqual('', self.state()['project'] or '')

    def test_an_overlong_project_name_is_refused(self):
        with self.assertRaises(ValueError):
            self.orchestrator.submit(self.package, '/repo/one', 'Titel', 'Anweisung.', project='x' * 201)

    def test_an_existing_workspace_gains_the_project_column(self):
        # A database created before project membership existed must still open.
        with self.store.db() as db:
            db.execute('DROP TABLE packages')
            db.execute('CREATE TABLE packages(id TEXT PRIMARY KEY, target TEXT, title TEXT, '
                       'instruction TEXT, capability TEXT, state TEXT, lane TEXT, note TEXT, '
                       'source TEXT, created REAL, updated REAL)')
            db.execute("INSERT INTO packages VALUES('old','/repo/old','Alt','Anweisung.','write',"
                       "'queued',NULL,'','cockpit',1,1)")
        migrated = Orchestrator(self.store, self.runner)
        row = next(p for p in migrated.snapshot()['packages'] if p['id'] == 'old')
        self.assertIsNone(row['project'])
        self.assertEqual('queued', row['state'])


class LaneQuietTests(unittest.TestCase):
    """An account switch restarts the lane runtime only once its turns are over."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'state.sqlite3')
        self.registry = LaneRegistry({'enabled': True, 'lanes': [CODEX, CLAUDE]})
        self.runner = FakeRunner()
        self.orchestrator = Orchestrator(self.store, self.runner)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_running_or_unconfirmed_dispatch_blocks_a_restart(self):
        self.assertIsNone(self.orchestrator.lane_quiet('codex'))
        package = str(uuid.uuid4())
        self.orchestrator.submit(package, '/repo/one', 'Titel', 'Bitte erledigen.')
        self.orchestrator.tick(project(self.registry, usage(60), {}))
        self.assertIsNotNone(self.orchestrator.lane_quiet('codex'))
        self.runner.states['codex'] = dict(state='unknown', detail='')
        self.assertIsNotNone(self.orchestrator.lane_quiet('codex'))
        self.runner.states['codex'] = dict(state='idle', detail='')
        self.assertIsNone(self.orchestrator.lane_quiet('codex'))
        self.assertIsNone(self.orchestrator.lane_quiet('claude-sub'))

    def test_switching_lane_neither_takes_work_nor_triggers_failover(self):
        package = str(uuid.uuid4())
        self.orchestrator.submit(package, '/repo/one', 'Titel', 'Bitte erledigen.')
        self.orchestrator.tick(project(self.registry, usage(60), {}))
        health = {'claude-sub': dict(checked_at=1, running=True, authenticated=True)}
        lanes = project(self.registry, usage(0), health, dict(state='switching', runtime_ref='primary'))
        self.assertEqual([], [d for d in self.orchestrator.plan(lanes) if d['action'] == 'failover'])


if __name__ == '__main__':
    unittest.main()
