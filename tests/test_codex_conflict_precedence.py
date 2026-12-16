"""Conflicts cannot borrow a retry from quoted text or a stale Goal."""
from contextlib import ExitStack
from importlib import import_module
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
HERDR = ROOT / 'integrations/herdr'
LOCAL = ('unexpected status 409 Conflict: demo-paid: Upstream request failed, url:\n'
         'http://127.0.0.1:3505/v1/responses')
BINDING = ('unexpected status 409 Conflict: session binding invalidated: the model this session '
           'is bound to can no longer serve it; restart the task with a new session ID, code=30013')
STREAM = 'stream disconnected before completion: upstream unavailable'
SERVICE = 'unexpected status 503 Service Unavailable'
CONFLICT = 'unexpected status 409 Conflict: '


def http(message, status=409):
    return dict(message=message, codex_error_info={'http_connection_failed': {'http_status_code': status}})


class ConflictCases:
    paired = False

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(sys.modules))
        for key in list(sys.modules):
            if key.startswith(('ccc_', 'claude_')) or key == 'cmux_codex_watch':
                del sys.modules[key]
        base = HERDR / 'runtime' if self.paired else ROOT
        stack.enter_context(patch.object(sys, 'path', [str(base), str(HERDR / 'guard')] + sys.path))
        self.watcher = import_module('cmux_codex_watch')
        self.queue = import_module('ccc_codex_queue')
        self.provider = import_module('ccc_provider_retry')
        self.process = dict(pid=42, birth=[int(time.time())-1, 0])
        self.target = dict(surface_id='test', workspace_id='workspace')
        self.turn = dict(self.process, session_id='s', turn_id='t', at=time.time(), kind='task_complete',
                         signature=[1, 5, 1], terminal_tail=dict(offset=0, end=5, sha256='b'*64))
        self.daemon = d = Mock()
        d._network_turn_ready.return_value = True
        d.codex_queue_recovery.process_lookup.return_value = dict(agent_kind='codex', agent_pids=[42])
        if self.paired:
            self.herdr = import_module('ccc_herdr_codex')
            d._codex_terminal_tail_proven.side_effect = self.watcher.WatchDaemon._codex_terminal_tail_proven
            d._canonical_turn_identity.side_effect = self.watcher.WatchDaemon._canonical_turn_identity
            d._codex_turn_key_identity.side_effect = self.watcher.WatchDaemon._codex_turn_key_identity
            d._resolved_native_error.side_effect = lambda t, p: self.watcher.WatchDaemon._resolved_native_error(d, t, p)
            d._current_blocked_goal.return_value = None
            d.private_checks.select.return_value = False
            d.codex_queue_recovery.blocks_turn.return_value = False
            stack.enter_context(patch('ccc_compact_guard.inspect', return_value={}))
            stack.enter_context(patch('ccc_compact_guard.status', return_value=None))
            stack.enter_context(patch('ccc_codex_goal.goal_state_for_turn', return_value={'status': 'absent'}))

    def allowed(self, err, kind='stream', stalled=False, reserved=False):
        state = self.watcher.ScreenState('recoverable_error', error_type=kind, message_kind='codex',
                                         native_goal_stalled=stalled)
        self.daemon.codex_queue_recovery.current_turn.return_value = dict(self.turn, error=err)
        runtime = self.watcher.TargetRuntime()
        if reserved:
            runtime.codex_observed_turn_key = 's:t:' + str(self.turn['at'])
        return self.watcher.WatchDaemon._codex_turn_ready(self.daemon, self.target, runtime, state, reserved=reserved)

    def test_conflict_card_with_retry_words(self):
        for cause in (STREAM, SERVICE, 'temporarily unavailable', 'exceeded retry limit, last status: 429 Too Many Requests',
                      'error sending request for url (http://localhost:3000/v1/responses)',
                      '{"error":{"code":"rate_limit_exceeded"}}'):
            for prefix in (CONFLICT, 'HTTP/2 409 Conflict: ', 'unexpected sta\ntus 40\n9 Conflict: '):
                text = prefix + cause
                with self.subTest(text=text):
                    kind = self.watcher._match_error_block('■ ' + text)
                    self.assertTrue(kind is None or kind in self.provider.BLOCKED, kind)
                    self.assertFalse(self.queue._retryable_completed_error(dict(message=text)))

    def test_native_conflicts_reject_fallback(self):
        for cause, kind in ((STREAM, 'stream'), (SERVICE, 'http_503')):
            for err in (http(CONFLICT + cause), http(cause), dict(message=CONFLICT + cause),
                        dict(message=cause, codexErrorInfo={'responseTooManyFailedAttempts': {'httpStatusCode': 409}})):
                for reserved in (True, False):
                    with self.subTest(error=err, reserved=reserved):
                        self.assertFalse(self.allowed(err, kind, reserved=reserved))
                with self.subTest(queue=err):
                    self.assertFalse(self.queue._retryable_completed_error(err))
                if self.paired:
                    with self.subTest(herdr=err):
                        endpoint = dict(cmux_surface_id='test', cmux_workspace_id='workspace')
                        self.assertFalse(self.herdr.native_admission(endpoint, self.process,
                                         dict(self.turn, error=err), {'status': 'absent'})[0])

    def test_gateway_path_case_and_original_card(self):
        kind = self.provider.LOCAL_UPSTREAM_409
        for location in ('/v1/Responses', '/V1/responses', '/v1/responSeS', '/v1/respon\nSes'):
            text = LOCAL.replace('/v1/responses', location)
            with self.subTest(location=location):
                self.assertNotEqual(self.watcher._match_error_block(text), kind)
                self.assertNotEqual(self.provider.structured_error_type(text), kind)
                self.assertFalse(self.queue._retryable_completed_error(http(text)))
                self.assertFalse(self.allowed(http(text), kind))
                if self.paired:
                    endpoint = dict(cmux_surface_id='test', cmux_workspace_id='workspace')
                    self.assertFalse(self.herdr.native_admission(endpoint, self.process,
                                     dict(self.turn, error=http(text)), {'status':'absent'})[0])
        for pos in range(1, len(LOCAL)):
            text = LOCAL[:pos] + '\n' + LOCAL[pos:]
            self.assertEqual(self.watcher._match_error_block(text), kind)
            self.assertTrue(self.queue._retryable_completed_error(http(text)))
        self.assertEqual(self.watcher._match_error_block(LOCAL.replace('127.0.0.1', 'LOCALHOST')), kind)

    def test_409_binding_between_preview_and_reserved_checks(self):
        state = self.watcher.ScreenState('recoverable_error', error_type=self.provider.LOCAL_UPSTREAM_409,
                                         message_kind='codex')
        reader = self.daemon.codex_queue_recovery.current_turn
        ready = self.watcher.WatchDaemon._codex_turn_ready
        original = dict(self.turn, error=http(LOCAL), model_provider='demo', process_start=123.0)
        for change in [dict(error=http(LOCAL.replace('3505', '3506'))),
                       dict(error=http(LOCAL.replace('demo-paid', 'other-paid'))),
                       dict(error=http(LOCAL.replace('127.0.0.1', 'localhost'))),
                       dict(model_provider='other'), dict(pid=43), dict(birth=[42, 3]),
                       dict(process_start=124.0), dict(signature=[2, 5, 1]),
                       dict(terminal_tail=dict(original['terminal_tail'], sha256='a'*64))]:
            with self.subTest(change=change):
                runtime = self.watcher.TargetRuntime()
                reader.return_value = original
                self.assertTrue(ready(self.daemon, self.target, runtime, state))
                runtime.codex_sent_turn_key = runtime.codex_observed_turn_key
                runtime.delivery_status = 'sending'
                self.assertTrue(ready(self.daemon, self.target, runtime, state, reserved=True))
                reader.return_value = dict(original, **change)
                self.assertFalse(ready(self.daemon, self.target, runtime, state, reserved=True))

    def test_409_card_and_native_gateway_must_agree(self):
        w = self.watcher
        lines = ('■ ' + LOCAL.replace('\n', ' '), '', '› ', '', '  GPT-6-Astra medium fast · ~/work/project')
        spans = tuple(w.Span(i, 0, max(1, len(s)), 1, s) for i, s in enumerate(lines) if s)
        state = w.classify_grid(w.Grid(len(lines), 180, spans, {1:{}}, w.Cursor(2,2,True), lines, {}))
        self.assertEqual(state.error_type, self.provider.LOCAL_UPSTREAM_409)
        ready = w.WatchDaemon._codex_turn_ready
        for text in [LOCAL, LOCAL.replace('3505', '3506'), LOCAL.replace('demo-paid', 'other-paid')]:
            with self.subTest(text=text):
                self.daemon.codex_queue_recovery.current_turn.return_value = dict(self.turn, error=http(text))
                self.assertEqual(ready(self.daemon, self.target, w.TargetRuntime(), state), text == LOCAL)

    def test_keep_exact_local_and_non_status_digits(self):
        self.assertTrue(self.queue._retryable_completed_error(http(LOCAL)))
        self.assertEqual(self.watcher._match_error_block(LOCAL), 'http_409_upstream_failed')
        self.assertEqual(self.provider.structured_error_type(BINDING), 'session_binding_invalid')
        if self.paired:
            self.assertTrue(self.queue._retryable_completed_error(http(BINDING)))
            self.assertEqual(self.watcher._match_error_block(BINDING), 'session_binding_invalid')
        nested = STREAM.split(':')[0] + ': ' + BINDING
        self.assertTrue(self.queue._retryable_completed_error(http(nested)))
        self.assertFalse(self.queue._retryable_completed_error(http(BINDING + ', HTTP 403')))
        for msg in (STREAM, STREAM + ', request id: 409', STREAM + ', url: http://localhost:409/v1/responses'):
            self.assertEqual(self.watcher._match_error_block(msg), 'stream')
            self.assertTrue(self.allowed(dict(message=msg)))

    def test_native_vetoes_apply_to_all_retry_routes(self):
        limit = 'unexpected status 429 Too Many Requests'
        cases = [(http(STREAM, code), 'stream') for code in (401, 403, 413)]
        for suffix in (', 余额不足', ', insufficient balance', ', insufficient_quota',
                       ': {"error":{"code":"insufficient_quota"}}',
                       ': {"error":{"status":403}}', ': {"error":{"status":"401"}}',
                       ': {"error":{"code":"invalid_api_key"}}',
                       ': {"error":{"code":413}}', ': {"error":{"type":"authentication_error"}}',
                       ': {"error":{"code":"permission_denied"}}',
                       ': {"type":"response.failed","response":{"error":{"code":"invalid_api_key"}}}'):
            cases.append((http('stream disconnected before completion: ' + BINDING + suffix),
                          'session_binding_invalid' if self.paired else 'stream'))
            cases.append((http(limit + suffix, 429), 'rate_limit'))
        for err, route in cases:
            with self.subTest(queue=err):
                self.assertFalse(self.queue._retryable_completed_error(err))
            if self.paired:
                with self.subTest(herdr=err):
                    endpoint = dict(cmux_surface_id='test', cmux_workspace_id='workspace')
                    self.assertFalse(self.herdr.native_admission(endpoint, self.process,
                                     dict(self.turn, error=err), {'status':'absent'})[0])
            for reserved in (False, True):
                with self.subTest(ordinary=err, reserved=reserved):
                    self.assertFalse(self.allowed(err, route, reserved=reserved))

    def test_rate_limit_and_binding_without_blockers_keep_original_routes(self):
        for text in ('unexpected status 429 Too Many Requests',
                     'unexpected status 429 Too Many Requests: {"error":{"code":"rate_limit_exceeded"}}',
                     'unexpected status 429 Too Many Requests, request id: 403',
                     'unexpected status 429 Too Many Requests\nRetry-After: 401'):
            err = http(text, 429)
            with self.subTest(text=text):
                self.assertEqual(self.provider.native_rate_limit_kind(err), 'rate_limit')
                self.assertTrue(self.queue._retryable_completed_error(err))
        detail = 'stream disconnected before completion: ' + BINDING
        self.assertTrue(self.queue._retryable_completed_error(http(detail)))
        self.assertTrue(self.allowed(http(detail), 'session_binding_invalid' if self.paired else 'stream'))


