import json
import tempfile
import unittest
from pathlib import Path

from cuntrol import webpush


@unittest.skipUnless(webpush.AVAILABLE, 'cryptography is not installed')
class WebPushTests(unittest.TestCase):
    def test_rfc8291_worked_example(self):
        # RFC 8291, Appendix A and Section 5 (fixed salt and sender key).
        body = webpush.encrypt(
            webpush.unb64u('V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24'),
            'BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4',
            'BTBZMqHH6r4Tts7J_aSIgg',
            salt=webpush.unb64u('DGv6ra1nlYgDCS1FRnbzlw'),
            private_key=webpush.private_key_from_raw(webpush.unb64u('yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw')))
        self.assertEqual(webpush.b64u(body),
                         'DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6Tlz'
                         'AC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN')

    def test_vapid_header_signs_for_the_push_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / 'vapid.pem'
            vapid = webpush.Vapid(key_file, 'https://example.org')
            self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
            header = vapid.header('https://fcm.googleapis.com/fcm/send/abc', now=1000)
            token = header.split('t=')[1].split(',')[0]
            claims = json.loads(webpush.unb64u(token.split('.')[1]))
            self.assertEqual(claims, {'aud': 'https://fcm.googleapis.com', 'exp': 1000 + 12 * 3600, 'sub': 'https://example.org'})
            self.assertEqual(webpush.Vapid(key_file, 'https://example.org').public_key, vapid.public_key)

    def test_only_known_push_services_are_called(self):
        self.assertTrue(webpush.allowed_endpoint('https://fcm.googleapis.com/fcm/send/x'))
        self.assertTrue(webpush.allowed_endpoint('https://wns2-par02p.notify.windows.com/w/?token=x'))
        for bad in ('http://fcm.googleapis.com/x', 'https://fcm.googleapis.com.evil.test/x', 'https://127.0.0.1/x',
                    'https://user:pw@fcm.googleapis.com/x', 'https://fcm.googleapis.com:8443/x'):
            self.assertFalse(webpush.allowed_endpoint(bad), bad)


if __name__ == '__main__':
    unittest.main()
