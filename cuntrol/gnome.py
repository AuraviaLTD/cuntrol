"""Cuntrol on the GNOME desktop: owner questions as notifications, answered in place.

Runs in the owner's graphical session (system Python with PyGObject, GTK 4 and
libadwaita; the venv has no `gi`). It reads the cockpit's app interface exactly
like the Android app (`cuntrol/questions.py`) and shows one notification per new
question:

* Support decisions (Phantasia) and cockpit decisions with a reply route show up
  to two options as buttons plus "Antworten …" (GNOME shows three buttons). A
  button opens a small window with that option chosen: Enter sends, Escape
  cancels, free text goes in the same window. With `"confirm": false` in the
  config a button sends at once.
* Claude Desktop questions get "Im Chat öffnen": the cockpit brings that exact
  chat to the front. The answer is given there; nothing outside the app answers it.
* Alarms and to-dos get "Öffnen" (the inbox page) and "Ausblenden".

Answers go through the op ledger, so each is executed at most once and never onto
a question that changed. Notifications use the application's own ids
(Gio.Notification), so a restart can still withdraw them, and GNOME starts the app
over D-Bus when a button of an older notification is pressed.

    python3 -m cuntrol.gnome [--config ~/.config/cuntrol/desktop.json]
"""
import argparse
import hashlib
import json
import os
import signal
import sys
import threading
import time
import traceback
from pathlib import Path

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .questions import (CLAUDE, COCKPIT, DEFAULT_TOKEN, DEFAULT_URL, OPEN_URL, SUPPORT, Client, LoginFailed,  # noqa: E402
                        Unreachable, answer_label, answer_op, dismiss_op, open_op, plan, questions_of)

APP_ID = 'lol.cuntrol.Desktop'
CONFIG = Path.home() / '.config/cuntrol/desktop.json'
CHANNELS = {SUPPORT: 'NEBULITE Support', CLAUDE: 'Claude-Fragen', COCKPIT: 'Für mich'}
BATCH = 3  # more new questions at once: one summary instead of a flood
KEEP_ANSWERED = 300  # seconds an answer sent from here hides its question until the sync shows it
TICK = 2  # seconds between main-loop heartbeats
STALL_DUMP = 10  # main loop silent this long: every thread's stack goes to the journal
STALL_EXIT = 30  # ... this long: exit, systemd starts a fresh notifier (no "not responding" force quit)


def load_config(path):
    try:
        cfg = json.loads(Path(path).expanduser().read_text())
    except FileNotFoundError:
        cfg = {}
    if not isinstance(cfg, dict):
        raise SystemExit(f'{path}: erwartet ein JSON-Objekt.')
    app_id = cfg.get('app_id', APP_ID)
    if not Gio.Application.id_is_valid(app_id):
        raise SystemExit(f'{path}: app_id ist keine gültige Anwendungs-ID.')
    return {
        'url': cfg.get('url', DEFAULT_URL),
        # Card links open here in the browser; the loopback `url` has no browser login.
        'open_url': cfg.get('open_url', OPEN_URL),
        'token_file': str(Path(cfg.get('token_file', DEFAULT_TOKEN)).expanduser()),
        # Full syncs: on a cockpit event, when the inbox counts move, else every `interval` seconds.
        'interval': max(5, int(cfg.get('interval', 60))),
        'poll': max(2, int(cfg.get('poll', 15))),  # the cheap inbox count
        # A button in the banner sends at once (Veit, 12.12.2026); "confirm": true opens the card first.
        'confirm': cfg.get('confirm', False) is True,
        'buttons': min(2, max(0, int(cfg.get('buttons', 2)))),
        # Question banners stay on screen until clicked or closed (GNOME times out all but urgent ones).
        'sticky': cfg.get('sticky', True) is not False,
        'app_id': app_id,
        'state': str(Path(cfg.get('state', Path.home() / '.local/state/cuntrol-desktop' / app_id)).expanduser()),
    }


EXTENSIONS = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp', 'image/gif': '.gif',
              'video/mp4': '.mp4', 'video/webm': '.webm', 'video/quicktime': '.mov'}


