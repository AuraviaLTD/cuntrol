import json
import unittest

from cuntrol.desktop import DeliveryError
from cuntrol.lanes import LaneRegistry
from cuntrol.opencode_runner import LaneError, OpencodeLane

CLAUDE = {'id': 'claude-sub', 'platform': 'opencode', 'priority': 20, 'profile': '/tmp/claude',
          'model': 'anthropic/claude-sonnet-4-6'}


class FakeLane(OpencodeLane):
    """A lane whose transport is scripted instead of spawning a server."""

    def __init__(self, lane, answers=None, errors=None):
        super().__init__(lane, executable_path='/bin/true')
        self.calls = []
        self.answers = answers or {}
        self.errors = errors or {}
        self.port = 4096

    def running(self):
        return True

    def call(self, method, route, body=None, timeout=None):
        if (method, route) != ('GET', '/config/providers'):  # model lookups are not dispatches
            self.calls.append((method, route, body))
        # Routes may carry a working-directory query; scripted answers are
        # keyed on the path itself.
        path = route.split('?')[0]
        if route in self.errors or path in self.errors:
            raise self.errors.get(route) or self.errors[path]
        return self.answers.get(route, self.answers.get(path))


def lane_config():
    return LaneRegistry({'enabled': True, 'lanes': [CLAUDE]}).get('claude-sub')


class HealthTests(unittest.TestCase):
    def test_login_for_the_configured_provider_makes_the_lane_ready(self):
        lane = FakeLane(lane_config(), {'/config/providers': {'providers': [{'id': 'anthropic'}]}})
        state = lane.health()
        self.assertTrue(state['authenticated'])
        self.assertEqual('ready', state['state'])

    def test_a_missing_login_keeps_the_lane_unusable(self):
        lane = FakeLane(lane_config(), {'/config/providers': {'providers': [{'id': 'openai'}]}})
        self.assertFalse(lane.health()['authenticated'])

    def test_an_exhausted_lane_is_not_cleared_by_reachability_alone(self):
        lane = FakeLane(lane_config(), {'/config/providers': {'providers': [{'id': 'anthropic'}]}})
        lane.health()
        lane.mark_exhausted('Kontingent erschöpft.')
        self.assertEqual('exhausted', lane.health()['state'])

    def test_a_successful_dispatch_clears_the_exhausted_mark(self):
        lane = FakeLane(lane_config())
        lane.mark_exhausted('Kontingent erschöpft.')
        lane.send('ses_1', 'Arbeite.', 'msg_1')
        self.assertEqual('ready', lane.snapshot()['state'])


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.lane = FakeLane(lane_config())

    def test_a_dispatch_names_the_session_and_message(self):
        receipt = json.loads(self.lane.send('ses_1', 'Arbeite.', 'msg_1'))
        self.assertEqual(('opencode', 'claude-sub', 'ses_1', 'msg_1'),
                         (receipt['platform'], receipt['lane'], receipt['session'], receipt['message']))
        self.assertEqual('/session/ses_1/prompt_async', self.lane.calls[0][1])

    def test_the_same_message_is_never_sent_twice(self):
        self.lane.send('ses_1', 'Arbeite.', 'msg_1')
        with self.assertRaises(DeliveryError):
            self.lane.send('ses_1', 'Arbeite.', 'msg_1')
        self.assertEqual(1, len(self.lane.calls))

    def test_a_quota_rejection_marks_the_lane_and_starts_nothing(self):
        lane = FakeLane(lane_config(), errors={'/session/ses_1/prompt_async': LaneError(429, 'rate limit exceeded')})
        with self.assertRaises(DeliveryError) as caught:
            lane.send('ses_1', 'Arbeite.', 'msg_1')
        self.assertFalse(caught.exception.ambiguous)
        self.assertEqual('exhausted', lane.snapshot()['state'])

    def test_a_lost_connection_after_dispatch_stays_ambiguous(self):
        lane = FakeLane(lane_config(), errors={'/session/ses_1/prompt_async': LaneError(None, 'connection reset')})
        with self.assertRaises(DeliveryError) as caught:
            lane.send('ses_1', 'Arbeite.', 'msg_1')
        self.assertTrue(caught.exception.ambiguous)

    def test_a_refused_session_is_retryable_because_nothing_was_sent(self):
        lane = FakeLane(lane_config(), errors={'/session': LaneError(None, 'connection refused')})
        with self.assertRaises(DeliveryError) as caught:
            lane.open_session('Titel')
        self.assertFalse(caught.exception.ambiguous)
        self.assertTrue(caught.exception.retryable)


def messages(*items):
    return [{'info': item} for item in items]


