"""Find opencode servers that are already running for this owner.

Failover should use the capacity that actually exists, not a list of profiles
that might work. An opencode server keeps no port file and no registry, so the
owner's own processes are the evidence: their listening loopback sockets, and
the profile in their environment.

Reusing a running instance is not only cheaper, it avoids a real hazard. Two
servers started against one profile write the same SQLite database. When the
owner already has an interactive session open on a profile, Cuntrol must attach
to it rather than start a rival beside it.

Only this user's own processes are inspected, and only two environment values
are read. A password-protected instance that Cuntrol did not start is reported
as locked and left alone; its credential is never taken from another process.
"""
import glob
import json
import os
import re
import socket
import urllib.error
import urllib.request

PROBE_TIMEOUT_SECONDS = 3
MAX_CANDIDATES = 64
LOOPBACK_V4 = '0100007F'
ANY_V4 = '00000000'
LOOPBACK_V6 = '00000000000000000000000001000000'
ANY_V6 = '00000000000000000000000000000000'
LISTEN = '0A'
EXECUTABLE = re.compile(r'(^|/)opencode(\s|$)')


def _local(address):
    """Accept loopback and wildcard binds; both answer on 127.0.0.1."""
    return address in (LOOPBACK_V4, ANY_V4, LOOPBACK_V6, ANY_V6) or address.endswith(LOOPBACK_V4)


def listening_sockets():
    """Map socket inode to port for this user's listening local sockets."""
    result = {}
    for path in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            lines = open(path).read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) < 10 or fields[3] != LISTEN:
                continue
            address, _, port = fields[1].rpartition(':')
            try:
                if int(fields[7]) != os.getuid() or not _local(address):
                    continue
                result[int(fields[9])] = int(port, 16)
            except ValueError:
                continue
    return result


def _environment(pid, wanted=('XDG_DATA_HOME', 'HOME')):
    """Read only the two values that identify a profile."""
    try:
        with open(f'/proc/{pid}/environ', 'rb') as handle:
            raw = handle.read(256 * 1024)
    except OSError:
        return {}
    found = {}
    for entry in raw.split(b'\0'):
        name, _, value = entry.decode('utf-8', 'replace').partition('=')
        if name in wanted:
            found[name] = value
    return found


def processes():
    """Every opencode process of this owner that listens locally."""
    sockets = listening_sockets()
    if not sockets:
        return []
    found = {}
    for entry in glob.glob('/proc/[0-9]*'):
        pid = int(entry.rsplit('/', 1)[1])
        try:
            command = open(f'{entry}/cmdline', 'rb').read().decode('utf-8', 'replace').replace('\0', ' ').strip()
        except OSError:
            continue
        if not command or not EXECUTABLE.search(command.split(' ')[0]):
            continue
        for descriptor in glob.glob(f'{entry}/fd/*'):
            try:
                target = os.readlink(descriptor)
            except OSError:
                continue
            if not target.startswith('socket:['):
                continue
            try:
                inode = int(target[8:-1])
            except ValueError:
                continue
            port = sockets.get(inode)
            if port is None or (pid, port) in found:
                continue
            environment = _environment(pid)
            found[(pid, port)] = dict(pid=pid, port=port,
                                      profile=environment.get('XDG_DATA_HOME') or '',
                                      home=environment.get('HOME') or '',
                                      command=command[:200])
            if len(found) >= MAX_CANDIDATES:
                return list(found.values())
    return list(found.values())


def _get(port, route, authorization=None, timeout=PROBE_TIMEOUT_SECONDS):
    request = urllib.request.Request(f'http://127.0.0.1:{port}{route}')
    if authorization:
        request.add_header('Authorization', authorization)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(2 * 1024 * 1024) or b'null')


def inspect(port, authorization=None):
    """Ask a candidate what it is, without sending any work.

    A port being open proves nothing. Only an opencode health answer, its own
    reported paths and its provider list make an instance usable.
    """
    result = dict(port=port, reachable=False, locked=False, healthy=False,
                  version=None, directory=None, providers=[], sessions=None)
    try:
        health = _get(port, '/global/health', authorization)
    except urllib.error.HTTPError as exc:
        result['reachable'] = True
        result['locked'] = exc.code in (401, 403)
        return result
    except (urllib.error.URLError, OSError, socket.timeout, ValueError):
        return result
    result['reachable'] = True
    if not isinstance(health, dict) or health.get('healthy') is not True:
        return result
    result.update(healthy=True, version=str(health.get('version') or '')[:40])
    try:
        paths = _get(port, '/path', authorization)
        if isinstance(paths, dict):
            result['directory'] = paths.get('directory') or paths.get('worktree')
        providers = _get(port, '/config/providers', authorization)
        if isinstance(providers, dict):
            result['providers'] = sorted(item['id'] for item in providers.get('providers', [])
                                         if isinstance(item, dict) and isinstance(item.get('id'), str))
        status = _get(port, '/session/status', authorization)
        if isinstance(status, dict):
            result['sessions'] = sum(1 for value in status.values()
                                     if isinstance(value, dict) and value.get('type') == 'busy')
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, socket.timeout, ValueError):
        # Health already answered; a partial read only limits what we can match on.
        pass
    return result


def scan(known=None):
    """Return every reachable opencode instance of this owner.

    `known` maps a port to an authorization header for instances Cuntrol
    started itself, so its own password-protected lanes are inspected too.
    """
    known = known or {}
    instances = []
    for candidate in processes():
        details = inspect(candidate['port'], known.get(candidate['port']))
        instances.append(dict(candidate, **details))
    instances.sort(key=lambda item: item['port'])
    return instances


def match(instances, profile):
    """The usable instance already serving one profile, if there is one.

    Directory is deliberately not part of the match: a session names its own
    directory, so one server serves any target. The profile decides, because
    that is what a second process would collide on.
    """
    profile = os.path.abspath(os.path.expanduser(profile)) if profile else None
    if not profile:
        return None
    for instance in instances:
        if not instance.get('healthy') or instance.get('locked'):
            continue
        if instance.get('profile') and os.path.abspath(instance['profile']) == profile:
            return instance
    return None
