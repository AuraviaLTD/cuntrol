"""Owner controls for the existing usage watchdog; never execute a provider call.

The collector lock serializes confirmation, profile registration and account
activation with the watchdog's own work. A confirmation is for one account, one
credit and one short interval. Authentication material stays in private files
and is never returned over HTTP.

Account activation moves the live Codex runtime from one registered login to
another. It is a file change *plus* the owner's configured activation command,
because a running Codex process keeps its login in memory: only a restarted
runtime really works for the new account. The outgoing login is written back
to its own private cache first, so a token the runtime refreshed is never lost.
The step is journalled in the control file and resumed after a crash.
"""
import base64
import contextlib
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import uuid


def timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def atomic(path, value):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
    try:
        with os.fdopen(fd, 'w') as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(value, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def private_json(path, max_bytes=1024 * 1024):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > max_bytes:
            raise ValueError('Das Profil muss eine private Datei dieses Benutzers sein (0600).')
        return json.load(f)


def identity(auth):
    tokens = auth.get('tokens', {})
    account = tokens.get('account_id')
    try:
        payload = tokens['access_token'].split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        bound = claims['https://api.openai.com/auth']['chatgpt_account_id']
    except (ValueError, KeyError, IndexError, TypeError):
        raise ValueError('Das Profil enthält keine prüfbare Codex-Anmeldung.') from None
    if not account or bound != account:
        raise ValueError('Die Kontoidentität des Profils stimmt nicht überein.')
    return account


def binding(config, account):
    return hmac.new(config['identity_salt'].encode(), account.encode(), hashlib.sha256).hexdigest()


def same_path(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, TypeError, ValueError):
        return False


def codex_minimum(item, now, max_age=120):
    """Lowest observed `codex` remaining percent of one fresh snapshot item, else None."""
    provider = (item or {}).get('provider_snapshot') or {}
    try:
        if item.get('identity_state') != 'observed' or provider.get('state') != 'observed':
            return None
        age = (now - timestamp(provider['observed_at'])).total_seconds()
        buckets = [b for b in provider['buckets'] if b['limit_id'] == 'codex']
        if not 0 <= age <= max_age or not buckets or any(b.get('state') != 'observed' for b in buckets):
            return None
        values = [b['remaining_percent'] for b in buckets]
        if not all(type(v) in (int, float) and 0 <= v <= 100 for v in values):
            return None
        return min(values)
    except (TypeError, KeyError, ValueError, AttributeError):
        return None


# Journal states of one activation. `swapping` and `activating` are unfinished
# and resumed under the lock; `active` and `failed` are final.
UNFINISHED = ('swapping', 'activating')


class UsageControl:
    def __init__(self, config):
        self.path = Path(config['control_config']) if config.get('control_config') else None
        self.snapshot_path = Path(config['snapshot']) if config.get('snapshot') else None
        self.runtime_home = Path(config['runtime_codex_home']) if config.get('runtime_codex_home') else None
        command = config.get('activation_command')
        self.activation_command = (list(command) if isinstance(command, list) and command
                                   and all(isinstance(part, str) and part for part in command) else None)
        timeout = config.get('activation_timeout_seconds', 120)
        self.activation_timeout = max(5, min(600, timeout)) if type(timeout) in (int, float) else 120
        self.auto_switch = config.get('auto_switch') is True
        minimum = config.get('switch_min_percent', 10)
        self.switch_min_percent = minimum if type(minimum) in (int, float) and 1 <= minimum <= 100 else 10
        # Set by the server: returns a reason while a Codex turn may still be
        # running, None when the runtime may be restarted.
        self.guard = None

    def switch_blocker(self):
        if self.path is None:
            return 'Die lokale Kontensteuerung ist noch nicht angebunden.'
        if self.runtime_home is None:
            return 'Der Ordner der laufenden Codex-Runtime (runtime_codex_home) ist nicht eingerichtet.'
        if self.activation_command is None:
            return ('Kein Aktivierungsbefehl eingerichtet. Ohne Neustart arbeitet die Runtime weiter mit dem '
                    'alten Konto, deshalb wird kein Wechsel nur in Dateien vorgetäuscht.')
        return None

    @contextlib.contextmanager
    def locked(self):
        if self.path is None:
            raise ValueError('Die lokale Kontensteuerung ist noch nicht angebunden.')
        lock = self.path.parent / 'collector.lock'
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'a') as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError('Die Kontenprüfung läuft gerade. Bitte kurz warten.') from None
            yield private_json(self.path)

    def snapshot(self):
        if self.path is None:
            return {'enabled': False}
        try:
            config = private_json(self.path)
            active = self.active_ref(config)
            profiles = [{'ref': p['ref'], 'registered': True, 'active': p['ref'] == active} for p in config['accounts']]
            blocker = self.switch_blocker()
            journal = config.get('activation') or {}
            activation = {k: journal.get(k) for k in ('state', 'from_ref', 'to_ref', 'origin', 'started_at',
                                                       'completed_at', 'reason')} if journal else None
            return dict(enabled=True, profiles=profiles, trigger_remaining_percent=1,
                        reset_confirmation='one_credit_per_confirmation', active_ref=active,
                        activation=activation, auto_switch=self.auto_switch and not blocker,
                        switch_min_percent=self.switch_min_percent,
                        switch_ready=blocker is None, switch_reason=blocker or '')
        except (OSError, ValueError, KeyError, TypeError):
            return dict(enabled=True, state='unavailable', profiles=[], switch_ready=False)

    def submit(self, body):
        action = body.get('action')
        try:
            action_id = str(uuid.UUID(body.get('action_id', '')))
        except (ValueError, TypeError, AttributeError):
            raise ValueError('Eine gültige Vorgangs-ID fehlt.') from None
        if action not in ('confirm_reset', 'add_profile', 'activate'):
            raise ValueError('Diese Kontenaktion ist noch nicht verfügbar.')
        with self.locked() as config:
            if action == 'add_profile':
                return self.add_profile(config, body, action_id)
            if action == 'activate':
                return self.activate(config, body.get('ref'), action_id, 'owner')
            return self.confirm_reset(config, body, action_id)

    def add_profile(self, config, body, action_id):
        ref, home = body.get('ref'), body.get('codex_home')
        if not isinstance(ref, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}', ref):
            raise ValueError('Bitte einen Profilnamen aus Buchstaben, Zahlen, Punkt oder Bindestrich verwenden.')
        if not isinstance(home, str) or not Path(home).is_absolute():
            raise ValueError('Bitte den vollständigen Ordner eines bereits angemeldeten Codex-Profils angeben.')
        existing = next((p for p in config['accounts'] if p['ref'] == ref), None)
        if existing:
            if existing.get('registration_id') == action_id and existing.get('registration_source') == home:
                return dict(ok=True, state='registered', ref=ref)
            raise ValueError('Dieser Profilname ist bereits vergeben.')
        source = Path(home)
        if source.is_symlink() or source.stat().st_uid != os.getuid():
            raise ValueError('Der Profilordner muss diesem Benutzer gehören.')
        auth = private_json(source / 'auth.json')
        account = identity(auth)
        for p in config['accounts']:
            try:
                same = identity(private_json(Path(p['codex_home']) / 'auth.json')) == account
            except (OSError, ValueError):
                continue
            if same:
                raise ValueError('Dieses Konto ist bereits eingebunden. Ein anderes Profil desselben Kontos erhält kein zusätzliches Kontingent.')
        # Preserve this login independently from the runtime cache that switches.
        destination = self.path.parent / 'accounts' / ref
        destination.mkdir(parents=True, exist_ok=True, mode=0o700)
        metadata = destination.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise ValueError('Der gespeicherte Profilordner ist nicht privat.')
        os.chmod(destination.parent, 0o700)
        manifest = dict(action_id=action_id, source=home, ref=ref,
                        account_binding=binding(config, account))
        intent = destination / 'registration.json'
        if intent.exists():
            if private_json(intent) != manifest:
                raise ValueError('Dieser Profilordner gehört zu einem anderen Registrierungsvorgang.')
        elif any(destination.iterdir()):
            raise ValueError('Der Profilordner enthält bereits eine andere Anmeldung.')
        else:
            atomic(intent, manifest)
        atomic(destination / 'auth.json', auth)
        config['accounts'].append(dict(ref=ref, codex_home=str(destination), registration_id=action_id, registration_source=home))
        config['accounts_expected'] = max(config.get('accounts_expected', 0), len(config['accounts']))
        atomic(self.path, config)
        return dict(ok=True, state='registered', ref=ref)

    def confirm_reset(self, config, body, action_id):
        if body.get('confirm_one_credit') is not True:
            raise ValueError('Die Bestätigung für genau einen Reset-Credit fehlt.')
        ref, expected = body.get('runtime_ref'), body.get('account_ref')
        previous = config.get('reset_authorization') or {}
        if previous.get('confirmation_id') == action_id:
            if previous.get('runtime_ref') != ref or previous.get('account_ref') != expected:
                raise ValueError('Diese Vorgangs-ID gehört zu einer anderen Bestätigung.')
            return dict(ok=True, state='confirmed', action_id=action_id)
        now = datetime.now(timezone.utc)
        if previous.get('explicit_confirmation') is True and timestamp(previous['expires_at']) > now:
            raise ValueError('Eine Reset-Bestätigung wird bereits verarbeitet. Es wird keine zweite angelegt.')
        profile = next((p for p in config['accounts'] if p['ref'] == ref), None)
        if not profile:
            raise ValueError('Dieses Profil ist nicht eingebunden.')
        account = identity(private_json(Path(profile['codex_home']) / 'auth.json'))
        expected_binding = binding(config, account)
        snapshot = private_json(self.snapshot_path, max_bytes=8 * 1024 * 1024)
        item = next((a for a in snapshot.get('accounts', []) if a.get('runtime_ref') == ref and a.get('account_ref') == expected), None)
        provider = (item or {}).get('provider_snapshot', {})
        try:
            age = (now - timestamp(provider['observed_at'])).total_seconds()
            buckets = [b for b in provider['buckets'] if b['limit_id'] == 'codex']
            values = [b['remaining_percent'] for b in buckets]
            valid = (item.get('identity_state') == 'observed' and item.get('account_binding') == expected_binding
                     and provider.get('state') == 'observed' and provider.get('reset_credits', {}).get('state') == 'observed'
                     and 0 <= age <= 120 and buckets
                     and all(b.get('state') == 'observed' and timestamp(b['resets_at']) > now for b in buckets)
                     and all(type(v) in (int, float) and 0 <= v <= 100 for v in values)
                     and min(values) <= 1 and type(provider['reset_credits']['available_count']) is int
                     and provider['reset_credits']['available_count'] > 0)
        except (TypeError, KeyError, ValueError):
            valid = False
        if not valid:
            raise ValueError('Reset derzeit nicht möglich: benötigt aktuelle Werte, höchstens 1 % Rest und einen verfügbaren Credit.')
        config['reset_authorization'] = dict(confirmation_id=action_id, explicit_confirmation=True, credit_count=1,
            confirmed_at=now.isoformat(), starts_at=now.isoformat(), expires_at=(now + timedelta(minutes=5)).isoformat(),
            runtime_ref=ref, account_id=account, account_ref=expected, remaining_percent_lte=1, limit_id='codex')
        config['mode'] = 'reset-first'
        atomic(self.path, config)
        return dict(ok=True, state='confirmed', action_id=action_id)

    # ---- account activation ------------------------------------------------

    def _identity_at(self, home):
        try:
            return identity(private_json(Path(home) / 'auth.json'))
        except (OSError, ValueError):
            return None

    def active_ref(self, config):
        """The registered profile the runtime currently works for, if provable."""
        if self.runtime_home is None:
            return None
        # The login file decides, not a remembered name: an owner who logs the
        # runtime in by hand is followed, not overruled.
        account = self._identity_at(self.runtime_home)
        if not account:
            return None
        for profile in config.get('accounts', []):
            if not same_path(profile.get('codex_home'), self.runtime_home) and \
                    self._identity_at(profile.get('codex_home')) == account:
                return profile['ref']
        profile = next((p for p in config.get('accounts', []) if same_path(p.get('codex_home'), self.runtime_home)), None)
        return profile['ref'] if profile else None

    def lane_account(self):
        """What the Codex lane needs: whose quota applies and whether a switch is open.

        Read without the lock; the control file is replaced atomically.
        """
        if self.path is None or self.runtime_home is None:
            return None
        try:
            config = private_json(self.path)
        except (OSError, ValueError):
            return None
        journal = config.get('activation') or {}
        if journal.get('state') in UNFINISHED:
            return dict(runtime_ref=journal.get('to_ref'), state='switching',
                        reason=f"Kontowechsel zu {journal.get('to_ref')} läuft.")
        if journal.get('state') == 'failed' and journal.get('swapped'):
            return dict(runtime_ref=journal.get('to_ref'), state='failed',
                        reason=journal.get('reason') or 'Der letzte Kontowechsel wurde nicht abgeschlossen.')
        return dict(runtime_ref=self.active_ref(config), state='active', reason='')

    def _detach_runtime(self, config):
        """Give every profile that still points at the live runtime its own cache.

        The first profile is usually the runtime directory itself. Once the
        runtime switches, that directory holds another account's login, so the
        original login must already live in a cache of its own.
        """
        changed = False
        for profile in config['accounts']:
            if not same_path(profile.get('codex_home'), self.runtime_home):
                continue
            auth = private_json(self.runtime_home / 'auth.json')
            account = identity(auth)
            destination = self.path.parent / 'accounts' / profile['ref']
            destination.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(destination.parent, 0o700)
            metadata = destination.lstat()
            if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
                raise ValueError('Der gespeicherte Profilordner ist nicht privat.')
            saved = self._identity_at(destination)
            if saved not in (None, account):
                raise ValueError('Der Profilordner enthält bereits eine andere Anmeldung.')
            atomic(destination / 'auth.json', auth)
            profile['runtime_source'] = profile['codex_home']
            profile['codex_home'] = str(destination)
            changed = True
        if changed:
            atomic(self.path, config)

    def _preserve_outgoing(self, config):
        """Write the runtime's current login back to its own profile cache.

        A running Codex refreshes its token in place. Without this, switching
        back later would restore an outdated refresh token.
        """
        auth = private_json(self.runtime_home / 'auth.json')
        account = identity(auth)
        for profile in config['accounts']:
            home = Path(profile['codex_home'])
            if self._identity_at(home) != account:
                continue
            saved = private_json(home / 'auth.json')
            if str(auth.get('last_refresh') or '') >= str(saved.get('last_refresh') or ''):
                atomic(home / 'auth.json', auth)
            return profile['ref']
        raise ValueError('Die aktuelle Anmeldung der Runtime gehört zu keinem eingebundenen Profil. '
                         'Ohne gesicherte Kopie wird sie nicht überschrieben.')

    def candidates(self, config, exclude=None, now=None):
        """Registered profiles with fresh, sufficient quota, best first."""
        now = now or datetime.now(timezone.utc)
        try:
            snapshot = private_json(self.snapshot_path, max_bytes=8 * 1024 * 1024)
        except (OSError, ValueError, TypeError):
            return []
        items = snapshot.get('accounts', []) if isinstance(snapshot, dict) else []
        result = []
        for profile in config.get('accounts', []):
            if profile['ref'] == exclude or same_path(profile.get('codex_home'), self.runtime_home):
                continue
            account = self._identity_at(profile['codex_home'])
            if not account:
                continue
            item = next((a for a in items if isinstance(a, dict) and a.get('runtime_ref') == profile['ref']), None)
            if not item or item.get('account_binding') != binding(config, account):
                continue
            remaining = codex_minimum(item, now)
            if remaining is not None and remaining >= self.switch_min_percent:
                result.append((remaining, profile['ref']))
        return [ref for _, ref in sorted(result, key=lambda pair: (-pair[0], pair[1]))]

    def activate(self, config, ref, action_id, origin):
        if not isinstance(ref, str) or not ref:
            raise ValueError('Bitte das Zielprofil angeben.')
        blocker = self.switch_blocker()
        if blocker:
            raise ValueError(blocker)
        journal = config.get('activation') or {}
        if journal.get('action_id') == action_id:
            if journal.get('to_ref') != ref:
                raise ValueError('Diese Vorgangs-ID gehört zu einem anderen Kontowechsel.')
            if journal.get('state') in UNFINISHED:
                return self._run(config, journal)
            return self._result(journal)
        if journal.get('state') in UNFINISHED:
            raise ValueError('Ein anderer Kontowechsel ist noch nicht abgeschlossen.')
        if not any(p['ref'] == ref for p in config['accounts']):
            raise ValueError('Dieses Profil ist nicht eingebunden.')
        reason = self.guard() if self.guard else None
        if reason:
            raise ValueError(f'Kontowechsel verschoben: {reason}')
        self._detach_runtime(config)
        current = self.active_ref(config)
        retry = journal.get('state') == 'failed' and journal.get('to_ref') == ref
        if retry:
            # The file already names the target; the runtime may still work for
            # the previous account until the activation command succeeds.
            current = journal.get('from_ref')
        elif current == ref:
            raise ValueError('Dieses Konto ist bereits aktiv.')
        if ref not in self.candidates(config, exclude=None):
            raise ValueError('Wechsel derzeit nicht möglich: Das Zielkonto braucht aktuelle Werte und mindestens '
                             f'{self.switch_min_percent:g} % Rest.')
        now = datetime.now(timezone.utc).isoformat()
        journal = dict(action_id=action_id, from_ref=current, to_ref=ref, origin=origin, state='swapping',
                       started_at=now, completed_at=None, reason='', swapped=False)
        config['activation'] = journal
        atomic(self.path, config)
        return self._run(config, journal)

    def _run(self, config, journal):
        """Carry one journalled activation forward from wherever it stopped."""
        target = next((p for p in config['accounts'] if p['ref'] == journal['to_ref']), None)
        if target is None:
            return self._finish(config, journal, 'failed', 'Das Zielprofil ist nicht mehr eingebunden.')
        if journal['state'] == 'swapping':
            try:
                auth = private_json(Path(target['codex_home']) / 'auth.json')
                account = identity(auth)
                if self._identity_at(self.runtime_home) != account:
                    self._preserve_outgoing(config)
                    atomic(self.runtime_home / 'auth.json', auth)
                journal['swapped'] = True
            except ValueError as exc:
                # Nothing was replaced; the runtime keeps its current login.
                return self._finish(config, journal, 'failed', str(exc))
            journal['state'] = 'activating'
            atomic(self.path, config)
        try:
            completed = subprocess.run(self.activation_command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=self.activation_timeout, check=False)
            ok = completed.returncode == 0
            reason = '' if ok else f'Der Aktivierungsbefehl endete mit Code {completed.returncode}.'
        except subprocess.TimeoutExpired:
            ok, reason = False, 'Der Aktivierungsbefehl hat nicht rechtzeitig geantwortet.'
        except OSError:
            ok, reason = False, 'Der Aktivierungsbefehl konnte nicht gestartet werden.'
        if ok:
            config['active_ref'] = journal['to_ref']
        return self._finish(config, journal, 'active' if ok else 'failed', reason)

    def _finish(self, config, journal, state, reason):
        journal.update(state=state, reason=reason, completed_at=datetime.now(timezone.utc).isoformat())
        atomic(self.path, config)
        return self._result(journal)

    @staticmethod
    def _result(journal):
        return dict(ok=journal['state'] == 'active', state=journal['state'], action_id=journal['action_id'],
                    from_ref=journal.get('from_ref'), to_ref=journal['to_ref'], reason=journal.get('reason') or '')

    def switch_if_exhausted(self, exhausted_percent):
        """The orchestrator's automatic step: leave an exhausted account for a fresh one.

        Returns the activation result, or None when nothing was due. Never
        spends a reset credit: those stay a per-credit owner confirmation.
        Resumes an activation a crash interrupted.
        """
        if not self.auto_switch or self.switch_blocker():
            return None
        try:
            with self.locked() as config:
                journal = config.get('activation') or {}
                if journal.get('state') in UNFINISHED:
                    if self.guard and self.guard():
                        return None
                    return self._run(config, journal)
                current = self.active_ref(config)
                if current is None:
                    return None
                snapshot = private_json(self.snapshot_path, max_bytes=8 * 1024 * 1024)
                item = next((a for a in snapshot.get('accounts', [])
                             if isinstance(a, dict) and a.get('runtime_ref') == current), None)
                remaining = codex_minimum(item, datetime.now(timezone.utc))
                # Only an observed limit moves the runtime; a missing reading never does.
                if remaining is None or remaining > exhausted_percent:
                    return None
                targets = self.candidates(config, exclude=current)
                if not targets:
                    return None
                if journal.get('state') == 'failed' and journal.get('to_ref') == targets[0] and \
                        time.time() - timestamp(journal['completed_at']).timestamp() < 900:
                    # A failed activation is not retried in a tight loop.
                    return None
                action_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'cuntrol:switch:{current}:{targets[0]}:{time.time() // 900:.0f}'))
                try:
                    return self.activate(config, targets[0], action_id, 'orchestrator')
                except ValueError:
                    return None
        except (OSError, ValueError, KeyError, TypeError):
            return None
