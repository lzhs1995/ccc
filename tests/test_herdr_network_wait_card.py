"""Exercise the packaged Herdr watcher in its own import namespace."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "integrations" / "herdr" / "runtime"


def run_runtime_cases():
    sys.path[:0] = [str(RUNTIME), str(ROOT)]
    import cmux_codex_watch as watcher
    import ccc_codex_queue as queue
    from tests.test_watch import FakeClient, armed_daemon, grid_payload, span
    # The shared grid fixtures prepend ROOT. Keep lazy production imports
    # (including the compact and Goal guards) in the Herdr runtime.
    sys.path.remove(str(RUNTIME))
    sys.path.insert(0, str(RUNTIME))

    if any(Path(module.__file__).resolve().parent != RUNTIME for module in (watcher, queue)):
        raise RuntimeError("Expected the packaged Herdr watcher and queue")

    class RuntimeNetworkWait(unittest.TestCase):
        def setUp(self):
            directory = tempfile.TemporaryDirectory()
            self.addCleanup(directory.cleanup)
            self.directory = Path(directory.name)
            payload = grid_payload([])
            spans = payload["render_grid"]["row_spans"]
            row = payload["render_grid"]["cursor"]["row"]
            spans.append(span(row - 4, 0, "• Reconnecting… waiting for network (4m 12s • esc to interrupt)"))
            spans.append(span(row - 3, 2, "└ Connection failed: error sending request", 3))
            grid = watcher.Grid.from_rpc(payload, "surface-uuid")
            self.state = watcher.classify_grid(grid)
            self.assertEqual((self.state.kind, self.state.error_type), ("recoverable_error", "stream"))
            self.assertTrue(self.state.network_wait_card)
            self.client = FakeClient(payload, "\n".join(grid.lines))
            self.daemon = armed_daemon(self.directory, self.client)
            self.target = {"surface_id": "surface-uuid", "workspace_id": "workspace-uuid"}
            self.runtime = watcher.TargetRuntime()
            self.path = self.directory / "rollout.jsonl"
            self.sid = "00000000-0000-4000-8000-000000000001"
            self.path.write_text(json.dumps({"type": "session_meta", "payload": {"id": self.sid}}) + "\n")
            binding = patch.object(self.daemon.codex_queue_recovery, "current_turn",
                                   side_effect=self.read_bound_turn)
            binding.start()
            self.addCleanup(binding.stop)

        def read_bound_turn(self, target):
            self.assertEqual(target, self.target)
            row = queue.task_snapshot(self.path, self.sid)
            if row:
                row.update(session_id=self.sid, pid=123, process_start=20,
                           transcript_path=str(self.path))
            return row

        def append_event(self, kind, error=None, turn="original-turn"):
            payload = {"type": kind, "turn_id": turn}
            if error is not None:
                payload["error"] = error
            event = {"type": "event_msg", "timestamp": "2025-01-01T00:00:00Z", "payload": payload}
            with self.path.open("a") as handle:
                handle.write(json.dumps(event) + "\n")

        def append_failure(self):
            self.append_event("task_complete", {"message": "Connection failed: error sending request",
                                                "codex_error_info": "other"})

        def ready(self, *, reserved=False):
            return self.daemon._codex_turn_ready(self.target, self.runtime, self.state, reserved=reserved)

        def test_missing_and_active_turn(self):
            self.assertFalse(self.ready())
            self.assertEqual(self.runtime.state, "awaiting_transition")
            self.append_event("task_started")
            self.assertFalse(self.ready())
            self.assertEqual(self.runtime.state, "working")

        def test_unrelated_terminal_causes(self):
            for error in (None, {"message": "model_not_found", "codex_error_info": "other"},
                          {"message": "Connection failed: error sending request",
                           "codex_error_info": {"response_too_many_failed_attempts": {"http_status_code": 403}}}):
                with self.subTest(error=error):
                    self.append_event("task_complete", error)
                    self.assertFalse(self.ready())
                    self.assertFalse(self.ready(reserved=True))

        def test_failure_needs_eof(self):
            self.append_failure()
            self.append_event("unrecognized_activity")
            turn = self.read_bound_turn(self.target)
            self.assertEqual(turn["kind"], "task_complete")
            self.assertNotIn("terminal_tail", turn)
            self.assertFalse(self.ready())
            with self.path.open("a") as handle:
                handle.write('{"type":"event_msg"')
            self.assertFalse(self.ready())
            self.assertFalse(self.ready(reserved=True))

        def test_matching_turn_reaches_preinput_and_cannot_be_reused(self):
            self.append_failure()
            self.assertTrue(self.ready())
            self.assertTrue(self.ready(reserved=True))
            self.runtime.codex_sent_turn_key = self.runtime.codex_observed_turn_key
            self.runtime.delivery_status = "accepted"
            self.assertFalse(self.ready())

        def test_preinput_rechecks_newer_turn(self):
            self.append_failure()
            self.assertTrue(self.ready())
            self.append_event("task_started", turn="newer-turn")
            self.assertFalse(self.ready(reserved=True))
            self.assertEqual(self.runtime.state, "working")
            self.append_event("task_complete", turn="newer-turn")
            self.assertFalse(self.ready(reserved=True))

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RuntimeNetworkWait)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


class HerdrNetworkWaitCardTest(unittest.TestCase):
    def test_packaged_runtime(self):
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run([sys.executable, "-IB", __file__], cwd=ROOT,
                                    env={**os.environ, "HOME": home},
                                    capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    sys.exit(0 if run_runtime_cases() else 1)
