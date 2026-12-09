# Android app

A native Android app for the cockpit and the inbox: every card on the phone,
readable and answerable without a connection. It lives in `android/`.

- **Views:** Für mich, Posteingang (support alerts, Phantasia decisions, to-dos,
  SMS waits, Claude questions grouped by chat), Chats (the agent behind each card),
  all tasks with search and archive, and the outbox. Card details show outcome,
  next step, mail, results, evidence, replies and the changes since "seen".
- **Offline:** the last sync stays on the phone (an encrypted file; SQLite rows
  are limited to about 2 MB). Every answer, archive, hide and
  "Auf srv0 öffnen" goes into the outbox first and leaves once there is a network,
  whether the app is open or not (WorkManager).
- **Notifications:** one conversation per new owner question with the question, every
  option (★ marks the recommended one) and up to eight card pictures. Answer from the
  shade: up to three options as buttons, more as quick-reply chips, a written answer
  where the card takes one (a bare number in the reply field picks that option). An
  option first turns the notification into "Senden?" with Senden / Zurück; written
  text goes out directly. Sending needs an unlocked phone; the lock screen shows no
  content. The answer goes through the outbox (exactly once) and only while the card
  still has the state the notification showed; otherwise nothing is sent and the
  notification says why. Claude questions offer "Auf srv0 öffnen". Each question is a
  conversation with a shortcut and can float as a bubble showing the card. Answered
  elsewhere, the notification goes; if an answer from the phone fails or conflicts,
  the question rings again and the "Ausgang: Probleme" channel alerts.
- **Storage:** cache, outbox, session, tunnel credentials and card pictures are
  encrypted with AES-256-GCM under a key in the Android Keystore. The shade reads a
  picture through a non-exported provider that decrypts it per read. No cloud backup, no analytics.
  Dependencies: AndroidX, Compose, OkHttp, and Firebase Messaging (Google Play
  services) for push; see "Push" for what Google sees.
