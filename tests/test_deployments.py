import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cuntrol.deployments import DeploymentSnapshot, woodpecker_agent_state


class Response:
    def __init__(self, value): self.value = value
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return json.dumps(self.value).encode()


class Woodpecker:
    def __init__(self): self.requests = []
    def __call__(self, request, timeout):
        self.requests.append((request.method, request.full_url))
        path = request.full_url.removeprefix('http://ci')
        if path == '/api/user/repos':
            return Response([dict(id=1, full_name='AuraviaLTD/FanClave', name='FanClave', active=True,
                                  default_branch='main', forge_url='https://github.com/AuraviaLTD/FanClave')])
        if path.startswith('/api/repos/1/pipelines?'):
            return Response([dict(number=7, status='running', branch='main', commit='a'*40, created=100)])
        if path == '/api/agents': return Response([dict(id=1, name='agent-a', status='online', capacity=1)])
        if path == '/api/repos/1/pipelines/7': return Response(dict(number=7, status='running'))
        if path == '/api/repos/1/pipelines/7/cancel': return Response({})
        raise AssertionError(path)


class DeploymentTests(unittest.TestCase):
    @patch('cuntrol.deployments.time.time', return_value=1000)
    def test_agent_heartbeat_reports_remote_state(self, _now):
        self.assertEqual('online', woodpecker_agent_state({'name': 'ci', 'last_contact': 950})['state'])
        self.assertEqual('offline', woodpecker_agent_state({'name': 'ci', 'last_contact': 800})['state'])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.token = Path(self.tmp.name) / 'token'; self.token.write_text('token')
        self.receipt = Path(self.tmp.name) / 'receipt.json'; self.receipt.write_text(json.dumps(dict(source='b'*40, health=True)))
        self.woodpecker = Woodpecker()
        self.config = dict(enabled=True, api_url='http://ci', ui_url='https://ci.example.ts.net', token_file=str(self.token),
                           environments=[dict(repository='AuraviaLTD/FanClave', items=[dict(name='Produktion', branch='main',
                           receipt_path=str(self.receipt), agent='fanclave-prod.service')])])
    def tearDown(self): self.tmp.cleanup()

    @patch('cuntrol.deployments.systemd_state', return_value=dict(unit='fanclave-prod.service', state='active'))
    @patch('cuntrol.deployments.host_sample', return_value=dict(name='build-vps'))
    def test_collect_keeps_receipt_and_pipeline_distinct(self, _host, _agent):
        subject = DeploymentSnapshot(self.config, opener=self.woodpecker)
        subject.collect(); data = subject.snapshot()
        self.assertEqual('ok', data['state'])
        environment = data['projects'][0]['environments'][0]
        self.assertEqual('b'*40, environment['deployed']['commit'])
        self.assertTrue(environment['deployed']['healthy'])
        self.assertEqual(7, environment['pipeline']['number'])
        self.assertEqual('running', environment['pipeline']['status'])
        self.assertEqual('https://ci.example.ts.net/repos/1/pipeline/7', environment['pipeline']['link'])
        self.assertEqual(1, len(data['queue']))
        self.assertFalse(environment['rollback']['available'])

    def test_cancel_requires_explicit_confirmation_and_running_state(self):
        subject = DeploymentSnapshot(self.config, opener=self.woodpecker)
        subject.tick = lambda: None
        with self.assertRaisesRegex(ValueError, 'STOP'):
            subject.cancel(1, 7, '')
        result = subject.cancel(1, 7, 'STOP')
        self.assertTrue(result['ok'])
        self.assertIn(('POST', 'http://ci/api/repos/1/pipelines/7/cancel'), self.woodpecker.requests)
