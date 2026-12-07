import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from cuntrol import tidy
from cuntrol.questions import Attention
from cuntrol.server import App
from cuntrol.store import Store

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
SEPTEMBER = datetime(2026, 9, 15, 9, 0, tzinfo=timezone.utc).timestamp()


def card(**updates):
    return dict(dict(id='gmail:old-notice', title='Private Nachricht prüfen', project='Privat', kind='Execution',
                     status='Waiting', needs_owner=True, outcome='Eine Nachricht liegt im Postfach.',
                     next='Nachricht lesen.', visibility='private', verified_at='2026-09-15T08:00:00Z'), **updates)


def paperclip(interaction, **updates):
    return dict(dict(id='paperclip-attention-issue_thread_interaction-' + interaction, title='Connect OpenAI',
                     project='Infrastructure & Security', kind='Execution', status='Waiting', needs_owner=True,
                     choices=[], outcome='Connect OpenAI', next='Entscheidung in Paperclip öffnen.',
                     visibility='private', verified_at='2026-11-09T05:00:35Z'), **updates)


def report(**updates):
    return dict(dict(id='notify-enchant-art-20261120-1', title='Scan-Fix live (PR #240), Rückweg ee0d2a0ee',
                     project='enchant.art', kind='Execution', status='Waiting', needs_owner=True,
                     outcome='Scan-Fix live (PR #240), Rückweg ee0d2a0ee', next='Ansehen, erledigen, dann archivieren.',
                     waiting_on='Veit', visibility='private', verified_at='2026-11-20T08:00:00Z',
                     evidence='Quelle: cuntrol notify; angelegt 2026-11-20T08:00:00Z'), **updates)


class ReportRuleTests(unittest.TestCase):
    def test_a_report_that_asks_nothing_leaves_after_info_days(self):
        self.assertIsNone(tidy.stale_reason(report(), NOW, 30))  # rule off without info_days
        self.assertEqual('Reine Meldung ohne Frage, seit 3 Tagen unverändert.', tidy.stale_reason(report(), NOW, 30, info_days=2))
        self.assertIsNone(tidy.stale_reason(report(verified_at='2026-11-22T08:00:00Z'), NOW, 30, info_days=2))

    def test_questions_recommendations_and_replies_wait_for_the_long_rule(self):
        for item in (report(outcome='Mergen? Empfehlung: ja', title='Mergen?'),
                     report(outcome='Partnerzugang. Empfehlung: Business-ID schicken.'),
                     report(id='notify-sellbird-x-1', title='Antwort von Maude (MUTEK)', outcome='Antwort von Maude (MUTEK)',
                            evidence='Quelle: outreach reply-alert; angelegt 2026-11-20T08:00:00Z'),
                     dict(card(), verified_at='2026-11-20T08:00:00Z'),
                     report(urgency='urgent')):
            self.assertIsNone(tidy.stale_reason(item, NOW, 30, info_days=2), item['title'])

    def test_a_report_keeps_only_a_date_ahead(self):
        self.assertIsNone(tidy.stale_reason(report(title='DHL holt am 24.11. ab'), NOW, 30, info_days=2))
        self.assertIsNotNone(tidy.stale_reason(report(title='DHL holt am 21.11. ab'), NOW, 30, info_days=2))


class DateTests(unittest.TestCase):
    def test_version_numbers_are_no_dates(self):
        anchor = datetime(2026, 12, 3).date()
        self.assertEqual(tidy.text_dates('WLED 14.5.1 → MoonLight 2.1.0, App Store 5.1.1(v)', anchor), [])
        self.assertEqual(len(tidy.text_dates('Termin Di 8.12. 18:50, Frist 24.11.2026 und 1.10.26', anchor)), 3)

    def test_a_report_with_a_version_number_still_leaves(self):
        card = report(title='S3-Migrator-Fix live: WLED 14.5.1 → MoonLight', outcome='S3-Migrator-Fix live: WLED 14.5.1 → MoonLight')
        self.assertIsNotNone(tidy.stale_reason(card, NOW, 30, info_days=2))
        far = report(title='Release geplant am 20.3.2027', outcome='Release geplant am 20.3.2027')
        self.assertIsNotNone(tidy.stale_reason(far, NOW, 30, info_days=2), 'a far date in a report is no deadline')


