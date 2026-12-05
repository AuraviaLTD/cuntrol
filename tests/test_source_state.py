import json
import time
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cuntrol.server import App
from cuntrol.sources import read_records


class InlineThread:
    def __init__(self, target, **kwargs):
        self.target = target

    def start(self):
        self.target()


class SourceIsolationTests(unittest.TestCase):
    def test_collector_failure_blocks_only_paperclip_even_in_shared_private_source(self):
        from datetime import datetime, timezone
        path = self.root / 'Personal' / 'native.json'
        native = json.loads((self.root / 'Personal' / 'card.json').read_text())
        native['id'] = 'paperclip-issue-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        path.write_text(json.dumps(native))
        health = self.root / 'collector.json'
        self.config['paperclip_projection'] = {'health_path':str(health)}
        self.app.refresh()
        stale = self.app.snapshot()
        cards = {c['id']:c for c in stale['cards']}
        self.assertTrue(stale['paperclip_projection_health'])
        self.assertTrue(cards[native['id']]['source_error'])
        self.assertEqual([], cards[native['id']]['choices'])
        self.assertIn(native['id'], self.app.stale_card_ids())
        self.assertNotIn('Personal', self.app.stale_card_ids())
        self.assertIsNone(cards['Personal']['source_error'])
        self.assertIsNone(cards['Team']['source_error'])
        self.assertEqual(['Continue'], cards['Personal']['choices'])
        version = stale['version']
        health.write_text(json.dumps(dict(state='ok',at=datetime.now(timezone.utc).isoformat())))
        self.app.refresh()
        recovered = self.app.snapshot()
        self.assertIsNone(recovered['paperclip_projection_health'])
        self.assertGreater(recovered['version'], version)
        self.assertIsNone(self.app.source_error_for(native['id']))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = {'sources': []}
        for name, visibility in [('Team', 'team'), ('Personal', 'private')]:
            folder = self.root / name
            folder.mkdir()
            record = dict(id=name, title=name, project='Test', status='BLOCKER',
                          outcome='Original', next='Respond', visibility=visibility,
                          team_safe=visibility == 'team', thread_id='owner', needs_owner=True, choices=['Continue'])
            (folder / 'card.json').write_text(json.dumps(record))
            self.config['sources'].append(dict(name=name, path=str(folder), visibility=visibility))
        self.app = App(self.config, self.root / 'state')

    def tearDown(self):
        self.app.close()
        self.app.instance_lock.close()
        self.temp.cleanup()

    def update(self, name, **fields):
        file = self.root / name / 'card.json'
        record = json.loads(file.read_text())
        record.update(fields)
        file.write_text(json.dumps(record))

    def test_bad_source_preserves_its_cards_while_healthy_changes_and_deletes(self):
        (self.root / 'Team/card.json').write_text('{broken')
        self.update('Personal', outcome='Fresh personal result')
        self.app.refresh()
        self.assertIsNone(self.app.global_source_error)
        cards = {c['id']: c for c in self.app.snapshot()['cards']}
        self.assertTrue(cards['Team']['source_error'])
        self.assertEqual([], cards['Team']['choices'])
        self.assertEqual('Original', cards['Team']['outcome'])
        self.assertIsNone(cards['Personal']['source_error'])
        self.assertEqual('Fresh personal result', cards['Personal']['outcome'])
        self.assertEqual(['Continue'], cards['Personal']['choices'])
        (self.root / 'Personal/card.json').unlink()
        self.app.refresh()
        self.assertEqual(['Team'], [c['id'] for c in self.app.snapshot()['cards']])
        (self.root / 'Team/card.json').write_text(json.dumps(dict(
            id='Team', title='Recovered', project='Test', status='Done', visibility='team', team_safe=True)))
        self.app.refresh()
        self.assertIsNone(self.app.error)
        self.assertEqual('Recovered', self.app.store.get('Team')[0]['title'])

    def test_missing_source_and_cold_start_keep_private_fallback_private(self):
        folder = self.root / 'Personal'
        folder.rename(self.root / 'Offline')
        self.app.refresh()
        self.assertTrue(self.app.source_error_for('Personal'))
        self.app.close()
        self.app.instance_lock.close()
        self.app = App(self.config, self.root / 'state')
        self.assertTrue(self.app.source_error_for('Personal'))
        personal = next(c for c in self.app.snapshot()['cards'] if c['id'] == 'Personal')
        self.assertEqual('private', personal['visibility'])
        self.assertEqual('Personal', personal['source'])
        self.assertEqual('Original', self.app.store.get('Personal')[0]['outcome'])
        (self.root / 'Offline').rename(folder)
        self.app.refresh()
        self.assertIsNone(self.app.error)

    def test_duplicate_ids_block_combined_snapshot_and_recover(self):
        self.update('Personal', id='Team')
        self.app.refresh()
        self.assertTrue(self.app.global_source_error)
        self.assertEqual({'Team', 'Personal'}, {c['id'] for c in self.app.snapshot()['cards']})
        self.assertTrue(all(c['source_error'] for c in self.app.snapshot()['cards']))
        self.update('Personal', id='Personal')
        self.app.refresh()
        self.assertIsNone(self.app.error)

    def test_unchanged_broken_source_is_not_decoded_each_tick(self):
        (self.root / 'Team/card.json').write_text('{broken')
        with patch('cuntrol.server.read_records', wraps=read_records) as read:
            self.app.refresh()
            self.app.refresh()
            self.assertEqual(1, read.call_count)
            self.update('Personal', outcome='Changed')
            self.app.refresh()
            self.assertEqual(2, read.call_count)

    def test_visibility_change_never_reuses_private_fallback_as_team(self):
        self.app.close()
        self.app.instance_lock.close()
        self.config['sources'][1]['visibility'] = 'team'
        self.app = App(self.config, self.root / 'state')
        self.assertEqual(['Team'], [c['id'] for c in self.app.snapshot()['cards']])
        self.assertTrue(self.app.source_failures)

    def test_transient_read_failure_recovers_without_metadata_change(self):
        self.update('Team', outcome='Recovered result')
        def once_unreadable(config, attachments):
            if read.call_count == 1:
                raise OSError('Transient read failure')
            return read_records(config, attachments)
        with patch('cuntrol.server.read_records', side_effect=once_unreadable) as read, patch(
                'cuntrol.source_state.time.monotonic', return_value=0) as clock:
            self.app.refresh()
            self.app.refresh()
            self.assertEqual(1, read.call_count)
            self.assertTrue(self.app.source_error_for('Team'))
            clock.return_value = 31
            self.app.refresh()
            self.assertEqual(2, read.call_count)
            self.assertIsNone(self.app.source_error_for('Team'))
            self.assertEqual('Recovered result', self.app.store.get('Team')[0]['outcome'])

    def test_removed_sources_remove_their_cards(self):
        self.config['sources'] = []
        self.app.refresh()
        self.assertEqual([], self.app.snapshot()['cards'])

    def test_stale_first_reply_does_not_starve_healthy_queue(self):
        for name in ('Team', 'Personal'):
            card, revision = self.app.store.get(name)
            self.app.store.begin_reply(name, name, revision, 'Continue')
            with patch('cuntrol.store.time.time', return_value=100):
                self.app.store.queue_reply(name, 'owner', 'Unavailable')
        (self.root / 'Team/card.json').write_text('{broken')
        self.app.refresh()
        self.app.desktop = Mock()
        self.app.desktop.send.return_value = 'Confirmed'
        with patch('cuntrol.store.time.time', return_value=1000), patch(
                'cuntrol.server.threading', SimpleNamespace(Thread=InlineThread)):
            self.app.wake_replies()
        self.app.desktop.send.assert_called_once()
        states = {c['id']: c['replies'][0]['state'] for c in self.app.store.snapshot()}
        self.assertEqual({'Team': 'queued', 'Personal': 'delivered'}, states)

    def test_a_reply_undeliverable_for_a_day_is_blocked_not_queued_forever(self):
        # 05.12.2026: Codex Desktop lost the interface on 22.11.; answers sat queued for weeks.
        card, revision = self.app.store.get('Team')
        self.app.store.begin_reply('late', 'Team', revision, 'Kündigen')
        self.app.store.queue_reply('late', 'owner', 'Unavailable.')
        self.assertEqual('queued', self.app.store.reply_state('late'))
        with patch('cuntrol.store.time.time', return_value=time.time() + 2 * 86400):
            self.app.store.queue_reply('late', 'owner', 'Unavailable.')
        self.assertEqual('blocked', self.app.store.reply_state('late'))
        with self.app.store.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM reply_queue WHERE id='late'").fetchone())

    def test_staleness_before_dispatch_queues_without_sending(self):
        card, revision = self.app.store.get('Team')
        self.app.store.begin_reply('reply', 'Team', revision, 'Continue')
        (self.root / 'Team/card.json').write_text('{broken')
        self.app.refresh()
        self.app.desktop = Mock()
        self.app.deliver_reply(card, revision, 'Continue', 'reply')
        self.app.desktop.send.assert_not_called()
        team = next(c for c in self.app.store.snapshot() if c['id'] == 'Team')
        self.assertEqual('queued', team['replies'][0]['state'])

    def test_action_result_worker_excludes_stale_targets_before_claim(self):
        for name in ('Team', 'Personal'):
            card, revision = self.app.store.get(name)
            self.app.action_events.begin(name, card, revision,
                dict(id='access', kind='open_login', label='Access'), [(card, revision, True)])
            self.app.action_events.finish(name, 'completed', 'Confirmed')
        (self.root / 'Team/card.json').write_text('{broken')
        self.app.refresh()
        self.app.desktop = Mock()
        self.app.desktop.send.return_value = 'Confirmed'
        with patch('cuntrol.server.threading', SimpleNamespace(Thread=InlineThread)):
            self.app.wake_deliveries()
        self.app.desktop.send.assert_called_once()
        self.assertIn('Personal', self.app.desktop.send.call_args.args[1])
        states = {name: rows[0]['delivery_state'] for name, rows in self.app.action_events.snapshot().items()}
        self.assertEqual({'Team': 'pending', 'Personal': 'delivered'}, states)

    def test_shared_result_waits_when_any_target_source_is_stale(self):
        team, team_revision = self.app.store.get('Team')
        personal, personal_revision = self.app.store.get('Personal')
        self.app.action_events.begin('shared', personal, personal_revision,
            dict(id='access', kind='open_login', label='Access'),
            [(personal, personal_revision, True), (team, team_revision, False)])
        self.app.action_events.finish('shared', 'completed', 'Confirmed')
        (self.root / 'Team/card.json').write_text('{broken')
        self.app.refresh()
        self.app.desktop = Mock()
        with patch('cuntrol.server.threading', SimpleNamespace(Thread=InlineThread)):
            self.app.wake_deliveries()
        self.app.desktop.send.assert_not_called()
        self.assertTrue(all(rows[0]['delivery_state'] == 'pending'
                            for rows in self.app.action_events.snapshot().values()))
