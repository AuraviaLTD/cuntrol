"""Per-device sessions and revocation for the owner and members (cuntrol/devices.py)."""
import json
import os
import unittest

from cuntrol.users import create_invite, main as users_main
from test_areas_members import MemberHTTPTests, urlpath


class DeviceTests(MemberHTTPTests):
    def snap(self, cookie):
        status, body, _, _ = self.raw('GET', '/api/snapshot', cookie=cookie)
        return status, (json.loads(body) if status == 200 else body)

    def devices(self, cookie):
        status, body, _, _ = self.raw('GET', '/api/devices', cookie=cookie)
        self.assertEqual(200, status, body)
        return json.loads(body)

    def post(self, path, body, cookie):
        csrf = self.snap(cookie)[1]['csrf']
        status, text, _, set_cookie = self.raw('POST', path, body, cookie=cookie, csrf=csrf)
        return status, json.loads(text), set_cookie

    def test_every_sign_in_is_its_own_device_and_one_can_be_revoked(self):
        phone, laptop = self.owner(), self.owner()
        self.assertNotEqual(phone, laptop)
        self.assertNotIn(self.app.session, phone + laptop)
        listing = self.devices(laptop)['devices']
        self.assertEqual(2, len(listing))
        self.assertTrue(listing[0]['current'])
        phone_id = next(d['id'] for d in listing if not d['current'])
        status, _, _ = self.post('/api/devices/revoke', {'id': phone_id}, laptop)
        self.assertEqual(200, status)
        self.assertEqual(401, self.snap(phone)[0])
        self.assertEqual(200, self.snap(laptop)[0])

    def test_member_device_revoked_by_owner_and_member_sees_only_his_own(self):
        owner, luka = self.owner(), self.luka()
        mine = self.devices(luka)
        self.assertEqual(['luka'], [d['user'] for d in mine['devices']])
        self.assertEqual([], mine['members'])
        everyone = self.devices(owner)
        self.assertEqual({'owner', 'luka'}, {d['user'] for d in everyone['devices']})
        owner_id = next(d['id'] for d in everyone['devices'] if d['user'] == 'owner')
        # A member cannot touch the owner's devices, nor end the shared sessions or another member.
        self.assertEqual(404, self.post('/api/devices/revoke', {'id': owner_id}, luka)[0])
        self.assertEqual(403, self.post('/api/devices/end-legacy', {}, luka)[0])
        self.assertEqual(403, self.post('/api/devices/revoke-member', {'user': 'luka'}, luka)[0])
        luka_id = next(d['id'] for d in everyone['devices'] if d['user'] == 'luka')
        self.assertEqual(200, self.post('/api/devices/revoke', {'id': luka_id}, owner)[0])
        self.assertEqual(401, self.snap(luka)[0])

    def test_revoking_a_member_ends_all_his_devices_key_and_invites(self):
        owner = self.owner()
        first, second = self.luka(), self.luka()
        token = self.app.members.secrets['luka']['token']
        open_invite = create_invite(self.state, 'luka', self.origin)
        status, body, _ = self.post('/api/devices/revoke-member', {'user': 'luka'}, owner)
        self.assertEqual(200, status)
        self.assertEqual(2, body['revoked']['devices'])
        for cookie in (first, second):
            self.assertEqual(401, self.snap(cookie)[0])
        self.assertEqual(401, self.raw('POST', '/api/session', {'token': token})[0])
        self.assertEqual(403, self.raw('GET', urlpath(open_invite))[0])
        self.assertEqual(200, self.snap(owner)[0])
        # A new invite lets him in again.
        self.luka()

    def test_logout_signs_out_this_device_only(self):
        a, b = self.owner(), self.owner()
        status, _, cleared = self.post('/api/logout', {}, a)
        self.assertEqual(200, status)
        self.assertIn('Max-Age=0', cleared)
        self.assertEqual(401, self.snap(a)[0])
        self.assertEqual(200, self.snap(b)[0])

    def test_shared_session_from_before_still_works_moves_to_a_device_and_can_be_ended(self):
        legacy = f'cuntrol={self.app.session}'
        status, _, _, renewed = self.raw('GET', '/api/snapshot', cookie=legacy)
        self.assertEqual(200, status)
        moved = renewed.split(';')[0]
        self.assertNotEqual(legacy, moved)
        listing = self.devices(moved)
        self.assertEqual('übernommen', listing['devices'][0]['via'])
        self.assertIn('owner', listing['legacy'])
        other_legacy = f'cuntrol={self.app.session}'
        luka_legacy = f'cuntrol={self.app.members.session("luka")}'
        self.assertEqual(200, self.snap(luka_legacy)[0])
        status, _, _ = self.post('/api/devices/end-legacy', {}, moved)
        self.assertEqual(200, status)
        self.assertEqual(401, self.snap(other_legacy)[0])
        self.assertEqual(401, self.snap(luka_legacy)[0])
        self.assertEqual(200, self.snap(moved)[0])
        self.assertEqual(self.app.session, (self.state / 'session-key').read_text())

    def test_android_sync_with_shared_session_gets_its_own_device(self):
        status, _, _, renewed = self.raw('GET', '/app/api/sync', cookie=f'cuntrol={self.app.session}')
        self.assertEqual(200, status)
        self.assertTrue(renewed and renewed.startswith('cuntrol='))
        self.assertEqual(200, self.snap(renewed.split(';')[0])[0])

    def test_lanes_accept_owner_devices_but_not_members(self):
        owner, luka = self.owner(), self.luka()
        self.assertTrue(self.app.owner_session_ok(owner.split('=', 1)[1]))
        self.assertTrue(self.app.owner_session_ok(self.app.session))
        self.assertFalse(self.app.owner_session_ok(luka.split('=', 1)[1]))
        self.assertFalse(self.app.owner_session_ok('nope'))

    def test_revoked_device_stops_its_push_registration(self):
        luka = self.luka()
        device = self.devices(luka)['devices'][0]['id']
        push = self.app.app_api.push
        push.data['devices'] = [{'token': 'a', 'at': 1, 'user': 'luka', 'session': device},
                                {'token': 'b', 'at': 1, 'session': 'other'}]
        self.assertEqual(200, self.post('/api/devices/revoke', {'id': device}, luka)[0])
        self.assertEqual(['b'], [d['token'] for d in push.data['devices']])

    def test_same_browser_signing_in_again_keeps_its_device(self):
        cookie = self.owner()
        status, _, _, again = self.raw('POST', '/api/session', {'token': self.app.token}, cookie=cookie)
        self.assertEqual(200, status)
        self.assertEqual(cookie, again.split(';')[0])
        self.assertEqual(1, len(self.devices(cookie)['devices']))

    def test_rename_and_device_file_is_private(self):
        cookie = self.owner()
        device = self.devices(cookie)['devices'][0]['id']
        status, body, _ = self.post('/api/devices/rename', {'id': device, 'label': '  Pixel   8 '}, cookie)
        self.assertEqual('Pixel 8', body['devices'][0]['label'])
        self.assertEqual(0o600, os.stat(self.state / 'devices.json').st_mode & 0o777)
        self.assertNotIn(cookie.split('=', 1)[1], (self.state / 'devices.json').read_text())

    def test_command_line_revoke_takes_effect_without_restart(self):
        luka = self.luka()
        config = self.root / 'config.json'
        config.write_text(json.dumps(self.config))
        users_main(['revoke', 'luka', '--state', str(self.state), '--config', str(config)])
        self.assertEqual(401, self.snap(luka)[0])


if __name__ == '__main__':
    unittest.main()
