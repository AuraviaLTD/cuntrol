"""Read-only Woodpecker deployment inventory with tightly scoped stop controls.

The CI API describes pipeline execution, not the state of a public environment.
This module keeps those facts separate: an environment is only reported as
deployed when a configured receipt has been read back.  A rollback stays
unavailable until an explicit, schema-compatible runner is configured.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError, TypeError):
        return None


def systemd_state(unit):
    """Return a small, non-secret systemd state; failures are a valid signal."""
    if not unit:
        return None
    try:
        result = subprocess.run(
            ['systemctl', '--user', 'show', unit, '-p', 'LoadState', '-p', 'ActiveState', '-p', 'SubState',
             '-p', 'Result', '-p', 'ActiveEnterTimestamp'], check=False, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return dict(unit=unit, state='unavailable', reason='Systemdienst ist gerade nicht lesbar.')
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    state = values.get('ActiveState', 'unknown')
    if values.get('LoadState') != 'loaded':
        state = 'missing'
    return dict(unit=unit, state=state, detail=values.get('SubState'), result=values.get('Result'),
                since=values.get('ActiveEnterTimestamp') or None)


def host_sample():
    memory = {}
    try:
        for line in Path('/proc/meminfo').read_text().splitlines():
            key, _, value = line.partition(':')
            parts = value.split()
            if len(parts) == 2 and parts[1] == 'kB':
                memory[key] = int(parts[0]) * 1024
    except (OSError, ValueError):
        pass
    total = memory.get('MemTotal')
    available = memory.get('MemAvailable')
    swap_total, swap_free = memory.get('SwapTotal'), memory.get('SwapFree')
    try:
        disk = shutil.disk_usage('/')
        disk_data = dict(total_bytes=disk.total, used_bytes=disk.used, free_bytes=disk.free)
    except OSError:
        disk_data = None
    return dict(name=os.uname().nodename, observed_at=now_iso(), cpu_cores=os.cpu_count(),
                load=list(os.getloadavg()), memory=dict(total_bytes=total, available_bytes=available,
                used_bytes=total-available if total is not None and available is not None else None),
                swap=dict(total_bytes=swap_total, free_bytes=swap_free,
                          used_bytes=swap_total-swap_free if swap_total is not None and swap_free is not None else None),
                disk=disk_data)


def woodpecker_agent_state(agent, observed_at=None):
    """Woodpecker omits a status field; heartbeat age is the actual signal."""
    if not agent:
        return None
    last = agent.get('last_contact')
    age = time.time() - last if isinstance(last, (int, float)) else None
    return dict(name=agent.get('name'), state=('online' if age is not None and -30 <= age < 120
                                               else 'offline' if age is not None else 'unknown'),
                last_contact=last)


class DeploymentSnapshot:
    def __init__(self, config, opener=urlopen, clock=time.monotonic):
        self.config = config or {}
        self.opener, self.clock = opener, clock
        self.enabled = bool(self.config.get('enabled'))
        self.interval = max(10, min(120, int(self.config.get('interval_seconds', 20))))
        self.lock = threading.Lock()
        self.next_sample, self.running = 0, False
        self.data = dict(enabled=self.enabled, state='not_configured', observed_at=None, projects=[], queue=[],
                         build_host=None, agents=[], error=None)

    def _token(self):
        token_file = self.config.get('token_file')
        if not isinstance(token_file, str):
            return None
        try:
            token = Path(token_file).read_text().strip()
            return token or None
        except OSError:
            return None

    def _request(self, path, method='GET'):
        base = str(self.config.get('api_url', '')).rstrip('/')
        token = self._token()
        if not base or not token:
            raise ValueError('Woodpecker-Zugang ist noch nicht vollständig eingerichtet.')
        request = Request(base + path, method=method, headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'})
        with self.opener(request, timeout=5) as response:
            body = response.read()
            return json.loads(body) if body else None

    def _pipeline_link(self, repo_id, number):
        base = str(self.config.get('ui_url', '')).rstrip('/')
        return f'{base}/repos/{repo_id}/pipeline/{number}' if base and repo_id and number else None

    def _github_link(self, repo, commit):
        forge = repo.get('forge_url') or ''
        return f'{forge}/commit/{commit}' if forge.startswith('https://github.com/') and commit else None

    def _receipt(self, environment):
        receipt_path = environment.get('receipt_path')
        if not receipt_path:
            return None
        value = read_json(receipt_path)
        if isinstance(value, dict):
            sha = value.get('sha') or value.get('commit') or value.get('source')
            return dict(commit=sha, deployed_at=value.get('deployed_at') or value.get('finished_at') or value.get('at'),
                        healthy=value.get('health') is True or value.get('readiness') == 'ok', evidence='receipt')
        try:
            sha = Path(receipt_path).read_text().strip()
            if len(sha) >= 7 and all(c in '0123456789abcdef' for c in sha.lower()):
                return dict(commit=sha, deployed_at=datetime.fromtimestamp(Path(receipt_path).stat().st_mtime, timezone.utc).isoformat(),
                            healthy=None, evidence='state file')
        except OSError:
            pass
        return None

    def collect(self):
        try:
            repos = self._request('/api/user/repos')
            if not isinstance(repos, list):
                raise ValueError('Woodpecker hat keine Repository-Liste zurückgegeben.')
            pipelines = {}
            for repo in repos:
                repo_id = repo.get('id')
                if isinstance(repo_id, int):
                    rows = self._request(f'/api/repos/{repo_id}/pipelines?perPage=20')
                    pipelines[repo_id] = rows if isinstance(rows, list) else []
            try:
                agents = self._request('/api/agents')
                agents = agents if isinstance(agents, list) else []
                agents = [{**agent, 'status': agent.get('status') or woodpecker_agent_state(agent)['state']}
                          for agent in agents if isinstance(agent, dict)]
            except (HTTPError, URLError, ValueError):
                agents = []
            mappings = {item.get('repository'): item for item in self.config.get('environments', []) if isinstance(item, dict)}
            projects, queue = [], []
            active_states = {'pending', 'running', 'created', 'blocked'}
            for repo in repos:
                repo_id, full_name = repo.get('id'), repo.get('full_name')
                rows = pipelines.get(repo_id, [])
                mapping = mappings.get(full_name, {})
                environments = []
                for env in mapping.get('items', []):
                    branch = env.get('branch')
                    candidates = [row for row in rows if row.get('branch') == branch]
                    latest = candidates[0] if candidates else None
                    receipt = self._receipt(env)
                    agent_name = env.get('agent_name')
                    observed_agent = next((item for item in agents if item.get('name') == agent_name), None) if agent_name else None
                    deployment = dict(name=env.get('name', branch or 'Unbekannt'), branch=branch, url=env.get('url'),
                                      agent=woodpecker_agent_state(observed_agent) if agent_name else systemd_state(env.get('agent')),
                                      rollback=dict(available=False,
                                      reason='Kein schema-kompatibler Rollback-Runner ist eingerichtet.'))
                    if latest:
                        deployment['pipeline'] = dict(number=latest.get('number'), status=latest.get('status'), commit=latest.get('commit'),
                                                      created=latest.get('created'), started=latest.get('started'), finished=latest.get('finished'),
                                                      link=self._pipeline_link(repo_id, latest.get('number')))
                    if receipt:
                        deployment['deployed'] = dict(**receipt, github=self._github_link(repo, receipt.get('commit')))
                    else:
                        deployment['deployed'] = None
                    environments.append(deployment)
                for row in rows:
                    if row.get('status') in active_states:
                        queue.append(dict(repository=full_name, repository_id=repo_id, number=row.get('number'), status=row.get('status'),
                                          branch=row.get('branch'), commit=row.get('commit'), created=row.get('created'),
                                          link=self._pipeline_link(repo_id, row.get('number'))))
                projects.append(dict(id=repo_id, name=repo.get('name') or full_name, repository=full_name,
                                     github=repo.get('forge_url'), default_branch=repo.get('default_branch'), active=bool(repo.get('active')),
                                     environments=environments, recent=[dict(number=row.get('number'), status=row.get('status'),
                                     branch=row.get('branch'), commit=row.get('commit'), created=row.get('created'), finished=row.get('finished'),
                                     link=self._pipeline_link(repo_id, row.get('number')), github=self._github_link(repo,row.get('commit')))
                                     for row in rows[:5]]))
            result = dict(enabled=True, state='ok', observed_at=now_iso(), projects=projects, queue=queue,
                          build_host={**host_sample(), 'source': 'cuntrol_host'}, agents=agents, error=None)
        except (HTTPError, URLError, OSError, ValueError, json.JSONDecodeError) as exc:
            result = dict(enabled=True, state='unavailable', observed_at=now_iso(), projects=[], queue=[],
                          build_host=host_sample(), agents=[], error='Woodpecker ist gerade nicht erreichbar.')
        with self.lock:
            self.data = result
            self.running = False

    def tick(self):
        with self.lock:
            if not self.enabled or self.running or self.clock() < self.next_sample:
                return
            self.running = True
            self.next_sample = self.clock() + self.interval
        threading.Thread(target=self.collect, daemon=True).start()

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def cancel(self, repository_id, pipeline_number, confirmation):
        if confirmation != 'STOP':
            raise ValueError('Tippe STOP ein, um eine laufende Auslieferung abzubrechen.')
        if not isinstance(repository_id, int) or not isinstance(pipeline_number, int):
            raise ValueError('Die Pipeline-Kennung ist ungültig.')
        current = self._request(f'/api/repos/{repository_id}/pipelines/{pipeline_number}')
        if not isinstance(current, dict) or current.get('status') not in {'pending', 'running', 'created', 'blocked'}:
            raise ValueError('Diese Pipeline läuft nicht mehr. Es wurde nichts abgebrochen.')
        self._request(f'/api/repos/{repository_id}/pipelines/{pipeline_number}/cancel', method='POST')
        with self.lock:
            self.next_sample = 0
        self.tick()
        return dict(ok=True, message='Abbruch wurde an Woodpecker übergeben. Der Status wird jetzt erneut geprüft.')
