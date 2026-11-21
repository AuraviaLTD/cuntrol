import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock

from cuntrol.server import App, handler_for


class CodingHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.app=App({'sources':[]},Path(self.tmp.name)/'state')
        self.app.coding_gpu=Mock()
        self.app.coding_gpu.status.return_value={'state':'idle','ready':False}
        self.app.coding_gpu.chat_history.return_value=[]
        self.server=ThreadingHTTPServer(('127.0.0.1',0),handler_for(self.app))
        self.server.daemon_threads=True
        self.port=self.server.server_port
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
    def tearDown(self):
        self.server.shutdown();self.server.server_close()
        self.app.close();self.app.instance_lock.close();self.tmp.cleanup()
    def request(self,path,body=None,auth=True,csrf=True,origin=True):
        conn=HTTPConnection('127.0.0.1',self.port,timeout=5)
        headers={'Content-Type':'application/json','Origin':f'http://127.0.0.1:{self.port}' if origin else 'https://evil.invalid'}
        if auth:headers['Cookie']='cuntrol='+self.app.session
        if csrf:headers['X-Cuntrol-CSRF']=self.app.csrf
        conn.request('POST' if body is not None else 'GET',path,json.dumps(body) if body is not None else None,headers)
        response=conn.getresponse();result=(response.status,response.read());conn.close();return result
    def test_status_is_authenticated_and_contains_csrf_for_page(self):
        self.assertEqual(401,self.request('/api/coding-gpu',auth=False)[0])
        self.app.coding_gpu.status.assert_not_called()
        status,body=self.request('/api/coding-gpu')
        self.assertEqual(200,status);self.assertEqual(self.app.csrf,json.loads(body)['csrf'])
    def test_cost_boundary_requires_session_origin_and_csrf(self):
        for flags,status in [({'auth':False},401),({'origin':False},403),({'csrf':False},403)]:
            self.assertEqual(status,self.request('/api/coding-gpu/start',{'quote_id':'quote','max_usd_hour':5.31},**flags)[0])
        self.app.coding_gpu.start.assert_not_called()
    def test_demo_never_creates(self):
        self.app.config['demo']=True
        self.assertEqual(409,self.request('/api/coding-gpu/start',{})[0])
        self.app.coding_gpu.start.assert_not_called()
    def test_only_explicit_start_passes_quote_and_cap(self):
        self.app.coding_gpu.start.return_value={'state':'running'}
        self.assertEqual(200,self.request('/api/coding-gpu/start',{'quote_id':'exact','max_usd_hour':5.31})[0])
        self.app.coding_gpu.start.assert_called_once_with('exact',5.31)
    def test_delete_requires_confirmation(self):
        self.assertEqual(409,self.request('/api/coding-gpu/delete',{})[0])
        self.app.coding_gpu.stop.assert_not_called()
    def test_extension_preserves_identity_deadline_and_cost_boundary(self):
        body={'minutes':15,'max_usd_hour':5.31,'expected_deadline':1234,'expected_pod_id':'own'}
        for flags,status in [({'auth':False},401),({'origin':False},403),({'csrf':False},403)]:
            self.assertEqual(status,self.request('/api/coding-gpu/extend',body,**flags)[0])
        self.app.coding_gpu.extend.assert_not_called()
        self.app.coding_gpu.extend.return_value={'deadline':2134}
        self.assertEqual(200,self.request('/api/coding-gpu/extend',body)[0])
        self.app.coding_gpu.extend.assert_called_once_with(15,5.31,1234,'own')
    def test_demo_cannot_extend(self):
        self.app.config['demo']=True
        self.assertEqual(409,self.request('/api/coding-gpu/extend',{})[0])
        self.app.coding_gpu.extend.assert_not_called()
    def test_unknown_action_no_dispatch(self):
        self.assertEqual(409,self.request('/api/coding-gpu/reboot',{})[0])
        self.assertFalse(self.app.coding_gpu.method_calls)
    def test_static_page_is_served(self):
        status,body=self.request('/coding-gpu')
        self.assertEqual(200,status);self.assertIn(b'Kostenpflichtig starten',body)

if __name__=='__main__':unittest.main()