class MessageStateTests(unittest.TestCase):
    """Completion is bound to our own instruction, never to session idleness."""

    def lane(self, listing):
        return FakeLane(lane_config(), {'/session/ses_1/message': listing})

    def test_an_answered_instruction_is_completed(self):
        lane = self.lane(messages({'id': 'msg_1', 'role': 'user', 'time': {'created': 1}},
                                  {'id': 'msg_2', 'role': 'assistant', 'time': {'created': 2, 'completed': 3}}))
        self.assertEqual('completed', lane.message_state('ses_1', 'msg_1')['state'])

    def test_an_unfinished_answer_is_still_running(self):
        lane = self.lane(messages({'id': 'msg_1', 'role': 'user', 'time': {'created': 1}},
                                  {'id': 'msg_2', 'role': 'assistant', 'time': {'created': 2}}))
        self.assertEqual('running', lane.message_state('ses_1', 'msg_1')['state'])

    def test_an_instruction_without_any_answer_is_not_finished(self):
        lane = self.lane(messages({'id': 'msg_1', 'role': 'user', 'time': {'created': 1}}))
        self.assertEqual('running', lane.message_state('ses_1', 'msg_1')['state'])

    def test_an_earlier_completed_turn_does_not_finish_our_package(self):
        lane = self.lane(messages({'id': 'msg_0', 'role': 'user', 'time': {'created': 1}},
                                  {'id': 'msg_old', 'role': 'assistant', 'time': {'created': 2, 'completed': 3}},
                                  {'id': 'msg_1', 'role': 'user', 'time': {'created': 4}}))
        self.assertEqual('running', lane.message_state('ses_1', 'msg_1')['state'])

    def test_an_unknown_instruction_is_unknown_not_idle(self):
        lane = self.lane(messages({'id': 'msg_other', 'role': 'user', 'time': {'created': 1}}))
        self.assertEqual('unknown', lane.message_state('ses_1', 'msg_1')['state'])

    def test_an_answer_error_fails_the_package(self):
        lane = self.lane(messages({'id': 'msg_1', 'role': 'user', 'time': {'created': 1}},
                                  {'id': 'msg_2', 'role': 'assistant', 'error': {'message': 'tool crashed'},
                                   'time': {'created': 2}}))
        self.assertEqual('failed', lane.message_state('ses_1', 'msg_1')['state'])

    def test_a_quota_error_in_the_answer_marks_the_lane_exhausted(self):
        lane = self.lane(messages({'id': 'msg_1', 'role': 'user', 'time': {'created': 1}},
                                  {'id': 'msg_2', 'role': 'assistant',
                                   'error': {'message': 'You exceeded your current quota'},
                                   'time': {'created': 2}}))
        self.assertEqual('failed', lane.message_state('ses_1', 'msg_1')['state'])
        self.assertEqual('exhausted', lane.snapshot()['state'])

    def test_an_unreadable_lane_never_reports_completion(self):
        lane = FakeLane(lane_config(), errors={'/session/ses_1/message': LaneError(None, 'down')})
        self.assertEqual('unknown', lane.message_state('ses_1', 'msg_1')['state'])


class SessionStateTests(unittest.TestCase):
    def test_a_busy_session_is_reported_as_busy(self):
        lane = FakeLane(lane_config(), {'/session/status': {'ses_1': {'type': 'busy'}}})
        self.assertEqual('busy', lane.session_state('ses_1')['state'])

    def test_an_unlisted_session_is_idle(self):
        lane = FakeLane(lane_config(), {'/session/status': {}})
        self.assertEqual('idle', lane.session_state('ses_1')['state'])

    def test_a_usage_retry_marks_the_lane_exhausted(self):
        lane = FakeLane(lane_config(), {'/session/status': {
            'ses_1': {'type': 'retry', 'message': 'quota exceeded',
                      'action': {'reason': 'usage', 'provider': 'anthropic'}}}})
        self.assertEqual('retry', lane.session_state('ses_1')['state'])
        self.assertEqual('exhausted', lane.snapshot()['state'])

    def test_an_unreadable_lane_is_unknown_not_idle(self):
        lane = FakeLane(lane_config(), errors={'/session/status': LaneError(None, 'down')})
        self.assertEqual('unknown', lane.session_state('ses_1')['state'])


if __name__ == '__main__':
    unittest.main()


class SessionPermissionTests(unittest.TestCase):
    """The standing grant travels with the session that carries the work."""

    def lane(self, permissions=None):
        raw = {**CLAUDE, **({'permissions': permissions} if permissions is not None else {})}
        config = LaneRegistry({'enabled': True, 'lanes': [raw]}).get('claude-sub')
        return FakeLane(config, {'/session': {'id': 'ses_1'}})

    def test_a_configured_grant_is_sent_when_the_session_is_created(self):
        lane = self.lane({'bash': 'allow', 'edit': 'allow'})
        lane.open_session('Titel', '/private/work')
        body = lane.calls[0][2]
        self.assertEqual([{'permission': 'bash', 'pattern': '*', 'action': 'allow'},
                          {'permission': 'edit', 'pattern': '*', 'action': 'allow'}], body['permission'])

    def test_without_configuration_no_grant_is_sent(self):
        lane = self.lane()
        lane.open_session('Titel', '/private/work')
        self.assertNotIn('permission', lane.calls[0][2])

    def test_the_grant_travels_with_the_working_directory(self):
        lane = self.lane({'bash': 'allow'})
        lane.open_session('Titel', '/private/work')
        self.assertEqual('/session?directory=/private/work', lane.calls[0][1])


class ModelResolutionTests(unittest.TestCase):
    def test_a_dispatch_uses_the_newest_model_of_the_family(self):
        catalog = {'providers': [{'id': 'anthropic', 'models': {
            'claude-sonnet-4-6': {'release_date': '2026-02-01'},
            'claude-sonnet-5-5': {'release_date': '2026-10-01'}}}]}
        lane = FakeLane(lane_config(), {'/config/providers': catalog, '/session': {'id': 'ses_1'}})
        lane.open_session('Titel')
        lane.send('ses_1', 'Arbeite.', 'msg_1')
        bodies = [body for method, route, body in lane.calls if method == 'POST']
        self.assertEqual(dict(providerID='anthropic', id='claude-sonnet-5-5'), bodies[0]['model'])
        self.assertEqual(dict(providerID='anthropic', modelID='claude-sonnet-5-5'), bodies[1]['model'])

    def test_a_pinned_lane_keeps_its_exact_id(self):
        lane = FakeLane(dict(lane_config(), pin_model=True), {'/session': {'id': 'ses_1'}})
        lane.open_session('Titel')
        self.assertEqual(dict(providerID='anthropic', id='claude-sonnet-4-6'), lane.calls[-1][2]['model'])
