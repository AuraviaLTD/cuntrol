"""Cheap, independent health check for every connected Telegram group.

No model calls and no Telegram sends. A timer runs this outside both long-lived
processes, so a stuck receiver cannot report itself healthy. A group counts as
healthy only if its messages are answered: an accepted message without an
answer is a fault, whatever the services say.
"""
import json
from contextlib import closing
import os
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

from .telegram_runtime import BROKERED_PROFILES, BotAPI, BotError, configured_claude_bridges

RECEIVER = 'cuntrol-telegram-receiver.service'
WORKER = 'cuntrol-telegram-worker.service'
# Card and file keep their first names, so the existing card is updated.
CARD_ID = 'assistant:enchant-telegram-health'
RECORD = 'enchant-telegram-health.json'
QUEUE_LIMIT = 180           # a queued message or answer should leave within this time
RUN_LIMIT = 1500            # a claimed job without a session run
SESSION_LIMIT = 4 * 3600    # longer than a session run may take (telegram_claude)
WAIT_LIMIT = 1800           # waiting for Claude (limit, sign-in) before anyone is told
RECENT = 86400


def service_state(unit, *, user=True):
    result = subprocess.run(['systemctl', *(['--user'] if user else []), 'show', unit,
                             '--property=ActiveState,MainPID', '--no-pager'],
                            capture_output=True, text=True, timeout=8, check=False)
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    return values.get('ActiveState') == 'active' and int(values.get('MainPID', 0)) > 0



