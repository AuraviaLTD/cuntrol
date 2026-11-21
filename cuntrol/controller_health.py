"""Read the autonomous recovery controller's result without triggering work."""
import json
import math
import os
import stat
import time


def controller_health(config, now=None):
    settings = config.get('paperclip_autonomy')
    if not isinstance(settings, dict) or not settings.get('health_path'):
        return None
    warning = dict(state='warning', message='Automatische Aufgaben-Wiederaufnahme: Betriebsstatus nicht lesbar. Der letzte Prüflauf ist nicht bestätigt.')
    try:
        fd = os.open(settings['health_path'], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return warning
            raw = stream.read(4097)
        if len(raw) > 4096:
            return warning
        health = json.loads(raw)
        checked = health['checked_at']
        age_limit = settings.get('stale_seconds', 2100)
        now = time.time() if now is None else now
        if (type(age_limit) is not int or not 1200 <= age_limit <= 86400
                or isinstance(checked, bool) or not isinstance(checked, (int, float))
                or not math.isfinite(checked) or checked > now + 60):
            return warning
        if now - checked > age_limit:
            return dict(state='warning', message='Automatische Aufgaben-Wiederaufnahme: Prüflauf überfällig. Neue Wiederaufnahmen sind derzeit nicht bestätigt.')
        if health['state'] == 'error':
            return dict(state='warning', message='Automatische Aufgaben-Wiederaufnahme: Der letzte Prüflauf ist fehlgeschlagen. Bestehende Aufträge können weiterlaufen; der Controller muss geprüft werden.')
        if health['state'] != 'ok':
            return warning
        return dict(state='ok', message='')
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return warning
