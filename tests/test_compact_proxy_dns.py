"""Strict local cooldown evidence for a remote Responses proxy DNS failure."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'integrations/herdr/runtime'
GUARD = ROOT / 'integrations/herdr/guard'
LAST = 'demo-paid: Post "https://gateway.example.org/v1/responses": proxyconnect tcp: dial tcp: lookup edge.example.net: no such host'


def card(last=LAST, duration='4m59s', **changes):
    msg = ('Compaction: provider/model failed to summarise this conversation 3 times in a row '
           f"(last: {last}); Magpie doesn't ask it again for {duration}, "
           "so a compaction that can't succeed isn't paid for over and over. "
           'Pick another model for this conversation, or a group whose compaction rule sends it to one that answers')
    error = dict(message=msg, type='invalid_request_error', code=None, param=None)
    error.update(changes)
    return 'Error running remote compact task: ' + json.dumps(dict(error=error))


class CompactDNS(unittest.TestCase):
    def setUp(self):
        saved = patch.dict(sys.modules)
        saved.start()
        self.addCleanup(saved.stop)
        for name in list(sys.modules):
            if name.startswith(('ccc_', 'cmux_', 'claude_')):
                del sys.modules[name]
        paths = patch.object(sys, 'path', [str(RUNTIME), str(GUARD), *sys.path])
        paths.start()
        self.addCleanup(paths.stop)
        import ccc_provider_retry as policy
        import cmux_codex_watch as outer
        import ccc_codex_queue as queue
        import ccc_herdr_codex as inner
        self.policy, self.outer, self.queue, self.inner = policy, outer, queue, inner

    def test_shared_classification(self):
        self.assertEqual((ROOT / 'ccc_provider_retry.py').read_bytes(), (RUNTIME / 'ccc_provider_retry.py').read_bytes())
        for last in (LAST, LAST.split(': ', 1)[1], 'the model wrote no summary'):
            for message in (card(last), card(last).replace('failed', 'fail\ned')):
                with self.subTest(message=message):
                    self.assertEqual(self.policy.compaction_cooldown_seconds(message), 299)
                    self.assertEqual(self.outer._match_error_block(message), 'compaction_cooldown')
                    self.assertTrue(self.inner.completed_request_error(message))
                    self.assertTrue(self.queue._retryable_completed_error({'message': message}))

    def test_exact_network_cause(self):
        for old, new in (('https:', 'http:'), ('/v1/responses', '/v1/responses?trace=a'),
                         ('gateway.example.org', 'user@gateway.example.org'),
                         ('gateway.example.org', 'localhost'), ('edge.example.net', '127.0.0.1'),
                         ('edge.example.net', 'bad..name.example'), ('edge.example.net', '-bad.example.org'),
                         ('edge.example.net', 'a' * 64 + '.example.org'), ('demo-paid:', 'demo: extra:'),
                         ('dial tcp:', 'dial udp:'), ('no such host', 'timeout'),
                         ('no such host', 'no such host (403)'), ('Post', 'Get'), ('proxyconnect tcp:', '')):
            with self.subTest(old=old, new=new):
                msg = card(LAST.replace(old, new))
                self.assertIsNone(self.policy.compaction_cooldown_seconds(msg))
                self.assertFalse(self.inner.completed_request_error(msg))
                self.assertFalse(self.queue._retryable_completed_message(msg))

    def test_socks_eof_requires_matching_upstream_and_valid_origin(self):
        last = ('Post "https://gateway.example.org/v1/responses": '
                'socks connect tcp 192.0.2.7:21684->gateway.example.org:443: EOF')
        for text in [last, 'demo: ' + last]:
            self.assertEqual(self.policy.compaction_cooldown_seconds(card(text)), 299)
            self.assertTrue(self.inner.completed_request_error(card(text)))
            self.assertTrue(self.queue._retryable_completed_message(card(text)))
        for old, new in [('->gateway', '->other'), ('443:', '444:'), (':21684', ':65536'),
                         (':21684', ':0'), ('192.0.2.7', '256.0.2.7'), ('192.0.2.7', '192.0.02.7'),
                         ('/v1/responses', '/v1/other'), ('EOF', 'unexpected EOF'),
                         ('socks connect tcp', 'dial tcp'), ('EOF', 'EOF 403')]:
            self.assertIsNone(self.policy.compaction_cooldown_seconds(card(last.replace(old, new))))
        self.assertIsNone(self.policy.compaction_cooldown_seconds(card('EOF')))

    def test_path_case_and_mixed_native_evidence(self):
        for message in (card(LAST.replace('/v1/responses', '/V1/Responses')),
                        card(LAST.replace('/v1/responses', '/v1/RESPONSES'))):
            self.assertIsNone(self.policy.compaction_cooldown_seconds(message))
            self.assertFalse(self.inner.completed_request_error(message))
            self.assertFalse(self.queue._retryable_completed_message(message))
        for key, name, field in [('codex_error_info', 'http_connection_failed', 'http_status_code'),
                                 ('codex_error_info', 'response_too_many_failed_attempts', 'http_status_code'),
                                 ('codexErrorInfo', 'httpConnectionFailed', 'httpStatusCode'),
                                 ('codexErrorInfo', 'responseTooManyFailedAttempts', 'httpStatusCode')]:
            for status in (400, 401, 403, 409, 413, 429, 502, '400', None):
                error = {'message': card(), key: {name: {field: status}}}
                self.assertFalse(self.queue._retryable_completed_error(error), (name, status))
                self.assertTrue(self.policy.native_failure_veto(error))

    def test_case_sensitive_endpoint_independent_of_model(self):
        socks = ('Post "https://gateway.example.org/v1/responses": '
                 'socks connect tcp 192.0.2.7:21684->gateway.example.org:443: EOF')
        for last in (LAST, socks):
            for model in ('provider/v1/responses', 'provider/v1/responses-extra'):
                original = card(last).replace('provider/model', model)
                for path in ('/V1/Responses', '/v1/RESPONSES', '/v1/responses'):
                    msg = original.replace('example.org/v1/responses', 'example.org' + path)
                    valid = path == '/v1/responses'
                    with self.subTest(last=last, model=model, path=path):
                        self.assertEqual(self.policy.compaction_cooldown_seconds(msg), 299 if valid else None)
                        self.assertEqual(self.outer._match_error_block(msg), 'compaction_cooldown' if valid else 'invalid_request')
                        self.assertEqual(self.inner.completed_request_error(msg), valid)
                        self.assertEqual(self.queue._retryable_completed_error({'message': msg}), valid)

    def test_stream_status_conflicts_cannot_override_native_failure(self):
        last = ('Post "https://gateway.example.org/v1/responses": '
                'socks connect tcp 192.0.2.7:21684->gateway.example.org:443: EOF')
        for message in (card(), card(last)):
            self.assertTrue(self.queue._retryable_completed_error({'message': message, 'codex_error_info': 'other'}))
            for key, field in [('codex_error_info', 'http_status_code'), ('codexErrorInfo', 'httpStatusCode')]:
                for name in ('response_stream_connection_failed', 'responseStreamConnectionFailed',
                             'response_stream_disconnected', 'responseStreamDisconnected', 'future_transport'):
                    for code in (403, 429, 502, None, '400'):
                        error = {'message': message, key: {name: {field: code}}}
                        self.assertTrue(self.policy.native_failure_veto(error), (name, code))
                        self.assertFalse(self.queue._retryable_completed_error(error), (name, code))
                    self.assertTrue(self.policy.native_failure_veto({'message': message, key: {field: 403}}))

    def test_boundary_and_veto(self):
        for value, expected in [('1s', 1), ('60m0s', 3600), ('60m1s', None), ('0s', None), ('60s', None)]:
            self.assertEqual(self.policy.compaction_cooldown_seconds(card(duration=value)), expected)
        for msg in (card(code='invalid'), card(param='input'), card(foo='other'), card() + ' extra',
                    'quoted: ' + card(), card().replace('"code": null', '"code": null, "code": null'), LAST):
            self.assertIsNone(self.policy.compaction_cooldown_seconds(msg))
        for status in (400, 401, 403, 409, 413, 429):
            self.assertIsNone(self.policy.compaction_cooldown_seconds(f'HTTP {status} ' + card()))
        for status in (400, 401, 403, 409, 413):
            error = {'message': card(), 'codex_error_info': {'response_too_many_failed_attempts': {'http_status_code': status}}}
            self.assertFalse(self.queue._retryable_completed_error(error), status)

    def test_deadline_survives_restart_and_does_not_block_other_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test.sqlite'
            def new():
                return self.policy.ProviderRetryStore(path, clock=lambda: now, jitter=lambda: 0)
            now = 1100.0
            args = ('one', 'same', 'turn1', 'compaction_cooldown', card(), 1000.0)
            evidence = new().observe(*args)
            self.assertFalse(new().ready(evidence))
            self.assertTrue(new().check_server_floor('same').allowed)
            other = new().observe('two', 'same', 'turn2', 'high_demand', 'busy', 1099.0)
            self.assertTrue(new().ready(other))
            now = 1298.999
            self.assertEqual(evidence, new().observe(*args))
            self.assertFalse(new().reserve(evidence, 'early'))
            now = 1299.0
            self.assertTrue(new().reserve(evidence, 'first'))
            self.assertFalse(new().reserve(evidence, 'second'))

    def test_herdr_preview_without_consuming_attempt(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            now = 1020.0
            guard = SimpleNamespace(codex_provider_retry=self.policy.ProviderRetryStore(
                Path(tmp) / 'test.sqlite', clock=lambda: now, jitter=lambda: 0))
            turn = dict(session_id='one', model_provider='test', turn_id='turn', at=1000.0, error=dict(message=card()))
            row = {}
            def preview():
                return self.inner._rate_limit_ready(guard, {}, turn, {}, row, None, error_type='compaction_cooldown')
            self.assertFalse(preview())
            self.assertEqual(row['retry_at'], 1299.0)
            now = 1299.0
            self.assertTrue(preview())
            self.assertTrue(preview())
            proof = self.inner.provider_evidence(guard, {}, turn, 'compaction_cooldown')
            self.assertTrue(guard.codex_provider_retry.reserve(proof, 'once'))
            self.assertFalse(preview())
