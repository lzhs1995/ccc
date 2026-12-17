"""The paired cmux watcher must respect wire deadlines independently of Herdr."""
from contextlib import closing
from datetime import datetime, timezone
from importlib import import_module
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'integrations/herdr/runtime'


class OuterRetry(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.public = import_module('cmux_codex_watch')
        self.enter_context(patch.dict(sys.modules))
        self.enter_context(patch.object(sys, 'path', [str(RUNTIME)] + sys.path))
        for name in list(sys.modules):
            if name.startswith(('ccc_', 'claude_')) or name == 'cmux_codex_watch':
                del sys.modules[name]
        self.retry = import_module('ccc_provider_retry')
        self.watch = import_module('cmux_codex_watch')
        self.goal = import_module('ccc_codex_goal')
        self.scope = import_module('ccc_guard_scope')
        self.queue = import_module('ccc_codex_queue')
        self.sid, self.tid = str(uuid4()), str(uuid4())
        self.target = dict(surface_id='SURFACE', workspace_id='WORKSPACE')
        self.at = 1700000100.5
        self.now = self.at + 1
        self.enter_context(patch('time.time', side_effect=lambda: self.now))
        self.path = self.home / 'sessions' / ('rollout-' + self.sid + '.jsonl')
        self.path.parent.mkdir()
        self.lock = self.home / 'thread-writer-locks' / (self.sid + '.lock')
        self.lock.parent.mkdir()
        self.lock.touch()
        self.db = self.home / 'logs_2.sqlite'
        with closing(sqlite3.connect(self.db)) as con:
            con.executescript('''
                CREATE TABLE logs(id INTEGER PRIMARY KEY, ts INTEGER, ts_nanos INTEGER,
                    thread_id TEXT, level TEXT, target TEXT, module_path TEXT, file TEXT,
                    feedback_log_body TEXT);
                CREATE INDEX idx_logs_thread_id_ts ON logs(thread_id, ts DESC, ts_nanos DESC, id DESC);
            ''')
        self.process = dict(pid=101, birth=[100, 1], process_start=100, surface_id='SURFACE',
                            environment_workspace_id='WORKSPACE', remote=False, backend=False)
        self.enter_context(patch.object(self.scope, 'process', return_value=self.process))
        self.enter_context(patch.object(self.scope, 'birth', return_value=self.process['birth']))
        self.args = self.enter_context(patch.object(self.scope, 'arguments', return_value=(['codex'], {})))
        self.files = {self.lock: dict(device=self.lock.stat().st_dev, inode=self.lock.stat().st_ino)}
        self.enter_context(patch.object(self.queue, 'process_writable_files', return_value=self.files))
        self.owner = self.watch.WatchDaemon.__new__(self.watch.WatchDaemon)
        self.owner.codex_queue_recovery = SimpleNamespace(current_turn=Mock(), guard_config_path=None)
        self.store = self.retry.ProviderRetryStore(self.home / 'budget.sqlite', clock=lambda: self.now, jitter=lambda: 0)
        self.owner._provider_retry = self.store
        self.runtime = self.watch.TargetRuntime()
        self.state = SimpleNamespace(error_type='rate_limit')
        self.new_turn()

    def enter_context(self, ctx):
        result = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        return result

    def new_turn(self):
        error = dict(message='exceeded retry limit, last status: 429 Too Many Requests',
                     codex_error_info=dict(response_too_many_failed_attempts=dict(http_status_code=429)))
        stamp = datetime.fromtimestamp(self.at, timezone.utc).isoformat()
        meta = dict(type='session_meta', payload=dict(id=self.sid, model_provider='fixture'))
        terminal = dict(type='event_msg', timestamp=stamp,
                        payload=dict(type='task_complete', turn_id=self.tid, error=error))
        self.path.write_text(json.dumps(meta) + '\n' + json.dumps(terminal) + '\n')
        snap = self.queue.task_snapshot(self.path, self.sid)
        self.turn = dict(snap, pid=101, birth=[100, 1], process_start=100, session_id=self.sid,
                         transcript_path=str(self.path))
        self.owner.codex_queue_recovery.current_turn.return_value = self.turn

    def http(self, *, delay=45, terminal=True, sid=None, tid=None):
        sid, tid = sid or self.sid, tid or self.tid
        spans = 'session_loop{thread_id=' + sid + '}:run_turn{conversation.id=' + sid + ' turn.id=' + tid + '}'
        headers = json.dumps({'Retry-After': str(delay)} if delay is not None else {})
        text = (spans + ':endpoint_session.stream_encoded_json_with{http.method=POST api.path="/responses"}'
                ': Request completed method=POST url=https://service.example/v1/responses '
                'status=429 Too Many Requests headers=' + headers + ' version=HTTP/2.0')
        rows = [('DEBUG', 'codex_http_client::client', 'http-client/src/client.rs', 250000000, text)]
        if terminal:
            rows.append(('INFO', 'codex_core::session::turn', 'core/src/session/turn.rs', 450000000,
                         spans + ': Turn error: ' + self.turn['error']['message']))
        with closing(sqlite3.connect(self.db)) as con:
            for level, tag, file, ns, body in rows:
                con.execute('INSERT INTO logs VALUES (NULL,?,?,?,?,?,?,?,?)',
                            (int(self.at), ns, sid, level, tag, tag, file, body))
            con.commit()

    def check(self, attempt=None, state=True):
        return self.owner._provider_retry_gate(self.target, self.runtime, self.state if state else None,
                                               attempt=attempt, dry_run=attempt is None)

    def ordinary_disconnect(self):
        self.turn.update(model_provider='fixture', kind='task_complete',
                         error={'message': 'stream disconnected before completion: network error'})
        self.state = SimpleNamespace(error_type='stream', message_kind='codex')

    def other_deadline(self):
        cutoff = self.now + 45
        writer = self.retry.ProviderRetryStore(self.store.path, clock=lambda: self.now)
        writer.observe(str(uuid4()), 'fixture', str(uuid4()), 'rate_limit', '429 Too Many Requests',
                       self.at, server_floor=cutoff, herdr_429=True)
        return cutoff

    def test_stream_observes_late_floor_without_using_a_budget(self):
        self.ordinary_disconnect()
        self.assertTrue(self.check())
        self.assertFalse(self.store.path.exists())
        cutoff = self.other_deadline()
        before = self.store.path.read_bytes()
        self.assertFalse(self.check('same-attempt'))
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], cutoff)
        self.assertEqual(self.runtime.provider_retry_status['reason_code'], 'provider_retry_server_floor')
        self.now = cutoff - .001
        self.assertFalse(self.check())
        self.now = cutoff
        self.assertTrue(self.check('same-attempt'))
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_stream_no_unrelated_provider_or_unknown_binding_hold(self):
        self.ordinary_disconnect()
        self.other_deadline()
        self.turn['model_provider'] = 'different'
        self.assertTrue(self.check())
        self.turn.pop('model_provider')
        self.assertTrue(self.check())

    def test_stream_busy_ledger_does_not_authorize_input(self):
        self.ordinary_disconnect()
        with patch.object(self.store, 'check_server_floor', side_effect=sqlite3.OperationalError('busy')):
            self.assertFalse(self.check('same-attempt'))
        self.assertEqual(self.runtime.provider_retry_status['reason_code'], 'provider_retry_ledger_unavailable')
        self.assertTrue(self.check('same-attempt'))

    def test_queue_with_only_native_429_status_observes_wire_floor(self):
        self.turn['error']['message'] = 'busy'
        rows = self.path.read_text().splitlines()
        event = json.loads(rows[-1])
        event['payload']['error'] = self.turn['error']
        self.path.write_text(rows[0] + chr(10) + json.dumps(event) + chr(10))
        self.turn.update(self.queue.task_snapshot(self.path, self.sid))
        self.http()
        self.assertFalse(self.check('queue:one', state=False))
        due = int(self.at) + 45.25
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], due)
        self.now = due
        self.assertTrue(self.check('queue:one', state=False))
        self.assertFalse(self.check('queue:two', state=False))

    def test_queue_rate_limit_without_locator_honors_text_deadline(self):
        self.turn.pop('transcript_path')
        self.turn['error']['message'] = 'Retry-After: 120'
        self.assertFalse(self.check('queue:one', state=False))
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], self.at + 120)
        self.now = self.at + 120
        self.assertTrue(self.check('queue:one', state=False))
        self.assertFalse(self.check('queue:two', state=False))

    def test_raw_status_429_reaches_both_queues_only_for_current_error(self):
        from ccc_codex_queue import _retryable_completed_error
        banner = 'unexpected status 429 Too Many Requests'
        for test in (self.public._retryable_completed_error, _retryable_completed_error):
            for message in (banner, banner + chr(10) + 'Retry-After: 120',
                            '{"error":{"code":"rate_limit_exceeded"}}'):
                with self.subTest(message=message):
                    self.assertTrue(test({'message': message}))
            for message in ('Example: ' + banner, 'discuss ' + banner, 'last status: 429',
                            banner + ' in the manual', banner + ': insufficient balance'):
                with self.subTest(message=message):
                    self.assertFalse(test({'message': message}))

    def test_contradictory_native_status_never_falls_back_to_a_retry(self):
        self.enter_context(patch.object(sys, 'path', [str(RUNTIME.parent / 'guard')] + sys.path))
        herdr = import_module('ccc_herdr_codex')
        endpoint = dict(cmux_workspace_id='WORKSPACE', cmux_surface_id='SURFACE')
        messages = [('unexpected status 409 Conflict: Resource already exists', 429),
                    ('unexpected status 409 Conflict: demo: Upstream request failed, '
                     'url: https://example.org/v1/responses', 429),
                    ('unexpected status 409 Conflict: demo: Upstream request failed, '
                     'url: http://localhost:3000/v1/responses', 429),
                    ('status code: 409 Conflict', 429), ('HTTP/2 404 Not Found', 429),
                    ('unexpected status code 40\n8 timeout', 429),
                    ('unknown status code: 405', 429), ('HTTP 402', 429),
                    ('unexpected status 503 Service Unavailable', 429),
                    ('HTTP 429', 403), ('HTTP/1.1 429', 409), ('HTTP 429', 409),
                    ('unexpected status 429', 401), ('last status: 429', 409),
                    ('unexpected status 429 Too Many Requests, HTTP 403', 429),
                    ('exceeded retry limit, last status: 429 Too Many Requests', 412)]
        for message, status in messages:
            for key, name, field in [('codex_error_info', 'http_connection_failed', 'http_status_code'),
                                     ('codexErrorInfo', 'responseTooManyFailedAttempts', 'httpStatusCode')]:
                with self.subTest(message=message, status=status, field=field):
                    error = {'message': message, key: {name: {field: status}}}
                    turn = dict(self.turn, error=error)
                    self.assertIn(self.retry.native_rate_limit_kind(error), self.retry.BLOCKED)
                    self.assertFalse(self.queue._retryable_completed_error(error))
                    self.assertFalse(self.public._retryable_completed_error(error))
                    self.assertFalse(self.retry._structured_429(turn))
                    self.assertIn(self.owner._resolved_native_error(self.target, turn), self.retry.BLOCKED)
                    self.assertFalse(herdr.native_admission(endpoint, self.process, turn, {'status': 'absent'})[0])

    def test_native_rate_limit_preserves_sparse_banners_and_non_status_numbers(self):
        for text in ('', 'busy', 'Retry-After: 120', 'HTTP/2 429', 'last status: 429',
                     'unexpected status 429 Too Many Requests, request id: demo-409',
                     'HTTP 429 Too Many Requests, url: http://127.0.0.1:409/v1/responses'):
            with self.subTest(text=text):
                error = dict(self.turn['error'], message=text)
                self.assertEqual(self.retry.native_rate_limit_kind(error), 'rate_limit')
                self.assertTrue(self.queue._retryable_completed_error(error))
                self.assertTrue(self.public._retryable_completed_error(error))

    def test_rate_limit_status_variants_and_conflicts(self):
        banner = 'exceeded retry limit, last status: 429 Too Many Requests'
        for key, cause, field in [('codex_error_info', 'http_connection_failed', 'http_status_code'),
                                  ('codexErrorInfo', 'httpConnectionFailed', 'httpStatusCode'),
                                  ('codexErrorInfo', 'responseTooManyFailedAttempts', 'httpStatusCode'),
                                  ('codex_error_info', 'response_too_many_failed_attempts', 'http_status_code')]:
            for status in (429, 400, 401, 403, 413, 500, '429', True, None):
                with self.subTest(cause=cause, status=status):
                    allowed = type(status) is int and status == 429
                    err = {key: {cause: {field: status}}, 'message': 'busy' if allowed else banner}
                    self.assertEqual(self.queue._retryable_completed_error(err), allowed)
                    self.assertEqual(self.public._retryable_completed_error(err), allowed)
                    self.assertEqual(self.retry._structured_429(dict(self.turn, error=err)), allowed)
                    kind = self.owner._resolved_native_error(self.target, dict(self.turn, error=err))
                    self.assertEqual(kind == 'rate_limit', allowed)
        for message in ('HTTP 401 Unauthorized', '{"error":{"code":"insufficient_quota"}}',
                        'unexpected status 403 Forbidden', 'Example: ' + banner, 'insufficient balance'):
            err = dict(self.turn['error'], message=message)
            self.assertFalse(self.queue._retryable_completed_error(err))
            self.assertFalse(self.public._retryable_completed_error(err))
        mixed = dict(self.turn['error'], codexErrorInfo={'httpConnectionFailed': {'httpStatusCode': 401}})
        self.assertFalse(self.queue._retryable_completed_error(mixed))
        self.assertFalse(self.public._retryable_completed_error(mixed))
        self.assertFalse(self.retry._structured_429(dict(self.turn, error=mixed)))

    def test_deadline_survives_reopen_and_rechecks_same_attempt(self):
        self.http()
        self.assertFalse(self.check())
        due = int(self.at) + 45.25
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], due)
        self.owner._provider_retry = self.retry.ProviderRetryStore(self.store.path, clock=lambda: self.now)
        self.now = due - .001
        self.assertFalse(self.check('one', state=False))
        self.now = due
        self.assertTrue(self.check('one'))
        self.assertTrue(self.check('one', state=False))
        self.assertFalse(self.check('two'))
        self.http(delay=65)
        self.assertFalse(self.check('one'))
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], due + 20)

    def test_pending_does_not_reserve_and_missing_known_db_cannot_release(self):
        self.http(delay=None, terminal=False)
        self.assertFalse(self.check('one'))
        self.assertFalse(self.store.path.exists())
        self.assertEqual(self.runtime.provider_retry_status['reason_code'], 'provider_retry_http_receipt_pending')
        self.now += 300
        self.db.rename(self.home / 'offline')
        self.assertFalse(self.check('one'))
        self.assertFalse(self.store.path.exists())
        (self.home / 'offline').rename(self.db)
        self.http(delay=None)
        self.assertTrue(self.check('one'))

    def test_repeated_429_has_stable_delay_without_header(self):
        self.http(delay=None)
        self.assertTrue(self.check('first'))
        self.at += 2
        self.now += 2
        self.tid = str(uuid4())
        self.new_turn()
        self.http(delay=None)
        for _ in range(2):
            self.assertFalse(self.check('second'))
            self.assertEqual(self.runtime.provider_retry_status['retry_at'], self.at + 15)
        self.now = self.at + 15
        self.assertTrue(self.check('second'))

    def test_explicit_sqlite_home_reads_only_selected_database(self):
        other = self.home / 'separate'
        other.mkdir()
        self.db = self.db.rename(other / self.db.name)
        self.args.return_value = (['codex', '-c', 'sqlite_home=' + json.dumps(str(other))], {})
        self.http()
        self.assertFalse(self.check('one'))
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], int(self.at) + 45.25)

    def test_wrong_thread_and_turn_do_not_set_server_floor(self):
        self.http(sid=str(uuid4()))
        self.http(tid=str(uuid4()))
        self.http(delay=None)
        self.assertTrue(self.check('one'))

    def test_legacy_omits_unproven_native_lookup(self):
        self.turn.pop('transcript_path')
        self.turn.pop('birth')
        self.http()
        self.assertTrue(self.check('one'))

    def test_changed_writer_or_current_turn_prohibits_reservation(self):
        self.http(delay=None)
        self.process['surface_id'] = 'elsewhere'
        self.assertFalse(self.check('one'))
        self.process['surface_id'] = 'SURFACE'
        self.owner.codex_queue_recovery.current_turn.side_effect = [self.turn, dict(self.turn, kind='user_message')]
        self.assertFalse(self.check('one'))
        self.assertFalse(self.store.path.exists())

    def test_non_429_never_scans_http_log(self):
        self.turn.update(error={'message': 'stream disconnected before completion: idle timeout waiting for SSE'})
        self.state.error_type = 'sse_idle_timeout'
        with patch.object(self.scope, 'process', side_effect=AssertionError('unexpected lookup')):
            self.assertTrue(self.check('one'))

    def test_published_floor_is_not_lost_on_changed_snapshot_or_ledger_failure(self):
        self.http()
        self.owner.codex_queue_recovery.current_turn.side_effect = [self.turn, dict(self.turn, kind='unknown')]
        self.assertFalse(self.check('one'))
        self.owner.codex_queue_recovery.current_turn.side_effect = None
        self.db.rename(self.home / 'offline')
        self.assertFalse(self.check('one'))
        (self.home / 'offline').rename(self.db)
        with patch.object(self.store, 'observe', side_effect=sqlite3.OperationalError('busy')):
            self.assertFalse(self.check('one'))
        self.assertTrue(self.owner.codex_http_pending)
        self.assertFalse(self.check('one'))
        self.assertFalse(self.owner.codex_http_pending)
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], int(self.at) + 45.25)

    def test_pending_cannot_fall_back_to_legacy_or_another_process(self):
        self.http(delay=None, terminal=False)
        self.assertFalse(self.check('one'))
        for field in ('transcript_path', 'birth'):
            saved = self.turn.pop(field)
            self.assertFalse(self.check('one'))
            self.turn[field] = saved
        self.turn['birth'] = self.process['birth'] = [100, 2]
        self.http(delay=None)
        with patch.object(self.scope, 'birth', return_value=[100, 2]):
            self.assertFalse(self.check('one'))
        self.assertFalse(self.store.path.exists())

    def test_native_goal_uses_failure_time_instead_of_old_goal_revision(self):
        self.http()
        proof = dict(self.turn, kind='goal_blocked', at=self.at - 600, goal_id=str(uuid4()),
                     native_evidence={'path': str(self.path), 'snapshot': self.queue.task_snapshot(self.path, self.sid),
                                      'identity': dict(device=self.path.stat().st_dev, inode=self.path.stat().st_ino)})
        self.owner.codex_queue_recovery.current_turn.return_value = {'kind': 'unknown'}
        self.owner._current_blocked_goal = Mock(return_value=proof)
        self.assertFalse(self.check('one'))
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], int(self.at) + 45.25)
        proof['native_evidence']['identity']['inode'] += 1
        self.now += 60
        self.assertFalse(self.check('one'))

    def test_shared_writer_must_remain_bound_to_the_same_turn(self):
        self.http()
        shared = import_module('ccc_shared_codex_turn')
        self.turn['shared_writer'] = {'pid': 302, 'birth': [100, 1]}
        proof = dict(writer_pid=302, writer_birth=[100, 1], path=self.path)
        with patch.object(shared, 'binding_for_turn', side_effect=[proof, None]):
            self.assertFalse(self.check('one'))
            self.assertFalse(self.store.path.exists())
        with patch.object(shared, 'binding_for_turn', return_value=proof), patch.object(
                self.goal, 'writer_files', return_value=self.files) as files:
            self.assertFalse(self.check('one'))
            self.assertEqual([call.args for call in files.call_args_list], [(302,), (302,)])
            self.assertEqual(self.runtime.provider_retry_status['retry_at'], int(self.at) + 45.25)

    def test_batch_backend_uses_open_slot_log_and_rollout_clock(self):
        self.process['backend'] = True
        other = self.home / 'slot'
        other.mkdir()
        self.db = self.db.rename(other / self.db.name)
        self.files[self.db] = dict(device=self.db.stat().st_dev, inode=self.db.stat().st_ino)
        self.http()
        self.args.return_value = (['codex', 'app-server', '--listen', 'stdio://', '-c',
                                   'sqlite_home=' + json.dumps(str(other))], {'CCC_GUARD_BACKEND': '1'})
        self.owner.codex_queue_recovery.guard_config_path = self.home / 'config.json'
        self.turn.pop('transcript_path')
        self.turn['at'] += .2
        self.turn['error'] = dict(message=self.turn['error']['message'], codexErrorInfo={
            'responseTooManyFailedAttempts': {'httpStatusCode': 429}})
        slot = dict(self.turn, turn_error=self.turn['error'], transcript=str(self.path))
        with patch.object(import_module('ccc_batch_guard'), 'binding', return_value=slot):
            self.assertFalse(self.check('one'))
            self.assertEqual(self.runtime.provider_retry_status['retry_at'], int(self.at) + 45.25)
            self.now += 46
            self.args.return_value[0][-1] = 'sqlite_home=' + json.dumps(str(self.home))
            self.assertFalse(self.check('one'))
            self.args.return_value[0][-1] = 'sqlite_home=' + json.dumps(str(other))
            self.assertTrue(self.check('one'))

    def prompt_grid(self, text='', top=None, bottom=None, newer=''):
        width = 80
        border = '─' * width
        top = border if top is None else top
        bottom = border if bottom is None else bottom
        rows = ['■ ' + self.turn['error']['message'], newer, '', top, '› ' + text, bottom, '  gpt-5.4 default']
        spans = [dict(row=i, column=0, text=line, cell_width=len(line), style_id=0)
                 for i, line in enumerate(rows) if i != 4 and line]
        spans.append(dict(row=4, column=0, text='› ', cell_width=2, style_id=1))
        spans.append(dict(row=4, column=2, text=(text or 'Ask Codex to do anything').ljust(width - 2),
                          cell_width=width - 2, style_id=1 if text else 2))
        raw = dict(format='cmux.render-grid.v1', surface_id='SURFACE', rows=len(rows), columns=width,
                   full=True, anchor='screen', cursor=dict(row=4, column=2 + len(text), visible=True),
                   row_spans=spans, styles=[dict(id=i, background='bg' if i else 'other', faint=i==2)
                                            for i in range(3)])
        return raw

    def default_goal(self, text='', choice='', footer='Goal stalled (/goal resume)', **options):
        raw = self.prompt_grid(text=text, **options)
        raw.update(terminal_background='bg', rows=8)
        raw['styles'].append(dict(id=3, background='bg', bold=True, inverse=True))
        for style in raw['styles']:
            style.update(background='bg', background_source='default')
        if choice:
            raw['row_spans'].append(dict(row=2, column=0, cell_width=80, text=choice.ljust(80), style_id=3))
        raw['row_spans'].append(dict(row=7, column=0, cell_width=80, text=footer.rjust(80), style_id=0))
        return raw

    def test_default_background_native_borders_and_goal_suggestion(self):
        watch = self.watch
        def boundary(raw, draft):
            return watch._goal_boundary_signature(watch.Grid.from_rpc(raw, 'SURFACE'), draft=draft)
        idle = self.default_goal(footer='← for agents    Goal stalled (/goal resume) · ⚠ 2 warnings · f2 to view')
        sign = boundary(idle, False)
        self.assertIsNotNone(sign)
        draft = self.default_goal('/goal resume', '› resume')
        self.assertEqual(sign, boundary(draft, True))
        self.assertIsNone(boundary(draft, False))
        self.assertIsNone(boundary(idle, True))

    def test_default_goal_menu_change_vetoes_last_enter_check(self):
        watch = self.watch
        def raw(text):
            return self.default_goal(text, '› resume' if text else '')
        def grid(choice):
            return watch.Grid.from_rpc(self.default_goal('/goal resume', choice), 'SURFACE')
        a, b = grid('› resume'), grid('')
        self.assertNotEqual(watch._goal_composer_signature(a), watch._goal_composer_signature(b))
        self.assertEqual(watch._goal_boundary_signature(a, draft=True),
                         watch._goal_boundary_signature(b, draft=True))
        sequence = [raw('/goal resume'), raw('/goal resume')]
        original = self.prompt_grid
        def before_write(text):
            with patch.object(self, 'prompt_grid', original):
                return self.default_goal(text)
        with patch.object(self, 'prompt_grid', before_write):
            self.assertEqual(self.run_goal_frames(sequence), 2)

    def test_default_background_preserves_input_and_menu_vetoes(self):
        def deny(raw, draft=False):
            grid = self.watch.Grid.from_rpc(raw, 'SURFACE')
            self.assertIsNone(self.watch._goal_boundary_signature(grid, draft=draft))
        for options in [dict(choice='› resume'), dict(footer='Goal paused'), dict(top='─' * 79),
                        dict(bottom=''), dict(text='my draft'), dict(text='/goal resume'),
                        dict(footer='Confirm Goal stalled (/goal resume)'), dict(footer='')]:
            with self.subTest(options=options):
                deny(self.default_goal(**options))
        for choice in ('› confirm', '› resume now', '› resume   extra'):
            deny(self.default_goal('/goal resume', choice), True)
        for change in [dict(inverse=False), dict(bold=False), dict(faint=True), dict(invisible=True)]:
            raw = self.default_goal('/goal resume', '› resume')
            raw['styles'][3].update(change)
            deny(raw, True)
        for key, value in [('background_source', 'rgb'), ('background_source', None), ('blink', True)]:
            raw = self.default_goal()
            raw['styles'][0][key] = value
            deny(raw)
        raw = self.default_goal()
        del raw['terminal_background']
        deny(raw)
        raw = self.default_goal()
        raw['row_spans'].append(dict(row=2, column=0, cell_width=4, text='keep', style_id=0))
        deny(raw)
        raw = self.default_goal()
        next(s for s in raw['row_spans'] if s['row']==4 and s['column']==2)['text'] = 'dim draft'.ljust(78)
        deny(raw)
        raw = self.default_goal('draft')
        raw['cursor']['column'] = 2
        deny(raw)
        raw = self.default_goal('/goal resume', '› resume', newer='› delete')
        deny(raw, True)

    def test_bordered_codex_prompt_never_ignores_new_transcript_or_draft(self):
        border = '─' * 80
        def classify(module=self.watch, **kwargs):
            grid = module.Grid.from_rpc(self.prompt_grid(**kwargs), 'SURFACE')
            return module.classify_grid(grid).kind, grid
        for module in [self.watch, self.public]:
            self.assertEqual(classify(module=module)[0], 'recoverable_error')
            for bad in [dict(bottom=''), dict(top=border[:-1]), dict(newer='• response'), dict(text='draft')]:
                self.assertNotEqual(classify(module=module, **bad)[0], 'recoverable_error')
        empty = self.watch._goal_boundary_signature(classify()[1], draft=False)
        self.assertIsNotNone(empty)
        self.assertEqual(empty, self.watch._goal_boundary_signature(classify(text='/goal resume')[1], draft=True))
        for bad in [dict(bottom=''), dict(top=border[:-1]), dict(text='draft')]:
            self.assertIsNone(self.watch._goal_boundary_signature(classify(**bad)[1], draft=False))

    def goal_route(self, message, *, change=None, occupied=False, reserved=False):
        compact = import_module('ccc_compact_guard')
        error = {'message': message}
        turn = dict(self.turn, error=error)
        snapshot = {k: turn[k] for k in ('kind', 'turn_id', 'error', 'signature', 'terminal_tail', 'at')}
        goal = dict(kind='goal_blocked', session_id=self.sid, turn_id=self.tid, at=self.at - 20,
                    goal_id='goal', goal_status='blocked', pid=101, birth=turn['birth'], error=error,
                    proof_source='native_failed_eof_v1', native_evidence={'snapshot': snapshot})
        if change:
            change(goal, turn)
        self.owner.config_path = self.home / 'config.json'
        self.owner._current_blocked_goal = Mock(return_value=goal)
        self.owner._network_turn_ready = Mock(return_value=True)
        self.owner._record_state = Mock()
        self.owner.codex_queue_recovery = SimpleNamespace(current_turn=Mock(return_value=turn),
            _open_process_turn=Mock(), blocks_turn=Mock(return_value=False))
        kind = self.watch._match_error_block(message)
        self.assertIsNotNone(kind)
        state = self.watch.ScreenState('composer_busy' if occupied else 'recoverable_error',
            error_type=kind, message_kind='codex', native_goal_stalled=True, native_goal_only=occupied)
        with patch.object(compact, 'inspect', return_value={}), patch.object(compact, 'status', return_value=None), \
                patch.object(self.goal, 'goal_state_for_turn', return_value={'status': 'blocked'}):
            return self.owner._codex_turn_ready(self.target, self.runtime, state, reserved=reserved)

    def test_terminal_goal_uses_original_goal_route(self):
        for text in ('unexpected status 409 Conflict: demo-paid: Upstream request failed, url: http://127.0.0.1:3505/v1/responses',
                     'exceeded retry limit, last status: 429 Too Many Requests',
                     'unexpected status 503 Service Unavailable: Service temporarily unavailable',
                     'stream disconnected before completion: idle timeout waiting for SSE',
                     'stream disconnected before completion: Encrypted function output content could not be decrypted or decoded.',
                     'We’re currently experiencing high demand, which may cause temporary errors.'):
            with self.subTest(text=text):
                self.runtime = self.watch.TargetRuntime()
                self.assertTrue(self.goal_route(text))
                self.assertTrue(self.runtime.codex_goal_resume)
                self.assertTrue(self.runtime.codex_observed_turn_key.startswith(f'goal:{self.sid}:goal:{self.tid}:'))
                self.assertTrue(self.goal_route(text, reserved=True))
                self.assertFalse(self.goal_route(text, reserved=True, change=lambda g, t: g.update(goal_id='replaced')))

    def test_local_409_never_falls_back_to_plain_text_on_goal_drift(self):
        text = 'unexpected status 409 Conflict: demo-paid: Upstream request failed, url: http://127.0.0.1:3505/v1/responses'
        for change in (lambda g, t: g.update(session_id=str(uuid4())),
                       lambda g, t: g.update(turn_id=str(uuid4())),
                       lambda g, t: g.update(goal_status='paused'),
                       lambda g, t: g['native_evidence']['snapshot'].update(signature=[]),
                       lambda g, t: t.pop('terminal_tail')):
            with self.subTest(change=change):
                self.runtime = self.watch.TargetRuntime()
                self.assertFalse(self.goal_route(text, change=change))
                self.assertFalse(self.runtime.codex_goal_resume)
        self.runtime = self.watch.TargetRuntime()
        self.assertFalse(self.goal_route(text, occupied=True))
        self.assertFalse(self.runtime.codex_goal_resume)

    def test_goal_drift_never_falls_back_to_plain_text(self):
        text = 'stream disconnected before completion: idle timeout waiting for SSE'
        for change in (lambda g, t: g.update(session_id=str(uuid4())),
                       lambda g, t: g.update(turn_id=str(uuid4())),
                       lambda g, t: g.update(birth=[100, 2]),
                       lambda g, t: g.update(pid=103),
                       lambda g, t: g.update(goal_status='paused'),
                       lambda g, t: g.update(goal_id=''),
                       lambda g, t: g.update(error={'message': text, 'detail': 'changed'}),
                       lambda g, t: g['native_evidence']['snapshot'].update(signature=[1, 2, 3]),
                       lambda g, t: t.pop('terminal_tail')):
            with self.subTest(change=change):
                self.runtime = self.watch.TargetRuntime()
                self.assertFalse(self.goal_route(text, change=change))
                self.assertFalse(self.runtime.codex_goal_resume)
                self.assertFalse(self.store.path.exists())

    def test_goal_with_user_draft_is_not_a_send_candidate(self):
        text = 'exceeded retry limit, last status: 429 Too Many Requests'
        self.assertFalse(self.goal_route(text, occupied=True))
        self.assertFalse(self.runtime.codex_goal_resume)
        self.assertFalse(self.store.path.exists())

    def run_goal_frames(self, frames, *, final='/goal resume', success=False):
        watch = self.watch
        sock = SimpleNamespace(path='private', control_methods={'surface.send_text', 'surface.send_key'})
        client = watch.CmuxClient('/usr/bin/false', viewport_socket=sock)
        writes = []
        def authorize(message, *, frame_check):
            raw = self.prompt_grid(final if message is not None else '')
            return frame_check(watch.Grid.from_rpc(raw, 'SURFACE'))
        def write(method, params, **kwargs):
            if not client._input_guard_local.guards[id(client)]():
                raise watch.InputNotSentError('refused')
            writes.append((method, params.get('key') or params.get('text')))
            return {}
        client._control_rpc = write
        client.replay = Mock(side_effect=[self.prompt_grid(item) if isinstance(item, str) else item
                                          for item in frames])
        def run():
            client.resume_codex_goal('WORKSPACE', 'SURFACE', authorize=authorize)
        expected = [('surface.send_text', '/goal resume')]
        if success:
            run()
            expected.append(('surface.send_key', 'enter'))
        else:
            with self.assertRaises(watch.UncertainDeliveryError) as error:
                run()
            self.assertNotIn('paint_boundary_sha256', error.exception.goal_diagnostics)
        self.assertEqual(writes, expected)
        return client.replay.call_count

    def test_partial_paint_waits_for_two_complete_frames(self):
        seq = ['', '/', '/', '/goal', '/goal ', '/goal re', '/goal resume', '/goal resume']
        self.assertEqual(self.run_goal_frames(seq, success=True), len(seq))

    def test_partial_paint_stops_at_first_conflict(self):
        command = '/goal resume'
        misplaced = self.prompt_grid('/goal x')
        misplaced['cursor']['column'] = 7
        changed = self.prompt_grid('/goal')
        changed['styles'][0]['background'] = 'changed'
        for pair in [['/goal', '/'], [command, '/goal'], ['/', ''], [command, ''], ['/', 'user'],
                     ['/', '/goals'], ['/', misplaced], ['/', changed], ['/', self.prompt_grid('/goal', top='')]]:
            with self.subTest(pair=pair):
                self.assertEqual(self.run_goal_frames(pair + [command, command]), 2)
        self.assertEqual(self.run_goal_frames(['/', command, command], final='user draft'), 3)

    def test_reconnect_nested_complete_native_cards(self):
        for detail, expected in [
            ('idle timeout waiting for SSE', 'sse_idle_timeout'),
            ('Encrypted function output content could not be decrypted or decoded.', 'encrypted_function_output'),
            ('example: Service temporarily unavailable (503: you can retry your request)', 'http_503')]:
            message = 'stream disconnected before completion: ' + detail
            with self.subTest(detail=detail):
                block = '• Reconnecting… 1/5\n  └ ' + message
                self.assertEqual(self.watch._match_error_block(block), expected)
                self.assertIn(expected, self.watch.PROVIDER_REPEAT_ERROR_TYPES)
                self.assertNotEqual(self.watch._match_error_block(block + ' quoted'), expected)
                self.assertNotEqual(self.watch._match_error_block(block.replace('1/5', 'quote')), expected)
                self.assertEqual(self.watch._match_error_block(block + ' HTTP 403'), 'http_403')

    def test_original_goal_draft_recheck_only_after_an_uninterrupted_echo(self):
        self.check_retained_echo(conflict=False)

    def test_user_draft_permanently_cancels_retained_enter(self):
        self.check_retained_echo(conflict=True)

    def test_changed_boundary_cancels_retained_enter(self):
        self.check_retained_echo(conflict='boundary')

    def check_retained_echo(self, *, conflict):
        watch, owner, runtime = self.watch, self.owner, self.runtime
        msg = self.turn['error']['message']
        self.assertTrue(self.goal_route(msg))
        proof = owner._current_blocked_goal.return_value
        proof.update(process_start=100, model_provider='fixture')
        runtime.codex_goal_proof = dict(proof)
        runtime.codex_sent_turn_key = runtime.codex_observed_turn_key
        runtime.delivery_status = 'unknown'
        runtime.codex_input_phase = 'goal_native_pending'
        runtime.send_attempt_id = str(uuid4())
        identity = owner._current_codex_input_identity(self.target, runtime)
        frame = self.prompt_grid('/goal resume')
        grid = watch.Grid.from_rpc(frame, 'SURFACE')
        state = watch.classify_grid(grid)
        self.assertEqual(state.kind, 'composer_busy')
        proof_hash = hashlib.sha256(repr(watch._goal_boundary_signature(grid, draft=True)).encode()).hexdigest()
        observation = dict(command='/goal resume', enter_rpc_invoked=False, paint_boundary_sha256=proof_hash, paint_length=1)
        runtime.codex_goal_diagnostics = dict(attempt_id=runtime.send_attempt_id, turn_key=runtime.codex_sent_turn_key,
                                              identity=identity, observation=observation)
        owner._active_send_target = Mock(return_value=self.target)
        owner._provider_retry_gate = Mock(return_value=True)
        owner.config = dict(mode='armed')
        owner._config_mtime_ns = 2
        owner._save_delivery = Mock()
        sock = SimpleNamespace(path='private', control_methods={'surface.send_text', 'surface.send_key'})
        client = watch.CmuxClient('/usr/bin/false', viewport_socket=sock)
        client.workspace_tree = Mock(return_value={})
        client.replay = Mock(return_value=frame)
        writes = []
        def send(method, params, **kwargs):
            self.assertTrue(client._input_guard_local.guards[id(client)]())
            writes.append((method, params['key']))
            return {}
        client._control_rpc = send
        def attempt():
            return owner._resume_retained_goal_draft(self.target, runtime, state, client)
        compact = import_module('ccc_compact_guard')
        self.enter_context(patch.object(compact, 'inspect', return_value={}))
        self.enter_context(patch.object(compact, 'status', return_value=None))
        self.enter_context(patch.object(watch, 'find_main_surface', return_value=self.target))
        self.enter_context(patch.object(watch, 'is_dock_surface', return_value=False))
        self.enter_context(patch.object(watch, 'workspace_input_lock'))
        for change in [dict(enter_rpc_invoked=True), dict(paint_boundary_sha256=None)]:
            with patch.dict(observation, change):
                self.assertFalse(attempt())
        with patch.dict(identity, {'pid': 888}):
            self.assertFalse(attempt())
        self.assertEqual(writes, [])
        if conflict:
            if conflict == 'boundary':
                observation['paint_boundary_sha256'] = 'drift'
            else:
                client.replay.return_value = self.prompt_grid('user draft')
            self.assertFalse(attempt())
            self.assertTrue(runtime.codex_goal_diagnostics['echo_revoked'])
            client.replay.return_value = frame
            self.assertFalse(attempt())
            self.assertEqual(writes, [])
            return
        self.assertTrue(attempt())
        self.assertFalse(attempt())
        self.assertEqual(writes, [('surface.send_key', 'enter')])
        self.assertEqual(runtime.delivery_status, 'unknown')
        self.assertEqual(runtime.codex_goal_diagnostics['retained_submit']['status'], 'enter_acknowledged')
