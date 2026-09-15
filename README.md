# Cuntrol

A quiet, actionable overview of work already happening in your agent tools.
See the latest outcome, what changed since your last check, and what needs your
answer. Keep your existing agents, permissions, and scheduler.

**Local alpha.** The application works without an AI API or frontend build step.
Python 3.11+ and a modern browser are sufficient. No analytics, CDN, web fonts,
external scripts, paid service, or background inference.

## Try it

From this checkout:

```sh
python3 -m cuntrol.server --config examples/demo.json --state /tmp/cuntrol-demo --port 18882
```

Open `http://127.0.0.1:18882`, and enter the key from
`/tmp/cuntrol-demo/access-token`. Demo answers are explicitly simulated and
never reach an agent. Use a private persistent directory for real work.

## What works

- Attention inbox, Kanban, interactive project network, search and unread filter.
- [Size-aware graph layout](docs/graph-layout.md): project hubs stay on a circle;
  each complete child group gets reserved space based on its measured labels.
- Card choices send immediately; choices inside the detail dialog only fill the
  editable answer field. Ctrl/Cmd+Enter sends the form. Confirmed replies appear
  in a separate answered view.
  Confirmed replies hide the current blocker from attention; uncertain delivery
  stays visible. A new source revision can require attention again.
- Persistent revision-based read state and changes since acknowledgement.
- Clear distinction between seen, blocked, sending, delivered and unknown.
- Decision choices and free-text replies, saved drafts, durable receipts.
- Waiting reasons directly on cards, with repeated sentences collapsed.
- Safe Gmail deep links directly on overview cards; curated short mail text can be shown inline.
- Explicit native unlock, task links and login-link actions without an AI call.
- Relative timestamps on cards, history and replies; exact dates in tooltips.
- Source updates streamed to the browser without another model invocation.
- Optimistic revision checks, idempotent sends, no retry after ambiguous delivery.
- Light/dark themes, keyboard controls, responsive layout and reduced motion.
- The selected view and private scope are kept in the URL, including reload and
  browser Back/Forward. `?view=graph` opens the network directly.
- Work indicators follow reduced motion by default. The work-animation switch
  under More views can explicitly turn these small spinners on or off per browser;
  `?view=inbox&motion=on` enables them and keeps that preference locally.
- Optional experimental adapter to the **existing Codex Desktop task owner**.
  It does not spawn a CLI or resume/steal a task from another process.

## Connect existing work

Keep the deployment config and runtime database **outside this repository**.
Configure explicit directories of curated JSON checkpoint records. See
[the record format](docs/record-format.md) and the ready-to-copy
[agent checkpoint instructions](docs/agent-checkpoint-instructions.md). Existing
Local checkpoint files can be read directly; this app does not become another
remote system writer.

```json
{
  "title": "My workspace",
  "sources": [{"name": "Team checkpoints", "path": "/private/checkpoints", "visibility": "team"}],
  "desktop": {
    "socket": "/private/codex/ipc/ipc.sock",
    "allowed_threads": ["explicit-task-id"],
    "state_db": "/private/codex/state_5.sqlite",
    "goals_db": "/private/codex/goals_1.sqlite",
    "history_db": "/private/codex/thread_history_1.sqlite",
    "goal_package": "/private/checkpoints/current-goal-package.json",
    "master_threads": ["explicit-project-master-id"],
    "master_names": {"explicit-project-master-id": "Readable project name"}
  }
}
```

Only explicit task IDs can receive replies. A reply steers existing work. When
the owner explicitly reports that its active turn ended before submission, the
adapter starts a turn in that same task with its existing settings. Temporary
pre-dispatch connection failures enter a durable queue. Every ambiguous send stays unknown:
inspect the task before resending. Receiving a reply never marks work completed.

## Privacy and release boundaries

This version is a **single-owner application**, not a multiuser SaaS.
It binds to loopback and validates Host, Origin, a private session cookie and a
CSRF token. All configured records are visible to that owner. Do not expose it
through a public reverse proxy. Team and private sources must be separate;
filtered views do not create access control. A team deployment must use only
team sources until real per-user authentication and authorization are added.

The Desktop adapter uses a locally observed, version-sensitive internal IPC
interface, not a supported public integration. It is isolated in `desktop.py` and `runtime.py`
and disabled unless explicitly configured. Do not advertise compatibility with
other releases without a canary. No proprietary app code is included.

