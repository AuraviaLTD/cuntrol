import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuntrol import notify
from cuntrol.sources import read_records


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / 'records'
        patcher = mock.patch.dict(os.environ, {'CLAUDE_CODE_HOST_SESSION_ID': ''})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def source(self, **extra):
        return {'sources': [{'name': 'Meldungen', 'path': str(self.dir), 'visibility': 'private', 'replies': False, **extra}],
                'intake_thread': '01a07896-f03f-7ea3-80bb-0457a16386fb'}

    def test_card_reads_as_owner_question_without_codex_route(self):
        record = notify.build('helio-web', 'Migration löscht Spalte X – ok? Empfehlung: ja',
                              url='https://paperclip.auravia.ltd/AUR/issues/AUR-1', details='Mehr Text\nzweite Zeile')
        notify.save(record, self.dir)
        [card] = read_records(self.source())
        self.assertTrue(card['id'].startswith('notify-helio-web-'))
        self.assertIs(card['needs_owner'], True)
        self.assertEqual(card['status'], 'Waiting')
        self.assertEqual(card['source_url'], 'https://paperclip.auravia.ltd/AUR/issues/AUR-1')
        self.assertNotIn('thread_id', card)  # never the Codex intake thread
        self.assertEqual(card['choices'], [])
        self.assertIn('zweite Zeile', card['details'])

    def test_invalid_card_is_never_written(self):
        record = notify.build('x', 'Frage', url='http://nicht-https.example')
        with self.assertRaises(ValueError):
            notify.save(record, self.dir)
        self.assertEqual(list(self.dir.glob('*.json')) if self.dir.exists() else [], [])

    def test_key_updates_one_card_and_unchanged_is_not_rewritten(self):
        a = notify.build('p', 'Frage eins', key='Sellbird helio/abc')
        b = notify.build('p', 'Frage eins', key='Sellbird helio/abc')
        b['verified_at'] = a['verified_at']
        b['evidence'] = a['evidence']
        self.assertEqual(a['id'], 'notify-sellbird-helio-abc')
        self.assertTrue(notify.save(a, self.dir)[1])
        self.assertFalse(notify.save(b, self.dir)[1])
        c = notify.build('p', 'Frage zwei', key='Sellbird helio/abc')
        self.assertTrue(notify.save(c, self.dir)[1])
        self.assertEqual(len(list(self.dir.glob('*.json'))), 1)
        self.assertNotEqual(notify.push_key(a), notify.push_key(c))  # a changed question rings again

    def test_done_closes_the_card(self):
        notify.save(notify.build('p', 'Frage', key='k1'), self.dir)
        notify.done('k1', self.dir)
        [card] = read_records(self.source())
        self.assertEqual(card['status'], 'Done')
        self.assertIs(card['needs_owner'], False)

    def test_claude_chat_is_named_on_the_card(self):
        with mock.patch.dict(os.environ, {'CLAUDE_CODE_HOST_SESSION_ID': 'local_11111111-2222-3333-4444-555555555555'}):
            record = notify.build('cuntrol', 'Frage aus einem Chat')
        self.assertIn('local_11111111-2222-3333-4444-555555555555', record['details'])
        self.assertIn('chat=local_', record['evidence'])

    def test_push_key_matches_the_cockpit_push_loop(self):
        from cuntrol.app_api import AppPush
        card = notify.check(notify.build('p', 'Frage', key='k2'))
        app = mock.Mock()
        app.inbox = None
        app.store.snapshot.return_value = [dict(card, revision='r1', replies=[], unread=True)]
        push = AppPush.__new__(AppPush)
        push.app = app
        self.assertEqual(push.open_questions(), {notify.push_key(card)})
        # Once seen, the card waits under "Für später" and rings nobody.
        app.store.snapshot.return_value = [dict(card, revision='r1', replies=[], unread=False)]
        self.assertEqual(push.open_questions(), set())


if __name__ == '__main__':
    unittest.main()
