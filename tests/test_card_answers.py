"""Answers on every card: one offer per card and one router (cuntrol/card_answers.py)."""
import copy
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

from cuntrol import card_answers, notify
from cuntrol import paperclip_reply as transport
from cuntrol.app_api import AppApi
from cuntrol.paperclip_response import validate_response
from cuntrol.server import App

ISSUE, INTERACTION, APPROVAL = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
DECISION = str(uuid.uuid4())


def gmail_card(**extra):
    return dict(id='gmail:adobe', title='Adobe: Nutzung oder Ausstieg', project='personal-admin', status='Waiting',
                outcome='Mail', next='Entscheiden', thread_id='mail', visibility='private', needs_owner=True,
                source_url='https://mail.google.com/mail/u/0/#all/1a1ed90a02563147', **extra)


def notify_card(**extra):
    return {**dict(id='notify-cuntrol-test', kind='Execution', title='Migration löscht Spalte X – ok?', project='Cuntrol',
                   status='Waiting', needs_owner=True, outcome='Frage', next='Ansehen', visibility='private',
                   verified_at='2026-11-25T03:00:00Z', evidence='Quelle: cuntrol notify'), **extra}


def owner_issue_card():
    return dict(id='paperclip-attention-owner_issue-' + ISSUE, title='AUR-7 · Ticket', status='Waiting', needs_owner=True,
                visibility='private', source_url=transport.ORIGIN + '/AUR/issues/AUR-7',
                evidence=f'Paperclip issue={ISSUE}; status=blocked; assigneeUserId=local-board; owner_issue')


def approval_card():
    return dict(id='paperclip-attention-approval-' + APPROVAL, title='Stapel freigeben', status='Waiting', needs_owner=True,
                visibility='private', source_url=transport.ORIGIN + '/AUR/approvals/' + APPROVAL,
                evidence=f'Paperclip issue={ISSUE}; interaction/decision={APPROVAL}; sourceKind=approval')


def interaction_card(**extra):
    return dict(id='paperclip-attention-issue_thread_interaction-' + INTERACTION, title='Frage', status='Waiting',
                needs_owner=True, visibility='private',
                source_url=transport.ORIGIN + '/AUR/issues/AUR-1#interaction-' + INTERACTION,
                evidence=f'Paperclip issue={ISSUE}; interaction/decision={INTERACTION}; sourceKind=issue_thread_interaction',
                **extra)


QUESTION = dict(prompt='Status?', help_text='', required=True, selection_mode='single', allow_other=True,
                options=[dict(label='Erledigt', free_text=False), dict(label='Mache ich noch', free_text=False),
                         dict(label='Anders', free_text=True)])


