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

Only explicit task IDs can receive replies. Each snapshot reports the configured
reply route per card; missing routes are visible before selecting an answer and
disable its send controls. This check does not probe Desktop connectivity:
authorized owners can still receive durable queued input while disconnected.
Native Paperclip delivery is independent of Desktop configuration.
A reply steers existing work. When
the owner explicitly reports that its active turn ended before submission, the
adapter starts a turn in that same task with its existing settings. Temporary
pre-dispatch connection failures enter a durable queue. Every ambiguous send stays unknown:
inspect the task before resending. Receiving a reply never marks work completed.
For native Paperclip questions, a source revision does not create a new question:
queued, sending, or unknown delivery holds further answers for that interaction
until its delivery is reconciled. Confirmed non-delivery permits a retry.

## Orchestration across platforms

One exhausted subscription should not stop the whole portfolio. The optional
orchestrator routes work packages across **lanes**: the existing Codex Desktop
owner and opencode profiles that each carry their own provider credentials.
Configure them under `orchestrator.lanes`; see
[the orchestrator notes](docs/orchestrator.md) for the full contract.

The router is ordinary code inside the existing watch cycle. Choosing a lane,
noticing a limit and keeping receipts never invoke a model, so routing still
works precisely when one platform has run out — the failure that also stops an
agent-hosted coordinator. It decides only *where* work can run; existing
strategy and coordination owners still decide *what* is worth doing.

Failover is automatic on observed evidence. A missing reading is `unknown`, not
`exhausted`, and never migrates work away from a healthy owner. A package binds
its target through a durable lease, so one checkout keeps exactly one writer
across platforms. An unconfirmed send is never repeated or reassigned: it waits
for you to say whether the earlier attempt started work. A package finishes only
on evidence tied to its own dispatch — the exact Codex turn, or the answer to
the exact opencode message.

Lanes use what is already running. Cuntrol finds this owner's own opencode
servers through their processes and listening loopback sockets, asks each one
what it serves, and adopts a matching instance instead of starting a second
server against the same profile database. An adopted instance is never stopped
by Cuntrol, and an instance protected by the owner's own password is reported as
locked rather than used. Every package names its target directory explicitly, so
an adopted server started elsewhere still works in the right tree.

The **Orchestrator** tab groups the same state two ways: by project — project,
then the target that holds one writer, then its packages and their lanes — or by
lane, with planned handovers drawn between them.

Each opencode lane is embedded in the cockpit. Cuntrol starts the lane server on
loopback with a generated password and serves it through an authenticated origin
of its own, so the lane password never reaches the browser and opencode needs no
open port. That origin is a sibling port, because opencode's interface resolves
its router, `/api` calls and assets from the origin root and renders nothing
under a path prefix. Add one Tailscale mapping per lane to use it on a phone.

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

## Areas and members (Luka)

Every card has one area (`cuntrol/areas.py`): **veit** (private life: Berlin flat,
Strom, Wasser, Mahnungen, health, private money), **auravia** (Auravia finance, tax,
banking, contracts, law) or **projekte** (NEBULITE, HELIO, enchant.art, FanClave, …).
The rules fail closed: a card is a project card only when its project is on the
project list and nothing in it points to money, law or private life; anything
unknown is **veit**. A record may set `area` (`cuntrol notify --area veit|auravia|projekte`)
but can only make a card more private. The owner moves single cards with
`"areas": {"overrides": {"<card id>": "projekte"}}` in the private config.
The owner's cockpit shows the area on each hidden card and filters by area.

A member is configured as `"users": {"luka": {"name": "Luka", "areas": ["projekte"]}}`.
Members have their own key and session (`<state>/users/<id>.json`), never the owner's.
The server, not the UI, enforces:

- snapshot, events and attachments contain only cards in the member's areas;
- a member may mark seen, set priority, archive (their own state) and answer; every
  answer reaches the agent as `Antwort von <Name>: …`;
- everything else is refused with 403: inbox, Android API, machines, usage, Telegram,
  deployments, lanes, GPU, pairing, direct actions and Codex approvals.

