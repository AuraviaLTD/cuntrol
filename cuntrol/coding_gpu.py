"""Owner-operated RunPod coding inference. CLI and cockpit share one journal.

No provider write happens on import, quote, status or IDE startup. Create is
journalled before dispatch and is never retried after an ambiguous response.
Only the exact journalled pod ID AND nonce name can be stopped/deleted.
"""
import argparse
import contextlib
import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.request

STATE = Path.home() / '.local/state/auravia-coding-gpu'
KEY_FILE = Path.home() / 'git/enchant.art/infra/credentials/runpod_api_key.txt'
IMAGE = 'vllm/vllm-openai@sha256:c2914767605584b6d8f45686b82de173ecc99e781897aa3d0a66dacd72c51ae1'
PRESETS = {
    'efficient': dict(label='Qwen3-Coder-Next FP8', model='Qwen/Qwen3-Coder-Next-FP8',
                      revision='da6e2ed27304dd39abadd9c82ef50e8de67bdd4c',
                      gpu='NVIDIA H200', count=1, disk=140, context=32768,
                      parser='qwen3_coder', license='https://huggingface.co/Qwen/Qwen3-Coder-Next-FP8'),
    'quality': dict(label='GLM-5.3 FP8 · 8 GPUs', model='zai-org/GLM-5.3',
                    revision='ba32f8c19c8738e2c57c71798c601d477a7bf844',
                    gpu='NVIDIA H200', count=8, disk=1000, context=65536,
                    parser='glm47', license='https://huggingface.co/zai-org/GLM-5.3/blob/main/LICENSE'),
}


class GPUError(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def startup_progress(rows, not_before=0):
    """Return fixed labels only. Never expose arbitrary provider logs/arguments."""
    found = []
    for row in rows:
        try:
            timestamp = datetime.datetime.fromisoformat(row['ts'].replace('Z', '+00:00')).timestamp()
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if timestamp < not_before:
            continue
        line = row.get('line', '')
        if not isinstance(line, str):
            continue
        phase = message = None; percent = None
        if re.search(r'Revision Not Found|ValidationError|CUDA out of memory|Engine core initialization failed', line):
            phase, message = 'error', 'Modellstart fehlgeschlagen. GPU läuft noch; Startfehler prüfen oder stoppen.'
        elif re.search(r'Warming up Qwen Triton|JIT kernel warmup|Capturing CUDA|Graph capturing|torch.compile', line):
            phase, message = 'warmup', 'Gewichte geladen. GPU-Kernel werden kompiliert und aufgewärmt.'
        elif 'Loading safetensors checkpoint shards' in line:
            phase, message = 'loading', 'Modellgewichte werden in den Speicher geladen.'
            match = re.search(r'(\d+)%', line)
            if match: percent = min(100, int(match.group(1)))
        elif re.search(r'Downloading|Fetching \d+ files|Downloading weights', line, re.I):
            phase, message = 'download', 'Modellgewichte werden heruntergeladen.'
        elif re.search(r'pulling image|extracting|pulling fs layer', line, re.I):
            phase, message = 'image', 'Container-Image wird geladen und entpackt.'
        if phase:
            found.append(dict(at=timestamp, phase=phase, message=message, percent=percent))
    return max(found, key=lambda item:item['at']) if found else None


def private_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + secrets.token_hex(8))
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as out:
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def key():
    value = os.environ.get('RUNPOD_API_KEY', '').strip()
    if not value:
        try:
            value = Path(os.environ.get('RUNPOD_API_KEY_FILE', str(KEY_FILE))).read_text().strip()
        except OSError:
            pass
    if not value:
        raise GPUError('Bestehender RunPod-Maschinenzugang ist nicht verfügbar.')
    return value


