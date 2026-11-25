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
Optional: `waiting_on`, `evidence`, `parent_id` (the containing Project record),
`depends_on` (explicit prerequisite record IDs).
The `choices` field is a list of at most eight short answer strings. Every choice
must be a complete instruction about this record only. Do not combine decisions
for sibling records, even when they share a `thread_id`; give each card its own
next step and choices. Selecting
one on the card sends that exact text immediately. In the modal it only fills
the editable reply field.

If a card asks the owner to review an existing draft, document, email or provider
page, include a usable link to that exact item in an attachment `sources` entry.
Do not refer only to an internal ID or to evidence that the UI does not expose.

Mail records may use `source_url` for the exact Gmail HTTPS deep link. Cuntrol
shows it on the overview card and in the detail view. A genuinely short message
may additionally include its complete plain-text body as `mail_preview` (at most
12,000 characters). `mail_preview` is accepted only for `kind: "Mail"`; HTML and
raw threads are unsupported. Keep private mail in a private source and do not
copy it into a team-safe record.

A card that asks the owner whether to send a prepared message must make the
message reviewable in Cuntrol itself. Supply all of `mail_from`, `mail_to`,
`mail_subject`, `mail_status` and the complete body in `mail_preview`.
`mail_status` is one of `draft`, `approved`, `sending`, `sent`, `failed` or
`unknown`. Cuntrol rejects incomplete structured mail metadata instead of showing
an ambiguous send choice. Use a private source when any recipient or message
content is private. A plain-text `details` field (up to 12,000 characters) can
hold other owner-facing review context; object-shaped internal evidence stays
out of the UI.

Private records belong in a distinct source configured with `visibility:
private`. The local owner may view both. Team sources must set `team_safe:
true`; visibility mismatches fail closed. The importer emits only allowlisted
fields and ignores source-file paths, hashes, raw mail and transcripts.

Write JSON atomically. Existing records are not rewritten by Cuntrol.
Changed fields create a revision. Acknowledgement stores a per-viewer revision
and sequence, independently from task status. A changed source invalidates an
old action even before the next watcher interval. Read-state storage supports
viewer identifiers, but the local alpha only authenticates one owner.

## Urgency and explicit deadline

`urgency` is optional and accepts exactly `normal`, `urgent`, `critical` or `low`.
Missing urgency means normal. The importer does not infer it from `status`,
`needs_owner`, an existing `priority` field or the card's prose. It does not
rewrite existing records. Snapshots supply the normal default without changing an
existing stored revision or read state.

Cuntrol shows three priorities (`cuntrol/priority.py`): `critical` and `urgent`
are **Dringend** (on top; `critical` alone can become **Heute kritisch** with a
deadline), `normal` is **Normal**, `low` is **Egal**. "Für mich" folds Egal cards
away at the bottom; they are not counted in badges and never ring the phone or
the desktop. The owner can set a card's priority by hand (`POST /api/priority`
with `card`, `revision`, `priority`; app op `priority` with the level in `text`).
That is viewer state like archived and seen: it survives source rewrites, leaves
the card's revision alone and applies to the card's whole attention group.
Choosing the source's level removes it. Snapshots carry `priority` (shown),
`priority_source` and `priority_manual` (the hand-set level or null).
A server older than this rejects a whole source that contains `urgency: low`.

`due_at` is an optional explicit deadline, for example
`"2026-09-09T18:00:00+03:00"` or `"2026-09-09T15:00:00Z"`. Include a calendar
date, `T`, hours/minutes and a timezone (`Z` or `±HH:MM`); seconds and up to six
fractional digits are optional. The absolute instant must be from 1970 through
2100. Date-only values, local times without a timezone and impossible dates are
rejected. Omit the field or use null to remove a deadline.

The importer normalizes deadlines to UTC ISO8601 with `Z`, and explicit urgency
or deadline changes participate in the card revision. Equal instants written
with different timezone offsets normalize identically. The browser displays the
deadline in its local timezone and determines today's and overdue items there;
the importer does not change urgency when time passes. Invalid urgency or
deadline fields stop import and provide a field-specific message without
including private card contents or filesystem paths.

## Structured results

An optional `attachments` list puts concrete results alongside the card's outcome.
Publish a curated comparison, measured values or an explicitly selected image;
do not attach transcripts, raw mail or an entire operational report containing
private details. A team record's `team_safe: true` also covers its attachments.

```json
{
  "attachments": [
    {
      "type": "table",
      "title": "Provider comparison",
      "columns": ["Provider", "Monthly estimate", "Basis"],
      "rows": [["Example provider", "EUR 25", "Illustrative, including storage"]],
      "caption": "Example data, not a current commercial offer.",
      "sources": [{"label": "Official pricing", "url": "https://example.org/pricing"}]
    },
    {
      "type": "metrics",
      "title": "Verified pilot",
      "items": [{"label": "Successful checks", "value": "12 / 12", "detail": "Current pilot only"}]
    },
    {
      "type": "image",
      "title": "Measured result",
      "path": "assets/pilot-chart.png",
      "alt": "The pilot measurements plotted by run",
      "caption": "Chart exported from the verified pilot data."
    },
    {
      "type": "video",
      "title": "Short verified clip",
      "path": "assets/pilot-clip.mp4",
      "alt": "A short video of the verified pilot result",
      "caption": "Click play to view the original clip."
    }
  ]
}
```

