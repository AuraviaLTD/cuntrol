import json
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from worksignal.server import App, handler_for
from worksignal.store import Store


def card(**kwargs):
    return dict(id='task:example', title='Example', project='Demo', status='BLOCKER', outcome='Waiting for a choice',
                next='Choose a color', visibility='team', team_safe=True, thread_id='demo', **kwargs)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name)/'state.sqlite3')
        self.store.import_cards([card()])
    def tearDown(self):
        self.tmp.cleanup()
    def test_seen_is_revision_scoped_and_does_not_resolve(self):
        c, rev = self.store.get('task:example')
        self.store.mark_seen(c['id'], rev)
        self.assertFalse(self.store.snapshot()[0]['unread'])
        self.assertEqual('BLOCKER', self.store.snapshot()[0]['status'])
        c['outcome'] = 'New result'
        self.store.import_cards([c])
        self.assertTrue(self.store.snapshot()[0]['unread'])
        self.assertEqual(1, len(self.store.snapshot()[0]['changes']))
        with self.assertRaises(ValueError):
            self.store.mark_seen(c['id'], rev)
    def test_replies_idempotent_stale_safe_and_crash_safe(self):
        c, rev = self.store.get('task:example')
        rid = str(uuid.uuid4())
        self.assertTrue(self.store.begin_reply(rid,c['id'],rev,'Blue')[1])
        self.assertFalse(self.store.begin_reply(rid,c['id'],rev,'Blue')[1])
        with self.assertRaises(ValueError):
            self.store.begin_reply(rid,c['id'],rev,'Red')
        restarted = Store(Path(self.tmp.name)/'state.sqlite3')
        self.assertEqual('unknown', restarted.snapshot()[0]['replies'][0]['state'])
        with self.assertRaises(ValueError):
            restarted.begin_reply(str(uuid.uuid4()),c['id'],rev,'Blue')
        c['outcome']='Changed';restarted.import_cards([c])
        with self.assertRaises(ValueError):
            restarted.begin_reply(str(uuid.uuid4()),c['id'],rev,'Green')
    def test_only_confirmed_blocked_reply_can_retry_same_id(self):
        c,rev=self.store.get('task:example');rid=str(uuid.uuid4())
        self.store.begin_reply(rid,c['id'],rev,'Blue');self.store.finish_reply(rid,'blocked','Not dispatched')
        self.assertTrue(self.store.begin_reply(rid,c['id'],rev,'Blue')[1])
        self.assertFalse(self.store.begin_reply(rid,c['id'],rev,'Blue')[1])
        self.store.finish_reply(rid,'unknown','No receipt')
        self.assertFalse(self.store.begin_reply(rid,c['id'],rev,'Blue')[1])
        self.store.finish_reply(rid,'blocked','Not dispatched')
        c['outcome']='Changed';self.store.import_cards([c])
        with self.assertRaises(ValueError):self.store.begin_reply(rid,c['id'],rev,'Blue')

    def test_viewers_are_independent(self):
        c, rev = self.store.get('task:example')
        self.store.mark_seen(c['id'],rev,'alice')
        self.assertFalse(self.store.snapshot('alice')[0]['unread'])
        self.assertTrue(self.store.snapshot('bob')[0]['unread'])


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.source=self.root/'records';self.source.mkdir()
        self.file=self.source/'one.json';self.file.write_text(json.dumps(card()))
        self.app=App({'demo':True,'sources':[{'path':str(self.source),'visibility':'team'}]},self.root/'state')
        self.server=ThreadingHTTPServer(('127.0.0.1',0),handler_for(self.app));self.server.daemon_threads=True
        self.port=self.server.server_port;self.origin=f'http://127.0.0.1:{self.port}'
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.cookie=''
    def tearDown(self):
        self.app.closed.set();self.server.shutdown();self.server.server_close();self.app.instance_lock.close();self.tmp.cleanup()
    def request(self,path,body=None,headers=None):
        h={'Origin':self.origin,'Cookie':self.cookie,'Content-Type':'application/json','X-Worksignal-CSRF':self.app.csrf}
        h.update(headers or {})
        conn=HTTPConnection('127.0.0.1',self.port,timeout=3)
        conn.request('POST' if body is not None else 'GET',path,json.dumps(body) if body is not None else None,h)
        r=conn.getresponse();data=r.read();cookie=r.getheader('Set-Cookie');status=r.status;conn.close()
        return status,json.loads(data),cookie
    def login(self):
        code,body,cookie=self.request('/api/session',{'token':self.app.token})
        self.assertEqual(200,code);self.cookie=cookie.split(';')[0]
    def test_private_data_auth_csrf_host_and_source_fail_closed(self):
        self.assertEqual(401,self.request('/api/snapshot')[0])
        self.assertEqual(403,self.request('/api/session',{'token':self.app.token},{'Origin':'https://evil.invalid'})[0])
        self.login();self.assertEqual(200,self.request('/api/snapshot')[0])
        self.assertEqual(403,self.request('/api/snapshot',headers={'Host':'evil.invalid'})[0])
        c=self.app.store.snapshot()[0]
        body={'card':c['id'],'revision':c['revision']}
        self.assertEqual(403,self.request('/api/seen',body,{'X-Worksignal-CSRF':''})[0])
        self.file.write_text('{malformed')
        self.assertEqual(409,self.request('/api/seen',body)[0])
        self.assertEqual(1,len(self.app.store.snapshot()))
    def test_source_change_before_action_is_rejected(self):
        self.login();c=self.app.store.snapshot()[0]
        changed=card();changed['outcome']='New version';self.file.write_text(json.dumps(changed))
        self.assertEqual(409,self.request('/api/seen',{'card':c['id'],'revision':c['revision']})[0])
    def test_demo_answer_is_never_delivered(self):
        self.login();c=self.app.store.snapshot()[0]
        request={'card':c['id'],'revision':c['revision'],'text':'Blue','id':str(uuid.uuid4())}
        self.assertEqual(200,self.request('/api/reply',request)[0])
        self.assertEqual(200,self.request('/api/reply',request)[0])
        replies=self.app.store.snapshot()[0]['replies']
        self.assertEqual(1,len(replies));self.assertEqual('demo',replies[0]['state'])
        self.assertEqual(c['revision'],replies[0]['revision'])
        self.assertEqual('BLOCKER',self.app.store.snapshot()[0]['status'])
    def test_tailnet_exact_origin_still_requires_auth_and_secure_cookie(self):
        self.app.remote_origin='https://demo.example.ts.net'
        remote={'Host':'demo.example.ts.net','Origin':self.app.remote_origin}
        self.assertEqual(401,self.request('/api/snapshot',headers=remote)[0])
        code,_,cookie=self.request('/api/session',{'token':self.app.token},remote)
        self.assertEqual(200,code);self.assertIn('; Secure',cookie)
        self.assertIn('HttpOnly',cookie)
        self.cookie=cookie.split(';')[0]
        self.assertEqual(200,self.request('/api/snapshot',headers=remote)[0])
        c=self.app.store.snapshot()[0]
        body={'card':c['id'],'revision':c['revision']}
        self.assertEqual(403,self.request('/api/seen',body,{**remote,'Origin':self.origin})[0])
        self.assertEqual(403,self.request('/api/seen',body,{**remote,'X-Worksignal-CSRF':''})[0])
        self.assertEqual(403,self.request('/api/snapshot',headers={'Host':'other.example.ts.net'})[0])
        self.assertEqual(200,self.request('/api/seen',body,remote)[0])

    def test_visibility_mismatch_does_not_import_private_card(self):
        self.file.write_text(json.dumps({**card(),'visibility':'private'}));self.app.refresh()
        self.assertIsNotNone(self.app.error)
        self.assertEqual('team',self.app.store.snapshot()[0]['visibility'])


if __name__=='__main__':unittest.main()
