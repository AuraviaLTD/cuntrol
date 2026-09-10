# Architecture

Curated files → deterministic importer → SQLite revisions/read-state/replies →
loopback HTTP API + SSE → browser inbox, Kanban and decision forms.

Reply → revision validation + durable unique ID → allowlisted Desktop owner
lookup → one start/steer request → durable receipt → visible result.

No model is invoked to render, summarize, poll, deduplicate or route a click.
Only an actual user instruction or its immediate-action result reaches the existing agent. No new supervisor,
cron, execution worker or independent agent context is created.

The filesystem source watcher runs every three seconds and only emits a browser
event when a revision or source health changes. It does not poll agent status.
A malformed/unreadable source keeps the last snapshot and blocks actions until
freshness can be established. SQLite transactions serialize acknowledgements
and reply creation. Unknown sends are never automatically retried, including
after a process restart. An identical reply cannot be resent under a new ID
while an earlier send is delivered, sending, or unknown.

Immediate action → durable event and bound owner/card context → native execution
or browser opening report → saved outcome → one delivery per event and owner.
The existing watcher collects native completion and drains only pending action
results. Opening is immediate; result delivery happens asynchronously. Results
use separate tables, so they neither answer a card nor disappear behind an earlier
reply. A running dialog shares its event across simultaneous clicks. Only confirmed
CLI unlock fans out to other registered dependents. A restart marks interrupted
execution/dispatch unconfirmed; it does not repeat an action or ambiguous send.

Private state is excluded from the checkout. The application serves exactly
registered static files and allowlisted API routes; it is not a filesystem server.
The optional usage adapter reads one configured private schema-v1 snapshot and serves
only sanitized, bounded fields through the authenticated read-only `/api/usage` route.
Collection, account switching and reset-credit actions remain outside Cuntrol.
The browser uses text escaping for source content; no Markdown/HTML from a
record is executed. The owner session key persists privately across restarts; CSRF rotates on restart.
Delete the private session-key file and restart to revoke existing browser sessions.
