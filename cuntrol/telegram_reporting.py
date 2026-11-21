"""Cheap, project-scoped status reads and opt-in completion notifications.

Only ticket metadata and explicitly prepared team summaries leave Paperclip;
descriptions, raw comments, logs and other projects are never mirrored.
"""
import hashlib
import json
import re
from datetime import datetime, timezone

from .telegram_broker import COMPANY, PROJECT, OWNER, UUID
from .telegram_runner import SECRET

STATES = {'backlog': 'planned', 'todo': 'open', 'in_progress': 'in progress',
          'blocked': 'blocked', 'in_review': 'in review', 'done': 'completed',
          'cancelled': 'cancelled'}


def timestamp(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, TypeError, ValueError):
        return 0


def safe_text(value, limit):
    return (isinstance(value, str) and 0 < len(value.strip()) <= limit
            and not SECRET.search(value))


def project_issues(broker):
    rows = broker.transport('GET', f'/companies/{COMPANY}/issues?projectId={PROJECT}')
    if not isinstance(rows, list):
        raise ValueError('Enchant-Ticketliste ist nicht verfügbar.')
    return [r for r in rows if isinstance(r, dict) and r.get('companyId') == COMPANY
            and r.get('projectId') == PROJECT and UUID.fullmatch(r.get('id', ''))
            and re.fullmatch(r'AUR-[1-9][0-9]*', r.get('identifier', ''))
            and not r.get('hiddenAt') and r.get('status') in STATES
            and '[tgs-' not in r.get('title', '')]


def ticket_name(issue):
    title = issue.get('title', '')
    return title.strip() if safe_text(title, 400) else 'Enchant task'


def ticket_url(issue):
    return 'https://paperclip.auravia.ltd/AUR/issues/' + issue['identifier']


def status_report(broker):
    rows = [r for r in project_issues(broker) if r['status'] not in ('done', 'cancelled')]
    rows.sort(key=lambda r: (['blocked','in_progress','in_review','todo','backlog'].index(r['status']),
                             int(r['identifier'][4:])))
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    lines = [f'Enchant: {len(rows)} open tickets (as of {now}).']
    for issue in rows:
        lines.append(f"\n{issue['identifier']} · {STATES[issue['status']]}\n"
                     f"{ticket_name(issue)}\n{ticket_url(issue)}")
    lines.append('\nFor details, ask for example: "What is blocking AUR-300, and who is working on it?"')
    return '\n'.join(lines)


def report_key(group_id, revision, issue):
    event = ':'.join((group_id, str(revision), issue['id'], issue['completedAt']))
    return 'completion:' + hashlib.sha256(event.encode()).hexdigest()


def completion_report(broker, issue, now):
    """Require an exact completion receipt; otherwise report only board state.

    Owners have three minutes to append their prepared summary after marking done.
    The exact completedAt prevents a prior completion being reused after reopening.
    """
    comments = broker.transport('GET', '/issues/' + issue['id'] + '/comments')
    replies = []
    for comment in comments:
        if comment.get('authorAgentId') not in {OWNER, issue.get('assigneeAgentId')} or not comment.get('authorAgentId'):
            continue
        try:
            value = json.loads(comment.get('body', ''))
        except (ValueError, TypeError):
            continue
        if (not isinstance(value, dict) or set(value) !=
                {'kind','team_safe','issue_id','completed_at','result','verification','remaining'}
                or value.get('kind') != 'enchant_task_summary' or value.get('team_safe') is not True
                or value.get('issue_id') != issue['id']
                or value.get('completed_at') != issue['completedAt']
                or not all(safe_text(value.get(k), 800) for k in ('result','verification','remaining'))):
            continue
        replies.append((comment.get('createdAt', ''), value))
    heading = f"Enchant · {issue['identifier']} completed\n{ticket_name(issue)}\n"
    if replies:
        value = sorted(replies, key=lambda r: r[0])[-1][1]
        return (heading + '\nResult: ' + value['result'] + '\nVerified: ' + value['verification']
                + '\nRemaining: ' + value['remaining'] + '\n' + ticket_url(issue))
    if now - timestamp(issue['completedAt']) < 180:
        return None
    return (heading + '\nThe ticket was completed in Paperclip. A group-ready result summary '
            'is still missing; this does not confirm a deployment or store release.\n'
            + ticket_url(issue))
