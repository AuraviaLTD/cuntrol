"""Read existing Kubernetes node measurements with process-only credentials."""
import base64
import copy
import json
import os
import re
import selectors
import ssl
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote

from .telemetry import empty_machine, finite


_LOCK = threading.Lock()
_CLIENTS = {}
_SAMPLES = {}
_LAST_GOOD = {}
_RETRY_AFTER = {}
_NODE = re.compile(r'[a-z0-9](?:[-a-z0-9]*[a-z0-9])?(?:\.[a-z0-9](?:[-a-z0-9]*[a-z0-9])?)*\Z')
_KUBECTL = '/usr/local/bin/kubectl'
_RBW = '/usr/bin/rbw'
_MISSING = 'Takt, CPU-Temperatur und Host-Load werden von dieser Clusterquelle nicht bereitgestellt.'


class ClusterUnavailable(Exception):
    """Intentionally contains no command output, credentials or source contents."""


def _run(args, timeout=9, limit=4 * 1024 * 1024, pass_fds=(), env=None):
    deadline = time.monotonic() + timeout
    data = bytearray()
    try:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, pass_fds=pass_fds, env=env) as process:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while selector.get_map():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise ClusterUnavailable('Cluster-Abfrage hat zu lange gedauert.')
                        for key, _ in selector.select(remaining):
                            chunk = os.read(key.fd, min(65536, limit + 1 - len(data)))
                            if not chunk:
                                selector.unregister(key.fileobj)
                            else:
                                data.extend(chunk)
                                if len(data) > limit:
                                    raise ClusterUnavailable('Cluster-Antwort überschreitet die Größenbegrenzung.')
                    if process.wait(timeout=max(.01, deadline - time.monotonic())):
                        raise ClusterUnavailable('Cluster-Abfrage ist nicht verfügbar.')
            except Exception:
                process.kill()
                process.wait()
                raise
    except (OSError, subprocess.SubprocessError):
        raise ClusterUnavailable('Cluster-Abfrage ist nicht verfügbar.') from None
    return bytes(data)


def _memory_file(data):
    fd = os.memfd_create('cuntrol-cluster-read', os.MFD_CLOEXEC)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(os.dup(fd), 'wb') as stream:
            stream.write(data)
        return fd
    except Exception:
        os.close(fd)
        raise


def _certificate_expiry(encoded):
    fd = _memory_file(base64.b64decode(encoded, validate=True))
    try:
        info = ssl._ssl._test_decode_cert(f'/proc/self/fd/{fd}')
        start, end = (ssl.cert_time_to_seconds(info[key]) for key in ('notBefore', 'notAfter'))
        if not start <= time.time() < end - 60:
            raise ValueError('certificate_outside_validity')
        return end - 60
    finally:
        os.close(fd)


def _quiet_vault_env():
    # rbw forwards these per-request settings to pinentry. A vault lock/reprompt
    # during acquisition must fail, without opening the desktop's GCR dialog.
    return dict(os.environ, DISPLAY='invalid:9999', WAYLAND_DISPLAY='/nonexistent/cuntrol-no-display',
                DBUS_SESSION_BUS_ADDRESS='unix:path=/nonexistent/cuntrol-no-dbus',
                RBW_TTY='/dev/null', TERM='dumb')


def _credential(record):
    cached = _CLIENTS.get(record)
    if cached and cached[1] > time.time():
        return cached[0]
    _CLIENTS.pop(record, None)
    try:
        # A locked vault must never trigger an unlock dialog from telemetry.
        _run([_RBW, 'unlocked'], timeout=2, limit=1024)
        raw = _run([_RBW, 'get', '--raw', record], timeout=5, limit=256 * 1024, env=_quiet_vault_env())
        blob = base64.b64decode(json.loads(raw)['data']['password'], validate=True)
        if not blob or len(blob) > 128 * 1024:
            raise ValueError('credential_size')
        fd = _memory_file(blob)
        try:
            # This command only parses config; it never invokes an auth provider.
            document = json.loads(_run([_KUBECTL, '--kubeconfig', f'/proc/self/fd/{fd}',
                                        'config', 'view', '--raw', '--minify', '-o', 'json'],
                                       timeout=3, limit=256 * 1024, pass_fds=(fd,)))
        finally:
            os.close(fd)
        clusters, users, contexts = (document.get(key, []) for key in ('clusters', 'users', 'contexts'))
        if len(clusters) != 1 or len(users) != 1 or len(contexts) != 1:
            raise ValueError('ambiguous_config')
        cluster, user = clusters[0]['cluster'], users[0]['user']
        if set(user) != {'client-certificate-data', 'client-key-data'}:
            raise ValueError('unsupported_auth')
        if set(cluster) - {'server', 'certificate-authority-data', 'tls-server-name'}:
            raise ValueError('unsupported_transport')
        from urllib.parse import urlsplit
        server = urlsplit(cluster['server'])
        if server.scheme != 'https' or not server.hostname or server.username or server.password or server.query or server.fragment:
            raise ValueError('invalid_server')
        for encoded in (cluster['certificate-authority-data'], user['client-key-data']):
            if not base64.b64decode(encoded, validate=True):
                raise ValueError('empty_auth_material')
        expiry = _certificate_expiry(user['client-certificate-data'])
        # Keep only the selected embedded identity; no file, proxy or exec references survive.
        selected = dict(apiVersion='v1', kind='Config', clusters=[dict(name='cluster', cluster=cluster)],
                        users=[dict(name='reader', user=user)], contexts=[dict(name='current',
                        context=dict(cluster='cluster', user='reader'))], **{'current-context': 'current'})
        config = json.dumps(selected).encode()
    except Exception:
        raise ClusterUnavailable('Bestehender Cluster-Zugang ist nicht verfügbar.') from None
    if len(_CLIENTS) >= 4:
        _CLIENTS.pop(next(iter(_CLIENTS)))
    _CLIENTS[record] = (config, expiry)
    return config


