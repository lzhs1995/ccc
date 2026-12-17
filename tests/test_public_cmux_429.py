"""Offline legacy WatchDaemon 429 checks with synthetic viewports and a local ledger."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import ccc_codex_goal
import ccc_provider_retry as retry
import cmux_codex_watch as core
from tests.test_codex_status_chrome import ERRORS, status_payload, visible_text
from tests.test_watch import FakeClient, armed_daemon, grid_payload, span


class PublicCmuxRetryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.now = time.time()
        self.turn = dict(kind='task_complete', session_id='11111111-1111-4111-8111-111111111111',
                         turn_id='22222222-2222-4222-8222-222222222222', model_provider='example',
                         at=self.now - 50, pid=100, process_start=42, signature=[1, 2, 3],
                         error={'message': ERRORS['rate_limit'], 'codex_error_info': {
                             'response_too_many_failed_attempts': {'http_status_code': 429}}})
        self.probe = self.start(patch.object(retry, 'cmux_http_retry', create=True,
                                             return_value=(self.now + 30, True, {})))
        self.db = self.root / 'codex-provider-retry.sqlite3'

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def prepare(self, route='plain', error='rate_limit'):
        payload = status_payload(error)
        if route == 'goal':
            grid = payload['render_grid']
            grid['row_spans'].append(span(grid['cursor']['row'] + 2, 2, 'GPT-6-Astra · Goal stalled (/goal resume)', 1))
            self.start(patch.object(ccc_codex_goal, 'blocked_goal', return_value=dict(self.turn, goal_id='goal', kind='goal_blocked')))
        if route == 'queue':
            payload = grid_payload(['• Queued follow-up inputs', '  ↳ ' + core.MESSAGE,
                                    '  alt + up to edit last queued message'], error=ERRORS['rate_limit'])
        self.client = FakeClient(payload, visible_text(payload))
        self.client.resume_codex_goal = lambda wid, sid: self.client.send(wid, sid, '/goal resume')
        self.daemon = armed_daemon(self.root, self.client)
        self.addCleanup(self.daemon._process_snapshots.close)
        self.daemon._provider_retry = retry.ProviderRetryStore(self.db, clock=lambda: self.now, jitter=lambda: 0)
        self.recovery = self.daemon.codex_queue_recovery
        self.recovery.current_turn = Mock(return_value=self.turn)
        self.recovery.process_lookup = lambda _: {'agent_kind': 'codex', 'agent_pids': [100]}
        self.runtime = self.daemon.runtime.setdefault('surface-uuid', core.TargetRuntime())
        if route == 'queue':
            self.runtime.send_count, self.runtime.delivery_status = 1, 'confirmed'
            self.client.edit_codex_queued_prompt = Mock(side_effect=self.edit)
            self.client.send_key = Mock()

    def edit(self, workspace, surface):
        self.client.payload = grid_payload([], composer='busy')
        grid = self.client.payload['render_grid']
        draft = next(item for item in grid['row_spans'] if item['text'] == 'real user input')
        draft.update(text=core.MESSAGE, cell_width=len(core.MESSAGE) * 2)
        grid['cursor']['column'] = 2 + draft['cell_width']

    def cycle(self):
        self.recovery.next_probe.clear()
        self.daemon.process_once(self.client)

    def assert_count(self, expected):
        with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True)) as con:
            rows = con.execute('SELECT record FROM episodes').fetchall()
        self.assertEqual([json.loads(r[0])['count'] for r in rows], [expected])

    def test_plain_wait_survives_lost_header_then_reopens_once(self):
        self.prepare()
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.runtime.send_attempt_id, '')
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], self.now + 30)
        self.assert_count(0)
        self.probe.return_value = (0.0, True, {})
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.now += 31
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assert_count(1)

    def test_stalled_goal_requires_the_current_429_failure(self):
        self.prepare('goal')
        self.probe.return_value = (0.0, True, {})
        state = core.ScreenState('recoverable_error', message_kind='codex', error_type='rate_limit',
                                 native_goal_stalled=True)
        target = {'surface_id': 'surface-uuid', 'workspace_id': 'workspace-uuid'}
        changes = [dict(error=None), dict(error={}), dict(turn_id='other'), dict(session_id='other')]
        for code, reason in ((403, 'Forbidden'), (409, 'Conflict'), (503, 'Service Unavailable')):
            changes.append(dict(error={'message': f'unexpected status {code} {reason}'}))
            info = {'http_connection_failed': {'http_status_code': code}}
            for message in ('busy', ERRORS['rate_limit']):
                changes.append(dict(error={'message': message, 'codex_error_info': info}))
        for change in changes:
            with self.subTest(change=change):
                self.recovery.current_turn.return_value = dict(self.turn, **change)
                self.assertFalse(self.daemon._codex_turn_ready(target, self.runtime, state))
        self.probe.assert_not_called()

    def test_stalled_goal_rejects_changed_failure_under_workspace_lock(self):
        self.prepare('goal')
        self.probe.return_value = (0.0, True, {})
        conflict = {'message': 'unexpected status 409 Conflict: demo-paid: Upstream request failed, '
                               'url: http://127.0.0.1:3505/v1/responses'}
        self.recovery.current_turn.side_effect = [self.turn, self.turn, dict(self.turn, error=conflict)]
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.runtime.delivery_status, 'cancelled')
        self.assert_count(0)

    def test_stalled_goal_accepts_matching_429(self):
        self.prepare('goal')
        self.probe.return_value = (0.0, True, {})
        self.cycle()
        self.assertEqual([row[-1] for row in self.client.sent], ['/goal resume'])
        self.assert_count(1)

    def test_stalled_goal_preserves_legacy_missing_native_turn(self):
        self.prepare('goal')
        self.recovery.current_turn.side_effect = [None, {'kind': 'unknown'}, None]
        self.probe.return_value = (0.0, False, {})
        self.cycle()
        self.assertEqual([row[-1] for row in self.client.sent], ['/goal resume'])
        self.assertFalse(self.db.exists())

    def test_goal_rechecks_deadline_under_workspace_lock(self):
        self.prepare('goal')
        self.probe.side_effect = [(0.0, True, {}), (0.0, True, {}), (self.now + 30, True, {})]
        self.cycle()
        self.assertEqual(self.runtime.delivery_status, 'cancelled')
        self.assertEqual(self.client.sent, [])
        self.assert_count(0)
        self.now += 31
        self.probe.side_effect = None
        self.probe.return_value = (0.0, True, {})
        self.cycle()
        self.assertEqual([x[-1] for x in self.client.sent], ['/goal resume'])
        self.assert_count(1)

    def test_plain_late_pending_cancels_after_persistence(self):
        self.prepare()
        self.probe.side_effect = [(0.0, True, {}), (None, True, {})]
        self.cycle()
        self.assertEqual(self.runtime.delivery_status, 'cancelled')
        self.assertEqual(self.runtime.provider_retry_status['reason_code'], 'provider_retry_http_receipt_pending')
        self.assertEqual(self.client.sent, [])
        self.assert_count(0)

    def test_legacy_without_native_http_uses_original_route(self):
        self.prepare()
        self.probe.return_value = (0.0, False, {})
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assertFalse(self.db.exists())

    def install_peer_floor(self):
        self.daemon._provider_retry.observe('peer', 'example', 'other-turn', 'rate_limit',
                                            ERRORS['rate_limit'], self.now, server_floor=self.now + 45)

    def test_stream_waits_for_peer_deadline_without_reserving(self):
        self.turn['error'] = {'message': ERRORS['stream']}
        self.prepare(error='stream')
        self.install_peer_floor()
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.runtime.send_attempt_id, '')
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], self.now + 45)
        self.now += 44
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.now += 1
        self.cycle()
        self.cycle()
        self.assertEqual([x[-1] for x in self.client.sent], [core.MESSAGE])
        self.assert_count(0)
        self.probe.assert_not_called()

    def test_stream_checks_peer_deadline_inside_input_lock(self):
        from contextlib import contextmanager
        message = 'Connection failed: error sending request'
        self.turn['error'] = {'message': message, 'codex_error_info': 'other'}
        self.prepare(error=message)
        lock = core.workspace_input_lock

        @contextmanager
        def late_deadline(*args, **kwargs):
            with lock(*args, **kwargs):
                self.assertEqual(self.runtime.delivery_status, 'sending')
                self.install_peer_floor()
                yield

        with patch.object(core, 'workspace_input_lock', late_deadline):
            self.cycle()
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.runtime.delivery_status, 'cancelled')
        self.assertEqual(self.runtime.provider_retry_status['reason_code'], 'provider_retry_server_floor')
        self.now += 45
        self.cycle()
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assert_count(0)
        self.probe.assert_not_called()

    def test_stream_ignores_other_provider_deadline(self):
        self.turn.update(error={'message': ERRORS['stream']}, model_provider='independent')
        self.prepare(error='stream')
        self.install_peer_floor()
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assert_count(0)
        self.probe.assert_not_called()

    def test_stream_missing_provider_preserves_original_route(self):
        self.turn.pop('model_provider')
        self.turn['error'] = {'message': ERRORS['stream']}
        self.prepare(error='stream')
        self.install_peer_floor()
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assert_count(0)
        self.probe.assert_not_called()

    def test_stream_requires_no_ledger_creation(self):
        self.turn['error'] = {'message': ERRORS['stream']}
        self.prepare(error='stream')
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assertFalse(self.db.exists())
        self.probe.assert_not_called()

    def test_stream_ledger_unavailable_holds_without_reserving(self):
        self.turn['error'] = {'message': ERRORS['stream']}
        self.prepare(error='stream')
        with patch.object(self.daemon._provider_retry, 'check_server_floor', side_effect=sqlite3.OperationalError):
            self.cycle()
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.runtime.send_attempt_id, '')
        self.assertEqual(self.runtime.provider_retry_status['reason_code'], 'provider_retry_ledger_unavailable')
        self.assertFalse(self.db.exists())
        self.probe.assert_not_called()

    def test_non_429_never_calls_probe(self):
        self.turn['error'] = {'message': ERRORS['high_demand']}
        self.prepare(error='high_demand')
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.probe.assert_not_called()

    def test_no_native_locator_honors_retry_after_and_does_not_repeat(self):
        self.turn['error']['message'] = 'Retry-After: 120'
        self.prepare('queue')
        self.probe.return_value = (0.0, False, {'reason': 'no_native_locator'})
        self.cycle()
        self.client.edit_codex_queued_prompt.assert_not_called()
        self.client.send_key.assert_not_called()
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], self.turn['at'] + 120)
        self.now = self.turn['at'] + 120
        self.cycle()
        self.cycle()
        self.client.edit_codex_queued_prompt.assert_called_once()
        self.client.send_key.assert_called_once()
        self.assert_count(1)

    def test_compact_native_429_without_banner_reaches_plain_gate(self):
        self.turn['error']['message'] = 'busy'
        self.prepare()
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], self.now + 30)
        self.now += 31
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assert_count(1)

    def test_queue_wait_never_edits_or_enters(self):
        self.prepare('queue')
        self.cycle()
        self.client.edit_codex_queued_prompt.assert_not_called()
        self.client.send_key.assert_not_called()
        self.assert_count(0)

    def test_late_queue_edit_floor_reopens_without_consuming_attempt(self):
        self.prepare('queue')
        self.probe.side_effect = [(0.0, True, {}), (self.now + 30, True, {})]
        self.cycle()
        self.client.edit_codex_queued_prompt.assert_not_called()
        self.client.send_key.assert_not_called()
        self.assert_count(0)
        self.assert_queue_reopens_once()

    def test_late_queue_enter_floor_preserves_exact_draft(self):
        self.prepare('queue')
        self.probe.side_effect = [(0.0, True, {})] * 3 + [(self.now + 30, True, {})]
        self.cycle()
        self.client.edit_codex_queued_prompt.assert_called_once()
        self.client.send_key.assert_not_called()
        self.assertTrue(self.recovery.has_pending_draft('surface-uuid'))
        self.assert_count(0)
        self.assert_queue_reopens_once()

    def assert_queue_reopens_once(self):
        self.now += 31
        self.probe.side_effect = None
        self.probe.return_value = (0.0, True, {})
        self.cycle()
        self.cycle()
        self.client.edit_codex_queued_prompt.assert_called_once()
        self.client.send_key.assert_called_once_with('workspace-uuid', 'surface-uuid', 'enter')
        self.assert_count(1)

    def test_plain_missing_turn_cannot_bypass_live_floor(self):
        self.prepare()
        self.cycle()
        self.recovery.current_turn.return_value = None
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.assert_count(0)

    def test_lost_locator_does_not_unlock_old_goal_after_restart(self):
        self.prepare('goal')
        self.cycle()
        self.daemon._provider_retry = retry.ProviderRetryStore(self.db, clock=lambda: self.now)
        self.runtime.provider_retry_status = {}
        self.probe.return_value = (0.0, False, {'reason': 'no_native_locator'})
        for missing in (None, {'kind': 'unknown'}, self.turn):
            self.recovery.current_turn.return_value = missing
            self.cycle()
            self.assertEqual(self.client.sent, [])
            self.assertEqual(self.runtime.provider_retry_status['retry_at'], self.now + 30)
        self.now += 31
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.probe.return_value = (0.0, True, {})
        self.cycle()
        self.assertEqual([row[-1] for row in self.client.sent], ['/goal resume'])
        self.assert_count(1)

    def test_new_sid_without_locator_is_not_blocked_by_old_session(self):
        self.prepare()
        self.cycle()
        self.recovery.current_turn.return_value = dict(self.turn, session_id='other', model_provider='other')
        self.probe.return_value = (0.0, False, {'reason': 'no_native_locator'})
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assert_count(0)

    def test_verified_plain_waits_for_identity_even_after_deadline(self):
        self.prepare()
        self.cycle()
        self.now += 31
        self.recovery.current_turn.return_value = None
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.assertEqual(self.runtime.provider_retry_status['reason_code'], 'provider_retry_http_receipt_pending')
        self.recovery.current_turn.return_value = self.turn
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assert_count(1)

    def test_new_turn_same_provider_without_locator_honors_active_floor(self):
        self.prepare()
        self.cycle()
        self.recovery.current_turn.return_value = dict(self.turn, turn_id='other')
        self.probe.return_value = (0.0, False, {'reason': 'no_native_locator'})
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.now += 31
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)

    def test_verified_wire_only_429_can_reopen_after_header_rotates(self):
        self.turn['error'] = {'message': ERRORS['rate_limit']}
        self.prepare()
        receipt = {'failure_at': self.turn['at'], 'model_provider': 'example', 'complete': True}
        self.probe.return_value = (self.now + 30, False, receipt)
        self.cycle()
        self.probe.return_value = (0.0, False, receipt)
        self.cycle()
        self.assertEqual(self.client.sent, [])
        self.now += 31
        self.cycle()
        self.assertEqual(len(self.client.sent), 1)
        self.assert_count(1)
