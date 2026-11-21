import json
import socket
import struct
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from cuntrol.desktop import Desktop, DeliveryError, MAX_FRAME_BYTES, SNAPSHOT_TIMEOUT_SECONDS


class Context:
    def __enter__(self):return self
    def __exit__(self,*args):pass


class FakeDesktop(Desktop):
    def __init__(self,responses,state='active'):
        super().__init__('unused',['a'])
        self.responses=iter(responses);self.calls=[];self.state=state
    def connect(self):return Context()
    def discover(self,thread,s):return 'client','owner'
    def runtime_state(self,*args):return self.state
    def request(self,s,method,params,*args):
        self.calls.append((method,params))
        return next(self.responses)


def snapshot(status='idle'):
    return {'type':'broadcast','method':'thread-stream-state-changed','version':11,
            'sourceClientId':'owner','params':{'conversationId':'a','hostId':'local',
            'change':{'type':'snapshot','revision':1,'conversationState':{
                'id':'a','hostId':'local','resumeState':'resumed',
                'threadRuntimeStatus':{'type':status},
                # Stale optimistic history must not cause an idle task to steer.
                'turns':[{'status':'inProgress','turnId':None}]}}}}


class Wire(Context):
    def __init__(self,events=(),raw=None,fragment=7):
        self.buffer=bytearray(raw if raw is not None else b''.join(
            struct.pack('<I',len(data))+data for data in [json.dumps(e).encode() for e in events]))
        self.timeout=18;self.timeouts=[];self.sent=[];self.fragment=fragment
    def gettimeout(self):return self.timeout
    def settimeout(self,value):self.timeout=value;self.timeouts.append(value)
    def sendall(self,data):self.sent.append(json.loads(data[4:]))
    def recv(self,n):
        if not self.buffer:raise socket.timeout('no snapshot')
        n=min(n,self.fragment,len(self.buffer));data=bytes(self.buffer[:n]);del self.buffer[:n]
        return data


