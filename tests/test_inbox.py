import http.client
import json
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cuntrol import inbox, webpush
from cuntrol.inbox import Inbox, handler_for
from http.server import ThreadingHTTPServer

CHAT = 'local_11111111-2222-3333-4444-555555555555'


def records(folder):
    folder.mkdir(parents=True, exist_ok=True)
    data = [
        {'id': 'phantasia:7:k1', 'kind': 'Execution', 'title': 'Refund?', 'project': 'NEBULITE Support', 'visibility': 'private',
         'status': 'Waiting', 'needs_owner': True,
         'inbox': {'type': 'phantasia', 'case': 7, 'token': 'secret-token', 'options': ['Yes', 'No'], 'recommended': 0,
                   'question': 'Refund?', 'asked_at': '2026-01-01T10:00:00Z'}},
        {'id': f'claude:{CHAT}:t1', 'kind': 'Execution', 'title': 'Ship it?', 'project': 'shop', 'visibility': 'private',
         'status': 'Waiting', 'needs_owner': True,
         'inbox': {'type': 'claude', 'chat': CHAT, 'chat_title': 'Shop', 'options': ['Yes'], 'asked_at': '2026-01-01T10:00:00Z'}},
        {'id': 'claude:bad:t1', 'kind': 'Execution', 'title': 'Bad', 'project': 'x', 'visibility': 'private', 'status': 'Waiting',
         'needs_owner': True, 'inbox': {'type': 'claude', 'chat': 'local_x; rm -rf /', 'options': []}},
    ]
    for record in data:
        (folder / (record['id'].replace(':', '_') + '.json')).write_text(json.dumps(record))


class InboxServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        records(root / 'records')
        self.fetched, self.sent, self.fetch_result = [], [], (200, '<h1>Gespeichert ✓</h1>')
        self.marker = root / 'opened'

        def fetch(url):
            self.fetched.append(url)
            if isinstance(self.fetch_result, Exception):
                raise self.fetch_result
            return self.fetch_result

        def send(sub, payload):
            self.sent.append(payload)
            return 'sent'
        self.app = Inbox({'state': str(root / 'state'), 'records': str(root / 'records'), 'port': 0,
                          'phantasia_decide_url': 'https://decide.example/hook', 'chatwoot_case_url': 'https://cw.example/c/',
                          'open_command': ['sh', '-c', f'printf "%s" "$1" > {self.marker}', 'open'],
                          'remind_hours': {'phantasia': 3}, 'quiet_hours': [0, 0], '_fetch': fetch, '_send': send})
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(self.app))
        self.port = self.server.server_address[1]
        self.app.origins = {f'127.0.0.1:{self.port}': f'http://127.0.0.1:{self.port}'}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.cookie = None

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, origin=True, csrf=True, host=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        headers = {'Host': host or f'127.0.0.1:{self.port}'}
        if self.cookie:
            headers['Cookie'] = self.cookie
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
            if origin:
                headers['Origin'] = f'http://127.0.0.1:{self.port}'
            if csrf:
                headers['X-Inbox-CSRF'] = self.app.csrf
        conn.request(method, path, data, headers)
        response = conn.getresponse()
        raw = response.read()
        cookie = response.getheader('Set-Cookie')
        conn.close()
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = raw
        return response.status, payload, cookie

    def login(self):
        status, _, cookie = self.request('POST', '/inbox/api/session', {'token': self.app.token}, csrf=False)
        self.assertEqual(status, 200)
        self.assertIn('HttpOnly', cookie)
        self.assertIn('Path=/inbox', cookie)
        self.cookie = cookie.split(';')[0]

    def test_static_page_is_public_but_data_needs_login(self):
        self.assertEqual(self.request('GET', '/inbox/')[0], 200)
        self.assertEqual(self.request('GET', '/inbox/sw.js')[0], 200)
        self.assertEqual(self.request('GET', '/inbox/api/state')[0], 401)
        self.assertEqual(self.request('GET', '/inbox/', host='evil.example')[0], 403)
        self.assertEqual(self.request('GET', '/api/snapshot')[0], 401)  # nothing of the cockpit exists here
        self.assertEqual(self.request('POST', '/inbox/api/session', {'token': 'wrong'}, csrf=False)[0], 401)

    def test_state_lists_cards_without_tokens(self):
        self.login()
        status, state, _ = self.request('GET', '/inbox/api/state')
        self.assertEqual(status, 200)
        self.assertNotIn('secret-token', json.dumps([{k: v for k, v in c.items() if k != 'page_url'} for c in state['cards']]))
        support = next(c for c in state['cards'] if c['type'] == 'phantasia')
        self.assertEqual(support['case_url'], 'https://cw.example/c/7')
        self.assertEqual(parse_qs(urlsplit(support['page_url']).query), {'c': ['7'], 't': ['secret-token']})

    def test_answer_calls_the_decision_page_once(self):
        self.login()
        self.assertEqual(self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'option': 1}, origin=False)[0], 403)
        self.assertEqual(self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'option': 1}, csrf=False)[0], 403)
        status, body, _ = self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'option': 1})
        self.assertEqual((status, body['result']), (200, 'saved'))
        self.assertEqual(parse_qs(urlsplit(self.fetched[0]).query), {'c': ['7'], 't': ['secret-token'], 'a': ['1']})
        self.assertTrue(self.fetched[0].startswith('https://decide.example/hook?'))
        status, body, _ = self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'option': 0})
        self.assertEqual(status, 400)
        self.assertEqual(len(self.fetched), 1)

    def test_unclear_delivery_is_never_retried(self):
        self.login()
        self.fetch_result = urllib.error.URLError('timeout')
        status, body, _ = self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'text': 'Call her'})
        self.assertEqual((status, body['result']), (200, 'unknown'))
        self.assertEqual(self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'text': 'Call her'})[0], 400)
        self.assertEqual(len(self.fetched), 1)

    def test_refused_answer_can_be_sent_again(self):
        self.login()
        self.fetch_result = (200, '<h1>Phantasia fragt</h1>')
        self.assertEqual(self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'option': 0})[1]['result'], 'failed')
        self.fetch_result = (200, 'Gespeichert ✓')
        self.assertEqual(self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'option': 0})[1]['result'], 'saved')

    def test_claude_cards_cannot_be_answered_but_opened(self):
        self.login()
        self.assertEqual(self.request('POST', '/inbox/api/answer', {'id': f'claude:{CHAT}:t1', 'option': 0})[0], 400)
        status, body, _ = self.request('POST', '/inbox/api/open', {'id': f'claude:{CHAT}:t1'})
        self.assertEqual((status, body['ok']), (200, True))
        self.assertEqual(self.marker.read_text(), f'claude://claude.ai/epitaxy/{CHAT}')
        self.assertEqual(self.request('POST', '/inbox/api/open', {'id': 'claude:bad:t1'})[0], 400)
        self.assertEqual(self.request('POST', '/inbox/api/open', {'id': 'phantasia:7:k1'})[0], 400)

    def test_a_follow_up_question_with_the_same_id_opens_again(self):
        # Phantasia reuses the question id for a follow-up after an owner answer; the token changes.
        self.login()
        self.assertEqual(self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'text': 'Why?'})[1]['result'], 'saved')
        state = self.request('GET', '/inbox/api/state')[1]
        self.assertEqual(next(c for c in state['cards'] if c['id'] == 'phantasia:7:k1')['sent']['result'], 'saved')
        path = Path(self.app.records) / 'phantasia_7_k1.json'
        record = json.loads(path.read_text())
        record['inbox'] = {**record['inbox'], 'token': 'new-token', 'question': 'Follow-up?', 'asked_at': '2026-01-02T10:00:00Z'}
        path.write_text(json.dumps(record))
        card = next(c for c in self.request('GET', '/inbox/api/state')[1]['cards'] if c['id'] == 'phantasia:7:k1')
        self.assertNotIn('sent', card)
        self.assertEqual(card['previous_answer'], 'Why?')
        self.assertEqual(self.request('POST', '/inbox/api/answer', {'id': 'phantasia:7:k1', 'option': 0})[1]['result'], 'saved')
        self.assertEqual(parse_qs(urlsplit(self.fetched[-1]).query)['t'], ['new-token'])

    def test_an_answer_for_an_older_question_never_lands_on_the_follow_up(self):
        self.login()
        card = next(c for c in self.request('GET', '/inbox/api/state')[1]['cards'] if c['id'] == 'phantasia:7:k1')
        self.assertEqual(len(card['instance_key']), 64)
        self.assertNotIn('secret-token', card['instance_key'])
        seen = card['instance_key']
        path = Path(self.app.records) / 'phantasia_7_k1.json'
        record = json.loads(path.read_text())
        record['inbox'] = {**record['inbox'], 'token': 'new-token', 'asked_at': '2026-01-02T10:00:00Z'}
        path.write_text(json.dumps(record))  # the feeder put a follow-up on the card
        with self.assertRaises(inbox.InstanceChanged):
            self.app.answer('phantasia:7:k1', 0, instance=seen, op='op-1')
        with self.assertRaises(inbox.InstanceChanged):
            self.app.dismiss('phantasia:7:k1', instance=seen)
        self.assertEqual(self.fetched, [])
        current = self.app.instance_key(self.app.raw_cards()['phantasia:7:k1'])
        self.assertEqual(self.app.answer('phantasia:7:k1', 0, instance=current, op='op-2')['result'], 'saved')
        self.assertEqual(self.app.data['sent']['phantasia:7:k1']['op'], 'op-2')
        status, body, _ = self.request('POST', '/inbox/api/dismiss', {'id': 'phantasia:7:k1', 'instance': seen})
        self.assertEqual(status, 400)

    def test_a_legacy_answer_does_not_hide_a_later_question(self):
        self.app.data['sent']['phantasia:7:k1'] = {'at': 1_700_000_000, 'answer': 'old', 'result': 'saved'}  # 2023
        record = self.app.raw_cards()['phantasia:7:k1']
        self.assertTrue(self.app.is_open(record))  # asked 2026, after that answer
        self.app.data['sent']['phantasia:7:k1']['at'] = 1_900_000_000
        self.assertFalse(self.app.is_open(record))

    def test_pairing_link_works_once(self):
        link = self.app.pair_link(f'http://127.0.0.1:{self.port}')
        path = urlsplit(link).path
        status, _, cookie = self.request('GET', path)
        self.assertEqual(status, 303)
        self.assertIn(f'{inbox.COOKIE}=', cookie)
        self.assertEqual(self.request('GET', path)[0], 403)

    @unittest.skipUnless(webpush.AVAILABLE, 'cryptography is not installed')
    def test_push_only_for_new_questions_and_reminders(self):
        self.login()
        self.assertEqual(self.request('POST', '/inbox/api/push/subscribe', {'subscription': {
            'endpoint': 'https://evil.example/x', 'keys': {'p256dh': 'a', 'auth': 'b'}}})[0], 400)
        sub = {'endpoint': 'https://fcm.googleapis.com/fcm/send/abc', 'keys': {'p256dh': 'p', 'auth': 'a'}}
        self.assertEqual(self.request('POST', '/inbox/api/push/subscribe', {'subscription': sub})[0], 200)
        self.assertEqual(self.app.push_tick(now=1_000_000), [])  # existing questions stay quiet
        folder = Path(self.app.records)
        new = json.loads((folder / 'phantasia_7_k1.json').read_text())
        new.update(id='phantasia:8:k2', title='Exchange?')
        new['inbox'] = {**new['inbox'], 'case': 8}
        (folder / 'phantasia_8_k2.json').write_text(json.dumps(new))
        messages = self.app.push_tick(now=1_000_010)
        self.assertEqual([m['title'] for m in messages], ['NEBULITE Support · C8'])
        self.assertEqual(messages[0]['url'], '/inbox/#phantasia:8:k2')
        self.assertEqual(self.app.push_tick(now=1_000_020), [])
        self.app.data['pushed'] = {k: 1_000_000 for k in self.app.data['pushed']}
        reminders = self.app.push_tick(now=1_000_000 + 3 * 3600 + 1)
        self.assertEqual(reminders[0]['title'], 'Erinnerung · 2 Fragen warten')  # Claude questions have no reminder
        moved = folder / 'phantasia_8_k2.json'
        data = moved.read_text()
        moved.unlink()  # missing for one feeder run
        self.app.push_tick(now=1_000_000 + 3 * 3600 + 30)
        moved.write_text(data)
        self.assertEqual(self.app.push_tick(now=1_000_000 + 3 * 3600 + 60), [])

    def test_a_send_cut_off_by_a_restart_is_never_repeated(self):
        self.app.data['sent']['phantasia:7:k1'] = {'at': 1_900_000_000, 'answer': '1) Yes', 'result': 'sending'}
        self.app.save()
        again = Inbox({'state': str(self.app.state), 'records': str(self.app.records), 'port': 0,
                       'phantasia_decide_url': 'https://decide.example/hook', '_fetch': lambda url: (200, 'Gespeichert')})
        self.assertEqual(again.data['sent']['phantasia:7:k1']['result'], 'unknown')
        with self.assertRaises(ValueError):
            again.answer('phantasia:7:k1', 0)


if __name__ == '__main__':
    unittest.main()
