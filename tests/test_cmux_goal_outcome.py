"""Correlate paired cmux observations without changing input or retry state."""
import json
import unittest
from unittest.mock import patch

from tests import test_cmux_goal_observation as fixtures


class GoalOutcomeTests(unittest.TestCase):
    def setUp(self):
        case = self.case = fixtures.GoalCompletionTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.f = case.f
        self.rt = case.f.runtime
        self.rt.viewport_checked_at = self.f.now
        self.state = self.f.watch.ScreenState('idle', message_kind='codex')

    def accepted(self):
        self.rt.delivery_status = 'accepted'
        self.rt.send_count = 1
        self.rt.codex_goal_diagnostics = {k: self.rt.codex_goal_diagnostics[k]
                                          for k in ('attempt_id', 'turn_key', 'identity')}

    def fail(self):
        self.case.goal['status'] = 'blocked'
        self.case.rows[-1][1]['error'] = {'message': 'private failure text'}
        self.case.written()

    def reconcile(self):
        return self.f.owner._reconcile_codex_delivery('SURFACE', self.rt, self.state)

    def item(self):
        return self.rt.codex_goal_diagnostics.get('native_outcome', {})

    def health(self, **changes):
        return self.f.watch.observation_health.continuation_report(
            [dict(self.f.target, **changes)], {'SURFACE': self.rt.to_dict()}, now=self.f.now)

    def test_failed_accepted_input_once(self):
        self.accepted()
        self.fail()
        for _ in range(2):
            self.assertFalse(self.reconcile())
        self.assertEqual(self.item()['outcome'], 'failed_again')
        self.assertFalse(self.item()['delivery_attributed'])
        self.assertNotIn('private failure text', json.dumps(self.item()))
        self.assertEqual((self.rt.delivery_status, self.rt.send_count), ('accepted', 1))
        self.assertNotIn('native_completion', self.rt.codex_goal_diagnostics)
        self.f.owner._save_delivery.assert_called_once()
        report = self.health()
        self.assertEqual(report['goal_failed_again'], 1)
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual(report['targets'][0]['goal_outcome'], 'failed_again')

    def test_failed_retained_input_keeps_uncertainty(self):
        self.fail()
        for _ in range(2):
            self.assertTrue(self.reconcile())
        self.assertEqual(self.item()['outcome'], 'failed_again')
        self.assertEqual((self.rt.delivery_status, self.rt.send_count), ('unknown', 0))
        self.assertNotIn('native_completion', self.rt.codex_goal_diagnostics)
        self.f.owner._save_delivery.assert_called_once()
        self.assertEqual(self.health()['targets'][0]['status'], 'delivery_unknown')
        self.assertEqual(self.health()['goal_failed_again'], 1)

    def test_answer_and_empty_completion_are_distinct(self):
        self.case.rows[-1][1]['last_agent_message'] = 'private answer'
        self.case.written()
        self.reconcile()
        self.assertEqual(self.item()['outcome'], 'answered')
        self.assertNotIn('private answer', json.dumps(self.item()))
        self.assertIn('native_completion', self.rt.codex_goal_diagnostics)
        self.assertEqual(self.health()['goal_failed_again'], 0)

    def test_complete_without_answer(self):
        self.accepted()
        self.case.written()
        self.reconcile()
        self.assertEqual(self.item()['outcome'], 'completed_without_answer')
        self.assertEqual(self.health()['goal_failed_again'], 0)

    def test_failure_is_never_a_completion(self):
        self.fail()
        self.assertIsNone(self.case.observe())
        self.case.goal['status'] = 'complete'
        self.reconcile()
        self.assertFalse(self.item())

    def test_unknown_without_confirmed_enter_and_mismatched_target(self):
        self.fail()
        with patch.dict(self.rt.codex_goal_diagnostics['retained_submit'], status='outcome_unknown'):
            self.reconcile()
        self.assertFalse(self.item())
        self.accepted()
        with patch.dict(self.f.target, workspace_id='REPLACED'):
            self.reconcile()
        self.assertFalse(self.item())

    def test_newer_turn_or_unknown_read_clears_current_warning(self):
        self.accepted()
        self.fail()
        self.reconcile()
        self.assertEqual(self.health()['goal_failed_again'], 1)
        for changed in (None, dict(self.case.turn, turn_id='later'), dict(self.case.turn, pid=333)):
            self.f.owner.codex_queue_recovery.current_turn.return_value = changed
            self.reconcile()
            self.assertEqual(self.health()['goal_failed_again'], 0)
            self.assertEqual(self.item()['outcome'], 'failed_again')

    def test_no_alarm_on_pause_stale_or_replacement(self):
        self.accepted()
        self.fail()
        self.reconcile()
        self.assertEqual(self.health(paused=True, pause_origin='user')['goal_failed_again'], 0)
        self.assertEqual(self.health(workspace_id='another')['goal_failed_again'], 0)
        self.f.now += 60
        self.assertEqual(self.health()['goal_failed_again'], 0)

    def test_later_user_input_and_other_goal_do_not_match(self):
        self.accepted()
        self.fail()
        with patch.dict(self.case.goal, goal_id='changed'):
            self.reconcile()
        self.assertFalse(self.item())
        self.case.rows.insert(-1, ('event_msg', dict(type='user_message')))
        self.case.written()
        self.reconcile()
        self.assertFalse(self.item())

    def test_current_turn_race_and_diagnostics_save_error_do_not_authorize_input(self):
        self.accepted()
        self.fail()
        reader = self.f.owner.codex_queue_recovery.current_turn
        reader.side_effect = [self.case.turn, None]
        self.assertFalse(self.reconcile())
        self.assertFalse(self.item())
        reader.side_effect = None
        self.f.owner._save_delivery.side_effect = OSError('state unavailable')
        self.assertFalse(self.reconcile())
        self.assertFalse(self.item())
        self.assertEqual(self.rt.delivery_status, 'accepted')
        self.assertEqual(self.rt.send_count, 1)

    def test_failed_turn_stays_visible_during_next_candidate_backoff(self):
        self.accepted()
        self.fail()
        self.reconcile()
        self.rt.codex_goal_resume = False
        self.rt.codex_observed_turn_key = 'different-candidate'
        self.rt.codex_goal_proof = {}
        self.reconcile()
        self.assertEqual(self.health()['goal_failed_again'], 1)
        self.f.owner._save_delivery.assert_called_once()
        self.case.goal['status'] = 'paused'
        self.reconcile()
        self.assertEqual(self.health()['goal_failed_again'], 0)

    def test_prior_completion_and_success_do_not_rescan(self):
        self.case.written()
        self.rt.codex_goal_diagnostics['native_completion'] = {'schema': 'legacy'}
        self.reconcile()
        self.f.owner._save_delivery.assert_not_called()
        self.assertEqual(self.rt.codex_goal_diagnostics['native_completion'], {'schema': 'legacy'})
        self.accepted()
        self.reconcile()
        reader = self.f.owner.codex_queue_recovery.current_turn
        reader.reset_mock()
        self.reconcile()
        reader.assert_not_called()

    def test_terminal_followed_by_new_goal_revision_is_not_attributed(self):
        self.accepted()
        self.fail()
        self.case.goal['updated_at_ms'] += 500
        self.reconcile()
        self.assertFalse(self.item())

    def test_source_survives_database_lag_and_superseded_candidate(self):
        self.accepted()
        self.fail()
        self.f.owner._pin_goal_observation(self.rt, self.case.proof)
        source = self.rt.codex_goal_diagnostics['observation_source']
        self.assertNotIn('exceeded retry', json.dumps(source))
        with patch.dict(self.case.goal, status='active'):
            self.reconcile()
        self.assertFalse(self.item())
        self.rt.codex_goal_resume = False
        self.rt.codex_goal_proof = {}
        self.rt.codex_observed_turn_key = 'next-candidate'
        self.reconcile()
        self.assertEqual(self.health()['goal_failed_again'], 1)
        self.assertNotIn('observation_source', self.rt.codex_goal_diagnostics)

    def test_same_turn_child_completion_tail_only(self):
        self.accepted()
        self.case.goal['status'] = 'blocked'
        self.case.rows[-1][1]['error'] = self.f.turn['error']
        tail = dict(type='item_completed', thread_id=self.f.sid, turn_id='other',
                    item=dict(type='SubAgentActivity', kind='completed'))
        self.case.rows.append(('event_msg', tail))
        self.case.written()
        self.reconcile()
        self.assertFalse(self.item())
        tail['turn_id'] = self.case.new
        self.case.written()
        self.reconcile()
        self.assertEqual(self.item()['outcome'], 'failed_again')
        self.assertEqual(self.item()['complete'], self.case.turn['terminal_tail'])

    def test_unknown_enter_status_and_invalid_frozen_source_are_not_proofs(self):
        self.fail()
        self.f.owner._pin_goal_observation(self.rt, self.case.proof)
        self.rt.codex_goal_diagnostics['observation_source']['turn_id'] = 'other'
        self.reconcile()
        self.assertFalse(self.item())
        self.assertEqual(self.rt.delivery_status, 'unknown')
