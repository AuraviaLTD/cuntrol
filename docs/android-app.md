# Android app

A native Android app for the cockpit and the inbox: every card on the phone,
readable and answerable without a connection. It lives in `android/`.

- **Views:** Für mich, Posteingang (support alerts, Phantasia decisions, to-dos,
  SMS waits, Claude questions grouped by chat), Chats (the agent behind each card),
  all tasks with search and archive, and the outbox. Card details show outcome,
  next step, mail, results, evidence, replies and the changes since "seen".
- **Offline:** the last sync stays on the phone. Every answer, archive, hide and
  "Auf srv0 öffnen" goes into the outbox first and leaves once there is a network,
  whether the app is open or not (WorkManager).
- **Notifications:** one per new owner question. A tap opens exactly that card. The
  only action is "Öffnen": nothing can be decided from the shade or lock screen,
  and the lock screen shows no content. Answered elsewhere, the notification goes.
- **Storage:** cache, outbox, session and tunnel credentials are encrypted with
  AES-256-GCM under a key in the Android Keystore. No cloud backup, no analytics,
  no trackers. Dependencies: AndroidX, Compose, OkHttp, UnifiedPush connector.
- **German UI** in Cuntrol's palette: light, and "Violett" in dark mode.

## Answers: exactly once, never onto a changed card

The phone creates an op id when the owner taps (after a confirmation dialog). The
op records what the owner saw: the card revision for cockpit cards, the
`instance_key` for inbox questions (Phantasia reuses a question id for a
follow-up; only the token changes), and the reply ids visible at that moment.

`cuntrol/app_api.py` keeps an op ledger. It stores the op id before it acts and
acts on an op id at most once. Before acting it checks:

| Check | Result when it fails |
|---|---|
| card revision equals the one seen | conflict `changed`, nothing sent |
| question instance equals the one seen (checked again inside the inbox lock) | conflict `changed`, nothing sent |
| no reply the owner had not seen (cockpit) | conflict `answered`, nothing sent |
| question still open, no answer recorded for this instance (inbox) | conflict `answered`, nothing sent |

Cuntrol's own rule stays: a delivery whose result is unclear (Codex, Paperclip or
the Phantasia decision page did not confirm) is recorded as `unknown` and never
repeated. The app shows it as "Zustellung unklar".

Between phone and server the app distinguishes:

- **not sent** (no route, DNS, refused, Cloudflare Access, login): the op stays
  queued and goes out later.
- **unclear** (timeout or broken connection after the request left): the op moves
  to "check". The next sync only *asks* the ledger (`GET /app/api/op?id=`). It
  sends again only if the ledger has never seen the op id; the ledger would refuse
  a second execution anyway.
- An op left "sending" by a crash becomes "check" on the next start, on the phone
  and on the server (`sending` → `unknown` there).

Conflicts, failures and unclear results stay in the outbox under "Prüfen" with the
server's message; nothing there is retried. A queued op can be withdrawn.

## Server side