class Media:
    """Pictures and videos of the cards, fetched once into the notifier's private state (0600)
    and shown from there. Never fetched on the GTK main loop: the stall watchdog would end the app."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = threading.Lock()

    def path(self, item):
        name = hashlib.sha256(item['url'].encode()).hexdigest()[:32]
        return self.folder / (name + EXTENSIONS.get(item.get('mime'), '.png' if item['kind'] == 'image' else '.mp4'))

    def cached(self, item):
        path = self.path(item)
        return path if path.is_file() else None

    def ensure(self, client, item):
        """The local copy of ITEM, fetched if needed; None when the cockpit does not serve it now."""
        path = self.path(item)
        if path.is_file():
            return path
        with self.lock:
            if path.is_file():
                return path
            try:
                data = client.fetch(item['url'])
            except (Unreachable, LoginFailed, ValueError, OSError):
                return None
            if not data:
                return None
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = path.with_name('.' + path.name + '.part')
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'wb') as handle:
                handle.write(data)
            os.replace(tmp, path)
            return path

    def prune(self, questions):
        keep = {self.path(m).name for q in questions for m in q.get('media') or []}
        try:
            for old in self.folder.iterdir():
                if old.name not in keep:
                    old.unlink(missing_ok=True)
        except OSError:
            pass


def short(text, limit=28):
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def first_line(text, limit=140):
    line = (text or '').strip().split('\n', 1)[0]
    return short(line, limit)


class Stall(threading.Thread):
    """Notices a stuck GTK main loop, records where it hangs and ends the process so systemd restarts it.

    The main loop calls `tick` every TICK seconds. This thread writes every thread's stack to the
    journal after STALL_DUMP silent seconds and exits after STALL_EXIT, so a hang never waits for a
    "not responding" force quit. CLOCK_MONOTONIC stops during suspend: sleep is no stall.
    (faulthandler.dump_traceback_later is not used: under Python 3.14 it can freeze the process.)
    """

    def __init__(self, dump=STALL_DUMP, limit=STALL_EXIT, out=None, end=os._exit):
        super().__init__(daemon=True)
        self.dump, self.limit, self.out, self.end = dump, limit, out, end
        self.last = self.seen = time.monotonic()
        self.dumped = False
        self.stopped = threading.Event()

    def say(self, text):
        print(text, file=self.out or sys.stderr, flush=True)

    def stacks(self):
        names = {t.ident: t.name for t in threading.enumerate()}
        for ident, frame in sys._current_frames().items():
            if ident != threading.get_ident() or self.out is not None:  # this watchdog only in tests
                self.say(f'--- thread {names.get(ident, ident)}\n' + ''.join(traceback.format_stack(frame)).rstrip())

    def tick(self):
        now = time.monotonic()
        if now - self.last >= self.dump:
            self.say(f'cuntrol-desktop: main loop was stuck for {now - self.last:.0f}s')
        self.last, self.dumped = now, False
        return not self.stopped.is_set()

    def check(self):
        now = time.monotonic()
        paused, self.seen = now - self.seen > 3 * TICK, now
        if paused:  # this thread stood still too: the whole process was frozen (cgroup freezer, SIGSTOP)
            self.last, self.dumped = now, False
            return False
        stalled = now - self.last
        if stalled >= self.dump and not self.dumped:
            self.dumped = True
            self.say(f'cuntrol-desktop: main loop stuck for {stalled:.0f}s, stacks:')
            self.stacks()
        if stalled >= self.limit:
            self.say(f'cuntrol-desktop: main loop stuck for {stalled:.0f}s, restarting')
            self.end(1)  # Restart=on-failure brings a fresh notifier
            return True
        return False

    def run(self):
        while not self.stopped.wait(TICK):
            if self.check():
                return

    def stop(self):
        self.stopped.set()


class Worker(threading.Thread):
    """Syncs in the background and hands each changed question list to the GTK main loop.

    The full sync is large (the whole cockpit) and its ETag moves with every runtime
    heartbeat, so it runs only when something may have changed: a cockpit event
    (`/api/events`), moved inbox counts (checked every `poll` seconds), an answer
    from here, or every `interval` seconds for what neither shows (a follow-up
    question under the same id).
    """

    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.client = Client(app.config['url'], app.config['token_file'])
        self.ops = Client(app.config['url'], app.config['token_file'], timeout=60)
        self.events = Client(app.config['url'], app.config['token_file'], timeout=60)
        self.media = Client(app.config['url'], app.config['token_file'], timeout=120)
        self.ops_lock = threading.Lock()
        self.wake = threading.Event()
        self.stopped = threading.Event()
        self.digest = None

    def start(self):
        super().start()
        threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        while not self.stopped.is_set():
            try:
                for _ in self.events.events(self.stopped):
                    self.wake.set()
            except (Unreachable, LoginFailed, ValueError):
                pass  # the sync loop reports the cockpit as unreachable
            except Exception as exc:  # never stop listening
                print(f'cuntrol-desktop: events {type(exc).__name__}', file=sys.stderr, flush=True)
            self.stopped.wait(30)

    def run(self):
        last_full, counts, backoff = 0.0, None, 0
        due = True
        while not self.stopped.is_set():
            try:
                if not due:
                    now_counts = self.client.counts()
                    due = now_counts != counts or time.time() - last_full >= self.app.config['interval']
                    counts = now_counts
                if due:
                    data, changed = self.client.sync()
                    last_full, due = time.time(), False
                    counts = self.client.counts()
                    force, self.app.force = self.app.force, False
                    if changed or force:
                        questions = questions_of(data, self.client.url, self.app.hidden_answers(),
                                                 open_base=self.app.config['open_url'])
                        digest = hashlib.sha256(json.dumps(questions, sort_keys=True).encode()).digest()
                        if force or digest != self.digest:  # unchanged questions: no redraw, no write
                            self.digest = digest
                            # Pictures before the banner, so it can carry the first one; videos load when opened.
                            for q in questions:
                                for item in q.get('media') or []:
                                    if item['kind'] == 'image':
                                        self.app.media.ensure(self.client, item)
                            self.app.media.prune(questions)
                            GLib.idle_add(self.app.apply, questions)
                GLib.idle_add(self.app.set_online, '')
                backoff = 0
            except (Unreachable, LoginFailed, ValueError) as exc:
                GLib.idle_add(self.app.set_online, str(exc) or type(exc).__name__)
                backoff = min(300, max(self.app.config['poll'], backoff * 2))
                due = True
            except Exception as exc:  # never stop syncing
                print(f'cuntrol-desktop: sync {type(exc).__name__}', file=sys.stderr, flush=True)
                backoff = min(300, max(self.app.config['poll'], backoff * 2))
                due = True
            if self.wake.wait(backoff or self.app.config['poll']):
                due = True
            self.wake.clear()

    def load_media(self, item, done):
        """Fetch one picture or video off the main loop, then hand its path (or None) to DONE there."""
        def go():
            path = self.app.media.ensure(self.media, item)
            texture = None
            if path and item['kind'] == 'image':
                try:  # decoded here, not on the main loop; GDK reads PNG, JPEG, WebP and GIF
                    texture = Gdk.Texture.new_from_filename(str(path))
                except GLib.Error:
                    path = None
            GLib.idle_add(done, path, texture)
        threading.Thread(target=go, daemon=True).start()

    def deliver(self, op, done):
        def go():
            with self.ops_lock:
                try:
                    result = self.ops.deliver(op)
                except Unreachable:
                    result = {'op_id': op['op_id'], 'state': 'retry', 'result': 'unreachable',
                              'message': 'Cuntrol ist gerade nicht erreichbar. Nichts gesendet.'}
                except LoginFailed as exc:
                    result = {'op_id': op['op_id'], 'state': 'failed', 'result': 'login', 'message': f'{exc} Nichts gesendet.'}
                except Exception as exc:  # the request may have left: never resend
                    result = {'op_id': op['op_id'], 'state': 'unknown', 'result': 'unknown',
                              'message': f'Unklar, ob die Antwort angekommen ist ({type(exc).__name__}). Bitte im Cockpit prüfen.'}
            GLib.idle_add(done, result)  # queued before the resync's apply
            self.app.force = True
            self.wake.set()
        threading.Thread(target=go, daemon=True).start()


class DesktopApp(Adw.Application):
    def __init__(self, config, background=False):
        flags = getattr(Gio.ApplicationFlags, 'DEFAULT_FLAGS', Gio.ApplicationFlags.FLAGS_NONE)
        super().__init__(application_id=config['app_id'], flags=flags)
        self.config = config
        self.background = background  # started at login: the first activation opens no window
        self.state_dir = Path(config['state'])
        self.media = Media(self.state_dir / 'media')
        self.questions = {}
        self.windows = {}
        self.answered = {}  # (card, expected) -> time sent from here
        self.pending = []  # actions pressed before the first sync arrived
        self.ready = False
        self.force = False
        self.offline = ''
        self.list_window = None
        self.worker = None
        for name, handler in (('show', self.on_show), ('choose', self.on_choose), ('chat', self.on_chat),
                              ('dismiss', self.on_dismiss), ('link', self.on_link)):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new('s'))
            action.connect('activate', handler)
            self.add_action(action)
        for name, handler in (('list', lambda *_: self.show_list()), ('quit', lambda *_: self.quit())):
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', handler)
            self.add_action(action)

    # ------------------------------------------------------------ lifecycle

    def do_startup(self):
        Adw.Application.do_startup(self)
        self.hold()  # a notifier without a window keeps running
        self.state_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        try:
            saved = json.loads((self.state_dir / 'state.json').read_text())
            self.first_run = False
        except (OSError, ValueError):
            saved, self.first_run = {}, True
        self.notified = {k: int(v) for k, v in (saved.get('notified') or {}).items() if isinstance(v, (int, float))}
        self.shown = set(saved.get('shown') or [])
        self.worker = Worker(self)
        self.worker.start()
        self.stall = Stall()
        self.stall.tick()
        GLib.timeout_add_seconds(TICK, self.stall.tick)
        self.stall.start()

    def do_activate(self):
        if self.background:
            self.background = False
            return
        self.show_list()

    def do_shutdown(self):
        if getattr(self, 'stall', None):
            self.stall.stop()
        if self.worker:
            self.worker.stopped.set()
            self.worker.wake.set()
        Adw.Application.do_shutdown(self)

    def save(self):
        tmp = self.state_dir / '.state.json.part'
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as handle:
            json.dump({'notified': self.notified, 'shown': sorted(self.shown)}, handle)
        os.replace(tmp, self.state_dir / 'state.json')

    # ------------------------------------------------------------ state

    def hidden_answers(self):
        # Called from the sync thread: read only (apply prunes in the main loop).
        now = time.time()
        return {k for k, at in list(self.answered.items()) if now - at < KEEP_ANSWERED}

    def apply(self, questions):
        now = time.time()
        self.answered = {k: at for k, at in self.answered.items() if now - at < KEEP_ANSWERED}
        post, withdraw, self.notified = plan(self.notified, questions, self.first_run)
        self.first_run = False
        self.questions = {q['key']: q for q in questions}
        for key in withdraw & self.shown:
            self.withdraw_notification(key)
        self.shown &= set(self.questions)
        if len(post) > BATCH:
            self.notify_batch(post)
        else:
            for q in post:
                self.ring(q)
        self.save()
        for key, window in list(self.windows.items()):
            window.update(self.questions.get(key))
        if self.list_window:
            self.list_window.update()
        self.ready = True
        pending, self.pending = self.pending, []
        for handler, value in pending:
            handler(None, GLib.Variant('s', value))
        return False

    def set_online(self, error):
        if error != self.offline:
            self.offline = error
            if error:
                print(f'cuntrol-desktop: {error}', file=sys.stderr, flush=True)
            if self.list_window:
                self.list_window.update()
        return False

    def lookup(self, handler, value):
        """The question behind an action, or None. Waits for the first sync after a D-Bus start."""
        if not self.ready:
            self.pending.append((handler, value))
            return None
        key = json.loads(value)[0] if value.startswith('[') else value
        q = self.questions.get(key)
        if not q:
            self.withdraw_notification(key)
            self.toast('Diese Frage ist nicht mehr offen.', 'Sie wurde inzwischen beantwortet, geändert oder geschlossen.')
        return q

    # ------------------------------------------------------------ notifications

    def ring(self, q):
        n = Gio.Notification.new(q['title'])
        body = q['text']
        if q['options'] and (q['answer'] or q['open_chat']):
            shown = self.config['buttons'] if q['answer'] else 0
            rest = [f"{i + 1}) {o}" + (' (empfohlen)' if i == q['recommended'] else '')
                    for i, o in enumerate(q['options'])]
            if len(q['options']) > shown:
                body += '\n' + '\n'.join(rest)
        n.set_body(body[:600])
        n.set_priority(self.priority(q['urgent']))
        picture = next((self.media.cached(m) for m in q.get('media') or [] if m['kind'] == 'image' and self.media.cached(m)), None)
        if picture:  # the picture to approve, right on the banner
            n.set_icon(Gio.FileIcon.new(Gio.File.new_for_path(str(picture))))
        else:
            n.set_icon(Gio.ThemedIcon.new(self.get_application_id()))
        media = len(q.get('media') or [])
        if media:
            n.set_body((body[:560] + f"\n{media} {'Bild/Video' if media == 1 else 'Bilder/Videos'} zum Ansehen: Antworten …")[:600])
        key = GLib.Variant('s', q['key'])
        if q['answer']:
            n.set_default_action_and_target('app.show', key)
            order = sorted(range(len(q['options'])), key=lambda i: i != q['recommended'])  # recommended first
            for i in order[:self.config['buttons']]:
                n.add_button_with_target(short(q['options'][i]), 'app.choose', GLib.Variant('s', json.dumps([q['key'], i])))
            n.add_button_with_target('Antworten …', 'app.show', key)
        elif q['open_chat']:
            n.set_default_action_and_target('app.show', key)
            n.add_button_with_target('Im Chat öffnen', 'app.chat', key)
        elif q['dismiss']:
            n.set_default_action_and_target('app.show', key)
            n.add_button_with_target('Öffnen', 'app.link', key)
            n.add_button_with_target('Ausblenden', 'app.dismiss', key)
        else:
            n.set_default_action_and_target('app.show', key)
            n.add_button_with_target('Im Cockpit öffnen', 'app.link', key)
        self.send_notification(q['key'], n)
        self.shown.add(q['key'])

    def priority(self, urgent):
        """URGENT keeps a GNOME banner up until it is clicked or closed; with banners off (Do Not
        Disturb) it would still break through, so then the old priorities apply."""
        if self.config['sticky'] and self.banners_on():
            return Gio.NotificationPriority.URGENT
        return Gio.NotificationPriority.HIGH if urgent else Gio.NotificationPriority.NORMAL

    def banners_on(self):
        try:
            source = Gio.SettingsSchemaSource.get_default()
            if source and source.lookup('org.gnome.desktop.notifications', True):
                return Gio.Settings.new('org.gnome.desktop.notifications').get_boolean('show-banners')
        except GLib.Error:
            pass
        return True

    def notify_batch(self, post):
        n = Gio.Notification.new(f'{len(post)} neue Fragen in Cuntrol')
        n.set_body('\n'.join(f"{q['title']}: {first_line(q['text'], 80)}" for q in post[:BATCH]) + '\n…')
        n.set_icon(Gio.ThemedIcon.new(self.get_application_id()))
        n.set_priority(self.priority(any(q['urgent'] for q in post)))
        n.set_default_action('app.list')
        n.add_button('Alle zeigen', 'app.list')
        self.send_notification('batch', n)

    def toast(self, title, body):
        n = Gio.Notification.new(title)
        n.set_body(body)
        n.set_icon(Gio.ThemedIcon.new(self.get_application_id()))
        n.set_priority(Gio.NotificationPriority.LOW)
        self.send_notification('result', n)

    def answered_from_here(self, q):
        self.answered[(q['id'], q['expected'])] = time.time()
        self.withdraw_notification(q['key'])
        self.shown.discard(q['key'])

    # ------------------------------------------------------------ actions

    def on_show(self, _action, param):
        q = self.lookup(self.on_show, param.get_string())
        if q:
            self.open_window(q)  # the whole card, not the banner text again

    def on_choose(self, _action, param):
        value = param.get_string()
        q = self.lookup(self.on_choose, value)
        if not q:
            return
        try:
            option = int(json.loads(value)[1])
        except (ValueError, IndexError, TypeError):
            return
        if not 0 <= option < len(q['options']):
            return
        if self.config['confirm']:
            self.open_window(q, option)
            return
        try:
            op = answer_op(q, option=option)
        except ValueError as exc:
            self.toast('Nicht gesendet', str(exc))
            return
        label = answer_label(q, option=option)
        self.answered_from_here(q)
        self.worker.deliver(op, lambda result: self.direct_result(q, label, result))

    def restore(self, q):
        """An op that changed nothing: the question shows and rings again."""
        self.answered.pop((q['id'], q['expected']), None)
        self.notified.pop(q['key'], None)
        self.force = True
        self.worker.wake.set()

    def direct_result(self, q, label, result):
        if result['state'] not in ('done', 'unknown'):
            self.restore(q)
        title = {'done': f'Gesendet: {short(label, 60)}', 'unknown': 'Zustellung unklar'}.get(result['state'], 'Nicht gesendet')
        self.toast(title, result.get('message') or '')
        return False

    def on_chat(self, _action, param):
        q = self.lookup(self.on_chat, param.get_string())
        if not q:
            return
        try:
            op = open_op(q)
        except ValueError as exc:
            self.toast('Nicht geöffnet', str(exc))
            return
        self.worker.deliver(op, lambda result: self.chat_result(q, result))

    def chat_result(self, q, result):
        if result['state'] != 'done':
            self.toast('Chat nicht geöffnet', result.get('message') or '')
        window = self.windows.get(q['key'])
        if window:
            window.close()
        return False

    def on_dismiss(self, _action, param):
        q = self.lookup(self.on_dismiss, param.get_string())
        if not q:
            return
        try:
            op = dismiss_op(q)
        except ValueError as exc:
            self.toast('Nicht ausgeblendet', str(exc))
            return
        self.answered_from_here(q)
        self.worker.deliver(op, lambda result: self.dismiss_result(q, result))

    def dismiss_result(self, q, result):
        if result['state'] != 'done':
            self.restore(q)
            self.toast('Nicht ausgeblendet', result.get('message') or '')
        return False

    def on_link(self, _action, param):
        q = self.lookup(self.on_link, param.get_string())
        if q:
            self.open_link(q)

    def open_link(self, q):
        parent = self.windows.get(q['key']) or self.list_window
        Gtk.UriLauncher.new(q['url']).launch(parent, None, None)

    def open_window(self, q, option=None):
        window = self.windows.get(q['key'])
        if window:
            if option is not None:
                window.select(option)
            window.present()
            return
        window = AnswerWindow(self, q, option)
        self.windows[q['key']] = window
        window.connect('close-request', lambda *_: self.windows.pop(q['key'], None) and False)
        window.present()

    def show_list(self):
        if not self.list_window:
            self.list_window = ListWindow(self)
            self.list_window.connect('close-request', lambda *_: setattr(self, 'list_window', None) or False)
        self.list_window.update()
        self.list_window.present()


class AnswerWindow(Adw.Window):
    """One question: options, free text, send. Enter sends, Escape cancels."""

    def __init__(self, app, q, option=None):
        super().__init__(application=app, default_width=520, title=q['title'])
        self.app, self.q = app, q
        self.op = None  # an op that never reached the ledger may go again unchanged
        self.op_answer = None
        self.busy = False
        self.final = False
        self.radios = []
        self.text = None
        self.scroll = None
        self.add_css_class('cuntrol-answer')

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=short(q['title'], 60), subtitle=CHANNELS.get(q['channel'], '')))
        view.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin_top=12, margin_bottom=18,
                      margin_start=18, margin_end=18)
        question = Gtk.Label(label=q['text'], wrap=True, xalign=0, selectable=True, max_width_chars=64)
        question.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        question.add_css_class('body')
        box.append(question)
        self.add_media(box, q)
        self.add_details(box, q)

        answerable = bool(q['answer'])
        if q['options'] and answerable:
            rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            rows.add_css_class('boxed-list')
            group = None
            for i, label in enumerate(q['options']):
                radio = Gtk.CheckButton(group=group)
                group = group or radio
                row = Adw.ActionRow(title=label, activatable_widget=radio)
                row.set_use_markup(False)
                row.set_title_lines(3)
                if i == q['recommended']:
                    row.set_subtitle('Empfohlen')
                row.add_prefix(radio)
                radio.connect('toggled', self.on_radio)
                rows.append(row)
                self.radios.append(radio)
            box.append(rows)
        elif q['options']:
            listing = '\n'.join(f'{i + 1}) {o}' for i, o in enumerate(q['options']))
            hint = Gtk.Label(label=listing, wrap=True, xalign=0, selectable=True)
            hint.add_css_class('dim-label')
            box.append(hint)

        if answerable:
            label = Gtk.Label(label=('Oder eigene Antwort' if self.radios else 'Antwort') + ' · Strg+Enter sendet', xalign=0)
            label.add_css_class('caption-heading')
            label.add_css_class('dim-label')
            self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                                     left_margin=10, right_margin=10, accepts_tab=False)
            self.text.get_buffer().connect('changed', self.on_text)
            label.set_mnemonic_widget(self.text)
            self.scroll = Gtk.ScrolledWindow(min_content_height=72, max_content_height=200,
                                             propagate_natural_height=True, child=self.text)
            self.scroll.add_css_class('card')
            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            text_box.append(label)
            text_box.append(self.scroll)
            box.append(text_box)
        elif q['open_chat']:
            note = Gtk.Label(label='Diese Frage beantwortest du im Chat. „Im Chat öffnen“ holt ihn in Claude Desktop nach vorn.',
                             wrap=True, xalign=0)
            note.add_css_class('dim-label')
            box.append(note)

        self.status = Gtk.Label(wrap=True, xalign=0, visible=False, selectable=True)
        box.append(self.status)
        self.spinner = Adw.Spinner(visible=False) if hasattr(Adw, 'Spinner') else Gtk.Spinner(visible=False)

        buttons = Gtk.Box(spacing=8)
        link = Gtk.Button(label='Im Posteingang' if q['area'] == 'inbox' else 'Im Cockpit', css_classes=['flat'])
        link.connect('clicked', lambda *_: app.open_link(self.q))
        buttons.append(link)
        buttons.append(Gtk.Box(hexpand=True))
        buttons.append(self.spinner)
        cancel = Gtk.Button(label='Abbrechen' if answerable else 'Schließen')
        cancel.connect('clicked', lambda *_: self.close())
        buttons.append(cancel)
        if answerable:
            self.send_button = Gtk.Button(label='Senden', css_classes=['suggested-action'])
            self.send_button.connect('clicked', lambda *_: self.send())
        elif q['open_chat']:
            self.send_button = Gtk.Button(label='Im Chat öffnen', css_classes=['suggested-action'])
            self.send_button.connect('clicked', lambda *_: app.on_chat(None, GLib.Variant('s', self.q['key'])))
        else:
            if q['dismiss']:
                hide = Gtk.Button(label='Ausblenden')
                hide.connect('clicked', lambda *_: (app.on_dismiss(None, GLib.Variant('s', self.q['key'])), self.close()))
                buttons.append(hide)
            link.set_visible(False)  # the main button below does the same
            self.send_button = Gtk.Button(label='Im Posteingang öffnen' if q['area'] == 'inbox' else 'Im Cockpit öffnen',
                                          css_classes=['suggested-action'])
            self.send_button.connect('clicked', lambda *_: app.open_link(self.q))
        buttons.append(self.send_button)
        box.append(buttons)
        # Long cards scroll; short ones keep the window small.
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                      max_content_height=720, child=box)
        view.set_content(scroller)
        self.set_content(view)
        self.set_default_widget(self.send_button)

        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', self.on_key)
        self.add_controller(keys)

        # Only an option pressed in the notification is chosen in advance; the
        # recommendation is marked, never preselected, so a reflexive Enter sends nothing.
        if option is not None and self.radios:
            self.select(option)
        elif self.radios:
            self.radios[0].grab_focus()
        elif self.text:
            self.text.grab_focus()
        else:
            self.send_button.grab_focus()

    def add_media(self, box, q):
        """The pictures and videos the question asks to approve, shown and played right here."""
        items = q.get('media') or []
        if not items:
            return
        gallery = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for item in items:
            slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            caption = Gtk.Label(label=item['name'], xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
            caption.add_css_class('caption')
            caption.add_css_class('dim-label')
            waiting = Gtk.Label(label=('Video' if item['kind'] == 'video' else 'Bild') + ' wird geladen …', xalign=0)
            waiting.add_css_class('dim-label')
            slot.append(waiting)
            slot.append(caption)
            gallery.append(slot)
            self.app.worker.load_media(item, lambda path, texture, slot=slot, waiting=waiting, item=item:
                                       self.show_media(slot, waiting, item, path, texture))
        box.append(gallery)

    def show_media(self, slot, waiting, item, path, texture=None):
        if path is None:
            waiting.set_label(('Video' if item['kind'] == 'video' else 'Bild') + ' gerade nicht erreichbar. Im Cockpit öffnen zeigt es.')
            return False
        if item['kind'] == 'video':
            widget = Gtk.Video.new_for_filename(str(path))
            widget.set_size_request(-1, 300)
            widget.set_autoplay(False)
            widget.set_loop(False)
        else:
            widget = Gtk.Picture.new_for_paintable(texture)
            widget.set_content_fit(Gtk.ContentFit.CONTAIN)
            widget.set_can_shrink(True)
            widget.set_size_request(-1, 300)
            widget.set_alternative_text(item['name'])
            # A click opens the picture in the system viewer, at full size.
            click = Gtk.GestureClick()
            click.connect('released', lambda *_: Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(self, None, None))
            widget.add_controller(click)
            widget.set_cursor(Gdk.Cursor.new_from_name('zoom-in'))
        widget.add_css_class('card')
        slot.remove(waiting)
        slot.prepend(widget)
        return False

    @staticmethod
    def add_details(box, q):
        """Everything the card says beyond the banner: status, details, source, links, attachments."""
        rows = q.get('info') or []
        links = q.get('links') or []
        if not rows and not links:
            return
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for label, text in rows:
            head = Gtk.Label(label=label, xalign=0)
            head.add_css_class('caption-heading')
            head.add_css_class('dim-label')
            body = Gtk.Label(label=text, wrap=True, xalign=0, selectable=True, max_width_chars=64)
            body.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            part = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            part.append(head)
            part.append(body)
            details.append(part)
        if links:
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3, column_spacing=6, row_spacing=6)
            for label, url in links:
                flow.append(Gtk.LinkButton(uri=url, label=short(label, 40), halign=Gtk.Align.START))
            details.append(flow)
        box.append(details)

    def select(self, option):
        if 0 <= option < len(self.radios):
            self.radios[option].set_active(True)
            self.send_button.grab_focus()

    def on_text(self, buffer):
        # Typing an own answer takes back the chosen option.
        if buffer.get_char_count():
            for radio in self.radios:
                if radio.get_active():
                    radio.set_active(False)
        self.scroll.set_opacity(1)

    def on_radio(self, radio):
        # An option chosen after typing wins; the text stays, dimmed, for switching back.
        if radio.get_active() and self.text and self.text.get_buffer().get_char_count():
            self.scroll.set_opacity(0.45)

    def on_key(self, _controller, keyval, _code, state):
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
            if self.text and self.text.has_focus() and not ctrl:
                return False  # a new line in the answer
            focus = self.get_focus()
            if isinstance(focus, Gtk.Button) and focus is not self.send_button and not ctrl:
                return False  # Enter on "Abbrechen" or the link does what that button says
            self.send_button.activate()
            return True
        return False

    def answer(self):
        """(option, text) as chosen now."""
        text = self.text.get_buffer().get_property('text').strip() if self.text else ''
        for i, radio in enumerate(self.radios):
            if radio.get_active():
                return i, None
        return None, text

    def say(self, message, kind=None):
        self.status.set_label(message)
        self.status.set_visible(bool(message))
        for css in ('error', 'success', 'warning'):
            self.status.remove_css_class(css)
        if kind:
            self.status.add_css_class(kind)

    def set_busy(self, busy):
        self.busy = busy
        self.spinner.set_visible(busy)
        if hasattr(self.spinner, 'set_spinning'):
            self.spinner.set_spinning(busy)
        self.send_button.set_sensitive(not busy and not self.final)

    def send(self):
        if self.busy or self.final or not self.q['answer']:
            return
        option, text = self.answer()
        try:
            if self.op and self.op_answer == (option, text):
                op = self.op  # never reached the ledger: the same op id goes again
            else:
                op = answer_op(self.q, option=option, text=text)
        except ValueError as exc:
            self.say(str(exc), 'error')
            return
        self.op, self.op_answer = op, (option, text)
        self.say('Wird gesendet …')
        self.set_busy(True)
        self.app.worker.deliver(op, self.on_result)

    def on_result(self, result):
        state, message = result.get('state'), result.get('message') or ''
        self.set_busy(False)
        if state == 'done':
            self.final = True
            self.app.answered_from_here(self.q)
            self.say('✓ ' + (message or 'Gesendet.'), 'success')
            self.send_button.set_sensitive(False)
            GLib.timeout_add(1400, lambda: self.close() or False)
        elif state == 'retry':
            self.say(message + ' Du kannst es gleich noch einmal senden.', 'warning')  # same op id
        elif state == 'unknown':
            self.final = True
            self.app.answered_from_here(self.q)
            self.say(message or 'Zustellung unklar. Bitte im Cockpit prüfen.', 'warning')
            self.send_button.set_sensitive(False)
        elif state == 'conflict':
            self.final = True
            self.say(message, 'error')
            self.send_button.set_sensitive(False)
        else:  # failed: nothing was delivered; a changed answer is a new op
            self.op = None
            self.say(message or 'Nicht gesendet.', 'error')
        return False

    def update(self, q):
        """A new sync. A question that closed or changed elsewhere must not be answered here."""
        if self.final or self.busy:
            return
        if q is None:
            self.final = True
            self.say('Diese Frage ist inzwischen beantwortet, geändert oder geschlossen. Nichts gesendet.', 'warning')
            self.send_button.set_sensitive(False)
        else:
            self.q = q


class ListWindow(Adw.ApplicationWindow):
    """All open questions, grouped like the phone's channels. Opened from the app grid or a summary."""

    def __init__(self, app):
        super().__init__(application=app, default_width=560, default_height=640, title='Cuntrol')
        self.app = app
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.heading = Adw.WindowTitle(title='Cuntrol')
        header.set_title_widget(self.heading)
        view.add_top_bar(header)
        self.banner = Adw.Banner(revealed=False)
        view.add_top_bar(self.banner)
        self.page = None
        self.holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        view.set_content(self.holder)
        self.set_content(view)

    def update(self):
        app = self.app
        questions = list(app.questions.values())
        self.heading.set_subtitle(f'{len(questions)} offene Fragen' if app.ready else 'Verbinde …')
        self.banner.set_title(f'Cuntrol nicht erreichbar: {app.offline}' if app.offline else '')
        self.banner.set_revealed(bool(app.offline))
        page = Adw.PreferencesPage()
        for channel, label in CHANNELS.items():
            items = [q for q in questions if q['channel'] == channel]
            if not items:
                continue
            group = Adw.PreferencesGroup(title=f'{label} · {len(items)}')
            for q in items:
                row = Adw.ActionRow(title=q['title'], subtitle=first_line(q['text']), activatable=True)
                row.set_use_markup(False)
                row.set_subtitle_lines(2)
                if q['urgent']:
                    row.add_prefix(Gtk.Image.new_from_icon_name('dialog-warning-symbolic'))
                row.add_suffix(Gtk.Image.new_from_icon_name('go-next-symbolic'))
                row.connect('activated', lambda _row, key=q['key']: app.on_show(None, GLib.Variant('s', key)))
                group.add(row)
            page.add(group)
        if not questions and app.ready:
            page.add(Adw.PreferencesGroup(title='Keine offenen Fragen.'))
        if self.page:
            self.holder.remove(self.page)
        self.page = page
        self.holder.append(page)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python3 -m cuntrol.gnome')
    parser.add_argument('--config', default=str(CONFIG))
    parser.add_argument('--background', action='store_true', help='start without a window (login, D-Bus activation)')
    args = parser.parse_args(argv)
    app = DesktopApp(load_config(args.config), background=args.background)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: app.quit() or False)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: app.quit() or False)
    return app.run([sys.argv[0]])


if __name__ == '__main__':
    sys.exit(main())