def request(url, method='GET', body=None, token=None, timeout=30):
    headers = {'User-Agent': 'Auravia-Coding-GPU/1.0', 'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 method=method, headers=headers)
    try:
        # Never forward Authorization to a provider-controlled redirect.
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as response:
            data = response.read(4 * 1024 * 1024)
            return json.loads(data) if data else {}
    except urllib.error.HTTPError as exc:
        raise GPUError(f'Anbieter antwortet mit HTTP {exc.code}; keine automatische Wiederholung.') from None
    except (OSError, ValueError) as exc:
        raise GPUError('Anbieterantwort unklar; Status prüfen, nicht erneut starten.') from None


class Provider:
    def call(self, method, path, body=None):
        return request('https://rest.runpod.io/v1/' + path, method, body, key())

    def quote(self, preset):
        query = ('{gpuTypes(input:{id:' + json.dumps(preset['gpu']) + '}){id lowestPrice(input:{gpuCount:'
                 + str(preset['count']) + ',secureCloud:true}){stockStatus uninterruptablePrice}}}')
        data = request('https://api.runpod.io/graphql', 'POST', {'query': query}, key())
        if data.get('errors'):
            raise GPUError('GPU-Angebot ist derzeit nicht lesbar.')
        rows = (data.get('data') or {}).get('gpuTypes') or []
        price = (rows[0].get('lowestPrice') or {}) if rows else {}
        rate = price.get('uninterruptablePrice')
        if not rate or not price.get('stockStatus') or price['stockStatus'].lower() in ('none', 'out_of_stock'):
            raise GPUError('Diese GPU-Kombination ist aktuell nicht verfügbar. Kein anderer Server wurde bestellt.')
        return float(rate) * preset['count']

    def startup(self, pod_id, not_before):
        # REST v2 serves logs. Small backfill, strict timeout; no raw log escapes.
        rows = []
        req = urllib.request.Request('https://api.runpod.io/v2/pods/' + pod_id + '/logs?tail=12',
                                     headers={'Authorization':'Bearer ' + key(), 'User-Agent':'Auravia-Coding-GPU/1.0'})
        until = time.monotonic() + 4
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=2) as response:
                for _ in range(180):
                    line = response.readline(16384)
                    if not line: break
                    if line.startswith(b'data:'):
                        try:
                            value = json.loads(line[5:])
                            if isinstance(value, dict): rows.append(value)
                        except ValueError: pass
                    if len(rows) >= 24 or time.monotonic() >= until: break
        except (OSError, ValueError):
            pass
        return startup_progress(rows, not_before)


def finite_positive(value):
    try:
        result = float(value)
    except (ValueError, TypeError):
        raise GPUError('Ein positiver USD-Stundenpreis ist erforderlich.') from None
    if isinstance(value, bool) or not math.isfinite(result) or result <= 0:
        raise GPUError('Ein positiver USD-Stundenpreis ist erforderlich.')
    return result


def reaper_ready():
    result = subprocess.run(['systemctl', '--user', 'is-active', '--quiet', 'auravia-coding-gpu-reaper.timer'],
                            capture_output=True, timeout=5)
    if result.returncode:
        raise GPUError('Der unabhängige Abschalt-Timer ist nicht aktiv. Erst Installation abschließen.')