- **German UI** in Cuntrol's palette: light, and "Violett" in dark mode. Agents'
  texts (outcome, next step, details, chat messages, questions) are rendered as
  Markdown: paragraphs, headings, lists, quotes, code, bold, italic and links
  (https only; relative links only on the card's own source). The card view always
  offers "Gesehen" and "Archivieren"/"Wiederherstellen".
- **"Für mich":** new decisions (unread since their last change) on top. Seen and
  archived ones, the tidy rule's "zurückgestellt" ones too, wait at the very
  bottom under "Für später", closed by default, archived ones in their own closed
  group with "Wiederherstellen". Only the new ones count in the tab badge, ring
  and wake the phone; a new revision makes a card unread, so it moves back up.
  The web cockpit (`forMeSplit`) and the desktop notifier (`Attention.for_me`)
  split the same way.
- **"Gesehen" acts on the whole decision:** cards of one attention group
  (configured `attention_groups`, or identical open Paperclip requests) show as one
  card in "Für mich". Marking one seen (or unseen) takes the others along (server:
  `store.mark_seen` with `App.attention_peers`; priority already did). Archiving or
  restoring takes identical Paperclip requests along (`App.archive_peers`); a
  configured group stays card by card, since it may join a project card and its
  task. Before, a twin could come back on top as soon as the list
  picked it to show ("Connect Anthropic", AUR-682/AUR-691, Dec 2026). On the phone a
  "Gesehen" counts at once, also offline (`Seen.withPending` in `core/Sorting.kt`),
  for the revision tapped; a twin that changes later is new again.
- **Sortieren:** "Für mich" and "Alle" by Priorität (the list's own order), Neueste,
  Älteste or Projekt; the Posteingang by Standard (oldest question first), Neueste,
  Älteste or Projekt/Chat. The choice is kept per list across restarts. Sorting
  works within each part of a list, so what is new, the badge and the push stay as
  they are, and swiping in a card follows the order shown. "Neueste" uses
  `changed_at`, the time Cuntrol last saw the card change (sources' own times vary;
  older servers: `verified_at`).
- **Navigation:** back from a card (button or gesture) returns to the list where
  it was, with its filters; each tab keeps its own position. In a card, swipe left
  or right for the next or previous card of the list it was opened from ("Für mich"
  or "Alle", in their order, as far as it is open; a card from a notification
  swipes through the new decisions of "Für mich").
  The order is fixed when the card opens, and back shows the card last looked at.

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

### Paperclip decisions

Paperclip decision cards with a confirmation (`paperclip_confirmation`) or
questions (`paperclip_questions`) get the cockpit's form in the card view:
accept or reject (with a reason where Paperclip asks for one), or tick the
options, fill in their details and "Sonstiges". On the list cards ("Für mich",
"Alle") a confirmation offers its two decisions directly, a decision with one
single-choice question its fixed options; free text, "Sonstiges" and several
questions open the card. Free
text does not answer them.
The form is a port of `web/app.js` (`paperclipForm`, `submitPaperclipForm`,
`paperclipDetailLinks`) in `core/.../PaperclipForm.kt`, gated by
`Attention.paperclipFormOpen`; `cuntrol/questions.py` mirrors the gate.

The answer travels as a `reply` op carrying `paperclip_response`, the structured
selection, next to `text`, the receipt the owner confirmed. The ledger's rules
above hold unchanged, and the response is part of the op's fingerprint. The
server rebuilds the receipt from the selection (`validate_response`) and refuses
the op unless both match, then resolves the interaction in Paperclip after a
fresh read of it, as the cockpit's `/api/reply` does. Paperclip stays the source
of truth: archiving a Paperclip card hides it in Cuntrol only. One
decision takes one answer: while an earlier one is on its way or unclear (here
or in the cockpit), the form is held back. Both sides test the same cases
(`core/src/test/resources/paperclip-answers.json`).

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
- `POST /app/api/push/register` / `unregister`: the phone's Firebase
  Installation ID (`<state>/app-push.json`, at most five devices).

## Push (Google FCM)

Push goes through Google's FCM (Veit's decision, 22 Nov 2026: one app, no
second push app). A message is a data-only wake-up without content:
`{"type": "sync", "new": "1", "open": "4"}`. Google sees that a message arrived
and when, never which question, card or customer. The app syncs and builds the
notification itself, so a tap opens exactly that card and the lock-screen rule
holds. New questions go out with high priority; a question closed elsewhere sends
one normal-priority message so the phone can remove its notification. If the phone
cannot reach Cuntrol after a push, it shows only "Neue Frage in Cuntrol". Without
push the app syncs every 15 minutes in the background and every 30 seconds while
open.

The app has no Firebase project built in. Cuntrol hands the project's public
values (project id, sender number, app id, API key) to the phone in the sync, and
the app starts Firebase with them: no rebuild when the project is set up or
changed. FCM addresses the phone by its Firebase Installation ID
(`register()` / `onRegistered`, message field `fid`); FCM's registration tokens
are deprecated. Auto-init stays off until the first login; Firebase analytics and
delivery statistics are off.

Setting up (Veit, once):

1. [Firebase console](https://console.firebase.google.com): new project, Google
   Analytics **off**. Add an Android app with the package `lol.cuntrol.app`
   (optionally `lol.cuntrol.app.debug` for debug builds) and download
   `google-services.json`. No SHA-1 needed.
2. Google Cloud console of the same project → IAM → Service accounts: create
   `cuntrol-fcm` with only the role **Firebase Cloud Messaging API Admin**, then
   Keys → Add key → JSON. (The default `firebase-adminsdk` key works too, but may do
   far more.)
3. On srv0: put both files into `~/.local/state/cuntrol/firebase/` as
   `google-services.json` and `service-account.json`, `chmod 600`. Another folder
   can be set as `"app": {"firebase_dir": "…"}` in the cockpit config. Cuntrol reads
   them when they change; no restart.
4. Check without a phone: `~/git/cuntrol/.venv/bin/python -m cuntrol.app_api check-fcm`
   must print "FCM-Zugang funktioniert." (a `validate_only` send to a made-up
   installation ID: Google checks the key, then refuses the target).
5. In the app the next sync registers the phone; Einstellungen →
   Benachrichtigungen says "Sofort-Benachrichtigungen sind an (Google FCM)".

Cuntrol calls only `oauth2.googleapis.com/token` and
`fcm.googleapis.com/v1/projects/<id>/messages:send`, whatever the files say.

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

### Self-update

After `assembleRelease`, publish the APK for the phones:

```sh
tools/publish-android-update.sh   # copies it to ~/.local/state/cuntrol/app-update, writes latest.json
```

The sync then carries `app_update` (version, size, SHA-256). The app downloads
`/app/api/update.apk` through the same tunnel and login, checks size and hash and
installs it with the PackageInstaller. Once the app has installed itself, Android
lets later updates through without a tap (`USER_ACTION_NOT_REQUIRED`, update
ownership). The first one after an adb or file-manager install asks once through a
notification ("Cuntrol … ist bereit"). A version that failed is tried again after
six hours.

Install on the phone by sideload (allow installs from the file manager or
browser once). Then in the app:

1. **Gerät verbinden:** paste a device link from the cockpit ("Gerät verbinden",
   valid 5 minutes) or the access key. The app keeps its own address and uses
   only the `/pair/…` part of the link.
2. **Tunnel:** the Cloudflare Access service token (Client-Id and Secret).
3. **Benachrichtigungen:** allow them when asked. Push starts by itself once
   the Firebase files are on srv0 (see "Push").

## Tunnel (Cloudflare)

The phone cannot use Tailscale. A Cloudflare Tunnel makes the cockpit reachable
for it, **behind Cloudflare Access only**. Access applies only to proxied
hostnames, so the order below never has a public hostname without Access.

Today `cuntrol.lol` resolves to srv0's tailnet address (Porkbun DNS) and Caddy
(`~/.config/paperclip-proxy/Caddyfile`) serves `https://cuntrol.lol` (checks Origin,
rewrites Host/Origin for Cuntrol) and `https://cuntrol.lol:9443` (OpenCode lanes).
Both certificates come from Let's Encrypt via **Porkbun DNS-01**.

Recommended: the tunnel gets its own name, **`app.cuntrol.lol`**; `cuntrol.lol`
stays tailnet-only. Routing `cuntrol.lol` itself through the tunnel would break
`cuntrol.lol:9443`: Cloudflare does not proxy port 9443.

Consequence of moving the nameservers to Cloudflare (needed for any tunnel
hostname in this zone): Caddy renews `cuntrol.lol` and `cuntrol.lol:9443` through
Cloudflare DNS instead of Porkbun. Since 23 Nov 2026 `paperclip-proxy` runs a Caddy
build with both `caddy-dns/porkbun` (for `paperclip.auravia.ltd`) and
`caddy-dns/cloudflare` (for the two `cuntrol.lol` sites, `dns cloudflare
{env.CLOUDFLARE_API_TOKEN}`). The token can edit DNS and read the zone of
`cuntrol.lol` only; it is in Bitwarden Secrets as
`PLATFORM_CLOUDFLARE_DNS_TOKEN_CUNTROL_LOL` and `run.sh` loads it with the Porkbun keys.
A throwaway Caddy got a Let's Encrypt staging certificate for `cuntrol.lol` this way
before the switch. The new binary needs `cap_net_bind_service` like the old one
(`sudo setcap cap_net_bind_service=+ep ~/.local/bin/caddy`); the old one is kept as
`~/.local/bin/caddy.v2.11.4-porkbun`.

Do not delegate `_acme-challenge.cuntrol.lol` by CNAME to another provider: in a full
setup Cloudflare validates its own edge certificate for `app.cuntrol.lol` (Universal
SSL, `cuntrol.lol` + `*.cuntrol.lol`) with TXT records at that name, and a CNAME
excludes any other record there (RFC 1034). Observed on 22 Nov: the edge certificate
stayed pending and the handshake failed; it was issued about 90 seconds after the
CNAME was removed (the zone was also only minutes old, so timing alone is not proof).
Cloudflare's docs do not cover this case. TXT records written through the Cloudflare
API sit next to Cloudflare's own.

1. **Cloudflare:** add the site `cuntrol.lol` (Free plan) with manual DNS entry:
   `A cuntrol.lol → 100.77.163.26` **DNS only**, nothing at `_acme-challenge`. Do
   not import Porkbun's `*.cuntrol.lol` parking wildcard. At Porkbun, set
   the two Cloudflare nameservers. Nothing new is reachable: the address is the
   tailnet's, and `app.cuntrol.lol` does not exist yet.
2. **Access first** (needs Zero Trust Free on the account and an active zone):
   Zero Trust → Access → Applications → Self-hosted, domain `app.cuntrol.lol`, all
   paths. Two policies only:
   - *Allow*: include Veit's e-mail address. The login offered in a browser is the
     account's default "Cloudflare" sign-in.
   - *Service Auth*: include the service token `cuntrol-android` (Access → Service
     credentials → Service tokens, one year). The secret is shown once; it went from
     the copy button straight into Bitwarden Secrets Manager, project "Auravia CI
     Operations": `CUNTROL_ANDROID_CF_ACCESS_CLIENT_ID` and
     `CUNTROL_ANDROID_CF_ACCESS_CLIENT_SECRET`.
3. **Tunnel that serves nothing:** install `cloudflared` to `~/.local/bin`,
   `cloudflared tunnel login` (browser), `cloudflared tunnel create cuntrol`, copy
   `examples/cloudflared.yml` to `~/.config/cuntrol/cloudflared.yml` with the tunnel
   id. Its only ingress is `http_status:404`. Route and start it:
   `cloudflared tunnel route dns cuntrol app.cuntrol.lol`, then
   `systemctl --user enable --now cuntrol-tunnel.service`.
4. **Prove Access:** (a TLS handshake failure here means Cloudflare's edge
   certificate is not issued yet; it took about two minutes after activation)
   `curl -sI https://app.cuntrol.lol/` must end at the Access
   login (302 to `*.cloudflareaccess.com`). With
   `-H "CF-Access-Client-Id: …" -H "CF-Access-Client-Secret: …"` it must reach the
   tunnel's 404. Only then go on.
5. **Caddy site for the tunnel**, loopback only (in the paperclip-proxy Caddyfile):

   ```caddy
   http://:18883 {
       bind 127.0.0.1
       @badPost expression `{method} == "POST" && {header.Origin} != "https://app.cuntrol.lol"`
       respond @badPost 403
       reverse_proxy 127.0.0.1:18882 {
           header_up Host openclaw-nuc.taild1c359.ts.net:8443
           header_up Origin https://openclaw-nuc.taild1c359.ts.net:8443
       }
   }
   ```

   Then enable the `app.cuntrol.lol → http://127.0.0.1:18883` ingress in
   `cloudflared.yml` and restart the unit.
6. **Verify:** without the token `https://app.cuntrol.lol/health` still ends at
   Access; with it, Cuntrol answers `{"ok": true}`. In the app the address is
   `https://app.cuntrol.lol`; a device link from the cockpit (which names
   `cuntrol.lol`) still works, because the app uses its own address and only the
   link's `/pair/…` part.

Set up on 22 Nov 2026 in this order. Access team domain
`black-credit-bc9f.cloudflareaccess.com`; tunnel `cuntrol` (config
`~/.config/cuntrol/cloudflared.yml`, credentials in `~/.cloudflared/`). The service
token expires on **22 Nov 2027**: create a new one before then, update both
Bitwarden entries, and paste the new pair into the app.

## Tests

- `android/core` (JVM): outbox states, exactly-once under lost responses,
  restarts and two parallel drains, follow-up token, changed revision, answered
  elsewhere, unclear delivery, CSRF refresh, Cloudflare Access rejection, the
  "Für mich" rules, notification planning, chat timeline, FCM registration.
  Paperclip form answers against the shared fixture, the form gate, detail links,
  and one answer per decision in the outbox.
- `android/app` (Robolectric): screenshots of every screen including both
  Paperclip forms; `PaperclipFormUiTest` fills them in and checks the outbox op.
  `NavigationTest`: back keeps the list position (also across tabs), swiping
  follows the "Für mich" order and back reveals the last card.
- `LiveDemoTest`: the airplane test against a real demo cockpit (fictional data,
  own port and state, stub decision page). Run with
  `CUNTROL_E2E_URL=http://127.0.0.1:18899 CUNTROL_E2E_DIR=<demo dir>`; it is
  skipped otherwise and must never point at the live cockpit.
- `tests/test_app_api.py`: ledger, conflicts, instance pinning, push without
  content and with quiet start, the signed FCM request against a fake Google, dead
  tokens, `check-fcm`, and the HTTP routing in the cockpit.
