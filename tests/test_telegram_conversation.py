import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cuntrol import telegram_conversation as conv
from cuntrol.telegram_broker import EnchantBroker, COMPANY, PROJECT, OWNER
from tests.test_telegram_broker import OwnerTransport, ISSUE, database, SaasRuntimeTests


class ConversationTransport(OwnerTransport):
    def __call__(self, method, path, body=None):
        if method == 'PATCH' and path == '/issues/' + ISSUE:
            self.calls.append((method,path,body))
            self.issues[ISSUE].update(body)
            return self.issues[ISSUE]
        if method == 'POST' and path.endswith('/comments'):
            self.calls.append((method, path, body))
            value = dict(id='comment-' + str(len(self.comments)), authorAgentId=None,
                         createdAt='2026', **body)
            self.comments.append(value)
            if body.get('reopen') and self.issues[ISSUE]['status'] == 'done':
                self.issues[ISSUE]['status'] = 'todo'
            if self.ambiguous:
                raise TimeoutError('comment accepted; result lost')
            return value
        return super().__call__(method, path, body)


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.transport = ConversationTransport()
        self.broker = EnchantBroker(self.transport)
        self.action = dict(kind='conversation', session='tgs-' + 'a'*32, sender=200,
                           message=1, request='Bitte prüfe den API-Fehler.', files=[])
        self.first = 'tg-' + 'a'*32
        self.second = 'tg-' + 'b'*32

    def test_followup_resumes_same_owner_workspace_once(self):
        first = conv.submit(self.broker, self.first, self.action)
        second = conv.submit(self.broker, self.second, {**self.action, 'message':2, 'request':'Und jetzt beheben.'})
        conv.submit(self.broker, self.second, {**self.action, 'message':2, 'request':'Und jetzt beheben.'})
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(2, sum(m == 'POST' for m, *_ in self.transport.calls))
        self.assertEqual(True, self.transport.comments[0]['resume'])
        self.assertEqual(True, self.transport.comments[0]['reopen'])
        self.assertIn('Store', first['description'])
        self.assertEqual(OWNER, first['assigneeAgentId'])

    def test_lost_comment_receipt_is_reconciled_not_reposted(self):
        conv.submit(self.broker, self.first, self.action)
        self.transport.ambiguous = True
        with self.assertRaises(TimeoutError):
            conv.submit(self.broker, self.second, self.action)
        self.assertEqual(ISSUE, conv.find(self.broker, self.second, self.action)['id'])
        self.assertEqual(1, len(self.transport.comments))

    def test_only_exact_owner_safe_reply_is_forwarded(self):
        conv.submit(self.broker, self.first, self.action)
        def receipt(who=OWNER, **overrides):
            return dict(id='1', createdAt='2026', authorAgentId=who, body=json.dumps(dict(
                request_id=self.first,kind='conversation',state='completed',text='Tests passed.',files=[],**overrides)))
        for author in ('outsider', None):
            self.transport.comments = [receipt(author)]
            self.assertEqual([], conv.inspect(self.broker, ISSUE, self.first, self.action)[1])
        self.transport.comments = [receipt()]
        self.assertEqual('verified', conv.inspect(self.broker, ISSUE, self.first, self.action)[0])
        self.transport.comments[0]['body'] = self.transport.comments[0]['body'].replace('Tests passed.', 'password=secret')
        self.assertEqual([], conv.inspect(self.broker, ISSUE, self.first, self.action)[1])

    def test_reply_with_raw_line_breaks_in_text_is_forwarded(self):
        conv.submit(self.broker, self.first, self.action)
        body = ('{"request_id": "' + self.first + '", "kind": "conversation", "state": "completed", '
                '"text": "Ursache gefunden.\n\nBitte noch einmal testen.", "files": []}')
        self.assertIn('\n', body)  # a real newline inside the JSON string
        self.transport.comments = [dict(id='1', createdAt='2026', authorAgentId=OWNER, body=body)]
        state, replies = conv.inspect(self.broker, ISSUE, self.first, self.action)
        self.assertEqual('verified', state)
        self.assertEqual('Ursache gefunden.\n\nBitte noch einmal testen.', replies[0]['text'])
        self.transport.comments[0]['body'] = body.replace('Bitte', 'password=secret')
        self.assertEqual([], conv.inspect(self.broker, ISSUE, self.first, self.action)[1])

    def test_media_limits_content_signature_and_output_confinement(self):
        with self.assertRaises(ValueError):
            conv.media_descriptor({'document': {'file_id':'a','file_size':1,'mime_type':'application/x-executable'}})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            api = type('API', (), {'download_file': lambda *_: b'\xff\xd8\xfftest'})()
            descriptor = {'file_id':'a','size':7,'mime':'image/jpeg'}
            file = Path(conv.save_media(api, descriptor, root, self.first))
            self.assertEqual(0o600, file.stat().st_mode & 0o777)
            with patch.object(conv,'MEDIA_ROOT',root):
                with self.assertRaises(ValueError): conv.output_file(str(file), self.first)
                out = root/self.first/'out'; out.mkdir()
                (out/'a.jpg').symlink_to(file)
                with self.assertRaises(ValueError): conv.output_file(str(out/'a.jpg'), self.first)
                (out/'b.jpg').write_bytes(b'jpeg')
                self.assertEqual(out/'b.jpg', conv.output_file(str(out/'b.jpg'), self.first))


