# Telegram broker and authenticated Paperclip

The shared `EnchantBroker` transport supports the same optional
`CUNTROL_PAPERCLIP_BOARD_KEY_FILE` as the Cuntrol reader and owner replies.
The private JSON file contains exactly `token` and `user_id`; the shared
`paperclip_auth` validator enforces ownership, permissions and size limits.
Do not place credential values in Telegram, config dumps or logs.

For each broker operation, the transport loads one credential snapshot, verifies
private deployment exposure and `/api/cli-auth/me` (`source: board_key`, exact
expected user, configured company membership), and uses the same token for the
business request. A later operation reads the file again so rotation and revoked
credentials do not require a process restart. A configured invalid or missing
file, wrong identity or failed authentication never falls back to anonymous
access. No configured credential retains the existing local-trusted behavior.

The authenticated path uses the same fixed loopback API, disabled proxies and
redirects, bounded response size and existing delivery journals. It adds no write
retries. Existing company/project/agent checks, action authorization, marker
deduplication and owner-authored execution receipts remain in place.

Board keys inherit their user's privileges; company membership validation is not
a company-scoped capability grant. Do not configure a production key or switch
Paperclip authentication without the remaining identity and migration review.
The receiver and system worker load this module at startup. Check for active
jobs/actions and child processes before a scoped restart; the system worker is
authoritative, and its duplicate user service stays disabled.

Acceptance uses a synthetic unassigned issue in an isolated authenticated server:
one broker comment independently read back with its request ID/current board
user; wrong user, invalid token, missing file and anonymous write rejected with
no additional comments; corrected credentials accepted by the same broker.
This proves real shared transport authentication, not Telegram cloud delivery or
an actual agent/deployment action. Unit suites also cover the existing broker,
conversation, reporting and guard flows.
