"""Offline native HTTP, installed package, and durable reservation checks."""
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
HERDR = ROOT / 'integrations' / 'herdr'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class NativeHTTPFloor(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.sid, self.tid, self.other = (str(uuid4()) for _ in range(3))
        self.at = 1700000100.5
        log = self.home / 'sessions' / ('rollout-' + self.sid + '.jsonl')
        log.parent.mkdir()
        log.touch()
        self.turn = dict(kind='task_complete', session_id=self.sid, turn_id=self.tid,
                         pid=100, birth=[11, 5], at=self.at, transcript_path=str(log),
                         model_provider='test', error={'message': 'last status: 429 Too Many Requests'})
        self.process = dict(pid=100, birth=[11, 5], environment={'CODEX_HOME': str(self.home)})
        self.db = self.home / 'logs_2.sqlite'
        with closing(sqlite3.connect(self.db)) as con:
            con.executescript("""
                CREATE TABLE logs(id INTEGER PRIMARY KEY, ts INTEGER, ts_nanos INTEGER,
                    thread_id TEXT, level TEXT, target TEXT, module_path TEXT, file TEXT,
                    feedback_log_body TEXT);
                CREATE INDEX idx_logs_thread_id_ts ON logs(thread_id, ts DESC, ts_nanos DESC, id DESC);
                """)
        self.now = self.at + 1
        self.store = provider.ProviderRetryStore(self.home / 'ledger.sqlite',
                                                clock=lambda: self.now, jitter=lambda: 0)
        self.guard = SimpleNamespace(codex_provider_retry=self.store)

    @classmethod
    def setUpClass(cls):
        # Bind the same modules that the manifest-verified Herdr runtime loads.
        # Restore any prior module identities used by other discovery tests.
        global guard, provider
        for name in ('ccc_provider_retry', 'ccc_herdr_lifecycle', 'ccc_herdr_codex_http_floor_test'):
            prior = sys.modules.get(name)
            if prior is None:
                cls.addClassCleanup(sys.modules.pop, name, None)
            else:
                cls.addClassCleanup(sys.modules.__setitem__, name, prior)
        provider = load('ccc_provider_retry', HERDR / 'runtime' / 'ccc_provider_retry.py')
        load('ccc_herdr_lifecycle', HERDR / 'guard' / 'ccc_herdr_lifecycle.py')
        guard = load('ccc_herdr_codex_http_floor_test', HERDR / 'guard' / 'ccc_herdr_codex.py')

    def body(self, headers='{"retry-after": "45"}'):
        return ('session_loop{thread_id=' + self.sid + '}:run_turn{conversation.id=' + self.sid +
                ' turn.id=' + self.tid + '}:endpoint_session.stream_encoded_json_with{http.method=POST '
                'api.path="/responses"}: Request completed method=POST url=https://service.example/v1/responses '
                'status=429 Too Many Requests headers=' + headers + ' version=HTTP/2.0')

    def add(self, body=None, *, sid=None, ts=None, nanos=250000000,
            level='DEBUG', target='codex_http_client::client', file='http-client/src/client.rs'):
        with closing(sqlite3.connect(self.db)) as con:
            con.execute('INSERT INTO logs VALUES (NULL,?,?,?,?,?,?,?,?)',
                        (int(self.at) if ts is None else ts, nanos, sid or self.sid, level, target,
                         'codex_http_client::client', file, self.body() if body is None else body))
            con.commit()

    def observe(self):
        return guard.provider_evidence(self.guard, {}, self.turn, 'rate_limit', process=self.process)

    def structured_failure(self):
        self.turn['error']['codex_error_info'] = {'response_too_many_failed_attempts': {'http_status_code': 429}}

    def publish_turn_error(self):
        prefix = 'session_loop{thread_id=' + self.sid + '}:run_turn{conversation.id=' + self.sid
        body = prefix + ' turn.id=' + self.tid + '}: Turn error: ' + self.turn['error']['message']
        with closing(sqlite3.connect(self.db)) as con:
            con.execute('INSERT INTO logs VALUES(NULL,?,?,?,?,?,?,?,?)',
                        (int(self.at), 450000000, self.sid, 'INFO', 'codex_core::session::turn',
                         'codex_core::session::turn', 'core/src/session/turn.rs', body))
            con.commit()

    def test_pending_http_batch_creates_no_ledger_or_reservation(self):
        self.structured_failure()
        self.add(self.body('{}'), sid=self.other)
        with patch.object(guard.time, 'time', return_value=self.at + 8):
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, '^provider_retry_http_receipt_pending$'):
                    self.observe()
            self.assertFalse(self.store.path.exists())
            self.add(self.body('{}'), nanos=120000000)
            with self.assertRaisesRegex(ValueError, '^provider_retry_http_receipt_pending$'):
                self.observe()
            self.add()
            self.publish_turn_error()
            evidence = self.observe()
            denied = self.store.evaluate(evidence, 'original', reserve=True)
            self.assertEqual((denied.reason_code, denied.retry_at), ('provider_retry_server_floor', int(self.at)+45.25))
            self.now = denied.retry_at
            self.assertTrue(self.store.reserve(self.observe(), 'original'))
            self.assertFalse(self.store.reserve(evidence, 'another'))

    def test_known_logging_never_expires_on_an_elapsed_timer(self):
        self.structured_failure()
        self.add(self.body('{}'), sid=self.other)
        with patch.object(guard.time, 'time', return_value=self.at + 300):
            self.assertIsNone(guard._native_429_floor(self.process, self.turn))
            self.add(self.body('{}'))
            self.publish_turn_error()
            self.assertEqual(guard._native_429_floor(self.process, self.turn), 0)
            self.assertTrue(self.store.reserve(self.observe(), 'original'))

    def test_legacy_absent_db_or_no_http_logging_releases(self):
        self.structured_failure()
        with patch.object(guard.time, 'time', return_value=self.at + 5):
            self.assertIsNone(guard._native_429_floor(self.process, self.turn))
        with patch.object(guard.time, 'time', return_value=self.at + 31):
            self.assertEqual(guard._native_429_floor(self.process, self.turn), 0)
        self.db.unlink()
        with patch.object(guard.time, 'time', return_value=self.at + 5):
            self.assertEqual(guard._native_429_floor(self.process, self.turn), 0)

    def test_exact_deadline_and_single_durable_reservation(self):
        self.add()
        evidence = self.observe()
        expected = int(self.at) + .25 + 45
        self.now = expected - .001
        denied = self.store.evaluate(evidence, 'one', reserve=True)
        self.assertEqual((denied.reason_code, denied.retry_at), ('provider_retry_server_floor', expected))
        self.now = expected
        self.assertTrue(self.store.reserve(self.observe(), 'one'))
        reopened = provider.ProviderRetryStore(self.store.path, clock=lambda: self.now)
        self.assertFalse(reopened.reserve(evidence, 'two'))
        with closing(sqlite3.connect(self.store.path)) as con:
            record = json.loads(con.execute('SELECT record FROM episodes').fetchone()[0])
            self.assertEqual(record['count'], 1)
            self.assertEqual(len(record['seen']), 1)
            self.assertNotIn('headers=', str(record))

    def test_late_flush_preserves_original_stamp_and_shared_provider(self):
        old = self.observe()
        self.assertTrue(self.store.ready(old))
        self.add()
        self.assertEqual(old, self.observe())
        self.assertFalse(self.store.ready(old))
        other = self.store.observe(self.other, 'test', str(uuid4()), 'rate_limit', '429', self.at)
        self.assertFalse(self.store.ready(other))
        independent = self.store.observe(self.other, 'another', str(uuid4()), 'rate_limit', '429', self.at)
        self.assertTrue(self.store.ready(independent))

    def test_no_receipt_uses_existing_backoff(self):
        self.add(self.body('{}'))
        self.assertTrue(self.store.reserve(self.observe(), 'first'))
        with closing(sqlite3.connect(self.store.path)) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM server_floors').fetchone()[0], 0)

    def test_duplicate_case_date_and_malformed_header(self):
        self.add(self.body('{"Retry-After":"invalid","retry-after":"90","retry-after":"1",'
                           '"rEtRy-AfTeR":"Tue, 14 Nov 2023 22:23:20 GMT"}'))
        self.assertEqual(guard._native_429_floor(self.process, self.turn), 1700000600)

    def test_header_spoof_and_cross_binding(self):
        self.add(self.body(), sid=self.other)
        self.add(self.body().replace(self.tid, self.other))
        self.add(self.body().replace('}:endpoint_session', '}:{turn_id=' + self.other + '}:endpoint_session'))
        self.add(self.body(), target='codex_core::tools')
        self.add(self.body(), level='INFO')
        self.add(self.body(), file='exec/src/output.rs')
        self.add(self.body().replace('method=POST url=', 'method=GET url='))
        self.add(self.body().replace('/v1/responses ', '/v1/models?hint=/responses '))
        self.add(self.body().replace('status=429', 'status=500'))
        self.add(self.body('{"note":"retry-after: 45"}'))
        self.add('tool output ' + self.body())
        self.add(self.body(), ts=int(self.at) - 121)
        self.add(self.body(), ts=int(self.at) + 1)
        self.add(self.body('{"x":"' + 'x' * 16384 + '","retry-after":"45"}'))
        self.assertEqual(guard._native_429_floor(self.process, self.turn), 0)

    def test_missing_untrusted_and_replaced_database(self):
        self.add()
        self.assertEqual(guard._native_429_floor(dict(self.process, pid=99), self.turn), 0)
        self.assertEqual(guard._native_429_floor(dict(self.process, birth=[10, 5]), self.turn), 0)
        for key in ('session_id', 'turn_id', 'transcript_path'):
            self.assertEqual(guard._native_429_floor(self.process, dict(self.turn, **{key:'bad'})), 0)
        self.db.chmod(0o666)
        self.assertEqual(guard._native_429_floor(self.process, self.turn), 0)
        self.db.chmod(0o600)
        target = self.db.rename(self.home / 'other.sqlite')
        self.db.symlink_to(target)
        self.assertEqual(guard._native_429_floor(self.process, self.turn), 0)
        self.db.unlink()
        self.assertEqual(guard._native_429_floor(self.process, self.turn), 0)
        self.assertFalse(self.db.exists())

    def test_unrelated_and_post_completion_rows_do_not_crowd_out_receipt(self):
        self.add()
        with closing(sqlite3.connect(self.db)) as con:
            con.executemany('INSERT INTO logs VALUES(NULL,?,?,?,?,?,?,?,?)',
                            [(int(self.at), 300000000, self.sid, 'INFO', 'other', '', '', None)] * 256)
            con.executemany('INSERT INTO logs VALUES(NULL,?,?,?,?,?,?,?,?)',
                            [(int(self.at), 502000000, self.sid, 'DEBUG', 'codex_http_client::client',
                             'codex_http_client::client', 'http-client/src/client.rs', self.body())] * 256)
            con.commit()
        self.assertEqual(guard._native_429_floor(self.process, self.turn), int(self.at) + 45.25)

    def test_bounded_http_scan(self):
        self.add()
        with closing(sqlite3.connect(self.db)) as con:
            con.executemany('INSERT INTO logs VALUES(NULL,?,?,?,?,?,?,?,?)',
                            [(int(self.at), 300000000, self.sid, 'DEBUG', 'codex_http_client::client',
                             'codex_http_client::client', 'http-client/src/client.rs', self.body('{}'))] * 256)
            con.commit()
        self.assertEqual(guard._native_429_floor(self.process, self.turn), 0)

    def test_wal_only_committed_row(self):
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute('INSERT INTO logs VALUES(NULL,?,?,?,?,?,?,?,?)',
                           (int(self.at), 250000000, self.sid, 'DEBUG', 'codex_http_client::client',
                            'codex_http_client::client', 'http-client/src/client.rs', self.body()))
            self.assertEqual(guard._native_429_floor(self.process, self.turn), 0)
            writer.commit()
            self.assertEqual(guard._native_429_floor(self.process, self.turn), int(self.at) + 45.25)
        names = {f.name for f in self.home.iterdir()}
        self.assertEqual(guard._native_429_floor(self.process, self.turn), int(self.at) + 45.25)
        self.assertEqual(names, {f.name for f in self.home.iterdir()})

    def test_installer_pins_runtime_and_guard(self):
        manager = load('herdr_http_floor_package_test', HERDR / 'manage.py')
        self.addCleanup(sys.modules.pop, 'herdr_http_floor_package_test', None)
        for package, module in [('guard', 'ccc_herdr_codex.py'), ('runtime', 'ccc_provider_retry.py')]:
            payload = manager.source_files(HERDR / package)
            self.assertIn(module, payload)
            release, pin = manager.store(self.home / package, {module: payload[module]}, {'role':'test'})
            manifest = (release / 'manifest.json').read_bytes()
            self.assertEqual(manager.digest(manifest), pin)
            self.assertEqual(json.loads(manifest)['files'][module], manager.digest(payload[module]))
        self.assertEqual((ROOT / 'ccc_provider_retry.py').read_bytes(),
                         (HERDR / 'runtime' / 'ccc_provider_retry.py').read_bytes())

    def test_fallback_provider_uses_unmodified_primary_identity_and_enforces_floor(self):
        self.turn.pop('model_provider')
        self.turn['standalone_primary'] = {'source': 'synthetic'}
        endpoint = {'cmux_workspace_id': 'workspace', 'cmux_surface_id': 'surface'}
        def resolve(target, probe):
            self.assertEqual(target, {'workspace_id': 'workspace', 'surface_id': 'surface'})
            self.assertEqual(probe, {k: v for k, v in self.turn.items() if k != 'standalone_primary'})
            return 'test'
        self.guard.goal = SimpleNamespace(provider_for_turn=resolve)
        self.add()
        evidence = guard.provider_evidence(self.guard, endpoint, self.turn, 'rate_limit', process=self.process)
        self.assertIn('standalone_primary', self.turn)
        result = self.store.evaluate(evidence, 'attempt', reserve=True)
        self.assertEqual((result.reason_code, result.retry_at), ('provider_retry_server_floor', int(self.at) + 45.25))
        self.now = result.retry_at
        self.assertTrue(self.store.reserve(evidence, 'attempt'))
        self.assertFalse(self.store.reserve(evidence, 'duplicate'))
        self.assertTrue({'provider_retry_http_receipt_pending', 'stalled_goal_retry_backoff'}
                        <= guard.FAILED_TURN_BACKING_OFF)

    def probe(self, at):
        row = {}
        with patch.object(guard.time, 'time', return_value=at):
            floor = guard._http_retry_probe(self.guard, self.process, self.turn, row)
        return floor, row['provider_http_receipt']

    def test_http_diagnostics_legacy_and_missing(self):
        self.structured_failure()
        floor, detail = self.probe(self.at + 3)
        self.assertIsNone(floor)
        self.assertEqual(detail['reason'], 'logging_probe_pending')
        floor, detail = self.probe(self.at + 45)
        self.assertEqual((floor, detail['reason']), (0, 'no_http_logging_observed'))
        self.db.unlink()
        floor, detail = self.probe(self.at + 200)
        self.assertEqual((floor, detail['reason']), (0, 'log_missing'))
        self.assertFalse(detail['attention_required'])
        self.assertFalse(self.db.exists())

    def test_terminal_pending_stays_bound_after_rolling_out_of_recent_logs(self):
        self.structured_failure()
        self.add(self.body('{}'), sid=self.other)
        floor, detail = self.probe(self.at + 8)
        self.assertIsNone(floor)
        self.assertTrue(detail['writer_known'])
        self.assertFalse(detail['attention_required'])
        with closing(sqlite3.connect(self.db)) as con:
            con.executemany('INSERT INTO logs VALUES(NULL,?,?,?,?,?,?,?,?)',
                            [(int(self.at), 300000000, self.other, 'INFO', 'other', '', '', None)] * 2048)
            con.commit()
        floor, detail = self.probe(self.at + 600)
        self.assertIsNone(floor)
        self.assertEqual(detail['reason'], 'turn_terminal_pending')
        self.assertTrue(detail['attention_required'])
        self.assertEqual(detail['age_seconds'], 600)
        self.assertFalse(self.store.path.exists())
        self.add()
        self.publish_turn_error()
        floor, detail = self.probe(self.at + 602)
        self.assertEqual(floor, int(self.at) + 45.25)
        self.assertTrue(detail['complete'])
        self.assertFalse(self.guard.codex_http_pending)
        self.assertNotIn('headers=', json.dumps(detail))

    def test_known_writer_remains_pending_on_io_error(self):
        self.structured_failure()
        self.add(self.body('{}'))
        self.assertIsNone(self.probe(self.at + 3)[0])
        self.db.unlink()
        for delta in (30, 120, 3600):
            floor, detail = self.probe(self.at + delta)
            self.assertIsNone(floor)
            self.assertEqual(detail['reason'], 'log_missing')
            self.assertTrue(detail['attention_required'])
        self.turn['turn_id'] = self.other
        self.assertEqual(self.probe(self.at + 3600)[0], 0)

    def test_known_writer_stays_pending_at_scan_limit(self):
        self.structured_failure()
        self.add(self.body('{}'))
        self.assertIsNone(self.probe(self.at + 3)[0])
        with patch.object(guard.time, 'monotonic', side_effect=[1.0] + [2.0] * 512):
            floor, detail = self.probe(self.at + 300)
        self.assertIsNone(floor)
        self.assertEqual(detail['reason'], 'scan_budget')
        self.assertTrue(detail['attention_required'])

    def test_repeated_herdr_429_reopens_without_duplicate_or_sliding_deadline(self):
        self.structured_failure()
        self.db.unlink()
        for n, seconds in enumerate((.25, 15, 30, 60, 120, 120)):
            at = self.now + 1
            self.turn.update(turn_id=str(uuid4()), at=at)
            self.now = at + seconds - .001
            evidence = self.observe()
            for i in range(3):
                self.assertEqual(self.observe(), evidence)
                decision = self.store.evaluate(evidence, str(n), reserve=True)
                self.assertEqual((decision.reason_code, decision.retry_at), ('provider_retry_local_cooldown', at + seconds))
            self.now = at + seconds
            self.assertTrue(self.store.reserve(evidence, str(n)))
            self.assertTrue(self.store.reserve(evidence, str(n)))
            self.guard.codex_provider_retry = self.store = provider.ProviderRetryStore(self.store.path, clock=lambda: self.now)
            self.assertFalse(self.store.reserve(evidence, 'other'))
        self.assertFalse(self.store.success(self.sid, 'test', at=self.now + 1, completed_turn='done', last_agent_message='', error=None))
        self.assertTrue(self.store.success(self.sid, 'test', at=self.now + 2, completed_turn='done', last_agent_message='OK', error=None))
        self.turn.update(turn_id=str(uuid4()), at=self.now + 3)
        self.now += 3.25
        self.assertTrue(self.store.reserve(self.observe(), 'reset'))

    def test_50_herdr_sessions_first_attempt_and_non_herdr_fast_path(self):
        for n in range(50):
            evidence = self.store.observe(str(n), 'test', 'a', 'rate_limit', '429', self.at, herdr_429=True)
            self.assertTrue(self.store.reserve(evidence, str(n)))
        self.now += 1
        ev = self.store.observe('0', 'test', 'b', 'rate_limit', '429', self.now - .5, herdr_429=True)
        self.assertFalse(self.store.ready(ev))
        for sid, name, opted in [('1', 'test', False), ('0', 'other', True), ('fresh', 'test', True)]:
            ev = self.store.observe(sid, name, 'b', 'rate_limit', '429', self.now - .5, herdr_429=opted)
            self.assertTrue(self.store.reserve(ev, 'second'))

    def test_late_server_floor_is_authoritative_in_preview_and_reservation(self):
        self.structured_failure()
        self.add(self.body('{}'))
        self.publish_turn_error()
        ev = self.observe()
        self.assertTrue(self.store.reserve(ev, 'first'))
        self.turn.update(turn_id=str(uuid4()), at=self.now + 1)
        self.now += 2
        self.db.unlink()
        ev = self.observe()
        self.assertEqual(self.store.evaluate(ev).retry_at, self.turn['at'] + 15)
        deadline = self.now + 45
        self.store.observe(self.sid, 'test', self.turn['turn_id'], 'rate_limit', self.turn['error']['message'],
                           self.turn['at'], server_floor=deadline, herdr_429=True)
        self.assertEqual(self.store.evaluate(ev).retry_at, deadline)
        self.now = deadline
        self.assertTrue(self.store.reserve(ev, 'second'))

    def test_cooldown_step_makes_no_intents(self):
        self.structured_failure()
        self.db.unlink()
        self.assertTrue(self.store.reserve(self.observe(), 'first'))
        self.turn.update(turn_id=str(uuid4()), at=self.now + 1)
        self.now += 2
        endpoint = dict(session='test', socket='socket', cmux_workspace_id='workspace', cmux_surface_id='surface')
        self.guard.config = {}
        self.guard.guard_config = {'armed': True}
        self.guard.codex_sources = {('socket', 'pane'): {'turn': self.turn, 'goal': {}}}
        self.guard.codex_failed_turns = {}
        self.guard.foreground = lambda *a: self.process
        self.guard.cli = lambda *a: {'snapshot': {'panes': [dict(pane_id='pane', terminal_id='term')]}}
        from unittest.mock import Mock
        transport = Mock()
        transport.endpoint_for.return_value = endpoint
        with patch.dict(sys.modules, {'ccc_herdr_guard': transport, 'ccc_encrypted_recovery': SimpleNamespace(ACTIVE={}, same_session=None)}), \
                patch.object(guard, 'statusline_maintenance'), patch.object(guard, 'compact_store', return_value={}), \
                patch.object(guard, 'verify_original', return_value={}):
            for n in range(4):
                row = dict(agent='codex', session='test', pane_id='pane', terminal_id='term', process_bound=True,
                           key='socket#pane', server='server', pid=100, birth=[11, 5], native_reader_available=True,
                           continuation_eligible=True, native_error_type='rate_limit')
                guard.step(self.guard, {'agents': [row]}, self.home)
                self.assertEqual(row['recovery_reason'], 'provider_retry_local_cooldown')
                self.assertEqual(row['retry_at'], self.turn['at'] + 15)
        transport.atomic.assert_not_called()
        transport.submit_with_fallback.assert_not_called()
        self.assertFalse((self.home / 'herdr-codex-input-ledger.json').exists())

    def stream_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def stream_fixture(self):
        self.turn['error'] = {'message': 'stream disconnected before completion: transport closed'}
        log = Path(self.turn['transcript_path'])
        log.write_text(json.dumps({'payload': {'id': self.sid}}) + '\n')
        log.chmod(0o600)
        stat = log.stat()
        self.turn['signature'] = [stat.st_ino, stat.st_size, stat.st_mtime_ns]
        endpoint = dict(session='test', socket='socket', cmux_workspace_id='workspace', cmux_surface_id='surface')
        self.guard.config = {'endpoints': [endpoint]}
        self.guard.guard_config = {'armed': True}
        self.guard.scope = None
        self.goal = {}
        self.guard.codex_sources = {('socket', 'pane'): {'turn': self.turn, 'goal': self.goal}}
        self.guard.codex_failed_turns = {}
        self.guard.foreground = lambda *a: self.process
        self.guard.cli = lambda *a: {'snapshot': {'panes': [dict(pane_id='pane', terminal_id='term')]}}
        self.ledger = self.home / 'herdr-codex-input-ledger.json'
        self.sent = []
        self.wire_hook = lambda method: None

        def fake_request(endpoint, server, method, params, scope, *, before_write):
            self.wire_hook(method)
            before_write()
            self.sent.append((method, params['text']))
            return self.response

        self.response = {'result': {}}
        modules = {'ccc_encrypted_recovery': SimpleNamespace(ACTIVE={}, same_session=None)}
        self.stream_patch(patch.dict(sys.modules, modules))
        protection = HERDR / 'guard' / 'ccc_public_protection.py'
        if protection.exists():
            load('ccc_public_protection', protection)
        self.transport = load('ccc_herdr_guard', HERDR / 'guard' / 'ccc_herdr_guard.py')
        self.stream_patch(patch.object(self.transport, 'request', fake_request))
        self.stream_patch(patch.object(guard, 'statusline_maintenance'))
        self.stream_patch(patch.object(guard, 'compact_store', return_value={}))
        self.stream_patch(patch.object(guard, 'verify_original', return_value={'message': 'fixture'}))
        self.stream_patch(patch.object(guard, 'time', SimpleNamespace(time=lambda: self.now)))

    def stream_step(self):
        row = dict(agent='codex', session='test', pane_id='pane', terminal_id='term', process_bound=True,
                   key='socket#pane', server='server', pid=100, birth=[11, 5], native_reader_available=True,
                   continuation_eligible=True, native_error_type='stream')
        guard.step(self.guard, {'agents': [row]}, self.home)
        return row

    def other_floor(self, name='test'):
        self.deadline = self.now + 45
        other = provider.ProviderRetryStore(self.store.path, clock=lambda: self.now, jitter=lambda: 0)
        other.observe(self.other, name, str(uuid4()), 'rate_limit', '429 Too Many Requests', self.at,
                      server_floor=self.deadline, herdr_429=True)
        self.original = self.store.path.read_bytes()

    def test_stream_same_provider_preview_and_release_at_deadline_without_budget(self):
        self.stream_fixture()
        self.other_floor()
        for self.now in (self.now, self.deadline - 0.01):
            hold = self.stream_step()
            self.assertEqual(hold['recovery_reason'], 'provider_retry_server_floor')
            self.assertEqual(hold['retry_at'], self.deadline)
            self.assertFalse(hold['continuation_eligible'])
            self.assertFalse(self.ledger.exists())
            self.assertFalse(self.sent)
        self.now = self.deadline
        self.assertEqual(self.stream_step()['submit_phase'], 'submitted')
        self.assertEqual(self.sent, [('agent.prompt', 'fixture')])
        self.assertEqual(self.original, self.store.path.read_bytes())

    def test_stream_floor_committed_after_preview_refuses_zero_and_retries_once(self):
        self.stream_fixture()
        self.wire_hook = lambda method: self.other_floor()
        row = self.stream_step()
        self.assertEqual(row['recovery_reason'], 'provider_retry_server_floor')
        self.assertEqual(row['retry_at'], self.deadline)
        self.assertFalse(self.sent)
        attempt, = json.loads(self.ledger.read_text())['attempts'].values()
        self.assertEqual(attempt['phase'], 'prewrite_refused')
        self.assertTrue(self.transport.retryable_zero_input(attempt))
        self.assertNotIn('provider_retry', attempt)
        self.wire_hook = lambda method: None
        self.now = self.deadline
        self.assertEqual(self.stream_step()['submit_phase'], 'submitted')
        self.assertEqual(self.sent, [('agent.prompt', 'fixture')])
        self.assertEqual(self.original, self.store.path.read_bytes())

    def test_stream_late_floor_on_fallback_preserves_authoritative_zero(self):
        self.stream_fixture()
        self.response = {'error': {'code': 'agent_not_found'}}
        self.wire_hook = lambda method: self.other_floor() if method == 'pane.send_input' else None
        row = self.stream_step()
        self.assertEqual(self.sent, [('agent.prompt', 'fixture')])
        attempt, = json.loads(self.ledger.read_text())['attempts'].values()
        self.assertTrue(self.transport.retryable_zero_input(attempt))
        self.assertEqual(attempt['wire_subattempts'][1]['phase'], 'prewrite_refused')
        self.assertEqual(attempt['wire_requests'], 1)
        self.assertEqual(row['recovery_reason'], 'provider_retry_server_floor')
        self.assertEqual(row['retry_at'], self.deadline)
        self.assertEqual(self.original, self.store.path.read_bytes())

    def test_stream_other_provider_is_independent(self):
        self.stream_fixture()
        self.other_floor('another')
        self.assertEqual(self.stream_step()['submit_phase'], 'submitted')
        self.assertEqual(self.sent, [('agent.prompt', 'fixture')])
        self.assertEqual(self.original, self.store.path.read_bytes())

    def test_stream_no_native_provider_has_no_lookup_or_budget(self):
        self.stream_fixture()
        self.turn.pop('model_provider')
        with patch.object(self.store, 'check_server_floor') as lookup:
            self.assertEqual(self.stream_step()['submit_phase'], 'submitted')
            lookup.assert_not_called()
        self.assertFalse(self.store.path.exists())

    def test_stream_goal_resume_keeps_separate_route(self):
        self.stream_fixture()
        self.other_floor()
        self.turn['native_selection_source'] = 'independent_optional_legacy_reader'
        self.goal.update(status='blocked', session_id=self.sid, goal_id=str(uuid4()))
        self.assertEqual(self.stream_step()['submit_phase'], 'submitted')
        self.assertEqual(self.sent, [('agent.prompt', '/goal resume')])
        self.assertEqual(self.original, self.store.path.read_bytes())

    def test_stream_ledger_read_error_prevents_input_until_readable(self):
        self.stream_fixture()
        with patch.object(self.store, 'check_server_floor', side_effect=sqlite3.OperationalError('busy')):
            self.assertEqual(self.stream_step()['recovery_reason'], 'provider_retry_ledger_unavailable')
        self.assertFalse(self.ledger.exists())
        self.assertFalse(self.sent)
        self.assertEqual(self.stream_step()['submit_phase'], 'submitted')
        self.assertFalse(self.store.path.exists())

    def test_stream_read_failure_at_commit_is_safe_to_retry(self):
        self.stream_fixture()
        first = self.store.check_server_floor('test')
        with patch.object(self.store, 'check_server_floor', side_effect=[first, sqlite3.OperationalError('busy')]):
            self.assertEqual(self.stream_step()['recovery_reason'], 'provider_retry_ledger_unavailable')
        self.assertFalse(self.sent)
        attempt, = json.loads(self.ledger.read_text())['attempts'].values()
        self.assertTrue(self.transport.retryable_zero_input(attempt))
        self.now += 2
        self.assertEqual(self.stream_step()['submit_phase'], 'submitted')
        self.assertEqual(self.sent, [('agent.prompt', 'fixture')])
        self.assertFalse(self.store.path.exists())

    def test_stream_unknown_stays_consumed_after_deadline(self):
        self.stream_fixture()
        self.response = {'error': {'code': 'unknown'}}
        self.assertEqual(self.stream_step()['submit_phase'], 'write_unknown')
        self.other_floor()
        self.now = self.deadline + 1
        self.assertEqual(self.stream_step()['submit_phase'], 'pending')
        self.assertEqual(self.sent, [('agent.prompt', 'fixture')])
        self.assertEqual(self.original, self.store.path.read_bytes())