class ConversationRuntimeTests(SaasRuntimeTests):
    def setUp(self):
        super().setUp()
        self.transport = ConversationTransport()
        self.runtime.broker = EnchantBroker(self.transport)

    def test_owner_reply_reaches_original_message_exactly_once(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot prüfe den Fehler'))
        self.runtime.worker_once(self.api)
        with database(self.runtime) as db:
            row = dict(db.execute('SELECT * FROM cuntrol_telegram_actions').fetchone())
            db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
        self.transport.comments = [dict(id='reply1', authorAgentId=OWNER, createdAt='2026', body=json.dumps({
            'request_id':row['id'],'kind':'conversation','state':'running','text':'Prüfung läuft.','files':[]}))]
        self.runtime.poll_actions(self.api)
        with database(self.runtime) as db: db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
        self.runtime.poll_actions(self.api)
        while self.runtime.deliver_once(self.api): pass
        self.assertEqual(1, sum(x['text']=='Prüfung läuft.' for x in self.api.sent))
        self.assertEqual(row['message_id'], self.api.sent[-1]['reply_parameters']['message_id'])
        self.assertEqual([], self.runs)

    def test_same_text_in_new_turn_is_a_followup_not_a_lost_message(self):
        self.saas()
        for update in (2,3):
            self.runtime.receive(self.api,self.message(update=update,text='@cuntrol_bot weiter'))
            self.runtime.worker_once(self.api)
        self.assertEqual(1,len(self.transport.issues))
        self.assertEqual(1,len(self.transport.comments))

    def test_conversation_burst_is_queued_and_abuse_limit_is_visible(self):
        self.saas()
        for update in range(2,63):
            self.runtime.receive(self.api,self.message(update=update,text='@cuntrol_bot weitere Information'))
        with database(self.runtime) as db:
            self.assertEqual(60,db.execute('SELECT count(*) FROM cuntrol_telegram_jobs').fetchone()[0])
            self.assertEqual(1,db.execute("SELECT count(*) FROM cuntrol_telegram_outbox WHERE id LIKE 'rate:%'").fetchone()[0])
        self.assertTrue(self.runtime.deliver_once(self.api))
        notice = self.api.sent[-1]['text']
        self.assertIn('This message was not submitted.', notice)
        self.assertIn('active tasks are unaffected', notice)

    def test_photo_caption_is_queued_and_bare_reply_photo_has_context(self):
        self.saas()
        for update in (2,3):
            message = self.message(update=update)['message']
            message.pop('text')
            message['photo'] = [{'file_id':'photo','file_size':7,'width':1,'height':1}]
            if update == 2: message['caption'] = '@cuntrol_bot Was siehst du?'
            else: message['reply_to_message'] = {'from':{'id':300,'is_bot':True}}
            self.assertTrue(self.runtime.receive(self.api, {'update_id':update,'message':message}))
        with database(self.runtime) as db:
            self.assertEqual(2,db.execute('SELECT count(*) FROM cuntrol_telegram_jobs WHERE media IS NOT NULL').fetchone()[0])

    def test_real_media_path_handoff_and_return_delivery(self):
        self.saas()
        media_root = self.state / 'telegram-media'
        self.api.download_file = lambda *_: b'\xff\xd8\xfftest'
        message = self.message()['message']
        message.pop('text')
        message.update(caption='@cuntrol_bot Prüfe das Bild.',
                       photo=[{'file_id':'photo','file_size':7}])
        with patch.object(conv,'MEDIA_ROOT',media_root):
            self.runtime.receive(self.api, {'update_id':2,'message':message})
            self.runtime.worker_once(self.api)
            with database(self.runtime) as db:
                row = dict(db.execute('SELECT * FROM cuntrol_telegram_actions').fetchone())
                db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
            self.assertIn(str(media_root),self.transport.issues[ISSUE]['description'])
            self.assertNotIn('files',json.loads(row['action']))
            out = media_root / row['id'] / 'out';out.mkdir()
            file = out / 'screenshot.png';file.write_bytes(b'png-test')
            self.transport.comments = [dict(id='file-reply',authorAgentId=OWNER,createdAt='2026',body=json.dumps({
                'request_id':row['id'],'kind':'conversation','state':'completed','text':'Bild geprüft.',
                'files':[str(file)]}))]
            self.runtime.poll_actions(self.api)
            uploads=[]
            def send(params,path):
                uploads.append((params,path.read_bytes()))
                return {'message_id':78,'chat':{'id':params['chat_id']},'from':{'id':300},
                        'document':{'file_size':len(path.read_bytes())}}
            self.api.send_file=send
            while self.runtime.deliver_once(self.api): pass
            self.assertEqual(1,len(uploads))
            self.assertEqual((-100,b'png-test'),(uploads[0][0]['chat_id'],uploads[0][1]))
            with database(self.runtime) as db:
                self.assertEqual('sent',db.execute("SELECT state FROM cuntrol_telegram_outbox WHERE id LIKE 'file:%'").fetchone()[0])
            self.assertTrue(self.runtime.settle_conversations())
            self.assertEqual('done',self.transport.issues[ISSUE]['status'])
            self.assertFalse(self.runtime.settle_conversations())
            self.runtime.receive(self.api,self.message(update=3,text='@cuntrol_bot Und jetzt?'))
            self.runtime.worker_once(self.api)
            self.assertEqual('todo',self.transport.issues[ISSUE]['status'])
            self.assertEqual(1,len(self.transport.issues))


from cuntrol.telegram_broker import FanClaveBroker, FANCLAVE_PROJECT, FANCLAVE_OWNER
from cuntrol.telegram_groups import FANCLAVE_OWNER_CAPABILITIES, ENCHANT_SAAS_CAPABILITIES, runtime_profile


class FanClaveTransport(ConversationTransport):
    def __call__(self, method, path, body=None):
        if path == '/agents/' + FANCLAVE_OWNER:
            self.calls.append((method, path, body))
            return dict(id=FANCLAVE_OWNER, companyId=COMPANY, name='FanClave_Owner', status='idle')
        if path == '/projects/' + FANCLAVE_PROJECT:
            self.calls.append((method, path, body))
            return dict(id=FANCLAVE_PROJECT, companyId=COMPANY, name='FanClave')
        return super().__call__(method, path, body)


class FanClaveConversationTests(unittest.TestCase):
    def setUp(self):
        self.transport = FanClaveTransport()
        self.broker = FanClaveBroker(self.transport)
        self.action = dict(kind='conversation', session='tgs-' + 'c'*32, sender=200,
                           message=1, request='Wie weit ist das Proof-Gate?', files=[])
        self.first = 'tg-' + 'c'*32

    def test_conversation_goes_to_fanclave_owner_not_enchant(self):
        issue = conv.submit(self.broker, self.first, self.action)
        self.assertEqual(FANCLAVE_PROJECT, issue['projectId'])
        self.assertEqual(FANCLAVE_OWNER, issue['assigneeAgentId'])
        self.assertTrue(issue['title'].startswith('FanClave: Telegram-Projektgespräch [tgs-'))
        self.assertIn('autonomy levels', issue['description'])
        self.assertNotIn('release routes', issue['description'])
        self.assertNotIn('Enchant', issue['description'])
        self.assertNotIn('/projects/' + PROJECT, [p for _, p, _ in self.transport.calls])

    def test_only_fanclave_owner_multiline_reply_is_forwarded(self):
        conv.submit(self.broker, self.first, self.action)
        text = 'Stand:\n\n1. Agenturen laufen.\n2. Creator gedrosselt.'
        body = json.dumps(dict(request_id=self.first, kind='conversation', state='completed', text='X', files=[]))
        body = body.replace('"X"', '"' + text + '"')  # real line breaks inside the JSON string
        self.transport.comments = [dict(id='1', createdAt='2026', authorAgentId=OWNER, body=body)]
        self.assertEqual([], conv.inspect(self.broker, ISSUE, self.first, self.action)[1])
        self.transport.comments[0]['authorAgentId'] = FANCLAVE_OWNER
        state, replies = conv.inspect(self.broker, ISSUE, self.first, self.action)
        self.assertEqual('verified', state)
        self.assertEqual(text, replies[0]['text'])

    def test_no_release_commands_and_names_checked(self):
        with self.assertRaises(ValueError):
            self.broker.submit(self.first, {'kind': 'deploy', 'component': 'web', 'sha': 'a'*40})
        with self.assertRaises(ValueError):
            self.broker.health()
        self.assertTrue(self.broker.ready())
        enchant_issue = dict(id=ISSUE, companyId=COMPANY, projectId=PROJECT, assigneeAgentId=OWNER)
        self.assertFalse(self.broker._scope(enchant_issue))
        self.assertTrue(EnchantBroker(self.transport)._scope(enchant_issue))

    def test_profile_needs_the_exact_set_and_fanclave_project(self):
        caps = lambda keys: {key: key in keys for key in ('read_messages', 'reply_in_group', 'external_writes',
                                                          'shell_commands', 'filesystem_read')}
        group = lambda keys, project: dict(capabilities=caps(keys), project_allowlist=[project],
            trigger={'mode': 'mention_only', 'respond_to_bots': False}, retention={'mode': 'none', 'hours': 0},
            members=[{'name': 'Veit', 'role': 'owner'}])
        self.assertEqual('fanclave_owner_brokered', runtime_profile(group(FANCLAVE_OWNER_CAPABILITIES, 'FanClave')))
        self.assertIsNone(runtime_profile(group(FANCLAVE_OWNER_CAPABILITIES, 'enchant.art')))
        self.assertIsNone(runtime_profile(group(FANCLAVE_OWNER_CAPABILITIES, 'Other')))


class FanClaveRuntimeTests(SaasRuntimeTests):
    def setUp(self):
        super().setUp()
        self.transport = FanClaveTransport()
        self.runtime.broker = EnchantBroker(self.transport)

    def fanclave(self):
        from tests.test_telegram_runtime import policy
        saved = self.store.save(policy(name='FanClave', project_allowlist=['FanClave'],
                                       capabilities={key: True for key in FANCLAVE_OWNER_CAPABILITIES}))
        self.activate(saved)
        self.assertEqual('fanclave_owner_brokered', self.store.get(saved['id'])['active_profile'])
        return saved

    def test_group_message_reaches_fanclave_owner_and_reply_returns_once(self):
        self.fanclave()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot wie ist der Stand?'))
        self.runtime.worker_once(self.api)
        issue = self.transport.issues[ISSUE]
        self.assertEqual((FANCLAVE_PROJECT, FANCLAVE_OWNER), (issue['projectId'], issue['assigneeAgentId']))
        self.assertEqual([], self.runs)  # no local model run
        with database(self.runtime) as db:
            row = dict(db.execute('SELECT * FROM cuntrol_telegram_actions').fetchone())
            db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
        self.transport.comments = [dict(id='r1', authorAgentId=FANCLAVE_OWNER, createdAt='2026',
            body='{"request_id": "' + row['id'] + '", "kind": "conversation", "state": "completed", '
                 '"text": "Stand:\nAgenturen laufen.", "files": []}')]
        self.runtime.poll_actions(self.api)
        while self.runtime.deliver_once(self.api): pass
        self.assertEqual(1, sum(x['text'] == 'Stand:\nAgenturen laufen.' for x in self.api.sent))
        self.assertTrue(any('FanClave project owner' in x['text'] for x in self.api.sent))
        self.assertFalse(any('Enchant' in x['text'] for x in self.api.sent))

    def test_slash_commands_stay_conversations_not_enchant_releases(self):
        self.fanclave()
        self.runtime.receive(self.api, self.message(text='/deploy@cuntrol_bot web ' + 'a'*40))
        self.runtime.worker_once(self.api)
        with database(self.runtime) as db:
            action = json.loads(db.execute('SELECT action FROM cuntrol_telegram_actions').fetchone()[0])
        self.assertEqual('conversation', action['kind'])
        self.assertEqual(FANCLAVE_PROJECT, self.transport.issues[ISSUE]['projectId'])
