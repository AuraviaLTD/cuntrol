import io
import time
import unittest

from cuntrol.stall import Stall


class StallTest(unittest.TestCase):
    def make(self):
        out, ended = io.StringIO(), []
        return Stall(10, 30, every=1, name='cuntrol', what='watch loop', out=out, end=ended.append), out, ended

    def test_ticking_loop_is_no_stall(self):
        stall, out, ended = self.make()
        stall.tick()
        self.assertFalse(stall.check())
        self.assertEqual((ended, out.getvalue()), ([], ''))

    def test_stuck_loop_dumps_stacks_once_then_exits_for_restart(self):
        stall, out, ended = self.make()
        stall.last = time.monotonic() - 12
        self.assertFalse(stall.check())
        self.assertFalse(stall.check())
        self.assertEqual(out.getvalue().count('stacks:'), 1)
        self.assertIn('--- thread', out.getvalue())
        stall.last = time.monotonic() - 31
        self.assertTrue(stall.check())
        self.assertEqual(ended, [1])
        self.assertIn('cuntrol: watch loop stuck for 31s, restarting', out.getvalue())

    def test_frozen_process_is_no_stall(self):
        stall, out, ended = self.make()
        stall.last = stall.seen = time.monotonic() - 200
        self.assertFalse(stall.check())
        self.assertEqual((ended, out.getvalue()), ([], ''))


class CockpitWatchdogTest(unittest.TestCase):
    def test_config_sets_or_switches_off_the_watchdog(self):
        from cuntrol import server
        self.assertIsNone(server.watchdog({'watchdog': {'exit': 0}}))
        guard = server.watchdog({'watchdog': {'dump': 5, 'exit': 50}})
        try:
            self.assertEqual((guard.dump, guard.limit, guard.what), (5, 50, 'watch loop'))
        finally:
            guard.stop()
        guard = server.watchdog({})
        try:
            self.assertEqual((guard.dump, guard.limit), (server.WATCHDOG_DUMP, server.WATCHDOG_EXIT))
        finally:
            guard.stop()


if __name__ == '__main__':
    unittest.main()
