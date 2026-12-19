import json
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import uuid
from pathlib import Path
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from cuntrol.server import App, handler_for
from cuntrol.store import Store
from cuntrol.access import deliver_action_results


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

    def test_seen_can_be_undone_without_changing_the_card(self):
        c, rev = self.store.get('task:example')
        self.store.mark_seen(c['id'], rev)
        self.store.unmark_seen(c['id'], rev)
        restored = self.store.snapshot()[0]
        self.assertTrue(restored['unread'])
        self.assertEqual(rev, restored['revision'])
        self.assertEqual('BLOCKER', restored['status'])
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

    def test_native_question_holds_unresolved_answers_across_source_revisions(self):
        for state in ('sending', 'queued', 'unknown'):
            with self.subTest(state=state):
                cid='paperclip-attention-issue_thread_interaction-'+str(uuid.uuid4())
                c=dict(id=cid,title='Native question',status='Waiting',visibility='private',needs_owner=True)
                self.store.import_cards([c]);_,revision=self.store.get(cid)
                rid=str(uuid.uuid4());response={'kind':'confirmation','decision':'accept'}
                self.store.begin_reply(rid,cid,revision,'Approve',request=response)
                self.store.finish_reply(rid,state,'No confirmed final receipt')
                c['title']='Same question with updated context'
                self.store.import_cards([c]);_,updated=self.store.get(cid)
                self.assertNotEqual(revision,updated)
                self.assertFalse(self.store.begin_reply(rid,cid,revision,'Approve',request=response)[1])
                with self.assertRaisesRegex(ValueError,'frühere Zustellung noch ungeklärt'):
                    self.store.begin_reply(str(uuid.uuid4()),cid,updated,'Reject',request={'kind':'confirmation','decision':'reject'})
                self.store.finish_reply(rid,'blocked','Verified no dispatch')
                self.assertTrue(self.store.begin_reply(str(uuid.uuid4()),cid,updated,'Reject',request={'kind':'confirmation','decision':'reject'})[1])

    def test_unresolved_native_answer_does_not_block_a_different_question(self):
        first=dict(id='paperclip-attention-issue_thread_interaction-'+str(uuid.uuid4()),title='First question',status='Waiting',visibility='private')
        second=dict(first,id='paperclip-attention-issue_thread_interaction-'+str(uuid.uuid4()),title='Second question')
        self.store.import_cards([first,second]);_,revision=self.store.get(first['id'])
        rid=str(uuid.uuid4());self.store.begin_reply(rid,first['id'],revision,'Answer')
        self.store.finish_reply(rid,'unknown','No receipt')
        _,revision=self.store.get(second['id'])
        self.assertTrue(self.store.begin_reply(str(uuid.uuid4()),second['id'],revision,'Answer')[1])

    def test_viewers_are_independent(self):
        c, rev = self.store.get('task:example')
        self.store.mark_seen(c['id'],rev,'alice')
        self.assertFalse(self.store.snapshot('alice')[0]['unread'])
        self.assertTrue(self.store.snapshot('bob')[0]['unread'])


