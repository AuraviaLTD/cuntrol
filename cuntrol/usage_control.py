"""Owner controls for the existing usage watchdog; never execute a provider call.

The collector lock serializes confirmation and profile registration with actual
redemption. A confirmation is for one account, one credit and one short interval.
Authentication material stays in private files and is never returned over HTTP.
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
import tempfile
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


class UsageControl:
    def __init__(self, config):
        self.path = Path(config['control_config']) if config.get('control_config') else None
        self.snapshot_path = Path(config['snapshot']) if config.get('snapshot') else None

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
            profiles = [{'ref': p['ref'], 'registered': True} for p in config['accounts']]
            return dict(enabled=True, profiles=profiles, trigger_remaining_percent=1,
                        reset_confirmation='one_credit_per_confirmation',
                        switch_ready=False, switch_reason='Die Aktivierung in App und Worker ist noch nicht vollständig angebunden.')
        except (OSError, ValueError, KeyError, TypeError):
            return dict(enabled=True, state='unavailable', profiles=[], switch_ready=False)

    def submit(self, body):
        action = body.get('action')
        try:
            action_id = str(uuid.UUID(body.get('action_id', '')))
        except (ValueError, TypeError, AttributeError):
            raise ValueError('Eine gültige Vorgangs-ID fehlt.') from None
        if action not in ('confirm_reset', 'add_profile'):
            raise ValueError('Diese Kontenaktion ist noch nicht verfügbar.')
        with self.locked() as config:
            if action == 'add_profile':
                return self.add_profile(config, body, action_id)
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
                        account_binding=hmac.new(config['identity_salt'].encode(), account.encode(), hashlib.sha256).hexdigest())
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
        binding = hmac.new(config['identity_salt'].encode(), account.encode(), hashlib.sha256).hexdigest()
        snapshot = private_json(self.snapshot_path, max_bytes=8 * 1024 * 1024)
        item = next((a for a in snapshot.get('accounts', []) if a.get('runtime_ref') == ref and a.get('account_ref') == expected), None)
        provider = (item or {}).get('provider_snapshot', {})
        try:
            age = (now - timestamp(provider['observed_at'])).total_seconds()
            buckets = [b for b in provider['buckets'] if b['limit_id'] == 'codex']
            values = [b['remaining_percent'] for b in buckets]
            valid = (item.get('identity_state') == 'observed' and item.get('account_binding') == binding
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
