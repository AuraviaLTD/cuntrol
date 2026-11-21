"""Transport failures are retryable only while their effects are proven absent."""
import contextlib
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from cuntrol.telegram_runtime import (BotAPI, BotError, GroupRuntime, READ_METHODS,
                                      WRITE_METHODS, report_bot_error)
from cuntrol.telegram_broker import EnchantBroker
from tests import test_telegram_runtime as base
from tests import test_telegram_broker as broker_tests


class APITransportTests(unittest.TestCase):
    def setUp(self):
        # No real token/config is read and no network is contacted.
        self.api = BotAPI.__new__(BotAPI)
        self.api.token = 'seeded-private-token'

    @staticmethod
    def response(body):
        return io.BytesIO(json.dumps(body).encode())

    def test_read_retries_are_bounded_and_recover(self):
        for failure in (TimeoutError('seeded-private-url'),
                        urllib.error.URLError('seeded-private-url'),
                        urllib.error.HTTPError('seeded-private-url', 502, 'private-body', {}, None)):
            with self.subTest(failure=type(failure).__name__), \
                 patch('urllib.request.urlopen', side_effect=[failure, self.response({'ok': True, 'result': 'safe'})]) as opened, \
                 patch('cuntrol.telegram_runtime.time.sleep') as sleep, \
                 contextlib.redirect_stderr(io.StringIO()) as diagnostics:
                self.assertEqual('safe', self.api.call('getChat', {'private-param': 'secret'}))
                self.assertEqual(2, opened.call_count)
                sleep.assert_called_once_with(.5)
                self.assertNotIn('seeded-private', diagnostics.getvalue())
                self.assertNotIn('private-param', diagnostics.getvalue())

    def test_exhausted_read_has_static_metadata_and_three_attempts(self):
        with patch('urllib.request.urlopen', side_effect=TimeoutError('private-canary')) as opened, \
             patch('cuntrol.telegram_runtime.time.sleep') as sleep, \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(BotError) as caught:
                self.api.call('getMe')
        self.assertEqual(3, opened.call_count)
        self.assertEqual([(.5,), (1.,)], [c.args for c in sleep.call_args_list])
        self.assertTrue(caught.exception.transient_read)
        self.assertEqual(('getMe', 0, 'timeout'),
                         (caught.exception.method, caught.exception.code, caught.exception.category))
        self.assertNotIn('private-canary', str(caught.exception))

    def test_every_registered_mutation_has_exactly_one_attempt(self):
        for method in WRITE_METHODS - {'sendDocument'}:
            with self.subTest(method=method), \
                 patch('urllib.request.urlopen', side_effect=TimeoutError('ambiguous')) as opened, \
                 patch('cuntrol.telegram_runtime.time.sleep') as sleep:
                with self.assertRaises(BotError) as caught:
                    self.api.call(method, {'text': 'private-message'})
                self.assertEqual(1, opened.call_count)
                sleep.assert_not_called()
                self.assertFalse(caught.exception.transient_read)

    def test_document_send_has_one_attempt_even_on_timeout(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fixture.txt'
            path.write_text('safe fixture')
            with patch('urllib.request.urlopen', side_effect=TimeoutError('ambiguous')) as opened, \
                 patch('cuntrol.telegram_runtime.time.sleep') as sleep:
                with self.assertRaises(BotError):
                    self.api.send_file({'chat_id': -100}, path)
                self.assertEqual(1, opened.call_count)
                sleep.assert_not_called()

    def test_permanent_read_failures_never_retry(self):
        for code in (400, 401, 403, 409, 429):
            with self.subTest(code=code), \
                 patch('urllib.request.urlopen', return_value=self.response({'ok': False, 'error_code': code})) as opened, \
                 patch('cuntrol.telegram_runtime.time.sleep') as sleep:
                with self.assertRaises(BotError) as caught:
                    self.api.call('getChat')
                self.assertEqual(code, caught.exception.code)
                self.assertEqual(1, opened.call_count)
                sleep.assert_not_called()

    def test_malformed_json_is_a_transport_response_error_not_configuration(self):
        with patch('urllib.request.urlopen', side_effect=lambda *a, **k: io.BytesIO(b'private malformed body')) as opened, \
             patch('cuntrol.telegram_runtime.time.sleep'), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(BotError) as caught:
                self.api.call('getMe')
        self.assertEqual('response', caught.exception.category)
        self.assertEqual(3, opened.call_count)
        with patch('urllib.request.urlopen', return_value=io.BytesIO(b'bad')) as opened:
            with self.assertRaises(BotError):
                self.api.call('sendMessage')
        self.assertEqual(1, opened.call_count)

    def test_download_retries_only_transient_reads(self):
        opener = unittest.mock.Mock()
        opener.open.side_effect = [TimeoutError('private-url'), io.BytesIO(b'valid')]
        with patch.object(self.api, 'call', return_value={'file_path': 'photos/file.jpg'}), \
             patch('urllib.request.build_opener', return_value=opener), \
             patch('cuntrol.telegram_runtime.time.sleep') as sleep, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(b'valid', self.api.download_file('private-id', 10))
        self.assertEqual(2, opener.open.call_count)
        sleep.assert_called_once_with(.5)
        opener.open.side_effect = urllib.error.HTTPError('private-url', 403, 'private', {}, None)
        opener.open.reset_mock()
        with patch.object(self.api, 'call', return_value={'file_path': 'photos/file.jpg'}), \
             patch('urllib.request.build_opener', return_value=opener):
            with self.assertRaises(BotError) as caught:
                self.api.download_file('private-id', 10)
        self.assertEqual(403, caught.exception.code)
        self.assertEqual(1, opener.open.call_count)

    def test_diagnostics_are_allowlisted_even_with_untrusted_metadata(self):
        with contextlib.redirect_stderr(io.StringIO()) as output:
            report_bot_error(BotError('private-body', 'private-url', 'private-token'), 'private-param')
        self.assertEqual('Cuntrol Telegram method=unknown code=0 category=api phase=api_call\n', output.getvalue())
        self.assertFalse(BotError(0).transient_read)  # Unproven legacy error is never replayed.
        self.assertFalse(READ_METHODS & WRITE_METHODS)


class PreflightRetentionTests(unittest.TestCase):
    setUp = base.RuntimeTests.setUp
    tearDown = base.RuntimeTests.tearDown
    activate = base.RuntimeTests.activate
    message = base.RuntimeTests.message

    def saas(self):
        self.transport = broker_tests.OwnerTransport()
        self.runtime.broker = EnchantBroker(self.transport)
        saved = self.store.save(base.policy(capabilities={key: True for key in broker_tests.ENCHANT_SAAS_CAPABILITIES}))
        self.activate(saved)
        return saved

    def job(self):
        with broker_tests.database(self.runtime) as db:
            return dict(db.execute('SELECT * FROM cuntrol_telegram_jobs ORDER BY update_id LIMIT 1').fetchone())

    def due(self):
        with broker_tests.database(self.runtime) as db:
            db.execute('UPDATE cuntrol_telegram_jobs SET retry_at=0')

    def restart(self):
        broker = self.runtime.broker
        self.runtime = GroupRuntime(self.store, self.state, 'cuntrol_bot', 300, 100,
                                    runner=lambda *args: self.fail('No local runner should execute'), broker=broker)
        self.runtime.recover_worker()

    def test_preclaim_failure_preserves_queue_with_backoff_then_single_dispatch(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        before = self.job()
        with patch.object(self.runtime, '_revalidate', side_effect=BotError(502, 'getChat', 'http')), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(self.runtime.worker_once(self.api))
        after = self.job()
        self.assertEqual(('queued', before['request'], 1), (after['state'], after['request'], after['retry_count']))
        self.assertGreaterEqual(after['retry_at'] - before['created'], 30)
        self.assertFalse(any(m == 'POST' for m, *_ in self.transport.calls))
        self.assertFalse(self.runtime.worker_once(self.api))
        self.restart(); self.due()
        self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual(1, sum(m == 'POST' for m, *_ in self.transport.calls))

    def test_authorization_outage_creates_no_requested_action_and_survives_restart(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        with patch.object(self.runtime, '_revalidate', side_effect=[True, BotError(0, 'getChatMember', 'network')]), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual('queued', self.job()['state'])
        self.assertTrue(self.job()['request'])
        with broker_tests.database(self.runtime) as db:
            self.assertEqual(0, db.execute('SELECT count(*) FROM cuntrol_telegram_actions').fetchone()[0])
        self.restart(); self.due()
        self.runtime.worker_once(self.api)
        self.assertEqual(1, sum(m == 'POST' for m, *_ in self.transport.calls))
        self.assertEqual('completed', self.job()['state'])

    def test_media_outage_preserves_descriptor_and_dispatches_once_after_restart(self):
        self.saas()
        message = self.message(text='@cuntrol_bot Please inspect this picture')
        content = b'\x89PNG\r\n\x1a\n'
        message['message']['document'] = dict(file_id='private-media', file_size=len(content), mime_type='image/png')
        self.runtime.receive(self.api, message)
        before = self.job()
        self.api.download_file = unittest.mock.Mock(side_effect=BotError(502, 'downloadFile', 'http'))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertTrue(self.runtime.worker_once(self.api))
        self.assertEqual(('queued', before['request'], before['media']),
                         (self.job()['state'], self.job()['request'], self.job()['media']))
        self.assertFalse(any(m == 'POST' for m, *_ in self.transport.calls))
        self.restart(); self.due()
        self.api.download_file = lambda *args: content
        with patch('cuntrol.telegram_conversation.MEDIA_ROOT', self.state / 'telegram-media'):
            self.runtime.worker_once(self.api)
        self.assertEqual(1, sum(m == 'POST' for m, *_ in self.transport.calls))
        self.assertEqual('completed', self.job()['state'])

    def test_revoked_binding_after_backoff_never_dispatches(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        with patch.object(self.runtime, '_revalidate', side_effect=BotError(0, 'getChat', 'timeout')), \
             contextlib.redirect_stderr(io.StringIO()):
            self.runtime.worker_once(self.api)
        self.restart(); self.due()
        self.api.members.remove(200)
        self.runtime.worker_once(self.api)
        self.assertEqual('held', self.job()['state'])
        self.assertFalse(any(m == 'POST' for m, *_ in self.transport.calls))

    def test_permanent_authorization_failure_is_not_requeued(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        with patch.object(self.runtime, '_revalidate', side_effect=[True, BotError(403, 'getChatMember', 'api')]):
            self.runtime.worker_once(self.api)
        self.assertEqual(('held', '', 0),
                         (self.job()['state'], self.job()['request'], self.job()['retry_count']))
        self.assertFalse(any(m == 'POST' for m, *_ in self.transport.calls))

    def test_provider_failure_is_never_wrapped_as_preflight_retry(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        with patch.object(self.runtime.broker, 'submit', side_effect=BotError(502, 'getChat', 'http')) as submitted:
            self.runtime.worker_once(self.api)
        self.assertEqual('completed', self.job()['state'])
        self.assertEqual(0, self.job()['retry_count'])
        with broker_tests.database(self.runtime) as db:
            self.assertEqual('unknown', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])
        self.restart()
        self.assertFalse(self.runtime.worker_once(self.api))
        self.assertEqual(1, submitted.call_count)

    def test_revision_change_during_authorization_never_dispatches(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        original = self.runtime._revalidate
        count = 0
        def changed(api, group):
            nonlocal count
            count += 1
            valid = original(api, group)
            if count == 2:
                self.store.hold_binding(group['id'], group['revision'], 'test revocation')
            return valid
        with patch.object(self.runtime, '_revalidate', side_effect=changed):
            self.runtime.worker_once(self.api)
        self.assertFalse(any(m == 'POST' for m, *_ in self.transport.calls))
        self.assertEqual('held', self.job()['state'])

    def assert_registered_action_stops(self, mutation):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        before_job = self.job()
        before_group = self.store.get(before_job['group_id'])
        # Simulate a concurrent action-only revocation at the durable registration
        # boundary, leaving the selected job and live group unchanged.
        with broker_tests.database(self.runtime) as db:
            db.execute('CREATE TRIGGER alter_registered_action AFTER INSERT ON cuntrol_telegram_actions '
                       'BEGIN ' + mutation + '; END')
        with patch.object(self.runtime.broker, 'submit', wraps=self.runtime.broker.submit) as submit:
            self.runtime.worker_once(self.api)
        submit.assert_not_called()
        self.assertFalse(any(m == 'POST' for m, *_ in self.transport.calls))
        self.assertEqual(before_group, self.store.get(before_job['group_id']))
        self.assertEqual(('held', 'revoked', before_job['revision']),
                         (self.job()['state'], self.job()['outcome'], self.job()['revision']))

    def test_removed_action_after_registration_never_dispatches(self):
        self.assert_registered_action_stops('DELETE FROM cuntrol_telegram_actions WHERE id=NEW.id')
        with broker_tests.database(self.runtime) as db:
            self.assertEqual(0, db.execute('SELECT count(*) FROM cuntrol_telegram_actions').fetchone()[0])

    def test_held_action_after_registration_never_dispatches(self):
        self.assert_registered_action_stops("UPDATE cuntrol_telegram_actions SET state='held' WHERE id=NEW.id")
        with broker_tests.database(self.runtime) as db:
            self.assertEqual('held', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])

    def test_unknown_action_after_registration_never_dispatches(self):
        self.assert_registered_action_stops("UPDATE cuntrol_telegram_actions SET state='unknown' WHERE id=NEW.id")
        with broker_tests.database(self.runtime) as db:
            self.assertEqual('unknown', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])

    def test_changed_action_revision_after_registration_never_dispatches(self):
        self.assert_registered_action_stops('UPDATE cuntrol_telegram_actions SET revision=revision+1 WHERE id=NEW.id')
        with broker_tests.database(self.runtime) as db:
            self.assertEqual('held', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])

    def test_interrupted_dispatching_submission_reconciles_without_replay(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        original = self.runtime.broker.submit
        observed = []
        def interrupted(identifier, action):
            with broker_tests.database(self.runtime) as db:
                row = db.execute('SELECT * FROM cuntrol_telegram_actions WHERE id=?', (identifier,)).fetchone()
                observed.append(row['state'])
                self.assertEqual('dispatching', row['state'])
            original(identifier, action)  # Provider accepted; its local receipt is lost.
            raise KeyboardInterrupt('simulated process interruption')
        with patch.object(self.runtime.broker, 'submit', side_effect=interrupted), \
             self.assertRaises(KeyboardInterrupt):
            self.runtime.worker_once(self.api)
        self.assertEqual(['dispatching'], observed)
        with broker_tests.database(self.runtime) as db:
            self.assertEqual('dispatching', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])
        self.restart()
        with broker_tests.database(self.runtime) as db:
            self.assertEqual('unknown', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])
        self.assertTrue(self.runtime.poll_actions(self.api))
        self.assertFalse(self.runtime.worker_once(self.api))
        self.assertEqual(1, sum(m == 'POST' for m, *_ in self.transport.calls))
        with broker_tests.database(self.runtime) as db:
            self.assertEqual('accepted', db.execute('SELECT state FROM cuntrol_telegram_actions').fetchone()[0])

    def test_backoff_caps_and_keeps_group_order(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        self.runtime.receive(self.api, self.message(update=3, text='@cuntrol_bot /deploy api ' + broker_tests.SHA))
        for attempt in range(1, 8):
            self.due()
            with patch('cuntrol.telegram_runtime.time.time', return_value=1_900_000_000), \
                 patch.object(self.runtime, '_revalidate', side_effect=BotError(502, 'getChat', 'http')), \
                 contextlib.redirect_stderr(io.StringIO()):
                self.runtime.worker_once(self.api)
            self.assertEqual(min(300, 30 * 2 ** min(attempt - 1, 4)), self.job()['retry_at'] - 1_900_000_000)
        self.runtime.worker_once(self.api)
        self.assertFalse(any(m == 'POST' for m, *_ in self.transport.calls))
        with broker_tests.database(self.runtime) as db:
            self.assertEqual([7, 0], [r[0] for r in db.execute('SELECT retry_count FROM cuntrol_telegram_jobs ORDER BY update_id')])

    def test_action_poll_outage_keeps_unknown_receipt_only(self):
        self.saas()
        self.transport.ambiguous = True
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /deploy web ' + broker_tests.SHA))
        self.runtime.worker_once(self.api)
        with broker_tests.database(self.runtime) as db:
            before = dict(db.execute('SELECT * FROM cuntrol_telegram_actions').fetchone())
        with patch.object(self.runtime, '_revalidate', side_effect=BotError(502, 'getChat', 'http')), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(self.runtime.poll_actions(self.api))
        with broker_tests.database(self.runtime) as db:
            row = dict(db.execute('SELECT * FROM cuntrol_telegram_actions').fetchone())
            self.assertEqual((before['state'], before['action'], before['issue_id']),
                             (row['state'], row['action'], row['issue_id']))
            db.execute('UPDATE cuntrol_telegram_actions SET checked=0')
        self.restart()
        self.runtime.poll_actions(self.api)
        self.assertEqual(1, sum(m == 'POST' for m, *_ in self.transport.calls))

    def test_outbox_preclaim_outage_keeps_payload_and_send_is_not_repeated(self):
        self.saas()
        self.runtime.receive(self.api, self.message(text='@cuntrol_bot /hilfe'))
        self.runtime.worker_once(self.api)
        with patch.object(self.runtime, '_revalidate', side_effect=BotError(0, 'getChat', 'network')), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(self.runtime.deliver_once(self.api))
        with broker_tests.database(self.runtime) as db:
            self.assertEqual('queued', db.execute('SELECT state FROM cuntrol_telegram_outbox').fetchone()[0])
        original = self.api.call
        def ambiguous(method, params=None, **kwargs):
            result = original(method, params, **kwargs)
            if method == 'sendMessage':
                raise BotError(0, 'sendMessage', 'timeout')
            return result
        self.api.call = ambiguous
        self.assertFalse(self.runtime.deliver_once(self.api))
        self.runtime.recover()
        self.assertFalse(self.runtime.deliver_once(self.api))
        self.assertEqual(1, len(self.api.sent))

    def test_running_unknown_work_is_still_held_on_restart(self):
        self.saas()
        self.runtime.receive(self.api, self.message())
        with broker_tests.database(self.runtime) as db:
            db.execute("UPDATE cuntrol_telegram_jobs SET state='running'")
        self.restart()
        self.assertEqual(('held', '', 'interrupted'),
                         (self.job()['state'], self.job()['request'], self.job()['outcome']))
        self.assertFalse(self.runtime.worker_once(self.api))
