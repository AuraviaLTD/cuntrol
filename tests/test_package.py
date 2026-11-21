import subprocess
import sys
import tomllib
import unittest
from pathlib import Path


class PackageTests(unittest.TestCase):
    def test_distribution_exposes_the_canonical_package_and_explicit_commands(self):
        root = Path(__file__).resolve().parents[1]
        config = tomllib.loads((root / 'pyproject.toml').read_text())
        self.assertEqual('cuntrol', config['project']['name'])
        self.assertEqual(['cuntrol'], config['tool']['setuptools']['packages'])
        self.assertEqual({'cuntrol': 'cuntrol.server:main',
                          'coding-gpu': 'cuntrol.coding_gpu:main',
                          'cuntrol-inbox': 'cuntrol.inbox:main',
                          'cuntrol-inbox-feeder': 'cuntrol.inbox_feeder:main'}, config['project']['scripts'])
        self.assertEqual({'cuntrol'}, set(config['tool']['setuptools']['package-data']))

    def test_module_entry_points_start(self):
        for module in ('cuntrol.server', 'cuntrol.launch'):
            with self.subTest(module=module):
                result = subprocess.run([sys.executable, '-m', module, '--help'],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn('--state', result.stdout)
