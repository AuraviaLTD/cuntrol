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

Automatic account activation is **not implemented**. The watchdog identifies
fresh alternative profiles, while the interface explicitly shows that activation
in the desktop app and workers is still missing. No switch button pretends to
perform a file-only change. The distributed runtime adapters and end-to-end chat
continuation are separate outstanding work.

Validation: `python3 -m unittest discover -s tests -p 'test_usage*.py'`,
the HTTP tests in `test_app.py`, and `node tests/usage-control-browser.cjs`.
Browser fixtures are synthetic and never contact a provider or spend a credit.
