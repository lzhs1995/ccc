"""Offline coverage of Codex's loopback Responses gateway 409."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / 'integrations/herdr/guard'
RUNTIME = ROOT / 'integrations/herdr/runtime'
BANNER = ('unexpected status 409 Conflict: demo-paid: Upstream request failed, url: '
          'http://127.0.0.1:3505/v1/responses')
KIND = 'http_409_upstream_failed'


class LocalGateway409Tests(unittest.TestCase):
    def run_variant(self, path, group):
        env = {**os.environ, 'PYTHONPATH': os.pathsep.join(map(str, (path, GUARD)))}
        check = subprocess.run([sys.executable, '-B', __file__, group], cwd=path,
                               env=env, text=True, capture_output=True, timeout=30)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_daemon_submits_once_for_original_409(self):
        from tests.test_watch import FakeClient, armed_daemon, grid_payload, visible_lines
        payload = grid_payload([], error=BANNER, columns=160)
        client = FakeClient(payload, chr(10).join(visible_lines(payload)))
        with tempfile.TemporaryDirectory() as tmp:
            daemon = armed_daemon(tmp, client)
            self.addCleanup(daemon._process_snapshots.close)
            turn = dict(kind='task_complete', pid=42, error=dict(message=BANNER),
                        session_id='s', turn_id='t', at=time.time()-5, signature=[1, 5, 1])
            daemon.codex_queue_recovery.current_turn = lambda _: dict(turn)
            daemon.process_once(client)
            self.assertEqual(client.sent, [('workspace-uuid', 'surface-uuid', '任务请继续')])
            runtime = daemon.runtime['surface-uuid']
            runtime.awaiting = False
            runtime.last_send_at = 0
            daemon.process_once(client)
            self.assertEqual(len(client.sent), 1)

    def test_public_cmux(self):
        self.run_variant(ROOT, 'cmux')

    def test_paired_runtime(self):
        self.run_variant(RUNTIME, 'paired')


def verify_batch_turn(queue, err):
    """Exercise the real EOF reader with isolated guard and process evidence."""
    import json
    import ccc_batch_guard
    from datetime import datetime, timezone
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        sessions = root / 'sessions'
        sessions.mkdir()
        recovery = queue.QueueRecovery(root / 'ledger', root / 'bindings', sessions, 'continue')
        recovery.guard_config_path = root / 'config'
        target = dict(workspace_id=str(uuid4()), surface_id=str(uuid4()))
        sid, tid = str(uuid4()), str(uuid4())
        path = sessions / ('rollout-' + sid + '.jsonl')
        now = time.time()
        guard = dict(target, pid=42, birth=[int(now)-1, 0], process_start=int(now)-1,
                     start_id=uuid4().hex, session_id=sid, turn_id=tid, turn_error=err,
                     transcript=str(path), at=now, kind='task_complete', in_scope=True,
                     active=False, pending_turn=False, backend_exited=False)
        header = dict(type='session_meta', payload=dict(id=sid, model_provider='fixture'))
        payload = dict(type='task_complete', turn_id=tid, error=err)
        def write(body, suffix=''):
            record = dict(type='event_msg', timestamp=datetime.fromtimestamp(now, timezone.utc).isoformat(),
                          payload=body)
            path.write_text(json.dumps(header) + '\n' + json.dumps(record) + '\n' + suffix)
        write(payload)
        identity = {path: dict(device=path.stat().st_dev, inode=path.stat().st_ino)}
        def read(current=guard, second=None, files=None):
            with patch.object(ccc_batch_guard, 'binding', side_effect=[current, second or current]), \
                 patch.object(queue, 'process_writable_files', side_effect=files or [identity, identity]) as seen:
                result = recovery.current_turn(target)
                assert all(c.args == (42,) and c.kwargs == {'identities': True} for c in seen.call_args_list)
                return result
        good = read()
        assert good['kind'] == 'task_complete' and good['terminal_tail']['end'] == path.stat().st_size
        assert good['session_id'] == sid and good['turn_id'] == tid and good['pid'] == 42
        assert good['model_provider'] == 'fixture' and good['error'] == err
        assert good['signature'] == [path.stat().st_ino, path.stat().st_size, path.stat().st_mtime_ns]
        for change in (dict(pid=43), dict(birth=[int(now)-1, 1]), dict(start_id='changed'),
                       dict(session_id=str(uuid4())), dict(turn_id=str(uuid4())), dict(active=True)):
            assert read(second=dict(guard, **change))['kind'] == 'unknown', change
        for change in (dict(transcript=None), dict(session_id=None), dict(session_id=str(uuid4())), dict(turn_id=str(uuid4())),
                       dict(active=True), dict(pending_turn=True), dict(in_scope=False), dict(birth=None), dict(at=0),
                       dict(turn_error=dict(err, codexErrorInfo={'responseTooManyFailedAttempts':
                           {'httpStatusCode': 401}}))):
            assert read(dict(guard, **change))['kind'] == 'unknown', change
        for files in ([{}], [identity, {}], [identity, {path: dict(device=0, inode=1)}]):
            assert read(files=files)['kind'] == 'unknown'
        for body, suffix in ((payload, '{'), (payload, json.dumps({'type': 'response_item',
                             'payload': {'type': 'message', 'role': 'user'}}) + '\n'),
                             (dict(payload, type='task_started'), ''),
                             (dict(payload, error=dict(message=err['message'].replace('3505', '3506'))), ''),
                             (dict(payload, error=dict(err, codex_error_info={
                                 'response_too_many_failed_attempts': {'http_status_code': 401}})), '')):
            write(body, suffix)
            assert read()['kind'] == 'unknown', body
        ordinary = read(dict(guard, turn_error={'message': 'unexpected status 503'}))
        assert ordinary['signature'] == [guard['start_id'], tid, now] and 'terminal_tail' not in ordinary


def verify_public_turn(watch, state, err):
    import dataclasses
    import ccc_codex_goal
    daemon = Mock()
    daemon.codex_queue_recovery.process_lookup.return_value = dict(agent_kind='codex', agent_pids=[42])
    daemon._network_turn_ready.return_value = True
    target = dict(surface_id='synthetic')
    stalled = dataclasses.replace(state, native_goal_stalled=True)
    native = dict(pid=42, kind='task_complete', error=err, session_id='s', turn_id='t',
                  signature=[1, 5, 1], at=100.12)
    goal = dict(pid=42, session_id='s', goal_id='g', turn_id='t', at=100.25, error=err)
    def ready(frame, runtime, turn=native, reserved=False):
        daemon.codex_queue_recovery.current_turn.return_value = turn
        return watch.WatchDaemon._codex_turn_ready(daemon, target, runtime, frame, reserved=reserved)
    with patch.object(ccc_codex_goal, 'blocked_goal', return_value=goal):
        for first, other in ((stalled, state), (state, stalled)):
            runtime = watch.TargetRuntime()
            assert ready(first, runtime)
            runtime.codex_sent_turn_key = runtime.codex_observed_turn_key
            runtime.delivery_status = 'sending'
            assert ready(first, runtime, reserved=True)
            assert not ready(other, runtime, reserved=True)
            runtime.codex_sent_turn_key = runtime.codex_observed_turn_key
            for phase in ('accepted', 'unknown', 'sending'):
                runtime.delivery_status = phase
                assert not ready(first, runtime)
                assert not ready(other, runtime)
        invalid = dict(err, codex_error_info={'response_too_many_failed_attempts': {'http_status_code': 401}})
        for torn in (None, dict(native, kind='task_started'), dict(native, signature=[]),
                     dict(native, error=invalid), dict(native, error={'message': 'unexpected status 503'}),
                     dict(native, session_id='new'), dict(native, turn_id='new'), dict(native, pid=43)):
            assert not ready(stalled, watch.TargetRuntime(), torn), torn


def verify_paired_turn(watch, state, turn):
    daemon = Mock()
    ready = watch.WatchDaemon._codex_turn_ready
    daemon._codex_terminal_tail_proven.side_effect = watch.WatchDaemon._codex_terminal_tail_proven
    daemon._resolved_native_error.side_effect = lambda t, data: watch.WatchDaemon._resolved_native_error(daemon, t, data)
    daemon._canonical_turn_identity.side_effect = watch.WatchDaemon._canonical_turn_identity
    daemon._codex_turn_key_identity.side_effect = watch.WatchDaemon._codex_turn_key_identity
    daemon._current_blocked_goal.return_value = None
    daemon.private_checks.select.return_value = False
    daemon._network_turn_ready.return_value = True
    daemon.codex_queue_recovery.blocks_turn.return_value = False
    daemon._unwritten_codex_attempt.return_value = False
    daemon._codex_duplicate_blocked.return_value = False
    target = dict(surface_id='synthetic')
    runtime = watch.TargetRuntime()
    reader = daemon.codex_queue_recovery.current_turn
    reader.return_value = turn
    with patch('ccc_compact_guard.inspect', return_value={}), patch('ccc_compact_guard.status', return_value=None), \
            patch('ccc_codex_goal.goal_state_for_turn', return_value={'status': 'absent'}):
        assert ready(daemon, target, runtime, state)
        runtime.codex_sent_turn_key = runtime.codex_observed_turn_key
        runtime.delivery_status = 'sending'
        assert ready(daemon, target, runtime, state, reserved=True)
        assert not ready(daemon, target, runtime, state)
        for changed in (dict(turn, terminal_tail=None), dict(turn, signature=[2, 5, 1]),
                        dict(turn, terminal_tail=dict(turn['terminal_tail'], sha256='b' * 64))):
            reader.reset_mock()
            reader.side_effect = [turn, turn, changed]
            assert not ready(daemon, target, runtime, state, reserved=True), changed
            assert reader.call_count == 3


def exercise(paired):
    import ccc_codex_queue as queue
    import ccc_provider_retry as retry
    import cmux_codex_watch as watch

    for empty in (None, {}, '', False, []):
        assert not queue._retryable_completed_error(empty)
        if paired:
            assert queue.native_retry_status_kind(empty) is None
    assert retry.structured_error_type(BANNER) == KIND
    assert retry.structured_error_type('■ ' + BANNER.replace('url: ', 'url:\n')) == KIND
    assert watch._match_error_block(BANNER.replace('Upstream', 'Upst\nream')) == KIND
    assert watch._match_error_block('■ ' + BANNER) == KIND
    for url in ('http://localhost:1234/v1/responses', 'http://[::1]:65535/v1/responses'):
        assert watch._match_error_block(BANNER.split('http://')[0] + url) == KIND
    for bad in (
        'example: ' + BANNER, BANNER + ' quoted', BANNER.replace('409', '408'),
        BANNER.replace('Upstream request failed', 'Resource already exists'),
        BANNER.replace('127.0.0.1', '127.0.0.1.example.test'),
        BANNER.replace('127.0.0.1', 'example.test'),
        BANNER.replace(':3505', ':65536'), BANNER.replace(':3505', ':0'),
        BANNER.replace('/v1/responses', '/v1/responses?extra=1'),
        BANNER.replace('/v1/responses', '/v1/chat/completions'),
    ):
        assert retry.structured_error_type(bad) != KIND, bad
        assert watch._match_error_block(bad) != KIND, bad
        assert not queue._retryable_completed_error({'message': bad}), bad
    err = {'message': BANNER}
    assert queue._retryable_completed_error(err)
    for status, allowed in ((409, True), (401, False), (403, False), (413, False),
                            (429, False), ('409', False), ('403', False), (None, False),
                            (True, False)):
        native = {**err, 'codex_error_info': {'response_too_many_failed_attempts': {'http_status_code': status}}}
        assert queue._retryable_completed_error(native) == allowed, status
    missing_status = {**err, 'codex_error_info': {'response_too_many_failed_attempts': {}}}
    assert queue._retryable_completed_error(missing_status)

    # The signed 0.177.3 TUI used http_connection_failed for the loopback
    # response. Both this form and the app-server variant are authoritative.
    for field, name, status_key in (
            ('codex_error_info', 'http_connection_failed', 'http_status_code'),
            ('codexErrorInfo', 'httpConnectionFailed', 'httpStatusCode'),
            ('codexErrorInfo', 'responseTooManyFailedAttempts', 'httpStatusCode')):
        for status in (409, 400, 401, 403, 429, 503, '409', False, None):
            sample = {**err, field: {name: {status_key: status}}}
            allowed = type(status) is int and status == 409
            assert queue._retryable_completed_error(sample) is allowed, sample
            if paired:
                assert (queue.native_retry_status_kind(sample) == KIND) is allowed, sample
    both = dict(err, codex_error_info={'http_connection_failed': {'http_status_code': 409},
                                       'response_too_many_failed_attempts': {'http_status_code': 401}})
    mixed = dict(err, codex_error_info={'http_connection_failed': {'http_status_code': 401}},
                 codexErrorInfo={'httpConnectionFailed': {'httpStatusCode': 409}})
    for mismatch in (both, mixed):
        assert not queue._retryable_completed_error(mismatch)

    def classify_composer(lines):
        spans = tuple(watch.Span(i, 0, max(1, len(line)), 1, line)
                      for i, line in enumerate(lines) if line)
        grid = watch.Grid(len(lines), 180, spans, {1: {}},
                          watch.Cursor(2, 2, True), tuple(lines), {})
        return watch.classify_grid(grid)

    footer = '12345678-1234-1234-1234-123456789abc · GPT-6-Astra medium fast'
    draft_lines = ('■ ' + BANNER, '', '› ', 'unfinished draft', '', footer,
                   '← for agents · ? for shortcuts · Plan mode')
    for draft in ('GPT-6 review this table', 'Context of this study',
                  '~/my unfinished draft', 'GPT-6-Astra medium fast · ~/work/project',
                  'Fast fixes', 'Plan mode please', 'Tip: do not submit'):
        for prompt in (('› ', '» ') if paired else ('› ',)):
            for gap in ((), ('',)):
                lines = ('■ ' + BANNER, '', prompt, *gap, draft, '', footer)
                observed = classify_composer(lines)
                assert observed.kind == 'composer_busy', (draft, observed.kind)
                if paired:
                    import ccc_herdr_codex as panel
                    assert not panel.screen_admission(chr(10).join(lines))[0], draft
    for draft in ('GPT-6 review this table', 'Context of this study',
                  '~/my unfinished draft', 'Fast fixes', 'Plan mode please',
                  'Tip: do not submit', 'review GPT-6',
                  'GPT-6-Astra medium fast · ~/work/project'):
        lines = ('■ ' + BANNER, '', '› ', draft, footer)
        observed = classify_composer(lines)
        assert observed.kind == 'composer_busy', (draft, observed.kind)
        if paired:
            import ccc_herdr_codex as panel
            assert not panel.screen_admission(chr(10).join(lines))[0], draft
    draft_state = classify_composer(draft_lines)
    assert draft_state.kind == 'composer_busy', (draft_state.kind, draft_state.reason)
    for lines in (
        ('■ ' + BANNER, '', '› ', '', '  GPT-6-Astra medium fast · ~/work/project'),
        ('■ ' + BANNER, '', '› ', 'GPT-6-Astra max fast · ~/work/15 · Context 0% used · Fast'),
        ('■ ' + BANNER, '', '› ', '← for agents · ? for shortcuts · Plan mode'),
        ('■ ' + BANNER, '', '› ', '', footer, '← for agents · ? for shortcuts · Plan mode'),
        ('■ ' + BANNER, '', '› ', '', 'GPT-6-Astra medium fast · ~/work/long/path',
         'Context 42% used · 258K window · Fast mode'),
    ):
        clean = classify_composer(lines)
        assert clean.kind == 'recoverable_error' and clean.error_type == KIND, (clean.kind, clean.reason)
    state = watch.ScreenState('recoverable_error', error_type=KIND, message_kind='codex')
    if not paired:
        daemon = Mock()
        daemon.codex_queue_recovery.current_turn.return_value = None
        assert not watch.WatchDaemon._codex_turn_ready(daemon, {}, Mock(), state)
        daemon.codex_queue_recovery.current_turn.return_value = dict(
            session_id='original', turn_id='original-turn', signature=[1, 5, 1],
            kind='task_complete', error=native)
        assert not watch.WatchDaemon._codex_turn_ready(daemon, {}, Mock(), state)
        verify_public_turn(watch, state, err)
    if paired:
        daemon = Mock()
        daemon._codex_terminal_tail_proven.side_effect = watch.WatchDaemon._codex_terminal_tail_proven
        daemon.codex_queue_recovery.current_turn.return_value = None
        assert not watch.WatchDaemon._codex_turn_ready(daemon, {}, Mock(), state)
        assert watch.WatchDaemon._resolved_native_error(Mock(), {}, {'error': native}) != KIND
        import ccc_herdr_codex as herdr
        now = time.time()
        process = dict(pid=42, birth=[int(now)-1, 0])
        turn = dict(process, session_id=str(uuid4()), turn_id=str(uuid4()),
                    kind='task_complete', at=now, error=err, signature=[1, 5, 1],
                    terminal_tail=dict(offset=0, end=5, sha256='a'*64))
        verify_batch_turn(queue, err)
        verify_paired_turn(watch, state, turn)
        endpoint = dict(cmux_workspace_id='test-workspace', cmux_surface_id='test-surface')
        assert herdr.native_admission(endpoint, process, turn, {'status': 'absent'}) == (True, None, KIND)
        assert not herdr.native_admission(endpoint, process, turn, {'status': 'paused'})[0]
        assert not herdr.native_admission(endpoint, process, dict(turn, terminal_tail=None), {'status': 'absent'})[0]
        assert not herdr.native_admission(endpoint, dict(process, pid=43), turn, {'status': 'absent'})[0]
        assert not herdr.native_admission(endpoint, process, dict(turn, error=native), {'status': 'absent'})[0]
        valid_status = {**err, 'codex_error_info': {
            'response_too_many_failed_attempts': {'http_status_code': 409}}}
        assert herdr.native_admission(
            endpoint, process, dict(turn, error=valid_status), {'status': 'absent'}) == (True, None, KIND)
        for status in ('409', '403', None, True):
            bad_native = {**err, 'codex_error_info': {
                'response_too_many_failed_attempts': {'http_status_code': status}}}
            assert not herdr.native_admission(
                endpoint, process, dict(turn, error=bad_native), {'status': 'absent'})[0], status
        for status in (401, 403, 413, 429, '409', '403', None, True):
            bad_native = {**err, 'codex_error_info': {
                'response_too_many_failed_attempts': {'http_status_code': status}}}
            assert not queue._retryable_completed_error(bad_native), status
        missing_status = {**err, 'codex_error_info': {'response_too_many_failed_attempts': {}}}
        assert queue._retryable_completed_error(missing_status)
        for lines in (
            ('■ ' + BANNER, '', '› ', 'unfinished draft', '', footer),
        ):
            screen, reason = herdr.screen_admission('\n'.join(lines))
            assert not screen and reason == 'user_draft_preserved', reason
        for lines in (
            ('■ ' + BANNER, '', '› ', '', '  GPT-6-Astra medium fast · ~/work/project'),
            ('■ ' + BANNER, '', '› ', '', footer, '← for agents · ? for shortcuts · Plan mode'),
        ):
            screen, reason = herdr.screen_admission('\n'.join(lines))
            assert screen, reason
        with tempfile.TemporaryDirectory() as work:
            turn['model_provider'] = 'test-provider'
            owner = Mock(codex_provider_retry=retry.ProviderRetryStore(Path(work) / 'ledger.sqlite',
                         clock=lambda: now, jitter=lambda: 0))
            row = {}
            assert not herdr._rate_limit_ready(owner, endpoint, turn, process, row, None, error_type=KIND)
            assert row['retry_at'] == now + 15
    assert KIND in retry.RETRYABLE and KIND not in retry.IMMEDIATE_RECOVERY
    tick = [100.0]
    with tempfile.TemporaryDirectory() as work:
        store = retry.ProviderRetryStore(Path(work) / 'ledger.sqlite', clock=lambda: tick[0], jitter=lambda: 0)
        evidence = store.observe('test-session', 'test-provider', 'turn-1', KIND, BANNER, 99.9)
        assert store.evaluate(evidence).retry_at == 115
        tick[0] = 115.0
        assert store.reserve(evidence, 'input-1')
        assert not store.reserve(evidence, 'duplicate')
        reopened = retry.ProviderRetryStore(Path(work) / 'ledger.sqlite', clock=lambda: tick[0], jitter=lambda: 0)
        assert not reopened.reserve(evidence, 'after-restart')
        again = reopened.observe('test-session', 'test-provider', 'turn-2', KIND, BANNER, 116)
        assert reopened.evaluate(again).retry_at == 145


if __name__ == '__main__':
    exercise(sys.argv[1] == 'paired')
