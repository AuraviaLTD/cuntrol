"""Members: people besides the owner who may use the cockpit, each limited to areas.

The owner keeps the existing access token and session key (state/access-token,
state/session-key), so every device stays signed in. A member is configured in the
private config:

    "users": {"luka": {"name": "Luka", "areas": ["projekte"]}}

and gets their own secrets in state/users/<id>.json (0600): an access key and a
session value of their own. A member's cookie never equals the owner's session, so
it opens nothing that only checks the owner's session (lane and IDE ports).

What a member may do is an allowlist (MEMBER_GET, MEMBER_POST in server.py); the
areas decide which cards (cuntrol/areas.py).

    python -m cuntrol.users invite luka --state ~/.local/state/cuntrol --origin https://cuntrol.lol
        writes a single-use sign-in link (valid 7 days) to state/users/luka-invite.txt
    python -m cuntrol.users revoke luka --state …
        new secrets: every device of that member is signed out
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .areas import AREAS

USER_ID = re.compile(r'^[a-z][a-z0-9_-]{1,31}$')
INVITE_DAYS = 7


@dataclass(frozen=True)
class Principal:
    id: str
    name: str
    areas: tuple
    owner: bool = False

    def public(self):
        return dict(id=self.id, name=self.name, areas=list(self.areas), owner=self.owner)


OWNER = Principal('owner', 'Veit', AREAS, True)


def _write_private(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as handle:
        handle.write(data if isinstance(data, str) else json.dumps(data))
    os.replace(tmp, path)


def configured(config):
    """{id: Principal} for the members in the config. Invalid entries fail loudly."""
    members = {}
    for uid, entry in ((config or {}).get('users') or {}).items():
        if not USER_ID.match(uid) or uid == 'owner':
            raise ValueError(f'Ungültige Nutzerkennung: {uid!r}')
        areas = tuple(a for a in (entry or {}).get('areas', ()) if a in AREAS)
        if not areas:
            raise ValueError(f'Nutzer {uid} braucht mindestens einen Bereich aus {AREAS}.')
        members[uid] = Principal(uid, str((entry or {}).get('name') or uid), areas)
    return members


def secrets_for(state, uid, rotate=False):
    """The member's {'token', 'session'}, created on first use."""
    path = Path(state) / 'users' / f'{uid}.json'
    if path.exists() and not rotate:
        data = json.loads(path.read_text())
        if isinstance(data.get('token'), str) and isinstance(data.get('session'), str):
            return data
    data = {'token': secrets.token_urlsafe(32), 'session': secrets.token_urlsafe(32)}
    _write_private(path, data)
    return data


class Members:
    def __init__(self, config, state):
        self.state = Path(state)
        self.by_id = configured(config)
        self.secrets = {uid: secrets_for(state, uid) for uid in self.by_id}
        self.csrf = {uid: secrets.token_urlsafe(32) for uid in self.by_id}

    def by_session(self, value):
        for uid, data in self.secrets.items():
            if hmac.compare_digest(value, data['session']):
                return self.by_id[uid]
        return None

    def by_token(self, value):
        for uid, data in self.secrets.items():
            if hmac.compare_digest(value, data['token']):
                return self.by_id[uid]
        return None

    def session(self, uid):
        return self.secrets[uid]['session']

    def redeem_invite(self, nonce):
        """The member a single-use invite signs in, or None. The ticket is consumed."""
        path = self.state / 'invites.json'
        try:
            tickets = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        key = hashlib.sha256(nonce.encode()).hexdigest()
        ticket = tickets.pop(key, None)
        tickets = {k: v for k, v in tickets.items() if v.get('expires', 0) > time.time()}
        _write_private(path, tickets)
        if not ticket or ticket.get('expires', 0) < time.time() or ticket.get('user') not in self.by_id:
            return None
        return self.by_id[ticket['user']]


def create_invite(state, uid, origin, days=INVITE_DAYS):
    path = Path(state) / 'invites.json'
    try:
        tickets = json.loads(path.read_text())
    except (OSError, ValueError):
        tickets = {}
    tickets = {k: v for k, v in tickets.items() if v.get('expires', 0) > time.time()}
    nonce = secrets.token_urlsafe(32)
    tickets[hashlib.sha256(nonce.encode()).hexdigest()] = {'user': uid, 'expires': time.time() + days * 86400}
    _write_private(path, tickets)
    return f'{origin.rstrip("/")}/invite/{nonce}'


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m cuntrol.users')
    parser.add_argument('command', choices=('invite', 'revoke'))
    parser.add_argument('user')
    parser.add_argument('--state', type=Path, default=Path.home() / '.local/state/cuntrol')
    parser.add_argument('--config', type=Path, default=Path.home() / '.config/cuntrol/config.json')
    parser.add_argument('--origin', default='https://cuntrol.lol')
    args = parser.parse_args(argv)
    members = configured(json.loads(args.config.read_text()))
    if args.user not in members:
        sys.exit(f'{args.user} steht nicht unter "users" in {args.config}.')
    if args.command == 'revoke':
        secrets_for(args.state, args.user, rotate=True)
        print(f'Neue Schlüssel für {args.user}. Nach einem Neustart von cuntrol.service sind alle Geräte abgemeldet.')
        return
    secrets_for(args.state, args.user)
    link = create_invite(args.state, args.user, args.origin)
    out = args.state / 'users' / f'{args.user}-invite.txt'
    _write_private(out, link + '\n')
    print(f'Einmal-Link für {args.user} ({INVITE_DAYS} Tage gültig) liegt in {out}')


if __name__ == '__main__':
    main()