class DesktopTests(unittest.TestCase):
    def test_only_explicit_pre_submission_inactive_error_can_continue(self):
        adapter=FakeDesktop([{'resultType':'error','error':'Cannot steer conversation a because its active turn already ended'},
            {'resultType':'success','result':{'result':{'turn':{'id':'turn-new'}}}}])
        receipt=adapter.send('a','hello','stable-id')
        self.assertIn('turn-new',receipt)
        self.assertEqual(['thread-follower-steer-turn','thread-follower-start-turn'],[c[0] for c in adapter.calls])
        self.assertEqual('stable-id',adapter.calls[1][1]['turnStart']['request']['clientUserMessageId'])
    def test_missing_active_id_can_continue_only_for_the_exact_owner(self):
        for error,accepted in [
            ('Cannot steer conversation a without an active turn id',True),
            ('Cannot steer conversation b without an active turn id',False),
            ('Cannot steer conversation b because its active turn already ended',False),
            ('Cannot steer conversation a without an active turn id; timeout',False)]:
            with self.subTest(error=error):
                adapter=FakeDesktop([{'resultType':'error','error':error},
                    {'resultType':'success','result':{'result':{'turn':{'id':'new-turn'}}}}])
                if accepted:
                    self.assertIn('new-turn',adapter.send('a','hello','stable-id'))
                    self.assertEqual(2,len(adapter.calls))
                else:
                    with self.assertRaises(DeliveryError) as cm:adapter.send('a','hello','stable-id')
                    self.assertTrue(cm.exception.ambiguous);self.assertEqual(1,len(adapter.calls))

    def test_success_with_error_field_never_falls_back(self):
        for result in ({'result':{'turnId':'already-accepted'}},None):
            with self.subTest(result=result):
                adapter=FakeDesktop([{'resultType':'success','error':
                    'Cannot steer conversation a because its active turn already ended','result':result}])
                if result:
                    self.assertIn('already-accepted',adapter.send('a','hello','stable-id'))
                else:
                    with self.assertRaises(DeliveryError) as cm:adapter.send('a','hello','stable-id')
                    self.assertTrue(cm.exception.ambiguous)
                self.assertEqual(1,len(adapter.calls))

    def test_verified_idle_starts_and_active_steers(self):
        for state,method in [('idle','thread-follower-start-turn'),('active','thread-follower-steer-turn'),
                             ('systemError','thread-follower-start-turn')]:
            with self.subTest(state=state):
                adapter=FakeDesktop([{'resultType':'success','result':{'result':{'turnId':'accepted-turn'}}}],state)
                self.assertIn('accepted-turn',adapter.send('a','hello','stable-id'))
                self.assertEqual([method],[c[0] for c in adapter.calls])

    def test_long_thread_can_try_steer_without_large_snapshot(self):
        adapter=FakeDesktop([{'resultType':'error','error':'Cannot steer conversation a without an active turn id'},
            {'resultType':'success','result':{'result':{'turnId':'accepted'}}}],state='idle')
        self.assertIn('accepted',adapter.send('a','hello','stable-id',prefer_steer=True))
        self.assertEqual(['thread-follower-steer-turn','thread-follower-start-turn'],
                         [call[0] for call in adapter.calls])

    def test_real_wire_snapshot_routes_idle_without_steering_stale_history(self):
        adapter=Desktop('unused',['a']);wire=Wire([snapshot()])
        with patch.object(adapter,'connect',return_value=wire),patch.object(adapter,'discover',return_value=('client','owner')), \
                patch.object(adapter,'request',return_value={'resultType':'success','result':{'result':{'turnId':'accepted'}}}) as request:
            adapter.send('a','hello','stable-id')
        self.assertEqual('thread-follower-start-turn',request.call_args.args[1])
        self.assertEqual('stable-id',request.call_args.args[2]['turnStart']['request']['clientUserMessageId'])
        self.assertEqual([True,False],[e['params']['following'] for e in wire.sent])
        self.assertTrue(all(e['targetClientIds']==['owner'] for e in wire.sent))
        self.assertEqual(18,wire.timeout)

    def test_owner_system_error_starts_new_input_once_without_replaying_failed_turn(self):
        adapter=Desktop('unused',['a']);wire=Wire([snapshot('systemError')])
        with patch.object(adapter,'connect',return_value=wire),patch.object(adapter,'discover',return_value=('client','owner')), \
                patch.object(adapter,'request',return_value={'resultType':'success','result':{'result':{'turnId':'new-turn'}}}) as request:
            self.assertIn('new-turn',adapter.send('a','hello','stable-id'))
        request.assert_called_once()
        self.assertEqual('thread-follower-start-turn',request.call_args.args[1])
        params=request.call_args.args[2]['turnStart']
        self.assertEqual('stable-id',params['request']['clientUserMessageId'])
        self.assertEqual('hello',params['request']['input'][0]['text'])
        self.assertEqual({'inheritThreadSettings':True},params['context'])
        self.assertEqual([True,False],[event['params']['following'] for event in wire.sent])

    def test_failed_start_after_system_error_is_ambiguous_and_never_retried(self):
        adapter=Desktop('unused',['a']);wire=Wire([snapshot('systemError')])
        with patch.object(adapter,'connect',return_value=wire),patch.object(adapter,'discover',return_value=('client','owner')), \
                patch.object(adapter,'request',return_value={'resultType':'error','error':'backend unavailable'}) as request:
            with self.assertRaises(DeliveryError) as error:
                adapter.send('a','hello','stable-id')
        self.assertTrue(error.exception.ambiguous)
        self.assertFalse(error.exception.retryable)
        request.assert_called_once()
        self.assertEqual('thread-follower-start-turn',request.call_args.args[1])

    def test_snapshot_ignores_other_owners_threads_hosts_versions_and_patches(self):
        wrong=[]
        for field,value in [('sourceClientId','other'),('version',10),('method','thread-queued-followups-changed'),('type','request')]:
            event=snapshot();event[field]=value;wrong.append(event)
        for field,value in [('conversationId','other'),('hostId','remote')]:
            event=snapshot();event['params'][field]=value;wrong.append(event)
        event=snapshot();event['params']['change']['type']='patches';wrong.append(event)
        wire=Wire(wrong+[snapshot('active')]);adapter=Desktop('unused',['a'])
        self.assertEqual('active',adapter.runtime_state(wire,'a','client','owner'))
        self.assertEqual([True,False],[e['params']['following'] for e in wire.sent])
        self.assertEqual(18,wire.timeout)

    def test_invalid_snapshot_or_timeout_blocks_before_any_message(self):
        invalid=[[]]
        for field,value in [('id','other'),('hostId','remote'),('resumeState','pending'),
                            ('threadRuntimeStatus',{'type':'unknown'}),('threadRuntimeStatus',None)]:
            event=snapshot();event['params']['change']['conversationState'][field]=value;invalid.append([event])
        for events in invalid:
            with self.subTest(events=events):
                adapter=Desktop('unused',['a']);wire=Wire(events)
                with patch.object(adapter,'connect',return_value=wire),patch.object(adapter,'discover',return_value=('client','owner')), \
                        patch.object(adapter,'request') as request:
                    with self.assertRaises(DeliveryError) as cm:adapter.send('a','hello','stable-id')
                    self.assertFalse(cm.exception.ambiguous);request.assert_not_called()
                self.assertEqual([True,False],[e['params']['following'] for e in wire.sent])
                self.assertEqual(18,wire.timeout)

    def test_snapshot_size_limit_and_absolute_deadline(self):
        adapter=Desktop('unused',['a'])
        wire=Wire(raw=struct.pack('<I',MAX_FRAME_BYTES+1))
        with self.assertRaises(DeliveryError) as cm:adapter.runtime_state(wire,'a','client','owner')
        self.assertFalse(cm.exception.ambiguous);self.assertEqual(18,wire.timeout)
        self.assertEqual([True,False],[e['params']['following'] for e in wire.sent])
        # A stream of unrelated frames must not extend the snapshot budget.
        wire=Wire([{'type':'broadcast','method':'other'}]*3,fragment=4096)
        with patch('cuntrol.desktop.time.monotonic',side_effect=[0,1,2,SNAPSHOT_TIMEOUT_SECONDS+1]):
            with self.assertRaises(DeliveryError):adapter.runtime_state(wire,'a','client','owner')
        self.assertEqual([True,False],[e['params']['following'] for e in wire.sent])
        self.assertEqual(18,wire.timeout)

    def test_image_heavy_owner_snapshot_above_32_mib_is_read_and_unsubscribed(self):
        event=snapshot('active')
        event['params']['change']['conversationState']['historyFixture']='x'*(33*1024*1024)
        wire=Wire([event],fragment=64*1024)
        del event
        self.assertGreater(len(wire.buffer),32*1024*1024)
        self.assertEqual('active',Desktop('unused',['a']).runtime_state(wire,'a','client','owner'))
        self.assertEqual([True,False],[e['params']['following'] for e in wire.sent])
        self.assertEqual(18,wire.timeout)

    def test_request_deadline_covers_unrelated_frames_and_slow_fragments(self):
        for wire in (Wire([{'requestId':'unrelated'}]*4,fragment=4096),
                     Wire([{'requestId':'expected','resultType':'success'}],fragment=1)):
            with self.subTest(fragment=wire.fragment):
                wire.timeout=9
                with patch('cuntrol.desktop.time.monotonic',side_effect=[0,1,2,19]):
                    with self.assertRaises(TimeoutError):Desktop.request(wire,'initialize',{})
                self.assertEqual(9,wire.timeout)
                self.assertEqual(1,len(wire.sent))

    def test_request_accepts_matching_fragmented_reply_and_restores_timeout(self):
        wire=Wire([{'requestId':'other'},{'requestId':'expected','resultType':'success'}])
        wire.timeout=9
        with patch('cuntrol.desktop.uuid.uuid4',return_value='expected'):
            result=Desktop.request(wire,'initialize',{})
        self.assertEqual('success',result['resultType']);self.assertEqual(9,wire.timeout)

    def test_request_wire_failure_restores_timeout(self):
        wire=Wire(raw=struct.pack('<I',MAX_FRAME_BYTES+1));wire.timeout=9
        with self.assertRaises(ConnectionError):Desktop.request(wire,'initialize',{})
        self.assertEqual(9,wire.timeout)

    def test_sends_to_the_same_owner_wait_then_read_fresh_state(self):
        adapter=FakeDesktop([{'resultType':'success','result':{'result':{'turnId':'accepted'}}}]*2)
        first_read=threading.Event();release=threading.Event();second_started=threading.Event();second_read=threading.Event()
        states=[]
        def state(*args):
            states.append(len(states))
            if len(states)==1:
                first_read.set()
                if not release.wait(2):raise AssertionError('test did not release first send')
                return 'idle'
            second_read.set();return 'active'
        def second():
            second_started.set();return adapter.send('a','next','second-id')
        with patch.object(adapter,'runtime_state',side_effect=state),ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(adapter.send,'a','hello','first-id')
            self.assertTrue(first_read.wait(2));other=pool.submit(second)
            try:
                self.assertTrue(second_started.wait(2));self.assertFalse(second_read.wait(.05))
            finally:release.set()
            first.result(timeout=2);other.result(timeout=2)
        self.assertEqual(['thread-follower-start-turn','thread-follower-steer-turn'],[c[0] for c in adapter.calls])

    def test_unlisted_owner_never_connects(self):
        adapter=Desktop('unused',['a'])
        with patch.object(adapter,'connect') as connect:
            with self.assertRaises(DeliveryError) as cm:adapter.send('other','hello','stable-id')
            self.assertFalse(cm.exception.ambiguous);connect.assert_not_called()
    def test_unloaded_task_opens_before_any_prompt(self):
        adapter=Desktop('unused',['a'],open_unloaded=True)
        responses=iter([{'result':{'clientId':'client'}},{'resultType':'error','error':'no-client-found'}, {'resultType':'success','handledByClientId':'owner'}])
        with patch.object(adapter,'request',side_effect=lambda *a,**k:next(responses)) as request, patch.object(adapter,'open_thread') as opened, patch('cuntrol.desktop.time.sleep'):
            self.assertEqual(('client','owner'),adapter.discover('a',None))
            opened.assert_called_once_with('a')
            self.assertTrue(all(c.args[1] in {'initialize','thread-owner-discovery'} for c in request.call_args_list))
    def test_discovery_timeout_does_not_open_task(self):
        adapter=Desktop('unused',['a'],open_unloaded=True)
        with patch.object(adapter,'request',side_effect=[{'result':{'clientId':'client'}},{'resultType':'error','error':'timeout'}]),patch.object(adapter,'open_thread') as opened:
            with self.assertRaises(DeliveryError):adapter.discover('a',None)
            opened.assert_not_called()

    def test_headless_worker_opens_task_in_user_desktop_session(self):
        thread = '01a0de83-3809-79e1-8d27-1f9029f77275'
        adapter = Desktop('unused', [thread], open_unloaded=True)
        with patch.dict('os.environ', {}, clear=True), patch('cuntrol.desktop.subprocess.run') as run, \
                patch('cuntrol.desktop.Path.stat'):
            adapter.open_thread(thread)
        command = run.call_args.args[0]
        self.assertEqual(['systemd-run', '--user'], command[:2])
        self.assertEqual(['xdg-open', 'codex://threads/' + thread + '?hostId=local'], command[-2:])

    def test_repeated_loads_are_throttled_but_new_desktop_socket_can_open(self):
        from types import SimpleNamespace
        thread = '01a0de83-3809-79e1-8d27-1f9029f77275'
        adapter = Desktop('unused', [thread], open_unloaded=True)
        first = SimpleNamespace(st_ino=1, st_mtime_ns=100)
        restarted = SimpleNamespace(st_ino=2, st_mtime_ns=200)
        with patch('cuntrol.desktop.Path.stat', side_effect=[first, first, restarted]), \
                patch('cuntrol.desktop.time.monotonic', side_effect=[10, 11, 12]), \
                patch('cuntrol.desktop.subprocess.run') as run:
            adapter.open_thread(thread)
            adapter.open_thread(thread)
            adapter.open_thread(thread)
        self.assertEqual(2, run.call_count)

    def test_uncertain_error_never_starts_another_turn(self):
        for state in ('active','idle'):
            for error in ('timeout','thread-follower-steer-turn-timeout','thread-follower-start-turn-timeout'):
                with self.subTest(state=state,error=error):
                    adapter=FakeDesktop([{'resultType':'error','error':error}],state)
                    with self.assertRaises(DeliveryError) as cm:adapter.send('a','hello','stable-id')
                    self.assertTrue(cm.exception.ambiguous);self.assertEqual(1,len(adapter.calls))
    def test_success_envelope_without_turn_receipt_is_not_delivery(self):
        for result in (None,[],True,'bad',{}, {'result':None},{'result':[]},
                       {'result':{'turn':None}},{'result':{'turn':[]}},{'result':{'turn':True}},
                       {'result':{'turn':{'id':None}}},{'result':{'turnId':True}},
                       {'result':{'turnId':' '}}):
            with self.subTest(result=result):
                adapter=FakeDesktop([{'resultType':'success','result':result}])
                with self.assertRaises(DeliveryError) as cm:adapter.send('a','hello','stable-id')
                self.assertTrue(cm.exception.ambiguous);self.assertEqual(1,len(adapter.calls))


if __name__=='__main__':unittest.main()
