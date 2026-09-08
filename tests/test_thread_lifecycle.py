import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from worksignal.thread_lifecycle import ThreadLifecycle, MAX_OWNERS, QUERY_BATCH


OWNER = str(uuid.UUID(int=1))
OTHER = str(uuid.UUID(int=2))


def card(owner=OWNER, **updates):
    return dict(dict(id='synthetic-card', thread_id=owner, host_id='local',
                     revision='unchanged-revision', archived=False, archived_at=None,
                     visibility='private', title='Private source title'), **updates)


class ThreadLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'state.sqlite3'
        self.cache = self.root / 'thread-lifecycle.json'
        self.create_db(self.path)
        self.monitor = ThreadLifecycle(self.path, self.cache)
        self.cards = [card()]

    def create_db(self, path, owners=((OWNER, 0, None),)):
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE threads(id TEXT PRIMARY KEY, archived INTEGER, archived_at INTEGER, title TEXT, first_user_message TEXT)')
            db.executemany('INSERT INTO threads VALUES(?,?,?,\'private-title\',\'private-history\')', owners)

    def update(self, archived, archived_at=None, owner=OWNER):
        with sqlite3.connect(self.path) as db:
            db.execute('UPDATE threads SET archived=?,archived_at=? WHERE id=?', (archived, archived_at, owner))

    def remove(self, owner=OWNER):
        with sqlite3.connect(self.path) as db:
            db.execute('DELETE FROM threads WHERE id=?', (owner,))

    def projected(self, cards=None):
        return self.monitor.project(cards or self.cards)[0]

    def test_archive_restore_and_projection_do_not_change_source_or_manual_archive(self):
        self.assertTrue(self.monitor.refresh(self.cards))
        self.assertEqual('active', self.projected()['owner_state'])
        self.assertFalse(self.projected()['owner_state_stale'])
        self.assertFalse(self.monitor.refresh(self.cards))
        self.update(1, 12345)
        self.assertTrue(self.monitor.refresh(self.cards))
        projected = self.projected()
        self.assertEqual('archived', projected['owner_state'])
        self.assertEqual(12345, projected['owner_archived_at'])
        self.assertFalse(projected['archived'])
        self.assertEqual(card(), self.cards[0])
        manual = card(archived=True, archived_at=678)
        self.update(0)
        self.assertTrue(self.monitor.refresh([manual]))
        self.assertEqual('active', self.projected([manual])['owner_state'])
        self.assertTrue(self.projected([manual])['archived'])
        self.assertEqual(678, self.projected([manual])['archived_at'])
        self.assertEqual('unchanged-revision', self.projected()['revision'])

    def test_unknown_remote_and_invalid_owners_are_never_removed(self):
        self.update(1, 12345)
        cards = [card(OTHER), card(OWNER, host_id='remote'), card('unregistered-import'), card(None), card(OWNER)]
        for _ in range(3):
            self.monitor.refresh(cards)
        projected = self.monitor.project(cards)
        self.assertTrue(all(c['owner_state'] == 'unknown' for c in projected[:4]))
        self.assertTrue(all(c['owner_state_stale'] is False for c in projected[:4]))
        self.assertEqual('archived', projected[4]['owner_state'])

    def test_two_healthy_absences_required_for_previously_seen_owner(self):
        self.monitor.refresh(self.cards)
        self.remove()
        self.assertTrue(self.monitor.refresh(self.cards))
        self.assertEqual('active', self.projected()['owner_state'])
        self.assertTrue(self.projected()['owner_state_stale'])
        self.assertTrue(self.monitor.refresh(self.cards))
        self.assertEqual('removed', self.projected()['owner_state'])
        self.assertFalse(self.projected()['owner_state_stale'])
        self.assertFalse(self.monitor.refresh(self.cards))
        self.assertEqual(card(), self.cards[0])

    def test_known_deletion_detection_survives_monitor_restart(self):
        self.monitor.refresh(self.cards)
        self.remove()
        self.monitor = ThreadLifecycle(self.path, self.cache)
        self.assertEqual('active', self.projected()['owner_state'])
        self.assertTrue(self.projected()['owner_state_stale'])
        self.monitor.refresh(self.cards)
        self.assertEqual('active', self.projected()['owner_state'])
        self.monitor.refresh(self.cards)
        self.assertEqual('removed', self.projected()['owner_state'])

    def test_old_owner_presence_survives_reassignment_without_querying_unreferenced_tasks(self):
        self.monitor.refresh(self.cards)
        self.remove()
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO threads(id,archived) VALUES(?,0)', (OTHER,))
        reassigned = [card(OTHER)]
        with patch.object(self.monitor, '_read', wraps=self.monitor._read) as read:
            self.monitor.refresh(reassigned)
            self.assertEqual([OTHER], read.call_args.args[0])
        self.assertEqual('active', self.projected()['owner_state'])
        self.assertTrue(self.projected()['owner_state_stale'])
        self.monitor = ThreadLifecycle(self.path, self.cache)
        # A queued result explicitly targets the previous owner after reassignment.
        targets = reassigned + self.cards
        self.monitor.refresh(targets)
        self.assertEqual(('active', True), (self.projected()['owner_state'], self.projected()['owner_state_stale']))
        self.monitor.refresh(targets)
        self.assertEqual(('removed', False), (self.projected()['owner_state'], self.projected()['owner_state_stale']))

    def test_cache_bound_evicts_only_unreferenced_owners(self):
        owners = [str(uuid.UUID(int=n)) for n in range(1, 5)]
        with sqlite3.connect(self.path) as db:
            db.executemany('INSERT OR IGNORE INTO threads(id,archived) VALUES(?,0)', [(owner,) for owner in owners])
        with patch('worksignal.thread_lifecycle.MAX_OWNERS', 3):
            self.monitor.refresh([card(owner) for owner in owners[:3]])
            self.monitor.refresh([card(owners[3])])
            saved = json.loads(self.cache.read_text())['owners']
            self.assertEqual(set(owners[1:]), set(saved))
            wanted = [card(owner) for owner in owners[:2]]
            self.monitor.refresh(wanted)
            saved = json.loads(self.cache.read_text())['owners']
            self.assertEqual(3, len(saved))
            self.assertTrue(set(owners[:2]).issubset(saved))
            self.assertTrue(all(c['owner_state'] == 'active' for c in self.monitor.project(wanted)))

    def test_read_failure_retains_last_known_archive_and_cannot_create_database(self):
        self.update(1, 12345)
        self.monitor.refresh(self.cards)
        held = self.root / 'held.sqlite3'
        self.path.rename(held)
        self.assertTrue(self.monitor.refresh(self.cards))
        self.assertEqual('archived', self.projected()['owner_state'])
        self.assertEqual(12345, self.projected()['owner_archived_at'])
        self.assertTrue(self.projected()['owner_state_stale'])
        self.assertFalse(self.path.exists())
        self.assertNotIn(str(self.root), self.monitor.error)
        self.assertFalse(self.monitor.refresh(self.cards))
        held.rename(self.path)
        self.assertTrue(self.monitor.refresh(self.cards))
        self.assertFalse(self.projected()['owner_state_stale'])

    def test_replacement_database_cannot_turn_old_absence_into_deletion(self):
        self.update(1, 12345)
        self.monitor.refresh(self.cards)
        self.path.rename(self.root / 'original.sqlite3')
        self.create_db(self.path, [(OTHER, 1, 45678)])
        cards = self.cards + [card(OTHER, id='other-card')]
        for _ in range(3):
            self.monitor.refresh(cards)
        before, current = self.monitor.project(cards)
        self.assertEqual(('archived', True), (before['owner_state'], before['owner_state_stale']))
        self.assertEqual(('archived', False), (current['owner_state'], current['owner_state_stale']))
        self.assertEqual(45678, current['owner_archived_at'])
        self.monitor = ThreadLifecycle(self.path, self.cache)
        for _ in range(3):
            self.monitor.refresh(cards)
        self.assertEqual(('archived', True), (self.projected()['owner_state'], self.projected()['owner_state_stale']))

    def test_reappearing_owner_recovers_and_can_be_unarchived(self):
        self.monitor.refresh(self.cards)
        self.remove()
        self.monitor.refresh(self.cards)
        self.monitor.refresh(self.cards)
        self.assertEqual('removed', self.projected()['owner_state'])
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO threads(id,archived) VALUES(?,0)', (OWNER,))
        self.monitor.refresh(self.cards)
        self.assertEqual(('active', False), (self.projected()['owner_state'], self.projected()['owner_state_stale']))

    def test_cache_private_atomic_and_only_lifecycle_metadata(self):
        before = self.path.read_bytes()
        self.monitor.refresh(self.cards)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(0o600, self.cache.stat().st_mode & 0o777)
        self.assertFalse(list(self.root.glob('.thread-lifecycle-*')))
        saved = self.cache.read_text()
        for private in ('private-title', 'private-history', 'Private source title', 'unchanged-revision'):
            self.assertNotIn(private, saved)
        self.assertEqual({OWNER}, set(json.loads(saved)['owners']))
        self.assertEqual({'state', 'archived_at', 'observed', 'missing'}, set(json.loads(saved)['owners'][OWNER]))

    def test_disabled_or_incompatible_database_does_not_hide_unknown_cards(self):
        disabled = ThreadLifecycle(None, self.cache)
        self.assertFalse(disabled.refresh(self.cards))
        self.assertEqual(('unknown', False), tuple(disabled.project(self.cards)[0][k] for k in ('owner_state', 'owner_state_stale')))
        self.assertFalse(self.cache.exists())
        with sqlite3.connect(self.path) as db:
            db.execute('DROP TABLE threads')
        self.assertTrue(self.monitor.refresh(self.cards))
        self.assertEqual(('unknown', True), (self.projected()['owner_state'], self.projected()['owner_state_stale']))

    def test_failed_read_breaks_consecutive_absence_evidence(self):
        self.monitor.refresh(self.cards)
        self.remove()
        self.monitor.refresh(self.cards)
        with patch.object(self.monitor, '_read', side_effect=sqlite3.OperationalError('private failure')):
            self.monitor.refresh(self.cards)
        self.monitor.refresh(self.cards)
        self.assertEqual('active', self.projected()['owner_state'])
        self.monitor.refresh(self.cards)
        self.assertEqual('removed', self.projected()['owner_state'])

    def test_batched_queries_and_reference_limit(self):
        owners = [str(uuid.UUID(int=n)) for n in range(1, QUERY_BATCH + 3)]
        with sqlite3.connect(self.path) as db:
            db.executemany('INSERT OR IGNORE INTO threads(id,archived) VALUES(?,0)', [(owner,) for owner in owners])
        cards = [card(owner, id=str(n)) for n, owner in enumerate(owners)]
        self.monitor.refresh(cards)
        self.assertTrue(all(c['owner_state'] == 'active' for c in self.monitor.project(cards)))
        oversized = [card(str(uuid.UUID(int=n))) for n in range(1, MAX_OWNERS + 2)]
        with patch.object(self.monitor, '_read') as read:
            self.monitor.refresh(oversized)
            read.assert_not_called()
        self.assertEqual(('active', True), (self.projected()['owner_state'], self.projected()['owner_state_stale']))

    def test_malformed_or_other_database_cache_is_not_deletion_evidence(self):
        self.cache.write_text('{broken')
        self.monitor = ThreadLifecycle(self.path, self.cache)
        self.remove()
        self.monitor.refresh(self.cards)
        self.assertEqual('unknown', self.projected()['owner_state'])
        self.monitor = ThreadLifecycle(self.root / 'another.sqlite3', self.cache)
        self.monitor.refresh(self.cards)
        self.assertEqual('unknown', self.projected()['owner_state'])


if __name__ == '__main__':
    unittest.main()
