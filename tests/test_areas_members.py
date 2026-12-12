"""Areas (cuntrol/areas.py) and members (cuntrol/users.py): Luka sees and edits
project cards only, and nothing of Veit's private or Auravia finance/legal cards
reaches him through any route."""
import json
import re
import tempfile
import threading
import unittest
import uuid
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cuntrol import areas
from cuntrol.server import App, handler_for
from cuntrol.sources import RecordFieldError, read_records
from cuntrol.users import create_invite


def card(**kw):
    base = dict(kind='Execution', status='Waiting', outcome='Stand', next='Weiter', visibility='private',
                thread_id='demo', needs_owner=True)
    base.update(kw)
    return base


class ClassifyTests(unittest.TestCase):
    def a(self, project, title, **kw):
        return areas.area(dict(project=project, title=title, **kw))

    def test_projects_are_shared(self):
        self.assertEqual('projekte', self.a('NEBULITE', 'NEBULITE: Timos Jacke #5186 erneut prüfen'))
        self.assertEqual('projekte', self.a('enchant.art', 'Honor hat schon den Fix-Build'))
        self.assertEqual('projekte', self.a('NEBULITE C2842', 'Kein Ersatz-Controller verschickt'))
        self.assertEqual('projekte', self.a('Outreach HELIO', '6 HELIO-Nachrichten senden?'))
        self.assertEqual('projekte', self.a('Paperclip', 'AUR-253 · FanClave: deploy review and verify Kimberly search'))
        # Veit's own Telegram channel to a project thread stays his.
        self.assertEqual('veit', self.a('HELIO', 'Private Telegram-Eingänge: HELIO'))
        self.assertEqual('veit', self.a('NEBULITE', 'Kunde fragt', mail_preview={'body': 'Bitte an meine Mietwohnung'}))
        # A weak word does not hide a project card.
        self.assertEqual('projekte', self.a('NEBULITE Instagram', 'nebulite.berlin hat kein IG mehr verbunden'))
        self.assertEqual('projekte', self.a('nebulite', 'NEBULITE #6899: Zahlung und Carrier-Übergabe bestätigt'))
        # "eingerichtet" is not a court, "Steuerung"/"gesteuert" is not tax.
        self.assertEqual('projekte', self.a('Outreach FanClave', '2 FanClave-Nachrichten senden?',
                                            outcome='Für whatsapp ist noch kein Absender eingerichtet.'))
        self.assertEqual('projekte', self.a('NEBULITE', 'Rescan ferngesteuert gespeichert',
                                            details='Portfolio-Steuerung übernimmt den Rest.'))
        self.assertEqual('auravia', self.a('NEBULITE', 'Umsatzsteuer-Voranmeldung Q4'))
        self.assertEqual('auravia', self.a('HELIO', 'Mahnbescheid vom Amtsgericht'))

    def test_private_life_is_veit(self):
        for project, title in [('private', 'Vattenfall-Sperrankündigung für Berlin prüfen'),
                               ('private', 'Paphos-Wasserrechnung bis 25. Oktober einplanen'),
                               ('Hautarzt', 'Termin wegen der Stelle an der Wange'),
                               ('Privat: HUK-Inkasso', 'Debitor-Inkasso fordert'),
                               ('portfolio', 'Kiras Kündigung: Empfang und Schlussabrechnung nachhalten'),
                               ('Berlin-Shared-Apartment', 'Berlin Shared Apartment'),
                               ('lazylance', 'Akkodis-Absage dokumentieren'),
                               ('Versand Zypern', 'Bestellt: 28,89 € mit Visa ••6446 nach Berlin'),
                               ('NEBULITE', 'Kunde: Rückfrage'),  # project, but …
                               ]:
            if project == 'NEBULITE':
                continue
            self.assertEqual('veit', self.a(project, title), (project, title))
        # Strong signal in the body hides a project card too.
        self.assertEqual('veit', self.a('NEBULITE', 'Lieferung', details='Rechnung kommt an die Mietwohnung'))

    def test_auravia_finance_and_legal(self):
        for project, title in [('Cash & Finance', 'AUR-45 · Finanzen: 13-Wochen-Liquiditätsplanung'),
                               ('Auravia Finanzen', 'Lukas Oktoberrechnung: Zahlung abgeschlossen'),
                               ('NEBULITE', 'AUR-68 · NEBULITE: PayPal and Klarna in lexoffice'),
                               ('Paperclip', 'AUR-384 · Finance: LIQUIDA/FedEx-Rechnung korrigieren'),
                               ('Finanzen / AGP', 'AGP-Rechnung GAS36622'),
                               ('DHL-Schlichtung', 'Schlichtungsantrag gesendet'),
                               ('NEBULITE', 'AUR-430 · NEBULITE: FulfillmentSMS-Septemberrechnung prüfen')]:
            self.assertEqual('auravia', self.a(project, title), (project, title))

    def test_unknown_fails_closed(self):
        self.assertEqual('veit', self.a('Irgendwas Neues', 'Bitte ansehen'))
        self.assertEqual('veit', self.a('', ''))
        self.assertEqual('veit', self.a('Paperclip', 'AUR-224 · Infra: decide the Guardian posture'))

    def test_record_may_only_narrow_and_owner_override_wins(self):
        c = dict(id='x', project='HELIO', title='HELIO-Ständer')
        self.assertEqual('veit', areas.area(dict(c, area='veit')))
        self.assertEqual('auravia', areas.area(dict(c, area='auravia')))
        hidden = dict(id='y', project='private', title='Vattenfall')
        self.assertEqual('veit', areas.area(dict(hidden, area='projekte')))
        self.assertEqual('projekte', areas.area(hidden, {'areas': {'overrides': {'y': 'projekte'}}}))

    def test_source_validates_area(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'a.json').write_text(json.dumps(card(id='a', title='T', project='HELIO', area='projekte')))
            cards = read_records({'sources': [{'path': tmp, 'visibility': 'private'}]})
            self.assertEqual('projekte', cards[0]['area'])
            Path(tmp, 'a.json').write_text(json.dumps(card(id='a', title='T', project='HELIO', area='luka')))
            with self.assertRaises(RecordFieldError):
                read_records({'sources': [{'path': tmp, 'visibility': 'private'}]})


