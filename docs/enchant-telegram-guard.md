# Enchant Telegram guard

`cuntrol-telegram-guard.timer` checks the private Enchant bot route every two
minutes without starting an AI task. It verifies that the receiver and worker
are systemd-owned, their SQLite heartbeats are fresh, the configured bot is
still a member of the bound Enchant group, no competing webhook exists, and
received jobs or outgoing replies have not stalled. An uncertain Telegram send
is **never retried automatically**, since Telegram may already have delivered it.
The one-shot check has a 90-second systemd deadline so a stuck provider call
cannot prevent later timer runs indefinitely.

When a service is stopped and host capacity is green, the guard starts it.
Technical problems remain in the private project work view, without asking the
owner to act. Only removal of the bot from the Enchant group creates an owner
blocker. The card closes after recovery. The timer stays silent when health is
unchanged.

The Bot API cannot reveal a group message that Telegram never delivered to the
bot. Each addressed message must receive a bot acknowledgement. If one does not,
use `/ask@cuntrol_bot <request>` or reply directly to a bot message; those
paths are covered by Telegram privacy mode. A fully automatic check of every
ordinary group message would require changing the bot's privacy scope or a
separate user-session listener, neither of which this guard enables.