class StaleRuleTests(unittest.TestCase):
    def reason(self, **updates):
        return tidy.stale_reason(card(**updates), NOW, 30)

    def test_a_request_nobody_confirmed_for_thirty_days_is_stale(self):
        self.assertEqual('Seit 69 Tagen weder bestätigt noch geändert.', self.reason())
        # A later change by the writer counts like a confirmation.
        self.assertIsNone(tidy.stale_reason(card(), NOW, 30, since=datetime(2026, 11, 5, tzinfo=timezone.utc).timestamp()))

    def test_fresh_unconfirmed_or_closed_cards_stay(self):
        self.assertIsNone(self.reason(verified_at='2026-11-01T00:00:00Z'))
        self.assertIsNone(self.reason(verified_at=None))
        self.assertIsNone(self.reason(verified_at='gestern'))
        self.assertIsNone(self.reason(needs_owner=False))
        self.assertIsNone(self.reason(status='Done'))
        self.assertIsNone(self.reason(archived=True))

    def test_paperclip_urgent_and_answers_in_flight_stay(self):
        self.assertIsNone(self.reason(id='paperclip-attention-issue_thread_interaction-x'))
        self.assertIsNone(self.reason(urgency='urgent'))
        self.assertIsNone(self.reason(urgency='critical'))
        for state in ('sending', 'queued', 'unknown'):
            self.assertIsNone(self.reason(replies=[{'state': state}]))
        self.assertIsNotNone(self.reason(replies=[{'state': 'delivered'}]))

    def test_a_deadline_ahead_or_just_past_keeps_the_card(self):
        self.assertIsNone(self.reason(due_on='2026-12-01'))
        self.assertIsNone(self.reason(due_at='2026-11-15T10:00:00Z'))  # 8 days past: grace
        self.assertIsNotNone(self.reason(due_on='2026-10-09'))
        self.assertIsNone(self.reason(due_on='kaputt'))
        # Written in the text, without a year: the year the card was confirmed in.
        self.assertIsNone(self.reason(title='MEU2-Karte bis 16. Dezember prüfen'))
        self.assertIsNone(self.reason(waiting_on='Antwort bis 2.12. nötig'))
        self.assertIsNone(self.reason(next='Termin am 20.11.2026'))
        self.assertIsNotNone(self.reason(title='Stripe: E-Mail und Identität bis 9. Oktober prüfen'))
        self.assertIsNotNone(self.reason(title='Private N26-Nachricht vom 30.09. prüfen'))
        self.assertIsNotNone(self.reason(title='Version 2.48.7 freigeben'))  # not a date

    def test_a_date_early_in_the_year_after_a_late_confirmation_is_next_year(self):
        self.assertEqual([datetime(2027, 1, 5).date()], tidy.text_dates('bis 5. Januar', datetime(2026, 11, 1).date()))


class ParkingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'state.sqlite3')
        self.import_at(SEPTEMBER, card())

    def import_at(self, at, *cards):
        with patch('cuntrol.store.time.time', return_value=at):
            self.store.import_cards(list(cards))

    def tearDown(self):
        self.tmp.cleanup()

    def run_rule(self, **kwargs):
        return tidy.run(self.store, self.store.snapshot(), 30, now=NOW, **kwargs)

    def current(self):
        return self.store.snapshot()[0]

    def test_parks_as_a_real_archive_and_brings_it_back_when_the_writer_confirms(self):
        self.assertEqual((['gmail:old-notice'], []), self.run_rule())
        self.assertTrue(self.current()['archived'])
        self.assertEqual('parked', self.store.parked()['gmail:old-notice']['state'])
        self.assertEqual(([], []), self.run_rule())  # idempotent
        # Rewritten without a difference (a null added): a new revision, but it stays parked.
        before = self.current()['revision']
        self.store.import_cards([card(due_on=None)])
        self.assertNotEqual(before, self.current()['revision'])
        self.assertEqual(([], []), self.run_rule())
        self.assertTrue(self.current()['archived'])
        self.store.import_cards([card(verified_at='2026-11-22T08:00:00Z')])
        self.assertEqual(([], ['gmail:old-notice']), self.run_rule())
        self.assertFalse(self.current()['archived'])
        self.assertEqual('returned', self.store.parked()['gmail:old-notice']['state'])
        self.assertNotIn('parked', [c.get('parked') for c in self.store.snapshot()])

    def test_any_change_by_the_writer_brings_it_back(self):
        self.run_rule()
        self.store.import_cards([card(outcome='Neuer Zwischenstand.')])
        self.assertEqual(([], ['gmail:old-notice']), self.run_rule())
        self.assertFalse(self.current()['archived'])

    def test_a_recent_change_without_a_new_verified_at_keeps_it_open(self):
        self.import_at(datetime(2026, 11, 5, tzinfo=timezone.utc).timestamp(), card(due_on='2026-10-09'))
        self.assertEqual(([], []), self.run_rule())
        # A null-only rewrite later does not count as that change.
        self.import_at(datetime(2026, 11, 6, tzinfo=timezone.utc).timestamp(), dict(card(due_on='2026-10-09'), urgency=None))
        self.assertEqual(datetime(2026, 11, 5, tzinfo=timezone.utc).timestamp(),
                         self.store.content_since('gmail:old-notice', tidy.fingerprint))
        later = datetime(2026, 12, 10, tzinfo=timezone.utc)
        self.assertEqual((['gmail:old-notice'], []), tidy.run(self.store, self.store.snapshot(), 30, now=later))

    def test_a_reworded_question_comes_back_and_counts_from_the_change(self):
        self.run_rule()
        self.store.import_cards([card(waiting_on='Neue Frage an dich.')])
        self.assertEqual(([], ['gmail:old-notice']), self.run_rule())
        # verified_at is still old, but the writer just asked something new: no flapping.
        self.assertEqual(([], []), self.run_rule())
        self.assertFalse(self.current()['archived'])
        later = datetime.fromtimestamp(max(self.store.parked()['gmail:old-notice']['at'], NOW.timestamp()) + 31 * 86400, timezone.utc)
        self.assertEqual((['gmail:old-notice'], []), tidy.run(self.store, self.store.snapshot(), 30, now=later))
        self.assertTrue(self.current()['archived'])

    def test_restore_keeps_it_open_until_the_writer_changes_it(self):
        self.run_rule()
        now = self.current()
        self.store.set_archived(now['id'], now['revision'], False)
        self.assertEqual('kept', self.store.parked()[now['id']]['state'])
        self.assertEqual(([], []), self.run_rule())
        self.assertFalse(self.current()['archived'])
        self.store.import_cards([card(next='Anderer Schritt.')])
        self.assertEqual(([], []), self.run_rule())  # it was open already
        self.assertEqual('returned', self.store.parked()[now['id']]['state'])
        self.assertFalse(self.current()['archived'])

    def test_a_manual_archive_is_never_lifted(self):
        now = self.current()
        self.store.set_archived(now['id'], now['revision'], True)
        self.assertEqual(([], []), self.run_rule())
        self.assertEqual({}, self.store.parked())
        # Parked first, then archived by hand: permanent too.
        self.store.set_archived(now['id'], now['revision'], False)
        self.run_rule()
        parked = self.current()
        self.store.set_archived(parked['id'], parked['revision'], True)
        self.assertEqual({}, self.store.parked())
        self.store.import_cards([card(verified_at='2026-11-22T08:00:00Z')])
        self.run_rule()
        self.assertTrue(self.current()['archived'])

    def test_cards_with_an_unreadable_source_are_left_alone(self):
        self.assertEqual(([], []), self.run_rule(skip={'gmail:old-notice'}))
        self.run_rule()
        self.store.import_cards([card(verified_at='2026-11-22T08:00:00Z')])
        self.assertEqual(([], []), self.run_rule(skip={'gmail:old-notice'}))
        self.assertTrue(self.current()['archived'])

    def test_a_card_that_changed_in_between_is_not_parked(self):
        stale = self.store.snapshot()
        self.import_at(SEPTEMBER, card(outcome='Neu'))
        self.assertEqual(([], []), tidy.run(self.store, stale, 30, now=NOW))
        self.assertFalse(self.current()['archived'])


