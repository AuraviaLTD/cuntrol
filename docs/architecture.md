# Architecture

Curated files → deterministic importer → SQLite revisions/read-state/replies →
loopback HTTP API + SSE → browser inbox, Kanban and decision forms.

Reply → revision validation + durable unique ID → allowlisted Desktop owner
lookup → one start/steer request → durable receipt → visible result.

No model is invoked to render, summarize, poll, deduplicate or route a click.
Only an actual user instruction reaches the existing agent. No new supervisor,
cron, execution worker or independent agent context is created.

The filesystem source watcher runs every three seconds and only emits a browser
event when a revision or source health changes. It does not poll agent status.
A malformed/unreadable source keeps the last snapshot and blocks actions until
freshness can be established. SQLite transactions serialize acknowledgements
and reply creation. Unknown sends are never automatically retried, including
after a process restart. An identical reply cannot be resent under a new ID
while an earlier send is delivered, sending, or unknown.

Private state is excluded from the checkout. The application serves exactly
three static files and allowlisted API routes; it is not a filesystem server.
The browser uses text escaping for source content; no Markdown/HTML from a
record is executed. The owner session key persists privately across restarts; CSRF rotates on restart.
Delete the private session-key file and restart to revoke existing browser sessions.
