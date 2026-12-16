"""Exercise original queue recovery with unresolved delivery and disk pauses."""
import json
import unittest
from unittest.mock import patch

from tests import test_public_cmux_429 as fixtures


class PublicQueueHoldTests(unittest.TestCase):
    def setUp(self):
        self.case = case = fixtures.PublicCmuxRetryTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.prepare('queue')
        case.probe.return_value = (0.0, True, {})

    def pause(self, global_pause, enabled=True):
        path = self.case.daemon.config_path
        config = json.loads(path.read_bytes())
        if global_pause:
            config['global_paused'] = enabled
        else:
            config['targets'][0]['paused'] = enabled
        fixtures.core.atomic_write_json(path, config)

    def test_queue_cannot_confirm_unresolved_delivery(self):
        case = self.case
        case.runtime.send_attempt_id = 'pending-attempt'
        for phase in ('sending', 'unknown'):
            case.runtime.delivery_status = phase
            for _ in range(3):
                case.cycle()
                self.assertEqual(case.runtime.delivery_status, phase)
                self.assertEqual(case.runtime.state, 'delivery_unknown')
                self.assertEqual(case.runtime.send_attempt_id, 'pending-attempt')
        self.assertFalse(case.recovery.attempts)
        case.client.edit_codex_queued_prompt.assert_not_called()
        case.client.send_key.assert_not_called()
        self.assertFalse(case.client.sent)

    def check_pause_at_write(self, phase, global_pause):
        case = self.case
        write = case.recovery.write_attempt
        def pause_on_record(key, record):
            write(key, record)
            if record['phase'] == phase:
                self.pause(global_pause)
        with patch.object(case.recovery, 'write_attempt', side_effect=pause_on_record):
            case.cycle()
        self.assertEqual(case.client.edit_codex_queued_prompt.call_count, int(phase == 'submitting'))
        case.client.send_key.assert_not_called()
        self.assertFalse(case.client.sent)
        self.pause(global_pause, False)
        case.assert_queue_reopens_once()

    def test_target_pause_at_edit_record(self):
        self.check_pause_at_write('editing', False)

    def test_global_pause_at_submit_record(self):
        self.check_pause_at_write('submitting', True)

    def test_pause_during_final_provider_check(self):
        case = self.case
        ready = case.daemon._native_rate_limit_ready
        def pause_after_probe(*args, **kwargs):
            result = ready(*args, **kwargs)
            if kwargs.get('attempt') and not kwargs.get('preview'):
                self.pause(True)
            return result
        with patch.object(case.daemon, '_native_rate_limit_ready', side_effect=pause_after_probe):
            case.cycle()
        case.client.edit_codex_queued_prompt.assert_called_once()
        case.client.send_key.assert_not_called()
        self.assertTrue(case.recovery.has_pending_draft('surface-uuid'))
        self.pause(True, False)
        case.assert_queue_reopens_once()

    def test_lost_enter_ack_does_not_reuse_reservation(self):
        case = self.case
        case.client.send_key.side_effect = TimeoutError('test acknowledgement lost')
        case.cycle()
        self.assertEqual(next(iter(case.recovery.attempts.values()))['phase'], 'submitting')
        for _ in range(2):
            case.cycle()
        case.client.edit_codex_queued_prompt.assert_called_once()
        case.client.send_key.assert_called_once()
        case.assert_count(1)
