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
one on the card sends that exact text immediately. In the modal it only fills
the editable reply field.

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

## Separate facts, dependency and next step

`outcome` contains verified progress; `waiting_on` names the unmet dependency;
`next` describes the follow-up work. Do not paraphrase the same request in all
three fields. Worksignal displays the waiting reason on the card and removes
exactly repeated sentences while preserving the complete modal/source text.

## Immediate actions

Records may include `actions: ["unlock-bitwarden", "open-owner"]`. These are IDs,
never commands. The private deployment config separately registers each ID:

```json
{
  "actions": {
    "unlock-bitwarden": {"kind":"unlock_bitwarden", "label":"Bitwarden entsperren"},
    "open-owner": {"kind":"open_task", "label":"Zuständige Aufgabe öffnen"},
    "open-login": {"kind":"open_url", "label":"Anmeldeseite öffnen", "url":"https://example.org/login"}
  }
}
```

Only these implemented kinds are supported. Unknown IDs/kinds and non-HTTPS or
credential-bearing URLs are omitted. Commands never come from records, HTTP or
model text. Native actions require authenticated, CSRF-protected, current-revision
POSTs. `unlock_bitwarden` starts `rbw unlock` with its configured native pinentry;
no password is collected or stored by Worksignal. It runs on the serving desktop,
including when clicked on a phone. A second click shares the pending dialog.
`open_task` opens the existing allowlisted Desktop task without sending a message.
`open_url` opens the exact registered page in the user's browser.

Do not present opening a dialog as authentication, delivery or task completion.
Keep action IDs current with the blocker; remove obsolete unlock/login actions.
No model inference occurs on these immediate action paths.
