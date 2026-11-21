"""Read-only Gmail intake status. Never expose mailbox metadata or trigger work."""
import json
import math
import os
import stat
import time


def intake_health(config, now=None):
    settings = config.get('gmail_intake')
    if not isinstance(settings, dict) or not settings.get('health_path'):
        return None
    result = dict(state='warning', message='Mailzulauf: Betriebsstatus nicht lesbar.')
    try:
        fd = os.open(settings['health_path'], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return result
            raw = file.read(65537)
        if len(raw) > 65536:
            return result
        health = json.loads(raw)
        checked = health['checked_at']
        now = time.time() if now is None else now
        if isinstance(checked, bool) or not isinstance(checked, (int, float)) or not math.isfinite(checked):
            return result
        if now - checked > 120 or checked > now + 60:
            return dict(state='warning', message='Mailzulauf: Betriebsstatus veraltet. Die Bearbeitung ist derzeit nicht bestätigt.')
        messages, batches = health['messages'], health['batches']
        def count(values, key):
            value = values.get(key, 0)
            if type(value) is not int or not 0 <= value <= 100000000:
                raise ValueError('Invalid count')
            return value
        pending = sum(count(messages, key) for key in ('pending', 'urgent', 'priority'))
        active = sum(count(batches, key) for key in ('accepted', 'submitting'))
        blocked = sum(count(batches, key) for key in ('unknown', 'recovery_blocked'))
        dispatch = health['dispatch']
        if not isinstance(dispatch, str):
            return result
        if blocked or dispatch in ('unknown', 'recovery_blocked') or dispatch.startswith('held:'):
            return dict(state='warning', pending=pending,
                        message=f'Mailzulauf: Zustellung muss geprüft werden. {pending} Nachrichten warten; Bearbeitung nicht bestätigt.')
        if dispatch not in ('quiet', 'cooldown', 'accepted', 'recovered', 'awaiting_triage'):
            return result
        stall_seconds = settings.get('stall_seconds', 3600)
        if type(stall_seconds) is not int or not 300 <= stall_seconds <= 86400:
            return result
        oldest = health.get('oldest_active_at')
        if oldest is not None:
            if (isinstance(oldest, bool) or not isinstance(oldest, (int, float))
                    or not math.isfinite(oldest) or oldest > checked + 60 or oldest < 0 or not active):
                return result
            age = now - oldest
            if age >= stall_seconds:
                return dict(state='warning', pending=pending, active_batches=active,
                            message=f'Mailbearbeitung: Ein Batch wartet seit mindestens {int(age // 60)} Minuten auf bestätigten Abschluss. {pending} Nachrichten noch offen; Bearbeitungsstand prüfen.')
        due = health.get('pending_dispatch_due_at')
        if due is not None:
            if (isinstance(due, bool) or not isinstance(due, (int, float))
                    or not math.isfinite(due) or not 0 <= due <= 253402300799 or not pending or active):
                return result
            # Two minutes cover the producer's 30-second dispatch loop and
            # health publication without flagging a normal cooldown boundary.
            if now - due >= 120:
                return dict(state='warning', pending=pending, active_batches=0,
                            message=f'Mailzulauf: Die nächste Einplanung ist überfällig. {pending} Nachrichten warten; kein laufender Batch bestätigt.')
        if active or dispatch == 'awaiting_triage':
            message = f'Mailbearbeitung: {pending} Nachrichten noch offen. Ein Batch wurde zur Triage übergeben; Abschluss steht aus.'
        elif pending:
            message = f'Mailbearbeitung: {pending} Nachrichten warten auf die nächste gebündelte Triage.'
        else:
            message = 'Mail-Triage meldet keinen offenen Rückstand.'
        status = dict(state='info', pending=pending, active_batches=active, message=message)
        if due is not None:
            status['pending_dispatch_due_at'] = due
        return status
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return result
