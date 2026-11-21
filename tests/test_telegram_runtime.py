import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cuntrol.telegram_groups import TelegramGroupStore, runtime_issues
from cuntrol.telegram_runtime import GroupRuntime, addressed_request, public_status


def policy(**changes):
    value = dict(name='Enchant', members=[
        dict(name='Veit', role='Owner', telegram_username='veitos', telegram_user_id='100'),
        dict(name='Naima', role='Member', telegram_username='N_a195', telegram_user_id='200')],
        bot=dict(name='Cuntrol', username='cuntrol_bot'),
        project_allowlist=['enchant.art'],
        trigger=dict(mode='mention_only', respond_to_bots=False),
        retention=dict(mode='none', hours=0),
        capabilities=dict(read_messages=True, reply_in_group=True),
        notes='')
    value.update(changes)
    return value


class FakeAPI:
    def __init__(self):
        self.members={100,200}
        self.sent=[]

    def call(self, method, params=None, **_):
        params=params or {}
        if method=='getMe':return dict(id=300,username='cuntrol_bot',is_bot=True)
        if method=='getChat':return dict(id=-100,title='Enchant',type='supergroup')
        if method=='getChatMemberCount':return len(self.members)+1
        if method=='getChatMember':
            uid=params['user_id']
            if uid==300:return dict(status='member',user=dict(id=300,is_bot=True))
            return dict(status='member' if uid in self.members else 'left',
                        user=dict(id=uid,is_bot=False,username='veitos' if uid==100 else 'N_a195'))
        if method=='sendMessage':
            self.sent.append(params)
            return dict(message_id=77,chat=dict(id=params['chat_id'],type='supergroup'),
                        **{'from':dict(id=300,is_bot=True)},text=params['text'])
        raise AssertionError(method)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.state=Path(self.temp.name)
        self.store=TelegramGroupStore(self.state/'telegram-groups.sqlite3')
        self.api=FakeAPI()
        self.runs=[]
        self.runtime=GroupRuntime(self.store,self.state,'cuntrol_bot',300,100,
                                  runner=lambda prompt,_: (self.runs.append(prompt) or
                                                            ('completed','Antwort','completed')))

    def tearDown(self):
        self.temp.cleanup()

    def activate(self, saved):
        return self.runtime.receive(self.api,dict(update_id=1,message=dict(
            message_id=10,text='/start@cuntrol_bot c_'+saved['id'].replace('-',''),
            **{'from':dict(id=100,is_bot=False)},chat=dict(id=-100,type='supergroup'))))

    def message(self, sender=200, update=2, text='@cuntrol_bot Bitte Status'):
        return dict(update_id=update,message=dict(message_id=update+10,text=text,
            **{'from':dict(id=sender,is_bot=False)},chat=dict(id=-100,type='supergroup')))

    def test_case_and_username_normalization_roundtrip(self):
        saved=self.store.save(policy())
        self.assertEqual(['owner','member'],[m['role'] for m in saved['members']])
        self.assertEqual(['@veitos','@N_a195'],[m['telegram_username'] for m in saved['members']])
        self.assertEqual('@cuntrol_bot',saved['bot']['username'])
        self.assertEqual(saved['members'],self.store.snapshot()[0]['members'])

    def test_discovery_removes_old_group_after_supergroup_migration(self):
        class MigratedAPI:
            def __init__(self): self.old_bot_present=True
            def call(self, method, params):
                chat_id=params['chat_id']
                if method=='getChat':
                    return dict(id=chat_id,title='Enchant.art',type='group' if chat_id==-101 else 'supergroup')
                if method=='getChatMember':
                    uid=params['user_id']
                    if uid==300:
                        return dict(status='member' if chat_id!=-101 or self.old_bot_present else 'left',
                                    user=dict(id=300,is_bot=True))
                    if chat_id==-101 and not self.old_bot_present:
                        raise AssertionError('Removed bot must not query the old owner membership')
                    return dict(status='creator',user=dict(id=100,is_bot=False))
                raise AssertionError(method)
        api=MigratedAPI()
        self.assertTrue(self.runtime.observe_candidate(api,dict(id=-101,type='group')))
        self.assertTrue(self.runtime.observe_candidate(api,dict(id=-100,type='supergroup')))
        api.old_bot_present=False
        self.runtime.revalidate_candidates(api)
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual([(-100,'Enchant.art')],db.execute(
                'SELECT chat_id,title FROM cuntrol_telegram_candidates').fetchall())

    def test_telegram_addressed_commands_and_legacy_mentions(self):
        cases = {
            '/ask@cuntrol_bot hi! what can you do?': 'hi! what can you do?',
            '/ASK@CUNTROL_BOT first\nsecond': 'first\nsecond',
            '/frage@cuntrol_bot': '/hilfe',
            '/start@cuntrol_bot': '/hilfe',
            '/hilfe@cuntrol_bot': '/hilfe',
            '/dm_status@cuntrol_bot': '/dm-status',
            '/projekt_pr@cuntrol_bot ' + 'a'*40: '/projekt-pr ' + 'a'*40,
            '/app_kandidat@cuntrol_bot ' + 'b'*40: '/app-kandidat ' + 'b'*40,
            '/deploy@cuntrol_bot api ' + 'c'*40: '/deploy api ' + 'c'*40,
            '@cuntrol_bot Bitte Status': 'Bitte Status',
            '/ask@other_bot tell @cuntrol_bot something': None,
            'Bitte Status': None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(expected, addressed_request(text, 'cuntrol_bot'))

    def test_addressed_question_queues_only_the_user_request(self):
        self.activate(self.store.save(policy()))
        self.assertTrue(self.runtime.receive(self.api, self.message(text='/ask@cuntrol_bot hi! what can you do?')))
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual(('hi! what can you do?', 'queued'), db.execute(
                'SELECT request,state FROM cuntrol_telegram_jobs').fetchone())

    def test_direct_reply_only_accepts_configured_bot_in_bound_group(self):
        self.activate(self.store.save(policy()))
        update = self.message(text='Can you explain that?')
        update['message']['reply_to_message'] = {'from': {'id': 999, 'is_bot': True}}
        self.assertFalse(self.runtime.receive(self.api, update))
        update['message']['reply_to_message']['from']['id'] = 300
        self.assertTrue(self.runtime.receive(self.api, update))
        update['update_id'] += 1
        update['message']['text'] = '/ask@other_bot hello'
        self.assertFalse(self.runtime.receive(self.api, update))
        update['message']['text'] = 'Follow-up'
        update['message']['from']['id'] = 999
        self.assertFalse(self.runtime.receive(self.api, update))

    def test_verified_readonly_group_receives_runs_and_sends_once_without_retaining_text(self):
        saved=self.store.save(policy())
        self.assertTrue(self.activate(saved))
        live=self.store.get(saved['id'])
        self.assertEqual('active',live['active_state'])
        self.assertEqual([100,200],live['provider_verification']['bound_member_ids'])
        self.assertFalse(self.runtime.receive(self.api,self.message(text='Bitte Status')))
        self.assertFalse(self.runtime.receive(self.api,self.message(sender=999)))
        self.assertTrue(self.runtime.receive(self.api,self.message()))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual(1,len(self.runs))
        self.assertTrue(self.runtime.deliver_once(self.api))
        self.assertFalse(self.runtime.deliver_once(self.api))
        self.assertEqual(1,len(self.api.sent))
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual(('', ''),db.execute('SELECT request,reply FROM cuntrol_telegram_jobs').fetchone())
            self.assertEqual(('', 'sent'),db.execute('SELECT text,state FROM cuntrol_telegram_outbox').fetchone())

    def test_extra_member_holds_group_before_worker_and_clears_request(self):
        saved=self.store.save(policy());self.activate(saved)
        self.assertTrue(self.runtime.receive(self.api,self.message()))
        self.api.members.add(999)
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual([],self.runs)
        self.assertEqual('held',self.store.get(saved['id'])['active_state'])
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertEqual(('', 'held'),db.execute('SELECT request,state FROM cuntrol_telegram_jobs').fetchone())

    def test_start_with_unverified_member_records_group_specific_refusal(self):
        saved=self.store.save(policy())
        self.api.members={100,999}
        self.assertFalse(self.activate(saved))
        self.assertEqual('unbound',self.store.get(saved['id'])['active_state'])
        with sqlite3.connect(self.runtime.db_path) as db:
            row=db.execute('SELECT reason,group_id FROM cuntrol_telegram_rejections').fetchone()
        self.assertIn('Mitglied Naima ist nicht numerisch verifiziert',row[0])
        self.assertEqual(saved['id'],row[1])
        status=public_status(self.state,dict(enabled=True,bot_id=300,owner_id=100))
        self.assertEqual(saved['id'],status['last_rejection']['group_id'])

    def test_enchant_requested_rights_require_loaded_broker_without_downgrade(self):
        caps={name:True for name in ('read_messages','reply_in_group','proactive_messages',
              'direct_messages','shell_commands','network_access','filesystem_read',
              'filesystem_write','external_writes','deployments')}
        saved=self.store.save(policy(capabilities=caps))
        self.assertEqual(10,sum(saved['capabilities'].values()))
        self.assertFalse(runtime_issues(saved))
        self.assertFalse(self.activate(saved))
        with sqlite3.connect(self.runtime.db_path) as db:
            self.assertIn('Broker',db.execute('SELECT reason FROM cuntrol_telegram_rejections').fetchone()[0])
        current=self.store.get(saved['id'])
        self.assertEqual('unbound',current['binding_state'])
        self.assertEqual('unbound',current['active_state'])
        self.assertEqual([],current['active_capabilities'])
        self.assertFalse(self.runtime.receive(self.api,self.message()))

    def test_exact_enchant_local_code_profile_runs_without_expanding_rights(self):
        saved=self.store.save(policy(capabilities={name:True for name in
            ('read_messages','reply_in_group','shell_commands','filesystem_read','filesystem_write')}))
        self.assertTrue(self.activate(saved))
        current=self.store.get(saved['id'])
        self.assertEqual('enchant_local_code',current['active_profile'])
        self.assertEqual(5,len(current['active_capabilities']))
        self.assertNotIn('network_access',current['active_capabilities'])
        self.assertTrue(self.runtime.receive(self.api,self.message()))
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertIn('isolated checkout',self.runs[0])


if __name__=='__main__':
    unittest.main()
