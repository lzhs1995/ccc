"""Exercise the paired Herdr queue with original native rollout rows."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


RUNTIME = Path(__file__).resolve().parents[1] / 'integrations' / 'herdr' / 'runtime'


def load_paired(name):
    spec = importlib.util.spec_from_file_location(name, RUNTIME / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


with patch.dict(sys.modules, {'ccc_provider_retry': load_paired('ccc_provider_retry')}):
    queue = load_paired('ccc_codex_queue')


def exhausted(status, message=None):
    result = {'codex_error_info': {'response_too_many_failed_attempts': {'http_status_code': status}}}
    if message is not None:
        result['message'] = message
    return result


class PairedQueueStatusTests(unittest.TestCase):
    def test_paired_guard_admits_only_original_retryable_native_turn(self):
        # A fresh interpreter loads the same sibling guard/runtime as the service.
        script = """
import sys, time
from pathlib import Path
sys.path[:0] = sys.argv[1:]
from ccc_herdr_codex import native_admission
import ccc_codex_queue, cmux_codex_watch
assert Path(ccc_codex_queue.__file__).parent == Path(sys.argv[2])
assert Path(cmux_codex_watch.__file__).parent == Path(sys.argv[2])
process = {'pid': 42, 'birth': [int(time.time())-30, 0]}
turn = dict(process, kind='task_complete', at=time.time()-10, session_id='original',
            turn_id='failed', signature=[1,2,3], terminal_tail={'offset':0,'end':2,'sha256':'a'*64})
for code, message, allowed, kind in [(429, None, True, 'rate_limit'),
                                   (401, 'exceeded retry limit, last status: 429 Too Many Requests', False, 'http_401'),
                                   (400, None, False, 'http_400')]:
    error = {'codex_error_info': {'response_too_many_failed_attempts': {'http_status_code': code}}}
    if message:
        error['message'] = message
    current = dict(turn, error=error)
    answer = native_admission({}, process, current, {'status':'absent'})
    assert (answer[0], answer[2]) == (allowed,kind), answer
    assert not native_admission({}, dict(process, pid=43), current, {'status':'absent'})[0]
    assert not native_admission({}, process, dict(current,terminal_tail=None), {'status':'absent'})[0]
"""
        subprocess.run([sys.executable, '-IBE', '-c', script, str(RUNTIME.parent/'guard'),
                        str(RUNTIME)], check=True)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'rollout.jsonl'
        self.now = time.time()
        self.path.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': 'thread'}}) + '\n')

    def append(self, payload):
        row = {'timestamp': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(self.now - 10)),
               'type': 'event_msg', 'payload': payload}
        with self.path.open('a') as stream:
            stream.write(json.dumps(row) + '\n')

    def test_structured_failure_after_passive_same_turn_completion(self):
        self.append({'type': 'task_complete', 'turn_id': 'turn', 'error': exhausted(429)})
        self.append({'type': 'item_completed', 'thread_id': 'thread', 'turn_id': 'turn',
                     'item': {'type': 'SubAgentActivity', 'kind': 'completed'}})
        turn = queue.task_snapshot(self.path, 'thread')
        self.assertEqual(turn['terminal_tail']['end'], self.path.stat().st_size)
        self.assertEqual(queue.completed_error(self.path, 'thread', self.now)['turn_id'], 'turn')
        self.assertIsNone(queue.completed_error(self.path, 'other', self.now))
        recovery = Mock()
        recovery.current_turn.return_value = dict(turn, session_id='thread', pid=123, process_start=1)
        self.assertEqual(queue.QueueRecovery.evidence(recovery, 'target')['session_id'], 'thread')
        self.append({'type': 'user_message', 'message': 'new input'})
        self.assertIsNone(queue.completed_error(self.path, 'thread', self.now))

    def test_other_turn_child_cannot_prove_terminal_span(self):
        self.append({'type': 'task_complete', 'turn_id': 'turn', 'error': exhausted(429, 'Retry limit reached')})
        self.append({'type': 'item_completed', 'thread_id': 'thread', 'turn_id': 'other',
                     'item': {'type': 'SubAgentActivity', 'kind': 'completed'}})
        self.assertNotIn('terminal_tail', queue.task_snapshot(self.path, 'thread'))

    def test_blockers_win_over_a_conflicting_429(self):
        banner = 'exceeded retry limit, last status: 429 Too Many Requests'
        cases = [(exhausted(401, banner), 'http_401'), (exhausted(403, banner), 'http_403'),
                 (exhausted(400, banner), 'http_400'), (exhausted(429, 'HTTP 401 unauthorized'), 'http_401'),
                 (exhausted(429, '{"error":{"code":"insufficient_quota"}}'), 'token_exhausted')]
        for error, expected in cases:
            with self.subTest(error=error):
                self.assertEqual(queue.native_retry_status_kind(error), expected)
                self.assertFalse(queue._retryable_completed_error(error))

    def test_exact_legacy_banner_and_typed_native_status(self):
        self.assertTrue(queue._retryable_completed_error({'message':
            'exceeded retry limit, last status: 429 Too Many Requests, request id: abc-123'}))
        self.assertFalse(queue._retryable_completed_error({'message': 'described last status: 429 earlier'}))
        for value in ('429', True, None):
            self.assertFalse(queue._retryable_completed_error(exhausted(value, 'Retry limit reached')))


if __name__ == '__main__':
    unittest.main()
