"""Private, declarative Telegram group policy drafts.

This store records desired policy and its audit history.  It never calls
Telegram and does not claim that the declared controls are runtime-enforced.
"""
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path


CAPABILITIES = (
    'read_messages', 'reply_in_group', 'proactive_messages', 'direct_messages',
    'system_commands', 'shell_commands', 'network_access', 'plugin_app_access',
    'filesystem_read', 'filesystem_write', 'external_writes', 'deployments', 'payments',
)
READONLY_GROUP_CAPABILITIES = frozenset(('read_messages', 'reply_in_group'))
ENCHANT_CODE_CAPABILITIES = frozenset(('read_messages', 'reply_in_group', 'shell_commands',
                                      'filesystem_read', 'filesystem_write'))
ENCHANT_SAAS_CAPABILITIES = ENCHANT_CODE_CAPABILITIES | frozenset((
    'proactive_messages', 'direct_messages', 'network_access', 'external_writes', 'deployments'))
FANCLAVE_CODEX_CAPABILITIES = frozenset((
    'read_messages', 'reply_in_group', 'proactive_messages', 'direct_messages',
    'shell_commands', 'network_access', 'filesystem_read', 'filesystem_write',
    'external_writes', 'deployments'))
# FanClave group conversations handed to FanClave_Owner in Paperclip (broker,
# no local shell, files or deployments). "external_writes" is the Paperclip hand-off.
FANCLAVE_OWNER_CAPABILITIES = frozenset(('read_messages', 'reply_in_group', 'external_writes'))
CAPABILITY_LABELS = {
    'read_messages': 'Gruppennachrichten lesen', 'reply_in_group': 'in der Gruppe antworten',
    'proactive_messages': 'proaktive Nachrichten', 'direct_messages': 'Direktnachrichten',
    'system_commands': 'Systembefehle', 'shell_commands': 'lokale Shell-Befehle',
    'network_access': 'Netzwerkzugriff', 'plugin_app_access': 'Plugins und Apps',
    'filesystem_read': 'Projektdateien lesen', 'filesystem_write': 'Projektdateien ändern',
    'external_writes': 'externe Änderungen', 'deployments': 'Deployments', 'payments': 'Zahlungen',
}
TRIGGERS = {'disabled', 'mention_only', 'reply_to_bot', 'all_messages'}
ROLES = {'owner', 'member', 'observer'}
USERNAME = re.compile(r'^@[A-Za-z0-9_]{5,32}$')


def _username(value, field):
    username = _text(value, field, 40, False)
    if username and not username.startswith('@'):
        username = '@' + username
    if username and not USERNAME.fullmatch(username):
        raise ValueError(f'{field} muss 5 bis 32 Buchstaben, Zahlen oder _ enthalten.')
    return username


def _text(value, field, limit, required=True):
    if not isinstance(value, str):
        raise ValueError(f'{field} muss Klartext sein.')
    value = value.strip()
    if (required and not value) or len(value) > limit or any(ord(char) < 32 and char not in '\n\t' for char in value):
        raise ValueError(f'{field} ist ungültig oder zu lang.')
    return value


