import importlib
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from cuntrol.server import App
from cuntrol.store import Store


class PackageCompatibilityTests(unittest.TestCase):
    def test_package_name_and_primary_command_are_cuntrol(self):
        config = tomllib.loads((Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text())
        self.assertEqual('cuntrol', config['project']['name'])
        self.assertEqual('cuntrol.server:main', config['project']['scripts']['cuntrol'])

    def test_legacy_imports_share_canonical_classes_and_state(self):
        for name in ('store', 'desktop', 'actions', 'cluster_metrics'):
            with self.subTest(module=name):
                self.assertIs(importlib.import_module('cuntrol.' + name),
                              importlib.import_module('worksignal.' + name))

    def test_both_module_entry_points_run(self):
        for package in ('cuntrol', 'worksignal'):
            for command in ('server', 'launch'):
                with self.subTest(package=package, command=command):
                    result = subprocess.run([sys.executable, '-m', package + '.' + command, '--help'],
                                            capture_output=True, text=True, timeout=10)
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertIn('--state', result.stdout)

    def test_existing_database_keeps_saved_answers_and_read_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            records = root / 'records'; records.mkdir()
            record = dict(id='task:demo', title='Demo', project='Demo', status='BLOCKER',
                          outcome='Needs a choice', visibility='team', team_safe=True)
            (records / 'demo.json').write_text(json.dumps(record))
            config = {'demo': True, 'sources': [{'path': str(records), 'visibility': 'team'}]}
            state = root / 'state'
            app = App(config, state)
            self.assertEqual('cuntrol.sqlite3', Path(app.store.path).name)
            card = app.store.snapshot()[0]
            app.store.mark_seen(card['id'], card['revision'])
            app.store.begin_reply('saved-answer', card['id'], card['revision'], 'Blue')
            app.store.finish_reply('saved-answer', 'delivered', 'receipt')
            app.closed.set(); app.instance_lock.close()
            (state / 'cuntrol.sqlite3').rename(state / 'worksignal.sqlite3')
            restarted = App(config, state)
            try:
                self.assertEqual('worksignal.sqlite3', Path(restarted.store.path).name)
                self.assertFalse((state / 'cuntrol.sqlite3').exists())
                restored = restarted.store.snapshot()[0]
                self.assertFalse(restored['unread'])
                self.assertEqual('Blue', restored['replies'][0]['body'])
                self.assertEqual('delivered', restored['replies'][0]['state'])
            finally:
                restarted.closed.set(); restarted.instance_lock.close()
