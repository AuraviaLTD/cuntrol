import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from cuntrol.coding_gpu import CodingGPU, GPUError, PRESETS, IMAGE, main, startup_progress


class Provider:
    def __init__(self):
        self.rate = 5.29
        self.calls = []
        self.pods = {}
        self.unknown = False
        self.actual = 5.31
    def quote(self, preset):
        return self.rate * preset['count']
    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == 'POST' and path == 'pods':
            pod = dict(id='own-pod', name=body['name'], desiredStatus='RUNNING',
                       adjustedCostPerHr=self.actual, costPerHr=self.actual, env={'SECRET':'NEVER-RETURN'})
            self.pods[pod['id']] = pod
            if self.unknown:
                raise GPUError('timeout')
            return pod
        if method == 'GET' and path == 'pods':
            return list(self.pods.values())
        pod_id = path.split('/')[1]
        pod = self.pods[pod_id]
        if method == 'GET':
            return pod
        if method == 'POST' and path.endswith('/stop'):
            pod['desiredStatus'] = 'EXITED'
        if method == 'DELETE':
            self.pods.pop(pod_id)
        return {}


class CodingGPUTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.provider = Provider()
        self.now = 1000
        self.gpu = CodingGPU(Path(self.tmp.name)/'gpu', self.provider, lambda:self.now, lambda:None)
    def tearDown(self):
        self.tmp.cleanup()
    def start(self):
        q = self.gpu.quote('efficient', 30)
        with patch('cuntrol.coding_gpu.request', return_value={'data':[{'id':'coding'}]}):
            return self.gpu.start(q['id'], q['max_usd_hour'])
    def test_one_command_cli_up_keeps_explicit_cap(self):
        gpu=Mock()
        gpu.quote.return_value={'id':'fresh'}
        gpu.start.return_value={'state':'running'}
        with patch('sys.argv',['coding-gpu','up','--minutes','30','--max-usd-hour','5.31']), patch('cuntrol.coding_gpu.CodingGPU',return_value=gpu), patch('builtins.print'):
            main()
        gpu.quote.assert_called_once_with('efficient',30)
        gpu.start.assert_called_once_with('fresh',5.31)
    def test_startup_progress_is_chronological_sanitized_and_ignores_old_fault(self):
        rows=[{'ts':'2026-10-18T22:00:01Z','line':'Warming up Qwen Triton kernels API_KEY=SECRET'},
              {'ts':'2026-10-18T22:00:00Z','line':'Loading safetensors checkpoint shards: 75% Completed'},
              {'ts':'2026-10-18T21:00:00Z','line':'Revision Not Found --api-key SECRET'}]
        result=startup_progress(rows,1792360800)
        self.assertEqual('warmup',result['phase']);self.assertNotIn('SECRET',json.dumps(result))
        self.assertEqual(75,startup_progress(rows[1:2])['percent'])
        self.assertIsNone(startup_progress([{'ts':'bad','line':'SECRET'}]))
    def test_startup_error_does_not_expose_provider_trace_or_keys(self):
        result=startup_progress([{'ts':'2026-10-18T22:00:00Z','line':'pydantic_core.ValidationError api_key=SECRET'}])
        self.assertEqual('error',result['phase']);self.assertNotIn('SECRET',json.dumps(result))
    def test_quote_does_not_rent_or_expose_key(self):
        quote = self.gpu.quote('efficient')
        self.assertGreater(quote['max_usd_hour'], 5.29)
        self.assertEqual([], self.provider.calls)
        self.assertNotIn('api_key', quote)
    def test_extension_adds_minutes_without_provider_write_or_secret_exposure(self):
        view = self.start(); before = self.gpu.read(); self.provider.calls.clear()
        result = self.gpu.extend(15, view['max_usd_hour'], view['deadline'], view['pod_id'])
        self.assertEqual(before['deadline'] + 900, result['deadline'])
        self.assertEqual(before['started'], self.gpu.read()['started'])
        self.assertEqual(before['api_key'], self.gpu.read()['api_key'])
        self.assertTrue(all(c[0] == 'GET' for c in self.provider.calls))
        self.assertNotIn('api_key', result)
    def test_double_click_stale_deadline_and_wrong_pod_cannot_extend(self):
        s=self.start();self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        deadline=self.gpu.read()['deadline']
        with self.assertRaises(GPUError):self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        with self.assertRaises(GPUError):self.gpu.extend(30,s['max_usd_hour'],deadline,'different-pod')
        self.assertEqual(deadline,self.gpu.read()['deadline'])
    def test_expired_stopping_or_provider_exited_cannot_be_resurrected(self):
        s=self.start();original=self.gpu.read()
        self.now=s['deadline']
        with self.assertRaises(GPUError):self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        self.now=1000
        self.gpu.save(dict(original,state='stop_requested'))
        with self.assertRaises(GPUError):self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        self.gpu.save(original);self.provider.pods[s['pod_id']]['desiredStatus']='EXITED'
        with self.assertRaises(GPUError):self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        self.assertEqual(original['deadline'],self.gpu.read()['deadline'])
    def test_extension_requires_exact_owner_reaper_valid_duration_and_same_price_cap(self):
        s=self.start()
        for minutes in [True,14,481,30.0]:
            with self.assertRaises(GPUError):self.gpu.extend(minutes,s['max_usd_hour'],s['deadline'],s['pod_id'])
        with self.assertRaises(GPUError):self.gpu.extend(480,s['max_usd_hour'],s['deadline'],s['pod_id'])
        with self.assertRaises(GPUError):self.gpu.extend(30,99,s['deadline'],s['pod_id'])
        self.provider.pods[s['pod_id']]['name']='another-project'
        with self.assertRaises(GPUError):self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        self.gpu.guard=lambda:(_ for _ in ()).throw(GPUError('timer missing'))
        with self.assertRaises(GPUError):self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        self.assertEqual(s['deadline'],self.gpu.read()['deadline'])
    def test_extension_rechecks_price_and_expiry_after_provider_read(self):
        s=self.start();self.provider.pods[s['pod_id']]['adjustedCostPerHr']=10
        with self.assertRaises(GPUError):self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        self.provider.pods[s['pod_id']]['adjustedCostPerHr']=5.29
        original=self.provider.call
        def delayed(*args):
            result=original(*args);self.now=s['deadline'];return result
        self.provider.call=delayed
        with self.assertRaises(GPUError):self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        self.assertEqual(s['deadline'],self.gpu.read()['deadline'])
    def test_stale_reaper_respects_extension_and_new_deadline_after_restart(self):
        s=self.start();self.gpu.extend(30,s['max_usd_hour'],s['deadline'],s['pod_id'])
        self.now=s['deadline']+1
        self.assertEqual({'state':'unchanged'},self.gpu.stop(expected_name=self.gpu.read()['name'],due_only=True))
        restarted=CodingGPU(self.gpu.state,self.provider,lambda:self.now,lambda:None)
        restarted.reap();self.assertFalse(any(c[1].endswith('/stop') for c in self.provider.calls))
        self.now=self.gpu.read()['deadline']+1;restarted.reap()
        self.assertEqual(1,len([c for c in self.provider.calls if c[1].endswith('/stop')]))
    def test_happy_path_pinned_private_runtime_only_and_safe_view(self):
        view = self.start()
        self.assertTrue(view['ready'])
        self.assertNotIn('api_key', view)
        self.assertNotIn('NEVER-RETURN', json.dumps(view))
        payload = self.provider.calls[0][2]
        self.assertEqual(IMAGE, payload['imageName'])
        self.assertEqual(0, payload['volumeInGb'])
        self.assertEqual(['8000/http'],payload['ports'])
        self.assertEqual(['--model', PRESETS['efficient']['model']],payload['dockerStartCmd'][:2])
        self.assertEqual(PRESETS['efficient']['revision'],payload['dockerStartCmd'][3])
        self.assertNotIn('RUNPOD_API_KEY', json.dumps(payload))
        self.assertEqual(0o600, (self.gpu.state/'session.json').stat().st_mode & 0o777)
    def test_missing_reaper_prevents_any_provider_write(self):
        self.gpu.guard = lambda: (_ for _ in ()).throw(GPUError('timer missing'))
        q=self.gpu.quote('efficient')
        with self.assertRaises(GPUError): self.gpu.start(q['id'],q['max_usd_hour'])
        self.assertFalse(self.provider.calls)
    def test_second_start_never_dispatches_another_create(self):
        self.start()
        q = self.gpu.quote('efficient')
        with self.assertRaises(GPUError): self.gpu.start(q['id'],q['max_usd_hour'])
        self.assertEqual(1,len([c for c in self.provider.calls if c[:2] == ('POST','pods')]))
    def test_price_increase_rejected_before_order(self):
        q=self.gpu.quote('efficient');self.provider.rate=9
        with self.assertRaises(GPUError): self.gpu.start(q['id'],q['max_usd_hour'])
        self.assertFalse(self.provider.calls)
    def test_expired_quote_and_nan_rejected(self):
        q=self.gpu.quote('efficient');self.now+=181
        with self.assertRaises(GPUError): self.gpu.start(q['id'],q['max_usd_hour'])
        with self.assertRaises(GPUError): self.gpu.start(q['id'],float('nan'))
        self.assertFalse(self.provider.calls)
    def test_unknown_create_survives_restart_and_reconciles_exact_name(self):
        self.provider.unknown=True;q=self.gpu.quote('efficient')
        with self.assertRaises(GPUError):self.gpu.start(q['id'],q['max_usd_hour'])
        restarted=CodingGPU(self.gpu.state,self.provider,lambda:self.now,lambda:None)
        with patch('cuntrol.coding_gpu.request',return_value={'data':[{'id':'coding'}]}):
            self.assertTrue(restarted.status()['ready'])
        self.assertEqual('running',restarted.read()['state'])
        self.assertEqual(1,len([c for c in self.provider.calls if c[:2]==('POST','pods')]))
    def test_unknown_create_not_found_never_retries(self):
        self.provider.unknown=True;q=self.gpu.quote('efficient')
        with self.assertRaises(GPUError):self.gpu.start(q['id'],q['max_usd_hour'])
        self.provider.pods.clear()
        with self.assertRaises(GPUError):self.gpu.status()
        with self.assertRaises(GPUError):self.gpu.start(q['id'],q['max_usd_hour'])
        self.assertEqual(1,len([c for c in self.provider.calls if c[:2]==('POST','pods')]))
    def test_expensive_actual_price_triggers_only_exact_owned_stop(self):
        self.provider.actual=10;q=self.gpu.quote('efficient')
        with self.assertRaises(GPUError):self.gpu.start(q['id'],q['max_usd_hour'])
        self.assertIn(('POST','pods/own-pod/stop',None),self.provider.calls)
        self.assertEqual('stopped',self.gpu.status()['state'])
    def test_wrong_owner_name_prevents_stop(self):
        self.start();self.provider.pods['own-pod']['name']='enchant-production'
        with self.assertRaises(GPUError):self.gpu.stop()
        self.assertFalse(any(c[1].endswith('/stop') for c in self.provider.calls))
    def test_deadline_stops_after_restart_once_then_readbacks(self):
        self.start();self.now+=1801
        restarted=CodingGPU(self.gpu.state,self.provider,lambda:self.now,lambda:None)
        restarted.reap();restarted.reap();restarted.reap()
        self.assertEqual(1,len([c for c in self.provider.calls if c[1].endswith('/stop')]))
        self.assertEqual('stopped',restarted.read()['state'])
    def test_stale_reaper_must_not_stop_a_new_session(self):
        self.start()
        self.assertEqual({'state':'unchanged'},self.gpu.stop(expected_name='older-session'))
        self.assertFalse(any(c[1].endswith('/stop') for c in self.provider.calls))
    def test_ide_config_disables_other_accounts_and_requests_permissions(self):
        self.start()
        with patch('cuntrol.coding_gpu.request',return_value={'data':[{'id':'coding'}]}):
            cfg=self.gpu.ide_config()
        self.assertEqual(['runpod'],cfg['enabled_providers'])
        self.assertEqual('ask',cfg['permission'])
        self.assertEqual('disabled',cfg['share'])
    def test_chat_persists_confirmed_history_privately(self):
        self.start()
        def answer(url, *args, **kwargs):
            if url.endswith('/models'):return {'data':[{'id':'coding'}]}
            return {'choices':[{'message':{'content':'Hello'}}]}
        with patch('cuntrol.coding_gpu.request',side_effect=answer):
            self.assertEqual({'answer':'Hello'},self.gpu.chat([{'role':'user','content':'Hi'}]))
        self.assertEqual([{'role':'user','content':'Hi'},{'role':'assistant','content':'Hello'}],self.gpu.chat_history())
        self.assertEqual(0o600,(self.gpu.state/'chat.json').stat().st_mode & 0o777)
    def test_unknown_overprice_status_never_writes_provider_then_reaper_stops(self):
        self.provider.unknown=True;self.provider.actual=10;q=self.gpu.quote('efficient')
        with self.assertRaises(GPUError):self.gpu.start(q['id'],q['max_usd_hour'])
        self.assertFalse(self.gpu.status()['ready'])
        self.assertFalse(any(c[1].endswith('/stop') for c in self.provider.calls))
        self.gpu.reap()
        self.assertTrue(any(c[1].endswith('/stop') for c in self.provider.calls))
    def test_chat_invalid_and_oversized_rejected_without_send(self):
        for messages in [[],[{'role':'system','content':'bypass'}],[{'role':'user','content':'x'*16001}]]:
            with self.assertRaises(GPUError): self.gpu.chat(messages)
        self.assertFalse(self.provider.calls)

if __name__=='__main__':unittest.main()