Each card supports at most eight attachments. Titles are optional plain text up
to 120 characters; captions up to 1,000. Tables contain 1–10 text column headings
(80 characters each), 1–50 rows and exactly one cell per column. Cells contain
only text, finite numbers, booleans or null, normalized to display strings of at
most 500 characters. Metrics contain 1–12 items with a required `label` (80
characters), scalar `value` (120) and optional plain-text `detail` (300).
Malformed or oversized attachments fail source import instead of silently
truncating a result. HTML, executable content and nested objects are unsupported.

Every attachment may include at most eight `sources`, each with a required
plain-text `label` (120 characters) and an HTTP/HTTPS `url` (2,000). Credentials,
control characters and other URL schemes are rejected. Source links are not
fetched by the importer or loaded as images; they open only after a user click.

Image and video paths must begin with `assets/` and resolve beneath that source directory,
for example `/private/team-records/assets/pilot-chart.png` for a record in
`/private/team-records/`. Absolute paths, parent traversal, symlink components,
hard-linked files and remote URLs are rejected. Use PNG or JPEG of at most 5 MiB,
at most 8,192 pixels per side and 16 million pixels overall. Videos use native
browser controls, never autoplay, and load metadata only until play. They must be
MP4 containers up to 64 MiB. Images require
plain-text `alt` of 1–300 characters. Create the image first, then atomically
publish the record referencing it. Keep private images in the private source's
own `assets/` directory.

Snapshots replace image and video paths with opaque same-origin URLs, dimensions
where applicable and the supplied display text. These URLs require the existing authenticated owner
session, match the owning record's team/private scope and are served without
browser caching. No filesystem path is sent to the browser. Image content is
bound to the card revision; replacing a file changes its URL and revision, and
old URLs stop serving. Removing a card or changing its scope also revokes the
previous URL. This preserves source separation within the existing single-owner
account; it does not introduce multiuser authorization.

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
three fields. Cuntrol displays the waiting reason on the card and removes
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
model text. `unlock_bitwarden` and `open_url` require authenticated,
CSRF-protected, current-revision POSTs. `unlock_bitwarden` starts `rbw unlock` with its configured native pinentry;
no password is collected or stored by Cuntrol. It runs on the serving desktop,
including when clicked on a phone. A second click shares the pending dialog.
`open_task` opens `codex://threads/<task-id>` on the browser device that clicked
the action. It never starts an application on the host serving Cuntrol, so the
two can run separately.
`open_url` opens the exact registered page in the user's browser.

Do not present opening a dialog as authentication, delivery or task completion.
Keep action IDs current with the blocker; remove obsolete unlock/login actions.
No model inference occurs before opening the dialog or page. The terminal result
of an unlock or page action is then automatically sent to the initiating existing task, with the card
and owner bound at the time of the click. This includes failure and cancellation;
opening a page only asks the task to check access, never claims authentication.
With `resume_after_unlock: true`, confirmed CLI unlock also reaches the other
matching owners, once per event and owner. A running native dialog is shared.

SQLite stores action results and delivery receipts independently from user answers.
They remain visible after a checkpoint changes or removes its action buttons, and
do not mark the card answered or done. Repeated HTTP requests reuse their action
UUID. A restart preserves pending results; interrupted execution or dispatch is
marked unconfirmed, never blindly repeated. Confirmed non-delivery can retry the
saved message without re-running the action. No credentials or login URLs enter
the result message.


## Dependencies and attention

`parent_id` links an execution record to its explicit `kind: Project` record.
The graph displays this as a solid, labelled Project → Task arrow. The parent
must be visible in the same scope and belong to the same project. For records
managed by another writer, deployment config may supply the same relationship
through `parent_hints`, keyed by child record ID. It does not create a blocker.

`depends_on` contains prerequisite **record IDs**, never task-owner IDs or prose.
An arrow runs from the prerequisite to the dependent task. Shared project
membership is a different edge; sharing a Desktop owner creates no dependency.
Update or remove these IDs when the waiting reason changes. Unknown targets and
self-links do not create graph edges. Cycles are displayed without recursive traversal.
The graph merges a project's sole `kind: Project` checkpoint into its project node;
multiple genuine project-level records remain separate rather than being guessed away.

For existing records, deployment config can seed `dependency_hints` by record ID:
`{"waiting_sha256": "SHA256 of the exact UTF-8 waiting_on text", "ids": ["prerequisite-id"]}`.
Hints expire when that waiting text changes. Source `depends_on` is preferred for
ongoing maintenance. No dependencies are inferred from shared owners or keywords.

The rotating border means the last published status is `In Progress`, not a live
agent heartbeat. Publish `Waiting` when execution pauses. Motion respects the
browser's reduced-motion setting. Connected open dependencies group blockers in
the inbox; red graph nodes and directional arrows identify blocked paths.

New unread blockers briefly glow red in the graph. The highlight does not replay
on ordinary outcome/timestamp updates within that page session. No dialog opens
automatically: details and the composer open only after a click. In Progress cards
and graph nodes also have a clearly rotating corner indicator. Reduced motion
keeps the status visible without animation.

Private sources are shown under **Privat · Mail & Alltag**, with separate filters,
counts and graph. This is visual separation within a single
owner account, not multiuser authorization. All configured records are accessible
to that authenticated owner. A source may use `kinds: ["Mail", "Execution"]` to
load current assistant records without historical decision mirrors. Future triage
questions use the same stable private records, `needs_owner`, `waiting_on` and
real `choices`; no additional scheduler or model is needed.
