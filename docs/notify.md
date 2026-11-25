# `cuntrol notify`: one channel to the owner

Replaces `happy notify` (23 Nov 2026, consolidation plan phase 1). Every question
for Veit becomes a private Cuntrol card; the cockpit's FCM loop wakes the Android
app, which shows it under "Für mich" and opens exactly that card on a tap.

```sh
cuntrol notify -t helio-web -p "Migration löscht Spalte X – ok? Empfehlung: ja"
cuntrol notify -t HELIO -p "Antwort von …" --url https://mail.google.com/… --details - --key sellbird-…
cuntrol notify -t Cuntrol -p "Nice to know …" --priority low   # Egal: folded away, no push
cuntrol notify --done KEY        # close a card
cuntrol notify --list            # open notify cards
```

- `~/.local/bin/cuntrol` (from `bin/cuntrol`) runs `cuntrol/notify.py`, installed
  as `~/.local/share/cuntrol-notify/notify.py`, with the cockpit's venv. It
  imports `cuntrol.sources` from the live tree, so a card is checked by the same
  reader the cockpit runs.
- Records go to `~/.local/state/cuntrol-notify/records`, a private source in
  `config.json` with `"replies": false`: a card never inherits the Codex
  `intake_thread` and offers no choices. Card ids start with `notify-`.
- Each record is validated alone before an atomic write (one invalid file would
  mark the whole source stale). Exit 1 means nothing was written.
- By default the command waits up to 45 s until the cockpit imported the card
  and the push loop noted it, and checks the cockpit journal for `app push:`
  failures (exit 3). `--no-wait` for scripts that write several cards.
- `--priority urgent|normal|low` (also `--prio`): Dringend on top, Normal (default),
  Egal folded away at the bottom of "Für mich" without a push. A low card waits
  only for the import (exit 0 once the cockpit has it). `--urgency` still works and
  also takes `critical`.
- `--key` makes a card idempotent: same key, same card; only a changed title or
  next step rings again (`AppPush` key: id, title, next, choices).
- A card from a Claude Desktop session names its chat (`CLAUDE_CODE_HOST_SESSION_ID`).
  The answer is given in that chat; the inbox already lists its `wrap_up` questions.
- Closing: archive the card in the app or cockpit (works without a thread), or
  `--done`. Done cards are removed from the folder after 7 days.

Writers on srv0 (23 Nov 2026):

| Source | How | Card |
|---|---|---|
| Claude sessions | `cuntrol notify` (see `~/.claude/CLAUDE.md`, "Erreichbarkeit") | question, chat named |
| Phantasia bridge (`owner_bridge.py`) | `cuntrol notify --key phantasia-…` | failed send, bounce, Instagram 24 h, link to the Chatwoot case. Questions, to-dos and outages come from the inbox feeder as before |
| Sellbird (`~/git/outreach/reply-alert.py`) | `cuntrol notify --key sellbird-<install>-<conversation>-<n>` | answer text, lead, install with dashboard, Gmail thread link (`authuser=veit@auravia.ltd`) |
| Paperclip (`cuntrol-paperclip-read`, `host_sync.py`) | own projection, not this command | `paperclip-attention-owner_issue-<id>` for tickets `blocked`/`in_review` assigned to the owner; board approvals |

The push carries no content: Google sees that a message arrived, never which.
Delivery proof is the op ledger (`~/.local/state/cuntrol/app-ops.sqlite3`): a
`seen`, `archive` or answer op for the card, sent by the phone.
