"""Cheap, independent health check for the private Enchant Telegram route.

No model calls and no Telegram sends. A timer runs this outside both long-lived
processes, so a stuck receiver cannot report itself healthy.
"""
import json
from contextlib import closing
import os
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .telegram_runtime import BotAPI, BotError

RECEIVER = 'cuntrol-telegram-receiver.service'
WORKER = 'cuntrol-telegram-worker.service'
CARD_ID = 'assistant:enchant-telegram-health'
GROUP_ID = '182296d9-522a-4443-8f78-b3116a00e70f'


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


def snapshot(db_path, now):
    with closing(sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=3)) as db:
        row = db.execute('SELECT body FROM telegram_groups WHERE id=?', (GROUP_ID,)).fetchone()
        group = json.loads(row[0]) if row else {}
        binding_ok = (group.get('active_state') == 'active'
                      and group.get('active_profile') == 'enchant_saas_brokered'
                      and group.get('telegram_chat_id') == -1004324917222
                      and group.get('binding_state') == 'verified')
        meta = dict(db.execute("SELECT key,value FROM cuntrol_telegram_meta WHERE key IN ('last_poll_at','last_worker_at')"))
        stale = []
        for key in ('last_poll_at', 'last_worker_at'):
            try:
                age = now - float(meta[key])
            except (KeyError, ValueError, TypeError):
                age = float('inf')
            if age > 120:
                stale.append(key)
        pending_jobs = db.execute("SELECT count(*) FROM cuntrol_telegram_jobs WHERE group_id=? "
                                  "AND state='queued' AND created<?", (GROUP_ID, now-180)).fetchone()[0]
        stuck_jobs = db.execute("SELECT count(*) FROM cuntrol_telegram_jobs WHERE group_id=? "
                                "AND state='running' AND started<?", (GROUP_ID, now-1500)).fetchone()[0]
        pending_sends = db.execute("SELECT count(*) FROM cuntrol_telegram_outbox WHERE group_id=? "
                                   "AND state='queued' AND created<?", (GROUP_ID, now-180)).fetchone()[0]
        uncertain_sends = db.execute("SELECT count(*) FROM cuntrol_telegram_outbox WHERE group_id=? "
                                     "AND state='send_unknown'", (GROUP_ID,)).fetchone()[0]
    return binding_ok, stale, pending_jobs, stuck_jobs, pending_sends, uncertain_sends


