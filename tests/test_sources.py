import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from worksignal.sources import read_records


class SourceTests(unittest.TestCase):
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
