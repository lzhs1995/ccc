"""Goal start and subsequent native outcome are separate, read-only evidence."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

GUARD = Path(__file__).resolve().parents[1] / 'integrations/herdr/guard'
with patch.object(sys, 'path', [str(GUARD), *sys.path]):
    import ccc_recovery_progress as progress
    import ccc_recovery_progress_runtime as runtime
    import ccc_herdr_codex as codex


def line(kind, **payload):
    return (json.dumps(dict(timestamp='2026-01-01T01:00:00Z', type=kind, payload=payload)) + '\n').encode()


def event(tag, **payload):
    return line('event_msg', type=tag, **payload)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class GoalObservation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / 'native.jsonl'
        self.sid, self.gid = str(uuid4()), str(uuid4())
        self.path.write_bytes(line('session_meta', id=self.sid))
        self.path.chmod(0o600)
        self.binding = dict(session='demo', pane_id='w1:p1', pid=40, birth=[35, 0], server={'id': 5},
                            terminal_id='t', cmux_surface_id='s', cmux_workspace_id='w')
        self.goal = dict(goal_id=self.gid, session_id=self.sid, status='active', updated_at_ms=2000)
        self.row = dict(self.binding, key='abc', agent='codex', native_reader_available=True,
                        native_session_id=self.sid, native_goal=self.goal, current_selection_verified=True,
                        control_coverage={'current_selection_verified': True})
        self.monitor = runtime.ProgressMonitor(self.root, lambda pid: [35, 0], clock=lambda: 1)
        self.attempts = {}
        self.a = self.start(str(uuid4()))

    def append(self, raw):
        with self.path.open('ab') as stream:
            stream.write(raw)
        self.row['native_signature'] = self.signature()

    def signature(self):
        s = self.path.stat()
        return [s.st_ino, s.st_size, s.st_mtime_ns]

    def start(self, prior):
        self.tid = str(uuid4())
        self.row['native_turn_id'] = self.tid
        turn = dict(pid=40, birth=[35, 0], session_id=self.sid, transcript_path=str(self.path),
                    turn_id=prior, signature=self.signature(), native_selection_schema=2,
                    native_selection_source='schema2_committed_foreground', native_selection_evidence={'ok': True},
                    native_foreground_status='ok')
        a = dict(key='abc', route='goal_resume', attempted_at=100 + len(self.attempts), write_started_at=105,
                 phase='native_goal_resumed', binding=copy.deepcopy(self.binding), fence=codex.fence(turn),
                 source=dict(turn=turn, goal=dict(self.goal, updated_at_ms=1000, status='blocked')),
                 message='/goal resume', message_sha256=digest(b'/goal resume'))
        self.append(event('thread_goal_updated', threadId=self.sid, goal={'threadId': self.sid, 'status': 'active'}))
        self.append(event('task_started', turn_id=self.tid, root_turn_id=self.tid,
                          turn_attribution={'turn_id': self.tid, 'turn_trigger': 'goal'}))
        a['receipt'] = codex.receipt(a, current_proof=dict(turn=turn, goal=self.goal))
        self.assertIsNotNone(a['receipt'])
        self.attempts[self.tid] = a
        return a

    def complete(self, **kwargs):
        self.append(event('task_complete', turn_id=self.tid, **kwargs))

    def observe(self, a=None, **kwargs):
        return progress.inspect(a or self.a, self.row, self.monitor.birth, **kwargs)

    def tick(self):
        raw = json.dumps(dict(schema='herdr-codex-input-ledger-v176', attempts=self.attempts)).encode()
        self.monitor.path.write_bytes(raw)
        self.monitor.path.chmod(0o600)
        snap = dict(agents=[copy.deepcopy(self.row)])
        stats = self.monitor.tick(snap)
        self.assertNotIn('observation_error', stats)
        self.assertLessEqual(stats['inspections'], 2)
        self.assertEqual(self.monitor.path.read_bytes(), raw)
        health = snap['agents'][0]['native_recovery_progress']
        for value in (stats, health):
            self.assertFalse(value['business_success_claimed'])
            self.assertEqual((value['input_operations'], value['budget_changes']), (0, 0))
        self.assertNotIn('private fixture', json.dumps(snap))
        return health, snap['codex_progress_attention_required']

    def test_goal_start_then_same_turn_failure_refreshes(self):
        self.assertEqual(self.tick()[0]['phase'], 'goal_started')
        self.append(line('response_item', type='message', role='user',
                         internal_chat_message_metadata_passthrough={
                             'turn_id': self.tid, 'content_item_kinds': ['goal.internal_context']}))
        self.append(line('response_item', type='message', role='assistant'))
        self.complete(error={'message': 'private fixture'}, last_agent_message='private fixture')
        health, count = self.tick()
        self.assertEqual((health['phase'], count, health['errors_observed']), ('failed_again', 1, 1))
        self.assertTrue(health['native_receipt_verified'])
        self.assertTrue(health['attention_required'])

    def test_prior_failure_visible_until_current_goal_has_terminal_answer(self):
        self.complete(error={'message': 'private fixture'})
        self.start(self.tid)
        self.monitor.cursor = 0
        h, count = self.tick()
        self.assertEqual(h['phase'], 'goal_started')
        self.assertEqual(h['previous_attempt_outcome']['phase'], 'failed_again')
        self.assertTrue(h['previous_failure_without_current_progress'])
        self.assertEqual(count, 1)
        self.complete(last_agent_message='private fixture')
        h, count = self.tick()
        self.assertEqual((h['phase'], count), ('goal_turn_answered', 0))
        self.assertFalse(h['previous_failure_without_current_progress'])

    def test_pending_does_not_erase_previous_failure(self):
        self.complete(error={'message': 'private fixture'})
        self.attempts['new'] = dict(self.a, attempted_at=120, phase='submitted', receipt=None,
                                    source=dict(self.a['source'], turn=dict(self.a['source']['turn'], turn_id=self.tid)))
        h, count = self.tick()
        self.assertEqual((h['phase'], count), ('awaiting_native_receipt', 1))
        self.assertTrue(h['previous_failure_without_current_progress'])

    def test_first_terminal_cannot_be_overwritten_by_next_turn(self):
        self.complete(error={'message': 'private fixture'})
        self.start(self.tid)
        self.complete(last_agent_message='ok')
        self.assertEqual(self.observe()['phase'], 'failed_again')
        self.assertEqual(self.tick()[1], 0)

    def test_later_native_turn_cannot_raise_current_alert(self):
        self.complete(error={'message': 'private fixture'})
        self.assertEqual(self.tick()[1], 1)
        self.row['native_turn_id'] = str(uuid4())
        h, n = self.tick()
        self.assertEqual((h['phase'], n), ('superseded', 0))

    def test_abort_is_distinct(self):
        self.append(event('turn_aborted', turn_id=self.tid, reason='interrupted'))
        self.assertEqual(self.tick()[0]['phase'], 'turn_aborted')
        self.assertEqual(self.observe()['errors'], [])

    def test_empty_completion_not_an_answer(self):
        self.complete(last_agent_message=' ')
        self.assertEqual(self.observe()['phase'], 'goal_turn_ended_without_answer')

    def test_other_turn_and_real_input_cut_off_followup(self):
        orig = self.path.read_bytes()
        for nxt in (event('task_started', turn_id=str(uuid4())), event('user_message'),
                    event('task_complete', turn_id=str(uuid4()), error={'message': 'other'}),
                    line('response_item', type='message', role='user')):
            with self.subTest(row=nxt):
                self.path.write_bytes(orig)
                self.append(nxt)
                self.complete(error={'message': 'private fixture'})
                self.assertEqual(self.observe()['phase'], 'superseded')

    def test_truncated_and_over_limit_are_unknown(self):
        self.append(event('task_complete', turn_id=self.tid)[:-1])
        self.assertEqual(self.observe()['phase'], 'partial_record_unknown')
        self.assertEqual(self.observe(max_span=10)['phase'], 'scan_limit_unknown')
        self.append(b'\n' + b' ' * 512)
        self.assertEqual(self.observe(max_span=225)['phase'], 'goal_turn_ended_without_answer')

    def test_untrusted_receipt_is_not_a_failure(self):
        self.complete(error={'message': 'private fixture'})
        for path in ('binding.birth', 'fence.tail_sha256', 'fence.header_sha256', 'fence.inode',
                     'receipt.sha256', 'receipt.offset', 'receipt.native_goal_update.offset',
                     'source.goal.goal_id', 'receipt.goal_id', 'source.turn.pid', 'receipt.turn_id',
                     'receipt.native_goal_update.sha256', 'receipt.ordinary_user_receipt'):
            with self.subTest(field=path):
                a = copy.deepcopy(self.a)
                parent = a
                for name in path.split('.')[:-1]:
                    parent = parent[name]
                parent[path.split('.')[-1]] = 'changed'
                result = self.observe(a)
                self.assertEqual(result['phase'], 'evidence_unknown')
                self.assertFalse(result['native_receipt_verified'])

    def test_changed_selection_and_goal_invalidate_cached_failure(self):
        self.complete(error={'message': 'x'})
        self.assertEqual(self.tick()[1], 1)
        self.row['control_coverage']['current_selection_verified'] = False
        self.assertEqual(self.tick()[0]['phase'], 'selection_unverified')
        self.row['control_coverage']['current_selection_verified'] = True
        self.goal['goal_id'] = str(uuid4())
        self.assertEqual(self.tick()[1], 0)

    def test_malformed_or_synthetic_terminal_not_a_failure(self):
        baseline = self.path.read_bytes()
        for raw in (event('task_complete', turn_id=self.tid, isSynthetic=True, error={'message': 'x'}),
                    b'{"type":"event_msg","type":"event_msg"}\n'):
            self.path.write_bytes(baseline)
            self.append(raw)
            self.assertEqual(self.observe()['phase'], 'evidence_unknown')

    def test_short_budget_does_not_reclassify_goal_receipt(self):
        with patch.object(runtime, 'MAX_INSPECTIONS', 0):
            h, n = self.tick()
        self.assertEqual((h['phase'], n), ('pending_observation', 0))

    def test_goal_failure_is_not_current_after_fresh_user_input(self):
        self.complete(error={'message': 'x'})
        self.assertEqual(self.tick()[1], 1)
        self.row.update(native_turn_id=None, native_turn_kind='user_message')
        h, count = self.tick()
        self.assertEqual(count, 0)
        self.assertEqual(h['phase'], 'current_turn_unverified')
        self.assertFalse(h['attention_required'])

    def test_pending_attempt_does_not_hide_subsequent_unrelated_completion(self):
        self.complete(error={'message': 'x'})
        self.attempts['pending'] = dict(self.a, attempted_at=130, phase='submitted', receipt=None,
                                        source=dict(self.a['source'], turn=dict(self.a['source']['turn'], turn_id=self.tid)))
        self.assertEqual(self.tick()[1], 1)
        self.row.update(native_turn_id=str(uuid4()), native_turn_kind='task_complete')
        h, count = self.tick()
        self.assertEqual(h['previous_attempt_outcome']['phase'], 'failed_again')
        self.assertFalse(h['previous_failure_without_current_progress'])
        self.assertEqual(count, 0)

    def test_cached_goal_failure_cannot_cross_goal_ids(self):
        self.complete(error={'message': 'x'})
        self.assertEqual(self.tick()[1], 1)
        self.goal['goal_id'] = str(uuid4())
        h, count = self.tick()
        self.assertEqual((h['phase'], count), ('evidence_unknown', 0))

    def test_previous_result_cannot_cross_into_unrelated_goal(self):
        self.complete(error={'message': 'x'})
        self.start(str(uuid4()))
        h, count = self.tick()
        self.assertEqual(h['previous_attempt_outcome']['phase'], 'failed_again')
        self.assertEqual(count, 0)

    def test_cache_does_not_allow_an_unknown_inflight_turn_to_raise_prior_alert(self):
        self.complete(error={'message': 'x'})
        self.start(self.tid)
        self.assertEqual(self.tick()[1], 1)
        self.row.update(native_turn_id=None, native_turn_kind='native_activity')
        h, count = self.tick()
        self.assertFalse(h['previous_failure_without_current_progress'])
        self.assertEqual(count, 0)

    def test_budget_and_active_selection_are_always_rechecked(self):
        self.complete(error={'message': 'x'})
        self.assertEqual(self.tick()[1], 1)
        self.row['current_selection_verified'] = False
        self.assertEqual(self.tick()[1], 0)

    def test_ordinary_receipt_still_reports_followup(self):
        prior = self.tid
        self.complete(last_agent_message='done')
        src = dict(self.a['source']['turn'], signature=self.signature())
        a = dict(self.a, phase='native_received', route='continue', message='continue',
                 attempted_at=120, source={'turn': src}, message_sha256=digest(b'continue'),
                 fence=codex.fence(src))
        for k in ('native_goal_update', 'receipt_cursor', 'receipt_cursor_anchor', 'receipt'):
            a.pop(k, None)
        self.append(line('response_item', type='message', role='user',
                         content=[dict(type='input_text', text='continue')]))
        with patch.object(sys, 'path', [str(GUARD.parent / 'runtime'), *sys.path]):
            a['receipt'] = codex.receipt(a)
        self.assertIsNotNone(a['receipt'])
        self.attempts = {prior: a}
        self.complete(error={'message': 'private fixture'})
        h, count = self.tick()
        self.assertEqual((h['phase'], count), ('failed_again', 1))

    def test_long_goal_turn_checks_current_terminal_without_scanning_whole_file(self):
        self.append(line('response_item', type='message', role='assistant', text='a' * 600000))
        self.complete(error={'message': 'private fixture'})
        self.row['native_turn_kind'] = 'task_complete'
        h, n = self.tick()
        self.assertEqual((h['phase'], n), ('failed_again', 1))
        self.assertLessEqual(h['fixed_span']['end'] - h['fixed_span']['start'], runtime.SCAN_BYTES)

    def test_long_turn_cannot_borrow_another_turn_or_incomplete_tail(self):
        self.append(line('response_item', type='message', role='assistant', text='b' * 600000))
        self.append(event('task_complete', turn_id=str(uuid4()), error={'message': 'other'}))
        self.row['native_turn_kind'] = 'task_complete'
        self.assertEqual(self.tick()[1], 0)
        self.append(event('task_complete', turn_id=self.tid, error={'message': 'x'})[:-1])
        self.assertEqual(self.tick()[1], 0)

    def test_simultaneous_file_replacement_refuses_current_failure(self):
        self.complete(error={'message': 'private fixture'})
        original = progress.summarize_goal
        def replace(*args):
            other = self.path.with_suffix('.new')
            other.write_bytes(self.path.read_bytes())
            other.replace(self.path)
            return original(*args)
        with patch.object(progress, 'summarize_goal', replace):
            self.assertEqual(self.observe()['phase'], 'evidence_unknown')

    def test_missing_identity_never_affirms_current_failure(self):
        self.complete(error={'message': 'private fixture'})
        del self.row['terminal_id']
        self.assertFalse(self.observe()['native_receipt_verified'])
