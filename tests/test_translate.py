import json
import tempfile
import unittest
from pathlib import Path

from cuntrol import translate as T


class TranslatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / 'translations.json'
        self.t = T.Translator(self.cache, model=Path(self.tmp.name) / 'none', python=Path(self.tmp.name) / 'none')
        self.t.available = lambda: True
        self.asked = []
        self.t._ask = lambda inputs: self.asked.append(list(inputs)) or ['<' + s + '>' for s in inputs]

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_german_goes_to_the_model_once_and_lines_stay(self):
        texts = ['Braucht dich', 'Needs you', '843,73 EUR', 'Erste Zeile.\nZweite Zeile ist offen.', 'Braucht dich']
        out = self.t.translate(texts)
        self.assertEqual(['<Braucht dich>', 'Needs you', '843,73 EUR', '<Erste Zeile.>\n<Zweite Zeile ist offen.>', '<Braucht dich>'], out)
        self.assertEqual([['Braucht dich', 'Erste Zeile.', 'Zweite Zeile ist offen.']], self.asked)
        self.assertEqual(['<Braucht dich>'], self.t.translate(['Braucht dich']))
        self.assertEqual(1, len(self.asked))  # from the cache
        again = T.Translator(self.cache)
        self.assertIn('<Braucht dich>', json.loads(self.cache.read_text()).values())
        self.assertEqual(again.cache, self.t.cache)

    def test_long_text_is_cut_into_model_sized_pieces(self):
        text = ('Das ist ein Satz mit einigen Wörtern, der weitergeht. ' * 30).strip()
        self.t.translate([text])
        self.assertTrue(all(len(s) <= T.SEGMENT for s in self.asked[0]))
        self.assertGreater(len(self.asked[0]), 1)

    def test_model_failure_leaves_text_unchanged_and_bad_input_is_refused(self):
        def broken(inputs):
            raise OSError('kaputt')
        self.t._ask = broken
        self.assertEqual(['Braucht dich'], self.t.translate(['Braucht dich']))
        self.assertEqual({}, self.t.cache)
        with self.assertRaises(ValueError):
            self.t.translate('Braucht dich')
        with self.assertRaises(ValueError):
            self.t.translate(['x'] * (T.MAX_TEXTS + 1))

    def test_addresses_links_and_paths_pass_as_placeholders_and_come_back(self):
        text = 'Als Antwort an a.b@questax.com senden? Siehe https://cuntrol.lol/inbox/ und /home/veit/x.py'
        self.t._ask = lambda inputs: self.asked.append(list(inputs)) or [s.replace('Als Antwort an', 'Reply to') for s in inputs]
        [out] = self.t.translate([text])
        self.assertNotIn('questax', self.asked[0][0])
        self.assertEqual('Reply to a.b@questax.com senden? Siehe https://cuntrol.lol/inbox/ und /home/veit/x.py', out)
        self.t._ask = lambda inputs: ['Reply lost it' for s in inputs]  # a placeholder gone: the German stays
        self.assertEqual(['Als Antwort an c@d.de'], self.t.translate(['Als Antwort an c@d.de']))

    def test_plain_german_without_umlauts_is_recognised_and_english_is_not(self):
        for text in ['Erster Satz. Zweiter Satz.', 'Rechnung bezahlen', 'Bestellung angekommen']:
            self.assertTrue(T.german(text), text)
        for text in ['Needs you', 'Young people', 'Delivery failed', 'Codex usage', 'Talos-Cluster']:
            self.assertFalse(T.german(text), text)

    def test_missing_names_what_the_install_script_sets_up(self):
        t = T.Translator(self.cache, model=Path(self.tmp.name) / 'm', python=Path(self.tmp.name) / 'py')
        self.assertFalse(t.available())
        self.assertEqual(4, len(t.missing()))
        (Path(self.tmp.name) / 'm').mkdir()
        for name in ('model.bin', 'source.spm', 'target.spm', '../py'):
            (Path(self.tmp.name) / 'm' / name).write_text('x')
        self.assertTrue(t.available())


if __name__ == '__main__':
    unittest.main()
