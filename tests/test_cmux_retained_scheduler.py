"""Exercise the paired watcher's actual first observation and retained Enter guards."""
from copy import deepcopy
import hashlib
from importlib import import_module
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from tests import test_cmux_native_http_floor as fixtures


class RetainedSchedulerTests(unittest.TestCase):
    command = '/goal resume'

    def setUp(self):
        # Reuse only the isolated runtime imports and synthetic rollout/viewport.
        fixture = fixtures.OuterRetry()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        watch, owner, rt = fixture.watch, fixture.owner, fixture.runtime
        self.assertTrue(fixture.goal_route(fixture.turn['error']['message']))
        proof = owner._current_blocked_goal.return_value
        proof.update(process_start=100, model_provider='fixture')
        rt.codex_goal_proof = deepcopy(proof)
        rt.codex_sent_turn_key = rt.codex_observed_turn_key
        rt.delivery_status, rt.codex_input_phase = 'unknown', 'goal_native_pending'
        rt.send_attempt_id = str(uuid4())
        rt.send_started_at = fixture.at + .5
        rt.native_failure_at = fixture.at
        frame = fixture.prompt_grid(self.command)
        boundary = watch._goal_boundary_signature(watch.Grid.from_rpc(frame, 'SURFACE'), draft=True)
        self.assertIsNotNone(boundary)
        observation = dict(command=self.command, enter_rpc_invoked=False, paint_length=5,
                           paint_boundary_sha256=hashlib.sha256(repr(boundary).encode()).hexdigest())
        rt.codex_goal_diagnostics = dict(attempt_id=rt.send_attempt_id, turn_key=rt.codex_sent_turn_key,
            identity=owner._current_codex_input_identity(fixture.target, rt), observation=observation)

        owner.logger = Mock()
        owner._runtime_lock = threading.RLock()
        owner._surface_locks_guard, owner._surface_locks = threading.Lock(), {}
        owner._observation_policy = SimpleNamespace(key=lambda target: 1)
        owner._observation_rows = {}
        owner.runtime, owner.stop_requested = {'SURFACE': rt}, False
        owner._config_mtime_ns = 2
        owner._config_mtime = Mock(return_value=2)
        owner.config = dict(mode='armed')
        owner._event_target = owner._active_send_target = Mock(return_value=fixture.target)
        owner._argv_startup_observation_held = Mock(return_value=False)
        owner._candidate_process_label = Mock(return_value={'agent_kind': 'codex'})
        owner._provider_retry_gate = Mock(return_value=True)
        owner._save_delivery = Mock()
        owner.codex_queue_recovery.has_pending_draft = Mock(return_value=False)
        owner._claude_process_observation = Mock(return_value=None)
        owner._apply_claude_process_observation = owner._reconcile_claude_hook_identity = Mock()
        owner._refresh_claude_unreadable_clock = Mock()
        owner._apply_claude_runtime_guards = owner._apply_claude_context_guard = lambda sid, rt, state: state
        compact = import_module('ccc_compact_guard')
        for module, name, value in [(compact, 'inspect', {}), (compact, 'status', None),
                                    (watch, 'find_main_surface', fixture.target),
                                    (watch, 'is_dock_surface', False)]:
            fixture.enter_context(patch.object(module, name, return_value=value))
        fixture.enter_context(patch.object(watch, 'workspace_input_lock'))
        sock = SimpleNamespace(path='fixture', control_methods={'surface.send_text', 'surface.send_key'})
        self.client = watch.CmuxClient('/usr/bin/false', viewport_socket=sock)
        owner._observation_client = Mock(return_value=self.client)
        self.client.workspace_tree = Mock(return_value={})
        self.client.replay = Mock(return_value=frame)
        self.writes = []

        def write(method, params, **kwargs):
            self.assertTrue(self.client._input_guard_local.guards[id(self.client)]())
            self.writes.append((method, params.get('key')))
            return {}
        self.client._control_rpc = write

    def observe(self, text, **kwargs):
        f = self.fixture
        grid = f.watch.Grid.from_rpc(f.prompt_grid(text, **kwargs), 'SURFACE')
        self.client.read_viewport = Mock(return_value=('\n'.join(grid.lines), grid))
        self.assertIsNone(f.owner._scheduled_observe(f.target, lambda: True))
        self.client.read_viewport.assert_called_once()

    def assert_conflict(self, text, **kwargs):
        # Every subsequent live replay shows the exact command. The first
        # observation must veto it even before the first connected replay.
        self.observe(text, **kwargs)
        self.assertEqual(self.writes, [])
        self.assertTrue(self.fixture.runtime.codex_goal_diagnostics['echo_revoked'])
        self.fixture.owner._save_delivery.assert_called()
        self.observe(self.command)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.fixture.runtime.delivery_status, 'unknown')

    def test_first_user_draft_cancels_even_if_replay_shows_command(self):
        self.assert_conflict('human draft')

    def test_first_prefix_regression_cancels(self):
        self.assert_conflict('/g')

    def test_continuous_prefix_allows_one_guarded_enter(self):
        self.observe('/goal re')
        self.assertEqual(self.client.replay.call_count, 3)
        self.observe(self.command)
        self.assertEqual(self.writes, [('surface.send_key', 'enter')])
        self.assertEqual(self.fixture.runtime.codex_input_phase, 'goal_native_acknowledged')
        self.assertEqual(self.fixture.runtime.delivery_status, 'unknown')