Invite: `python -m cuntrol.users invite luka --origin https://cuntrol.lol` writes a
single-use sign-in link (valid 7 days) to `<state>/users/luka-invite.txt`.
`python -m cuntrol.users revoke luka` signs out all of the member's devices at once,
issues a new access key and voids open invites; it needs no restart.

## When the cockpit hangs

Nothing has to be killed by hand any more:

- **Watchdog:** the cockpit's watch loop refreshes under the lock every page request
  needs. If it stands still for 30 s, every thread's stack goes to the journal; after
  120 s the cockpit exits with code 1 and systemd (`Restart=on-failure` or `always`)
  starts it again. A whole-process freeze (cgroup freezer) is not counted.
  `"watchdog": {"dump": 30, "exit": 120}` in the config; `"exit": 0` switches it off.
- **English view:** a translation worker that does not answer within 60 s is killed and
  rested for a minute. Requests never queue behind a running translation; what cannot be
  done now comes back as `null` and the browser asks again after a growing pause (5 s to
  60 s). The browser sends one translation request at a time and gives each up after 90 s.

## Signed-in devices

Every sign-in (access key, device link, invite, launch link) is its own device with
its own session (`cuntrol/devices.py`, `<state>/devices.json`, only hashes stored).
**Geräte** in the header lists them with a name from the browser or app, how they
signed in and when they were last active. Signing out a device works immediately and
also drops its push registration. Members see and sign out only their own devices.
The owner sees everybody's and can lock a member out completely (**… komplett
sperren**: all devices, access key, open invites); a new invite lets them in again.
`python -m cuntrol.users devices` lists them on the command line. Devices unused for
30 days disappear, like their cookie.

The shared login from before this change (`<state>/session-key`, a member's session in
`<state>/users/<id>.json`) still works, so nobody is signed out by the update. Such a
device gets its own session on its next snapshot or app sync and then shows up in the
list. Once all devices are listed, **Alte Anmeldung beenden** ends the shared login;
devices that never came back then sign in again. Lane and IDE ports accept the
owner's device sessions as well; members' sessions never open them.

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

Optional `pairing_origin` sets the exact HTTPS origin used in device links when
a private custom-domain proxy sits in front of Cuntrol (for example
`https://cuntrol.example`, without a path or trailing slash). The proxy must
validate browser Origin before forwarding Host/Origin as `remote_origin`, as
device tickets remain bound to that upstream host. This setting does not add
trusted hosts, change authentication, or expose Cuntrol publicly. Without it,
links continue to use `remote_origin`.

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
All owner devices use the same owner account and share read state and answers; each
has its own session and can be signed out on its own (see *Signed-in devices*). The serving computer must remain on; delivery also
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

## Claude Desktop chats from the app

The app's **Chats → Claude Desktop** lists the Claude Desktop chats of both Claude
accounts (`cuntrol/claude_chats.py`, `GET /app/api/claude/chats` and
`/app/api/claude/chat?id=local_…`). It shows a chat's last ten messages (more on
request) and lets you write into it. A message travels as an op
(`claude_message`), so it is sent at most once, and reaches the chat in one of three ways:

* The chat is open in Claude Desktop and its Stop hook waits for messages. The hook (`cuntrol.claude_wait`, now
  waiting after every turn) wakes it. The chat reads the text with
  `cuntrol notify --answer chatmsg-…`.
* Claude Desktop runs the chat, but no hook waits for messages: a turn is running, or the
  last turn ended before this feature existed. The message is delivered when the next turn
  ends. If that does not happen within six hours, it expires as not delivered.
* No Claude process runs the chat. `claude -p --resume` continues it headlessly in its
  folder, with the chat's permission mode and model family, as a transient user unit.
  The turn lands in the same transcript. The message counts as delivered only once the
  transcript shows Claude's answer. A failed run reports the end of its log. The headless
  CLI uses the Claude Code sign-in (`claude auth status`), which can differ from the account
  selected in Claude Desktop.

The `cuntrol` command runs an installed copy of `notify.py`. After changing it, install it
again with `install -m 644 cuntrol/notify.py ~/.local/share/cuntrol-notify/notify.py`.
Otherwise `--answer chatmsg-…` finds nothing.