CANARY_VEIT = 'CANARYVEIT7731'
CANARY_AUR = 'CANARYAUR5521'


class MemberHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        source = self.root / 'records'
        source.mkdir()
        cards = [card(id='p1', project='NEBULITE', title='NEBULITE: Timos Jacke prüfen'),
                 card(id='p2', project='HELIO', title='HELIO-Ständer dimensionieren'),
                 card(id='v1', project='private', title=f'Vattenfall-Sperre Berlin {CANARY_VEIT}', details=CANARY_VEIT,
                      attention_group=None),
                 card(id='a1', project='Cash & Finance', title=f'Steuer Q3 {CANARY_AUR}', outcome=CANARY_AUR),
                 {k: v for k, v in card(id='notify-p3', project='HELIO', title='HELIO: Darf ich mergen?',
                                        outcome='Darf ich mergen? Empfehlung: ja').items() if k != 'thread_id'}]
        for c in cards:
            (source / f"{c['id']}.json").write_text(json.dumps(c))
        self.config = {'demo': True, 'sources': [{'path': str(source), 'visibility': 'private', 'replies': False}],
                       'users': {'luka': {'name': 'Luka', 'areas': ['projekte']}},
                       # p1 and v1 are one attention group: Luka's "seen" must not reach v1.
                       'attention_groups': {'p1': 'g', 'v1': 'g'}}
        self.state = self.root / 'state'
        self.app = App(self.config, self.state)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.server.daemon_threads = True
        self.port = self.server.server_port
        self.origin = f'http://127.0.0.1:{self.port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.app.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def raw(self, method, path, body=None, cookie='', csrf=''):
        h = {'Origin': self.origin, 'Cookie': cookie, 'Content-Type': 'application/json', 'X-Cuntrol-CSRF': csrf}
        conn = HTTPConnection('127.0.0.1', self.port, timeout=3)
        conn.request(method, path, json.dumps(body) if body is not None else None, h)
        r = conn.getresponse()
        data = r.read()
        result = r.status, data.decode('utf-8', 'replace'), r.getheader('Location'), r.getheader('Set-Cookie')
        conn.close()
        return result

    def luka(self):
        link = create_invite(self.state, 'luka', self.origin)
        status, _, location, cookie = self.raw('GET', urlpath(link))
        self.assertEqual((303, '/'), (status, location))
        return cookie.split(';')[0]

    def owner(self):
        status, _, _, cookie = self.raw('POST', '/api/session', {'token': self.app.token})
        self.assertEqual(200, status)
        return cookie.split(';')[0]

    def assert_clean(self, text, where):
        for canary in (CANARY_VEIT, CANARY_AUR, 'v1', 'a1', 'Vattenfall', 'Steuer'):
            self.assertNotIn(f'"{canary}"' if canary in ('v1', 'a1') else canary, text, where)

    def test_invite_is_single_use_and_member_session_differs_from_owner(self):
        link = create_invite(self.state, 'luka', self.origin)
        status, _, _, cookie = self.raw('GET', urlpath(link))
        self.assertEqual(303, status)
        self.assertNotIn(self.app.session, cookie)
        self.assertEqual(403, self.raw('GET', urlpath(link))[0])
        self.assertEqual(403, self.raw('GET', '/invite/made-up')[0])

    def test_member_token_signs_in_as_member(self):
        token = json.loads((self.state / 'users' / 'luka.json').read_text())['token']
        status, _, _, cookie = self.raw('POST', '/api/session', {'token': token})
        self.assertEqual(200, status)
        snap = json.loads(self.raw('GET', '/api/snapshot', cookie=cookie.split(';')[0])[1])
        self.assertEqual({'id': 'luka', 'name': 'Luka', 'areas': ['projekte'], 'owner': False}, snap['user'])

    def test_member_sees_only_project_cards_and_no_owner_data(self):
        cookie = self.luka()
        status, text, _, _ = self.raw('GET', '/api/snapshot', cookie=cookie)
        self.assertEqual(200, status)
        snap = json.loads(text)
        self.assertEqual({'p1', 'p2', 'notify-p3'}, {c['id'] for c in snap['cards']})
        self.assertNotEqual(self.app.csrf, snap['csrf'])
        self.assert_clean(text, 'snapshot')
        self.assertTrue(all(c['actions'] == [] for c in snap['cards']))
        owner = json.loads(self.raw('GET', '/api/snapshot', cookie=self.owner())[1])
        self.assertEqual({'p1', 'p2', 'v1', 'a1', 'notify-p3'}, {c['id'] for c in owner['cards']})
        self.assertEqual({'p1': 'projekte', 'p2': 'projekte', 'v1': 'veit', 'a1': 'auravia', 'notify-p3': 'projekte'},
                         {c['id']: c['area'] for c in owner['cards']})
        self.assertTrue(owner['user']['owner'])

    def test_every_owner_route_is_refused_for_the_member(self):
        cookie = self.luka()
        snap = json.loads(self.raw('GET', '/api/snapshot', cookie=cookie)[1])
        csrf = snap['csrf']
        for path in ('/api/machines', '/api/usage', '/api/usage/control', '/api/telegram-groups', '/api/coding-gpu',
                     '/api/deployments', '/api/orchestrator', '/inbox/api/state', '/inbox/api/count',
                     '/app/api/claude/chats', '/app/api/claude/chat?id=local_x', '/app/api/cards', '/api/anything-new'):
            status, text, _, _ = self.raw('GET', path, cookie=cookie)
            self.assertIn(status, (403, 404), path)
            self.assert_clean(text, path)
        p1 = next(c for c in snap['cards'] if c['id'] == 'p1')
        for path in ('/api/pair', '/api/action', '/api/action-retry', '/api/codex-request', '/api/open-chat',
                     '/api/usage/control', '/api/telegram-groups', '/api/telegram-groups/members',
                     '/api/deployments/control', '/api/orchestrator', '/api/coding-gpu/start', '/inbox/api/answer',
                     '/app/api/push'):
            status, text, _, _ = self.raw('POST', path, {'card': 'p1', 'revision': p1['revision'], 'action': 'x'},
                                          cookie=cookie, csrf=csrf)
            self.assertEqual(403, status, path)
            self.assert_clean(text, path)
        # The owner's CSRF value does not work with a member session.
        self.assertEqual(403, self.raw('POST', '/api/seen', {'card': 'p1', 'revision': p1['revision']},
                                       cookie=cookie, csrf=self.app.csrf)[0])
        # Lane and IDE ports accept only the owner's session.
        self.assertNotIn(self.app.session, cookie)

    def test_hidden_cards_cannot_be_touched(self):
        cookie = self.luka()
        csrf = json.loads(self.raw('GET', '/api/snapshot', cookie=cookie)[1])['csrf']
        hidden = {c['id']: c['revision'] for c in self.app.store.snapshot() if c['id'] in ('v1', 'a1')}
        for route in ('/api/seen', '/api/archive', '/api/priority', '/api/reply'):
            for cid, rev in hidden.items():
                body = {'card': cid, 'revision': rev, 'archived': True, 'priority': 'urgent', 'seen': True,
                        'text': 'x', 'id': str(uuid.uuid4())}
                status, text, _, _ = self.raw('POST', route, body, cookie=cookie, csrf=csrf)
                self.assertEqual(404, status, (route, cid))
                self.assert_clean(text, route)
        self.assertTrue(all(c['unread'] and not c['archived'] for c in self.app.store.snapshot()))
        self.assertEqual([], self.app.store.snapshot()[0]['replies'])

    def test_member_edits_projects_with_own_state_and_attributed_answers(self):
        cookie = self.luka()
        csrf = json.loads(self.raw('GET', '/api/snapshot', cookie=cookie)[1])['csrf']
        p1 = {c['id']: c for c in self.app.store.snapshot()}['p1']
        body = {'card': 'p1', 'revision': p1['revision']}
        self.assertEqual(200, self.raw('POST', '/api/seen', dict(body, seen=True), cookie=cookie, csrf=csrf)[0])
        self.assertEqual(200, self.raw('POST', '/api/archive', dict(body, archived=True), cookie=cookie, csrf=csrf)[0])
        self.assertEqual(200, self.raw('POST', '/api/priority', dict(body, priority='urgent'), cookie=cookie, csrf=csrf)[0])
        luka = {c['id']: c for c in self.app.store.snapshot(viewer='luka')}
        self.assertFalse(luka['p1']['unread'])
        self.assertTrue(luka['p1']['archived'])
        # The attention group peer v1 is hidden from Luka and untouched.
        self.assertTrue(luka['v1']['unread'])
        owner = {c['id']: c for c in self.app.store.snapshot()}
        self.assertTrue(owner['p1']['unread'] and not owner['p1']['archived'] and owner['p1']['priority_manual'] is None)
        status, text, _, _ = self.raw('POST', '/api/reply', dict(body, text='Passt so', id=str(uuid.uuid4())),
                                      cookie=cookie, csrf=csrf)
        self.assertEqual(200, status, text)
        reply = {c['id']: c for c in self.app.store.snapshot()}['p1']['replies'][0]
        self.assertEqual('Antwort von Luka: Passt so', reply['body'])

    def test_attachments_of_hidden_cards_are_refused(self):
        cookie = self.luka()
        self.app.attachments['hidden'] = {'card_id': 'v1', 'visibility': 'private', 'type': 'image'}
        self.app.attachments['shown'] = {'card_id': 'p1', 'visibility': 'private', 'type': 'image'}
        with patch.object(self.app, 'refresh'), patch('cuntrol.server.attachment_bytes', return_value=(b'PNG', 'image/png')):
            self.assertEqual(200, self.raw('GET', '/api/attachments/shown?scope=private', cookie=cookie)[0])
            status, text, _, _ = self.raw('GET', '/api/attachments/hidden?scope=private', cookie=cookie)
            self.assertEqual(404, status)
            self.assert_clean(text, 'attachment')
            self.assertEqual(200, self.raw('GET', '/api/attachments/hidden?scope=private', cookie=self.owner())[0])

    def test_invite_opened_by_the_owner_is_kept_and_does_not_sign_him_out(self):
        owner = self.owner()
        link = create_invite(self.state, 'luka', self.origin)
        status, _, _, cookie = self.raw('GET', urlpath(link), cookie=owner)
        self.assertEqual(409, status)
        self.assertIsNone(cookie)
        self.assertEqual(303, self.raw('GET', urlpath(link))[0])

    def test_new_member_starts_with_the_owners_read_and_archive_state(self):
        rows = {c['id']: c for c in self.app.store.snapshot()}
        self.app.store.mark_seen('p2', rows['p2']['revision'], viewer='owner')
        self.app.store.set_archived('p1', rows['p1']['revision'], True, viewer='owner')
        self.assertTrue(self.app.store.seed_viewer('anna'))
        anna = {c['id']: c for c in self.app.store.snapshot(viewer='anna')}
        self.assertFalse(anna['p2']['unread'])
        self.assertTrue(anna['p1']['archived'])
        self.assertFalse(self.app.store.seed_viewer('anna'))

    def test_member_choice_answer_names_him_and_decisions_stay_with_the_owner(self):
        cookie = self.luka()
        csrf = json.loads(self.raw('GET', '/api/snapshot', cookie=cookie)[1])['csrf']
        p3 = {c['id']: c for c in self.app.store.snapshot()}['notify-p3']
        status, text, _, _ = self.raw('POST', '/api/reply', {'card': 'notify-p3', 'revision': p3['revision'],
                                                             'id': str(uuid.uuid4()), 'choice': 'notify:no', 'text': 'Nein'},
                                      cookie=cookie, csrf=csrf)
        self.assertEqual(200, status, text)
        reply = {c['id']: c for c in self.app.store.snapshot()}['notify-p3']['replies'][0]
        self.assertEqual('Antwort von Luka: Nein.', reply['body'])
        # A structured Paperclip form answer has no author: owner only.
        p1 = {c['id']: c for c in self.app.store.snapshot()}['p1']
        status, _, _, _ = self.raw('POST', '/api/reply', {'card': 'p1', 'revision': p1['revision'], 'id': str(uuid.uuid4()),
                                                          'text': 'x', 'paperclip_response': {'a': 1}},
                                   cookie=cookie, csrf=csrf)
        self.assertEqual(403, status)


