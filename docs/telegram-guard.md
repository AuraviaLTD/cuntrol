# Telegram guard

`cuntrol-telegram-guard.timer` checks every connected Telegram group every two
minutes, without a model call and without sending anything. Healthy means that
messages are answered, not only that services run:

- receiver and worker run and their heartbeats are fresh; no foreign webhook;
- each group is bound and verified, and the bot is a member;
- each group has somebody to answer: its Claude session can start (binary and
  repository exist), or without a session its Paperclip owner is not paused;
- the last message was answered, nothing is queued for over three minutes, no
  run lasts over four hours, waiting for Claude lasts under 30 minutes, and no
  message of the last day lacks a confirmed delivery.

When a service is stopped and host capacity is green, the guard starts it. All
findings are one private card, "Telegram-Gruppen überwachen". It asks the owner
only for what nobody else can do: add the bot again, or connect a group again
after its members changed. The card closes after recovery.

The Bot API cannot reveal a message that Telegram never delivered to the bot.
Each addressed message gets a status message at once; if it does not, use
`/ask@cuntrol_bot <request>` or reply to a bot message.
