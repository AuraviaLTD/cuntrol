"""Read-only native goal and turn evidence for existing Cuntrol owners.

This projection uses Codex's existing goal and history databases. It never
creates goals, starts turns, wakes tasks, or runs a separate polling loop.
"""
import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path


MAX_OWNERS = 128
MAX_OBJECTIVE = 12000
MAX_RESULT = 6000
READ_TIMEOUT_SECONDS = 1.5


def _owner(card):
    if card.get('host_id', 'local') != 'local':
        return None
    value = card.get('thread_id')
    try:
        return value if isinstance(value, str) and str(uuid.UUID(value)) == value else None
    except (ValueError, AttributeError):
        return None


def _path(value, fallback=None):
    if value:
        return Path(value).expanduser().absolute()
    return Path(fallback).expanduser().absolute() if fallback else None


def _connect(path, deadline):
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.2)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
    return db


def _message(raw):
    try:
        item = json.loads(raw)
    except (TypeError, ValueError):
        return ''
    if not isinstance(item, dict) or item.get('type') != 'agentMessage' or not isinstance(item.get('text'), str):
        return ''
    return item['text'][:MAX_RESULT]


class GoalState:
    def __init__(self, goals_db=None, history_db=None, state_db=None, package_path=None, master_threads=None,
                 master_names=None):
        state = _path(state_db)
        self.goals_path = _path(goals_db, state.with_name('goals_1.sqlite') if state else None)
        self.history_path = _path(history_db, state.with_name('thread_history_1.sqlite') if state else None)
        self.package_path = _path(package_path)
        self.master_threads = ({value for value in master_threads if _owner({'thread_id': value})}
                               if isinstance(master_threads, list) else None)
        self.master_names = ({owner: name[:200] for owner, name in master_names.items()
                              if _owner({'thread_id': owner}) and isinstance(name, str) and name.strip()}
                             if isinstance(master_names, dict) else {})
        self.error = None
        self._goals = {}

    def _packages(self):
        if not self.package_path:
            return {}
        if self.package_path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError('Goal package is too large')
        raw = json.loads(self.package_path.read_text())
        targets = raw.get('targets') if isinstance(raw, dict) else None
        if not isinstance(targets, list) or len(targets) > MAX_OWNERS:
            raise ValueError('Goal package targets are invalid')
        result = {}
        for item in targets:
            if not isinstance(item, dict) or _owner({'thread_id': item.get('thread_id')}) is None:
                continue
            project = item.get('project') if isinstance(item.get('project'), str) else ''
            next_action = item.get('next_action') if isinstance(item.get('next_action'), str) else ''
            objective = item.get('objective') if isinstance(item.get('objective'), str) else ''
            result[item['thread_id']] = dict(project=project[:200], next_action=next_action[:3000],
                                             objective=objective[:MAX_OBJECTIVE])
        return result

    def _read(self, wanted):
        if not self.goals_path or not self.history_path:
            return {}
        deadline = time.monotonic() + READ_TIMEOUT_SECONDS
        placeholders = ','.join('?' for _ in wanted)
        with closing(_connect(self.goals_path, deadline)) as goals_db:
            goals = {row['thread_id']: dict(row) for row in goals_db.execute(
                f'SELECT thread_id, goal_id, objective, status, created_at_ms '
                f'FROM thread_goals WHERE thread_id IN ({placeholders})', wanted)}
        ids = wanted
        placeholders = ','.join('?' for _ in ids)
        with closing(_connect(self.history_path, deadline)) as history_db:
            latest = {row['thread_id']: dict(row) for row in history_db.execute(
                f'''SELECT t.thread_id, t.turn_id, t.status, t.error_json, t.started_at, t.completed_at,
                           t.final_agent_item_id, t.rollout_ordinal
                    FROM thread_turns t JOIN (
                      SELECT thread_id, MAX(rollout_ordinal) AS ordinal FROM thread_turns
                      WHERE thread_id IN ({placeholders}) GROUP BY thread_id
                    ) x ON x.thread_id=t.thread_id AND x.ordinal=t.rollout_ordinal''', ids)}
            completed = {row['thread_id']: dict(row) for row in history_db.execute(
                f'''SELECT t.thread_id, t.turn_id, t.started_at, t.completed_at, t.final_agent_item_id,
                           i.item_json
                    FROM thread_turns t JOIN (
                      SELECT thread_id, MAX(rollout_ordinal) AS ordinal FROM thread_turns
                      WHERE thread_id IN ({placeholders}) AND status='completed' GROUP BY thread_id
                    ) x ON x.thread_id=t.thread_id AND x.ordinal=t.rollout_ordinal
                    LEFT JOIN thread_items i ON i.thread_id=t.thread_id AND i.turn_id=t.turn_id
                                             AND i.item_id=t.final_agent_item_id''', ids)}
            first_starts = {}
            for owner in goals:
                created = goals[owner]['created_at_ms'] / 1000
                row = history_db.execute(
                    'SELECT MIN(started_at) AS started_at FROM thread_turns WHERE thread_id=? AND started_at>=?',
                    (owner, created - 1)).fetchone()
                if row and row['started_at'] is not None:
                    first_starts[owner] = row['started_at']
        packages = self._packages()
        projected = {}
        for owner in ids:
            goal = goals.get(owner)
            turn = latest.get(owner)
            result = completed.get(owner)
            status = goal['status'] if goal else 'missing'
            goal_created = goal['created_at_ms'] / 1000 if goal else None
            relevant_turn = (turn if not goal or (turn and turn.get('started_at') is not None
                                                   and turn['started_at'] >= goal_created - 1) else None)
            relevant_result = (result if not goal or (result and result.get('completed_at') is not None
                                                       and result['completed_at'] >= goal_created - 1) else None)
            if status == 'missing':
                work_state = 'running' if turn and turn['status'] == 'inProgress' else 'no_goal'
            elif status == 'complete':
                work_state = 'complete'
            elif status in ('usage_limited', 'budget_limited'):
                work_state = 'limited'
            elif status in ('paused', 'blocked'):
                work_state = status
            elif relevant_turn and relevant_turn['status'] == 'inProgress':
                work_state = 'running'
            elif not relevant_turn:
                work_state = 'not_started'
            elif relevant_turn['status'] in ('failed', 'interrupted'):
                work_state = 'stopped'
            else:
                work_state = 'idle'
            error = None
            error_turn = turn if not goal else relevant_turn
            if error_turn and error_turn.get('error_json'):
                try:
                    raw = json.loads(error_turn['error_json'])
                    error = raw.get('message') if isinstance(raw, dict) and isinstance(raw.get('message'), str) else None
                except ValueError:
                    pass
            projected[owner] = dict(
                id=goal['goal_id'] if goal else None,
                objective=(goal['objective'][:MAX_OBJECTIVE] if goal else packages.get(owner, {}).get('objective', '')),
                objective_source='native' if goal else 'assigned', status=status,
                created_at=goal_created,
                work_state=work_state, actual_start_at=first_starts.get(owner) or (turn.get('started_at') if not goal and turn else None),
                current_turn=(dict(id=relevant_turn['turn_id'], status=relevant_turn['status'],
                                   started_at=relevant_turn['started_at']) if relevant_turn else None),
                last_result=(dict(text=_message(relevant_result.get('item_json')), turn_id=relevant_result['turn_id'],
                                  completed_at=relevant_result['completed_at']) if relevant_result else None),
                last_error=error,
                project_key=packages.get(owner, {}).get('project', ''),
                name=self.master_names.get(owner, ''),
                next_action=packages.get(owner, {}).get('next_action', ''),
            )
        return projected

    def refresh(self, cards):
        wanted = sorted({owner for card in cards if (owner := _owner(card))})
        if self.master_threads is not None:
            wanted = [owner for owner in wanted if owner in self.master_threads]
        old = self._goals
        old_error = self.error
        try:
            if len(wanted) > MAX_OWNERS:
                raise ValueError('Too many goal owners')
            self._goals = self._read(wanted) if wanted else {}
            self.error = None
        except (OSError, sqlite3.Error, ValueError, TypeError):
            self.error = 'Goal- und Arbeitsstand sind vorübergehend nicht lesbar.'
        return old != self._goals or old_error != self.error

    def project(self, cards):
        owners = {}
        for card in cards:
            owner = _owner(card)
            if owner in self._goals:
                owners.setdefault(owner, []).append(card)
        primary = {}
        for owner, items in owners.items():
            key = self._goals[owner].get('project_key', '').lower()
            def rank(card):
                exact = card.get('id') == 'project:' + key if key else False
                named = str(card.get('project', '')).lower() == key if key else False
                return (exact, card.get('kind') == 'Project' and named, card.get('kind') == 'Project',
                        card.get('status') != 'Done', card.get('kind') != 'Mail', str(card.get('verified_at', '')))
            primary[owner] = max(items, key=rank).get('id')
        result = []
        for card in cards:
            owner = _owner(card)
            extra = ({'goal': dict(self._goals[owner]), 'goal_primary': card.get('id') == primary[owner]}
                     if owner in self._goals else {})
            result.append({**card, **extra})
        return result