The UI keeps curated project checkpoints separate from observed owner execution.
It does not autonomously repair failed agents or discover every hidden provider
error. Agent owners still publish project outcomes and blockers. Missing/stale
runtime evidence is not proof of active work.

## Development

```sh
python3 -m unittest discover -s tests -v
node --check cuntrol/web/app.js
```

Keep fixtures fictional and machine-specific configuration outside Git. See
[reuse decisions](docs/reuse.md) and [architecture](docs/architecture.md).
MIT licensed; working product name, not a trademark clearance.

The distribution, Python package, command and runtime identifiers are named
`cuntrol`. Install from a checkout with `python3 -m pip install .`; the primary
command is `cuntrol`. Launcher artwork lives in
`cuntrol/web/icon.svg`; regenerate both PNG sizes with
`python3 tools/render-icons.py` using system PyGObject, GdkPixbuf and librsvg.

The optional browser suite uses Playwright from your development environment:
`node tests/browser.cjs`. Set `CUNTROL_CHROME` to an existing Chromium binary
if desired. It starts and cleans up a separate demo server and saves fictional
screenshots under ignored `output/`.

For a convenient private launch, run `python3 -m cuntrol.launch --state
/path/to/private/state` and open its two-minute, single-use link. The normal
localhost URL works in that browser afterward. No long-lived key goes in the URL.

## Phone or another desktop, privately over Tailscale

Install and connect Tailscale on both devices in the same tailnet. Keep Cuntrol
bound to loopback. In the private config, set `remote_origin` to your exact HTTPS
Tailscale hostname (for example `https://my-computer.example.ts.net`, no trailing
slash). Restart Cuntrol, then run:

```sh
tailscale serve --bg --https=443 http://127.0.0.1:18882
```

Inspect `tailscale serve status` first if other services already use Serve. This
uses private Serve, never public Funnel. Open the resulting URL on your phone and
use **Gerät verbinden** in an already authenticated cockpit browser. Open its
five-minute, single-use link on the other device. Alternatively, enter the
existing key from `<state-directory>/access-token`. It is a Cuntrol
key, not an OpenAI API key; never put it in source control or a chat. The authenticated
session persists on that browser. Enable Tailscale DNS on the client if the hostname
does not resolve; preserve intentional custom DNS settings on managed hosts.

Authenticated snapshots renew the existing HttpOnly cookie for another 30 days,
so regularly used devices stay signed in. Service restarts and signing in on a
second device preserve the same persisted session. Cookies issued before the
product rename are validated against that same secret, replaced with the current
cookie, and removed automatically; they do not require entering the access key
again. Clearing a browser's site data still removes its login.

A connection failure shows a reconnecting state and retries read-only loading,
including during startup. Only an actual authentication rejection shows the
login form. If a restart changes the CSRF value while a tab is asleep, the server
rejects the old value before any mutation with `csrf_expired`. The browser then
loads a fresh snapshot and retries the identical request once. Other failed or
uncertain writes are never automatically replayed.

The proxy does not replace application authentication. Exact Host/Origin checks,
CSRF, and HttpOnly cookies still apply; HTTPS sessions also use Secure cookies.
All devices use the same owner account and share read state and answers. Per-device
revocation is not implemented. The serving computer must remain on; delivery also
requires the existing Codex Desktop owner. Undo the proxy with
`tailscale serve --https=443 off` and remove `remote_origin` from the config.

On Linux, set `desktop.open_unloaded` to `true` to let Cuntrol open an existing,
allowlisted task using the registered `codex://threads/…` desktop link when owner
discovery explicitly reports no loaded owner. This can change the visible Desktop
task. It never starts a separate CLI or sends a prompt until an owner is found.
Discovery is retried for a bounded period. Temporary failures before dispatch queue
the original reply or action result with increasing retry intervals, capped at five
minutes. The original message ID is reused. Changed card revisions, changed owners,
manual card archives and archived/deleted tasks stop deferred replies. Definitive
validation failures remain visible with a retry option; ambiguous sends are never
auto-retried. Observing runtime alone never opens or activates a task.
`localhost` redirects to `127.0.0.1` for browser login so these aliases reuse one
local session. Tailscale remains a separate first login per browser.

