import copy
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cuntrol.desktop import Desktop, DeliveryError
from cuntrol.runtime import (RuntimeObserver, normalize_request, request_revision, response_parameters,
                             project_state, scope_runtime, compact_state, apply_patches)


def user_request():
    return dict(id=17, method='item/tool/requestUserInput', params=dict(threadId='owner', turnId='turn-1',
        questions=[dict(id='choice', header='Wahl', question='Welche Farbe?', isSecret=False,
                        options=[dict(label='Blau', description='Erste Option')])]))


def state(status='active'):
    return dict(id='owner', hostId='local', resumeState='resumed', threadRuntimeStatus=dict(type=status, activeFlags=[]),
                updatedAt=1700000000000, requests=[], latestTokenUsageInfo=dict(total=dict(totalTokens=123), secret='drop'),
                turns=[dict(turnId='turn-1', status='inProgress', items=[dict(type='agentMessage', id='message-1', text='Ich prüfe den Zustand.'),
                       dict(type='todo-list', plan=[dict(step='Prüfen', status='in_progress')])])])


def event(value=None, revision=1, patches=None, base=1, owner='client-owner'):
    change = dict(type='snapshot', revision=revision, conversationState=value or state()) if patches is None else dict(type='patches', revision=revision, baseRevision=base, patches=patches)
    return dict(type='broadcast', method='thread-stream-state-changed', version=11, sourceClientId=owner,
                params=dict(hostId='local', conversationId='owner', change=change))


