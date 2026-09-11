import copy
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from cuntrol.telemetry import MachineTelemetry, cpu_times, cpu_utilization, empty_machine, finite, local_sample, memory_sample


class LocalTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.proc = self.root / 'proc'
        self.sys = self.root / 'sys'
        self.proc.mkdir()
        self.sys.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def sample(self, load_reader=lambda: (0.25, 1.5, 2.0)):
        return local_sample('Test NUC', proc=self.proc, sys=self.sys, load_reader=load_reader)

    def test_cpu_frequency_is_mean_current_speed_with_logical_core_count(self):
        self.write(self.proc / 'cpuinfo', 'processor\t: 0\ncpu MHz\t: 900\nprocessor\t: 1\ncpu MHz\t: 1100\n')
        for cpu, value in enumerate(('1600000', '2400000', 'NaN', '0')):
            self.write(self.sys / f'devices/system/cpu/cpu{cpu}/cpufreq/scaling_cur_freq', value)
        row = self.sample()
        self.assertEqual(2000, row['cpu_mhz'])
        self.assertEqual('current', row['cpu_mhz_kind'])
        self.assertEqual(2, row['cpu_cores'])
        self.assertEqual([0.25, 1.5, 2.0], row['load'])

    def test_cpu_utilization_uses_aggregate_busy_delta(self):
        before = cpu_times('cpu  100 20 30 850 0 0 0 0 5 2\ncpu0 1 2 3 4')
        after = cpu_times('cpu  125 20 35 920 10 0 0 0 8 3')
        self.assertEqual((1000, 850), before)
        self.assertEqual((1110, 930), after)
        self.assertAlmostEqual(27.2727, cpu_utilization(before, after), places=3)
        self.assertIsNone(cpu_times('cpu broken'))
        self.assertIsNone(cpu_utilization(after, before))

    def test_cpuinfo_fallback_ignores_invalid_frequency_and_clockless_cpu(self):
        self.write(self.proc / 'cpuinfo', 'processor\t: 0\ncpu MHz\t: 1200\nprocessor\t: 1\ncpu MHz\t: 2000\n'
                   'processor\t: 2\ncpu MHz\t: inf\nprocessor\t: 3\ncpu MHz\t: -10\n')
        row = self.sample()
        self.assertEqual(1600, row['cpu_mhz'])
        self.assertEqual(4, row['cpu_cores'])

    def test_missing_frequency_remains_unavailable_instead_of_zero(self):
        self.write(self.proc / 'cpuinfo', 'processor\t: 0\nmodel name\t: A CPU\n')
        row = self.sample()
        self.assertIsNone(row['cpu_mhz'])
        self.assertIsNone(row['cpu_mhz_kind'])
        self.assertEqual('partial', row['state'])

    def test_temperature_uses_hottest_cpu_sensor_not_nvme_or_wireless(self):
        for index, (name, values) in enumerate((('coretemp', ('51000', '63000', 'NaN', '151000')),
                                               ('nvme', ('92000',)), ('iwlwifi_1', ('99000',)))):
            device = self.sys / f'class/hwmon/hwmon{index}'
            self.write(device / 'name', name)
            for sensor, value in enumerate(values, 1):
                self.write(device / f'temp{sensor}_input', value)
        self.assertEqual(63, self.sample()['temperature_c'])

    def test_temperature_falls_back_to_cpu_thermal_zone_only(self):
        for index, (name, value) in enumerate((('acpitz', '95000'), ('x86_pkg_temp', '48000'), ('wifi', '99000'))):
            zone = self.sys / f'class/thermal/thermal_zone{index}'
            self.write(zone / 'type', name)
            self.write(zone / 'temp', value)
        self.assertEqual(48, self.sample()['temperature_c'])

    def test_no_cpu_sensor_does_not_mislabel_other_component_temperature(self):
        self.write(self.sys / 'class/hwmon/hwmon0/name', 'nvme')
        self.write(self.sys / 'class/hwmon/hwmon0/temp1_input', '72000')
        self.assertIsNone(self.sample()['temperature_c'])

    def test_complete_sample_has_measurement_time_and_correct_machine_identity(self):
        self.write(self.proc / 'cpuinfo', 'processor\t: 0\ncpu MHz\t: 2100\n')
        self.write(self.proc / 'meminfo', 'MemTotal: 8000 kB\nMemAvailable: 3000 kB\nSwapTotal: 2000 kB\nSwapFree: 500 kB\n')
        self.write(self.sys / 'class/hwmon/hwmon0/name', 'coretemp')
        self.write(self.sys / 'class/hwmon/hwmon0/temp1_input', '43000')
        before = datetime.now(timezone.utc)
        row = self.sample()
        self.assertEqual(('local', 'Test NUC', 'local', 'ok'), (row['id'], row['name'], row['role'], row['state']))
        self.assertGreaterEqual(datetime.fromisoformat(row['observed_at']), before)
        self.assertIsNone(row['unavailable_reason'])
        self.assertEqual({'used_bytes': 5000 * 1024, 'total_bytes': 8000 * 1024}, row['memory'])
        self.assertEqual({'used_bytes': 1500 * 1024, 'total_bytes': 2000 * 1024}, row['swap'])

    def test_load_failures_and_nonfinite_values_do_not_become_valid_measurements(self):
        for values in ((1, float('nan'), 2), (1, float('inf'), 2), (-1, 0, 0), (1, 2), ('broken', 0, 0)):
            with self.subTest(values=values):
                self.assertIsNone(self.sample(lambda: values)['load'])
        row = self.sample(Mock(side_effect=OSError('missing')))
        self.assertEqual('unavailable', row['state'])
        self.assertIsNone(row['load'])
        self.assertIsNone(row['observed_at'])

    def test_memory_uses_available_not_free_and_reports_bytes(self):
        memory, swap = memory_sample('MemTotal: 8192 kB\nMemAvailable: 3072 kB\nMemFree: 256 kB\n'
                                     'SwapTotal: 4096 kB\nSwapFree: 1024 kB\n')
        self.assertEqual({'used_bytes': 5120 * 1024, 'total_bytes': 8192 * 1024}, memory)
        self.assertEqual({'used_bytes': 3072 * 1024, 'total_bytes': 4096 * 1024}, swap)

    def test_older_kernel_memory_fallback_counts_reclaimable_cache_without_shared_memory(self):
        memory, _ = memory_sample('MemTotal: 10000 kB\nMemFree: 1000 kB\nBuffers: 500 kB\nCached: 2000 kB\n'
                                 'SReclaimable: 800 kB\nShmem: 300 kB\n')
        self.assertEqual({'used_bytes': 6000 * 1024, 'total_bytes': 10000 * 1024}, memory)

    def test_zero_swap_is_distinct_from_unavailable_swap(self):
        self.assertEqual({'used_bytes': 0, 'total_bytes': 0}, memory_sample('SwapTotal: 0 kB\nSwapFree: 0 kB\n')[1])
        self.assertIsNone(memory_sample('MemTotal: 1000 kB\nMemAvailable: 800 kB\n')[1])
        self.assertIsNone(memory_sample('SwapTotal: 2000 kB\n')[1])

    def test_invalid_memory_values_do_not_report_negative_or_nonfinite_usage(self):
        for text in ('MemTotal: NaN kB\nMemAvailable: 1 kB',
                     'MemTotal: 10 kB\nMemAvailable: inf kB',
                     'MemTotal: 10 kB\nMemAvailable: -1 kB',
                     'MemTotal: 10 kB\nMemAvailable: 11 kB',
                     'MemTotal: 10 MB\nMemAvailable: 1 kB',
                     'MemTotal: 10 kB\nMemAvailable: broken kB',
                     'MemTotal: 10 kB\nMemAvailable: 1 kB extra'):
            with self.subTest(text=text):
                self.assertIsNone(memory_sample(text)[0])
        self.assertIsNone(memory_sample('SwapTotal: 10 kB\nSwapFree: 11 kB')[1])
        self.assertEqual((None, None), memory_sample(''))

    def test_finite_rejects_malformed_nonfinite_and_out_of_range_inputs(self):
        for value in (None, '', 'invalid', 'nan', 'inf', '-inf', '-1', '1e999', [], {}):
            with self.subTest(value=value):
                self.assertIsNone(finite(value))
        self.assertEqual(0, finite('0'))
        self.assertEqual(-10, finite('-10', low=-20, high=150))
        self.assertIsNone(finite('151', low=-20, high=150))


class MachineTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.config = {'enabled': True, 'local_name': 'My NUC', 'interval_seconds': 15,
                       'nodes': [{'id': 'b-node', 'name': 'B'}, {'id': 'a-node', 'name': 'A'}]}

    def good(self, machine_id='local', role='local', age=0):
        row = empty_machine(machine_id, machine_id, role)
        row.update(state='ok', observed_at=(datetime.now(timezone.utc)-timedelta(seconds=age)).isoformat(),
                   cpu_mhz=2400, temperature_c=52, cpu_cores=4, load=[1, 2, 3],
                   memory={'used_bytes': 1000, 'total_bytes': 4000},
                   swap={'used_bytes': 0, 'total_bytes': 0}, unavailable_reason=None)
        return row

    def test_disabled_monitor_does_not_start_a_thread_or_expose_rows(self):
        monitor = MachineTelemetry({**self.config, 'enabled': False})
        with patch('cuntrol.telemetry.threading.Thread') as thread:
            monitor.tick()
            thread.assert_not_called()
        self.assertEqual([], monitor.snapshot()['machines'])

    def test_local_is_first_cluster_is_stable_and_snapshot_is_independent(self):
        local = self.good()
        clusters = [self.good('b-node', 'cluster'), self.good('a-node', 'cluster')]
        monitor = MachineTelemetry(self.config, lambda _: clusters)
        with patch('cuntrol.telemetry.local_sample', return_value=local):
            monitor.collect()
        rows = monitor.snapshot()['machines']
        self.assertEqual(['local', 'a-node', 'b-node'], [row['id'] for row in rows])
        rows[1]['memory']['used_bytes'] = 99
        self.assertEqual(1000, monitor.snapshot()['machines'][1]['memory']['used_bytes'])

    def test_cluster_failure_keeps_last_good_values_and_original_measurement_time(self):
        cluster = self.good('a-node', 'cluster')
        reader = Mock(side_effect=[[cluster], OSError('unreachable')])
        monitor = MachineTelemetry(self.config, reader)
        with patch('cuntrol.telemetry.local_sample', side_effect=[self.good(), self.good()]):
            monitor.collect()
            monitor.collect()
        row = monitor.snapshot()['machines'][1]
        self.assertEqual('stale', row['state'])
        self.assertEqual(cluster['observed_at'], row['observed_at'])
        self.assertEqual(cluster['memory'], row['memory'])
        self.assertEqual(2400, row['cpu_mhz'])
        self.assertEqual('ok', monitor.snapshot()['machines'][0]['state'])

    def test_first_cluster_failure_preserves_configured_rows_as_unavailable(self):
        monitor = MachineTelemetry(self.config, Mock(side_effect=OSError('unreachable')))
        with patch('cuntrol.telemetry.local_sample', return_value=self.good()):
            monitor.collect()
        rows = monitor.snapshot()['machines']
        self.assertEqual(['local', 'a-node', 'b-node'], [row['id'] for row in rows])
        for row in rows[1:]:
            self.assertEqual('unavailable', row['state'])
            self.assertIsNone(row['observed_at'])
            self.assertIsNone(row['memory'])

    def test_one_failed_cluster_node_keeps_prior_sample_while_healthy_node_updates(self):
        previous = self.good('a-node', 'cluster', age=10)
        healthy = self.good('b-node', 'cluster')
        healthy['cpu_mhz'] = 1900
        unavailable = empty_machine('a-node', 'a-node', 'cluster', 'Node is unreachable.')
        reader = Mock(side_effect=[[previous, self.good('b-node', 'cluster')], [unavailable, healthy]])
        monitor = MachineTelemetry(self.config, reader)
        with patch('cuntrol.telemetry.local_sample', return_value=self.good()):
            monitor.collect()
            monitor.collect()
        rows = monitor.snapshot()['machines']
        failed = rows[1]
        self.assertEqual('stale', failed['state'])
        self.assertEqual(previous['observed_at'], failed['observed_at'])
        self.assertEqual(previous['memory'], failed['memory'])
        self.assertEqual(2400, failed['cpu_mhz'])
        self.assertEqual('Node is unreachable.', failed['unavailable_reason'])
        self.assertEqual('ok', rows[2]['state'])
        self.assertEqual(1900, rows[2]['cpu_mhz'])
        self.assertEqual(healthy['observed_at'], rows[2]['observed_at'])

    def test_unexpected_local_read_failure_preserves_last_good_and_still_polls_cluster(self):
        previous = self.good(age=10)
        reader = Mock(side_effect=[[self.good('a-node', 'cluster')], [self.good('b-node', 'cluster')]])
        monitor = MachineTelemetry(self.config, reader)
        with patch('cuntrol.telemetry.local_sample', side_effect=[previous, ValueError('malformed host data')]):
            monitor.collect()
            monitor.running = True
            monitor.collect()
        local, cluster = monitor.snapshot()['machines']
        self.assertEqual('stale', local['state'])
        self.assertEqual(previous['observed_at'], local['observed_at'])
        self.assertEqual(previous['memory'], local['memory'])
        self.assertEqual(2400, local['cpu_mhz'])
        self.assertIsNotNone(local['unavailable_reason'])
        self.assertEqual('b-node', cluster['id'])
        self.assertEqual('ok', cluster['state'])
        self.assertEqual(2, reader.call_count)
        self.assertFalse(monitor.running)

    def test_snapshot_marks_old_samples_stale_without_advancing_timestamp(self):
        monitor = MachineTelemetry(self.config)
        row = self.good(age=61)
        monitor.rows = [copy.deepcopy(row)]
        stale = monitor.snapshot()['machines'][0]
        self.assertEqual('stale', stale['state'])
        self.assertEqual(row['observed_at'], stale['observed_at'])
        self.assertEqual(row['memory'], stale['memory'])
        self.assertEqual('ok', monitor.rows[0]['state'])

    def test_tick_throttles_sampling_and_cannot_start_concurrent_collectors(self):
        monitor = MachineTelemetry(self.config)
        with patch('cuntrol.telemetry.time.monotonic', return_value=100), \
                patch('cuntrol.telemetry.threading.Thread') as thread:
            monitor.tick()
            monitor.tick()
            thread.assert_called_once()
            thread.return_value.start.assert_called_once()
            self.assertTrue(monitor.running)
        monitor.running = False
        with patch('cuntrol.telemetry.time.monotonic', return_value=114), \
                patch('cuntrol.telemetry.threading.Thread') as thread:
            monitor.tick()
            thread.assert_not_called()
        with patch('cuntrol.telemetry.time.monotonic', return_value=115), \
                patch('cuntrol.telemetry.threading.Thread') as thread:
            monitor.tick()
            thread.assert_called_once()

    def test_local_measurement_is_visible_before_slow_cluster_finishes(self):
        entered, release = threading.Event(), threading.Event()
        def cluster_reader(_):
            entered.set()
            if not release.wait(2):
                raise TimeoutError('test reader was not released')
            return [self.good('a-node', 'cluster')]
        monitor = MachineTelemetry(self.config, cluster_reader)
        with patch('cuntrol.telemetry.local_sample', return_value=self.good()):
            worker = threading.Thread(target=monitor.collect)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual('ok', monitor.snapshot()['machines'][0]['state'])
                self.assertEqual('unavailable', monitor.snapshot()['machines'][1]['state'])
            finally:
                release.set()
                worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(monitor.running)


if __name__ == '__main__':
    unittest.main()
