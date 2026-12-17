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

    def phase_free_turn(self):
        self.turn('turn-2', 102)
        answer = self.events[-2]['payload']
        answer.pop('channel')
        answer.update(id='msg-check', status='completed',
                      internal_chat_message_metadata_passthrough={'turn_id': 'turn-2'})
        self.event('item_completed', 102.5, thread_id=self.ids[2], turn_id='turn-2',
                   item={'type': 'AgentMessage', 'id': 'msg-check',
                         'content': [{'type': 'Text', 'text': 'OK'}]})
        self.events.insert(-2, self.events.pop())
        return self.events[-3]['payload']['item'], answer

    def test_missing_phase_requires_matching_native_answer(self):
        self.phase_free_turn()
        self.flush()
        self.assertEqual(self.completed()['completion_kind'], 'short_check')
        self.events.pop(-2)
        self.flush()
        self.assertIsNone(self.completed())

    def test_explicit_final_phase_keeps_existing_contract(self):
        item, _ = self.phase_free_turn()
        item['phase'] = 'final_answer'
        self.events.pop(-2)
        self.flush()
        self.assertEqual(self.completed()['turn_id'], 'turn-2')

    def test_missing_phase_rejects_inconsistent_evidence(self):
        import copy
        self.phase_free_turn()
        baseline = self.events
        for key, changes in (
                ('item', {'phase': None}), ('item', {'phase': 'commentary'}),
                ('item', {'id': ''}), ('item', {'id': 'other'}),
                ('item', {'content': [{'type': 'Text', 'text': 'extra'}]}),
                ('answer', {'status': 'in_progress'}), ('answer', {'id': 'other'}),
                ('answer', {'channel': 'analysis'}), ('answer', {'phase': 'commentary'}),
                ('answer', {'internal_chat_message_metadata_passthrough': {'turn_id': 'other'}}),
                ('answer', {'content': [{'type': 'output_text', 'text': 'extra'}]}),
                ('terminal', {'last_agent_message': 'extra'}),
                ('terminal', {'error': {'message': '429'}, 'last_agent_message': None})):
            with self.subTest(key=key, changes=changes):
                self.events = copy.deepcopy(baseline)
                records = {'item': self.events[-3]['payload']['item'], 'answer': self.events[-2]['payload'],
                           'terminal': self.events[-1]['payload']}
                records[key].update(changes)
                self.flush()
                self.assertIsNone(self.completed())

    def test_missing_phase_never_completes_an_ambiguous_turn(self):
        self.phase_free_turn()
        original = self.events
        for extra in (original[-3], original[-2], {'type': 'response_item', 'payload': {'type': 'function_call'}},
                      {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'changed'}}):
            with self.subTest(extra=extra):
                self.events = [*original[:-1], extra, original[-1]]
                self.flush()
                self.assertIsNone(self.completed())
        self.events = original[:-1]
        self.flush()
        self.assertIsNone(self.completed())

    def test_missing_phase_rejects_tools_late_input_and_other_threads(self):
        self.phase_free_turn()
        before = self.events
        for record in ({'type': 'response_item', 'payload': {'type': 'web_search_call', 'status': 'completed'}},
                       {'type': 'event_msg', 'payload': {'type': 'mcp_tool_call_begin'}},
                       {'type': 'event_msg', 'payload': {'type': 'thread_goal_updated'}},
                       {'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': 'OK'}}):
            for i in (-3, -1):
                with self.subTest(record=record, index=i):
                    self.events = [*before[:i], record, *before[i:]]
                    self.flush()
                    self.assertIsNone(self.completed())
        self.events = before.copy()
        self.events.insert(-1, self.events.pop(-4))
        self.flush()
        self.assertIsNone(self.completed())
        self.events = before
        before[-2]['payload']['internal_chat_message_metadata_passthrough']['thread_id'] = 'other'
        self.flush()
        self.assertIsNone(self.completed())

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

    def _terminal(self):
        from ccc_codex_queue import task_snapshot
        return dict(task_snapshot(self.path, self.ids[2]), session_id=self.ids[2],
                    pid=1234, process_start=50.0, model_provider="fixture")

    def _hold(self):
        return self.checks.hold_ordinary(self.target, self._terminal,
            [{"workspace_id": self.ids[0], "last_batch_id": self.ids[3]}])

    def _later(self, message):
        self.turn("turn-2", 102, error=True)
        self.events[-2]["payload"]["message"] = message
        self.flush()

    def test_missing_origin_does_not_downgrade_a_registered_check(self):
        (self.root / "private-checks" / self.ids[1] / "origin.json").unlink()
        self.assertIsNone(self.checks.select(self.target, self._terminal))
        self.assertTrue(self._hold())
        self.assertFalse(self.checks.hold_ordinary(dict(self.target, surface_id=str(uuid.uuid4())),
                                                  self._terminal, []))

    def test_torn_ledger_waits_and_recovers_without_writing(self):
        path = self.checks._ledger_path(self.target)
        path.write_bytes(b"{")
        self.assertIsNone(self.checks.select(self.target, self._terminal))
        self.assertTrue(self._hold())
        self.assertEqual(path.read_bytes(), b"{")
        path.write_bytes(b"{}")
        self.assertEqual(self.checks.select(self.target, self._terminal)["message"], self.prompt)

    def test_invalid_receipt_keeps_short_check_separate(self):
        receipt = self.root / "workspace-batches" / self.ids[3] / "surface-0.json"
        receipt.write_bytes(b"{}")
        self.assertIsNone(self.checks.select(self.target, self._terminal))
        self.assertTrue(self._hold())
        self.assertFalse(self.checks._ledger_path(self.target).exists())

    def test_check_retry_with_no_predecessor_proof_waits(self):
        self._later(self.prompt)
        self.assertIsNone(self.checks.select(self.target, self._terminal))
        self.assertTrue(self._hold())

    def test_ordinary_echo_is_not_a_new_task(self):
        self._later("任务请继续")
        self.assertTrue(self._hold())

    def test_independent_user_task_and_different_sid_keep_ordinary_route(self):
        self._later("Check the new document.")
        self.assertFalse(self._hold())
        self.assertFalse(self.checks.hold_ordinary(self.target,
            lambda: dict(self._terminal(), session_id=str(uuid.uuid4())), []))

    def test_conflicting_input_and_incomplete_tail_wait(self):
        self._later("Check the new document.")
        self.events.insert(-1, {"type": "response_item", "payload": {"role": "user",
            "type": "message", "content": [{"type": "input_text", "text": self.prompt}]}})
        self.flush()
        self.assertTrue(self._hold())
        terminal = self._terminal()
        with self.path.open("ab") as f:
            f.write(b"{")
        self.assertTrue(self.checks.hold_ordinary(self.target, lambda: terminal, []))

    def test_legacy_and_native_access_check_keep_their_existing_routes(self):
        from ccc_workspace_batch import job_path, NATIVE_ACCESS_POLICY
        f = job_path(self.config, self.ids[3])
        f.write_text(json.dumps(dict(self.job, native_access_policy=NATIVE_ACCESS_POLICY)))
        self.assertFalse(self._hold())
        (self.root / "private-checks" / self.ids[1] / "origin.json").unlink()
        self.job.pop("check_retry_policy")
        f.write_text(json.dumps(self.job))
        self.assertFalse(self._hold())

    def test_watcher_does_not_reserve_fallback_on_missing_short_check_proof(self):
        import cmux_codex_watch as core
        from unittest.mock import Mock
        daemon = object.__new__(core.WatchDaemon)
        daemon.config_path = self.config
        daemon.config = {"mode": "armed", "send_interval_sec": 0, "repeat_send_delay_sec": 0}
        daemon.private_checks = self.checks
        daemon.codex_queue_recovery = Mock(current_turn=lambda target: self._terminal())
        daemon._active_send_target = lambda *args: self.target
        for name in ("_resume_retained_goal_draft", "_reconcile_codex_delivery",
                     "_encrypted_recovery_step", "_runtime_is_claude", "_new_codex_session_failure"):
            setattr(daemon, name, Mock(return_value=False))
        for name in ("_provider_retry_success", "_record_observation", "_codex_turn_ready",
                     "_provider_retry_gate"):
            setattr(daemon, name, Mock(return_value=True))
        runtime = core.TargetRuntime()
        runtime.codex_observed_turn_key = f"{self.ids[2]}:turn-1:101.0"
        state = core.ScreenState(kind="recoverable_error", error_type="high_demand", message_kind="codex",
                                 fingerprint="fixture", screen_signature="fixture", content_fingerprint="fixture")
        client = Mock()
        with patch.object(core, "is_dock_surface", return_value=False), \
             patch.object(self.checks, "select", return_value=None):
            daemon._handle_observed_state(self.target, runtime, state, client, send_guard_tree={})
        self.assertEqual(runtime.codex_retry_status["reason_code"], "private_check_evidence_pending")
        self.assertFalse(runtime.send_attempt_id)
        self.assertFalse(self.checks._ledger_path(self.target).exists())
        client.send.assert_not_called()

    def _failed(self, tid, at, text):
        self.turn(tid, at, error=True)
        self.events[-2]['payload']['message'] = text
        self.flush()

    def test_ordinary_retries_stay_ordinary_after_explicit_user_task(self):
        self._later('Check a new table.')
        for n, text in enumerate(('任务请继续', '请继续', '请继续任务', '继续'), 3):
            self._failed(f'turn-{n}', 100 + 2*n, text)
            self.assertIsNone(self.checks.select(self.target, self._terminal))
            self.assertFalse(self._hold(), text)

    def test_bare_continue_does_not_release_original_check(self):
        self._later('继续')
        self.assertTrue(self._hold())

    def test_no_carry_across_another_check_or_user_abort(self):
        self._later('Review the new table.')
        self._failed('turn-3', 104, self.prompt)
        self._failed('turn-4', 106, '任务请继续')
        self.assertTrue(self._hold())
        self.events[-4]['payload']['type'] = 'turn_aborted'
        self.flush()
        self.assertTrue(self._hold())

    def test_only_matching_failed_turns_can_carry_a_user_task(self):
        self._later('Review my new table.')
        self._failed('turn-3', 104, '任务请继续')
        previous = self.events[-4]
        for field, bad in [('turn_id', 'other'), ('error', None), ('thread_id', str(uuid.uuid4()))]:
            with self.subTest(field=field), patch.dict(previous['payload'], {field: bad}):
                self.flush()
                self.assertTrue(self._hold())
        with patch.dict(previous, {'timestamp': self.events[-1]['timestamp']}):
            self.flush()
            self.assertTrue(self._hold())
        self.flush()
        self.assertFalse(self._hold())

    def test_unrelated_or_synthetic_input_is_not_a_user_task(self):
        self._later('Typed task.')
        for flag in ('isMeta', 'isSynthetic', 'isSidechain', 'isCompactSummary'):
            with self.subTest(flag=flag), patch.dict(self.events[-2]['payload'], {flag: True}):
                self.flush()
                self.assertTrue(self._hold())
        self.events[-2] = {'type':'response_item', 'payload':{'type':'message','role':'user',
            'internal_chat_message_metadata_passthrough':{'turn_id':'turn-2','content_item_kinds':['goal.internal_context']},
            'content':[{'type':'input_text','text':'<codex_internal_context source="goal">\nwork\n</codex_internal_context>'}]}}
        self.flush()
        self.assertTrue(self._hold())

    def test_only_matching_native_user_text_releases_check(self):
        self._later('Do new work.')
        meta = {'turn_id':'turn-2', 'content_item_kinds':['user.text']}
        self.events.insert(-1, {'type':'response_item', 'payload':{'type':'message', 'role':'user',
            'internal_chat_message_metadata_passthrough':meta,
            'content':[{'type':'input_text','text':'Do new work.'}]}})
        self.flush()
        self.assertFalse(self._hold())
        meta['turn_id'] = 'some-other-turn'
        self.flush()
        self.assertTrue(self._hold())

    def test_short_check_restart_does_not_approve_user_echo(self):
        self._later('Review this table.')
        self._failed('turn-3', 104, '任务请继续')
        self.events.insert(-1, {'type':'response_item', 'payload':{'role':'user','type':'message',
            'content':[{'type':'input_text','text':self.prompt}]}})
        self.flush()
        self.assertTrue(self._hold())

    def test_mismatched_or_duplicate_input_is_not_independent(self):
        self._later('Review this table.')
        self.events.insert(-1, self.events[-2])
        self.flush()
        self.assertTrue(self._hold())

    def test_window_line_edges(self):
        header, old, first, last = (json.dumps({key: 1}).encode() + bytes([10])
                                    for key in ('header', 'old', 'first', 'last'))
        self.path.write_bytes(header + old + first + last)
        for delta, expected in ((0, first + last), (1, first + last), (-1, last)):
            with self.subTest(delta=delta):
                data, _, windowed = self.private._read_session_window(self.path, len(first + last) + delta)
                self.assertTrue(windowed)
                self.assertEqual(data, header + expected)
        self.path.write_bytes(header + old + first + last[:-1])
        with self.assertRaises(ValueError):
            self.private._read_session_window(self.path, len(first + last))

    def test_old_large_transcript_keeps_complete_recent_user_task(self):
        self.events.insert(2, {'type':'event_msg','payload':{'type':'token_count','note':'x'*17000}})
        self._later('Review this table.')
        self._failed('turn-3', 104, '任务请继续')
        with patch.object(self.private, 'HISTORY_BYTES', 4096):
            self.assertFalse(self._hold())
        with patch.object(self.private, 'HISTORY_BYTES', 240):
            self.assertTrue(self._hold())
        self.events[0]['payload']['id'] = str(uuid.uuid4())
        self.flush()
        with patch.object(self.private, 'HISTORY_BYTES', 4096):
            self.assertTrue(self._hold())

    def test_explicit_task_does_not_ignore_newer_unsolicited_input(self):
        self._later('Review this table.')
        turn = self._terminal()
        self.event('user_message',104,message='new input')
        self.flush()
        self.assertTrue(self.checks.hold_ordinary(self.target, lambda: turn, []))

    def test_chain_stops_on_changed_transcript_generation(self):
        self._later('Review this table.')
        self._failed('turn-3', 104, '任务请继续')
        original = self.private._separate_user_task
        def change(*args, **kwargs):
            proof = original(*args, **kwargs)
            self.event('user_message', 106, message='A new task')
            self.flush()
            return proof
        with patch.object(self.private, '_separate_user_task', change):
            self.assertTrue(self._hold())