def worker_recovery_command():
    """Choose the installed manager, never a second manager after start failure."""
    try:
        result = subprocess.run(
            ['systemctl', 'show', WORKER, '--property=LoadState,FragmentPath', '--no-pager'],
            capture_output=True, text=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if result.returncode != 0:
        return None
    if values.get('LoadState') == 'not-found' and not values.get('FragmentPath'):
        return ['systemctl', '--user', 'start', WORKER]
    if values.get('FragmentPath') or values.get('LoadState') in ('loaded', 'masked'):
        # Never prompt for privileges or weaken isolation. A denied/failed system
        # start leaves the existing health issue visible; no user fallback.
        return ['systemctl', '--no-ask-password', 'start', WORKER]
    return None


def heartbeats(db, now):
    meta = dict(db.execute("SELECT key,value FROM cuntrol_telegram_meta WHERE key IN ('last_poll_at','last_worker_at')"))
    stale = []
    for key in ('last_poll_at', 'last_worker_at'):
        try:
            age = now - float(meta[key])
        except (KeyError, ValueError, TypeError):
            age = float('inf')
        if age > 120:
            stale.append(key)
    return stale


def connected_groups(db):
    """Every group that has a Telegram chat; drafts without one are not connected."""
    groups = [dict(json.loads(body), id=group_id) for group_id, body in db.execute('SELECT id,body FROM telegram_groups')]
    return [group for group in groups if group.get('telegram_chat_id')]


def group_health(db, group, now):
    """What keeps this group from getting its answers, from the local queue alone."""
    if group.get('active_state') != 'active' or group.get('binding_state') != 'verified':
        return ['ist nicht mehr verbunden: ' + str(group.get('hold_reason') or 'Prüfung fehlt')]

    def count(query, *values):
        return db.execute('SELECT count(*) FROM ' + query, (group['id'], *values)).fetchone()[0]

    issues = []
    pending = db.execute("SELECT min(started) FROM cuntrol_telegram_jobs WHERE group_id=? AND state='codex_pending'",
                         (group['id'],)).fetchone()[0]
    if pending:
        waiting = db.execute("""SELECT 1 FROM cuntrol_telegram_outbox o JOIN cuntrol_telegram_jobs j
            ON o.id='progress:'||j.update_id WHERE j.group_id=? AND j.state='codex_pending'
            AND o.progress_stage='waiting' LIMIT 1""", (group['id'],)).fetchone()
        if waiting and pending < now - WAIT_LIMIT:
            issues.append('wartet seit über 30 Minuten auf Claude (Nutzungslimit oder Anmeldung)')
        elif pending < now - SESSION_LIMIT:
            issues.append('hat seit über vier Stunden einen Claude-Lauf ohne Antwort')
    else:
        # Behind a running session later messages wait their turn; that is normal.
        queued = count("cuntrol_telegram_jobs WHERE group_id=? AND state='queued' AND created<?", now - QUEUE_LIMIT)
        if queued:
            issues.append(f'{queued} Nachricht(en) seit über drei Minuten unbearbeitet')
    stuck = count("cuntrol_telegram_jobs WHERE group_id=? AND state='running' AND started<?", now - RUN_LIMIT)
    if stuck:
        issues.append(f'{stuck} Auftrag/Aufträge seit über 25 Minuten ohne Abschluss')
    last = db.execute("SELECT state,outcome,finished FROM cuntrol_telegram_jobs WHERE group_id=? "
                      "AND state IN ('completed','held','failed') ORDER BY update_id DESC LIMIT 1", (group['id'],)).fetchone()
    if last and last[0] != 'completed' and (last[2] or 0) > now - RECENT:
        issues.append('letzte Nachricht blieb ohne Antwort (' + str(last[1]) + ')')
    unsent = count("cuntrol_telegram_outbox WHERE group_id=? AND state IN ('queued','edit_queued') AND created<?",
                   now - QUEUE_LIMIT)
    if unsent:
        issues.append(f'{unsent} Antwort(en) seit über drei Minuten nicht versandt')
    lost = count("cuntrol_telegram_outbox WHERE group_id=? AND state IN ('send_unknown','failed') AND created>?",
                 now - RECENT)
    if lost:
        issues.append(f'{lost} Nachricht(en) ohne bestätigte Zustellung')
    return issues


def route_health(group, bridges, brokers):
    """Whether somebody is there to answer: a Claude session or the project owner."""
    bridge = bridges.get(group['id'])
    try:
        if bridge:
            bridge.installed()
        elif group.get('active_profile') == 'fanclave_codex_thread':
            return ['hat keine Claude-Sitzung']
        elif group.get('active_profile') in BROKERED_PROFILES:
            brokers[group['active_profile']].ready()
    except Exception as exc:
        return ['hat niemanden, der antwortet' + (': ' + str(exc) if isinstance(exc, ValueError) else '')]
    return []


def provider_check(config, groups=()):
    """Returns (fault of the bot itself or None, names of groups without the bot)."""
    api = BotAPI(config['token_file'])
    bot = api.call('getMe')
    if bot.get('id') != config['bot_id'] or bot.get('username', '').casefold() != config['bot_username'].casefold():
        return 'Telegram-Bot-Identität stimmt nicht.', []
    missing = []
    for group in groups:
        try:
            member = api.call('getChatMember', {'chat_id': group['telegram_chat_id'], 'user_id': config['bot_id']})
            present = member.get('status') in ('member', 'administrator', 'creator')
        except BotError as exc:
            if exc.code not in (400, 403):
                raise
            present = False
        if not present:
            missing.append(group['name'])
    webhook = api.call('getWebhookInfo')
    return ('Ein fremder Webhook blockiert den Telegram-Empfänger.' if webhook.get('url') else None), missing


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def run(config_path, state, records, capacity_path, now=None):
    now = time.time() if now is None else now
    config = json.loads(config_path.read_text())['telegram']
    issues = []
    receiver_ok = service_state(RECEIVER)
    # The governed worker can be installed as a system service. Starting a
    # second user worker then fails on the same lock and loops forever.
    worker_ok = service_state(WORKER, user=False) or service_state(WORKER)
    if not receiver_ok:
        issues.append('Telegram-Empfänger läuft nicht unter systemd.')
    if not worker_ok:
        issues.append('Telegram-Gruppen-Worker läuft nicht unter systemd.')
    groups, unbound, missing = [], [], []
    try:
        from .telegram_broker import EnchantBroker, FanClaveBroker
        bridges = {bridge.group_id: bridge for bridge in configured_claude_bridges(config, state)}
        enchant = EnchantBroker()
        brokers = {'enchant_saas_brokered': enchant, 'fanclave_owner_brokered': FanClaveBroker(enchant.transport)}
        with closing(sqlite3.connect(f"file:{state/'telegram-groups.sqlite3'}?mode=ro", uri=True, timeout=3)) as db:
            stale = heartbeats(db, now)
            if 'last_poll_at' in stale:
                issues.append('Telegram-Eingang seit über zwei Minuten ohne bestätigten Abruf.')
            if 'last_worker_at' in stale:
                issues.append('Telegram-Worker seit über zwei Minuten ohne Lebenszeichen.')
            groups = connected_groups(db)
            for group in groups:
                found = group_health(db, group, now)
                if group.get('active_state') != 'active':
                    unbound.append(group['name'])
                else:
                    found += route_health(group, bridges, brokers)
                issues += ['Gruppe „' + group['name'] + '“ ' + text + '.' for text in found]
    except (OSError, sqlite3.Error, ValueError, KeyError):
        issues.append('Telegram-Zustandsdaten oder Einstellungen sind nicht lesbar.')
    try:
        fault, missing = provider_check(config, groups)
        if fault:
            issues.append(fault)
        issues += ['Der Bot ist nicht mehr Mitglied der Gruppe „' + name + '“.' for name in missing]
    except (BotError, OSError, ValueError):
        issues.append('Telegram-API oder Bot-Mitgliedschaft nicht erreichbar.')
    try:
        capacity = json.loads(capacity_path.read_text()).get('level')
    except (OSError, ValueError):
        capacity = 'unknown'
    # Recovery is bounded to service startup. Existing systemd Restart=on-failure
    # handles crashes; never replay uncertain sends or restart during pressure.
    if capacity == 'green' and not worker_ok:
        command = worker_recovery_command()
        if command is not None:
            subprocess.run(command, timeout=10, check=False)
    if capacity == 'green' and not receiver_ok:
        subprocess.run(['systemctl', '--user', 'start', RECEIVER], timeout=10, check=False)
    path = records/RECORD
    previous = {}
    try:
        previous = json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    owner_action = bool(unbound or missing)
    if issues:
        outcome = 'Telegram ist gestört: ' + ' '.join(issues)
        if owner_action:
            status = 'BLOCKER'
            waiting_on = ('Du musst den Bot wieder in die Gruppe „' + missing[0] + '“ aufnehmen.' if missing else
                          'Du musst die Gruppe „' + unbound[0] + '“ im Cockpit unter Telegram neu verbinden.')
            next_step = 'Danach prüft der Wächter die Gruppe erneut.'
        else:
            status = 'In Progress'
            waiting_on = ''
            next_step = 'Der Wächter prüft alle zwei Minuten erneut. Wartende Nachrichten bleiben gespeichert.'
    else:
        outcome = ('Empfänger und Worker laufen, alle verbundenen Gruppen haben jemanden, der antwortet, und keine '
                   'Nachricht ist offen. Eine Nachricht, die nie beim Bot ankam, erkennt diese Prüfung nicht.')
        status, waiting_on, next_step = 'Done', '', ''
    # Do not wake Cuntrol on every healthy tick.
    if issues or previous:
        card = dict(id=CARD_ID, title='Telegram-Gruppen überwachen', project='Cuntrol',
                    kind='Execution', visibility='private', team_safe=False, status=status,
                    outcome=outcome, waiting_on=waiting_on, next=next_step,
                    needs_owner=owner_action, choices=[], verified_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)),
                    evidence='systemd, lokale Warteschlange, Claude-Sitzungen; Telegram getMe/getChatMember/getWebhookInfo. Keine Nachrichten versandt.')
        if {k:v for k,v in card.items() if k!='verified_at'} != {k:v for k,v in previous.items() if k!='verified_at'}:
            atomic_json(path, card)
    return issues


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--records', type=Path, required=True)
    parser.add_argument('--capacity', type=Path, required=True)
    args = parser.parse_args()
    issues = run(args.config, args.state, args.records, args.capacity)
    print('healthy' if not issues else ' | '.join(issues), flush=True)
    return 0 if not issues else 1


if __name__ == '__main__':
    raise SystemExit(main())