class ProjectionTests(unittest.TestCase):
    def test_active_waiting_final_failure_and_usage_are_distinct(self):
        source = state()
        active = project_state(source, 100)
        self.assertEqual('active', active['state']); self.assertIsNone(active['result'])
        self.assertEqual('commentary', active['activity']['kind'])
        self.assertEqual('turn-1', active['activity']['turn_id'])
        self.assertEqual([dict(step='Prüfen', status='in_progress')], active['plan'])
        self.assertEqual('turn-1', active['plan_turn_id'])
        self.assertEqual(dict(total=dict(totalTokens=123)), active['usage'])
        source['requests'] = [user_request()]
        self.assertEqual('waiting_input', project_state(source)['state'])
        source['requests'] = []
        source['threadRuntimeStatus']['activeFlags'] = ['waitingOnApproval']
        self.assertEqual('waiting_approval', project_state(source)['state'])
        source['threadRuntimeStatus'] = dict(type='idle')
        source['turns'][0].update(status='completed', items=[dict(type='agentMessage', text='Ergebnis [Datei](/tmp/result.csv)')])
        done = project_state(source)
        self.assertEqual('idle', done['state']);self.assertEqual('/tmp/result.csv', done['result']['files'][0]['path'])
        self.assertEqual('turn-1', done['result']['turn_id']);self.assertIsNone(done['activity'])
        source['turns'][0].update(status='failed', error=dict(message='Befehl fehlgeschlagen'))
        self.assertEqual('failed', project_state(source)['state'])
        self.assertFalse(project_state(source)['error']['will_retry'])
        self.assertEqual('turn-1', project_state(source)['error']['turn_id'])

    def test_canonical_history_is_used_when_turns_array_is_empty(self):
        source = state();latest = source['turns'].pop()
        source['turnHistory'] = dict(kind='canonical', history=dict(entitiesByKey={'latest':latest}, islands=[dict(entries=[dict(value='latest')])]))
        self.assertEqual('turn-1', project_state(source)['turn_id'])
        self.assertEqual('Ich prüfe den Zustand.', project_state(source)['activity']['text'])

    def test_pending_native_request_is_bounded_and_has_stable_revision(self):
        source = user_request();normalized = normalize_request(source)
        self.assertTrue(normalized['can_respond']);self.assertEqual('17', normalized['id'])
        self.assertEqual('turn-1', normalized['turn_id'])
        self.assertEqual(normalized['revision'], request_revision(copy.deepcopy(source)))
        method, params = response_parameters(source, {'answers':{'choice':['Blau']}}, normalized['revision'])
        self.assertEqual('thread-follower-submit-user-input', method)
        self.assertEqual({'choice':{'answers':['Blau']}}, params['response']['answers'])
        with self.assertRaises(DeliveryError):response_parameters(source, {'answers':{'wrong':['Blue']}}, normalized['revision'])
        with self.assertRaises(DeliveryError):response_parameters(source, {'answers':{'choice':['Blue']}}, 'stale')

    def test_approval_responses_cannot_grant_unrequested_scope(self):
        command=dict(id='cmd',method='item/commandExecution/requestApproval',params=dict(threadId='owner',command='echo fixture',availableDecisions=['decline']))
        self.assertEqual(['decline'], [c['value'] for c in normalize_request(command)['choices']])
        with self.assertRaises(DeliveryError):response_parameters(command, dict(decision='accept'), request_revision(command))
        permissions=dict(id='p',method='item/permissions/requestApproval',params=dict(threadId='owner',permissions={'network':{'enabled':True}}))
        method, params=response_parameters(permissions,dict(decision='accept'),request_revision(permissions))
        self.assertEqual('thread-follower-permissions-request-approval-response',method)
        self.assertEqual({'permissions':permissions['params']['permissions'],'scope':'turn'},params['response'])
        with self.assertRaises(DeliveryError):response_parameters(permissions,dict(decision='acceptForSession'),request_revision(permissions))

    def test_general_mcp_form_is_not_turned_into_blanket_consent(self):
        request=dict(id='mcp',method='mcpServer/elicitation/request',params=dict(threadId='owner',mode='form',requestedSchema={'type':'object','properties':{'account':{'type':'string'}}}))
        self.assertFalse(normalize_request(request)['can_respond'])
        with self.assertRaises(DeliveryError):response_parameters(request,dict(decision='accept'),request_revision(request))
        request['params']['requestedSchema']['properties']={}
        self.assertTrue(normalize_request(request)['can_respond'])

    def test_approval_accept_requires_complete_command_permissions_or_file_changes(self):
        requests = [
            dict(id='cmd', method='item/commandExecution/requestApproval', params=dict(command='x' * 6001)),
            dict(id='cmd-context', method='item/commandExecution/requestApproval', params=dict(command='echo check', additionalPermissions={'paths': ['x' * 6001]})),
            dict(id='file', method='item/fileChange/requestApproval', params=dict(reason='Change needed')),
            dict(id='permissions', method='item/permissions/requestApproval', params=dict(permissions={'reason': 'x' * 6001})),
        ]
        for request in requests:
            self.assertNotIn('accept', [choice['value'] for choice in normalize_request(request)['choices']])
            with self.assertRaises(DeliveryError):
                response_parameters(request, {'decision': 'accept'}, request_revision(request))
        requests[2]['params']['changes'] = {'/tmp/a.txt': {'diff': '-old\n+new'}}
        self.assertIn('accept', [choice['value'] for choice in normalize_request(requests[2])['choices']])

    def test_official_plan_status_is_normalized_and_missing_timestamp_is_not_activity(self):
        source = state(); source.pop('updatedAt')
        source['turns'][0]['items'][-1]['plan'][0]['status'] = 'inProgress'
        projected = project_state(source, 100)
        self.assertEqual('in_progress', projected['plan'][0]['status'])
        self.assertIsNone(projected['last_activity_at'])

    def test_compaction_discards_images_outputs_and_reasoning(self):
        source=state();source['turns'][0]['items'] += [dict(id='image',type='image',data='data:image/png;base64,'+'x'*100000),dict(type='reasoning',text='internal trace'),dict(type='commandExecution',aggregatedOutput='x'*100000)]
        compact,size=compact_state(source)
        self.assertLess(size,5000)
        self.assertNotIn('internal trace',json.dumps(compact))
        self.assertEqual('Ich prüfe den Zustand.',project_state(compact)['activity']['text'])
        apply_patches(compact, [dict(op='replace', path=['turns', 0, 'items', 3, 'summary', 0], value='discard me')])
        self.assertNotIn('discard me', json.dumps(compact))


