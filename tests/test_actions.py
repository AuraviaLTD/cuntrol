import unittest
from unittest.mock import Mock, patch
from worksignal.actions import LocalActions, public_actions


class ActionTests(unittest.TestCase):
    def test_only_explicit_typed_actions_and_safe_links_are_exposed(self):
        config={'actions':{'unlock':{'kind':'unlock_bitwarden','label':'Entsperren'},
            'bad':{'kind':'open_url','url':'javascript:alert(1)'},
            'shell':{'kind':'shell','command':'arbitrary'},
            'url':{'kind':'open_url','label':'Login','url':'https://example.org/login'}}}
        actions=public_actions({'actions':['unlock','bad','shell','unknown','url']},config)
        self.assertEqual(['unlock','url'],[a['id'] for a in actions])
        self.assertEqual([],public_actions({},config))
    def test_unlock_is_immediate_deduplicated_and_uses_native_pinentry(self):
        process=Mock();process.poll.return_value=None
        runner=LocalActions()
        with patch('worksignal.actions.subprocess.Popen',return_value=process) as launch:
            self.assertEqual('running',runner.unlock()['state'])
            self.assertEqual('running',runner.unlock()['state'])
            launch.assert_called_once()
            self.assertEqual(['rbw','unlock'],launch.call_args.args[0])
            self.assertNotIn('shell',launch.call_args.kwargs)
            process.poll.return_value=0;process.returncode=0
            self.assertTrue(runner.poll());self.assertEqual('completed',runner.snapshot()['state'])
    def test_cancel_does_not_report_unlocked(self):
        process=Mock();process.poll.return_value=None
        runner=LocalActions()
        with patch('worksignal.actions.subprocess.Popen',return_value=process):runner.unlock()
        process.poll.return_value=1;process.returncode=1
        runner.poll();self.assertEqual('cancelled',runner.snapshot()['state'])

    def test_second_click_cannot_consume_finished_event_before_watcher(self):
        process=Mock();process.poll.return_value=None
        runner=LocalActions()
        with patch('worksignal.actions.subprocess.Popen',return_value=process) as launch:
            runner.unlock('first')
            process.poll.return_value=0;process.returncode=0
            self.assertEqual('first',runner.unlock('second')['event_id'])
            finished=runner.poll()
            self.assertEqual('first',finished['event_id'])
            self.assertEqual('completed',finished['state'])
            self.assertIsNone(runner.poll())
            runner.unlock('second')
            self.assertEqual('first',finished['event_id'])
            self.assertEqual(2,launch.call_count)
