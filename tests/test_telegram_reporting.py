import json
import time
import unittest
from datetime import datetime, timezone

from cuntrol.telegram_broker import COMPANY, PROJECT, OWNER, EnchantBroker, parse_action
from cuntrol.telegram_reporting import status_report, completion_report
from tests.test_telegram_broker import SaasRuntimeTests, OwnerTransport, ISSUE, database


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def issue(**kw):
    return dict(id=ISSUE, identifier='AUR-300', companyId=COMPANY, projectId=PROJECT,
                assigneeAgentId=OWNER, title='Enchant: Scan reparieren', **kw)


class ReportingTests(unittest.TestCase):
    def test_status_is_scoped_current_metadata_only(self):
        source = OwnerTransport()
        source.issues = {
            'a':issue(status='blocked', description='PRIVATE CUSTOMER NOTES'),
            'b':dict(issue(status='todo'), id='22222222-2222-4222-8222-222222222222',projectId='other'),
            'c':dict(issue(status='done'), id='33333333-3333-4333-8333-333333333333'),
        }
        text = status_report(EnchantBroker(source))
        self.assertIn('1 open tickets', text)
        self.assertIn('AUR-300 · blocked', text)
        self.assertNotIn('PRIVATE',text)
        self.assertEqual({'kind':'status'},parse_action('Welche Enchant-Tickets sind offen?'))
        self.assertIsNone(parse_action('Was blockiert AUR-300 und wer arbeitet daran?'))

    def test_completion_requires_exact_explicit_safe_summary(self):
        source=OwnerTransport(); broker=EnchantBroker(source)
        ticket=issue(status='done',completedAt=iso(time.time()-200))
        good=dict(kind='enchant_task_summary',team_safe=True,issue_id=ISSUE,
                  completed_at=ticket['completedAt'],result='Scan repariert.',
                  verification='Regressionstest bestanden.',remaining='Noch nicht produktiv.')
        def render(value,author=OWNER):
            source.comments=[dict(authorAgentId=author,createdAt='2026',body=json.dumps(value))]
            return completion_report(broker,ticket,time.time())
        self.assertIn('Scan repariert.',render(good))
        for value,who in ((dict(good,completed_at='old'),OWNER),(dict(good,team_safe=False),OWNER),
                           (dict(good,result='password=secret'),OWNER),(good,'outsider')):
            self.assertNotIn('Result:',render(value,who))
        ticket['completedAt']=iso(time.time())
        source.comments=[]
        self.assertIsNone(completion_report(broker,ticket,time.time()))


class ReportingRuntimeTests(SaasRuntimeTests):
    def setup_reporting(self):
        self.saas()
        group=self.store.snapshot()[0]
        self.runtime.subscribe_reports(self.api,group['id'])
        with database(self.runtime) as db:
            db.execute('UPDATE cuntrol_telegram_reports SET started=?,checked=0',(time.time()-400,))
        return group

    def reset_poll(self):
        with database(self.runtime) as db:
            db.execute('UPDATE cuntrol_telegram_reports SET checked=0')

    def test_completion_once_restart_no_old_history_and_no_model(self):
        self.setup_reporting()
        self.transport.issues[ISSUE]=issue(status='done',completedAt=iso(time.time()-1000))
        self.assertFalse(self.runtime.poll_reports(self.api))
        self.transport.issues[ISSUE]['completedAt']=iso(time.time()-200)
        self.reset_poll()
        self.assertTrue(self.runtime.poll_reports(self.api))
        self.runtime.deliver_once(self.api)
        self.assertIn('AUR-300 completed',self.api.sent[-1]['text'])
        self.assertNotIn('reply_parameters',self.api.sent[-1])
        self.reset_poll(); self.runtime.recover()
        self.assertFalse(self.runtime.poll_reports(self.api))
        self.assertEqual(1,len(self.api.sent))
        self.assertEqual([],self.runs)
        # Reopening and finishing is a distinct completion event.
        self.transport.issues[ISSUE]['completedAt']=iso(time.time()-190)
        self.reset_poll()
        self.assertTrue(self.runtime.poll_reports(self.api))

    def test_unknown_send_and_revoked_membership_never_retry(self):
        group=self.setup_reporting()
        self.transport.issues[ISSUE]=issue(status='done',completedAt=iso(time.time()-200))
        self.runtime.poll_reports(self.api)
        with database(self.runtime) as db:
            db.execute("UPDATE cuntrol_telegram_outbox SET state='sending'")
        self.runtime.recover(); self.reset_poll()
        self.assertFalse(self.runtime.poll_reports(self.api))
        self.transport.issues[ISSUE]['completedAt']=iso(time.time()-190)
        self.api.members.remove(200); self.reset_poll()
        self.assertFalse(self.runtime.poll_reports(self.api))
        self.assertEqual([],self.api.sent)

    def test_natural_status_is_delivered_without_owner_or_model_run(self):
        self.saas()
        self.transport.issues[ISSUE]=issue(status='blocked')
        self.runtime.receive(self.api,self.message(text='@cuntrol_bot Welche Tickets sind offen?'))
        self.runtime.worker_once(self.api)
        self.runtime.deliver_once(self.api)
        self.assertIn('AUR-300 · blocked',self.api.sent[-1]['text'])
        self.assertEqual([],self.runs)
        self.assertFalse(any(call[0]=='POST' for call in self.transport.calls))

    def test_no_proactive_without_subscription_or_telegram_duplicate(self):
        self.saas()
        self.transport.issues[ISSUE]=issue(status='done',completedAt=iso(time.time()-200))
        self.assertFalse(self.runtime.poll_reports(self.api))
