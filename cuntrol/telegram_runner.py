"""Headless Claude Code profile for Cuntrol group answers.

One request is one `claude -p` run with no session, no MCP servers and no user
or project settings. The read-only profile has no tools at all; the local code
profile may only read and edit files in the collaborator checkout (no shell,
no network tools). The run executes as a transient unit of the user manager so
it uses the normal Claude login even when the worker is a hardened system
service whose home directory is read-only.
"""
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

VERSION = re.compile(r'^\d+\.\d+\.\d+ \(Claude Code\)$')
DEFAULT_BINARY = 'claude'
DEFAULT_MODEL = 'sonnet'
MODEL = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,63}$')
MAX_OUTPUT = 2 * 1024 * 1024
LOCAL_CODE_TOOLS = 'Read,Edit,Write,Glob,Grep'
SECRET = re.compile(
    r'\b\d{6,}:[A-Za-z0-9_-]{20,}\b|\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]{15,}'
    r'|-----BEGIN (?:[A-Z ]*PRIVATE KEY|OPENSSH PRIVATE KEY)-----'
    r'|\b(?:password|api[_ -]?key|access[_ -]?token|secret)\s*[:=]\s*\S+', re.I)


def resolve_binary(binary=None):
    binary = str(binary or DEFAULT_BINARY)
    found = binary if os.sep in binary else shutil.which(binary)
    if not found:
        raise ValueError('Claude Code is not installed for the Cuntrol group worker.')
    # Keep the stable launcher path: a resolved release path disappears on update.
    path = Path(found)
    if not path.exists() or not os.access(path, os.X_OK):
        raise ValueError('Claude Code is not installed for the Cuntrol group worker.')
    return path


def command(binary, repo, read_only=True, model=None, runner=subprocess.run):
    binary = resolve_binary(binary)
    repo = Path(repo).resolve(strict=True)
    model = model or DEFAULT_MODEL
    if not MODEL.fullmatch(model):
        raise ValueError('Invalid Claude model name.')
    version = runner([str(binary), '--version'], capture_output=True, text=True, timeout=20)
    if version.returncode or not VERSION.fullmatch(version.stdout.strip()):
        raise ValueError('Cuntrol group worker needs a working Claude Code CLI.')
    common = runner(['git', '-C', str(repo), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                    capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    common = Path(common).resolve(strict=True)
    if common.name != '.git':
        raise ValueError('Cuntrol group worker needs the isolated team-insights checkout.')
    if not read_only and repo.name != 'enchant-naima-telegram':
        raise ValueError('Local group coding is limited to the Enchant collaborator checkout.')
    args = [str(binary), '-p', '--output-format', 'json', '--no-session-persistence',
            '--strict-mcp-config', '--setting-sources', '', '--model', model,
            '--tools', '' if read_only else LOCAL_CODE_TOOLS]
    if not read_only:
        args += ['--permission-mode', 'acceptEdits']
    return args


def _reply(output, returncode):
    try:
        result = json.loads(output)
    except ValueError:
        return 'held', '', 'incomplete'
    final = result.get('result') if isinstance(result, dict) else None
    if (returncode or result.get('type') != 'result' or result.get('is_error')
            or not isinstance(final, str) or not final.strip()):
        return 'held', '', 'incomplete'
    final = final.strip()
    if SECRET.search(final):
        return 'held', '', 'sensitive_reply'
    return 'completed', final[:3500], 'completed'


def user_manager_env():
    """The worker may run as a system service for this user; reach its user manager."""
    env = dict(os.environ)
    runtime = env.get('XDG_RUNTIME_DIR') or '/run/user/' + str(os.getuid())
    env['XDG_RUNTIME_DIR'] = runtime
    env.setdefault('DBUS_SESSION_BUS_ADDRESS', 'unix:path=' + runtime + '/bus')
    return env


def execute(prompt, state, binary, repo, timeout=600, read_only=True, model=None, runner=subprocess.run):
    """Return (status, reply, outcome). `state` is kept for the runner contract."""
    if not isinstance(prompt, str) or not prompt or len(prompt.encode()) > 16384 or SECRET.search(prompt):
        return 'held', '', 'invalid_or_sensitive_request'
    try:
        args = command(binary, repo, read_only=read_only, model=model, runner=runner)
    except (ValueError, OSError, subprocess.SubprocessError):
        return 'held', '', 'model_unavailable'
    repo = Path(repo).resolve(strict=True)
    unit = 'cuntrol-group-run-' + uuid.uuid4().hex[:20]
    wrapped = ['systemd-run', '--user', '--wait', '--pipe', '--collect', '--quiet', '--unit=' + unit,
               '--property=WorkingDirectory=' + str(repo),
               '--property=RuntimeMaxSec=' + str(int(timeout)), '--', *args]
    env = user_manager_env()
    try:
        done = runner(wrapped, input=prompt.encode(), capture_output=True, timeout=timeout + 30, env=env)
    except subprocess.TimeoutExpired:
        try:
            runner(['systemctl', '--user', 'stop', unit], capture_output=True, timeout=20, env=env)
        except (OSError, subprocess.SubprocessError):
            pass
        return 'held', '', 'timeout'
    except OSError:
        return 'held', '', 'model_unavailable'
    if len(done.stdout) > MAX_OUTPUT:
        return 'held', '', 'output_limit'
    return _reply(done.stdout.decode('utf-8', 'replace'), done.returncode)
