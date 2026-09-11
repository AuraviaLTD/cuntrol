"""Small read-only host samples, cached independently of project/card updates."""
import copy
import math
import os
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def finite(value, low=0, high=float('inf')):
    try:
        number = float(value)
        return number if math.isfinite(number) and low <= number <= high else None
    except (TypeError, ValueError):
        return None


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ''


def empty_machine(machine_id, name, role, reason='Noch keine Messung verfügbar.'):
    return dict(id=machine_id, name=name, role=role, state='unavailable', observed_at=None,
                cpu_mhz=None, cpu_mhz_kind=None, cpu_cores=None, cpu_percent=None, temperature_c=None,
                load=None, memory=None, swap=None, unavailable_reason=reason)


def memory_sample(text):
    values = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(':')
        parts = rest.split()
        if sep and len(parts) == 2 and parts[1] == 'kB':
            value = finite(parts[0])
            if value is not None:
                values[key] = int(value * 1024)
    def usage(total_key, free):
        total = values.get(total_key)
        if total is None or free is None or free > total:
            return None
        return dict(used_bytes=total-free, total_bytes=total)
    available = values.get('MemAvailable')
    if available is None and all(k in values for k in ('MemFree', 'Buffers', 'Cached')):
        available = max(0, values['MemFree'] + values['Buffers'] + values['Cached']
                        + values.get('SReclaimable', 0) - values.get('Shmem', 0))
    return usage('MemTotal', available), usage('SwapTotal', values.get('SwapFree'))


def cpu_times(text):
    """Return cumulative total and idle CPU ticks from the aggregate proc row."""
    line = next((line for line in text.splitlines() if line.startswith('cpu ')), '')
    try:
        values = [int(value) for value in line.split()[1:]]
    except ValueError:
        return None
    if len(values) < 4 or any(value < 0 for value in values):
        return None
    # guest and guest_nice are already included in user and nice.
    total = sum(values[:8])
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return total, idle


def cpu_utilization(previous, current):
    if not previous or not current:
        return None
    total, idle = current[0] - previous[0], current[1] - previous[1]
    if total <= 0 or idle < 0 or idle > total:
        return None
    return finite((total - idle) / total * 100, high=100)


def local_sample(name=None, proc=Path('/proc'), sys=Path('/sys'), load_reader=os.getloadavg):
    machine = empty_machine('local', name or socket.gethostname(), 'local')
    cpuinfo = read(proc / 'cpuinfo')
    cores = sum(line.partition(':')[0].strip() == 'processor' for line in cpuinfo.splitlines())
    machine['cpu_cores'] = cores or os.cpu_count()
    frequencies = [finite(read(p)) for p in (sys / 'devices/system/cpu').glob('cpu[0-9]*/cpufreq/scaling_cur_freq')]
    frequencies = [v / 1000 for v in frequencies if v is not None and v > 0]
    if not frequencies:
        frequencies = [finite(line.split(':', 1)[1]) for line in cpuinfo.splitlines() if line.startswith('cpu MHz') and ':' in line]
        frequencies = [v for v in frequencies if v is not None and v > 0]
    if frequencies:
        machine.update(cpu_mhz=sum(frequencies)/len(frequencies), cpu_mhz_kind='current')
    # CPU sensors only: a warmer NVMe or wireless chip must not become the CPU temperature.
    temperatures = []
    for device in (sys / 'class/hwmon').glob('hwmon*'):
        if read(device / 'name') not in {'coretemp', 'k10temp', 'zenpower', 'cpu_thermal'}:
            continue
        for sensor in device.glob('temp*_input'):
            value = finite(read(sensor), low=-20000, high=150000)
            if value is not None:
                temperatures.append(value/1000)
    if not temperatures:
        for zone in (sys / 'class/thermal').glob('thermal_zone*'):
            if read(zone / 'type') in {'x86_pkg_temp', 'cpu-thermal', 'cpu_thermal'}:
                value = finite(read(zone / 'temp'), low=-20000, high=150000)
                if value is not None:
                    temperatures.append(value/1000)
    if temperatures:
        machine['temperature_c'] = max(temperatures)
    try:
        load = [finite(value) for value in load_reader()]
        if len(load) == 3 and all(value is not None for value in load):
            machine['load'] = load
    except OSError:
        pass
    machine['memory'], machine['swap'] = memory_sample(read(proc / 'meminfo'))
    keys = ('cpu_mhz', 'temperature_c', 'load', 'memory', 'swap')
    available = sum(machine[key] is not None for key in keys)
    machine.update(state='ok' if available == len(keys) else 'partial' if available else 'unavailable',
                   observed_at=utc_now() if available else None,
                   unavailable_reason=None if available == len(keys) else 'Einzelne Betriebssystem-Messwerte sind nicht verfügbar.')
    return machine