A chat never gets a second writer. Transcript lines that look like credentials are masked
before they leave srv0.

## Android / Nova Launcher

Cuntrol includes a standalone web-app manifest, launcher icons and a service
worker that only provides an offline connection message. It never caches private
cards or queues answers offline. In Chrome on Android, open the authenticated HTTPS
Tailscale URL, then use **Add to Home screen → Install**. The app remains dependent
on Tailscale and the serving desktop. This installs a full-screen cockpit; native
Android home-screen card widgets need a separate Android companion and are not
included in this release.

A native Android app with an encrypted offline cache, an outbox for answers given
without a connection, and notifications that open the exact card is in `android/`;
see [the Android app notes](docs/android-app.md).

On srv0's GNOME desktop, open questions also appear as notifications with their
options as buttons. A small answer window sends the chosen option through the same
op ledger (exactly once, never onto a changed question); see
[desktop notifications](docs/desktop-notifier.md).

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

### Keeping "Für mich" current (`cuntrol/tidy.py`)

Two server-side rules, so the web page, the Android app and the desktop notifier
follow them without an update:

- **Same Paperclip request twice:** open Paperclip decisions without a form that
  ask the same thing (same title and text) share one attention group and show once.
  Nothing is answered or closed in Paperclip.
- **Abandoned requests:** with `"tidy": {"stale_days": 30}` in `config.json`, an open
  owner card whose writer has not confirmed it (`verified_at`) for 30 days is archived
  as *zurückgestellt* (snapshot field `parked`). It is listed under **Archiv** and comes
  back by itself when its writer confirms or changes it; the clock then restarts.
  **Wiederherstellen** keeps it open until its writer changes it; archiving it by hand
  is permanent as usual. Never parked: Paperclip decisions, urgent or critical cards,
  a deadline ahead or less than 14 days past (`due_on`/`due_at`, or a date written in
  the title, next step or waiting text), and answers still on their way. Without the
  `tidy` key nothing is parked.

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

Optional `paperclip_autonomy.health_path` reads the existing recovery controller's
private `health.json`. Failed cycles and missing/unreadable status warn in the
workspace; a stopped timer warns after 35 minutes (two missed 15-minute cycles
plus execution/jitter allowance). `stale_seconds` may be 1200–86400.
Successful cycles stay quiet. This reports the controller, not completion of
agent tasks; running tasks are not restarted. Only fixed messages are exposed,
never internal errors or wake receipts. The normal browser refresh updates this
warning without needing any card revision or extra polling loop.

Optional `gmail_intake.health_path` points to the existing intake service's
private `health.json`. The authenticated snapshot exposes only counts and a
fixed status message: queued mail, batches handed to triage, or dispatch needing
review. A handoff never counts as completed triage. Missing, malformed, symlinked,
oversized or older-than-two-minute health files show a warning; provider errors,
message IDs, receipts, mailbox metadata and the file path are never returned.
The browser's existing 15-second read refreshes this line even when no card
revision changes. This monitor is read-only and starts no service, AI run,
message, retry, or decision. It measures intake reporting, not Gmail account
connectivity or correctness of the triage results.

Optional `paperclip_projection.health_path` reads the existing Paperclip
collector's private health file. A failed, unreadable, malformed or older-than-
two-minute heartbeat marks only private `paperclip-` cards stale, hides their
answer controls and excludes them from queued dispatch. Other cards in the same
private source remain usable. The last snapshot stays visible without claiming
current Paperclip execution. Recovery restores controls through the existing
watcher; no new timer, agent run or automatic replay is introduced.

Private source cards with `paperclip_issue_id` show the linked native task
from the same private snapshot, with a direct in-app link. Running, idle,
terminal, unknown and stale execution are distinguished. A terminal task does
not complete its source card; its original outcome still needs reconciliation.
Missing or differently scoped targets disclose no task details. This display
does not submit work, change owner requirements or retry a task.

When the intake supplies `oldest_active_at`, a batch without a confirmed
checkpoint completion for one hour also warns, even if reporting is fresh.
Optional `gmail_intake.stall_seconds` adjusts this interval (300–86400 seconds).
This is elapsed handoff time, not proof that the worker stopped; no automatic
retry or owner decision is created. Older intake versions remain compatible.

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