## Android / Nova Launcher

Cuntrol includes a standalone web-app manifest, launcher icons and a service
worker that only provides an offline connection message. It never caches private
cards or queues answers offline. In Chrome on Android, open the authenticated HTTPS
Tailscale URL, then use **Add to Home screen → Install**. The app remains dependent
on Tailscale and the serving desktop. This installs a full-screen cockpit; native
Android home-screen card widgets need a separate Android companion and are not
included in this release.

## Shared access and project overview

With `resume_after_unlock: true`, a successful native rbw unlock continues all
matching `unlock_bitwarden` owners once per action, grouping duplicate project/task
cards. Every immediate action also reports its outcome to its initiating task,
including cancellation, failure and browser opening. Opening a page or passing a
task link to the desktop does not confirm login or task completion.

Action results and delivery receipts are durable and separate from answers, so a
previous answer cannot suppress them and they do not resolve a blocker themselves.
Each event reaches each owner once. Uncertain delivery is never automatically
retried; a confirmed non-delivery offers a retry of the saved result only.
Browser vaults, passkeys and external account sessions are not inferred to be open.
No new scheduler or inference is used before the native dialog.

The compact spatial graph supports drag, pan, zoom and task opening. Centering
fits the whole network into view; labels stay visible and full titles appear on
hover or focus. Its edges represent project membership, explicit `parent_id`
structure directed from project to task, and explicit `depends_on` IDs directed
from prerequisite to dependent. Shared owners do not imply a dependency. Stable
deployment-only relationships can be supplied with `parent_hints`, keyed by child ID.
Optional `attention_groups` maps redundant project/execution IDs to the same group;
only the redundant project summary is suppressed from attention, while Kanban and
history retain both records.

## Machine overview

The authenticated workspace can show a compact live row for the local host,
followed by explicitly configured cluster nodes. It displays CPU clock,
CPU temperature, load averages, used/total RAM and swap. Missing readings remain
unavailable; zero swap capacity means swap is disabled. Failed reads retain their
last observation time and are visibly stale. Sampling does not redraw cards or
reset the graph, and no AI call is involved.

Enable it in private configuration (off by default, including the demo):

```json
{
  "machines": {
    "enabled": true,
    "local_name": "NUC",
    "interval_seconds": 15,
    "nodes": [
      {"id": "control-plane", "name": "Cluster · Control Plane"},
      {"id": "worker-1", "name": "Cluster · Worker"}
    ],
    "cluster": {
      "rbw_record_id": "00000000-0000-0000-0000-000000000000",
      "refresh_seconds": 30
    }
  }
}
```

Omit `nodes` and `cluster` for local readings only. The local Linux reader uses
`/proc` and CPU-specific sysfs sensors. Clock is an approximate mean of current
per-core frequencies; RAM used is total minus available (including reclaimable
cache). The hottest reported CPU sensor is used, never an NVMe/wireless sensor.

The optional existing-cluster adapter reads Kubernetes node capacity and Kubelet
Summary API with `kubectl`. Its configured rbw record must hold a base64 kubeconfig
in the password field with one embedded client certificate/key and CA, and permit
GET nodes and their stats proxy. It never creates credentials, grants permissions,
installs exporters or modifies workloads. The selected credential is validated and
kept only in process memory/memfd until expiry. Vault reads first require an unlocked
CLI and use isolated display, D-Bus and TTY settings so background acquisition cannot
use the configured desktop pinentry; interaction-required access remains unavailable.
Secrets, endpoints and raw errors never enter the HTTP response.

As an alternative to `rbw_record_id`, `kubeconfig_path` may point to an existing
owner-only mode-0600 kubeconfig; an optional HTTPS `server` overrides an unreachable
private API address after the same certificate/key validation. A `talos` block with
an owner-only `config_path`, trusted `executable` and IP `endpoint` adds the real
host 1/5/15-minute load from `/proc/loadavg`. Talos credentials are copied through
an anonymous in-memory file for each bounded read and are never returned to the UI.

This source supplies CPU utilization, RAM working set/total capacity and measured
swap usage/capacity. CPU percentage is labelled separately from 1/5/15-minute load.
Hardware clock, temperature and host load stay unavailable when not exposed by the
configured sources; they are never inferred from VM size or application metrics. Measurements
are cached independently of card revisions and served only by authenticated
`GET /api/machines`. The UI polls every 15 seconds while visible; cluster reads run
at most every 30 seconds. Browser timeouts and stale source timestamps stay visible.

