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
TRIGGERS = {'disabled', 'mention_only', 'reply_to_bot', 'all_messages'}
ROLES = {'owner', 'member', 'observer'}
USERNAME = re.compile(r'^@[A-Za-z0-9_]{5,32}$')


def _text(value, field, limit, required=True):
    if not isinstance(value, str):
        raise ValueError(f'{field} muss Klartext sein.')
    value = value.strip()
    if (required and not value) or len(value) > limit or any(ord(char) < 32 and char not in '\n\t' for char in value):
        raise ValueError(f'{field} ist ungültig oder zu lang.')
    return value


def _normalize(raw):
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
    for member in members:
        if not isinstance(member, dict) or member.get('role') not in ROLES:
            raise ValueError('Jedes Mitglied benötigt Name und gültige Rolle.')
        username = _text(member.get('telegram_username', ''), 'Telegram-Benutzername', 40, False)
        if username and not USERNAME.fullmatch(username):
            raise ValueError('Telegram-Benutzernamen müssen mit @ beginnen und dem Telegram-Format entsprechen.')
        user_id = _text(member.get('telegram_user_id', ''), 'Telegram-Nutzer-ID', 24, False)
        if user_id and (not user_id.isdigit() or user_id.startswith('0')):
            raise ValueError('Telegram-Nutzer-IDs müssen positive Dezimalzahlen sein.')
        normalized_members.append({'name': _text(member.get('name'), 'Mitgliedsname', 120), 'role': member['role'],
                                   'telegram_username': username, 'telegram_user_id': user_id})
    if sum(member['role'] == 'owner' for member in normalized_members) != 1:
        raise ValueError('Eine Telegram-Gruppe benötigt genau eine verantwortliche Person.')
    usernames = [member['telegram_username'].lower() for member in normalized_members if member['telegram_username']]
    user_ids = [member['telegram_user_id'] for member in normalized_members if member['telegram_user_id']]
    if len(usernames) != len(set(usernames)) or len(user_ids) != len(set(user_ids)):
        raise ValueError('Telegram-Identitäten dürfen nicht mehrfach zugeordnet werden.')
    bot = raw.get('bot')
    if not isinstance(bot, dict):
        raise ValueError('Die Bot-Identität fehlt.')
    bot_name = _text(bot.get('name'), 'Bot-Name', 120)
    bot_username = _text(bot.get('username', ''), 'Bot-Benutzername', 40, False)
    if bot_username and not USERNAME.fullmatch(bot_username):
        raise ValueError('Der Bot-Benutzername muss mit @ beginnen und dem Telegram-Format entsprechen.')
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
        'telegram_chat_id': None,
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


class TelegramGroupStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        with closing(self._db()) as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS telegram_groups(
                id TEXT PRIMARY KEY, revision INTEGER NOT NULL, body TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL);
              CREATE TABLE IF NOT EXISTS telegram_group_audit(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
                revision INTEGER NOT NULL, body TEXT NOT NULL, at REAL NOT NULL);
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
                audit = [dict(revision=a['revision'], at=a['at']) for a in db.execute(
                    'SELECT revision,at FROM telegram_group_audit WHERE group_id=? ORDER BY seq DESC LIMIT 20',
                    (row['id'],))]
                result.append({**body, 'revision': row['revision'], 'created_at': row['created_at'],
                               'updated_at': row['updated_at'], 'audit': audit})
            return result

    def save(self, raw, expected_revision=None):
        group = _normalize(raw)
        with self.lock, closing(self._db()) as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT revision,created_at FROM telegram_groups WHERE id=?', (group['id'],)).fetchone()
            if current:
                if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision != current['revision']:
                    raise ValueError('Der Gruppenentwurf wurde inzwischen geändert. Bitte den aktuellen Stand laden.')
                revision, created = current['revision'] + 1, current['created_at']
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
        return {**group, 'revision': revision, 'created_at': created, 'updated_at': now,
                'audit': [{'revision': revision, 'at': now}]}
