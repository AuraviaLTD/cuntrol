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

Work package → deterministic lane choice from observed capacity → durable lease
on the target → exactly one dispatch → receipt naming the exact work handle.
Routing invokes no model, so it survives the exhausted platform it routes around.
An observed limit moves the next package elsewhere; a missing reading does not.
A lane hands a target on only after the previous turn is provably over, so one
checkout never has two writers. An unconfirmed send is never repeated or
reassigned and waits for the owner. Completion counts only from the exact
dispatched turn or message, never from a lane merely being idle.

The embedded lane interface is a transport, not a new authority: the cockpit
session authenticates it, the generated lane password stays in this process, and
only the cockpit may frame it.

Private state is excluded from the checkout. The application serves exactly
registered static files and allowlisted API routes; it is not a filesystem server.
The optional usage adapter reads one configured private schema-v1 snapshot and serves
only sanitized, bounded fields through the authenticated read-only `/api/usage` route.
Collection, account switching and reset-credit actions remain outside Cuntrol.
The browser uses text escaping for source content; no Markdown/HTML from a
record is executed. The owner session key persists privately across restarts; CSRF rotates on restart.
Delete the private session-key file and restart to revoke existing browser sessions.

### FanClave Telegram and Desktop restart recovery

The `cuntrol_bot` receiver (`cuntrol-telegram-receiver.service`, user manager)
polls Telegram and validates the bound group and sender before storing one job
per Telegram update in the private `telegram-groups.sqlite3` database. The
`cuntrol-telegram-worker.service` system unit runs as the same local user and
dispatches each FanClave job through Desktop IPC to the single configured
existing thread. It never creates a second agent for that route.

After a Desktop restart, owner discovery can return `no-client-found` because
that thread has not been loaded yet. The FanClave adapter opens only its
allowlisted existing thread through `codex://threads/<id>?hostId=local` and repeats owner
discovery before sending any input. The headless system worker invokes the
registered handler through the user's systemd manager, whose graphical session
environment is available outside the worker's read-only filesystem namespace.
The worker therefore needs `XDG_RUNTIME_DIR` and the user's D-Bus address.

An exact turn ID confirms Desktop submission. A matching marked final reply
is read from the thread's rollout and sent through the durable Telegram outbox;
Telegram's response confirms the destination, sender, text and message ID.
`cuntrol-telegram-stream.service` mirrors permitted visible thread messages,
and `cuntrol-telegram-backlog.service` maintains group backlog/decision panels.
These Python services and SQLite state are local; Telegram and model inference
are remote. The Cuntrol web UI is optional for an already configured bot route.
Paperclip is used by the separate brokered Enchant route.

A pre-submission connection failure marked retryable keeps the original job and
attachments queued. Retries wait 30, 60, 120, 240 and then 300 seconds, retain
per-group message order, and repeat group/member/profile validation before
submission. Only a confirmed turn receipt clears the pending request. An
ambiguous submission is held and never automatically repeated. Waiting progress
is announced once; unchanged retries do not send repeated status messages.
Desktop load requests are throttled per thread/socket identity for two minutes,
so a slow history load does not repeatedly activate the window.

Loading an existing thread and resuming its goal are distinct actions. Native
goal state, pending questions and interrupted turns still determine whether
work continues. An ambiguous Desktop or Telegram send is never replayed.

### Telegram cleanup: answered or overtaken messages leave the group

Every 30 seconds the worker (`telegram_cleanup.sweep`, 3 messages per pass)
removes bot messages that are no longer current. It acts only on positive
evidence; a failed Paperclip or Telegram read changes nothing.