def _normalize(raw, primary_owner_id=None):
    if not isinstance(raw, dict):
        raise ValueError('Der Gruppenentwurf fehlt.')
    if raw.get('privacy', 'private') != 'private':
        raise ValueError('Projektbots dürfen nur für private Telegram-Gruppen vorbereitet werden.')
    identifier = raw.get('id')
    if identifier:
        try:
            identifier = str(uuid.UUID(identifier))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError('Die Gruppen-ID ist ungültig.') from exc
    else:
        identifier = str(uuid.uuid4())
    members = raw.get('members')
    if not isinstance(members, list) or not 1 <= len(members) <= 32:
        raise ValueError('Mindestens ein und höchstens 32 Mitglieder sind erforderlich.')
    normalized_members = []
    for index, member in enumerate(members, 1):
        if not isinstance(member, dict):
            raise ValueError(f'Mitglied {index}: Name, Rolle und Telegram-Identität fehlen.')
        role = member.get('role')
        role = role.strip().lower() if isinstance(role, str) else role
        if role not in ROLES:
            raise ValueError(f'Mitglied {index}: Rolle muss Owner, Member oder Observer sein.')
        username = _username(member.get('telegram_username', ''), f'Mitglied {index}: Telegram-Benutzername')
        user_id = _text(member.get('telegram_user_id', ''), 'Telegram-Nutzer-ID', 24, False)
        if user_id and (not user_id.isdigit() or user_id.startswith('0')):
            raise ValueError('Telegram-Nutzer-IDs müssen positive Dezimalzahlen sein.')
        if user_id and primary_owner_id and int(user_id) == primary_owner_id:
            role = 'owner'
        normalized_members.append({'name': _text(member.get('name'), f'Mitglied {index}: Name', 120), 'role': role,
                                   'telegram_username': username, 'telegram_user_id': user_id})
    if not any(member['role'] == 'owner' for member in normalized_members):
        raise ValueError('Eine Telegram-Gruppe benötigt mindestens eine verantwortliche Person.')
    if (primary_owner_id and all(member['telegram_user_id'] for member in normalized_members)
            and str(primary_owner_id) not in {member['telegram_user_id'] for member in normalized_members}):
        raise ValueError('Die konfigurierte primäre Owner-Person muss Mitglied der Richtlinie bleiben.')
    usernames = [member['telegram_username'].lower() for member in normalized_members if member['telegram_username']]
    user_ids = [member['telegram_user_id'] for member in normalized_members if member['telegram_user_id']]
    if len(usernames) != len(set(usernames)) or len(user_ids) != len(set(user_ids)):
        raise ValueError('Telegram-Identitäten dürfen nicht mehrfach zugeordnet werden.')
    bot = raw.get('bot')
    if not isinstance(bot, dict):
        raise ValueError('Die Bot-Identität fehlt.')
    bot_name = _text(bot.get('name'), 'Bot-Name', 120)
    bot_username = _username(bot.get('username', ''), 'Bot-Benutzername')
    projects = raw.get('project_allowlist')
    if not isinstance(projects, list) or not 1 <= len(projects) <= 32:
        raise ValueError('Die Projektfreigabe benötigt mindestens ein Projekt.')
    projects = list(dict.fromkeys(_text(project, 'Projektname', 160) for project in projects))
    if '*' in projects:
        raise ValueError('Telegram-Gruppen benötigen konkrete Projektnamen; * ist nicht erlaubt.')
    trigger = raw.get('trigger')
    if not isinstance(trigger, dict) or trigger.get('mode') not in TRIGGERS:
        raise ValueError('Das Triggerverhalten ist ungültig.')
    respond_to_bots = trigger.get('respond_to_bots', False)
    if not isinstance(respond_to_bots, bool):
        raise ValueError('Antworten auf andere Bots müssen ausdrücklich erlaubt oder verweigert sein.')
    retention = raw.get('retention')
    if not isinstance(retention, dict) or retention.get('mode') not in ('none', 'hours'):
        raise ValueError('Die Aufbewahrung ist ungültig.')
    hours = retention.get('hours', 0)
    if not isinstance(hours, int) or isinstance(hours, bool) or hours < 0 or hours > 8760 or (retention['mode'] == 'none' and hours != 0):
        raise ValueError('Die Aufbewahrungsdauer muss zwischen 0 und 8.760 Stunden liegen.')
    raw_capabilities = raw.get('capabilities', {})
    if not isinstance(raw_capabilities, dict) or set(raw_capabilities) - set(CAPABILITIES):
        raise ValueError('Die Capability-Richtlinie enthält unbekannte Felder.')
    capabilities = {}
    for name in CAPABILITIES:
        value = raw_capabilities.get(name, False)
        if not isinstance(value, bool):
            raise ValueError('Capabilities müssen ausdrücklich erlaubt oder verweigert sein.')
        capabilities[name] = value
    return {
        'id': identifier,
        'group_key': identifier,
        'name': _text(raw.get('name'), 'Gruppenname', 160),
        'desired_state': 'draft',
        'active_state': 'unbound',
        'binding_state': 'unbound',
        'telegram_chat_id': None,
        'provider_verification': None,
        'active_profile': None,
        'active_capabilities': [],
        'provisioning': 'manual_provider_required',
        'privacy': 'private',
        'members': normalized_members,
        'bot': {'name': bot_name, 'username': bot_username},
        'project_allowlist': projects,
        'trigger': {'mode': trigger['mode'], 'respond_to_bots': respond_to_bots},
        'retention': {'mode': retention['mode'], 'hours': hours},
        'capabilities': capabilities,
        'notes': _text(raw.get('notes', ''), 'Notizen', 3000, False),
        'enforcement': 'external_required',
    }