class DuplicateTests(unittest.TestCase):
    def test_identical_requests_share_one_group_and_show_once(self):
        cards = [paperclip('a'), paperclip('b'), paperclip('c', title='Connect Anthropic', outcome='Connect Anthropic'),
                 paperclip('d', paperclip_questions=[{'id': 'q'}]), paperclip('e', status='Done')]
        groups = tidy.duplicate_groups(cards)
        self.assertEqual({cards[0]['id'], cards[1]['id']}, set(groups))
        self.assertEqual(1, len(set(groups.values())))
        for c in cards:
            c['attention_group'] = groups.get(c['id'])
        shown = Attention(cards, today=NOW.date()).attention_cards(cards)
        self.assertEqual([cards[0]['id'], cards[2]['id'], cards[3]['id']], [c['id'] for c in shown])

    def test_a_configured_group_or_another_text_is_kept(self):
        self.assertEqual({}, tidy.duplicate_groups([paperclip('a', attention_group='own'), paperclip('b')]))
        self.assertEqual({}, tidy.duplicate_groups([paperclip('a'), paperclip('b', outcome='Connect OpenAI for billing')]))


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        records = root / 'records'
        records.mkdir()
        for c in (card(), paperclip('11111111-1111-4111-8111-111111111111'), paperclip('22222222-2222-4222-8222-222222222222')):
            (records / (c['id'].replace(':', '_') + '.json')).write_text(json.dumps(c))
        self.records = records
        self.config = {'sources': [{'path': str(records), 'visibility': 'private'}]}
        self.root = root

    def tearDown(self):
        self.app.closed.set()
        self.app.instance_lock.close()
        self.tmp.cleanup()

    def test_off_without_config_and_on_with_stale_days(self):
        with patch('cuntrol.store.time.time', return_value=SEPTEMBER):
            self.app = App(self.config, self.root / 'state')
        self.assertIsNone(self.app.tidy_tick())
        self.assertFalse(any(c['archived'] for c in self.app.snapshot()['cards']))
        self.app.config['tidy'] = {'stale_days': 30}
        parked, returned = self.app.tidy_tick()
        self.assertEqual(['gmail:old-notice'], parked)
        self.assertIsNone(self.app.tidy_tick())  # not due again for ten minutes
        cards = {c['id']: c for c in self.app.snapshot()['cards']}
        self.assertTrue(cards['gmail:old-notice']['archived'])
        self.assertEqual('parked', cards['gmail:old-notice']['parked']['state'])
        groups = {c['attention_group'] for c in cards.values() if c['id'].startswith('paperclip-')}
        self.assertEqual(1, len(groups))
        self.assertTrue(next(iter(groups)).startswith('paperclip-same:'))

    def test_info_days_parks_plain_reports_from_the_config(self):
        for c in (report(verified_at='2026-11-01T08:00:00Z'),
                  report(id='notify-fresh-1', verified_at=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'))):
            (self.records / (c['id'] + '.json')).write_text(json.dumps(c))
        with patch('cuntrol.store.time.time', return_value=SEPTEMBER):
            self.app = App(self.config, self.root / 'state')
        self.app.config['tidy'] = {'stale_days': 3650}
        self.assertNotIn('notify-enchant-art-20261120-1', self.app.tidy_tick()[0])
        self.app.config['tidy'] = {'stale_days': 3650, 'info_days': 2}
        self.app._tidy_due = True
        parked, _ = self.app.tidy_tick()
        self.assertEqual(['notify-enchant-art-20261120-1'], parked)


if __name__ == '__main__':
    unittest.main()