class RuntimeScopeTests(unittest.TestCase):
    def test_shared_owner_content_requires_exact_binding_for_each_card(self):
        source = state(); source['requests'] = [user_request()]
        source['turns'][0]['items'].append(dict(type='error', message='Owner error'))
        raw = project_state(source); before = copy.deepcopy(raw)
        related = scope_runtime(raw, {'turn-1'})
        unrelated = scope_runtime(raw, {'another-turn'})
        self.assertEqual('card', related['content_scope']); self.assertTrue(related['active_for_card'])
        self.assertIsNotNone(related['activity']); self.assertTrue(related['plan']); self.assertIsNotNone(related['error'])
        self.assertEqual(1, len(related['requests'])); self.assertEqual([], related['owner_requests'])
        self.assertEqual('owner', unrelated['content_scope']); self.assertFalse(unrelated['active_for_card'])
        for key in ('activity', 'result', 'error'): self.assertIsNone(unrelated[key])
        self.assertEqual([], unrelated['plan']); self.assertIsNone(unrelated['plan_turn_id'])
        self.assertEqual([], unrelated['requests']); self.assertEqual(1, len(unrelated['owner_requests']))
        for key in ('state', 'turn_id', 'turn_status', 'observed_at', 'last_activity_at'):
            self.assertEqual(raw[key], unrelated[key])
        related['requests'][0]['questions'][0]['question'] = 'Local edit'
        self.assertEqual(before, raw)

    def test_previous_turn_fallback_keeps_its_own_provenance_and_cannot_leak(self):
        source = state()
        source['turns'].insert(0, dict(turnId='older-turn', status='completed', items=[dict(type='agentMessage', text='Different task result')]))
        raw = project_state(source)
        self.assertEqual('older-turn', raw['result']['turn_id'])
        current = scope_runtime(raw, {'turn-1'})
        self.assertIsNone(current['result']); self.assertIsNotNone(current['activity']); self.assertTrue(current['active_for_card'])
        previous = scope_runtime(raw, {'older-turn'})
        self.assertEqual('Different task result', previous['result']['text'])
        self.assertIsNone(previous['activity']); self.assertFalse(previous['active_for_card'])

    def test_missing_provenance_never_inherits_current_turn_and_requests_stay_owner_scoped(self):
        raw = project_state(state())
        raw['activity'].pop('turn_id'); raw['plan_turn_id'] = None
        raw['result'] = dict(text='Unattributed result', files=[])
        request = user_request(); request['params'].pop('turnId')
        raw['requests'] = [normalize_request(request)]
        scoped = scope_runtime(raw, {'turn-1', None, ''})
        self.assertEqual('owner', scoped['content_scope']); self.assertIsNone(scoped['activity']); self.assertIsNone(scoped['result'])
        self.assertEqual([], scoped['requests']); self.assertEqual(1, len(scoped['owner_requests']))
        self.assertIsNone(scoped['owner_requests'][0]['turn_id'])
        self.assertEqual(scoped, scope_runtime(scoped, {'turn-1'}))

    def test_final_is_not_also_activity_and_completed_or_stale_turn_is_not_active(self):
        source = state(); source['turns'][0]['items'] = [dict(type='agentMessage', text='Same response'), dict(type='agentMessage', phase='final_answer', text='Same response')]
        raw = project_state(source)
        self.assertIsNone(raw['activity']); self.assertEqual('Same response', raw['result']['text'])
        source['threadRuntimeStatus']['type'] = 'idle'; source['turns'][0]['status'] = 'completed'
        scoped = scope_runtime(project_state(source), {'turn-1'})
        self.assertEqual('card', scoped['content_scope']); self.assertFalse(scoped['active_for_card'])
        raw['stale'] = True
        self.assertFalse(scope_runtime(raw, {'turn-1'})['active_for_card'])

    def test_identical_text_on_different_turns_does_not_erase_bound_current_activity(self):
        source = state(); source['turns'].insert(0, dict(turnId='older-turn', status='completed', items=[dict(type='agentMessage', text='Ich prüfe den Zustand.')]))
        scoped = scope_runtime(project_state(source), {'turn-1'})
        self.assertEqual('Ich prüfe den Zustand.', scoped['activity']['text']); self.assertIsNone(scoped['result'])

    def test_redacted_runtime_does_not_reintroduce_private_request_fields(self):
        scoped = scope_runtime(dict(state='active', stale=False, private_details=True), {'turn-1'})
        self.assertNotIn('requests', scoped); self.assertNotIn('owner_requests', scoped)
        self.assertFalse(scoped['active_for_card']); self.assertEqual('owner', scoped['content_scope'])


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.desktop=Desktop('unused',['owner'])
        self.changed=[]
        self.observer=RuntimeObserver(self.desktop,lambda:self.changed.append(True),autostart=False)
        self.observer.set_cards([dict(id='card',thread_id='owner',visibility='team',owner_state='active')])
        self.observer._streams['owner']=dict(owner='client-owner')
    def tearDown(self):self.observer.close()

    def test_snapshot_and_versioned_patches_publish_changes_not_timestamp_noise(self):
        self.observer._event(event())
        self.assertEqual('active',self.observer.snapshot('owner')['state'])
        self.observer._event(event(revision=2))
        self.assertEqual(1,len(self.changed))
        self.observer._event(event(revision=3,base=2,patches=[dict(op='add',path=['requests',0],value=user_request())]))
        self.assertEqual('waiting_input',self.observer.snapshot('owner')['state'])
        self.observer._event(event(revision=4,base=3,patches=[dict(op='remove',path=['requests',0])]))
        self.assertEqual([],self.observer.snapshot('owner')['requests'])
        self.assertEqual(1,len(self.changed))
        with patch('cuntrol.runtime.time.monotonic', return_value=self.observer._last_notified + 1.01):
            self.observer._flush()
        self.assertEqual(2,len(self.changed))

    def test_token_updates_are_coalesced_but_latest_snapshot_remains_available(self):
        with patch('cuntrol.runtime.time.monotonic', return_value=10):
            self.observer._event(event())
            for revision in range(2, 102):
                self.observer._event(event(revision=revision, base=revision - 1, patches=[dict(op='replace', path=['latestTokenUsageInfo', 'total', 'totalTokens'], value=revision)]))
        self.assertEqual(1, len(self.changed))
        self.assertEqual(101, self.observer.snapshot('owner')['usage']['total']['totalTokens'])
        with patch('cuntrol.runtime.time.monotonic', return_value=11):
            self.observer._flush()
        self.assertEqual(2, len(self.changed))

    def test_foreign_envelopes_are_ignored_and_gap_is_not_applied(self):
        for field,value in [('sourceClientId','other'),('version',10),('method','different')]:
            wrong=event();wrong[field]=value;self.observer._event(wrong)
        wrong=event();wrong['params']['hostId']='remote';self.observer._event(wrong)
        self.assertEqual([],self.changed)
        self.observer._event(event())
        with self.assertRaises(ValueError):self.observer._event(event(revision=3,base=2,patches=[]))
        self.assertEqual(1,self.observer._streams['owner']['revision'])

    def test_disconnect_marks_stale_and_archived_unlisted_owners_are_not_observed(self):
        self.observer._event(event())
        self.observer._event(dict(type='broadcast',method='client-status-changed',params=dict(clientId='client-owner',status='disconnected')))
        self.assertTrue(self.observer.snapshot('owner')['stale'])
        self.assertNotIn('owner',self.observer._streams)
        self.observer.set_cards([dict(thread_id='owner',owner_state='archived'),dict(thread_id='not-allowed')])
        self.assertEqual(set(),self.observer._wanted)

    def test_private_owner_content_is_not_projected_onto_team_card(self):
        cards=[dict(id='private',thread_id='owner',visibility='private'),dict(id='team',thread_id='owner',visibility='team')]
        self.observer.set_cards(cards);self.observer._event(event())
        private,team=self.observer.project(cards)
        self.assertIn('activity',private['codex']);self.assertNotIn('activity',team['codex']);self.assertTrue(team['codex']['private_details'])

    def test_patch_paths_cannot_manufacture_arrays_or_missing_parent_state(self):
        for value in [[dict(op='replace',path=['turns',-1],value={})],[dict(op='add',path=['requests',100],value={})],[dict(op='replace',path=['turnHistory','missing'],value={})]]:
            with self.assertRaises(ValueError):apply_patches(state(),value)