def runtime_issues(group):
    """Exact supported profile; an unsupported declaration is never downgraded."""
    issues = []
    enabled = {key for key, value in group.get('capabilities', {}).items() if value is True}
    supported = (ENCHANT_SAAS_CAPABILITIES if group.get('project_allowlist') == ['enchant.art']
                 else FANCLAVE_CODEX_CAPABILITIES if group.get('project_allowlist') == ['FanClave']
                 else READONLY_GROUP_CAPABILITIES)
    unsupported = enabled - supported
    if unsupported:
        issues.append('Noch kein sicherer Gruppenpfad für ' +
                      ', '.join(CAPABILITY_LABELS[key] for key in sorted(unsupported)) +
                      '. Diese Rechte bleiben aus, bis ein eigener geprüfter Broker vorhanden ist.')
    if not READONLY_GROUP_CAPABILITIES <= enabled:
        issues.append('Das sichere Gruppenprofil benötigt Lesen und Antworten in der Gruppe.')
    if group.get('trigger') != {'mode': 'mention_only', 'respond_to_bots': False}:
        issues.append('Das verfügbare Gruppenprofil unterstützt nur @Erwähnungen ohne Bot-Antworten.')
    if group.get('retention') != {'mode': 'none', 'hours': 0}:
        issues.append('Das verfügbare Gruppenprofil speichert keinen Gesprächsverlauf.')
    members = group.get('members', [])
    if not 1 <= len(members) <= 32 or not any(member.get('role') == 'owner' for member in members):
        issues.append('Das Gruppenprofil benötigt eine verantwortliche Person und höchstens 32 verifizierte Mitglieder.')
    if any(member.get('role') not in ('owner', 'member') for member in members):
        issues.append('Das verfügbare Gruppenprofil unterstützt die Cuntrol-Rollen Owner und Member.')
    if len(group.get('project_allowlist', [])) != 1:
        issues.append('Das verfügbare Gruppenprofil benötigt genau ein Projekt.')
    if (not unsupported and enabled != READONLY_GROUP_CAPABILITIES
            and enabled not in (ENCHANT_CODE_CAPABILITIES, ENCHANT_SAAS_CAPABILITIES,
                                FANCLAVE_CODEX_CAPABILITIES, FANCLAVE_OWNER_CAPABILITIES)):
        issues.append('Die Auswahl passt zu keinem exakt freigegebenen Gruppenprofil.')
    if enabled == ENCHANT_CODE_CAPABILITIES and group.get('project_allowlist') != ['enchant.art']:
        issues.append('Lokale Codeänderungen sind nur im isolierten enchant.art-Checkout freigegeben.')
    if enabled == FANCLAVE_OWNER_CAPABILITIES and group.get('project_allowlist') != ['FanClave']:
        issues.append('Die Übergabe an FanClave_Owner ist nur für das Projekt FanClave freigegeben.')
    return issues


def runtime_profile(group):
    if runtime_issues(group):
        return None
    enabled = frozenset(key for key, value in group['capabilities'].items() if value)
    if enabled == FANCLAVE_CODEX_CAPABILITIES and group.get('project_allowlist') == ['FanClave']:
        return 'fanclave_codex_thread'
    if enabled == FANCLAVE_OWNER_CAPABILITIES and group.get('project_allowlist') == ['FanClave']:
        return 'fanclave_owner_brokered'
    if enabled == ENCHANT_SAAS_CAPABILITIES and group.get('project_allowlist') == ['enchant.art']:
        return 'enchant_saas_brokered'
    return 'enchant_local_code' if enabled == ENCHANT_CODE_CAPABILITIES else 'team_safe_readonly'


