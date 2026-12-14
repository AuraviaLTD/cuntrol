import json
import subprocess
import sys
import tempfile
import time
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

    def test_stuck_worker_is_killed_and_texts_come_back_later(self):
        stuck = subprocess.Popen([sys.executable, '-c', 'import sys, time; sys.stdin.readline(); time.sleep(60)'],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        t = T.Translator(self.cache, model=Path(self.tmp.name) / 'none', python=Path(self.tmp.name) / 'none')
        t.proc = stuck
        started = time.monotonic()
        with self.assertRaises(T.Busy):
            t._ask(['Braucht dich'], timeout=0.3)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNotNone(stuck.poll())  # killed, not left running
        self.assertIsNone(t.proc)

    def test_busy_model_answers_null_without_caching_and_rests(self):
        t = self.t
        def busy(inputs):
            raise T.Busy()
        t._ask = busy
        self.assertEqual([None, 'Needs you'], t.translate(['Braucht dich', 'Needs you']))
        self.assertEqual({}, t.cache)
        t._ask = lambda inputs: ['<' + s + '>' for s in inputs]
        self.assertEqual([None], t.translate(['Braucht dich']))  # resting after a killed worker
        t.resting_until = 0
        self.assertEqual(['<Braucht dich>'], t.translate(['Braucht dich']))

    def test_request_does_not_queue_behind_a_running_translation(self):
        self.t.lock.acquire()
        old, T.LOCK_WAIT = T.LOCK_WAIT, 0.1
        try:
            self.assertEqual([None, '<cached>'], (self.t.cache.update({T._key('Offen'): '<cached>'}), self.t.translate(['Braucht dich', 'Offen']))[1])
        finally:
            T.LOCK_WAIT = old
            self.t.lock.release()
        self.assertEqual([], self.asked)


if __name__ == '__main__':
    unittest.main()