def conversation_health(db_path, now, broker=None):
    """Check actual answers, not successful enqueue/acknowledgment receipts.

    Reads only the existing exact Enchant route and broker. Never dispatches a
    job, sends a message, changes an issue, or retries an ambiguous operation.
    """
    with closing(sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=3)) as db:
        db.row_factory = sqlite3.Row
        group_row = db.execute('SELECT revision,body FROM telegram_groups WHERE id=?', (GROUP_ID,)).fetchone()
        group = json.loads(group_row['body']) if group_row else {}
        rows = db.execute("SELECT * FROM cuntrol_telegram_actions WHERE group_id=? "
                          "AND revision=? AND state IN ('accepted','running') AND created<? "
                          "ORDER BY created LIMIT 20", (GROUP_ID, group_row['revision'] if group_row else None, now-180)).fetchall()
        if not rows:
            return []
        if (group.get('active_state') != 'active' or group.get('binding_state') != 'verified'
                or group.get('active_profile') != 'enchant_saas_brokered'
                or group.get('telegram_chat_id') != -1004324917222
                or group.get('project_allowlist') != ['enchant.art']):
            return ['Der Enchant-Antwortstatus kann ohne gültige Projektbindung nicht geprüft werden.']
        pending = [dict(row) for row in rows if json.loads(row['action']).get('kind') == 'conversation']
        if not pending:
            return []
        from .telegram_broker import EnchantBroker, OWNER, UUID
        from .telegram_conversation import inspect
        from .telegram_runtime import MAX_REPLY
        issue_ids = {row['issue_id'] for row in pending if row['issue_id']}
        if len(issue_ids) > 1 or any(not UUID.fullmatch(issue_id) for issue_id in issue_ids):
            return ['Der Enchant-Antwortauftrag ist nicht eindeutig gebunden; keine automatische Wiederholung.']
        delegate = EnchantBroker() if broker is None else broker
        allowed = {'/agents/' + OWNER}
        for issue_id in issue_ids:
            allowed.update(('/issues/' + issue_id, '/issues/' + issue_id + '/comments'))
        cache = {}

        enchant_owner = OWNER

        class ReadOnlyBroker:
            # At most three local API reads for the single persistent group
            # conversation, regardless of how many requests await its answer.
            # Route identity of the Enchant broker (telegram_conversation reads it).
            OWNER = getattr(delegate, 'OWNER', enchant_owner)
            PROJECT = getattr(delegate, 'PROJECT', None)
            LABEL = getattr(delegate, 'LABEL', 'Enchant')
            OWNER_NAME = getattr(delegate, 'OWNER_NAME', 'Enchant_Owner')

            def transport(self, method, path):
                if method != 'GET' or path not in allowed:
                    raise ValueError('Outside bounded response inspection')
                if path not in cache:
                    cache[path] = delegate.transport(method, path)
                return cache[path]

            def _scope(self, issue):
                return delegate._scope(issue)

        broker = ReadOnlyBroker()
        try:
            owner = broker.transport('GET', '/agents/' + OWNER)
            if owner.get('id') != OWNER:
                raise ValueError('Unexpected response owner')
            unanswered = 0
            delivery_missing = 0
            for row in pending:
                action = json.loads(row['action'])
                if not row['issue_id']:
                    unanswered += 1
                    continue
                state, replies = inspect(broker, row['issue_id'], row['id'], action)
                if replies:
                    reply = replies[-1]
                    prefix = 'conversation:' + row['id'] + ':' + reply['id'] + ':'
                    deliveries = db.execute('SELECT id,state FROM cuntrol_telegram_outbox WHERE group_id=? '
                                            'AND substr(id,1,?)=?', (GROUP_ID,len(prefix),prefix)).fetchall()
                    expected = (len(reply['text']) + MAX_REPLY - 1) // MAX_REPLY
                    if len(deliveries) == expected and all(r['state'] == 'sent' for r in deliveries):
                        if state in ('verified', 'waiting', 'failed'):
                            continue
                        try:
                            reply_age = now - datetime.fromisoformat(reply['at'].replace('Z', '+00:00')).timestamp()
                        except (KeyError, ValueError, TypeError):
                            reply_age = float('inf')
                        if owner.get('status') != 'error' and 0 <= reply_age <= 1500:
                            continue
                    elif state in ('verified', 'waiting', 'failed'):
                        delivery_missing += 1
                        continue
                issue = broker.transport('GET', '/issues/' + row['issue_id'])
                # A real active run gets its normal response window. A status
                # label alone does not prove that any execution is alive.
                active = issue.get('executionRunId') or issue.get('checkoutRunId')
                if owner.get('status') != 'error' and active and row['created'] >= now-1500:
                    continue
                unanswered += 1
        except Exception:
            return ['Der Antwortstatus offener Enchant-Anfragen ist nicht prüfbar; keine automatische Wiederholung.']
        issues = []
        if unanswered:
            reason = (' Der zuständige Antwortdienst meldet einen Fehler.' if owner.get('status') == 'error'
                      else ' Es gibt keinen aktuellen, bestätigten Antwortlauf.')
            issues.append(f'{unanswered} Enchant-Anfrage(n) ohne bestätigte Antwort.' + reason)
        if delivery_missing:
            issues.append(f'{delivery_missing} Enchant-Antwort(en) ohne bestätigte Telegram-Zustellung; kein automatischer Wiederholversand.')
        return issues