def _get(fd, path):
    try:
        result = json.loads(_run([_KUBECTL, '--kubeconfig', f'/proc/self/fd/{fd}',
                                  '--request-timeout=6s', 'get', '--raw', path], pass_fds=(fd,)))
        if not isinstance(result, dict):
            raise ValueError('invalid_response')
        return result
    except Exception:
        raise ClusterUnavailable('Cluster-Messwerte sind nicht erreichbar.') from None


def _quantity(value):
    match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)([a-zA-Z]*)', str(value))
    units = {'': 1, 'n': 1e-9, 'u': 1e-6, 'm': .001,
             **{unit: 1000 ** i for i, unit in enumerate(('k', 'M', 'G', 'T', 'P', 'E'), 1)},
             **{unit + 'i': 1024 ** i for i, unit in enumerate(('K', 'M', 'G', 'T', 'P', 'E'), 1)}}
    if not match or match[2] not in units:
        return None
    return finite(float(match[1]) * units[match[2]])


def _timestamp(value):
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.utcoffset() is None or stamp.timestamp() > time.time() + 60:
            return None
        return stamp.astimezone(timezone.utc).isoformat()
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _row(node, summary, configured):
    data = summary.get('node', {})
    if data.get('nodeName') != configured['id']:
        raise ClusterUnavailable('Cluster-Messung gehört nicht zum erwarteten Knoten.')
    row = empty_machine(configured['id'], configured.get('name') or configured['id'], 'cluster')
    row['cpu_percent'] = None
    capacity = node.get('status', {}).get('capacity', {})
    cores, total = _quantity(capacity.get('cpu')), _quantity(capacity.get('memory'))
    row['cpu_cores'] = cores if cores and cores <= 65536 else None
    samples = []
    cpu, memory, swap = (data.get(key, {}) for key in ('cpu', 'memory', 'swap'))
    cpu_time, memory_time, swap_time = (_timestamp(item.get('time')) for item in (cpu, memory, swap))
    nanos = finite(cpu.get('usageNanoCores'))
    if row['cpu_cores'] and nanos is not None and cpu_time:
        row['cpu_percent'] = finite(nanos / row['cpu_cores'] / 1e9 * 100, high=100)
        if row['cpu_percent'] is not None:
            samples.append(cpu_time)
    used = finite(memory.get('workingSetBytes'))
    if total and used is not None and used <= total and memory_time:
        row['memory'] = dict(used_bytes=int(used), total_bytes=int(total))
        samples.append(memory_time)
    used, free = finite(swap.get('swapUsageBytes')), finite(swap.get('swapAvailableBytes'))
    if used is not None and free is not None and swap_time:
        row['swap'] = dict(used_bytes=int(used), total_bytes=int(used + free))
        samples.append(swap_time)
    if not samples:
        raise ClusterUnavailable('Keine zeitgestempelten Cluster-Messwerte verfügbar.')
    row.update(state='partial', observed_at=min(samples), unavailable_reason=_MISSING)
    return row


def _condition(node, name):
    for item in node.get('status', {}).get('conditions', []):
        if item.get('type') == name:
            return item.get('status') == 'True'
    return None


def _node_name(node):
    name = node.get('metadata', {}).get('name', '')
    labels = node.get('metadata', {}).get('labels', {})
    role = 'Control plane' if 'node-role.kubernetes.io/control-plane' in labels else 'Worker'
    provider = 'OVH' if any('ovh' in str(value).lower() for value in labels.values()) else 'Talos'
    return f'{provider} · {role}' if name else 'Talos'


def _running_workloads(fd, nodes):
    """Read only bounded pages for the displayed nodes, never the whole cluster."""
    workloads, truncated = [], False
    for node in nodes:
        selector = quote(f'spec.nodeName={node},status.phase=Running', safe='')
        path = f'/api/v1/pods?limit=200&fieldSelector={selector}'
        for _ in range(5):
            page = _get(fd, path)
            for pod in page.get('items', []):
                status, metadata = pod.get('status', {}), pod.get('metadata', {})
                for container in status.get('containerStatuses', []):
                    # Kubernetes represents a running state as an object; it
                    # may legitimately be empty while startedAt is pending.
                    if container.get('state', {}).get('running') is None:
                        continue
                    workloads.append(dict(node=status.get('hostIP') or pod.get('spec', {}).get('nodeName'),
                        node_name=pod.get('spec', {}).get('nodeName'), namespace=metadata.get('namespace', 'default'),
                        pod=metadata.get('name', ''), container=container.get('name', ''),
                        ready=bool(container.get('ready')), restarts=min(1000000, int(container.get('restartCount', 0) or 0))))
                    if len(workloads) >= 2000:
                        return workloads, True
            continuation = page.get('metadata', {}).get('continue')
            if not isinstance(continuation, str) or not continuation:
                break
            path = f'/api/v1/pods?limit=200&fieldSelector={selector}&continue={quote(continuation, safe="")}'
        else:
            truncated = True
    return workloads, truncated


