"""Keep "Für mich" free of owner requests that nobody keeps alive.

Both rules run on the server, so the web page, the Android app and the desktop
notifier follow them without a client update.

* **Same Paperclip request twice:** open Paperclip decisions without a form
  that ask exactly the same thing (same title and text, for example one
  "Connect OpenAI" per agent run) share one attention group. "Für mich" then
  shows them once. Nothing is answered or closed in Paperclip.
* **Abandoned requests:** an open owner card whose writer has neither confirmed
  it (`verified_at`) nor changed anything in it for `stale_days` days is archived
  as *zurückgestellt*. It stays visible in the archive and comes back by itself
  as soon as its writer changes it. "Wiederherstellen" keeps it in "Für mich"
  until its writer changes it; archiving it by hand makes the archive permanent.
  A rewrite that changes nothing (same fields, only serialised anew, as in the
  mass import of 1 Oct 2026) is not a change.

Never parked: Paperclip decisions (Paperclip holds them and its agents wait
for them), urgent or critical cards, cards with a deadline ahead or less than
`grace_days` past (a due field, or a date in the title, next step or waiting
text), and cards whose answer is still on its way or unclear.

Config (`config.json`): `"tidy": {"stale_days": 30}`. Without it nothing is parked.
"""
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone

from . import priority

GRACE_DAYS = 14
IN_FLIGHT = ('sending', 'queued', 'unknown')
MONTHS = {name: i + 1 for i, name in enumerate(
    ('januar', 'februar', 'märz', 'april', 'mai', 'juni', 'juli', 'august', 'september', 'oktober', 'november', 'dezember'))}
MONTHS.update({'jan': 1, 'feb': 2, 'mär': 3, 'mrz': 3, 'apr': 4, 'jun': 6, 'jul': 7, 'aug': 8, 'sep': 9, 'sept': 9,
               'okt': 10, 'nov': 11, 'dez': 12})
NUMERIC = re.compile(r'(?<![\d.])(\d{1,2})\.\s?(\d{1,2})\.(\d{4}|\d{2}(?!\d))?')
WORDED = re.compile(r'(?<![\d.])(\d{1,2})\.\s?(' + '|'.join(sorted(MONTHS, key=len, reverse=True)) + r')\b\.?\s*(\d{4})?', re.IGNORECASE)


def parse_time(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def fingerprint(record):
    """The writer's content of a stored record. Empty fields do not count, so a rewrite
    that only adds or drops nulls is no change."""
    content = {k: v for k, v in record.items() if v is not None}
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def text_dates(text, anchor):
    """Dates written in German card text. A date without a year belongs to the year
    the card was confirmed in, or to the next one when it would lie half a year before."""
    out = []
    for match in list(NUMERIC.finditer(text)) + list(WORDED.finditer(text)):
        day, month, year = match.group(1), match.group(2), match.group(3)
        month = int(month) if month.isdigit() else MONTHS[month.lower()]
        try:
            if year:
                found = date(int(year) + (2000 if len(year) == 2 else 0), month, int(day))
            else:
                found = date(anchor.year, month, int(day))
                if found < anchor - timedelta(days=183):
                    found = date(anchor.year + 1, month, int(day))
        except ValueError:
            continue
        out.append(found)
    return out


def live_date(card, today, anchor, grace=GRACE_DAYS):
    """True when the card names a deadline ahead, or one less than `grace` days past."""
    limit = today - timedelta(days=grace)
    due = parse_time(card.get('due_at'))
    dates = [due.date()] if due else []
    if isinstance(card.get('due_on'), str):
        try:
            dates.append(date.fromisoformat(card['due_on']))
        except ValueError:
            return True  # an unreadable deadline is still a deadline
    for key in ('title', 'next', 'waiting_on'):
        if isinstance(card.get(key), str):
            dates += text_dates(card[key], anchor)
    return any(d >= limit for d in dates)


def stale_reason(card, now, days, grace=GRACE_DAYS, since=None):
    """Why an open owner card counts as abandoned, or None when it must stay.
    `since`: when the writer last changed the card (a timestamp), if later than `verified_at`."""
    if card.get('needs_owner') is not True or card.get('status') == 'Done' or card.get('archived'):
        return None
    if str(card.get('id', '')).startswith('paperclip-') or priority.effective(card) == 'urgent':
        return None
    if any(isinstance(r, dict) and r.get('state') in IN_FLIGHT for r in card.get('replies') or []):
        return None
    verified = parse_time(card.get('verified_at'))
    if not verified:
        return None
    if since:
        verified = max(verified, datetime.fromtimestamp(since, timezone.utc))
    age = (now - verified).days
    if age < days:
        return None
    if live_date(card, now.astimezone().date(), verified.date(), grace):
        return None
    return f'Seit {age} Tagen weder bestätigt noch geändert.'


def duplicate_groups(cards):
    """Attention groups for identical open Paperclip requests without a form."""
    same = {}
    for card in cards:
        if (str(card.get('id', '')).startswith('paperclip-attention-') and card.get('visibility') == 'private'
                and not card.get('attention_group') and card.get('needs_owner') is True and card.get('status') != 'Done'
                and 'paperclip_questions' not in card and 'paperclip_confirmation' not in card):
            same.setdefault((card.get('title') or '', card.get('outcome') or ''), []).append(card)
    groups = {}
    for (title, outcome), members in same.items():
        if len(members) > 1:
            key = 'paperclip-same:' + hashlib.sha256(f'{title}\0{outcome}'.encode()).hexdigest()[:16]
            groups.update({c['id']: key for c in members})
    return groups


def run(store, cards, days, now=None, skip=(), viewer='owner', grace=GRACE_DAYS):
    """Park abandoned requests and bring back the ones their writer touched.

    `cards`: the store snapshot. `skip`: card ids whose source cannot be read now;
    a card is never parked or brought back on a stale copy. Returns (parked, returned).
    """
    now = now or datetime.now(timezone.utc)
    rows = store.parked(viewer)
    bodies = store.bodies()
    parked, returned = [], []
    for card in cards:
        if card['id'] in skip or card['id'] not in bodies:
            continue
        row, current = rows.get(card['id']), fingerprint(bodies[card['id']])
        if row and row['fingerprint'] != current:
            store.unpark(card['id'], current, viewer)
            if row['state'] == 'parked':
                returned.append(card['id'])
            continue
        if row and row['state'] in ('parked', 'kept'):
            continue
        if not stale_reason(card, now, days, grace, since=row['at'] if row else None):
            continue
        # verified_at is old: also count the last real change (only for these few candidates).
        since = max(filter(None, (row['at'] if row else None, store.content_since(card['id'], fingerprint))), default=None)
        reason = stale_reason(card, now, days, grace, since=since)
        if reason and store.park(card['id'], card['revision'], current, reason, viewer):
            parked.append(card['id'])
    return parked, returned
