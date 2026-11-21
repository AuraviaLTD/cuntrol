"""Isolated OpenCode profile using only the owner's current coding GPU."""
import json
import os
from pathlib import Path
import secrets
import queue
import subprocess
import threading

from .coding_gpu import GPUError, private_json
from .opencode_runner import OpencodeLane, executable, LISTENING
from .proxy import LaneOrigin


def capacity():
    try:
        data = json.loads((Path.home() / '.local/state/codex-capacity/status.json').read_text())
    except (OSError, ValueError):
        raise GPUError('Kapazitätsstatus fehlt; IDE wurde noch nicht gestartet.') from None
    if data.get('level') != 'green':
        raise GPUError('Lokaler Kapazitätswächter erlaubt gerade keinen weiteren IDE-Prozess.')


def profile_environment(state, config):
    root = state / 'opencode'
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Never inherit global plugins, auth.json or another account's settings.
    config_path = root / 'coding.json'
    private_json(config_path, config)
    environment = dict(os.environ)
    for key in list(environment):
        if key.startswith(('OPENCODE_', 'ANTHROPIC_', 'OPENAI_', 'RUNPOD_', 'KIMI_', 'MOONSHOT_')):
            environment.pop(key)
    environment.update(XDG_DATA_HOME=str(root / 'data'), XDG_CONFIG_HOME=str(root / 'config'),
                       XDG_CACHE_HOME=str(root / 'cache'), XDG_STATE_HOME=str(root / 'state'),
                       OPENCODE_CONFIG=str(config_path), OPENCODE_DISABLE_PROJECT_CONFIG='true')
    return environment


class CodingLane(OpencodeLane):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lock = threading.RLock()

    def _await_port(self):
        observed = queue.Queue()
        def drain():
            found = False
            try:
                for line in self.process.stdout:
                    match = LISTENING.search(line)
                    if match and not found:
                        observed.put(int(match.group(2)))
                        found = True
            finally:
                if not found:
                    observed.put(None)
        threading.Thread(target=drain, daemon=True).start()
        try:
            port = observed.get(timeout=45)
        except queue.Empty:
            port = None
        if port is None:
            self.stop()
            raise GPUError('OpenCode hat innerhalb von 45 Sekunden keinen Endpunkt bestätigt.')
        return port


class CodingIDE:
    def __init__(self, gpu, session, port=18946):
        self.gpu, self.session, self.port = gpu, session, port
        self.lane = self.origin = None
        self.lock = threading.Lock()
        self.directory = None

    def open(self, directory):
        directory = Path(directory).expanduser().resolve()
        root = Path.home() / 'git'
        if not directory.is_dir() or not directory.is_relative_to(root):
            raise GPUError('Bitte ein bestehendes Projekt unter ~/git wählen.')
        with self.lock:
            config = self.gpu.ide_config()
            binding = config['provider']['runpod']['options']['baseURL']
            if self.lane and self.lane.running():
                if self.binding != binding:
                    raise GPUError('Diese IDE ist noch mit dem vorigen Pod verbunden. Zuerst IDE schließen.')
                if self.directory != directory:
                    raise GPUError('Die Coding-IDE verwendet bereits ein anderes Projekt. Zuerst IDE schließen.')
                return {'url': self.origin.origin()}
            capacity()
            environment = profile_environment(self.gpu.state, config)
            profile = self.gpu.state / 'opencode/data'
            profile.mkdir(mode=0o700, parents=True, exist_ok=True)
            def spawn(args, **kwargs):
                password = kwargs['env']['OPENCODE_SERVER_PASSWORD']
                kwargs['env'] = dict(environment, OPENCODE_SERVER_PASSWORD=password)
                return subprocess.Popen(args, **kwargs)
            self.lane = CodingLane(dict(id='coding-gpu', profile=str(profile), directory=str(directory)), spawn=spawn)
            # Reserve protected proxy first, so a port collision never leaves an orphan IDE.
            try:
                self.origin = LaneOrigin(self.lane, self.session, port=self.port)
                self.lane.start()
                self.origin.start()
                self.directory = directory
                self.binding = binding
            except Exception:
                self.lane.stop()
                if self.origin:
                    self.origin.server.server_close()
                self.origin = self.lane = None
                raise GPUError('Coding-IDE konnte nicht gestartet werden. Keine weitere GPU wurde bestellt.') from None
            return {'url': self.origin.origin()}

    def close(self):
        with self.lock:
            if self.origin:
                self.origin.close()
            if self.lane:
                self.lane.stop()
            self.origin = self.lane = None
            self.directory = None
        return {'state': 'closed'}


def run_cli(state, config, directory):
    capacity()
    environment = profile_environment(state, config)
    password = secrets.token_urlsafe(32)
    private_json(state / 'opencode/browser-login.json', {'username': 'opencode', 'password': password})
    print('IDE: http://127.0.0.1:18947 — Browser-Zugang ausschließlich in ' + str(state / 'opencode/browser-login.json'))
    print('Strg+C schließt die IDE. GPU separat mit coding-gpu stop stoppen.')
    return subprocess.call([executable(), 'web', '--hostname', '127.0.0.1', '--port', '18947'],
                           cwd=directory, env=dict(environment, OPENCODE_SERVER_PASSWORD=password))