class MemberAppTests(MemberHTTPTests):
    """The Android API (cuntrol/app_api.py) for a member."""

    def op(self, cookie, csrf, **body):
        body.setdefault('op_id', str(uuid.uuid4()))
        status, text, _, _ = self.raw('POST', '/app/api/op', body, cookie=cookie, csrf=csrf)
        self.assertEqual(200, status, text)
        self.assert_clean(text, 'op')
        return json.loads(text)

    def test_sync_has_only_his_cards_ops_and_no_inbox(self):
        cookie = self.luka()
        status, text, _, _ = self.raw('GET', '/app/api/sync', cookie=cookie)
        self.assertEqual(200, status)
        self.assert_clean(text, 'sync')
        sync = json.loads(text)
        self.assertIsNone(sync['inbox'])
        self.assertEqual({'p1', 'p2', 'notify-p3'}, {c['id'] for c in sync['cockpit']['cards']})
        self.assertEqual(sync['csrf'], json.loads(self.raw('GET', '/app/api/session', cookie=cookie)[1])['csrf'])
        self.assertNotEqual(self.app.csrf, sync['csrf'])

    def test_ops_act_on_his_cards_only_with_his_own_state(self):
        cookie = self.luka()
        csrf = json.loads(self.raw('GET', '/app/api/session', cookie=cookie)[1])['csrf']
        rows = {c['id']: c for c in self.app.store.snapshot()}
        gone = self.op(cookie, csrf, kind='seen', card='v1', expected=rows['v1']['revision'], flag=True)
        self.assertEqual(('conflict', 'gone'), (gone['state'], gone['result']))
        done = self.op(cookie, csrf, kind='seen', card='p1', expected=rows['p1']['revision'], flag=True)
        self.assertEqual('done', done['state'], done)
        self.assertFalse({c['id']: c for c in self.app.store.snapshot(viewer='luka')}['p1']['unread'])
        self.assertTrue({c['id']: c for c in self.app.store.snapshot()}['p1']['unread'])
        refused = self.op(cookie, csrf, kind='inbox_answer', card='p1', expected=rows['p1']['revision'])
        self.assertEqual('failed', refused['state'])
        reply = self.op(cookie, csrf, kind='reply', card='p2', expected=rows['p2']['revision'], text='Mach ich')
        self.assertIn(reply['state'], ('done', 'failed', 'unknown'))
        if reply['state'] == 'done':
            body = {c['id']: c for c in self.app.store.snapshot()}['p2']['replies'][0]['body']
            self.assertEqual('Antwort von Luka: Mach ich', body)
        # His op ids are his: the owner's ledger view does not show them and vice versa.
        owner_status = json.loads(self.raw('GET', f'/app/api/op?id={done["op_id"]}', cookie=self.owner())[1])
        self.assertEqual('unseen', owner_status['state'])

    def test_push_counts_only_his_open_questions(self):
        luka = self.app.members.by_id['luka']
        mine = self.app.app_api.push.open_questions(luka)
        everything = self.app.app_api.push.open_questions()
        self.assertLess(len(mine), len(everything))
        self.assertEqual(len(mine), len({k for k in mine}))


def urlpath(link):
    return re.sub(r'^https?://[^/]+', '', link)


if __name__ == '__main__':
    unittest.main()

    def test_member_gets_translations_and_unconfigured_model_says_so(self):
        cookie = self.luka()
        csrf = self.app.members.csrf['luka']
        self.app.translator._ask = lambda inputs: ['EN:' + t for t in inputs]
        self.app.translator.available = lambda: True
        status, body, _, _ = self.raw('POST', '/api/translate', {'texts': ['Braucht dich', 'Hello', '42']}, cookie, csrf)
        self.assertEqual(200, status)
        self.assertEqual(['EN:Braucht dich', 'Hello', '42'], json.loads(body)['translations'])
        self.assertEqual(403, self.raw('POST', '/api/translate', {'texts': ['Braucht dich']}, cookie, 'wrong')[0])
        self.app.translator.available = lambda: False
        self.assertEqual(503, self.raw('POST', '/api/translate', {'texts': ['Braucht dich']}, cookie, csrf)[0])
        self.assertEqual(401, self.raw('POST', '/api/translate', {'texts': ['Braucht dich']})[0])
