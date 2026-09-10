import base64
import copy
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from cuntrol import cluster_metrics as metrics


class ClusterMetricsTests(unittest.TestCase):
    def setUp(self):
        metrics._CLIENTS.clear()
        metrics._SAMPLES.clear()
        metrics._LAST_GOOD.clear()
        metrics._RETRY_AFTER.clear()
        self.record = '00000000-0000-4000-8000-000000000001'
        self.config = dict(nodes=[dict(id='control', name='Control'), dict(id='worker', name='Worker')],
                           cluster=dict(rbw_record_id=self.record, refresh_seconds=30))
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self.inventory = dict(items=[dict(metadata=dict(name=name), status=dict(capacity=dict(cpu='4', memory='8Gi')))
                                     for name in ('control', 'worker')])

    def summary(self, name):
        return dict(node=dict(nodeName=name, cpu=dict(time=self.timestamp, usageNanoCores=1000000000),
                              memory=dict(time=self.timestamp, workingSetBytes=3 * 1024**3),
                              swap=dict(time=self.timestamp, swapUsageBytes=0, swapAvailableBytes=0)))

    def response(self, fd, path):
        self.assertTrue(os.readlink(f'/proc/self/fd/{fd}').startswith('/memfd:'))
        if path == '/api/v1/nodes':
            return self.inventory
        name = path.split('/')[4]
        self.assertIn(name, ('control', 'worker'))
        self.assertEqual(f'/api/v1/nodes/{name}/proxy/stats/summary', path)
        return self.summary(name)

    def test_measured_cpu_ram_and_zero_swap_keep_virtual_missing_values_unknown(self):
        with patch.object(metrics, '_credential', return_value=b'{}'), patch.object(metrics, '_get', side_effect=self.response):
            rows = metrics.collect_cluster(self.config)
        self.assertEqual(['control', 'worker'], [row['id'] for row in rows])
        for row in rows:
            self.assertEqual('cluster', row['role'])
            self.assertEqual('partial', row['state'])
            self.assertEqual(25, row['cpu_percent'])
            self.assertEqual(4, row['cpu_cores'])
            self.assertEqual(dict(used_bytes=3 * 1024**3, total_bytes=8 * 1024**3), row['memory'])
            self.assertEqual(dict(used_bytes=0, total_bytes=0), row['swap'])
            self.assertEqual(self.timestamp, row['observed_at'])
            for key in ('cpu_mhz', 'cpu_mhz_kind', 'temperature_c', 'load'):
                self.assertIsNone(row[key])

    def test_refresh_cache_is_bounded_and_returned_rows_are_independent(self):
        with patch.object(metrics, '_credential', return_value=b'{}') as credential, patch.object(metrics, '_get', side_effect=self.response) as get:
            first = metrics.collect_cluster(self.config)
            first[0]['memory']['used_bytes'] = -1
            second = metrics.collect_cluster(self.config)
            credential.assert_called_once()
            self.assertEqual(3, get.call_count)
            self.assertEqual(3 * 1024**3, second[0]['memory']['used_bytes'])

    def test_global_failure_also_respects_cluster_poll_interval(self):
        with patch.object(metrics, '_credential', side_effect=metrics.ClusterUnavailable('Unavailable')) as credential, \
                patch.object(metrics.time, 'monotonic', return_value=100) as clock:
            for _ in range(2):
                with self.assertRaises(metrics.ClusterUnavailable):
                    metrics.collect_cluster(self.config)
            credential.assert_called_once()
            clock.return_value=131
            with self.assertRaises(metrics.ClusterUnavailable):
                metrics.collect_cluster(self.config)
            self.assertEqual(2,credential.call_count)

    def test_one_failed_node_retains_its_last_measurement_without_masking_fresh_node(self):
        with patch.object(metrics, '_credential', return_value=b'{}'), patch.object(metrics, '_get', side_effect=self.response):
            before = metrics.collect_cluster(self.config)
        metrics._SAMPLES.clear()

        def partial(fd, path):
            if '/worker/' in path:
                raise metrics.ClusterUnavailable('SENSITIVE_RAW_ERROR')
            return self.response(fd, path)

        with patch.object(metrics, '_credential', return_value=b'{}'), patch.object(metrics, '_get', side_effect=partial):
            rows = metrics.collect_cluster(self.config)
        self.assertEqual('partial', rows[0]['state'])
        self.assertEqual('stale', rows[1]['state'])
        self.assertEqual(before[1]['memory'], rows[1]['memory'])
        self.assertEqual(before[1]['observed_at'], rows[1]['observed_at'])
        self.assertNotIn('SENSITIVE_RAW_ERROR', json.dumps(rows))

    def test_missing_swap_and_invalid_samples_are_not_invented(self):
        summary = self.summary('control')
        summary['node'].pop('swap')
        summary['node']['cpu']['usageNanoCores'] = float('nan')
        row = metrics._row(self.inventory['items'][0], summary, self.config['nodes'][0])
        self.assertIsNone(row['swap'])
        self.assertIsNone(row['cpu_percent'])
        self.assertIsNotNone(row['memory'])
        summary['node']['memory']['workingSetBytes'] = 10 * 1024**3
        with self.assertRaises(metrics.ClusterUnavailable):
            metrics._row(self.inventory['items'][0], summary, self.config['nodes'][0])

    def test_node_identity_and_source_timestamps_are_required(self):
        summary = self.summary('wrong-node')
        with self.assertRaises(metrics.ClusterUnavailable):
            metrics._row(self.inventory['items'][0], summary, self.config['nodes'][0])
        summary = self.summary('control')
        for key in ('cpu', 'memory', 'swap'):
            summary['node'][key]['time'] = '2026-01-01T00:00:00'
        with self.assertRaises(metrics.ClusterUnavailable):
            metrics._row(self.inventory['items'][0], summary, self.config['nodes'][0])

    def test_node_paths_are_validated_before_any_credential_read(self):
        with patch.object(metrics, '_credential') as credential:
            for name in ('../secrets', 'worker/proxy/other', 'worker?x=y', 'worker#x', ''):
                with self.subTest(name=name), self.assertRaises(metrics.ClusterUnavailable):
                    metrics.collect_cluster({**self.config, 'nodes': [dict(id=name)]})
            credential.assert_not_called()

    def test_overview_pages_only_running_pods_for_displayed_nodes(self):
        inventory = dict(items=[
            dict(metadata=dict(name='control', labels={}), spec={}, status=dict(conditions=[])),
            dict(metadata=dict(name='worker', labels={}), spec={}, status=dict(conditions=[])),
        ])
        paths = []

        def get(_fd, path):
            paths.append(path)
            if 'nodeName%3Dcontrol' in path:
                return dict(metadata={}, items=[dict(
                    metadata=dict(name='controller', namespace='system'),
                    spec=dict(nodeName='control'), status=dict(phase='Running', hostIP='10.0.0.1', containerStatuses=[
                        dict(name='manager', ready=True, restartCount=2, state=dict(running=dict()))
                    ]))])
            return dict(metadata={}, items=[])

        with patch.object(metrics, '_get', side_effect=get):
            overview = metrics._overview(7, inventory, ['control', 'worker'])

        self.assertEqual('ok', overview['workload_state'])
        self.assertEqual([dict(node='10.0.0.1', node_name='control', namespace='system', pod='controller',
                               container='manager', ready=True, restarts=2)], overview['workloads'])
        self.assertEqual(2, len(paths))
        self.assertTrue(all('limit=200' in path and 'status.phase%3DRunning' in path for path in paths))

    def config_document(self):
        encoded = base64.b64encode(b'synthetic fixture').decode()
        return dict(clusters=[dict(cluster={'server': 'https://cluster.example:6443', 'certificate-authority-data': encoded})],
                    users=[dict(user={'client-certificate-data': encoded, 'client-key-data': encoded})],
                    contexts=[dict(name='current')])

    def credential_responses(self, document):
        return [b'', json.dumps({'data': {'password': base64.b64encode(b'fixture config').decode()}}).encode(),
                json.dumps(document).encode()]

    def test_credential_cache_checks_unlocked_once_and_keeps_no_files(self):
        responses = self.credential_responses(self.config_document())
        with patch.object(metrics, '_run', side_effect=responses) as run, patch.object(metrics, '_certificate_expiry', return_value=time.time() + 3600):
            credential = metrics._credential(self.record)
            self.assertEqual(credential, metrics._credential(self.record))
        self.assertEqual(3, run.call_count)
        self.assertEqual([metrics._RBW, 'unlocked'], run.call_args_list[0].args[0])
        self.assertEqual([metrics._RBW, 'get', '--raw', self.record], run.call_args_list[1].args[0])
        view = run.call_args_list[2]
        self.assertIn('/proc/self/fd/', view.args[0][2])
        self.assertEqual(1, len(view.kwargs['pass_fds']))
        with self.assertRaises(OSError):
            os.fstat(view.kwargs['pass_fds'][0])
        data = json.loads(credential)
        self.assertEqual({'client-certificate-data', 'client-key-data'}, set(data['users'][0]['user']))

    def test_locked_vault_never_attempts_get_or_unlock(self):
        with patch.object(metrics, '_run', side_effect=metrics.ClusterUnavailable('SENSITIVE_RAW_ERROR')) as run:
            with self.assertRaises(metrics.ClusterUnavailable) as result:
                metrics._credential(self.record)
        run.assert_called_once_with([metrics._RBW, 'unlocked'], timeout=2, limit=1024)
        self.assertNotIn('SENSITIVE_RAW_ERROR', str(result.exception))

    def test_background_get_blocks_desktop_bus_display_and_terminal_in_its_own_environment(self):
        responses = self.credential_responses(self.config_document())
        desktop = dict(DISPLAY=':1', WAYLAND_DISPLAY='wayland-0',
                       DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/1000/bus',
                       RBW_TTY='/dev/pts/7', TERM='xterm-256color')
        with patch.dict(os.environ, desktop), \
                patch.object(metrics, '_run', side_effect=responses) as run, \
                patch.object(metrics, '_certificate_expiry', return_value=time.time() + 3600):
            metrics._credential(self.record)
            get = run.call_args_list[1]
            self.assertEqual([metrics._RBW, 'get', '--raw', self.record], get.args[0])
            quiet = get.kwargs['env']
            expected = dict(DISPLAY='invalid:9999', WAYLAND_DISPLAY='/nonexistent/cuntrol-no-display',
                            DBUS_SESSION_BUS_ADDRESS='unix:path=/nonexistent/cuntrol-no-dbus',
                            RBW_TTY='/dev/null', TERM='dumb')
            self.assertEqual(expected, {key: quiet.get(key) for key in expected})
            self.assertEqual(desktop, {key: os.environ[key] for key in desktop})
            self.assertEqual(5, get.kwargs['timeout'])
            self.assertEqual([metrics._RBW, 'unlocked'], run.call_args_list[0].args[0])
            self.assertNotIn('env', run.call_args_list[2].kwargs)

    def test_bounded_runner_applies_only_child_environment_override(self):
        with patch.dict(os.environ, {'CUNTROL_TEST_CHILD_ENV': 'parent'}):
            result = metrics._run([sys.executable, '-c',
                                   'import os; print(os.environ["CUNTROL_TEST_CHILD_ENV"])'],
                                  timeout=3, env={'CUNTROL_TEST_CHILD_ENV': 'child'})
            self.assertEqual(b'child\n', result)
            self.assertEqual('parent', os.environ['CUNTROL_TEST_CHILD_ENV'])

    def test_dynamic_auth_file_references_and_insecure_tls_are_rejected(self):
        for field in ('exec', 'auth-provider', 'client-certificate', 'insecure-skip-tls-verify', 'proxy-url'):
            with self.subTest(field=field):
                document = self.config_document()
                target = document['clusters'][0]['cluster'] if field in ('insecure-skip-tls-verify', 'proxy-url') else document['users'][0]['user']
                target[field] = 'SENSITIVE_UNTRUSTED_VALUE'
                with patch.object(metrics, '_run', side_effect=self.credential_responses(document)), patch.object(metrics, '_certificate_expiry', return_value=time.time() + 3600):
                    with self.assertRaises(metrics.ClusterUnavailable) as result:
                        metrics._credential(self.record)
                self.assertNotIn('SENSITIVE_UNTRUSTED_VALUE', str(result.exception))
                self.assertNotIn(self.record, metrics._CLIENTS)

    def test_cli_output_and_runtime_are_bounded(self):
        with self.assertRaises(metrics.ClusterUnavailable):
            metrics._run([sys.executable, '-c', 'print("x" * 200)'], timeout=3, limit=64)
        with self.assertRaises(metrics.ClusterUnavailable):
            metrics._run([sys.executable, '-c', 'import time; time.sleep(2)'], timeout=.05)

    def test_private_kubeconfig_file_is_cached_by_file_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, 'kubeconfig')
            with open(path, 'wb') as file:
                file.write(b'synthetic kubeconfig')
            os.chmod(path, 0o600)
            with patch.object(metrics, '_selected_kubeconfig', return_value=(b'{}', time.time() + 3600)) as selected:
                self.assertEqual(b'{}', metrics._file_credential(path, 'https://cluster.example:6443'))
                self.assertEqual(b'{}', metrics._file_credential(path, 'https://cluster.example:6443'))
            selected.assert_called_once_with(b'synthetic kubeconfig', 'https://cluster.example:6443')
            os.chmod(path, 0o644)
            with self.assertRaises(metrics.ClusterUnavailable):
                metrics._file_credential(path)

    def test_talos_load_reads_real_load_average_without_persisting_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            executable = os.path.join(temp, 'talosctl')
            config = os.path.join(temp, 'talosconfig')
            for path, mode, content in ((executable, 0o700, b'fixture executable'), (config, 0o600, b'fixture credential')):
                with open(path, 'wb') as file:
                    file.write(content)
                os.chmod(path, mode)
            cluster = {'talos': {'executable': executable, 'config_path': config, 'endpoint': '203.0.113.10'}}
            node = {'status': {'addresses': [{'type': 'InternalIP', 'address': '10.0.0.3'}]}}
            with patch.object(metrics, '_run', return_value=b'1.25 0.50 0.10 2/300 42\n') as run:
                self.assertEqual([1.25, 0.5, 0.1], metrics._talos_load(cluster, node))
            command = run.call_args.args[0]
            self.assertEqual([executable, '--talosconfig'], command[:2])
            self.assertIn('/proc/self/fd/', command[2])
            self.assertEqual(['/proc/loadavg'], command[-1:])
            self.assertNotIn(b'fixture credential', json.dumps(command).encode())
