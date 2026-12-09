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

    def test_files_named_in_the_question_are_attached(self):
        import struct, zlib
        work = Path(self.tmp.name) / 'work'
        (work / 'output').mkdir(parents=True)
        def chunk(kind, data):
            return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
        png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
               + chunk(b'IDAT', zlib.compress(b'\x00\xff\x00\x00')) + chunk(b'IEND', b''))
        (work / 'output' / 'sheet.png').write_bytes(png)
        (work / 'angebot.pdf').write_bytes(b'%PDF-1.4')
        (work / '.env').write_text('TOKEN=x')
        files = notify.named_files(['Passt das Blatt output/sheet.png? Angebot: angebot.pdf, Link https://x.example/a.pdf',
                                    'Nicht: ~/fehlt.pdf .env'], cwd=work)
        self.assertEqual([work / 'output' / 'sheet.png', work / 'angebot.pdf'], files)
        record = notify.attach(notify.build('p', 'Passt das?', key='abnahme'), files, self.dir)
        notify.save(record, self.dir)
        [card] = read_records(self.source(), {})
        self.assertEqual(['image', 'file'], [a['type'] for a in card['attachments']])
        self.assertEqual('angebot.pdf', card['attachments'][1]['name'])
        self.assertEqual('application/pdf', card['attachments'][1]['mime'])
        # Sent again unchanged: the copies stay, so the card (and its links) do not change.
        again = notify.attach(notify.build('p', 'Passt das?', key='abnahme'), files, self.dir)
        again['verified_at'], again['evidence'] = record['verified_at'], record['evidence']
        self.assertFalse(notify.save(again, self.dir)[1])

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

    def test_key_with_prefix_finds_its_card(self):
        # -k notify-x makes the card notify-notify-x; --done/--answer with the same key must find it.
        notify.save(notify.build('p', 'Frage', key='notify-x-1'), self.dir)
        self.assertEqual(notify.resolve('notify-x-1', self.dir), 'notify-notify-x-1')
        notify.done('notify-x-1', self.dir)
        [card] = read_records(self.source())
        self.assertEqual(card['status'], 'Done')
        # The card id itself still works, and so does a plain key.
        self.assertEqual(notify.resolve('notify-notify-x-1', self.dir), 'notify-notify-x-1')
        self.assertEqual(notify.resolve('k1', self.dir), 'notify-k1')
        self.assertEqual(notify.resolve('notify-helio-web-20261124-1-ab12', self.dir), 'notify-helio-web-20261124-1-ab12')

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

    def test_priority_option_writes_the_level_the_cockpit_reads(self):
        for level, urgency in (('urgent', 'urgent'), ('low', 'low'), ('normal', None)):
            with self.subTest(level=level):
                record = notify.build('p', 'Frage', key='prio-' + level, urgency=level)
                self.assertEqual(urgency, record.get('urgency'))
                notify.save(record, self.dir)
        cards = {c['id']: c for c in read_records(self.source())}
        self.assertEqual('low', cards['notify-prio-low']['urgency'])
        self.assertNotIn('urgency', cards['notify-prio-normal'])

    def run_main(self, *args, confirm=(True, True)):
        out = []
        with mock.patch.object(notify, 'RECORDS', self.dir), mock.patch.object(notify, 'confirm', return_value=confirm) as wait, \
                mock.patch.object(notify, 'push_errors', return_value=[]), mock.patch.object(notify, 'log'), \
                mock.patch('builtins.print', side_effect=lambda *a, **k: out.append(' '.join(map(str, a)))):
            code = notify.main(['-t', 'p', '-p', 'Frage', '--json', *args])
        return code, wait, json.loads(out[-1]) if out else None

    def test_low_priority_waits_for_the_import_only(self):
        code, wait, result = self.run_main('--priority', 'low', '-k', 'quiet', confirm=(True, False))
        self.assertEqual(0, code)
        self.assertEqual({'push': False}, wait.call_args.kwargs)
        self.assertEqual(('low', True, False), (result['priority'], result['imported'], result['pushed']))
        self.assertEqual('low', json.loads((self.dir / 'notify-quiet.json').read_text())['urgency'])
        code, wait, result = self.run_main('--prio', 'urgent', '-k', 'loud')
        self.assertEqual({'push': True}, wait.call_args.kwargs)
        self.assertEqual('urgent', result['priority'])
        code, wait, result = self.run_main('--urgency', 'critical', '-k', 'old')  # older callers keep working
        self.assertEqual('urgent', result['priority'])
        self.assertEqual('critical', json.loads((self.dir / 'notify-old.json').read_text())['urgency'])

    def test_low_without_wait_flag_prints_a_quiet_confirmation(self):
        out = []
        with mock.patch.object(notify, 'RECORDS', self.dir), mock.patch.object(notify, 'confirm', return_value=(True, False)), \
                mock.patch.object(notify, 'log'), mock.patch('builtins.print', side_effect=lambda *a, **k: out.append(' '.join(map(str, a)))):
            self.assertEqual(0, notify.main(['-t', 'p', '-p', 'Frage', '--priority', 'low', '-k', 'q2']))
        self.assertIn('Priorität Egal (kein Push)', out[-1])

    def test_conflicting_priority_and_urgency_are_refused(self):
        with mock.patch.object(notify, 'RECORDS', self.dir), mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            notify.main(['-t', 'p', '-p', 'Frage', '--priority', 'low', '--urgency', 'urgent'])
        self.assertFalse(self.dir.exists() and list(self.dir.glob('*.json')))

    def test_confirm_without_push_returns_after_the_import(self):
        state = Path(self.tmp.name) / 'state'
        state.mkdir()
        import sqlite3
        db = sqlite3.connect(state / 'cuntrol.sqlite3')
        db.execute('CREATE TABLE cards(id TEXT PRIMARY KEY)')
        db.execute("INSERT INTO cards VALUES('notify-x')")
        db.commit()
        db.close()
        self.assertEqual((True, False), notify.confirm({'id': 'notify-x', 'title': 't'}, timeout=5, state=state, push=False))


if __name__ == '__main__':
    unittest.main()