class NativeResponseTests(unittest.TestCase):
    def setUp(self):
        self.desktop=Desktop('unused',['owner']);self.request=user_request()
        self.snapshot=state();self.snapshot['requests']=[self.request]
    def respond(self):return self.desktop.respond('owner','17',{'answers':{'choice':['Blau']}},request_revision(self.request))

    def test_fresh_request_uses_native_method_and_cannot_be_sent_twice(self):
        with patch.object(self.desktop,'connect',return_value=socket.socket()) as connect,patch.object(self.desktop,'discover',return_value=('client','client-owner')),patch.object(self.desktop,'owner_snapshot',return_value=self.snapshot),patch.object(self.desktop,'request',return_value={'resultType':'success','result':{'ok':True}}) as send:
            receipt=self.respond();self.assertIn('thread-follower-submit-user-input',receipt)
            params=send.call_args.args[2]
            self.assertEqual(17,params['requestId']);self.assertEqual('owner',params['conversationId'])
            with self.assertRaises(DeliveryError):self.respond()
            self.assertEqual(1,send.call_count)

    def test_resolved_changed_or_lifecycle_blocked_requests_never_dispatch(self):
        for request in (None,{**self.request,'params':{**self.request['params'],'turnId':'changed'}}):
            snapshot=state();snapshot['requests']=[] if request is None else [request]
            with patch.object(self.desktop,'connect',return_value=socket.socket()),patch.object(self.desktop,'discover',return_value=('client','owner')),patch.object(self.desktop,'owner_snapshot',return_value=snapshot),patch.object(self.desktop,'request') as send:
                with self.assertRaises(DeliveryError) as cm:self.respond()
                self.assertFalse(cm.exception.ambiguous);self.assertFalse(cm.exception.retryable);send.assert_not_called()
        self.desktop.delivery_guard=lambda _:(_ for _ in ()).throw(DeliveryError('Archived'))
        with patch.object(self.desktop,'connect') as connect:
            with self.assertRaises(DeliveryError):self.respond()
            connect.assert_not_called()

    def test_unknown_dispatch_is_never_retried_and_predispatch_transport_is_retryable(self):
        with patch.object(self.desktop,'connect',side_effect=OSError('offline')):
            with self.assertRaises(DeliveryError) as cm:self.respond()
            self.assertTrue(cm.exception.retryable);self.assertFalse(cm.exception.ambiguous)
        with patch.object(self.desktop,'connect',return_value=socket.socket()),patch.object(self.desktop,'discover',return_value=('client','owner')),patch.object(self.desktop,'owner_snapshot',return_value=self.snapshot),patch.object(self.desktop,'request',side_effect=TimeoutError('unknown')) as send:
            with self.assertRaises(DeliveryError) as cm:self.respond()
            self.assertTrue(cm.exception.ambiguous);self.assertFalse(cm.exception.retryable)
            with self.assertRaises(DeliveryError):self.respond()
            self.assertEqual(1,send.call_count)

    def test_foreign_missing_and_malformed_request_targets_never_dispatch(self):
        for params in ({'threadId': 'other'}, {'threadId': 'owner', 'conversationId': 'other'}, {}, None, 'invalid'):
            source = state(); source['requests'] = [{**self.request, 'params': params}]
            with patch.object(self.desktop,'connect',return_value=socket.socket()),patch.object(self.desktop,'discover',return_value=('client','owner')),patch.object(self.desktop,'owner_snapshot',return_value=source),patch.object(self.desktop,'request') as send:
                with self.assertRaises(DeliveryError) as cm:self.respond()
                self.assertFalse(cm.exception.ambiguous);self.assertFalse(cm.exception.retryable);send.assert_not_called()


if __name__=='__main__':unittest.main()
