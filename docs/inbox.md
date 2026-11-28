# Inbox

One card per open owner question, answered or opened with one tap, with push
notifications on Windows and Android. It runs next to the cockpit as its own
small server, so a tunnel can expose the inbox without exposing the cockpit.

## Parts

- `cuntrol-inbox-feeder` (`cuntrol/inbox_feeder.py`) writes the cards, once a minute:
  - **Claude Desktop:** every `wrap_up` question and every `AskUserQuestion`
    question of a chat becomes its own card, plus one parent card per chat with
    its latest summary. A later message typed by the owner, or the tool's
    answer, closes a card; injected turns (other sessions, schedules) do not.
    A question the same chat also sent as `cuntrol notify` (as
    `~/.claude/CLAUDE.md` asks) gets no card: the notify card in "Für mich"
    carries the key and the recommendation, and an answer on it wakes the chat
    too. "Also sent" means a notify card of that chat, in any state, created
    within `notify_same_minutes` (default 5) of the question; within
    `notify_window_minutes` (default 120) one that carries most of the
    question's words; later an open one that does. Questions further than a few
    minutes from a notify card were mostly other questions (measured 21–28
    Nov), hence the words. `--priority low` result messages ask nothing and do
    not count. The feeder status reports the hidden open questions as
    `claude_as_notify`.
    Reads the app's local session index and transcripts. Both formats are
    undocumented and may change with an app update; the status file then
    reports the error and the previous cards stay.
  - **Phantasia:** open owner questions from Chatwoot through the existing
    `owner_bridge.py` (read-only). Answered questions stay one day as done.
- `cuntrol-inbox` (`cuntrol/inbox.py`) serves `/inbox/` on `127.0.0.1`:
  - Phantasia: option buttons (tap, then tap again to confirm) and free text.
    The server calls the decision page with the token stored for that card. A
    client never sends a URL or token. One attempt only; an unclear result is
    never retried and the card links to the decision page instead.
  - Claude: "Auf srv0 öffnen" brings the exact chat to the front of Claude
    Desktop on this host (`claude-desktop claude://claude.ai/epitaxy/<id>`).
    A `wrap_up` question is also answered on the card while its chat waits
    through the Cuntrol Stop hook (below): the card then shows the options and a
    text field (`answerable`), and the answer wakes the chat. Without a waiting
    hook (older chats, `AskUserQuestion`, which stops the chat mid-turn) the
    answer is given in the chat, and the card says why (`answer_note`).
  - Web Push (VAPID, RFC 8291; needs the `cryptography` package): new
    questions are pushed to subscribed browsers; open support decisions are
    reminded every `remind_hours` outside `quiet_hours`. A newly subscribed
    device starts quiet. Tapping a notification opens the card.

## Answers on Claude cards (Stop hook)

