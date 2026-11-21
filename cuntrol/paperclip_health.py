"""Read only the existing collector heartbeat; never contact or wake an agent."""
import json
import os
import stat
import time
from datetime import datetime


def projection_health(config, now=None):
    settings = config.get('paperclip_projection')
    if not isinstance(settings, dict) or not settings.get('health_path'):
        return None
    warning = dict(state='warning', message='Paperclip-Übernahme nicht aktuell bestätigt. Letzter Stand bleibt sichtbar; Antworten auf diese Karten sind vorübergehend gesperrt.')
    try:
        fd = os.open(settings['health_path'], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return warning
            raw = file.read(65537)
        if len(raw) > 65536:
            return warning
        health = json.loads(raw)
        if health.get('state') != 'ok' or not isinstance(health.get('at'), str):
            return warning
        at = datetime.fromisoformat(health['at'].replace('Z', '+00:00'))
        if at.tzinfo is None:
            return warning
        age = (time.time() if now is None else now) - at.timestamp()
        return None if -60 <= age <= 120 else warning
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        return warning
