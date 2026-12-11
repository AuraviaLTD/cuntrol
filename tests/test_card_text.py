import unittest

from cuntrol import card_text


class CardTextTests(unittest.TestCase):
    def test_a_cut_title_becomes_the_question_and_the_full_text_stays(self):
        full = ('Die Kundin von #6893 wartet seit dem 24.11. auf das zugesagte Rock-Kabel. Soll es bei Amazon direkt an sie '
                'bestellt werden, rund 4 €, höchstens 12 €, mit der Firmenkarte? Empfehlung: ja. ' + 'x' * 120)
        card = card_text.present({'id': 'notify-x', 'title': full[:199] + '…', 'outcome': full})
        self.assertEqual(card['title'], 'Soll es bei Amazon direkt an sie bestellt werden, rund 4 €, höchstens 12 €, mit der Firmenkarte?')
        self.assertTrue(card['outcome'].startswith('Die Kundin von #6893'))

    def test_a_title_that_flattens_a_multi_line_text_leaves_the_breaks_to_the_text(self):
        card = card_text.present({'id': 'notify-x', 'title': 'Line 1 Line 2', 'outcome': 'Line 1\n\nLine 2'})
        self.assertEqual(card['title'], 'Line 1')
        self.assertEqual(card['outcome'], 'Line 1\n\nLine 2')
        # One line, or a title of its own: unchanged.
        self.assertEqual(card_text.present({'id': 'n', 'title': 'Erledigt.', 'outcome': 'Erledigt.'})['title'], 'Erledigt.')
        own = card_text.present({'id': 'n', 'title': 'Freigabe?', 'outcome': 'A\n\nB'})
        self.assertEqual((own['title'], own['outcome']), ('Freigabe?', 'A\n\nB'))

    def test_machine_residue_goes_and_numbers_that_matter_stay(self):
        text = ('PR 409 gemergt und deployt (45c4b61), live geprüft. Rückweg: main a844164a0. '
                'Fall C2088, #6508, 295,00 €, angelegt 2026-12-07T15:05:05Z; chat=local_3680b0d4-70c7-4baa-8c9d-97533307e982')
        out = card_text.clean(text)
        for gone in ('45c4b61', 'a844164a0', 'Rückweg', 'local_', 'chat=', 'T15:05'):
            self.assertNotIn(gone, out)
        for kept in ('PR 409', 'C2088', '#6508', '295,00 €', '7.12.2026 15:05'):
            self.assertIn(kept, out)

    def test_abbreviations_do_not_end_a_sentence(self):
        self.assertEqual(card_text.split_sentences('Kamerafahrt inkl. Musik, ca. 1 h am 8.12. 18:50. Danach Test.'),
                         ['Kamerafahrt inkl. Musik, ca. 1 h am 8.12. 18:50.', 'Danach Test.'])

    def test_old_paperclip_hints_are_rewritten(self):
        self.assertEqual(card_text.clean('Nichts zu tun: Sellbird antwortet selbst (mit Reviewer), der Deal steht in Paperclip. '
                                         'Gmail nur, wenn du selbst eingreifen willst.'),
                         'Nichts zu tun: Sellbird antwortet selbst (mit Reviewer). Gmail nur, wenn du selbst eingreifen willst.')

    def test_reader_hints_no_longer_send_the_owner_to_paperclip(self):
        clean = card_text.clean
        self.assertEqual(clean('Aufgabe und aktuellen Stand in Paperclip öffnen.'), '')
        self.assertEqual(clean('Entscheidung in Paperclip öffnen und dort eine Option wählen.'), 'Hier eine Option wählen.')
        self.assertEqual(clean('Option wählen; ein Text dazu geht als Angabe an Paperclip.'),
                         'Option wählen; ein Text dazu geht als Angabe mit.')
        self.assertEqual(clean('Deine Entscheidung im nativen Paperclip-Dialog.'), 'Deine Entscheidung.')
        self.assertEqual(clean('Paperclip'), 'Agent')
        self.assertEqual(clean('Paperclip-Aufgabe AUR-12: blockiert.'), 'Aufgabe AUR-12: blockiert.')
        self.assertEqual(clean('AUR-863: Paperclip meldet laufende Bearbeitung.'), 'AUR-863: Der Agent meldet laufende Bearbeitung.')
        self.assertEqual(clean('Nächste automatische Prüfung laut Paperclip: 12.12.2026.'), 'Nächste automatische Prüfung: 12.12.2026.')
        card = card_text.present({'id': 'paperclip-issue-x', 'project': 'Paperclip', 'title': 'T', 'outcome': 'O'})
        self.assertEqual(card['project'], 'Agenten')
        self.assertEqual(card_text.present({'id': 'notify-x', 'project': 'Paperclip', 'title': 'T', 'outcome': 'O'})['project'], 'Paperclip')

    def test_the_chat_of_a_notify_card(self):
        card = {'id': 'notify-a', 'evidence': 'Quelle: cuntrol notify; chat=local_3680b0d4-70c7-4baa-8c9d-97533307e982'}
        self.assertEqual(card_text.notify_chat(card), 'local_3680b0d4-70c7-4baa-8c9d-97533307e982')
        self.assertIsNone(card_text.notify_chat(dict(card, id='gmail:x')))


if __name__ == '__main__':
    unittest.main()
