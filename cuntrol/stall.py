"""Watchdog for a loop that must keep ticking: records where it hangs and ends the process.

Used by the GNOME notifier (GTK main loop) and the cockpit (its watch loop, which takes the
same lock as every page request: when it stands still, the whole page stands still).
"""

import os
import sys
import threading
import time
import traceback


class Stall(threading.Thread):
    """The watched loop calls `tick` every `every` seconds. This thread writes every thread's stack
    to the journal after `dump` silent seconds and exits the process after `limit`, so systemd
    (Restart=on-failure) starts a fresh one instead of a hang waiting for a manual kill.
    CLOCK_MONOTONIC stops during suspend: sleep is no stall. A whole-process freeze (cgroup
    freezer, SIGSTOP) is not counted either, because this thread then stands still too.
    (faulthandler.dump_traceback_later is not used: under Python 3.14 it can freeze the process.)
    """

    def __init__(self, dump, limit, every=2, name='cuntrol', what='main loop', out=None, end=os._exit):
        super().__init__(daemon=True, name=f'{name}-stall')
        self.dump, self.limit, self.every, self.out, self.end = dump, limit, every, out, end
        self.label, self.what = name, what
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
            self.say(f'{self.label}: {self.what} was stuck for {now - self.last:.0f}s')
        self.last, self.dumped = now, False
        return not self.stopped.is_set()

    def check(self):
        now = time.monotonic()
        paused, self.seen = now - self.seen > 3 * self.every, now
        if paused:  # this thread stood still too: the whole process was frozen
            self.last, self.dumped = now, False
            return False
        stalled = now - self.last
        if stalled >= self.dump and not self.dumped:
            self.dumped = True
            self.say(f'{self.label}: {self.what} stuck for {stalled:.0f}s, stacks:')
            self.stacks()
        if stalled >= self.limit:
            self.say(f'{self.label}: {self.what} stuck for {stalled:.0f}s, restarting')
            self.end(1)
            return True
        return False

    def run(self):
        while not self.stopped.wait(self.every):
            if self.check():
                return

    def stop(self):
        self.stopped.set()