class MachineTelemetry:
    def __init__(self, config, cluster_reader=None):
        self.config = config
        self.enabled = config.get('enabled', False) is True
        self.interval = max(15, min(300, int(config.get('interval_seconds', 15))))
        self.cluster_reader = cluster_reader
        self.lock = threading.Lock()
        self.next_sample = 0
        self.running = False
        self.local_cpu_times = cpu_times(read(Path('/proc/stat')))
        self.rows = [empty_machine('local', config.get('local_name') or socket.gethostname(), 'local')]
        self.rows.extend(empty_machine(node['id'], node.get('name', node['id']), 'cluster') for node in config.get('nodes', []))
        self.cluster = None

    def tick(self):
        with self.lock:
            if not self.enabled or self.running or time.monotonic() < self.next_sample:
                return
            self.running = True
            self.next_sample = time.monotonic() + self.interval
        threading.Thread(target=self.collect, daemon=True).start()

    def collect(self):
        try:
            current_cpu_times = cpu_times(read(Path('/proc/stat')))
            with self.lock:
                previous_cpu_times, self.local_cpu_times = self.local_cpu_times, current_cpu_times
            try:
                local = local_sample(self.config.get('local_name'))
                local['cpu_percent'] = cpu_utilization(previous_cpu_times, current_cpu_times)
            except Exception:
                with self.lock:
                    local = copy.deepcopy(self.rows[0])
                local.update(state='stale' if local['observed_at'] else 'unavailable',
                             unavailable_reason='Lokale Messwerte sind gerade nicht lesbar.')
            with self.lock:
                old_cluster = copy.deepcopy([row for row in self.rows if row['role'] == 'cluster'])
                self.rows = [local] + old_cluster
            try:
                collected = self.cluster_reader(self.config) if self.cluster_reader else old_cluster
                if isinstance(collected, dict):
                    cluster = collected.get('machines', [])
                    self.cluster = copy.deepcopy(collected.get('cluster'))
                else:
                    cluster = collected
                    self.cluster = None
                previous = {row['id']: row for row in old_cluster}
                for index, row in enumerate(cluster):
                    old = previous.get(row['id'])
                    if row['state'] == 'unavailable' and old and old['observed_at']:
                        cluster[index] = dict(old, state='stale', unavailable_reason=row['unavailable_reason'])
            except Exception:
                cluster = old_cluster
                for row in cluster:
                    row.update(state='stale' if row['observed_at'] else 'unavailable',
                               unavailable_reason='Cluster-Messwerte sind gerade nicht erreichbar.')
            with self.lock:
                self.rows = [local] + sorted(cluster, key=lambda row: row['id'])
        finally:
            with self.lock:
                self.running = False

    def snapshot(self):
        with self.lock:
            rows = copy.deepcopy(self.rows) if self.enabled else []
        for row in rows:
            if row['observed_at']:
                try:
                    observed = datetime.fromisoformat(row['observed_at'])
                    if observed.tzinfo is None:
                        raise ValueError('Missing timezone')
                    age = datetime.now(timezone.utc).timestamp() - observed.timestamp()
                except (ValueError, TypeError):
                    row.update(state='stale', observed_at=None, unavailable_reason='Messzeitpunkt ist nicht verfügbar.')
                    continue
                if age > max(60, self.interval * 3):
                    row.update(state='stale', unavailable_reason='Letzte Messung ist veraltet.')
        with self.lock:
            cluster = copy.deepcopy(self.cluster)
        return dict(enabled=self.enabled, interval_seconds=self.interval, machines=rows, cluster=cluster)