class CodingGPU:
    def __init__(self, state=STATE, provider=None, clock=time.time, guard=reaper_ready):
        self.state = Path(state)
        self.provider = provider or Provider()
        self.clock, self.guard = clock, guard

    @contextlib.contextmanager
    def locked(self):
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.state, 0o700)
        with (self.state / 'lock').open('a') as lock:
            os.chmod(self.state / 'lock', 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def read(self):
        path = self.state / 'session.json'
        return json.loads(path.read_text()) if path.exists() else {}

    def save(self, data):
        private_json(self.state / 'session.json', data)

    def quote(self, preset_id, minutes=60):
        if preset_id not in PRESETS or type(minutes) is not int or not 15 <= minutes <= 480:
            raise GPUError('Modell oder Laufzeit ungültig (15–480 Minuten).')
        preset = PRESETS[preset_id]
        rate = finite_positive(self.provider.quote(preset))
        # RunPod container disk: $0.10/GB/month, only while running. No volume.
        storage = preset['disk'] * 0.10 / (30 * 24)
        with self.locked():
            quote = dict(id=secrets.token_hex(16), preset=preset_id, minutes=minutes,
                         gpu_usd_hour=rate, storage_usd_hour=storage,
                         max_usd_hour=math.ceil((rate + storage) * 100) / 100,
                         expires=self.clock() + 180)
            private_json(self.state / 'quote.json', quote)
        return dict(quote, **preset, estimated_usd=round((rate + storage) * minutes / 60, 2),
                    note='USD vor Steuern. Download/Start wird mitberechnet. Keine persistente Cloud-Disk. '
                         'Zeitgesteuerter Stopp benötigt diesen eingeschalteten Steuerrechner; kein hartes Provider-Budgetlimit.')

    def _owned(self, data):
        if not data.get('pod_id'):
            matches = [pod for pod in self.provider.call('GET', 'pods')
                       if pod.get('name') == data.get('name')]
            if len(matches) != 1:
                raise GPUError('Startausgang noch unklar. Keine zweite Bestellung; exakt diesen Vorgang beim Anbieter prüfen.')
            data['pod_id'] = matches[0]['id']
            self.save(data)
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', data['pod_id']):
            raise GPUError('Ungültige gespeicherte Pod-Identität.')
        pod = self.provider.call('GET', 'pods/' + data['pod_id'])
        if pod.get('id') != data['pod_id'] or pod.get('name') != data['name']:
            raise GPUError('Pod-Identität stimmt nicht mit diesem Coding-Vorgang überein.')
        return pod

    def start(self, quote_id, max_usd_hour):
        cap = finite_positive(max_usd_hour)
        self.guard()
        with self.locked():
            old = self.read()
            if old and old.get('state') not in ('stopped', 'deleted'):
                # Includes starting, unknown and stop_requested, even after crashes.
                raise GPUError('Ein Coding-Vorgang existiert bereits. Status prüfen oder diesen zuerst stoppen.')
            quote = json.loads((self.state / 'quote.json').read_text())
            if quote['id'] != quote_id or quote['expires'] < self.clock():
                raise GPUError('Angebot abgelaufen. Bitte Preis neu laden.')
            if cap < quote['max_usd_hour']:
                raise GPUError('Preis liegt über deinem freigegebenen Stundenlimit.')
            preset = PRESETS[quote['preset']]
            current = self.provider.quote(preset) + quote['storage_usd_hour']
            if current > cap:
                raise GPUError('Preis gestiegen. Kein Server bestellt; Angebot neu laden.')
            if old:
                private_json(self.state / 'history' / (old['name'] + '.json'), old)
            data = dict(state='starting', name='auravia-coding-' + secrets.token_hex(12),
                        preset=quote['preset'], api_key=secrets.token_urlsafe(32),
                        started=self.clock(), deadline=self.clock() + quote['minutes'] * 60,
                        max_usd_hour=cap)
            self.save(data)  # Durable before the only create dispatch.
            args = ['--model', preset['model'], '--revision', preset['revision'], '--host', '0.0.0.0', '--port', '8000',
                    '--tensor-parallel-size', str(preset['count']), '--max-model-len', str(preset['context']),
                    '--max-num-seqs', '4', '--enable-auto-tool-choice', '--tool-call-parser', preset['parser'],
                    '--served-model-name', 'coding', '--api-key', data['api_key']]
            if quote['preset'] == 'quality':
                args += ['--kv-cache-dtype', 'fp8', '--reasoning-parser', 'glm47']
            payload = dict(name=data['name'], cloudType='SECURE', computeType='GPU',
                           gpuTypeIds=[preset['gpu']], gpuTypePriority='custom', gpuCount=preset['count'],
                           imageName=IMAGE, dockerEntrypoint=['python3', '-m', 'vllm.entrypoints.openai.api_server'],
                           dockerStartCmd=args, containerDiskInGb=preset['disk'], volumeInGb=0,
                           ports=['8000/http'], supportPublicIp=False, interruptible=False,
                           env={'HF_HOME': '/root/.cache/huggingface', 'HF_HUB_DISABLE_TELEMETRY': '1'})
            try:
                pod = self.provider.call('POST', 'pods', payload)
                data['pod_id'] = pod['id']
                self.save(data)
                prices = [finite_positive(pod[x]) for x in ('adjustedCostPerHr', 'costPerHr') if pod.get(x)]
                if not prices or max(prices) > cap:
                    data['state'] = 'stop_requested'
                    self.save(data)
                    self._owned(data)
                    self.provider.call('POST', 'pods/' + data['pod_id'] + '/stop')
                    raise GPUError('Anbieterpreis unklar oder zu hoch; Stopp angefordert. Status kontrollieren.')
                data.update(state='running', actual_usd_hour=max(prices))
                self.save(data)
            except Exception:
                # Preserve known ID and stop intent; a timeout is never proof of failure.
                if data['state'] != 'stop_requested':
                    data['state'] = 'unknown'
                self.save(data)
                raise GPUError('Start nicht vollständig bestätigt. Status prüfen; keine automatische zweite Bestellung.') from None
        return self.status()

    def status(self):
        with self.locked():
            data = self.read()
            if not data:
                return dict(state='idle', ready=False)
            if data['state'] == 'deleted':
                return dict(state='deleted', ready=False)
            pod = self._owned(data)
            desired = pod.get('desiredStatus', 'UNKNOWN')
            if desired == 'RUNNING' and data['state'] in ('unknown', 'starting'):
                try:
                    rates = [finite_positive(pod[x]) for x in ('adjustedCostPerHr', 'costPerHr') if pod.get(x)]
                    within_cap = bool(rates) and max(rates) <= data['max_usd_hour']
                except GPUError:
                    within_cap = False
                if within_cap:
                    data.update(state='running', actual_usd_hour=max(rates))
                else:
                    data['state'] = 'stop_requested'
                    self.save(data)
                self.save(data)
            if desired == 'EXITED':
                data['state'] = 'stopped'
                self.save(data)
            view = {k: data[k] for k in ('state', 'pod_id', 'preset', 'started', 'deadline', 'actual_usd_hour', 'max_usd_hour') if k in data}
            view.update(provider_status=desired, ready=False)
            view['can_extend'] = (desired == 'RUNNING' and data['state'] == 'running'
                                  and self.clock() < data['deadline'])
            if desired == 'RUNNING' and data['state'] == 'running' and self.clock() < data['deadline']:
                try:
                    models = request(self.endpoint(data) + '/models', token=data['api_key'], timeout=3)
                    view['ready'] = any(m.get('id') == 'coding' for m in models.get('data', []))
                except GPUError:
                    pass
                if not view['ready'] and hasattr(self.provider, 'startup'):
                    if self.clock() - data.get('startup_checked', 0) >= 30:
                        progress = self.provider.startup(data['pod_id'], data.get('last_repair', {}).get('at', data['started']))
                        if progress and progress['at'] >= data.get('startup', {}).get('at', 0):
                            data['startup'] = progress
                        data['startup_checked'] = self.clock()
                        self.save(data)
                    if data.get('startup'):
                        view['startup'] = data['startup']
            return view

    @staticmethod
    def endpoint(data):
        return 'https://' + data['pod_id'] + '-8000.proxy.runpod.net/v1'

    def extend(self, minutes, max_usd_hour, expected_deadline, expected_pod_id):
        """Extend only the existing live session; never resume or order a pod."""
        if type(minutes) is not int or not 15 <= minutes <= 480:
            raise GPUError('Verlängerung ungültig (15–480 Minuten).')
        cap = finite_positive(max_usd_hour)
        self.guard()
        with self.locked():
            data = self.read()
            if (data.get('state') != 'running' or self.clock() >= data.get('deadline', 0)):
                raise GPUError('Dieser Pod ist abgelaufen oder wird bereits gestoppt. Keine Verlängerung ausgeführt.')
            if (expected_deadline != data['deadline'] or expected_pod_id != data.get('pod_id')
                    or cap != data['max_usd_hour']):
                raise GPUError('Pod, Abschaltzeit oder Preislimit haben sich geändert. Status neu laden.')
            deadline = data['deadline'] + minutes * 60
            if deadline > self.clock() + 480 * 60:
                raise GPUError('Maximal acht Stunden Restlaufzeit. Bitte eine kürzere Verlängerung wählen.')
            pod = self._owned(data)
            if pod.get('desiredStatus') != 'RUNNING':
                raise GPUError('Der Anbieter bestätigt keinen laufenden Pod. Keine Wiederaufnahme ausgeführt.')
            rates = [finite_positive(pod[x]) for x in ('adjustedCostPerHr', 'costPerHr') if pod.get(x)]
            if not rates or max(rates) > cap:
                raise GPUError('Aktueller Anbieterpreis unklar oder über dem bestehenden Limit. Nicht verlängert.')
            # Recheck after the provider read: the original deadline may have
            # elapsed meanwhile. The lock also fences the reaper's stop intent.
            if self.clock() >= data['deadline']:
                raise GPUError('Abschaltzeit inzwischen erreicht. Keine Verlängerung ausgeführt.')
            data['deadline'] = deadline
            data['actual_usd_hour'] = max(rates)
            self.save(data)
            return dict(state=data['state'], pod_id=data['pod_id'], deadline=deadline,
                        added_minutes=minutes, estimated_additional_usd=round(cap * minutes / 60, 2))

    def stop(self, delete=False, expected_name=None, due_only=False):
        with self.locked():
            data = self.read()
            if not data or data['state'] == 'deleted':
                return dict(state='deleted' if delete else 'idle')
            if expected_name is not None and data['name'] != expected_name:
                return dict(state='unchanged')
            if due_only and self.clock() < data['deadline'] and data['state'] != 'stop_requested':
                return dict(state='unchanged')
            pod = self._owned(data)
            if not delete and pod.get('desiredStatus') == 'EXITED':
                data['state'] = 'stopped'
                self.save(data)
                return dict(state='stopped')
            data['state'] = 'delete_requested' if delete else 'stop_requested'
            self.save(data)
            self.provider.call('DELETE' if delete else 'POST', 'pods/' + data['pod_id'] + ('' if delete else '/stop'))
            if delete:
                data['state'] = 'deleted'
                data.pop('api_key', None)
                self.save(data)
        return dict(state=data['state'])

    def reap(self):
        # Reconcile ambiguous creation without ordering anything. A price failure
        # journals stop intent; this explicit maintenance command dispatches it.
        with self.locked():
            data = self.read()
            reconcile = data and data.get('state') in ('starting', 'unknown')
        if reconcile:
            self.status()
        with self.locked():
            data = self.read()
            due = data and data.get('state') not in ('stopped', 'deleted') and (self.clock() >= data['deadline'] or data['state'] == 'stop_requested')
        if due:
            return self.stop(expected_name=data['name'], due_only=True)
        return dict(state='unchanged')

    def ide_config(self):
        status = self.status()
        if not status.get('ready'):
            raise GPUError('Das Modell ist noch nicht bereit. Download/Start kann mehrere Minuten dauern.')
        with self.locked():
            data = self.read()
            return {'$schema': 'https://opencode.ai/config.json', 'model': 'runpod/coding',
                    'enabled_providers': ['runpod'], 'autoupdate': False, 'share': 'disabled', 'permission': 'ask',
                    'provider': {'runpod': {'npm': '@ai-sdk/openai-compatible', 'name': 'RunPod Coding',
                        'options': {'baseURL': self.endpoint(data), 'apiKey': data['api_key']},
                        'models': {'coding': {'name': PRESETS[data['preset']]['label'],
                            'limit': {'context': PRESETS[data['preset']]['context'], 'output': 8192}}}}}}

    def chat_history(self):
        with self.locked():
            path = self.state / 'chat.json'
            return json.loads(path.read_text()) if path.exists() else []

    def chat(self, messages):
        if (not isinstance(messages, list) or not 1 <= len(messages) <= 30
            or any(not isinstance(m, dict) or m.get('role') not in ('user', 'assistant')
                   or not isinstance(m.get('content'), str) or len(m['content']) > 16000 for m in messages)):
            raise GPUError('Ungültiger Chatverlauf (maximal 30 Nachrichten).')
        config = self.ide_config()['provider']['runpod']['options']
        result = request(config['baseURL'] + '/chat/completions', 'POST',
                         {'model': 'coding', 'messages': messages, 'max_tokens': 4096, 'temperature': 0.7},
                         config['apiKey'], timeout=180)
        try:
            answer = result['choices'][0]['message']['content'] or ''
            if not isinstance(answer, str):
                raise TypeError('No text')
            with self.locked():
                private_json(self.state / 'chat.json', (messages + [{'role': 'assistant', 'content': answer}])[-10:])
            return {'answer': answer}
        except (KeyError, TypeError, IndexError):
            raise GPUError('Keine bestätigte Modellantwort erhalten; nicht automatisch erneut gesendet.') from None


def main():
    parser = argparse.ArgumentParser(description='RunPod Coding GPU: gemeinsame Steuerung für CLI und Cuntrol')
    parser.add_argument('--state', type=Path, default=STATE)
    sub = parser.add_subparsers(dest='command', required=True)
    quote = sub.add_parser('quote'); quote.add_argument('--preset', choices=PRESETS, default='efficient')
    quote.add_argument('--minutes', type=int, default=60)
    up = sub.add_parser('up'); up.add_argument('--preset', choices=PRESETS, default='efficient')
    up.add_argument('--minutes', type=int, default=60); up.add_argument('--max-usd-hour', required=True, type=float)
    start = sub.add_parser('start'); start.add_argument('--quote', required=True)
    start.add_argument('--max-usd-hour', required=True, type=float)
    extend = sub.add_parser('extend')
    extend.add_argument('--minutes', type=int, default=30)
    extend.add_argument('--max-usd-hour', required=True, type=float)
    sub.add_parser('status'); sub.add_parser('stop'); sub.add_parser('reap')
    delete = sub.add_parser('delete'); delete.add_argument('--confirm-delete', action='store_true', required=True)
    ide = sub.add_parser('ide'); ide.add_argument('--directory', type=Path, default=Path.cwd())
    args = parser.parse_args()
    gpu = CodingGPU(args.state)
    try:
        if args.command == 'quote':
            result = gpu.quote(args.preset, args.minutes)
        elif args.command == 'up':
            quote = gpu.quote(args.preset, args.minutes)
            result = gpu.start(quote['id'], args.max_usd_hour)
        elif args.command == 'start':
            result = gpu.start(args.quote, args.max_usd_hour)
        elif args.command == 'extend':
            status = gpu.status()
            result = gpu.extend(args.minutes, args.max_usd_hour, status.get('deadline'), status.get('pod_id'))
        elif args.command == 'stop':
            result = gpu.stop()
        elif args.command == 'delete':
            result = gpu.stop(delete=True)
        elif args.command == 'reap':
            result = gpu.reap()
        elif args.command == 'ide':
            # Private profile config; no provider key in argv/stdout/browser.
            config = gpu.ide_config()
            from .coding_ide import run_cli
            return run_cli(gpu.state, config, args.directory)
        else:
            result = gpu.status()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (GPUError, OSError, KeyError) as exc:
        print(json.dumps({'error': str(exc) if isinstance(exc, GPUError) else 'Lokaler Zustand nicht lesbar.'}, ensure_ascii=False))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