class PublicConflict(ConflictCases, unittest.TestCase):
    def test_old_409_goal_does_not_change_gateway(self):
        kind = self.provider.LOCAL_UPSTREAM_409
        goal = dict(self.turn, goal_id='g', error=http(LOCAL.replace('3505', '3506')))
        with patch('ccc_codex_goal.blocked_goal', return_value=goal):
            self.assertFalse(self.allowed(http(LOCAL), kind, stalled=True))
            self.assertTrue(self.allowed(goal['error'], kind, stalled=True))

    def test_stalled_goal_cannot_override_native_conflict(self):
        goal = dict(self.turn, goal_id='g', error=dict(message=STREAM))
        with patch('ccc_codex_goal.blocked_goal', return_value=goal):
            self.assertTrue(self.allowed(dict(message=STREAM), stalled=True))
            self.assertFalse(self.allowed(http(STREAM), stalled=True))
            self.assertFalse(self.allowed(http(LOCAL), stalled=True))

    def test_stale_stream_goal_rechecks_current_turn_before_writing(self):
        goal = dict(self.turn, goal_id='g', error=dict(message=STREAM))
        limit = 'unexpected status 429 Too Many Requests'
        with patch('ccc_codex_goal.blocked_goal', return_value=goal):
            for err in [http(limit, 403), http(limit, 429), http(STREAM, 429), http(STREAM, 401),
                        http('unexpected status 403 Forbidden', 403),
                        http('{"error":{"code":"insufficient_quota"}}', 429),
                        dict(message=limit), dict(message='unexpected status 403 Forbidden'),
                        dict(message='{"error":{"code":"insufficient_quota"}}')]:
                for reserved in (False, True):
                    with self.subTest(err=err, reserved=reserved):
                        runtime = self.watcher.TargetRuntime()
                        state = self.watcher.ScreenState('recoverable_error', error_type='stream',
                                                         message_kind='codex', native_goal_stalled=True)
                        ready = self.watcher.WatchDaemon._codex_turn_ready
                        read = self.daemon.codex_queue_recovery.current_turn
                        if reserved:
                            read.return_value = dict(self.turn, error=goal['error'])
                            self.assertTrue(ready(self.daemon, self.target, runtime, state))
                        read.return_value = dict(self.turn, error=err)
                        self.assertFalse(ready(self.daemon, self.target, runtime, state, reserved=reserved))


class PairedConflict(ConflictCases, unittest.TestCase):
    paired = True

    def test_zero_input_identity_is_bound_to_the_original_409(self):
        identity = self.watcher.WatchDaemon._codex_input_identity
        first = dict(self.turn, error=http(LOCAL), process_start=100., model_provider='demo')
        other = dict(first, error=http(LOCAL.replace('3505', '3506')))
        self.assertNotEqual(identity(self.target, first), identity(self.target, other))
        self.assertEqual(identity(self.target, first), identity(self.target, dict(first)))
        untouched = dict(first, error=dict(message=STREAM))
        self.assertNotIn('local_409_proof', identity(self.target, untouched))

    def test_rechecked_provider_change_stops_before_reservation(self):
        ready = self.watcher.WatchDaemon._codex_turn_ready
        state = self.watcher.ScreenState('recoverable_error', error_type=self.provider.LOCAL_UPSTREAM_409,
                                         message_kind='codex')
        first = dict(self.turn, error=http(LOCAL), model_provider='demo')
        second = dict(first, model_provider='other')
        self.daemon.codex_queue_recovery.current_turn.side_effect = [first, first, second]
        self.assertFalse(ready(self.daemon, self.target, self.watcher.TargetRuntime(), state))
