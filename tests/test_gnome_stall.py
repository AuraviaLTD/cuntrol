import io
import time
import unittest

try:
    from cuntrol.gnome import Stall
except (ImportError, ValueError):  # no GTK 4 / libadwaita on this machine
    Stall = None


@unittest.skipIf(Stall is None, 'GTK not available')
class StallTest(unittest.TestCase):
    def make(self):
        out, ended = io.StringIO(), []
        return Stall(dump=10, limit=30, out=out, end=ended.append), out, ended

    def test_ticking_loop_is_no_stall(self):
        stall, out, ended = self.make()
        stall.tick()
        self.assertFalse(stall.check())
        self.assertEqual((ended, out.getvalue()), ([], ''))

    def test_stuck_loop_dumps_stacks_once(self):
        stall, out, ended = self.make()
        stall.last = time.monotonic() - 12
        self.assertFalse(stall.check())
        self.assertFalse(stall.check())
        text = out.getvalue()
        self.assertEqual(text.count('stacks:'), 1)
        self.assertIn('--- thread', text)
        self.assertEqual(ended, [])

    def test_long_stall_exits_for_restart(self):
        stall, out, ended = self.make()
        stall.last = time.monotonic() - 31
        self.assertTrue(stall.check())
        self.assertEqual(ended, [1])
        self.assertIn('restarting', out.getvalue())

    def test_frozen_process_is_no_stall(self):
        stall, out, ended = self.make()
        stall.last = stall.seen = time.monotonic() - 200  # cgroup freezer stopped every thread
        self.assertFalse(stall.check())
        self.assertEqual((ended, out.getvalue()), ([], ''))
        self.assertFalse(stall.check())

    def test_recovery_is_logged(self):
        stall, out, ended = self.make()
        stall.last = time.monotonic() - 12
        self.assertTrue(stall.tick())
        self.assertIn('main loop was stuck for 12s', out.getvalue())

    def test_stop_ends_ticking(self):
        stall, out, ended = self.make()
        stall.stop()
        self.assertFalse(stall.tick())


if __name__ == '__main__':
    unittest.main()
