"""Use real private-check proof files and emulate whole-second stat precision."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid


RUNTIME = Path(__file__).resolve().parents[1] / 'integrations' / 'herdr' / 'runtime'


class CompletionCacheTests(unittest.TestCase):
    def setUp(self):
        modules = patch.dict(sys.modules)
        modules.start()
        self.addCleanup(modules.stop)
        for name in list(sys.modules):
            if name.startswith(('ccc_', 'claude_', 'cmux_')):
                sys.modules.pop(name, None)
        paths = patch.object(sys, 'path', [str(RUNTIME), *sys.path])
        paths.start()
        self.addCleanup(paths.stop)
        import ccc_private_check as private
        from ccc_workspace_batch import EMPTY_CWD_POLICY, PROMPT, job_path
        import cmux_codex_watch as core
        self.assertEqual(Path(private.__file__).parent, RUNTIME)
        self.private, self.prompt = private, PROMPT
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.config = self.root / "config.json"
        self.sessions = self.root / ".codex/sessions"
        self.sessions.mkdir(parents=True)
        self.ids = [str(uuid.uuid4()) for _ in range(5)]
        wid, sid, session, job, launch = self.ids
        self.path = self.sessions / "rollout.jsonl"
        self.events = [{"type": "session_meta", "payload": {"id": session}}]
        self.turn("turn-1", 100, error=True)
        self.flush()
        slot = {"surface_id": sid, "session_id": session, "launch_id": launch,
                "index": 0, "pid": 1234, "process_start": 50.0, "phase": "confirmed",
                "transcript": str(self.path), "confirmation": {"confirmed": True,
                    "started": True, "prompt": True, "task_id": "turn-1",
                    "task_at": datetime.fromtimestamp(100, timezone.utc).isoformat(),
                    "identity": list(private._generation(self.path)[:2]), "session_id": session}}
        self.job = {"id": job, "workspace_id": wid, "check_retry_policy": private.POLICY,
                    "cwd_policy": EMPTY_CWD_POLICY, "initial_prompt": PROMPT, "slots": [slot]}
        core.atomic_write_json(job_path(self.config, job), self.job)
        core.atomic_write_json(job_path(self.config, job).parent / "surface-0.json",
                               {"workspace_id": wid, "surface_id": sid, "launch_id": launch})
        self.assertTrue(private.record_origin(self.config, self.job, slot))
        self.checks = private.PrivateChecks(self.config, self.sessions)
        self.target = {"workspace_id": wid, "surface_id": sid}

    def event(self, kind, at, **payload):
        self.events.append({"type": "event_msg", "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                            "payload": {"type": kind, **payload}})

    def turn(self, turn_id, at, *, error=False, answer="OK"):
        self.event("task_started", at, turn_id=turn_id)
        self.event("user_message", at, message=self.prompt)
        if not error:
            self.events.append({"type": "response_item", "timestamp": at + .5,
                "payload": {"type": "message", "role": "assistant", "channel": "final",
                            "content": [{"type": "output_text", "text": answer}]}})
        self.event("task_complete", at + 1, turn_id=turn_id,
                   error={"message": "429"} if error else None,
                   last_agent_message=None if error else answer)

    def flush(self):
        self.path.write_text("".join(json.dumps(event) + "\n" for event in self.events))

    def completed(self):
        return self.checks.completed(self.target, self.ids[2])

    def test_fine_grained_cache_hit(self):
        self.turn('turn-2', 102)
        self.flush()
        generation = self.private._generation
        def precise(path):
            value = generation(path)
            return (*value[:3], 100_000_000_001, 100_000_000_002) if path == self.path else value
        with patch.object(self.private, '_generation', side_effect=precise), patch.object(
                self.private, '_completed_check', wraps=self.private._completed_check) as parse:
            self.assertIsNotNone(self.completed())
            self.assertIsNotNone(self.completed())
            self.assertEqual(parse.call_count, 1)

    def test_incomplete_turn_invalidates_cached_ok(self):
        self.turn("turn-2", 102)
        self.flush()
        self.assertIsNotNone(self.completed())
        self.event("task_started", 104, turn_id="turn-3")
        self.flush()
        self.assertIsNone(self.completed())

    def test_same_size_rewrite_with_whole_second_timestamps(self):
        self.turn("turn-2", 102)
        self.flush()
        generation = self.private._generation
        def seconds(path):
            value = generation(path)
            if path != self.path:
                return value
            return (*value[:3], 100_000_000_000, 100_000_000_000)

        with patch.object(self.private, "_generation", side_effect=seconds):
            self.assertIsNotNone(self.completed())
            self.events[-1]["payload"]["last_agent_message"] = "NO"
            self.flush()
            self.assertIsNone(self.completed())
            self.events[-1]["payload"]["last_agent_message"] = "OK"
            self.flush()
            self.assertIsNotNone(self.completed())

    def test_same_size_rewrite_during_completion_query(self):
        self.turn("turn-2", 102)
        self.flush()
        signature = self.private._generation(self.path)
        generation = self.private._generation
        parse = self.private._completed_check
        def rewrite_after_parse(data, origin, prompt):
            result = parse(data, origin, prompt)
            self.events[-1]["payload"]["last_agent_message"] = "NO"
            self.flush()
            return result

        fixed = (*signature[:3], 100_000_000_000, 100_000_000_000)
        with patch.object(self.private, "_generation", side_effect=lambda path: fixed if path == self.path else generation(path)), \
             patch.object(self.private, "_completed_check", side_effect=rewrite_after_parse):
            self.assertIsNone(self.completed())

    def test_ok_text_without_successful_complete_is_not_ready(self):
        self.turn("turn-2", 102)
        self.events.pop()
        self.flush()
        self.assertIsNone(self.completed())