def provider_check(config):
    api = BotAPI(config['token_file'])
    bot = api.call('getMe')
    if bot.get('id') != config['bot_id'] or bot.get('username', '').casefold() != config['bot_username'].casefold():
        return 'Telegram-Bot-Identität stimmt nicht.'
    member = api.call('getChatMember', {'chat_id': -1004324917222, 'user_id': config['bot_id']})
    if member.get('status') not in ('member', 'administrator', 'creator'):
        return 'Bot ist nicht mehr Mitglied der Enchant-Gruppe.'
    webhook = api.call('getWebhookInfo')
    if webhook.get('url'):
        return 'Ein fremder Webhook blockiert den Telegram-Empfänger.'
    return None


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
        issues.append('Enchant-Gruppen-Worker läuft nicht unter systemd.')
    try:
        binding_ok, stale, jobs, stuck, sends, uncertain = snapshot(state/'telegram-groups.sqlite3', now)
        if not binding_ok:
            issues.append('Enchant-Gruppe ist nicht mehr verifiziert und aktiv gebunden.')
        if 'last_poll_at' in stale:
            issues.append('Telegram-Eingang seit über zwei Minuten ohne bestätigten Abruf.')
        if 'last_worker_at' in stale:
            issues.append('Enchant-Worker seit über zwei Minuten ohne Lebenszeichen.')
        if jobs:
            issues.append(f'{jobs} Enchant-Nachricht(en) seit über drei Minuten unbearbeitet.')
        if stuck:
            issues.append(f'{stuck} Enchant-Auftrag/Aufträge seit über 25 Minuten ohne Abschluss; kein automatischer Doppelstart.')
        if sends:
            issues.append(f'{sends} Antwort(en) seit über drei Minuten nicht versandt.')
        if uncertain:
            issues.append(f'{uncertain} Telegram-Versand/Vorgang mit unklarem Ergebnis; kein automatischer Wiederholversand.')
    except (OSError, sqlite3.Error, ValueError):
        issues.append('Telegram-Zustandsdaten sind nicht lesbar.')
    try:
        issues.extend(conversation_health(state/'telegram-groups.sqlite3', now))
    except (OSError, sqlite3.Error, ValueError):
        issues.append('Der Enchant-Antwortstatus ist nicht lesbar; offene Anfragen bleiben ungeklärt.')
    try:
        provider_issue = provider_check(config)
        if provider_issue:
            issues.append(provider_issue)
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
    path = records/'enchant-telegram-health.json'
    previous = {}
    try:
        previous = json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    owner_action = 'Bot ist nicht mehr Mitglied der Enchant-Gruppe.' in issues
    if issues:
        outcome = 'Enchant-Telegram ist gestört: ' + ' '.join(issues)
        if owner_action:
            status = 'BLOCKER'
            waiting_on = 'Du musst den Bot wieder zur Enchant-Gruppe hinzufügen.'
            next_step = 'Danach prüft der Guard die Mitgliedschaft und die Zustellung erneut.'
        else:
            status = 'In Progress'
            waiting_on = ''
            next_step = 'Der Guard prüft Wiederanlauf und offene Nachrichten anhand ihrer IDs; unklare Sendungen werden nicht doppelt verschickt.'
    else:
        outcome = 'Telegram-Empfänger, betreuter Worker, Bot-Mitgliedschaft und offene Anfragen und Zustellungen sind aktuell gesund. Ein nicht bei Telegram eingegangenes Nutzersignal kann diese Prüfung nicht erkennen.'
        status, waiting_on, next_step = 'Done', '', ''
    # Do not wake Cuntrol on every healthy tick.
    if issues or previous:
        card = dict(id=CARD_ID, title='Enchant-Telegram-Verbindung überwachen', project='Enchant',
                    kind='Execution', visibility='private', team_safe=False, status=status,
                    outcome=outcome, waiting_on=waiting_on, next=next_step,
                    needs_owner=owner_action, choices=[], verified_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)),
                    evidence='Lokaler systemd-/SQLite- und projektgebundener Owner-Antwortcheck; Telegram getMe/getChatMember/getWebhookInfo. Keine Nachrichten versandt.')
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
