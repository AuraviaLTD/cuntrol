# Desktop notifications (GNOME)

Open owner questions appear as GNOME notifications on srv0 and can be answered
from them. The notifier is a small GTK 4 app (`cuntrol/gnome.py`). It reads the
same app interface as the Android app (`/app/api/`, see
[the Android app notes](android-app.md)) and sends answers through the same op
ledger.

## What it shows

One notification per new question, under the app id `lol.cuntrol.Desktop`.

| Question | Buttons in the notification | Click on the text |
|---|---|---|
| Support decision (Phantasia) | up to two options (the recommended one first) and "Antworten …" | answer window |
| Cockpit decision with a reply route ("Für mich", only new ones: seen or archived wait under "Für später") | up to two choices and "Antworten …" | answer window |
| Claude Desktop question | "Im Chat öffnen" | window with the question |
| Alarm, to-do | "Öffnen" (inbox page), "Ausblenden" | window with the card |
| Cockpit card without a reply route, Paperclip form | "Im Cockpit öffnen" | window with the card |

A click on the text always opens a window with the whole card, not the banner
text again: status (`outcome`), details, mail, who it waits on, due date,
earlier answers, source, when it was asked, and links to the source page and the
card's attachments. Its main button answers, opens the chat, or opens the card
in the inbox or cockpit.

Question banners stay on screen until they are clicked or closed: they go out
with priority *urgent*, the only one GNOME does not time out. With banners
switched off (Do Not Disturb) they use the old priorities, so they do not break
through. `"sticky": false` in the config brings back the timed banners.

GNOME shows at most three buttons. All options are listed in the notification
text, and the answer window shows them all.

- **Answer window:** a button in the notification opens it with that option
  chosen; Enter sends it and Escape closes it. Typing an own answer takes the
  chosen option back; Ctrl+Enter sends the text. Without a pressed button no
  option is chosen in advance. The recommendation is marked, never preselected,
  so a reflexive Enter sends nothing.
- **Buttons send at once** (owner decision, 12.12.2026): a button in the banner
  answers without opening the card; a result notification then says what
  happened, and a refused answer rings the question again. `"confirm": true` in
  the config brings back the second step (Enter or "Senden").
- **Pictures and videos to approve** show in the answer window: pictures from
  PNG, JPEG, WebP or GIF, videos (MP4, MOV, WebM) play inline through GTK's
  GStreamer backend. The notifier fetches them with its own session into
  `<state>/media/` (0600), pictures before the banner so it can carry the first
  one as its icon, videos when the window opens. Fetching and decoding never
  run on the GTK main loop.
- **Claude questions** cannot be answered from outside Claude Desktop. "Im Chat
  öffnen" asks the cockpit (`inbox_open`) to bring that exact chat to the front.
- **Rules:** the same as the Android app's (`Questions.kt`, `Attention.kt`),
  ported in `cuntrol/questions.py`. The first start is quiet: questions already
  open then do not ring. A question that closes elsewhere withdraws its
  notification. One that disappears for a feeder run is remembered for two days
  and does not ring again. More than three new questions at once give one
  summary notification.
- **App window:** opening "Cuntrol" from the app grid lists all open questions
  by channel.

Unlike the phone, the desktop allows decisions from the notification itself.
The phone keeps "Öffnen" only, because its shade and lock screen are visible to
others. srv0's desktop is only reachable through the owner's RDP login.

## Delivery

Every answer is an op with its own id (`POST /app/api/op`):

- The ledger executes an op id at most once. It refuses with a conflict, and
  sends nothing, when the card revision or the question instance changed since
  the notification was shown (Phantasia follow-ups reuse the question id), or
  when someone answered elsewhere.
- If nothing left (cockpit refused the connection), the window keeps the op and
  sends the same op id again on the next "Senden".
- If the connection broke after sending, the notifier only *asks* the ledger
  (`GET /app/api/op?id=`). It sends again only if the ledger never saw the op id.
  An unclear delivery stays "Zustellung unklar" and is never repeated.
- A stale CSRF token or a lost session is renewed. That is safe, because the
  cockpit refuses such a request before it reaches the ledger.