## Private Codex usage

Cuntrol can read one sanitized, atomically replaced snapshot produced by a separate
usage watchdog. It does not collect account data, switch accounts, consume reset
credits or run another background collector. Configure the private deployment only:

```json
{
  "usage": {
    "snapshot": "/private/usage-watchdog/v1/snapshot.json",
    "interval_seconds": 30
  }
}
```

The schema-v1 snapshot exposes aliases, per-bucket remaining percentages and reset
times, reset-credit counts/expiry, freshness, account coverage, policy state and
bounded token-history buckets. `GET /api/usage` requires the normal private Cuntrol
session. Unknown and missing measurements remain unknown rather than becoming zero.
The dashboard derives 24-hour, 7-day and 30-day model/project comparisons only from
recorded token counts. Provider quota percentages remain authoritative for allowance;
token history does not claim exact subscription cost or quota share.

## Scope and status filters

A compact control strip combines Projects/Private with clickable counts for
attention, in-progress work, waiting tasks and unread updates. Counts follow the
selected scope plus the current search/project selection. The red scope badges
continue to show the entire scope's pending attention, even when a filter is active.
Click a selected status again, or choose **Alle**, to remove the status filter.
Scope changes retain the selected status. View, scope and status (`filter`) survive
reloads and browser back/forward in the URL. Answered/Changes have their own fixed
meaning and clear a status filter when opened; selecting a status there returns
to the inbox. Explicit inbox status filters show every matching card without the
usual additional news section. Graphs retain all tasks by default and clearly
identify an explicitly filtered view.


## Compact navigation and archive

The desktop sidebar reserves a 64px icon rail. Labels expand to 176px over the
workspace on pointer hover or keyboard focus, then collapse automatically without
moving the graph. Mobile keeps the bottom navigation. Decorative sidebar copy,
page subtitles and the repeated footer have been removed.

Cards have an archive icon and an **Archivieren** button in their detail dialog.
Archiving closes the dialog and hides the card from the normal views and counts.
**Mehr → Archiv** shows archived cards in the selected Projects/Private scope and
provides **Wiederherstellen**. Archive state is stored per viewer and stable card ID;
source updates and restarts do not undo it. Source status, owner work, replies and
local drafts are preserved. Authenticated `POST /api/archive` requires the current
card revision and a boolean `archived`; rejected requests leave the UI in place.

## Desktop delivery state

Before sending, the optional Desktop adapter reads an authenticated owner's
short-lived runtime snapshot and chooses start for idle tasks or steer for active
tasks. Calls to one owner are serialized. The snapshot must match the discovered
owner, task, host and protocol version; a missing snapshot blocks before submission.
The two known, exact pre-submission inactive-turn rejections may switch to start.
Timeouts or other uncertain responses never cause an automatic duplicate send.
An explicit turn receipt is required before showing accepted delivery. Historical
failures replaced by a separately verified later answer may be marked superseded;
this does not label the failed original send as successful.

## Live Codex feedback

Configured, referenced local owners are observed through one read-only Desktop IPC
connection. The bounded observer applies owner-validated snapshots and versioned
patches, reconnects after interruptions, and marks unavailable evidence stale.
It adds execution state and confirmed card feedback to the existing cards. It
neither persists conversation history nor starts a model or a second owner.
Mixed private/team owner details remain confined to the private cards.

One Codex task can own several unrelated cards. Activity, plans, final responses,
file references and errors therefore retain their originating turn ID and appear
on a card only when a delivered reply or immediate-action receipt binds that exact
turn to the card. Older results keep their own turn ID. Shared ownership or similar
wording never establishes this association. Identical activity and result text is
shown once. The published card remains the primary description of its work.

Unbound task state appears as a compact owner status. Unbound native questions are
available separately under the responsible task's questions and do not mark the
card as requiring attention. The graph uses semantic symbols with a legend; the
working filter and animated indicator require a current, confirmed card-bound
turn when live data is available. Neither owner activity nor a finished turn turns
a project checkpoint into completed work. Reply progress likewise follows its
exact acknowledged turn.

