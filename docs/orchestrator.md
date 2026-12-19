# Platform-neutral orchestration

One exhausted subscription should not stop a portfolio. Cuntrol routes work
packages across **lanes**: the existing Codex Desktop owner, and opencode
profiles that each hold their own provider credentials.

## Why the router is ordinary code

An agent that dispatches work is itself an agent. When its platform runs out of
credit, the dispatcher dies with the work it was supposed to move. So choosing a
lane, noticing a limit, deduplicating and keeping receipts are plain Python in
the existing watch cycle. No model is invoked to route, and a tick that finds
nothing changed does nothing at all.

This complements the existing strategy/coordination masters rather than
replacing them. They decide *what* is worth doing; the router only decides
*where* it can still run.

## Lanes and capacity

```json
"orchestrator": {
  "enabled": true,
  "low_percent": 12,
  "exhausted_percent": 1,
  "lanes": [
    {"id": "codex", "platform": "codex", "priority": 10,
     "label": "Codex Desktop", "runtime_ref": "primary"},
    {"id": "claude-sub", "platform": "opencode", "priority": 20,
     "label": "opencode · Claude", "profile": "/private/profiles/claude-sub/data",
     "model": "anthropic/claude-sonnet-4-6", "directory": "/private/work"},
    {"id": "kimi", "platform": "opencode", "priority": 30,
     "label": "opencode · OpenRouter", "profile": "/private/profiles/kimi/data",
     "model": "openrouter/moonshotai/kimi-k2", "capabilities": ["read"]}
  ]
}
```

`profile` is an existing opencode data directory containing that profile's own
`opencode/auth.json`. Cuntrol passes it to opencode unchanged and never reads,
copies or logs a credential. Lane order is `priority`, then `id`.

| State | Meaning |
|---|---|
| `available` | Observed quota above `low_percent`, or lane server reachable and logged in |
| `low` | Observed quota at or below `low_percent` |
| `exhausted` | Observed quota at or below `exhausted_percent`, or a provider limit seen during work |
| `unknown` | No current reading |
| `offline` | Lane server unreachable or no provider login |
| `switching` | The Codex account behind the lane is being changed |

**A missing reading is `unknown`, never `exhausted`.** A stale usage snapshot or
a failed health check must not migrate work away from a healthy owner. Only
observed evidence moves work.

Codex capacity comes from the existing usage watchdog snapshot: the lowest
`remaining_percent` of observed `codex` buckets for that lane's `runtime_ref`.
An opencode subscription publishes no remaining-quota number, so its capacity is
binary until the provider actually reports a limit — in an HTTP 402/429, in a
`retry` session status, or in a failed answer.

Before work leaves an exhausted Codex lane, the router tries to keep the lane
and change the account behind it: with `usage.auto_switch`, the registered
account with the most quota left is activated once no Codex turn is running
(see `docs/usage-controls.md`). Only when no account has quota does work move
to another platform.

## Using what is already running

Failover should use capacity that exists, not a list of profiles that might
work. opencode keeps no port file and no registry, so Cuntrol reads the owner's
own processes: their listening loopback sockets, and the profile in their
environment. Each candidate is then asked over HTTP what it is — health,
its own reported directory, its provider list, its busy sessions.

A running instance for a configured profile is **adopted instead of spawned**.
This is not only cheaper: two servers started against one profile write the same
SQLite database, so starting a rival beside an interactive session the owner
already has open is a real hazard.

An adopted instance is used but never owned. Cuntrol does not stop it on
shutdown, and it does not take a credential from another process: an instance
protected with the owner's own password is reported as locked and left alone.
The overview lists every running instance, including ones no lane uses, so the
routing can be checked against reality.

A lane's own working directory does not decide where work happens. Every session
and every prompt names the package target explicitly, so an adopted server that
was started somewhere else still works in the right tree.

## The three invariants

**One writer per target.** A package names a target: a checkout, a board, an
account. A durable lease binds that target to one lane. A second package for the
same target waits, even when other lanes are free. This preserves the existing
"one writer per checkout" rule across platforms, where violating it would mean
two different agents editing one working tree.

**Dispatch once.** Every dispatch has a durable unique key derived from package,
lane and attempt. A restart, a double click or a repeated tick cannot produce a
second turn. The lease is taken *before* the send, so a crash in between leaves
the target held by a dispatch recorded as `sending`, which the next start
converts to ambiguous rather than free.

**Ambiguity stops automation.** An unconfirmed send is never repeated and never
reassigned. The package becomes `needs_reconcile` and waits for the owner, who
answers one question: did the earlier attempt start work or not.

## Automatic failover

Failover is automatic. When the assigned lane reports an observed limit, the
next eligible lane receives the same package without asking.

It stops in exactly one case: the previous lane's turn is not provably over. An
exhausted lane normally still answers, so the check usually succeeds within a
tick. When it cannot, the package becomes `needs_reconcile` instead of starting
a second writer in the same checkout. Two agents in one working tree damage work
far worse than a pause does.

A refused send is different from an ambiguous one. A provider that rejects a
request outright started nothing, so the target is released and the next lane
may take it immediately.

## Completion evidence

A package finishes only on evidence tied to its own dispatch.

* **Codex:** the runtime view of the owning task, and only when the observed
  `turn_id` equals the dispatched one. A newer turn belongs to another
  instruction and proves nothing about this package.
* **opencode:** the answer to our own message ID. A session returns to idle
  after every turn, so idleness alone is not completion; the assistant reply
  carries its own completion time and its own error.

## Two ways to read the same state

**Nach Projekt** is the hierarchy: project, then the target that may hold only
one writer, then the packages competing for it, each with the lane executing it.
A second package under one target is visibly waiting by design, not stuck.

**Nach Lane** is the execution view: one column per lane, with a planned
handover drawn as an arrow between the lanes involved.

Lane capacity stays visible in both, because capacity is the reason work moves.
A package carries an optional project name; packages without one are collected
under "Ohne Projekt" rather than hidden.

## The embedded interface

Each opencode lane is reachable inside the cockpit. Cuntrol starts the lane
server on loopback with a password it generates, and serves it through an
authenticated origin of its own. The browser presents the existing Cuntrol
session cookie; the lane password never leaves the server process, and opencode
needs no open port.

The lane interface is mounted at a sibling port rather than a path under the
cockpit. opencode's interface resolves its router, its `/api/...` calls and its
assets from the origin root; under a path prefix it loads but renders nothing.
The unmodified upstream server behaves identically at any non-root path, so this
is a property of that application, not of the proxy. `/api/...` would also
collide with Cuntrol's own routes.

Consequences worth knowing:

* Cookies are not port-scoped, so the existing owner session already applies.
* The cockpit names the lane origins in its `frame-src`, and each lane origin
  names the cockpit in `frame-ancestors`. Nothing else may frame a lane.
* A request carrying the cookie but driven by another site is refused through
  `Sec-Fetch-Site`; cookie possession alone is not evidence of owner intent.
* For a phone, add one Tailscale mapping per lane port. Without it the cockpit
  still works remotely; only the embedded interface stays local.

This embeds another project's private interface. It is pinned to an observed
opencode build and should be re-checked after an upgrade.

## What this does not do

It does not summarize, rewrite or judge work, invent dependencies, retry an
ambiguous action, or turn a planning budget into spending permission. It does
not archive or resume Codex tasks, and it adds no scheduler, cron or supervisor
model. The instruction a lane receives is the owner's package plus context
marked explicitly as data.
