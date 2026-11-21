import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from cuntrol.sources import read_records
from cuntrol.server import App
from cuntrol.store import Store, revision


class SourceTests(unittest.TestCase):
    def test_legacy_deadline_preserves_date_precision_and_canonical_precedence(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'record.json'
            config = {'sources': [dict(path=temp, visibility='private')]}
            base = dict(id='date', title='Date', visibility='private')
            def load(**fields):
                path.write_text(json.dumps({**base, **fields}))
                return read_records(config)[0]
            self.assertEqual('2026-10-09', load(due='2026-10-09')['due_on'])
            self.assertNotIn('due_at', load(due='2026-10-09'))
            self.assertEqual('2026-09-10T10:00:00Z', load(due='2026-09-10T12:00:00+02:00')['due_at'])
            self.assertEqual('2026-11-12T10:00:00Z', load(due='2026-10-09', due_at='2026-11-12T10:00:00Z')['due_at'])
            self.assertNotIn('due_on', load(due='2026-10-09', due_at='2026-11-12T10:00:00Z'))
            self.assertEqual('2026-11-12', load(due='2026-10-09', due_on='2026-11-12')['due_on'])
            for invalid in ('2026-02-30', '2026-1-01', 'tomorrow', '2026-10-09T11:00:00', True, {}):
                self.assertNotIn('due_at', load(due=invalid))
                self.assertNotIn('due_on', load(due=invalid))
                with self.assertRaisesRegex(ValueError, 'due_on'):
                    load(due_on=invalid)

    def test_native_execution_state_is_private_and_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'execution.json'
            record = dict(id='paperclip-issue-task', title='Business work', visibility='private', paperclip_execution='idle')
            config = {'sources': [dict(path=temp, visibility='private')]}
            for state in ('idle', 'queued', 'running', 'unknown'):
                record['paperclip_execution'] = state
                path.write_text(json.dumps(record))
                self.assertEqual(read_records(config)[0]['paperclip_execution'], state)
            for state in ('invalid', True, {'private': 'trace'}):
                record['paperclip_execution'] = state
                path.write_text(json.dumps(record))
                with self.assertRaisesRegex(ValueError, 'Ausführungsstatus'):
                    read_records(config)
            record.update(id='ordinary-card', paperclip_execution='running')
            path.write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError, 'Ausführungsstatus'):
                read_records(config)

    def test_failed_checkpoint_keeps_failed_status_for_backlog(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, 'failed.json').write_text(json.dumps({
                'id': 'failed-build', 'title': 'Failed build', 'project': 'FanClave',
                'status': 'Failed', 'visibility': 'team', 'team_safe': True}))
            card = read_records({'sources': [dict(path=temp, visibility='team')]})[0]
            self.assertEqual('Failed', card['status'])

    def test_paperclip_followup_keeps_owner_without_codex_reply_target(self):
        with tempfile.TemporaryDirectory() as temp:
            record = dict(id='gmail:followup', title='Private follow-up',
                          visibility='private', paperclip_issue_id='AUR-259',
                          paperclip_owner_agent_id='owner-id',
                          thread_id='old-codex-thread')
            (Path(temp) / 'card.json').write_text(json.dumps(record))
            card = read_records({'sources': [dict(path=temp, visibility='private')],
                                 'intake_thread': 'fallback-codex-thread'})[0]
            self.assertEqual('AUR-259', card['paperclip_issue_id'])
            self.assertEqual('owner-id', card['paperclip_owner_agent_id'])
            self.assertNotIn('thread_id', card)

    def test_paperclip_question_controls_are_private_and_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'decision.json'
            record = dict(id='paperclip-attention-issue_thread_interaction-test', title='Decision',
                          visibility='private', paperclip_questions=[dict(prompt='What happened?', required=True,
                          selection_mode='single', options=[dict(label='Done', free_text=False)])])
            path.write_text(json.dumps(record))
            card = read_records({'sources': [dict(path=temp, visibility='private')]})[0]
            self.assertEqual(card['paperclip_questions'][0]['options'][0]['label'], 'Done')
            path.write_text(json.dumps({**record, 'visibility': 'team', 'team_safe': True}))
            with self.assertRaisesRegex(ValueError, 'privaten'):
                read_records({'sources': [dict(path=temp, visibility='team')]})

    def test_long_native_confirmation_prompt_keeps_controls_and_bound(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'decision.json'
            record = dict(id='paperclip-attention-issue_thread_interaction-test',
                          title='Confirmation', visibility='private',
                          paperclip_confirmation=dict(prompt='P' * 4000, accept='Yes', reject='No'))
            config = {'sources': [dict(path=temp, visibility='private')]}
            path.write_text(json.dumps(record))
            self.assertEqual(4000, len(read_records(config)[0]['paperclip_confirmation']['prompt']))
            record['paperclip_confirmation']['prompt'] += 'P'
            path.write_text(json.dumps(record))
            with self.assertRaises(ValueError):
                read_records(config)

    def test_mail_preview_and_https_source_link_are_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'mail.json'
            base = dict(id='mail', title='Short mail', project='Private', kind='Mail',
                        visibility='private', source_url='https://mail.google.com/mail/u/0/#all/example',
                        mail_preview='Hello <script>alert(1)</script>\nSecond line')
            path.write_text(json.dumps(base))
            card = read_records({'sources': [dict(path=temp, visibility='private')]})[0]
            self.assertEqual(base['source_url'], card['source_url'])
            self.assertEqual(base['mail_preview'], card['mail_preview'])
            for field, value in (('source_url', 'javascript:alert(1)'),
                                 ('source_url', 'https://user:secret@example.com/'),
                                 ('mail_preview', 'x' * 12001)):
                path.write_text(json.dumps({**base, field: value}))
                with self.assertRaisesRegex(ValueError, field):
                    read_records({'sources': [dict(path=temp, visibility='private')]})
            path.write_text(json.dumps({**base, 'kind': 'Execution'}))
            with self.assertRaisesRegex(ValueError, 'mail_preview'):
                read_records({'sources': [dict(path=temp, visibility='private')]})

    def test_structured_mail_review_requires_complete_bounded_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'mail.json'
            base = dict(id='mail', title='Review mail', project='Private', kind='Mail',
                        visibility='private', mail_from='Sender <sender@example.test>',
                        mail_to='Recipient <recipient@example.test>', mail_subject='Pilot invitation',
                        mail_status='draft', mail_preview='Complete message body', details='Why this recipient was selected.')
            path.write_text(json.dumps(base)); card = read_records({'sources':[dict(path=temp, visibility='private')]})[0]
            for field in ('mail_from','mail_to','mail_subject','mail_status','mail_preview','details'):
                self.assertEqual(base[field], card[field])
            for broken in ({**base, 'mail_status':'not-sent'},
                           {key:value for key,value in base.items() if key!='mail_to'},
                           {**base, 'kind':'Execution'}):
                path.write_text(json.dumps(broken))
                with self.assertRaisesRegex(ValueError, 'Mail|mail_'):
                    read_records({'sources':[dict(path=temp, visibility='private')]})
            path.write_text(json.dumps({**base, 'details':{'private_path':'not for UI'}}))
            self.assertNotIn('details', read_records({'sources':[dict(path=temp, visibility='private')]})[0])

    def test_plain_language_copy_expires_when_underlying_evidence_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            record = dict(id='a', title='Technical title', status='BLOCKER', project='Example',
                          outcome='Original', visibility='team', team_safe=True)
            path = Path(temp) / 'card.json'
            path.write_text(json.dumps(record))
            digest = hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            config = dict(sources=[dict(path=temp, visibility='team')],
                          presentation={'a': dict(source_hash=digest, title='Friendly title', outcome='Friendly summary')})
            first = read_records(config)[0]
            self.assertEqual('Friendly summary', first['outcome'])
            self.assertEqual('Original', first['original']['outcome'])
            record['outcome'] = 'New evidence'
            path.write_text(json.dumps(record))
            second = read_records(config)[0]
            self.assertEqual('New evidence', second['outcome'])
            self.assertNotIn('original', second)

    def test_missing_directory_is_not_an_empty_successful_source(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(OSError):
                read_records({'sources': [{'path': str(Path(temp) / 'missing')}]})

    def test_private_kind_filter_and_dependency_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)
            p.joinpath('mail.json').write_text(json.dumps(dict(id='mail', title='Private mail', kind='Mail', visibility='private', depends_on=['a','a','mail',12])))
            p.joinpath('decision.json').write_text(json.dumps(dict(id='decision', title='Private decision', kind='Decision', visibility='private')))
            cards=read_records({'sources':[dict(path=temp,visibility='private',kinds=['Mail'])]})
            self.assertEqual(['mail'],[c['id'] for c in cards])
            self.assertEqual(['a'],cards[0]['depends_on'])
            with self.assertRaises(ValueError):
                read_records({'sources':[dict(path=temp,visibility='team')]})

    def test_dependency_hint_expires_when_waiting_reason_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'card.json'
            record=dict(id='a',title='A',visibility='team',team_safe=True,waiting_on='Needs B')
            p.write_text(json.dumps(record))
            config=dict(sources=[dict(path=temp)],dependency_hints={'a':dict(waiting_sha256=hashlib.sha256(b'Needs B').hexdigest(),ids=['b'])})
            self.assertEqual(['b'],read_records(config)[0]['depends_on'])
            record['waiting_on']='Something else';p.write_text(json.dumps(record))
            self.assertNotIn('depends_on',read_records(config)[0])

    def test_parent_hint_adds_structure_without_a_dependency(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'card.json'
            p.write_text(json.dumps(dict(id='task:a', title='Task', project='A', kind='Execution',
                                         visibility='team', team_safe=True)))
            card=read_records(dict(sources=[dict(path=temp,visibility='team')],
                                   parent_hints={'task:a':'project:a'}))[0]
            self.assertEqual('project:a',card['parent_id'])
            self.assertNotIn('depends_on',card)

    def test_choices_are_only_exposed_for_an_open_owner_decision(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'card.json'
            base = dict(id='decision', title='Payment decision', project='Private', kind='Decision',
                        visibility='private', choices=['Pay now', 'Do not pay'])
            config = dict(sources=[dict(path=temp, visibility='private')])
            for fields in ({'status':'Done', 'needs_owner':True},
                           {'status':'Waiting', 'needs_owner':False}):
                path.write_text(json.dumps({**base, **fields}))
                self.assertEqual([], read_records(config)[0]['choices'])
            path.write_text(json.dumps({**base, 'status':'BLOCKER', 'needs_owner':True}))
            self.assertEqual(base['choices'], read_records(config)[0]['choices'])


class TimingSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / 'records'
        self.source.mkdir()
        self.path = self.source / 'card.json'
        self.config = dict(sources=[dict(path=str(self.source), visibility='team')])
        self.record = dict(id='timing', title='A scheduled result', project='Example', status='BLOCKER',
                           needs_owner=True, visibility='team', team_safe=True, priority='critical')

    def tearDown(self):
        self.temp.cleanup()

    def read(self, **fields):
        self.path.write_text(json.dumps({**self.record, **fields}))
        return read_records(self.config)[0]

    def test_missing_urgency_defaults_without_rewriting_revision_or_inferencing_priority(self):
        record = self.read()
        self.assertNotIn('urgency', record)
        self.assertNotIn('priority', record)
        state = self.root / 'state'
        state.mkdir()
        store = Store(state / 'cuntrol.sqlite3')
        store.import_cards([record])
        store.mark_seen(record['id'], revision(record))
        app = App(self.config, state)
        try:
            snapshot = app.snapshot()['cards'][0]
            self.assertEqual('normal', snapshot['urgency'])
            self.assertEqual(revision(record), snapshot['revision'])
            self.assertFalse(snapshot['unread'])
            self.assertNotIn('urgency', app.store.get(record['id'])[0])
        finally:
            app.closed.set()
            app.instance_lock.close()

    def test_explicit_levels_and_deadline_change_revision(self):
        records = [self.read(urgency=level) for level in ('normal', 'urgent', 'critical')]
        self.assertEqual(['normal', 'urgent', 'critical'], [c['urgency'] for c in records])
        self.assertEqual(3, len({revision(c) for c in records}))
        due = self.read(urgency='urgent', due_at='2026-09-09T18:30:00+03:00')
        self.assertEqual('2026-09-09T15:30:00Z', due['due_at'])
        self.assertNotEqual(revision(records[1]), revision(due))
        self.assertEqual(revision(due), revision(self.read(urgency='urgent', due_at='2026-09-09T15:30Z')))
        self.assertNotIn('due_at', self.read(due_at=None))

    def test_due_at_preserves_instant_across_day_boundary_and_fractional_seconds(self):
        self.assertEqual('2026-09-08T22:30:00Z', self.read(due_at='2026-09-09T00:30:00+02:00')['due_at'])
        self.assertEqual('2026-09-09T00:30:00.123456Z', self.read(due_at='2026-09-08T20:30:00.123456-04:00')['due_at'])
        self.assertEqual('1970-01-01T00:00:00Z', self.read(due_at='1970-01-01T00:00Z')['due_at'])
        self.assertEqual('2100-12-31T23:59:59Z', self.read(due_at='2100-12-31T23:59:59Z')['due_at'])

    def test_invalid_urgency_and_deadlines_fail_with_field_specific_errors(self):
        for value in ('Critical', 'high', '', None, 3, []):
            with self.subTest(urgency=value):
                with self.assertRaisesRegex(ValueError, 'urgency'):
                    self.read(urgency=value)
        for value in ('2026-09-09', '2026-09-09T18:00', '2026-02-30T18:00Z', '2101-01-01T00:00Z',
                      '1969-12-31T23:59:59Z', '2026-09-09T18:00+25:00', '0001-01-01T00:00+03:00',
                      '2026-09-09T18:00:00.1234567Z', '', 17, []):
            with self.subTest(due_at=value):
                with self.assertRaisesRegex(ValueError, 'due_at'):
                    self.read(due_at=value)

    def test_public_validation_error_contains_field_but_no_private_record_data(self):
        self.path.write_text(json.dumps({**self.record, 'title': 'PRIVATE EXAMPLE TITLE', 'due_at': 'tomorrow'}))
        app = App(self.config, self.root / 'state')
        try:
            self.assertIn('due_at', app.error)
            self.assertNotIn('PRIVATE EXAMPLE TITLE', app.error)
            self.assertNotIn(self.temp.name, app.error)
            self.assertEqual([], app.snapshot()['cards'])
        finally:
            app.closed.set()
            app.instance_lock.close()