class TelegramGroupStore:
    def __init__(self, path, primary_owner_id=None):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.primary_owner_id = primary_owner_id
        with closing(self._db()) as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS telegram_groups(
                id TEXT PRIMARY KEY, revision INTEGER NOT NULL, body TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL);
              CREATE TABLE IF NOT EXISTS telegram_group_audit(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
                revision INTEGER NOT NULL, body TEXT NOT NULL, at REAL NOT NULL);
              CREATE TABLE IF NOT EXISTS telegram_group_trash(
                id TEXT PRIMARY KEY, revision INTEGER NOT NULL, body TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL NOT NULL);
            ''')
        os.chmod(self.path, 0o600)

    def _db(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def snapshot(self):
        with self.lock, closing(self._db()) as db:
            rows = db.execute('SELECT * FROM telegram_groups ORDER BY updated_at DESC').fetchall()
            result = []
            for row in rows:
                body = json.loads(row['body'])
                body['runtime_issues'] = runtime_issues(body)
                audit = [dict(revision=a['revision'], at=a['at']) for a in db.execute(
                    'SELECT revision,at FROM telegram_group_audit WHERE group_id=? ORDER BY seq DESC LIMIT 20',
                    (row['id'],))]
                result.append({**body, 'revision': row['revision'], 'created_at': row['created_at'],
                               'updated_at': row['updated_at'], 'audit': audit})
            return result

    def save(self, raw, expected_revision=None):
        group = _normalize(raw, self.primary_owner_id)
        with self.lock, closing(self._db()) as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT revision,created_at,body FROM telegram_groups WHERE id=?', (group['id'],)).fetchone()
            if current:
                if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision != current['revision']:
                    raise ValueError('Der Gruppenentwurf wurde inzwischen geändert. Bitte den aktuellen Stand laden.')
                revision, created = current['revision'] + 1, current['created_at']
                old = json.loads(current['body'])
                policy_fields = ('members', 'bot', 'project_allowlist', 'trigger', 'retention', 'capabilities', 'privacy')
                if all(old.get(key) == group.get(key) for key in policy_fields):
                    for key in ('active_state', 'binding_state', 'telegram_chat_id', 'provider_verification',
                                'active_profile', 'active_capabilities', 'enforcement'):
                        group[key] = old.get(key, group[key])
            else:
                if expected_revision is not None:
                    raise ValueError('Dieser Gruppenentwurf existiert nicht mehr.')
                revision = 1
                created = time.time()
            now = time.time()
            body = json.dumps(group, ensure_ascii=False, sort_keys=True)
            db.execute('INSERT OR REPLACE INTO telegram_groups VALUES(?,?,?,?,?)',
                       (group['id'], revision, body, created, now))
            db.execute('INSERT INTO telegram_group_audit(group_id,revision,body,at) VALUES(?,?,?,?)',
                       (group['id'], revision, body, now))
            db.commit()
        return {**group, 'runtime_issues': runtime_issues(group), 'revision': revision, 'created_at': created, 'updated_at': now,
                'audit': [{'revision': revision, 'at': now}]}

    def get(self, group_id):
        with self.lock, closing(self._db()) as db:
            row = db.execute('SELECT * FROM telegram_groups WHERE id=?', (group_id,)).fetchone()
            return ({**json.loads(row['body']), 'revision': row['revision']} if row else None)

    def deleted_drafts(self):
        with self.lock, closing(self._db()) as db:
            rows = db.execute('SELECT id,body,deleted_at FROM telegram_group_trash ORDER BY deleted_at DESC').fetchall()
            return [{'id': row['id'], 'name': json.loads(row['body']).get('name'),
                     'deleted_at': row['deleted_at']} for row in rows]

    def delete_draft(self, group_id, expected_revision):
        with self.lock, closing(self._db()) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM telegram_groups WHERE id=?', (group_id,)).fetchone()
            if not row or row['revision'] != expected_revision:
                raise ValueError('Der Gruppenentwurf wurde inzwischen geändert. Bitte den aktuellen Stand laden.')
            group = json.loads(row['body'])
            if group.get('telegram_chat_id') or group.get('active_state') == 'active':
                raise ValueError('Eine verbundene Gruppe kann hier nicht als Entwurf gelöscht werden.')
            db.execute('INSERT OR REPLACE INTO telegram_group_trash VALUES(?,?,?,?,?,?)',
                       (row['id'], row['revision'], row['body'], row['created_at'], row['updated_at'], time.time()))
            db.execute('DELETE FROM telegram_groups WHERE id=?', (group_id,))
            db.commit()

    def restore_draft(self, group_id):
        with self.lock, closing(self._db()) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM telegram_group_trash WHERE id=?', (group_id,)).fetchone()
            if not row:
                raise ValueError('Dieser gelöschte Entwurf ist nicht mehr vorhanden.')
            if db.execute('SELECT 1 FROM telegram_groups WHERE id=?', (group_id,)).fetchone():
                raise ValueError('Ein Entwurf mit dieser Kennung ist bereits vorhanden.')
            db.execute('INSERT INTO telegram_groups VALUES(?,?,?,?,?)',
                       (row['id'], row['revision'], row['body'], row['created_at'], time.time()))
            db.execute('DELETE FROM telegram_group_trash WHERE id=?', (group_id,))
            db.commit()
        return self.get(group_id)

    def record_verification(self, group_id, expected_revision, chat_id, facts, binding_state):
        if binding_state not in ('pending_identity', 'pending_profile', 'active'):
            raise ValueError('Der Bindungszustand ist ungültig.')
        with self.lock, closing(self._db()) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM telegram_groups WHERE id=?', (group_id,)).fetchone()
            if not row or row['revision'] != expected_revision:
                raise ValueError('Der Gruppenentwurf wurde inzwischen geändert. Bitte den aktuellen Stand laden.')
            group = json.loads(row['body'])
            for other in db.execute('SELECT body FROM telegram_groups WHERE id<>?', (group_id,)):
                if json.loads(other['body']).get('telegram_chat_id') == chat_id:
                    raise ValueError('Diese Telegram-Gruppe ist bereits mit einem anderen Entwurf verbunden.')
            if binding_state == 'active' and runtime_issues(group):
                raise ValueError('Die gewünschten Rechte passen zu keinem geprüften Gruppenprofil.')
            profile = runtime_profile(group) if binding_state == 'active' else None
            stable_facts = lambda value: {key: val for key, val in (value or {}).items() if key != 'verified_at'}
            if (group.get('telegram_chat_id') == chat_id and group.get('active_profile') == profile
                    and group.get('binding_state') == ('verified' if binding_state == 'active' else binding_state)
                    and stable_facts(group.get('provider_verification')) == stable_facts(facts)):
                db.commit()
                return {**group, 'runtime_issues': runtime_issues(group), 'revision': row['revision']}
            group.update(telegram_chat_id=chat_id, provider_verification=facts,
                         binding_state='verified' if binding_state == 'active' else binding_state,
                         active_state='active' if binding_state == 'active' else 'unbound',
                         active_profile=profile,
                         active_capabilities=sorted(key for key, value in group['capabilities'].items() if value)
                             if profile else [],
                         enforcement=profile or 'external_required')
            revision, now = row['revision'] + 1, time.time()
            body = json.dumps(group, ensure_ascii=False, sort_keys=True)
            db.execute('UPDATE telegram_groups SET revision=?,body=?,updated_at=? WHERE id=?',
                       (revision, body, now, group_id))
            db.execute('INSERT INTO telegram_group_audit(group_id,revision,body,at) VALUES(?,?,?,?)',
                       (group_id, revision, body, now))
            db.commit()
            return {**group, 'runtime_issues': runtime_issues(group), 'revision': revision}

    def hold_binding(self, group_id, expected_revision, reason):
        with self.lock, closing(self._db()) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM telegram_groups WHERE id=?', (group_id,)).fetchone()
            if not row or row['revision'] != expected_revision:
                db.rollback()
                return False
            group = json.loads(row['body'])
            group.update(active_state='held', binding_state='needs_reverify',
                         active_capabilities=[], active_profile=None,
                         enforcement='external_required', hold_reason=str(reason)[:300])
            revision, now = row['revision'] + 1, time.time()
            body = json.dumps(group, ensure_ascii=False, sort_keys=True)
            db.execute('UPDATE telegram_groups SET revision=?,body=?,updated_at=? WHERE id=?',
                       (revision, body, now, group_id))
            db.execute('INSERT INTO telegram_group_audit(group_id,revision,body,at) VALUES(?,?,?,?)',
                       (group_id, revision, body, now))
            db.commit()
            return True
