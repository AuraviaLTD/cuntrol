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