### Enchant Telegram repository identity

The governed Telegram broker sends new PR and app-candidate requests to the
canonical repository `AuraviaLTD/enchant.art` (GitHub repository ID `1244007284`).
Read-only verification on 2026-09-25 confirmed that the former
`AuraviaLTD/wallspell.io` API route resolves to that same repository ID.
New owner receipts use the canonical URL. Existing owner-authored receipts may
still name the exact historical URL; PR and workflow-run evidence accepts only
these two exact repository paths on `https://github.com`, with no other owners,
repositories, query strings or fragments. All existing source-SHA, owner-identity,
policy and release checks continue to apply.


### Enchant Telegram project conversation

This is the Paperclip route of the profile. It applies only while the group has
no Claude session (see below).

The Enchant SaaS profile accepts normal-language messages via `@cuntrol_bot`,
`/ask@cuntrol_bot`, and direct replies. The registered members share one private
Paperclip project conversation per policy revision; Enchant_Owner performs the
work with existing project tools and secret discovery. No separate local model
runs to orchestrate that handoff. Enchant deployments, app builds and existing
store workflows are within the delegated project scope, subject to actual
repository/release checks. Other projects and shared infrastructure are outside it.

Photos/screenshots, PDF/text, video and audio up to 20 MB can be attached with an
addressed caption or as a reply. Owner-authored structured progress, questions,
answers and prepared output files return to the same chat through a deduplicated
outbox. Raw tool logs and internal comments are not forwarded. Only explicitly
addressed messages and submitted project artifacts persist in the owner workspace;
local delivery text is cleared after sending. See `docs/architecture.md`.

The verified Enchant group can request the live project ticket list with
`@cuntrol_bot Welche Tickets sind offen?` or `/status@cuntrol_bot`. This read uses
no model; detailed questions go to the existing owner with the live project
context. Owner-enabled completion subscriptions run inside the existing worker,
once per minute, and only cover completions after activation. Each completion
is deduplicated by group revision, issue and completion timestamp. There is no
historical replay or separate summarization model. Telegram conversation tasks
already have their final reply and are excluded from the project digest.
Prepared `enchant_task_summary` receipts provide result, verification and remaining
work. Only the project owner or the ticket assignee can supply them. Without a
valid receipt after three minutes, the bot reports only the confirmed ticket
status and link, explicitly stating that the outcome summary is missing.

### Telegram groups with a Claude session

A verified group can be connected to one persistent Claude Code session. Each
entry of `telegram.claude_session_bridges` in the private configuration names
its `group_id` and `repo`; optional are `binary`, `project` (the name used in the
chat), `language`, `instructions`, `permission_mode` and `model`. The model is a
family (`opus`, `sonnet`, ...), never a fixed ID. A group with a session uses it
for every request, whatever its profile; without one the brokered route to the
Paperclip project owner applies. Restart receiver and worker after a change.

Members write `/ask@cuntrol_bot`, reply to a bot message, or pick the inline
result of `@cuntrol_bot`. With Telegram group privacy enabled, a plain mention
does not reach the bot. One status message shows the progress and becomes the
answer; after more than a minute the answer is a message of its own, because
Telegram notifies nobody about an edit. Files the session saves in the folder
named in its prompt are attached.

The session belongs to the machine, not to an account: whichever Claude account
is signed in answers. `docs/architecture.md` describes limits, lost sessions
and restarts, `docs/telegram-guard.md` the check of all groups.

Fristen unterstützen `due_at` für einen Zeitpunkt mit Zeitzone und `due_on` für ein reines Kalenderdatum. Datumsfristen zeigen ausdrücklich die fehlende Uhrzeit und gelten erst am folgenden lokalen Kalendertag als überschritten. Das alte Feld `due` wird bei gültigem Datum beziehungsweise Zeitpunkt nur übernommen, wenn kein kanonisches Fristfeld vorhanden ist; ungültiger alter Freitext bleibt ohne Fristwirkung. Die Anzeige übernimmt die gemeldete Frist, bestätigt aber weder ihre fortdauernde Gültigkeit noch die Erledigung.
