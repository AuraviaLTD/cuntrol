# Instructions for tasks that publish Cuntrol cards

Cuntrol is a view over explicit checkpoint records. It does not read full task
transcripts and does not generate its own summaries. Give each existing task that
owns a card an instruction like the following, adapted to the record directory and
visibility boundary of the deployment:

```md
At a meaningful, verified checkpoint in this task, update its stable Cuntrol JSON
record atomically. Keep the record ID and owning task ID stable.

- `title`: practical objective.
- `outcome`: verified change or current verified state.
- `waiting_on`: the specific unmet dependency and who can resolve it, if any.
- `next`: the follow-up after that dependency or result.
- Use `status`, `needs_owner`, `urgency`, `due_at`, `choices`, `actions` and
  `depends_on` only when they are explicit and current.
- Before offering a send/no-send choice for a prepared message, put its complete
  body in `mail_preview` and supply `mail_from`, `mail_to`, `mail_subject` and
  `mail_status`. The owner must be able to verify the exact sender, recipient,
  subject, full text and current delivery state inside Cuntrol.

Do not infer completion from an attempted action, a draft, a queued request, or a
healthy probe. Do not rewrite the checkpoint for unchanged state, do not copy the
task transcript, and do not start a separate summarization task. Keep private or
customer information in a private source; team records must be safe to share.

If an instruction arrives through Cuntrol, continue this existing task. After a
material verified result, update the relevant checkpoint; do not create duplicate
cards for the same objective.
```

Use the [record format](record-format.md) for the exact JSON schema and validation
rules. The task's model and reasoning level remain the responsibility of the agent
host; Cuntrol neither selects nor invokes a model to create these records.

## When to publish

Publish after a real state change, a newly verified blocker, a decision that needs
the owner, or a completed bounded package. Leave a card unchanged when nothing
material changed. This keeps the inbox useful without creating background model
work just to refresh prose.
