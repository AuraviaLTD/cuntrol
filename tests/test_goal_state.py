import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cuntrol.goal_state import GoalState


OWNER = '11111111-1111-4111-8111-111111111111'
UNSTARTED = '22222222-2222-4222-8222-222222222222'


class GoalStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.goals = root / 'goals.sqlite3'
        self.history = root / 'history.sqlite3'
        self.package = root / 'package.json'
        self.package.write_text(json.dumps({'targets':[{'thread_id':OWNER,'project':'alpha','next_action':'Run the accepted check.'}]}))
        with sqlite3.connect(self.goals) as db:
            db.execute('''CREATE TABLE thread_goals (
                thread_id TEXT PRIMARY KEY, goal_id TEXT, objective TEXT, status TEXT,
                token_budget INTEGER, tokens_used INTEGER, time_used_seconds INTEGER,
                created_at_ms INTEGER, updated_at_ms INTEGER)''')
            db.executemany('INSERT INTO thread_goals VALUES (?,?,?,?,?,?,?,?,?)', [
                (OWNER, 'goal-running', 'Ship the verified result', 'active', None, 120, 10, 200000, 260000),
                (UNSTARTED, 'goal-new', 'Begin useful work', 'active', None, 0, 0, 300000, 300000),
            ])
        with sqlite3.connect(self.history) as db:
            db.execute('''CREATE TABLE thread_turns (
                thread_id TEXT, turn_id TEXT, rollout_ordinal INTEGER, status TEXT,
                error_json TEXT, started_at INTEGER, completed_at INTEGER,
                final_agent_item_id TEXT)''')
            db.execute('''CREATE TABLE thread_items (
                thread_id TEXT, turn_id TEXT, item_id TEXT, item_json TEXT)''')
            db.executemany('INSERT INTO thread_turns VALUES (?,?,?,?,?,?,?,?)', [
                (OWNER, 'turn-done', 1, 'completed', None, 210, 220, 'final-1'),
                (OWNER, 'turn-live', 2, 'inProgress', None, 250, None, None),
                (UNSTARTED, 'turn-before-goal', 1, 'inProgress', None, 250, None, None),
            ])
            db.execute('INSERT INTO thread_items VALUES (?,?,?,?)',
                       (OWNER, 'turn-done', 'final-1', json.dumps({'type':'agentMessage','phase':'final_answer','text':'Verified result'})))

    def tearDown(self):
        self.tmp.cleanup()

    def test_active_goal_is_distinct_from_running_turn_and_keeps_result_evidence(self):
        state = GoalState(self.goals, self.history, package_path=self.package)
        cards = [dict(id='project:one', thread_id=OWNER), dict(id='project:two', thread_id=UNSTARTED)]
        self.assertTrue(state.refresh(cards))
        projected = {card['id']: card['goal'] for card in state.project(cards)}
        running = projected['project:one']
        self.assertEqual('active', running['status'])
        self.assertEqual('running', running['work_state'])
        self.assertEqual(210, running['actual_start_at'])
        self.assertEqual('turn-live', running['current_turn']['id'])
        self.assertEqual('Verified result', running['last_result']['text'])
        self.assertEqual('alpha', running['project_key'])
        self.assertEqual('Run the accepted check.', running['next_action'])
        unstarted = projected['project:two']
        self.assertEqual('active', unstarted['status'])
        self.assertEqual('not_started', unstarted['work_state'])
        self.assertIsNone(unstarted['current_turn'], 'A turn predating the goal was treated as its start')
        self.assertIsNone(unstarted['last_result'])
        with sqlite3.connect(self.goals) as db:
            db.execute('UPDATE thread_goals SET tokens_used=tokens_used+100, time_used_seconds=time_used_seconds+5, updated_at_ms=updated_at_ms+5000 WHERE thread_id=?', (OWNER,))
        self.assertFalse(state.refresh(cards), 'Usage-only counters caused a project-state redraw')
        selected = state.project([
            dict(id='task:alpha-work', thread_id=OWNER, kind='Execution', project='alpha', status='In Progress'),
            dict(id='project:alpha', thread_id=OWNER, kind='Project', project='alpha', status='To-Do'),
        ])
        self.assertFalse(selected[0]['goal_primary'])
        self.assertTrue(selected[1]['goal_primary'])

    def test_allowlisted_master_without_native_goal_remains_visible_and_distinct(self):
        missing = '33333333-3333-4333-8333-333333333333'
        package = Path(self.tmp.name) / 'missing-package.json'
        package.write_text(json.dumps({'targets':[{'thread_id':missing,'project':'marketing','objective':'Assigned revenue work','next_action':'Check conversion.'}]}))
        with sqlite3.connect(self.history) as db:
            db.execute('INSERT INTO thread_turns VALUES (?,?,?,?,?,?,?,?)', (missing,'turn-live',1,'inProgress',None,400,None,None))
        state = GoalState(self.goals, self.history, package_path=package, master_threads=[missing],
                          master_names={missing:'NEBULITE sales'})
        card = dict(id='project:marketing',thread_id=missing,kind='Project',project='Marketing',status='In Progress')
        state.refresh([card]); projected = state.project([card])[0]
        self.assertTrue(projected['goal_primary'])
        self.assertEqual('missing', projected['goal']['status'])
        self.assertEqual('assigned', projected['goal']['objective_source'])
        self.assertEqual('Assigned revenue work', projected['goal']['objective'])
        self.assertEqual('NEBULITE sales', projected['goal']['name'])
        self.assertEqual('running', projected['goal']['work_state'])

    def test_failure_and_usage_limit_do_not_become_running_work(self):
        with sqlite3.connect(self.goals) as db:
            db.execute("UPDATE thread_goals SET status='usage_limited' WHERE thread_id=?", (OWNER,))
        state = GoalState(self.goals, self.history)
        card = dict(id='project:one', thread_id=OWNER)
        state.refresh([card]); goal = state.project([card])[0]['goal']
        self.assertEqual('limited', goal['work_state'])
        with sqlite3.connect(self.goals) as db:
            db.execute("UPDATE thread_goals SET status='active' WHERE thread_id=?", (OWNER,))
        with sqlite3.connect(self.history) as db:
            db.execute("UPDATE thread_turns SET status='failed', error_json=? WHERE turn_id='turn-live'",
                       (json.dumps({'message':'nightly system failure'}),))
        state.refresh([card]); goal = state.project([card])[0]['goal']
        self.assertEqual('stopped', goal['work_state'])
        self.assertEqual('nightly system failure', goal['last_error'])
        with sqlite3.connect(self.goals) as db:
            db.execute("UPDATE thread_goals SET status='usage_limited' WHERE thread_id=?", (OWNER,))
        state.refresh([card]); goal = state.project([card])[0]['goal']
        self.assertEqual('limited', goal['work_state'])


if __name__ == '__main__':
    unittest.main()