Nothing outside Claude Desktop can type into a chat, but a Claude Code hook can
wake one. `bin/cuntrol-claude-wait` runs as an `asyncRewake` Stop hook
(`cuntrol/claude_wait.py`). When a turn ends with an open `wrap_up` question,
or the chat has open `cuntrol notify` cards (`chat=local_…` in their evidence),
it registers as the chat's waiter under `~/.local/state/cuntrol-inbox/claude/`
and waits in the background. It runs only for the chat's own Claude session
(the Desktop session index names the hook's `session_id`); a `claude` started
from a chat's shell inherits the chat id and is ignored.

- The inbox writes the answer (`/inbox/api/answer`, app op `inbox_answer`) into
  `answers/<tool_id>.json` only while that waiter waits for exactly this
  question, after login, CSRF and the instance check. The folder is 0700, the
  files 0600; the waiter trusts nothing else.
- The waiter claims the answer once, writes `delivered/<tool_id>.json` and
  exits; only its own code becomes 2, which wakes the chat. Claude Code shows a
  wake as a background notification, never as the owner's words, so the wake
  text carries no answer. It only says that one is there and how to fetch it:
  `cuntrol notify --answer <tool_id>` (or the notify card's key), the command
  the owner's instructions name for his answers.
- The card shows "Zugestellt", and the feeder closes the question: a wake turn
  (its text starts with `Neue Antwort in Cuntrol`) closes the chat's open
  `wrap_up` questions like a message in the chat, so a notify answer also
  closes the matching wrap-up card. An answer the waiter has not picked up
  within 8 s reads as handed over, not delivered; it goes to the chat when it
  waits for that question again.
- A notify answer (stored in the cockpit's `replies`) wakes the chat too, unless
  the chat already read it with `cuntrol notify --answer` before its turn ended.
- The waiter stops without a word when the chat moves on by itself (a new
  message or another wake), when its Claude process is gone, or after 96 hours.
  Every other outcome, errors included, exits 0 and wakes nobody. Log:
  `~/.local/state/cuntrol-inbox/claude/wait.log`.

Settings entry in `~/.claude/settings.json` (chats started after the entry get
it):

```json
"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/home/veit/git/cuntrol/bin/cuntrol-claude-wait",
  "asyncRewake": true, "timeout": 349200,
  "rewakeMessage": "Cuntrol-Stop-Hook:", "rewakeSummary": "Antwort aus Cuntrol"}]}]}
```

To remove it, delete that entry (or restore the backup taken before it was
added). Cards then fall back to "Auf srv0 öffnen".

## Configuration

`~/.config/cuntrol/inbox.json`, private (mode 600):

```json
{
  "feeder": {
    "records": "/home/me/.local/state/cuntrol-inbox/records",
    "state": "/home/me/.local/state/cuntrol-inbox/feeder",
    "claude": {"enabled": true, "days": 14},
    "phantasia": {"enabled": true, "bridge": "/path/to/phantasia/owner_bridge.py"}
  },
  "server": {
    "state": "/home/me/.local/state/cuntrol-inbox/server",
    "records": "/home/me/.local/state/cuntrol-inbox/records",
    "feeder_status": "/home/me/.local/state/cuntrol-inbox/feeder/status.json",
    "port": 18890,
    "origins": ["https://inbox.example.org"],
    "vapid_subject": "https://example.org",
    "phantasia_decide_url": "https://n8n.example.org/webhook/phantasia-v2-decide",
    "chatwoot_case_url": "https://support.example.org/app/accounts/1/conversations/",
    "remind_hours": {"phantasia": 3},
    "quiet_hours": [23, 8]
  }
}
```

`origins` lists extra HTTPS addresses (for example a tunnel). Local access via
`http://127.0.0.1:<port>` always works.

To show the same cards in the cockpit, add the records folder as a source with
`"replies": false`, but only once the cockpit itself runs code that knows this
option. An older cockpit ignores it, and every card would inherit the Codex
`intake_thread` and offer a reply into Codex:

```json
{"name": "Posteingang", "path": "/home/me/.local/state/cuntrol-inbox/records", "visibility": "private", "replies": false}
```

## Login

`cuntrol-inbox --config inbox.json --pair http://127.0.0.1:18890` prints a
one-time link valid for 15 minutes. `--show-token` prints the access key for
the login form. Sessions last 30 days (cookie limited to `/inbox`).

## Running

Normally the cockpit serves the inbox: add the `server` section of
`inbox.json` as `"inbox"` to Cuntrol's `config.json`. The cockpit then serves
`/inbox/` with its own login and CSRF token, shows a Posteingang entry with a
badge, and runs the push loop. Run only the feeder timer next to it
(`systemd/cuntrol-inbox-feeder.{service,timer}`). Do **not** also run
`systemd/cuntrol-inbox.service`: both would write the same state file. The
standalone server is for running the inbox without the cockpit.

Answers, hidden cards and pushes belong to one question instance (card id plus
Phantasia token). Phantasia reuses a case's question id when it asks a follow-up
after an owner answer, so a follow-up opens again and shows the earlier answer.
The units use `~/git/cuntrol/.venv`. Push needs the `cryptography` package in
that environment (for example a venv created with `--system-site-packages`
on a host that has `python3-cryptography`); without it the inbox works and
simply offers no notifications.
Push needs a secure origin: `http://127.0.0.1` on this host, or an HTTPS
tunnel for other devices. Phones and Windows browsers outside RDP need the
tunnel before they can subscribe.