def _overview(fd, inventory, nodes):
    by_name = {item.get('metadata', {}).get('name'): item for item in inventory.get('items', [])}
    health = []
    for name in nodes:
        node = by_name.get(name, {})
        health.append(dict(id=name, name=_node_name(node), ready=_condition(node, 'Ready'),
                           disk_pressure=_condition(node, 'DiskPressure'), memory_pressure=_condition(node, 'MemoryPressure'),
                           pid_pressure=_condition(node, 'PIDPressure'), schedulable=not bool(node.get('spec', {}).get('unschedulable'))))
    result = dict(nodes=health, workloads=[], workload_state='unavailable')
    try:
        result['workloads'], truncated = _running_workloads(fd, nodes)
        result['workloads'].sort(key=lambda item: (item['node_name'], item['namespace'], item['pod'], item['container']))
        result['workload_state'] = 'partial' if truncated else 'ok'
    except Exception:
        pass
    return result


def collect_cluster(config):
    cluster = config.get('cluster') or {}
    if not cluster:
        return []
    try:
        record = str(uuid.UUID(cluster['rbw_record_id']))
        nodes = config.get('nodes', [])
        if not isinstance(nodes, list) or not 0 <= len(nodes) <= 16:
            raise ValueError('node_count')
        if any(not isinstance(n, dict) or not isinstance(n.get('id'), str)
               or len(n['id']) > 253 or not _NODE.fullmatch(n['id']) for n in nodes):
            raise ValueError('node_name')
        if len({n['id'] for n in nodes}) != len(nodes):
            raise ValueError('duplicate_nodes')
        interval = max(30, min(300, int(cluster.get('refresh_seconds', 30))))
        key = (record, tuple((n['id'], n.get('name')) for n in nodes))
    except (KeyError, ValueError, TypeError):
        raise ClusterUnavailable('Cluster-Messkonfiguration ist ungültig.') from None
    with _LOCK:
        cached = _SAMPLES.get(key)
        if cached and time.monotonic() < cached[0]:
            return copy.deepcopy(cached[1])
        if time.monotonic() < _RETRY_AFTER.get(key, 0):
            raise ClusterUnavailable('Cluster-Messwerte sind gerade nicht erreichbar.')
        # The same bounded cadence also applies while the vault or API is unavailable.
        if len(_RETRY_AFTER) >= 4:
            _RETRY_AFTER.pop(next(iter(_RETRY_AFTER)))
        _RETRY_AFTER[key] = time.monotonic() + interval
        fd = _memory_file(_credential(record))
        try:
            inventory = _get(fd, '/api/v1/nodes')
            if cluster.get('discover_nodes') is True:
                configured_by_id = {item['id']: item for item in nodes}
                nodes = [dict(id=item['metadata']['name'], name=configured_by_id.get(item['metadata']['name'], {}).get('name') or _node_name(item))
                         for item in inventory.get('items', []) if _NODE.fullmatch(item.get('metadata', {}).get('name', ''))]
                if not nodes:
                    raise ClusterUnavailable('Keine Clusterknoten wurden erkannt.')
            by_name = {n['metadata']['name']: n for n in inventory.get('items', [])}
            def sample(configured):
                node_id = configured['id']
                try:
                    summary = _get(fd, '/api/v1/nodes/' + node_id + '/proxy/stats/summary')
                    row = _row(by_name[node_id], summary, configured)
                    _LAST_GOOD[(record, node_id)] = copy.deepcopy(row)
                    return row
                except Exception:
                    row = copy.deepcopy(_LAST_GOOD.get((record, node_id)))
                    if not row:
                        row = empty_machine(node_id, configured.get('name') or node_id, 'cluster')
                        row['cpu_percent'] = None
                    row.update(state='stale' if row['observed_at'] else 'unavailable',
                               unavailable_reason='Messwerte dieses Clusterknotens sind gerade nicht erreichbar.')
                    return row
            with ThreadPoolExecutor(max_workers=4) as pool:
                rows = list(pool.map(sample, nodes))
            result = dict(machines=rows, cluster=_overview(fd, inventory, [row['id'] for row in rows])) if cluster.get('overview') is True else rows
        finally:
            os.close(fd)
        if len(_SAMPLES) >= 4:
            _SAMPLES.pop(next(iter(_SAMPLES)))
        _SAMPLES[key] = (time.monotonic() + interval, copy.deepcopy(result))
        _RETRY_AFTER.pop(key, None)
        return result
