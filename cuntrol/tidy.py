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
* **Plain reports:** a `cuntrol notify` card that asks nothing (no question mark,
  no "Empfehlung") is a result or a status line, not a decision. Once neither
  confirmed nor changed for `info_days` days it is parked the same way. Replies
  that Sellbird reports (`outreach reply-alert`) are not covered: someone wrote
  back and is waiting for an answer.

Never parked: Paperclip decisions (Paperclip holds them and its agents wait
for them), urgent or critical cards, cards with a deadline ahead or less than
`grace_days` past (a due field, or a date in the title, next step or waiting
text), and cards whose answer is still on its way or unclear.

Config (`config.json`): `"tidy": {"stale_days": 30, "info_days": 2}`. Without
`stale_days` nothing is parked; without `info_days` reports wait for `stale_days`.
"""
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone

from . import card_answers, priority

GRACE_DAYS = 14
# A report keeps itself only for a date this close ahead: a far date in a status line is no deadline.
REPORT_HORIZON = 60
IN_FLIGHT = ('sending', 'queued', 'unknown')
# Reports that stand for a person waiting on an answer: never a plain report.
REPLY_SOURCES = {'outreach reply-alert'}
MONTHS = {name: i + 1 for i, name in enumerate(
    ('januar', 'februar', 'märz', 'april', 'mai', 'juni', 'juli', 'august', 'september', 'oktober', 'november', 'dezember'))}
MONTHS.update({'jan': 1, 'feb': 2, 'mär': 3, 'mrz': 3, 'apr': 4, 'jun': 6, 'jul': 7, 'aug': 8, 'sep': 9, 'sept': 9,
               'okt': 10, 'nov': 11, 'dez': 12})
# Not a version number: "WLED 14.5.1" or "App Store 5.1.1" is no date (a digit after the second dot).
NUMERIC = re.compile(r'(?<![\d.])(\d{1,2})\.\s?(\d{1,2})\.(\d{4}|\d{2})?(?![\d])')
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


def live_date(card, today, anchor, grace=GRACE_DAYS, horizon=None):
    """True when the card names a deadline ahead (within `horizon` days, if given), or one less than `grace` days past."""
    limit = today - timedelta(days=grace)
    last = today + timedelta(days=horizon) if horizon else date.max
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
    return any(limit <= d <= last for d in dates)


def is_report(card):
    """A notify card that asks nothing: no question mark and no recommendation."""
    if not card_answers.is_notify(card) or card_answers.notify_source(card) in REPLY_SOURCES:
        return False
    text = f"{card.get('title') or ''}\n{card.get('outcome') or ''}"
    return '?' not in text and not card_answers.recommendations(card)


def stale_reason(card, now, days, grace=GRACE_DAYS, since=None, info_days=None):
    """Why an open owner card counts as abandoned, or None when it must stay.
    `since`: when the writer last changed the card (a timestamp), if later than `verified_at`.
    `info_days`: the shorter limit for plain reports (`is_report`), whose dates only keep them a day."""
    if info_days and is_report(card):
        days, grace = min(days, info_days), min(grace, 1)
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
    report = bool(info_days) and is_report(card)
    if live_date(card, now.astimezone().date(), verified.date(), grace, horizon=REPORT_HORIZON if report else None):
        return None
    if report:
        return f'Reine Meldung ohne Frage, seit {age} Tagen unverändert.'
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


def run(store, cards, days, now=None, skip=(), viewer='owner', grace=GRACE_DAYS, info_days=None):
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
        if not stale_reason(card, now, days, grace, since=row['at'] if row else None, info_days=info_days):
            continue
        # verified_at is old: also count the last real change (only for these few candidates).
        since = max(filter(None, (row['at'] if row else None, store.content_since(card['id'], fingerprint))), default=None)
        reason = stale_reason(card, now, days, grace, since=since, info_days=info_days)
        if reason and store.park(card['id'], card['revision'], current, reason, viewer):
            parked.append(card['id'])
    return parked, returned