| Message | Obsolete when |
|---|---|
| Owner question (`waiting`) in a brokered group | a later reply of the same request, or of a newer request by the same person, reached the group; Cuntrol delivered a card answer to the issue afterwards (its `replies.receipt` is that comment; other `local-board` comments such as coordination notes or handed-over group messages do not count, a direct Paperclip answer is covered by the owner's follow-up reply); or the conversation issue is done or cancelled |
| Owner interim reply (`running`) | a later reply of the same request, or of a newer request by the same person, reached the group |
| "Your message reached the project owner" | the first reply of that request reached the group |
| `progress:` status of a Codex/Claude bridge job | the job is finished and no first result still replaces it |
| `action:` status line, rate-limit notice | a later status reached the group; after one hour |
| Backlog/decision panel | no Codex thread bridge maintains it any more (with a bridge the backlog service replaces it itself) |

Removal: unpin if pinned, then `deleteMessage`. Plain messages older than the
48-hour delete window stay as history, without a Telegram call. When Telegram
refuses for good, a panel becomes one line without buttons. Final answers, files, hand-offs and
completion reports are never touched, nor rows with an unknown send state or in
a chat the group is no longer bound to. The outbox `state` stays `sent`
(settlement and the guard read it); the result is in `cleared` (`deleted`,
`stubbed`, `kept`, `gone`). Dry run on a copy of the database:
`python -m cuntrol.telegram_cleanup --config ~/.config/cuntrol/config.json --state ~/.local/state/cuntrol`.

### Primary goals after Desktop restart

The local `chatgpt-oom-watchdog.timer` runs the installed
`~/.local/libexec/chatgpt-oom-watchdog`. In addition to observed running turns,
it reads the configured primary-thread IDs and the bound Telegram thread. An
active goal remains eligible when its latest answer is completed or interrupted.
The watchdog requests at most one existing primary-chat load per tick, once per
Desktop process identity, while host capacity is green. Paused, blocked and
completed goals are not activated by this startup path. Failed turns retain
separate cause-specific checks.

Owner discovery can take about ten seconds for an unloaded primary thread;
the watchdog now allows that response while bounding all its IPC reads by one
32-second tick deadline. It saves a durable claim before opening. A successful
handler launch is recorded as unverified until a new native turn with the same
goal is observed. An owner still absent after loading is recorded explicitly.
Recovery details are private in
`~/.local/state/chatgpt-oom-watchdog/recovery-state-v2.json`.

The legacy SSH Desktop server (Codex 0.156.1, `CODEX_HOME=~/.codex-ssh-host`)
was retired on 2026-10-07. The local Desktop app server remains required.
The SSH command router in `~/.local/libexec/ssh-command-router`, selected by
`/etc/ssh/sshd_config.d/80-codex-retired.conf`, rejects remote Codex app-server
starts while retaining ordinary shell commands and SFTP. The legacy chat store
and shared standalone CLI installation remain available. This SSH server is
not a dependency of the local Telegram-to-Desktop route.

### Governed Enchant Telegram actions

The exact `enchant_saas_brokered` profile supports the ten requested rights for
one private group with 1–32 verified people, mention/reply-triggered. Only
bot-addressed messages and attachments form a persistent private Paperclip
project conversation. Other group content is not retained. The local queue's
no-history setting erases delivered text; it does not erase project work. The
configured primary numeric owner ID always keeps the Cuntrol Owner
role; additional Cuntrol Owners do not gain Telegram admin or host privileges. Saving a draft does not activate or bind it. The receiver and worker
on srv0 check numeric membership and the exact policy revision again before
work, owner handoff and delivery. The local-code and read-only profiles retain
the isolated model sandbox. SaaS natural-language requests instead go to the
existing Enchant_Owner with existing project tooling and credential discovery.

Optional fixed commands remain available after `@cuntrol_bot`: `/health` probes only
public `enchant.art/` and `api.enchant.art/healthz`; `/dm-status` sends only to the
requesting verified member after that person privately sends `/start` to the
bot. Proactive events are limited to job start/failure and owner receipt changes,
using the deduplicated outbox. Unknown Telegram sends are never retried.

`/projekt-pr SHA`, `/app-kandidat SHA`, and `/deploy web|api|worker SHA` accept only
40-character lowercase commit IDs. The broker sends typed requests to the pinned
existing Paperclip Enchant project and Enchant_Owner. Paperclip issue creation
with an assignee and `todo` invokes its assignment wakeup consumer. The owner
must recheck the request before each effect with the read-only broker `--check`
command. Existing repository release gates remain mandatory. App candidate
builds are distinct from deployment and store publication.

Action IDs bind the group, revision and typed action, so repeated commands do
not submit again. A restart or uncertain POST triggers read-only reconciliation
of the unique marker, never another POST. The durable receipt distinguishes
requested, accepted, running, verified, failed, evidence_missing and unknown.
A provider-assigned issue is accepted, not verified. Verification requires an
exact owner-authored structured receipt with source SHA and PR URL, APK checksum
and workflow run, or runtime SHA/image digest/public-health evidence. A done
issue without that evidence is explicitly `evidence_missing`. This is an owner
attestation with concrete evidence, not an independent production probe by the
Telegram model. The group receives only registered status text, not arbitrary
owner comments or private task contents for typed actions.

Natural-language SaaS messages use one issue per group/policy revision, preserving
the same native owner session. A new message comments on and resumes that issue
without interrupting a healthy run. Each Telegram update has its own request ID;
repeating text in a later turn is a legitimate follow-up, whereas a repeated
update cannot create another operation. Ambiguous POSTs are reconciled by exact
request markers, never resubmitted blindly. The owner resolves SHAs and normal
release steps itself and returns structured, explicitly team-safe replies.
Only comments authored by the pinned Enchant_Owner, matching the request ID and
reply schema, reach the Telegram outbox. Progress, concrete questions and final
answers have independent deduplicated receipts. Long replies are split, not
truncated. Enchant build/deploy/store authority is project-scoped; repository
checks, financial/legal boundaries and shared infrastructure ownership remain.

Photos, image documents, PDF/text, MP4/MOV and audio up to 20 MB are fetched only
via Telegram file IDs after group/sender validation. Generated filenames and
0600 files live under the private `telegram-media/<request-id>` tree. These
explicitly submitted project artifacts remain available to the conversation.
Output files must be regular, non-symlink paths in that request's `out` directory,
with an allowlisted extension and size. The bot uploads them to the same group
and verifies Telegram's sender, destination, message ID and file size. An
uncertain upload is held rather than sent twice.

Job prompts/replies and sent/held outbox texts are erased with SQLite secure
delete. Only bounded action metadata, receipts and numeric prior-contact IDs
remain. Temporary Codex homes are removed after normal completion and recovered
under the worker's exclusive mode lock after interruption. Code changes remain
in the isolated project checkout as task output. Tests use fake Telegram and
Paperclip transports; activation additionally needs a real addressed Telegram
request and provider-confirmed bot reply, not just healthy polling.

Telegram privacy mode: use `/ask@cuntrol_bot text` or directly reply to a message
from the configured bot. Plain mentions are accepted when Telegram delivers them;
inline mode alone does not deliver regular group mentions. With Guest Mode on,
`guest_message` updates are accepted only for an already bound negative group ID
and matching verified title, with the same numeric member checks. Guest messages
never discover/bind new chats. They get one `answerGuestQuery` final response;
query hashes deduplicate execution, query IDs are erased on completion, and the
provider's inline message ID records delivery. Ambiguous sends are not retried.
Provider command names
use underscores (`/projekt_pr@cuntrol_bot SHA`) and normalize to broker actions.
Static help needs no AI and can run at yellow capacity; AI work still waits for
green, and red holds both. Temporary Paperclip availability does not gate static
help or local questions; binding and external submissions check the pinned owner.

On srv0 install `systemd/cuntrol-telegram-worker.service` as a **system unit**
(`sudo systemctl ...`), with `User=veit` and `Group=veit`. Disable the old same-name
user unit before starting it so only one worker owns the queue. Ubuntu applies
an AppArmor restriction to the user manager's filesystem namespace that prevents
Codex's nested bubblewrap sandbox from starting. The system manager can establish
the outer namespace while preserving `NoNewPrivileges`, `ProtectSystem=strict`
and `ProtectHome=read-only`; model execution stays unprivileged and sandboxed.
Only Cuntrol state and the isolated Enchant checkout are writable by the service;
the Codex model profile further restricts files, Git metadata and network access.
Receiver and Cuntrol web app remain **user units** (`systemctl --user ...`).

The authenticated `POST /api/telegram-groups/connect` endpoint takes a draft ID,
exact revision and numeric chat reference (or supported Telegram Web link), reads
provider membership, and binds without sending a message. Reverification of an
unchanged binding is idempotent. A chat cannot be mapped to two drafts. The UI
keeps connection status fresh independently of focused or dirty policy fields.

`POST /api/telegram-groups/members` reads current identities using verified and
observed numeric IDs plus Telegram administrators; Bot API cannot enumerate all
existing members. The reported count must match known humans plus the configured
bot before the UI imports the list. Partial lists never replace the policy.
Member rows expose local Owner/Member choices; the bot stays separate. Relevant
role changes require provider re-verification, while saving an unchanged policy
retains its binding. Candidate discovery retains only private group metadata and
numeric observed member IDs for seven days, never conversation text.