`cuntrol/app_api.py`, wired into `server.py` (created in `App`, routed after the
cockpit's Host, Origin, login and CSRF checks, push loop started in `main`):

- `GET /app/api/sync`: cockpit snapshot, inbox state (cards with `instance_key`),
  recent op results and the push key in one gzip response with an ETag
  (`If-None-Match` gives 304).
- `GET /app/api/session`: a fresh CSRF token after a restart.
- `POST /app/api/op` / `GET /app/api/op?id=`: the ledger
  (`<state>/app-ops.sqlite3`, kept 30 days).
- `POST /app/api/push/register` / `unregister`: UnifiedPush endpoints
  (`<state>/app-push.json`). Allowed distributor hosts: `ntfy.sh` and Mozilla
  autopush by default; add a self-hosted ntfy as `"app": {"push_hosts": [...]}` in
  the cockpit config.

Push messages are Web Push encrypted (RFC 8291, the inbox's VAPID key) for the
phone; the distributor sees ciphertext only. A message only lists which questions
are new (title, card); the app then syncs and builds the notification itself. A
silent message follows when a question closes elsewhere. Without push the app
syncs every 15 minutes in the background and every 30 seconds while open.

## Build and install

Needs JDK 21 for Gradle and an SDK with platform 36 and build-tools 36.0.0
(`android/local.properties`: `sdk.dir=…`; on srv0 `~/.cache/cuntrol-android-sdk`).

```sh
cd android
./gradlew :core:test            # outbox, sync, notification and client tests
./gradlew :app:assembleRelease  # app/build/outputs/apk/release/app-release.apk
```

The release key is outside the repository:
`~/.config/cuntrol/android/release.jks` with `keystore.properties` next to it
(mode 600). Keep a copy in Bitwarden: an update must be signed with the same
key, and without it the app has to be uninstalled, which deletes answers still
waiting in the outbox.

Install on the phone by sideload (allow installs from the file manager or
browser once). Then in the app:

1. **Gerät verbinden:** paste a device link from the cockpit ("Gerät verbinden",
   valid 5 minutes; the address is taken from the link) or the access key.
2. **Tunnel:** the Cloudflare Access service token (Client-Id and Secret).
3. **Benachrichtigungen:** install the ntfy app (F-Droid or Play Store), then
   ⋯ → "Sofort-Benachrichtigungen einrichten".

## Tunnel (Cloudflare)

The phone cannot use Tailscale. `cuntrol.lol` today resolves to srv0's tailnet
address and is served by the Caddy route that checks Origin and rewrites
Host/Origin for Cuntrol. A Cloudflare Tunnel puts that route on the internet,
**behind Cloudflare Access only**. Order matters: Access first, then the route.

1. Cloudflare: add the site `cuntrol.lol` (Free plan) and keep the imported
   `A cuntrol.lol → 100.77.163.26` record as **DNS only**. At Porkbun, set the two
   Cloudflare nameservers. Nothing becomes reachable: the address is the tailnet's.
2. Zero Trust → Access → Applications → Self-hosted, domain `cuntrol.lol`, all
   paths. Two policies only:
   - *Allow*: include Veit's e-mail address (one-time PIN or Google login).
   - *Service Auth*: include the service token `cuntrol-android` (Access → Service
     credentials → Service tokens; copy Client-Id and Secret, the secret is
     shown once, into the app and into Bitwarden).
3. On srv0: install `cloudflared` to `~/.local/bin`, run `cloudflared tunnel login`
   (opens the browser), `cloudflared tunnel create cuntrol`, copy
   `examples/cloudflared.yml` to `~/.config/cuntrol/cloudflared.yml` with the
   tunnel id.
4. Check that Access answers: without the token every request must end at the
   Access login. Only then: `cloudflared tunnel route dns cuntrol cuntrol.lol`
   (replaces the A record with the tunnel), and start
   `systemctl --user enable --now cuntrol-tunnel.service`
   (`systemd/cuntrol-tunnel.service`).
5. Verify: `curl -sI https://cuntrol.lol/health` ends at Access;
   with `-H "CF-Access-Client-Id: …" -H "CF-Access-Client-Secret: …"` it returns
   Cuntrol's `{"ok": true}`.

Afterwards browsers in the tailnet also reach `cuntrol.lol` through Cloudflare
and Access. Caddy can no longer renew its certificate through Porkbun; the tunnel
does not verify it (same host), and the browser sees Cloudflare's certificate.

## Tests

- `android/core` (JVM): outbox states, exactly-once under lost responses,
  restarts and two parallel drains, follow-up token, changed revision, answered
  elsewhere, unclear delivery, CSRF refresh, Cloudflare Access rejection, the
  "Für mich" rules, notification planning, chat timeline.
- `LiveDemoTest`: the airplane test against a real demo cockpit (fictional data,
  own port and state, stub decision page). Run with
  `CUNTROL_E2E_URL=http://127.0.0.1:18899 CUNTROL_E2E_DIR=<demo dir>`; it is
  skipped otherwise and must never point at the live cockpit.
- `tests/test_app_api.py`: ledger, conflicts, instance pinning, push allowlist,
  and the HTTP routing in the cockpit.
