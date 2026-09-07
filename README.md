# Worksignal

A quiet, actionable overview of work already happening in your agent tools.
See the latest outcome, what changed since your last check, and what needs your
answer. Keep your existing agents, permissions, and scheduler.

**Local alpha.** The application works without an AI API or frontend build step.
Python 3.11+ and a modern browser are sufficient. No analytics, CDN, web fonts,
external scripts, paid service, or background inference.

## Try it

From this checkout:

```sh
python3 -m worksignal.server --config examples/demo.json --state /tmp/worksignal-demo --port 18882
```

Open `http://127.0.0.1:18882`, and enter the key from
`/tmp/worksignal-demo/access-token`. Demo answers are explicitly simulated and
never reach an agent. Use a private persistent directory for real work.

## What works

- Attention inbox, Kanban, project drilldown, search and unread filter.
- Persistent revision-based read state and changes since acknowledgement.
- Clear distinction between seen, blocked, sending, delivered and unknown.
- Decision choices and free-text replies, saved drafts, durable receipts.
- Source updates streamed to the browser without another model invocation.
- Optimistic revision checks, idempotent sends, no retry after ambiguous delivery.
- Light/dark themes, keyboard controls, responsive layout and reduced motion.
- Optional experimental adapter to the **existing Codex Desktop task owner**.
  It does not spawn a CLI or resume/steal a task from another process.

## Connect existing work

Keep the deployment config and runtime database **outside this repository**.
Configure explicit directories of curated JSON checkpoint records. See
[the record format](docs/record-format.md). Existing Notion checkpoint files can
be read directly; this app does not become another Notion writer.

```json
{
  "title": "My workspace",
  "sources": [{"name": "Team checkpoints", "path": "/private/checkpoints", "visibility": "team"}],
  "desktop": {
    "socket": "/private/codex/ipc/ipc.sock",
    "allowed_threads": ["explicit-task-id"]
  }
}
```

Only explicit task IDs can receive replies. A reply steers existing work. When
the owner explicitly reports that its active turn ended before submission, the
adapter starts a turn in that same task with its existing settings. An unavailable
owner is shown as a delivery blocker. Every other unconfirmed send stays unknown:
inspect the task before resending. Receiving a reply never marks work completed.

## Privacy and release boundaries

This version is a **single-owner localhost application**, not a multiuser SaaS.
It binds to loopback and validates Host, Origin, a private session cookie and a
CSRF token. All configured records are visible to that owner. Do not expose it
through a public reverse proxy. Team and private sources must be separate;
filtered views do not create access control. A team deployment must use only
team sources until real per-user authentication and authorization are added.

The Desktop adapter uses a locally observed, version-sensitive internal IPC
interface, not a supported public integration. It is isolated in `desktop.py`
and disabled unless explicitly configured. Do not advertise compatibility with
other releases without a canary. No proprietary app code is included.

This UI shows curated checkpoints. It does not autonomously repair failed
agents or discover every hidden provider error. Agent owners must publish a
checkpoint when work advances or becomes blocked. Missing/stale evidence is
not proof of active work. Runtime-wide failure ingestion and a supported remote
transport are follow-up work, not claimed features.

## Development

```sh
python3 -m unittest discover -s tests -v
node --check worksignal/web/app.js
```

Keep fixtures fictional and machine-specific configuration outside Git. See
[reuse decisions](docs/reuse.md) and [architecture](docs/architecture.md).
MIT licensed; working product name, not a trademark clearance.

The optional browser suite uses Playwright from your development environment:
`node tests/browser.cjs`. Set `WORKSIGNAL_CHROME` to an existing Chromium binary
if desired. It starts and cleans up a separate demo server and saves fictional
screenshots under ignored `output/`.

For a convenient private launch, run `python3 -m worksignal.launch --state
/path/to/private/state` and open its two-minute, single-use link. The normal
localhost URL works in that browser afterward. No long-lived key goes in the URL.