class OfferTests(unittest.TestCase):
    def test_gmail_card_gets_standing_choices_that_never_send(self):
        offer = card_answers.offer(gmail_card(choices=['Komplett kündigen']), codex_available=True)
        self.assertEqual(offer['route'], 'codex')
        self.assertEqual([c['id'] for c in offer['choices']], ['own:0', 'gmail:done', 'gmail:draft', 'gmail:ignore'])
        draft = card_answers.resolve(gmail_card(), offer, 'gmail:draft', '')
        self.assertIn('nichts senden', draft['text'])
        self.assertIn('Entwurf', draft['text'])
        ignore = card_answers.resolve(gmail_card(), offer, 'gmail:ignore', '')
        self.assertTrue(ignore['archive'])

    def test_codex_card_without_desktop_has_no_offer(self):
        self.assertIsNone(card_answers.offer(gmail_card(), codex_available=False))

    def test_notify_card_is_answered_on_the_card(self):
        offer = card_answers.offer(notify_card(outcome='Migration löscht Spalte X – ok? Empfehlung: ja'), codex_available=False)
        self.assertEqual(offer['route'], 'notify')
        self.assertTrue(offer['free_text'])
        self.assertNotIn('cuntrol notify', offer['note'])  # no command lines on the card (09.12.)
        self.assertEqual([c['id'] for c in offer['choices']], ['notify:yes', 'notify:no', 'notify:done'])
        self.assertEqual(offer['choices'][0]['label'], 'Ja (empfohlen)')

    def test_notify_yes_names_what_it_confirms(self):
        def labels(outcome):
            return [c['label'] for c in card_answers.offer(notify_card(outcome=outcome), False)['choices']]
        # No recommendation, nothing to confirm: only "Erledigt" (and free text).
        self.assertEqual(labels('Strap-QR ist live. Bitte testen.'), ['Erledigt'])
        # A question that names its options gets one button per option (09.12.: "multiple choice without buttons").
        self.assertEqual(labels('Kontur klebt nicht: wie genau? (a) versetzt (b) zu groß'), ['A: versetzt', 'B: zu groß', 'Erledigt'])
        # A recommendation is in the button; "Nein" only where it is a yes/no question.
        self.assertEqual(labels('Mergen? Empfehlung: ja, mergen.'), ['Wie empfohlen: ja, mergen', 'Nein', 'Erledigt'])
        self.assertEqual(labels('Automatisch oder Knopf? Empfehlung: Knopf anbieten.'), ['Knopf (empfohlen)', 'Automatisch', 'Erledigt'])
        # Asides in parentheses are dropped, long ones are cut on a word.
        label = labels('IG getrennt. Empfehlung: in Metricool (Konto x@y.z) Instagram neu verbinden und Teil 10 neu planen, '
                       'danach die Serie prüfen.')[0]
        self.assertTrue(label.startswith('Wie empfohlen: in Metricool Instagram neu verbinden'), label)
        self.assertLessEqual(len(label), card_answers.CHOICE_LABEL_MAX)
        self.assertTrue(label.endswith('…'))
        # Several recommendations: one button for all, each one in the stored answer.
        card = notify_card(outcome='(1) Limit setzen? Empfehlung: Knopf anbieten. (2) Drivers.h ändern? Empfehlung: ja.')
        offer = card_answers.offer(card, False)
        self.assertEqual([c['label'] for c in offer['choices']], ['Beides wie empfohlen', 'Erledigt'])
        stored = card_answers.resolve(card, offer, 'notify:yes', '')['text']
        self.assertEqual(stored, 'Ja, alles wie empfohlen:\n- Knopf anbieten\n- ja')
        self.assertEqual(card_answers.recommendations(notify_card(outcome='n8n r2 freigeben (Empfehlung ja), Belege 3x')), ['ja'])

    def test_notify_yes_stores_the_recommendation_for_the_session(self):
        card = notify_card(outcome='Partnerzugang oder Login teilen? Empfehlung: Partnerzugang über die Business-ID.')
        offer = card_answers.offer(card, False)
        self.assertEqual([c['label'] for c in offer['choices']], ['Partnerzugang (empfohlen)', 'Login teilen', 'Erledigt'])
        self.assertEqual(card_answers.resolve(card, offer, 'notify:alt:0', '')['text'],
                         'Partnerzugang (wie empfohlen: Partnerzugang über die Business-ID).')
        card = notify_card(outcome='Partnerzugang einrichten? Empfehlung: Partnerzugang über die Business-ID.')
        offer = card_answers.offer(card, False)
        self.assertEqual(card_answers.resolve(card, offer, 'notify:yes', '')['text'],
                         'Ja, wie empfohlen: Partnerzugang über die Business-ID.')

    def test_options_in_the_question_become_buttons(self):
        def labels(outcome):
            return [c['label'] for c in card_answers.offer(notify_card(outcome=outcome), False)['choices']]
        # "(Empfehlung)" after an option marks that option; it never becomes a button text of its own.
        self.assertEqual(labels('Bis unser Modell fertig ist: anlassen (Empfehlung) oder aus (klassisch, schlechter)?'),
                         ['Anlassen (empfohlen)', 'Aus', 'Erledigt'])
        self.assertEqual(labels('Worauf rechnen? A) tatsächlicher Erlös B) Listenpreis wie gebaut. Empfehlung: A, vor dem Verkauf.'),
                         ['A: tatsächlicher Erlös (empfohlen)', 'B: Listenpreis wie gebaut', 'Erledigt'])
        self.assertEqual(labels('Option A: paused for her. Option B: outbound on right away. Recommendation: A.'),
                         ['A: paused for her (empfohlen)', 'B: outbound on right away', 'Erledigt'])
        # The letter named first in the recommendation is the recommended one.
        self.assertEqual(labels('Optionen: (A) Abgleich bauen; (B) manuell lassen. Empfehlung: B jetzt, A danach.')[0], 'B: manuell lassen (empfohlen)')
        self.assertEqual(labels('Welches Gerät hat er (HELIO-Kugel, S3-Jacke oder ESP32-Jacke)? Empfehlung: du schickst die Datei.'),
                         ['HELIO-Kugel', 'S3-Jacke', 'ESP32-Jacke', 'Erledigt'])
        # Prices listed as A) and B) are no choice when nothing asks to pick one.
        self.assertEqual(labels('Preise: A) ohne Projektor 49 € B) mit Projektor 149 €. Empfehlung: so übernehmen.'),
                         ['Wie empfohlen: so übernehmen', 'Erledigt'])
        # Several numbered decisions keep one button for all recommendations, not the options of one of them.
        self.assertEqual(labels('(1) Variante A oder B? Empfehlung: A. (2) Satz weglassen? Empfehlung: ja.'),
                         ['Beides wie empfohlen', 'Erledigt'])
        # The question's lead and its closing verb belong to both options (09.12., Silk and Will).
        self.assertEqual(labels('Hast du dich im Windows-Chrome oder am Handy angemeldet?'),
                         ['Im Windows-Chrome angemeldet', 'Am Handy angemeldet', 'Erledigt'])
        # "ca. 1 h" does not end the sentence the options are read from.
        self.assertEqual(labels('Druckst du (Bambu, ca. 1 h) selbst, oder soll ich einen Druckdienst anfragen? Empfehlung: selbst drucken.')[:2],
                         ['Druckst du selbst (empfohlen)', 'Soll ich einen Druckdienst anfragen'])

    def test_a_recommended_no_gets_a_yes_beside_it(self):
        card = notify_card(outcome='Soll veitos echte Room-Render-Jobs aus Prod übernehmen? Empfehlung: nein, vorerst nicht.')
        offer = card_answers.offer(card, False)
        self.assertEqual([c['label'] for c in offer['choices']], ['Wie empfohlen: nein, vorerst nicht', 'Ja', 'Erledigt'])
        self.assertEqual(card_answers.resolve(card, offer, 'notify:yes', '')['text'], 'Wie empfohlen: nein, vorerst nicht.')
        self.assertEqual(card_answers.resolve(card, offer, 'notify:other', '')['text'], 'Ja, entgegen der Empfehlung.')
        bare = card_answers.offer(notify_card(outcome='Tunnel planen? Empfehlung: nein.'), False)
        self.assertEqual([c['label'] for c in bare['choices']], ['Nein (empfohlen)', 'Ja', 'Erledigt'])

    def test_the_chats_own_buttons_replace_the_recommendation(self):
        card = notify_card(outcome='Soll veitos Prod-Jobs übernehmen? Empfehlung: nein, vorerst nicht.')
        offer = card_answers.offer(card, False, chat_options=['No, keep as is', 'Yes, plan tunnel'])
        self.assertEqual([(c['id'], c['label']) for c in offer['choices']],
                         [('chat:0', 'No, keep as is'), ('chat:1', 'Yes, plan tunnel'), ('notify:done', 'Erledigt')])
        self.assertEqual(offer['choices'][0]['tone'], 'positive')
        self.assertTrue(offer['free_text'])
        picked = card_answers.resolve(card, offer, 'chat:1', 'aber erst nächste Woche')
        self.assertEqual((picked['kind'], picked['text'], picked['archive']), ('notify', 'Yes, plan tunnel\naber erst nächste Woche', False))
        self.assertTrue(card_answers.resolve(card, offer, 'notify:done', '')['archive'])
        # A script's alert has no chat behind it: its choices stay.
        alert = notify_card(evidence='Quelle: outreach reply-alert; angelegt 2026-11-27T13:29:55Z')
        self.assertEqual([c['id'] for c in card_answers.offer(alert, False, chat_options=['x'])['choices']], ['notify:done'])

    def test_script_alert_offers_only_done_and_no_text(self):
        alert = notify_card(title='Antwort von Maude Laberge (MUTEK) · HELIO events', outcome='Antwort von Maude Laberge (MUTEK)',
                            next='Link öffnen und dort antworten.', source_url='https://mail.google.com/mail/#all/1',
                            evidence='Quelle: outreach reply-alert; angelegt 2026-11-27T13:29:55Z')
        offer = card_answers.offer(alert, False)
        self.assertEqual([c['id'] for c in offer['choices']], ['notify:done'])
        # Alone on the card, "Erledigt" with a check mark read as the card's status: the label says what it does.
        self.assertEqual([c['label'] for c in offer['choices']], ['Als erledigt ablegen'])
        self.assertFalse(offer['free_text'])
        self.assertIn('Selbst antworten geht über den Link', offer['note'])
        with self.assertRaises(card_answers.AnswerError):
            card_answers.resolve(alert, offer, None, 'An Lola weiterleiten')
        done = card_answers.resolve(alert, offer, 'notify:done', 'egal')
        self.assertEqual((done['text'], done['archive']), ('Erledigt.', True))

    def test_a_phantasia_alert_takes_an_instruction_for_nebulite_owner(self):
        alert = notify_card(id='notify-phantasia-failed-2989-28930', title='Antwort in C2989 nicht zugestellt',
                            outcome='Antwort in C2989 nicht zugestellt',
                            source_url='https://support.nebulite.berlin/app/accounts/1/conversations/2989',
                            evidence='Quelle: phantasia owner_bridge; angelegt 2026-12-06T15:18:53Z')
        self.assertEqual(card_answers.phantasia_case(alert), 2989)
        offer = card_answers.offer(alert, False)
        self.assertEqual((offer['route'], offer['free_text'], offer['target']), ('phantasia_case', True, 'die NEBULITE-Session'))
        self.assertNotIn('Paperclip', offer['note'])
        self.assertIn('C2989', offer['note'])
        text = card_answers.resolve(alert, offer, None, 'fix das!')
        self.assertEqual((text['kind'], text['text']), ('phantasia_case', 'fix das!'))
        done = card_answers.resolve(alert, offer, 'notify:done', '')
        self.assertEqual((done['kind'], done['archive']), ('notify', True))
        both = card_answers.resolve(alert, offer, 'notify:done', 'Label gesetzt, bitte prüfen')
        self.assertEqual((both['kind'], both['archive']), ('phantasia_case', True))
        other = dict(alert, source_url='https://support.nebulite.berlin/app/accounts/1/inbox')
        self.assertFalse(card_answers.offer(other, False)['free_text'], 'an alert without a case stays choice-only')

    def test_owner_ticket_and_approval_choices_need_confirmation(self):
        for card, ids in ((owner_issue_card(), ['issue:done', 'issue:cancel']),
                          (approval_card(), ['approval:approve', 'approval:reject'])):
            offer = card_answers.offer(card, codex_available=False)
            self.assertEqual([c['id'] for c in offer['choices']], ids)
            self.assertTrue(all(c['confirm'] for c in offer['choices']))

    def test_paperclip_question_quick_picks_skip_free_text_options(self):
        offer = card_answers.offer(interaction_card(paperclip_questions=[QUESTION]), codex_available=False)
        self.assertEqual([c['label'] for c in offer['choices']], ['Erledigt', 'Mache ich noch'])
        two_required = [QUESTION, dict(QUESTION, prompt='Wann?')]
        self.assertEqual(card_answers.offer(interaction_card(paperclip_questions=two_required), False)['choices'], [])
        optional_second = [QUESTION, dict(QUESTION, prompt='Notiz?', required=False, selection_mode='multiple')]
        self.assertEqual(len(card_answers.offer(interaction_card(paperclip_questions=optional_second), False)['choices']), 2)

    def test_quick_picks_resolve_to_a_response_the_validator_accepts(self):
        for questions in ([QUESTION], [QUESTION, dict(QUESTION, prompt='Notiz?', required=False)]):
            card = interaction_card(paperclip_questions=questions)
            offer = card_answers.offer(card, False)
            resolved = card_answers.resolve(card, offer, offer['choices'][1]['id'], 'Mache ich noch')
            self.assertEqual(validate_response(card, resolved['response'], resolved['text']), resolved['response'])
        confirm = interaction_card(paperclip_confirmation=dict(prompt='Ausrollen?', accept='r2 ausrollen',
                                                               reject='Nicht ausrollen', reject_requires_reason=False))
        offer = card_answers.offer(confirm, False)
        self.assertEqual([c['id'] for c in offer['choices']], ['pc:accept', 'pc:reject'])
        self.assertTrue(all(c['confirm'] for c in offer['choices']))
        for choice in offer['choices']:
            resolved = card_answers.resolve(confirm, offer, choice['id'], choice['label'])
            validate_response(confirm, resolved['response'], resolved['text'])
        strict = interaction_card(paperclip_confirmation=dict(prompt='?', accept='Ja', reject='Nein', reject_requires_reason=True))
        self.assertEqual([c['id'] for c in card_answers.offer(strict, False)['choices']], ['pc:accept'])

    def test_closed_or_unreadable_cards_offer_nothing(self):
        self.assertIsNone(card_answers.offer(dict(notify_card(), status='Done'), False))
        self.assertIsNone(card_answers.offer(dict(notify_card(), source_error='Quelle fehlt'), False))
        self.assertIsNone(card_answers.offer(dict(gmail_card(), owner_state='archived'), True))

    def test_unknown_choice_is_refused(self):
        offer = card_answers.offer(notify_card(), False)
        with self.assertRaises(card_answers.AnswerError):
            card_answers.resolve(notify_card(), offer, 'gmail:draft', '')
        with self.assertRaises(card_answers.AnswerError):
            card_answers.resolve(notify_card(), offer, None, '  ')