## Sync and cost

The notifier logs in with the cockpit's access key
(`~/.local/state/cuntrol/access-token`, the same user's file).

`/app/api/sync` is the whole cockpit, about 700 KB gzip on srv0, and it costs
0.3 to 2.4 s of cockpit time. Its ETag does not help here: the snapshot's
Telegram runtime block moves with every heartbeat. On 23 Nov 2026, eleven polls
at 15 s gave eleven full responses and not one changed question.

The notifier therefore runs a full sync only when something may have changed:

- on an event from the cockpit's `/api/events` stream, which signals each change
  of its cards;
- when the inbox counts (`/inbox/api/count`, a few bytes, checked every 15 s)
  move;
- right after an answer from here;
- otherwise every 60 s. This catches a Phantasia follow-up under the same
  question id, which leaves the counts unchanged. The inbox feeder itself runs
  once a minute.

A sync whose questions did not change redraws nothing and writes nothing. If the
cockpit is unreachable, it backs off up to five minutes, and the app window shows
a banner.

## Install on srv0

It runs under the system Python, because PyGObject, GTK 4 and libadwaita are
not in the venv (Ubuntu: `python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`).

```sh
cd ~/git/cuntrol
install -Dm644 desktop/lol.cuntrol.Desktop.desktop ~/.local/share/applications/lol.cuntrol.Desktop.desktop
install -Dm644 desktop/lol.cuntrol.Desktop.service ~/.local/share/dbus-1/services/lol.cuntrol.Desktop.service
install -Dm644 cuntrol/web/icon-192.png ~/.local/share/icons/hicolor/192x192/apps/lol.cuntrol.Desktop.png
install -Dm644 cuntrol/web/icon-512.png ~/.local/share/icons/hicolor/512x512/apps/lol.cuntrol.Desktop.png
ln -sf ~/git/cuntrol/systemd/cuntrol-desktop.service ~/.config/systemd/user/cuntrol-desktop.service
systemctl --user daemon-reload
systemctl --user enable --now cuntrol-desktop.service
```

- `python3 -m cuntrol.questions --check` checks login and sync without the GUI.
  It prints only counts.
- The unit belongs to `graphical-session.target`. It starts with the RDP login
  and stops with the session. Started at login, it opens no window.
- GNOME starts it over D-Bus (`SystemdService=`) when a button of an older
  notification is pressed while it is not running.
- The desktop file is required: GNOME Shell refuses notifications from an app
  id without one.

Optional `~/.config/cuntrol/desktop.json`:

```json
{"url": "http://127.0.0.1:18882", "interval": 60, "poll": 15, "confirm": false, "buttons": 2}
```

`url` is the cockpit (default as shown). `interval` is the longest time between
full syncs; `poll` is how often it checks the inbox counts. `token_file` defaults
to the cockpit's access key. `buttons` is 0–2 option buttons. `state` (default
`~/.local/state/cuntrol-desktop/<app id>`) holds which questions were already
shown. `app_id` is only for tests.

To remove it:

```sh
systemctl --user disable --now cuntrol-desktop.service
```

## Tests

- `tests/test_questions.py`: the question rules, the notification plan, the ops,
  and the client against a real cockpit with fictional data. The client tests
  cover a stale CSRF token, a follow-up question that refuses the old answer, a
  lost response that is only asked about, an unseen op that may go again, the
  inbox counts and the cockpit event stream.
- The GTK app was driven end to end on a private D-Bus with a stand-in for
  GNOME's notification service and a headless GTK display (`broadwayd`). The
  run covered:
  - quiet start, and a new question found through the inbox count that rings
    with the right buttons;
  - a button pressed over `org.freedesktop.Application.ActivateAction` (as GNOME
    calls it);
  - exactly one call to the stubbed decision page, the notification withdrawn
    after it;
  - a follow-up question that refuses the old answer;
  - "Im Chat öffnen" for a Claude question;
  - hiding a to-do through the ledger;
  - the "Im Cockpit öffnen" and link branches;
  - the summary for four new questions;
  - sending without confirmation, including a refused one whose follow-up
    rings.

  It never pointed at the live cockpit.
