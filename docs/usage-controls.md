# Codex account controls

The existing usage watchdog remains the single executor. Cuntrol exposes its
private account registry and accepts one-credit confirmations through the
authenticated, CSRF-protected `/api/usage/control` endpoint. Set
`usage.control_config` to the watchdog configuration file alongside
`usage.snapshot`. Both processes use the same `collector.lock`.

Expand **Codex-Nutzung** to register another already authenticated Codex profile.
Registration saves a separate private login cache, survives an interrupted
configuration write, and rejects duplicate account identities. The interface
supports up to 256 profiles; it does not ask for passwords or two-factor codes.

At 1% remaining or less in either core Codex window, an available reset credit
can be confirmed with **1 Reset-Credit verwenden**. The button authorizes exactly
one credit for the displayed account for five minutes. The watchdog rechecks
identity, current limits and credits before acting. Retries retain the same
confirmation and provider idempotency key. A confirmed request is not a successful
reset: actual quota observations and provider outcomes remain authoritative.

## Account activation

Cuntrol can move the live Codex runtime to another registered account. Activation
is a file change *and* a restart: a running Codex process keeps its login in
memory, so only a restarted runtime really works for the new account. Without an
activation command the switch stays unavailable and the interface says why.

```json
"usage": {
  "snapshot": "/private/usage-watchdog/v1/snapshot.json",
  "control_config": "/private/usage-watchdog/config.json",
  "runtime_codex_home": "/home/veit/.codex",
  "activation_command": ["systemctl", "--user", "restart", "codex-app-server.service"],
  "activation_timeout_seconds": 120,
  "auto_switch": true,
  "switch_min_percent": 10
}
```

`activation_command` is an argument list, run without a shell; it must restart
whatever serves Codex from `runtime_codex_home` and exit 0 only once that is done.

One activation, under the shared `collector.lock`:

1. **Busy check.** No orchestrator dispatch on the Codex lane may still be
   running or unconfirmed, and no observed Codex task may be active or waiting.
   Otherwise the switch is postponed, never forced.
2. **Target check.** The target needs a fresh (≤ 2 min) observation with the
   matching identity binding and at least `switch_min_percent` left in every
   `codex` bucket.
3. **Detach.** A profile that still *is* the runtime directory (usually the
   first one) first gets its own private cache, so its login survives the switch.
4. **Journal → swap → command.** The step is journalled in the control file as
   `swapping`, the runtime's current login is written back to its own cache
   (keeping a token the runtime refreshed), the target login replaces
   `auth.json`, and the activation command runs (`activating`). The result is
   `active` or `failed`. An interrupted step is resumed on the next pass.

A runtime login that belongs to no registered profile is never overwritten.

**Automatic switching** (`auto_switch: true`) runs in the orchestrator's lane
poll: when the active account is observed at or below the orchestrator's
`exhausted_percent`, the registered account with the most quota left is
activated before any work moves to another platform. A missing or stale reading
never switches. A failed activation for the same target is not retried for 15
minutes. Reset credits are never spent automatically; they keep their own
per-credit confirmation.

The Codex lane follows the active account: its capacity is read for that
profile, it shows **Kontowechsel läuft** while a switch is open (no new work, no
failover of running work), and **Nicht erreichbar** after a failed activation
whose login was already swapped.

The owner can also switch by hand with **Aktivieren** next to a registered
profile (`POST /api/usage/control`, `action: "activate"`, `ref`, `action_id`).

Validation: `python3 -m unittest discover -s tests -p 'test_usage*.py'`,
`python3 -m unittest tests.test_account_switch`,
the HTTP tests in `test_app.py`, and `node tests/usage-control-browser.cjs`.
Browser fixtures are synthetic and never contact a provider or spend a credit.
