# Checkpoint records

One stable record per project or execution package, not per tool call. Authors
publish outcomes as part of their existing work. No separate summarizer.

```json
{
  "id": "task:sample-print",
  "title": "Choose the packaging color",
  "project": "Demo Studio",
  "kind": "Execution",
  "status": "BLOCKER",
  "outcome": "Both samples passed the print test.",
  "next": "Choose the color for the production sample.",
  "needs_owner": true,
  "choices": ["Sage", "Warm white"],
  "thread_id": "configured-existing-task-id",
  "verified_at": "2026-09-08T00:00:00Z",
  "visibility": "team",
  "team_safe": true
}
```

Statuses: `To-Do`, `In Progress`, `Waiting`, `BLOCKER`, `Done`.
Optional: `waiting_on`, `evidence`, `depends_on` (explicit record IDs).
The `choices` field is a list of at most eight short answer strings. Selecting
one fills the reply; sending is a separate explicit user action.

Private records belong in a distinct source configured with `visibility:
private`. The local owner may view both. Team sources must set `team_safe:
true`; visibility mismatches fail closed. The importer emits only allowlisted
fields and ignores source-file paths, hashes, raw mail and transcripts.

Write JSON atomically. Existing records are not rewritten by Worksignal.
Changed fields create a revision. Acknowledgement stores a per-viewer revision
and sequence, independently from task status. A changed source invalidates an
old action even before the next watcher interval. Read-state storage supports
viewer identifiers, but the local alpha only authenticates one owner.

For a one-time readable migration, deployment config may supply a `presentation`
map keyed by record ID. Each entry must carry `source_hash`, the SHA256 of the
original JSON serialized with sorted keys and Unicode preserved, and optional
`title`, `outcome`, `next`, `waiting_on`, `choices`. The importer applies it only
while that exact record matches. Original text remains available in details;
any source change automatically invalidates the presentation. This is explicit
editorial copy, not a generated or continuously running summarizer. Keep it in
private deployment config. New checkpoint authors should write clearly directly.