`POST /api/codex-request` answers a native question or approval using its exact ID
and revision, along with the current card revision and a client UUID. The adapter
rechecks the request in the existing owner before submitting only supported,
request-bound values. Responses have a durable per-owner/request ledger: duplicate
clicks, another card for the same owner, browser retries and restarts cannot repeat
an ambiguous approval. Unsupported forms remain available in Codex. An answered
request disappears through the live stream without a page refresh.

Source-confined image, MP4 video, table and metric attachments remain available.
Video uses native click-to-play controls and metadata-only loading. Runtime
file references do not grant a browser arbitrary filesystem access.

The optional goal and history databases add a read-only **Project masters**
overview to the existing Projects page. Native goal status and actual turn state
remain separate: an active goal without a started turn is shown as “start not
evidenced”, while only a current `inProgress` turn is animated as working. The
latest completed final response supplies result evidence. `goal_package` may
point to an existing object with a bounded `targets` array of `thread_id`,
`project`, and `next_action` fields; it adds the explicitly assigned next step
without starting or waking a task. Existing card `waiting_on` values appear under
their own card titles as partial dependencies. These reads run inside Cuntrol's
existing refresh cycle and do not add a scheduler, model call, or supervisor.
`master_threads` is the authoritative allowlist; an allowlisted master remains
visible with an explicit “No native goal” state when its goal row is absent.
Optional `master_names` keeps the stable project identity independent of whichever
existing card currently represents that master.


## Combined scope and search row

The segmented area switch contains **Projekte & Privat**, **Projekte** and
**Privat**. Combined scope uses `scope=all` in the URL and includes both sources;
opening the app without a scope still selects Projects. Status filters, search,
project selection and the archive work in the combined scope as well. Attention
counts remain distinct across private/team visibility even if source groups match.

Area tabs have a filled selected state. Neutral status filters sit beside them,
separated by a divider, with project selection and search aligned to the right in
the same desktop row. Narrow screens wrap the groups and keep all controls usable.

Project groups use one canonical spelling across team and private cards. Case and
extra whitespace do not create separate hubs, project filters or project rows.
The project record supplies its display name; its explicit `project:` ID can
resolve a source slug such as `infrastructure` to `Infrastruktur`. Ambiguous aliases
and distinct named projects stay separate. This is a browser projection: source
records, revisions, read state, replies, owners and visibility are unchanged. All
project records and tasks remain individually accessible in the shared group.

Within the graph, ordinary wheel/trackpad scrolling pans vertically and
horizontally; Shift+wheel also pans horizontally. Trackpad pinch (Ctrl+wheel)
zooms around the pointer at twice the former sensitivity. Touch pinch also uses
double sensitivity and follows the moving midpoint. Zoom buttons keep their
existing steps, and scrolling or pinching preserves the camera across updates.

## Automatic updates and Codex task lifecycle

Source changes are checked each second and published through an immediate SSE
notification. The snapshot and event share an `instance_id` and integer `version`,
so a server restart cannot reuse a browser's last revision. External changes to
Cuntrol's SQLite store also notify connected browsers. Snapshot requests are
serialized and rechecked after reconnection, tab activation, and network recovery;
a visible-tab read every 15 seconds covers silently interrupted event streams.

Optional `desktop.state_db` points to the local Codex metadata database, for
example `/home/veit/.codex/state_5.sqlite`. Cuntrol reads only referenced task IDs,
`archived`, and `archived_at` in read-only mode. An archived owner moves its cards
into Cuntrol's archive; restoring that task in Codex restores those cards unless
independently archived in Cuntrol. The source records, replies, read state and
revisions stay unchanged. A previously observed owner missing from two healthy
reads is hidden; never-observed or remote owners are not assumed deleted. Failed
reads or database replacement preserve the last known state. A bounded private
metadata cache retains presence evidence for original delivery targets.

Removed or externally archived cards close their open dialog, preserve the draft,
and update lists, graphs and counters. Archived/deleted owners cannot receive new
instructions or queued action results; task restoration belongs in Codex. Reading
an archived card and marking it seen remain available.

Settled changes to the served frontend publish `frontend_version`. Updated clients
reload automatically when no dialog, editor or send is active, preserving scope,
filters, scroll and graph camera. Drafts remain in the browser session. A browser
still running a version from before this mechanism needs one initial reload to
install it; subsequent interface updates need no manual refresh.