class RouterTests(unittest.TestCase):
    """The web and the app share one router; a choice id means the same everywhere."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name in ('records', 'notify'):
            (self.root / name).mkdir()
        (self.root / 'records' / 'gmail.json').write_text(json.dumps(gmail_card()))
        (self.root / 'notify' / 'notify-cuntrol-test.json').write_text(json.dumps(notify_card()))
        self.app = App({'sources': [{'name': 'Mail', 'path': str(self.root / 'records'), 'visibility': 'private'},
                                    {'name': 'Meldungen', 'path': str(self.root / 'notify'), 'visibility': 'private',
                                     'replies': False}]},
                       self.root / 'state')
        self.app.desktop = Mock()
        self.app.desktop.allowed = {'mail'}
        self.app.desktop.send.return_value = '{"reply":{"result":{"turnId":"t1"}}}'
        self.api = AppApi(self.app, start=False)

    def tearDown(self):
        self.app.close()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def card(self, card_id):
        return next(c for c in self.app.snapshot()['cards'] if c['id'] == card_id)

    def op(self, card_id, **extra):
        return dict(op_id=str(uuid.uuid4()), kind='reply', card=card_id, expected=self.card(card_id)['revision'],
                    known_replies=[], **extra)

    def test_snapshot_publishes_offer_and_notify_delivery(self):
        card = self.card('notify-cuntrol-test')
        self.assertTrue(card['reply_delivery']['available'])
        self.assertEqual(card['answer_offer']['route'], 'notify')
        self.assertEqual(card['choices'], [], 'Defaults stay out of choices, which key the push')
        self.assertEqual(self.card('gmail:adobe')['answer_offer']['route'], 'codex')

    def test_notify_answer_is_stored_and_readable_by_the_asker(self):
        result = self.api.submit(self.op('notify-cuntrol-test', text='Ja, aber erst morgen'))
        self.assertEqual((result['state'], result['result']), ('done', 'delivered'), result)
        reply = self.card('notify-cuntrol-test')['replies'][0]
        self.assertEqual((reply['body'], reply['state']), ('Ja, aber erst morgen', 'delivered'))
        self.assertIn('cuntrol notify --answer', reply['receipt'])
        self.assertEqual(notify.answer('cuntrol-test', state=self.root / 'state')['answer'], 'Ja, aber erst morgen')
        self.assertIsNone(notify.answer('other', state=self.root / 'state'))
        self.assertEqual(self.app.desktop.send.call_count, 0)

    def test_notify_done_choice_archives(self):
        result = self.api.submit(self.op('notify-cuntrol-test', text='Erledigt', choice='notify:done'))
        self.assertEqual(result['state'], 'done', result)
        self.assertTrue(self.card('notify-cuntrol-test')['archived'])

    def test_gmail_ignore_instructs_the_task_and_archives(self):
        result = self.api.submit(self.op('gmail:adobe', text='Ignorieren & archivieren', choice='gmail:ignore'))
        self.assertEqual(result['state'], 'done', result)
        sent = self.app.desktop.send.call_args[0][1]
        self.assertIn('Ignorieren: Zu dieser Mail ist keine Antwort', sent)
        self.assertTrue(self.card('gmail:adobe')['archived'])

    def test_gmail_draft_choice_never_archives(self):
        self.api.submit(self.op('gmail:adobe', text='Antwort entwerfen', choice='gmail:draft'))
        self.assertIn('nichts senden', self.app.desktop.send.call_args[0][1])
        self.assertFalse(self.card('gmail:adobe')['archived'])

    def test_stale_choice_is_rejected_before_anything_is_sent(self):
        result = self.api.submit(self.op('gmail:adobe', text='x', choice='own:7'))
        self.assertEqual(result['state'], 'failed', result)
        self.assertEqual(self.app.desktop.send.call_count, 0)

    def test_ops_without_choice_keep_their_old_fingerprint(self):
        body = self.op('gmail:adobe', text='Weiter so')
        first = self.api.submit(body)
        with self.api.db() as db:
            stored = db.execute('SELECT fingerprint FROM ops WHERE id=?', (body['op_id'],)).fetchone()[0]
        self.assertNotIn('choice', json.loads(stored))
        self.assertEqual(self.api.submit(body)['state'], first['state'])


class PaperclipTicketTests(unittest.TestCase):
    """Owner tickets and approvals: written only as chosen, each verified by a fresh readback."""

    def setUp(self):
        self.issue = dict(id=ISSUE, companyId=transport.COMPANY, identifier='AUR-7', status='blocked',
                          assigneeUserId='local-board', statusVersion=2)
        self.comments = []
        self.approval = dict(id=APPROVAL, companyId=transport.COMPANY, status='pending', decidedByUserId=None)
        self.approval_comments = []
        self.calls = []

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == 'GET' and path == f'/issues/{ISSUE}':
            return copy.deepcopy(self.issue)
        if method == 'GET' and path == f'/issues/{ISSUE}/comments':
            return copy.deepcopy(self.comments)
        if method == 'POST' and path == f'/issues/{ISSUE}/comments':
            self.comments.append(dict(id='c1', clientRequestId=body['clientRequestId'], authorUserId='local-board', body=body['body']))
            return self.comments[-1]
        if method == 'PATCH' and path == f'/issues/{ISSUE}':
            self.issue['status'] = body['status']
            self.comments.append(dict(id='c2', clientRequestId=body['commentClientRequestId'], authorUserId='local-board',
                                      body=body['comment']))
            return copy.deepcopy(self.issue)
        if method == 'GET' and path == f'/approvals/{APPROVAL}':
            return copy.deepcopy(self.approval)
        if method == 'GET' and path == f'/approvals/{APPROVAL}/comments':
            return copy.deepcopy(self.approval_comments)
        if method == 'POST' and path == f'/approvals/{APPROVAL}/comments':
            self.approval_comments.append(dict(id='a1', body=body['body']))
            return self.approval_comments[-1]
        if method == 'POST' and path in (f'/approvals/{APPROVAL}/approve', f'/approvals/{APPROVAL}/reject'):
            self.approval.update(status='approved' if path.endswith('approve') else 'rejected', decidedByUserId='local-board',
                                 decisionNote=body['decisionNote'])
            return copy.deepcopy(self.approval)
        self.fail(f'Unexpected {method} {path}')

    def run_transport(self, fn, *args):
        with patch.object(transport, '_request', side_effect=self.request), \
                patch.object(transport, 'load_board_credential', return_value=None):
            return fn(*args)

    def test_owner_ticket_comment_is_now_a_valid_target(self):
        self.assertEqual(transport.validate_local_card(owner_issue_card()), (ISSUE, None))
        receipt = self.run_transport(transport.deliver, owner_issue_card(), str(uuid.uuid4()), 'Bitte warten')
        self.assertEqual(receipt, 'c1')
        self.assertEqual(self.issue['status'], 'blocked', 'A comment never changes the ticket status')

    def test_owner_ticket_evidence_must_match_the_card(self):
        card = owner_issue_card()
        card['evidence'] = card['evidence'].replace(ISSUE, str(uuid.uuid4()))
        with self.assertRaises(transport.ReplyError):
            transport.validate_local_card(card)

    def test_close_ticket_patches_status_with_comment_and_reads_back(self):
        rid = str(uuid.uuid4())
        receipt = self.run_transport(transport.deliver_issue_status, owner_issue_card(), rid, 'Erledigt.', 'done')
        self.assertEqual(receipt, 'c2')
        patch_call = next(c for c in self.calls if c[0] == 'PATCH')
        # Paperclip refuses expectedStatusVersion on anything but backlog-to-todo (422).
        self.assertEqual(patch_call[2], {'status': 'done', 'comment': 'Erledigt.', 'commentClientRequestId': rid})
        self.assertEqual(self.calls[-1][:2], ('GET', f'/issues/{ISSUE}'))
        # The same request again: the readback finds it, nothing is written twice.
        self.assertEqual(self.run_transport(transport.deliver_issue_status, owner_issue_card(), rid, 'Erledigt.', 'done'), 'c2')
        self.assertEqual(sum(c[0] == 'PATCH' for c in self.calls), 1)

    def test_close_refused_when_ticket_no_longer_with_owner(self):
        self.issue.update(status='todo', assigneeUserId=None)
        with self.assertRaises(transport.ReplyError):
            self.run_transport(transport.deliver_issue_status, owner_issue_card(), str(uuid.uuid4()), 'x', 'done')
        self.assertFalse(any(c[0] == 'PATCH' for c in self.calls))
        with self.assertRaises(transport.ReplyError):
            self.run_transport(transport.deliver_issue_status, owner_issue_card(), str(uuid.uuid4()), 'x', 'in_progress')

    def test_approval_decision_and_comment(self):
        receipt = self.run_transport(transport.deliver_approval, approval_card(), str(uuid.uuid4()), 'Passt.', 'approve')
        self.assertEqual(receipt, f'approval:{APPROVAL}:approved')
        self.assertEqual(self.approval['decisionNote'], 'Passt.')
        with self.assertRaises(transport.ReplyError):  # decided: no second decision
            self.run_transport(transport.deliver_approval, approval_card(), str(uuid.uuid4()), 'Doch nicht', 'reject')
        self.approval.update(status='pending')
        self.assertEqual(self.run_transport(transport.deliver_approval, approval_card(), str(uuid.uuid4()), 'Frage dazu', None), 'a1')

    def test_approval_card_must_match_its_link(self):
        card = approval_card()
        card['source_url'] = transport.ORIGIN + '/AUR/approvals/' + str(uuid.uuid4())
        with self.assertRaises(transport.ReplyError):
            transport.validate_approval_card(card)

    def test_patch_is_allowed_only_on_an_issue(self):
        for method, path in (('PATCH', f'/approvals/{APPROVAL}'), ('PATCH', f'/issues/{ISSUE}/comments'),
                             ('DELETE', f'/issues/{ISSUE}'), ('POST', f'/approvals/{APPROVAL}/resubmit')):
            with self.assertRaises(transport.ReplyError):
                transport._request(method, path, {})



def decision_card(**extra):
    card = dict(id='paperclip-attention-decision-' + DECISION, title='VIES-Strafe – wie begleichen?', status='Waiting',
                needs_owner=True, visibility='private', kind='Execution', choices=[],
                source_url=transport.ORIGIN + '/AUR/decisions?decisionId=' + DECISION,
                evidence=f'Paperclip issue={ISSUE}; interaction/decision={DECISION}; sourceKind=decision',
                paperclip_decision={'options': [{'id': 'agp', 'label': 'AGP zahlt (Empfehlung)', 'style': 'primary'},
                                                {'id': 'selbst', 'label': 'Ich zahle selbst', 'style': 'default'},
                                                {'id': 'weg', 'label': 'Aufgeben', 'style': 'destructive'}],
                                    'input': {'id': 'details', 'label': 'Datum, Betrag, Beleg', 'required': False,
                                              'max_length': 2000}})
    card.update(extra)
    return card


class DecisionTests(unittest.TestCase):
    """A native Paperclip decision answered on the card: one option, the typed text as its input."""

    def setUp(self):
        self.decision = dict(id=DECISION, companyId=transport.COMPANY, status='open', metadata={},
                             options=[dict(id='agp', label='AGP zahlt (Empfehlung)', effects=[]),
                                      dict(id='selbst', label='Ich zahle selbst', effects=[]),
                                      dict(id='weg', label='Aufgeben', style='destructive', effects=[])],
                             inputs=[dict(id='details', label='Datum, Betrag, Beleg', required=False, maxLength=2000)])
        self.calls = []
        self.fail_post = None

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == 'GET' and path == f'/decisions/{DECISION}':
            return copy.deepcopy(self.decision)
        if method == 'POST' and path == f'/decisions/{DECISION}/decide':
            self.decision.update(status='decided', chosenOptionId=body['optionId'], inputValues=body.get('inputValues', {}),
                                 decidedByUserId='local-board',
                                 metadata=dict(self.decision['metadata'], decideIdempotencyKey=body['idempotencyKey']))
            if self.fail_post:
                raise transport.ReplyError('Paperclip-Zustellung unklar; aktuellen Stand prüfen.', True)
            return copy.deepcopy(self.decision)
        self.fail(f'Unexpected {method} {path}')

    def run_transport(self, *args):
        with patch.object(transport, '_request', side_effect=self.request), \
                patch.object(transport, 'load_board_credential', return_value=None):
            return transport.deliver_decision(*args)

    def posts(self):
        return [c for c in self.calls if c[0] == 'POST']

    def test_offer_names_every_option_behind_a_confirmation(self):
        offer = card_answers.offer(decision_card(), codex_available=False)
        self.assertEqual(offer['route'], 'paperclip_decision')
        self.assertEqual([c['id'] for c in offer['choices']], ['decision:0', 'decision:1', 'decision:2'])
        self.assertTrue(all(c['confirm'] for c in offer['choices']))
        self.assertEqual([c['tone'] for c in offer['choices']][::2], ['positive', 'negative'])
        self.assertTrue(offer['free_text'])
        self.assertEqual(offer['placeholder'], 'Datum, Betrag, Beleg')
        no_input = card_answers.offer(decision_card(paperclip_decision={'options': [{'id': 'a', 'label': 'A'}], 'input': None}), False)
        self.assertFalse(no_input['free_text'])

    def test_decision_card_without_options_keeps_only_the_link(self):
        self.assertIsNone(card_answers.offer(decision_card(paperclip_decision=None), False))
        self.assertIsNone(card_answers.route(decision_card(paperclip_decision={'options': []}), False))

    def test_choice_carries_option_id_and_only_typed_text_as_input(self):
        card = decision_card()
        offer = card_answers.offer(card, False)
        tap = card_answers.resolve(card, offer, 'decision:1', 'Ich zahle selbst')  # the app sends the label
        self.assertEqual((tap['kind'], tap['decision'], tap['input']), ('paperclip_decision', 'selbst', ''))
        self.assertEqual(tap['text'], 'Entschieden über Cuntrol: Ich zahle selbst')
        typed = card_answers.resolve(card, offer, 'decision:1', 'bezahlt am 03.10., 50 €')
        self.assertEqual(typed['input'], 'bezahlt am 03.10., 50 €')
        with self.assertRaises(card_answers.AnswerError):
            card_answers.resolve(card, offer, None, 'nur Text')
        with self.assertRaises(card_answers.AnswerError):
            card_answers.resolve(card, offer, 'decision:9', '')

    def test_decide_posts_exact_body_and_reads_back(self):
        rid = str(uuid.uuid4())
        receipt = self.run_transport(decision_card(), rid, 'selbst', 'bezahlt am 03.10.')
        self.assertEqual(receipt, f'decision:{DECISION}:selbst')
        self.assertEqual(self.posts(), [('POST', f'/decisions/{DECISION}/decide',
                                         {'optionId': 'selbst', 'idempotencyKey': rid, 'inputValues': {'details': 'bezahlt am 03.10.'}})])
        self.assertEqual(self.calls[-1][:2], ('GET', f'/decisions/{DECISION}'))
        # The same request again: the readback shows it is ours, nothing is posted twice.
        self.assertEqual(self.run_transport(decision_card(), rid, 'selbst', 'bezahlt am 03.10.'), receipt)
        self.assertEqual(len(self.posts()), 1)

    def test_bare_tap_sends_no_input(self):
        self.run_transport(decision_card(), str(uuid.uuid4()), 'agp', '')
        self.assertNotIn('inputValues', self.posts()[0][2])

    def test_unclear_post_is_settled_by_readback(self):
        self.fail_post = True
        self.assertEqual(self.run_transport(decision_card(), str(uuid.uuid4()), 'agp', ''), f'decision:{DECISION}:agp')

    def test_nothing_is_posted_when_the_decision_changed(self):
        cases = {
            'decided_elsewhere': lambda: self.decision.update(status='decided', chosenOptionId='agp', metadata={'decideIdempotencyKey': 'other'}),
            'cancelled': lambda: self.decision.update(status='cancelled'),
            'label': lambda: self.decision['options'][1].update(label='Ich zahle selbst, aber später'),
            'gone_option': lambda: self.decision['options'].pop(1),
            'company': lambda: self.decision.update(companyId='foreign'),
            'required_input': lambda: self.decision['inputs'][0].update(required=True),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                change()
                with self.assertRaises(transport.ReplyError):
                    self.run_transport(decision_card(), str(uuid.uuid4()), 'selbst', '')
                self.assertEqual(self.posts(), [])

    def test_text_without_a_native_input_is_refused(self):
        self.decision['inputs'] = []
        with self.assertRaises(transport.ReplyError):
            self.run_transport(decision_card(), str(uuid.uuid4()), 'agp', 'Bitte bis Freitag')
        self.assertEqual(self.posts(), [])

    def test_card_must_match_its_decision(self):
        for change in (dict(source_url=transport.ORIGIN + '/AUR/decisions?decisionId=' + str(uuid.uuid4())),
                       dict(evidence=f'Paperclip issue={ISSUE}; interaction/decision={uuid.uuid4()}; sourceKind=decision'),
                       dict(visibility='team')):
            with self.assertRaises(transport.ReplyError):
                transport.validate_decision_card(decision_card(**change))
        with self.assertRaises(transport.ReplyError):
            self.run_transport(decision_card(), str(uuid.uuid4()), 'unbekannt', '')

    def test_only_read_and_decide_are_allowed_on_a_decision(self):
        for method, path in (('POST', f'/decisions/{DECISION}/dismiss'), ('POST', f'/decisions/{DECISION}/cancel'),
                             ('PATCH', f'/decisions/{DECISION}'), ('GET', f'/decisions/{DECISION}/x')):
            with self.assertRaises(transport.ReplyError):
                transport._request(method, path, {})

    def test_record_field_is_validated(self):
        from cuntrol.sources import RecordFieldError, normalize_paperclip_decision
        clean = normalize_paperclip_decision(decision_card())
        self.assertEqual(clean['input']['max_length'], 2000)
        for bad in (decision_card(id='paperclip-attention-approval-' + DECISION), decision_card(visibility='team'),
                    decision_card(paperclip_decision={'options': []}),
                    decision_card(paperclip_decision={'options': [{'id': 'a', 'label': 'A'}, {'id': 'a', 'label': 'B'}]})):
            with self.assertRaises(RecordFieldError):
                normalize_paperclip_decision(bad)

    def test_app_op_decides_through_the_shared_router(self):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        (root / 'records').mkdir()
        (root / 'records' / 'decision.json').write_text(json.dumps(decision_card()))
        app = App({'sources': [{'name': 'Paperclip', 'path': str(root / 'records'), 'visibility': 'private'}]}, root / 'state')
        api = AppApi(app, start=False)
        try:
            card = next(c for c in app.snapshot()['cards'] if c['id'] == decision_card()['id'])
            self.assertEqual(card['answer_offer']['route'], 'paperclip_decision')
            self.assertTrue(card['reply_delivery']['available'])
            op = dict(op_id=str(uuid.uuid4()), kind='reply', card=card['id'], expected=card['revision'], known_replies=[],
                      text='AGP zahlt (Empfehlung)', choice='decision:0')
            with patch.object(transport, '_request', side_effect=self.request), \
                    patch.object(transport, 'load_board_credential', return_value=None):
                result = api.submit(op)
            self.assertEqual((result['state'], result['result']), ('done', 'delivered'), result)
            self.assertEqual(self.posts()[0][2]['optionId'], 'agp')
            self.assertEqual(self.posts()[0][2]['idempotencyKey'], op['op_id'])
            reply = next(c for c in app.snapshot()['cards'] if c['id'] == card['id'])['replies'][0]
            self.assertEqual((reply['state'], reply['body']), ('delivered', 'Entschieden über Cuntrol: AGP zahlt (Empfehlung)'))
        finally:
            app.close()
            app.instance_lock.close()
            tmp.cleanup()


if __name__ == '__main__':
    unittest.main()