class HTTPTests(unittest.TestCase):
    def native_reply_request(self):
        self.login()
        self.app.config['demo'] = False
        self.app.config['sources'][0]['visibility'] = 'private'
        interaction, issue = str(uuid.uuid4()), str(uuid.uuid4())
        record = card()
        record.update(id='paperclip-attention-issue_thread_interaction-' + interaction,
                      visibility='private', team_safe=False, needs_owner=True,
                      source_url='https://paperclip.auravia.ltd/AUR/issues/AUR-1#interaction-' + interaction,
                      evidence=f'Paperclip issue={issue}; interaction/decision={interaction}; sourceKind=issue_thread_interaction',
                      paperclip_confirmation=dict(prompt='Continue?', accept='Yes', reject='No', reject_requires_reason=True))
        self.file.write_text(json.dumps(record))
        self.app.refresh()
        current = self.app.store.snapshot()[0]
        return dict(card=current['id'], revision=current['revision'], id=str(uuid.uuid4()),
                    text='Continue?\nAntwort: Yes', paperclip_response=dict(decision='accept', reason=''))

    def private_card(self, record):
        self.login()
        self.app.config['demo'] = False
        self.app.config['sources'][0]['visibility'] = 'private'
        self.file.write_text(json.dumps(record))
        self.app.refresh()
        return self.app.snapshot()['cards'][0]

    def test_card_choice_answers_a_paperclip_question_in_one_tap(self):
        interaction, issue = str(uuid.uuid4()), str(uuid.uuid4())
        record = card()
        record.pop('thread_id')
        record.update(id='paperclip-attention-issue_thread_interaction-' + interaction, visibility='private', team_safe=False,
                      needs_owner=True, source_url='https://paperclip.auravia.ltd/AUR/issues/AUR-1#interaction-' + interaction,
                      evidence=f'Paperclip issue={issue}; interaction/decision={interaction}; sourceKind=issue_thread_interaction',
                      paperclip_questions=[dict(prompt='Status?', help_text='', required=True, selection_mode='single',
                                                allow_other=False, options=[dict(label='Erledigt', free_text=False),
                                                                            dict(label='Später', free_text=False)])])
        current = self.private_card(record)
        self.assertEqual(['Erledigt', 'Später'], [c['label'] for c in current['answer_offer']['choices']])
        choice = current['answer_offer']['choices'][1]['id']
        with patch('cuntrol.server.deliver_paperclip_reply', return_value='native receipt') as deliver:
            status, result, _ = self.request('/api/reply', {'card': current['id'], 'revision': current['revision'],
                                                            'id': str(uuid.uuid4()), 'text': 'Später', 'choice': choice})
        self.assertEqual((200, 'delivered'), (status, result['state']), result)
        self.assertEqual('Status?\nAntwort: Später', deliver.call_args.args[2])
        self.assertEqual({'answers': [{'selections': [{'option': 1, 'text': ''}], 'other': ''}]},
                         deliver.call_args.kwargs['response'])

    def test_owner_ticket_close_keeps_its_choice_for_a_retry(self):
        from cuntrol.paperclip_reply import ReplyError
        issue = str(uuid.uuid4())
        record = card()
        record.pop('thread_id')
        record.update(id='paperclip-attention-owner_issue-' + issue, visibility='private', team_safe=False, needs_owner=True,
                      source_url='https://paperclip.auravia.ltd/AUR/issues/AUR-9',
                      evidence=f'Paperclip issue={issue}; status=blocked; assigneeUserId=local-board; owner_issue')
        current = self.private_card(record)
        request = {'card': current['id'], 'revision': current['revision'], 'id': str(uuid.uuid4()),
                   'text': 'Erledigt – Ticket schließen', 'choice': 'issue:done'}
        with patch('cuntrol.server.deliver_issue_status', side_effect=[ReplyError('HTTP 422'), 'c1']) as deliver, \
                patch('cuntrol.server.deliver_paperclip_reply', return_value='c2') as comment:
            status, result, _ = self.request('/api/reply', request)
            self.assertEqual((409, 'blocked'), (status, result['state']))
            saved = self.app.store.snapshot()[0]['replies'][0]
            self.assertEqual({'choice': 'issue:done'}, saved['paperclip_response'])
            # "Erneut zustellen" sends the stored request back instead of the choice.
            retry = dict(request, paperclip_response=saved['paperclip_response'])
            retry.pop('choice')
            status, result, _ = self.request('/api/reply', retry)
            self.assertEqual((200, 'delivered'), (status, result['state']), result)
            self.assertEqual('done', deliver.call_args.args[3])
            comment.assert_not_called()
            # Free text on the same ticket is a comment, never a status change.
            status, result, _ = self.request('/api/reply', {'card': current['id'], 'revision': current['revision'],
                                                            'id': str(uuid.uuid4()), 'text': 'Bitte warten'})
        self.assertEqual(200, status, result)
        comment.assert_called_once()
        self.assertEqual(2, deliver.call_count)

    def test_notify_card_answer_through_the_cockpit(self):
        record = card()
        record.pop('thread_id')
        record.update(id='notify-web-test', visibility='private', team_safe=False, needs_owner=True,
                      outcome='Darf ich mergen? Empfehlung: ja')
        self.app.config['sources'][0]['replies'] = False
        current = self.private_card(record)
        self.assertEqual('notify', current['answer_offer']['route'])
        status, result, _ = self.request('/api/reply', {'card': current['id'], 'revision': current['revision'],
                                                        'id': str(uuid.uuid4()), 'text': 'Nein', 'choice': 'notify:no'})
        self.assertEqual((200, 'delivered'), (status, result['state']), result)
        self.assertEqual('Nein.', self.app.store.snapshot()[0]['replies'][0]['body'])

    def test_native_reply_intent_survives_confirmed_blocked_retry(self):
        from cuntrol.paperclip_reply import ReplyError
        request = self.native_reply_request()
        with patch('cuntrol.server.deliver_paperclip_reply', side_effect=[ReplyError('HTTP 422'), 'native receipt']) as deliver:
            self.assertEqual(403, self.request('/api/reply', request, {'X-Cuntrol-CSRF': ''})[0])
            deliver.assert_not_called()
            status, result, _ = self.request('/api/reply', request)
            self.assertEqual((409, 'blocked'), (status, result['state']))
            saved = self.app.store.snapshot()[0]['replies'][0]
            self.assertEqual(request['paperclip_response'], saved['paperclip_response'])
            status, result, _ = self.request('/api/reply', request)
            self.assertEqual((200, 'delivered'), (status, result['state']))
            self.assertEqual(request['paperclip_response'], deliver.call_args.kwargs['response'])
            self.assertEqual(200, self.request('/api/reply', request)[0])
            self.assertEqual(2, deliver.call_count)

    def test_native_reply_unknown_cannot_dispatch_again(self):
        from cuntrol.paperclip_reply import ReplyError
        request = self.native_reply_request()
        with patch('cuntrol.server.deliver_paperclip_reply', side_effect=ReplyError('Timeout', True)) as deliver:
            status, result, _ = self.request('/api/reply', request)
            self.assertEqual((409, 'unknown'), (status, result['state']))
            status, result, _ = self.request('/api/reply', request)
            self.assertEqual((200, 'unknown'), (status, result['state']))
            request['id'] = str(uuid.uuid4())
            self.assertEqual(409, self.request('/api/reply', request)[0])
            deliver.assert_called_once()

    def test_partial_source_failure_only_blocks_its_own_replies(self):
        self.login()
        fresh = self.root / 'personal';fresh.mkdir()
        record = card()
        record.update(id='task:personal', visibility='private', team_safe=False)
        (fresh / 'card.json').write_text(json.dumps(record))
        self.app.config['sources'].append(dict(name='Personal', path=str(fresh), visibility='private'))
        self.app.refresh()
        self.file.write_text('{broken')
        self.app.refresh()
        stale_rev = self.app.store.get('task:example')[1]
        healthy_rev = self.app.store.get('task:personal')[1]
        self.assertEqual(409, self.request('/api/reply', dict(card='task:example', revision=stale_rev,
                         text='Continue', id=str(uuid.uuid4())))[0])
        status, body, _ = self.request('/api/reply', dict(card='task:personal', revision=healthy_rev,
                                     text='Continue', id=str(uuid.uuid4())))
        self.assertEqual(200, status)
        self.assertTrue(body['ok'])
        delivered = next(c for c in self.app.store.snapshot() if c['id'] == 'task:personal')
        self.assertEqual('demo', delivered['replies'][0]['state'])

    def test_unchanged_sources_are_reused_but_replacements_assets_and_deletions_refresh(self):
        from cuntrol.sources import read_records
        with patch('cuntrol.server.read_records', wraps=read_records) as read:
            self.app.refresh()
            read.assert_not_called()
            record = json.loads(self.file.read_text())
            record['outcome'] = 'Updated source result'
            replacement = self.file.with_suffix('.tmp')
            replacement.write_text(json.dumps(record));replacement.replace(self.file)
            self.app.refresh()
            self.assertEqual('Updated source result', self.app.store.snapshot()[0]['outcome'])
            self.assertEqual(1, read.call_count)
            assets = self.source / 'assets';assets.mkdir()
            (assets / 'evidence.txt').write_text('new media metadata')
            self.app.refresh()
            self.assertEqual(2, read.call_count)
            self.file.unlink();self.app.refresh()
            self.assertEqual([], self.app.store.snapshot())
            self.assertEqual(3, read.call_count)

    def test_cached_sources_still_report_disappearance_and_recover(self):
        moved = self.source.with_name('temporarily-moved')
        self.source.rename(moved)
        self.app.refresh()
        self.assertIsNotNone(self.app.error)
        self.assertEqual(1, len(self.app.store.snapshot()))
        moved.rename(self.source)
        self.app.refresh()
        self.assertIsNone(self.app.error)

    def test_snapshot_reply_capability_uses_actual_card_route_without_ipc(self):
        from cuntrol.desktop import Desktop
        self.app.config['demo'] = False
        current = self.app.store.snapshot()[0]
        thread = current['thread_id']
        self.app.desktop = Desktop('/tmp/not-connected.sock', [])
        with patch.object(self.app.desktop, 'connect', side_effect=AssertionError('no IPC probe')):
            route = self.app.snapshot()['cards'][0]['reply_delivery']
            self.assertFalse(route['available'])
            self.assertIn('nicht eingerichtet', route['message'])
            self.app.desktop.allowed.add(thread)
            route = self.app.snapshot()['cards'][0]['reply_delivery']
            self.assertEqual(dict(available=True, message=''), route)
            self.assertFalse(self.app.reply_delivery(dict(id='task:unbound'))['available'])
            self.assertTrue(self.app.reply_delivery(dict(id='paperclip-issue-existing'))['available'])
        self.app.desktop = None
        self.assertFalse(self.app.reply_delivery(current)['available'])
        self.app.config['demo'] = True
        self.assertTrue(self.app.reply_delivery(current)['available'])
        self.assertFalse(self.app.reply_delivery(dict(id='paperclip-issue-existing'))['available'])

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
        h={'Origin':self.origin,'Cookie':self.cookie,'Content-Type':'application/json','X-Cuntrol-CSRF':self.app.csrf}
        h.update(headers or {})
        conn=HTTPConnection('127.0.0.1',self.port,timeout=3)
        conn.request('POST' if body is not None else 'GET',path,json.dumps(body) if body is not None else None,h)
        r=conn.getresponse();data=r.read();cookie=r.getheader('Set-Cookie');status=r.status;conn.close()
        return status,json.loads(data),cookie
    def login(self):
        code,body,cookie=self.request('/api/session',{'token':self.app.token})
        self.assertEqual(200,code);self.cookie=cookie.split(';')[0]
    def test_paperclip_card_cannot_enter_codex_reply_route(self):
        self.login()
        self.app.config['intake_thread'] = str(uuid.uuid4())
        source = card()
        source['id'] = 'paperclip-attention-issue_thread_interaction-real-id'
        source['needs_owner'] = True
        source['choices'] = []
        self.file.write_text(json.dumps(source))
        self.app.refresh()
        current = self.app.store.snapshot()[0]
        self.assertFalse(current.get('thread_id'))
        request = {'card': current['id'], 'revision': current['revision'],
                   'id': str(uuid.uuid4()), 'text': 'technical test'}
        self.assertEqual(403, self.request('/api/reply', request,
                          {'X-Cuntrol-CSRF': ''})[0])
        status, result, _ = self.request('/api/reply', request)
        self.assertEqual(409, status)
        self.assertIn('Paperclip', result['error'])
        self.assertEqual([], self.app.store.snapshot()[0]['replies'])
        self.assertEqual(200, self.request('/api/seen',
                         {'card': current['id'], 'revision': current['revision']})[0])

    def test_private_data_auth_csrf_host_and_source_fail_closed(self):
        self.assertEqual(401,self.request('/api/snapshot')[0])
        self.assertEqual(403,self.request('/api/session',{'token':self.app.token},{'Origin':'https://evil.invalid'})[0])
        self.login();self.assertEqual(200,self.request('/api/snapshot')[0])
        self.assertEqual(403,self.request('/api/snapshot',headers={'Host':'evil.invalid'})[0])
        c=self.app.store.snapshot()[0]
        body={'card':c['id'],'revision':c['revision']}
        self.assertEqual(403,self.request('/api/seen',body,{'X-Cuntrol-CSRF':''})[0])
        self.file.write_text('{malformed')
        self.assertEqual(409,self.request('/api/seen',body)[0])
        self.assertEqual(1,len(self.app.store.snapshot()))

    def test_machine_metrics_are_private_cached_and_separate_from_card_versions(self):
        self.assertEqual(401,self.request('/api/machines')[0])
        self.login()
        self.assertEqual(403,self.request('/api/machines',headers={'Host':'evil.invalid'})[0])
        code,disabled,_=self.request('/api/machines')
        self.assertEqual(200,code);self.assertFalse(disabled['enabled']);self.assertEqual([],disabled['machines'])
        version=self.app.version
        sample=dict(enabled=True,interval_seconds=15,machines=[dict(id='local',name='Synthetic NUC',cpu_mhz=1450)])
        with patch.object(self.app.telemetry,'snapshot',return_value=sample), patch.object(self.app.telemetry,'tick') as tick:
            self.assertEqual(sample,self.request('/api/machines')[1])
            self.assertEqual(sample,self.request('/api/machines')[1])
            tick.assert_not_called()
        self.assertEqual(version,self.app.version)

    def test_usage_snapshot_is_private_read_only_and_separate_from_cards(self):
        self.assertEqual(401,self.request('/api/usage')[0])
        self.login()
        self.assertEqual(403,self.request('/api/usage',headers={'Host':'evil.invalid'})[0])
        version=self.app.version
        sample=dict(enabled=True,state='ok',accounts=[dict(account_ref='Account A')])
        with patch.object(self.app.usage,'snapshot',return_value=sample) as snapshot:
            self.assertEqual(sample,self.request('/api/usage')[1])
            self.assertEqual(sample,self.request('/api/usage')[1])
            self.assertEqual(2,snapshot.call_count)
        self.assertEqual(version,self.app.version)

    def test_deployment_inventory_is_private_and_stop_requires_csrf(self):
        self.assertEqual(401,self.request('/api/deployments')[0])
        self.login()
        self.assertEqual(403,self.request('/api/deployments',headers={'Host':'evil.invalid'})[0])
        sample=dict(enabled=True,state='ok',projects=[])
        with patch.object(self.app.deployments,'snapshot',return_value=sample):
            self.assertEqual(sample,self.request('/api/deployments')[1])
        body=dict(repository_id=1,pipeline_number=2,confirmation='STOP')
        with patch.object(self.app.deployments,'cancel',return_value={'ok':True}) as cancel:
            self.assertEqual(403,self.request('/api/deployments/control',body,{'X-Cuntrol-CSRF':''})[0])
            self.app.config['demo']=False
            self.assertEqual(200,self.request('/api/deployments/control',body)[0])
            cancel.assert_called_once_with(1,2,'STOP')

    def test_usage_control_requires_private_session_csrf_and_explicit_non_demo_dispatch(self):
        body = dict(action='confirm_reset', action_id=str(uuid.uuid4()), runtime_ref='profile-3',
                    account_ref='account-3', confirm_one_credit=True)
        with patch.object(self.app.usage_control, 'submit', return_value={'ok':True, 'state':'confirmed'}) as submit:
            self.assertEqual(401, self.request('/api/usage/control')[0])
            self.assertEqual(401, self.request('/api/usage/control', body)[0])
            self.login()
            self.assertEqual(403, self.request('/api/usage/control', body, {'X-Cuntrol-CSRF':''})[0])
            self.assertEqual(403, self.request('/api/usage/control', body, {'Origin':'https://evil.invalid'})[0])
            self.assertEqual(409, self.request('/api/usage/control', body)[0])
            submit.assert_not_called()
            self.app.config['demo'] = False
            code, result, _ = self.request('/api/usage/control', body)
            self.assertEqual(200, code)
            self.assertEqual('confirmed', result['state'])
            submit.assert_called_once_with(body)
        sample = dict(enabled=True, profiles=[dict(ref='profile-3')], switch_ready=False,
                      switch_reason='Aktivierung noch nicht angebunden.')
        with patch.object(self.app.usage_control, 'snapshot', return_value=sample):
            self.assertEqual(sample, self.request('/api/usage/control')[1])
        with patch.object(self.app.usage_control, 'submit', side_effect=ValueError('Bestätigung fehlt.')):
            self.assertEqual(409, self.request('/api/usage/control', body)[0])

    def test_codex_busy_blocks_account_switch_only_on_observed_activity(self):
        self.assertEqual(self.app.codex_busy, self.app.usage_control.guard)
        self.assertIsNone(self.app.codex_busy())
        views = {'t-active': dict(state='active', stale=False), 't-stale': dict(state='active', stale=True)}
        class Runtime:
            def snapshot(self, thread): return views[thread]
        class Desk:
            allowed = {'t-stale'}
        with patch.object(self.app, 'runtime', Runtime()), patch.object(self.app, 'desktop', Desk()):
            self.assertIsNone(self.app.codex_busy())
            Desk.allowed = {'t-stale', 't-active'}
            self.assertIn('Codex', self.app.codex_busy())

    def test_source_change_before_action_is_rejected(self):
        self.login();c=self.app.store.snapshot()[0]
        changed=card();changed['outcome']='New version';self.file.write_text(json.dumps(changed))
        self.assertEqual(409,self.request('/api/seen',{'card':c['id'],'revision':c['revision']})[0])

    def test_seen_api_can_restore_unread_and_validates_boolean(self):
        self.login();c=self.app.store.snapshot()[0]
        body={'card':c['id'],'revision':c['revision'],'seen':True}
        self.assertEqual(200,self.request('/api/seen',body)[0])
        self.assertFalse(self.app.store.snapshot()[0]['unread'])
        body['seen']=False
        self.assertEqual(200,self.request('/api/seen',body)[0])
        self.assertTrue(self.app.store.snapshot()[0]['unread'])
        body['seen']='false'
        self.assertEqual(409,self.request('/api/seen',body)[0])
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
        self.assertEqual(403,self.request('/api/seen',body,{**remote,'X-Cuntrol-CSRF':''})[0])
        self.assertEqual(403,self.request('/api/snapshot',headers={'Host':'other.example.ts.net'})[0])
        self.assertEqual(200,self.request('/api/seen',body,remote)[0])

    def test_direct_actions_require_card_allowlist_revision_and_csrf(self):
        self.app.config['actions']={'unlock':{'kind':'unlock_bitwarden','label':'Entsperren'}}
        self.file.write_text(json.dumps(card(actions=['unlock'])));self.app.refresh()
        self.login();c=self.app.store.snapshot()[0]
        body={'card':c['id'],'revision':c['revision'],'action':'unlock'}
        with patch.object(self.app.actions,'unlock') as unlock:
            self.assertEqual(403,self.request('/api/action',body,{'X-Cuntrol-CSRF':''})[0])
            self.assertEqual(409,self.request('/api/action',{**body,'action':'unlisted'})[0])
            self.assertEqual(409,self.request('/api/action',{**body,'revision':'old'})[0])
            self.assertEqual('demo',self.request('/api/action',body)[1]['state'])
            unlock.assert_not_called()
            self.app.config['demo']=False;unlock.return_value={'state':'running','message':'Dialog'}
            self.assertEqual(200,self.request('/api/action',body)[0]);unlock.assert_called_once()
        self.assertEqual([],self.app.store.snapshot()[0]['replies'])
        self.assertEqual('BLOCKER',self.app.store.snapshot()[0]['status'])

    def action_fixture(self, kind='unlock_bitwarden'):
        self.app.config.update(demo=False, actions={'instant':dict(kind=kind,label='Sofort',url='https://example.org/login')})
        owner = '01a07933-d8f4-7561-8ef4-4ff9be056495' if kind == 'open_task' else 'demo'
        record = card(actions=['instant']); record['thread_id'] = owner; self.file.write_text(json.dumps(record))
        self.app.refresh();self.login()
        c=self.app.store.snapshot()[0]
        self.app.desktop=Mock(allowed={owner});self.app.desktop.send.return_value='confirmed turn'
        return dict(card=c['id'],revision=c['revision'],action='instant',id=str(uuid.uuid4()))

    def test_native_result_reaches_original_chat_after_source_changes_once(self):
        body=self.action_fixture()
        process=Mock();process.poll.return_value=None
        with patch('cuntrol.actions.subprocess.Popen',return_value=process) as launch, patch.object(self.app,'wake_deliveries'):
            code,result,_=self.request('/api/action',body)
            self.assertEqual(200,code);self.assertEqual('running',result['state'])
            self.request('/api/action',body)
            launch.assert_called_once();self.app.desktop.send.assert_not_called()
            # Completion stays attached to the original owner even after a changed checkpoint.
            changed=card(actions=[]);changed['thread_id']='new-owner';changed['outcome']='Changed'
            self.file.write_text(json.dumps(changed));self.app.refresh()
            process.poll.return_value=0;process.returncode=0
            self.app.poll_actions();self.app.poll_actions()
            self.assertEqual(1,deliver_action_results(self.app.action_events,self.app.desktop))
            self.assertEqual(0,deliver_action_results(self.app.action_events,self.app.desktop))
            self.assertEqual('demo',self.app.desktop.send.call_args.args[0])
            snapshot=self.app.snapshot()['cards'][0]
            self.assertEqual('delivered',snapshot['action_results'][0]['delivery_state'])
            self.assertEqual([],snapshot['replies']);self.assertEqual('BLOCKER',snapshot['status'])

    def test_link_result_is_truthful_and_browser_report_is_required(self):
        body=self.action_fixture('open_url')
        with patch.object(self.app,'wake_deliveries'):
            self.assertEqual(409,self.request('/api/action',body)[0])
            code,result,_=self.request('/api/action',{**body,'opened':True})
            self.assertEqual(200,code);self.assertEqual('opened',result['state'])
            deliver_action_results(self.app.action_events,self.app.desktop)
            prompt=self.app.desktop.send.call_args.args[1]
            self.assertIn('weder eine erfolgreiche Anmeldung',prompt)
            self.assertNotIn('https://',prompt)
            self.request('/api/action',{**body,'opened':True})
            self.assertEqual(0,deliver_action_results(self.app.action_events,self.app.desktop))
            blocked={**body,'opened':False,'id':str(uuid.uuid4())}
            self.assertEqual('blocked',self.request('/api/action',blocked)[1]['state'])
            deliver_action_results(self.app.action_events,self.app.desktop)
            self.assertIn('Fenster blockiert',self.app.desktop.send.call_args.args[1])

    def test_launch_failure_is_saved_and_reported_without_success(self):
        body=self.action_fixture()
        with patch('cuntrol.actions.subprocess.Popen',side_effect=OSError('no rbw')), patch.object(self.app,'wake_deliveries'):
            self.assertEqual('failed',self.request('/api/action',body)[1]['state'])
            deliver_action_results(self.app.action_events,self.app.desktop)
            self.assertIn('keinen bestätigten Erfolg',self.app.desktop.send.call_args.args[1])
            self.assertEqual('delivered',self.app.snapshot()['cards'][0]['action_results'][0]['delivery_state'])

    def test_open_task_is_never_dispatched_by_the_server(self):
        body=self.action_fixture('open_task')
        code,result,_=self.request('/api/action',body)
        self.assertEqual(409,code)
        self.assertIn('direkt auf diesem Gerät',result['error'])
        self.app.desktop.open_thread.assert_not_called()

    def test_pairing_is_authenticated_single_use_host_bound_and_expiring(self):
        self.app.remote_origin='https://demo.example.ts.net'
        self.assertEqual(401,self.request('/api/pair',{})[0])
        self.login()
        self.assertEqual(403,self.request('/api/pair',{}, {'X-Cuntrol-CSRF':''})[0])
        code,ticket,_=self.request('/api/pair',{})
        self.assertEqual(200,code)
        path=ticket['url'].removeprefix(self.app.remote_origin)
        self.assertEqual(403,self.request(path)[0])
        conn=HTTPConnection('127.0.0.1',self.port,timeout=3)
        conn.request('GET',path,headers={'Host':'demo.example.ts.net'})
        response=conn.getresponse();response.read()
        self.assertEqual(303,response.status)
        cookie=response.getheader('Set-Cookie');self.assertIn('; Secure',cookie)
        self.assertEqual('/',response.getheader('Location'));conn.close()
        self.assertEqual(403,self.request(path,headers={'Host':'demo.example.ts.net'})[0])
        _,ticket,_=self.request('/api/pair',{})
        path=ticket['url'].removeprefix(self.app.remote_origin)
        with patch('cuntrol.server.time.time',return_value=ticket['expires_at']+1):
            self.assertEqual(403,self.request(path,headers={'Host':'demo.example.ts.net'})[0])
        self.assertNotIn(self.app.token,json.dumps(ticket))

    def test_custom_domain_pairing_keeps_proxy_host_binding(self):
        self.app.remote_origin='https://demo.example.ts.net'
        self.app.pairing_origin='https://cuntrol.example'
        self.login()
        code,ticket,_=self.request('/api/pair',{})
        self.assertEqual(200,code)
        self.assertTrue(ticket['url'].startswith('https://cuntrol.example/pair/'))
        path=ticket['url'].removeprefix(self.app.pairing_origin)
        # A public link does not add another trusted upstream Host.
        self.assertEqual(403,self.request(path,headers={'Host':'cuntrol.example'})[0])
        self.assertEqual(403,self.request(path)[0])
        conn=HTTPConnection('127.0.0.1',self.port,timeout=3)
        conn.request('GET',path,headers={'Host':'demo.example.ts.net'})
        response=conn.getresponse();response.read()
        self.assertEqual(303,response.status)
        self.assertIn('; Secure',response.getheader('Set-Cookie'))
        self.assertEqual('/',response.getheader('Location'));conn.close()
        self.assertEqual(403,self.request(path,headers={'Host':'demo.example.ts.net'})[0])

    def test_visibility_mismatch_does_not_import_private_card(self):
        self.file.write_text(json.dumps({**card(),'visibility':'private'}));self.app.refresh()
        self.assertIsNotNone(self.app.error)
        self.assertEqual('team',self.app.store.snapshot()[0]['visibility'])


if __name__=='__main__':unittest.main()
