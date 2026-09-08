import unittest
from unittest.mock import patch
from worksignal.desktop import Desktop, DeliveryError


class Context:
    def __enter__(self):return self
    def __exit__(self,*args):pass


class FakeDesktop(Desktop):
    def __init__(self,responses):
        super().__init__('unused',['a'])
        self.responses=iter(responses);self.calls=[]
    def connect(self):return Context()
    def discover(self,thread,s):return 'client','owner'
    def request(self,s,method,params,*args):
        self.calls.append((method,params))
        return next(self.responses)


class DesktopTests(unittest.TestCase):
    def test_only_explicit_pre_submission_inactive_error_can_continue(self):
        adapter=FakeDesktop([{'resultType':'error','error':'Cannot steer conversation a because its active turn already ended'},
            {'resultType':'success','result':{'result':{'turn':{'id':'turn-new'}}}}])
        receipt=adapter.send('a','hello','stable-id')
        self.assertIn('turn-new',receipt)
        self.assertEqual(['thread-follower-steer-turn','thread-follower-start-turn'],[c[0] for c in adapter.calls])
        self.assertEqual('stable-id',adapter.calls[1][1]['turnStart']['request']['clientUserMessageId'])
    def test_unloaded_task_opens_before_any_prompt(self):
        adapter=Desktop('unused',['a'],open_unloaded=True)
        responses=iter([{'result':{'clientId':'client'}},{'resultType':'error','error':'no-client-found'}, {'resultType':'success','handledByClientId':'owner'}])
        with patch.object(adapter,'request',side_effect=lambda *a,**k:next(responses)) as request, patch.object(adapter,'open_thread') as opened, patch('worksignal.desktop.time.sleep'):
            self.assertEqual(('client','owner'),adapter.discover('a',None))
            opened.assert_called_once_with('a')
            self.assertTrue(all(c.args[1] in {'initialize','thread-owner-discovery'} for c in request.call_args_list))
    def test_discovery_timeout_does_not_open_task(self):
        adapter=Desktop('unused',['a'],open_unloaded=True)
        with patch.object(adapter,'request',side_effect=[{'result':{'clientId':'client'}},{'resultType':'error','error':'timeout'}]),patch.object(adapter,'open_thread') as opened:
            with self.assertRaises(DeliveryError):adapter.discover('a',None)
            opened.assert_not_called()

    def test_uncertain_error_never_starts_another_turn(self):
        adapter=FakeDesktop([{'resultType':'error','error':'timeout'}])
        with self.assertRaises(DeliveryError) as cm:adapter.send('a','hello','stable-id')
        self.assertTrue(cm.exception.ambiguous);self.assertEqual(1,len(adapter.calls))
    def test_success_envelope_without_turn_receipt_is_not_delivery(self):
        adapter=FakeDesktop([{'resultType':'success','result':{}}])
        with self.assertRaises(DeliveryError) as cm:adapter.send('a','hello','stable-id')
        self.assertTrue(cm.exception.ambiguous)


if __name__=='__main__':unittest.main()
